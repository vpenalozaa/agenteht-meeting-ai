"""Testes das tarefas com status (tabela `tarefas` e CLI), sem chamar a API."""

import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import database  # noqa: E402
import main  # noqa: E402
from database import (  # noqa: E402
    StatusInvalidoError,
    TarefaNaoEncontradaError,
    atualizar_status,
    listar_tarefas,
    salvar_ata,
    tarefas_vencidas,
)
from exportar_html import gerar_html  # noqa: E402
from models import Ata, StatusTarefa, Tarefa  # noqa: E402

HOJE = date(2026, 9, 25)


@pytest.fixture(autouse=True)
def banco(tmp_path, monkeypatch):
    """Cada teste usa um arquivo SQLite próprio, fora de data/."""
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "data" / "agenteht.db")
    return database.DB_PATH


def _ata(*tarefas: Tarefa, resumo: str = "Status da release.") -> Ata:
    return Ata(
        tipo_reuniao="Alinhamento",
        resumo=resumo,
        data_reuniao="16/09/2026",
        tarefas=list(tarefas),
    )


def _tarefas_padrao() -> Ata:
    return _ata(
        Tarefa(tarefa="Revisar o rollback", responsavel="Júlia Santos", prazo="sexta",
               prazo_data="2026-09-18"),
        Tarefa(tarefa="Atualizar a documentação", responsavel="Bruno", prazo="dia 30",
               prazo_data="2026-09-30"),
        Tarefa(tarefa="Levantar chamados", responsavel=None, prazo=None),
        Tarefa(tarefa="Falar com a Mariana", responsavel="Mariana", prazo="amanhã",
               prazo_data="2026-09-17"),
    )


def _linhas(banco, sql: str) -> list[tuple]:
    with sqlite3.connect(banco) as conexao:
        return conexao.execute(sql).fetchall()


# ── Modelo ────────────────────────────────────────────────────────────────


def test_status_tem_os_quatro_valores():
    assert [s.value for s in StatusTarefa] == [
        "pendente", "em_andamento", "concluida", "cancelada",
    ]


def test_tarefa_do_agente_nao_tem_status():
    assert "status" not in Tarefa.model_fields
    assert "status" not in json.dumps(Ata.model_json_schema())


# ── Gravação junto com a ata ──────────────────────────────────────────────


def test_salvar_ata_grava_as_tarefas_na_tabela(banco):
    ata_id = salvar_ata(_tarefas_padrao(), "reuniao.txt")

    tarefas = listar_tarefas()
    assert len(tarefas) == 4
    assert {t.ata_id for t in tarefas} == {ata_id}
    assert all(t.status is StatusTarefa.PENDENTE for t in tarefas)
    assert all(t.concluida_em is None for t in tarefas)
    assert all(t.criada_em == t.atualizada_em for t in tarefas)
    rollback = next(t for t in tarefas if t.descricao == "Revisar o rollback")
    assert (rollback.responsavel, rollback.prazo, rollback.prazo_data) == (
        "Júlia Santos", "sexta", "2026-09-18",
    )
    assert rollback.arquivo_origem == "reuniao.txt"
    assert rollback.data_reuniao == "16/09/2026"


def test_coluna_json_continua_sendo_gravada(banco):
    salvar_ata(_tarefas_padrao(), "reuniao.txt")
    [registro] = database.buscar_atas_por_palavra_chave("rollback")
    assert registro["ata"]["tarefas"][0]["tarefa"] == "Revisar o rollback"


def test_ata_sem_tarefas_nao_grava_linhas(banco):
    salvar_ata(_ata(), "a.txt")
    assert listar_tarefas() == []


