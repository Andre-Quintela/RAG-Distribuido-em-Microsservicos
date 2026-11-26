"""
Autenticacao por JWT no gateway (Aula 16).

  POST /login {usuario, senha} -> token JWT assinado (HS256) com validade curta
  demais rotas: cabecalho `Authorization: Bearer <token>` -> 401 sem token,
                token invalido ou expirado; 403 se o papel nao basta.

O token carrega: sub (usuario), papel (usuario | admin), iat, exp, iss, jti.
Como o token e assinado com JWT_SEGREDO, os servicos nao precisam consultar
banco nenhum para validar - o gateway confere a assinatura e a validade.

Usuarios (variavel USUARIOS), separados por virgula:  usuario:senha:papel
  - a senha pode vir em texto (so para desenvolvimento) ou como hash
    pbkdf2.<iteracoes>.<sal_hex>.<hash_hex>  (gere com scripts/gerar_hash_senha.py);
  - de qualquer forma, em memoria so guardamos o hash PBKDF2.
"""
import hashlib
import hmac
import logging
import os
import secrets
import time
import uuid
from dataclasses import dataclass

import jwt

log = logging.getLogger("autenticacao")

ALGORITMO = "HS256"
EMISSOR = os.getenv("JWT_EMISSOR", "plataforma-ia")
EXPIRA_MINUTOS = int(os.getenv("JWT_EXPIRA_MINUTOS", "60"))
ITERACOES = 200_000
PAPEIS = ("usuario", "admin")

SEGREDO = os.getenv("JWT_SEGREDO", "")
if not SEGREDO:
    SEGREDO = secrets.token_urlsafe(48)
    log.warning("JWT_SEGREDO nao definido: usando segredo aleatorio (tokens invalidos apos reiniciar)")
elif len(SEGREDO) < 32:
    log.warning("JWT_SEGREDO curto (%d caracteres): use 32+ em producao", len(SEGREDO))

# segredo separado para pseudonimizar usuarios em logs/metricas (LGPD)
_SEGREDO_PSEUDONIMO = os.getenv("PSEUDONIMO_SEGREDO", SEGREDO).encode()


class CredenciaisInvalidas(Exception):
    pass


@dataclass(frozen=True)
class Usuario:
    nome: str
    papel: str
    pseudonimo: str
    expira_em: int


def pseudonimo(nome: str) -> str:
    """Identificador estavel e nao reversivel do usuario (vai para logs e para a fila)."""
    return "u-" + hmac.new(_SEGREDO_PSEUDONIMO, nome.encode(), hashlib.sha256).hexdigest()[:16]


def gerar_hash(senha: str, iteracoes=ITERACOES) -> str:
    sal = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", senha.encode(), sal, iteracoes)
    return f"pbkdf2.{iteracoes}.{sal.hex()}.{dk.hex()}"


def _conferir_hash(senha: str, guardado: str) -> bool:
    _, iteracoes, sal, esperado = guardado.split(".")
    dk = hashlib.pbkdf2_hmac("sha256", senha.encode(), bytes.fromhex(sal), int(iteracoes))
    return hmac.compare_digest(dk.hex(), esperado)


def carregar_usuarios(texto: str) -> dict:
    """'admin:segredo:admin,ana:pbkdf2...:usuario' -> {nome: (hash, papel)}."""
    usuarios = {}
    for entrada in filter(None, (e.strip() for e in texto.split(","))):
        nome, _, resto = entrada.partition(":")
        senha, _, papel = resto.rpartition(":")
        if papel not in PAPEIS:  # sem papel explicito: tudo depois do nome e a senha
            senha, papel = resto, "usuario"
        if not nome or not senha:
            log.error("entrada invalida em USUARIOS (ignorada)")
            continue
        guardado = senha if senha.startswith("pbkdf2.") else gerar_hash(senha, iteracoes=50_000)
        usuarios[nome] = (guardado, papel)
    return usuarios


USUARIOS = carregar_usuarios(os.getenv("USUARIOS", ""))
if not USUARIOS:
    log.warning("nenhum usuario configurado em USUARIOS: ninguem conseguira fazer login")

_HASH_FALSO = gerar_hash(secrets.token_hex(8), iteracoes=50_000)


def autenticar(nome: str, senha: str, usuarios=None) -> str:
    """Devolve o papel do usuario ou levanta CredenciaisInvalidas."""
    usuarios = USUARIOS if usuarios is None else usuarios
    guardado, papel = usuarios.get(nome, (_HASH_FALSO, None))
    # mesmo custo para usuario inexistente: nao revela quais nomes existem
    if not _conferir_hash(senha, guardado) or papel is None:
        raise CredenciaisInvalidas("usuario ou senha invalidos")
    return papel


def emitir_token(nome: str, papel: str) -> tuple[str, int]:
    agora = int(time.time())
    expira = agora + EXPIRA_MINUTOS * 60
    token = jwt.encode({"sub": nome, "papel": papel, "iat": agora, "exp": expira,
                        "iss": EMISSOR, "jti": uuid.uuid4().hex}, SEGREDO, algorithm=ALGORITMO)
    return token, expira


def verificar_token(token: str) -> Usuario:
    """Levanta jwt.ExpiredSignatureError / jwt.InvalidTokenError se nao servir."""
    claims = jwt.decode(token, SEGREDO, algorithms=[ALGORITMO], issuer=EMISSOR,
                        options={"require": ["sub", "exp", "iat", "iss"]})
    papel = claims.get("papel")
    if papel not in PAPEIS:
        raise jwt.InvalidTokenError("papel invalido")
    return Usuario(nome=claims["sub"], papel=papel, pseudonimo=pseudonimo(claims["sub"]),
                   expira_em=claims["exp"])
