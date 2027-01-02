"""Suivi de l'usage d'un LLM (``llm-usage.json``, ``usage-llm.md``) et profondeur de lecture demandée.

Argos Architect n'appelle aucun modèle : il voit ce que l'agent lui rend, pas ce que l'agent consomme. Le suivi compte donc les
lectures, les refus et les lignes citées. Les jetons viennent de l'agent (Argos Supervisor les mesure) et ne sont jamais estimés ici.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from datetime import date
import json
import os
from pathlib import Path
from typing import Any

from .code_notes import DOCUMENT_KINDS, NOTES_FILENAME, CodeNote, dismissed, load_notes, parse_ref
from .errors import AuditError, ErrorCode

USAGE_FILENAME = "llm-usage.json"
REPORT_FILENAME = "usage-llm.md"
SCHEMA_VERSION = "1.0"
DEPTH_ENV = "MYARCHITEC_READING_DEPTH"
# Lignes de code distinctes à lire ; ``None`` : tout le plan.
DEPTH_LINES: dict[str, int | None] = {"quick": 600, "standard": 3000, "full": None}
DEPTH_FR = {"quick": "rapide", "standard": "standard", "full": "complète"}
DEFAULT_DEPTH = "standard"
_MAX_EVENTS = 500
_ACTIVITY_FR = {"reading": "Lecture du code", "story": "Récit", "examination": "Relecture de l'audit"}
_DOCUMENTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("DAA", DOCUMENT_KINDS["daa"]),
    ("DAT", DOCUMENT_KINDS["dat"]),
    ("DEX", ("operation", "error", "security", "flow", "procedure", "incident")),
    ("Audit", DOCUMENT_KINDS["audit"]),
    ("Spécifications", ("purpose", "usecase", "term", "flow", "rule", "error")),
)


def check_depth(value: str) -> str:
    if value not in DEPTH_LINES:
        raise AuditError(ErrorCode.INVALID_INPUT, f"Profondeur de lecture `{value}` inconnue. Attendu : {', '.join(DEPTH_LINES)}.")
    return value


def usage_home(folder: str | Path) -> Path:
    """Le dossier des lectures : un audit rangé dans un sous-dossier partage le suivi de la racine."""
    here = Path(folder)
    return next((d for d in (here, here.parent) if (d / NOTES_FILENAME).is_file() or (d / USAGE_FILENAME).is_file()), here)


def load_usage(folder: str | Path) -> dict[str, Any]:
    path = Path(folder) / USAGE_FILENAME
    empty: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "depth": None, "events": []}
    if not path.is_file():
        return empty
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        events = [{"on": str(e["on"]), "activity": str(e["activity"]), "model": str(e["model"]), "accepted": int(e["accepted"]),
                   "refused": int(e["refused"]), "lines": int(e["lines"])} for e in data["events"]]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise AuditError(ErrorCode.INVALID_INPUT, f"`{USAGE_FILENAME}` est illisible : corriger ou supprimer le fichier.") from exc
    return {**empty, "depth": data.get("depth") if data.get("depth") in DEPTH_LINES else None, "events": events}


def resolve_depth(asked: str | None, folder: str | Path | None, configured: Callable[[], str | None] = lambda: None) -> str:
    """Le choix de l'appel, sinon le dernier fait pour ce dossier, sinon le réglage du dépôt, puis celui du serveur."""
    if asked:
        return check_depth(asked)
    kept = load_usage(folder)["depth"] if folder is not None else None
    server = os.environ.get(DEPTH_ENV, "").strip()
    return kept or configured() or (check_depth(server) if server else DEFAULT_DEPTH)


def cited_lines(refs: Iterable[str]) -> int:
    """Lignes distinctes citées ; une référence illisible ne compte pas."""
    seen: set[tuple[str, int]] = set()
    for ref in refs:
        try:
            path, start, end = parse_ref(ref)
        except ValueError:
            continue
        seen.update((path, i) for i in range(start, end + 1))
    return len(seen)


def record_usage(folder: str | Path, activity: str, *, model: str = "", accepted: int = 0, refused: int = 0, refs: Iterable[str] = (),
                 depth: str | None = None) -> None:
    """Ajoute au suivi ce qu'un appel a rendu ; les appels d'un même jour et d'un même modèle se cumulent."""
    home = usage_home(folder)
    usage = load_usage(home)
    if depth:
        usage["depth"] = check_depth(depth)
    key = (date.today().isoformat(), activity, " ".join(model.split())[:80])
    event = next((e for e in usage["events"] if (e["on"], e["activity"], e["model"]) == key), None)
    if event is None:
        event = {"on": key[0], "activity": key[1], "model": key[2], "accepted": 0, "refused": 0, "lines": 0}
        usage["events"] = [*usage["events"], event][-_MAX_EVENTS:]
    event["accepted"] += accepted
    event["refused"] += refused
    event["lines"] += cited_lines(refs)
    path = home / USAGE_FILENAME
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(usage, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)
    write_usage(home)


