"""Testes dos guardrails de entrada e saída (não chamam a API)."""

import asyncio
import sys
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

from agents import Agent, RunContextWrapper  # noqa: E402

from guardrails import (  # noqa: E402
    ContextoAnalise,
    mensagem_responsaveis_ausentes,
    responsaveis_ausentes,
    validar_entrada,
    validar_saida,
    verificar_transcricao,
)
from models import Ata, Tarefa  # noqa: E402

SAMPLES = sorted((RAIZ / "samples").glob("*.txt"))
TRANSCRICAO_CURTA = """\
Data: 30/09/2026
Participantes: Camila, Júlia

Camila: Júlia, o script de migração subiu?
Júlia: Subiu ontem para homologação.
Camila: Ótimo. Então revise o rollback até sexta.
"""
NOTICIA = (
    "O Banco Central anunciou nesta quarta-feira a manutenção da taxa básica "
    "de juros. Segundo o comunicado, a decisão reflete o cenário de inflação "
    "controlada e a desaceleração da atividade econômica no último trimestre. "
    "Analistas esperam novos cortes a partir do próximo ano."
)


def _rodar_entrada(texto: str):
    contexto = RunContextWrapper(context=ContextoAnalise(transcricao=texto))
    agente = Agent(name="teste")
    return asyncio.run(validar_entrada.run(agente, texto, contexto)).output


def _rodar_saida(ata: Ata, transcricao: str):
    contexto = RunContextWrapper(context=ContextoAnalise(transcricao=transcricao))
    agente = Agent(name="teste")
    return asyncio.run(validar_saida.run(contexto, agente, ata)).output


def _ata(*responsaveis: str | None) -> Ata:
    return Ata(
        tipo_reuniao="Acompanhamento",
        resumo="Status da migração.",
        tarefas=[Tarefa(tarefa=f"Tarefa {i}", responsavel=r) for i, r in enumerate(responsaveis)],
    )


# ---------- guardrail de entrada ----------


@pytest.mark.parametrize("texto", ["", "   \n\t  "])
def test_entrada_rejeita_texto_vazio(texto):
    resultado = _rodar_entrada(texto)

    assert resultado.tripwire_triggered
    assert "vazio" in resultado.output_info


def test_entrada_rejeita_texto_curto():
    resultado = _rodar_entrada("Ana: oi\nBruno: oi\nAna: tchau")

    assert resultado.tripwire_triggered
    assert "mínimo é 100" in resultado.output_info


def test_entrada_rejeita_texto_sem_dialogo():
    resultado = _rodar_entrada(NOTICIA)

    assert resultado.tripwire_triggered
    assert "falas atribuídas" in resultado.output_info


def test_entrada_nao_conta_cabecalho_como_falante():
    # Só "Data:" e "Participantes:" têm formato de fala, e não são falantes.
    texto = "Data: 30/09/2026\nParticipantes: Ana, Bruno\n\n" + NOTICIA

    assert verificar_transcricao(texto) is not None


def test_entrada_rejeita_monologo():
    texto = "\n".join(f"Ana: este é o parágrafo {i} do meu relatório mensal." for i in range(5))

    assert "de 2 ou mais pessoas" in verificar_transcricao(texto)


@pytest.mark.parametrize("sample", SAMPLES, ids=lambda p: p.name)
def test_entrada_aceita_samples(sample):
    resultado = _rodar_entrada(sample.read_text(encoding="utf-8"))

    assert not resultado.tripwire_triggered, resultado.output_info


def test_entrada_aceita_formatos_com_horario_e_papel():
    texto = (
        "[10:01] Camila (PO): bom dia, vamos começar pela migração.\n"
        "[10:02] Rafael Souza: bom dia. O script está pronto?\n"
        "10:03 - Júlia: está, subi ontem para homologação.\n"
    )

    assert verificar_transcricao(texto) is None


def test_entrada_aceita_nomes_completos_do_teams():
    texto = (
        "Maria Eduarda de Souza Lima: bom dia, vamos começar pela migração.\n"
        "Ana Clara D'Ávila: bom dia. O script está pronto?\n"
        "Ana Clara D’Ávila: pergunto porque o deploy é amanhã.\n"
        "Jean-Pierre dos Santos e Silva (TI): está, subi ontem para homologação.\n"
    )

    assert verificar_transcricao(texto) is None


def test_entrada_aceita_nome_de_ate_8_palavras():
    oito = "Maria Eduarda Cristina de Souza Lima dos Reis"
    nove = "Maria Eduarda Cristina de Souza Lima dos Reis Neto"
    falas = "\n".join(
        f"{nome}: esta é a fala {i} sobre o andamento da migração."
        for i, nome in enumerate([oito, "Bruno Lima", oito, "Bruno Lima"])
    )

    assert verificar_transcricao(falas) is None
    assert verificar_transcricao(falas.replace(oito, nove)) is not None


