"""Etapa 7: travas da demo pública e varredura de segredos.

Cada teste aqui corresponde a uma trava; os "mutation checks" do relatório
enfraquecem a trava e confirmam que o teste correspondente falha.
"""

import hashlib
import importlib.util
import os
import re
import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path

import httpx
import pytest
import requests
from streamlit.testing.v1 import AppTest
from streamlit.testing.v1.local_script_runner import LocalScriptRunner

from tests.navegacao import ir, paginas as paginas_do_menu

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import agent  # noqa: E402
import ambiente  # noqa: E402
import anonimizacao  # noqa: E402
import database  # noqa: E402
import demo  # noqa: E402
import exportar_html  # noqa: E402
import followup  # noqa: E402
import notificacao  # noqa: E402
import privacidade  # noqa: E402
import revisao  # noqa: E402
import servicos  # noqa: E402
import trello  # noqa: E402

ENTRADA = str(RAIZ / "streamlit_app.py")
APP = str(RAIZ / "src" / "interface" / "app.py")
MODELO = RAIZ / "data" / "demo" / "demo.db"
TEMPO = 180
CHAVE_FALSA = "chave-gemini-do-env-ficticia"


def _carregar_script():
    spec = importlib.util.spec_from_file_location("verificar_segredos", RAIZ / "scripts" / "verificar_segredos.py")
    modulo = importlib.util.module_from_spec(spec)
    sys.modules["verificar_segredos"] = modulo
    spec.loader.exec_module(modulo)
    return modulo


verificar = _carregar_script()


def _hash(caminho: Path) -> str:
    return hashlib.sha256(caminho.read_bytes()).hexdigest()


@pytest.fixture
def env_falso(tmp_path, monkeypatch):
    """Um .env com chaves fictícias no lugar do real (o real nunca é lido)."""
    arquivo = tmp_path / ".env"
    arquivo.write_text(f"GEMINI_API_KEY={CHAVE_FALSA}\nTRELLO_TOKEN=token-do-env-ficticio\n"
                       "AGENTEHT_EMAIL_TESTE=teste@exemplo.com\n", encoding="utf-8")
    monkeypatch.setattr(ambiente, "ARQUIVO_ENV", arquivo)
    for nome in ("GEMINI_API_KEY", "TRELLO_TOKEN", "AGENTEHT_EMAIL_TESTE"):
        monkeypatch.delenv(nome, raising=False)
    return arquivo


@pytest.fixture
def modelo_demo(tmp_path, monkeypatch):
    banco = tmp_path / "modelo" / "demo.db"
    demo.gerar(banco)
    monkeypatch.setenv(demo.VAR_DEMO_DB, str(banco))
    return banco


# ── 1. A demo não carrega o .env ──────────────────────────────────────────


def test_fora_da_demo_o_env_e_lido(env_falso, monkeypatch):
    # Controle: sem a trava, o mesmo .env falso é lido.
    assert ambiente.carregar_env()
    assert os.environ["GEMINI_API_KEY"] == CHAVE_FALSA
    monkeypatch.delenv("GEMINI_API_KEY")
    monkeypatch.delenv("TRELLO_TOKEN")
    monkeypatch.delenv("AGENTEHT_EMAIL_TESTE")


def test_demo_nao_carrega_o_env(env_falso, modelo_demo):
    demo.ativar()
    # Todos os pontos que liam o .env passam por ambiente.carregar_env.
    assert not ambiente.carregar_env()
    servicos.configuracao_segura()
    notificacao.carregar_config()
    revisao.revisao_ligada()
    anonimizacao.anonimizacao_ligada()
    trello.carregar_config(exigir_credenciais=False)
    followup.carregar_config()
    privacidade.carregar_config()
    for nome in ("GEMINI_API_KEY", "TRELLO_TOKEN", "AGENTEHT_EMAIL_TESTE"):
        assert nome not in os.environ