def usage_report(folder: str | Path, stale: Sequence[CodeNote] | None = None) -> dict[str, Any]:
    """L'usage par document et par modèle. Sans le code source, les lectures périmées sont inconnues, pas nulles."""
    home = usage_home(folder)
    usage, notes = load_usage(home), load_notes(home)
    gone = None if stale is None else {n.id for n in stale}
    documents = []
    for name, kinds in _DOCUMENTS:
        mine = [n for n in notes if n.kind in kinds and n.review != "rejected" and not dismissed(n)]
        documents.append({"document": name, "notes": len(mine), "validated": sum(n.review == "validated" for n in mine),
                          "stale": None if gone is None else sum(n.id in gone for n in mine),
                          "lines": cited_lines(e for n in mine for e in n.evidence), "models": sorted({n.reader for n in mine if n.reader})})
    totals: dict[tuple[str, str], dict[str, Any]] = {}
    for e in usage["events"]:
        row = totals.setdefault((e["activity"], e["model"]), {"activity": e["activity"], "model": e["model"], "accepted": 0, "refused": 0, "lines": 0, "last": ""})
        for field in ("accepted", "refused", "lines"):
            row[field] += e[field]
        row["last"] = max(row["last"], e["on"])
    return {"depth": usage["depth"], "documents": documents, "activities": list(totals.values()), "rejected": sum(n.review == "rejected" for n in notes)}


def render_usage(report: dict[str, Any]) -> str:
    out = ["# Usage du LLM", "",
           "_Argos Architect compte ce que l'agent lui a rendu. Il ne voit ni ses jetons ni ce qu'il a lu sans le citer : ces chiffres viennent de l'agent ou du fournisseur du modèle._", ""]
    if report["depth"]:
        out += [f"Profondeur de lecture demandée : **{DEPTH_FR[report['depth']]}**.", ""]

    def cell(text: str) -> str:
        return text.replace("|", "\\|")

    out += ["## Par document", "", "Une même lecture sert à plusieurs documents : les lignes de ce tableau ne s'additionnent pas.", "",
            "| Document | Lectures | Validées | Périmées | Lignes de code citées | Modèles |", "|---|---|---|---|---|---|"]
    out += [f"| {d['document']} | {d['notes']} | {d['validated']} | {'non vérifié' if d['stale'] is None else d['stale']} | {d['lines']} | {cell(', '.join(d['models'])) or '–'} |"
            for d in report["documents"]]
    out += ["", "## Par activité et par modèle", ""]
    if report["activities"]:
        out += ["| Activité | Modèle | Acceptées | Refusées | Lignes citées | Dernier jour |", "|---|---|---|---|---|---|"]
        out += [f"| {_ACTIVITY_FR.get(a['activity'], a['activity'])} | {cell(a['model']) or 'non déclaré'} | {a['accepted']} | {a['refused']} | {a['lines']} | {a['last']} |" for a in report["activities"]]
        out += ["", "Un refus est une citation inexacte ou une forme incorrecte. Une part élevée signale un modèle peu fiable pour cette activité."]
    else:
        out += ["Aucun appel enregistré : les lectures datent d'avant ce suivi, ou il n'y en a pas."]
    if report["rejected"]:
        out += ["", f"{report['rejected']} lecture(s) rejetée(s) par une personne ne comptent dans aucun document."]
    return "\n".join(out) + "\n"


def write_usage(folder: str | Path, stale: Sequence[CodeNote] | None = None) -> Path | None:
    """Écrit ``usage-llm.md``. Rien n'est écrit pour un dossier où aucun LLM n'est intervenu."""
    home = usage_home(folder)
    if not (home / USAGE_FILENAME).is_file() and not (home / NOTES_FILENAME).is_file():
        return None
    path = home / REPORT_FILENAME
    path.write_text(render_usage(usage_report(home, stale)), encoding="utf-8")
    return path


__all__ = ["DEFAULT_DEPTH", "DEPTH_ENV", "DEPTH_FR", "DEPTH_LINES", "REPORT_FILENAME", "USAGE_FILENAME", "check_depth", "cited_lines", "load_usage", "record_usage", "render_usage",
           "resolve_depth", "usage_home", "usage_report", "write_usage"]
