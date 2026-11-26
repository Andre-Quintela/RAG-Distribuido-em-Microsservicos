"""
Demonstra o fluxo completo PELO GATEWAY: login, pergunta entra, resposta sai.

  python scripts/demo_fluxo.py [--url https://<sua-url-publica>] ["sua pergunta"]

0) POST /login -> token JWT (e uma chamada sem token, que recebe 401)
1) fluxo SINCRONO   - POST /perguntar
2) fluxo ASSINCRONO - POST /perguntas (fila) + GET /perguntas/{id}
Cada resposta traz o X-Trace-Id: procure-o no Jaeger (http://localhost:16686).
"""
import argparse
import time

import requests

from _cliente import argumentos_comuns, sessao

PERGUNTAS = [
    "O que diz o teorema CAP?",
    "Quais são os estados de um circuit breaker?",
    "Por que o processamento de mensagens deve ser idempotente?",
]


def mostrar(r):
    j = r.json()
    print(f"  HTTP {r.status_code}")
    if r.status_code != 200:
        print(f"  erro: {j.get('erro') or j.get('detail')}")
        return
    print("  resposta:", j["resposta"].replace("\n", "\n            ")[:500])
    for f in j["fontes"]:
        print(f"  fonte [{f['ref']}] {f['origem']} (score {f['score']})")
    if j.get("avaliacao"):
        a = j["avaliacao"]
        print(f"  avaliacao: fundamentacao={a['fundamentacao']} cobertura={a['cobertura']} "
              f"citacoes={a['citacoes']} aprovada={a['aprovada']}")
    print(f"  recuperacao: {j['modo_recuperacao']} | {j['duracao_ms']} ms | "
          f"trace {r.headers.get('X-Trace-Id')}")


def main():
    ap = argparse.ArgumentParser()
    argumentos_comuns(ap)
    ap.add_argument("perguntas", nargs="*")
    args = ap.parse_args()
    perguntas = args.perguntas or PERGUNTAS

    print("=== 0) Autenticacao ===")
    r = requests.post(f"{args.url}/perguntar", json={"pergunta": "x"}, timeout=10,
                      verify=not args.inseguro)
    print(f"  sem token: HTTP {r.status_code} - {r.json().get('detail')}")
    s = sessao(args)
    print(f"  login como '{args.usuario}': token JWT recebido")

    print("\n=== 1) Fluxo SINCRONO: POST /perguntar ===")
    for p in perguntas:
        print(f"\n> {p}")
        mostrar(s.post(f"{args.url}/perguntar", json={"pergunta": p}, timeout=60))

    print("\n=== 2) Fluxo ASSINCRONO: POST /perguntas -> fila -> worker-geracao ===")
    p = perguntas[-1]
    r = s.post(f"{args.url}/perguntas", json={"pergunta": p}, timeout=10)
    j = r.json()
    print(f"\n> {p}\n  HTTP {r.status_code}: id={j['id']} status={j['status']} "
          f"trace={r.headers.get('X-Trace-Id')}")
    for _ in range(120):
        time.sleep(0.5)
        registro = s.get(f"{args.url}{j['consultar']}", timeout=5).json()
        print(f"  status: {registro['status']}")
        if registro["status"] in ("concluida", "falhou"):
            break
    if registro["status"] == "concluida":
        print(f"  processada por: {registro.get('worker')}")
        res = registro["resultado"]
        print("  resposta:", res["resposta"].replace("\n", "\n            ")[:300])
        print("  fontes:", ", ".join(f["origem"] for f in res["fontes"]))


if __name__ == "__main__":
    main()
