"""Écarts de contrat avec un dépôt voisin, vus depuis l'audit d'un seul dépôt.

La comparaison demande les deux dépôts : elle est faite par le dossier d'application, avant les audits. L'audit n'en reprend que
ce qu'il peut relire dans sa propre source.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from myarchitec.common.models import Severity

_RULES = {"http": ("CONTRACT-HTTP", "STD-007", "Appel HTTP"), "grpc": ("CONTRACT-HTTP", "STD-007", "Appel gRPC"),
          "kafka": ("CONTRACT-MESSAGE", "STD-015", "Message"), "message": ("CONTRACT-MESSAGE", "STD-015", "Message")}
MAX_TOLD = 3


def contract_signals(gaps: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Un constat par nature d'échange et par dépôt voisin."""
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for g in gaps:
        groups.setdefault((g["kind"], g["source"], g["target"]), []).append(g)
    out = []
    for (kind, source, target), found in sorted(groups.items()):
        rule, requirement, what = _RULES[kind]
        told = " ".join(f"{g['observed'][0].upper()}{g['observed'][1:]}." for g in found[:MAX_TOLD]) + (f" Et {len(found) - MAX_TOLD} autre(s) échange(s)." if len(found) > MAX_TOLD else "")
        out.append({
            "rule_id": rule, "title": f"{what} de {source} vers {target} : les deux dépôts ne suivent plus le même contrat", "requirements": [requirement],
            "occurrences": len(found), "structural": True, "severity_cap": Severity.HIGH if any(g["severity"] == "élevée" for g in found) else Severity.MEDIUM,
            "matches": list({(s["path"], s["line"]): s for g in found for s in g["sites"]}.values()), "observation": f"Les sources des deux dépôts ont été comparées. {told} {found[0]['advice']}",
        })
    return out


__all__ = ["contract_signals"]
