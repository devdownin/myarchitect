"""Tests d'homogénéité (Lots C1 + C2 + C3) : thème visuel, schéma, portail HTML, setup & dossier."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import warnings

from docx import Document
import jsonschema

from myarchitec.cli import main as cli_main, run_setup
from myarchitec.common import AuditResults, Finding, SourceDescriptor, SourceKind, SpecTraceability
from myarchitec.common.export_schemas import default_schemas_dir, export_all
from myarchitec.common.labels import compute_maturity
from myarchitec.common.models import (
    AuditMetadata,
    ComplianceEntry,
    ComplianceStatus,
    Confidence,
    EffortEstimate,
    FindingProof,
    FindingStatus,
    InfoLevel,
    Priority,
    RemediationAction,
    Severity,
)
from myarchitec.common.redaction import contains_unredacted_secret
from myarchitec.common.visual_theme import CHART_DPI, PRIMARY
from myarchitec.repo_mcp.architecture import _derive_project_label, build_architecture_map
from myarchitec.report_mcp.charts import render_remediation_roadmap
from myarchitec.report_mcp.dossier import build_project_dossier
from myarchitec.report_mcp.html_dashboard import build_html_dashboard, build_specs_html_dashboard
from myarchitec.report_mcp.spec_renderer import validate_and_render_spec_bundle


def test_visual_theme_and_zero_star_glyph_warning(tmp_path: Path) -> None:
    assert CHART_DPI == 240
    assert PRIMARY == "#1B365D"

    f = Finding(
        finding_id="F-001",
        title="Test finding",
        domain="Modularité",
        severity=Severity.MEDIUM,
        confidence=Confidence.HIGH,
        status=FindingStatus.NON_COMPLIANT,
        related_requirements=["STD-001"],
        impacted_features=["FEAT-001"],
        info_level=InfoLevel.FACT,
        observation="Obs",
        proofs=[FindingProof(path="README.md", start_line=1, end_line=1, excerpt="x")],
        impact="Imp",
        recommendation="Rec",
        priority=Priority.P1,
        acceptance_criteria="OK",
    )
    matrix = [
        ComplianceEntry(
            req_id="STD-001",
            domain="Modularité",
            requirement="Cycles",
            status=ComplianceStatus.NON_COMPLIANT,
            severity=Severity.HIGH,
            confidence=Confidence.HIGH,
            justification="Cycle",
            finding_ids=["F-001"],
        )
    ]
    comp = compute_maturity(matrix, [f])
    results = AuditResults(
        audit_id="AUD-TEST-001",
        metadata=AuditMetadata(
            project="Demo",
            project_slug="demo",
            repository="org/demo",
            audit_date=date(2026, 12, 7),
            referential="Standard",
            referential_version="1.1",
        ),
        summary={
            "overall_maturity": comp.overall_maturity,
            "compliance_stats": comp.compliance_stats,
            "findings_by_severity": comp.findings_by_severity,
            "not_verifiable_rate": comp.not_verifiable_rate,
        },
        compliance_matrix=matrix,
        findings=[f],
        remediation_plan=[
            RemediationAction(
                action_id="ACT-001",
                priority=Priority.P1,
                title="Action rapide",
                related_findings=["F-001"],
                effort_estimate=EffortEstimate(min_days=0.5, max_days=1.0),
                acceptance_criteria="OK",
                is_quick_win=True,
            )
        ],
    )

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        out_png = render_remediation_roadmap(results, tmp_path / "roadmap.png")
    assert out_png is not None and out_png.is_file()
    glyph_warnings = [w for w in caught if "Glyph 9733" in str(w.message)]
    assert glyph_warnings == []


def test_derive_project_label_never_exposes_temp_audit_dir() -> None:
    remote_desc = SourceDescriptor(
        kind=SourceKind.GIT_REMOTE,
        location="https://github.com/devdownin/Kafkaexplorer.git",
        resolved_root="/tmp/myarchitec-xyz/kafkaexplorer-audit-src",
        commit="abcdef1",
    )
    assert _derive_project_label(remote_desc, {"modules": []}) == "Kafkaexplorer"

    temp_local_desc = SourceDescriptor(
        kind=SourceKind.LOCAL_DIR,
        location="C:/repos/orders-platform",
        resolved_root="C:/Temp/orders-audit-src",
        directory_sha256="1234",
    )
    assert _derive_project_label(temp_local_desc, {"modules": []}) == "orders-platform"


def test_spec_traceability_schema_and_unified_dossier_and_html(tmp_path: Path, capsys) -> None:
    assert export_all(check=True) == []

    repo = tmp_path / "orders-repo"
    (repo / "src").mkdir(parents=True)
    (repo / "pom.xml").write_text("<project><artifactId>orders</artifactId></project>\n", encoding="utf-8")
    (repo / "src" / "App.java").write_text("public class App { int x = 1; }\n", encoding="utf-8")

    out_dir = tmp_path / "dossier-out"
    out_dir.mkdir()

    # Audit results simulé avec project_slug="orders-slug"
    f1 = Finding(
        finding_id="F-001",
        title="Contrôle manquant",
        domain="Sécurité",
        severity=Severity.HIGH,
        confidence=Confidence.HIGH,
        status=FindingStatus.NON_COMPLIANT,
        related_requirements=["STD-019"],
        impacted_features=["FEAT-001"],
        info_level=InfoLevel.FACT,
        observation="Obs <script>alert(1)</script>",
        proofs=[FindingProof(path="src/App.java", start_line=1, end_line=1, excerpt="int x = 1;")],
        impact="Impact",
        recommendation="Corriger",
        priority=Priority.P1,
        acceptance_criteria="OK",
    )
    matrix = [
        ComplianceEntry(
            req_id="STD-019",
            domain="Sécurité",
            requirement="Auth",
            status=ComplianceStatus.NON_COMPLIANT,
            severity=Severity.HIGH,
            confidence=Confidence.HIGH,
            justification="Non protégé.",
            finding_ids=["F-001"],
        )
    ]
    comp = compute_maturity(matrix, [f1])
    results = AuditResults(
        audit_id="AUD-DOS-001",
        metadata=AuditMetadata(
            project="Orders Platform",
            project_slug="orders-slug",
            repository=str(repo),
            commit="deadbeef",
            audit_date=date(2026, 12, 7),
            referential="Standard",
            referential_version="1.1",
        ),
        summary={
            "overall_maturity": comp.overall_maturity,
            "compliance_stats": comp.compliance_stats,
            "findings_by_severity": comp.findings_by_severity,
            "not_verifiable_rate": comp.not_verifiable_rate,
            "strengths": ["Code simple"],
        },
        compliance_matrix=matrix,
        findings=[f1],
    )
    audit_json = out_dir / "audit-results.json"
    audit_json.write_text(json.dumps(results.model_dump(mode="json"), indent=2, ensure_ascii=False), encoding="utf-8")
    build_architecture_map(repo, output_dir=out_dir, render_png=True)

    # Specs dans out_dir / "specs"
    specs_dir = out_dir / "specs"
    spec_res = validate_and_render_spec_bundle(
        output_dir=specs_dir,
        source_path=repo,
        audit_results_path=audit_json,
        verify_references=True,
        generate_docx=True,
        spec_data={
            "project_name": "Orders Custom Display Name",
            "topology": "plain_directory",
            "repository": str(repo),
            "branch": "N/A",
            "commit": "deadbeef",
            "purpose": "Service de démonstration.",
            "actors": [{"name": "Client", "role": "Appelant", "auth": "OAuth", "evidence": "`src/App.java:1`"}],
            "applications": [{"id": "APP-01", "name": "orders", "role": "API", "stack": "Java", "path": "."}],
            "functional_domains": [
                {"id": "FEAT-001", "domain": "Commandes", "name": "Création", "summary": "Créer", "evidence": "`src/App.java:1`"}
            ],
            "use_cases": [
                {
                    "id": "UC-001",
                    "title": "Créer",
                    "info_level": "fact",
                    "evidence": ["`src/App.java:1`"],
                    "actor": "Client",
                    "trigger": "POST",
                    "preconditions": "-",
                    "main_flow": "1. OK",
                    "error_flows": "400",
                    "postconditions": "200",
                }
            ],
            "business_rules": [{"id": "RG-001", "rule": "x = 1", "values": "1", "info_level": "fact", "evidence": "`src/App.java:1`"}],
            "interfaces": [{"kind": "REST", "name": "/api/orders", "contract": "JSON", "auth": "OAuth", "evidence": "`src/App.java:1`"}],
            "data_models": [{"store": "PG", "name": "orders", "role": "Table", "retention": "1y", "evidence": "`src/App.java:1`"}],
        },
    )
    assert spec_res["valid"] is True
    assert not (specs_dir / "evidence").exists(), "Pas de dossier specs/evidence vide"

    # Vérifier le JSON Schema de spec-traceability.json
    trace_payload = json.loads((specs_dir / "spec-traceability.json").read_text(encoding="utf-8"))
    SpecTraceability.model_validate(trace_payload)
    schema = json.loads((default_schemas_dir() / "spec-traceability.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(instance=trace_payload, schema=schema)

    # Consolidation complète via CLI `myarchitec dossier`
    rc = cli_main(["dossier", str(out_dir), "--json"])
    assert rc == 0
    dos_out = json.loads(capsys.readouterr().out)
    assert dos_out["project_slug"] == "orders-slug"
    assert dos_out["coherence"]["commit_match"] is True
    assert Path(dos_out["index_path"]).is_file()

    # Les 2 DOCX doivent partager le slug `orders-slug` et avoir des sections compactes
    audit_docx = Path(dos_out["audit"]["generated_files"]["docx"])
    spec_docx = Path(dos_out["specs"]["docx_path"])
    assert "orders-slug" in audit_docx.name
    assert "orders-slug" in spec_docx.name
    assert dos_out["specs"]["total_sections"] <= 10
    assert len(Document(str(spec_docx)).inline_shapes) >= 5

    # Portail HTML unifié (onglets Audit + Specs) & specs-dashboard.html autonome
    portal_html = Path(dos_out["audit"]["generated_files"]["html"]).read_text(encoding="utf-8")
    assert "Spécifications fonctionnelles" in portal_html
    assert "FEAT-001" in portal_html
    assert "UC-001" in portal_html
    assert "<script>alert(1)</script>" not in portal_html
    assert "https://cdn" not in portal_html
    assert contains_unredacted_secret(portal_html) == []

    standalone_spec_html = Path(dos_out["specs"]["html_path"]).read_text(encoding="utf-8")
    assert "FEAT-001" in standalone_spec_html
    assert contains_unredacted_secret(standalone_spec_html) == []


def test_setup_installs_all_skills_when_requested(tmp_path: Path) -> None:
    proj = tmp_path / "client-proj"
    proj.mkdir()
    res = run_setup(client="claude", target_dir=proj, skills="all")
    assert res["skill_action"] == "copied"
    assert "software-architecture-audit" in res["installed_skills"]
    assert "software-specification-discovery" in res["installed_skills"]
    assert "spec-java-spring" in res["installed_skills"]
    assert (proj / ".claude" / "skills" / "software-specification-discovery" / "SKILL.md").is_file()
