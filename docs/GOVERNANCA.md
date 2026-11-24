# Governança e privacidade no AgenteHT

Este documento descreve por onde passam os dados das reuniões no AgenteHT,
o que sai da máquina e para quem, o que fica guardado, quais controles
existem e quais limites eles têm. Ele foi escrito para quem vai decidir se e
como usar o AgenteHT com reuniões reais.

> **Aviso:** as considerações sobre a LGPD abaixo são uma leitura técnica,
> não aconselhamento jurídico. Para uso real, valide com o jurídico ou com o
> encarregado de dados (DPO) da sua organização.

## 1. Fluxo de dados

```mermaid
flowchart LR
    subgraph LOCAL["Máquina local"]
        ENT["Transcrição .txt<br/>Teams .vtt/.docx<br/>Gravação .mp4/.mp3"]
        DEST["Destinatários digitados<br/>(e-mails, por reunião)"]
        ANON["Anonimização<br/>(opcional)<br/>marcadores na memória"]
        AG["Agente + guardrails"]
        REST["Restaura os valores reais<br/>na ata"]
        DB[("SQLite<br/>atas · tarefas · auditoria")]
        HTML["output/*.html"]
        CACHE["transcricoes/*.txt"]
        BKP["data/backups/*.db"]
        REV["Revisão humana<br/>atas aprovar / rejeitar"]
        N8N["n8n (local)"]
    end

    GEM["Gemini (Google)"]
    TRE["Trello"]
    SMTP["SMTP / Gmail"]
    TERC["Destinatários da ata<br/>(terceiros)"]

    ENT -->|".txt e Teams"| ANON
    ENT -->|"gravação: arquivo<br/>original (não anonimizável)"| GEM
    GEM -->|"transcrição"| CACHE
    CACHE --> ANON
    ANON -->|"texto com marcadores<br/>(ou original, se desligada)"| GEM
    GEM -->|"ata com marcadores"| REST
    REST --> AG --> DB
    DEST -->|"validados"| DB
    DB --> REV
    REV -->|"aprovada"| HTML
    HTML -->|"arquivo + assunto +<br/>lista de destinatários"| N8N --> SMTP
    SMTP -->|"1 e-mail por destinatário<br/>(modo teste: só o endereço de teste)"| TERC
    REV -->|"aprovada"| TRE
    DB -->|"follow-up de vencidas<br/>(só atas aprovadas)"| N8N
    DB -. "backup antes de migrar,<br/>deduplicar ou excluir" .-> BKP
```

Com a revisão humana ligada (o padrão), nada vai para o Trello, para o
e-mail ou para a cobrança antes da aprovação. A exceção é a opção
**Aprovar e enviar automaticamente** da interface, desligada por padrão: ela
pula a revisão de propósito e fica registrada na auditoria (`pula_revisao`).

Os **e-mails dos destinatários** de cada ata passam a ser guardados
localmente (`reunioes.destinatarios`), e a ata vai a **terceiros** por e-mail.
O envio aos destinatários reais exige uma opção explícita (`--producao` ou a
caixa "Enviar aos destinatários reais" com confirmação); sem ela, vale o modo
teste. A única saída antes da revisão
é a análise pelo Gemini, que é o que gera a ata.

## 2. O que sai da máquina e para quem

| Destino | O que recebe | Quando | Observações |
| --- | --- | --- | --- |
| **Gemini (Google)**, transcrição | O **arquivo de áudio** da gravação (de vídeo, só o áudio extraído) | `python src/main.py gravacao.mp4` (só na primeira vez; depois usa o cache) | Não dá para anonimizar áudio: vozes e nomes ditos vão como estão. |
| **Gemini (Google)**, análise | A **transcrição** em texto e, se o agente consultar o histórico, resumo, decisões e tarefas de até 3 reuniões anteriores aprovadas | Toda análise | Com `--anonimizar`, e-mails, telefones, CPFs, CNPJs, nomes dos participantes e termos da lista viram marcadores, inclusive no histórico. |
| **Trello** | **Descrição, responsável e prazo** de cada tarefa (o cartão) | `atas aprovar --trello`, `trello enviar` ou envio automático, só de atas aprovadas | Na exclusão de uma ata, os cartões são **arquivados**, não apagados. |
| **n8n (local)** | O **nome do arquivo HTML** da ata, o **assunto** e a **lista de destinatários** (em modo teste, só o endereço de teste; o assunto leva os reais mascarados); no follow-up, a lista de tarefas vencidas com responsável e e-mail | Na aprovação, no reenvio (ou na geração, sem revisão) e no follow-up | Roda na própria máquina (`127.0.0.1`). |
| **SMTP / Gmail** (via n8n) | O **e-mail com a ata** (HTML), um por destinatário, ou a **cobrança** das tarefas vencidas | Disparado pelo n8n | O conteúdo da ata chega a **terceiros** (os destinatários) e ao provedor de e-mail. Ninguém vê o endereço dos outros. |
| **Destinatários da ata** (terceiros) | A **ata completa** (resumo, decisões, tarefas, riscos, perguntas) | Só em produção (`--producao` ou caixa + confirmação na interface) | A lista é digitada por reunião; até 20 e-mails por ata. |

