"""Minhas atas: o resumo do que pede atenção, a lista em cartões, a ata em
abas, os destinatários e as ações (aprovar é a principal; reenviar,
rejeitar e excluir ficam em "Mais ações")."""

from datetime import datetime

import streamlit as st

import destinatarios
import revisao
import servicos
from database import RevisaoError, TarefaError
from interface import comum, tema
from interface.paginas import painel

CHAVE_MENSAGENS = "mensagens_atas"
FILTROS = ["todas", "rascunho", "aprovada", "rejeitada"]


def _momento_br(iso: str | None) -> str:
    """'2026-11-24T10:36:43' → '24/11/2026 10:36'."""
    try:
        return datetime.fromisoformat(iso).strftime("%d/%m/%Y %H:%M")
    except (TypeError, ValueError):
        return iso or "—"


def _efeito(efeito: servicos.Efeito | None) -> tuple[str, str] | None:
    if efeito is None:
        return None
    if efeito.simulado:
        return ("info", efeito.mensagem)
    return ("success" if efeito.ok else "warning", efeito.mensagem)


def _executar(acao, *args, carregando: str):
    """Roda a ação com indicador de carregamento; erro previsível vira mensagem."""
    try:
        with st.spinner(carregando):
            return acao(*args)
    except (RevisaoError, TarefaError, servicos.ServicoError) as erro:
        comum.mostrar_erro(erro)
        return None


def _opcao_producao(total: int, chave: str) -> tuple[bool, int | None, bool]:
    """Caixa "Enviar aos destinatários reais" + confirmação (dentro de um form).
    Devolve (producao, confirmar_total, ok)."""
    producao = st.checkbox(
        "Enviar aos destinatários reais", value=False, key=f"producao_{chave}",
        help=None if servicos.modo_demo() else
        "Desmarcado, vale o modo teste: tudo vai para o endereço de teste do .env.",
    )
    confirmado = st.checkbox(f"Confirmo: {total} pessoa(s) vão receber a ata", value=False,
                             key=f"confirma_envio_{chave}")
    if not producao:
        return False, None, True
    return True, (total if confirmado else None), confirmado and total > 0


def _erro_de_confirmacao(total: int) -> None:
    if total == 0:
        st.error("A ata não tem destinatários: não há para quem enviar em produção.", icon="✉️")
    else:
        st.error(f"Marque a confirmação: {total} pessoa(s) vão receber a ata.", icon="✉️")


def formulario_aprovacao(ata_id: int, total: int, chave: str, chave_mensagens: str) -> bool:
    """Botão principal "Aprovar ata" e, recolhidas, as opções da aprovação.
    Devolve True se aprovou (as mensagens ficam em `chave_mensagens`)."""
    with st.form(f"aprovar_{chave}_{ata_id}", border=False):
        enviar = st.form_submit_button("✅ Aprovar ata", type="primary", key=f"principal_aprovar_{chave}_{ata_id}")
        st.caption("Aprovar envia a ata por e-mail (n8n) e, se você pedir, cria os cartões no Trello.")
        with st.expander("Opções da aprovação"):
            por = st.text_input("Aprovado por", value=revisao.revisor_padrao(), disabled=servicos.modo_demo())
            trello = st.checkbox("Criar os cartões no Trello",
                                 help=None if servicos.modo_demo() else
                                 "Também ligado por TRELLO_ENVIO_AUTOMATICO=1 no .env.")
            producao, confirmar_total, ok = _opcao_producao(total, f"aprovar_{chave}_{ata_id}")
    if not enviar:
        return False
    if not ok:
        _erro_de_confirmacao(total)
        return False
    resultado = _executar(servicos.aprovar_ata, ata_id, por, trello, producao, confirmar_total,
                          carregando="Aprovando e executando as ações…")
    if resultado is None:
        return False
    mensagens = [("success", f"Ata #{ata_id} aprovada por {resultado.registro.revisada_por}.")]
    for efeito in (resultado.html, resultado.email, resultado.trello, *resultado.vencimentos):
        if (mensagem := _efeito(efeito)) is not None:
            mensagens.append(mensagem)
    comum.guardar_mensagens(chave_mensagens, mensagens)
    comum.apos_alteracao()
    return True


def botao_baixar(html: str, nome: str, principal: bool) -> None:
    """"Baixar ata" (HTML com a marca): principal ou secundário, conforme a tela."""
    st.download_button("⬇️ Baixar ata", html.encode("utf-8"), file_name=f"ata_{nome}.html", mime="text/html",
                       type="primary" if principal else "secondary",
                       key=f"{'principal_' if principal else ''}baixar_{nome}",
                       help="A ata em HTML, com a marca, para guardar ou encaminhar.")


