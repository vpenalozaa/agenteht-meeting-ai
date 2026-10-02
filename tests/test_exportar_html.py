"""Testes da exportação da ata em HTML (não chamam a API)."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import pytest  # noqa: E402

import exportar_html  # noqa: E402
from exportar_html import gerar_html, salvar_html  # noqa: E402
from models import Ata, Decisao, PerguntaAberta, Risco, Tarefa  # noqa: E402

# Bytes quaisquer no lugar do PNG: o teste só confere se eles são embutidos.
_LOGO_FALSA = b"\x89PNG\r\n\x1a\nlogo de teste"
_LOGO_FALSA_B64 = "iVBORw0KGgpsb2dvIGRlIHRlc3Rl"


@pytest.fixture(autouse=True)
def logo(tmp_path, monkeypatch):
    """Aponta a logo para um arquivo de teste, sem depender de assets/logo.png."""
    caminho = tmp_path / "logo.png"
    caminho.write_bytes(_LOGO_FALSA)
    monkeypatch.setattr(exportar_html, "LOGO_PATH", caminho)
    return caminho


def _ata_completa() -> Ata:
    return Ata(
        tipo_reuniao="Planejamento de sprint",
        data_reuniao="16/09/2026",
        resumo="Reunião para definir o escopo da release 2.4.",
        decisoes=[Decisao(decisao="Redesign adiado para a 2.5.", contexto="Falta de prazo.")],
        tarefas=[Tarefa(tarefa="Subir o script de migração", responsavel="Júlia", prazo="25/09")],
        riscos=[
            Risco(descricao="Migração sem rollback.", severidade="Alta"),
            Risco(descricao="Exportação lenta.", severidade="Média"),
            Risco(descricao="Documentação desatualizada.", severidade="Baixa"),
        ],
        perguntas_abertas=[PerguntaAberta(pergunta="Qual é o timeout do gateway?")],
    )


def _ata_minima() -> Ata:
    return Ata(tipo_reuniao="Daily", resumo="Sem novidades.")


def test_ata_completa_gera_todas_as_secoes():
    html = gerar_html(_ata_completa(), "reuniao_exemplo.txt")

    assert html.startswith("<!DOCTYPE html>")
    assert '<p class="marca">NovaSec IA</p>' in html
    assert "<h1>Ata de Reunião</h1>" in html
    assert '<p class="tipo">Planejamento de sprint</p>' in html
    assert "<footer>Gerado automaticamente por NovaSec IA</footer>" in html
    assert "16/09/2026" in html
    assert "reuniao_exemplo.txt" in html
    for titulo in ("Resumo", "Decisões", "Tarefas", "Riscos", "Perguntas em Aberto"):
        assert f"<h2>{titulo}" in html
    assert "Reunião para definir o escopo da release 2.4." in html
    assert "Redesign adiado para a 2.5." in html
    assert "Falta de prazo." in html
    assert "<th>Tarefa</th><th>Responsável</th><th>Prazo</th>" in html
    assert "Subir o script de migração" in html
    assert "Júlia" in html
    assert "25/09" in html
    assert "Migração sem rollback." in html
    assert "Qual é o timeout do gateway?" in html


def test_html_e_autocontido():
    html = gerar_html(_ata_completa(), "reuniao_exemplo.txt")

    assert "<style>" in html
    assert not re.search(r"<link|<script|https?://|@import|url\(", html)
    assert re.findall(r'<img[^>]*src="([^"]*)"', html) == [
        f"data:image/png;base64,{_LOGO_FALSA_B64}"
    ]


def test_logo_fica_no_cabecalho():
    html = gerar_html(_ata_completa(), "reuniao_exemplo.txt")

    cabecalho = html[html.index("<header>") : html.index("</header>")]
    assert '<img class="logo"' in cabecalho


def test_sem_arquivo_de_logo_a_pagina_sai_sem_imagem(logo):
    logo.unlink()

    html = gerar_html(_ata_completa(), "reuniao_exemplo.txt")

    assert "<img" not in html
    assert '<p class="marca">NovaSec IA</p>' in html
    assert "<h1>Ata de Reunião</h1>" in html


def test_cada_severidade_tem_destaque_proprio():
    html = gerar_html(_ata_completa(), "reuniao_exemplo.txt")

    assert '<span class="severidade alta">Alta</span>' in html
    assert '<span class="severidade media">Média</span>' in html
    assert '<span class="severidade baixa">Baixa</span>' in html


def test_listas_vazias_mostram_as_mensagens_de_vazio():
    html = gerar_html(_ata_minima(), "daily.txt")

    assert "Nenhuma decisão registrada" in html
    assert "Nenhuma tarefa definida" in html
    assert "Nenhum risco identificado" in html
    assert "Nenhuma pergunta pendente" in html
    assert "<table>" not in html
    assert "<ul" not in html


def test_campos_opcionais_nulos_nao_viram_none():
    ata = Ata(
        tipo_reuniao="Daily",
        data_reuniao=None,
        resumo="Sem novidades.",
        decisoes=[Decisao(decisao="Manter o plano.", contexto=None)],
        tarefas=[Tarefa(tarefa="Verificar o timeout do gateway", responsavel=None, prazo=None)],
        riscos=[Risco(descricao="Gateway pode cortar a exportação.", severidade=None)],
    )

    html = gerar_html(ata, "daily.txt")

    assert "None" not in html
    assert "Data não identificada" in html
    assert (
        "<tr><td>Verificar o timeout do gateway</td>"
        '<td class="curto">—</td><td class="curto">—</td></tr>'
    ) in html
    assert '<span class="severidade">—</span>' in html
    assert 'class="contexto"' not in html


def test_texto_da_ata_e_escapado():
    ata = Ata(
        tipo_reuniao="Revisão <b>técnica</b>",
        resumo="Comparação de custo & prazo: A < B.",
        tarefas=[Tarefa(tarefa="Remover <script>alert(1)</script> do template")],
    )

    html = gerar_html(ata, "revisao & notas.txt")

    assert "<script>" not in html
    assert "<b>" not in html
    assert "Revisão &lt;b&gt;técnica&lt;/b&gt;" in html
    assert "Comparação de custo &amp; prazo: A &lt; B." in html
    assert "revisao &amp; notas.txt" in html


def test_salvar_html_cria_a_pasta_e_nomeia_pelo_arquivo_e_horario(tmp_path):
    pasta = tmp_path / "output"

    caminho = salvar_html(_ata_completa(), "reuniao_exemplo.txt", pasta)

    assert caminho.parent == pasta
    assert re.fullmatch(r"ata_reuniao_exemplo_\d{8}_\d{4}\.html", caminho.name)
    assert caminho.read_text(encoding="utf-8") == gerar_html(
        _ata_completa(), "reuniao_exemplo.txt"
    )
