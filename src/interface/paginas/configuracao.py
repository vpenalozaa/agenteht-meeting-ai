"""Configuração (só estado, nunca valores) e governança."""

import re

import pandas as pd
import streamlit as st

import servicos
from interface import comum, tema

GOVERNANCA = comum.RAIZ / "docs" / "GOVERNANCA.md"


def _governanca_sem_mermaid(texto: str) -> str:
    """O markdown do Streamlit não desenha Mermaid: troca o bloco por um aviso."""
    return re.sub(
        r"```mermaid.*?```",
        "_(Diagrama do fluxo de dados: veja docs/GOVERNANCA.md no GitHub ou num visualizador de Mermaid.)_",
        texto,
        flags=re.DOTALL,
    )


def _estado_sim_nao(valor: str) -> str:
    if valor == "sim":
        return "✅ sim"
    if valor == "não":
        return "➖ não"
    return valor


def _render_demo() -> None:
    """Na demonstração: só o estado "demo" e descrições gerais (sem variáveis,
    caminhos ou valores de configuração)."""
    comum.titulo("Configuração e governança", "Estado da demonstração e os controles de privacidade do produto.")
    itens = comum.ler("configuracao_segura")
    comum.secao("Estado", "Esta é uma demonstração pública com dados fictícios.", "🧪")
    for grupo in dict.fromkeys(i.grupo for i in itens):
        with st.container(border=True):
            st.markdown(f"**{grupo}**")
            st.dataframe(
                pd.DataFrame([{"Item": i.nome, "Estado": _estado_sim_nao(i.valor)} for i in itens if i.grupo == grupo]),
                hide_index=True, width="stretch",
            )
    comum.secao("Governança", "Como o produto trata os dados das reuniões na instalação real.", "📘")
    with st.container(border=True):
        st.markdown(GOVERNANCA_RESUMIDA)


GOVERNANCA_RESUMIDA = """
- **Revisão humana:** a ata gerada pela IA nasce como rascunho. Nada é enviado (e-mail,
  quadro de tarefas, cobrança) antes da aprovação de uma pessoa.
- **Auditoria:** cada ação vira um registro append-only com cadeia de hashes SHA-256; o
  registro guarda ids, contagens e e-mails mascarados, nunca o conteúdo das reuniões.
- **Anonimização opcional:** e-mails, telefones, CPFs, CNPJs, nomes e termos sensíveis viram
  marcadores antes do envio ao modelo de IA.
- **Retenção e exclusão:** transcrições, HTMLs e backups têm prazo de guarda; a exclusão a
  pedido do titular apaga a ata e o que deriva dela.
- **Envio seguro de e-mail:** modo teste por padrão; produção só com confirmação explícita.

O documento completo de governança (fluxo de dados, riscos e LGPD) está no repositório.
"""


def render() -> None:
    if servicos.modo_demo():
        _render_demo()
        return
    comum.titulo(
        "Configuração e governança",
        "Estado da configuração (sem valores de chaves, tokens ou senhas) e os controles de privacidade.",
    )
    itens = comum.ler("configuracao_segura")
    estado = {i.nome: i.valor for i in itens}

    comum.secao("Controles", icone="🛡️")
    colunas = st.columns(3)
    colunas[0].metric("Revisão humana", estado.get("Revisão humana ligada", "—"), border=True,
                      help="A ata da IA nasce rascunho; e-mail, Trello e cobrança só depois de aprovada.")
    colunas[1].metric("Anonimização", estado.get("Anonimização ligada", "—"), border=True,
                      help="Dados pessoais viram marcadores antes do envio ao Gemini.")
    colunas[2].metric("Retenção (dias)", estado.get("Retenção de transcrições e HTMLs (dias)", "—"), border=True,
                      help="Prazo do limpar-dados para transcrições em cache e HTMLs.")

    comum.secao("Estado da configuração", "Os valores ficam no .env e nunca aparecem aqui; e-mails aparecem mascarados.", "⚙️")
    for grupo in dict.fromkeys(i.grupo for i in itens):
        with st.container(border=True):
            st.markdown(f"**{grupo}**")
            st.dataframe(
                pd.DataFrame([{"Item": i.nome, "Estado": _estado_sim_nao(i.valor)} for i in itens if i.grupo == grupo]),
                hide_index=True, width="stretch",
            )

    comum.secao("Retenção (simulação)", "A limpeza real só roda pela linha de comando.", "🧽")
    try:
        expurgo = servicos.simular_limpeza()
    except servicos.ServicoError as erro:
        comum.mostrar_erro(erro)
    else:
        por = {c: len(expurgo.da_categoria(c)) for c in ("transcricoes", "htmls", "backups")}
        colunas = st.columns(3)
        for coluna, (rotulo, chave, icone) in zip(colunas, (("Transcrições em cache", "transcricoes", "📝"),
                                                             ("HTMLs das atas", "htmls", "📄"),
                                                             ("Backups do banco", "backups", "💾"))):
            with coluna:
                comum.mostrar(tema.cartao_kpi(rotulo, por[chave], "seriam apagados hoje", icone))
        st.caption(f"Total: {len(expurgo.candidatos)} arquivo(s). Para aplicar: `python src/main.py limpar-dados --aplicar`.")

    comum.secao("Documento de governança", "docs/GOVERNANCA.md: fluxo de dados, controles, riscos e LGPD.", "📘")
    if GOVERNANCA.is_file():
        with st.container(border=True):
            st.markdown(_governanca_sem_mermaid(GOVERNANCA.read_text(encoding="utf-8")))
    else:
        comum.vazio("docs/GOVERNANCA.md não encontrado", "Restaure o arquivo do repositório.", "📘")
