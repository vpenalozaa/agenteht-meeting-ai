"""Testes da deduplicação: reanálise sem duplicar e limpeza das repetições."""

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import database  # noqa: E402
import deduplicacao  # noqa: E402
import main  # noqa: E402
from database import (  # noqa: E402
    atualizar_status,
    buscar_atas_por_palavra_chave,
    hash_transcricao,
    listar_tarefas,
    salvar_ata,
)
from deduplicacao import deduplicar, status_mais_avancado  # noqa: E402
from models import Ata, StatusTarefa, Tarefa  # noqa: E402
from tools import _buscar_reuniao_anterior  # noqa: E402

TRANSCRICAO = "Camila: Júlia, o script subiu?\nJúlia: Subiu ontem.\nCamila: Revise o rollback.\n"
OUTRA = "Bruno: O gateway caiu.\nAna: Vou olhar.\nBruno: Obrigado.\n"


@pytest.fixture(autouse=True)
def banco(tmp_path, monkeypatch):
    """Banco e pastas de transcrição temporários, fora de data/ e samples/."""
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "data" / "agenteht.db")
    pastas = (tmp_path / "samples", tmp_path / "transcricoes")
    for pasta in pastas:
        pasta.mkdir()
    monkeypatch.setattr(database, "PASTAS_TRANSCRICOES", pastas)
    return database.DB_PATH


def _ata(*tarefas: Tarefa, resumo: str = "Status da migração.") -> Ata:
    return Ata(tipo_reuniao="Alinhamento", resumo=resumo, tarefas=list(tarefas))


def _rollback(**extras) -> Tarefa:
    return Tarefa(tarefa="Revisar o rollback", responsavel="Júlia", **extras)


def _contar(banco, tabela: str) -> int:
    with sqlite3.connect(banco) as conexao:
        return conexao.execute(f"SELECT COUNT(*) FROM {tabela}").fetchone()[0]


def _md5(caminho: Path) -> str:
    return hashlib.md5(caminho.read_bytes()).hexdigest()


def _conteudo(caminho: Path) -> list[str]:
    """Todo o conteúdo do banco em SQL (a cópia do backup não é igual byte a byte)."""
    with sqlite3.connect(caminho) as conexao:
        return list(conexao.iterdump())


def _id_da_tarefa(descricao: str) -> int:
    return next(t.id for t in listar_tarefas() if t.descricao == descricao)


def _adicionar_coluna_externa(banco) -> None:
    """Garante a coluna de vínculo externo em `tarefas`.

    Antes da etapa 3 a coluna era criada aqui para simular a integração;
    agora ela já vem da migração do Trello, e só é criada se faltar.
    """
    database.inicializar_banco()
    with sqlite3.connect(banco) as conexao:
        colunas = {linha[1] for linha in conexao.execute("PRAGMA table_info(tarefas)")}
        if "trello_card_id" not in colunas:
            conexao.execute("ALTER TABLE tarefas ADD COLUMN trello_card_id TEXT")


def _vincular(banco, tarefa_id: int, card: str) -> None:
    with sqlite3.connect(banco) as conexao:
        conexao.execute("UPDATE tarefas SET trello_card_id = ? WHERE id = ?", (card, tarefa_id))


# ── Hash da transcrição ───────────────────────────────────────────────────


def test_hash_ignora_espacos_caixa_e_quebra_final():
    base = hash_transcricao(TRANSCRICAO)
    assert hash_transcricao(TRANSCRICAO.strip()) == base
    assert hash_transcricao(TRANSCRICAO + "\n\n") == base
    assert hash_transcricao(TRANSCRICAO.replace(" ", "   ")) == base
    assert hash_transcricao(TRANSCRICAO.upper()) == base
    assert hash_transcricao(TRANSCRICAO.replace("\n", "\r\n")) == base
    assert hash_transcricao(OUTRA) != base
    assert hash_transcricao(TRANSCRICAO.replace("ontem", "hoje")) != base


# ── Reanálise da mesma transcrição ────────────────────────────────────────


