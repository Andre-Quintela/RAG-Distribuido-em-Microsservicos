# API GATEWAY - build a partir da raiz do repositorio:
#   docker build -f servicos/gateway/Dockerfile .
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY servicos/gateway/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# comum (rastreamento, disjuntor, retentativa) + o proprio gateway
COPY servicos/__init__.py servicos/__init__.py
COPY servicos/comum servicos/comum
COPY servicos/gateway servicos/gateway

# nao roda como root
RUN useradd --create-home --uid 10001 app
USER app

EXPOSE 8000
HEALTHCHECK --interval=5s --timeout=3s --retries=10 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/saude', timeout=2)"
# --no-access-log: o log de acesso do uvicorn grava o IP do cliente (dado pessoal);
# o gateway registra o seu proprio log, sem IP (ver app.py)
CMD ["uvicorn", "servicos.gateway.app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--proxy-headers"]
