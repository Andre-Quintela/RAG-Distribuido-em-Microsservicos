"""
Carga inicial: se o indice estiver vazio, envia os .txt de DIR_DOCUMENTOS para a
ingestao (pela fila, como qualquer cliente). Roda uma vez e termina.

Assim `docker compose up` (ou o deploy na nuvem, cujo disco e efemero) ja sobe
com a base de documentos indexada. E idempotente: o id do documento e o hash
do conteudo, e o worker ignora o que ja estiver no indice.

Rodar: python -m servicos.ingestao.semear
"""
import logging
import os
import pathlib
import sys
import time

import requests

from servicos.comum import rastreamento

URL_INGESTAO = os.getenv("URL_INGESTAO", "http://127.0.0.1:8001")
DIR_DOCUMENTOS = pathlib.Path(os.getenv("DIR_DOCUMENTOS", "documentos"))
ESPERA_MAX_S = float(os.getenv("SEMEAR_ESPERA_S", "120"))

log = logging.getLogger("semear")


def _saude():
    return requests.get(f"{URL_INGESTAO}/saude", timeout=3).json()


def main():
    rastreamento.configurar("semeador")
    limite = time.time() + ESPERA_MAX_S
    while True:  # espera a ingestao subir (no deploy de container unico nao ha depends_on)
        try:
            saude = _saude()
            break
        except requests.RequestException:
            if time.time() > limite:
                log.error("ingestao nao respondeu em %.0fs", ESPERA_MAX_S)
                return 1
            time.sleep(2)

    if saude.get("documentos"):
        log.info("indice ja tem %d documentos; nada a fazer", saude["documentos"])
        return 0
    arquivos = sorted(DIR_DOCUMENTOS.glob("*.txt"))
    if not arquivos:
        log.warning("nenhum .txt em %s", DIR_DOCUMENTOS)
        return 0

    docs = [{"texto": a.read_text(encoding="utf-8"), "origem": a.name} for a in arquivos]
    r = requests.post(f"{URL_INGESTAO}/documentos", json=docs, timeout=10)
    r.raise_for_status()
    log.info("%d documentos enfileirados; aguardando o worker indexar", len(docs))
    while time.time() < limite:
        if _saude().get("documentos", 0) >= len(docs):
            log.info("carga inicial concluida: %s", _saude())
            return 0
        time.sleep(1)
    log.warning("o worker ainda nao terminou; os documentos seguem na fila")
    return 0


if __name__ == "__main__":
    sys.exit(main())
