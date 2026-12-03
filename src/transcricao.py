"""Transcrição da gravação de uma reunião (vídeo ou áudio) com o Gemini.

De um vídeo, só o áudio é enviado: o ffmpeg (pacote imageio-ffmpeg) extrai
um mp3 mono leve numa pasta temporária, porque vídeo consome muito mais cota
do Gemini que áudio. O envio usa o SDK google-genai e a Files API, e não o
endpoint compatível com a OpenAI do resto do projeto: lá o áudio só entra
embutido em base64 na própria requisição, limitada a cerca de 20 MB, o que
não comporta uma reunião longa. A lista de modelos, o retry e a troca de
modelo são os mesmos de src/agent.py.

A transcrição sai no formato "Nome: fala", uma fala por linha, que é o que
o guardrail de entrada valida, e fica salva em transcricoes/ para a mesma
gravação não gastar cota duas vezes.
"""

import contextlib
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

import ambiente
import httpx
from nomes import nome_seguro
import imageio_ffmpeg
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from agent import (
    MAX_TENTATIVAS,
    AgenteError,
    carregar_api_key,
    espera_para_repetir,
    tentar_modelos,
)

EXTENSOES_VIDEO = {".mp4", ".mov", ".mkv", ".webm"}
# Áudio vai direto ao Gemini, com o tipo declarado no envio.
_MIME_AUDIO = {
    ".mp3": "audio/mp3",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
}
EXTENSOES_AUDIO = set(_MIME_AUDIO)

_RAIZ = Path(__file__).resolve().parent.parent
PASTA_TRANSCRICOES = _RAIZ / "transcricoes"

# Espera pelo processamento do arquivo enviado, antes de poder usá-lo.
INTERVALO_PROCESSAMENTO_S = 2
MAX_ESPERA_PROCESSAMENTO_S = 300

PROMPT_TRANSCRICAO = """\
Transcreva a gravação desta reunião.

Regras:
- Escreva uma fala por linha, no formato "Nome: fala", sem horários, sem
  títulos, sem comentários e sem marcação Markdown.
- Use o nome da pessoa quando ele for dito na conversa (por ela mesma ou por
  outro participante). Quando o nome não for dito, use "Participante 1",
  "Participante 2" e assim por diante.
- A mesma pessoa leva sempre o mesmo rótulo, do começo ao fim. Se o nome de
  alguém só aparecer mais tarde, use o nome em todas as falas dessa pessoa.
- Transcreva fielmente, no idioma em que foi falado. Não resuma, não
  reescreva, não corrija o conteúdo e não invente falas.
- Trechos que não der para entender viram "[inaudível]".
- Devolva somente a transcrição.
"""


def eh_video(caminho: Path) -> bool:
    return Path(caminho).suffix.lower() in EXTENSOES_VIDEO


def eh_audio(caminho: Path) -> bool:
    return Path(caminho).suffix.lower() in EXTENSOES_AUDIO


def _validar_formato(caminho: Path) -> None:
    if eh_video(caminho) or eh_audio(caminho):
        return
    raise AgenteError(
        f'Formato não suportado: "{caminho.name}".\n'
        "   Use uma transcrição em .txt, uma transcrição do Teams (.docx, .vtt), "
        f"um vídeo ({', '.join(sorted(EXTENSOES_VIDEO))}) "
        f"ou um áudio ({', '.join(sorted(EXTENSOES_AUDIO))})."
    )


def _apagar_temporario(caminho_audio: Path) -> None:
    """Apaga o áudio extraído e a pasta temporária dele, sem nunca falhar."""
    with contextlib.suppress(OSError):
        caminho_audio.unlink(missing_ok=True)
    with contextlib.suppress(OSError):
        caminho_audio.parent.rmdir()


def extrair_audio(caminho_video: Path) -> Path:
    """Extrai o áudio do vídeo para um mp3 leve numa pasta temporária.

    Mono, 16 kHz e 32 kbps bastam para voz. Quem chama apaga o arquivo.
    """
    caminho_video = Path(caminho_video)
    # Nome ASCII no temporário: ele é o arquivo que sobe para a Files API.
    caminho_audio = Path(tempfile.mkdtemp(prefix="agenteht_")) / f"{nome_seguro(caminho_video.stem)}.mp3"
    try:
        comando = [
            imageio_ffmpeg.get_ffmpeg_exe(),
            "-nostdin", "-y",
            "-i", str(caminho_video),
            "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k",
            str(caminho_audio),
        ]
        subprocess.run(comando, check=True, capture_output=True)
    except (subprocess.CalledProcessError, OSError, RuntimeError) as erro:
        _apagar_temporario(caminho_audio)
        saida = getattr(erro, "stderr", None) or b""
        linhas = saida.decode("utf-8", errors="replace").strip().splitlines()
        if any("does not contain any stream" in linha for linha in linhas):
            detalhe = "o vídeo não tem trilha de áudio."
        else:
            detalhe = linhas[-1] if linhas else str(erro)
        raise AgenteError(
            f"Não foi possível extrair o áudio de {caminho_video.name}: {detalhe}"
        ) from erro
    return caminho_audio


def _com_retry[T](chamada: Callable[[], T]) -> T:
    """Repete a chamada nos erros transitórios, com a mesma política do agente."""
    for tentativa in range(1, MAX_TENTATIVAS + 1):
        try:
            return chamada()
        except genai_errors.APIError as erro:
            if tentativa == MAX_TENTATIVAS:
                raise
            espera = espera_para_repetir(erro, erro.code, tentativa)
            if espera is None:
                raise
            time.sleep(espera)


