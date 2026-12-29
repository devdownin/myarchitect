"""Tests de non-régression pour les Lots 1 (P0) et 2 (P1) de l'audit qualité documentaire."""

from __future__ import annotations

import csv
from datetime import date, timedelta
import io
import json
from pathlib import Path

from docx import Document
import pytest

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.governance import CAT_GO, CAT_NO_GO, compute_cat_verdict
from myarchitec.common.labels import compute_maturity, display_finding_title
from myarchitec.common.models import (
    AuditMetadata,
    AuditResults,
    ComplianceEntry,
    ComplianceStatus,
    Confidence,
    EffortEstimate,
    Finding,
    FindingProof,
    FindingStatus,
    HumanReview,
    HumanReviewStatus,
    InfoLevel,
    InventorySection,
    Priority,
    RemediationAction,
    RiskItem,
    Severity,
)
from myarchitec.dat.generator import _render_offline_html
from myarchitec.dat.models import ArchitectureKnowledgeModel, GenerationMetadata, GitMetadata
from myarchitec.report_mcp.calm_exporter import export_calm_architecture
from myarchitec.report_mcp.audit_figures import domain_scores
from myarchitec.report_mcp.doc_impact import render_pr_impact_markdown
from myarchitec.report_mcp.docx_theme import semantic_fill
from myarchitec.report_mcp.html_dashboard import _badge_class, build_specs_html_dashboard
from myarchitec.report_mcp.issue_exporter import export_remediation_issues
from myarchitec.report_mcp.report_generator import generate_report
from myarchitec.report_mcp.review import apply_human_review_sheet, export_human_review_sheet
from myarchitec.report_mcp.spec_bootstrap import build_draft_spec_data
from myarchitec.report_mcp.spec_charts import parse_spec_metrics
from myarchitec.report_mcp.spec_figures import render_spec_coverage_dashboard
from myarchitec.report_mcp.spec_exporters import export_inferred_openapi
from myarchitec.report_mcp.spec_renderer import validate_and_render_spec_bundle


def test_openapi_supports_aspnet_controller_and_minimal_api(tmp_path: Path) -> None:
    surfaces = {
        "surfaces": {
            "endpoints": [
                {
                    "kind": "aspnet_controller",
                    "symbol": "OrdersController.GetOrder",
                    "path": "src/Controllers/OrdersController.cs",
                    "start_line": 12,
                    "end_line": 20,
                    "details": {"method": "GET", "route": "/api/orders/{id}"},
                },
                {
                    "kind": "aspnet_minimal_api",
                    "symbol": "MapPostHealth",
                    "path": "src/Program.cs",
                    "start_line": 40,
                    "end_line": 44,
                    "details": {"method": "POST", "route": "/api/ping"},
                },
            ],
            "security_boundaries": [],
            "data_models": [],
        }
    }
    out_yaml = tmp_path / "openapi-inferred.yaml"
    res = export_inferred_openapi(surfaces, out_yaml, project_name="DotNetApp")
    assert res["paths_count"] == 2
    assert res["operations_count"] == 2
    text = out_yaml.read_text(encoding="utf-8")
    assert "/api/orders/{id}:" in text
    assert "/api/ping:" in text


def test_calm_filters_per_service_and_uses_accurate_protocols(tmp_path: Path) -> None:
    topology = {
        "topology": "monorepo",
        "applications": [
            {"name": "api", "path": "services/api", "role": "API", "datastores": ["PostgreSQL", "Redis"], "brokers": ["RabbitMQ"]},
            {"name": "worker", "path": "services/worker", "role": "Worker", "datastores": ["MongoDB"], "brokers": ["Apache Kafka"]},
        ],
        "compose_dependencies": {"api": ["worker"]},
    }
    surfaces = {
        "surfaces": {
            "endpoints": [{"kind": "spring_http", "path": "services/api/Ctrl.java", "symbol": "get"}],
            "security_boundaries": [{"kind": "spring_security", "path": "services/api/Sec.java", "symbol": "cfg"}],
        }
    }
    out_calm = tmp_path / "calm.json"
    export_calm_architecture(topology, surfaces, out_calm, project_name="Mono")
    calm = json.loads(out_calm.read_text(encoding="utf-8"))
    nodes = {n["unique-id"]: n for n in calm["nodes"]}
    assert nodes["service-api"]["interfaces"], "api doit avoir une interface HTTPS"
    assert "authentication" in (nodes["service-api"].get("controls") or {})
    assert not nodes["service-worker"]["interfaces"], "worker sans HTTP ne doit pas hériter des endpoints de api"
    assert "controls" not in nodes["service-worker"]

    rels = {r["unique-id"]: r for r in calm["relationships"]}
    assert rels["rel-service-api-to-db-postgresql"]["protocol"] == "PostgreSQL/SQL"
    assert rels["rel-service-api-to-db-redis"]["protocol"] == "RESP"
    assert rels["rel-service-api-to-queue-rabbitmq"]["protocol"] == "AMQP"
    assert rels["rel-service-worker-to-db-mongodb"]["protocol"] == "MongoDB"
    assert rels["rel-service-worker-to-queue-apache-kafka"]["protocol"] == "Kafka"
    assert "rel-service-api-to-service-worker" in rels


