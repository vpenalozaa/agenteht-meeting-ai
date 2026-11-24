"""Tema da interface: componentes HTML (saída e escape), selos de todos os
estados, contraste das paletas e fontes embarcadas (sem requisição externa)."""

import re
import sys
import tomllib
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

from interface import tema  # noqa: E402

MALICIOSO = "<script>alert(1)</script>"
ASPAS = "\" onmouseover=\"alert('x')"


def _sem_html_cru(saida: str) -> None:
    assert "<script" not in saida.lower()
    assert "onmouseover=\"" not in saida
    assert "&lt;script&gt;" in saida or "&quot;" in saida


# ── Escape ────────────────────────────────────────────────────────────────


def test_esc_escapa_tags_e_aspas():
    assert tema.esc(MALICIOSO) == "&lt;script&gt;alert(1)&lt;/script&gt;"
    assert tema.esc(ASPAS) == "&quot; onmouseover=&quot;alert(&#x27;x&#x27;)"
    assert tema.esc(None) == "" and tema.esc(42) == "42"


@pytest.mark.parametrize(
    "componente",
    [
        lambda t: tema.cabecalho_secao(t, t, t),
        lambda t: tema.estado_vazio(t, t, t),
        lambda t: tema.cartao_kpi(t, t, t, t),
        lambda t: tema.codigo(t, truncar=8),
        lambda t: tema.resumo(t),
        lambda t: tema.cartao_decisao(t, t),
        lambda t: tema.lista_riscos([(t, t)]),
        lambda t: tema.lista([t, t]),
        lambda t: tema.atividade(t, t, t),
        lambda t: tema.selo_integridade(False, 3, t, 2),
        lambda t: tema.faixa_demo(t),
        lambda t: tema.cabecalho_app(t),
        lambda t: tema.pessoa(t),
        lambda t: tema.selo(t),
        lambda t: tema.selo("pendente", t),
        lambda t: tema.selo_severidade(t),
        lambda t: tema.cartao_ata(id_=1, titulo=t, data=t, arquivo=t, revisao="aprovada", tarefas=2, revisada_por=t),
        lambda t: tema.cartao_tarefa(id_=1, descricao=t, responsavel=t, status="pendente", prazo=t,
                                     dias_atraso=2, trello_url="https://trello.com/c/exemplo", ata_id=3),
    ],
)
@pytest.mark.parametrize("texto", [MALICIOSO, ASPAS])
def test_nenhum_componente_deixa_html_cru_passar(componente, texto):
    _sem_html_cru(componente(texto))


def test_link_so_aceita_http_e_https():
    assert tema.link("javascript:alert(1)", "x") == ""
    assert tema.link("data:text/html,<b>x</b>", "x") == ""
    assert tema.link(None, "x") == ""
    saida = tema.link('https://trello.com/c/exemplo?a="b"', MALICIOSO)
    assert 'href="https://trello.com/c/exemplo?a=&quot;b&quot;"' in saida
    assert 'rel="noopener noreferrer"' in saida and 'target="_blank"' in saida
    _sem_html_cru(saida)


def test_cartao_de_tarefa_ignora_url_perigosa():
    saida = tema.cartao_tarefa(id_=1, descricao="x", responsavel=None, status="pendente",
                               trello_url="javascript:alert(1)")
    assert "javascript" not in saida and "Cartão no Trello" not in saida


# ── Saída esperada ────────────────────────────────────────────────────────


@pytest.mark.parametrize("chave", list(tema.STATUS))
def test_selo_de_cada_estado_tem_texto_icone_e_cor(chave):
    rotulo, icone = tema.STATUS[chave]
    saida = tema.selo(chave)
    assert f'class="ah-selo ah-selo--{chave}"' in saida
    assert rotulo in saida and icone in saida
    assert f".ah-selo--{chave}{{" in tema.css(tema.ESCURO)
    assert f".ah-selo--{chave}{{" in tema.css(tema.CLARO)


def test_todos_os_estados_pedidos_tem_selo():
    assert set(tema.STATUS) == {
        "pendente", "em_andamento", "concluida", "cancelada", "vencida", "rascunho", "aprovada", "rejeitada",
    }


def test_selo_desconhecido_vira_neutro_escapado():
    assert tema.selo(MALICIOSO) == '<span class="ah-selo ah-selo--sem">&lt;script&gt;alert(1)&lt;/script&gt;</span>'


def test_selo_com_complemento():
    assert "Vencida · 3 dias" in tema.selo("vencida", "3 dias")


@pytest.mark.parametrize(
    ("severidade", "classe", "rotulo"),
    [("Alta", "alta", "Alta"), ("média", "media", "Média"), ("MEDIA", "media", "Média"),
     ("Baixa", "baixa", "Baixa"), (None, "sem", "Sem severidade"), ("", "sem", "Sem severidade"),
     ("Crítica", "sem", "Crítica")],
)
def test_selo_de_severidade(severidade, classe, rotulo):
    saida = tema.selo_severidade(severidade)
    assert f"ah-selo--{classe}" in saida and rotulo in saida


@pytest.mark.parametrize(("nome", "esperado"), [
    ("Ana Souza", "AS"), ("Marina Costa Lima", "ML"), ("Marina", "MA"), (None, "?"), ("", "?"), ("  ", "?"),
])
def test_iniciais_do_avatar(nome, esperado):
    assert tema.iniciais(nome) == esperado


def test_cor_do_avatar_e_estavel():
    assert tema.avatar("Ana Souza") == tema.avatar("Ana Souza")
    assert 'title="sem responsável"' in tema.avatar(None)


