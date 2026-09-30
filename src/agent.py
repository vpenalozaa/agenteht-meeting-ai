"""Núcleo do agente: transforma uma transcrição em uma Ata validada.

Usa o OpenAI Agents SDK com o Gemini pelo endpoint compatível com a API da
OpenAI (caminho nativo do SDK para provedores não-OpenAI: `AsyncOpenAI` com
`base_url` + `OpenAIChatCompletionsModel`). O agente recebe o SYSTEM_PROMPT,
pode consultar o histórico com a tool `buscar_reuniao_anterior` e devolve
uma `Ata` validada pelo próprio SDK (`output_type=Ata`). Dois guardrails
(src/guardrails.py) barram textos que não são reunião antes de qualquer
chamada ao modelo e anulam (com aviso) responsáveis ausentes da transcrição.
"""

import math
import os
import re
import sys
from pathlib import Path

import openai
from agents import (
    Agent,
    AgentsException,
    InputGuardrailTripwireTriggered,
    MaxTurnsExceeded,
    ModelBehaviorError,
    ModelRetrySettings,
    ModelSettings,
    OpenAIChatCompletionsModel,
    RetryDecision,
    RetryPolicyContext,
    Runner,
    set_tracing_disabled,
)
from dotenv import load_dotenv

from guardrails import (
    MENSAGEM_ENTRADA_INVALIDA,
    ContextoAnalise,
    validar_entrada,
    validar_saida,
)
from models import Ata
from prompt import SYSTEM_PROMPT
from database import salvar_ata
from tools import buscar_reuniao_anterior

# Modelo padrão; pode ser sobrescrito no .env com GEMINI_MODEL.
MODELO_PADRAO = "gemini-3.8-flash"
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"

# Retry para erros transitórios da API: 503 (sobrecarga) e 429 (rate limit).
MAX_TENTATIVAS = 5
ESPERA_INICIAL_S = 2  # dobra a cada tentativa: 2s, 4s, 8s, 16s
CODIGOS_TRANSITORIOS = {429, 503}

# Chamadas ao modelo por análise: gerar a ata + eventuais buscas no histórico.
MAX_TURNOS = 6

_RAIZ = Path(__file__).resolve().parent.parent

# Sem chave da platform.openai.com não há para onde exportar traces.
set_tracing_disabled(True)


class AgenteError(RuntimeError):
    """Erro previsível do agente, com mensagem pronta para o usuário final."""


def _carregar_api_key() -> str:
    """Lê a GEMINI_API_KEY do .env na raiz do projeto."""
    load_dotenv(_RAIZ / ".env")
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise AgenteError(
            "GEMINI_API_KEY não configurada.\n"
            "  1. Copie .env.example para .env\n"
            "  2. Preencha GEMINI_API_KEY com sua chave\n"
            "  Obtenha uma chave gratuita em https://aistudio.google.com/apikey"
        )
    return api_key


def _texto_erro(erro: BaseException) -> str:
    """Mensagem + corpo do erro da API, onde o Gemini põe quotaId e retryDelay."""
    return f"{erro} {getattr(erro, 'body', '')}"


def _cota_diaria_esgotada(erro: BaseException) -> bool:
    """True se o 429 for de cota diária — esperar minutos não resolve."""
    return getattr(erro, "status_code", None) == 429 and "PerDay" in _texto_erro(erro)


def _retry_delay(erro: BaseException) -> int | None:
    """Espera sugerida pela API em `retryDelay` (ex: "27s"), se houver."""
    achado = re.search(r"retryDelay'?\"?\s*:\s*'?\"?(\d+(?:\.\d+)?)s", _texto_erro(erro))
    return math.ceil(float(achado.group(1))) if achado else None


