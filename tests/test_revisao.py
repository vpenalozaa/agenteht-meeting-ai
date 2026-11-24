"""Revisão humana: rascunho → aprovada/rejeitada, bloqueios, reanálise,
AGENTEHT_REVISAO e a CLI. Sem chamadas reais (n8n, Trello, Gemini)."""

import sqlite3
import sys
from datetime import date
from pathlib import Path

import pytest
import requests

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import auditoria  # noqa: E402
import database  # noqa: E402
import deduplicacao  # noqa: E402
import exportar_html  # noqa: E402
import followup  # noqa: E402
import integracao_trello  # noqa: E402
import main  # noqa: E402
import revisao  # noqa: E402
import tools  # noqa: E402
from database import REVISAO_APROVADA, REVISAO_RASCUNHO, REVISAO_REJEITADA  # noqa: E402
from integracao_trello import ResultadoSincronizacao  # noqa: E402
from models import Ata, StatusTarefa, Tarefa  # noqa: E402

HOJE = date(2026, 11, 23)
TRANSCRICAO = "Ana: vamos revisar o contrato do fornecedor Vega até sexta."


def _ata(resumo="Contrato do fornecedor Vega revisado.", tarefas=None) -> Ata:
    if tarefas is None:
        tarefas = [
            Tarefa(tarefa="Revisar o contrato", responsavel="Ana", prazo="sexta",
                   prazo_data="2026-11-20"),
            Tarefa(tarefa="Enviar proposta", responsavel="Bruno", prazo_data="2026-11-21"),
        ]
    return Ata(tipo_reuniao="Alinhamento", data_reuniao="16/11/2026", resumo=resumo,
               tarefas=tarefas)


def _salvar(revisao_ligada=True, ata=None, transcricao=TRANSCRICAO, **kwargs) -> int:
    return database.salvar_ata(
        ata or _ata(), "reuniao.txt", transcricao=transcricao, revisao=revisao_ligada,
        ao_gravar=revisao.auditar_gravacao, **kwargs,
    )


def _eventos(evento=None):
    return [r.evento for r in reversed(auditoria.listar(evento=evento, limite=None))]


def _tarefas_da_ata(ata_id):
    return [t for t in database.listar_tarefas() if t.ata_id == ata_id]


# ── AGENTEHT_REVISAO ──────────────────────────────────────────────────────


def test_revisao_ligada_por_padrao():
    assert revisao.revisao_ligada() is True


@pytest.mark.parametrize("valor", ["0", "false", "não", "nao", "off", " 0 "])
def test_valores_que_desligam_a_revisao(monkeypatch, valor):
    monkeypatch.setenv("AGENTEHT_REVISAO", valor)
    assert revisao.revisao_ligada() is False


@pytest.mark.parametrize("valor", ["1", "sim", "talvez", ""])
def test_outros_valores_mantem_a_revisao_ligada(monkeypatch, valor):
    monkeypatch.setenv("AGENTEHT_REVISAO", valor)
    assert revisao.revisao_ligada() is True


# ── Gravação como rascunho ────────────────────────────────────────────────


def test_com_revisao_a_ata_nova_e_rascunho_e_auditada():
    ata_id = _salvar()

    registro = database.buscar_ata(ata_id)
    assert registro.status_revisao == REVISAO_RASCUNHO
    assert registro.revisada_por is None and registro.revisada_em is None
    assert _eventos() == [auditoria.ATA_GERADA]
    [evento] = auditoria.listar()
    assert evento.detalhes == {"arquivo": "reuniao.txt", "status_revisao": "rascunho", "tarefas": 2}


def test_sem_revisao_a_ata_e_aprovada_automaticamente_e_isso_e_auditado():
    ata_id = _salvar(revisao_ligada=False)

    registro = database.buscar_ata(ata_id)
    assert registro.status_revisao == REVISAO_APROVADA
    assert registro.revisada_por == database.REVISOR_AUTOMATICO
    assert _eventos() == [auditoria.ATA_GERADA, auditoria.ATA_APROVADA]
    assert auditoria.listar(evento=auditoria.ATA_APROVADA)[0].detalhes["automatica"] is True


