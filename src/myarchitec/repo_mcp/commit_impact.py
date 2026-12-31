"""Impact d'un commit sur chaque composant d'un dépôt Git (Java & C#), en lecture seule.

Le commit est comparé à sa base (premier parent par défaut). Chaque ligne modifiée est rattachée au
symbole qui la contient, dans la version d'après **et** dans celle d'avant (une méthode supprimée
n'existe que dans la seconde). Les dépendants sont cherchés dans le graphe d'appels du commit
(``call_graph``), puis regroupés par composant, tel que ``discover_topology`` les découvre : un
monorepo à plusieurs niveaux et ses ``catalog-info.yaml`` compris.

Le verdict d'un composant n'affirme jamais l'absence d'impact. Il dit ce qui a été **trouvé** :

- ``modified`` : le commit touche ses fichiers ;
- ``impacted`` : un de ses symboles dépend, par un appel ou une référence résolus, d'un symbole
  modifié ;
- ``possibly_impacted`` : rien de résolu, mais un appel qu'on n'a pas su résoudre porte le nom
  d'une méthode modifiée ou impactée ;
- ``no_dependency_found`` : rien de tout cela **dans ce qui a été résolu** ; le nombre d'appels non
  résolus du composant accompagne ce verdict pour le rappeler.

Ce que ce graphe ne suit pas, et que la réponse rappelle : les flux Kafka et HTTP entre composants
(``kafka_flow_graph`` les décrit), la configuration, la réflexion et l'injection par nom.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path
import re
import subprocess
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.models import SourceKind
from myarchitec.common.workspace import IsolatedWorkspace, resolve_source

from .call_graph import (
    CONSTRUCTOR,
    LANGUAGE_BY_SUFFIX,
    CallGraph,
    CallSite,
    Span,
    build_call_graph,
    innermost_spans,
    parse_declarations,
)
from .catalog_info import IdentityResolver
from .topology import _discover_monorepo_subapps

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
TEST_PATH_RE = re.compile(r"(^|/)(src/test|tests?|[^/]*\.Tests?)(/|$)|(Tests?|IT)\.(java|cs)$", re.I)
NOT_FOLLOWED = [
    "flux Kafka et HTTP entre composants : voir kafka_flow_graph",
    "configuration (YAML, properties), SQL et scripts : fichiers modifiés listés, impact non suivi",
    "réflexion, injection par nom, AOP, méthodes générées hors Lombok",
    "surcharges d'une méthode confondues par nom (sur-déclaration d'impact)",
    "impacts possibles non propagés au-delà d'un niveau",
]


@dataclass
class FileChange:
    path: str
    old_path: str | None
    status: str  # added | modified | deleted | renamed | binary
    new_lines: set[int] = field(default_factory=set)
    old_lines: set[int] = field(default_factory=set)
    # Première ligne nouvelle, nombre de lignes nouvelles, lignes retirées. Sans ligne nouvelle, le retrait suit cette première ligne.
    hunks: list[tuple[int, int, list[str]]] = field(default_factory=list)


def _git(root: Path, args: list[str], timeout: int = 120) -> subprocess.CompletedProcess[str]:
    # stdin fermé : un serveur MCP en stdio lit le protocole sur le sien.
    return subprocess.run(
        ["git", "-c", "core.quotepath=off", *args], cwd=root, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout, check=False, input="",
    )


def _rev(root: Path, ref: str) -> str | None:
    proc = _git(root, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else None


def _unquote(path: str) -> str:
    path = path.strip()
    if len(path) >= 2 and path[0] == path[-1] == '"':
        path = path[1:-1].encode("utf-8").decode("unicode_escape").encode("latin-1").decode("utf-8", "replace")
    return path


def parse_unified_diff(text: str) -> list[FileChange]:
    """Fichiers et lignes touchés d'un ``git diff --unified=0``, des deux côtés."""
    changes: list[FileChange] = []
    current: FileChange | None = None
    left = 0
    # Pas `splitlines` : il coupe aussi sur des caractères qu'une ligne de code peut contenir, et fausserait le compte.
    for line in text.split("\n"):
        if left and current is not None and line[:1] in ("+", "-", " "):
            # Le corps d'un bloc : un commentaire SQL retiré (`-- x`) s'y écrit `--- x`, comme un en-tête.
            left -= 2 if line[0] == " " else 1
            if line[0] == "-":
                current.hunks[-1][2].append(line[1:].rstrip("\r"))
            continue
        line = line.rstrip("\r")
        if line.startswith("diff --git "):
            left = 0
            header = line[len("diff --git "):]
            a, _, b = header.rpartition(" b/")
            current = FileChange(path=_unquote(b), old_path=_unquote(a).removeprefix("a/"), status="modified")
            changes.append(current)
        elif current is None:
            continue
        elif line.startswith("new file mode"):
            current.status, current.old_path = "added", None
        elif line.startswith("deleted file mode"):
            current.status = "deleted"
        elif line.startswith("rename from "):
            current.status, current.old_path = "renamed", line[len("rename from "):]
        elif line.startswith("rename to "):
            current.path = line[len("rename to "):]
        elif line.startswith("Binary files "):
            current.status = "binary"
        elif line.startswith("--- ") and line[4:] != "/dev/null":
            current.old_path = _unquote(line[4:]).removeprefix("a/")
        elif line.startswith("+++ ") and line[4:] != "/dev/null":
            current.path = _unquote(line[4:]).removeprefix("b/")
        elif line.startswith("@@"):
            m = HUNK_RE.match(line)
            if not m:
                continue
            old_start, old_count = int(m.group(1)), int(m.group(2) or 1)
            new_start, new_count = int(m.group(3)), int(m.group(4) or 1)
            current.old_lines.update(range(old_start, old_start + old_count))
            current.new_lines.update(range(new_start, new_start + new_count))
            current.hunks.append((new_start, new_count, []))
            left = old_count + new_count
    for c in changes:
        if c.status == "deleted":
            c.path = c.old_path or c.path
    return changes


