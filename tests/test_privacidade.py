"""Retenção (limpar-dados) e exclusão de ata (atas excluir). Tudo em pastas
temporárias (conftest.py): nunca toca no banco nem nos arquivos reais."""

import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import auditoria  # noqa: E402
import database  # noqa: E402
import main  # noqa: E402
import privacidade  # noqa: E402
import trello  # noqa: E402
from models import Ata, StatusTarefa, Tarefa  # noqa: E402

AGORA = datetime(2026, 11, 23, 12, 0)


def _arquivo(pasta: Path, nome: str, dias: int, conteudo: str = "x" * 100) -> Path:
    pasta.mkdir(parents=True, exist_ok=True)
    caminho = pasta / nome
    caminho.write_text(conteudo, encoding="utf-8")
    momento = (AGORA - timedelta(days=dias)).timestamp()
    os.utime(caminho, (momento, momento))
    return caminho


def _backups():
    return privacidade.pasta_backups()


def _cenario():
    """Banco de verdade + arquivos de idades variadas."""
    database.salvar_ata(Ata(tipo_reuniao="Daily", resumo="Fictício"), "a.txt")
    t = privacidade.PASTA_TRANSCRICOES
    o = privacidade.PASTA_SAIDA
    b = _backups()
    return {
        "transcricao_velha": _arquivo(t, "velha.txt", 120),
        "transcricao_nova": _arquivo(t, "nova.txt", 10),
        "html_velho": _arquivo(o, "ata_velha_20260701_1000.html", 91),
        "html_no_limite": _arquivo(o, "ata_limite_20260825_1000.html", 89),
        "html_novo": _arquivo(o, "ata_nova_20261120_1000.html", 3),
        "outro_tipo": _arquivo(o, "anotacoes.md", 400),
        # Backups: os 3 mais recentes ficam sempre, mesmo velhos.
        "b1": _arquivo(b, "agenteht_b1.db", 200),
        "b2": _arquivo(b, "agenteht_b2.db", 150),
        "b3": _arquivo(b, "agenteht_b3.db", 100),
        "b4": _arquivo(b, "agenteht_b4.db", 60),
        "b5": _arquivo(b, "agenteht_b5.db", 45),
        "b6": _arquivo(b, "agenteht_b6.db", 40),
    }


def _existentes(arquivos):
    return {nome for nome, caminho in arquivos.items() if caminho.exists()}


# ── limpar-dados ──────────────────────────────────────────────────────────


def test_simulacao_nao_altera_nada():
    arquivos = _cenario()
    antes = {c: c.stat().st_mtime for c in arquivos.values()}
    banco = database.DB_PATH.read_bytes()

    relatorio = privacidade.limpar_dados(agora=AGORA)

    assert not relatorio.aplicado
    assert _existentes(arquivos) == set(arquivos)
    assert {c: c.stat().st_mtime for c in arquivos.values()} == antes
    assert database.DB_PATH.read_bytes() == banco
    assert auditoria.listar(evento=auditoria.DADOS_EXPURGADOS) == []
    nomes = {a.caminho.name for a in relatorio.candidatos}
    assert nomes == {"velha.txt", "ata_velha_20260701_1000.html", "agenteht_b1.db",
                     "agenteht_b2.db", "agenteht_b3.db"}


def test_aplicar_apaga_por_idade_e_mantem_os_3_backups_mais_recentes():
    arquivos = _cenario()

    relatorio = privacidade.limpar_dados(aplicar=True, agora=AGORA)

    assert _existentes(arquivos) == {
        "transcricao_nova", "html_no_limite", "html_novo", "outro_tipo", "b4", "b5", "b6",
    }
    assert len(relatorio.apagados) == 5
    assert relatorio.bytes_liberados == 500
    # b4, b5 e b6 passaram dos 30 dias, mas são os 3 mais recentes: ficam.
    assert sorted(a.caminho.name for a in relatorio.backups_protegidos) == [
        "agenteht_b4.db", "agenteht_b5.db", "agenteht_b6.db",
    ]


def test_os_3_backups_mais_recentes_ficam_mesmo_vencidos():
    for i, dias in enumerate((400, 300, 200, 100, 90), start=1):
        _arquivo(_backups(), f"agenteht_{i}.db", dias)

    relatorio = privacidade.limpar_dados(aplicar=True, agora=AGORA)

    assert sorted(p.name for p in _backups().glob("*.db")) == [
        "agenteht_3.db", "agenteht_4.db", "agenteht_5.db",
    ]
    assert len(relatorio.backups_protegidos) == 3


