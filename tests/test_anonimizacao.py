"""Anonimização: detecção de cada tipo de dado, validação de CPF/CNPJ, falsos
positivos, ida e volta, restauração na ata, marcador desconhecido, memória
entre reuniões e o fluxo completo do agente com o modelo simulado.

Todos os dados são fictícios: e-mails @exemplo.com, nomes inventados e
CPF/CNPJ de exemplo (os dígitos verificadores são calculados aqui).
"""

import asyncio
import json
import sys
from pathlib import Path

import pytest
from agents import Agent, OpenAIChatCompletionsModel, RunContextWrapper
from agents.items import ModelResponse
from agents.usage import Usage
from openai.types.responses import (
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
)

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import agent  # noqa: E402
import anonimizacao  # noqa: E402
import auditoria  # noqa: E402
import database  # noqa: E402
import main  # noqa: E402
import tools  # noqa: E402
from anonimizacao import Anonimizador, cnpj_valido, cpf_valido  # noqa: E402
from guardrails import ContextoAnalise, validar_entrada, validar_saida  # noqa: E402
from models import Ata, Decisao, PerguntaAberta, Risco, Tarefa  # noqa: E402
from prompt import INSTRUCAO_ANONIMIZACAO  # noqa: E402


def _cpf(base9: str, formatado: bool = True) -> str:
    """CPF de teste com dígitos verificadores válidos, gerado a partir de 9 dígitos."""
    numeros = [int(d) for d in base9]
    for tamanho in (9, 10):
        soma = sum(n * p for n, p in zip(numeros, range(tamanho + 1, 1, -1)))
        numeros.append(soma * 10 % 11 % 10)
    texto = "".join(map(str, numeros))
    return f"{texto[:3]}.{texto[3:6]}.{texto[6:9]}-{texto[9:]}" if formatado else texto


def _cnpj(base12: str, formatado: bool = True) -> str:
    """CNPJ de teste com dígitos verificadores válidos, gerado a partir de 12 dígitos."""
    numeros = [int(d) for d in base12]
    for pesos in ([5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2], [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]):
        resto = sum(n * p for n, p in zip(numeros, pesos)) % 11
        numeros.append(0 if resto < 2 else 11 - resto)
    t = "".join(map(str, numeros))
    return f"{t[:2]}.{t[2:5]}.{t[5:8]}/{t[8:12]}-{t[12:]}" if formatado else t


CPF = _cpf("111444777")  # 111.444.777-35, exemplo clássico de CPF de teste  # verificar-segredos: ficticio
CNPJ = _cnpj("112223330001")  # 11.222.333/0001-81, exemplo clássico de CNPJ de teste  # verificar-segredos: ficticio
EMAIL = "ana.souza@exemplo.com"
TELEFONE = "(11) 98765-4321"  # verificar-segredos: ficticio
TERMO = "Cliente Fictício Alfa"

TRANSCRICAO = f"""\
Ana Souza: Bom dia. Hoje vamos tratar do {TERMO}. Meu e-mail é {EMAIL}.
Bruno Lima: Certo, Ana. Meu telefone é {TELEFONE} e o CPF do contrato é {CPF}.
Ana Souza: O CNPJ da fornecedora é {CNPJ}. Bruno, revise a tarefa #12 até 25/09.
Bruno Lima: Combinado. A banana do lanche chega às 10:05.
"""
VALORES_REAIS = ["Ana", "Souza", "Bruno", "Lima", EMAIL, "98765", CPF, CNPJ, "Fictício Alfa"]


def _sem_valores_reais(texto: str, extras=()) -> None:
    for valor in [*VALORES_REAIS, *extras]:
        assert valor not in texto, f"valor real vazou: {valor[:3]}..."


# ── Validação de CPF e CNPJ ───────────────────────────────────────────────


def test_cpf_e_cnpj_de_exemplo_sao_validos():
    assert CPF == "111.444.777-35" and cpf_valido(CPF) and cpf_valido(_cpf("111444777", False))  # verificar-segredos: ficticio
    assert CNPJ == "11.222.333/0001-81" and cnpj_valido(CNPJ) and cnpj_valido(_cnpj("112223330001", False))  # verificar-segredos: ficticio


