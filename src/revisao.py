"""Revisão humana das atas: rascunho → aprovada ou rejeitada.

Com a revisão ligada (AGENTEHT_REVISAO=1, o padrão), a ata gerada pela IA é
gravada como rascunho e não tem efeito nenhum: não dispara o e-mail, não
cria cartões, não entra na cobrança nem na memória (busca no histórico).
Os efeitos só acontecem depois de `aprovar`. Com AGENTEHT_REVISAO=0, a ata é
aprovada automaticamente, e isso fica registrado na auditoria.

- `aprovar`: grava quem aprovou e quando. As ações automáticas (HTML + n8n,
  Trello) ficam com a CLI (main.py), que já sabe executá-las.
- `aprovar_sem_revisao`: a aprovação automática pedida na criação ("Aprovar
  e enviar automaticamente", desligada por padrão): `revisada_por` diz que
  foi automática e quem pediu, e a auditoria marca `pula_revisao`.
- `definir_destinatarios`: valida (destinatarios.py) e grava a lista; na
  edição, só em rascunho.
- `rejeitar`: exige motivo; cancela as tarefas em aberto da ata e arquiva os
  cartões do Trello que existirem (falha no Trello só vira aviso).

Tudo é auditado (auditoria.py), sem conteúdo da ata.
"""

import getpass
import os
from dataclasses import dataclass, field
from pathlib import Path

import ambiente

import auditoria
import database
import destinatarios as validacao
from database import (
    REVISAO_APROVADA,
    REVISOR_AUTOMATICO,
    REVISOR_AUTOMATICO_CRIACAO,
    AtaRegistrada,
    ResultadoGravacao,
)
from integracao_trello import sincronizar_status
from models import StatusTarefa

_RAIZ = Path(__file__).resolve().parent.parent

VAR_REVISAO = "AGENTEHT_REVISAO"
_VALORES_DESLIGADO = {"0", "false", "nao", "não", "n", "no", "off"}


def _carregar_env() -> None:
    """Lê o .env (nunca no modo demonstração: veja ambiente.py). Os testes trocam."""
    ambiente.carregar_env()


def revisao_ligada() -> bool:
    """AGENTEHT_REVISAO do .env: ligada por padrão; só "0" (ou false/não/off) desliga.

    Valor desconhecido mantém a revisão ligada: na dúvida, nada sai sem aprovação.
    """
    _carregar_env()
    return os.getenv(VAR_REVISAO, "").strip().casefold() not in _VALORES_DESLIGADO


REVISOR_DEMO = "Visitante da demonstração"


def revisor_padrao() -> str:
    """Usuário do sistema operacional, para `revisada_por`."""
    if ambiente.demo_travado():
        return REVISOR_DEMO
    try:
        return getpass.getuser() or "desconhecido"
    except Exception:  # noqa: BLE001 - getuser pode falhar sem variável de usuário
        return "desconhecido"


# ── Auditoria da gravação (chamada pelo agente) ───────────────────────────


def auditar_gravacao(resultado: ResultadoGravacao) -> None:
    """Eventos da gravação de uma ata: gerada/atualizada, volta ao rascunho e
    aprovação automática. Só ids, contagens, status e o nome do arquivo."""
    base = {"arquivo": resultado.arquivo_origem, "status_revisao": resultado.status_revisao}
    if resultado.nova:
        auditoria.registrar(
            auditoria.ATA_GERADA, "ata", resultado.ata_id,
            {**base, "tarefas": resultado.total_tarefas},
        )
    else:
        detalhes = {**base, "conteudo_mudou": resultado.conteudo_mudou,
                    "tarefas": resultado.total_tarefas}
        if resultado.sincronizacao is not None:
            sinc = resultado.sincronizacao
            detalhes["sincronizacao"] = {
                "mantidas": sinc.mantidas, "novas": sinc.novas,
                "removidas": sinc.removidas, "preservadas": sinc.preservadas,
            }
        auditoria.registrar(auditoria.ATA_ATUALIZADA, "ata", resultado.ata_id, detalhes)
    if resultado.voltou_para_rascunho:
        auditoria.registrar(
            auditoria.ATA_VOLTOU_PARA_RASCUNHO, "ata", resultado.ata_id,
            {"status_anterior": resultado.status_anterior, "motivo": "reanalise_mudou_conteudo"},
        )
    if resultado.aprovada_automaticamente:
        auditoria.registrar(
            auditoria.ATA_APROVADA, "ata", resultado.ata_id,
            {"automatica": True, "por": REVISOR_AUTOMATICO},
        )


# ── Aprovar e rejeitar ────────────────────────────────────────────────────


