"""Log de auditoria append-only e verificável (tabela `auditoria` do SQLite).

Cada linha registra um evento do sistema (ata gerada, aprovada, cartão do
Trello criado, follow-up executado...) e forma uma cadeia de hashes:

    hash = SHA-256(hash_anterior + conteúdo da linha)

onde o conteúdo é o JSON canônico de [id, criado_em, evento, entidade,
entidade_id, detalhes]. A primeira linha usa `HASH_INICIAL` como anterior.
Alterar, apagar ou inserir uma linha no meio quebra a cadeia a partir dali,
e `verificar()` aponta a primeira linha inconsistente.

Append-only: triggers do SQLite bloqueiam UPDATE e DELETE na tabela. Quem
tem acesso ao arquivo ainda pode remover os triggers; por isso a cadeia é a
garantia real, e `verificar()` mostra o último hash para você anotar (sem
uma âncora externa, reescrever a cadeia inteira de forma coerente, ou cortar
as últimas linhas, não é detectável).

Minimização: os `detalhes` passam sempre por `sanitizar()`. A auditoria
nunca guarda texto da transcrição, conteúdo da ata, e-mails completos,
chaves ou tokens; só ids, contagens, status, nomes de arquivo e e-mails
mascarados.

Falha ao registrar nunca derruba o fluxo: `registrar()` devolve False, avisa
no log (data/auditoria.log e stderr) e o programa segue.
"""

import hashlib
import json
import logging
import os
import re
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone

log = logging.getLogger("agenteht.auditoria")

HASH_INICIAL = "0" * 64

# ── Eventos ───────────────────────────────────────────────────────────────

ATA_GERADA = "ata_gerada"
ATA_ATUALIZADA = "ata_atualizada"
ATA_VOLTOU_PARA_RASCUNHO = "ata_voltou_para_rascunho"
ATA_APROVADA = "ata_aprovada"
ATA_REJEITADA = "ata_rejeitada"
EMAIL_ATA_ENVIADO = "email_ata_enviado"
EMAIL_ATA_FALHOU = "email_ata_falhou"
EMAIL_ATA_NAO_ENVIADO = "email_ata_nao_enviado"
DESTINATARIOS_ALTERADOS = "destinatarios_alterados"
TAREFA_STATUS_ALTERADO = "tarefa_status_alterado"
TRELLO_CARTAO_CRIADO = "trello_cartao_criado"
TRELLO_CARTAO_MOVIDO = "trello_cartao_movido"
TRELLO_CARTAO_ARQUIVADO = "trello_cartao_arquivado"
TRELLO_VENCIMENTO_ATUALIZADO = "trello_vencimento_atualizado"
TRELLO_FALHOU = "trello_falhou"
FOLLOWUP_EXECUTADO = "followup_executado"
DEDUPLICACAO_APLICADA = "deduplicacao_aplicada"
MIGRACAO_REVISAO = "migracao_revisao"
ANONIMIZACAO_APLICADA = "anonimizacao_aplicada"
DADOS_EXPURGADOS = "dados_expurgados"
ATA_EXCLUIDA = "ata_excluida"

# ── Esquema ───────────────────────────────────────────────────────────────

_SQL_CRIAR_TABELA = """
CREATE TABLE IF NOT EXISTS auditoria (
    id            INTEGER PRIMARY KEY,
    criado_em     TEXT NOT NULL,
    evento        TEXT NOT NULL,
    entidade      TEXT,
    entidade_id   INTEGER,
    detalhes      TEXT NOT NULL DEFAULT '{}',
    hash_anterior TEXT NOT NULL,
    hash          TEXT NOT NULL UNIQUE
)
"""

_SQL_TRIGGERS = (
    """
    CREATE TRIGGER IF NOT EXISTS auditoria_bloqueia_update
    BEFORE UPDATE ON auditoria
    BEGIN
        SELECT RAISE(ABORT, 'auditoria é somente de inclusão: UPDATE bloqueado');
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS auditoria_bloqueia_delete
    BEFORE DELETE ON auditoria
    BEGIN
        SELECT RAISE(ABORT, 'auditoria é somente de inclusão: DELETE bloqueado');
    END
    """,
)


