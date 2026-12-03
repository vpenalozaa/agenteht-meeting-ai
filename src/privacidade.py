"""Retenção (expurgo de dados antigos) e exclusão de uma ata a pedido do titular.

Retenção (`limpar_dados`, comando `limpar-dados`): por padrão só simula.
Com `aplicar=True`, apaga:
- transcrições em cache (transcricoes/*.txt) e HTMLs (output/*.html) mais
  antigos que AGENTEHT_RETENCAO_DIAS (padrão 90);
- backups do banco (data/backups/*.db) mais antigos que
  AGENTEHT_RETENCAO_BACKUPS_DIAS (padrão 30), mantendo SEMPRE os 3 mais
  recentes, qualquer que seja a idade.
A idade é a data de modificação do arquivo. O banco principal nunca é
apagado. O expurgo aplicado vai para a auditoria (contagens e bytes).

Exclusão (`excluir_ata`, comando `atas excluir ID --confirmar`): faz backup do
banco, apaga a ata e as tarefas dela, arquiva no Trello os cartões ligados
(falha tolerada) e apaga os HTMLs e a transcrição em cache daquela ata. Se
outra ata vier de um arquivo com o mesmo nome base, os arquivos ficam (não
dá para saber de qual ata são) e isso vira aviso. A auditoria registra só
ids e contagens, e continua intacta (append-only).
"""

import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import ambiente

import auditoria
import database
from nomes import nome_seguro
from integracao_trello import arquivar_cartoes

_RAIZ = Path(__file__).resolve().parent.parent
PASTA_TRANSCRICOES = _RAIZ / "transcricoes"
PASTA_SAIDA = _RAIZ / "output"

VAR_RETENCAO_DIAS = "AGENTEHT_RETENCAO_DIAS"
VAR_RETENCAO_BACKUPS_DIAS = "AGENTEHT_RETENCAO_BACKUPS_DIAS"
RETENCAO_PADRAO_DIAS = 90
RETENCAO_BACKUPS_PADRAO_DIAS = 30
BACKUPS_SEMPRE_MANTIDOS = 3

TRANSCRICOES, HTMLS, BACKUPS = "transcricoes", "htmls", "backups"


class PrivacidadeError(Exception):
    """Erro previsível de configuração, com mensagem pronta."""


def _carregar_env() -> None:
    """Lê o .env (nunca no modo demonstração: veja ambiente.py). Os testes trocam."""
    ambiente.carregar_env()


def pasta_backups() -> Path:
    return database.caminho().parent / "backups"


# ── Retenção ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ConfigRetencao:
    dias: int = RETENCAO_PADRAO_DIAS
    dias_backups: int = RETENCAO_BACKUPS_PADRAO_DIAS


def _dias(variavel: str, padrao: int) -> int:
    texto = os.getenv(variavel, "").strip()
    if not texto:
        return padrao
    if not texto.isdigit() or int(texto) < 1:
        raise PrivacidadeError(f"{variavel} precisa ser um número inteiro de dias, 1 ou mais.")
    return int(texto)


def carregar_config() -> ConfigRetencao:
    _carregar_env()
    return ConfigRetencao(
        dias=_dias(VAR_RETENCAO_DIAS, RETENCAO_PADRAO_DIAS),
        dias_backups=_dias(VAR_RETENCAO_BACKUPS_DIAS, RETENCAO_BACKUPS_PADRAO_DIAS),
    )


@dataclass(frozen=True)
class ArquivoExpurgo:
    caminho: Path
    categoria: str
    tamanho: int
    idade_dias: int


@dataclass
class RelatorioExpurgo:
    aplicado: bool
    config: ConfigRetencao
    candidatos: list[ArquivoExpurgo] = field(default_factory=list)
    backups_protegidos: list[ArquivoExpurgo] = field(default_factory=list)  # velhos, mas entre os 3
    apagados: list[ArquivoExpurgo] = field(default_factory=list)
    falhas: list[str] = field(default_factory=list)

    def da_categoria(self, categoria: str, lista: list[ArquivoExpurgo] | None = None):
        return [a for a in (self.candidatos if lista is None else lista) if a.categoria == categoria]

    @property
    def bytes_candidatos(self) -> int:
        return sum(a.tamanho for a in self.candidatos)

    @property
    def bytes_liberados(self) -> int:
        return sum(a.tamanho for a in self.apagados)


