"""Tests d'intégration HTTP (Streamable HTTP, Bearer auth, /reports/, /health) et Argos Supervisor."""

from __future__ import annotations

import asyncio
import hashlib
import http.client
import json
from pathlib import Path
import re
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest
import uvicorn
import yaml

from myarchitec.common.kex_integration import (
    KEX_SKILL_MAX_CHARS,
    _parse_flat_frontmatter,
    build_kex_compact_skill,
    build_kex_spec_skill,
    import_kex_skills,
    probe_kex_integration,
)
from myarchitec.common.mcp_transport import build_http_app, build_transport_security
from myarchitec.common.redaction import contains_unredacted_secret
from myarchitec.unified_mcp.server import create_unified_server


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start_test_server(app: object) -> tuple[uvicorn.Server, threading.Thread, int]:
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    health_url = f"http://127.0.0.1:{port}/health"
    for _ in range(50):
        try:
            with urllib.request.urlopen(health_url, timeout=2) as resp:
                if resp.status == 200:
                    return server, thread, port
        except (urllib.error.URLError, OSError):
            time.sleep(0.1)
    server.should_exit = True
    thread.join(timeout=5)
    raise RuntimeError("Le serveur HTTP MCP de test n'a pas démarré à temps.")


def test_unified_mcp_streamable_http_health_and_initialize() -> None:
    mcp_srv = create_unified_server(profile="read-only")
    app = mcp_srv.streamable_http_app(host="0.0.0.0", streamable_http_path="/mcp")
    server, thread, port = _start_test_server(app)

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as resp:
            assert resp.status == 200
            health_data = json.loads(resp.read().decode("utf-8"))
        assert health_data["status"] == "ok"
        assert health_data["name"] == "myarchitec-mcp"
        assert health_data["profile"] == "read-only"
        assert len(health_data["implemented_tools"]) >= 26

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
            assert "myarchitec-mcp" in resp.read().decode("utf-8")
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_bearer_auth_and_reports_server_routes(tmp_path: Path) -> None:
    reports_dir = tmp_path / "audit-output"
    (reports_dir / "evidence" / "charts").mkdir(parents=True)
    (reports_dir / "audit-dashboard.html").write_text("<html><body><h1>Dashboard</h1></body></html>", encoding="utf-8")
    (reports_dir / "rapport.docx").write_bytes(b"PK\x03\x04dummy-docx")
    (reports_dir / "secret.py").write_text("print('nope')", encoding="utf-8")
    (reports_dir / "evidence" / "charts" / "maturity-gauge.png").write_bytes(b"\x89PNG\r\n\x1a\n")

    token = "test-bearer-secret-token"
    mcp_srv = create_unified_server(profile="read-only")
    app = build_http_app(
        mcp_srv,
        transport="streamable-http",
        host="0.0.0.0",
        path="/mcp",
        auth_token=token,
        serve_reports=reports_dir,
    )
    server, thread, port = _start_test_server(app)

    try:
        # 1) /health reste public sans jeton pour les sondes Docker
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as resp:
            assert resp.status == 200

        # 2) /mcp et /reports/ refusés sans Bearer valide
        for path in ("/mcp", "/reports/"):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                data=(b"{}" if path == "/mcp" else None),
                headers={"Content-Type": "application/json"} if path == "/mcp" else {},
                method=("POST" if path == "/mcp" else "GET"),
            )
            with pytest.raises(urllib.error.HTTPError) as exc_info:
                urllib.request.urlopen(req, timeout=3)
            assert exc_info.value.code == 401
            assert "Bearer" in str(exc_info.value.headers.get("WWW-Authenticate"))

        # Mauvais jeton -> 401
        bad_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/reports/",
            headers={"Authorization": "Bearer wrong-token"},
        )
        with pytest.raises(urllib.error.HTTPError) as bad_exc:
            urllib.request.urlopen(bad_req, timeout=3)
        assert bad_exc.value.code == 401

        # 3) Avec bon Bearer : /mcp répond 200 et /reports/ liste et sert les livrables
        init_body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "kex-bearer", "version": "1.0.0"},
                },
            }
        ).encode("utf-8")
        mcp_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/mcp",
            data=init_body,
            headers={
                "Host": "myarchitec-mcp:8090",
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
            method="POST",
        )
        with urllib.request.urlopen(mcp_req, timeout=5) as resp:
            assert resp.status == 200
            assert "myarchitec-mcp" in resp.read().decode("utf-8")

        idx_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/reports/",
            headers={"Authorization": f"Bearer {token}"},
        )
        with urllib.request.urlopen(idx_req, timeout=3) as resp:
            assert resp.status == 200
            idx_html = resp.read().decode("utf-8")
        assert "audit-dashboard.html" in idx_html
        assert "rapport.docx" in idx_html
        assert "evidence/charts/maturity-gauge.png" in idx_html
        assert "secret.py" not in idx_html

        dash_req = urllib.request.Request(
            f"http://127.0.0.1:{port}/reports/audit-dashboard.html",
            headers={"Authorization": f"Bearer {token}"},
        )
        with urllib.request.urlopen(dash_req, timeout=3) as resp:
            assert resp.status == 200
            assert "<h1>Dashboard</h1>" in resp.read().decode("utf-8")

        # 4) Extension interdite (.py) et traversal bloqués en 403
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            conn.request("GET", "/reports/secret.py", headers={"Authorization": f"Bearer {token}"})
            r_ext = conn.getresponse()
            r_ext.read()
            assert r_ext.status == 403

            conn.request("GET", "/reports/../../pyproject.toml", headers={"Authorization": f"Bearer {token}"})
            r_trav = conn.getresponse()
            r_trav.read()
            assert r_trav.status in (403, 404)
        finally:
            conn.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_kex_compact_skill_and_probe_and_cli(tmp_path: Path, capsys) -> None:
    skill = build_kex_compact_skill()
    assert skill["within_budget"] is True
    assert skill["char_count"] <= KEX_SKILL_MAX_CHARS
    assert "bootstrap_audit" in skill["procedure_markdown"]
    assert "validate_audit_results" in skill["procedure_markdown"]
    assert "generate_audit_report" in skill["procedure_markdown"]

    secret_api_key = "probe-api-secret-xyz"

    def fake_fetch(url: str, headers: dict[str, str], timeout: int) -> tuple[int, str]:
        assert headers.get("Authorization") == f"Bearer {secret_api_key}"
        if url.endswith("/api/agent/mcp/servers"):
            return 200, json.dumps([{"name": "myarchitec", "initialized": True}])
        if url.endswith("/api/agent/mcp/servers/myarchitec/preview"):
            return 200, json.dumps(
                {
                    "status": "ready",
                    "tools": [{"name": f"t{i}"} for i in range(26)],
                    "resources": [{"uri": f"r{i}"} for i in range(4)],
                    "prompts": [{"name": f"p{i}"} for i in range(3)],
                }
            )
        return 404, "{}"

    probe_res = probe_kex_integration(
        kex_url="http://localhost:8081",
        api_key=secret_api_key,
        fetch_fn=fake_fetch,
    )
    assert probe_res["ok"] is True
    assert probe_res["server_found"] is True
    assert probe_res["initialized"] is True
    assert probe_res["tools_count"] == 26
    assert probe_res["resources_count"] == 4
    assert probe_res["prompts_count"] == 3
    assert secret_api_key not in json.dumps(probe_res)

    from myarchitec.cli import main as cli_main

    exported_md = tmp_path / "kex-skill.md"
    exit_code = cli_main(
        ["kex-probe", "--skill-only", "--export-skill", str(exported_md), "--json"]
    )
    assert exit_code == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["skill"]["within_budget"] is True
    assert exported_md.is_file()

    spec_skill = build_kex_spec_skill()
    assert spec_skill["within_budget"] is True
    assert spec_skill["char_count"] <= KEX_SKILL_MAX_CHARS
    assert "discover_topology" in spec_skill["procedure_markdown"]
    assert "validate_and_render_specs" in spec_skill["procedure_markdown"]
    assert "build_project_dossier" in spec_skill["procedure_markdown"]

    exported_spec = tmp_path / "kex-spec-skill.md"
    rc_spec = cli_main(
        ["kex-probe", "--skill-only", "--skill-kind", "specs", "--export-skill", str(exported_spec), "--json"]
    )
    assert rc_spec == 0
    spec_cli_out = json.loads(capsys.readouterr().out)
    assert spec_cli_out["skill"]["name"] == "software-specification-discovery"
    assert spec_cli_out["skill"]["within_budget"] is True
    assert exported_spec.is_file()


