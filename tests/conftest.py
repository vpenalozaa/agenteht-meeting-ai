"""Isolamento comum a todos os testes.

- O banco sempre aponta para uma pasta temporária: a auditoria grava eventos
  a partir de vários módulos (Trello, follow-up, CLI), e nenhum teste pode
  abrir ou migrar data/agenteht.db, mesmo os que não trocam DB_PATH sozinhos.
- As pastas de transcrições, de saída (HTML) e o arquivo de termos sensíveis
  também são temporários: limpar-dados e atas excluir nunca tocam nos reais.
- O .env real nunca é lido (revisão, anonimização, retenção, Trello,
  follow-up e CLI). As variáveis de governança começam ausentes, e cada
  teste liga o que precisar.
- Rede bloqueada: uma chamada HTTP de verdade via requests faz o teste falhar.
"""

import sys
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import anonimizacao  # noqa: E402
import database  # noqa: E402
import followup  # noqa: E402
import main  # noqa: E402
import privacidade  # noqa: E402
import revisao  # noqa: E402
import trello  # noqa: E402

_VARIAVEIS = (
    revisao.VAR_REVISAO,
    anonimizacao.VAR_ANONIMIZAR,
    privacidade.VAR_RETENCAO_DIAS,
    privacidade.VAR_RETENCAO_BACKUPS_DIAS,
)


@pytest.fixture(autouse=True)
def _isolamento(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "data" / "agenteht.db")
    monkeypatch.setattr(
        database, "PASTAS_TRANSCRICOES", (tmp_path / "samples", tmp_path / "transcricoes")
    )
    monkeypatch.setattr(privacidade, "PASTA_TRANSCRICOES", tmp_path / "transcricoes")
    monkeypatch.setattr(privacidade, "PASTA_SAIDA", tmp_path / "output")
    monkeypatch.setattr(anonimizacao, "ARQUIVO_TERMOS", tmp_path / "config" / "termos_sensiveis.txt")
    for modulo in (revisao, anonimizacao, privacidade, trello, followup):
        monkeypatch.setattr(modulo, "_carregar_env", lambda: None)
    monkeypatch.setattr(main, "load_dotenv", lambda *args, **kwargs: False)
    for variavel in _VARIAVEIS:
        monkeypatch.delenv(variavel, raising=False)
    monkeypatch.setattr(
        requests.Session, "request",
        lambda *a, **k: pytest.fail("chamada de rede real nos testes"),
    )
