"""CLI do AgenteHT: gera a ata de uma reunião a partir da transcrição em .txt,
da transcrição baixada do Teams (.vtt ou .docx), que é convertida antes da
análise, ou da própria gravação (vídeo ou áudio), que é transcrita antes.

Uso:
    python src/main.py samples/reuniao_exemplo.txt
    python src/main.py samples/reuniao_exemplo.txt --html
    python src/main.py samples/teams_exemplo.vtt --html
    python src/main.py samples/teams_exemplo.vtt --data 2026-09-16
    python src/main.py samples/reuniao.mp4 --html
    python src/main.py samples/reuniao.mp4 --retranscrever
"""

import argparse
import os
import sys
from datetime import date
from pathlib import Path

import requests
from dotenv import load_dotenv

from agent import AgenteError, analisar_reuniao
from datas import data_iso, interpretar_data
from exportar_html import salvar_html
from importar_teams import eh_transcricao_teams, importar_transcricao
from models import Ata
from transcricao import obter_transcricao

LARGURA = 72

_RAIZ = Path(__file__).resolve().parent.parent

# Webhook do fluxo do n8n que envia a ata por e-mail. O n8n lê o arquivo da
# sua pasta /files, por isso só o nome do arquivo é enviado. A URL pode ser
# trocada pela variável N8N_WEBHOOK_URL no .env; o padrão usa 127.0.0.1 porque
# no Windows "localhost" pode demorar a resolver e estourar o timeout.
N8N_WEBHOOK_URL_PADRAO = "http://127.0.0.1:5678/webhook/nova-ata"
N8N_TIMEOUT_SEGUNDOS = 15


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
            f"    📅 {_ou_vazio(item.prazo_exibicao(), 'sem prazo definido')}"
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


def _data_da_reuniao(texto: str) -> date:
    """Tipo do argumento --data: "AAAA-MM-DD" ou "DD/MM/AAAA"."""
    data = data_iso(texto) or interpretar_data(texto)
    if data is None:
        raise argparse.ArgumentTypeError(
            f"data inválida: '{texto}' (use AAAA-MM-DD ou DD/MM/AAAA)"
        )
    return data


def _criar_parser() -> argparse.ArgumentParser:
    parser = _ParserPt(
        prog="python src/main.py",
        description=(
            "Gera a ata de uma reunião a partir da transcrição em .txt, "
            "da transcrição do Teams ou da gravação em vídeo ou áudio."
        ),
        formatter_class=_FormatadorPt,
        add_help=False,  # o -h/--help padrão vem com o texto em inglês
    )
    # Títulos dos grupos na ajuda; o argparse não tem parâmetro público para isso.
    parser._positionals.title = "Argumentos"
    parser._optionals.title = "Opções"
    parser.add_argument(
        "transcricao",
        help=(
            "caminho da transcrição em .txt (UTF-8), da transcrição baixada do "
            "Teams (.vtt ou .docx) ou da gravação da reunião "
            "(vídeo .mp4, .mov, .mkv, .webm ou áudio .mp3, .wav, .m4a, .ogg)"
        ),
    )
    parser.add_argument(
        "--html",
        action="store_true",
        help="além de imprimir a ata, salva uma versão em HTML na pasta output/",
    )
    parser.add_argument(
        "--retranscrever",
        action="store_true",
        help="transcreve a gravação de novo, mesmo que já exista uma transcrição salva",
    )
    parser.add_argument(
        "--data",
        type=_data_da_reuniao,
        metavar="AAAA-MM-DD",
        help=(
            "data em que a reunião aconteceu (também aceita DD/MM/AAAA); é a "
            "referência para converter prazos como \"sexta\" em datas"
        ),
    )
    parser.add_argument("-h", "--help", action="help", help="mostra esta ajuda e sai")
    return parser


def _url_do_webhook() -> str:
    """N8N_WEBHOOK_URL do .env na raiz do projeto, ou o padrão."""
    load_dotenv(_RAIZ / ".env")
    return os.getenv("N8N_WEBHOOK_URL", "").strip() or N8N_WEBHOOK_URL_PADRAO


def _motivo_da_falha(erro: requests.RequestException, url: str) -> str:
    # Timeout vem antes: o timeout de conexão também é um ConnectionError.
    if isinstance(erro, requests.Timeout):
        return f"o n8n não respondeu em {N8N_TIMEOUT_SEGUNDOS} segundos"
    if isinstance(erro, requests.ConnectionError):
        return f"não houve conexão com {url} (o n8n está rodando?)"
    if isinstance(erro, requests.HTTPError) and erro.response is not None:
        return f"o n8n respondeu com o erro HTTP {erro.response.status_code}"
    return str(erro)


def notificar_n8n(nome_arquivo: str) -> bool:
    """Avisa o n8n de que há uma ata nova em HTML; diz se o aviso chegou.

    Uma falha aqui nunca interrompe o programa: a ata já está salva, só o
    e-mail automático deixa de ser disparado.
    """
    url = _url_do_webhook()
    try:
        resposta = requests.post(
            url, json={"arquivo": nome_arquivo}, timeout=N8N_TIMEOUT_SEGUNDOS
        )
        resposta.raise_for_status()
    except requests.RequestException as erro:
        print(
            f"⚠️  Não foi possível notificar o n8n: {_motivo_da_falha(erro, url)}. "
            "A ata foi salva normalmente, mas o e-mail automático não foi disparado.",
            file=sys.stderr,
        )
        return False
    print("📨  n8n notificado para o envio da ata por e-mail.")
    return True


def main() -> int:
    _preparar_terminal()

    args = _criar_parser().parse_args()

    caminho = Path(args.transcricao)
    if not caminho.is_file():
        print(f"Arquivo não encontrado: {caminho}", file=sys.stderr)
        return 2

    if caminho.suffix.lower() == ".txt":
        try:
            transcricao = caminho.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            print(
                f"Não foi possível ler {caminho} como UTF-8. "
                "Salve a transcrição em UTF-8 e tente de novo.",
                file=sys.stderr,
            )
            return 2
    elif eh_transcricao_teams(caminho):
        try:
            transcricao = importar_transcricao(caminho)
        except AgenteError as erro:
            print(f"\n❌  {erro}", file=sys.stderr)
            return 1
    else:
        # Gravação da reunião: transcreve (ou reaproveita a transcrição salva).
        try:
            transcricao = obter_transcricao(caminho, retranscrever=args.retranscrever)
        except AgenteError as erro:
            print(f"\n❌  {erro}", file=sys.stderr)
            return 1

    print(f"🤖  Analisando {caminho.name}...", flush=True)

    try:
        extras = {"data_reuniao": args.data} if args.data else {}
        ata = analisar_reuniao(transcricao, arquivo_origem=caminho.name, **extras)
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
        notificar_n8n(arquivo_html.name)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