def test_reanalise_nao_duplica_ata_nem_tarefas(banco):
    primeiro = salvar_ata(_ata(_rollback()), "reuniao.txt", transcricao=TRANSCRICAO)
    segundo = salvar_ata(
        _ata(_rollback(), resumo="Resumo novo."), "reuniao.txt", transcricao=TRANSCRICAO + "\n"
    )

    assert segundo == primeiro
    assert _contar(banco, "reunioes") == 1
    assert _contar(banco, "tarefas") == 1
    [registro] = buscar_atas_por_palavra_chave("resumo novo")
    assert registro["ata"]["resumo"] == "Resumo novo."  # a ata foi atualizada
    assert registro["id"] == primeiro


def test_transcricoes_diferentes_geram_atas_diferentes(banco):
    salvar_ata(_ata(_rollback()), "a.txt", transcricao=TRANSCRICAO)
    salvar_ata(_ata(_rollback()), "b.txt", transcricao=OUTRA)
    assert _contar(banco, "reunioes") == 2


def test_sem_transcricao_toda_ata_e_nova(banco):
    salvar_ata(_ata(_rollback()), "a.txt")
    salvar_ata(_ata(_rollback()), "a.txt")
    assert _contar(banco, "reunioes") == 2


def test_status_preservado_apos_reanalise(banco, monkeypatch):
    salvar_ata(_ata(_rollback(), Tarefa(tarefa="Testar carga")), "r.txt", transcricao=TRANSCRICAO)
    monkeypatch.setattr(database, "_agora", lambda: "2026-09-20T10:00:00")
    rollback = _id_da_tarefa("Revisar o rollback")
    carga = _id_da_tarefa("Testar carga")
    atualizar_status(rollback, "concluida")
    atualizar_status(carga, "em_andamento")

    monkeypatch.setattr(database, "_agora", lambda: "2026-09-25T10:00:00")
    salvar_ata(
        _ata(_rollback(prazo="sexta"), Tarefa(tarefa="Testar carga")),
        "r.txt",
        transcricao=TRANSCRICAO,
    )

    tarefas = {t.id: t for t in listar_tarefas()}
    assert set(tarefas) == {rollback, carga}  # mesmos ids
    assert tarefas[rollback].status is StatusTarefa.CONCLUIDA
    assert tarefas[rollback].concluida_em == "2026-09-20T10:00:00"
    assert tarefas[rollback].prazo == "sexta"  # o texto novo da análise entra
    assert tarefas[rollback].atualizada_em == "2026-09-25T10:00:00"
    assert tarefas[carga].status is StatusTarefa.EM_ANDAMENTO
    assert tarefas[carga].atualizada_em == "2026-09-20T10:00:00"  # nada mudou nela


def test_chave_ignora_acentos_caixa_e_espacos(banco):
    salvar_ata(_ata(_rollback()), "r.txt", transcricao=TRANSCRICAO)
    original = _id_da_tarefa("Revisar o rollback")
    atualizar_status(original, "em_andamento")

    salvar_ata(
        _ata(Tarefa(tarefa="  REVISAR   o Rollback ", responsavel="julia")),
        "r.txt",
        transcricao=TRANSCRICAO,
    )

    [tarefa] = listar_tarefas()
    assert tarefa.id == original
    assert tarefa.status is StatusTarefa.EM_ANDAMENTO
    # Desde a etapa 2.6 a descrição original fica (o cartão do Trello não
    # muda de texto sozinho); antes, o texto da reanálise a substituía.
    assert tarefa.descricao == "Revisar o rollback"


def test_mesmo_texto_com_outro_responsavel_e_outra_tarefa(banco):
    salvar_ata(_ata(_rollback()), "r.txt", transcricao=TRANSCRICAO)
    salvar_ata(
        _ata(Tarefa(tarefa="Revisar o rollback", responsavel="Bruno")),
        "r.txt",
        transcricao=TRANSCRICAO,
    )
    [tarefa] = listar_tarefas()  # a da Júlia, pendente, sumiu; a do Bruno é nova
    assert tarefa.responsavel == "Bruno"