def test_auditoria_da_ata_nao_guarda_conteudo():
    _salvar()
    with sqlite3.connect(database.DB_PATH) as conexao:
        bruto = " ".join(linha[0] for linha in conexao.execute("SELECT detalhes FROM auditoria"))
    for trecho in ("Contrato do fornecedor", "Revisar o contrato", "Ana", "Vega"):
        assert trecho not in bruto


def test_salvar_ata_sem_revisao_continua_aprovando_por_padrao():
    """O padrão da função (usado fora do agente) segue o comportamento anterior."""
    ata_id = database.salvar_ata(_ata(), "a.txt")
    assert database.buscar_ata(ata_id).status_revisao == REVISAO_APROVADA


# ── Bloqueios: rascunho não tem efeito ────────────────────────────────────


def test_rascunho_fica_fora_do_trello_da_cobranca_e_da_memoria():
    _salvar()

    assert database.tarefas_sem_cartao() == []
    assert database.tarefas_vencidas(HOJE) == []
    assert database.buscar_atas_por_palavra_chave("fornecedor vega") == []
    assert "Nenhuma reunião anterior" in tools._buscar_reuniao_anterior("fornecedor vega")


def test_rascunho_aparece_em_tarefas_listar_marcado(capsys):
    ata_id = _salvar()

    assert len(database.listar_tarefas()) == 2
    assert len(database.listar_tarefas(vencidas=True, hoje=HOJE)) == 2  # a listagem mostra todas
    main.comando_tarefas(["listar"])
    saida = capsys.readouterr().out
    assert f"ata #{ata_id} em rascunho" in saida


def test_rascunho_nao_entra_no_envio_simulado_ao_trello():
    _salvar()
    assert integracao_trello.enviar_tarefas(simular=True).criados == []


def test_rascunho_nao_entra_no_followup():
    _salvar()
    relatorio = followup.executar(
        hoje=HOJE, simular=True,
        config=followup.ConfigFollowup(webhook_url="http://n8n.teste/webhook", email_teste="teste@exemplo.com"),
        responsaveis={"ana": "ana@exemplo.com", "bruno": "bruno@exemplo.com"},
    )
    assert relatorio.plano.grupos == [] and relatorio.plano.sem_email == {}


def test_rascunho_nao_atualiza_vencimento_no_trello():
    ata_id = _salvar(revisao_ligada=False, ata=_ata(tarefas=[Tarefa(tarefa="Revisar o contrato", responsavel="Ana")]))
    with sqlite3.connect(database.DB_PATH) as conexao:
        conexao.execute("UPDATE tarefas SET trello_card_id = 'c1' WHERE ata_id = ?", (ata_id,))
    chamadas = []

    _salvar(
        revisao_ligada=True,
        ata=_ata(tarefas=[Tarefa(tarefa="Revisar o contrato", responsavel="Ana", prazo_data="2026-12-01")]),
        ao_preencher_prazo=chamadas.append,
    )

    assert chamadas == []  # voltou para rascunho: o vencimento vai só na aprovação
    assert database.tarefas_com_cartao_e_prazo(ata_id) != []


def test_aprovada_aparece_em_todos():
    ata_id = _salvar()
    revisao.aprovar(ata_id, "Revisor")

    assert len(database.tarefas_sem_cartao()) == 2
    assert len(database.tarefas_vencidas(HOJE)) == 2
    assert len(database.buscar_atas_por_palavra_chave("fornecedor vega")) == 1


# ── Aprovar ───────────────────────────────────────────────────────────────