@pytest.mark.parametrize("numero", ["111.444.777-36", "111.111.111-11", "123.456.789-00", "1114447773"])
def test_cpf_invalido(numero):
    assert not cpf_valido(numero)


@pytest.mark.parametrize("numero", ["11.222.333/0001-82", "00.000.000/0000-00", "11222333000180"])
def test_cnpj_invalido(numero):
    assert not cnpj_valido(numero)


# ── Cada tipo de dado ─────────────────────────────────────────────────────


def test_email_vira_marcador_estavel_sem_diferenciar_caixa():
    a = Anonimizador()
    texto = a.anonimizar(f"Escreva para {EMAIL} ou {EMAIL.upper()}; cópia para bia@exemplo.com.")
    assert texto == "Escreva para [EMAIL_1] ou [EMAIL_1]; cópia para [EMAIL_2]."


@pytest.mark.parametrize(
    "telefone",
    ["(11) 98765-4321", "11 98765-4321", "+55 11 98765-4321", "+55 (11) 98765-4321",  # verificar-segredos: ficticio
     "+5511987654321", "11987654321", "98765-4321", "3456-7890", "(21) 3456-7890"],  # verificar-segredos: ficticio
)
def test_telefones_brasileiros_com_e_sem_ddd(telefone):
    assert Anonimizador().anonimizar(f"Ligue no {telefone} amanhã.") == "Ligue no [TELEFONE_1] amanhã."


def test_mesmo_telefone_em_formatos_diferentes_tem_o_mesmo_marcador():
    a = Anonimizador()
    assert a.anonimizar("+55 (11) 98765-4321 e 11 98765-4321") == "[TELEFONE_1] e [TELEFONE_1]"  # verificar-segredos: ficticio


@pytest.mark.parametrize("cpf", [CPF, _cpf("111444777", False), _cpf("529982247")])
def test_cpf_valido_vira_marcador(cpf):
    assert Anonimizador().anonimizar(f"CPF {cpf}.") == "CPF [CPF_1]."


@pytest.mark.parametrize("cnpj", [CNPJ, _cnpj("112223330001", False)])
def test_cnpj_valido_vira_marcador(cnpj):
    assert Anonimizador().anonimizar(f"CNPJ {cnpj}.") == "CNPJ [CNPJ_1]."


@pytest.mark.parametrize("texto", ["CPF 111.444.777-36.", "CNPJ 11.222.333/0001-82."])
def test_documento_com_digito_errado_nao_e_mascarado(texto):
    assert Anonimizador().anonimizar(texto) == texto


def test_participantes_vem_do_formato_nome_fala():
    assert anonimizacao.participantes(TRANSCRICAO) == ["Ana Souza", "Bruno Lima"]


def test_nome_completo_e_primeiro_nome_viram_o_mesmo_marcador():
    a = Anonimizador.para_transcricao(TRANSCRICAO)
    texto = a.anonimizar("Ana Souza falou com Bruno. ANA e bruno lima concordaram; ána também.")
    assert texto == "[PESSOA_1] falou com [PESSOA_2]. [PESSOA_1] e [PESSOA_2] concordaram; [PESSOA_1] também."


def test_nome_sem_acento_ou_com_acento_diferente_casa():
    a = Anonimizador(pessoas=["Júlia Antônia"])
    assert a.anonimizar("julia antonia e JÚLIA") == "[PESSOA_1] e [PESSOA_1]"


@pytest.mark.parametrize("texto", ["Banana", "Mariana", "Anabela", "Bananas e anagramas", "Brunoso"])
def test_nome_so_casa_palavra_inteira(texto):
    a = Anonimizador(pessoas=["Ana Souza", "Bruno Lima"])
    assert a.anonimizar(texto) == texto


def test_sobrenome_sozinho_nao_e_mascarado():
    """Só o nome completo e o primeiro nome viram marcador (limitação documentada)."""
    a = Anonimizador(pessoas=["Bruno Lima"])
    assert a.anonimizar("Falei com o Lima.") == "Falei com o Lima."


