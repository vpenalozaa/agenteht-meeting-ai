"""Modo demonstração: banco fictício idempotente, bloqueio de chamadas
externas e os comandos `demo` e `interface` da CLI."""

import json
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import httpx
import pytest
import requests

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import auditoria  # noqa: E402
import database  # noqa: E402
import demo  # noqa: E402
import followup  # noqa: E402
import main  # noqa: E402
import privacidade  # noqa: E402
import servicos  # noqa: E402
import trello  # noqa: E402
from models import StatusTarefa  # noqa: E402


@pytest.fixture
def banco_demo(tmp_path):
    return tmp_path / "demo" / "demo.db"


def _conteudo(banco: Path):
    with closing(sqlite3.connect(banco)) as conexao:
        atas = conexao.execute(
            "SELECT tipo_reuniao, resumo, status_revisao, motivo_rejeicao FROM reunioes ORDER BY id"
        ).fetchall()
        tarefas = conexao.execute(
            "SELECT descricao, responsavel, prazo_data, status, trello_card_id, trello_url "
            "FROM tarefas ORDER BY id"
        ).fetchall()
    return atas, tarefas


# ── Geração ───────────────────────────────────────────────────────────────


def test_gera_dados_variados(banco_demo):
    resumo = demo.gerar(banco_demo)

    assert resumo.atas == {"aprovada": 3, "rascunho": 2, "rejeitada": 1}
    assert sum(resumo.tarefas.values()) == 25
    assert set(resumo.tarefas) == {s.value for s in StatusTarefa}
    assert resumo.vencidas >= 5 and resumo.cartoes >= 5
    assert resumo.auditoria_integra and resumo.eventos_auditoria > 10

    atas, tarefas = _conteudo(banco_demo)
    assert all(url is None or url.startswith("https://trello.com/c/exemplo") for *_, url in tarefas)
    with closing(sqlite3.connect(banco_demo)) as conexao:
        severidades = {json.loads(r)[0].get("severidade") for (r,) in conexao.execute(
            "SELECT riscos FROM reunioes WHERE riscos != '[]'")}
    assert {"Alta", "Média"} <= severidades
    assert any(motivo for *_, motivo in atas)  # a rejeitada tem motivo


def test_gerar_duas_vezes_da_o_mesmo_conteudo(banco_demo):
    demo.gerar(banco_demo)
    primeiro = _conteudo(banco_demo)

    resumo = demo.gerar(banco_demo)

    assert _conteudo(banco_demo) == primeiro
    assert resumo.auditoria_integra


def test_responsaveis_da_demo_sao_ficticios(banco_demo):
    demo.gerar(banco_demo)
    dados = json.loads((banco_demo.parent / "responsaveis.json").read_text(encoding="utf-8"))
    emails = [v for k, v in dados.items() if not k.startswith("_")]
    assert emails and all(e.endswith("@exemplo.com") for e in emails)


def test_nao_gera_sobre_o_banco_real():
    with pytest.raises(ValueError, match="banco real"):
        demo.gerar(RAIZ / "data" / "agenteht.db")


def test_gerar_nao_muda_o_banco_configurado(banco_demo):
    antes = database.DB_PATH
    demo.gerar(banco_demo)
    assert database.DB_PATH == antes and not antes.exists()


# ── Ativação e bloqueio ───────────────────────────────────────────────────


def test_ativar_usa_copia_temporaria_do_modelo_e_desativar_desfaz(banco_demo):
    # Etapa 7: o banco-modelo só é copiado; tudo aponta para uma pasta temporária.
    demo.gerar(banco_demo)
    antes = (database.DB_PATH, privacidade.PASTA_SAIDA, followup.ARQUIVO_RESPONSAVEIS)

    processo = demo.ativar(banco_demo)

    pasta = processo.parent.parent
    assert database.DB_PATH == processo != banco_demo
    assert processo.read_bytes() == banco_demo.read_bytes()
    assert privacidade.PASTA_SAIDA == pasta / "output"
    assert followup.ARQUIVO_RESPONSAVEIS == pasta / "responsaveis.json"
    assert servicos.modo_demo() and demo.ativado()

    demo.desativar()

    assert (database.DB_PATH, privacidade.PASTA_SAIDA, followup.ARQUIVO_RESPONSAVEIS) == antes
    assert not demo.ativado() and not servicos.modo_demo()
    assert not pasta.exists()  # a pasta temporária é apagada


def test_variavel_liga_a_demo(monkeypatch):
    monkeypatch.setenv("AGENTEHT_DEMO", "1")
    assert demo.demo_ligado() and servicos.modo_demo()


@pytest.mark.parametrize(
    "chamada",
    [
        lambda: requests.get("https://api.trello.com/1/members/me"),
        lambda: requests.post("http://127.0.0.1:5678/webhook/nova-ata", json={}),
        lambda: httpx.Client().get("https://generativelanguage.googleapis.com/"),
    ],
)
def test_demo_bloqueia_chamadas_http(banco_demo, chamada):
    demo.ativar(banco_demo)
    with pytest.raises(demo.ChamadaExternaBloqueada):
        chamada()


