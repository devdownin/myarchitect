"""Outils incrémentaux et atomiques de mise à jour de `audit-results.json`."""

from __future__ import annotations

from datetime import date, datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Literal

from pydantic import ValidationError

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.labels import compute_maturity
from myarchitec.common.models import (
    AuditResults,
    ComplianceStatus,
    Confidence,
    Finding,
    HumanReview,
    HumanReviewStatus,
    RemediationAction,
    RiskItem,
    Severity,
)
from myarchitec.common.redaction import redact_structure

from .evidence import verify_source_slice
from .pre_evaluation import apply_review_effects, strengths_after_review
from .remediation_guide import propose_risks_and_plan


def _load_audit_results(path: str | Path) -> tuple[Path, AuditResults]:
    target = Path(path).expanduser().resolve()
    if not target.exists() or not target.is_file():
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Fichier audit-results introuvable: '{target}'.",
            {"path": str(target)},
        )
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        return target, AuditResults.model_validate(raw)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Fichier audit-results invalide '{target}': {exc}",
        ) from exc


def _save_with_recalculated_summary(target: Path, results: AuditResults) -> dict[str, Any]:
    results.risks, results.remediation_plan = propose_risks_and_plan(results.findings, results.risks, results.remediation_plan)
    results.compliance_matrix = apply_review_effects(results.compliance_matrix, results.findings)
    results.summary.strengths = strengths_after_review(results.summary.strengths, results.compliance_matrix)
    comp = compute_maturity(results.compliance_matrix, results.findings)
    results.summary.overall_maturity = comp.overall_maturity
    results.summary.compliance_stats = comp.compliance_stats
    results.summary.findings_by_severity = comp.findings_by_severity
    results.summary.not_verifiable_rate = comp.not_verifiable_rate

    payload = results.model_dump(mode="json")
    safe_payload, _, _ = redact_structure(payload)
    # Revalider après masquage
    AuditResults.model_validate(safe_payload)

    target.write_text(
        json.dumps(safe_payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return safe_payload


def _next_id(existing_ids: list[str], prefix: str) -> str:
    max_num = 0
    pat = re.compile(rf"^{re.escape(prefix)}(\d+)$")
    for item_id in existing_ids:
        m = pat.match(item_id)
        if m:
            max_num = max(max_num, int(m.group(1)))
    return f"{prefix}{max_num + 1:03d}"


def upsert_finding_entry(
    audit_results_path: str | Path,
    finding: dict[str, Any],
    source_path: str | Path | None = None,
    verify_proofs: bool = True,
) -> dict[str, Any]:
    """Ajoute ou met à jour un constat, vérifie ses preuves et recalcule `summary`."""
    target, results = _load_audit_results(audit_results_path)
    raw_finding, _, _ = redact_structure(dict(finding))
    if not raw_finding.get("finding_id"):
        raw_finding["finding_id"] = _next_id([f.finding_id for f in results.findings], "F-")

    try:
        parsed_finding = Finding.model_validate(raw_finding)
    except ValidationError as exc:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Constat invalide: {exc}",
        ) from exc

    if verify_proofs and source_path is not None:
        src_root = Path(source_path).expanduser().resolve()
        for proof in parsed_finding.proofs:
            verify_source_slice(
                source_root=src_root,
                rel_path=proof.path,
                start_line=proof.start_line,
                end_line=proof.end_line,
                excerpt=proof.excerpt,
            )

    req_ids = {c.req_id for c in results.compliance_matrix}
    missing_reqs = [r for r in parsed_finding.related_requirements if r not in req_ids]
    if missing_reqs:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Exigence(s) absente(s) de compliance_matrix: {', '.join(missing_reqs)}.",
        )

    replaced = False
    for idx, existing in enumerate(results.findings):
        if existing.finding_id == parsed_finding.finding_id:
            results.findings[idx] = parsed_finding
            replaced = True
            break
    if not replaced:
        results.findings.append(parsed_finding)

    saved = _save_with_recalculated_summary(target, results)
    return {
        "finding": parsed_finding.model_dump(mode="json"),
        "action": "updated" if replaced else "inserted",
        "summary": saved["summary"],
    }


def set_compliance_entry(
    audit_results_path: str | Path,
    req_id: str,
    status: str,
    confidence: str,
    justification: str,
    finding_ids: list[str] | None = None,
    evidence_refs: list[str] | None = None,
    severity: str | None = None,
    human_review: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Met à jour le statut d'une exigence dans `compliance_matrix` et recalcule `summary`."""
    target, results = _load_audit_results(audit_results_path)
    idx_found = next(
        (i for i, e in enumerate(results.compliance_matrix) if e.req_id == req_id),
        None,
    )
    if idx_found is None:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Exigence '{req_id}' introuvable dans compliance_matrix.",
        )

    known_findings = {f.finding_id for f in results.findings}
    fids = list(finding_ids) if finding_ids is not None else []
    unknown = [fid for fid in fids if fid not in known_findings]
    if unknown:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Constat(s) inexistant(s) référencé(s) pour {req_id}: {', '.join(unknown)}.",
        )

    current = results.compliance_matrix[idx_found]
    update_data = current.model_dump(mode="json")
    update_data["status"] = ComplianceStatus(status).value
    update_data["confidence"] = Confidence(confidence).value
    update_data["justification"] = justification
    update_data["finding_ids"] = fids
    update_data["origin"] = "auditor"
    if evidence_refs is not None:
        update_data["evidence_refs"] = list(evidence_refs)
    if severity is not None:
        update_data["severity"] = Severity(severity).value
    if human_review is not None:
        update_data["human_review"] = human_review

    safe_update, _, _ = redact_structure(update_data)
    try:
        updated_entry = current.model_validate(safe_update)
    except ValidationError as exc:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Mise à jour de conformité invalide pour {req_id}: {exc}",
        ) from exc

    results.compliance_matrix[idx_found] = updated_entry
    saved = _save_with_recalculated_summary(target, results)
    return {
        "entry": updated_entry.model_dump(mode="json"),
        "summary": saved["summary"],
    }


