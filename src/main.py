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
    python src/main.py samples/reuniao_exemplo.txt --anonimizar   # mascara dados pessoais
    python src/main.py samples/reuniao_exemplo.txt --para ana@exemplo.com,bruno@exemplo.com

Tarefas registradas (com status):
    python src/main.py tarefas listar
    python src/main.py tarefas listar --status pendente --responsavel Júlia
    python src/main.py tarefas listar --vencidas
    python src/main.py tarefas status 3 concluida

Atas repetidas (mesma transcrição analisada mais de uma vez):
    python src/main.py deduplicar            # só simula
    python src/main.py deduplicar --aplicar  # faz backup e aplica

Trello (credenciais e listas no .env):
    python src/main.py trello quadros                 # ids de quadros e listas
    python src/main.py trello enviar --simular        # mostra o que seria criado
    python src/main.py trello enviar                  # cria os cartões que faltam
    python src/main.py trello enviar --ata 11         # só as tarefas da ata 11
    python src/main.py samples/reuniao.txt --trello   # envia logo após gerar a ata

Follow-up das tarefas vencidas (e-mail via n8n):
    python src/main.py followup --simular             # mostra o que seria enviado
    python src/main.py followup                       # modo teste (FOLLOWUP_EMAIL_TESTE)
    python src/main.py followup --producao            # cobra os responsáveis
    python src/main.py followup --simular --hoje 2026-10-01

Revisão humana (com AGENTEHT_REVISAO=1, o padrão, a ata nasce rascunho):
    python src/main.py atas listar --status rascunho
    python src/main.py atas ver 12
    python src/main.py atas aprovar 12                # e-mail (modo teste), Trello: só agora
    python src/main.py atas aprovar 12 --producao     # e-mail aos destinatários reais
    python src/main.py atas destinatarios 12 --para "ana@exemplo.com; bruno@exemplo.com"
    python src/main.py atas reenviar 12               # reenvia o e-mail (modo teste)
    python src/main.py atas rejeitar 12 --motivo "responsáveis trocados"

Auditoria (log append-only com cadeia de hashes):
    python src/main.py auditoria listar --evento ata_aprovada --limite 50
    python src/main.py auditoria verificar

Privacidade (retenção e exclusão):
    python src/main.py limpar-dados                   # só simula
    python src/main.py limpar-dados --aplicar         # apaga o que passou do prazo
    python src/main.py atas excluir 12 --confirmar    # apaga a ata a pedido do titular

Interface web (Streamlit, só em 127.0.0.1) e modo demonstração:
    python src/main.py interface                      # dados reais
    python src/main.py interface --demo               # dados fictícios, sem chamadas externas
    python src/main.py demo                           # (re)gera data/demo/demo.db
