# Plataforma de IA como Serviço — C3.A2

**Sistemas Distribuídos e Computação em Nuvem · FAESA · 2026/2** — Prof. Howard Roatti

**Grupo:** André Luiz Quintela Santos · Guilherme Ambrozio Bicaris · Emmanuel Barcelos

Projeto integrador do semestre. O RAG distribuído do C2.A2 (perguntas e respostas sobre documentos)
virou uma **plataforma cloud-native**:

- **conteinerizada:** um Dockerfile por serviço e um `docker compose up` que sobe tudo;
- **publicada** em nuvem free tier, com **HTTPS**;
- **protegida:** API Gateway com **JWT** e **rate limit**;
- **resiliente:** tempo-limite, retentativa e circuit breaker em cada salto;
- **observável:** **rastreamento distribuído** OpenTelemetry + Jaeger cobrindo gateway → fila → worker.

Construído a partir do [kit de partida C3.A2](https://github.com/howardroatti/sd-2026-2-kit-c3a2).

> **URL pública: <https://plataforma-ia-huh9.onrender.com>** · [Swagger](https://plataforma-ia-huh9.onrender.com/docs) · [painel](https://plataforma-ia-huh9.onrender.com/painel) · [saúde dos serviços](https://plataforma-ia-huh9.onrender.com/saude/servicos)
> Credenciais de teste enviadas ao professor em particular. Plano gratuito: após 15 min sem acesso, a primeira requisição leva ~1 min para acordar o serviço.

---

## Sumário

1. [Arquitetura](#arquitetura)
2. [Como executar do zero](#como-executar-do-zero)
3. [Usando a API (JWT)](#usando-a-api-jwt)
4. [Deploy em nuvem (free tier)](#deploy-em-nuvem-free-tier)
5. [Segurança: JWT, rate limit e HTTPS](#segurança-jwt-rate-limit-e-https)
6. [Resiliência](#resiliência)
7. [Observabilidade: rastreamento distribuído](#observabilidade-rastreamento-distribuído)
8. [Conformidade — LGPD](#conformidade--lgpd)
9. [Extensões opcionais](#extensões-opcionais)
10. [Endpoints](#endpoints)
11. [Relatório de trade-offs (CAP, custo, latência)](#relatório-de-trade-offs)
12. [Estrutura do repositório](#estrutura-do-repositório)
13. [Checklist do edital](#checklist-do-edital)

---

## Arquitetura

O edital pede **API Gateway + serviço de inferência + worker de fila + armazenamento vetorial**:

| Papel no edital | Componente | Responsabilidade |
|---|---|---|
| **API Gateway** | `gateway` | Única porta de entrada: JWT, papéis, rate limit, roteamento resiliente, início do trace, HTTPS, métricas |
| **Serviço de inferência** | `geracao` + `recuperacao` | Recupera os trechos relevantes (cosseno + reranking) e chama o LLM com circuit breaker |
| **Worker de fila** | `worker-geracao` (N réplicas) e `worker-ingestao` | Consomem Redis Streams: respondem perguntas assíncronas / indexam documentos |
| **Armazenamento vetorial** | `ingestao` + volume `dados` | Índice de vetores TF-IDF versionado e persistido em disco; serve o índice e vetoriza consultas |
| Broker | `redis` | Redis Streams (filas), resultados assíncronos, contadores do rate limit |
| Observabilidade | `jaeger` | Recebe os spans por OTLP e mostra os traces (UI em `:16686`) |
| Carga inicial | `semeador` | Indexa `documentos/` na primeira subida e termina |
| HTTPS (opcional) | `caddy` | Proxy reverso com TLS automático (`--profile https`) |

```mermaid
flowchart LR
    C([Cliente]) -- "HTTPS<br/>Bearer JWT" --> GW

    subgraph borda["Borda"]
        GW["API Gateway :8000<br/>JWT · rate limit · CB<br/>X-Trace-Id"]
    end

    subgraph inferencia["Inferência"]
        G[geracao]
        R["recuperacao<br/>cosseno + rerank"]
        CB{{"CB + timeout<br/>+ retry"}}
    end

    subgraph vetorial["Armazenamento vetorial"]
        I[ingestao]
        D[("volume dados/<br/>índice + vetorizador")]
    end

    Q[("Redis<br/>stream:perguntas<br/>stream:ingestao<br/>limite:*")]
    WG["worker-geracao<br/>×N (autoescala)"]
    WI[worker-ingestao]
    LLM[(LLM<br/>ou simulado)]
    J[(Jaeger)]

    GW -- "REST /perguntar, /perguntas" --> G
    GW -- "REST /documentos" --> I
    GW -. "INCR (rate limit)" .-> Q
    G -- "XADD + traceparent" --> Q
    Q -- "XREADGROUP / XACK" --> WG
    I -- XADD --> Q
    Q --> WI
    WI --> D
    I --> D
    G -- "POST /buscar" --> R
    WG -- "POST /buscar" --> R
    R -- "GET /indice · POST /vetorizar" --> I
    G --> CB
    WG --> CB
    CB --> LLM
    GW & G & WG & R & I -. "spans OTLP" .-> J
```

Somente o **gateway** (8000) e a UI do **Jaeger** (16686) são publicados no host; os demais serviços ficam
na rede interna do compose e se acham **pelo nome** (`http://geracao:8003`, `redis://redis:6379`).

### Fluxo de uma pergunta assíncrona (o trace que o Jaeger mostra)

```mermaid
sequenceDiagram
    participant C as Cliente
    participant GW as gateway
    participant G as geracao
    participant Q as Redis (stream:perguntas)
    participant W as worker-geracao
    participant R as recuperacao
    participant I as ingestao

    C->>GW: POST /login {usuario, senha}
    GW-->>C: 200 {access_token (JWT)}
    C->>GW: POST /perguntas + Bearer
    GW->>GW: valida JWT · rate limit · gera id
    GW->>G: POST /perguntas {id, dono, pergunta} (traceparent)
    G->>Q: XADD {carga, trace}
    G-->>GW: 202 {id}
    GW-->>C: 202 {id} + X-Trace-Id
    Q->>W: XREADGROUP (contexto extraído do campo trace)
    W->>R: POST /buscar
    R->>I: GET /indice?versao=N · POST /vetorizar
    W->>W: LLM com retentativa(disjuntor(tempo-limite))
    W->>Q: SET pergunta:{id} = concluida · XACK
    C->>GW: GET /perguntas/{id}
    GW->>G: GET /perguntas/{id}
    GW-->>C: 200 (só se o token for do dono)
```

Trace real exportado do Jaeger (um único `trace_id`, cinco serviços):

```
   0.0ms   52.3ms  gateway: POST /perguntas
  45.6ms    5.8ms    gateway: POST                       (requests -> geracao)
  46.9ms    4.1ms      geracao: POST /perguntas
  50.2ms    0.3ms        geracao: stream:perguntas publicar        (PRODUCER)
  50.8ms   22.3ms          worker-geracao: stream:perguntas processar   (CONSUMER)
  52.4ms   17.4ms            worker-geracao: recuperar trechos
  58.2ms   10.7ms                recuperacao: POST /buscar
  61.1ms    0.8ms                    ingestao: GET /indice
  63.9ms    2.4ms                    ingestao: POST /vetorizar
  69.9ms    1.9ms            worker-geracao: chamar llm
```

---

## Como executar do zero

Pré-requisito: **Docker** com Compose v2. Não precisa de internet, GPU nem chave de API: sem
`LLM_API_KEY`, o cliente de LLM do kit entra em **modo simulado**.

```bash
git clone https://github.com/Andre-Quintela/RAG-Distribuido-em-Microsservicos.git plataforma-ia
cd plataforma-ia

docker compose up --build          # UM comando: sobe tudo e já indexa documentos/
```

Pronto quando o `gateway` aparecer `healthy` em `docker compose ps` (cerca de 30 s na primeira vez).
O `.env` é **opcional**: sem ele valem os padrões de desenvolvimento do compose. Para mudar algo:
`cp .env.example .env`.

| Endereço | O quê |
|---|---|
| http://localhost:8000/docs | Swagger do gateway (botão **Authorize** para colar o token) |
| http://localhost:8000/painel | Painel de métricas (requisições, p95, filas, disjuntores) |
| http://localhost:16686 | Jaeger: escolha o serviço `gateway` e clique em *Find Traces* |

Usuários de desenvolvimento (variável `USUARIOS`): **`aluno` / `aluno123`** (papel `usuario`) e
**`admin` / `admin123`** (papel `admin`).

### Demonstrações (só precisam de Python + `requests`)

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    |    Linux/macOS: source .venv/bin/activate
pip install requests

python scripts/demo_fluxo.py            # 401 sem token, login, perguntas síncronas e assíncronas
python scripts/demo_resiliencia.py      # circuit breaker do LLM abrindo e fechando (como admin)
python scripts/carregar_documentos.py --pasta minha_pasta   # envia outros .txt (como admin)

# contra a URL pública:
python scripts/demo_fluxo.py --url https://<sua-url>.onrender.com --usuario <u> --senha <s>
```

Escalar os workers e ver o autoescalonamento:

```bash
docker compose up -d --scale worker-geracao=3       # manual
python scripts/autoescalar.py                       # automático, pelo tamanho da fila
python scripts/gerar_carga.py --n 30 --atraso       # (outro terminal) LLM lento + 30 perguntas
```

HTTPS local com Caddy (certificado autoassinado da CA interna do Caddy):

```bash
docker compose --profile https up --build
curl -k https://localhost/saude
python scripts/demo_fluxo.py --url https://localhost --inseguro
```

Parar: `docker compose down` (mantém índice e Redis) ou `docker compose down -v` (apaga tudo).

### Testes automatizados

```bash
pip install -r requirements-dev.txt
pytest        # 29 testes: gateway (JWT, papéis, rate limit, CB, HTTPS), trace pela fila,
              #            disjuntor, retentativa/tempo-limite, reranking, avaliação, worker
```

O **CI** (`.github/workflows/ci.yml`) roda os testes e, em seguida, **sobe a stack inteira com um comando**
numa máquina limpa e executa `demo_fluxo.py` pelo gateway, a cada push.

---

## Usando a API (JWT)

```bash
# 1. login -> token
TOKEN=$(curl -s -X POST localhost:8000/login -H "Content-Type: application/json" \
  -d '{"usuario":"aluno","senha":"aluno123"}' | python -c "import json,sys;print(json.load(sys.stdin)['access_token'])")

# 2. pergunta síncrona
curl -X POST localhost:8000/perguntar -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"pergunta":"O que diz o teorema CAP?"}'

# 3. pergunta assíncrona (fila) + consulta
curl -X POST localhost:8000/perguntas -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"pergunta":"Como o Raft elege um lider?"}'
curl localhost:8000/perguntas/<id> -H "Authorization: Bearer $TOKEN"

# sem token -> 401 ; papel usuario em rota admin -> 403 ; acima do limite -> 429 + Retry-After
curl -i -X POST localhost:8000/perguntar -d '{}'
```

---

## Deploy em nuvem (free tier)

**Plataforma:** [Render](https://render.com), plano **free**, definido como código em [`render.yaml`](render.yaml).

O Render gratuito oferece **um** web service (workers e serviços privados são pagos). Por isso, a imagem
[`deploy/render/Dockerfile`](deploy/render/Dockerfile) roda **cada microsserviço como um processo
separado** sob o `supervisord` ([`supervisord.conf`](deploy/render/supervisord.conf)): gateway, ingestão,
recuperação, geração, os dois workers, um Redis local e o semeador. Eles conversam por HTTP e Redis
Streams exatamente como no compose; só muda onde os processos moram. O trade-off (isolamento × custo
zero) está no [relatório](docs/RELATORIO-TRADEOFFS.md#2-custo). A imagem foi testada localmente e usa
~412 MiB dos 512 MiB do plano.

Passo a passo:

1. Faça push deste repositório para o GitHub.
2. Em render.com: **New → Blueprint** → selecione o repositório (o Render lê o `render.yaml`).
3. Preencha as variáveis marcadas como `sync: false`:
   - `USUARIOS`: por exemplo, `admin:<hash>:admin,aluno:<hash>:usuario`. Gere cada hash com
     `python scripts/gerar_hash_senha.py`, para que a senha não fique em texto nem no painel.
   - `LLM_API_KEY`: deixe vazia para o modo simulado.

   `JWT_SEGREDO` e `PSEUDONIMO_SEGREDO` são gerados pelo próprio Render.
4. Aguarde o build (~5–10 min). A URL deste projeto é **<https://plataforma-ia-huh9.onrender.com>**.
5. Teste: `python scripts/demo_fluxo.py --url https://plataforma-ia-huh9.onrender.com --usuario aluno --senha <senha>`.

**HTTPS:** o Render termina o TLS na borda com certificado válido; qualquer acesso `http://` é
redirecionado para `https://` (a borda do Render responde 301; o gateway, com `FORCAR_HTTPS=true`,
também redireciona com 308 caso um `http` chegue até ele), e as respostas levam `Strict-Transport-Security`.
O `/saude` não é redirecionado (é o health check interno do Render).

**CI/CD:** `autoDeploy: true` publica cada commit na `main`. No painel do Render, configure
*Auto-Deploy: After CI Checks Pass* para que só os commits com o CI verde sejam publicados.

**Alternativa (VM free tier, ex.: Oracle Always Free):** instale o Docker, aponte um domínio (ou um
`<ip>.sslip.io`) para a VM e rode
`DOMINIO=meu.dominio CONFIAR_PROXY=true FORCAR_HTTPS=true docker compose --profile https up -d --build`.
O Caddy emite o certificado Let's Encrypt sozinho, e o compose roda igual ao local.

> Limitações do free tier: o serviço hiberna após 15 min sem acesso (a primeira requisição leva ~30–60 s)
> e o disco é efêmero (o semeador reindexa `documentos/` a cada boot; as perguntas assíncronas expiram em 1 h).

---

## Segurança: JWT, rate limit e HTTPS

### Autenticação JWT ([`servicos/gateway/autenticacao.py`](servicos/gateway/autenticacao.py))

- `POST /login` confere a senha com **PBKDF2-SHA256** e devolve um JWT **HS256** com `sub`, `papel`,
  `iat`, `exp` (60 min), `iss` e `jti`.
- O gateway valida **assinatura, expiração e emissor** em toda rota protegida. Respostas: **401** sem
  token, com token inválido ou expirado (com `WWW-Authenticate: Bearer`); **403** se o papel não basta.
- **Papéis:** `usuario` pergunta e consulta; `admin` também envia documentos e liga o caos.
- Usuário inexistente custa o mesmo tempo que senha errada, para não revelar quais nomes existem.
- **Isolamento entre usuários:** a pergunta assíncrona guarda o pseudônimo do dono, e só o dono (ou um
  admin) consegue ler o resultado; para os outros a resposta é 404.
- Segredos só em variáveis de ambiente (`JWT_SEGREDO`, `USUARIOS`, `LLM_API_KEY`); o `.env` está no
  `.gitignore`.

### Rate limit ([`servicos/gateway/limite.py`](servicos/gateway/limite.py))

- **Janela deslizante aproximada** (contador do minuto atual + parte do anterior). Evita a rajada de 2×
  na virada do minuto que a janela fixa permite.
- **Por usuário** nas rotas autenticadas (`LIMITE_POR_MINUTO`, padrão 60) e **por IP** no `/login`
  (`LIMITE_LOGIN_POR_MINUTO`, padrão 10, contra força bruta).
- Contadores no **Redis**, compartilhados entre réplicas do gateway. Se o Redis cair, o limite passa a
  valer **em memória**, por réplica, em vez de liberar tudo.
- Respostas trazem `X-RateLimit-Limit` e `X-RateLimit-Remaining`; acima do limite, **429** com `Retry-After`.

### HTTPS e cabeçalhos

- Na nuvem, TLS do Render; em VM, TLS do Caddy (Let's Encrypt). Em ambos, redirecionamento 308 e HSTS.
- Cabeçalhos em toda resposta: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
  `Referrer-Policy: no-referrer`.
- Os containers do gateway rodam como **usuário não-root**, e os serviços internos não têm porta publicada.

---

## Resiliência

Os padrões aparecem **em cada salto** da requisição:

| Salto | Tempo-limite | Retentativa | Circuit breaker | Degradação |
|---|---|---|---|---|
| gateway → serviços internos | 5 s (30 s em `/perguntar`) | 2× em erro de conexão/5xx, só em rotas idempotentes | 1 por serviço (5 falhas, 15 s) | 503 `{"degradado": true}` sem segurar o cliente |
| geracao/worker → recuperacao | 10 s | 2× | 3 falhas, 15 s | 503 com mensagem clara |
| geracao/worker → LLM | `LLM_TIMEOUT` (5 s) | `LLM_TENTATIVAS` (3×), backoff 0,5 s·2ⁿ + jitter | `CB_LIMITE_FALHAS` (5), `CB_ESPERA_SEGUNDOS` (20 s) | 503 **com os trechos recuperados** |
| recuperacao → ingestao | 5 s | — | 3 falhas, 15 s | índice em cache + ranking lexical |
| worker → fila | — | mensagem sem `XACK` volta (até 3×) | — | `aguardando_dependencia` |

Composição: `com_retentativa( disjuntor.chamar( com_tempo_limite( chamada ) ) )`. Com o disjuntor aberto,
a chamada **não é repetida**: o sistema falha rápido. No gateway, tempo-limite também não é repetido,
porque a requisição pode estar em processamento e repetir dobraria a espera.

**Idempotência para a retentativa ser segura:** o id da pergunta nasce no gateway e a geração usa
`SET NX`, então uma retentativa não enfileira a mesma pergunta duas vezes. Documentos têm id igual ao
hash do conteúdo.

### Experimentos realizados

| Experimento | Resultado observado |
|---|---|
| `python scripts/demo_resiliencia.py` (LLM com caos `erro`) | 1ª pergunta: 503 em 1,99 s após 3 tentativas → disjuntor **abre** → próximas: 503 em **0,03 s** com os trechos → caos desligado + 20 s → **meio-aberto** → chamada de teste 200 → **fechado** |
| `docker compose stop geracao` + 7× `POST /perguntar` | 503 em 12,5 s e 8,5 s (2 tentativas cada) → disjuntor **do gateway** abre → 503 em **6–14 ms** |
| `docker compose stop ingestao` | recuperação responde com o índice em cache (`"modo": "lexical (degradado)"`) |
| `docker compose stop worker-geracao` + `POST /perguntas` | pergunta fica na fila (`perguntas_na_fila` no painel); ao religar, é respondida |
| 13× login errado | 8× 401, depois **429** com `Retry-After: 25` |
| `aluno` chamando `/admin/caos` | **403** |

---

## Observabilidade: rastreamento distribuído

Implementação em [`servicos/comum/rastreamento.py`](servicos/comum/rastreamento.py), com **OpenTelemetry**
e exportação **OTLP/HTTP** para o **Jaeger**:

- **HTTP:** a instrumentação do `requests` injeta o cabeçalho W3C `traceparent` em toda chamada entre
  serviços; a do FastAPI o lê e continua o trace.
- **Fila:** o Redis Streams não tem cabeçalhos. Por isso, [`fila.publicar`](servicos/comum/fila.py) abre
  um span **PRODUCER** e grava o `traceparent` no campo `trace` da mensagem, e `fila.consumir` abre um
  span **CONSUMER filho desse contexto**, com o atributo `fila.espera_ms` (tempo parado na fila). Assim,
  gateway → fila → worker formam **um único trace**, como no exemplo da [arquitetura](#arquitetura).
- **Spans de negócio** (`recuperar trechos`, `chamar llm`) com atributos (estado do disjuntor, top_k, modo
  da recuperação) e **eventos** de resiliência: `retentativa`, `tempo-limite estourado`,
  `disjuntor` (fechado → aberto) e `disjuntor recusou`. Dá para ver no Jaeger por que uma requisição demorou.
- **Logs correlacionados:** todo log sai com `trace=<trace_id>`, e o gateway devolve `X-Trace-Id` em toda
  resposta. Copie o id e busque no Jaeger ou nos logs (`docker compose logs | grep <id>`).
- **Métricas e painel:** `GET /metricas` (JSON) e `GET /painel` (HTML) mostram requisições, p50/p95/p99
  por rota, 401/403/429, tamanho das filas, estado de todos os disjuntores e saúde dos serviços.
- Rotas de sondagem (`/saude`, `/metricas`, `/painel`) não geram spans, para não poluir o Jaeger.

Exportador configurável por `RASTREAMENTO`: `otlp` (padrão no compose), `console` ou `nenhum` (padrão
no Render, onde o Jaeger não cabe na memória gratuita; os `trace_id` continuam nos logs).

---

## Conformidade — LGPD

### Quais dados são tratados, para quê e por quanto tempo

| Dado | Onde fica | Finalidade | Retenção |
|---|---|---|---|
| **Nome de usuário e hash da senha** (PBKDF2) | variável de ambiente `USUARIOS` (memória do gateway) | autenticar o acesso | enquanto a conta estiver configurada; nunca gravado em disco pela aplicação |
| **Token JWT** (contém o nome de usuário e o papel) | só com o cliente; o gateway não armazena | autorizar cada requisição | expira em **60 min** (`JWT_EXPIRA_MINUTOS`) |
| **Texto da pergunta** — pode conter dado pessoal, se o usuário o digitar | memória durante o processamento; no fluxo assíncrono, Redis (`pergunta:{id}` e mensagem do stream) | gerar a resposta | `pergunta:{id}` expira em **1 h** (TTL); o stream guarda no máximo **10.000** mensagens (as antigas são descartadas) |
| **Pseudônimo do usuário** (HMAC-SHA256 do nome com segredo próprio, não reversível) | logs do gateway, campo `dono` da pergunta, chaves do rate limit | auditoria, isolamento entre usuários, limitar abuso | logs: retenção da plataforma (Render free ~7 dias; compose até `docker compose down`); `dono`: 1 h; rate limit: **2 min** |
| **Endereço IP** | **apenas em memória**, transformado em hash para a chave do rate limit do `/login` | proteger o login contra força bruta | chave expira em **2 min**; o IP **não** é gravado em log nem em trace |
| **Documentos indexados** (`documentos/*.txt`, conteúdo técnico das aulas) | volume `dados/` | base de conhecimento do RAG | até serem removidos (`docker compose down -v`); efêmero no Render |
| **Pergunta enviada ao LLM externo** (só se `LLM_API_KEY` estiver configurada) | provedor do LLM | gerar a resposta | conforme a política do provedor; **no modo simulado nada sai da plataforma** |

### Medidas adotadas

- **Minimização:** não pedimos nome real, e-mail nem CPF. Os logs registram só método, rota, status,
  duração, `trace_id` e o **pseudônimo**, sem corpo da requisição, token, senha ou IP.
- **Log de acesso do uvicorn desligado** (`--no-access-log`), porque ele grava o IP do cliente.
- **Traces anonimizados:** a instrumentação HTTP gravaria IP e user-agent; um hook sobrescreve esses
  atributos com `[removido]` antes da exportação. O texto da pergunta não vai para os spans.
- **Senhas** só como hash PBKDF2 (200 mil iterações para hashes gerados pelo script).
- **Segurança da transmissão:** HTTPS obrigatório no serviço publicado (redirecionamento + HSTS).
- **Retenção limitada por padrão:** TTL de 1 h nos resultados, de 2 min no rate limit e teto de tamanho
  nas filas.
- **Base legal e direitos do titular:** o uso é acadêmico e demonstrativo, com base no
  consentimento/legítimo interesse do usuário cadastrado. Para eliminação, basta remover o usuário de
  `USUARIOS`: os dados associados (perguntas, pseudônimo no rate limit) expiram sozinhos em até 1 h.
  Recomendação aos usuários: **não digitar dados pessoais nas perguntas**.

Verificação feita: após rodar todas as demos, `docker compose logs | grep -E "172\.[0-9]+|aluno123|admin123|Bearer ey"`
retornou **0 ocorrências**.

---

## Extensões opcionais

| Extensão | Status | Onde |
|---|---|---|
| Autoescalonamento de workers pelo tamanho da fila | ✅ | [`scripts/autoescalar.py`](scripts/autoescalar.py): com o LLM lento (`gerar_carga.py --atraso`), fila 24 → **1 → 5 workers** → fila zerada → volta a 1 após o resfriamento |
| CI/CD publicando a cada commit | ✅ | [`.github/workflows/ci.yml`](.github/workflows/ci.yml) (testes + compose real + teste de fumaça) e `autoDeploy` do [`render.yaml`](render.yaml) |
| Painel de métricas | ✅ | `GET /painel` no gateway ([`painel.html`](servicos/gateway/painel.html)) |
| Componente serverless / borda | — | não implementado |
| Manifests de Kubernetes | — | não implementado |

Do C2.A2 continuam: reranking, citação das fontes, avaliação automática da resposta e índice persistido.

---

## Endpoints

Todos pelo **gateway** (os serviços internos não são expostos).

| Acesso | Método e rota | Descrição |
|---|---|---|
| público | `GET /saude` | Gateway vivo (health check da nuvem) |
| público | `GET /saude/servicos` | Saúde de cada serviço interno + disjuntores do gateway |
| público | `GET /metricas` · `GET /painel` | Métricas (JSON) e painel (HTML) |
| público | `POST /login` | `{usuario, senha}` → `{access_token, token_type, expira_em, papel}` |
| usuario | `GET /eu` | Dados do token |
| usuario | `POST /perguntar` | Fluxo síncrono → `{resposta, fontes, avaliacao, ...}` ou 503 degradado |
| usuario | `POST /perguntas` | Fluxo assíncrono (fila) → **202** `{id}` |
| usuario | `GET /perguntas/{id}` | `pendente`, `processando`, `aguardando_dependencia`, `concluida` ou `falhou` (só o dono) |
| usuario | `GET /documentos/{id}` | Documento já indexado? |
| admin | `POST /documentos` | Enfileira `[{texto, origem}]` (1 a 100) → **202** |
| admin | `GET/POST /admin/caos` | Injeção de falhas no LLM: `nenhum`, `erro`, `lento` ou `atraso` |

Toda resposta traz `X-Trace-Id`; as autenticadas trazem também `X-RateLimit-Limit` e `X-RateLimit-Remaining`.

---

## Relatório de trade-offs

O relatório completo, com as medições, está em **[docs/RELATORIO-TRADEOFFS.md](docs/RELATORIO-TRADEOFFS.md)**. Resumo:

- **CAP:** a plataforma é **AP** onde dá: a recuperação usa o índice em cache, a ingestão é
  eventualmente consistente, o rate limit cai para memória e a fila absorve quedas. A autenticação é
  **sem estado** (JWT), então não depende de nada que possa particionar. O Redis único é o ponto **CP**
  consciente: sem ele, a API responde 503 em vez de inventar estado.
- **Custo:** **US$ 0/mês** (Render free + GitHub Actions). O preço é rodar os processos num único
  container (412 MiB de 512 MiB) e hibernar sem tráfego. O LLM, se for real, é o único custo variável,
  contido por reranking, disjuntor e rate limit.
- **Latência:** p50 **63 ms** síncrono (12 ms dentro do pipeline), **53 ms** até o 202 assíncrono e
  **15 ms** da fila ao resultado. Com o disjuntor aberto, a falha volta em ~30 ms em vez de ~2 s.

---

## Estrutura do repositório

```
├── servicos/
│   ├── gateway/               # API GATEWAY - app.py, autenticacao.py (JWT), limite.py (rate limit),
│   │                          #   internos.py (CB/retry/timeout), metricas.py, painel.html, Dockerfile
│   ├── comum/                 # código compartilhado (copiado para cada imagem)
│   │   ├── rastreamento.py    # OpenTelemetry: tracer, logs com trace_id, anonimização
│   │   ├── fila.py            # Redis Streams + propagação do trace pela mensagem
│   │   ├── circuit_breaker.py # disjuntor thread-safe (eventos no span)
│   │   ├── resiliencia.py     # tempo-limite e retentativa com backoff exponencial
│   │   ├── embeddings.py      # do kit - TF-IDF offline
│   │   ├── llm.py             # do kit - cliente de LLM com modo simulado
│   │   └── texto.py           # normalização de termos
│   ├── ingestao/              # ARMAZENAMENTO VETORIAL - app, worker, armazenamento, semear, Dockerfile
│   ├── recuperacao/           # INFERÊNCIA (busca) - app, rerank, Dockerfile
│   └── geracao/               # INFERÊNCIA (LLM) + WORKER - app, pipeline, worker, caos, respostas, Dockerfile
├── deploy/
│   ├── Caddyfile              # HTTPS (docker compose --profile https)
│   └── render/                # imagem de deploy (supervisord) para o Render free
├── docs/
│   ├── RELATORIO-TRADEOFFS.md # CAP, custo e latência
│   └── Edital - *.docx        # editais C2.A2 e C3.A2
├── documentos/                # base de conhecimento (.txt)
├── scripts/                   # demo_fluxo, demo_resiliencia, carregar_documentos, gerar_carga,
│                              #   autoescalar, gerar_hash_senha
├── tests/                     # pytest (29 testes)
├── .github/workflows/ci.yml   # CI: testes + compose real
├── docker-compose.yml         # sobe tudo com um comando
├── render.yaml                # deploy como código (Render Blueprint)
└── .env.example
```

---

## Checklist do edital

- [x] Microsserviços: **API Gateway + inferência + worker de fila + armazenamento vetorial**
- [x] Um Dockerfile por serviço (`servicos/*/Dockerfile`)
- [x] `docker compose up --build` sobe o sistema inteiro com **um comando** (testado no CI a cada push)
- [x] Deploy em nuvem free tier (Render, `render.yaml`) — **URL pública no topo deste README**
- [x] Tempo-limite, retentativa e circuit breaker (gateway, geração, recuperação)
- [x] Rastreamento distribuído cobrindo **gateway → fila → worker** (OpenTelemetry + Jaeger)
- [x] Autenticação **JWT** no gateway e **HTTPS** no serviço publicado
- [x] Seção **LGPD**: dados, finalidade e retenção
- [x] **Relatório de trade-offs** (CAP, custo, latência)
- [x] README com arquitetura e execução do zero
- [x] Extensões: autoescalonamento · CI/CD · painel de métricas
