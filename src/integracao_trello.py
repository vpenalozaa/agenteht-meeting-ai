"""Liga as tarefas do banco aos cartões do Trello.

- `enviar_tarefas`: cria um cartão para cada tarefa sem `trello_card_id` e
  não cancelada, na lista do status dela, e grava o id logo depois de criar.
  Rodar de novo não duplica: quem já tem cartão não entra, e duas tarefas da
  mesma ata com a mesma chave (descrição + responsável normalizados) nunca
  viram dois cartões.
- `sincronizar_status`: depois de mudar o status no AgenteHT, move o cartão
  (ou arquiva, se cancelada). Uma falha aqui só gera aviso: o status local já
  foi gravado e não é desfeito.

Erros vão para o log `agenteht.trello` e para data/trello.log, sempre sem a
chave e o token (as mensagens vêm prontas de trello.py).

Auditoria: cartão criado, movido, arquivado, vencimento atualizado e falhas
viram eventos em auditoria.py (só ids da tarefa, da ata e do cartão; nunca
a descrição nem a URL do cartão, que leva o texto da tarefa).
"""

import logging
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime

import auditoria
import database
import trello
from database import TarefaRegistrada, chave_tarefa
from models import StatusTarefa

log = logging.getLogger("agenteht.trello")


def _auditar_falha(tarefa_id: int, operacao: str, erro: Exception, card_id: str | None = None) -> None:
    auditoria.registrar(
        auditoria.TRELLO_FALHOU, "tarefa", tarefa_id,
        {"operacao": operacao, "card_id": card_id, "erro": f"{type(erro).__name__}: {erro}"},
    )


def registrar_erro(mensagem: str) -> None:
    """Loga e anexa a data/trello.log; uma falha ao gravar o arquivo é ignorada."""
    log.warning(mensagem)
    arquivo = database.caminho().parent / "trello.log"
    try:
        arquivo.parent.mkdir(parents=True, exist_ok=True)
        with arquivo.open("a", encoding="utf-8") as saida:
            saida.write(f"{datetime.now().isoformat(timespec='seconds')}  {mensagem}\n")
    except OSError:
        pass


# ── Envio ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ItemEnvio:
    tarefa: TarefaRegistrada
    lista: str  # nome da lista de destino ("A fazer", ...)
    url: str | None = None


@dataclass
class RelatorioEnvio:
    simulado: bool
    criados: list[ItemEnvio] = field(default_factory=list)  # ou "seriam criados"
    repetidas: list[TarefaRegistrada] = field(default_factory=list)
    ja_tinham_cartao: list[TarefaRegistrada] = field(default_factory=list)
    listas_faltando: list[str] = field(default_factory=list)  # variáveis do .env
    erros: list[str] = field(default_factory=list)
    interrompido: bool = False


def _lista_de_destino(status: StatusTarefa) -> str:
    return trello.NOME_LISTA[StatusTarefa(status)]


