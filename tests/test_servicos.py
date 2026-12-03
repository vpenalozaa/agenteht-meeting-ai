"""Camada de serviços (servicos.py): agregações do painel, filtros, ações de
revisão e exclusão, status, follow-up simulado e configuração segura.
Só dados fictícios; rede bloqueada pelo conftest."""

import json
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
import requests

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import agent  # noqa: E402
import auditoria  # noqa: E402
import database  # noqa: E402
import followup  # noqa: E402
import privacidade  # noqa: E402
import servicos  # noqa: E402
from agent import AgenteError  # noqa: E402
from integracao_trello import RelatorioEnvio, ResultadoSincronizacao  # noqa: E402
from models import Ata, Risco, StatusTarefa, Tarefa  # noqa: E402

HOJE = date(2026, 11, 24)


def _dia(delta: int) -> str:
    return (HOJE + timedelta(days=delta)).isoformat()


def _ata(transcricao: str, tarefas, revisao=False, tipo="Daily") -> int:
    return database.salvar_ata(
        Ata(tipo_reuniao=tipo, resumo="Resumo fictício.", tarefas=tarefas,
            riscos=[Risco(descricao="Risco fictício", severidade="Alta")]),
        f"{transcricao[:8]}.txt", transcricao=transcricao, revisao=revisao,
    )


def _cenario() -> dict:
    """Aprovada com vencidas, rascunho com vencida (não conta) e rejeitada."""
    aprovada = _ata("Ana: aprovada", [
        Tarefa(tarefa="A vence há 2 dias", responsavel="Ana Souza", prazo="x", prazo_data=_dia(-2)),
        Tarefa(tarefa="B vence há 10 dias", responsavel="Bruno Lima", prazo="x", prazo_data=_dia(-10)),
        Tarefa(tarefa="C no prazo", responsavel="Ana Souza", prazo="x", prazo_data=_dia(5)),
        Tarefa(tarefa="D sem responsável", prazo="x", prazo_data=_dia(-20)),
    ])
    rascunho = _ata("Bia: rascunho", [
        Tarefa(tarefa="E rascunho vencida", responsavel="Bruno Lima", prazo="x", prazo_data=_dia(-5)),
    ], revisao=True)
    rejeitada = _ata("Caio: rejeitada", [Tarefa(tarefa="F será cancelada", responsavel="Caio")], revisao=True)
    servicos.rejeitar_ata(rejeitada, "Ata fictícia errada.", "Revisora")
    tarefas = {t.descricao[0]: t.id for t in database.listar_tarefas()}
    database.atualizar_status(tarefas["C"], "concluida")
    return {"aprovada": aprovada, "rascunho": rascunho, "rejeitada": rejeitada, "tarefas": tarefas}


# ── Painel ────────────────────────────────────────────────────────────────


def test_resumo_do_painel():
    _cenario()
    resumo = servicos.resumo_painel(hoje=HOJE)

    assert resumo.atas_por_revisao == {"rascunho": 1, "aprovada": 1, "rejeitada": 1}
    assert resumo.total_atas == 3 and resumo.total_tarefas == 6
    assert resumo.tarefas_por_status == {"pendente": 4, "em_andamento": 0, "concluida": 1, "cancelada": 1}
    # Vencidas: só de ata aprovada (a do rascunho fica de fora, como no follow-up).
    assert resumo.vencidas == 3
    assert resumo.vencidas_por_atraso == {"1–3 dias": 1, "4–7 dias": 0, "8–14 dias": 1, "15+ dias": 1}
    assert resumo.tarefas_abertas_por_responsavel == {"Bruno Lima": 2, "Ana Souza": 1, "Sem responsável": 1}
    assert resumo.ultimas_atividades and resumo.ultimas_atividades[0].evento == "tarefa_status_alterado"


def test_painel_de_banco_vazio():
    resumo = servicos.resumo_painel(hoje=HOJE)
    assert resumo.total_atas == 0 and resumo.vencidas == 0
    assert set(resumo.tarefas_por_status.values()) == {0}


# ── Tarefas ───────────────────────────────────────────────────────────────


def test_filtros_de_tarefas():
    ids = _cenario()
    assert len(servicos.listar_tarefas(status="pendente")) == 4
    assert {t.descricao[0] for t in servicos.listar_tarefas(responsavel="bruno")} == {"B", "E"}
    assert len(servicos.listar_tarefas(vencidas=True, hoje=HOJE)) == 4  # a listagem mostra todas
    assert {t.descricao[0] for t in servicos.listar_tarefas(ata_id=ids["rascunho"])} == {"E"}
    rascunho = servicos.listar_tarefas(ata_id=ids["rascunho"])[0]
    assert rascunho.status_revisao == "rascunho"


