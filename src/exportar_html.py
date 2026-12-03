"""Exporta a Ata para um arquivo HTML autocontido, pronto para enviar a colegas.

O CSS vai embutido no próprio arquivo e a logo entra como base64: não há
fonte, imagem nem script externo, então o HTML abre igual em qualquer máquina
e pode ser anexado a um e-mail. Todo texto vindo da ata é escapado antes de
entrar na página.

Ata em rascunho (revisão humana ligada e ainda não aprovada): a página
ganha a faixa "RASCUNHO — aguardando revisão" no topo, o título começa com
[RASCUNHO] e o arquivo termina em `_rascunho.html`. Ao aprovar, o HTML é
gerado de novo, sem a faixa.
"""

import base64
from datetime import datetime
from html import escape
from pathlib import Path

import ambiente
from database import normalizar
from models import Ata
from nomes import nome_seguro

_RAIZ = Path(__file__).resolve().parent.parent
OUTPUT_DIR = _RAIZ / "output"
LOGO_PATH = _RAIZ / "assets" / "logo.png"

MARCA = "NovaSec IA"
AVISO_RASCUNHO = "RASCUNHO — aguardando revisão"

SEM_DATA = "Data não identificada"
SEM_DECISOES = "Nenhuma decisão registrada"
SEM_TAREFAS = "Nenhuma tarefa definida"
SEM_RISCOS = "Nenhum risco identificado"
SEM_PERGUNTAS = "Nenhuma pergunta pendente"
SEM_VALOR = "—"

# Severidade (normalizada) → classe CSS da etiqueta. Fora disso, etiqueta neutra.
_CLASSE_SEVERIDADE = {"alta": "alta", "media": "media", "baixa": "baixa"}

_CSS = """
* { box-sizing: border-box; }
body {
  margin: 0;
  padding: 32px 16px;
  background: #eef3f9;
  color: #263241;
  font-family: "Segoe UI", system-ui, sans-serif;
  font-size: 15px;
  line-height: 1.6;
}
.ata {
  max-width: 820px;
  margin: 0 auto;
  background: #ffffff;
  border: 1px solid #d8e2ee;
  border-radius: 10px;
  overflow: hidden;
}
header {
  display: flex;
  gap: 20px;
  align-items: flex-start;
  padding: 24px 36px 28px 24px;
  background: #0b1120;
  border-bottom: 3px solid #38bdf8;
  color: #ffffff;
}
.logo { flex: 0 0 auto; width: auto; height: 76px; }
.marca {
  margin: 0 0 2px;
  color: #38bdf8;
  font-size: 13px;
  font-weight: 700;
  letter-spacing: 0.12em;
}
h1 { margin: 0; color: #ffffff; font-size: 26px; line-height: 1.25; }
.tipo { margin: 2px 0 8px; color: #bae6fd; font-size: 16px; }
.meta { margin: 0; color: #94a9c2; font-size: 13px; }
.meta span + span::before { content: "·"; margin: 0 8px; }
section { padding: 24px 36px; border-bottom: 1px solid #e6edf5; }
section:last-of-type { border-bottom: none; }
h2 {
  margin: 0 0 14px;
  padding-left: 10px;
  border-left: 3px solid #38bdf8;
  color: #0284c7;
  font-size: 14px;
  letter-spacing: 0.08em;
  line-height: 1.3;
  text-transform: uppercase;
}
h2 .qtd { color: #8a9bb0; font-weight: 400; letter-spacing: 0; }
p { margin: 0; }
ul { margin: 0; padding-left: 20px; }
li { margin-bottom: 10px; }
li:last-child { margin-bottom: 0; }
li::marker { color: #38bdf8; }
.contexto { display: block; color: #5f7186; font-size: 14px; }
.vazio { color: #8a9bb0; font-style: italic; }
table { width: 100%; border-collapse: collapse; border: 1px solid #dbe5f0; }
th, td { padding: 10px 12px; text-align: left; vertical-align: top; }
th {
  background: #0d1526;
  color: #e0f2fe;
  font-size: 12px;
  letter-spacing: 0.05em;
  text-transform: uppercase;
}
td { border-bottom: 1px solid #e3eaf3; }
tbody tr:nth-child(odd) td { background: #f8fafd; }
tbody tr:nth-child(even) td { background: #eef3f9; }
tr:last-child td { border-bottom: none; }
td.curto { white-space: nowrap; }
.riscos { padding-left: 0; list-style: none; }
.riscos li { display: flex; gap: 12px; align-items: flex-start; }
.severidade {
  flex: 0 0 auto;
  min-width: 62px;
  margin-top: 2px;
  padding: 1px 10px;
  border-radius: 999px;
  background: #eceff3;
  color: #52606d;
  font-size: 12px;
  font-weight: 600;
  text-align: center;
}
.severidade.alta { background: #fbe4e4; color: #a12b2b; }
.severidade.media { background: #fdf0d5; color: #8a5a00; }
.severidade.baixa { background: #e1f3e6; color: #24693d; }
.rascunho {
  margin: 0;
  padding: 12px 24px;
  background: #fdf0d5;
  border-bottom: 3px solid #d97706;
  color: #8a5a00;
  font-size: 15px;
  font-weight: 700;
  letter-spacing: 0.06em;
  text-align: center;
}
footer {
  padding: 14px 36px;
  background: #f6f9fc;
  border-top: 1px solid #e6edf5;
  color: #8a9bb0;
  font-size: 12px;
  text-align: center;
}
@media (max-width: 600px) {
  body { padding: 0; }
  .ata { border: none; border-radius: 0; }
  header, section, footer { padding-left: 18px; padding-right: 18px; }
  header { gap: 14px; }
  .logo { height: 56px; }
  td.curto { white-space: normal; }
}
@media print {
  body { padding: 0; background: #ffffff; }
  .ata { max-width: none; border: none; }
  header, th, td, .severidade, .rascunho { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
  section { break-inside: avoid; }
}
"""


