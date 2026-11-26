"""Gateway: JWT, papeis, rate limit, roteamento resiliente e dono da pergunta."""
import os
import time

os.environ.setdefault("JWT_SEGREDO", "segredo-de-teste-com-mais-de-32-caracteres!!")
os.environ.setdefault("USUARIOS", "admin:admin123:admin,aluno:aluno123:usuario")
os.environ.setdefault("LIMITE_BACKEND", "memoria")
os.environ.setdefault("RASTREAMENTO", "nenhum")

import jwt  # noqa: E402
import pytest  # noqa: E402
import requests  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from servicos.gateway import app as gw  # noqa: E402
from servicos.gateway import autenticacao, internos, limite  # noqa: E402


@pytest.fixture
def cliente(monkeypatch):
    monkeypatch.setattr(gw, "limitador", limite.Limitador(backend="memoria"))
    for d in internos.disjuntores.values():
        d.falhas, d.estado, d.recusadas = 0, "fechado", 0
    return TestClient(gw.app)


def token(cliente, usuario="aluno", senha="aluno123"):
    r = cliente.post("/login", json={"usuario": usuario, "senha": senha})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


class FalsoBackend:
    """Substitui requests.request dentro de internos.chamar."""

    def __init__(self, respostas):
        self.respostas = list(respostas)
        self.chamadas = []

    def __call__(self, metodo, url, **kwargs):
        self.chamadas.append((metodo, url, kwargs.get("json")))
        r = self.respostas.pop(0) if len(self.respostas) > 1 else self.respostas[0]
        if isinstance(r, Exception):
            raise r
        status, corpo = r
        resp = requests.Response()
        resp.status_code = status
        resp._content = __import__("json").dumps(corpo).encode()
        return resp


def test_login_emite_jwt_valido(cliente):
    r = cliente.post("/login", json={"usuario": "aluno", "senha": "aluno123"})
    assert r.status_code == 200
    claims = jwt.decode(r.json()["access_token"], autenticacao.SEGREDO, algorithms=["HS256"],
                        issuer=autenticacao.EMISSOR)
    assert claims["sub"] == "aluno" and claims["papel"] == "usuario" and claims["exp"] > time.time()


def test_login_recusa_senha_errada_e_usuario_inexistente(cliente):
    assert cliente.post("/login", json={"usuario": "aluno", "senha": "x"}).status_code == 401
    assert cliente.post("/login", json={"usuario": "ninguem", "senha": "x"}).status_code == 401


def test_rotas_protegidas_exigem_token(cliente):
    r = cliente.post("/perguntar", json={"pergunta": "o que e CAP?"})
    assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Bearer")
    r = cliente.post("/perguntar", json={"pergunta": "x"},
                     headers={"Authorization": "Bearer nao-e-um-jwt"})
    assert r.status_code == 401 and r.json()["detail"] == "token invalido"


def test_token_expirado_e_assinatura_falsa(cliente):
    agora = int(time.time())
    base = {"sub": "aluno", "papel": "usuario", "iss": autenticacao.EMISSOR, "iat": agora - 7200}
    expirado = jwt.encode({**base, "exp": agora - 3600}, autenticacao.SEGREDO, algorithm="HS256")
    r = cliente.get("/eu", headers={"Authorization": f"Bearer {expirado}"})
    assert r.status_code == 401 and "expirado" in r.json()["detail"]
    forjado = jwt.encode({**base, "exp": agora + 60, "papel": "admin"}, "outro-segredo",
                         algorithm="HS256")
    assert cliente.get("/eu", headers={"Authorization": f"Bearer {forjado}"}).status_code == 401


def test_rota_admin_exige_papel_admin(cliente, monkeypatch):
    monkeypatch.setattr(internos.requests, "request", FalsoBackend([(200, {"modo": "nenhum"})]))
    assert cliente.get("/admin/caos", headers=token(cliente)).status_code == 403
    assert cliente.get("/admin/caos", headers=token(cliente, "admin", "admin123")).status_code == 200


def test_rate_limit_devolve_429_com_retry_after(cliente, monkeypatch):
    monkeypatch.setattr(limite, "POR_MINUTO", 3)
    cab = token(cliente)
    codigos = [cliente.get("/eu", headers=cab).status_code for _ in range(5)]
    assert codigos[:3] == [200, 200, 200] and codigos[-1] == 429
    r = cliente.get("/eu", headers=cab)
    assert int(r.headers["retry-after"]) >= 1 and r.headers["x-ratelimit-remaining"] == "0"


