"""Atas: lista com filtro, a ata completa e as ações de revisão e exclusão."""

import pandas as pd
import streamlit as st

import revisao
import servicos
from database import RevisaoError, TarefaError
from interface import comum

CHAVE_MENSAGENS = "mensagens_atas"


def _efeito(efeito: servicos.Efeito | None) -> tuple[str, str] | None:
    if efeito is None:
        return None
    if efeito.simulado:
        return ("info", efeito.mensagem)
    return ("success" if efeito.ok else "warning", efeito.mensagem)


def _executar(acao, *args):
    """Roda a ação; erro previsível vira mensagem. Devolve o resultado ou None."""
    try:
        return acao(*args)
    except (RevisaoError, TarefaError, servicos.ServicoError) as erro:
        comum.mostrar_erro(erro)
        return None


def _aprovar(ata_id: int) -> None:
    with st.form(f"aprovar_{ata_id}"):
        por = st.text_input("Aprovado por", value=revisao.revisor_padrao())
        trello = st.checkbox("Criar os cartões no Trello",
                             help="Também ligado por TRELLO_ENVIO_AUTOMATICO=1 no .env.")
        if not st.form_submit_button("✅ Aprovar", type="primary"):
            return
    resultado = _executar(servicos.aprovar_ata, ata_id, por, trello)
    if resultado is None:
        return
    mensagens = [("success", f"Ata #{ata_id} aprovada por {resultado.registro.revisada_por}.")]
    for efeito in (resultado.html, resultado.email, resultado.trello, *resultado.vencimentos):
        if (mensagem := _efeito(efeito)) is not None:
            mensagens.append(mensagem)
    comum.guardar_mensagens(CHAVE_MENSAGENS, mensagens)
    comum.apos_alteracao()
    st.rerun()


def _rejeitar(ata_id: int) -> None:
    with st.form(f"rejeitar_{ata_id}"):
        motivo = st.text_area("Motivo da rejeição (obrigatório)")
        por = st.text_input("Rejeitado por", value=revisao.revisor_padrao())
        if not st.form_submit_button("🚫 Rejeitar"):
            return
    if not motivo.strip():
        st.error("Informe o motivo da rejeição.")
        return
    resultado = _executar(servicos.rejeitar_ata, ata_id, motivo, por)
    if resultado is None:
        return
    mensagens = [("success", f"Ata #{ata_id} rejeitada. Tarefas canceladas: {resultado.canceladas}.")]
    if resultado.simulado:
        mensagens.append(("info", "Cartões do Trello: arquivamento simulado (modo demonstração)."))
    elif resultado.cartoes_arquivados:
        mensagens.append(("success", f"Cartões arquivados no Trello: {resultado.cartoes_arquivados}."))
    mensagens += [("warning", aviso) for aviso in resultado.avisos]
    comum.guardar_mensagens(CHAVE_MENSAGENS, mensagens)
    comum.apos_alteracao()
    st.rerun()


def _excluir(ata_id: int) -> None:
    st.markdown(
        "Apaga a ata e as tarefas dela, arquiva os cartões no Trello e apaga os HTMLs e a "
        "transcrição em cache. Um backup do banco é feito antes. **Não dá para desfazer pela "
        "interface.**"
    )
    entendi = st.checkbox("Entendo que a exclusão é definitiva", key=f"entendi_{ata_id}")
    digitado = st.text_input(f"Digite o número da ata ({ata_id}) para confirmar", key=f"confirma_{ata_id}")
    pronto = entendi and digitado.strip() == str(ata_id)
    if not st.button("🗑️ Excluir definitivamente", disabled=not pronto, key=f"excluir_{ata_id}"):
        return
    resultado = _executar(servicos.excluir_ata, ata_id, digitado)
    if resultado is None:
        return
    mensagens = [
        ("success", f"Ata #{ata_id} excluída com {resultado.tarefas} tarefa(s). "
                    f"HTMLs apagados: {len(resultado.htmls)}; transcrições em cache: {len(resultado.transcricoes)}."),
        ("info", f"Backup do banco antes da exclusão: {resultado.backup.name}. Ele ainda contém "
                 "a ata até sair pela retenção (limpar-dados)."),
    ]
    if resultado.cartoes and resultado.cartoes_arquivados:
        mensagens.append(("success", f"Cartões arquivados no Trello: {resultado.cartoes_arquivados}."))
    mensagens += [("warning", aviso) for aviso in resultado.avisos]
    comum.guardar_mensagens(CHAVE_MENSAGENS, mensagens)
    for chave in (f"entendi_{ata_id}", f"confirma_{ata_id}"):
        st.session_state.pop(chave, None)
    comum.apos_alteracao()
    st.rerun()


def render() -> None:
    comum.titulo("Atas", "Revise as atas geradas pela IA: só as aprovadas têm efeito.")
    comum.mostrar_mensagens(CHAVE_MENSAGENS)

    filtro = st.selectbox(
        "Status de revisão", ["todas", "rascunho", "aprovada", "rejeitada"],
        format_func=lambda s: "Todas" if s == "todas" else comum.ROTULO_REVISAO[s],
    )
    atas = comum.ler("listar_atas", None if filtro == "todas" else filtro)
    if not atas:
        st.info("Nenhuma ata encontrada.")
        return
    st.dataframe(
        pd.DataFrame(
            [
                {"Nº": a.id, "Revisão": comum.ROTULO_REVISAO.get(a.status_revisao, a.status_revisao),
                 "Tipo": a.ata.tipo_reuniao, "Data": a.ata.data_reuniao or "—",
                 "Arquivo": a.arquivo_origem, "Tarefas": a.total_tarefas,
                 "Revisada por": a.revisada_por or "—"}
                for a in atas
            ]
        ),
        hide_index=True, width="stretch",
    )

    ata_id = st.selectbox(
        "Abrir a ata", [a.id for a in atas],
        format_func=lambda i: next(f"#{a.id} — {a.ata.tipo_reuniao} ({a.status_revisao})" for a in atas if a.id == i),
    )
    try:
        detalhe = comum.ler("ver_ata", ata_id)
    except RevisaoError as erro:
        comum.mostrar_erro(erro)
        return
    registro = detalhe.registro

    st.divider()
    st.subheader(f"Ata #{registro.id} · {comum.ROTULO_REVISAO.get(registro.status_revisao)}")
    if registro.status_revisao == "rascunho":
        st.warning("RASCUNHO — aguardando revisão. Nada foi enviado ainda (e-mail, Trello, cobrança).")
    elif registro.revisada_por:
        verbo = "Rejeitada" if registro.status_revisao == "rejeitada" else "Aprovada"
        st.caption(f"{verbo} por {registro.revisada_por} em {registro.revisada_em or '—'}")
    if registro.motivo_rejeicao:
        st.caption(f"Motivo: {registro.motivo_rejeicao}")
    comum.mostrar_ata(registro.ata)
    st.download_button(
        "⬇️ Baixar o HTML da ata", servicos.html_da_ata(registro.id),
        file_name=f"ata_{registro.id}.html", mime="text/html",
    )

    st.divider()
    st.subheader("Ações")
    if registro.status_revisao == "rascunho":
        with st.expander("✅ Aprovar", expanded=True):
            _aprovar(registro.id)
    if registro.status_revisao != "rejeitada":
        with st.expander("🚫 Rejeitar"):
            _rejeitar(registro.id)
    with st.expander("🗑️ Excluir (direito do titular)"):
        _excluir(registro.id)
