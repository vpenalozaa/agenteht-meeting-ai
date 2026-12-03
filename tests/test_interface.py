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
from interface import comum  # noqa: E402

APP = str(RAIZ / "src" / "interface" / "app.py")
# Menu enxuto: 3 principais + 3 em "⚙️ Configurações" (todas as telas de antes continuam).
PAGINAS = [*comum.PRINCIPAIS, *comum.AVANCADAS]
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
    # A tela inicial (Nova ata) não lê o banco: Minhas atas cria a cópia da sessão.
    _ir(at, comum.PAGINA_ATAS)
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
    """Escolhe a página no menu principal ou no bloco "Configurações"."""
    menu = next(r for r in at.sidebar.radio if pagina in r.options)
    menu.set_value(pagina).run()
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


def test_minhas_atas_mostra_o_resumo_compacto(app):
    metricas = {m.label: m.value for m in app.metric}
    resumo = servicos.resumo_painel()
    assert metricas["📝 Para revisar"] == "2" and metricas["✅ Aprovadas"] == "3"
    assert metricas["⚠️ Vencidas"] == str(resumo.vencidas)
    abertas = resumo.tarefas_por_status["pendente"] + resumo.tarefas_por_status["em_andamento"]
    assert metricas["📌 Tarefas em aberto"] == str(abertas)
    # Gráficos e atividade recente: num bloco recolhido.
    assert any(e.label == "📊 Ver gráficos e atividade recente" for e in app.expander)
    assert "Atividade recente" in _textos(app)


def _passo_atual(at) -> int:
    html = next(str(m.value) for m in at.markdown if "ah-passos" in str(m.value))
    return int(html.split("passo ", 1)[1].split(" de", 1)[0])


def test_nova_ata_na_demo_mostra_o_exemplo_sem_upload(app):
    _ir(app, comum.PAGINA_NOVA_ATA)
    assert _passo_atual(app) == 1
    assert "o envio de arquivo está desligado" in _textos(app)
    assert not app.get("file_uploader") and not app.text_area
    assert not any(b.label == "Gerar ata" for b in app.button)

    _botao(app, "🧪 Usar reunião de exemplo").click().run()
    assert not app.exception
    assert _passo_atual(app) == 3
    textos = _textos(app)
    assert "Cliente Fictício Beta" in textos and "Cotar o servidor de homologação" in textos
    # Nas demos não há aprovação: "Baixar ata" é o principal.
    [baixar] = [b for b in app.get("download_button") if b.proto.label == "⬇️ Baixar ata"]
    assert baixar.proto.type == "primary"
    assert not any(b.label == "✅ Aprovar ata" for b in app.button)


# ── Atas ──────────────────────────────────────────────────────────────────


def _abrir_ata(at, ata_id):
    _ir(at, comum.PAGINA_ATAS)
    _selectbox(at, "Abrir a ata").set_value(ata_id).run()
    assert not at.exception, [e.value for e in at.exception]


def test_aprovar_um_rascunho_pela_interface(app):
    rascunho = servicos.listar_atas("rascunho")[0].id
    _abrir_ata(app, rascunho)
    assert "RASCUNHO — aguardando revisão" in _textos(app)

    _botao(app, "✅ Aprovar ata").click().run()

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
    _ir(app, comum.PAGINA_FOLLOWUP)
    _botao(app, "📬 Simular follow-up").click().run()

    textos = _textos(app)
    assert "***@exemplo.com" in textos
    for email in demo.RESPONSAVEIS_DEMO.values():
        assert email not in textos
    assert "rotina agendada do follow-up" in textos and "python" not in textos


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
    _ir(app, comum.PAGINA_GOVERNANCA)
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
    _ir(at, comum.PAGINA_GOVERNANCA)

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


def test_sem_demo_a_nova_ata_e_a_tela_inicial_e_fica_habilitada():
    at = AppTest.from_file(APP, default_timeout=TEMPO).run()
    assert not at.exception
    assert [t.value for t in at.title][0] == "Nova ata"  # tela inicial
    textos = _textos(at)
    assert "MODO DEMONSTRAÇÃO" not in textos
    assert "cota do Gemini" in textos and "MB" in textos  # formatos e limite visíveis
    assert at.file_uploader
    assert _botao(at, "Gerar ata").disabled  # sem arquivo enviado
    assert not _botao(at, "🧪 Usar reunião de exemplo").disabled


