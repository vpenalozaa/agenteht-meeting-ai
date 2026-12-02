"""Etapa 6c: destinatários da ata digitados por reunião e envio seguro.

Sem rede (conftest bloqueia): o webhook do n8n é sempre um falso. Só e-mails
@exemplo.com.
"""

import json
import sqlite3
import sys
from pathlib import Path

import pytest
import requests

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import auditoria  # noqa: E402
import database  # noqa: E402
import demo  # noqa: E402
import destinatarios  # noqa: E402
import exportar_html  # noqa: E402
import main  # noqa: E402
import notificacao  # noqa: E402
import revisao  # noqa: E402
import servicos  # noqa: E402
from models import Ata, Tarefa  # noqa: E402

ANA, BRUNO, CAIO = "ana.souza@exemplo.com", "bruno.lima@exemplo.com", "caio.reis@exemplo.com"
TESTE = "teste@exemplo.com"
TRANSCRICAO = "Ana: vamos fechar o contrato.\nBruno: eu reviso até sexta."


class _N8n:
    def __init__(self, falhar=False):
        self.chamadas, self.falhar = [], falhar

    def post(self, url, json=None, timeout=None, **kwargs):
        self.chamadas.append(json)
        if self.falhar:
            raise requests.ConnectionError("recusada")
        resposta = requests.Response()
        resposta.status_code = 200
        return resposta


@pytest.fixture
def n8n(monkeypatch):
    falso = _N8n()
    monkeypatch.setattr(requests, "post", falso.post)
    return falso


def _ata(tipo="Alinhamento semanal") -> Ata:
    return Ata(tipo_reuniao=tipo, resumo="Resumo fictício.", data_reuniao="24/11/2026",
               tarefas=[Tarefa(tarefa="Revisar contrato", responsavel="Bruno Lima")])


def _rascunho(transcricao=TRANSCRICAO, emails=None) -> int:
    ata_id = database.salvar_ata(_ata(), "reuniao.txt", transcricao=transcricao, revisao=True,
                                 ao_gravar=revisao.auditar_gravacao)
    if emails is not None:
        revisao.definir_destinatarios(ata_id, emails, "Revisora", na_criacao=True)
    return ata_id


def _textos_registrados() -> str:
    """Tudo o que foi gravado na auditoria e no log de e-mail."""
    linhas = [json.dumps(r.detalhes, ensure_ascii=False) for r in auditoria.listar(limite=None)]
    log = database.DB_PATH.parent / "email_ata.log"
    if log.is_file():
        linhas.append(log.read_text(encoding="utf-8"))
    return "\n".join(linhas)


# ── Validação ─────────────────────────────────────────────────────────────


def test_aceita_virgula_ponto_e_virgula_e_quebra_de_linha():
    texto = f" Ana.Souza@Exemplo.com , {BRUNO};\n{CAIO}\r\n\n;, "
    assert destinatarios.validar(texto) == [ANA, BRUNO, CAIO]


def test_minusculas_e_duplicatas_removidas_na_ordem():
    leitura = destinatarios.ler(f"{BRUNO}, {ANA}, BRUNO.LIMA@EXEMPLO.COM, {ANA}")
    assert leitura.validos == [BRUNO, ANA] and leitura.duplicados == 2 and leitura.ok


def test_lista_vazia_e_valida():
    assert destinatarios.validar("") == [] and destinatarios.validar(None) == []
    assert destinatarios.validar(" ,; \n") == []


@pytest.mark.parametrize("invalido", [
    "ana", "ana@", "@exemplo.com", "ana@exemplo", "ana@@exemplo.com", "ana souza@exemplo.com",
    ".ana@exemplo.com", "ana.@exemplo.com", "ana..souza@exemplo.com", "ana@exemplo..com",
    "ana@-exemplo.com", "ana@exemplo.c",
])
def test_rejeita_formato_invalido_com_mensagem_clara(invalido):
    with pytest.raises(destinatarios.DestinatariosError, match="inválido") as erro:
        destinatarios.validar(f"{ANA}, {invalido}")
    assert "nome@exemplo.com" in str(erro.value)