def _kex_api(tools: list[str], *, reported: int, approved: list[str], pending: list[str], initialized: bool = True):
    """L'API d'Argos Supervisor telle qu'elle répond : `connection`, pas `name`, et 404 sur /preview d'une connexion déclarée."""
    seen: list[str] = []

    def fetch(url: str, headers: dict[str, str], timeout: int) -> tuple[int, str]:
        path = url.removeprefix("http://kex:8081")
        seen.append(path)
        if path == "/api/agent/mcp/servers":
            return 200, json.dumps([
                {"connection": "kafka-explorer", "serverName": None, "initialized": False, "tools": []},
                {"connection": "myarchitec", "serverName": "myarchitec-mcp", "version": "0.8.0", "initialized": initialized,
                 "tools": [{"name": t} for t in tools], "reportedToolCount": reported},
            ])
        if path == "/api/agent/mcp/servers/myarchitec/resources":
            return 200, json.dumps([{"uri": "kex://skills"}])
        if path == "/api/agent/skills/available":
            return 200, json.dumps([{"title": f"{n} — description (serveur MCP myarchitec)"} for n in approved])
        if path == "/api/agent/skills/review-queue":
            return 200, json.dumps([{"title": f"{n} — description (serveur MCP myarchitec)"} for n in pending])
        return 404, "{}"

    return fetch, seen


