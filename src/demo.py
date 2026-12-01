"""Modo demonstração: dados fictícios, nada real é lido, gravado ou enviado.

Ligado por AGENTEHT_DEMO=1, por `python src/main.py interface --demo` ou pelo
streamlit_app.py da raiz (a demo pública, que trava sem depender de variável):
- o .env nunca é lido e as variáveis de chave somem do processo (ambiente.py);
- data/demo/demo.db (versionado, só dados fictícios) é o MODELO: só é lido,
  uma vez, para uma pasta temporária. Cada sessão da interface ganha a
  própria cópia (`banco_da_sessao`), então nada do que um visitante faz
  persiste nem aparece para outro; cópias paradas há mais de uma hora são
  apagadas. Os dados reais (data/agenteht.db, output/, transcricoes/,
  config/) nunca são tocados;
- bloqueado no nível do código (ambiente.exigir_fora_da_demo): upload e
  análise (Gemini), Trello, n8n/webhook, e-mail, gravação de HTML em
  output/, exclusão e retenção. Qualquer requisição HTTP via requests ou
  httpx falha com ChamadaExternaBloqueada. A interface mostra
  "indisponível na demonstração" e, onde ajuda, o resultado simulado.

`gerar()` cria o banco do zero com dados 100% fictícios: 6 atas (aprovadas,
rascunhos e uma rejeitada), 25 tarefas em todos os status (inclusive
vencidas), cartões "fake" do Trello com links de exemplo e uma cadeia de
auditoria real, gerada pelos próprios módulos. Rodar de novo recria o mesmo
conjunto (idempotente).
"""

import hashlib
import json
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import httpx
import requests

import ambiente
import anonimizacao
import auditoria
import database
import followup
import privacidade
import revisao
from integracao_trello import ResultadoSincronizacao
from models import Ata, Decisao, PerguntaAberta, Risco, StatusTarefa, Tarefa

_RAIZ = Path(__file__).resolve().parent.parent
PASTA_DEMO = _RAIZ / "data" / "demo"
VAR_DEMO = ambiente.VAR_DEMO
VAR_DEMO_DB = "AGENTEHT_DEMO_DB"  # outro caminho para o banco-modelo (testes)

FAIXA = "Demonstração com dados fictícios. Nenhum dado real é armazenado ou enviado."
REVISOR_DEMO = "Visitante da demonstração"
SESSAO_INATIVA_SEGUNDOS = 60 * 60


def demo_ligado() -> bool:
    """AGENTEHT_DEMO=1 no ambiente ou demo travada neste processo (nunca lê o .env)."""
    return ambiente.demo_travado()


def caminho_banco() -> Path:
    """O banco-modelo da demonstração (data/demo/demo.db ou AGENTEHT_DEMO_DB)."""
    personalizado = os.getenv(VAR_DEMO_DB, "").strip()
    return Path(personalizado) if personalizado else PASTA_DEMO / "demo.db"


# ── Bloqueio de saídas externas ───────────────────────────────────────────


class ChamadaExternaBloqueada(requests.ConnectionError):
    """Chamada externa no modo demonstração (é um ConnectionError: Trello e
    n8n já tratam falha de conexão como aviso, sem derrubar nada)."""


_MENSAGEM_BLOQUEIO = "chamada externa bloqueada: indisponível na demonstração"
_ORIGINAIS: dict = {}
_AMBIENTE = ("ambiente", VAR_DEMO)


def _bloquear(*args, **kwargs):
    raise ChamadaExternaBloqueada(_MENSAGEM_BLOQUEIO)


async def _bloquear_async(*args, **kwargs):
    raise ChamadaExternaBloqueada(_MENSAGEM_BLOQUEIO)


def bloquear_rede() -> None:
    """Troca o envio HTTP de requests e httpx por um erro, neste processo."""
    for alvo, nome, substituto in (
        (requests.Session, "request", _bloquear),
        (httpx.Client, "send", _bloquear),
        (httpx.AsyncClient, "send", _bloquear_async),
    ):
        _ORIGINAIS.setdefault((alvo, nome), getattr(alvo, nome))
        setattr(alvo, nome, substituto)


