"""Peças comuns das páginas: preparo (modo demonstração, tema, cabeçalho),
cache de leitura, mensagens entre execuções e a exibição da ata.

Leituras passam por `ler()`, com st.cache_data e o caminho do banco na
chave (o banco real e o de demonstração nunca se misturam). Toda alteração
chama `apos_alteracao()`, que limpa o cache. Nenhum segredo vai para o
estado da sessão: só ids, textos de confirmação e mensagens já sanitizadas.

HTML só entra na página por `mostrar()`, com componentes de tema.py (que
escapam todo texto vindo de dados).
"""

import base64
import re
import threading
from pathlib import Path

import pandas as pd
import streamlit as st

import auditoria
import database
import demo
import servicos
from interface import tema
from models import Ata, StatusTarefa

RAIZ = Path(__file__).resolve().parents[2]
LOGO = RAIZ / "assets" / "logo.png"

ROTULO_STATUS = {
    StatusTarefa.PENDENTE.value: "A fazer",
    StatusTarefa.EM_ANDAMENTO.value: "Em andamento",
    StatusTarefa.CONCLUIDA.value: "Concluído",
    StatusTarefa.CANCELADA.value: "Cancelada",
}
ROTULO_REVISAO = {"rascunho": "📝 Rascunho", "aprovada": "✅ Aprovada", "rejeitada": "🚫 Rejeitada"}

_ICONES_MENSAGEM = {"success": "✅", "info": "ℹ️", "warning": "⚠️", "error": "❌"}


def mostrar(html_seguro: str) -> None:
    """Renderiza HTML montado pelos componentes de tema.py (já escapado)."""
    st.markdown(html_seguro, unsafe_allow_html=True)


_TRAVA_DEMO = threading.Lock()

# Endereços em que a interface com dados reais pode escutar: só a própria máquina.
ENDERECOS_LOCAIS = frozenset({"127.0.0.1", "localhost", "::1"})
MENSAGEM_REDE_BLOQUEADA = (
    "**Interface bloqueada: dados reais expostos na rede.** O servidor está configurado "
    "para escutar em `{endereco}`, e a interface não tem login. Com dados reais, ela só "
    "abre em 127.0.0.1. Use `python src/main.py interface` (ou `--demo` para a "
    "demonstração com dados fictícios)."
)


def endereco_local(endereco: object) -> bool:
    """True só para loopback; vazio/None (Streamlit escuta em tudo) é rede."""
    return isinstance(endereco, str) and endereco.strip().casefold() in ENDERECOS_LOCAIS


def exigir_rede_local() -> None:
    """Trava de rede: fora da demo, recusa iniciar se o servidor não for só local.

    Chamar antes de qualquer leitura de dados (antes de preparar()). A demo
    roda em qualquer endereço, porque só tem dados fictícios (é o caso da nuvem).
    """
    if demo.demo_ligado():
        return
    endereco = st.get_option("server.address")
    if not endereco_local(endereco):
        st.error(MENSAGEM_REDE_BLOQUEADA.format(endereco=endereco or "todas as interfaces (0.0.0.0)"),
                 icon="🔒")
        st.stop()


def id_da_sessao() -> str | None:
    """Id da sessão do Streamlit em execução (None fora de uma sessão)."""
    from streamlit.runtime.scriptrunner import get_script_run_ctx

    contexto = get_script_run_ctx(suppress_warning=True)
    return contexto.session_id if contexto else None


def preparar() -> None:
    """Liga o modo demonstração (se pedido), o tema e a logo. Chamar no início.

    Na demonstração, cada sessão (visitante) usa a própria cópia temporária
    do banco fictício: nada persiste nem passa de um visitante para outro.
    """
    with _TRAVA_DEMO:
        if demo.demo_ligado() and not demo.ativado():
            demo.ativar(id_da_sessao=id_da_sessao)
    st.html(tema.bloco_css())  # um único bloco <style>, só com CSS fixo do código
    if LOGO.is_file():
        st.logo(str(LOGO), size="large")
    if servicos.modo_demo():
        mostrar(tema.faixa_demo(demo.FAIXA))