def _logo() -> str:
    """Tag <img> com a logo embutida em base64, ou "" se o arquivo não puder ser lido."""
    try:
        dados = LOGO_PATH.read_bytes()
    except OSError:
        return ""
    codificada = base64.b64encode(dados).decode("ascii")
    return f'<img class="logo" src="data:image/png;base64,{codificada}" alt="" height="76">'


def _ou_traco(valor: str | None) -> str:
    return escape(valor) if valor else SEM_VALOR


def _vazio(mensagem: str) -> str:
    return f'<p class="vazio">{mensagem}</p>'


def _secao(titulo: str, corpo: str, quantidade: int | None = None) -> str:
    qtd = f' <span class="qtd">({quantidade})</span>' if quantidade is not None else ""
    return f"<section>\n<h2>{titulo}{qtd}</h2>\n{corpo}\n</section>"


def _decisoes(ata: Ata) -> str:
    if not ata.decisoes:
        return _vazio(SEM_DECISOES)
    itens = []
    for item in ata.decisoes:
        contexto = (
            f'\n<span class="contexto">{escape(item.contexto)}</span>' if item.contexto else ""
        )
        itens.append(f"<li>{escape(item.decisao)}{contexto}</li>")
    return "<ul>\n" + "\n".join(itens) + "\n</ul>"


def _tarefas(ata: Ata) -> str:
    if not ata.tarefas:
        return _vazio(SEM_TAREFAS)
    linhas = [
        f"<tr><td>{escape(item.tarefa)}</td>"
        f'<td class="curto">{_ou_traco(item.responsavel)}</td>'
        f'<td class="curto">{_ou_traco(item.prazo_exibicao())}</td></tr>'
        for item in ata.tarefas
    ]
    return (
        "<table>\n"
        "<thead><tr><th>Tarefa</th><th>Responsável</th><th>Prazo</th></tr></thead>\n"
        "<tbody>\n" + "\n".join(linhas) + "\n</tbody>\n</table>"
    )