# Atributos de módulo que o modo demonstração redireciona para a pasta temporária.
_ALVOS = (
    (database, "DB_PATH"),
    (database, "PASTAS_TRANSCRICOES"),
    (privacidade, "PASTA_SAIDA"),
    (privacidade, "PASTA_TRANSCRICOES"),
    (followup, "ARQUIVO_RESPONSAVEIS"),
    (anonimizacao, "ARQUIVO_TERMOS"),
)

# Estado da demonstração neste processo (pasta temporária e sessões).
_TRAVA = threading.RLock()
_ESTADO: dict = {}


def ativar(caminho: Path | None = None, id_da_sessao: Callable[[], str | None] | None = None) -> Path:
    """Liga a demonstração neste processo e devolve o banco do processo.

    `caminho` é o banco-modelo (padrão: data/demo/demo.db): só é lido, uma
    vez, para uma pasta temporária; sem ele, um modelo é gerado lá. Com
    `id_da_sessao` (a interface passa o id da sessão do Streamlit), cada
    sessão usa a própria cópia; fora de uma sessão vale a cópia do processo.
    """
    _ORIGINAIS.setdefault(_AMBIENTE, os.environ.get(VAR_DEMO))  # antes de travar
    ambiente.travar_demo()
    modelo = Path(caminho) if caminho else caminho_banco()
    pasta = Path(tempfile.mkdtemp(prefix="agenteht_demo_"))
    base = pasta / "modelo" / "demo.db"
    base.parent.mkdir()
    if modelo.is_file():
        shutil.copyfile(modelo, base)  # o modelo nunca é aberto pelo SQLite
    else:
        gerar(base)
    processo = pasta / "processo" / "demo.db"
    processo.parent.mkdir()
    shutil.copyfile(base, processo)
    responsaveis = pasta / "responsaveis.json"
    responsaveis.write_text(json.dumps(RESPONSAVEIS_DEMO, ensure_ascii=False), encoding="utf-8")
    novos = (
        processo,
        (pasta / "samples", pasta / "transcricoes"),
        pasta / "output",
        pasta / "transcricoes",
        responsaveis,
        pasta / "termos_sensiveis.txt",
    )
    for (modulo, nome), valor in zip(_ALVOS, novos):
        _ORIGINAIS.setdefault((modulo, nome), getattr(modulo, nome))
        setattr(modulo, nome, valor)
    with _TRAVA:
        _ESTADO.update(pasta=pasta, base=base, id=id_da_sessao, sessoes={})
    if id_da_sessao is not None:
        database.definir_resolvedor(_banco_da_sessao_atual)
    bloquear_rede()
    return processo


def _podar(agora: float, manter: str) -> None:
    """Apaga as cópias de sessões paradas há mais de SESSAO_INATIVA_SEGUNDOS."""
    sessoes_ = _ESTADO["sessoes"]
    for id_sessao, (banco, ultimo) in list(sessoes_.items()):
        if id_sessao != manter and agora - ultimo > SESSAO_INATIVA_SEGUNDOS:
            shutil.rmtree(banco.parent, ignore_errors=True)
            del sessoes_[id_sessao]


def banco_da_sessao(id_sessao: str) -> Path:
    """A cópia do banco desta sessão (criada a partir do modelo no 1º acesso)."""
    with _TRAVA:
        if not _ESTADO:
            raise RuntimeError("modo demonstração não ativado")
        agora = time.monotonic()
        sessoes_ = _ESTADO["sessoes"]
        if id_sessao not in sessoes_:
            nome = hashlib.sha256(id_sessao.encode("utf-8")).hexdigest()[:16]
            destino = _ESTADO["pasta"] / "sessoes" / nome / "demo.db"
            destino.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(_ESTADO["base"], destino)
            sessoes_[id_sessao] = [destino, agora]
            _podar(agora, id_sessao)
        sessoes_[id_sessao][1] = agora
        return sessoes_[id_sessao][0]


def _banco_da_sessao_atual() -> Path | None:
    obter = _ESTADO.get("id")
    try:
        id_sessao = obter() if obter else None
    except Exception:  # noqa: BLE001 - fora de uma sessão: vale o banco do processo
        id_sessao = None
    return banco_da_sessao(id_sessao) if id_sessao else None


def sessoes() -> dict[str, Path]:
    """Cópias por sessão existentes agora (para os testes)."""
    with _TRAVA:
        return {k: v[0] for k, v in _ESTADO.get("sessoes", {}).items()}