def titulo(texto: str, legenda: str | None = None) -> None:
    """Cabeçalho da página: logo, nome do produto e o título."""
    mostrar(tema.cabecalho_app(texto))
    st.title(texto)
    if legenda:
        st.caption(legenda)


def secao(titulo_secao: str, subtitulo: str | None = None, icone: str | None = None) -> None:
    mostrar(tema.cabecalho_secao(titulo_secao, subtitulo, icone))


def vazio(titulo_vazio: str, proximo_passo: str, icone: str = "📭") -> None:
    mostrar(tema.estado_vazio(titulo_vazio, proximo_passo, icone))


def rodape() -> None:
    mostrar(tema.rodape(servicos.modo_demo()))


# ── Cache de leituras ─────────────────────────────────────────────────────


@st.cache_data(show_spinner=False, ttl=60)
def _ler(nome: str, banco: str, args: tuple):
    return getattr(servicos, nome)(*args)


def ler(nome: str, *args):
    """Leitura em cache (só funções de leitura de servicos)."""
    return _ler(nome, str(database.caminho()), args)


def apos_alteracao() -> None:
    st.cache_data.clear()


# ── Mensagens que sobrevivem ao st.rerun ──────────────────────────────────


# Mensagens de módulos que a linha de comando também usa (e-mail, Trello) citam
# variáveis do .env e comandos, úteis no terminal. Na tela, viram texto simples.
_SEM_CODIGO = [
    (re.compile(r"\s*\((?:use:\s*)?`?python [^)]*\)"), ""),
    (re.compile(r"`?python src/main\.py[^`\n]*`?"), "a rotina do agente"),
    (re.compile(r"\bConfigure [A-Z][A-Z0-9_, ]+ no \.env[^.]*\."), "Falta concluir a configuração do Trello."),
    (re.compile(r"\s*\((?:[A-Z][A-Z0-9_]+(?:,? (?:ou|e) |, )?)+(?: no \.env)?\)"), ""),
    (re.compile(r"\s*\(veja o \.env\)"), ""),
    (re.compile(r"\s*\(o n8n está rodando\?\)"), ""),
    (re.compile(r"\bcom https?://[^\s)]*[^\s).,;:]"), "com o serviço de envio"),
    (re.compile(r"https?://[^\s)]*[^\s).,;:]"), "o serviço de envio"),
    (re.compile(r"\b[A-Z][A-Z0-9]*_[A-Z0-9_]+(?:=\S+)?"), "a configuração"),
    (re.compile(r"\b(?:no|do) \.env\b"), "nas configurações"),
    (re.compile(r"\.env\b"), "configurações"),
    (re.compile(r"\bo n8n\b"), "o serviço de e-mail"),
    (re.compile(r"\bn8n\b"), "serviço de e-mail"),
]


def para_tela(texto: str) -> str:
    """Texto para o usuário: sem comandos, variáveis do .env, URLs nem nomes técnicos."""
    for padrao, troca in _SEM_CODIGO:
        texto = padrao.sub(troca, texto)
    return re.sub(r"\s{2,}", " ", texto).strip()


def guardar_mensagens(chave: str, mensagens: list[tuple[str, str]]) -> None:
    """[(tipo, texto)] com tipo em success/info/warning/error; textos sanitizados."""
    st.session_state[chave] = [(tipo, para_tela(auditoria.limpar_mensagem(texto))) for tipo, texto in mensagens]


def mostrar_mensagens(chave: str) -> None:
    for tipo, texto in st.session_state.pop(chave, []):
        getattr(st, tipo)(texto, icon=_ICONES_MENSAGEM.get(tipo))


def mostrar_erro(erro: Exception) -> None:
    st.error(para_tela(auditoria.limpar_mensagem(str(erro))), icon="❌")


# ── Ata ───────────────────────────────────────────────────────────────────


def tabela_tarefas_da_ata(ata: Ata) -> pd.DataFrame:
    return pd.DataFrame(
        [{"Tarefa": t.tarefa, "Responsável": t.responsavel or "—", "Prazo": t.prazo_exibicao() or "—"}
         for t in ata.tarefas]
    )


