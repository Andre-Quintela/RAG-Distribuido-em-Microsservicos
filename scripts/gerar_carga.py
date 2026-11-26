"""
Dispara N perguntas ASSINCRONAS pelo gateway para encher a fila.

  python scripts/gerar_carga.py --n 60 [--atraso]

--atraso liga o caos "atraso" no LLM (cada resposta leva ~LLM_ATRASO_S), para a
fila crescer de verdade - combine com scripts/autoescalar.py e o /painel.
Usa o usuario admin (precisa do papel para ligar o caos); o rate limit do
gateway vale por usuario, entao o script respeita o 429 e espera o Retry-After.
"""
import argparse
import random
import time

from _cliente import argumentos_comuns, sessao

PERGUNTAS = ["O que diz o teorema CAP?", "Quais sao os estados de um circuit breaker?",
             "Por que o processamento de mensagens deve ser idempotente?",
             "Como o Raft elege um lider?", "O que e consistencia eventual?",
             "Para que serve a replicacao?"]


def main():
    ap = argparse.ArgumentParser()
    argumentos_comuns(ap, usuario="admin", senha="admin123")
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--atraso", action="store_true", help="LLM lento (caos 'atraso')")
    args = ap.parse_args()
    s = sessao(args)

    if args.atraso:
        s.post(f"{args.url}/admin/caos", json={"modo": "atraso"}).raise_for_status()
        print("caos 'atraso' ligado no LLM (lembre de desligar: --modo nenhum em /admin/caos)")

    enviadas = 0
    while enviadas < args.n:
        r = s.post(f"{args.url}/perguntas", json={"pergunta": random.choice(PERGUNTAS)}, timeout=10)
        if r.status_code == 429:
            espera = int(r.headers.get("Retry-After", "5"))
            print(f"  429 do rate limit: aguardando {espera}s")
            time.sleep(espera)
            continue
        enviadas += 1
        print(f"  {enviadas:>3}/{args.n} HTTP {r.status_code} id={r.json().get('id')}")
    print("pronto. Acompanhe a fila em /painel ou com scripts/autoescalar.py")


if __name__ == "__main__":
    main()
