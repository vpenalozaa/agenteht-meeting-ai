"""Tarefas: quadro por status, tabela com filtros, mudança de status e
simulação do follow-up (sem envio)."""

from datetime import date

import pandas as pd
import streamlit as st

import servicos
from database import TarefaError
from interface import comum
from models import StatusTarefa

CHAVE_MENSAGENS = "mensagens_tarefas"


def _etiquetas(tarefa, hoje: date) -> str:
    partes = []
    if tarefa.vencida(hoje):
        partes.append('<span class="etiqueta vencida">vencida</span>')
    if tarefa.status_revisao == "rascunho":
        partes.append('<span class="etiqueta rascunho">ata em rascunho</span>')
    elif tarefa.status_revisao == "rejeitada":
        partes.append('<span class="etiqueta neutra">ata rejeitada</span>')
    return " ".join(partes)


def _cartao(tarefa, hoje: date) -> None:
    with st.container(border=True):
        st.markdown(
            f'<div class="cartao-tarefa"><b>#{tarefa.id}</b> {comum._escapar(tarefa.descricao)}<br>'
            f'👤 {comum._escapar(tarefa.responsavel or "sem responsável")} · '
            f'📅 {comum._escapar(tarefa.prazo_exibicao() or "sem prazo")}<br>{_etiquetas(tarefa, hoje)}</div>',
            unsafe_allow_html=True,
        )
        if tarefa.trello_url:
            st.markdown(f"[🔗 Cartão no Trello]({tarefa.trello_url})")


def _mudar_status(tarefas) -> None:
    st.subheader("Mudar o status")
    if not tarefas:
        st.caption("Nenhuma tarefa na lista filtrada.")
        return
    with st.form("mudar_status"):
        tarefa_id = st.selectbox(
            "Tarefa", [t.id for t in tarefas],
            format_func=lambda i: next(f"#{t.id} — {t.descricao} ({t.status.value})" for t in tarefas if t.id == i),
        )
        novo = st.selectbox("Novo status", [s.value for s in StatusTarefa],
                            format_func=lambda s: comum.ROTULO_STATUS[s])
        enviar = st.form_submit_button("Mudar status", type="primary")
    if not enviar:
        return
    try:
        resultado = servicos.mudar_status_tarefa(tarefa_id, novo)
    except TarefaError as erro:
        comum.mostrar_erro(erro)
        return
    mensagens = [("success", f"Tarefa #{tarefa_id}: {resultado.anterior.value} → {resultado.tarefa.status.value}.")]
    if resultado.trello is not None:
        tipo = "info" if resultado.trello.simulado else ("success" if resultado.trello.ok else "warning")
        mensagens.append((tipo, f"Trello: {resultado.trello.mensagem}"))
    comum.guardar_mensagens(CHAVE_MENSAGENS, mensagens)
    comum.apos_alteracao()
    st.rerun()


def _followup() -> None:
    st.subheader("Follow-up das tarefas vencidas")
    st.caption(
        "Mostra o que seria cobrado e de quem, sem enviar nada. O envio real (n8n) e a limpeza "
        "de dados reais ficam só na linha de comando: `python src/main.py followup` e "
        "`python src/main.py limpar-dados --aplicar`."
    )
    if not st.button("📬 Simular follow-up"):
        return
    try:
        simulacao = servicos.simular_followup()
    except servicos.ServicoError as erro:
        comum.mostrar_erro(erro)
        return
    if not simulacao.cobrancas:
        st.info("Nenhuma cobrança seria enviada hoje.")
    for cobranca in simulacao.cobrancas:
        st.markdown(f"**{cobranca.responsavel}** → `{cobranca.destino}` — {len(cobranca.tarefas)} tarefa(s)")
        st.dataframe(
            pd.DataFrame(
                [{"Nº": t["id"], "Tarefa": t["descricao"], "Prazo": t["prazo"], "Dias de atraso": t["dias_atraso"]}
                 for t in cobranca.tarefas]
            ),
            hide_index=True, width="stretch",
        )
    if simulacao.sem_email:
        st.warning("Sem e-mail em config/responsaveis.json (não seriam cobrados): " + ", ".join(
            f"{nome} ({n})" for nome, n in simulacao.sem_email.items()))
    if simulacao.cobradas_recentemente:
        st.caption(f"{simulacao.cobradas_recentemente} tarefa(s) cobradas recentemente ficariam de fora.")


def render() -> None:
    comum.titulo("Tarefas", "Quadro por status, filtros e mudança de status.")
    comum.mostrar_mensagens(CHAVE_MENSAGENS)
    hoje = date.today()

    colunas = st.columns(4)
    status = colunas[0].selectbox(
        "Status", [""] + [s.value for s in StatusTarefa],
        format_func=lambda s: "Todos" if not s else comum.ROTULO_STATUS[s],
    )
    responsavel = colunas[1].text_input("Responsável", help="Ignora maiúsculas e acentos.")
    atas = comum.ler("listar_atas", None)
    ata_id = colunas[2].selectbox(
        "Ata", [None] + [a.id for a in atas],
        format_func=lambda i: "Todas" if i is None else f"#{i}",
    )
    vencidas = colunas[3].checkbox("Só vencidas")
    tarefas = comum.ler("listar_tarefas", status or None, responsavel.strip() or None, vencidas, ata_id)

    st.subheader("Quadro")
    quadro = servicos.colunas_kanban(tarefas)
    for coluna, (nome, lista) in zip(st.columns(len(quadro)), quadro.items()):
        with coluna:
            st.markdown(f"**{nome}** ({len(lista)})")
            for tarefa in lista:
                _cartao(tarefa, hoje)

    st.subheader(f"Tabela ({len(tarefas)})")
    if tarefas:
        st.dataframe(
            pd.DataFrame(
                [
                    {"Nº": t.id, "Tarefa": t.descricao, "Status": comum.ROTULO_STATUS[t.status.value],
                     "Responsável": t.responsavel or "—", "Prazo": t.prazo_exibicao() or "—",
                     "Vencida": "sim" if t.vencida(hoje) else "", "Ata": f"#{t.ata_id}",
                     "Revisão da ata": t.status_revisao, "Cartão": t.trello_url}
                    for t in tarefas
                ]
            ),
            hide_index=True, width="stretch",
            column_config={"Cartão": st.column_config.LinkColumn("Cartão", display_text="abrir")},
        )
    else:
        st.caption("Nenhuma tarefa encontrada.")

    st.divider()
    _mudar_status(tarefas)
    st.divider()
    _followup()
