"""Follow-up automático: cobra por e-mail os responsáveis por tarefas vencidas.

Fluxo: o Agendador de Tarefas do Windows roda `python src/main.py followup`;
este módulo seleciona as tarefas vencidas, agrupa por responsável e envia um
único POST ao webhook do n8n (FOLLOWUP_WEBHOOK_URL), que monta e envia um
e-mail por responsável.

Quais tarefas são cobradas:
- só as vencidas: pendente ou em andamento, com `prazo_data` anterior a hoje
  (`database.tarefas_vencidas`). Concluídas e canceladas nunca são cobradas;
- **tarefas sem `prazo_data` nunca são cobradas**: sem data não há atraso
  (prazos vagos como "em breve" ficam só como texto);
- não cobradas nos últimos FOLLOWUP_INTERVALO_DIAS dias (padrão 2), para não
  virar spam;
- com responsável mapeado em config/responsaveis.json (nome → e-mail,
  comparado sem acento e caixa). Sem e-mail (ou sem responsável), a tarefa
  não é cobrada e aparece no aviso do resumo e do log.

Modo de envio:
- teste (padrão quando FOLLOWUP_EMAIL_TESTE existe): todos os e-mails vão
  para esse endereço, e o assunto indica quem receberia de verdade. As
  tarefas não são marcadas como cobradas, para o teste não segurar a
  cobrança real;
- produção (só com `--producao`): cada responsável recebe o seu;
- sem FOLLOWUP_EMAIL_TESTE e sem `--producao`: nada é enviado.

As tarefas só são marcadas como cobradas (`ultimo_followup_em`,
`total_followups`) depois que o n8n responde com sucesso (HTTP 2xx). Cada
execução vai para data/followup.log, com os e-mails mascarados, e para a
auditoria (evento `followup_executado`: só contagens e destinos mascarados).
Só entram tarefas de atas aprovadas (`database.tarefas_vencidas`).
"""

import json
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import requests
import ambiente

import auditoria
import database
from database import TarefaRegistrada
from datas import data_iso, formatar_br
from similaridade import palavras

_RAIZ = Path(__file__).resolve().parent.parent
ARQUIVO_RESPONSAVEIS = _RAIZ / "config" / "responsaveis.json"

VAR_WEBHOOK = "FOLLOWUP_WEBHOOK_URL"
VAR_EMAIL_TESTE = "FOLLOWUP_EMAIL_TESTE"
VAR_INTERVALO = "FOLLOWUP_INTERVALO_DIAS"
WEBHOOK_PADRAO = "http://127.0.0.1:5678/webhook/followup"
INTERVALO_PADRAO = 2
TIMEOUT_SEGUNDOS = 15

MODO_TESTE = "teste"
MODO_PRODUCAO = "producao"


class FollowupError(Exception):
    """Erro previsível do follow-up, com mensagem pronta (sem e-mails completos)."""


# ── Configuração ──────────────────────────────────────────────────────────


def _carregar_env() -> None:
    """Lê o .env (nunca no modo demonstração: veja ambiente.py). Os testes trocam."""
    ambiente.carregar_env()


@dataclass(frozen=True)
class ConfigFollowup:
    webhook_url: str
    email_teste: str | None = field(default=None, repr=False)
    intervalo_dias: int = INTERVALO_PADRAO


def carregar_config() -> ConfigFollowup:
    _carregar_env()
    texto = os.getenv(VAR_INTERVALO, "").strip()
    try:
        intervalo = int(texto) if texto else INTERVALO_PADRAO
    except ValueError:
        raise FollowupError(f"{VAR_INTERVALO} precisa ser um número inteiro de dias.") from None
    if intervalo < 0:
        raise FollowupError(f"{VAR_INTERVALO} não pode ser negativo.")
    return ConfigFollowup(
        webhook_url=os.getenv(VAR_WEBHOOK, "").strip() or WEBHOOK_PADRAO,
        email_teste=os.getenv(VAR_EMAIL_TESTE, "").strip() or None,
        intervalo_dias=intervalo,
    )


