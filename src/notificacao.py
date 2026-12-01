"""Envio da ata por e-mail via n8n: plano de envio seguro + aviso ao webhook.

Núcleo sem print usado pela CLI (main.notificar_n8n, que mostra as mensagens)
e pela interface (servicos.aprovar_ata / reenviar_email). O n8n lê o arquivo
HTML da sua pasta /files e envia UM e-mail por destinatário (ninguém vê o
endereço dos outros). Payload do webhook:

    {"arquivo": "ata_....html", "assunto": "...", "destinatarios": [...],
     "modo": "teste" | "producao"}

Para quem vai (`planejar_envio`), como no follow-up:
- modo teste (padrão): com AGENTEHT_EMAIL_TESTE (ou, na falta dele,
  FOLLOWUP_EMAIL_TESTE) definido, o e-mail vai só para esse endereço, e o
  assunto indica os destinatários reais mascarados;
- produção: só com a opção explícita (`--producao` na CLI; na interface, a
  caixa "Enviar aos destinatários reais" + confirmação). Cada destinatário
  da ata recebe o seu;
- sem destinatários na ata: só vale o destinatário padrão antigo
  (AGENTEHT_EMAIL_PADRAO, o endereço que ficava fixo no workflow), e só em
  modo teste; sem ele, nada é enviado e o motivo é explicado;
- sem endereço de teste e sem a opção de produção: nada é enviado.

A URL pode ser trocada por N8N_WEBHOOK_URL no .env; o padrão usa 127.0.0.1
porque no Windows "localhost" pode demorar a resolver e estourar o timeout.

Auditoria e data/email_ata.log recebem só o nome do arquivo, o modo, as
contagens e os e-mails mascarados (nunca completos) e o motivo da falha.
"""

import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import requests
import ambiente

import auditoria
import database
from destinatarios import email_valido, mascarar_lista
from models import Ata

_RAIZ = Path(__file__).resolve().parent.parent

N8N_WEBHOOK_URL_PADRAO = "http://127.0.0.1:5678/webhook/nova-ata"
N8N_TIMEOUT_SEGUNDOS = 15

VAR_EMAIL_TESTE = "AGENTEHT_EMAIL_TESTE"
VAR_EMAIL_TESTE_ALTERNATIVA = "FOLLOWUP_EMAIL_TESTE"
VAR_EMAIL_PADRAO = "AGENTEHT_EMAIL_PADRAO"

MODO_TESTE = "teste"
MODO_PRODUCAO = "producao"


def _carregar_env() -> None:
    """Lê o .env (nunca no modo demonstração: veja ambiente.py). Os testes trocam."""
    ambiente.carregar_env()


def url_do_webhook() -> str:
    """N8N_WEBHOOK_URL do .env na raiz do projeto, ou o padrão."""
    _carregar_env()
    return os.getenv("N8N_WEBHOOK_URL", "").strip() or N8N_WEBHOOK_URL_PADRAO


def motivo_da_falha(erro: requests.RequestException, url: str) -> str:
    # Timeout vem antes: o timeout de conexão também é um ConnectionError.
    if isinstance(erro, requests.Timeout):
        return f"o n8n não respondeu em {N8N_TIMEOUT_SEGUNDOS} segundos"
    if isinstance(erro, requests.ConnectionError):
        return f"não houve conexão com {url} (o n8n está rodando?)"
    if isinstance(erro, requests.HTTPError) and erro.response is not None:
        return f"o n8n respondeu com o erro HTTP {erro.response.status_code}"
    return str(erro)


# ── Configuração do envio ─────────────────────────────────────────────────


# A demo pública não mostra nomes de variáveis do .env.
MOTIVO_NA_DEMO = f"E-mail da ata: {ambiente.MENSAGEM_INDISPONIVEL} (nada é enviado)."


@dataclass(frozen=True)
class ConfigEnvio:
    email_teste: str | None = field(default=None, repr=False)
    variavel_teste: str | None = None  # de onde veio o endereço de teste
    email_padrao: str | None = field(default=None, repr=False)


def _email_do_ambiente(variavel: str) -> str | None:
    return os.getenv(variavel, "").strip().casefold() or None


