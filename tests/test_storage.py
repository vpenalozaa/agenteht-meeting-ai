"""Testes do histórico local (storage) e da tool de busca (não chamam a API)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import storage  # noqa: E402
from models import Ata, Decisao, Tarefa  # noqa: E402
from tools import _buscar_reuniao_anterior  # noqa: E402


@pytest.fixture(autouse=True)
def historico_temporario(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "HISTORICO_PATH", tmp_path / "data" / "historico.json")


def _ata(resumo: str, **extras) -> Ata:
    return Ata(tipo_reuniao="Alinhamento", resumo=resumo, **extras)


def test_historico_inexistente_retorna_lista_vazia():
    assert storage.buscar_atas_por_palavra_chave("release") == []


def test_salvar_cria_arquivo_e_busca_encontra():
    storage.salvar_ata(_ata("Escopo da release 2.4 fechado."), "reuniao.txt")

    assert storage.HISTORICO_PATH.is_file()
    [registro] = storage.buscar_atas_por_palavra_chave("release 2.4")
    assert registro["arquivo_origem"] == "reuniao.txt"
    assert registro["ata"]["resumo"] == "Escopo da release 2.4 fechado."
    assert "data_registro" in registro


def test_busca_ignora_maiusculas_e_acentos():
    storage.salvar_ata(_ata("Discussão sobre a Migração de Autenticação."), "a.txt")

    assert len(storage.buscar_atas_por_palavra_chave("migracao autenticacao")) == 1
    assert len(storage.buscar_atas_por_palavra_chave("MIGRAÇÃO")) == 1


def test_busca_olha_decisoes_e_tarefas_e_exige_todas_as_palavras():
    storage.salvar_ata(
        _ata(
            "Reunião de rotina.",
            decisoes=[Decisao(decisao="Adiar o redesign para a 2.5.")],
            tarefas=[Tarefa(tarefa="Falar com o cliente Vega", responsavel="Camila")],
        ),
        "a.txt",
    )

    assert len(storage.buscar_atas_por_palavra_chave("redesign")) == 1
    assert len(storage.buscar_atas_por_palavra_chave("cliente vega")) == 1
    assert storage.buscar_atas_por_palavra_chave("cliente orion") == []


def test_busca_retorna_mais_recentes_primeiro():
    storage.salvar_ata(_ata("Primeira reunião sobre o gateway."), "1.txt")
    storage.salvar_ata(_ata("Segunda reunião sobre o gateway."), "2.txt")

    origens = [r["arquivo_origem"] for r in storage.buscar_atas_por_palavra_chave("gateway")]
    assert origens == ["2.txt", "1.txt"]


def test_busca_com_termo_vazio_retorna_lista_vazia():
    storage.salvar_ata(_ata("Qualquer coisa."), "a.txt")

    assert storage.buscar_atas_por_palavra_chave("   ") == []


def test_tool_resume_reunioes_encontradas():
    storage.salvar_ata(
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
    storage.salvar_ata(_ata("Escopo da release 2.4.", data_reuniao="16/09/2026"), "a.txt")

    [registro] = storage.buscar_atas_por_palavra_chave("release")
    assert registro["ata"]["data_reuniao"] == "16/09/2026"


def test_tool_cita_data_da_reuniao_quando_existe():
    storage.salvar_ata(_ata("Escopo da release 2.4.", data_reuniao="16/09/2026"), "a.txt")

    assert "- Reunião de 16/09/2026 (arquivo: a.txt)" in _buscar_reuniao_anterior("release")


def test_tool_sem_data_da_reuniao_usa_data_de_registro():
    storage.salvar_ata(_ata("Escopo da release 2.4."), "a.txt")

    assert "Reunião sem data informada (ata registrada em" in _buscar_reuniao_anterior("release")


def test_tool_sem_resultado_avisa():
    assert "Nenhuma reunião anterior" in _buscar_reuniao_anterior("inexistente")
