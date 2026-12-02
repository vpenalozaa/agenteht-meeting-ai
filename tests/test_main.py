"""Testes da CLI: aviso ao n8n depois de salvar o HTML (sem API e sem rede)."""

import sys
from pathlib import Path

import pytest
import requests

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import exportar_html  # noqa: E402
import main  # noqa: E402
from models import Ata  # noqa: E402

ATA = Ata(tipo_reuniao="Alinhamento semanal", resumo="Escopo da release 2.4 fechado.")


class _Resposta:
    """Resposta HTTP mínima, com o `raise_for_status` do requests."""

    def __init__(self, status_code: int = 200):
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Error", response=self)


class _Cli:
    """Estado da CLI simulada: o webhook falso e a pasta onde o HTML é salvo."""

    def __init__(self, saida: Path):
        self.saida = saida
        self.chamadas = []
        self.resultado = _Resposta(200)  # o que o webhook devolve; exceção é lançada

    def post(self, url, **kwargs):
        self.chamadas.append((url, kwargs))
        if isinstance(self.resultado, Exception):
            raise self.resultado
        return self.resultado


@pytest.fixture
def cli(tmp_path, monkeypatch):
    """CLI com o agente e o webhook simulados, salvando o HTML numa pasta temporária."""
    transcricao = tmp_path / "reuniao.txt"
    transcricao.write_text("Ana: vamos fechar o escopo da release.", encoding="utf-8")
    cli = _Cli(tmp_path / "output")
    monkeypatch.setattr(main, "analisar_reuniao", lambda *args, **kwargs: ATA)
    monkeypatch.setattr(
        main, "salvar_html", lambda ata, nome: exportar_html.salvar_html(ata, nome, cli.saida)
    )
    monkeypatch.setattr(main.requests, "post", cli.post)
    # Sem ler o .env real: a URL do webhook só vem do ambiente do teste.
    monkeypatch.setattr(main, "carregar_env", lambda *args, **kwargs: False)
    monkeypatch.delenv("N8N_WEBHOOK_URL", raising=False)
    # Estes testes cobrem o envio logo após gerar a ata: revisão humana
    # desligada (com ela ligada, o envio só acontece na aprovação).
    monkeypatch.setenv("AGENTEHT_REVISAO", "0")
    # Etapa 6c: sem endereço de teste nada é enviado. Estes testes usam a
    # compatibilidade: modo teste + o destinatário padrão antigo do workflow.
    monkeypatch.setenv("AGENTEHT_EMAIL_TESTE", "teste@exemplo.com")
    monkeypatch.setenv("AGENTEHT_EMAIL_PADRAO", "voce@exemplo.com")
    monkeypatch.setattr(sys, "argv", ["main.py", str(transcricao), "--html"])
    return cli


def test_webhook_recebe_o_arquivo_o_assunto_e_os_destinatarios(cli, capsys):
    assert main.main() == 0

    (arquivo,) = cli.saida.iterdir()
    assert cli.chamadas == [
        (
            "http://127.0.0.1:5678/webhook/nova-ata",
            {
                "json": {
                    "arquivo": arquivo.name,
                    "assunto": "[TESTE] Ata de Reunião — Alinhamento semanal — "
                               "destinatários reais: v***@exemplo.com",
                    "destinatarios": ["teste@exemplo.com"],
                    "modo": "teste",
                },
                "timeout": 15,
            },
        )
    ]
    assert "n8n notificado" in capsys.readouterr().out


def test_url_do_webhook_vem_da_variavel_de_ambiente(cli, monkeypatch):
    monkeypatch.setenv("N8N_WEBHOOK_URL", "http://n8n.interno:5678/webhook/outra-ata")  # verificar-segredos: ficticio

    assert main.main() == 0

    assert [url for url, _ in cli.chamadas] == ["http://n8n.interno:5678/webhook/outra-ata"]  # verificar-segredos: ficticio


def test_variavel_de_ambiente_vazia_usa_a_url_padrao(cli, monkeypatch):
    monkeypatch.setenv("N8N_WEBHOOK_URL", "  ")

    assert main.main() == 0

    assert [url for url, _ in cli.chamadas] == ["http://127.0.0.1:5678/webhook/nova-ata"]


@pytest.mark.parametrize(
    ("falha", "motivo"),
    [
        (requests.ConnectionError("conexão recusada"), "o n8n está rodando?"),
        (requests.Timeout("tempo esgotado"), "não respondeu em 15 segundos"),
        (requests.ConnectTimeout("tempo esgotado ao conectar"), "não respondeu em 15 segundos"),
        (_Resposta(404), "erro HTTP 404"),
        (_Resposta(500), "erro HTTP 500"),
    ],
)
def test_falha_no_webhook_so_avisa_e_o_programa_termina_normalmente(cli, capsys, falha, motivo):
    cli.resultado = falha

    assert main.main() == 0

    saida = capsys.readouterr()
    assert len(list(cli.saida.iterdir())) == 1
    assert "HTML salvo em" in saida.out
    assert "n8n notificado" not in saida.out
    assert "Não foi possível notificar o n8n" in saida.err
    assert motivo in saida.err
    assert "A ata foi salva normalmente" in saida.err


def test_sem_a_opcao_html_o_webhook_nao_e_chamado(cli, monkeypatch):
    monkeypatch.setattr(sys, "argv", sys.argv[:-1])

    assert main.main() == 0

    assert cli.chamadas == []
    assert not cli.saida.exists()


def test_se_o_html_nao_for_salvo_o_webhook_nao_e_chamado(cli, monkeypatch):
    def falhar(ata, nome):
        raise OSError("disco cheio")

    monkeypatch.setattr(main, "salvar_html", falhar)

    assert main.main() == 1

    assert cli.chamadas == []
