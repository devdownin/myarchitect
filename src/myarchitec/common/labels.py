"""Traductions officielles françaises et calcul déterministe de la maturité."""

from __future__ import annotations

from dataclasses import dataclass

from .governance import is_open_finding, is_unconfirmed_hint
from .models import (
    ComplianceEntry,
    ComplianceStats,
    ComplianceStatus,
    Confidence,
    Finding,
    FindingsBySeverity,
    FindingStatus,
    HumanReviewStatus,
    InfoLevel,
    MaturityLevel,
    OverallMaturity,
    Severity,
)

COMPLIANCE_STATUS_FR: dict[ComplianceStatus, str] = {
    ComplianceStatus.COMPLIANT: "CONFORME",
    ComplianceStatus.PARTIALLY_COMPLIANT: "PARTIELLEMENT CONFORME",
    ComplianceStatus.NON_COMPLIANT: "NON CONFORME",
    ComplianceStatus.NOT_VERIFIABLE: "NON VÉRIFIABLE",
    ComplianceStatus.NOT_APPLICABLE: "NON APPLICABLE",
}

FINDING_STATUS_FR: dict[FindingStatus, str] = {
    FindingStatus.NON_COMPLIANT: "NON CONFORME",
    FindingStatus.PARTIALLY_COMPLIANT: "PARTIELLEMENT CONFORME",
    FindingStatus.OBSERVATION: "OBSERVATION",
}

HINT_FR = "INDICE À VÉRIFIER"


def compliance_label(entry: ComplianceEntry) -> str:
    return HINT_FR if is_unconfirmed_hint(entry) else COMPLIANCE_STATUS_FR[entry.status]


def finding_label(finding: Finding) -> str:
    return HINT_FR if is_unconfirmed_hint(finding) else FINDING_STATUS_FR[finding.status]


SEVERITY_FR: dict[Severity, str] = {
    Severity.CRITICAL: "CRITIQUE",
    Severity.HIGH: "ÉLEVÉE",
    Severity.MEDIUM: "MOYENNE",
    Severity.LOW: "FAIBLE",
    Severity.INFO: "INFORMATION",
}

CONFIDENCE_FR: dict[Confidence, str] = {
    Confidence.HIGH: "ÉLEVÉE",
    Confidence.MEDIUM: "MOYENNE",
    Confidence.LOW: "FAIBLE",
}

INFO_LEVEL_FR: dict[InfoLevel, str] = {
    InfoLevel.FACT: "Fait constaté",
    InfoLevel.DEDUCTION: "Déduction technique",
    InfoLevel.HYPOTHESIS: "Hypothèse",
}

HUMAN_REVIEW_FR: dict[HumanReviewStatus, str] = {
    HumanReviewStatus.PENDING: "À valider",
    HumanReviewStatus.VALIDATED: "Validé",
    HumanReviewStatus.CONTESTED: "Contesté",
    HumanReviewStatus.WAIVED: "Dérogation accordée",
}

ORIGIN_FR: dict[str, str] = {
    "deterministic": "Pré-évaluation automatique",
    "tool": "Outil externe",
    "auditor": "Auditeur",
    "human": "Revue humaine",
}


def review_with_origin(review_fr: str, origin: str) -> str:
    """Libellé de revue humaine suffixé de « (auto) » pour un élément issu de la pré-évaluation."""
    return f"{review_fr} (auto)" if origin == "deterministic" else review_fr


def display_finding_title(title: str) -> str:
    """Retire le préfixe technique `[Indice automatique]` d'un titre de constat pour les livrables."""
    txt = str(title or "").strip()
    for prefix in ("[Indice automatique]", "[indice automatique]"):
        if txt.startswith(prefix):
            return txt[len(prefix) :].strip()
    return txt


