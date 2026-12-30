"""Cohérence d'une application faite de plusieurs dépôts : ce qui est aligné, ce qui diverge, et par rapport à quoi.

Trois axes sont mesurés : le socle technique, les données et les contrats d'échange (voir ``contracts``). La référence est la cible de ``myarchitec.coherence.yml`` ou,
à défaut, la pratique de plus de la moitié des composants. Une version non lue n'est pas un écart, et aucune note
globale n'est calculée : une moyenne cacherait un écart grave derrière des versions alignées.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
import re
from typing import Any

import yaml

from myarchitec.common.errors import AuditError, ErrorCode

from .application_map import CALLS, INFRA_RE
from .contracts import contract_gaps
from .dependencies import find_cycles_tarjan
from .eol import PRODUCTS, find_cycle, support_of
from .frontend import FLOATING, UNSPECIFIED
from .shared_data import database_addresses, shared_databases
from .support_table import JAVA_PRODUCTS, build_support_table, support_name

COHERENCE_FILENAME = "myarchitec.coherence.yml"
MIN_COMPARED = 3  # en dessous, une majorité ne veut rien dire : les faits sont montrés sans taux
AXES = {"stack": "Socle technique", "data": "Frontières et données", "contracts": "Contrats d'échange"}
DATA_SUBJECTS = {"data": "données partagées", "calls": "appels en boucle", "contracts": "contrats d'échange"}
_ENTRY_KEYS = {"subject", "repositories", "reason", "review"}


def _fail(message: str) -> AuditError:
    return AuditError(ErrorCode.INVALID_INPUT, f"`{COHERENCE_FILENAME}` : {message}")


def load_target(folders: Sequence[Path], repositories: Sequence[str]) -> dict[str, Any]:
    """``{"reference": {produit: version}, "accepted": [...]}`` ; vide sans fichier, refusé s'il désigne un inconnu."""
    path = next((f / COHERENCE_FILENAME for f in folders if (f / COHERENCE_FILENAME).is_file()), None)
    if path is None:
        return {"declared": False, "reference": {}, "accepted": []}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
    except yaml.YAMLError as exc:
        raise _fail("YAML invalide.") from exc
    reference, accepted = (data.get("reference") or {}, data.get("accepted") or []) if isinstance(data, dict) else (None, None)
    if not isinstance(reference, dict) or not isinstance(accepted, list) or set(data) - {"reference", "accepted"}:
        raise _fail("attend `reference:` (produit et version) et `accepted:` (liste d'écarts acceptés).")
    known = {"java", *PRODUCTS} - JAVA_PRODUCTS
    if unknown := sorted(str(k) for k in reference if k not in known):
        raise _fail(f"produit(s) inconnu(s) {', '.join(unknown)}. Produits suivis : {', '.join(sorted(known))}.")
    if bad := sorted(k for k, v in reference.items() if not re.match(r"\d", str(v))):
        raise _fail(f"version attendue pour {', '.join(bad)}, par exemple `spring-boot: \"3.5\"`.")
    entries = []
    for x in accepted:
        if not isinstance(x, dict) or not {"subject", "reason"} <= set(x) <= _ENTRY_KEYS or not str(x["reason"] or "").strip():
            raise _fail("chaque écart accepté attend `subject` et `reason`, et peut donner `repositories` et `review`.")
        if x["subject"] not in known | set(DATA_SUBJECTS):
            raise _fail(f"sujet inconnu `{x['subject']}`. Attendu : un produit suivi, {', '.join(f'`{s}`' for s in DATA_SUBJECTS)}.")
        repos = x.get("repositories") or []
        if not isinstance(repos, list) or (missing := sorted({str(r) for r in repos} - set(repositories))):
            raise _fail(f"`repositories` attend une liste de dépôts connus{' ; inconnus : ' + ', '.join(missing) if isinstance(repos, list) else ''}.")
        try:
            review = date.fromisoformat(str(x["review"])) if x.get("review") else None
        except ValueError as exc:
            raise _fail(f"date de revue illisible `{x['review']}`, attendue au format AAAA-MM-JJ.") from exc
        entries.append({"subject": str(x["subject"]), "repositories": [str(r) for r in repos], "reason": str(x["reason"]).strip(), "review": review})
    # `spring-boot: 3.10` sans guillemets est lu 3.1 par YAML : le dire plutôt que comparer à la mauvaise version.
    if floats := sorted(k for k, v in reference.items() if isinstance(v, float)):
        raise _fail(f"mettre la version entre guillemets pour {', '.join(floats)} : sans eux, YAML lit 3.10 comme 3.1.")
    return {"declared": True, "reference": {str(k): str(v) for k, v in reference.items()}, "accepted": entries}


