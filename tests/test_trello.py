"""Testes da integração com o Trello, com o requests simulado (nenhuma chamada real)."""

import logging
import sqlite3
import sys
from pathlib import Path

import pytest
import requests

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import database  # noqa: E402
import integracao_trello  # noqa: E402
import main  # noqa: E402
import trello  # noqa: E402
from database import atualizar_status, buscar_tarefa, listar_tarefas, salvar_ata  # noqa: E402
from integracao_trello import enviar_tarefas, sincronizar_status  # noqa: E402
from models import Ata, StatusTarefa, Tarefa  # noqa: E402

CHAVE = "chave-SUPER-secreta-1234567890"
TOKEN = "token-SUPER-secreto-abcdefghij"
LISTA_A_FAZER = "lista-a-fazer-01"
LISTA_EM_ANDAMENTO = "lista-andamento-02"
LISTA_CONCLUIDO = "lista-concluido-03"

TRANSCRICAO = "Camila: Júlia, o script subiu?\nJúlia: Subiu ontem.\nCamila: Revise o rollback.\n"
OUTRA = "Bruno: O gateway caiu.\nAna: Vou olhar.\nBruno: Obrigado.\n"


# ── Simulação do Trello ───────────────────────────────────────────────────


class _Resposta:
    def __init__(self, status_code: int = 200, dados=None):
        self.status_code = status_code
        self._dados = dados if dados is not None else {}

    def json(self):
        return self._dados


class _TrelloFalso:
    """Faz o papel de `requests.request`: registra as chamadas e responde."""

    def __init__(self):
        self.chamadas = []
        self.falhas = {}  # número da chamada (1, 2, ...) → status HTTP ou exceção
        self.falha_sempre = None
        self.quadros = [{"id": "quadro-1", "name": "Projeto Migração"}]
        self.listas = [
            {"id": LISTA_A_FAZER, "name": "A fazer"},
            {"id": LISTA_EM_ANDAMENTO, "name": "Em andamento"},
        ]

    def __call__(self, metodo, url, headers=None, params=None, timeout=None, **extras):
        self.chamadas.append(
            {"metodo": metodo, "url": url, "headers": headers, "params": params, "timeout": timeout}
        )
        falha = self.falhas.get(len(self.chamadas), self.falha_sempre)
        if isinstance(falha, Exception):
            raise falha
        if isinstance(falha, int):
            return _Resposta(falha, {"message": "erro"})
        caminho = url.removeprefix(trello.API_URL)
        if metodo == "POST" and caminho == "/cards":
            n = sum(1 for c in self.chamadas if c["metodo"] == "POST")
            return _Resposta(200, {"id": f"card{n}", "shortUrl": f"https://trello.com/c/curto{n}"})
        if caminho == "/members/me/boards":
            return _Resposta(200, self.quadros)
        if caminho.endswith("/lists"):
            return _Resposta(200, self.listas)
        return _Resposta(200, {"id": caminho.rsplit("/", 1)[-1]})

    def de(self, metodo):
        return [c for c in self.chamadas if c["metodo"] == metodo]


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    """Qualquer chamada HTTP de verdade derruba o teste."""

    def proibido(*args, **kwargs):
        raise AssertionError("chamada de rede real nos testes")

    monkeypatch.setattr(requests.Session, "request", proibido)


@pytest.fixture
def api(monkeypatch):
    falso = _TrelloFalso()
    monkeypatch.setattr(trello.requests, "request", falso)
    return falso


@pytest.fixture(autouse=True)
def ambiente(monkeypatch):
    """Credenciais e listas falsas; o .env real nunca é lido."""
    monkeypatch.setattr(trello, "_carregar_env", lambda: None)
    monkeypatch.setattr(main, "carregar_env", lambda *args, **kwargs: False)
    monkeypatch.setenv("TRELLO_API_KEY", CHAVE)
    monkeypatch.setenv("TRELLO_TOKEN", TOKEN)
    monkeypatch.setenv("TRELLO_LISTA_A_FAZER", LISTA_A_FAZER)
    monkeypatch.setenv("TRELLO_LISTA_EM_ANDAMENTO", LISTA_EM_ANDAMENTO)
    monkeypatch.setenv("TRELLO_LISTA_CONCLUIDO", LISTA_CONCLUIDO)
    monkeypatch.delenv("TRELLO_ENVIO_AUTOMATICO", raising=False)


