"""Registre typé des spécifications (`spec-registry.json`), empreintes stables (`fingerprint`) et réconciliation d'IDs."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
import hashlib
import json
from pathlib import Path
import re
from typing import Any
import unicodedata

from pydantic import ValidationError

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.graph_models import (
    SPEC_REGISTRY_SCHEMA_VERSION,
    SpecExtractionMeta,
    SpecExtractionMethod,
    SpecItemRecord,
    SpecItemType,
    SpecRegistry,
    SpecSourceAnchor,
)
from myarchitec.common.models import Confidence, HumanReview, HumanReviewStatus
from myarchitec.common.redaction import contains_unredacted_secret, redact_text
from myarchitec.dat.models import FactQualification

_EVIDENCE_REF_RE = re.compile(r"`?([^`:\s][^`:]*?):(\d+)(?:-(\d+))?`?")
_ID_SUFFIX_RE = re.compile(r"^([A-Z]+)-(\d+)$")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9-]+")

_PREFIX_BY_TYPE: dict[SpecItemType, str] = {
    SpecItemType.FEATURE: "FEAT",
    SpecItemType.USE_CASE: "UC",
    SpecItemType.BUSINESS_RULE: "RG",
    SpecItemType.NFR: "NFR",
}


def normalize_intent_text(text: str) -> str:
    """Normalise un libellé/intention pour un calcul d'empreinte insensible aux variations de forme."""
    raw = unicodedata.normalize("NFKD", str(text or ""))
    ascii_only = "".join(ch for ch in raw if not unicodedata.combining(ch))
    cleaned = _NON_ALNUM_RE.sub(" ", ascii_only.lower()).strip()
    return cleaned


def _slugify(raw: str) -> str:
    norm = normalize_intent_text(raw).replace(" ", "-")
    slug = _SLUG_CLEAN_RE.sub("-", norm).strip("-")
    return slug or "project"


def compute_spec_fingerprint(
    item_type: SpecItemType | str,
    symbol: str | None,
    intent: str,
    *,
    fallback_key: str = "",
) -> str:
    """Calcule un `fingerprint` déterministe (`sha256:...`) indépendant du chemin de fichier et des lignes."""
    type_str = item_type.value if isinstance(item_type, SpecItemType) else str(item_type).strip().lower()
    norm_symbol = normalize_intent_text(symbol or "")
    norm_intent = normalize_intent_text(intent or "")
    if not norm_symbol and not norm_intent:
        norm_intent = normalize_intent_text(fallback_key)
    canonical = f"{type_str}|{norm_symbol}|{norm_intent}"
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def parse_evidence_ref(
    ref: str,
    *,
    symbol: str | None = None,
    commit: str | None = None,
) -> SpecSourceAnchor | None:
    """Parse une référence `` `path/to/file.ext:10-20` `` en `SpecSourceAnchor`."""
    text = str(ref or "").strip()
    if not text or text == "-":
        return None
    match = _EVIDENCE_REF_RE.search(text)
    if not match:
        return None
    file_path = match.group(1).strip().replace("\\", "/")
    start_line = int(match.group(2))
    end_line = int(match.group(3)) if match.group(3) else start_line
    if start_line < 1:
        start_line = 1
    if end_line < start_line:
        end_line = start_line
    clean_commit = commit if commit and commit != "N/A" else None
    return SpecSourceAnchor(
        file=file_path,
        symbol=symbol or None,
        start_line=start_line,
        end_line=end_line,
        commit=clean_commit,
    )


def _extract_primary_symbol(item: SpecItemRecord) -> str | None:
    for src in item.sources:
        if src.symbol and src.symbol.strip():
            return normalize_intent_text(src.symbol)
    for anchor in item.extraction.deterministic_anchors:
        if anchor and anchor.strip():
            return normalize_intent_text(anchor)
    return None


