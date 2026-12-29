"""Utilitaires de transport MCP multi-protocole (`stdio`, `streamable-http`, `sse`), `/health`, Bearer ou OIDC et `/reports/`."""

from __future__ import annotations

import argparse
from collections.abc import Callable
import copy
import hashlib
import hmac
import logging
import os
from pathlib import Path
import time
from typing import Any, Literal
from urllib.parse import urlparse

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response

from .errors import AuditError
from .exclusions import ensure_within_root
from .oidc_auth import OidcBearerASGIApp, OidcSettings

_logger = logging.getLogger("myarchitec.mcp.http")

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

ALLOWED_REPORT_EXTENSIONS = frozenset(
    {".html", ".docx", ".md", ".json", ".png", ".svg", ".pdf", ".yml", ".yaml", ".csv", ".mmd", ".dsl", ".dot", ".txt"}
)


def _normalise_origin(raw: str | None) -> str | None:
    """Normalise une origine HTTP (`scheme://host[:port]`) ou retourne `None` si invalide."""
    if not raw:
        return None
    trimmed = raw.strip()
    if not trimmed or trimmed in {"*", "null"}:
        return None
    parsed = urlparse(trimmed)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return None
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment or parsed.username or parsed.password:
        return None
    host = parsed.hostname.lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = f":{parsed.port}" if parsed.port else ""
    return f"{parsed.scheme.lower()}://{host}{port}"


def _parse_allowed_origins(allowed_origins: str | None, allowed_hosts: str | None) -> frozenset[str]:
    origins: set[str] = set()
    if allowed_origins:
        for item in allowed_origins.split(","):
            norm = _normalise_origin(item)
            if norm:
                origins.add(norm)
    if allowed_hosts:
        for item in allowed_hosts.split(","):
            host = item.strip()
            if not host:
                continue
            for scheme in ("http", "https"):
                norm = _normalise_origin(f"{scheme}://{host}")
                if norm:
                    origins.add(norm)
    return frozenset(origins)


class OriginCheckASGIApp:
    """Vérifie l'en-tête HTTP `Origin` sur `/mcp`, `/sse` et `/reports/` (protection DNS rebinding MCP)."""

    def __init__(self, app: Any, allowed_origins: frozenset[str]) -> None:
        self.app = app
        self.allowed_origins = allowed_origins

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        method = str(scope.get("method") or "GET").upper()
        path = str(scope.get("path") or "/")
        if path == "/health" and method == "GET":
            await self.app(scope, receive, send)
            return

        origin = None
        for raw_key, raw_val in scope.get("headers") or ():
            if raw_key.lower() == b"origin":
                origin = raw_val.decode("latin-1").strip()
                break

        if origin is not None:
            normalised = _normalise_origin(origin)
            if normalised is None or normalised not in self.allowed_origins:
                resp = JSONResponse(
                    {
                        "error": "mcp_origin_forbidden",
                        "message": "Origine HTTP non autorisée pour ce serveur MCP (--allowed-origins).",
                    },
                    status_code=403,
                )
                await resp(scope, receive, send)
                return

        await self.app(scope, receive, send)