def test_kex_probe_reads_a_declared_connection_and_its_governance() -> None:
    fetch, seen = _kex_api(["bootstrap_audit", "get_audit_summary"], reported=9, approved=["software-architecture-audit"],
                           pending=["project-dossiers", "software-architecture-audit"])
    res = probe_kex_integration("http://kex:8081", "cle", fetch_fn=fetch)
    assert res["ok"] is True and res["errors"] == []
    assert (res["tools_count"], res["tools_reported"], res["tools_withheld"]) == (2, 9, 7)
    assert res["ungoverned_tools"] == [] and res["warnings"] == []
    assert res["skills_approved"] == ["software-architecture-audit"]
    assert res["skills_pending"] == ["project-dossiers"]
    assert not any(path.endswith("/preview") for path in seen)


def test_kex_probe_warns_when_the_model_can_decide_alone_and_when_the_panel_is_hidden() -> None:
    fetch, _ = _kex_api(["set_human_review", "get_audit_summary"], reported=2, approved=[], pending=[])
    res = probe_kex_integration("http://kex:8081", "cle", fetch_fn=fetch)
    assert res["ok"] is True, "un avertissement ne casse pas la connexion"
    assert res["ungoverned_tools"] == ["set_human_review"]
    assert any("governed-only" in step for step in res["next_steps"])
    assert any("--import-skills" in step for step in res["next_steps"])


def test_kex_probe_names_the_cause_when_nothing_answers() -> None:
    fetch, _ = _kex_api([], reported=0, approved=[], pending=[], initialized=False)
    down = probe_kex_integration("http://kex:8081", "cle", fetch_fn=fetch)
    assert down["ok"] is False and "MYARCHITEC_MCP_AUTH_TOKEN" in down["next_steps"][0]

    refused = probe_kex_integration("http://kex:8081", "", fetch_fn=lambda *_: (401, ""))
    assert refused["ok"] is False and "KEX_AGENT_API_KEY" in refused["next_steps"][0]

    # Une lecture secondaire refusée reste inconnue : jamais « zéro compétence ».
    base_fetch, _ = _kex_api(["bootstrap_audit"], reported=1, approved=[], pending=[])
    partial = probe_kex_integration(
        "http://kex:8081", "cle", fetch_fn=lambda u, h, t: (403, "") if "/skills/" in u else base_fetch(u, h, t)
    )
    assert partial["ok"] is True and partial["skills_approved"] is None