def desativar() -> None:
    """Desfaz `ativar` e `bloquear_rede` e apaga a pasta temporária (testes)."""
    for chave, original in _ORIGINAIS.items():
        if chave == _AMBIENTE:
            if original is None:
                os.environ.pop(VAR_DEMO, None)
            else:
                os.environ[VAR_DEMO] = original
        else:
            setattr(*chave, original)
    _ORIGINAIS.clear()
    database.definir_resolvedor(None)
    ambiente.destravar_demo()
    with _TRAVA:
        pasta = _ESTADO.get("pasta")
        _ESTADO.clear()
    if pasta is not None:
        shutil.rmtree(pasta, ignore_errors=True)


def ativado() -> bool:
    """`ativar` já rodou neste processo."""
    return (database, "DB_PATH") in _ORIGINAIS


def ativo() -> bool:
    """O processo está em modo demonstração (ativado, travado ou pela variável)."""
    return ativado() or demo_ligado()


def sincronizacao_simulada(tarefa) -> ResultadoSincronizacao | None:
    """Substitui a sincronização com o Trello: diz o que seria feito."""
    if not tarefa.trello_card_id:
        return None
    acao = "arquivado" if StatusTarefa(tarefa.status) is StatusTarefa.CANCELADA else "movido"
    return ResultadoSincronizacao(True, f"cartão seria {acao} no Trello (simulação: Trello indisponível na demonstração)")


def arquivamento_simulado(cartoes) -> tuple[int, list[str]]:
    cartoes = list(cartoes)
    if not cartoes:
        return 0, []
    return 0, [f"{len(cartoes)} cartão(ões) seriam arquivados no Trello (simulação: Trello indisponível na demonstração)."]


# ── Gerador do banco de demonstração ──────────────────────────────────────

REVISORA = "Marina Costa"
RESPONSAVEIS_DEMO = {
    "Marina Costa": "marina.costa@exemplo.com",
    "Rafael Nunes": "rafael.nunes@exemplo.com",
    "Beatriz Alves": "beatriz.alves@exemplo.com",
    "Tiago Moreira": "tiago.moreira@exemplo.com",
    "Juliana Prado": "juliana.prado@exemplo.com",
    # Carlos Eduardo Lima fica sem e-mail de propósito (aparece no aviso do follow-up).
}


@dataclass
class _TarefaDemo:
    descricao: str
    responsavel: str | None
    prazo_dias: int | None  # relativo a hoje (negativo = vencido); None = sem prazo
    status: StatusTarefa = StatusTarefa.PENDENTE
    cartao: bool = False


@dataclass
class _AtaDemo:
    arquivo: str
    tipo: str
    dias_atras: int
    resumo: str
    decisoes: list[str]
    tarefas: list[_TarefaDemo]
    riscos: list[tuple[str, str | None]]
    perguntas: list[str]
    revisao: str  # aprovada, rascunho ou rejeitada
    motivo: str | None = None