def _parse_id_number(item_id: str) -> tuple[str, int] | None:
    m = _ID_SUFFIX_RE.match(item_id.strip())
    if not m:
        return None
    return m.group(1), int(m.group(2))


def reconcile_spec_items(
    previous_items: Sequence[SpecItemRecord],
    current_items: Sequence[SpecItemRecord],
) -> tuple[list[SpecItemRecord], dict[str, Any]]:
    """Réconcilie les IDs d'une nouvelle extraction avec le registre précédent sans jamais réutiliser un ID retiré."""
    prev_by_id: dict[str, SpecItemRecord] = {item.id: item for item in previous_items}
    max_num_by_prefix: dict[str, int] = {}
    for prev in previous_items:
        parsed = _parse_id_number(prev.id)
        if parsed:
            pref, num = parsed
            max_num_by_prefix[pref] = max(max_num_by_prefix.get(pref, 0), num)

    matched_prev_ids: set[str] = set()
    assigned_by_index: dict[int, tuple[SpecItemRecord, str]] = {}

    # 1. Passe exacte sur le fingerprint
    prev_by_fp: dict[str, list[SpecItemRecord]] = {}
    for prev in previous_items:
        prev_by_fp.setdefault(prev.fingerprint, []).append(prev)

    for idx, curr in enumerate(current_items):
        candidates = [p for p in prev_by_fp.get(curr.fingerprint, []) if p.id not in matched_prev_ids]
        if candidates:
            chosen = candidates[0]
            matched_prev_ids.add(chosen.id)
            assigned_by_index[idx] = (chosen, "fingerprint")

    # 2. Passe secondaire sur (type, symbole normalisé) unique
    unmatched_prev_by_sym: dict[tuple[SpecItemType, str], list[SpecItemRecord]] = {}
    for prev in previous_items:
        if prev.id in matched_prev_ids:
            continue
        sym = _extract_primary_symbol(prev)
        if sym:
            unmatched_prev_by_sym.setdefault((prev.type, sym), []).append(prev)

    unmatched_curr_by_sym: dict[tuple[SpecItemType, str], list[int]] = {}
    for idx, curr in enumerate(current_items):
        if idx in assigned_by_index:
            continue
        sym = _extract_primary_symbol(curr)
        if sym:
            unmatched_curr_by_sym.setdefault((curr.type, sym), []).append(idx)

    for key, curr_indices in unmatched_curr_by_sym.items():
        prev_cands = [p for p in unmatched_prev_by_sym.get(key, []) if p.id not in matched_prev_ids]
        if len(curr_indices) == 1 and len(prev_cands) == 1:
            chosen = prev_cands[0]
            matched_prev_ids.add(chosen.id)
            assigned_by_index[curr_indices[0]] = (chosen, "symbol")

    # 3. Assemblage final et attribution des nouveaux IDs au-delà du maximum historique
    used_ids: set[str] = set(matched_prev_ids)
    reconciled: list[SpecItemRecord] = []
    preserved_ids: list[str] = []
    new_ids: list[str] = []
    by_fp: list[str] = []
    by_sym: list[str] = []

    for idx, curr in enumerate(current_items):
        if idx in assigned_by_index:
            prev, via = assigned_by_index[idx]
            review = (
                prev.human_review
                if curr.human_review.status == HumanReviewStatus.PENDING
                and prev.human_review.status != HumanReviewStatus.PENDING
                else curr.human_review
            )
            updated = curr.model_copy(update={"id": prev.id, "human_review": review})
            reconciled.append(updated)
            preserved_ids.append(prev.id)
            if via == "fingerprint":
                by_fp.append(prev.id)
            else:
                by_sym.append(prev.id)
            continue

        prefix = _PREFIX_BY_TYPE.get(curr.type, "SPEC")
        parsed_curr = _parse_id_number(curr.id)
        if not previous_items and curr.id not in used_ids:
            new_id = curr.id
            if parsed_curr:
                pref, num = parsed_curr
                max_num_by_prefix[pref] = max(max_num_by_prefix.get(pref, 0), num)
        else:
            next_num = max_num_by_prefix.get(prefix, 0) + 1
            new_id = f"{prefix}-{next_num:03d}"
            while new_id in used_ids or new_id in prev_by_id:
                next_num += 1
                new_id = f"{prefix}-{next_num:03d}"
            max_num_by_prefix[prefix] = next_num

        used_ids.add(new_id)
        reconciled.append(curr.model_copy(update={"id": new_id}))
        new_ids.append(new_id)

    retired_ids = [prev.id for prev in previous_items if prev.id not in matched_prev_ids]
    report = {
        "preserved_ids": preserved_ids,
        "new_ids": new_ids,
        "retired_ids": retired_ids,
        "reconciled_by_fingerprint": by_fp,
        "reconciled_by_symbol": by_sym,
    }
    return reconciled, report


