"""Testes dos prazos como datas reais (prazo_data), sem chamar a API."""

import asyncio
import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

from agents import Agent, AgentOutputSchema, OpenAIChatCompletionsModel, RunContextWrapper  # noqa: E402
from agents.items import ModelResponse  # noqa: E402
from agents.usage import Usage  # noqa: E402
from openai.types.responses import ResponseOutputMessage, ResponseOutputText  # noqa: E402

import agent  # noqa: E402
import database  # noqa: E402
import main  # noqa: E402
from datas import data_iso, descrever_data, interpretar_data  # noqa: E402
from exportar_html import gerar_html  # noqa: E402
from guardrails import ContextoAnalise, corrigir_prazos, validar_saida  # noqa: E402
from models import Ata, Tarefa  # noqa: E402
from tools import _formatar_registro  # noqa: E402

REUNIAO = date(2026, 9, 16)  # quarta-feira
TRANSCRICAO = (RAIZ / "samples" / "reuniao_exemplo.txt").read_text(encoding="utf-8")


def _ata(*tarefas: Tarefa, data_reuniao: str | None = "16/09/2026") -> Ata:
    return Ata(
        tipo_reuniao="Alinhamento",
        resumo="Status da release.",
        data_reuniao=data_reuniao,
        tarefas=list(tarefas),
    )


# ── Leitura de datas ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "valor, esperado",
    [
        ("2026-09-18", date(2026, 9, 18)),
        (" 2026-09-18 ", date(2026, 9, 18)),
        ("18/09/2026", None),  # prazo_data só aceita ISO
        ("2026-9-18", None),
        ("20260918", None),
        ("2026-02-30", None),  # não existe
        ("2026-13-01", None),
        ("sexta", None),
        ("", None),
        (None, None),
    ],
)
def test_data_iso_aceita_so_iso_estrito_e_data_existente(valor, esperado):
    assert data_iso(valor) == esperado


@pytest.mark.parametrize(
    "texto, esperado",
    [
        ("16/09/2026", REUNIAO),
        ("Data: 16/09/26", REUNIAO),
        ("2026-09-16", REUNIAO),
        ("reunião de 16 de setembro de 2026", REUNIAO),
        ("16 de Março de 2026", date(2026, 3, 16)),
        ("16/09", None),  # sem ano não há data completa
        ("hoje é dia 16", None),
        ("31/02/2026", None),
        (None, None),
    ],
)
def test_interpretar_data_da_reuniao(texto, esperado):
    assert interpretar_data(texto) == esperado


def test_descricao_da_data_traz_dia_da_semana():
    assert descrever_data(REUNIAO) == "2026-09-16 (quarta-feira, 16/09/2026)"


# ── Modelo ────────────────────────────────────────────────────────────────


def test_tarefa_sem_prazo_data_continua_valida():
    tarefa = Tarefa(tarefa="Revisar o rollback", prazo="sexta")
    assert tarefa.prazo_data is None
    # Atas salvas antes do campo existir também carregam.
    antiga = Tarefa.model_validate({"tarefa": "Revisar", "responsavel": None, "prazo": "sexta"})
    assert antiga.prazo_data is None


def test_schema_de_saida_do_agente_inclui_prazo_data():
    schema = AgentOutputSchema(Ata).json_schema()
    tarefa = schema["$defs"]["Tarefa"]
    assert "prazo_data" in tarefa["properties"]
    assert "prazo" in tarefa["properties"]  # o texto original continua
    assert "prazo_data" in tarefa["required"]  # modo strict: campo sempre presente

    # A resposta do modelo é validada de volta para a Ata, com o campo novo.
    resposta = _ata(Tarefa(tarefa="Revisar", prazo="sexta", prazo_data="2026-09-18"))
    ata = AgentOutputSchema(Ata).validate_json(resposta.model_dump_json())
    assert ata.tarefas[0].prazo_data == "2026-09-18"


