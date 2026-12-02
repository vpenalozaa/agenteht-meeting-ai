"""Demo de teste (demo_teste/streamlit_app.py): código de acesso, isolamento
por sessão e limpeza, cada limite, guardrails visíveis, sem conteúdo nos logs
e a demo travada intacta.

O modelo é simulado só na resposta HTTP (httpx.MockTransport): o Runner do
openai-agents, os guardrails de entrada e saída, a validação da Ata, o
SQLite da sessão e o HTML rodam de verdade. A transcrição de áudio/vídeo usa
o ffmpeg de verdade; só as chamadas da Files API do Gemini são simuladas.
"""

import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import httpx
import pytest
import requests
from streamlit.testing.v1 import AppTest

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import agent  # noqa: E402
import ambiente  # noqa: E402
import database  # noqa: E402
import main  # noqa: E402
import teste_publico as tp  # noqa: E402
import transcricao  # noqa: E402
from tests.navegacao import ir, paginas as paginas_do_menu  # noqa: E402
from tests.test_inicio_frio import repositorio_somente_leitura  # noqa: E402,F401

ENTRADA_TESTE = str(RAIZ / "demo_teste" / "streamlit_app.py")
ENTRADA_TRAVADA = str(RAIZ / "streamlit_app.py")
TEMPO = 180
CODIGO = "codigo-certo-123"
SECRETS = {"demo_teste": {"codigos_acesso": [CODIGO, "outro-codigo"], "gemini_api_key": "chave-falsa-de-teste"}}
CONFIG = tp.ConfigTeste((CODIGO,), "chave-falsa-de-teste")
AUSENTE = "Xerxes Quintanilha"  # nenhuma palavra disso aparece nas transcrições abaixo
REUNIAO = (
    "Marina Costa: Bom dia, vamos começar a reunião de planejamento do piloto.\n"
    "Rafael Nunes: Eu preparo o ambiente de homologação até sexta-feira.\n"
    "Marina Costa: Decidido então, o piloto começa na segunda com dois clientes.\n"
    "Rafael Nunes: Fica a dúvida sobre o orçamento do segundo trimestre.\n"
)
_SEND_ORIGINAL = httpx.AsyncClient.send  # antes do bloqueio de rede do conftest


# ── Modelo e Files API simulados ──────────────────────────────────────────


