"""Configuração (só estado, nunca valores) e governança."""

import re

import pandas as pd
import streamlit as st

import servicos
from interface import comum

GOVERNANCA = comum.RAIZ / "docs" / "GOVERNANCA.md"


def _governanca_sem_mermaid(texto: str) -> str:
    """O markdown do Streamlit não desenha Mermaid: troca o bloco por um aviso."""
    return re.sub(
        r"```mermaid.*?```",
        "_(Diagrama do fluxo de dados: veja docs/GOVERNANCA.md no GitHub ou num visualizador de Mermaid.)_",
        texto,
        flags=re.DOTALL,
    )


def render() -> None:
    comum.titulo(
        "Configuração e governança",
        "Estado da configuração (sem valores de chaves, tokens ou senhas) e os controles de privacidade.",
    )
    itens = comum.ler("configuracao_segura")
    st.dataframe(
        pd.DataFrame([{"Grupo": i.grupo, "Item": i.nome, "Estado": i.valor} for i in itens]),
        hide_index=True, width="stretch",
    )
    st.caption("Os valores ficam no .env e nunca aparecem aqui; e-mails aparecem mascarados.")

    st.subheader("Controles")
    estado = {i.nome: i.valor for i in itens}
    colunas = st.columns(3)
    colunas[0].metric("Revisão humana", estado.get("Revisão humana ligada", "—"))
    colunas[1].metric("Anonimização", estado.get("Anonimização ligada", "—"))
    colunas[2].metric("Retenção (dias)", estado.get("Retenção de transcrições e HTMLs (dias)", "—"))
    st.markdown(
        "- **Revisão humana:** a ata da IA nasce rascunho; e-mail, Trello e cobrança só depois de aprovada.\n"
        "- **Auditoria:** cada evento encadeado por SHA-256; UPDATE e DELETE bloqueados.\n"
        "- **Anonimização:** dados pessoais viram marcadores antes do envio ao Gemini (`AGENTEHT_ANONIMIZAR`).\n"
        "- **Retenção:** `python src/main.py limpar-dados --aplicar` expurga cache, HTMLs e backups vencidos.\n"
        "- **Exclusão:** página Atas ou `atas excluir ID --confirmar`."
    )

    st.subheader("Retenção (simulação)")
    try:
        expurgo = servicos.simular_limpeza()
    except servicos.ServicoError as erro:
        comum.mostrar_erro(erro)
    else:
        por = {c: len(expurgo.da_categoria(c)) for c in ("transcricoes", "htmls", "backups")}
        st.write(
            f"Hoje, `limpar-dados --aplicar` apagaria {len(expurgo.candidatos)} arquivo(s): "
            f"{por['transcricoes']} transcrição(ões), {por['htmls']} HTML(s) e {por['backups']} backup(s). "
            "A limpeza real só roda pela linha de comando."
        )

    st.subheader("Documento de governança")
    if GOVERNANCA.is_file():
        st.markdown(_governanca_sem_mermaid(GOVERNANCA.read_text(encoding="utf-8")))
    else:
        st.caption("docs/GOVERNANCA.md não encontrado.")
