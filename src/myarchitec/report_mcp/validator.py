"""Contrôle QA automatisé Phase 8 sur `audit-results.json` et les preuves associées."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
from pydantic import ValidationError

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.export_schemas import default_schemas_dir
from myarchitec.common.governance import (
    MIN_SIGNIFICANT_COVERAGE,
    compute_cat_verdict,
    evaluated_coverage,
    is_score_significant,
)
from myarchitec.common.labels import compute_maturity
from myarchitec.common.models import AuditResults
from myarchitec.common.redaction import contains_unredacted_secret

from .cross_validator import validate_dossier_consistency
from .evidence import get_evidence, verify_source_slice
from .requirements import load_requirements_catalog

__all__ = ["validate_results", "validate_dossier_consistency"]


def _add_error(
    errors: list[dict[str, Any]],
    code: str,
    message: str,
    context: dict[str, Any] | None = None,
) -> None:
    errors.append({"code": code, "message": message, "context": context or {}})


def validate_results(
    audit_results_path: str | Path,
    source_path: str | Path | None = None,
    referential_path: str | Path | None = None,
    output_dir: str | Path | None = None,
    rewrite_summary: bool = False,
) -> dict[str, Any]:
    """Exécute la batterie de vérifications bloquantes Phase 8 sur `audit-results.json`."""
    results_file = Path(audit_results_path).expanduser().resolve()
    if not results_file.exists() or not results_file.is_file():
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Fichier audit-results introuvable: '{results_file}'.",
        )

    raw_text = results_file.read_text(encoding="utf-8")
    errors: list[dict[str, Any]] = []
    warnings: list[str] = []

    secret_types = contains_unredacted_secret(raw_text)
    if secret_types:
        _add_error(
            errors,
            ErrorCode.SECRET_EXPOSURE_BLOCKED.value,
            f"Secret(s) non masqué(s) détecté(s) dans '{results_file.name}': {', '.join(secret_types)}.",
            {"secret_types": secret_types},
        )

    try:
        raw_json = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        _add_error(errors, ErrorCode.VALIDATION_FAILED.value, f"JSON invalide: {exc}")
        return {
            "valid": False,
            "errors": errors,
            "warnings": warnings,
            "checked_counts": {},
            "recalculated_summary": None,
        }

    schema_file = default_schemas_dir() / "audit-results.schema.json"
    if schema_file.exists():
        schema = json.loads(schema_file.read_text(encoding="utf-8"))
        try:
            jsonschema.validate(instance=raw_json, schema=schema)
        except jsonschema.ValidationError as exc:
            _add_error(
                errors,
                ErrorCode.VALIDATION_FAILED.value,
                f"Non-conformité JSON Schema: {exc.message}",
                {"path": list(exc.path)},
            )

    try:
        parsed = AuditResults.model_validate(raw_json)
    except ValidationError as exc:
        _add_error(
            errors,
            ErrorCode.VALIDATION_FAILED.value,
            f"Validation Pydantic échouée: {exc}",
        )
        return {
            "valid": False,
            "errors": errors,
            "warnings": warnings,
            "checked_counts": {},
            "recalculated_summary": None,
        }

    # Unicité des identifiants
    def _check_unique(items: list[str], label: str) -> set[str]:
        seen: set[str] = set()
        for item_id in items:
            if item_id in seen:
                _add_error(
                    errors,
                    ErrorCode.VALIDATION_FAILED.value,
                    f"Identifiant dupliqué ({label}): '{item_id}'.",
                )
            seen.add(item_id)
        return seen

    finding_ids = _check_unique([f.finding_id for f in parsed.findings], "finding_id")
    req_ids = _check_unique([c.req_id for c in parsed.compliance_matrix], "req_id")
    _check_unique([r.risk_id for r in parsed.risks], "risk_id")
    _check_unique([a.action_id for a in parsed.remediation_plan], "action_id")

    # Intégrité référentielle
    for entry in parsed.compliance_matrix:
        for fid in entry.finding_ids:
            if fid not in finding_ids:
                _add_error(
                    errors,
                    ErrorCode.VALIDATION_FAILED.value,
                    f"Exigence '{entry.req_id}' référence un constat inexistant '{fid}'.",
                )

    for finding in parsed.findings:
        for rid in finding.related_requirements:
            if rid not in req_ids:
                _add_error(
                    errors,
                    ErrorCode.VALIDATION_FAILED.value,
                    f"Constat '{finding.finding_id}' référence une exigence absente de la matrice: '{rid}'.",
                )

    for risk in parsed.risks:
        for fid in risk.related_findings:
            if fid not in finding_ids:
                _add_error(
                    errors,
                    ErrorCode.VALIDATION_FAILED.value,
                    f"Risque '{risk.risk_id}' référence un constat inexistant '{fid}'.",
                )

    for action in parsed.remediation_plan:
        for fid in action.related_findings:
            if fid not in finding_ids:
                _add_error(
                    errors,
                    ErrorCode.VALIDATION_FAILED.value,
                    f"Action '{action.action_id}' référence un constat inexistant '{fid}'.",
                )

    # Couverture du référentiel si fourni
    if referential_path is not None:
        cat_info = load_requirements_catalog(referential_path)
        expected_ids = {r["id"] for r in cat_info["catalog"]["requirements"]}
        missing = sorted(expected_ids - req_ids)
        if missing:
            _add_error(
                errors,
                ErrorCode.VALIDATION_FAILED.value,
                f"Exigences du référentiel absentes de compliance_matrix: {', '.join(missing)}.",
                {"missing_req_ids": missing},
            )

    # Recalcul déterministe de summary
    comp = compute_maturity(parsed.compliance_matrix, parsed.findings)
    recalculated_summary = {
        "overall_maturity": comp.overall_maturity.model_dump(mode="json"),
        "compliance_stats": comp.compliance_stats.model_dump(mode="json"),
        "findings_by_severity": comp.findings_by_severity.model_dump(mode="json"),
        "not_verifiable_rate": comp.not_verifiable_rate,
        "strengths": parsed.summary.strengths,
    }

    if rewrite_summary:
        raw_json["summary"] = recalculated_summary
        results_file.write_text(
            json.dumps(raw_json, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    else:
        current_summary = parsed.summary.model_dump(mode="json")
        for key in ("overall_maturity", "compliance_stats", "findings_by_severity", "not_verifiable_rate"):
            if current_summary[key] != recalculated_summary[key]:
                _add_error(
                    errors,
                    ErrorCode.VALIDATION_FAILED.value,
                    f"Incohérence dans summary.{key} : les compteurs ne correspondent pas aux données calculées.",
                    {"found": current_summary[key], "expected": recalculated_summary[key]},
                )

    # Avertissements de gouvernance (non bloquants) : couverture, porte CAT, pré-évaluation non revue
    cat = compute_cat_verdict(parsed.compliance_matrix)
    if cat.not_verifiable:
        warnings.append(
            f"Porte CAT non statuable : {len(cat.not_verifiable)} exigence(s) bloquante(s) non vérifiable(s) "
            f"({', '.join(e.req_id for e in cat.not_verifiable[:8])}{'…' if len(cat.not_verifiable) > 8 else ''})."
        )
    for entries, text in ((cat.unconfirmed, "conformité(s) automatique(s) sur une exigence bloquante, à confirmer par une personne"),
                          (cat.undated, "dérogation(s) sans date de fin sur une exigence bloquante"),
                          (cat.expired, "dérogation(s) expirée(s) sur une exigence bloquante")):
        if entries:
            warnings.append(f"Porte CAT : {len(entries)} {text} ({', '.join(e.req_id for e in entries[:8])}{'…' if len(entries) > 8 else ''}).")
    if not is_score_significant(comp.not_verifiable_rate, comp.compliance_stats.evaluable):
        coverage = evaluated_coverage(comp.not_verifiable_rate, comp.compliance_stats.evaluable)
        warnings.append(
            f"Couverture d'évaluation {coverage * 100:.0f} % < {MIN_SIGNIFICANT_COVERAGE * 100:.0f} % : "
            "score de maturité non significatif."
        )
    pending_auto = sum(
        1
        for e in parsed.compliance_matrix
        if e.origin == "deterministic"
        and e.status.value != "not_verifiable"
        and e.human_review.status.value == "pending"
    ) + sum(1 for f in parsed.findings if f.origin == "deterministic" and f.human_review.status.value == "pending")
    if pending_auto:
        warnings.append(
            f"{pending_auto} statut(s)/constat(s) issus de la pré-évaluation déterministe restent à confirmer "
            "(origin=deterministic, revue humaine en attente)."
        )

    # Vérification des preuves dans le repo source
    proofs_checked = 0
    if source_path is not None:
        src_root = Path(source_path).expanduser().resolve()
        for finding in parsed.findings:
            for proof in finding.proofs:
                proofs_checked += 1
                try:
                    verify_source_slice(
                        source_root=src_root,
                        rel_path=proof.path,
                        start_line=proof.start_line,
                        end_line=proof.end_line,
                        excerpt=proof.excerpt,
                    )
                except AuditError as exc:
                    _add_error(
                        errors,
                        exc.code.value,
                        f"[{finding.finding_id}] {exc.message}",
                        exc.details,
                    )

    # Vérification evidence_id si index présent
    if output_dir is not None:
        out_path = Path(output_dir).expanduser().resolve()
        ev_index = get_evidence(out_path)
        ev_ids = {item["evidence_id"] for item in ev_index["items"]}
        if ev_ids:
            for entry in parsed.compliance_matrix:
                for ev_ref in entry.evidence_refs:
                    if ev_ref.startswith("EV-") and ev_ref not in ev_ids:
                        warnings.append(
                            f"Référence '{ev_ref}' sur {entry.req_id} absente de evidence-index.json."
                        )

        overview_md = out_path / "architecture-overview.md"
        if overview_md.exists():
            md_secrets = contains_unredacted_secret(overview_md.read_text(encoding="utf-8"))
            if md_secrets:
                _add_error(
                    errors,
                    ErrorCode.SECRET_EXPOSURE_BLOCKED.value,
                    f"Secret(s) non masqué(s) détecté(s) dans '{overview_md.name}'.",
                    {"secret_types": md_secrets},
                )

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "checked_counts": {
            "requirements": len(parsed.compliance_matrix),
            "findings": len(parsed.findings),
            "proofs_verified": proofs_checked,
            "risks": len(parsed.risks),
            "remediation_actions": len(parsed.remediation_plan),
        },
        "recalculated_summary": recalculated_summary,
    }