def test_entrada_nao_conta_frase_longa_terminada_em_dois_pontos_como_falante():
    # 6 palavras minúsculas antes do ":" são frase, não nome.
    texto = (
        "A pauta de hoje é esta: migração.\n"
        "O que ficou decidido foi isto: adiar.\n"
        "Ana: o resto fica para a próxima semana, combinado com todo mundo.\n"
    )

    assert verificar_transcricao(texto) is not None


def test_entrada_continua_ignorando_cabecalhos_com_nomes_longos():
    texto = (
        "Data: 20/10/2026\n"
        "Participantes: Maria Eduarda de Souza Lima, Ana Clara D'Ávila\n"
        "Pauta: migração do portal de chamados\n"
        "Maria Eduarda de Souza Lima: bom dia, vamos começar pela migração.\n"
    )

    assert verificar_transcricao(texto) is not None


def test_guardrail_de_entrada_roda_antes_do_modelo():
    assert validar_entrada.run_in_parallel is False


# ---------- guardrail de saída ----------


def test_saida_anula_responsavel_ausente_sem_reprovar(capsys):
    ata = _ata("Júlia", "Fernando")

    resultado = _rodar_saida(ata, TRANSCRICAO_CURTA)

    assert not resultado.tripwire_triggered
    assert resultado.output_info == ["Fernando"]
    assert [t.responsavel for t in ata.tarefas] == ["Júlia", None]
    assert (
        "⚠️  Responsável 'Fernando' não encontrado na transcrição "
        "— campo definido como null"
    ) in capsys.readouterr().err


def test_saida_nao_altera_responsaveis_presentes_ignorando_caixa_e_acentos(capsys):
    ata = _ata("Júlia", "JULIA", "camila", None)

    resultado = _rodar_saida(ata, TRANSCRICAO_CURTA)

    assert not resultado.tripwire_triggered
    assert resultado.output_info == []
    assert [t.responsavel for t in ata.tarefas] == ["Júlia", "JULIA", "camila", None]
    assert capsys.readouterr().err == ""


def test_saida_aceita_ata_sem_tarefas():
    assert not _rodar_saida(_ata(), TRANSCRICAO_CURTA).tripwire_triggered


def test_saida_aceita_nome_mais_completo_que_na_transcricao():
    # A transcrição só diz "Júlia"; o modelo escreveu o nome completo.
    ata = _ata("Júlia Santos", "Camila Ribeiro")

    assert responsaveis_ausentes(ata, TRANSCRICAO_CURTA) == []
    assert _rodar_saida(ata, TRANSCRICAO_CURTA).output_info == []
    assert [t.responsavel for t in ata.tarefas] == ["Júlia Santos", "Camila Ribeiro"]


@pytest.mark.parametrize(
    "responsavel", ["Maria", "Maria Eduarda", "Eduarda Lima", "maria eduarda souza"]
)
def test_saida_aceita_parte_do_nome_completo_da_transcricao(responsavel):
    # O Teams escreve o nome completo da conta; o modelo costuma citar só o primeiro.
    transcricao = (
        "Maria Eduarda de Souza Lima: eu reviso o rollback até sexta.\n"
        "Ana Clara D'Ávila: combinado."
    )
    ata = _ata(responsavel, "Ana Clara")

    assert _rodar_saida(ata, transcricao).output_info == []
    assert [t.responsavel for t in ata.tarefas] == [responsavel, "Ana Clara"]


def test_saida_nao_aceita_so_pela_particula_do_nome():
    # "de"/"da" aparecem em qualquer texto e não identificam ninguém.
    assert responsaveis_ausentes(_ata("Fernando de Souza"), TRANSCRICAO_CURTA) == [
        "Fernando de Souza"
    ]


def test_saida_exige_palavra_inteira():
    # "Ana" não pode casar dentro de "Mariana".
    assert responsaveis_ausentes(_ata("Ana"), "Mariana: bom dia a todos.") == ["Ana"]
    assert responsaveis_ausentes(_ata("Ana Paula"), "Mariana: bom dia a todos.") == [
        "Ana Paula"
    ]


def test_saida_lista_cada_nome_ausente_uma_vez():
    assert responsaveis_ausentes(_ata("Pedro", "Pedro", "Lia"), TRANSCRICAO_CURTA) == [
        "Pedro",
        "Lia",
    ]


def test_saida_mensagem_no_plural_com_varios_ausentes(capsys):
    ata = _ata("Pedro", "Júlia", "Lia", "Pedro")

    _rodar_saida(ata, TRANSCRICAO_CURTA)

    assert [t.responsavel for t in ata.tarefas] == [None, "Júlia", None, None]
    assert (
        "⚠️  Responsáveis 'Pedro' e 'Lia' não encontrados na transcrição "
        "— campos definidos como null"
    ) in capsys.readouterr().err


def test_mensagem_com_tres_nomes():
    assert mensagem_responsaveis_ausentes(["A", "B", "C"]).startswith(
        "⚠️  Responsáveis 'A', 'B' e 'C' não encontrados"
    )
