"""« Quoi de neuf » : ce qui a changé depuis le dossier précédent.

À chaque dossier, les faits utiles sont gardés dans ``work/dossier-state.json``, avec ceux du dossier d'avant. La
comparaison porte sur ces faits, jamais sur le texte des documents. Reconstruire le même dossier ne déplace pas le point
de comparaison ; relancer l'analyse du même commit non plus.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date
import json
from pathlib import Path
import re
import subprocess
from typing import Any

from myarchitec import __version__
from myarchitec.common.governance import compute_cat_verdict, format_score
from myarchitec.common.project import current_project

from .carry_over import finding_key

STATE_NAME = "dossier-state.json"
_SCHEMA = 1
_STATUS = {"compliant": "conforme", "partially_compliant": "indice ou écart partiel", "non_compliant": "non conforme",
           "not_applicable": "non applicable", "not_verifiable": "sans preuve", "waived": "sous dérogation"}
_SEVERITY = {"critical": "critique", "high": "élevée", "medium": "moyenne", "low": "faible", "info": "info"}
_RANK = {s: i for i, s in enumerate(_SEVERITY)}
_TABLE = {"created": "créée", "dropped": "supprimée", "renamed": "renommée", "modified": "modifiée"}
_REVIEW = {"validated": "validé", "contested": "contesté", "waived": "sous dérogation"}
_ROWS = 15


def _read(*paths: Path) -> dict[str, Any]:
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            return data
    return {}


def read_documents(folder: Path) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    return (_read(folder / "audit-results.json"), _read(folder / "daa" / "daa-knowledge.json", folder / "daa-knowledge.json"),
            _read(folder / "dat" / "dat-knowledge.json", folder / "dat-knowledge.json"))


def _endpoints(items: Iterable[dict[str, Any]]) -> dict[str, dict[str, str]]:
    """Par route, les méthodes qui y répondent : un préfixe non résolu donne la même route à plusieurs contrôleurs."""
    out: dict[str, dict[str, str]] = {}
    for e in items:
        out.setdefault(f"{e['method']} {e['route']}", {})[str(e["handler"])] = e["evidence"]
    return out


def dossier_facts(audit: dict[str, Any], daa: dict[str, Any], dat: dict[str, Any], tool: str) -> dict[str, Any]:
    """Faits comparables d'un dossier. Une partie absente vaut ``None`` : elle ne se compare pas."""
    meta, src = audit.get("metadata") or {}, daa.get("source") or {}
    gen = dat.get("generation_metadata") or {}
    git = gen.get("git") or {}
    model_src = (daa.get("data_model") or {}).get("source") or {}
    facts: dict[str, Any] = {
        "tool": tool,
        "project": meta.get("project_slug") or daa.get("project_name") or dat.get("component_id"),
        "run": audit.get("audit_id") or gen.get("generated_at") or daa.get("generated_at"),
        "date": str(meta.get("audit_date") or daa.get("generated_at") or gen.get("generated_at") or "")[:10],
        "branch": meta.get("branch") or src.get("branch") or git.get("branch"),
        "commit": meta.get("commit") or src.get("commit") or git.get("commit_sha"),
        "content": meta.get("directory_sha256") or model_src.get("directory_sha256"),
        "audit": None, "daa": None, "dat": None, "support": None, "questions": None,
    }
    if audit:
        findings: dict[str, Any] = {}
        for f in audit.get("findings") or []:
            title, reqs = finding_key(f)
            proof = (f.get("proofs") or [{}])[0]
            findings.setdefault("|".join((title, *reqs)), {
                "title": f["title"].removeprefix("[Indice automatique] "), "severity": f["severity"],
                "evidence": f"{proof.get('path')}:{proof.get('start_line')}" if proof.get("path") else "",
                "review": (f.get("human_review") or {}).get("status") or "pending"})
        matrix = audit.get("compliance_matrix") or []
        cat = compute_cat_verdict(matrix)
        stats = audit["summary"]["compliance_stats"]
        facts["audit"] = {
            "referential": f"{meta.get('referential')} v{meta.get('referential_version')}",
            "verdict": cat.verdict if cat.entries else None, "score": format_score(audit["summary"])[0], "evaluated": stats["evaluable"],
            "requirements": {e["req_id"]: {"status": "waived" if (e.get("human_review") or {}).get("status") == "waived" else e["status"], "label": e["requirement"], "blocking": e.get("gate") == "blocking_cat"} for e in matrix},
            "findings": findings}
    if daa:
        i = daa["interfaces"]
        facts["daa"] = {
            "endpoints": _endpoints(i["endpoints"]),
            "messages": {f"{m['topic']} ({str(m['kind']).replace('_', ' ')})": m["evidence"] for m in i["messages"]},
            "jobs": {j["name"]: j["evidence"] for j in i["jobs"]},
            "datastores": {d["name"]: "" for d in i["datastores"]},
            "components": {n["label"]: "" for n in daa["components"]["nodes"]} if daa["components"].get("level") == "module" else None,
            "data_model": daa["data_model"]}
    if dat:
        runtime = dat.get("runtime") or {}
        facts["dat"] = {
            "workloads": {" · ".join(x for x in (w["name"], w.get("platform"), w.get("environment"), w.get("namespace")) if x):
                          {"images": w.get("images") or [], "replicas": w.get("replicas"), "evidence": w.get("evidence") or ""}
                          for w in runtime.get("workloads") or []},
            "alerts": {f"{x['title']} : {x['detail']}": (x.get("evidence") or [""])[0] for x in runtime.get("findings") or [] if x.get("severity") == "high"}}
    support = daa.get("support") if "support" in daa else dat.get("support")
    if support is not None:
        facts["support"] = support
    if daa or dat:
        facts["questions"] = {
            "open": {q.get("topic") or q["question"]: q["question"] for q in [*(daa.get("questions") or []), *(dat.get("open_questions") or [])]},
            "answered": {a["topic"]: {"question": a["question"], "author": a["author"], "date": a["date"]}
                         for a in [*(daa.get("answers") or []), *(dat.get("answered_questions") or [])]}}
    return facts


