"""Identidade visual da interface: paletas, CSS global e componentes HTML.

Tudo aqui é apresentação. Os componentes são funções puras que devolvem HTML
estático (sem script), prontos para `mostrar()`. Regra de segurança: TODO
texto que vem de dados (descrições, nomes, motivos, mensagens, ids, URLs)
passa por `esc()` (html.escape com aspas) antes de entrar no HTML; classes
CSS só vêm de listas fixas do código; links só aceitam http(s).

As cores de status vêm sempre com TEXTO + ÍCONE (nunca só cor), e o contraste
de cada selo contra o fundo é verificado nos testes (mínimo de 4,5:1).
"""

import base64
import hashlib
import html
from dataclasses import dataclass, field
from pathlib import Path

VERSAO = "0.6"
NOME_PRODUTO = "AgenteHT"
MARCA = "NovaSec IA"
_RAIZ = Path(__file__).resolve().parents[2]
LOGO = _RAIZ / "assets" / "logo.png"


# ── Paletas ───────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Paleta:
    fundo: str
    superficie: str
    superficie_alta: str
    borda: str
    texto: str
    texto_suave: str
    primaria: str
    destaque: str
    perigo: str
    texto_sobre_perigo: str
    cores: dict = field(default_factory=dict)  # chave de status → cor do texto do selo
    opacidade_selo: float = 0.14  # fundo do selo: a cor misturada à superfície


ESCURO = Paleta(
    fundo="#0B1220",
    superficie="#111A2E",
    superficie_alta="#16213A",
    borda="#1E2A44",
    texto="#E5ECF6",
    texto_suave="#9FB0C8",
    primaria="#3B82F6",
    destaque="#22D3EE",
    perigo="#DC2626",
    texto_sobre_perigo="#FFFFFF",
    cores={
        # Tarefas: luminosidades bem diferentes entre si (daltonismo).
        "pendente": "#FBBF24",
        "em_andamento": "#70B2FF",
        "concluida": "#86EFAC",
        "cancelada": "#8F9BB0",
        "vencida": "#FCA5A5",
        # Revisão das atas.
        "rascunho": "#C4B5FD",
        "aprovada": "#5EEAD4",
        "rejeitada": "#FDA4AF",
        # Severidade dos riscos.
        "alta": "#FCA5A5",
        "media": "#FBBF24",
        "baixa": "#86EFAC",
        "sem": "#A3ADBD",
    },
)

CLARO = Paleta(
    fundo="#F6F8FB",
    superficie="#FFFFFF",
    superficie_alta="#F1F5F9",
    borda="#D7DFEA",
    texto="#0F172A",
    texto_suave="#475569",
    primaria="#2563EB",
    destaque="#0E7490",
    perigo="#B91C1C",
    texto_sobre_perigo="#FFFFFF",
    cores={
        "pendente": "#92400E",
        "em_andamento": "#1D4ED8",
        "concluida": "#047857",
        "cancelada": "#4B5563",
        "vencida": "#B91C1C",
        "rascunho": "#6D28D9",
        "aprovada": "#0E7490",
        "rejeitada": "#BE123C",
        "alta": "#B91C1C",
        "media": "#92400E",
        "baixa": "#047857",
        "sem": "#4B5563",
    },
    opacidade_selo=0.12,
)

PALETAS = {"dark": ESCURO, "light": CLARO}


def paleta_atual() -> Paleta:
    """Paleta do tema ativo no navegador (claro ou escuro); escuro por padrão."""
    try:
        import streamlit as st

        tipo = st.context.theme.type
    except Exception:  # noqa: BLE001 - fora de uma sessão do Streamlit
        tipo = None
    return PALETAS.get(tipo or "dark", ESCURO)


# ── Status: texto + ícone + cor ───────────────────────────────────────────

