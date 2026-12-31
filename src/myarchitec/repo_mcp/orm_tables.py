"""Tables déclarées en Python (SQLModel, SQLAlchemy, Django) : leur nom et leur place, pas leurs colonnes.

``data_model_python`` lit leurs colonnes. Ce relevé, plus simple, sert de contrôle : une table qu'il voit et que le modèle de
données n'a pas lue (fichier illisible, forme inconnue) est annoncée dans le dossier.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import re
from typing import Any

from myarchitec.common.exclusions import iter_audit_files

from .db_access import is_test_path

_CLASS_RE = re.compile(r"^class\s+(\w+)\s*\(([^)]*)\)\s*:", re.M)


def _orm(bases: str, body: str, text: str) -> str:
    if re.search(r"\btable\s*=\s*True\b", bases):
        return "SQLModel"
    if re.search(r"\bmodels\.Model\b", bases) and "django" in text:
        return "" if re.search(r"^\s+abstract\s*=\s*True", body, re.M) else "Django"
    if re.search(r"^\s+__tablename__\s*=|^\s+__table__\s*=", body, re.M):
        return "SQLAlchemy"
    return ""


def python_tables(root: str | Path, extra_excludes: Sequence[str] = ()) -> list[dict[str, Any]]:
    base, out = Path(root), []
    for path in iter_audit_files(base, extra_excludes=extra_excludes):
        rel = path.relative_to(base).as_posix()
        if path.suffix != ".py" or is_test_path(rel):
            continue
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        found = list(_CLASS_RE.finditer(text))
        for i, m in enumerate(found):
            body = text[m.end(): found[i + 1].start() if i + 1 < len(found) else len(text)]
            if orm := _orm(m.group(2), body, text):
                out.append({"name": m.group(1), "orm": orm, "path": rel, "line": text.count("\n", 0, m.start()) + 1})
    return sorted(out, key=lambda t: (t["path"], t["line"]))


__all__ = ["python_tables"]