def _reenviar(ata_id: int, total: int) -> None:
    st.caption("Gera o HTML de novo e avisa o n8n, com as mesmas regras do envio normal. Fica na auditoria.")
    with st.form(f"reenviar_{ata_id}", border=False):
        por = st.text_input("Pedido por", value=revisao.revisor_padrao(), disabled=servicos.modo_demo())
        producao, confirmar_total, ok = _opcao_producao(total, f"reenviar_{ata_id}")
        if not st.form_submit_button("📨 Reenviar e-mail"):
            return
    if not ok:
        _erro_de_confirmacao(total)
        return
    efeito = _executar(servicos.reenviar_email, ata_id, producao, confirmar_total, por,
                       carregando="Reenviando…")
    if efeito is None:
        return
    comum.guardar_mensagens(CHAVE_MENSAGENS, [_efeito(efeito)])
    comum.apos_alteracao()
    st.rerun()


def _destinatarios(registro) -> None:
    """Lista os destinatários; num rascunho, permite editá-los."""
    total = len(registro.destinatarios)
    comum.secao(f"Destinatários ({total})", "Quem recebe a ata por e-mail depois da aprovação.", "📧")
    if registro.destinatarios:
        comum.mostrar(tema.lista(list(registro.destinatarios)))
    else:
        comum.vazio("Sem destinatários", "Informe os e-mails para a ata ser enviada.", "📧")
    try:
        st.caption(f"Envio agora: {servicos.plano_de_envio(registro.id).descricao()}")
    except Exception as erro:  # noqa: BLE001 - a prévia nunca derruba a página
        comum.mostrar_erro(erro)
    if registro.status_revisao != "rascunho":
        return
    if servicos.modo_demo():
        st.caption("✏️ Editar destinatários: indisponível na demonstração (nenhum e-mail digitado é guardado).")
        return
    with st.expander("✏️ Editar destinatários"):
        chave = f"destinos_{registro.id}"
        texto = st.text_area("Enviar a ata para", value="\n".join(registro.destinatarios), key=chave,
                             help="Vírgula, ponto e vírgula ou quebra de linha; até "
                                  f"{destinatarios.MAX_DESTINATARIOS}.")
        leitura = destinatarios.ler(texto)
        st.caption(f"📧 {len(leitura.validos)} destinatário(s) válido(s) reconhecido(s).")
        if (erro := leitura.erro()) is not None:
            st.error(erro, icon="✍️")
        if not st.button("💾 Salvar destinatários", disabled=not leitura.ok, key=f"salvar_{chave}"):
            return
        if _executar(servicos.definir_destinatarios, registro.id, texto, revisao.revisor_padrao(),
                     carregando="Salvando…") is None:
            return
        st.session_state.pop(chave, None)
        comum.guardar_mensagens(CHAVE_MENSAGENS, [
            ("success", f"Destinatários da ata #{registro.id}: {len(leitura.validos)}.")])
        comum.apos_alteracao()
        st.rerun()


def _rejeitar(ata_id: int) -> None:
    st.caption("As tarefas em aberto viram canceladas e os cartões são arquivados. A ata sai da memória do agente.")
    with st.form(f"rejeitar_{ata_id}", border=False):
        motivo = st.text_area("Motivo da rejeição (obrigatório)", placeholder="Ex.: responsáveis trocados na transcrição")
        por = st.text_input("Rejeitado por", value=revisao.revisor_padrao(), disabled=servicos.modo_demo())
        if not st.form_submit_button("🚫 Rejeitar", type="secondary"):
            return
    if not motivo.strip():
        st.error("Informe o motivo da rejeição.", icon="✍️")
        return
    resultado = _executar(servicos.rejeitar_ata, ata_id, motivo, por, carregando="Rejeitando…")
    if resultado is None:
        return
    mensagens = [("success", f"Ata #{ata_id} rejeitada. Tarefas canceladas: {resultado.canceladas}.")]
    if resultado.simulado:
        mensagens.append(("info", "Cartões do Trello: arquivamento simulado (Trello indisponível na demonstração)."))
    elif resultado.cartoes_arquivados:
        mensagens.append(("success", f"Cartões arquivados no Trello: {resultado.cartoes_arquivados}."))
    mensagens += [("warning", aviso) for aviso in resultado.avisos]
    comum.guardar_mensagens(CHAVE_MENSAGENS, mensagens)
    comum.apos_alteracao()
    st.rerun()