def test_aprovar_grava_quem_e_quando_e_audita():
    ata_id = _salvar()

    registro = revisao.aprovar(ata_id, "Revisora")

    assert registro.status_revisao == REVISAO_APROVADA
    assert registro.revisada_por == "Revisora" and registro.revisada_em
    [evento] = auditoria.listar(evento=auditoria.ATA_APROVADA)
    assert evento.entidade_id == ata_id
    assert evento.detalhes["automatica"] is False and evento.detalhes["por"] == "Revisora"


def test_aprovar_sem_nome_usa_o_usuario_do_sistema(monkeypatch):
    monkeypatch.setattr(revisao, "revisor_padrao", lambda: "usuario-do-sistema")
    ata_id = _salvar()
    assert revisao.aprovar(ata_id).revisada_por == "usuario-do-sistema"


def test_nao_aprova_duas_vezes_nem_ata_rejeitada_nem_inexistente():
    ata_id = _salvar()
    revisao.aprovar(ata_id, "R")
    with pytest.raises(database.RevisaoError, match="já está aprovada"):
        revisao.aprovar(ata_id, "R")

    outra = _salvar(transcricao="Bia: outra reunião sobre o orçamento.")
    revisao.rejeitar(outra, "errada", "R")
    with pytest.raises(database.RevisaoError, match="foi rejeitada"):
        revisao.aprovar(outra, "R")

    with pytest.raises(database.AtaNaoEncontradaError):
        revisao.aprovar(999, "R")


# ── Rejeitar ──────────────────────────────────────────────────────────────


def test_rejeitar_exige_motivo():
    ata_id = _salvar()
    for motivo in ("", "   ", None):
        with pytest.raises(database.RevisaoError, match="motivo"):
            revisao.rejeitar(ata_id, motivo, "R")
    assert database.buscar_ata(ata_id).status_revisao == REVISAO_RASCUNHO


def test_rejeitar_cancela_as_tarefas_em_aberto_e_mantem_as_concluidas():
    ata_id = _salvar(ata=_ata(tarefas=[Tarefa(tarefa="A"), Tarefa(tarefa="B"), Tarefa(tarefa="C")]))
    a, b, c = _tarefas_da_ata(ata_id)
    database.atualizar_status(b.id, "em_andamento")
    database.atualizar_status(c.id, "concluida")

    resultado = revisao.rejeitar(ata_id, "responsáveis trocados", "Revisora")

    assert sorted(resultado.canceladas) == sorted([a.id, b.id])
    status = {t.id: t.status for t in _tarefas_da_ata(ata_id)}
    assert status == {a.id: StatusTarefa.CANCELADA, b.id: StatusTarefa.CANCELADA,
                      c.id: StatusTarefa.CONCLUIDA}
    registro = database.buscar_ata(ata_id)
    assert registro.status_revisao == REVISAO_REJEITADA
    assert registro.motivo_rejeicao == "responsáveis trocados"
    assert registro.revisada_por == "Revisora"


def test_rejeitar_audita_a_ata_e_cada_tarefa():
    ata_id = _salvar()
    revisao.rejeitar(ata_id, "resumo inventado", "R")

    [evento] = auditoria.listar(evento=auditoria.ATA_REJEITADA)
    assert evento.detalhes["motivo"] == "resumo inventado"
    assert evento.detalhes["tarefas_canceladas"] == 2
    mudancas = auditoria.listar(evento=auditoria.TAREFA_STATUS_ALTERADO)
    assert len(mudancas) == 2
    assert {m.detalhes["para"] for m in mudancas} == {"cancelada"}
    assert {m.detalhes["origem"] for m in mudancas} == {"rejeicao_da_ata"}


