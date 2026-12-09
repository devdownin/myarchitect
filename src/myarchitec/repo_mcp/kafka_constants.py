"""Constantes de topics et de groupes définies dans un autre fichier que celui qui les emploie.

Un dépôt range souvent ses noms de topics dans une classe ou un module partagé (``Topics.ORDERS``,
``export const TOPICS = {…}``, ``topics.py``). Lue fichier par fichier, l'extraction laisse ces appels
« non résolus ». Ce module relève les constantes de chaînes de tout le dépôt (Java, C#, TypeScript /
JavaScript, Python) et les imports qui les nomment, puis remplace une expression par sa valeur — à une
condition : la référence désigne une seule valeur. Deux constantes homonymes de valeurs différentes ne
se départagent pas : elles deviennent des ``candidates``, montrées au lecteur, jamais choisies.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any

from .kafka_topics import GROUP_NAME_RE, TOPIC_NAME_RE, blank_java_comments

JAVA_CONST_RE = re.compile(r"\bstatic\s+final\s+String\s+(\w+)\s*=\s*\"([^\"\n]*)\"\s*;")
JAVA_IFACE_CONST_RE = re.compile(r"^[ \t]*(?:public\s+)?String\s+(\w+)\s*=\s*\"([^\"\n]*)\"\s*;", re.M)
CS_CONST_RE = re.compile(r"\b(?:const|static\s+readonly)\s+string\s+(\w+)\s*=\s*\"([^\"\n]*)\"\s*;")
OWNER_RE = re.compile(r"\b(?:class|interface|enum|record|struct)\s+(\w+)")
JAVA_STATIC_IMPORT_RE = re.compile(r"^\s*import\s+static\s+[\w.]*?\.(\w+)\.(\w+|\*)\s*;", re.M)
TS_TOP_CONST_RE = re.compile(
    r"""^[ \t]*(?:export\s+)?(?:const|let|var)\s+(\w+)\s*(?::\s*string\s*)?=\s*(['"`])([^'"`\n$]*)\2""", re.M)
TS_OBJECT_RE = re.compile(r"\b(?:const|enum)\s+(\w+)\s*(?::[^={]+)?=?\s*\{([^{}]*)\}")
TS_MEMBER_RE = re.compile(r"""\b(\w+)\s*[:=]\s*(['"`])([^'"`\n$]*)\2""")
TS_NAMED_IMPORT_RE = re.compile(r"""\bimport\s*(?:type\s+)?\{([^}]*)\}\s*from\s*['"]([^'"]+)['"]""")
TS_NS_IMPORT_RE = re.compile(r"""\bimport\s*\*\s*as\s+(\w+)\s+from\s*['"]([^'"]+)['"]""")
PY_CONST_RE = re.compile(r"""^([A-Za-z_]\w*)\s*(?::\s*str\s*)?=\s*(['"])([^'"\n]*)\2\s*(?:#.*)?$""", re.M)
PY_FROM_IMPORT_RE = re.compile(r"^\s*from\s+([\w.]+)\s+import\s+\(?([^)\n]+)\)?", re.M)
PY_IMPORT_AS_RE = re.compile(r"^\s*import\s+([\w.]+)\s+as\s+(\w+)", re.M)

QUALIFIED_RE = re.compile(r"^(?:this\.)?(?:[\w$]+\.)*?([\w$]+)\.([\w$]+)$")
BARE_RE = re.compile(r"^[\w$]+$")


def _stem(module: str) -> str:
    return re.split(r"[./\\]", module.rstrip("/"))[-1] or module


@dataclass
class SharedConstants:
    """``(propriétaire, nom) → {valeur: site}`` et, par fichier, les noms importés."""

    values: dict[tuple[str, str], dict[str, str]] = field(default_factory=dict)
    bare: dict[str, dict[str, str]] = field(default_factory=dict)
    aliases: dict[str, dict[str, str]] = field(default_factory=dict)
    wildcards: dict[str, list[str]] = field(default_factory=dict)

    def add(self, owner: str, name: str, value: str, site: str) -> None:
        if TOPIC_NAME_RE.match(value) or GROUP_NAME_RE.match(value):
            self.values.setdefault((owner, name), {}).setdefault(value, site)

    def read(self, path: Path, rel: str) -> None:
        ext = path.suffix.lower()
        if ext not in (".java", ".cs", ".ts", ".tsx", ".js", ".mjs", ".cjs", ".py"):
            return
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            return
        if ext in (".java", ".cs"):
            self._read_java_like(text, rel, ext)
        elif ext == ".py":
            self._read_python(text, rel, path.stem)
        else:
            self._read_ts(text, rel, path.stem)

    def _owner_at(self, code: str, pos: int, default: str) -> str:
        owners = [m.group(1) for m in OWNER_RE.finditer(code, 0, pos)]
        return owners[-1] if owners else default

    def _read_java_like(self, text: str, rel: str, ext: str) -> None:
        code = blank_java_comments(text)
        patterns = [CS_CONST_RE] if ext == ".cs" else [JAVA_CONST_RE]
        if ext == ".java" and re.search(r"\binterface\s+\w+", code):
            patterns.append(JAVA_IFACE_CONST_RE)
        for pat in patterns:
            for m in pat.finditer(code):
                ln = text[: m.start()].count("\n") + 1
                self.add(self._owner_at(code, m.start(), Path(rel).stem), m.group(1), m.group(2), f"{rel}:{ln}")
        for m in JAVA_STATIC_IMPORT_RE.finditer(code):
            if m.group(2) == "*":
                self.wildcards.setdefault(rel, []).append(m.group(1))
            else:
                self.bare.setdefault(rel, {})[m.group(2)] = m.group(1)

    def _read_ts(self, text: str, rel: str, stem: str) -> None:
        code = blank_java_comments(text)
        for m in TS_TOP_CONST_RE.finditer(code):
            self.add(stem, m.group(1), m.group(3), f"{rel}:{text[: m.start()].count(chr(10)) + 1}")
        for m in TS_OBJECT_RE.finditer(code):
            for mm in TS_MEMBER_RE.finditer(m.group(2)):
                pos = m.start(2) + mm.start()
                self.add(m.group(1), mm.group(1), mm.group(3), f"{rel}:{text[:pos].count(chr(10)) + 1}")
        for m in TS_NAMED_IMPORT_RE.finditer(code):
            for item in m.group(1).split(","):
                parts = item.strip().split()
                if not parts:
                    continue
                local = parts[-1] if len(parts) == 3 and parts[1] == "as" else parts[0]
                # « import { TOPICS } » : TOPICS.ORDERS se lit dans l'objet TOPICS ; « import { ORDERS } » dans le module.
                self.bare.setdefault(rel, {})[local] = _stem(m.group(2))
        for m in TS_NS_IMPORT_RE.finditer(code):
            self.aliases.setdefault(rel, {})[m.group(1)] = _stem(m.group(2))

    def _read_python(self, text: str, rel: str, stem: str) -> None:
        for m in PY_CONST_RE.finditer(text):
            self.add(stem, m.group(1), m.group(3), f"{rel}:{text[: m.start()].count(chr(10)) + 1}")
        for m in PY_FROM_IMPORT_RE.finditer(text):
            for item in m.group(2).split(","):
                parts = item.strip().split()
                if not parts or parts[0] == "*":
                    continue
                local = parts[-1] if len(parts) == 3 and parts[1] == "as" else parts[0]
                # « from app import topics » importe un module, « from app.topics import ORDERS » une constante.
                self.aliases.setdefault(rel, {})[local] = parts[0]
                self.bare.setdefault(rel, {})[local] = _stem(m.group(1))
        for m in PY_IMPORT_AS_RE.finditer(text):
            self.aliases.setdefault(rel, {})[m.group(2)] = _stem(m.group(1))

    def lookup(self, expr: str, rel: str) -> tuple[set[str], list[str]]:
        """Les valeurs possibles d'une référence lue dans ``rel``, et leurs sites."""
        expr = " ".join(expr.split())
        keys: list[tuple[str, str]] = []
        m_q = QUALIFIED_RE.match(expr)
        if m_q:
            owner = m_q.group(1)
            keys.append((self.aliases.get(rel, {}).get(owner, owner), m_q.group(2)))
        elif BARE_RE.match(expr):
            owner = self.bare.get(rel, {}).get(expr)
            owners = [owner] if owner else list(self.wildcards.get(rel, []))
            keys.extend((o, expr) for o in owners)
        found: dict[str, str] = {}
        for key in keys:
            for value, site in self.values.get(key, {}).items():
                found.setdefault(value, site)
        return set(found), sorted(set(found.values()))

    def resolve(self, expr: str, rel: str, name_re: re.Pattern[str]) -> tuple[str | None, list[str], list[str]]:
        """``(valeur, sites, candidates)`` : une valeur seulement si la référence n'en désigne qu'une."""
        values, sites = self.lookup(expr, rel)
        values = {v for v in values if name_re.match(v)}
        if len(values) == 1:
            return next(iter(values)), sites, []
        return None, sites, sorted(values)


def resolve_shared_constants(events: list[dict[str, Any]], constants: SharedConstants) -> int:
    """Remplace dans ``events`` les expressions qui désignent une constante d'un autre fichier ; rend leur nombre."""
    resolved = 0
    for e in events:
        d = e.get("details", {})
        kind = e.get("kind")
        if kind in ("kafka_producer", "kafka_consumer") and not d.get("topic") and d.get("topic_expression"):
            key, name_re = "topic", TOPIC_NAME_RE
        elif kind == "kafka_consumer_group" and not d.get("group") and d.get("group_expression"):
            key, name_re = "group", GROUP_NAME_RE
        else:
            continue
        expr = d[f"{key}_expression"]
        value, sites, candidates = constants.resolve(expr, e["path"], name_re)
        if value:
            d[key] = value
            d["constant"] = expr
            d["resolved_via"] = f"constante {sites[0]}"
            resolved += 1
        elif candidates and not d.get("candidates"):
            d["candidates"] = candidates
    return resolved