def test_mensagem_de_erro_nao_mostra_o_email_inteiro():
    with pytest.raises(destinatarios.DestinatariosError) as erro:
        destinatarios.validar("fulano.de.tal@exemplo")
    assert "fulano.de.tal" not in str(erro.value) and "f***" in str(erro.value)


def test_limite_de_20_destinatarios():
    vinte = [f"pessoa{i}@exemplo.com" for i in range(20)]
    assert len(destinatarios.validar(vinte)) == 20
    with pytest.raises(destinatarios.DestinatariosError, match="limite é 20"):
        destinatarios.validar(vinte + ["mais.um@exemplo.com"])
    # Duplicatas não contam para o limite.
    assert len(destinatarios.validar(vinte + [vinte[0].upper()])) == 20


# ── Migração ──────────────────────────────────────────────────────────────


def test_migracao_faz_backup_e_atas_antigas_ficam_sem_destinatarios():
    ata_id = _rascunho()
    with sqlite3.connect(database.DB_PATH) as conexao:
        conexao.execute("ALTER TABLE reunioes DROP COLUMN destinatarios")
    backups = database.DB_PATH.parent / "backups"
    antes = set(backups.glob("*.db")) if backups.is_dir() else set()

    database.inicializar_banco()

    novos = set(backups.glob("*_antes_migracao.db")) - antes
    assert len(novos) == 1
    with sqlite3.connect(next(iter(novos))) as copia:  # o backup é do banco antigo
        assert "destinatarios" not in {c[1] for c in copia.execute("PRAGMA table_info(reunioes)")}
    assert database.buscar_ata(ata_id).destinatarios == ()
    with sqlite3.connect(database.DB_PATH) as conexao:
        assert conexao.execute("SELECT destinatarios FROM reunioes").fetchone()[0] == "[]"


def test_sem_migracao_pendente_nao_faz_backup():
    _rascunho()
    database.inicializar_banco()
    backups = database.DB_PATH.parent / "backups"
    assert not backups.is_dir() or not list(backups.glob("*.db"))


def test_json_invalido_na_coluna_vale_como_lista_vazia():
    ata_id = _rascunho()
    with sqlite3.connect(database.DB_PATH) as conexao:
        conexao.execute("UPDATE reunioes SET destinatarios = 'não é json'")
    assert database.buscar_ata(ata_id).destinatarios == ()


# ── Edição ────────────────────────────────────────────────────────────────


def test_edicao_no_rascunho_valida_grava_e_audita_mascarado():
    ata_id = _rascunho()
    registro = servicos.definir_destinatarios(ata_id, f"{ANA}; {BRUNO}", "Revisora")

    assert registro.destinatarios == (ANA, BRUNO)
    [evento] = auditoria.listar(evento=auditoria.DESTINATARIOS_ALTERADOS)
    assert evento.detalhes["antes"] == 0 and evento.detalhes["depois"] == 2
    assert evento.detalhes["destinatarios_mascarados"] == ["a***@exemplo.com", "b***@exemplo.com"]
    assert ANA not in _textos_registrados() and BRUNO not in _textos_registrados()


def test_edicao_invalida_nao_grava_nada():
    ata_id = _rascunho(emails=[ANA])
    with pytest.raises(servicos.ServicoError, match="inválido"):
        servicos.definir_destinatarios(ata_id, f"{BRUNO}, sem-arroba")
    assert database.buscar_ata(ata_id).destinatarios == (ANA,)


def test_nao_edita_destinatarios_de_ata_aprovada_ou_rejeitada():
    aprovada = _rascunho(emails=[ANA])
    revisao.aprovar(aprovada, "Revisora")
    with pytest.raises(database.RevisaoError, match="rascunho"):
        servicos.definir_destinatarios(aprovada, BRUNO)

    rejeitada = _rascunho("Caio: outra reunião.\nAna: ok.", emails=[ANA])
    revisao.rejeitar(rejeitada, "Motivo fictício", "Revisora", sincronizar=lambda t: None)
    with pytest.raises(database.RevisaoError):
        revisao.definir_destinatarios(rejeitada, BRUNO, na_criacao=True)
    assert database.buscar_ata(aprovada).destinatarios == (ANA,)