def test_audit_summary_and_review_queue_fit_an_agent_context(tmp_path: Path) -> None:
    src = tmp_path / "app"
    src.mkdir()
    (src / "pom.xml").write_text("<project><artifactId>app</artifactId></project>", encoding="utf-8")
    srv = create_unified_server(profile="read-only")

    def call(name: str, args: dict) -> dict:
        result = asyncio.run(srv.call_tool(name, args))
        return result[1] if isinstance(result, tuple) else result.structured_content

    out = tmp_path / "out"
    call("bootstrap_audit", {"source_path": str(src), "output_dir": str(out)})
    results = {"audit_results_path": str(out / "audit-results.json")}

    summary = call("get_audit_summary", results)
    assert summary["score"] == "N/S" and summary["score_label"].startswith("Score non significatif")
    assert summary["coverage_pct"] < 60

    full = call("get_review_queue", results)
    assert "next_cursor" not in full, "sans limite, la file garde sa forme d'origine"
    page = call("get_review_queue", {**results, "limit": 3})
    assert [i["id"] for i in page["items"]] == [i["id"] for i in full["items"][:3]]
    assert page["total"] == len(full["items"]) and page["has_more"] is True
    following = call("get_review_queue", {**results, "limit": 3, "cursor": page["next_cursor"]})
    assert following["items"][0]["id"] == full["items"][3]["id"]
    assert len(json.dumps(call("get_review_queue", {**results, "limit": 10}), ensure_ascii=False)) < 12_000


def test_studio_probes_kex_without_keeping_the_key(tmp_path: Path, monkeypatch) -> None:
    from starlette.testclient import TestClient

    from myarchitec.common import kex_integration
    from myarchitec.web_ui import create_studio_app

    order: list[str] = []
    monkeypatch.setattr(kex_integration, "import_kex_skills",
                        lambda url, key: order.append("import") or {"ok": True, "proposed_count": 14, "error": None})
    monkeypatch.setattr(kex_integration, "probe_kex_integration", lambda url, key: order.append(f"probe {key}") or {"ok": True})
    client = TestClient(create_studio_app(tmp_path))

    body = client.post("/api/kex/probe", json={"kex_url": "http://kex:8081", "api_key": "cle-secrete", "import_skills": True})
    assert body.status_code == 200 and body.json()["skills_import"]["proposed_count"] == 14
    assert order == ["import", "probe cle-secrete"] and "cle-secrete" not in body.text
    assert client.post("/api/kex/probe", json={"kex_url": "file:///etc/passwd"}).status_code == 400
    assert client.post("/api/kex/probe", content="{}", headers={"Content-Type": "text/plain"}).status_code == 415

    card = client.get("/api/integrations").json()["kex-anharness"]
    assert "docker compose -f docker-compose.kex-anharness.yml up" in card["blocks"][1]["text"]
    assert "docker-compose.openrouter.yml" in card["blocks"][2]["text"]
    assert 'data-int-client="kex-anharness"' in client.get("/").text


def test_transport_security_helper_and_cli_mcp_help(capsys) -> None:
    assert build_transport_security(None) is None
    sec = build_transport_security("myarchitec-mcp:8090, localhost:8090")
    assert sec is not None
    assert sec.enable_dns_rebinding_protection is True
    assert sec.allowed_hosts == ["myarchitec-mcp:8090", "localhost:8090"]

    from myarchitec.cli import main as cli_main

    try:
        cli_main(["mcp", "--help"])
    except SystemExit as exc:
        assert exc.code == 0
    help_out = capsys.readouterr().out
    assert "--transport" in help_out
    assert "--auth-token" in help_out
    assert "--serve-reports" in help_out


