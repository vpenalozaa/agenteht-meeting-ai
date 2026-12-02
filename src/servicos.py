"""Camada de serviços: as operações do AgenteHT como funções que devolvem dados.

Usada pela interface web (src/interface/) e, onde não muda a saída, pela
CLI. Nada aqui faz print nem sys.exit: tudo volta como dataclass, e os
avisos vêm em listas de texto já sanitizadas. As regras de negócio continuam
nos módulos de origem (database, revisao, privacidade, followup, auditoria,
integracao_trello, notificacao); aqui elas só são orquestradas.

Modo demonstração (demo.py): nenhuma função daqui chama Gemini, Trello, n8n
ou SMTP. O que dependeria deles volta como resultado simulado.

SQLite: cada função do `database` abre e fecha a própria conexão, então as
threads da interface nunca compartilham conexão.
"""

import os
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import ambiente

import anonimizacao
import auditoria
import database
import demo
import destinatarios as validacao
import exportar_html
import followup
import notificacao
import privacidade
import revisao
import trello
from database import AtaRegistrada, TarefaRegistrada
from integracao_trello import (
    RelatorioEnvio,
    atualizar_vencimentos,
    enviar_tarefas,
    sincronizar_status,
)
from models import Ata, StatusTarefa

_RAIZ = Path(__file__).resolve().parent.parent
_VALORES_LIGADO = {"1", "true", "sim", "s", "yes", "on"}
VAR_ENVIO_AUTOMATICO = "TRELLO_ENVIO_AUTOMATICO"
INDISPONIVEL = "indisponível na demonstração"


class ServicoError(Exception):
    """Erro previsível, com mensagem pronta e sem segredos."""


class OperacaoBloqueadaError(ServicoError):
    """A operação depende de um sistema externo e o modo demonstração está ligado."""


def _carregar_env() -> None:
    """Lê o .env (nunca no modo demonstração: veja ambiente.py). Os testes trocam."""
    ambiente.carregar_env()


def modo_demo() -> bool:
    return demo.ativo()


def _bloquear_na_demo(acao: str) -> None:
    """Trava no nível do serviço: a ação levanta OperacaoBloqueadaError na demo."""
    if modo_demo():
        raise OperacaoBloqueadaError(f"{acao}: indisponível na demonstração.")


def _limpo(texto: str) -> str:
    """Mensagem segura para a tela: e-mails mascarados, chaves e tokens removidos."""
    return auditoria.limpar_mensagem(texto)


def _ligado(variavel: str) -> bool:
    _carregar_env()
    return os.getenv(variavel, "").strip().casefold() in _VALORES_LIGADO


# ── Painel ────────────────────────────────────────────────────────────────

FAIXAS_ATRASO = ("1–3 dias", "4–7 dias", "8–14 dias", "15+ dias")


def _faixa_atraso(dias: int) -> str:
    if dias <= 3:
        return FAIXAS_ATRASO[0]
    if dias <= 7:
        return FAIXAS_ATRASO[1]
    if dias <= 14:
        return FAIXAS_ATRASO[2]
    return FAIXAS_ATRASO[3]


@dataclass
class ResumoPainel:
    atas_por_revisao: dict[str, int]
    tarefas_por_status: dict[str, int]
    vencidas: int
    tarefas_abertas_por_responsavel: dict[str, int]
    vencidas_por_atraso: dict[str, int]
    ultimas_atividades: list[auditoria.RegistroAuditoria]
    total_atas: int = 0
    total_tarefas: int = 0


def resumo_painel(hoje: date | None = None, atividades: int = 10) -> ResumoPainel:
    """Contagens e agregações para o painel. Vencidas: só de atas aprovadas
    (as mesmas que o follow-up cobraria)."""
    hoje = hoje or date.today()
    atas = database.listar_atas()
    tarefas = database.listar_tarefas()
    por_revisao = {s: 0 for s in database.STATUS_REVISAO}
    por_revisao.update(Counter(a.status_revisao for a in atas))
    por_status = {s.value: 0 for s in StatusTarefa}
    por_status.update(Counter(t.status.value for t in tarefas))
    abertas = [t for t in tarefas if t.status in database.STATUS_EM_ABERTO]
    por_responsavel = Counter(t.responsavel or "Sem responsável" for t in abertas)
    vencidas = database.tarefas_vencidas(hoje)
    por_atraso = {f: 0 for f in FAIXAS_ATRASO}
    por_atraso.update(Counter(_faixa_atraso((hoje - date.fromisoformat(t.prazo_data)).days) for t in vencidas))
    return ResumoPainel(
        atas_por_revisao=por_revisao,
        tarefas_por_status=por_status,
        vencidas=len(vencidas),
        tarefas_abertas_por_responsavel=dict(por_responsavel.most_common()),
        vencidas_por_atraso=por_atraso,
        ultimas_atividades=auditoria.listar(limite=atividades),
        total_atas=len(atas),
        total_tarefas=len(tarefas),
    )


