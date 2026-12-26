"""Questions d'un dossier et saisie des réponses, pour le Studio. Le fichier ``myarchitec.answers.yml`` reste la seule source."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from myarchitec.common.answers import ANSWERS_FILENAME, REQUIREMENT_STATUSES, TOPICS, parse_answers, set_answer
from myarchitec.common.errors import AuditError, ErrorCode

from .dossier_front import _BY_DOMAIN, collect_questions
from .whats_new import read_documents

_FIELDS = ("answer", "author", "date", "evidence", "status", "expires")


def dossier_root(folder: Path) -> Path:
    """Le dossier qui porte les réponses : celui du DAT ou du DAA renvoie à son parent."""
    parent = folder.parent
    if folder.name in ("dat", "daa") and any((parent / n).is_file() for n in (ANSWERS_FILENAME, "synthese.md", "audit-results.json")):
        return parent
    return folder


def _entered(path: Path) -> dict[str, dict[str, Any]]:
    """Entrées du fichier, telles que saisies, même incomplètes."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError, RecursionError, ValueError):
        return {}
    rows = data.get("answers") if isinstance(data, dict) else None
    out: dict[str, dict[str, Any]] = {}
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict) and r.get("id"):
            out.setdefault(str(r["id"]).strip(), r)
    return out


def list_answers(folder: str | Path) -> dict[str, Any]:
    """Questions ouvertes, exigences sans preuve et réponses déjà données, avec l'état de chacune.

    ``open`` : à répondre ; ``saved`` : enregistrée, reprise à la prochaine analyse ; ``applied`` : présente dans les
    documents ; ``repository`` : vient du fichier versionné dans le dépôt, à modifier là-bas ; ``problem`` : non reprise.
    """
    root = Path(folder).resolve()
    audit, daa, dat = read_documents(root)
    if not (audit or daa or dat):
        raise AuditError(ErrorCode.INVALID_INPUT, "Aucun dossier Argos Architect dans ce répertoire.")
    path = root / ANSWERS_FILENAME
    rows = _entered(path)
    book = parse_answers(path.read_text(encoding="utf-8-sig", errors="replace")) if path.is_file() else parse_answers("")
    found = collect_questions(audit, daa, dat)
    matrix = {e["req_id"]: e for e in audit.get("compliance_matrix") or []}
    given = {a["topic"]: a for a in [*(dat.get("answered_questions") or []), *(daa.get("answers") or [])]}

    items: dict[str, dict[str, Any]] = {}
    for q in found["questions"]:
        if q["topic"] in TOPICS:
            items[q["topic"]] = {"id": q["topic"], "kind": "question", "question": q["question"], "why": q["why"], "recipient": q["recipient"], "blocking": False,
                                 **{f: q[f] for f in ("suggestion", "to_confirm", "suggestion_proof") if q.get(f)}}
    for r in found["requirements"]:
        items[r["topic"]] = {"id": r["topic"], "kind": "requirement", "question": r["question"], "why": "", "recipient": r["recipient"], "blocking": r["blocking"]}
    for topic, a in given.items():
        items.setdefault(topic, {"id": topic, "kind": "question", "question": a["question"], "why": a.get("why") or "", "recipient": a.get("recipient") or "",
                                 "blocking": False})
    for key, row in rows.items():
        if key not in items and row.get("answer"):
            e = matrix.get(key)
            items[key] = {"id": key, "kind": "question" if key in TOPICS else "requirement" if e else "rule",
                          "question": (e or {}).get("requirement") or str(row.get("question") or TOPICS.get(key) or key), "why": "",
                          "recipient": str(row.get("recipient") or (_BY_DOMAIN.get(e["domain"], "Équipe de développement") if e else "")),
                          "blocking": bool(e and e.get("gate") == "blocking_cat")}
    prefix = f"{root.name}/{ANSWERS_FILENAME}:"
    for key, item in items.items():
        row, answer, shown = rows.get(key) or {}, book.get(key), given.get(key)
        item.update({f: str(row.get(f) or "") for f in _FIELDS}, source="", problem="")
        elsewhere = shown is not None and not str(shown["source"]).startswith(prefix)
        if elsewhere and (answer is None or answer.answer != shown["answer"]):
            item.update(state="repository", source=shown["source"], **{f: shown.get(f) or "" for f in ("answer", "author", "date", "evidence")})
        elif answer is not None:
            entry = matrix.get(key) or {}
            applied = shown is not None and shown["answer"] == answer.answer or bool(entry) and (
                answer.answer in str(entry.get("justification")) or (entry.get("human_review") or {}).get("waiver_reason") == answer.answer)
            item["state"] = "applied" if applied else "saved"
        elif item["answer"] or item["status"]:
            mark = f"`{key}`"
            item.update(state="problem", problem=next((p for p in book.problems if mark in p), "Réponse incomplète."))
        else:
            item["state"] = "open"
    order = {"problem": 0, "open": 1, "saved": 2, "applied": 3, "repository": 4}
    listed = sorted(items.values(), key=lambda i: (order[i["state"]], i["kind"] != "question", not i["blocking"]))
    source = daa.get("source") or {}
    meta = audit.get("metadata") or {}
    location = source.get("location") or ((daa.get("data_model") or {}).get("source") or {}).get("location") or ""
    return {"project": meta.get("project") or daa.get("project_name") or dat.get("component_name") or root.name, "folder": str(root),
            "file": ANSWERS_FILENAME, "exists": path.is_file(), "source_path": location, "items": listed,
            "statuses": list(REQUIREMENT_STATUSES), "counts": {s: sum(i["state"] == s for i in listed) for s in order}}


def save_answer(folder: str | Path, values: dict[str, Any]) -> dict[str, Any]:
    """Écrit une réponse dans le fichier du dossier, puis retourne la liste à jour."""
    root = Path(folder).resolve()
    key = str(values.get("id") or "").strip()
    item = next((i for i in list_answers(root)["items"] if i["id"] == key), None)
    if item is None:
        raise AuditError(ErrorCode.INVALID_INPUT, f"Question inconnue dans ce dossier : `{key[:80]}`.")
    if item["state"] == "repository":
        raise AuditError(ErrorCode.INVALID_INPUT, f"Cette réponse vient du dépôt (`{item['source']}`) : modifiez-la là-bas, elle l'emporterait.")
    path = root / ANSWERS_FILENAME
    if path.is_symlink():
        raise AuditError(ErrorCode.INVALID_INPUT, f"`{ANSWERS_FILENAME}` est un lien : modifiez le fichier d'origine.")
    raw = path.read_bytes() if path.is_file() else b""
    try:
        text = raw.decode("utf-8-sig")
        kept = _entered(path).get(key) or {}
        new = set_answer(text, {"topic": key, "question": item["question"], "recipient": item["recipient"]},
                         {**{f: values.get(f) for f in _FIELDS}, "override": kept.get("override") is True})
    except UnicodeDecodeError as exc:
        raise AuditError(ErrorCode.INVALID_INPUT, f"`{ANSWERS_FILENAME}` n'est pas en UTF-8.") from exc
    except ValueError as exc:
        raise AuditError(ErrorCode.INVALID_INPUT, str(exc)) from exc
    tmp = path.with_name(f".{ANSWERS_FILENAME}.tmp")
    # Fins de ligne et BOM d'origine conservés.
    tmp.write_bytes((b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b"") + new.encode("utf-8"))
    tmp.replace(path)
    return list_answers(root)


__all__ = ["dossier_root", "list_answers", "save_answer"]