def test_rejeitar_arquiva_cartoes_e_tolera_falha_no_trello(monkeypatch):
    ata_id = _salvar(revisao_ligada=False)
    a, b = _tarefas_da_ata(ata_id)
    with sqlite3.connect(database.DB_PATH) as conexao:
        conexao.execute("UPDATE tarefas SET trello_card_id = 'c-' || id WHERE ata_id = ?", (ata_id,))
    sincronizadas = []

    def sincronizar(tarefa):
        sincronizadas.append((tarefa.id, tarefa.status))
        if tarefa.id == a.id:
            return ResultadoSincronizacao(True, "cartão arquivado no Trello")
        return ResultadoSincronizacao(False, f"Tarefa #{tarefa.id}: falha simulada")

    monkeypatch.setattr(revisao, "sincronizar_status", sincronizar)

    resultado = revisao.rejeitar(ata_id, "ata errada", "R")

    assert sincronizadas == [(a.id, StatusTarefa.CANCELADA), (b.id, StatusTarefa.CANCELADA)]
    assert resultado.cartoes_arquivados == 1
    assert resultado.avisos == [f"Tarefa #{b.id}: falha simulada"]
    assert database.buscar_ata(ata_id).status_revisao == REVISAO_REJEITADA  # não desfaz


def test_rejeitar_ata_aprovada_tira_da_memoria():
    ata_id = _salvar(revisao_ligada=False)
    revisao.rejeitar(ata_id, "errada", "R")

    assert database.buscar_atas_por_palavra_chave("fornecedor vega") == []
    assert database.tarefas_sem_cartao() == []


def test_nao_rejeita_duas_vezes():
    ata_id = _salvar()
    revisao.rejeitar(ata_id, "x", "R")
    with pytest.raises(database.RevisaoError, match="já está rejeitada"):
        revisao.rejeitar(ata_id, "y", "R")


# ── Reanálise ─────────────────────────────────────────────────────────────


def test_reanalise_com_conteudo_novo_volta_ata_aprovada_para_rascunho():
    ata_id = _salvar()
    revisao.aprovar(ata_id, "R")

    mesmo_id = _salvar(ata=_ata(resumo="Resumo diferente na reanálise."))

    assert mesmo_id == ata_id
    registro = database.buscar_ata(ata_id)
    assert registro.status_revisao == REVISAO_RASCUNHO
    assert registro.revisada_por is None
    [evento] = auditoria.listar(evento=auditoria.ATA_VOLTOU_PARA_RASCUNHO)
    assert evento.detalhes["status_anterior"] == REVISAO_APROVADA
    assert database.tarefas_sem_cartao() == []  # bloqueada de novo


def test_reanalise_sem_mudanca_mantem_a_aprovacao():
    ata_id = _salvar()
    revisao.aprovar(ata_id, "R")

    _salvar()

    registro = database.buscar_ata(ata_id)
    assert registro.status_revisao == REVISAO_APROVADA and registro.revisada_por == "R"
    assert auditoria.listar(evento=auditoria.ATA_VOLTOU_PARA_RASCUNHO) == []
    [evento] = auditoria.listar(evento=auditoria.ATA_ATUALIZADA)
    assert evento.detalhes["conteudo_mudou"] is False


def test_reanalise_de_ata_rejeitada_com_conteudo_novo_volta_para_rascunho():
    ata_id = _salvar()
    revisao.rejeitar(ata_id, "errada", "R")

    _salvar(ata=_ata(resumo="Nova versão."))

    registro = database.buscar_ata(ata_id)
    assert registro.status_revisao == REVISAO_RASCUNHO and registro.motivo_rejeicao is None


def test_reanalise_sem_revisao_reaprova_automaticamente():
    ata_id = _salvar()
    revisao.aprovar(ata_id, "R")

    _salvar(revisao_ligada=False, ata=_ata(resumo="Mudou."))

    registro = database.buscar_ata(ata_id)
    assert registro.status_revisao == REVISAO_APROVADA
    assert registro.revisada_por == database.REVISOR_AUTOMATICO


# ── HTML ──────────────────────────────────────────────────────────────────


