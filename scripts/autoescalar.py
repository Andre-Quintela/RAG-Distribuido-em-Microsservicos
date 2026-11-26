"""
Autoescalonamento dos workers de geracao conforme o tamanho da fila (extensao opcional).

  python scripts/autoescalar.py [--url http://127.0.0.1:8000] [--min 1] [--max 5]

Laco de controle (como um HPA do Kubernetes, so que com a metrica da fila):
  1. le `fila.perguntas` em GET /metricas do gateway;
  2. desejado = ceil(fila / MENSAGENS_POR_WORKER), limitado a [min, max];
  3. sobe na hora quando a fila cresce; so desce depois de ESFRIAR segundos
     com a fila baixa (evita ficar subindo e descendo - "flapping");
  4. aplica com `docker compose up -d --no-recreate --scale worker-geracao=N`.

Os workers novos entram no MESMO grupo de consumidores do Redis Streams e
comecam a dividir as mensagens na hora; ao remover um worker, o que ele
deixou pendente e reivindicado pelos outros (XAUTOCLAIM).
"""
import argparse
import math
import subprocess
import time

import requests

SERVICO = "worker-geracao"


def replicas_atuais() -> int:
    saida = subprocess.run(["docker", "compose", "ps", "-q", SERVICO],
                           capture_output=True, text=True, check=True).stdout
    return len([linha for linha in saida.splitlines() if linha.strip()])


def escalar(n: int):
    subprocess.run(["docker", "compose", "up", "-d", "--no-recreate", "--no-deps",
                    "--scale", f"{SERVICO}={n}", SERVICO], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--min", type=int, default=1)
    ap.add_argument("--max", type=int, default=5)
    ap.add_argument("--por-worker", type=int, default=5, help="mensagens na fila por worker")
    ap.add_argument("--intervalo", type=float, default=3)
    ap.add_argument("--esfriar", type=float, default=20, help="segundos antes de reduzir")
    args = ap.parse_args()

    atual = replicas_atuais()
    ultima_alta = time.time()
    print(f"autoescalador: {SERVICO} entre {args.min} e {args.max} (atual: {atual})")
    while True:
        try:
            fila = requests.get(f"{args.url}/metricas", timeout=5).json()["fila"]["perguntas"] or 0
        except (requests.RequestException, KeyError, ValueError) as erro:
            print(f"  sem metricas ({erro}); mantendo {atual}")
            time.sleep(args.intervalo)
            continue

        desejado = min(args.max, max(args.min, math.ceil(fila / args.por_worker)))
        agora = time.time()
        if desejado > atual:
            print(f"  fila={fila:>3} -> SUBINDO {atual} -> {desejado} workers")
            escalar(desejado)
            atual, ultima_alta = desejado, agora
        elif desejado < atual and agora - ultima_alta >= args.esfriar:
            print(f"  fila={fila:>3} -> descendo {atual} -> {desejado} workers")
            escalar(desejado)
            atual = desejado
        else:
            if desejado >= atual:
                ultima_alta = agora  # fila ainda pede o que temos: adia a reducao
            print(f"  fila={fila:>3} | workers={atual}")
        time.sleep(args.intervalo)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