# ── Atas ──────────────────────────────────────────────────────────────────


def listar_atas(status: str | None = None) -> list[AtaRegistrada]:
    return database.listar_atas(status=status)


@dataclass
class DetalheAta:
    registro: AtaRegistrada
    tarefas: list[TarefaRegistrada]


def ver_ata(ata_id: int) -> DetalheAta:
    registro = database.buscar_ata(ata_id)
    tarefas = sorted((t for t in database.listar_tarefas() if t.ata_id == ata_id), key=lambda t: t.id)
    return DetalheAta(registro, tarefas)


def html_da_ata(ata_id: int) -> str:
    """O HTML da ata (com a faixa de rascunho, se for o caso), sem gravar arquivo."""
    registro = database.buscar_ata(ata_id)
    return exportar_html.gerar_html(
        registro.ata, registro.arquivo_origem,
        rascunho=registro.status_revisao == database.REVISAO_RASCUNHO,
    )


@dataclass
class Efeito:
    """Resultado de uma ação externa: feito, simulado ou com falha (aviso)."""

    ok: bool
    mensagem: str
    simulado: bool = False


@dataclass
class ResultadoAprovacao:
    registro: AtaRegistrada
    html: Efeito
    email: Efeito
    trello: Efeito | None = None
    vencimentos: list[Efeito] = field(default_factory=list)


def _efeito_trello(relatorio: RelatorioEnvio) -> Efeito:
    if relatorio.simulado:
        return Efeito(True, f"{len(relatorio.criados)} cartão(ões) seriam criados no Trello "
                            "(simulação: Trello indisponível na demonstração).", simulado=True)
    if relatorio.erros:
        return Efeito(False, _limpo(f"{len(relatorio.criados)} cartão(ões) criados; falhas: "
                                    + "; ".join(relatorio.erros)))
    return Efeito(True, f"{len(relatorio.criados)} cartão(ões) criados no Trello.")


def _exigir_confirmacao(registro: AtaRegistrada, producao: bool, confirmar_total: int | None) -> None:
    """Produção exige confirmar quantas pessoas vão receber (o número atual da ata)."""
    if not producao:
        return
    total = len(registro.destinatarios)
    if total == 0:
        raise ServicoError("A ata não tem destinatários: não há para quem enviar em produção.")
    if confirmar_total != total:
        raise ServicoError(
            f"Confirme o envio aos destinatários reais: {total} pessoa(s) vão receber a ata."
        )


def plano_de_envio(ata_id: int, producao: bool = False) -> notificacao.PlanoEnvio:
    """O que aconteceria com o e-mail desta ata agora (nada é enviado)."""
    registro = database.buscar_ata(ata_id)
    return notificacao.planejar_envio(registro.destinatarios, registro.ata, producao)


