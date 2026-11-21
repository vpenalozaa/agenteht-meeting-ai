"""Testes da rotação de modelos do agente, com a API do Gemini simulada.

A simulação substitui só o `get_response` do modelo: o Runner, a política de
retry, os guardrails e a troca de modelo rodam de verdade.
"""

import json
import sys
from pathlib import Path

import httpx
import openai
import pytest

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

from agents import OpenAIChatCompletionsModel  # noqa: E402
from agents.items import ModelResponse  # noqa: E402
from agents.usage import Usage  # noqa: E402
from openai.types.responses import (  # noqa: E402
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
)

import agent  # noqa: E402
import tools  # noqa: E402
from models import Ata  # noqa: E402

TRANSCRICAO = (RAIZ / "samples" / "reuniao_exemplo.txt").read_text(encoding="utf-8")
ATA = Ata(tipo_reuniao="Alinhamento semanal", resumo="Escopo da release 2.4 fechado.")

COTA_DIARIA = "cota_diaria"
LIMITE_POR_MINUTO = "limite_por_minuto"
SOBRECARGA = "sobrecarga"
REQUISICAO_INVALIDA = "requisicao_invalida"
BUSCA = "busca"  # o modelo chama buscar_reuniao_anterior(TERMO_BUSCA)
OK = "ok"

TERMO_BUSCA = "release 2.4"


def _erro(tipo: str) -> openai.APIStatusError:
    """Erros no formato que o endpoint compatível do Gemini devolve."""
    if tipo in (COTA_DIARIA, LIMITE_POR_MINUTO):
        quota_id = (
            "GenerateRequestsPerDayPerProjectPerModel-FreeTier"
            if tipo == COTA_DIARIA
            else "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"
        )
        status, classe = 429, openai.RateLimitError
        corpo = [{"error": {"code": 429, "details": [{"violations": [{"quotaId": quota_id}]}]}}]
    elif tipo == SOBRECARGA:
        status, classe = 503, openai.InternalServerError
        corpo = [{"error": {"code": 503, "status": "UNAVAILABLE"}}]
    else:
        status, classe = 400, openai.BadRequestError
        corpo = [{"error": {"code": 400, "status": "INVALID_ARGUMENT"}}]
    resposta = httpx.Response(status, request=httpx.Request("POST", agent.GEMINI_BASE_URL))
    return classe(f"Error code: {status}", response=resposta, body=corpo)


def _resposta_ok() -> ModelResponse:
    mensagem = ResponseOutputMessage(
        id="msg_1",
        type="message",
        role="assistant",
        status="completed",
        content=[
            ResponseOutputText(type="output_text", text=ATA.model_dump_json(), annotations=[])
        ],
    )
    return ModelResponse(output=[mensagem], usage=Usage(), response_id=None)


def _resposta_busca() -> ModelResponse:
    """O modelo pede a tool de histórico em vez de responder com a ata."""
    chamada = ResponseFunctionToolCall(
        id="fc_1",
        call_id="call_1",
        type="function_call",
        name="buscar_reuniao_anterior",
        arguments=json.dumps({"termo": TERMO_BUSCA}),
    )
    return ModelResponse(output=[chamada], usage=Usage(), response_id=None)


@pytest.fixture
def api(monkeypatch):
    """Simula a API: cada modelo responde, em ordem, a sequência configurada.

    Modelos sem roteiro respondem OK. Devolve a lista de modelos chamados, na
    ordem das chamadas (cada retry conta como uma chamada), as instruções de
    sistema recebidas em cada uma e os termos buscados de fato no histórico.
    """
    roteiro: dict[str, list[str]] = {}
    chamadas: list[str] = []
    instrucoes: list[str] = []
    buscas: list[str] = []

    async def get_response(self, system_instructions, *args, **kwargs):
        chamadas.append(self.model)
        instrucoes.append(system_instructions)
        passos = roteiro.get(self.model, [])
        passo = passos.pop(0) if passos else OK
        if passo == OK:
            return _resposta_ok()
        if passo == BUSCA:
            return _resposta_busca()
        raise _erro(passo)

    def buscar_atas(termo):
        buscas.append(termo)
        return []

    monkeypatch.setattr(OpenAIChatCompletionsModel, "get_response", get_response)
    monkeypatch.setattr(tools, "buscar_atas_por_palavra_chave", buscar_atas)
    monkeypatch.setattr(agent, "carregar_api_key", lambda: "chave-de-teste")
    monkeypatch.setattr(agent, "salvar_ata", lambda ata, origem, **kwargs: None)
    monkeypatch.setattr(agent, "ESPERA_INICIAL_S", 0)  # retries sem espera real
    monkeypatch.delenv("GEMINI_MODEL", raising=False)

    class Api:
        def __init__(self):
            self.roteiro = roteiro
            self.chamadas = chamadas
            self.instrucoes = instrucoes
            self.buscas = buscas

    return Api()


def _modelos() -> list[str]:
    return [agent.MODELO_PADRAO, *agent.MODELOS_FALLBACK]


