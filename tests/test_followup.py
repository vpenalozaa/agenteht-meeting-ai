"""Testes do follow-up de tarefas vencidas (n8n simulado, nenhuma chamada real)."""

import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

import pytest
import requests

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import database  # noqa: E402
import followup  # noqa: E402
import main  # noqa: E402
from database import atualizar_status, buscar_tarefa, listar_tarefas, salvar_ata  # noqa: E402
from models import Ata, Tarefa  # noqa: E402

HOJE = date(2026, 10, 1)
EMAIL_TESTE = "caixa.teste@exemplo.com"
EMAILS = {
    "JULIA": "julia.real@exemplo.com",  # chave em caixa alta e sem acento de propósito
    "Marcos": "marcos.real@exemplo.com",
}
TRANSCRICAO = "Camila: Júlia, o script subiu?\nJúlia: Subiu ontem.\nCamila: Revise o rollback.\n"


# ── Ambiente ──────────────────────────────────────────────────────────────


class _Resposta:
    def __init__(self, status_code=200):
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}", response=self)


class _N8nFalso:
    def __init__(self):
        self.chamadas = []
        self.resultado = _Resposta(200)

    def post(self, url, json=None, timeout=None, **extras):
        self.chamadas.append({"url": url, "json": json, "timeout": timeout})
        if isinstance(self.resultado, Exception):
            raise self.resultado
        return self.resultado

    @property
    def payload(self):
        return self.chamadas[-1]["json"]


@pytest.fixture(autouse=True)
def ambiente(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "data" / "agenteht.db")
    pastas = (tmp_path / "samples", tmp_path / "transcricoes")
    for pasta in pastas:
        pasta.mkdir()
    monkeypatch.setattr(database, "PASTAS_TRANSCRICOES", pastas)
    # O .env real nunca é lido; nenhuma chamada de rede sai da máquina.
    monkeypatch.setattr(followup, "_carregar_env", lambda: None)
    for variavel in ("FOLLOWUP_EMAIL_TESTE", "FOLLOWUP_INTERVALO_DIAS", "FOLLOWUP_WEBHOOK_URL"):
        monkeypatch.delenv(variavel, raising=False)
    monkeypatch.setenv("FOLLOWUP_EMAIL_TESTE", EMAIL_TESTE)
    monkeypatch.setattr(
        requests.Session, "request", lambda *a, **k: pytest.fail("chamada de rede real")
    )
    responsaveis = tmp_path / "config" / "responsaveis.json"
    responsaveis.parent.mkdir()
    responsaveis.write_text(json.dumps(EMAILS), encoding="utf-8")
    monkeypatch.setattr(followup, "ARQUIVO_RESPONSAVEIS", responsaveis)
    monkeypatch.setattr(main, "_hoje", lambda: HOJE)
    return tmp_path


@pytest.fixture
def n8n(monkeypatch):
    falso = _N8nFalso()
    monkeypatch.setattr(followup.requests, "post", falso.post)
    return falso


def _tarefa(descricao, responsavel=None, prazo_data=None, prazo=None):
    return Tarefa(tarefa=descricao, responsavel=responsavel, prazo=prazo, prazo_data=prazo_data)


def _salvar(*tarefas, transcricao=TRANSCRICAO):
    salvar_ata(
        Ata(tipo_reuniao="Alinhamento", data_reuniao="16/09/2026", resumo="Status.",
            tarefas=list(tarefas)),
        "reuniao.txt",
        transcricao=transcricao,
    )


def _id(descricao):
    return next(t.id for t in listar_tarefas() if t.descricao == descricao)


def _cenario():
    """Júlia com 2 vencidas, Marcos com 1, Camila (sem e-mail) com 1, e as que não entram."""
    _salvar(
        _tarefa("Script de migração", "Júlia", "2026-09-25", "25/09"),
        _tarefa("Revisar rollback", "julia", "2026-09-30"),  # mesma pessoa, outra grafia
        _tarefa("Teste de carga", "Marcos", "2026-09-21"),
        _tarefa("Avaliar XLSX", "Camila", "2026-09-28"),
        _tarefa("Sem responsável vencida", None, "2026-09-20"),
        _tarefa("Vence hoje", "Júlia", "2026-10-01"),
        _tarefa("Futura", "Júlia", "2026-10-10"),
        _tarefa("Sem prazo_data", "Júlia", None, "em breve"),
        _tarefa("Concluída", "Júlia", "2026-09-01"),
        _tarefa("Cancelada", "Marcos", "2026-09-01"),
        _tarefa("Em andamento atrasada", "Marcos", "2026-09-29"),
    )
    atualizar_status(_id("Concluída"), "concluida")
    atualizar_status(_id("Cancelada"), "cancelada")
    atualizar_status(_id("Em andamento atrasada"), "em_andamento")


