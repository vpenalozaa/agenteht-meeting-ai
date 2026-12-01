"""Cliente mínimo da API REST do Trello (https://api.trello.com/1).

Só fala HTTP: não conhece o banco. Quem liga as tarefas aos cartões é
integracao_trello.py.

Configuração (no .env):
    TRELLO_API_KEY, TRELLO_TOKEN       credenciais (nunca exibidas)
    TRELLO_LISTA_A_FAZER               lista das tarefas pendentes
    TRELLO_LISTA_EM_ANDAMENTO          lista das em andamento
    TRELLO_LISTA_CONCLUIDO             lista das concluídas
Tarefa cancelada não tem lista: o cartão é arquivado (closed=true).

Segredos: a chave e o token vão no cabeçalho Authorization, nunca na URL,
então não aparecem nas exceções do requests. Toda mensagem de erro é montada
aqui (sem repassar `str()` de exceções nem o corpo da resposta) e ainda passa
por `_sem_segredos`, que troca qualquer ocorrência da chave ou do token por
"***".
"""

import os
from dataclasses import dataclass, field
from pathlib import Path

import requests
import ambiente

from models import StatusTarefa

API_URL = "https://api.trello.com/1"
TIMEOUT_SEGUNDOS = 15

_RAIZ = Path(__file__).resolve().parent.parent

VAR_CHAVE = "TRELLO_API_KEY"
VAR_TOKEN = "TRELLO_TOKEN"
# Status → variável do .env com o id da lista. Cancelada: cartão arquivado.
VAR_LISTA = {
    StatusTarefa.PENDENTE: "TRELLO_LISTA_A_FAZER",
    StatusTarefa.EM_ANDAMENTO: "TRELLO_LISTA_EM_ANDAMENTO",
    StatusTarefa.CONCLUIDA: "TRELLO_LISTA_CONCLUIDO",
}
NOME_LISTA = {
    StatusTarefa.PENDENTE: "A fazer",
    StatusTarefa.EM_ANDAMENTO: "Em andamento",
    StatusTarefa.CONCLUIDA: "Concluído",
}


# ── Erros ─────────────────────────────────────────────────────────────────


class TrelloError(Exception):
    """Falha previsível ao falar com o Trello, com mensagem pronta e sem segredos.

    `interromper` diz se não adianta tentar as próximas tarefas (credencial,
    rede, limite, lista inexistente): o envio para no primeiro erro desses.
    """

    interromper = False


class ConfiguracaoTrelloError(TrelloError):
    interromper = True


class CredenciaisInvalidasError(TrelloError):
    interromper = True


class NaoEncontradoError(TrelloError):
    interromper = True


class SemConexaoError(TrelloError):
    interromper = True


class LimiteRequisicoesError(TrelloError):
    interromper = True


class TrelloIndisponivelError(TrelloError):
    interromper = True


# ── Configuração ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ConfigTrello:
    # repr=False: um print/log acidental da config não mostra os segredos.
    api_key: str = field(repr=False)
    token: str = field(repr=False)
    listas: dict = field(default_factory=dict)  # StatusTarefa → id da lista ou None

    def lista_do_status(self, status: StatusTarefa) -> str | None:
        return self.listas.get(StatusTarefa(status))


def _carregar_env() -> None:
    """Lê o .env (nunca no modo demonstração: veja ambiente.py). Os testes trocam."""
    ambiente.carregar_env()


def carregar_config(exigir_credenciais: bool = True) -> ConfigTrello:
    """Configuração do Trello a partir do ambiente / .env.

    Sem chave ou token (e `exigir_credenciais`), levanta
    ConfiguracaoTrelloError citando só os nomes das variáveis.
    """
    _carregar_env()
    api_key = os.getenv(VAR_CHAVE, "").strip()
    token = os.getenv(VAR_TOKEN, "").strip()
    if exigir_credenciais:
        faltando = [nome for nome, valor in ((VAR_CHAVE, api_key), (VAR_TOKEN, token)) if not valor]
        if faltando:
            raise ConfiguracaoTrelloError(
                f"Configure {' e '.join(faltando)} no .env para usar o Trello."
            )
    listas = {status: (os.getenv(var, "").strip() or None) for status, var in VAR_LISTA.items()}
    return ConfigTrello(api_key=api_key, token=token, listas=listas)