def test_spec_bootstrap_propagates_symbol_linked_features_and_clean_details(tmp_path: Path) -> None:
    topo = {"topology": "single_repo_local", "applications": [{"name": "demo", "path": ".", "role": "api"}]}
    surfaces = {
        "source": {"location": str(tmp_path), "branch": "main", "commit": "abc12345"},
        "surfaces": {
            "endpoints": [
                {
                    "kind": "spring_http",
                    "symbol": "OrderCtrl.create",
                    "path": "src/OrderCtrl.java",
                    "start_line": 10,
                    "end_line": 15,
                    "details": {"method": "POST", "route": "/api/orders"},
                }
            ],
            "messaging_and_events": [
                {
                    "kind": "kafka_listener",
                    "symbol": "onOrder",
                    "path": "src/Listener.java",
                    "start_line": 5,
                    "end_line": 9,
                    "details": {"topic": "orders.created", "group_id": "billing"},
                }
            ],
            "scheduled_and_async_jobs": [],
            "data_models": [],
            "security_boundaries": [],
            "business_rules_hints": [
                {
                    "kind": "threshold_constant",
                    "symbol": "MAX_ORDER_ITEMS",
                    "path": "src/OrderRules.java",
                    "start_line": 4,
                    "end_line": 4,
                    "details": {"value": "50"},
                }
            ],
        },
    }
    draft = build_draft_spec_data(topo, surfaces, source_path=tmp_path)
    assert draft["use_cases"][0]["linked_features"] == [draft["functional_domains"][0]["id"]]
    assert draft["business_rules"][0]["symbol"] == "MAX_ORDER_ITEMS"
    assert draft["business_rules"][0]["source_anchors"]
    kafka_iface = next(i for i in draft["interfaces"] if i["kind"] == "Consommateur Kafka")
    assert "{" not in kafka_iface["contract"]
    assert "Topic: orders.created" in kafka_iface["contract"]


def test_spec_renderer_escapes_md_cells_and_syncs_registry_and_charts_na(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "App.java").write_text("public class App { int x = 1; }\n", encoding="utf-8")
    out = tmp_path / "specs"
    spec_data = {
        "project_name": "Demo",
        "topology": "plain_directory",
        "repository": str(repo),
        "branch": "main",
        "commit": "12345678",
        "functional_domains": [
            {"id": "FEAT-001", "domain": "Core", "name": "A | B\nLine2", "summary": "Desc | pipe", "evidence": "`App.java:1`"}
        ],
        "use_cases": [
            {
                "id": "UC-001",
                "title": "Action principale",
                "info_level": "deduction",
                "evidence": ["`App.java:1`"],
                "main_flow": "Exécute.",
            }
        ],
        "business_rules": [],
    }
    res = validate_and_render_spec_bundle(out, source_path=repo, spec_data=spec_data, generate_docx=True)
    assert res["valid"] is True
    doc02 = (out / "02-functional-specifications.md").read_text(encoding="utf-8")
    assert r"A \| B Line2" in doc02
    assert "*(non validé)*" in doc02
    assert "*(non validée)*" not in doc02

    # Table RG vide ne doit pas compter les FEAT comme règles métier
    metrics = parse_spec_metrics(
        {
            "01-project-overview.md": (out / "01-project-overview.md").read_text(encoding="utf-8"),
            "02-functional-specifications.md": doc02,
            "03-technical-specifications.md": (out / "03-technical-specifications.md").read_text(encoding="utf-8"),
        },
        traceability={"citations_total": 0, "citations_verified": 0, "citations": []},
    )
    assert metrics["business_rules"] == []
    chart_png = tmp_path / "cov.png"
    render_spec_coverage_dashboard(metrics, chart_png)
    assert chart_png.is_file()

    # specs-dashboard.html enveloppé dans .layout-shell + role="tabpanel" + pas de details { open: true; }
    specs_html = build_specs_html_dashboard(out).read_text(encoding="utf-8")
    assert 'class="layout-shell"' in specs_html
    assert 'role="tabpanel"' in specs_html
    assert "details { open: true; }" not in specs_html
    assert "beforeprint" in specs_html


