"""Demo de teste do AgenteHT (Streamlit Community Cloud, app separado).

    streamlit run demo_teste/streamlit_app.py

O visitante entra com um código de acesso e envia uma reunião de teste
(.txt, .vtt/.docx do Teams, áudio ou vídeo curto); vê a transcrição, a ata,
o HTML e uma prévia SIMULADA do e-mail. Liga o modo de teste NO CÓDIGO,
antes de tudo: o .env nunca é lido, as variáveis de chave saem do processo,
`requests` (n8n, Trello) fica bloqueado e cada sessão usa a própria pasta
temporária com o próprio SQLite. A chave do modelo e os códigos de acesso
vêm só de st.secrets (seção [demo_teste]).

A demo pública travada (streamlit_app.py na raiz) não muda.
"""

import runpy
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import teste_publico  # noqa: E402

teste_publico.ativar()

runpy.run_path(str(_SRC / "interface" / "teste_app.py"), run_name="__main__")
