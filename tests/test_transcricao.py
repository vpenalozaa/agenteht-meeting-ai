"""Testes da transcrição de gravações, sem API real e sem ffmpeg real.

A simulação substitui só o cliente do google-genai e o ffmpeg: a escolha do
caminho (vídeo ou áudio), o retry, a troca de modelo, a limpeza do áudio
temporário e o reaproveitamento da transcrição salva rodam de verdade.
"""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from google.genai import errors as genai_errors
from google.genai import types

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import agent  # noqa: E402
import main  # noqa: E402
import transcricao  # noqa: E402
from models import Ata  # noqa: E402

TEXTO = "Ana: vamos fechar o escopo da release.\nParticipante 1: fechado, eu aviso o time."
ATA = Ata(tipo_reuniao="Alinhamento semanal", resumo="Escopo da release 2.4 fechado.")

COTA_DIARIA = "cota_diaria"
SOBRECARGA = "sobrecarga"
REQUISICAO_INVALIDA = "requisicao_invalida"


def _erro(tipo: str) -> genai_errors.APIError:
    """Erros no formato que o google-genai levanta."""
    if tipo == COTA_DIARIA:
        quota_id = "GenerateRequestsPerDayPerProjectPerModel-FreeTier"
        corpo = {
            "error": {
                "code": 429,
                "status": "RESOURCE_EXHAUSTED",
                "details": [{"violations": [{"quotaId": quota_id}]}],
            }
        }
        return genai_errors.ClientError(429, corpo)
    if tipo == SOBRECARGA:
        return genai_errors.ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE"}})
    return genai_errors.ClientError(400, {"error": {"code": 400, "status": "INVALID_ARGUMENT"}})


class _Gemini:
    """API do Gemini simulada: a Files API e o `generate_content`.

    Cada modelo responde, em ordem, os erros do `roteiro`; sem roteiro,
    devolve a transcrição.
    """

    def __init__(self):
        self.files = self
        self.models = self
        self.roteiro: dict[str, list[str]] = {}
        self.chamadas: list[str] = []  # modelo de cada chamada (retry conta)
        self.enviados: list[tuple[Path, str]] = []  # (arquivo, mime) de cada upload
        self.apagados: list[str] = []
        self.audios_extraidos: list[Path] = []

    def upload(self, *, file, config):
        # O envio passa o arquivo ABERTO (com um caminho, o SDK põe o nome no
        # cabeçalho HTTP, que só aceita ASCII); aqui registra de onde ele veio.
        assert not isinstance(file, (str, Path)) and file.readable() and not file.closed
        assert Path(file.name).is_file() and config.display_name.isascii()
        self.enviados.append((Path(file.name), config.mime_type))
        return types.File(name="files/gravacao", state=types.FileState.ACTIVE)

    def delete(self, *, name):
        self.apagados.append(name)

    def generate_content(self, *, model, contents):
        self.chamadas.append(model)
        passos = self.roteiro.get(model, [])
        if passos:
            raise _erro(passos.pop(0))
        candidato = SimpleNamespace(finish_reason=types.FinishReason.STOP)
        return SimpleNamespace(text=TEXTO, candidates=[candidato])


@pytest.fixture
def gemini(tmp_path, monkeypatch):
    """Gemini e ffmpeg simulados; a extração cria um mp3 falso em tmp_path."""
    gemini = _Gemini()

    def extrair_audio(caminho_video):
        pasta = tmp_path / f"temporario_{len(gemini.audios_extraidos)}"
        pasta.mkdir()
        caminho_audio = pasta / f"{Path(caminho_video).stem}.mp3"
        caminho_audio.write_bytes(b"audio extraido")
        gemini.audios_extraidos.append(caminho_audio)
        return caminho_audio

    monkeypatch.setattr(transcricao.genai, "Client", lambda api_key: gemini)
    monkeypatch.setattr(transcricao, "carregar_api_key", lambda: "chave-de-teste")
    monkeypatch.setattr(transcricao, "extrair_audio", extrair_audio)
    monkeypatch.setattr(agent, "ESPERA_INICIAL_S", 0)  # retries sem espera real
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    return gemini


def _gravacao(pasta: Path, nome: str) -> Path:
    caminho = pasta / nome
    caminho.write_bytes(b"gravacao")
    return caminho


