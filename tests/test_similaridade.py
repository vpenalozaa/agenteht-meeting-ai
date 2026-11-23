"""Testes da correspondência de tarefas por similaridade (etapa 2.6).

Os textos são os do caso real: o modelo reescreveu as tarefas da mesma
reunião ao reanalisar, e as paráfrases viraram tarefas duplicadas.
"""

import sqlite3
import sys
from pathlib import Path

import pytest
import requests

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import database  # noqa: E402
import deduplicacao  # noqa: E402
import integracao_trello  # noqa: E402
import main  # noqa: E402
import trello  # noqa: E402
from database import (  # noqa: E402
    atualizar_status,
    buscar_tarefa,
    listar_tarefas,
    registrar_cartao,
    salvar_ata,
)
from deduplicacao import deduplicar  # noqa: E402
from models import Ata, StatusTarefa, Tarefa  # noqa: E402
from similaridade import (  # noqa: E402
    LIMIAR_PADRAO,
    LIMIAR_SEM_RESPONSAVEL,
    limiar_configurado,
    parear,
    similaridade,
)

TRANSCRICAO = "Camila: Júlia, o script subiu?\nJúlia: Subiu ontem.\nCamila: Revise o rollback.\n"

# Primeira análise (as tarefas que ganharam status e cartão).
SCRIPT_V1 = "Finalizar o script de migração dos usuários antigos e subir para homologação"
CARGA_V1 = "Montar um teste de carga com massa sintética para simular o volume da migração"
TIMEOUT_V1 = "Verificar o timeout do gateway em produção antes de fechar o desenho da exportação"
COMERCIAL = (
    "Falar com o comercial para avaliar a criticidade do suporte a exportação em XLSX "
    "para o cliente Vega"
)
# Reanálise (as paráfrases que duplicaram, com prazo_data).
SCRIPT_V2 = "Finalizar e subir o script de migração dos usuários antigos para homologação"
CARGA_V2 = "Montar teste de carga com massa sintética para simular a migração de usuários"
TIMEOUT_V2 = "Verificar o timeout do gateway em produção"

PARAFRASES = [(SCRIPT_V1, SCRIPT_V2), (CARGA_V1, CARGA_V2), (TIMEOUT_V1, TIMEOUT_V2)]


# ── Ambiente ──────────────────────────────────────────────────────────────


class _Resposta:
    def __init__(self, status_code=200, dados=None):
        self.status_code = status_code
        self._dados = dados or {}

    def json(self):
        return self._dados


class _TrelloFalso:
    def __init__(self):
        self.chamadas = []
        self.falha = None

    def __call__(self, metodo, url, headers=None, params=None, timeout=None, **extras):
        self.chamadas.append((metodo, url, params))
        if isinstance(self.falha, Exception):
            raise self.falha
        if isinstance(self.falha, int):
            return _Resposta(self.falha)
        return _Resposta(200, {"id": url.rsplit("/", 1)[-1]})


@pytest.fixture(autouse=True)
def ambiente(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "data" / "agenteht.db")
    pastas = (tmp_path / "samples", tmp_path / "transcricoes")
    for pasta in pastas:
        pasta.mkdir()
    monkeypatch.setattr(database, "PASTAS_TRANSCRICOES", pastas)
    monkeypatch.delenv("AGENTEHT_LIMIAR_SIMILARIDADE", raising=False)
    # Trello falso; o .env real nunca é lido e nenhuma chamada sai da máquina.
    monkeypatch.setattr(trello, "_carregar_env", lambda: None)
    monkeypatch.setenv("TRELLO_API_KEY", "chave-de-teste-123456")
    monkeypatch.setenv("TRELLO_TOKEN", "token-de-teste-654321")
    monkeypatch.setattr(
        requests.Session, "request", lambda *a, **k: pytest.fail("chamada de rede real")
    )
    return database.DB_PATH


@pytest.fixture
def api(monkeypatch):
    falso = _TrelloFalso()
    monkeypatch.setattr(trello.requests, "request", falso)
    return falso


def _ata(*tarefas: Tarefa) -> Ata:
    return Ata(tipo_reuniao="Alinhamento", resumo="Status da migração.", tarefas=list(tarefas))


