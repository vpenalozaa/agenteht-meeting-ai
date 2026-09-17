# AgenteHT

Agente de IA que recebe a transcrição de uma reunião, analisa o conteúdo e
devolve uma **ata estruturada**: resumo, decisões tomadas, tarefas com
responsáveis e prazos, riscos identificados e perguntas em aberto.

A saída é validada com **Pydantic**, garantindo que o resultado do modelo
sempre chegue em um formato previsível e pronto para ser consumido por outros
sistemas (e-mail, Teams, banco de dados, gestores de tarefas).

## Stack

| Camada | Ferramenta |
| --- | --- |
| Linguagem | Python 3.12 |
| LLM | Claude (API Anthropic) |
| Validação de dados | Pydantic |
| Configuração | python-dotenv |

## Estrutura

```
AgenteHT/
├── src/            # código principal do agente
├── samples/        # transcrições de exemplo para teste
├── tests/          # testes automatizados
├── requirements.txt
├── .env.example    # modelo de variáveis de ambiente
└── README.md
```

## Setup

```powershell
# 1. Ativar o ambiente virtual (PowerShell, Windows)
.\venv\Scripts\Activate.ps1

# 2. Instalar as dependências
pip install -r requirements.txt

# 3. Configurar a chave da API
copy .env.example .env
# edite o .env e preencha ANTHROPIC_API_KEY
```

## Roteiro

- **Fase 1** — Núcleo do agente: modelos Pydantic, prompt do *Meeting Analyst*
  e script de linha de comando que gera a ata a partir de um `.txt`.
- **Fase 2** — Agente de verdade com Agents SDK, ferramentas e guardrails.
- **Fase 3** — Automação com n8n, histórico em banco de dados e ata formatada.
- **Fase 4** — Integração com Microsoft Teams via Graph API.
- **Fase 5** — Camada de ação: criar tarefas, consultar SharePoint, follow-ups.
- **Fase 6** — Governança, anonimização de dados sensíveis e documentação.

> Status atual: **Fase 1 — ambiente e estrutura preparados.**
