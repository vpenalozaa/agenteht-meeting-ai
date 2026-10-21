"""Testes da importação de transcrições do Teams (.vtt e .docx), sem API.

Os .docx são gerados com o python-docx no próprio teste, no layout que o
Teams usa (nome e horário numa linha, fala na seguinte); a CLI roda com a
análise simulada.
"""

import sys
from pathlib import Path

import docx
import pytest

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import importar_teams  # noqa: E402
import main  # noqa: E402
from agent import AgenteError  # noqa: E402
from guardrails import verificar_transcricao  # noqa: E402
from models import Ata  # noqa: E402

ATA = Ata(tipo_reuniao="Alinhamento semanal", resumo="Ferramenta do portal definida.")

VTT = """﻿WEBVTT

NOTE gerado pelo Microsoft Teams

1f2e3d4c-aaaa-bbbb-cccc-000000000001/11-0
00:00:03.120 --> 00:00:07.450
<v Ana Luíza Ferreira>Bom dia, pessoal.</v>

1f2e3d4c-aaaa-bbbb-cccc-000000000001/12-0
00:00:07.900 --> 00:00:11.200
<v Ana Luíza Ferreira>Vamos decidir a ferramenta.</v>

1f2e3d4c-aaaa-bbbb-cccc-000000000002/13-0
00:00:11.800 --> 00:00:15.000
<v João Pedro Santos>Eu recomendo o Freshdesk.</v>

1f2e3d4c-aaaa-bbbb-cccc-000000000003/14-0
00:00:15.500 --> 00:00:19.000
<v Ana Luíza Ferreira>Fechado, vamos com ele.</v>
"""

ESPERADO = (
    "Ana Luíza Ferreira: Bom dia, pessoal. Vamos decidir a ferramenta.\n"
    "João Pedro Santos: Eu recomendo o Freshdesk.\n"
    "Ana Luíza Ferreira: Fechado, vamos com ele."
)


def _vtt(tmp_path: Path, conteudo: str, nome: str = "reuniao.vtt") -> Path:
    caminho = tmp_path / nome
    caminho.write_text(conteudo, encoding="utf-8")
    return caminho


def _docx(tmp_path: Path, paragrafos: list[str], nome: str = "reuniao.docx") -> Path:
    documento = docx.Document()
    for texto in paragrafos:
        documento.add_paragraph(texto)
    caminho = tmp_path / nome
    documento.save(str(caminho))
    return caminho


# Layout do Teams: cabeçalho, aviso de início, "Nome   horário" e a fala.
DOCX_TEAMS = [
    "Escolha do portal de chamados",
    "20 de outubro de 2026, 10:00",
    "3min 12s",
    "Ana Luíza Ferreira iniciou a transcrição",
    "Ana Luíza Ferreira   0:03",
    "Bom dia, pessoal.",
    "Ana Luíza Ferreira   0:07",
    "Vamos decidir a ferramenta.",
    "João Pedro Santos   0:11",
    "Eu recomendo o Freshdesk.",
    "",
    "Ana Luíza Ferreira   0:15",
    "Fechado, vamos com ele.",
    "Ana Luíza Ferreira parou a transcrição",
]


# --- .vtt --------------------------------------------------------------------


def test_vtt_vira_nome_e_fala_sem_horarios_identificadores_e_tags(tmp_path):
    texto = importar_teams.converter(_vtt(tmp_path, VTT))

    assert texto == ESPERADO
    assert "-->" not in texto and "<" not in texto and "WEBVTT" not in texto
    assert "1f2e3d4c" not in texto and "NOTE" not in texto


def test_vtt_com_bloco_de_varias_linhas_classe_na_tag_e_entidades(tmp_path):
    conteudo = (
        "WEBVTT\n\n"
        "00:00:01.000 --> 00:00:04.000 align:start\n"
        "<v.loud Márcia Oliveira>Primeira linha\ncom <i>ênfase</i> &amp; continuação\n\n"
        "00:00:05.000 --> 00:00:06.000\n"
        "<v Ana Souza>Certo.</v>\n"
    )

    assert importar_teams.converter(_vtt(tmp_path, conteudo)) == (
        "Márcia Oliveira: Primeira linha com ênfase & continuação\nAna Souza: Certo."
    )