def test_colunas_do_quadro():
    _cenario()
    colunas = servicos.colunas_kanban(servicos.listar_tarefas())
    assert list(colunas) == ["A fazer", "Em andamento", "Concluído"]
    assert len(colunas["A fazer"]) == 4 and len(colunas["Concluído"]) == 1
    assert all(t.status is not StatusTarefa.CANCELADA for lista in colunas.values() for t in lista)


def test_mudar_status_audita_e_sincroniza(monkeypatch):
    ids = _cenario()
    tarefa_id = ids["tarefas"]["A"]
    database.registrar_cartao(tarefa_id, "card-ficticio", "https://trello.com/c/exemplo")
    chamadas = []
    monkeypatch.setattr(servicos, "sincronizar_status",
                        lambda t: chamadas.append(t.status) or ResultadoSincronizacao(True, "cartão movido"))

    resultado = servicos.mudar_status_tarefa(tarefa_id, "em_andamento")

    assert resultado.anterior is StatusTarefa.PENDENTE
    assert resultado.tarefa.status is StatusTarefa.EM_ANDAMENTO
    assert chamadas == [StatusTarefa.EM_ANDAMENTO]
    assert resultado.trello.ok and not resultado.trello.simulado
    [evento] = auditoria.listar(evento=auditoria.TAREFA_STATUS_ALTERADO, limite=1)
    assert evento.detalhes["origem"] == "interface" and evento.entidade_id == tarefa_id


def test_mudar_status_sem_cartao_nao_chama_o_trello():
    ids = _cenario()
    resultado = servicos.mudar_status_tarefa(ids["tarefas"]["B"], "concluida")
    assert resultado.trello is None


def test_mudar_status_invalido():
    ids = _cenario()
    with pytest.raises(database.StatusInvalidoError):
        servicos.mudar_status_tarefa(ids["tarefas"]["B"], "arquivada")


# ── Atas ──────────────────────────────────────────────────────────────────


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


def test_aprovar_grava_html_avisa_n8n_e_cria_cartoes(monkeypatch):
    # Etapa 6c: sem endereço de teste nada é enviado. Estes testes usam a
    # compatibilidade: modo teste + o destinatário padrão antigo do workflow.
    monkeypatch.setenv("AGENTEHT_EMAIL_TESTE", "teste@exemplo.com")
    monkeypatch.setenv("AGENTEHT_EMAIL_PADRAO", "voce@exemplo.com")
    ids = _cenario()
    n8n = _N8n()
    monkeypatch.setattr(requests, "post", n8n.post)
    enviados = []
    monkeypatch.setattr(servicos, "enviar_tarefas",
                        lambda ata_id=None, simular=False: enviados.append(ata_id) or RelatorioEnvio(simulado=False))

    resultado = servicos.aprovar_ata(ids["rascunho"], "Revisora", trello_ligado=True)

    assert resultado.registro.status_revisao == "aprovada"
    assert resultado.html.ok and resultado.email.ok and resultado.trello.ok
    [aviso] = n8n.chamadas
    html = privacidade.PASTA_SAIDA / aviso["arquivo"]
    assert html.is_file() and "RASCUNHO" not in html.read_text(encoding="utf-8")
    assert enviados == [ids["rascunho"]]


def test_falha_no_n8n_vira_aviso_e_nao_desfaz(monkeypatch):
    # Etapa 6c: sem endereço de teste nada é enviado. Estes testes usam a
    # compatibilidade: modo teste + o destinatário padrão antigo do workflow.
    monkeypatch.setenv("AGENTEHT_EMAIL_TESTE", "teste@exemplo.com")
    monkeypatch.setenv("AGENTEHT_EMAIL_PADRAO", "voce@exemplo.com")
    ids = _cenario()
    monkeypatch.setattr(requests, "post", _N8n(falhar=True).post)

    resultado = servicos.aprovar_ata(ids["rascunho"], "Revisora")

    assert resultado.email.ok is False and "conexão" in resultado.email.mensagem
    assert resultado.trello is None  # Trello desligado
    assert database.buscar_ata(ids["rascunho"]).status_revisao == "aprovada"


def test_aprovar_o_que_nao_e_rascunho_da_erro():
    ids = _cenario()
    with pytest.raises(database.RevisaoError):
        servicos.aprovar_ata(ids["aprovada"])


