"""Painel: KPIs em cartões, gráficos com a paleta do tema e a atividade recente."""

import altair as alt
import pandas as pd
import streamlit as st

from interface import comum, tema


def _entidade(registro) -> str:
    alvo = registro.entidade or ""
    if registro.entidade_id is not None:
        alvo += f" #{registro.entidade_id}"
    return alvo.strip()


def _grafico_barras(dados: pd.DataFrame, cores: list[str], horizontal: bool = False) -> alt.Chart:
    """Barras com cores explícitas, eixos legíveis e grade leve."""
    paleta = tema.paleta_atual()
    # Contagens são inteiras: sem frações no eixo.
    eixo_valor = alt.Axis(format="d", tickMinStep=1)
    if horizontal:
        categoria = alt.Y("Categoria:N", sort=None, title=None, axis=alt.Axis(labelAngle=0))
        valor = alt.X("Tarefas:Q", title="Tarefas", axis=eixo_valor)
    else:
        categoria = alt.X("Categoria:N", sort=None, title=None, axis=alt.Axis(labelAngle=0))
        valor = alt.Y("Tarefas:Q", title="Tarefas", axis=eixo_valor)
    eixo = dict(labelColor=paleta.texto_suave, titleColor=paleta.texto_suave, labelFontSize=12,
                gridColor=paleta.borda, gridOpacity=0.5, domainColor=paleta.borda, tickColor=paleta.borda,
                labelFont="Inter", titleFont="Inter", labelLimit=220)
    grafico = (
        alt.Chart(dados)
        .mark_bar(cornerRadiusEnd=4)
        .encode(
            categoria,
            valor,
            color=alt.Color("Categoria:N", scale=alt.Scale(domain=list(dados["Categoria"]), range=cores), legend=None),
            tooltip=["Categoria", "Tarefas"],
        )
        .properties(height=max(160, 36 * len(dados)) if horizontal else 260)
        .configure_axis(**eixo)
        .configure_view(strokeWidth=0)
        .configure(background="transparent")
    )
    return grafico


def render() -> None:
    comum.titulo("Painel", "Visão geral das atas, das tarefas e das últimas atividades.")
    resumo = comum.ler("resumo_painel")
    paleta = tema.paleta_atual()

    if resumo.total_atas == 0:
        comum.vazio("Nenhuma ata ainda", "Analise a primeira reunião na página Nova reunião.", "🎙️")

    comum.secao("Atas por revisão", "Só as aprovadas têm efeito (e-mail, Trello, cobrança).", "📋")
    colunas = st.columns(3)
    subtextos = {"rascunho": "aguardando revisão", "aprovada": "com efeito", "rejeitada": "sem efeito"}
    for coluna, (status, rotulo) in zip(colunas, comum.ROTULO_REVISAO.items()):
        coluna.metric(rotulo, resumo.atas_por_revisao.get(status, 0), delta=subtextos[status],
                      delta_color="off", delta_arrow="off", border=True)

    comum.secao("Tarefas", f"{resumo.total_tarefas} no total.", "✅")
    status = resumo.tarefas_por_status
    abertas = status.get("pendente", 0) + status.get("em_andamento", 0)
    colunas = st.columns(4)
    colunas[0].metric("⏳ Pendentes", status.get("pendente", 0), delta="a fazer", delta_color="off",
                      delta_arrow="off", border=True)
    colunas[1].metric("🔄 Em andamento", status.get("em_andamento", 0), delta="em execução",
                      delta_color="off", delta_arrow="off", border=True)
    colunas[2].metric("✅ Concluídas", status.get("concluida", 0), delta="entregues", delta_color="off",
                      delta_arrow="off", border=True)
    colunas[3].metric(
        "⚠️ Vencidas", resumo.vencidas, delta=f"de {abertas} em aberto", delta_color="off",
        delta_arrow="off", border=True,
        help="Pendentes ou em andamento, de atas aprovadas, com prazo anterior a hoje.",
    )

    esquerda, direita = st.columns(2)
    with esquerda:
        comum.secao("Tarefas por status", icone="📊")
        if resumo.total_tarefas:
            chaves = list(comum.ROTULO_STATUS)
            dados = pd.DataFrame({"Categoria": [comum.ROTULO_STATUS[c] for c in chaves],
                                  "Tarefas": [status[c] for c in chaves]})
            st.altair_chart(_grafico_barras(dados, [paleta.cores[c] for c in chaves]), width="stretch")
        else:
            comum.vazio("Sem tarefas", "As tarefas das atas aparecem aqui.", "📊")
    with direita:
        comum.secao("Vencidas por dias de atraso", icone="⏰")
        if resumo.vencidas:
            dados = pd.DataFrame({"Categoria": list(resumo.vencidas_por_atraso),
                                  "Tarefas": list(resumo.vencidas_por_atraso.values())})
            tons = [tema.misturar(paleta.cores["vencida"], paleta.superficie, a) for a in (0.55, 0.7, 0.85, 1.0)]
            st.altair_chart(_grafico_barras(dados, tons), width="stretch")
        else:
            comum.vazio("Nada vencido", "Ótimo: nenhuma tarefa de ata aprovada passou do prazo.", "🎉")

    comum.secao("Tarefas em aberto por responsável", icone="👥")
    if resumo.tarefas_abertas_por_responsavel:
        dados = pd.DataFrame({"Categoria": list(resumo.tarefas_abertas_por_responsavel),
                              "Tarefas": list(resumo.tarefas_abertas_por_responsavel.values())})
        st.altair_chart(_grafico_barras(dados, [paleta.primaria] * len(dados), horizontal=True), width="stretch")
    else:
        comum.vazio("Ninguém com tarefa em aberto", "Quando houver pendências, elas aparecem por pessoa.", "👥")

    comum.secao("Atividade recente", "Últimas atividades registradas na auditoria.", "🧾")
    if not resumo.ultimas_atividades:
        comum.vazio("Nenhum evento na auditoria ainda", "Gere, aprove ou rejeite uma ata para ver a atividade.", "🧾")
        return
    comum.mostrar(tema.painel_atividades([
        tema.atividade(r.evento, _entidade(r), r.criado_em.replace("T", " ")[:16] + " UTC")
        for r in resumo.ultimas_atividades
    ]))