@pytest.mark.parametrize(
    "prazo, prazo_data, esperado",
    [
        ("sexta", "2026-09-18", "sexta (18/09/2026)"),
        ("18/09/2026", "2026-09-18", "18/09/2026"),  # não repete a mesma data
        ("sexta", None, "sexta"),
        ("sexta", "data-ruim", "sexta"),
        (None, None, None),
    ],
)
def test_prazo_exibicao_mostra_data_ao_lado_do_texto(prazo, prazo_data, esperado):
    tarefa = Tarefa(tarefa="Revisar", prazo=prazo, prazo_data=prazo_data)
    assert tarefa.prazo_exibicao() == esperado


# ── Guardrail de saída ────────────────────────────────────────────────────


def test_data_valida_e_mantida():
    ata = _ata(
        Tarefa(tarefa="Revisar", prazo="sexta", prazo_data="2026-09-18"),
        Tarefa(tarefa="Publicar", prazo="hoje", prazo_data="2026-09-16"),  # mesmo dia
    )
    assert corrigir_prazos(ata) == []
    assert [t.prazo_data for t in ata.tarefas] == ["2026-09-18", "2026-09-16"]


@pytest.mark.parametrize("invalida", ["18/09/2026", "2026-02-30", "sexta", "2026-9-18", ""])
def test_data_invalida_vira_null(invalida):
    ata = _ata(Tarefa(tarefa="Revisar", prazo="sexta", prazo_data=invalida))
    [removido] = corrigir_prazos(ata)
    assert ata.tarefas[0].prazo_data is None
    assert ata.tarefas[0].prazo == "sexta"  # o texto original é preservado
    assert "AAAA-MM-DD" in removido


def test_prazo_ausente_nao_ganha_data():
    ata = _ata(
        Tarefa(tarefa="Sem prazo", prazo=None, prazo_data=None),
        Tarefa(tarefa="Data inventada", prazo=None, prazo_data="2026-09-18"),
    )
    [removido] = corrigir_prazos(ata)
    assert [t.prazo_data for t in ata.tarefas] == [None, None]
    assert "não tem prazo" in removido


def test_data_anterior_a_reuniao_vira_null():
    ata = _ata(Tarefa(tarefa="Revisar", prazo="sexta", prazo_data="2026-09-11"))
    [removido] = corrigir_prazos(ata)
    assert ata.tarefas[0].prazo_data is None
    assert "anterior à data da reunião" in removido


def test_data_informada_tem_prioridade_sobre_a_da_ata():
    ata = _ata(Tarefa(tarefa="Revisar", prazo="sexta", prazo_data="2026-09-18"))
    corrigir_prazos(ata, data_reuniao=date(2026, 9, 20))
    assert ata.tarefas[0].prazo_data is None


def test_sem_data_da_reuniao_so_aceita_data_completa_escrita_no_prazo():
    ata = _ata(
        Tarefa(tarefa="Relativo", prazo="sexta", prazo_data="2026-09-18"),
        Tarefa(tarefa="Sem ano", prazo="25/09", prazo_data="2026-09-25"),
        Tarefa(tarefa="Completo", prazo="até 25/09/2026", prazo_data="2026-09-25"),
        data_reuniao="dia 16",  # sem data completa
    )
    removidos = corrigir_prazos(ata)
    assert [t.prazo_data for t in ata.tarefas] == [None, None, "2026-09-25"]
    assert len(removidos) == 2


def test_guardrail_do_sdk_corrige_prazo_com_aviso_e_sem_reprovar(capsys):
    ata = _ata(
        Tarefa(tarefa="Revisar", prazo="sexta", prazo_data="2026-09-18"),
        Tarefa(tarefa="Antiga", prazo="ontem", prazo_data="2026-09-15"),
    )
    contexto = RunContextWrapper(context=ContextoAnalise(transcricao=TRANSCRICAO))
    resultado = asyncio.run(validar_saida.run(contexto, Agent(name="teste"), ata)).output

    assert not resultado.tripwire_triggered
    assert [t.prazo_data for t in ata.tarefas] == ["2026-09-18", None]
    erro = capsys.readouterr().err
    assert "'2026-09-15' (Antiga): é anterior à data da reunião" in erro


# ── Agente: a data da reunião chega ao modelo ─────────────────────────────


