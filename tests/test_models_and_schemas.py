"""Tests des modèles Pydantic, JSON Schemas, invariants métier et calcul de maturité."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path

import jsonschema
import pytest
from pydantic import ValidationError

from myarchitec.common import (
    COMPLIANCE_STATUS_FR,
    CONFIDENCE_FR,
    FINDING_STATUS_FR,
    HUMAN_REVIEW_FR,
    INFO_LEVEL_FR,
    MATURITY_LEVEL_FR,
    SEVERITY_FR,
    AuditManifest,
    AuditMetadata,
    AuditResults,
    ComplianceEntry,
    ComplianceStatus,
    Confidence,
    EffortEstimate,
    EvidenceRecord,
    EvidenceType,
    Finding,
    FindingProof,
    FindingStatus,
    HumanReview,
    HumanReviewStatus,
    InfoLevel,
    MaturityLevel,
    Priority,
    ReferentialRef,
    Requirement,
    RequirementCatalog,
    Severity,
    SourceDescriptor,
    SourceKind,
    compute_maturity,
)
from myarchitec.common.export_schemas import default_schemas_dir, export_all


def _load_schema(filename: str) -> dict:
    schema_path = default_schemas_dir() / filename
    return json.loads(schema_path.read_text(encoding="utf-8"))


def _make_finding(
    finding_id: str = "F-001",
    severity: Severity = Severity.HIGH,
    confidence: Confidence = Confidence.HIGH,
    review_status: HumanReviewStatus = HumanReviewStatus.PENDING,
) -> Finding:
    review = (
        HumanReview(status=review_status, waiver_reason="Risque accepté temporairement")
        if review_status == HumanReviewStatus.WAIVED
        else HumanReview(status=review_status)
    )
    return Finding(
        finding_id=finding_id,
        title="Timeout absent sur RestTemplate",
        domain="Résilience & perf",
        severity=severity,
        confidence=confidence,
        status=FindingStatus.NON_COMPLIANT,
        related_requirements=["STD-016"],
        info_level=InfoLevel.FACT,
        observation="RestTemplate instancié sans connectTimeout ni readTimeout.",
        proofs=[
            FindingProof(
                path="src/main/java/ClientConfig.java",
                start_line=12,
                end_line=15,
                symbol="restTemplate",
                excerpt="return new RestTemplate();",
            )
        ],
        impact="Blocage potentiel des threads sous charge.",
        recommendation="Configurer JdkClientHttpRequestFactory avec connectTimeout=2s, readTimeout=5s.",
        priority=Priority.P1,
        acceptance_criteria="Présence de timeouts explicites vérifiée par test.",
        human_review=review,
    )


def _make_entry(
    req_id: str,
    status: ComplianceStatus,
    finding_ids: list[str] | None = None,
    justification: str = "Constat vérifié.",
) -> ComplianceEntry:
    return ComplianceEntry(
        req_id=req_id,
        domain="Architecture",
        requirement=f"Exigence {req_id}",
        status=status,
        severity=Severity.HIGH,
        confidence=Confidence.HIGH,
        justification=justification,
        evidence_refs=["EV-001"],
        finding_ids=finding_ids or [],
    )


def test_schemas_are_synchronized() -> None:
    drifts = export_all(check=True)
    assert drifts == []


def test_valid_models_match_json_schemas() -> None:
    manifest = AuditManifest(
        audit_id="AUD-2026-001",
        project_slug="order-service",
        project_name="Order Service",
        source=SourceDescriptor(
            kind=SourceKind.GIT_LOCAL,
            location="/repos/order-service",
            commit="0123456789abcdef",
            branch="main",
        ),
        referential=ReferentialRef(name="referentiel-standard", version="1.1"),
    )
    jsonschema.validate(
        instance=manifest.model_dump(mode="json"),
        schema=_load_schema("audit-manifest.schema.json"),
    )

    catalog = RequirementCatalog(
        name="Standard",
        version="1.1",
        requirements=[
            Requirement(
                id="STD-001",
                title="Pas de cycle",
                description="Aucune dépendance circulaire entre modules.",
                domain="Modularité",
                severity=Severity.HIGH,
                applicability="Toujours",
            )
        ],
    )
    jsonschema.validate(
        instance=catalog.model_dump(mode="json"),
        schema=_load_schema("requirements.schema.json"),
    )

    evidence = EvidenceRecord(
        evidence_id="EV-001",
        audit_id="AUD-2026-001",
        type=EvidenceType.SOURCE_REFERENCE,
        path="pom.xml",
        start_line=1,
        end_line=10,
        excerpt="<project>...</project>",
    )
    jsonschema.validate(
        instance=evidence.model_dump(mode="json"),
        schema=_load_schema("evidence.schema.json"),
    )

    finding = _make_finding()
    matrix = [
        _make_entry("STD-001", ComplianceStatus.COMPLIANT),
        _make_entry("STD-016", ComplianceStatus.NON_COMPLIANT, finding_ids=["F-001"]),
    ]
    comp = compute_maturity(matrix, [finding])
    results = AuditResults(
        audit_id="AUD-2026-001",
        metadata=AuditMetadata(
            project="Order Service",
            project_slug="order-service",
            repository="org/order-service",
            branch="main",
            commit="0123456789abcdef",
            audit_date=date(2026, 12, 6),
            referential="referentiel-standard",
            referential_version="1.1",
        ),
        summary={
            "overall_maturity": comp.overall_maturity,
            "compliance_stats": comp.compliance_stats,
            "findings_by_severity": comp.findings_by_severity,
            "not_verifiable_rate": comp.not_verifiable_rate,
            "strengths": ["Séparation nette des contrôleurs REST"],
        },
        compliance_matrix=matrix,
        findings=[finding],
    )
    jsonschema.validate(
        instance=results.model_dump(mode="json"),
        schema=_load_schema("audit-results.schema.json"),
    )


def test_invariants_reject_invalid_data() -> None:
    # CRITICAL + LOW confidence interdit
    with pytest.raises(ValidationError):
        _make_finding(severity=Severity.CRITICAL, confidence=Confidence.LOW)

    # NON_COMPLIANT sans finding_id interdit
    with pytest.raises(ValidationError):
        _make_entry("STD-001", ComplianceStatus.NON_COMPLIANT, finding_ids=[])

    # NOT_VERIFIABLE sans justification interdit
    with pytest.raises(ValidationError):
        _make_entry("STD-002", ComplianceStatus.NOT_VERIFIABLE, justification="   ")

    # NOT_APPLICABLE sans justification interdit
    with pytest.raises(ValidationError):
        _make_entry("STD-003", ComplianceStatus.NOT_APPLICABLE, justification="")

    # Effort min_days > max_days interdit
    with pytest.raises(ValidationError):
        EffortEstimate(min_days=5.0, max_days=2.0)

    # Project slug invalide
    with pytest.raises(ValidationError):
        AuditManifest(
            audit_id="AUD-1",
            project_slug="Invalid_Slug",
            project_name="Invalid",
            source=SourceDescriptor(
                kind=SourceKind.LOCAL_DIR,
                location="/tmp/dir",
                directory_sha256="abc",
            ),
            referential=ReferentialRef(name="std", version="1.0"),
        )


def test_compute_maturity_nominal_indicative_and_critical_cap() -> None:
    # 1) Nominal : 3 compliant, 1 partial -> (3 + 0.5) / 4 = 87.5 -> GOOD
    matrix_nominal = [
        _make_entry("STD-001", ComplianceStatus.COMPLIANT),
        _make_entry("STD-002", ComplianceStatus.COMPLIANT),
        _make_entry("STD-003", ComplianceStatus.COMPLIANT),
        _make_entry("STD-004", ComplianceStatus.PARTIALLY_COMPLIANT, finding_ids=["F-001"]),
    ]
    comp_nominal = compute_maturity(matrix_nominal, [_make_finding()])
    assert comp_nominal.overall_maturity.score_0_100 == 87.5
    assert comp_nominal.overall_maturity.level == MaturityLevel.GOOD
    assert comp_nominal.overall_maturity.is_indicative is False
    assert comp_nominal.overall_maturity.capped_by_critical_finding is False

    # 2) Plafond par constat CRITIQUE ouvert -> ramené à MEDIUM
    critical_finding = _make_finding(severity=Severity.CRITICAL, confidence=Confidence.HIGH)
    comp_capped = compute_maturity(matrix_nominal, [critical_finding])
    assert comp_capped.overall_maturity.score_0_100 == 87.5
    assert comp_capped.overall_maturity.level == MaturityLevel.MEDIUM
    assert comp_capped.overall_maturity.capped_by_critical_finding is True

    # 3) Pas de plafond si le constat CRITIQUE est waived (dérogation accordée)
    waived_critical = _make_finding(
        severity=Severity.CRITICAL,
        confidence=Confidence.HIGH,
        review_status=HumanReviewStatus.WAIVED,
    )
    comp_waived = compute_maturity(matrix_nominal, [waived_critical])
    assert comp_waived.overall_maturity.level == MaturityLevel.GOOD
    assert comp_waived.overall_maturity.capped_by_critical_finding is False

    # 4) is_indicative = True quand not_verifiable_rate > 0.25 (ici 2/4 = 0.5)
    matrix_indicative = [
        _make_entry("STD-001", ComplianceStatus.COMPLIANT),
        _make_entry("STD-002", ComplianceStatus.COMPLIANT),
        _make_entry("STD-003", ComplianceStatus.NOT_VERIFIABLE, justification="Manque config prod."),
        _make_entry("STD-004", ComplianceStatus.NOT_VERIFIABLE, justification="Manque accès broker."),
        _make_entry("STD-005", ComplianceStatus.NOT_APPLICABLE, justification="Pas de broker."),
    ]
    comp_ind = compute_maturity(matrix_indicative, [])
    assert comp_ind.not_verifiable_rate == 0.5
    assert comp_ind.overall_maturity.is_indicative is True
    assert comp_ind.overall_maturity.score_0_100 == 100.0


def test_french_label_mappings_cover_all_enums() -> None:
    assert set(COMPLIANCE_STATUS_FR.keys()) == set(ComplianceStatus)
    assert set(FINDING_STATUS_FR.keys()) == set(FindingStatus)
    assert set(SEVERITY_FR.keys()) == set(Severity)
    assert set(CONFIDENCE_FR.keys()) == set(Confidence)
    assert set(INFO_LEVEL_FR.keys()) == set(InfoLevel)
    assert set(HUMAN_REVIEW_FR.keys()) == set(HumanReviewStatus)
    assert set(MATURITY_LEVEL_FR.keys()) == set(MaturityLevel)