def test_kex_anharness_compose_env_governance_and_overlay_valid() -> None:
    root = Path(__file__).resolve().parents[1]

    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    assert "EXPOSE 8090" in dockerfile

    env_example = (root / ".env.kex-anharness.example").read_text(encoding="utf-8")
    assert "MYARCHITEC_IMAGE" in env_example
    assert "KEX_ANHARNESS_IMAGE" in env_example
    assert "MYARCHITEC_MCP_AUTH_TOKEN" in env_example
    assert "KEX_AGENT_LLM_PROVIDER" in env_example
    assert "OPENROUTER_API_KEY" in env_example
    assert contains_unredacted_secret(env_example) == []

    env_cmd = (root / "env.kex-anharness.example.cmd").read_text(encoding="utf-8")
    assert "setlocal" not in env_cmd.lower()
    for key in (
        "MYARCHITEC_IMAGE",
        "KEX_ANHARNESS_IMAGE",
        "KEX_AGENT_PORT",
        "MYARCHITEC_MCP_AUTH_TOKEN",
        "KEX_AGENT_LLM_PROVIDER",
        "OPENROUTER_API_KEY",
    ):
        assert f'set "{key}=' in env_cmd
    assert contains_unredacted_secret(env_cmd) == []

    gov_raw = (root / "compose" / "kex-myarchitec.yml").read_text(encoding="utf-8")
    assert contains_unredacted_secret(gov_raw) == []
    gov = yaml.safe_load(gov_raw)
    rules = gov["kex"]["agent"]["tools"]["rules"]
    assert "governed-only" in rules["run_static_analysis"]
    assert "governed-only" in rules["run_architecture_rules"]
    from myarchitec.common.kex_integration import KEX_DECISION_TOOLS, KEX_EXEC_TOOLS

    for tool in (*KEX_DECISION_TOOLS, *KEX_EXEC_TOOLS):
        assert "governed-only" in rules[tool], f"{tool} appelable par le modèle sans approbation"
    ttl = gov["kex"]["agent"]["tools"]["read-cache"]["ttl"]
    assert {
        "repository_inventory",
        "dependency_graph",
        "analyze_ast",
        "analyze_context_signals",
        "align_polyglot_concepts",
        "get_ontology_arbitration_brief",
        "diff_architecture_runs",
    } <= set(ttl.keys())

    overlay_raw = (root / "compose" / "spectrallm-overlay.yml").read_text(encoding="utf-8")
    assert contains_unredacted_secret(overlay_raw) == []
    overlay = yaml.safe_load(overlay_raw)
    assert "SPRING_AI_MCP_CLIENT_STREAMABLEHTTP_CONNECTIONS_SPECTRALLM_URL" in overlay["services"]["kex-anharness"]["environment"]

    compose_raw = (root / "docker-compose.kex-anharness.yml").read_text(encoding="utf-8")
    assert contains_unredacted_secret(compose_raw) == []
    compose = yaml.safe_load(compose_raw)
    services = compose["services"]
    assert {"myarchitec-mcp", "kex-anharness", "myarchitec-pre-audit"} <= set(services.keys())
    assert "kex_agent_state" in compose["volumes"]

    mcp_svc = services["myarchitec-mcp"]
    assert mcp_svc["image"] == "${MYARCHITEC_IMAGE:-ghcr.io/devdownin/myarchitect:latest}"
    assert "build" not in mcp_svc
    assert mcp_svc["command"][0] == "mcp"
    pre_audit_svc = services["myarchitec-pre-audit"]
    assert pre_audit_svc["image"] == "${MYARCHITEC_IMAGE:-ghcr.io/devdownin/myarchitect:latest}"
    assert "build" not in pre_audit_svc
    assert "--serve-reports" in mcp_svc["command"]
    assert "MYARCHITEC_MCP_AUTH_TOKEN" in mcp_svc["environment"]
    # Écoute 0.0.0.0 et jeton vide par défaut : sans cet accord explicite, le serveur refuse de démarrer
    assert mcp_svc["environment"]["MYARCHITEC_MCP_ALLOW_UNAUTHENTICATED"] == "${MYARCHITEC_MCP_ALLOW_UNAUTHENTICATED:-true}"
    assert any(":/target:ro" in v for v in mcp_svc["volumes"])
    assert any(":/audit-output" in v for v in mcp_svc["volumes"])
    assert "/health" in " ".join(mcp_svc["healthcheck"]["test"])

    kex_svc = services["kex-anharness"]
    assert kex_svc["depends_on"]["myarchitec-mcp"]["condition"] == "service_healthy"
    assert "kex_agent_state:/var/lib/kex" in kex_svc["volumes"]
    assert "./compose/kex-myarchitec.yml:/app/config/kex-myarchitec.yml:ro" in kex_svc["volumes"]
    assert "./skills:/app/skills:ro" in kex_svc["volumes"]
    assert "/dev/tcp/127.0.0.1/8081" in " ".join(kex_svc["healthcheck"]["test"])
    env_map = dict(kex_svc["environment"])
    # Les vues et les liens vers les livrables marchent sans réglage, jeton gardé côté Argos Supervisor.
    assert env_map["KEX_UI_A2UI_ENABLED"] == "${KEX_UI_A2UI_ENABLED:-true}"
    assert env_map["KEX_UI_A2UI_AUDIT_REPORTS_UPSTREAM_URL"] == "http://myarchitec-mcp:8090/reports/"
    assert env_map["KEX_UI_A2UI_AUDIT_REPORTS_OUTPUT_ROOT"] == "/audit-output"
    assert env_map["SPRING_CONFIG_IMPORT"] == "optional:file:/app/config/kex-myarchitec.yml"
    assert env_map["SPRING_AI_MCP_CLIENT_STREAMABLEHTTP_CONNECTIONS_MYARCHITEC_URL"] == "http://myarchitec-mcp:8090"
    assert env_map["SPRING_AI_MCP_CLIENT_STREAMABLEHTTP_CONNECTIONS_MYARCHITEC_ENDPOINT"] == "/mcp"
    assert env_map["SPRING_AI_MCP_CLIENT_STREAMABLEHTTP_CONNECTIONS_MYARCHITEC_PROTOCOL"] == "LEGACY"