def _qualification_from_info_level(raw_level: str | None) -> tuple[FactQualification, Confidence]:
    level = str(raw_level or "fact").strip().lower()
    if level == "fact":
        return FactQualification.OBSERVED, Confidence.HIGH
    if level == "hypothesis":
        return FactQualification.INFERRED, Confidence.LOW
    return FactQualification.INFERRED, Confidence.MEDIUM


def _anchors_from_raw(
    raw_item: dict[str, Any],
    *,
    symbol: str | None,
    commit: str | None,
) -> list[SpecSourceAnchor]:
    anchors: list[SpecSourceAnchor] = []
    seen: set[tuple[str, int, int]] = set()
    clean_commit = commit if commit and commit != "N/A" else None

    for raw_anchor in raw_item.get("source_anchors") or []:
        if not isinstance(raw_anchor, dict) or not raw_anchor.get("file"):
            continue
        start_line = max(1, int(raw_anchor.get("start_line") or 1))
        end_line = max(start_line, int(raw_anchor.get("end_line") or start_line))
        fpath = str(raw_anchor["file"]).strip().replace("\\", "/")
        key = (fpath, start_line, end_line)
        if key in seen:
            continue
        seen.add(key)
        anchors.append(
            SpecSourceAnchor(
                file=fpath,
                symbol=str(raw_anchor.get("symbol") or symbol or "").strip() or None,
                start_line=start_line,
                end_line=end_line,
                commit=str(raw_anchor.get("commit") or clean_commit or "").strip() or None,
            )
        )

    ev_field = raw_item.get("evidence")
    ev_list = ev_field if isinstance(ev_field, list) else ([ev_field] if ev_field else [])
    for ev in ev_list:
        parsed = parse_evidence_ref(str(ev), symbol=symbol, commit=clean_commit)
        if parsed is None:
            continue
        key = (parsed.file, parsed.start_line, parsed.end_line)
        if key in seen:
            continue
        seen.add(key)
        anchors.append(parsed)

    return anchors


def _human_review_from_raw(raw_item: dict[str, Any]) -> HumanReview:
    raw_hr = raw_item.get("human_review")
    if isinstance(raw_hr, dict):
        try:
            return HumanReview.model_validate(raw_hr)
        except ValidationError:
            pass
    return HumanReview()


