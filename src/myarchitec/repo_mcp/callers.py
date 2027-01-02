"""Qui appelle ce code : appelants, appels sortants et implémentations d'une méthode ou d'un type, en lecture seule.

Une recherche de texte mêle les homonymes et rate l'appel fait à travers une interface. Ici les appels sont résolus par
les types (``call_graph``). Ce qui n'a pas pu l'être est rendu à part, comme appelant possible : la réponse ne dit
jamais que personne n'appelle un code, seulement ce qui a été trouvé et ce qu'elle ne sait pas suivre.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
import difflib
from pathlib import Path
import re
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.redaction import redact_text
from myarchitec.common.workspace import IsolatedWorkspace, resolve_source

from .call_graph import CONSTRUCTOR, LANGUAGE_BY_SUFFIX, CallGraph, CallSite, build_call_graph, innermost_spans
from .db_access import is_test_path

MAX_SYMBOLS = 5
MAX_MATCHES = 3
_MAX_SCAN = 1_000_000
_MAX_MENTIONS = 8
_MARK_RE = re.compile(r"^\s*(@(?!interface\b|Override\b|SuppressWarnings\b|Test\b)[A-Za-z_][\w.]*|\[(?!Fact\b|Theory\b)[A-Z]\w*)")
# Ce qui peut appeler du code sans être lu par le graphe, et ce qui ne peut que nommer une classe en entier.
_CALLING = (".kt", ".kts", ".scala", ".groovy", ".vb", ".fs", ".razor", ".cshtml", ".xaml", ".aspx", ".jsp", ".xhtml", ".html", ".js", ".jsx", ".vue", ".xml")
_NAMING = (".yml", ".yaml", ".properties", ".json", ".toml", ".conf")
LIMITS = [
    "Non suivis : réflexion, configuration, injection par nom, échanges HTTP ou Kafka entre programmes.",
    "Les surcharges d'une méthode sont confondues ; un appel d'une surcharge à l'autre n'est pas montré.",
]
_BY_NAME = "Python et TypeScript : un appel est rattaché par le nom quand une seule méthode du dépôt le porte."


def _known(graph: CallGraph, asked: str) -> list[str]:
    """Les symboles que désigne ``Type#methode``, ``Type.methode``, ``methode``, ``Type`` ou ``chemin:ligne``."""
    text = asked.strip().strip("`").removesuffix("()").replace("::", "#")
    if place := re.fullmatch(r"(.+\.\w+):(\d+)(?:-\d+)?", text):
        parsed = graph.files.get(place[1].replace("\\", "/").removeprefix("./"))
        return list(dict.fromkeys(s.key for s in innermost_spans(parsed.spans, int(place[2])))) if parsed else []
    if text in graph.symbol_loc:
        return [text]
    owner, sep, name = text.rpartition("#") if "#" in text else text.rpartition(".")
    if sep:
        types = [k for k in graph.types if k == owner or k.endswith("." + owner)]
        if name == owner.rpartition(".")[2]:
            name = CONSTRUCTOR
        # Une méthode héritée se demande souvent sur la classe qui l'utilise.
        if hits := [hit for k in types if (hit := graph.lookup_method(k, name))]:
            return sorted(set(hits))
        return sorted(k for k in graph.types if k.endswith("." + text)) if "#" not in text else []
    return sorted(graph.by_simple.get(text) or [f"{k}#{text}" for k, info in graph.types.items() if text in info.methods])


def _above(graph: CallGraph, key: str) -> list[str]:
    owner, sep, name = key.partition("#")
    if not sep or name == CONSTRUCTOR:
        return []
    return [f"{k}#{name}" for k in graph.supertype_closure(owner) if name in graph.types[k].methods]


def _below(graph: CallGraph, key: str) -> list[str]:
    owner, sep, name = key.partition("#")
    if name == CONSTRUCTOR:
        return []
    out, seen, waiting = [], {owner}, deque(sorted(graph.subtypes.get(owner, ())))
    while waiting:
        k = waiting.popleft()
        if k in seen:
            continue
        seen.add(k)
        if not sep or name in graph.types[k].methods:
            out.append(f"{k}#{name}" if sep else k)
        waiting.extend(sorted(graph.subtypes.get(k, ())))
    return out


