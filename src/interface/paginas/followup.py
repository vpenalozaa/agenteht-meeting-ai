"""Configurações → Follow-up (simulação): o que seria cobrado e de quem,
sem enviar nada. O envio real fica só na linha de comando."""

import pandas as pd
import streamlit as st

import servicos
from datas import data_iso, formatar_br
from interface import comum, tema


def render() -> None:
    comum.titulo("Follow-up (simulação)", "Veja quem seria cobrado pelas tarefas vencidas. Nada é enviado.")
    _followup()


def _followup() -> None:
    comum.secao("Follow-up das tarefas vencidas", "Simulação: mostra o que seria cobrado e de quem, sem enviar nada.", "📬")
    st.caption(
        "O envio real (n8n) e a limpeza de dados reais ficam só na linha de comando: "
        "`python src/main.py followup` e `python src/main.py limpar-dados --aplicar`."
    )
    if not st.button("📬 Simular follow-up"):
        return
    try:
        with st.spinner("Calculando as cobranças…"):
            simulacao = servicos.simular_followup()
    except servicos.ServicoError as erro:
        comum.mostrar_erro(erro)
        return
    if not simulacao.cobrancas:
        comum.vazio("Nenhuma cobrança seria enviada hoje", "Tarefas vencidas de atas aprovadas aparecem aqui.", "📭")
    for cobranca in simulacao.cobrancas:
        comum.mostrar(
            f'<div class="ah-secao"><div class="ah-secao-titulo">{tema.pessoa(cobranca.responsavel)}'
            f'<span class="ah-suave">→ {tema.codigo(cobranca.destino)} · {len(cobranca.tarefas)} tarefa(s)</span>'
            "</div></div>"
        )
        st.dataframe(
            pd.DataFrame(
                [{"Nº": t["id"], "Tarefa": t["descricao"],
                  "Prazo": formatar_br(data_iso(t["prazo"])) if data_iso(t["prazo"]) else t["prazo"],
                  "Dias de atraso": t["dias_atraso"]}
                 for t in cobranca.tarefas]
            ),
            hide_index=True, width="stretch",
        )
    if simulacao.sem_email:
        st.warning("Sem e-mail em config/responsaveis.json (não seriam cobrados): " + ", ".join(
            f"{nome} ({n})" for nome, n in simulacao.sem_email.items()), icon="📇")
    if simulacao.cobradas_recentemente:
        st.caption(f"{simulacao.cobradas_recentemente} tarefa(s) cobradas recentemente ficariam de fora.")