@pytest.fixture(autouse=True)
def banco(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "data" / "agenteht.db")
    pastas = (tmp_path / "samples", tmp_path / "transcricoes")
    for pasta in pastas:
        pasta.mkdir()
    monkeypatch.setattr(database, "PASTAS_TRANSCRICOES", pastas)
    return database.DB_PATH


def _ata(*tarefas: Tarefa) -> Ata:
    return Ata(
        tipo_reuniao="Alinhamento da migração",
        data_reuniao="16/09/2026",
        resumo="Status da migração.",
        tarefas=list(tarefas),
    )


def _rollback(**extras) -> Tarefa:
    return Tarefa(tarefa="Revisar o rollback", responsavel="Júlia", **extras)


def _carga() -> Tarefa:
    return Tarefa(tarefa="Montar teste de carga", responsavel="Marcos")


def _id(descricao: str) -> int:
    return next(t.id for t in listar_tarefas() if t.descricao == descricao)


def _cartoes(banco) -> dict:
    with sqlite3.connect(banco) as conexao:
        return dict(conexao.execute("SELECT id, trello_card_id FROM tarefas"))


def _sem_segredos(*textos: str) -> None:
    for texto in textos:
        assert CHAVE not in texto
        assert TOKEN not in texto


# ── Criação de cartão ─────────────────────────────────────────────────────


def test_cria_cartao_com_nome_descricao_e_vencimento(banco, api):
    salvar_ata(
        _ata(_rollback(prazo="sexta", prazo_data="2026-09-19"), _carga()),
        "reuniao.txt",
        transcricao=TRANSCRICAO,
    )

    relatorio = enviar_tarefas()

    assert len(relatorio.criados) == 2 and not relatorio.erros
    primeiro, segundo = api.de("POST")
    assert primeiro["url"] == f"{trello.API_URL}/cards"
    params = primeiro["params"]
    assert params["name"] == "Revisar o rollback"
    assert params["idList"] == LISTA_A_FAZER
    assert params["due"] == "2026-09-19T12:00:00.000Z"
    assert "**Responsável:** Júlia" in params["desc"]
    assert "Alinhamento da migração — 16/09/2026" in params["desc"]
    assert "reuniao.txt" in params["desc"]
    assert "**Prazo original:** sexta" in params["desc"]
    assert "idMembers" not in params  # responsável só citado, nunca atribuído
    assert "due" not in segundo["params"]  # sem prazo_data, sem vencimento
    assert "sem prazo definido" in segundo["params"]["desc"]


def test_toda_chamada_tem_timeout_e_credencial_so_no_cabecalho(banco, api):
    salvar_ata(_ata(_rollback()), "reuniao.txt", transcricao=TRANSCRICAO)
    enviar_tarefas()
    atualizar_status(_id("Revisar o rollback"), "concluida")
    sincronizar_status(buscar_tarefa(_id("Revisar o rollback")))
    trello.listar_quadros()
    trello.listar_listas("quadro-1")

    assert len(api.chamadas) == 4
    for chamada in api.chamadas:
        assert chamada["timeout"] == trello.TIMEOUT_SEGUNDOS
        assert CHAVE in chamada["headers"]["Authorization"]
        _sem_segredos(chamada["url"], repr(chamada["params"]))


def test_id_e_url_do_cartao_ficam_gravados(banco, api):
    salvar_ata(_ata(_rollback()), "reuniao.txt", transcricao=TRANSCRICAO)
    enviar_tarefas()

    tarefa = buscar_tarefa(_id("Revisar o rollback"))
    assert tarefa.trello_card_id == "card1"
    assert tarefa.trello_url == "https://trello.com/c/curto1"


# ── Idempotência e duplicatas ─────────────────────────────────────────────


def test_rodar_duas_vezes_nao_duplica(banco, api):
    salvar_ata(_ata(_rollback(), _carga()), "reuniao.txt", transcricao=TRANSCRICAO)

    primeiro = enviar_tarefas()
    segundo = enviar_tarefas()

    assert len(primeiro.criados) == 2
    assert segundo.criados == []
    assert len(api.de("POST")) == 2