def carregar_config() -> ConfigEnvio:
    """AGENTEHT_EMAIL_TESTE (ou FOLLOWUP_EMAIL_TESTE) e AGENTEHT_EMAIL_PADRAO."""
    _carregar_env()
    teste, variavel = None, None
    for nome in (VAR_EMAIL_TESTE, VAR_EMAIL_TESTE_ALTERNATIVA):
        if valor := _email_do_ambiente(nome):
            teste, variavel = valor, nome
            break
    return ConfigEnvio(teste, variavel, _email_do_ambiente(VAR_EMAIL_PADRAO))


def assunto_base(ata: Ata) -> str:
    data = f" ({ata.data_reuniao})" if ata.data_reuniao else ""
    return f"Ata de Reunião — {ata.tipo_reuniao}{data}"


@dataclass(frozen=True)
class PlanoEnvio:
    """Para quem o e-mail da ata vai (ou por que não vai)."""

    modo: str | None  # MODO_TESTE, MODO_PRODUCAO ou None (nada a enviar)
    assunto: str
    enviar_para: tuple[str, ...] = field(default=(), repr=False)  # endereços do payload
    reais: tuple[str, ...] = field(default=(), repr=False)  # quem receberia de verdade
    motivo: str | None = None  # por que nada será enviado
    usa_padrao_legado: bool = False

    @property
    def enviar(self) -> bool:
        return self.modo is not None and bool(self.enviar_para)

    @property
    def para_mascarado(self) -> list[str]:
        return mascarar_lista(self.enviar_para)

    @property
    def reais_mascarados(self) -> list[str]:
        return mascarar_lista(self.reais)

    def descricao(self) -> str:
        """Frase segura (e-mails mascarados) do que acontece com o envio."""
        if not self.enviar:
            return self.motivo or "Nada a enviar."
        if self.modo == MODO_PRODUCAO:
            return (f"Produção: {len(self.enviar_para)} destinatário(s) recebem um e-mail cada "
                    f"({', '.join(self.para_mascarado)}).")
        origem = " (destinatário padrão antigo)" if self.usa_padrao_legado else ""
        return (f"Modo teste: o e-mail vai só para {self.para_mascarado[0]}; destinatários "
                f"reais{origem}: {len(self.reais)} ({', '.join(self.reais_mascarados)}).")


def planejar_envio(
    destinatarios, ata: Ata, producao: bool = False, config: ConfigEnvio | None = None
) -> PlanoEnvio:
    """Decide para quem vai o e-mail (veja a docstring do módulo). Não envia nada."""
    config = config or carregar_config()
    base = assunto_base(ata)
    destinatarios = tuple(destinatarios or ())
    if producao:
        if not destinatarios:
            return PlanoEnvio(None, base, motivo=(
                "E-mail não enviado: a ata não tem destinatários. Informe quem deve receber "
                "(o destinatário padrão antigo só vale em modo teste)."))
        return PlanoEnvio(MODO_PRODUCAO, base, destinatarios, destinatarios)

    legado = not destinatarios and config.email_padrao is not None
    reais = destinatarios or ((config.email_padrao,) if legado else ())
    if not reais:
        if ambiente.demo_travado():
            return PlanoEnvio(None, base, motivo=MOTIVO_NA_DEMO)
        return PlanoEnvio(None, base, motivo=(
            "E-mail não enviado: a ata não tem destinatários e não há endereço padrão "
            f"({VAR_EMAIL_PADRAO}). Informe quem deve receber a ata."))
    if config.email_teste is None:
        if ambiente.demo_travado():
            return PlanoEnvio(None, base, reais=reais, motivo=MOTIVO_NA_DEMO)
        return PlanoEnvio(None, base, reais=reais, motivo=(
            "E-mail não enviado: o envio está em modo teste, mas nenhum endereço de teste "
            f"foi definido ({VAR_EMAIL_TESTE} ou {VAR_EMAIL_TESTE_ALTERNATIVA} no .env). "
            "Para enviar aos destinatários reais, use a opção de produção."))
    if not email_valido(config.email_teste):
        return PlanoEnvio(None, base, reais=reais, motivo=(
            f"E-mail não enviado: o endereço de teste ({config.variavel_teste}) não é um "
            "e-mail válido."))
    assunto = f"[TESTE] {base} — destinatários reais: {', '.join(mascarar_lista(reais))}"
    return PlanoEnvio(MODO_TESTE, assunto, (config.email_teste,), reais,
                      usa_padrao_legado=legado)


