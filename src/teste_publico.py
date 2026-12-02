"""Demo de teste (demo_teste/streamlit_app.py): a lógica, sem Streamlit.

O visitante envia uma reunião de teste e vê a transcrição e a ata. Aqui
ficam as regras, para os testes cobrirem cada uma:

- Código de acesso: só em st.secrets (seção [demo_teste]); comparado com
  `hmac.compare_digest`; `TENTATIVAS_MAXIMAS` erros bloqueiam a sessão.
- Isolamento: cada sessão tem a própria pasta temporária (tempfile) com o
  próprio SQLite; o banco do repositório nunca é usado. "Apagar meus dados"
  ou `INATIVIDADE_SEGUNDOS` sem uso apagam a pasta inteira.
- Limites: tamanho do arquivo, duração do áudio/vídeo (lida no cabeçalho,
  antes de qualquer chamada à API), tamanho do texto, reuniões por sessão
  e um teto diário global, em memória (zera ao reiniciar o processo).
- Sem conteúdo nos logs: `sem_saida_de_conteudo()` cala o que o agente
  imprime (nomes, trechos) só na thread da sessão que está processando.
"""

from __future__ import annotations

import hmac
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Mapping
from contextvars import ContextVar
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

import ambiente
import database

SECAO_SECRETS = "demo_teste"
BANNER = "Demonstração. Não envie dados confidenciais ou de terceiros. Nada é guardado após a sessão."

TAMANHO_MAXIMO_MB = 25
DURACAO_MAXIMA_MINUTOS = 10
TEXTO_MAXIMO_CARACTERES = 60_000  # ≈ 1 h de reunião transcrita
REUNIOES_POR_SESSAO = 3
TETO_DIARIO_PADRAO = 30
TENTATIVAS_MAXIMAS = 5
INATIVIDADE_SEGUNDOS = 30 * 60
PREFIXO_PASTA = "agenteht_teste_"

EXTENSOES_TEXTO = {".txt"}
EXTENSOES_TEAMS = {".vtt", ".docx"}
EXTENSOES_AUDIO = {".mp3", ".wav", ".m4a", ".ogg"}
EXTENSOES_VIDEO = {".mp4", ".mov", ".mkv", ".webm"}
EXTENSOES_ACEITAS = EXTENSOES_TEXTO | EXTENSOES_TEAMS | EXTENSOES_AUDIO | EXTENSOES_VIDEO

TEXTO_NAO_IDENTIFICADO = "não identificado"


class LimiteAtingido(Exception):
    """Mensagem pronta para o visitante (português simples, sem detalhe técnico)."""


# ── Configuração (st.secrets) ─────────────────────────────────────────────


@dataclass(frozen=True)
class ConfigTeste:
    codigos: tuple[str, ...] = field(repr=False)
    chave_api: str = field(repr=False)
    teto_diario: int = TETO_DIARIO_PADRAO
    reunioes_por_sessao: int = REUNIOES_POR_SESSAO


def config_dos_secrets(secrets: Mapping | None) -> ConfigTeste | None:
    """Lê a seção [demo_teste] dos secrets. Sem códigos ou sem chave: None
    (a demo não abre). Uma seção, e não chaves soltas na raiz, porque o
    Streamlit Cloud expõe as chaves da raiz como variáveis de ambiente."""
    try:
        secao = secrets.get(SECAO_SECRETS) if secrets is not None else None
    except Exception:  # noqa: BLE001 - sem arquivo de secrets
        return None
    if not secao:
        return None
    codigos = secao.get("codigos_acesso") or ()
    if isinstance(codigos, str):
        codigos = [codigos]
    codigos = tuple(c.strip() for c in codigos if isinstance(c, str) and c.strip())
    chave = str(secao.get("gemini_api_key") or "").strip()
    if not codigos or not chave:
        return None

    def inteiro(nome, padrao):
        try:
            valor = int(secao.get(nome, padrao))
        except (TypeError, ValueError):
            return padrao
        return valor if valor > 0 else padrao

    return ConfigTeste(codigos, chave, inteiro("teto_diario", TETO_DIARIO_PADRAO),
                       inteiro("reunioes_por_sessao", REUNIOES_POR_SESSAO))


# ── Código de acesso ──────────────────────────────────────────────────────


