"""Histórico de atas em SQLite (data/agenteht.db).

Cada ata vira uma linha da tabela `reunioes`. Os campos de texto têm coluna
própria; as listas (decisões, tarefas, riscos, perguntas abertas) são salvas
como JSON em colunas TEXT, já que o SQLite não tem tipo lista nativo.

O `prazo_data` de cada tarefa vai junto no JSON de `tarefas`; atas antigas,
sem esse campo, são lidas com prazo_data = null. A coluna `data_reuniao_iso`
guarda a data da reunião em "AAAA-MM-DD" (a referência dos prazos), para
consultas por data. Bancos criados antes dela recebem a coluna na
inicialização, sem perder dados (veja `_migrar`).

A busca devolve registros no mesmo formato usado desde a Fase 2:

    {"id": ..., "data_registro": "...", "arquivo_origem": "...", "ata": {...}}

Tarefas com status: além do JSON (mantido para a busca no histórico), cada
tarefa vira uma linha da tabela `tarefas`, ligada à ata por `ata_id`, com
status, datas de criação, atualização e conclusão. Bancos antigos ganham a
tabela na inicialização, populada a partir do JSON das atas já salvas (veja
`_migrar_tarefas`).
"""

import json
import re
import sqlite3
import unicodedata
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from datas import data_iso, interpretar_data
from models import Ata, StatusTarefa, Tarefa

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "agenteht.db"

# Status que ainda esperam ação: só estes podem estar "vencidos".
STATUS_EM_ABERTO = (StatusTarefa.PENDENTE, StatusTarefa.EM_ANDAMENTO)

_SQL_CRIAR_TABELA_TAREFAS = f"""
CREATE TABLE IF NOT EXISTS tarefas (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ata_id        INTEGER NOT NULL REFERENCES reunioes(id) ON DELETE CASCADE,
    posicao       INTEGER NOT NULL,
    descricao     TEXT NOT NULL,
    responsavel   TEXT,
    prazo         TEXT,
    prazo_data    TEXT,
    status        TEXT NOT NULL DEFAULT '{StatusTarefa.PENDENTE}'
                  CHECK (status IN ({", ".join(f"'{s}'" for s in StatusTarefa)})),
    criada_em     TEXT NOT NULL,
    atualizada_em TEXT NOT NULL,
    concluida_em  TEXT,
    UNIQUE (ata_id, posicao)
)
"""


class TarefaError(ValueError):
    """Erro previsível ao consultar ou alterar tarefas, com mensagem pronta."""


class StatusInvalidoError(TarefaError):
    pass


class TarefaNaoEncontradaError(TarefaError):
    pass


@dataclass(frozen=True)
class TarefaRegistrada:
    """Uma tarefa da tabela `tarefas`, com os dados da ata de origem."""

    id: int
    ata_id: int
    descricao: str
    responsavel: str | None
    prazo: str | None
    prazo_data: str | None
    status: StatusTarefa
    criada_em: str
    atualizada_em: str
    concluida_em: str | None
    arquivo_origem: str
    data_reuniao: str | None

    def prazo_exibicao(self) -> str | None:
        """Prazo original com a data em DD/MM/AAAA ao lado, como na ata."""
        return Tarefa(
            tarefa=self.descricao, prazo=self.prazo, prazo_data=self.prazo_data
        ).prazo_exibicao()

    def vencida(self, hoje: date) -> bool:
        prazo = data_iso(self.prazo_data)
        return self.status in STATUS_EM_ABERTO and prazo is not None and prazo < hoje

_CAMPOS_LISTA = ("decisoes", "tarefas", "riscos", "perguntas_abertas")

_SQL_CRIAR_TABELA = """
CREATE TABLE IF NOT EXISTS reunioes (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    arquivo_origem    TEXT NOT NULL,
    data_registro     TEXT NOT NULL,
    data_reuniao      TEXT,
    data_reuniao_iso  TEXT,
    tipo_reuniao      TEXT NOT NULL,
    resumo            TEXT NOT NULL,
    decisoes          TEXT NOT NULL DEFAULT '[]',
    tarefas           TEXT NOT NULL DEFAULT '[]',
    riscos            TEXT NOT NULL DEFAULT '[]',
    perguntas_abertas TEXT NOT NULL DEFAULT '[]'
)
"""

