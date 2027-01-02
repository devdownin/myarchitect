"""Flux entre services : une route ou un traitement publie un événement, un autre service y réagit et publie à son tour.

Chaque pas se lit dans le code : la méthode qui traite l'événement, les appels qui en partent (graphe d'appels), les commandes et
événements internes (MediatR, Spring) et la ligne qui publie. Un événement dont le déclencheur n'a pas été trouvé reste listé à part.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
import re
from typing import Any

from myarchitec.common.exclusions import iter_audit_files

from .call_graph import CallGraph, build_call_graph, innermost_spans
from .db_access import is_test_path
from .topology import NOT_DEPLOYED_ROLES

_OUT_RE, _IN_RE = re.compile(r"produc", re.I), re.compile(r"consum|listen|subscri", re.I)
_CREATED_RE = re.compile(r"\bnew\s+(?:\w+\.)*(\w+)\s*(<[^(){};]*>)?\s*[({]")
_HANDLED_RE = re.compile(r"\b(?:INotificationHandler|IRequestHandler|ICommandHandler|IDomainEventHandler|IStreamRequestHandler)\s*<\s*(?:\w+\.)*(\w+)")
_LISTENED_RE = re.compile(r"@(?:Transactional)?EventListener\b[^{;]*?\b\w+\s*\(\s*(?:final\s+)?(\w+)\s+\w+\s*\)")
_MAX_FILE, _DEPTH, _MAX_STEPS = 500_000, 9, 24


def _site(evidence: str) -> tuple[str, int]:
    path, _, line = evidence.rpartition(":")
    return (path, int(line)) if line.isdigit() else (evidence, 1)


class _Code:
    """Ce qu'une méthode publie, elle ou ce qu'elle appelle dans la même application."""

    def __init__(self, graph: CallGraph, published: Sequence[dict[str, Any]]) -> None:
        self.graph = graph
        self.calls: dict[str, list[tuple[int, str]]] = defaultdict(list)
        for target, edges in graph.reverse.items():
            for e in edges:
                if e.kind == "call":
                    self.calls[e.source].append((e.line, target))
        self.handlers: dict[str, list[str]] = defaultdict(list)
        self.lines: dict[str, list[str]] = {}
        self.bodies: dict[str, list[tuple[str, int]]] = defaultdict(list)  # toutes les surcharges d'une méthode
        for path, parsed in graph.files.items():
            text = parsed.src.decode("utf-8", "replace")
            self.lines[path] = text.splitlines()
            for span in parsed.spans:
                if span.kind == "method":
                    self.bodies[span.key] += [(path, n) for n in range(span.start, span.end + 1)]
            for pattern in (_HANDLED_RE, _LISTENED_RE):
                for m in pattern.finditer(text):
                    line = text.count("\n", 0, m.start() if pattern is _HANDLED_RE else m.end()) + 1
                    self.handlers[m[1]] += self._handling(path, line)
        self.published: dict[str, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
        self.topics = {m["topic"] for m in published}
        for m in published:
            path, line = _site(m["evidence"])
            for key in self.methods_at(path, line):
                self.published[key].append((line, m))

    def methods_at(self, path: str, line: int) -> list[str]:
        parsed = self.graph.files.get(path)
        return [s.key for s in innermost_spans([s for s in parsed.spans if s.kind == "method"], line)] if parsed else []

    def _handling(self, path: str, line: int) -> list[str]:
        """La méthode à cette ligne, ou toutes celles de la classe déclarée ici."""
        if found := self.methods_at(path, line):
            return found
        parsed = self.graph.files[path]
        types = [s for s in parsed.spans if s.kind == "type" and s.start <= line <= s.end]
        if not types:
            return []
        owner = min(types, key=lambda s: s.end - s.start).key
        return [s.key for s in parsed.spans if s.kind == "method" and s.key.partition("#")[0] == owner and re.match(r"Handle|Consume|on[A-Z]|execute|invoke", s.key.partition("#")[2], re.I)]

    def reaction(self, path: str, line: int) -> list[str]:
        """Les méthodes d'où part le traitement d'un message ou d'une entrée lu à cette ligne."""
        return self._handling(path, line) if path in self.graph.files else []

    def named(self, symbol: str) -> list[str]:
        """``OrdersApi.CreateOrderAsync`` : la méthode que la route désigne sans l'écrire à cet endroit."""
        owner, _, name = symbol.rpartition(".")
        return [f"{key}#{name}" for key in self.graph.by_simple.get(owner.rpartition(".")[2], []) if f"{key}#{name}" in self.graph.symbol_loc]

    def _next(self, key: str) -> list[tuple[int, str]]:
        found = list(self.calls.get(key, []))
        for line, target in list(found):  # un appel par une interface arrive dans ses réalisations
            owner, _, name = target.partition("#")
            found += [(line, f"{sub}#{name}") for sub in sorted(self.graph.subtypes.get(owner, ())) if f"{sub}#{name}" in self.graph.symbol_loc]
        for path, n in self.bodies.get(key, []):
            line = self.lines[path][n - 1] if n <= len(self.lines[path]) else ""
            for m in _CREATED_RE.finditer(line):
                # Le constructeur peut lever un événement interne, comme le font les agrégats.
                found += [(n, f"{k}#<init>") for k in self.graph.by_simple.get(m[1], []) if f"{k}#<init>" in self.graph.symbol_loc]
                for name in dict.fromkeys([m[1], *re.findall(r"\w+", m[2] or "")]):
                    if name not in self.topics:
                        found += [(n, h) for h in self.handlers.get(name, [])]
        return sorted(dict.fromkeys(found))

    def outputs(self, starts: Sequence[str]) -> list[dict[str, Any]]:
        """Les événements publiés, dans l'ordre où le code y arrive."""
        out: list[dict[str, Any]] = []
        seen: set[str] = set()

        def walk(key: str, depth: int) -> None:
            if key in seen or depth > _DEPTH:
                return
            seen.add(key)
            here = [(line, 0, "", m) for line, m in self.published.get(key, [])]
            for line, _n, target, m in sorted([*here, *((line, 1, t, None) for line, t in self._next(key))], key=lambda x: x[:3]):
                if m is None:
                    walk(target, depth + 1)
                elif m["topic"] not in {o["topic"] for o in out}:
                    out.append(m)

        for key in starts:
            walk(key, 0)
        return out