def _conteudo_do_banco():
    with sqlite3.connect(database.DB_PATH) as conexao:
        return [list(conexao.execute(f"SELECT * FROM {t} ORDER BY id")) for t in ("reunioes", "tarefas")]


def test_nunca_toca_no_banco_principal():
    _cenario()
    banco = _conteudo_do_banco()
    # Mesmo se a pasta de backups for a pasta do banco, ele não entra.
    velho = (AGORA - timedelta(days=999)).timestamp()
    os.utime(database.DB_PATH, (velho, velho))

    privacidade.limpar_dados(aplicar=True, agora=AGORA)

    assert database.DB_PATH.is_file()
    assert _conteudo_do_banco() == banco  # só a auditoria ganha o evento do expurgo
    assert database.listar_atas()


def test_banco_principal_dentro_da_pasta_de_backups_e_ignorado(monkeypatch):
    pasta = database.DB_PATH.parent
    monkeypatch.setattr(privacidade, "pasta_backups", lambda: pasta)
    database.inicializar_banco()
    velho = (AGORA - timedelta(days=999)).timestamp()
    os.utime(database.DB_PATH, (velho, velho))
    for i in range(4):
        _arquivo(pasta, f"agenteht_extra{i}.db", 500 + i)

    privacidade.limpar_dados(aplicar=True, agora=AGORA)

    assert database.DB_PATH.is_file()


def test_retencao_configuravel_por_variavel(monkeypatch):
    arquivos = _cenario()
    monkeypatch.setenv("AGENTEHT_RETENCAO_DIAS", "5")
    monkeypatch.setenv("AGENTEHT_RETENCAO_BACKUPS_DIAS", "300")

    privacidade.limpar_dados(aplicar=True, agora=AGORA)

    assert "transcricao_nova" not in _existentes(arquivos)  # 10 dias > 5
    assert "html_novo" in _existentes(arquivos)  # 3 dias
    assert {"b1", "b2", "b3", "b4", "b5", "b6"} <= _existentes(arquivos)  # nenhum passa de 300


@pytest.mark.parametrize("valor", ["0", "-1", "abc", "1.5"])
def test_retencao_invalida_e_recusada(monkeypatch, valor):
    monkeypatch.setenv("AGENTEHT_RETENCAO_DIAS", valor)
    with pytest.raises(privacidade.PrivacidadeError):
        privacidade.carregar_config()


def test_expurgo_aplicado_e_auditado_so_com_contagens():
    _cenario()
    privacidade.limpar_dados(aplicar=True, agora=AGORA)

    [evento] = auditoria.listar(evento=auditoria.DADOS_EXPURGADOS)
    assert evento.detalhes == {
        "transcricoes": 1, "htmls": 1, "backups": 3, "bytes_liberados": 500, "falhas": 0,
        "backups_protegidos": 3, "retencao_dias": 90, "retencao_backups_dias": 30,
    }


def test_falha_ao_apagar_um_arquivo_nao_interrompe_os_outros(monkeypatch):
    arquivos = _cenario()
    original = Path.unlink

    def unlink(self, *args, **kwargs):
        if self.name == "velha.txt":
            raise PermissionError("em uso")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    relatorio = privacidade.limpar_dados(aplicar=True, agora=AGORA)

    assert relatorio.falhas == ["velha.txt: PermissionError"]
    assert "html_velho" not in _existentes(arquivos)


def test_cli_limpar_dados_simula_por_padrao(monkeypatch, capsys):
    arquivos = _cenario()
    monkeypatch.setattr(privacidade, "datetime", _Relogio)

    assert main.comando_limpar_dados([]) == 0

    saida = capsys.readouterr().out
    assert "simulação (nada foi apagado)" in saida
    assert "velha.txt" in saida and "Seriam apagados 5 arquivo(s)" in saida
    assert "limpar-dados --aplicar" in saida
    assert _existentes(arquivos) == set(arquivos)


def test_cli_limpar_dados_aplicar(monkeypatch, capsys):
    _cenario()
    monkeypatch.setattr(privacidade, "datetime", _Relogio)

    assert main.comando_limpar_dados(["--aplicar"]) == 0
    assert "5 arquivo(s) apagado(s)" in capsys.readouterr().out


