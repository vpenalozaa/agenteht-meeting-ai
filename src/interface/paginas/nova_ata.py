"""Nova ata (tela inicial): fluxo guiado em 3 passos.

1 Enviar a reunião → 2 Processar → 3 Ver a ata. Um botão principal por
passo: "Gerar ata" (passo 1) e "Aprovar ata" (passo 3; "Baixar ata" é o
secundário). "Usar reunião de exemplo" mostra uma ata pronta, sem chamar a
API; em "Opções", "Analisar o exemplo de verdade" usa a cota.

Na demonstração não há envio de arquivo: o exemplo é o caminho, e o botão
principal do passo 3 é "Baixar ata" (não há aprovação).
"""

from pathlib import Path

import streamlit as st

import anonimizacao
import demo
import destinatarios
import revisao
import servicos
from exportar_html import gerar_html
from interface import comum, tema
from interface.paginas import atas

FORMATOS = ["txt", "vtt", "docx", "mp3", "wav", "m4a", "ogg", "mp4", "mov", "mkv", "webm"]
MIDIA = {".mp3", ".wav", ".m4a", ".ogg", ".mp4", ".mov", ".mkv", ".webm"}
CHAVE = "nova_ata"
CHAVE_MENSAGENS = "mensagens_nova_ata"
NOME_EXEMPLO = "reuniao_exemplo.txt"


def _estado() -> dict:
    return st.session_state.setdefault(CHAVE, {"passo": 1})


def recomecar() -> None:
    """Volta ao passo 1 (on_click)."""
    st.session_state[CHAVE] = {"passo": 1}


def _limite_mb() -> int:
    try:
        return int(st.get_option("server.maxUploadSize"))
    except Exception:  # noqa: BLE001
        return 200


def render() -> None:
    comum.titulo("Nova ata", "Envie a reunião e receba a ata pronta: resumo, decisões, tarefas, riscos e perguntas.")
    estado = _estado()
    topo = st.empty()
    if estado["passo"] == 3:
        topo.markdown(tema.passos(3), unsafe_allow_html=True)
        _passo_ver(estado)
        return
    topo.markdown(tema.passos(1), unsafe_allow_html=True)

    if servicos.modo_demo():
        _passo_enviar_demo(estado)
        return

    arquivo = st.file_uploader(
        "Arraste o arquivo da reunião aqui ou clique para escolher", type=FORMATOS,
        help="Transcrição em texto (.txt, falas no formato \"Nome: fala\"), transcrição do Teams "
             "(.vtt ou .docx) ou gravação em áudio ou vídeo.",
    )
    st.caption(
        f"Aceita texto (.txt), Teams (.vtt, .docx), áudio (.mp3, .wav, .m4a, .ogg) e vídeo "
        f"(.mp4, .mov, .mkv, .webm), até {_limite_mb()} MB. Cada análise usa a cota do Gemini."
    )
    if arquivo is not None and Path(arquivo.name).suffix.lower() in MIDIA:
        st.info("Áudio e vídeo são transcritos primeiro, o que leva alguns minutos. A anonimização vale "
                "só para a análise do texto transcrito.", icon="🎧")
    opcoes = _opcoes()

    gerar, exemplo = st.columns([1, 1])
    clicou_gerar = gerar.button("Gerar ata", type="primary", key="principal_gerar", width="stretch",
                                disabled=arquivo is None or not opcoes["pronto"],
                                help=None if arquivo else "Escolha o arquivo da reunião acima.")
    clicou_exemplo = exemplo.button("🧪 Usar reunião de exemplo", width="stretch",
                                    help="Mostra uma ata pronta na hora, sem usar a cota "
                                         "(em Opções dá para analisar o exemplo de verdade).")
    if clicou_gerar:
        _processar(topo, arquivo.name, arquivo.getvalue(), opcoes)
    elif clicou_exemplo:
        if opcoes["exemplo_real"]:
            _processar(topo, NOME_EXEMPLO, demo.TRANSCRICAO_EXEMPLO.encode("utf-8"), opcoes)
        else:
            st.session_state[CHAVE] = {"passo": 3, "exemplo": True}
            st.rerun()


def _passo_enviar_demo(estado: dict) -> None:
    st.info("Na demonstração, o envio de arquivo está desligado. Veja o resultado com uma reunião de "
            "exemplo (fictícia): a ata aparece na hora, sem chamar a IA.", icon="🧪")
    comum.secao("Reunião de exemplo", "Transcrição fictícia no formato \"Nome: fala\".", "🎙️")
    st.code(demo.TRANSCRICAO_EXEMPLO, language=None, wrap_lines=True)
    if st.button("🧪 Usar reunião de exemplo", type="primary", key="principal_exemplo"):
        st.session_state[CHAVE] = {"passo": 3, "exemplo": True}
        st.rerun()