def test_ata_e_tarefas_na_mesma_transacao(banco, monkeypatch):
    def falha(*args, **kwargs):
        raise sqlite3.OperationalError("disco cheio")

    database.inicializar_banco()
    monkeypatch.setattr(database, "_inserir_tarefas", falha)
    with pytest.raises(sqlite3.OperationalError):
        salvar_ata(_tarefas_padrao(), "reuniao.txt")

    # A falha nas tarefas desfaz também a ata.
    assert _linhas(banco, "SELECT COUNT(*) FROM reunioes") == [(0,)]
    assert _linhas(banco, "SELECT COUNT(*) FROM tarefas") == [(0,)]


def test_chave_estrangeira_para_a_ata(banco):
    database.inicializar_banco()
    with sqlite3.connect(banco) as conexao:
        [fk] = conexao.execute("PRAGMA foreign_key_list(tarefas)").fetchall()
    assert (fk[2], fk[3], fk[4]) == ("reunioes", "ata_id", "id")


def test_banco_rejeita_status_fora_do_enum(banco):
    salvar_ata(_tarefas_padrao(), "a.txt")
    with pytest.raises(sqlite3.IntegrityError), sqlite3.connect(banco) as conexao:
        conexao.execute("UPDATE tarefas SET status = 'feito' WHERE id = 1")


# ── Migração ──────────────────────────────────────────────────────────────


def _criar_banco_antigo(banco) -> None:
    """Banco como ficava antes desta etapa: só `reunioes`, tarefas em JSON."""
    banco.parent.mkdir(parents=True, exist_ok=True)
    tarefas_1 = [
        {"tarefa": "Subir o script", "responsavel": "Júlia", "prazo": "25/09"},
        {"tarefa": "Revisar o rollback", "responsavel": None, "prazo": "sexta",
         "prazo_data": "2026-09-18"},
    ]
    tarefas_2 = [{"tarefa": "Data ruim", "responsavel": "Bruno", "prazo": "x",
                  "prazo_data": "18/09/2026"}]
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
                ("a.txt", "2026-09-16T10:00:00", "16/09/2026", "Daily", "Primeira.",
                 json.dumps(tarefas_1, ensure_ascii=False)),
                ("b.txt", "2026-09-17T10:00:00", None, "Daily", "Segunda.",
                 json.dumps(tarefas_2)),
                ("c.txt", "2026-09-18T10:00:00", None, "Daily", "Sem tarefas.", "[]"),
            ],
        )


def test_migracao_cria_tabela_e_popula_a_partir_do_json(banco):
    _criar_banco_antigo(banco)

    assert database.inicializar_banco() == 3

    tarefas = listar_tarefas()
    assert [(t.ata_id, t.descricao, t.prazo_data) for t in sorted(tarefas, key=lambda t: t.id)] == [
        (1, "Subir o script", None),
        (1, "Revisar o rollback", "2026-09-18"),
        (2, "Data ruim", None),  # prazo_data inválido no JSON não entra
    ]
    assert all(t.status is StatusTarefa.PENDENTE for t in tarefas)
    # criada_em das migradas é o registro da ata, não o momento da migração.
    assert {t.criada_em for t in tarefas if t.ata_id == 1} == {"2026-09-16T10:00:00"}
    # Nada da tabela antiga se perdeu.
    assert _linhas(banco, "SELECT arquivo_origem, resumo FROM reunioes ORDER BY id") == [
        ("a.txt", "Primeira."), ("b.txt", "Segunda."), ("c.txt", "Sem tarefas."),
    ]


def test_migracao_e_idempotente(banco):
    _criar_banco_antigo(banco)

    assert database.inicializar_banco() == 3
    atualizar_status(1, "concluida")
    assert database.inicializar_banco() == 0
    assert database.inicializar_banco() == 0

    assert _linhas(banco, "SELECT COUNT(*) FROM tarefas") == [(3,)]
    # Rodar de novo não desfaz o status já alterado.
    assert _linhas(banco, "SELECT status FROM tarefas WHERE id = 1") == [("concluida",)]


