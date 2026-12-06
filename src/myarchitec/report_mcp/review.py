"""Workflow de revue contradictoire humaine via fiche YAML (`export_review_sheet` / `apply_human_review`)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.models import ComplianceStatus, HumanReviewStatus, Severity

from .report_generator import generate_report
from .state import _load_audit_results, set_human_review_status


def export_human_review_sheet(
    audit_results_path: str | Path,
    output_path: str | Path | None = None,
    include_all_findings: bool = False,
) -> dict[str, Any]:
    """Exporte les constats prioritaires et exigences non vérifiables vers un YAML de revue."""
    results_file, results = _load_audit_results(audit_results_path)
    target_path = (
        Path(output_path).expanduser().resolve()
        if output_path is not None
        else results_file.parent / "human-review.yml"
    )
    target_path.parent.mkdir(parents=True, exist_ok=True)

    findings_rows: list[dict[str, Any]] = []
    for f in results.findings:
        include = (
            include_all_findings
            or f.severity in (Severity.CRITICAL, Severity.HIGH)
            or f.human_review.status != HumanReviewStatus.PENDING
        )
        if include:
            findings_rows.append(
                {
                    "finding_id": f.finding_id,
                    "title": f.title,
                    "domain": f.domain,
                    "severity": f.severity.value,
                    "status": f.human_review.status.value,
                    "reviewer": f.human_review.reviewer or "",
                    "comment": f.human_review.comment or "",
                    "waiver_reason": f.human_review.waiver_reason or "",
                    "waiver_expires_at": (
                        f.human_review.waiver_expires_at.isoformat()
                        if f.human_review.waiver_expires_at
                        else ""
                    ),
                }
            )

    req_rows: list[dict[str, Any]] = []
    for entry in results.compliance_matrix:
        if (
            entry.status == ComplianceStatus.NOT_VERIFIABLE
            or entry.human_review.status != HumanReviewStatus.PENDING
        ):
            req_rows.append(
                {
                    "req_id": entry.req_id,
                    "domain": entry.domain,
                    "requirement": entry.requirement,
                    "compliance_status": entry.status.value,
                    "status": entry.human_review.status.value,
                    "reviewer": entry.human_review.reviewer or "",
                    "comment": entry.human_review.comment or "",
                    "waiver_reason": entry.human_review.waiver_reason or "",
                    "waiver_expires_at": (
                        entry.human_review.waiver_expires_at.isoformat()
                        if entry.human_review.waiver_expires_at
                        else ""
                    ),
                }
            )

    payload = {
        "audit_id": results.audit_id,
        "project": results.metadata.project,
        "instructions": (
            "Modifier le champ 'status' vers: pending | validated | contested | waived. "
            "Si status == 'waived', renseigner obligatoirement 'waiver_reason'."
        ),
        "findings": findings_rows,
        "requirements": req_rows,
    }
    header = "# Fiche de revue contradictoire humaine — MyArchitec\n"
    body = yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)
    target_path.write_text(header + body, encoding="utf-8")

    return {
        "review_sheet_path": str(target_path),
        "findings_count": len(findings_rows),
        "requirements_count": len(req_rows),
    }


def apply_human_review_sheet(
    audit_results_path: str | Path,
    review_sheet_path: str | Path,
    regenerate_report: bool = False,
    output_dir: str | Path | None = None,
    source_path: str | Path | None = None,
) -> dict[str, Any]:
    """Applique les décisions d'un YAML de revue dans `audit-results.json` et regénère si demandé."""
    results_file, _ = _load_audit_results(audit_results_path)
    sheet_file = Path(review_sheet_path).expanduser().resolve()
    if not sheet_file.exists() or not sheet_file.is_file():
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Fiche de revue introuvable: '{sheet_file}'.",
        )

    try:
        data = yaml.safe_load(sheet_file.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"YAML de revue invalide '{sheet_file}': {exc}",
        ) from exc

    applied_findings: list[str] = []
    applied_requirements: list[str] = []
    last_summary: dict[str, Any] | None = None

    for item in data.get("findings") or []:
        if not isinstance(item, dict) or not item.get("finding_id"):
            continue
        status = str(item.get("status") or "pending").strip()
        if status == HumanReviewStatus.PENDING.value and not item.get("comment"):
            continue
        res = set_human_review_status(
            audit_results_path=results_file,
            target_type="finding",
            target_id=str(item["finding_id"]),
            status=status,
            reviewer=str(item.get("reviewer") or "").strip() or None,
            comment=str(item.get("comment") or "").strip() or None,
            waiver_reason=str(item.get("waiver_reason") or "").strip() or None,
            waiver_expires_at=str(item.get("waiver_expires_at") or "").strip() or None,
        )
        applied_findings.append(str(item["finding_id"]))
        last_summary = res["summary"]

    for item in data.get("requirements") or []:
        if not isinstance(item, dict) or not item.get("req_id"):
            continue
        status = str(item.get("status") or "pending").strip()
        if status == HumanReviewStatus.PENDING.value and not item.get("comment"):
            continue
        res = set_human_review_status(
            audit_results_path=results_file,
            target_type="requirement",
            target_id=str(item["req_id"]),
            status=status,
            reviewer=str(item.get("reviewer") or "").strip() or None,
            comment=str(item.get("comment") or "").strip() or None,
            waiver_reason=str(item.get("waiver_reason") or "").strip() or None,
            waiver_expires_at=str(item.get("waiver_expires_at") or "").strip() or None,
        )
        applied_requirements.append(str(item["req_id"]))
        last_summary = res["summary"]

    if last_summary is None:
        _, refreshed = _load_audit_results(results_file)
        last_summary = refreshed.summary.model_dump(mode="json")

    regenerated: dict[str, Any] = {}
    if regenerate_report:
        out_dir = Path(output_dir).expanduser().resolve() if output_dir else results_file.parent
        regenerated = generate_report(
            audit_results_path=results_file,
            output_dir=out_dir,
            source_path=source_path,
        ).get("generated_files", {})

    return {
        "applied_findings": applied_findings,
        "applied_requirements": applied_requirements,
        "summary": last_summary,
        "regenerated_files": regenerated,
    }