def test_cli_limpar_dados_com_variavel_invalida(monkeypatch, capsys):
    monkeypatch.setenv("AGENTEHT_RETENCAO_BACKUPS_DIAS", "zero")
    assert main.comando_limpar_dados([]) == 2
    assert "AGENTEHT_RETENCAO_BACKUPS_DIAS" in capsys.readouterr().err


def test_main_despacha_limpar_dados(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["main.py", "limpar-dados"])
    assert main.main() == 0
    assert "LIMPAR DADOS" in capsys.readouterr().out


class _Relogio(datetime):
    @classmethod
    def now(cls, tz=None):
        return AGORA


# ── atas excluir ──────────────────────────────────────────────────────────

TRANSCRICAO = "Paula: texto fictício da reunião sobre o orçamento."


def _ata_com_tarefas(arquivo="reuniao_ficticia.txt", transcricao=TRANSCRICAO) -> int:
    return database.salvar_ata(
        Ata(
            tipo_reuniao="Planejamento",
            resumo="Orçamento fictício revisado por Paula Teixeira.",
            tarefas=[Tarefa(tarefa="Revisar planilha confidencial", responsavel="Paula Teixeira"),
                     Tarefa(tarefa="Enviar proposta", responsavel="Rui Prado")],
        ),
        arquivo,
        transcricao=transcricao,
    )


def _arquivos_da_ata(base="reuniao_ficticia"):
    htmls = [
        _arquivo(privacidade.PASTA_SAIDA, f"ata_{base}_20261120_1000.html", 3),
        _arquivo(privacidade.PASTA_SAIDA, f"ata_{base}_20261121_1000_rascunho.html", 2),
    ]
    cache = _arquivo(privacidade.PASTA_TRANSCRICOES, f"{base}.txt", 3)
    return htmls, cache


@pytest.fixture
def trello_falso(monkeypatch):
    arquivados = []
    falhar = set()

    def arquivar(card_id, config=None):
        if card_id in falhar:
            raise trello.TrelloError("Trello fora do ar (simulado).")
        arquivados.append(card_id)

    monkeypatch.setattr(trello, "carregar_config", lambda **kwargs: object())
    monkeypatch.setattr(trello, "arquivar_cartao", arquivar)
    return type("T", (), {"arquivados": arquivados, "falhar": falhar})


def _dar_cartoes(ata_id):
    with sqlite3.connect(database.DB_PATH) as conexao:
        conexao.execute("UPDATE tarefas SET trello_card_id = 'card' || id WHERE ata_id = ?", (ata_id,))


def test_excluir_sem_confirmar_nao_muda_nada(trello_falso, capsys):
    ata_id = _ata_com_tarefas()
    htmls, cache = _arquivos_da_ata()

    assert main.comando_atas(["excluir", str(ata_id)]) == 2

    assert database.buscar_ata(ata_id).total_tarefas == 2
    assert all(h.exists() for h in htmls) and cache.exists()
    assert not _backups().exists()
    saida = capsys.readouterr().out
    assert "simulação (nada foi apagado)" in saida and "--confirmar" in saida
    assert auditoria.listar(evento=auditoria.ATA_EXCLUIDA) == []


def test_excluir_com_confirmar_faz_backup_e_apaga_tudo(trello_falso, capsys):
    ata_id = _ata_com_tarefas()
    outra = _ata_com_tarefas("outra.txt", "Rui: outra reunião fictícia.")
    _dar_cartoes(ata_id)
    htmls, cache = _arquivos_da_ata()
    html_de_outra, _ = _arquivos_da_ata("outra")

    assert main.comando_atas(["excluir", str(ata_id), "--confirmar"]) == 0

    with pytest.raises(database.AtaNaoEncontradaError):
        database.buscar_ata(ata_id)
    assert [t for t in database.listar_tarefas() if t.ata_id == ata_id] == []
    assert database.buscar_ata(outra).total_tarefas == 2  # as outras atas ficam
    assert not any(h.exists() for h in htmls) and not cache.exists()
    assert all(h.exists() for h in html_de_outra)
    assert sorted(trello_falso.arquivados) == ["card1", "card2"]

    [backup] = _backups().glob(f"*_antes_exclusao_ata_{ata_id}.db")
    with sqlite3.connect(backup) as conexao:
        assert conexao.execute("SELECT COUNT(*) FROM reunioes WHERE id = ?", (ata_id,)).fetchone()[0] == 1
    assert "EXCLUÍDA" in capsys.readouterr().out


