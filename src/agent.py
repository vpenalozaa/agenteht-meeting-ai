"""Núcleo do agente: transforma uma transcrição em uma Ata validada.

A chamada ao provedor de LLM fica isolada em `_chamar_llm`. Para trocar de
provedor (Anthropic, OpenAI, um modelo local), basta reescrever essa função:
ela recebe prompt + schema e devolve uma string JSON. O resto do módulo não
conhece o provedor.
"""

import json
import math
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, ValidationError

from models import Ata
from prompt import SYSTEM_PROMPT

# Modelo padrão; pode ser sobrescrito no .env com GEMINI_MODEL.
MODELO_PADRAO = "gemini-3.8-flash"

# Retry para erros transitórios da API: 503 (sobrecarga) e 429 (rate limit).
MAX_TENTATIVAS = 5
ESPERA_INICIAL_S = 2  # dobra a cada tentativa: 2s, 4s, 8s, 16s
CODIGOS_TRANSITORIOS = {429, 503}

_RAIZ = Path(__file__).resolve().parent.parent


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


# Chaves do JSON Schema do Pydantic que o schema do Gemini não aceita.
_CHAVES_IGNORADAS = {"title", "default", "additionalProperties", "$schema", "$defs"}


def _converter_schema(no: dict, defs: dict) -> dict:
    """Converte um nó de JSON Schema do Pydantic para o dialeto do Gemini.

    O Gemini aceita um subconjunto do JSON Schema: sem `$ref`, sem `default` e
    sem `anyOf`. Esta função resolve as referências, traduz os opcionais
    (`str | None`) para `nullable` e descarta as chaves não suportadas.
    """
    if "$ref" in no:
        nome = no["$ref"].rsplit("/", 1)[-1]
        resolvido = _converter_schema(defs[nome], defs)
        # A descrição do campo que aponta para o $ref tem prioridade.
        if "description" in no:
            resolvido["description"] = no["description"]
        return resolvido

    # `str | None` vira {"anyOf": [{"type": "string"}, {"type": "null"}]}.
    if "anyOf" in no:
        variantes = [v for v in no["anyOf"] if v.get("type") != "null"]
        anulavel = len(variantes) < len(no["anyOf"])
        convertido = _converter_schema(variantes[0], defs) if variantes else {}
        convertido["nullable"] = anulavel
        if "description" in no:
            convertido["description"] = no["description"]
        return convertido

    convertido: dict = {}
    for chave, valor in no.items():
        if chave in _CHAVES_IGNORADAS:
            continue
        if chave == "properties":
            convertido["properties"] = {
                campo: _converter_schema(sub, defs) for campo, sub in valor.items()
            }
        elif chave == "items":
            convertido["items"] = _converter_schema(valor, defs)
        else:
            convertido[chave] = valor

    # Exigimos todos os campos: assim o modelo devolve `null` explicitamente
    # em vez de omitir a chave quando não encontra a informação.
    if "properties" in convertido:
        convertido["required"] = list(convertido["properties"])

    return convertido


def _schema_gemini(modelo: type[BaseModel]) -> dict:
    """Monta o schema de saída do Gemini a partir de um modelo Pydantic."""
    bruto = modelo.model_json_schema()
    return _converter_schema(bruto, bruto.get("$defs", {}))


def _detalhes_erro(erro: errors.APIError) -> list[dict]:
    """Extrai a lista `error.details` do corpo de erro da API (ou [])."""
    corpo = erro.details if isinstance(erro.details, dict) else {}
    detalhes = corpo.get("error", {}).get("details", [])
    return [d for d in detalhes if isinstance(d, dict)]


def _cota_diaria_esgotada(erro: errors.APIError) -> bool:
    """True se o 429 for de cota diária — esperar minutos não resolve."""
    return erro.code == 429 and any(
        "PerDay" in violacao.get("quotaId", "")
        for detalhe in _detalhes_erro(erro)
        for violacao in detalhe.get("violations", [])
    )


