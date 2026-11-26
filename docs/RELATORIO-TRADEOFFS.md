# Relatório de trade-offs — CAP, custo e latência

**Plataforma de IA como Serviço (C3.A2)** · André Luiz Quintela Santos · Guilherme Ambrozio Bicaris · Emmanuel Barcelos

Este relatório explica as escolhas da plataforma sob três lentes: **CAP**, **custo** e **latência**.
Os números vêm de medições reais no `docker compose` local (Windows 11 + Docker Desktop, Ryzen 5 5500,
LLM em modo simulado). Para reproduzir, use os scripts em `scripts/` e o painel `/painel`.

---

## 1. CAP: o que escolhemos quando a rede particiona

O teorema CAP diz que, **durante uma partição de rede**, um sistema distribuído escolhe entre
**consistência (C)** e **disponibilidade (A)**. Partições acontecem de fato (um container cai, a rede
interna oscila), então a escolha é feita **componente por componente**:

| Componente | Escolha | Na prática |
|---|---|---|
| **Recuperação ↔ índice vetorial** | **AP** | Se a ingestão cai, a recuperação continua respondendo com o **índice em cache** (versão N) e ranking lexical. A resposta pode estar desatualizada (documentos indexados depois não aparecem), mas o sistema continua no ar. |
| **Ingestão (escrita no índice)** | **AP** com consistência **eventual** | `POST /documentos` responde **202** assim que a mensagem entra na fila. O documento só aparece nas buscas depois que o worker indexa (em ms, na prática). Quem consulta `GET /documentos/{id}` logo após o envio pode ver `indexado: false`. |
| **Perguntas assíncronas** | **AP** | A fila absorve a queda do worker ou do LLM: a pergunta fica pendente e é reprocessada (até 3 vezes). O cliente vê `pendente` ou `aguardando_dependencia`, nunca um erro de conexão. |
| **Rate limit** | **AP** | O contador fica no Redis, compartilhado entre réplicas do gateway. Se o Redis cair, cada réplica passa a limitar **em memória**: o limite global fica "frouxo" (N réplicas × limite), mas o gateway continua atendendo. Preferimos isso a recusar todo mundo (CP) ou a não limitar ninguém. |
| **Autenticação (JWT)** | **sem estado** — escapa do dilema | O token é verificado só pela assinatura: o gateway **não consulta banco nenhum**, então a autenticação não para quando algum componente particiona. O preço é que um token não pode ser revogado antes de expirar; por isso a validade é curta (60 min). |
| **Disjuntores** | **locais por processo** | Cada processo tem o seu disjuntor em memória. Não há consenso sobre "a dependência está fora": duas réplicas podem discordar por alguns segundos, mas o Redis não vira ponto único de falha da proteção. |
| **Resultado da pergunta (`pergunta:{id}`)** | **CP** dentro do Redis único | Há um único Redis (sem réplica). Se ele cair, a API de perguntas responde **503** em vez de inventar um estado. A ingestão via fila também para de aceitar. É o ponto único de falha consciente do projeto (ver custo). |

**Entrega "pelo menos uma vez" + idempotência.** Redis Streams com `XACK`/`XAUTOCLAIM` pode entregar a
mesma mensagem duas vezes. Em vez de pagar por "exatamente uma vez" (que exigiria coordenação), tornamos o
processamento **idempotente**:
- o id do documento é o hash do conteúdo, e o worker ignora o que já está no índice;
- o id da pergunta é gerado **no gateway**, e a geração usa `SET NX`, então uma retentativa do gateway não
  enfileira a pergunta duas vezes;
- perguntas já finalizadas não são reprocessadas.

---

## 2. Custo

### Onde roda e quanto custa

| Ambiente | Como | Custo |
|---|---|---|
| Desenvolvimento / correção | `docker compose up --build`: 9 containers + Jaeger | R$ 0 (máquina local) |
| **Publicado** | **Render — plano free**, 1 web service com a imagem `deploy/render/Dockerfile` | **US$ 0/mês** |
| CI | GitHub Actions (testes + compose real a cada push) | US$ 0 (minutos gratuitos) |
| Alternativa "fiel ao compose" | VM free tier (Oracle Always Free / GCP e2-micro) + `docker compose --profile https up` com Caddy | US$ 0, mas mais trabalho de operação |

### O trade-off principal: um container no deploy

No Render gratuito, **workers e serviços privados são pagos**: só um web service é grátis. Para publicar
sem custo, a imagem de deploy roda **todos os processos num único container** (supervisord):
gateway, 3 APIs, 2 workers, Redis e o semeador.

- **O que se mantém:** cada microsserviço continua sendo **um processo separado**, com o mesmo código e
  falando pelos mesmos protocolos (HTTP e Redis Streams). Se um processo morre, o supervisord o reinicia,
  e os disjuntores, a fila e a degradação funcionam igual ao compose.
- **O que se perde:** isolamento de falhas no nível da máquina (se o container cair, cai tudo),
  escalonamento independente por serviço e persistência (o disco do free tier é efêmero; o semeador
  reindexa os documentos a cada boot).
