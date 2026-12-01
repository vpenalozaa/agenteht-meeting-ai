"""Limpeza das repetições que já estão no banco: atas e tarefas.

`deduplicar(aplicar=False)` só simula: copia o banco para a memória, roda a
limpeza na cópia e devolve o relatório, sem abrir o arquivo para escrita.
Com `aplicar=True`, primeiro salva um backup em data/backups/ com data e
hora no nome e depois roda exatamente a mesma limpeza no banco, numa
transação.

1. Atas repetidas: em cada grupo de atas com o mesmo `hash_transcricao`:
   - fica a ata mais recente (maior data_registro; empate, maior id);
   - cada tarefa das atas descartadas é casada (1 para 1, por similaridade
     da descrição + mesmo responsável; veja similaridade.py) com as da ata
     mantida:
     - com par: as duas viram uma só (veja "Unificar", abaixo);
     - sem par, mas com status diferente de pendente ou vínculo externo: é
       movida para a ata mantida, para nada que foi acompanhado se perder;
     - sem par, pendente e sem vínculo: é descartada junto com a ata.
   Atas sem hash (transcrição não encontrada) nunca são agrupadas.

2. Tarefas parecidas dentro da mesma ata (paráfrases de reanálises
   anteriores): o melhor par é unificado, e a busca se repete até não sobrar
   par. Fica a tarefa com mais vínculos externos; empate, a de status mais
   avançado; empate, a mais antiga (menor id). Duas tarefas com vínculos
   externos diferentes na mesma coluna (ex.: dois cartões do Trello) não
   são unificadas: aparecem como conflito para resolver à mão.

Unificar: a tarefa que fica mantém id e descrição, ganha o status mais
avançado (pendente < em_andamento < cancelada < concluida), os vínculos
externos que faltarem e o responsável, o prazo em texto e o prazo_data que
estiverem vazios nela. Nada já preenchido é sobrescrito. A outra é apagada.
"""

import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import auditoria
import database
from database import (
    colunas_externas,
    completar_tarefa,
    preparar_banco,
    tem_vinculo_externo,
)
from models import StatusTarefa
from similaridade import limiar_configurado, limiar_do_par, parear, similaridade

# Do menos ao mais avançado. Os dois finais vencem os em aberto; concluída
# vence cancelada porque registra trabalho feito.
ORDEM_STATUS = {
    StatusTarefa.PENDENTE: 0,
    StatusTarefa.EM_ANDAMENTO: 1,
    StatusTarefa.CANCELADA: 2,
    StatusTarefa.CONCLUIDA: 3,
}


@dataclass(frozen=True)
class GrupoRepetido:
    """Uma reunião analisada mais de uma vez."""

    arquivo_origem: str
    mantida: int
    mantida_em: str
    descartadas: tuple[int, ...]


@dataclass(frozen=True)
class TarefasParecidas:
    """Duas tarefas da mesma ata que são a mesma (ou o conflito entre elas)."""

    ata_id: int
    mantida: int
    removida: int
    descricao_mantida: str
    descricao_removida: str
    nota: float
    completados: tuple[str, ...] = ()  # campos que a mantida ganhou


@dataclass
class RelatorioDeduplicacao:
    aplicado: bool
    atas_antes: int = 0
    atas_depois: int = 0
    tarefas_antes: int = 0
    tarefas_depois: int = 0
    atas_sem_hash: int = 0
    tarefas_unificadas: int = 0
    tarefas_movidas: int = 0
    tarefas_descartadas: int = 0
    grupos: list[GrupoRepetido] = field(default_factory=list)
    parecidas: list[TarefasParecidas] = field(default_factory=list)
    conflitos: list[TarefasParecidas] = field(default_factory=list)
    # Tarefas que ganharam prazo_data (para levar o vencimento ao Trello).
    prazo_data_preenchido: list[int] = field(default_factory=list)
    backup: Path | None = None


def status_mais_avancado(a: str, b: str) -> StatusTarefa:
    return max(StatusTarefa(a), StatusTarefa(b), key=ORDEM_STATUS.__getitem__)


def _contar(conexao: sqlite3.Connection, tabela: str) -> int:
    return conexao.execute(f"SELECT COUNT(*) FROM {tabela}").fetchone()[0]


