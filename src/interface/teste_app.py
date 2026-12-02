"""Demo de teste: o visitante envia uma reunião e vê a transcrição e a ata.

Entrada: demo_teste/streamlit_app.py (liga teste_publico.ativar() antes).
Regras (código de acesso, limites, isolamento, limpeza) em src/teste_publico.py.
"""

import logging
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import streamlit as st  # noqa: E402

import ambiente  # noqa: E402
import teste_publico as tp  # noqa: E402
from interface import comum, tema  # noqa: E402

LOG = logging.getLogger("agenteht.demo_teste")  # só tipos de erro, nunca conteúdo
CHAVE_ACESSO = "teste_acesso"
CHAVE_RESULTADOS = "teste_resultados"
ETAPAS = {"transcrevendo": "🎙️ Transcrevendo a gravação...", "analisando": "🤖 Analisando a reunião...",
          "montando": "📄 Montando a ata..."}

st.set_page_config(
    page_title="AgenteHT · Teste com a sua reunião",
    page_icon=str(comum.LOGO) if comum.LOGO.is_file() else "📋",
    layout="wide",
)
st.html(tema.bloco_css())
comum.mostrar(tema.faixa_demo(tp.BANNER))
comum.titulo("Teste com a sua reunião", "Envie uma reunião de teste e veja a transcrição e a ata gerada pela IA.")

config = tp.config_dos_secrets(st.secrets)
if config is None:
    st.error("Esta demonstração ainda não foi configurada. O código de acesso e a chave do modelo "
              "ficam nos Secrets do app.", icon="🔒")
    st.stop()
ambiente.definir_chave_api(config.chave_api)
tp.podar_sessoes()
tp.podar_pastas_orfas()

# ── Código de acesso ──────────────────────────────────────────────────────

acesso: tp.ControleAcesso = st.session_state.setdefault(CHAVE_ACESSO, tp.ControleAcesso())
if not acesso.liberado:
    if acesso.bloqueado:
        st.error(f"Acesso bloqueado nesta sessão depois de {tp.TENTATIVAS_MAXIMAS} tentativas erradas. "
                 "Peça um novo código a quem te convidou.", icon="⛔")
        st.stop()
    with st.form("form_acesso"):
        digitado = st.text_input("Código de acesso", type="password",
                                 help="Recebido de quem te convidou para testar.")
        entrar = st.form_submit_button("Entrar", type="primary")
    if entrar:
        if acesso.tentar(digitado, config.codigos):
            st.rerun()
        elif acesso.bloqueado:
            st.rerun()  # a tela de bloqueio, sem o formulário
        else:
            st.error(f"Código inválido. Restam {acesso.restantes} tentativa(s).", icon="🔑")
    st.stop()

id_sessao = comum.id_da_sessao() or "sem-sessao"
atual = tp.sessao(id_sessao)
resultados: list[tp.Resultado] = st.session_state.setdefault(CHAVE_RESULTADOS, [])

# ── Lateral: limites e "Apagar meus dados" ────────────────────────────────

with st.sidebar:
    st.subheader("Limites da demonstração")
    st.markdown(
        f"- Arquivo de até **{tp.TAMANHO_MAXIMO_MB} MB**\n"
        f"- Áudio ou vídeo de até **{tp.DURACAO_MAXIMA_MINUTOS} minutos** (prefira áudio)\n"
        f"- Texto de até **{tp.TEXTO_MAXIMO_CARACTERES:,} caracteres**\n".replace(",", ".")
        + f"- **{config.reunioes_por_sessao} reuniões** por sessão "
        f"(usadas: {atual.reunioes})\n"
        f"- Dados apagados após **{tp.INATIVIDADE_SEGUNDOS // 60} min** sem uso"
    )
    st.divider()
    if st.button("🗑️ Apagar meus dados", width="stretch"):
        tp.apagar_sessao(id_sessao)
        st.session_state[CHAVE_RESULTADOS] = []
        st.session_state["teste_apagado"] = True
        st.rerun()
    if st.session_state.pop("teste_apagado", False):
        st.success("Seus dados desta sessão foram apagados.", icon="✅")
    st.caption("Nada é enviado por e-mail nem a outros sistemas: a prévia do e-mail é só uma simulação.")

# ── Passos: 1 Enviar a reunião → 2 Processar → 3 Ver a ata ───────────────

topo = st.empty()
topo.markdown(tema.passos(3 if resultados else 1), unsafe_allow_html=True)