def test_html_do_rascunho_tem_o_aviso_e_o_aprovado_nao(tmp_path):
    rascunho = exportar_html.salvar_html(_ata(), "reuniao.txt", tmp_path, rascunho=True)
    final = exportar_html.salvar_html(_ata(), "reuniao.txt", tmp_path)

    assert rascunho.name.endswith("_rascunho.html")
    assert exportar_html.AVISO_RASCUNHO in rascunho.read_text(encoding="utf-8")
    assert "<title>[RASCUNHO]" in rascunho.read_text(encoding="utf-8")
    assert not final.name.endswith("_rascunho.html")
    assert exportar_html.AVISO_RASCUNHO not in final.read_text(encoding="utf-8")


# ── CLI: fluxo principal e comandos `atas` ────────────────────────────────


class _N8n:
    def __init__(self):
        self.chamadas = []
        self.falhar = False

    def post(self, url, json=None, timeout=None, **extras):
        self.chamadas.append(json)
        if self.falhar:
            raise requests.ConnectionError("recusada")
        resposta = requests.Response()
        resposta.status_code = 200
        return resposta


@pytest.fixture
def cli(tmp_path, monkeypatch):
    """CLI com o agente simulado (grava a ata como o agente real), n8n e Trello falsos."""
    transcricao = tmp_path / "reuniao.txt"
    transcricao.write_text(TRANSCRICAO, encoding="utf-8")
    saida = tmp_path / "output"

    def analisar(texto, arquivo_origem="<sem arquivo>", **kwargs):
        ata = _ata()
        database.salvar_ata(
            ata, arquivo_origem, transcricao=texto.strip(), revisao=revisao.revisao_ligada(),
            ao_gravar=revisao.auditar_gravacao,
        )
        return ata

    n8n = _N8n()
    trello_envios = []
    monkeypatch.setattr(main, "analisar_reuniao", analisar)
    monkeypatch.setattr(
        main, "salvar_html",
        lambda ata, nome, rascunho=False: exportar_html.salvar_html(ata, nome, saida, rascunho=rascunho),
    )
    monkeypatch.setattr(main.requests, "post", n8n.post)
    monkeypatch.setattr(
        main, "enviar_tarefas",
        lambda ata_id=None, simular=False: trello_envios.append(ata_id) or integracao_trello.RelatorioEnvio(simulado=False),
    )
    monkeypatch.setattr(main, "avisar_vencimentos", lambda ids: None)
    monkeypatch.delenv("TRELLO_ENVIO_AUTOMATICO", raising=False)
    # Etapa 6c: sem endereço de teste nada é enviado. Estes testes usam a
    # compatibilidade: modo teste + o destinatário padrão antigo do workflow.
    monkeypatch.setenv("AGENTEHT_EMAIL_TESTE", "teste@exemplo.com")
    monkeypatch.setenv("AGENTEHT_EMAIL_PADRAO", "voce@exemplo.com")
    monkeypatch.setattr(sys, "argv", ["main.py", str(transcricao), "--html", "--trello"])
    return type("Cli", (), {"n8n": n8n, "trello": trello_envios, "saida": saida})


def _ata_id_unica():
    [registro] = database.listar_atas()
    return registro.id


def test_com_revisao_a_analise_so_grava_o_rascunho(cli, capsys):
    assert main.main() == 0

    saida = capsys.readouterr().out
    ata_id = _ata_id_unica()
    assert cli.n8n.chamadas == [] and cli.trello == []
    assert "RASCUNHO" in saida and f"atas aprovar {ata_id}" in saida
    [html] = cli.saida.glob("*.html")
    assert html.name.endswith("_rascunho.html")
    assert exportar_html.AVISO_RASCUNHO in html.read_text(encoding="utf-8")


