"""Une phrase à retenir par tableau du DAA, écrite par l'agent et retirée dès que son tableau change.

Un tableau de quarante routes ne dit pas ce qu'il montre. L'agent le lit et l'écrit en une phrase (lecture ``takeaway``).
La citation du code ne suffit pas à la tenir à jour : la phrase porte sur le tableau entier, dont elle garde l'empreinte.
"""

from __future__ import annotations

from collections.abc import Sequence
import hashlib
import json
from pathlib import Path
import re
from typing import Any

from .code_notes import CodeNote, trust_of

KIND = "takeaway"
MIN_ROWS = 3  # en dessous, le tableau se lit d'un coup d'œil
_EXCERPT = 12
_MAX_READ = 3
TABLES: dict[str, str] = {
    "domaines": "Domaines de l'application", "composants": "Composants et dépendances", "appels": "Appels entre services", "versions": "Versions et fin de support",
    "entites": "Entités", "relations": "Relations entre entités", "api": "API HTTP", "evenements": "Événements", "traitements": "Traitements planifiés et de fond",
    "externes": "Systèmes externes", "regles": "Règles de gestion", "acces": "Contrôles d'accès", "metriques-applications": "Métriques par application",
    "metriques": "Métriques spécifiques", "ensembles": "Ensembles de métriques fournis par des librairies", "sans-metrique": "Traitements sans métrique spécifique",
    "ecarts": "Écarts entre le code et le schéma",
}
_MARK_RE = re.compile(r"^<!--daa-table:([\w-]+)-->$")
_REF_RE = re.compile(r"`([^`\s:]+):(\d+)(?:-\d+)?`")


def mark(key: str) -> str:
    """Repère posé devant un tableau ; ``place`` le retire toujours du document."""
    assert key in TABLES, key
    return f"<!--daa-table:{key}-->"


def _tables(lines: Sequence[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for i, line in enumerate(lines):
        if m := _MARK_RE.match(line):
            end = next((j for j in range(i + 1, len(lines)) if not lines[j].startswith("|")), len(lines))
            out[m[1]] = list(lines[i + 1 : end])
    return out


def _print(table: Sequence[str]) -> str:
    """Empreinte du contenu. Un numéro de ligne qui bouge ne change pas ce que le tableau montre."""
    return hashlib.sha256(_REF_RE.sub(r"`\1`", "\n".join(table)).encode("utf-8")).hexdigest()[:16]


def _windows(table: Sequence[str]) -> list[str]:
    """Quelques lignes de code citées par le tableau, une par fichier, réparties sur sa longueur."""
    refs = {m[1]: int(m[2]) for row in table for m in _REF_RE.finditer(row)}
    found = list(refs.items())
    step = max(1, len(found) // _MAX_READ)
    return [f"{path}:{max(1, line)}-{line + 8}" for path, line in found[::step][:_MAX_READ]]


def describe(lines: Sequence[str]) -> list[dict[str, Any]]:
    """Les tableaux d'un DAA complet qui méritent une phrase, avec de quoi l'écrire."""
    out = []
    for key, table in _tables(lines).items():
        rows = len(table) - 2
        if rows >= MIN_ROWS and (read := _windows(table)):  # sans ligne citée, rien ne fonderait la phrase
            out.append({"key": key, "title": TABLES[key], "rows": rows, "print": _print(table), "read": read, "excerpt": table[: _EXCERPT + 2]})
    return out


def sort_notes(notes: Sequence[CodeNote], tables: Sequence[dict[str, Any]]) -> tuple[dict[str, CodeNote], list[str]]:
    """Phrases encore justes, par tableau, et titres des tableaux dont la phrase est à refaire."""
    now = {t["key"]: t["print"] for t in tables}
    mine = [n for n in notes if n.kind == KIND and n.covers]
    kept = {n.covers[0]: n for n in mine if n.about == now.get(n.covers[0])}
    return kept, [TABLES.get(n.covers[0], n.subject) for n in mine if n.covers[0] not in kept]


def place(lines: Sequence[str], kept: dict[str, CodeNote]) -> list[str]:
    """Retire les repères et pose chaque phrase devant son tableau."""
    out: list[str] = []
    for line in lines:
        if not (m := _MARK_RE.match(line)):
            out.append(line)
        elif note := kept.get(m[1]):
            out += [f"**À retenir.** {note.statement} (lecture LLM, {trust_of(note)} ; {', '.join(f'`{e}`' for e in note.evidence)})", ""]
    return out


def folder_tables(folder: Path) -> list[dict[str, Any]]:
    """Tableaux du DAA déjà généré dans un dossier de livrables ; vide s'il n'y en a pas."""
    for path in (folder / "daa" / "daa-knowledge.json", folder / "daa-knowledge.json"):
        if path.is_file():
            try:
                return [t for t in json.loads(path.read_text(encoding="utf-8")).get("tables") or [] if t["key"] in TABLES]
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                return []
    return []


__all__ = ["KIND", "TABLES", "describe", "folder_tables", "mark", "place", "sort_notes"]
