"""Histórico de atas em SQLite (data/agenteht.db).

Cada ata vira uma linha da tabela `reunioes`. Os campos de texto têm coluna
própria; as listas (decisões, tarefas, riscos, perguntas abertas) são salvas
como JSON em colunas TEXT, já que o SQLite não tem tipo lista nativo.

A busca devolve registros no mesmo formato usado desde a Fase 2:

    {"id": ..., "data_registro": "...", "arquivo_origem": "...", "ata": {...}}
"""

import json
import sqlite3
import unicodedata
from contextlib import closing
from datetime import datetime
from pathlib import Path

from models import Ata

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "agenteht.db"

_CAMPOS_LISTA = ("decisoes", "tarefas", "riscos", "perguntas_abertas")

_SQL_CRIAR_TABELA = """
CREATE TABLE IF NOT EXISTS reunioes (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    arquivo_origem    TEXT NOT NULL,
    data_registro     TEXT NOT NULL,
    data_reuniao      TEXT,
    tipo_reuniao      TEXT NOT NULL,
    resumo            TEXT NOT NULL,
    decisoes          TEXT NOT NULL DEFAULT '[]',
    tarefas           TEXT NOT NULL DEFAULT '[]',
    riscos            TEXT NOT NULL DEFAULT '[]',
    perguntas_abertas TEXT NOT NULL DEFAULT '[]'
)
"""


def normalizar(texto: str) -> str:
    """Minúsculas e sem acentos, para 'Migração' casar com 'migracao'."""
    decomposto = unicodedata.normalize("NFKD", texto.casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def _conectar() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conexao = sqlite3.connect(DB_PATH)
    conexao.row_factory = sqlite3.Row
    return conexao


def inicializar_banco() -> None:
    """Cria o arquivo do banco e a tabela `reunioes`, se ainda não existirem."""
    with closing(_conectar()) as conexao, conexao:
        conexao.execute(_SQL_CRIAR_TABELA)


def salvar_ata(ata: Ata, nome_arquivo_origem: str) -> None:
    """Grava a ata como uma nova linha em `reunioes`."""
    inicializar_banco()
    dados = ata.model_dump()
    with closing(_conectar()) as conexao, conexao:
        conexao.execute(
            """
            INSERT INTO reunioes (
                arquivo_origem, data_registro, data_reuniao, tipo_reuniao,
                resumo, decisoes, tarefas, riscos, perguntas_abertas
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                nome_arquivo_origem,
                datetime.now().isoformat(timespec="seconds"),
                dados["data_reuniao"],
                dados["tipo_reuniao"],
                dados["resumo"],
                *(json.dumps(dados[campo], ensure_ascii=False) for campo in _CAMPOS_LISTA),
            ),
        )


def _linha_para_registro(linha: sqlite3.Row) -> dict:
    ata = {
        "tipo_reuniao": linha["tipo_reuniao"],
        "data_reuniao": linha["data_reuniao"],
        "resumo": linha["resumo"],
        **{campo: json.loads(linha[campo]) for campo in _CAMPOS_LISTA},
    }
    return {
        "id": linha["id"],
        "data_registro": linha["data_registro"],
        "arquivo_origem": linha["arquivo_origem"],
        "ata": ata,
    }


def buscar_atas_por_palavra_chave(palavra: str) -> list[dict]:
    """Devolve os registros cuja ata contém todas as palavras do termo.

    A busca ignora maiúsculas e acentos. Os mais recentes vêm primeiro.
    """
    termos = normalizar(palavra).split()
    if not termos:
        return []
    inicializar_banco()
    with closing(_conectar()) as conexao:
        linhas = conexao.execute("SELECT * FROM reunioes ORDER BY id DESC").fetchall()
    # A normalização de acentos é feita em Python: o LIKE do SQLite só
    # ignora maiúsculas em ASCII, então 'Migração' não casaria com 'migracao'.
    registros = [_linha_para_registro(linha) for linha in linhas]
    return [
        registro
        for registro in registros
        if all(
            termo in normalizar(json.dumps(registro["ata"], ensure_ascii=False))
            for termo in termos
        )
    ]
