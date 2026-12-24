"""Chargement et normalisation des référentiels d'exigences (Markdown, JSON, YAML, CSV)."""

from __future__ import annotations

from collections.abc import Sequence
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


PACK_FILES: dict[str, str] = {
    "core": "core.yaml",
    "enterprise-vap": "pack-enterprise-vap.yaml",
    "ai-mcp": "pack-ai-mcp.yaml",
    "supply-chain-nis2": "pack-supply-chain-nis2.yaml",
    "frontend-rgaa": "pack-frontend-rgaa.yaml",
    "finops-greenit": "pack-finops-greenit.yaml",
    "multitenant-sovereignty": "pack-multitenant-sovereignty.yaml",
    "release-ops": "pack-release-ops.yaml",
    "banking-dora": "pack-banking-dora.yaml",
    "healthcare-hds": "pack-healthcare-hds.yaml",
}
DEFAULT_PACKS: tuple[str, ...] = ("core", "enterprise-vap")
VALID_GATES: frozenset[str] = frozenset({"blocking_cat", "recommended", "advisory"})


def default_referential_path() -> Path:
    """Retourne le chemin vers `referentiel-standard.md` du skill intégré."""
    return (
        resolve_project_root(__file__, 3)
        / "skills"
        / "software-architecture-audit"
        / "referentiel-standard.md"
    )