# ── Plano de envio ────────────────────────────────────────────────────────


def _config(teste=TESTE, padrao=None, variavel="AGENTEHT_EMAIL_TESTE"):
    return notificacao.ConfigEnvio(teste, variavel if teste else None, padrao)


def test_modo_teste_redireciona_tudo_e_o_assunto_mostra_os_reais_mascarados():
    plano = notificacao.planejar_envio([ANA, BRUNO, CAIO], _ata(), config=_config())

    assert plano.modo == "teste" and plano.enviar_para == (TESTE,)
    assert plano.assunto.startswith("[TESTE] Ata de Reunião — Alinhamento semanal")
    assert "a***@exemplo.com, b***@exemplo.com, c***@exemplo.com" in plano.assunto
    assert ANA not in plano.assunto and ANA not in plano.descricao()


def test_sem_endereco_de_teste_e_sem_producao_nada_e_enviado():
    plano = notificacao.planejar_envio([ANA], _ata(), config=_config(teste=None))
    assert not plano.enviar and "AGENTEHT_EMAIL_TESTE" in plano.motivo and "produção" in plano.motivo


def test_endereco_de_teste_invalido_nao_envia():
    plano = notificacao.planejar_envio([ANA], _ata(), config=_config(teste="nao-e-email"))
    assert not plano.enviar and "não é um e-mail válido" in plano.motivo


def test_producao_envia_a_cada_destinatario_real():
    plano = notificacao.planejar_envio([ANA, BRUNO], _ata(), producao=True, config=_config())
    assert plano.modo == "producao" and plano.enviar_para == (ANA, BRUNO)
    assert plano.assunto == "Ata de Reunião — Alinhamento semanal (24/11/2026)"


def test_sem_destinatarios_e_sem_padrao_nada_e_enviado():
    plano = notificacao.planejar_envio([], _ata(), config=_config())
    assert not plano.enviar and "não tem destinatários" in plano.motivo


def test_padrao_antigo_so_vale_sem_destinatarios_e_em_modo_teste():
    padrao = "voce@exemplo.com"
    sem_lista = notificacao.planejar_envio([], _ata(), config=_config(padrao=padrao))
    assert sem_lista.modo == "teste" and sem_lista.enviar_para == (TESTE,)
    assert sem_lista.reais == (padrao,) and sem_lista.usa_padrao_legado

    com_lista = notificacao.planejar_envio([ANA], _ata(), config=_config(padrao=padrao))
    assert com_lista.reais == (ANA,) and not com_lista.usa_padrao_legado

    producao = notificacao.planejar_envio([], _ata(), producao=True, config=_config(padrao=padrao))
    assert not producao.enviar and "só vale em modo teste" in producao.motivo


def test_followup_email_teste_e_a_alternativa(monkeypatch):
    monkeypatch.setenv("FOLLOWUP_EMAIL_TESTE", "Follow@Exemplo.com")
    config = notificacao.carregar_config()
    assert config.email_teste == "follow@exemplo.com" and config.variavel_teste == "FOLLOWUP_EMAIL_TESTE"
    monkeypatch.setenv("AGENTEHT_EMAIL_TESTE", TESTE)
    assert notificacao.carregar_config().email_teste == TESTE


# ── Envio pelo serviço ────────────────────────────────────────────────────


def test_aprovar_em_modo_teste_manda_o_payload_esperado(monkeypatch, n8n):
    monkeypatch.setenv("AGENTEHT_EMAIL_TESTE", TESTE)
    ata_id = _rascunho(emails=[ANA, BRUNO])

    resultado = servicos.aprovar_ata(ata_id, "Revisora")

    assert resultado.email.ok
    [payload] = n8n.chamadas
    assert set(payload) == {"arquivo", "assunto", "destinatarios", "modo"}
    assert payload["destinatarios"] == [TESTE] and payload["modo"] == "teste"
    assert (Path(servicos.privacidade.PASTA_SAIDA) / payload["arquivo"]).is_file()
    assert "a***@exemplo.com, b***@exemplo.com" in payload["assunto"]