def test_tarefa_nova_da_reanalise_entra_no_proximo_envio(banco, api):
    salvar_ata(_ata(_rollback()), "reuniao.txt", transcricao=TRANSCRICAO)
    enviar_tarefas()
    salvar_ata(_ata(_rollback(), _carga()), "reuniao.txt", transcricao=TRANSCRICAO)

    relatorio = enviar_tarefas()

    assert [i.tarefa.descricao for i in relatorio.criados] == ["Montar teste de carga"]
    assert len(api.de("POST")) == 2


def test_reanalise_preserva_o_cartao_mesmo_se_a_tarefa_sumir(banco, api):
    salvar_ata(_ata(_rollback(), _carga()), "reuniao.txt", transcricao=TRANSCRICAO)
    enviar_tarefas()
    salvar_ata(_ata(_carga()), "reuniao.txt", transcricao=TRANSCRICAO)

    rollback = buscar_tarefa(_id("Revisar o rollback"))
    assert rollback.trello_card_id == "card1"  # pendente, mas com vínculo: fica


def test_mesma_chave_na_mesma_ata_vira_um_cartao_so(banco, api):
    salvar_ata(
        _ata(
            _rollback(),
            Tarefa(tarefa="  revisar o   ROLLBACK ", responsavel="julia"),
        ),
        "reuniao.txt",
        transcricao=TRANSCRICAO,
    )

    relatorio = enviar_tarefas()

    assert len(relatorio.criados) == 1 and len(relatorio.repetidas) == 1
    assert len(api.de("POST")) == 1
    # E continua sem enviar a repetida nas próximas rodadas.
    assert enviar_tarefas().criados == []
    assert len(api.de("POST")) == 1


def test_mesma_chave_em_reunioes_diferentes_vira_dois_cartoes(banco, api):
    salvar_ata(_ata(_rollback()), "a.txt", transcricao=TRANSCRICAO)
    salvar_ata(_ata(_rollback()), "b.txt", transcricao=OUTRA)

    assert len(enviar_tarefas().criados) == 2


def test_confere_o_cartao_de_novo_logo_antes_de_criar(banco, api, monkeypatch):
    salvar_ata(_ata(_rollback()), "reuniao.txt", transcricao=TRANSCRICAO)
    tarefa_id = _id("Revisar o rollback")
    original = database.buscar_tarefa

    def outra_execucao_enviou(tid):
        database.registrar_cartao(tid, "card-de-outra-execucao", None)
        return original(tid)

    monkeypatch.setattr(database, "buscar_tarefa", outra_execucao_enviou)

    relatorio = enviar_tarefas()

    assert relatorio.criados == [] and len(relatorio.ja_tinham_cartao) == 1
    assert api.de("POST") == []
    assert _cartoes(banco)[tarefa_id] == "card-de-outra-execucao"


def test_cartao_nao_sobrescreve_um_ja_gravado(banco):
    salvar_ata(_ata(_rollback()), "reuniao.txt", transcricao=TRANSCRICAO)
    tarefa_id = _id("Revisar o rollback")

    assert database.registrar_cartao(tarefa_id, "card-a", "url-a") is True
    assert database.registrar_cartao(tarefa_id, "card-b", "url-b") is False
    assert _cartoes(banco)[tarefa_id] == "card-a"


def test_cancelada_nao_vira_cartao(banco, api):
    salvar_ata(_ata(_rollback(), _carga()), "reuniao.txt", transcricao=TRANSCRICAO)
    atualizar_status(_id("Revisar o rollback"), "cancelada")

    relatorio = enviar_tarefas()

    assert [i.tarefa.descricao for i in relatorio.criados] == ["Montar teste de carga"]


# ── Mapeamento de status ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("status", "lista"),
    [
        ("pendente", LISTA_A_FAZER),
        ("em_andamento", LISTA_EM_ANDAMENTO),
        ("concluida", LISTA_CONCLUIDO),
    ],
)
def test_cartao_novo_nasce_na_lista_do_status(banco, api, status, lista):
    salvar_ata(_ata(_rollback()), "reuniao.txt", transcricao=TRANSCRICAO)
    atualizar_status(_id("Revisar o rollback"), status)

    enviar_tarefas()

    assert api.de("POST")[0]["params"]["idList"] == lista


