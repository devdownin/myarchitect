"""Référentiel local versionné des fins de support, et statut des versions lues dans les manifestes.

Les dates viennent d'`endoflife.date` (licence MIT) et sont embarquées : aucune analyse n'appelle le réseau.
"""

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

EOL_CATALOG_VERSION: str = str(_CATALOG["catalog_version"])
EOL_CATALOG_DATE: str = str(_CATALOG["catalog_date"])
APPROACHING_DAYS: int = int(_CATALOG["approaching_days"])
PRODUCTS: dict[str, dict[str, Any]] = _CATALOG["products"]
# Versions que le référentiel d'audit refuse même si un éditeur les maintient encore.
JAVA_LEGACY_VERSIONS: frozenset[str] = frozenset(_CATALOG["java_legacy_versions"])
JAVA_DEFAULT = "eclipse-temurin"  # distribution de référence quand le dépôt n'en nomme aucune
_SQLSERVER_YEARS = {"2025": "17.0", "2022": "16.0", "2019": "15.0", "2017": "14.0", "2016": "13.0-sp3", "2014": "12.0-sp3", "2012": "11.0-sp4"}


def java_major(raw: str) -> str | None:
    m = re.search(r"(?<![\d.])(?:1[._])?(\d{1,2})(?!\d)", raw)
    return m[1] if m else None


def dotnet_product(framework: str) -> tuple[str, str] | None:
    """``net8.0`` → (``dotnet``, ``8``) ; ``net48`` → (``dotnetfx``, ``4.8``). ``netstandard`` n'est pas un runtime."""
    tf = framework.strip().lower().split("-")[0]
    if m := re.fullmatch(r"net(\d+)\.\d+", tf):
        return "dotnet", m[1]
    if m := re.fullmatch(r"netcoreapp(\d+\.\d+)", tf):
        return "dotnet", m[1]
    if m := re.fullmatch(r"net(\d)(\d)(\d?)", tf):
        return "dotnetfx", ".".join(x for x in m.groups() if x)
    if m := re.fullmatch(r"v(\d+\.\d+(?:\.\d+)?)", tf):
        return "dotnetfx", m[1]
    return None


def find_cycle(product: str, version: str) -> tuple[str, dict[str, Any]] | None:
    """Ligne du catalogue pour une version : la plus précise qui la contient (``3.2.5`` → ``3.2``)."""
    cycles: dict[str, dict[str, Any]] = (PRODUCTS.get(product) or {}).get("cycles") or {}
    m = re.search(r"\d+(?:\.\d+)*", version)
    if not m:
        return None
    if product == "mssqlserver":
        key = _SQLSERVER_YEARS.get(m[0][:4])
        return (key, cycles[key]) if key in cycles else None
    parts = m[0].split(".")
    for n in range(len(parts), 0, -1):
        key = ".".join(parts[:n])
        if key in cycles:
            return key, cycles[key]
    # ``11`` pour un produit suivi en ``11.0`` : sans ambiguïté s'il n'y a qu'une ligne ; sinon la mineure manque.
    minors = [k for k in cycles if k.startswith(f"{parts[0]}.")] if len(parts) == 1 else []
    return (minors[0], cycles[minors[0]]) if len(minors) == 1 else None


def support_of(product: str, cycle: dict[str, Any], today: date) -> dict[str, Any]:
    """``{"end", "extended", "lts"}``. ``end`` et ``extended`` : date ISO, ``"none"`` (aucune annoncée), ``"past"`` ou ``None``."""

    def value(raw: Any) -> str | None:
        return "none" if raw is False else "past" if raw is True else raw

    info = PRODUCTS[product]
    if info.get("extended_is_eol"):  # MySQL, SQL Server : support standard, puis étendu inclus dans le cycle
        end, extended = value(cycle.get("support")), value(cycle.get("eol"))
        if end == extended:
            extended = value(cycle.get("extended"))
    else:
        end, extended = value(cycle.get("eol")), value(cycle.get("extended"))
        if extended in (end, "past"):
            extended = None
    lts = cycle.get("lts")
    since = None
    if isinstance(lts, str):
        since, lts = (lts, False) if lts > today.isoformat() else (None, True)
    known = any(c.get("lts") for c in info["cycles"].values())
    return {"end": end, "extended": extended, "lts": bool(lts) if known else None, "lts_from": since}