def _identity(facts: dict[str, Any]) -> tuple[Any, ...]:
    return facts["commit"] or facts["content"] or facts["date"], facts["branch"], facts["tool"]


def _write_state(out: Path, state: dict[str, Any]) -> None:
    path = out / "work" / STATE_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def _state(folder: Path) -> dict[str, Any]:
    state = _read(folder / "work" / STATE_NAME)
    return state if state.get("schema") == _SCHEMA and isinstance(state.get("current"), dict) else {}


def remember_dossier(out: str | Path, previous: str | Path | None = None) -> bool:
    """À appeler avant une analyse : garde les faits du dossier en place, ou de celui de ``previous``.

    Sert aux dossiers produits avant l'existence de ``dossier-state.json`` et à la CI, où le dossier de sortie est vide.
    """
    out = Path(out)
    if previous is None and _state(out):
        return True
    folder = Path(previous).expanduser() if previous is not None else out
    facts = (_state(folder) or {}).get("current")
    if facts is None:
        audit, daa, dat = read_documents(folder)
        if not (audit or daa or dat):
            return False
        version = (((dat.get("generation_metadata") or {}).get("generator") or {}).get("version")) or ""
        try:
            facts = dossier_facts(audit, daa, dat, version)
        except (KeyError, TypeError, AttributeError):  # JSON d'une version trop ancienne
            return False
    _write_state(out, {"schema": _SCHEMA, "current": facts, "previous": None})
    return True


def update_state(out: Path, audit: dict[str, Any], daa: dict[str, Any], dat: dict[str, Any]) -> dict[str, Any] | None:
    """Enregistre le dossier courant et retourne les faits auxquels le comparer, s'il y en a."""
    now = dossier_facts(audit, daa, dat, __version__)
    state = _state(out)
    current, previous = state.get("current"), state.get("previous")
    if current is not None and current.get("project") != now["project"]:
        current = previous = None  # le dossier de sortie a servi à une autre application
    if current is not None and current["run"] != now["run"] and (previous is None or _identity(current) != _identity(now)):
        previous = current
    _write_state(out, {"schema": _SCHEMA, "current": now, "previous": previous})
    return previous