S = StatusTarefa
_ATAS = [
    _AtaDemo(
        "demo_planejamento_sprint_42.txt", "Planejamento de sprint", 30,
        "Planejamento da sprint 42 do portal do Cliente Fictício Alfa. O time priorizou a nova "
        "tela de pedidos e a migração do serviço de notificações, e adiou o relatório gerencial.",
        ["Priorizar a tela de pedidos na sprint 42", "Adiar o relatório gerencial para a sprint 43"],
        [
            _TarefaDemo("Implementar a tela de pedidos", "Rafael Nunes", -9, S.EM_ANDAMENTO, True),
            _TarefaDemo("Migrar o serviço de notificações", "Tiago Moreira", -4, S.PENDENTE, True),
            _TarefaDemo("Escrever os testes da tela de pedidos", "Beatriz Alves", -2, S.PENDENTE, True),
            _TarefaDemo("Revisar o backlog da sprint 43", "Marina Costa", 5, S.PENDENTE, True),
            _TarefaDemo("Atualizar a documentação da API", "Juliana Prado", -12, S.CONCLUIDA, True),
            _TarefaDemo("Configurar o ambiente de homologação", "Tiago Moreira", -15, S.CONCLUIDA),
        ],
        [("Dependência da equipe de dados para a migração", "Alta"),
         ("Ambiente de homologação instável", "Média")],
        ["O relatório gerencial entra na sprint 43 ou 44?"],
        "aprovada",
    ),
    _AtaDemo(
        "demo_alinhamento_cliente_alfa.txt", "Alinhamento com cliente", 21,
        "Alinhamento quinzenal com o Cliente Fictício Alfa sobre o andamento do portal. O cliente "
        "pediu prioridade para exportação em planilha e confirmou a data da homologação.",
        ["Incluir exportação em planilha no escopo", "Homologação marcada para o fim do mês"],
        [
            _TarefaDemo("Detalhar a exportação em planilha", "Juliana Prado", -6, S.PENDENTE, True),
            _TarefaDemo("Enviar o cronograma atualizado ao cliente", "Marina Costa", -1, S.EM_ANDAMENTO, True),
            _TarefaDemo("Preparar o roteiro de homologação", "Beatriz Alves", 7, S.PENDENTE),
            _TarefaDemo("Levantar volume de dados para a exportação", "Carlos Eduardo Lima", -3, S.PENDENTE),
            _TarefaDemo("Registrar o aceite da reunião", None, None, S.CONCLUIDA),
        ],
        [("Escopo cresceu sem ajuste de prazo", "Alta"), ("Contato do cliente em férias", "Baixa")],
        ["Quem aprova o layout final da planilha?"],
        "aprovada",
    ),
    _AtaDemo(
        "demo_retrospectiva_sprint_41.txt", "Retrospectiva", 14,
        "Retrospectiva da sprint 41. O time destacou a melhora nas revisões de código e apontou "
        "atrasos causados por reuniões longas.",
        ["Limitar as dailies a 15 minutos"],
        [
            _TarefaDemo("Criar o checklist de revisão de código", "Beatriz Alves", -8, S.CONCLUIDA, True),
            _TarefaDemo("Propor a nova pauta da daily", "Marina Costa", -5, S.CONCLUIDA),
            _TarefaDemo("Medir o tempo de revisão por pull request", "Rafael Nunes", 10, S.EM_ANDAMENTO),
            _TarefaDemo("Organizar a sessão de pareamento", "Tiago Moreira", None, S.CANCELADA),
        ],
        [("Reuniões longas reduzem o tempo de desenvolvimento", "Média")],
        [],
        "aprovada",
    ),
    _AtaDemo(
        "demo_daily_infraestrutura.txt", "Daily", 3,
        "Daily da equipe de infraestrutura. O backup noturno falhou duas vezes e o time vai "
        "revisar o agendamento.",
        [],
        [
            _TarefaDemo("Investigar a falha do backup noturno", "Tiago Moreira", -1, S.PENDENTE),
            _TarefaDemo("Revisar o agendamento das rotinas", "Carlos Eduardo Lima", 2, S.PENDENTE),
            _TarefaDemo("Atualizar o painel de monitoramento", "Rafael Nunes", 4, S.PENDENTE),
            _TarefaDemo("Documentar o procedimento de restauração", None, 6, S.PENDENTE),
        ],
        [("Sem backup válido há dois dias", "Alta")],
        ["O fornecedor do armazenamento precisa ser acionado?"],
        "rascunho",
    ),
    _AtaDemo(
        "demo_revisao_seguranca.txt", "Revisão de segurança", 2,
        "Revisão de segurança do portal. Foram encontradas dependências desatualizadas e uma "
        "política de senhas fraca no ambiente de testes.",
        ["Atualizar as dependências críticas antes da homologação"],
        [
            _TarefaDemo("Atualizar as dependências críticas", "Rafael Nunes", 3, S.PENDENTE),
            _TarefaDemo("Reforçar a política de senhas do ambiente de testes", "Juliana Prado", 5, S.PENDENTE),
            _TarefaDemo("Agendar o teste de invasão", "Marina Costa", 12, S.PENDENTE),
        ],
        [("Dependências com vulnerabilidade conhecida", "Alta"),
         ("Política de senhas fraca em testes", "Média"), ("Logs sem retenção definida", None)],
        ["O teste de invasão será interno ou contratado?"],
        "rascunho",
    ),
    _AtaDemo(
        "demo_orcamento_trimestral.txt", "Reunião de orçamento", 10,
        "Reunião sobre o orçamento do próximo trimestre. A transcrição veio com os nomes dos "
        "responsáveis trocados, e a ata foi rejeitada na revisão.",
        ["Manter o orçamento de infraestrutura"],
        [
            _TarefaDemo("Consolidar a planilha de custos", "Beatriz Alves", 3, S.PENDENTE),
            _TarefaDemo("Pedir cotação de novos servidores", "Tiago Moreira", 8, S.PENDENTE),
            _TarefaDemo("Revisar contratos de licença", "Juliana Prado", 15, S.EM_ANDAMENTO),
        ],
        [("Variação cambial nas licenças", "Média")],
        [],
        "rejeitada",
        "Responsáveis trocados na transcrição; reanalisar com a gravação completa.",
    ),
]