def upsert_risk_entry(
    audit_results_path: str | Path,
    risk: dict[str, Any],
) -> dict[str, Any]:
    """Ajoute ou met à jour un risque dans `risks`."""
    target, results = _load_audit_results(audit_results_path)
    raw_risk, _, _ = redact_structure(dict(risk))
    raw_risk["origin"] = "human" if raw_risk.get("origin") == "human" else "auditor"
    if not raw_risk.get("risk_id"):
        raw_risk["risk_id"] = _next_id([r.risk_id for r in results.risks], "R-")

    try:
        parsed_risk = RiskItem.model_validate(raw_risk)
    except ValidationError as exc:
        raise AuditError(ErrorCode.VALIDATION_FAILED, f"Risque invalide: {exc}") from exc

    known_findings = {f.finding_id for f in results.findings}
    unknown = [fid for fid in parsed_risk.related_findings if fid not in known_findings]
    if unknown:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Constat(s) inexistant(s) dans related_findings: {', '.join(unknown)}.",
        )

    replaced = False
    for idx, existing in enumerate(results.risks):
        if existing.risk_id == parsed_risk.risk_id:
            results.risks[idx] = parsed_risk
            replaced = True
            break
    if not replaced:
        results.risks.append(parsed_risk)

    _save_with_recalculated_summary(target, results)
    return {
        "risk": parsed_risk.model_dump(mode="json"),
        "action": "updated" if replaced else "inserted",
    }


def upsert_remediation_entry(
    audit_results_path: str | Path,
    action: dict[str, Any],
) -> dict[str, Any]:
    """Ajoute ou met à jour une action dans `remediation_plan`."""
    target, results = _load_audit_results(audit_results_path)
    raw_action, _, _ = redact_structure(dict(action))
    raw_action["origin"] = "human" if raw_action.get("origin") == "human" else "auditor"
    if not raw_action.get("action_id"):
        raw_action["action_id"] = _next_id(
            [a.action_id for a in results.remediation_plan], "ACT-"
        )

    try:
        parsed_action = RemediationAction.model_validate(raw_action)
    except ValidationError as exc:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Action de remédiation invalide: {exc}",
        ) from exc

    known_findings = {f.finding_id for f in results.findings}
    unknown = [fid for fid in parsed_action.related_findings if fid not in known_findings]
    if unknown:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Constat(s) inexistant(s) dans related_findings: {', '.join(unknown)}.",
        )

    replaced = False
    for idx, existing in enumerate(results.remediation_plan):
        if existing.action_id == parsed_action.action_id:
            results.remediation_plan[idx] = parsed_action
            replaced = True
            break
    if not replaced:
        results.remediation_plan.append(parsed_action)

    _save_with_recalculated_summary(target, results)
    return {
        "remediation_action": parsed_action.model_dump(mode="json"),
        "action": "updated" if replaced else "inserted",
    }


def set_human_review_status(
    audit_results_path: str | Path,
    target_type: Literal["finding", "requirement"],
    target_id: str,
    status: str,
    reviewer: str | None = None,
    comment: str | None = None,
    waiver_reason: str | None = None,
    waiver_expires_at: str | None = None,
) -> dict[str, Any]:
    """Applique la revue contradictoire humaine sur un constat ou une exigence."""
    target, results = _load_audit_results(audit_results_path)

    try:
        exp_date = date.fromisoformat(waiver_expires_at) if waiver_expires_at else None
        review = HumanReview(
            status=HumanReviewStatus(status),
            reviewer=reviewer,
            reviewed_at=datetime.now(timezone.utc),
            comment=comment,
            waiver_reason=waiver_reason,
            waiver_expires_at=exp_date,
        )
    except (ValidationError, ValueError) as exc:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Revue humaine invalide: {exc}",
        ) from exc

    if target_type == "finding":
        item = next((f for f in results.findings if f.finding_id == target_id), None)
        if item is None:
            raise AuditError(
                ErrorCode.VALIDATION_FAILED,
                f"Constat '{target_id}' introuvable.",
            )
        item.human_review = review
    else:
        item = next((c for c in results.compliance_matrix if c.req_id == target_id), None)
        if item is None:
            raise AuditError(
                ErrorCode.VALIDATION_FAILED,
                f"Exigence '{target_id}' introuvable.",
            )
        item.human_review = review

    saved = _save_with_recalculated_summary(target, results)
    return {
        "target_type": target_type,
        "target_id": target_id,
        "human_review": review.model_dump(mode="json"),
        "summary": saved["summary"],
    }
