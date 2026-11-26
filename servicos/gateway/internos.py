"""
Chamadas do gateway aos servicos internos, com resiliencia (Aula 11).

Cada servico interno tem o SEU disjuntor no gateway. Composicao:

  com_retentativa( disjuntor.chamar( requests.<metodo>(timeout=...) ) )

O que conta como FALHA do servico (abre o disjuntor e pode ser repetido):
  - erro de conexao (container caiu/reiniciando) e tempo-limite;
  - HTTP 500, 502 e 504.
O que NAO conta: 4xx e 503. O 503 da geracao e uma resposta "degradada" de
proposito (LLM fora, com os trechos recuperados) - o servico em si esta vivo
e a resposta e repassada ao cliente como veio.

Retentativa: so em erro de conexao e 5xx; NUNCA em tempo-limite (a
requisicao pode estar sendo processada - repetir dobraria a espera) e nunca
com o disjuntor aberto. As rotas repetidas sao idempotentes (ver app.py).
"""
import logging
import os
from dataclasses import dataclass

import requests

from servicos.comum.circuit_breaker import CircuitBreaker, CircuitoAberto
from servicos.comum.resiliencia import TentativasEsgotadas, com_retentativa

log = logging.getLogger("internos")

URLS = {
    "geracao": os.getenv("URL_GERACAO", "http://127.0.0.1:8003"),
    "ingestao": os.getenv("URL_INGESTAO", "http://127.0.0.1:8001"),
    "recuperacao": os.getenv("URL_RECUPERACAO", "http://127.0.0.1:8002"),
}
TIMEOUT_PADRAO = float(os.getenv("GATEWAY_TIMEOUT", "5"))
TENTATIVAS = int(os.getenv("GATEWAY_TENTATIVAS", "2"))

disjuntores = {nome: CircuitBreaker(nome=nome,
                                    limite_falhas=int(os.getenv("GATEWAY_CB_FALHAS", "5")),
                                    espera_segundos=float(os.getenv("GATEWAY_CB_ESPERA", "15")))
               for nome in URLS}


class ServicoIndisponivel(Exception):
    def __init__(self, servico, motivo):
        super().__init__(f"servico '{servico}' indisponivel: {motivo}")
        self.servico = servico
        self.motivo = motivo


class _FalhaServidor(Exception):
    """5xx 'de verdade' do servico interno (conta como falha no disjuntor)."""

    def __init__(self, resposta):
        super().__init__(f"HTTP {resposta.status_code}")
        self.resposta = resposta


class _Expirou(Exception):
    """Tempo-limite: conta no disjuntor, mas nao e repetido."""


@dataclass
class Resposta:
    status: int
    corpo: object


def _corpo(r: requests.Response):
    try:
        return r.json()
    except ValueError:
        return {"detail": r.text[:500]}


def chamar(servico, metodo, caminho, *, json=None, params=None, timeout=None, repetir=True):
    url = URLS[servico] + caminho
    disjuntor = disjuntores[servico]

    def uma_vez():
        try:
            r = requests.request(metodo, url, json=json, params=params,
                                 timeout=timeout or TIMEOUT_PADRAO)
        except requests.Timeout as erro:
            raise _Expirou(str(erro)) from erro
        if r.status_code in (500, 502, 504):
            raise _FalhaServidor(r)
        return r

    try:
        r = com_retentativa(lambda: disjuntor.chamar(uma_vez),
                            tentativas=TENTATIVAS if repetir else 1,
                            nao_repetir=(CircuitoAberto, _Expirou))
    except CircuitoAberto:
        raise ServicoIndisponivel(servico, "disjuntor aberto no gateway; tente em instantes")
    except _Expirou:
        raise ServicoIndisponivel(servico, "tempo-limite esgotado")
    except TentativasEsgotadas as erro:
        ultimo = erro.ultimo_erro
        if isinstance(ultimo, _FalhaServidor):
            return Resposta(ultimo.resposta.status_code, _corpo(ultimo.resposta))
        raise ServicoIndisponivel(servico, f"{erro.tentativas} tentativas falharam "
                                           f"({type(ultimo).__name__})")
    return Resposta(r.status_code, _corpo(r))


def saude(servico, timeout=1.5):
    """Para o painel: /saude do servico sem retentativa e sem mexer no disjuntor."""
    try:
        r = requests.get(URLS[servico] + "/saude", timeout=timeout)
        r.raise_for_status()
        return r.json()
    except (requests.RequestException, ValueError) as erro:
        return {"status": "fora", "erro": type(erro).__name__}


def estado_disjuntores():
    return {nome: d.retrato() for nome, d in disjuntores.items()}
