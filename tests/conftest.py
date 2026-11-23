"""Isolamento comum a todos os testes.

- O banco sempre aponta para uma pasta temporária: a auditoria grava eventos
  a partir de vários módulos (Trello, follow-up, CLI), e nenhum teste pode
  abrir ou migrar data/agenteht.db, mesmo os que não trocam DB_PATH sozinhos.
- O .env real nunca é lido (revisão, Trello, follow-up e CLI). A variável
  AGENTEHT_REVISAO começa ausente (revisão ligada, o padrão), e cada teste
  liga ou desliga o que precisar.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import database  # noqa: E402
import followup  # noqa: E402
import main  # noqa: E402
import revisao  # noqa: E402
import trello  # noqa: E402


@pytest.fixture(autouse=True)
def _isolamento(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "data" / "agenteht.db")
    monkeypatch.setattr(revisao, "_carregar_env", lambda: None)
    monkeypatch.setattr(trello, "_carregar_env", lambda: None)
    monkeypatch.setattr(followup, "_carregar_env", lambda: None)
    monkeypatch.setattr(main, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.delenv(revisao.VAR_REVISAO, raising=False)