def _sem_segredos(texto: str, config: ConfigTrello | None) -> str:
    if config is None:
        return texto
    for segredo in (config.api_key, config.token):
        if segredo:
            texto = texto.replace(segredo, "***")
    return texto


# ── HTTP ──────────────────────────────────────────────────────────────────


def _cabecalhos(config: ConfigTrello) -> dict:
    return {
        "Accept": "application/json",
        "Authorization": (
            f'OAuth oauth_consumer_key="{config.api_key}", oauth_token="{config.token}"'
        ),
    }


def _erro_http(status: int, contexto: str) -> TrelloError:
    if status in (401, 403):
        return CredenciaisInvalidasError(
            f"O Trello recusou as credenciais (HTTP {status}) ao {contexto}. "
            f"Confira {VAR_CHAVE} e {VAR_TOKEN} no .env."
        )
    if status == 404:
        return NaoEncontradoError(
            f"O Trello não encontrou o recurso ao {contexto} (HTTP 404). "
            "Confira se o id da lista ou do cartão existe e se o token tem acesso ao quadro."
        )
    if status == 429:
        return LimiteRequisicoesError(
            f"Limite de requisições do Trello atingido ao {contexto} (HTTP 429). "
            "Espere alguns segundos e rode de novo."
        )
    if status >= 500:
        return TrelloIndisponivelError(
            f"O Trello está com problema (HTTP {status}) ao {contexto}. Tente mais tarde."
        )
    if status == 400:
        # O Trello responde 400 para id de lista mal formado ou inexistente.
        return NaoEncontradoError(
            f"O Trello rejeitou a requisição ao {contexto} (HTTP 400). "
            "Confira os ids das listas no .env (use: python src/main.py trello quadros)."
        )
    return TrelloError(f"O Trello respondeu com erro HTTP {status} ao {contexto}.")


def _requisitar(
    metodo: str,
    caminho: str,
    contexto: str,
    config: ConfigTrello,
    params: dict | None = None,
):
    """Chama a API e devolve o JSON; qualquer falha vira TrelloError sem segredos."""
    if ambiente.demo_travado():
        raise TrelloError(f"Trello: {ambiente.MENSAGEM_INDISPONIVEL} ({contexto}).")
    try:
        try:
            resposta = requests.request(
                metodo,
                f"{API_URL}{caminho}",
                headers=_cabecalhos(config),
                params=params,
                timeout=TIMEOUT_SEGUNDOS,
            )
        # Timeout antes: o timeout de conexão também é um ConnectionError.
        except requests.Timeout:
            raise SemConexaoError(
                f"O Trello não respondeu em {TIMEOUT_SEGUNDOS} segundos ao {contexto}."
            ) from None
        except requests.ConnectionError:
            raise SemConexaoError(
                f"Sem conexão com o Trello ao {contexto} (verifique a internet)."
            ) from None
        except requests.RequestException as erro:
            raise TrelloError(
                f"Falha na requisição ao Trello ao {contexto} ({type(erro).__name__})."
            ) from None
        if resposta.status_code >= 400:
            raise _erro_http(resposta.status_code, contexto)
        try:
            return resposta.json()
        except ValueError:
            raise TrelloError(f"Resposta inesperada do Trello ao {contexto}.") from None
    except TrelloError as erro:
        # Defesa extra: nenhuma mensagem sai daqui com a chave ou o token.
        erro.args = (_sem_segredos(str(erro), config),)
        raise


# ── Cartões ───────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Cartao:
    id: str
    url: str | None


def nome_do_cartao(tarefa) -> str:
    return tarefa.descricao