def test_sem_demo_minhas_atas_vazia_tem_botao_para_a_primeira_reuniao():
    at = AppTest.from_file(APP, default_timeout=TEMPO).run()
    _ir(at, comum.PAGINA_ATAS)
    assert "Nenhuma ata ainda" in _textos(at) and not at.metric
    _botao(at, "🎙️ Enviar primeira reunião").click().run()
    assert not at.exception
    assert [t.value for t in at.title][0] == "Nova ata"
    assert at.sidebar.radio[0].value == comum.PAGINA_NOVA_ATA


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
    _botao(app, "✅ Aprovar ata").click().run()
    assert "Marque a confirmação: 3 pessoa(s)" in _textos(app)
    assert database.buscar_ata(rascunho).status_revisao == "rascunho"

    _checkbox(app, "Enviar aos destinatários reais").check()
    _checkbox(app, "Confirmo: 3 pessoa(s)").check()
    _botao(app, "✅ Aprovar ata").click().run()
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


def test_nova_ata_tem_destinatarios_e_aprovacao_automatica_desligada():
    at = AppTest.from_file(APP, default_timeout=TEMPO).run()
    _ir(at, comum.PAGINA_NOVA_ATA)
    campo = next(t for t in at.text_area if t.label == "Enviar a ata para")
    assert not _checkbox(at, "Aprovar e enviar automaticamente").value

    campo.set_value("ana@exemplo.com, bruno@exemplo.com\nANA@exemplo.com").run()
    assert "2 destinatário(s) válido(s) reconhecido(s) (1 repetido(s) ignorado(s))" in _textos(at)

    _checkbox(at, "Aprovar e enviar automaticamente").check().run()
    assert "sem conferência humana" in _textos(at)
    assert not _checkbox(at, "Enviar aos destinatários reais").value

    next(t for t in at.text_area if t.label == "Enviar a ata para").set_value("ana@").run()
    assert "inválido" in _textos(at) and _botao(at, "Gerar ata").disabled


# ── Redesenho: menu, passos, botões principais, exemplo ───────────────────


def test_menu_enxuto_com_configuracoes_recolhidas():
    at = AppTest.from_file(APP, default_timeout=TEMPO).run()
    principal, avancado = at.sidebar.radio
    assert list(principal.options) == list(comum.PRINCIPAIS)
    assert list(avancado.options) == list(comum.AVANCADAS) and avancado.value is None
    [configuracoes] = [e for e in at.sidebar.expander if e.label == "⚙️ Configurações"]
    assert not configuracoes.proto.expanded  # recolhido
    _ir(at, comum.PAGINA_AUDITORIA)
    principal, avancado = at.sidebar.radio
    assert principal.value is None and avancado.value == comum.PAGINA_AUDITORIA
    assert [t.value for t in at.title][0] == "Auditoria"


def test_usar_exemplo_mostra_ata_pronta_sem_chamar_a_api(monkeypatch):
    monkeypatch.setattr(servicos, "analisar_arquivo",
                        lambda *a, **k: pytest.fail("o exemplo pronto não pode chamar a análise"))
    at = AppTest.from_file(APP, default_timeout=TEMPO).run()
    _botao(at, "🧪 Usar reunião de exemplo").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert _passo_atual(at) == 3
    textos = _textos(at)
    assert "Cliente Fictício Beta" in textos and "nada foi analisado" in textos
    abas = [a.label for a in at.tabs]
    for aba in ("📝 Resumo", "🎙️ Transcrição", "📄 Ata em HTML"):
        assert aba in abas
    assert any(a.startswith(p) for p in ("🎯 Decisões", "✅ Tarefas", "⚠️ Riscos", "❓ Perguntas em aberto")
               for a in abas)
    [baixar] = [b for b in at.get("download_button") if b.proto.label == "⬇️ Baixar ata"]
    assert baixar.proto.type == "primary"
    assert "RESUMO" in "\n".join(str(c.value) for c in at.code)  # texto para copiar
    _botao(at, "↩️ Enviar outra reunião").click().run()
    assert _passo_atual(at) == 1