def chave_nome(nome: str | None) -> str:
    """Nome comparável: sem acento, caixa, pontuação e espaços extras."""
    return " ".join(palavras(nome))


def carregar_responsaveis(caminho: Path | None = None) -> dict[str, str]:
    """config/responsaveis.json como {chave_nome: e-mail}.

    Chaves que começam com "_" são comentários. Arquivo ausente vale como
    mapeamento vazio (ninguém recebe cobrança).
    """
    caminho = caminho or ARQUIVO_RESPONSAVEIS
    if not caminho.is_file():
        return {}
    try:
        dados = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as erro:
        raise FollowupError(f"Não foi possível ler {caminho.name}: {type(erro).__name__}.") from None
    if not isinstance(dados, dict):
        raise FollowupError(f"{caminho.name} precisa ser um objeto JSON {{\"Nome\": \"e-mail\"}}.")
    return {
        chave_nome(nome): str(email).strip()
        for nome, email in dados.items()
        if not str(nome).startswith("_") and str(email or "").strip() and chave_nome(nome)
    }


def mascarar_email(email: str | None) -> str:
    """"fulano@exemplo.com" → "f***@exemplo.com"."""
    if not email or "@" not in email:
        return "***"
    usuario, dominio = email.rsplit("@", 1)
    return f"{usuario[:1]}***@{dominio}"


# ── Seleção e agrupamento ─────────────────────────────────────────────────


@dataclass(frozen=True)
class ItemCobranca:
    tarefa: TarefaRegistrada
    dias_atraso: int


@dataclass
class GrupoCobranca:
    responsavel: str
    email_real: str
    itens: list[ItemCobranca] = field(default_factory=list)


@dataclass
class PlanoFollowup:
    hoje: date
    modo: str | None  # MODO_TESTE, MODO_PRODUCAO ou None (sem destino definido)
    email_teste: str | None = field(default=None, repr=False)
    grupos: list[GrupoCobranca] = field(default_factory=list)
    sem_email: dict[str, int] = field(default_factory=dict)  # responsável → tarefas
    cobradas_recentemente: int = 0

    @property
    def total_tarefas(self) -> int:
        return sum(len(g.itens) for g in self.grupos)

    def destino(self, grupo: GrupoCobranca) -> str:
        return self.email_teste if self.modo == MODO_TESTE else grupo.email_real


def _cobrada_recentemente(tarefa: TarefaRegistrada, hoje: date, intervalo: int) -> bool:
    if not tarefa.ultimo_followup_em or intervalo <= 0:
        return False
    try:
        ultimo = datetime.fromisoformat(tarefa.ultimo_followup_em).date()
    except ValueError:
        return False
    return hoje - ultimo < timedelta(days=intervalo)


def planejar(
    hoje: date,
    producao: bool,
    config: ConfigFollowup,
    responsaveis: dict[str, str],
) -> PlanoFollowup:
    """O que seria enviado hoje, sem chamar o n8n nem gravar nada."""
    modo = MODO_PRODUCAO if producao else (MODO_TESTE if config.email_teste else None)
    plano = PlanoFollowup(hoje=hoje, modo=modo, email_teste=config.email_teste)
    grupos: dict[str, GrupoCobranca] = {}
    nomes_sem_email: dict[str, str] = {}
    for tarefa in database.tarefas_vencidas(hoje):
        prazo = data_iso(tarefa.prazo_data)
        if prazo is None:  # defensivo: sem data válida, nunca é cobrada
            continue
        if _cobrada_recentemente(tarefa, hoje, config.intervalo_dias):
            plano.cobradas_recentemente += 1
            continue
        chave = chave_nome(tarefa.responsavel)
        email = responsaveis.get(chave) if chave else None
        if not email:
            # Agrupa grafias do mesmo nome ("Júlia", "julia") numa entrada só.
            nome = nomes_sem_email.setdefault(chave, tarefa.responsavel or "(sem responsável)")
            plano.sem_email[nome] = plano.sem_email.get(nome, 0) + 1
            continue
        grupo = grupos.setdefault(chave, GrupoCobranca(tarefa.responsavel, email))
        grupo.itens.append(ItemCobranca(tarefa, (hoje - prazo).days))
    for grupo in grupos.values():
        grupo.itens.sort(key=lambda item: (-item.dias_atraso, item.tarefa.id))
    plano.grupos = sorted(grupos.values(), key=lambda g: chave_nome(g.responsavel))
    return plano


