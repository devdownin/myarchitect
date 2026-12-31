"""Ce qu'un code C# ne fait qu'en développement : le bloc d'un ``if (app.Environment.IsDevelopment())``.

Le modèle Aspire n'ouvre ``/health`` que là. Le compter comme un contrôle de santé promettrait à l'exploitation une route absente en production.
"""

from __future__ import annotations

import re

from .kafka_topics import blank_java_comments

_IF_RE = re.compile(r"\bif\s*\((?=[^{};]*\bIsDevelopment\s*\()")


def _closing(text: str, start: int, pair: str) -> int:
    depth = 0
    for i in range(start, len(text)):
        depth += (text[i] == pair[0]) - (text[i] == pair[1])
        if not depth:
            return i
    return len(text)


def development_spans(text: str) -> list[tuple[int, int]]:
    """Zones du texte exécutées seulement en développement. Une négation ou un « ou » ne garantit rien : la zone n'est pas retenue."""
    if "IsDevelopment" not in text:
        return []
    code = re.sub(r'"(?:\\.|[^"\\\n])*"', lambda m: '"' + " " * (len(m[0]) - 2) + '"', blank_java_comments(text))
    out = []
    for m in _IF_RE.finditer(code):
        end = _closing(code, m.end() - 1, "()")
        condition = code[m.end():end]
        if "||" in condition or re.search(r"!\s*[\w.]*\bIsDevelopment|IsDevelopment\s*\(\s*\)\s*(?:==\s*false|is\s+false)", condition):
            continue
        body = end + 1 + len(code[end + 1:]) - len(code[end + 1:].lstrip())
        stop = _closing(code, body, "{}") if code[body:body + 1] == "{" else code.find(";", body)
        out.append((body, stop if stop >= 0 else len(code)))
    return out


def development_only(text: str, position: int) -> bool:
    return any(a <= position <= b for a, b in development_spans(text))


__all__ = ["development_only", "development_spans"]
