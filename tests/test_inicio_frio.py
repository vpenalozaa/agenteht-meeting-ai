"""Etapa 10: a demo sobe "a frio", como no Streamlit Community Cloud.

Causa do problema na nuvem: `server.headless = false` no .streamlit/config.toml
sobrescrevia o padrão do Linux sem tela (headless ligado). O Streamlit parava
no prompt de e-mail do "Welcome to Streamlit", a entrada fechada derrubava o
processo e o /healthz recusava a conexão.

Aqui:
- o config.toml não fixa nada que seja da nuvem (porta, endereço, headless,
  browser.serverAddress) e nunca pede o e-mail;
- um processo real sobe com os padrões do Linux sem tela, sem flag de
  headless, com a entrada fechada e HOME vazio, e responde no health;
- o streamlit_app.py abre as 6 páginas em modo demo sem .env, sem banco real
  e com o repositório somente leitura (qualquer escrita nele falha e é
  registrada).
"""

import builtins
import os
import socket
import sqlite3
import subprocess
import sys
import textwrap
import time
import tomllib
import urllib.request
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from tests.navegacao import ir, paginas as paginas_do_menu

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import ambiente  # noqa: E402
import database  # noqa: E402
import demo  # noqa: E402

ENTRADA = str(RAIZ / "streamlit_app.py")
CONFIG = RAIZ / ".streamlit" / "config.toml"
TEMPO = 180


# ── config.toml: nada que conflite com a nuvem ────────────────────────────


def test_config_nao_fixa_nada_da_nuvem():
    config = tomllib.loads(CONFIG.read_text(encoding="utf-8"))
    for chave in ("port", "address", "headless", "baseUrlPath"):
        assert chave not in config.get("server", {}), f"server.{chave} fixo no config.toml"
    assert "serverAddress" not in config.get("browser", {}), "browser.serverAddress fixo no config.toml"
    assert "global" not in config
    # Seguro e necessário: nunca pede e-mail, sem telemetria, fontes servidas pelo app.
    assert config["server"]["showEmailPrompt"] is False
    assert config["browser"]["gatherUsageStats"] is False
    assert config["server"]["enableStaticServing"] is True


def _python_com_padroes_do_linux(codigo: str, home: Path, *, timeout: int = 120) -> subprocess.CompletedProcess:
    """Roda `codigo` num processo novo como na nuvem: Linux sem tela (padrões do
    Streamlit), HOME vazio (sem credenciais), entrada fechada, na raiz do repositório."""
    preambulo = textwrap.dedent("""
        import os, sys
        os.environ.pop("DISPLAY", None); os.environ.pop("WAYLAND_DISPLAY", None)
        import streamlit.env_util as env_util
        env_util.IS_LINUX_OR_BSD = True
    """)
    ambiente_nuvem = {k: v for k, v in os.environ.items()
                      if not k.startswith(("AGENTEHT", "STREAMLIT")) and k not in ambiente.VARIAVEIS_SENSIVEIS}
    ambiente_nuvem.update(HOME=str(home), USERPROFILE=str(home), PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable, "-c", preambulo + textwrap.dedent(codigo)], cwd=RAIZ,
                          env=ambiente_nuvem, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          encoding="utf-8", timeout=timeout)


def test_na_nuvem_o_config_resulta_em_headless_e_sem_prompt(tmp_path):
    saida = _python_com_padroes_do_linux("""
        from streamlit import config
        from streamlit.runtime import credentials
        config.get_config_options(force_reparse=True)
        print("HEADLESS", config.get_option("server.headless"))
        credentials.check_credentials()   # com prompt, leria a entrada fechada e falharia
        config.set_option("server.headless", False)   # mesmo sem headless, sem prompt
        credentials.check_credentials()
        print("SEM_PROMPT")
    """, tmp_path)
    assert "HEADLESS True" in saida.stdout, saida.stdout + saida.stderr
    assert "SEM_PROMPT" in saida.stdout, saida.stdout + saida.stderr
    assert "Welcome to Streamlit" not in saida.stdout + saida.stderr