def _unificar(
    conexao: sqlite3.Connection,
    destino: dict,
    origem: sqlite3.Row | dict,
    externas: list[str],
    agora: str,
    relatorio: RelatorioDeduplicacao,
) -> tuple[str, ...]:
    """Junta `origem` em `destino` (que fica) e apaga `origem`.

    Devolve os campos de dados que o destino ganhou (responsável, prazo,
    prazo_data).
    """
    status = status_mais_avancado(destino["status"], origem["status"])
    if status is StatusTarefa.CONCLUIDA:
        datas = [
            t["concluida_em"]
            for t in (destino, origem)
            if t["status"] == StatusTarefa.CONCLUIDA and t["concluida_em"]
        ]
        concluida_em = min(datas) if datas else agora
    else:
        concluida_em = None
    completados = completar_tarefa(
        destino, origem["responsavel"], origem["prazo"], origem["prazo_data"]
    )
    mudancas = {"status": status.value, "concluida_em": concluida_em, **completados}
    for coluna in externas:
        if destino[coluna] is None and origem[coluna] is not None:
            mudancas[coluna] = origem[coluna]
    if any(destino[coluna] != valor for coluna, valor in mudancas.items()):
        mudancas["atualizada_em"] = agora
        atribuicoes = ", ".join(f"{coluna} = ?" for coluna in mudancas)
        conexao.execute(
            f"UPDATE tarefas SET {atribuicoes} WHERE id = ?",
            (*mudancas.values(), destino["id"]),
        )
        destino.update(mudancas)
    conexao.execute("DELETE FROM tarefas WHERE id = ?", (origem["id"],))
    if "prazo_data" in completados and destino["id"] not in relatorio.prazo_data_preenchido:
        relatorio.prazo_data_preenchido.append(destino["id"])
    return tuple(completados)


def _tarefas_da_ata(conexao: sqlite3.Connection, ata_id: int) -> list[dict]:
    return [
        dict(linha)
        for linha in conexao.execute(
            "SELECT * FROM tarefas WHERE ata_id = ? ORDER BY posicao", (ata_id,)
        )
    ]


def _limpar_grupo(
    conexao: sqlite3.Connection,
    atas: list[sqlite3.Row],
    externas: list[str],
    relatorio: RelatorioDeduplicacao,
    agora: str,
) -> None:
    mantida, *descartadas = atas
    relatorio.grupos.append(
        GrupoRepetido(
            arquivo_origem=mantida["arquivo_origem"],
            mantida=mantida["id"],
            mantida_em=mantida["data_registro"],
            descartadas=tuple(sorted(a["id"] for a in descartadas)),
        )
    )
    alvo = _tarefas_da_ata(conexao, mantida["id"])
    proxima_posicao = max((t["posicao"] for t in alvo), default=-1) + 1

    # Da mais recente à mais antiga, como o grupo já vem ordenado.
    for ata in descartadas:
        tarefas = _tarefas_da_ata(conexao, ata["id"])
        pares = {
            par.nova: alvo[par.existente]
            for par in parear(
                [(t["descricao"], t["responsavel"]) for t in tarefas],
                [(t["descricao"], t["responsavel"]) for t in alvo],
            )
        }
        for indice, tarefa in enumerate(tarefas):
            destino = pares.get(indice)
            if destino is not None:
                _unificar(conexao, destino, tarefa, externas, agora, relatorio)
                relatorio.tarefas_unificadas += 1
            elif tarefa["status"] != StatusTarefa.PENDENTE or tem_vinculo_externo(
                tarefa, externas
            ):
                conexao.execute(
                    "UPDATE tarefas SET ata_id = ?, posicao = ? WHERE id = ?",
                    (mantida["id"], proxima_posicao, tarefa["id"]),
                )
                alvo.append(tarefa | {"ata_id": mantida["id"], "posicao": proxima_posicao})
                proxima_posicao += 1
                relatorio.tarefas_movidas += 1
            else:
                relatorio.tarefas_descartadas += 1
        # ON DELETE CASCADE leva as tarefas que sobraram (as descartadas).
        conexao.execute("DELETE FROM reunioes WHERE id = ?", (ata["id"],))


# ── Tarefas parecidas dentro da mesma ata ─────────────────────────────────


def _peso(tarefa: dict, externas: list[str]) -> tuple:
    """Maior = deve ficar: mais vínculos, status mais avançado, mais antiga."""
    vinculos = sum(tarefa[coluna] is not None for coluna in externas)
    return (vinculos, ORDEM_STATUS[StatusTarefa(tarefa["status"])], -tarefa["id"])


def _em_conflito(a: dict, b: dict, externas: list[str]) -> bool:
    """Vínculos externos diferentes na mesma coluna (ex.: dois cartões)."""
    return any(
        a[coluna] is not None and b[coluna] is not None and a[coluna] != b[coluna]
        for coluna in externas
    )


def _melhor_par(tarefas: list[dict], ignorar: set, limiar: float):
    melhor = None
    for i, a in enumerate(tarefas):
        for b in tarefas[i + 1:]:
            if frozenset((a["id"], b["id"])) in ignorar:
                continue
            exigido = limiar_do_par(a["responsavel"], b["responsavel"], limiar)
            if exigido is None:
                continue
            nota = similaridade(a["descricao"], b["descricao"])
            if nota >= exigido and (melhor is None or nota > melhor[0]):
                melhor = (nota, a, b)
    return melhor


