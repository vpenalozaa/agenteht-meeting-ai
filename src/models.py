"""Modelos Pydantic da ata de reunião produzida pelo agente.

As descrições de cada campo são enviadas ao modelo de IA como parte do schema
de saída, então elas funcionam como instrução de preenchimento.
"""

from enum import StrEnum

from pydantic import BaseModel, Field

from datas import data_iso, formatar_br


class StatusTarefa(StrEnum):
    """Estado de uma tarefa registrada no banco.

    Não faz parte da `Tarefa` gerada pelo agente: quem decide o status é
    quem acompanha a tarefa depois da reunião, não o modelo.
    """

    PENDENTE = "pendente"
    EM_ANDAMENTO = "em_andamento"
    CONCLUIDA = "concluida"
    CANCELADA = "cancelada"


class Decisao(BaseModel):
    """Uma decisão efetivamente tomada durante a reunião."""

    decisao: str = Field(
        description="A decisão tomada, em uma frase objetiva e no passado. "
        "Registre apenas o que foi de fato decidido, não o que foi apenas discutido."
    )
    contexto: str | None = Field(
        default=None,
        description="Breve justificativa ou motivo por trás da decisão, se a "
        "transcrição deixar claro. Deixe null se não houver contexto explícito.",
    )


class Tarefa(BaseModel):
    """Um item de ação acordado na reunião."""

    tarefa: str = Field(
        description="A ação a ser executada, começando por um verbo no infinitivo "
        "(ex: 'Revisar o contrato do fornecedor')."
    )
    responsavel: str | None = Field(
        default=None,
        description="Nome da pessoa responsável pela tarefa, exatamente como citada "
        "na transcrição. Deixe null se ninguém foi nomeado ou se a atribuição foi "
        "vaga (ex: 'alguém precisa ver isso'). Nunca adivinhe um responsável.",
    )
    prazo: str | None = Field(
        default=None,
        description="Prazo da tarefa como foi dito na reunião, preservando a forma "
        "original (ex: '12/03', 'sexta-feira', 'semana que vem'). Deixe null se "
        "nenhum prazo foi mencionado. Este campo guarda o texto original; a "
        "data calculada vai em prazo_data.",
    )
    prazo_data: str | None = Field(
        default=None,
        description="O prazo convertido em data real, no formato ISO 'AAAA-MM-DD', "
        "calculado a partir da data da reunião (ex: reunião em 2026-09-16, "
        "quarta-feira, e prazo 'sexta' → '2026-09-18'). Deixe null se não houver "
        "prazo, se o prazo for vago demais para virar um dia ('em breve', 'quando "
        "der') ou se a data da reunião for desconhecida e o prazo não trouxer dia, "
        "mês e ano. Nunca invente uma data.",
    )

    def prazo_exibicao(self) -> str | None:
        """Prazo para exibir: o texto original com a data ao lado, ex.
        'sexta-feira (18/09/2026)'. None se não houver prazo."""
        data = data_iso(self.prazo_data)
        if data is None:
            return self.prazo
        data_br = formatar_br(data)
        if not self.prazo or self.prazo.strip() == data_br:
            return data_br
        return f"{self.prazo} ({data_br})"


class Risco(BaseModel):
    """Um risco ou ponto de atenção levantado na reunião."""

    descricao: str = Field(
        description="O risco, bloqueio ou ponto de atenção identificado, "
        "em uma frase objetiva."
    )
    severidade: str | None = Field(
        default=None,
        description="Severidade estimada do risco: 'Baixa', 'Média' ou 'Alta'. "
        "Deixe null se a transcrição não der elementos para estimar.",
    )


class PerguntaAberta(BaseModel):
    """Uma dúvida levantada que ficou sem resposta na reunião."""

    pergunta: str = Field(
        description="A pergunta que foi levantada e não foi respondida até o fim "
        "da reunião, formulada como pergunta direta."
    )


class Ata(BaseModel):
    """Ata estruturada gerada a partir da transcrição de uma reunião."""

    tipo_reuniao: str = Field(
        description="Classificação curta do tipo de reunião (ex: 'Daily', "
        "'Planejamento de sprint', 'Alinhamento com cliente', 'Retrospectiva')."
    )
    data_reuniao: str | None = Field(
        default=None,
        description="Data em que a reunião aconteceu, somente se estiver mencionada "
        "na transcrição (ex: cabeçalho 'Data: 16/09/2026', 'reunião de 16/09', "
        "'hoje é dia 16'). Registre na forma em que aparece no texto, sem inventar "
        "ano ou mês ausentes. Deixe null se a transcrição não mencionar a data.",
    )
    resumo: str = Field(
        description="Resumo executivo da reunião em 3 a 5 frases, cobrindo o "
        "objetivo do encontro e os principais pontos tratados."
    )
    decisoes: list[Decisao] = Field(
        default_factory=list,
        description="Lista de decisões tomadas. Retorne lista vazia se nenhuma "
        "decisão foi fechada na reunião.",
    )
    tarefas: list[Tarefa] = Field(
        default_factory=list,
        description="Lista de tarefas e itens de ação acordados. Retorne lista "
        "vazia se nenhuma tarefa foi definida.",
    )
    riscos: list[Risco] = Field(
        default_factory=list,
        description="Lista de riscos e pontos de atenção levantados. Retorne "
        "lista vazia se nenhum risco foi mencionado.",
    )
    perguntas_abertas: list[PerguntaAberta] = Field(
        default_factory=list,
        description="Lista de perguntas que ficaram sem resposta. Retorne lista "
        "vazia se todas as dúvidas foram resolvidas na reunião.",
    )