def event_flows(root: Path, messages: Sequence[dict[str, Any]], entries: Sequence[dict[str, Any]], applications: Sequence[dict[str, Any]],
                extra_excludes: Sequence[str] = ()) -> dict[str, Any]:
    """``messages`` : ``topic``, ``kind``, ``service``, ``evidence``. ``entries`` : ``label``, ``symbol``, ``evidence`` d'une route ou d'un traitement de fond."""
    folders = sorted(((str(a.get("path") or "."), str(a["name"])) for a in applications if a.get("role") not in NOT_DEPLOYED_ROLES), key=lambda x: -len(x[0]))

    def service(path: str) -> str:
        return next((name for folder, name in folders if folder == "." or path.startswith(folder + "/")), "")

    placed = [{**m, "service": m.get("service") or service(_site(m["evidence"])[0])} for m in messages]
    out = [m for m in placed if _OUT_RE.search(m["kind"]) and m["service"]]
    into: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for m in placed:
        if _IN_RE.search(m["kind"]) and "group" not in m["kind"] and m["service"]:
            into[m["topic"]].append(m)
    if not any(r["service"] != m["service"] for m in out for r in into.get(m["topic"], [])):
        return {"flows": [], "untraced": []}

    code = _Code(build_call_graph(
        (f.relative_to(root).as_posix(), f.read_bytes()) for f in iter_audit_files(root, extra_excludes=extra_excludes)
        if f.suffix.lower() in (".java", ".cs") and f.stat().st_size <= _MAX_FILE and not is_test_path(f.relative_to(root).as_posix())), out)
    reactions: dict[tuple[str, str], list[dict[str, Any]]] = {}

    def react(m: dict[str, Any]) -> list[dict[str, Any]]:
        key = (m["evidence"], m["topic"])
        if key not in reactions:
            # Une réaction reste dans son service : un code partagé qui publie pour un autre n'est pas suivi.
            reactions[key] = [o for o in code.outputs(code.reaction(*_site(m["evidence"]))) if o["service"] == m["service"]]
        return reactions[key]

    flows: list[dict[str, Any]] = []
    for entry in entries:
        path, line = _site(entry["evidence"])
        origin = service(path)
        first = [o for o in code.outputs(code.named(str(entry.get("symbol") or "")) or code.reaction(path, line)) if o["service"] == origin] if origin else []
        steps: list[dict[str, Any]] = []
        queue, seen = list(first), {m["topic"] for m in first}
        while queue and len(steps) < _MAX_STEPS:
            m = queue.pop(0)
            for r in into.get(m["topic"], []):
                follow = react(r)
                steps.append({"from": m["service"], "to": r["service"], "event": m["topic"], "sent": m["evidence"], "received": r["evidence"],
                              "then": [o["topic"] for o in follow]})
                queue += [o for o in follow if o["topic"] not in seen]
                seen |= {o["topic"] for o in follow}
        services = list(dict.fromkeys([origin, *(s["to"] for s in steps)]))
        if len(services) > 1:
            flows.append({"title": entry["label"], "service": origin, "evidence": entry["evidence"], "kind": entry.get("kind") or "route", "services": services, "steps": steps,
                          "mermaid": _sequence(entry["label"], origin, services, steps, entry.get("kind") == "job")})
    flows.sort(key=lambda f: (-len(f["services"]), -len(f["steps"]), f["title"]))
    kept: list[dict[str, Any]] = []
    for f in flows:  # deux routes qui déclenchent la même suite : un schéma, l'autre route est citée
        events = {s["event"] for s in f["steps"]}
        same = next((k for k in kept if events <= {s["event"] for s in k["steps"]}), None)
        if same:
            same.setdefault("also", []).append(f["title"])
        else:
            kept.append(f)
    told = {s["event"] for f in kept for s in f["steps"]}
    untraced = [{"event": m["topic"], "from": m["service"], "to": sorted({r["service"] for r in into[m["topic"]]}), "evidence": m["evidence"]}
                for m in out if into.get(m["topic"]) and m["topic"] not in told and any(r["service"] != m["service"] for r in into[m["topic"]])]
    return {"flows": kept, "untraced": sorted({u["event"]: u for u in untraced}.values(), key=lambda u: u["event"])}