def test_rejeitar_pelo_servico():
    ids = _cenario()
    resultado = servicos.rejeitar_ata(ids["rascunho"], "Motivo fictício", "Revisora")
    assert resultado.registro.status_revisao == "rejeitada" and resultado.canceladas == 1
    with pytest.raises(database.RevisaoError):
        servicos.rejeitar_ata(ids["aprovada"], "   ")


def test_excluir_exige_digitar_o_numero_da_ata():
    ids = _cenario()
    for errado in (None, "", "999", ids["aprovada"] + 1):
        with pytest.raises(servicos.ServicoError, match="digite o número"):
            servicos.excluir_ata(ids["aprovada"], errado)
    assert database.buscar_ata(ids["aprovada"])

    resultado = servicos.excluir_ata(ids["aprovada"], str(ids["aprovada"]))

    assert resultado.aplicado and resultado.tarefas == 4 and resultado.backup.is_file()
    with pytest.raises(database.AtaNaoEncontradaError):
        database.buscar_ata(ids["aprovada"])


def test_ver_ata_e_html_sem_gravar_arquivo():
    ids = _cenario()
    detalhe = servicos.ver_ata(ids["rascunho"])
    assert detalhe.registro.status_revisao == "rascunho" and len(detalhe.tarefas) == 1
    assert "RASCUNHO" in servicos.html_da_ata(ids["rascunho"])
    assert "RASCUNHO" not in servicos.html_da_ata(ids["aprovada"])
    assert not privacidade.PASTA_SAIDA.exists()


# ── Follow-up simulado ────────────────────────────────────────────────────


