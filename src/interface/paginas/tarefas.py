"""Tarefas: quadro por status com cartões compactos, tabela com filtros e
mudança de status. (A simulação do follow-up fica em Configurações.)"""

from datetime import date

import pandas as pd
import streamlit as st

import servicos
from database import TarefaError
from datas import data_iso, formatar_br
from interface import comum, tema
from models import StatusTarefa

CHAVE_MENSAGENS = "mensagens_tarefas"


def _prazo_br(tarefa) -> str | None:
    data = data_iso(tarefa.prazo_data)
    return formatar_br(data) if data else (tarefa.prazo or None)


def _dias_atraso(tarefa, hoje: date) -> int | None:
    if not tarefa.vencida(hoje):
        return None
    return (hoje - data_iso(tarefa.prazo_data)).days


def _cartao(tarefa, hoje: date) -> str:
    return tema.cartao_tarefa(
        id_=tarefa.id,
        descricao=tarefa.descricao,
        responsavel=tarefa.responsavel,
        status=tarefa.status.value,
        prazo=_prazo_br(tarefa),
        dias_atraso=_dias_atraso(tarefa, hoje),
        trello_url=tarefa.trello_url,
        ata_id=tarefa.ata_id,
        ata_em_rascunho=tarefa.status_revisao == "rascunho",
    )


def _mudar_status(tarefas) -> None:
    comum.secao("Mudar o status", "Fora do modo demonstração, o cartão do Trello acompanha.", "🔁")
    if not tarefas:
        comum.vazio("Nenhuma tarefa na lista filtrada", "Ajuste os filtros acima.", "🔎")
        return
    with st.form("mudar_status", border=False):
        colunas = st.columns([3, 2, 1], vertical_alignment="bottom")
        tarefa_id = colunas[0].selectbox(
            "Tarefa", [t.id for t in tarefas],
            format_func=lambda i: next(f"#{t.id} — {t.descricao} ({t.status.value})" for t in tarefas if t.id == i),
        )
        novo = colunas[1].selectbox("Novo status", [s.value for s in StatusTarefa],
                                    format_func=lambda s: comum.ROTULO_STATUS[s])
        enviar = colunas[2].form_submit_button("Mudar status", type="primary")
    if not enviar:
        return
    try:
        with st.spinner("Gravando o status…"):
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


def render() -> None:
    comum.titulo("Tarefas", "O que cada pessoa precisa fazer, com prazo. Mude o status quando avançar.")
    comum.mostrar_mensagens(CHAVE_MENSAGENS)
    hoje = date.today()

    with st.container(border=True):
        colunas = st.columns([1.2, 1.4, 1, 1], vertical_alignment="bottom")
        status = colunas[0].selectbox(
            "Status", [""] + [s.value for s in StatusTarefa],
            format_func=lambda s: "Todos" if not s else comum.ROTULO_STATUS[s],
        )
        responsavel = colunas[1].text_input("Responsável", placeholder="Ex.: Marina",
                                            help="Ignora maiúsculas e acentos.")
        atas = comum.ler("listar_atas", None)
        ata_id = colunas[2].selectbox(
            "Ata", [None] + [a.id for a in atas],
            format_func=lambda i: "Todas" if i is None else f"#{i}",
        )
        vencidas = colunas[3].toggle("Só vencidas")
    tarefas = comum.ler("listar_tarefas", status or None, responsavel.strip() or None, vencidas, ata_id)

    if not tarefas:
        comum.vazio("Nenhuma tarefa encontrada", "Ajuste os filtros ou envie uma reunião com tarefas.", "🔎")
        st.button("🎙️ Enviar uma reunião", key="principal_tarefas_vazio",
                  on_click=comum.ir_para, args=(comum.PAGINA_NOVA_ATA,))
    else:
        comum.secao("Quadro", "Canceladas ficam só na tabela.", "🗂️")
        quadro = servicos.colunas_kanban(tarefas)
        for coluna, (nome, lista) in zip(st.columns(len(quadro)), quadro.items()):
            with coluna:
                comum.mostrar(
                    f'<div class="ah-coluna-titulo"><span>{tema.esc(nome)}</span>'
                    f'<span class="ah-selo ah-selo--sem">{len(lista)}</span></div>'
                )
                if not lista:
                    comum.vazio("Vazio", "Nenhuma tarefa nesta coluna.", "·")
                for tarefa in lista:
                    comum.mostrar(_cartao(tarefa, hoje))

        comum.secao(f"Tabela ({len(tarefas)})", icone="📄")
        st.dataframe(
            pd.DataFrame(
                [
                    {"Nº": t.id, "Tarefa": t.descricao,
                     "Status": f"{tema.STATUS[t.status.value][1]} {tema.STATUS[t.status.value][0]}",
                     "Responsável": t.responsavel or "—", "Prazo": _prazo_br(t) or "—",
                     "Vencida": f"⏰ {_dias_atraso(t, hoje)} dia(s)" if t.vencida(hoje) else "",
                     "Ata": f"#{t.ata_id}",
                     "Revisão da ata": f"{tema.STATUS[t.status_revisao][1]} {tema.STATUS[t.status_revisao][0]}",
                     "Cartão": tema.url_segura(t.trello_url)}
                    for t in tarefas
                ]
            ),
            hide_index=True, width="stretch",
            column_config={"Cartão": st.column_config.LinkColumn("Cartão", display_text="abrir")},
        )

    st.divider()
    _mudar_status(tarefas)
    st.divider()