# --- Tipo de arquivo ---------------------------------------------------------


@pytest.mark.parametrize("nome", ["r.mp4", "r.mov", "r.mkv", "r.webm", "R.MP4"])
def test_extensoes_de_video(nome):
    assert transcricao.eh_video(Path(nome))
    assert not transcricao.eh_audio(Path(nome))


@pytest.mark.parametrize("nome", ["r.mp3", "r.wav", "r.m4a", "r.ogg", "R.WAV"])
def test_extensoes_de_audio(nome):
    assert transcricao.eh_audio(Path(nome))
    assert not transcricao.eh_video(Path(nome))


def test_video_tem_o_audio_extraido_antes_do_envio(gemini, tmp_path):
    video = _gravacao(tmp_path, "reuniao.mp4")

    assert transcricao.transcrever(video) == TEXTO

    assert gemini.enviados == [(gemini.audios_extraidos[0], "audio/mp3")]


def test_audio_vai_direto_sem_extracao(gemini, tmp_path):
    audio = _gravacao(tmp_path, "reuniao.m4a")

    assert transcricao.transcrever(audio) == TEXTO

    assert gemini.audios_extraidos == []
    assert gemini.enviados == [(audio, "audio/mp4")]
    assert audio.is_file()  # o original do usuário nunca é apagado


@pytest.mark.parametrize("nome", ["reuniao.pdf", "reuniao.avi", "reuniao"])
@pytest.mark.parametrize("funcao", [transcricao.transcrever, transcricao.obter_transcricao])
def test_extensao_nao_suportada_e_recusada_com_mensagem_clara(gemini, tmp_path, funcao, nome):
    arquivo = _gravacao(tmp_path, nome)

    with pytest.raises(agent.AgenteError) as excecao:
        funcao(arquivo)

    mensagem = str(excecao.value)
    assert f'Formato não suportado: "{nome}"' in mensagem
    assert all(ext in mensagem for ext in (".txt", ".vtt", ".docx"))
    assert all(ext in mensagem for ext in (".mp4", ".mov", ".mkv", ".webm"))
    assert all(ext in mensagem for ext in (".mp3", ".wav", ".m4a", ".ogg"))
    assert gemini.enviados == [] and gemini.audios_extraidos == []


# --- Áudio temporário --------------------------------------------------------


def test_audio_temporario_e_apagado_depois_da_transcricao(gemini, tmp_path):
    transcricao.transcrever(_gravacao(tmp_path, "reuniao.mp4"))

    (audio,) = gemini.audios_extraidos
    assert not audio.exists()
    assert not audio.parent.exists()
    assert gemini.apagados == ["files/gravacao"]  # e a cópia enviada ao Gemini também


def test_audio_temporario_e_apagado_mesmo_se_a_transcricao_falhar(gemini, tmp_path):
    gemini.roteiro[agent.MODELO_PADRAO] = [REQUISICAO_INVALIDA]

    with pytest.raises(agent.AgenteError, match="Falha na chamada à API do Gemini"):
        transcricao.transcrever(_gravacao(tmp_path, "reuniao.mp4"))

    (audio,) = gemini.audios_extraidos
    assert not audio.exists()
    assert not audio.parent.exists()
    assert gemini.apagados == ["files/gravacao"]


def test_audio_temporario_e_apagado_se_o_envio_falhar(gemini, tmp_path, monkeypatch):
    def upload(*, file, config):
        raise _erro(REQUISICAO_INVALIDA)

    monkeypatch.setattr(gemini, "upload", upload)

    with pytest.raises(agent.AgenteError):
        transcricao.transcrever(_gravacao(tmp_path, "reuniao.mp4"))

    assert not gemini.audios_extraidos[0].exists()


# --- ffmpeg ------------------------------------------------------------------