def test_trello_vira_erro_tratado_na_demo(banco_demo, monkeypatch):
    monkeypatch.setenv("TRELLO_API_KEY", "chave-ficticia")
    monkeypatch.setenv("TRELLO_TOKEN", "token-ficticio")
    demo.ativar(banco_demo)
    with pytest.raises(trello.TrelloError):
        trello.listar_quadros()


def _demo_ativa(banco_demo):
    demo.gerar(banco_demo)
    demo.ativar(banco_demo)


def _rascunho() -> int:
    return servicos.listar_atas("rascunho")[0].id


def test_aprovar_na_demo_e_simulado(banco_demo, monkeypatch):
    _demo_ativa(banco_demo)
    monkeypatch.setattr(requests, "post", lambda *a, **k: pytest.fail("n8n não pode ser chamado"))

    resultado = servicos.aprovar_ata(_rascunho(), "Revisora", trello_ligado=True)

    assert resultado.registro.status_revisao == "aprovada"
    assert resultado.email.simulado and resultado.html.simulado and resultado.trello.simulado
    assert "seriam criados" in resultado.trello.mensagem
    assert not privacidade.PASTA_SAIDA.exists()  # nenhum HTML gravado


def test_status_e_rejeicao_com_cartao_sao_simulados(banco_demo):
    _demo_ativa(banco_demo)
    com_cartao = next(t for t in servicos.listar_tarefas() if t.trello_card_id)

    resultado = servicos.mudar_status_tarefa(com_cartao.id, "concluida")

    assert resultado.trello.simulado and "simulação" in resultado.trello.mensagem
    aprovada = next(a for a in servicos.listar_atas("aprovada") if any(
        t.trello_card_id and t.status in (StatusTarefa.PENDENTE, StatusTarefa.EM_ANDAMENTO)
        for t in servicos.ver_ata(a.id).tarefas))
    rejeicao = servicos.rejeitar_ata(aprovada.id, "Teste fictício", "Revisora")
    assert rejeicao.simulado and rejeicao.cartoes_arquivados == 0 and rejeicao.canceladas >= 1


def test_excluir_fica_indisponivel_na_demo(banco_demo):
    # Etapa 7: exclusão bloqueada no nível do código (antes era simulada).
    _demo_ativa(banco_demo)
    aprovada = servicos.listar_atas("aprovada")[0]

    with pytest.raises(servicos.OperacaoBloqueadaError, match="indisponível na demonstração"):
        servicos.excluir_ata(aprovada.id, aprovada.id)

    assert database.buscar_ata(aprovada.id).id == aprovada.id


def test_nova_analise_bloqueada_na_demo(banco_demo):
    _demo_ativa(banco_demo)
    with pytest.raises(servicos.OperacaoBloqueadaError):
        servicos.analisar_arquivo("reuniao.txt", b"Ana: oi\nBia: ola")


def test_followup_simulado_da_demo_mascara_os_emails(banco_demo):
    _demo_ativa(banco_demo)
    simulacao = servicos.simular_followup()
    assert simulacao.cobrancas
    assert all("***@exemplo.com" in c.destino for c in simulacao.cobrancas)
    assert "Carlos Eduardo Lima" in simulacao.sem_email
    assert simulacao.cobradas_recentemente == 1


def test_configuracao_mostra_o_modo_demo(banco_demo):
    _demo_ativa(banco_demo)
    estado = {i.nome: i.valor for i in servicos.configuracao_segura()}
    # Etapa 7: na demo, só o estado "demo" e descrições gerais.
    assert estado["Modo de execução"] == "demo"


# ── CLI ───────────────────────────────────────────────────────────────────


def test_comando_demo(banco_demo, capsys):
    assert main.comando_demo(["--caminho", str(banco_demo)]) == 0
    saida = capsys.readouterr().out
    assert "dados fictícios" in saida and "3 aprovada" in saida and "cadeia íntegra" in saida
    assert banco_demo.is_file()


def test_comando_demo_recusa_o_banco_real(capsys):
    assert main.comando_demo(["--caminho", str(RAIZ / "data" / "agenteht.db")]) == 1
    assert "banco real" in capsys.readouterr().err


