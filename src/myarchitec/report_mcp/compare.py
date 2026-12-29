"""Comparaison reproductible entre deux audits (`baseline` vs `current`)."""

from __future__ import annotations

from collections.abc import Sequence
import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.governance import is_score_significant
from myarchitec.common.labels import display_finding_title
from myarchitec.common.governance import is_open_finding
from myarchitec.common.models import AuditResults, ComplianceStatus, HumanReviewStatus

STATUS_RANK: dict[ComplianceStatus, int] = {
    ComplianceStatus.NON_COMPLIANT: 0,
    ComplianceStatus.PARTIALLY_COMPLIANT: 1,
    ComplianceStatus.COMPLIANT: 2,
}


def _load_results(path: str | Path, label: str) -> AuditResults:
    target = Path(path).expanduser().resolve()
    if not target.exists() or not target.is_file():
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Fichier {label} introuvable: '{target}'.",
            {"path": str(target)},
        )
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        return AuditResults.model_validate(raw)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Fichier {label} invalide '{target}': {exc}",
        ) from exc


def compare_audit_results(
    baseline_results_path: str | Path,
    current_results_path: str | Path,
) -> dict[str, Any]:
    """Compare deux `audit-results.json` en distinguant les changements réels de périmètre/méthode."""
    base = _load_results(baseline_results_path, "baseline")
    curr = _load_results(current_results_path, "current")

    warnings: list[str] = []
    if base.metadata.repository != curr.metadata.repository:
        warnings.append(
            f"Repository différent ({base.metadata.repository} vs {curr.metadata.repository})."
        )
    if (
        base.metadata.referential != curr.metadata.referential
        or base.metadata.referential_version != curr.metadata.referential_version
    ):
        warnings.append(
            "Référentiel ou version différent(e) : "
            f"{base.metadata.referential} v{base.metadata.referential_version} vs "
            f"{curr.metadata.referential} v{curr.metadata.referential_version}."
        )
    if base.metadata.sampling.is_sampled != curr.metadata.sampling.is_sampled:
        warnings.append(
            "Changement de méthode d'échantillonnage entre les deux audits "
            f"(baseline={base.metadata.sampling.is_sampled}, current={curr.metadata.sampling.is_sampled})."
        )
    base_sig = is_score_significant(base.summary.not_verifiable_rate, base.summary.compliance_stats.evaluable)
    curr_sig = is_score_significant(curr.summary.not_verifiable_rate, curr.summary.compliance_stats.evaluable)
    if base_sig != curr_sig:
        warnings.append(
            "Significativité de couverture différente entre les deux audits "
            f"(baseline significatif={base_sig}, current significatif={curr_sig})."
        )
    nv_delta = round(curr.summary.not_verifiable_rate - base.summary.not_verifiable_rate, 4)
    if abs(nv_delta) > 0.15:
        warnings.append(
            f"Écart important du taux d'exigences non vérifiables ({nv_delta * 100:+.1f} pts) : "
            "le delta de score reflète en partie l'évolution de la couverture."
        )

    b_mat = base.summary.overall_maturity
    c_mat = curr.summary.overall_maturity
    maturity_delta = {
        "baseline_score": b_mat.score_0_100,
        "current_score": c_mat.score_0_100,
        "score_delta": round(c_mat.score_0_100 - b_mat.score_0_100, 1),
        "baseline_level": b_mat.level.value,
        "current_level": c_mat.level.value,
        "not_verifiable_rate_delta": round(
            curr.summary.not_verifiable_rate - base.summary.not_verifiable_rate, 4
        ),
    }

    base_reqs = {e.req_id: e for e in base.compliance_matrix}
    curr_reqs = {e.req_id: e for e in curr.compliance_matrix}
    all_req_ids = sorted(set(base_reqs) | set(curr_reqs))

    req_diff: dict[str, list[dict[str, Any]]] = {
        "improved": [],
        "regressed": [],
        "unchanged": [],
        "status_changed_non_comparable": [],
        "added": [],
        "removed": [],
    }

    for req_id in all_req_ids:
        b_entry = base_reqs.get(req_id)
        c_entry = curr_reqs.get(req_id)
        if b_entry is None and c_entry is not None:
            req_diff["added"].append({"req_id": req_id, "current_status": c_entry.status.value})
            continue
        if c_entry is None and b_entry is not None:
            req_diff["removed"].append({"req_id": req_id, "baseline_status": b_entry.status.value})
            continue
        assert b_entry is not None and c_entry is not None

        if b_entry.status == c_entry.status:
            req_diff["unchanged"].append({"req_id": req_id, "status": c_entry.status.value})
        elif b_entry.status in STATUS_RANK and c_entry.status in STATUS_RANK:
            item = {
                "req_id": req_id,
                "baseline_status": b_entry.status.value,
                "current_status": c_entry.status.value,
            }
            if STATUS_RANK[c_entry.status] > STATUS_RANK[b_entry.status]:
                req_diff["improved"].append(item)
            else:
                req_diff["regressed"].append(item)
        else:
            req_diff["status_changed_non_comparable"].append(
                {
                    "req_id": req_id,
                    "baseline_status": b_entry.status.value,
                    "current_status": c_entry.status.value,
                }
            )

    def _finding_key(f) -> str:
        norm_title = display_finding_title(f.title).strip().lower()
        reqs = ",".join(sorted(f.related_requirements))
        return f"{f.domain}::{reqs}::{norm_title}"

    base_findings = {_finding_key(f): f for f in base.findings}
    curr_findings = {_finding_key(f): f for f in curr.findings}

    resolved: list[dict[str, Any]] = []
    new_findings: list[dict[str, Any]] = []
    persisting: list[dict[str, Any]] = []
    waived_or_contested: list[dict[str, Any]] = []

    for key, bf in sorted(base_findings.items()):
        if key not in curr_findings:
            resolved.append(
                {
                    "finding_id": bf.finding_id,
                    "title": bf.title,
                    "severity": bf.severity.value,
                }
            )

    for key, cf in sorted(curr_findings.items()):
        if cf.human_review.status in (HumanReviewStatus.WAIVED, HumanReviewStatus.CONTESTED):
            waived_or_contested.append(
                {
                    "finding_id": cf.finding_id,
                    "title": cf.title,
                    "review_status": cf.human_review.status.value,
                }
            )
        if key not in base_findings:
            new_findings.append(
                {
                    "finding_id": cf.finding_id,
                    "title": cf.title,
                    "severity": cf.severity.value,
                }
            )
        else:
            bf = base_findings[key]
            persisting.append(
                {
                    "finding_id": cf.finding_id,
                    "baseline_finding_id": bf.finding_id,
                    "title": cf.title,
                    "severity": cf.severity.value,
                    "baseline_severity": bf.severity.value,
                    "severity_changed": cf.severity != bf.severity,
                    "review_changed": cf.human_review.status != bf.human_review.status,
                }
            )

    return {
        "baseline": {
            "audit_id": base.audit_id,
            "commit": base.metadata.commit,
            "audit_date": base.metadata.audit_date.isoformat(),
        },
        "current": {
            "audit_id": curr.audit_id,
            "commit": curr.metadata.commit,
            "audit_date": curr.metadata.audit_date.isoformat(),
        },
        "comparable": len(warnings) == 0,
        "comparability_warnings": warnings,
        "maturity_delta": maturity_delta,
        "requirements_diff": req_diff,
        "findings_diff": {
            "resolved": resolved,
            "new": new_findings,
            "persisting": persisting,
            "waived_or_contested": waived_or_contested,
        },
    }