def test_tarefa_nova_entra_como_pendente(banco):
    salvar_ata(_ata(_rollback()), "r.txt", transcricao=TRANSCRICAO)
    atualizar_status(_id_da_tarefa("Revisar o rollback"), "concluida")

    salvar_ata(_ata(_rollback(), Tarefa(tarefa="Avisar o comercial")), "r.txt", transcricao=TRANSCRICAO)

    nova = next(t for t in listar_tarefas() if t.descricao == "Avisar o comercial")
    assert nova.status is StatusTarefa.PENDENTE
    assert nova.concluida_em is None


def test_tarefa_sumida_so_sai_se_pendente_e_sem_vinculo(banco):
    _adicionar_coluna_externa(banco)
    salvar_ata(
        _ata(
            Tarefa(tarefa="Pendente sem vínculo"),
            Tarefa(tarefa="Em andamento"),
            Tarefa(tarefa="Concluída"),
            Tarefa(tarefa="Pendente com card"),
        ),
        "r.txt",
        transcricao=TRANSCRICAO,
    )
    atualizar_status(_id_da_tarefa("Em andamento"), "em_andamento")
    atualizar_status(_id_da_tarefa("Concluída"), "concluida")
    _vincular(banco, _id_da_tarefa("Pendente com card"), "card-42")

    # A reanálise não traz nenhuma delas.
    salvar_ata(_ata(Tarefa(tarefa="Outra coisa")), "r.txt", transcricao=TRANSCRICAO)

    assert sorted(t.descricao for t in listar_tarefas()) == [
        "Concluída", "Em andamento", "Outra coisa", "Pendente com card",
    ]


def test_vinculo_externo_preservado_na_reanalise(banco):
    _adicionar_coluna_externa(banco)
    salvar_ata(_ata(_rollback()), "r.txt", transcricao=TRANSCRICAO)
    _vincular(banco, _id_da_tarefa("Revisar o rollback"), "card-7")

    salvar_ata(_ata(_rollback(prazo="amanhã")), "r.txt", transcricao=TRANSCRICAO)

    with sqlite3.connect(banco) as conexao:
        assert conexao.execute("SELECT trello_card_id, prazo FROM tarefas").fetchall() == [
            ("card-7", "amanhã"),
        ]


def test_ordem_segue_a_reanalise_e_preservadas_vao_para_o_fim(banco):
    salvar_ata(
        _ata(Tarefa(tarefa="A"), Tarefa(tarefa="B"), Tarefa(tarefa="C")),
        "r.txt",
        transcricao=TRANSCRICAO,
    )
    atualizar_status(_id_da_tarefa("A"), "em_andamento")
    salvar_ata(_ata(Tarefa(tarefa="C"), Tarefa(tarefa="D"), Tarefa(tarefa="B")), "r.txt",
               transcricao=TRANSCRICAO)
    with sqlite3.connect(banco) as conexao:
        ordem = [d for (d,) in conexao.execute("SELECT descricao FROM tarefas ORDER BY posicao")]
    assert ordem == ["C", "D", "B", "A"]


def test_reanalise_em_uma_transacao(banco, monkeypatch):
    salvar_ata(_ata(_rollback()), "r.txt", transcricao=TRANSCRICAO)

    def falha(*args, **kwargs):
        raise sqlite3.OperationalError("disco cheio")

    monkeypatch.setattr(database, "_sincronizar_tarefas", falha)
    with pytest.raises(sqlite3.OperationalError):
        salvar_ata(_ata(Tarefa(tarefa="Nova")), "r.txt", transcricao=TRANSCRICAO)

    [registro] = buscar_atas_por_palavra_chave("migração")
    assert registro["arquivo_origem"] == "r.txt"
    assert [t.descricao for t in listar_tarefas()] == ["Revisar o rollback"]


# ── Busca no histórico ────────────────────────────────────────────────────


def _repetir_ata(banco, ata: Ata, transcricao: str, registrada_em: str, origem="r.txt") -> int:
    """Cria uma ata repetida como as antigas: nova linha com o mesmo hash."""
    ata_id = salvar_ata(ata, origem)
    with sqlite3.connect(banco) as conexao:
        conexao.execute(
            "UPDATE reunioes SET hash_transcricao = ?, data_registro = ? WHERE id = ?",
            (hash_transcricao(transcricao), registrada_em, ata_id),
        )
        conexao.execute("UPDATE tarefas SET criada_em = ? WHERE ata_id = ?", (registrada_em, ata_id))
    return ata_id