def test_unified_mcp_publishes_kex_skills_catalogue_and_templates() -> None:
    srv = create_unified_server(profile="read-only")

    resource_uris = {str(r.uri) for r in asyncio.run(srv.list_resources())}
    assert "kex://skills" in resource_uris

    template_uris = {str(t.uri_template) for t in asyncio.run(srv.list_resource_templates())}
    assert "skill://{name}/SKILL.md" in template_uris

    cat_contents = asyncio.run(srv.read_resource("kex://skills"))
    assert len(cat_contents) == 1
    entries = json.loads(str(cat_contents[0].content))
    expected_names = {
        "software-architecture-audit",
        "software-specification-discovery",
        "spec-api-events-analyst",
        "spec-data-analyst",
        "spec-dotnet",
        "spec-functional-analyst",
        "spec-java-spring",
        "spec-polyglot-web-python",
        "architecture-diff-and-impact",
        "cross-deliverable-validation",
        "adr-lifecycle",
        "architecture-decision-session",
        "architecture-review-brief",
        "multi-repository-mapping",
        "project-dossiers",
    }
    assert {e["frontmatter"]["name"] for e in entries} == expected_names

    name_re = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
    for entry in entries:
        fm = entry["frontmatter"]
        name = fm["name"]
        assert name_re.match(name)
        uri = entry["uri"]
        assert uri == f"skill://{name}/SKILL.md"
        manifest_file = entry["resources"][0]
        assert manifest_file["uri"] == uri

        skill_contents = asyncio.run(srv.read_resource(uri))
        assert len(skill_contents) == 1
        markdown = str(skill_contents[0].content)
        assert len(markdown.strip()) <= KEX_SKILL_MAX_CHARS

        raw_bytes = markdown.encode("utf-8")
        assert manifest_file["size"] == len(raw_bytes)
        assert manifest_file["digest"] == f"sha256:{hashlib.sha256(raw_bytes).hexdigest()}"
        assert _parse_flat_frontmatter(markdown) == fm
        if name == "architecture-diff-and-impact":
            assert "diff_architecture_runs" in markdown
        if name == "multi-repository-mapping":
            assert "align_polyglot_concepts" in markdown
            assert "get_ontology_arbitration_brief" in markdown
            assert "record_ontology_arbitrations" in markdown