def _enviar_email(
    registro: AtaRegistrada, producao: bool, origem: str, por: str | None = None
) -> tuple[Efeito, Efeito]:
    """(html, email): grava o HTML sem a faixa e avisa o n8n conforme o plano.
    No modo demonstração, só simula (nenhum arquivo, nenhuma chamada)."""
    plano = notificacao.planejar_envio(registro.destinatarios, registro.ata, producao)
    if modo_demo():
        simulacao = plano.descricao() if plano.enviar else plano.motivo
        return (
            Efeito(True, "Gravar o HTML em output/: indisponível na demonstração (modo demonstração: "
                          "o HTML só aparece na tela).",
                   simulado=True),
            Efeito(True, _limpo("E-mail não enviado: indisponível na demonstração (modo demonstração: o n8n "
                                "não é chamado). "
                                f"Simulação — {simulacao}"), simulado=True),
        )
    try:
        arquivo = exportar_html.salvar_html(registro.ata, registro.arquivo_origem, privacidade.PASTA_SAIDA)
    except OSError as erro:
        return (Efeito(False, _limpo(f"Não foi possível salvar o HTML: {erro}")),
                Efeito(False, "E-mail não enviado: o HTML não foi salvo."))
    html = Efeito(True, f"HTML salvo em {arquivo.name}.")
    aviso = notificacao.avisar_ata(arquivo.name, registro.id, plano=plano, origem=origem, por=por)
    if aviso.enviado:
        return html, Efeito(True, _limpo(f"n8n notificado para o envio da ata. {plano.descricao()}"))
    if not plano.enviar:
        return html, Efeito(False, _limpo(plano.motivo or "E-mail não enviado."))
    return html, Efeito(False, _limpo(f"E-mail não disparado: {aviso.motivo}."))


def _acoes_da_aprovacao(
    registro: AtaRegistrada, trello_ligado: bool, producao: bool, por: str | None
) -> ResultadoAprovacao:
    trello_ligado = trello_ligado or _ligado(VAR_ENVIO_AUTOMATICO)
    html, email = _enviar_email(registro, producao, "aprovacao", por)
    resultado = ResultadoAprovacao(registro, html=html, email=email)
    if modo_demo():
        if trello_ligado:
            resultado.trello = _efeito_trello(enviar_tarefas(ata_id=registro.id, simular=True))
        return resultado
    if trello_ligado:
        try:
            resultado.trello = _efeito_trello(enviar_tarefas(ata_id=registro.id))
        except trello.TrelloError as erro:
            resultado.trello = Efeito(False, _limpo(f"Cartões não enviados: {erro}"))
    if ids := database.tarefas_com_cartao_e_prazo(registro.id):
        resultado.vencimentos = [
            Efeito(r.feito, _limpo(r.mensagem)) for r in atualizar_vencimentos(ids)
        ]
    return resultado


def aprovar_ata(
    ata_id: int,
    por: str | None = None,
    trello_ligado: bool = False,
    producao: bool = False,
    confirmar_total: int | None = None,
) -> ResultadoAprovacao:
    """Aprova o rascunho e executa as ações automáticas (como `atas aprovar`).

    Fora do modo demonstração: grava o HTML sem a faixa, avisa o n8n
    (e-mail: modo teste, ou produção com `producao` e `confirmar_total`
    igual ao número de destinatários), cria os cartões se `trello_ligado`
    ou TRELLO_ENVIO_AUTOMATICO=1 e leva ao Trello os prazos das tarefas que
    já tinham cartão. Cada falha vira um Efeito com ok=False; a aprovação
    nunca é desfeita. No modo demonstração, tudo isso é simulado.
    """
    _exigir_confirmacao(database.buscar_ata(ata_id), producao, confirmar_total)
    registro = revisao.aprovar(ata_id, por)
    return _acoes_da_aprovacao(registro, trello_ligado, producao, por)


def reenviar_email(
    ata_id: int, producao: bool = False, confirmar_total: int | None = None, por: str | None = None
) -> Efeito:
    """Envia de novo o e-mail de uma ata aprovada, com as mesmas regras do envio
    normal (modo teste, produção com confirmação, simulação na demonstração).
    Auditado com origem "reenvio"."""
    registro = database.buscar_ata(ata_id)
    if registro.status_revisao != database.REVISAO_APROVADA:
        raise ServicoError(f"Só uma ata aprovada pode ter o e-mail reenviado (a #{ata_id} está "
                           f"{registro.status_revisao}).")
    _exigir_confirmacao(registro, producao, confirmar_total)
    por = (por or "").strip() or revisao.revisor_padrao()
    _, email = _enviar_email(registro, producao, "reenvio", por)
    return email


def definir_destinatarios(ata_id: int, texto, por: str | None = None) -> AtaRegistrada:
    """Edição dos destinatários de um rascunho (validados e auditados).
    Indisponível na demonstração: nenhum e-mail digitado é guardado."""
    _bloquear_na_demo("Editar destinatários")
    try:
        return revisao.definir_destinatarios(ata_id, texto, por)
    except validacao.DestinatariosError as erro:
        raise ServicoError(str(erro)) from None