def compare_with_documentation_impact(
    repo_path: str | Path,
    baseline_dir: str | Path,
    *,
    base_ref: str | None = None,
    head_ref: str = "HEAD",
    current_audit_results_path: str | Path | None = None,
    current_dat_knowledge_path: str | Path | None = None,
    apply_stale: bool = False,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Combine la comparaison d'audits/DAT avec le calcul d'impact documentaire (`STALE`)."""
    from .doc_impact import compute_documentation_impact

    return compute_documentation_impact(
        repo_path=repo_path,
        baseline_dir=baseline_dir,
        base_ref=base_ref,
        head_ref=head_ref,
        current_audit_results_path=current_audit_results_path,
        current_dat_knowledge_path=current_dat_knowledge_path,
        apply_stale=apply_stale,
        output_dir=output_dir,
    )


def build_audit_timeline(results_paths: Sequence[str | Path]) -> dict[str, Any]:
    """Construit une série temporelle reproductible sur N fichiers `audit-results.json` ordonnés."""
    if not results_paths:
        raise AuditError(ErrorCode.VALIDATION_FAILED, "Au moins un fichier audit-results.json est requis.")
    loaded: list[tuple[Path, AuditResults]] = [
        (Path(p).expanduser().resolve(), _load_results(p, f"snapshot[{idx}]"))
        for idx, p in enumerate(results_paths)
    ]
    loaded.sort(key=lambda pair: (pair[1].metadata.audit_date.isoformat(), pair[1].audit_id))

    points: list[dict[str, Any]] = []
    for path, res in loaded:
        open_p0_p1 = sum(
            1
            for f in res.findings
            if f.severity.value in ("critical", "high") and is_open_finding(f)
        )
        points.append(
            {
                "path": str(path),
                "audit_id": res.audit_id,
                "project": res.metadata.project,
                "project_slug": res.metadata.project_slug,
                "audit_date": res.metadata.audit_date.isoformat(),
                "commit": res.metadata.commit,
                "maturity_score": res.summary.overall_maturity.score_0_100,
                "maturity_level": res.summary.overall_maturity.level.value,
                "open_p0_p1_findings": open_p0_p1,
                "findings_total": len(res.findings),
                "not_verifiable_rate": res.summary.not_verifiable_rate,
            }
        )

    step_deltas: list[dict[str, Any]] = []
    for idx in range(1, len(loaded)):
        prev_path, _ = loaded[idx - 1]
        curr_path, _ = loaded[idx]
        step_deltas.append(compare_audit_results(prev_path, curr_path))

    first, latest = points[0], points[-1]
    return {
        "snapshots_count": len(points),
        "project": latest["project"],
        "project_slug": latest["project_slug"],
        "points": points,
        "step_deltas": step_deltas,
        "overall_score_delta": round(latest["maturity_score"] - first["maturity_score"], 1),
        "overall_p0_p1_delta": latest["open_p0_p1_findings"] - first["open_p0_p1_findings"],
    }
