"""Painel: KPIs de atas e tarefas, gráficos e as últimas atividades da auditoria."""

import pandas as pd
import streamlit as st

from interface import comum


def _entidade(registro) -> str:
    alvo = registro.entidade or ""
    if registro.entidade_id is not None:
        alvo += f" #{registro.entidade_id}"
    return alvo.strip()


def render() -> None:
    comum.titulo("Painel", "Visão geral das atas, das tarefas e das últimas atividades.")
    resumo = comum.ler("resumo_painel")

    st.subheader("Atas por revisão")
    colunas = st.columns(3)
    for coluna, (status, rotulo) in zip(colunas, comum.ROTULO_REVISAO.items()):
        coluna.metric(rotulo, resumo.atas_por_revisao.get(status, 0))

    st.subheader("Tarefas")
    colunas = st.columns(4)
    colunas[0].metric("⏳ Pendentes", resumo.tarefas_por_status.get("pendente", 0))
    colunas[1].metric("🔄 Em andamento", resumo.tarefas_por_status.get("em_andamento", 0))
    colunas[2].metric("✅ Concluídas", resumo.tarefas_por_status.get("concluida", 0))
    colunas[3].metric(
        "⚠️ Vencidas", resumo.vencidas,
        help="Pendentes ou em andamento, de atas aprovadas, com prazo anterior a hoje.",
    )

    esquerda, direita = st.columns(2)
    with esquerda:
        st.markdown("**Tarefas por status**")
        st.bar_chart(
            pd.DataFrame(
                {"Tarefas": [resumo.tarefas_por_status[s] for s in comum.ROTULO_STATUS]},
                index=list(comum.ROTULO_STATUS.values()),
            ),
            color="#0284c7",
        )
    with direita:
        st.markdown("**Vencidas por dias de atraso**")
        st.bar_chart(
            pd.DataFrame(
                {"Tarefas": list(resumo.vencidas_por_atraso.values())},
                index=list(resumo.vencidas_por_atraso),
            ),
            color="#a12b2b",
        )
    st.markdown("**Tarefas em aberto por responsável**")
    if resumo.tarefas_abertas_por_responsavel:
        st.bar_chart(
            pd.DataFrame(
                {"Tarefas": list(resumo.tarefas_abertas_por_responsavel.values())},
                index=list(resumo.tarefas_abertas_por_responsavel),
            ),
            horizontal=True, color="#38bdf8",
        )
    else:
        st.caption("Nenhuma tarefa em aberto.")

    st.subheader("Últimas atividades")
    if not resumo.ultimas_atividades:
        st.caption("Nenhum evento na auditoria ainda.")
        return
    st.dataframe(
        pd.DataFrame(
            [
                {"Quando (UTC)": r.criado_em.replace("T", " ")[:16], "Evento": r.evento,
                 "Entidade": _entidade(r)}
                for r in resumo.ultimas_atividades
            ]
        ),
        hide_index=True, width="stretch",
    )