# ── Envio ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ResultadoAviso:
    enviado: bool
    motivo: str | None = None  # por que falhou (sem segredos: só a URL do webhook local)
    plano: PlanoEnvio | None = None


def registrar_log(linha: str) -> None:
    """Anexa a data/email_ata.log; falha ao gravar o log não interrompe nada."""
    arquivo = database.caminho().parent / "email_ata.log"
    try:
        arquivo.parent.mkdir(parents=True, exist_ok=True)
        with arquivo.open("a", encoding="utf-8") as saida:
            saida.write(f"{datetime.now().isoformat(timespec='seconds')}  "
                        f"{auditoria.limpar_mensagem(linha)}\n")
    except OSError:
        pass


def _detalhes(nome_arquivo: str, plano: PlanoEnvio, origem: str, por: str | None) -> dict:
    detalhes = {
        "arquivo": nome_arquivo, "via": "n8n", "modo": plano.modo or "nenhum",
        "origem": origem, "destinatarios": len(plano.reais),
        "destinatarios_mascarados": plano.reais_mascarados,
        "enviados": len(plano.enviar_para), "enviados_para": plano.para_mascarado,
    }
    if plano.usa_padrao_legado:
        detalhes["padrao_legado"] = True
    if por:
        detalhes["por"] = por
    return detalhes


def _log(ata_id, situacao: str, detalhes: dict, motivo: str | None = None) -> None:
    partes = [
        f"ata={ata_id}", situacao, f"modo={detalhes['modo']}", f"origem={detalhes['origem']}",
        f"destinatarios={detalhes['destinatarios']}",
        f"para={','.join(detalhes['enviados_para']) or '-'}",
    ]
    if motivo:
        partes.append(f"motivo={motivo}")
    registrar_log("  ".join(partes))


def avisar_ata(
    nome_arquivo: str,
    ata_id: int | None = None,
    url: str | None = None,
    plano: PlanoEnvio | None = None,
    origem: str = "aprovacao",
    por: str | None = None,
) -> ResultadoAviso:
    """POST ao webhook com o arquivo, o assunto e os destinatários do plano.

    Nunca levanta erro de rede. Sem plano que envie (sem destinatários, sem
    endereço de teste...), nada é chamado: o motivo volta no resultado e vai
    para a auditoria (`email_ata_nao_enviado`) e o log.
    """
    ambiente.exigir_fora_da_demo("E-mail da ata (n8n)")
    if plano is None:
        raise ValueError("avisar_ata precisa do plano de envio (planejar_envio).")
    detalhes = _detalhes(nome_arquivo, plano, origem, por)
    if not plano.enviar:
        auditoria.registrar(auditoria.EMAIL_ATA_NAO_ENVIADO, "ata", ata_id,
                            {**detalhes, "motivo": plano.motivo})
        _log(ata_id, "nao_enviado", detalhes, plano.motivo)
        return ResultadoAviso(False, plano.motivo, plano)
    url = url or url_do_webhook()
    payload = {
        "arquivo": nome_arquivo, "assunto": plano.assunto,
        "destinatarios": list(plano.enviar_para), "modo": plano.modo,
    }
    try:
        resposta = requests.post(url, json=payload, timeout=N8N_TIMEOUT_SEGUNDOS)
        resposta.raise_for_status()
    except requests.RequestException as erro:
        motivo = motivo_da_falha(erro, url)
        auditoria.registrar(auditoria.EMAIL_ATA_FALHOU, "ata", ata_id, {**detalhes, "erro": motivo})
        _log(ata_id, "falhou", detalhes, motivo)
        return ResultadoAviso(False, motivo, plano)
    auditoria.registrar(auditoria.EMAIL_ATA_ENVIADO, "ata", ata_id, detalhes)
    _log(ata_id, "enviado", detalhes)
    return ResultadoAviso(True, None, plano)
