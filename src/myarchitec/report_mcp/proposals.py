"""Ce que l'IA a proposé dans un dossier, pour qu'une personne tranche depuis le Studio.

Trois sources, un seul écran : les choix d'architecture et les correctifs, les risques et les autres lectures du code.
Les décisions passent par les mêmes fonctions que la ligne de commande et les outils MCP, avec les mêmes refus.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from myarchitec.common.architecture_judgment import JUDGMENT_FILENAME, PATCHES_DIR, decide, load_judgment
from myarchitec.common.code_notes import CERTAINTY_FR, KIND_TITLES, NOTES_FILENAME, CodeNote, dismissed, load_notes, review_notes
from myarchitec.common.errors import AuditError, ErrorCode

from .choices import list_choices

_PATCH_SHOWN = 20_000
_NOTE_STATES = {"pending": "pending", "validated": "kept", "rejected": "rejected"}


def waiting(folder: Path) -> int | None:
    """Combien de propositions attendent une personne ; ``None`` si l'IA n'a rien proposé dans ce dossier."""
    if not (folder / JUDGMENT_FILENAME).is_file() and not (folder / NOTES_FILENAME).is_file():
        return None
    try:
        book, notes = load_judgment(folder), load_notes(folder)
    except AuditError:
        return 0  # l'onglet dira que le fichier est illisible
    return sum(not c.verdict for c in book.choices) + sum(not f.verdict for f in book.fixes) + sum(n.review == "pending" and not dismissed(n) for n in notes)


def _patch(folder: Path, name: str) -> str:
    path = folder / name
    if path.parent != folder / PATCHES_DIR or not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace")
    return text if len(text) <= _PATCH_SHOWN else text[:_PATCH_SHOWN] + "\n(suite dans le fichier)"


def _note(n: CodeNote) -> dict[str, Any]:
    return {"id": n.id, "kind": "risk" if n.kind == "risk" else "note", "about": KIND_TITLES[n.kind], "title": n.subject, "text": n.statement, "consequence": n.postconditions, "evidence": n.evidence, "quote": n.quote,
            "certainty": CERTAINTY_FR[n.certainty], "challenge": n.challenge, "challenge_why": n.challenge_why, "reader": n.reader, "state": _NOTE_STATES[n.review], "by": n.reviewer, "on": n.reviewed_on,
            "hidden": dismissed(n)}


def list_proposals(folder: Path) -> dict[str, Any]:
    """Les propositions, celles à trancher d'abord dans chaque groupe."""
    judged = list_choices(folder)
    notes = load_notes(folder)
    items = [{**c, "kind": "choice"} for c in judged["choices"]]
    items += [{**f, "kind": "fix", "patch_text": _patch(folder, f["patch"])} for f in judged["fixes"]]
    # Un risque réfuté est déjà hors des documents : il n'attend personne, mais doit pouvoir y revenir.
    items += [_note(n) for n in sorted(notes, key=lambda n: (n.kind != "risk", dismissed(n)))]
    items.sort(key=lambda x: x["state"] != "pending")
    todo = [x for x in items if x["state"] == "pending" and not x.get("hidden")]
    return {"items": items, "counts": {k: sum(x["kind"] == k for x in todo) for k in ("choice", "fix", "risk", "note")}, "waiting": len(todo)}


def _already(by: str, on: str) -> AuditError:
    # Deux onglets ouverts, ou deux personnes : la seconde voit d'abord ce que la première a décidé.
    return AuditError(ErrorCode.INVALID_INPUT, f"Déjà tranché par {by} le {on}. Recharger l'onglet, puis « Revenir dessus » pour changer la décision.")


def decide_proposal(folder: Path, data: dict[str, Any]) -> dict[str, Any]:
    """Une décision, ou la validation de plusieurs lectures ordinaires d'un coup (`ids`)."""
    who, reason, option = " ".join(str(data.get("author") or "").split()), " ".join(str(data.get("reason") or "").split()), data.get("option")
    if not who or len(who) > 80 or len(reason) > 600:
        raise AuditError(ErrorCode.INVALID_INPUT, "Le nom de la personne qui tranche est obligatoire (80 caractères au plus) ; la raison en compte 600 au plus.")
    if not isinstance(option, int) or isinstance(option, bool) or option < 0:
        raise AuditError(ErrorCode.INVALID_INPUT, "`option` attendu : 0 pour écarter, 1 ou plus pour retenir.")
    ids = data["ids"] if "ids" in data else [data.get("id")]
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) and i for i in ids):
        raise AuditError(ErrorCode.INVALID_INPUT, "Identifiant de proposition attendu.")
    replace = data.get("replace") is True
    # Le correctif d'un risque porte le même identifiant que ce risque : la nature les distingue.
    if data.get("kind") in ("choice", "fix"):
        if len(ids) > 1:
            raise AuditError(ErrorCode.INVALID_INPUT, "Un choix ou un correctif se tranche seul.")
        book = load_judgment(folder)
        past = {**{c.id: c.verdict for c in book.choices}, **{f.id: f.verdict for f in book.fixes}}.get(ids[0])
        if past and not replace:
            raise _already(past.by, past.on)
        decide(folder, ids[0], option, who, reason)
        return list_proposals(folder)
    known = {n.id: n for n in load_notes(folder)}
    if unknown := [i for i in ids if i not in known]:
        raise AuditError(ErrorCode.INVALID_INPUT, f"Proposition inconnue : {', '.join(unknown[:5])}.")
    notes = [known[i] for i in ids]
    if len(notes) > 1 and any(n.kind == "risk" for n in notes):
        raise AuditError(ErrorCode.INVALID_INPUT, "Un risque se tranche seul.")
    if not replace and (past_note := next((n for n in notes if n.review != "pending"), None)):
        raise _already(past_note.reviewer, past_note.reviewed_on)
    review_notes(folder, ids, "validated" if option else "rejected", who)
    return list_proposals(folder)


__all__ = ["decide_proposal", "list_proposals", "waiting"]