def _delta(old: dict[str, Any] | None, new: dict[str, Any] | None) -> tuple[list[str], list[str]]:
    if old is None or new is None:
        return [], []
    return sorted(set(new) - set(old)), sorted(set(old) - set(new))


def _routes(old: dict[str, dict[str, str]], new: dict[str, dict[str, str]]) -> tuple[dict[str, str], dict[str, str]]:
    """Points d'entrée des deux dossiers. Une route servie par une seule méthode reste la même si la méthode change de nom."""
    sides: tuple[dict[str, str], dict[str, str]] = {}, {}
    for route in dict.fromkeys([*old, *new]):
        shared = max(len(old.get(route, {})), len(new.get(route, {}))) > 1
        for side, handlers in zip(sides, (old.get(route, {}), new.get(route, {})), strict=True):
            side.update({f"{route} ({h})" if shared else route: ev for h, ev in handlers.items()})
    return sides


def _commits(old: str | None, new: str | None) -> int | None:
    """Nombre de commits entre les deux, si le dépôt local les contient et que l'un descend de l'autre."""
    project = current_project()
    if project is None or not all(c and re.fullmatch(r"[0-9a-f]{40,64}", c) for c in (old, new)) or not Path(project.source).is_dir():
        return None
    try:
        for args in (["merge-base", "--is-ancestor", str(old), str(new)], ["rev-list", "--count", f"{old}..{new}"]):
            got = subprocess.run(["git", *args], cwd=project.source, capture_output=True, text=True, timeout=30, check=False)
            if got.returncode:
                return None
    except (OSError, subprocess.SubprocessError):
        return None
    return int(got.stdout.strip() or 0)


