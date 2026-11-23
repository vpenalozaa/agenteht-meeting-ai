"""Anonimização da transcrição antes do envio ao provedor de IA.

Com AGENTEHT_ANONIMIZAR=1 (ou --anonimizar), os dados pessoais da
transcrição viram marcadores numerados antes de o texto sair da máquina:

    e-mail → [EMAIL_1]       telefone → [TELEFONE_1]    CPF → [CPF_1]
    CNPJ   → [CNPJ_1]        participante → [PESSOA_1]  termo da lista → [TERMO_1]

Os marcadores são estáveis dentro da mesma execução: o mesmo valor sempre
vira o mesmo marcador. O agente analisa o texto mascarado, e a ata que volta
tem os valores reais restaurados em todos os campos antes dos guardrails de
saída e da gravação.

Regras de detecção (por regras, não por IA; não são perfeitas):
- CPF e CNPJ só contam com os dígitos verificadores válidos, para números
  quaisquer não virarem CPF;
- telefone brasileiro com ou sem +55/DDD, com 8 ou 9 dígitos no número;
  sequências que parecem um intervalo de anos ("2025-2026") ficam de fora;
- pessoas: os participantes do formato "Nome: fala" (o mesmo parser do
  guardrail de entrada). O nome completo e o primeiro nome viram o mesmo
  marcador, sem diferenciar acento e caixa e só em palavra inteira ("Ana"
  não casa dentro de "Banana"). Se dois participantes têm o mesmo primeiro
  nome, esse primeiro nome ganha um marcador próprio;
- termos: lista opcional em config/termos_sensiveis.txt (um por linha; linhas
  vazias e começadas por # são ignoradas), por exemplo nomes de clientes.

Privacidade do mapeamento: a tabela marcador ↔ valor real vive só neste
objeto, na memória da execução. Ela nunca é gravada em disco, banco, log ou
auditoria, e o `repr` do objeto não mostra valores.
"""

import os
import re
from collections import Counter
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel

from database import normalizar
from guardrails import PARTICULAS_NOME, _FALA, _parece_falante

_RAIZ = Path(__file__).resolve().parent.parent
ARQUIVO_TERMOS = _RAIZ / "config" / "termos_sensiveis.txt"

VAR_ANONIMIZAR = "AGENTEHT_ANONIMIZAR"
_VALORES_LIGADO = {"1", "true", "sim", "s", "yes", "on"}

EMAIL, TELEFONE, CPF, CNPJ, TERMO, PESSOA = "EMAIL", "TELEFONE", "CPF", "CNPJ", "TERMO", "PESSOA"
TIPOS = (EMAIL, TELEFONE, CPF, CNPJ, TERMO, PESSOA)
_NOMES_TIPO = {
    EMAIL: ("e-mail", "e-mails"),
    TELEFONE: ("telefone", "telefones"),
    CPF: ("CPF", "CPFs"),
    CNPJ: ("CNPJ", "CNPJs"),
    TERMO: ("termo sensível", "termos sensíveis"),
    PESSOA: ("menção a pessoa", "menções a pessoas"),
}

MARCADOR = re.compile(rf"\[({'|'.join(TIPOS)})_(\d+)\]")

_RE_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
_RE_CNPJ = re.compile(r"(?<![\d./-])\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}(?![\d/-]|[.,]\d)")
_RE_CPF = re.compile(r"(?<![\d./-])\d{3}\.?\d{3}\.?\d{3}-?\d{2}(?![\d/-]|[.,]\d)")
_RE_TELEFONE = re.compile(
    r"(?<![\d/.-])"
    r"(?:\+?55[\s.-]?)?"
    r"(?:\(?\d{2}\)?[\s.-]?)?"
    r"(?:9[\s.-]?)?"
    r"\d{4}[\s.-]?\d{4}"
    r"(?![\d/-]|[.,]\d)"
)

_VARIANTES = {
    "a": "aáàâãä", "e": "eéèêë", "i": "iíìîï", "o": "oóòôõö",
    "u": "uúùûü", "c": "cç", "n": "nñ",
}