def _executar(**opcoes):
    return followup.executar(hoje=HOJE, **opcoes)


def _descricoes(plano):
    return {g.responsavel: [i.tarefa.descricao for i in g.itens] for g in plano.grupos}


def _log(ambiente) -> str:
    arquivo = ambiente / "data" / "followup.log"
    return arquivo.read_text(encoding="utf-8") if arquivo.exists() else ""


# ── Seleção ───────────────────────────────────────────────────────────────


def test_seleciona_so_as_vencidas_e_agrupa_por_responsavel():
    _cenario()

    plano = _executar(simular=True).plano

    assert _descricoes(plano) == {
        "Júlia": ["Script de migração", "Revisar rollback"],  # mais atrasada primeiro
        "Marcos": ["Teste de carga", "Em andamento atrasada"],
    }


def test_nao_cobra_concluidas_canceladas_nem_as_que_vencem_hoje_ou_depois():
    _cenario()
    cobradas = {
        i.tarefa.descricao for g in _executar(simular=True).plano.grupos for i in g.itens
    }
    assert cobradas.isdisjoint({"Concluída", "Cancelada", "Vence hoje", "Futura"})


def test_tarefa_sem_prazo_data_nunca_e_cobrada():
    _salvar(_tarefa("Sem prazo_data", "Júlia", None, "em breve"))
    plano = _executar(simular=True).plano
    assert plano.grupos == [] and plano.sem_email == {}


def test_dias_de_atraso_e_payload_para_o_n8n(n8n):
    _cenario()
    with sqlite3.connect(database.DB_PATH) as conexao:
        conexao.execute(
            "UPDATE tarefas SET trello_url = 'https://trello.com/c/x1' WHERE descricao = ?",
            ("Script de migração",),
        )

    _executar()

    julia = next(c for c in n8n.payload["cobrancas"] if c["responsavel"] == "Júlia")
    primeira = julia["tarefas"][0]
    assert primeira["descricao"] == "Script de migração"
    assert primeira["prazo"] == "25/09/2026"
    assert primeira["prazo_original"] == "25/09"
    assert primeira["dias_atraso"] == 6
    assert primeira["reuniao"] == "Alinhamento de 16/09/2026 (reuniao.txt)"
    assert primeira["trello_url"] == "https://trello.com/c/x1"
    assert julia["tarefas"][1]["trello_url"] is None
    assert julia["total"] == 2
    assert n8n.chamadas[0]["url"] == followup.WEBHOOK_PADRAO
    assert n8n.chamadas[0]["timeout"] == followup.TIMEOUT_SEGUNDOS
    assert len(n8n.chamadas) == 1  # um POST para todos os responsáveis


def test_assunto_no_plural_e_no_singular(n8n, monkeypatch):
    _cenario()
    _executar(producao=True)
    assuntos = {c["responsavel"]: c["assunto"] for c in n8n.payload["cobrancas"]}
    assert assuntos["Júlia"] == "Tarefas vencidas: 2 pendências"
    _salvar(_tarefa("Uma só", "Marcos", "2026-09-01"), transcricao="Ana: a\nBia: b\n")
    monkeypatch.setenv("FOLLOWUP_INTERVALO_DIAS", "0")
    _executar(producao=True)
    marcos = next(c for c in n8n.payload["cobrancas"] if c["responsavel"] == "Marcos")
    assert marcos["total"] == 3 and marcos["assunto"].endswith("3 pendências")


# ── Responsáveis e e-mails ────────────────────────────────────────────────


def test_responsavel_sem_email_nao_recebe_e_aparece_no_aviso(n8n, ambiente, capsys):
    _cenario()

    assert main.comando_followup([]) == 0

    destinos = {c["responsavel"] for c in n8n.payload["cobrancas"]}
    assert destinos == {"Júlia", "Marcos"}
    saida = capsys.readouterr().out
    assert "Sem e-mail em config/responsaveis.json" in saida
    assert "Camila: 1 tarefa(s)" in saida and "(sem responsável): 1 tarefa(s)" in saida
    log = _log(ambiente)
    assert "AVISO sem_email=[" in log
    assert "Camila(1)" in log and "(sem responsável)(1)" in log