def test_primeiro_nome_ambiguo_ganha_marcador_proprio():
    a = Anonimizador(pessoas=["Ana Souza", "Ana Lima"])
    texto = a.anonimizar("Ana Souza, Ana Lima e Ana")
    assert texto == "[PESSOA_1], [PESSOA_2] e [PESSOA_3]"
    assert a.restaurar("[PESSOA_3]") == "Ana"


def test_termos_sensiveis_do_arquivo(tmp_path):
    anonimizacao.ARQUIVO_TERMOS.parent.mkdir(parents=True, exist_ok=True)
    anonimizacao.ARQUIVO_TERMOS.write_text(
        "# comentário\n\nCliente Fictício Alfa\nProjeto Netuno\n", encoding="utf-8"
    )
    termos = anonimizacao.carregar_termos()
    assert termos == ["Cliente Fictício Alfa", "Projeto Netuno"]

    a = Anonimizador(termos=termos)
    assert a.anonimizar("cliente ficticio alfa e o PROJETO NETUNO") == "[TERMO_1] e o [TERMO_2]"


def test_sem_arquivo_de_termos_a_lista_e_vazia():
    assert anonimizacao.carregar_termos() == []


# ── Falsos positivos ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "texto",
    [
        "Entrega em 25/09.",
        "Entrega em 25/09/2026.",
        "Reunião de 2026-09-16.",
        "Revise a tarefa #12 e a tarefa 345.",
        "A release 2.4 sai às 10:05.",
        "Orçamento de R$ 1.500.000,00.",
        "Planejamento 2025-2026.",
        "CEP 01310-100.",
        "Versão 3.10.2 do sistema.",
        "Ticket 123456 aberto.",
        "Número 12345678900 sem formato de CPF válido.",
    ],
)
def test_textos_que_nao_sao_dado_pessoal_ficam_como_estao(texto):
    assert Anonimizador(pessoas=["Ana Souza"]).anonimizar(texto) == texto


# ── Ida e volta ───────────────────────────────────────────────────────────


def test_ida_e_volta_preserva_o_texto():
    texto = (
        f"Ana: escreva para {EMAIL}, ligue no {TELEFONE}.\n"
        f"Bruno: CPF {CPF}, CNPJ {CNPJ}, cliente {TERMO}.\n"
        "Ana: a tarefa #12 vence em 25/09. Bruno confirma?\n"
    )
    a = Anonimizador.para_transcricao(texto, termos=[TERMO])
    anonimo = a.anonimizar(texto)
    _sem_valores_reais(anonimo)
    assert a.restaurar(anonimo) == texto


def test_primeiro_nome_volta_como_nome_completo():
    """O marcador é da pessoa: "Ana" volta como "Ana Souza" (o nome da fala)."""
    a = Anonimizador(pessoas=["Ana Souza"])
    assert a.restaurar(a.anonimizar("Fala, Ana.")) == "Fala, Ana Souza."


def test_restaura_todos_os_campos_da_ata():
    a = Anonimizador.para_transcricao(TRANSCRICAO, termos=[TERMO])
    a.anonimizar(TRANSCRICAO)
    ata = Ata(
        tipo_reuniao="Alinhamento com [TERMO_1]",
        data_reuniao="16/09/2026",
        resumo="[PESSOA_1] e [PESSOA_2] trataram do [TERMO_1].",
        decisoes=[Decisao(decisao="Usar o CNPJ [CNPJ_1]", contexto="Pedido de [PESSOA_1]")],
        tarefas=[Tarefa(tarefa="Ligar para [TELEFONE_1]", responsavel="[PESSOA_2]",
                        prazo="até [PESSOA_1] avisar")],
        riscos=[Risco(descricao="CPF [CPF_1] exposto", severidade="Alta")],
        perguntas_abertas=[PerguntaAberta(pergunta="[PESSOA_1] responde em [EMAIL_1]?")],
    )

    assert a.restaurar_modelo(ata) == set()

    assert ata.tipo_reuniao == f"Alinhamento com {TERMO}"
    assert ata.resumo == f"Ana Souza e Bruno Lima trataram do {TERMO}."
    assert ata.decisoes[0].decisao == f"Usar o CNPJ {CNPJ}"
    assert ata.decisoes[0].contexto == "Pedido de Ana Souza"
    assert ata.tarefas[0].tarefa == f"Ligar para {TELEFONE}"
    assert ata.tarefas[0].responsavel == "Bruno Lima"
    assert ata.tarefas[0].prazo == "até Ana Souza avisar"
    assert ata.riscos[0].descricao == f"CPF {CPF} exposto"
    assert ata.perguntas_abertas[0].pergunta == f"Ana Souza responde em {EMAIL}?"
    assert not anonimizacao.MARCADOR.search(ata.model_dump_json())


