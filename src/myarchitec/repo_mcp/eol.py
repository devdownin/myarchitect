"""Référentiel local versionné d'obsolescence (EOL) pour Java/JDK, Spring Boot et .NET."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import re
from typing import Any

DEFAULT_CATALOG_PATH = Path(__file__).with_name("eol_catalog.json")


def load_eol_catalog(catalog_path: Path | None = None) -> dict[str, Any]:
    """Charge le catalogue EOL versionné depuis `eol_catalog.json`."""
    path = catalog_path or DEFAULT_CATALOG_PATH
    return json.loads(path.read_text(encoding="utf-8"))


_CATALOG = load_eol_catalog()

EOL_CATALOG_VERSION: str = str(_CATALOG.get("catalog_version", "2026.12"))
EOL_CATALOG_DATE: str = str(_CATALOG.get("catalog_date", "2026-12-06"))
APPROACHING_DAYS: int = int(_CATALOG.get("approaching_days", 180))

# Dates indicatives de fin de support (année-mois-jour)
JAVA_EOL_DATES: dict[str, str] = {str(k): str(v) for k, v in (_CATALOG.get("java") or {}).items()}
JAVA_LEGACY_VERSIONS: frozenset[str] = frozenset(_CATALOG.get("java_legacy_versions") or ("8", "1.8"))
SPRING_BOOT_EOL_DATES: dict[str, str] = {
    str(k): str(v) for k, v in (_CATALOG.get("spring_boot") or {}).items()
}
DOTNET_EOL_DATES: dict[str, str] = {
    str(k): str(v) for k, v in (_CATALOG.get("dotnet") or {}).items()
}
ANGULAR_EOL_DATES: dict[str, str] = {
    str(k): str(v) for k, v in (_CATALOG.get("angular") or {}).items()
}
NODEJS_EOL_DATES: dict[str, str] = {
    str(k): str(v) for k, v in (_CATALOG.get("nodejs") or {}).items()
}
ORACLE_FORMS_EOL_DATES: dict[str, str] = {
    str(k): str(v) for k, v in (_CATALOG.get("oracle_forms") or {}).items()
}


def _extract_major_version(raw: str | None) -> str | None:
    if not raw:
        return None
    mm = re.search(r"(\d+)", raw)
    return mm.group(1) if mm else None


def _classify_date(eol_iso: str | None, ref_date: date, legacy: bool = False) -> str:
    if legacy:
        return "eol"
    if not eol_iso:
        return "unknown"
    eol_dt = date.fromisoformat(eol_iso)
    delta = (eol_dt - ref_date).days
    if delta < 0:
        return "eol"
    if delta <= APPROACHING_DAYS:
        return "approaching_eol"
    return "supported"


def evaluate_eol_status(
    inventory_data: dict[str, Any],
    reference_date: date | None = None,
) -> dict[str, Any]:
    """Évalue la fin de support des runtimes, frameworks (Java, Spring Boot, .NET, Angular, Node.js) et risques legacy."""
    ref_dt = reference_date or date.fromisoformat(EOL_CATALOG_DATE)
    items: list[dict[str, Any]] = []
    by_key: dict[tuple[str, str], dict[str, Any]] = {}

    def _add(
        tech: str,
        version: str,
        status: str,
        eol_date: str | None,
        path: str,
        req_id: str = "STD-034",
        related_req_ids: list[str] | None = None,
    ) -> None:
        # Une même technologie/version déclarée dans plusieurs manifestes (ex. pom.xml + build.gradle)
        # n'est comptée qu'une fois ; les chemins sont regroupés dans `evidence_paths`.
        key = (tech, version)
        existing = by_key.get(key)
        if existing is not None:
            if path not in existing["evidence_paths"]:
                existing["evidence_paths"].append(path)
            return
        item: dict[str, Any] = {
            "technology": tech,
            "version": version,
            "status": status,
            "eol_date": eol_date,
            "req_id": req_id,
            "related_req_ids": related_req_ids or ["STD-034", "STD-021"],
            "evidence_path": path,
            "evidence_paths": [path],
        }
        if status == "unknown":
            item["note"] = (
                f"Version absente du catalogue EOL {EOL_CATALOG_VERSION} : statut à vérifier "
                "(mettre à jour le catalogue via `python -m myarchitec.repo_mcp.eol_sync --write`)."
            )
        by_key[key] = item
        items.append(item)

    modules = inventory_data.get("modules", {})

    # Maven
    for mod in modules.get("maven", []):
        path = mod.get("path", "pom.xml")
        jver = str(mod.get("java_version") or "").strip()
        if jver:
            norm_j = "1.8" if jver == "1.8" else jver.split(".")[0]
            eol_iso = JAVA_EOL_DATES.get(jver) or JAVA_EOL_DATES.get(norm_j)
            st = _classify_date(eol_iso, ref_dt, legacy=(jver in JAVA_LEGACY_VERSIONS))
            _add("Java", jver, st, eol_iso, path)

        parent = mod.get("parent") or {}
        if "spring-boot" in str(parent.get("artifact_id") or "").lower():
            sb_ver = str(parent.get("version") or "").strip()
            mm = re.match(r"^(\d+\.\d+)", sb_ver)
            if mm:
                minor = mm.group(1)
                eol_iso = SPRING_BOOT_EOL_DATES.get(minor)
                _add("Spring Boot", sb_ver, _classify_date(eol_iso, ref_dt), eol_iso, path)

    # Gradle
    for mod in modules.get("gradle", []):
        path = mod.get("path", "build.gradle")
        jver = str(mod.get("java_version") or "").strip()
        if jver:
            eol_iso = JAVA_EOL_DATES.get(jver)
            st = _classify_date(eol_iso, ref_dt, legacy=(jver in JAVA_LEGACY_VERSIONS))
            _add("Java", jver, st, eol_iso, path)
        sb_ver = str(mod.get("spring_boot_version") or "").strip()
        if sb_ver:
            mm = re.match(r"^(\d+\.\d+)", sb_ver)
            if mm:
                eol_iso = SPRING_BOOT_EOL_DATES.get(mm.group(1))
                _add("Spring Boot", sb_ver, _classify_date(eol_iso, ref_dt), eol_iso, path)

    # .NET
    for proj in modules.get("dotnet_projects", []):
        path = proj.get("path", "*.csproj")
        for tf in proj.get("target_frameworks", []):
            tf_clean = tf.strip().lower().split("-")[0]
            eol_iso = DOTNET_EOL_DATES.get(tf_clean)
            _add(".NET", tf, _classify_date(eol_iso, ref_dt), eol_iso, path)

    # Node / Frontend (Angular, Node.js)
    for nmod in modules.get("node", []):
        path = nmod.get("path", "package.json")
        ang_raw = str(nmod.get("angular_version") or "").strip()
        if ang_raw:
            major = _extract_major_version(ang_raw)
            eol_iso = ANGULAR_EOL_DATES.get(major or "")
            _add("Angular", ang_raw, _classify_date(eol_iso, ref_dt), eol_iso, path)
        node_raw = str(nmod.get("node_engine") or "").strip()
        if node_raw:
            major = _extract_major_version(node_raw)
            eol_iso = NODEJS_EOL_DATES.get(major or "")
            _add("Node.js", node_raw, _classify_date(eol_iso, ref_dt), eol_iso, path)

    # Composants legacy explicites (Oracle Forms, DataStage, Struts...)
    for leg in inventory_data.get("legacy_components", []):
        tech = str(leg.get("technology") or "").strip()
        path = str(leg.get("path") or "")
        if tech:
            _add(
                tech,
                "unversioned",
                "legacy_risk",
                None,
                path,
                req_id="STD-033",
                related_req_ids=["STD-033", "STD-034"],
            )

    counts = {
        "eol": sum(1 for it in items if it["status"] == "eol"),
        "approaching_eol": sum(1 for it in items if it["status"] == "approaching_eol"),
        "supported": sum(1 for it in items if it["status"] == "supported"),
        "unknown": sum(1 for it in items if it["status"] == "unknown"),
        "legacy_risk": sum(1 for it in items if it["status"] == "legacy_risk"),
    }

    return {
        "catalog_version": EOL_CATALOG_VERSION,
        "reference_date": ref_dt.isoformat(),
        "counts": counts,
        "items": items,
    }