def test_ata_nova_depois_da_migracao_nao_duplica(banco):
    _criar_banco_antigo(banco)
    database.inicializar_banco()

    salvar_ata(_ata(Tarefa(tarefa="Nova tarefa")), "d.txt")
    database.inicializar_banco()

    assert len(listar_tarefas()) == 4


def test_migracao_ignora_json_corrompido(banco):
    _criar_banco_antigo(banco)
    with sqlite3.connect(banco) as conexao:
        conexao.execute("UPDATE reunioes SET tarefas = '{quebrado' WHERE id = 2")

    assert database.inicializar_banco() == 2


# ── Mudança de status ─────────────────────────────────────────────────────


@pytest.fixture
def tres_tarefas(banco):
    salvar_ata(_tarefas_padrao(), "reuniao.txt")
    return listar_tarefas()


@pytest.mark.parametrize("novo", list(StatusTarefa) + ["em_andamento", " Cancelada "])
def test_atualizar_status_valido(tres_tarefas, novo, monkeypatch):
    monkeypatch.setattr(database, "_agora", lambda: "2026-09-20T09:30:00")
    tarefa = atualizar_status(1, novo)
    assert tarefa.status == StatusTarefa(str(novo).strip().casefold())
    assert tarefa.atualizada_em == "2026-09-20T09:30:00"


@pytest.mark.parametrize("invalido", ["feito", "", "PENDENTE_X", "concluído"])
def test_atualizar_status_invalido(tres_tarefas, invalido):
    with pytest.raises(StatusInvalidoError, match="Status inválido.*pendente, em_andamento"):
        atualizar_status(1, invalido)
    assert listar_tarefas()[0].status is StatusTarefa.PENDENTE


def test_atualizar_status_id_inexistente(tres_tarefas):
    with pytest.raises(TarefaNaoEncontradaError, match="Tarefa 999 não encontrada"):
        atualizar_status(999, "concluida")


def test_concluir_preenche_concluida_em(tres_tarefas, monkeypatch):
    monkeypatch.setattr(database, "_agora", lambda: "2026-09-20T09:30:00")
    tarefa = atualizar_status(1, StatusTarefa.CONCLUIDA)
    assert tarefa.concluida_em == "2026-09-20T09:30:00"

    # Concluir de novo mantém a data original.
    monkeypatch.setattr(database, "_agora", lambda: "2026-09-22T08:00:00")
    assert atualizar_status(1, "concluida").concluida_em == "2026-09-20T09:30:00"

    # Reabrir limpa a data de conclusão.
    reaberta = atualizar_status(1, "em_andamento")
    assert reaberta.concluida_em is None
    assert reaberta.atualizada_em == "2026-09-22T08:00:00"


@pytest.mark.parametrize("status", ["pendente", "em_andamento", "cancelada"])
def test_outros_status_nao_preenchem_concluida_em(tres_tarefas, status):
    assert atualizar_status(1, status).concluida_em is None


# ── Listagem e filtros ────────────────────────────────────────────────────


def test_listagem_ordena_pelo_prazo_e_sem_prazo_no_fim(tres_tarefas):
    assert [t.descricao for t in listar_tarefas()] == [
        "Falar com a Mariana",       # 17/09
        "Revisar o rollback",        # 18/09
        "Atualizar a documentação",  # 30/09
        "Levantar chamados",         # sem prazo
    ]


def test_filtro_por_status(tres_tarefas):
    atualizar_status(2, "concluida")
    assert [t.id for t in listar_tarefas(status="concluida")] == [2]
    assert len(listar_tarefas(status=StatusTarefa.PENDENTE)) == 3
    assert listar_tarefas(status="cancelada") == []


def test_filtro_por_status_invalido(tres_tarefas):
    with pytest.raises(StatusInvalidoError):
        listar_tarefas(status="feito")