def test_cartao_de_tarefa_completo():
    saida = tema.cartao_tarefa(
        id_=7, descricao="Revisar contrato", responsavel="Ana Souza", status="em_andamento",
        prazo="20/11/2026", dias_atraso=1, trello_url="https://trello.com/c/exemplo01", ata_id=3,
        ata_em_rascunho=True,
    )
    for trecho in ("#7", "Revisar contrato", "Ana Souza", ">AS<", "20/11/2026", "Em andamento",
                   "Vencida · 1 dia<", "ata em rascunho", "Cartão no Trello", "Ata #3"):
        assert trecho in saida
    assert "Vencida · 1 dias" not in saida


def test_cartao_de_tarefa_sem_prazo_nem_atraso():
    saida = tema.cartao_tarefa(id_=1, descricao="x", responsavel=None, status="concluida")
    assert "sem prazo" in saida and "Sem responsável" in saida and "ah-selo--vencida" not in saida


def test_codigo_trunca_e_guarda_o_valor_completo_no_title():
    valor = "a" * 30 + "f" * 34
    saida = tema.codigo(valor, truncar=12)
    assert f'title="{valor}"' in saida
    assert ">aaaaaa…ffff<" in saida
    assert tema.codigo("curto", truncar=12).endswith(">curto</code>")


def test_selo_de_integridade():
    ok = tema.selo_integridade(True, 23)
    assert "Cadeia íntegra" in ok and "23 registro(s)" in ok and "ah-integridade--ok" in ok
    falha = tema.selo_integridade(False, 23, "hash não confere", 5)
    assert "Adulteração detectada" in falha and "#5" in falha and 'role="alert"' in falha


def test_kpi_e_estado_vazio():
    assert '<div class="ah-kpi-valor">12</div>' in tema.cartao_kpi("Atas", 12, "no total")
    vazio = tema.estado_vazio("Nada aqui", "Faça tal coisa.", "📭")
    assert "Nada aqui" in vazio and "Faça tal coisa." in vazio


def test_cabecalho_usa_a_logo_embutida_e_rodape_tem_versao():
    cabecalho = tema.cabecalho_app("Painel")
    assert 'src="data:image/png;base64,' in cabecalho and "http" not in cabecalho
    assert f"v{tema.VERSAO}" in tema.rodape(True) and "modo demonstração" in tema.rodape(True)


# ── Acessibilidade: contraste e luminosidade ──────────────────────────────


@pytest.mark.parametrize("nome", ["dark", "light"])
def test_contraste_dos_selos_e_textos(nome):
    paleta = tema.PALETAS[nome]
    for chave, cor in paleta.cores.items():
        assert tema.contraste(cor, tema.fundo_do_selo(paleta, chave)) >= 4.5, chave
    assert tema.contraste(paleta.texto, paleta.fundo) >= 4.5
    assert tema.contraste(paleta.texto, paleta.superficie) >= 4.5
    assert tema.contraste(paleta.texto_suave, paleta.superficie) >= 4.5
    assert tema.contraste(paleta.texto_sobre_perigo, paleta.perigo) >= 4.5


def test_status_de_tarefa_se_distinguem_pela_luminosidade_no_tema_escuro():
    cores = [tema.ESCURO.cores[c] for c in ("pendente", "em_andamento", "concluida", "cancelada", "vencida")]
    luminancias = sorted(tema.luminancia(c) for c in cores)
    assert min(b - a for a, b in zip(luminancias, luminancias[1:])) >= 0.07


def test_contraste_conhecido():
    assert round(tema.contraste("#000000", "#FFFFFF"), 1) == 21.0
    assert tema.contraste("#777777", "#777777") == 1.0


# ── Fontes embarcadas, sem requisição externa ─────────────────────────────

PASTA_FONTES = RAIZ / "src" / "interface" / "static" / "fonts"


def test_css_so_usa_fontes_locais():
    css = tema.css(tema.ESCURO)
    urls = re.findall(r'url\("([^"]+)"\)', css)
    assert urls and all(u.startswith("app/static/fonts/") for u in urls)
    assert "http" not in css and "@import" not in css
    for url in urls:
        assert (PASTA_FONTES / url.rsplit("/", 1)[1]).is_file()


def test_fontes_e_licencas_estao_no_repositorio():
    for arquivo in ("InterVariable.woff2", "JetBrainsMono-Regular.woff2", "JetBrainsMono-Medium.woff2"):
        assert (PASTA_FONTES / arquivo).stat().st_size > 10_000
    for licenca in ("Inter-LICENSE.txt", "JetBrainsMono-OFL.txt"):
        assert "SIL OPEN FONT LICENSE" in (PASTA_FONTES / licenca).read_text(encoding="utf-8").upper()


def test_config_aponta_para_as_fontes_locais():
    config = tomllib.loads((RAIZ / ".streamlit" / "config.toml").read_text(encoding="utf-8"))
    assert config["server"]["enableStaticServing"] is True
    assert config["theme"]["font"] == "Inter" and config["theme"]["codeFont"] == "JetBrains Mono"
    for face in config["theme"]["fontFaces"]:
        assert face["url"].startswith("app/static/fonts/")
        assert (PASTA_FONTES / face["url"].rsplit("/", 1)[1]).is_file()


def test_cores_do_config_batem_com_as_paletas():
    config = tomllib.loads((RAIZ / ".streamlit" / "config.toml").read_text(encoding="utf-8"))
    assert config["theme"]["dark"]["backgroundColor"] == tema.ESCURO.fundo
    assert config["theme"]["dark"]["secondaryBackgroundColor"] == tema.ESCURO.superficie
    assert config["theme"]["dark"]["primaryColor"] == tema.ESCURO.primaria
    assert config["theme"]["light"]["primaryColor"] == tema.CLARO.primaria
    for nome in ("dark", "light"):
        secao = config["theme"][nome]
        assert tema.contraste(secao["textColor"], secao["backgroundColor"]) >= 4.5
