"""Auditoria: cadeia de hashes, append-only, sanitização, falha tolerada,
migração (atas antigas viram aprovadas) e a CLI. Só dados fictícios."""

import json
import sqlite3
import sys
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import auditoria  # noqa: E402
import database  # noqa: E402
import main  # noqa: E402
import revisao  # noqa: E402
from models import Ata, Tarefa  # noqa: E402

# Valores fictícios com o formato de chaves e tokens reais.
CHAVE_HEX = "0123456789abcdef0123456789abcdef"  # 32 hex, como a API key do Trello
TOKEN_ATTA = "ATTA" + "f" * 64
CHAVE_GOOGLE = "AIza" + "X" * 35


def _linhas():
    with sqlite3.connect(database.DB_PATH) as conexao:
        conexao.row_factory = sqlite3.Row
        return conexao.execute("SELECT * FROM auditoria ORDER BY id").fetchall()


def _sem_triggers(conexao):
    conexao.execute("DROP TRIGGER auditoria_bloqueia_update")
    conexao.execute("DROP TRIGGER auditoria_bloqueia_delete")


def _tres_eventos():
    assert auditoria.registrar("evento_a", "ata", 1, {"n": 1})
    assert auditoria.registrar("evento_b", "tarefa", 2, {"n": 2})
    assert auditoria.registrar("evento_c", None, None, {"n": 3})


# ── Cadeia de hashes ──────────────────────────────────────────────────────


def test_cada_registro_encadeia_o_hash_do_anterior():
    _tres_eventos()
    linhas = _linhas()

    assert [linha["id"] for linha in linhas] == [1, 2, 3]
    assert linhas[0]["hash_anterior"] == auditoria.HASH_INICIAL
    assert linhas[1]["hash_anterior"] == linhas[0]["hash"]
    assert linhas[2]["hash_anterior"] == linhas[1]["hash"]
    for linha in linhas:
        esperado = auditoria.calcular_hash(
            linha["hash_anterior"], linha["id"], linha["criado_em"], linha["evento"],
            linha["entidade"], linha["entidade_id"], linha["detalhes"],
        )
        assert linha["hash"] == esperado
        assert linha["criado_em"].endswith("+00:00")  # UTC


def test_verificar_confirma_cadeia_integra():
    _tres_eventos()
    resultado = auditoria.verificar()

    assert resultado.integra and resultado.total == 3
    assert resultado.ultimo_hash == _linhas()[-1]["hash"]


def test_verificar_sem_registros_e_integra():
    resultado = auditoria.verificar()
    assert resultado.integra and resultado.total == 0 and resultado.ultimo_hash is None


def test_conteudo_adulterado_e_detectado_na_propria_linha():
    _tres_eventos()
    with sqlite3.connect(database.DB_PATH) as conexao:
        _sem_triggers(conexao)
        conexao.execute("UPDATE auditoria SET detalhes = '{\"n\":99}' WHERE id = 2")

    resultado = auditoria.verificar()
    assert not resultado.integra
    assert resultado.primeira_invalida == 2
    assert "conteúdo" in resultado.motivo


def test_linha_adulterada_com_hash_recalculado_quebra_a_seguinte():
    _tres_eventos()
    linha = _linhas()[1]
    novo_hash = auditoria.calcular_hash(
        linha["hash_anterior"], 2, linha["criado_em"], "evento_falso", linha["entidade"],
        linha["entidade_id"], linha["detalhes"],
    )
    with sqlite3.connect(database.DB_PATH) as conexao:
        _sem_triggers(conexao)
        conexao.execute(
            "UPDATE auditoria SET evento = 'evento_falso', hash = ? WHERE id = 2", (novo_hash,)
        )

    resultado = auditoria.verificar()
    assert resultado.primeira_invalida == 3
    assert "hash_anterior" in resultado.motivo


def test_linha_apagada_no_meio_e_detectada():
    _tres_eventos()
    with sqlite3.connect(database.DB_PATH) as conexao:
        _sem_triggers(conexao)
        conexao.execute("DELETE FROM auditoria WHERE id = 2")

    resultado = auditoria.verificar()
    assert resultado.primeira_invalida == 3
    assert "#2" in resultado.motivo


def test_data_adulterada_e_detectada():
    _tres_eventos()
    with sqlite3.connect(database.DB_PATH) as conexao:
        _sem_triggers(conexao)
        conexao.execute("UPDATE auditoria SET criado_em = '2020-01-01T00:00:00+00:00' WHERE id = 1")

    assert auditoria.verificar().primeira_invalida == 1


