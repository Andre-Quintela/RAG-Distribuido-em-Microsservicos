"""
Mensageria com Redis Streams.

Por que Streams e nao uma lista simples (LPUSH/BRPOP)?
  - grupos de consumidores: varios workers dividem as mensagens entre si;
  - confirmacao (XACK): a mensagem so sai da lista de pendentes depois de
    processada. Se o worker morrer no meio, ela fica pendente e e
    reivindicada (XAUTOCLAIM) por outro worker -> entrega "pelo menos uma vez".

Rastreamento (C3): cada mensagem leva no campo `trace` o contexto W3C do span
de quem publicou. O consumidor abre um span CONSUMER filho desse contexto, entao
o trace do Jaeger mostra gateway -> API -> [fila] -> worker -> ... sem quebra.
O tempo que a mensagem esperou na fila vira o atributo `fila.espera_ms`.
"""
import json
import logging
import os
import socket
import time

import redis
from opentelemetry.trace import SpanKind, Status, StatusCode

from servicos.comum import rastreamento

log = logging.getLogger("fila")
_tracer = rastreamento.tracer("fila")

URL_REDIS = os.getenv("URL_REDIS", "redis://127.0.0.1:6379/0")

STREAM_INGESTAO = "stream:ingestao"
STREAM_PERGUNTAS = "stream:perguntas"
GRUPO_INGESTAO = "indexadores"
GRUPO_PERGUNTAS = "geradores"


def conectar():
    return redis.Redis.from_url(URL_REDIS, decode_responses=True,
                                socket_timeout=10, socket_connect_timeout=5)


def publicar(cliente, stream, carga: dict) -> str:
    """Coloca uma mensagem (JSON) no stream e devolve o id gerado pelo Redis."""
    with _tracer.start_as_current_span(f"{stream} publicar", kind=SpanKind.PRODUCER,
                                       attributes={"messaging.system": "redis",
                                                   "messaging.destination.name": stream}) as span:
        id_msg = cliente.xadd(stream, {"carga": json.dumps(carga, ensure_ascii=False),
                                       "trace": json.dumps(rastreamento.injetar())},
                              maxlen=10_000, approximate=True)
        span.set_attribute("messaging.message.id", id_msg)
        return id_msg


def _espera_na_fila_ms(id_msg: str) -> int:
    """O id do Redis Streams comeca com o instante (ms) em que a mensagem entrou."""
    try:
        return max(0, int(time.time() * 1000) - int(id_msg.split("-")[0]))
    except (ValueError, AttributeError):
        return 0


def processar_mensagem(stream, grupo, id_msg, campos, tratar):
    """Executa tratar(carga) dentro de um span que continua o trace de quem publicou."""
    contexto = rastreamento.extrair(json.loads(campos.get("trace") or "{}"))
    with _tracer.start_as_current_span(
            f"{stream} processar", context=contexto, kind=SpanKind.CONSUMER,
            attributes={"messaging.system": "redis", "messaging.destination.name": stream,
                        "messaging.consumer.group.name": grupo,
                        "messaging.message.id": id_msg,
                        "fila.espera_ms": _espera_na_fila_ms(id_msg)}) as span:
        try:
            tratar(json.loads(campos["carga"]))
        except Exception as erro:
            span.set_status(Status(StatusCode.ERROR, repr(erro)))
            span.add_event("mensagem fica pendente (sem XACK)")
            raise


def garantir_grupo(cliente, stream, grupo):
    try:
        cliente.xgroup_create(stream, grupo, id="0", mkstream=True)
    except redis.ResponseError as erro:
        if "BUSYGROUP" not in str(erro):
            raise


def consumir(stream, grupo, tratar, consumidor=None, ocioso_ms=60_000):
    """
    Laco infinito de um worker: le mensagens do grupo, chama tratar(carga)
    e confirma com XACK. Se tratar() lancar excecao, a mensagem NAO e
    confirmada e sera reprocessada mais tarde (por este ou outro worker).
    """
    consumidor = consumidor or f"{socket.gethostname()}-{os.getpid()}"
    while True:
        try:
            cliente = conectar()
            garantir_grupo(cliente, stream, grupo)
            log.info("consumidor %s ouvindo %s (grupo %s)", consumidor, stream, grupo)
            while True:
                # 1) mensagens esquecidas por workers que morreram
                _, mensagens, _ = cliente.xautoclaim(stream, grupo, consumidor,
                                                     min_idle_time=ocioso_ms, count=10)
                # 2) mensagens novas
                if not mensagens:
                    lidas = cliente.xreadgroup(grupo, consumidor, {stream: ">"},
                                               count=10, block=5000)
                    mensagens = lidas[0][1] if lidas else []
                for id_msg, campos in mensagens:
                    if not campos:  # mensagem apagada do stream
                        cliente.xack(stream, grupo, id_msg)
                        continue
                    try:
                        processar_mensagem(stream, grupo, id_msg, campos, tratar)
                    except Exception:
                        log.exception("falha ao tratar %s; ficara pendente", id_msg)
                        continue
                    cliente.xack(stream, grupo, id_msg)
        except redis.ConnectionError as erro:
            log.error("Redis indisponivel (%s); reconectando em 3s", erro)
            time.sleep(3)


def pendentes(cliente, stream, grupo) -> int:
    """Mensagens ainda nao confirmadas: entregues sem XACK + ainda nao lidas."""
    try:
        for g in cliente.xinfo_groups(stream):
            if g["name"] == grupo:
                return int(g.get("pending") or 0) + int(g.get("lag") or 0)
        return int(cliente.xlen(stream))  # grupo ainda nao criado: nenhum worker leu
    except redis.ResponseError:
        return 0
