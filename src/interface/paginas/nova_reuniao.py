"""Nova reunião: envia um arquivo, analisa com o Gemini e mostra o rascunho."""

from pathlib import Path

import streamlit as st

import anonimizacao
import servicos
from interface import comum, tema

FORMATOS = ["txt", "vtt", "docx", "mp3", "wav", "m4a", "ogg", "mp4", "mov", "mkv", "webm"]
MIDIA = {".mp3", ".wav", ".m4a", ".ogg", ".mp4", ".mov", ".mkv", ".webm"}


def render() -> None:
    comum.titulo("Nova reunião", "Envie a transcrição ou a gravação para gerar a ata.")

    if servicos.modo_demo():
        st.info(
            "**Desabilitada no modo demonstração.** A análise envia a reunião ao Gemini, e o "
            "modo demonstração bloqueia qualquer chamada externa. Veja as atas de exemplo na "
            "página Atas.",
            icon="🧪",
        )
        st.file_uploader("Arquivo da reunião", type=FORMATOS, disabled=True)
        st.button("Analisar", disabled=True, type="primary")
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
    if arquivo is None:
        comum.vazio("Nenhum arquivo enviado", "Arraste a transcrição ou a gravação para o campo acima.", "📤")
    elif Path(arquivo.name).suffix.lower() in MIDIA:
        st.warning(
            "Áudio e vídeo vão inteiros ao Gemini para serem transcritos e **não são "
            "anonimizáveis**: a anonimização vale só para a análise do texto transcrito.",
            icon="🎧",
        )

    if not st.button("Analisar", disabled=arquivo is None, type="primary"):
        return
    with st.status("Analisando a reunião…", expanded=True) as progresso:
        try:
            progresso.write("Lendo o arquivo e enviando ao Gemini…")
            resultado = servicos.analisar_arquivo(arquivo.name, arquivo.getvalue(), data, anonimizar)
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
    comum.mostrar_ata(resultado.ata)
