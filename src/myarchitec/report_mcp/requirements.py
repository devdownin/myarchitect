"""Chargement et normalisation des référentiels d'exigences (Markdown, JSON, YAML, CSV)."""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
import re
from typing import Any

from pydantic import ValidationError
import yaml

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.models import Requirement, RequirementCatalog, Severity
from myarchitec.common.paths import resolve_project_root

CRITICAL_STD_IDS = frozenset({"STD-019", "STD-020"})
MEDIUM_STD_IDS = frozenset(
    {"STD-004", "STD-005", "STD-006", "STD-009", "STD-022", "STD-025", "STD-027", "STD-029", "STD-031", "STD-035"}
)


def default_referential_path() -> Path:
    """Retourne le chemin vers `referentiel-standard.md` du skill intégré."""
    return (
        resolve_project_root(__file__, 3)
        / "skills"
        / "software-architecture-audit"
        / "referentiel-standard.md"
    )


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalize_severity(raw: str | None, req_id: str) -> Severity:
    if raw:
        val = raw.strip().lower()
        mapping = {
            "critical": Severity.CRITICAL,
            "critique": Severity.CRITICAL,
            "high": Severity.HIGH,
            "élevée": Severity.HIGH,
            "elevee": Severity.HIGH,
            "haute": Severity.HIGH,
            "medium": Severity.MEDIUM,
            "moyenne": Severity.MEDIUM,
            "moyen": Severity.MEDIUM,
            "low": Severity.LOW,
            "faible": Severity.LOW,
            "info": Severity.INFO,
            "information": Severity.INFO,
        }
        if val in mapping:
            return mapping[val]
    if req_id in CRITICAL_STD_IDS:
        return Severity.CRITICAL
    if req_id in MEDIUM_STD_IDS:
        return Severity.MEDIUM
    return Severity.HIGH


def _parse_markdown_referential(path: Path) -> RequirementCatalog:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()

    title = path.stem
    version = "1.0"
    for line in lines:
        if line.startswith("# "):
            heading = line[2:].strip()
            ver_m = re.search(r"[—–-]\s*v([0-9]+(?:\.[0-9]+)*)", heading)
            if ver_m:
                version = ver_m.group(1)
                title = heading[: ver_m.start()].strip()
            else:
                title = heading
            break

    requirements: list[Requirement] = []
    for line in lines:
        stripped = line.strip()
        if not stripped.startswith("|") or stripped.startswith("|---") or "| ID |" in stripped:
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if len(cells) < 4:
            continue
        req_id, domain, desc, applicability = cells[:4]
        if not req_id or set(req_id) <= {"-", ":"}:
            continue
        short_title = desc if len(desc) <= 90 else f"{desc[:87].rstrip()}..."
        requirements.append(
            Requirement(
                id=req_id,
                title=short_title,
                description=desc,
                domain=domain,
                severity=_normalize_severity(None, req_id),
                applicability=applicability or "Toujours",
                verification_methods=["analyse statique", "inspection de configuration"],
                automatable=req_id
                in {
                    "STD-001",
                    "STD-005",
                    "STD-010",
                    "STD-019",
                    "STD-021",
                    "STD-027",
                    "STD-028",
                    "STD-029",
                    "STD-030",
                    "STD-032",
                    "STD-033",
                    "STD-034",
                    "STD-035",
                },
            )
        )

    if not requirements:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Aucune exigence trouvée dans le tableau Markdown '{path}'.",
        )

    return RequirementCatalog(
        name=title,
        version=version,
        source_path=str(path),
        requirements=requirements,
    )