def _carregar_env() -> None:
    """Lê o .env da raiz do projeto (sem sobrescrever o ambiente). Os testes trocam."""
    load_dotenv(_RAIZ / ".env")


def anonimizacao_ligada() -> bool:
    """AGENTEHT_ANONIMIZAR do .env (padrão 0: desligada)."""
    _carregar_env()
    return os.getenv(VAR_ANONIMIZAR, "").strip().casefold() in _VALORES_LIGADO


def carregar_termos(caminho: Path | None = None) -> list[str]:
    """Termos de config/termos_sensiveis.txt; arquivo ausente = lista vazia."""
    caminho = caminho or ARQUIVO_TERMOS
    try:
        linhas = caminho.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    return [t.strip() for t in linhas if t.strip() and not t.strip().startswith("#")]


# ── Validação de documentos ───────────────────────────────────────────────


def _digitos(texto: str) -> str:
    return re.sub(r"\D", "", texto)


def cpf_valido(texto: str) -> bool:
    numeros = _digitos(texto)
    if len(numeros) != 11 or len(set(numeros)) == 1:
        return False
    for tamanho in (9, 10):
        soma = sum(int(d) * peso for d, peso in zip(numeros[:tamanho], range(tamanho + 1, 1, -1)))
        digito = (soma * 10) % 11 % 10
        if digito != int(numeros[tamanho]):
            return False
    return True


