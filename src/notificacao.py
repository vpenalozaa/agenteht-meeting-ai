"""Aviso ao n8n de que há uma ata nova em HTML (o n8n envia o e-mail).

Núcleo sem print usado pela CLI (main.notificar_n8n, que mostra as mensagens)
e pela interface (servicos.aprovar_ata). O n8n lê o arquivo da sua pasta
/files, por isso só o nome do arquivo é enviado. A URL pode ser trocada por
N8N_WEBHOOK_URL no .env; o padrão usa 127.0.0.1 porque no Windows
"localhost" pode demorar a resolver e estourar o timeout.

O resultado (enviado ou falhou) vai para a auditoria, só com o nome do
arquivo e o motivo da falha.
"""

import os
from dataclasses import dataclass
from pathlib import Path

import requests
from dotenv import load_dotenv

import auditoria

_RAIZ = Path(__file__).resolve().parent.parent

N8N_WEBHOOK_URL_PADRAO = "http://127.0.0.1:5678/webhook/nova-ata"
N8N_TIMEOUT_SEGUNDOS = 15


def _carregar_env() -> None:
    """Lê o .env da raiz do projeto (sem sobrescrever o ambiente). Os testes trocam."""
    load_dotenv(_RAIZ / ".env")


def url_do_webhook() -> str:
    """N8N_WEBHOOK_URL do .env na raiz do projeto, ou o padrão."""
    _carregar_env()
    return os.getenv("N8N_WEBHOOK_URL", "").strip() or N8N_WEBHOOK_URL_PADRAO


def motivo_da_falha(erro: requests.RequestException, url: str) -> str:
    # Timeout vem antes: o timeout de conexão também é um ConnectionError.
    if isinstance(erro, requests.Timeout):
        return f"o n8n não respondeu em {N8N_TIMEOUT_SEGUNDOS} segundos"
    if isinstance(erro, requests.ConnectionError):
        return f"não houve conexão com {url} (o n8n está rodando?)"
    if isinstance(erro, requests.HTTPError) and erro.response is not None:
        return f"o n8n respondeu com o erro HTTP {erro.response.status_code}"
    return str(erro)


@dataclass(frozen=True)
class ResultadoAviso:
    enviado: bool
    motivo: str | None = None  # por que falhou (sem segredos: só a URL do webhook local)


def avisar_ata(nome_arquivo: str, ata_id: int | None = None, url: str | None = None) -> ResultadoAviso:
    """POST {"arquivo": nome} ao webhook; nunca levanta erro de rede."""
    url = url or url_do_webhook()
    try:
        resposta = requests.post(url, json={"arquivo": nome_arquivo}, timeout=N8N_TIMEOUT_SEGUNDOS)
        resposta.raise_for_status()
    except requests.RequestException as erro:
        motivo = motivo_da_falha(erro, url)
        auditoria.registrar(
            auditoria.EMAIL_ATA_FALHOU, "ata", ata_id,
            {"arquivo": nome_arquivo, "via": "n8n", "erro": motivo},
        )
        return ResultadoAviso(False, motivo)
    auditoria.registrar(
        auditoria.EMAIL_ATA_ENVIADO, "ata", ata_id, {"arquivo": nome_arquivo, "via": "n8n"}
    )
    return ResultadoAviso(True)