def codigo_valido(digitado: str, codigos: tuple[str, ...]) -> bool:
    """Compara com todos os códigos em tempo constante (hmac.compare_digest)."""
    alvo = (digitado or "").strip().encode("utf-8")
    valido = False
    for codigo in codigos:
        valido |= hmac.compare_digest(alvo, codigo.encode("utf-8"))
    return valido and bool(alvo)


@dataclass
class ControleAcesso:
    """Estado do acesso de uma sessão (fica em st.session_state)."""

    tentativas: int = 0
    liberado: bool = False

    @property
    def bloqueado(self) -> bool:
        return not self.liberado and self.tentativas >= TENTATIVAS_MAXIMAS

    @property
    def restantes(self) -> int:
        return max(0, TENTATIVAS_MAXIMAS - self.tentativas)

    def tentar(self, digitado: str, codigos: tuple[str, ...]) -> bool:
        if self.liberado:
            return True
        if self.bloqueado:
            return False
        if codigo_valido(digitado, codigos):
            self.liberado = True
            return True
        self.tentativas += 1
        return False


# ── Teto diário global (em memória) ───────────────────────────────────────


class TetoDiario:
    def __init__(self) -> None:
        self._trava = threading.Lock()
        self._dia: date | None = None
        self._usadas = 0

    def _hoje(self) -> date:
        return datetime.now(timezone.utc).date()

    def reservar(self, teto: int) -> None:
        with self._trava:
            hoje = self._hoje()
            if self._dia != hoje:
                self._dia, self._usadas = hoje, 0
            if self._usadas >= teto:
                raise LimiteAtingido(
                    "A demonstração atingiu o limite de reuniões de hoje. Tente de novo amanhã.")
            self._usadas += 1

    def usadas(self) -> int:
        with self._trava:
            return self._usadas if self._dia == self._hoje() else 0

    def zerar(self) -> None:  # testes
        with self._trava:
            self._dia, self._usadas = None, 0


TETO = TetoDiario()


# ── Sessões isoladas ──────────────────────────────────────────────────────


@dataclass
class SessaoTeste:
    pasta: Path
    ultimo_uso: float
    reunioes: int = 0

    @property
    def banco(self) -> Path:
        return self.pasta / "agenteht.db"

    @property
    def entrada(self) -> Path:
        return self.pasta / "entrada"


_SESSOES: dict[str, SessaoTeste] = {}
_TRAVA_SESSOES = threading.Lock()
# ContextVar (e não threading.local): o asyncio copia o contexto para as tarefas
# e para asyncio.to_thread, então a ferramenta de histórico do agente enxerga a sessão.
_ID_ATUAL: ContextVar[str | None] = ContextVar("agenteht_teste_sessao", default=None)


def sessao(id_sessao: str, agora: float | None = None) -> SessaoTeste:
    """A sessão (criada no 1º acesso, numa pasta temporária própria)."""
    agora = time.monotonic() if agora is None else agora
    with _TRAVA_SESSOES:
        atual = _SESSOES.get(id_sessao)
        if atual is None or not atual.pasta.is_dir():
            pasta = Path(tempfile.mkdtemp(prefix=PREFIXO_PASTA))
            atual = _SESSOES[id_sessao] = SessaoTeste(pasta, agora)
        atual.ultimo_uso = agora
        return atual


def apagar_sessao(id_sessao: str) -> bool:
    """Apaga a pasta da sessão (banco, transcrições, arquivos enviados)."""
    with _TRAVA_SESSOES:
        atual = _SESSOES.pop(id_sessao, None)
    if atual is None:
        return False
    shutil.rmtree(atual.pasta, ignore_errors=True)
    return not atual.pasta.exists()


def podar_sessoes(agora: float | None = None) -> list[str]:
    """Apaga as sessões sem uso há mais de INATIVIDADE_SEGUNDOS."""
    agora = time.monotonic() if agora is None else agora
    with _TRAVA_SESSOES:
        velhas = [i for i, s in _SESSOES.items() if agora - s.ultimo_uso > INATIVIDADE_SEGUNDOS]
    for id_sessao in velhas:
        apagar_sessao(id_sessao)
    return velhas


