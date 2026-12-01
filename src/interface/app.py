"""Interface web local do AgenteHT (Streamlit).

    streamlit run src/interface/app.py           # dados reais
    python src/main.py interface                 # o mesmo, só em 127.0.0.1
    python src/main.py interface --demo          # banco de demonstração, sem chamadas externas

Toda regra de negócio vem da camada de serviços (servicos.py); as páginas só
mostram dados e chamam as ações.
"""

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import streamlit as st  # noqa: E402

import servicos  # noqa: E402
from interface import comum  # noqa: E402
from interface.paginas import (  # noqa: E402
    atas,
    auditoria_pagina,
    configuracao,
    nova_reuniao,
    painel,
    tarefas,
)

PAGINAS = {
    "📊 Painel": painel.render,
    "🎙️ Nova reunião": nova_reuniao.render,
    "📋 Atas": atas.render,
    "✅ Tarefas": tarefas.render,
    "🧾 Auditoria": auditoria_pagina.render,
    "⚙️ Configuração e governança": configuracao.render,
}

st.set_page_config(
    page_title="AgenteHT · NovaSec IA",
    page_icon=str(comum.LOGO) if comum.LOGO.is_file() else "📋",
    layout="wide",
)
comum.preparar()

with st.sidebar:
    escolha = st.radio("Navegação", list(PAGINAS), key="pagina", label_visibility="collapsed")
    st.divider()
    if servicos.modo_demo():
        st.caption(
            "Demonstração com dados fictícios. Cada visitante usa uma cópia temporária, "
            "apagada depois. Envio de arquivos, IA, Trello e e-mail: indisponíveis na demonstração."
        )
    else:
        st.caption(
            "Interface local (127.0.0.1), sem login. O envio real do follow-up e a "
            "limpeza de dados ficam na linha de comando."
        )

PAGINAS[escolha]()
comum.rodape()