def test_cat_verdict_respects_active_waiver_and_rejects_expired() -> None:
    active_waived = ComplianceEntry(
        req_id="STD-019",
        domain="Sécurité",
        requirement="Zéro secret",
        status=ComplianceStatus.NON_COMPLIANT,
        severity=Severity.CRITICAL,
        confidence=Confidence.HIGH,
        justification="Dérogation CAT",
        finding_ids=["F-001"],
        gate="blocking_cat",
        human_review=HumanReview(
            status=HumanReviewStatus.WAIVED,
            reviewer="CAT",
            waiver_reason="Migration Vault Q2",
            waiver_expires_at=date.today() + timedelta(days=30),
        ),
    )
    cat_ok = compute_cat_verdict([active_waived])
    assert cat_ok.verdict == CAT_GO
    assert len(cat_ok.waived) == 1

    expired_waived = active_waived.model_copy(
        update={
            "human_review": HumanReview(
                status=HumanReviewStatus.WAIVED,
                reviewer="CAT",
                waiver_reason="Expirée",
                waiver_expires_at=date.today() - timedelta(days=1),
            )
        }
    )
    cat_bad = compute_cat_verdict([expired_waived])
    assert cat_bad.verdict == CAT_NO_GO
    assert len(cat_bad.waived) == 0


