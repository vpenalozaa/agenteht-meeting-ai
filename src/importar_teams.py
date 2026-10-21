"""Importação de transcrições exportadas do Microsoft Teams (.vtt e .docx).

Sem acesso de administrador ao Microsoft 365, a transcrição chega pelo
download que o próprio Teams oferece ao organizador da reunião, em WebVTT ou
em Word. Os dois viram o formato "Nome: fala", uma fala por linha, que é o
que o guardrail de entrada valida e o resto do pipeline usa:

- .vtt: cada bloco tem um identificador opcional, uma linha de horário
  ("00:00:03.120 --> 00:00:07.450") e o texto com o falante na tag de voz
  (<v Nome>fala</v>). Horários, identificadores e tags são descartados.
- .docx: o Teams põe o nome do falante e o horário numa linha e a fala nas
  seguintes. A leitura é tolerante: aceita o horário antes ou depois do
  nome, o formato antigo (linha "início --> fim", nome sozinho e fala) e
  linhas já no formato "Nome: fala". O cabeçalho antes do primeiro falante
  (título, data, duração) e os avisos de início e fim da transcrição são
  ignorados.

O nome do falante é normalizado para o guardrail reconhecê-lo: marcações
entre parênteses ou colchetes ("(EXT)", "(Guest)") saem, " - " vira espaço
("Suporte - Ana Souza - (EXT)" vira "Suporte Ana Souza") e o formato do
diretório da empresa ("Souza Lima, Maria Eduarda") vira "Maria Eduarda Souza
Lima". Variações de espaço e caixa do mesmo nome ganham um rótulo só.

No .vtt as falas são ordenadas pelo horário de início, porque o Teams grava
alguns blocos fora de ordem quando as falas se sobrepõem. Falas consecutivas
do mesmo falante viram uma linha só. O texto convertido fica salvo em
transcricoes/, como a transcrição das gravações.
"""

import html
import re
import sys
import zipfile
from pathlib import Path

import docx
from docx.opc.exceptions import PackageNotFoundError

from agent import AgenteError
from database import normalizar
from guardrails import PARTICULAS_NOME

EXTENSOES_TEAMS = {".vtt", ".docx"}

_RAIZ = Path(__file__).resolve().parent.parent
PASTA_TRANSCRICOES = _RAIZ / "transcricoes"

# Horário solto: "0:03", "00:01:05", "00:00:03.120", "[0:03]".
_HORARIO = r"\[?\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d+)?\]?"
_SO_HORARIO = re.compile(rf"^{_HORARIO}$")
# Linha de horário de bloco do WebVTT (também aparece no .docx antigo).
_INTERVALO = re.compile(r"-->")
# Início do bloco: "00:00:08.432 -->" ou "00:08.432 -->" (horas opcionais).
_INICIO = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})(?:[.,](\d+))?\s*-->")

# Tag de voz do WebVTT, com classe opcional: <v Nome> ou <v.loud Nome>.
_VOZ = re.compile(r"<v(?:\.[\w.-]+)*\s+([^>]+)>(.*?)(?:</v>|(?=<v[\s.])|$)", re.DOTALL)
_TAG = re.compile(r"<[^>]*>")

# Nome do falante sem dígitos nem pontuação de frase, com o horário depois
# ("Ana Souza   0:03") ou antes ("0:03 Ana Souza"). A vírgula só vale no
# formato "Sobrenome, Nome" (veja `normalizar_nome`), então uma fala como
# "Fechado, às 14:00" não vira cabeçalho.
_NOME = r"(?P<nome>[^\W\d_][^\d:;!?]*?)"
_CABECALHO_FALANTE = (
    re.compile(rf"^{_NOME}\s+{_HORARIO}$"),
    re.compile(rf"^{_HORARIO}\s+{_NOME}$"),
)
# Linha que já vem como "Nome: fala", com o mesmo nome do guardrail de
# entrada: até 8 palavras e papel opcional entre parênteses. Só vale em
# arquivos sem o layout do Teams, senão "O prazo é: sexta" viraria falante.
_FALA_PRONTA = re.compile(
    r"^(?P<nome>[^\W\d_][\w.'’-]*(?:\s+[\w.'’-]+){0,7}(?:\s*\([^)]{1,40}\))?)"
    r"\s*:\s*(?P<fala>\S.*)$"
)

# Nome da conta no formato do diretório da empresa: "Souza Lima, Maria Eduarda".
_SOBRENOME_NOME = re.compile(r"^(?P<sobrenome>[^,]+?)\s*,\s*(?P<nome>[^,]+?)$")
# Marcação que o Teams põe no nome: "(EXT)", "(Guest)", "[Convidado]".
_MARCACAO = re.compile(r"\([^)]*\)|\[[^\]]*\]")
# Hífen solto entre partes do nome ("Suporte - Ana Souza - (EXT)"). O hífen
# de nome composto ("Ana-Clara") fica.
_SEPARADOR = re.compile(r"(?:^|\s)[-–—]+(?=\s|$)")