class RateLimitAndAuditASGIApp:
    """Quota fixe par minute par appelant + journalisation structurée des appels HTTP MCP."""

    _MAX_BUCKETS = 256

    def __init__(self, app: Any, requests_per_minute: int = 120) -> None:
        self.app = app
        self.requests_per_minute = max(0, int(requests_per_minute))
        self._buckets: dict[str, tuple[int, int]] = {}

    def _caller_key(self, scope: dict[str, Any]) -> str:
        state = scope.get("state") or {}
        if isinstance(state, dict) and state.get("oidc_subject"):
            return f"oidc:{state['oidc_subject']}"
        for raw_key, raw_val in scope.get("headers") or ():
            if raw_key.lower() == b"authorization":
                header = raw_val.decode("latin-1").strip()
                if header.lower().startswith("bearer "):
                    token = header[7:].strip()
                    if token:
                        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]
                        return f"bearer:{digest}"
        client = scope.get("client")
        host = client[0] if isinstance(client, (list, tuple)) and client else "unknown"
        return f"ip:{host}"

    def _allow(self, caller: str, now_s: float) -> tuple[bool, int]:
        if self.requests_per_minute <= 0:
            return True, 0
        minute = int(now_s // 60)
        if len(self._buckets) >= self._MAX_BUCKETS and caller not in self._buckets:
            stale = [k for k, (m, _) in self._buckets.items() if m != minute]
            for k in stale:
                self._buckets.pop(k, None)
            if len(self._buckets) >= self._MAX_BUCKETS:
                self._buckets.pop(next(iter(self._buckets)))
        bucket_min, count = self._buckets.get(caller, (minute, 0))
        if bucket_min != minute:
            count = 0
        count += 1
        self._buckets[caller] = (minute, count)
        if count > self.requests_per_minute:
            retry_after = max(1, 60 - int(now_s % 60))
            return False, retry_after
        return True, 0

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        method = str(scope.get("method") or "GET").upper()
        path = str(scope.get("path") or "/")
        if path == "/health" and method == "GET":
            await self.app(scope, receive, send)
            return

        caller = self._caller_key(scope)
        allowed, retry_after = self._allow(caller, time.time())
        if not allowed:
            _logger.warning("MCP HTTP %s %s caller=%s status=429 rate_limited", method, path, caller)
            resp = JSONResponse(
                {
                    "error": "rate_limited",
                    "message": f"Quota MCP dépassé ({self.requests_per_minute} req/min).",
                    "retry_after_seconds": retry_after,
                },
                status_code=429,
                headers={"Retry-After": str(retry_after)},
            )
            await resp(scope, receive, send)
            return

        status_code = 500
        start = time.monotonic()

        async def _send_wrapper(message: dict[str, Any]) -> None:
            nonlocal status_code
            if message.get("type") == "http.response.start":
                status_code = int(message.get("status", 500))
            await send(message)

        try:
            await self.app(scope, receive, _send_wrapper)
        finally:
            duration_ms = int((time.monotonic() - start) * 1000)
            _logger.info("MCP HTTP %s %s caller=%s status=%d duration_ms=%d", method, path, caller, status_code, duration_ms)


class BearerAuthASGIApp:
    """Middleware ASGI léger vérifiant `Authorization: Bearer <token>` (laisse `/health` public)."""

    def __init__(self, app: Any, auth_token: str) -> None:
        self.app = app
        self.auth_token = auth_token

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method") or "GET").upper()
        path = str(scope.get("path") or "/")
        if path == "/health" and method == "GET":
            await self.app(scope, receive, send)
            return

        auth_header = ""
        for raw_key, raw_val in scope.get("headers") or ():
            if raw_key.lower() == b"authorization":
                auth_header = raw_val.decode("latin-1").strip()
                break

        scheme, _, supplied = auth_header.partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(supplied.strip(), self.auth_token):
            resp = JSONResponse(
                {"error": "unauthorized", "message": "Jeton Bearer manquant ou invalide."},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await resp(scope, receive, send)
            return

        await self.app(scope, receive, send)


def register_health_route(server: MCPServer, info_fn: Callable[[], dict[str, Any]]) -> None:
    """Enregistre l'endpoint HTTP `GET /health` pour Docker Compose et les probes."""

    @server.custom_route("/health", methods=["GET"], name="health")
    async def health(_request: Request) -> Response:
        return JSONResponse(
            {"status": "ok", **info_fn()},
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )


def _collect_report_links(root: Path) -> list[str]:
    if not root.exists():
        return []
    items: list[str] = []
    candidate_dirs = [root, root / "evidence" / "charts", root / "evidence" / "diagrams"]
    for folder in candidate_dirs:
        if not folder.is_dir():
            continue
        for entry in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
            if entry.is_file() and entry.suffix.lower() in ALLOWED_REPORT_EXTENSIONS:
                items.append(entry.relative_to(root).as_posix())
    return items


def register_reports_routes(server: MCPServer, reports_dir: str | Path) -> None:
    """Expose en lecture seule les livrables d'audit sous `GET /reports/` et `GET /reports/{file_path}`."""
    existing = getattr(server, "_custom_starlette_routes", [])
    if any(getattr(r, "path", None) == "/reports" for r in existing):
        return

    root = Path(reports_dir).resolve()
    setattr(server, "_served_reports_root", root)

    async def reports_index(_request: Request) -> Response:
        from myarchitec.report_mcp.studio_gallery import render_reports_gallery_html

        files = _collect_report_links(root)
        body = render_reports_gallery_html(
            root,
            url_prefix="/reports",
            extra_raw_links=files,
        )
        return HTMLResponse(
            body,
            headers={
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "SAMEORIGIN",
                "Referrer-Policy": "no-referrer",
            },
        )

    @server.custom_route("/reports", methods=["GET"], name="reports_root")
    async def reports_root(request: Request) -> Response:
        return await reports_index(request)

    @server.custom_route("/reports/", methods=["GET"], name="reports_slash")
    async def reports_slash(request: Request) -> Response:
        return await reports_index(request)

    @server.custom_route("/reports/{file_path:path}", methods=["GET"], name="reports_file")
    async def reports_file(request: Request) -> Response:
        raw_rel = str(request.path_params.get("file_path") or "").strip()
        if not raw_rel:
            return await reports_index(request)

        norm = raw_rel.replace("\\", "/")
        parts = [p for p in norm.split("/") if p]
        if norm.startswith("/") or ".." in parts:
            return JSONResponse({"error": "forbidden", "message": "Chemin hors périmètre."}, status_code=403)

        try:
            target = ensure_within_root(root, root / norm)
        except AuditError:
            return JSONResponse({"error": "forbidden", "message": "Chemin hors périmètre."}, status_code=403)

        if target.suffix.lower() not in ALLOWED_REPORT_EXTENSIONS:
            return JSONResponse(
                {"error": "forbidden", "message": "Extension de livrable non autorisée."},
                status_code=403,
            )
        if not target.is_file():
            return JSONResponse({"error": "not_found", "message": "Livrable introuvable."}, status_code=404)

        headers = {
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "SAMEORIGIN",
            "Referrer-Policy": "no-referrer",
        }
        if target.suffix.lower() == ".docx":
            headers["Content-Disposition"] = f'attachment; filename="{target.name}"'
        return FileResponse(target, headers=headers)


def add_transport_args(parser: argparse.ArgumentParser) -> None:
    """Ajoute les options standard de transport MCP, Bearer auth et `/reports/` à un parseur CLI."""
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http", "sse"],
        default=os.getenv("MYARCHITEC_TRANSPORT", "stdio"),
        help="Transport MCP (défaut : stdio ou $MYARCHITEC_TRANSPORT).",
    )
    parser.add_argument(
        "--host",
        default=os.getenv("MYARCHITEC_HOST", "127.0.0.1"),
        help="Adresse d'écoute HTTP/SSE (défaut : 127.0.0.1 ou $MYARCHITEC_HOST).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("MYARCHITEC_PORT", "8090")),
        help="Port d'écoute HTTP/SSE (défaut : 8090 ou $MYARCHITEC_PORT).",
    )
    parser.add_argument(
        "--path",
        default=os.getenv("MYARCHITEC_MCP_PATH", "/mcp"),
        help="Chemin Streamable HTTP MCP (défaut : /mcp ou $MYARCHITEC_MCP_PATH).",
    )
    parser.add_argument(
        "--stateless",
        action="store_true",
        default=False,
        help="Active le mode HTTP sans état (`stateless_http=True`).",
    )
    parser.add_argument(
        "--allowed-hosts",
        default=os.getenv("MYARCHITEC_ALLOWED_HOSTS"),
        help="Liste d'en-têtes Host autorisés séparés par des virgules (active la protection DNS rebinding).",
    )
    parser.add_argument(
        "--allowed-origins",
        default=os.getenv("MYARCHITEC_ALLOWED_ORIGINS"),
        help="Origines navigateur autorisées séparées par des virgules pour /mcp, /sse et /reports/ (défaut : aucune, 403 si Origin inconnu).",
    )
    parser.add_argument(
        "--allow-unauthenticated",
        action="store_true",
        default=os.getenv("MYARCHITEC_MCP_ALLOW_UNAUTHENTICATED", "").strip().lower() in {"1", "true", "yes"},
        help="Autorise explicitement l'écoute HTTP hors loopback sans --auth-token ni --auth-mode oidc (déconseillé).",
    )
    parser.add_argument(
        "--rate-limit-per-minute",
        type=int,
        default=int(os.getenv("MYARCHITEC_MCP_RATE_LIMIT_PER_MINUTE", "120")),
        help="Quota maximal de requêtes HTTP MCP par minute et par appelant (0 désactive, défaut : 120).",
    )
    parser.add_argument(
        "--auth-token",
        default=os.getenv("MYARCHITEC_MCP_AUTH_TOKEN"),
        help="Jeton Bearer requis sur /mcp, /sse et /reports/ (obligatoire hors loopback sauf --allow-unauthenticated).",
    )
    parser.add_argument(
        "--auth-mode",
        choices=("bearer", "oidc"),
        default=os.getenv("MYARCHITEC_MCP_AUTH_MODE", "bearer"),
        help="bearer : jeton statique (--auth-token) ; oidc : JWT d'un fournisseur d'identité, jeton statique refusé.",
    )
    parser.add_argument(
        "--oidc-issuer",
        default=os.getenv("MYARCHITEC_MCP_OIDC_ISSUER"),
        help="Mode oidc : émetteur, comparé tel quel au claim iss.",
    )
    parser.add_argument(
        "--oidc-audience",
        default=os.getenv("MYARCHITEC_MCP_OIDC_AUDIENCE"),
        help="Mode oidc : audience exigée dans le claim aud.",
    )
    parser.add_argument(
        "--oidc-jwks-uri",
        default=os.getenv("MYARCHITEC_MCP_OIDC_JWKS_URI"),
        help="Mode oidc : JWKS de l'émetteur ; absent, découvert par /.well-known/openid-configuration.",
    )
    parser.add_argument(
        "--oidc-scope",
        default=os.getenv("MYARCHITEC_MCP_OIDC_SCOPE", "myarchitec.read"),
        help="Mode oidc : portée exigée (claim scope ou scp) ; vide pour n'en exiger aucune.",
    )
    parser.add_argument(
        "--serve-reports",
        default=os.getenv("MYARCHITEC_SERVE_REPORTS"),
        help="Dossier audit-output à exposer en lecture seule sous /reports/.",
    )


def build_transport_security(allowed_hosts: str | None) -> TransportSecuritySettings | None:
    """Construit la politique `TransportSecuritySettings` si `--allowed-hosts` est fourni."""
    if not allowed_hosts:
        return None
    hosts = [h.strip() for h in allowed_hosts.split(",") if h.strip()]
    if not hosts:
        return None
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=[origin for h in hosts for origin in (f"http://{h}", f"https://{h}")],
    )


