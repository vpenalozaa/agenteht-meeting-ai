"""Guardrails do agente: validações baratas na entrada e na saída, sem IA.

- Entrada: o texto parece uma transcrição de reunião? (tamanho + falas)
- Saída: cada responsável de tarefa aparece mesmo na transcrição? Se não,
  o campo vira null (com aviso no console) em vez de descartar a ata. O
  mesmo vale para `prazo_data`: data fora do formato ISO, inexistente,
  anterior à reunião ou sem base no texto vira null.

Com a anonimização ligada (anonimizacao.py), o modelo recebe o texto com
marcadores; a entrada é validada sobre a transcrição original e a saída tem
os valores reais restaurados ANTES das correções acima.

As verificações ficam em funções puras (`verificar_transcricao`,
`responsaveis_ausentes`, `corrigir_responsaveis`, `corrigir_prazos`) e os
guardrails do SDK só
as adaptam, o que mantém tudo testável sem chamar a API.
"""

import re
import sys
from dataclasses import dataclass, field
from datetime import date

from agents import (
    Agent,
    GuardrailFunctionOutput,
    RunContextWrapper,
    TResponseInputItem,
    input_guardrail,
    output_guardrail,
)

from models import Ata, Tarefa
from database import normalizar
from datas import data_iso, interpretar_data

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
    `data_reuniao` é a data informada por quem rodou a análise (--data), se
    houver; é a referência para calcular e validar os prazos.
    `anonimizador` (anonimizacao.Anonimizador) existe só com a anonimização
    ligada: o modelo recebe `transcricao_anonimizada`, e o mapeamento para os
    valores reais fica só nele, na memória.
    """

    transcricao: str
    consultas_historico: dict[str, str] = field(default_factory=dict)
    data_reuniao: date | None = None
    anonimizador: object | None = field(default=None, repr=False)
    transcricao_anonimizada: str | None = field(default=None, repr=False)

    @property
    def texto_para_o_modelo(self) -> str:
        """O que sai da máquina: o texto anonimizado, se houver, ou o original."""
        if self.anonimizador is not None and self.transcricao_anonimizada is not None:
            return self.transcricao_anonimizada
        return self.transcricao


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


def data_de_referencia(ata: Ata, informada: date | None = None) -> date | None:
    """Data da reunião usada para os prazos: a informada ou a escrita na ata."""
    return informada or interpretar_data(ata.data_reuniao)


def _motivo_prazo_invalido(tarefa: Tarefa, referencia: date | None) -> str | None:
    """Por que `prazo_data` não pode ser mantido, ou None se está correto."""
    data = data_iso(tarefa.prazo_data)
    if data is None:
        return "não é uma data válida no formato AAAA-MM-DD"
    if not (tarefa.prazo or "").strip():
        return "a tarefa não tem prazo citado na reunião"
    if referencia is None:
        # Sem a data da reunião, só uma data completa escrita no próprio
        # prazo é confiável; qualquer cálculo relativo seria suposição.
        if interpretar_data(tarefa.prazo) != data:
            return "a data da reunião é desconhecida e o prazo não traz a data completa"
        return None
    if data < referencia:
        return "é anterior à data da reunião"
    return None


def corrigir_prazos(ata: Ata, data_reuniao: date | None = None) -> list[str]:
    """Define como null os `prazo_data` inválidos, na própria ata.

    Devolve uma descrição de cada data removida (lista vazia se nada mudou).
    """
    referencia = data_de_referencia(ata, data_reuniao)
    removidos = []
    for tarefa in ata.tarefas:
        if tarefa.prazo_data is None:
            continue
        motivo = _motivo_prazo_invalido(tarefa, referencia)
        if motivo:
            removidos.append(f"'{tarefa.prazo_data}' ({tarefa.tarefa}): {motivo}")
            tarefa.prazo_data = None
    return removidos


def mensagem_prazos_invalidos(removidos: list[str]) -> str:
    """Aviso de console para os prazos anulados."""
    linhas = "\n".join(f"   • {item}" for item in removidos)
    return f"⚠️  Prazo(s) em data descartado(s) — campo definido como null:\n{linhas}"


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
    """Bloqueia, antes de qualquer chamada ao modelo, textos que não são reunião.

    Com a anonimização ligada, valida a transcrição original: no texto
    enviado, "Ana: fala" virou "[PESSOA_1]: fala", que não tem cara de fala.
    """
    if ctx.context.anonimizador is not None:
        texto = ctx.context.transcricao
    else:
        texto = _texto_da_entrada(entrada)
    motivo = verificar_transcricao(texto)
    return GuardrailFunctionOutput(output_info=motivo, tripwire_triggered=motivo is not None)


@output_guardrail(name="responsaveis_na_transcricao")
def validar_saida(
    ctx: RunContextWrapper[ContextoAnalise],
    agent: Agent[ContextoAnalise],
    ata: Ata,
) -> GuardrailFunctionOutput:
    """Restaura os dados anonimizados e anula responsáveis ausentes da
    transcrição e `prazo_data` inválidos.

    Com a anonimização ligada, primeiro troca os marcadores pelos valores
    reais em todos os campos da ata; marcador desconhecido fica como está,
    com aviso (sem valor nenhum). Nunca reprova a execução: um nome ou data
    inventados são corrigidos para null, com aviso no console, e a ata segue
    (e é salva) normalmente. Tudo é feito no próprio objeto `ata`, que é o
    `final_output` da execução. `output_info` traz os responsáveis removidos.
    """
    anonimizador = ctx.context.anonimizador
    if anonimizador is not None:
        desconhecidos = anonimizador.restaurar_modelo(ata)
        if desconhecidos:
            print(
                f"⚠️  O modelo devolveu {len(desconhecidos)} marcador(es) sem correspondência "
                f"({', '.join(sorted(desconhecidos))}); o texto foi mantido como veio.",
                file=sys.stderr,
                flush=True,
            )
    removidos = corrigir_responsaveis(ata, ctx.context.transcricao)
    if removidos:
        print(mensagem_responsaveis_ausentes(removidos), file=sys.stderr, flush=True)
    prazos_removidos = corrigir_prazos(ata, ctx.context.data_reuniao)
    if prazos_removidos:
        print(mensagem_prazos_invalidos(prazos_removidos), file=sys.stderr, flush=True)
    return GuardrailFunctionOutput(output_info=removidos, tripwire_triggered=False)