def mostrar_ata(ata: Ata) -> None:
    """A ata em seções: resumo em destaque, decisões, tarefas, riscos e perguntas."""
    st.caption(f"{ata.tipo_reuniao} · {ata.data_reuniao or 'data não identificada'}")
    secao("Resumo", icone="📝")
    mostrar(tema.resumo(ata.resumo))

    secao(f"Decisões ({len(ata.decisoes)})", icone="🎯")
    if ata.decisoes:
        mostrar(tema.grade([tema.cartao_decisao(d.decisao, d.contexto) for d in ata.decisoes]))
    else:
        vazio("Nenhuma decisão registrada", "Decisões fechadas na reunião aparecem aqui.", "🎯")

    secao(f"Tarefas ({len(ata.tarefas)})", icone="✅")
    if ata.tarefas:
        st.dataframe(tabela_tarefas_da_ata(ata), hide_index=True, width="stretch")
    else:
        vazio("Nenhuma tarefa definida", "Itens de ação com responsável e prazo aparecem aqui.", "✅")

    secao(f"Riscos ({len(ata.riscos)})", icone="⚠️")
    if ata.riscos:
        mostrar(tema.lista_riscos([(r.severidade, r.descricao) for r in ata.riscos]))
    else:
        vazio("Nenhum risco levantado", "Bloqueios e pontos de atenção aparecem aqui.", "⚠️")

    secao(f"Perguntas em aberto ({len(ata.perguntas_abertas)})", icone="❓")
    if ata.perguntas_abertas:
        mostrar(tema.lista([p.pergunta for p in ata.perguntas_abertas]))
    else:
        vazio("Nenhuma pergunta em aberto", "Dúvidas sem resposta na reunião aparecem aqui.", "❓")


def previa_html(html: str, altura: int) -> None:
    """Prévia da ata em HTML num iframe com URL `data:`: o conteúdo fica numa
    origem opaca, sem acesso ao app (o `srcdoc` do st.iframe teria acesso de
    mesma origem). O HTML da ata já escapa todo texto; isto é a 2ª camada."""
    dados = base64.b64encode(html.encode("utf-8")).decode("ascii")
    st.iframe(f"data:text/html;charset=utf-8;base64,{dados}", height=altura,
              alt="Prévia da ata em HTML")


def texto_da_ata(ata: Ata) -> str:
    """A ata em texto simples, para copiar e colar (e-mail, chat, documento)."""
    linhas = [f"{ata.tipo_reuniao} · {ata.data_reuniao or 'data não identificada'}", "", "RESUMO", ata.resumo]
    if ata.decisoes:
        linhas += ["", "DECISÕES"] + [f"- {d.decisao}" + (f" ({d.contexto})" if d.contexto else "") for d in ata.decisoes]
    if ata.tarefas:
        linhas += ["", "TAREFAS"] + [
            f"- {t.tarefa} · Responsável: {t.responsavel or '—'} · Prazo: {t.prazo_exibicao() or '—'}" for t in ata.tarefas]
    if ata.riscos:
        linhas += ["", "RISCOS"] + [f"- {r.descricao}" + (f" (severidade {r.severidade})" if r.severidade else "")
                                    for r in ata.riscos]
    if ata.perguntas_abertas:
        linhas += ["", "PERGUNTAS EM ABERTO"] + [f"- {p.pergunta}" for p in ata.perguntas_abertas]
    return "\n".join(linhas)