def testdomain_scores_weighted_and_semantic_fill_distinguishes_severity_and_confidence() -> None:
    matrix = [
        ComplianceEntry(
            req_id="STD-001", domain="Sécurité", requirement="R1",
            status=ComplianceStatus.COMPLIANT, severity=Severity.CRITICAL,
            confidence=Confidence.HIGH, justification="OK", weight=3.0,
        ),
        ComplianceEntry(
            req_id="STD-002", domain="Sécurité", requirement="R2",
            status=ComplianceStatus.NON_COMPLIANT, severity=Severity.LOW,
            confidence=Confidence.HIGH, justification="KO", finding_ids=["F-001"], weight=1.0,
        ),
    ]
    comp = compute_maturity(matrix, [])
    results = AuditResults(
        audit_id="AUD-W1",
        metadata=AuditMetadata(
            project="P",
            project_slug="p",
            repository="r",
            audit_date=date(2026, 12, 20),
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
        findings=[],
    )
    scores = domain_scores(results)
    assert scores["Sécurité"] == 75.0

    # CRITIQUE != ÉLEVÉE ; Confiance ÉLEVÉE = vert (pas rouge)
    crit_fill = semantic_fill("CRITIQUE")
    high_fill = semantic_fill("ÉLEVÉE")
    conf_high_fill = semantic_fill("ÉLEVÉE", col_header="Confiance")
    assert crit_fill is not None and high_fill is not None
    assert crit_fill[0] != high_fill[0]
    assert conf_high_fill is not None and conf_high_fill[0] == "DCFCE7"
    assert display_finding_title("[Indice automatique] Secret détecté") == "Secret détecté"


def test_audit_docx_layout_human_review_csv_safety_and_review_audit_id(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "App.java").write_text("public class App {}\n", encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()

    f1 = Finding(
        finding_id="F-001",
        title="[Indice automatique] Constat critique",
        domain="Sécurité & secrets",
        severity=Severity.CRITICAL,
        confidence=Confidence.HIGH,
        status=FindingStatus.NON_COMPLIANT,
        related_requirements=["STD-019"],
        info_level=InfoLevel.FACT,
        observation="Obs.",
        proofs=[FindingProof(path="App.java", start_line=1, end_line=1, excerpt="public class App {}")],
        impact="Imp.",
        recommendation="Rec.",
        priority=Priority.P0,
        acceptance_criteria="Crit.",
        human_review=HumanReview(
            status=HumanReviewStatus.VALIDATED,
            reviewer="Alice Architecte",
            comment="Confirmé en revue CAT",
        ),
    )
    matrix = [
        ComplianceEntry(
            req_id="STD-019",
            domain="Sécurité & secrets",
            requirement="Aucun secret en dur",
            status=ComplianceStatus.NON_COMPLIANT,
            severity=Severity.CRITICAL,
            confidence=Confidence.HIGH,
            justification="Constat F-001.",
            finding_ids=["F-001"],
            gate="blocking_cat",
            origin="deterministic",
            human_review=HumanReview(
                status=HumanReviewStatus.VALIDATED,
                reviewer="Alice Architecte",
                comment="Validé",
            ),
        )
    ]
    comp = compute_maturity(matrix, [f1])
    results = AuditResults(
        audit_id="AUD-LOT2",
        metadata=AuditMetadata(
            project="Lot2Demo",
            project_slug="lot2-demo",
            repository=str(repo),
            audit_date=date(2026, 12, 20),
            referential="Standard",
            referential_version="1.2",
        ),
        summary={
            "overall_maturity": comp.overall_maturity,
            "compliance_stats": comp.compliance_stats,
            "findings_by_severity": comp.findings_by_severity,
            "not_verifiable_rate": comp.not_verifiable_rate,
        },
        inventory=InventorySection(languages=[{"name": "Java"}]),
        compliance_matrix=matrix,
        findings=[f1],
        risks=[
            RiskItem(risk_id="R-LOW", description="Risque faible", likelihood=Severity.LOW, impact=Severity.LOW, level=Severity.LOW),
            RiskItem(risk_id="R-CRIT", description="Risque critique", likelihood=Severity.HIGH, impact=Severity.CRITICAL, level=Severity.CRITICAL),
        ],
        remediation_plan=[
            RemediationAction(
                action_id="ACT-001",
                priority=Priority.P0,
                title="Basculer les secrets vers Vault",
                related_findings=["F-001"],
                effort_estimate=EffortEstimate(min_days=1.0, max_days=2.0),
                acceptance_criteria="Zéro secret en dur.",
                is_quick_win=True,
            )
        ],
    )
    audit_path = out / "audit-results.json"
    audit_path.write_text(json.dumps(results.model_dump(mode="json"), indent=2), encoding="utf-8")

    # DOCX layout invariants
    gen = generate_report(audit_path, out, source_path=repo, formats=("docx", "html"))
    doc = Document(gen["generated_files"]["docx"])
    xml = doc._element.body.xml
    assert "w:cantSplit" in xml
    assert 'w:type="fixed"' in xml
    assert "Calibri" not in xml
    # Revue humaine affichée dans le DOCX, sans [Indice automatique]
    all_text = "\n".join(p.text for p in doc.paragraphs) + "\n" + "\n".join(
        c.text for t in doc.tables for r in t.rows for c in r.cells
    )
    assert "Alice Architecte" in all_text
    assert "[Indice automatique]" not in all_text
    assert all_text.index("R-CRIT") < all_text.index("R-LOW")
    # Légende de figure en italique sur le Run
    fig_paras = [p for p in doc.paragraphs if p.text.startswith("Figure 1 —")]
    assert fig_paras and any(r.italic is True for r in fig_paras[0].runs)

    # HTML print & badge checks
    html_text = Path(gen["generated_files"]["html"]).read_text(encoding="utf-8")
    assert "details { open: true; }" not in html_text
    assert "beforeprint" in html_text
    assert 'aria-modal="true"' in html_text
    assert _badge_class("CONFLICT") == "badge-bad"
    assert _badge_class("OBSERVED") == "badge-ok"

    # CSV injection neutralization & Jira label slug
    csv_results = results.model_copy(
        update={
            "remediation_plan": [
                RemediationAction(
                    action_id="ACT-001",
                    priority=Priority.P0,
                    title="=SUM(A1:A10)",
                    related_findings=["F-001"],
                    effort_estimate=EffortEstimate(min_days=1.0, max_days=2.0),
                    acceptance_criteria="+SUM(1,2)",
                    is_quick_win=True,
                )
            ]
        }
    )
    csv_audit_path = out / "audit-csv.json"
    csv_audit_path.write_text(json.dumps(csv_results.model_dump(mode="json"), indent=2), encoding="utf-8")
    csv_res = export_remediation_issues(csv_audit_path, fmt="csv")
    rows = list(csv.reader(io.StringIO(Path(csv_res["output_path"]).read_text(encoding="utf-8-sig"))))
    assert rows[1][3].startswith("'=")
    assert rows[1][7].startswith("'+")

    jira_res = export_remediation_issues(csv_audit_path, fmt="jira-csv")
    jira_rows = list(csv.reader(io.StringIO(Path(jira_res["output_path"]).read_text(encoding="utf-8-sig"))))
    assert "securite-secrets" in jira_rows[1][3]
    assert "CRITIQUE" in jira_rows[1][5]

    # Review sheet export inclut deterministic & blocking_cat + rejet audit_id erroné
    rev_res = export_human_review_sheet(audit_path)
    assert rev_res["requirements_count"] >= 1
    bad_sheet = out / "wrong-review.yml"
    bad_sheet.write_text("audit_id: AUD-AUTRE\nfindings: []\nrequirements: []\n", encoding="utf-8")
    with pytest.raises(AuditError) as exc:
        apply_human_review_sheet(audit_path, bad_sheet)
    assert exc.value.code == ErrorCode.INVALID_INPUT


def test_dat_html_conflict_badge_ul_wrapper_italics_and_pr_impact_overflow() -> None:
    model = ArchitectureKnowledgeModel(
        generation_metadata=GenerationMetadata(
            generated_at="2026-12-20T18:00:00+00:00",
            git=GitMetadata(branch="main", commit_sha="abcdef1234567890", source_kind="git"),
        ),
        component_id="demo-svc",
        component_name="Demo Service",
    )
    md = (
        "---\ngeneration_metadata: {}\n---\n\n"
        "# DAT — Demo Service\n\n"
        "## 1. Test\n\n"
        "- Point _italique_ avec `CONFLICT` et [lien](https://example.org)\n"
        "- Second point\n"
    )
    html_out = _render_offline_html(model, md)
    assert "<ul><li" in html_out and "</li></ul>" in html_out
    assert "<em>italique</em>" in html_out
    assert '<a href="https://example.org"' in html_out
    assert "Argos Architect Auto-DAT Engine" in html_out
    assert "Branche : main · Commit : abcdef12" in html_out
    assert "'CONFLICT'" in html_out
    assert "Object.values(comps)[0]" not in html_out

    # PR impact markdown : idempotence, verdict, ADR, findings, cap <details>, anti-secret
    impact = {
        "project_name": "Demo",
        "project_slug": "demo",
        "base": "11111111",
        "commit": "22222222",
        "impact_hash": "sha256:0123456789abcdef0123456789abcdef",
        "summary": {
            "changed_files": 1,
            "components_modified": 1,
            "components_impacted": 0,
            "components_possibly_impacted": 0,
            "stale_specs_count": 12,
            "stale_requirements_count": 0,
            "stale_adrs_count": 1,
            "stale_arc42_sections_count": 0,
            "unresolved_calls": 0,
            "has_audit_regression": False,
        },
        "components": [],
        "stale_specs": [{"id": f"RG-{i:03d}", "title": f"Rule {i}", "reasons": ["source"]} for i in range(1, 13)],
        "stale_requirements": [],
        "stale_adrs": [{"id": "ADR-001", "title": "Use PG", "reasons": ["comp"]}],
        "impacted_findings": [{"id": "F-001", "title": "Finding 1", "reasons": ["source"]}],
        "stale_arc42_sections": [],
        "coverage": {"resolved_ratio": 1.0, "reasons": []},
    }
    pr_md = render_pr_impact_markdown(impact)
    assert pr_md.startswith("<!-- myarchitec-pr-impact -->")
    assert "RÉVISION DOCUMENTAIRE REQUISE" in pr_md
    assert "ADR-001" in pr_md
    assert "F-001" in pr_md
    assert "<details><summary>Voir les 2 autre(s) élément(s)</summary>" in pr_md

    # Anti-secret bloquant sur pr-impact.md
    impact["stale_adrs"][0]["title"] = "AKIAIOSFODNN7EXAMPLE"
    with pytest.raises(AuditError) as exc:
        render_pr_impact_markdown(impact)
    assert exc.value.code == ErrorCode.SECRET_EXPOSURE_BLOCKED
