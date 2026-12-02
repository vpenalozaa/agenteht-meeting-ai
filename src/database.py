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

    {"id": ..., "data_registro": "...", "arquivo_origem": "...",
     "hash_transcricao": "..." | None, "ata": {...}}

Tarefas com status: além do JSON (mantido para a busca no histórico), cada
tarefa vira uma linha da tabela `tarefas`, ligada à ata por `ata_id`, com
status, datas de criação, atualização e conclusão. Bancos antigos ganham a
tabela na inicialização, populada a partir do JSON das atas já salvas (veja
`_migrar_tarefas`).

Deduplicação: cada ata guarda `hash_transcricao`, o SHA-256 da transcrição
normalizada. Analisar de novo a mesma transcrição atualiza a ata existente
em vez de criar outra, e as tarefas são casadas com as já gravadas por
similaridade da descrição + mesmo responsável (veja `_sincronizar_tarefas` e
similaridade.py). A limpeza das repetições antigas fica em deduplicacao.py.

Trello: `tarefas` tem `trello_card_id` e `trello_url` (nulos até a tarefa
virar cartão). Bancos anteriores ganham as colunas na inicialização, numa
transação e depois de um backup automático em data/backups/ (veja
`inicializar_banco`). Como não são colunas próprias da tarefa, a
deduplicação as trata como vínculo externo: tarefa com cartão nunca é
descartada.

Follow-up: `ultimo_followup_em` (nula) e `total_followups` (0) registram as
cobranças enviadas. Bancos anteriores ganham as colunas do mesmo jeito (backup
+ transação). Elas são colunas próprias da tarefa, não vínculo externo.

Revisão humana: `reunioes` tem `status_revisao` (rascunho, aprovada,
rejeitada), `revisada_em`, `revisada_por` e `motivo_rejeicao`. Só atas
aprovadas têm efeito: as tarefas de atas não aprovadas ficam fora do envio
ao Trello, do follow-up e da busca no histórico. Na migração, as atas que já
existiam viram aprovadas, com `revisada_por` = legado, e isso fica na
auditoria (evento `migracao_revisao`). A tabela `auditoria` (append-only,
cadeia de hashes) é criada aqui; o resto fica em auditoria.py.

Destinatários: `reunioes.destinatarios` guarda, em JSON, a lista de e-mails
que recebem a ata (digitada por reunião; validada em destinatarios.py).
Bancos anteriores ganham a coluna com lista vazia, depois do backup
automático e na mesma transação das outras migrações. A lista só pode ser
editada enquanto a ata é rascunho (`definir_destinatarios`).
"""

import hashlib
import json
import re
import sqlite3
import unicodedata
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from collections.abc import Callable

import auditoria
from datas import data_iso, interpretar_data
from models import Ata, StatusTarefa, Tarefa
from similaridade import parear

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "agenteht.db"

# Modo demonstração: cada sessão da interface usa a própria cópia do banco.
# O resolvedor (registrado por demo.ativar) devolve o banco da sessão atual,
# ou None fora de uma sessão; aí vale DB_PATH.
_resolvedor = None


def definir_resolvedor(funcao) -> None:
    global _resolvedor
    _resolvedor = funcao


def caminho() -> Path:
    """O banco em uso agora: o da sessão de demonstração ou DB_PATH."""
    if _resolvedor is not None and (proprio := _resolvedor()) is not None:
        return Path(proprio)
    return DB_PATH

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
    trello_card_id TEXT,
    trello_url    TEXT,
    ultimo_followup_em TEXT,
    total_followups INTEGER NOT NULL DEFAULT 0,
    UNIQUE (ata_id, posicao)
)
"""


class TarefaError(ValueError):
    """Erro previsível ao consultar ou alterar tarefas, com mensagem pronta."""


class StatusInvalidoError(TarefaError):
    pass


class TarefaNaoEncontradaError(TarefaError):
    pass


class RevisaoError(ValueError):
    """Erro previsível ao revisar uma ata (não existe, já aprovada...)."""


class AtaNaoEncontradaError(RevisaoError):
    pass


# Revisão humana das atas.
REVISAO_RASCUNHO = "rascunho"
REVISAO_APROVADA = "aprovada"
REVISAO_REJEITADA = "rejeitada"
STATUS_REVISAO = (REVISAO_RASCUNHO, REVISAO_APROVADA, REVISAO_REJEITADA)
REVISOR_AUTOMATICO = "automático (AGENTEHT_REVISAO=0)"
REVISOR_LEGADO = "legado (anterior à revisão humana)"
# Aprovação pedida na criação ("Aprovar e enviar automaticamente", pula a revisão).
REVISOR_AUTOMATICO_CRIACAO = "automático, sem revisão humana"

# Colunas da revisão em `reunioes`. O DEFAULT 'aprovada' só vale para as atas
# que já existiam na migração; toda ata nova grava o status explicitamente.
COLUNAS_REVISAO = {
    "status_revisao": (
        f"TEXT NOT NULL DEFAULT '{REVISAO_APROVADA}' CHECK (status_revisao IN "
        f"({', '.join(repr(s) for s in STATUS_REVISAO)}))"
    ),
    "revisada_em": "TEXT",
    "revisada_por": "TEXT",
    "motivo_rejeicao": "TEXT",
}

# Destinatários do e-mail da ata (lista JSON). Atas antigas ficam com '[]'.
COLUNAS_DESTINATARIOS = {"destinatarios": "TEXT NOT NULL DEFAULT '[]'"}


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
    tipo_reuniao: str | None = None
    trello_card_id: str | None = None
    trello_url: str | None = None
    ultimo_followup_em: str | None = None
    total_followups: int = 0
    status_revisao: str = REVISAO_APROVADA  # da ata de origem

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
_COLUNAS_NOVAS = {"data_reuniao_iso": "TEXT", "hash_transcricao": "TEXT"}

# Onde procurar a transcrição das atas antigas para calcular o hash: os .txt
# analisados direto (samples/) e os gerados de Teams e gravações (transcricoes/).
_RAIZ = Path(__file__).resolve().parent.parent
PASTAS_TRANSCRICOES = (_RAIZ / "samples", _RAIZ / "transcricoes")