@pytest.fixture
def ffmpeg(tmp_path, monkeypatch):
    """ffmpeg simulado: guarda os comandos e a pasta temporária usada."""
    pasta = tmp_path / "agenteht_tmp"
    estado = SimpleNamespace(comandos=[], pasta=pasta, falha=None)

    def mkdtemp(prefix):
        pasta.mkdir()
        return str(pasta)

    def run(comando, **kwargs):
        estado.comandos.append(comando)
        if estado.falha:
            raise estado.falha
        Path(comando[-1]).write_bytes(b"mp3")

    monkeypatch.setattr(transcricao.tempfile, "mkdtemp", mkdtemp)
    monkeypatch.setattr(transcricao.imageio_ffmpeg, "get_ffmpeg_exe", lambda: "ffmpeg-falso")
    monkeypatch.setattr(transcricao.subprocess, "run", run)
    return estado


def test_extrair_audio_gera_mp3_mono_sem_o_video(ffmpeg, tmp_path):
    video = _gravacao(tmp_path, "reuniao.mkv")

    audio = transcricao.extrair_audio(video)

    assert audio == ffmpeg.pasta / "reuniao.mp3"
    (comando,) = ffmpeg.comandos
    assert comando[0] == "ffmpeg-falso"
    assert comando[comando.index("-i") + 1] == str(video)
    assert "-vn" in comando
    assert comando[comando.index("-ac") + 1] == "1"
    assert comando[-1] == str(audio)


def test_falha_do_ffmpeg_vira_erro_claro_e_nao_deixa_pasta_temporaria(ffmpeg, tmp_path):
    ffmpeg.falha = subprocess.CalledProcessError(
        1, "ffmpeg", stderr=b"...\nreuniao.mp4: Invalid data found when processing input\n"
    )

    with pytest.raises(agent.AgenteError) as excecao:
        transcricao.extrair_audio(_gravacao(tmp_path, "reuniao.mp4"))

    assert "Não foi possível extrair o áudio de reuniao.mp4" in str(excecao.value)
    assert "Invalid data found" in str(excecao.value)
    assert not ffmpeg.pasta.exists()


def test_video_sem_audio_e_explicado_em_portugues(ffmpeg, tmp_path):
    ffmpeg.falha = subprocess.CalledProcessError(
        1,
        "ffmpeg",
        stderr=b"Output file does not contain any stream\nError opening output files\n",
    )

    with pytest.raises(agent.AgenteError, match="o vídeo não tem trilha de áudio"):
        transcricao.extrair_audio(_gravacao(tmp_path, "reuniao.mp4"))


# --- Retry e troca de modelo (a mesma lógica do agente) ----------------------


def test_cota_diaria_esgotada_passa_para_o_proximo_modelo(gemini, tmp_path, capsys):
    primeiro, segundo = agent.MODELO_PADRAO, agent.MODELOS_FALLBACK[0]
    gemini.roteiro[primeiro] = [COTA_DIARIA]

    assert transcricao.transcrever(_gravacao(tmp_path, "reuniao.mp3")) == TEXTO

    assert gemini.chamadas == [primeiro, segundo]  # sem retry: esperar não resolve
    assert len(gemini.enviados) == 1  # o áudio não é reenviado na troca
    assert f"Cota diária esgotada para {primeiro}" in capsys.readouterr().err


def test_sobrecarga_e_repetida_no_mesmo_modelo_antes_da_troca(gemini, tmp_path):
    primeiro, segundo = agent.MODELO_PADRAO, agent.MODELOS_FALLBACK[0]
    gemini.roteiro[primeiro] = [SOBRECARGA] * agent.MAX_TENTATIVAS

    assert transcricao.transcrever(_gravacao(tmp_path, "reuniao.mp3")) == TEXTO

    assert gemini.chamadas == [primeiro] * agent.MAX_TENTATIVAS + [segundo]


def test_todos_os_modelos_sem_cota_explica_o_que_falhou(gemini, tmp_path):
    modelos = [agent.MODELO_PADRAO, *agent.MODELOS_FALLBACK]
    for modelo in modelos:
        gemini.roteiro[modelo] = [COTA_DIARIA]

    with pytest.raises(agent.AgenteError, match="Cota diária do Gemini esgotada"):
        transcricao.transcrever(_gravacao(tmp_path, "reuniao.mp3"))

    assert gemini.chamadas == modelos


# --- Transcrição salva -------------------------------------------------------