def test_busca_devolve_cada_reuniao_uma_vez(banco):
    _repetir_ata(banco, _ata(resumo="Migração v1."), TRANSCRICAO, "2026-09-16T10:00:00")
    _repetir_ata(banco, _ata(resumo="Migração v2."), TRANSCRICAO, "2026-09-17T10:00:00")
    salvar_ata(_ata(resumo="Migração em outra reunião."), "b.txt", transcricao=OUTRA)
    salvar_ata(_ata(resumo="Migração sem hash."), "c.txt")

    resumos = [r["ata"]["resumo"] for r in buscar_atas_por_palavra_chave("migração")]
    assert resumos == ["Migração sem hash.", "Migração em outra reunião.", "Migração v2."]


def test_tool_nao_traz_a_propria_reuniao_em_reanalise(banco):
    salvar_ata(_ata(resumo="Migração da própria reunião."), "a.txt", transcricao=TRANSCRICAO)
    salvar_ata(_ata(resumo="Migração anterior."), "b.txt", transcricao=OUTRA)

    texto = _buscar_reuniao_anterior("migração", TRANSCRICAO)
    assert "Migração anterior." in texto
    assert "própria reunião" not in texto
    # Sem a transcrição atual, continua trazendo tudo, uma vez cada.
    assert "própria reunião" in _buscar_reuniao_anterior("migração")


# ── Migração a partir do banco atual ──────────────────────────────────────


def _criar_banco_atual(banco) -> None:
    """Banco no formato em que o real está hoje: só `reunioes`, sem
    data_reuniao_iso, hash_transcricao nem a tabela `tarefas`."""
    banco.parent.mkdir(parents=True, exist_ok=True)
    tarefas = json.dumps([{"tarefa": "Revisar o rollback", "responsavel": "Júlia", "prazo": None}])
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
                ("reuniao.txt", "2026-10-01T10:00:00", "16/09/2026", "Daily", "Migração 1.", tarefas),
                ("reuniao.txt", "2026-10-02T10:00:00", "16/09/2026", "Daily", "Migração 2.", tarefas),
                ("gravacao.mp4", "2026-10-03T10:00:00", None, "Live", "Live 1.", "[]"),
                ("teams.vtt", "2026-10-04T10:00:00", None, "Decisão", "Teams.", "[]"),
                ("sumiu.txt", "2026-10-05T10:00:00", None, "Daily", "Sem fonte.", "[]"),
            ],
        )


def _criar_fontes() -> None:
    samples, transcricoes = database.PASTAS_TRANSCRICOES
    (samples / "reuniao.txt").write_text(TRANSCRICAO, encoding="utf-8")
    (transcricoes / "gravacao.txt").write_text(OUTRA + "\n", encoding="utf-8")
    (transcricoes / "teams.txt").write_text("Ana: Teams.\nBia: Ok.\n", encoding="utf-8")


def test_migracao_do_banco_atual_preenche_hash_pelos_arquivos(banco):
    _criar_banco_atual(banco)
    _criar_fontes()

    assert database.inicializar_banco() == 2  # tarefas do JSON
    assert database.inicializar_banco() == 0

    with sqlite3.connect(banco) as conexao:
        hashes = dict(conexao.execute("SELECT id, hash_transcricao FROM reunioes"))
        indices = [i[1] for i in conexao.execute("PRAGMA index_list(reunioes)")]
    assert hashes[1] == hashes[2] == hash_transcricao(TRANSCRICAO)  # samples/reuniao.txt
    assert hashes[3] == hash_transcricao(OUTRA)                    # transcricoes/gravacao.txt
    assert hashes[4] is not None and hashes[4] not in (hashes[1], hashes[3])
    assert hashes[5] is None                                       # arquivo não existe mais
    assert "idx_reunioes_hash" in indices
    assert _contar(banco, "reunioes") == 5  # nada se perdeu