def _politica_retry(contexto: RetryPolicyContext) -> bool | RetryDecision:
    """Decide, a cada falha de chamada ao modelo, se vale tentar de novo.

    Só sobrecarga (503) e limite por minuto (429) passam com o tempo; cota
    diária e 400/401/403/404 falham na hora.
    """
    erro = contexto.error
    codigo = contexto.normalized.status_code
    if codigo not in CODIGOS_TRANSITORIOS or _cota_diaria_esgotada(erro):
        return False
    # Prefere a espera sugerida pela API; senão, backoff exponencial.
    espera = (
        _retry_delay(erro)
        or contexto.normalized.retry_after
        or ESPERA_INICIAL_S * 2 ** (contexto.attempt - 1)
    )
    print(
        f"⏳  Erro {codigo} na tentativa {contexto.attempt}/{MAX_TENTATIVAS}. "
        f"Tentativa {contexto.attempt + 1}/{MAX_TENTATIVAS}, aguardando {espera}s...",
        file=sys.stderr,
        flush=True,
    )
    return RetryDecision(retry=True, delay=espera)


def _criar_agente() -> Agent[ContextoAnalise]:
    client = openai.AsyncOpenAI(
        api_key=_carregar_api_key(),
        base_url=GEMINI_BASE_URL,
        max_retries=0,  # quem decide o retry é a política acima
    )
    return Agent(
        name="Analista de Reuniões",
        instructions=SYSTEM_PROMPT,
        model=OpenAIChatCompletionsModel(
            model=os.getenv("GEMINI_MODEL", MODELO_PADRAO),
            openai_client=client,
        ),
        model_settings=ModelSettings(
            retry=ModelRetrySettings(
                max_retries=MAX_TENTATIVAS - 1, policy=_politica_retry
            )
        ),
        tools=[buscar_reuniao_anterior],
        output_type=Ata,
        input_guardrails=[validar_entrada],
        output_guardrails=[validar_saida],
    )


def _erro_api(erro: openai.APIStatusError) -> AgenteError:
    modelo = os.getenv("GEMINI_MODEL", MODELO_PADRAO)
    if _cota_diaria_esgotada(erro):
        return AgenteError(
            f"Cota diária do Gemini esgotada para o modelo {modelo}. "
            "Tente novamente amanhã ou defina outro modelo em GEMINI_MODEL no .env."
        )
    return AgenteError(f"Falha na chamada à API do Gemini: {erro}")


def analisar_reuniao(transcricao: str, arquivo_origem: str = "<sem arquivo>") -> Ata:
    """Analisa a transcrição de uma reunião, salva no histórico e devolve a ata.

    `arquivo_origem` só identifica a ata no histórico local.
    """
    transcricao = transcricao.strip()

    try:
        resultado = Runner.run_sync(
            _criar_agente(),
            transcricao,
            context=ContextoAnalise(transcricao=transcricao),
            max_turns=MAX_TURNOS,
        )
    except InputGuardrailTripwireTriggered as erro:
        motivo = erro.guardrail_result.output.output_info
        raise AgenteError(f"{MENSAGEM_ENTRADA_INVALIDA}\n   Motivo: {motivo}") from erro
    except openai.APIStatusError as erro:
        raise _erro_api(erro) from erro
    except openai.APIConnectionError as erro:
        raise AgenteError(f"Não foi possível conectar à API do Gemini: {erro}") from erro
    except ModelBehaviorError as erro:
        raise AgenteError(
            "A resposta do modelo não corresponde ao schema esperado da Ata:\n"
            f"{erro}"
        ) from erro
    except MaxTurnsExceeded as erro:
        raise AgenteError(
            f"O agente passou de {MAX_TURNOS} chamadas ao modelo sem concluir a ata."
        ) from erro
    except AgentsException as erro:
        raise AgenteError(f"Falha na execução do agente: {erro}") from erro

    ata = resultado.final_output_as(Ata, raise_if_incorrect_type=True)

    # A ata já foi gerada; falha ao gravar o histórico não deve descartá-la.
    try:
        salvar_ata(ata, arquivo_origem)
    except OSError as erro:
        print(f"⚠️  Não foi possível salvar a ata no histórico: {erro}", file=sys.stderr)

    return ata