@dataclass
class ResultadoRejeicao:
    registro: AtaRegistrada
    canceladas: int
    cartoes_arquivados: int
    avisos: list[str]
    simulado: bool = False


def rejeitar_ata(ata_id: int, motivo: str, por: str | None = None) -> ResultadoRejeicao:
    """Rejeita (motivo obrigatório), cancela as tarefas e arquiva os cartões
    (simulado no modo demonstração)."""
    sincronizar = demo.sincronizacao_simulada if modo_demo() else None
    resultado = revisao.rejeitar(ata_id, motivo, por, sincronizar=sincronizar)
    return ResultadoRejeicao(
        registro=resultado.ata,
        canceladas=len(resultado.canceladas),
        cartoes_arquivados=0 if modo_demo() else resultado.cartoes_arquivados,
        avisos=[_limpo(a) for a in resultado.avisos],
        simulado=modo_demo(),
    )


def excluir_ata(ata_id: int, confirmacao: int | str | None) -> privacidade.ResultadoExclusao:
    """Exclusão a pedido do titular. Exige `confirmacao` igual ao número da ata
    (a interface pede para digitá-lo). Indisponível na demonstração."""
    _bloquear_na_demo("Exclusão de ata")
    if str(confirmacao).strip() != str(ata_id):
        raise ServicoError(f"Para excluir, digite o número da ata ({ata_id}) para confirmar.")
    arquivar = demo.arquivamento_simulado if modo_demo() else None
    resultado = privacidade.excluir_ata(ata_id, confirmar=True, arquivar=arquivar)
    resultado.avisos = [_limpo(a) for a in resultado.avisos]
    return resultado


# ── Tarefas ───────────────────────────────────────────────────────────────

COLUNAS_KANBAN = {
    "A fazer": StatusTarefa.PENDENTE,
    "Em andamento": StatusTarefa.EM_ANDAMENTO,
    "Concluído": StatusTarefa.CONCLUIDA,
}


def listar_tarefas(
    status: str | None = None,
    responsavel: str | None = None,
    vencidas: bool = False,
    ata_id: int | None = None,
    hoje: date | None = None,
) -> list[TarefaRegistrada]:
    """Mesmos filtros da CLI, mais o da ata."""
    tarefas = database.listar_tarefas(
        status=status or None, responsavel=responsavel or None, vencidas=vencidas, hoje=hoje
    )
    if ata_id is not None:
        tarefas = [t for t in tarefas if t.ata_id == ata_id]
    return tarefas


def colunas_kanban(tarefas: list[TarefaRegistrada]) -> dict[str, list[TarefaRegistrada]]:
    """Tarefas em colunas por status (canceladas ficam fora do quadro)."""
    return {coluna: [t for t in tarefas if t.status is s] for coluna, s in COLUNAS_KANBAN.items()}


@dataclass
class ResultadoStatus:
    anterior: StatusTarefa
    tarefa: TarefaRegistrada
    trello: Efeito | None = None


def mudar_status_tarefa(tarefa_id: int, novo_status: str, origem: str = "interface") -> ResultadoStatus:
    """Muda o status, audita e leva ao Trello (simulado no modo demonstração).
    Falha no Trello é aviso: o status local já foi gravado."""
    anterior = database.buscar_tarefa(tarefa_id).status
    tarefa = database.atualizar_status(tarefa_id, novo_status)
    auditoria.registrar(
        auditoria.TAREFA_STATUS_ALTERADO, "tarefa", tarefa.id,
        {"de": str(anterior), "para": str(tarefa.status), "origem": origem, "ata_id": tarefa.ata_id},
    )
    sincronizar = demo.sincronizacao_simulada if modo_demo() else sincronizar_status
    sincronizacao = sincronizar(tarefa)
    efeito = None
    if sincronizacao is not None:
        efeito = Efeito(sincronizacao.feito, _limpo(sincronizacao.mensagem), simulado=modo_demo())
    return ResultadoStatus(anterior, tarefa, efeito)


@dataclass
class CobrancaSimulada:
    responsavel: str
    destino: str  # sempre mascarado
    tarefas: list[dict]