def test_vtt_ignora_blocos_sem_texto(tmp_path):
    conteudo = (
        "WEBVTT\n\n"
        "00:00:01.000 --> 00:00:02.000\n<v Ana Souza>   </v>\n\n"
        "00:00:02.000 --> 00:00:03.000\n<v Bruno Lima>Oi.</v>\n\n"
        "00:00:03.000 --> 00:00:04.000\n"
    )

    assert importar_teams.converter(_vtt(tmp_path, conteudo)) == "Bruno Lima: Oi."


# --- .docx -------------------------------------------------------------------


def test_docx_do_teams_ignora_cabecalho_e_avisos(tmp_path):
    assert importar_teams.converter(_docx(tmp_path, DOCX_TEAMS)) == ESPERADO


def test_docx_com_horario_antes_do_nome_e_fala_em_varios_paragrafos(tmp_path):
    paragrafos = [
        "[00:00:03] Ana Luíza Ferreira",
        "Bom dia, pessoal.",
        "Vamos decidir a ferramenta.",
        "[00:00:11] João Pedro Santos",
        "Eu recomendo o Freshdesk.",
        "[00:00:15] Ana Luíza Ferreira",
        "Fechado, vamos com ele.",
    ]

    assert importar_teams.converter(_docx(tmp_path, paragrafos)) == ESPERADO


def test_docx_no_formato_antigo_com_intervalo_e_nome_sozinho(tmp_path):
    paragrafos = [
        "0:0:3.120 --> 0:0:7.450\nAna Luíza Ferreira\nBom dia, pessoal.",
        "0:0:7.900 --> 0:0:11.200\nAna Luíza Ferreira\nVamos decidir a ferramenta.",
        "0:0:11.800 --> 0:0:15.000\nJoão Pedro Santos\nEu recomendo o Freshdesk.",
        "0:0:15.500 --> 0:0:19.000\nAna Luíza Ferreira\nFechado, vamos com ele.",
    ]

    assert importar_teams.converter(_docx(tmp_path, paragrafos)) == ESPERADO


def test_docx_com_layout_do_teams_nao_trata_dois_pontos_da_fala_como_falante(tmp_path):
    paragrafos = [
        "Reunião: portal de chamados",
        "Ana Souza   0:03",
        "O prazo é: sexta-feira.",
        "Bruno Lima   0:08",
        "Combinado, às 14:00.",
    ]

    assert importar_teams.converter(_docx(tmp_path, paragrafos)) == (
        "Ana Souza: O prazo é: sexta-feira.\nBruno Lima: Combinado, às 14:00."
    )


def test_docx_ja_no_formato_nome_e_fala_e_aceito(tmp_path):
    paragrafos = ["Ana Souza: Bom dia.", "Bruno Lima: Oi.", "Bruno Lima: Tudo certo."]

    assert importar_teams.converter(_docx(tmp_path, paragrafos)) == (
        "Ana Souza: Bom dia.\nBruno Lima: Oi. Tudo certo."
    )


def test_arquivo_que_nao_e_word_vira_erro_claro(tmp_path):
    falso = tmp_path / "reuniao.docx"
    falso.write_text("não sou um docx", encoding="utf-8")

    with pytest.raises(AgenteError, match="como documento do Word"):
        importar_teams.converter(falso)


# --- Junção de falas ---------------------------------------------------------


def test_falas_consecutivas_do_mesmo_falante_viram_uma_linha():
    falas = [
        ("Ana Souza", "Um."),
        ("Ana  Souza ", "Dois."),
        ("Bruno Lima", "Três."),
        ("Ana Souza", "Quatro."),
        ("Ana Souza", "  "),
        ("", "sem falante"),
    ]

    assert importar_teams.juntar_falas(falas) == (
        "Ana Souza: Um. Dois.\nBruno Lima: Três.\nAna Souza: Quatro."
    )


# --- Nomes no formato "Sobrenome, Nome" --------------------------------------


@pytest.mark.parametrize(
    "nome, esperado",
    [
        ("Souza Lima, Maria Eduarda", "Maria Eduarda Souza Lima"),
        ("de Souza Lima,  Maria  Eduarda", "Maria Eduarda de Souza Lima"),
        ("D'Ávila, Ana Clara", "Ana Clara D'Ávila"),
        ("Souza, Ana (Convidado)", "Ana Souza"),
        ("Maria Eduarda de Souza Lima", "Maria Eduarda de Souza Lima"),
        ("Fechado, às", "Fechado, às"),  # vírgula de frase, não de nome
        ("Atendimento - Bruno Carvalho - (EXT)", "Atendimento Bruno Carvalho"),
        ("Carla mendes ", "Carla mendes"),
        ("Bruno Carvalho (Guest)", "Bruno Carvalho"),
        ("Bruno Carvalho [Convidado]", "Bruno Carvalho"),
        ("Ana-Clara Rocha", "Ana-Clara Rocha"),  # hífen de nome composto fica
    ],
)
def test_normalizar_nome(nome, esperado):
    assert importar_teams.normalizar_nome(nome) == esperado