def test_analisar_o_exemplo_de_verdade_usa_a_analise(app_local, monkeypatch):
    rascunho = servicos.listar_atas("rascunho")[0]
    chamadas = []

    def analisar(nome, conteudo, *args, **kwargs):
        chamadas.append(nome)
        return servicos.ResultadoAnalise(rascunho.ata, rascunho.id, "rascunho", transcricao=conteudo.decode())

    monkeypatch.setattr(servicos, "analisar_arquivo", analisar)
    at = app_local
    next(t for t in at.toggle if t.label.startswith("Analisar o exemplo de verdade")).set_value(True).run()
    _botao(at, "🧪 Usar reunião de exemplo").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert chamadas == ["reuniao_exemplo.txt"]
    assert _passo_atual(at) == 3
    # Interface local: "Aprovar ata" é o principal e "Baixar ata", o secundário.
    assert _botao(at, "✅ Aprovar ata").proto.type == "primary"
    [baixar] = [b for b in at.get("download_button") if b.proto.label == "⬇️ Baixar ata"]
    assert baixar.proto.type == "secondary"
    assert any(a.label == "🎙️ Transcrição" for a in at.tabs)


def test_minhas_atas_botao_principal_conforme_o_status(app):
    rascunho = servicos.listar_atas("rascunho")[0].id
    _abrir_ata(app, rascunho)
    assert _botao(app, "✅ Aprovar ata").proto.type == "primary"
    assert [b.proto.type for b in app.get("download_button") if b.proto.label == "⬇️ Baixar ata"] == ["secondary"]
    aprovada = servicos.listar_atas("aprovada")[0].id
    _selectbox(app, "Abrir a ata").set_value(aprovada).run()
    assert not any(b.label == "✅ Aprovar ata" for b in app.button)
    assert [b.proto.type for b in app.get("download_button") if b.proto.label == "⬇️ Baixar ata"] == ["primary"]


def test_previa_da_ata_isolada_em_iframe_data_url(app):
    aprovada = servicos.listar_atas("aprovada")[0].id
    _abrir_ata(app, aprovada)
    [quadro] = app.get("iframe")
    assert quadro.proto.src.startswith("data:text/html;charset=utf-8;base64,")
    assert not quadro.proto.srcdoc  # nunca srcdoc (mesma origem do app)


def test_passos_tem_o_atual_marcado_e_contraste_nos_dois_temas():
    from interface import tema

    html = tema.passos(2)
    assert html.count('aria-current="step"') == 1 and "passo 2 de 3" in html
    assert "ah-passo--feito" in html and "ah-passo--proximo" in html
    for paleta in (tema.ESCURO, tema.CLARO):
        assert tema.contraste(paleta.fundo, paleta.primaria) >= 4.5  # número do passo atual
        assert tema.contraste(paleta.texto_suave, paleta.superficie) >= 4.5  # passos seguintes


def test_banner_da_demo_fica_fixo_ao_rolar():
    # O sticky precisa estar no contêiner do Streamlit (o pai dele é a coluna da
    # página); no próprio banner não teria efeito. No celular, abaixo da barra opaca.
    from interface import tema

    css = tema.css(tema.ESCURO)
    base = css.split("@media (max-width: 760px)", 1)[0]
    assert '[data-testid="stElementContainer"]:has(.ah-faixa-demo){\n  position:sticky;top:.5rem;' in base
    celular = css.split("@media (max-width: 760px)", 1)[1]
    assert '[data-testid="stElementContainer"]:has(.ah-faixa-demo){top:4.4rem;}' in celular
    assert ".block-container{padding-top:4.9rem;}" in celular


# ── Textos sem código: nada de comandos, caminhos, variáveis, URLs ou n8n ──

import re  # noqa: E402