def build_spec_registry_from_draft(
    draft: dict[str, Any],
    *,
    previous_registry: SpecRegistry | None = None,
    project_slug: str | None = None,
) -> tuple[SpecRegistry, dict[str, Any]]:
    """Construit un `SpecRegistry` typé depuis `spec_data` et réconcilie les IDs si un registre précédent existe."""
    project_name = str(draft.get("project_name") or "Projet").strip() or "Projet"
    slug = project_slug or _slugify(project_name)
    raw_commit = str(draft.get("commit") or "").strip()
    commit = raw_commit if raw_commit and raw_commit != "N/A" else None
    generated_at = str(draft.get("generated_at") or date.today().isoformat())

    default_components = [
        str(app.get("name") or app.get("id")).strip()
        for app in (draft.get("applications") or [])
        if isinstance(app, dict) and (app.get("name") or app.get("id"))
    ]

    items: list[SpecItemRecord] = []

    # 1. Domaines / fonctionnalités FEAT-*
    for idx, raw in enumerate(draft.get("functional_domains") or [], start=1):
        if not isinstance(raw, dict):
            continue
        item_id = str(raw.get("id") or f"FEAT-{idx:03d}").strip()
        domain = str(raw.get("domain") or "").strip() or None
        title = str(raw.get("name") or domain or item_id).strip()
        description = str(raw.get("summary") or title).strip()
        symbol = str(raw.get("symbol") or domain or "").strip() or None
        anchors = _anchors_from_raw(raw, symbol=symbol, commit=commit)
        qual, conf = _qualification_from_info_level(raw.get("info_level") or "fact")
        limits = [str(x) for x in (raw.get("limits") or []) if str(x).strip()]
        if not anchors and not limits:
            limits.append("Aucune ancre fichier:ligne fournie lors de l'extraction initiale.")
        fp = compute_spec_fingerprint(SpecItemType.FEATURE, symbol, title, fallback_key=item_id)
        items.append(
            SpecItemRecord(
                schema_version=SPEC_REGISTRY_SCHEMA_VERSION,
                id=item_id,
                fingerprint=fp,
                type=SpecItemType.FEATURE,
                title=title,
                description=description,
                domain=domain,
                qualification=qual,
                confidence=conf,
                extraction=SpecExtractionMeta(
                    method=SpecExtractionMethod.DETERMINISTIC,
                    deterministic_anchors=[symbol] if symbol else [],
                ),
                sources=anchors,
                limits=limits,
                linked_components=list(raw.get("linked_components") or default_components[:1]),
                linked_requirements=[str(r) for r in (raw.get("linked_requirements") or [])],
                last_verified_commit=commit,
                human_review=_human_review_from_raw(raw),
            )
        )

    # 2. Cas d'usage UC-*
    for idx, raw in enumerate(draft.get("use_cases") or [], start=1):
        if not isinstance(raw, dict):
            continue
        item_id = str(raw.get("id") or f"UC-{idx:03d}").strip()
        title = str(raw.get("title") or item_id).strip()
        description = str(raw.get("main_flow") or raw.get("trigger") or title).strip()
        symbol = str(raw.get("symbol") or "").strip() or None
        anchors = _anchors_from_raw(raw, symbol=symbol, commit=commit)
        qual, conf = _qualification_from_info_level(raw.get("info_level") or "deduction")
        limits = [str(x) for x in (raw.get("limits") or []) if str(x).strip()]
        if not anchors and not limits:
            limits.append("Cas d'usage déduit sans ancre fichier:ligne explicite.")
        fp = compute_spec_fingerprint(SpecItemType.USE_CASE, symbol, title, fallback_key=item_id)
        items.append(
            SpecItemRecord(
                schema_version=SPEC_REGISTRY_SCHEMA_VERSION,
                id=item_id,
                fingerprint=fp,
                type=SpecItemType.USE_CASE,
                title=title,
                description=description,
                qualification=qual,
                confidence=conf,
                extraction=SpecExtractionMeta(
                    method=SpecExtractionMethod.DETERMINISTIC,
                    deterministic_anchors=[symbol] if symbol else [],
                ),
                sources=anchors,
                limits=limits,
                linked_components=list(raw.get("linked_components") or default_components[:1]),
                linked_features=[
                    str(f)
                    for f in (
                        raw.get("linked_features")
                        or ([raw["feature"]] if raw.get("feature") else [])
                    )
                ],
                linked_requirements=[str(r) for r in (raw.get("linked_requirements") or [])],
                last_verified_commit=commit,
                human_review=_human_review_from_raw(raw),
            )
        )

    # 3. Règles métier RG-*
    for idx, raw in enumerate(draft.get("business_rules") or [], start=1):
        if not isinstance(raw, dict):
            continue
        item_id = str(raw.get("id") or f"RG-{idx:03d}").strip()
        rule_text = str(raw.get("rule") or raw.get("description") or item_id).strip()
        title = str(raw.get("title") or rule_text).strip()
        values = str(raw.get("values") or "").strip() or None
        symbol = str(raw.get("symbol") or "").strip() or None
        anchors = _anchors_from_raw(raw, symbol=symbol, commit=commit)
        qual, conf = _qualification_from_info_level(raw.get("info_level") or "fact")
        limits = [str(x) for x in (raw.get("limits") or []) if str(x).strip()]
        if not anchors and not limits:
            limits.append("Règle extraite sans ancre fichier:ligne explicite.")
        intent_for_fp = f"{rule_text} {values or ''}".strip()
        fp = compute_spec_fingerprint(SpecItemType.BUSINESS_RULE, symbol, intent_for_fp, fallback_key=item_id)
        items.append(
            SpecItemRecord(
                schema_version=SPEC_REGISTRY_SCHEMA_VERSION,
                id=item_id,
                fingerprint=fp,
                type=SpecItemType.BUSINESS_RULE,
                title=title,
                description=rule_text,
                values=values,
                qualification=qual,
                confidence=conf,
                extraction=SpecExtractionMeta(
                    method=SpecExtractionMethod.DETERMINISTIC,
                    deterministic_anchors=[symbol] if symbol else [],
                ),
                sources=anchors,
                limits=limits,
                linked_components=list(raw.get("linked_components") or default_components[:1]),
                linked_features=[
                    str(f)
                    for f in (
                        raw.get("linked_features")
                        or ([raw["feature"]] if raw.get("feature") else [])
                    )
                ],
                linked_requirements=[str(r) for r in (raw.get("linked_requirements") or [])],
                last_verified_commit=commit,
                human_review=_human_review_from_raw(raw),
            )
        )

    reconciled_items, report = reconcile_spec_items(
        previous_registry.items if previous_registry else [],
        items,
    )
    registry = SpecRegistry(
        schema_version=SPEC_REGISTRY_SCHEMA_VERSION,
        project_name=project_name,
        project_slug=slug,
        commit=commit,
        generated_at=generated_at,
        items=reconciled_items,
    )
    return registry, report