def test_nomes_comparados_sem_acento_e_caixa():
    responsaveis = followup.carregar_responsaveis(followup.ARQUIVO_RESPONSAVEIS)
    assert responsaveis[followup.chave_nome("Júlia")] == "julia.real@exemplo.com"
    assert responsaveis[followup.chave_nome("  MARCOS ")] == "marcos.real@exemplo.com"


def test_arquivo_de_responsaveis_ausente_ninguem_recebe(tmp_path, monkeypatch):
    monkeypatch.setattr(followup, "ARQUIVO_RESPONSAVEIS", tmp_path / "nao_existe.json")
    _cenario()
    plano = _executar(simular=True).plano
    assert plano.grupos == [] and plano.sem_email["Júlia"] == 2


def test_arquivo_de_responsaveis_invalido(n8n, capsys):
    followup.ARQUIVO_RESPONSAVEIS.write_text("{nao é json", encoding="utf-8")
    _cenario()
    assert main.comando_followup([]) == 2
    assert "responsaveis.json" in capsys.readouterr().err
    assert n8n.chamadas == []


def test_exemplo_versionado_e_ficticio():
    exemplo = json.loads((RAIZ / "config" / "responsaveis.exemplo.json").read_text("utf-8"))
    emails = [v for k, v in exemplo.items() if not k.startswith("_")]
    assert emails and all(e.endswith("@exemplo.com") for e in emails)


# ── Modo teste e produção ─────────────────────────────────────────────────


def test_modo_teste_redireciona_tudo_e_indica_o_destinatario_real(n8n):
    _cenario()

    relatorio = _executar()

    assert relatorio.plano.modo == followup.MODO_TESTE
    cobrancas = n8n.payload["cobrancas"]
    assert {c["email"] for c in cobrancas} == {EMAIL_TESTE}
    julia = next(c for c in cobrancas if c["responsavel"] == "Júlia")
    assert julia["destinatario_real"] == "julia.real@exemplo.com"
    assert "Júlia <julia.real@exemplo.com>" in julia["assunto"]
    assert julia["assunto"].startswith("[TESTE")


def test_modo_teste_nao_marca_as_tarefas_como_cobradas(n8n):
    _cenario()
    _executar()
    assert all(t.total_followups == 0 and t.ultimo_followup_em is None for t in listar_tarefas())


def test_sem_email_de_teste_exige_producao(n8n, monkeypatch, capsys):
    monkeypatch.delenv("FOLLOWUP_EMAIL_TESTE")
    _cenario()

    assert main.comando_followup([]) == 2

    assert n8n.chamadas == []
    erro = capsys.readouterr().err
    assert "FOLLOWUP_EMAIL_TESTE" in erro and "--producao" in erro


def test_producao_envia_aos_responsaveis_e_marca(n8n, monkeypatch, capsys):
    monkeypatch.setattr(database, "_agora", lambda: "x")  # não usado: o momento vem de hoje
    _cenario()

    assert main.comando_followup(["--producao"]) == 0

    emails = {c["responsavel"]: c["email"] for c in n8n.payload["cobrancas"]}
    assert emails == {"Júlia": "julia.real@exemplo.com", "Marcos": "marcos.real@exemplo.com"}
    assert all("destinatario_real" not in c for c in n8n.payload["cobrancas"])
    script = buscar_tarefa(_id("Script de migração"))
    assert script.total_followups == 1
    assert script.ultimo_followup_em.startswith("2026-10-01T")
    assert buscar_tarefa(_id("Avaliar XLSX")).total_followups == 0  # sem e-mail
    assert buscar_tarefa(_id("Futura")).total_followups == 0
    assert "4 tarefa(s) marcadas como cobradas" in capsys.readouterr().out


def test_producao_vence_o_email_de_teste(n8n):
    _cenario()
    _executar(producao=True)
    assert EMAIL_TESTE not in {c["email"] for c in n8n.payload["cobrancas"]}


# ── Anti-spam ─────────────────────────────────────────────────────────────


def _duas_vencidas():
    _salvar(
        _tarefa("Script de migração", "Júlia", "2026-09-25"),
        _tarefa("Teste de carga", "Marcos", "2026-09-21"),
    )


def test_nao_cobra_de_novo_dentro_do_intervalo(n8n):
    _duas_vencidas()
    _executar(producao=True)

    de_novo = followup.executar(hoje=date(2026, 10, 2), producao=True)  # 1 dia depois

    assert de_novo.plano.grupos == [] and de_novo.plano.cobradas_recentemente == 2
    assert len(n8n.chamadas) == 1