def enviar_tarefas(ata_id: int | None = None, simular: bool = False) -> RelatorioEnvio:
    """Cria no Trello os cartões das tarefas que ainda não têm.

    Com `simular`, não carrega credenciais nem chama a API: só diz o que
    seria criado. Erros de configuração (credenciais ou listas faltando)
    levantam ConfiguracaoTrelloError antes de qualquer chamada. Erros da API
    ficam no relatório; os que tornam inútil continuar (credencial, rede,
    limite, lista inexistente) interrompem o envio. Os cartões já criados
    continuam gravados.
    """
    relatorio = RelatorioEnvio(simulado=simular)
    candidatas = database.tarefas_sem_cartao(ata_id)

    # Segurança contra duplicatas: nada que repita (ata, chave) de uma tarefa
    # que já tem cartão ou que já vai ser enviada nesta rodada.
    vistas = database.chaves_com_cartao()
    a_enviar: list[TarefaRegistrada] = []
    for tarefa in candidatas:
        chave = (tarefa.ata_id, chave_tarefa(tarefa.descricao, tarefa.responsavel))
        if chave in vistas:
            relatorio.repetidas.append(tarefa)
            continue
        vistas.add(chave)
        a_enviar.append(tarefa)

    config = trello.carregar_config(exigir_credenciais=not simular)
    necessarias = {t.status for t in a_enviar}
    relatorio.listas_faltando = [
        trello.VAR_LISTA[status]
        for status in trello.VAR_LISTA
        if status in necessarias and not config.lista_do_status(status)
    ]

    if simular:
        relatorio.criados = [ItemEnvio(t, _lista_de_destino(t.status)) for t in a_enviar]
        return relatorio
    if relatorio.listas_faltando:
        raise trello.ConfiguracaoTrelloError(
            f"Configure {', '.join(relatorio.listas_faltando)} no .env com o id da lista "
            "do Trello (use: python src/main.py trello quadros)."
        )

    for tarefa in a_enviar:
        # Confere de novo logo antes de criar: outra execução pode ter enviado.
        atual = database.buscar_tarefa(tarefa.id)
        if atual.trello_card_id or atual.status is StatusTarefa.CANCELADA:
            relatorio.ja_tinham_cartao.append(atual)
            continue
        try:
            cartao = trello.criar_cartao(atual, config=config)
        except trello.TrelloError as erro:
            mensagem = f"Tarefa #{atual.id}: {erro}"
            relatorio.erros.append(mensagem)
            registrar_erro(mensagem)
            _auditar_falha(atual.id, "criar", erro)
            if erro.interromper:
                relatorio.interrompido = True
                break
            continue
        if database.registrar_cartao(atual.id, cartao.id, cartao.url):
            relatorio.criados.append(ItemEnvio(atual, _lista_de_destino(atual.status), cartao.url))
            auditoria.registrar(
                auditoria.TRELLO_CARTAO_CRIADO, "tarefa", atual.id,
                {"ata_id": atual.ata_id, "card_id": cartao.id,
                 "lista": _lista_de_destino(atual.status)},
            )
        else:
            # Outra execução gravou um cartão no meio do caminho: desfaz o nosso.
            relatorio.ja_tinham_cartao.append(atual)
            try:
                trello.arquivar_cartao(cartao.id, config=config)
            except trello.TrelloError as erro:
                registrar_erro(
                    f"Tarefa #{atual.id}: cartão repetido {cartao.id} não foi arquivado: {erro}"
                )
                _auditar_falha(atual.id, "arquivar_repetido", erro, cartao.id)
            else:
                auditoria.registrar(
                    auditoria.TRELLO_CARTAO_ARQUIVADO, "tarefa", atual.id,
                    {"card_id": cartao.id, "motivo": "cartao_repetido"},
                )
    return relatorio


# ── Sincronização de status ───────────────────────────────────────────────


@dataclass(frozen=True)
class ResultadoSincronizacao:
    feito: bool
    mensagem: str


def sincronizar_status(tarefa: TarefaRegistrada) -> ResultadoSincronizacao | None:
    """Leva o status atual da tarefa para o cartão dela.

    Devolve None quando a tarefa não tem cartão (nada a fazer). Nunca levanta
    erro do Trello: devolve `feito=False` com a mensagem, já registrada no log.
    """
    if not tarefa.trello_card_id:
        return None
    status = StatusTarefa(tarefa.status)
    card_id = tarefa.trello_card_id
    operacao = "arquivar" if status is StatusTarefa.CANCELADA else "mover"
    try:
        config = trello.carregar_config()
        if status is StatusTarefa.CANCELADA:
            trello.arquivar_cartao(card_id, config=config)
            auditoria.registrar(
                auditoria.TRELLO_CARTAO_ARQUIVADO, "tarefa", tarefa.id,
                {"card_id": card_id, "status": status.value},
            )
            return ResultadoSincronizacao(True, "cartão arquivado no Trello")
        lista_id = config.lista_do_status(status)
        if not lista_id:
            raise trello.ConfiguracaoTrelloError(
                f"Configure {trello.VAR_LISTA[status]} no .env para mover o cartão."
            )
        trello.mover_cartao(card_id, lista_id, config=config)
        auditoria.registrar(
            auditoria.TRELLO_CARTAO_MOVIDO, "tarefa", tarefa.id,
            {"card_id": card_id, "status": status.value, "lista": _lista_de_destino(status)},
        )
        return ResultadoSincronizacao(True, f"cartão movido para \"{_lista_de_destino(status)}\"")
    except trello.TrelloError as erro:
        mensagem = f"Tarefa #{tarefa.id}: o status mudou aqui, mas o cartão não foi atualizado: {erro}"
        registrar_erro(mensagem)
        _auditar_falha(tarefa.id, operacao, erro, card_id)
        return ResultadoSincronizacao(False, mensagem)


