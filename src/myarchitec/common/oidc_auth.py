"""Authentification OIDC du transport HTTP MCP : jetons JWT d'un fournisseur d'identité (ARGOS A4.1).

Exclusive du jeton statique : en mode ``oidc``, ``--auth-token`` est refusé au démarrage plutôt
qu'accepté en repli, sinon le secret statique resterait la porte la plus facile.

Argos Architect n'est ici que serveur de ressources : il ne délivre pas de jeton. Un client (Argos Supervisor) en
obtient un auprès du fournisseur, par ``client_credentials``, et le présente en ``Bearer``.
"""

from __future__ import annotations

import json
import logging
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import anyio
import jwt
from starlette.responses import JSONResponse

logger = logging.getLogger(__name__)

# Asymétriques seulement : un HS256 se vérifierait avec une clé que le client connaît aussi.
DEFAULT_ALGORITHMS = ("RS256", "ES256", "PS256")


class OidcUnavailableError(RuntimeError):
    """Les clés du fournisseur ne peuvent pas être lues : se réauthentifier n'y changerait rien."""


@dataclass(frozen=True)
class OidcSettings:
    """Ce qu'un jeton doit satisfaire.

    ``issuer`` est comparé tel quel au claim ``iss`` ; ``audience`` doit figurer dans ``aud`` ;
    ``scope`` (facultatif) doit figurer dans ``scope`` (séparé par des espaces) ou ``scp``.
    ``jwks_uri`` absent, il est découvert par ``<issuer>/.well-known/openid-configuration`` au
    premier appel, pas au démarrage : un fournisseur indisponible un instant coûte des 503, pas le
    serveur entier.
    """

    issuer: str
    audience: str
    scope: str | None = None
    jwks_uri: str | None = None
    algorithms: tuple[str, ...] = DEFAULT_ALGORITHMS
    leeway_seconds: int = 30

    def __post_init__(self) -> None:
        if not (self.issuer or "").strip():
            raise ValueError("Mode OIDC : l'émetteur (--oidc-issuer) est obligatoire.")
        if not (self.audience or "").strip():
            raise ValueError("Mode OIDC : l'audience (--oidc-audience) est obligatoire.")
        weak = [alg for alg in self.algorithms if alg.upper().startswith("HS") or alg.lower() == "none"]
        if weak:
            raise ValueError(f"Mode OIDC : algorithmes symétriques ou nuls refusés : {', '.join(weak)}.")


def _discover_jwks_uri(issuer: str, timeout: float = 5.0) -> str:
    url = issuer.rstrip("/") + "/.well-known/openid-configuration"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - URL de configuration
            document = json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise OidcUnavailableError(f"Découverte OIDC impossible sur {url} : {exc}") from exc
    jwks_uri = document.get("jwks_uri") if isinstance(document, dict) else None
    if not jwks_uri:
        raise OidcUnavailableError(f"{url} ne publie pas de jwks_uri.")
    return str(jwks_uri)


class JwksKeyResolver:
    """Trouve la clé de signature d'un jeton (par ``kid``) dans le JWKS du fournisseur, mis en cache."""

    def __init__(self, settings: OidcSettings) -> None:
        self._settings = settings
        self._client: jwt.PyJWKClient | None = None

    def __call__(self, token: str) -> Any:
        try:
            if self._client is None:
                uri = self._settings.jwks_uri or _discover_jwks_uri(self._settings.issuer)
                self._client = jwt.PyJWKClient(uri, cache_keys=True, lifespan=300, timeout=5)
            return self._client.get_signing_key_from_jwt(token).key
        except jwt.PyJWKClientConnectionError as exc:
            raise OidcUnavailableError(str(exc)) from exc


class OidcBearerASGIApp:
    """Middleware ASGI : ``Authorization: Bearer <JWT>`` signé par l'émetteur configuré.

    ``/health`` reste public pour les sondes. Réponses : 401 sans jeton ou jeton invalide, 403 si
    la portée manque (ce qu'un client peut corriger en demandant la bonne), 503 si les clés du
    fournisseur sont illisibles.
    """

    def __init__(self, app: Any, settings: OidcSettings,
                 key_resolver: Callable[[str], Any] | None = None) -> None:
        self.app = app
        self.settings = settings
        self.key_resolver = key_resolver or JwksKeyResolver(settings)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        method = str(scope.get("method") or "GET").upper()
        if str(scope.get("path") or "/") == "/health" and method == "GET":
            await self.app(scope, receive, send)
            return

        token = _bearer(scope)
        if token is None:
            await self._challenge(401, None, "Jeton Bearer manquant.")(scope, receive, send)
            return
        try:
            claims = await anyio.to_thread.run_sync(self.verify, token)
        except OidcUnavailableError as exc:
            logger.warning("Clés OIDC illisibles : %s", exc)
            resp = JSONResponse({"error": "oidc_unavailable", "message": "Fournisseur d'identité injoignable."},
                                status_code=503)
            await resp(scope, receive, send)
            return
        except jwt.PyJWTError as exc:
            await self._challenge(401, "invalid_token", f"Jeton refusé : {exc}")(scope, receive, send)
            return

        if self.settings.scope and self.settings.scope not in _scopes(claims):
            await self._challenge(403, "insufficient_scope",
                                  f"Portée {self.settings.scope} absente du jeton.")(scope, receive, send)
            return
        scope.setdefault("state", {})["oidc_subject"] = claims.get("sub")
        await self.app(scope, receive, send)

    def verify(self, token: str) -> dict[str, Any]:
        """Signature, ``iss``, ``aud``, ``exp``/``nbf`` et ``sub`` ; lève ``PyJWTError`` sinon."""
        key = self.key_resolver(token)
        claims = jwt.decode(
            token,
            key=key,
            algorithms=list(self.settings.algorithms),
            audience=self.settings.audience,
            issuer=self.settings.issuer,
            leeway=self.settings.leeway_seconds,
            options={"require": ["exp", "iss", "aud", "sub"]},
        )
        if not str(claims.get("sub") or "").strip():
            raise jwt.InvalidTokenError("sub vide")
        return claims

    def _challenge(self, status: int, error: str | None, message: str) -> JSONResponse:
        params = ['realm="mcp"']
        if error:
            params.append(f'error="{error}"')
        if self.settings.scope:
            params.append(f'scope="{self.settings.scope}"')
        return JSONResponse({"error": error or "unauthorized", "message": message}, status_code=status,
                            headers={"WWW-Authenticate": "Bearer " + ", ".join(params)})


def _bearer(scope: dict[str, Any]) -> str | None:
    for raw_key, raw_val in scope.get("headers") or ():
        if raw_key.lower() == b"authorization":
            scheme, _, supplied = raw_val.decode("latin-1").strip().partition(" ")
            return supplied.strip() or None if scheme.lower() == "bearer" else None
    return None


def _scopes(claims: dict[str, Any]) -> set[str]:
    granted: set[str] = set()
    for name in ("scope", "scp"):
        value = claims.get(name)
        if isinstance(value, str):
            granted.update(value.split())
        elif isinstance(value, list):
            granted.update(str(item) for item in value)
    return granted