def test_hash_preenchido_uma_vez_so(banco):
    _criar_banco_atual(banco)
    database.inicializar_banco()  # sem arquivos ainda: tudo null
    _criar_fontes()
    database.inicializar_banco()  # o arquivo aparecer depois não muda o passado
    with sqlite3.connect(banco) as conexao:
        assert conexao.execute(
            "SELECT COUNT(*) FROM reunioes WHERE hash_transcricao IS NOT NULL"
        ).fetchone() == (0,)


def test_reanalise_depois_da_migracao_atualiza_a_ata_antiga(banco):
    _criar_banco_atual(banco)
    _criar_fontes()
    database.inicializar_banco()

    ata_id = salvar_ata(_ata(_rollback()), "reuniao.txt", transcricao=TRANSCRICAO)

    assert ata_id == 2  # a mais recente das duas atas antigas dessa transcrição
    assert _contar(banco, "reunioes") == 5


# ── Limpeza ───────────────────────────────────────────────────────────────


def test_ordem_do_status_mais_avancado():
    assert status_mais_avancado("pendente", "em_andamento") is StatusTarefa.EM_ANDAMENTO
    assert status_mais_avancado("cancelada", "em_andamento") is StatusTarefa.CANCELADA
    assert status_mais_avancado("cancelada", "concluida") is StatusTarefa.CONCLUIDA
    assert status_mais_avancado("pendente", "pendente") is StatusTarefa.PENDENTE


@pytest.fixture
def repetidas(banco, monkeypatch):
    """Três análises da mesma reunião, uma de outra, e uma ata sem hash.

    v1 (antiga): rollback concluído em 18/09, "Avisar comercial" em andamento,
                 "Frase antiga" pendente.
    v2:          rollback pendente com card, "Testar carga" pendente.
    v3 (a mais recente, fica): rollback pendente, "Testar carga" pendente.
    """
    _adicionar_coluna_externa(banco)
    v1 = _repetir_ata(
        banco,
        _ata(_rollback(), Tarefa(tarefa="Avisar comercial"), Tarefa(tarefa="Frase antiga")),
        TRANSCRICAO, "2026-09-16T10:00:00",
    )
    v2 = _repetir_ata(banco, _ata(_rollback(), Tarefa(tarefa="Testar carga")), TRANSCRICAO,
                      "2026-09-17T10:00:00")
    v3 = _repetir_ata(banco, _ata(_rollback(), Tarefa(tarefa="Testar   CARGA")), TRANSCRICAO,
                      "2026-09-18T10:00:00")
    salvar_ata(_ata(Tarefa(tarefa="Olhar o gateway")), "outra.txt", transcricao=OUTRA)
    salvar_ata(_ata(Tarefa(tarefa="Sem hash")), "sem_hash.txt")

    with sqlite3.connect(banco) as conexao:
        def id_de(ata_id, descricao):
            return conexao.execute(
                "SELECT id FROM tarefas WHERE ata_id = ? AND descricao = ?", (ata_id, descricao)
            ).fetchone()[0]

        ids = {
            "rollback_v1": id_de(v1, "Revisar o rollback"),
            "rollback_v2": id_de(v2, "Revisar o rollback"),
            "rollback_v3": id_de(v3, "Revisar o rollback"),
            "comercial_v1": id_de(v1, "Avisar comercial"),
        }
    monkeypatch.setattr(database, "_agora", lambda: "2026-09-18T15:00:00")
    atualizar_status(ids["rollback_v1"], "concluida")
    atualizar_status(ids["comercial_v1"], "em_andamento")
    _vincular(banco, ids["rollback_v2"], "card-99")
    monkeypatch.setattr(database, "_agora", lambda: "2026-09-30T09:00:00")
    return {"v1": v1, "v2": v2, "v3": v3, **ids}