STATUS = {
    "pendente": ("A fazer", "⏳"),
    "em_andamento": ("Em andamento", "🔄"),
    "concluida": ("Concluída", "✅"),
    "cancelada": ("Cancelada", "✖️"),
    "vencida": ("Vencida", "⏰"),
    "rascunho": ("Rascunho", "📝"),
    "aprovada": ("Aprovada", "✔️"),
    "rejeitada": ("Rejeitada", "⛔"),
}
SEVERIDADES = {
    "alta": ("Alta", "▲"),
    "media": ("Média", "◆"),
    "baixa": ("Baixa", "▼"),
    "sem": ("Sem severidade", "○"),
}

ICONES_EVENTO = {
    "ata_gerada": "📋", "ata_atualizada": "🔁", "ata_voltou_para_rascunho": "📝",
    "ata_aprovada": "✔️", "ata_rejeitada": "⛔", "ata_excluida": "🗑️",
    "email_ata_enviado": "✉️", "email_ata_falhou": "⚠️",
    "tarefa_status_alterado": "🔄",
    "trello_cartao_criado": "🗂️", "trello_cartao_movido": "🗂️", "trello_cartao_arquivado": "🗄️",
    "trello_vencimento_atualizado": "📅", "trello_falhou": "⚠️",
    "followup_executado": "📬", "deduplicacao_aplicada": "🧹", "migracao_revisao": "🛠️",
    "anonimizacao_aplicada": "🔒", "dados_expurgados": "🧽",
}


def icone_evento(evento: str) -> str:
    return ICONES_EVENTO.get(evento, "•")


# ── Contraste (WCAG) ──────────────────────────────────────────────────────


def _rgb(cor: str) -> tuple[float, float, float]:
    cor = cor.lstrip("#")
    return tuple(int(cor[i:i + 2], 16) / 255 for i in (0, 2, 4))


def _hex(rgb) -> str:
    return "#" + "".join(f"{round(c * 255):02X}" for c in rgb)


def misturar(cor: str, fundo: str, opacidade: float) -> str:
    """Cor resultante de `cor` com `opacidade` sobre `fundo`."""
    a, b = _rgb(cor), _rgb(fundo)
    return _hex(tuple(opacidade * x + (1 - opacidade) * y for x, y in zip(a, b)))


