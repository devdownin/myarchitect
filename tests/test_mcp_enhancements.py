"""Tests des 5 axes d'amélioration MCP (run_pre_audit, --toolsets, read_source_slice, summary_only, Resources/Prompts, report_urls, Argos Supervisor)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import yaml

from myarchitec.common.mcp_transport import register_reports_routes
from myarchitec.repo_mcp.server import create_server as create_repo_server
from myarchitec.report_mcp.server import create_server as create_report_server
from myarchitec.unified_mcp.server import create_unified_server


def _payload(res: object) -> dict:
    sc = getattr(res, "structuredContent", None)
    if isinstance(sc, dict):
        return sc
    return json.loads(res.content[0].text)  # type: ignore[attr-defined]


def _make_mini_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "mini-app"
    (repo / "src").mkdir(parents=True)
    (repo / "docs" / "adr").mkdir(parents=True)
    (repo / "pom.xml").write_text("<project><artifactId>mini-app</artifactId></project>\n", encoding="utf-8")
    fake_ghp = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    (repo / "src" / "Main.java").write_text(
        "package com.acme;\n"
        f"// token = {fake_ghp}\n"
        "public class Main {\n"
        "    public static void main(String[] args) {}\n"
        "}\n",
        encoding="utf-8",
    )
    (repo / "docs" / "adr" / "001-prop.md").write_text("# Proposition cache\nStatus: Proposed\n", encoding="utf-8")
    return repo


def test_read_source_slice_and_summary_only(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    srv = create_repo_server()

    # Lecture bornée + masquage secret
    sl = _payload(
        asyncio.run(
            srv.call_tool(
                "read_source_slice",
                {"source_path": str(repo), "rel_path": "src/Main.java", "start_line": 1, "end_line": 4},
            )
        )
    )
    assert sl["path"] == "src/Main.java"
    assert sl["start_line"] == 1 and sl["end_line"] == 4
    assert sl["redacted_secrets_count"] >= 1
    assert "A1b2C3d4" not in sl["excerpt"]
    assert "****" in sl["excerpt"]

    # Blocage path traversal ../
    esc = _payload(
        asyncio.run(
            srv.call_tool(
                "read_source_slice",
                {"source_path": str(repo), "rel_path": "../outside.txt"},
            )
        )
    )
    assert esc["error"]["code"] == "PATH_OUTSIDE_SCOPE"

    # summary_only sur repository_inventory & scan_heuristics
    inv_sum = _payload(
        asyncio.run(srv.call_tool("repository_inventory", {"source_path": str(repo), "summary_only": True}))
    )
    assert inv_sum["summary_only"] is True
    assert "modules_count" in inv_sum and "dependencies_count" in inv_sum

    heur_sum = _payload(
        asyncio.run(srv.call_tool("scan_heuristics", {"source_path": str(repo), "summary_only": True}))
    )
    assert heur_sum["summary_only"] is True
    assert "total_hits" in heur_sum


def test_toolsets_filtering_and_new_resources_prompts() -> None:
    # Filtrage --toolsets dat : uniquement les outils DAT + contexte AKM v2
    dat_srv = create_unified_server(profile="read-only", toolsets=["dat"])
    dat_tools = {t.name for t in asyncio.run(dat_srv.list_tools())}
    assert dat_tools == {
        "search_code",
        "find_callers",
        "get_architecture_choices",
        "decide_architecture_choice",
        "get_reading_plan",
        "record_code_notes",
        "get_story_brief",
        "record_application_story",
        "generate_application_dossier",
        "server_info",
        "read_source_slice",
        "generate_dat",
        "generate_dex",
        "compare_dat",
        "manage_dat_mapping",
        "review_dat_decision",
        "build_architecture_graph",
        "get_component_context",
        "get_documentation_impact",
        "validate_dossier_consistency",
        "diff_architecture_runs",
    }
    info = _payload(asyncio.run(dat_srv.call_tool("server_info", {})))
    assert info["active_toolsets"] == ["dat"]
    assert set(info["implemented_tools"]) == dat_tools
    assert info["tools_count"] == len(dat_tools)
    assert info["graph_schema_version"] == "2.1"

    # Serveur complet : 12 Resources (+ 5 templates) & 12 Prompts
    full_srv = create_unified_server(profile="full")
    res_uris = {str(r.uri) for r in asyncio.run(full_srv.list_resources())}
    assert len(res_uris) == 12
    assert {
        "myarchitec://schemas/dat-knowledge",
        "myarchitec://schemas/supervision-manifest",
        "myarchitec://schemas/myarchitec-graph",
        "myarchitec://schemas/spec-registry",
        "myarchitec://templates/dat-arc42",
    } <= res_uris

    tpl_uris = {str(t.uri_template) for t in asyncio.run(full_srv.list_resource_templates())}
    assert "myarchitec://dossiers/{dossier_id}/spec-registry" in tpl_uris

    prompt_names = {p.name for p in asyncio.run(full_srv.list_prompts())}
    assert len(prompt_names) == 12
    assert {
        "dat-generate",
        "dat-review-divergences",
        "kafka-and-argos-review",
        "kafka-crosscheck-audit",
        "explain-audit",
        "prepare-architecture-review",
        "architecture-impact-review",
        "system-landscape-review",
    } <= prompt_names


def test_run_pre_audit_review_queue_dat_decision_issues_and_report_urls(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    out = tmp_path / "reports"
    srv = create_report_server(allow_exec=False)
    register_reports_routes(srv, out)

    # 1 seul appel MCP : run_pre_audit (+ include_dat=True) + report_urls auto
    pre = _payload(
        asyncio.run(
            srv.call_tool(
                "run_pre_audit",
                {
                    "source_path": str(repo),
                    "output_dir": str(out / "mini"),
                    "audience": "executive",
                    "include_dat": True,
                },
            )
        )
    )
    assert Path(pre["files"]["docx"]).name.startswith("audit-executive-")
    assert Path(pre["files"]["html"]).is_file()
    assert Path(pre["files"]["review_sheet"]).is_file()
    assert Path(pre["files"]["dat_html"]).is_file()
    assert pre["report_urls"]["html"].startswith("/reports/mini/")
    assert pre["report_urls"]["dat_html"].startswith("/reports/mini/dat/")

    # get_review_queue en MCP
    rq = _payload(
        asyncio.run(srv.call_tool("get_review_queue", {"audit_results_path": pre["files"]["audit_results"]}))
    )
    assert "items" in rq and "summary" in rq

    # export_remediation_issues en MCP
    exp = _payload(
        asyncio.run(
            srv.call_tool(
                "export_remediation_issues",
                {"audit_results_path": pre["files"]["audit_results"], "fmt": "jira-csv"},
            )
        )
    )
    assert Path(exp["output_path"]).is_file()
    assert exp["report_urls"]["export"].startswith("/reports/")

    # review_dat_decision en MCP (valide la proposition d'ADR dans dat-knowledge.json)
    dec = _payload(
        asyncio.run(
            srv.call_tool(
                "review_dat_decision",
                {
                    "dat_knowledge_path": pre["files"]["dat_json"],
                    "kind": "adr",
                    "item_id": "ADR-001",
                    "decision": "validate",
                    "reviewer": "LeadArchi",
                },
            )
        )
    )
    assert dec["adrs_proposed_count"] == 0 and dec["adrs_validated_count"] == 1
    assert dec["report_urls"]["html"].endswith("/dat.html")

    # Gouvernance Argos Supervisor mise à jour
    kex_cfg = yaml.safe_load((Path(__file__).resolve().parents[1] / "compose" / "kex-myarchitec.yml").read_text(encoding="utf-8"))
    rules = kex_cfg["kex"]["agent"]["tools"]["rules"]
    ttl = kex_cfg["kex"]["agent"]["tools"]["read-cache"]["ttl"]
    assert "manage_dat_mapping" in rules and "review_dat_decision" in rules
    assert {"read_source_slice", "compare_dat", "get_review_queue", "get_audit_history", "system_landscape"} <= set(ttl.keys())
    assert rules["apply_batch_review"]["governed-only"]


def test_mcp_v2_new_tools_resources_transport_and_error_handling(tmp_path: Path) -> None:
    from myarchitec.common.mcp_transport import ALLOWED_REPORT_EXTENSIONS, build_transport_security
    from myarchitec.unified_mcp.server import get_unified_server_info

    # 1. Extensions & sécurité transport HTTP/HTTPS
    assert {".mmd", ".dsl", ".txt"} <= ALLOWED_REPORT_EXTENSIONS
    sec = build_transport_security("mcp.acme.local:8090")
    assert sec is not None
    assert "https://mcp.acme.local:8090" in sec.allowed_origins
    assert "http://mcp.acme.local:8090" in sec.allowed_origins

    # 2. Signalement des toolsets inconnus dans server_info
    bad_info = get_unified_server_info(profile="read-only", toolsets=["audit", "unknown_ts"])
    assert bad_info["unknown_toolsets"] == ["unknown_ts"]

    # 3. Nouveaux outils MCP : build_architecture_graph, get_audit_history, apply_batch_review + report_urls
    repo = _make_mini_repo(tmp_path)
    out = tmp_path / "reports"
    srv = create_unified_server(profile="read-only")
    register_reports_routes(srv, out)

    pre = _payload(
        asyncio.run(
            srv.call_tool(
                "run_pre_audit",
                {"source_path": str(repo), "output_dir": str(out / "mini"), "include_dat": False},
            )
        )
    )
    boot_specs = _payload(
        asyncio.run(
            srv.call_tool(
                "bootstrap_spec_workspace",
                {"source_path": str(repo), "output_dir": str(out / "mini" / "specs"), "render_initial_docs": True},
            )
        )
    )
    assert Path(boot_specs["files"]["draft"]).is_file()

    # build_architecture_graph (migrate=True)
    g_res = _payload(
        asyncio.run(srv.call_tool("build_architecture_graph", {"output_dir": str(out / "mini"), "migrate": True}))
    )
    assert g_res["migrated"] is True
    assert g_res["report_urls"]["graph"].endswith("/mini/myarchitec-graph.json")

    # build_project_dossier avec audience="executive" + report_urls
    dos = _payload(
        asyncio.run(srv.call_tool("build_project_dossier", {"output_dir": str(out / "mini"), "audience": "executive"}))
    )
    assert dos["report_urls"]["index"].endswith("/mini/dossier-index.md")

    # get_audit_history (include_svg=False par défaut)
    hist = _payload(asyncio.run(srv.call_tool("get_audit_history", {"reports_dir": str(out)})))
    assert hist["projects_count"] >= 1
    assert "trend_svg" not in hist["items"][0]
    hist_svg = _payload(asyncio.run(srv.call_tool("get_audit_history", {"reports_dir": str(out), "include_svg": True})))
    assert "<svg" in hist_svg["items"][0]["trend_svg"]

    # apply_batch_review : rejet > 200 items + application nominale
    too_many = _payload(
        asyncio.run(
            srv.call_tool(
                "apply_batch_review",
                {
                    "audit_results_path": pre["files"]["audit_results"],
                    "items": [{"kind": "finding", "id": f"F-{i:03d}", "decision": "confirm"} for i in range(201)],
                },
            )
        )
    )
    assert too_many["error"]["code"] == "VALIDATION_FAILED"

    # Gestion JSON corrompu sur get_audit_summary (erreur structurée, zéro traceback)
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not valid json", encoding="utf-8")
    err_sum = _payload(asyncio.run(srv.call_tool("get_audit_summary", {"audit_results_path": str(corrupt)})))
    assert err_sum["error"]["code"] == "VALIDATION_FAILED"

    # 4. Resources dynamiques via _served_reports_root (sans MYARCHITEC_REPORTS_DIR) + spec-registry template
    spec_reg_res = asyncio.run(srv.read_resource("myarchitec://dossiers/mini/spec-registry"))
    spec_reg_json = json.loads(spec_reg_res[0].content)
    assert "items" in spec_reg_json

    graph_res = asyncio.run(srv.read_resource("myarchitec://dossiers/mini/graph"))
    graph_json = json.loads(graph_res[0].content)
    assert graph_json["schema_version"] == "2.1"

    # 5. Prompts : kafka-and-argos-review utilise bien `sources=[...]` + system-landscape-review
    p_kafka = asyncio.run(srv.get_prompt("kafka-and-argos-review", {"source_path": "/tmp/repos"}))
    assert "sources=['/tmp/repos']" in p_kafka.messages[0].content.text
    p_sl = asyncio.run(srv.get_prompt("system-landscape-review", {"sources": "/tmp/repos"}))
    assert "system_landscape" in p_sl.messages[0].content.text
