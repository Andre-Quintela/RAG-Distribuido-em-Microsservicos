"""
Envia os arquivos .txt de uma pasta PELO GATEWAY (como admin) e espera a indexacao.

  python scripts/carregar_documentos.py [--pasta documentos] [--url http://127.0.0.1:8000]

O `docker compose up` ja carrega documentos/ sozinho (servico semeador); use
este script para mandar outros arquivos. O gateway responde 202 na hora (os
documentos vao para a fila); o script acompanha GET /documentos/{id}.
"""
import argparse
import pathlib
import sys
import time

from _cliente import argumentos_comuns, sessao


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pasta", default="documentos")
    argumentos_comuns(ap, usuario="admin", senha="admin123")
    ap.add_argument("--espera", type=float, default=60, help="segundos para aguardar a indexacao")
    args = ap.parse_args()

    arquivos = sorted(pathlib.Path(args.pasta).glob("*.txt"))
    if not arquivos:
        sys.exit(f"nenhum .txt em {args.pasta}")
    docs = [{"texto": a.read_text(encoding="utf-8"), "origem": a.name} for a in arquivos]

    s = sessao(args)
    r = s.post(f"{args.url}/documentos", json=docs, timeout=10)
    r.raise_for_status()
    aceitos = r.json()["documentos"]
    print(f"{len(aceitos)} documentos enfileirados (HTTP {r.status_code}):")
    for d in aceitos:
        print(f"  {d['origem']:<28} id={d['id']}  mensagem={d['mensagem']}")

    print("aguardando o worker indexar", end="", flush=True)
    faltando = {d["id"]: d["origem"] for d in aceitos}
    versao = None
    limite = time.time() + args.espera
    while faltando and time.time() < limite:
        for id_doc in list(faltando):
            status = s.get(f"{args.url}/documentos/{id_doc}", timeout=5).json()
            if status["indexado"]:
                faltando.pop(id_doc)
                versao = status["versao_indice"]
        print(".", end="", flush=True)
        time.sleep(0.5)
    print()

    if faltando:
        sys.exit(f"ainda nao indexados: {list(faltando.values())} - veja os logs do worker-ingestao")
    print(f"pronto: todos indexados (indice v{versao})")


if __name__ == "__main__":
    main()