def test_probe_kex_integration_reports_archdiff_and_onto4_tools() -> None:
    def fetch_missing(url: str, _headers: dict[str, str], _timeout: int) -> tuple[int, str]:
        if url.endswith("/api/agent/mcp/servers"):
            return 200, json.dumps(
                [
                    {
                        "name": "myarchitec",
                        "initialized": True,
                        "tools": [{"name": "myarchitec__system_landscape"}, {"name": "myarchitec__diff_architecture_runs"}],
                    }
                ]
            )
        return 404, "{}"

    res = probe_kex_integration(kex_url="http://localhost:8081", fetch_fn=fetch_missing)
    assert res["ok"] is True
    assert res["archdiff_onto_tools_present"] == ["diff_architecture_runs"]
    assert "align_polyglot_concepts" in res["missing_archdiff_onto_tools"]
    assert any("ARCH-DIFF / ONTO-4" in w for w in res["warnings"])


def test_import_kex_skills_helper(capsys) -> None:
    secret_api_key = "kex-import-secret-123"
    seen: list[tuple[str, dict[str, str]]] = []

    def fake_post(url: str, headers: dict[str, str], timeout: int) -> tuple[int, str]:
        seen.append((url, headers))
        assert url == "http://127.0.0.1:8081/api/agent/skills/import/myarchitec"
        assert headers.get("Authorization") == f"Bearer {secret_api_key}"
        return 200, json.dumps(
            {
                "connection": "myarchitec",
                "outcomes": [
                    {"name": "software-architecture-audit", "status": "PROPOSED", "detail": "En revue", "skillId": "s1"},
                    {"name": "spec-java-spring", "status": "KNOWN", "detail": "Déjà en revue"},
                ],
            }
        )

    res = import_kex_skills(
        kex_url="http://127.0.0.1:8081",
        api_key=secret_api_key,
        connection_name="myarchitec",
        post_fn=fake_post,
    )
    assert res["ok"] is True
    assert res["proposed_count"] == 1
    assert len(seen) == 1
    assert secret_api_key not in json.dumps(res)

    from myarchitec.cli import main as cli_main

    try:
        cli_main(["kex-probe", "--help"])
    except SystemExit as exc:
        assert exc.code == 0
    assert "--import-skills" in capsys.readouterr().out


def test_uvicorn_log_config_filters_benign_h2c_upgrade_warnings() -> None:
    import logging
    import logging.config

    from myarchitec.common.mcp_transport import build_uvicorn_log_config

    cfg = build_uvicorn_log_config()
    assert "ignore_benign_upgrade" in cfg["filters"]
    assert "ignore_benign_upgrade" in cfg["loggers"]["uvicorn.error"]["filters"]

    logging.config.dictConfig(cfg)
    err_logger = logging.getLogger("uvicorn.error")
    captured: list[str] = []

    class _CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(record.getMessage())

    handler = _CaptureHandler()
    err_logger.addHandler(handler)
    try:
        err_logger.warning("Unsupported upgrade request.")
        err_logger.warning(
            "No supported WebSocket library detected. Please use \"pip install 'uvicorn[standard]'\"."
        )
        err_logger.warning("Alerte réelle à conserver")
        err_logger.error("Erreur réelle à conserver")
    finally:
        err_logger.removeHandler(handler)

    assert captured == ["Alerte réelle à conserver", "Erreur réelle à conserver"]


def test_openrouter_compose_needs_only_the_key_and_ignores_other_providers() -> None:
    root = Path(__file__).resolve().parents[1]
    raw = (root / "docker-compose.openrouter.yml").read_text(encoding="utf-8")
    assert contains_unredacted_secret(raw) == []
    compose = yaml.safe_load(raw)
    base = yaml.safe_load((root / "docker-compose.kex-anharness.yml").read_text(encoding="utf-8"))

    # Mêmes services que la pile de référence, hérités et non recopiés.
    assert compose["services"].keys() == base["services"].keys()
    for name, service in compose["services"].items():
        assert service["extends"] == {"file": "docker-compose.kex-anharness.yml", "service": name}
    assert compose["volumes"].keys() == base["volumes"].keys()
    assert compose["networks"].keys() == base["networks"].keys()

    env = compose["services"]["kex-anharness"]["environment"]
    assert env["KEX_AGENT_LLM_PROVIDER"] == "openai"
    assert env["SPRING_PROFILES_ACTIVE"] == ""
    assert env["ANTHROPIC_API_KEY"] == ""
    assert env["OPENROUTER_API_KEY"].startswith("${OPENROUTER_API_KEY:?")