def _language(path: str) -> str | None:
    return LANGUAGE_BY_SUFFIX.get(Path(path).suffix.lower())


def _is_test(path: str) -> bool:
    return bool(TEST_PATH_RE.search(path))


class _Components:
    """Rattache un chemin au composant le plus profond qui le contient."""

    def __init__(self, root: Path, extra_excludes: tuple[str, ...]) -> None:
        apps = _discover_monorepo_subapps(root, extra_excludes=extra_excludes)
        if not apps:
            apps = [{"name": root.name, "path": ".", "role": "application",
                     "identity": IdentityResolver(root).identity_of(root)}]
        self.apps = [
            {"name": a["name"], "path": a["path"], "role": a.get("role"), "identity": a.get("identity")}
            for a in apps
        ]
        self._ordered = sorted(self.apps, key=lambda a: -len(a["path"]) if a["path"] != "." else 0)

    def of(self, path: str) -> str | None:
        for app in self._ordered:
            prefix = app["path"]
            if prefix == "." or path == prefix or path.startswith(prefix.rstrip("/") + "/"):
                return app["path"]
        return None


def _old_spans(root: Path, base: str, change: FileChange) -> list[Span]:
    if not change.old_path or change.status == "added":
        return []
    # « ./ » : relatif au dossier analysé, qui peut être un sous-dossier du dépôt (diff en --relative).
    proc = _git(root, ["show", f"{base}:./{change.old_path}"])
    if proc.returncode != 0:
        return []
    lang = _language(change.old_path)
    if lang is None:
        return []
    return parse_declarations(change.old_path, proc.stdout.encode("utf-8"), lang).spans


def _changed_entry(span: Span, path: str, side: str, old_keys: set[str], graph: CallGraph,
                   components: _Components) -> dict[str, Any]:
    if span.key not in graph.symbol_loc:
        state = "deleted"
    elif side == "old" or span.key in old_keys:
        state = "modified"
    else:
        state = "added"
    return {"symbol": span.key, "kind": span.kind, "file": path, "lines": [span.start, span.end],
            "state": state, "component": components.of(path)}


