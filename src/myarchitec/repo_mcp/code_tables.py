"""Tables créées par le code lui-même : un ``CREATE TABLE`` envoyé à la base en JDBC ou en ADO.NET.

Ni le modèle de données (JPA, EF Core, scripts SQL) ni les migrations ne les montrent. On ne retient qu'une chaîne confiée à la
base ; un message d'erreur, un test de préfixe ou une table Flink SQL, qui n'est pas une table de base de données, sont écartés.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import re
from typing import Any

from myarchitec.common.exclusions import iter_audit_files

from .db_access import is_test_path
from .kafka_topics import blank_java_comments

_ACCESS = {
    ".java": ("JDBC", re.compile(r"\bjava\.sql\.|\bjavax\.sql\.|\borg\.springframework\.(?:jdbc|r2dbc)\.")),
    ".kt": ("JDBC", re.compile(r"\bjava\.sql\.|\bjavax\.sql\.|\borg\.springframework\.(?:jdbc|r2dbc)\.")),
    ".cs": ("ADO.NET", re.compile(r"\busing\s+(?:System\.Data|Microsoft\.Data|Microsoft\.EntityFrameworkCore|Npgsql|MySql|MySqlConnector|Oracle\.|Dapper)")),
}
_FLINK_RE = re.compile(r"\borg\.apache\.flink\b")
# Une migration versionnée écrite en code a justement ce rôle.
_MIGRATION_RE = re.compile(r"\bBaseJavaMigration\b|\bBaseKotlinMigration\b|:\s*Migration\b|\[Migration\(")
_LITERAL_RE = re.compile(r'"""(?P<block>.*?)"""|[@$]*"(?P<line>(?:\\.|[^"\\\n])*)"', re.S)
_CREATE_RE = re.compile(r"(?:^|;)\s*CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?((?:[\w`\[\]]|\\\"|\.)+)\s*(?:\(|$)", re.I)
# Ce qui précède la chaîne : un appel qui exécute du SQL, une commande ADO.NET ou une affectation.
_SENT_RE = re.compile(
    r"(?:\b(?:execute\w*|addBatch|batchUpdate|update|prepareStatement|prepareCall|sql|Execute\w*|new\s+\w*Command)\s*\(|(?<![=!<>])=)\s*[@$]*$")


def created_tables(text: str, suffix: str) -> list[dict[str, Any]]:
    """Les tables qu'un fichier source crée, avec la ligne de l'instruction."""
    if suffix not in _ACCESS or not re.search(r"CREATE\s+TABLE", text, re.I):
        return []
    api, access = _ACCESS[suffix]
    if not access.search(text) or _FLINK_RE.search(text) or _MIGRATION_RE.search(text):
        return []
    code, out = blank_java_comments(text), []
    for literal in _LITERAL_RE.finditer(code):
        if not _SENT_RE.search(code[max(0, literal.start() - 120): literal.start()]):
            continue
        group = "block" if literal["block"] is not None else "line"
        for m in _CREATE_RE.finditer(literal[group]):
            name = re.sub(r'[`"\\\[\]]', "", m.group(1)).rpartition(".")[2]
            if name:
                out.append({"name": name, "orm": api, "line": code.count("\n", 0, literal.start(group) + m.start(1)) + 1})
    return out


def code_tables(root: str | Path, extra_excludes: Sequence[str] = ()) -> list[dict[str, Any]]:
    base, out = Path(root), []
    for path in iter_audit_files(base, extra_excludes=extra_excludes):
        rel, suffix = path.relative_to(base).as_posix(), path.suffix.lower()
        if suffix in _ACCESS and not is_test_path(rel):
            out += [{**t, "path": rel} for t in created_tables(path.read_text(encoding="utf-8-sig", errors="replace"), suffix)]
    return sorted(out, key=lambda t: (t["path"], t["line"]))


__all__ = ["code_tables", "created_tables"]