def test_gemini_model_do_env_vem_primeiro_sem_repetir(monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", agent.MODELOS_FALLBACK[1])

    modelos = agent._modelos_a_tentar()

    assert modelos[0] == agent.MODELOS_FALLBACK[1]
    assert modelos.count(agent.MODELOS_FALLBACK[1]) == 1
    assert set(modelos) == set(agent.MODELOS_FALLBACK) | {agent.MODELOS_FALLBACK[1]}


def test_sem_gemini_model_comeca_pelo_padrao(monkeypatch):
    monkeypatch.delenv("GEMINI_MODEL", raising=False)

    assert agent._modelos_a_tentar() == _modelos()


def test_cota_esgotada_no_primeiro_modelo_usa_o_segundo(api, capsys):
    primeiro, segundo = _modelos()[:2]
    api.roteiro[primeiro] = [COTA_DIARIA]

    ata = agent.analisar_reuniao(TRANSCRICAO, "reuniao_exemplo.txt")

    assert ata == ATA
    assert api.chamadas == [primeiro, segundo]  # cota diária não gasta retries
    assert f"Cota diária esgotada para {primeiro}. Tentando {segundo}..." in (
        capsys.readouterr().err
    )


def test_cota_esgotada_em_todos_os_modelos_lista_os_tentados(api):
    for modelo in _modelos():
        api.roteiro[modelo] = [COTA_DIARIA]

    with pytest.raises(agent.AgenteError) as erro:
        agent.analisar_reuniao(TRANSCRICAO)

    mensagem = str(erro.value)
    assert mensagem.startswith("Cota diária do Gemini esgotada em todos os modelos tentados:")
    for modelo in _modelos():
        assert f"• {modelo}: cota diária esgotada" in mensagem
    assert api.chamadas == _modelos()


@pytest.mark.parametrize("erro_momentaneo", [SOBRECARGA, LIMITE_POR_MINUTO])
def test_erro_momentaneo_resolvido_no_retry_nao_troca_de_modelo(api, capsys, erro_momentaneo):
    primeiro = _modelos()[0]
    api.roteiro[primeiro] = [erro_momentaneo] * (agent.MAX_TENTATIVAS - 1)

    agent.analisar_reuniao(TRANSCRICAO)

    assert api.chamadas == [primeiro] * agent.MAX_TENTATIVAS
    assert "Tentando" not in capsys.readouterr().err


def test_erro_momentaneo_so_troca_de_modelo_depois_de_esgotar_os_retries(api, capsys):
    primeiro, segundo = _modelos()[:2]
    api.roteiro[primeiro] = [SOBRECARGA] * agent.MAX_TENTATIVAS

    agent.analisar_reuniao(TRANSCRICAO)

    assert api.chamadas == [primeiro] * agent.MAX_TENTATIVAS + [segundo]
    assert (
        f"Erro 503 persistente após {agent.MAX_TENTATIVAS} tentativas para {primeiro}. "
        f"Tentando {segundo}..."
    ) in capsys.readouterr().err


def test_falha_mista_em_todos_os_modelos_mostra_o_motivo_de_cada_um(api):
    primeiro, *demais = _modelos()
    api.roteiro[primeiro] = [SOBRECARGA] * agent.MAX_TENTATIVAS
    for modelo in demais:
        api.roteiro[modelo] = [COTA_DIARIA]

    with pytest.raises(agent.AgenteError) as erro:
        agent.analisar_reuniao(TRANSCRICAO)

    mensagem = str(erro.value)
    assert mensagem.startswith("Nenhum modelo do Gemini conseguiu gerar a ata.")
    assert f"• {primeiro}: erro 503 persistente após {agent.MAX_TENTATIVAS} tentativas" in mensagem
    assert f"• {demais[-1]}: cota diária esgotada" in mensagem


def test_erro_que_nao_e_de_cota_nem_momentaneo_falha_sem_trocar_de_modelo(api):
    primeiro = _modelos()[0]
    api.roteiro[primeiro] = [REQUISICAO_INVALIDA]

    with pytest.raises(agent.AgenteError, match=r"Falha na chamada à API do Gemini"):
        agent.analisar_reuniao(TRANSCRICAO)

    assert api.chamadas == [primeiro]


def test_troca_de_modelo_reaproveita_a_consulta_ao_historico(api):
    primeiro, segundo = _modelos()[:2]
    # O primeiro modelo consulta o histórico e cai antes de gerar a ata.
    api.roteiro[primeiro] = [BUSCA] + [SOBRECARGA] * agent.MAX_TENTATIVAS

    ata = agent.analisar_reuniao(TRANSCRICAO)

    assert ata == ATA
    assert api.chamadas == [primeiro] * (1 + agent.MAX_TENTATIVAS) + [segundo]
    assert api.buscas == [TERMO_BUSCA]  # o histórico foi consultado uma vez só
    resultado = f"Nenhuma reunião anterior no histórico menciona '{TERMO_BUSCA}'."
    # O primeiro modelo vê o resultado na própria conversa, não nas instruções.
    assert all(i == agent.SYSTEM_PROMPT for i in api.instrucoes[:-1])
    assert f'Busca por "{TERMO_BUSCA}":\n{resultado}' in api.instrucoes[-1]


def test_modelo_que_repete_a_busca_recebe_o_resultado_ja_obtido(api):
    primeiro, segundo = _modelos()[:2]
    api.roteiro[primeiro] = [BUSCA, COTA_DIARIA]
    api.roteiro[segundo] = [BUSCA]

    agent.analisar_reuniao(TRANSCRICAO)

    assert api.chamadas == [primeiro, primeiro, segundo, segundo]
    assert api.buscas == [TERMO_BUSCA]
