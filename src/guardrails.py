"""Guardrails do agente: validações baratas na entrada e na saída, sem IA.

- Entrada: o texto parece uma transcrição de reunião? (tamanho + falas)
- Saída: cada responsável de tarefa aparece mesmo na transcrição? Se não,
  o campo vira null (com aviso no console) em vez de descartar a ata.

As verificações ficam em funções puras (`verificar_transcricao`,
`responsaveis_ausentes`, `corrigir_responsaveis`) e os guardrails do SDK só
as adaptam, o que mantém tudo testável sem chamar a API.
"""

import re
import sys
from dataclasses import dataclass, field

from agents import (
    Agent,
    GuardrailFunctionOutput,
    RunContextWrapper,
    TResponseInputItem,
    input_guardrail,
    output_guardrail,
)

from models import Ata
from database import normalizar

MIN_CARACTERES = 100
MIN_FALAS = 3
MIN_FALANTES = 2

MENSAGEM_ENTRADA_INVALIDA = "O texto enviado não parece ser uma transcrição de reunião."

# Uma fala: início de linha, horário opcional ("[00:12]", "10:05 -"), um nome
# de até 8 palavras (o Teams usa o nome completo da conta, como "Maria Eduarda
# de Souza Lima" ou "Ana Clara D'Ávila"), papel opcional entre parênteses e
# ":" seguido de texto.
_FALA = re.compile(
    r"^\s*(?:\[?\d{1,2}:\d{2}(?::\d{2})?\]?\s*[-–]?\s*)?"
    r"(?P<nome>[^\W\d_][\w.'’-]*(?:\s+[\w.'’-]+){0,7})"
    r"\s*(?:\([^)]{1,40}\))?\s*:\s*\S",
    re.MULTILINE,
)
# Até aqui, qualquer palavra serve de nome; acima disso, só nome com cara de
# nome (veja `_parece_falante`).
MAX_PALAVRAS_NOME_LIVRE = 4

# Rótulos de cabeçalho que também têm o formato "Palavra: texto".
_ROTULOS_CABECALHO = {
    "data", "hora", "horario", "local", "participantes", "presentes",
    "ausentes", "pauta", "assunto", "tema", "titulo", "reuniao", "obs",
    "observacao", "observacoes",
}

# Partículas de nomes que aparecem em qualquer texto e não identificam ninguém.
PARTICULAS_NOME = {"de", "da", "do", "das", "dos", "e", "di", "du", "del", "van", "von"}


@dataclass
class ContextoAnalise:
    """Contexto da execução, compartilhado entre os modelos tentados.

    `transcricao` é o texto original, para o guardrail de saída.
    `consultas_historico` guarda termo → resultado de cada busca já feita,
    para um modelo de fallback não repetir as consultas do anterior.
    """

    transcricao: str
    consultas_historico: dict[str, str] = field(default_factory=dict)


def _parece_falante(nome: str) -> bool:
    """Descarta rótulos de cabeçalho e frases longas terminadas em ":".

    Um nome com mais de 4 palavras só conta se cada palavra começar com
    maiúscula ou for partícula: "Maria Eduarda de Souza Lima" é falante,
    "A pauta de hoje é esta" não.
    """
    if normalizar(nome) in _ROTULOS_CABECALHO:
        return False
    palavras = nome.split()
    return len(palavras) <= MAX_PALAVRAS_NOME_LIVRE or all(
        p[0].isupper() or p.casefold() in PARTICULAS_NOME for p in palavras
    )


def verificar_transcricao(texto: str) -> str | None:
    """Devolve o motivo da reprovação, ou None se parece uma transcrição."""
    texto = texto.strip()
    if not texto:
        return "o texto está vazio."
    if len(texto) < MIN_CARACTERES:
        return f"o texto tem {len(texto)} caracteres; o mínimo é {MIN_CARACTERES}."

    falantes = [
        normalizar(m.group("nome"))
        for m in _FALA.finditer(texto)
        if _parece_falante(m.group("nome"))
    ]
    if len(falantes) < MIN_FALAS or len(set(falantes)) < MIN_FALANTES:
        return (
            "não foram encontradas falas atribuídas a participantes "
            f"(esperado: ao menos {MIN_FALAS} falas no formato \"Nome: fala\", "
            f"de {MIN_FALANTES} ou mais pessoas)."
        )
    return None


