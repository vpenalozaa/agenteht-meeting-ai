"""Núcleo do agente: transforma uma transcrição em uma Ata validada.

Usa o OpenAI Agents SDK com o Gemini pelo endpoint compatível com a API da
OpenAI (caminho nativo do SDK para provedores não-OpenAI: `AsyncOpenAI` com
`base_url` + `OpenAIChatCompletionsModel`). O agente recebe o SYSTEM_PROMPT,
pode consultar o histórico com a tool `buscar_reuniao_anterior` e devolve
uma `Ata` validada pelo próprio SDK (`output_type=Ata`). Dois guardrails
(src/guardrails.py) barram textos que não são reunião antes de qualquer
chamada ao modelo e anulam (com aviso) responsáveis ausentes da transcrição.
Se um modelo fica sem cota diária ou segue instável depois dos retries, o
agente passa para o próximo da lista de fallback, levando junto as consultas
ao histórico já feitas. Quando a data da reunião é informada (--data), ela
entra nas instruções como referência para converter prazos em datas.

Anonimização (opcional, anonimizacao.py): os dados pessoais da transcrição
viram marcadores antes de sair da máquina; o guardrail de saída restaura os
valores reais na ata antes de corrigi-la, e só então ela é salva. O
mapeamento fica só na memória desta execução.
"""

import math
import os
import re
import sys
from collections.abc import Callable
from datetime import date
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
    RunResult,
    Runner,
    set_tracing_disabled,
)
import ambiente

from guardrails import (
    MENSAGEM_ENTRADA_INVALIDA,
    ContextoAnalise,
    validar_entrada,
    validar_saida,
)
import auditoria
from anonimizacao import Anonimizador, carregar_termos
from datas import descrever_data, formatar_br
from models import Ata
from prompt import INSTRUCAO_ANONIMIZACAO, SYSTEM_PROMPT
from database import salvar_ata
from integracao_trello import avisar_vencimentos
from revisao import auditar_gravacao, revisao_ligada
from tools import buscar_reuniao_anterior

# Modelo padrão; pode ser sobrescrito no .env com GEMINI_MODEL.
MODELO_PADRAO = "gemini-3.8-flash"
# Tentados em ordem depois do modelo principal, quando ele fica sem cota
# diária ou segue indisponível após todas as tentativas de retry. A cota do
# plano gratuito é por modelo, então trocar de modelo costuma resolver.
MODELOS_FALLBACK = [
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3-flash-preview",
]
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


def carregar_api_key() -> str:
    """A chave definida em memória (demo de teste, via st.secrets) ou a
    GEMINI_API_KEY do .env na raiz do projeto."""
    ambiente.exigir_fora_da_demo("Análise com o Gemini")
    if chave := ambiente.chave_api():
        return chave
    ambiente.carregar_env()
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


def _codigo_http(erro: BaseException) -> int | None:
    """Status HTTP do erro: `status_code` no SDK da OpenAI, `code` no google-genai."""
    codigo = getattr(erro, "status_code", None) or getattr(erro, "code", None)
    return codigo if isinstance(codigo, int) else None


def _cota_diaria_esgotada(erro: BaseException) -> bool:
    """True se o 429 for de cota diária — esperar minutos não resolve."""
    return _codigo_http(erro) == 429 and "PerDay" in _texto_erro(erro)


def _retry_delay(erro: BaseException) -> int | None:
    """Espera sugerida pela API em `retryDelay` (ex: "27s"), se houver."""
    achado = re.search(r"retryDelay'?\"?\s*:\s*'?\"?(\d+(?:\.\d+)?)s", _texto_erro(erro))
    return math.ceil(float(achado.group(1))) if achado else None


def espera_para_repetir(
    erro: BaseException, codigo: int | None, tentativa: int, sugerida: float | None = None
) -> float | None:
    """Segundos a aguardar antes de repetir a chamada, ou None se não vale repetir.

    Só sobrecarga (503) e limite por minuto (429) passam com o tempo; cota
    diária e 400/401/403/404 falham na hora. `sugerida` é a espera pedida
    pela API no cabeçalho da resposta, quando houver.
    """
    if codigo not in CODIGOS_TRANSITORIOS or _cota_diaria_esgotada(erro):
        return None
    # Prefere a espera sugerida pela API; senão, backoff exponencial.
    espera = _retry_delay(erro) or sugerida or ESPERA_INICIAL_S * 2 ** (tentativa - 1)
    print(
        f"⏳  Erro {codigo} na tentativa {tentativa}/{MAX_TENTATIVAS}. "
        f"Tentativa {tentativa + 1}/{MAX_TENTATIVAS}, aguardando {espera}s...",
        file=sys.stderr,
        flush=True,
    )
    return espera


def _politica_retry(contexto: RetryPolicyContext) -> bool | RetryDecision:
    """Decide, a cada falha de chamada ao modelo, se vale tentar de novo."""
    espera = espera_para_repetir(
        contexto.error,
        contexto.normalized.status_code,
        contexto.attempt,
        contexto.normalized.retry_after,
    )
    if espera is None:
        return False
    return RetryDecision(retry=True, delay=espera)


