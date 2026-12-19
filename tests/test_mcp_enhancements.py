"""Tests des 5 axes d'amélioration MCP (run_pre_audit, --toolsets, read_source_slice, summary_only, Resources/Prompts, report_urls, Kex)."""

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
    # Filtrage --toolsets dat : uniquement 6 outils au lieu de 49
    dat_srv = create_unified_server(profile="read-only", toolsets=["dat"])
    dat_tools = {t.name for t in asyncio.run(dat_srv.list_tools())}
    assert dat_tools == {
        "server_info",
        "read_source_slice",
        "generate_dat",
        "compare_dat",
        "manage_dat_mapping",
        "review_dat_decision",
    }
    info = _payload(asyncio.run(dat_srv.call_tool("server_info", {})))
    assert info["active_toolsets"] == ["dat"]
    assert set(info["implemented_tools"]) == dat_tools

    # Serveur complet : 12 Resources & 10 Prompts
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

    prompt_names = {p.name for p in asyncio.run(full_srv.list_prompts())}
    assert len(prompt_names) == 10
    assert {
        "dat-generate",
        "dat-review-divergences",
        "kafka-and-argos-review",
        "explain-audit",
        "prepare-architecture-review",
        "architecture-impact-review",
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

    # Gouvernance Kex-anHarness mise à jour
    kex_cfg = yaml.safe_load((Path(__file__).resolve().parents[1] / "compose" / "kex-myarchitec.yml").read_text(encoding="utf-8"))
    rules = kex_cfg["kex"]["agent"]["tools"]["rules"]
    ttl = kex_cfg["kex"]["agent"]["tools"]["read-cache"]["ttl"]
    assert "manage_dat_mapping" in rules and "review_dat_decision" in rules
    assert {"read_source_slice", "compare_dat", "get_review_queue"} <= set(ttl.keys())