# Avisos que o Teams insere na transcrição e que não são falas.
_AVISO = re.compile(
    r"\b(started|stopped) transcription\b|"
    r"\b(iniciou|parou|interrompeu) a transcri[cç][aã]o\b",
    re.IGNORECASE,
)


def eh_transcricao_teams(caminho: Path) -> bool:
    return Path(caminho).suffix.lower() in EXTENSOES_TEAMS


def _so_nome_proprio(texto: str) -> bool:
    """True se cada palavra começa com maiúscula ou é partícula ("de", "da")."""
    palavras = texto.split()
    return bool(palavras) and all(
        p[0].isupper() or p.casefold() in PARTICULAS_NOME for p in palavras
    )


def normalizar_nome(nome: str) -> str:
    """Limpa o nome do falante para o formato que o guardrail reconhece.

    Tira marcações entre parênteses ou colchetes ("(EXT)", "(Guest)"), troca
    " - " por espaço, junta os espaços e troca "Sobrenome, Nome" por "Nome
    Sobrenome": "Suporte - Ana Souza - (EXT)" vira "Suporte Ana Souza" e
    "Souza Lima, Maria Eduarda" vira "Maria Eduarda Souza Lima". Com vírgula
    fora desse formato, a vírgula fica como veio.
    """
    nome = _SEPARADOR.sub(" ", _MARCACAO.sub(" ", nome))
    nome = " ".join(nome.split())
    partes = _SOBRENOME_NOME.match(nome)
    if (
        partes
        and _so_nome_proprio(partes.group("sobrenome"))
        and _so_nome_proprio(partes.group("nome"))
    ):
        return f"{partes.group('nome')} {partes.group('sobrenome')}"
    return nome


def _limpar(texto: str) -> str:
    """Tira tags e entidades HTML e junta os espaços."""
    return " ".join(html.unescape(_TAG.sub("", texto)).split())


def _segundos(linha: str) -> float | None:
    """Horário de início da linha "início --> fim", em segundos."""
    horario = _INICIO.search(linha)
    if not horario:
        return None
    horas, minutos, segundos, fracao = horario.groups()
    return int(horas or 0) * 3600 + int(minutos) * 60 + int(segundos) + float(f"0.{fracao or 0}")


def _falas_do_vtt(conteudo: str) -> list[tuple[str, str]]:
    """Falas do .vtt em ordem de início; empates mantêm a ordem do arquivo."""
    falas: list[tuple[float, str, str]] = []
    falante_anterior = None
    inicio_anterior = 0.0
    tem_voz = bool(_VOZ.search(conteudo))
    for bloco in re.split(r"\n\s*\n", conteudo.replace("\r\n", "\n").replace("\r", "\n")):
        linhas = bloco.strip().split("\n")
        # Só blocos com linha de horário são falas; o resto é cabeçalho
        # (WEBVTT), comentário (NOTE), STYLE ou REGION.
        inicio = next((i for i, linha in enumerate(linhas) if _INTERVALO.search(linha)), None)
        if inicio is None:
            continue
        texto = "\n".join(linhas[inicio + 1:])
        segundos = _segundos(linhas[inicio])
        inicio_anterior = inicio_anterior if segundos is None else segundos

        vozes = _VOZ.findall(texto)
        if vozes:
            for nome, fala in vozes:
                falante_anterior = _limpar(nome)
                falas.append((inicio_anterior, falante_anterior, _limpar(fala)))
            continue

        # Bloco sem tag de voz: "Nome: fala" ou continuação do falante anterior.
        texto = _limpar(texto)
        pronta = None if tem_voz else _FALA_PRONTA.match(texto)
        if pronta:
            falante_anterior = pronta.group("nome").strip()
            falas.append((inicio_anterior, falante_anterior, pronta.group("fala")))
        elif falante_anterior:
            falas.append((inicio_anterior, falante_anterior, texto))
    # sort é estável: blocos com o mesmo início ficam na ordem do arquivo.
    falas.sort(key=lambda fala: fala[0])
    return [(nome, fala) for _, nome, fala in falas]


def _linhas_do_docx(caminho: Path) -> list[str]:
    try:
        documento = docx.Document(str(caminho))
    except (PackageNotFoundError, zipfile.BadZipFile, KeyError, ValueError) as erro:
        raise AgenteError(
            f"Não foi possível abrir {caminho.name} como documento do Word: {erro}"
        ) from erro
    # Quebras de linha dentro de um parágrafo (Shift+Enter) chegam como "\n".
    return [
        linha
        for paragrafo in documento.paragraphs
        for linha in paragrafo.text.split("\n")
    ]


