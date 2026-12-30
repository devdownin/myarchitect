"""Choix d'architecture présentés à une personne, et sa décision (`architecture-judgment.json`)."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from myarchitec.common.architecture_judgment import PATCHES_DIR, Choice, Fix, decide, load_judgment, patch_name, stale_refs
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.workspace import IsolatedWorkspace, resolve_source
from myarchitec.repo_mcp.reading_plan import source_reader

# Un assistant qui signe à la place de la personne enlèverait son sens à la décision.
_NOT_A_PERSON = re.compile(r"\b(?:claude|gpt|chatgpt|gemini|codex|copilot|mistral|llm|ia|ai|assistant|agent|argos|mod[eè]le|bot)\b", re.I)


def _verdict(item: Choice | Fix) -> dict[str, Any]:
    v = item.verdict
    return {"state": "pending"} if v is None else {"state": "kept" if v.option else "rejected", "option": v.option, "by": v.by, "on": v.on, "reason": v.reason}


def list_choices(output_dir: str | Path, source_path: str | None = None, *, ref: str | None = None, pending_only: bool = False) -> dict[str, Any]:
    folder = Path(output_dir).expanduser()
    if not folder.is_dir():
        raise AuditError(ErrorCode.INVALID_INPUT, f"Dossier introuvable : `{folder}`.")
    book = load_judgment(folder)
    old: set[str] = set()
    if source_path:
        with IsolatedWorkspace(resolve_source(source_path, ref=ref)) as root:
            old = stale_refs(book, source_reader(Path(root)))
    out: dict[str, Any] = {
        "choices": [{"id": c.id, "title": c.title, **_verdict(c), "problem": c.problem, "if_nothing": c.if_nothing, "addresses": c.addresses,
                     "options": [{"number": i, **o.model_dump()} for i, o in enumerate(c.options, 1)], "recommended": c.recommended, "why": c.why, "evidence": c.evidence,
                     **({"since": c.since} if c.since else {}), **({"outdated": True} if c.id in old else {})} for c in book.choices if not (pending_only and c.verdict)],
        "fixes": [{"id": f.id, "title": f.title, **_verdict(f), "summary": f.summary, "effects": f.effects, "files": sorted(f.files), "patch": f"{PATCHES_DIR}/{patch_name(f)}",
                   **({"test": f.test.path, "proves": f.test.proves} if f.test else {"no_test": f.no_test}), **({"outdated": True} if f.id in old else {})}
                  for f in book.fixes if not (pending_only and f.verdict)],
        "tradeoffs": [{"decision": t.decision, "favors": t.favors, "hurts": t.hurts, "why": t.why, "evidence": t.evidence, **({"outdated": True} if t.decision in old else {})} for t in book.tradeoffs],
    }
    items: list[Choice | Fix] = [*book.choices, *book.fixes]
    out["pending"] = sum(not x.verdict for x in items)
    if not items:
        out["note"] = "Aucune proposition dans ce dossier : une mission (`start_mission`) les prépare."
    return out


def record_decision(output_dir: str | Path, item_id: str, option: int, decided_by: str, reason: str = "", *, replace: bool = False) -> dict[str, Any]:
    folder = Path(output_dir).expanduser()
    if _NOT_A_PERSON.search(decided_by):
        raise AuditError(ErrorCode.INVALID_INPUT, "`decided_by` attend le nom de la personne qui a décidé : un assistant ne tranche pas.")
    if len(decided_by.strip()) > 80 or len(reason) > 600:
        raise AuditError(ErrorCode.INVALID_INPUT, "`decided_by` : 80 caractères au plus ; `reason` : 600 au plus.")
    before = load_judgment(folder)
    known: list[Choice | Fix] = [*before.choices, *before.fixes]
    past = next((x.verdict for x in known if x.id == item_id), None)
    if past and not replace:
        raise AuditError(ErrorCode.INVALID_INPUT, f"`{item_id}` a déjà été tranché par {past.by} le {past.on} (option {past.option}). Demander à la personne si elle revient dessus, puis `replace`.")
    book = decide(folder, item_id, option, decided_by, reason)
    after: list[Choice | Fix] = [*book.choices, *book.fixes]
    item = next(x for x in after if x.id == item_id)
    chosen = {"chosen": item.options[option - 1].name} if isinstance(item, Choice) and option else {}
    then = "Relancer `generate_dat` : un choix retenu y devient une décision validée." if isinstance(item, Choice) else (
        f"Le correctif reste à appliquer à la main : `git apply {PATCHES_DIR}/{patch_name(item)}`, puis lancer les tests." if option else "Le patch a été retiré du dossier.")
    return {"id": item_id, "title": item.title, **_verdict(item), **chosen, "pending": sum(not x.verdict for x in after), "next_step": then}


__all__ = ["list_choices", "record_decision"]