# Colunas da própria tabela `tarefas`. Qualquer outra (ex: trello_card_id,
# criada por uma integração) é vínculo externo e protege a tarefa.
_COLUNAS_TAREFA = {
    "id", "ata_id", "posicao", "descricao", "responsavel", "prazo", "prazo_data",
    "status", "criada_em", "atualizada_em", "concluida_em",
    # Follow-up: dados da própria tarefa, não vínculo com outro sistema.
    "ultimo_followup_em", "total_followups",
}

# Colunas do vínculo com o Trello (etapa 3), acrescentadas a bancos antigos.
COLUNAS_TRELLO = {"trello_card_id": "TEXT", "trello_url": "TEXT"}
# Colunas do follow-up (etapa 4).
COLUNAS_FOLLOWUP = {
    "ultimo_followup_em": "TEXT",
    "total_followups": "INTEGER NOT NULL DEFAULT 0",
}
# Tudo o que `tarefas` ganhou depois de criada, na ordem em que entrou.
COLUNAS_TAREFAS_NOVAS = {**COLUNAS_TRELLO, **COLUNAS_FOLLOWUP}


def normalizar(texto: str) -> str:
    """Minúsculas e sem acentos, para 'Migração' casar com 'migracao'."""
    decomposto = unicodedata.normalize("NFKD", texto.casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def _conectar() -> sqlite3.Connection:
    caminho().parent.mkdir(parents=True, exist_ok=True)
    conexao = sqlite3.connect(caminho())
    conexao.row_factory = sqlite3.Row
    # O SQLite só aplica chaves estrangeiras com isto ligado, por conexão.
    conexao.execute("PRAGMA foreign_keys = ON")
    return conexao


def _agora() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _iso(texto: str | None) -> str | None:
    data = interpretar_data(texto)
    return data.isoformat() if data else None


def _sem_espacos_extras(texto: str) -> str:
    return re.sub(r"\s+", " ", texto).strip()


def hash_transcricao(transcricao: str) -> str:
    """SHA-256 da transcrição normalizada: identifica a mesma reunião.

    A normalização (Unicode NFKC, sem caixa, espaços colapsados) faz o mesmo
    texto com quebra de linha final, BOM removido ou espaços diferentes dar o
    mesmo hash.
    """
    normalizada = _sem_espacos_extras(unicodedata.normalize("NFKC", transcricao).casefold())
    return hashlib.sha256(normalizada.encode("utf-8")).hexdigest()


def _hash_opcional(transcricao: str | None) -> str | None:
    return hash_transcricao(transcricao) if transcricao and transcricao.strip() else None


def fonte_da_transcricao(arquivo_origem: str) -> Path | None:
    """Arquivo com a transcrição analisada para uma ata antiga, se ainda existir.

    `.txt` era lido direto (procura em samples/); Teams e gravações viravam
    `transcricoes/<nome>.txt`.
    """
    nome = Path(arquivo_origem)
    candidatos = []
    if nome.suffix.lower() == ".txt":
        candidatos += [pasta / nome.name for pasta in PASTAS_TRANSCRICOES]
    candidatos += [pasta / f"{nome.stem}.txt" for pasta in PASTAS_TRANSCRICOES[1:]]
    return next((c for c in candidatos if c.is_file()), None)


def _hash_do_arquivo(arquivo_origem: str) -> str | None:
    fonte = fonte_da_transcricao(arquivo_origem)
    if fonte is None:
        return None
    try:
        return _hash_opcional(fonte.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None


def _migrar(conexao: sqlite3.Connection) -> None:
    """Adiciona as colunas que faltam em um banco antigo, sem tocar nos dados.

    `ALTER TABLE ... ADD COLUMN` só acrescenta a coluna (com NULL nas linhas
    existentes); depois, cada coluna nova é preenchida uma única vez:
    `data_reuniao_iso` a partir do texto de `data_reuniao`, e
    `hash_transcricao` a partir do arquivo da transcrição, quando ele ainda
    existe (senão fica null e a ata nunca é tratada como repetida).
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
    if "hash_transcricao" not in existentes:
        linhas = conexao.execute("SELECT id, arquivo_origem FROM reunioes").fetchall()
        conexao.executemany(
            "UPDATE reunioes SET hash_transcricao = ? WHERE id = ?",
            [(_hash_do_arquivo(linha["arquivo_origem"]), linha["id"]) for linha in linhas],
        )
    conexao.execute(
        "CREATE INDEX IF NOT EXISTS idx_reunioes_hash ON reunioes (hash_transcricao)"
    )


def _inserir_tarefas(
    conexao: sqlite3.Connection, ata_id: int, tarefas: list[dict], criada_em: str
) -> int:
    """Grava as tarefas de uma ata como pendentes; devolve quantas entraram.

    `posicao` é o índice da tarefa na ata. Com `UNIQUE (ata_id, posicao)` e
    `INSERT OR IGNORE`, gravar a mesma ata de novo não duplica nada.
    """
    linhas = [
        (ata_id, posicao, *_campos_da_tarefa(item), criada_em, criada_em)
        for posicao, item in enumerate(tarefas)
        if isinstance(item, dict)
    ]
    antes = conexao.total_changes
    conexao.executemany(_SQL_INSERIR_TAREFA.replace("INSERT", "INSERT OR IGNORE"), linhas)
    return conexao.total_changes - antes


_SQL_INSERIR_TAREFA = """
INSERT INTO tarefas (
    ata_id, posicao, descricao, responsavel, prazo, prazo_data,
    criada_em, atualizada_em
) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
"""


def _campos_da_tarefa(item: dict) -> tuple[str, str | None, str | None, str | None]:
    """(descricao, responsavel, prazo, prazo_data) de uma tarefa do JSON da ata."""
    return (
        str(item.get("tarefa") or "").strip() or "(tarefa sem descrição)",
        item.get("responsavel"),
        item.get("prazo"),
        # Só entra data ISO válida; atas anteriores ao prazo_data ficam null.
        (data := data_iso(item.get("prazo_data"))) and data.isoformat(),
    )


def chave_tarefa(descricao: str | None, responsavel: str | None) -> tuple[str, str]:
    """Identidade de uma tarefa entre análises: descrição + responsável,
    sem acentos, sem caixa e sem espaços extras."""
    return (
        _sem_espacos_extras(normalizar(descricao or "")),
        _sem_espacos_extras(normalizar(responsavel or "")),
    )


def colunas_externas(conexao: sqlite3.Connection) -> list[str]:
    """Colunas de `tarefas` criadas por integrações (vínculos externos)."""
    return [
        linha["name"]
        for linha in conexao.execute("PRAGMA table_info(tarefas)")
        if linha["name"] not in _COLUNAS_TAREFA
    ]


def tem_vinculo_externo(tarefa: sqlite3.Row | dict, externas: list[str]) -> bool:
    return any(tarefa[coluna] is not None for coluna in externas)


@dataclass(frozen=True)
class ResultadoSincronizacao:
    """O que aconteceu com as tarefas de uma ata reanalisada."""

    mantidas: int = 0
    novas: int = 0
    removidas: int = 0
    preservadas: int = 0  # sumiram da reanálise, mas têm status ou vínculo
    # Tarefas já existentes que ganharam prazo_data nesta reanálise.
    prazo_data_preenchido: tuple[int, ...] = ()


def completar_tarefa(existente, responsavel: str | None, prazo: str | None,
                     prazo_data: str | None) -> dict:
    """Campos que a tarefa `existente` ganha de uma versão equivalente.

    Só completa o que está vazio (responsável, prazo em texto, prazo_data);
    nunca sobrescreve um valor já gravado nem mexe na descrição.
    """
    mudancas = {}
    if not existente["responsavel"] and responsavel:
        mudancas["responsavel"] = responsavel
    if not existente["prazo"] and prazo:
        mudancas["prazo"] = prazo
    if not existente["prazo_data"] and prazo_data:
        mudancas["prazo_data"] = prazo_data
    return mudancas


def _sincronizar_tarefas(
    conexao: sqlite3.Connection, ata_id: int, novas: list[dict], agora: str
) -> ResultadoSincronizacao:
    """Aplica a lista de tarefas de uma reanálise às tarefas já gravadas.

    Cada tarefa da análise é casada (1 para 1, pelo melhor par) com a tarefa
    já gravada mais parecida da mesma ata: descrição similar e mesmo
    responsável (veja similaridade.py).
    - Com par: mantém o registro existente inteiro (id, status,
      concluida_em, vínculos externos e a descrição original, para o cartão
      do Trello não mudar de texto sozinho) e só completa responsável, prazo
      e prazo_data que estavam vazios. Atualiza a posição.
    - Sem par: entra como tarefa nova, pendente.
    - Tarefa gravada que ficou sem par: removida só se pendente e sem
      vínculo externo; senão fica, depois das tarefas da reanálise.
    """
    externas = colunas_externas(conexao)
    atuais = conexao.execute(
        "SELECT * FROM tarefas WHERE ata_id = ? ORDER BY posicao", (ata_id,)
    ).fetchall()
    itens = [_campos_da_tarefa(i) for i in novas if isinstance(i, dict)]
    pares = {
        par.nova: atuais[par.existente]
        for par in parear(
            [(c[0], c[1]) for c in itens],
            [(linha["descricao"], linha["responsavel"]) for linha in atuais],
        )
    }
    # Tira as posições do caminho para reordenar sem violar UNIQUE(ata_id, posicao).
    conexao.execute("UPDATE tarefas SET posicao = -id WHERE ata_id = ?", (ata_id,))

    mantidas = inseridas = 0
    com_prazo_novo = []
    for posicao, campos in enumerate(itens):
        linha = pares.get(posicao)
        if linha is None:
            conexao.execute(_SQL_INSERIR_TAREFA, (ata_id, posicao, *campos, agora, agora))
            inseridas += 1
            continue
        mudancas = completar_tarefa(linha, *campos[1:])
        if "prazo_data" in mudancas:
            com_prazo_novo.append(linha["id"])
        if mudancas:
            mudancas["atualizada_em"] = agora
        mudancas["posicao"] = posicao
        atribuicoes = ", ".join(f"{coluna} = ?" for coluna in mudancas)
        conexao.execute(
            f"UPDATE tarefas SET {atribuicoes} WHERE id = ?", (*mudancas.values(), linha["id"])
        )
        mantidas += 1

    posicao = len(itens)
    casadas = {linha["id"] for linha in pares.values()}
    removidas = preservadas = 0
    for linha in (linha for linha in atuais if linha["id"] not in casadas):
        if linha["status"] == StatusTarefa.PENDENTE and not tem_vinculo_externo(linha, externas):
            conexao.execute("DELETE FROM tarefas WHERE id = ?", (linha["id"],))
            removidas += 1
        else:
            conexao.execute(
                "UPDATE tarefas SET posicao = ? WHERE id = ?", (posicao, linha["id"])
            )
            posicao += 1
            preservadas += 1
    return ResultadoSincronizacao(
        mantidas, inseridas, removidas, preservadas, tuple(com_prazo_novo)
    )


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


def _colunas(conexao: sqlite3.Connection, tabela: str) -> set[str]:
    return {linha[1] for linha in conexao.execute(f"PRAGMA table_info({tabela})")}


def _faltam_colunas_tarefas(conexao: sqlite3.Connection) -> bool:
    """A tabela `tarefas` já existe, mas falta alguma coluna das etapas 3 ou 4."""
    existentes = _colunas(conexao, "tarefas")
    return bool(existentes) and not COLUNAS_TAREFAS_NOVAS.keys() <= existentes


def _migrar_colunas_tarefas(conexao: sqlite3.Connection) -> None:
    """Acrescenta a uma `tarefas` antiga as colunas do Trello e do follow-up.

    `ADD COLUMN` com DEFAULT preenche as linhas existentes (total_followups=0);
    as demais ficam nulas.
    """
    existentes = _colunas(conexao, "tarefas")
    for nome, tipo in COLUNAS_TAREFAS_NOVAS.items():
        if nome not in existentes:
            conexao.execute(f"ALTER TABLE tarefas ADD COLUMN {nome} {tipo}")


def _faltam_colunas_revisao(conexao: sqlite3.Connection) -> bool:
    existentes = _colunas(conexao, "reunioes")
    return bool(existentes) and not COLUNAS_REVISAO.keys() <= existentes


def _migrar_revisao(conexao: sqlite3.Connection) -> list[int]:
    """Acrescenta as colunas da revisão a `reunioes`.

    As atas que já existiam viram aprovadas (são anteriores à revisão humana),
    com `revisada_por` = REVISOR_LEGADO. Devolve os ids delas (vazio quando
    as colunas já existiam ou a tabela estava vazia).
    """
    existentes = _colunas(conexao, "reunioes")
    if COLUNAS_REVISAO.keys() <= existentes:
        return []
    for nome, tipo in COLUNAS_REVISAO.items():
        if nome not in existentes:
            conexao.execute(f"ALTER TABLE reunioes ADD COLUMN {nome} {tipo}")
    if "status_revisao" in existentes:
        return []  # só faltava alguma coluna secundária: nada a marcar
    ids = [linha[0] for linha in conexao.execute("SELECT id FROM reunioes ORDER BY id")]
    if ids:
        conexao.execute(
            "UPDATE reunioes SET status_revisao = ?, revisada_em = ?, revisada_por = ?",
            (REVISAO_APROVADA, _agora(), REVISOR_LEGADO),
        )
    return ids


def _faltam_colunas_destinatarios(conexao: sqlite3.Connection) -> bool:
    existentes = _colunas(conexao, "reunioes")
    return bool(existentes) and not COLUNAS_DESTINATARIOS.keys() <= existentes


def _migrar_destinatarios(conexao: sqlite3.Connection) -> None:
    """`ADD COLUMN ... DEFAULT '[]'`: as atas existentes ficam sem destinatários."""
    existentes = _colunas(conexao, "reunioes")
    for nome, tipo in COLUNAS_DESTINATARIOS.items():
        if nome not in existentes:
            conexao.execute(f"ALTER TABLE reunioes ADD COLUMN {nome} {tipo}")


def preparar_banco(conexao: sqlite3.Connection) -> int:
    """Cria as tabelas ou migra um banco antigo, na conexão dada.

    Devolve quantas tarefas foram migradas do JSON (0 se nada era novo).
    """
    conexao.execute(_SQL_CRIAR_TABELA)
    _migrar(conexao)
    legado = _migrar_revisao(conexao)
    _migrar_destinatarios(conexao)
    conexao.execute(_SQL_CRIAR_TABELA_TAREFAS)
    _migrar_colunas_tarefas(conexao)
    migradas = _migrar_tarefas(conexao)
    auditoria.preparar_tabela(conexao)
    if legado:
        # Na mesma transação da migração: ou entra tudo, ou nada.
        auditoria.inserir(
            conexao,
            auditoria.MIGRACAO_REVISAO,
            "reunioes",
            None,
            {
                "atas_legado": len(legado),
                "ids": legado,
                "status_revisao": REVISAO_APROVADA,
                "revisada_por": REVISOR_LEGADO,
            },
        )
    return migradas


def criar_backup(base: Path) -> Path:
    """Cópia consistente do banco em `base` (API de backup do SQLite).

    Dois backups com o mesmo nome ganham sufixo em vez de se sobrescreverem.
    """
    base.parent.mkdir(parents=True, exist_ok=True)
    destino, numero = base, 1
    while destino.exists():
        numero += 1
        destino = base.with_stem(f"{base.stem}_{numero}")
    with closing(
        sqlite3.connect(f"file:{caminho().as_posix()}?mode=ro", uri=True)
    ) as origem, closing(sqlite3.connect(destino)) as copia:
        origem.backup(copia)
    return destino


def caminho_backup_migracao(momento: datetime | None = None) -> Path:
    """data/backups/agenteht_AAAAMMDD_HHMMSS_antes_migracao.db"""
    momento = momento or datetime.now()
    nome = f"{caminho().stem}_{momento:%Y%m%d_%H%M%S}_antes_migracao.db"
    return caminho().parent / "backups" / nome


def _precisa_backup_antes_de_migrar() -> bool:
    """O banco existe, tem a tabela de atas e falta algo das etapas 3, 4, 5a ou 6c."""
    if not caminho().is_file():
        return False
    with closing(sqlite3.connect(f"file:{caminho().as_posix()}?mode=ro", uri=True)) as conexao:
        if not _colunas(conexao, "reunioes"):
            return False  # banco vazio: nada a proteger
        return (
            _faltam_colunas_tarefas(conexao)
            or _faltam_colunas_revisao(conexao)
            or _faltam_colunas_destinatarios(conexao)
            or not auditoria.tabela_existe(conexao)
        )


def inicializar_banco() -> int:
    """Cria o banco e as tabelas, ou migra um banco antigo.

    Antes de acrescentar colunas ou tabelas novas a um banco existente
    (`tarefas`, revisão em `reunioes`, `auditoria`), salva um backup em
    data/backups/; se o backup falhar, nada é alterado. Criação e
    migração rodam numa única transação (BEGIN explícito: o módulo sqlite3
    não abre transação sozinho antes de ALTER/CREATE), então uma falha no
    meio desfaz tudo.

    Devolve quantas tarefas foram migradas do JSON nesta chamada (0 quando
    não havia nada novo).
    """
    if _precisa_backup_antes_de_migrar():
        criar_backup(caminho_backup_migracao())
    with closing(_conectar()) as conexao, conexao:
        conexao.execute("BEGIN")
        return preparar_banco(conexao)


# Campos que definem o conteúdo da ata (para saber se a reanálise mudou algo).
_CAMPOS_CONTEUDO = ("data_reuniao", "tipo_reuniao", "resumo", *_CAMPOS_LISTA)


@dataclass(frozen=True)
class ResultadoGravacao:
    """O que `salvar_ata` fez, para a auditoria."""

    ata_id: int
    arquivo_origem: str
    nova: bool
    conteudo_mudou: bool
    status_anterior: str | None  # None quando a ata é nova
    status_revisao: str
    total_tarefas: int
    sincronizacao: ResultadoSincronizacao | None = None

    @property
    def voltou_para_rascunho(self) -> bool:
        return (
            not self.nova
            and self.status_revisao == REVISAO_RASCUNHO
            and self.status_anterior not in (None, REVISAO_RASCUNHO)
        )

    @property
    def aprovada_automaticamente(self) -> bool:
        return self.status_revisao == REVISAO_APROVADA and (self.nova or self.conteudo_mudou)


def salvar_ata(
    ata: Ata,
    nome_arquivo_origem: str,
    transcricao: str | None = None,
    ao_preencher_prazo: Callable[[list[int]], object] | None = None,
    revisao: bool = False,
    ao_gravar: Callable[[ResultadoGravacao], object] | None = None,
) -> int:
    """Grava a ata e suas tarefas; devolve o id da ata.

    Com `transcricao`, a ata é identificada pelo hash dela: se a mesma
    transcrição já foi analisada, a ata existente é atualizada (mesmo id) e
    as tarefas são sincronizadas por `_sincronizar_tarefas`, sem perder
    status nem vínculos externos. Sem transcrição, toda ata é nova.

    Revisão: com `revisao=True` (o agente passa AGENTEHT_REVISAO), a ata nova
    entra como rascunho; com False, entra aprovada automaticamente. Numa
    reanálise, a ata só muda de status se o conteúdo mudou: volta para
    rascunho (revisão ligada) ou é aprovada de novo automaticamente
    (desligada). Sem mudança de conteúdo, o status fica como estava.

    Ata e tarefas são gravadas na mesma transação: se uma parte falhar,
    nada é gravado. Depois do commit, se tarefas já existentes ganharam
    prazo_data e a ata está aprovada, `ao_preencher_prazo` recebe os ids
    delas (ex.: para atualizar o vencimento no Trello); por fim,
    `ao_gravar` recebe o ResultadoGravacao (ex.: para a auditoria). O banco
    não depende dessas chamadas.
    """
    inicializar_banco()
    dados = ata.model_dump()
    agora = _agora()
    hash_atual = _hash_opcional(transcricao)
    valores = (
        nome_arquivo_origem,
        dados["data_reuniao"],
        _iso(dados["data_reuniao"]),
        dados["tipo_reuniao"],
        dados["resumo"],
        *(json.dumps(dados[campo], ensure_ascii=False) for campo in _CAMPOS_LISTA),
    )
    conteudo = (valores[1], *valores[3:])  # na ordem de _CAMPOS_CONTEUDO
    status_se_mudou = REVISAO_RASCUNHO if revisao else REVISAO_APROVADA
    # (revisada_em, revisada_por): vazios no rascunho, automático sem revisão.
    revisao_automatica = (None, None) if revisao else (agora, REVISOR_AUTOMATICO)
    sincronizacao = None
    with closing(_conectar()) as conexao, conexao:
        existente = hash_atual and conexao.execute(
            "SELECT * FROM reunioes WHERE hash_transcricao = ? "
            "ORDER BY data_registro DESC, id DESC LIMIT 1",
            (hash_atual,),
        ).fetchone()
        if existente:
            ata_id = existente["id"]
            status_anterior = existente["status_revisao"]
            mudou = tuple(existente[campo] for campo in _CAMPOS_CONTEUDO) != conteudo
            status = status_se_mudou if mudou else status_anterior
            conexao.execute(
                """
                UPDATE reunioes SET
                    arquivo_origem = ?, data_reuniao = ?, data_reuniao_iso = ?,
                    tipo_reuniao = ?, resumo = ?, decisoes = ?, tarefas = ?,
                    riscos = ?, perguntas_abertas = ?
                WHERE id = ?
                """,
                (*valores, ata_id),
            )
            if mudou:
                conexao.execute(
                    "UPDATE reunioes SET status_revisao = ?, revisada_em = ?, "
                    "revisada_por = ?, motivo_rejeicao = NULL WHERE id = ?",
                    (status, *revisao_automatica, ata_id),
                )
            sincronizacao = _sincronizar_tarefas(conexao, ata_id, dados["tarefas"], agora)
            preenchidas = list(sincronizacao.prazo_data_preenchido)
        else:
            status_anterior, mudou, status = None, True, status_se_mudou
            cursor = conexao.execute(
                """
                INSERT INTO reunioes (
                    arquivo_origem, data_reuniao, data_reuniao_iso, tipo_reuniao,
                    resumo, decisoes, tarefas, riscos, perguntas_abertas,
                    data_registro, hash_transcricao,
                    status_revisao, revisada_em, revisada_por
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (*valores, agora, hash_atual, status, *revisao_automatica),
            )
            ata_id = cursor.lastrowid
            _inserir_tarefas(conexao, ata_id, dados["tarefas"], agora)
            preenchidas = []
        total_tarefas = conexao.execute(
            "SELECT COUNT(*) FROM tarefas WHERE ata_id = ?", (ata_id,)
        ).fetchone()[0]
    # Rascunho não tem efeito fora do banco: o vencimento vai na aprovação.
    if preenchidas and ao_preencher_prazo is not None and status == REVISAO_APROVADA:
        ao_preencher_prazo(preenchidas)
    if ao_gravar is not None:
        ao_gravar(
            ResultadoGravacao(
                ata_id=ata_id,
                arquivo_origem=nome_arquivo_origem,
                nova=not existente,
                conteudo_mudou=mudou,
                status_anterior=status_anterior,
                status_revisao=status,
                total_tarefas=total_tarefas,
                sincronizacao=sincronizacao,
            )
        )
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
SELECT t.*, r.arquivo_origem, r.data_reuniao, r.tipo_reuniao, r.status_revisao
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
        tipo_reuniao=linha["tipo_reuniao"],
        trello_card_id=linha["trello_card_id"],
        trello_url=linha["trello_url"],
        ultimo_followup_em=linha["ultimo_followup_em"],
        total_followups=linha["total_followups"],
        status_revisao=linha["status_revisao"],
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
    somente_aprovadas: bool = False,
) -> list[TarefaRegistrada]:
    """Tarefas registradas, das com prazo mais próximo às sem prazo.

    - `status`: só as com esse status (StatusInvalidoError se não existir).
    - `responsavel`: só as desse responsável (ignora caixa e acentos).
    - `vencidas`: só as pendentes/em andamento com prazo anterior a `hoje`
      (padrão: a data de hoje).
    - `somente_aprovadas`: só as de atas aprovadas (a listagem da CLI mostra
      todas, marcando as de rascunho).
    """
    filtro_status = _status(status) if status is not None else None
    condicoes, parametros = [], []
    if somente_aprovadas:
        condicoes.append("r.status_revisao = ?")
        parametros.append(REVISAO_APROVADA)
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
    """Tarefas pendentes ou em andamento com `prazo_data` anterior a `hoje`,
    só de atas aprovadas (rascunho e rejeitada não entram na cobrança)."""
    return listar_tarefas(vencidas=True, hoje=hoje, somente_aprovadas=True)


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


def tarefas_sem_cartao(ata_id: int | None = None) -> list[TarefaRegistrada]:
    """Tarefas que ainda podem virar cartão: sem `trello_card_id`, não
    canceladas e de ata aprovada.

    Na ordem das atas e da posição de cada tarefa na ata; com `ata_id`, só as
    dessa ata.
    """
    condicoes = ["t.trello_card_id IS NULL", "t.status != ?", "r.status_revisao = ?"]
    parametros: list = [StatusTarefa.CANCELADA.value, REVISAO_APROVADA]
    if ata_id is not None:
        condicoes.append("t.ata_id = ?")
        parametros.append(ata_id)
    inicializar_banco()
    with closing(_conectar()) as conexao:
        linhas = conexao.execute(
            f"{_SQL_SELECIONAR_TAREFAS} WHERE {' AND '.join(condicoes)} "
            "ORDER BY t.ata_id, t.posicao",
            parametros,
        ).fetchall()
    return [_linha_para_tarefa(linha) for linha in linhas]


def chaves_com_cartao() -> set[tuple[int, tuple[str, str]]]:
    """(ata_id, chave_tarefa) de todas as tarefas que já têm cartão."""
    inicializar_banco()
    with closing(_conectar()) as conexao:
        linhas = conexao.execute(
            "SELECT ata_id, descricao, responsavel FROM tarefas "
            "WHERE trello_card_id IS NOT NULL"
        ).fetchall()
    return {
        (linha["ata_id"], chave_tarefa(linha["descricao"], linha["responsavel"]))
        for linha in linhas
    }


def registrar_cartao(tarefa_id: int, card_id: str, url: str | None) -> bool:
    """Grava o cartão da tarefa, só se ela ainda não tiver um.

    Devolve False quando a tarefa já tinha cartão (ou não existe mais): nesse
    caso nada é alterado.
    """
    with closing(_conectar()) as conexao, conexao:
        cursor = conexao.execute(
            "UPDATE tarefas SET trello_card_id = ?, trello_url = ? "
            "WHERE id = ? AND trello_card_id IS NULL",
            (card_id, url, tarefa_id),
        )
    return cursor.rowcount == 1


def registrar_followup(tarefa_ids, momento: str) -> int:
    """Marca as tarefas como cobradas em `momento`, numa transação.

    Soma 1 a `total_followups` e grava `ultimo_followup_em`. Devolve quantas
    tarefas foram marcadas.
    """
    ids = list(tarefa_ids)
    if not ids:
        return 0
    inicializar_banco()
    with closing(_conectar()) as conexao, conexao:
        cursor = conexao.executemany(
            "UPDATE tarefas SET ultimo_followup_em = ?, "
            "total_followups = total_followups + 1 WHERE id = ?",
            [(momento, tarefa_id) for tarefa_id in ids],
        )
    return cursor.rowcount


def ata_existe(ata_id: int) -> bool:
    inicializar_banco()
    with closing(_conectar()) as conexao:
        linha = conexao.execute("SELECT 1 FROM reunioes WHERE id = ?", (ata_id,)).fetchone()
    return linha is not None


def id_da_ata_da_transcricao(transcricao: str) -> int | None:
    """Id da ata (a mais recente) gravada para esta transcrição, se houver."""
    hash_atual = _hash_opcional(transcricao)
    if hash_atual is None:
        return None
    inicializar_banco()
    with closing(_conectar()) as conexao:
        linha = conexao.execute(
            "SELECT id FROM reunioes WHERE hash_transcricao = ? "
            "ORDER BY data_registro DESC, id DESC LIMIT 1",
            (hash_atual,),
        ).fetchone()
    return linha["id"] if linha else None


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
        "hash_transcricao": linha["hash_transcricao"],
        "ata": ata,
    }