def test_aprovar_pela_cli_dispara_email_e_trello(cli, capsys):
    main.main()
    ata_id = _ata_id_unica()
    capsys.readouterr()

    assert main.comando_atas(["aprovar", str(ata_id), "--por", "Revisora", "--trello"]) == 0

    saida = capsys.readouterr().out
    assert f"Ata #{ata_id} aprovada por Revisora" in saida
    [aviso] = cli.n8n.chamadas
    assert not aviso["arquivo"].endswith("_rascunho.html")
    final = cli.saida / aviso["arquivo"]
    assert exportar_html.AVISO_RASCUNHO not in final.read_text(encoding="utf-8")
    assert cli.trello == [ata_id]
    assert auditoria.listar(evento=auditoria.EMAIL_ATA_ENVIADO)[0].entidade_id == ata_id


def test_aprovar_usa_trello_envio_automatico_do_env(cli, monkeypatch):
    main.main()
    monkeypatch.setenv("TRELLO_ENVIO_AUTOMATICO", "1")
    main.comando_atas(["aprovar", str(_ata_id_unica())])
    assert cli.trello == [_ata_id_unica()]


def test_aprovar_sem_trello_ligado_nao_cria_cartoes(cli):
    main.main()
    main.comando_atas(["aprovar", str(_ata_id_unica())])
    assert cli.trello == [] and len(cli.n8n.chamadas) == 1


def test_aprovar_leva_os_vencimentos_pendentes_ao_trello(cli, monkeypatch):
    main.main()
    ata_id = _ata_id_unica()
    with sqlite3.connect(database.DB_PATH) as conexao:
        conexao.execute("UPDATE tarefas SET trello_card_id = 'c1' WHERE ata_id = ?", (ata_id,))
    vencimentos = []
    monkeypatch.setattr(main, "avisar_vencimentos", vencimentos.append)

    main.comando_atas(["aprovar", str(ata_id)])

    assert len(vencimentos) == 1 and len(vencimentos[0]) == 2


def test_falha_no_n8n_na_aprovacao_e_auditada_e_nao_desfaz(cli, capsys):
    main.main()
    cli.n8n.falhar = True

    assert main.comando_atas(["aprovar", str(_ata_id_unica())]) == 0

    assert database.buscar_ata(_ata_id_unica()).status_revisao == REVISAO_APROVADA
    [falha] = auditoria.listar(evento=auditoria.EMAIL_ATA_FALHOU)
    assert "conexão" in falha.detalhes["erro"]


def test_aprovar_de_novo_pela_cli_da_erro(cli, capsys):
    main.main()
    main.comando_atas(["aprovar", str(_ata_id_unica())])
    capsys.readouterr()

    assert main.comando_atas(["aprovar", str(_ata_id_unica())]) == 2
    assert "já está aprovada" in capsys.readouterr().err
    assert len(cli.n8n.chamadas) == 1


def test_sem_revisao_a_analise_envia_na_hora(cli, monkeypatch, capsys):
    monkeypatch.setenv("AGENTEHT_REVISAO", "0")

    assert main.main() == 0

    assert len(cli.n8n.chamadas) == 1 and cli.trello == [_ata_id_unica()]
    assert "RASCUNHO" not in capsys.readouterr().out
    assert auditoria.listar(evento=auditoria.ATA_APROVADA)[0].detalhes["automatica"] is True


def test_reanalise_de_ata_rejeitada_sem_mudanca_nao_envia(cli, capsys):
    main.main()
    ata_id = _ata_id_unica()
    main.comando_atas(["rejeitar", str(ata_id), "--motivo", "errada"])
    capsys.readouterr()

    assert main.main() == 0

    assert cli.n8n.chamadas == [] and cli.trello == []
    assert "rejeitada" in capsys.readouterr().out


def test_rejeitar_pela_cli_exige_motivo(cli, capsys):
    main.main()
    for argumentos in (["rejeitar", "1"], ["rejeitar", "1", "--motivo", "  "]):
        with pytest.raises(SystemExit) as saida:
            main.comando_atas(argumentos)
        assert saida.value.code == 2
    assert database.buscar_ata(_ata_id_unica()).status_revisao == REVISAO_RASCUNHO


