"""Utilitaires de transport MCP multi-protocole (`stdio`, `streamable-http`, `sse`), `/health`, Bearer auth et `/reports/`."""

from __future__ import annotations

import argparse
from collections.abc import Callable
import hmac
import html
import os
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response

from .errors import AuditError
from .exclusions import ensure_within_root

ALLOWED_REPORT_EXTENSIONS = frozenset(
    {".html", ".docx", ".md", ".json", ".png", ".svg", ".pdf", ".yml", ".yaml"}
)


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
        return JSONResponse({"status": "ok", **info_fn()})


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

    async def reports_index(_request: Request) -> Response:
        files = _collect_report_links(root)
        if not files:
            list_html = "<p>Aucun livrable généré pour le moment dans <code>audit-output/</code>.</p>"
        else:
            li_items = "".join(
                f'<li><a href="/reports/{html.escape(rel)}">{html.escape(rel)}</a></li>'
                for rel in files
            )
            list_html = f"<ul>{li_items}</ul>"
        body = (
            "<!DOCTYPE html><html lang='fr'><head><meta charset='utf-8'>"
            "<title>MyArchitec — Livrables d'audit</title>"
            "<style>body{font-family:system-ui,sans-serif;max-width:860px;margin:2rem auto;padding:0 1rem;color:#111827}"
            "li{margin:.35rem 0}a{color:#1D4ED8;text-decoration:none}a:hover{text-decoration:underline}</style>"
            f"</head><body><h1>Livrables d'audit MyArchitec</h1>{list_html}</body></html>"
        )
        return HTMLResponse(body, headers={"X-Content-Type-Options": "nosniff"})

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

        headers = {"X-Content-Type-Options": "nosniff"}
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
        "--auth-token",
        default=os.getenv("MYARCHITEC_MCP_AUTH_TOKEN"),
        help="Jeton Bearer requis sur /mcp, /sse et /reports/ (laisser vide pour mode local sans auth).",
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
        allowed_origins=[f"http://{h}" for h in hosts],
    )


def build_http_app(
    server: MCPServer,
    *,
    transport: Literal["streamable-http", "sse"] = "streamable-http",
    host: str = "127.0.0.1",
    path: str = "/mcp",
    stateless: bool = False,
    allowed_hosts: str | None = None,
    auth_token: str | None = None,
    serve_reports: str | Path | None = None,
) -> Any:
    """Construit l'application ASGI HTTP (`streamable-http` ou `sse`) avec `/reports/` et Bearer auth optionnels."""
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

    cleaned_token = (auth_token or "").strip()
    if cleaned_token:
        app = BearerAuthASGIApp(app, cleaned_token)
    return app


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
        auth_token=getattr(args, "auth_token", None),
        serve_reports=getattr(args, "serve_reports", None),
    )
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        log_level=server.settings.log_level.lower(),
    )