@pytest.mark.parametrize(
    ("status", "lista"),
    [
        ("pendente", LISTA_A_FAZER),
        ("em_andamento", LISTA_EM_ANDAMENTO),
        ("concluida", LISTA_CONCLUIDO),
    ],
)
def test_mudar_status_pela_cli_move_o_cartao(banco, api, capsys, status, lista):
    salvar_ata(_ata(_rollback()), "reuniao.txt", transcricao=TRANSCRICAO)
    enviar_tarefas()
    tarefa_id = _id("Revisar o rollback")

    assert main.comando_tarefas(["status", str(tarefa_id), status]) == 0

    (put,) = api.de("PUT")
    assert put["url"] == f"{trello.API_URL}/cards/card1"
    assert put["params"] == {"idList": lista, "closed": "false"}
    assert "Trello: cartão movido" in capsys.readouterr().out


def test_cancelar_arquiva_o_cartao(banco, api, capsys):
    salvar_ata(_ata(_rollback()), "reuniao.txt", transcricao=TRANSCRICAO)
    enviar_tarefas()

    assert main.comando_tarefas(["status", str(_id("Revisar o rollback")), "cancelada"]) == 0

    (put,) = api.de("PUT")
    assert put["params"] == {"closed": "true"}
    assert "cartão arquivado" in capsys.readouterr().out


def test_reabrir_cancelada_desarquiva_e_move(banco, api):
    salvar_ata(_ata(_rollback()), "reuniao.txt", transcricao=TRANSCRICAO)
    enviar_tarefas()
    tarefa_id = _id("Revisar o rollback")
    main.comando_tarefas(["status", str(tarefa_id), "cancelada"])

    main.comando_tarefas(["status", str(tarefa_id), "pendente"])

    assert api.de("PUT")[-1]["params"] == {"idList": LISTA_A_FAZER, "closed": "false"}


def test_tarefa_sem_cartao_nao_chama_o_trello_ao_mudar_status(banco, api):
    salvar_ata(_ata(_rollback()), "reuniao.txt", transcricao=TRANSCRICAO)

    assert main.comando_tarefas(["status", str(_id("Revisar o rollback")), "concluida"]) == 0
    assert api.chamadas == []


# ── Falhas sem perder dados ───────────────────────────────────────────────

FALHAS = {
    "sem internet": requests.ConnectionError("falha de conexão"),
    "timeout": requests.Timeout("demorou"),
    "401": 401,
    "404": 404,
    "429": 429,
    "500": 503,
}


@pytest.mark.parametrize("falha", FALHAS.values(), ids=FALHAS.keys())
def test_falha_ao_mover_nao_desfaz_o_status_local(banco, api, capsys, falha):
    salvar_ata(_ata(_rollback()), "reuniao.txt", transcricao=TRANSCRICAO)
    enviar_tarefas()
    tarefa_id = _id("Revisar o rollback")
    api.falha_sempre = falha

    assert main.comando_tarefas(["status", str(tarefa_id), "concluida"]) == 0

    tarefa = buscar_tarefa(tarefa_id)
    assert tarefa.status is StatusTarefa.CONCLUIDA and tarefa.concluida_em
    assert tarefa.trello_card_id == "card1"
    erro = capsys.readouterr().err
    assert "o cartão não foi atualizado" in erro
    _sem_segredos(erro)
    log = (banco.parent / "trello.log").read_text(encoding="utf-8")
    assert f"Tarefa #{tarefa_id}" in log
    _sem_segredos(log)


@pytest.mark.parametrize("falha", FALHAS.values(), ids=FALHAS.keys())
def test_falha_ao_criar_nao_perde_nada_e_interrompe(banco, api, capsys, falha):
    salvar_ata(_ata(_rollback(), _carga()), "reuniao.txt", transcricao=TRANSCRICAO)
    antes = listar_tarefas()
    api.falha_sempre = falha

    assert main.comando_trello(["enviar"]) == 1

    assert len(api.de("POST")) == 1  # parou no primeiro erro
    assert listar_tarefas() == antes  # nada mudou no banco
    saida = capsys.readouterr()
    assert "Envio interrompido" in saida.err
    _sem_segredos(saida.out, saida.err)