@pytest.fixture
def modelo(monkeypatch):
    """Resposta HTTP simulada do modelo; registra as chamadas."""
    chamadas = []

    def responder(requisicao: httpx.Request) -> httpx.Response:
        corpo = json.loads(requisicao.content)
        chamadas.append(corpo.get("model"))
        texto = "\n".join(m.get("content") or "" for m in corpo["messages"] if m.get("role") == "user")
        primeiro = re.search(r"^([A-ZÀ-Ú]\w+ [A-ZÀ-Ú]\w+):", texto, re.M)
        ata = {
            "tipo_reuniao": "Planejamento do piloto", "data_reuniao": None,
            "resumo": "Planejamento do piloto com dois clientes.",
            "decisoes": [{"decisao": "O piloto começa na segunda", "contexto": None}],
            "tarefas": [
                {"tarefa": "Preparar o ambiente de homologação", "responsavel": primeiro.group(1) if primeiro else None,
                 "prazo": "sexta-feira", "prazo_data": None},
                {"tarefa": "Revisar o contrato", "responsavel": AUSENTE, "prazo": None, "prazo_data": None},
            ],
            "riscos": [{"descricao": "Orçamento indefinido", "severidade": "media"}],
            "perguntas_abertas": [{"pergunta": "Qual o orçamento do segundo trimestre?"}],
        }
        return httpx.Response(200, json={
            "id": "t", "object": "chat.completion", "created": 0, "model": corpo.get("model"),
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": json.dumps(ata, ensure_ascii=False)}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        })

    async def send(self, requisicao, *args, **kwargs):
        if isinstance(getattr(self, "_transport", None), httpx.MockTransport):
            return await _SEND_ORIGINAL(self, requisicao, *args, **kwargs)
        pytest.fail("chamada de rede real nos testes")

    original = agent.openai.AsyncOpenAI

    def cliente(*args, **kwargs):
        kwargs["http_client"] = httpx.AsyncClient(transport=httpx.MockTransport(responder))
        return original(*args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(agent.openai, "AsyncOpenAI", cliente)
    return chamadas


@pytest.fixture
def files_api(monkeypatch):
    """Files API do Gemini simulada (o ffmpeg continua real); devolve os envios."""
    envios = []

    class Enviado:
        name = "files/teste"

    def enviar(cliente, caminho_audio):
        envios.append(Path(caminho_audio).stat().st_size)
        return Enviado()

    monkeypatch.setattr(transcricao, "_enviar", enviar)
    monkeypatch.setattr(transcricao, "_gerar", lambda cliente, modelo, enviado: REUNIAO)
    monkeypatch.setattr(transcricao, "_apagar_enviado", lambda cliente, enviado: None)
    return envios


@pytest.fixture
def modo_teste():
    tp.ativar()
    ambiente.definir_chave_api(CONFIG.chave_api)
    yield
    tp.desativar()


def _audio(tmp_path: Path, segundos: float, nome="reuniao.mp3") -> Path:
    destino = tmp_path / nome
    subprocess.run([transcricao.imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-y", "-f", "lavfi", "-i",
                    f"anullsrc=r=8000:cl=mono", "-t", str(segundos), "-b:a", "8k", str(destino)],
                   check=True, capture_output=True)
    return destino


# ── Configuração (st.secrets) ─────────────────────────────────────────────


def test_config_so_da_secao_demo_teste():
    assert tp.config_dos_secrets(None) is None
    assert tp.config_dos_secrets({}) is None
    # Chaves soltas na raiz (que o Cloud expõe como variáveis de ambiente) não valem.
    assert tp.config_dos_secrets({"codigos_acesso": ["x"], "gemini_api_key": "k"}) is None
    assert tp.config_dos_secrets({"demo_teste": {"codigos_acesso": ["x"]}}) is None
    assert tp.config_dos_secrets({"demo_teste": {"gemini_api_key": "k"}}) is None
    assert tp.config_dos_secrets({"demo_teste": {"codigos_acesso": ["  "], "gemini_api_key": "k"}}) is None
    config = tp.config_dos_secrets({"demo_teste": {"codigos_acesso": "um", "gemini_api_key": " k ",
                                                   "teto_diario": 5, "reunioes_por_sessao": "x"}})
    assert config.codigos == ("um",) and config.chave_api == "k"
    assert config.teto_diario == 5 and config.reunioes_por_sessao == tp.REUNIOES_POR_SESSAO
    assert "k" not in repr(config) and "um" not in repr(config)  # nunca em log por repr


def test_nenhum_codigo_ou_chave_no_repositorio():
    rastreados = subprocess.run(["git", "ls-files"], cwd=RAIZ, capture_output=True, text=True).stdout.split()
    assert ".streamlit/secrets.toml" not in rastreados and "demo_teste/.streamlit/secrets.toml" not in rastreados
    for arquivo in ("src/teste_publico.py", "src/interface/teste_app.py", "demo_teste/streamlit_app.py"):
        texto = (RAIZ / arquivo).read_text(encoding="utf-8")
        assert not re.search(r"(codigos_acesso|gemini_api_key)\s*=\s*['\"\[]", texto), arquivo
        assert "AIza" not in texto


# ── Código de acesso ──────────────────────────────────────────────────────


def test_codigo_usa_compare_digest(monkeypatch):
    comparacoes = []
    original = tp.hmac.compare_digest
    monkeypatch.setattr(tp.hmac, "compare_digest", lambda a, b: comparacoes.append(1) or original(a, b))
    assert tp.codigo_valido(CODIGO, ("outro", CODIGO))
    assert len(comparacoes) == 2  # compara com todos, sem sair no primeiro
    assert not tp.codigo_valido("errado", (CODIGO,))
    assert not tp.codigo_valido("", (CODIGO,))
    assert tp.codigo_valido(f"  {CODIGO}  ", (CODIGO,))
    assert not tp.codigo_valido(CODIGO.upper(), (CODIGO,))


def test_bloqueio_depois_das_tentativas():
    acesso = tp.ControleAcesso()
    for i in range(tp.TENTATIVAS_MAXIMAS):
        assert not acesso.bloqueado
        assert not acesso.tentar("errado", (CODIGO,))
    assert acesso.bloqueado and acesso.restantes == 0
    assert not acesso.tentar(CODIGO, (CODIGO,)), "bloqueada, nem o código certo entra"
    assert not acesso.liberado


def _app(secrets=SECRETS) -> AppTest:
    at = AppTest.from_file(ENTRADA_TESTE, default_timeout=TEMPO)
    at.secrets = dict(secrets)
    return at.run()


def _textos(at: AppTest) -> str:
    partes = []
    for colecao in (at.title, at.markdown, at.caption, at.info, at.success, at.warning, at.error, at.code):
        partes += [str(e.value) for e in colecao]
    return "\n".join(partes)


def _entrar(at: AppTest, codigo: str) -> AppTest:
    at.text_input[0].set_value(codigo)
    return at.button[0].click().run()


def test_sem_secrets_a_demo_nao_abre():
    at = _app({})
    assert not at.exception
    assert "não foi configurada" in _textos(at)
    assert not at.file_uploader and not at.text_input
    assert tp.BANNER in _textos(at)


def test_tela_inicial_pede_o_codigo_e_esconde_o_envio():
    at = _app()
    assert not at.exception
    assert tp.BANNER in _textos(at)
    assert [t.label for t in at.text_input] == ["Código de acesso"]
    assert not at.file_uploader


def test_codigo_invalido_e_bloqueio_na_tela():
    at = _app()
    at = _entrar(at, "errado")
    assert "Código inválido. Restam 4" in _textos(at)
    assert not at.file_uploader
    for _ in range(tp.TENTATIVAS_MAXIMAS - 1):
        at = _entrar(at, "errado")
    assert "Acesso bloqueado" in _textos(at)
    assert not at.text_input and not at.file_uploader
    at.run()  # e continua bloqueado
    assert "Acesso bloqueado" in _textos(at) and not at.file_uploader


def test_codigo_valido_libera_o_envio():
    at = _entrar(_app(), CODIGO)
    assert not at.exception, [e.value for e in at.exception]
    assert at.file_uploader and not at.text_input
    assert tp.BANNER in _textos(at)
    assert any(b.label == "🗑️ Apagar meus dados" for b in at.sidebar.button)


# ── Fluxo completo pela tela ──────────────────────────────────────────────


def test_fluxo_completo_texto_pela_tela(modelo, capsys):
    at = _entrar(_app(), CODIGO)
    at.file_uploader[0].set_value(("reuniao.txt", REUNIAO.encode("utf-8"), "text/plain")).run()
    next(b for b in at.button if b.label == "Gerar ata").click().run()
    assert not at.exception, [e.value for e in at.exception]
    textos = _textos(at)
    assert len(modelo) == 1
    assert "Guardrail de saída atuou" in textos and AUSENTE in textos
    assert tp.TEXTO_NAO_IDENTIFICADO in at.dataframe[0].value.to_csv()
    assert REUNIAO.strip().splitlines()[0] in textos  # transcrição na tela
    [baixar] = [b for b in at.get("download_button") if b.proto.label == "⬇️ Baixar ata"]
    assert baixar.proto.type == "primary"  # nas demos não há aprovação
    assert "Simulação:" in textos
    # Nada do conteúdo da reunião foi para a saída do processo (logs da nuvem).
    saida = capsys.readouterr()
    assert "Marina" not in saida.out + saida.err and AUSENTE not in saida.out + saida.err


def test_guardrail_de_entrada_na_tela_sem_gastar_api(modelo):
    at = _entrar(_app(), CODIGO)
    at.file_uploader[0].set_value(("lista.txt", "arroz\nfeijão\nleite\n".encode(), "text/plain")).run()
    next(b for b in at.button if b.label == "Gerar ata").click().run()
    assert not at.exception
    assert "guardrail de entrada barrou" in _textos(at)
    assert modelo == []


def test_erro_vira_mensagem_amigavel_sem_stack_trace(monkeypatch):
    def falhar(*args, **kwargs):
        raise agent.AgenteError("Error code: 429 - RESOURCE_EXHAUSTED quota detalhes internos /mount/src")

    monkeypatch.setattr(agent, "analisar_reuniao", falhar)
    at = _entrar(_app(), CODIGO)
    at.file_uploader[0].set_value(("reuniao.txt", REUNIAO.encode("utf-8"), "text/plain")).run()
    next(b for b in at.button if b.label == "Gerar ata").click().run()
    assert not at.exception
    textos = _textos(at)
    assert "limite de uso" in textos
    assert "RESOURCE_EXHAUSTED" not in textos and "/mount/src" not in textos and "Traceback" not in textos


# ── Processamento: fluxo, guardrails, logs ────────────────────────────────


def test_processar_texto_teams_e_audio(modo_teste, modelo, files_api, tmp_path):
    texto = tp.processar("s1", "reuniao.txt", REUNIAO.encode("utf-8"), CONFIG)
    assert texto.tipo == "texto" and texto.transcricao == REUNIAO.strip()
    assert "NovaSec IA" in texto.html and "Planejamento do piloto" in texto.html
    assert texto.assunto_email and texto.responsaveis_removidos == [AUSENTE]
    assert [t.responsavel for t in texto.ata.tarefas] == ["Marina Costa", tp.TEXTO_NAO_IDENTIFICADO]

    vtt = tp.processar("s1", "teams.vtt", (RAIZ / "samples" / "teams_exemplo.vtt").read_bytes(), CONFIG)
    assert vtt.tipo == "teams" and vtt.transcricao

    audio = tp.processar("s1", "gravacao.mp3", _audio(tmp_path, 3).read_bytes(), CONFIG)
    assert audio.tipo == "audio" and audio.transcricao == REUNIAO.strip() and files_api
    assert len(modelo) == 3
    # O arquivo enviado é apagado; o banco da sessão guarda as atas (memória da sessão).
    sessao = tp.sessoes()["s1"]
    assert not any(sessao.entrada.iterdir())
    import sqlite3

    with sqlite3.connect(sessao.banco) as conexao:
        assert conexao.execute("select count(*) from reunioes").fetchone()[0] >= 2


def test_video_extrai_o_audio_com_ffmpeg(modo_teste, modelo, files_api, tmp_path):
    video = tmp_path / "video.mp4"
    subprocess.run([transcricao.imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-y", "-f", "lavfi", "-i",
                    "color=c=black:s=64x64:d=2", "-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono", "-t", "2",
                    "-shortest", str(video)], check=True, capture_output=True)
    resultado = tp.processar("s1", "video.mp4", video.read_bytes(), CONFIG)
    assert resultado.tipo == "video" and files_api and files_api[0] < video.stat().st_size * 10


def test_sem_conteudo_na_saida_do_processo(modo_teste, modelo, capsys):
    tp.processar("s1", "reuniao.txt", REUNIAO.encode("utf-8"), CONFIG)
    saida = capsys.readouterr()
    assert AUSENTE not in saida.out + saida.err and "Marina" not in saida.out + saida.err
    print("fora do processamento a saída volta ao normal")
    assert "volta ao normal" in capsys.readouterr().out


def test_mensagens_amigaveis():
    assert "limite de uso" in tp.mensagem_amigavel(RuntimeError("Error code: 429"))
    assert "instável" in tp.mensagem_amigavel(RuntimeError("503 UNAVAILABLE"))
    assert "ler esse arquivo" in tp.mensagem_amigavel(ValueError("'utf-8' codec can't decode"))
    generica = tp.mensagem_amigavel(RuntimeError("segredo interno C:\\caminho"))
    assert "segredo" not in generica and "caminho" not in generica


# ── Isolamento e limpeza ──────────────────────────────────────────────────


def test_sessoes_isoladas(modo_teste, modelo):
    tp.processar("a", "reuniao.txt", REUNIAO.encode("utf-8"), CONFIG)
    a, b = tp.sessao("a"), tp.sessao("b")
    assert a.pasta != b.pasta and a.banco != b.banco
    assert not a.pasta.resolve().is_relative_to(RAIZ)
    assert a.banco.is_file() and not b.banco.exists()  # a memória da sessão A não vaza para a B
    # Fora de uma sessão, o banco nunca é o do repositório nem o de uma sessão.
    assert database.caminho() not in (a.banco, b.banco) and not database.caminho().is_relative_to(RAIZ)
    with tp.na_sessao("b"):
        assert database.caminho() == b.banco


def test_apagar_meus_dados_remove_tudo(modo_teste, modelo):
    tp.processar("a", "reuniao.txt", REUNIAO.encode("utf-8"), CONFIG)
    pasta = tp.sessao("a").pasta
    assert any(pasta.rglob("*"))
    assert tp.apagar_sessao("a")
    assert not pasta.exists() and "a" not in tp.sessoes()


def test_apagar_meus_dados_pela_tela(modelo):
    at = _entrar(_app(), CODIGO)
    at.file_uploader[0].set_value(("reuniao.txt", REUNIAO.encode("utf-8"), "text/plain")).run()
    next(b for b in at.button if b.label == "Gerar ata").click().run()
    [pasta] = [s.pasta for s in tp.sessoes().values()]
    assert pasta.exists()
    next(b for b in at.sidebar.button if b.label == "🗑️ Apagar meus dados").click().run()
    assert not at.exception
    assert not pasta.exists()
    assert "foram apagados" in "\n".join(str(s.value) for s in at.sidebar.success)
    assert "Nenhuma reunião enviada ainda" in _textos(at)


def test_limpeza_automatica_apos_inatividade(modo_teste, tmp_path):
    a = tp.sessao("velha", agora=0)
    b = tp.sessao("nova", agora=tp.INATIVIDADE_SEGUNDOS)
    assert tp.podar_sessoes(agora=tp.INATIVIDADE_SEGUNDOS + 1) == ["velha"]
    assert not a.pasta.exists() and b.pasta.exists()
    # Pastas de um processo anterior (reinício) também saem.
    orfa = tmp_path / f"{tp.PREFIXO_PASTA}orfa"
    orfa.mkdir()
    (orfa / "agenteht.db").write_text("x")
    os.utime(orfa, (0, 0))
    assert tp.podar_pastas_orfas(tmp_path) == 1 and not orfa.exists()


def test_nada_e_escrito_no_repositorio(modo_teste, modelo, files_api, tmp_path, repositorio_somente_leitura):
    audio = _audio(tmp_path, 2).read_bytes()
    tp.processar("s1", "reuniao.txt", REUNIAO.encode("utf-8"), CONFIG)
    tp.processar("s1", "gravacao.mp3", audio, CONFIG)
    tp.apagar_sessao("s1")
    assert repositorio_somente_leitura == []


# ── Limites (todos antes de qualquer chamada à API) ───────────────────────


def test_limite_de_tamanho(modo_teste, modelo):
    grande = b"a" * (tp.TAMANHO_MAXIMO_MB * 1024 * 1024 + 1)
    with pytest.raises(tp.LimiteAtingido, match=f"até {tp.TAMANHO_MAXIMO_MB} MB"):
        tp.processar("s1", "reuniao.txt", grande, CONFIG)
    with pytest.raises(tp.LimiteAtingido, match="vazio"):
        tp.processar("s1", "reuniao.txt", b"", CONFIG)
    assert modelo == [] and tp.sessao("s1").reunioes == 0 and tp.TETO.usadas() == 0


def test_limite_de_tamanho_no_servidor_e_local_maior(monkeypatch):
    config = tomllib.loads((RAIZ / ".streamlit" / "config.toml").read_text(encoding="utf-8"))
    assert config["server"]["maxUploadSize"] == tp.TAMANHO_MAXIMO_MB
    chamadas = []
    monkeypatch.setattr(main.subprocess, "call", lambda cmd, cwd=None, env=None: chamadas.append(cmd) or 0)
    main.comando_interface([])
    [comando] = chamadas
    assert int(comando[comando.index("--server.maxUploadSize") + 1]) > 300


def test_limite_de_duracao(modo_teste, modelo, files_api, tmp_path):
    longo = _audio(tmp_path, tp.DURACAO_MAXIMA_MINUTOS * 60 + 5)
    with pytest.raises(tp.LimiteAtingido, match=f"máximo é {tp.DURACAO_MAXIMA_MINUTOS} minutos"):
        tp.processar("s1", "longo.mp3", longo.read_bytes(), CONFIG)
    with pytest.raises(tp.LimiteAtingido, match="duração"):
        tp.processar("s1", "falso.mp3", b"isto nao e audio" * 10, CONFIG)
    assert modelo == [] and files_api == [] and tp.TETO.usadas() == 0
    assert 0 < tp.duracao_em_segundos(_audio(tmp_path, 4, "curto.mp3")) < 5


def test_limite_de_texto(modo_teste, modelo):
    linha = "Marina Costa: " + "palavra " * 20 + "\n"
    texto = linha * (tp.TEXTO_MAXIMO_CARACTERES // len(linha) + 2)
    with pytest.raises(tp.LimiteAtingido, match="longa demais"):
        tp.processar("s1", "longa.txt", texto.encode("utf-8"), CONFIG)
    assert modelo == []


def test_limite_de_reunioes_por_sessao(modo_teste, modelo):
    config = tp.ConfigTeste((CODIGO,), "k", teto_diario=99, reunioes_por_sessao=2)
    for _ in range(2):
        tp.processar("s1", "reuniao.txt", REUNIAO.encode("utf-8"), config)
    with pytest.raises(tp.LimiteAtingido, match="2 reuniões nesta sessão"):
        tp.processar("s1", "reuniao.txt", REUNIAO.encode("utf-8"), config)
    assert len(modelo) == 2
    tp.processar("s2", "reuniao.txt", REUNIAO.encode("utf-8"), config)  # outra sessão segue


def test_teto_diario_global(modo_teste, modelo):
    config = tp.ConfigTeste((CODIGO,), "k", teto_diario=2, reunioes_por_sessao=5)
    tp.processar("a", "reuniao.txt", REUNIAO.encode("utf-8"), config)
    tp.processar("b", "reuniao.txt", REUNIAO.encode("utf-8"), config)
    with pytest.raises(tp.LimiteAtingido, match="limite de reuniões de hoje"):
        tp.processar("c", "reuniao.txt", REUNIAO.encode("utf-8"), config)
    assert len(modelo) == 2


def test_formato_nao_aceito(modo_teste, modelo):
    with pytest.raises(tp.LimiteAtingido, match="Formato não aceito"):
        tp.processar("s1", "planilha.xlsx", b"x" * 10, CONFIG)
    assert modelo == []


def test_guardrail_de_entrada_nao_conta_nem_chama_a_api(modo_teste, modelo):
    with pytest.raises(tp.GuardrailEntrada):
        tp.processar("s1", "lista.txt", "arroz\nfeijão\n".encode(), CONFIG)
    assert modelo == [] and tp.sessao("s1").reunioes == 0 and tp.TETO.usadas() == 0


# ── Travas: sem .env, sem n8n ─────────────────────────────────────────────


def test_modo_teste_nao_le_env_e_usa_a_chave_dos_secrets(modo_teste, tmp_path, monkeypatch):
    env_falso = tmp_path / "falso.env"
    env_falso.write_text("GEMINI_API_KEY=da-env\nAGENTEHT_CANARIO_TESTE=lido\n", encoding="utf-8")
    monkeypatch.setattr(ambiente, "ARQUIVO_ENV", env_falso)
    monkeypatch.delenv("AGENTEHT_CANARIO_TESTE", raising=False)
    assert ambiente.carregar_env() is False
    assert "AGENTEHT_CANARIO_TESTE" not in os.environ
    assert agent.carregar_api_key() == CONFIG.chave_api
    assert not any(v in os.environ for v in ambiente.VARIAVEIS_SENSIVEIS)


def test_modo_teste_bloqueia_requests(modo_teste, monkeypatch):
    with pytest.raises(requests.ConnectionError):
        requests.post("http://127.0.0.1:5678/webhook/nova-ata", json={})


def test_demo_travada_continua_sem_upload_sem_rede_e_sem_env(tmp_path, monkeypatch):
    import demo

    banco = tmp_path / "modelo" / "demo.db"
    demo.gerar(banco)
    monkeypatch.setenv(demo.VAR_DEMO_DB, str(banco))
    at = AppTest.from_file(ENTRADA_TRAVADA, default_timeout=TEMPO).run()
    for pagina in paginas_do_menu(at):
        ir(at, pagina)
        assert not at.exception, pagina
        assert not at.file_uploader, f"upload na demo travada ({pagina})"
    assert ambiente.demo_travado() and not ambiente.teste_travado()
    assert ambiente.carregar_env() is False
    with pytest.raises(Exception):
        requests.post("http://127.0.0.1:5678/webhook/nova-ata", json={})
    with pytest.raises(ambiente.IndisponivelNaDemo):
        agent.carregar_api_key()


# ── Deploy ────────────────────────────────────────────────────────────────


def test_requirements_da_demo_teste_fixados_e_compativeis_com_a_raiz():
    def pinos(arquivo):
        linhas = [l.strip() for l in (RAIZ / arquivo).read_text(encoding="utf-8").splitlines()
                  if l.strip() and not l.startswith("#")]
        assert all(re.fullmatch(r"[A-Za-z0-9_.-]+==[0-9][0-9A-Za-z.]*", l) for l in linhas), linhas
        return dict(l.split("==") for l in linhas)

    raiz, teste = pinos("requirements.txt"), pinos("demo_teste/requirements.txt")
    assert raiz.items() <= teste.items(), "a demo de teste usa as mesmas versões da raiz"
    assert set(teste) - set(raiz) == {"openai", "openai-agents", "google-genai", "imageio-ffmpeg", "python-docx"}
    assert not (RAIZ / "demo_teste" / "packages.txt").exists()  # ffmpeg vem do imageio-ffmpeg


def test_fontes_da_demo_teste_sao_as_da_interface():
    local, teste = RAIZ / "src" / "interface" / "static", RAIZ / "demo_teste" / "static"
    arquivos = sorted(p.relative_to(local) for p in local.rglob("*") if p.is_file())
    assert arquivos and arquivos == sorted(p.relative_to(teste) for p in teste.rglob("*") if p.is_file())
    for arquivo in arquivos:
        assert (local / arquivo).read_bytes() == (teste / arquivo).read_bytes()


def test_exemplo_pronto_na_demo_de_teste_sem_api_e_sem_limite(modelo):
    at = _entrar(_app(), CODIGO)
    next(b for b in at.button if b.label == "🧪 Usar reunião de exemplo").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert modelo == [] and tp.TETO.usadas() == 0
    assert all(s.reunioes == 0 for s in tp.sessoes().values())
    textos = _textos(at)
    assert "Ata de exemplo pronta" in textos and "Cliente Fictício Beta" in textos
    assert tp.BANNER in textos
    [baixar] = [b for b in at.get("download_button") if b.proto.label == "⬇️ Baixar ata"]
    assert baixar.proto.type == "primary"
    html = next(str(m.value) for m in at.markdown if "ah-passos" in str(m.value))
    assert "passo 3 de 3" in html
