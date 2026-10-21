# AgenteHT

Agente de IA que recebe a transcrição de uma reunião (em texto, baixada do
Microsoft Teams ou a própria gravação em vídeo ou áudio, que ele transcreve
sozinho), analisa o conteúdo e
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
| Transcrição de gravações | SDK `google-genai` (Files API) + ffmpeg do `imageio-ffmpeg` |
| Transcrições do Teams (.docx) | python-docx |
| Validação de dados | Pydantic |
| Configuração | python-dotenv |
| Testes | pytest |

## Estrutura

```
AgenteHT/
├── src/            # código principal do agente
├── samples/        # transcrições de exemplo para teste
├── tests/          # testes automatizados
├── n8n/            # workflow do n8n que envia a ata por e-mail
├── transcricoes/   # transcrições geradas das gravações e convertidas do Teams (fora do controle de versão)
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

   Depois de salvar o HTML, o agente avisa o **n8n** por webhook para o
   e-mail com a ata ser enviado sozinho; veja [Automação com
   n8n](#automação-com-n8n). Se o n8n não estiver rodando, aparece só um
   aviso no terminal: a ata continua salva e o programa termina normalmente.

4. **Ou passe a gravação da reunião** no lugar do `.txt`: o agente
   transcreve e segue o mesmo fluxo (análise, histórico, `--html` e aviso
   ao n8n):

   ```powershell
   python src/main.py samples/reuniao.mp4 --html
   ```

   Formatos aceitos: vídeo (`.mp4`, `.mov`, `.mkv`, `.webm`) e áudio
   (`.mp3`, `.wav`, `.m4a`, `.ogg`). Veja [Transcrição de
   gravações](#transcrição-de-gravações).

5. **Ou passe a transcrição baixada do Teams** (`.vtt` ou `.docx`): o agente
   converte para o formato `Nome: fala` e segue o mesmo fluxo:

   ```powershell
   python src/main.py samples/teams_exemplo.vtt --html
   ```

   Exemplos incluídos (fictícios): `teams_exemplo.vtt` e
   `teams_exemplo.docx`. Veja [Transcrições do
   Teams](#transcrições-do-teams).

6. **Rode os testes**:

   ```powershell
   python -m pytest tests
   ```

## Transcrição de gravações

Quando a entrada é um vídeo ou um áudio, o agente transcreve antes de
analisar:

1. **Extrai o áudio** (só para vídeo): o ffmpeg que vem com o pacote
   `imageio-ffmpeg` gera um mp3 mono leve numa pasta temporária, apagada no
   final mesmo se algo der errado. Não é preciso instalar o ffmpeg à parte.
   Só o áudio é enviado porque vídeo consome muito mais cota do Gemini.
2. **Transcreve com o Gemini**: o áudio é enviado pela Files API (SDK
   `google-genai`) e apagado dos servidores do Gemini ao final. A
   transcrição vem no formato `Nome: fala`, uma fala por linha. Quem tem o
   nome dito na conversa aparece com o nome; os demais viram
   `Participante 1`, `Participante 2` etc.
3. **Salva a transcrição** em `transcricoes/<nome da gravação>.txt` (pasta
   fora do controle de versão) e segue para a análise.

Se já existir uma transcrição salva para a mesma gravação, ela é
reutilizada, sem gastar cota. Para transcrever de novo, use
`--retranscrever`:

```powershell
python src/main.py samples/reuniao.mp4 --retranscrever
```

A transcrição salva é um `.txt` comum: dá para corrigir um nome à mão e
rodar o agente de novo com a mesma gravação. A transcrição usa a mesma lista
de modelos, os mesmos retries e a mesma troca de modelo descritos em
[Limites do plano gratuito do Gemini](#limites-do-plano-gratuito-do-gemini),
e conta como uma requisição a mais na cota do dia.

## Transcrições do Teams

Sem acesso de administrador ao Microsoft 365, o caminho é a transcrição que o
próprio Teams deixa o **organizador** da reunião baixar (a transcrição
precisa ter sido ligada durante a reunião):

1. No Teams, abra a reunião pelo **Calendário** ou pelo chat da reunião e vá
   na aba **Resumo** (*Recap*).
2. Em **Transcrição**, clique em **Baixar** e escolha **Baixar como .docx**
   ou **Baixar como .vtt**.
3. Rode o agente com o arquivo baixado:

   ```powershell
   python src/main.py "C:\Users\<você>\Downloads\Reunião semanal.vtt" --html
   ```

A conversão é local e não gasta cota do Gemini:

- **`.vtt`**: horários, identificadores de bloco e tags são descartados; o
  falante vem da tag de voz (`<v Nome>fala</v>`). As falas são ordenadas
  pelo horário de início, porque o Teams grava alguns blocos fora de ordem
  quando as falas se sobrepõem.
- Marcações no nome do falante, como `(EXT)`, `(Guest)` ou `(Convidado)`,
  são removidas, e ` - ` vira espaço: `Suporte - Ana Souza - (EXT)` vira
  `Suporte Ana Souza`. Espaços sobrando e diferenças de maiúsculas não
  separam a mesma pessoa em dois falantes.
- **`.docx`**: o nome do falante e o horário ficam numa linha e a fala na
  seguinte. O cabeçalho do documento (título, data, duração) e os avisos de
  início e fim da transcrição são ignorados.
- Nomes no formato do diretório da empresa (`Souza Lima, Maria Eduarda`)
  viram `Maria Eduarda Souza Lima`. O guardrail de entrada aceita o nome
  completo da conta, com até 8 palavras.
- Falas seguidas da mesma pessoa viram uma linha só, e linhas vazias são
  descartadas. Um arquivo sem nenhuma fala é recusado com uma mensagem clara.

O texto convertido fica em `transcricoes/<nome do arquivo>.txt`, para
conferência, e é refeito a cada execução. Daí em diante o fluxo é o mesmo:
análise, histórico no banco, `--html` e aviso ao n8n.

## Automação com n8n

Com a opção `--html`, o agente salva a ata em `output/` e faz um `POST` para
o webhook do n8n com `{"arquivo": "<nome do arquivo>.html"}`. O workflow lê
esse arquivo da pasta `/files` e envia o conteúdo por e-mail.

1. **Suba o n8n** com Docker, em segundo plano, com reinício automático e a
   pasta `output/` do projeto montada em `/files`:

   ```powershell
   docker run -d --name n8n --restart unless-stopped -p 5678:5678 -v n8n_data:/home/node/.n8n -v C:\agenteHT\output:/files -e N8N_RESTRICT_FILE_ACCESS_TO=/files n8nio/n8n
   ```

   Ajuste `C:\agenteHT\output` se o projeto estiver em outra pasta. A
   interface fica em <http://127.0.0.1:5678>.

2. **Importe o workflow**: crie um workflow novo no n8n, abra o menu `⋯` no
   canto superior direito, escolha **Import from File...** e selecione
   `n8n/workflow_envio_ata.json`.

3. **Crie a credencial SMTP**: o arquivo exportado só guarda a referência à
   credencial, não a senha. No nó **Send an Email**, crie uma credencial
   SMTP do Gmail (host `smtp.gmail.com`, porta `465`, SSL/TLS) usando o seu
   endereço e uma [senha de app](https://myaccount.google.com/apppasswords),
   não a senha normal da conta. Aproveite para trocar o remetente e o
   destinatário do nó pelos seus.

4. **Publique o workflow**: a URL de produção (`/webhook/nova-ata`) só
   responde com o workflow publicado. Sem isso, existe apenas a URL de teste
   (`/webhook-test/nova-ata`), que vale por uma execução.

5. **Variável `N8N_WEBHOOK_URL`** (opcional): o agente chama
   `http://127.0.0.1:5678/webhook/nova-ata` por padrão. Para usar outro
   endereço, defina no `.env`:

   ```
   N8N_WEBHOOK_URL=http://127.0.0.1:5678/webhook/nova-ata
   ```

   O padrão usa `127.0.0.1` porque, no Windows, `localhost` pode demorar a
   resolver e estourar o timeout de 15 segundos.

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
  Transcrições do Teams (`.vtt` e `.docx`) são convertidas para esse formato
  antes; veja [Transcrições do Teams](#transcrições-do-teams).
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
- ✅ **Fase 3** — Automação com n8n, histórico em banco de dados e ata formatada.
  *(concluída)*
- ✅ **Fase 3.5** — Transcrição automática da gravação da reunião (vídeo ou
  áudio). *(concluída)*
- **Fase 4** — Integração com Microsoft Teams. *(em andamento)*
  - ✅ Importação de transcrições `.vtt` baixadas do Teams. *(concluída e
    validada com uma transcrição real)*
  - ✅ Importação de transcrições `.docx` baixadas do Teams. *(concluída e
    validada com uma transcrição real)*
  - ⏳ Integração direta via Microsoft Graph API. *(pendente: depende de
    permissões de administrador no Microsoft 365)*
- **Fase 5** — Camada de ação: criar tarefas, consultar SharePoint, follow-ups.
- **Fase 6** — Governança, anonimização de dados sensíveis e documentação.

> Status atual: **Fase 4 em andamento — importação de transcrições do Teams
> (`.vtt` e `.docx`) concluída; integração via Graph API pendente.**