def build_http_app(
    server: MCPServer,
    *,
    transport: Literal["streamable-http", "sse"] = "streamable-http",
    host: str = "127.0.0.1",
    path: str = "/mcp",
    stateless: bool = False,
    allowed_hosts: str | None = None,
    allowed_origins: str | None = None,
    auth_token: str | None = None,
    allow_unauthenticated: bool = False,
    rate_limit_per_minute: int = 120,
    serve_reports: str | Path | None = None,
    oidc: OidcSettings | None = None,
) -> Any:
    """Construit l'application ASGI HTTP (`streamable-http` ou `sse`) avec contrôle Origin, auth fail-closed hors loopback et quota."""
    cleaned_token = (auth_token or "").strip()
    if oidc is not None and cleaned_token:
        # Deux modes exclusifs : accepter aussi le secret statique en ferait la porte la plus facile.
        raise ValueError("Mode OIDC : --auth-token / MYARCHITEC_MCP_AUTH_TOKEN doit rester vide.")

    normalised_host = (host or "127.0.0.1").strip().lower()
    if normalised_host not in _LOOPBACK_HOSTS and oidc is None and not cleaned_token and not allow_unauthenticated:
        raise ValueError(
            "Serveur MCP hors loopback sans authentification refusé : fournissez --auth-token, "
            "--auth-mode oidc ou --allow-unauthenticated."
        )

    if serve_reports:
        register_reports_routes(server, serve_reports)

    security = build_transport_security(allowed_hosts)
    if transport == "streamable-http":
        app: Any = server.streamable_http_app(
            streamable_http_path=path,
            stateless_http=stateless,
            transport_security=security,
            host=host,
        )
    else:
        app = server.sse_app(
            transport_security=security,
            host=host,
        )

    app = RateLimitAndAuditASGIApp(app, requests_per_minute=rate_limit_per_minute)
    if oidc is not None:
        app = OidcBearerASGIApp(app, oidc)
    elif cleaned_token:
        app = BearerAuthASGIApp(app, cleaned_token)
    origins = _parse_allowed_origins(allowed_origins, allowed_hosts)
    app = OriginCheckASGIApp(app, origins)
    return app