def _primeira_analise() -> dict[str, int]:
    """Ata #11 como estava: status e cartões nas tarefas da primeira análise."""
    salvar_ata(
        _ata(
            Tarefa(tarefa=SCRIPT_V1, responsavel="Júlia", prazo="25/09"),
            Tarefa(tarefa=CARGA_V1, responsavel="Marcos", prazo="semana que vem"),
            Tarefa(tarefa=TIMEOUT_V1),
            Tarefa(tarefa=COMERCIAL, responsavel="Camila"),
        ),
        "reuniao_exemplo.txt",
        transcricao=TRANSCRICAO,
    )
    ids = {t.descricao: t.id for t in listar_tarefas()}
    atualizar_status(ids[SCRIPT_V1], "em_andamento")
    for numero, descricao in enumerate((SCRIPT_V1, CARGA_V1, TIMEOUT_V1, COMERCIAL), 1):
        registrar_cartao(ids[descricao], f"card{numero}", f"https://trello.com/c/{numero}")
    return ids


def _reanalise() -> list[Tarefa]:
    return [
        Tarefa(tarefa=SCRIPT_V2, responsavel="Júlia", prazo="25/09", prazo_data="2026-09-25"),
        Tarefa(
            tarefa=CARGA_V2, responsavel="Marcos", prazo="semana que vem",
            prazo_data="2026-09-21",
        ),
        Tarefa(tarefa=TIMEOUT_V2),
    ]


def _por_id() -> dict[int, object]:
    return {t.id: t for t in listar_tarefas()}


# ── Medida de similaridade ────────────────────────────────────────────────


@pytest.mark.parametrize(("antiga", "nova"), PARAFRASES)
def test_parafrases_reais_passam_do_limiar(antiga, nova):
    assert similaridade(antiga, nova) >= LIMIAR_PADRAO


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Verificar o timeout do gateway", COMERCIAL),
        (TIMEOUT_V1, COMERCIAL),
        (SCRIPT_V1, CARGA_V1),
        ("Revisar o plano de rollback da migração", "Revisar o script de migração"),
    ],
)
def test_tarefas_diferentes_ficam_abaixo_do_limiar(a, b):
    assert similaridade(a, b) < LIMIAR_PADRAO


def test_medida_e_simetrica_e_deterministica():
    for a, b in PARAFRASES:
        assert similaridade(a, b) == similaridade(b, a) == similaridade(a, b)


def test_mesmo_texto_normalizado_vale_um():
    assert similaridade("  REVISAR o   Rollback!", "revisar o rollback") == 1.0
    assert similaridade("A", "a") == 1.0  # só stopwords, mas iguais
    assert similaridade("A", "B") == 0.0


def test_limiar_configuravel_pelo_ambiente(monkeypatch):
    assert limiar_configurado() == LIMIAR_PADRAO
    monkeypatch.setenv("AGENTEHT_LIMIAR_SIMILARIDADE", "0,95")
    assert limiar_configurado() == 0.95
    monkeypatch.setenv("AGENTEHT_LIMIAR_SIMILARIDADE", "abc")
    assert limiar_configurado() == LIMIAR_PADRAO


def test_pareamento_e_um_para_um_pelo_melhor_par():
    existentes = [(SCRIPT_V1, "Júlia")]
    novas = [(SCRIPT_V2, "Júlia"), (SCRIPT_V1, "Júlia")]  # duas candidatas à mesma
    (par,) = parear(novas, existentes)
    assert (par.nova, par.existente) == (1, 0)  # a idêntica (1.0) ganha


def test_pareamento_respeita_o_responsavel():
    assert parear([(SCRIPT_V2, "Bruno")], [(SCRIPT_V1, "Júlia")]) == []
    assert parear([(SCRIPT_V2, "julia")], [(SCRIPT_V1, "Júlia")])  # acento e caixa


# ── Reanálise ─────────────────────────────────────────────────────────────


def test_reanalise_reconhece_as_parafrases_reais():
    ids = _primeira_analise()

    salvar_ata(_ata(*_reanalise()), "reuniao_exemplo.txt", transcricao=TRANSCRICAO)

    tarefas = _por_id()
    assert set(tarefas) == set(ids.values())  # nenhuma tarefa nova, nenhuma sumiu
    assert len(tarefas) == 4


def test_reanalise_preserva_status_vinculo_e_descricao_original():
    ids = _primeira_analise()

    salvar_ata(_ata(*_reanalise()), "reuniao_exemplo.txt", transcricao=TRANSCRICAO)

    script = buscar_tarefa(ids[SCRIPT_V1])
    assert script.status is StatusTarefa.EM_ANDAMENTO
    assert script.trello_card_id == "card1"
    assert script.descricao == SCRIPT_V1  # o texto do cartão não muda sozinho
    assert buscar_tarefa(ids[TIMEOUT_V1]).descricao == TIMEOUT_V1


