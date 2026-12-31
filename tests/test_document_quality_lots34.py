"""Tests de non-régression pour les Lots 3 (P1/P2) et 4 (P2) de l'audit qualité documentaire."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path

from docx import Document
import yaml

from myarchitec.common.labels import compute_maturity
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
    InfoLevel,
    InventorySection,
    Priority,
    RemediationAction,
    RiskItem,
    Severity,
)
from myarchitec.dat.c4_builder import build_c4_diagrams, render_c4_svg
from myarchitec.dat.generator import generate_dat
from myarchitec.report_mcp.compare import compare_audit_results
from myarchitec.report_mcp.dossier import build_project_dossier
from myarchitec.report_mcp.html_dashboard import build_specs_html_dashboard
from myarchitec.report_mcp.report_generator import generate_report
from myarchitec.report_mcp.spec_figures import _parse_node_token, _security_posture, render_mermaid_figures
from myarchitec.report_mcp.spec_exporters import export_backstage_techdocs, export_madr_files, export_spec_artifacts
from myarchitec.report_mcp.spec_renderer import validate_and_render_spec_bundle


def test_dat_arc42_12_sections_real_adr_decision_and_madr_v3(tmp_path: Path) -> None:
    repo = tmp_path / "svc-repo"
    (repo / "src").mkdir(parents=True)
    (repo / "docs" / "adr").mkdir(parents=True)
    (repo / "src" / "Main.java").write_text("public class Main {}\n", encoding="utf-8")
    (repo / "docs" / "adr" / "001-postgres.md").write_text(
        "# Utiliser PostgreSQL 16\n\n## Décision\n\nNous retenons PostgreSQL 16 pour la cohérence ACID.\n",
        encoding="utf-8",
    )

    dat_out = tmp_path / "dat"
    res = generate_dat(repo, dat_out, formats=("md", "html", "json", "madr"))
    assert res["completeness"]["total_sections"] == 12
    md_text = Path(res["generated_files"]["md"]).read_text(encoding="utf-8")
    assert "## 12. Glossaire" in md_text
    assert "## Annexe A — Qualité et traçabilité de la génération" in md_text
    assert "## 13. Glossaire" not in md_text
    assert "sensitive_variables_detected=" not in md_text
    assert "Nous retenons PostgreSQL 16 pour la cohérence ACID." in md_text

    # MADR v3 généré dans dat/adr/
    madr_files = res["generated_files"]["madr_files"]
    assert len(madr_files) == 1
    madr_md = Path(madr_files[0]).read_text(encoding="utf-8")
    assert madr_md.startswith("---\nstatus: accepted\n")
    assert "## Contexte et problème" in madr_md
    assert "## Options envisagées" in madr_md
    assert "## Décision retenue" in madr_md
    assert "## Traçabilité Argos Architect" in madr_md


def test_madr_export_wiring_and_techdocs_mermaid_and_assets(tmp_path: Path) -> None:
    out = tmp_path / "specs"
    (out / "work").mkdir(parents=True)
    (out / "figures").mkdir(parents=True)
    (out / "figures" / "demo.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (out / "01-project-overview.md").write_text("# 01 — Projet\n", encoding="utf-8")
    (out / "work" / "topology.json").write_text(json.dumps({"topology": "single_repo_local", "applications": [{"name": "app"}]}), encoding="utf-8")
    (out / "work" / "spec-surfaces.json").write_text(json.dumps({"surfaces": {"endpoints": []}}), encoding="utf-8")
    (out / "dat-knowledge.json").write_text(
        json.dumps({"adrs_validated": [{"adr_id": "ADR-001", "title": "Kafka", "status": "VALIDATED", "decision": "Utiliser Kafka"}]}),
        encoding="utf-8",
    )

    exp = export_spec_artifacts(out, formats=("calm", "madr", "techdocs"), project_name="DemoApp")
    assert exp["artifacts"]["madr"]["count"] == 1
    td = exp["artifacts"]["techdocs"]
    assert td["assets_count"] == 1
    assert (out / "techdocs" / "docs" / "assets" / "demo.png").is_file()
    mkdocs_cfg = yaml.safe_load(Path(td["mkdocs_path"]).read_text(encoding="utf-8"))
    assert any("pymdownx.superfences" in ext for ext in mkdocs_cfg.get("markdown_extensions", []))
    idx_md = (out / "techdocs" / "docs" / "index.md").read_text(encoding="utf-8")
    assert "calm.json" in idx_md

    # Direct export_madr_files & export_backstage_techdocs sanity
    madr_direct = export_madr_files([{"adr_id": "ADR-002", "title": "REST", "decision": "OpenAPI"}], tmp_path / "madr2")
    assert madr_direct["count"] == 1
    td_direct = export_backstage_techdocs(out, tmp_path / "td2", project_name="DemoApp")
    assert td_direct["assets_count"] == 1


def test_dossier_6_stage_order_ns_score_and_audit_parity(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "App.java").write_text("public class App {}\n", encoding="utf-8")
    out = tmp_path / "dossier-out"
    specs = out / "specs"
    dat_dir = out / "dat"
    out.mkdir()
    dat_dir.mkdir()
    (dat_dir / "dat.md").write_text("# DAT\n", encoding="utf-8")
    (dat_dir / "dat.html").write_text("<html></html>", encoding="utf-8")

    # Specs with cross-nav, volumetry, GWT & decision tables
    spec_data = {
        "project_name": "ParityApp",
        "topology": "plain_directory",
        "repository": str(repo),
        "branch": "main",
        "commit": "abcdef1234567890abcdef1234567890",
        "functional_domains": [{"id": "FEAT-001", "domain": "Core", "name": "Gestion", "summary": "S", "evidence": "`App.java:1`"}],
        "use_cases": [{"id": "UC-001", "title": "Exécuter", "info_level": "fact", "evidence": ["`App.java:1`"], "main_flow": "OK"}],
        "business_rules": [{"id": "RG-001", "rule": "Seuil", "values": "10", "info_level": "fact", "evidence": "`App.java:1`"}],
        "gwt_scenarios": [{"id": "SCN-001", "title": "Nominal", "given": "A", "when": "B", "then": "C", "evidence": "`App.java:1`"}],
        "decision_tables": [{"id": "DT-001", "rule_symbol": "MAX", "condition": "x > 10", "threshold_or_values": "10", "evidence": "`App.java:1`"}],
    }
    res_sp = validate_and_render_spec_bundle(specs, source_path=repo, spec_data=spec_data, generate_docx=True)
    assert res_sp["valid"] is True
    doc01 = (specs / "01-project-overview.md").read_text(encoding="utf-8")
    doc02 = (specs / "02-functional-specifications.md").read_text(encoding="utf-8")
    assert "[02 Spécifications fonctionnelles](02-functional-specifications.md)" in doc01
    assert "**Volumétrie** :" in doc01
    assert "`abcdef12`" in doc01
    assert "Scénarios Given / When / Then candidats" in doc02
    assert "Tables de décision candidates" in doc02

    # specs-dashboard.html a l'onglet Vue d'ensemble (01)
    sp_html = build_specs_html_dashboard(specs).read_text(encoding="utf-8")
    assert 'id="tabOverview"' in sp_html
    assert "Vue d'ensemble (01)" in sp_html

    # Audit with low coverage (N/S) + critical finding + executive & full & MD
    f1 = Finding(
        finding_id="F-001",
        title="Faille critique",
        domain="CustomAxis",
        severity=Severity.CRITICAL,
        confidence=Confidence.HIGH,
        status=FindingStatus.NON_COMPLIANT,
        related_requirements=["STD-019"],
        info_level=InfoLevel.FACT,
        observation="Obs.",
        proofs=[FindingProof(path="App.java", start_line=1, end_line=1, excerpt="public class App {}")],
        impact="Imp.",
        recommendation="Corriger la faille.",
        priority=Priority.P0,
        acceptance_criteria="Corrigé.",
    )
    matrix = [
        ComplianceEntry(
            req_id="STD-019",
            domain="CustomAxis",
            requirement="Aucun secret en dur",
            status=ComplianceStatus.NON_COMPLIANT,
            severity=Severity.CRITICAL,
            confidence=Confidence.HIGH,
            justification="KO",
            finding_ids=["F-001"],
            tags=["security"],
            gate="blocking_cat",
        ),
        *[
            ComplianceEntry(
                req_id=f"STD-0{i}",
                domain="Other",
                requirement=f"Req {i}",
                status=ComplianceStatus.NOT_VERIFIABLE,
                severity=Severity.LOW,
                confidence=Confidence.LOW,
                justification="NV",
            )
            for i in range(20, 25)
        ],
    ]
    comp = compute_maturity(matrix, [f1])
    audit = AuditResults(
        audit_id="AUD-P3",
        metadata=AuditMetadata(
            project="ParityApp",
            project_slug="parity-app",
            repository=str(repo),
            commit="abcdef12",
            audit_date=date(2026, 12, 20),
            referential="Standard",
            referential_version="1.2",
            limitations=["Analyse statique uniquement."],
        ),
        summary={
            "overall_maturity": comp.overall_maturity,
            "compliance_stats": comp.compliance_stats,
            "findings_by_severity": comp.findings_by_severity,
            "not_verifiable_rate": comp.not_verifiable_rate,
        },
        inventory=InventorySection(
            languages=[{"name": "Java", "version": "21"}],
            dependencies=[{"name": "spring-boot", "version": "3.4"}],
        ),
        compliance_matrix=matrix,
        findings=[f1],
        risks=[RiskItem(risk_id="R-001", description="Risque sécurité", likelihood=Severity.HIGH, impact=Severity.CRITICAL, level=Severity.CRITICAL)],
        remediation_plan=[
            RemediationAction(
                action_id="ACT-001",
                priority=Priority.P0,
                title="Corriger",
                related_findings=["F-001"],
                dependencies=["ACT-000"],
                effort_estimate=EffortEstimate(min_days=1.0, max_days=2.0),
                acceptance_criteria="OK",
                is_quick_win=True,
            )
        ],
    )
    audit_path = out / "audit-results.json"
    audit_path.write_text(json.dumps(audit.model_dump(mode="json"), indent=2), encoding="utf-8")

    # Dossier consolidé : Specs -> DAT -> Audit -> AKM v2 + score N/S
    dos = build_project_dossier(out, specs_dir=specs, audit_results_path=audit_path, strict_cross_validation=False)
    idx_md = Path(dos["index_path"]).read_text(encoding="utf-8")
    assert "`N/S`" in idx_md
    assert idx_md.index("## 1. Spécifications") < idx_md.index("## 2. Dossier d'Architecture Technique")
    assert idx_md.index("## 2. Dossier d'Architecture Technique") < idx_md.index("## 3. Livrables Audit")
    assert "dat/dat.html" in idx_md
    assert "\\" not in idx_md

    # Markdown overview FR complet
    md_ov = (out / "architecture-overview.md").read_text(encoding="utf-8")
    assert "# Synthèse d'audit d'architecture — ParityApp" in md_ov
    assert "Verdict CAT" in md_ov
    assert "## Constats Critiques & Élevés" in md_ov

    # Executive DOCX : périmètre/limites + H2 2.1 + effort
    exec_res = generate_report(audit_path, out, source_path=repo, formats=("docx",), audience="executive")
    assert exec_res["checks"]["docx"]["total_sections"] == 5
    exec_doc = Document(exec_res["generated_files"]["docx"])
    exec_txt = "\n".join(p.text for p in exec_doc.paragraphs)
    assert "Périmètre & réserves méthodologiques" in exec_txt
    assert "2.1 Porte Go/No-Go CAT" in exec_txt

    # Full DOCX avec baseline : évolution + §3 versions/dépendances + §6 par tag + Annexe D sans Phase 8
    full_res = generate_report(
        audit_path, out, source_path=repo, formats=("docx",), baseline_results_path=audit_path, audience="full"
    )
    assert full_res["checks"]["docx"]["total_sections"] == 13
    full_doc = Document(full_res["generated_files"]["docx"])
    full_txt = "\n".join(p.text for p in full_doc.paragraphs) + "\n" + "\n".join(
        c.text for t in full_doc.tables for r in t.rows for c in r.cells
    )
    assert "Évolution par rapport à l'audit de référence" in full_txt
    assert "Java (21)" in full_txt
    assert "spring-boot (3.4)" in full_txt
    assert "F-001" in full_txt
    assert "Phase 8" not in full_txt
    assert "ACT-000" in full_txt


def test_c4_svg_unique_markers_semantic_columns_and_spec_charts_and_compare(tmp_path: Path) -> None:
    diagrams = build_c4_diagrams(
        component_id="orders",
        component_name="Orders",
        system_name="Commerce",
        identity_declared=True,
        containers=[
            {"name": "orders-api", "technology": "Spring", "status": "DECLARED"},
            {"name": "orders-worker", "technology": "Spring", "status": "OBSERVED", "datastores": ["PostgreSQL"]},
        ],
        datastores=["PostgreSQL"],
        brokers=["Apache Kafka"],
        external_systems=[("Stripe", "HTTPS", "DECLARED")],
        identity_provider=("Entra ID", "DECLARED"),
        modules_for_components=["api", "domain", "infra", "events", "batch", "security"],
    )
    svgs = {d.level: render_c4_svg(d) for d in diagrams}
    # Plusieurs schémas dans la même page : aucun identifiant ne peut se répéter.
    assert not any(' id="' in s for s in svgs.values())
    assert "<path " in svgs["context"]  # courbe Bézier pour relation intra-colonne actor -> gateway
    assert "<title>" in svgs["context"]
    # Conteneur 2 (orders-worker) est bien relié à PostgreSQL/Kafka (plus orphelin)
    cnt = next(d for d in diagrams if d.level == "container")
    worker_id = next(e.id for e in cnt.elements if e.name == "orders-worker")
    assert any(r.source_id == worker_id for r in cnt.relations)
    # Rien ne dit que orders-api utilise la base : aucun lien n'est inventé.
    api_id = next(e.id for e in cnt.elements if e.name == "orders-api")
    assert not any(r.source_id == api_id and r.label == "Lit / Écrit" for r in cnt.relations)

    # spec_charts : syntaxe [[...]] brokers + posture sécurité + state diagram > 4 états
    nid, lbl = _parse_node_token('br_kafka[["Apache Kafka"]]')
    assert nid == "br_kafka" and lbl == "Apache Kafka"
    assert _security_posture("Anonyme / permitAll")[0] == "Sans auth native"
    assert _security_posture("@PreAuthorize('hasRole(ADMIN)')")[0] == "Auth / Garde-fou fort"
    st_png = tmp_path / "states6.png"
    figures = render_mermaid_figures(
        "stateDiagram-v2\n  [*] --> NEW\n  NEW --> PAID\n  PAID --> PACKED\n  PACKED --> SHIPPED\n  SHIPPED --> DELIVERED\n  DELIVERED --> CLOSED\n",
        st_png,
    )
    assert figures and all(f.path.is_file() for f in figures)

    # compare.py : normalisation titre [Indice automatique] + severity_changed + coverage comparability
    def _mk(audit_id: str, title: str, sev: Severity, nv_count: int) -> Path:
        f = Finding(
            finding_id="F-1",
            title=title,
            domain="Sécurité",
            severity=sev,
            confidence=Confidence.HIGH,
            status=FindingStatus.NON_COMPLIANT,
            related_requirements=["STD-019"],
            info_level=InfoLevel.FACT,
            observation="O",
            proofs=[FindingProof(path="A.java", start_line=1, end_line=1, excerpt="x")],
            impact="I",
            recommendation="R",
            priority=Priority.P0,
            acceptance_criteria="C",
        )
        mat = [
            ComplianceEntry(
                req_id="STD-019", domain="Sécurité", requirement="R", status=ComplianceStatus.NON_COMPLIANT,
                severity=sev, confidence=Confidence.HIGH, justification="J", finding_ids=["F-1"],
            ),
            *[
                ComplianceEntry(
                    req_id=f"STD-{i}", domain="D", requirement="R", status=ComplianceStatus.NOT_VERIFIABLE,
                    severity=Severity.LOW, confidence=Confidence.LOW, justification="NV",
                )
                for i in range(nv_count)
            ],
        ]
        c = compute_maturity(mat, [f])
        ar = AuditResults(
            audit_id=audit_id,
            metadata=AuditMetadata(
                project="P", project_slug="p", repository="r", audit_date=date(2026, 12, 20),
                referential="Standard", referential_version="1.2",
            ),
            summary={
                "overall_maturity": c.overall_maturity,
                "compliance_stats": c.compliance_stats,
                "findings_by_severity": c.findings_by_severity,
                "not_verifiable_rate": c.not_verifiable_rate,
            },
            compliance_matrix=mat,
            findings=[f],
        )
        p = tmp_path / f"{audit_id}.json"
        p.write_text(json.dumps(ar.model_dump(mode="json")), encoding="utf-8")
        return p

    p1 = _mk("A1", "[Indice automatique] Secret en dur", Severity.HIGH, nv_count=4)
    p2 = _mk("A2", "Secret en dur", Severity.CRITICAL, nv_count=0)
    diff = compare_audit_results(p1, p2)
    assert len(diff["findings_diff"]["persisting"]) == 1
    assert diff["findings_diff"]["persisting"][0]["severity_changed"] is True
    assert any("Significativité de couverture" in w for w in diff["comparability_warnings"])