def oidc_settings_from_args(args: argparse.Namespace) -> OidcSettings | None:
    """``None`` en mode ``bearer`` ; en mode ``oidc``, des réglages validés ou une erreur qui nomme le manque."""
    if getattr(args, "auth_mode", "bearer") != "oidc":
        return None
    return OidcSettings(
        issuer=(getattr(args, "oidc_issuer", None) or "").strip(),
        audience=(getattr(args, "oidc_audience", None) or "").strip(),
        scope=(getattr(args, "oidc_scope", None) or "").strip() or None,
        jwks_uri=(getattr(args, "oidc_jwks_uri", None) or "").strip() or None,
    )


class _IgnoreBenignUpgradeFilter(logging.Filter):
    """Filtre les warnings Uvicorn bénins provoqués par l'en-tête `Upgrade: h2c` (Java HttpClient)."""

    _IGNORED_PREFIXES = (
        "Unsupported upgrade request.",
        "No supported WebSocket library detected.",
    )

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno != logging.WARNING:
            return True
        msg = record.getMessage()
        return not any(msg.startswith(prefix) for prefix in self._IGNORED_PREFIXES)


def build_uvicorn_log_config() -> dict[str, Any]:
    """Construit la config de logs Uvicorn filtrant les warnings `h2c` sur `uvicorn.error`."""
    from uvicorn.config import LOGGING_CONFIG

    cfg: dict[str, Any] = copy.deepcopy(LOGGING_CONFIG)
    filters = cfg.setdefault("filters", {})
    filters["ignore_benign_upgrade"] = {"()": _IgnoreBenignUpgradeFilter}
    err_logger = cfg.setdefault("loggers", {}).setdefault("uvicorn.error", {"level": "INFO"})
    err_filters = list(err_logger.get("filters") or [])
    if "ignore_benign_upgrade" not in err_filters:
        err_filters.append("ignore_benign_upgrade")
    err_logger["filters"] = err_filters
    return cfg


