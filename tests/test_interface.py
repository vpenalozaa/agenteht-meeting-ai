"""Testes de fumaça da interface (streamlit.testing.v1.AppTest), com o banco
de demonstração numa pasta temporária. Sem rede (conftest)."""

import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import database  # noqa: E402
import demo  # noqa: E402
import servicos  # noqa: E402

APP = str(RAIZ / "src" / "interface" / "app.py")
PAGINAS = ["📊 Painel", "🎙️ Nova reunião", "📋 Atas", "✅ Tarefas", "🧾 Auditoria",
           "⚙️ Configuração e governança"]
TEMPO = 180


def _textos(at: AppTest) -> str:
    partes = []
    for colecao in (at.title, at.subheader, at.markdown, at.caption, at.info, at.success,
                    at.warning, at.error, at.code):
        partes += [str(e.value) for e in colecao]
    for tabela in at.dataframe:
        partes.append(tabela.value.to_csv())
    return "\n".join(partes)


@pytest.fixture
def banco_demo(tmp_path, monkeypatch):
    banco = tmp_path / "demo" / "demo.db"
    demo.gerar(banco)
    monkeypatch.setenv("AGENTEHT_DEMO", "1")
    monkeypatch.setenv("AGENTEHT_DEMO_DB", str(banco))
    return banco


def _banco_da_sessao() -> Path:
    """A cópia temporária da sessão do AppTest (Etapa 7: uma por sessão)."""
    [banco] = demo.sessoes().values()
    return banco


@pytest.fixture
def app(banco_demo, monkeypatch):
    at = AppTest.from_file(APP, default_timeout=TEMPO).run()
    # Fora da sessão do Streamlit (aqui, no teste), vale DB_PATH: aponta para a cópia da sessão.
    monkeypatch.setattr(database, "DB_PATH", _banco_da_sessao())
    return at


@pytest.fixture
def app_local(tmp_path, monkeypatch):
    """Interface fora da demo, com o banco fictício como se fosse o local."""
    banco = tmp_path / "local" / "agenteht.db"
    demo.gerar(banco)
    monkeypatch.setattr(database, "DB_PATH", banco)
    return AppTest.from_file(APP, default_timeout=TEMPO).run()


def _ir(at: AppTest, pagina: str) -> AppTest:
    at.sidebar.radio[0].set_value(pagina).run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def _selectbox(at, rotulo):
    return next(s for s in at.selectbox if s.label == rotulo)


def _botao(at, rotulo):
    return next(b for b in at.button if b.label == rotulo)


# ── Fumaça ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("pagina", PAGINAS)
def test_cada_pagina_abre_sem_erro_e_com_a_faixa_da_demo(app, pagina):
    _ir(app, pagina)
    assert "Demonstração com dados fictícios. Nenhum dado real é armazenado ou enviado." in _textos(app)
    assert not app.error


def test_a_interface_usa_uma_copia_do_banco_da_demo(app, banco_demo):
    sessao = _banco_da_sessao()
    assert sessao != banco_demo and sessao.read_bytes() == banco_demo.read_bytes()


def test_painel_mostra_os_kpis(app):
    metricas = {m.label: m.value for m in app.metric}
    assert metricas["📝 Rascunho"] == "2" and metricas["✅ Aprovada"] == "3" and metricas["🚫 Rejeitada"] == "1"
    resumo = servicos.resumo_painel()
    assert metricas["⚠️ Vencidas"] == str(resumo.vencidas)
    assert metricas["⏳ Pendentes"] == str(resumo.tarefas_por_status["pendente"])
    assert "Últimas atividades" in _textos(app)


def test_nova_reuniao_na_demo_mostra_o_exemplo_sem_upload(app):
    _ir(app, "🎙️ Nova reunião")
    assert "Envio de arquivo indisponível na demonstração" in _textos(app)
    assert not app.get("file_uploader") and not app.text_area
    assert not any(b.label == "Analisar" for b in app.button)

    _botao(app, "Ver resultado de exemplo").click().run()
    textos = _textos(app)
    assert "Cliente Fictício Beta" in textos and "Cotar o servidor de homologação" in textos


