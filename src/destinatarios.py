"""Destinatários da ata: validação central dos e-mails digitados por reunião.

Usada pela CLI (`--para`), pela interface (campo "Enviar a ata para") e pela
edição dos destinatários de um rascunho. Regras:

- separação por vírgula, ponto e vírgula ou quebra de linha (espaços em volta
  são ignorados; entradas vazias também);
- cada e-mail em minúsculas e com formato válido (usuario@dominio.tld);
- duplicatas removidas, mantendo a ordem da primeira aparição;
- no máximo MAX_DESTINATARIOS por ata;
- qualquer entrada inválida rejeita a lista inteira, com mensagem clara
  (nada é gravado pela metade).

Mensagens de erro mostram os e-mails inválidos mascarados (como no resto do
projeto), para que nunca vão completos para a tela, o log ou a auditoria.
"""

import re
from dataclasses import dataclass, field

from auditoria import mascarar_email

MAX_DESTINATARIOS = 20
_SEPARADORES = re.compile(r"[,;\r\n]+")
# Prático, não o RFC inteiro: usuário com letras, números e . _ % + -
# (sem ponto no início, no fim ou repetido) e domínio com pelo menos um ponto.
_EMAIL = re.compile(
    r"^(?!\.)(?!.*\.\.)[a-z0-9._%+\-]{1,64}(?<!\.)"
    r"@(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$"
)


class DestinatariosError(ValueError):
    """Lista de destinatários inválida, com mensagem pronta (e-mails mascarados)."""


def email_valido(email: str) -> bool:
    return bool(_EMAIL.match(email.strip().casefold()))


def _mascarar(texto: str) -> str:
    """Mascara a entrada inválida: "fulano@x" → "f***"; sem @ só a 1ª letra."""
    if "@" in texto:
        mascarado = mascarar_email(texto)
        if mascarado != texto:
            return mascarado
    return f"{texto[:1]}***" if texto else "***"


@dataclass(frozen=True)
class Leitura:
    """Resultado da leitura de um texto: o que é válido, inválido e repetido."""

    validos: list[str] = field(default_factory=list)
    invalidos: list[str] = field(default_factory=list, repr=False)
    duplicados: int = 0

    @property
    def excede_limite(self) -> bool:
        return len(self.validos) > MAX_DESTINATARIOS

    @property
    def ok(self) -> bool:
        return not self.invalidos and not self.excede_limite

    def erro(self) -> str | None:
        """Mensagem clara do problema (None quando a lista é válida)."""
        if self.invalidos:
            exemplos = ", ".join(_mascarar(i) for i in self.invalidos[:5])
            resto = f" e mais {len(self.invalidos) - 5}" if len(self.invalidos) > 5 else ""
            return (
                f"{len(self.invalidos)} e-mail(s) inválido(s): {exemplos}{resto}. "
                "Use o formato nome@empresa.com, separando por vírgula, ponto e vírgula "
                "ou quebra de linha."
            )
        if self.excede_limite:
            return (
                f"São {len(self.validos)} destinatários; o limite é {MAX_DESTINATARIOS} por ata."
            )
        return None


def _itens(entrada) -> list[str]:
    if entrada is None:
        return []
    if isinstance(entrada, str):
        partes = _SEPARADORES.split(entrada)
    else:
        partes = [p for item in entrada for p in _SEPARADORES.split(str(item or ""))]
    return [p.strip() for p in partes if p and p.strip()]


def ler(entrada: str | list[str] | tuple[str, ...] | None) -> Leitura:
    """Lê o texto (ou lista) sem levantar erro: para mostrar a contagem na tela."""
    validos, invalidos, vistos, duplicados = [], [], set(), 0
    for item in _itens(entrada):
        email = item.casefold()
        if not email_valido(email):
            invalidos.append(item)
        elif email in vistos:
            duplicados += 1
        else:
            vistos.add(email)
            validos.append(email)
    return Leitura(validos, invalidos, duplicados)


def validar(entrada: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """A lista normalizada (minúsculas, sem duplicatas) ou DestinatariosError."""
    leitura = ler(entrada)
    if (mensagem := leitura.erro()) is not None:
        raise DestinatariosError(mensagem)
    return leitura.validos


def mascarar_lista(emails) -> list[str]:
    return [mascarar_email(e) for e in emails]