def build_served_report_urls(
    server: MCPServer | None,
    paths_by_key: dict[str, Any],
) -> dict[str, str]:
    """Construit les URLs `/reports/<rel>` pour les livrables situés sous `--serve-reports`."""
    if server is None:
        return {}
    served_root = getattr(server, "_served_reports_root", None)
    if served_root is None:
        return {}
    root = Path(served_root).resolve()
    urls: dict[str, str] = {}
    for key, raw_path in paths_by_key.items():
        if not raw_path or not isinstance(raw_path, (str, Path)):
            continue
        try:
            rel = Path(raw_path).expanduser().resolve().relative_to(root).as_posix()
            urls[key] = f"/reports/{rel}"
        except (ValueError, OSError):
            continue
    return urls


async def emit_mcp_progress(ctx: Any, progress: float, total: float, message: str) -> None:
    """Émet une notification MCP `notifications/progress` + `info` (sans erreur hors session)."""
    if ctx is None:
        return
    try:
        await ctx.report_progress(progress, total, message)
        await ctx.info(message)
    except (ValueError, RuntimeError, AttributeError):
        pass


def run_mcp_server(server: MCPServer, args: argparse.Namespace) -> None:
    """Démarre `MCPServer` selon le transport sélectionné (`stdio`, `streamable-http`, `sse`)."""
    transport = getattr(args, "transport", "stdio")
    if transport == "stdio":
        server.run(transport="stdio")
        return

    import uvicorn

    app = build_http_app(
        server,
        transport=transport,
        host=args.host,
        path=args.path,
        stateless=bool(args.stateless),
        allowed_hosts=getattr(args, "allowed_hosts", None),
        allowed_origins=getattr(args, "allowed_origins", None),
        auth_token=getattr(args, "auth_token", None),
        allow_unauthenticated=bool(getattr(args, "allow_unauthenticated", False)),
        rate_limit_per_minute=int(getattr(args, "rate_limit_per_minute", 120)),
        serve_reports=getattr(args, "serve_reports", None),
        oidc=oidc_settings_from_args(args),
    )
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        log_level=server.settings.log_level.lower(),
        ws="none",
        log_config=build_uvicorn_log_config(),
    )