def test_mesmo_nome_com_outra_caixa_usa_o_rotulo_da_primeira_fala():
    falas = [("Carla mendes", "Um."), ("Bruno Lima", "Dois."), ("Carla Mendes ", "Três.")]

    assert importar_teams.juntar_falas(falas) == (
        "Carla mendes: Um.\nBruno Lima: Dois.\nCarla mendes: Três."
    )


# --- Padrões de uma exportação real do Teams (dados sintéticos) -------------

# Nome com " - " e "(EXT)", espaço sobrando antes do ">", blocos gravados fora
# de ordem (o /7-0 depois do /9-0) e falas sobrepostas, sem horas no horário.
VTT_REAL = """﻿WEBVTT

0b1c2d3e-0000-4000-8000-000000000001/5-0
00:00:03.552 --> 00:00:04.752
<v Carla mendes >Bom dia, já está gravando?</v>

0b1c2d3e-0000-4000-8000-000000000001/6-0
00:00:05.632 --> 00:00:06.752
<v Atendimento - Bruno Carvalho - (EXT)>Está, pode começar.</v>

0b1c2d3e-0000-4000-8000-000000000001/9-0
00:00:08.512 --> 00:00:13.305
<v Carla mendes >Então vamos revisar o cronograma
da implantação do portal.</v>

0b1c2d3e-0000-4000-8000-000000000001/7-0
00:00:08.432 --> 00:00:09.152
<v Atendimento - Bruno Carvalho - (EXT)>Combinado.</v>

0b1c2d3e-0000-4000-8000-000000000001/9-1
00:00:13.305 --> 00:00:13.712
<v Carla mendes >Primeiro item.</v>

0b1c2d3e-0000-4000-8000-000000000001/12-0
00:14.512 --> 00:20.000
<v Atendimento - Bruno Carvalho - (EXT)>A homologação termina na sexta.</v>

0b1c2d3e-0000-4000-8000-000000000001/11-0
00:13.900 --> 00:16.100
<v Carla mendes>Ótimo, e a virada?</v>
"""


def test_vtt_com_padroes_do_teams_real_vira_texto_aceito_pelo_guardrail(tmp_path):
    texto = importar_teams.converter(_vtt(tmp_path, VTT_REAL))

    assert texto == (
        "Carla mendes: Bom dia, já está gravando?\n"
        "Atendimento Bruno Carvalho: Está, pode começar. Combinado.\n"
        "Carla mendes: Então vamos revisar o cronograma da implantação do portal. "
        "Primeiro item. Ótimo, e a virada?\n"
        "Atendimento Bruno Carvalho: A homologação termina na sexta."
    )
    assert verificar_transcricao(texto) is None


def test_vtt_com_sobrenome_e_nome_vira_nome_e_sobrenome(tmp_path):
    conteudo = VTT.replace("<v João Pedro Santos>", "<v Santos, João Pedro>")

    assert importar_teams.converter(_vtt(tmp_path, conteudo)) == ESPERADO


def test_docx_com_sobrenome_e_nome_no_cabecalho_do_falante(tmp_path):
    paragrafos = [
        "Souza Lima, Maria Eduarda   0:03",
        "Bom dia, pessoal.",
        "D'Ávila, Ana Clara   0:08",
        "Fechado, às 14:00",
    ]

    assert importar_teams.converter(_docx(tmp_path, paragrafos)) == (
        "Maria Eduarda Souza Lima: Bom dia, pessoal.\n"
        "Ana Clara D'Ávila: Fechado, às 14:00"
    )


def test_nomes_completos_do_teams_passam_no_guardrail_de_entrada(tmp_path):
    conteudo = (
        "WEBVTT\n\n"
        "00:00:01.000 --> 00:00:05.000\n"
        "<v de Souza Lima, Maria Eduarda>Bom dia, vamos começar pela migração.</v>\n\n"
        "00:00:06.000 --> 00:00:09.000\n"
        "<v D'Ávila, Ana Clara>Bom dia. O script de migração está pronto?</v>\n\n"
        "00:00:10.000 --> 00:00:14.000\n"
        "<v de Souza Lima, Maria Eduarda>Está, subi ontem para homologação.</v>\n"
    )

    texto = importar_teams.converter(_vtt(tmp_path, conteudo))

    assert texto.startswith("Maria Eduarda de Souza Lima: Bom dia")
    assert verificar_transcricao(texto) is None


