"""Exporta a Ata para um arquivo HTML autocontido, pronto para enviar a colegas.

O CSS vai embutido no próprio arquivo: não há fonte, imagem nem script
externo, então o HTML abre igual em qualquer máquina e pode ser anexado a um
e-mail. Todo texto vindo da ata é escapado antes de entrar na página.
"""

from datetime import datetime
from html import escape
from pathlib import Path

from database import normalizar
from models import Ata

OUTPUT_DIR = Path(__file__).resolve().parent.parent / "output"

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
  background: #f3f5f8;
  color: #1f2933;
  font-family: "Segoe UI", -apple-system, BlinkMacSystemFont, Roboto, Helvetica, Arial, sans-serif;
  font-size: 15px;
  line-height: 1.6;
}
.ata {
  max-width: 820px;
  margin: 0 auto;
  background: #ffffff;
  border: 1px solid #e1e6ec;
  border-radius: 10px;
  overflow: hidden;
}
header {
  padding: 28px 36px 24px;
  background: #eef3f9;
  border-bottom: 1px solid #dbe3ed;
}
.rotulo {
  margin: 0 0 4px;
  color: #52667a;
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
}
h1 { margin: 0 0 12px; color: #1b3a57; font-size: 24px; line-height: 1.3; }
.meta { margin: 0; color: #52667a; font-size: 14px; }
.meta span + span::before { content: "·"; margin: 0 8px; }
section { padding: 24px 36px; border-bottom: 1px solid #edf0f4; }
section:last-of-type { border-bottom: none; }
h2 { margin: 0 0 12px; color: #1b3a57; font-size: 16px; }
h2 .qtd { color: #8494a5; font-weight: 400; }
p { margin: 0; }
ul { margin: 0; padding-left: 20px; }
li { margin-bottom: 10px; }
li:last-child { margin-bottom: 0; }
.contexto { display: block; color: #61707f; font-size: 14px; }
.vazio { color: #8494a5; font-style: italic; }
table { width: 100%; border-collapse: collapse; }
th, td { padding: 10px 12px; text-align: left; vertical-align: top; }
th {
  background: #f5f7fa;
  border-bottom: 1px solid #dbe3ed;
  color: #52667a;
  font-size: 12px;
  letter-spacing: 0.05em;
  text-transform: uppercase;
}
td { border-bottom: 1px solid #edf0f4; }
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
footer { padding: 14px 36px; background: #fafbfc; color: #8494a5; font-size: 12px; }
@media (max-width: 600px) {
  body { padding: 0; }
  .ata { border: none; border-radius: 0; }
  header, section, footer { padding-left: 18px; padding-right: 18px; }
  td.curto { white-space: normal; }
}
@media print {
  body { padding: 0; background: #ffffff; }
  .ata { max-width: none; border: none; }
  section { break-inside: avoid; }
}
"""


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
        f'<td class="curto">{_ou_traco(item.prazo)}</td></tr>'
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


def gerar_html(ata: Ata, nome_arquivo_origem: str) -> str:
    """Devolve a ata como uma página HTML completa, com o CSS embutido."""
    tipo = escape(ata.tipo_reuniao)
    data = escape(ata.data_reuniao) if ata.data_reuniao else SEM_DATA
    origem = escape(nome_arquivo_origem)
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
            f"<title>Ata de Reunião — {tipo}</title>",
            f"<style>{_CSS}</style>",
            "</head>",
            "<body>",
            '<main class="ata">',
            "<header>",
            '<p class="rotulo">Ata de Reunião</p>',
            f"<h1>{tipo}</h1>",
            f'<p class="meta"><span>{data}</span><span>Origem: {origem}</span></p>',
            "</header>",
            *secoes,
            "<footer>Ata gerada automaticamente pelo AgenteHT a partir da transcrição.</footer>",
            "</main>",
            "</body>",
            "</html>",
            "",
        ]
    )


def salvar_html(ata: Ata, nome_arquivo_origem: str, pasta: Path = OUTPUT_DIR) -> Path:
    """Grava o HTML da ata em `pasta` e devolve o caminho do arquivo.

    O nome combina o arquivo de origem e o momento da geração, por exemplo
    `ata_reuniao_exemplo_20260930_1432.html`.
    """
    pasta.mkdir(parents=True, exist_ok=True)
    momento = datetime.now().strftime("%Y%m%d_%H%M")
    caminho = pasta / f"ata_{Path(nome_arquivo_origem).stem}_{momento}.html"
    caminho.write_text(gerar_html(ata, nome_arquivo_origem), encoding="utf-8")
    return caminho