@dataclass
class SimulacaoFollowup:
    hoje: date
    modo: str | None
    cobrancas: list[CobrancaSimulada]
    sem_email: dict[str, int]
    cobradas_recentemente: int

    @property
    def total_tarefas(self) -> int:
        return sum(len(c.tarefas) for c in self.cobrancas)


def simular_followup(hoje: date | None = None) -> SimulacaoFollowup:
    """O que o follow-up cobraria hoje, sem chamar o n8n nem gravar nada.
    Os e-mails voltam mascarados."""
    hoje = hoje or date.today()
    try:
        config = followup.carregar_config()
        plano = followup.planejar(hoje, False, config, followup.carregar_responsaveis())
    except followup.FollowupError as erro:
        raise ServicoError(_limpo(str(erro))) from None
    cobrancas = [
        CobrancaSimulada(
            responsavel=grupo.responsavel,
            destino=followup.mascarar_email(plano.destino(grupo) or grupo.email_real),
            tarefas=[
                {"id": item.tarefa.id, "descricao": item.tarefa.descricao,
                 "prazo": item.tarefa.prazo_data, "dias_atraso": item.dias_atraso}
                for item in grupo.itens
            ],
        )
        for grupo in plano.grupos
    ]
    return SimulacaoFollowup(hoje, plano.modo, cobrancas, dict(plano.sem_email), plano.cobradas_recentemente)


# ── Auditoria ─────────────────────────────────────────────────────────────


def listar_auditoria(evento: str | None = None, limite: int | None = 200) -> list[auditoria.RegistroAuditoria]:
    return auditoria.listar(evento=evento or None, limite=limite)


def eventos_de_auditoria() -> list[str]:
    """Nomes de evento já registrados, para o filtro."""
    return sorted({r.evento for r in auditoria.listar(limite=None)})


def verificar_auditoria() -> auditoria.ResultadoVerificacao:
    return auditoria.verificar()


# ── Configuração segura ───────────────────────────────────────────────────


@dataclass(frozen=True)
class ItemConfiguracao:
    grupo: str
    nome: str
    valor: str  # nunca um segredo: sim/não, contagens, prazos ou e-mail mascarado


def _sim(valor: bool) -> str:
    return "sim" if valor else "não"


def _definida(variavel: str) -> bool:
    return bool(os.getenv(variavel, "").strip())


def configuracao_segura() -> list[ItemConfiguracao]:
    """Estado da configuração sem expor valores: só sim/não, contagens, prazos
    e e-mails mascarados. Nunca devolve chave, token, senha ou URL completa."""
    if modo_demo():
        return configuracao_da_demo()
    _carregar_env()
    itens = []

    def item(grupo, nome, valor):
        itens.append(ItemConfiguracao(grupo, nome, str(valor)))

    item("Modo", "Modo demonstração", _sim(modo_demo()))
    item("Gemini", "Chave da API configurada", _sim(_definida("GEMINI_API_KEY")))
    item("Gemini", "Modelo escolhido no .env", _sim(_definida("GEMINI_MODEL")))
    item("Trello", "Credenciais configuradas", _sim(_definida("TRELLO_API_KEY") and _definida("TRELLO_TOKEN")))
    listas = sum(_definida(v) for v in trello.VAR_LISTA.values())
    item("Trello", "Listas configuradas", f"{listas} de {len(trello.VAR_LISTA)}")
    item("Trello", "Envio automático após aprovar", _sim(_ligado(VAR_ENVIO_AUTOMATICO)))
    url = notificacao.url_do_webhook()
    item("n8n", "Webhook da ata", "padrão (local)" if url == notificacao.N8N_WEBHOOK_URL_PADRAO
         else "personalizado")
    envio = notificacao.carregar_config()
    item("E-mail da ata", "Endereço de teste (modo teste)",
         f"{followup.mascarar_email(envio.email_teste)} ({envio.variavel_teste})"
         if envio.email_teste else "não definido (nada é enviado sem a opção de produção)")
    item("E-mail da ata", "Destinatário padrão antigo (só em modo teste)",
         followup.mascarar_email(envio.email_padrao) if envio.email_padrao else "não definido")
    try:
        fu = followup.carregar_config()
        item("Follow-up", "E-mail de teste", followup.mascarar_email(fu.email_teste) if fu.email_teste else "não definido")
        item("Follow-up", "Intervalo entre cobranças (dias)", fu.intervalo_dias)
    except followup.FollowupError:
        item("Follow-up", "Configuração", "inválida (veja o .env)")
    try:
        mapeados = len(followup.carregar_responsaveis())
    except followup.FollowupError:
        mapeados = "arquivo inválido"
    item("Follow-up", "Responsáveis com e-mail", mapeados)
    item("Governança", "Revisão humana ligada", _sim(revisao.revisao_ligada()))
    item("Governança", "Anonimização ligada", _sim(anonimizacao.anonimizacao_ligada()))
    item("Governança", "Termos sensíveis cadastrados", len(anonimizacao.carregar_termos()))
    try:
        ret = privacidade.carregar_config()
        item("Governança", "Retenção de transcrições e HTMLs (dias)", ret.dias)
        item("Governança", "Retenção de backups (dias)",
             f"{ret.dias_backups} (os {privacidade.BACKUPS_SEMPRE_MANTIDOS} mais recentes ficam sempre)")
    except privacidade.PrivacidadeError:
        item("Governança", "Retenção", "inválida (veja o .env)")
    return itens