def test_tarefa_que_venceu_depois_e_cobrada_mesmo_com_outras_recentes(n8n):
    _cenario()  # "Vence hoje" ainda não está vencida em 01/10
    _executar(producao=True)

    de_novo = followup.executar(hoje=date(2026, 10, 2), producao=True)

    assert _descricoes(de_novo.plano) == {"Júlia": ["Vence hoje"]}
    assert de_novo.plano.cobradas_recentemente == 4


def test_cobra_de_novo_depois_do_intervalo(n8n):
    _duas_vencidas()
    _executar(producao=True)

    relatorio = followup.executar(hoje=date(2026, 10, 3), producao=True)  # 2 dias

    assert relatorio.plano.total_tarefas == 2
    assert buscar_tarefa(_id("Script de migração")).total_followups == 2


def test_intervalo_configuravel(n8n, monkeypatch):
    monkeypatch.setenv("FOLLOWUP_INTERVALO_DIAS", "5")
    _duas_vencidas()
    _executar(producao=True)
    assert followup.executar(hoje=date(2026, 10, 5), producao=True).plano.grupos == []
    assert followup.executar(hoje=date(2026, 10, 6), producao=True).plano.total_tarefas == 2


def test_intervalo_invalido(monkeypatch, capsys):
    monkeypatch.setenv("FOLLOWUP_INTERVALO_DIAS", "dois")
    assert main.comando_followup(["--simular"]) == 2
    assert "FOLLOWUP_INTERVALO_DIAS" in capsys.readouterr().err


# ── Falhas do n8n ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "falha",
    [requests.ConnectionError("recusada"), requests.Timeout("demorou"), _Resposta(500),
     _Resposta(404)],
    ids=["sem conexão", "timeout", "500", "404 (workflow não publicado)"],
)
def test_falha_no_n8n_nao_marca_como_cobrada(n8n, ambiente, capsys, falha):
    _cenario()
    n8n.resultado = falha

    assert main.comando_followup(["--producao"]) == 1

    assert all(t.total_followups == 0 for t in listar_tarefas())
    assert "Nenhuma tarefa foi marcada como cobrada" in capsys.readouterr().err
    log = _log(ambiente)
    assert "nao_enviado" in log and "ERRO" in log
    # Sem marcar, a próxima execução cobra de novo.
    n8n.resultado = _Resposta(200)
    assert main.comando_followup(["--producao"]) == 0
    assert buscar_tarefa(_id("Script de migração")).total_followups == 1


# ── --simular, --hoje e log ───────────────────────────────────────────────


def test_simular_nao_chama_o_n8n_nem_grava_nada(n8n, ambiente, capsys):
    _cenario()
    with sqlite3.connect(database.DB_PATH) as conexao:
        antes = list(conexao.iterdump())

    assert main.comando_followup(["--simular", "--producao"]) == 0

    assert n8n.chamadas == []
    with sqlite3.connect(database.DB_PATH) as conexao:
        assert list(conexao.iterdump()) == antes
    assert not (ambiente / "data" / "followup.log").exists()
    saida = capsys.readouterr().out
    assert "simulação" in saida and "Script de migração" in saida


def test_simular_funciona_sem_modo_definido(n8n, monkeypatch, capsys):
    monkeypatch.delenv("FOLLOWUP_EMAIL_TESTE")
    _cenario()
    assert main.comando_followup(["--simular"]) == 0
    assert "indefinido" in capsys.readouterr().out


def test_opcao_hoje(n8n, capsys):
    _cenario()
    assert main.comando_followup(["--simular", "--hoje", "2026-09-22"]) == 0
    saida = capsys.readouterr().out
    assert "Hoje: 22/09/2026" in saida
    assert "Teste de carga" in saida and "Script de migração" not in saida


def test_opcao_hoje_invalida():
    with pytest.raises(SystemExit) as saida:
        main.comando_followup(["--hoje", "01/10/2026"])
    assert saida.value.code == 2


@pytest.mark.parametrize("opcoes", [[], ["--producao"], ["--simular"]])
def test_emails_mascarados_no_log_e_na_saida(n8n, ambiente, capsys, opcoes):
    _cenario()

    main.comando_followup(opcoes)

    saida = capsys.readouterr()
    textos = [saida.out, saida.err, _log(ambiente)]
    for email in [*EMAILS.values(), EMAIL_TESTE]:
        for texto in textos:
            assert email not in texto
    if "--simular" not in opcoes:
        log = _log(ambiente)
        assert "j***@exemplo.com" in log or "c***@exemplo.com" in log


