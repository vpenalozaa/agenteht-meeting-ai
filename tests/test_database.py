"""Testes do histórico em SQLite (database) e da tool de busca (não chamam a API)."""

import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import database  # noqa: E402
from models import Ata, Decisao, Tarefa  # noqa: E402
from tools import _buscar_reuniao_anterior  # noqa: E402


@pytest.fixture(autouse=True)
def banco_temporario(tmp_path, monkeypatch):
    """Cada teste usa um arquivo SQLite próprio, fora de data/."""
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "data" / "agenteht.db")


def _ata(resumo: str, **extras) -> Ata:
    return Ata(tipo_reuniao="Alinhamento", resumo=resumo, **extras)


def test_inicializar_banco_cria_arquivo_e_tabela():
    database.inicializar_banco()
    database.inicializar_banco()  # idempotente

    assert database.DB_PATH.is_file()
    with sqlite3.connect(database.DB_PATH) as conexao:
        colunas = {linha[1] for linha in conexao.execute("PRAGMA table_info(reunioes)")}
    assert colunas == {
        "id", "arquivo_origem", "data_registro", "data_reuniao", "data_reuniao_iso",
        "hash_transcricao", "tipo_reuniao", "resumo", "decisoes", "tarefas", "riscos", "perguntas_abertas",
        # Etapa 5a: revisão humana.
        "status_revisao", "revisada_em", "revisada_por", "motivo_rejeicao",
        # Etapa 6c: destinatários da ata.
        "destinatarios",
    }


def test_banco_vazio_retorna_lista_vazia():
    assert database.buscar_atas_por_palavra_chave("release") == []


def test_salvar_cria_arquivo_e_busca_encontra():
    database.salvar_ata(_ata("Escopo da release 2.4 fechado."), "reuniao.txt")

    assert database.DB_PATH.is_file()
    [registro] = database.buscar_atas_por_palavra_chave("release 2.4")
    assert registro["arquivo_origem"] == "reuniao.txt"
    assert registro["ata"]["resumo"] == "Escopo da release 2.4 fechado."
    assert "data_registro" in registro


def test_busca_ignora_maiusculas_e_acentos():
    database.salvar_ata(_ata("Discussão sobre a Migração de Autenticação."), "a.txt")

    assert len(database.buscar_atas_por_palavra_chave("migracao autenticacao")) == 1
    assert len(database.buscar_atas_por_palavra_chave("MIGRAÇÃO")) == 1


def test_busca_olha_decisoes_e_tarefas_e_exige_todas_as_palavras():
    database.salvar_ata(
        _ata(
            "Reunião de rotina.",
            decisoes=[Decisao(decisao="Adiar o redesign para a 2.5.")],
            tarefas=[Tarefa(tarefa="Falar com o cliente Vega", responsavel="Camila")],
        ),
        "a.txt",
    )

    assert len(database.buscar_atas_por_palavra_chave("redesign")) == 1
    assert len(database.buscar_atas_por_palavra_chave("cliente vega")) == 1
    assert database.buscar_atas_por_palavra_chave("cliente orion") == []


def test_busca_retorna_mais_recentes_primeiro():
    database.salvar_ata(_ata("Primeira reunião sobre o gateway."), "1.txt")
    database.salvar_ata(_ata("Segunda reunião sobre o gateway."), "2.txt")

    origens = [r["arquivo_origem"] for r in database.buscar_atas_por_palavra_chave("gateway")]
    assert origens == ["2.txt", "1.txt"]


def test_busca_com_termo_vazio_retorna_lista_vazia():
    database.salvar_ata(_ata("Qualquer coisa."), "a.txt")

    assert database.buscar_atas_por_palavra_chave("   ") == []


def test_tool_resume_reunioes_encontradas():
    database.salvar_ata(
        _ata(
            "Escopo da release 2.4.",
            tarefas=[Tarefa(tarefa="Subir o script de migração", responsavel="Júlia")],
        ),
        "reuniao_exemplo.txt",
    )

    texto = _buscar_reuniao_anterior("release 2.4")

    assert "1 reunião(ões) anterior(es)" in texto
    assert "reuniao_exemplo.txt" in texto
    assert "Subir o script de migração (responsável: Júlia, prazo: não definido)" in texto


def test_salvar_preserva_data_reuniao():
    database.salvar_ata(_ata("Escopo da release 2.4.", data_reuniao="16/09/2026"), "a.txt")

    [registro] = database.buscar_atas_por_palavra_chave("release")
    assert registro["ata"]["data_reuniao"] == "16/09/2026"


def test_tool_cita_data_da_reuniao_quando_existe():
    database.salvar_ata(_ata("Escopo da release 2.4.", data_reuniao="16/09/2026"), "a.txt")

    assert "- Reunião de 16/09/2026 (arquivo: a.txt)" in _buscar_reuniao_anterior("release")


def test_tool_sem_data_da_reuniao_usa_data_de_registro():
    database.salvar_ata(_ata("Escopo da release 2.4."), "a.txt")

    assert "Reunião sem data informada (ata registrada em" in _buscar_reuniao_anterior("release")


def test_tool_sem_resultado_avisa():
    assert "Nenhuma reunião anterior" in _buscar_reuniao_anterior("inexistente")