def _support(old: dict[str, Any], new: dict[str, Any]) -> list[dict[str, Any]]:
    """Versions changées, puis versions inchangées dont le support a pris fin depuis."""
    if old["support"] is None or new["support"] is None:
        return []
    from myarchitec.repo_mcp.support_table import support_name, support_rows

    def by_product(table: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {}
        for r in table:
            out.setdefault("java" if r["generic_java"] or support_name(r).startswith("Java") else r["product"], []).append(r)
        return out

    a, b = by_product(old["support"]), by_product(new["support"])
    out = []
    for key in dict.fromkeys([*b, *a]):
        before, after = [r["version"] for r in a.get(key, [])], [r["version"] for r in b.get(key, [])]
        row = (b.get(key) or a[key])[0]
        end = support_rows([row])[0][3] if key in b else "–"
        if sorted(before) != sorted(after):
            out.append({"name": support_name(row), "before": ", ".join(before) or "absent", "after": ", ".join(after) or "retiré", "end": end,
                        "evidence": row["evidence"] if key in b else ""})
            continue
        for r in b.get(key, []):
            then = support_rows([r], _day(old["date"]))[0][3]
            now = support_rows([r])[0][3]
            if "dépassée" in now and "dépassée" not in then:
                out.append({"name": support_name(r), "before": r["version"], "after": "inchangée", "end": now, "evidence": r["evidence"]})
    return out


def _day(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        return date.today()


def _tables(old: dict[str, Any], new: dict[str, Any]) -> tuple[list[dict[str, Any]], int, int, bool]:
    """Tables changées, écarts code/scripts apparus et résolus, et si la comparaison a eu lieu."""
    a, b = old["data_model"], new["data_model"]
    if a.get("schema_version") != b.get("schema_version"):
        return [], 0, 0, False
    from myarchitec.repo_mcp.data_model_diff import compare_models

    from .doc_impact import CHANGE_LABELS

    try:
        diff = compare_models(a, b)
    except (KeyError, TypeError):
        return [], 0, 0, False
    many = len({t["service"] for t in diff["tables"]}) > 1
    rows = []
    for t in diff["tables"]:
        changes = t["code"] or t["database"]
        if t["change"] not in _TABLE or not changes:
            continue
        details = [f"{CHANGE_LABELS[c['kind']]} `{c['column']}`, {c['detail']}" if c["column"] else c["detail"] for c in changes]
        rows.append({"name": f"{t['service']} / {t['table']}" if many and t["service"] else t["table"], "change": t["change"],
                     "detail": " ; ".join(details[:4]) + (f" ; et {len(details) - 4} autres" if len(details) > 4 else ""),
                     "evidence": "" if t["change"] == "dropped" else next((c["evidence"] for c in changes if c.get("side") != "base" and c["evidence"]), "")})
    return rows, len(diff["introduced_mismatches"]), len(diff["resolved_mismatches"]), True


def compare_dossiers(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Écarts entre deux jeux de faits."""
    out: dict[str, Any] = {
        "since": {k: old[k] for k in ("date", "commit", "branch", "tool")}, "now": {k: new[k] for k in ("date", "commit", "branch", "tool")},
        "notes": [], "verdict": None, "requirements": [], "new_findings": [], "gone_findings": [], "reviews": [], "support": _support(old, new),
        "interfaces": [], "tables": [], "mismatches": (0, 0), "workloads": [], "alerts": [], "answered": [], "asked": [], "closed": []}
    if old["tool"] != new["tool"]:
        out["notes"].append(f"Argos Architect est passé de {old['tool'] or 'une version antérieure'} à {new['tool']} : une partie des écarts peut venir de l'outil, pas du code.")
    if old["branch"] and new["branch"] and old["branch"] != new["branch"]:
        out["notes"].append(f"La branche analysée a changé : `{old['branch']}`, puis `{new['branch']}`.")
    a, b = old["audit"], new["audit"]
    if a and b:
        if a["referential"] != b["referential"]:
            out["notes"].append(f"Le référentiel d'audit a changé : {a['referential']}, puis {b['referential']}.")
        added, removed = _delta(a["requirements"], b["requirements"])
        if added or removed:
            out["notes"].append(f"Le périmètre de l'audit a changé : {len(added)} exigence(s) ajoutée(s), {len(removed)} retirée(s).")
        if a["verdict"] != b["verdict"] and a["verdict"] and b["verdict"]:
            out["verdict"] = (a["verdict"], b["verdict"])
        out["score"] = (a["score"], b["score"]) if a["score"] != b["score"] and "N/S" not in (a["score"], b["score"]) else None
        out["requirements"] = sorted(
            ({"id": k, "label": r["label"], "before": a["requirements"][k]["status"], "after": r["status"], "blocking": r["blocking"]}
             for k, r in b["requirements"].items() if k in a["requirements"] and a["requirements"][k]["status"] != r["status"]),
            key=lambda r: (not r["blocking"], r["after"] != "non_compliant", r["id"]))
        fresh, gone = _delta(a["findings"], b["findings"])
        out["new_findings"] = sorted((b["findings"][k] for k in fresh), key=lambda f: (_RANK[f["severity"]], f["title"]))
        out["gone_findings"] = sorted((a["findings"][k] for k in gone), key=lambda f: (_RANK[f["severity"]], f["title"]))
        out["reviews"] = [{**f, "id": k} for k, f in b["findings"].items()
                          if k in a["findings"] and f["review"] in _REVIEW and f["review"] != a["findings"][k]["review"]]
    c, d = old["daa"], new["daa"]
    if c and d:
        for key, label in (("components", "Module"), ("endpoints", "Point d'entrée"), ("messages", "Échange de messages"), ("jobs", "Traitement planifié"),
                           ("datastores", "Base ou service de données")):
            if key == "endpoints":
                before, after = _routes(c[key], d[key])
            else:
                before, after = c[key], d[key]
            added, removed = _delta(before, after)
            if added or removed:
                out["interfaces"].append({"label": label, "added": [(x, after[x]) for x in added], "removed": removed})
        out["tables"], introduced, resolved, done = _tables(c, d)
        out["mismatches"] = (introduced, resolved)
        if not done:
            out["notes"].append("Les modèles de données ne sont pas comparables : ils ont été écrits par deux versions de l'outil.")
    e, f = old["dat"], new["dat"]
    if e and f:
        added, removed = _delta(e["workloads"], f["workloads"])
        rows = [(n, "ajoutée", ", ".join(f["workloads"][n]["images"]) or "–", f["workloads"][n]["evidence"]) for n in added]
        rows += [(n, "retirée", ", ".join(e["workloads"][n]["images"]) or "–", "") for n in removed]
        for n, w in f["workloads"].items():
            before = e["workloads"].get(n)
            if before is None:
                continue
            what = [f"image : {', '.join(before['images']) or '–'}, puis {', '.join(w['images']) or '–'}"] if before["images"] != w["images"] else []
            if before["replicas"] != w["replicas"]:
                what.append(f"instances : {_count(before['replicas'])}, puis {_count(w['replicas'])}")
            if what:
                rows.append((n, "modifiée", " ; ".join(what), w["evidence"]))
        out["workloads"] = rows
        out["alerts"] = [(x, f["alerts"][x]) for x in _delta(e["alerts"], f["alerts"])[0]]
    p, q = old["questions"], new["questions"]
    if p and q and all((old[k] is None) == (new[k] is None) for k in ("daa", "dat")):
        out["answered"] = [v for k, v in q["answered"].items() if p["answered"].get(k) != v]
        out["asked"] = [v for k, v in q["open"].items() if k not in p["open"]]
        out["closed"] = [v for k, v in p["open"].items() if k not in q["open"] and k not in q["answered"]]
    return out


def _count(n: Any) -> str:
    return "non précisé" if n is None else str(n)


def _n(n: int, one: str, many: str) -> str:
    return f"{n} {one if n < 2 else many}"


def headline(diff: dict[str, Any]) -> str:
    """Les changements en une phrase, vide s'il n'y en a pas."""
    parts = [f"verdict {diff['verdict'][0]}, puis {diff['verdict'][1]}"] if diff["verdict"] else []
    added, removed = (sum(len(i[k]) for i in diff["interfaces"] if i["label"] == "Point d'entrée") for k in ("added", "removed"))
    parts += [_n(n, one, many) for n, one, many in (
        (len(diff["requirements"]), "exigence a changé de statut", "exigences ont changé de statut"),
        (len(diff["new_findings"]), "constat nouveau", "constats nouveaux"),
        (len(diff["gone_findings"]), "constat ne se déclenche plus", "constats ne se déclenchent plus"),
        (len(diff["support"]), "évolution de version ou de support", "évolutions de version ou de support"),
        (added, "point d'entrée ajouté", "points d'entrée ajoutés"), (removed, "point d'entrée retiré", "points d'entrée retirés"),
        (len(diff["tables"]), "table touchée", "tables touchées"),
        (len(diff["workloads"]), "charge déployée modifiée", "charges déployées modifiées"),
        (len(diff["answered"]), "question répondue", "questions répondues")) if n]
    if not parts and any(diff[k] for k in ("interfaces", "alerts", "reviews", "asked", "closed", "score")):
        parts = ["changements mineurs"]
    return ", ".join(parts)


def _since(diff: dict[str, Any]) -> str:
    s = diff["since"]
    return f"dossier du {s['date']}" + (f", commit {s['commit'][:8]}" if s["commit"] else "")


def render_whats_new(project: str, diff: dict[str, Any]) -> str:
    """Document court : seules les rubriques qui ont changé y figurent."""
    from .dossier_front import _table

    def table(head: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
        rest = len(rows) - _ROWS
        return [*_table(head, rows[:_ROWS]), *([f"Et {rest} autre{'s' if rest > 1 else ''}, dans les documents.", ""] if rest > 0 else [])]

    since, now = diff["since"], diff["now"]
    count = _commits(since["commit"], now["commit"])
    moved = (f", {_n(count, 'commit', 'commits')} plus tard" if count else ", même commit" if since["commit"] and since["commit"] == now["commit"] else "")
    out = [f"# Quoi de neuf : {project}", "",
           f"_Du {_since(diff)}, au {now['date']}{', commit ' + now['commit'][:8] if now['commit'] else ''}{moved}_", ""]
    line = headline(diff)
    out += [line[0].upper() + line[1:] + "." if line else "Aucun changement relevé depuis le dossier précédent.", ""]
    out += [f"- {n}" for n in diff["notes"]] + ([""] if diff["notes"] else [])

    audit: list[str] = []
    if diff["verdict"]:
        audit += [f"**{diff['verdict'][0]}**, puis **{diff['verdict'][1]}**.", ""]
    if diff.get("score"):
        audit += [f"Score : {diff['score'][0]}, puis {diff['score'][1]}.", ""]
    if diff["requirements"]:
        audit += table(["Exigence", "Avant", "Maintenant"],
                       [[f"`{r['id']}` {r['label']}" + (" (bloquante)" if r["blocking"] else ""), _STATUS[r["before"]], _STATUS[r["after"]]] for r in diff["requirements"]])
    if diff["new_findings"]:
        audit += ["### Constats nouveaux", "", *table(["Constat", "Gravité", "Preuve"],
                  [[f["title"], _SEVERITY[f["severity"]], f"`{f['evidence']}`" if f["evidence"] else "–"] for f in diff["new_findings"]])]
    if diff["gone_findings"]:
        audit += ["### Constats qui ne se déclenchent plus", "", *table(["Constat", "Gravité"], [[f["title"], _SEVERITY[f["severity"]]] for f in diff["gone_findings"]])]
    if diff["reviews"]:
        audit += ["### Constats revus", "", *table(["Constat", "Décision"], [[f["title"], _REVIEW[f["review"]]] for f in diff["reviews"]])]
    if audit:
        out += ["## Audit", "", *audit]
    if diff["support"]:
        out += ["## Versions et fin de support", "", *table(["Composant", "Avant", "Maintenant", "Fin de support"],
                [[r["name"], r["before"], r["after"], r["end"]] for r in diff["support"]])]
    if diff["interfaces"]:
        out += ["## Interfaces et modules", ""]
        for i in diff["interfaces"]:
            out += table([i["label"], "Changement", "Preuve"], [*([f"`{x}`", "ajout", f"`{ev}`" if ev else "–"] for x, ev in i["added"]),
                                                               *([f"`{x}`", "retrait", "–"] for x in i["removed"])])
    if diff["tables"] or any(diff["mismatches"]):
        out += ["## Données", ""]
        if diff["tables"]:
            out += table(["Table", "Changement", "Détail", "Preuve"],
                         [[f"`{t['name']}`", _TABLE[t["change"]], t["detail"], f"`{t['evidence']}`" if t["evidence"] else "–"] for t in diff["tables"]])
        introduced, resolved = diff["mismatches"]
        if introduced or resolved:
            out += [", ".join(x for x in (_n(introduced, "écart apparu", "écarts apparus") if introduced else "",
                                          _n(resolved, "écart résolu", "écarts résolus") if resolved else "") if x) + " entre le code et les scripts.", ""]
    if diff["workloads"] or diff["alerts"]:
        out += ["## Déploiement", ""]
        if diff["workloads"]:
            out += table(["Charge", "Changement", "Détail", "Preuve"], [[f"**{n}**", c, d, f"`{e}`" if e else "–"] for n, c, d, e in diff["workloads"]])
        out += [f"- Nouveau point d'attention : {x}" + (f" (`{ev}`)" if ev else "") for x, ev in diff["alerts"][:_ROWS]]
        out += [""] if diff["alerts"] else []
    if diff["answered"] or diff["asked"] or diff["closed"]:
        out += ["## Questions", ""]
        out += [f"- **Répondue** : {a['question']} ({a['author']}, {a['date']})" for a in diff["answered"]]
        out += [f"- **Nouvelle** : {q}" for q in diff["asked"]]
        out += [f"- **Ne se pose plus** : {q}" for q in diff["closed"]]
    return "\n".join(out).rstrip() + "\n"


def synthesis_line(diff: dict[str, Any]) -> str:
    line = headline(diff)
    return f"**Depuis le {_since(diff)}** : {line or 'aucun changement relevé'}." + (" Détail dans `quoi-de-neuf.md`." if line else "")


__all__ = ["STATE_NAME", "compare_dossiers", "dossier_facts", "headline", "read_documents", "remember_dossier", "render_whats_new", "synthesis_line", "update_state"]