def _normalize_structured_payload(payload: Any, path: Path) -> RequirementCatalog:
    if isinstance(payload, dict) and "requirements" in payload:
        payload_copy = dict(payload)
        payload_copy.setdefault("name", path.stem)
        payload_copy.setdefault("version", "1.0")
        payload_copy.setdefault("source_path", str(path))
        return RequirementCatalog.model_validate(payload_copy)

    items = payload if isinstance(payload, list) else []
    requirements: list[Requirement] = []
    for idx, raw in enumerate(items, start=1):
        if not isinstance(raw, dict):
            continue
        req_id = str(raw.get("id") or f"REQ-{idx:03d}")
        desc = str(raw.get("description") or raw.get("requirement") or raw.get("title") or "")
        title = str(raw.get("title") or (desc if len(desc) <= 90 else f"{desc[:87].rstrip()}..."))
        requirements.append(
            Requirement(
                id=req_id,
                title=title,
                description=desc or title,
                domain=str(raw.get("domain") or raw.get("axis") or "Architecture"),
                severity=_normalize_severity(raw.get("severity"), req_id),
                applicability=str(raw.get("applicability") or "Toujours"),
                verification_methods=list(raw.get("verification_methods") or []),
                expected_evidence=list(raw.get("expected_evidence") or []),
                automatable=bool(raw.get("automatable", False)),
                acceptance_criteria=list(raw.get("acceptance_criteria") or []),
                exceptions=list(raw.get("exceptions") or []),
            )
        )

    if not requirements:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Aucune exigence valide extraite depuis '{path}'.",
        )
    return RequirementCatalog(
        name=path.stem,
        version="1.0",
        source_path=str(path),
        requirements=requirements,
    )


def _parse_csv_referential(path: Path) -> RequirementCatalog:
    requirements: list[Requirement] = []
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for idx, row in enumerate(reader, start=1):
            norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            req_id = norm.get("id") or norm.get("req_id") or f"REQ-{idx:03d}"
            desc = norm.get("description") or norm.get("exigence") or norm.get("requirement") or ""
            title = norm.get("title") or norm.get("intitule") or (
                desc if len(desc) <= 90 else f"{desc[:87].rstrip()}..."
            )
            if not title and not desc:
                continue
            requirements.append(
                Requirement(
                    id=req_id,
                    title=title or req_id,
                    description=desc or title,
                    domain=norm.get("domain") or norm.get("axe") or "Architecture",
                    severity=_normalize_severity(norm.get("severity") or norm.get("criticite"), req_id),
                    applicability=norm.get("applicability") or norm.get("applicabilite") or "Toujours",
                )
            )
    if not requirements:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Le fichier CSV '{path}' ne contient aucune exigence valide.",
        )
    return RequirementCatalog(
        name=path.stem,
        version="1.0",
        source_path=str(path),
        requirements=requirements,
    )


def load_requirements_catalog(referential_path: str | Path | None = None) -> dict[str, Any]:
    """Charge et normalise un référentiel d'exigences (par défaut `referentiel-standard.md`)."""
    target = Path(referential_path).expanduser() if referential_path else default_referential_path()
    if not target.exists() or not target.is_file():
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Fichier référentiel introuvable: '{target}'.",
            {"referential_path": str(target)},
        )

    suffix = target.suffix.lower()
    try:
        if suffix == ".md":
            catalog = _parse_markdown_referential(target)
        elif suffix == ".json":
            payload = json.loads(target.read_text(encoding="utf-8"))
            catalog = _normalize_structured_payload(payload, target)
        elif suffix in (".yml", ".yaml"):
            payload = yaml.safe_load(target.read_text(encoding="utf-8"))
            catalog = _normalize_structured_payload(payload, target)
        elif suffix == ".csv":
            catalog = _parse_csv_referential(target)
        else:
            raise AuditError(
                ErrorCode.VALIDATION_FAILED,
                f"Format de référentiel non supporté: '{suffix}' (attendus: .md, .json, .yml, .yaml, .csv).",
            )
    except ValidationError as exc:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Référentiel invalide '{target}': {exc}",
        ) from exc

    return {
        "catalog": catalog.model_dump(mode="json"),
        "count": len(catalog.requirements),
        "source_sha256": _sha256_file(target),
    }