def _nome_aparece(nome: str, texto_normalizado: str) -> bool:
    """True se ao menos uma palavra do nome aparece como palavra inteira.

    "Júlia Santos" casa com uma transcrição que só diz "Júlia"; "Ana" não
    casa dentro de "Mariana"; "da" em "Maria da Silva" não conta sozinho.
    """
    palavras = [
        p for p in re.findall(r"\w+", normalizar(nome))
        if p not in PARTICULAS_NOME and len(p) > 1
    ]
    return any(
        re.search(rf"(?<!\w){re.escape(p)}(?!\w)", texto_normalizado) for p in palavras
    )


def responsaveis_ausentes(ata: Ata, transcricao: str) -> list[str]:
    """Responsáveis de tarefas que não aparecem no texto (ignora caixa/acentos)."""
    texto = normalizar(transcricao)
    ausentes = []
    for tarefa in ata.tarefas:
        nome = (tarefa.responsavel or "").strip()
        if nome and nome not in ausentes and not _nome_aparece(nome, texto):
            ausentes.append(nome)
    return ausentes


def _listar(nomes: list[str]) -> str:
    citados = [f"'{n}'" for n in nomes]
    return citados[0] if len(citados) == 1 else f"{', '.join(citados[:-1])} e {citados[-1]}"


def mensagem_responsaveis_ausentes(nomes: list[str]) -> str:
    """Aviso de console, no singular ou no plural."""
    if len(nomes) == 1:
        return (
            f"⚠️  Responsável {_listar(nomes)} não encontrado na transcrição "
            "— campo definido como null"
        )
    return (
        f"⚠️  Responsáveis {_listar(nomes)} não encontrados na transcrição "
        "— campos definidos como null"
    )


def corrigir_responsaveis(ata: Ata, transcricao: str) -> list[str]:
    """Define como null os responsáveis ausentes da transcrição, na própria ata.

    Devolve os nomes removidos (lista vazia se nada mudou).
    """
    ausentes = responsaveis_ausentes(ata, transcricao)
    for tarefa in ata.tarefas:
        if tarefa.responsavel and tarefa.responsavel.strip() in ausentes:
            tarefa.responsavel = None
    return ausentes


def _texto_da_entrada(entrada: str | list[TResponseInputItem]) -> str:
    if isinstance(entrada, str):
        return entrada
    partes = []
    for item in entrada:
        conteudo = item.get("content") if isinstance(item, dict) else None
        if isinstance(conteudo, str):
            partes.append(conteudo)
    return "\n".join(partes)


@input_guardrail(name="transcricao_de_reuniao", run_in_parallel=False)
def validar_entrada(
    ctx: RunContextWrapper[ContextoAnalise],
    agent: Agent[ContextoAnalise],
    entrada: str | list[TResponseInputItem],
) -> GuardrailFunctionOutput:
    """Bloqueia, antes de qualquer chamada ao modelo, textos que não são reunião."""
    motivo = verificar_transcricao(_texto_da_entrada(entrada))
    return GuardrailFunctionOutput(output_info=motivo, tripwire_triggered=motivo is not None)


@output_guardrail(name="responsaveis_na_transcricao")
def validar_saida(
    ctx: RunContextWrapper[ContextoAnalise],
    agent: Agent[ContextoAnalise],
    ata: Ata,
) -> GuardrailFunctionOutput:
    """Anula responsáveis que não aparecem na transcrição original.

    Nunca reprova a execução: um nome inventado é corrigido para null, com
    aviso no console, e a ata segue (e é salva) normalmente. A correção é
    feita no próprio objeto `ata`, que é o `final_output` da execução.
    """
    removidos = corrigir_responsaveis(ata, ctx.context.transcricao)
    if removidos:
        print(mensagem_responsaveis_ausentes(removidos), file=sys.stderr, flush=True)
    return GuardrailFunctionOutput(output_info=removidos, tripwire_triggered=False)
