"""Varredura de segredos e dados pessoais no que o Git publica.

    python scripts/verificar_segredos.py                # arquivos rastreados (estado atual)
    python scripts/verificar_segredos.py --historico    # todas as revisões de todos os branches
    python scripts/verificar_segredos.py --nomes lista.txt   # + nomes reais a procurar

Só biblioteca padrão (e o executável do git). Sai com código 1 se achar
qualquer coisa, 0 se estiver limpo. Os achados aparecem SEMPRE mascarados:
categoria, arquivo:linha (e o commit, no histórico) e o valor parcial.

O que procura:
- chaves do Google/Gemini (AIza...), tokens e chaves do Trello (64 e 32 hex,
  ATTA...), variáveis de chave com valor (GEMINI_API_KEY=..., TRELLO_TOKEN=...);
- "password"/"senha" com valor literal;
- URLs de webhook do n8n que não sejam locais (127.0.0.1/localhost) nem de
  domínio fictício, e qualquer endereço *.n8n.cloud;
- e-mails fora dos domínios fictícios (example.com/.org/.net, exemplo.com,
  exemplo.com.br, teste.local, *.test, *.invalid, *.example);
- telefones, CPF e CNPJ (CPF/CNPJ só com dígitos verificadores válidos);
- caminhos locais com nome de usuário (C:\\Users\\fulano, /home/fulano);
- nomes reais conhecidos: chaves de config/responsaveis.json e termos de
  config/termos_sensiveis.txt (arquivos locais, nunca versionados), mais
  os de --nomes. Sem esses arquivos, a checagem de nomes é pulada;
- arquivos sensíveis rastreados (.env, data/, output/, transcricoes/,
  config reais, backups e *.db, exceto data/demo/demo.db).

Dados de teste fictícios que imitam o formato (o CPF de exemplo da
anonimização, por exemplo) ficam liberados linha a linha com o comentário
`verificar-segredos: ficticio`.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import sqlite3
import subprocess
import sys
import tempfile
import unicodedata
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

RAIZ = Path(__file__).resolve().parent.parent
MARCADOR_FICTICIO = "verificar-segredos: ficticio"

DOMINIOS_FICTICIOS = {
    "example.com", "example.org", "example.net", "exemplo.com", "exemplo.com.br", "teste.local",
}
SUFIXOS_FICTICIOS = (".example", ".test", ".invalid", ".localhost", ".local", ".tld")
# Endereços públicos de serviço (atribuição de commits), não de pessoas.
EMAILS_DE_SERVICO = {"noreply@anthropic.com", "noreply@github.com"}
SUFIXOS_DE_SERVICO = ("@users.noreply.github.com",)
HOSTS_LOCAIS = {"127.0.0.1", "localhost", "0.0.0.0", "host.docker.internal", "[::1]"}
VALORES_DE_EXEMPLO = ("ficticia", "ficticio", "fake", "exemplo", "example", "dummy", "falso",
                      "falsa", "teste", "xxx", "sua_chave", "seu_token", "placeholder", "changeme")

ARQUIVOS_SENSIVEIS = (
    (re.compile(r"(^|/)\.env(\.[^/]*)?$"), ".env (só o .env.example pode ser versionado)"),
    (re.compile(r"^data/(?!demo/demo\.db$)"), "pasta data/ (só data/demo/demo.db)"),
    (re.compile(r"^output/"), "pasta output/"),
    (re.compile(r"^transcricoes/"), "pasta transcricoes/"),
    (re.compile(r"^config/responsaveis\.json$"), "mapeamento real de responsáveis"),
    (re.compile(r"^config/termos_sensiveis\.txt$"), "termos sensíveis reais"),
    (re.compile(r"(^|/)backups?/"), "backup"),
    (re.compile(r"\.(db|sqlite3?)$"), "banco de dados"),
    (re.compile(r"(^|/)\.streamlit/secrets\.toml$"), "segredos do Streamlit"),
    (re.compile(r"\.(key|pem|p12|pfx)$"), "chave privada"),
    (re.compile(r"^samples/reuniaoia-"), "gravação/transcrição real do Teams"),
)
EXCECOES_SENSIVEIS = {".env.example"}


# ── Padrões ───────────────────────────────────────────────────────────────

RE_GOOGLE = re.compile(r"AIza[0-9A-Za-z_\-]{35}")
RE_TRELLO_TOKEN = re.compile(r"(?<![0-9A-Za-z])(?:ATTA[0-9A-Za-z]{60,}|[0-9a-f]{64})(?![0-9A-Za-z])")
RE_TRELLO_CHAVE = re.compile(
    r"(?i)trello[\w ]{0,20}(?:key|chave)['\"]?\s*[=:]\s*['\"]?([0-9a-f]{32})(?![0-9a-f])")
RE_VARIAVEL_CHAVE = re.compile(
    r"\b(GEMINI_API_KEY|GOOGLE_API_KEY|OPENAI_API_KEY|ANTHROPIC_API_KEY|TRELLO_API_KEY|"
    r"TRELLO_TOKEN|N8N_API_KEY|SMTP_PASSWORD|SMTP_PASS|SMTP_SENHA)['\"]?\s*[=:]\s*['\"]?"
    r"([^\s'\"#,)}]+)")
RE_LITERAL_DE_ACESSO = re.compile(
    r"(?i)\b(password|passwd|senha|smtp_pass\w*|app_password|senha_de_app)['\"]?\s*[:=]\s*"
    r"['\"]([^'\"\s]{4,})['\"]")
RE_ENV_DE_ACESSO = re.compile(r"(?im)^\s*\w*(PASSWORD|SENHA|PASSWD)\w*\s*=\s*([^\s#'\"]+)")
RE_WEBHOOK = re.compile(r"https?://([^/\s'\"<>)]+)[^\s'\"<>)]*/webhook(?:-test)?/[^\s'\"<>)]*")
RE_N8N_CLOUD = re.compile(r"[A-Za-z0-9-]+\.app\.n8n\.cloud\b")
RE_EMAIL = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})")
RE_TELEFONE = re.compile(
    r"(?<![\d.])(?:\+?55[\s-]?)?\(?(?<!\d)[1-9]{2}\)?[\s-]?9?\d{4}[\s-]\d{4}(?![\d])")
RE_CPF = re.compile(r"(?<![\d.])\d{3}\.\d{3}\.\d{3}-\d{2}(?![\d])")
RE_CNPJ = re.compile(r"(?<![\d.])\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}(?![\d])")
RE_CAMINHO_LOCAL = re.compile(
    r"(?i)(?:[A-Z]:[\\/]{1,2}Users[\\/]{1,2}|/home/|/Users/)([A-Za-z0-9._-]+)")
USUARIOS_GENERICOS = {"public", "default", "runner", "user", "usuario", "fulano", "voce", "you",
                      "nome", "seu_usuario", "<usuario>", "appuser", "adminuser",
                      "node"}  # node: usuário padrão do contêiner do n8n


@dataclass(frozen=True)
class Achado:
    categoria: str
    arquivo: str
    linha: int
    valor: str  # já mascarado
    commit: str | None = None

    def __str__(self) -> str:
        onde = f"{self.arquivo}:{self.linha}" if self.linha else self.arquivo
        commit = f" (commit {self.commit[:8]})" if self.commit else ""
        return f"[{self.categoria}] {onde}{commit}: {self.valor}"


# ── Máscaras ──────────────────────────────────────────────────────────────


def mascarar(valor: str, visiveis: int = 4) -> str:
    return f"{valor[:visiveis]}… ({len(valor)} caracteres)"


def mascarar_email(email: str) -> str:
    local, _, dominio = email.partition("@")
    partes = dominio.split(".")
    return f"{local[:1]}***@{partes[0][:1]}***.{'.'.join(partes[1:])}"


def mascarar_digitos(valor: str) -> str:
    digitos = re.sub(r"\D", "", valor)
    return f"{'*' * (len(digitos) - 2)}{digitos[-2:]} ({len(digitos)} dígitos)"


def mascarar_nome(nome: str) -> str:
    return " ".join(f"{p[:1]}***" for p in nome.split())


# ── Regras ────────────────────────────────────────────────────────────────


def _de_exemplo(valor: str) -> bool:
    baixo = valor.casefold()
    return (not valor or valor.startswith(("<", "$", "{", "%")) or set(valor) <= {".", "*", "x", "X"}
            or any(p in baixo for p in VALORES_DE_EXEMPLO) or "os.getenv" in baixo)


def dominio_ficticio(dominio: str) -> bool:
    dominio = dominio.casefold().rstrip(".")
    if any(r.startswith("-") or r.endswith("-") for r in dominio.split(".")):
        return True  # nome de domínio inválido (exemplo de entrada errada nos testes)
    return dominio in DOMINIOS_FICTICIOS or dominio.endswith(SUFIXOS_FICTICIOS) or any(
        dominio.endswith("." + d) for d in DOMINIOS_FICTICIOS)


def email_permitido(email: str) -> bool:
    email = email.casefold()
    dominio = email.rpartition("@")[2]
    return (dominio_ficticio(dominio) or email in EMAILS_DE_SERVICO
            or email.endswith(SUFIXOS_DE_SERVICO))


def _host_permitido(host: str) -> bool:
    host = host.casefold().rpartition("@")[2]
    nome = host.rsplit(":", 1)[0] if not host.startswith("[") else host
    return nome in HOSTS_LOCAIS or dominio_ficticio(nome)


def _cpf_valido(cpf: str) -> bool:
    d = [int(c) for c in re.sub(r"\D", "", cpf)]
    if len(set(d)) == 1:
        return False
    for n in (9, 10):
        soma = sum(v * (n + 1 - i) for i, v in enumerate(d[:n]))
        if (soma * 10 % 11) % 10 != d[n]:
            return False
    return True


def _cnpj_valido(cnpj: str) -> bool:
    d = [int(c) for c in re.sub(r"\D", "", cnpj)]
    if len(set(d)) == 1:
        return False
    for n, pesos in ((12, [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]), (13, [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2])):
        resto = sum(v * p for v, p in zip(d[:n], pesos)) % 11
        if (0 if resto < 2 else 11 - resto) != d[n]:
            return False
    return True


def _sem_acentos(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c)).casefold()


def checar_linha(linha: str, nomes: list[tuple[str, re.Pattern]] = ()) -> list[tuple[str, str]]:
    """[(categoria, valor mascarado)] de uma linha de texto."""
    if MARCADOR_FICTICIO in linha:
        return []
    achados = []
    for m in RE_GOOGLE.finditer(linha):
        achados.append(("chave Google/Gemini", mascarar(m.group())))
    for m in RE_TRELLO_TOKEN.finditer(linha):
        achados.append(("token do Trello (64 hex)", mascarar(m.group())))
    for m in RE_TRELLO_CHAVE.finditer(linha):
        achados.append(("chave do Trello (32 hex)", mascarar(m.group(1))))
    for m in RE_VARIAVEL_CHAVE.finditer(linha):
        if not _de_exemplo(m.group(2)) and not m.group(2).startswith(("AIza",)):
            achados.append((f"{m.group(1)} com valor", mascarar(m.group(2), 2)))
    for m in RE_LITERAL_DE_ACESSO.finditer(linha):
        if not _de_exemplo(m.group(2)):
            achados.append(("senha com valor", mascarar(m.group(2), 1)))
    for m in RE_ENV_DE_ACESSO.finditer(linha):
        if not _de_exemplo(m.group(2)):
            achados.append(("senha com valor", mascarar(m.group(2), 1)))
    for m in RE_WEBHOOK.finditer(linha):
        if not _host_permitido(m.group(1)):
            achados.append(("webhook n8n não local", mascarar(m.group(), 12)))
    for m in RE_N8N_CLOUD.finditer(linha):
        achados.append(("instância n8n.cloud", mascarar(m.group(), 3)))
    for m in RE_EMAIL.finditer(linha):
        if not email_permitido(m.group()):
            achados.append(("e-mail real", mascarar_email(m.group())))
    for m in RE_CPF.finditer(linha):
        if _cpf_valido(m.group()):
            achados.append(("CPF", mascarar_digitos(m.group())))
    for m in RE_CNPJ.finditer(linha):
        if _cnpj_valido(m.group()):
            achados.append(("CNPJ", mascarar_digitos(m.group())))
    for m in RE_TELEFONE.finditer(linha):
        achados.append(("telefone", mascarar_digitos(m.group())))
    for m in RE_CAMINHO_LOCAL.finditer(linha):
        if m.group(1).casefold() not in USUARIOS_GENERICOS:
            achados.append(("caminho local com usuário", f"…{m.group()[:3]}…/{m.group(1)[:1]}*** "))
    if nomes:
        normal = _sem_acentos(linha)
        for nome, padrao in nomes:
            if padrao.search(normal):
                achados.append(("nome real conhecido", mascarar_nome(nome)))
    return achados


def arquivo_sensivel(caminho: str) -> str | None:
    caminho = PurePosixPath(caminho).as_posix()
    if caminho in EXCECOES_SENSIVEIS:
        return None
    for padrao, descricao in ARQUIVOS_SENSIVEIS:
        if padrao.search(caminho):
            if caminho == "data/demo/demo.db":
                return None
            return descricao
    return None


# ── Conteúdo dos arquivos ─────────────────────────────────────────────────

_BINARIOS_SO_PADROES_FORTES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".woff", ".woff2", ".ttf",
                               ".otf", ".pdf", ".mp4", ".mp3", ".wav", ".zip"}
_CATEGORIAS_FORTES = {"chave Google/Gemini", "e-mail real", "webhook n8n não local",
                      "instância n8n.cloud", "caminho local com usuário"}


def _texto_do_docx(dados: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(dados)) as pacote:
            partes = [pacote.read(n).decode("utf-8", "replace") for n in pacote.namelist()
                      if n.endswith(".xml") or n.endswith(".rels")]
    except zipfile.BadZipFile:
        return dados.decode("latin-1")
    return "\n".join(re.sub(r"<[^>]+>", " ", p) for p in partes)


def _texto_do_sqlite(dados: bytes) -> str:
    with tempfile.TemporaryDirectory() as pasta:
        arquivo = Path(pasta) / "copia.db"
        arquivo.write_bytes(dados)
        try:
            conexao = sqlite3.connect(f"file:{arquivo.as_posix()}?mode=ro&immutable=1", uri=True)
            try:
                return "\n".join(_linhas_do_banco(conexao))
            finally:
                conexao.close()
        except sqlite3.DatabaseError:
            return dados.decode("latin-1")


def _linhas_do_banco(conexao: sqlite3.Connection):
    """Uma linha por registro ("tabela: coluna=valor ..."). Colunas de hash
    (SHA-256 da auditoria e da transcrição) ficam de fora: são 64 hex
    legítimos que imitariam um token do Trello."""
    tabelas = [n for (n,) in conexao.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
    for tabela in tabelas:
        cursor = conexao.execute(f'SELECT * FROM "{tabela}"')
        colunas = [d[0] for d in cursor.description]
        for registro in cursor:
            yield f"{tabela}: " + " ".join(
                f"{c}={v}" for c, v in zip(colunas, registro) if "hash" not in c.casefold())


def linhas_do_conteudo(caminho: str, dados: bytes) -> tuple[list[str], bool]:
    """(linhas, só_padrões_fortes)."""
    sufixo = PurePosixPath(caminho).suffix.casefold()
    if sufixo == ".docx":
        return _texto_do_docx(dados).splitlines(), False
    if sufixo in {".db", ".sqlite", ".sqlite3"} or dados.startswith(b"SQLite format 3\x00"):
        return _texto_do_sqlite(dados).splitlines(), False
    if sufixo in _BINARIOS_SO_PADROES_FORTES or b"\x00" in dados[:8192]:
        return dados.decode("latin-1").splitlines(), True
    return dados.decode("utf-8", "replace").splitlines(), False


def checar_conteudo(caminho: str, dados: bytes, nomes=(), commit: str | None = None) -> list[Achado]:
    if caminho == "scripts/verificar_segredos.py":
        nomes = ()  # este arquivo descreve os padrões; os nomes nunca estão nele
    linhas, so_fortes = linhas_do_conteudo(caminho, dados)
    achados = []
    for numero, linha in enumerate(linhas, 1):
        for categoria, valor in checar_linha(linha, () if so_fortes else nomes):
            if so_fortes and categoria not in _CATEGORIAS_FORTES:
                continue
            achados.append(Achado(categoria, caminho, numero, valor, commit))
    return achados


# ── Nomes reais (arquivos locais, nunca versionados) ──────────────────────


def carregar_nomes(extras: list[Path] = ()) -> list[tuple[str, re.Pattern]]:
    nomes: set[str] = set()
    responsaveis = RAIZ / "config" / "responsaveis.json"
    if responsaveis.is_file():
        try:
            dados = json.loads(responsaveis.read_text(encoding="utf-8"))
            nomes |= {k for k in dados if isinstance(k, str) and not k.startswith("_")}
        except (OSError, ValueError):
            pass
    for arquivo in [RAIZ / "config" / "termos_sensiveis.txt", *extras]:
        if Path(arquivo).is_file():
            for linha in Path(arquivo).read_text(encoding="utf-8").splitlines():
                linha = linha.strip()
                if linha and not linha.startswith("#"):
                    nomes.add(linha)
    # Os nomes dos arquivos de exemplo (versionados) são fictícios por definição.
    exemplo = RAIZ / "config" / "responsaveis.exemplo.json"
    if exemplo.is_file():
        try:
            nomes -= set(json.loads(exemplo.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    termos_exemplo = RAIZ / "config" / "termos_sensiveis.exemplo.txt"
    if termos_exemplo.is_file():
        nomes -= {l.strip() for l in termos_exemplo.read_text(encoding="utf-8").splitlines()}
    padroes = []
    for nome in sorted(n for n in nomes if len(n.strip()) >= 3):
        normal = re.escape(_sem_acentos(nome.strip())).replace(r"\ ", r"\s+")
        padroes.append((nome, re.compile(rf"(?<!\w){normal}(?!\w)")))
    return padroes


# ── Git ───────────────────────────────────────────────────────────────────


def _git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=RAIZ, check=True, capture_output=True).stdout


def arquivos_rastreados() -> list[str]:
    return [p for p in _git("ls-files", "-z").decode("utf-8").split("\0") if p]


def verificar_estado_atual(nomes=()) -> list[Achado]:
    achados = []
    for caminho in arquivos_rastreados():
        if (motivo := arquivo_sensivel(caminho)) is not None:
            achados.append(Achado("arquivo sensível rastreado", caminho, 0, motivo))
        arquivo = RAIZ / caminho
        if arquivo.is_file():
            achados += checar_conteudo(caminho, arquivo.read_bytes(), nomes)
    return achados


def _blobs_do_historico():
    """(commit, caminho, sha) de cada blob na primeira revisão em que aparece."""
    vistos: set[str] = set()
    for commit in _git("rev-list", "--all", "--reverse").decode().split():
        for entrada in _git("ls-tree", "-r", "-z", commit).decode("utf-8").split("\0"):
            if not entrada:
                continue
            meta, caminho = entrada.split("\t", 1)
            _, tipo, sha = meta.split()
            if tipo == "blob" and sha not in vistos:
                vistos.add(sha)
                yield commit, caminho, sha


def verificar_historico(nomes=()) -> list[Achado]:
    achados = []
    caminhos_vistos: set[str] = set()
    for commit, caminho, sha in _blobs_do_historico():
        if caminho not in caminhos_vistos:
            caminhos_vistos.add(caminho)
            if (motivo := arquivo_sensivel(caminho)) is not None:
                achados.append(Achado("arquivo sensível no histórico", caminho, 0, motivo, commit))
        achados += checar_conteudo(caminho, _git("cat-file", "blob", sha), nomes, commit)
    for registro in _git("log", "--all", "--format=%H%x00%an%x00%ae%x00%cn%x00%ce%x00%B%x1e").decode(
            "utf-8", "replace").split("\x1e"):
        if not registro.strip():
            continue
        commit, autor, email_autor, committer, email_committer, mensagem = registro.strip("\n").split("\0", 5)
        for email in {email_autor, email_committer}:
            if not email_permitido(email):
                achados.append(Achado("e-mail do autor do commit", "(metadados)", 0,
                                      mascarar_email(email), commit))
        for numero, linha in enumerate(mensagem.splitlines(), 1):
            for categoria, valor in checar_linha(linha, nomes):
                achados.append(Achado(categoria, "(mensagem do commit)", numero, valor, commit))
    return achados


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Procura segredos e dados pessoais no que o Git publica.")
    parser.add_argument("--historico", action="store_true",
                        help="varre todas as revisões de todos os branches (não só o estado atual)")
    parser.add_argument("--nomes", type=Path, action="append", default=[],
                        help="arquivo com nomes reais (um por linha) a procurar; nunca é impresso")
    args = parser.parse_args(argv)
    nomes = carregar_nomes(args.nomes)
    achados = verificar_historico(nomes) if args.historico else verificar_estado_atual(nomes)
    alvo = "histórico completo" if args.historico else "arquivos rastreados"
    unicos = list(dict.fromkeys(str(a) for a in achados))
    if not unicos:
        extra = f", {len(nomes)} nome(s) real(is) conferido(s)" if nomes else ", sem lista de nomes reais"
        print(f"OK: nenhum segredo ou dado pessoal encontrado ({alvo}{extra}).")
        return 0
    print(f"ATENÇÃO: {len(unicos)} achado(s) no {alvo} (valores mascarados):")
    for linha in unicos:
        print(f"  {linha}")
    return 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
