"""Nomes de arquivo com acento, ç, espaços e emoji, de ponta a ponta.

O erro original: "reunião de vendas.mp3" → UnicodeEncodeError no upload da
Files API, porque o SDK do Gemini punha o nome no cabeçalho HTTP
X-Goog-Upload-File-Name (só ASCII). Aqui o SDK roda DE VERDADE (monta os
cabeçalhos), com um transporte HTTP simulado no lugar da rede.

O nome original continua na tela, no histórico e no cache de transcrições;
viram ASCII só o envio (display_name), o áudio temporário e o HTML em output/.
"""

import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import agent  # noqa: E402
import database  # noqa: E402
import exportar_html  # noqa: E402
import main  # noqa: E402
import privacidade  # noqa: E402
import teste_publico as tp  # noqa: E402
import transcricao  # noqa: E402
from nomes import nome_seguro  # noqa: E402
from tests.test_demo_teste import CONFIG, REUNIAO, modelo, modo_teste  # noqa: E402,F401

NOMES = ["reunião de vendas.mp3", "ação çedilha.mp3", "reunião 🎉 final.mp3", "Reunião – março [v2].mp3"]
_SEND_SYNC = httpx.Client.send  # antes do bloqueio de rede do conftest


@pytest.fixture
def files_api(monkeypatch):
    """Files API simulada no transporte HTTP: o SDK google-genai roda de verdade.
    Registra os cabeçalhos e os corpos de cada requisição."""
    requisicoes = []

    def servidor(req: httpx.Request) -> httpx.Response:
        requisicoes.append(req)
        if req.method == "DELETE":
            return httpx.Response(200, json={})
        if "/upload/" in req.url.path:
            return httpx.Response(200, headers={"X-Goog-Upload-URL": "https://upload.invalid/sessao"}, json={})
        return httpx.Response(200, headers={"x-goog-upload-status": "final"},
                              json={"file": {"name": "files/abc", "state": "ACTIVE", "mimeType": "audio/mpeg"}})

    def send(self, requisicao, *args, **kwargs):
        if isinstance(getattr(self, "_transport", None), httpx.MockTransport):
            return _SEND_SYNC(self, requisicao, *args, **kwargs)
        pytest.fail("chamada de rede real nos testes")

    cliente_real = transcricao.genai.Client

    def cliente(*args, **kwargs):
        kwargs["http_options"] = transcricao.types.HttpOptions(
            client_args={"transport": httpx.MockTransport(servidor)})
        return cliente_real(*args, **kwargs)

    monkeypatch.setattr(httpx.Client, "send", send)
    monkeypatch.setattr(transcricao.genai, "Client", cliente)
    monkeypatch.setattr(transcricao, "carregar_api_key", lambda: "chave-falsa")
    monkeypatch.setattr(agent, "carregar_api_key", lambda: "chave-falsa")
    # Só a resposta do modelo é simulada; upload, espera e exclusão passam pelo SDK.
    monkeypatch.setattr(transcricao, "_gerar", lambda cliente, modelo, enviado: REUNIAO)
    return requisicoes


def _uploads(requisicoes) -> list[httpx.Request]:
    return [r for r in requisicoes if "/upload/" in r.url.path]


@pytest.fixture
def pastas(tmp_path, monkeypatch):
    """Cache de transcrições e HTMLs em pastas temporárias (os padrões apontam para o repositório)."""
    transcricoes, saida = tmp_path / "transcricoes", tmp_path / "output"
    monkeypatch.setattr(transcricao.obter_transcricao, "__defaults__", (False, transcricoes))
    monkeypatch.setattr(exportar_html.salvar_html, "__defaults__", (saida, False))
    monkeypatch.setattr(privacidade, "PASTA_TRANSCRICOES", transcricoes)
    monkeypatch.setattr(privacidade, "PASTA_SAIDA", saida)
    return transcricoes, saida


def _audio(destino: Path, segundos: float = 2) -> Path:
    subprocess.run([transcricao.imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-y", "-f", "lavfi", "-i",
                    "anullsrc=r=8000:cl=mono", "-t", str(segundos), "-b:a", "8k", str(destino)],
                   check=True, capture_output=True)
    return destino


def _video(destino: Path) -> Path:
    subprocess.run([transcricao.imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-y", "-f", "lavfi", "-i",
                    "color=c=black:s=64x64:d=2", "-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono", "-t", "2",
                    "-shortest", str(destino)], check=True, capture_output=True)
    return destino


# ── Nome seguro ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("original, seguro", [
    ("reunião de vendas", "reuniao_de_vendas"),
    ("ação çedilha", "acao_cedilha"),
    ("reunião 🎉 final", "reuniao_final"),
    ("Reunião – março [v2]*?", "Reuniao_marco_v2"),
    ("  espaços   demais  ", "espacos_demais"),
    ("🎉🎉", "reuniao"),
    ("", "reuniao"),
    ("reuniao_exemplo", "reuniao_exemplo"),  # nomes ASCII não mudam
    ("Ata.final-v1", "Ata.final-v1"),
])
def test_nome_seguro(original, seguro):
    assert nome_seguro(original) == seguro
    assert nome_seguro(original).isascii()


def test_nome_seguro_tem_limite():
    assert len(nome_seguro("reunião " * 50)) <= 80


# ── Upload na Files API (o erro original) ─────────────────────────────────


