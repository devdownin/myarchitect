"""Tests Phase 4 : pagination MCP, 6 nouveaux outils, Resources dynamiques, Prompts, FINOS CALM, ADR MADR, GWT & Skills."""

from __future__ import annotations

import asyncio
from datetime import date
import json
from pathlib import Path

import pytest

from myarchitec.common.errors import AuditError
from myarchitec.common.kex_integration import KEX_SKILL_MAX_CHARS, _parse_flat_frontmatter
from myarchitec.common.labels import compute_maturity
from myarchitec.common.models import (
    AuditMetadata,
    AuditResults,
    ComplianceEntry,
    ComplianceStatus,
    Confidence,
    Finding,
    FindingProof,
    FindingStatus,
    InfoLevel,
    Priority,
    Severity,
)
from myarchitec.common.pagination import decode_cursor, encode_cursor, paginate_items
from myarchitec.dat.models import (
    AdrEntry,
    ArchitectureKnowledgeModel,
    FactQualification,
    GenerationMetadata,
    GitMetadata,
)
from myarchitec.report_mcp.calm_exporter import export_calm_architecture, validate_calm_patterns
from myarchitec.report_mcp.evidence import record_evidence
from myarchitec.report_mcp.graph_builder import build_unified_graph
from myarchitec.report_mcp.server import create_server as create_report_server
from myarchitec.report_mcp.spec_bootstrap import build_draft_spec_data
from myarchitec.report_mcp.spec_exporters import export_madr_files, export_spec_artifacts
from myarchitec.report_mcp.spec_registry import build_spec_registry_from_draft, save_spec_registry
from myarchitec.unified_mcp.server import create_unified_server


def _payload(res: object) -> dict:
    sc = getattr(res, "structuredContent", None)
    if isinstance(sc, dict):
        return sc
    return json.loads(res.content[0].text)  # type: ignore[attr-defined]


def test_pagination_cursor_roundtrip_and_invalid_cursor() -> None:
    items = list(range(12))
    p1 = paginate_items(items, limit=5)
    assert p1["items"] == [0, 1, 2, 3, 4]
    assert p1["has_more"] is True
    assert p1["next_cursor"] is not None

    p2 = paginate_items(items, cursor=p1["next_cursor"], limit=5)
    assert p2["items"] == [5, 6, 7, 8, 9]
    assert p2["has_more"] is True

    p3 = paginate_items(items, cursor=p2["next_cursor"], limit=5)
    assert p3["items"] == [10, 11]
    assert p3["has_more"] is False
    assert p3["next_cursor"] is None

    assert decode_cursor(encode_cursor(42)) == 42
    with pytest.raises(AuditError):
        decode_cursor("not-a-valid-cursor!!!")