def analyze_commit_impact(
    source_path: str | Path,
    commit: str = "HEAD",
    base: str | None = None,
    max_depth: int = 3,
    max_items: int = 200,
    extra_excludes: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    """Symboles modifiés par un commit, leurs dépendants et le verdict de chaque composant."""
    extra_excludes = tuple(extra_excludes)
    max_depth = max(1, min(int(max_depth), 10))
    max_items = max(1, min(int(max_items), 2000))
    # Le genre de source d'abord : un dossier sans Git refusé pour ce qu'il est, pas pour un commit introuvable.
    kind = resolve_source(source_path, extra_excludes=extra_excludes).kind
    descriptor = resolve_source(source_path, ref=commit, extra_excludes=extra_excludes) if kind == SourceKind.GIT_LOCAL else None
    if descriptor is None or not descriptor.resolved_root:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            "commit_impact compare deux commits : il lui faut un dépôt Git local (cloner d'abord un dépôt distant).",
            {"source_kind": str(kind)},
        )
    # Le dossier analysé ; git y trouve son dépôt, et --relative y ramène les chemins du diff.
    git_root = Path(descriptor.resolved_root)
    sha = descriptor.commit or ""
    parents = _git(git_root, ["rev-list", "--parents", "-n", "1", sha]).stdout.split()[1:]
    if base is not None:
        base_sha = _rev(git_root, base)
        if base_sha is None:
            raise AuditError(ErrorCode.COMMIT_NOT_FOUND, f"Base '{base}' introuvable.", {"base": base})
        base_rule = "fournie"
        # Une PR se compare au point de départ de sa branche : sinon, ce que la base a gagné depuis passerait pour retiré.
        common = _git(git_root, ["merge-base", base_sha, sha]).stdout.strip()
        if common and common != base_sha:
            base_sha, base_rule = common, "ancêtre commun avec la base fournie"
        elif not common:
            base_rule = "fournie, sans ancêtre commun dans cet historique"
    elif parents:
        base_sha, base_rule = parents[0], "premier parent"
    else:
        empty = _git(git_root, ["hash-object", "-t", "tree", "--stdin"])
        base_sha, base_rule = empty.stdout.strip(), "commit racine : arbre vide"

    # --relative : les chemins du sous-dossier analysé, relatifs à lui, comme ceux du graphe du commit.
    diff = _git(git_root, ["diff", "--relative", "--no-color", "--no-ext-diff", "--unified=0", "-M", base_sha, sha],
                timeout=300)
    if diff.returncode != 0:
        raise AuditError(ErrorCode.INTERNAL_ERROR, "git diff a échoué.", {"stderr": diff.stderr.strip()[:500]})
    changes = parse_unified_diff(diff.stdout)

    with IsolatedWorkspace(descriptor, extra_excludes=extra_excludes) as work:
        work = Path(work)
        components = _Components(work, extra_excludes)
        indexed = {
            p.relative_to(work).as_posix(): p
            for p in iter_audit_files(work, extra_excludes=extra_excludes)
            if _language(p.name) is not None
        }
        # Symboles modifiés : côté après (graphe du commit) et côté avant (blob de la base).
        changed: dict[str, dict[str, Any]] = {}
        changed_files: list[dict[str, Any]] = []
        file_level: list[dict[str, Any]] = []
        new_spans_by_file: dict[str, list[Span]] = {}
        for path in sorted({c.path for c in changes if c.status != "deleted" and c.path in indexed}):
            lang = _language(path)
            new_spans_by_file[path] = parse_declarations(path, indexed[path].read_bytes(), lang).spans  # type: ignore[arg-type]

        deleted_type_names: set[str] = set()
        pending: list[tuple[FileChange, list[Span], list[Span]]] = []
        for change in changes:
            entry: dict[str, Any] = {"path": change.path, "status": change.status,
                                     "component": components.of(change.path)}
            if change.old_path and change.old_path != change.path:
                entry["old_path"] = change.old_path
            lang = _language(change.path)
            if change.status == "binary":
                entry.update(analyzed=False, reason="fichier binaire")
            elif lang is None:
                entry.update(analyzed=False, reason="langage non analysé (seuls Java et C# le sont)")
            elif change.status != "deleted" and change.path not in indexed:
                entry.update(analyzed=False, reason="exclu de l'audit (dossier de build, généré ou exclusion)")
            else:
                entry["analyzed"] = True
                old_spans = _old_spans(git_root, base_sha, change)
                pending.append((change, new_spans_by_file.get(change.path, []), old_spans))
                for s in old_spans:
                    if s.kind == "type":
                        deleted_type_names.add(s.key.rsplit(".", 1)[-1])
            changed_files.append(entry)

        graph = build_call_graph(
            ((rel, p.read_bytes()) for rel, p in indexed.items()),
            interest_type_names=deleted_type_names,
        )
        for change, new_spans, old_spans in pending:
            old_keys = {s.key for s in old_spans}
            for side, lines, spans, path in (("new", change.new_lines, new_spans, change.path),
                                             ("old", change.old_lines, old_spans, change.old_path or change.path)):
                for line in sorted(lines):
                    found = innermost_spans(spans, line)
                    if not found:
                        file_level.append({"file": path, "line": line, "side": side})
                    for span in found:
                        if span.key not in changed:
                            changed[span.key] = _changed_entry(span, path, side, old_keys, graph, components)


        deleted_type_names = {k["symbol"].rsplit(".", 1)[-1] for k in changed.values()
                              if k["state"] == "deleted" and k["kind"] == "type"}
        impacted, depth_limit_reached = _propagate(graph, changed, max_depth)
        possible = _possible_impacts(graph, changed, impacted, deleted_type_names)

        return _report(
            descriptor=descriptor, sha=sha, base_sha=base_sha, base_rule=base_rule,
            merge_commit=len(parents) > 1 and base is None, changes=changed_files, changed=changed,
            file_level=file_level, impacted=impacted, possible=possible, graph=graph,
            components=components, max_depth=max_depth, max_items=max_items,
            depth_limit_reached=depth_limit_reached, files_indexed=len(indexed),
        )