def test_simulacao_nao_altera_nada(banco, repetidas):
    antes = _md5(banco)

    relatorio = deduplicar()

    assert _md5(banco) == antes
    assert not (banco.parent / "backups").exists()
    assert not relatorio.aplicado and relatorio.backup is None
    assert (relatorio.atas_antes, relatorio.atas_depois) == (5, 3)
    assert (relatorio.tarefas_antes, relatorio.tarefas_depois) == (9, 5)
    assert [(g.mantida, g.descartadas) for g in relatorio.grupos] == [
        (repetidas["v3"], (repetidas["v1"], repetidas["v2"])),
    ]
    assert relatorio.atas_sem_hash == 1


def test_simulacao_de_banco_antigo_nao_migra_o_arquivo(banco):
    _criar_banco_atual(banco)
    _criar_fontes()
    antes = _md5(banco)

    relatorio = deduplicar()

    assert _md5(banco) == antes
    assert (relatorio.atas_antes, relatorio.atas_depois) == (5, 4)
    assert (relatorio.tarefas_antes, relatorio.tarefas_depois) == (2, 1)


def test_aplicar_unifica_e_preserva_o_status_mais_avancado(banco, repetidas):
    relatorio = deduplicar(aplicar=True)

    assert relatorio.aplicado
    assert (relatorio.atas_depois, relatorio.tarefas_depois) == (3, 5)
    with sqlite3.connect(banco) as conexao:
        atas = [i for (i,) in conexao.execute("SELECT id FROM reunioes ORDER BY id")]
    assert repetidas["v3"] in atas
    assert repetidas["v1"] not in atas and repetidas["v2"] not in atas

    da_reuniao = {t.descricao: t for t in listar_tarefas() if t.ata_id == repetidas["v3"]}
    assert set(da_reuniao) == {"Revisar o rollback", "Testar   CARGA", "Avisar comercial"}

    rollback = da_reuniao["Revisar o rollback"]
    assert rollback.id == repetidas["rollback_v3"]  # fica o registro da ata mantida
    assert rollback.status is StatusTarefa.CONCLUIDA  # o mais avançado das três cópias
    assert rollback.concluida_em == "2026-09-18T15:00:00"
    with sqlite3.connect(banco) as conexao:
        card = conexao.execute(
            "SELECT trello_card_id FROM tarefas WHERE id = ?", (rollback.id,)
        ).fetchone()[0]
    assert card == "card-99"  # o vínculo da v2 veio junto

    # Sem equivalente na v3, mas em andamento: foi movida, não perdida.
    comercial = da_reuniao["Avisar comercial"]
    assert comercial.id == repetidas["comercial_v1"]
    assert comercial.status is StatusTarefa.EM_ANDAMENTO
    # "Frase antiga" estava pendente e sem vínculo: descartada.
    assert relatorio.tarefas_descartadas == 1
    assert relatorio.tarefas_movidas == 1
    assert relatorio.tarefas_unificadas == 3  # 2 rollbacks + 1 "Testar carga"


def test_aplicar_cria_backup_com_data_no_nome(banco, repetidas):
    antes = _conteudo(banco)

    relatorio = deduplicar(aplicar=True)

    assert relatorio.backup.parent == banco.parent / "backups"
    assert relatorio.backup.name.startswith("agenteht_")
    assert len(relatorio.backup.stem.removeprefix("agenteht_")) == len("20260930_090000")
    assert _contar(relatorio.backup, "reunioes") == 5  # o backup é o banco de antes
    assert _conteudo(relatorio.backup) == antes
    assert _conteudo(banco) != antes


def test_dois_backups_no_mesmo_segundo_nao_colidem(banco, repetidas, monkeypatch):
    fixo = deduplicacao.datetime(2026, 9, 30, 9, 0, 0)
    monkeypatch.setattr(deduplicacao, "caminho_do_backup",
                        lambda momento=None, _f=deduplicacao.caminho_do_backup: _f(fixo))
    primeiro = deduplicacao.criar_backup()
    segundo = deduplicacao.criar_backup()
    assert primeiro.name == "agenteht_20260930_090000.db"
    assert segundo.name == "agenteht_20260930_090000_2.db"