def _modelos_a_tentar() -> list[str]:
    """GEMINI_MODEL (ou o padrão) primeiro, depois os fallbacks, sem repetir."""
    principal = os.getenv("GEMINI_MODEL", "").strip() or MODELO_PADRAO
    return list(dict.fromkeys([principal, *MODELOS_FALLBACK]))


def _motivo_troca_de_modelo(erro: BaseException) -> str | None:
    """Por que vale tentar o próximo modelo, ou None se trocar não ajuda.

    Chega aqui só o erro final: 503 e 429 por minuto já passaram por todas
    as tentativas de retry no mesmo modelo.
    """
    if _cota_diaria_esgotada(erro):
        return "cota diária esgotada"
    codigo = _codigo_http(erro)
    if codigo in CODIGOS_TRANSITORIOS:
        return f"erro {codigo} persistente após {MAX_TENTATIVAS} tentativas"
    return None


def _erro_todos_os_modelos(falhas: list[tuple[str, str]], tarefa: str) -> AgenteError:
    if all(motivo == "cota diária esgotada" for _, motivo in falhas):
        cabecalho = "Cota diária do Gemini esgotada em todos os modelos tentados:"
    else:
        cabecalho = f"Nenhum modelo do Gemini conseguiu {tarefa}. Modelos tentados:"
    linhas = [f"   • {modelo}: {motivo}" for modelo, motivo in falhas]
    return AgenteError(
        "\n".join(
            [
                cabecalho,
                *linhas,
                "   A cota diária renova à meia-noite no horário do Pacífico. Tente "
                "mais tarde ou defina outro modelo em GEMINI_MODEL no .env.",
            ]
        )
    )


def tentar_modelos[T](executar: Callable[[str], T], tarefa: str = "gerar a ata") -> T:
    """Chama `executar(modelo)` em cada modelo, em ordem, até um dar certo.

    A ordem é GEMINI_MODEL e depois MODELOS_FALLBACK. Só passa para o próximo
    quando `executar` falha com um erro da API que justifica a troca (cota
    diária esgotada ou instabilidade que sobreviveu aos retries); qualquer
    outro erro sobe direto. `tarefa` completa a mensagem de quando todos falham.
    """
    modelos = _modelos_a_tentar()
    falhas: list[tuple[str, str]] = []

    for indice, modelo in enumerate(modelos):
        try:
            return executar(modelo)
        except Exception as erro:
            motivo = _motivo_troca_de_modelo(erro)
            if motivo is None:
                raise
            falhas.append((modelo, motivo))
            ultimo_erro = erro
            if indice + 1 < len(modelos):
                print(
                    f"⚠️  {motivo.capitalize()} para {modelo}. "
                    f"Tentando {modelos[indice + 1]}...",
                    file=sys.stderr,
                    flush=True,
                )
    raise _erro_todos_os_modelos(falhas, tarefa) from ultimo_erro


def _instrucoes(
    consultas_historico: dict[str, str],
    data_reuniao: date | None = None,
    anonimizada: bool = False,
) -> str:
    """SYSTEM_PROMPT mais a data informada da reunião e as buscas no histórico
    já feitas por um modelo anterior.

    Na troca de modelo a execução recomeça do zero, sem a conversa do modelo
    que falhou. Entregar os resultados já obtidos evita que o novo modelo
    gaste chamadas repetindo as mesmas buscas.
    """
    if not consultas_historico and data_reuniao is None and not anonimizada:
        return SYSTEM_PROMPT
    partes = [SYSTEM_PROMPT.rstrip()]
    if anonimizada:
        partes.append(INSTRUCAO_ANONIMIZACAO.rstrip())
    if data_reuniao is not None:
        partes += [
            "DATA DA REUNIÃO INFORMADA:",
            f"A reunião aconteceu em {descrever_data(data_reuniao)}. Use esta data "
            "em data_reuniao e como referência para calcular prazo_data.",
        ]
    if consultas_historico:
        partes += [
            "CONSULTAS AO HISTÓRICO JÁ FEITAS NESTA ANÁLISE:",
            "Os resultados abaixo já foram obtidos com `buscar_reuniao_anterior`. "
            "Use-os como contexto e não repita essas buscas.",
            *(
                f'Busca por "{termo}":\n{resultado}'
                for termo, resultado in consultas_historico.items()
            ),
        ]
    return "\n\n".join(partes)