def configuracao_da_demo() -> list[ItemConfiguracao]:
    """Na demonstração: só o estado "demo" e descrições gerais. Nada de nomes
    de variáveis, caminhos ou valores de configuração."""
    return [
        ItemConfiguracao("Modo", "Modo de execução", "demo"),
        ItemConfiguracao("Modo", "Dados", "fictícios, numa cópia temporária por sessão"),
        ItemConfiguracao("Integrações", "IA (análise de reuniões)", INDISPONIVEL),
        ItemConfiguracao("Integrações", "Quadro de tarefas (Trello)", INDISPONIVEL),
        ItemConfiguracao("Integrações", "E-mail da ata e cobranças", INDISPONIVEL),
        ItemConfiguracao("Governança", "Revisão humana", "sim"),
        ItemConfiguracao("Governança", "Auditoria com cadeia de hashes", "sim"),
        ItemConfiguracao("Governança", "Exclusão e retenção", INDISPONIVEL),
    ]


def simular_limpeza() -> privacidade.RelatorioExpurgo:
    """O que `limpar-dados --aplicar` apagaria hoje (nada é apagado).
    Indisponível na demonstração."""
    _bloquear_na_demo("Retenção (limpar-dados)")
    try:
        return privacidade.planejar_expurgo()
    except privacidade.PrivacidadeError as erro:
        raise ServicoError(str(erro)) from None


# ── Nova reunião (análise) ────────────────────────────────────────────────

EXTENSOES_TEXTO = {".txt"}
EXTENSOES_TEAMS = {".vtt", ".docx"}


@dataclass
class ResultadoAnalise:
    ata: Ata
    ata_id: int | None
    status_revisao: str | None
    avisos: list[str] = field(default_factory=list)
    destinatarios: list[str] = field(default_factory=list)
    aprovacao: ResultadoAprovacao | None = None
    transcricao: str = ""  # para a interface mostrar (só na memória da sessão)


def mensagem_de_erro_da_analise(erro: Exception) -> str:
    """Tradução clara dos erros mais comuns, sem segredos."""
    texto = str(erro)
    if "Cota diária" in texto or "cota diária" in texto:
        return ("A cota diária do Gemini acabou em todos os modelos tentados. Tente de novo "
                "depois da meia-noite no horário do Pacífico ou troque GEMINI_MODEL no .env.")
    if "não parece ser uma transcrição" in texto:
        return ("O arquivo não parece ser a transcrição de uma reunião: são necessárias falas no "
                "formato \"Nome: fala\" de pelo menos duas pessoas. Nada foi enviado ao modelo.")
    if "503" in texto or "indisponível" in texto or "conseguiu" in texto:
        return ("O Gemini está sobrecarregado ou instável (erro 503) mesmo depois das novas "
                "tentativas. Espere alguns minutos e tente de novo.")
    if "GEMINI_API_KEY" in texto:
        return "A chave do Gemini não está configurada no .env."
    return _limpo(texto)


