"""
Gera o hash PBKDF2 de uma senha para a variavel USUARIOS do gateway.

  python scripts/gerar_hash_senha.py            # pergunta a senha sem ecoar
  -> pbkdf2.200000.<sal>.<hash>

Use em USUARIOS=admin:pbkdf2.200000.<sal>.<hash>:admin  (assim nem o painel
da nuvem guarda a senha em texto).
"""
import getpass
import hashlib
import secrets


def main():
    senha = getpass.getpass("senha: ")
    if senha != getpass.getpass("repita: "):
        raise SystemExit("as senhas nao conferem")
    sal = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", senha.encode(), sal, 200_000)
    print(f"pbkdf2.200000.{sal.hex()}.{dk.hex()}")


if __name__ == "__main__":
    main()