def _criar_agente(
    api_key: str,
    modelo: str,
    consultas_historico: dict[str, str],
    data_reuniao: date | None = None,
    anonimizada: bool = False,
) -> Agent[ContextoAnalise]:
    client = openai.AsyncOpenAI(
        api_key=api_key,
        base_url=GEMINI_BASE_URL,
        max_retries=0,  # quem decide o retry é a política acima
    )
    return Agent(
        name="Analista de Reuniões",
        # Fixadas na criação: só entram as consultas de modelos anteriores, não
        # as que este modelo fizer (essas ele já vê na própria conversa).
        instructions=_instrucoes(consultas_historico, data_reuniao, anonimizada),
        model=OpenAIChatCompletionsModel(model=modelo, openai_client=client),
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


def _executar(api_key: str, modelo: str, contexto: ContextoAnalise) -> RunResult:
    """Roda o agente com um modelo.

    Erros que justificam trocar de modelo sobem como `openai.APIStatusError`;
    os demais viram `AgenteError`.
    """
    try:
        return Runner.run_sync(
            _criar_agente(
                api_key,
                modelo,
                dict(contexto.consultas_historico),
                contexto.data_reuniao,
                anonimizada=contexto.anonimizador is not None,
            ),
            contexto.texto_para_o_modelo,
            context=contexto,
            max_turns=MAX_TURNOS,
        )
    except InputGuardrailTripwireTriggered as erro:
        motivo = erro.guardrail_result.output.output_info
        raise AgenteError(f"{MENSAGEM_ENTRADA_INVALIDA}\n   Motivo: {motivo}") from erro
    except openai.APIStatusError as erro:
        if _motivo_troca_de_modelo(erro):
            raise
        raise AgenteError(f"Falha na chamada à API do Gemini ({modelo}): {erro}") from erro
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


def _preparar_anonimizacao(contexto: ContextoAnalise) -> Anonimizador:
    """Anonimiza a transcrição do contexto e mostra só as contagens."""
    anonimizador = Anonimizador.para_transcricao(contexto.transcricao, termos=carregar_termos())
    contexto.anonimizador = anonimizador
    contexto.transcricao_anonimizada = anonimizador.anonimizar(contexto.transcricao)
    print(f"🔒  Anonimização: {anonimizador.descrever_contagem()}.", flush=True)
    return anonimizador


def analisar_reuniao(
    transcricao: str,
    arquivo_origem: str = "<sem arquivo>",
    data_reuniao: date | None = None,
    anonimizar: bool = False,
    relatorio: dict | None = None,
) -> Ata:
    """Analisa a transcrição de uma reunião, salva no histórico e devolve a ata.

    Tenta os modelos em ordem (GEMINI_MODEL, depois MODELOS_FALLBACK) e só
    passa para o próximo quando o atual está sem cota diária ou continua
    indisponível depois de todos os retries. O novo modelo recomeça a análise,
    mas recebe as buscas no histórico que o anterior já fez. `arquivo_origem`
    só identifica a ata no histórico local. `data_reuniao`, se informada, é a
    referência para os prazos e preenche a data da ata quando a transcrição
    não a menciona. Com `anonimizar`, o modelo recebe a transcrição com os
    dados pessoais trocados por marcadores (veja anonimizacao.py), e a ata
    devolvida já vem com os valores reais restaurados. Com `relatorio`, recebe
    o que os guardrails corrigiram ("responsaveis_removidos": nomes que não
    aparecem na transcrição e viraram null), para quem chama mostrar na tela.
    """
    ambiente.exigir_fora_da_demo("Análise com o Gemini")
    api_key = carregar_api_key()
    # Um contexto só para todos os modelos: carrega as consultas ao histórico.
    contexto = ContextoAnalise(transcricao=transcricao.strip(), data_reuniao=data_reuniao)
    anonimizador = _preparar_anonimizacao(contexto) if anonimizar else None
    resultado = tentar_modelos(lambda modelo: _executar(api_key, modelo, contexto))

    ata = resultado.final_output_as(Ata, raise_if_incorrect_type=True)
    if relatorio is not None:
        relatorio["responsaveis_removidos"] = list(contexto.responsaveis_removidos)
    if data_reuniao is not None and not ata.data_reuniao:
        ata.data_reuniao = formatar_br(data_reuniao)

    # A ata já foi gerada; falha ao gravar o histórico não deve descartá-la.
    try:
        # A transcrição identifica a reunião: reanalisá-la atualiza a mesma ata.
        # Com a revisão ligada (AGENTEHT_REVISAO, padrão 1), ela é gravada como
        # rascunho e só tem efeito depois de aprovada. Tarefas com cartão que
        # ganharem prazo_data têm o vencimento levado ao Trello depois do
        # commit (só se a ata estiver aprovada); falha lá só gera aviso. A
        # gravação é auditada (auditar_gravacao nunca levanta erro).
        ata_id = salvar_ata(
            ata,
            arquivo_origem,
            transcricao=contexto.transcricao,
            ao_preencher_prazo=avisar_vencimentos,
            revisao=revisao_ligada(),
            ao_gravar=auditar_gravacao,
        )
    except OSError as erro:
        ata_id = None
        print(f"⚠️  Não foi possível salvar a ata no histórico: {erro}", file=sys.stderr)

    if anonimizador is not None:
        # Só contagens: o mapeamento marcador ↔ valor nunca sai da memória.
        auditoria.registrar(
            auditoria.ANONIMIZACAO_APLICADA, "ata", ata_id,
            {**anonimizador.resumo_para_auditoria(), "arquivo": arquivo_origem},
        )
    return ata