@pytest.mark.parametrize(
    "filtro, esperado",
    [
        ("Júlia", ["Revisar o rollback"]),
        ("julia", ["Revisar o rollback"]),        # sem acento
        ("JÚLIA SANTOS", ["Revisar o rollback"]),
        ("Ana", []),                              # não casa dentro de "Mariana"
        ("Mariana", ["Falar com a Mariana"]),
        ("Ninguém", []),
    ],
)
def test_filtro_por_responsavel(tres_tarefas, filtro, esperado):
    assert [t.descricao for t in listar_tarefas(responsavel=filtro)] == esperado


def test_filtros_combinados(tres_tarefas):
    atualizar_status(1, "em_andamento")
    assert [t.id for t in listar_tarefas(status="em_andamento", responsavel="julia")] == [1]
    assert listar_tarefas(status="pendente", responsavel="julia") == []


def test_tarefas_vencidas_com_hoje_fixo(tres_tarefas):
    # Em 25/09: 17/09 e 18/09 venceram; 30/09 ainda não; sem prazo nunca vence.
    assert [t.descricao for t in tarefas_vencidas(HOJE)] == [
        "Falar com a Mariana", "Revisar o rollback",
    ]
    # O próprio dia do prazo ainda não conta como vencido.
    assert [t.descricao for t in tarefas_vencidas(date(2026, 9, 18))] == ["Falar com a Mariana"]
    assert tarefas_vencidas(date(2026, 9, 17)) == []


def test_concluidas_e_canceladas_nao_vencem(tres_tarefas):
    rollback = next(t for t in listar_tarefas() if t.descricao == "Revisar o rollback")
    mariana = next(t for t in listar_tarefas() if t.descricao == "Falar com a Mariana")
    atualizar_status(rollback.id, "concluida")
    atualizar_status(mariana.id, "cancelada")
    assert tarefas_vencidas(HOJE) == []

    atualizar_status(mariana.id, "em_andamento")
    assert [t.id for t in tarefas_vencidas(HOJE)] == [mariana.id]


def test_listar_vencidas_usa_o_hoje_informado(tres_tarefas):
    assert listar_tarefas(vencidas=True, hoje=HOJE) == tarefas_vencidas(HOJE)
    assert [t.descricao for t in listar_tarefas(vencidas=True, responsavel="julia", hoje=HOJE)] == [
        "Revisar o rollback",
    ]


def test_prazo_exibido_em_dd_mm_aaaa(tres_tarefas):
    exibidos = {t.descricao: t.prazo_exibicao() for t in listar_tarefas()}
    assert exibidos["Revisar o rollback"] == "sexta (18/09/2026)"
    assert exibidos["Levantar chamados"] is None


# ── A ata continua igual ──────────────────────────────────────────────────


def test_ata_no_html_e_no_terminal_nao_mostra_status(capsys):
    ata = _tarefas_padrao()
    html = gerar_html(ata, "a.txt")
    main.imprimir_ata(ata)
    terminal = capsys.readouterr().out
    for texto in (html, terminal):
        assert "[pendente]" not in texto
        assert "em_andamento" not in texto
        assert "⏳" not in texto


# ── CLI ───────────────────────────────────────────────────────────────────


@pytest.fixture
def cli(tres_tarefas, monkeypatch):
    """Roda `python src/main.py <args>` com hoje fixo; devolve o código de saída."""
    monkeypatch.setattr(main, "_hoje", lambda: HOJE)

    def rodar(*args: str) -> int:
        monkeypatch.setattr(sys, "argv", ["main.py", *args])
        return main.main()

    return rodar


def test_cli_lista_todas_as_tarefas(cli, capsys):
    assert cli("tarefas", "listar") == 0
    saida = capsys.readouterr().out
    assert "TAREFAS (4)" in saida
    assert "#1  ⏳ [pendente]  Revisar o rollback" in saida
    assert "📅 sexta (18/09/2026)  ⚠️  vencida" in saida
    assert "📅 dia 30 (30/09/2026)\n" in saida  # não vencida
    assert "📅 sem prazo definido" in saida
    assert "📁 reuniao.txt (reunião de 16/09/2026)" in saida