# --- Arquivos vazios ou sem falas --------------------------------------------


@pytest.mark.parametrize(
    "criar",
    [
        lambda tmp: _vtt(tmp, ""),
        lambda tmp: _vtt(tmp, "WEBVTT\n\nNOTE só um comentário\n"),
        lambda tmp: _docx(tmp, []),
        lambda tmp: _docx(tmp, ["Escolha do portal", "20 de outubro de 2026"]),
    ],
    ids=["vtt-vazio", "vtt-sem-falas", "docx-vazio", "docx-so-cabecalho"],
)
def test_arquivo_vazio_ou_sem_falas_vira_erro_claro(tmp_path, criar):
    caminho = criar(tmp_path)

    with pytest.raises(AgenteError, match=f"Nenhuma fala encontrada em {caminho.name}"):
        importar_teams.converter(caminho)


# --- Guardrail e exemplos ----------------------------------------------------


@pytest.mark.parametrize("nome", ["teams_exemplo.vtt", "teams_exemplo.docx"])
def test_exemplos_convertidos_passam_no_guardrail_de_entrada(nome):
    texto = importar_teams.converter(RAIZ / "samples" / nome)

    assert verificar_transcricao(texto) is None
    falantes = {linha.split(":", 1)[0] for linha in texto.splitlines()}
    assert falantes == {"Ana Luíza Ferreira", "João Pedro Santos", "Márcia Oliveira"}


def test_exemplos_vtt_e_docx_geram_o_mesmo_texto():
    vtt = importar_teams.converter(RAIZ / "samples" / "teams_exemplo.vtt")
    docx_ = importar_teams.converter(RAIZ / "samples" / "teams_exemplo.docx")

    assert vtt == docx_


# --- Transcrição salva e CLI -------------------------------------------------


def test_texto_convertido_e_salvo_com_o_nome_do_arquivo(tmp_path):
    pasta = tmp_path / "transcricoes"

    texto = importar_teams.importar_transcricao(_vtt(tmp_path, VTT), pasta=pasta)

    assert texto == ESPERADO
    assert (pasta / "reuniao.txt").read_text(encoding="utf-8") == ESPERADO + "\n"


@pytest.fixture
def cli(tmp_path, monkeypatch):
    """CLI com a análise simulada e a transcrição salva numa pasta temporária."""
    pasta = tmp_path / "transcricoes"
    analises = []

    def analisar_reuniao(texto, arquivo_origem):
        analises.append((texto, arquivo_origem))
        return ATA

    def obter_transcricao(*args, **kwargs):
        raise AssertionError("transcrição do Teams não deve ir para o Gemini")

    monkeypatch.setattr(main, "analisar_reuniao", analisar_reuniao)
    monkeypatch.setattr(main, "obter_transcricao", obter_transcricao)
    monkeypatch.setattr(
        main,
        "importar_transcricao",
        lambda caminho: importar_teams.importar_transcricao(caminho, pasta=pasta),
    )

    def rodar(*argumentos: str) -> int:
        monkeypatch.setattr(sys, "argv", ["main.py", *argumentos])
        return main.main()

    rodar.analises, rodar.pasta = analises, pasta
    return rodar


@pytest.mark.parametrize("extensao", [".vtt", ".VTT", ".docx"])
def test_cli_converte_a_transcricao_do_teams_e_segue_para_a_analise(cli, tmp_path, extensao):
    if extensao.lower() == ".vtt":
        caminho = _vtt(tmp_path, VTT, f"reuniao{extensao}")
    else:
        caminho = _docx(tmp_path, DOCX_TEAMS, f"reuniao{extensao}")

    assert cli(str(caminho)) == 0

    assert cli.analises == [(ESPERADO, caminho.name)]
    assert (cli.pasta / "reuniao.txt").is_file()


def test_cli_explica_arquivo_sem_falas_sem_analisar(cli, tmp_path, capsys):
    assert cli(str(_vtt(tmp_path, "WEBVTT\n"))) == 1

    assert cli.analises == []
    assert "Nenhuma fala encontrada" in capsys.readouterr().err
