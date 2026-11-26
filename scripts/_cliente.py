"""Cliente minimo do gateway para os scripts: login + sessao com o token JWT."""
import os

import requests

URL_PADRAO = os.getenv("URL_GATEWAY", "http://127.0.0.1:8000")


def argumentos_comuns(ap, usuario="aluno", senha="aluno123"):
    ap.add_argument("--url", default=URL_PADRAO, help="URL do gateway (local ou a publica)")
    ap.add_argument("--usuario", default=os.getenv("GATEWAY_USUARIO", usuario))
    ap.add_argument("--senha", default=os.getenv("GATEWAY_SENHA", senha))
    ap.add_argument("--inseguro", action="store_true",
                    help="aceita certificado autoassinado (Caddy em https://localhost)")


def sessao(args) -> requests.Session:
    s = requests.Session()
    s.verify = not args.inseguro
    r = s.post(f"{args.url}/login", json={"usuario": args.usuario, "senha": args.senha}, timeout=10)
    if r.status_code != 200:
        raise SystemExit(f"login falhou (HTTP {r.status_code}): {r.text}")
    s.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
    return s