def test_transcricao_e_salva_com_o_nome_da_gravacao(gemini, tmp_path, capsys):
    pasta = tmp_path / "transcricoes"

    texto = transcricao.obter_transcricao(_gravacao(tmp_path, "reuniao.mp4"), pasta=pasta)

    assert texto == TEXTO
    assert (pasta / "reuniao.txt").read_text(encoding="utf-8").strip() == TEXTO
    saida = capsys.readouterr().out
    assert saida.index("Extraindo áudio") < saida.index("Transcrevendo")
    assert "Transcrição salva em" in saida


def test_transcricao_salva_e_reaproveitada_sem_chamar_a_api(gemini, tmp_path, capsys):
    pasta = tmp_path / "transcricoes"
    pasta.mkdir()
    (pasta / "reuniao.txt").write_text("Ana: texto salvo antes.\n", encoding="utf-8")

    texto = transcricao.obter_transcricao(_gravacao(tmp_path, "reuniao.mp4"), pasta=pasta)

    assert texto == "Ana: texto salvo antes.\n"
    assert gemini.enviados == [] and gemini.chamadas == [] and gemini.audios_extraidos == []
    assert "--retranscrever" in capsys.readouterr().out


def test_retranscrever_ignora_e_substitui_a_transcricao_salva(gemini, tmp_path):
    pasta = tmp_path / "transcricoes"
    pasta.mkdir()
    (pasta / "reuniao.txt").write_text("Ana: texto salvo antes.\n", encoding="utf-8")

    texto = transcricao.obter_transcricao(
        _gravacao(tmp_path, "reuniao.mp4"), retranscrever=True, pasta=pasta
    )

    assert texto == TEXTO
    assert len(gemini.chamadas) == 1
    assert (pasta / "reuniao.txt").read_text(encoding="utf-8").strip() == TEXTO


# --- CLI ---------------------------------------------------------------------


@pytest.fixture
def cli(gemini, tmp_path, monkeypatch):
    """CLI com a análise simulada e as transcrições salvas numa pasta temporária."""
    pasta = tmp_path / "transcricoes"
    analises = []

    def analisar_reuniao(texto, arquivo_origem):
        analises.append((texto, arquivo_origem))
        return ATA

    monkeypatch.setattr(main, "analisar_reuniao", analisar_reuniao)
    monkeypatch.setattr(
        main,
        "obter_transcricao",
        lambda caminho, retranscrever: transcricao.obter_transcricao(
            caminho, retranscrever=retranscrever, pasta=pasta
        ),
    )

    def rodar(*argumentos: str) -> int:
        monkeypatch.setattr(sys, "argv", ["main.py", *argumentos])
        return main.main()

    return SimpleNamespace(rodar=rodar, analises=analises, pasta=pasta, gemini=gemini)


def test_cli_transcreve_a_gravacao_e_segue_para_a_analise(cli, tmp_path):
    video = _gravacao(tmp_path, "reuniao.mp4")

    assert cli.rodar(str(video)) == 0

    assert cli.analises == [(TEXTO, "reuniao.mp4")]
    assert (cli.pasta / "reuniao.txt").is_file()


def test_cli_so_transcreve_de_novo_com_retranscrever(cli, tmp_path):
    video = _gravacao(tmp_path, "reuniao.mp4")

    assert cli.rodar(str(video)) == 0
    assert cli.rodar(str(video)) == 0
    assert len(cli.gemini.chamadas) == 1  # a segunda execução usou a transcrição salva

    assert cli.rodar(str(video), "--retranscrever") == 0
    assert len(cli.gemini.chamadas) == 2
    assert len(cli.analises) == 3


def test_cli_recusa_formato_nao_suportado_sem_analisar(cli, tmp_path, capsys):
    assert cli.rodar(str(_gravacao(tmp_path, "reuniao.pdf"))) == 1

    assert cli.analises == []
    assert "Formato não suportado" in capsys.readouterr().err


def test_cli_le_txt_direto_sem_transcrever(cli, tmp_path):
    texto = tmp_path / "reuniao.txt"
    texto.write_text("Ana: vamos fechar o escopo da release.", encoding="utf-8")

    assert cli.rodar(str(texto)) == 0

    assert cli.analises == [("Ana: vamos fechar o escopo da release.", "reuniao.txt")]
    assert cli.gemini.enviados == [] and not cli.pasta.exists()
