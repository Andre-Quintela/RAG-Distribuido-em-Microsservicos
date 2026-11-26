"""
Metricas do gateway, em memoria (extensao opcional: painel de metricas).

Por rota: total de requisicoes, por classe de status (2xx/4xx/5xx) e
latencias recentes (p50/p95/p99 das ultimas 500). Contadores globais de 401,
403 e 429 mostram autenticacao e rate limit funcionando.

Sao metricas de UMA replica do gateway; com varias replicas, cada uma
reporta as suas (num sistema maior isso iria para um Prometheus).
"""
import threading
import time
from collections import defaultdict, deque

_trava = threading.Lock()
_inicio = time.time()
_rotas = defaultdict(lambda: {"total": 0, "2xx": 0, "3xx": 0, "4xx": 0, "5xx": 0,
                              "latencias": deque(maxlen=500)})
_especiais = {"401": 0, "403": 0, "429": 0}


def registrar(rota: str, status: int, ms: float):
    with _trava:
        r = _rotas[rota]
        r["total"] += 1
        r[f"{min(status // 100, 5)}xx"] = r.get(f"{min(status // 100, 5)}xx", 0) + 1
        r["latencias"].append(ms)
        if str(status) in _especiais:
            _especiais[str(status)] += 1


def _percentil(valores, p):
    if not valores:
        return None
    ordenados = sorted(valores)
    return round(ordenados[min(len(ordenados) - 1, int(len(ordenados) * p))], 1)


def retrato():
    with _trava:
        rotas = {}
        for nome, r in sorted(_rotas.items()):
            lat = list(r["latencias"])
            rotas[nome] = {k: r[k] for k in ("total", "2xx", "4xx", "5xx")} | {
                "p50_ms": _percentil(lat, 0.50), "p95_ms": _percentil(lat, 0.95),
                "p99_ms": _percentil(lat, 0.99)}
        total = sum(r["total"] for r in _rotas.values())
        erros = sum(r["5xx"] for r in _rotas.values())
        return {"desde_s": round(time.time() - _inicio), "requisicoes": total,
                "erros_5xx": erros, "taxa_erro": round(erros / total, 4) if total else 0.0,
                "nao_autenticadas_401": _especiais["401"], "proibidas_403": _especiais["403"],
                "limitadas_429": _especiais["429"], "rotas": rotas}