def test_rejeitar_pela_cli(cli, capsys):
    main.main()
    ata_id = _ata_id_unica()
    capsys.readouterr()

    assert main.comando_atas(["rejeitar", str(ata_id), "--motivo", "responsáveis trocados"]) == 0

    saida = capsys.readouterr().out
    assert f"Ata #{ata_id} rejeitada" in saida
    assert "Tarefas canceladas: 2" in saida
    assert cli.n8n.chamadas == []


def test_atas_listar_e_filtro(cli, capsys):
    main.main()
    ata_id = _ata_id_unica()
    capsys.readouterr()

    assert main.comando_atas(["listar"]) == 0
    saida = capsys.readouterr().out
    assert f"#{ata_id}" in saida and "[rascunho]" in saida and "1 rascunho(s) aguardando revisão" in saida

    main.comando_atas(["listar", "--status", "aprovada"])
    assert "Nenhuma ata encontrada." in capsys.readouterr().out


def test_atas_listar_status_invalido(cli):
    with pytest.raises(SystemExit) as saida:
        main.comando_atas(["listar", "--status", "pendente"])
    assert saida.value.code == 2


def test_atas_ver_mostra_a_ata_e_a_revisao(cli, capsys):
    main.main()
    ata_id = _ata_id_unica()
    capsys.readouterr()

    assert main.comando_atas(["ver", str(ata_id)]) == 0

    saida = capsys.readouterr().out
    assert "ATA DE REUNIÃO — Alinhamento" in saida
    assert "Revisar o contrato" in saida
    assert "RASCUNHO — aguardando revisão" in saida


def test_atas_ver_inexistente(cli, capsys):
    assert main.comando_atas(["ver", "42"]) == 2
    assert "Ata 42 não encontrada." in capsys.readouterr().err


def test_main_despacha_o_comando_atas(cli, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["main.py", "atas", "listar"])
    assert main.main() == 0
    assert "ATAS (0)" in capsys.readouterr().out


def test_trello_enviar_ata_em_rascunho_e_recusado(cli, capsys):
    main.main()
    capsys.readouterr()

    assert main.comando_trello(["enviar", "--ata", str(_ata_id_unica())]) == 2
    assert "rascunho" in capsys.readouterr().err


def test_mudar_status_pela_cli_e_auditado(capsys):
    ata_id = _salvar(revisao_ligada=False)
    tarefa = _tarefas_da_ata(ata_id)[0]

    main.comando_tarefas(["status", str(tarefa.id), "concluida"])

    [evento] = auditoria.listar(evento=auditoria.TAREFA_STATUS_ALTERADO)
    assert evento.entidade_id == tarefa.id
    assert evento.detalhes == {"de": "pendente", "para": "concluida", "origem": "cli", "ata_id": ata_id}


# ── Auditoria dos demais pontos ───────────────────────────────────────────


def test_followup_executado_e_auditado_so_com_contagens_e_destino_mascarado(monkeypatch):
    _salvar(revisao_ligada=False)
    monkeypatch.setattr(followup.requests, "post", _N8n().post)

    followup.executar(
        hoje=HOJE,
        config=followup.ConfigFollowup(webhook_url="http://n8n.teste/webhook", email_teste="teste@exemplo.com"),
        responsaveis={"ana": "ana@exemplo.com"},
    )

    [evento] = auditoria.listar(evento=auditoria.FOLLOWUP_EXECUTADO)
    assert evento.detalhes["modo"] == "teste" and evento.detalhes["tarefas"] == 1
    assert evento.detalhes["sem_email"] == 1 and evento.detalhes["destinos"] == ["t***@exemplo.com"]
    with sqlite3.connect(database.DB_PATH) as conexao:
        bruto = conexao.execute("SELECT detalhes FROM auditoria WHERE evento = ?",
                                (auditoria.FOLLOWUP_EXECUTADO,)).fetchone()[0]
    assert "teste@" not in bruto and "ana@" not in bruto and "Ana" not in bruto


