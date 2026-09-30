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
| Framework de agente | OpenAI Agents SDK (`openai-agents`) |
| LLM | Gemini, via endpoint compatível com a API da OpenAI |
| Validação de dados | Pydantic |
| Configuração | python-dotenv |
| Testes | pytest |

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
# edite o .env e preencha GEMINI_API_KEY
```

## Como rodar

1. **Ative o ambiente virtual** (PowerShell, Windows):

   ```powershell
   .\venv\Scripts\Activate.ps1
   ```

2. **Configure a chave do Gemini** no arquivo `.env` na raiz do projeto
   (nunca no `.env.example`, que é versionado). Gere uma chave gratuita em
   <https://aistudio.google.com/apikey>:

   ```
   GEMINI_API_KEY=sua_chave_aqui
   ```

3. **Rode o agente** passando uma transcrição em `.txt` (UTF-8):

   ```powershell
   python src/main.py samples/<arquivo>.txt
   ```

   Exemplos incluídos: `reuniao_exemplo.txt`, `reuniao_confusa.txt` e
   `reuniao_sem_tarefas.txt`.

4. **Rode os testes**:

   ```powershell
   python -m pytest tests
   ```

### Limites do plano gratuito do Gemini

O plano gratuito permite cerca de **20 requisições por dia por modelo**.
Quando a cota acaba, o agente avisa na hora (sem tentar de novo). Como a cota
é por modelo, basta trocar o modelo no `.env` para continuar:

```
GEMINI_MODEL=gemini-3.6-flash
```

O modelo padrão é `gemini-3.8-flash`. Em erros temporários (503 de sobrecarga
ou 429 de limite por minuto), o agente tenta de novo automaticamente até 5
vezes.

### Guardrails

- **Entrada:** antes de qualquer chamada à API, o agente recusa textos que não
  parecem uma transcrição de reunião (vazios, com menos de 100 caracteres ou
  sem falas no formato `Nome: fala` de ao menos 2 pessoas).
- **Saída:** se o modelo atribuir uma tarefa a alguém cujo nome não aparece na
  transcrição (possível alucinação), o responsável é definido como `null` e um
  aviso é exibido no console. A ata segue e é salva normalmente.

## Limitações conhecidas

- **Formato da transcrição:** o guardrail de entrada assume falas no formato
  `Nome: fala` (com horário e papel opcionais, ex: `[10:01] Camila (PO): ...`).
  Ainda não há suporte ao formato **VTT** usado pelo Microsoft Teams
  (`<v Nome>fala</v>`); transcrições nesse formato são recusadas. Isso será
  tratado na **Fase 4**, junto com a integração com o Teams.
- **Cota do plano gratuito:** veja [Limites do plano gratuito do
  Gemini](#limites-do-plano-gratuito-do-gemini). Cada ata pode usar mais de
  uma requisição (buscas no histórico + geração da ata).

## Roteiro

- ✅ **Fase 1** — Núcleo do agente: modelos Pydantic, prompt do *Meeting Analyst*
  e script de linha de comando que gera a ata a partir de um `.txt`. *(concluída)*
- ✅ **Fase 2** — Agente de verdade com Agents SDK, ferramentas e guardrails.
  *(concluída)*
  - ✅ Agent com tool de histórico (`buscar_reuniao_anterior`) e histórico
    local em `data/agenteht.db` (SQLite). *(concluída)*
  - ✅ Guardrails de entrada (é transcrição de reunião?) e de saída
    (responsáveis existem na transcrição?). *(concluída)*
- **Fase 3** — Automação com n8n, histórico em banco de dados e ata formatada.
- **Fase 4** — Integração com Microsoft Teams via Graph API.
- **Fase 5** — Camada de ação: criar tarefas, consultar SharePoint, follow-ups.
- **Fase 6** — Governança, anonimização de dados sensíveis e documentação.

> Status atual: **Fase 2 concluída — Agent com tool de histórico e guardrails.**
