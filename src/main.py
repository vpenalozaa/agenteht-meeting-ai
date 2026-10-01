"""CLI do AgenteHT: gera a ata de uma reunião a partir de um arquivo .txt.

Uso:
    python src/main.py samples/reuniao_exemplo.txt
    python src/main.py samples/reuniao_exemplo.txt --html
"""

import argparse
import sys
from pathlib import Path

from agent import AgenteError, analisar_reuniao
from exportar_html import salvar_html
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


# Erros de uso que o argparse escreve em inglês, com a tradução do começo.
_ERROS_ARGPARSE = {
    "the following arguments are required: ": "faltam argumentos obrigatórios: ",
    "unrecognized arguments: ": "argumentos não reconhecidos: ",
}


class _FormatadorPt(argparse.HelpFormatter):
    """Troca o prefixo "usage:" do argparse por "Uso:"."""

    def add_usage(self, usage, actions, groups, prefix=None):
        super().add_usage(usage, actions, groups, prefix or "Uso: ")


class _ParserPt(argparse.ArgumentParser):
    """ArgumentParser com as mensagens de erro de uso em português."""

    def error(self, message: str):
        for ingles, portugues in _ERROS_ARGPARSE.items():
            if message.startswith(ingles):
                message = portugues + message[len(ingles):]
                break
        self.print_usage(sys.stderr)
        self.exit(2, f"Erro: {message}\nUse --help para ver as opções.\n")


def _criar_parser() -> argparse.ArgumentParser:
    parser = _ParserPt(
        prog="python src/main.py",
        description="Gera a ata de uma reunião a partir da transcrição em .txt.",
        formatter_class=_FormatadorPt,
        add_help=False,  # o -h/--help padrão vem com o texto em inglês
    )
    # Títulos dos grupos na ajuda; o argparse não tem parâmetro público para isso.
    parser._positionals.title = "Argumentos"
    parser._optionals.title = "Opções"
    parser.add_argument("transcricao", help="caminho da transcrição em .txt (UTF-8)")
    parser.add_argument(
        "--html",
        action="store_true",
        help="além de imprimir a ata, salva uma versão em HTML na pasta output/",
    )
    parser.add_argument("-h", "--help", action="help", help="mostra esta ajuda e sai")
    return parser


def main() -> int:
    _preparar_terminal()

    args = _criar_parser().parse_args()

    caminho = Path(args.transcricao)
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

    if args.html:
        try:
            arquivo_html = salvar_html(ata, caminho.name)
        except OSError as erro:
            print(f"\n❌  Não foi possível salvar o HTML da ata: {erro}", file=sys.stderr)
            return 1
        print(f"📄  HTML salvo em {arquivo_html}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