def test_falha_no_meio_mantem_os_cartoes_ja_criados(banco, api):
    salvar_ata(_ata(_rollback(), _carga()), "reuniao.txt", transcricao=TRANSCRICAO)
    api.falhas = {2: requests.ConnectionError("caiu")}

    relatorio = enviar_tarefas()

    assert len(relatorio.criados) == 1 and relatorio.interrompido
    assert buscar_tarefa(_id("Revisar o rollback")).trello_card_id == "card1"
    assert buscar_tarefa(_id("Montar teste de carga")).trello_card_id is None
    # A próxima rodada envia só o que faltou.
    assert [i.tarefa.descricao for i in enviar_tarefas().criados] == ["Montar teste de carga"]


@pytest.mark.parametrize(
    ("status", "classe"),
    [
        (401, trello.CredenciaisInvalidasError),
        (403, trello.CredenciaisInvalidasError),
        (404, trello.NaoEncontradoError),
        (400, trello.NaoEncontradoError),
        (429, trello.LimiteRequisicoesError),
        (502, trello.TrelloIndisponivelError),
    ],
)
def test_erros_http_viram_erros_claros(api, status, classe):
    api.falha_sempre = status
    with pytest.raises(classe) as erro:
        trello.mover_cartao("card1", LISTA_A_FAZER)
    assert f"HTTP {status}" in str(erro.value)


def test_erro_de_rede_vira_sem_conexao(api):
    api.falha_sempre = requests.ConnectionError("x")
    with pytest.raises(trello.SemConexaoError, match="internet"):
        trello.listar_quadros()


def test_lista_nao_configurada_para_antes_de_chamar_a_api(banco, api, monkeypatch, capsys):
    monkeypatch.delenv("TRELLO_LISTA_A_FAZER")
    salvar_ata(_ata(_rollback()), "reuniao.txt", transcricao=TRANSCRICAO)

    assert main.comando_trello(["enviar"]) == 1

    assert api.chamadas == []
    assert "TRELLO_LISTA_A_FAZER" in capsys.readouterr().err


def test_sem_credenciais_cita_so_o_nome_das_variaveis(banco, api, monkeypatch, capsys):
    monkeypatch.delenv("TRELLO_TOKEN")
    salvar_ata(_ata(_rollback()), "reuniao.txt", transcricao=TRANSCRICAO)

    assert main.comando_trello(["enviar"]) == 1

    erro = capsys.readouterr().err
    assert "TRELLO_TOKEN" in erro and api.chamadas == []
    _sem_segredos(erro)


# ── --simular e --ata ─────────────────────────────────────────────────────


def test_simular_nao_chama_a_api_nem_altera_o_banco(banco, api, capsys):
    salvar_ata(_ata(_rollback(), _carga()), "reuniao.txt", transcricao=TRANSCRICAO)
    with sqlite3.connect(banco) as conexao:
        antes = list(conexao.iterdump())

    assert main.comando_trello(["enviar", "--simular"]) == 0

    assert api.chamadas == []
    with sqlite3.connect(banco) as conexao:
        assert list(conexao.iterdump()) == antes
    saida = capsys.readouterr().out
    assert "simulação" in saida and "Seriam criados: 2" in saida
    assert "Revisar o rollback" in saida and "A fazer" in saida


def test_simular_funciona_sem_credenciais(banco, monkeypatch, capsys):
    for variavel in ("TRELLO_API_KEY", "TRELLO_TOKEN", "TRELLO_LISTA_A_FAZER"):
        monkeypatch.delenv(variavel)
    salvar_ata(_ata(_rollback()), "reuniao.txt", transcricao=TRANSCRICAO)

    assert main.comando_trello(["enviar", "--simular"]) == 0
    assert "configure no .env: TRELLO_LISTA_A_FAZER" in capsys.readouterr().out


def test_opcao_ata_envia_so_as_tarefas_dela(banco, api):
    salvar_ata(_ata(_rollback()), "a.txt", transcricao=TRANSCRICAO)
    segunda = salvar_ata(_ata(_carga()), "b.txt", transcricao=OUTRA)

    assert main.comando_trello(["enviar", "--ata", str(segunda)]) == 0

    (post,) = api.de("POST")
    assert post["params"]["name"] == "Montar teste de carga"
    assert buscar_tarefa(_id("Revisar o rollback")).trello_card_id is None