def _subir(cliente: genai.Client, caminho_audio: Path, mime: str) -> types.File:
    """Um envio: o arquivo vai ABERTO (não o caminho), porque com um caminho o
    SDK põe o nome no cabeçalho X-Goog-Upload-File-Name, que só aceita ASCII:
    "reunião.mp3" dava UnicodeEncodeError. O nome exibido no Gemini é ASCII."""
    nome = f"{nome_seguro(caminho_audio.stem)}{caminho_audio.suffix.lower()}"
    with open(caminho_audio, "rb") as arquivo:
        return cliente.files.upload(
            file=arquivo, config=types.UploadFileConfig(mime_type=mime, display_name=nome)
        )


def _enviar(cliente: genai.Client, caminho_audio: Path) -> types.File:
    """Envia o áudio pela Files API e espera ele ficar pronto para uso."""
    mime = _MIME_AUDIO[caminho_audio.suffix.lower()]
    enviado = _com_retry(lambda: _subir(cliente, caminho_audio, mime))
    limite = time.monotonic() + MAX_ESPERA_PROCESSAMENTO_S
    while enviado.state == types.FileState.PROCESSING and time.monotonic() < limite:
        time.sleep(INTERVALO_PROCESSAMENTO_S)
        enviado = _com_retry(lambda: cliente.files.get(name=enviado.name))
    if enviado.state in (types.FileState.PROCESSING, types.FileState.FAILED):
        _apagar_enviado(cliente, enviado)
        raise AgenteError(f"O Gemini não conseguiu processar o áudio de {caminho_audio.name}.")
    return enviado


def _apagar_enviado(cliente: genai.Client, enviado: types.File) -> None:
    """Remove o áudio dos servidores do Gemini (senão ele fica lá por 48 horas)."""
    with contextlib.suppress(Exception):
        cliente.files.delete(name=enviado.name)


def _gerar(cliente: genai.Client, modelo: str, enviado: types.File) -> str:
    """Pede a transcrição a um modelo; erros da API sobem para a troca de modelo."""
    resposta = _com_retry(
        lambda: cliente.models.generate_content(
            model=modelo, contents=[enviado, PROMPT_TRANSCRICAO]
        )
    )
    candidatos = resposta.candidates or []
    motivo = candidatos[0].finish_reason if candidatos else None
    texto = (resposta.text or "").strip()
    if not texto:
        raise AgenteError(
            f"O Gemini ({modelo}) não devolveu nenhuma transcrição"
            + (f" (motivo: {motivo.name})." if motivo else ".")
        )
    if motivo == types.FinishReason.MAX_TOKENS:
        print(
            "⚠️  A transcrição atingiu o limite de tamanho da resposta do modelo "
            "e pode estar cortada no final.",
            file=sys.stderr,
            flush=True,
        )
    return texto


def _transcrever_audio(caminho_audio: Path) -> str:
    cliente = genai.Client(api_key=carregar_api_key())
    print("📝  Transcrevendo...", flush=True)
    try:
        enviado = _enviar(cliente, caminho_audio)
        try:
            return tentar_modelos(
                lambda modelo: _gerar(cliente, modelo, enviado),
                tarefa="transcrever a gravação",
            )
        finally:
            _apagar_enviado(cliente, enviado)
    except genai_errors.APIError as erro:
        raise AgenteError(f"Falha na chamada à API do Gemini: {erro}") from erro
    except httpx.HTTPError as erro:
        raise AgenteError(f"Não foi possível conectar à API do Gemini: {erro}") from erro


def transcrever(caminho_arquivo: Path) -> str:
    """Transcreve um vídeo ou áudio de reunião no formato "Nome: fala".

    Vídeo passa antes por `extrair_audio`; o áudio temporário é apagado no
    final, mesmo se a transcrição falhar.
    """
    ambiente.exigir_fora_da_demo("Transcrição com o Gemini")
    caminho = Path(caminho_arquivo)
    _validar_formato(caminho)
    if not eh_video(caminho):
        return _transcrever_audio(caminho)

    print("🎙️  Extraindo áudio...", flush=True)
    caminho_audio = extrair_audio(caminho)
    try:
        return _transcrever_audio(caminho_audio)
    finally:
        _apagar_temporario(caminho_audio)


def obter_transcricao(
    caminho_arquivo: Path, retranscrever: bool = False, pasta: Path = PASTA_TRANSCRICOES
) -> str:
    """Transcrição da gravação: a salva em `pasta`, se existir, ou uma nova.

    Reutilizar a transcrição salva economiza cota; `retranscrever=True`
    ignora o arquivo salvo e o substitui.
    """
    caminho = Path(caminho_arquivo)
    _validar_formato(caminho)
    salva = pasta / f"{caminho.stem}.txt"

    if salva.is_file() and not retranscrever:
        print(
            f"♻️  Usando a transcrição já salva em {salva} "
            "(--retranscrever gera uma nova).",
            flush=True,
        )
        return salva.read_text(encoding="utf-8")

    texto = transcrever(caminho)

    # A transcrição já custou cota; falha ao gravar não deve descartá-la.
    try:
        pasta.mkdir(parents=True, exist_ok=True)
        salva.write_text(texto + "\n", encoding="utf-8")
    except OSError as erro:
        print(f"⚠️  Não foi possível salvar a transcrição: {erro}", file=sys.stderr)
    else:
        print(f"💾  Transcrição salva em {salva}", flush=True)
    return texto