def _retry_delay(erro: errors.APIError) -> int | None:
    """Espera sugerida pela API em `RetryInfo.retryDelay` (ex: "27s"), se houver."""
    for detalhe in _detalhes_erro(erro):
        atraso = detalhe.get("retryDelay")
        if isinstance(atraso, str) and atraso.endswith("s"):
            try:
                return math.ceil(float(atraso[:-1]))
            except ValueError:
                pass
    return None


def _chamar_llm(system_prompt: str, conteudo: str, schema: type[BaseModel]) -> str:
    """Chama o provedor de LLM e devolve a resposta como string JSON.

    Esta é a única função do projeto que conhece o provedor. O `schema` é
    enviado ao modelo como structured output, forçando a resposta a obedecer
    exatamente ao formato do modelo Pydantic.
    """
    client = genai.Client(api_key=_carregar_api_key())
    modelo = os.getenv("GEMINI_MODEL", MODELO_PADRAO)
    config = types.GenerateContentConfig(
        system_instruction=system_prompt,
        response_mime_type="application/json",
        response_schema=_schema_gemini(schema),
        # Sem tools no projeto: desliga o AFC e o aviso que ele imprime.
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )

    for tentativa in range(1, MAX_TENTATIVAS + 1):
        try:
            resposta = client.models.generate_content(
                model=modelo, contents=conteudo, config=config
            )
            break
        except errors.APIError as erro:
            # Só sobrecarga (503) e limite por minuto (429) passam com o tempo;
            # cota diária e 400/401/403/404 falham na hora.
            if _cota_diaria_esgotada(erro):
                raise AgenteError(
                    f"Cota diária do Gemini esgotada para o modelo {modelo}. "
                    "Tente novamente amanhã ou defina outro modelo em "
                    "GEMINI_MODEL no .env."
                ) from erro
            if erro.code not in CODIGOS_TRANSITORIOS or tentativa == MAX_TENTATIVAS:
                raise AgenteError(f"Falha na chamada à API do Gemini: {erro}") from erro
            # Prefere a espera sugerida pela API; senão, backoff exponencial.
            espera = _retry_delay(erro) or ESPERA_INICIAL_S * 2 ** (tentativa - 1)
            print(
                f"⏳  Erro {erro.code} na tentativa {tentativa}/{MAX_TENTATIVAS}. "
                f"Tentativa {tentativa + 1}/{MAX_TENTATIVAS}, aguardando {espera}s...",
                file=sys.stderr,
                flush=True,
            )
            time.sleep(espera)
        except Exception as erro:  # erros de rede, resposta malformada, etc.
            raise AgenteError(f"Falha na chamada à API do Gemini: {erro}") from erro

    texto = (resposta.text or "").strip()
    if not texto:
        raise AgenteError(
            "A API do Gemini retornou uma resposta vazia. "
            "Isso costuma acontecer quando o conteúdo é bloqueado por filtros "
            "de segurança ou quando a transcrição excede o limite do modelo."
        )
    return texto


def analisar_reuniao(transcricao: str) -> Ata:
    """Analisa a transcrição de uma reunião e devolve a ata validada."""
    transcricao = transcricao.strip()
    if not transcricao:
        raise AgenteError("A transcrição está vazia — nada a analisar.")

    bruto = _chamar_llm(
        system_prompt=SYSTEM_PROMPT,
        conteudo=f"Analise a transcrição de reunião a seguir:\n\n{transcricao}",
        schema=Ata,
    )

    try:
        dados = json.loads(bruto)
    except json.JSONDecodeError as erro:
        raise AgenteError(
            f"A resposta do modelo não é um JSON válido: {erro}\n"
            f"Resposta recebida:\n{bruto[:500]}"
        ) from erro

    try:
        return Ata.model_validate(dados)
    except ValidationError as erro:
        raise AgenteError(
            "A resposta do modelo não corresponde ao schema esperado da Ata:\n"
            f"{erro}"
        ) from erro