def _uma_por_reuniao(linhas: list[sqlite3.Row]) -> list[sqlite3.Row]:
    """Só a primeira (a mais recente) de cada transcrição; atas sem hash ficam todas."""
    vistos = set()
    unicas = []
    for linha in linhas:
        hash_linha = linha["hash_transcricao"]
        if hash_linha is not None:
            if hash_linha in vistos:
                continue
            vistos.add(hash_linha)
        unicas.append(linha)
    return unicas


def buscar_atas_por_palavra_chave(palavra: str, somente_aprovadas: bool = True) -> list[dict]:
    """Devolve os registros cuja ata contém todas as palavras do termo.

    A busca ignora maiúsculas e acentos. Os mais recentes vêm primeiro, e
    cada reunião aparece uma vez só, mesmo que ainda haja atas repetidas da
    mesma transcrição no banco. Por padrão, só atas aprovadas: rascunho e
    rejeitada não entram na memória do agente.
    """
    termos = normalizar(palavra).split()
    if not termos:
        return []
    onde, parametros = "", []
    if somente_aprovadas:
        onde, parametros = "WHERE status_revisao = ?", [REVISAO_APROVADA]
    inicializar_banco()
    with closing(_conectar()) as conexao:
        linhas = conexao.execute(
            f"SELECT * FROM reunioes {onde} ORDER BY id DESC", parametros
        ).fetchall()
    linhas = _uma_por_reuniao(linhas)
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