def test_sem_endereco_de_teste_aprovar_nao_chama_o_n8n_e_explica(n8n):
    ata_id = _rascunho(emails=[ANA])

    resultado = servicos.aprovar_ata(ata_id, "Revisora")

    assert n8n.chamadas == [] and not resultado.email.ok
    assert "modo teste" in resultado.email.mensagem
    assert database.buscar_ata(ata_id).status_revisao == "aprovada"
    [evento] = auditoria.listar(evento=auditoria.EMAIL_ATA_NAO_ENVIADO)
    assert evento.detalhes["destinatarios"] == 1


def test_producao_exige_confirmar_o_numero_de_destinatarios(monkeypatch, n8n):
    monkeypatch.setenv("AGENTEHT_EMAIL_TESTE", TESTE)
    ata_id = _rascunho(emails=[ANA, BRUNO])

    for confirmacao in (None, 1, 3):
        with pytest.raises(servicos.ServicoError, match="2 pessoa"):
            servicos.aprovar_ata(ata_id, "Revisora", producao=True, confirmar_total=confirmacao)
    assert database.buscar_ata(ata_id).status_revisao == "rascunho" and n8n.chamadas == []

    resultado = servicos.aprovar_ata(ata_id, "Revisora", producao=True, confirmar_total=2)

    assert resultado.email.ok
    [payload] = n8n.chamadas
    assert payload["modo"] == "producao" and payload["destinatarios"] == [ANA, BRUNO]
    assert not payload["assunto"].startswith("[TESTE]")


def test_producao_sem_destinatarios_e_recusada(n8n):
    ata_id = _rascunho()
    with pytest.raises(servicos.ServicoError, match="não tem destinatários"):
        servicos.aprovar_ata(ata_id, producao=True, confirmar_total=0)
    assert database.buscar_ata(ata_id).status_revisao == "rascunho"


def test_envio_auditado_e_logado_so_com_contagem_e_mascarados(monkeypatch, n8n):
    monkeypatch.setenv("AGENTEHT_EMAIL_TESTE", TESTE)
    ata_id = _rascunho(emails=[ANA, BRUNO, CAIO])

    servicos.aprovar_ata(ata_id, "Revisora", producao=True, confirmar_total=3)

    [evento] = auditoria.listar(evento=auditoria.EMAIL_ATA_ENVIADO)
    assert evento.entidade_id == ata_id
    assert evento.detalhes["destinatarios"] == 3 and evento.detalhes["modo"] == "producao"
    assert evento.detalhes["enviados_para"] == ["a***@exemplo.com", "b***@exemplo.com", "c***@exemplo.com"]
    log = (database.DB_PATH.parent / "email_ata.log").read_text(encoding="utf-8")
    assert f"ata={ata_id}" in log and "enviado" in log and "destinatarios=3" in log
    registrado = _textos_registrados()
    for email in (ANA, BRUNO, CAIO, TESTE):
        assert email not in registrado


def test_falha_no_n8n_e_auditada_sem_desfazer(monkeypatch):
    monkeypatch.setenv("AGENTEHT_EMAIL_TESTE", TESTE)
    monkeypatch.setattr(requests, "post", _N8n(falhar=True).post)
    ata_id = _rascunho(emails=[ANA])

    resultado = servicos.aprovar_ata(ata_id)

    assert not resultado.email.ok and "conexão" in resultado.email.mensagem
    [falha] = auditoria.listar(evento=auditoria.EMAIL_ATA_FALHOU)
    assert falha.detalhes["enviados_para"] == ["t***@exemplo.com"]
    assert database.buscar_ata(ata_id).status_revisao == "aprovada"


# ── Reenvio ───────────────────────────────────────────────────────────────