def _ata(modelo: _AtaDemo, hoje: date) -> Ata:
    data = hoje - timedelta(days=modelo.dias_atras)
    tarefas = []
    for t in modelo.tarefas:
        prazo_data = (hoje + timedelta(days=t.prazo_dias)) if t.prazo_dias is not None else None
        tarefas.append(
            Tarefa(
                tarefa=t.descricao,
                responsavel=t.responsavel,
                prazo=prazo_data.strftime("%d/%m") if prazo_data else None,
                prazo_data=prazo_data.isoformat() if prazo_data else None,
            )
        )
    return Ata(
        tipo_reuniao=modelo.tipo,
        data_reuniao=data.strftime("%d/%m/%Y"),
        resumo=modelo.resumo,
        decisoes=[Decisao(decisao=d) for d in modelo.decisoes],
        tarefas=tarefas,
        riscos=[Risco(descricao=d, severidade=s) for d, s in modelo.riscos],
        perguntas_abertas=[PerguntaAberta(pergunta=p) for p in modelo.perguntas],
    )


def _transcricao(modelo: _AtaDemo) -> str:
    """Transcrição fictícia mínima, só para o hash identificar cada reunião."""
    nomes = sorted({t.responsavel for t in modelo.tarefas if t.responsavel})
    falas = [f"{nome}: fala fictícia sobre {modelo.tipo.lower()}." for nome in nomes]
    return f"[{modelo.arquivo}]\n" + "\n".join(falas)


@dataclass
class ResumoDemo:
    caminho: Path
    atas: dict[str, int] = field(default_factory=dict)
    tarefas: dict[str, int] = field(default_factory=dict)
    cartoes: int = 0
    vencidas: int = 0
    eventos_auditoria: int = 0
    auditoria_integra: bool = False


@contextmanager
def _banco_temporario(banco: Path):
    anterior = database.DB_PATH
    database.DB_PATH = banco
    try:
        yield
    finally:
        database.DB_PATH = anterior


def _apagar_anterior(banco: Path) -> None:
    pasta = banco.parent
    for arquivo in [banco, banco.with_name(banco.name + "-journal"), *pasta.glob("*.log")]:
        if arquivo.is_file():
            try:
                arquivo.unlink()
            except PermissionError:
                raise PermissionError(
                    f"{arquivo.name} está em uso: feche a interface (ou outro programa com o banco "
                    "de demonstração aberto) e gere de novo."
                ) from None
    backups = pasta / "backups"
    if backups.is_dir():
        for arquivo in backups.glob("*.db"):
            arquivo.unlink()