class _Text:
    """Les lignes des fichiers lus, secrets masqués."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self.files, self.lines = files, dict[str, list[str]]()

    def of(self, path: str) -> list[str]:
        if path not in self.lines:
            self.lines[path] = self.files[path].decode("utf-8", "replace").splitlines()
        return self.lines[path]

    def at(self, path: str, line: int, around: int) -> str:
        lines = self.of(path)
        first, last = max(1, line - around), min(len(lines), line + around)
        return redact_text("\n".join(lines[i - 1][:240].strip() if not around else f"{i}: {lines[i - 1][:240]}" for i in range(first, last + 1))).text


def _declared(graph: CallGraph, text: _Text, key: str) -> list[dict[str, Any]]:
    path = graph.symbol_loc[key][0]
    spans = [(path, s) for s in graph.files[path].spans if s.key == key]
    # Une classe partielle C# est écrite dans plusieurs fichiers.
    spans += [(p, s) for p, f in graph.files.items() if p != path for s in f.spans if s.key == key]
    out = []
    for where, s in spans[:6]:
        # Une annotation tient avant la première ligne de code de la déclaration.
        head: list[str] = []
        for line in text.of(where)[s.start - 1 : min(s.end, s.start + 12)]:
            if mark := _MARK_RE.match(line):
                head.append(redact_text(line.strip()[:160]).text if mark[1] else "")
            elif line.strip() and not line.strip().startswith(("*", "/", ")", '"')):
                break
        out.append({"path": where, "lines": f"{s.start}-{s.end}", **({"annotations": head} if head else {})})
    return out


def _callers(graph: CallGraph, text: _Text, key: str, *, depth: int, tests: bool, around: int, limit: int) -> dict[str, Any]:
    found: list[dict[str, Any]] = []
    in_tests, seen, done = 0, set[tuple[str, int, str]](), {key}
    waiting = deque([(key, 1)])
    while waiting:
        target, level = waiting.popleft()
        for reached in (target, *_above(graph, target)):
            for e in graph.reverse.get(reached, []):
                if (e.file, e.line, e.source) in seen:
                    continue
                seen.add((e.file, e.line, e.source))
                if is_test_path(e.file) and not tests:
                    in_tests += level == 1
                    continue
                found.append({"level": level, "caller": e.source, "path": e.file, "line": e.line, "code": text.at(e.file, e.line, around if level == 1 and "#" in target else 0),
                              **({"calls": target} if level > 1 else {}), **({"through": reached} if reached != target else {})})
                if level < depth and "#" in e.source and e.source not in done:
                    done.add(e.source)
                    waiting.append((e.source, level + 1))
    return {"total": len(found), "shown": found[:limit], **({"in_tests": in_tests} if in_tests else {})}


def _alike(site: CallSite, owner: str) -> bool:
    """`pilot.get(…)` a plus de chances de viser `ForecastPilotService#get` que `values.get(…)`."""
    before = re.findall(r"([A-Za-z]\w{2,})(?:\(\))?\??\." + re.escape(site.name) + r"\b", site.text)
    return any(w.casefold() in owner.rpartition(".")[2].casefold() for w in before)


def _possible(graph: CallGraph, text: _Text, key: str, tests: bool) -> list[dict[str, Any]]:
    owner, sep, name = key.partition("#")
    sites: list[CallSite] = [] if not sep or name == CONSTRUCTOR else graph.non_resolved_calls.get(name, [])
    lang = graph.types[owner].ctx.lang if owner in graph.types else ""
    out = {(s.file, s.line): {"caller": s.enclosing, "path": s.file, "line": s.line, "code": text.at(s.file, s.line, 0), "reason": s.reason}
           for s in sorted(sites, key=lambda s: not _alike(s, owner)) if s.category != "external" and (tests or not is_test_path(s.file)) and graph.files[s.file].ctx.lang == lang}
    return list(out.values())


def _calls(graph: CallGraph, key: str, outgoing: dict[str, list[tuple[str, int]]]) -> dict[str, Any]:
    known: dict[str, list[int]] = {}
    for target, line in outgoing.get(key, []):
        known.setdefault(target, []).append(line)
    rows: list[tuple[int, dict[str, Any]]] = []
    for t, lines in known.items():
        # L'accesseur d'un record n'est pas écrit : le type dit d'où il vient.
        loc = graph.symbol_loc.get(t) or graph.symbol_loc.get(t.partition("#")[0])
        rows.append((min(lines), {"target": t, "lines": sorted(set(lines)), **({"declared": f"{loc[0]}:{loc[1]}"} if loc else {})}))
    return {"total": len(rows), "shown": [row for _first, row in sorted(rows, key=lambda r: r[0])][:25]}


def _mentions(others: dict[str, bytes], text: _Text, key: str, lang: str) -> list[dict[str, Any]]:
    """Le nom écrit hors du code lu (XML Spring, page Razor, Kotlin) : un appel que le graphe ne voit pas."""
    owner, sep, method = key.partition("#")
    name = method if sep and method != CONSTRUCTOR else owner.rpartition(".")[2]
    # Un nom de méthode est souvent un mot courant : seul un appel ou un nom entre guillemets compte.
    word = re.compile(rf"\.{re.escape(name)}\s*\(|[\"'@>]{re.escape(name)}[\"'<(]" if name == method else rf"(?<!\w){re.escape(name)}(?!\w)")
    out: list[dict[str, Any]] = []
    for path, data in others.items():
        if path.lower().endswith((".js", ".jsx", ".vue")) and lang != "typescript":
            continue
        naming = path.lower().endswith(_NAMING)
        if name.encode() not in data or naming and (name == method or owner.encode() not in data):
            continue
        for i, line in enumerate(text.of(path), 1):
            if (owner in line) if naming else word.search(line):
                out.append({"path": path, "line": i, "code": text.at(path, i, 0)})
                if len(out) >= _MAX_MENTIONS:
                    return out
    return out


def _one(graph: CallGraph, text: _Text, others: dict[str, bytes], key: str, outgoing: dict[str, list[tuple[str, int]]], *, depth: int, tests: bool, around: int, limit: int) -> dict[str, Any]:
    owner, sep, _name = key.partition("#")
    declared = _declared(graph, text, key)
    callers = _callers(graph, text, key, depth=depth, tests=tests, around=around, limit=limit)
    possible = _possible(graph, text, key, tests)
    mentions = _mentions(others, text, key, graph.types[owner].ctx.lang if owner in graph.types else "")
    out: dict[str, Any] = {"symbol": key, "declared": declared, "callers": callers}
    if possible:
        out["possible_callers"] = {"total": len(possible), "shown": possible[:limit]}
    if mentions:
        out["mentions_elsewhere"] = mentions
    if sep:
        out["calls"] = _calls(graph, key, outgoing)
    if below := _below(graph, key):
        out["implementations"] = [{"symbol": k, "declared": f"{graph.symbol_loc[k][0]}:{graph.symbol_loc[k][1]}"} for k in below[:20] if k in graph.symbol_loc]
    if above := _above(graph, key):
        out["declared_by"] = above
    notes = []
    if any(d.get("annotations") for d in declared):
        notes.append("Porte une annotation : le cadriciel peut appeler ce code lui-même.")
    if sep and owner in graph.types and graph.types[owner].has_external_super:
        notes.append("Le type hérite d'un type extérieur au dépôt : un appel fait à travers lui n'est pas vu.")
    if not callers["total"]:
        notes.append("Aucun appelant trouvé hors des tests, ce qui ne prouve pas qu'il n'y en a pas." if callers.get("in_tests") else "Aucun appelant trouvé, ce qui ne prouve pas qu'il n'y en a pas.")
    if possible:
        notes.append("`possible_callers` : même nom de méthode, type du receveur inconnu ; lire la ligne avant de conclure.")
    if owner in graph.types and graph.types[owner].ctx.lang in ("python", "typescript"):
        notes.append(_BY_NAME)
    return {**out, "notes": notes} if notes else out


def find_callers(source_path: str | Path, symbols: Sequence[str], *, ref: str | None = None, depth: int = 1, include_tests: bool = False, context: int = 0,
                 limit: int = 20) -> dict[str, Any]:
    """Appelants, appels sortants et implémentations de 1 à 5 symboles."""
    wanted = list(dict.fromkeys(s.strip() for s in symbols if s and s.strip()))
    if not wanted or len(wanted) > MAX_SYMBOLS or any(len(s) > 300 for s in wanted):
        raise AuditError(ErrorCode.INVALID_INPUT, f"`symbols` attend de 1 à {MAX_SYMBOLS} noms : `Type#methode`, `methode`, `Type` ou `chemin:ligne`.")
    files, others = dict[str, bytes](), dict[str, bytes]()
    with IsolatedWorkspace(resolve_source(source_path, ref=ref)) as root:
        for path in iter_audit_files(root):
            if path.stat().st_size > _MAX_SCAN:
                continue
            kept = files if path.suffix.lower() in LANGUAGE_BY_SUFFIX else others if path.suffix.lower() in (*_CALLING, *_NAMING) else None
            if kept is not None and b"\0" not in (raw := path.read_bytes())[:4096]:
                kept[path.relative_to(root.resolve()).as_posix()] = raw
    graph, text = build_call_graph(files.items()), _Text({**files, **others})
    outgoing: dict[str, list[tuple[str, int]]] = {}
    for target, edges in graph.reverse.items():
        for e in edges:
            if e.kind == "call":
                outgoing.setdefault(e.source, []).append((target, e.line))
    results = []
    for asked in wanted:
        keys = [k for k in _known(graph, asked) if k in graph.symbol_loc]
        if not include_tests:
            keys = [k for k in keys if not is_test_path(graph.symbol_loc[k][0])] or keys
        row: dict[str, Any] = {"asked": asked, "matches": [_one(graph, text, others, k, outgoing, depth=max(1, min(depth, 3)), tests=include_tests, around=max(0, min(context, 5)),
                                                                limit=max(1, min(limit, 50))) for k in keys[:MAX_MATCHES]]}
        if len(keys) > MAX_MATCHES:
            row["other_matches"] = [f"{k} ({graph.symbol_loc[k][0]}:{graph.symbol_loc[k][1]})" for k in keys[MAX_MATCHES:MAX_MATCHES + 20]]
        if not keys:
            name = re.split(r"[#.]|::", asked.removesuffix("()"))[-1]
            names = {m for info in graph.types.values() for m in (info.simple, *info.methods)}
            row |= {"note": "Introuvable parmi les déclarations Java, C#, Python et TypeScript du dépôt ; `search_code` cherche le texte.",
                    "close_names": difflib.get_close_matches(name, sorted(names), n=5)}
        results.append(row)
    return {"results": results, "files_read": len(files), "limits": LIMITS}


def _short(key: str) -> str:
    owner, sep, name = key.partition("#")
    return owner.rpartition(".")[2] + sep + name


def callers_text(found: dict[str, Any]) -> str:
    """Le même résultat en lignes brèves, pour la matière d'une étape de mission."""
    out: list[str] = []
    for row in found["results"]:
        if not row["matches"]:
            close = f" Noms proches : {', '.join(row['close_names'])}." if row["close_names"] else ""
            out.append(f"### Appelants de « {row['asked']} »\n{row['note']}{close}")
        for m in row["matches"]:
            where = ", ".join(f"{d['path']}:{d['lines']}" + (f" {' '.join(d['annotations'])}" if d.get("annotations") else "") for d in m["declared"])
            lines = [f"### Appelants de `{m['symbol']}` ({where})"]
            for c in m["callers"]["shown"]:
                through = f", par `{_short(c['through'])}`" if c.get("through") else ""
                lines.append(f"- {c['path']}:{c['line']} dans `{_short(c['caller'])}`{through}\n{c['code']}")
            if (more := m["callers"]["total"] - len(m["callers"]["shown"])) > 0:
                lines.append(f"(et {more} autres)")
            if m["callers"].get("in_tests"):
                lines.append(f"({m['callers']['in_tests']} appel(s) dans les tests, non montrés)")
            for title, rows in (("Appelants possibles, à vérifier", m.get("possible_callers", {}).get("shown", [])), ("Nom cité ailleurs", m.get("mentions_elsewhere", []))):
                if rows:
                    lines.append(f"{title} :\n" + "\n".join(f"- {r['path']}:{r['line']} {r['code']}" for r in rows[: 8 if len(row["matches"]) == 1 else 3]))
            if calls := m.get("calls", {}).get("shown"):
                lines.append("Ce que ce code appelle dans le dépôt : " + ", ".join(f"`{_short(c['target'])}` (l. {c['lines'][0]}{', ' + c['declared'] if c.get('declared') else ''})" for c in calls[:15]))
            if m.get("implementations"):
                lines.append("Implémentations : " + ", ".join(f"`{_short(i['symbol'])}` ({i['declared']})" for i in m["implementations"][:10]))
            out.append("\n".join([*lines, *m.get("notes", [])]))
        if row.get("other_matches"):
            out.append("Autres déclarations de ce nom, à préciser par `Type#methode` : " + ", ".join(row["other_matches"]))
    return "\n\n".join([*out, " ".join(found["limits"])])


__all__ = ["MAX_SYMBOLS", "callers_text", "find_callers"]
