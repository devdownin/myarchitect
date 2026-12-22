"""Constantes ``String`` du code Java : littéral, alias d'une autre constante ou concaténation."""

from __future__ import annotations

import re

from tree_sitter import Node


def _text(node: Node | None) -> str:
    return node.text.decode("utf-8", errors="replace") if node is not None and node.text else ""


class JavaConstants:
    def __init__(self) -> None:
        self.values: dict[str, set[tuple[str, str]]] = {}  # nom -> (expression, classe)

    def index(self, body: Node, owner: str) -> None:
        for c in body.children:
            if c.type not in ("field_declaration", "constant_declaration"):
                continue
            for d in c.children_by_field_name("declarator"):
                val = d.child_by_field_name("value")
                if val is not None and _text(c.child_by_field_name("type")).endswith("String"):
                    n = _text(d.child_by_field_name("name"))
                    for key in (n, f"{owner}.{n}"):
                        self.values.setdefault(key, set()).add((_text(val), owner))

    def resolve(self, expr: str, owner: str, depth: int = 0) -> str | None:
        """La chaîne que vaut ``expr`` ; ``None`` si une seule de ses parties échappe."""
        if depth > 6:
            return None
        parts = re.findall(r'"(?:[^"\\]|\\.)*"|[^+\s"]+', expr)
        out = ""
        for part in parts:
            if part.startswith('"'):
                out += part[1:-1]
                continue
            hits = (self.values.get(f"{owner}.{part}") or self.values.get(".".join(part.split(".")[-2:]))
                    or self.values.get(part) or set())
            values = {self.resolve(e, o, depth + 1) for e, o in hits}
            if len(values) != 1 or None in values:
                return None
            out += str(next(iter(values)))
        return out if parts else None
