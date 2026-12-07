"""Tests d'intégration HTTP (Streamable HTTP + /health) et Docker Compose pour Kex-anHarness."""

from __future__ import annotations

import json
from pathlib import Path
import socket
import threading
import time
import urllib.error
import urllib.request

import uvicorn
import yaml

from myarchitec.common.mcp_transport import build_transport_security
from myarchitec.common.redaction import contains_unredacted_secret
from myarchitec.unified_mcp.server import create_unified_server


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_unified_mcp_streamable_http_health_and_initialize() -> None:
    mcp_srv = create_unified_server(profile="read-only")
    app = mcp_srv.streamable_http_app(host="0.0.0.0", streamable_http_path="/mcp")
    port = _free_port()

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    try:
        health_url = f"http://127.0.0.1:{port}/health"
        health_data = None
        for _ in range(50):
            try:
                with urllib.request.urlopen(health_url, timeout=2) as resp:
                    assert resp.status == 200
                    health_data = json.loads(resp.read().decode("utf-8"))
                    break
            except (urllib.error.URLError, OSError):
                time.sleep(0.1)

        assert health_data is not None, "Le serveur HTTP MCP n'a pas démarré à temps."
        assert health_data["status"] == "ok"
        assert health_data["name"] == "myarchitec-mcp"
        assert health_data["profile"] == "read-only"
        assert len(health_data["implemented_tools"]) >= 26

        # Appel Streamable HTTP POST /mcp avec en-tête Host interne Docker Compose (`myarchitec-mcp:8090`)
        init_body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "kex-anharness-test", "version": "1.0.0"},
                },
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/mcp",
            data=init_body,
            headers={
                "Host": "myarchitec-mcp:8090",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
            raw_resp = resp.read().decode("utf-8")
            assert "myarchitec-mcp" in raw_resp
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_transport_security_helper_and_cli_mcp_help(capsys) -> None:
    assert build_transport_security(None) is None
    sec = build_transport_security("myarchitec-mcp:8090, localhost:8090")
    assert sec is not None
    assert sec.enable_dns_rebinding_protection is True
    assert sec.allowed_hosts == ["myarchitec-mcp:8090", "localhost:8090"]

    from myarchitec.cli import main as cli_main

    # Vérifier que `myarchitec mcp --help` expose bien les options réseau/profil sans lancer le serveur
    try:
        cli_main(["mcp", "--help"])
    except SystemExit as exc:
        assert exc.code == 0
    help_out = capsys.readouterr().out
    assert "--transport" in help_out
    assert "streamable-http" in help_out
    assert "--profile" in help_out


def test_kex_anharness_compose_env_and_dockerfile_valid() -> None:
    root = Path(__file__).resolve().parents[1]

    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    assert "EXPOSE 8090" in dockerfile

    env_example = (root / ".env.kex-anharness.example").read_text(encoding="utf-8")
    assert "KEX_ANHARNESS_IMAGE" in env_example
    assert "MYARCHITEC_PROFILE" in env_example
    assert "KEX_AGENT_LLM_PROVIDER" in env_example
    assert "OPENROUTER_API_KEY" in env_example
    assert contains_unredacted_secret(env_example) == []

    compose_raw = (root / "docker-compose.kex-anharness.yml").read_text(encoding="utf-8")
    assert contains_unredacted_secret(compose_raw) == []
    compose = yaml.safe_load(compose_raw)
    services = compose["services"]
    assert {"myarchitec-mcp", "kex-anharness", "myarchitec-pre-audit"} <= set(services.keys())
    assert "kex_agent_state" in compose["volumes"]

    mcp_svc = services["myarchitec-mcp"]
    assert mcp_svc["command"][0] == "mcp"
    assert "--transport" in mcp_svc["command"]
    assert "streamable-http" in mcp_svc["command"]
    assert any(":/target:ro" in v for v in mcp_svc["volumes"])
    assert any(":/audit-output" in v for v in mcp_svc["volumes"])
    assert "healthcheck" in mcp_svc
    assert "/health" in " ".join(mcp_svc["healthcheck"]["test"])

    kex_svc = services["kex-anharness"]
    assert kex_svc["depends_on"]["myarchitec-mcp"]["condition"] == "service_healthy"
    assert "kex_agent_state:/var/lib/kex" in kex_svc["volumes"]
    assert "/dev/tcp/127.0.0.1/8081" in " ".join(kex_svc["healthcheck"]["test"])
    raw_env = kex_svc["environment"]
    env_map = (
        dict(raw_env)
        if isinstance(raw_env, dict)
        else {item.split("=", 1)[0]: item.split("=", 1)[1] for item in raw_env}
    )
    assert env_map["SPRING_AI_MCP_CLIENT_STREAMABLEHTTP_CONNECTIONS_MYARCHITEC_URL"] == "http://myarchitec-mcp:8090"
    assert env_map["SPRING_AI_MCP_CLIENT_STREAMABLEHTTP_CONNECTIONS_MYARCHITEC_ENDPOINT"] == "/mcp"
    assert env_map["SPRING_AI_MCP_CLIENT_STREAMABLEHTTP_CONNECTIONS_MYARCHITEC_PROTOCOL"] == "LEGACY"
    assert "KEX_AGENT_LLM_PROVIDER" in env_map
    assert "OPENROUTER_API_KEY" in env_map
    assert any(":8081" in str(p) for p in kex_svc["ports"])
