"""Tests unitaires et d'intégration pour ARCH-DIFF (diff multi-artefacts, Mermaid, CLI, PR review, MCP, Studio)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from myarchitec.cli import main as cli_main
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.pr_review import render_review
from myarchitec.report_mcp.arch_diff import compare_architecture_runs
from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
from myarchitec.report_mcp.state import set_compliance_entry, upsert_finding_entry
from myarchitec.unified_mcp.server import create_unified_server
from myarchitec.web_ui import create_studio_app


def _make_mini_repo(repo_dir: Path) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "README.md").write_text("# Demo Service\n", encoding="utf-8")
    (repo_dir / "app.py").write_text("def hello():\n    return 'world'\n", encoding="utf-8")
    return repo_dir


def _make_audit_run(repo_dir: Path, out_dir: Path, *, add_finding: bool = False) -> Path:
    bootstrap_audit_workspace(source_path=repo_dir, output_dir=out_dir)
    res_path = out_dir / "audit-results.json"
    if add_finding:
        upsert_finding_entry(
            audit_results_path=res_path,
            finding={
                "finding_id": "F-900",
                "title": "Absence de contrôle d'accès sur POST /orders",
                "severity": "high",
                "confidence": "high",
                "status": "non_compliant",
                "domain": "Securite",
                "observation": "Endpoint POST /orders exposé sans authentification.",
                "impact": "Création de commandes non autorisée.",
                "recommendation": "Protéger la route par OAuth2/JWT.",
                "priority": "P1",
                "acceptance_criteria": "Un appel anonyme reçoit 401.",
                "related_requirements": ["STD-001"],
                "proofs": [{"path": "app.py", "start_line": 1, "end_line": 2, "excerpt": "def hello():"}],
            },
            verify_proofs=False,
        )
    set_compliance_entry(
        audit_results_path=res_path,
        req_id="STD-001",
        status="non_compliant" if add_finding else "compliant",
        confidence="high",
        justification="Vérification de test",
        finding_ids=["F-900"] if add_finding else None,
    )
    return out_dir


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def test_arch_diff_multi_artifacts_and_visual_exports(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path / "repo")
    base_dir = _make_audit_run(repo, tmp_path / "run_base", add_finding=False)
    curr_dir = _make_audit_run(repo, tmp_path / "run_curr", add_finding=True)

    # Graphe AKM v2
    _write_json(
        base_dir / "myarchitec-graph.json",
        {
            "nodes": [
                {"id": "app:svc", "kind": "application", "label": "OrdersSvc", "qualification": "DECLARED"},
                {"id": "store:pg", "kind": "data_store", "label": "PostgreSQL", "qualification": "DECLARED"},
                {"id": "ep:old", "kind": "endpoint", "label": "GET /legacy", "qualification": "INFERRED"},
            ],
            "edges": [
                {"source_id": "app:svc", "target_id": "store:pg", "kind": "DEPENDS_ON"},
                {"source_id": "app:svc", "target_id": "ep:old", "kind": "CONTAINS"},
            ],
        },
    )
    _write_json(
        curr_dir / "myarchitec-graph.json",
        {
            "nodes": [
                {"id": "app:svc", "kind": "application", "label": "OrdersSvc", "qualification": "VALIDATED"},
                {"id": "store:pg", "kind": "data_store", "label": "PostgreSQL", "qualification": "DECLARED"},
                {"id": "ep:new", "kind": "endpoint", "label": "POST /orders", "qualification": "DECLARED"},
            ],
            "edges": [
                {"source_id": "app:svc", "target_id": "store:pg", "kind": "DEPENDS_ON"},
                {"source_id": "app:svc", "target_id": "ep:new", "kind": "CONTAINS"},
            ],
        },
    )

    # DAA surfaces
    _write_json(
        base_dir / "daa" / "daa-knowledge.json",
        {
            "interfaces": {
                "endpoints": [{"method": "GET", "route": "/legacy", "handler": "LegacyCtrl", "evidence": "app.py:1"}],
                "messages": [{"topic": "orders.v1", "kind": "publishes", "evidence": "app.py:1"}],
                "jobs": [],
                "datastores": [{"name": "PostgreSQL"}],
            },
            "data_model": {"tables": [{"name": "orders"}]},
        },
    )
    _write_json(
        curr_dir / "daa" / "daa-knowledge.json",
        {
            "interfaces": {
                "endpoints": [{"method": "POST", "route": "/orders", "handler": "OrdersCtrl", "evidence": "app.py:2"}],
                "messages": [
                    {"topic": "orders.v1", "kind": "publishes", "evidence": "app.py:1"},
                    {"topic": "orders.alarmes", "kind": "publishes", "evidence": "app.py:2"},
                ],
                "jobs": [],
                "datastores": [{"name": "PostgreSQL"}],
            },
            "data_model": {"tables": [{"name": "orders"}, {"name": "alarmes"}]},
        },
    )

    # System landscape + ontology
    _write_json(
        base_dir / "system-landscape.json",
        {
            "edges": [{"source": "svc-a", "target": "svc-b", "kind": "http", "detail": "HTTP"}],
            "shared_datastores": [],
            "domain_ontology": {"canonical_concepts": [], "drift_findings": []},
        },
    )
    _write_json(
        curr_dir / "system-landscape.json",
        {
            "edges": [
                {"source": "svc-a", "target": "svc-b", "kind": "http", "detail": "HTTP"},
                {"source": "svc-a", "target": "svc-c", "kind": "kafka", "detail": "topic:orders.alarmes"},
            ],
            "shared_datastores": [],
            "domain_ontology": {
                "canonical_concepts": [
                    {
                        "concept_id": "CONCEPT-001",
                        "canonical_name": "Alarme",
                        "canonical_stem": "alarme",
                        "applications": ["svc-a", "svc-c"],
                        "languages": ["java", "csharp"],
                        "qualification": "INFERRED",
                    }
                ],
                "drift_findings": [
                    {
                        "code": "SL-CONCEPT-DRIFT",
                        "severity": "moyenne",
                        "subject": "Alarme (svc-a, svc-c)",
                        "message": "Divergence de type sur le champ montant (integer vs string).",
                    }
                ],
            },
        },
    )

    out_diff = tmp_path / "diff_out"
    res = compare_architecture_runs(base_dir, curr_dir, output_dir=out_diff)

    assert res["sources_compared"] == {"audit": True, "graph": True, "daa": True, "system_landscape": True}
    s = res["summary"]
    assert s["has_changes"] is True
    assert s["findings_new"] == 1
    assert s["nodes_added"] == 1
    assert s["nodes_removed"] == 1
    assert s["nodes_modified"] == 1
    assert s["endpoints_added"] == 1
    assert s["endpoints_removed"] == 1
    assert s["topics_added"] == 1
    assert s["tables_changed"] == 1
    assert s["concepts_added"] == 1
    assert s["concept_drifts_new"] == 1

    mmd = res["mermaid"]
    assert "classDef added" in mmd
    assert "classDef removed" in mmd
    assert "classDef changed" in mmd
    assert "POST /orders" in mmd
    assert "GET /legacy" in mmd

    for key in ("json", "md", "mmd", "html"):
        p = Path(res["output_files"][key])
        assert p.is_file() and p.stat().st_size > 20


def test_arch_diff_partial_folder_and_empty_error(tmp_path: Path) -> None:
    empty_a = tmp_path / "empty_a"
    empty_b = tmp_path / "empty_b"
    empty_a.mkdir()
    empty_b.mkdir()
    with pytest.raises(AuditError) as exc_info:
        compare_architecture_runs(empty_a, empty_b)
    assert exc_info.value.code == ErrorCode.VALIDATION_FAILED

    # Fonctionnement partiel avec uniquement myarchitec-graph.json
    _write_json(empty_a / "myarchitec-graph.json", {"nodes": [{"id": "n1", "kind": "service", "label": "SvcA"}], "edges": []})
    _write_json(
        empty_b / "myarchitec-graph.json",
        {"nodes": [{"id": "n1", "kind": "service", "label": "SvcA"}, {"id": "n2", "kind": "service", "label": "SvcB"}], "edges": []},
    )
    res = compare_architecture_runs(empty_a, empty_b)
    assert res["sources_compared"] == {"audit": False, "graph": True, "daa": False, "system_landscape": False}
    assert res["summary"]["nodes_added"] == 1
    # Numérotation séquentielle sans saut (uniquement Synthèse + Schéma -> ## 1. puis ## 2.)
    assert "## 1. Synthèse exécutive" in res["markdown"]
    assert "## 2. Schéma de diff visuel" in res["markdown"]
    assert "## 5." not in res["markdown"]


def test_arch_diff_cli_auto_from_source(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo_a = tmp_path / "repo_a"
    repo_a.mkdir()
    (repo_a / "README.md").write_text("# Service A\n", encoding="utf-8")
    (repo_a / "app.py").write_text(
        "from fastapi import FastAPI\napp = FastAPI()\n@app.get('/v1/items')\ndef get_items():\n    return []\n",
        encoding="utf-8",
    )

    wrapper_b = tmp_path / "wrapper_b"
    repo_b = wrapper_b / "repo_b"
    repo_b.mkdir(parents=True)
    (repo_b / "README.md").write_text("# Service B\n", encoding="utf-8")
    (repo_b / "app.py").write_text(
        "from fastapi import FastAPI\napp = FastAPI()\n"
        "@app.get('/v1/items')\ndef get_items():\n    return []\n"
        "@app.post('/v1/orders')\ndef create_order():\n    return {'ok': True}\n",
        encoding="utf-8",
    )

    rc = cli_main(["diff", str(repo_a), str(wrapper_b), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["sources_compared"]["audit"] is True
    assert payload["sources_compared"]["graph"] is True
    assert payload["sources_compared"]["daa"] is True
    assert payload["summary"]["endpoints_added"] >= 1


def test_arch_diff_blocks_unredacted_secret_on_write(tmp_path: Path) -> None:
    a = tmp_path / "a"
    b = tmp_path / "b"
    _write_json(a / "myarchitec-graph.json", {"nodes": [], "edges": []})
    _write_json(
        b / "myarchitec-graph.json",
        {
            "nodes": [
                {
                    "id": "n1",
                    "kind": "service",
                    "label": "ghp_" + "A" * 36,
                }
            ],
            "edges": [],
        },
    )
    with pytest.raises(AuditError) as exc_info:
        compare_architecture_runs(a, b, output_dir=tmp_path / "out")
    assert exc_info.value.code == ErrorCode.SECRET_EXPOSURE_BLOCKED


def test_arch_diff_cli_pr_review_mcp_and_studio(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = _make_mini_repo(tmp_path / "repo")
    reports_root = tmp_path / "reports"
    base_dir = _make_audit_run(repo, reports_root / "run_base", add_finding=False)
    curr_dir = _make_audit_run(repo, reports_root / "run_curr", add_finding=True)
    _write_json(base_dir / "myarchitec-graph.json", {"nodes": [{"id": "s1", "kind": "service", "label": "Alpha"}], "edges": []})
    _write_json(
        curr_dir / "myarchitec-graph.json",
        {"nodes": [{"id": "s1", "kind": "service", "label": "Alpha"}, {"id": "s2", "kind": "service", "label": "Beta"}], "edges": []},
    )

    # 1. CLI `myarchitec diff --json`
    rc = cli_main(["diff", str(base_dir), str(curr_dir), "--json"])
    assert rc == 0
    cli_payload = json.loads(capsys.readouterr().out)
    assert cli_payload["summary"]["nodes_added"] == 1
    assert cli_payload["summary"]["findings_new"] == 1

    # 2. PR Review integration
    pr_md = render_review(
        {
            "defects": [],
            "refuted": [],
            "rejected_by_person": 0,
            "reviewed": {"app.py": "abc"},
            "to_review": 1,
            "reused": 0,
            "not_reviewed": [],
            "skipped": [],
            "refused_answers": [],
            "spending": {"models": ["test"]},
            "spending_text": "0 $",
            "head": "1234567890",
        },
        arch_diff=cli_payload,
    )
    assert "### Impact architectural (ARCH-DIFF)" in pr_md
    assert "Graphe AKM v2" in pr_md

    # 3. MCP tool `diff_architecture_runs` present in strict-read-only profile
    strict_srv = create_unified_server(profile="strict-read-only")
    strict_names = {t.name for t in asyncio.run(strict_srv.list_tools())}
    assert "diff_architecture_runs" in strict_names

    # 4. Studio `/api/arch-diff` & enriched `/api/compare`
    app = create_studio_app(reports_dir=reports_root)
    client = TestClient(app)

    r_ad = client.post("/api/arch-diff", json={"baseline_rel_dir": "run_base", "current_rel_dir": "run_curr"})
    assert r_ad.status_code == 200
    assert r_ad.json()["summary"]["nodes_added"] == 1

    r_cmp = client.post(
        "/api/compare",
        json={
            "baseline_rel_path": "run_base/audit-results.json",
            "current_rel_path": "run_curr/audit-results.json",
        },
    )
    assert r_cmp.status_code == 200
    cmp_body = r_cmp.json()
    assert "maturity_delta" in cmp_body
    assert "architecture_diff" in cmp_body
    assert cmp_body["architecture_diff"]["summary"]["nodes_added"] == 1
