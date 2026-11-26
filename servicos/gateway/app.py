"""
API GATEWAY - porta de entrada UNICA da plataforma (o resto da rede e interna).

Responsabilidades (o que o cliente ganha sem os servicos saberem):
  - autenticacao JWT e autorizacao por papel (usuario | admin)   -> autenticacao.py
  - rate limit por cliente, compartilhado entre replicas (Redis) -> limite.py
  - roteamento com tempo-limite, retentativa e circuit breaker    -> internos.py
  - inicio do trace distribuido (X-Trace-Id na resposta)          -> comum/rastreamento.py
  - HTTPS: redireciona http -> https atras do proxy (FORCAR_HTTPS) + HSTS
  - metricas e painel                                             -> metricas.py, painel.html

Rotas:
  publicas : GET /saude, GET /saude/servicos, GET /metricas, GET /painel, POST /login
  usuario  : GET /eu, POST /perguntar, POST /perguntas, GET /perguntas/{id},
             GET /documentos/{id}
  admin    : POST /documentos, GET/POST /admin/caos

Rodar: uvicorn servicos.gateway.app:app --port 8000
"""
import concurrent.futures
import logging
import os
import pathlib
import time
import uuid

from servicos.comum import rastreamento

rastreamento.configurar("gateway")  # antes dos demais imports: eles ja registram logs

import jwt  # noqa: E402
from fastapi import Depends, FastAPI, HTTPException, Request  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse  # noqa: E402
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402
from starlette.routing import Match  # noqa: E402

from servicos.gateway import autenticacao, internos, limite, metricas  # noqa: E402
from servicos.gateway.autenticacao import Usuario  # noqa: E402

log = logging.getLogger("gateway")

FORCAR_HTTPS = os.getenv("FORCAR_HTTPS", "false").lower() == "true"
CONFIAR_PROXY = os.getenv("CONFIAR_PROXY", "false").lower() == "true"
TIMEOUT_PERGUNTA = float(os.getenv("GATEWAY_TIMEOUT_PERGUNTA", "30"))
ROTAS_SEM_REDIRECIONAR = {"/saude"}  # health check da plataforma de nuvem chega em http
PAINEL = pathlib.Path(__file__).with_name("painel.html")

app = FastAPI(
    title="API Gateway - Plataforma de IA como Servico (C3.A2)",
    version="1.0.0",
    description="RAG distribuido em microsservicos. Faca **POST /login**, copie o "
                "`access_token` e clique em **Authorize**.")
limitador = limite.Limitador()
_bearer = HTTPBearer(auto_error=False, description="Token JWT obtido em POST /login")
_pool = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="saude")


# ---------------------------------------------------------------- modelos
class Login(BaseModel):
    usuario: str = Field(min_length=1, max_length=64)
    senha: str = Field(min_length=1, max_length=256)


class Pergunta(BaseModel):
    pergunta: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=3, ge=1, le=10)


class Documento(BaseModel):
    texto: str = Field(min_length=1, max_length=200_000)
    origem: str = Field(default="desconhecida", max_length=200)


class Caos(BaseModel):
    modo: str = Field(description="nenhum | erro | lento | atraso")


# ---------------------------------------------------------------- borda
def ip_cliente(request: Request) -> str:
    if CONFIAR_PROXY and request.headers.get("x-forwarded-for"):
        return request.headers["x-forwarded-for"].split(",")[0].strip()
    return request.client.host if request.client else "desconhecido"


def protocolo(request: Request) -> str:
    if CONFIAR_PROXY and request.headers.get("x-forwarded-proto"):
        return request.headers["x-forwarded-proto"].split(",")[0].strip()
    return request.url.scheme


def _rota(request: Request) -> str:
    """Caminho *modelo* da rota (/perguntas/{id_p}), para nao explodir as metricas."""
    for rota in app.router.routes:
        casou, _ = rota.matches(request.scope)
        if casou == Match.FULL:
            return getattr(rota, "path", "outras")
    return "nao-encontrada"


