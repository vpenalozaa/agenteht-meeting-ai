"""Leitura e formatação de datas da ata, sem dependências do resto do projeto.

- `data_iso`: aceita só o formato ISO estrito "AAAA-MM-DD" (o de `prazo_data`).
- `interpretar_data`: lê a data da reunião na forma em que aparece no texto
  ("16/09/2026", "16/09/26", "2026-09-16", "16 de setembro de 2026"). Sem
  ano, não há data completa e o resultado é None — nunca se supõe o ano.
"""

import re
import unicodedata
from datetime import date

_ISO = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_DMA = re.compile(r"(?<!\d)(\d{1,2})[/.-](\d{1,2})[/.-](\d{4}|\d{2})(?!\d)")
_ISO_NO_TEXTO = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_POR_EXTENSO = re.compile(r"(?<!\d)(\d{1,2})\s+de\s+([a-z]+)\s+de\s+(\d{4})(?!\d)")

MESES = {
    "janeiro": 1, "fevereiro": 2, "marco": 3, "abril": 4, "maio": 5, "junho": 6,
    "julho": 7, "agosto": 8, "setembro": 9, "outubro": 10, "novembro": 11,
    "dezembro": 12,
}
DIAS_DA_SEMANA = (
    "segunda-feira", "terça-feira", "quarta-feira", "quinta-feira",
    "sexta-feira", "sábado", "domingo",
)


def _sem_acentos(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto.casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def _criar(ano: int, mes: int, dia: int) -> date | None:
    try:
        return date(ano, mes, dia)
    except ValueError:  # 31/02, mês 13...
        return None


def data_iso(valor: str | None) -> date | None:
    """A data de um texto "AAAA-MM-DD" exato, ou None se não for uma data válida."""
    if not valor:
        return None
    achado = _ISO.fullmatch(valor.strip())
    if not achado:
        return None
    return _criar(*(int(parte) for parte in achado.groups()))


def interpretar_data(texto: str | None) -> date | None:
    """A primeira data completa (com dia, mês e ano) encontrada no texto."""
    if not texto:
        return None
    texto = _sem_acentos(texto)
    if achado := _ISO_NO_TEXTO.search(texto):
        return _criar(*(int(parte) for parte in achado.groups()))
    if achado := _DMA.search(texto):
        dia, mes, ano = (int(parte) for parte in achado.groups())
        if ano < 100:
            ano += 2000
        return _criar(ano, mes, dia)
    if achado := _POR_EXTENSO.search(texto):
        mes = MESES.get(achado.group(2))
        if mes:
            return _criar(int(achado.group(3)), mes, int(achado.group(1)))
    return None


def formatar_br(data: date) -> str:
    """DD/MM/AAAA."""
    return data.strftime("%d/%m/%Y")


def descrever_data(data: date) -> str:
    """Data com o dia da semana, para o modelo calcular "sexta", "amanhã" etc."""
    return f"{data.isoformat()} ({DIAS_DA_SEMANA[data.weekday()]}, {formatar_br(data)})"
