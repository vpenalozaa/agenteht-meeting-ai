"""Peças comuns das páginas: preparo (modo demonstração, tema, logo), cache
de leitura, mensagens entre execuções e a exibição da ata.

Leituras passam por `ler()`, com st.cache_data e o caminho do banco na
chave (o banco real e o de demonstração nunca se misturam). Toda alteração
chama `apos_alteracao()`, que limpa o cache. Nenhum segredo vai para o
estado da sessão: só ids, textos de confirmação e mensagens já sanitizadas.
"""

from pathlib import Path

import pandas as pd
import streamlit as st

import auditoria
import database
import demo
import servicos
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

_CSS = """
<style>
.faixa-demo {
  position: sticky; top: 0; z-index: 999;
  margin: -1rem 0 1rem; padding: .55rem 1rem;
  background: #fdf0d5; border-bottom: 3px solid #d97706; color: #8a5a00;
  font-weight: 700; letter-spacing: .06em; text-align: center; border-radius: 6px;
}
.marca { color: #0284c7; font-size: .8rem; font-weight: 700; letter-spacing: .14em; margin-bottom: -.4rem; }
.cartao-tarefa { font-size: .92rem; line-height: 1.35; }
.etiqueta { display: inline-block; padding: 0 .45rem; border-radius: 999px; font-size: .75rem; font-weight: 600; }
.etiqueta.rascunho { background: #fdf0d5; color: #8a5a00; }
.etiqueta.vencida { background: #fbe4e4; color: #a12b2b; }
.etiqueta.alta { background: #fbe4e4; color: #a12b2b; }
.etiqueta.media { background: #fdf0d5; color: #8a5a00; }
.etiqueta.baixa { background: #e1f3e6; color: #24693d; }
.etiqueta.neutra { background: #eceff3; color: #52606d; }
</style>
"""


def preparar() -> None:
    """Liga o modo demonstração (se pedido), o tema e a logo. Chamar no início."""
    if demo.demo_ligado() and not demo.ativado():
        banco = demo.ativar()
        if not banco.is_file():
            demo.gerar(banco)
    st.markdown(_CSS, unsafe_allow_html=True)
    if LOGO.is_file():
        st.logo(str(LOGO), size="large")
    if servicos.modo_demo():
        st.markdown(f'<div class="faixa-demo">{demo.FAIXA}</div>', unsafe_allow_html=True)


def titulo(texto: str, legenda: str | None = None) -> None:
    st.markdown('<p class="marca">NOVASEC IA · AGENTEHT</p>', unsafe_allow_html=True)
    st.title(texto)
    if legenda:
        st.caption(legenda)


# ── Cache de leituras ─────────────────────────────────────────────────────


@st.cache_data(show_spinner=False, ttl=60)
def _ler(nome: str, banco: str, args: tuple):
    return getattr(servicos, nome)(*args)


def ler(nome: str, *args):
    """Leitura em cache (só funções de leitura de servicos)."""
    return _ler(nome, str(database.DB_PATH), args)


def apos_alteracao() -> None:
    st.cache_data.clear()


# ── Mensagens que sobrevivem ao st.rerun ──────────────────────────────────


def guardar_mensagens(chave: str, mensagens: list[tuple[str, str]]) -> None:
    """[(tipo, texto)] com tipo em success/info/warning/error; textos sanitizados."""
    st.session_state[chave] = [(tipo, auditoria.limpar_mensagem(texto)) for tipo, texto in mensagens]


def mostrar_mensagens(chave: str) -> None:
    for tipo, texto in st.session_state.pop(chave, []):
        getattr(st, tipo)(texto)


def mostrar_erro(erro: Exception) -> None:
    st.error(auditoria.limpar_mensagem(str(erro)))


# ── Ata ───────────────────────────────────────────────────────────────────


def _classe_severidade(severidade: str | None) -> str:
    chave = database.normalizar(severidade or "").strip()
    return chave if chave in {"alta", "media", "baixa"} else "neutra"


def mostrar_ata(ata: Ata) -> None:
    """A ata como no terminal: resumo, decisões, tarefas, riscos e perguntas."""
    st.markdown(f"**{ata.tipo_reuniao}** · {ata.data_reuniao or 'data não identificada'}")
    st.markdown("#### 📝 Resumo")
    st.write(ata.resumo)
    st.markdown(f"#### 🎯 Decisões ({len(ata.decisoes)})")
    if not ata.decisoes:
        st.caption("Nenhuma decisão registrada.")
    for item in ata.decisoes:
        st.markdown(f"- {item.decisao}" + (f"  \n  _{item.contexto}_" if item.contexto else ""))
    st.markdown(f"#### ✅ Tarefas ({len(ata.tarefas)})")
    if ata.tarefas:
        st.dataframe(
            pd.DataFrame(
                [{"Tarefa": t.tarefa, "Responsável": t.responsavel or "—", "Prazo": t.prazo_exibicao() or "—"}
                 for t in ata.tarefas]
            ),
            hide_index=True, width="stretch",
        )
    else:
        st.caption("Nenhuma tarefa definida.")
    st.markdown(f"#### ⚠️ Riscos ({len(ata.riscos)})")
    if not ata.riscos:
        st.caption("Nenhum risco levantado.")
    for risco in ata.riscos:
        classe = _classe_severidade(risco.severidade)
        rotulo = risco.severidade or "sem severidade"
        st.markdown(
            f'<span class="etiqueta {classe}">{_escapar(rotulo)}</span> {_escapar(risco.descricao)}',
            unsafe_allow_html=True,
        )
    st.markdown(f"#### ❓ Perguntas em aberto ({len(ata.perguntas_abertas)})")
    if not ata.perguntas_abertas:
        st.caption("Nenhuma pergunta em aberto.")
    for pergunta in ata.perguntas_abertas:
        st.markdown(f"- {pergunta.pergunta}")


def _escapar(texto: str) -> str:
    from html import escape

    return escape(texto or "")