def test_reenviar_ata_aprovada_e_auditado_como_reenvio(monkeypatch, n8n):
    monkeypatch.setenv("AGENTEHT_EMAIL_TESTE", TESTE)
    ata_id = _rascunho(emails=[ANA])
    servicos.aprovar_ata(ata_id, "Revisora")

    efeito = servicos.reenviar_email(ata_id, por="Revisora")

    assert efeito.ok and len(n8n.chamadas) == 2
    origens = [r.detalhes["origem"] for r in auditoria.listar(evento=auditoria.EMAIL_ATA_ENVIADO)]
    assert sorted(origens) == ["aprovacao", "reenvio"]
    reenvio = next(r for r in auditoria.listar(evento=auditoria.EMAIL_ATA_ENVIADO)
                   if r.detalhes["origem"] == "reenvio")
    assert reenvio.detalhes["por"] == "Revisora"


def test_reenvio_tem_os_mesmos_cuidados(monkeypatch, n8n):
    monkeypatch.setenv("AGENTEHT_EMAIL_TESTE", TESTE)
    rascunho = _rascunho(emails=[ANA])
    with pytest.raises(servicos.ServicoError, match="Só uma ata aprovada"):
        servicos.reenviar_email(rascunho)

    revisao.aprovar(rascunho, "Revisora")
    with pytest.raises(servicos.ServicoError, match="Confirme"):
        servicos.reenviar_email(rascunho, producao=True)
    assert n8n.chamadas == []

    servicos.reenviar_email(rascunho, producao=True, confirmar_total=1)
    assert n8n.chamadas[0]["destinatarios"] == [ANA]


# ── Aprovação automática na criação ───────────────────────────────────────


@pytest.fixture
def agente_falso(monkeypatch):
    """O agente grava a ata como o real (rascunho com a revisão ligada)."""
    import agent

    def analisar(texto, arquivo_origem="<sem arquivo>", **kwargs):
        ata = _ata()
        database.salvar_ata(ata, arquivo_origem, transcricao=texto, revisao=revisao.revisao_ligada(),
                            ao_gravar=revisao.auditar_gravacao)
        return ata

    monkeypatch.setattr(agent, "analisar_reuniao", analisar)


def test_analise_grava_os_destinatarios_e_continua_rascunho(agente_falso, n8n):
    resultado = servicos.analisar_arquivo("reuniao.txt", TRANSCRICAO.encode(),
                                          destinatarios=f"{ANA}\n{BRUNO}")

    assert resultado.status_revisao == "rascunho" and resultado.aprovacao is None
    assert database.buscar_ata(resultado.ata_id).destinatarios == (ANA, BRUNO)
    assert n8n.chamadas == []


def test_analise_com_destinatario_invalido_nem_chama_o_gemini(monkeypatch):
    import agent

    monkeypatch.setattr(agent, "analisar_reuniao", lambda *a, **k: pytest.fail("chamou o Gemini"))
    with pytest.raises(servicos.ServicoError, match="inválido"):
        servicos.analisar_arquivo("reuniao.txt", TRANSCRICAO.encode(), destinatarios="ana@")


def test_aprovar_e_enviar_automaticamente_e_auditado(monkeypatch, agente_falso, n8n):
    monkeypatch.setenv("AGENTEHT_EMAIL_TESTE", TESTE)

    resultado = servicos.analisar_arquivo("reuniao.txt", TRANSCRICAO.encode(), destinatarios=ANA,
                                          aprovar_e_enviar=True, por="Usuária")

    registro = database.buscar_ata(resultado.ata_id)
    assert registro.status_revisao == "aprovada"
    assert registro.revisada_por == "automático, sem revisão humana (pedido por Usuária)"
    [aprovacao] = auditoria.listar(evento=auditoria.ATA_APROVADA)
    assert aprovacao.detalhes["automatica"] is True and aprovacao.detalhes["pula_revisao"] is True
    assert resultado.aprovacao.email.ok and n8n.chamadas[0]["modo"] == "teste"


def test_aprovar_e_enviar_em_producao_exige_confirmacao_antes_do_gemini(monkeypatch):
    import agent

    monkeypatch.setattr(agent, "analisar_reuniao", lambda *a, **k: pytest.fail("chamou o Gemini"))
    with pytest.raises(servicos.ServicoError, match="Confirme"):
        servicos.analisar_arquivo("reuniao.txt", TRANSCRICAO.encode(), destinatarios=ANA,
                                  aprovar_e_enviar=True, producao=True)