def _line(product: str, version: str) -> str:
    """La branche suivie par l'éditeur : un correctif d'écart n'est pas une incohérence."""
    found = find_cycle(product, version)
    return found[0] if found else ".".join(re.findall(r"\d+", version)[:2])


def _order(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def _support(product: str, line: str, today: date) -> str | None:
    """``past``, une date de fin, ``none`` si aucune n'est annoncée, ``None`` si le catalogue ne dit rien."""
    found = find_cycle(product, line)
    if not found and (cycles := (PRODUCTS.get(product) or {}).get("cycles")):
        # Le catalogue ne garde pas les plus vieilles branches : celle d'avant la première, elle-même finie, l'est aussi.
        oldest = min(cycles, key=_order)
        return "past" if _order(line) < _order(oldest) and _support(product, oldest, today) == "past" else None
    end = support_of(product, found[1], today)["end"] if found else None
    return "past" if end and end not in ("none", "past") and date.fromisoformat(end) < today else end


def _stack(root: Path, parts: Sequence[dict[str, Any]], target: Mapping[str, Any], today: date,
           extra_excludes: Sequence[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    read: dict[str, dict[str, Any]] = {}
    for part in parts:
        for row in build_support_table(root / part["path"], extra_excludes):
            key = "java" if row["product"] in JAVA_PRODUCTS else row["product"]
            item = read.setdefault(key, {"product": row["product"], "name": "Java" if key == "java" else support_name(row), "versions": {}, "unread": []})
            if row["version"] in (UNSPECIFIED, FLOATING):
                item["unread"].append(part["name"])
                continue
            evidence = row["evidence"] if part["path"] == "." else f"{part['path']}/{row['evidence']}"
            item["versions"].setdefault(part["name"], []).append({"version": row["version"], "line": _line(row["product"], row["version"]), "evidence": evidence})
    measures, gaps = [], []
    for key, item in read.items():
        versions, wanted = item["versions"], target["reference"].get(key)
        item["unread"] = sorted(set(item["unread"]) - set(versions))
        if not versions or (len(versions) < 2 and not wanted):
            continue
        votes = Counter(line for found in versions.values() for line in {v["line"] for v in found})
        top, count = max(votes.items(), key=lambda x: (x[1], _order(x[0])))
        if wanted:
            reference, basis = _line(item["product"], wanted), "declared"
        elif len(versions) >= MIN_COMPARED and count * 2 > len(versions):
            reference, basis = top, "majority"
        else:
            reference, basis = None, "none"
        out = {} if reference is None else {n: [v for v in found if v["line"] != reference] for n, found in versions.items()}
        out = {n: v for n, v in out.items() if v}
        measure = {"axis": "stack", "subject": key, "name": item["name"], "reference": reference, "basis": basis, "lines": len(votes),
                   "compared": len(versions), "aligned": None if reference is None else len(versions) - len(out), "versions": versions,
                   "unread": item["unread"], "reference_support": _support(item["product"], reference, today) if reference else None}
        measures.append(measure)
        for part, found in out.items():
            seen = max(found, key=lambda v: _order(v["line"]))
            ahead = _order(seen["line"]) > _order(str(reference))
            ended = _support(item["product"], seen["line"], today) == "past"
            stale = measure["reference_support"] == "past"
            if basis == "declared":
                advice = "En avance sur la cible : mettre la cible à jour ou accepter l'écart." if ahead else f"Passer à {reference}, la cible déclarée."
            elif ahead and stale:
                advice = f"Ne pas revenir à {reference}, qui n'est plus maintenue : {'viser une version maintenue pour tous' if ended else 'faire monter les autres'}."
            elif ahead:
                advice = f"En avance sur les autres : choisir la version commune, {reference} ou {seen['line']}."
            else:
                advice = "Aucune des deux versions n'est maintenue : viser une version maintenue pour tous." if stale else f"Rejoindre {reference}, la version de la majorité."
            gaps.append({"axis": "stack", "subject": key, "name": item["name"], "parts": [part], "expected": reference, "basis": basis,
                         "observed": ", ".join(v["version"] for v in found), "evidence": [v["evidence"] for v in found],
                         "severity": "moyenne" if ended or basis == "declared" and not ahead else "info", "advice": advice})
    return measures, gaps


def _data(root: Path, parts: Sequence[dict[str, Any]], links: Sequence[dict[str, Any]],
          extra_excludes: Sequence[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    folders = {p["name"]: [root / p["path"]] for p in parts}
    at = {p["name"]: "" if p["path"] == "." else f"{p['path']}/" for p in parts}
    addresses = {n: database_addresses(found[0], extra_excludes) for n, found in folders.items()}
    gaps: list[dict[str, Any]] = []
    for d in shared_databases(addresses, folders, extra_excludes):
        name = d["datastore"].partition(" (")[0]
        tables, unsure = [t["table"] for t in d["tables"]], d["applications_without_server"]
        seen = f"base `{d['datastore']}` commune" + (f", {len(tables)} table(s) commune(s) : {', '.join(tables[:5])}{'…' if len(tables) > 5 else ''}" if tables else "")
        gaps.append({"axis": "data", "subject": "data", "name": "Base partagée", "parts": d["applications"], "expected": "un seul propriétaire", "basis": "rule",
                     "observed": seen, "evidence": [f"{at[a]}{addresses[a][name]['evidence']}" for a in d["applications"]],
                     "severity": "élevée" if tables else "moyenne",
                     "advice": f"Serveur non écrit pour {', '.join(unsure)} : vérifier d'abord que c'est la même base." if unsure
                     else "Donner chaque table à un seul composant ; les autres passent par son API ou ses messages."})
    covered = [set(g["parts"]) for g in gaps]
    for x in links:
        pair = {x["source"], x["target"]}
        if x["kind"] == "database" and not any(pair <= c for c in covered):
            # Le propriétaire de la table n'est pas en écart : c'est l'autre qui s'accroche à ses données.
            gaps.append({"axis": "data", "subject": "data", "name": "Donnée d'un autre composant", "parts": [x["source"]] if x["label"].startswith("clé") else sorted(pair), "expected": "un seul propriétaire", "basis": "rule",
                         "observed": f"{x['label']} de {x['target']}" if x["label"].startswith("clé") else x["label"],
                         "evidence": [*x["sends"], *x["receives"]], "severity": "élevée",
                         "advice": "Garder l'identifiant sans contrainte en base, et vérifier par l'API du propriétaire." if x["label"].startswith("clé")
                         else "Donner chaque table à un seul composant ; les autres passent par son API ou ses messages."})
    holders = {p["name"] for p in parts if p["datastores"] or addresses[p["name"]]} | {n for g in gaps for n in g["parts"]}
    entangled = {n for g in gaps for n in g["parts"]}
    measures = [{"axis": "data", "subject": "data", "name": "Données à un seul propriétaire", "compared": len(holders), "aligned": len(holders - entangled),
                 "parts": sorted(holders), "basis": "rule"}] if holders else []
    calls = [(x["source"], x["target"]) for x in links if x["kind"] in CALLS and not (INFRA_RE.search(x["source"]) or INFRA_RE.search(x["target"]))]
    loops = find_cycles_tarjan([p["name"] for p in parts], calls)
    for loop in loops:
        inside = [x for x in links if x["kind"] in CALLS and x["source"] in loop and x["target"] in loop]
        gaps.append({"axis": "data", "subject": "calls", "name": "Appels en boucle", "parts": loop, "expected": "des appels sans boucle", "basis": "rule",
                     "observed": ", ".join(f"{x['source']} → {x['target']}" for x in inside), "evidence": [x["sends"][0] for x in inside if x["sends"]],
                     "severity": "moyenne", "advice": "Aucun de ces composants ne se livre ni ne s'arrête seul : remplacer un des appels par un message."})
    if calls:
        measures.append({"axis": "data", "subject": "calls", "name": "Appels sans boucle", "compared": len(parts), "aligned": len(parts) - len({n for x in loops for n in x}),
                         "parts": [p["name"] for p in parts], "basis": "rule"})
    return measures, gaps


def measure_coherence(root: Path, parts: Sequence[dict[str, Any]], links: Sequence[dict[str, Any]], target: Mapping[str, Any] | None = None, *,
                      today: date | None = None, extra_excludes: Sequence[str] = (), contracts: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """``{"declared", "measures", "gaps", "accepted"}`` d'une application ; ``parts`` et ``links`` viennent d'``application_map``.

    ``contracts`` : le résultat de ``compare_contracts`` ; sans lui, les contrats ne sont pas mesurés.
    """
    now = today or date.today()
    target = target or {"declared": False, "reference": {}, "accepted": []}
    stack, stack_gaps = _stack(root, parts, target, now, extra_excludes)
    data, data_gaps = _data(root, parts, links, extra_excludes)
    agreed, contract = contract_gaps(contracts, [p["name"] for p in parts]) if contracts else ([], [])
    repo_of = {p["name"]: p["repository"] for p in parts}
    gaps, accepted = [], []
    for g in [*stack_gaps, *data_gaps, *contract]:
        repos = {repo_of[n] for n in g["parts"]}
        waiver = next((w for w in target["accepted"] if w["subject"] == g["subject"] and (not w["repositories"] or repos <= set(w["repositories"]))), None)
        if waiver:
            g["accepted"] = {"reason": waiver["reason"], "review": waiver["review"].isoformat() if waiver["review"] else None,
                             "expired": bool(waiver["review"] and waiver["review"] < now)}
        (accepted if waiver and not g["accepted"]["expired"] else gaps).append(g)
    rank = {"élevée": 0, "moyenne": 1, "info": 2}
    return {"declared": target["declared"], "measures": [*stack, *data, *agreed], "gaps": sorted(gaps, key=lambda g: (rank[g["severity"]], g["subject"], g["parts"])),
            "accepted": accepted}


def coherence_summary(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Une ligne par axe mesuré : points alignés sur points comparés. Un axe sans référence n'a pas de taux."""
    out = []
    for axis, title in AXES.items():
        rows = [m for m in result["measures"] if m["axis"] == axis]
        rated = [m for m in rows if m["aligned"] is not None and m["subject"] != "calls"]  # une boucle se compte, elle ne se moyenne pas
        out.append({"axis": axis, "title": title, "aligned": sum(m["aligned"] for m in rated), "compared": sum(m["compared"] for m in rated),
                    "without_reference": [m["name"] for m in rows if m["aligned"] is None and m["lines"] > 1],
                    "gaps": sum(g["axis"] == axis for g in result["gaps"]), "accepted": sum(g["axis"] == axis for g in result["accepted"])})
    return out


__all__ = ["AXES", "COHERENCE_FILENAME", "coherence_summary", "load_target", "measure_coherence"]
