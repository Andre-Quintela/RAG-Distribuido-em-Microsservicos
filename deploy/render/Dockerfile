# Imagem de DEPLOY no Render (free tier): todos os processos num unico container.
#
# Por que? O plano gratuito do Render oferece 1 web service com disco efemero;
# workers e servicos privados sao pagos. Aqui cada microsservico continua sendo
# um PROCESSO separado (supervisord), falando por HTTP e Redis Streams na rede
# local do container - a arquitetura e a mesma do docker-compose, so muda onde
# os processos moram. O trade-off esta em docs/RELATORIO-TRADEOFFS.md.
#
# O Render termina o TLS na borda: o servico publicado e acessado em HTTPS
# (https://<nome>.onrender.com) e o gateway redireciona http -> https.
FROM python:3.11-slim

# MALLOC_ARENA_MAX=2: menos arenas do malloc por processo multithread -> menos RAM
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 MALLOC_ARENA_MAX=2
RUN apt-get update \
 && apt-get install -y --no-install-recommends redis-server supervisor \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt requirements.txt
COPY servicos/gateway/requirements.txt requirements-gateway.txt
RUN pip install --no-cache-dir -r requirements.txt -r requirements-gateway.txt

COPY servicos servicos
COPY documentos documentos
COPY deploy/render/supervisord.conf /etc/supervisor/conf.d/plataforma.conf

ENV URL_REDIS=redis://127.0.0.1:6379/0 \
    URL_INGESTAO=http://127.0.0.1:8001 \
    URL_RECUPERACAO=http://127.0.0.1:8002 \
    URL_GERACAO=http://127.0.0.1:8003 \
    DIR_DADOS=/app/dados \
    DIR_DOCUMENTOS=/app/documentos \
    CONFIAR_PROXY=true \
    FORCAR_HTTPS=true \
    PORT=10000

EXPOSE 10000
CMD ["supervisord", "-n", "-c", "/etc/supervisor/supervisord.conf"]