@app.middleware("http")
async def borda(request: Request, call_next):
    inicio = time.perf_counter()
    https = protocolo(request) == "https"
    if FORCAR_HTTPS and not https and request.url.path not in ROTAS_SEM_REDIRECIONAR:
        return RedirectResponse(str(request.url.replace(scheme="https")), status_code=308)

    resposta = await call_next(request)

    ms = (time.perf_counter() - inicio) * 1000
    rota = _rota(request)
    metricas.registrar(rota, resposta.status_code, ms)

    decisao = getattr(request.state, "limite", None)
    if decisao is not None:
        resposta.headers["X-RateLimit-Limit"] = str(decisao.limite)
        resposta.headers["X-RateLimit-Remaining"] = str(decisao.restante)
    trace_id = rastreamento.trace_id_atual()
    if trace_id:
        resposta.headers["X-Trace-Id"] = trace_id
    resposta.headers["X-Content-Type-Options"] = "nosniff"
    resposta.headers["X-Frame-Options"] = "DENY"
    resposta.headers["Referrer-Policy"] = "no-referrer"
    if https:
        resposta.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"

    if rota not in ("/saude", "/metricas", "/painel"):
        # LGPD: sem IP, sem corpo, sem token - so o pseudonimo do usuario
        log.info("%s %s -> %d (%.1f ms) cliente=%s", request.method, rota,
                 resposta.status_code, ms, getattr(request.state, "usuario", "anonimo"))
    return resposta


def _aplicar_limite(request: Request, chave: str, maximo: int):
    decisao = limitador.verificar(chave, maximo)
    request.state.limite = decisao
    if not decisao.permitido:
        raise HTTPException(429, f"limite de {maximo} requisicoes por minuto excedido",
                            headers={"Retry-After": str(decisao.tentar_em_s)})