def test_demo_tira_as_chaves_do_ambiente(monkeypatch, modelo_demo):
    monkeypatch.setenv("GEMINI_API_KEY", "chave-ficticia-no-ambiente")
    monkeypatch.setenv("TRELLO_TOKEN", "token-ficticio-no-ambiente")
    demo.ativar()
    assert "GEMINI_API_KEY" not in os.environ and "TRELLO_TOKEN" not in os.environ


def test_so_o_modulo_ambiente_importa_o_dotenv():
    for arquivo in (RAIZ / "src").rglob("*.py"):
        if arquivo.name != "ambiente.py":
            assert "dotenv" not in arquivo.read_text(encoding="utf-8"), arquivo.name


def test_variavel_da_demo_nao_e_lida_do_env(env_falso, monkeypatch):
    env_falso.write_text("AGENTEHT_DEMO=1\n", encoding="utf-8")
    monkeypatch.delenv("AGENTEHT_DEMO", raising=False)
    assert not demo.demo_ligado()


# ── 2. A demo não permite upload nem análise ──────────────────────────────


def test_demo_nao_tem_upload_nem_destinatarios(modelo_demo):
    at = AppTest.from_file(ENTRADA, default_timeout=TEMPO).run()  # tela inicial: Nova ata
    assert not at.exception
    assert [t.value for t in at.title][0] == "Nova ata"
    assert not at.get("file_uploader")
    assert not any(t.label == "Enviar a ata para" for t in at.text_area)
    assert not any(b.label == "Gerar ata" for b in at.button)
    assert any(b.label == "🧪 Usar reunião de exemplo" for b in at.button)
    for pagina in paginas_do_menu(at):  # e nenhuma outra tela tem upload
        ir(at, pagina)
        assert not at.exception and not at.get("file_uploader"), pagina


@pytest.mark.parametrize("chamada", [
    lambda: servicos.analisar_arquivo("reuniao.txt", b"Ana: oi\nBia: ola"),
    lambda: servicos.excluir_ata(1, 1),
    lambda: servicos.simular_limpeza(),
    lambda: servicos.definir_destinatarios(1, "a@exemplo.com"),
])
def test_servicos_bloqueados_na_demo(modelo_demo, chamada):
    demo.ativar()
    with pytest.raises(servicos.OperacaoBloqueadaError, match="indisponível na demonstração"):
        chamada()


@pytest.mark.parametrize("chamada", [
    lambda: agent.analisar_reuniao("Ana: oi\nBia: ola"),
    lambda: agent.carregar_api_key(),
    lambda: exportar_html.salvar_html(demo.ata_de_exemplo(), "x.txt", privacidade.PASTA_SAIDA),
    lambda: privacidade.excluir_ata(1, confirmar=True),
    lambda: privacidade.limpar_dados(aplicar=True),
    lambda: notificacao.avisar_ata("x.html", 1, plano=notificacao.planejar_envio(
        ["a@exemplo.com"], demo.ata_de_exemplo(), producao=True)),
])
def test_travas_no_nivel_do_codigo(modelo_demo, chamada):
    # Mesmo chamando o módulo direto (sem a interface nem os serviços).
    demo.ativar()
    with pytest.raises(ambiente.IndisponivelNaDemo, match="indisponível na demonstração"):
        chamada()


def test_trello_indisponivel_na_demo(modelo_demo, monkeypatch):
    demo.ativar()
    monkeypatch.setenv("TRELLO_API_KEY", "chave-ficticia")
    monkeypatch.setenv("TRELLO_TOKEN", "token-ficticio")
    with pytest.raises(trello.TrelloError, match="indisponível na demonstração"):
        trello.listar_quadros()


def test_followup_real_bloqueado_na_demo(modelo_demo, monkeypatch):
    demo.ativar()
    monkeypatch.setenv("FOLLOWUP_EMAIL_TESTE", "teste@exemplo.com")
    with pytest.raises(ambiente.IndisponivelNaDemo):
        followup.executar(simular=False)


# ── 3. A demo não chama a rede ────────────────────────────────────────────