def tabela_existe(conexao: sqlite3.Connection) -> bool:
    return (
        conexao.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'auditoria'"
        ).fetchone()
        is not None
    )


def preparar_tabela(conexao: sqlite3.Connection) -> None:
    """Cria a tabela e os triggers, se ainda não existirem (na conexão dada)."""
    conexao.execute(_SQL_CRIAR_TABELA)
    conexao.execute("CREATE INDEX IF NOT EXISTS idx_auditoria_evento ON auditoria (evento)")
    for sql in _SQL_TRIGGERS:
        conexao.execute(sql)


# ── Sanitização ───────────────────────────────────────────────────────────

# Chaves cujo valor é segredo: o valor some inteiro.
_CHAVE_SEGREDO = re.compile(
    r"key|token|senha|password|passwd|secret|segredo|authorization|credencia|cookie", re.I
)
# Chaves cujo valor é conteúdo da reunião ou da ata: nunca entram na auditoria.
_CHAVES_CONTEUDO = {
    "transcricao", "resumo", "conteudo", "texto", "descricao", "ata", "html", "corpo",
    "decisoes", "decisao", "riscos", "perguntas_abertas", "pergunta", "contexto",
    "tarefa", "tarefas_texto", "assunto", "prazo_original", "payload",
}
_EMAIL = re.compile(r"([A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]*@([A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,})")
_PADROES_SEGREDO = (
    re.compile(r"ATTA[0-9A-Za-z]{20,}"),  # token do Trello
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),  # chave do Google/Gemini
    re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{32,}(?![0-9A-Fa-f])"),  # chave/token em hex
    re.compile(r"(?i)\b(?:Bearer|OAuth)\s+[^\s,;]+"),
    re.compile(r"(?i)((?:key|token|senha|password|secret|oauth_[a-z_]+)=)[^&\s\"',;]+"),
)
# Variáveis do ambiente cujos valores nunca podem aparecer, mesmo fora dos padrões.
VARIAVEIS_SECRETAS = ("GEMINI_API_KEY", "TRELLO_API_KEY", "TRELLO_TOKEN")
REMOVIDO = "[removido]"
OMITIDO = "[omitido]"
MAX_TEXTO = 200


def mascarar_email(email: str) -> str:
    """"fulano@exemplo.com" → "f***@exemplo.com" (o mesmo formato do follow-up)."""
    return _EMAIL.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", email)


def _limpar_texto(texto: str, limite: int | None = MAX_TEXTO) -> str:
    for nome in VARIAVEIS_SECRETAS:
        valor = os.environ.get(nome, "").strip()
        if len(valor) >= 8 and valor in texto:
            texto = texto.replace(valor, REMOVIDO)
    for padrao in _PADROES_SEGREDO:
        texto = padrao.sub(
            lambda m: (m.group(1) if m.lastindex else "") + REMOVIDO, texto
        )
    texto = mascarar_email(texto)
    if limite is not None and len(texto) > limite:
        texto = texto[: limite - 1] + "…"
    return texto


def limpar_mensagem(texto: str) -> str:
    """Mensagem para mostrar na tela: mesma limpeza de `sanitizar` (e-mails
    mascarados, chaves e tokens removidos), mas sem cortar o texto."""
    return _limpar_texto(str(texto), limite=None)


