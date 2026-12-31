"""Tests de sécurité transport HTTP (fail-closed, Origin, quota) et de cohérence contrat MCP."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from myarchitec.common.mcp_transport import (
    OriginCheckASGIApp,
    RateLimitAndAuditASGIApp,
    build_http_app,
)
from myarchitec.unified_mcp.server import create_unified_server, get_unified_server_info

ROOT = Path(__file__).resolve().parents[1]


async def _call_asgi(app: Any, method: str, path: str, headers: list[tuple[bytes, bytes]] | None = None) -> tuple[int, dict[str, str], bytes]:
    status = 500
    resp_headers: dict[str, str] = {}
    body_chunks: list[bytes] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        nonlocal status
        if message["type"] == "http.response.start":
            status = int(message["status"])
            for k, v in message.get("headers") or ():
                resp_headers[k.decode("latin-1").lower()] = v.decode("latin-1")
        elif message["type"] == "http.response.body":
            body_chunks.append(message.get("body", b""))

    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "headers": headers or [],
        "client": ("127.0.0.1", 12345),
        "state": {},
    }
    await app(scope, receive, send)
    return status, resp_headers, b"".join(body_chunks)


async def _ok_app(scope: dict[str, Any], receive: Any, send: Any) -> None:
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
    await send({"type": "http.response.body", "body": b'{"ok":true}'})


def test_non_loopback_http_is_fail_closed_without_auth() -> None:
    srv = create_unified_server(profile="read-only")
    with pytest.raises(ValueError, match="hors loopback sans authentification"):
        build_http_app(srv, host="0.0.0.0")

    # Loopback sans auth reste accepté pour le développement local
    assert build_http_app(srv, host="127.0.0.1") is not None
    # Opt-in explicite autorise l'écoute hors loopback sans auth
    assert build_http_app(srv, host="0.0.0.0", allow_unauthenticated=True) is not None


def test_origin_check_rejects_unknown_browser_origin_and_allows_cli() -> None:
    app = OriginCheckASGIApp(_ok_app, frozenset({"http://localhost:8765"}))

    status_cli, _, _ = asyncio.run(_call_asgi(app, "POST", "/mcp"))
    assert status_cli == 200

    status_allowed, _, _ = asyncio.run(_call_asgi(app, "POST", "/mcp", [(b"origin", b"http://localhost:8765/")]))
    assert status_allowed == 200

    status_blocked, _, body = asyncio.run(_call_asgi(app, "POST", "/mcp", [(b"origin", b"https://evil.example")]))
    assert status_blocked == 403
    assert b"mcp_origin_forbidden" in body

    status_health, _, _ = asyncio.run(_call_asgi(app, "GET", "/health", [(b"origin", b"https://evil.example")]))
    assert status_health == 200


def test_rate_limiter_enforces_per_caller_quota_and_skips_health() -> None:
    app = RateLimitAndAuditASGIApp(_ok_app, requests_per_minute=2)
    alice = [(b"authorization", b"Bearer alice-secret")]
    bob = [(b"authorization", b"Bearer bob-secret")]

    assert asyncio.run(_call_asgi(app, "POST", "/mcp", alice))[0] == 200
    assert asyncio.run(_call_asgi(app, "POST", "/mcp", alice))[0] == 200
    status_429, headers, _ = asyncio.run(_call_asgi(app, "POST", "/mcp", alice))
    assert status_429 == 429
    assert "retry-after" in headers

    # Un second appelant conserve son propre quota
    assert asyncio.run(_call_asgi(app, "POST", "/mcp", bob))[0] == 200
    # /health n'est jamais soumis au quota
    assert asyncio.run(_call_asgi(app, "GET", "/health", alice))[0] == 200


def test_strict_read_only_profile_exposes_only_read_only_tools() -> None:
    strict_srv = create_unified_server(profile="strict-read-only")
    tools_dict = strict_srv._tool_manager._tools  # type: ignore[attr-defined]
    assert len(tools_dict) > 20
    for name, tool in tools_dict.items():
        ann = getattr(tool, "annotations", None)
        is_ro = getattr(ann, "read_only_hint", getattr(ann, "readOnlyHint", None))
        assert ann is not None and is_ro is True, f"Outil non lecture seule exposé : {name}"

    info = get_unified_server_info(profile="strict-read-only", server=strict_srv)
    assert info["permission_mode"] == "unified_strict_read_only"
    assert info["tools_count"] == len(tools_dict)
    assert "bootstrap_audit" not in info["implemented_tools"]


def test_mcp_contracts_doc_matches_actual_unified_server_counts() -> None:
    srv = create_unified_server(profile="full")
    tools_count = len(srv._tool_manager._tools)  # type: ignore[attr-defined]
    resources_count = len(srv._resource_manager._resources)  # type: ignore[attr-defined]
    templates_count = len(srv._resource_manager._templates)  # type: ignore[attr-defined]
    prompts_count = len(srv._prompt_manager._prompts)  # type: ignore[attr-defined]

    contracts = (ROOT / "docs" / "mcp-contracts.md").read_text(encoding="utf-8")
    assert f"`{tools_count}` outils uniques" in contracts
    assert f"Resources (`{resources_count}` + `{templates_count}` templates) et Prompts (`{prompts_count}`)" in contracts