def _classify(product: str, version: str, ref_date: date) -> tuple[str, str | None]:
    found = find_cycle(product, version)
    if not found:
        return "unknown", None
    end = found[1].get("eol")
    if end is False:
        return "supported", None
    if end is True:
        return "eol", None
    if not end:
        return "unknown", None
    delta = (date.fromisoformat(end) - ref_date).days
    return ("eol" if delta < 0 else "approaching_eol" if delta <= APPROACHING_DAYS else "supported"), end


def evaluate_eol_status(
    inventory_data: dict[str, Any],
    reference_date: date | None = None,
) -> dict[str, Any]:
    """Évalue la fin de support des runtimes, frameworks (Java, Spring Boot, .NET, Angular, AngularJS, Node.js) et risques legacy."""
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
        line: int | None = None,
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
        if line:
            item["evidence_line"] = line
        if status == "unknown":
            item["note"] = (
                f"Version absente du catalogue EOL {EOL_CATALOG_VERSION} : statut à vérifier "
                "(mettre à jour le catalogue via `python -m myarchitec.repo_mcp.eol_sync --write`)."
            )
        by_key[key] = item
        items.append(item)

    def _java(version: str) -> tuple[str, str | None]:
        major = java_major(version) or ""
        if version in JAVA_LEGACY_VERSIONS:  # fin du support public d'Oracle : la date qui a fondé la règle
            found = find_cycle("oracle-jdk", major)
            return "eol", found[1].get("eol") if found else None
        return _classify(JAVA_DEFAULT, major, ref_dt)

    modules = inventory_data.get("modules", {})

    # Maven
    for mod in modules.get("maven", []):
        path = mod.get("path", "pom.xml")
        jver = str(mod.get("java_version") or "").strip()
        if jver:
            _add("Java", jver, *_java(jver), path)

        parent = mod.get("parent") or {}
        if "spring-boot" in str(parent.get("artifact_id") or "").lower():
            sb_ver = str(parent.get("version") or "").strip()
            if re.match(r"\d+\.\d+", sb_ver):
                _add("Spring Boot", sb_ver, *_classify("spring-boot", sb_ver, ref_dt), path)

    # Gradle
    for mod in modules.get("gradle", []):
        path = mod.get("path", "build.gradle")
        jver = str(mod.get("java_version") or "").strip()
        if jver:
            _add("Java", jver, *_java(jver), path)
        sb_ver = str(mod.get("spring_boot_version") or "").strip()
        if re.match(r"\d+\.\d+", sb_ver):
            _add("Spring Boot", sb_ver, *_classify("spring-boot", sb_ver, ref_dt), path)

    # .NET
    for proj in modules.get("dotnet_projects", []):
        path = proj.get("path", "*.csproj")
        for tf in proj.get("target_frameworks", []):
            known = dotnet_product(tf)
            _add(".NET", tf, *(_classify(*known, ref_dt) if known else ("unknown", None)), path)

    # Node / Frontend (Angular, Node.js)
    for nmod in modules.get("node", []):
        path = nmod.get("path", "package.json")
        ang_raw = str(nmod.get("angular_version") or "").strip()
        if ang_raw and "frontend_libraries" not in inventory_data:
            _add("Angular", ang_raw, *_classify("angular", ang_raw, ref_dt), path)
        node_raw = str(nmod.get("node_engine") or "").strip()
        if node_raw:
            _add("Node.js", node_raw, *_classify("nodejs", node_raw, ref_dt), path)

    for lib in inventory_data.get("frontend_libraries", []):
        if re.search(r"\d", lib["version"]):
            _add(lib["name"], lib["version"], *_classify(lib["product"], lib["version"], ref_dt), lib["path"], line=lib["line"])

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