def test_mcp_new_read_tools_resources_templates_and_prompts(tmp_path: Path, monkeypatch) -> None:
    reports = tmp_path / "reports"
    proj = reports / "orders"
    specs = proj / "specs"
    dat_dir = proj / "dat"
    specs.mkdir(parents=True)
    dat_dir.mkdir(parents=True)

    f1 = Finding(
        finding_id="F-001",
        title="Timeout manquant",
        domain="Résilience",
        severity=Severity.HIGH,
        confidence=Confidence.HIGH,
        status=FindingStatus.NON_COMPLIANT,
        related_requirements=["STD-016"],
        info_level=InfoLevel.FACT,
        observation="Obs",
        proofs=[FindingProof(path="src/OrderService.java", start_line=10, end_line=12, excerpt="new RestTemplate()", evidence_id="EV-001")],
        affected_components=["orders"],
        impact="Impact",
        recommendation="Rec",
        priority=Priority.P1,
        acceptance_criteria="OK",
    )
    matrix = [
        ComplianceEntry(
            req_id="STD-016",
            domain="Résilience",
            requirement="Timeouts explicites",
            status=ComplianceStatus.NON_COMPLIANT,
            severity=Severity.HIGH,
            confidence=Confidence.HIGH,
            justification="Timeout absent.",
            evidence_refs=["EV-001"],
            finding_ids=["F-001"],
        )
    ]
    comp = compute_maturity(matrix, [f1])
    audit = AuditResults(
        audit_id="AUD-P4-001",
        metadata=AuditMetadata(
            project="Orders",
            project_slug="orders",
            repository="org/orders",
            commit="deadbeef99",
            audit_date=date(2026, 12, 19),
            referential="Standard",
            referential_version="1.2",
        ),
        summary={
            "overall_maturity": comp.overall_maturity,
            "compliance_stats": comp.compliance_stats,
            "findings_by_severity": comp.findings_by_severity,
            "not_verifiable_rate": comp.not_verifiable_rate,
        },
        compliance_matrix=matrix,
        findings=[f1],
    )
    audit_path = proj / "audit-results.json"
    audit_path.write_text(json.dumps(audit.model_dump(mode="json"), indent=2), encoding="utf-8")

    record_evidence(
        proj,
        {
            "evidence_id": "EV-001",
            "audit_id": "AUD-P4-001",
            "type": "source_reference",
            "path": "src/OrderService.java",
            "start_line": 10,
            "end_line": 12,
            "excerpt": "new RestTemplate()",
        },
        verify_source=False,
    )

    draft = {
        "project_name": "Orders",
        "commit": "deadbeef99",
        "applications": [{"id": "APP-01", "name": "orders"}],
        "business_rules": [
            {
                "id": "RG-001",
                "rule": "Commande annulée non expédiable",
                "values": "CANCELLED",
                "info_level": "deduction",
                "symbol": "shipOrder",
                "evidence": "`src/OrderService.java:10-12`",
            }
        ],
    }
    reg, _ = build_spec_registry_from_draft(draft, project_slug="orders")
    save_spec_registry(reg, specs / "spec-registry.json")

    dat = ArchitectureKnowledgeModel(
        generation_metadata=GenerationMetadata(
            generated_at="2026-12-19T12:00:00+00:00",
            git=GitMetadata(commit_sha="deadbeef99", source_kind="git"),
        ),
        component_id="orders",
        component_name="Orders",
        adrs_validated=[
            AdrEntry(
                adr_id="ADR-001",
                title="Kafka",
                status="VALIDATED",
                decision="Kafka",
                qualification=FactQualification.DECLARED,
                linked_components=["orders"],
                linked_requirements=["STD-016"],
                linked_findings=["F-001"],
            )
        ],
    )
    (dat_dir / "dat-knowledge.json").write_text(json.dumps(dat.model_dump(mode="json"), indent=2), encoding="utf-8")
    build_unified_graph(proj)

    srv = create_report_server()

    # 1. list_audits (paginé)
    la = _payload(asyncio.run(srv.call_tool("list_audits", {"reports_dir": str(reports), "limit": 10})))
    assert la["total"] == 1
    assert la["items"][0]["audit_id"] == "AUD-P4-001"

    # 2. get_audit_summary
    summ = _payload(asyncio.run(srv.call_tool("get_audit_summary", {"audit_results_path": str(audit_path)})))
    assert summ["audit_id"] == "AUD-P4-001"
    assert "cat_verdict" in summ

    # 3. get_component_context
    cctx = _payload(asyncio.run(srv.call_tool("get_component_context", {"output_dir": str(proj), "component_id": "orders"})))
    assert cctx["component"]["name"] == "orders"
    assert any(a["id"] == "ADR-001" for a in cctx["component"]["adrs"])

    # 4. get_business_rules
    brs = _payload(asyncio.run(srv.call_tool("get_business_rules", {"output_dir": str(proj), "limit": 10})))
    assert brs["total"] == 1
    assert brs["items"][0]["id"] == "RG-001"

    # 5. get_audit_evidence étendu (req_id + rule_id + pagination)
    ev_req = _payload(asyncio.run(srv.call_tool("get_audit_evidence", {"output_dir": str(proj), "req_id": "STD-016", "rule_id": "RG-001", "limit": 5})))
    assert ev_req["requirement"]["req_id"] == "STD-016"
    assert ev_req["rule"]["rule_id"] == "RG-001"
    assert ev_req["count"] == 1

    # 6. validate_dossier_consistency
    vc = _payload(asyncio.run(srv.call_tool("validate_dossier_consistency", {"output_dir": str(proj)})))
    assert vc["valid"] is True

    # 7. Dynamic Resource Templates & Prompts
    monkeypatch.setenv("MYARCHITEC_REPORTS_DIR", str(reports))
    us = create_unified_server(profile="read-only")
    aud_res = asyncio.run(us.read_resource("myarchitec://audits/AUD-P4-001"))
    assert "AUD-P4-001" in str(aud_res[0].content)
    gr_res = asyncio.run(us.read_resource("myarchitec://dossiers/orders/graph"))
    assert "GRAPH-orders" in str(gr_res[0].content)
    std_res = asyncio.run(us.read_resource("myarchitec://standards/standard"))
    assert "STD-001" in str(std_res[0].content)

    p_exp = asyncio.run(us.get_prompt("explain-audit", {"audit_results_path": str(audit_path), "audience": "CODIR"}))
    assert "get_audit_summary" in str(p_exp)


