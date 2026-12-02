"""Isolamento comum a todos os testes.

- O banco sempre aponta para uma pasta temporária: a auditoria grava eventos
  a partir de vários módulos (Trello, follow-up, CLI), e nenhum teste pode
  abrir ou migrar data/agenteht.db, mesmo os que não trocam DB_PATH sozinhos.
- As pastas de transcrições, de saída (HTML) e o arquivo de termos sensíveis
  também são temporários: limpar-dados e atas excluir nunca tocam nos reais.
- O .env real nunca é lido (revisão, anonimização, retenção, Trello,
  follow-up, e-mail da ata e CLI). As variáveis de governança começam ausentes, e cada
  teste liga o que precisar.
- Rede bloqueada: uma chamada HTTP de verdade (requests ou httpx) faz o teste falhar.
- O modo demonstração (demo.ativar) é sempre desfeito no fim de cada teste.
"""

import sys
from pathlib import Path

import httpx
import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import ambiente  # noqa: E402
import anonimizacao  # noqa: E402
import database  # noqa: E402
import demo  # noqa: E402
import followup  # noqa: E402
import main  # noqa: E402
import notificacao  # noqa: E402
import privacidade  # noqa: E402
import revisao  # noqa: E402
import servicos  # noqa: E402
import trello  # noqa: E402

_VARIAVEIS = (
    revisao.VAR_REVISAO,
    anonimizacao.VAR_ANONIMIZAR,
    privacidade.VAR_RETENCAO_DIAS,
    privacidade.VAR_RETENCAO_BACKUPS_DIAS,
    demo.VAR_DEMO,
    demo.VAR_DEMO_DB,
    servicos.VAR_ENVIO_AUTOMATICO,
    notificacao.VAR_EMAIL_TESTE,
    notificacao.VAR_EMAIL_TESTE_ALTERNATIVA,
    notificacao.VAR_EMAIL_PADRAO,
    "N8N_WEBHOOK_URL",
)


def _sem_rede(*args, **kwargs):
    pytest.fail("chamada de rede real nos testes")


@pytest.fixture(autouse=True)
def _streamlit_so_local():
    # Como `python src/main.py interface`: a interface com dados reais exige
    # 127.0.0.1 (trava de rede em interface/comum.py). Os testes da trava trocam o valor.
    from streamlit import config

    anterior = config.get_option("server.address")
    config.set_option("server.address", "127.0.0.1")
    yield
    config.set_option("server.address", anterior)


@pytest.fixture(autouse=True)
def _isolamento(tmp_path, monkeypatch):
    # O modo demonstração mexe em atributos de módulo: sempre desfeito no fim.
    yield from _isolar(tmp_path, monkeypatch)


def _isolar(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "data" / "agenteht.db")
    monkeypatch.setattr(
        database, "PASTAS_TRANSCRICOES", (tmp_path / "samples", tmp_path / "transcricoes")
    )
    monkeypatch.setattr(privacidade, "PASTA_TRANSCRICOES", tmp_path / "transcricoes")
    monkeypatch.setattr(privacidade, "PASTA_SAIDA", tmp_path / "output")
    monkeypatch.setattr(anonimizacao, "ARQUIVO_TERMOS", tmp_path / "config" / "termos_sensiveis.txt")
    monkeypatch.setattr(followup, "ARQUIVO_RESPONSAVEIS", tmp_path / "config" / "responsaveis.json")
    # O .env real nunca é lido: ambiente.carregar_env aponta para um arquivo que não existe.
    monkeypatch.setattr(ambiente, "ARQUIVO_ENV", tmp_path / "sem.env")
    for modulo in (revisao, anonimizacao, privacidade, trello, followup, notificacao, servicos):
        monkeypatch.setattr(modulo, "_carregar_env", lambda: None)
    monkeypatch.setattr(main, "carregar_env", lambda *args, **kwargs: False)
    for variavel in _VARIAVEIS:
        monkeypatch.delenv(variavel, raising=False)
    monkeypatch.setattr(requests.Session, "request", _sem_rede)
    monkeypatch.setattr(httpx.Client, "send", _sem_rede)
    monkeypatch.setattr(httpx.AsyncClient, "send", _sem_rede)
    yield
    demo.desativar()
    ambiente.destravar_demo()