def analisar_arquivo(
    nome_arquivo: str,
    conteudo: bytes,
    data_reuniao: date | None = None,
    anonimizar: bool = False,
    destinatarios: str | list[str] | None = None,
    aprovar_e_enviar: bool = False,
    producao: bool = False,
    confirmar_total: int | None = None,
    por: str | None = None,
) -> ResultadoAnalise:
    """Mesmo fluxo da CLI para um arquivo enviado pela interface: .txt, Teams
    (.vtt/.docx) ou gravação (transcrita pelo Gemini). Gasta cota da API.
    Bloqueado no modo demonstração. Erros previsíveis viram ServicoError com
    mensagem clara.

    `destinatarios` (texto ou lista) é validado antes de chamar o Gemini e
    gravado na ata. Com `aprovar_e_enviar` (desligado por padrão), o
    rascunho é aprovado sem revisão humana (auditado) e o e-mail sai com as
    regras de sempre: modo teste, ou produção com `producao` e
    `confirmar_total` igual ao número de destinatários.
    """
    _bloquear_na_demo("Envio de arquivo e análise com o Gemini")
    try:
        emails = validacao.validar(destinatarios)
    except validacao.DestinatariosError as erro:
        raise ServicoError(str(erro)) from None
    if aprovar_e_enviar and producao:
        if not emails:
            raise ServicoError("Sem destinatários não há para quem enviar em produção.")
        if confirmar_total != len(emails):
            raise ServicoError(f"Confirme o envio aos destinatários reais: {len(emails)} "
                               "pessoa(s) vão receber a ata.")
    # Importados aqui: carregam o SDK de agentes e o cliente do Gemini.
    from agent import AgenteError, analisar_reuniao
    from importar_teams import importar_transcricao
    from transcricao import EXTENSOES_AUDIO, EXTENSOES_VIDEO, obter_transcricao

    nome = Path(nome_arquivo).name
    extensao = Path(nome).suffix.lower()
    aceitas = EXTENSOES_TEXTO | EXTENSOES_TEAMS | EXTENSOES_AUDIO | EXTENSOES_VIDEO
    if extensao not in aceitas:
        raise ServicoError(f"Formato não aceito: {extensao or 'sem extensão'}.")
    avisos = []
    try:
        if extensao in EXTENSOES_TEXTO:
            try:
                transcricao = conteudo.decode("utf-8-sig")
            except UnicodeDecodeError:
                raise ServicoError("O .txt precisa estar em UTF-8.") from None
        else:
            with tempfile.TemporaryDirectory() as pasta:
                caminho = Path(pasta) / nome
                caminho.write_bytes(conteudo)
                if extensao in EXTENSOES_TEAMS:
                    transcricao = importar_transcricao(caminho)
                else:
                    if anonimizar:
                        avisos.append(
                            "A gravação foi transcrita pelo Gemini a partir do arquivo original; "
                            "a anonimização vale só para a análise do texto."
                        )
                    transcricao = obter_transcricao(caminho)
        ata = analisar_reuniao(
            transcricao, arquivo_origem=nome, data_reuniao=data_reuniao, anonimizar=anonimizar
        )
    except AgenteError as erro:
        raise ServicoError(mensagem_de_erro_da_analise(erro)) from None
    situacao = database.situacao_da_transcricao(transcricao)
    ata_id, status = situacao if situacao else (None, None)
    resultado = ResultadoAnalise(ata, ata_id, status, avisos, emails, transcricao=transcricao)
    if ata_id is None:
        return resultado
    if emails:
        try:
            revisao.definir_destinatarios(ata_id, emails, por, na_criacao=True)
        except database.RevisaoError as erro:
            resultado.avisos.append(_limpo(f"Destinatários não gravados: {erro}"))
    if aprovar_e_enviar:
        if status == database.REVISAO_RASCUNHO:
            registro = revisao.aprovar_sem_revisao(ata_id, por)
            resultado.status_revisao = registro.status_revisao
            resultado.aprovacao = _acoes_da_aprovacao(registro, False, producao, por)
        else:
            resultado.avisos.append(
                f"A ata #{ata_id} não era rascunho ({status}): não foi aprovada de novo nem "
                "enviada. Para mandar o e-mail outra vez, use 'Reenviar e-mail' em Minhas atas."
            )
    return resultado