_CODIGO = re.compile(
    r"python |src/|docs/|config/|output/|transcricoes/|data/|\.env\b|\.py\b|127\.0\.0\.1|https?://|"
    r"limpar-dados|--[a-z]|\bn8n\b|\b[A-Z][A-Z0-9]*_[A-Z0-9_]{2,}\b")


def _tudo_na_tela(at: AppTest) -> str:
    """Textos visíveis, rótulos e ajudas dos widgets, da página e da lateral."""
    partes = [_textos(at)]
    for grupo in (at, at.sidebar):
        partes += [str(m.value) for m in grupo.markdown] + [str(c.value) for c in grupo.caption]
    for tipo in ("button", "checkbox", "toggle", "text_area", "text_input", "selectbox", "date_input",
                 "file_uploader", "download_button", "expander", "tabs", "metric"):
        for w in at.get(tipo):
            for campo in ("label", "help"):
                partes.append(str(getattr(w.proto, campo, "") or ""))
    return "\n".join(partes)


def _sem_codigo(at: AppTest, onde: str) -> None:
    # Só o que o usuário lê: as tags e classes do HTML dos componentes não aparecem na tela.
    texto = re.sub(r"<[^>]+>", " ", _tudo_na_tela(at))
    # Na tabela de tarefas o link do cartão aparece como "abrir" (LinkColumn); o endereço
    # do Trello só está nos dados por trás da coluna.
    texto = re.sub(r"https://trello\.com/[^,\s]+", "abrir", texto)
    achados = sorted({m.group() for m in _CODIGO.finditer(texto)})
    assert not achados, (onde, achados)


@pytest.mark.parametrize("modo", ["demo", "local"])
def test_nenhuma_tela_mostra_codigo(modo, request):
    at = request.getfixturevalue("app" if modo == "demo" else "app_local")
    for pagina in PAGINAS:
        _ir(at, pagina)
        _sem_codigo(at, f"{modo}: {pagina}")
    # Telas com ações abertas: ata em rascunho, exemplo pronto, simulações.
    _abrir_ata(at, servicos.listar_atas("rascunho")[0].id)
    _sem_codigo(at, f"{modo}: rascunho aberto")
    _ir(at, comum.PAGINA_NOVA_ATA)
    _botao(at, "🧪 Usar reunião de exemplo").click().run()
    _sem_codigo(at, f"{modo}: exemplo pronto")
    _ir(at, comum.PAGINA_FOLLOWUP)
    _botao(at, "📬 Simular follow-up").click().run()
    _sem_codigo(at, f"{modo}: follow-up simulado")


def test_lateral_local_sem_a_mensagem_tecnica():
    at = AppTest.from_file(APP, default_timeout=TEMPO).run()
    lateral = "\n".join(str(c.value) for c in at.sidebar.caption)
    assert "127.0.0.1" not in lateral and "linha de comando" not in lateral
    assert "Seus dados ficam neste computador" in _textos(at)


@pytest.mark.parametrize("bruto, limpo", [
    ("Configure TRELLO_LISTA_EM_ANDAMENTO no .env para mover o cartão.", "Falta concluir a configuração do Trello."),
    ("Nenhum endereço de teste (AGENTEHT_EMAIL_TESTE ou FOLLOWUP_EMAIL_TESTE no .env). Use produção.",
     "Nenhum endereço de teste. Use produção."),
    ("E-mail não disparado: não houve conexão com http://127.0.0.1:5678/webhook/nova-ata (o n8n está rodando?).",
     "E-mail não disparado: não houve conexão com o serviço de envio."),
    ("Faltam listas (use: python src/main.py trello quadros).", "Faltam listas."),
    ("o n8n respondeu com o erro HTTP 500", "o serviço de e-mail respondeu com o erro HTTP 500"),
    ("Teste: 1 e-mail para t***@exemplo.com (ata #3).", "Teste: 1 e-mail para t***@exemplo.com (ata #3)."),
])
def test_mensagens_tecnicas_viram_texto_simples(bruto, limpo):
    assert comum.para_tela(bruto) == limpo