def test_comando_interface_abre_so_em_127_0_0_1_sem_telemetria(monkeypatch, banco_demo, capsys):
    chamadas = []
    monkeypatch.setattr(main.subprocess, "call", lambda cmd, cwd=None, env=None: chamadas.append((cmd, env)) or 0)
    monkeypatch.setenv("AGENTEHT_DEMO_DB", str(banco_demo))

    assert main.comando_interface(["--demo", "--porta", "8600"]) == 0

    [(comando, ambiente)] = chamadas
    assert comando[1:4] == ["-m", "streamlit", "run"] and comando[4].endswith("app.py")
    opcoes = dict(zip(comando[5::2], comando[6::2]))
    assert opcoes["--server.address"] == "127.0.0.1"
    assert opcoes["--browser.gatherUsageStats"] == "false"
    assert opcoes["--server.port"] == "8600"
    assert ambiente["AGENTEHT_DEMO"] == "1"
    assert banco_demo.is_file()  # gerado antes de abrir
    assert "http://127.0.0.1:8600" in capsys.readouterr().out


def test_comando_interface_sem_demo_nao_liga_a_demo(monkeypatch):
    chamadas = []
    monkeypatch.setattr(main.subprocess, "call", lambda cmd, cwd=None, env=None: chamadas.append(env) or 0)
    main.comando_interface([])
    assert "AGENTEHT_DEMO" not in chamadas[0]


def test_main_despacha_demo_e_interface(monkeypatch, banco_demo):
    monkeypatch.setattr(main.subprocess, "call", lambda *a, **k: 0)
    monkeypatch.setattr(sys, "argv", ["main.py", "demo", "--caminho", str(banco_demo)])
    assert main.main() == 0
    monkeypatch.setattr(sys, "argv", ["main.py", "interface"])
    assert main.main() == 0


def test_auditoria_da_demo_nao_tem_conteudo(banco_demo):
    demo.gerar(banco_demo)
    with closing(sqlite3.connect(banco_demo)) as conexao:
        bruto = " ".join(r[0] for r in conexao.execute("SELECT detalhes FROM auditoria"))
        assert auditoria.verificar_conexao(conexao).integra
    for trecho in ("Implementar a tela", "Cliente Fictício Alfa"):
        assert trecho not in bruto
    # E-mails só mascarados ("m***@exemplo.com"), nunca completos (etapa 6c:
    # os destinatários da demo entram mascarados na auditoria).
    assert "***@exemplo.com" in bruto
    assert not re.search(r"[\w.+-]{2,}@exemplo\.com", bruto.replace("***@", "@@@"))


def test_banco_em_uso_da_mensagem_clara(banco_demo, monkeypatch):
    demo.gerar(banco_demo)
    original = Path.unlink

    def em_uso(self, *args, **kwargs):
        if self == banco_demo:
            raise PermissionError("em uso")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", em_uso)
    with pytest.raises(PermissionError, match="feche a interface"):
        demo.gerar(banco_demo)


def test_script_gerar_dados_demo(banco_demo, monkeypatch, capsys):
    import runpy

    monkeypatch.setattr(sys, "argv", ["gerar_dados_demo.py", str(banco_demo)])
    with pytest.raises(SystemExit) as saida:
        runpy.run_path(str(RAIZ / "scripts" / "gerar_dados_demo.py"), run_name="__main__")
    assert saida.value.code == 0 and banco_demo.is_file()
    assert "cadeia íntegra" in capsys.readouterr().out


@pytest.mark.parametrize("argumentos", [[], ["--demo"], ["--porta", "8600"], ["--demo", "--porta", "8600"]])
def test_comando_local_sempre_passa_127_0_0_1(argumentos, monkeypatch, banco_demo):
    # O config.toml não fixa mais o endereço: a linha de comando é a única trava local.
    chamadas = []
    monkeypatch.setattr(main.subprocess, "call", lambda cmd, cwd=None, env=None: chamadas.append(cmd) or 0)
    monkeypatch.setenv("AGENTEHT_DEMO_DB", str(banco_demo))

    assert main.comando_interface(argumentos) == 0

    [comando] = chamadas
    assert comando.count("--server.address") == 1
    assert comando[comando.index("--server.address") + 1] == "127.0.0.1"
    assert comando[comando.index("--browser.gatherUsageStats") + 1] == "false"
    porta = "8600" if "--porta" in argumentos else "8501"
    assert comando[comando.index("--server.port") + 1] == porta


def test_config_do_streamlit_nao_fixa_o_endereco_do_servidor():
    import tomllib

    config = tomllib.loads((RAIZ / ".streamlit" / "config.toml").read_text(encoding="utf-8"))
    assert "address" not in config["server"]  # a nuvem controla o endereço
    assert "server.address" not in config


def test_config_do_streamlit_sem_telemetria_e_com_temas():
    import tomllib

    config = tomllib.loads((RAIZ / ".streamlit" / "config.toml").read_text(encoding="utf-8"))
    assert config["browser"]["gatherUsageStats"] is False
    # Etapa 6b: tema escuro azul-noite e claro coerente, fontes servidas pelo app.
    assert config["theme"]["dark"]["primaryColor"] == "#3B82F6"
    assert config["theme"]["light"]["primaryColor"] == "#2563EB"
    assert config["server"]["enableStaticServing"] is True