# ── Append-only ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE auditoria SET evento = 'outro' WHERE id = 1",
        "UPDATE auditoria SET detalhes = '{}'",
        "DELETE FROM auditoria WHERE id = 1",
        "DELETE FROM auditoria",
    ],
)
def test_triggers_bloqueiam_update_e_delete(sql):
    _tres_eventos()
    with sqlite3.connect(database.DB_PATH) as conexao:
        with pytest.raises(sqlite3.DatabaseError, match="somente de inclusão"):
            conexao.execute(sql)

    assert len(_linhas()) == 3
    assert auditoria.verificar().integra


def test_insert_continua_permitido_e_ids_sao_sequenciais():
    _tres_eventos()
    auditoria.registrar("evento_d")
    assert [linha["id"] for linha in _linhas()] == [1, 2, 3, 4]


# ── Sanitização ──────────────────────────────────────────────────────────


def test_sanitizar_mascara_emails_completos():
    limpo = auditoria.sanitizar(
        {"destinos": ["fulano@exemplo.com", "beltrana.silva@empresa.exemplo.com.br"],
         "nota": "enviado para ciclano@exemplo.com hoje"}
    )
    texto = json.dumps(limpo)
    assert "fulano@" not in texto and "beltrana.silva@" not in texto and "ciclano@" not in texto
    assert limpo["destinos"] == ["f***@exemplo.com", "b***@empresa.exemplo.com.br"]
    assert limpo["nota"] == "enviado para c***@exemplo.com hoje"


def test_sanitizar_mantem_email_ja_mascarado():
    assert auditoria.sanitizar("f***@exemplo.com") == "f***@exemplo.com"


@pytest.mark.parametrize("chave", ["api_key", "TRELLO_TOKEN", "senha", "password", "secret", "Authorization"])
def test_sanitizar_remove_valor_de_chave_com_cara_de_segredo(chave):
    assert auditoria.sanitizar({chave: "qualquer-valor"}) == {chave: auditoria.REMOVIDO}


@pytest.mark.parametrize("segredo", [CHAVE_HEX, TOKEN_ATTA, CHAVE_GOOGLE, "f" * 64])
def test_sanitizar_remove_valores_de_chaves_em_qualquer_texto(segredo):
    limpo = auditoria.sanitizar({"erro": f"falhou com {segredo} no meio"})
    assert segredo not in limpo["erro"]
    assert auditoria.REMOVIDO in limpo["erro"]


def test_sanitizar_remove_token_em_url_e_cabecalho():
    limpo = auditoria.sanitizar(
        {"erro": "GET https://api.exemplo.com/1/cards?key=abc123&token=xyz789 falhou",
         "cabecalho": "OAuth oauth_consumer_key=\"abc\""}
    )
    assert "abc123" not in limpo["erro"] and "xyz789" not in limpo["erro"]
    assert "key=" in limpo["erro"]  # o nome do parâmetro fica, o valor some
    assert limpo["cabecalho"] == auditoria.REMOVIDO


def test_sanitizar_remove_valor_das_variaveis_secretas_do_ambiente(monkeypatch):
    monkeypatch.setenv("TRELLO_TOKEN", "segredo-ficticio-curto")
    limpo = auditoria.sanitizar({"erro": "resposta: segredo-ficticio-curto inválido"})
    assert "segredo-ficticio-curto" not in limpo["erro"]


def test_sanitizar_omite_conteudo_da_ata_e_da_transcricao():
    limpo = auditoria.sanitizar(
        {"transcricao": "Ana: texto da reunião", "resumo": "Resumo", "descricao": "Revisar X",
         "tarefas": 3, "arquivo": "reuniao.txt"}
    )
    assert limpo == {
        "transcricao": auditoria.OMITIDO, "resumo": auditoria.OMITIDO,
        "descricao": auditoria.OMITIDO, "tarefas": 3, "arquivo": "reuniao.txt",
    }


def test_sanitizar_percorre_estruturas_e_limita_textos_longos():
    limpo = auditoria.sanitizar({"a": [{"senha": "x"}, {"b": "y" * 500}], "n": None, "ok": True})
    assert limpo["a"][0] == {"senha": auditoria.REMOVIDO}
    assert len(limpo["a"][1]["b"]) == auditoria.MAX_TEXTO
    assert limpo["n"] is None and limpo["ok"] is True


