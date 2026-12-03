"""Nomes de arquivo seguros (ASCII) para onde o nome original não serve.

O nome que a pessoa deu ao arquivo ("reunião de vendas 🎉.mp3") continua
sendo o que aparece na tela, no histórico e no cache de transcrições. Só
viram ASCII os nomes que saem para fora:

- cabeçalhos HTTP (a Files API do Gemini mandava o nome no cabeçalho
  X-Goog-Upload-File-Name, que só aceita ASCII: UnicodeEncodeError);
- arquivos gerados que outros sistemas leem por nome (o HTML da ata em
  output/, que o n8n procura com um padrão de arquivo: `[`, `*` ou `?`
  num nome virariam curinga).

Sem dependências de outros módulos do projeto.
"""

import re
import unicodedata

NOME_PADRAO = "reuniao"
LIMITE = 80


def nome_seguro(texto: str, padrao: str = NOME_PADRAO, limite: int = LIMITE) -> str:
    """"reunião de vendas 🎉" → "reuniao_de_vendas": sem acentos (ç → c), sem
    emojis, espaços viram "_", só letras, números, ".", "_" e "-"."""
    sem_acentos = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode("ascii")
    seguro = re.sub(r"\s+", "_", sem_acentos.strip())
    seguro = re.sub(r"[^A-Za-z0-9._-]", "", seguro)
    seguro = re.sub(r"_{2,}", "_", seguro).strip("._-")
    return seguro[:limite].rstrip("._-") or padrao