def test_marcador_desconhecido_fica_e_e_registrado():
    a = Anonimizador(pessoas=["Ana Souza"])
    ata = Ata(tipo_reuniao="Daily", resumo="[PESSOA_1] e [PESSOA_9] falaram de [EMAIL_3].")

    assert a.restaurar_modelo(ata) == {"[PESSOA_9]", "[EMAIL_3]"}
    assert ata.resumo == "Ana Souza e [PESSOA_9] falaram de [EMAIL_3]."
    assert a.resumo_para_auditoria()["marcadores_desconhecidos"] == 2


# ── Privacidade do mapeamento ─────────────────────────────────────────────


def test_repr_e_resumo_nunca_mostram_valores():
    a = Anonimizador.para_transcricao(TRANSCRICAO, termos=[TERMO])
    a.anonimizar(TRANSCRICAO)

    for texto in (repr(a), str(a), json.dumps(a.resumo_para_auditoria()), a.descrever_contagem()):
        _sem_valores_reais(texto)
        assert "[PESSOA_1]" not in texto


def test_descricao_da_contagem_por_tipo():
    a = Anonimizador.para_transcricao(TRANSCRICAO, termos=[TERMO])
    a.anonimizar(TRANSCRICAO)
    assert a.descrever_contagem() == (
        "11 dados mascarados: 1 e-mail, 1 telefone, 1 CPF, 1 CNPJ, 1 termo sensível, "
        "6 menções a pessoas"
    )
    assert Anonimizador().descrever_contagem() == "nenhum dado pessoal detectado na transcrição"


def test_instrucao_limita_a_regra_aos_valores_e_mantem_a_analise_normal():
    """A instrução tem as duas partes: (1) não adivinhar vale só para os valores
    por trás dos marcadores; (2) severidade dos riscos e o resto seguem normais."""
    texto = " ".join(INSTRUCAO_ANONIMIZACAO.split()).casefold()

    # 1. Escopo da regra: só os valores por trás dos marcadores.
    assert "vale só para os valores por trás dos marcadores" in texto
    for tipo in ("nomes", "e-mails", "telefones", "documentos"):
        assert tipo in texto
    assert "não tente adivinhar nem reconstruir esses valores" in texto

    # 2. O resto da análise continua normal, com a severidade citada expressamente.
    assert "não muda o resto da análise" in texto
    assert "estime a severidade dos riscos" in texto
    assert "exatamente como faria sem marcadores" in texto
    assert "'baixa', 'média' ou 'alta'" in texto

    # A frase genérica que podia inibir estimativas não existe mais.
    assert "não tente adivinhar os valores e" not in texto


def test_anonimizacao_desligada_por_padrao(monkeypatch):
    assert anonimizacao.anonimizacao_ligada() is False
    monkeypatch.setenv("AGENTEHT_ANONIMIZAR", "1")
    assert anonimizacao.anonimizacao_ligada() is True


# ── Guardrails ────────────────────────────────────────────────────────────