arquivo = st.file_uploader(
    "Arraste o arquivo da reunião aqui ou clique para escolher",
    type=sorted(e.lstrip(".") for e in tp.EXTENSOES_ACEITAS),
    max_upload_size=tp.TAMANHO_MAXIMO_MB,
    help="Texto (.txt), transcrição do Teams (.vtt ou .docx), áudio ou vídeo curto.",
)
st.caption(f"Até {tp.TAMANHO_MAXIMO_MB} MB e {tp.DURACAO_MAXIMA_MINUTOS} minutos. Para gravações, envie só o "
           "áudio (.mp3 ou .m4a): é bem menor que o vídeo. Não envie dados confidenciais ou de terceiros.")

gerar, exemplo = st.columns(2)
clicou_gerar = gerar.button("Gerar ata", type="primary", key="principal_gerar", width="stretch",
                            disabled=arquivo is None)
clicou_exemplo = exemplo.button("🧪 Usar reunião de exemplo", width="stretch",
                                help="Mostra uma ata pronta na hora, sem usar a IA nem os seus limites.")

if clicou_exemplo:
    resultados.insert(0, tp.resultado_de_exemplo())
    st.rerun()

if clicou_gerar:
    topo.markdown(tema.passos(2), unsafe_allow_html=True)
    aviso = None  # (tipo, texto, ícone): mostrado FORA da caixa de progresso, que fecha no fim
    with st.status("Processando a reunião...", expanded=True) as status:
        def avancar(etapa: str) -> None:
            status.update(label=ETAPAS.get(etapa, "Processando..."))
            st.write(ETAPAS.get(etapa, etapa))

        try:
            resultado = tp.processar(id_sessao, arquivo.name, arquivo.getvalue(), config, ao_avancar=avancar)
        except tp.GuardrailEntrada as erro:
            status.update(label="Guardrail de entrada atuou", state="error", expanded=False)
            aviso = ("warning", str(erro), "🛡️")
        except tp.LimiteAtingido as erro:
            status.update(label="Limite da demonstração", state="error", expanded=False)
            aviso = ("error", str(erro), "📏")
        except Exception as erro:  # noqa: BLE001 - nunca stack trace para o visitante
            LOG.warning("demo de teste: falha ao processar (%s)", type(erro).__name__)
            status.update(label="Não foi possível gerar a ata", state="error", expanded=False)
            aviso = ("error", tp.mensagem_amigavel(erro), "⚠️")
        else:
            resultados.insert(0, resultado)
            status.update(label="Ata pronta!", state="complete", expanded=False)
    if aviso:
        topo.markdown(tema.passos(3 if resultados else 1), unsafe_allow_html=True)
        getattr(st, aviso[0])(aviso[1], icon=aviso[2])
    else:
        topo.markdown(tema.passos(3), unsafe_allow_html=True)

# ── Resultado ─────────────────────────────────────────────────────────────


def _mostrar(resultado: tp.Resultado, indice: int) -> None:
    if resultado.tipo == "exemplo":
        st.success("Ata de exemplo pronta. Ela foi gerada antes, com dados fictícios: nada foi analisado "
                   "agora e nada conta nos seus limites.", icon="🧪")
    if resultado.responsaveis_removidos:
        st.warning(
            "**Guardrail de saída atuou:** a IA indicou como responsável alguém que não aparece na "
            f"transcrição ({', '.join(resultado.responsaveis_removidos)}). Essas tarefas ficaram como "
            f"\"{tp.TEXTO_NAO_IDENTIFICADO}\".", icon="🛡️")
    st.download_button("⬇️ Baixar ata", data=resultado.html.encode("utf-8"),
                       file_name=f"ata_teste_{indice + 1}.html", mime="text/html",
                       type="primary", key=f"principal_baixar_{indice}_{id(resultado)}",
                       help="A ata em HTML, com a marca.")
    comum.mostrar_ata_em_abas(resultado.ata, transcricao=resultado.transcricao, html=resultado.html)
    with st.expander("✉️ Prévia do e-mail (simulação)"):
        st.info("**Simulação:** nada é enviado. Na instalação real, a ata aprovada vai por e-mail "
                "aos participantes (via n8n).", icon="✉️")
        st.markdown(f"**Para:** participantes da reunião (simulado)  \n**Assunto:** {tema.esc(resultado.assunto_email)}")
        comum.previa_html(resultado.html, 480)


if resultados:
    comum.secao("Resultado", "A ata mais recente primeiro.", "📋")
    _mostrar(resultados[0], 0)
    for i, anterior in enumerate(resultados[1:], start=1):
        with st.expander(f"Reunião anterior {i}: {anterior.ata.tipo_reuniao}"):
            _mostrar(anterior, i)
else:
    comum.vazio("Nenhuma reunião enviada ainda",
                "Escolha o arquivo acima e clique em \"Gerar ata\", ou use a reunião de exemplo.", "🎙️")

comum.rodape()