def test_calm_export_and_pattern_validation_and_madr_and_gwt(tmp_path: Path) -> None:
    topo = {
        "topology": "single_repo_local",
        "applications": [
            {"id": "APP-01", "name": "orders", "role": "service", "frameworks": ["Spring Boot"], "datastores": ["PostgreSQL"], "brokers": ["Kafka"]}
        ],
    }
    surf = {
        "surfaces": {
            "endpoints": [{"kind": "spring_http", "symbol": "OrderController.get", "path": "OrderController.java", "start_line": 10, "end_line": 12, "details": {"method": "GET", "route": "/api/orders"}}],
            "security_boundaries": [{"kind": "spring_security", "symbol": "SecurityConfig", "path": "SecurityConfig.java", "start_line": 1, "end_line": 5, "details": {}}],
            "business_rules_hints": [{"kind": "threshold_constant", "symbol": "MAX_ITEMS", "path": "OrderPolicy.java", "start_line": 3, "end_line": 3, "details": {"value": "50"}}],
        }
    }

    # 1. Export CALM valide
    calm_res = export_calm_architecture(topo, surf, tmp_path / "calm.json", project_name="Orders")
    assert Path(calm_res["path"]).is_file()
    assert calm_res["validation"]["valid"] is True
    assert calm_res["nodes_count"] >= 4

    # 2. Violation CALM-PAT-001 (acteur -> database direct)
    bad_calm = {
        "nodes": [
            {"unique-id": "actor-1", "node-type": "actor", "name": "User"},
            {"unique-id": "db-1", "node-type": "database", "name": "ProdDB"},
        ],
        "relationships": [
            {
                "unique-id": "rel-bad",
                "protocol": "SQL",
                "relationship-type": {"interacts": {"actor": "actor-1", "nodes": ["db-1"]}},
            }
        ],
    }
    val_bad = validate_calm_patterns(bad_calm)
    assert val_bad["valid"] is False
    assert any(e["rule"] == "CALM-PAT-001" for e in val_bad["errors"])

    # 3. export_spec_artifacts avec format "calm"
    spec_out = tmp_path / "specs"
    (spec_out / "work").mkdir(parents=True)
    (spec_out / "work" / "topology.json").write_text(json.dumps(topo), encoding="utf-8")
    (spec_out / "work" / "spec-surfaces.json").write_text(json.dumps(surf), encoding="utf-8")
    exp = export_spec_artifacts(spec_out, formats=["calm"])
    assert "calm" in exp["artifacts"]
    assert Path(exp["artifacts"]["calm"]["path"]).is_file()

    # 4. Export MADR
    madr = export_madr_files(
        [{"adr_id": "ADR-001", "title": "Choix Kafka", "status": "VALIDATED", "decision": "Kafka", "linked_components": ["orders"]}],
        tmp_path / "adrs",
    )
    assert madr["count"] == 1
    assert "ADR-001" in Path(madr["files"][0]).read_text(encoding="utf-8")

    # 5. Scénarios Given/When/Then & tables de décision sourcés
    draft = build_draft_spec_data(topo, surf, source_path=tmp_path)
    assert len(draft["gwt_scenarios"]) == 1
    assert "`OrderController.java:10-12`" in draft["gwt_scenarios"][0]["evidence"]
    assert len(draft["decision_tables"]) == 1
    assert draft["decision_tables"][0]["rule_symbol"] == "MAX_ITEMS"


def test_new_agent_skills_respect_frontmatter_and_kex_budget() -> None:
    root = Path(__file__).resolve().parents[1] / "skills"
    for name in (
        "architecture-diff-and-impact",
        "cross-deliverable-validation",
        "adr-lifecycle",
        "architecture-decision-session",
        "architecture-review-brief",
        "spec-functional-analyst",
    ):
        md = (root / name / "SKILL.md").read_text(encoding="utf-8")
        assert len(md.strip()) <= KEX_SKILL_MAX_CHARS, f"{name} dépasse {KEX_SKILL_MAX_CHARS} car."
        fm = _parse_flat_frontmatter(md)
        assert fm.get("name") == name
        assert fm.get("description")
