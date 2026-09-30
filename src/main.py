"""CLI do AgenteHT: gera a ata de uma reunião a partir de um arquivo .txt.

Uso:
    python src/main.py samples/reuniao_exemplo.txt
"""

import sys
from pathlib import Path

from agent import AgenteError, analisar_reuniao
from models import Ata

LARGURA = 72


def _preparar_terminal() -> None:
    """Garante que acentos e emojis apareçam no console do Windows."""
    for fluxo in (sys.stdout, sys.stderr):
        try:
            fluxo.reconfigure(encoding="utf-8")
        except (AttributeError, OSError):
            pass


def _titulo(texto: str) -> None:
    print()
    print(texto)
    print("─" * LARGURA)


def _ou_vazio(valor: str | None, alternativa: str = "não informado") -> str:
    return valor if valor else alternativa


def imprimir_ata(ata: Ata) -> None:
    """Imprime a ata de forma legível no terminal."""
    print()
    print("═" * LARGURA)
    print(f"📋  ATA DE REUNIÃO — {ata.tipo_reuniao}")
    print("═" * LARGURA)

    _titulo("📝  RESUMO")
    print(ata.resumo)

    _titulo(f"🎯  DECISÕES ({len(ata.decisoes)})")
    if not ata.decisoes:
        print("Nenhuma decisão registrada.")
    for item in ata.decisoes:
        print(f"• {item.decisao}")
        if item.contexto:
            print(f"    ↳ {item.contexto}")

    _titulo(f"✅  TAREFAS ({len(ata.tarefas)})")
    if not ata.tarefas:
        print("Nenhuma tarefa definida.")
    for item in ata.tarefas:
        print(f"• {item.tarefa}")
        print(
            f"    👤 {_ou_vazio(item.responsavel, 'sem responsável definido')}"
            f"    📅 {_ou_vazio(item.prazo, 'sem prazo definido')}"
        )

    _titulo(f"⚠️   RISCOS ({len(ata.riscos)})")
    if not ata.riscos:
        print("Nenhum risco levantado.")
    for item in ata.riscos:
        print(f"• [{_ou_vazio(item.severidade, 'sem severidade')}] {item.descricao}")

    _titulo(f"❓  PERGUNTAS EM ABERTO ({len(ata.perguntas_abertas)})")
    if not ata.perguntas_abertas:
        print("Nenhuma pergunta em aberto.")
    for item in ata.perguntas_abertas:
        print(f"• {item.pergunta}")

    print()
    print("═" * LARGURA)


def main() -> int:
    _preparar_terminal()

    if len(sys.argv) != 2:
        print("Uso: python src/main.py <caminho-da-transcricao.txt>", file=sys.stderr)
        return 2

    caminho = Path(sys.argv[1])
    if not caminho.is_file():
        print(f"Arquivo não encontrado: {caminho}", file=sys.stderr)
        return 2

    try:
        transcricao = caminho.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        print(
            f"Não foi possível ler {caminho} como UTF-8. "
            "Salve a transcrição em UTF-8 e tente de novo.",
            file=sys.stderr,
        )
        return 2

    print(f"🤖  Analisando {caminho.name}...", flush=True)

    try:
        ata = analisar_reuniao(transcricao, arquivo_origem=caminho.name)
    except AgenteError as erro:
        print(f"\n❌  {erro}", file=sys.stderr)
        return 1

    imprimir_ata(ata)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
