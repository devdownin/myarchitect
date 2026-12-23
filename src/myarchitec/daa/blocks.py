"""Découpe du Markdown du DAA et du DEX, commune aux versions Word et HTML."""

from __future__ import annotations

import re
from typing import Any

from myarchitec.report_mcp.spec_charts import _is_separator_row, _split_md_row


def parse_blocks(md: str) -> list[tuple[str, Any]]:
    """Découpe le Markdown produit par ``render_daa_markdown`` (titres, tableaux, puces, diagrammes, code, paragraphes)."""
    out: list[tuple[str, Any]] = []
    lines = md.splitlines()
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if not s:
            i += 1
        elif s.startswith("```"):
            j = next(k for k in range(i + 1, len(lines)) if lines[k].strip().startswith("```"))
            lang, body = s[3:].strip(), "\n".join(lines[i + 1 : j])
            out.append(("mermaid", body) if lang == "mermaid" else ("code", (lang, body)))
            i = j + 1
        elif m := re.match(r"^(#{1,3}) (.*)$", s):
            out.append((f"h{len(m[1]) - 1}", m[2]))
            i += 1
        elif s.startswith("|") and i + 1 < len(lines) and _is_separator_row(_split_md_row(lines[i + 1])):
            head = split_cells(s)
            rows = []
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(split_cells(lines[i].strip()))
                i += 1
            if any(len(r) != len(head) for r in rows):
                raise ValueError(f"Tableau mal formé : {head}")
            out.append(("table", (head, rows)))
        elif s.startswith("- "):
            out.append(("bullet", s[2:]))
            i += 1
        else:
            out.append(("text", s))
            i += 1
    return out


def split_cells(line: str) -> list[str]:
    """Cellules d'une ligne ; ``\\|`` est un caractère de la cellule, pas une séparation."""
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line.strip()[1:-1])]
