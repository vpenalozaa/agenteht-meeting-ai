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

   Para também gerar a ata em **HTML**, acrescente `--html`:

   ```powershell
   python src/main.py samples/reuniao_exemplo.txt --html
   ```

   A ata é impressa no terminal como sempre e, além disso, salva em
   `output/` (pasta criada na primeira vez e fora do controle de versão),
   num arquivo com o nome da transcrição e a data e hora da geração, por
   exemplo `output/ata_reuniao_exemplo_20260930_1432.html`. O arquivo é
   autocontido (CSS embutido), então pode ser aberto no navegador ou
   enviado por e-mail. `python src/main.py --help` lista as opções.

4. **Rode os testes**:

   ```powershell
   python -m pytest tests
   ```

### Limites do plano gratuito do Gemini

O plano gratuito permite cerca de **20 requisições por dia por modelo**.
Como a cota é por modelo, o agente **troca de modelo sozinho** em vez de
parar. A ordem é:

1. `gemini-3.8-flash` (padrão, ou o que estiver em `GEMINI_MODEL` no `.env`)
2. `gemini-3.6-flash`
3. `gemini-3.5-flash`
4. `gemini-3.5-flash-lite`
5. `gemini-3-flash-preview`

A troca acontece em dois casos:

- **Cota diária esgotada:** passa para o próximo modelo na hora, sem gastar
  tentativas (esperar não resolve).
- **Instabilidade persistente:** em erros temporários (503 de sobrecarga ou
  429 de limite por minuto), o agente primeiro tenta de novo no mesmo modelo,
  até 5 vezes, com espera crescente. Só se o erro continuar depois disso é
  que ele troca de modelo.

Cada troca é avisada no console (ex: `Cota diária esgotada para
gemini-3.8-flash. Tentando gemini-3.6-flash...`). O novo modelo recomeça a
análise, mas recebe as consultas ao histórico que o anterior já tinha feito,
então não repete essas buscas. Se todos os modelos falharem, o agente lista
cada um com o motivo. Outros erros (chave inválida, requisição recusada) não
provocam troca: falham na hora.

Para começar por outro modelo, defina-o no `.env`:

```
GEMINI_MODEL=gemini-3.6-flash
```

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