# Colunas que entraram depois da primeira versão da tabela: nome → tipo.
_COLUNAS_NOVAS = {"data_reuniao_iso": "TEXT"}


def normalizar(texto: str) -> str:
    """Minúsculas e sem acentos, para 'Migração' casar com 'migracao'."""
    decomposto = unicodedata.normalize("NFKD", texto.casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def _conectar() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conexao = sqlite3.connect(DB_PATH)
    conexao.row_factory = sqlite3.Row
    # O SQLite só aplica chaves estrangeiras com isto ligado, por conexão.
    conexao.execute("PRAGMA foreign_keys = ON")
    return conexao


def _agora() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _iso(texto: str | None) -> str | None:
    data = interpretar_data(texto)
    return data.isoformat() if data else None


def _migrar(conexao: sqlite3.Connection) -> None:
    """Adiciona as colunas que faltam em um banco antigo, sem tocar nos dados.

    `ALTER TABLE ... ADD COLUMN` só acrescenta a coluna (com NULL nas linhas
    existentes); depois, `data_reuniao_iso` é preenchida a partir do texto de
    `data_reuniao` quando ele traz uma data completa.
    """
    existentes = {linha["name"] for linha in conexao.execute("PRAGMA table_info(reunioes)")}
    for nome, tipo in _COLUNAS_NOVAS.items():
        if nome not in existentes:
            conexao.execute(f"ALTER TABLE reunioes ADD COLUMN {nome} {tipo}")
    if "data_reuniao_iso" not in existentes:
        linhas = conexao.execute(
            "SELECT id, data_reuniao FROM reunioes WHERE data_reuniao IS NOT NULL"
        ).fetchall()
        conexao.executemany(
            "UPDATE reunioes SET data_reuniao_iso = ? WHERE id = ?",
            [(_iso(linha["data_reuniao"]), linha["id"]) for linha in linhas],
        )


def _inserir_tarefas(
    conexao: sqlite3.Connection, ata_id: int, tarefas: list[dict], criada_em: str
) -> int:
    """Grava as tarefas de uma ata como pendentes; devolve quantas entraram.

    `posicao` é o índice da tarefa na ata. Com `UNIQUE (ata_id, posicao)` e
    `INSERT OR IGNORE`, gravar a mesma ata de novo não duplica nada.
    """
    linhas = [
        (
            ata_id,
            posicao,
            str(item.get("tarefa") or "").strip() or "(tarefa sem descrição)",
            item.get("responsavel"),
            item.get("prazo"),
            # Só entra data ISO válida; atas anteriores ao prazo_data ficam null.
            (data := data_iso(item.get("prazo_data"))) and data.isoformat(),
            criada_em,
            criada_em,
        )
        for posicao, item in enumerate(tarefas)
        if isinstance(item, dict)
    ]
    antes = conexao.total_changes
    conexao.executemany(
        """
        INSERT OR IGNORE INTO tarefas (
            ata_id, posicao, descricao, responsavel, prazo, prazo_data,
            criada_em, atualizada_em
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        linhas,
    )
    return conexao.total_changes - antes


def _migrar_tarefas(conexao: sqlite3.Connection) -> int:
    """Popula `tarefas` a partir do JSON das atas que ainda não têm linhas lá.

    Roda em toda inicialização, mas só pega atas sem nenhuma tarefa gravada,
    então rodar de novo não duplica. As tarefas migradas entram como
    pendentes, com `criada_em` igual ao registro da ata. Devolve quantas
    tarefas foram migradas.
    """
    atas = conexao.execute(
        """
        SELECT id, data_registro, tarefas FROM reunioes r
        WHERE tarefas NOT IN ('', '[]')
          AND NOT EXISTS (SELECT 1 FROM tarefas t WHERE t.ata_id = r.id)
        ORDER BY id
        """
    ).fetchall()
    migradas = 0
    for ata in atas:
        try:
            tarefas = json.loads(ata["tarefas"])
        except json.JSONDecodeError:
            continue  # JSON corrompido: a ata fica sem tarefas na tabela
        if isinstance(tarefas, list):
            migradas += _inserir_tarefas(conexao, ata["id"], tarefas, ata["data_registro"])
    return migradas


def inicializar_banco() -> int:
    """Cria o banco e as tabelas, ou migra um banco antigo.

    Devolve quantas tarefas foram migradas do JSON nesta chamada (0 quando
    não havia nada novo).
    """
    with closing(_conectar()) as conexao, conexao:
        conexao.execute(_SQL_CRIAR_TABELA)
        _migrar(conexao)
        conexao.execute(_SQL_CRIAR_TABELA_TAREFAS)
        return _migrar_tarefas(conexao)


def salvar_ata(ata: Ata, nome_arquivo_origem: str) -> int:
    """Grava a ata em `reunioes` e suas tarefas em `tarefas`; devolve o id da ata.

    As duas gravações estão na mesma transação: se as tarefas falharem, a
    ata também não é gravada.
    """
    inicializar_banco()
    dados = ata.model_dump()
    agora = _agora()
    with closing(_conectar()) as conexao, conexao:
        cursor = conexao.execute(
            """
            INSERT INTO reunioes (
                arquivo_origem, data_registro, data_reuniao, data_reuniao_iso,
                tipo_reuniao, resumo, decisoes, tarefas, riscos, perguntas_abertas
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                nome_arquivo_origem,
                agora,
                dados["data_reuniao"],
                _iso(dados["data_reuniao"]),
                dados["tipo_reuniao"],
                dados["resumo"],
                *(json.dumps(dados[campo], ensure_ascii=False) for campo in _CAMPOS_LISTA),
            ),
        )
        ata_id = cursor.lastrowid
        _inserir_tarefas(conexao, ata_id, dados["tarefas"], agora)
    return ata_id


def _status(valor: str | StatusTarefa) -> StatusTarefa:
    try:
        return StatusTarefa(str(valor).strip().casefold())
    except ValueError:
        validos = ", ".join(s.value for s in StatusTarefa)
        raise StatusInvalidoError(
            f"Status inválido: '{valor}'. Use um destes: {validos}."
        ) from None


_SQL_SELECIONAR_TAREFAS = """
SELECT t.*, r.arquivo_origem, r.data_reuniao
FROM tarefas t JOIN reunioes r ON r.id = t.ata_id
"""


def _linha_para_tarefa(linha: sqlite3.Row) -> TarefaRegistrada:
    return TarefaRegistrada(
        id=linha["id"],
        ata_id=linha["ata_id"],
        descricao=linha["descricao"],
        responsavel=linha["responsavel"],
        prazo=linha["prazo"],
        prazo_data=linha["prazo_data"],
        status=StatusTarefa(linha["status"]),
        criada_em=linha["criada_em"],
        atualizada_em=linha["atualizada_em"],
        concluida_em=linha["concluida_em"],
        arquivo_origem=linha["arquivo_origem"],
        data_reuniao=linha["data_reuniao"],
    )


def _responsavel_casa(filtro: str, responsavel: str | None) -> bool:
    """Cada palavra do filtro aparece como palavra inteira no nome.

    Ignora caixa e acentos: "julia" acha "Júlia Santos"; "Ana" não acha "Mariana".
    """
    nome = normalizar(responsavel or "")
    palavras = normalizar(filtro).split()
    return bool(palavras) and all(
        re.search(rf"(?<!\w){re.escape(p)}(?!\w)", nome) for p in palavras
    )


def listar_tarefas(
    status: str | StatusTarefa | None = None,
    responsavel: str | None = None,
    vencidas: bool = False,
    hoje: date | None = None,
) -> list[TarefaRegistrada]:
    """Tarefas registradas, das com prazo mais próximo às sem prazo.

    - `status`: só as com esse status (StatusInvalidoError se não existir).
    - `responsavel`: só as desse responsável (ignora caixa e acentos).
    - `vencidas`: só as pendentes/em andamento com prazo anterior a `hoje`
      (padrão: a data de hoje).
    """
    filtro_status = _status(status) if status is not None else None
    condicoes, parametros = [], []
    if filtro_status is not None:
        condicoes.append("t.status = ?")
        parametros.append(filtro_status.value)
    if vencidas:
        condicoes.append(
            f"t.status IN ({', '.join('?' for _ in STATUS_EM_ABERTO)}) "
            "AND t.prazo_data IS NOT NULL AND t.prazo_data < ?"
        )
        parametros += [s.value for s in STATUS_EM_ABERTO]
        parametros.append((hoje or date.today()).isoformat())
    onde = f"WHERE {' AND '.join(condicoes)}" if condicoes else ""

    inicializar_banco()
    with closing(_conectar()) as conexao:
        linhas = conexao.execute(
            f"{_SQL_SELECIONAR_TAREFAS} {onde} "
            "ORDER BY t.prazo_data IS NULL, t.prazo_data, t.id",
            parametros,
        ).fetchall()
    tarefas = [_linha_para_tarefa(linha) for linha in linhas]
    if responsavel is not None:
        tarefas = [t for t in tarefas if _responsavel_casa(responsavel, t.responsavel)]
    return tarefas


def tarefas_vencidas(hoje: date) -> list[TarefaRegistrada]:
    """Tarefas pendentes ou em andamento com `prazo_data` anterior a `hoje`."""
    return listar_tarefas(vencidas=True, hoje=hoje)


def buscar_tarefa(tarefa_id: int) -> TarefaRegistrada:
    """A tarefa com esse id, ou TarefaNaoEncontradaError."""
    inicializar_banco()
    with closing(_conectar()) as conexao:
        linha = conexao.execute(
            f"{_SQL_SELECIONAR_TAREFAS} WHERE t.id = ?", (tarefa_id,)
        ).fetchone()
    if linha is None:
        raise TarefaNaoEncontradaError(f"Tarefa {tarefa_id} não encontrada.")
    return _linha_para_tarefa(linha)


def atualizar_status(tarefa_id: int, novo_status: str | StatusTarefa) -> TarefaRegistrada:
    """Muda o status de uma tarefa e devolve a tarefa atualizada.

    Ao concluir, preenche `concluida_em` (mantém a data original se ela já
    estava concluída); ao sair de "concluida", limpa `concluida_em`.
    Rejeita status inválido (StatusInvalidoError) e id inexistente
    (TarefaNaoEncontradaError).
    """
    status = _status(novo_status)
    atual = buscar_tarefa(tarefa_id)
    agora = _agora()
    if status is StatusTarefa.CONCLUIDA:
        concluida_em = atual.concluida_em or agora
    else:
        concluida_em = None
    with closing(_conectar()) as conexao, conexao:
        conexao.execute(
            "UPDATE tarefas SET status = ?, atualizada_em = ?, concluida_em = ? WHERE id = ?",
            (status.value, agora, concluida_em, tarefa_id),
        )
    return buscar_tarefa(tarefa_id)


def _linha_para_registro(linha: sqlite3.Row) -> dict:
    ata = {
        "tipo_reuniao": linha["tipo_reuniao"],
        "data_reuniao": linha["data_reuniao"],
        "resumo": linha["resumo"],
        **{campo: json.loads(linha[campo]) for campo in _CAMPOS_LISTA},
    }
    return {
        "id": linha["id"],
        "data_registro": linha["data_registro"],
        "arquivo_origem": linha["arquivo_origem"],
        "ata": ata,
    }


def buscar_atas_por_palavra_chave(palavra: str) -> list[dict]:
    """Devolve os registros cuja ata contém todas as palavras do termo.

    A busca ignora maiúsculas e acentos. Os mais recentes vêm primeiro.
    """
    termos = normalizar(palavra).split()
    if not termos:
        return []
    inicializar_banco()
    with closing(_conectar()) as conexao:
        linhas = conexao.execute("SELECT * FROM reunioes ORDER BY id DESC").fetchall()
    # A normalização de acentos é feita em Python: o LIKE do SQLite só
    # ignora maiúsculas em ASCII, então 'Migração' não casaria com 'migracao'.
    registros = [_linha_para_registro(linha) for linha in linhas]
    return [
        registro
        for registro in registros
        if all(
            termo in normalizar(json.dumps(registro["ata"], ensure_ascii=False))
            for termo in termos
        )
    ]