def test_falha_no_trello_e_tolerada_com_aviso(trello_falso, capsys):
    ata_id = _ata_com_tarefas()
    _dar_cartoes(ata_id)
    trello_falso.falhar.add("card2")

    assert main.comando_atas(["excluir", str(ata_id), "--confirmar"]) == 0

    assert trello_falso.arquivados == ["card1"]
    assert "Cartão card2 (tarefa #2) não foi arquivado" in capsys.readouterr().err
    with pytest.raises(database.AtaNaoEncontradaError):
        database.buscar_ata(ata_id)
    [falha] = auditoria.listar(evento=auditoria.TRELLO_FALHOU)
    assert falha.detalhes["card_id"] == "card2"


def test_trello_sem_configuracao_nao_impede_a_exclusao(monkeypatch, capsys):
    ata_id = _ata_com_tarefas()
    _dar_cartoes(ata_id)

    def sem_config(**kwargs):
        raise trello.ConfiguracaoTrelloError("Configure TRELLO_API_KEY no .env.")

    monkeypatch.setattr(trello, "carregar_config", sem_config)

    resultado = privacidade.excluir_ata(ata_id, confirmar=True)

    assert resultado.aplicado and resultado.cartoes_arquivados == 0
    assert "card1" in resultado.avisos[0] and "card2" in resultado.avisos[0]


def test_arquivos_de_outra_ata_com_o_mesmo_nome_ficam(trello_falso):
    ata_id = _ata_com_tarefas()
    _ata_com_tarefas(transcricao="Rui: mesma origem, outra reunião fictícia.")  # mesmo arquivo
    htmls, cache = _arquivos_da_ata()

    resultado = privacidade.excluir_ata(ata_id, confirmar=True)

    assert all(h.exists() for h in htmls) and cache.exists()
    assert resultado.arquivos_compartilhados == 1
    assert "mesmo nome" in resultado.avisos[0]


def test_html_de_arquivo_com_prefixo_parecido_nao_e_apagado(trello_falso):
    ata_id = _ata_com_tarefas("reuniao.txt", "Rui: reunião fictícia.")
    parecido = _arquivo(privacidade.PASTA_SAIDA, "ata_reuniao_exemplo_20261120_1000.html", 1)
    proprio = _arquivo(privacidade.PASTA_SAIDA, "ata_reuniao_20261120_1000.html", 1)

    privacidade.excluir_ata(ata_id, confirmar=True)

    assert parecido.exists() and not proprio.exists()


def test_auditoria_da_exclusao_so_tem_ids_e_contagens(trello_falso):
    ata_id = _ata_com_tarefas()
    _dar_cartoes(ata_id)
    _arquivos_da_ata()
    antes = [(r.id, r.hash) for r in auditoria.listar(limite=None)]

    privacidade.excluir_ata(ata_id, confirmar=True)

    [evento] = auditoria.listar(evento=auditoria.ATA_EXCLUIDA)
    assert evento.entidade_id == ata_id
    assert evento.detalhes["tarefas"] == 2 and evento.detalhes["cartoes_arquivados"] == 2
    assert evento.detalhes["htmls_apagados"] == 2 and evento.detalhes["transcricoes_apagadas"] == 1
    texto = json.dumps(evento.detalhes, ensure_ascii=False)
    for proibido in ("Paula", "Rui", "Orçamento", "planilha", "reuniao_ficticia"):
        assert proibido not in texto
    # A auditoria anterior continua lá, intacta, e a cadeia segue íntegra.
    depois = {(r.id, r.hash) for r in auditoria.listar(limite=None)}
    assert set(antes) <= depois
    assert auditoria.verificar().integra


def test_excluir_ata_inexistente(capsys):
    assert main.comando_atas(["excluir", "99", "--confirmar"]) == 2
    assert "Ata 99 não encontrada." in capsys.readouterr().err


def test_ata_excluida_sai_da_memoria_e_das_tarefas(trello_falso):
    ata_id = _ata_com_tarefas()
    assert database.buscar_atas_por_palavra_chave("orçamento fictício")

    privacidade.excluir_ata(ata_id, confirmar=True)

    assert database.buscar_atas_por_palavra_chave("orçamento fictício") == []
    assert database.tarefas_sem_cartao() == []
    assert all(t.status is not StatusTarefa.PENDENTE or t.ata_id != ata_id for t in database.listar_tarefas())