def test_followup_simulado_nao_e_auditado():
    _salvar(revisao_ligada=False)
    followup.executar(
        hoje=HOJE, simular=True,
        config=followup.ConfigFollowup(webhook_url="http://n8n.teste/webhook", email_teste="teste@exemplo.com"),
        responsaveis={},
    )
    assert auditoria.listar(evento=auditoria.FOLLOWUP_EXECUTADO) == []


def test_deduplicacao_aplicada_e_auditada():
    _salvar(revisao_ligada=False)
    deduplicacao.deduplicar(aplicar=True)

    [evento] = auditoria.listar(evento=auditoria.DEDUPLICACAO_APLICADA)
    assert evento.detalhes["atas_depois"] == 1
    assert evento.detalhes["backup"].endswith(".db") and "/" not in evento.detalhes["backup"]


def test_deduplicacao_simulada_nao_e_auditada():
    _salvar(revisao_ligada=False)
    deduplicacao.deduplicar()
    assert auditoria.listar(evento=auditoria.DEDUPLICACAO_APLICADA) == []


def test_eventos_do_trello_sao_auditados_sem_url_nem_descricao(monkeypatch):
    import trello

    ata_id = _salvar(revisao_ligada=False)
    config = trello.ConfigTrello(
        api_key="chave-ficticia", token="token-ficticio",
        listas={s: f"lista-{s.value}" for s in StatusTarefa if s is not StatusTarefa.CANCELADA},
    )
    monkeypatch.setattr(trello, "carregar_config", lambda **kwargs: config)
    contador = iter(range(1, 100))

    def criar(tarefa, config=None):
        n = next(contador)
        return trello.Cartao(id=f"card{n}", url=f"https://trello.com/c/abc/{n}-revisar-o-contrato")

    monkeypatch.setattr(trello, "criar_cartao", criar)
    monkeypatch.setattr(trello, "mover_cartao", lambda *a, **k: None)

    integracao_trello.enviar_tarefas(ata_id=ata_id)
    tarefa = database.atualizar_status(_tarefas_da_ata(ata_id)[0].id, "em_andamento")
    integracao_trello.sincronizar_status(tarefa)

    assert len(auditoria.listar(evento=auditoria.TRELLO_CARTAO_CRIADO)) == 2
    [movido] = auditoria.listar(evento=auditoria.TRELLO_CARTAO_MOVIDO)
    assert movido.detalhes["card_id"] == "card1"
    with sqlite3.connect(database.DB_PATH) as conexao:
        bruto = " ".join(r[0] for r in conexao.execute("SELECT detalhes FROM auditoria"))
    assert "trello.com" not in bruto and "Revisar o contrato" not in bruto


def test_falha_no_trello_e_auditada(monkeypatch):
    import trello

    ata_id = _salvar(revisao_ligada=False)
    with sqlite3.connect(database.DB_PATH) as conexao:
        conexao.execute("UPDATE tarefas SET trello_card_id = 'card9' WHERE ata_id = ?", (ata_id,))
    tarefa = database.atualizar_status(_tarefas_da_ata(ata_id)[0].id, "cancelada")

    def falhar(**kwargs):
        raise trello.ConfiguracaoTrelloError("Configure TRELLO_API_KEY no .env.")

    monkeypatch.setattr(trello, "carregar_config", falhar)

    resultado = integracao_trello.sincronizar_status(tarefa)

    assert resultado.feito is False
    [falha] = auditoria.listar(evento=auditoria.TRELLO_FALHOU)
    assert falha.detalhes["operacao"] == "arquivar" and falha.detalhes["card_id"] == "card9"
