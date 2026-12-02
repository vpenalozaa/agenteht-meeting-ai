"""Nova reunião: envia um arquivo, analisa com o Gemini e mostra o rascunho."""

from pathlib import Path

import streamlit as st

import anonimizacao
import demo
import destinatarios
import revisao
import servicos
from interface import comum, tema

FORMATOS = ["txt", "vtt", "docx", "mp3", "wav", "m4a", "ogg", "mp4", "mov", "mkv", "webm"]
CHAVE_EXEMPLO = "nova_reuniao_ver_exemplo"
MIDIA = {".mp3", ".wav", ".m4a", ".ogg", ".mp4", ".mov", ".mkv", ".webm"}


def render() -> None:
    comum.titulo("Nova reunião", "Envie a transcrição ou a gravação para gerar a ata.")

    if servicos.modo_demo():
        _exemplo_da_demo()
        return

    st.warning(
        "Cada análise usa a cota da API do Gemini (no plano gratuito, cerca de 20 "
        "requisições por dia por modelo).",
        icon="💳",
    )
    with st.container(border=True):
        arquivo = st.file_uploader(
            "Arquivo da reunião", type=FORMATOS,
            help="Transcrição .txt (UTF-8, falas \"Nome: fala\"), transcrição do Teams "
                 "(.vtt/.docx) ou gravação em áudio/vídeo.",
        )
        colunas = st.columns(2)
        data = colunas[0].date_input(
            "Data da reunião (opcional)", value=None, format="DD/MM/YYYY",
            help="Referência para converter prazos como \"sexta\" em datas.",
        )
        with colunas[1]:
            st.write("")
            anonimizar = st.toggle(
                "Anonimizar dados pessoais antes de enviar ao Gemini",
                value=anonimizacao.anonimizacao_ligada(),
                help="E-mails, telefones, CPFs, CNPJs, nomes dos participantes e termos sensíveis "
                     "viram marcadores.",
            )
    envio = _opcoes_de_envio()
    if arquivo is None:
        comum.vazio("Nenhum arquivo enviado", "Arraste a transcrição ou a gravação para o campo acima.", "📤")
    elif Path(arquivo.name).suffix.lower() in MIDIA:
        st.warning(
            "Áudio e vídeo vão inteiros ao Gemini para serem transcritos e **não são "
            "anonimizáveis**: a anonimização vale só para a análise do texto transcrito.",
            icon="🎧",
        )

    if not st.button("Analisar", disabled=arquivo is None or not envio["pronto"], type="primary"):
        return
    with st.status("Analisando a reunião…", expanded=True) as progresso:
        try:
            progresso.write("Lendo o arquivo e enviando ao Gemini…")
            resultado = servicos.analisar_arquivo(
                arquivo.name, arquivo.getvalue(), data, anonimizar,
                destinatarios=envio["emails"], aprovar_e_enviar=envio["automatico"],
                producao=envio["producao"], confirmar_total=envio["confirmar_total"],
                por=revisao.revisor_padrao(),
            )
        except servicos.ServicoError as erro:
            progresso.update(label="A análise não foi concluída", state="error")
            comum.mostrar_erro(erro)
            return
        progresso.update(label="Análise concluída", state="complete")
    comum.apos_alteracao()
    for aviso in resultado.avisos:
        st.warning(aviso, icon="⚠️")
    if resultado.ata_id is None:
        st.warning("A ata não foi gravada no histórico (veja o terminal).", icon="⚠️")
    elif resultado.status_revisao == "rascunho":
        comum.mostrar(tema.selo("rascunho"))
        st.info(
            f"📝 Ata #{resultado.ata_id} salva como **rascunho**: nada foi enviado. "
            "Revise, aprove ou rejeite na página Atas.",
        )
    else:
        st.success(f"Ata #{resultado.ata_id} salva ({resultado.status_revisao}).", icon="✅")
    if resultado.destinatarios:
        st.caption(f"📧 {len(resultado.destinatarios)} destinatário(s) gravado(s) na ata.")
    if resultado.aprovacao is not None:
        st.warning("Ata aprovada automaticamente, sem conferência humana (registrado na auditoria).",
                   icon="⚡")
        for efeito in (resultado.aprovacao.html, resultado.aprovacao.email):
            if efeito.simulado:
                st.info(efeito.mensagem, icon="ℹ️")
            elif efeito.ok:
                st.success(efeito.mensagem, icon="✅")
            else:
                st.warning(efeito.mensagem, icon="⚠️")
    comum.mostrar_ata(resultado.ata)


def _exemplo_da_demo() -> None:
    """Demonstração: sem upload e sem destinatários. Mostra uma reunião fictícia
    e a ata pronta que o agente gera para ela (nada vai ao Gemini)."""
    st.info(
        "**Envio de arquivo indisponível na demonstração.** Veja abaixo uma reunião de "
        "exemplo (fictícia) e o resultado que o agente gera para ela. Nada é enviado ao Gemini.",
        icon="🧪",
    )
    comum.secao("Reunião de exemplo", "Transcrição fictícia no formato \"Nome: fala\".", "🎙️")
    st.code(demo.TRANSCRICAO_EXEMPLO, language=None, wrap_lines=True)
    if st.button("Ver resultado de exemplo", type="primary"):
        st.session_state[CHAVE_EXEMPLO] = True
    if not st.session_state.get(CHAVE_EXEMPLO):
        return
    comum.mostrar(tema.selo("rascunho"))
    st.success("Ata de exemplo pronta (gerada antes, com dados fictícios). Na instalação real, ela "
               "nasce como rascunho e só tem efeito depois da revisão humana.", icon="✅")
    comum.mostrar_ata(demo.ata_de_exemplo())


def _opcoes_de_envio() -> dict:
    """Destinatários e opções de envio; "pronto" diz se dá para analisar."""
    with st.container(border=True):
        texto = st.text_area(
            "Enviar a ata para",
            placeholder="ana@exemplo.com, bruno@exemplo.com",
            help=f"E-mails separados por vírgula, ponto e vírgula ou quebra de linha (até "
                 f"{destinatarios.MAX_DESTINATARIOS}). O e-mail só sai depois da aprovação.",
        )
        leitura = destinatarios.ler(texto)
        total = len(leitura.validos)
        repetidos = f" ({leitura.duplicados} repetido(s) ignorado(s))" if leitura.duplicados else ""
        st.caption(f"📧 {total} destinatário(s) válido(s) reconhecido(s){repetidos}.")
        if (erro := leitura.erro()) is not None:
            st.error(erro, icon="✍️")
        automatico = st.checkbox(
            "Aprovar e enviar automaticamente (pula a revisão)", value=False,
            help="Desligado por padrão: a ata nasce rascunho e só sai depois da aprovação.",
        )
        producao = confirmado = False
        if automatico:
            st.warning("A ata será aprovada e enviada **sem conferência humana**. Isso fica "
                       "registrado na auditoria.", icon="⚡")
            producao = st.checkbox(
                "Enviar aos destinatários reais", value=False,
                help="Desmarcado, vale o modo teste: tudo vai para o endereço de teste do .env.",
            )
            if producao:
                confirmado = st.checkbox(f"Confirmo: {total} pessoa(s) vão receber a ata",
                                         value=False, disabled=total == 0)
    pronto = leitura.ok and (not producao or (confirmado and total > 0))
    return {
        "emails": leitura.validos, "automatico": automatico, "producao": producao,
        "confirmar_total": total if confirmado else None, "pronto": pronto,
    }