def test_reanalise_preenche_prazo_data_que_faltava():
    ids = _primeira_analise()

    salvar_ata(_ata(*_reanalise()), "reuniao_exemplo.txt", transcricao=TRANSCRICAO)

    assert buscar_tarefa(ids[SCRIPT_V1]).prazo_data == "2026-09-25"
    assert buscar_tarefa(ids[CARGA_V1]).prazo_data == "2026-09-21"
    assert buscar_tarefa(ids[TIMEOUT_V1]).prazo_data is None


def test_prazo_data_existente_nunca_e_sobrescrito():
    salvar_ata(
        _ata(Tarefa(tarefa=SCRIPT_V1, responsavel="Júlia", prazo="25/09", prazo_data="2026-09-25")),
        "r.txt",
        transcricao=TRANSCRICAO,
    )
    salvar_ata(
        _ata(Tarefa(tarefa=SCRIPT_V2, responsavel="Júlia", prazo="30/09", prazo_data="2026-09-30")),
        "r.txt",
        transcricao=TRANSCRICAO,
    )

    (tarefa,) = listar_tarefas()
    assert (tarefa.prazo, tarefa.prazo_data) == ("25/09", "2026-09-25")


def test_texto_de_prazo_e_responsavel_vazios_sao_completados():
    salvar_ata(_ata(Tarefa(tarefa=SCRIPT_V1)), "r.txt", transcricao=TRANSCRICAO)
    original = listar_tarefas()[0].id

    salvar_ata(
        _ata(Tarefa(tarefa=SCRIPT_V1 + ".", responsavel="Júlia", prazo="sexta")),
        "r.txt",
        transcricao=TRANSCRICAO,
    )

    (tarefa,) = listar_tarefas()
    assert tarefa.id == original
    assert (tarefa.responsavel, tarefa.prazo) == ("Júlia", "sexta")


def test_sem_responsavel_so_casa_com_similaridade_alta():
    nota = similaridade(TIMEOUT_V1, TIMEOUT_V2)
    assert LIMIAR_PADRAO <= nota < LIMIAR_SEM_RESPONSAVEL  # parecida, mas não alta
    salvar_ata(_ata(Tarefa(tarefa=TIMEOUT_V1)), "r.txt", transcricao=TRANSCRICAO)
    registrar_cartao(listar_tarefas()[0].id, "card9", None)

    salvar_ata(_ata(Tarefa(tarefa=TIMEOUT_V2, responsavel="Bruno")), "r.txt",
               transcricao=TRANSCRICAO)

    assert sorted(t.descricao for t in listar_tarefas()) == sorted([TIMEOUT_V1, TIMEOUT_V2])


def test_nao_unifica_tarefas_diferentes_do_mesmo_responsavel():
    salvar_ata(_ata(Tarefa(tarefa="Verificar o timeout do gateway", responsavel="Camila")),
               "r.txt", transcricao=TRANSCRICAO)
    antiga = listar_tarefas()[0].id
    atualizar_status(antiga, "em_andamento")

    salvar_ata(
        _ata(
            Tarefa(tarefa="Verificar o timeout do gateway", responsavel="Camila"),
            Tarefa(tarefa=COMERCIAL, responsavel="Camila"),
        ),
        "r.txt",
        transcricao=TRANSCRICAO,
    )

    tarefas = listar_tarefas()
    assert len(tarefas) == 2
    comercial = next(t for t in tarefas if t.descricao == COMERCIAL)
    assert comercial.id != antiga and comercial.status is StatusTarefa.PENDENTE


def test_um_para_um_na_reanalise():
    salvar_ata(_ata(Tarefa(tarefa=SCRIPT_V1, responsavel="Júlia")), "r.txt",
               transcricao=TRANSCRICAO)
    original = listar_tarefas()[0].id

    salvar_ata(
        _ata(
            Tarefa(tarefa=SCRIPT_V2, responsavel="Júlia"),
            Tarefa(tarefa=SCRIPT_V1, responsavel="Júlia"),
        ),
        "r.txt",
        transcricao=TRANSCRICAO,
    )

    tarefas = listar_tarefas()
    assert len(tarefas) == 2  # a mesma existente não serve para as duas
    assert {t.descricao for t in tarefas if t.id == original} == {SCRIPT_V1}


def test_tarefa_sem_par_entra_como_pendente():
    _primeira_analise()
    salvar_ata(
        _ata(*_reanalise(), Tarefa(tarefa="Atualizar a documentação da API", responsavel="Ana")),
        "reuniao_exemplo.txt",
        transcricao=TRANSCRICAO,
    )
    nova = next(t for t in listar_tarefas() if t.responsavel == "Ana")
    assert nova.status is StatusTarefa.PENDENTE and nova.trello_card_id is None


