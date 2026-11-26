# TAREFAS - Trabalho C3.A2 (Plataforma de IA como Servico)

Projeto integrador construido sobre o RAG distribuido do C2.A2.

## Nucleo obrigatorio

- [x] **1. Autenticacao JWT no gateway** - `servicos/gateway/autenticacao.py`, `app.py`
      `POST /login` emite token HS256 (exp, iss, papel); 401 sem token/invalido/expirado; 403 sem papel.

- [x] **2. Rate limit no gateway** - `servicos/gateway/limite.py`
      Janela deslizante por usuario (e por IP no login) no Redis, com fallback em memoria; 429 + Retry-After.

- [x] **3. Dockerfile de cada servico** - `servicos/{gateway,ingestao,recuperacao,geracao}/Dockerfile`

- [x] **4. docker-compose completo** - `docker-compose.yml`
      `docker compose up --build` sobe redis, jaeger, gateway, 3 APIs, 2 workers e a carga inicial.

- [x] **5. Deploy em nuvem (free tier)** - `render.yaml`, `deploy/render/`
      URL publica: https://plataforma-ia-huh9.onrender.com

- [x] **6. Resiliencia** - `servicos/comum/{resiliencia,circuit_breaker}.py`, `servicos/gateway/internos.py`
      Tempo-limite, retentativa com backoff exponencial + jitter e circuit breaker no gateway, na geracao e na recuperacao.

- [x] **7. Observabilidade** - `servicos/comum/rastreamento.py`, `servicos/comum/fila.py`
      OpenTelemetry + Jaeger: trace unico gateway -> geracao -> fila -> worker -> recuperacao -> ingestao.

- [x] **8. HTTPS** no servico publicado - TLS do Render / Caddy (`deploy/Caddyfile`), redirecionamento + HSTS no gateway.

- [x] **9. Secao de conformidade no README** (LGPD)

- [x] **10. Relatorio de trade-offs** - `docs/RELATORIO-TRADEOFFS.md`

## Extensoes opcionais

- [x] Autoescalonamento de workers conforme o tamanho da fila - `scripts/autoescalar.py`
- [ ] Componente serverless ou na borda
- [x] CI/CD publicando automaticamente a cada commit - `.github/workflows/ci.yml` + autoDeploy do Render
- [x] Painel de metricas - `GET /painel` no gateway
- [ ] Manifests de Kubernetes

## Antes de entregar

- [x] Clone do zero e rode o comando unico - o CI faz isso a cada commit (job `compose`)
- [x] A URL publica esta no ar? (testada: login, /perguntar, /perguntas pela fila, 401/403, HTTPS)
- [x] Toda configuracao esta em variavel de ambiente (nada fixo no codigo)?
- [x] Os logs estao livres de dados pessoais? (sem IP, sem corpo, usuario pseudonimizado)