def _dispatch_targets(graph: CallGraph, key: str) -> list[str]:
    """Une méthode, et la même méthode sur ses supertypes : l'appel via l'interface l'atteint aussi."""
    targets = [key]
    owner, sep, name = key.partition("#")
    if sep and name != CONSTRUCTOR and owner in graph.types:
        for sup in graph.supertype_closure(owner):
            if name in graph.types[sup].methods:
                targets.append(f"{sup}#{name}")
    return targets


def _propagate(graph: CallGraph, changed: dict[str, dict[str, Any]], max_depth: int) -> tuple[dict[str, dict[str, Any]], bool]:
    impacted: dict[str, dict[str, Any]] = {}
    queue = deque((key, 0) for key in changed if key in graph.symbol_loc)
    limit_reached = False
    while queue:
        key, depth = queue.popleft()
        for target in _dispatch_targets(graph, key):
            for edge in graph.reverse.get(target, []):
                if edge.source in changed or edge.source in impacted:
                    continue
                if depth >= max_depth:
                    limit_reached = True
                    continue
                file, start, end, kind = graph.symbol_loc.get(edge.source, (edge.file, edge.line, edge.line, "type"))
                impacted[edge.source] = {
                    "symbol": edge.source, "kind": kind, "file": file, "lines": [start, end],
                    "depth": depth + 1, "via": target, "relation": edge.kind,
                    "site": f"{edge.file}:{edge.line}", "test": _is_test(file),
                }
                queue.append((edge.source, depth + 1))
    return impacted, limit_reached


def _possible_impacts(
    graph: CallGraph,
    changed: dict[str, dict[str, Any]],
    impacted: dict[str, dict[str, Any]],
    deleted_type_names: set[str],
) -> list[dict[str, Any]]:
    by_name: dict[str, set[str]] = defaultdict(set)
    for key in [*changed, *impacted]:
        owner, sep, name = key.partition("#")
        if sep and name != CONSTRUCTOR:
            by_name[name].add(key)
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, int, str]] = set()

    def _add(site: CallSite, matches: set[str]) -> None:
        if site.enclosing in changed or site.enclosing in impacted:
            return
        marker = (site.file, site.line, site.name)
        if marker in seen:
            return
        seen.add(marker)
        out.append({"symbol": site.enclosing, "file": site.file, "site": f"{site.file}:{site.line}",
                    "code": site.text, "name": site.name, "category": site.category,
                    "reason": site.reason, "matches": sorted(matches), "test": _is_test(site.file)})

    for name, keys in by_name.items():
        for site in graph.non_resolved_calls.get(name, []):
            if site.category != "external":
                _add(site, keys)
    for name in deleted_type_names:
        for site in graph.unknown_type_refs.get(name, []):
            _add(site, {k for k in changed if k.rsplit(".", 1)[-1] == name})
    return sorted(out, key=lambda p: (p["file"], p["site"]))


def _capped(items: list[Any], max_items: int) -> tuple[list[Any], int]:
    return items[:max_items], max(0, len(items) - max_items)


