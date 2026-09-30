"""Testes dos modelos Pydantic da ata (não chamam a API)."""

import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from models import Ata, Decisao, PerguntaAberta, Risco, Tarefa  # noqa: E402


def _ata_completa() -> dict:
    return {
        "tipo_reuniao": "Planejamento de sprint",
        "data_reuniao": "16/09/2026",
        "resumo": "Reunião para definir o escopo da release 2.4.",
        "decisoes": [
            {"decisao": "Redesign adiado para a 2.5.", "contexto": "Falta de prazo."}
        ],
        "tarefas": [
            {"tarefa": "Subir o script de migração", "responsavel": "Júlia", "prazo": "25/09"}
        ],
        "riscos": [{"descricao": "Migração sem rollback.", "severidade": "Alta"}],
        "perguntas_abertas": [{"pergunta": "Qual é o timeout do gateway?"}],
    }


def test_ata_valida_com_todos_os_campos():
    ata = Ata.model_validate(_ata_completa())

    assert ata.tipo_reuniao == "Planejamento de sprint"
    assert ata.data_reuniao == "16/09/2026"
    assert ata.decisoes == [
        Decisao(decisao="Redesign adiado para a 2.5.", contexto="Falta de prazo.")
    ]
    assert ata.tarefas == [
        Tarefa(tarefa="Subir o script de migração", responsavel="Júlia", prazo="25/09")
    ]
    assert ata.riscos == [Risco(descricao="Migração sem rollback.", severidade="Alta")]
    assert ata.perguntas_abertas == [PerguntaAberta(pergunta="Qual é o timeout do gateway?")]


def test_ata_valida_com_listas_vazias():
    dados = _ata_completa() | {
        "decisoes": [],
        "tarefas": [],
        "riscos": [],
        "perguntas_abertas": [],
    }
    ata = Ata.model_validate(dados)

    assert ata.decisoes == []
    assert ata.tarefas == []
    assert ata.riscos == []
    assert ata.perguntas_abertas == []


def test_listas_omitidas_viram_listas_vazias():
    ata = Ata(tipo_reuniao="Daily", resumo="Só status.")

    assert ata.decisoes == ata.tarefas == ata.riscos == ata.perguntas_abertas == []
    assert ata.data_reuniao is None


def test_campos_opcionais_aceitam_null():
    tarefa = Tarefa(tarefa="Levantar números de chamados", responsavel=None, prazo=None)
    risco = Risco(descricao="Débito de permissões.", severidade=None)
    decisao = Decisao(decisao="Adiar o checklist.")

    assert tarefa.responsavel is None and tarefa.prazo is None
    assert risco.severidade is None
    assert decisao.contexto is None


@pytest.mark.parametrize("campo", ["tipo_reuniao", "resumo"])
def test_ata_sem_campo_obrigatorio_gera_erro(campo):
    dados = _ata_completa()
    del dados[campo]

    with pytest.raises(ValidationError) as erro:
        Ata.model_validate(dados)

    assert erro.value.errors()[0]["loc"] == (campo,)
    assert erro.value.errors()[0]["type"] == "missing"


@pytest.mark.parametrize(
    ("modelo", "campo"),
    [
        (Decisao, "decisao"),
        (Tarefa, "tarefa"),
        (Risco, "descricao"),
        (PerguntaAberta, "pergunta"),
    ],
)
def test_item_sem_campo_obrigatorio_gera_erro(modelo, campo):
    with pytest.raises(ValidationError) as erro:
        modelo.model_validate({})

    assert erro.value.errors()[0]["loc"] == (campo,)


def test_item_invalido_dentro_da_ata_gera_erro():
    dados = _ata_completa() | {"tarefas": [{"responsavel": "Júlia"}]}

    with pytest.raises(ValidationError) as erro:
        Ata.model_validate(dados)

    assert erro.value.errors()[0]["loc"] == ("tarefas", 0, "tarefa")