def descricao_do_cartao(tarefa) -> str:
    """Responsável, reunião de origem e prazo original (texto), em Markdown."""
    titulo = tarefa.tipo_reuniao or "Reunião"
    data = f" — {tarefa.data_reuniao}" if tarefa.data_reuniao else ""
    return "\n".join(
        [
            f"**Responsável:** {tarefa.responsavel or 'sem responsável definido'}",
            f"**Reunião de origem:** {titulo}{data} "
            f"({tarefa.arquivo_origem}, ata #{tarefa.ata_id})",
            f"**Prazo original:** {tarefa.prazo or 'sem prazo definido'}",
            "",
            f"_Criado pelo AgenteHT a partir da tarefa #{tarefa.id}._",
        ]
    )


def vencimento(prazo_data: str | None) -> str | None:
    """"AAAA-MM-DD" como due do Trello, ao meio-dia UTC (9h em Brasília).

    Só a data (meia-noite UTC) apareceria no Trello como o dia anterior no
    fuso de Brasília.
    """
    return f"{prazo_data}T12:00:00.000Z" if prazo_data else None


def vencimento_do_cartao(tarefa) -> str | None:
    return vencimento(tarefa.prazo_data)


def atualizar_vencimento(
    card_id: str, prazo_data: str, config: ConfigTrello | None = None
) -> None:
    """Define a data de entrega do cartão a partir do `prazo_data` da tarefa."""
    config = config or carregar_config()
    _requisitar(
        "PUT",
        f"/cards/{card_id}",
        f"atualizar o vencimento do cartão {card_id}",
        config,
        {"due": vencimento(prazo_data)},
    )


def criar_cartao(tarefa, lista_id: str | None = None, config: ConfigTrello | None = None) -> Cartao:
    """Cria o cartão da tarefa na lista do status dela (ou em `lista_id`)."""
    config = config or carregar_config()
    status = StatusTarefa(tarefa.status)
    lista_id = lista_id or config.lista_do_status(status)
    if not lista_id:
        variavel = VAR_LISTA.get(status, "a lista")
        raise ConfiguracaoTrelloError(
            f"Configure {variavel} no .env com o id da lista do Trello "
            "(use: python src/main.py trello quadros)."
        )
    params = {
        "idList": lista_id,
        "name": nome_do_cartao(tarefa),
        "desc": descricao_do_cartao(tarefa),
        "pos": "bottom",
    }
    vencimento = vencimento_do_cartao(tarefa)
    if vencimento:
        params["due"] = vencimento
    dados = _requisitar("POST", "/cards", f"criar o cartão da tarefa #{tarefa.id}", config, params)
    return Cartao(id=dados["id"], url=dados.get("shortUrl") or dados.get("url"))


def mover_cartao(card_id: str, lista_id: str, config: ConfigTrello | None = None) -> None:
    """Move o cartão para a lista (e desarquiva, se a tarefa saiu de cancelada)."""
    config = config or carregar_config()
    _requisitar(
        "PUT",
        f"/cards/{card_id}",
        f"mover o cartão {card_id}",
        config,
        {"idList": lista_id, "closed": "false"},
    )


def arquivar_cartao(card_id: str, config: ConfigTrello | None = None) -> None:
    config = config or carregar_config()
    _requisitar(
        "PUT", f"/cards/{card_id}", f"arquivar o cartão {card_id}", config, {"closed": "true"}
    )


# ── Quadros e listas (para descobrir os ids) ──────────────────────────────


@dataclass(frozen=True)
class ItemTrello:
    id: str
    nome: str


def listar_quadros(config: ConfigTrello | None = None) -> list[ItemTrello]:
    """Quadros abertos a que o token tem acesso."""
    config = config or carregar_config()
    dados = _requisitar(
        "GET", "/members/me/boards", "listar os quadros", config,
        {"filter": "open", "fields": "name"},
    )
    return [ItemTrello(id=item["id"], nome=item.get("name", "")) for item in dados]


def listar_listas(board_id: str, config: ConfigTrello | None = None) -> list[ItemTrello]:
    """Listas abertas do quadro, na ordem em que aparecem."""
    config = config or carregar_config()
    dados = _requisitar(
        "GET", f"/boards/{board_id}/lists", f"listar as listas do quadro {board_id}", config,
        {"filter": "open", "fields": "name"},
    )
    return [ItemTrello(id=item["id"], nome=item.get("name", "")) for item in dados]
