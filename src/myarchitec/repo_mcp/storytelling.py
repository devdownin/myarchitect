"""Du relevé au récit : ce que l'agent a sous la main pour raconter l'application, et l'enregistrement de ses chapitres."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from myarchitec.common.application_story import CHAPTERS, WRITING_RULES, load_story, outdated, record_story
from myarchitec.common.code_notes import current_notes, load_notes, without_dismissed
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.llm_usage import record_usage
from myarchitec.common.pagination import paginate_items
from myarchitec.common.workspace import IsolatedWorkspace, prepare_output_dir, resolve_source

from .application_map import KIND_FR, application_view, map_root, outages, repositories_of, source_label
from .reading_plan import source_reader

_TELLING = ("purpose", "exchange", "flow", "rule", "decision", "risk", "error", "security", "data", "component", "operation", "term", "usecase", "strategy", "external", "scenario")


def _pick(amap: dict[str, Any], application: str) -> str:
    """Nom du récit : vide pour un dépôt seul, sinon l'application demandée, ou la seule du dossier."""
    names = [g["name"] for g in amap["applications"]]
    if application and application not in names:
        known = f"Applications trouvées : {', '.join(names)}." if names else "La source ne contient qu'une application : laisser `application` vide."
        raise AuditError(ErrorCode.INVALID_INPUT, f"Application `{application}` inconnue. {known}")
    if not application and len(names) > 1:
        raise AuditError(ErrorCode.INVALID_INPUT, f"Ce dossier contient plusieurs applications, préciser `application` : {', '.join(names)}.")
    return application or (names[0] if names else "")


def story_brief(source_path: str | Path, output_dir: str | Path, *, application: str = "", ref: str | None = None, limit: int = 25,
                cursor: str | None = None) -> dict[str, Any]:
    """Matière du récit : carte des parties et des échanges, lectures enregistrées, chapitres à écrire."""
    folder = Path(output_dir).expanduser()
    with IsolatedWorkspace(resolve_source(source_path, ref=ref)) as root:
        read = source_reader(Path(root))
        amap = map_root(Path(root), label=source_label(source_path), folders=[folder], repositories=repositories_of(source_path))
        name = _pick(amap, application)
        view = application_view(amap, name) if name else {"parts": amap["parts"], "links": amap["links"]}
        notes, _stale = current_notes(without_dismissed(load_notes(folder)), read)
        story = load_story(folder, name)
        old = sorted(outdated(story, read)) if story else []
    if name:
        paths = tuple(p["path"] + "/" for p in view["parts"])
        notes = [n for n in notes if any(p.startswith(paths) for p, _s, _e in n.ranges())]
    notes = [n for n in notes if n.kind in _TELLING]  # une procédure d'exploitation ne se raconte pas
    notes.sort(key=lambda n: (_TELLING.index(n.kind), n.subject.casefold()))
    page = paginate_items(notes, cursor=cursor, limit=min(max(1, limit), 60))
    missing = story.missing() if story else list(CHAPTERS)
    return {
        "application": name or source_label(source_path),
        "parts": [{"name": p["name"], "path": p["path"], "stack": p["stack"], "datastores": p["datastores"],
                   **({"declared_but_unused": p["declared_datastores"]} if p.get("declared_datastores") else {})} for p in view["parts"]],
        "exchanges": [{"from": x["source"], "to": x["target"], "what": f"{KIND_FR[x['kind']]} : {x['label']}", "sends": x["sends"], "receives": x["receives"]}
                      for x in view["links"]],
        "if_stopped": [{"part": o["part"], "direct": sorted({x["name"] for x in (*o["failing"], *o["starved"])}), "indirect": o["indirect"]}
                       for o in outages(view["parts"], view["links"]) if o["failing"] or o["starved"]],
        "notes": [{"id": n.id, "kind": n.kind, "subject": n.subject, "statement": n.statement, **({"errors": n.errors} if n.errors else {})} for n in page["items"]],
        "notes_total": page["total"], "next_cursor": page["next_cursor"],
        "chapters_to_write": {c: CHAPTERS[c][1] for c in missing},
        "chapters_written": [c for c in CHAPTERS if c not in missing], "outdated_evidence": old[:20],
        "how_to_write": WRITING_RULES,
        "format": {"essentiel, concepts, choix, fragilites, evolutions": "[{text, evidence[]}]",
                   "parcours": "[{title, narrative: [{text, evidence[]}], steps: [{source, target, action, evidence}], failure: {text, evidence[]}}]"},
    }


def record_application_story(source_path: str | Path, output_dir: str | Path, chapters: dict[str, Any], *, application: str = "", author: str = "",
                             ref: str | None = None) -> dict[str, Any]:
    """Enregistre des chapitres contrôlés contre le code et la carte des échanges."""
    local = Path(str(source_path)).expanduser()
    folder = prepare_output_dir(Path(output_dir), local if local.is_dir() else None, create_evidence=False, create_work=False)
    with IsolatedWorkspace(resolve_source(source_path, ref=ref)) as root:
        read = source_reader(Path(root))
        amap = map_root(Path(root), label=source_label(source_path), folders=[folder], repositories=repositories_of(source_path))
        name = _pick(amap, application)
        notes, _stale = current_notes(without_dismissed(load_notes(folder)), read)
        result = record_story(folder, chapters, read, notes=notes, parts=[p["name"] for p in amap["parts"]],
                              links={(x["source"], x["target"]) for x in amap["links"]}, application=name, author=author)
    record_usage(folder, "story", model=author, accepted=len(result["accepted"]), refused=len(result["refused"]))
    return {**result, "application": name or source_label(source_path)}


__all__ = ["record_application_story", "story_brief"]