def cnpj_valido(texto: str) -> bool:
    numeros = _digitos(texto)
    if len(numeros) != 14 or len(set(numeros)) == 1:
        return False
    pesos = [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    for tamanho in (12, 13):
        soma = sum(int(d) * p for d, p in zip(numeros[:tamanho], pesos[13 - tamanho:]))
        resto = soma % 11
        digito = 0 if resto < 2 else 11 - resto
        if digito != int(numeros[tamanho]):
            return False
    return True


def _parece_telefone(texto: str) -> bool:
    """Descarta o que o regex pega mas não é telefone (ex.: "2025-2026")."""
    numeros = _digitos(texto)
    if len(numeros) not in (8, 9, 10, 11, 12, 13):
        return False
    if len(numeros) == 8:
        metades = (int(numeros[:4]), int(numeros[4:]))
        if all(1900 <= m <= 2099 for m in metades):
            return False  # intervalo de anos
    return True


def _chave_telefone(texto: str) -> str:
    numeros = _digitos(texto)
    if numeros.startswith("55") and len(numeros) in (12, 13):
        numeros = numeros[2:]
    return numeros


# ── Nomes ─────────────────────────────────────────────────────────────────


def _sem_espacos_extras(texto: str) -> str:
    return " ".join(texto.split())


def _chave_nome(texto: str) -> str:
    return _sem_espacos_extras(normalizar(texto))


def _padrao_flexivel(texto: str) -> str:
    """Regex do texto que aceita qualquer acento e espaços variáveis."""
    partes = []
    for caractere in _chave_nome(texto):
        if caractere.isspace():
            partes.append(r"\s+")
        elif caractere in _VARIANTES:
            partes.append(f"[{_VARIANTES[caractere]}]")
        else:
            partes.append(re.escape(caractere))
    return "".join(partes)


def participantes(transcricao: str) -> list[str]:
    """Falantes do formato "Nome: fala", na ordem em que aparecem, sem repetir."""
    vistos: dict[str, str] = {}
    for achado in _FALA.finditer(transcricao):
        nome = _sem_espacos_extras(achado.group("nome"))
        if _parece_falante(nome):
            vistos.setdefault(_chave_nome(nome), nome)
    return list(vistos.values())


def _primeiro_nome(nome: str) -> str | None:
    palavras = nome.split()
    if len(palavras) < 2:
        return None
    primeiro = palavras[0]
    if len(primeiro) <= 2 or primeiro.casefold() in PARTICULAS_NOME:
        return None
    return primeiro


# ── Anonimizador ──────────────────────────────────────────────────────────


class Anonimizador:
    """Troca dados pessoais por marcadores e desfaz a troca, na memória.

    Uma instância por execução. Nada aqui é gravado: o mapeamento existe só
    enquanto o objeto existe.
    """

    def __init__(self, pessoas=(), termos=()):
        self._valores: dict[str, str] = {}  # marcador → valor real
        self._marcadores: dict[tuple[str, str], str] = {}  # (tipo, chave) → marcador
        self._numeros: Counter = Counter()
        self._nomes: dict[str, str] = {}  # chave do nome → marcador (PESSOA ou TERMO)
        self._padrao_nomes: re.Pattern | None = None
        self.ocorrencias: Counter = Counter()  # substituições na transcrição
        self.ocorrencias_historico: Counter = Counter()  # nos resultados do histórico
        self.consultas_historico = 0
        self.desconhecidos: set[str] = set()  # marcadores devolvidos sem correspondência
        for termo in termos:
            self.registrar_termo(termo)
        self.registrar_pessoas(pessoas)

    def __repr__(self) -> str:  # nunca mostra valores
        return f"<Anonimizador: {len(self._valores)} marcador(es)>"

    __str__ = __repr__

    @classmethod
    def para_transcricao(cls, transcricao: str, termos=()) -> "Anonimizador":
        return cls(pessoas=participantes(transcricao), termos=termos)

    # ── Registro ──

    def _marcador(self, tipo: str, chave: str, valor: str) -> str:
        existente = self._marcadores.get((tipo, chave))
        if existente:
            return existente
        self._numeros[tipo] += 1
        marcador = f"[{tipo}_{self._numeros[tipo]}]"
        self._marcadores[(tipo, chave)] = marcador
        self._valores[marcador] = valor
        return marcador

    def _registrar_nome(self, tipo: str, valor: str, marcador: str | None = None) -> str | None:
        chave = _chave_nome(valor)
        if not chave or len(chave) < 2:
            return None
        if chave in self._nomes:
            return self._nomes[chave]
        marcador = marcador or self._marcador(tipo, chave, _sem_espacos_extras(valor))
        self._nomes[chave] = marcador
        self._padrao_nomes = None  # recompila na próxima anonimização
        return marcador

    def registrar_termo(self, termo: str) -> None:
        self._registrar_nome(TERMO, termo)

    def registrar_pessoas(self, nomes) -> None:
        """Nome completo → marcador; o primeiro nome usa o mesmo marcador,
        a menos que seja ambíguo (dois nomes completos com o mesmo primeiro nome)."""
        nomes = [_sem_espacos_extras(n) for n in nomes if n and n.strip()]
        for nome in nomes:
            self._registrar_nome(PESSOA, nome)
        primeiros = Counter(
            _chave_nome(p) for nome in self._valores_de(PESSOA) if (p := _primeiro_nome(nome))
        )
        for nome in nomes:
            primeiro = _primeiro_nome(nome)
            if not primeiro or _chave_nome(primeiro) in self._nomes:
                continue
            if primeiros[_chave_nome(primeiro)] == 1:
                self._registrar_nome(PESSOA, primeiro, self._nomes[_chave_nome(nome)])
            else:
                self._registrar_nome(PESSOA, primeiro)

    def _valores_de(self, tipo: str) -> list[str]:
        return [v for m, v in self._valores.items() if m.startswith(f"[{tipo}_")]

    # ── Anonimizar ──

    def _padrao(self) -> re.Pattern | None:
        if self._padrao_nomes is None and self._nomes:
            alternativas = sorted(self._nomes, key=len, reverse=True)
            self._padrao_nomes = re.compile(
                r"(?<!\w)(?:" + "|".join(_padrao_flexivel(a) for a in alternativas) + r")(?!\w)",
                re.IGNORECASE,
            )
        return self._padrao_nomes

    def anonimizar(self, texto: str, historico: bool = False) -> str:
        """Texto com os dados pessoais trocados por marcadores.

        `historico=True` conta as substituições à parte (resultados da busca
        em reuniões anteriores, não a transcrição).
        """
        contagem = self.ocorrencias_historico if historico else self.ocorrencias

        def trocar(tipo, chave_de, valido=None):
            def substituir(achado: re.Match) -> str:
                valor = achado.group(0)
                if valido is not None and not valido(valor):
                    return valor
                contagem[tipo] += 1
                return self._marcador(tipo, chave_de(valor), valor)
            return substituir

        texto = _RE_EMAIL.sub(trocar(EMAIL, str.casefold), texto)
        texto = _RE_CNPJ.sub(trocar(CNPJ, _digitos, cnpj_valido), texto)
        texto = _RE_CPF.sub(trocar(CPF, _digitos, cpf_valido), texto)
        texto = _RE_TELEFONE.sub(trocar(TELEFONE, _chave_telefone, _parece_telefone), texto)

        padrao = self._padrao()
        if padrao is not None:
            def substituir_nome(achado: re.Match) -> str:
                marcador = self._nomes[_chave_nome(achado.group(0))]
                contagem[PESSOA if marcador.startswith(f"[{PESSOA}_") else TERMO] += 1
                return marcador
            texto = padrao.sub(substituir_nome, texto)
        return texto

    # ── Restaurar ──

    def restaurar(self, texto: str) -> str:
        """Troca os marcadores conhecidos pelos valores reais. Marcador sem
        correspondência fica como está e entra em `desconhecidos`."""
        def substituir(achado: re.Match) -> str:
            marcador = achado.group(0)
            valor = self._valores.get(marcador)
            if valor is None:
                self.desconhecidos.add(marcador)
                return marcador
            return valor
        return MARCADOR.sub(substituir, texto)

    def restaurar_modelo(self, modelo: BaseModel) -> set[str]:
        """Restaura, no próprio objeto, todos os campos de texto (inclusive em
        listas e objetos aninhados). Devolve os marcadores desconhecidos novos."""
        antes = set(self.desconhecidos)
        self._restaurar_em(modelo)
        return self.desconhecidos - antes

    def _restaurar_em(self, modelo: BaseModel) -> None:
        for nome in type(modelo).model_fields:
            setattr(modelo, nome, self._restaurar_valor(getattr(modelo, nome)))

    def _restaurar_valor(self, valor):
        if isinstance(valor, str):
            return self.restaurar(valor)
        if isinstance(valor, BaseModel):
            self._restaurar_em(valor)
            return valor
        if isinstance(valor, list):
            return [self._restaurar_valor(item) for item in valor]
        return valor

    # ── Resumo (só contagens) ──

    def total_mascarado(self) -> int:
        return sum(self.ocorrencias.values())

    def descrever_contagem(self) -> str:
        """Ex.: "12 dados mascarados: 2 e-mails, 1 telefone, 9 menções a pessoas"."""
        total = self.total_mascarado()
        if total == 0:
            return "nenhum dado pessoal detectado na transcrição"
        partes = [
            f"{n} {_NOMES_TIPO[tipo][0 if n == 1 else 1]}"
            for tipo in TIPOS
            if (n := self.ocorrencias[tipo])
        ]
        rotulo = "dado mascarado" if total == 1 else "dados mascarados"
        return f"{total} {rotulo}: {', '.join(partes)}"

    def resumo_para_auditoria(self) -> dict:
        """Só contagens: nada de valores nem de marcadores com valor."""
        return {
            "ocorrencias": {t.casefold(): self.ocorrencias[t] for t in TIPOS if self.ocorrencias[t]},
            "valores_distintos": {
                t.casefold(): n for t in TIPOS if (n := self._numeros[t])
            },
            "consultas_historico": self.consultas_historico,
            "ocorrencias_historico": sum(self.ocorrencias_historico.values()),
            "marcadores_desconhecidos": len(self.desconhecidos),
        }