@pytest.mark.parametrize("chamada", [
    lambda: requests.get("https://api.trello.com/1/members/me"),
    lambda: requests.post("http://127.0.0.1:5678/webhook/nova-ata", json={}),
    lambda: httpx.Client().get("https://generativelanguage.googleapis.com/"),
])
def test_demo_bloqueia_a_rede(modelo_demo, chamada):
    demo.ativar()
    with pytest.raises(demo.ChamadaExternaBloqueada):
        chamada()


def test_acoes_da_demo_nao_tentam_a_rede(modelo_demo, monkeypatch):
    demo.ativar()
    tentativas = []
    monkeypatch.setattr(requests.Session, "request", lambda *a, **k: tentativas.append(a))
    monkeypatch.setattr(httpx.Client, "send", lambda *a, **k: tentativas.append(a))
    rascunho = servicos.listar_atas("rascunho")[0]
    servicos.aprovar_ata(rascunho.id, trello_ligado=True)
    servicos.reenviar_email(rascunho.id)
    tarefa = next(t for t in servicos.listar_tarefas() if t.trello_card_id)
    servicos.mudar_status_tarefa(tarefa.id, "concluida")
    servicos.rejeitar_ata(servicos.listar_atas("rascunho")[0].id, "Teste fictício")
    servicos.simular_followup()
    assert tentativas == []


# ── 4. Nada grava em output/ nem persiste entre sessões ───────────────────


def test_demo_nao_grava_html_nem_toca_no_modelo(modelo_demo):
    antes = _hash(modelo_demo)
    demo.ativar()
    rascunho = servicos.listar_atas("rascunho")[0]
    resultado = servicos.aprovar_ata(rascunho.id)
    assert resultado.html.simulado and "indisponível na demonstração" in resultado.html.mensagem
    assert not privacidade.PASTA_SAIDA.exists()
    assert not (RAIZ / "output").exists() or not any(
        p.stat().st_mtime > modelo_demo.stat().st_mtime for p in (RAIZ / "output").glob("*"))
    assert _hash(modelo_demo) == antes


def test_sessoes_nao_compartilham_alteracoes(modelo_demo):
    antes = _hash(modelo_demo)
    demo.ativar()
    a, b = demo.banco_da_sessao("visitante-a"), demo.banco_da_sessao("visitante-b")
    assert a != b and modelo_demo not in (a, b)

    rascunho = servicos.listar_atas("rascunho")[0].id
    database.definir_resolvedor(lambda: a)
    servicos.aprovar_ata(rascunho)
    assert database.buscar_ata(rascunho).status_revisao == "aprovada"

    database.definir_resolvedor(lambda: b)
    assert database.buscar_ata(rascunho).status_revisao == "rascunho"
    # Novo visitante: cópia nova, a partir do modelo intacto.
    database.definir_resolvedor(lambda: demo.banco_da_sessao("visitante-c"))
    assert database.buscar_ata(rascunho).status_revisao == "rascunho"
    assert _hash(modelo_demo) == antes


def test_sessoes_paradas_sao_apagadas(modelo_demo, monkeypatch):
    demo.ativar()
    antiga = demo.banco_da_sessao("visitante-antigo")
    monkeypatch.setattr(demo, "SESSAO_INATIVA_SEGUNDOS", -1)
    demo.banco_da_sessao("visitante-novo")
    assert not antiga.exists() and "visitante-antigo" not in demo.sessoes()


def test_duas_sessoes_da_interface_nao_se_misturam(modelo_demo, monkeypatch):
    # O AppTest usa sempre o mesmo session_id; aqui cada visitante tem o seu.
    visitante = {"id": "visitante-1"}
    original = LocalScriptRunner.__init__

    def com_id_proprio(self, *args, **kwargs):
        original(self, *args, **kwargs)
        self._session_id = visitante["id"]

    monkeypatch.setattr(LocalScriptRunner, "__init__", com_id_proprio)
    antes = _hash(modelo_demo)
    primeira = AppTest.from_file(ENTRADA, default_timeout=TEMPO).run()
    rascunho = servicos.listar_atas("rascunho")[0].id  # do modelo (cópia do processo)
    ir(primeira, "📚 Minhas atas")
    next(s for s in primeira.selectbox if s.label == "Abrir a ata").set_value(rascunho).run()
    next(b for b in primeira.button if b.label == "✅ Aprovar ata").click().run()
    assert not primeira.exception
    assert f"Ata #{rascunho} aprovada" in "\n".join(str(e.value) for e in primeira.success)

    visitante["id"] = "visitante-2"
    segunda = AppTest.from_file(ENTRADA, default_timeout=TEMPO).run()
    ir(segunda, "📚 Minhas atas")
    next(s for s in segunda.selectbox if s.label == "Abrir a ata").set_value(rascunho).run()
    assert any(b.label == "✅ Aprovar ata" for b in segunda.button)  # ainda rascunho para o 2º visitante
    assert len(demo.sessoes()) == 2
    assert _hash(modelo_demo) == antes