def test_mascarar_email():
    assert followup.mascarar_email("fulano@exemplo.com") == "f***@exemplo.com"
    assert followup.mascarar_email("sem-arroba") == "***"
    assert followup.mascarar_email(None) == "***"


def test_execucao_sem_nada_a_cobrar_vai_para_o_log(n8n, ambiente):
    _salvar(_tarefa("Futura", "Júlia", "2026-12-01"))
    relatorio = _executar()
    assert not relatorio.enviado and n8n.chamadas == []
    assert "responsaveis=0" in _log(ambiente)


# ── Migração ──────────────────────────────────────────────────────────────


def _banco_da_etapa_3(ambiente):
    _salvar(_tarefa("Script de migração", "Júlia", "2026-09-25"))
    atualizar_status(_id("Script de migração"), "em_andamento")
    with sqlite3.connect(database.DB_PATH) as conexao:
        conexao.execute("ALTER TABLE tarefas DROP COLUMN total_followups")
        conexao.execute("ALTER TABLE tarefas DROP COLUMN ultimo_followup_em")


def _colunas():
    with sqlite3.connect(database.DB_PATH) as conexao:
        return {linha[1] for linha in conexao.execute("PRAGMA table_info(tarefas)")}


def test_migracao_acrescenta_as_colunas_com_backup(ambiente):
    _banco_da_etapa_3(ambiente)
    with sqlite3.connect(database.DB_PATH) as conexao:
        antes = list(conexao.iterdump())
    assert "total_followups" not in _colunas()

    database.inicializar_banco()

    assert {"ultimo_followup_em", "total_followups"} <= _colunas()
    tarefa = buscar_tarefa(_id("Script de migração"))
    assert (tarefa.total_followups, tarefa.ultimo_followup_em) == (0, None)
    assert tarefa.status.value == "em_andamento"
    (backup,) = (ambiente / "data" / "backups").glob("*_antes_migracao.db")
    with sqlite3.connect(backup) as conexao:
        assert list(conexao.iterdump()) == antes


def test_migracao_falha_no_meio_desfaz_tudo(ambiente, monkeypatch):
    _banco_da_etapa_3(ambiente)

    def quebra(conexao):
        raise sqlite3.OperationalError("disco cheio")

    monkeypatch.setattr(database, "_migrar_tarefas", quebra)
    with pytest.raises(sqlite3.OperationalError):
        database.inicializar_banco()
    assert "total_followups" not in _colunas()


def test_colunas_do_followup_nao_sao_vinculo_externo():
    """Senão total_followups=0 protegeria toda tarefa na reanálise e no deduplicar."""
    database.inicializar_banco()
    with sqlite3.connect(database.DB_PATH) as conexao:
        conexao.row_factory = sqlite3.Row
        externas = database.colunas_externas(conexao)
    assert "total_followups" not in externas and "ultimo_followup_em" not in externas


def test_tarefa_cobrada_some_na_reanalise_se_pendente_e_sem_vinculo(n8n):
    _salvar(_tarefa("Script de migração", "Júlia", "2026-09-25"))
    _executar(producao=True)

    _salvar(_tarefa("Outra coisa", "Marcos"))  # a reanálise não traz mais o script

    assert [t.descricao for t in listar_tarefas()] == ["Outra coisa"]


# ── Arquivos de apoio ─────────────────────────────────────────────────────


def test_workflow_do_n8n_e_importavel():
    workflow = json.loads((RAIZ / "n8n" / "workflow_followup.json").read_text("utf-8"))
    nos = {no["name"]: no for no in workflow["nodes"]}
    assert nos["Webhook"]["parameters"] == {"httpMethod": "POST", "path": "followup", "options": {}}
    assert nos["Split por responsável"]["parameters"]["fieldToSplitOut"] == "body.cobrancas"
    email = nos["Send an Email"]["parameters"]
    assert email["toEmail"] == "={{ $json.email }}" and email["subject"] == "={{ $json.assunto }}"
    codigo = nos["Montar e-mail"]["parameters"]["jsCode"]
    assert "NovaSec IA" in codigo and "Enviado automaticamente pelo AgenteHT" in codigo
    ordem = ["Webhook", "Split por responsável", "Montar e-mail", "Send an Email"]
    for de, para in zip(ordem, ordem[1:]):
        assert workflow["connections"][de]["main"][0][0]["node"] == para


def test_arquivo_real_de_responsaveis_fica_fora_do_git():
    regras = (RAIZ / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "config/responsaveis.json" in regras
