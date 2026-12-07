"""Tests complets de `report_mcp` (référentiel, preuves, QA Phase 8, DOCX et Markdown)."""

from __future__ import annotations

import asyncio
from datetime import date
import json
from pathlib import Path

from docx import Document
import pytest

from myarchitec.common.errors import AuditError, ErrorCode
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
from myarchitec.report_mcp.evidence import get_evidence, record_evidence
from myarchitec.report_mcp.report_generator import generate_report
from myarchitec.report_mcp.requirements import load_requirements_catalog
from myarchitec.report_mcp.server import create_server
from myarchitec.report_mcp.validator import validate_results


def _write_sample_repo(base: Path) -> Path:
    repo = base / "sample-app"
    (repo / "src").mkdir(parents=True)
    # 18 lignes pour tester aussi la troncature > 15 lignes dans le DOCX
    long_body = "\n".join(f"    int line{i} = {i};" for i in range(1, 19))
    (repo / "src" / "OrderService.java").write_text(
        f"public class OrderService {{\n{long_body}\n}}\n",
        encoding="utf-8",
    )
    (repo / "src" / "application.yml").write_text(
        "aws:\n  accessKey: AKIAIOSFODNN7EXAMPLE\n",
        encoding="utf-8",
    )
    return repo


def _build_valid_results(repo: Path, results_path: Path) -> AuditResults:
    long_excerpt = "\n".join(f"    int line{i} = {i};" for i in range(1, 19))
    finding1 = Finding(
        finding_id="F-001",
        title="Méthode trop longue dans OrderService",
        domain="Conception & SOLID",
        severity=Severity.HIGH,
        confidence=Confidence.HIGH,
        status=FindingStatus.NON_COMPLIANT,
        related_requirements=["STD-004"],
        info_level=InfoLevel.FACT,
        observation="OrderService concentre trop de responsabilités.",
        proofs=[
            FindingProof(
                path="src/OrderService.java",
                start_line=2,
                end_line=19,
                symbol="OrderService",
                excerpt=long_excerpt,
                evidence_id="EV-001",
            )
        ],
        impact="Maintenabilité réduite.",
        recommendation="Découper en services applicatifs cohérents.",
        priority=Priority.P1,
        acceptance_criteria="Couverture unitaire et séparation vérifiées.",
    )
    finding2 = Finding(
        finding_id="F-002",
        title="Secret AWS exposé dans application.yml",
        domain="Sécurité & secrets",
        severity=Severity.CRITICAL,
        confidence=Confidence.HIGH,
        status=FindingStatus.NON_COMPLIANT,
        related_requirements=["STD-019"],
        info_level=InfoLevel.FACT,
        observation="Clé d'accès AWS codée en dur.",
        proofs=[
            FindingProof(
                path="src/application.yml",
                start_line=2,
                end_line=2,
                symbol="aws.accessKey",
                excerpt="  accessKey: AKIA****…",
                evidence_id="EV-002",
            )
        ],
        impact="Compromission potentielle des ressources cloud.",
        recommendation="Révoquer la clé et basculer vers un gestionnaire de secrets.",
        priority=Priority.P0,
        acceptance_criteria="Absence de secret détectée par gitleaks.",
    )
    matrix = [
        ComplianceEntry(
            req_id="STD-004",
            domain="Conception & SOLID",
            requirement="Séparation présentation / domaine / infra.",
            status=ComplianceStatus.PARTIALLY_COMPLIANT,
            severity=Severity.HIGH,
            confidence=Confidence.HIGH,
            justification="Logique concentrée dans OrderService.",
            evidence_refs=["EV-001"],
            finding_ids=["F-001"],
        ),
        ComplianceEntry(
            req_id="STD-019",
            domain="Sécurité & secrets",
            requirement="Aucun secret en dur.",
            status=ComplianceStatus.NON_COMPLIANT,
            severity=Severity.CRITICAL,
            confidence=Confidence.HIGH,
            justification="Clé AWS détectée dans application.yml.",
            evidence_refs=["EV-002"],
            finding_ids=["F-002"],
        ),
        ComplianceEntry(
            req_id="STD-001",
            domain="Modularité & couplage",
            requirement="Aucune dépendance circulaire.",
            status=ComplianceStatus.COMPLIANT,
            severity=Severity.HIGH,
            confidence=Confidence.HIGH,
            justification="Aucun cycle détecté.",
        ),
    ]
    comp = compute_maturity(matrix, [finding1, finding2])
    results = AuditResults(
        audit_id="AUD-2026-100",
        metadata=AuditMetadata(
            project="Sample App",
            project_slug="sample-app",
            repository=str(repo),
            branch="main",
            commit="deadbeef1234",
            audit_date=date(2026, 12, 6),
            referential="Standard",
            referential_version="1.1",
            limitations=["Analyse dynamique non exécutée."],
        ),
        summary={
            "overall_maturity": comp.overall_maturity,
            "compliance_stats": comp.compliance_stats,
            "findings_by_severity": comp.findings_by_severity,
            "not_verifiable_rate": comp.not_verifiable_rate,
            "strengths": ["Absence de cycles entre modules"],
        },
        inventory=InventorySection(
            languages=[{"name": "Java", "files": 1}],
            frameworks=[{"name": "Spring Boot"}],
        ),
        compliance_matrix=matrix,
        findings=[finding1, finding2],
        risks=[
            RiskItem(
                risk_id="R-001",
                description="Exposition de clé cloud en clair",
                likelihood=Severity.HIGH,
                impact=Severity.CRITICAL,
                level=Severity.CRITICAL,
                related_findings=["F-002"],
            )
        ],
        remediation_plan=[
            RemediationAction(
                action_id="ACT-001",
                priority=Priority.P0,
                title="Révoquer la clé AWS et externaliser les secrets",
                related_findings=["F-002"],
                effort_estimate=EffortEstimate(min_days=0.5, max_days=1.5),
                acceptance_criteria="gitleaks retourne 0 alerte.",
                is_quick_win=True,
            )
        ],
    )
    results_path.write_text(
        json.dumps(results.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return results


def test_load_requirements_formats(tmp_path: Path) -> None:
    std = load_requirements_catalog()
    assert std["count"] == 35
    ids = [r["id"] for r in std["catalog"]["requirements"]]
    assert ids[0] == "STD-001"
    assert ids[-1] == "STD-035"

    json_ref = tmp_path / "req.json"
    json_ref.write_text(
        json.dumps(
            [{"id": "REQ-001", "domain": "Sécurité", "title": "TLS obligatoire", "severity": "critical"}]
        ),
        encoding="utf-8",
    )
    assert load_requirements_catalog(json_ref)["count"] == 1

    yml_ref = tmp_path / "req.yml"
    yml_ref.write_text(
        "- id: REQ-002\n  domain: API\n  title: OpenAPI versionné\n  severity: haute\n",
        encoding="utf-8",
    )
    assert load_requirements_catalog(yml_ref)["count"] == 1

    csv_ref = tmp_path / "req.csv"
    csv_ref.write_text(
        "id,domain,title,severity,applicability\nREQ-003,Données,Migrations versionnées,moyenne,Si BDD\n",
        encoding="utf-8",
    )
    assert load_requirements_catalog(csv_ref)["count"] == 1


def test_record_and_get_evidence_with_redaction_and_verification(tmp_path: Path) -> None:
    repo = _write_sample_repo(tmp_path)
    out = tmp_path / "audit-output"

    # Enregistrement valide avec secret automatiquement masqué
    ev = record_evidence(
        output_dir=out,
        source_path=repo,
        evidence={
            "evidence_id": "EV-002",
            "audit_id": "AUD-2026-100",
            "type": "config_reference",
            "path": "src/application.yml",
            "start_line": 2,
            "end_line": 2,
            "symbol": "aws.accessKey",
            "excerpt": "  accessKey: AKIAIOSFODNN7EXAMPLE",
        },
    )
    assert ev["redacted"] is True
    assert ev["redaction_count"] >= 1
    assert "AKIAIOSFODNN7EXAMPLE" not in ev["excerpt"]
    assert "AKIA****…" in ev["excerpt"]

    fetched = get_evidence(out, evidence_id="EV-002")
    assert fetched["count"] == 1

    # Ligne hors bornes refusée
    with pytest.raises(AuditError) as bad_line:
        record_evidence(
            output_dir=out,
            source_path=repo,
            evidence={
                "evidence_id": "EV-BAD",
                "audit_id": "AUD-2026-100",
                "type": "source_reference",
                "path": "src/application.yml",
                "start_line": 999,
                "end_line": 999,
            },
        )
    assert bad_line.value.code == ErrorCode.VALIDATION_FAILED

    # Extrait falsifié refusé
    with pytest.raises(AuditError) as bad_excerpt:
        record_evidence(
            output_dir=out,
            source_path=repo,
            evidence={
                "evidence_id": "EV-FAKE",
                "audit_id": "AUD-2026-100",
                "type": "source_reference",
                "path": "src/OrderService.java",
                "start_line": 1,
                "end_line": 1,
                "excerpt": "public class FakeClass {}",
            },
        )
    assert bad_excerpt.value.code == ErrorCode.VALIDATION_FAILED


def test_validate_and_generate_report_docx_and_markdown(tmp_path: Path) -> None:
    repo = _write_sample_repo(tmp_path)
    out = tmp_path / "audit-output"
    out.mkdir()
    diagrams_dir = out / "evidence" / "diagrams"
    diagrams_dir.mkdir(parents=True)
    (diagrams_dir / "context.mmd").write_text("flowchart LR\n  A --> B\n", encoding="utf-8")

    results_path = out / "audit-results.json"
    _build_valid_results(repo, results_path)

    qa = validate_results(results_path, source_path=repo, output_dir=out)
    assert qa["valid"] is True
    assert qa["checked_counts"]["proofs_verified"] == 2

    # Générer DOCX + MD
    gen = generate_report(
        audit_results_path=results_path,
        output_dir=out,
        source_path=repo,
        formats=("docx", "md"),
    )
    assert gen["qa_valid"] is True
    docx_file = Path(gen["generated_files"]["docx"])
    md_file = Path(gen["generated_files"]["md"])
    assert docx_file.exists()
    assert md_file.exists()
    assert gen["checks"]["docx"]["heading1_count"] == 12
    assert gen["checks"]["docx"]["total_sections"] == 13

    # Vérification contenu DOCX (troncature > 15 lignes, libellés FR, 0 secret)
    doc = Document(str(docx_file))
    full_text = "\n".join(p.text for p in doc.paragraphs)
    assert "CONFORME" in full_text or any("NON CONFORME" in cell.text for t in doc.tables for r in t.rows for cell in r.cells)
    assert "extrait tronqué à 15 lignes" in full_text
    assert "AKIAIOSFODNN7EXAMPLE" not in full_text

    md_text = md_file.read_text(encoding="utf-8")
    assert "```mermaid" in md_text
    assert "ACT-001" in md_text


def test_validator_catches_bad_summary_secrets_and_mcp_calls(tmp_path: Path) -> None:
    repo = _write_sample_repo(tmp_path)
    out = tmp_path / "audit-output"
    out.mkdir()
    results_path = out / "audit-results.json"
    _build_valid_results(repo, results_path)

    # Corrompre summary.compliance_stats.compliant puis réparer avec rewrite_summary=True
    data = json.loads(results_path.read_text(encoding="utf-8"))
    data["summary"]["compliance_stats"]["compliant"] = 99
    results_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    qa_bad = validate_results(results_path, source_path=repo)
    assert qa_bad["valid"] is False

    qa_fixed = validate_results(results_path, source_path=repo, rewrite_summary=True)
    assert qa_fixed["valid"] is True

    # Secret en clair dans audit-results.json doit être bloqué
    data_secret = json.loads(results_path.read_text(encoding="utf-8"))
    data_secret["findings"][1]["proofs"][0]["excerpt"] = "  accessKey: AKIAIOSFODNN7EXAMPLE"
    results_path.write_text(json.dumps(data_secret, indent=2), encoding="utf-8")

    qa_secret = validate_results(results_path, source_path=repo)
    assert qa_secret["valid"] is False
    assert any(err["code"] == "SECRET_EXPOSURE_BLOCKED" for err in qa_secret["errors"])

    # Appel via MCPServer
    srv = create_server()
    res = asyncio.run(srv.call_tool("load_requirements", {}))
    assert res.is_error is False
    assert res.structured_content["count"] == 35
