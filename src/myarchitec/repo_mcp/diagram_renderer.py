"""Rendu PNG natif Python (matplotlib) des diagrammes d'architecture et graphes de dépendances."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.patches as patches  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402

from myarchitec.common.visual_theme import (  # noqa: E402
    BROKER_BG,
    BROKER_BORDER,
    DATA_BG,
    DATA_BORDER,
    EXT_BG,
    GRAY,
    MODULE_BG,
    PRIMARY,
    SECONDARY,
    configure_matplotlib,
    save_figure,
)

configure_matplotlib()


def _save_fig(fig: plt.Figure, output_path: Path) -> Path:
    return save_figure(fig, output_path)


def _draw_box(
    ax: plt.Axes,
    cx: float,
    cy: float,
    w: float,
    h: float,
    label: str,
    facecolor: str,
    edgecolor: str,
    textcolor: str = "#111827",
    linestyle: str = "-",
    fontsize: float = 9.0,
) -> None:
    shadow = patches.FancyBboxPatch(
        (cx - w / 2 + 0.03, cy - h / 2 - 0.03),
        w,
        h,
        boxstyle="round,pad=0.02,rounding_size=0.04",
        facecolor="#E2E8F0",
        edgecolor="none",
        zorder=2,
    )
    ax.add_patch(shadow)
    box = patches.FancyBboxPatch(
        (cx - w / 2, cy - h / 2),
        w,
        h,
        boxstyle="round,pad=0.02,rounding_size=0.04",
        facecolor=facecolor,
        edgecolor=edgecolor,
        linewidth=1.8,
        linestyle=linestyle,
        zorder=3,
    )
    ax.add_patch(box)
    short = label if len(label) <= 26 else f"{label[:23]}..."
    ax.text(cx, cy, short, ha="center", va="center", fontsize=fontsize, fontweight="bold", color=textcolor, zorder=4)


def _draw_arrow(
    ax: plt.Axes,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    color: str = SECONDARY,
    linestyle: str = "-",
    linewidth: float = 1.6,
    rad: float = 0.0,
) -> None:
    arrow = patches.FancyArrowPatch(
        (x1, y1),
        (x2, y2),
        arrowstyle="-|>,head_length=6,head_width=3.5",
        connectionstyle=f"arc3,rad={rad}",
        color=color,
        linestyle=linestyle,
        linewidth=linewidth,
        zorder=2,
    )
    ax.add_patch(arrow)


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


def render_kafka_flow_png(graph: dict[str, Any], output_path: Path, max_rows: int = 30) -> Path | None:
    """Producteurs à gauche, topics au centre, consommateurs à droite ; la base d'un service sous lui.

    Un service qui produit et consomme figure dans les deux colonnes : le flux se lit de gauche à
    droite sans croiser ses propres flèches.
    """
    edges = graph.get("edges", [])
    if not edges:
        return None
    db_of = {s["name"]: s["database"] for s in graph.get("services", [])}
    producers = sorted({e["service"] for e in edges if e["kind"] in ("produces", "configures")})[:max_rows]
    consumers = sorted({e["service"] for e in edges if e["kind"] == "consumes"})[:max_rows]
    topics = [t["name"] for t in graph.get("topics", [])][:max_rows]

    row_h = 1.15
    rows = max(len(producers), len(topics), len(consumers), 1)
    height = rows * row_h + 1.6
    width = 14.0
    fig, ax = plt.subplots(figsize=(width, max(4.5, height)))
    ax.set_xlim(0, width)
    ax.set_ylim(0, height)
    ax.axis("off")

    def column(names: list[str], x: float) -> dict[str, tuple[float, float]]:
        top = height - 1.1
        gap = (height - 1.6) / max(len(names), 1)
        return {n: (x, top - i * gap - gap / 2 + 0.4) for i, n in enumerate(names)}

    left, mid, right = column(producers, 2.2), column(topics, 7.0), column(consumers, 11.8)

    def service_box(name: str, x: float, y: float) -> None:
        db = db_of.get(name, {})
        _draw_box(ax, x, y, 3.2, 0.55, name, MODULE_BG, SECONDARY, fontsize=8.5)
        if db.get("detected"):
            from .kafka_flow import database_label

            _draw_box(ax, x, y - 0.42, 2.6, 0.28, f"BDD : {database_label(db)}", DATA_BG, DATA_BORDER, fontsize=7.0)
        else:
            _draw_box(ax, x, y - 0.42, 2.6, 0.28, "BDD : aucun accès lu", EXT_BG, GRAY, linestyle="--", fontsize=7.0)

    for name, (x, y) in left.items():
        service_box(name, x, y)
    for name, (x, y) in right.items():
        service_box(name, x, y)
    for name, (x, y) in mid.items():
        _draw_box(ax, x, y, 3.4, 0.55, name, BROKER_BG, BROKER_BORDER, fontsize=8.5)

    for e in edges:
        t = e["topic"]
        if t not in mid:
            continue
        tx, ty = mid[t]
        if e["kind"] in ("produces", "configures") and e["service"] in left:
            sx, sy = left[e["service"]]
            dashed = e["kind"] == "configures"
            _draw_arrow(ax, sx + 1.62, sy, tx - 1.72, ty, color=GRAY if dashed else SECONDARY,
                        linestyle="--" if dashed else "-")
        elif e["kind"] == "consumes" and e["service"] in right:
            cx, cy = right[e["service"]]
            _draw_arrow(ax, tx + 1.72, ty, cx - 1.62, cy, color=BROKER_BORDER)

    for x, label in ((2.2, "Producteurs"), (7.0, "Topics Kafka"), (11.8, "Consommateurs")):
        ax.text(x, height - 0.35, label, ha="center", va="center", fontsize=10, fontweight="bold", color=PRIMARY)
    cov = graph.get("coverage", {})
    if not cov.get("complete", True):
        ax.text(width / 2, 0.25, "Relevé partiel : " + " ; ".join(cov.get("reasons", [])), ha="center",
                va="center", fontsize=7.5, color=SECONDARY, style="italic")
    total = len(graph.get("topics", []))
    title = "Flux Kafka — services, topics et bases de données"
    if total > max_rows:
        # Une image coupée sans le dire laisserait croire que les topics manquants n'existent pas.
        title += f"\n({max_rows} premiers topics sur {total} : le détail est dans kafka-flow.mmd)"
    ax.set_title(title, fontsize=12, fontweight="bold", color=PRIMARY, pad=8)
    return _save_fig(fig, output_path)