## 3. O que fica guardado localmente

| Onde | O que | Por quanto tempo |
| --- | --- | --- |
| `data/agenteht.db`: `reunioes` | A ata completa (resumo, decisões, tarefas, riscos, perguntas), o nome do arquivo de origem, o hash da transcrição, a revisão e os **e-mails dos destinatários** (completos) | Até a exclusão (`atas excluir`) |
| `data/agenteht.db`: `tarefas` | Descrição, responsável, prazo, status, vínculo com o Trello e cobranças | Até a exclusão da ata |
| `data/agenteht.db`: `auditoria` | Eventos com ids, contagens, status, nomes de arquivo e e-mails mascarados; nunca conteúdo | Permanente (append-only) |
| `transcricoes/*.txt` | Transcrição das gravações e das conversões do Teams (cache) | `AGENTEHT_RETENCAO_DIAS` (padrão 90) |
| `output/*.html` | A ata em HTML (rascunho e aprovada) | `AGENTEHT_RETENCAO_DIAS` (padrão 90) |
| `data/backups/*.db` | Cópias do banco antes de migrações, deduplicação e exclusões | `AGENTEHT_RETENCAO_BACKUPS_DIAS` (padrão 30), mantendo sempre os 3 mais recentes |
| `data/*.log` | Erros do Trello, resumo do follow-up e do envio da ata (`email_ata.log`; e-mails mascarados) e falhas da auditoria | Sem expurgo automático |
| `config/responsaveis.json` e `config/termos_sensiveis.txt` | E-mails dos responsáveis e termos sensíveis | Mantidos por você (fora do git) |

O **mapeamento da anonimização** (marcador ↔ valor real) nunca é guardado:
ele existe só na memória durante a análise.

## 4. Controles

- **Revisão humana** (`AGENTEHT_REVISAO=1`, padrão): a ata da IA nasce
  rascunho. Sem aprovação, não há e-mail, cartões, cobrança nem uso como
  memória do agente. Rejeitar exige motivo e cancela as tarefas.
- **Envio seguro da ata**: modo teste por padrão (`AGENTEHT_EMAIL_TESTE`, ou
  `FOLLOWUP_EMAIL_TESTE`); produção só com opção explícita e, na interface,
  confirmação com o número de pessoas. Sem destinatários (e sem o padrão
  antigo, que só vale em modo teste) nada sai. Os destinatários só podem
  ser editados enquanto a ata é rascunho; no modo demonstração, o envio é
  só simulado.
- **Auditoria com cadeia de hash**: cada evento é uma linha com o SHA-256 da
  anterior. Triggers bloqueiam UPDATE e DELETE, e `auditoria verificar`
  aponta o primeiro registro adulterado.
- **Anonimização** (`--anonimizar` ou `AGENTEHT_ANONIMIZAR=1`): dados
  pessoais viram marcadores antes do envio ao Gemini. A ata volta com os
  valores reais, e o terminal e a auditoria mostram só contagens.
- **Retenção** (`limpar-dados`): simula por padrão. Com `--aplicar`, expurga
  cache, HTMLs e backups vencidos; o banco principal nunca é apagado.
- **Exclusão** (`atas excluir ID --confirmar`): atende ao pedido de um
  titular. Faz backup, apaga a ata e as tarefas, arquiva os cartões e apaga
  os HTMLs e a transcrição em cache daquela ata.
- **Minimização de dados**:
  - A auditoria passa por uma sanitização central: e-mails mascarados,
    chaves e tokens removidos, nenhum texto de reunião.
  - O follow-up registra só contagens e destinos mascarados.
  - Credenciais ficam no `.env`, fora do git.
  - O aviso ao n8n leva o nome do arquivo, o assunto e só os destinatários
    que vão receber de fato (em modo teste, só o endereço de teste).
  - Envio da ata e mudanças nos destinatários ficam na auditoria e em
    `data/email_ata.log` só com contagens e e-mails mascarados.
  - A busca no histórico devolve no máximo 3 reuniões.

### Substituir o workflow antigo do n8n

O workflow anterior (`agente ht`) mandava a ata a um destinatário fixo. O
novo (`n8n/workflow_envio_ata.json`) usa o mesmo caminho `/webhook/nova-ata`
e envia um e-mail por destinatário da lista. Para trocar sem enviar a ata
para quem não devia:

1. **Despublique o workflow antigo primeiro** (os dois não podem ocupar o
   mesmo caminho, e o antigo ignora a lista de destinatários).
2. Importe o novo, ligue a mesma credencial SMTP e ajuste o remetente.
3. Publique o novo e teste em modo teste antes de qualquer `--producao`.
4. Se o endereço fixo do antigo ainda for útil, defina-o como
   `AGENTEHT_EMAIL_PADRAO`: ele só vale para atas sem destinatários e em
   modo teste.

## 5. Riscos e limitações