@pytest.mark.parametrize("nome", NOMES)
def test_upload_com_nome_acentuado_nao_quebra_e_so_manda_ascii(nome, tmp_path, files_api):
    arquivo = _audio(tmp_path / nome)
    cliente = transcricao.genai.Client(api_key="chave-falsa")
    enviado = transcricao._enviar(cliente, arquivo)
    assert enviado.name == "files/abc"
    for req in files_api:
        for chave, valor in req.headers.items():
            assert valor.isascii(), (chave, valor)
        assert "x-goog-upload-file-name" not in req.headers  # o nome nunca vai no cabeçalho
    [inicio] = [r for r in files_api if r.url.path.endswith("/files") and "/upload/" in r.url.path]
    corpo = json.loads(inicio.content)
    assert corpo["file"]["display_name"] == f"{nome_seguro(Path(nome).stem)}.mp3"


def test_video_com_nome_acentuado_extrai_audio_com_nome_ascii(tmp_path, files_api):
    video = _video(tmp_path / "reunião 🎉 ação.mp4")
    assert transcricao.transcrever(video) == REUNIAO
    [inicio] = [r for r in files_api if r.url.path.endswith("/files") and "/upload/" in r.url.path]
    assert json.loads(inicio.content)["file"]["display_name"] == "reuniao_acao.mp3"


def test_cache_de_transcricao_usa_o_nome_original(tmp_path, files_api, pastas):
    transcricoes, _ = pastas
    audio = _audio(tmp_path / "reunião de vendas 🎉.mp3")
    assert transcricao.obter_transcricao(audio).strip() == REUNIAO.strip()
    assert (transcricoes / "reunião de vendas 🎉.txt").is_file()
    enviados = len(_uploads(files_api))
    assert transcricao.obter_transcricao(audio).strip() == REUNIAO.strip()
    assert len(_uploads(files_api)) == enviados  # 2ª vez: cache, sem novo upload


# ── Ponta a ponta: linha de comando ───────────────────────────────────────


@pytest.mark.parametrize("nome", ["reunião de vendas 🎉.mp3", "ação çedilha.txt", "reunião do Teams ç.vtt"])
def test_cli_ponta_a_ponta_com_nome_acentuado(nome, tmp_path, monkeypatch, files_api, modelo, pastas):
    _, saida = pastas
    arquivo = tmp_path / nome
    if nome.endswith(".mp3"):
        _audio(arquivo)
    elif nome.endswith(".txt"):
        arquivo.write_text(REUNIAO, encoding="utf-8")
    else:
        arquivo.write_bytes((RAIZ / "samples" / "teams_exemplo.vtt").read_bytes())
    monkeypatch.setattr(sys, "argv", ["main.py", str(arquivo), "--html"])
    assert main.main() == 0
    [ata] = database.listar_atas()
    assert ata.arquivo_origem == nome  # o histórico guarda o nome original
    [html] = list(saida.glob("*.html"))
    assert html.name.isascii() and html.name.startswith(f"ata_{nome_seguro(Path(nome).stem)}_")
    assert len(modelo) == 1


# ── Ponta a ponta: interface local e demo de teste ────────────────────────


def test_interface_local_envia_audio_com_nome_acentuado(tmp_path, files_api, modelo, pastas):
    nome = "reunião de vendas 🎉.mp3"
    dados = _audio(tmp_path / "a.mp3").read_bytes()
    at = AppTest.from_file(str(RAIZ / "src" / "interface" / "app.py"), default_timeout=180).run()
    at.file_uploader[0].set_value((nome, dados, "audio/mpeg")).run()
    next(b for b in at.button if b.label == "Gerar ata").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert not at.error, [e.value for e in at.error]
    [ata] = database.listar_atas()
    assert ata.arquivo_origem == nome
    assert _uploads(files_api) and len(modelo) == 1


@pytest.mark.parametrize("nome", ["reunião 🎉 ação.mp3", "vídeo da reunião ç.mp4"])
def test_demo_de_teste_com_nome_acentuado(nome, tmp_path, modo_teste, files_api, modelo):
    arquivo = tmp_path / "entrada"
    arquivo = _video(arquivo.with_suffix(".mp4")) if nome.endswith(".mp4") else _audio(arquivo.with_suffix(".mp3"))
    resultado = tp.processar("s1", nome, arquivo.read_bytes(), CONFIG)
    assert resultado.transcricao == REUNIAO.strip()
    assert _uploads(files_api) and len(modelo) == 1
    import sqlite3

    with sqlite3.connect(tp.sessao("s1").banco) as conexao:
        assert conexao.execute("select arquivo_origem from reunioes").fetchone()[0] == nome


# ── Exclusão acha os HTMLs com nome seguro e os antigos ───────────────────


def test_exclusao_acha_html_seguro_e_antigo(pastas):
    _, saida = pastas
    saida.mkdir(parents=True)
    novo = saida / "ata_reuniao_de_vendas_20261203_1000.html"
    antigo = saida / "ata_reunião de vendas_20261101_0900_rascunho.html"
    outro = saida / "ata_outra_reuniao_20261203_1000.html"
    for arquivo in (novo, antigo, outro):
        arquivo.write_text("x", encoding="utf-8")
    htmls, _ = privacidade._arquivos_da_ata("reunião de vendas.mp3")
    assert set(htmls) == {novo, antigo}