def test_aplicar_duas_vezes_nao_muda_mais_nada(banco, repetidas):
    deduplicar(aplicar=True)
    segundo = deduplicar(aplicar=True)
    assert segundo.grupos == []
    assert (segundo.atas_antes, segundo.tarefas_antes) == (segundo.atas_depois, segundo.tarefas_depois)


def test_ata_sem_hash_nunca_e_unificada(banco):
    salvar_ata(_ata(_rollback()), "a.txt")
    salvar_ata(_ata(_rollback()), "a.txt")
    relatorio = deduplicar(aplicar=True)
    assert relatorio.grupos == []
    assert _contar(banco, "reunioes") == 2


def test_sem_banco_nao_cria_nada(banco):
    relatorio = deduplicar(aplicar=True)
    assert relatorio.grupos == [] and relatorio.backup is None
    assert not banco.exists()


def test_apos_a_limpeza_a_reanalise_atualiza_a_ata_mantida(banco, repetidas):
    deduplicar(aplicar=True)
    assert salvar_ata(_ata(_rollback()), "r.txt", transcricao=TRANSCRICAO) == repetidas["v3"]
    rollback = next(t for t in listar_tarefas() if t.descricao == "Revisar o rollback")
    assert rollback.status is StatusTarefa.CONCLUIDA


# ── CLI ───────────────────────────────────────────────────────────────────


def _rodar(monkeypatch, *args: str) -> int:
    monkeypatch.setattr(sys, "argv", ["main.py", *args])
    return main.main()


def test_cli_simula_por_padrao(banco, repetidas, monkeypatch, capsys):
    antes = _md5(banco)
    assert _rodar(monkeypatch, "deduplicar") == 0
    saida = capsys.readouterr().out
    assert "DEDUPLICAÇÃO — simulação (nada foi alterado)" in saida
    assert f"r.txt: 3 atas (#{repetidas['v1']}, #{repetidas['v2']}, #{repetidas['v3']})" in saida
    assert f"→ fica a #{repetidas['v3']} (registrada em 18/09/2026 10:00)" in saida
    assert "Atas:    5 → 3" in saida
    assert "Tarefas: 9 → 5  (3 unificadas, 1 movidas para a ata mantida, 1 descartadas)" in saida
    assert "1 ata(s) sem a transcrição de origem" in saida
    assert "Para aplicar: python src/main.py deduplicar --aplicar" in saida
    assert _md5(banco) == antes


def test_cli_aplica_com_a_flag(banco, repetidas, monkeypatch, capsys):
    assert _rodar(monkeypatch, "deduplicar", "--aplicar") == 0
    saida = capsys.readouterr().out
    assert "DEDUPLICAÇÃO — aplicada" in saida
    assert "💾  Backup salvo em" in saida
    assert "Para aplicar" not in saida
    assert _contar(banco, "reunioes") == 3


def test_cli_sem_repeticoes(banco, monkeypatch, capsys):
    salvar_ata(_ata(), "a.txt", transcricao=TRANSCRICAO)
    assert _rodar(monkeypatch, "deduplicar") == 0
    saida = capsys.readouterr().out
    assert "Nenhuma reunião repetida encontrada." in saida
    assert "Para aplicar" not in saida


def test_cli_ajuda_e_flag_desconhecida(monkeypatch, capsys):
    with pytest.raises(SystemExit) as saida:
        _rodar(monkeypatch, "deduplicar", "--help")
    assert saida.value.code == 0
    assert capsys.readouterr().out.startswith("Uso: python src/main.py deduplicar")
    with pytest.raises(SystemExit) as saida:
        _rodar(monkeypatch, "deduplicar", "--forcar")
    assert saida.value.code == 2
    assert "argumentos não reconhecidos: --forcar" in capsys.readouterr().err


def test_backup_falho_nao_aplica_nada(banco, repetidas, monkeypatch, capsys):
    def sem_espaco():
        raise OSError("sem espaço em disco")

    monkeypatch.setattr(deduplicacao, "criar_backup", sem_espaco)
    antes = _md5(banco)
    assert _rodar(monkeypatch, "deduplicar", "--aplicar") == 1
    assert "sem espaço em disco" in capsys.readouterr().err
    assert _md5(banco) == antes
