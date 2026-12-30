"""Gestion et vérification des preuves d'audit dans `audit-output/evidence/`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.exclusions import ensure_within_root
from myarchitec.common.models import EvidenceRecord, EvidenceType
from myarchitec.common.pagination import paginate_items
from myarchitec.common.redaction import HIDDEN_VALUE, redact_text
from myarchitec.common.workspace import prepare_output_dir

from .spec_registry import find_spec_registry, load_spec_registry


def _index_path(output_dir: Path) -> Path:
    return output_dir / "evidence" / "evidence-index.json"


def _load_index(output_dir: Path) -> list[dict[str, Any]]:
    idx_file = _index_path(output_dir)
    if not idx_file.exists():
        return []
    try:
        data = json.loads(idx_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Index des preuves corrompu '{idx_file}': {exc}",
        ) from exc
    return data if isinstance(data, list) else []


def _normalize_excerpt(text: str) -> str:
    return "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").strip().splitlines())


def verify_source_slice(
    source_root: Path,
    rel_path: str,
    start_line: int | None,
    end_line: int | None,
    excerpt: str | None,
) -> None:
    """Vérifie qu'une référence source existe et correspond au contenu réel (après rédaction)."""
    target = ensure_within_root(source_root, source_root / rel_path)
    if not target.exists() or not target.is_file():
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Preuve invalide : fichier introuvable '{rel_path}' dans '{source_root}'.",
            {"path": rel_path},
        )

    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    if start_line is not None:
        effective_end = end_line if end_line is not None else start_line
        if start_line < 1 or effective_end > len(lines):
            raise AuditError(
                ErrorCode.VALIDATION_FAILED,
                f"Plage de lignes invalide {start_line}-{effective_end} pour '{rel_path}' ({len(lines)} lignes).",
                {"path": rel_path, "start_line": start_line, "end_line": effective_end, "total_lines": len(lines)},
            )
        if excerpt is not None:
            excerpt = excerpt.split(HIDDEN_VALUE)[0]  # la valeur masquée n'est pas comparée, ce qui la précède l'est
            actual_slice = "\n".join(lines[start_line - 1 : effective_end])
            redacted_actual = redact_text(actual_slice).text
            redacted_expected = redact_text(excerpt).text
            norm_actual = _normalize_excerpt(redacted_actual)
            norm_expected = _normalize_excerpt(redacted_expected)
            if norm_expected and norm_expected not in norm_actual and norm_actual != norm_expected:
                raise AuditError(
                    ErrorCode.VALIDATION_FAILED,
                    f"L'extrait de preuve pour '{rel_path}:{start_line}-{effective_end}' ne correspond pas au fichier.",
                    {"path": rel_path, "start_line": start_line, "end_line": effective_end},
                )
    elif excerpt is not None:
        full_redacted = _normalize_excerpt(redact_text("\n".join(lines)).text)
        expected_redacted = _normalize_excerpt(redact_text(excerpt).text)
        if expected_redacted and expected_redacted not in full_redacted:
            raise AuditError(
                ErrorCode.VALIDATION_FAILED,
                f"L'extrait de preuve pour '{rel_path}' est introuvable dans le fichier.",
                {"path": rel_path},
            )