# ── Revisão humana das atas ──────────────────────────────────────────────


@dataclass(frozen=True)
class AtaRegistrada:
    """Uma ata do histórico, com a situação da revisão."""

    id: int
    arquivo_origem: str
    data_registro: str
    status_revisao: str
    revisada_em: str | None
    revisada_por: str | None
    motivo_rejeicao: str | None
    ata: Ata
    total_tarefas: int = 0
    destinatarios: tuple[str, ...] = ()


_SQL_SELECIONAR_ATAS = """
SELECT r.*, (SELECT COUNT(*) FROM tarefas t WHERE t.ata_id = r.id) AS total_tarefas
FROM reunioes r
"""


def _linha_para_ata(linha: sqlite3.Row) -> AtaRegistrada:
    return AtaRegistrada(
        id=linha["id"],
        arquivo_origem=linha["arquivo_origem"],
        data_registro=linha["data_registro"],
        status_revisao=linha["status_revisao"],
        revisada_em=linha["revisada_em"],
        revisada_por=linha["revisada_por"],
        motivo_rejeicao=linha["motivo_rejeicao"],
        ata=Ata.model_validate(_linha_para_registro(linha)["ata"]),
        total_tarefas=linha["total_tarefas"],
        destinatarios=_lista_de_emails(linha),
    )