- **Memória:** o plano free dá **512 MB**. Medimos **466 MiB** na primeira versão da imagem, perigosamente
  perto do limite. Duas mudanças baixaram para **412 MiB**: import tardio do scikit-learn (a recuperação só
  precisa do cosseno, que é numpy) e `MALLOC_ARENA_MAX=2`. No compose, a soma dos containers é ~490 MiB.
- **Hibernação:** o serviço gratuito "dorme" após 15 min sem tráfego; a primeira requisição depois
  disso leva ~30–60 s (*cold start*).

**Quanto custaria fazer do jeito "certo".** Um serviço por container no Render (gateway web + 2 privados +
2 workers, plano Starter) mais um Key Value pago ficaria em torno de **US$ 40–50/mês**. Para um projeto
acadêmico, publicar de graça com a mesma arquitetura lógica vale mais do que o isolamento físico.

### Custo do LLM

Sem `LLM_API_KEY`, o LLM roda em **modo simulado** (custo zero). Com uma API real, o custo é por token e
é **o único custo que cresce com o uso**. Três decisões contêm esse custo:
1. o **reranking descarta perguntas sem trechos relevantes** antes de chamar o LLM (responde "não encontrei");
2. o **circuit breaker** não gasta chamadas contra uma API que está falhando;
3. o **rate limit por usuário** (60/min local, 30/min no deploy) limita o gasto por cliente.

### Custo da observabilidade

Jaeger em memória no compose (≈12 MiB). No deploy gratuito **não** há Jaeger (não cabe nos 512 MB). O
`trace_id` continua em **todos os logs** e no cabeçalho `X-Trace-Id`, então dá para correlacionar uma
requisição entre os processos pelo painel de logs do Render. Para ter traces na nuvem, basta apontar
`OTEL_EXPORTER_OTLP_ENDPOINT` para um backend OTLP gratuito (Grafana Cloud, Honeycomb), sem mudar código.

---

## 3. Latência

### Medições (compose local, LLM simulado)

| Operação | p50 | p95 | Observação |
|---|---|---|---|
| `POST /perguntar` (síncrono, cliente → gateway → ... → resposta) | **63 ms** | **67 ms** | 40 requisições |
| Pipeline interno da geração (recuperação + LLM + avaliação) | **11–12 ms** | — | campo `duracao_ms` |
| `POST /perguntas` (assíncrono, até o **202**) | **53 ms** | **79 ms** | o cliente é liberado aqui |
| Fila → worker → resultado gravado | **15 ms** | **15 ms** | `atualizada_em − criada_em` |
| `POST /login` (PBKDF2) | **15 ms** | — | custo proposital contra força bruta |
| Disjuntor **aberto** (LLM fora) | **30–60 ms** | — | vs. **1,7–2,0 s** com retentativas antes de abrir |
| Disjuntor do gateway **aberto** (`geracao` derrubada) | **6–14 ms** | — | vs. **4,5–12,5 s** antes de abrir |

**Onde está o tempo.** O pipeline interno leva ~12 ms; o restante dos ~63 ms é a ida e volta host
Windows → Docker Desktop (encaminhamento de porta + *delayed ACK* do TCP: o trace mostra ~40 ms só em
"http receive" no gateway). Entre containers, cada salto custa 1–3 ms. Na nuvem, a latência dominante passa
a ser a rede do cliente até o Render (~150–200 ms do Brasil até Oregon) e, com LLM real, a própria
geração (centenas de ms a segundos).

### Trade-offs de latência que aceitamos

- **O gateway é um salto a mais** (~1–3 ms internos). Em troca, autenticação, rate limit, resiliência e
  trace ficam em um lugar só, e os serviços internos não ficam expostos.
- **O assíncrono troca latência por vazão.** O cliente recebe o 202 em ~50 ms e não segura conexão
  durante o LLM. Com o LLM lento (caos `atraso`, 2 s por resposta), 30 perguntas viraram fila e o
  `autoescalar.py` subiu de **1 para 5 workers**, zerou a fila e voltou a 1. No síncrono, as mesmas
  perguntas ocupariam 30 conexões por 2 s cada.
- **A retentativa aumenta a latência da falha** (backoff 0,5 s · 2ⁿ + jitter) para esconder falhas
  transitórias. O **disjuntor limita esse custo**: depois de 5 falhas seguidas, a resposta degradada volta
  em ~30 ms, e não em ~2 s (ou ~17 s com o LLM travado em `--modo lento`).
- **O gateway não repete em tempo-limite.** Repetir uma chamada de 30 s dobraria a espera e poderia
  duplicar trabalho. Só repetimos erro de conexão e 5xx, e só em rotas idempotentes.
- **Falha lenta na primeira queda.** Com o container `geracao` parado, as primeiras chamadas levam
  4–12 s, porque o DNS interno do Docker demora a responder que o nome não existe. É exatamente o cenário
  em que o disjuntor se paga: da 3ª chamada em diante, 6 ms.
- **O índice em cache por versão** evita baixar todos os vetores a cada busca (`GET /indice?versao=N`
  devolve `inalterado`). O custo é a consistência eventual descrita na seção CAP.
- **TF-IDF em vez de embeddings neurais.** Vetorizar custa menos de 1 ms e cabe em 512 MB; um modelo
  como sentence-transformers precisaria de ~500 MB só para carregar. A qualidade do modelo não pontua neste
  trabalho, mas o custo de memória e de latência importa.