def _porta_livre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_processo_sobe_e_responde_no_health_como_na_nuvem(tmp_path):
    """Regressão da causa raiz: `streamlit run streamlit_app.py` sem
    --server.headless, como a nuvem roda, sobe e responde."""
    porta = _porta_livre()
    lancador = tmp_path / "nuvem.py"
    lancador.write_text(textwrap.dedent(f"""
        import os, sys
        os.environ.pop("DISPLAY", None); os.environ.pop("WAYLAND_DISPLAY", None)
        import streamlit.env_util as env_util
        env_util.IS_LINUX_OR_BSD = True
        from streamlit.web.cli import main
        sys.argv = ["streamlit", "run", "streamlit_app.py", "--server.port", "{porta}",
                    "--server.address", "127.0.0.1"]
        main(prog_name="streamlit")
    """), encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    ambiente_nuvem = {k: v for k, v in os.environ.items()
                      if not k.startswith(("AGENTEHT", "STREAMLIT")) and k not in ambiente.VARIAVEIS_SENSIVEIS}
    ambiente_nuvem.update(HOME=str(home), USERPROFILE=str(home), PYTHONIOENCODING="utf-8")
    log = tmp_path / "streamlit.log"
    with open(log, "w", encoding="utf-8") as saida:
        processo = subprocess.Popen([sys.executable, str(lancador)], cwd=RAIZ, env=ambiente_nuvem,
                                    stdin=subprocess.DEVNULL, stdout=saida, stderr=subprocess.STDOUT)
    try:
        status = None
        fim = time.time() + 90
        while time.time() < fim and processo.poll() is None:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{porta}/_stcore/health", timeout=2) as r:
                    status = r.status
                    break
            except OSError:
                time.sleep(0.5)
        texto = log.read_text(encoding="utf-8", errors="replace")
        assert processo.poll() is None, f"o processo morreu ao iniciar:\n{texto[-3000:]}"
        assert status == 200, f"sem resposta no health:\n{texto[-3000:]}"
        assert "Welcome to Streamlit" not in texto and "Traceback" not in texto, texto[-3000:]
    finally:
        processo.terminate()
        try:
            processo.wait(timeout=15)
        except subprocess.TimeoutExpired:
            processo.kill()


# ── Início frio: sem .env, sem banco real, repositório somente leitura ────


def _dentro_do_repositorio(caminho) -> bool:
    try:
        texto = os.fspath(caminho)
    except TypeError:
        return False
    if isinstance(texto, bytes):
        texto = os.fsdecode(texto)
    if texto.startswith("file:"):  # URI do SQLite
        texto = texto[5:].split("?", 1)[0]
    try:
        return Path(texto).resolve().is_relative_to(RAIZ)
    except (OSError, ValueError):
        return False


@pytest.fixture
def repositorio_somente_leitura(monkeypatch):
    """Qualquer escrita dentro do repositório levanta PermissionError (como numa
    montagem somente leitura) e fica registrada para o teste conferir."""
    tentativas: list[str] = []

    def negar(acao, caminho):
        tentativas.append(f"{acao}: {caminho}")
        raise PermissionError(13, "repositório somente leitura (teste)", str(caminho))

    open_original = builtins.open

    def open_vigiado(arquivo, modo="r", *args, **kwargs):
        if isinstance(arquivo, (str, bytes, os.PathLike)) and any(c in modo for c in "wax+") \
                and _dentro_do_repositorio(arquivo):
            negar(f"open({modo})", arquivo)
        return open_original(arquivo, modo, *args, **kwargs)

    def vigiar(modulo, nome, acao):
        original = getattr(modulo, nome)

        def vigiado(caminho, *args, **kwargs):
            if _dentro_do_repositorio(caminho):
                negar(acao, caminho)
            return original(caminho, *args, **kwargs)

        monkeypatch.setattr(modulo, nome, vigiado)

    monkeypatch.setattr(builtins, "open", open_vigiado)
    monkeypatch.setattr("io.open", open_vigiado)
    for nome in ("mkdir", "makedirs", "remove", "unlink", "rmdir"):
        vigiar(os, nome, nome)
    vigiar(os, "rename", "rename")
    vigiar(os, "replace", "replace")

    connect_original = sqlite3.connect

    def connect_vigiado(banco, *args, **kwargs):
        texto = os.fspath(banco) if isinstance(banco, (str, os.PathLike)) else ""
        somente_leitura = "mode=ro" in texto or "immutable=1" in texto
        if texto and texto != ":memory:" and not somente_leitura and _dentro_do_repositorio(texto):
            negar("sqlite3.connect", texto)
        return connect_original(banco, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect_vigiado)
    return tentativas


def test_inicio_frio_da_demo_abre_as_6_paginas(repositorio_somente_leitura, tmp_path, monkeypatch):
    # Sem .env: o conftest troca o carregar_env dos módulos por funções vazias;
    # aqui eles voltam a chamar o ambiente.carregar_env real (a trava da demo
    # é que tem de impedir a leitura). Um .env falso com uma variável-canário
    # denuncia qualquer leitura, além do registro das chamadas ao dotenv.
    import anonimizacao, followup, notificacao, privacidade, revisao, servicos, trello  # noqa: E401
    for modulo in (revisao, anonimizacao, privacidade, trello, followup, notificacao, servicos):
        monkeypatch.setattr(modulo, "_carregar_env", lambda: ambiente.carregar_env())
    env_falso = tmp_path / "falso.env"
    env_falso.write_text("AGENTEHT_CANARIO_ENV=lido\n", encoding="utf-8")
    monkeypatch.setattr(ambiente, "ARQUIVO_ENV", env_falso)
    leituras_env = []
    load_dotenv_original = ambiente.dotenv.load_dotenv
    monkeypatch.setattr(ambiente.dotenv, "load_dotenv",
                        lambda *a, **k: leituras_env.append(a) or load_dotenv_original(*a, **k))
    monkeypatch.delenv("AGENTEHT_CANARIO_ENV", raising=False)
    # Sem banco real: o caminho do banco "real" fica numa pasta que não existe.
    banco_real = tmp_path / "sem_banco_real" / "agenteht.db"
    monkeypatch.setattr(database, "DB_PATH", banco_real)
    # Como na nuvem: nada de AGENTEHT_DEMO nem de banco-modelo alternativo; o
    # streamlit_app.py trava a demo sozinho e usa o modelo versionado.
    monkeypatch.delenv("AGENTEHT_DEMO", raising=False)
    monkeypatch.delenv(demo.VAR_DEMO_DB, raising=False)
    modelo = RAIZ / "data" / "demo" / "demo.db"
    assert modelo.is_file()
    modelo_antes = modelo.read_bytes()

    at = AppTest.from_file(ENTRADA, default_timeout=TEMPO).run()
    assert not at.exception, [e.value for e in at.exception]
    paginas = paginas_do_menu(at)
    assert len(paginas) == 6
    faixa = demo.FAIXA.split(".")[0]
    for pagina in paginas:
        ir(at, pagina)
        assert not at.exception, (pagina, [e.value for e in at.exception])
        assert at.title, pagina
        assert faixa in "\n".join(str(m.value) for m in at.markdown), f"sem o banner em {pagina}"

    assert ambiente.demo_travado()
    assert not leituras_env, "o .env foi lido na demo"
    assert "AGENTEHT_CANARIO_ENV" not in os.environ, "o .env foi lido na demo"
    assert not banco_real.exists() and not banco_real.parent.exists()
    assert repositorio_somente_leitura == [], repositorio_somente_leitura
    assert modelo.read_bytes() == modelo_antes
    # A cópia da sessão fica numa pasta temporária, fora do repositório.
    [copia] = demo.sessoes().values()
    assert not copia.resolve().is_relative_to(RAIZ)