def _lista_de_emails(linha: sqlite3.Row) -> tuple[str, ...]:
    """A coluna `destinatarios` como tupla; JSON inválido vale como lista vazia."""
    if "destinatarios" not in linha.keys():
        return ()
    try:
        valor = json.loads(linha["destinatarios"] or "[]")
    except (TypeError, json.JSONDecodeError):
        return ()
    return tuple(str(e) for e in valor if isinstance(e, str)) if isinstance(valor, list) else ()


def status_revisao_valido(status: str) -> str:
    valor = str(status).strip().casefold()
    if valor not in STATUS_REVISAO:
        raise RevisaoError(
            f"Status de revisão inválido: '{status}'. Use um destes: {', '.join(STATUS_REVISAO)}."
        )
    return valor


def listar_atas(status: str | None = None) -> list[AtaRegistrada]:
    """Atas do histórico, das mais recentes às mais antigas."""
    onde, parametros = "", []
    if status is not None:
        onde, parametros = "WHERE r.status_revisao = ?", [status_revisao_valido(status)]
    inicializar_banco()
    with closing(_conectar()) as conexao:
        linhas = conexao.execute(
            f"{_SQL_SELECIONAR_ATAS} {onde} ORDER BY r.id DESC", parametros
        ).fetchall()
    return [_linha_para_ata(linha) for linha in linhas]