def luminancia(cor: str) -> float:
    def canal(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (canal(c) for c in _rgb(cor))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contraste(cor_a: str, cor_b: str) -> float:
    l1, l2 = sorted((luminancia(cor_a), luminancia(cor_b)), reverse=True)
    return (l1 + 0.05) / (l2 + 0.05)


def fundo_do_selo(paleta: Paleta, chave: str) -> str:
    return misturar(paleta.cores[chave], paleta.superficie, paleta.opacidade_selo)


# ── Segurança ─────────────────────────────────────────────────────────────


def esc(valor) -> str:
    """Texto pronto para HTML: escapa <, >, & e aspas."""
    return html.escape("" if valor is None else str(valor), quote=True)


def url_segura(url: str | None) -> str | None:
    """Só http(s); qualquer outra coisa (javascript:, data:...) vira None."""
    if not url:
        return None
    texto = str(url).strip()
    return texto if texto.lower().startswith(("https://", "http://")) else None


# ── CSS global ────────────────────────────────────────────────────────────


def _fonte(arquivo: str) -> str:
    return f"app/static/fonts/{arquivo}"


def css(paleta: Paleta) -> str:
    """O CSS da interface para a paleta dada (só texto fixo do código)."""
    selos = []
    for chave, cor in paleta.cores.items():
        selos.append(
            f".ah-selo--{chave}{{color:{cor};background:{fundo_do_selo(paleta, chave)};"
            f"border-color:{misturar(cor, paleta.superficie, 0.45)};}}"
        )
    return f"""
@font-face{{font-family:"Inter";src:url("{_fonte('InterVariable.woff2')}") format("woff2");font-weight:100 900;font-display:swap;}}
@font-face{{font-family:"JetBrains Mono";src:url("{_fonte('JetBrainsMono-Regular.woff2')}") format("woff2");font-weight:400;font-display:swap;}}
@font-face{{font-family:"JetBrains Mono";src:url("{_fonte('JetBrainsMono-Medium.woff2')}") format("woff2");font-weight:500;font-display:swap;}}
:root{{
  --ah-fundo:{paleta.fundo};--ah-superficie:{paleta.superficie};--ah-superficie-alta:{paleta.superficie_alta};
  --ah-borda:{paleta.borda};--ah-texto:{paleta.texto};--ah-suave:{paleta.texto_suave};
  --ah-primaria:{paleta.primaria};--ah-destaque:{paleta.destaque};--ah-perigo:{paleta.perigo};
  --ah-sobre-perigo:{paleta.texto_sobre_perigo};
  --ah-raio:12px;--ah-mono:"JetBrains Mono",ui-monospace,SFMono-Regular,Consolas,monospace;
}}
html,body,.stMarkdown,.ah-cartao,.ah-selo{{font-family:"Inter",system-ui,-apple-system,"Segoe UI",sans-serif;}}
[data-testid="stIconMaterial"],.material-symbols-rounded{{font-family:"Material Symbols Rounded" !important;}}
code,pre,.ah-mono{{font-family:var(--ah-mono) !important;}}
.block-container{{padding-top:2.2rem;padding-bottom:3rem;max-width:1320px;}}
*:focus-visible{{outline:3px solid var(--ah-destaque) !important;outline-offset:2px !important;border-radius:6px;}}
h1,h2,h3{{letter-spacing:-.01em;}}

/* Cabeçalho, faixa e rodapé */
.ah-cabecalho{{display:flex;align-items:center;gap:14px;margin:0 0 1.2rem;}}
.ah-cabecalho img{{height:44px;width:auto;border-radius:8px;}}
.ah-cabecalho .ah-produto{{font-size:1.35rem;font-weight:700;color:var(--ah-texto);line-height:1.1;}}
.ah-cabecalho .ah-marca{{font-size:.72rem;font-weight:700;letter-spacing:.16em;color:var(--ah-destaque);text-transform:uppercase;}}
/* Fixo ao rolar: o sticky vai no contêiner do Streamlit (o pai dele é a coluna inteira da página). */
[data-testid="stElementContainer"]:has(.ah-faixa-demo){{
  position:sticky;top:.5rem;z-index:50;}}
.ah-faixa-demo{{display:flex;align-items:center;justify-content:center;gap:.5rem;
  margin:0 0 1rem;padding:.4rem .9rem;border:1px solid {misturar(paleta.cores['pendente'], paleta.superficie, .5)};
  border-radius:999px;background:{misturar(paleta.cores['pendente'], paleta.superficie, .12)};
  color:{paleta.cores['pendente']};font-size:.8rem;font-weight:600;letter-spacing:.05em;}}
.ah-rodape{{margin-top:2.5rem;padding-top:1rem;border-top:1px solid var(--ah-borda);color:var(--ah-suave);font-size:.78rem;
  display:flex;flex-wrap:wrap;justify-content:space-between;gap:.5rem;}}

/* Cabeçalho de seção e estado vazio */
.ah-secao{{margin:1.6rem 0 .8rem;}}
.ah-secao .ah-secao-titulo{{font-size:1.05rem;font-weight:650;color:var(--ah-texto);display:flex;align-items:center;gap:.5rem;}}
.ah-secao .ah-secao-sub{{color:var(--ah-suave);font-size:.85rem;margin-top:.15rem;}}
.ah-vazio{{text-align:center;padding:2rem 1rem;border:1px dashed var(--ah-borda);border-radius:var(--ah-raio);color:var(--ah-suave);}}
.ah-vazio .ah-vazio-icone{{font-size:1.8rem;}}
.ah-vazio .ah-vazio-titulo{{color:var(--ah-texto);font-weight:600;margin:.4rem 0 .2rem;}}

/* Cartões */
.ah-cartao{{background:var(--ah-superficie);border:1px solid var(--ah-borda);border-radius:var(--ah-raio);padding:1rem 1.1rem;}}
.ah-grade{{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:.9rem;}}
.ah-kpi{{display:flex;flex-direction:column;gap:.2rem;}}
.ah-kpi .ah-kpi-rotulo{{color:var(--ah-suave);font-size:.82rem;font-weight:500;}}
.ah-kpi .ah-kpi-valor{{font-size:2.1rem;font-weight:700;line-height:1.1;color:var(--ah-texto);font-variant-numeric:tabular-nums;}}
.ah-kpi .ah-kpi-sub{{color:var(--ah-suave);font-size:.78rem;}}
.ah-ata .ah-ata-titulo{{font-weight:650;font-size:1rem;color:var(--ah-texto);margin:.35rem 0 .15rem;}}
.ah-ata .ah-meta{{color:var(--ah-suave);font-size:.8rem;display:flex;flex-wrap:wrap;gap:.25rem .9rem;}}
.ah-decisao{{border-left:3px solid var(--ah-primaria);}}
.ah-decisao .ah-decisao-texto{{font-weight:600;color:var(--ah-texto);}}
.ah-decisao .ah-decisao-contexto{{color:var(--ah-suave);font-size:.88rem;margin-top:.25rem;}}
.ah-resumo{{border-left:4px solid var(--ah-destaque);font-size:1.02rem;line-height:1.6;color:var(--ah-texto);}}
.ah-risco{{display:flex;gap:.7rem;align-items:flex-start;padding:.55rem 0;border-bottom:1px solid var(--ah-borda);}}
.ah-risco:last-child{{border-bottom:none;}}
.ah-suave{{color:var(--ah-suave);}}
.ah-lista{{margin:0;padding-left:1.1rem;color:var(--ah-texto);}}
.ah-lista li{{margin:.3rem 0;}}

/* Tarefas */
.ah-tarefa{{padding:.75rem .85rem;margin-bottom:.6rem;}}
.ah-tarefa .ah-tarefa-topo{{display:flex;justify-content:space-between;gap:.5rem;align-items:center;margin-bottom:.35rem;}}
.ah-tarefa .ah-id{{font-family:var(--ah-mono);font-size:.75rem;color:var(--ah-suave);}}
.ah-tarefa .ah-tarefa-desc{{font-size:.92rem;font-weight:550;color:var(--ah-texto);line-height:1.35;margin-bottom:.5rem;}}
.ah-tarefa .ah-tarefa-rodape{{display:flex;flex-wrap:wrap;gap:.35rem .6rem;align-items:center;font-size:.78rem;color:var(--ah-suave);}}
.ah-pessoa{{display:inline-flex;align-items:center;gap:.4rem;}}
.ah-avatar{{display:inline-flex;align-items:center;justify-content:center;width:1.6rem;height:1.6rem;border-radius:50%;
  font-size:.68rem;font-weight:700;color:#0B1220;flex:0 0 auto;}}
.ah-link{{color:var(--ah-destaque);text-decoration:none;font-weight:600;}}
.ah-link:hover{{text-decoration:underline;}}
.ah-coluna-titulo{{display:flex;justify-content:space-between;align-items:center;font-weight:650;margin-bottom:.6rem;
  padding-bottom:.4rem;border-bottom:2px solid var(--ah-borda);}}

/* Selos */
.ah-selo{{display:inline-flex;align-items:center;gap:.3rem;padding:.12rem .55rem;border:1px solid transparent;border-radius:999px;
  font-size:.74rem;font-weight:650;line-height:1.5;white-space:nowrap;}}
.ah-selo--vencida{{font-weight:750;}}
{''.join(selos)}

/* Mono e integridade */
.ah-mono{{font-size:.8rem;background:var(--ah-superficie-alta);border:1px solid var(--ah-borda);border-radius:6px;padding:.1rem .4rem;
  color:var(--ah-texto);word-break:break-all;}}
.ah-integridade{{display:flex;align-items:center;gap:1rem;padding:1.1rem 1.3rem;border-radius:var(--ah-raio);border:1px solid;}}
.ah-integridade .ah-integridade-icone{{font-size:2rem;}}
.ah-integridade .ah-integridade-titulo{{font-size:1.25rem;font-weight:750;}}
.ah-integridade--ok{{color:{paleta.cores['concluida']};background:{fundo_do_selo(paleta, 'concluida')};border-color:{misturar(paleta.cores['concluida'], paleta.superficie, .5)};}}
.ah-integridade--falha{{color:{paleta.cores['vencida']};background:{fundo_do_selo(paleta, 'vencida')};border-color:{misturar(paleta.cores['vencida'], paleta.superficie, .5)};}}
.ah-atividade{{display:flex;gap:.7rem;align-items:center;padding:.5rem 0;border-bottom:1px solid var(--ah-borda);font-size:.88rem;}}
.ah-atividade:last-child{{border-bottom:none;}}
.ah-atividade .ah-quando{{margin-left:auto;color:var(--ah-suave);font-size:.75rem;white-space:nowrap;}}

/* Widgets nativos */
[data-testid="stMetric"]{{background:var(--ah-superficie);border:1px solid var(--ah-borda);border-radius:var(--ah-raio);padding:1rem 1.1rem;}}
[data-testid="stMetricValue"]{{font-size:2.1rem;font-weight:700;}}
[data-testid="stSidebar"] [role="radiogroup"] label{{padding:.45rem .6rem;border-radius:8px;width:100%;}}
[data-testid="stSidebar"] [role="radiogroup"] label:hover{{background:var(--ah-superficie-alta);}}
[class*="st-key-perigo"] button{{background:var(--ah-perigo) !important;border-color:var(--ah-perigo) !important;color:var(--ah-sobre-perigo) !important;}}
[class*="st-key-perigo"] button:disabled{{opacity:.45;}}
[data-testid="stExpander"] details{{border-radius:var(--ah-raio);}}

/* Passos do fluxo (1 Enviar, 2 Processar, 3 Ver a ata) */
.ah-passos{{display:flex;flex-wrap:wrap;gap:.6rem;list-style:none;margin:0 0 1.4rem !important;padding:0 !important;}}
.ah-passos .ah-passo{{margin:0 !important;}}
.ah-passo{{flex:1 1 170px;display:flex;align-items:center;gap:.65rem;padding:.7rem .9rem;border:1px solid var(--ah-borda);
  border-radius:var(--ah-raio);background:var(--ah-superficie);color:var(--ah-suave);font-weight:600;font-size:.95rem;}}
.ah-passo .ah-passo-num{{display:inline-flex;align-items:center;justify-content:center;flex:0 0 auto;width:1.9rem;height:1.9rem;
  border-radius:50%;border:2px solid var(--ah-borda);font-size:.88rem;font-weight:700;}}
.ah-passo--atual{{border-color:var(--ah-primaria);color:var(--ah-texto);box-shadow:inset 0 0 0 1px var(--ah-primaria);}}
.ah-passo--atual .ah-passo-num{{background:var(--ah-primaria);border-color:var(--ah-primaria);color:var(--ah-fundo);}}
.ah-passo--feito{{color:var(--ah-texto);}}
.ah-passo--feito .ah-passo-num{{border-color:var(--ah-destaque);color:var(--ah-destaque);}}

/* Envio e botão principal */
[data-testid="stFileUploaderDropzone"]{{min-height:8.5rem;border:2px dashed var(--ah-borda);border-radius:var(--ah-raio);
  background:var(--ah-superficie);}}
[data-testid="stFileUploaderDropzone"]:hover{{border-color:var(--ah-primaria);}}
[class*="st-key-principal"] button{{min-height:3rem;font-size:1.05rem;font-weight:650;padding-left:1.6rem;padding-right:1.6rem;}}

@media (max-width: 760px){{
  .block-container{{padding-left:1rem;padding-right:1rem;}}
  .ah-kpi .ah-kpi-valor,[data-testid="stMetricValue"]{{font-size:1.6rem;}}
  .ah-cabecalho .ah-produto{{font-size:1.1rem;}}
  .ah-grade{{grid-template-columns:1fr;}}
  .ah-passo{{flex-basis:100%;}}
  /* No celular a barra do Streamlit é opaca: o conteúdo começa abaixo dela e o banner fica fixo logo depois. */
  .block-container{{padding-top:4.9rem;}}
  [data-testid="stElementContainer"]:has(.ah-faixa-demo){{top:4.4rem;}}
  .ah-faixa-demo{{font-size:.74rem;}}
  [class*="st-key-principal"] button{{width:100%;}}
}}
"""


def bloco_css(paleta: Paleta | None = None) -> str:
    return f"<style>{css(paleta or paleta_atual())}</style>"


# ── Componentes (HTML estático; texto de dados sempre escapado) ───────────


def selo(chave: str, extra: str | None = None) -> str:
    """Selo de status com ícone + texto + cor. `chave` fora da lista vira texto neutro."""
    if chave not in STATUS:
        return f'<span class="ah-selo ah-selo--sem">{esc(chave)}</span>'
    rotulo, icone = STATUS[chave]
    complemento = f" · {esc(extra)}" if extra else ""
    return (
        f'<span class="ah-selo ah-selo--{chave}"><span aria-hidden="true">{icone}</span>'
        f"{esc(rotulo)}{complemento}</span>"
    )


def chave_severidade(severidade: str | None) -> str:
    import unicodedata

    texto = unicodedata.normalize("NFKD", (severidade or "").casefold())
    texto = "".join(c for c in texto if not unicodedata.combining(c)).strip()
    return texto if texto in ("alta", "media", "baixa") else "sem"


def selo_severidade(severidade: str | None) -> str:
    """Selo de risco: Alta/Média/Baixa com ícone; outro texto aparece escapado."""
    chave = chave_severidade(severidade)
    rotulo, icone = SEVERIDADES[chave]
    if chave == "sem" and severidade and severidade.strip():
        rotulo = severidade.strip()
    return (
        f'<span class="ah-selo ah-selo--{chave}"><span aria-hidden="true">{icone}</span>'
        f"{esc(rotulo)}</span>"
    )


_CORES_AVATAR = ("#93C5FD", "#5EEAD4", "#C4B5FD", "#FCD34D", "#F9A8D4", "#86EFAC", "#FDBA74", "#A5B4FC")


def iniciais(nome: str | None) -> str:
    partes = [p for p in (nome or "").split() if p[:1].isalpha()]
    if not partes:
        return "?"
    if len(partes) == 1:
        return partes[0][:2].upper()
    return (partes[0][0] + partes[-1][0]).upper()


def avatar(nome: str | None) -> str:
    """Círculo com as iniciais; a cor é estável para o mesmo nome."""
    indice = int(hashlib.sha256((nome or "").encode("utf-8")).hexdigest(), 16) % len(_CORES_AVATAR)
    return (
        f'<span class="ah-avatar" style="background:{_CORES_AVATAR[indice]}" '
        f'title="{esc(nome or "sem responsável")}" aria-hidden="true">{esc(iniciais(nome))}</span>'
    )


def pessoa(nome: str | None) -> str:
    return f'<span class="ah-pessoa">{avatar(nome)}{esc(nome or "Sem responsável")}</span>'


def cabecalho_secao(titulo: str, subtitulo: str | None = None, icone: str | None = None) -> str:
    sub = f'<div class="ah-secao-sub">{esc(subtitulo)}</div>' if subtitulo else ""
    marca = f'<span aria-hidden="true">{esc(icone)}</span>' if icone else ""
    return f'<div class="ah-secao"><div class="ah-secao-titulo">{marca}{esc(titulo)}</div>{sub}</div>'


def estado_vazio(titulo: str, proximo_passo: str, icone: str = "📭") -> str:
    return (
        f'<div class="ah-vazio"><div class="ah-vazio-icone" aria-hidden="true">{esc(icone)}</div>'
        f'<div class="ah-vazio-titulo">{esc(titulo)}</div><div>{esc(proximo_passo)}</div></div>'
    )


def cartao_kpi(rotulo: str, valor, subtexto: str | None = None, icone: str | None = None) -> str:
    marca = f'<span aria-hidden="true">{esc(icone)} </span>' if icone else ""
    sub = f'<div class="ah-kpi-sub">{esc(subtexto)}</div>' if subtexto else ""
    return (
        f'<div class="ah-cartao ah-kpi"><div class="ah-kpi-rotulo">{marca}{esc(rotulo)}</div>'
        f'<div class="ah-kpi-valor">{esc(valor)}</div>{sub}</div>'
    )


def codigo(texto: str, truncar: int | None = None) -> str:
    """Hash, id ou código em fonte mono. Truncado mostra o início e o fim; o
    valor completo fica no `title` (passe o mouse)."""
    texto = "" if texto is None else str(texto)
    visivel = texto
    if truncar and len(texto) > truncar:
        metade = max(truncar // 2, 4)
        visivel = f"{texto[:metade]}…{texto[-4:]}"
    return f'<code class="ah-mono" title="{esc(texto)}">{esc(visivel)}</code>'


def link(url: str | None, texto: str) -> str:
    """Link externo seguro (só http/https), aberto em nova aba sem referrer."""
    segura = url_segura(url)
    if segura is None:
        return ""
    return (
        f'<a class="ah-link" href="{esc(segura)}" target="_blank" rel="noopener noreferrer">'
        f"{esc(texto)}</a>"
    )


def cartao_tarefa(
    *,
    id_: int,
    descricao: str,
    responsavel: str | None,
    status: str,
    prazo: str | None = None,
    dias_atraso: int | None = None,
    trello_url: str | None = None,
    ata_id: int | None = None,
    ata_em_rascunho: bool = False,
) -> str:
    """Cartão compacto do quadro: descrição, responsável, prazo, selos e link."""
    selos = [selo(status)]
    if dias_atraso:
        selos.append(selo("vencida", f"{dias_atraso} dia{'s' if dias_atraso != 1 else ''}"))
    if ata_em_rascunho:
        selos.append('<span class="ah-selo ah-selo--rascunho"><span aria-hidden="true">📝</span>ata em rascunho</span>')
    rodape = [pessoa(responsavel), f'<span>📅 {esc(prazo or "sem prazo")}</span>']
    if ata_id is not None:
        rodape.append(f'<span>Ata {esc(f"#{ata_id}")}</span>')
    cartao_trello = link(trello_url, "🔗 Cartão no Trello")
    if cartao_trello:
        rodape.append(cartao_trello)
    return (
        f'<div class="ah-cartao ah-tarefa"><div class="ah-tarefa-topo"><span class="ah-id">#{esc(id_)}</span>'
        f'<span>{" ".join(selos)}</span></div>'
        f'<div class="ah-tarefa-desc">{esc(descricao)}</div>'
        f'<div class="ah-tarefa-rodape">{"".join(rodape)}</div></div>'
    )


def cartao_ata(
    *, id_: int, titulo: str, data: str | None, arquivo: str, revisao: str, tarefas: int,
    revisada_por: str | None = None,
) -> str:
    revisor = f"<span>👤 {esc(revisada_por)}</span>" if revisada_por else ""
    return (
        f'<div class="ah-cartao ah-ata"><div style="display:flex;justify-content:space-between;gap:.5rem;align-items:center">'
        f'<span class="ah-id ah-mono">#{esc(id_)}</span>{selo(revisao)}</div>'
        f'<div class="ah-ata-titulo">{esc(titulo)}</div>'
        f'<div class="ah-meta"><span>📅 {esc(data or "sem data")}</span><span>📁 {esc(arquivo)}</span>'
        f"<span>✅ {esc(tarefas)} tarefa{'s' if tarefas != 1 else ''}</span>{revisor}</div></div>"
    )


def grade(itens: list[str]) -> str:
    """Cartões em grade responsiva (empilham em telas estreitas)."""
    return f'<div class="ah-grade">{"".join(itens)}</div>'


def resumo(texto: str) -> str:
    return f'<div class="ah-cartao ah-resumo">{esc(texto)}</div>'


def cartao_decisao(decisao: str, contexto: str | None = None) -> str:
    ctx = f'<div class="ah-decisao-contexto">{esc(contexto)}</div>' if contexto else ""
    return f'<div class="ah-cartao ah-decisao"><div class="ah-decisao-texto">{esc(decisao)}</div>{ctx}</div>'


def lista_riscos(riscos: list[tuple[str | None, str]]) -> str:
    linhas = "".join(
        f'<div class="ah-risco">{selo_severidade(sev)}<span>{esc(descricao)}</span></div>'
        for sev, descricao in riscos
    )
    return f'<div class="ah-cartao">{linhas}</div>'


def lista(itens: list[str]) -> str:
    return '<div class="ah-cartao"><ul class="ah-lista">' + "".join(f"<li>{esc(i)}</li>" for i in itens) + "</ul></div>"


def atividade(evento: str, alvo: str, quando: str) -> str:
    return (
        f'<div class="ah-atividade"><span aria-hidden="true">{esc(icone_evento(evento))}</span>'
        f'<span>{esc(evento)}</span><span class="ah-suave">{esc(alvo)}</span>'
        f'<span class="ah-quando">{esc(quando)}</span></div>'
    )


def painel_atividades(linhas: list[str]) -> str:
    return f'<div class="ah-cartao">{"".join(linhas)}</div>'


def selo_integridade(integra: bool, total: int, motivo: str | None = None, primeira: int | None = None) -> str:
    if integra:
        titulo = "Cadeia íntegra"
        detalhe = f"{total} registro(s) conferido(s)." if total else "Nenhum registro ainda."
        return (
            f'<div class="ah-integridade ah-integridade--ok" role="status"><span class="ah-integridade-icone" aria-hidden="true">🛡️</span>'
            f'<div><div class="ah-integridade-titulo">{titulo}</div><div>{esc(detalhe)}</div></div></div>'
        )
    detalhe = f"A partir do registro #{primeira}: {motivo}." if primeira is not None else (motivo or "")
    return (
        f'<div class="ah-integridade ah-integridade--falha" role="alert"><span class="ah-integridade-icone" aria-hidden="true">🚨</span>'
        f'<div><div class="ah-integridade-titulo">Adulteração detectada</div><div>{esc(detalhe)}</div></div></div>'
    )


PASSOS = ("Enviar a reunião", "Processar", "Ver a ata")


def passos(atual: int, rotulos: tuple[str, ...] = PASSOS) -> str:
    """Os passos do fluxo, com o atual destacado (aria-current) e os feitos com ✓."""
    itens = []
    for numero, rotulo in enumerate(rotulos, start=1):
        estado = "feito" if numero < atual else "atual" if numero == atual else "proximo"
        marca = "✓" if numero < atual else str(numero)
        aria = ' aria-current="step"' if numero == atual else ""
        itens.append(
            f'<li class="ah-passo ah-passo--{estado}"{aria}><span class="ah-passo-num" aria-hidden="true">'
            f'{marca}</span><span>{esc(rotulo)}</span></li>'
        )
    return f'<ol class="ah-passos" aria-label="Etapas: passo {atual} de {len(rotulos)}">{"".join(itens)}</ol>'


def faixa_demo(texto: str) -> str:
    return f'<div class="ah-faixa-demo" role="note"><span aria-hidden="true">🧪</span>{esc(texto)}</div>'


def _logo_base64() -> str | None:
    try:
        return base64.b64encode(LOGO.read_bytes()).decode("ascii")
    except OSError:
        return None


def cabecalho_app(subtitulo: str) -> str:
    """Logo (embutida, sem requisição externa) + nome do produto + página."""
    dados = _logo_base64()
    imagem = f'<img src="data:image/png;base64,{dados}" alt="">' if dados else ""
    return (
        f'<div class="ah-cabecalho">{imagem}<div><div class="ah-marca">{esc(MARCA)}</div>'
        f'<div class="ah-produto">{esc(NOME_PRODUTO)} · {esc(subtitulo)}</div></div></div>'
    )


def rodape(modo_demo: bool) -> str:
    onde = "Demonstração pública · modo demonstração" if modo_demo else "Interface local (127.0.0.1) · dados locais"
    return (
        f'<div class="ah-rodape"><span>{esc(NOME_PRODUTO)} v{esc(VERSAO)} · {esc(MARCA)}</span>'
        f"<span>{esc(onde)}</span></div>"
    )