# ── Atas ──────────────────────────────────────────────────────────────────


def _abrir_ata(at, ata_id):
    _ir(at, "📋 Atas")
    _selectbox(at, "Abrir a ata").set_value(ata_id).run()
    assert not at.exception, [e.value for e in at.exception]


def test_aprovar_um_rascunho_pela_interface(app):
    rascunho = servicos.listar_atas("rascunho")[0].id
    _abrir_ata(app, rascunho)
    assert "RASCUNHO — aguardando revisão" in _textos(app)

    _botao(app, "✅ Aprovar").click().run()

    textos = _textos(app)
    assert f"Ata #{rascunho} aprovada" in textos
    assert "E-mail não enviado: indisponível na demonstração" in textos
    assert database.buscar_ata(rascunho).status_revisao == "aprovada"


def test_rejeitar_exige_motivo(app):
    rascunho = servicos.listar_atas("rascunho")[0].id
    _abrir_ata(app, rascunho)

    _botao(app, "🚫 Rejeitar").click().run()
    assert "Informe o motivo da rejeição." in _textos(app)
    assert database.buscar_ata(rascunho).status_revisao == "rascunho"

    # Num formulário, o valor só vale no envio: preenche e envia na mesma rodada.
    next(t for t in app.text_area if "Motivo" in t.label).set_value("Ata fictícia com erro")
    _botao(app, "🚫 Rejeitar").click().run()
    assert f"Ata #{rascunho} rejeitada" in _textos(app)
    assert database.buscar_ata(rascunho).status_revisao == "rejeitada"


def test_excluir_indisponivel_na_demo(app):
    ata_id = servicos.listar_atas("aprovada")[0].id
    _abrir_ata(app, ata_id)
    assert "Exclusão indisponível na demonstração" in _textos(app)
    assert _botao(app, "🗑️ Excluir definitivamente").disabled
    assert not any("Digite o número" in t.label for t in app.text_input)


def test_excluir_exige_confirmacao_dupla(app_local):
    app = app_local
    ata_id = servicos.listar_atas("aprovada")[0].id
    _abrir_ata(app, ata_id)
    assert _botao(app, "🗑️ Excluir definitivamente").disabled

    next(c for c in app.checkbox if "definitiva" in c.label).check().run()
    next(t for t in app.text_input if "Digite o número" in t.label).set_value("999").run()
    assert _botao(app, "🗑️ Excluir definitivamente").disabled  # número errado

    next(t for t in app.text_input if "Digite o número" in t.label).set_value(str(ata_id)).run()
    _botao(app, "🗑️ Excluir definitivamente").click().run()

    assert f"Ata #{ata_id} excluída" in _textos(app)
    with pytest.raises(database.AtaNaoEncontradaError):
        database.buscar_ata(ata_id)


# ── Tarefas ───────────────────────────────────────────────────────────────


def test_quadro_e_tabela_de_tarefas(app):
    _ir(app, "✅ Tarefas")
    textos = _textos(app)
    for coluna in ("A fazer", "Em andamento", "Concluído"):
        assert coluna in textos
    assert "ata em rascunho" in textos
    assert "Cartão no Trello" in textos


def test_mudar_status_pela_interface_simula_o_trello(app):
    _ir(app, "✅ Tarefas")
    alvo = next(t for t in servicos.listar_tarefas() if t.trello_card_id and t.status.value == "pendente")
    _selectbox(app, "Tarefa").set_value(alvo.id)
    _selectbox(app, "Novo status").set_value("em_andamento")
    _botao(app, "Mudar status").click().run()

    textos = _textos(app)
    assert f"Tarefa #{alvo.id}: pendente → em_andamento" in textos
    assert "simulação: Trello indisponível na demonstração" in textos
    assert database.buscar_tarefa(alvo.id).status.value == "em_andamento"