@pytest.fixture
def api(monkeypatch):
    """Modelo simulado que responde com `api.resposta`; guarda as instruções."""
    estado = {"instrucoes": [], "resposta": _ata(), "salvas": []}

    async def get_response(self, system_instructions, *args, **kwargs):
        estado["instrucoes"].append(system_instructions)
        texto = estado["resposta"].model_dump_json()
        mensagem = ResponseOutputMessage(
            id="msg_1", type="message", role="assistant", status="completed",
            content=[ResponseOutputText(type="output_text", text=texto, annotations=[])],
        )
        return ModelResponse(output=[mensagem], usage=Usage(), response_id=None)

    monkeypatch.setattr(OpenAIChatCompletionsModel, "get_response", get_response)
    monkeypatch.setattr(agent, "carregar_api_key", lambda: "chave-de-teste")
    monkeypatch.setattr(
        agent, "salvar_ata", lambda ata, origem, **kwargs: estado["salvas"].append(ata)
    )
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    return estado


def test_sem_data_informada_as_instrucoes_nao_mudam():
    assert agent._instrucoes({}) == agent.SYSTEM_PROMPT


def test_data_informada_entra_nas_instrucoes_e_no_guardrail(api):
    api["resposta"] = _ata(
        Tarefa(tarefa="Revisar", prazo="sexta", prazo_data="2026-09-18"),
        Tarefa(tarefa="Antiga", prazo="dia 10", prazo_data="2026-09-10"),
        data_reuniao=None,  # a transcrição não trazia a data
    )

    ata = agent.analisar_reuniao(TRANSCRICAO, data_reuniao=REUNIAO)

    [instrucoes] = api["instrucoes"]
    assert "DATA DA REUNIÃO INFORMADA" in instrucoes
    assert "2026-09-16 (quarta-feira, 16/09/2026)" in instrucoes
    assert ata.data_reuniao == "16/09/2026"
    assert [t.prazo_data for t in ata.tarefas] == ["2026-09-18", None]
    assert api["salvas"] == [ata]  # salva já corrigida


def test_data_escrita_na_transcricao_nao_e_sobrescrita(api):
    api["resposta"] = _ata(data_reuniao="15/09/2026")
    ata = agent.analisar_reuniao(TRANSCRICAO, data_reuniao=REUNIAO)
    assert ata.data_reuniao == "15/09/2026"


# ── Banco de dados ────────────────────────────────────────────────────────


@pytest.fixture
def banco(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "data" / "agenteht.db")
    return database.DB_PATH


def test_salvar_preserva_prazo_data_e_data_iso(banco):
    database.salvar_ata(
        _ata(Tarefa(tarefa="Revisar rollback", prazo="sexta", prazo_data="2026-09-18")),
        "a.txt",
    )
    [registro] = database.buscar_atas_por_palavra_chave("rollback")
    assert registro["ata"]["tarefas"][0]["prazo_data"] == "2026-09-18"
    assert Ata(**registro["ata"]).tarefas[0].prazo_exibicao() == "sexta (18/09/2026)"
    with sqlite3.connect(banco) as conexao:
        [(iso,)] = conexao.execute("SELECT data_reuniao_iso FROM reunioes").fetchall()
    assert iso == "2026-09-16"