# ── 5. A demo pública: entrada, banner, configuração e .env ausente ───────


def test_entrada_trava_a_demo_sem_variavel_e_mostra_o_banner(modelo_demo, monkeypatch):
    monkeypatch.delenv("AGENTEHT_DEMO", raising=False)
    at = AppTest.from_file(ENTRADA, default_timeout=TEMPO).run()
    paginas = paginas_do_menu(at)
    assert len(paginas) == 6
    for pagina in paginas:
        ir(at, pagina)
        assert not at.exception, [e.value for e in at.exception]
        textos = "\n".join(str(m.value) for m in at.markdown)
        assert demo.FAIXA in textos, pagina
    assert ambiente.demo_travado() and demo.ativado()


def _textos_e_rotulos(at) -> str:
    partes = []
    for colecao in (at.title, at.subheader, at.markdown, at.caption, at.info, at.success,
                    at.warning, at.error, at.code, at.metric):
        partes += [str(getattr(e, "value", "")) for e in colecao]
    for tabela in at.dataframe:
        partes.append(tabela.value.to_csv())
    for colecao in (at.button, at.checkbox, at.text_input, at.text_area, at.selectbox, at.metric):
        for e in colecao:
            partes += [str(getattr(e, "label", "")), str(getattr(e, "help", "") or "")]
    return "\n".join(partes)


def test_demo_nao_mostra_caminhos_nem_variaveis(modelo_demo, monkeypatch):
    at = AppTest.from_file(ENTRADA, default_timeout=TEMPO).run()
    ir(at, "📚 Minhas atas")  # cria a cópia do banco da sessão (o caminho dela também é proibido)
    assert demo.sessoes()
    nomes_env = [linha.split("=")[0] for linha in (RAIZ / ".env.example").read_text(encoding="utf-8").splitlines()
                 if "=" in linha and not linha.startswith("#")]
    proibidos = [*nomes_env, ".env", str(RAIZ), RAIZ.as_posix(), "data/agenteht.db",
                 str(Path(demo.sessoes() and next(iter(demo.sessoes().values())) or "x").parent)]
    for pagina in paginas_do_menu(at):
        ir(at, pagina)
        if pagina.endswith("Minhas atas"):
            # Abre um rascunho (tem as caixas de aprovação e envio).
            rascunho = servicos.listar_atas("rascunho")[0].id
            next(s for s in at.selectbox if s.label == "Abrir a ata").set_value(rascunho).run()
        textos = _textos_e_rotulos(at)
        for proibido in proibidos:
            assert proibido not in textos, (pagina, proibido)