def _cabecalho_falante(linha: str) -> re.Match | None:
    for padrao in _CABECALHO_FALANTE:
        cabecalho = padrao.match(linha)
        # Vírgula que sobra depois de normalizar não é "Sobrenome, Nome".
        if cabecalho and "," not in normalizar_nome(cabecalho.group("nome")):
            return cabecalho
    return None


def _falas_do_docx(linhas: list[str]) -> list[tuple[str, str]]:
    linhas = [" ".join(linha.split()) for linha in linhas]
    # Com o layout do Teams, "Nome: fala" não é procurado: "O prazo é: sexta"
    # é fala, e um título como "Reunião: portal" não vira falante.
    layout_teams = any(_INTERVALO.search(linha) or _cabecalho_falante(linha) for linha in linhas)
    falas = []
    falante = None
    nome_na_proxima = False  # formato antigo: o nome vem logo após "início --> fim"
    for linha in linhas:
        if not linha or _AVISO.search(linha):
            continue
        if _INTERVALO.search(linha):
            nome_na_proxima = True
            continue
        if _SO_HORARIO.match(linha):
            continue
        if nome_na_proxima:
            falante, nome_na_proxima = linha, False
            continue

        cabecalho = _cabecalho_falante(linha)
        if cabecalho:
            falante = cabecalho.group("nome").strip()
            continue
        pronta = None if layout_teams else _FALA_PRONTA.match(linha)
        if pronta:
            falante = pronta.group("nome").strip()
            falas.append((falante, pronta.group("fala")))
        elif falante:
            falas.append((falante, linha))
        # Antes do primeiro falante: título, data, duração. Ignorado.
    return falas


def juntar_falas(falas: list[tuple[str, str]]) -> str:
    """Texto "Nome: fala" com as falas consecutivas do mesmo falante unidas.

    O mesmo nome com outra caixa ou acentuação ("Ana souza", "Ana Souza")
    usa o rótulo da primeira fala dessa pessoa.
    """
    rotulos: dict[str, str] = {}
    unidas: list[list[str]] = []
    for nome, fala in falas:
        nome, fala = normalizar_nome(nome), " ".join(fala.split())
        if not nome or not fala:
            continue
        nome = rotulos.setdefault(normalizar(nome), nome)
        if unidas and unidas[-1][0] == nome:
            unidas[-1][1] += f" {fala}"
        else:
            unidas.append([nome, fala])
    return "\n".join(f"{nome}: {fala}" for nome, fala in unidas)


def converter(caminho_arquivo: Path) -> str:
    """Converte a transcrição do Teams (.vtt ou .docx) para "Nome: fala"."""
    caminho = Path(caminho_arquivo)
    extensao = caminho.suffix.lower()
    if extensao == ".vtt":
        try:
            # utf-8-sig: o Teams costuma gravar o .vtt com BOM.
            falas = _falas_do_vtt(caminho.read_text(encoding="utf-8-sig"))
        except UnicodeDecodeError as erro:
            raise AgenteError(f"Não foi possível ler {caminho.name} como UTF-8.") from erro
    elif extensao == ".docx":
        falas = _falas_do_docx(_linhas_do_docx(caminho))
    else:
        raise AgenteError(
            f'Formato não suportado: "{caminho.name}". '
            f"Use uma transcrição do Teams ({', '.join(sorted(EXTENSOES_TEAMS))})."
        )

    texto = juntar_falas(falas)
    if not texto:
        raise AgenteError(
            f"Nenhuma fala encontrada em {caminho.name}.\n"
            "   O arquivo está vazio ou não está no formato de transcrição do Teams "
            "(nome do falante e fala)."
        )
    return texto


def importar_transcricao(caminho_arquivo: Path, pasta: Path = PASTA_TRANSCRICOES) -> str:
    """Converte a transcrição do Teams e salva em <pasta>/<nome>.txt.

    A conversão é local e não gasta cota, então é refeita a cada execução.
    """
    caminho = Path(caminho_arquivo)
    texto = converter(caminho)
    salva = pasta / f"{caminho.stem}.txt"
    try:
        pasta.mkdir(parents=True, exist_ok=True)
        salva.write_text(texto + "\n", encoding="utf-8")
    except OSError as erro:
        print(f"⚠️  Não foi possível salvar a transcrição convertida: {erro}", file=sys.stderr)
    else:
        print(f"💾  Transcrição do Teams convertida e salva em {salva}", flush=True)
    return texto