def _contexto_anonimizado() -> ContextoAnalise:
    contexto = ContextoAnalise(transcricao=TRANSCRICAO.strip())
    contexto.anonimizador = Anonimizador.para_transcricao(contexto.transcricao, termos=[TERMO])
    contexto.transcricao_anonimizada = contexto.anonimizador.anonimizar(contexto.transcricao)
    return contexto


def test_guardrail_de_entrada_valida_o_texto_original():
    contexto = _contexto_anonimizado()
    resultado = asyncio.run(
        validar_entrada.run(Agent(name="t"), contexto.transcricao_anonimizada, RunContextWrapper(context=contexto))
    )
    assert resultado.output.tripwire_triggered is False


def test_guardrail_de_saida_restaura_antes_de_corrigir(capsys):
    contexto = _contexto_anonimizado()
    ata = Ata(
        tipo_reuniao="Daily", resumo="Resumo de [PESSOA_1].",
        tarefas=[Tarefa(tarefa="A", responsavel="[PESSOA_2]"), Tarefa(tarefa="B", responsavel="[PESSOA_7]")],
    )

    asyncio.run(validar_saida.run(RunContextWrapper(context=contexto), Agent(name="t"), ata))

    assert ata.resumo == "Resumo de Ana Souza."
    assert ata.tarefas[0].responsavel == "Bruno Lima"  # restaurado e presente na transcrição
    assert ata.tarefas[1].responsavel is None  # marcador desconhecido: o guardrail anula
    erro = capsys.readouterr().err
    assert "1 marcador(es) sem correspondência ([PESSOA_7])" in erro
    _sem_valores_reais(erro.replace("Responsável '[PESSOA_7]'", ""))


# ── Memória entre reuniões ────────────────────────────────────────────────


def _reuniao_antiga() -> None:
    """Ata antiga aprovada, com a transcrição dela salva (para achar os falantes)."""
    database.PASTAS_TRANSCRICOES[0].mkdir(parents=True, exist_ok=True)
    (database.PASTAS_TRANSCRICOES[0] / "antiga.txt").write_text(
        "Diego Rocha: Abrimos o projeto com o Cliente Fictício Alfa.\n"
        "Carla Mendes: Eu cuido do contrato.\n", encoding="utf-8",
    )
    database.salvar_ata(
        Ata(
            tipo_reuniao="Kickoff",
            data_reuniao="01/09/2026",
            resumo=f"Diego Rocha abriu o projeto do {TERMO}; contato carla.mendes@exemplo.com.",
            tarefas=[Tarefa(tarefa="Revisar contrato do Cliente Fictício Alfa", responsavel="Carla Mendes")],
        ),
        "antiga.txt",
    )


def test_busca_traduz_o_termo_e_anonimiza_o_resultado(monkeypatch):
    _reuniao_antiga()
    buscados = []
    original = tools.buscar_atas_por_palavra_chave
    monkeypatch.setattr(tools, "buscar_atas_por_palavra_chave", lambda t: buscados.append(t) or original(t))
    a = Anonimizador.para_transcricao(TRANSCRICAO, termos=[TERMO])
    a.anonimizar(TRANSCRICAO)

    resultado = tools._buscar_reuniao_anterior("[TERMO_1]", TRANSCRICAO, a)

    assert buscados == [TERMO]  # o banco local recebe o valor real
    _sem_valores_reais(resultado, ["Diego", "Rocha", "Carla", "Mendes", "carla.mendes@"])
    assert "[TERMO_1]" in resultado and "[EMAIL_" in resultado
    assert "[PESSOA_3]" in resultado  # nomes da ata antiga ganham marcadores novos
    restaurado = a.restaurar(resultado)
    assert "Carla Mendes" in restaurado and "Diego Rocha" in restaurado and TERMO in restaurado
    assert a.consultas_historico == 1 and a.ocorrencias_historico
    assert a.ocorrencias["PESSOA"] == 6  # a contagem da transcrição não muda


def test_busca_sem_resultado_nao_vaza_o_termo_real():
    a = Anonimizador(termos=[TERMO])
    resultado = tools._buscar_reuniao_anterior("[TERMO_1]", TRANSCRICAO, a)
    assert "[TERMO_1]" in resultado and "Fictício" not in resultado