def podar_pastas_orfas(base: Path | None = None, agora: float | None = None) -> int:
    """Pastas de sessões de um processo anterior (reinício) com mais de
    INATIVIDADE_SEGUNDOS: apagadas. Devolve quantas."""
    base = Path(base or tempfile.gettempdir())
    agora = time.time() if agora is None else agora
    with _TRAVA_SESSOES:
        em_uso = {s.pasta.resolve() for s in _SESSOES.values()}
    apagadas = 0
    for pasta in base.glob(PREFIXO_PASTA + "*"):
        try:
            velha = agora - pasta.stat().st_mtime > INATIVIDADE_SEGUNDOS
        except OSError:
            continue
        if pasta.is_dir() and velha and pasta.resolve() not in em_uso:
            shutil.rmtree(pasta, ignore_errors=True)
            apagadas += 1
    return apagadas


def sessoes() -> dict[str, SessaoTeste]:
    with _TRAVA_SESSOES:
        return dict(_SESSOES)


@contextmanager
def na_sessao(id_sessao: str):
    """O banco usado pelos módulos (database.caminho) é o desta sessão."""
    marca = _ID_ATUAL.set(id_sessao)
    try:
        yield sessao(id_sessao)
    finally:
        _ID_ATUAL.reset(marca)


_BANCO_FORA_DE_SESSAO = Path(tempfile.gettempdir()) / f"{PREFIXO_PASTA}sem_sessao_{uuid.uuid4().hex}.db"


def _banco_da_sessao_atual() -> Path:
    id_sessao = _ID_ATUAL.get()
    if id_sessao:
        return sessao(id_sessao).banco
    # Fora de uma sessão nada deveria tocar o banco; se tocar, nunca é o do repositório.
    return _BANCO_FORA_DE_SESSAO


_ORIGINAIS: dict = {}


def ativar() -> None:
    """Liga a demo de teste neste processo (chamado pelo demo_teste/streamlit_app.py)."""
    ambiente.travar_teste()
    os.environ["AGENTEHT_REVISAO"] = "1"  # ata nasce rascunho: nada tem efeito fora da tela
    database.definir_resolvedor(_banco_da_sessao_atual)
    _bloquear_requests()


def desativar() -> None:
    """Desfaz `ativar` e apaga todas as sessões (testes)."""
    for id_sessao in list(sessoes()):
        apagar_sessao(id_sessao)
    database.definir_resolvedor(None)
    import requests

    if "requests" in _ORIGINAIS:
        requests.Session.request = _ORIGINAIS.pop("requests")
    TETO.zerar()


def _bloquear_requests() -> None:
    """n8n, Trello e e-mail usam `requests`; o Gemini usa httpx (openai e
    google-genai). Na demo de teste, `requests` nunca sai da máquina."""
    import requests

    def bloqueado(*args, **kwargs):
        raise requests.ConnectionError("indisponível na demonstração de teste")

    _ORIGINAIS.setdefault("requests", requests.Session.request)
    requests.Session.request = bloqueado


# ── Limites de entrada ────────────────────────────────────────────────────


def tipo_do_arquivo(nome: str) -> str:
    sufixo = Path(nome).suffix.lower()
    if sufixo in EXTENSOES_TEXTO:
        return "texto"
    if sufixo in EXTENSOES_TEAMS:
        return "teams"
    if sufixo in EXTENSOES_AUDIO:
        return "audio"
    if sufixo in EXTENSOES_VIDEO:
        return "video"
    raise LimiteAtingido(
        "Formato não aceito. Envie .txt, .vtt ou .docx do Teams, áudio (.mp3, .wav, .m4a, .ogg) "
        "ou vídeo curto (.mp4, .mov, .mkv, .webm).")


def validar_tamanho(tamanho_bytes: int) -> None:
    if tamanho_bytes > TAMANHO_MAXIMO_MB * 1024 * 1024:
        raise LimiteAtingido(
            f"Arquivo grande demais. Envie até {TAMANHO_MAXIMO_MB} MB. Para gravações, prefira "
            "só o áudio (.mp3 ou .m4a): ele é bem menor que o vídeo.")
    if tamanho_bytes == 0:
        raise LimiteAtingido("O arquivo está vazio.")


def validar_texto(texto: str) -> str:
    texto = (texto or "").strip()
    if len(texto) > TEXTO_MAXIMO_CARACTERES:
        raise LimiteAtingido(
            f"Transcrição longa demais: {len(texto):,} caracteres. O máximo nesta demonstração é "
            f"{TEXTO_MAXIMO_CARACTERES:,}.".replace(",", "."))
    if not texto:
        raise LimiteAtingido("O arquivo não tem texto.")
    return texto


_RE_DURACAO = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")