def test_simular_followup_mostra_emails_mascarados(app):
    _ir(app, "✅ Tarefas")
    _botao(app, "📬 Simular follow-up").click().run()

    textos = _textos(app)
    assert "***@exemplo.com" in textos
    for email in demo.RESPONSAVEIS_DEMO.values():
        assert email not in textos
    assert "followup" in textos and "limpar-dados --aplicar" in textos


# ── Auditoria e configuração ──────────────────────────────────────────────


def test_verificar_integridade(app):
    _ir(app, "🧾 Auditoria")
    _botao(app, "🔐 Verificar integridade").click().run()

    textos = _textos(app)
    assert "Cadeia íntegra" in textos and "fora desta máquina" in textos
    assert servicos.verificar_auditoria().ultimo_hash in textos


def test_auditoria_sem_conteudo_de_reuniao(app):
    _ir(app, "🧾 Auditoria")
    tabela = app.dataframe[0].value
    detalhes = " ".join(tabela["Detalhes"])
    for trecho in ("Implementar a tela", "Cliente Fictício Alfa"):
        assert trecho not in detalhes


def test_configuracao_na_demo_so_mostra_o_estado_demo(app):
    _ir(app, "⚙️ Configuração e governança")
    textos = _textos(app)
    assert "demo" in textos and "indisponível na demonstração" in textos
    for proibido in ("GEMINI_API_KEY", "TRELLO_", "AGENTEHT_", "FOLLOWUP_", ".env", "data/agenteht.db"):
        assert proibido not in textos


def test_configuracao_nao_mostra_segredos(tmp_path, monkeypatch):
    # Fora da demo (na demo as variáveis nem existem): estado sem valores.
    segredos = {"GEMINI_API_KEY": "chave-gemini-ficticia-123", "TRELLO_TOKEN": "token-trello-ficticio-456",
                "TRELLO_API_KEY": "chave-trello-ficticia-789", "FOLLOWUP_EMAIL_TESTE": "teste@exemplo.com"}
    for nome, valor in segredos.items():
        monkeypatch.setenv(nome, valor)
    at = AppTest.from_file(APP, default_timeout=TEMPO).run()
    _ir(at, "⚙️ Configuração e governança")

    textos = _textos(at)
    for valor in segredos.values():
        assert valor not in textos
    assert "t***@exemplo.com" in textos
    assert "Documento de governança" in textos and "LGPD" in textos
    assert "```mermaid" not in textos


def _guardar_mensagem_com_dados_sensiveis():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path.cwd() / "src"))
    from interface import comum

    comum.guardar_mensagens("teste", [("warning", "falhou para fulano@exemplo.com com token=abc123")])


def test_mensagens_guardadas_no_estado_sao_sanitizadas():
    at = AppTest.from_function(_guardar_mensagem_com_dados_sensiveis, default_timeout=TEMPO).run()
    [(tipo, texto)] = at.session_state["teste"]
    assert tipo == "warning"
    assert "fulano@" not in texto and "f***@exemplo.com" in texto
    assert "abc123" not in texto


# ── Fora do modo demonstração ─────────────────────────────────────────────


def test_sem_demo_a_nova_reuniao_fica_habilitada():
    at = AppTest.from_file(APP, default_timeout=TEMPO).run()
    _ir(at, "🎙️ Nova reunião")
    textos = _textos(at)
    assert "MODO DEMONSTRAÇÃO" not in textos
    assert "cota da API do Gemini" in textos
    assert _botao(at, "Analisar").disabled  # sem arquivo enviado


def test_sem_demo_o_painel_abre_com_o_banco_vazio():
    at = AppTest.from_file(APP, default_timeout=TEMPO).run()
    assert not at.exception
    assert {m.label: m.value for m in at.metric}["📝 Rascunho"] == "0"


# ── Etapa 6c: destinatários ───────────────────────────────────────────────


def _checkbox(at, rotulo):
    return next(c for c in at.checkbox if c.label.startswith(rotulo))


