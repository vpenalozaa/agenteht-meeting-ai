"""Trava de rede da interface (Etapa 9): com dados reais, só em 127.0.0.1.

O .streamlit/config.toml não fixa server.address (a nuvem controla), então
quem garante que os dados reais não ficam expostos na rede é a própria
interface: fora da demo, endereço que não seja loopback → erro + st.stop()
antes de qualquer leitura. A demo (dados fictícios) abre em qualquer endereço.
"""

import sys
from pathlib import Path

import pytest
from streamlit import config
from streamlit.testing.v1 import AppTest

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import database  # noqa: E402
import demo  # noqa: E402
from interface import comum  # noqa: E402

APP = str(RAIZ / "src" / "interface" / "app.py")
ENTRADA_NUVEM = str(RAIZ / "streamlit_app.py")
TEMPO = 180
BLOQUEIO = "Interface bloqueada"


def _rodar(endereco, arquivo=APP) -> AppTest:
    config.set_option("server.address", endereco)
    return AppTest.from_file(arquivo, default_timeout=TEMPO).run()


def _erros(at: AppTest) -> str:
    return "\n".join(str(e.value) for e in at.error)


@pytest.fixture
def banco_real(tmp_path, monkeypatch):
    """O "banco real" do teste: um banco fictício numa pasta temporária."""
    banco = tmp_path / "local" / "agenteht.db"
    demo.gerar(banco)
    monkeypatch.setattr(database, "DB_PATH", banco)
    return banco


@pytest.fixture
def banco_demo(tmp_path, monkeypatch):
    banco = tmp_path / "demo" / "demo.db"
    demo.gerar(banco)
    monkeypatch.setenv("AGENTEHT_DEMO", "1")
    monkeypatch.setenv("AGENTEHT_DEMO_DB", str(banco))
    return banco


# ── (a) dados reais em 127.0.0.1/localhost: funciona ─────────────────────


@pytest.mark.parametrize("endereco", ["127.0.0.1", "localhost"])
def test_dados_reais_em_endereco_local_funcionam(banco_real, endereco):
    at = _rodar(endereco)
    assert not at.exception, [e.value for e in at.exception]
    assert BLOQUEIO not in _erros(at)
    assert at.sidebar.radio, "a navegação deveria aparecer"
    assert any("Nova ata" in str(t.value) for t in at.title)  # a tela inicial


# ── (b) dados reais em qualquer outro endereço: bloqueado ────────────────


@pytest.mark.parametrize("endereco", ["0.0.0.0", "", None, "192.168.0.10", "::", "meu-servidor"])
def test_dados_reais_fora_do_loopback_sao_bloqueados(tmp_path, monkeypatch, endereco):
    # Banco que não existe: se a interface lesse qualquer dado, ele seria criado.
    banco = tmp_path / "nao_deve_existir" / "agenteht.db"
    monkeypatch.setattr(database, "DB_PATH", banco)

    at = _rodar(endereco)

    assert not at.exception, [e.value for e in at.exception]
    assert BLOQUEIO in _erros(at)
    assert "python src/main.py interface" in _erros(at)
    assert not at.sidebar.radio and not at.title and not at.dataframe  # parou antes das páginas
    assert not banco.exists() and not banco.parent.exists()  # nenhum dado lido


# ── (c) demo em qualquer endereço: funciona (caso da nuvem) ──────────────


@pytest.mark.parametrize("endereco", ["0.0.0.0", "", None])
def test_demo_funciona_em_qualquer_endereco(banco_demo, endereco):
    at = _rodar(endereco)
    assert not at.exception, [e.value for e in at.exception]
    assert BLOQUEIO not in _erros(at)
    assert at.sidebar.radio
    assert demo.FAIXA.split(".")[0] in "\n".join(str(m.value) for m in at.markdown)  # banner da demo


def test_entrada_da_nuvem_funciona_em_0_0_0_0(monkeypatch, banco_demo):
    # streamlit_app.py trava a demo no código, sem depender de AGENTEHT_DEMO.
    monkeypatch.delenv("AGENTEHT_DEMO")
    at = _rodar("0.0.0.0", ENTRADA_NUVEM)
    assert not at.exception, [e.value for e in at.exception]
    assert BLOQUEIO not in _erros(at)
    assert at.sidebar.radio


# ── Regra do endereço ─────────────────────────────────────────────────────


@pytest.mark.parametrize("endereco,local", [
    ("127.0.0.1", True), ("localhost", True), ("LOCALHOST", True), (" 127.0.0.1 ", True), ("::1", True),
    ("0.0.0.0", False), ("", False), (None, False), ("::", False), ("127.0.0.2", False),
    ("192.168.0.10", False), ("localhost.example", False), ("127.0.0.1.nip.io", False),
])
def test_endereco_local(endereco, local):
    assert comum.endereco_local(endereco) is local


def test_trava_vem_antes_de_qualquer_leitura_no_app():
    codigo = Path(APP).read_text(encoding="utf-8")
    assert codigo.index("comum.exigir_rede_local()") < codigo.index("comum.preparar()")
    assert codigo.index("comum.exigir_rede_local()") < codigo.index("PAGINAS[escolha]()")