def test_sem_anonimizacao_a_busca_segue_igual():
    _reuniao_antiga()
    resultado = tools._buscar_reuniao_anterior(TERMO, TRANSCRICAO)
    assert "Carla Mendes" in resultado


# ── Fluxo completo do agente (modelo simulado) ────────────────────────────


def _resposta(conteudo) -> ModelResponse:
    if isinstance(conteudo, Ata):
        saida = ResponseOutputMessage(
            id="msg_1", type="message", role="assistant", status="completed",
            content=[ResponseOutputText(type="output_text", text=conteudo.model_dump_json(), annotations=[])],
        )
    else:
        saida = ResponseFunctionToolCall(
            id="fc_1", call_id="call_1", type="function_call",
            name="buscar_reuniao_anterior", arguments=json.dumps({"termo": conteudo}),
        )
    return ModelResponse(output=[saida], usage=Usage(), response_id=None)


ATA_DO_MODELO = Ata(
    tipo_reuniao="Alinhamento com cliente",
    resumo="[PESSOA_1] e [PESSOA_2] trataram do [TERMO_1]; contato [EMAIL_1].",
    tarefas=[Tarefa(tarefa="Ligar para [TELEFONE_1]", responsavel="[PESSOA_2]")],
    riscos=[Risco(descricao="Dados do CPF [CPF_1] e do CNPJ [CNPJ_1]", severidade="Média")],
)


@pytest.fixture
def modelo(monkeypatch):
    """Modelo simulado: 1ª chamada busca no histórico, 2ª devolve a ata com marcadores."""
    chamadas = []
    roteiro = ["[TERMO_1]", ATA_DO_MODELO]

    async def get_response(self, system_instructions, *args, **kwargs):
        entrada = kwargs.get("input", args[0] if args else None)
        chamadas.append({"instrucoes": system_instructions,
                         "entrada": json.dumps(entrada, ensure_ascii=False, default=str)})
        return _resposta(roteiro.pop(0) if roteiro else ATA_DO_MODELO)

    monkeypatch.setattr(OpenAIChatCompletionsModel, "get_response", get_response)
    monkeypatch.setattr(agent, "carregar_api_key", lambda: "chave-de-teste")
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    return chamadas


def test_fluxo_completo_nada_real_chega_ao_modelo_e_a_ata_volta_restaurada(modelo, capsys):
    _arquivo_de_termos()
    _reuniao_antiga()

    ata = agent.analisar_reuniao(TRANSCRICAO, arquivo_origem="reuniao.txt", anonimizar=True)

    # 1. Nada real saiu: nem da transcrição, nem da reunião antiga (resultado da tool).
    assert len(modelo) == 2
    for chamada in modelo:
        _sem_valores_reais(chamada["entrada"], ["Diego", "Carla", "Mendes", "carla.mendes@"])
        assert INSTRUCAO_ANONIMIZACAO.strip() in chamada["instrucoes"]
    assert "[PESSOA_1]:" in modelo[0]["entrada"]

    # 2. A ata volta com os valores reais e passa pelos guardrails.
    assert ata.resumo == f"Ana Souza e Bruno Lima trataram do {TERMO}; contato {EMAIL}."
    assert ata.tarefas[0].responsavel == "Bruno Lima"
    assert ata.tarefas[0].tarefa == f"Ligar para {TELEFONE}"
    assert ata.riscos[0].descricao == f"Dados do CPF {CPF} e do CNPJ {CNPJ}"

    # 3. O terminal mostra só contagens.
    saida = capsys.readouterr().out
    assert "🔒  Anonimização: 11 dados mascarados" in saida
    _sem_valores_reais(saida.split("🔒", 1)[1].splitlines()[0])

    # 4. A ata salva tem os valores reais e nenhum marcador.
    [registro] = [a for a in database.listar_atas() if a.arquivo_origem == "reuniao.txt"]
    assert registro.ata.resumo == ata.resumo