def test_atas_na_demo_nao_edita_destinatarios(app):
    rascunho = servicos.listar_atas("rascunho")[0]
    _abrir_ata(app, rascunho.id)
    assert "Destinatários (3)" in _textos(app)
    assert "Editar destinatários: indisponível na demonstração" in _textos(app)
    assert not any(t.label == "Enviar a ata para" for t in app.text_area)
    with pytest.raises(servicos.OperacaoBloqueadaError):
        servicos.definir_destinatarios(rascunho.id, "nova.pessoa@exemplo.com")


def test_atas_mostra_e_edita_os_destinatarios_do_rascunho(app_local):
    app = app_local
    rascunho = servicos.listar_atas("rascunho")[0]
    _abrir_ata(app, rascunho.id)
    textos = _textos(app)
    assert "Destinatários (3)" in textos and rascunho.destinatarios[0] in textos

    campo = next(t for t in app.text_area if t.label == "Enviar a ata para")
    campo.set_value("nova.pessoa@exemplo.com; outra.pessoa@exemplo.com").run()
    assert "2 destinatário(s) válido(s)" in _textos(app)
    _botao(app, "💾 Salvar destinatários").click().run()

    assert not app.exception
    assert database.buscar_ata(rascunho.id).destinatarios == (
        "nova.pessoa@exemplo.com", "outra.pessoa@exemplo.com")


def test_atas_destinatario_invalido_bloqueia_o_salvamento(app_local):
    app = app_local
    rascunho = servicos.listar_atas("rascunho")[0]
    _abrir_ata(app, rascunho.id)
    next(t for t in app.text_area if t.label == "Enviar a ata para").set_value("sem-arroba").run()
    assert "inválido" in _textos(app)
    assert _botao(app, "💾 Salvar destinatários").disabled


def test_aprovar_em_producao_exige_a_confirmacao(app):
    rascunho = servicos.listar_atas("rascunho")[0].id
    _abrir_ata(app, rascunho)
    _checkbox(app, "Enviar aos destinatários reais").check()
    _botao(app, "✅ Aprovar").click().run()
    assert "Marque a confirmação: 3 pessoa(s)" in _textos(app)
    assert database.buscar_ata(rascunho).status_revisao == "rascunho"

    _checkbox(app, "Enviar aos destinatários reais").check()
    _checkbox(app, "Confirmo: 3 pessoa(s)").check()
    _botao(app, "✅ Aprovar").click().run()
    textos = _textos(app)
    assert database.buscar_ata(rascunho).status_revisao == "aprovada"
    assert "E-mail não enviado: indisponível na demonstração" in textos and "Produção: 3" in textos


def test_reenviar_email_de_ata_aprovada_na_demo(app):
    aprovada = servicos.listar_atas("aprovada")[0].id
    _abrir_ata(app, aprovada)
    assert not any(t.label == "Enviar a ata para" for t in app.text_area)  # só no rascunho
    _botao(app, "📨 Reenviar e-mail").click().run()
    assert "modo demonstração" in _textos(app)
    # Na demo nada chega ao n8n nem vira evento de envio.
    eventos = {r.evento for r in servicos.listar_auditoria(limite=None)}
    assert not eventos & {"email_ata_enviado", "email_ata_falhou", "email_ata_nao_enviado"}


def test_nova_reuniao_tem_destinatarios_e_aprovacao_automatica_desligada():
    at = AppTest.from_file(APP, default_timeout=TEMPO).run()
    _ir(at, "🎙️ Nova reunião")
    campo = next(t for t in at.text_area if t.label == "Enviar a ata para")
    assert not _checkbox(at, "Aprovar e enviar automaticamente").value

    campo.set_value("ana@exemplo.com, bruno@exemplo.com\nANA@exemplo.com").run()
    assert "2 destinatário(s) válido(s) reconhecido(s) (1 repetido(s) ignorado(s))" in _textos(at)

    _checkbox(at, "Aprovar e enviar automaticamente").check().run()
    assert "sem conferência humana" in _textos(at)
    assert not _checkbox(at, "Enviar aos destinatários reais").value

    next(t for t in at.text_area if t.label == "Enviar a ata para").set_value("ana@").run()
    assert "inválido" in _textos(at) and _botao(at, "Analisar").disabled
