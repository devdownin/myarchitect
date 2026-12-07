"""Synchronisation du catalogue EOL local (`eol_catalog.json`) depuis `endoflife.date`."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from datetime import date
import json
from pathlib import Path
import re
import sys
from typing import Any
import urllib.request

from .eol import DEFAULT_CATALOG_PATH, load_eol_catalog

ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

PRODUCT_MAP: tuple[tuple[str, str], ...] = (
    ("openjdk", "java"),
    ("spring-boot", "spring_boot"),
    ("dotnet", "dotnet"),
    ("postgresql", "postgresql"),
    ("kafka", "kafka"),
    ("angular", "angular"),
    ("nodejs", "nodejs"),
)


def default_endoflife_fetcher(slug: str) -> list[dict[str, Any]]:
    """Interroge l'API publique JSON `endoflife.date` pour un produit donné."""
    url = f"https://endoflife.date/api/{slug}.json"
    req = urllib.request.Request(url, headers={"User-Agent": "myarchitec-eol-sync/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, dict)]


def _normalize_cycle_key(catalog_key: str, raw_cycle: str) -> str:
    cycle = raw_cycle.strip().lower()
    if catalog_key == "dotnet":
        if re.match(r"^\d+\.\d+$", cycle):
            return f"net{cycle}"
        if cycle == "core-3.1":
            return "netcoreapp3.1"
    return raw_cycle.strip()


def sync_eol_catalog(
    catalog_path: Path | None = None,
    fetcher: Callable[[str], list[dict[str, Any]]] | None = None,
    write: bool = False,
    today: date | None = None,
) -> dict[str, Any]:
    """Fusionne les dates EOL valides d'`endoflife.date` dans `eol_catalog.json`."""
    path = catalog_path or DEFAULT_CATALOG_PATH
    catalog = load_eol_catalog(path)
    fetch_fn = fetcher or default_endoflife_fetcher
    eff_date = today or date.today()

    updated_entries: list[dict[str, str]] = []
    products_synced: list[str] = []

    for slug, section_key in PRODUCT_MAP:
        section = dict(catalog.get(section_key) or {})
        rows = fetch_fn(slug)
        products_synced.append(section_key)
        for row in rows:
            raw_cycle = str(row.get("cycle") or "").strip()
            eol_val = row.get("eol")
            if not raw_cycle or not isinstance(eol_val, str) or not ISO_DATE_RE.match(eol_val):
                continue
            key = _normalize_cycle_key(section_key, raw_cycle)
            prev = section.get(key)
            if prev != eol_val:
                section[key] = eol_val
                updated_entries.append(
                    {"section": section_key, "cycle": key, "old": str(prev or ""), "new": eol_val}
                )
        catalog[section_key] = section

    changed = bool(updated_entries)
    if changed:
        catalog["catalog_date"] = eff_date.isoformat()
        catalog["catalog_version"] = eff_date.strftime("%Y.%m")
        if write:
            path.write_text(
                json.dumps(catalog, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

    return {
        "changed": changed,
        "written": bool(changed and write),
        "catalog_path": str(path),
        "catalog_version": catalog["catalog_version"],
        "catalog_date": catalog["catalog_date"],
        "products_synced": products_synced,
        "updated_count": len(updated_entries),
        "updated_entries": updated_entries,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Synchronise src/myarchitec/repo_mcp/eol_catalog.json avec endoflife.date",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Échoue (code 1) si le catalogue a une dérive.")
    mode.add_argument("--write", action="store_true", help="Met à jour eol_catalog.json sur disque.")
    args = parser.parse_args(argv)

    result = sync_eol_catalog(write=bool(args.write))
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if args.check and result["changed"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