# ── Payload para o n8n ────────────────────────────────────────────────────


def assunto(grupo: GrupoCobranca, modo: str | None) -> str:
    total = len(grupo.itens)
    texto = f"Tarefas vencidas: {total} pendência{'s' if total != 1 else ''}"
    if modo == MODO_TESTE:
        return f"[TESTE · seria para {grupo.responsavel} <{grupo.email_real}>] {texto}"
    return texto


def _reuniao(tarefa: TarefaRegistrada) -> str:
    titulo = tarefa.tipo_reuniao or "Reunião"
    data = f" de {tarefa.data_reuniao}" if tarefa.data_reuniao else ""
    return f"{titulo}{data} ({tarefa.arquivo_origem})"


def montar_payload(plano: PlanoFollowup) -> dict:
    """JSON enviado ao n8n: uma entrada em `cobrancas` por responsável."""
    cobrancas = []
    for grupo in plano.grupos:
        cobranca = {
            "responsavel": grupo.responsavel,
            "email": plano.destino(grupo),
            "assunto": assunto(grupo, plano.modo),
            "total": len(grupo.itens),
            "tarefas": [
                {
                    "id": item.tarefa.id,
                    "descricao": item.tarefa.descricao,
                    "prazo": formatar_br(data_iso(item.tarefa.prazo_data)),
                    "prazo_original": item.tarefa.prazo,
                    "dias_atraso": item.dias_atraso,
                    "status": item.tarefa.status.value,
                    "reuniao": _reuniao(item.tarefa),
                    "trello_url": item.tarefa.trello_url,
                }
                for item in grupo.itens
            ],
        }
        if plano.modo == MODO_TESTE:
            cobranca["destinatario_real"] = grupo.email_real
        cobrancas.append(cobranca)
    return {
        "modo": plano.modo,
        "hoje": formatar_br(plano.hoje),
        "gerado_em": datetime.now().isoformat(timespec="seconds"),
        "cobrancas": cobrancas,
    }


# ── Execução ──────────────────────────────────────────────────────────────


@dataclass
class RelatorioFollowup:
    plano: PlanoFollowup
    simulado: bool
    enviado: bool = False
    marcadas: int = 0
    erro: str | None = None


def registrar_log(linha: str) -> None:
    """Anexa a data/followup.log; falha ao gravar o log não interrompe nada."""
    arquivo = database.caminho().parent / "followup.log"
    try:
        arquivo.parent.mkdir(parents=True, exist_ok=True)
        with arquivo.open("a", encoding="utf-8") as saida:
            saida.write(f"{datetime.now().isoformat(timespec='seconds')}  {linha}\n")
    except OSError:
        pass


def _resumo_para_log(relatorio: RelatorioFollowup) -> str:
    plano = relatorio.plano
    partes = [
        f"modo={plano.modo or 'indefinido'}",
        f"hoje={plano.hoje.isoformat()}",
        "simulado" if relatorio.simulado else ("enviado" if relatorio.enviado else "nao_enviado"),
        f"responsaveis={len(plano.grupos)}",
        f"tarefas={plano.total_tarefas}",
        f"marcadas={relatorio.marcadas}",
        f"recentes={plano.cobradas_recentemente}",
    ]
    if plano.grupos:
        destinos = ", ".join(
            f"{g.responsavel}->{mascarar_email(plano.destino(g))}({len(g.itens)})"
            for g in plano.grupos
        )
        partes.append(f"destinos=[{destinos}]")
    if plano.sem_email:
        sem = ", ".join(f"{nome}({n})" for nome, n in plano.sem_email.items())
        partes.append(f"AVISO sem_email=[{sem}]")
    if relatorio.erro:
        partes.append(f"ERRO {relatorio.erro}")
    return " ".join(partes)