def test_registrar_grava_sempre_sanitizado():
    auditoria.registrar(
        "teste", "ata", 1,
        {"email": "fulano@exemplo.com", "token": TOKEN_ATTA, "resumo": "conteúdo da ata",
         "erro": f"chave {CHAVE_HEX}"},
    )
    bruto = _linhas()[0]["detalhes"]
    for proibido in ("fulano@", TOKEN_ATTA, "conteúdo da ata", CHAVE_HEX):
        assert proibido not in bruto


# ── Falha tolerada ────────────────────────────────────────────────────────


def test_falha_ao_registrar_nao_levanta_erro_e_avisa_no_log(monkeypatch, capsys):
    def falhar(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(auditoria, "inserir", falhar)

    assert auditoria.registrar("ata_gerada", "ata", 1) is False
    assert "ata_gerada" in capsys.readouterr().err
    log = (database.DB_PATH.parent / "auditoria.log").read_text(encoding="utf-8")
    assert "ata_gerada" in log and "OperationalError" in log


def test_falha_na_auditoria_nao_perde_a_ata(monkeypatch):
    monkeypatch.setattr(
        auditoria, "inserir", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("x"))
    )
    ata = Ata(tipo_reuniao="Daily", resumo="Escopo fechado.", tarefas=[Tarefa(tarefa="Revisar")])

    ata_id = database.salvar_ata(
        ata, "reuniao.txt", transcricao="Ana: texto", revisao=True,
        ao_gravar=revisao.auditar_gravacao,
    )

    registro = database.buscar_ata(ata_id)
    assert registro.status_revisao == database.REVISAO_RASCUNHO
    assert registro.total_tarefas == 1


def test_falha_na_auditoria_nao_impede_a_aprovacao(monkeypatch):
    ata_id = database.salvar_ata(Ata(tipo_reuniao="Daily", resumo="R"), "a.txt", revisao=True)
    monkeypatch.setattr(
        auditoria, "inserir", lambda *a, **k: (_ for _ in ()).throw(OSError("disco cheio"))
    )

    assert revisao.aprovar(ata_id, "Revisor").status_revisao == database.REVISAO_APROVADA


def test_falha_ao_escrever_o_aviso_tambem_e_ignorada(monkeypatch):
    monkeypatch.setattr(
        auditoria, "inserir", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("x"))
    )
    monkeypatch.setattr(
        auditoria, "_arquivo_de_log", lambda: (_ for _ in ()).throw(OSError("sem disco"))
    )
    assert auditoria.registrar("qualquer") is False


# ── Migração ──────────────────────────────────────────────────────────────

_ESQUEMA_ETAPA_4 = """
CREATE TABLE reunioes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, arquivo_origem TEXT NOT NULL,
    data_registro TEXT NOT NULL, data_reuniao TEXT, data_reuniao_iso TEXT,
    tipo_reuniao TEXT NOT NULL, resumo TEXT NOT NULL,
    decisoes TEXT NOT NULL DEFAULT '[]', tarefas TEXT NOT NULL DEFAULT '[]',
    riscos TEXT NOT NULL DEFAULT '[]', perguntas_abertas TEXT NOT NULL DEFAULT '[]',
    hash_transcricao TEXT
);
"""


@pytest.fixture
def banco_da_etapa_4(tmp_path, monkeypatch):
    """Banco no formato anterior à revisão: duas atas, sem auditoria."""
    monkeypatch.setattr(
        database, "PASTAS_TRANSCRICOES", (tmp_path / "samples", tmp_path / "transcricoes")
    )
    database.DB_PATH.parent.mkdir(parents=True)
    with sqlite3.connect(database.DB_PATH) as conexao:
        conexao.executescript(_ESQUEMA_ETAPA_4)
        conexao.executescript(database._SQL_CRIAR_TABELA_TAREFAS)
        for arquivo in ("a.txt", "b.txt"):
            conexao.execute(
                "INSERT INTO reunioes (arquivo_origem, data_registro, tipo_reuniao, resumo, tarefas) "
                "VALUES (?, '2026-10-01T10:00:00', 'Daily', 'Resumo', "
                "'[{\"tarefa\": \"Revisar\", \"responsavel\": \"Ana\"}]')",
                (arquivo,),
            )
    return database.DB_PATH


