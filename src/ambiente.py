"""Leitura do .env e trava do modo demonstração, num lugar só.

Todo módulo lê o .env por `carregar_env()` (nenhum outro importa o dotenv).
Com o modo demonstração travado (`travar_demo()`, chamado pela demo pública
e por `demo.ativar`), o .env nunca é lido e as variáveis de chave somem do
ambiente do processo: a demo funciona sem .env e sem nenhuma chave.

A demo vale pela variável de ambiente AGENTEHT_DEMO=1 (ou `--demo`, ou o
streamlit_app.py da raiz, que trava sem depender de variável). Ela não é
lida do .env: ler o .env para descobrir se é demo já seria ler o .env.

Sem dependência de outros módulos do projeto (é importado por todos).
"""

import os
from pathlib import Path

import dotenv

_RAIZ = Path(__file__).resolve().parent.parent
ARQUIVO_ENV = _RAIZ / ".env"  # os testes trocam por um caminho temporário
VAR_DEMO = "AGENTEHT_DEMO"
_VALORES_LIGADO = {"1", "true", "sim", "s", "yes", "on"}

# Nunca presentes num processo de demonstração.
VARIAVEIS_SENSIVEIS = (
    "GEMINI_API_KEY", "GOOGLE_API_KEY", "GEMINI_MODEL", "OPENAI_API_KEY", "ANTHROPIC_API_KEY",
    "TRELLO_API_KEY", "TRELLO_TOKEN", "TRELLO_LISTA_A_FAZER", "TRELLO_LISTA_EM_ANDAMENTO",
    "TRELLO_LISTA_CONCLUIDO", "TRELLO_ENVIO_AUTOMATICO",
    "N8N_WEBHOOK_URL", "FOLLOWUP_WEBHOOK_URL", "FOLLOWUP_EMAIL_TESTE",
    "AGENTEHT_EMAIL_TESTE", "AGENTEHT_EMAIL_PADRAO",
    "SMTP_PASSWORD", "SMTP_USER", "SMTP_HOST",
)

MENSAGEM_INDISPONIVEL = "indisponível na demonstração"


class IndisponivelNaDemo(RuntimeError):
    """Ação bloqueada no modo demonstração (upload, Gemini, Trello, n8n, e-mail,
    gravação em output/, exclusão, retenção)."""


_travado = False
# Demo de teste (demo_teste/): analisa reuniões de verdade, mas nunca lê o
# .env; a chave do modelo vem de st.secrets por `definir_chave_api`.
_teste_travado = False
_chave_api: str | None = None


def demo_pedido() -> bool:
    """AGENTEHT_DEMO=1 no ambiente do processo (nunca lido do .env)."""
    return os.getenv(VAR_DEMO, "").strip().casefold() in _VALORES_LIGADO


def demo_travado() -> bool:
    return _travado or demo_pedido()


def travar_demo() -> None:
    """Liga a demo neste processo: tira as chaves do ambiente e desliga o .env."""
    global _travado
    _travado = True
    os.environ[VAR_DEMO] = "1"
    for nome in VARIAVEIS_SENSIVEIS:
        os.environ.pop(nome, None)


def destravar_demo() -> None:
    """Só para os testes (a demo pública nunca destrava)."""
    global _travado, _teste_travado, _chave_api
    _travado = False
    _teste_travado = False
    _chave_api = None


def travar_teste() -> None:
    """Liga a demo de teste neste processo: o .env nunca é lido e as variáveis
    de chave saem do ambiente. Diferente de `travar_demo`, a análise e a
    transcrição continuam permitidas (com a chave de `definir_chave_api`)."""
    global _teste_travado
    _teste_travado = True
    for nome in VARIAVEIS_SENSIVEIS:
        os.environ.pop(nome, None)


def teste_travado() -> bool:
    return _teste_travado


def definir_chave_api(chave: str | None) -> None:
    """Chave do modelo vinda de fora do .env (st.secrets na demo de teste).
    Só fica na memória do processo, nunca no ambiente nem em disco."""
    global _chave_api
    _chave_api = (chave or "").strip() or None


def chave_api() -> str | None:
    return _chave_api


def carregar_env() -> bool:
    """Lê ARQUIVO_ENV sem sobrescrever o ambiente; na demo, não lê nada."""
    if demo_travado() or teste_travado():
        return False
    return dotenv.load_dotenv(ARQUIVO_ENV)


def exigir_fora_da_demo(acao: str) -> None:
    """Trava no nível do código: levanta IndisponivelNaDemo na demonstração."""
    if demo_travado():
        raise IndisponivelNaDemo(f"{acao}: {MENSAGEM_INDISPONIVEL}.")