def gerar(caminho: Path | None = None, hoje: date | None = None) -> ResumoDemo:
    """(Re)cria o banco de demonstração do zero, só com dados fictícios."""
    banco = Path(caminho) if caminho else caminho_banco()
    real = (_RAIZ / "data" / "agenteht.db").resolve()
    if banco.resolve() == real:
        raise ValueError("O banco de demonstração não pode ser o banco real.")
    hoje = hoje or date.today()
    banco.parent.mkdir(parents=True, exist_ok=True)
    _apagar_anterior(banco)
    (banco.parent / "responsaveis.json").write_text(
        json.dumps({"_comentario": "Dados fictícios da demonstração.", **RESPONSAVEIS_DEMO},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    cartao = 0
    with _banco_temporario(banco):
        for modelo in _ATAS:
            ata_id = database.salvar_ata(
                _ata(modelo, hoje), modelo.arquivo, transcricao=_transcricao(modelo),
                revisao=True, ao_gravar=revisao.auditar_gravacao,
            )
            # Destinatários fictícios (@exemplo.com), gravados ainda no rascunho.
            revisao.definir_destinatarios(
                ata_id, list(RESPONSAVEIS_DEMO.values())[:3], REVISORA, na_criacao=True
            )
            tarefas = [t for t in database.listar_tarefas() if t.ata_id == ata_id]
            tarefas.sort(key=lambda t: t.id)
            for registro, modelo_tarefa in zip(tarefas, modelo.tarefas):
                if modelo_tarefa.cartao and modelo.revisao == "aprovada":
                    cartao += 1
                    database.registrar_cartao(
                        registro.id, f"demo{cartao:04d}", f"https://trello.com/c/exemplo{cartao:02d}"
                    )
            if modelo.revisao == "aprovada":
                revisao.aprovar(ata_id, REVISORA)
            for registro, modelo_tarefa in zip(tarefas, modelo.tarefas):
                if modelo_tarefa.status is not S.PENDENTE:
                    database.atualizar_status(registro.id, modelo_tarefa.status)
                    auditoria.registrar(
                        auditoria.TAREFA_STATUS_ALTERADO, "tarefa", registro.id,
                        {"de": "pendente", "para": modelo_tarefa.status.value,
                         "origem": "demonstracao", "ata_id": ata_id},
                    )
            if modelo.revisao == "rejeitada":
                revisao.rejeitar(ata_id, modelo.motivo, REVISORA, sincronizar=sincronizacao_simulada)

        # Uma cobrança antiga (há 1 dia) para o follow-up mostrar o intervalo mínimo.
        vencidas = database.tarefas_vencidas(hoje)
        if vencidas:
            database.registrar_followup([vencidas[0].id], f"{hoje - timedelta(days=1)}T09:00:00")

        resumo = ResumoDemo(caminho=banco)
        for registro in database.listar_atas():
            resumo.atas[registro.status_revisao] = resumo.atas.get(registro.status_revisao, 0) + 1
        todas = database.listar_tarefas()
        for tarefa in todas:
            resumo.tarefas[tarefa.status.value] = resumo.tarefas.get(tarefa.status.value, 0) + 1
        resumo.cartoes = sum(1 for t in todas if t.trello_card_id)
        resumo.vencidas = sum(1 for t in todas if t.vencida(hoje))
        verificacao = auditoria.verificar()
        resumo.eventos_auditoria = verificacao.total
        resumo.auditoria_integra = verificacao.integra
    return resumo


# ── Exemplo da página Nova reunião (sem upload, sem Gemini) ───────────────

TRANSCRICAO_EXEMPLO = """\
Marina Costa: Bom dia. Esta é a reunião de início do aplicativo de entregas do Cliente Fictício Beta.
Rafael Nunes: O protótipo das telas fica pronto até sexta.
Beatriz Alves: Eu monto o plano de testes assim que o protótipo sair.
Marina Costa: Decidido então: o login com redes sociais fica para a segunda fase.
Tiago Moreira: Um risco: o servidor de homologação ainda não foi contratado.
Juliana Prado: Fica a dúvida: o cliente vai querer notificações por SMS?
Marina Costa: Tiago, você cota o servidor até quarta? Obrigada a todos.
"""

_EXEMPLO = _AtaDemo(
    "exemplo_inicio_projeto_beta.txt", "Reunião de início de projeto", 0,
    "Início do aplicativo de entregas do Cliente Fictício Beta. O time combinou o protótipo das "
    "telas e o plano de testes, deixou o login com redes sociais para a segunda fase e apontou "
    "a falta do servidor de homologação.",
    ["Login com redes sociais fica para a segunda fase"],
    [
        _TarefaDemo("Entregar o protótipo das telas", "Rafael Nunes", 3),
        _TarefaDemo("Montar o plano de testes", "Beatriz Alves", 7),
        _TarefaDemo("Cotar o servidor de homologação", "Tiago Moreira", 2),
    ],
    [("Servidor de homologação ainda não contratado", "Alta")],
    ["O cliente vai querer notificações por SMS?"],
    "rascunho",
)


def ata_de_exemplo(hoje: date | None = None) -> Ata:
    """A ata que o agente gera para TRANSCRICAO_EXEMPLO (pronta, fictícia)."""
    return _ata(_EXEMPLO, hoje or date.today())