def test_migracao_marca_atas_antigas_como_aprovadas_legado(banco_da_etapa_4):
    database.inicializar_banco()

    atas = database.listar_atas()
    assert [a.status_revisao for a in atas] == ["aprovada", "aprovada"]
    assert {a.revisada_por for a in atas} == {database.REVISOR_LEGADO}
    assert all(a.revisada_em for a in atas)
    assert all(a.motivo_rejeicao is None for a in atas)


def test_migracao_faz_backup_antes(banco_da_etapa_4):
    database.inicializar_banco()

    [backup] = (database.DB_PATH.parent / "backups").glob("*_antes_migracao.db")
    with sqlite3.connect(backup) as conexao:
        colunas = {linha[1] for linha in conexao.execute("PRAGMA table_info(reunioes)")}
        tabelas = {linha[0] for linha in conexao.execute("SELECT name FROM sqlite_master")}
    assert "status_revisao" not in colunas and "auditoria" not in tabelas


def test_migracao_registra_o_legado_na_auditoria(banco_da_etapa_4):
    database.inicializar_banco()

    [registro] = auditoria.listar()
    assert registro.evento == auditoria.MIGRACAO_REVISAO
    assert registro.detalhes["atas_legado"] == 2
    assert registro.detalhes["ids"] == [1, 2]
    assert auditoria.verificar().integra


def test_migracao_roda_uma_vez_so(banco_da_etapa_4):
    database.inicializar_banco()
    database.inicializar_banco()

    assert len(auditoria.listar()) == 1
    assert len(list((database.DB_PATH.parent / "backups").glob("*.db"))) == 1


def test_tarefas_das_atas_legado_continuam_valendo(banco_da_etapa_4):
    database.inicializar_banco()
    assert len(database.tarefas_sem_cartao()) == 2


def test_banco_novo_nao_gera_backup_nem_evento_de_legado():
    database.inicializar_banco()

    assert not (database.DB_PATH.parent / "backups").exists()
    assert auditoria.listar() == []


def test_falha_na_migracao_nao_deixa_nada_pela_metade(banco_da_etapa_4, monkeypatch):
    def falhar(*args, **kwargs):
        raise sqlite3.OperationalError("falha simulada")

    monkeypatch.setattr(auditoria, "inserir", falhar)
    with pytest.raises(sqlite3.OperationalError):
        database.inicializar_banco()

    with sqlite3.connect(database.DB_PATH) as conexao:
        colunas = {linha[1] for linha in conexao.execute("PRAGMA table_info(reunioes)")}
    assert "status_revisao" not in colunas


# ── CLI ───────────────────────────────────────────────────────────────────


def test_cli_auditoria_listar_mais_recentes_primeiro_com_limite(capsys):
    _tres_eventos()

    assert main.comando_auditoria(["listar", "--limite", "2"]) == 0
    saida = capsys.readouterr().out
    assert "evento_c" in saida and "evento_b" in saida and "evento_a" not in saida
    assert saida.index("evento_c") < saida.index("evento_b")


def test_cli_auditoria_listar_filtra_por_evento(capsys):
    _tres_eventos()

    main.comando_auditoria(["listar", "--evento", "evento_b"])
    saida = capsys.readouterr().out
    assert "evento_b" in saida and "evento_a" not in saida and "evento_c" not in saida
    assert "tarefa #2" in saida


def test_cli_auditoria_listar_vazia(capsys):
    assert main.comando_auditoria(["listar"]) == 0
    assert "Nenhum evento registrado." in capsys.readouterr().out


def test_cli_auditoria_limite_invalido(capsys):
    with pytest.raises(SystemExit) as saida:
        main.comando_auditoria(["listar", "--limite", "0"])
    assert saida.value.code == 2


def test_cli_auditoria_verificar_integra(capsys):
    _tres_eventos()

    assert main.comando_auditoria(["verificar"]) == 0
    saida = capsys.readouterr().out
    assert "Cadeia íntegra: 3 registro(s)" in saida
    assert _linhas()[-1]["hash"] in saida


def test_cli_auditoria_verificar_adulterada(capsys):
    _tres_eventos()
    with sqlite3.connect(database.DB_PATH) as conexao:
        _sem_triggers(conexao)
        conexao.execute("UPDATE auditoria SET entidade_id = 7 WHERE id = 2")

    assert main.comando_auditoria(["verificar"]) == 1
    assert "a partir do registro #2" in capsys.readouterr().err


def test_main_despacha_o_comando_auditoria(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["main.py", "auditoria", "verificar"])
    assert main.main() == 0
    assert "Nenhum registro ainda" in capsys.readouterr().out
