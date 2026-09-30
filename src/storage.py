"""Histórico local de atas em JSON (data/historico.json).

Armazenamento provisório até a Fase 3, quando o histórico migra para um banco
de dados. O arquivo guarda uma lista de registros:

    {"data_registro": "...", "arquivo_origem": "...", "ata": {...}}
"""

import json
import unicodedata
from datetime import datetime
from pathlib import Path

from models import Ata

HISTORICO_PATH = Path(__file__).resolve().parent.parent / "data" / "historico.json"


def _carregar() -> list[dict]:
    if not HISTORICO_PATH.is_file():
        return []
    try:
        dados = json.loads(HISTORICO_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    return dados if isinstance(dados, list) else []


def _normalizar(texto: str) -> str:
    """Minúsculas e sem acentos, para 'Migração' casar com 'migracao'."""
    decomposto = unicodedata.normalize("NFKD", texto.casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def salvar_ata(ata: Ata, nome_arquivo_origem: str) -> None:
    """Acrescenta a ata ao histórico local."""
    historico = _carregar()
    historico.append(
        {
            "data_registro": datetime.now().isoformat(timespec="seconds"),
            "arquivo_origem": nome_arquivo_origem,
            "ata": ata.model_dump(),
        }
    )
    HISTORICO_PATH.parent.mkdir(parents=True, exist_ok=True)
    HISTORICO_PATH.write_text(
        json.dumps(historico, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def buscar_atas_por_palavra_chave(palavra: str) -> list[dict]:
    """Devolve os registros cuja ata contém todas as palavras do termo.

    A busca ignora maiúsculas e acentos. Os mais recentes vêm primeiro.
    """
    termos = _normalizar(palavra).split()
    if not termos:
        return []
    encontrados = [
        registro
        for registro in _carregar()
        if all(
            termo in _normalizar(json.dumps(registro.get("ata", {}), ensure_ascii=False))
            for termo in termos
        )
    ]
    return list(reversed(encontrados))