def arquivar_cartoes(cartoes) -> tuple[int, list[str]]:
    """Arquiva os cartões [(tarefa_id, card_id)] de tarefas que deixaram de
    existir (ex.: ata excluída). Nunca levanta erro do Trello: devolve
    (quantos foram arquivados, avisos). Cada resultado é auditado."""
    cartoes = list(cartoes)
    if not cartoes:
        return 0, []
    try:
        config = trello.carregar_config()
    except trello.TrelloError as erro:
        for tarefa_id, card_id in cartoes:
            _auditar_falha(tarefa_id, "arquivar_exclusao", erro, card_id)
        mensagem = (
            f"{len(cartoes)} cartão(ões) não foram arquivados no Trello: {erro} "
            f"Arquive à mão: {', '.join(card for _, card in cartoes)}."
        )
        registrar_erro(mensagem)
        return 0, [mensagem]
    arquivados, avisos = 0, []
    for tarefa_id, card_id in cartoes:
        try:
            trello.arquivar_cartao(card_id, config=config)
        except trello.TrelloError as erro:
            mensagem = f"Cartão {card_id} (tarefa #{tarefa_id}) não foi arquivado: {erro}"
            registrar_erro(mensagem)
            _auditar_falha(tarefa_id, "arquivar_exclusao", erro, card_id)
            avisos.append(mensagem)
            continue
        arquivados += 1
        auditoria.registrar(
            auditoria.TRELLO_CARTAO_ARQUIVADO, "tarefa", tarefa_id,
            {"card_id": card_id, "motivo": "ata_excluida"},
        )
    return arquivados, avisos


# ── Vencimento ────────────────────────────────────────────────────────────


def atualizar_vencimentos(tarefa_ids) -> list[ResultadoSincronizacao]:
    """Leva o `prazo_data` das tarefas para a data de entrega dos cartões.

    Chamada depois que a reanálise ou a deduplicação preencheu o prazo de
    tarefas já existentes (o banco já está gravado). Tarefas sem cartão ou
    sem prazo_data são ignoradas. Nunca levanta erro do Trello: cada falha
    vira `feito=False`, registrada no log, e as outras tarefas seguem.
    """
    resultados = []
    config = None
    for tarefa_id in tarefa_ids:
        try:
            tarefa = database.buscar_tarefa(tarefa_id)
        except (database.TarefaError, sqlite3.Error):
            continue
        if not tarefa.trello_card_id or not tarefa.prazo_data:
            continue
        try:
            config = config or trello.carregar_config()
            trello.atualizar_vencimento(tarefa.trello_card_id, tarefa.prazo_data, config=config)
        except trello.TrelloError as erro:
            mensagem = (
                f"Tarefa #{tarefa.id}: o prazo foi gravado aqui, mas o vencimento do "
                f"cartão não foi atualizado: {erro}"
            )
            registrar_erro(mensagem)
            _auditar_falha(tarefa.id, "vencimento", erro, tarefa.trello_card_id)
            resultados.append(ResultadoSincronizacao(False, mensagem))
            continue
        auditoria.registrar(
            auditoria.TRELLO_VENCIMENTO_ATUALIZADO, "tarefa", tarefa.id,
            {"card_id": tarefa.trello_card_id, "prazo_data": tarefa.prazo_data},
        )
        resultados.append(
            ResultadoSincronizacao(
                True, f"Tarefa #{tarefa.id}: vencimento do cartão em {tarefa.prazo_data}"
            )
        )
    return resultados


def avisar_vencimentos(tarefa_ids) -> None:
    """`atualizar_vencimentos` com os resultados no terminal (para a CLI e o agente)."""
    for resultado in atualizar_vencimentos(tarefa_ids):
        if resultado.feito:
            print(f"🔄  Trello: {resultado.mensagem}.")
        else:
            print(f"⚠️  {resultado.mensagem}", file=sys.stderr)