# ── Modo demonstração ─────────────────────────────────────────────────────


@pytest.fixture
def banco_demo(tmp_path):
    banco = tmp_path / "demo" / "demo.db"
    demo.gerar(banco)
    demo.ativar(banco)
    return banco


def test_demo_nao_envia_e_mostra_a_simulacao(monkeypatch, banco_demo):
    monkeypatch.setenv("AGENTEHT_EMAIL_TESTE", TESTE)
    monkeypatch.setattr(requests, "post", lambda *a, **k: pytest.fail("chamou o n8n na demo"))
    rascunho = servicos.listar_atas("rascunho")[0]
    total = len(rascunho.destinatarios)
    assert total == 3

    resultado = servicos.aprovar_ata(rascunho.id, "Revisora", producao=True, confirmar_total=total)

    assert resultado.email.simulado and "modo demonstração" in resultado.email.mensagem
    assert "Simulação — Produção: 3 destinatário(s)" in resultado.email.mensagem
    assert "@exemplo.com" in resultado.email.mensagem and rascunho.destinatarios[0] not in resultado.email.mensagem
    assert not list(banco_demo.parent.glob("*.html"))
    efeito = servicos.reenviar_email(rascunho.id)
    assert efeito.simulado and "Modo teste" in efeito.mensagem


# ── CLI ───────────────────────────────────────────────────────────────────


@pytest.fixture
def cli(tmp_path, monkeypatch, n8n):
    transcricao = tmp_path / "reuniao.txt"
    transcricao.write_text(TRANSCRICAO, encoding="utf-8")
    saida = tmp_path / "output"

    def analisar(texto, arquivo_origem="<sem arquivo>", **kwargs):
        ata = _ata()
        database.salvar_ata(ata, arquivo_origem, transcricao=texto.strip(),
                            revisao=revisao.revisao_ligada(), ao_gravar=revisao.auditar_gravacao)
        return ata

    monkeypatch.setattr(main, "analisar_reuniao", analisar)
    monkeypatch.setattr(main, "salvar_html", lambda ata, nome, rascunho=False:
                        exportar_html.salvar_html(ata, nome, saida, rascunho=rascunho))
    monkeypatch.setattr(main.requests, "post", n8n.post)
    monkeypatch.setattr(sys, "argv", ["main.py", str(transcricao), "--html"])
    return transcricao


def _id_unico():
    [registro] = database.listar_atas()
    return registro.id


def test_cli_para_grava_os_destinatarios(cli, capsys):
    sys.argv += ["--para", f"{ANA},{BRUNO};{ANA.upper()}"]
    assert main.main() == 0
    assert database.buscar_ata(_id_unico()).destinatarios == (ANA, BRUNO)
    assert "2 destinatário(s) gravado(s)" in capsys.readouterr().out


def test_cli_para_invalido_para_antes_da_analise(cli, monkeypatch, capsys):
    monkeypatch.setattr(main, "analisar_reuniao", lambda *a, **k: pytest.fail("chamou o Gemini"))
    sys.argv += ["--para", f"{ANA},ninguem"]
    with pytest.raises(SystemExit) as saida:
        main.main()
    assert saida.value.code == 2 and "inválido" in capsys.readouterr().err


def test_cli_sem_revisao_envia_em_teste_e_producao_so_com_a_opcao(cli, monkeypatch, n8n):
    monkeypatch.setenv("AGENTEHT_REVISAO", "0")
    monkeypatch.setenv("AGENTEHT_EMAIL_TESTE", TESTE)
    sys.argv += ["--para", ANA]
    assert main.main() == 0
    assert n8n.chamadas[-1]["destinatarios"] == [TESTE]

    sys.argv += ["--producao"]
    assert main.main() == 0
    assert n8n.chamadas[-1]["destinatarios"] == [ANA] and n8n.chamadas[-1]["modo"] == "producao"