def test_opcao_ata_inexistente(banco, api, capsys):
    salvar_ata(_ata(_rollback()), "a.txt", transcricao=TRANSCRICAO)

    assert main.comando_trello(["enviar", "--ata", "99"]) == 2
    assert "Ata 99 não encontrada" in capsys.readouterr().err
    assert api.chamadas == []


def test_opcao_ata_invalida_e_erro_de_uso(banco, capsys):
    with pytest.raises(SystemExit) as saida:
        main.comando_trello(["enviar", "--ata", "abc"])
    assert saida.value.code == 2


# ── Quadros e listas ──────────────────────────────────────────────────────


def test_quadros_mostra_nome_e_id_sem_segredos(api, capsys):
    assert main.comando_trello(["quadros"]) == 0

    saida = capsys.readouterr().out
    assert "Projeto Migração" in saida and "quadro-1" in saida
    assert "A fazer" in saida and LISTA_A_FAZER in saida
    assert "TRELLO_LISTA_EM_ANDAMENTO" in saida
    _sem_segredos(saida)
    assert [c["metodo"] for c in api.chamadas] == ["GET", "GET"]


def test_quadros_com_401_nao_mostra_segredos(api, capsys):
    api.falha_sempre = 401
    assert main.comando_trello(["quadros"]) == 1
    erro = capsys.readouterr().err
    assert "TRELLO_API_KEY" in erro
    _sem_segredos(erro)


# ── Envio automático depois de gerar a ata ────────────────────────────────


@pytest.fixture
def gerar_ata(tmp_path, monkeypatch):
    """`main()` com o agente simulado (salva a ata como o de verdade)."""
    arquivo = tmp_path / "reuniao.txt"
    arquivo.write_text(TRANSCRICAO, encoding="utf-8")

    def analisar(transcricao, arquivo_origem="<sem arquivo>", **kwargs):
        ata = _ata(_rollback(), _carga())
        salvar_ata(ata, arquivo_origem, transcricao=transcricao.strip())
        return ata

    monkeypatch.setattr(main, "analisar_reuniao", analisar)

    def rodar(*opcoes):
        monkeypatch.setattr(sys, "argv", ["main.py", str(arquivo), *opcoes])
        return main.main()

    return rodar


def test_envio_automatico_desligado_por_padrao(banco, api, gerar_ata):
    assert gerar_ata() == 0
    assert api.chamadas == []


def test_flag_trello_envia_depois_de_gerar(banco, api, gerar_ata, capsys):
    assert gerar_ata("--trello") == 0
    assert len(api.de("POST")) == 2
    assert "Cartões criados: 2" in capsys.readouterr().out


def test_variavel_de_ambiente_liga_o_envio(banco, api, gerar_ata, monkeypatch):
    monkeypatch.setenv("TRELLO_ENVIO_AUTOMATICO", "1")
    assert gerar_ata() == 0
    assert len(api.de("POST")) == 2


def test_falha_no_envio_automatico_nao_perde_a_ata(banco, api, gerar_ata, capsys):
    api.falha_sempre = 401

    assert gerar_ata("--trello") == 0

    assert len(listar_tarefas()) == 2
    saida = capsys.readouterr()
    assert "ATA DE REUNIÃO" in saida.out
    _sem_segredos(saida.out, saida.err)


# ── Migração do banco ─────────────────────────────────────────────────────


def _banco_da_etapa_2_5(banco) -> None:
    """Banco como estava antes desta etapa: `tarefas` sem as colunas do Trello."""
    database.inicializar_banco()
    salvar_ata(_ata(_rollback(), _carga()), "reuniao.txt", transcricao=TRANSCRICAO)
    atualizar_status(_id("Revisar o rollback"), "concluida")
    with sqlite3.connect(banco) as conexao:
        conexao.execute("ALTER TABLE tarefas DROP COLUMN trello_url")
        conexao.execute("ALTER TABLE tarefas DROP COLUMN trello_card_id")


def _colunas(banco) -> set[str]:
    with sqlite3.connect(banco) as conexao:
        return {linha[1] for linha in conexao.execute("PRAGMA table_info(tarefas)")}


