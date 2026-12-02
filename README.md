# AgenteHT

Agente de IA que transforma uma reunião (transcrição em texto, gravação em
vídeo ou áudio, ou a transcrição baixada do Microsoft Teams) em uma **ata
estruturada** com resumo, decisões, tarefas com responsáveis e prazos, riscos
e perguntas em aberto, guarda o histórico das reuniões e envia a ata por
e-mail automaticamente.

Governança: a ata gerada pela IA nasce como **rascunho** e só tem efeito
(e-mail, cartões no Trello, cobrança, memória do agente) depois de aprovada
por uma pessoa, e tudo o que o sistema faz fica num **log de auditoria
append-only e verificável** (cadeia de hashes SHA-256). Veja
[Governança: auditoria e revisão humana](#governança-auditoria-e-revisão-humana).

Privacidade: os dados pessoais da transcrição podem ser **anonimizados**
antes do envio ao Gemini (e-mails, telefones, CPFs, CNPJs, nomes dos
participantes e termos sensíveis viram marcadores), os dados antigos são
**expurgados** por prazo de retenção e uma ata pode ser **excluída** a
pedido do titular. O que sai da máquina, para quem, os riscos e as
considerações sobre a LGPD estão em [`docs/GOVERNANCA.md`](docs/GOVERNANCA.md).

Interface web: além da linha de comando, há uma **interface local em
Streamlit**, com painel, revisão de atas, quadro de tarefas, auditoria e
configuração, e um **modo demonstração** com dados 100% fictícios e nenhuma
chamada externa. Veja [Interface web](#interface-web).

Veja uma ata gerada a partir de uma reunião fictícia em
[`docs/exemplo_ata.html`](docs/exemplo_ata.html) (baixe e abra no navegador).

## Arquitetura

```mermaid
flowchart LR
    TXT[".txt<br/>Nome: fala"]
    MIDIA["Vídeo ou áudio<br/>.mp4 .mp3 ..."]
    TEAMS["Teams<br/>.vtt / .docx"]

    MIDIA -->|"ffmpeg + Gemini<br/>(transcrição)"| TRANS["transcricoes/*.txt"]
    TEAMS -->|"conversão local"| TRANS
    TXT --> ANON["Anonimização (opcional)<br/>dados pessoais → marcadores<br/>mapeamento só na memória"]
    TRANS --> ANON
    ANON --> GIN

    subgraph AGENTE["Agente (OpenAI Agents SDK + Gemini)"]
        GIN["Guardrail de entrada<br/>é uma reunião?"] --> LLM["Meeting Analyst"]
        LLM <-->|"tool buscar_reuniao_anterior"| DB[("SQLite<br/>reunioes")]
        LLM --> GOUT["Guardrail de saída<br/>restaura os valores reais;<br/>responsáveis e prazos válidos?"]
    end

    GOUT --> ATA["Ata validada<br/>(Pydantic)"]
    ATA -->|"hash da transcrição:<br/>nova ou atualiza a existente<br/>(rascunho se AGENTEHT_REVISAO=1)"| DB
    REV["CLI: atas aprovar / rejeitar<br/>(revisão humana)"] -->|"status_revisao"| DB
    REV -->|"aprovada: HTML + n8n<br/>e Trello"| HTML
    ATA -->|"mesma transação"| TAREFAS[("SQLite<br/>tarefas + status")]
    DB -. "ata_id" .- TAREFAS
    CLI["CLI: tarefas listar<br/>tarefas status"] <--> TAREFAS
    DEDUP["CLI: deduplicar<br/>(simula; --aplicar faz backup)"] --> DB
    DEDUP --> TAREFAS
    TAREFAS -->|"trello enviar<br/>(ou --trello após a ata)"| TRELLO["Trello<br/>cartões nas listas"]
    CLI -->|"mudou o status:<br/>move ou arquiva o cartão"| TRELLO
    TRELLO -. "trello_card_id" .-> TAREFAS
    AGENDA["Agendador do Windows<br/>dias úteis, 9h"] -->|"followup"| FUP["Follow-up<br/>vencidas por responsável"]
    TAREFAS --> FUP
    FUP -->|"webhook /followup<br/>(marca só se 2xx)"| N8N
    N8N --> COBRANCA["E-mail de cobrança<br/>(um por responsável)"]
    ATA -->|"aprovada (ou revisão desligada)"| HTML["output/ata_*.html"]
    ATA -.->|"rascunho: só o HTML<br/>com aviso, nada é enviado"| RASC["output/ata_*_rascunho.html"]
    HTML -->|"webhook"| N8N["n8n"]
    N8N --> EMAIL["E-mail"]
    AUD[("SQLite<br/>auditoria<br/>append-only + hash")]
    DB -. "eventos" .-> AUD
    TRELLO -. "eventos" .-> AUD
    FUP -. "eventos" .-> AUD
    LIMPAR["CLI: limpar-dados<br/>(retenção)"] -->|"expurga"| HTML
    LIMPAR -->|"expurga"| TRANS
    EXCLUIR["CLI: atas excluir --confirmar<br/>(direito de exclusão)"] -->|"apaga ata e tarefas"| DB
    EXCLUIR -->|"arquiva cartões"| TRELLO
```

A interface web e a CLI usam a mesma camada de serviços; nenhuma regra de
negócio fica na interface:

```mermaid
flowchart LR
    UI["Interface web<br/>Streamlit · 127.0.0.1"] --> SERV["servicos.py<br/>(funções que devolvem dados)"]
    CLI["CLI<br/>python src/main.py"] --> SERV
    CLI --> NUCLEO
    SERV --> NUCLEO["Núcleo<br/>database · revisao · privacidade<br/>followup · auditoria · integracao_trello<br/>notificacao · agent"]
    NUCLEO --> DB[("SQLite<br/>uma conexão por operação")]
    DEMO["Modo demonstração<br/>data/demo/demo.db"] -. "troca o banco e<br/>bloqueia a rede" .-> SERV
    NUCLEO -->|"fora da demonstração"| EXT["Gemini · Trello · n8n"]
```

Só tarefas de **atas aprovadas** entram no Trello, no follow-up e na busca
no histórico (memória do agente).

## Decisões técnicas

- **Saída estruturada com Pydantic:** o modelo responde num schema (`Ata`)
  validado, então terminal, HTML, banco e e-mail consomem sempre o mesmo
  formato, sem parsear texto livre.
- **Guardrails de entrada e de saída:** a entrada é checada sem IA (tamanho,
  falas de ao menos 2 pessoas) antes de gastar cota; na saída, responsável de
  tarefa que não aparece na transcrição vira `null`, em vez de um nome
  inventado. Veja [Guardrails](#guardrails).
- **Prazos como datas reais:** cada tarefa guarda o prazo como foi dito
  (`prazo`, ex: "até sexta") e, ao lado, a data calculada a partir da data da
  reunião (`prazo_data`, ISO `AAAA-MM-DD`). Terminal e HTML mostram os dois:
  `sexta (18/09/2026)`. Sem prazo claro, `prazo_data` fica `null` — a data
  nunca é inventada. Veja [Prazos como datas](#prazos-como-datas).
- **Tarefas com status:** cada tarefa da ata vira um registro próprio no
  SQLite (`pendente`, `em_andamento`, `concluida`, `cancelada`), que a CLI
  lista com filtros (status, responsável, vencidas) e atualiza pelo id. O
  status é de quem acompanha a tarefa, não do agente. Veja [Tarefas com
  status](#tarefas-com-status).
- **Sem atas repetidas:** cada ata guarda o hash da transcrição analisada.
  Analisar de novo a mesma reunião atualiza a ata existente, e as tarefas
  que já existiam mantêm id, status e vínculos externos. O comando
  `deduplicar` limpa as repetições antigas, simulando por padrão. Veja
  [Deduplicação](#deduplicação).
- **Tarefas casadas por similaridade, não por texto exato:** ao reanalisar,
  o modelo reescreve as frases ("Finalizar o script de migração... e subir
  para homologação" vira "Finalizar e subir o script de migração... para
  homologação"), e o texto exato tratava cada paráfrase como tarefa nova,
  duplicando tarefas que já tinham status e cartão. Agora cada tarefa da
  análise é casada com a mais parecida já gravada na mesma ata (mesmo
  responsável + nota de similaridade acima de 0,70), 1 para 1. A
  existente fica inteira (inclusive a descrição, para o cartão não mudar de
  texto sozinho) e só ganha o prazo ou o responsável que faltavam. A medida
  é da biblioteca padrão (`difflib` + sobreposição de palavras sem
  stopwords): simples, rápida, sem custo de API e **determinística** (o mesmo
  texto dá sempre o mesmo resultado, fácil de testar). O preço é não ser
  **semântica**: sinônimos sem palavras em comum ("Avisar" vs. "Informar")
  não casam. Veja [Similaridade de tarefas](#similaridade-de-tarefas).
- **Tarefas no Trello:** cada tarefa vira um cartão na lista do seu status, e
  mudar o status pela CLI move o cartão (cancelada arquiva). O envio é
  idempotente (o id do cartão fica no banco) e o Trello só acompanha: uma
  falha lá nunca desfaz o status local nem a ata. Veja
  [Integração com o Trello](#integração-com-o-trello).
- **Follow-up seguro por padrão:** a cobrança das tarefas vencidas roda pelo
  Agendador do Windows e envia os dados ao n8n, que monta e manda o e-mail.
  Sem `--producao`, todo e-mail vai para um endereço de teste; a mesma
  tarefa não é cobrada de novo antes de um intervalo mínimo; e uma tarefa só
  conta como cobrada depois que o n8n confirma o recebimento. Veja
  [Follow-up de tarefas vencidas](#follow-up-de-tarefas-vencidas).
- **Revisão humana antes de qualquer efeito:** com `AGENTEHT_REVISAO=1` (o
  padrão), a ata da IA é gravada como rascunho e não dispara e-mail, não
  cria cartões, não entra na cobrança nem na memória do agente até alguém
  rodar `atas aprovar`. Valor desconhecido mantém a revisão ligada: na
  dúvida, nada sai sem aprovação.
- **Auditoria verificável e mínima:** cada evento vira uma linha da tabela
  `auditoria` com o hash SHA-256 da linha anterior; triggers do SQLite
  bloqueiam UPDATE e DELETE e `auditoria verificar` recalcula a cadeia. Uma
  função central de sanitização garante que nenhum texto da reunião, e-mail
  completo, chave ou token entre no log. Falha ao auditar nunca derruba o
  fluxo nem perde a ata. Veja
  [Governança](#governança-auditoria-e-revisão-humana).
- **Anonimização antes do provedor, restauração antes dos guardrails:** com
  `--anonimizar`, o Gemini recebe marcadores ([PESSOA_1], [EMAIL_1]...) em
  vez dos dados pessoais, inclusive nos resultados da busca no histórico. O
  guardrail de saída restaura os valores reais na ata e só então valida os
  responsáveis. O mapeamento nunca vai para disco, banco, log ou auditoria.
  Veja [Privacidade](#privacidade-anonimização-retenção-e-exclusão).
- **Rotação automática de modelos:** com cota diária esgotada ou instabilidade
  persistente, o agente passa para o próximo modelo da lista, levando as
  consultas ao histórico já feitas. Veja [Limites do plano gratuito do
  Gemini](#limites-do-plano-gratuito-do-gemini).
- **Reaproveitamento da transcrição salva:** a transcrição de uma gravação
  fica em `transcricoes/` e é reutilizada nas próximas execuções, sem gastar
  cota de novo; dá até para corrigir um nome à mão antes de reanalisar.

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
| Integrações HTTP (n8n, Trello) | requests |
| Interface web | Streamlit + Altair, fontes Inter e JetBrains Mono embarcadas (`AppTest` nos testes; Playwright só para as capturas) |
| Testes | pytest |

## Estrutura

```
AgenteHT/
├── src/            # código principal do agente (src/interface/: interface web)
├── samples/        # transcrições de exemplo para teste
├── tests/          # testes automatizados
├── n8n/            # workflows do n8n: envio da ata e cobrança de tarefas vencidas
├── config/         # exemplos de responsaveis.json e termos_sensiveis.txt (os reais ficam fora do git)
├── scripts/        # agendar_followup.ps1, gerar_dados_demo.py e capturar_telas.py (prints da interface)
├── .streamlit/     # config.toml da interface: sem telemetria, temas escuro/claro, fontes locais
├── docs/           # GOVERNANCA.md (fluxo de dados, controles, LGPD), exemplo de ata e img/ (prints da interface)
├── assets/         # logo usada na ata em HTML
├── transcricoes/   # transcrições geradas das gravações e convertidas do Teams (fora do controle de versão)
├── data/           # agenteht.db (atas, tarefas, auditoria), backups, logs e demo/ (fora do controle de versão, exceto data/demo/demo.db)
├── streamlit_app.py      # entrada da demo pública (liga o modo demonstração no código)
├── requirements.txt      # só a demo pública e a interface
├── requirements-completo.txt  # agente completo (Gemini, Teams, gravações)
├── requirements-dev.txt  # desenvolvimento (agente completo, pytest e Playwright)
├── .env.example    # modelo de variáveis de ambiente
└── README.md
```

## Setup

```powershell
# 1. Ativar o ambiente virtual (PowerShell, Windows)
.\venv\Scripts\Activate.ps1

# 2. Instalar as dependências
pip install -r requirements-completo.txt   # para os testes: requirements-dev.txt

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
   n8n](#automação-com-n8n). Quem recebe é digitado por reunião com
   `--para ana@exemplo.com,bruno@exemplo.com` (veja [Destinatários da
   ata](#destinatários-da-ata)). Se o n8n não estiver rodando, aparece só um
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

   Se a transcrição não menciona a data da reunião (caso comum no `.vtt`),
   informe-a com `--data` para os prazos virarem datas:

   ```powershell
   python src/main.py samples/teams_exemplo.vtt --data 2026-09-16
   ```

6. **Acompanhe as tarefas** registradas pelas atas:

   ```powershell
   python src/main.py tarefas listar
   python src/main.py tarefas listar --vencidas
   python src/main.py tarefas status 3 concluida
   ```

   Veja [Tarefas com status](#tarefas-com-status).

7. **Limpe atas repetidas** (a mesma reunião analisada mais de uma vez):

   ```powershell
   python src/main.py deduplicar            # só mostra o que seria feito
   python src/main.py deduplicar --aplicar  # faz backup e aplica
   ```

   Veja [Deduplicação](#deduplicação).

8. **Envie as tarefas para o Trello** (depois de configurar o `.env`):

   ```powershell
   python src/main.py trello quadros            # ids dos quadros e listas
   python src/main.py trello enviar --simular   # só mostra o que seria criado
   python src/main.py trello enviar             # cria os cartões que faltam
   ```

   Veja [Integração com o Trello](#integração-com-o-trello).

9. **Cobre as tarefas vencidas** (depois de configurar responsáveis e n8n):

   ```powershell
   python src/main.py followup --simular    # mostra o que seria enviado
   python src/main.py followup              # modo teste (FOLLOWUP_EMAIL_TESTE)
   python src/main.py followup --producao   # cobra os responsáveis de verdade
   ```

   Veja [Follow-up de tarefas vencidas](#follow-up-de-tarefas-vencidas).

10. **Revise as atas e confira a auditoria** (com a revisão ligada, o padrão,
    a ata nasce rascunho):

    ```powershell
    python src/main.py atas listar --status rascunho
    python src/main.py atas ver 12
    python src/main.py atas aprovar 12                       # e-mail e Trello: só agora
    python src/main.py atas rejeitar 12 --motivo "responsáveis trocados"
    python src/main.py auditoria verificar
    ```

    Veja [Governança: auditoria e revisão humana](#governança-auditoria-e-revisão-humana).

11. **Proteja os dados pessoais** (anonimização, retenção e exclusão):

    ```powershell
    python src/main.py samples/reuniao_exemplo.txt --anonimizar   # mascara antes do Gemini
    python src/main.py limpar-dados                               # só simula
    python src/main.py limpar-dados --aplicar
    python src/main.py atas excluir 12 --confirmar                # a pedido do titular
    ```

    Veja [Privacidade](#privacidade-anonimização-retenção-e-exclusão).

12. **Abra a interface web** (opcional; veja [Interface web](#interface-web)):

    ```powershell
    python src/main.py interface --demo   # dados fictícios, sem chamadas externas
    python src/main.py interface          # seus dados
    ```

13. **Rode os testes**:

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

Com a opção `--html` (ou na aprovação), o agente salva a ata em `output/` e
faz um `POST` para o webhook do n8n com:

```json
{"arquivo": "ata_....html", "assunto": "Ata de Reunião — ...",
 "destinatarios": ["ana@exemplo.com", "bruno@exemplo.com"], "modo": "teste"}
```

O workflow lê o arquivo da pasta `/files` e envia **um e-mail por
destinatário** (nó *Split Out*), para ninguém ver o endereço dos outros.
Quem entra em `destinatarios` é decidido pelo agente, não pelo workflow:
veja [Destinatários da ata](#destinatários-da-ata).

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
   não a senha normal da conta. Troque também o remetente do nó, que vem
   como `voce@exemplo.com`, pelo seu. O destinatário não é mais fixo: vem
   de cada item do *Split Out*.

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

### Substituir o workflow antigo

O workflow anterior mandava sempre para um destinatário fixo e ignorava a
lista. O novo usa o **mesmo caminho** (`/webhook/nova-ata`), então os dois não
podem estar publicados ao mesmo tempo:

1. No n8n, abra o workflow antigo (**agente ht**) e **despublique** (desative)
   antes de qualquer outra coisa. Anote o endereço que estava no campo
   *To Email* do nó **Send an Email**, se quiser mantê-lo como destinatário
   padrão (`AGENTEHT_EMAIL_PADRAO`, abaixo).
2. Importe `n8n/workflow_envio_ata.json` (**Import from File...**) como um
   workflow novo.
3. No nó **Send an Email**, selecione a mesma credencial SMTP e ajuste o
   remetente.
4. **Publique** o novo workflow. Se o n8n reclamar que o caminho já está em
   uso, o antigo ainda está publicado.
5. Teste com uma ata em modo teste (padrão) antes de usar `--producao`.
   Depois de conferir, arquive ou apague o workflow antigo.

### Destinatários da ata

Cada ata guarda a sua lista de e-mails (`reunioes.destinatarios`, JSON). Ela
é digitada por reunião:

- **CLI:** `python src/main.py reuniao.txt --html --para "ana@exemplo.com; bruno@exemplo.com"`;
  num rascunho, `atas destinatarios ID --para ...` troca a lista;
- **Interface:** campo **Enviar a ata para** em Nova ata → Opções (mostra
  quantos e-mails válidos foram reconhecidos) e edição em Minhas atas,
  enquanto a ata é rascunho.

Regras (`src/destinatarios.py`): vírgula, ponto e vírgula ou quebra de linha
separam os e-mails; tudo vira minúsculas; repetidos são ignorados; no máximo
20 por ata; qualquer e-mail inválido recusa a lista inteira com mensagem
clara (e a análise nem chega a chamar o Gemini). Atas antigas ficaram com a
lista vazia (migração com backup automático).

**Para quem o e-mail vai** (como no follow-up, o padrão é o modo teste):

| Situação | Quem recebe |
| --- | --- |
| `AGENTEHT_EMAIL_TESTE` definido (ou, na falta dele, `FOLLOWUP_EMAIL_TESTE`) | Só o endereço de teste. O assunto começa com `[TESTE]` e lista os destinatários reais **mascarados** |
| `--producao` (CLI) ou **Enviar aos destinatários reais** + confirmação (interface) | Cada destinatário da ata recebe o seu e-mail |
| Ata sem destinatários, modo teste, com `AGENTEHT_EMAIL_PADRAO` | O endereço de teste, com o destinatário padrão antigo como "real" no assunto (compatibilidade com o workflow de destinatário fixo) |
| Ata sem destinatários e sem `AGENTEHT_EMAIL_PADRAO` | Ninguém: nada é enviado e a mensagem explica por quê |
| Sem endereço de teste e sem a opção de produção | Ninguém: a mensagem pede o endereço de teste ou a opção de produção |
| Modo demonstração | Ninguém: a tela mostra o resultado simulado |

```
AGENTEHT_EMAIL_TESTE=seu.email@exemplo.com     # modo teste
AGENTEHT_EMAIL_PADRAO=voce@exemplo.com         # opcional: o destinatário fixo do workflow antigo
```

O destinatário padrão antigo **nunca** vale em produção. Na interface, a
produção pede uma segunda caixa ("Confirmo: N pessoa(s) vão receber a ata");
se a lista mudar e o número não bater, o envio é recusado.

**Aprovar e enviar automaticamente (pula a revisão):** opção da página Nova
reunião, **desligada por padrão**. Marcada, a ata é aprovada assim que é
gerada, sem conferência humana, com `revisada_por` = "automático, sem revisão
humana (pedido por NOME)" e o evento `ata_aprovada` com `pula_revisao` na
auditoria. O e-mail segue as mesmas regras acima.

**Reenviar:** `atas reenviar ID [--producao]` ou o botão **Reenviar e-mail**
de uma ata aprovada. Gera o HTML de novo e segue as mesmas regras do envio
normal (auditado com origem `reenvio`).

Cada envio (ou recusa) vai para a auditoria (`email_ata_enviado`,
`email_ata_falhou`, `email_ata_nao_enviado`) e para `data/email_ata.log` só
com o modo, as contagens e os e-mails mascarados.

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
  aviso é exibido no console. A ata segue e é salva normalmente. Do mesmo
  jeito, `prazo_data` vira `null` (com aviso) quando não é uma data ISO
  válida, é anterior à reunião, não tem prazo citado por trás ou não tem base
  (data da reunião desconhecida e prazo sem dia, mês e ano).

### Prazos como datas

- **Referência:** a data passada em `--data` (AAAA-MM-DD ou DD/MM/AAAA) ou,
  sem ela, a data escrita na transcrição. A data informada também preenche a
  data da ata quando a transcrição não a menciona.
- **Conversão:** o agente recebe a data com o dia da semana e calcula
  "amanhã", "sexta", "próxima semana" (a segunda seguinte) e "dia 25". Prazos
  vagos ("em breve", "no próximo sprint") ficam só como texto.
- **Banco:** `prazo_data` é salvo junto de cada tarefa e a tabela ganhou a
  coluna `data_reuniao_iso`. Bancos antigos são migrados na primeira execução
  (`ALTER TABLE ... ADD COLUMN`), sem perder dados; atas antigas aparecem com
  `prazo_data = null`.

### Tarefas com status

Toda ata salva grava também suas tarefas na tabela `tarefas` (mesma
transação), com `status` (`pendente` ao nascer), `criada_em`,
`atualizada_em` e `concluida_em`. A coluna JSON `tarefas` da ata continua
existindo e é a que a busca no histórico usa. A ata no terminal e no HTML
não mostra status: ele só aparece na listagem abaixo.

| Comando | O que faz |
| --- | --- |
| `python src/main.py tarefas listar` | Lista todas, das com prazo mais próximo às sem prazo |
| `... listar --status pendente` | Só as com esse status |
| `... listar --responsavel julia` | Só as desse responsável (ignora maiúsculas e acentos) |
| `... listar --vencidas` | Só as pendentes ou em andamento com prazo anterior a hoje |
| `python src/main.py tarefas status 3 concluida` | Muda o status da tarefa #3 |

Os filtros podem ser combinados. Na listagem, cada tarefa mostra o id
(`#3`), o status, o responsável, o prazo com a data em DD/MM/AAAA, um aviso
de vencida e a ata de origem. Concluir preenche `concluida_em`; reabrir
(voltar para `pendente` ou `em_andamento`) limpa a data. Status inválido ou
id inexistente terminam com erro e código 2, sem alterar nada.

### Deduplicação

**A mesma reunião** é a mesma transcrição: o SHA-256 do texto analisado
(depois da conversão do Teams ou da transcrição da gravação), sem diferença
de maiúsculas e com espaços colapsados, guardado em `hash_transcricao`.

**Ao analisar de novo** uma transcrição que já está no banco, a ata
existente é atualizada (mesmo id) em vez de criar outra. Cada tarefa da
análise é casada com a tarefa já gravada mais parecida da mesma ata (veja
[Similaridade de tarefas](#similaridade-de-tarefas)):

| Situação na reanálise | O que acontece |
| --- | --- |
| Tarefa que já existia (igual ou parecida) | Mantém id, status, `concluida_em`, vínculos externos e a descrição original; só ganha responsável, prazo e `prazo_data` que estavam vazios (nunca sobrescreve) |
| Tarefa nova | Entra como `pendente` |
| Tarefa que sumiu, pendente e sem vínculo | É removida |
| Tarefa que sumiu, com outro status ou vínculo | Fica |

"Vínculo externo" é qualquer coluna que uma integração criar em `tarefas`
(ex: `trello_card_id`). Ata e tarefas são gravadas numa única transação. Se
uma tarefa com cartão ganhar `prazo_data`, a data de entrega do cartão é
atualizada no Trello depois da gravação; uma falha lá só gera aviso.

**Repetições antigas** (atas e tarefas) são limpas com
`python src/main.py deduplicar`:

- Sem `--aplicar`, só simula: mostra as reuniões repetidas, qual ata fica,
  os pares de tarefas parecidas e as contagens antes/depois, sem alterar o
  banco.
- Com `--aplicar`, primeiro salva um backup em
  `data/backups/agenteht_AAAAMMDD_HHMMSS.db` e depois aplica tudo numa
  transação.
- Fica a ata mais recente de cada reunião. Tarefas equivalentes (mesmo
  critério de similaridade) viram uma só, com o status mais avançado
  (`pendente` < `em_andamento` < `cancelada` < `concluida`), os vínculos
  externos e os dados (responsável, prazo, `prazo_data`) que faltarem.
  Tarefas sem equivalente que já foram acompanhadas (status diferente de
  pendente ou com vínculo) são movidas para a ata mantida; as pendentes sem
  vínculo são descartadas.
- Dentro de cada ata, tarefas parecidas (paráfrases de reanálises
  anteriores) viram uma só. Fica a com mais vínculos; empate, a de status
  mais avançado; empate, a mais antiga. Duas parecidas que têm cada uma o
  seu cartão não são unificadas: aparecem como conflito para resolver à
  mão. Depois de aplicar, o vencimento dos cartões que ganharam `prazo_data`
  é atualizado no Trello.

**Atas antigas** recebem o hash na primeira execução, a partir do arquivo da
transcrição (`samples/<nome>.txt` ou `transcricoes/<nome>.txt`). Se o
arquivo não existe mais, o hash fica `null` e a ata nunca é tratada como
repetida.

Para restaurar o backup, feche o agente e copie o arquivo de
`data/backups/` por cima de `data/agenteht.db`.

Bancos criados antes desta versão ganham a tabela na primeira execução,
populada a partir do JSON das atas já salvas (todas como `pendente`). Rodar
de novo não duplica: só entram atas que ainda não têm tarefas na tabela.

### Similaridade de tarefas

Duas descrições são a mesma tarefa quando:

1. **O responsável é o mesmo**, sem diferença de acentos e caixa (duas
   tarefas sem responsável contam como iguais). Se só uma das duas tem
   responsável, a nota precisa ser alta (≥ 0,85). Responsáveis diferentes
   nunca casam.
2. **A nota de similaridade passa do limiar** (0,70 por padrão, ou
   `AGENTEHT_LIMIAR_SIMILARIDADE` no `.env`, entre 0 e 1).

A nota é a média de três medidas sobre as palavras significativas (sem
acentos, caixa, pontuação e stopwords em português como "o", "de", "para"):

| Medida | O que capta |
| --- | --- |
| `difflib.SequenceMatcher` | Parecença do texto, na ordem |
| Dice (comuns ÷ total das duas) | Palavras em comum, penalizando texto a mais |
| Contenção (comuns ÷ a menor) | Versão curta contida na longa ("Verificar o timeout do gateway em produção") |

Textos iguais depois da normalização valem 1. O pareamento é 1 para 1: dos
pares que passam no limiar, o de nota maior é escolhido primeiro, e nenhuma
tarefa é usada duas vezes.

Medido no banco real, as paráfrases ficaram entre 0,82 e 0,97, e tarefas
diferentes (inclusive do mesmo responsável) abaixo de 0,64:

| Tarefa gravada | Reanálise | Nota |
| --- | --- | --- |
| Finalizar o script de migração dos usuários antigos e subir para homologação | Finalizar e subir o script de migração dos usuários antigos para homologação | 0,97 |
| Montar um teste de carga com massa sintética para simular o volume da migração | Montar teste de carga com massa sintética para simular a migração de usuários | 0,87 |
| Verificar o timeout do gateway em produção antes de fechar o desenho da exportação | Verificar o timeout do gateway em produção | 0,82 |

## Integração com o Trello

Cada tarefa do banco pode virar um cartão no Trello, e a mudança de status
no AgenteHT move o cartão entre as listas.

| Status no AgenteHT | No Trello |
| --- | --- |
| `pendente` | lista **A fazer** (`TRELLO_LISTA_A_FAZER`) |
| `em_andamento` | lista **Em andamento** (`TRELLO_LISTA_EM_ANDAMENTO`) |
| `concluida` | lista **Concluído** (`TRELLO_LISTA_CONCLUIDO`) |
| `cancelada` | cartão arquivado (voltar a outro status desarquiva) |

**Configuração:**

1. Gere a API key e o token em <https://trello.com/power-ups/admin> (crie um
   Power-Up, gere a key e, na mesma página, o token).
2. Preencha no `.env` (o `.env.example` traz os nomes, sem valores):

   ```
   TRELLO_API_KEY=...
   TRELLO_TOKEN=...
   ```

3. Descubra os ids das listas sem abrir o navegador:

   ```powershell
   python src/main.py trello quadros                 # todos os quadros e suas listas
   python src/main.py trello quadros --quadro <id>   # só um quadro
   ```

   A saída mostra só nome e id. Copie os ids para `TRELLO_LISTA_A_FAZER`,
   `TRELLO_LISTA_EM_ANDAMENTO` e `TRELLO_LISTA_CONCLUIDO`.

**Envio:**

| Comando | O que faz |
| --- | --- |
| `python src/main.py trello enviar --simular` | Mostra o que seria criado, sem chamar o Trello (funciona sem credenciais) |
| `python src/main.py trello enviar` | Cria os cartões das tarefas sem cartão e não canceladas |
| `python src/main.py trello enviar --ata 11` | Só as tarefas da ata #11 |
| `python src/main.py reuniao.txt --trello` | Gera a ata e envia as tarefas dela em seguida |

O envio automático após cada ata fica desligado por padrão; ligue com
`--trello` ou com `TRELLO_ENVIO_AUTOMATICO=1` no `.env`. Uma falha nesse
envio só gera aviso: a ata já está salva, e dá para rodar
`trello enviar` depois.

**O cartão** tem como nome a descrição da tarefa; na descrição, o
responsável (só citado, sem atribuir membros do Trello), a reunião de origem
(tipo e data da ata, arquivo e número da ata) e o prazo como foi dito. Quando
a tarefa tem `prazo_data`, ele vira a data de entrega do cartão (ao meio-dia
UTC, para não cair no dia anterior no horário de Brasília).

**Sem duplicatas:**

- O id e o link do cartão (`trello_card_id`, `trello_url`) são gravados logo
  depois de criar cada cartão. Rodar `trello enviar` de novo só envia quem
  ainda não tem cartão; se o envio parar no meio, a próxima rodada continua
  de onde parou.
- Logo antes de criar, a tarefa é relida do banco; se já ganhou cartão,
  é pulada.
- Duas tarefas da mesma ata com a mesma descrição + responsável (sem
  acentos, caixa ou espaços extras) nunca viram dois cartões.
- Na reanálise e na deduplicação, uma tarefa com cartão é tratada como
  vínculo externo: nunca é apagada.

**Erros:** chave ou token inválidos (401/403), lista ou cartão inexistentes
(404/400), sem internet, timeout (15 s) e limite de requisições (429) viram
mensagens claras. No envio, o primeiro erro desses interrompe (os cartões
já criados continuam gravados). Ao mudar o status de uma tarefa com cartão,
o status local é gravado antes; se o Trello falhar, aparece um aviso e o
erro vai para `data/trello.log`. Rodar `tarefas status` de novo tenta mover
o cartão outra vez.

**Segurança:** a chave e o token vão no cabeçalho `Authorization` (nunca na
URL) e não aparecem em mensagens, logs, saída da CLI nem testes; toda
mensagem de erro passa por um filtro que os troca por `***`.

**Banco:** a tabela `tarefas` ganhou `trello_card_id` e `trello_url`
(nulas). Bancos anteriores recebem as colunas na primeira execução, numa
transação, depois de um backup automático em
`data/backups/agenteht_AAAAMMDD_HHMMSS_antes_migracao.db`.

## Follow-up de tarefas vencidas

Cobra por e-mail os responsáveis por tarefas vencidas. O Agendador de
Tarefas do Windows roda `python src/main.py followup`; o comando envia um
único `POST` ao webhook do n8n com as cobranças agrupadas por responsável, e
o workflow `n8n/workflow_followup.json` manda um e-mail para cada um.

**Quais tarefas são cobradas:**

- `pendente` ou `em_andamento` com `prazo_data` **anterior** a hoje
  (vencer hoje ainda não é atraso). Concluídas e canceladas nunca.
- **Tarefas sem `prazo_data` nunca são cobradas:** sem data não há atraso.
  Prazos vagos ("em breve", "no próximo sprint") ficam só como texto.
- Não cobradas nos últimos `FOLLOWUP_INTERVALO_DIAS` dias (padrão 2).
- Com o responsável mapeado em `config/responsaveis.json`. Sem e-mail (ou
  sem responsável), a tarefa não é cobrada e aparece num aviso no resumo e
  no log.

**Configuração:**

1. **Responsáveis:** copie o exemplo e troque pelos e-mails reais. Os nomes
   são comparados sem acento e sem maiúsculas ("julia" casa com "Júlia").
   O arquivo real está no `.gitignore`; só o exemplo, com dados fictícios,
   é versionado.

   ```powershell
   Copy-Item config\responsaveis.exemplo.json config\responsaveis.json
   ```

   ```json
   { "Júlia": "julia@exemplo.com", "Marcos": "marcos@exemplo.com" }
   ```

2. **`.env`:**

   ```
   FOLLOWUP_EMAIL_TESTE=seu.email@exemplo.com   # modo teste (recomendado no começo)
   FOLLOWUP_INTERVALO_DIAS=2                    # opcional
   FOLLOWUP_WEBHOOK_URL=http://127.0.0.1:5678/webhook/followup   # opcional, é o padrão
   ```

3. **n8n:** importe e publique o workflow (passo a passo abaixo).

**Modo teste e produção:**

| Como roda | Para quem vai o e-mail | Marca como cobrada? |
| --- | --- | --- |
| `followup --simular` | ninguém (não chama o n8n nem grava nada) | não |
| `followup` com `FOLLOWUP_EMAIL_TESTE` | tudo para o e-mail de teste; o assunto diz quem receberia (`[TESTE · seria para Júlia <...>]`) | não |
| `followup` sem `FOLLOWUP_EMAIL_TESTE` | ninguém: o comando recusa e pede `--producao` | não |
| `followup --producao` | cada responsável recebe o seu | sim, se o n8n responder 2xx |

O modo teste não marca as tarefas como cobradas, para os testes não
segurarem a cobrança real pelo intervalo mínimo. `--hoje AAAA-MM-DD` troca a
data de referência, para testar.

**Registro:** cada envio (ou falha) vai para `data/followup.log` com modo,
quantidades, os destinos com o e-mail mascarado (`j***@exemplo.com`) e os
responsáveis sem e-mail. O terminal também nunca mostra o e-mail completo.
Se o n8n falhar (fora do ar, timeout, erro HTTP), nenhuma tarefa é marcada e
a próxima execução tenta de novo.

**Workflow do n8n** (`n8n/workflow_followup.json`):

`Webhook (POST /webhook/followup)` → `Split por responsável` → `Montar
e-mail` (nó Code que gera o HTML) → `Send an Email`. O e-mail segue a
identidade da ata: cabeçalho NovaSec IA, tabela das tarefas vencidas com
prazo, dias de atraso (em vermelho a partir de 7) e link do cartão do Trello
quando existe, e o rodapé "Enviado automaticamente pelo AgenteHT". Assunto:
`Tarefas vencidas: N pendências`.

1. **Importe:** no n8n, crie um workflow novo, abra o menu `⋯` e escolha
   **Import from File...** → `n8n/workflow_followup.json`.
2. **Credencial SMTP:** no nó **Send an Email**, selecione a mesma
   credencial SMTP do workflow de atas (o arquivo só guarda a referência,
   nunca a senha).
3. **Remetente:** troque o `From Email` do nó (vem como
   `voce@exemplo.com`) pelo seu. O **destinatário** já vem do AgenteHT
   (`{{ $json.email }}`): é o e-mail de teste ou, com `--producao`, o do
   responsável em `config/responsaveis.json`. Não fixe um destinatário no nó.
4. **Publique** o workflow: só com ele publicado a URL de produção
   `/webhook/followup` responde. Teste antes com
   `python src/main.py followup` em modo teste.

O webhook responde assim que recebe os dados, antes de enviar os e-mails:
"confirmar o recebimento" quer dizer que o n8n recebeu a cobrança, não que o
e-mail chegou. Erros de SMTP aparecem nas execuções do n8n.

**Agendamento (Windows):** o script `scripts/agendar_followup.ps1` registra a
tarefa "AgenteHT - Follow-up de tarefas vencidas", de segunda a sexta às 9h,
usando o Python do `venv` e a pasta do projeto como diretório de trabalho.
Ele não é executado sozinho; rode-o uma vez no PowerShell:

```powershell
.\scripts\agendar_followup.ps1              # modo teste, 9h
.\scripts\agendar_followup.ps1 -Producao    # cobrança real
.\scripts\agendar_followup.ps1 -Horario 08:30
Start-ScheduledTask -TaskName "AgenteHT - Follow-up de tarefas vencidas"   # rodar agora
.\scripts\agendar_followup.ps1 -Remover     # remove o agendamento
```

Se o PowerShell bloquear o script, rode-o com
`powershell -ExecutionPolicy Bypass -File .\scripts\agendar_followup.ps1`.

## Governança: auditoria e revisão humana

### Revisão humana

Cada ata tem `status_revisao` (`rascunho`, `aprovada` ou `rejeitada`),
`revisada_em`, `revisada_por` (texto livre; padrão: o usuário do sistema) e
`motivo_rejeicao`. A variável `AGENTEHT_REVISAO` do `.env` decide o que
acontece com a ata gerada pela IA:

| `AGENTEHT_REVISAO` | Ata gerada | E-mail (n8n) | Trello | Follow-up e memória |
| --- | --- | --- | --- | --- |
| `1` (padrão, ou ausente) | rascunho | só ao aprovar | só ao aprovar | só depois de aprovada |
| `0` | aprovada automaticamente (auditado) | na hora, como antes | na hora, se ligado | na hora |

**Rascunho:** `python src/main.py <transcrição> --html` grava a ata, mostra
no terminal e salva `output/ata_*_rascunho.html` com a faixa **"RASCUNHO —
aguardando revisão"**. Nada é enviado: nem o aviso ao n8n, nem os cartões
(mesmo com `--trello`), nem a cobrança; a busca no histórico do agente não
enxerga a ata. `tarefas listar` continua mostrando as tarefas dela, marcadas
como "ata em rascunho".

**Aprovar** (`atas aprovar ID [--por NOME] [--trello] [--producao]`): só
aprova rascunho. Depois de gravar a aprovação, gera o HTML de novo sem a
faixa, avisa o n8n (e-mail em modo teste; aos destinatários reais só com
`--producao`, veja [Destinatários da ata](#destinatários-da-ata)) e, com `--trello` ou `TRELLO_ENVIO_AUTOMATICO=1`, cria os cartões.
Prazos preenchidos enquanto a ata era rascunho são levados aos cartões que já
existiam. Uma falha no n8n ou no Trello vira aviso e não desfaz a aprovação.

**Rejeitar** (`atas rejeitar ID --motivo "..." [--por NOME]`): o motivo é
obrigatório. As tarefas pendentes e em andamento viram canceladas e os
cartões delas são arquivados no Trello (falha lá só gera aviso); tarefas
concluídas ficam como estão. A ata sai da memória do agente. Dá para
rejeitar um rascunho ou uma ata já aprovada; uma ata rejeitada não pode ser
aprovada: analise a transcrição de novo para gerar outro rascunho.

**Reanálise:** se a mesma transcrição for analisada de novo e o conteúdo da
ata mudar, ela volta para rascunho (com a revisão ligada) e as tarefas dela
saem do Trello e da cobrança até nova aprovação; isso fica na auditoria.
Sem mudança de conteúdo, o status não muda.

**Migração:** na primeira execução depois desta versão, as atas que já
existiam viram `aprovada`, com `revisada_por` = "legado (anterior à revisão
humana)", e a migração é registrada na auditoria (`migracao_revisao`, com os
ids). Antes, um backup automático vai para `data/backups/`.

| Comando | O que faz |
| --- | --- |
| `atas listar [--status rascunho\|aprovada\|rejeitada]` | lista as atas e a situação da revisão |
| `atas ver ID` | mostra a ata como no terminal, com a revisão |
| `atas aprovar ID [--por NOME] [--trello]` | aprova e executa as ações automáticas |
| `atas rejeitar ID --motivo "..." [--por NOME]` | rejeita e cancela as tarefas em aberto |

### Auditoria

A tabela `auditoria` (no mesmo `data/agenteht.db`) guarda um evento por
linha: `id`, `criado_em` (UTC), `evento`, `entidade`, `entidade_id`,
`detalhes` (JSON), `hash_anterior` e `hash`, onde

```
hash = SHA-256(hash_anterior + JSON canônico de [id, criado_em, evento, entidade, entidade_id, detalhes])
```

A primeira linha usa 64 zeros como `hash_anterior`. Triggers do SQLite
bloqueiam `UPDATE` e `DELETE` na tabela (append-only).

**Eventos registrados:** `ata_gerada`, `ata_atualizada` (reanálise),
`ata_voltou_para_rascunho`, `ata_aprovada` (manual ou automática),
`ata_rejeitada`, `email_ata_enviado` / `email_ata_falhou` /
`email_ata_nao_enviado` (aviso ao n8n, com contagens e e-mails mascarados),
`destinatarios_alterados`,
`tarefa_status_alterado`, `trello_cartao_criado` / `_movido` / `_arquivado`,
`trello_vencimento_atualizado`, `trello_falhou`, `followup_executado` (só
contagens e destinos mascarados), `deduplicacao_aplicada` e
`migracao_revisao`. Simulações (`--simular`, `deduplicar` sem `--aplicar`)
não são auditadas.

**Minimização:** toda gravação passa por `auditoria.sanitizar()`, que
mascara e-mails (`f***@exemplo.com`), remove chaves e tokens (formatos do
Trello e do Gemini, hex longo, `token=...` em URLs, `Bearer`/`OAuth`, e os
valores de `GEMINI_API_KEY`, `TRELLO_API_KEY` e `TRELLO_TOKEN` do ambiente),
omite campos de conteúdo (`transcricao`, `resumo`, `descricao`...) e corta
textos longos. A auditoria guarda só ids, contagens, status, nomes de arquivo
e e-mails mascarados; nem a URL do cartão do Trello entra, porque ela leva o
texto da tarefa.

**Falha tolerada:** se a auditoria não puder ser gravada (banco travado,
disco), o evento vai como aviso para `data/auditoria.log` e para o
terminal, e o fluxo segue: a ata, o status e os envios não são desfeitos.

| Comando | O que faz |
| --- | --- |
| `auditoria listar [--evento NOME] [--limite N]` | eventos mais recentes primeiro (padrão 20) |
| `auditoria verificar` | recalcula a cadeia; aponta o primeiro registro adulterado ou confirma que está íntegra (código de saída 1 se adulterada) |

**O que a cadeia garante (e o que não garante):** alterar, apagar ou inserir
uma linha no meio é detectado a partir daquela linha. Quem tem acesso ao
arquivo ainda pode remover os triggers e reescrever a cadeia inteira de forma
coerente, ou apagar as últimas linhas; sem uma âncora externa, isso não é
detectável. Por isso `auditoria verificar` mostra o último hash: anote-o (ou
guarde fora da máquina) para comparar depois.

## Privacidade: anonimização, retenção e exclusão

O documento completo (fluxo de dados, o que sai da máquina e para quem, o que
fica guardado, controles, riscos e LGPD) está em
[`docs/GOVERNANCA.md`](docs/GOVERNANCA.md).

### Anonimização

Com `--anonimizar` (ou `AGENTEHT_ANONIMIZAR=1` no `.env`; o padrão é
desligada), a transcrição é mascarada antes de ir ao Gemini:

| Dado | Marcador | Como é detectado |
| --- | --- | --- |
| E-mail | `[EMAIL_1]` | formato `nome@dominio` |
| Telefone brasileiro | `[TELEFONE_1]` | com ou sem +55 e DDD, 8 ou 9 dígitos (intervalos de anos como "2025-2026" ficam de fora) |
| CPF | `[CPF_1]` | com ou sem pontuação, **só com dígitos verificadores válidos** |
| CNPJ | `[CNPJ_1]` | idem |
| Participante | `[PESSOA_1]` | quem fala no formato "Nome: fala"; o nome completo e o primeiro nome, sem diferenciar acento e caixa, só em palavra inteira ("Ana" não casa em "Banana") |
| Termo sensível | `[TERMO_1]` | um por linha em `config/termos_sensiveis.txt` (fora do git; copie de `config/termos_sensiveis.exemplo.txt`) |

- **Mapeamento:** o mesmo valor sempre vira o mesmo marcador durante a
  execução. O mapeamento fica só na memória: nunca vai para disco, banco,
  log ou auditoria.
- **Instrução ao modelo:** o agente é orientado a manter os marcadores
  exatamente como estão.
- **Restauração:** os valores reais voltam em todos os campos da ata antes
  dos guardrails de saída e da gravação. Um marcador que o modelo inventou
  fica como veio, com um aviso que mostra o marcador, nunca um valor.
- **Memória entre reuniões:** a busca que o modelo pede com marcadores é
  traduzida para os valores reais e feita no banco local. O resultado volta
  anonimizado com o mesmo mapeamento, inclusive os responsáveis e os
  falantes das atas antigas, que ganham marcadores novos.
- **Terminal e auditoria:** o terminal mostra só a contagem (ex.: "11 dados
  mascarados: 1 e-mail, 1 telefone, 1 CPF, 1 CNPJ, 1 termo sensível, 6
  menções a pessoas"). A auditoria registra `anonimizacao_aplicada` só com
  contagens.

**Áudio e vídeo:** a gravação vai inteira ao Gemini para ser transcrita, e
isso não dá para anonimizar. Com `--anonimizar` numa gravação, o terminal
avisa que a transcrição foi feita sobre o arquivo original e que a
anonimização vale só para a análise do texto. As transcrições do Teams
(`.vtt`/`.docx`) são convertidas localmente e ficam protegidas por inteiro.

**Limites:** a detecção é por regras, não por IA.
- **Pode deixar passar:** nomes de clientes e pessoas citadas que não
  falaram e não estão na lista de termos, sobrenomes ditos sozinhos e
  apelidos.
- **Pode mascarar demais:** em casos raros.
- **Primeiro nome:** volta na ata como o nome completo do participante.

### Retenção: `limpar-dados`

| Configuração | Padrão | O que apaga |
| --- | --- | --- |
| `AGENTEHT_RETENCAO_DIAS` | 90 | `transcricoes/*.txt` (cache) e `output/*.html` mais antigos que o prazo |
| `AGENTEHT_RETENCAO_BACKUPS_DIAS` | 30 | `data/backups/*.db` mais antigos que o prazo, **mantendo sempre os 3 mais recentes** |

`python src/main.py limpar-dados` só mostra o que seria apagado; com
`--aplicar`, apaga e registra `dados_expurgados` na auditoria (contagens e
bytes liberados). A idade é a data de modificação do arquivo. O banco
principal nunca é apagado.

### Exclusão: `atas excluir ID --confirmar`

Para atender ao pedido de um titular:
1. Faz backup do banco (`data/backups/..._antes_exclusao_ata_N.db`).
2. Apaga a ata e as tarefas dela.
3. Arquiva no Trello os cartões ligados; uma falha vira aviso com o id do
   cartão.
4. Apaga os HTMLs (`output/ata_<arquivo>_*.html`) e a transcrição em cache
   (`transcricoes/<arquivo>.txt`) daquela ata.
5. Registra `ata_excluida` na auditoria, só com ids e contagens. A auditoria
   anterior fica intacta.

Sem `--confirmar`, só mostra o que seria apagado. Se outra ata vier de um
arquivo com o mesmo nome, os arquivos ficam, porque podem ser dela, e isso
vira aviso.

O backup feito antes da exclusão ainda contém a ata até sair pelo
`limpar-dados`. Cartões arquivados continuam no Trello, e e-mails já
enviados não voltam. Veja os detalhes em
[`docs/GOVERNANCA.md`](docs/GOVERNANCA.md).

## Interface web

Uma interface local em Streamlit para operar o AgenteHT sem linha de comando.
Ela usa a camada de serviços (`src/servicos.py`), a mesma que a CLI usa em
`tarefas status`. Nenhuma regra de negócio fica nas páginas.

```powershell
python src/main.py interface               # http://127.0.0.1:8501, com os seus dados
python src/main.py interface --demo        # modo demonstração
python src/main.py interface --porta 8600  # outra porta
```

O comando passa `--server.address 127.0.0.1` ao Streamlit, então a interface
só escuta na própria máquina, com a telemetria desligada
(`browser.gatherUsageStats = false`). O `.streamlit/config.toml` não fixa o
endereço, porque a nuvem precisa controlá-lo. A interface se protege sozinha:
fora do modo demonstração, se o Streamlit estiver escutando em qualquer
endereço que não seja `127.0.0.1`/`localhost` (por exemplo, com
`streamlit run src/interface/app.py` direto, que escuta em todas as
interfaces), ela mostra um erro e para antes de ler qualquer dado. O modo
demonstração (só dados fictícios) abre em qualquer endereço.

Ao abrir, a tela inicial é **Nova ata**, com o fluxo em 3 passos visíveis no
topo: **1 Enviar a reunião → 2 Processar → 3 Ver a ata**. Um botão principal
por tela ("Gerar ata", "Aprovar ata", "Baixar ata"), e ao terminar um passo o
próximo já aparece pronto.

![Nova ata com a ata de exemplo pronta (passo 3)](docs/img/interface_nova_ata_resultado.png)

### Visual

- **Temas:** escuro azul-noite (padrão), com destaques em azul elétrico e
  ciano, e um tema claro coerente. O Streamlit escolhe pelo sistema
  operacional, e dá para trocar no menu ⋮ → *Settings*. As cores ficam no
  `.streamlit/config.toml` e em `src/interface/tema.py`.
- **Fontes:** Inter para o texto e JetBrains Mono para hashes, ids e
  códigos. Elas vêm **embarcadas** (`src/interface/static/fonts/`, licença
  SIL OFL 1.1, com as licenças junto) e são servidas pelo próprio app
  (`server.enableStaticServing`), sem nenhuma requisição externa do
  navegador.
- **Status:** sempre com **texto, ícone e cor**, nunca só cor. Valem para
  as tarefas (⏳ A fazer, 🔄 Em andamento, ✅ Concluída, ✖️ Cancelada,
  ⏰ Vencida), para as atas (📝 Rascunho, ✔️ Aprovada, ⛔ Rejeitada) e para
  a severidade dos riscos (▲ Alta, ◆ Média, ▼ Baixa).
- **Acessibilidade:**
  - Os testes verificam contraste mínimo de 4,5:1 em todos os selos e
    textos, nos dois temas.
  - No tema escuro, os status das tarefas também se distinguem pela
    luminosidade, o que ajuda quem tem daltonismo.
  - O foco de teclado fica visível, e as colunas empilham em telas
    estreitas.
- **Segurança do HTML:** os componentes visuais (`tema.py`: cartões, selos,
  avatares, estados vazios, hashes) são HTML estático, sem script.
  - Todo texto vindo de dados passa por `html.escape`, inclusive as aspas.
  - Links só aceitam `http(s)`.
  - O CSS é um único bloco fixo do código.

**Capturas de tela** ([`docs/img/`](docs/img/), modo demonstração, tema
escuro e `_claro`): Nova ata (passo 1 e passo 3 com o exemplo), Minhas
atas, Tarefas, Auditoria, Governança e privacidade, Follow-up e a tela no
celular. Para gerar de novo, use a ferramenta de desenvolvimento
abaixo (o Playwright não entra no `requirements.txt`):

```powershell
pip install -r requirements-dev.txt
python -m playwright install chromium
python scripts/capturar_telas.py            # tema escuro
python scripts/capturar_telas.py --claro    # tema claro
```

O script gera um banco de demonstração numa pasta temporária e sobe a
interface em 127.0.0.1 no modo demonstração. As variáveis do `.env.example`
ficam vazias, para a página de configuração não mostrar a sua configuração
real.

| Nova ata (passo 1) | Minhas atas | Tarefas | No celular |
| --- | --- | --- | --- |
| ![Nova ata](docs/img/interface_nova_ata.png) | ![Minhas atas](docs/img/interface_minhas_atas.png) | ![Tarefas](docs/img/interface_tarefas.png) | ![Celular](docs/img/interface_celular.png) |

### Páginas

O menu lateral tem só o essencial: **Nova ata**, **Minhas atas** e
**Tarefas**. As telas avançadas ficam no bloco recolhido **⚙️ Configurações**.

| Página | O que faz |
| --- | --- |
| **🎙️ Nova ata** (tela inicial) | Passo 1: área grande de arrastar e soltar (`.txt`, `.vtt`, `.docx`, áudio ou vídeo; formatos e limite de tamanho à vista), botão principal **Gerar ata** e **Usar reunião de exemplo** (mostra uma ata pronta na hora, sem chamar a API). Em **Opções** (recolhido): data da reunião, anonimizar, **Enviar a ata para**, **Aprovar e enviar automaticamente** (desligada) e **Analisar o exemplo de verdade** (usa a cota). Passo 2: etapas visíveis (lendo, transcrevendo/analisando, montando a ata). Passo 3: a ata em abas (Resumo, Decisões, Tarefas, Riscos, Perguntas em aberto, Transcrição, Ata em HTML) com o texto pronto para copiar, **Aprovar ata** (principal; opções da aprovação recolhidas) e **Baixar ata** (secundário). Na demonstração, só o exemplo, e **Baixar ata** é o principal |
| **📚 Minhas atas** | No topo, o resumo compacto (para revisar, aprovadas, tarefas em aberto, vencidas) e, recolhidos, os gráficos e a atividade recente. Atas em cartões com filtro; a ata aberta mostra **Aprovar ata** (principal, no rascunho) e **Baixar ata**, as mesmas abas, os destinatários (editáveis no rascunho) e, em **Mais ações**, reenviar e-mail, rejeitar (motivo obrigatório) e excluir (confirmação dupla). Sem atas: botão **Enviar primeira reunião** |
| **✅ Tarefas** | Quadro A fazer / Em andamento / Concluído com cartões compactos e tabela com filtros (status, responsável, vencidas, ata). Muda o status levando ao Trello o cartão da tarefa |
| **⚙️ → 🧾 Auditoria** | Eventos com filtro e ícone por tipo, hashes truncados (o completo num painel expansível) e **Verificar integridade**, com o selo "Cadeia íntegra" ou "Adulteração detectada" e o último hash para guardar fora da máquina. A tabela não tem conteúdo de reuniões |
| **⚙️ → 🛡️ Governança e privacidade** | Estado da configuração só como sim/não, contagens e e-mails mascarados, os controles (revisão, anonimização, retenção), a simulação da limpeza e o `docs/GOVERNANCA.md` |
| **⚙️ → 📬 Follow-up (simulação)** | O que seria cobrado e de quem, com e-mails mascarados; nada é enviado (o envio real fica na linha de comando) |

### Modo demonstração

Para mostrar o projeto sem expor dados reais:

```powershell
python src/main.py demo               # (re)gera data/demo/demo.db
python scripts/gerar_dados_demo.py    # o mesmo, como script
python src/main.py interface --demo   # gera, se faltar, e abre a interface
```

- **Dados:** 6 atas fictícias (3 aprovadas, 2 rascunhos e 1 rejeitada), 25
  tarefas em todos os status (com vencidas), responsáveis inventados com
  e-mails `@exemplo.com`, riscos de severidades diversas, cartões de exemplo
  do Trello e uma cadeia de auditoria real, gerada pelos próprios módulos.
  Gerar de novo recria o mesmo conjunto.
- **Cópia por sessão:** `data/demo/demo.db` é só o modelo. Cada visitante usa
  uma cópia temporária, apagada depois de uma hora sem uso; nada persiste nem
  aparece para outra pessoa. `data/agenteht.db`, `output/`, `transcricoes/` e
  `config/` nunca são tocados.
- **Sem segredos:** o `.env` nunca é lido e as variáveis de chave saem do
  processo.
- **Nada sai da máquina:**
  - requisições via `requests` e `httpx` (Trello, n8n, Gemini) são bloqueadas;
  - upload, análise, e-mail, gravação em `output/`, exclusão e retenção ficam
    "indisponíveis na demonstração", no nível do código;
  - aprovar, mudar status e rejeitar mostram o resultado simulado;
  - a tela **Nova ata** mostra uma reunião de exemplo e a ata pronta.
- **Aviso na tela:** a faixa "Demonstração com dados fictícios. Nenhum dado
  real é armazenado ou enviado." fica no topo de todas as páginas.
- **Ativação:** `AGENTEHT_DEMO=1` no ambiente, `interface --demo` ou
  `streamlit run streamlit_app.py` (a entrada do Streamlit Community Cloud).
- **Antes de publicar:** `python scripts/verificar_segredos.py` (e
  `--historico`) falha se achar segredo ou dado pessoal.

As capturas de tela da interface ficam em [`docs/img/`](docs/img/).

### Demo de teste (com código de acesso)

Uma segunda demo, separada da travada, em que o visitante envia uma reunião
de teste e vê a transcrição, a ata, o HTML (prévia e download) e uma prévia
**simulada** do e-mail. Entrada: `demo_teste/streamlit_app.py`, com
dependências próprias em `demo_teste/requirements.txt` (as mesmas versões da
raiz e mais só o necessário para analisar e transcrever). A demo travada não
muda.

- **Acesso:** a tela inicial pede um código. Os códigos e a chave do modelo
  ficam só em `st.secrets`, na seção `[demo_teste]` (nunca no repositório
  nem no `.env`). A comparação usa `hmac.compare_digest`, e 5 erros
  bloqueiam a sessão.
- **Isolamento:** cada sessão tem uma pasta temporária e um SQLite próprios.
  A memória entre reuniões vale só dentro da sessão. **Apagar meus dados**
  ou 30 minutos sem uso apagam tudo. O `.env` nunca é lido, e o n8n, o
  Trello e o e-mail não são chamados.
- **Limites (antes de qualquer chamada à API):** arquivo de até 25 MB
  (também no servidor, por `server.maxUploadSize`), áudio ou vídeo de até
  10 minutos, texto de até 60 mil caracteres, 3 reuniões por sessão e um
  teto diário global (em memória; zera ao reiniciar).
- **Guardrails visíveis:** texto que não é reunião é barrado antes de gastar
  a API, e responsável que não aparece na transcrição vira "não
  identificado", com aviso na tela.
- **Sem conteúdo nos logs:** o que o agente imprime (nomes, trechos) não sai
  do processo durante o processamento.

Para testar localmente, crie `.streamlit/secrets.toml` (já ignorado pelo
Git) com:

```toml
[demo_teste]
codigos_acesso = ["um-codigo-seu"]
gemini_api_key = "sua-chave"
# opcionais: teto_diario = 30, reunioes_por_sessao = 3
```

e rode `streamlit run demo_teste/streamlit_app.py --server.address 127.0.0.1`.

### Robustez

- **SQLite:** cada operação abre e fecha a própria conexão, então as threads
  do Streamlit nunca compartilham uma conexão.
- **Cache:** só as leituras usam cache, com o caminho do banco na chave, e o
  cache é limpo depois de qualquer alteração.
- **Estado da sessão:** guarda só confirmações e mensagens já sanitizadas
  (e-mails mascarados, chaves e tokens removidos).
- **Erros:** passam pela mesma sanitização antes de aparecer na tela.

### Limitações da interface

- **Sem login nem controle de acesso:** é para uso local, por uma pessoa, na
  própria máquina (`127.0.0.1`). Não exponha a porta na rede.
- **Ações só pela CLI:** o envio real do follow-up (`followup`) e a limpeza
  real de dados (`limpar-dados --aplicar`). A interface só simula as duas.
- **Diagramas:** os diagramas Mermaid do `GOVERNANCA.md` não são desenhados
  na página de configuração; abra o arquivo no GitHub.
- **Uma pessoa por vez:** duas abas aprovando a mesma ata ao mesmo tempo
  recebem um erro claro ("já está aprovada"), mas não há bloqueio otimista
  entre abas.

## Limitações conhecidas

- **Similaridade não é semântica:** a correspondência de tarefas compara
  palavras, não significado. Paráfrases com palavras em comum são
  reconhecidas; sinônimos sem palavras em comum ("Avisar se o teste deu
  certo" vs. "Informar se o teste funcionou") não, e a tarefa reescrita
  entra como nova. No sentido oposto, duas tarefas diferentes com quase as
  mesmas palavras e o mesmo responsável podem ser unificadas; nesse caso,
  aumente `AGENTEHT_LIMIAR_SIMILARIDADE`. Rode `deduplicar` sem `--aplicar`
  para conferir os pares antes.
- **Mesma reunião em formatos diferentes:** o `.vtt` e o `.docx` de uma
  mesma reunião do Teams geram textos diferentes, então não são
  reconhecidos como a mesma reunião.
- **Trello é só de ida:** o AgenteHT move os cartões, mas não lê o Trello.
  Mover um cartão à mão no Trello não muda o status da tarefa aqui, e um
  cartão apagado no Trello continua com o id gravado no banco.
- **Follow-up depende do PC ligado:** o Agendador do Windows só roda com o
  computador ligado (e o n8n no ar). Se o PC estiver desligado às 9h, a
  execução acontece quando ele voltar no mesmo dia (`StartWhenAvailable`);
  se ficar desligado o dia inteiro, aquele dia é pulado. O responsável
  precisa ter o mesmo nome na ata e em `config/responsaveis.json` (sem
  diferença de acento ou caixa): "Júlia" e "Júlia Santos" não casam.

- **Anonimização por regras:** não pega nomes fora da lista de participantes
  e de `config/termos_sensiveis.txt`, sobrenomes sozinhos nem apelidos; e a
  gravação de áudio/vídeo vai ao Gemini sem anonimização (só a análise do
  texto é protegida). Veja [`docs/GOVERNANCA.md`](docs/GOVERNANCA.md).
- **Exclusão não alcança tudo:** backups recentes, cartões arquivados no
  Trello, e-mails já enviados e logs antigos guardam o que já registraram.
- **Auditoria sem âncora externa:** a cadeia de hashes detecta adulteração no
  meio do log, mas não a reescrita completa nem o corte das últimas linhas
  por quem tem acesso ao arquivo. Guarde o último hash de `auditoria
  verificar` fora da máquina para ter essa garantia.
- **Ata rejeitada reanalisada:** a nova versão volta como rascunho, mas as
  tarefas canceladas pela rejeição continuam canceladas (a reanálise nunca
  muda status de tarefa). Reabra as que valerem com `tarefas status ID
  pendente`.
- **Interface sem login:** a interface web é só local (`127.0.0.1`) e não
  tem autenticação. Veja [Limitações da interface](#limitações-da-interface).
- **Microsoft Graph ainda não integrado:** o agente não busca as
  transcrições direto do Teams. A integração via Graph API depende de
  permissões de administrador no Microsoft 365; até lá, a transcrição é
  baixada manualmente pelo organizador da reunião (`.vtt` ou `.docx`).
- **Logo fora do e-mail:** a logo vai embutida no HTML em base64, o que
  funciona no navegador, mas clientes de e-mail como o Gmail não exibem
  imagens `data:`; no corpo do e-mail a ata aparece sem a logo.
- **Formato da transcrição:** o guardrail de entrada assume falas no formato
  `Nome: fala` (com horário e papel opcionais, ex: `[10:01] Camila (PO): ...`).
  Transcrições do Teams (`.vtt` e `.docx`) são convertidas para esse formato
  antes; veja [Transcrições do Teams](#transcrições-do-teams).
- **Cota do plano gratuito do Gemini:** cerca de 20 requisições por dia por
  modelo; cada ata pode usar mais de uma (buscas no histórico + geração da
  ata) e cada gravação transcrita conta uma a mais. A rotação de modelos
  adia, mas não elimina, o limite. Veja [Limites do plano gratuito do
  Gemini](#limites-do-plano-gratuito-do-gemini).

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
  - ✅ Tarefas com status, deduplicação de atas e envio das tarefas ao
    Trello, com o status sincronizado. *(concluída)*
  - ✅ Follow-up automático das tarefas vencidas por e-mail (n8n +
    Agendador do Windows). *(concluída)*
- **Fase 6** — Governança, anonimização de dados sensíveis e documentação.
  - ✅ Log de auditoria append-only e verificável, e revisão humana das atas
    (rascunho → aprovada/rejeitada) antes de qualquer efeito. *(concluída)*
  - ✅ Anonimização antes do envio ao Gemini, retenção (`limpar-dados`),
    exclusão a pedido do titular e documento de governança
    ([`docs/GOVERNANCA.md`](docs/GOVERNANCA.md)). *(concluída)*
  - ✅ Interface web local (Streamlit) com camada de serviços e modo
    demonstração com dados fictícios. *(concluída)*

> Status atual: **Fase 4 em andamento — importação de transcrições do Teams
> (`.vtt` e `.docx`) concluída; integração via Graph API pendente.**

## Licença

Distribuído sob a licença MIT. Veja [`LICENSE`](LICENSE). As fontes embarcadas
(Inter e JetBrains Mono) seguem a SIL OFL 1.1, com as licenças junto dos arquivos.