def test_cli_atas_destinatarios_aprovar_producao_e_reenviar(cli, monkeypatch, n8n, capsys):
    monkeypatch.setenv("AGENTEHT_EMAIL_TESTE", TESTE)
    main.main()
    ata_id = _id_unico()

    assert main.comando_atas(["aprovar", str(ata_id), "--producao"]) == 2
    assert "não tem destinatários" in capsys.readouterr().err
    assert database.buscar_ata(ata_id).status_revisao == "rascunho"

    assert main.comando_atas(["destinatarios", str(ata_id), "--para", f"{ANA}; {BRUNO}"]) == 0
    assert main.comando_atas(["aprovar", str(ata_id), "--producao"]) == 0
    assert "2 pessoa(s) vão receber" in capsys.readouterr().out
    assert n8n.chamadas[-1]["destinatarios"] == [ANA, BRUNO]

    assert main.comando_atas(["destinatarios", str(ata_id), "--para", CAIO]) == 2
    assert main.comando_atas(["reenviar", str(ata_id)]) == 0
    assert n8n.chamadas[-1]["destinatarios"] == [TESTE]
    assert auditoria.listar(evento=auditoria.EMAIL_ATA_ENVIADO)[0].detalhes["origem"] == "reenvio"


def test_cli_reenviar_rascunho_e_recusado(cli, capsys):
    main.main()
    assert main.comando_atas(["reenviar", str(_id_unico())]) == 2
    assert "Só uma ata aprovada" in capsys.readouterr().err


def test_cli_sem_endereco_de_teste_explica_por_que_nao_enviou(cli, monkeypatch, n8n, capsys):
    monkeypatch.setenv("AGENTEHT_REVISAO", "0")
    sys.argv += ["--para", ANA]
    assert main.main() == 0
    assert n8n.chamadas == [] and "AGENTEHT_EMAIL_TESTE" in capsys.readouterr().err


# ── Workflow do n8n ───────────────────────────────────────────────────────


def _workflow():
    return json.loads((RAIZ / "n8n" / "workflow_envio_ata.json").read_text(encoding="utf-8"))


def test_workflow_envia_um_email_por_destinatario():
    fluxo = _workflow()
    nos = {n["name"]: n for n in fluxo["nodes"]}
    tipos = {n["type"] for n in fluxo["nodes"]}
    assert {"n8n-nodes-base.webhook", "n8n-nodes-base.splitOut", "n8n-nodes-base.emailSend"} <= tipos

    [webhook] = [n for n in fluxo["nodes"] if n["type"] == "n8n-nodes-base.webhook"]
    assert webhook["parameters"]["path"] == "nova-ata" and webhook["parameters"]["httpMethod"] == "POST"

    [split] = [n for n in fluxo["nodes"] if n["type"] == "n8n-nodes-base.splitOut"]
    assert split["parameters"]["fieldToSplitOut"] == "destinatarios"
    destino = split["parameters"]["options"]["destinationFieldName"]

    [email] = [n for n in fluxo["nodes"] if n["type"] == "n8n-nodes-base.emailSend"]
    assert email["parameters"]["toEmail"] == f"={{{{ $json.{destino} }}}}"
    assert "assunto" in email["parameters"]["subject"]
    assert email["credentials"]["smtp"]["name"] == "SMTP account"
    assert "body.destinatarios" in json.dumps(nos["Preparar envio"]["parameters"])

    # Encadeamento: Webhook → ... → Split → Send, sem nó solto.
    ligacoes = {origem: alvo["main"][0][0]["node"] for origem, alvo in fluxo["connections"].items()}
    atual, caminho = "Webhook", ["Webhook"]
    while atual in ligacoes:
        atual = ligacoes[atual]
        caminho.append(atual)
    assert caminho[-2:] == [split["name"], email["name"]] and set(caminho) == set(nos)
    assert fluxo["active"] is False


def test_workflow_so_tem_emails_ficticios():
    texto = json.dumps(_workflow())
    import re
    emails = set(re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", texto))
    assert emails and all(e.endswith("@exemplo.com") for e in emails)