def record_evidence(
    output_dir: str | Path,
    evidence: dict[str, Any],
    source_path: str | Path | None = None,
    verify_source: bool = True,
) -> dict[str, Any]:
    """Valide, masque et enregistre une preuve dans `<output_dir>/evidence/evidence-index.json`."""
    out = prepare_output_dir(Path(output_dir))
    payload = dict(evidence)

    total_redactions = int(payload.get("redaction_count") or 0)
    for field in ("excerpt", "command"):
        if isinstance(payload.get(field), str) and payload[field]:
            res = redact_text(payload[field])
            payload[field] = res.text
            total_redactions += res.redaction_count
    payload["redacted"] = True
    payload["redaction_count"] = total_redactions

    try:
        record = EvidenceRecord.model_validate(payload)
    except ValidationError as exc:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Preuve non conforme au schéma: {exc}",
        ) from exc

    if (
        verify_source
        and source_path is not None
        and record.path
        and record.type in (EvidenceType.SOURCE_REFERENCE, EvidenceType.CONFIG_REFERENCE)
    ):
        verify_source_slice(
            source_root=Path(source_path).resolve(),
            rel_path=record.path,
            start_line=record.start_line,
            end_line=record.end_line,
            excerpt=record.excerpt,
        )

    entries = _load_index(out)
    serialized = record.model_dump(mode="json")
    updated = False
    for idx, existing in enumerate(entries):
        if existing.get("evidence_id") == record.evidence_id:
            entries[idx] = serialized
            updated = True
            break
    if not updated:
        entries.append(serialized)

    _index_path(out).write_text(
        json.dumps(entries, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return serialized


def get_evidence(
    output_dir: str | Path,
    evidence_id: str | None = None,
    evidence_type: str | None = None,
    path_contains: str | None = None,
    req_id: str | None = None,
    rule_id: str | None = None,
    cursor: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Lit et filtre les preuves archivées (avec filtres `req_id`, `rule_id` et pagination optionnelle)."""
    out = Path(output_dir).expanduser().resolve()
    entries = _load_index(out)

    req_context: dict[str, Any] | None = None
    allowed_ev_ids: set[str] | None = None
    if req_id:
        audit_file = out / "audit-results.json"
        if audit_file.is_file():
            audit_raw = json.loads(audit_file.read_text(encoding="utf-8"))
            entry = next(
                (c for c in (audit_raw.get("compliance_matrix") or []) if c.get("req_id") == req_id),
                None,
            )
            if entry is not None:
                allowed_ev_ids = set(entry.get("evidence_refs") or [])
                findings_by_id = {f.get("finding_id"): f for f in (audit_raw.get("findings") or [])}
                proofs_list: list[dict[str, Any]] = []
                for fid in entry.get("finding_ids") or []:
                    f = findings_by_id.get(fid)
                    if not f:
                        continue
                    for p in f.get("proofs") or []:
                        if p.get("evidence_id"):
                            allowed_ev_ids.add(str(p["evidence_id"]))
                        proofs_list.append({"finding_id": fid, **p})
                req_context = {
                    "req_id": req_id,
                    "status": entry.get("status"),
                    "confidence": entry.get("confidence"),
                    "justification": entry.get("justification"),
                    "finding_ids": entry.get("finding_ids") or [],
                    "proofs": proofs_list,
                }
            else:
                allowed_ev_ids = set()

    rule_context: dict[str, Any] | None = None
    if rule_id:
        reg_file = find_spec_registry(out)
        if reg_file is not None:
            reg = load_spec_registry(reg_file)
            sp = next((it for it in reg.items if it.id == rule_id), None)
            if sp is not None:
                rule_context = {
                    "rule_id": sp.id,
                    "type": sp.type.value,
                    "title": sp.title,
                    "qualification": sp.qualification.value,
                    "confidence": sp.confidence.value,
                    "sources": [s.model_dump(mode="json") for s in sp.sources],
                    "limits": list(sp.limits),
                    "human_review": sp.human_review.model_dump(mode="json"),
                }

    filtered: list[dict[str, Any]] = []
    for item in entries:
        if evidence_id and item.get("evidence_id") != evidence_id:
            continue
        if allowed_ev_ids is not None and item.get("evidence_id") not in allowed_ev_ids:
            continue
        if evidence_type and item.get("type") != evidence_type:
            continue
        if path_contains and path_contains not in (item.get("path") or ""):
            continue
        filtered.append(item)

    result: dict[str, Any]
    if cursor is not None or limit is not None:
        page = paginate_items(filtered, cursor=cursor, limit=limit or 50)
        result = {
            "count": len(page["items"]),
            "total": page["total"],
            "items": page["items"],
            "next_cursor": page["next_cursor"],
            "has_more": page["has_more"],
        }
    else:
        result = {"count": len(filtered), "items": filtered}

    if req_context is not None:
        result["requirement"] = req_context
    if rule_context is not None:
        result["rule"] = rule_context
    return result