def buscar_ata(ata_id: int) -> AtaRegistrada:
    """A ata com esse id, ou AtaNaoEncontradaError."""
    inicializar_banco()
    with closing(_conectar()) as conexao:
        linha = conexao.execute(f"{_SQL_SELECIONAR_ATAS} WHERE r.id = ?", (ata_id,)).fetchone()
    if linha is None:
        raise AtaNaoEncontradaError(f"Ata {ata_id} não encontrada.")
    return _linha_para_ata(linha)


def situacao_da_transcricao(transcricao: str) -> tuple[int, str] | None:
    """(id, status_revisao) da ata gravada para esta transcrição, se houver."""
    ata_id = id_da_ata_da_transcricao(transcricao)
    if ata_id is None:
        return None
    with closing(_conectar()) as conexao:
        linha = conexao.execute(
            "SELECT status_revisao FROM reunioes WHERE id = ?", (ata_id,)
        ).fetchone()
    return (ata_id, linha["status_revisao"]) if linha else None


def _erro_de_transicao(ata_id: int, atual: str, acao: str) -> RevisaoError:
    if acao == "aprovar" and atual == REVISAO_APROVADA:
        return RevisaoError(f"A ata #{ata_id} já está aprovada.")
    if acao == "aprovar":
        return RevisaoError(
            f"A ata #{ata_id} foi rejeitada. Para revisá-la de novo, analise a "
            "transcrição outra vez: a nova versão volta como rascunho."
        )
    return RevisaoError(f"A ata #{ata_id} já está rejeitada.")


