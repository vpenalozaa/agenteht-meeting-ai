"""Correspondência de tarefas por similaridade de texto (determinística).

Ao reanalisar uma reunião, o modelo reescreve as tarefas ("Finalizar o script
de migração... e subir para homologação" vira "Finalizar e subir o script de
migração... para homologação"). Comparar o texto normalizado exato trata as
duas como tarefas diferentes; aqui, duas descrições são "a mesma tarefa"
quando a nota de similaridade passa de um limiar.

A nota (0 a 1) é a média de três medidas sobre as palavras significativas
(sem acentos, caixa, pontuação e stopwords em português):
- `difflib.SequenceMatcher` sobre as palavras em ordem (parecença do texto);
- Dice: palavras em comum sobre o total das duas (penaliza texto a mais);
- contenção: palavras em comum sobre a descrição menor (uma versão curta,
  "Verificar o timeout do gateway em produção", contida na longa).
Textos iguais depois da normalização valem 1.0 sempre.

É só biblioteca padrão e não é semântica: sinônimos sem palavras em comum
("Avisar" vs "Informar") não são reconhecidos.

Responsável: precisa ser o mesmo (sem acentos e caixa; dois "sem
responsável" são iguais). Se só um dos lados tem responsável, a
correspondência só vale com nota alta (`LIMIAR_SEM_RESPONSAVEL`).

Limiares: `LIMIAR_PADRAO`, ou a variável de ambiente
AGENTEHT_LIMIAR_SIMILARIDADE (número entre 0 e 1).
"""

import os
import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher

# Medido no banco real: as paráfrases ficaram entre 0,82 e 0,97; tarefas
# diferentes, abaixo de 0,64.
LIMIAR_PADRAO = 0.70
LIMIAR_SEM_RESPONSAVEL = 0.85
VAR_LIMIAR = "AGENTEHT_LIMIAR_SIMILARIDADE"

_STOPWORDS_TEXTO = """
a o as os um uma uns umas de do da dos das d em no na nos nas num numa
para pra pro por pelo pela pelos pelas com sem e ou que se ao aos sobre
ate antes depois entre como mais menos ja nao seu sua seus suas este esta
estes estas esse essa esses essas isso isto aquele aquela eu ele ela eles
elas voce voces nos lhe lhes me te ser estar ter vai vao vamos ir foi
"""
STOPWORDS = frozenset(_STOPWORDS_TEXTO.split())


def _sem_acentos(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto.casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def palavras(texto: str | None) -> list[str]:
    """Palavras normalizadas (sem acento, caixa e pontuação), em ordem."""
    return re.findall(r"[a-z0-9]+", _sem_acentos(texto or ""))


def palavras_significativas(texto: str | None) -> list[str]:
    return [p for p in palavras(texto) if p not in STOPWORDS]


def similaridade(a: str | None, b: str | None) -> float:
    """Nota de 0 a 1 entre duas descrições de tarefa."""
    todas_a, todas_b = palavras(a), palavras(b)
    if todas_a == todas_b:
        return 1.0 if todas_a else 0.0
    sig_a, sig_b = palavras_significativas(a), palavras_significativas(b)
    conj_a, conj_b = set(sig_a), set(sig_b)
    if not conj_a or not conj_b:
        return 0.0
    comuns = len(conj_a & conj_b)
    dice = 2 * comuns / (len(conj_a) + len(conj_b))
    contencao = comuns / min(len(conj_a), len(conj_b))
    sequencia = SequenceMatcher(None, " ".join(sig_a), " ".join(sig_b), autojunk=False).ratio()
    return (sequencia + dice + contencao) / 3


def limiar_configurado() -> float:
    """AGENTEHT_LIMIAR_SIMILARIDADE, se for um número entre 0 e 1; senão o padrão."""
    try:
        valor = float(os.getenv(VAR_LIMIAR, "").replace(",", "."))
    except ValueError:
        return LIMIAR_PADRAO
    return valor if 0 < valor <= 1 else LIMIAR_PADRAO


def _responsavel(nome: str | None) -> str:
    return " ".join(palavras(nome))


def limiar_do_par(
    responsavel_a: str | None, responsavel_b: str | None, limiar: float
) -> float | None:
    """Limiar exigido para o par, ou None se os responsáveis não combinam.

    Mesmo responsável (ou nenhum dos dois): `limiar`. Só um dos lados com
    responsável: o maior entre `limiar` e LIMIAR_SEM_RESPONSAVEL. Dois
    responsáveis diferentes: nunca.
    """
    a, b = _responsavel(responsavel_a), _responsavel(responsavel_b)
    if a == b:
        return limiar
    if not a or not b:
        return max(limiar, LIMIAR_SEM_RESPONSAVEL)
    return None


@dataclass(frozen=True)
class Par:
    nova: int  # índice na lista de novas
    existente: int  # índice na lista de existentes
    nota: float


def parear(
    novas: list[tuple[str | None, str | None]],
    existentes: list[tuple[str | None, str | None]],
    limiar: float | None = None,
) -> list[Par]:
    """Correspondência 1 para 1 entre (descrição, responsável) novas e existentes.

    Monta todos os pares que passam no limiar (com a regra do responsável) e
    escolhe do melhor para o pior, sem reaproveitar nenhum dos lados. Empates
    vão para a ordem das listas, então o resultado é sempre o mesmo.
    """
    limiar = limiar_configurado() if limiar is None else limiar
    candidatos = []
    for i, (desc_nova, resp_nova) in enumerate(novas):
        for j, (desc_existente, resp_existente) in enumerate(existentes):
            exigido = limiar_do_par(resp_existente, resp_nova, limiar)
            if exigido is None:
                continue
            nota = similaridade(desc_nova, desc_existente)
            if nota >= exigido:
                candidatos.append(Par(i, j, nota))
    candidatos.sort(key=lambda par: (-par.nota, par.nova, par.existente))
    usadas_novas, usadas_existentes, pares = set(), set(), []
    for par in candidatos:
        if par.nova in usadas_novas or par.existente in usadas_existentes:
            continue
        usadas_novas.add(par.nova)
        usadas_existentes.add(par.existente)
        pares.append(par)
    return sorted(pares, key=lambda par: par.nova)