def duracao_em_segundos(caminho: Path) -> float | None:
    """Duração lida pelo ffmpeg só no cabeçalho (sem decodificar e sem API)."""
    import imageio_ffmpeg

    try:
        saida = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-hide_banner", "-i", str(caminho)],
                               capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    m = _RE_DURACAO.search(saida.stderr.decode("utf-8", errors="replace"))
    if not m:
        return None
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


def validar_duracao(caminho: Path) -> float:
    segundos = duracao_em_segundos(caminho)
    if segundos is None:
        raise LimiteAtingido(
            "Não consegui ler a duração dessa gravação. Envie um áudio .mp3 ou .m4a de até "
            f"{DURACAO_MAXIMA_MINUTOS} minutos.")
    if segundos > DURACAO_MAXIMA_MINUTOS * 60:
        raise LimiteAtingido(
            f"Gravação longa demais ({segundos / 60:.0f} min). O máximo é {DURACAO_MAXIMA_MINUTOS} minutos. "
            "Corte um trecho e envie só o áudio (.mp3 ou .m4a).")
    return segundos


def reservar_reuniao(atual: SessaoTeste, config: ConfigTeste) -> None:
    """Conta a reunião na sessão e no teto diário, antes de chamar a API."""
    if atual.reunioes >= config.reunioes_por_sessao:
        raise LimiteAtingido(
            f"Você já enviou {config.reunioes_por_sessao} reuniões nesta sessão, o máximo da demonstração. "
            "Clique em \"Apagar meus dados\" para começar de novo.")
    TETO.reservar(config.teto_diario)
    atual.reunioes += 1


# ── Erros amigáveis ───────────────────────────────────────────────────────


def mensagem_amigavel(erro: BaseException) -> str:
    """Nunca mostra o texto bruto do erro (pode ter detalhes internos)."""
    if isinstance(erro, LimiteAtingido):
        return str(erro)
    texto = str(erro).casefold()
    if any(p in texto for p in ("429", "cota", "quota", "resource_exhausted", "rate limit")):
        return ("O modelo de IA atingiu o limite de uso agora. Espere alguns minutos e tente de novo "
                "(se repetir, o limite do dia acabou).")
    if any(p in texto for p in ("503", "unavailable", "overloaded", "indisponível", "instável", "500")):
        return "O modelo de IA está instável no momento. Tente de novo em alguns minutos."
    if any(p in texto for p in ("conectar", "connection", "timeout", "timed out")):
        return "Não foi possível falar com o modelo de IA agora. Tente de novo em instantes."
    if any(p in texto for p in ("utf-8", "decode", "docx", "vtt", "não foi possível extrair", "trilha de áudio")):
        return "Não consegui ler esse arquivo. Confira se ele abre normalmente e tente de novo."
    return "Algo deu errado ao processar a reunião. Tente de novo ou envie outro arquivo."


# ── Saída do agente fora dos logs ─────────────────────────────────────────


class _Roteador(io.TextIOBase):
    """Repassa ao fluxo original, exceto nas threads em `sem_saida_de_conteudo`."""

    def __init__(self, original):
        self.original = original

    def write(self, texto):
        if _MUDO.get():
            return len(texto)
        return self.original.write(texto)

    def flush(self):
        if not _MUDO.get():
            self.original.flush()


_MUDO: ContextVar[bool] = ContextVar("agenteht_teste_mudo", default=False)
_TRAVA_SAIDA = threading.Lock()
_SAIDA = {"usos": 0, "stdout": None, "stderr": None}


@contextmanager
def sem_saida_de_conteudo():
    """O agente imprime nomes e trechos (avisos de guardrail, progresso): na
    demo de teste isso não pode ir para os logs da nuvem. Cala só a thread
    atual; as outras sessões seguem normais."""
    with _TRAVA_SAIDA:
        if _SAIDA["usos"] == 0:
            _SAIDA["stdout"], _SAIDA["stderr"] = sys.stdout, sys.stderr
            sys.stdout, sys.stderr = _Roteador(sys.stdout), _Roteador(sys.stderr)
        _SAIDA["usos"] += 1
    marca = _MUDO.set(True)
    try:
        yield
    finally:
        _MUDO.reset(marca)
        with _TRAVA_SAIDA:
            _SAIDA["usos"] -= 1
            if _SAIDA["usos"] == 0:
                sys.stdout, sys.stderr = _SAIDA["stdout"], _SAIDA["stderr"]


