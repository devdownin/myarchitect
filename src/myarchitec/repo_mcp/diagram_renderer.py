"""Rendu PNG natif Python (matplotlib) des diagrammes d'architecture et graphes de dépendances."""

from __future__ import annotations

from collections.abc import Sequence
import math
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.patches as patches  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402

from myarchitec.common.visual_theme import (  # noqa: E402
    BROKER_BG,
    BROKER_BORDER,
    CYCLE_RED,
    DATA_BG,
    DATA_BORDER,
    EXT_BG,
    EXT_BORDER,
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


def render_context_diagram_png(
    project_name: str,
    datastores: Sequence[dict[str, Any]],
    brokers: Sequence[dict[str, Any]],
    has_external_http: bool,
    output_path: Path,
) -> Path:
    """Diagramme de contexte C4 natif PNG (Clients -> Système -> Infra/Externes)."""
    targets: list[tuple[str, str, str, str]] = []
    for ds in datastores:
        targets.append((str(ds.get("name", "BDD")), DATA_BG, DATA_BORDER, "-"))
    for br in brokers:
        targets.append((str(br.get("name", "Broker")), BROKER_BG, BROKER_BORDER, "-"))
    if has_external_http:
        targets.append(("Services HTTP externes", EXT_BG, EXT_BORDER, "--"))

    fig_h = max(4.2, 1.0 * max(1, len(targets)) + 1.4)
    fig, ax = plt.subplots(figsize=(9.0, fig_h))
    ax.set_xlim(0, 10)
    ax.set_ylim(0, max(4.0, len(targets) + 1.5))
    ax.axis("off")

    mid_y = max(4.0, len(targets) + 1.5) / 2.0
    _draw_box(ax, 1.4, mid_y, 2.1, 0.9, "Clients / API Consumers", EXT_BG, EXT_BORDER, linestyle="--")
    _draw_box(ax, 5.0, mid_y, 2.5, 1.15, project_name, PRIMARY, PRIMARY, textcolor="white", fontsize=10.5)
    _draw_arrow(ax, 2.5, mid_y, 3.7, mid_y, color=EXT_BORDER, linestyle="--")

    if targets:
        top = mid_y + (len(targets) - 1) * 0.55
        for idx, (label, bg, border, lstyle) in enumerate(targets):
            ty = top - idx * 1.1
            _draw_box(ax, 8.4, ty, 2.3, 0.8, label, bg, border, linestyle=lstyle)
            _draw_arrow(ax, 6.3, mid_y, 7.2, ty, color=border, linestyle=lstyle)

    ax.text(
        5.0,
        0.25,
        "Trait plein : dépendance observée dans manifests/code · Pointillés : interaction inférée",
        ha="center",
        va="center",
        fontsize=8,
        color="#4B5563",
    )
    ax.set_title(f"Vue Contexte — {project_name}", fontsize=12, fontweight="bold", color=PRIMARY, pad=8)
    return _save_fig(fig, output_path)


def render_containers_diagram_png(
    project_name: str,
    module_nodes: Sequence[str],
    module_edges: Sequence[dict[str, str]],
    module_cycles: Sequence[Sequence[str]],
    datastores: Sequence[dict[str, Any]],
    brokers: Sequence[dict[str, Any]],
    output_path: Path,
) -> Path:
    """Diagramme Conteneurs/Modules natif PNG avec surbrillance rouge sur les cycles."""
    nodes = list(module_nodes) if module_nodes else [project_name]
    infra = [
        (str(ds.get("name", "BDD")), DATA_BG, DATA_BORDER) for ds in datastores
    ] + [
        (str(br.get("name", "Broker")), BROKER_BG, BROKER_BORDER) for br in brokers
    ]

    cycle_pairs: set[tuple[str, str]] = set()
    for comp in module_cycles:
        cset = set(comp)
        for edge in module_edges:
            if edge["from"] in cset and edge["to"] in cset:
                cycle_pairs.add((edge["from"], edge["to"]))

    cols = max(len(nodes), len(infra), 1)
    width = max(8.5, cols * 2.5)
    fig, ax = plt.subplots(figsize=(width, 5.2))
    ax.set_xlim(0, width)
    ax.set_ylim(0, 5.2)
    ax.axis("off")

    mod_positions: dict[str, tuple[float, float]] = {}
    step_m = width / (len(nodes) + 1)
    for idx, name in enumerate(nodes, start=1):
        cx = idx * step_m
        cy = 3.5
        mod_positions[name] = (cx, cy)
        in_cycle = any(name in comp for comp in module_cycles)
        _draw_box(
            ax,
            cx,
            cy,
            min(2.1, step_m * 0.8),
            0.9,
            name,
            "#FEE2E2" if in_cycle else MODULE_BG,
            CYCLE_RED if in_cycle else SECONDARY,
        )

    for edge in module_edges:
        s, d = edge["from"], edge["to"]
        if s in mod_positions and d in mod_positions:
            x1, y1 = mod_positions[s]
            x2, y2 = mod_positions[d]
            is_cyc = (s, d) in cycle_pairs
            _draw_arrow(
                ax,
                x1,
                y1 - 0.45 if x1 == x2 else y1 + 0.15,
                x2,
                y2 + 0.15,
                color=CYCLE_RED if is_cyc else SECONDARY,
                linewidth=2.2 if is_cyc else 1.5,
                rad=0.25,
            )

    if infra:
        step_i = width / (len(infra) + 1)
        anchor_x, anchor_y = mod_positions[nodes[0]]
        for idx, (iname, bg, border) in enumerate(infra, start=1):
            ix = idx * step_i
            iy = 1.2
            _draw_box(ax, ix, iy, min(2.1, step_i * 0.8), 0.85, iname, bg, border)
            _draw_arrow(ax, anchor_x, anchor_y - 0.5, ix, iy + 0.48, color=border, linestyle="--")

    ax.set_title(f"Vue Conteneurs & Modules — {project_name}", fontsize=12, fontweight="bold", color=PRIMARY, pad=8)
    return _save_fig(fig, output_path)


def render_dependency_graph_png(
    nodes: Sequence[str],
    edges: Sequence[dict[str, str]],
    cycles: Sequence[Sequence[str]],
    metrics: Sequence[dict[str, Any]],
    title: str,
    output_path: Path,
) -> Path | None:
    """Graphe circulaire des dépendances internes avec nœuds dimensionnés par couplage et cycles en rouge."""
    if not nodes:
        return None

    display_nodes = list(nodes[:24])
    node_set = set(display_nodes)
    deg_map = {
        m["node"]: int(m.get("fan_in", 0)) + int(m.get("fan_out", 0))
        for m in metrics
    }
    cycle_nodes = {n for comp in cycles for n in comp}
    cycle_edges: set[tuple[str, str]] = set()
    for comp in cycles:
        cset = set(comp)
        for e in edges:
            if e["from"] in cset and e["to"] in cset:
                cycle_edges.add((e["from"], e["to"]))

    fig, ax = plt.subplots(figsize=(9.2, 7.6), subplot_kw={"aspect": "equal"})
    ax.set_xlim(-1.82, 1.82)
    ax.set_ylim(-1.62, 1.62)
    ax.axis("off")

    n = len(display_nodes)
    pos: dict[str, tuple[float, float]] = {}
    for idx, name in enumerate(display_nodes):
        ang = 2.0 * math.pi * idx / n
        pos[name] = (math.cos(ang), math.sin(ang))

    for e in edges:
        src, dst = e["from"], e["to"]
        if src not in node_set or dst not in node_set or src == dst:
            continue
        x1, y1 = pos[src]
        x2, y2 = pos[dst]
        is_cyc = (src, dst) in cycle_edges
        _draw_arrow(
            ax,
            x1 * 0.88,
            y1 * 0.88,
            x2 * 0.88,
            y2 * 0.88,
            color=CYCLE_RED if is_cyc else "#64748B",
            linewidth=2.0 if is_cyc else 1.1,
            rad=0.14,
        )

    for idx, name in enumerate(display_nodes):
        x, y = pos[name]
        deg = deg_map.get(name, 1)
        radius = min(0.135, 0.062 + 0.011 * deg)
        is_cyc = name in cycle_nodes
        circle = patches.Circle(
            (x, y),
            radius,
            facecolor="#FEE2E2" if is_cyc else MODULE_BG,
            edgecolor=CYCLE_RED if is_cyc else PRIMARY,
            linewidth=2.0,
            zorder=4,
        )
        ax.add_patch(circle)
        short = name.split(".")[-1] if "." in name else name
        r_lbl = 1.0 + radius + 0.09
        lx, ly = x * r_lbl, y * r_lbl
        ha = "left" if x > 0.22 else ("right" if x < -0.22 else "center")
        va = "bottom" if y > 0.78 else ("top" if y < -0.78 else "center")
        ax.text(
            lx,
            ly,
            short[:24],
            ha=ha,
            va=va,
            fontsize=8.3,
            fontweight="bold",
            color=CYCLE_RED if is_cyc else PRIMARY,
            bbox={"facecolor": "white", "alpha": 0.88, "edgecolor": "none", "pad": 1.2},
            zorder=6,
        )

    note = f"{len(cycles)} cycle(s) détecté(s) (en rouge)" if cycles else "Aucun cycle détecté"
    ax.set_title(f"{title}\n({note})", fontsize=11.5, fontweight="bold", color=PRIMARY, pad=8)
    return _save_fig(fig, output_path)


def render_sequence_diagram_png(
    title: str,
    participants: Sequence[str],
    steps: Sequence[dict[str, str]],
    output_path: Path,
) -> Path | None:
    """Rendu PNG natif d'un diagramme de séquence (lignes de vie + flèches annotées)."""
    if not participants or not steps:
        return None

    n_p = len(participants)
    n_s = len(steps)
    width = max(7.5, n_p * 2.4)
    height = max(4.2, 1.8 + n_s * 0.72)

    fig, ax = plt.subplots(figsize=(width, height))
    ax.set_xlim(0, width)
    ax.set_ylim(0, height)
    ax.axis("off")

    x_step = width / (n_p + 1)
    top_y = height - 0.85
    bot_y = 0.45
    xs: dict[str, float] = {}

    for idx, p in enumerate(participants, start=1):
        cx = idx * x_step
        xs[p] = cx
        _draw_box(
            ax,
            cx,
            top_y,
            min(2.0, x_step * 0.85),
            0.55,
            p,
            PRIMARY if idx == 2 else MODULE_BG,
            PRIMARY,
            textcolor="white" if idx == 2 else PRIMARY,
            fontsize=8.5,
        )
        ax.plot([cx, cx], [top_y - 0.3, bot_y], color="#94A3B8", linestyle="--", linewidth=1.1, zorder=1)

    for s_idx, st in enumerate(steps, start=1):
        sy = top_y - 0.6 - s_idx * 0.62
        x1 = xs.get(st["from"], x_step)
        x2 = xs.get(st["to"], x_step * 2)
        _draw_arrow(ax, x1, sy, x2, sy, color=SECONDARY, linewidth=1.6)
        mx = (x1 + x2) / 2.0
        lbl = st["label"] if len(st["label"]) <= 28 else f"{st['label'][:25]}..."
        ax.text(
            mx,
            sy + 0.14,
            f"{s_idx}. {lbl}",
            ha="center",
            va="bottom",
            fontsize=8.0,
            color="#111827",
            bbox={"boxstyle": "round,pad=0.15", "facecolor": "white", "edgecolor": "none", "alpha": 0.85},
            zorder=5,
        )

    ax.set_title(title, fontsize=11.5, fontweight="bold", color=PRIMARY, pad=6)
    return _save_fig(fig, output_path)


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