def _arquivos(pasta: Path, padrao: str) -> list[Path]:
    if not pasta.is_dir():
        return []
    principal = database.caminho().resolve()
    return [p for p in pasta.glob(padrao) if p.is_file() and p.resolve() != principal]


def _info(caminho: Path, categoria: str, agora: datetime) -> ArquivoExpurgo:
    estado = caminho.stat()
    idade = agora - datetime.fromtimestamp(estado.st_mtime)
    return ArquivoExpurgo(caminho, categoria, estado.st_size, idade.days)


def planejar_expurgo(agora: datetime | None = None, config: ConfigRetencao | None = None) -> RelatorioExpurgo:
    """O que seria apagado hoje, sem apagar nada."""
    agora = agora or datetime.now()
    config = config or carregar_config()
    relatorio = RelatorioExpurgo(aplicado=False, config=config)
    for pasta, padrao, categoria in (
        (PASTA_TRANSCRICOES, "*.txt", TRANSCRICOES),
        (PASTA_SAIDA, "*.html", HTMLS),
    ):
        for caminho in sorted(_arquivos(pasta, padrao)):
            info = _info(caminho, categoria, agora)
            if info.idade_dias >= config.dias:
                relatorio.candidatos.append(info)

    backups = sorted(
        (_info(c, BACKUPS, agora) for c in _arquivos(pasta_backups(), "*.db")),
        key=lambda a: (a.caminho.stat().st_mtime, a.caminho.name),
        reverse=True,
    )
    for posicao, info in enumerate(backups):
        if info.idade_dias < config.dias_backups:
            continue
        if posicao < BACKUPS_SEMPRE_MANTIDOS:
            relatorio.backups_protegidos.append(info)
        else:
            relatorio.candidatos.append(info)
    return relatorio


def limpar_dados(
    aplicar: bool = False, agora: datetime | None = None, config: ConfigRetencao | None = None
) -> RelatorioExpurgo:
    """Simula (padrão) ou aplica o expurgo. Falha ao apagar um arquivo não
    interrompe os outros: fica em `falhas` (só o nome e o tipo do erro)."""
    ambiente.exigir_fora_da_demo("Retenção (limpar-dados)")
    relatorio = planejar_expurgo(agora, config)
    if not aplicar:
        return relatorio
    relatorio.aplicado = True
    for arquivo in relatorio.candidatos:
        try:
            arquivo.caminho.unlink()
        except FileNotFoundError:
            continue
        except OSError as erro:
            relatorio.falhas.append(f"{arquivo.caminho.name}: {type(erro).__name__}")
            continue
        relatorio.apagados.append(arquivo)
    auditoria.registrar(
        auditoria.DADOS_EXPURGADOS, "arquivos", None,
        {
            "transcricoes": len(relatorio.da_categoria(TRANSCRICOES, relatorio.apagados)),
            "htmls": len(relatorio.da_categoria(HTMLS, relatorio.apagados)),
            "backups": len(relatorio.da_categoria(BACKUPS, relatorio.apagados)),
            "bytes_liberados": relatorio.bytes_liberados,
            "falhas": len(relatorio.falhas),
            "backups_protegidos": len(relatorio.backups_protegidos),
            "retencao_dias": relatorio.config.dias,
            "retencao_backups_dias": relatorio.config.dias_backups,
        },
    )
    return relatorio


# ── Exclusão de uma ata ───────────────────────────────────────────────────


@dataclass
class ResultadoExclusao:
    ata_id: int
    arquivo_origem: str
    aplicado: bool
    tarefas: int = 0
    cartoes: list[str] = field(default_factory=list)
    cartoes_arquivados: int = 0
    htmls: list[Path] = field(default_factory=list)
    transcricoes: list[Path] = field(default_factory=list)
    arquivos_compartilhados: int = 0  # outras atas com o mesmo nome de arquivo
    backup: Path | None = None
    avisos: list[str] = field(default_factory=list)