def definir_destinatarios(
    ata_id: int, emails: list[str], somente_rascunho: bool = True
) -> tuple[tuple[str, ...], AtaRegistrada]:
    """Grava a lista de destinatários (já validada); devolve (anterior, ata).

    Com `somente_rascunho` (o padrão, usado na edição), só um rascunho pode
    mudar: depois de aprovada, a ata já pode ter sido enviada. A gravação
    logo após a análise passa False (a ata pode ter sido aprovada
    automaticamente, com AGENTEHT_REVISAO=0); ata rejeitada nunca muda.
    """
    inicializar_banco()
    with closing(_conectar()) as conexao, conexao:
        linha = conexao.execute(
            "SELECT status_revisao, destinatarios FROM reunioes WHERE id = ?", (ata_id,)
        ).fetchone()
        if linha is None:
            raise AtaNaoEncontradaError(f"Ata {ata_id} não encontrada.")
        status = linha["status_revisao"]
        if status == REVISAO_REJEITADA or (somente_rascunho and status != REVISAO_RASCUNHO):
            raise RevisaoError(
                f"Os destinatários da ata #{ata_id} só podem ser alterados enquanto ela é "
                f"rascunho (ela está {status})."
            )
        anterior = _lista_de_emails(linha)
        conexao.execute(
            "UPDATE reunioes SET destinatarios = ? WHERE id = ?",
            (json.dumps(list(emails), ensure_ascii=False), ata_id),
        )
    return anterior, buscar_ata(ata_id)