def test_rate_limit_janela_deslizante():
    agora = [600.0]  # inicio de uma janela de 60 s
    lim = limite.Limitador(backend="memoria", relogio=lambda: agora[0])
    assert all(lim.verificar("c", 10).permitido for _ in range(10))
    assert not lim.verificar("c", 10).permitido
    agora[0] += 60          # virou o minuto: o anterior ainda pesa ~100%
    assert not lim.verificar("c", 10).permitido
    agora[0] += 45          # 75% do minuto passou: o anterior pesa 25%
    assert lim.verificar("c", 10).permitido


def test_roteia_para_geracao_e_repassa_resposta_degradada(cliente, monkeypatch):
    degradado = {"erro": "LLM indisponivel", "degradado": True, "fontes": []}
    falso = FalsoBackend([(503, degradado)])
    monkeypatch.setattr(internos.requests, "request", falso)
    r = cliente.post("/perguntar", json={"pergunta": "o que e CAP?"}, headers=token(cliente))
    assert r.status_code == 503 and r.json() == degradado   # 503 da geracao passa como veio
    assert falso.chamadas[0][1].endswith("/perguntar")
    assert internos.disjuntores["geracao"].falhas == 0        # e NAO conta como falha


def test_retentativa_e_disjuntor_quando_servico_cai(cliente, monkeypatch):
    monkeypatch.setattr("servicos.comum.resiliencia.time.sleep", lambda _: None)
    falso = FalsoBackend([requests.ConnectionError("container fora")])
    monkeypatch.setattr(internos.requests, "request", falso)
    cab = token(cliente)
    r = cliente.post("/perguntar", json={"pergunta": "x"}, headers=cab)
    assert r.status_code == 503 and r.json()["servico"] == "geracao"
    assert len(falso.chamadas) == internos.TENTATIVAS          # repetiu
    for _ in range(3):
        cliente.post("/perguntar", json={"pergunta": "x"}, headers=cab)
    antes = len(falso.chamadas)
    r = cliente.post("/perguntar", json={"pergunta": "x"}, headers=cab)
    assert "disjuntor aberto" in r.json()["erro"] and len(falso.chamadas) == antes  # nem tentou


def test_pergunta_assincrona_leva_id_e_dono_e_so_o_dono_le(cliente, monkeypatch):
    falso = FalsoBackend([(202, {"id": "abc", "status": "pendente"})])
    monkeypatch.setattr(internos.requests, "request", falso)
    cab_aluno = token(cliente)
    assert cliente.post("/perguntas", json={"pergunta": "x"}, headers=cab_aluno).status_code == 202
    enviado = falso.chamadas[0][2]
    assert len(enviado["id"]) == 16 and enviado["dono"] == autenticacao.pseudonimo("aluno")

    registro = {"id": "abc", "status": "concluida", "dono": autenticacao.pseudonimo("aluno")}
    monkeypatch.setattr(internos.requests, "request", FalsoBackend([(200, registro)]))
    assert cliente.get("/perguntas/abc", headers=cab_aluno).status_code == 200
    monkeypatch.setitem(autenticacao.USUARIOS, "bia",
                        autenticacao.carregar_usuarios("bia:bia123:usuario")["bia"])
    assert cliente.get("/perguntas/abc", headers=token(cliente, "bia", "bia123")).status_code == 404


def test_cabecalhos_de_borda(cliente):
    r = cliente.get("/saude")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert len(r.headers.get("x-trace-id", "")) == 32 or "x-trace-id" not in r.headers


def test_redireciona_para_https_atras_do_proxy(cliente, monkeypatch):
    monkeypatch.setattr(gw, "FORCAR_HTTPS", True)
    monkeypatch.setattr(gw, "CONFIAR_PROXY", True)
    r = cliente.get("/eu", headers={"x-forwarded-proto": "http"}, follow_redirects=False)
    assert r.status_code == 308 and r.headers["location"].startswith("https://")
    assert cliente.get("/saude", headers={"x-forwarded-proto": "http"}).status_code == 200
    r = cliente.get("/saude", headers={"x-forwarded-proto": "https"})
    assert "max-age" in r.headers["strict-transport-security"]


def test_hash_de_senha_pbkdf2():
    guardado = autenticacao.gerar_hash("s3nha")
    usuarios = autenticacao.carregar_usuarios(f"ana:{guardado}:admin")
    assert autenticacao.autenticar("ana", "s3nha", usuarios) == "admin"
    with pytest.raises(autenticacao.CredenciaisInvalidas):
        autenticacao.autenticar("ana", "errada", usuarios)