def _arquivos_da_ata(arquivo_origem: str) -> tuple[list[Path], list[Path]]:
    """HTMLs (ata_<nome>_AAAAMMDD_HHMM[_rascunho].html) e a transcrição em
    cache (<nome>.txt) gerados a partir deste arquivo."""
    base = Path(arquivo_origem).stem
    # O HTML usa o nome seguro (ASCII); HTMLs antigos podem ter o nome original.
    nomes = "|".join(re.escape(n) for n in dict.fromkeys((nome_seguro(base), base)))
    padrao = re.compile(rf"^ata_(?:{nomes})_\d{{8}}_\d{{4}}(?:_rascunho)?\.html$")
    htmls = sorted(p for p in _arquivos(PASTA_SAIDA, "*.html") if padrao.match(p.name))
    cache = PASTA_TRANSCRICOES / f"{base}.txt"
    return htmls, ([cache] if cache.is_file() else [])


def planejar_exclusao(ata_id: int) -> ResultadoExclusao:
    """O que `excluir_ata` apagaria, sem apagar nada."""
    registro = database.buscar_ata(ata_id)
    tarefas = [t for t in database.listar_tarefas() if t.ata_id == ata_id]
    resultado = ResultadoExclusao(
        ata_id=ata_id,
        arquivo_origem=registro.arquivo_origem,
        aplicado=False,
        tarefas=len(tarefas),
        cartoes=[t.trello_card_id for t in tarefas if t.trello_card_id],
        arquivos_compartilhados=database.outras_atas_do_arquivo(ata_id, registro.arquivo_origem),
    )
    if resultado.arquivos_compartilhados:
        resultado.avisos.append(
            f"Outras {resultado.arquivos_compartilhados} ata(s) vêm de um arquivo com o mesmo "
            "nome: os HTMLs e a transcrição em cache ficam (podem ser delas). Apague à mão "
            "se forem desta ata."
        )
    else:
        resultado.htmls, resultado.transcricoes = _arquivos_da_ata(registro.arquivo_origem)
    return resultado


def caminho_backup_exclusao(ata_id: int, momento: datetime | None = None) -> Path:
    """data/backups/agenteht_AAAAMMDD_HHMMSS_antes_exclusao_ata_N.db"""
    momento = momento or datetime.now()
    nome = f"{database.caminho().stem}_{momento:%Y%m%d_%H%M%S}_antes_exclusao_ata_{ata_id}.db"
    return pasta_backups() / nome


def excluir_ata(ata_id: int, confirmar: bool = False, arquivar=None) -> ResultadoExclusao:
    """Sem `confirmar`, só diz o que seria apagado. Com `confirmar`: backup,
    exclusão no banco, cartões arquivados, arquivos apagados e auditoria.

    O banco vem primeiro (é a fonte da verdade): se o Trello ou um arquivo
    falhar depois, a ata já foi excluída e a falha vira aviso. `arquivar`
    troca a função que arquiva os cartões (o modo demonstração passa uma
    simulação); o padrão é `integracao_trello.arquivar_cartoes`.
    """
    ambiente.exigir_fora_da_demo("Exclusão de ata")
    resultado = planejar_exclusao(ata_id)
    if not confirmar:
        return resultado

    resultado.backup = database.criar_backup(caminho_backup_exclusao(ata_id))
    apagadas = database.excluir_ata(ata_id)
    resultado.aplicado = True
    resultado.tarefas = len(apagadas)

    cartoes = [(tarefa_id, card) for tarefa_id, card in apagadas if card]
    resultado.cartoes = [card for _, card in cartoes]
    if cartoes:
        resultado.cartoes_arquivados, avisos = (arquivar or arquivar_cartoes)(cartoes)
        resultado.avisos += avisos

    for lista in (resultado.htmls, resultado.transcricoes):
        removidos = []
        for caminho in lista:
            try:
                caminho.unlink()
            except FileNotFoundError:
                continue
            except OSError as erro:
                resultado.avisos.append(f"Não foi possível apagar {caminho.name}: {type(erro).__name__}")
                continue
            removidos.append(caminho)
        lista[:] = removidos

    auditoria.registrar(
        auditoria.ATA_EXCLUIDA, "ata", ata_id,
        {
            "tarefas": resultado.tarefas,
            "tarefa_ids": [tarefa_id for tarefa_id, _ in apagadas],
            "cartoes": len(resultado.cartoes),
            "cartoes_arquivados": resultado.cartoes_arquivados,
            "htmls_apagados": len(resultado.htmls),
            "transcricoes_apagadas": len(resultado.transcricoes),
            "arquivos_mantidos_por_compartilhamento": bool(resultado.arquivos_compartilhados),
            "backup": resultado.backup.name,
            "avisos": len(resultado.avisos),
        },
    )
    return resultado
