"""Pré-évaluation de STD-034 (versions supportées) à partir de `inventory.eol_assessment`.

Les versions sont lues dans les manifestes (pom.xml, build.gradle, *.csproj, package.json) et classées
par le catalogue EOL embarqué. On en tire :
- des indices au format de la pré-évaluation (``rule_id`` / ``requirements`` / ``matches``) pour les
  versions hors support (`EOL-001`) ou proches de la fin de support (`EOL-002`) ;
- un statut « conforme » provisoire quand toutes les versions détectées sont supportées ;
- une justification explicite quand une version est absente du catalogue (statut laissé non vérifiable).
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from myarchitec.common.models import Severity
from myarchitec.repo_mcp.frontend import COMMERCIAL, FLOATING, UNSPECIFIED
from myarchitec.repo_mcp.support_table import build_support_table, support_name

REQ_ID = "STD-034"


def _std034_items(eol: dict[str, Any] | None) -> list[dict[str, Any]]:
    return [it for it in (eol or {}).get("items") or [] if it.get("req_id") == REQ_ID]


def _label(item: dict[str, Any]) -> str:
    return f"{item['technology']} {item['version']}"


def _locate(source_root: Path | None, rel_path: str, version: str, known_line: int | None = None) -> dict[str, Any] | None:
    """Première ligne du manifeste qui contient la version (preuve `fichier:ligne` vérifiable)."""
    if source_root is None or not rel_path or not version:
        return None
    try:
        lines = (source_root / rel_path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    if known_line and known_line <= len(lines):  # la version installée n'est pas écrite dans le manifeste
        return {"path": rel_path, "line": known_line, "excerpt": lines[known_line - 1].strip()[:300]}
    for idx, line in enumerate(lines, 1):
        if version in line:
            return {"path": rel_path, "line": idx, "excerpt": line.strip()}
    return None


def eol_signals(eol: dict[str, Any] | None, source_root: Path | None) -> list[dict[str, Any]]:
    """Indices EOL-001 (hors support) et EOL-002 (fin de support proche) pour STD-034."""
    groups = {
        "eol": ("EOL-001", "Version hors support", Severity.HIGH),
        "approaching_eol": ("EOL-002", "Fin de support proche", Severity.MEDIUM),
    }
    signals: list[dict[str, Any]] = []
    for status, (rule_id, title, cap) in groups.items():
        items = [it for it in _std034_items(eol) if it.get("status") == status]
        if not items:
            continue
        matches = []
        for it in items:
            for path in it.get("evidence_paths") or [it.get("evidence_path")]:
                site = _locate(source_root, str(path or ""), str(it["version"]),
                               it.get("evidence_line") if path == it.get("evidence_path") else None)
                if site:
                    matches.append(site)
                    break
        detail = ", ".join(
            f"{_label(it)} (fin de support {it.get('eol_date') or 'inconnue'})" for it in items
        )
        signals.append(
            {
                "rule_id": rule_id,
                "title": f"{title} : {', '.join(_label(it) for it in items)}",
                "requirements": [REQ_ID],
                "occurrences": len(items),
                "matches": matches,
                "structural": True,
                "severity_cap": cap,
                "observation": (
                    f"Catalogue EOL {eol.get('catalog_version')} au {eol.get('reference_date')} : {detail}. "
                    "Version lue dans le manifeste ou le fichier de verrouillage ; vérifier qu'aucun support étendu n'est souscrit."
                ),
            }
        )
    return signals


def unfixed_versions(source_root: Path | None) -> list[str]:
    """Composants dont le dépôt ne fixe pas la version : leur fin de support ne se lit pas."""
    if source_root is None:
        return []
    rows = build_support_table(source_root)
    return list(dict.fromkeys(f"{support_name(r)} {r['version']} ({r['evidence']})" for r in rows
                              if r["version"] in (UNSPECIFIED, FLOATING) and r["product"] not in COMMERCIAL))


def std034_status(eol: dict[str, Any] | None, unfixed: Sequence[str] = ()) -> tuple[str, str] | None:
    """Statut provisoire de STD-034 hors indices : ("compliant" | "not_verifiable", justification).

    Retourne None si aucune version n'a été détectée (rien à dire de plus que l'initialisation).
    """
    items = _std034_items(eol)
    if not items:
        return None
    if any(it.get("status") in ("eol", "approaching_eol") for it in items):
        return None  # traité par les indices EOL-001 / EOL-002
    unknown = [it for it in items if it.get("status") != "supported"]
    if unknown:
        return (
            "not_verifiable",
            "Pré-évaluation déterministe : version(s) absente(s) du catalogue EOL "
            f"{eol.get('catalog_version')} ({', '.join(_label(it) for it in unknown)}) ; "
            "vérifier leur fin de support ou mettre à jour le catalogue (`eol_sync`).",
        )
    if unfixed:
        return (
            "not_verifiable",
            f"Pré-évaluation déterministe : les versions lues sont supportées ({', '.join(_label(it) for it in items)}), mais le dépôt n'en fixe pas toutes : "
            f"{', '.join(unfixed[:6])}. Fixer ces versions, ou les relever en production.",
        )
    return (
        "compliant",
        "Pré-évaluation déterministe : toutes les versions détectées sont supportées selon le catalogue EOL "
        f"{eol.get('catalog_version')} ({', '.join(_label(it) for it in items)}).",
    )