def test_demo_funciona_sem_env_e_sem_chaves(tmp_path):
    """Processo novo, sem .env nem variáveis de chave e sem os pacotes do agente
    (openai-agents, google-genai, python-docx, imageio-ffmpeg): a demo abre todas
    as páginas só com o requirements.txt. O modelo versionado não muda."""
    script = textwrap.dedent(f"""
        import importlib.abc, sys
        BLOQUEADOS = ("agents", "openai", "google.genai", "docx", "imageio_ffmpeg", "playwright")
        class Bloqueio(importlib.abc.MetaPathFinder):
            def find_spec(self, nome, caminho=None, alvo=None):
                if any(nome == b or nome.startswith(b + ".") for b in BLOQUEADOS):
                    raise ImportError("fora do requirements.txt: " + nome)
        sys.meta_path.insert(0, Bloqueio())
        sys.path.insert(0, {str(RAIZ / "src")!r})
        import ambiente
        ambiente.ARQUIVO_ENV = ambiente.Path({str(tmp_path / "nao_existe.env")!r})
        from streamlit.testing.v1 import AppTest
        at = AppTest.from_file({ENTRADA!r}, default_timeout=180).run()
        paginas = [op for menu in at.sidebar.radio for op in menu.options]
        for pagina in paginas:
            next(m for m in at.sidebar.radio if pagina in m.options).set_value(pagina).run()
            assert not at.exception, (pagina, [e.value for e in at.exception])
        import os
        assert not any(v in os.environ for v in ambiente.VARIAVEIS_SENSIVEIS)
        print("DEMO_OK", len(paginas))
    """)
    ambiente_limpo = {k: v for k, v in os.environ.items()
                      if k not in ambiente.VARIAVEIS_SENSIVEIS and not k.startswith("AGENTEHT_")}
    antes = _hash(MODELO)
    saida = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=ambiente_limpo,
                           capture_output=True, text=True, encoding="utf-8", timeout=600)
    assert "DEMO_OK 6" in saida.stdout, saida.stdout[-2000:] + saida.stderr[-4000:]
    assert _hash(MODELO) == antes


# ── 6. Preparação para o Streamlit Cloud ──────────────────────────────────


def test_requirements_so_tem_o_necessario_para_a_demo():
    linhas = [l.strip() for l in (RAIZ / "requirements.txt").read_text(encoding="utf-8").splitlines()
              if l.strip() and not l.startswith(("#", "-r"))]
    # Etapa 10: toda versão fixa (==), para o deploy na nuvem ser reprodutível.
    assert all(re.fullmatch(r"[A-Za-z0-9_.-]+==[0-9][0-9A-Za-z.]*", l) for l in linhas), linhas
    pacotes = {l.split("==")[0].casefold() for l in linhas}
    assert pacotes == {"streamlit", "altair", "pandas", "numpy", "pyarrow", "pydantic", "python-dotenv",
                       "requests", "httpx"}
    dev = (RAIZ / "requirements-dev.txt").read_text(encoding="utf-8")
    assert "playwright" in dev and "pytest" in dev


def test_telemetria_desligada_e_fontes_locais():
    config = tomllib.loads((RAIZ / ".streamlit" / "config.toml").read_text(encoding="utf-8"))
    assert config["browser"]["gatherUsageStats"] is False
    for fonte in config["theme"]["fontFaces"]:
        assert fonte["url"].startswith("app/static/")
        assert (RAIZ / "src" / "interface" / "static" / fonte["url"].removeprefix("app/static/")).is_file()


def test_fontes_da_entrada_da_nuvem_sao_as_da_interface():
    # O Streamlit serve static/ ao lado do arquivo de entrada: a raiz (nuvem) e
    # src/interface/ (local) precisam das mesmas fontes.
    local, nuvem = RAIZ / "src" / "interface" / "static", RAIZ / "static"
    arquivos = sorted(p.relative_to(local) for p in local.rglob("*") if p.is_file())
    assert arquivos and arquivos == sorted(p.relative_to(nuvem) for p in nuvem.rglob("*") if p.is_file())
    assert all(_hash(local / a) == _hash(nuvem / a) for a in arquivos)
    for fonte in tomllib.loads((RAIZ / ".streamlit" / "config.toml").read_text(encoding="utf-8"))["theme"]["fontFaces"]:
        assert (nuvem / fonte["url"].removeprefix("app/static/")).is_file()


def test_modelo_da_demo_versionado_e_ficticio():
    rastreados = subprocess.run(["git", "ls-files", "data/"], cwd=RAIZ, capture_output=True, text=True).stdout.split()
    assert rastreados == ["data/demo/demo.db"]
    achados = verificar.checar_conteudo("data/demo/demo.db", MODELO.read_bytes())
    assert achados == []


# ── 7. Varredura de segredos ──────────────────────────────────────────────


