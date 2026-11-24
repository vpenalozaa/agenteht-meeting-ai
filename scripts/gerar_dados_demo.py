"""(Re)gera o banco de demonstração do AgenteHT com dados 100% fictícios.

    python scripts/gerar_dados_demo.py              # data/demo/demo.db
    python scripts/gerar_dados_demo.py outro.db     # outro caminho

O mesmo que `python src/main.py demo`. Nunca toca no banco real
(data/agenteht.db) nem faz chamadas externas. Rodar de novo recria o mesmo
conjunto de dados.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import main  # noqa: E402


if __name__ == "__main__":
    main._preparar_terminal()
    argumentos = ["--caminho", sys.argv[1]] if len(sys.argv) > 1 else []
    raise SystemExit(main.comando_demo(argumentos))