def surface_flows(root: Path, surfaces: dict[str, Any], applications: Sequence[dict[str, Any]], extra_excludes: Sequence[str] = ()) -> dict[str, Any]:
    """``event_flows`` à partir des surfaces lues dans le dépôt : mêmes départs et mêmes messages pour chaque document."""
    def at(x: dict[str, Any]) -> str:
        return f"{x['path']}:{x.get('start_line') or x.get('line') or 1}"

    def read(key: str) -> list[dict[str, Any]]:
        return [x for x in surfaces.get(key) or [] if x.get("path") and not is_test_path(x["path"])]

    messages = [{"topic": str(d.get("topic") or d.get("event")), "kind": m["kind"], "service": m.get("service") or "", "evidence": at(m)}
                for m in read("messaging_and_events") if (d := m.get("details") or {}).get("topic") or d.get("event")]
    entries: list[dict[str, Any]] = []
    for e in read("endpoints"):
        d, symbol = e.get("details") or {}, str(e.get("symbol") or "")
        method = str(d.get("method") or "").upper()
        if d.get("route") and method not in ("", "GET", "HEAD"):
            route = "/" + str(d["route"]).replace("[action]", symbol.rpartition(".")[2].removesuffix("Async")).lstrip("/")
            entries.append({"label": f"{method} {route}", "symbol": symbol, "evidence": at(e)})
    entries += [{"label": f"Traitement {j['symbol']}", "evidence": at(j), "kind": "job"} for j in read("scheduled_and_async_jobs") if j.get("symbol")]
    return event_flows(root, messages, entries, applications, extra_excludes)


def _sequence(label: str, origin: str, services: Sequence[str], steps: Sequence[dict[str, Any]], job: bool) -> str:
    ident = {s: f"S{n}" for n, s in enumerate(services)}
    lines = ["sequenceDiagram", *([] if job else ['    participant Client as "Client"']), *(f'    participant {ident[s]} as "{s}"' for s in services),
             f"    Note over {ident[origin]}: {label}" if job else f"    Client->>{ident[origin]}: {label}"]
    lines += [f"    {ident[s['from']]}-){ident[s['to']]}: {short_event(s['event'])}" for s in steps if s["from"] in ident]
    return "\n".join(lines).replace(";", ",")


def short_event(name: str) -> str:
    return re.sub(r"(?:Integration)?Event$", "", name) or name


__all__ = ["event_flows", "short_event", "surface_flows"]