MATURITY_LEVEL_FR: dict[MaturityLevel, str] = {
    MaturityLevel.LOW: "Faible",
    MaturityLevel.MEDIUM: "Moyenne",
    MaturityLevel.GOOD: "Bonne",
    MaturityLevel.HIGH: "Élevée",
}


@dataclass(frozen=True)
class MaturityComputation:
    """Résultat agrégé du calcul de conformité et de maturité."""

    overall_maturity: OverallMaturity
    compliance_stats: ComplianceStats
    findings_by_severity: FindingsBySeverity
    not_verifiable_rate: float


def compute_maturity(
    compliance_matrix: list[ComplianceEntry],
    findings: list[Finding],
) -> MaturityComputation:
    """Calcule de manière déterministe les statistiques de conformité et le score de maturité."""
    counts = {status: 0 for status in ComplianceStatus}
    for entry in compliance_matrix:
        counts[entry.status] += 1

    compliant = counts[ComplianceStatus.COMPLIANT]
    partial = counts[ComplianceStatus.PARTIALLY_COMPLIANT]
    non_compliant = counts[ComplianceStatus.NON_COMPLIANT]
    not_verifiable = counts[ComplianceStatus.NOT_VERIFIABLE]
    not_applicable = counts[ComplianceStatus.NOT_APPLICABLE]

    total = len(compliance_matrix)
    applicable = total - not_applicable
    evaluable = applicable - not_verifiable

    not_verifiable_rate = round(not_verifiable / applicable, 4) if applicable > 0 else 0.0

    # Score pondéré par le poids (`weight`) de chaque exigence évaluée :
    # compliant = 1, partially_compliant = 0.5, non_compliant = 0.
    status_points = {
        ComplianceStatus.COMPLIANT: 1.0,
        ComplianceStatus.PARTIALLY_COMPLIANT: 0.5,
        ComplianceStatus.NON_COMPLIANT: 0.0,
    }
    weighted_points = 0.0
    weighted_total = 0.0
    for entry in compliance_matrix:
        if entry.status in status_points:
            w = float(getattr(entry, "weight", 1.0) or 1.0)
            weighted_points += w * status_points[entry.status]
            weighted_total += w
    if weighted_total > 0:
        score = round(100.0 * weighted_points / weighted_total, 1)
    else:
        score = 0.0

    if score < 40.0:
        level = MaturityLevel.LOW
    elif score < 70.0:
        level = MaturityLevel.MEDIUM
    elif score < 90.0:
        level = MaturityLevel.GOOD
    else:
        level = MaturityLevel.HIGH

    has_open_critical = any(f.severity == Severity.CRITICAL and is_open_finding(f) for f in findings)
    capped = False
    if has_open_critical and level in (MaturityLevel.GOOD, MaturityLevel.HIGH):
        level = MaturityLevel.MEDIUM
        capped = True

    is_indicative = evaluable == 0 or not_verifiable_rate > 0.25

    sev_counts = {sev: 0 for sev in Severity}
    for finding in findings:
        sev_counts[finding.severity] += 1

    return MaturityComputation(
        overall_maturity=OverallMaturity(
            score_0_100=score,
            level=level,
            method="weighted_requirements_v1.2 (weight × [compliant=1, partial=0.5, non_compliant=0]; critical_cap=medium)",
            is_indicative=is_indicative,
            capped_by_critical_finding=capped,
        ),
        compliance_stats=ComplianceStats(
            total=total,
            compliant=compliant,
            partially_compliant=partial,
            non_compliant=non_compliant,
            not_verifiable=not_verifiable,
            not_applicable=not_applicable,
            evaluable=evaluable,
        ),
        findings_by_severity=FindingsBySeverity(
            critical=sev_counts[Severity.CRITICAL],
            high=sev_counts[Severity.HIGH],
            medium=sev_counts[Severity.MEDIUM],
            low=sev_counts[Severity.LOW],
            info=sev_counts[Severity.INFO],
        ),
        not_verifiable_rate=not_verifiable_rate,
    )