def _report(
    *, descriptor: Any, sha: str, base_sha: str, base_rule: str, merge_commit: bool,
    changes: list[dict[str, Any]], changed: dict[str, dict[str, Any]], file_level: list[dict[str, Any]],
    impacted: dict[str, dict[str, Any]], possible: list[dict[str, Any]], graph: CallGraph,
    components: _Components, max_depth: int, max_items: int, depth_limit_reached: bool, files_indexed: int,
) -> dict[str, Any]:
    per: dict[str | None, dict[str, Any]] = {
        a["path"]: {"component": a, "changed_files": [], "changed_symbols": [], "impacted": [], "possible": [],
                    "unresolved_calls": 0}
        for a in components.apps
    }
    outside = {"component": {"name": None, "path": None, "role": None,
                             "identity": {"status": "absent", "note": "fichiers hors de tout composant découvert"}},
               "changed_files": [], "changed_symbols": [], "impacted": [], "possible": [], "unresolved_calls": 0}

    def bucket(path: str | None) -> dict[str, Any]:
        comp = components.of(path) if path else None
        return per.get(comp, outside) if comp is not None else outside

    for c in changes:
        bucket(c["path"])["changed_files"].append(c["path"])
    for s in changed.values():
        bucket(s["file"])["changed_symbols"].append(s)
    for s in sorted(impacted.values(), key=lambda x: (x["depth"], x["symbol"])):
        bucket(s["file"])["impacted"].append(s)
    for p in possible:
        bucket(p["file"])["possible"].append(p)
    for sites in graph.non_resolved_calls.values():
        for site in sites:
            if site.category == "unresolved":
                bucket(site.file)["unresolved_calls"] += 1

    entries = list(per.values()) + ([outside] if any(outside[k] for k in ("changed_files", "impacted", "possible")) else [])
    result_components: list[dict[str, Any]] = []
    for e in entries:
        if e["changed_files"]:
            verdict = "modified"
        elif e["impacted"]:
            verdict = "impacted"
        elif e["possible"]:
            verdict = "possibly_impacted"
        else:
            verdict = "no_dependency_found"
        impacted_list, impacted_more = _capped(e["impacted"], max_items)
        possible_list, possible_more = _capped(e["possible"], max_items)
        item: dict[str, Any] = {
            **e["component"],
            "verdict": verdict,
            "changed_files": e["changed_files"],
            "changed_symbols": [s["symbol"] for s in e["changed_symbols"]],
            "impacted": impacted_list,
            "impacted_count": len(e["impacted"]),
            "impacted_tests": sum(1 for s in e["impacted"] if s["test"]),
            "possible": possible_list,
            "possible_count": len(e["possible"]),
            "unresolved_calls": e["unresolved_calls"],
        }
        if impacted_more or possible_more:
            item["truncated"] = {"impacted": impacted_more, "possible": possible_more}
        if verdict == "no_dependency_found":
            item["note"] = (
                f"aucune dépendance trouvée dans ce qui a été résolu ; {e['unresolved_calls']} appel(s) non "
                "résolu(s) dans ce composant, et les flux Kafka/HTTP ne sont pas suivis : pas une preuve d'absence"
            )
        result_components.append(item)

    reasons: list[str] = []
    not_analyzed = [c for c in changes if not c.get("analyzed")]
    if not_analyzed:
        reasons.append(f"{len(not_analyzed)} fichier(s) modifié(s) non analysé(s) : leur impact n'est pas suivi")
    if possible:
        reasons.append(f"{len(possible)} appel(s) non résolu(s) portent le nom d'une méthode modifiée ou impactée")
    if depth_limit_reached:
        reasons.append(f"profondeur maximale {max_depth} atteinte : des dépendants plus lointains existent")
    if file_level:
        reasons.append(f"{len(file_level)} ligne(s) hors de tout type (imports, package, using) : sans dépendants suivis")
    calls = dict(graph.calls)
    total = calls["total"] or 1
    top_reasons = sorted(graph.unresolved_by_reason.items(), key=lambda kv: -kv[1])[:10]
    changed_sorted = sorted(changed.values(), key=lambda s: (s["file"], s["lines"][0]))
    changed_list, changed_more = _capped(changed_sorted, max_items)
    return {
        "source": descriptor.model_dump(mode="json"),
        "commit": sha,
        "base": base_sha,
        "base_rule": base_rule,
        "merge_commit": merge_commit,
        "summary": {
            "changed_files": len(changes),
            "changed_symbols": len(changed),
            "impacted_symbols": len(impacted),
            "possible_impacts": len(possible),
            "components_modified": sum(1 for c in result_components if c["verdict"] == "modified"),
            "components_impacted": sum(1 for c in result_components if c["verdict"] == "impacted"),
            "components_possibly_impacted": sum(1 for c in result_components if c["verdict"] == "possibly_impacted"),
        },
        "changed_files": changes,
        "changed_symbols": changed_list,
        **({"changed_symbols_truncated": changed_more} if changed_more else {}),
        "components": result_components,
        "coverage": {
            "call_graph_complete": not reasons,
            "reasons": reasons,
            "files_indexed": files_indexed,
            "calls": calls,
            "resolved_ratio": round(calls["resolved"] / total, 3),
            "unresolved_by_reason": dict(top_reasons),
            "max_depth": max_depth,
            "depth_limit_reached": depth_limit_reached,
            "not_followed": NOT_FOLLOWED,
        },
    }