def default_referentials_dir() -> Path:
    """Retourne le répertoire des packs YAML canoniques du référentiel."""
    return (
        resolve_project_root(__file__, 3)
        / "skills"
        / "software-architecture-audit"
        / "referentiels"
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
                tags=[str(t).strip() for t in (raw.get("tags") or []) if str(t).strip()],
                gate=str(raw.get("gate") or "recommended"),
                weight=float(raw.get("weight") or 1.0),
                pack=str(raw.get("pack") or path.stem),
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


def _resolve_pack_selection(profiles: Sequence[str] | str | None) -> list[str]:
    if profiles is None:
        raw_items = ["default"]
    elif isinstance(profiles, str):
        raw_items = [p.strip() for p in profiles.split(",") if p.strip()] or ["default"]
    else:
        raw_items = [str(p).strip() for p in profiles if str(p).strip()] or ["default"]

    resolved: list[str] = []
    seen: set[str] = set()

    def _add(pack_name: str) -> None:
        if pack_name not in seen:
            seen.add(pack_name)
            resolved.append(pack_name)

    for item in raw_items:
        norm = item.lower()
        if norm.startswith("pack-") and norm[5:] in PACK_FILES:
            norm = norm[5:]
        if norm == "default":
            for p in DEFAULT_PACKS:
                _add(p)
        elif norm == "all":
            for p in PACK_FILES:
                _add(p)
        elif norm in PACK_FILES:
            _add(norm)
        else:
            raise AuditError(
                ErrorCode.VALIDATION_FAILED,
                f"Pack d'exigences inconnu: '{item}'. Packs disponibles: {', '.join(PACK_FILES)}.",
                {"unknown_pack": item, "available_packs": list(PACK_FILES.keys())},
            )
    return resolved


def _requirement_sort_key(req: Requirement, pack_order: dict[str, int]) -> tuple[int, int, str]:
    std_m = re.match(r"^STD-(\d+)$", req.id)
    if std_m:
        return (0, int(std_m.group(1)), req.id)
    return (1 + pack_order.get(req.pack, 999), 0, req.id)


def list_requirement_packs() -> list[dict[str, Any]]:
    """Retourne les métadonnées des packs YAML disponibles."""
    ref_dir = default_referentials_dir()
    packs: list[dict[str, Any]] = []
    for pack_name, filename in PACK_FILES.items():
        path = ref_dir / filename
        if not path.is_file():
            continue
        payload = yaml.safe_load(path.read_text(encoding="utf-8"))
        cat = _normalize_structured_payload(payload, path)
        all_tags = sorted({tag for req in cat.requirements for tag in req.tags})
        blocking_count = sum(1 for req in cat.requirements if req.gate == "blocking_cat")
        packs.append(
            {
                "name": pack_name,
                "file": str(path),
                "title": cat.name,
                "version": cat.version,
                "count": len(cat.requirements),
                "blocking_cat_count": blocking_count,
                "tags": all_tags,
                "default": pack_name in DEFAULT_PACKS,
            }
        )
    return packs


def _inventory_names(items: Any, keys: Sequence[str]) -> set[str]:
    """Extrait les noms normalisés (minuscules) d'une liste d'inventaire (chaînes ou dictionnaires)."""
    names: set[str] = set()
    for item in items or []:
        if isinstance(item, dict):
            for key in keys:
                val = item.get(key)
                if val:
                    names.add(str(val).strip().lower())
        elif item:
            names.add(str(item).strip().lower())
    return names


def _detected_heuristic_stacks(heuristics: dict[str, Any]) -> set[str]:
    """Piles réellement détectées (au moins un indice), et non simplement scannées.

    `active_stacks` liste les piles *scannées* (toujours toutes les piles transverses en mode `auto`) :
    s'en servir pour recommander des packs activait systématiquement `ai-mcp`, `frontend-rgaa`, etc.
    """
    if "detected_stacks" in heuristics:
        return {str(s).lower() for s in heuristics.get("detected_stacks") or []}
    return {
        str(h.get("stack", "")).lower()
        for h in heuristics.get("heuristics") or []
        if isinstance(h, dict) and int(h.get("total_occurrences") or 0) > 0
    }


def recommend_packs_for_inventory(
    inventory: dict[str, Any],
    heuristics: dict[str, Any] | None = None,
    vap_dat: dict[str, Any] | None = None,
    context_signals: dict[str, Any] | None = None,
) -> list[str]:
    """Recommande automatiquement les packs thématiques pertinents d'après l'inventaire et les heuristiques."""
    packs: list[str] = list(DEFAULT_PACKS)
    heur_data = heuristics or {}
    ctx = context_signals or {}
    vap = vap_dat or {}

    langs = _inventory_names(inventory.get("languages"), ("name",))
    frameworks = _inventory_names(inventory.get("frameworks"), ("name",))
    deps = _inventory_names(inventory.get("dependencies"), ("name", "artifact_id", "group_id", "include"))
    deployments = _inventory_names(inventory.get("deployment"), ("kind",))
    ci_files = list(inventory.get("ci_cd", []) or inventory.get("ci_files", []) or [])
    heur_reqs = set((heur_data.get("by_requirement") or {}).keys())
    heur_stacks = _detected_heuristic_stacks(heur_data)

    # 1. IA & MCP
    ai_keywords = {
        "mcp", "fastmcp", "openai", "anthropic", "langchain", "langchain4j",
        "llamaindex", "spring-ai", "google-genai", "ollama", "transformers",
        "vllm", "chromadb", "qdrant-client", "pgvector",
    }
    if (
        deps & ai_keywords
        or any(k in d for d in deps for k in ("openai", "anthropic", "langchain", "mcp", "spring-ai", "ollama"))
        or "ai_mcp" in heur_stacks
        or any(r.startswith("AI-") for r in heur_reqs)
    ):
        packs.append("ai-mcp")

    # 2. Supply Chain & NIS2
    if (
        ci_files
        or "supply_chain" in heur_stacks
        or any(r.startswith("SC-") for r in heur_reqs)
        or bool(deployments & {"dockerfile", "docker_compose", "kubernetes_manifest", "helm_chart"})
    ):
        packs.append("supply-chain-nis2")

    # 3. Frontend & RGAA
    frontend_markers = {"react", "angular", "angularjs", "vue", "vue.js", "next.js", "nuxt", "svelte", "vite"}
    if (
        frameworks & frontend_markers
        or bool(langs & {"typescript", "javascript"}) and any(
            k in d for d in deps for k in ("react", "vue", "@angular", "next", "svelte", "vite")
        )
        or any("kendo" in f for f in frameworks)
        or "frontend" in heur_stacks
        or any(r.startswith("FE-") for r in heur_reqs)
    ):
        packs.append("frontend-rgaa")

    # 4. FinOps & Green IT
    if (
        deployments
        or "finops" in heur_stacks
        or any(r.startswith("ECO-") for r in heur_reqs)
    ):
        packs.append("finops-greenit")

    # 5. Multi-tenant & Souveraineté
    ctx_summary = ctx.get("summary", {}) if isinstance(ctx, dict) else {}
    multi_tenant_flag = bool(ctx_summary.get("multi_tenant")) or any(
        "tenant" in d for d in deps
    )
    sovereignty_docs = bool(vap.get("summary", {}).get("documents_count", 0) > 0)
    if multi_tenant_flag or sovereignty_docs or bool(ctx_summary.get("sovereignty_signals")):
        packs.append("multitenant-sovereignty")

    # 6. Release & SRE Ops
    if (
        deployments
        or ci_files
    ):
        packs.append("release-ops")

    dedup: list[str] = []
    seen: set[str] = set()
    for p in packs:
        if p in PACK_FILES and p not in seen:
            seen.add(p)
            dedup.append(p)
    return dedup


def _filter_catalog(
    catalog: RequirementCatalog,
    tags: Sequence[str] | None = None,
    gate: str | None = None,
) -> RequirementCatalog:
    filtered = list(catalog.requirements)
    if tags:
        wanted = {str(t).strip().lower() for t in tags if str(t).strip()}
        if wanted:
            filtered = [r for r in filtered if wanted & {rt.lower() for rt in r.tags}]
    if gate:
        gate_norm = gate.strip().lower()
        if gate_norm not in VALID_GATES:
            raise AuditError(
                ErrorCode.VALIDATION_FAILED,
                f"Valeur gate invalide: '{gate}' (attendues: {', '.join(sorted(VALID_GATES))}).",
            )
        filtered = [r for r in filtered if r.gate == gate_norm]

    if not filtered:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            "Aucune exigence ne correspond aux filtres demandés (profiles/tags/gate).",
            {"tags": list(tags or ()), "gate": gate},
        )
    return RequirementCatalog(
        schema_version=catalog.schema_version,
        name=catalog.name,
        version=catalog.version,
        source_path=catalog.source_path,
        active_packs=list(catalog.active_packs),
        requirements=filtered,
    )


