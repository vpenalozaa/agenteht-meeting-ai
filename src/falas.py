"""Reconhecimento de falas ("Nome: texto"), sem IA e sem o SDK de agentes.

Fica fora de guardrails.py para a anonimização (e, com ela, a demo pública)
funcionar sem o pacote openai-agents instalado.
"""

import re

from database import normalizar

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
