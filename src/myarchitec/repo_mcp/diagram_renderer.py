"""Contenu des schémas d'architecture, de dépendances et de flux Kafka ; le dessin est dans ``daa.figures``."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

LINES = "arrow=Lien lu dans le dépôt|soft=Lien supposé"
MAX_PACKAGES = 28


def render_context_diagram(
    project_name: str,
    datastores: Sequence[dict[str, Any]],
    brokers: Sequence[dict[str, Any]],
    has_external_http: bool,
    output_path: Path,
) -> Path:
    """Contexte : qui appelle le système, et ce dont il dépend."""
    from myarchitec.daa.figures import DiagramEdge, DiagramNode, render_diagram

    nodes = [DiagramNode("clients", "Clients de l'API", "à confirmer", "link", dashed=True), DiagramNode("system", project_name)]
    edges = [DiagramEdge("clients", "system", dashed=True)]
    for items, note, tone in ((datastores, "Stockage", "database"), (brokers, "Messages", "topic")):
        for item in items:
            nodes.append(DiagramNode(f"{tone}:{item['name']}", str(item["name"]), note, tone))
            edges.append(DiagramEdge("system", f"{tone}:{item['name']}"))
    if has_external_http:
        nodes.append(DiagramNode("http", "Services HTTP externes", "à confirmer", "link", dashed=True))
        edges.append(DiagramEdge("system", "http", dashed=True))
    return render_diagram(nodes, edges, output_path, legend=LINES).path


def render_containers_diagram(
    module_nodes: Sequence[str],
    module_edges: Sequence[dict[str, str]],
    module_cycles: Sequence[Sequence[str]],
    datastores: Sequence[dict[str, Any]],
    brokers: Sequence[dict[str, Any]],
    owners: dict[str, list[str]],
    output_path: Path,
) -> Path:
    """Modules, bases et brokers. ``owners`` donne les modules dont les fichiers citent chaque base ou broker.

    Une base qu'aucun module ne cite reste sans lien et le dit : un lien supposé serait lu comme un fait.
    """
    from myarchitec.common.diagram_labels import shared_prefix
    from myarchitec.daa.figures import DiagramEdge, DiagramNode, render_diagram

    prefix = shared_prefix(module_nodes)
    looped = {n for c in module_cycles for n in c}
    nodes = [DiagramNode(n, n.removeprefix(prefix), "", "cycle" if n in looped else "app", full=n) for n in module_nodes]
    edges = [DiagramEdge(e["from"], e["to"], cycle=_in_cycle(e, module_cycles)) for e in module_edges]
    for items, note, tone in ((datastores, "Stockage", "database"), (brokers, "Messages", "topic")):
        for item in items:
            name = str(item["name"])
            users = owners.get(name, [])
            nodes.append(DiagramNode(f"{tone}:{name}", name, note if users else f"{note} · module non identifié", tone))
            edges += [DiagramEdge(u, f"{tone}:{name}") for u in users]
    legend = ("arrow=Cité dans les fichiers du module" if edges else "") + (f"|=Préfixe commun retiré : {prefix}" if prefix else "")
    return render_diagram(nodes, edges, output_path, legend=legend or "|").path


def _in_cycle(edge: dict[str, str], cycles: Sequence[Sequence[str]]) -> bool:
    return any(edge["from"] in c and edge["to"] in c for c in cycles)


def render_dependency_graph(
    nodes: Sequence[str],
    edges: Sequence[dict[str, str]],
    cycles: Sequence[Sequence[str]],
    metrics: Sequence[dict[str, Any]],
    output_path: Path,
) -> Path | None:
    """Dépendances internes en couches : ce qui dépend des autres à gauche, ce dont tout dépend à droite, cycles en rouge."""
    from myarchitec.common.diagram_labels import package_labels
    from myarchitec.daa.figures import DiagramEdge, DiagramNode, render_diagram

    if not nodes:
        return None
    looped = {n for c in cycles for n in c}
    weight = {m["node"]: int(m.get("fan_in", 0)) + int(m.get("fan_out", 0)) for m in metrics}
    # Un cycle est toujours dessiné, puis les paquets les plus liés ; ce qui manque est annoncé.
    shown = set(sorted(nodes, key=lambda n: (n not in looped, -weight.get(n, 0), n))[:MAX_PACKAGES])
    label = package_labels(list(nodes))
    drawn = [DiagramNode(n, label[n], "", "cycle" if n in looped else "component", full=n) for n in nodes if n in shown]
    links = [DiagramEdge(e["from"], e["to"], cycle=_in_cycle(e, cycles)) for e in edges
             if e["from"] in shown and e["to"] in shown and e["from"] != e["to"]]
    legend = ["arrow=Utilise" if links else "", "cycle-line=Ferme un cycle" if cycles else "=Aucun cycle détecté" if edges else ""]
    if len(nodes) > len(shown):
        legend.append(f"={len(shown)} paquets les plus liés sur {len(nodes)}")
    return render_diagram(drawn, links, output_path, legend="|".join(x for x in legend if x) or "|").path


def render_kafka_flow_figure(graph: dict[str, Any], output_path: Path) -> Path | None:
    """Producteurs, topics, consommateurs, de gauche à droite ; un service qui fait les deux figure des deux côtés.

    En PNG, trop de topics sont réunis par famille, puis limités ; la légende dit ce qui manque. Un SVG montre tout.
    """
    from myarchitec.daa.figures import DiagramEdge, DiagramNode, render_whole

    from .kafka_flow import database_label, topic_family, topic_role_label

    links = graph.get("edges", [])
    if not links:
        return None
    base = {s["name"]: database_label(s["database"]) if s.get("database", {}).get("detected") else "aucune base lue"
            for s in graph.get("services", [])}
    roles = {t["name"]: topic_role_label(t) for t in graph.get("topics", [])}
    topics = [t for t in dict.fromkeys([*roles, *(e["topic"] for e in links)]) if any(e["topic"] == t for e in links)]

    def draw(bucket_of: dict[str, str], shown: list[str], note: str) -> Path | None:
        members: dict[str, list[str]] = {}
        for t in topics:
            members.setdefault(bucket_of[t], []).append(t)
        nodes: dict[str, DiagramNode] = {}
        edges: list[DiagramEdge] = []
        for b in shown:
            names = members[b]
            nodes[f"t:{b}"] = DiagramNode(f"t:{b}", names[0] if len(names) == 1 else b, roles.get(names[0], "") if len(names) == 1 else f"{len(names)} topics", "topic")
        for e in links:
            b = bucket_of[e["topic"]]
            if b not in shown:
                continue
            reads = e["kind"] == "consumes"
            sid = f"{'c' if reads else 'p'}:{e['service']}"
            nodes[sid] = DiagramNode(sid, e["service"], base.get(e["service"], ""))
            ends = (f"t:{b}", sid) if reads else (sid, f"t:{b}")
            edges.append(DiagramEdge(*ends, dashed=e["kind"] == "configures", group=f"t:{b}"))
        reasons = [] if graph.get("coverage", {}).get("complete", True) else ["Relevé partiel : " + " ; ".join(graph["coverage"].get("reasons", []))]
        legend = "|".join(["arrow=Envoie ou lit", "soft=Configure, sans envoi ni lecture lus", *(f"={x.replace('|', ' ')}" for x in (note, *reasons) if x)])
        return render_whole(list(nodes.values()), list(dict.fromkeys(edges)), output_path, legend)

    each = {t: t for t in topics}
    if path := draw(each, topics, ""):
        return path
    family = {t: topic_family(t) for t in topics}
    size = Counter(family.values())
    family = {t: f"{f}.*" if size[f] > 1 else t for t, f in family.items()}
    buckets = list(dict.fromkeys(family.values()))
    for n in range(len(buckets), 0, -1):
        note = f"{len(topics)} topics en {len(buckets)} familles" if len(buckets) < len(topics) else ""
        if n < len(buckets):
            note = f"{sum(family[t] in buckets[:n] for t in topics)} topics dessinés sur {len(topics)}, tous sont dans kafka-flow.mmd"
        if path := draw(family, buckets[:n], note):
            return path
    return None
