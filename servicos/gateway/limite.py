"""
Limite de requisicoes por cliente (rate limit) - Aula 8.

Algoritmo: JANELA DESLIZANTE APROXIMADA (sliding window counter).
  Guardamos um contador por cliente para o minuto atual e para o anterior;
  a contagem estimada e   atual + anterior * (fracao do minuto anterior que
  ainda esta dentro dos ultimos 60 s).
  Evita a "rajada na virada do minuto" da janela fixa (2x o limite em 1 s)
  e custa so dois INCR/GET por requisicao.

Onde fica o contador:
  - no Redis (padrao): o limite vale para TODAS as replicas do gateway;
  - em memoria, se o Redis cair (degradacao): cada replica limita sozinha.
    Preferimos continuar limitando "por replica" a deixar tudo passar.

Chave do cliente: pseudonimo do usuario (rotas autenticadas) ou o IP
(rota de login, contra forca bruta). O IP nao e gravado em log.
"""
import hashlib
import logging
import os
import threading
import time
from dataclasses import dataclass

import redis

log = logging.getLogger("limite")

JANELA = 60  # segundos
URL_REDIS = os.getenv("URL_REDIS", "redis://127.0.0.1:6379/0")
BACKEND = os.getenv("LIMITE_BACKEND", "redis")  # redis | memoria
POR_MINUTO = int(os.getenv("LIMITE_POR_MINUTO", "60"))
LOGIN_POR_MINUTO = int(os.getenv("LIMITE_LOGIN_POR_MINUTO", "10"))


@dataclass
class Decisao:
    permitido: bool
    limite: int
    restante: int
    tentar_em_s: int
    onde: str  # redis | memoria


def chave_ip(ip: str) -> str:
    # hash do IP: a chave no Redis tambem nao guarda o IP em claro
    return "ip-" + hashlib.sha256(ip.encode()).hexdigest()[:16]


class Limitador:

    def __init__(self, backend=BACKEND, url_redis=URL_REDIS, relogio=time.time):
        self._relogio = relogio
        self._memoria: dict[tuple[str, int], int] = {}
        self._trava = threading.Lock()
        self._redis = None
        self._redis_fora_ate = 0.0
        if backend == "redis":
            self._redis = redis.Redis.from_url(url_redis, socket_timeout=0.3,
                                               socket_connect_timeout=0.3)

    # ---- contadores ----
    def _contar_redis(self, chave, janela_atual):
        atual, anterior = f"limite:{chave}:{janela_atual}", f"limite:{chave}:{janela_atual - 1}"
        pipe = self._redis.pipeline()
        pipe.incr(atual)
        pipe.expire(atual, JANELA * 2)
        pipe.get(anterior)
        n_atual, _, n_anterior = pipe.execute()
        return int(n_atual), int(n_anterior or 0)

    def _contar_memoria(self, chave, janela_atual):
        with self._trava:
            self._memoria[(chave, janela_atual)] = self._memoria.get((chave, janela_atual), 0) + 1
            if len(self._memoria) > 50_000:  # limpeza das janelas velhas
                self._memoria = {k: v for k, v in self._memoria.items()
                                 if k[1] >= janela_atual - 1}
            return self._memoria[(chave, janela_atual)], self._memoria.get((chave, janela_atual - 1), 0)

    def verificar(self, chave: str, limite: int) -> Decisao:
        agora = self._relogio()
        janela_atual = int(agora // JANELA)
        decorrido = (agora % JANELA) / JANELA

        onde = "memoria"
        if self._redis is not None and agora >= self._redis_fora_ate:
            try:
                n_atual, n_anterior = self._contar_redis(chave, janela_atual)
                onde = "redis"
            except redis.RedisError as erro:
                log.warning("Redis indisponivel para o rate limit (%s); limitando em memoria", erro)
                self._redis_fora_ate = agora + 10  # nao paga o timeout a cada requisicao
        if onde == "memoria":
            n_atual, n_anterior = self._contar_memoria(chave, janela_atual)

        estimado = n_atual + n_anterior * (1 - decorrido)
        permitido = estimado <= limite
        tentar_em = 0 if permitido else max(1, int(JANELA * (1 - decorrido)) + 1)
        return Decisao(permitido, limite, max(0, int(limite - estimado)), tentar_em, onde)