def _arquivo_de_termos() -> None:
    anonimizacao.ARQUIVO_TERMOS.parent.mkdir(parents=True, exist_ok=True)
    anonimizacao.ARQUIVO_TERMOS.write_text(TERMO + "\n", encoding="utf-8")


def test_mapeamento_nunca_e_persistido_nem_logado(modelo):
    _arquivo_de_termos()
    agent.analisar_reuniao(TRANSCRICAO, arquivo_origem="reuniao.txt", anonimizar=True)

    # Nenhum arquivo gerado (banco, logs, backups) guarda um marcador: sem
    # marcador não há como reconstruir o par marcador ↔ valor.
    pasta = database.DB_PATH.parent
    for arquivo in pasta.rglob("*"):
        if arquivo.is_file():
            conteudo = arquivo.read_bytes().decode("utf-8", errors="ignore")
            assert not anonimizacao.MARCADOR.search(conteudo), arquivo.name

    [evento] = auditoria.listar(evento=auditoria.ANONIMIZACAO_APLICADA)
    assert evento.detalhes["ocorrencias"] == {"email": 1, "telefone": 1, "cpf": 1, "cnpj": 1, "termo": 1, "pessoa": 6}
    assert evento.detalhes["consultas_historico"] == 1
    _sem_valores_reais(json.dumps(evento.detalhes, ensure_ascii=False))


def test_sem_anonimizar_o_modelo_recebe_o_texto_original(modelo):
    agent.analisar_reuniao(TRANSCRICAO, arquivo_origem="reuniao.txt")

    assert "Ana Souza:" in modelo[0]["entrada"]
    assert INSTRUCAO_ANONIMIZACAO.strip() not in modelo[0]["instrucoes"]
    assert auditoria.listar(evento=auditoria.ANONIMIZACAO_APLICADA) == []


# ── CLI ───────────────────────────────────────────────────────────────────


@pytest.fixture
def cli(tmp_path, monkeypatch):
    recebido = {}

    def analisar(texto, arquivo_origem="<sem arquivo>", **kwargs):
        recebido.update(kwargs, texto=texto)
        return Ata(tipo_reuniao="Daily", resumo="R")

    monkeypatch.setattr(main, "analisar_reuniao", analisar)
    monkeypatch.setattr(main, "obter_transcricao", lambda caminho, retranscrever=False: TRANSCRICAO)
    monkeypatch.setenv("AGENTEHT_REVISAO", "0")
    return recebido


def _rodar(monkeypatch, tmp_path, nome, *opcoes):
    arquivo = tmp_path / nome
    arquivo.write_bytes(TRANSCRICAO.encode("utf-8"))
    monkeypatch.setattr(sys, "argv", ["main.py", str(arquivo), *opcoes])
    return main.main()


@pytest.mark.parametrize("nome", ["reuniao.mp3", "reuniao.mp4"])
def test_aviso_para_audio_e_video_com_anonimizacao(cli, monkeypatch, tmp_path, capsys, nome):
    assert _rodar(monkeypatch, tmp_path, nome, "--anonimizar") == 0
    erro = capsys.readouterr().err
    assert "ARQUIVO ORIGINAL" in erro and "só para a análise do texto" in erro
    assert cli["anonimizar"] is True


def test_sem_anonimizar_nao_ha_aviso_de_audio(cli, monkeypatch, tmp_path, capsys):
    _rodar(monkeypatch, tmp_path, "reuniao.mp3")
    assert "ARQUIVO ORIGINAL" not in capsys.readouterr().err
    assert "anonimizar" not in cli


def test_texto_com_anonimizar_nao_tem_aviso_de_audio(cli, monkeypatch, tmp_path, capsys):
    _rodar(monkeypatch, tmp_path, "reuniao.txt", "--anonimizar")
    assert "ARQUIVO ORIGINAL" not in capsys.readouterr().err
    assert cli["anonimizar"] is True


def test_variavel_de_ambiente_liga_a_anonimizacao(cli, monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTEHT_ANONIMIZAR", "1")
    _rodar(monkeypatch, tmp_path, "reuniao.txt")
    assert cli["anonimizar"] is True
