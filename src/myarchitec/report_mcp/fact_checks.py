"""Contradictions entre livrables : le même fait, lu dans l'audit, le DAA, le DAT et le DEX, doit y être le même."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any


def _read(*paths: Path) -> dict[str, Any] | None:
    for p in paths:
        if p.is_file():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                return data
    return None


def _cycles(audit: dict[str, Any] | None, bundle: dict[str, Any] | None, daa: dict[str, Any] | None, dat: dict[str, Any] | None) -> dict[str, tuple[int, int]]:
    """Livrable -> (cycles entre modules, cycles entre paquets)."""
    out: dict[str, tuple[int, int]] = {}
    graph = (bundle or {}).get("dependency_graph")
    if audit is not None and isinstance(graph, dict):
        out["audit"] = (len((graph.get("module_graph") or {}).get("cycles") or []), len((graph.get("package_graph") or {}).get("cycles") or []))
    comp = (daa or {}).get("components") or {}
    if "package_cycles" in comp:
        packages = comp["cycles"] if comp.get("level") == "package" else comp["package_cycles"]
        out["DAA"] = (len(comp["cycles"]) if comp.get("level") == "module" else 0, len(packages))
    fact = next((f for f in (dat or {}).get("facts") or [] if f.get("fact_id") == "FACT-CYCLES"), None)
    if fact and (m := re.match(r"(\d+) cycle\(s\) entre modules.*?(\d+) cycle\(s\) entre paquets", str(fact.get("value")))):
        out["DAT"] = (int(m[1]), int(m[2]))
    return out


def _calls(daa: dict[str, Any] | None, dat: dict[str, Any] | None, dex: dict[str, Any] | None) -> dict[str, set[tuple[str, str]]]:
    """Livrable -> appels entre services."""
    out: dict[str, set[tuple[str, str]]] = {}
    for name, links in (("DAA", (daa or {}).get("service_links")), ("DEX", ((dex or {}).get("facts") or {}).get("service_links"))):
        if links is not None:
            out[name] = {(x["source"], x["target"]) for x in links}
    diagram = next((d for d in (dat or {}).get("c4_diagrams") or [] if d.get("level") == "container"), None)
    if diagram:
        names = {e["id"]: e["name"] for e in diagram.get("elements") or [] if e.get("kind") == "container"}
        out["DAT"] = {(names[r["source_id"]], names[r["target_id"]]) for r in diagram.get("relations") or []
                      if r["source_id"] in names and r["target_id"] in names
                      and not str(r.get("technology") or r.get("protocol") or "").endswith("Docker Compose")}  # un branchement local, que les autres ne lisent pas
        if len(names) >= 14:  # le diagramme est plafonné : il ne montre que des appels entre services dessinés
            out = {k: {x for x in v if set(x) <= set(names.values())} for k, v in out.items()}
    return out


def compare_facts(root: Path, audit: dict[str, Any] | None, dat: dict[str, Any] | None) -> tuple[int, list[tuple[str, dict[str, Any]]], list[str]]:
    """``(comparaisons, contradictions, avertissements)`` ; un livrable absent ou d'une version antérieure n'est pas comparé."""
    daa = _read(root / "daa" / "daa-knowledge.json", root / "daa-knowledge.json")
    dex = _read(root / "dex" / "dex-knowledge.json", root / "dex-knowledge.json")
    bundle = _read(root / "work" / "discovery-bundle.json")
    checked = 0
    errors: list[tuple[str, dict[str, Any]]] = []
    warnings: list[str] = []

    commits = {name: str(c).lower().removeprefix("sha256:").strip()[:7] for name, c in (
        ("audit", ((audit or {}).get("metadata") or {}).get("commit")), ("DAA", ((daa or {}).get("source") or {}).get("commit")),
        ("DAT", (((dat or {}).get("generation_metadata") or {}).get("git") or {}).get("commit_sha")),
        ("DEX", ((dex or {}).get("source") or {}).get("commit"))) if c and str(c).lower() != "n/a"}
    if len(commits) > 1:
        checked += 1
        if len(set(commits.values())) > 1:
            errors.append(("Livrables produits sur des versions différentes du code : " + ", ".join(f"{k} {v}" for k, v in commits.items())
                           + ". Relancez l'analyse complète.", {"commits": commits}))
            return checked, errors, warnings  # comparer les faits de deux versions n'aurait pas de sens

    cycles = _cycles(audit, bundle, daa, dat)
    if len(cycles) > 1:
        checked += 1
        if len(set(cycles.values())) > 1:
            errors.append(("Nombre de cycles de dépendances différent : " + ", ".join(f"{k} {m} entre modules et {p} entre paquets"
                           for k, (m, p) in cycles.items()) + ".", {"cycles": cycles}))
    std001 = next((e for e in (audit or {}).get("compliance_matrix") or [] if e.get("req_id") == "STD-001"), None)
    if std001 and cycles:
        checked += 1
        reviewed = (std001.get("human_review") or {}).get("status") in ("validated", "waived")
        if std001.get("status") == "compliant" and any(sum(c) for c in cycles.values()) and not reviewed:
            errors.append(("STD-001 est conforme alors qu'un cycle de dépendances est lu dans le code.", {"req_id": "STD-001", "cycles": cycles}))

    calls = _calls(daa, dat, dex)
    if len(calls) > 1:
        checked += 1
        every = set().union(*calls.values())
        for pair in sorted(p for p in every if any(p not in v for v in calls.values())):
            absent = [k for k, v in calls.items() if pair not in v]
            errors.append((f"Appel « {pair[0]} → {pair[1]} » présent dans {', '.join(k for k in calls if k not in absent)}, absent de {', '.join(absent)}.",
                           {"source": pair[0], "target": pair[1]}))

    if audit is not None and dat is not None:
        kinds = {str(d.get("kind")) for d in (audit.get("inventory") or {}).get("deployment") or [] if isinstance(d, dict)}
        runtime = dat.get("runtime") or {}
        told = any(w.get("platform") not in ("compose", "aspire", "aspire-local") for w in runtime.get("workloads") or []) or runtime.get("unrendered_charts") or runtime.get("limits")
        checked += 1
        if kinds & {"kubernetes_manifest", "helm_chart"} and not told:
            warnings.append("L'audit cite des manifestes Kubernetes ou Helm que le DAT ne mentionne pas.")
    return checked, errors, warnings