def test_cli_filtra_por_status_responsavel_e_vencidas(cli, capsys):
    assert cli("tarefas", "listar", "--status", "pendente", "--responsavel", "julia",
               "--vencidas") == 0
    saida = capsys.readouterr().out
    assert "TAREFAS (1) — status pendente, responsável julia, vencidas em 25/09/2026" in saida
    assert "Revisar o rollback" in saida
    assert "Mariana" not in saida


def test_cli_lista_vazia(cli, capsys):
    assert cli("tarefas", "listar", "--status", "cancelada") == 0
    assert "Nenhuma tarefa encontrada." in capsys.readouterr().out


def test_cli_listar_com_status_invalido(cli, capsys):
    assert cli("tarefas", "listar", "--status", "feito") == 2
    assert "❌  Status inválido: 'feito'" in capsys.readouterr().err


def test_cli_muda_status(cli, capsys, monkeypatch):
    monkeypatch.setattr(database, "_agora", lambda: "2026-09-25T14:32:00")
    assert cli("tarefas", "status", "1", "concluida") == 0
    saida = capsys.readouterr().out
    assert "✔️  Tarefa #1: pendente → concluida" in saida
    assert "🏁 concluída em 25/09/2026 14:32" in saida
    assert "vencida" not in saida  # concluída não vence
    assert listar_tarefas(status="concluida")[0].id == 1


def test_cli_status_invalido(cli, capsys):
    assert cli("tarefas", "status", "1", "feito") == 2
    assert "❌  Status inválido: 'feito'. Use um destes:" in capsys.readouterr().err


def test_cli_id_inexistente(cli, capsys):
    assert cli("tarefas", "status", "999", "concluida") == 2
    assert "❌  Tarefa 999 não encontrada." in capsys.readouterr().err


@pytest.mark.parametrize("ruim", ["abc", "0", "-1"])
def test_cli_id_que_nao_e_numero(cli, capsys, ruim):
    with pytest.raises(SystemExit) as saida:
        cli("tarefas", "status", ruim, "concluida")
    assert saida.value.code == 2
    assert "id inválido" in capsys.readouterr().err


def test_cli_tarefas_sem_comando_pede_o_comando(cli, capsys):
    with pytest.raises(SystemExit) as saida:
        cli("tarefas")
    assert saida.value.code == 2
    assert "faltam argumentos obrigatórios: comando" in capsys.readouterr().err


def test_cli_comando_desconhecido_em_portugues(cli, capsys):
    with pytest.raises(SystemExit):
        cli("tarefas", "apagar")
    erro = capsys.readouterr().err
    assert "opção inválida: 'apagar'" in erro
    assert "escolha entre" in erro


def test_cli_ajuda_de_tarefas(cli, capsys):
    with pytest.raises(SystemExit) as saida:
        cli("tarefas", "listar", "--help")
    assert saida.value.code == 0
    ajuda = capsys.readouterr().out
    assert ajuda.startswith("Uso: python src/main.py tarefas listar")
    assert "--vencidas" in ajuda


def test_cli_de_analise_continua_igual(cli, tmp_path, monkeypatch, capsys):
    """Sem `tarefas` na frente, o primeiro argumento segue sendo a transcrição."""
    transcricao = tmp_path / "reuniao.txt"
    transcricao.write_text("Ana: vamos fechar o escopo.", encoding="utf-8")
    monkeypatch.setattr(main, "analisar_reuniao", lambda *a, **k: _ata())
    assert cli(str(transcricao)) == 0
    assert "ATA DE REUNIÃO" in capsys.readouterr().out


def test_arquivo_chamado_tarefas_continua_sendo_transcricao(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main._eh_comando_tarefas(["tarefas", "listar"])
    (tmp_path / "tarefas").write_text("Ana: oi", encoding="utf-8")
    assert not main._eh_comando_tarefas(["tarefas"])