def _load_single_referential_file(target: Path) -> tuple[RequirementCatalog, str]:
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
    return catalog, _sha256_file(target)


def all_requirements() -> dict[str, Requirement]:
    """Exigences de tous les packs livrés, par identifiant."""
    folder = default_referentials_dir()
    found: dict[str, Requirement] = {}
    for name in PACK_FILES.values():
        if (path := folder / name).is_file():
            payload = yaml.safe_load(path.read_text(encoding="utf-8"))
            found.update({r.id: r for r in _normalize_structured_payload(payload, path).requirements})
    return found


def load_requirements_catalog(
    referential_path: str | Path | None = None,
    profiles: Sequence[str] | str | None = None,
    tags: Sequence[str] | None = None,
    gate: str | None = None,
) -> dict[str, Any]:
    """Charge et normalise le référentiel (packs YAML par défaut ou fichier custom .md/.json/.yaml/.csv)."""
    if referential_path is not None:
        target = Path(referential_path).expanduser()
        if not target.exists() or not target.is_file():
            raise AuditError(
                ErrorCode.VALIDATION_FAILED,
                f"Fichier référentiel introuvable: '{target}'.",
                {"referential_path": str(target)},
            )
        catalog, sha = _load_single_referential_file(target)
        if not catalog.active_packs:
            catalog.active_packs = ["custom"]
        catalog = _filter_catalog(catalog, tags=tags, gate=gate)
        return {
            "catalog": catalog.model_dump(mode="json"),
            "count": len(catalog.requirements),
            "source_sha256": sha,
        }

    ref_dir = default_referentials_dir()
    core_yaml = ref_dir / PACK_FILES["core"]
    if not core_yaml.is_file():
        # Repli legacy sur referentiel-standard.md si les packs YAML sont absents
        target = default_referential_path()
        if not target.exists() or not target.is_file():
            raise AuditError(
                ErrorCode.VALIDATION_FAILED,
                f"Fichier référentiel introuvable: '{target}'.",
                {"referential_path": str(target)},
            )
        catalog, sha = _load_single_referential_file(target)
        catalog = _filter_catalog(catalog, tags=tags, gate=gate)
        return {
            "catalog": catalog.model_dump(mode="json"),
            "count": len(catalog.requirements),
            "source_sha256": sha,
        }

    selected_packs = _resolve_pack_selection(profiles)
    merged: list[Requirement] = []
    seen_ids: set[str] = set()
    hasher = hashlib.sha256()
    pack_order = {name: idx for idx, name in enumerate(selected_packs)}

    try:
        for pack_name in selected_packs:
            pack_path = ref_dir / PACK_FILES[pack_name]
            if not pack_path.is_file():
                raise AuditError(
                    ErrorCode.VALIDATION_FAILED,
                    f"Fichier pack introuvable: '{pack_path}'.",
                    {"pack": pack_name},
                )
            raw_bytes = pack_path.read_bytes()
            hasher.update(pack_name.encode("utf-8"))
            hasher.update(raw_bytes)
            payload = yaml.safe_load(raw_bytes.decode("utf-8"))
            pack_cat = _normalize_structured_payload(payload, pack_path)
            for req in pack_cat.requirements:
                if req.id in seen_ids:
                    raise AuditError(
                        ErrorCode.VALIDATION_FAILED,
                        f"Identifiant d'exigence dupliqué '{req.id}' lors de la fusion des packs.",
                    )
                seen_ids.add(req.id)
                if not req.pack or req.pack == pack_path.stem:
                    req.pack = pack_name
                merged.append(req)
    except ValidationError as exc:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Pack YAML invalide: {exc}",
        ) from exc

    merged.sort(key=lambda r: _requirement_sort_key(r, pack_order))
    catalog_name = (
        "Référentiel standard d'architecture logicielle"
        if tuple(selected_packs) == DEFAULT_PACKS
        else f"Référentiel architecture ({', '.join(selected_packs)})"
    )
    catalog = RequirementCatalog(
        schema_version="1.2",
        name=catalog_name,
        version="1.2" if set(selected_packs) <= set(DEFAULT_PACKS) else "1.3",
        source_path=str(ref_dir),
        active_packs=selected_packs,
        requirements=merged,
    )
    catalog = _filter_catalog(catalog, tags=tags, gate=gate)
    return {
        "catalog": catalog.model_dump(mode="json"),
        "count": len(catalog.requirements),
        "source_sha256": hasher.hexdigest(),
    }