def test_limiar_alto_no_ambiente_desliga_as_parafrases(monkeypatch):
    _primeira_analise()
    monkeypatch.setenv("AGENTEHT_LIMIAR_SIMILARIDADE", "0.99")

    salvar_ata(_ata(*_reanalise()), "reuniao_exemplo.txt", transcricao=TRANSCRICAO)

    assert len(listar_tarefas()) == 7  # 4 antigas (com cartão) + 3 novas


# ── Vencimento no Trello ──────────────────────────────────────────────────


def test_prazo_preenchido_atualiza_o_vencimento_do_cartao(api, capsys):
    _primeira_analise()

    salvar_ata(
        _ata(*_reanalise()),
        "reuniao_exemplo.txt",
        transcricao=TRANSCRICAO,
        ao_preencher_prazo=integracao_trello.avisar_vencimentos,
    )

    assert api.chamadas == [
        ("PUT", f"{trello.API_URL}/cards/card1", {"due": "2026-09-25T12:00:00.000Z"}),
        ("PUT", f"{trello.API_URL}/cards/card2", {"due": "2026-09-21T12:00:00.000Z"}),
    ]
    assert "vencimento do cartão em 2026-09-25" in capsys.readouterr().out


def test_sem_prazo_novo_o_trello_nao_e_chamado(api):
    _primeira_analise()
    chamado = []
    salvar_ata(
        _ata(Tarefa(tarefa=SCRIPT_V2, responsavel="Júlia")),
        "reuniao_exemplo.txt",
        transcricao=TRANSCRICAO,
        ao_preencher_prazo=chamado.append,
    )
    assert chamado == [] and api.chamadas == []


@pytest.mark.parametrize("falha", [requests.ConnectionError("caiu"), 401, 404, 503])
def test_falha_no_vencimento_nao_desfaz_o_banco(api, capsys, falha):
    ids = _primeira_analise()
    api.falha = falha

    salvar_ata(
        _ata(*_reanalise()),
        "reuniao_exemplo.txt",
        transcricao=TRANSCRICAO,
        ao_preencher_prazo=integracao_trello.avisar_vencimentos,
    )

    assert buscar_tarefa(ids[SCRIPT_V1]).prazo_data == "2026-09-25"
    assert len(api.chamadas) == 2  # tentou as duas, uma falha não para a outra
    erro = capsys.readouterr().err
    assert "o vencimento do cartão não foi atualizado" in erro
    assert "chave-de-teste-123456" not in erro and "token-de-teste-654321" not in erro
    assert "Tarefa #" in (database.DB_PATH.parent / "trello.log").read_text(encoding="utf-8")


def test_agente_liga_a_atualizacao_do_vencimento(monkeypatch):
    """analisar_reuniao passa avisar_vencimentos para salvar_ata."""
    import agent

    recebido = {}
    monkeypatch.setattr(agent, "salvar_ata", lambda *a, **k: recebido.update(k))
    monkeypatch.setattr(agent, "carregar_api_key", lambda: "x")

    class _Resultado:
        def final_output_as(self, *a, **k):
            return _ata()

    monkeypatch.setattr(agent, "tentar_modelos", lambda executar: _Resultado())
    agent.analisar_reuniao("Ana: oi\nBia: oi")
    assert recebido["ao_preencher_prazo"] is integracao_trello.avisar_vencimentos


# ── Limpeza das duplicatas que já existem ─────────────────────────────────


def _banco_com_duplicatas() -> dict[str, int]:
    """O estado real antes da etapa 2.6: as paráfrases gravadas como tarefas novas."""
    ids = _primeira_analise()
    ata_id = buscar_tarefa(ids[SCRIPT_V1]).ata_id
    with sqlite3.connect(database.DB_PATH) as conexao:
        for posicao, tarefa in enumerate(_reanalise(), 10):
            cursor = conexao.execute(
                "INSERT INTO tarefas (ata_id, posicao, descricao, responsavel, prazo, "
                "prazo_data, criada_em, atualizada_em) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (ata_id, posicao, tarefa.tarefa, tarefa.responsavel, tarefa.prazo,
                 tarefa.prazo_data, "2026-10-21T21:07:00", "2026-10-21T21:07:00"),
            )
            ids[tarefa.tarefa] = cursor.lastrowid
    return ids


def _dump() -> list[str]:
    """O banco inteiro, menos a auditoria (que ganha uma linha a cada --aplicar)."""
    with sqlite3.connect(database.DB_PATH) as conexao:
        return [linha for linha in conexao.iterdump() if '"auditoria"' not in linha]


