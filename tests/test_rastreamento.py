"""O contexto do trace atravessa a fila: o span do worker e filho do span de quem publicou."""
import json

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from servicos.comum import fila

exportador = InMemorySpanExporter()
# o provedor global so pode ser definido uma vez (outro teste pode ja ter configurado)
if not isinstance(trace.get_tracer_provider(), TracerProvider):
    trace.set_tracer_provider(TracerProvider())
trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(exportador))


class RedisFalso:
    def __init__(self):
        self.mensagens = []

    def xadd(self, stream, campos, **_):
        self.mensagens.append(campos)
        return "1700000000000-0"


def test_trace_atravessa_a_fila():
    exportador.clear()
    redis = RedisFalso()
    tracer = trace.get_tracer("teste")
    with tracer.start_as_current_span("POST /perguntas (gateway)") as raiz:
        fila.publicar(redis, fila.STREAM_PERGUNTAS, {"id": "p1"})
        id_trace = raiz.get_span_context().trace_id

    campos = redis.mensagens[0]
    assert "traceparent" in json.loads(campos["trace"])

    vistos = []
    fila.processar_mensagem(fila.STREAM_PERGUNTAS, fila.GRUPO_PERGUNTAS, "1700000000000-0",
                            campos, lambda carga: vistos.append(
                                trace.get_current_span().get_span_context().trace_id))

    spans = {s.name: s for s in exportador.get_finished_spans()}
    consumo = spans[f"{fila.STREAM_PERGUNTAS} processar"]
    publicacao = spans[f"{fila.STREAM_PERGUNTAS} publicar"]
    assert vistos == [id_trace]                              # worker no MESMO trace
    assert consumo.parent.span_id == publicacao.context.span_id
    assert consumo.attributes["fila.espera_ms"] > 0
