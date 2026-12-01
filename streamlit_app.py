"""Ponto de entrada da demo pública (Streamlit Community Cloud).

    streamlit run streamlit_app.py

Liga o modo demonstração NO CÓDIGO, antes de qualquer outra coisa, sem
depender de variável de ambiente: o .env nunca é lido, as variáveis de chave
saem do processo, a rede fica bloqueada e cada visitante usa uma cópia
temporária do banco fictício data/demo/demo.db. Depois roda a mesma
interface de src/interface/app.py.

Para usar o AgenteHT com dados reais, rode localmente
`python src/main.py interface` (nunca este arquivo).
"""

import runpy
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import ambiente  # noqa: E402

ambiente.travar_demo()

runpy.run_path(str(_SRC / "interface" / "app.py"), run_name="__main__")