def aprovar_ata(ata_id: int, por: str) -> AtaRegistrada:
    """Rascunho → aprovada, gravando quem e quando. Só aprova rascunho."""
    inicializar_banco()
    with closing(_conectar()) as conexao, conexao:
        linha = conexao.execute(
            "SELECT status_revisao FROM reunioes WHERE id = ?", (ata_id,)
        ).fetchone()
        if linha is None:
            raise AtaNaoEncontradaError(f"Ata {ata_id} não encontrada.")
        if linha["status_revisao"] != REVISAO_RASCUNHO:
            raise _erro_de_transicao(ata_id, linha["status_revisao"], "aprovar")
        conexao.execute(
            "UPDATE reunioes SET status_revisao = ?, revisada_em = ?, revisada_por = ?, "
            "motivo_rejeicao = NULL WHERE id = ? AND status_revisao = ?",
            (REVISAO_APROVADA, _agora(), por, ata_id, REVISAO_RASCUNHO),
        )
    return buscar_ata(ata_id)


def rejeitar_ata(
    ata_id: int, motivo: str, por: str
) -> tuple[AtaRegistrada, str, list[tuple[int, str]]]:
    """Rascunho (ou aprovada) → rejeitada, cancelando as tarefas em aberto.

    Numa transação só: a ata muda de status e as tarefas pendentes ou em
    andamento viram canceladas (concluídas ficam como estão: registram
    trabalho feito). Devolve (ata, status anterior, [(tarefa_id, status
    anterior)]). Os cartões do Trello ficam com quem chama, depois do commit.
    """
    motivo = (motivo or "").strip()
    if not motivo:
        raise RevisaoError("Informe o motivo da rejeição.")
    inicializar_banco()
    agora = _agora()
    abertos = [s.value for s in STATUS_EM_ABERTO]
    with closing(_conectar()) as conexao, conexao:
        linha = conexao.execute(
            "SELECT status_revisao FROM reunioes WHERE id = ?", (ata_id,)
        ).fetchone()
        if linha is None:
            raise AtaNaoEncontradaError(f"Ata {ata_id} não encontrada.")
        anterior = linha["status_revisao"]
        if anterior == REVISAO_REJEITADA:
            raise _erro_de_transicao(ata_id, anterior, "rejeitar")
        conexao.execute(
            "UPDATE reunioes SET status_revisao = ?, revisada_em = ?, revisada_por = ?, "
            "motivo_rejeicao = ? WHERE id = ?",
            (REVISAO_REJEITADA, agora, por, motivo, ata_id),
        )
        canceladas = [
            (t["id"], t["status"])
            for t in conexao.execute(
                f"SELECT id, status FROM tarefas WHERE ata_id = ? AND status IN "
                f"({', '.join('?' for _ in abertos)}) ORDER BY posicao",
                (ata_id, *abertos),
            ).fetchall()
        ]
        conexao.executemany(
            "UPDATE tarefas SET status = ?, atualizada_em = ?, concluida_em = NULL WHERE id = ?",
            [(StatusTarefa.CANCELADA.value, agora, tarefa_id) for tarefa_id, _ in canceladas],
        )
    return buscar_ata(ata_id), anterior, canceladas


def tarefas_com_cartao_e_prazo(ata_id: int) -> list[int]:
    """Ids das tarefas da ata com cartão no Trello e prazo_data (para o vencimento)."""
    inicializar_banco()
    with closing(_conectar()) as conexao:
        return [
            linha["id"]
            for linha in conexao.execute(
                "SELECT id FROM tarefas WHERE ata_id = ? AND trello_card_id IS NOT NULL "
                "AND prazo_data IS NOT NULL ORDER BY posicao",
                (ata_id,),
            ).fetchall()
        ]


def nomes_de_responsaveis() -> list[str]:
    """Responsáveis distintos de todas as tarefas (para anonimizar o histórico)."""
    inicializar_banco()
    with closing(_conectar()) as conexao:
        return [
            linha[0]
            for linha in conexao.execute(
                "SELECT DISTINCT responsavel FROM tarefas "
                "WHERE responsavel IS NOT NULL AND TRIM(responsavel) != '' ORDER BY 1"
            ).fetchall()
        ]


def outras_atas_do_arquivo(ata_id: int, arquivo_origem: str) -> int:
    """Quantas OUTRAS atas vêm de um arquivo com o mesmo nome base (sem extensão)."""
    base = Path(arquivo_origem).stem
    inicializar_banco()
    with closing(_conectar()) as conexao:
        linhas = conexao.execute(
            "SELECT arquivo_origem FROM reunioes WHERE id != ?", (ata_id,)
        ).fetchall()
    return sum(1 for linha in linhas if Path(linha[0]).stem == base)


def excluir_ata(ata_id: int) -> list[tuple[int, str | None]]:
    """Apaga a ata e, em cascata, as tarefas dela, numa transação.

    Devolve [(tarefa_id, trello_card_id)] das tarefas apagadas. A tabela de
    auditoria não é tocada (é append-only).
    """
    inicializar_banco()
    with closing(_conectar()) as conexao, conexao:
        if conexao.execute("SELECT 1 FROM reunioes WHERE id = ?", (ata_id,)).fetchone() is None:
            raise AtaNaoEncontradaError(f"Ata {ata_id} não encontrada.")
        tarefas = [
            (linha["id"], linha["trello_card_id"])
            for linha in conexao.execute(
                "SELECT id, trello_card_id FROM tarefas WHERE ata_id = ? ORDER BY posicao",
                (ata_id,),
            ).fetchall()
        ]
        conexao.execute("DELETE FROM tarefas WHERE ata_id = ?", (ata_id,))
        conexao.execute("DELETE FROM reunioes WHERE id = ?", (ata_id,))
    return tarefas
