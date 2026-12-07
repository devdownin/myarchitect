"""Utilitaires de transport MCP multi-protocole (`stdio`, `streamable-http`, `sse`) et `/health`."""

from __future__ import annotations

import argparse
from collections.abc import Callable
import os
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse, Response


def register_health_route(server: MCPServer, info_fn: Callable[[], dict[str, Any]]) -> None:
    """Enregistre l'endpoint HTTP `GET /health` pour Docker Compose et les probes."""

    @server.custom_route("/health", methods=["GET"], name="health")
    async def health(_request: Request) -> Response:
        return JSONResponse({"status": "ok", **info_fn()})


def add_transport_args(parser: argparse.ArgumentParser) -> None:
    """Ajoute les options standard de transport MCP à un parseur CLI."""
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


def run_mcp_server(server: MCPServer, args: argparse.Namespace) -> None:
    """Démarre `MCPServer` selon le transport sélectionné (`stdio`, `streamable-http`, `sse`)."""
    transport = getattr(args, "transport", "stdio")
    if transport == "stdio":
        server.run(transport="stdio")
        return

    security = build_transport_security(getattr(args, "allowed_hosts", None))
    if transport == "streamable-http":
        server.run(
            transport="streamable-http",
            host=args.host,
            port=args.port,
            streamable_http_path=args.path,
            stateless_http=bool(args.stateless),
            transport_security=security,
        )
        return

    server.run(
        transport="sse",
        host=args.host,
        port=args.port,
        transport_security=security,
    )
