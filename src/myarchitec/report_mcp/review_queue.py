"""File d'instruction du Studio : exigences à instruire et indices AUTO à confirmer, décision par décision."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.governance import compute_cat_verdict, evaluated_coverage, format_score
from myarchitec.common.models import AuditResults, ComplianceStatus, HumanReview, HumanReviewStatus
from myarchitec.dat.models import FactQualification

from .examination import examination_text
from .spec_registry import find_spec_registry, load_spec_registry, save_spec_registry
from .state import _load_audit_results, set_compliance_entry, set_human_review_status

AUTO_TITLE_PREFIX = "[Indice automatique]"

_SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}

REQUIREMENT_DECISIONS = {
    "compliant": ComplianceStatus.COMPLIANT,
    "partially_compliant": ComplianceStatus.PARTIALLY_COMPLIANT,
    "non_compliant": ComplianceStatus.NON_COMPLIANT,
    "not_applicable": ComplianceStatus.NOT_APPLICABLE,
}


def _display_title(title: str) -> str:
    stripped = title.strip()
    if stripped.startswith(AUTO_TITLE_PREFIX):
        return stripped[len(AUTO_TITLE_PREFIX):].strip() or stripped
    return stripped


def _review_dict(review: Any) -> dict[str, Any]:
    return {
        "status": review.status.value,
        "reviewer": review.reviewer or "",
        "comment": review.waiver_reason or review.comment or "",
    }


def _queue_summary(results: AuditResults, items: list[dict[str, Any]]) -> dict[str, Any]:
    summary = results.summary
    score_val, score_lbl = format_score(summary)
    cat = compute_cat_verdict(results.compliance_matrix)
    stats = summary.compliance_stats
    return {
        "audit_id": results.audit_id,
        "project": results.metadata.project,
        "score": score_val,
        "score_label": score_lbl,
        "coverage_pct": round(evaluated_coverage(summary.not_verifiable_rate, stats.evaluable) * 100.0, 1),
        "cat_verdict": cat.verdict,
        "cat_level": cat.level,
        "cat_not_verifiable": len(cat.not_verifiable),
        "stats": stats.model_dump(mode="json"),
        "queue_total": len(items),
        "queue_done": sum(1 for it in items if it["done"]),
    }


def build_review_queue(
    audit_results_path: str | Path,
    spec_registry_path: str | Path | None = None,
) -> dict[str, Any]:
    """Construit la file d'instruction ordonnée : CAT d'abord, puis criticité, puis constats AUTO, puis specs."""
    results_file, results = _load_audit_results(audit_results_path)
    findings_by_id = {f.finding_id: f for f in results.findings}

    req_items: list[dict[str, Any]] = []
    for c in results.compliance_matrix:
        reviewed = c.human_review.status != HumanReviewStatus.PENDING
        is_nv = c.status == ComplianceStatus.NOT_VERIFIABLE
        is_auto = c.origin == "deterministic"
        if not (is_nv or is_auto or reviewed):
            continue
        linked = [
            {"finding_id": fid, "title": _display_title(findings_by_id[fid].title)}
            for fid in c.finding_ids
            if fid in findings_by_id
        ]
        req_items.append(
            {
                "kind": "requirement",
                "id": c.req_id,
                "title": c.requirement,
                "domain": c.domain,
                "gate": c.gate,
                "severity": c.severity.value,
                "status": c.status.value,
                "confidence": c.confidence.value,
                "origin": c.origin,
                "justification": c.justification,
                "evidence_refs": list(c.evidence_refs),
                "finding_ids": list(c.finding_ids),
                "linked_findings": linked,
                "tags": list(c.tags),
                "examination": examination_text(c.examination),
                "review": _review_dict(c.human_review),
                "done": reviewed,
            }
        )
    req_items.sort(
        key=lambda it: (
            0 if it["gate"] == "blocking_cat" else 1,
            0 if it["status"] == ComplianceStatus.NOT_VERIFIABLE.value else 1,
            _SEVERITY_RANK.get(it["severity"], 9),
            it["id"],
        )
    )

    finding_items: list[dict[str, Any]] = []
    for f in results.findings:
        if f.origin != "deterministic":
            continue
        finding_items.append(
            {
                "kind": "finding",
                "id": f.finding_id,
                "title": _display_title(f.title),
                "domain": f.domain,
                "severity": f.severity.value,
                "observation": f.observation,
                "examination": examination_text(f.examination, len(f.proofs)),
                "impact": f.impact,
                "recommendation": f.recommendation,
                "related_requirements": list(f.related_requirements),
                "proofs": [
                    {
                        "path": p.path,
                        "start_line": p.start_line,
                        "end_line": p.end_line,
                        "excerpt": p.excerpt,
                    }
                    for p in f.proofs[:3]
                ],
                "review": _review_dict(f.human_review),
                "done": f.human_review.status != HumanReviewStatus.PENDING,
            }
        )
    finding_items.sort(key=lambda it: (_SEVERITY_RANK.get(it["severity"], 9), it["id"]))

    resolved_spec_reg = (
        Path(spec_registry_path).expanduser().resolve()
        if spec_registry_path is not None
        else find_spec_registry(results_file.parent)
    )
    spec_items: list[dict[str, Any]] = []
    if resolved_spec_reg is not None and resolved_spec_reg.is_file():
        spec_reg = load_spec_registry(resolved_spec_reg)
        for sp in spec_reg.items:
            reviewed = sp.human_review.status != HumanReviewStatus.PENDING
            if not (sp.qualification == FactQualification.INFERRED or reviewed):
                continue
            spec_items.append(
                {
                    "kind": "spec_item",
                    "id": sp.id,
                    "title": sp.title,
                    "spec_type": sp.type.value,
                    "qualification": sp.qualification.value,
                    "confidence": sp.confidence.value,
                    "description": sp.description,
                    "sources": [s.model_dump(mode="json") for s in sp.sources[:3]],
                    "limits": list(sp.limits),
                    "review": _review_dict(sp.human_review),
                    "done": reviewed,
                }
            )
        spec_items.sort(key=lambda it: (0 if not it["done"] else 1, it["id"]))

    items = req_items + finding_items + spec_items
    return {
        "summary": _queue_summary(results, items),
        "items": items,
        "findings": [
            {"finding_id": f.finding_id, "title": _display_title(f.title), "severity": f.severity.value}
            for f in results.findings
        ],
    }


def apply_review_decision(
    audit_results_path: str | Path,
    payload: dict[str, Any],
    spec_registry_path: str | Path | None = None,
) -> dict[str, Any]:
    """Enregistre une décision d'instruction dans `audit-results.json` puis renvoie la file à jour.

    - exigence : `compliant | partially_compliant | non_compliant | not_applicable` (statut instruit,
      origine `auditor`, revue humaine validée) ou `confirm` (pré-évaluation AUTO acceptée telle quelle) ;
    - constat AUTO : `confirm` (revue validée) ou `dismiss` (contesté, motif obligatoire).
    """
    kind = str(payload.get("kind") or "").strip()
    target_id = str(payload.get("id") or "").strip()
    decision = str(payload.get("decision") or "").strip()
    reviewer = str(payload.get("reviewer") or "").strip() or None
    note = str(payload.get("justification") or "").strip()
    if not target_id:
        raise AuditError(ErrorCode.VALIDATION_FAILED, "Identifiant manquant.")

    if kind == "requirement":
        _, results = _load_audit_results(audit_results_path)
        entry = next((c for c in results.compliance_matrix if c.req_id == target_id), None)
        if entry is None:
            raise AuditError(ErrorCode.VALIDATION_FAILED, f"Exigence '{target_id}' introuvable.")
        if decision == "confirm":
            set_human_review_status(
                audit_results_path=audit_results_path,
                target_type="requirement",
                target_id=target_id,
                status=HumanReviewStatus.VALIDATED.value,
                reviewer=reviewer,
                comment=note or "Pré-évaluation automatique confirmée.",
            )
        elif decision in REQUIREMENT_DECISIONS:
            if not note:
                raise AuditError(ErrorCode.VALIDATION_FAILED, "Une justification est obligatoire pour instruire une exigence.")
            new_status = REQUIREMENT_DECISIONS[decision]
            raw_ids = payload.get("finding_ids")
            finding_ids = [str(x) for x in raw_ids] if isinstance(raw_ids, list) else list(entry.finding_ids)
            if new_status in (ComplianceStatus.NON_COMPLIANT, ComplianceStatus.PARTIALLY_COMPLIANT) and not finding_ids:
                raise AuditError(
                    ErrorCode.VALIDATION_FAILED,
                    "Un statut non conforme ou partiel doit référencer au moins un constat : "
                    "sélectionnez un constat existant ou créez-le d'abord (upsert_finding).",
                )
            confidence = str(payload.get("confidence") or "medium").strip()
            set_compliance_entry(
                audit_results_path=audit_results_path,
                req_id=target_id,
                status=new_status.value,
                confidence=confidence,
                justification=note,
                finding_ids=finding_ids,
                human_review={
                    "status": HumanReviewStatus.VALIDATED.value,
                    "reviewer": reviewer,
                    "reviewed_at": datetime.now(timezone.utc).isoformat(),
                    "comment": note,
                },
            )
        else:
            raise AuditError(ErrorCode.VALIDATION_FAILED, f"Décision inconnue pour une exigence : '{decision}'.")
    elif kind == "finding":
        if decision == "confirm":
            status = HumanReviewStatus.VALIDATED.value
        elif decision == "dismiss":
            if not note:
                raise AuditError(ErrorCode.VALIDATION_FAILED, "Indiquez pourquoi l'indice est écarté (faux positif, contexte…).")
            status = HumanReviewStatus.CONTESTED.value
        else:
            raise AuditError(ErrorCode.VALIDATION_FAILED, f"Décision inconnue pour un constat : '{decision}'.")
        set_human_review_status(
            audit_results_path=audit_results_path,
            target_type="finding",
            target_id=target_id,
            status=status,
            reviewer=reviewer,
            comment=note or None,
        )
    elif kind == "spec_item":
        results_file, _ = _load_audit_results(audit_results_path)
        resolved_spec_reg = (
            Path(spec_registry_path).expanduser().resolve()
            if spec_registry_path is not None
            else find_spec_registry(results_file.parent)
        )
        if resolved_spec_reg is None or not resolved_spec_reg.is_file():
            raise AuditError(ErrorCode.VALIDATION_FAILED, "Aucun fichier spec-registry.json trouvé.")
        spec_reg = load_spec_registry(resolved_spec_reg)
        idx = next((i for i, sp in enumerate(spec_reg.items) if sp.id == target_id), None)
        if idx is None:
            raise AuditError(ErrorCode.VALIDATION_FAILED, f"Élément de spécification '{target_id}' introuvable.")
        if decision == "confirm":
            new_status = HumanReviewStatus.VALIDATED
        elif decision == "dismiss":
            if not note:
                raise AuditError(
                    ErrorCode.VALIDATION_FAILED,
                    "Une justification est obligatoire pour rejeter une règle/spécification inférée.",
                )
            new_status = HumanReviewStatus.CONTESTED
        else:
            raise AuditError(ErrorCode.VALIDATION_FAILED, f"Décision inconnue pour une spécification : '{decision}'.")
        updated_items = list(spec_reg.items)
        updated_items[idx] = updated_items[idx].model_copy(
            update={
                "human_review": HumanReview(
                    status=new_status,
                    reviewer=reviewer,
                    reviewed_at=datetime.now(timezone.utc),
                    comment=note or None,
                )
            }
        )
        save_spec_registry(spec_reg.model_copy(update={"items": updated_items}), resolved_spec_reg)
    else:
        raise AuditError(ErrorCode.VALIDATION_FAILED, f"Type de cible inconnu : '{kind}'.")

    return build_review_queue(audit_results_path, spec_registry_path=spec_registry_path)