def test_migracao_de_banco_antigo_adiciona_coluna_sem_perder_dados(banco):
    # Banco no formato anterior: sem data_reuniao_iso e tarefas sem prazo_data.
    banco.parent.mkdir(parents=True)
    tarefas_antigas = [{"tarefa": "Subir o script", "responsavel": "Júlia", "prazo": "sexta"}]
    with sqlite3.connect(banco) as conexao:
        conexao.execute(
            """
            CREATE TABLE reunioes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                arquivo_origem TEXT NOT NULL, data_registro TEXT NOT NULL,
                data_reuniao TEXT, tipo_reuniao TEXT NOT NULL, resumo TEXT NOT NULL,
                decisoes TEXT NOT NULL DEFAULT '[]', tarefas TEXT NOT NULL DEFAULT '[]',
                riscos TEXT NOT NULL DEFAULT '[]',
                perguntas_abertas TEXT NOT NULL DEFAULT '[]'
            )
            """
        )
        conexao.executemany(
            "INSERT INTO reunioes (arquivo_origem, data_registro, data_reuniao, "
            "tipo_reuniao, resumo, tarefas) VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("antiga.txt", "2026-09-16T10:00:00", "16/09/2026", "Daily",
                 "Migração antiga.", json.dumps(tarefas_antigas, ensure_ascii=False)),
                ("sem_data.txt", "2026-09-17T10:00:00", None, "Daily", "Sem data.", "[]"),
            ],
        )

    database.inicializar_banco()
    database.inicializar_banco()  # rodar de novo não quebra nem duplica

    with sqlite3.connect(banco) as conexao:
        colunas = [linha[1] for linha in conexao.execute("PRAGMA table_info(reunioes)")]
        linhas = conexao.execute(
            "SELECT arquivo_origem, data_reuniao, data_reuniao_iso FROM reunioes ORDER BY id"
        ).fetchall()
    assert colunas.count("data_reuniao_iso") == 1
    assert linhas == [
        ("antiga.txt", "16/09/2026", "2026-09-16"),
        ("sem_data.txt", None, None),
    ]

    # A ata antiga continua legível, com prazo_data = null.
    [registro] = database.buscar_atas_por_palavra_chave("migração antiga")
    tarefa = Ata(**registro["ata"]).tarefas[0]
    assert (tarefa.prazo, tarefa.prazo_data) == ("sexta", None)

    # E o banco migrado aceita atas novas.
    database.salvar_ata(_ata(Tarefa(tarefa="Nova", prazo="sexta", prazo_data="2026-09-18")), "n.txt")
    assert len(database.buscar_atas_por_palavra_chave("status da release")) == 1


# ── Exibição ──────────────────────────────────────────────────────────────


def test_html_mostra_data_ao_lado_do_texto_original():
    html = gerar_html(
        _ata(
            Tarefa(tarefa="Revisar", prazo="sexta", prazo_data="2026-09-18"),
            Tarefa(tarefa="Vago", prazo="em breve", prazo_data=None),
        ),
        "a.txt",
    )
    assert '<td class="curto">sexta (18/09/2026)</td>' in html
    assert '<td class="curto">em breve</td>' in html


def test_ata_do_terminal_mostra_data_ao_lado_do_texto_original(capsys):
    main.imprimir_ata(
        _ata(
            Tarefa(tarefa="Revisar", responsavel="Júlia", prazo="sexta", prazo_data="2026-09-18"),
            Tarefa(tarefa="Sem prazo"),
        )
    )
    saida = capsys.readouterr().out
    assert "📅 sexta (18/09/2026)" in saida
    assert "📅 sem prazo definido" in saida


def test_historico_para_o_agente_mostra_a_data():
    registro = {"ata": _ata(Tarefa(tarefa="Revisar", prazo="sexta", prazo_data="2026-09-18")).model_dump()}
    assert "prazo: sexta (18/09/2026)" in _formatar_registro(registro)


# ── CLI ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("valor", ["2026-09-16", "16/09/2026"])
def test_cli_aceita_data_da_reuniao(valor):
    args = main._criar_parser().parse_args(["reuniao.txt", "--data", valor])
    assert args.data == REUNIAO


def test_cli_sem_data_fica_none():
    assert main._criar_parser().parse_args(["reuniao.txt"]).data is None


@pytest.mark.parametrize("valor", ["16/09", "2026-02-30", "sexta"])
def test_cli_rejeita_data_invalida(valor, capsys):
    with pytest.raises(SystemExit) as saida:
        main._criar_parser().parse_args(["reuniao.txt", "--data", valor])
    assert saida.value.code == 2
    assert "data inválida" in capsys.readouterr().err


def test_cli_repassa_a_data_ao_agente(tmp_path, monkeypatch):
    transcricao = tmp_path / "reuniao.txt"
    transcricao.write_text("Ana: vamos fechar o escopo.", encoding="utf-8")
    recebido = {}

    def analisar(texto, arquivo_origem, **kwargs):
        recebido.update(kwargs)
        return _ata()

    monkeypatch.setattr(main, "analisar_reuniao", analisar)
    monkeypatch.setattr(sys, "argv", ["main.py", str(transcricao), "--data", "2026-09-16"])
    assert main.main() == 0
    assert recebido == {"data_reuniao": REUNIAO}