def _excluir(ata_id: int) -> None:
    if servicos.modo_demo():
        st.info("Exclusão indisponível na demonstração. Na instalação local, ela apaga a ata, as "
                "tarefas, os HTMLs e a transcrição em cache, com backup antes e confirmação dupla.",
                icon="🧪")
        st.button("🗑️ Excluir definitivamente", disabled=True, key=f"perigo_excluir_{ata_id}")
        return
    st.warning(
        "Apaga a ata e as tarefas dela, arquiva os cartões no Trello e apaga os HTMLs e a "
        "transcrição em cache. Um backup do banco é feito antes. **Não dá para desfazer pela interface.**",
        icon="🗑️",
    )
    entendi = st.checkbox("Entendo que a exclusão é definitiva", key=f"entendi_{ata_id}")
    digitado = st.text_input(f"Digite o número da ata ({ata_id}) para confirmar", key=f"confirma_{ata_id}")
    pronto = entendi and digitado.strip() == str(ata_id)
    if not st.button("🗑️ Excluir definitivamente", disabled=not pronto, key=f"perigo_excluir_{ata_id}"):
        return
    resultado = _executar(servicos.excluir_ata, ata_id, digitado, carregando="Excluindo e fazendo o backup…")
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
    comum.titulo("Minhas atas", "Tudo o que já foi gerado. Atas em rascunho esperam a sua aprovação.")
    comum.mostrar_mensagens(CHAVE_MENSAGENS)
    resumo = comum.ler("resumo_painel")
    if resumo.total_atas == 0:
        comum.vazio("Nenhuma ata ainda", "Envie a primeira reunião: a ata aparece aqui assim que ficar pronta.", "🎙️")
        st.button("🎙️ Enviar primeira reunião", type="primary", key="principal_primeira",
                  on_click=comum.ir_para, args=(comum.PAGINA_NOVA_ATA,))
        return
    painel.resumo_compacto(resumo)
    with st.expander("📊 Ver gráficos e atividade recente"):
        painel.graficos_e_atividade(resumo)

    filtro = st.segmented_control(
        "Mostrar", FILTROS, default="todas",
        format_func=lambda s: "Todas" if s == "todas" else comum.ROTULO_REVISAO[s],
    ) or "todas"
    atas = comum.ler("listar_atas", None if filtro == "todas" else filtro)
    if not atas:
        comum.vazio("Nenhuma ata com esse filtro", "Escolha \"Todas\" para ver a lista completa.", "📋")
        return

    comum.mostrar(tema.grade([
        tema.cartao_ata(id_=a.id, titulo=a.ata.tipo_reuniao, data=a.ata.data_reuniao, arquivo=a.arquivo_origem,
                        revisao=a.status_revisao, tarefas=a.total_tarefas, revisada_por=a.revisada_por)
        for a in atas
    ]))

    st.write("")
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
    cabeca, selo = st.columns([4, 1])
    cabeca.subheader(f"Ata #{registro.id} · {registro.ata.tipo_reuniao}")
    with selo:
        comum.mostrar(tema.selo(registro.status_revisao))
    if registro.status_revisao == "rascunho":
        st.warning("RASCUNHO — aguardando revisão. Nada foi enviado ainda (e-mail, Trello, cobrança).", icon="📝")
    elif registro.revisada_por:
        verbo = "Rejeitada" if registro.status_revisao == "rejeitada" else "Aprovada"
        st.caption(f"{verbo} por {registro.revisada_por} em {_momento_br(registro.revisada_em)}")
    if registro.motivo_rejeicao:
        st.info(f"Motivo da rejeição: {registro.motivo_rejeicao}", icon="⛔")

    html = servicos.html_da_ata(registro.id)
    if registro.status_revisao == "rascunho":
        aprovar, baixar = st.columns([3, 2], vertical_alignment="top")
        with aprovar:
            if formulario_aprovacao(registro.id, len(registro.destinatarios), "atas", CHAVE_MENSAGENS):
                st.rerun()
        with baixar:
            botao_baixar(html, str(registro.id), principal=False)
    else:
        botao_baixar(html, str(registro.id), principal=True)

    comum.mostrar_ata_em_abas(registro.ata, html=html)
    _destinatarios(registro)

    comum.secao("Mais ações", "Reenviar, rejeitar e excluir pedem confirmação.", "⚙️")
    if registro.status_revisao == "aprovada":
        with st.expander("📨 Reenviar e-mail"):
            _reenviar(registro.id, len(registro.destinatarios))
    if registro.status_revisao != "rejeitada":
        with st.expander("🚫 Rejeitar esta ata"):
            _rejeitar(registro.id)
    with st.expander("🗑️ Excluir (direito do titular)"):
        _excluir(registro.id)