def test_limpeza_em_simulacao_nao_altera_nada():
    _banco_com_duplicatas()
    antes = _dump()

    relatorio = deduplicar()

    assert _dump() == antes
    assert not (database.DB_PATH.parent / "backups").exists()
    assert len(relatorio.parecidas) == 3 and relatorio.tarefas_depois == 4


def test_limpeza_aplicada_unifica_nas_tarefas_antigas_com_backup():
    ids = _banco_com_duplicatas()
    antes = _dump()

    relatorio = deduplicar(aplicar=True)

    unificadas = {(p.removida, p.mantida) for p in relatorio.parecidas}
    assert unificadas == {
        (ids[SCRIPT_V2], ids[SCRIPT_V1]),
        (ids[CARGA_V2], ids[CARGA_V1]),
        (ids[TIMEOUT_V2], ids[TIMEOUT_V1]),
    }
    tarefas = _por_id()
    assert set(tarefas) == {ids[SCRIPT_V1], ids[CARGA_V1], ids[TIMEOUT_V1], ids[COMERCIAL]}
    script = tarefas[ids[SCRIPT_V1]]
    assert script.status is StatusTarefa.EM_ANDAMENTO and script.trello_card_id == "card1"
    assert script.descricao == SCRIPT_V1 and script.prazo_data == "2026-09-25"
    assert tarefas[ids[CARGA_V1]].prazo_data == "2026-09-21"
    assert tarefas[ids[CARGA_V1]].trello_card_id == "card2"
    assert tarefas[ids[TIMEOUT_V1]].trello_card_id == "card3"
    assert sorted(relatorio.prazo_data_preenchido) == sorted([ids[SCRIPT_V1], ids[CARGA_V1]])
    # Backup com o banco de antes.
    with sqlite3.connect(relatorio.backup) as conexao:
        assert list(conexao.iterdump()) == antes


def test_limpeza_fica_com_o_status_mais_avancado_e_nao_sobrescreve_prazo():
    ids = _banco_com_duplicatas()
    atualizar_status(ids[CARGA_V2], "concluida")  # a duplicata andou mais

    deduplicar(aplicar=True)

    carga = buscar_tarefa(ids[CARGA_V1])  # fica a com cartão
    assert carga.status is StatusTarefa.CONCLUIDA and carga.concluida_em
    assert carga.trello_card_id == "card2"


def test_limpeza_aplicada_duas_vezes_nao_muda_mais_nada():
    _banco_com_duplicatas()
    deduplicar(aplicar=True)
    depois = _dump()

    assert deduplicar(aplicar=True).parecidas == []
    assert _dump() == depois


def test_duas_parecidas_com_cartoes_diferentes_nao_sao_unificadas():
    ids = _banco_com_duplicatas()
    registrar_cartao(ids[TIMEOUT_V2], "card-outro", None)

    relatorio = deduplicar(aplicar=True)

    assert [(c.mantida, c.removida) for c in relatorio.conflitos] == [
        (ids[TIMEOUT_V1], ids[TIMEOUT_V2])
    ]
    assert {ids[TIMEOUT_V1], ids[TIMEOUT_V2]} <= set(_por_id())


def test_cli_aplica_e_atualiza_o_vencimento_no_trello(api, capsys):
    _banco_com_duplicatas()

    assert main.comando_deduplicar(["--aplicar"]) == 0

    puts = sorted((url, params["due"]) for metodo, url, params in api.chamadas)
    assert puts == [
        (f"{trello.API_URL}/cards/card1", "2026-09-25T12:00:00.000Z"),
        (f"{trello.API_URL}/cards/card2", "2026-09-21T12:00:00.000Z"),
    ]
    saida = capsys.readouterr().out
    assert "Tarefas parecidas unificadas na mesma ata: 3" in saida


def test_cli_simulacao_mostra_os_pares_sem_chamar_o_trello(api, capsys):
    ids = _banco_com_duplicatas()

    assert main.comando_deduplicar([]) == 0

    saida = capsys.readouterr().out
    assert f"#{ids[SCRIPT_V2]} → #{ids[SCRIPT_V1]}" in saida
    assert "+ prazo_data" in saida and "Para aplicar" in saida
    assert api.chamadas == []


def test_cli_falha_no_trello_apos_aplicar_nao_desfaz_a_limpeza(api, capsys):
    ids = _banco_com_duplicatas()
    api.falha = 503

    assert main.comando_deduplicar(["--aplicar"]) == 0

    assert len(listar_tarefas()) == 4
    assert buscar_tarefa(ids[SCRIPT_V1]).prazo_data == "2026-09-25"
    assert "não foi atualizado" in capsys.readouterr().err
