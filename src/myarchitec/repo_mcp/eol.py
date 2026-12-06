"""Référentiel local versionné d'obsolescence (EOL) pour Java/JDK, Spring Boot et .NET."""

from __future__ import annotations

from datetime import date
import re
from typing import Any

EOL_CATALOG_VERSION = "2026.12"
EOL_CATALOG_DATE = "2026-12-06"
APPROACHING_DAYS = 180

# Dates indicatives de fin de support (année-mois-jour)
JAVA_EOL_DATES: dict[str, str] = {
    "8": "2030-12-31",   # Support étendu existant mais techniquement obsolète (>10 ans) - signalé séparément si besoin
    "1.8": "2022-03-31",
    "11": "2026-09-30",
    "12": "2019-09-30",
    "13": "2020-03-31",
    "14": "2020-09-30",
    "15": "2021-03-31",
    "16": "2021-09-30",
    "17": "2029-10-31",
    "18": "2022-09-30",
    "19": "2023-03-31",
    "20": "2023-09-30",
    "21": "2031-09-30",
    "22": "2024-09-30",
    "23": "2025-03-31",
    "24": "2025-09-30",
    "25": "2033-09-30",
}

# Java 8 est considéré obsolète pour les architectures modernes Spring Boot 3+
JAVA_LEGACY_VERSIONS = frozenset({"8", "1.8"})

SPRING_BOOT_EOL_DATES: dict[str, str] = {
    "2.5": "2022-05-19",
    "2.6": "2022-11-24",
    "2.7": "2023-11-18",
    "3.0": "2023-11-24",
    "3.1": "2024-05-18",
    "3.2": "2024-12-23",
    "3.3": "2025-06-24",
    "3.4": "2025-12-31",
    "3.5": "2026-06-30",
    "4.0": "2028-12-31",
}

DOTNET_EOL_DATES: dict[str, str] = {
    "netcoreapp3.1": "2022-12-13",
    "net5.0": "2022-05-10",
    "net6.0": "2024-11-12",
    "net7.0": "2024-05-14",
    "net8.0": "2026-11-10",
    "net9.0": "2026-05-12",
    "net10.0": "2028-11-14",
    "net472": "2022-04-26",
    "net48": "2029-01-09",
}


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
    """Évalue la fin de support des runtimes Java, Spring Boot et .NET détectés."""
    ref_dt = reference_date or date.fromisoformat(EOL_CATALOG_DATE)
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    def _add(tech: str, version: str, status: str, eol_date: str | None, path: str) -> None:
        key = (tech, version, path)
        if key in seen:
            return
        seen.add(key)
        items.append(
            {
                "technology": tech,
                "version": version,
                "status": status,
                "eol_date": eol_date,
                "req_id": "STD-021",
                "evidence_path": path,
            }
        )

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

    counts = {
        "eol": sum(1 for it in items if it["status"] == "eol"),
        "approaching_eol": sum(1 for it in items if it["status"] == "approaching_eol"),
        "supported": sum(1 for it in items if it["status"] == "supported"),
        "unknown": sum(1 for it in items if it["status"] == "unknown"),
    }

    return {
        "catalog_version": EOL_CATALOG_VERSION,
        "reference_date": ref_dt.isoformat(),
        "counts": counts,
        "items": items,
    }