def _auditar(relatorio: RelatorioFollowup) -> None:
    """Evento `followup_executado`: contagens e destinos mascarados, sem nomes."""
    plano = relatorio.plano
    auditoria.registrar(
        auditoria.FOLLOWUP_EXECUTADO, "followup", None,
        {
            "modo": plano.modo,
            "hoje": plano.hoje.isoformat(),
            "enviado": relatorio.enviado,
            "responsaveis": len(plano.grupos),
            "tarefas": plano.total_tarefas,
            "marcadas": relatorio.marcadas,
            "cobradas_recentemente": plano.cobradas_recentemente,
            "sem_email": sum(plano.sem_email.values()),
            "destinos": sorted({mascarar_email(plano.destino(g)) for g in plano.grupos}),
            "erro": relatorio.erro,
        },
    )


def _motivo_da_falha(erro: requests.RequestException) -> str:
    if isinstance(erro, requests.Timeout):
        return f"o n8n não respondeu em {TIMEOUT_SEGUNDOS} segundos"
    if isinstance(erro, requests.ConnectionError):
        return "não houve conexão com o webhook do n8n (o n8n está rodando?)"
    if isinstance(erro, requests.HTTPError) and erro.response is not None:
        return f"o n8n respondeu com o erro HTTP {erro.response.status_code}"
    return f"falha na requisição ao n8n ({type(erro).__name__})"


def executar(
    hoje: date | None = None,
    producao: bool = False,
    simular: bool = False,
    config: ConfigFollowup | None = None,
    responsaveis: dict[str, str] | None = None,
) -> RelatorioFollowup:
    """Seleciona, agrupa e (fora da simulação) envia as cobranças ao n8n.

    Levanta FollowupError se não há destino definido (sem FOLLOWUP_EMAIL_TESTE
    e sem `producao`) e não é simulação. Falha no n8n fica em `erro`, e nenhuma
    tarefa é marcada como cobrada.
    """
    hoje = hoje or date.today()
    config = config or carregar_config()
    responsaveis = carregar_responsaveis() if responsaveis is None else responsaveis
    plano = planejar(hoje, producao, config, responsaveis)
    relatorio = RelatorioFollowup(plano=plano, simulado=simular)

    if simular:
        return relatorio  # nada é enviado nem gravado, nem no log
    ambiente.exigir_fora_da_demo("Envio do follow-up (n8n)")
    if plano.modo is None:
        raise FollowupError(
            f"Defina {VAR_EMAIL_TESTE} no .env para enviar em modo teste, ou use "
            "--producao para cobrar os responsáveis de verdade."
        )
    if not plano.grupos:
        registrar_log(_resumo_para_log(relatorio))
        _auditar(relatorio)
        return relatorio

    try:
        resposta = requests.post(
            config.webhook_url, json=montar_payload(plano), timeout=TIMEOUT_SEGUNDOS
        )
        resposta.raise_for_status()
    except requests.RequestException as erro:
        relatorio.erro = _motivo_da_falha(erro)
        registrar_log(_resumo_para_log(relatorio))
        _auditar(relatorio)
        return relatorio

    relatorio.enviado = True
    if plano.modo == MODO_PRODUCAO:
        momento = datetime.combine(hoje, datetime.now().time()).isoformat(timespec="seconds")
        ids = [item.tarefa.id for grupo in plano.grupos for item in grupo.itens]
        relatorio.marcadas = database.registrar_followup(ids, momento)
    registrar_log(_resumo_para_log(relatorio))
    _auditar(relatorio)
    return relatorio