def aprovar(ata_id: int, por: str | None = None) -> AtaRegistrada:
    """Aprova um rascunho (RevisaoError se não for rascunho) e audita."""
    por = (por or "").strip() or revisor_padrao()
    registro = database.aprovar_ata(ata_id, por)
    auditoria.registrar(
        auditoria.ATA_APROVADA, "ata", ata_id,
        {"automatica": False, "por": por, "arquivo": registro.arquivo_origem,
         "tarefas": registro.total_tarefas},
    )
    return registro


def aprovar_sem_revisao(ata_id: int, pedido_por: str | None = None) -> AtaRegistrada:
    """Aprova o rascunho sem conferência humana, a pedido de quem criou a ata.

    `revisada_por` fica "automático, sem revisão humana (pedido por X)", e a
    auditoria registra `automatica` e `pula_revisao`.
    """
    pedido_por = (pedido_por or "").strip() or revisor_padrao()
    por = f"{REVISOR_AUTOMATICO_CRIACAO} (pedido por {pedido_por})"
    registro = database.aprovar_ata(ata_id, por)
    auditoria.registrar(
        auditoria.ATA_APROVADA, "ata", ata_id,
        {"automatica": True, "pula_revisao": True, "por": por, "origem": "criacao",
         "arquivo": registro.arquivo_origem, "tarefas": registro.total_tarefas},
    )
    return registro


def definir_destinatarios(
    ata_id: int, entrada, por: str | None = None, na_criacao: bool = False
) -> AtaRegistrada:
    """Valida e grava os destinatários (DestinatariosError se inválidos).

    Edição (padrão): só em rascunho (RevisaoError). Na criação (`na_criacao`),
    também numa ata já aprovada automaticamente. Auditado só com contagens e
    e-mails mascarados.
    """
    emails = validacao.validar(entrada)
    anterior, registro = database.definir_destinatarios(
        ata_id, emails, somente_rascunho=not na_criacao
    )
    if list(anterior) != emails:
        auditoria.registrar(
            auditoria.DESTINATARIOS_ALTERADOS, "ata", ata_id,
            {"antes": len(anterior), "depois": len(emails),
             "destinatarios_mascarados": validacao.mascarar_lista(emails),
             "origem": "criacao" if na_criacao else "edicao",
             "por": (por or "").strip() or revisor_padrao()},
        )
    return registro


@dataclass
class ResultadoRejeicao:
    ata: AtaRegistrada
    status_anterior: str
    canceladas: list[int] = field(default_factory=list)
    cartoes_arquivados: int = 0
    avisos: list[str] = field(default_factory=list)  # falhas no Trello (já no log)


def rejeitar(
    ata_id: int, motivo: str, por: str | None = None, sincronizar=None
) -> ResultadoRejeicao:
    """Rejeita a ata, cancela as tarefas em aberto e arquiva os cartões delas.

    O banco é gravado primeiro, numa transação; o Trello vem depois e uma
    falha lá não desfaz a rejeição (fica nos avisos e no log). `sincronizar`
    troca a função que leva o status ao Trello (o modo demonstração passa uma
    simulação); o padrão é `integracao_trello.sincronizar_status`.
    """
    sincronizar = sincronizar or sincronizar_status
    por = (por or "").strip() or revisor_padrao()
    registro, anterior, canceladas = database.rejeitar_ata(ata_id, motivo, por)
    resultado = ResultadoRejeicao(ata=registro, status_anterior=anterior)
    auditoria.registrar(
        auditoria.ATA_REJEITADA, "ata", ata_id,
        {"por": por, "motivo": registro.motivo_rejeicao, "status_anterior": anterior,
         "tarefas_canceladas": len(canceladas)},
    )
    for tarefa_id, status_anterior in canceladas:
        resultado.canceladas.append(tarefa_id)
        auditoria.registrar(
            auditoria.TAREFA_STATUS_ALTERADO, "tarefa", tarefa_id,
            {"de": status_anterior, "para": StatusTarefa.CANCELADA.value,
             "origem": "rejeicao_da_ata", "ata_id": ata_id},
        )
        try:
            tarefa = database.buscar_tarefa(tarefa_id)
        except database.TarefaError:
            continue
        sincronizacao = sincronizar(tarefa)  # nunca levanta erro do Trello
        if sincronizacao is None:
            continue
        if sincronizacao.feito:
            resultado.cartoes_arquivados += 1
        else:
            resultado.avisos.append(sincronizacao.mensagem)
    return resultado


def esta_aprovada(status_revisao: str | None) -> bool:
    return status_revisao == REVISAO_APROVADA