def test_verificador_passa_no_repositorio():
    saida = subprocess.run([sys.executable, str(RAIZ / "scripts" / "verificar_segredos.py")],
                           cwd=RAIZ, capture_output=True, text=True, encoding="utf-8")
    assert saida.returncode == 0, saida.stdout


# Valores montados em tempo de execução para o próprio teste não conter o padrão.
@pytest.mark.parametrize("linha, categoria", [
    ("GEMINI = '" + "AIza" + "B" * 35 + "'", "chave Google/Gemini"),
    ("token " + "ab12" * 16, "token do Trello (64 hex)"),
    ("TRELLO_TOKEN=" + "ATTA" + "c3" * 32, "token do Trello (64 hex)"),
    ("TRELLO_API_KEY=" + "d4" * 16, "TRELLO_API_KEY com valor"),
    ('"password": "' + "Segr3do" + '!x"', "senha com valor"),
    ("SMTP_SENHA" + "=abcd1234", "senha com valor"),
    ("url = 'https://n8n." + "minhaempresa.com.br/webhook/nova-ata'", "webhook n8n não local"),
    ("https://fulano." + "app.n8n.cloud/x", "instância n8n.cloud"),
    ("contato: maria.silva" + "@" + "gmail.com", "e-mail real"),
    ("CPF " + "529.982." + "247-25", "CPF"),
    ("CNPJ " + "45.723.174/" + "0001-10", "CNPJ"),
    ("Ligue (21) 9" + "8877-6655", "telefone"),
    ("C:" + "\\Users\\" + "maria\\projeto", "caminho local com usuário"),
])
def test_verificador_acha_padroes_proibidos(linha, categoria):
    assert categoria in [c for c, _ in verificar.checar_linha(linha)]


@pytest.mark.parametrize("linha", [
    "ana" + "@exemplo.com e bruno" + "@example.com e c" + "@teste.local e d" + "@exemplo.com.br",
    "N8N_WEBHOOK_URL=http://127.0.0.1:5678/webhook/nova-ata",
    "GEMINI_API_KEY=",
    "senha = os.getenv('SMTP_SENHA')",
    "CPF 111.111.111-11",  # dígitos verificadores inválidos
])
def test_verificador_nao_acusa_o_que_e_ficticio(linha):
    assert verificar.checar_linha(linha) == []


def test_verificador_mascara_os_valores():
    email = "maria.silva" + "@" + "gmail.com"
    [(_, valor)] = verificar.checar_linha(f"contato {email}")
    assert email not in valor and "silva" not in valor


@pytest.mark.parametrize("caminho, sensivel", [
    (".env", True), (".env.local", True), (".env.example", False), ("data/agenteht.db", True),
    ("data/demo/demo.db", False), ("data/demo/backups/x.db", True), ("output/ata.html", True),
    ("transcricoes/a.txt", True), ("config/responsaveis.json", True),
    ("config/responsaveis.exemplo.json", False), ("config/termos_sensiveis.txt", True),
    ("qualquer/backup.sqlite", True), (".streamlit/secrets.toml", True), ("src/main.py", False),
])
def test_regras_de_arquivo_sensivel(caminho, sensivel):
    assert (verificar.arquivo_sensivel(caminho) is not None) is sensivel


def test_nenhum_arquivo_sensivel_rastreado():
    rastreados = subprocess.run(["git", "ls-files"], cwd=RAIZ, capture_output=True, text=True).stdout.split("\n")
    assert [p for p in rastreados if p and verificar.arquivo_sensivel(p)] == []


@pytest.mark.parametrize("caminho", [
    ".env", "data/agenteht.db", "data/backups/x.db", "data/demo/backups/x.db", "data/demo/responsaveis.json",
    "output/ata.html", "transcricoes/a.txt", "config/responsaveis.json", "config/termos_sensiveis.txt",
    ".streamlit/secrets.toml", "samples/reuniaoia-real.vtt",
])
def test_gitignore_cobre_os_sensiveis(caminho):
    assert subprocess.run(["git", "check-ignore", "-q", caminho], cwd=RAIZ).returncode == 0, caminho