def mostrar_ata_em_abas(ata: Ata, transcricao: str | None = None, html: str | None = None) -> None:
    """A ata em abas: Resumo, Decisões, Tarefas, Riscos, Perguntas em aberto e,
    quando houver, Transcrição e Ata em HTML (prévia). Os botões de baixar e
    aprovar ficam com a página (cada uma decide qual é o principal)."""
    st.caption(f"{ata.tipo_reuniao} · {ata.data_reuniao or 'data não identificada'}")
    nomes = ["📝 Resumo", f"🎯 Decisões ({len(ata.decisoes)})", f"✅ Tarefas ({len(ata.tarefas)})",
             f"⚠️ Riscos ({len(ata.riscos)})", f"❓ Perguntas em aberto ({len(ata.perguntas_abertas)})"]
    if transcricao is not None:
        nomes.append("🎙️ Transcrição")
    if html is not None:
        nomes.append("📄 Ata em HTML")
    abas = iter(st.tabs(nomes))
    with next(abas):
        mostrar(tema.resumo(ata.resumo))
        st.markdown("**📋 Copiar a ata em texto** (use o ícone de copiar no canto do quadro)")
        st.code(texto_da_ata(ata), language=None, wrap_lines=True)
    with next(abas):
        if ata.decisoes:
            mostrar(tema.grade([tema.cartao_decisao(d.decisao, d.contexto) for d in ata.decisoes]))
        else:
            vazio("Nenhuma decisão registrada", "Decisões fechadas na reunião aparecem aqui.", "🎯")
    with next(abas):
        if ata.tarefas:
            st.dataframe(tabela_tarefas_da_ata(ata), hide_index=True, width="stretch")
        else:
            vazio("Nenhuma tarefa definida", "Itens de ação com responsável e prazo aparecem aqui.", "✅")
    with next(abas):
        if ata.riscos:
            mostrar(tema.lista_riscos([(r.severidade, r.descricao) for r in ata.riscos]))
        else:
            vazio("Nenhum risco levantado", "Bloqueios e pontos de atenção aparecem aqui.", "⚠️")
    with next(abas):
        if ata.perguntas_abertas:
            mostrar(tema.lista([p.pergunta for p in ata.perguntas_abertas]))
        else:
            vazio("Nenhuma pergunta em aberto", "Dúvidas sem resposta na reunião aparecem aqui.", "❓")
    if transcricao is not None:
        with next(abas):
            st.code(transcricao, language=None, wrap_lines=True)
    if html is not None:
        with next(abas):
            st.caption("Prévia da ata como ela sai no e-mail e no arquivo baixado.")
            previa_html(html, 640)


# ── Navegação: 3 páginas principais e as avançadas em "Configurações" ─────

PAGINA_NOVA_ATA = "🎙️ Nova ata"
PAGINA_ATAS = "📚 Minhas atas"
PAGINA_TAREFAS = "✅ Tarefas"
PRINCIPAIS = (PAGINA_NOVA_ATA, PAGINA_ATAS, PAGINA_TAREFAS)
PAGINA_AUDITORIA = "🧾 Auditoria"
PAGINA_GOVERNANCA = "🛡️ Governança e privacidade"
PAGINA_FOLLOWUP = "📬 Follow-up (simulação)"
AVANCADAS = (PAGINA_AUDITORIA, PAGINA_GOVERNANCA, PAGINA_FOLLOWUP)
CHAVE_PAGINA, CHAVE_MENU, CHAVE_AVANCADO = "pagina", "menu_principal", "menu_avancado"


def pagina_atual() -> str:
    return st.session_state.get(CHAVE_PAGINA, PAGINA_NOVA_ATA)


def ir_para(pagina: str) -> None:
    """Troca de página (usar como on_click/on_change: roda antes dos widgets)."""
    st.session_state[CHAVE_PAGINA] = pagina
    st.session_state[CHAVE_MENU] = pagina if pagina in PRINCIPAIS else None
    st.session_state[CHAVE_AVANCADO] = pagina if pagina in AVANCADAS else None


def _ao_escolher(chave: str) -> None:
    if valor := st.session_state.get(chave):
        ir_para(valor)


def menu_lateral() -> str:
    """Menu enxuto: as 3 páginas principais e, recolhido, "Configurações"."""
    if CHAVE_PAGINA not in st.session_state:
        ir_para(PAGINA_NOVA_ATA)
    st.radio("Navegação", PRINCIPAIS, key=CHAVE_MENU, label_visibility="collapsed",
             on_change=_ao_escolher, args=(CHAVE_MENU,))
    with st.expander("⚙️ Configurações", expanded=pagina_atual() in AVANCADAS):
        st.radio("Configurações", AVANCADAS, key=CHAVE_AVANCADO, label_visibility="collapsed",
                 on_change=_ao_escolher, args=(CHAVE_AVANCADO,))
    return pagina_atual()


def mostrar_passos(atual: int) -> None:
    mostrar(tema.passos(atual))


def _escapar(texto: str) -> str:
    """Compatibilidade: o mesmo escape dos componentes."""
    return tema.esc(texto)
