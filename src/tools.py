"""Ferramentas (tools) que o agente pode decidir usar durante a análise."""

import sys

from agents import RunContextWrapper, function_tool

from anonimizacao import participantes
from database import (
    buscar_atas_por_palavra_chave,
    fonte_da_transcricao,
    hash_transcricao,
    nomes_de_responsaveis,
)
from datas import data_iso, formatar_br
from guardrails import ContextoAnalise

# Limita o texto devolvido ao modelo: só as reuniões mais recentes.
MAX_REUNIOES = 3


def _formatar_registro(registro: dict) -> str:
    ata = registro.get("ata", {})
    # A data real da reunião é o que o agente deve citar; a de registro é
    # só o momento em que a ata foi salva (fallback para atas antigas).
    if ata.get("data_reuniao"):
        quando = f"Reunião de {ata['data_reuniao']}"
    else:
        quando = f"Reunião sem data informada (ata registrada em {registro.get('data_registro', '?')})"
    linhas = [
        f"- {quando} (arquivo: {registro.get('arquivo_origem', '?')}) — "
        f"{ata.get('tipo_reuniao', '?')}",
        f"  Resumo: {ata.get('resumo', '')}",
    ]
    for decisao in ata.get("decisoes", []):
        linhas.append(f"  Decisão: {decisao.get('decisao', '')}")
    for tarefa in ata.get("tarefas", []):
        prazo = tarefa.get("prazo") or "não definido"
        if data := data_iso(tarefa.get("prazo_data")):
            prazo += f" ({formatar_br(data)})"
        linhas.append(
            f"  Tarefa: {tarefa.get('tarefa', '')} "
            f"(responsável: {tarefa.get('responsavel') or 'não definido'}, "
            f"prazo: {prazo})"
        )
    return "\n".join(linhas)


def _falantes_da_reuniao(registro: dict) -> list[str]:
    """Participantes da reunião antiga, lidos da transcrição salva (se ainda existir)."""
    fonte = fonte_da_transcricao(registro.get("arquivo_origem") or "")
    if fonte is None:
        return []
    try:
        return participantes(fonte.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return []


def _proteger(texto: str, registros: list[dict], anonimizador) -> str:
    """Anonimiza o resultado com o mesmo mapeamento da transcrição.

    Antes, registra como pessoas os responsáveis de todas as atas do banco e
    os falantes das reuniões devolvidas: assim os nomes das atas antigas
    também viram marcadores (novos, quando ainda não existiam).
    """
    nomes = list(nomes_de_responsaveis())
    for registro in registros:
        nomes += _falantes_da_reuniao(registro)
    anonimizador.registrar_pessoas(nomes)
    anonimizador.consultas_historico += 1
    return anonimizador.anonimizar(texto, historico=True)


def _buscar_reuniao_anterior(
    termo: str, transcricao_atual: str | None = None, anonimizador=None
) -> str:
    """Texto devolvido ao modelo. Cada reunião aparece uma vez só, a própria
    reunião em análise (mesma transcrição, numa reanálise) fica de fora, e só
    entram atas aprovadas: rascunho e rejeitada não são memória do agente.

    Com a anonimização ligada, o termo pedido pelo modelo (que pode ter
    marcadores) é traduzido para os valores reais antes da busca local, e o
    resultado volta anonimizado: dados reais de outras reuniões não saem da
    máquina.
    """
    termo_real = anonimizador.restaurar(termo) if anonimizador is not None else termo
    registros = buscar_atas_por_palavra_chave(termo_real)
    if transcricao_atual:
        atual = hash_transcricao(transcricao_atual)
        registros = [r for r in registros if r.get("hash_transcricao") != atual]
    print(
        f"🔎  Consultando histórico: '{termo}' → {len(registros)} reunião(ões)",
        file=sys.stderr,
        flush=True,
    )
    if not registros:
        texto = f"Nenhuma reunião anterior no histórico menciona '{termo}'."
        return _proteger(texto, [], anonimizador) if anonimizador is not None else texto
    cabecalho = (
        f"{len(registros)} reunião(ões) anterior(es) mencionam '{termo}'. "
        f"Mais recentes primeiro (até {MAX_REUNIOES}):"
    )
    usados = registros[:MAX_REUNIOES]
    texto = "\n".join([cabecalho, *(_formatar_registro(r) for r in usados)])
    if anonimizador is not None:
        return _proteger(texto, usados, anonimizador)
    return texto


@function_tool
def buscar_reuniao_anterior(ctx: RunContextWrapper[ContextoAnalise], termo: str) -> str:
    """Busca no histórico reuniões anteriores que mencionam um termo.

    Use para dar contexto a assuntos recorrentes: projetos, releases,
    clientes, sistemas ou pendências citados na reunião atual. Devolve o
    resumo, as decisões e as tarefas das reuniões encontradas.

    Args:
        termo: Palavra-chave ou expressão curta a buscar (ex: "release 2.4",
            "migração de autenticação", "cliente Vega").
    """
    # Guarda o resultado no contexto: se o modelo for trocado no meio da
    # análise, o próximo recebe o que já foi consultado (ver agent.py).
    consultas = ctx.context.consultas_historico
    if termo not in consultas:
        consultas[termo] = _buscar_reuniao_anterior(
            termo, ctx.context.transcricao, ctx.context.anonimizador
        )
    return consultas[termo]
