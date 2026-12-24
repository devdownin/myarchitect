"""Tests de la restitution graphique (#1, #2, #3, #4) : charts PNG, diagrammes natifs, DOCX enrichi et HTML offline."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path

from docx import Document
from docx.enum.section import WD_ORIENT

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
from myarchitec.common.redaction import contains_unredacted_secret
from myarchitec.repo_mcp.architecture import build_architecture_map
from myarchitec.report_mcp.charts import generate_all_charts
from myarchitec.report_mcp.report_generator import generate_report


def _build_rich_repo_and_results(tmp_path: Path) -> tuple[Path, Path, Path]:
    repo = tmp_path / "visual-repo"
    (repo / "mod-api" / "src" / "main" / "java" / "com" / "acme" / "api").mkdir(parents=True)
    (repo / "mod-core" / "src" / "main" / "java" / "com" / "acme" / "core").mkdir(parents=True)
    (repo / "pom.xml").write_text(
        "<project><artifactId>parent</artifactId><modules><module>mod-api</module><module>mod-core</module></modules></project>",
        encoding="utf-8",
    )
    (repo / "mod-core" / "pom.xml").write_text(
        "<project><artifactId>mod-core</artifactId><dependencies><dependency><groupId>org.postgresql</groupId><artifactId>postgresql</artifactId></dependency></dependencies></project>",
        encoding="utf-8",
    )
    (repo / "mod-api" / "pom.xml").write_text(
        "<project><artifactId>mod-api</artifactId><dependencies><dependency><groupId>com.acme</groupId><artifactId>mod-core</artifactId></dependency><dependency><groupId>org.springframework.kafka</groupId><artifactId>spring-kafka</artifactId></dependency></dependencies></project>",
        encoding="utf-8",
    )
    # Cycle de packages + payload XSS test dans un titre/observation pour tester l'échappement HTML
    (repo / "mod-core" / "src" / "main" / "java" / "com" / "acme" / "core" / "CoreService.java").write_text(
        "package com.acme.core;\nimport com.acme.api.ApiCtrl;\npublic class CoreService {}\n",
        encoding="utf-8",
    )
    (repo / "mod-api" / "src" / "main" / "java" / "com" / "acme" / "api" / "ApiCtrl.java").write_text(
        "package com.acme.api;\nimport com.acme.core.CoreService;\nimport org.springframework.web.bind.annotation.*;\n@RestController\npublic class ApiCtrl {\n    @GetMapping(\"/ping\") public String ping() { return \"ok\"; }\n}\n",
        encoding="utf-8",
    )

    out = tmp_path / "audit-output"
    out.mkdir()

    f1 = Finding(
        finding_id="F-001",
        title="Cycle entre packages <script>alert(1)</script>",
        domain="Modularité & couplage",
        severity=Severity.HIGH,
        confidence=Confidence.HIGH,
        status=FindingStatus.NON_COMPLIANT,
        related_requirements=["STD-001"],
        info_level=InfoLevel.FACT,
        observation="Dépendance circulaire détectée entre com.acme.api et com.acme.core.",
        proofs=[
            FindingProof(
                path="mod-api/src/main/java/com/acme/api/ApiCtrl.java",
                start_line=2,
                end_line=2,
                excerpt="import com.acme.core.CoreService;",
            )
        ],
        impact="Couplage fort empêchant le découplage modulaire.",
        recommendation="Extraire une interface dans le domaine.",
        priority=Priority.P1,
        acceptance_criteria="Tarjan retourne 0 cycle.",
    )
    matrix = [
        ComplianceEntry(
            req_id="STD-001",
            domain="Modularité & couplage",
            requirement="Absence de cycles",
            status=ComplianceStatus.NON_COMPLIANT,
            severity=Severity.HIGH,
            confidence=Confidence.HIGH,
            justification="Cycle entre api et core.",
            finding_ids=["F-001"],
        ),
        ComplianceEntry(
            req_id="STD-004",
            domain="Conception & SOLID",
            requirement="Séparation des couches",
            status=ComplianceStatus.COMPLIANT,
            severity=Severity.MEDIUM,
            confidence=Confidence.HIGH,
            justification="Couches identifiées.",
        ),
        ComplianceEntry(
            req_id="STD-010",
            domain="Données & transactions",
            requirement="Migrations versionnées",
            status=ComplianceStatus.PARTIALLY_COMPLIANT,
            severity=Severity.HIGH,
            confidence=Confidence.MEDIUM,
            justification="Flyway partiel.",
            finding_ids=["F-001"],
        ),
        ComplianceEntry(
            req_id="STD-019",
            domain="Sécurité & secrets",
            requirement="Aucun secret en dur",
            status=ComplianceStatus.COMPLIANT,
            severity=Severity.CRITICAL,
            confidence=Confidence.HIGH,
            justification="Aucun secret détecté.",
        ),
        ComplianceEntry(
            req_id="STD-025",
            domain="Tests & qualité",
            requirement="Tests unitaires métier",
            status=ComplianceStatus.NOT_VERIFIABLE,
            severity=Severity.MEDIUM,
            confidence=Confidence.LOW,
            justification="Couverture non mesurée.",
        ),
    ]
    comp = compute_maturity(matrix, [f1])
    results = AuditResults(
        audit_id="AUD-VIS-001",
        metadata=AuditMetadata(
            project="Visual Demo",
            project_slug="visual-demo",
            repository=str(repo),
            branch="main",
            commit="abc1234",
            audit_date=date(2026, 12, 6),
            referential="Standard",
            referential_version="1.1",
            limitations=["Tests dynamiques non exécutés."],
        ),
        summary={
            "overall_maturity": comp.overall_maturity,
            "compliance_stats": comp.compliance_stats,
            "findings_by_severity": comp.findings_by_severity,
            "not_verifiable_rate": comp.not_verifiable_rate,
            "strengths": ["Aucun secret exposé en clair"],
        },
        inventory=InventorySection(
            languages=[{"name": "Java"}],
            frameworks=[{"name": "Spring Boot"}],
            datastores=[{"name": "PostgreSQL"}],
            brokers=[{"name": "Kafka"}],
        ),
        compliance_matrix=matrix,
        findings=[f1],
        risks=[
            RiskItem(
                risk_id="R-001",
                description="Évolution bloquée par couplage circulaire",
                likelihood=Severity.HIGH,
                impact=Severity.HIGH,
                level=Severity.HIGH,
                related_findings=["F-001"],
            )
        ],
        remediation_plan=[
            RemediationAction(
                action_id="ACT-001",
                priority=Priority.P1,
                title="Rompre le cycle api <-> core",
                related_findings=["F-001"],
                effort_estimate=EffortEstimate(min_days=1.0, max_days=2.0),
                acceptance_criteria="ArchUnit cycle check passe.",
                is_quick_win=True,
            )
        ],
    )
    results_path = out / "audit-results.json"
    results_path.write_text(
        json.dumps(results.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return repo, out, results_path


def test_native_diagram_png_rendering_and_charts_generation(tmp_path: Path, monkeypatch) -> None:
    repo, out, results_path = _build_rich_repo_and_results(tmp_path)

    # Forcer l'absence de mmdc pour vérifier le moteur natif Python matplotlib
    monkeypatch.setattr("myarchitec.repo_mcp.architecture.shutil.which", lambda _: None)
    arch = build_architecture_map(repo, output_dir=out, render_png=True)
    assert arch["artifacts"]["renderer"] == "native_matplotlib"
    png_names = {Path(p).name for p in arch["artifacts"]["png_files"]}
    assert {"context.png", "containers.png", "dependency-graph.png"} <= png_names
    for png in arch["artifacts"]["png_files"]:
        raw = Path(png).read_bytes()
        assert raw.startswith(b"\x89PNG")

    results = AuditResults.model_validate(json.loads(results_path.read_text(encoding="utf-8")))
    charts = generate_all_charts(results, out, baseline_results=results)
    assert {
        "findings_severity",
        "compliance_by_domain",
        "risk_heatmap",
        "remediation_roadmap",
    } <= set(charts.keys())
    for cpath in charts.values():
        assert cpath.read_bytes().startswith(b"\x89PNG")


def test_enriched_docx_landscape_kpis_and_offline_html_dashboard(tmp_path: Path, monkeypatch) -> None:
    repo, out, results_path = _build_rich_repo_and_results(tmp_path)
    monkeypatch.setattr("myarchitec.repo_mcp.architecture.shutil.which", lambda _: None)
    build_architecture_map(repo, output_dir=out, render_png=True)

    gen = generate_report(
        audit_results_path=results_path,
        output_dir=out,
        source_path=repo,
        formats=("docx", "md", "html"),
        baseline_results_path=results_path,
    )
    assert gen["qa_valid"] is True
    assert gen["checks"]["docx"]["total_sections"] == 13
    assert gen["checks"]["docx"]["landscape_sections"] >= 2
    assert gen["checks"]["docx"]["images_embedded"] >= 7

    doc = Document(gen["generated_files"]["docx"])
    assert any(s.orientation == WD_ORIENT.LANDSCAPE for s in doc.sections)
    # Vérifier le format A4 et les en-têtes sur les sections >= 2
    assert round(doc.sections[0].page_width.cm, 1) == 21.0
    assert round(doc.sections[0].page_height.cm, 1) == 29.7
    for sec in doc.sections[1:]:
        assert sec.different_first_page_header_footer is False

    from docx.oxml.ns import qn

    assert "updateFields" in doc.settings.element.xml
    assert 'w:dirty="true"' in doc._element.body.xml
    toc_links = [
        "".join(hl.itertext())
        for hl in doc._element.body.findall(f".//{qn('w:hyperlink')}")
        if (hl.get(qn("w:anchor")) or "").startswith("_Toc")
    ]
    assert len(toc_links) >= 12
    assert any("1. Synthèse exécutive" in t for t in toc_links)
    assert any("12. Annexes" in t for t in toc_links)
    bm_names = {
        bm.get(qn("w:name"))
        for bm in doc._element.body.findall(f".//{qn('w:bookmarkStart')}")
    }
    assert any((name or "").startswith("_Toc") for name in bm_names)
    assert not any(
        p.text.strip() == "Table des matières" and p.style and p.style.name == "Heading 2"
        for p in doc.paragraphs
    )

    from myarchitec.report_mcp.docx_theme import clean_md_inline, translate_spec_token_fr

    assert clean_md_inline("Surface `/api/**` et [guide](docs/guide.md)") == "Surface /api/** et guide"
    assert clean_md_inline("Hors /api/mcp/** et **important**") == "Hors /api/mcp/** et important"
    assert translate_spec_token_fr("high") == "ÉLEVÉE"
    assert translate_spec_token_fr("fact") == "Fait"

    html_path = Path(gen["generated_files"]["html"])
    assert html_path.is_file()
    html_text = html_path.read_text(encoding="utf-8")
    # Offline strict : aucun script ou CDN externe
    assert "https://cdn" not in html_text
    assert "<script src=" not in html_text
    assert 'id="chartRoadmap"' in html_text and 'data:image/png' not in html_text  # figures en HTML, plus en images
    # Anti-XSS : <script>alert(1)</script> doit être échappé
    assert "<script>alert(1)</script>" not in html_text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_text
    assert contains_unredacted_secret(html_text) == []
