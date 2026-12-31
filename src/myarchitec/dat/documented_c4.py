"""Schémas C4 déjà écrits par l'équipe : Mermaid (``C4Context``…) dans la documentation, ou C4-PlantUML.

Les deux partagent les mêmes macros (``Person``, ``Container``, ``Rel``…). Le schéma est repris tel que l'équipe l'a
écrit : tout y est ``DECLARED``, rien n'est comparé au code. Un schéma libre (``flowchart``) n'est pas lu.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
import re
from typing import Any, Literal

from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.redaction import redact_text
from myarchitec.repo_mcp.db_access import is_test_path

from .c4_builder import render_c4_mermaid, sanitize_mermaid_id, validate_mermaid_diagram
from .models import C4DiagramSpec, C4Element, C4Relation

MAX_DOCUMENTED = 6
Level = Literal["context", "container", "component", "deployment"]
_SUFFIXES = (".md", ".markdown", ".mmd", ".mermaid", ".puml", ".plantuml")
_FENCE_RE = re.compile(r"^[ \t]*```(?:mermaid|plantuml|puml)[^\n]*\n(.*?)^[ \t]*```", re.S | re.M)
_LEVEL_RE = re.compile(r"^[ \t]*C4(Context|Container|Component|Deployment)\b", re.M)
_TITLE_RE = re.compile(r"^[ \t]*title:?[ \t]+(.+?)[ \t]*$", re.M)
_MACRO_RE = re.compile(
    r"^[ \t]*(?:(?P<box>(?:Enterprise_|System_|Container_)?Boundary|(?:Deployment_)?Node(?:_[LR])?)"
    r"|(?P<rel>(?:Bi)?Rel(?:_\w+)?)"
    r"|(?P<kind>Person|System|Container|Component)(?P<store>Db|Queue)?(?P<ext>_Ext)?)"
    r"[ \t]*\((?P<args>(?:\"[^\"]*\"|[^()\"]|\([^()]*\))*)\)|(?P<close>^[ \t]*\})", re.M)
_ARG_RE = re.compile(r'\s*((?:"[^"]*"|[^,"])*)(?:,|$)')


def _args(text: str) -> list[str]:
    """Arguments positionnels ; ``$tags="x"`` ne sert qu'à la mise en forme."""
    parts = [m[1].strip() for m in _ARG_RE.finditer(text)]
    return [re.sub(r"\s*(?:<br\s*/?>|\\n)\s*", " ", p.strip('"')).strip() for p in parts if p and not p.startswith("$")]


def _sources(text: str, suffix: str) -> Iterator[tuple[int, str]]:
    if suffix in (".md", ".markdown"):
        for m in _FENCE_RE.finditer(text):
            yield text.count("\n", 0, m.start()) + 1, m[1]
    else:
        yield 1, text


def _heading(text: str, line: int) -> str:
    before = re.findall(r"^#{1,6}[ \t]+(.+?)[ \t#]*$", "\n".join(text.splitlines()[: line - 1]), re.M)
    return before[-1] if before else ""


def _parse(code: str, ref: str) -> C4DiagramSpec | None:
    code = re.sub(r"^[ \t]*(?:%%|').*$", "", code, flags=re.M)
    used: set[str] = set()
    ids: dict[str, str] = {}
    boxes: list[str | None] = []
    elements: list[C4Element] = []
    links: list[tuple[str, list[str]]] = []
    kinds: set[str] = set()
    for m in _MACRO_RE.finditer(code):
        if m["close"]:
            if boxes:
                boxes.pop()
            continue
        args = _args(m["args"])
        if m["box"]:
            if code[m.end():].lstrip(" \t\r\n").startswith("{"):
                boxes.append(args[1] if len(args) > 1 else args[0] if args else None)
        elif m["rel"]:
            links.append((m["rel"], args))
        elif len(args) > 1 and args[0] not in ids and args[1]:
            ids[args[0]] = sanitize_mermaid_id(args[0], used)
            kinds.add(m["kind"])
            typed = m["kind"] in ("Container", "Component")  # (alias, nom, technologie, description)
            kind: Any = ("database" if m["store"] == "Db" else "broker" if m["store"] == "Queue" else "external_system" if m["ext"] and m["kind"] != "Person"
                         else m["kind"].lower())
            rest = args[2:]
            elements.append(C4Element(
                id=ids[args[0]], name=args[1], kind=kind, technology=(rest[0] or None) if typed and rest else None,
                description=(rest[1] if typed and len(rest) > 1 else rest[0] if rest and not typed else None) or None,
                boundary=next((b for b in reversed(boxes) if b), None), status="DECLARED", evidence_refs=[ref]))
    if not elements:
        return None
    relations = []
    for name, args in links:
        if len(args) < 2 or args[0] not in ids or args[1] not in ids:
            continue
        ends = [(ids[args[0]], ids[args[1]])]
        if name.startswith("Rel_Back"):
            ends = [ends[0][::-1]]
        elif name.startswith("BiRel"):
            ends.append(ends[0][::-1])
        relations += [C4Relation(source_id=a, target_id=b, label=(args[2] if len(args) > 2 else "") or "Utilise", status="DECLARED",
                                 protocol=(args[3] if len(args) > 3 else "") or None, evidence_refs=[ref]) for a, b in ends]
    said = _LEVEL_RE.search(code)
    level: Any = said[1].lower() if said else next((k.lower() for k in ("Component", "Container") if k in kinds), "context")
    title = _TITLE_RE.search(code)
    return C4DiagramSpec(level=level, title=title[1].strip('"') if title else "", elements=elements, relations=relations)


def documented_diagrams(root: Path) -> tuple[list[C4DiagramSpec], list[str]]:
    """Schémas C4 de la documentation, du plus large au plus fin, et ce qui n'a pas pu être repris."""
    root = root.resolve()
    found: list[C4DiagramSpec] = []
    limits: list[str] = []
    seen: set[tuple[Any, ...]] = set()
    for path in iter_audit_files(root):
        rel = path.relative_to(root).as_posix()
        if path.suffix.lower() not in _SUFFIXES or is_test_path(rel) or any(p.startswith(".") for p in rel.split("/")[:-1]):
            continue
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        if not re.search(r"\b(?:Person|System|Container|Component)(?:Db|Queue)?(?:_Ext)?[ \t]*\(", text):
            continue
        text = redact_text(text).text
        for line, code in _sources(text, path.suffix.lower()):
            spec = _parse(code, f"{rel}:{line}")
            if spec is None:
                continue
            key = (spec.level, *sorted(e.id for e in spec.elements))
            if key in seen:
                continue  # une traduction ou une copie du même schéma
            seen.add(key)
            spec.title = spec.title or _heading(text, line) or path.stem
            spec.source = f"{rel}:{line}"
            spec.mermaid_code = render_c4_mermaid(spec)
            if errors := validate_mermaid_diagram(spec.mermaid_code):
                limits.append(f"Schéma C4 de {spec.source} non repris : {errors[0]}")
                continue
            found.append(spec)
    order = ("context", "container", "component", "deployment")
    found.sort(key=lambda d: (order.index(d.level), str(d.source)))
    if len(found) > MAX_DOCUMENTED:
        limits.append(f"Schémas C4 de l'équipe non repris, au-delà de {MAX_DOCUMENTED} : " + ", ".join(str(d.source) for d in found[MAX_DOCUMENTED:]) + ".")
    return found[:MAX_DOCUMENTED], limits