# ── Processamento ─────────────────────────────────────────────────────────


@dataclass
class Resultado:
    transcricao: str
    ata: object  # models.Ata, com "não identificado" no lugar de responsáveis anulados
    html: str
    responsaveis_removidos: list[str]
    assunto_email: str
    tipo: str


def _texto_do_arquivo(caminho: Path, tipo: str) -> str:
    if tipo == "texto":
        dados = caminho.read_bytes()
        try:
            return dados.decode("utf-8-sig")
        except UnicodeDecodeError:
            return dados.decode("latin-1")
    from importar_teams import converter

    return converter(caminho)


def preparar_entrada(atual: SessaoTeste, nome: str, dados: bytes) -> tuple[Path, str]:
    """Valida formato e tamanho e grava o arquivo na pasta da sessão (com um
    nome gerado, nunca o do visitante). Devolve (caminho, tipo)."""
    tipo = tipo_do_arquivo(nome)
    validar_tamanho(len(dados))
    atual.entrada.mkdir(parents=True, exist_ok=True)
    caminho = atual.entrada / f"{uuid.uuid4().hex}{Path(nome).suffix.lower()}"
    caminho.write_bytes(dados)
    return caminho, tipo


def processar(id_sessao: str, nome: str, dados: bytes, config: ConfigTeste,
              ao_avancar=lambda etapa: None) -> Resultado:
    """Entrada → (transcrição) → guardrail de entrada → análise → ata/HTML.

    Todos os limites são conferidos antes de qualquer chamada à API. O
    arquivo enviado é apagado no fim, com ou sem erro. Levanta
    LimiteAtingido (mensagem pronta) ou o erro original (use
    `mensagem_amigavel`)."""
    from agent import analisar_reuniao
    from exportar_html import gerar_html
    from guardrails import verificar_transcricao
    from notificacao import assunto_base

    with na_sessao(id_sessao) as atual, sem_saida_de_conteudo():
        caminho, tipo = preparar_entrada(atual, nome, dados)
        try:
            if tipo in ("audio", "video"):
                validar_duracao(caminho)
                reservar_reuniao(atual, config)
                ao_avancar("transcrevendo")
                from transcricao import transcrever

                texto = validar_texto(transcrever(caminho))
            else:
                texto = validar_texto(_texto_do_arquivo(caminho, tipo))
                # Guardrail de entrada antes de gastar cota (o agente roda de novo lá dentro).
                if motivo := verificar_transcricao(texto):
                    raise GuardrailEntrada(motivo, texto)
                reservar_reuniao(atual, config)
            if tipo in ("audio", "video") and (motivo := verificar_transcricao(texto)):
                raise GuardrailEntrada(motivo, texto)
            ao_avancar("analisando")
            relatorio: dict = {}
            ata = analisar_reuniao(texto, arquivo_origem=Path(nome).name, relatorio=relatorio)
            removidos = relatorio.get("responsaveis_removidos", [])
            exibida = ata.model_copy(deep=True)
            for tarefa in exibida.tarefas:
                if not (tarefa.responsavel or "").strip():
                    tarefa.responsavel = TEXTO_NAO_IDENTIFICADO
            ao_avancar("montando")
            html = gerar_html(exibida, Path(nome).name, rascunho=False)
            return Resultado(texto, exibida, html, removidos, assunto_base(exibida), tipo)
        finally:
            caminho.unlink(missing_ok=True)
            atual.ultimo_uso = time.monotonic()


def resultado_de_exemplo() -> Resultado:
    """A ata de exemplo, pronta (dados fictícios): sem API e sem contar nos limites."""
    import demo
    from exportar_html import gerar_html
    from notificacao import assunto_base

    ata = demo.ata_de_exemplo()
    return Resultado(demo.TRANSCRICAO_EXEMPLO.strip(), ata, gerar_html(ata, "reuniao_exemplo.txt"), [],
                     assunto_base(ata), "exemplo")


class GuardrailEntrada(LimiteAtingido):
    """O guardrail de entrada barrou o texto (não é uma reunião)."""

    def __init__(self, motivo: str, transcricao: str = ""):
        super().__init__(
            "O guardrail de entrada barrou o arquivo: o texto não parece uma transcrição de reunião "
            f"({motivo}). Nenhuma análise foi feita. Envie uma reunião com falas no formato \"Nome: fala\".")
        self.motivo = motivo
        self.transcricao = transcricao
