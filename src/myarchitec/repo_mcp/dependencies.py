"""Analyse des dépendances internes et détection de cycles (algorithme de Tarjan)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from contextlib import nullcontext
from pathlib import Path
import re
from typing import Any, Literal
import xml.etree.ElementTree as ET

from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.models import SourceKind
from myarchitec.common.workspace import IsolatedWorkspace, resolve_source

JAVA_PACKAGE_RE = re.compile(r"^\s*package\s+([A-Za-z0-9_.]+)\s*;", re.M)
JAVA_IMPORT_RE = re.compile(r"^\s*import\s+(?:static\s+)?([A-Za-z0-9_.*]+)\s*;", re.M)
CS_NAMESPACE_RE = re.compile(r"^\s*namespace\s+([A-Za-z0-9_.]+)\s*(?:\{|;)", re.M)
CS_USING_RE = re.compile(r"^\s*(?:global\s+)?using\s+(?:static\s+)?([A-Za-z0-9_.]+)\s*;", re.M)


def find_cycles_tarjan(
    nodes: Sequence[str],
    edges: Sequence[tuple[str, str]],
) -> list[list[str]]:
    """Retourne les composantes fortement connexes de taille > 1 (cycles) triées."""
    adj: dict[str, list[str]] = defaultdict(list)
    node_set = set(nodes)
    for src, dst in edges:
        node_set.add(src)
        node_set.add(dst)
        if src != dst and dst not in adj[src]:
            adj[src].append(dst)

    for key in adj:
        adj[key].sort()

    index = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    def strongconnect(node: str) -> None:
        nonlocal index
        indices[node] = index
        lowlink[node] = index
        index += 1
        stack.append(node)
        on_stack.add(node)

        for neighbor in adj.get(node, []):
            if neighbor not in indices:
                strongconnect(neighbor)
                lowlink[node] = min(lowlink[node], lowlink[neighbor])
            elif neighbor in on_stack:
                lowlink[node] = min(lowlink[node], indices[neighbor])

        if lowlink[node] == indices[node]:
            component: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                component.append(w)
                if w == node:
                    break
            if len(component) > 1:
                sccs.append(sorted(component))

    for node in sorted(node_set):
        if node not in indices:
            strongconnect(node)

    sccs.sort(key=lambda comp: comp[0])
    return sccs


def _compute_metrics(
    nodes: Sequence[str],
    edges: Sequence[tuple[str, str]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    in_deg: dict[str, int] = {n: 0 for n in nodes}
    out_deg: dict[str, int] = {n: 0 for n in nodes}
    for src, dst in edges:
        if src == dst:
            continue
        out_deg[src] = out_deg.get(src, 0) + 1
        in_deg[dst] = in_deg.get(dst, 0) + 1

    metrics: list[dict[str, Any]] = []
    for node in sorted(set(nodes)):
        ca = in_deg.get(node, 0)
        ce = out_deg.get(node, 0)
        total = ca + ce
        instability = round(ce / total, 3) if total > 0 else 0.0
        metrics.append(
            {
                "node": node,
                "fan_in": ca,
                "fan_out": ce,
                "instability": instability,
            }
        )

    hubs = sorted(
        metrics,
        key=lambda m: (-(m["fan_in"] + m["fan_out"]), m["node"]),
    )[:10]
    return metrics, hubs


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _extract_module_graph(root: Path, files: list[Path]) -> dict[str, Any]:
    nodes: set[str] = set()
    edge_records: set[tuple[str, str, str]] = set()
    written_in: dict[tuple[str, str], Path] = {}

    # Maven pom.xml
    poms: list[tuple[Path, str, str | None]] = []
    for path in files:
        if path.name.lower() == "pom.xml":
            try:
                xml_root = ET.fromstring(path.read_text(encoding="utf-8", errors="replace"))
            except ET.ParseError:
                continue
            artifact_id = None
            for child in xml_root:
                if _local_tag(child.tag) == "artifactId" and child.text:
                    artifact_id = child.text.strip()
                    break
            name = artifact_id or path.parent.name
            nodes.add(name)
            poms.append((path, name, xml_root.attrib.get("version")))

    maven_artifacts = {name for _, name, _ in poms}
    for pom_path, mod_name, _ in poms:
        try:
            xml_root = ET.fromstring(pom_path.read_text(encoding="utf-8", errors="replace"))
        except ET.ParseError:
            continue
        for child in xml_root:
            if _local_tag(child.tag) != "dependencies":
                continue
            for dep in child:
                if _local_tag(dep.tag) != "dependency":
                    continue
                dep_art = None
                for sub in dep:
                    if _local_tag(sub.tag) == "artifactId" and sub.text:
                        dep_art = sub.text.strip()
                        break
                if dep_art and dep_art in maven_artifacts and dep_art != mod_name:
                    edge_records.add((mod_name, dep_art, "maven_dependency"))
                    written_in.setdefault((mod_name, dep_art), pom_path)

    # Gradle build.gradle*
    gradle_modules: dict[Path, str] = {}
    for path in files:
        if path.name.lower() in ("build.gradle", "build.gradle.kts"):
            mod_name = path.parent.relative_to(root).as_posix()
            if mod_name == ".":
                mod_name = root.name
            nodes.add(mod_name)
            gradle_modules[path] = mod_name

    for gpath, mod_name in gradle_modules.items():
        text = gpath.read_text(encoding="utf-8", errors="replace")
        for match in re.finditer(r"""project\(\s*["']:?([^"']+)["']\s*\)""", text):
            target = match.group(1).replace(":", "/")
            if target and target != mod_name:
                nodes.add(target)
                edge_records.add((mod_name, target, "gradle_project"))
                written_in.setdefault((mod_name, target), gpath)

    # .NET .csproj / .fsproj
    csproj_by_rel: dict[str, str] = {}
    for path in files:
        if path.suffix.lower() in (".csproj", ".fsproj"):
            rel_posix = path.relative_to(root).as_posix()
            csproj_by_rel[rel_posix] = path.stem
            nodes.add(path.stem)

    for path in files:
        if path.suffix.lower() not in (".csproj", ".fsproj"):
            continue
        src_name = path.stem
        try:
            xml_root = ET.fromstring(path.read_text(encoding="utf-8", errors="replace"))
        except ET.ParseError:
            continue
        for elem in xml_root.iter():
            if _local_tag(elem.tag) == "ProjectReference":
                inc = elem.attrib.get("Include")
                if not inc:
                    continue
                norm = inc.replace("\\", "/")
                joined = (path.parent / norm).resolve()
                try:
                    target_rel = joined.relative_to(root.resolve()).as_posix()
                    target_name = csproj_by_rel.get(target_rel) or Path(norm).stem
                except ValueError:
                    target_name = Path(norm).stem
                nodes.add(target_name)
                if target_name != src_name:
                    edge_records.add((src_name, target_name, "dotnet_project_reference"))
                    written_in.setdefault((src_name, target_name), path)

    sorted_nodes = sorted(nodes)
    sorted_edges = sorted(edge_records)
    raw_pairs = [(s, d) for s, d, _ in sorted_edges]
    cycles = find_cycles_tarjan(sorted_nodes, raw_pairs)
    metrics, hubs = _compute_metrics(sorted_nodes, raw_pairs)

    mermaid_lines = ["graph LR"]
    for n in sorted_nodes:
        safe = re.sub(r"[^A-Za-z0-9_]", "_", n)
        mermaid_lines.append(f'    {safe}["{n}"]')
    for src, dst, _ in sorted_edges:
        s_id = re.sub(r"[^A-Za-z0-9_]", "_", src)
        d_id = re.sub(r"[^A-Za-z0-9_]", "_", dst)
        mermaid_lines.append(f"    {s_id} --> {d_id}")

    return {
        "nodes": sorted_nodes,
        "edges": [{"from": s, "to": d, "kind": k} for s, d, k in sorted_edges],
        "cycle_evidence": _cycle_evidence(root, cycles, {e: (p, e[1].rsplit("/", 1)[-1]) for e, p in written_in.items()}),
        "cycles": cycles,
        "metrics": metrics,
        "top_hubs": hubs,
        "mermaid": "\n".join(mermaid_lines),
    }


def _cycle_evidence(root: Path, cycles: Sequence[Sequence[str]], sites: dict[tuple[str, str], tuple[Path, str]]) -> list[dict[str, Any]]:
    """Une ligne de fichier par dépendance qui participe à un cycle ; ``sites`` : arête -> (fichier, texte à y trouver)."""
    out = []
    for cycle in cycles:
        for edge in sorted(e for e in sites if set(e) <= set(cycle)):
            path, needle = sites[edge]
            rel = path.resolve().relative_to(root.resolve()).as_posix()
            for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if needle in line and not re.match(r"\s*(?:package|namespace)\b", line):
                    out.append({"path": rel, "line": n, "excerpt": line.strip(), "from": edge[0], "to": edge[1]})
                    break
    return out


def _extract_package_graph(root: Path, files: list[Path]) -> dict[str, Any]:
    java_pkgs: dict[Path, tuple[str, list[str]]] = {}
    cs_ns: dict[Path, tuple[str, list[str]]] = {}

    for path in files:
        suffix = path.suffix.lower()
        if suffix == ".java":
            text = path.read_text(encoding="utf-8", errors="replace")
            pkg_m = JAVA_PACKAGE_RE.search(text)
            if not pkg_m:
                continue
            pkg = pkg_m.group(1)
            imports = JAVA_IMPORT_RE.findall(text)
            java_pkgs[path] = (pkg, imports)
        elif suffix == ".cs":
            text = path.read_text(encoding="utf-8", errors="replace")
            ns_m = CS_NAMESPACE_RE.search(text)
            if not ns_m:
                continue
            ns = ns_m.group(1)
            usings = CS_USING_RE.findall(text)
            cs_ns[path] = (ns, usings)

    internal_java_pkgs = {pkg for pkg, _ in java_pkgs.values()}
    internal_cs_ns = {ns for ns, _ in cs_ns.values()}

    nodes = sorted(internal_java_pkgs | internal_cs_ns)
    edge_pairs: set[tuple[str, str]] = set()
    sites: dict[tuple[str, str], tuple[Path, str]] = {}

    for path, (pkg, imports) in java_pkgs.items():
        for imp in imports:
            if imp.endswith(".*"):
                target_pkg = imp[:-2]
            else:
                target_pkg = imp.rsplit(".", 1)[0] if "." in imp else imp
            if target_pkg in internal_java_pkgs and target_pkg != pkg:
                edge_pairs.add((pkg, target_pkg))
                sites.setdefault((pkg, target_pkg), (path, imp))

    for path, (ns, usings) in cs_ns.items():
        for use in usings:
            if use in internal_cs_ns and use != ns:
                edge_pairs.add((ns, use))
                sites.setdefault((ns, use), (path, use))

    sorted_edges = sorted(edge_pairs)
    cycles = find_cycles_tarjan(nodes, sorted_edges)
    metrics, hubs = _compute_metrics(nodes, sorted_edges)

    return {
        "nodes": nodes,
        "edges": [{"from": s, "to": d} for s, d in sorted_edges],
        "cycle_evidence": _cycle_evidence(root, cycles, sites),
        "cycles": cycles,
        "metrics": metrics,
        "top_hubs": hubs,
    }


def extract_dependency_graph(
    source_path: str | Path,
    ref: str | None = None,
    granularity: Literal["module", "package", "both"] = "both",
    extra_excludes: Sequence[str] = (),
) -> dict[str, Any]:
    """Construit les graphes de dépendances (modules et/ou packages) et détecte les cycles."""
    descriptor = resolve_source(source_path, ref=ref, extra_excludes=extra_excludes)
    use_isolated = descriptor.kind == SourceKind.GIT_REMOTE or (
        ref is not None and descriptor.kind == SourceKind.GIT_LOCAL
    )
    ctx = (
        IsolatedWorkspace(descriptor, extra_excludes=extra_excludes)
        if use_isolated
        else nullcontext(Path(descriptor.resolved_root))
    )

    with ctx as root:
        root_path = Path(root)
        files = list(iter_audit_files(root_path, extra_excludes=extra_excludes))
        result: dict[str, Any] = {
            "source": descriptor.model_dump(mode="json"),
            "granularity": granularity,
        }
        if granularity in ("module", "both"):
            result["module_graph"] = _extract_module_graph(root_path, files)
        if granularity in ("package", "both"):
            result["package_graph"] = _extract_package_graph(root_path, files)
        return result