def _dados(banco) -> list[tuple]:
    with sqlite3.connect(banco) as conexao:
        return conexao.execute(
            "SELECT id, ata_id, descricao, responsavel, status, concluida_em FROM tarefas "
            "ORDER BY id"
        ).fetchall()


def test_migracao_acrescenta_colunas_sem_perder_dados(banco):
    _banco_da_etapa_2_5(banco)
    antes = _dados(banco)
    assert "trello_card_id" not in _colunas(banco)

    database.inicializar_banco()

    assert {"trello_card_id", "trello_url"} <= _colunas(banco)
    assert _dados(banco) == antes
    assert all(t.trello_card_id is None for t in listar_tarefas())


def test_migracao_faz_backup_antes_e_so_uma_vez(banco):
    _banco_da_etapa_2_5(banco)
    with sqlite3.connect(banco) as conexao:
        antes = list(conexao.iterdump())

    database.inicializar_banco()
    database.inicializar_banco()

    (backup,) = (banco.parent / "backups").glob("*_antes_migracao.db")
    with sqlite3.connect(backup) as conexao:
        assert list(conexao.iterdump()) == antes  # o banco como estava


def test_banco_novo_nao_gera_backup(banco):
    database.inicializar_banco()
    assert "trello_card_id" in _colunas(banco)
    assert not (banco.parent / "backups").exists()


def test_migracao_falha_no_meio_desfaz_tudo(banco, monkeypatch):
    _banco_da_etapa_2_5(banco)

    def quebra(conexao):
        raise sqlite3.OperationalError("disco cheio")

    monkeypatch.setattr(database, "_migrar_tarefas", quebra)
    with pytest.raises(sqlite3.OperationalError):
        database.inicializar_banco()

    assert "trello_card_id" not in _colunas(banco)  # o ALTER foi desfeito


def test_backup_falho_nao_migra(banco, monkeypatch):
    _banco_da_etapa_2_5(banco)

    def sem_espaco(base):
        raise OSError("sem espaço")

    monkeypatch.setattr(database, "criar_backup", sem_espaco)
    with pytest.raises(OSError):
        database.inicializar_banco()
    assert "trello_card_id" not in _colunas(banco)


def test_deduplicacao_trata_o_cartao_como_vinculo_externo(banco):
    database.inicializar_banco()
    with sqlite3.connect(banco) as conexao:
        conexao.row_factory = sqlite3.Row
        assert {"trello_card_id", "trello_url"} <= set(database.colunas_externas(conexao))


# ── Segredos ──────────────────────────────────────────────────────────────


def test_config_nao_mostra_segredos_no_repr():
    config = trello.carregar_config()
    _sem_segredos(repr(config), str(config))


def test_excecao_com_segredo_no_texto_e_limpa(api):
    api.falha_sempre = requests.RequestException(f"erro em ?key={CHAVE}&token={TOKEN}")
    with pytest.raises(trello.TrelloError) as erro:
        trello.listar_quadros()
    _sem_segredos(str(erro.value), repr(erro.value))
    assert erro.value.__cause__ is None and erro.value.__suppress_context__


def test_segredos_nunca_aparecem_em_logs(banco, api, caplog):
    caplog.set_level(logging.DEBUG)
    salvar_ata(_ata(_rollback()), "reuniao.txt", transcricao=TRANSCRICAO)
    enviar_tarefas()
    tarefa_id = _id("Revisar o rollback")
    for falha in FALHAS.values():
        api.falha_sempre = falha
        atualizar_status(tarefa_id, "em_andamento")
        sincronizar_status(buscar_tarefa(tarefa_id))
        enviar_tarefas()

    assert caplog.records  # houve log de erro
    _sem_segredos(caplog.text)
    _sem_segredos((banco.parent / "trello.log").read_text(encoding="utf-8"))


def test_nenhum_arquivo_do_projeto_contem_credenciais_de_teste_fora_daqui():
    """As credenciais falsas daqui não vazam para código ou exemplos versionados."""
    for caminho in [*(RAIZ / "src").glob("*.py"), RAIZ / ".env.example", RAIZ / "README.md"]:
        _sem_segredos(caminho.read_text(encoding="utf-8"))