"""

import argparse
import json
import os
import sqlite3
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

import requests
from ambiente import carregar_env

from agent import AgenteError, analisar_reuniao
import anonimizacao
import auditoria
import demo
import destinatarios as validacao_destinatarios
import notificacao
import privacidade
import revisao
import servicos
import trello
from database import (
    REVISAO_APROVADA,
    REVISAO_RASCUNHO,
    REVISAO_REJEITADA,
    STATUS_REVISAO,
    AtaRegistrada,
    RevisaoError,
    TarefaError,
    TarefaRegistrada,
    ata_existe,
    atualizar_status,
    buscar_ata,
    buscar_tarefa,
    id_da_ata_da_transcricao,
    listar_atas,
    listar_tarefas,
    situacao_da_transcricao,
    tarefas_com_cartao_e_prazo,
)
from datas import data_iso, formatar_br, interpretar_data
from deduplicacao import RelatorioDeduplicacao, deduplicar
import followup
from exportar_html import salvar_html
from importar_teams import eh_transcricao_teams, importar_transcricao
from integracao_trello import (
    RelatorioEnvio,
    avisar_vencimentos,
    enviar_tarefas,
    sincronizar_status,
)
from models import Ata, StatusTarefa
from transcricao import obter_transcricao

LARGURA = 72

_RAIZ = Path(__file__).resolve().parent.parent

# Webhook do fluxo do n8n que envia a ata por e-mail (veja notificacao.py).
N8N_WEBHOOK_URL_PADRAO = notificacao.N8N_WEBHOOK_URL_PADRAO
N8N_TIMEOUT_SEGUNDOS = notificacao.N8N_TIMEOUT_SEGUNDOS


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
    "argument ": "argumento ",
}
# Trechos do meio da mensagem, também em inglês no argparse.
_TRECHOS_ARGPARSE = {
    "invalid choice: ": "opção inválida: ",
    "(choose from ": "(escolha entre ",
}

# Primeiros argumentos que levam a outros comandos em vez da análise.
COMANDO_TAREFAS = "tarefas"
COMANDO_DEDUPLICAR = "deduplicar"
COMANDO_TRELLO = "trello"
COMANDO_FOLLOWUP = "followup"
COMANDO_ATAS = "atas"
COMANDO_AUDITORIA = "auditoria"
COMANDO_LIMPAR = "limpar-dados"
COMANDO_INTERFACE = "interface"
COMANDO_DEMO = "demo"

# Liga o envio ao Trello depois de gerar cada ata (o mesmo que --trello).
VAR_ENVIO_AUTOMATICO = "TRELLO_ENVIO_AUTOMATICO"
_VALORES_LIGADO = {"1", "true", "sim", "s", "yes", "on"}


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
        for ingles, portugues in _TRECHOS_ARGPARSE.items():
            message = message.replace(ingles, portugues)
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
        epilog=(
            f"Para acompanhar as tarefas registradas: "
            f"python src/main.py {COMANDO_TAREFAS} --help. "
            f"Para limpar atas repetidas: python src/main.py {COMANDO_DEDUPLICAR} --help. "
            f"Para o Trello: python src/main.py {COMANDO_TRELLO} --help. "
            f"Para cobrar tarefas vencidas: python src/main.py {COMANDO_FOLLOWUP} --help. "
            f"Para revisar atas: python src/main.py {COMANDO_ATAS} --help. "
            f"Para a auditoria: python src/main.py {COMANDO_AUDITORIA} --help. "
            f"Para expurgar dados antigos: python src/main.py {COMANDO_LIMPAR} --help. "
            f"Para a interface web: python src/main.py {COMANDO_INTERFACE} --help"
        ),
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
    parser.add_argument(
        "--trello",
        action="store_true",
        help=(
            "depois de salvar a ata, cria no Trello os cartões das tarefas dela "
            f"(também ligado por {VAR_ENVIO_AUTOMATICO}=1 no .env)"
        ),
    )
    parser.add_argument(
        "--anonimizar",
        action="store_true",
        help=(
            "troca e-mails, telefones, CPFs, CNPJs, nomes dos participantes e termos de "
            "config/termos_sensiveis.txt por marcadores antes de enviar o texto ao Gemini "
            f"(também ligado por {anonimizacao.VAR_ANONIMIZAR}=1 no .env)"
        ),
    )
    _argumento_para(parser)
    _argumento_producao(parser)
    parser.add_argument("-h", "--help", action="help", help="mostra esta ajuda e sai")
    return parser


def _destinatarios_argumento(texto: str) -> list[str]:
    try:
        return validacao_destinatarios.validar(texto)
    except validacao_destinatarios.DestinatariosError as erro:
        raise argparse.ArgumentTypeError(str(erro)) from None


def _argumento_para(parser: argparse.ArgumentParser, obrigatorio: bool = False) -> None:
    parser.add_argument(
        "--para", type=_destinatarios_argumento, metavar="EMAILS", required=obrigatorio,
        help=(
            "e-mails de quem recebe a ata, separados por vírgula ou ponto e vírgula "
            f"(até {validacao_destinatarios.MAX_DESTINATARIOS})"
        ),
    )


def _argumento_producao(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--producao", action="store_true",
        help=(
            "envia o e-mail da ata aos destinatários reais; sem isso, vale o modo teste "
            f"(tudo vai para {notificacao.VAR_EMAIL_TESTE} ou "
            f"{notificacao.VAR_EMAIL_TESTE_ALTERNATIVA})"
        ),
    )


AVISO_ANONIMIZACAO_GRAVACAO = (
    "⚠️  Anonimização com gravação de áudio ou vídeo: a transcrição é feita pelo "
    "Gemini sobre o ARQUIVO ORIGINAL (vozes e nomes ditos na gravação), ou já foi "
    "feita assim, se vier do cache. A anonimização vale só para a análise do texto "
    "transcrito, não para a transcrição."
)


def _envio_automatico_ligado(flag: bool) -> bool:
    if flag:
        return True
    carregar_env()
    return os.getenv(VAR_ENVIO_AUTOMATICO, "").strip().casefold() in _VALORES_LIGADO


def enviar_ata_ao_trello(transcricao: str) -> bool:
    """Envia as tarefas da ata recém-gerada; diz se deu tudo certo.

    Nunca interrompe o programa: a ata já está salva, só os cartões ficam
    para depois (`python src/main.py trello enviar`).
    """
    ata_id = id_da_ata_da_transcricao(transcricao)
    if ata_id is None:
        print(
            "⚠️  Não achei a ata no histórico para enviar ao Trello. "
            f"Rode depois: python src/main.py {COMANDO_TRELLO} enviar",
            file=sys.stderr,
        )
        return False
    return enviar_tarefas_da_ata_ao_trello(ata_id)


def enviar_tarefas_da_ata_ao_trello(ata_id: int) -> bool:
    """Cria os cartões que faltam para as tarefas da ata; diz se deu tudo certo."""
    depois = f"Rode depois: python src/main.py {COMANDO_TRELLO} enviar"
    try:
        relatorio = enviar_tarefas(ata_id=ata_id)
    except (trello.TrelloError, TarefaError, sqlite3.Error, OSError) as erro:
        print(f"⚠️  Tarefas não enviadas ao Trello: {erro} {depois}", file=sys.stderr)
        return False
    imprimir_relatorio_envio(relatorio)
    return not relatorio.erros


def _url_do_webhook() -> str:
    """N8N_WEBHOOK_URL do .env na raiz do projeto, ou o padrão."""
    carregar_env()
    return os.getenv("N8N_WEBHOOK_URL", "").strip() or N8N_WEBHOOK_URL_PADRAO


def _motivo_da_falha(erro: requests.RequestException, url: str) -> str:
    return notificacao.motivo_da_falha(erro, url)


def notificar_n8n(
    nome_arquivo: str,
    ata_id: int | None = None,
    ata: Ata | None = None,
    destinatarios=(),
    producao: bool = False,
    origem: str = "aprovacao",
    por: str | None = None,
) -> bool:
    """Avisa o n8n de que há uma ata em HTML para enviar; diz se o aviso chegou.

    Para quem vai segue notificacao.planejar_envio (modo teste por padrão,
    produção só com --producao). Uma falha aqui nunca interrompe o programa:
    a ata já está salva, só o e-mail deixa de ser disparado. O resultado vai
    para a auditoria e para data/email_ata.log (e-mails mascarados).
    """
    plano = notificacao.planejar_envio(destinatarios, ata or Ata(tipo_reuniao="Reunião", resumo="-"),
                                       producao)
    resultado = notificacao.avisar_ata(
        nome_arquivo, ata_id, url=_url_do_webhook(), plano=plano, origem=origem, por=por
    )
    if not plano.enviar:
        print(f"✉️  {plano.motivo}", file=sys.stderr)
        return False
    if not resultado.enviado:
        print(
            f"⚠️  Não foi possível notificar o n8n: {resultado.motivo}. "
            "A ata foi salva normalmente, mas o e-mail automático não foi disparado.",
            file=sys.stderr,
        )
        return False
    print("📨  n8n notificado para o envio da ata por e-mail.")
    print(f"    {plano.descricao()}")
    return True


def _eh_comando(argumentos: list[str], comando: str) -> bool:
    """`comando` como primeiro argumento, a menos que seja um arquivo de verdade."""
    return bool(argumentos) and argumentos[0] == comando and not Path(comando).is_file()


def _eh_comando_tarefas(argumentos: list[str]) -> bool:
    return _eh_comando(argumentos, COMANDO_TAREFAS)


def main() -> int:
    _preparar_terminal()

    if _eh_comando_tarefas(sys.argv[1:]):
        return comando_tarefas(sys.argv[2:])
    if _eh_comando(sys.argv[1:], COMANDO_DEDUPLICAR):
        return comando_deduplicar(sys.argv[2:])
    if _eh_comando(sys.argv[1:], COMANDO_TRELLO):
        return comando_trello(sys.argv[2:])
    if _eh_comando(sys.argv[1:], COMANDO_FOLLOWUP):
        return comando_followup(sys.argv[2:])
    if _eh_comando(sys.argv[1:], COMANDO_ATAS):
        return comando_atas(sys.argv[2:])
    if _eh_comando(sys.argv[1:], COMANDO_AUDITORIA):
        return comando_auditoria(sys.argv[2:])
    if _eh_comando(sys.argv[1:], COMANDO_LIMPAR):
        return comando_limpar_dados(sys.argv[2:])
    if _eh_comando(sys.argv[1:], COMANDO_INTERFACE):
        return comando_interface(sys.argv[2:])
    if _eh_comando(sys.argv[1:], COMANDO_DEMO):
        return comando_demo(sys.argv[2:])

    args = _criar_parser().parse_args()

    caminho = Path(args.transcricao)
    if not caminho.is_file():
        print(f"Arquivo não encontrado: {caminho}", file=sys.stderr)
        return 2
    anonimizar = args.anonimizar or anonimizacao.anonimizacao_ligada()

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
        if anonimizar:
            print(AVISO_ANONIMIZACAO_GRAVACAO, file=sys.stderr, flush=True)
        try:
            transcricao = obter_transcricao(caminho, retranscrever=args.retranscrever)
        except AgenteError as erro:
            print(f"\n❌  {erro}", file=sys.stderr)
            return 1

    print(f"🤖  Analisando {caminho.name}...", flush=True)

    try:
        extras = {"data_reuniao": args.data} if args.data else {}
        if anonimizar:
            extras["anonimizar"] = True
        ata = analisar_reuniao(transcricao, arquivo_origem=caminho.name, **extras)
    except AgenteError as erro:
        print(f"\n❌  {erro}", file=sys.stderr)
        return 1

    imprimir_ata(ata)

    # A revisão decide se a ata já tem efeito (e-mail, Trello) ou é rascunho.
    situacao = situacao_da_transcricao(transcricao)
    if situacao is None:
        # A ata não foi gravada no histórico (o agente já avisou o motivo).
        ata_id = None
        status = REVISAO_RASCUNHO if revisao.revisao_ligada() else REVISAO_APROVADA
    else:
        ata_id, status = situacao
    destinos = _gravar_destinatarios(ata_id, args.para)
    if status != REVISAO_APROVADA:
        return _ata_sem_efeito(ata, caminho.name, ata_id, status, args)

    if args.html:
        try:
            arquivo_html = salvar_html(ata, caminho.name)
        except OSError as erro:
            print(f"\n❌  Não foi possível salvar o HTML da ata: {erro}", file=sys.stderr)
            return 1
        print(f"📄  HTML salvo em {arquivo_html}")
        notificar_n8n(arquivo_html.name, ata_id, ata, destinos, args.producao)

    if _envio_automatico_ligado(args.trello):
        enviar_ata_ao_trello(transcricao)

    return 0


def _gravar_destinatarios(ata_id: int | None, emails: list[str] | None) -> tuple[str, ...]:
    """Grava os destinatários do --para na ata; devolve os que valem para o envio."""
    if ata_id is None:
        if emails:
            print("⚠️  Destinatários não gravados: a ata não está no histórico.", file=sys.stderr)
        return tuple(emails or ())
    if emails:
        try:
            registro = revisao.definir_destinatarios(ata_id, emails, na_criacao=True)
        except RevisaoError as erro:
            print(f"⚠️  Destinatários não gravados: {erro}", file=sys.stderr)
        else:
            print(f"📧  {len(registro.destinatarios)} destinatário(s) gravado(s) na ata #{ata_id}.")
            return registro.destinatarios
    return buscar_ata(ata_id).destinatarios


def _ata_sem_efeito(
    ata: Ata, nome_origem: str, ata_id: int | None, status: str, args: argparse.Namespace
) -> int:
    """Ata em rascunho (ou rejeitada): nada sai do banco até a aprovação."""
    if status == REVISAO_REJEITADA:
        print(
            f"🚫  A ata #{ata_id} está rejeitada e o conteúdo não mudou: nada foi "
            "enviado (e-mail, Trello). Veja: "
            f"python src/main.py {COMANDO_ATAS} ver {ata_id}"
        )
        return 0
    print()
    if ata_id is None:
        print(
            "📝  A ata não foi gravada no histórico e a revisão humana está ligada: "
            "nada foi enviado (e-mail, Trello).",
            file=sys.stderr,
        )
    else:
        print(
            f"📝  Ata #{ata_id} salva como RASCUNHO, aguardando revisão. Nada foi "
            "enviado: e-mail, Trello e cobrança só depois da aprovação."
        )
        print(f"    Ver:      python src/main.py {COMANDO_ATAS} ver {ata_id}")
        print(f"    Aprovar:  python src/main.py {COMANDO_ATAS} aprovar {ata_id}")
        print(
            f"    Rejeitar: python src/main.py {COMANDO_ATAS} rejeitar {ata_id} "
            '--motivo "..."'
        )
    if args.html:
        try:
            arquivo_html = salvar_html(ata, nome_origem, rascunho=True)
        except OSError as erro:
            print(f"\n❌  Não foi possível salvar o HTML da ata: {erro}", file=sys.stderr)
            return 1
        print(f"📄  HTML do rascunho salvo em {arquivo_html} (não foi enviado ao n8n)")
    if _envio_automatico_ligado(args.trello):
        print("ℹ️  Trello: os cartões serão criados quando a ata for aprovada.")
    return 0


# ── Comandos de tarefas ───────────────────────────────────────────────────

_ROTULO_STATUS = {
    StatusTarefa.PENDENTE: "⏳",
    StatusTarefa.EM_ANDAMENTO: "🔄",
    StatusTarefa.CONCLUIDA: "✅",
    StatusTarefa.CANCELADA: "🚫",
}
_STATUS_VALIDOS = ", ".join(s.value for s in StatusTarefa)


def _hoje() -> date:
    """Data de hoje; isolada para os testes fixarem o dia."""
    return date.today()


def _id_tarefa(texto: str) -> int:
    """Tipo do argumento id: inteiro positivo."""
    if not texto.isdigit() or int(texto) == 0:
        raise argparse.ArgumentTypeError(f"id inválido: '{texto}' (use o número da tarefa)")
    return int(texto)


def _momento_br(iso: str) -> str:
    """'2026-11-21T14:32:05' → '21/11/2026 14:32'."""
    try:
        return datetime.fromisoformat(iso).strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return iso


def _criar_parser_tarefas() -> argparse.ArgumentParser:
    parser = _ParserPt(
        prog=f"python src/main.py {COMANDO_TAREFAS}",
        description="Lista as tarefas registradas nas atas e muda o status delas.",
        formatter_class=_FormatadorPt,
        add_help=False,
    )
    parser._positionals.title = "Comandos"
    parser._optionals.title = "Opções"
    parser.add_argument("-h", "--help", action="help", help="mostra esta ajuda e sai")
    comandos = parser.add_subparsers(dest="comando", required=True, metavar="comando")

    listar = comandos.add_parser(
        "listar",
        # prog explícito: o padrão herda o "Uso: " do pai e sai "Uso: Uso: ...".
        prog=f"python src/main.py {COMANDO_TAREFAS} listar",
        help="lista as tarefas, com filtros opcionais",
        description="Lista as tarefas registradas, das com prazo mais próximo às sem prazo.",
        formatter_class=_FormatadorPt,
        add_help=False,
    )
    listar._optionals.title = "Opções"
    listar.add_argument(
        "--status", metavar="STATUS", help=f"só as tarefas com este status ({_STATUS_VALIDOS})"
    )
    listar.add_argument(
        "--responsavel",
        metavar="NOME",
        help="só as tarefas deste responsável (ignora maiúsculas e acentos)",
    )
    listar.add_argument(
        "--vencidas",
        action="store_true",
        help="só as pendentes ou em andamento com prazo anterior a hoje",
    )
    listar.add_argument("-h", "--help", action="help", help="mostra esta ajuda e sai")

    status = comandos.add_parser(
        "status",
        # prog explícito: o padrão herda o "Uso: " do pai e sai "Uso: Uso: ...".
        prog=f"python src/main.py {COMANDO_TAREFAS} status",
        help="muda o status de uma tarefa pelo id",
        description="Muda o status de uma tarefa. O id aparece na listagem (#id).",
        formatter_class=_FormatadorPt,
        add_help=False,
    )
    status._positionals.title = "Argumentos"
    status._optionals.title = "Opções"
    status.add_argument("id", type=_id_tarefa, help="número da tarefa, como na listagem")
    status.add_argument("novo_status", metavar="status", help=f"novo status ({_STATUS_VALIDOS})")
    status.add_argument("-h", "--help", action="help", help="mostra esta ajuda e sai")
    return parser


def _descrever_filtros(args: argparse.Namespace, hoje: date) -> str:
    filtros = []
    if args.status:
        filtros.append(f"status {args.status}")
    if args.responsavel:
        filtros.append(f"responsável {args.responsavel}")
    if args.vencidas:
        filtros.append(f"vencidas em {formatar_br(hoje)}")
    return f" — {', '.join(filtros)}" if filtros else ""


def imprimir_tarefa(tarefa: TarefaRegistrada, hoje: date) -> None:
    """Uma tarefa da listagem: id, status, prazo em DD/MM/AAAA e ata de origem."""
    print(f"#{tarefa.id}  {_ROTULO_STATUS[tarefa.status]} [{tarefa.status}]  {tarefa.descricao}")
    vencida = "  ⚠️  vencida" if tarefa.vencida(hoje) else ""
    print(
        f"    👤 {_ou_vazio(tarefa.responsavel, 'sem responsável definido')}"
        f"    📅 {_ou_vazio(tarefa.prazo_exibicao(), 'sem prazo definido')}{vencida}"
    )
    reuniao = f" (reunião de {tarefa.data_reuniao})" if tarefa.data_reuniao else ""
    print(f"    📁 {tarefa.arquivo_origem}{reuniao}")
    if tarefa.status_revisao == REVISAO_RASCUNHO:
        print(
            f"    📝 ata #{tarefa.ata_id} em rascunho: fora do Trello e da cobrança "
            "até ser aprovada"
        )
    elif tarefa.status_revisao == REVISAO_REJEITADA:
        print(f"    🚫 ata #{tarefa.ata_id} rejeitada")
    if tarefa.concluida_em:
        print(f"    🏁 concluída em {_momento_br(tarefa.concluida_em)}")
    if tarefa.trello_url:
        print(f"    🔗 {tarefa.trello_url}")


def _listar(args: argparse.Namespace) -> int:
    hoje = _hoje()
    tarefas = listar_tarefas(
        status=args.status, responsavel=args.responsavel, vencidas=args.vencidas, hoje=hoje
    )
    _titulo(f"✅  TAREFAS ({len(tarefas)}){_descrever_filtros(args, hoje)}")
    if not tarefas:
        print("Nenhuma tarefa encontrada.")
    for tarefa in tarefas:
        imprimir_tarefa(tarefa, hoje)
    print()
    return 0


def _mudar_status(args: argparse.Namespace) -> int:
    # Grava, audita e leva ao Trello (servicos.py); o status local já foi
    # gravado quando o Trello é chamado, e falha ali é só aviso.
    resultado = servicos.mudar_status_tarefa(args.id, args.novo_status, origem="cli")
    tarefa = resultado.tarefa
    print(f"✔️  Tarefa #{tarefa.id}: {resultado.anterior} → {tarefa.status}")
    imprimir_tarefa(tarefa, _hoje())
    if resultado.trello is not None:
        if resultado.trello.ok:
            print(f"🔄  Trello: {resultado.trello.mensagem}.")
        else:
            print(f"⚠️  {resultado.trello.mensagem}", file=sys.stderr)
    return 0


def comando_tarefas(argumentos: list[str]) -> int:
    """`python src/main.py tarefas ...`: listar ou mudar o status."""
    args = _criar_parser_tarefas().parse_args(argumentos)
    executar = _listar if args.comando == "listar" else _mudar_status
    try:
        return executar(args)
    except TarefaError as erro:
        print(f"❌  {erro}", file=sys.stderr)
        return 2


# ── Deduplicação ──────────────────────────────────────────────────────────


def _criar_parser_deduplicar() -> argparse.ArgumentParser:
    parser = _ParserPt(
        prog=f"python src/main.py {COMANDO_DEDUPLICAR}",
        description=(
            "Unifica as atas da mesma reunião (mesma transcrição analisada mais de "
            "uma vez) e as tarefas parecidas dentro de cada ata (paráfrases de "
            "reanálises). Fica a ata mais recente e a tarefa com mais vínculo e "
            "status mais avançado, completada com o prazo e o responsável que faltem. "
            "Sem --aplicar, só mostra o que seria feito."
        ),
        formatter_class=_FormatadorPt,
        add_help=False,
    )
    parser._optionals.title = "Opções"
    parser.add_argument(
        "--aplicar",
        action="store_true",
        help="aplica a limpeza (antes, salva um backup do banco em data/backups/)",
    )
    parser.add_argument("-h", "--help", action="help", help="mostra esta ajuda e sai")
    return parser


def _lista_de_ids(ids) -> str:
    return ", ".join(f"#{i}" for i in ids)


def imprimir_relatorio_deduplicacao(relatorio: RelatorioDeduplicacao) -> None:
    modo = "aplicada" if relatorio.aplicado else "simulação (nada foi alterado)"
    _titulo(f"🧹  DEDUPLICAÇÃO — {modo}")
    if relatorio.backup:
        print(f"💾  Backup salvo em {relatorio.backup}")
    if not relatorio.grupos:
        print("Nenhuma reunião repetida encontrada.")
    for grupo in relatorio.grupos:
        total = len(grupo.descartadas) + 1
        print(
            f"• {grupo.arquivo_origem}: {total} atas "
            f"({_lista_de_ids(sorted((*grupo.descartadas, grupo.mantida)))}) "
            f"→ fica a #{grupo.mantida} (registrada em {_momento_br(grupo.mantida_em)})"
        )
    if relatorio.parecidas:
        print()
        print("Tarefas parecidas na mesma ata (fica a da direita):")
    for item in relatorio.parecidas:
        ganhos = f"  + {', '.join(item.completados)}" if item.completados else ""
        print(
            f"• ata #{item.ata_id}: #{item.removida} → #{item.mantida} "
            f"(similaridade {item.nota:.2f}){ganhos}"
        )
        print(f"    sai:  {item.descricao_removida}")
        print(f"    fica: {item.descricao_mantida}")
    if relatorio.conflitos:
        print()
        print("⚠️  Parecidas, mas cada uma com o seu cartão (resolva à mão):")
        for item in relatorio.conflitos:
            print(f"• ata #{item.ata_id}: #{item.mantida} e #{item.removida}")
    print()
    print(f"Atas:    {relatorio.atas_antes} → {relatorio.atas_depois}")
    print(
        f"Tarefas: {relatorio.tarefas_antes} → {relatorio.tarefas_depois}  "
        f"({relatorio.tarefas_unificadas} unificadas, {relatorio.tarefas_movidas} "
        f"movidas para a ata mantida, {relatorio.tarefas_descartadas} descartadas)"
    )
    print(f"Tarefas parecidas unificadas na mesma ata: {len(relatorio.parecidas)}")
    if relatorio.atas_sem_hash:
        print(
            f"⚠️  {relatorio.atas_sem_hash} ata(s) sem a transcrição de origem: não "
            "dá para saber se são repetidas, então ficam como estão."
        )
    if not relatorio.aplicado and (relatorio.grupos or relatorio.parecidas):
        print()
        print(f"Para aplicar: python src/main.py {COMANDO_DEDUPLICAR} --aplicar")
    print()


def comando_deduplicar(argumentos: list[str]) -> int:
    """`python src/main.py deduplicar [--aplicar]`."""
    args = _criar_parser_deduplicar().parse_args(argumentos)
    try:
        relatorio = deduplicar(aplicar=args.aplicar)
    except (OSError, sqlite3.Error) as erro:
        print(f"❌  Não foi possível deduplicar o banco: {erro}", file=sys.stderr)
        return 1
    imprimir_relatorio_deduplicacao(relatorio)
    if relatorio.aplicado and relatorio.prazo_data_preenchido:
        # O banco já está gravado; o Trello só acompanha (falha vira aviso).
        avisar_vencimentos(relatorio.prazo_data_preenchido)
    return 0


# ── Trello ────────────────────────────────────────────────────────────────


def _id_ata(texto: str) -> int:
    """Tipo do argumento --ata: inteiro positivo."""
    if not texto.isdigit() or int(texto) == 0:
        raise argparse.ArgumentTypeError(f"id de ata inválido: '{texto}' (use o número da ata)")
    return int(texto)


def _criar_parser_trello() -> argparse.ArgumentParser:
    parser = _ParserPt(
        prog=f"python src/main.py {COMANDO_TRELLO}",
        description=(
            "Envia as tarefas para o Trello e mostra os ids de quadros e listas. "
            "Credenciais e ids das listas ficam no .env."
        ),
        formatter_class=_FormatadorPt,
        add_help=False,
    )
    parser._positionals.title = "Comandos"
    parser._optionals.title = "Opções"
    parser.add_argument("-h", "--help", action="help", help="mostra esta ajuda e sai")
    comandos = parser.add_subparsers(dest="comando", required=True, metavar="comando")

    enviar = comandos.add_parser(
        "enviar",
        prog=f"python src/main.py {COMANDO_TRELLO} enviar",
        help="cria cartões para as tarefas que ainda não têm",
        description=(
            "Cria um cartão para cada tarefa sem cartão e não cancelada, na lista do "
            "status dela. Rodar de novo não duplica."
        ),
        formatter_class=_FormatadorPt,
        add_help=False,
    )
    enviar._optionals.title = "Opções"
    enviar.add_argument(
        "--simular",
        action="store_true",
        help="só mostra o que seria criado, sem chamar o Trello",
    )
    enviar.add_argument(
        "--ata", type=_id_ata, metavar="ID", help="só as tarefas desta ata"
    )
    enviar.add_argument("-h", "--help", action="help", help="mostra esta ajuda e sai")

    quadros = comandos.add_parser(
        "quadros",
        prog=f"python src/main.py {COMANDO_TRELLO} quadros",
        help="lista quadros e listas (nome e id) para preencher o .env",
        description="Mostra o nome e o id dos seus quadros do Trello e das listas de cada um.",
        formatter_class=_FormatadorPt,
        add_help=False,
    )
    quadros._optionals.title = "Opções"
    quadros.add_argument("--quadro", metavar="ID", help="só as listas deste quadro")
    quadros.add_argument("-h", "--help", action="help", help="mostra esta ajuda e sai")
    return parser


def _linha_tarefa_envio(tarefa: TarefaRegistrada) -> str:
    responsavel = f" — {tarefa.responsavel}" if tarefa.responsavel else ""
    return f"#{tarefa.id} (ata #{tarefa.ata_id}) {tarefa.descricao}{responsavel}"


def imprimir_relatorio_envio(relatorio: RelatorioEnvio) -> None:
    modo = "simulação (nada foi enviado)" if relatorio.simulado else "envio"
    _titulo(f"📌  TRELLO — {modo}")
    verbo = "Seriam criados" if relatorio.simulado else "Cartões criados"
    print(f"{verbo}: {len(relatorio.criados)}")
    for item in relatorio.criados:
        print(f"• {_linha_tarefa_envio(item.tarefa)}  →  {item.lista}")
        if item.url:
            print(f"    🔗 {item.url}")
    if relatorio.repetidas:
        print()
        print(f"Ignoradas por repetir outra tarefa da mesma ata: {len(relatorio.repetidas)}")
        for tarefa in relatorio.repetidas:
            print(f"• {_linha_tarefa_envio(tarefa)}")
    if relatorio.ja_tinham_cartao:
        print()
        print(
            f"Ignoradas porque ganharam cartão ou foram canceladas durante o envio: "
            f"{len(relatorio.ja_tinham_cartao)}"
        )
    if relatorio.listas_faltando and relatorio.simulado:
        print()
        print(f"⚠️  Para enviar de verdade, configure no .env: {', '.join(relatorio.listas_faltando)}")
    if relatorio.erros:
        print()
        for erro in relatorio.erros:
            print(f"❌  {erro}", file=sys.stderr)
        if relatorio.interrompido:
            print(
                "⏹️  Envio interrompido. Os cartões já criados ficaram gravados; "
                "rode de novo depois de corrigir.",
                file=sys.stderr,
            )
    if relatorio.simulado and relatorio.criados:
        print()
        print(f"Para enviar: python src/main.py {COMANDO_TRELLO} enviar")
    print()


def _trello_enviar(args: argparse.Namespace) -> int:
    if args.ata is not None and not ata_existe(args.ata):
        print(f"❌  Ata {args.ata} não encontrada.", file=sys.stderr)
        return 2
    if args.ata is not None:
        status = buscar_ata(args.ata).status_revisao
        if status != REVISAO_APROVADA:
            print(
                f"❌  A ata #{args.ata} está {status}: só tarefas de atas aprovadas vão "
                f"para o Trello (python src/main.py {COMANDO_ATAS} aprovar {args.ata}).",
                file=sys.stderr,
            )
            return 2
    relatorio = enviar_tarefas(ata_id=args.ata, simular=args.simular)
    imprimir_relatorio_envio(relatorio)
    return 1 if relatorio.erros else 0


def _trello_quadros(args: argparse.Namespace) -> int:
    config = trello.carregar_config()
    if args.quadro:
        quadros = [trello.ItemTrello(id=args.quadro, nome="(quadro informado)")]
    else:
        quadros = trello.listar_quadros(config=config)
    _titulo(f"📋  QUADROS DO TRELLO ({len(quadros)})")
    if not quadros:
        print("Nenhum quadro aberto encontrado para este token.")
    for quadro in quadros:
        print(f"{quadro.nome}  (id {quadro.id})")
        listas = trello.listar_listas(quadro.id, config=config)
        if not listas:
            print("    (sem listas)")
        for lista in listas:
            print(f"    • {lista.nome:<30} id {lista.id}")
    print()
    print("Copie os ids das listas para o .env:")
    for status, variavel in trello.VAR_LISTA.items():
        print(f"    {variavel:<26} ← lista \"{trello.NOME_LISTA[status]}\"")
    print()
    return 0


def comando_trello(argumentos: list[str]) -> int:
    """`python src/main.py trello enviar|quadros ...`."""
    args = _criar_parser_trello().parse_args(argumentos)
    executar = _trello_enviar if args.comando == "enviar" else _trello_quadros
    try:
        return executar(args)
    except trello.TrelloError as erro:
        print(f"❌  {erro}", file=sys.stderr)
        return 1
    except (TarefaError, sqlite3.Error, OSError) as erro:
        print(f"❌  Erro no banco: {erro}", file=sys.stderr)
        return 1


# ── Follow-up de tarefas vencidas ─────────────────────────────────────────


def _data_iso_argumento(texto: str) -> date:
    """Tipo do argumento --hoje: só AAAA-MM-DD."""
    data = data_iso(texto)
    if data is None:
        raise argparse.ArgumentTypeError(f"data inválida: '{texto}' (use AAAA-MM-DD)")
    return data


def _criar_parser_followup() -> argparse.ArgumentParser:
    parser = _ParserPt(
        prog=f"python src/main.py {COMANDO_FOLLOWUP}",
        description=(
            "Cobra por e-mail (via n8n) os responsáveis por tarefas vencidas. Sem "
            f"--producao, tudo vai para {followup.VAR_EMAIL_TESTE}. Tarefas sem "
            "prazo_data nunca são cobradas."
        ),
        formatter_class=_FormatadorPt,
        add_help=False,
    )
    parser._optionals.title = "Opções"
    parser.add_argument(
        "--simular",
        action="store_true",
        help="só mostra o que seria enviado, sem chamar o n8n nem gravar nada",
    )
    parser.add_argument(
        "--producao",
        action="store_true",
        help="envia para os responsáveis de verdade (sem isso, só modo teste)",
    )
    parser.add_argument(
        "--hoje",
        type=_data_iso_argumento,
        metavar="AAAA-MM-DD",
        help="data usada como hoje, para testar (padrão: a data de hoje)",
    )
    parser.add_argument("-h", "--help", action="help", help="mostra esta ajuda e sai")
    return parser


_NOME_MODO = {
    followup.MODO_TESTE: "TESTE (tudo vai para o e-mail de teste)",
    followup.MODO_PRODUCAO: "PRODUÇÃO (cada responsável recebe o seu)",
    None: f"indefinido (defina {followup.VAR_EMAIL_TESTE} ou use --producao)",
}


def imprimir_relatorio_followup(relatorio: followup.RelatorioFollowup) -> None:
    """Resumo no terminal; e-mails sempre mascarados."""
    plano = relatorio.plano
    situacao = "simulação (nada foi enviado nem gravado)" if relatorio.simulado else "envio"
    _titulo(f"📬  FOLLOW-UP DE TAREFAS VENCIDAS — {situacao}")
    print(f"Hoje: {formatar_br(plano.hoje)}    Modo: {_NOME_MODO[plano.modo]}")
    print()
    if not plano.grupos:
        print("Nenhuma cobrança a enviar.")
    for grupo in plano.grupos:
        destino = followup.mascarar_email(plano.destino(grupo))
        real = (
            f" (real: {followup.mascarar_email(grupo.email_real)})"
            if plano.modo == followup.MODO_TESTE
            else ""
        )
        print(f"👤 {grupo.responsavel} → {destino}{real} — {len(grupo.itens)} tarefa(s)")
        for item in grupo.itens:
            tarefa = item.tarefa
            print(
                f"    #{tarefa.id}  {tarefa.descricao}  "
                f"(prazo {formatar_br(data_iso(tarefa.prazo_data))}, "
                f"{item.dias_atraso} dia(s) de atraso)"
            )
    if plano.sem_email:
        print()
        print("⚠️  Sem e-mail em config/responsaveis.json (não serão cobrados):")
        for nome, total in plano.sem_email.items():
            print(f"    • {nome}: {total} tarefa(s)")
    if plano.cobradas_recentemente:
        print()
        print(
            f"⏸️  {plano.cobradas_recentemente} tarefa(s) já cobradas há menos de "
            f"{followup.VAR_INTERVALO} dias ficaram de fora."
        )
    print()
    if relatorio.erro:
        print(
            f"❌  Não foi possível enviar ao n8n: {relatorio.erro}. "
            "Nenhuma tarefa foi marcada como cobrada.",
            file=sys.stderr,
        )
    elif relatorio.enviado:
        print(f"📨  n8n recebeu {len(plano.grupos)} cobrança(s).")
        if relatorio.marcadas:
            print(f"✔️  {relatorio.marcadas} tarefa(s) marcadas como cobradas.")
        elif plano.modo == followup.MODO_TESTE:
            print("ℹ️  Modo teste: as tarefas não foram marcadas como cobradas.")
    elif relatorio.simulado and plano.grupos:
        print(f"Para enviar: python src/main.py {COMANDO_FOLLOWUP}")
    print()


def comando_followup(argumentos: list[str]) -> int:
    """`python src/main.py followup [--simular] [--producao] [--hoje AAAA-MM-DD]`."""
    args = _criar_parser_followup().parse_args(argumentos)
    try:
        relatorio = followup.executar(
            hoje=args.hoje or _hoje(), producao=args.producao, simular=args.simular
        )
    except followup.FollowupError as erro:
        print(f"❌  {erro}", file=sys.stderr)
        return 2
    except (TarefaError, sqlite3.Error, OSError) as erro:
        print(f"❌  Erro no banco: {erro}", file=sys.stderr)
        return 1
    imprimir_relatorio_followup(relatorio)
    return 1 if relatorio.erro else 0



# ── Revisão humana das atas ───────────────────────────────────────────────

_ROTULO_REVISAO = {
    REVISAO_RASCUNHO: "📝",
    REVISAO_APROVADA: "✅",
    REVISAO_REJEITADA: "🚫",
}


def _status_revisao_argumento(texto: str) -> str:
    valor = texto.strip().casefold()
    if valor not in STATUS_REVISAO:
        raise argparse.ArgumentTypeError(
            f"status inválido: '{texto}' (use {', '.join(STATUS_REVISAO)})"
        )
    return valor


def _motivo_argumento(texto: str) -> str:
    if not texto.strip():
        raise argparse.ArgumentTypeError("o motivo não pode ficar vazio")
    return texto.strip()


def _subcomando(comandos, pai: str, nome: str, ajuda: str, descricao: str):
    sub = comandos.add_parser(
        nome,
        # prog explícito: o padrão herda o "Uso: " do pai e sai "Uso: Uso: ...".
        prog=f"python src/main.py {pai} {nome}",
        help=ajuda,
        description=descricao,
        formatter_class=_FormatadorPt,
        add_help=False,
    )
    sub._positionals.title = "Argumentos"
    sub._optionals.title = "Opções"
    return sub


def _ajuda(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("-h", "--help", action="help", help="mostra esta ajuda e sai")


def _criar_parser_atas() -> argparse.ArgumentParser:
    parser = _ParserPt(
        prog=f"python src/main.py {COMANDO_ATAS}",
        description=(
            "Revisão humana das atas geradas pela IA. Com AGENTEHT_REVISAO=1 (padrão), "
            "a ata nasce rascunho e só dispara e-mail, Trello e cobrança depois de aprovada."
        ),
        formatter_class=_FormatadorPt,
        add_help=False,
    )
    parser._positionals.title = "Comandos"
    parser._optionals.title = "Opções"
    _ajuda(parser)
    comandos = parser.add_subparsers(dest="comando", required=True, metavar="comando")

    listar = _subcomando(
        comandos, COMANDO_ATAS, "listar", "lista as atas e a situação da revisão",
        "Lista as atas do histórico, das mais recentes às mais antigas.",
    )
    listar.add_argument(
        "--status", type=_status_revisao_argumento, metavar="STATUS",
        help=f"só as atas com este status ({', '.join(STATUS_REVISAO)})",
    )
    _ajuda(listar)

    ver = _subcomando(
        comandos, COMANDO_ATAS, "ver", "mostra uma ata como no terminal",
        "Mostra a ata e a situação da revisão.",
    )
    ver.add_argument("id", type=_id_ata, help="número da ata, como na listagem")
    _ajuda(ver)

    aprovar = _subcomando(
        comandos, COMANDO_ATAS, "aprovar", "aprova um rascunho e executa as ações automáticas",
        (
            "Aprova o rascunho. Depois, gera o HTML sem o aviso de rascunho, avisa o n8n "
            f"(e-mail) e, com --trello ou {VAR_ENVIO_AUTOMATICO}=1, cria os cartões."
        ),
    )
    aprovar.add_argument("id", type=_id_ata, help="número da ata, como na listagem")
    aprovar.add_argument(
        "--por", metavar="NOME", help="quem aprovou (padrão: o usuário do sistema)"
    )
    aprovar.add_argument(
        "--trello", action="store_true",
        help=f"cria os cartões no Trello (também ligado por {VAR_ENVIO_AUTOMATICO}=1)",
    )
    _argumento_producao(aprovar)
    _ajuda(aprovar)

    destinos = _subcomando(
        comandos, COMANDO_ATAS, "destinatarios", "troca os destinatários de um rascunho",
        "Grava os e-mails de quem recebe a ata. Só enquanto a ata é rascunho.",
    )
    destinos.add_argument("id", type=_id_ata, help="número da ata, como na listagem")
    _argumento_para(destinos, obrigatorio=True)
    destinos.add_argument("--por", metavar="NOME", help="quem alterou (padrão: o usuário do sistema)")
    _ajuda(destinos)

    reenviar = _subcomando(
        comandos, COMANDO_ATAS, "reenviar", "envia de novo o e-mail de uma ata aprovada",
        (
            "Gera o HTML de novo e avisa o n8n, com as mesmas regras do envio normal: "
            "modo teste por padrão, destinatários reais só com --producao."
        ),
    )
    reenviar.add_argument("id", type=_id_ata, help="número da ata, como na listagem")
    reenviar.add_argument("--por", metavar="NOME", help="quem pediu (padrão: o usuário do sistema)")
    _argumento_producao(reenviar)
    _ajuda(reenviar)

    rejeitar = _subcomando(
        comandos, COMANDO_ATAS, "rejeitar", "rejeita a ata e cancela as tarefas dela",
        (
            "Rejeita a ata: as tarefas pendentes e em andamento viram canceladas (os "
            "cartões do Trello são arquivados) e a ata não entra na memória do agente."
        ),
    )
    rejeitar.add_argument("id", type=_id_ata, help="número da ata, como na listagem")
    rejeitar.add_argument(
        "--motivo", type=_motivo_argumento, required=True, metavar="TEXTO",
        help="por que a ata foi rejeitada (obrigatório)",
    )
    rejeitar.add_argument(
        "--por", metavar="NOME", help="quem rejeitou (padrão: o usuário do sistema)"
    )
    _ajuda(rejeitar)

    excluir = _subcomando(
        comandos, COMANDO_ATAS, "excluir", "apaga a ata a pedido do titular (exige --confirmar)",
        (
            "Direito de exclusão: faz backup do banco, apaga a ata e as tarefas dela, arquiva "
            "os cartões no Trello e apaga os HTMLs e a transcrição em cache da ata. Sem "
            "--confirmar, só mostra o que seria apagado."
        ),
    )
    excluir.add_argument("id", type=_id_ata, help="número da ata, como na listagem")
    excluir.add_argument(
        "--confirmar", action="store_true", help="apaga de verdade (sem isso, nada muda)"
    )
    _ajuda(excluir)
    return parser


def _linha_revisao(registro: AtaRegistrada) -> str | None:
    if registro.status_revisao == REVISAO_RASCUNHO or not registro.revisada_por:
        return None
    verbo = "rejeitada" if registro.status_revisao == REVISAO_REJEITADA else "aprovada"
    quando = f" em {_momento_br(registro.revisada_em)}" if registro.revisada_em else ""
    return f"{verbo} por {registro.revisada_por}{quando}"


def _imprimir_resumo_ata(registro: AtaRegistrada) -> None:
    ata = registro.ata
    status = registro.status_revisao
    print(
        f"#{registro.id}  {_ROTULO_REVISAO.get(status, '•')} [{status}]  "
        f"{ata.tipo_reuniao} — {_ou_vazio(ata.data_reuniao, 'sem data')}"
    )
    print(
        f"    📁 {registro.arquivo_origem}    ✅ {registro.total_tarefas} tarefa(s)    "
        f"registrada em {_momento_br(registro.data_registro)}"
    )
    if linha := _linha_revisao(registro):
        print(f"    👤 {linha}")
    if registro.motivo_rejeicao:
        print(f"    💬 motivo: {registro.motivo_rejeicao}")
    if registro.destinatarios:
        print(f"    📧 {len(registro.destinatarios)} destinatário(s): {', '.join(registro.destinatarios)}")
    else:
        print("    📧 sem destinatários")


def _atas_listar(args: argparse.Namespace) -> int:
    atas = listar_atas(status=args.status)
    filtro = f" — {args.status}" if args.status else ""
    _titulo(f"📋  ATAS ({len(atas)}){filtro}")
    if not atas:
        print("Nenhuma ata encontrada.")
    for registro in atas:
        _imprimir_resumo_ata(registro)
    pendentes = sum(1 for r in atas if r.status_revisao == REVISAO_RASCUNHO)
    if pendentes and args.status != REVISAO_RASCUNHO:
        print()
        print(f"{pendentes} rascunho(s) aguardando revisão.")
    print()
    return 0


def _atas_ver(args: argparse.Namespace) -> int:
    registro = buscar_ata(args.id)
    imprimir_ata(registro.ata)
    _titulo(f"🔎  REVISÃO — ata #{registro.id}")
    _imprimir_resumo_ata(registro)
    if registro.status_revisao == REVISAO_RASCUNHO:
        print()
        print("📝  RASCUNHO — aguardando revisão. Nada foi enviado ainda.")
        print(f"    Aprovar:  python src/main.py {COMANDO_ATAS} aprovar {registro.id}")
        print(
            f"    Rejeitar: python src/main.py {COMANDO_ATAS} rejeitar {registro.id} "
            '--motivo "..."'
        )
    print()
    return 0


def executar_acoes_da_aprovacao(
    registro: AtaRegistrada, trello_flag: bool = False, producao: bool = False
) -> int:
    """O que a ata aprovada dispara: HTML sem o aviso + n8n, Trello e vencimentos.

    Cada ação falha sozinha (aviso), sem desfazer a aprovação. Devolve 1 se o
    HTML não pôde ser salvo, 0 nos demais casos (como na geração da ata).
    """
    codigo = 0
    try:
        arquivo_html = salvar_html(registro.ata, registro.arquivo_origem)
    except OSError as erro:
        print(f"❌  Não foi possível salvar o HTML da ata: {erro}", file=sys.stderr)
        codigo = 1
    else:
        print(f"📄  HTML salvo em {arquivo_html}")
        notificar_n8n(arquivo_html.name, registro.id, registro.ata, registro.destinatarios, producao,
                      por=registro.revisada_por)
    if _envio_automatico_ligado(trello_flag):
        enviar_tarefas_da_ata_ao_trello(registro.id)
    # Prazos preenchidos enquanto a ata era rascunho ficaram fora do Trello.
    if com_cartao := tarefas_com_cartao_e_prazo(registro.id):
        avisar_vencimentos(com_cartao)
    return codigo


def _exigir_destinatarios_para_producao(registro: AtaRegistrada) -> bool:
    if registro.destinatarios:
        print(f"🚀  Produção: {len(registro.destinatarios)} pessoa(s) vão receber a ata.")
        return True
    print(
        f"❌  A ata #{registro.id} não tem destinatários: não há para quem enviar em produção. "
        f"Defina com: python src/main.py {COMANDO_ATAS} destinatarios {registro.id} --para ...",
        file=sys.stderr,
    )
    return False


def _atas_aprovar(args: argparse.Namespace) -> int:
    if args.producao and not _exigir_destinatarios_para_producao(buscar_ata(args.id)):
        return 2
    registro = revisao.aprovar(args.id, args.por)
    print(f"✅  Ata #{registro.id} aprovada por {registro.revisada_por}.")
    return executar_acoes_da_aprovacao(registro, args.trello, args.producao)


def _atas_destinatarios(args: argparse.Namespace) -> int:
    registro = revisao.definir_destinatarios(args.id, args.para, args.por)
    print(f"📧  Ata #{registro.id}: {len(registro.destinatarios)} destinatário(s) gravado(s).")
    for email in registro.destinatarios:
        print(f"    • {email}")
    return 0


def _atas_reenviar(args: argparse.Namespace) -> int:
    registro = buscar_ata(args.id)
    if registro.status_revisao != REVISAO_APROVADA:
        print(f"❌  Só uma ata aprovada pode ter o e-mail reenviado (a #{registro.id} está "
              f"{registro.status_revisao}).", file=sys.stderr)
        return 2
    if args.producao and not _exigir_destinatarios_para_producao(registro):
        return 2
    try:
        arquivo_html = salvar_html(registro.ata, registro.arquivo_origem)
    except OSError as erro:
        print(f"❌  Não foi possível salvar o HTML da ata: {erro}", file=sys.stderr)
        return 1
    print(f"📄  HTML salvo em {arquivo_html}")
    por = (args.por or "").strip() or revisao.revisor_padrao()
    enviado = notificar_n8n(arquivo_html.name, registro.id, registro.ata, registro.destinatarios,
                            args.producao, origem="reenvio", por=por)
    return 0 if enviado else 1


def _atas_rejeitar(args: argparse.Namespace) -> int:
    resultado = revisao.rejeitar(args.id, args.motivo, args.por)
    print(f"🚫  Ata #{resultado.ata.id} rejeitada por {resultado.ata.revisada_por}.")
    print(f"    Motivo: {resultado.ata.motivo_rejeicao}")
    print(f"    Tarefas canceladas: {len(resultado.canceladas)}")
    if resultado.cartoes_arquivados:
        print(f"    Cartões arquivados no Trello: {resultado.cartoes_arquivados}")
    for aviso in resultado.avisos:
        print(f"⚠️  {aviso}", file=sys.stderr)
    return 0


def _atas_excluir(args: argparse.Namespace) -> int:
    resultado = privacidade.excluir_ata(args.id, confirmar=args.confirmar)
    if not resultado.aplicado:
        _titulo(f"🗑️  EXCLUSÃO DA ATA #{resultado.ata_id} — simulação (nada foi apagado)")
    else:
        _titulo(f"🗑️  ATA #{resultado.ata_id} EXCLUÍDA")
        print(f"💾  Backup do banco antes da exclusão: {resultado.backup}")
    verbo = "Apagadas" if resultado.aplicado else "Seriam apagadas"
    print(f"{verbo}: a ata #{resultado.ata_id} ({resultado.arquivo_origem}) e {resultado.tarefas} tarefa(s)")
    if resultado.cartoes:
        if resultado.aplicado:
            print(
                f"Cartões no Trello: {resultado.cartoes_arquivados} de "
                f"{len(resultado.cartoes)} arquivado(s)"
            )
        else:
            print(f"Cartões no Trello a arquivar: {len(resultado.cartoes)}")
    for rotulo, lista in (("HTMLs", resultado.htmls), ("Transcrição em cache", resultado.transcricoes)):
        if lista:
            print(f"{rotulo}: {', '.join(p.name for p in lista)}")
    for aviso in resultado.avisos:
        print(f"⚠️  {aviso}", file=sys.stderr)
    print()
    if not resultado.aplicado:
        print(
            f"Para excluir de verdade: python src/main.py {COMANDO_ATAS} excluir "
            f"{resultado.ata_id} --confirmar"
        )
        print()
        return 2
    print(
        "ℹ️  O backup acima ainda contém a ata; ele sai pelo limpar-dados quando passar do "
        f"prazo de retenção ({privacidade.VAR_RETENCAO_BACKUPS_DIAS}) e não estiver entre "
        f"os {privacidade.BACKUPS_SEMPRE_MANTIDOS} mais recentes."
    )
    print()
    return 0


def comando_atas(argumentos: list[str]) -> int:
    """`python src/main.py atas listar|ver|aprovar|destinatarios|reenviar|rejeitar|excluir ...`."""
    args = _criar_parser_atas().parse_args(argumentos)
    executar = {
        "listar": _atas_listar,
        "ver": _atas_ver,
        "aprovar": _atas_aprovar,
        "destinatarios": _atas_destinatarios,
        "reenviar": _atas_reenviar,
        "rejeitar": _atas_rejeitar,
        "excluir": _atas_excluir,
    }[args.comando]
    try:
        return executar(args)
    except (RevisaoError, TarefaError) as erro:
        print(f"❌  {erro}", file=sys.stderr)
        return 2
    except (sqlite3.Error, OSError) as erro:
        print(f"❌  Erro no banco: {erro}", file=sys.stderr)
        return 1


# ── Auditoria ─────────────────────────────────────────────────────────────


def _limite(texto: str) -> int:
    if not texto.isdigit() or int(texto) == 0:
        raise argparse.ArgumentTypeError(f"limite inválido: '{texto}' (use um número positivo)")
    return int(texto)


def _criar_parser_auditoria() -> argparse.ArgumentParser:
    parser = _ParserPt(
        prog=f"python src/main.py {COMANDO_AUDITORIA}",
        description=(
            "Consulta e verifica o log de auditoria (somente inclusão, com cadeia de "
            "hashes SHA-256). Ele nunca guarda conteúdo da ata, e-mails completos ou chaves."
        ),
        formatter_class=_FormatadorPt,
        add_help=False,
    )
    parser._positionals.title = "Comandos"
    parser._optionals.title = "Opções"
    _ajuda(parser)
    comandos = parser.add_subparsers(dest="comando", required=True, metavar="comando")

    listar = _subcomando(
        comandos, COMANDO_AUDITORIA, "listar", "lista os eventos mais recentes",
        "Lista os eventos da auditoria, dos mais recentes aos mais antigos.",
    )
    listar.add_argument("--evento", metavar="NOME", help="só eventos com este nome (ex: ata_aprovada)")
    listar.add_argument(
        "--limite", type=_limite, default=20, metavar="N", help="quantos eventos mostrar (padrão 20)"
    )
    _ajuda(listar)

    verificar = _subcomando(
        comandos, COMANDO_AUDITORIA, "verificar", "confere se a cadeia de hashes está íntegra",
        "Recalcula a cadeia de hashes e aponta o primeiro registro adulterado, se houver.",
    )
    _ajuda(verificar)
    return parser


def _auditoria_listar(args: argparse.Namespace) -> int:
    registros = auditoria.listar(evento=args.evento, limite=args.limite)
    filtro = f" — {args.evento}" if args.evento else ""
    _titulo(f"🧾  AUDITORIA ({len(registros)} mais recentes){filtro}")
    if not registros:
        print("Nenhum evento registrado.")
    for registro in registros:
        alvo = ""
        if registro.entidade:
            alvo = f"  {registro.entidade}"
            if registro.entidade_id is not None:
                alvo += f" #{registro.entidade_id}"
        print(f"#{registro.id}  {registro.criado_em}  {registro.evento}{alvo}")
        if registro.detalhes:
            print(f"    {json.dumps(registro.detalhes, ensure_ascii=False, sort_keys=True)}")
    print()
    return 0


def _auditoria_verificar(args: argparse.Namespace) -> int:
    resultado = auditoria.verificar()
    _titulo("🧾  AUDITORIA — verificação da cadeia")
    if resultado.integra:
        if resultado.total == 0:
            print("✅  Nenhum registro ainda: nada a verificar.")
        else:
            print(f"✅  Cadeia íntegra: {resultado.total} registro(s) conferido(s).")
            print(f"    Último hash: {resultado.ultimo_hash}")
            print("    Anote o último hash para comparar depois: ele muda a cada evento novo.")
        print()
        return 0
    print(
        f"❌  Cadeia adulterada a partir do registro #{resultado.primeira_invalida}: "
        f"{resultado.motivo}.",
        file=sys.stderr,
    )
    print()
    return 1


def comando_auditoria(argumentos: list[str]) -> int:
    """`python src/main.py auditoria listar|verificar ...`."""
    args = _criar_parser_auditoria().parse_args(argumentos)
    executar = _auditoria_listar if args.comando == "listar" else _auditoria_verificar
    try:
        return executar(args)
    except (sqlite3.Error, OSError) as erro:
        print(f"❌  Erro no banco: {erro}", file=sys.stderr)
        return 1



# ── Retenção: limpar-dados ────────────────────────────────────────────────


def _criar_parser_limpar() -> argparse.ArgumentParser:
    parser = _ParserPt(
        prog=f"python src/main.py {COMANDO_LIMPAR}",
        description=(
            "Expurga dados antigos: transcrições em cache e HTMLs com mais de "
            f"{privacidade.VAR_RETENCAO_DIAS} dias (padrão {privacidade.RETENCAO_PADRAO_DIAS}) "
            f"e backups com mais de {privacidade.VAR_RETENCAO_BACKUPS_DIAS} dias (padrão "
            f"{privacidade.RETENCAO_BACKUPS_PADRAO_DIAS}), mantendo sempre os "
            f"{privacidade.BACKUPS_SEMPRE_MANTIDOS} backups mais recentes. O banco principal "
            "nunca é apagado. Sem --aplicar, só mostra o que seria apagado."
        ),
        formatter_class=_FormatadorPt,
        add_help=False,
    )
    parser._optionals.title = "Opções"
    parser.add_argument("--aplicar", action="store_true", help="apaga de verdade")
    _ajuda(parser)
    return parser


def _tamanho(bytes_: int) -> str:
    for unidade in ("B", "KB", "MB", "GB"):
        if bytes_ < 1024 or unidade == "GB":
            return f"{bytes_:.0f} {unidade}" if unidade == "B" else f"{bytes_:.1f} {unidade}"
        bytes_ /= 1024
    return f"{bytes_} B"


_ROTULO_CATEGORIA = {
    privacidade.TRANSCRICOES: "Transcrições em cache (transcricoes/)",
    privacidade.HTMLS: "HTMLs das atas (output/)",
    privacidade.BACKUPS: "Backups do banco (data/backups/)",
}


def imprimir_relatorio_expurgo(relatorio: privacidade.RelatorioExpurgo) -> None:
    modo = "aplicado" if relatorio.aplicado else "simulação (nada foi apagado)"
    _titulo(f"🧽  LIMPAR DADOS — {modo}")
    config = relatorio.config
    print(
        f"Retenção: {config.dias} dia(s) para transcrições e HTMLs; {config.dias_backups} "
        f"dia(s) para backups (os {privacidade.BACKUPS_SEMPRE_MANTIDOS} mais recentes ficam sempre)."
    )
    lista = relatorio.apagados if relatorio.aplicado else relatorio.candidatos
    for categoria, rotulo in _ROTULO_CATEGORIA.items():
        arquivos = relatorio.da_categoria(categoria, lista)
        print()
        print(f"{rotulo}: {len(arquivos)}")
        for arquivo in arquivos:
            print(f"    • {arquivo.caminho.name}  ({arquivo.idade_dias} dias, {_tamanho(arquivo.tamanho)})")
    if relatorio.backups_protegidos:
        print()
        print(
            f"Backups antigos mantidos por estarem entre os {privacidade.BACKUPS_SEMPRE_MANTIDOS} "
            f"mais recentes: {len(relatorio.backups_protegidos)}"
        )
    print()
    if relatorio.aplicado:
        print(f"🗑️  {len(relatorio.apagados)} arquivo(s) apagado(s), {_tamanho(relatorio.bytes_liberados)} liberados.")
        for falha in relatorio.falhas:
            print(f"⚠️  Não foi possível apagar {falha}", file=sys.stderr)
    else:
        print(
            f"Seriam apagados {len(relatorio.candidatos)} arquivo(s), "
            f"{_tamanho(relatorio.bytes_candidatos)}."
        )
        if relatorio.candidatos:
            print(f"Para aplicar: python src/main.py {COMANDO_LIMPAR} --aplicar")
    print()


def comando_limpar_dados(argumentos: list[str]) -> int:
    """`python src/main.py limpar-dados [--aplicar]`."""
    args = _criar_parser_limpar().parse_args(argumentos)
    try:
        relatorio = privacidade.limpar_dados(aplicar=args.aplicar)
    except privacidade.PrivacidadeError as erro:
        print(f"❌  {erro}", file=sys.stderr)
        return 2
    except OSError as erro:
        print(f"❌  Não foi possível limpar os dados: {erro}", file=sys.stderr)
        return 1
    imprimir_relatorio_expurgo(relatorio)
    return 1 if relatorio.falhas else 0



# ── Interface web e modo demonstração ─────────────────────────────────────

APP_INTERFACE = _RAIZ / "src" / "interface" / "app.py"
ENDERECO_INTERFACE = "127.0.0.1"
# O config.toml limita o upload a 25 MB (demo de teste na nuvem); localmente,
# gravações de reunião inteiras passam de 300 MB.
UPLOAD_MAXIMO_LOCAL_MB = 1024


def _porta(texto: str) -> int:
    if not texto.isdigit() or not 1024 <= int(texto) <= 65535:
        raise argparse.ArgumentTypeError(f"porta inválida: '{texto}' (use 1024 a 65535)")
    return int(texto)


def _criar_parser_interface() -> argparse.ArgumentParser:
    parser = _ParserPt(
        prog=f"python src/main.py {COMANDO_INTERFACE}",
        description=(
            "Abre a interface web do AgenteHT no navegador (Streamlit), só em "
            f"{ENDERECO_INTERFACE} e sem telemetria. Com --demo, usa o banco de "
            "demonstração (dados fictícios) e bloqueia Gemini, Trello, n8n e e-mail."
        ),
        formatter_class=_FormatadorPt,
        add_help=False,
    )
    parser._optionals.title = "Opções"
    parser.add_argument("--demo", action="store_true", help="modo demonstração (dados fictícios)")
    parser.add_argument("--porta", type=_porta, default=8501, metavar="N", help="porta local (padrão 8501)")
    _ajuda(parser)
    return parser


def comando_interface(argumentos: list[str]) -> int:
    """`python src/main.py interface [--demo] [--porta N]`."""
    args = _criar_parser_interface().parse_args(argumentos)
    ambiente = os.environ.copy()
    if args.demo:
        ambiente[demo.VAR_DEMO] = "1"
        banco = demo.caminho_banco()
        if not banco.is_file():
            print(f"🧪  Gerando o banco de demonstração em {banco}...")
            demo.gerar(banco)
    comando = [
        sys.executable, "-m", "streamlit", "run", str(APP_INTERFACE),
        "--server.address", ENDERECO_INTERFACE,
        "--server.port", str(args.porta),
        "--browser.serverAddress", ENDERECO_INTERFACE,
        "--browser.gatherUsageStats", "false",
        "--server.maxUploadSize", str(UPLOAD_MAXIMO_LOCAL_MB),
    ]
    modo = " (modo demonstração)" if args.demo else ""
    print(f"🌐  Abrindo a interface{modo} em http://{ENDERECO_INTERFACE}:{args.porta} (Ctrl+C encerra).")
    try:
        return subprocess.call(comando, cwd=_RAIZ, env=ambiente)
    except KeyboardInterrupt:
        return 0


def _criar_parser_demo() -> argparse.ArgumentParser:
    parser = _ParserPt(
        prog=f"python src/main.py {COMANDO_DEMO}",
        description=(
            "(Re)gera o banco de demonstração com dados 100% fictícios: atas aprovadas, "
            "rascunhos e uma rejeitada, tarefas em todos os status, cartões de exemplo e "
            "auditoria real. Nunca toca no banco real."
        ),
        formatter_class=_FormatadorPt,
        add_help=False,
    )
    parser._optionals.title = "Opções"
    parser.add_argument("--caminho", type=Path, metavar="ARQUIVO",
                        help=f"onde gravar (padrão: {demo.caminho_banco().relative_to(_RAIZ) if demo.caminho_banco().is_relative_to(_RAIZ) else demo.caminho_banco()})")
    _ajuda(parser)
    return parser


def comando_demo(argumentos: list[str]) -> int:
    """`python src/main.py demo [--caminho ARQUIVO]`."""
    args = _criar_parser_demo().parse_args(argumentos)
    try:
        resumo = demo.gerar(args.caminho)
    except (ValueError, OSError, sqlite3.Error) as erro:
        print(f"❌  Não foi possível gerar a demonstração: {erro}", file=sys.stderr)
        return 1
    _titulo("🧪  BANCO DE DEMONSTRAÇÃO (dados fictícios)")
    print(f"Arquivo: {resumo.caminho}")
    print("Atas:    " + ", ".join(f"{n} {s}" for s, n in sorted(resumo.atas.items())))
    print("Tarefas: " + ", ".join(f"{n} {s}" for s, n in sorted(resumo.tarefas.items()))
          + f" ({resumo.vencidas} vencidas, {resumo.cartoes} com cartão de exemplo)")
    integra = "íntegra" if resumo.auditoria_integra else "ADULTERADA"
    print(f"Auditoria: {resumo.eventos_auditoria} evento(s), cadeia {integra}")
    print()
    print(f"Abra com: python src/main.py {COMANDO_INTERFACE} --demo")
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