def usuario_atual(request: Request,
                  cred: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> Usuario:
    if cred is None:
        raise HTTPException(401, "token ausente: faca POST /login e envie "
                                 "'Authorization: Bearer <token>'",
                            headers={"WWW-Authenticate": "Bearer"})
    try:
        usuario = autenticacao.verificar_token(cred.credentials)
    except jwt.ExpiredSignatureError:
        raise HTTPException(401, "token expirado: faca login novamente",
                            headers={"WWW-Authenticate": 'Bearer error="invalid_token"'})
    except jwt.InvalidTokenError:
        raise HTTPException(401, "token invalido",
                            headers={"WWW-Authenticate": 'Bearer error="invalid_token"'})
    request.state.usuario = usuario.pseudonimo
    _aplicar_limite(request, usuario.pseudonimo, limite.POR_MINUTO)
    return usuario


def exigir_admin(usuario: Usuario = Depends(usuario_atual)) -> Usuario:
    if usuario.papel != "admin":
        raise HTTPException(403, "rota restrita ao papel admin")
    return usuario


def _repassar(servico, metodo, caminho, **kwargs):
    try:
        r = internos.chamar(servico, metodo, caminho, **kwargs)
    except internos.ServicoIndisponivel as erro:
        log.warning("%s", erro)
        return JSONResponse(status_code=503, content={
            "erro": str(erro), "servico": erro.servico, "degradado": True})
    return JSONResponse(status_code=r.status, content=r.corpo)


# ---------------------------------------------------------------- publicas
@app.get("/", include_in_schema=False)
def inicio():
    return {"servico": "Plataforma de IA como Servico - gateway",
            "documentacao": "/docs", "painel": "/painel", "saude": "/saude",
            "como_usar": "POST /login {usuario, senha} -> use o token em Authorization: Bearer"}


@app.get("/saude", tags=["publico"])
def saude():
    """Vivo? Rapido e sem depender dos servicos internos (health check da nuvem)."""
    return {"status": "ok", "servico": "gateway"}


def _saude_servicos():
    nomes = list(internos.URLS)
    return dict(zip(nomes, _pool.map(internos.saude, nomes)))


@app.get("/saude/servicos", tags=["publico"])
def saude_servicos():
    """Estado de cada servico interno e dos disjuntores do gateway."""
    servicos = _saude_servicos()
    todos_ok = all(s.get("status") == "ok" for s in servicos.values())
    return {"status": "ok" if todos_ok else "degradado", "servicos": servicos,
            "disjuntores_gateway": internos.estado_disjuntores()}


@app.get("/metricas", tags=["publico"])
def ver_metricas():
    """Metricas do gateway + filas e disjuntores dos servicos (alimenta o painel)."""
    servicos = _saude_servicos()
    geracao, ingestao = servicos.get("geracao", {}), servicos.get("ingestao", {})
    return {"gateway": metricas.retrato(),
            "disjuntores_gateway": internos.estado_disjuntores(),
            "fila": {"perguntas": geracao.get("perguntas_na_fila"),
                     "ingestao": ingestao.get("pendentes_na_fila")},
            "servicos": servicos}


@app.get("/painel", include_in_schema=False)
def painel():
    return FileResponse(PAINEL, media_type="text/html")


@app.post("/login", tags=["autenticacao"])
def login(dados: Login, request: Request):
    """Troca usuario e senha por um token JWT (validade: JWT_EXPIRA_MINUTOS)."""
    _aplicar_limite(request, "login:" + limite.chave_ip(ip_cliente(request)),
                    limite.LOGIN_POR_MINUTO)
    try:
        papel = autenticacao.autenticar(dados.usuario, dados.senha)
    except autenticacao.CredenciaisInvalidas:
        raise HTTPException(401, "usuario ou senha invalidos",
                            headers={"WWW-Authenticate": "Bearer"})
    request.state.usuario = autenticacao.pseudonimo(dados.usuario)
    token, expira = autenticacao.emitir_token(dados.usuario, papel)
    return {"access_token": token, "token_type": "bearer", "expira_em": expira, "papel": papel}


# ---------------------------------------------------------------- autenticadas
@app.get("/eu", tags=["autenticacao"])
def eu(usuario: Usuario = Depends(usuario_atual)):
    return {"usuario": usuario.nome, "papel": usuario.papel, "expira_em": usuario.expira_em}


@app.post("/perguntar", tags=["perguntas"])
def perguntar(p: Pergunta, usuario: Usuario = Depends(usuario_atual)):
    """Fluxo SINCRONO: gateway -> geracao -> recuperacao -> ingestao -> LLM."""
    return _repassar("geracao", "POST", "/perguntar", json=p.model_dump(),
                     timeout=TIMEOUT_PERGUNTA)


@app.post("/perguntas", status_code=202, tags=["perguntas"])
def perguntar_assincrono(p: Pergunta, usuario: Usuario = Depends(usuario_atual)):
    """Fluxo ASSINCRONO: gateway -> geracao -> [fila] -> worker. Devolve 202 + id."""
    # o id nasce aqui: se a chamada for repetida (retentativa), a geracao reconhece
    # o mesmo id e nao enfileira duas vezes -> retentativa segura
    corpo = {**p.model_dump(), "id": uuid.uuid4().hex[:16], "dono": usuario.pseudonimo}
    return _repassar("geracao", "POST", "/perguntas", json=corpo)


@app.get("/perguntas/{id_p}", tags=["perguntas"])
def consultar(id_p: str, usuario: Usuario = Depends(usuario_atual)):
    """Resultado da pergunta assincrona. So o dono (ou um admin) consegue ler."""
    if not id_p.isalnum() or len(id_p) > 32:
        raise HTTPException(422, "id invalido")
    try:
        r = internos.chamar("geracao", "GET", f"/perguntas/{id_p}")
    except internos.ServicoIndisponivel as erro:
        return JSONResponse(status_code=503, content={"erro": str(erro), "servico": erro.servico})
    if r.status == 200 and usuario.papel != "admin" and r.corpo.get("dono") != usuario.pseudonimo:
        raise HTTPException(404, "pergunta nao encontrada (ou expirou)")
    return JSONResponse(status_code=r.status, content=r.corpo)


@app.get("/documentos/{id_doc}", tags=["documentos"])
def status_documento(id_doc: str, usuario: Usuario = Depends(usuario_atual)):
    if not id_doc.isalnum() or len(id_doc) > 64:
        raise HTTPException(422, "id invalido")
    return _repassar("ingestao", "GET", f"/documentos/{id_doc}")


# ---------------------------------------------------------------- admin
@app.post("/documentos", status_code=202, tags=["documentos"])
def enviar_documentos(docs: list[Documento], usuario: Usuario = Depends(exigir_admin)):
    """Enfileira documentos para indexacao (id = hash do conteudo -> retentativa segura)."""
    if not docs or len(docs) > 100:
        raise HTTPException(422, "envie de 1 a 100 documentos por vez")
    return _repassar("ingestao", "POST", "/documentos", json=[d.model_dump() for d in docs])


@app.get("/admin/caos", tags=["admin"])
def ver_caos(usuario: Usuario = Depends(exigir_admin)):
    return _repassar("geracao", "GET", "/admin/caos")


@app.post("/admin/caos", tags=["admin"])
def mudar_caos(c: Caos, usuario: Usuario = Depends(exigir_admin)):
    """Injeta falhas no LLM para demonstrar a resiliencia (nenhum|erro|lento|atraso)."""
    return _repassar("geracao", "POST", "/admin/caos", json=c.model_dump())


rastreamento.configurar("gateway", app)