def _unificar_parecidas(
    conexao: sqlite3.Connection,
    ata_id: int,
    externas: list[str],
    relatorio: RelatorioDeduplicacao,
    agora: str,
) -> None:
    limiar = limiar_configurado()
    ignorar: set[frozenset] = set()
    while True:
        tarefas = _tarefas_da_ata(conexao, ata_id)
        achado = _melhor_par(tarefas, ignorar, limiar)
        if achado is None:
            return
        nota, a, b = achado
        fica, sai = sorted((a, b), key=lambda t: _peso(t, externas), reverse=True)
        registro = dict(
            ata_id=ata_id,
            mantida=fica["id"],
            removida=sai["id"],
            descricao_mantida=fica["descricao"],
            descricao_removida=sai["descricao"],
            nota=round(nota, 2),
        )
        if _em_conflito(fica, sai, externas):
            ignorar.add(frozenset((a["id"], b["id"])))
            relatorio.conflitos.append(TarefasParecidas(**registro))
            continue
        completados = _unificar(conexao, fica, sai, externas, agora, relatorio)
        relatorio.parecidas.append(TarefasParecidas(**registro, completados=completados))


def _deduplicar_na_conexao(conexao: sqlite3.Connection, aplicado: bool) -> RelatorioDeduplicacao:
    """A limpeza em si, sobre uma conexão já preparada (migrada)."""
    relatorio = RelatorioDeduplicacao(aplicado=aplicado)
    relatorio.atas_antes = _contar(conexao, "reunioes")
    relatorio.tarefas_antes = _contar(conexao, "tarefas")
    relatorio.atas_sem_hash = conexao.execute(
        "SELECT COUNT(*) FROM reunioes WHERE hash_transcricao IS NULL"
    ).fetchone()[0]

    externas = colunas_externas(conexao)
    agora = database._agora()
    hashes = [
        linha[0]
        for linha in conexao.execute(
            "SELECT hash_transcricao FROM reunioes WHERE hash_transcricao IS NOT NULL "
            "GROUP BY hash_transcricao HAVING COUNT(*) > 1 ORDER BY MIN(id)"
        )
    ]
    for hash_ in hashes:
        atas = conexao.execute(
            "SELECT id, arquivo_origem, data_registro FROM reunioes "
            "WHERE hash_transcricao = ? ORDER BY data_registro DESC, id DESC",
            (hash_,),
        ).fetchall()
        _limpar_grupo(conexao, atas, externas, relatorio, agora)

    for (ata_id,) in conexao.execute("SELECT id FROM reunioes ORDER BY id").fetchall():
        _unificar_parecidas(conexao, ata_id, externas, relatorio, agora)

    relatorio.atas_depois = _contar(conexao, "reunioes")
    relatorio.tarefas_depois = _contar(conexao, "tarefas")
    return relatorio


def _preparar_conexao(conexao: sqlite3.Connection) -> sqlite3.Connection:
    conexao.row_factory = sqlite3.Row
    conexao.execute("PRAGMA foreign_keys = ON")
    return conexao


def caminho_do_backup(momento: datetime | None = None) -> Path:
    """data/backups/agenteht_AAAAMMDD_HHMMSS.db"""
    momento = momento or datetime.now()
    pasta = database.caminho().parent / "backups"
    return pasta / f"{database.caminho().stem}_{momento:%Y%m%d_%H%M%S}.db"


def criar_backup() -> Path:
    """Cópia consistente do banco (API de backup do SQLite), antes de alterá-lo."""
    return database.criar_backup(caminho_do_backup())


def deduplicar(aplicar: bool = False) -> RelatorioDeduplicacao:
    """Simula (padrão) ou aplica a limpeza das atas e tarefas repetidas.

    Na simulação, o arquivo do banco é aberto só para leitura. Ao aplicar, o
    backup é feito antes de qualquer alteração, inclusive das migrações.
    """
    if not database.caminho().is_file():
        return RelatorioDeduplicacao(aplicado=aplicar)

    if not aplicar:
        with closing(
            sqlite3.connect(f"file:{database.caminho().as_posix()}?mode=ro", uri=True)
        ) as origem, closing(sqlite3.connect(":memory:")) as memoria:
            origem.backup(memoria)
            _preparar_conexao(memoria)
            with memoria:
                preparar_banco(memoria)
                return _deduplicar_na_conexao(memoria, aplicado=False)

    backup = criar_backup()
    with closing(_preparar_conexao(sqlite3.connect(database.caminho()))) as conexao, conexao:
        conexao.execute("BEGIN")
        preparar_banco(conexao)
        relatorio = _deduplicar_na_conexao(conexao, aplicado=True)
    relatorio.backup = backup
    auditoria.registrar(
        auditoria.DEDUPLICACAO_APLICADA, "banco", None,
        {
            "atas_antes": relatorio.atas_antes,
            "atas_depois": relatorio.atas_depois,
            "tarefas_antes": relatorio.tarefas_antes,
            "tarefas_depois": relatorio.tarefas_depois,
            "grupos": len(relatorio.grupos),
            "tarefas_unificadas": relatorio.tarefas_unificadas,
            "tarefas_movidas": relatorio.tarefas_movidas,
            "tarefas_descartadas": relatorio.tarefas_descartadas,
            "parecidas": len(relatorio.parecidas),
            "conflitos": len(relatorio.conflitos),
            "backup": backup.name,
        },
    )
    return relatorio
