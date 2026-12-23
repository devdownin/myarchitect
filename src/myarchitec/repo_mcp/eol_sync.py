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

def default_endoflife_fetcher(slug: str) -> list[dict[str, Any]]:
    """Interroge l'API publique JSON `endoflife.date` pour un produit donné."""
    url = f"https://endoflife.date/api/{slug}.json"
    req = urllib.request.Request(url, headers={"User-Agent": "myarchitec-eol-sync/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, dict)]


def catalog_entry(row: dict[str, Any]) -> dict[str, Any] | None:
    """Ligne d'`endoflife.date` réduite à ce que les documents publient. ``None`` si aucune fin de support n'est exploitable."""

    def value(raw: Any) -> str | bool | None:
        return raw if isinstance(raw, bool) or isinstance(raw, str) and ISO_DATE_RE.match(raw) else None

    if value(row.get("eol")) is None:
        return None
    out = {"eol": value(row["eol"]), "support": value(row.get("support")), "extended": value(row.get("extendedSupport")),
           "lts": value(row.get("lts")) or None}
    return {k: v for k, v in out.items() if v is not None}


def sync_eol_catalog(
    catalog_path: Path | None = None,
    fetcher: Callable[[str], list[dict[str, Any]]] | None = None,
    write: bool = False,
    today: date | None = None,
) -> dict[str, Any]:
    """Fusionne les cycles d'`endoflife.date` dans `eol_catalog.json`, pour chaque produit qu'il suit."""
    path = catalog_path or DEFAULT_CATALOG_PATH
    catalog = load_eol_catalog(path)
    fetch_fn = fetcher or default_endoflife_fetcher
    eff_date = today or date.today()
    updated_entries: list[dict[str, Any]] = []
    for slug, product in catalog["products"].items():
        for row in fetch_fn(slug):
            cycle, entry = str(row.get("cycle") or "").strip(), catalog_entry(row)
            if not cycle or entry is None:
                continue
            prev = product["cycles"].get(cycle)
            if prev != entry:
                product["cycles"][cycle] = entry
                updated_entries.append({"product": slug, "cycle": cycle, "old": prev, "new": entry})

    changed = bool(updated_entries)
    if changed:
        catalog["catalog_date"] = eff_date.isoformat()
        catalog["catalog_version"] = eff_date.strftime("%Y.%m")
        if write:
            path.write_text(dump_catalog(catalog), encoding="utf-8")

    return {
        "changed": changed,
        "written": bool(changed and write),
        "catalog_path": str(path),
        "catalog_version": catalog["catalog_version"],
        "catalog_date": catalog["catalog_date"],
        "products_synced": list(catalog["products"]),
        "updated_count": len(updated_entries),
        "updated_entries": updated_entries,
    }


def dump_catalog(catalog: dict[str, Any]) -> str:
    """JSON avec un cycle par ligne : une mise à jour se relit dans une PR."""
    text = json.dumps(catalog, indent=2, ensure_ascii=False)
    return re.sub(r"\{\s*(\"(?:eol|support|extended|lts)\":[^{}]*?)\s*\}", lambda m: "{" + re.sub(r"\s*\n\s*", " ", m[1]) + "}", text) + "\n"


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