def _etiqueta_severidade(severidade: str | None) -> str:
    if not severidade:
        return f'<span class="severidade">{SEM_VALOR}</span>'
    classe = _CLASSE_SEVERIDADE.get(normalizar(severidade).strip(), "")
    classes = f"severidade {classe}".strip()
    return f'<span class="{classes}">{escape(severidade)}</span>'


def _riscos(ata: Ata) -> str:
    if not ata.riscos:
        return _vazio(SEM_RISCOS)
    itens = [
        f"<li>{_etiqueta_severidade(item.severidade)}<span>{escape(item.descricao)}</span></li>"
        for item in ata.riscos
    ]
    return '<ul class="riscos">\n' + "\n".join(itens) + "\n</ul>"


def _perguntas(ata: Ata) -> str:
    if not ata.perguntas_abertas:
        return _vazio(SEM_PERGUNTAS)
    itens = [f"<li>{escape(item.pergunta)}</li>" for item in ata.perguntas_abertas]
    return "<ul>\n" + "\n".join(itens) + "\n</ul>"


def gerar_html(ata: Ata, nome_arquivo_origem: str, rascunho: bool = False) -> str:
    """Devolve a ata como uma página HTML completa, com o CSS embutido.

    Com `rascunho`, mostra a faixa AVISO_RASCUNHO no topo da página.
    """
    tipo = escape(ata.tipo_reuniao)
    data = escape(ata.data_reuniao) if ata.data_reuniao else SEM_DATA
    origem = escape(nome_arquivo_origem)
    logo = _logo()
    secoes = [
        _secao("Resumo", f"<p>{escape(ata.resumo)}</p>"),
        _secao("Decisões", _decisoes(ata), len(ata.decisoes)),
        _secao("Tarefas", _tarefas(ata), len(ata.tarefas)),
        _secao("Riscos", _riscos(ata), len(ata.riscos)),
        _secao("Perguntas em Aberto", _perguntas(ata), len(ata.perguntas_abertas)),
    ]
    return "\n".join(
        [
            "<!DOCTYPE html>",
            '<html lang="pt-BR">',
            "<head>",
            '<meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            f"<title>{'[RASCUNHO] ' if rascunho else ''}Ata de Reunião — {tipo}</title>",
            f"<style>{_CSS}</style>",
            "</head>",
            "<body>",
            '<main class="ata">',
            *([f'<p class="rascunho" role="alert">{AVISO_RASCUNHO}</p>'] if rascunho else []),
            "<header>",
            *([logo] if logo else []),
            "<div>",
            f'<p class="marca">{MARCA}</p>',
            "<h1>Ata de Reunião</h1>",
            f'<p class="tipo">{tipo}</p>',
            f'<p class="meta"><span>{data}</span><span>Origem: {origem}</span></p>',
            "</div>",
            "</header>",
            *secoes,
            f"<footer>Gerado automaticamente por {MARCA}</footer>",
            "</main>",
            "</body>",
            "</html>",
            "",
        ]
    )


def salvar_html(
    ata: Ata, nome_arquivo_origem: str, pasta: Path = OUTPUT_DIR, rascunho: bool = False
) -> Path:
    """Grava o HTML da ata em `pasta` e devolve o caminho do arquivo.

    O nome combina o arquivo de origem e o momento da geração, por exemplo
    `ata_reuniao_exemplo_20260930_1432.html` (`..._rascunho.html` para um
    rascunho).
    """
    ambiente.exigir_fora_da_demo("Gravar o HTML da ata em output/")
    pasta.mkdir(parents=True, exist_ok=True)
    momento = datetime.now().strftime("%Y%m%d_%H%M")
    sufixo = "_rascunho" if rascunho else ""
    # Nome ASCII: o n8n procura o arquivo por padrão (acentos, espaços, `[`, `*`...
    # no nome da reunião quebrariam a busca). O nome original fica no HTML e no banco.
    caminho = pasta / f"ata_{nome_seguro(Path(nome_arquivo_origem).stem)}_{momento}{sufixo}.html"
    caminho.write_text(gerar_html(ata, nome_arquivo_origem, rascunho=rascunho), encoding="utf-8")
    return caminho
