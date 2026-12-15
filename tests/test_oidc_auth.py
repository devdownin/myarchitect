"""Authentification OIDC du transport MCP (ARGOS A4.1) : JWT signé par l'émetteur, jeton statique exclu."""

from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from myarchitec.common.mcp_transport import add_transport_args, build_http_app, oidc_settings_from_args
from myarchitec.common.oidc_auth import JwksKeyResolver, OidcBearerASGIApp, OidcSettings, OidcUnavailableError

ISSUER = "http://keycloak:8080/realms/argos"
AUDIENCE = "myarchitect"


def _key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


KEY = _key()
OTHER_KEY = _key()


def _token(key: rsa.RSAPrivateKey = KEY, **overrides: Any) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {"iss": ISSUER, "aud": AUDIENCE, "sub": "service-account-kex", "exp": now + 300,
                              "iat": now, "scope": "profile myarchitec.read"}
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})


def _protected(resolver: Any = None, scope: str | None = "myarchitec.read") -> TestClient:
    async def mcp(request: Any) -> JSONResponse:
        return JSONResponse({"subject": request.scope.get("state", {}).get("oidc_subject")})

    async def health(_request: Any) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    inner = Starlette(routes=[Route("/mcp", mcp, methods=["POST"]), Route("/health", health)])
    settings = OidcSettings(issuer=ISSUER, audience=AUDIENCE, scope=scope)
    app = OidcBearerASGIApp(inner, settings, key_resolver=resolver or (lambda _token: KEY.public_key()))
    return TestClient(app)


def _post(client: TestClient, token: str | None) -> Any:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post("/mcp", json={}, headers=headers)


def test_un_jeton_valide_passe_et_le_sujet_est_transmis() -> None:
    response = _post(_protected(), _token())
    assert response.status_code == 200
    assert response.json() == {"subject": "service-account-kex"}


def test_health_reste_public() -> None:
    assert _protected().get("/health").status_code == 200


@pytest.mark.parametrize(
    "token",
    [
        None,
        _token(OTHER_KEY),
        _token(iss="http://ailleurs/realms/argos"),
        _token(aud="explorer"),
        _token(exp=int(time.time()) - 3600),
        _token(sub=None),
        "pas-un-jwt",
    ],
    ids=["absent", "autre-cle", "autre-emetteur", "autre-audience", "expire", "sans-sujet", "illisible"],
)
def test_un_jeton_absent_ou_invalide_repond_401(token: str | None) -> None:
    response = _post(_protected(), token)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"].startswith('Bearer realm="mcp"')
    if token is not None:
        assert 'error="invalid_token"' in response.headers["WWW-Authenticate"]


def test_un_jeton_hs256_signe_avec_un_secret_est_refuse() -> None:
    now = int(time.time())
    forged = jwt.encode({"iss": ISSUER, "aud": AUDIENCE, "sub": "x", "exp": now + 60, "scope": "myarchitec.read"},
                        "secret-partage-assez-long-pour-hs256-0123456789", algorithm="HS256")
    assert _post(_protected(), forged).status_code == 401


def test_une_portee_absente_repond_403_avec_la_portee_attendue() -> None:
    response = _post(_protected(), _token(scope="profile"))
    assert response.status_code == 403
    assert 'error="insufficient_scope"' in response.headers["WWW-Authenticate"]
    assert 'scope="myarchitec.read"' in response.headers["WWW-Authenticate"]


def test_la_portee_peut_venir_du_claim_scp() -> None:
    assert _post(_protected(), _token(scope=None, scp=["myarchitec.read"])).status_code == 200


def test_sans_portee_exigee_un_jeton_sans_scope_passe() -> None:
    assert _post(_protected(scope=None), _token(scope=None)).status_code == 200


def test_un_fournisseur_injoignable_repond_503() -> None:
    def unavailable(_token: str) -> Any:
        raise OidcUnavailableError("injoignable")

    assert _post(_protected(resolver=unavailable), _token()).status_code == 503


def test_les_reglages_refusent_un_manque_ou_un_algorithme_symetrique() -> None:
    with pytest.raises(ValueError, match="émetteur"):
        OidcSettings(issuer="", audience=AUDIENCE)
    with pytest.raises(ValueError, match="audience"):
        OidcSettings(issuer=ISSUER, audience=" ")
    with pytest.raises(ValueError, match="HS256"):
        OidcSettings(issuer=ISSUER, audience=AUDIENCE, algorithms=("RS256", "HS256"))


def test_le_mode_oidc_refuse_un_jeton_statique() -> None:
    from myarchitec.unified_mcp.server import create_unified_server

    with pytest.raises(ValueError, match="doit rester vide"):
        build_http_app(create_unified_server(profile="read-only"), auth_token="statique",
                       oidc=OidcSettings(issuer=ISSUER, audience=AUDIENCE))


def test_les_arguments_cli_construisent_les_reglages() -> None:
    parser = argparse.ArgumentParser()
    add_transport_args(parser)
    assert oidc_settings_from_args(parser.parse_args([])) is None
    settings = oidc_settings_from_args(parser.parse_args(
        ["--auth-mode", "oidc", "--oidc-issuer", ISSUER, "--oidc-audience", AUDIENCE, "--oidc-scope", ""]))
    assert settings == OidcSettings(issuer=ISSUER, audience=AUDIENCE, scope=None)
    with pytest.raises(ValueError, match="émetteur"):
        oidc_settings_from_args(parser.parse_args(["--auth-mode", "oidc", "--oidc-audience", AUDIENCE]))


class _Provider(BaseHTTPRequestHandler):
    """Fournisseur minimal : découverte OIDC et JWKS, comme Keycloak les publie."""

    def do_GET(self) -> None:  # noqa: N802 - API de http.server
        base = f"http://127.0.0.1:{self.server.server_port}"
        if self.path == "/.well-known/openid-configuration":
            body = {"issuer": base, "jwks_uri": base + "/certs"}
        elif self.path == "/certs":
            jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
            body = {"keys": [{**jwk, "kid": "k1", "use": "sig", "alg": "RS256"}]}
        else:
            self.send_response(404)
            self.end_headers()
            return
        payload = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_args: Any) -> None:
        pass


def test_les_cles_sont_decouvertes_par_l_emetteur_puis_mises_en_cache() -> None:
    provider = HTTPServer(("127.0.0.1", 0), _Provider)
    thread = threading.Thread(target=provider.serve_forever, daemon=True)
    thread.start()
    try:
        issuer = f"http://127.0.0.1:{provider.server_port}"
        resolver = JwksKeyResolver(OidcSettings(issuer=issuer, audience=AUDIENCE))
        token = _token(iss=issuer)
        app = OidcBearerASGIApp(Starlette(), OidcSettings(issuer=issuer, audience=AUDIENCE), key_resolver=resolver)
        assert app.verify(token)["sub"] == "service-account-kex"
        assert app.verify(token)["sub"] == "service-account-kex"
    finally:
        provider.shutdown()


def test_un_emetteur_injoignable_leve_une_indisponibilite() -> None:
    resolver = JwksKeyResolver(OidcSettings(issuer="http://127.0.0.1:9/realms/argos", audience=AUDIENCE))
    with pytest.raises(OidcUnavailableError):
        resolver(_token())
