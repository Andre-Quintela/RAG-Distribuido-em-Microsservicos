"""
Rastreamento distribuido com OpenTelemetry (Aula 15).

Um TRACE e a historia completa de uma requisicao; cada SPAN e um trecho dela
(uma rota, uma chamada HTTP, a passagem pela fila...). O contexto do trace
viaja entre os servicos:

  - em HTTP: cabecalho `traceparent` (W3C), injetado automaticamente pela
    instrumentacao do `requests` e lido pela instrumentacao do FastAPI;
  - na FILA: o Redis Streams nao tem cabecalhos, entao `fila.publicar` grava o
    `traceparent` num campo `trace` da mensagem e `fila.consumir` o extrai
    antes de processar (ver fila.py). E isso que liga gateway -> fila -> worker
    num UNICO trace.

Exportacao (variavel RASTREAMENTO):
  otlp    -> envia por OTLP/HTTP para OTEL_EXPORTER_OTLP_ENDPOINT (Jaeger no compose)
  console -> imprime os spans no stdout (depuracao)
  nenhum  -> nao exporta, mas os ids de trace continuam nos logs e no
             cabecalho X-Trace-Id (correlacao de logs entre servicos)

LGPD: o IP e o user-agent do cliente sao removidos dos spans, e os logs
saem com o trace_id para correlacao - nunca com dados pessoais.
"""
import logging
import os

from opentelemetry import propagate, trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter

_PADRAO = "otlp" if os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT") else "nenhum"
EXPORTADOR = os.getenv("RASTREAMENTO", _PADRAO).strip().lower()

# rotas de sondagem (healthcheck, painel) nao geram spans: so poluiriam o Jaeger
ROTAS_IGNORADAS = os.getenv("RASTREAMENTO_IGNORAR", "saude,metricas,painel")

# atributos que a instrumentacao HTTP grava e que sao dado pessoal (IP, navegador)
_ATRIBUTOS_PESSOAIS = ("net.peer.ip", "net.peer.port", "http.client_ip", "client.address",
                       "client.port", "http.user_agent", "user_agent.original")

_configurado = False
_fabrica_original = logging.getLogRecordFactory()


def _fabrica_com_trace(*args, **kwargs):
    """Todo registro de log ganha trace_id/span_id do span atual (ou '-')."""
    registro = _fabrica_original(*args, **kwargs)
    ctx = trace.get_current_span().get_span_context()
    registro.trace_id = format(ctx.trace_id, "032x") if ctx.is_valid else "-"
    registro.span_id = format(ctx.span_id, "016x") if ctx.is_valid else "-"
    return registro


logging.setLogRecordFactory(_fabrica_com_trace)


def _anonimizar(span, _scope):
    if span and span.is_recording():
        for chave in _ATRIBUTOS_PESSOAIS:
            span.set_attribute(chave, "[removido]")


def configurar(servico: str, app=None):
    """Configura logs + tracer do processo. Chame uma vez, no inicio do servico."""
    global _configurado
    if not _configurado:
        logging.basicConfig(
            level=os.getenv("NIVEL_LOG", "INFO"),
            format=f"%(asctime)s [{servico}] %(levelname)s %(name)s trace=%(trace_id)s: %(message)s")

        provedor = TracerProvider(resource=Resource.create({
            "service.name": servico,
            "service.namespace": os.getenv("OTEL_SERVICE_NAME", "plataforma-ia")}))
        if EXPORTADOR == "otlp":
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
            provedor.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
        elif EXPORTADOR == "console":
            provedor.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
        trace.set_tracer_provider(provedor)

        from opentelemetry.instrumentation.requests import RequestsInstrumentor
        RequestsInstrumentor().instrument(excluded_urls=ROTAS_IGNORADAS)
        _configurado = True
        logging.getLogger("rastreamento").info("rastreamento configurado (exportador=%s)", EXPORTADOR)

    if app is not None:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        FastAPIInstrumentor.instrument_app(app, excluded_urls=ROTAS_IGNORADAS,
                                           server_request_hook=_anonimizar)


def tracer(nome: str):
    return trace.get_tracer(nome)


def injetar() -> dict:
    """Contexto do span atual serializado (ex.: {'traceparent': '00-...'})."""
    portador = {}
    propagate.inject(portador)
    return portador


def extrair(portador: dict):
    """Contexto a partir do que `injetar` produziu (para continuar o trace)."""
    return propagate.extract(portador or {})


def trace_id_atual() -> str | None:
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else None


def evento(nome: str, /, **atributos):
    """Anota um evento no span atual (retentativa, disjuntor mudando de estado...)."""
    span = trace.get_current_span()
    if span.is_recording():
        span.add_event(nome, {k: v for k, v in atributos.items() if v is not None})