def sanitizar(valor, chave: str | None = None):
    """Cópia de `valor` (dict/list/escalares) segura para a auditoria.

    - chave com cara de segredo (key, token, senha...) → "[removido]";
    - chave de conteúdo (transcricao, resumo, descricao...) → "[omitido]";
    - em qualquer texto: e-mails mascarados, chaves e tokens (padrões do
      Trello e do Gemini, hex longo, `token=...`, os valores das variáveis
      secretas do ambiente) removidos, e no máximo MAX_TEXTO caracteres.
    """
    if chave is not None:
        nome = str(chave).casefold()
        if _CHAVE_SEGREDO.search(nome):
            return REMOVIDO
        if nome in _CHAVES_CONTEUDO:
            return OMITIDO
    if isinstance(valor, dict):
        return {_limpar_texto(str(k)): sanitizar(v, str(k)) for k, v in valor.items()}
    if isinstance(valor, (list, tuple, set, frozenset)):
        itens = sorted(valor, key=str) if isinstance(valor, (set, frozenset)) else valor
        return [sanitizar(item) for item in itens]
    if valor is None or isinstance(valor, (bool, int, float)):
        return valor
    return _limpar_texto(str(valor))


# ── Cadeia de hashes ──────────────────────────────────────────────────────


def _agora_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def calcular_hash(
    hash_anterior: str,
    id_: int,
    criado_em: str,
    evento: str,
    entidade: str | None,
    entidade_id: int | None,
    detalhes: str,
) -> str:
    """SHA-256 de hash_anterior + JSON canônico da linha (detalhes como gravado)."""
    conteudo = json.dumps(
        [id_, criado_em, evento, entidade, entidade_id, detalhes],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256((hash_anterior + conteudo).encode("utf-8")).hexdigest()


def inserir(
    conexao: sqlite3.Connection,
    evento: str,
    entidade: str | None = None,
    entidade_id: int | None = None,
    detalhes: dict | None = None,
) -> int:
    """Acrescenta uma linha à cadeia, na transação já aberta em `conexao`.

    Devolve o id da linha. Quem chama cuida da transação (BEGIN IMMEDIATE em
    `registrar`, ou a transação da migração), para duas gravações simultâneas
    não lerem o mesmo "último hash".
    """
    detalhes_json = json.dumps(
        sanitizar(detalhes or {}), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    ultima = conexao.execute("SELECT id, hash FROM auditoria ORDER BY id DESC LIMIT 1").fetchone()
    novo_id = ultima[0] + 1 if ultima else 1
    anterior = ultima[1] if ultima else HASH_INICIAL
    criado_em = _agora_utc()
    entidade_id = int(entidade_id) if entidade_id is not None else None
    hash_ = calcular_hash(anterior, novo_id, criado_em, evento, entidade, entidade_id, detalhes_json)
    conexao.execute(
        "INSERT INTO auditoria (id, criado_em, evento, entidade, entidade_id, detalhes, "
        "hash_anterior, hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (novo_id, criado_em, evento, entidade, entidade_id, detalhes_json, anterior, hash_),
    )
    return novo_id


def _arquivo_de_log():
    import database

    return database.caminho().parent / "auditoria.log"


def avisar_falha(evento: str, erro: BaseException) -> None:
    """Falha ao auditar: log, data/auditoria.log e stderr. Nunca levanta erro."""
    mensagem = sanitizar(
        f"Auditoria: o evento '{evento}' não foi registrado ({type(erro).__name__}: {erro}). "
        "O fluxo seguiu normalmente."
    )
    try:
        log.warning(mensagem)
        arquivo = _arquivo_de_log()
        arquivo.parent.mkdir(parents=True, exist_ok=True)
        with arquivo.open("a", encoding="utf-8") as saida:
            saida.write(f"{_agora_utc()}  {mensagem}\n")
    except Exception:  # noqa: BLE001 - o aviso também não pode derrubar nada
        pass
    try:
        print(f"⚠️  {mensagem}", file=sys.stderr)
    except Exception:  # noqa: BLE001
        pass


def registrar(
    evento: str,
    entidade: str | None = None,
    entidade_id: int | None = None,
    detalhes: dict | None = None,
) -> bool:
    """Registra um evento na auditoria, numa transação própria.

    Devolve True se gravou. Qualquer falha (banco travado, disco, tabela
    corrompida...) vira aviso e devolve False: o fluxo que chamou segue, e
    o que ele já gravou (a ata, o status) não é desfeito.
    """
    try:
        import database

        database.inicializar_banco()
        with closing(sqlite3.connect(database.caminho(), timeout=10, isolation_level=None)) as conexao:
            conexao.execute("BEGIN IMMEDIATE")
            try:
                inserir(conexao, evento, entidade, entidade_id, detalhes)
                conexao.execute("COMMIT")
            except BaseException:
                conexao.execute("ROLLBACK")
                raise
        return True
    except Exception as erro:  # noqa: BLE001 - auditoria nunca derruba o fluxo
        avisar_falha(evento, erro)
        return False


# ── Consulta e verificação ────────────────────────────────────────────────


@dataclass(frozen=True)
class RegistroAuditoria:
    id: int
    criado_em: str
    evento: str
    entidade: str | None
    entidade_id: int | None
    detalhes: dict
    hash_anterior: str
    hash: str


def _abrir() -> sqlite3.Connection:
    import database

    database.inicializar_banco()
    conexao = sqlite3.connect(database.caminho())
    conexao.row_factory = sqlite3.Row
    return conexao


def _para_registro(linha: sqlite3.Row) -> RegistroAuditoria:
    try:
        detalhes = json.loads(linha["detalhes"])
    except (TypeError, json.JSONDecodeError):
        detalhes = {"_invalido": True}
    return RegistroAuditoria(
        id=linha["id"],
        criado_em=linha["criado_em"],
        evento=linha["evento"],
        entidade=linha["entidade"],
        entidade_id=linha["entidade_id"],
        detalhes=detalhes if isinstance(detalhes, dict) else {"valor": detalhes},
        hash_anterior=linha["hash_anterior"],
        hash=linha["hash"],
    )


def listar(evento: str | None = None, limite: int | None = 20) -> list[RegistroAuditoria]:
    """Registros mais recentes primeiro, opcionalmente de um evento só."""
    condicao, parametros = "", []
    if evento:
        condicao, parametros = "WHERE evento = ?", [evento]
    limite_sql = ""
    if limite is not None:
        limite_sql = " LIMIT ?"
        parametros.append(int(limite))
    with closing(_abrir()) as conexao:
        linhas = conexao.execute(
            f"SELECT * FROM auditoria {condicao} ORDER BY id DESC{limite_sql}", parametros
        ).fetchall()
    return [_para_registro(linha) for linha in linhas]


@dataclass(frozen=True)
class ResultadoVerificacao:
    total: int
    primeira_invalida: int | None = None  # id da primeira linha adulterada
    motivo: str | None = None
    ultimo_hash: str | None = None

    @property
    def integra(self) -> bool:
        return self.primeira_invalida is None


def verificar_conexao(conexao: sqlite3.Connection) -> ResultadoVerificacao:
    """Recalcula a cadeia inteira, em ordem de id, e para na primeira falha."""
    anterior = HASH_INICIAL
    id_esperado = 1
    total = 0
    for linha in conexao.execute(
        "SELECT id, criado_em, evento, entidade, entidade_id, detalhes, hash_anterior, hash "
        "FROM auditoria ORDER BY id"
    ):
        id_, criado_em, evento, entidade, entidade_id, detalhes, hash_anterior, hash_ = tuple(linha)
        total += 1
        if id_ != id_esperado:
            return ResultadoVerificacao(
                total, id_, f"falta o registro #{id_esperado} (sequência de ids quebrada)"
            )
        if hash_anterior != anterior:
            return ResultadoVerificacao(
                total, id_, "hash_anterior não confere com o hash do registro anterior"
            )
        if calcular_hash(anterior, id_, criado_em, evento, entidade, entidade_id, detalhes) != hash_:
            return ResultadoVerificacao(
                total, id_, "o conteúdo do registro não confere com o hash gravado"
            )
        anterior = hash_
        id_esperado += 1
    return ResultadoVerificacao(total, ultimo_hash=anterior if total else None)


def verificar() -> ResultadoVerificacao:
    with closing(_abrir()) as conexao:
        return verificar_conexao(conexao)