def _opcoes() -> dict:
    """Opções avançadas, recolhidas: data, anonimizar, destinatários, aprovação automática."""
    with st.expander("Opções"):
        data = st.date_input("Data da reunião (opcional)", value=None, format="DD/MM/YYYY",
                             help="Ajuda a converter prazos como \"sexta\" em datas.")
        anonimizar = st.toggle(
            "Anonimizar dados pessoais antes de enviar ao Gemini", value=anonimizacao.anonimizacao_ligada(),
            help="E-mails, telefones, CPFs, CNPJs, nomes dos participantes e termos sensíveis viram marcadores.",
        )
        texto = st.text_area(
            "Enviar a ata para", placeholder="ana@exemplo.com, bruno@exemplo.com",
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
            producao = st.checkbox("Enviar aos destinatários reais", value=False,
                                   help="Desmarcado, a ata vai só para o e-mail de teste configurado.")
            if producao:
                confirmado = st.checkbox(f"Confirmo: {total} pessoa(s) vão receber a ata",
                                         value=False, disabled=total == 0)
        exemplo_real = st.toggle(
            "Analisar o exemplo de verdade (usa a cota)", value=False,
            help="Desligado, \"Usar reunião de exemplo\" mostra uma ata pronta na hora, sem chamar a IA.",
        )
    pronto = leitura.ok and (not producao or (confirmado and total > 0))
    return {
        "data": data, "anonimizar": anonimizar, "emails": leitura.validos, "automatico": automatico,
        "producao": producao, "confirmar_total": total if confirmado else None, "pronto": pronto,
        "exemplo_real": exemplo_real,
    }


def _processar(topo, nome: str, conteudo: bytes, opcoes: dict) -> None:
    """Passo 2: processa com as etapas visíveis e, no fim, vai direto para o passo 3."""
    topo.markdown(tema.passos(2), unsafe_allow_html=True)
    midia = Path(nome).suffix.lower() in MIDIA
    erro = None
    with st.status("Processando a reunião…", expanded=True) as progresso:
        progresso.write("📥 Lendo o arquivo")
        progresso.write("🎙️ Transcrevendo a gravação e 🤖 analisando…" if midia else "🤖 Analisando a reunião…")
        try:
            resultado = servicos.analisar_arquivo(
                nome, conteudo, opcoes["data"], opcoes["anonimizar"],
                destinatarios=opcoes["emails"], aprovar_e_enviar=opcoes["automatico"],
                producao=opcoes["producao"], confirmar_total=opcoes["confirmar_total"],
                por=revisao.revisor_padrao(),
            )
        except servicos.ServicoError as falha:
            erro = falha
            progresso.update(label="Não foi possível gerar a ata", state="error", expanded=False)
        else:
            progresso.write("📄 Montando a ata")
            progresso.update(label="Ata pronta!", state="complete", expanded=False)
    if erro is not None:
        topo.markdown(tema.passos(1), unsafe_allow_html=True)
        comum.mostrar_erro(erro)
        return
    comum.apos_alteracao()
    st.session_state[CHAVE] = {"passo": 3, "exemplo": False, "resultado": resultado, "nome": Path(nome).name}
    st.rerun()


def _passo_ver(estado: dict) -> None:
    comum.mostrar_mensagens(CHAVE_MENSAGENS)
    if estado.get("exemplo"):
        _ver_exemplo()
        return
    resultado: servicos.ResultadoAnalise = estado["resultado"]
    for aviso in resultado.avisos:
        st.warning(comum.para_tela(aviso), icon="⚠️")

    if resultado.ata_id is None:
        st.warning("A ata foi gerada, mas não foi gravada no histórico.", icon="⚠️")
        html = gerar_html(resultado.ata, estado.get("nome", "reuniao"))
        _botoes_finais(html, "reuniao", principal_baixar=True)
    elif resultado.status_revisao == "rascunho":
        st.success(f"Ata #{resultado.ata_id} pronta! Confira abaixo e aprove: até lá, nada é enviado.", icon="✅")
        html = servicos.html_da_ata(resultado.ata_id)
        aprovar, baixar = st.columns([3, 2], vertical_alignment="top")
        with aprovar:
            if atas.formulario_aprovacao(resultado.ata_id, len(resultado.destinatarios), "nova", CHAVE_MENSAGENS):
                resultado.status_revisao = "aprovada"
                st.rerun()
        with baixar:
            atas.botao_baixar(html, str(resultado.ata_id), principal=False)
        _links_finais()
    else:
        st.success(f"Ata #{resultado.ata_id} {resultado.status_revisao}.", icon="✅")
        if resultado.aprovacao is not None:
            st.warning("Ata aprovada automaticamente, sem conferência humana (registrado na auditoria).", icon="⚡")
            for efeito in (resultado.aprovacao.html, resultado.aprovacao.email):
                tipo = "info" if efeito.simulado else "success" if efeito.ok else "warning"
                getattr(st, tipo)(comum.para_tela(efeito.mensagem), icon="ℹ️" if efeito.simulado else None)
        html = servicos.html_da_ata(resultado.ata_id)
        _botoes_finais(html, str(resultado.ata_id), principal_baixar=True)
    if resultado.destinatarios:
        st.caption(f"📧 {len(resultado.destinatarios)} destinatário(s) gravado(s) na ata.")
    comum.mostrar_ata_em_abas(resultado.ata, transcricao=resultado.transcricao or None, html=html)


def _ver_exemplo() -> None:
    ata = demo.ata_de_exemplo()
    st.success("Ata de exemplo pronta. Ela foi gerada antes, com dados fictícios: nada foi analisado "
               "agora, salvo ou enviado.", icon="✅")
    html = gerar_html(ata, NOME_EXEMPLO)
    _botoes_finais(html, "exemplo", principal_baixar=True)
    comum.mostrar_ata_em_abas(ata, transcricao=demo.TRANSCRICAO_EXEMPLO, html=html)


def _botoes_finais(html: str, nome: str, principal_baixar: bool) -> None:
    atas.botao_baixar(html, nome, principal=principal_baixar)
    _links_finais()


def _links_finais() -> None:
    outra, lista = st.columns(2)
    outra.button("↩️ Enviar outra reunião", type="tertiary", on_click=recomecar)
    lista.button("📚 Ver em Minhas atas", type="tertiary", on_click=comum.ir_para, args=(comum.PAGINA_ATAS,))
