"""Limpeza das atas repetidas que já estão no banco (mesma transcrição).

`deduplicar(aplicar=False)` só simula: copia o banco para a memória, roda a
limpeza na cópia e devolve o relatório, sem abrir o arquivo para escrita.
Com `aplicar=True`, primeiro salva um backup em data/backups/ com data e
hora no nome e depois roda exatamente a mesma limpeza no banco, numa
transação.

Em cada grupo de atas com o mesmo `hash_transcricao`:
- fica a ata mais recente (maior data_registro; empate, maior id);
- cada tarefa das atas descartadas é comparada às da ata mantida pela chave
  descrição + responsável (`chave_tarefa`):
  - equivalente: as duas viram uma só, com o status mais avançado
    (pendente < em_andamento < cancelada < concluida) e os vínculos
    externos que faltarem;
  - sem equivalente, mas com status diferente de pendente ou vínculo
    externo: é movida para a ata mantida, para nada que foi acompanhado se
    perder;
  - sem equivalente, pendente e sem vínculo: é descartada junto com a ata.
Atas sem hash (transcrição não encontrada) nunca são agrupadas.
"""

import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import database
from database import (
    chave_tarefa,
    colunas_externas,
    preparar_banco,
    tem_vinculo_externo,
)
from models import StatusTarefa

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
    backup: Path | None = None


def status_mais_avancado(a: str, b: str) -> StatusTarefa:
    return max(StatusTarefa(a), StatusTarefa(b), key=ORDEM_STATUS.__getitem__)


def _contar(conexao: sqlite3.Connection, tabela: str) -> int:
    return conexao.execute(f"SELECT COUNT(*) FROM {tabela}").fetchone()[0]


def _unificar(
    conexao: sqlite3.Connection,
    destino: dict,
    origem: sqlite3.Row,
    externas: list[str],
    agora: str,
) -> None:
    """Junta `origem` em `destino` (que fica) e apaga `origem`."""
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
    mudancas = {"status": status.value, "concluida_em": concluida_em}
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
    alvo: dict[tuple[str, str], list[dict]] = {}
    proxima_posicao = 0
    for linha in conexao.execute(
        "SELECT * FROM tarefas WHERE ata_id = ? ORDER BY posicao", (mantida["id"],)
    ):
        alvo.setdefault(chave_tarefa(linha["descricao"], linha["responsavel"]), []).append(
            dict(linha)
        )
        proxima_posicao = max(proxima_posicao, linha["posicao"] + 1)

    # Da mais recente à mais antiga, como o grupo já vem ordenado.
    for ata in descartadas:
        tarefas = conexao.execute(
            "SELECT * FROM tarefas WHERE ata_id = ? ORDER BY posicao", (ata["id"],)
        ).fetchall()
        for tarefa in tarefas:
            chave = chave_tarefa(tarefa["descricao"], tarefa["responsavel"])
            if alvo.get(chave):
                _unificar(conexao, alvo[chave][0], tarefa, externas, agora)
                relatorio.tarefas_unificadas += 1
            elif tarefa["status"] != StatusTarefa.PENDENTE or tem_vinculo_externo(
                tarefa, externas
            ):
                conexao.execute(
                    "UPDATE tarefas SET ata_id = ?, posicao = ? WHERE id = ?",
                    (mantida["id"], proxima_posicao, tarefa["id"]),
                )
                movida = dict(tarefa) | {"ata_id": mantida["id"], "posicao": proxima_posicao}
                alvo.setdefault(chave, []).append(movida)
                proxima_posicao += 1
                relatorio.tarefas_movidas += 1
            else:
                relatorio.tarefas_descartadas += 1
        # ON DELETE CASCADE leva as tarefas que sobraram (as descartadas).
        conexao.execute("DELETE FROM reunioes WHERE id = ?", (ata["id"],))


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
    pasta = database.DB_PATH.parent / "backups"
    return pasta / f"{database.DB_PATH.stem}_{momento:%Y%m%d_%H%M%S}.db"


def criar_backup() -> Path:
    """Cópia consistente do banco (API de backup do SQLite), antes de alterá-lo."""
    base = caminho_do_backup()
    base.parent.mkdir(parents=True, exist_ok=True)
    # Dois backups no mesmo segundo ganham sufixo em vez de se sobrescreverem.
    destino, numero = base, 1
    while destino.exists():
        numero += 1
        destino = base.with_stem(f"{base.stem}_{numero}")
    with closing(
        sqlite3.connect(f"file:{database.DB_PATH.as_posix()}?mode=ro", uri=True)
    ) as origem, closing(sqlite3.connect(destino)) as copia:
        origem.backup(copia)
    return destino


def deduplicar(aplicar: bool = False) -> RelatorioDeduplicacao:
    """Simula (padrão) ou aplica a limpeza das atas repetidas.

    Na simulação, o arquivo do banco é aberto só para leitura. Ao aplicar, o
    backup é feito antes de qualquer alteração, inclusive das migrações.
    """
    if not database.DB_PATH.is_file():
        return RelatorioDeduplicacao(aplicado=aplicar)

    if not aplicar:
        with closing(
            sqlite3.connect(f"file:{database.DB_PATH.as_posix()}?mode=ro", uri=True)
        ) as origem, closing(sqlite3.connect(":memory:")) as memoria:
            origem.backup(memoria)
            _preparar_conexao(memoria)
            with memoria:
                preparar_banco(memoria)
                return _deduplicar_na_conexao(memoria, aplicado=False)

    backup = criar_backup()
    with closing(_preparar_conexao(sqlite3.connect(database.DB_PATH))) as conexao, conexao:
        preparar_banco(conexao)
        relatorio = _deduplicar_na_conexao(conexao, aplicado=True)
    relatorio.backup = backup
    return relatorio