def load_spec_registry(path: str | Path) -> SpecRegistry:
    """Charge et valide un fichier `spec-registry.json`."""
    target = Path(path).expanduser().resolve()
    if not target.is_file():
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Fichier spec-registry.json introuvable: '{target}'.",
            {"path": str(target)},
        )
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        return SpecRegistry.model_validate(raw)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Fichier spec-registry.json invalide '{target}': {exc}",
            {"path": str(target)},
        ) from exc


def save_spec_registry(registry: SpecRegistry, path: str | Path) -> Path:
    """Valide l'absence de secret non masqué et persiste `spec-registry.json`."""
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(registry.model_dump(mode="json"), indent=2, ensure_ascii=False)
    leaked = contains_unredacted_secret(serialized)
    if leaked:
        raise AuditError(
            ErrorCode.SECRET_EXPOSURE_BLOCKED,
            f"Secret(s) non masqué(s) détecté(s) dans spec-registry.json: {', '.join(leaked)}.",
            {"secret_types": leaked},
        )
    target.write_text(redact_text(serialized).text + "\n", encoding="utf-8")
    return target


def find_spec_registry(base_dir: str | Path) -> Path | None:
    """Recherche automatiquement `spec-registry.json` dans `base_dir` ou `base_dir/specs`."""
    root = Path(base_dir).expanduser().resolve()
    for candidate in (root / "spec-registry.json", root / "specs" / "spec-registry.json"):
        if candidate.is_file():
            return candidate
    return None