def test_simular_followup_mascara_e_nao_envia_nem_marca(monkeypatch):
    _cenario()
    followup.ARQUIVO_RESPONSAVEIS.parent.mkdir(parents=True, exist_ok=True)
    followup.ARQUIVO_RESPONSAVEIS.write_text(
        json.dumps({"Ana Souza": "ana.souza@exemplo.com", "Bruno Lima": "bruno.lima@exemplo.com"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(requests, "post", lambda *a, **k: pytest.fail("não pode enviar"))

    simulacao = servicos.simular_followup(hoje=HOJE)

    destinos = {c.responsavel: c.destino for c in simulacao.cobrancas}
    assert destinos == {"Ana Souza": "a***@exemplo.com", "Bruno Lima": "b***@exemplo.com"}
    assert simulacao.total_tarefas == 2
    assert simulacao.sem_email == {"(sem responsável)": 1}
    assert "ana.souza@" not in json.dumps([c.__dict__ for c in simulacao.cobrancas], ensure_ascii=False)
    assert all(t.total_followups == 0 for t in database.listar_tarefas())


def test_simular_followup_com_intervalo_invalido(monkeypatch):
    monkeypatch.setenv("FOLLOWUP_INTERVALO_DIAS", "abc")
    with pytest.raises(servicos.ServicoError):
        servicos.simular_followup(hoje=HOJE)


# ── Auditoria ─────────────────────────────────────────────────────────────


def test_auditoria_pelo_servico():
    _cenario()
    eventos = servicos.eventos_de_auditoria()
    assert "ata_rejeitada" in eventos and eventos == sorted(eventos)
    assert all(r.evento == "ata_rejeitada" for r in servicos.listar_auditoria("ata_rejeitada"))
    assert servicos.verificar_auditoria().integra


# ── Configuração segura ───────────────────────────────────────────────────

SEGREDOS = {
    "GEMINI_API_KEY": "chave-gemini-ficticia-123456",
    "TRELLO_API_KEY": "chave-trello-ficticia-abcdef",
    "TRELLO_TOKEN": "token-trello-ficticio-999999",
    "FOLLOWUP_EMAIL_TESTE": "teste.ficticio@exemplo.com",
    "N8N_WEBHOOK_URL": "http://n8n.exemplo.com/webhook/ata?token=segredo-ficticio",
    "GEMINI_MODEL": "modelo-ficticio",
}


def test_configuracao_segura_nunca_mostra_valores(monkeypatch):
    for nome, valor in SEGREDOS.items():
        monkeypatch.setenv(nome, valor)
    monkeypatch.setenv("TRELLO_LISTA_A_FAZER", "lista-ficticia")
    monkeypatch.setenv("AGENTEHT_REVISAO", "0")

    itens = servicos.configuracao_segura()

    texto = json.dumps([i.__dict__ for i in itens], ensure_ascii=False)
    for valor in [*SEGREDOS.values(), "lista-ficticia", "segredo-ficticio", "n8n.exemplo.com"]:
        assert valor not in texto
    estado = {i.nome: i.valor for i in itens}
    assert estado["Chave da API configurada"] == "sim"
    assert estado["Credenciais configuradas"] == "sim"
    assert estado["Listas configuradas"] == "1 de 3"
    assert estado["E-mail de teste"] == "t***@exemplo.com"
    assert estado["Serviço de envio"] == "personalizado"
    assert estado["Revisão humana ligada"] == "não"
    assert estado["Modo demonstração"] == "não"


def test_configuracao_sem_nada_definido():
    estado = {i.nome: i.valor for i in servicos.configuracao_segura()}
    assert estado["Chave da API configurada"] == "não"
    assert estado["Serviço de envio"] == "padrão (neste computador)"
    assert estado["Revisão humana ligada"] == "sim"
    assert estado["Retenção de transcrições e HTMLs (dias)"] == "90"


def test_simular_limpeza_nao_apaga():
    privacidade.PASTA_SAIDA.mkdir(parents=True)
    velho = privacidade.PASTA_SAIDA / "ata_velha_20200101_1000.html"
    velho.write_text("x", encoding="utf-8")
    import os
    os.utime(velho, (0, 0))

    relatorio = servicos.simular_limpeza()

    assert [a.caminho.name for a in relatorio.candidatos] == [velho.name]
    assert velho.exists() and not relatorio.aplicado


# ── Análise ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("erro", "trecho"),
    [
        ("Cota diária do Gemini esgotada em todos os modelos tentados:", "cota diária"),
        ("O texto enviado não parece ser uma transcrição de reunião.\n Motivo: x", "Nome: fala"),
        ("Nenhum modelo do Gemini conseguiu gerar a ata. erro 503", "503"),
        ("GEMINI_API_KEY não configurada.", "chave do Gemini"),
    ],
)
def test_mensagens_claras_para_erros_da_analise(erro, trecho):
    assert trecho in servicos.mensagem_de_erro_da_analise(AgenteError(erro))


def test_mensagem_desconhecida_sai_sanitizada():
    texto = servicos.mensagem_de_erro_da_analise(AgenteError("falhou para fulano@exemplo.com"))
    assert "fulano@" not in texto and "f***@exemplo.com" in texto


def test_analisar_txt_usa_o_fluxo_do_agente(monkeypatch):
    recebido = {}

    def analisar(texto, arquivo_origem, data_reuniao=None, anonimizar=False):
        recebido.update(texto=texto, origem=arquivo_origem, anonimizar=anonimizar, data=data_reuniao)
        ata = Ata(tipo_reuniao="Daily", resumo="R")
        database.salvar_ata(ata, arquivo_origem, transcricao=texto, revisao=True)
        return ata

    monkeypatch.setattr(agent, "analisar_reuniao", analisar)

    resultado = servicos.analisar_arquivo("reuniao.txt", "Ana: oi\nBia: olá".encode("utf-8"), HOJE, True)

    assert recebido == {"texto": "Ana: oi\nBia: olá", "origem": "reuniao.txt", "anonimizar": True, "data": HOJE}
    assert resultado.status_revisao == "rascunho" and resultado.ata_id is not None


def test_analisar_traduz_erro_do_agente(monkeypatch):
    def falhar(*args, **kwargs):
        raise AgenteError("Cota diária do Gemini esgotada em todos os modelos tentados:")

    monkeypatch.setattr(agent, "analisar_reuniao", falhar)
    with pytest.raises(servicos.ServicoError, match="cota diária"):
        servicos.analisar_arquivo("reuniao.txt", b"Ana: oi")


@pytest.mark.parametrize(("nome", "conteudo", "trecho"), [
    ("planilha.xlsx", b"x", "Formato não aceito"),
    ("reuniao.txt", "Ana: olá".encode("latin-1"), "UTF-8"),
])
def test_analisar_arquivo_invalido(nome, conteudo, trecho):
    with pytest.raises(servicos.ServicoError, match=trecho):
        servicos.analisar_arquivo(nome, conteudo)


def test_audio_com_anonimizacao_avisa(monkeypatch):
    import transcricao

    monkeypatch.setattr(transcricao, "obter_transcricao", lambda caminho: "Ana: oi\nBia: olá")
    monkeypatch.setattr(agent, "analisar_reuniao", lambda *a, **k: Ata(tipo_reuniao="Daily", resumo="R"))

    resultado = servicos.analisar_arquivo("reuniao.mp3", b"fake", anonimizar=True)

    assert "arquivo original" in resultado.avisos[0]
