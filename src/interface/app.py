"""Interface web local do AgenteHT (Streamlit).

    python src/main.py interface                 # dados reais, só em 127.0.0.1
    python src/main.py interface --demo          # banco de demonstração, sem chamadas externas

Se o Streamlit escutar em qualquer endereço que não seja 127.0.0.1/localhost
(ex.: `streamlit run` direto, que escuta em todas as interfaces), a interface
com dados reais se recusa a iniciar (comum.exigir_rede_local). A demo roda
em qualquer endereço.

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
    followup,
    nova_ata,
    tarefas,
)

# Menu enxuto: 3 páginas principais; as avançadas ficam em "⚙️ Configurações".
PAGINAS = {
    comum.PAGINA_NOVA_ATA: nova_ata.render,
    comum.PAGINA_ATAS: atas.render,
    comum.PAGINA_TAREFAS: tarefas.render,
    comum.PAGINA_AUDITORIA: auditoria_pagina.render,
    comum.PAGINA_GOVERNANCA: configuracao.render,
    comum.PAGINA_FOLLOWUP: followup.render,
}

st.set_page_config(
    page_title="AgenteHT · NovaSec IA",
    page_icon=str(comum.LOGO) if comum.LOGO.is_file() else "📋",
    layout="wide",
)
comum.exigir_rede_local()  # antes de qualquer leitura de dados
comum.preparar()

with st.sidebar:
    escolha = comum.menu_lateral()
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