- **Plano gratuito do Gemini**: nos termos do plano gratuito da API, o
  Google pode usar o conteúdo enviado para melhorar os produtos, incluindo
  revisão humana. Com reuniões reais, isso é o risco principal. Confira os
  termos vigentes.
- **Áudio não é anonimizável**: a gravação vai inteira ao Gemini para ser
  transcrita. `--anonimizar` só protege a etapa seguinte, a análise do texto,
  e o terminal avisa isso.
- **A anonimização é por regras e não é perfeita**:
  - Pega participantes do formato "Nome: fala", os termos da lista, e-mails,
    telefones, CPFs e CNPJs válidos.
  - **Não pega**:
    - nomes de clientes, empresas ou pessoas citadas que não falaram e não
      estão em `config/termos_sensiveis.txt`;
    - sobrenomes ditos sozinhos;
    - apelidos;
    - endereços, placas e outros documentos;
    - dados soletrados ou escritos de forma incomum.
  - Pode mascarar demais em casos raros (um número de 8 dígitos com hífen
    vira telefone).
  - No histórico, os nomes das atas antigas são protegidos quando são
    responsáveis de tarefas ou falantes de uma transcrição ainda guardada;
    nomes que só aparecem no texto livre dessas atas podem passar.
  - O primeiro nome volta na ata como o nome completo do participante.
- **A cadeia da auditoria não tem âncora externa**: quem tem acesso ao
  arquivo pode reescrever a cadeia inteira de forma coerente, ou cortar as
  últimas linhas, sem que `verificar` perceba. Guarde o último hash fora da
  máquina para ter essa garantia.
- **A exclusão não alcança tudo**:
  - Os backups feitos antes da exclusão ainda contêm a ata até o expurgo, e
    os 3 mais recentes nunca são expurgados automaticamente.
  - Cartões do Trello são arquivados, não apagados.
  - E-mails já enviados continuam com os destinatários e no provedor.
  - Os logs em `data/*.log` e eventos antigos da auditoria (por exemplo o
    nome do arquivo em `ata_gerada`) não são reescritos, porque a auditoria
    é append-only.
  - A transcrição original que você forneceu (em `samples/` ou em outra
    pasta) não é apagada.
- **Depende da máquina**: o banco, os backups e o cache ficam em disco sem
  criptografia própria. Use a criptografia do sistema (BitLocker, por
  exemplo) e controle quem acessa a máquina.

## 6. Considerações sobre a LGPD

> Não é aconselhamento jurídico.

- **Base legal**: o tratamento precisa de uma base legal (art. 7º), como
  execução de contrato, legítimo interesse (com teste de balanceamento) ou
  consentimento. Defina e registre qual se aplica às reuniões gravadas.
- **Ciência dos participantes**: avise no início da reunião que ela é
  gravada ou transcrita, que um sistema de IA de terceiro (Google) processa
  o conteúdo e para quê. Princípio da transparência, art. 6º, VI.
- **Direitos do titular** (art. 18):
  - acesso: `atas ver`;
  - correção: reanalisar a transcrição ou rejeitar a ata;
  - eliminação: `atas excluir --confirmar`, considerando os backups e os
    sistemas externos descritos acima;
  - informação sobre compartilhamento: a tabela da seção 2.
- **Minimização e necessidade** (art. 6º, III): use a anonimização, mantenha
  a lista de termos sensíveis, rode o `limpar-dados` periodicamente e
  restrinja os prazos de retenção ao necessário.
- **Transferência internacional** (art. 33): o Gemini processa os dados fora
  do Brasil; isso precisa de base adequada (por exemplo, cláusulas
  contratuais).
- **Operadores**: Google (Gemini), Atlassian (Trello) e o provedor de e-mail
  tratam dados em seu nome. Formalize com acordos de tratamento de dados.
- **Segurança e registro** (arts. 37 e 46): a auditoria registra as
  operações sem guardar conteúdo, o que ajuda a manter o registro das
  atividades de tratamento.

## 7. Recomendações para uso real

1. **Troque o plano gratuito do Gemini** por um plano pago, ou pelo Vertex
   AI, cujos termos excluem o uso dos dados para treinamento. Confira os
   termos e a região de processamento.
2. **Assine acordos de tratamento de dados (DPA)** com o Google e a
   Atlassian, e use um provedor de e-mail corporativo.
3. **Ligue a anonimização** (`AGENTEHT_ANONIMIZAR=1`) e mantenha
   `config/termos_sensiveis.txt` com nomes de clientes, projetos e
   fornecedores.
4. **Prefira transcrições do Teams** (`.vtt`/`.docx`) a gravações: a
   conversão é local e a anonimização vale para tudo o que sai.
5. **Mantenha a revisão humana ligada** e revise o que vai para o Trello e
   para o e-mail.
6. **Agende o `limpar-dados --aplicar`** (por exemplo, semanalmente) e
   ajuste os prazos de retenção.
7. **Anote o último hash** de `auditoria verificar` periodicamente fora da
   máquina.
8. **Criptografe o disco** e restrinja o acesso à pasta do projeto.
9. **Informe os participantes** e registre a base legal antes de usar com
   reuniões reais.
