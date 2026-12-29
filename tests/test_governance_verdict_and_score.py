"""Verdict CAT centralisé, score pondéré et significativité du score."""

from __future__ import annotations

from myarchitec.common.governance import (
    CAT_GO,
    CAT_GO_WITH_RESERVES,
    CAT_NO_GO,
    CAT_UNDETERMINED,
    compute_cat_verdict,
    format_score,
    is_score_significant,
)
from myarchitec.common.labels import compute_maturity
from myarchitec.common.models import ComplianceEntry, ComplianceStatus, Severity


def _entry(req_id: str, status: str, gate: str = "blocking_cat", weight: float = 1.0) -> ComplianceEntry:
    needs_finding = status in ("non_compliant", "partially_compliant")
    return ComplianceEntry(
        req_id=req_id,
        domain="Test",
        requirement=req_id,
        status=ComplianceStatus(status),
        severity=Severity.HIGH,
        confidence="high",
        justification="test",
        finding_ids=["F-001"] if needs_finding else [],
        gate=gate,
        weight=weight,
    )


def test_cat_verdict_four_states() -> None:
    assert compute_cat_verdict([_entry("A", "compliant"), _entry("B", "not_applicable")]).verdict == CAT_GO
    assert compute_cat_verdict([_entry("A", "compliant"), _entry("B", "partially_compliant")]).verdict == CAT_GO_WITH_RESERVES
    assert compute_cat_verdict([_entry("A", "partially_compliant"), _entry("B", "not_verifiable")]).verdict == CAT_UNDETERMINED
    assert compute_cat_verdict([_entry("A", "not_verifiable"), _entry("B", "non_compliant")]).verdict == CAT_NO_GO
    # Les exigences non bloquantes n'influencent pas la porte CAT
    assert compute_cat_verdict([_entry("A", "compliant"), _entry("B", "non_compliant", gate="recommended")]).verdict == CAT_GO
    # Sans aucune exigence bloquante, rien ne fonde un Go
    assert compute_cat_verdict([_entry("A", "compliant", gate="recommended")]).verdict == CAT_UNDETERMINED
    assert compute_cat_verdict([]).verdict == CAT_UNDETERMINED


def test_cat_verdict_accepts_json_dicts() -> None:
    matrix = [
        {"req_id": "A", "gate": "blocking_cat", "status": "not_verifiable"},
        {"req_id": "B", "gate": "blocking_cat", "status": "compliant"},
    ]
    cat = compute_cat_verdict(matrix)
    assert cat.verdict == CAT_UNDETERMINED
    assert cat.level == "undetermined"
    assert len(cat.not_verifiable) == 1


def test_score_is_weighted_by_requirement_weight() -> None:
    matrix = [
        _entry("A", "compliant", gate="recommended", weight=3.0),
        _entry("B", "non_compliant", gate="recommended", weight=1.0),
    ]
    comp = compute_maturity(matrix, [])
    assert comp.overall_maturity.score_0_100 == 75.0


def test_score_not_significant_when_coverage_is_low() -> None:
    matrix = [_entry("A", "compliant", gate="recommended")] + [
        _entry(f"N{i}", "not_verifiable", gate="recommended") for i in range(9)
    ]
    comp = compute_maturity(matrix, [])
    assert not is_score_significant(comp.not_verifiable_rate, comp.compliance_stats.evaluable)

    class _Summary:
        overall_maturity = comp.overall_maturity
        compliance_stats = comp.compliance_stats
        not_verifiable_rate = comp.not_verifiable_rate

    value, label = format_score(_Summary())
    assert value == "N/S"
    assert "10 %" in label


def test_score_significant_when_coverage_is_sufficient() -> None:
    matrix = [_entry(f"C{i}", "compliant", gate="recommended") for i in range(7)] + [
        _entry(f"N{i}", "not_verifiable", gate="recommended") for i in range(3)
    ]
    comp = compute_maturity(matrix, [])
    summary = {
        "overall_maturity": comp.overall_maturity.model_dump(mode="json"),
        "compliance_stats": comp.compliance_stats.model_dump(mode="json"),
        "not_verifiable_rate": comp.not_verifiable_rate,
    }
    value, label = format_score(summary)
    assert value == "100.0/100"
    assert label.startswith("Maturité : ")
