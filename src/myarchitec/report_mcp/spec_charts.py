"""Génération de graphiques et diagrammes haute résolution (PNG) pour le dossier de spécifications."""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import date
import html
import math
from pathlib import Path
import re
import textwrap
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.patches as patches  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

from myarchitec.common.visual_theme import (  # noqa: E402
    AMBER,
    BG_LIGHT,
    BORDER_GRAY,
    DARK_RED,
    GREEN,
    INDIGO,
    PRIMARY,
    PURPLE,
    RED,
    SECONDARY,
    SLATE,
    TEAL,
    configure_matplotlib,
    save_figure,
)

configure_matplotlib()


def _clean_md_inline(text: str) -> str:
    """Nettoie les marqueurs Markdown et entités HTML sans altérer les globs dans `code`."""
    txt = html.unescape(str(text or "")).strip()
    parts = re.split(r"(`[^`]*`)", txt)
    cleaned_parts: list[str] = []
    for part in parts:
        if part.startswith("`") and part.endswith("`") and len(part) >= 2:
            cleaned_parts.append(part[1:-1])
        else:
            p = re.sub(r"\*\*([^*]+)\*\*", r"\1", part)
            p = re.sub(r"(?<!\w)\*([^*\n]+)\*(?!\w)", r"\1", p)
            cleaned_parts.append(p)
    return re.sub(r"\s+", " ", "".join(cleaned_parts)).strip()


def _save_fig(fig: plt.Figure, output_path: Path) -> Path:
    return save_figure(fig, output_path)


def _split_md_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [c.strip() for c in stripped.split("|")]


def _is_separator_row(cells: list[str]) -> bool:
    return bool(cells) and all(bool(re.fullmatch(r":?-{3,}:?", c.replace(" ", ""))) for c in cells)


def parse_markdown_tables(md_text: str) -> list[dict[str, Any]]:
    """Extrait tous les tableaux Markdown hors blocs de code avec leur titre H2/H3 parent."""
    lines = md_text.splitlines()
    tables: list[dict[str, Any]] = []
    current_h2 = ""
    current_h3 = ""
    in_code = False
    i = 0

    while i < len(lines):
        stripped = lines[i].strip()
        if stripped.startswith("```"):
            in_code = not in_code
            i += 1
            continue
        if in_code:
            i += 1
            continue

        if stripped.startswith("## "):
            current_h2 = _clean_md_inline(stripped[3:])
            current_h3 = ""
            i += 1
            continue
        if stripped.startswith("### "):
            current_h3 = _clean_md_inline(stripped[4:])
            i += 1
            continue

        if stripped.startswith("|") and i + 1 < len(lines) and lines[i + 1].strip().startswith("|"):
            headers = _split_md_row(lines[i])
            sep = _split_md_row(lines[i + 1])
            if len(headers) >= 2 and _is_separator_row(sep):
                rows: list[list[str]] = []
                j = i + 2
                while j < len(lines) and lines[j].strip().startswith("|"):
                    row_cells = _split_md_row(lines[j])
                    if len(row_cells) < len(headers):
                        row_cells.extend([""] * (len(headers) - len(row_cells)))
                    elif len(row_cells) > len(headers):
                        row_cells = row_cells[: len(headers)]
                    rows.append(row_cells)
                    j += 1
                tables.append(
                    {
                        "h2": current_h2,
                        "h3": current_h3,
                        "title": current_h3 or current_h2,
                        "headers": headers,
                        "rows": rows,
                    }
                )
                i = j
                continue
        i += 1
    return tables


def extract_mermaid_blocks(md_text: str) -> list[dict[str, Any]]:
    """Extrait tous les blocs ```mermaid avec leur contexte de section."""
    blocks: list[dict[str, Any]] = []
    lines = md_text.splitlines()
    current_section = ""
    in_mermaid = False
    in_other_code = False
    buf: list[str] = []
    idx = 0

    for line in lines:
        stripped = line.strip()
        if not in_mermaid and not in_other_code:
            if stripped.startswith("## "):
                current_section = _clean_md_inline(stripped[3:])
            elif stripped.startswith("### "):
                current_section = _clean_md_inline(stripped[4:])
            elif stripped.lower().startswith("```mermaid"):
                in_mermaid = True
                buf = []
            elif stripped.startswith("```"):
                in_other_code = True
        elif in_other_code:
            if stripped.startswith("```"):
                in_other_code = False
        elif in_mermaid:
            if stripped.startswith("```"):
                src = "\n".join(buf).strip()
                if src:
                    idx += 1
                    first_line = src.splitlines()[0].strip().lower()
                    if first_line.startswith(("statediagram-v2", "statediagram")):
                        dtype = "state"
                    elif first_line.startswith("sequencediagram"):
                        dtype = "sequence"
                    else:
                        dtype = "flowchart"
                    blocks.append(
                        {
                            "index": idx,
                            "section_title": current_section or f"Diagramme {idx}",
                            "diagram_type": dtype,
                            "source": src,
                        }
                    )
                in_mermaid = False
                buf = []
            else:
                buf.append(line)
    return blocks


def _decode_mermaid_label(raw: str) -> str:
    txt = html.unescape(raw.strip().strip('"').strip("'"))
    txt = txt.replace("\\n", "\n")
    lines = [re.sub(r"\s+", " ", part).strip() for part in txt.splitlines()]
    return "\n".join(p for p in lines if p)


def _node_style_for_label(node_id: str, label: str, degree: int) -> tuple[str, str, str]:
    """Retourne (facecolor, edgecolor, textcolor) selon le rôle sémantique du nœud."""
    if degree >= 4:
        return PRIMARY, PRIMARY, "#FFFFFF"
    low = f"{node_id} {label}".lower()
    if any(k in low for k in ("user", "utilisateur", "client", "engineer", "operateur", "opérateur", "agent", "spa", "react", "browser")):
        return "#EEF2FF", INDIGO, "#312E81"
    if any(k in low for k in ("postgres", "postgresql", "jdbc", "bdd", "database", "db", "store", "cache", "schema registry")):
        return "#ECFDF5", "#059669", "#065F46"
    if any(k in low for k in ("llm", "timesfm", "timestral", "openrouter", "anthropic", "llama", "ollama", "ai", "ml ")):
        return "#F5F3FF", PURPLE, "#4C1D95"
    if any(k in low for k in ("cluster", "broker", "rabbit", "queue", "topic", "dlq", "flink")):
        return "#FFFBEB", AMBER, "#92400E"
    return "#EFF6FF", SECONDARY, "#1E3A8A"


def _parse_node_token(token: str) -> tuple[str, str | None]:
    tok = token.strip().rstrip(";")
    if not tok:
        return "", None
    patterns = (
        r'^([A-Za-z0-9_.\-]+)\[\["(.+?)"\]\]$',
        r'^([A-Za-z0-9_.\-]+)\[\[(.+?)\]\]$',
        r'^([A-Za-z0-9_.\-]+)\[\("(.+?)"\)\]$',
        r'^([A-Za-z0-9_.\-]+)\(\("(.+?)"\)\)$',
        r'^([A-Za-z0-9_.\-]+)\["(.+?)"\]$',
        r'^([A-Za-z0-9_.\-]+)\[\((.+?)\)\]$',
        r'^([A-Za-z0-9_.\-]+)\(\((.+?)\)\)$',
        r'^([A-Za-z0-9_.\-]+)\[(.+?)\]$',
        r'^([A-Za-z0-9_.\-]+)\("(.+?)"\)$',
        r'^([A-Za-z0-9_.\-]+)\((.+?)\)$',
        r'^([A-Za-z0-9_.\-]+)\{"(.+?)"\}$',
        r'^([A-Za-z0-9_.\-]+)\{(.+?)\}$',
    )
    for pat in patterns:
        m = re.match(pat, tok)
        if m:
            return m.group(1), _decode_mermaid_label(m.group(2))
    m_id = re.match(r"^([A-Za-z0-9_.\-]+)$", tok)
    if m_id:
        return m_id.group(1), None
    return "", None


_ARROW_TOKEN_RE = re.compile(
    r'(\-\.\-\>\|"[^"]*"\||'
    r'\-\.\-\>\|[^|]*\||'
    r'\-\.\-\>|'
    r'==>\|"[^"]*"\||'
    r'==>\|[^|]*\||'
    r'==>|'
    r'\-\-\>\|"[^"]*"\||'
    r'\-\-\>\|[^|]*\||'
    r'\-\-\>|'
    r'\-\-\s+[^\-]+\s+\-\-\>|'
    r'---|'
    r'<-->)'
)


def _extract_arrow_label(op: str) -> tuple[str, str]:
    linestyle = "--" if "-." in op else "-"
    m_pipe = re.search(r"\|(.+?)\|", op)
    if m_pipe:
        return _decode_mermaid_label(m_pipe.group(1)), linestyle
    m_mid = re.match(r"^--\s+(.+?)\s+-->$", op.strip())
    if m_mid:
        return _decode_mermaid_label(m_mid.group(1)), linestyle
    return "", linestyle


def _render_flowchart_png(src: str, output_path: Path, title: str | None) -> Path:
    lines = [ln.strip() for ln in src.splitlines() if ln.strip() and not ln.strip().startswith("%%")]
    direction = "LR"
    body_lines = lines
    if lines and re.match(r"^(flowchart|graph)\s+(LR|RL|TB|TD|BT)\b", lines[0], re.IGNORECASE):
        dir_tok = lines[0].split()[1].upper()
        direction = "TB" if dir_tok in ("TB", "TD") else "LR"
        body_lines = lines[1:]

    nodes: dict[str, str] = {}
    node_order: list[str] = []
    edges: list[tuple[str, str, str, str]] = []

    def _reg_node(nid: str, lbl: str | None) -> None:
        if not nid:
            return
        if nid not in nodes:
            nodes[nid] = lbl or nid
            node_order.append(nid)
        elif lbl:
            nodes[nid] = lbl

    for ln in body_lines:
        if ln.lower().startswith(("subgraph", "end", "classdef", "class ", "style ", "click ", "linkstyle")):
            continue
        parts = _ARROW_TOKEN_RE.split(ln)
        if len(parts) == 1:
            nid, lbl = _parse_node_token(parts[0])
            if nid:
                _reg_node(nid, lbl)
            continue

        # Chaîne n0 op1 n1 op2 n2 ...
        chain_nodes: list[str] = []
        chain_ops: list[str] = []
        for idx_p, part in enumerate(parts):
            if idx_p % 2 == 0:
                nid, lbl = _parse_node_token(part)
                if nid:
                    _reg_node(nid, lbl)
                    chain_nodes.append(nid)
            else:
                chain_ops.append(part)

        for k in range(min(len(chain_ops), len(chain_nodes) - 1)):
            lbl_e, lstyle = _extract_arrow_label(chain_ops[k])
            edges.append((chain_nodes[k], chain_nodes[k + 1], lbl_e, lstyle))

    if not node_order:
        fig, ax = plt.subplots(figsize=(7.5, 3.0))
        ax.axis("off")
        ax.text(0.5, 0.5, title or "Diagramme d'architecture", ha="center", va="center", fontsize=11, color=PRIMARY)
        return _save_fig(fig, output_path)

    # Calcul des rangs topologiques (robuste aux cycles)
    adj: dict[str, list[str]] = defaultdict(list)
    indeg: dict[str, int] = {n: 0 for n in node_order}
    degree: dict[str, int] = {n: 0 for n in node_order}
    for u, v, _, _ in edges:
        if u != v:
            adj[u].append(v)
            indeg[v] += 1
            degree[u] += 1
            degree[v] += 1

    ranks: dict[str, int] = {n: 0 for n in node_order}
    q = deque([n for n in node_order if indeg[n] == 0] or [node_order[0]])
    visited_relax = 0
    max_relax = max(16, len(node_order) * max(1, len(edges)) * 2)
    while q and visited_relax < max_relax:
        u = q.popleft()
        for v in adj[u]:
            visited_relax += 1
            if ranks[v] < ranks[u] + 1 and ranks[u] + 1 < len(node_order):
                ranks[v] = ranks[u] + 1
                q.append(v)

    layers: dict[int, list[str]] = defaultdict(list)
    for n in node_order:
        layers[ranks[n]].append(n)

    # Réduction des croisements par tri barycentrique sur les prédécesseurs
    sorted_ranks = sorted(layers.keys())
    pos_in_layer: dict[str, int] = {}
    for r in sorted_ranks:
        for idx_n, nid in enumerate(layers[r]):
            pos_in_layer[nid] = idx_n
    preds: dict[str, list[str]] = defaultdict(list)
    for u, v, _, _ in edges:
        if u != v:
            preds[v].append(u)
    for r in sorted_ranks[1:]:
        layers[r].sort(
            key=lambda nid: (
                sum(pos_in_layer.get(p, 0) for p in preds[nid]) / len(preds[nid])
                if preds[nid]
                else pos_in_layer.get(nid, 0)
            )
        )
        for idx_n, nid in enumerate(layers[r]):
            pos_in_layer[nid] = idx_n

    max_per_layer = max(len(layers[r]) for r in sorted_ranks)
    num_layers = len(sorted_ranks)

    # Wrapping propre des labels sans couper les mots
    wrapped_labels: dict[str, str] = {}
    for nid in node_order:
        raw_lbl = nodes[nid]
        wrapped_parts: list[str] = []
        for sub in raw_lbl.splitlines():
            wrapped_parts.extend(textwrap.wrap(sub, width=26, break_long_words=False, break_on_hyphens=False) or [sub])
        if len(wrapped_parts) > 5:
            wrapped_parts = wrapped_parts[:4] + [textwrap.shorten(wrapped_parts[4], width=24, placeholder="…")]
        wrapped_labels[nid] = "\n".join(wrapped_parts)

    positions: dict[str, tuple[float, float]] = {}
    if direction == "LR":
        dx = 4.45
        dy = 2.05
        box_w = 2.65
        box_h = 1.24
        total_w = max(10.0, num_layers * dx + 1.6)
        total_h = max(5.2, max_per_layer * dy + 1.6)
        for r_idx, r in enumerate(sorted_ranks):
            grp = layers[r]
            cx = 2.0 + r_idx * dx
            top_y = (total_h / 2.0) + ((len(grp) - 1) * dy) / 2.0
            for j, nid in enumerate(grp):
                positions[nid] = (cx, top_y - j * dy)
    else:
        dx = 3.55
        dy = 2.30
        box_w = 2.75
        box_h = 1.24
        total_w = max(10.5, max_per_layer * dx + 1.6)
        total_h = max(5.8, num_layers * dy + 1.5)
        for r_idx, r in enumerate(sorted_ranks):
            grp = layers[r]
            cy = total_h - 1.15 - r_idx * dy
            left_x = (total_w / 2.0) - ((len(grp) - 1) * dx) / 2.0
            for j, nid in enumerate(grp):
                positions[nid] = (left_x + j * dx, cy)

    fig_w = min(14.5, max(8.8, total_w * 0.90))
    fig_h = min(11.0, max(4.8, total_h * 0.85))
    fig, ax = plt.subplots(figsize=(fig_w, fig_h))
    ax.set_xlim(0, total_w)
    ax.set_ylim(0, total_h)
    ax.axis("off")

    # Arêtes d'abord (sous les boîtes)
    seen_pairs: dict[tuple[str, str], int] = defaultdict(int)
    for u, v, lbl, lstyle in edges:
        if u not in positions or v not in positions:
            continue
        x1, y1 = positions[u]
        x2, y2 = positions[v]
        pair_count = seen_pairs[(u, v)]
        seen_pairs[(u, v)] += 1

        rad = 0.06 + 0.12 * pair_count
        if direction == "LR" and abs(y1 - y2) < 0.1 and abs(ranks[u] - ranks[v]) > 1:
            rad = 0.22
        elif direction == "TB" and abs(x1 - x2) < 0.1 and abs(ranks[u] - ranks[v]) > 1:
            rad = 0.22

        # Ancrage aux bords des boîtes
        ang = math.atan2(y2 - y1, x2 - x1)
        sx = x1 + math.cos(ang) * (box_w * 0.48)
        sy = y1 + math.sin(ang) * (box_h * 0.48)
        ex = x2 - math.cos(ang) * (box_w * 0.50)
        ey = y2 - math.sin(ang) * (box_h * 0.50)

        arrow = patches.FancyArrowPatch(
            (sx, sy),
            (ex, ey),
            arrowstyle="-|>,head_length=6.5,head_width=3.8",
            connectionstyle=f"arc3,rad={rad}",
            color=SECONDARY,
            linestyle=lstyle,
            linewidth=1.55,
            zorder=2,
        )
        ax.add_patch(arrow)

        if lbl:
            mx = (sx + ex) / 2.0
            my = (sy + ey) / 2.0
            if direction == "LR":
                my += 0.12 if pair_count % 2 == 0 else -0.16
            else:
                mx += 0.14
            short_lbl = textwrap.fill(lbl, width=24, break_long_words=False, break_on_hyphens=False)
            ax.text(
                mx,
                my,
                short_lbl,
                ha="center",
                va="center",
                fontsize=7.2,
                color="#1E293B",
                bbox=dict(boxstyle="round,pad=0.20", facecolor="white", edgecolor="#CBD5E1", linewidth=0.8),
                zorder=5,
            )

    # Boîtes + ombre portée subtile
    for nid in node_order:
        cx, cy = positions[nid]
        bg, border, txt_col = _node_style_for_label(nid, nodes[nid], degree[nid])
        shadow = patches.FancyBboxPatch(
            (cx - box_w / 2 + 0.04, cy - box_h / 2 - 0.04),
            box_w,
            box_h,
            boxstyle="round,pad=0.02,rounding_size=0.10",
            facecolor="#E2E8F0",
            edgecolor="none",
            zorder=3,
        )
        ax.add_patch(shadow)
        box = patches.FancyBboxPatch(
            (cx - box_w / 2, cy - box_h / 2),
            box_w,
            box_h,
            boxstyle="round,pad=0.02,rounding_size=0.10",
            facecolor=bg,
            edgecolor=border,
            linewidth=1.8,
            zorder=4,
        )
        ax.add_patch(box)
        ax.text(
            cx,
            cy,
            wrapped_labels[nid],
            ha="center",
            va="center",
            fontsize=8.2,
            fontweight="bold",
            color=txt_col,
            zorder=5,
        )

    if title:
        ax.set_title(title, fontsize=11.5, fontweight="bold", color=PRIMARY, pad=10)
    return _save_fig(fig, output_path)


def _state_style(name: str) -> tuple[str, str, str]:
    up = name.upper()
    if any(k in up for k in ("ACTIVE", "READY", "VALID", "APPROVED", "DONE", "SUCCESS", "OPEN")):
        return "#DCFCE7", GREEN, "#166534"
    if any(k in up for k in ("DEGRADED", "WARN", "RETRY", "THROTTLED")):
        return "#FEF3C7", AMBER, "#92400E"
    if any(k in up for k in ("ERROR", "FAIL", "BLOCKED", "CLOSED", "DENIED")):
        return "#FEE2E2", RED, DARK_RED
    return "#EFF6FF", SECONDARY, PRIMARY


def _render_state_diagram_png(src: str, output_path: Path, title: str | None) -> Path:
    transitions: list[tuple[str, str, str]] = []
    states: list[str] = []

    for raw_ln in src.splitlines():
        ln = raw_ln.strip()
        if not ln or ln.lower().startswith(("statediagram", "%%", "note ", "direction ")):
            continue
        m = re.match(r"^(\[\*\]|[A-Za-z0-9_.\-]+)\s*-->\s*(\[\*\]|[A-Za-z0-9_.\-]+)\s*(?::\s*(.+))?$", ln)
        if m:
            s_from, s_to, lbl = m.group(1), m.group(2), _decode_mermaid_label(m.group(3) or "")
            transitions.append((s_from, s_to, lbl))
            for st in (s_from, s_to):
                if st != "[*]" and st not in states:
                    states.append(st)

    if not states:
        return _render_flowchart_png(src, output_path, title)

    n_states = len(states)
    multi_row = n_states > 4
    per_row = (n_states + 1) // 2 if multi_row else n_states
    fig_w = max(9.8, per_row * 3.4 + 2.2)
    fig_h = 7.2 if multi_row else 5.4
    fig, ax = plt.subplots(figsize=(min(14.0, fig_w), fig_h))
    total_w = per_row * 3.55 + 2.2
    ax.set_xlim(0, total_w)
    ax.set_ylim(0, fig_h)
    ax.axis("off")

    top_cy = 4.9 if multi_row else 2.95
    bot_cy = 2.0
    pos: dict[str, tuple[float, float]] = {}
    has_start = any(u == "[*]" for u, _, _ in transitions)
    start_x = 0.85
    if has_start:
        pos["[*]"] = (start_x, top_cy)
        ax.add_patch(patches.Circle((start_x, top_cy), 0.17, facecolor=PRIMARY, edgecolor="white", linewidth=1.5, zorder=5))

    x_offset = 2.95 if has_start else 2.0
    box_w = 2.05
    box_h = 0.90
    for idx, st in enumerate(states):
        if multi_row and idx >= per_row:
            col_i = idx - per_row
            cy = bot_cy
        else:
            col_i = idx
            cy = top_cy
        cx = x_offset + col_i * 3.55
        pos[st] = (cx, cy)
        bg, border, txt_col = _state_style(st)
        box = patches.FancyBboxPatch(
            (cx - box_w / 2, cy - box_h / 2),
            box_w,
            box_h,
            boxstyle="round,pad=0.02,rounding_size=0.14",
            facecolor=bg,
            edgecolor=border,
            linewidth=2.0,
            zorder=4,
        )
        ax.add_patch(box)
        ax.text(cx, cy, st, ha="center", va="center", fontsize=9.5, fontweight="bold", color=txt_col, zorder=5)

    back_seen = 0
    fwd_seen = 0
    for u, v, lbl in transitions:
        if u not in pos or v not in pos:
            continue
        x1, y1 = pos[u]
        x2, y2 = pos[v]
        is_backward = x2 < x1

        if is_backward:
            back_seen += 1
            rad = -0.34 - 0.14 * (back_seen - 1)
            sx = x1 - 0.15 * back_seen
            sy = y1 - box_h * 0.50
            ex = x2 + 0.15 * back_seen
            ey = y2 - box_h * 0.50
            label_y = 1.98 if back_seen == 1 else max(0.75, 1.98 - 0.88 * (back_seen - 1))
            label_x = (sx + ex) / 2.0 + (0.45 if back_seen > 1 else 0.0)
        else:
            fwd_seen += 1
            rad = 0.0 if abs(x2 - x1) <= 3.7 else 0.28
            sx = x1 + (0.18 if u == "[*]" else box_w * 0.50)
            sy = y1
            ex = x2 - box_w * 0.52
            ey = y2
            label_y = 3.55 if u == "[*]" else (4.25 if abs(x2 - x1) > 3.7 else 3.65)
            label_x = (sx + ex) / 2.0

        arrow = patches.FancyArrowPatch(
            (sx, sy),
            (ex, ey),
            arrowstyle="-|>,head_length=6.5,head_width=4",
            connectionstyle=f"arc3,rad={rad}",
            color=DARK_RED if is_backward else SECONDARY,
            linewidth=1.7,
            zorder=2,
        )
        ax.add_patch(arrow)

        if lbl:
            ax.text(
                label_x,
                label_y,
                textwrap.fill(lbl, width=26, break_long_words=False, break_on_hyphens=False),
                ha="center",
                va="center",
                fontsize=7.6,
                color="#1E293B",
                bbox=dict(boxstyle="round,pad=0.22", facecolor="white", edgecolor=BORDER_GRAY, linewidth=0.9),
                zorder=6,
            )

    if title:
        ax.set_title(title, fontsize=11.5, fontweight="bold", color=PRIMARY, pad=10)
    return _save_fig(fig, output_path)


def _render_sequence_diagram_png(src: str, output_path: Path, title: str | None) -> Path:
    participants: list[str] = []
    aliases: dict[str, str] = {}
    messages: list[tuple[str, str, str, bool]] = []

    for raw_ln in src.splitlines():
        ln = raw_ln.strip()
        if not ln or ln.lower().startswith(("sequencediagram", "%%", "autonumber", "note ", "alt ", "else", "end", "opt ", "loop ")):
            continue
        mp = re.match(r"^(?:participant|actor)\s+([A-Za-z0-9_.\-]+)(?:\s+as\s+(.+))?$", ln, re.IGNORECASE)
        if mp:
            pid = mp.group(1)
            aliases[pid] = _decode_mermaid_label(mp.group(2) or pid)
            if pid not in participants:
                participants.append(pid)
            continue
        mm = re.match(r"^([A-Za-z0-9_.\-]+)\s*(->>|-->>|->|-->)\s*([A-Za-z0-9_.\-]+)\s*:\s*(.+)$", ln)
        if mm:
            src_p, op, dst_p, msg = mm.group(1), mm.group(2), mm.group(3), _decode_mermaid_label(mm.group(4))
            for p in (src_p, dst_p):
                if p not in participants:
                    participants.append(p)
                    aliases.setdefault(p, p)
            messages.append((src_p, dst_p, msg, op.startswith("--")))

    if not participants or not messages:
        return _render_flowchart_png(src, output_path, title)

    n_p = len(participants)
    n_m = len(messages)
    total_w = max(8.5, n_p * 2.8)
    total_h = max(4.5, 2.2 + n_m * 0.85)
    fig, ax = plt.subplots(figsize=(min(13.5, total_w * 0.95), min(10.0, total_h * 0.82)))
    ax.set_xlim(0, total_w)
    ax.set_ylim(0, total_h)
    ax.axis("off")

    xs: dict[str, float] = {}
    step_x = total_w / (n_p + 1)
    top_y = total_h - 0.7
    bot_y = 0.6
    for idx, p in enumerate(participants, 1):
        cx = idx * step_x
        xs[p] = cx
        ax.plot([cx, cx], [bot_y + 0.3, top_y - 0.3], linestyle="--", color="#94A3B8", linewidth=1.2, zorder=1)
        for py in (top_y, bot_y):
            box = patches.FancyBboxPatch(
                (cx - 1.05, py - 0.28),
                2.1,
                0.56,
                boxstyle="round,pad=0.02,rounding_size=0.08",
                facecolor=PRIMARY,
                edgecolor=PRIMARY,
                zorder=4,
            )
            ax.add_patch(box)
            ax.text(cx, py, aliases.get(p, p), ha="center", va="center", fontsize=8.5, fontweight="bold", color="white", zorder=5)

    for step_idx, (src_p, dst_p, msg, dashed) in enumerate(messages, 1):
        y = top_y - 0.85 - (step_idx - 1) * 0.80
        x1, x2 = xs[src_p], xs[dst_p]
        arrow = patches.FancyArrowPatch(
            (x1, y),
            (x2, y),
            arrowstyle="-|>,head_length=6,head_width=3.5",
            color=SLATE if dashed else SECONDARY,
            linestyle="--" if dashed else "-",
            linewidth=1.6,
            zorder=3,
        )
        ax.add_patch(arrow)
        ax.text(
            (x1 + x2) / 2.0,
            y + 0.18,
            f"{step_idx}. {textwrap.shorten(msg, width=42, placeholder='…')}",
            ha="center",
            va="center",
            fontsize=7.8,
            color="#0F172A",
            bbox=dict(boxstyle="round,pad=0.18", facecolor="white", edgecolor="#E2E8F0"),
            zorder=5,
        )

    if title:
        ax.set_title(title, fontsize=11.5, fontweight="bold", color=PRIMARY, pad=10)
    return _save_fig(fig, output_path)


def render_mermaid_diagram_png(mermaid_src: str, output_path: Path, title: str | None = None) -> Path:
    """Rend nativement en PNG haute résolution un diagramme Mermaid (flowchart, state, sequence)."""
    src = mermaid_src.strip()
    first = src.splitlines()[0].strip().lower() if src else ""
    if first.startswith(("statediagram-v2", "statediagram")):
        return _render_state_diagram_png(src, output_path, title)
    if first.startswith("sequencediagram"):
        return _render_sequence_diagram_png(src, output_path, title)
    return _render_flowchart_png(src, output_path, title)


def _match_table(tables: list[dict[str, Any]], *header_keywords: str) -> list[list[str]]:
    for tbl in tables:
        hdr_join = " ".join(_clean_md_inline(h).lower() for h in tbl["headers"])
        if all(kw.lower() in hdr_join for kw in header_keywords):
            return tbl["rows"]
    return []


def parse_spec_metrics(
    docs_text: dict[str, str],
    traceability: dict[str, Any] | None = None,
    audit_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Agrège les artefacts fonctionnels et techniques extraits des 3 livrables Markdown."""
    doc01 = docs_text.get("01-project-overview.md", "")
    doc02 = docs_text.get("02-functional-specifications.md", "")
    doc03 = docs_text.get("03-technical-specifications.md", "")

    t01 = parse_markdown_tables(doc01)
    t02 = parse_markdown_tables(doc02)
    t03 = parse_markdown_tables(doc03)

    # Titre projet
    project_name = "Projet"
    m_title = re.search(r"^#\s+01\s+[—-]\s+[^:]+:\s*(.+)$", doc01, re.MULTILINE)
    if m_title:
        project_name = _clean_md_inline(m_title.group(1))
    elif audit_data:
        project_name = str(audit_data.get("metadata", {}).get("project") or project_name)

    topology = "single_repo_local"
    m_topo = re.search(r"\*\*Topologie[^*]*\*\*\s*:\s*`([^`]+)`", doc01)
    if m_topo:
        topology = m_topo.group(1).strip()

    actors = _match_table(t01, "acteur")
    external_systems = _match_table(t01, "système") or _match_table(t01, "protocole")
    applications = _match_table(t01, "application")
    feat_items = _match_table(t02, "domaine", "fonctionnalit")
    permissions = _match_table(t02, "surface") or _match_table(t02, "droits")
    business_rules = _match_table(t02, "règle")
    if not business_rules:
        for tbl in t02:
            rg_only = [r for r in tbl["rows"] if r and re.match(r"^RG-\d+$", _clean_md_inline(r[0]))]
            if rg_only:
                business_rules = rg_only
                break
    tech_stack = _match_table(t03, "composant", "version") or _match_table(t03, "version")
    interfaces = (
        _match_table(t03, "type", "sécurité")
        or _match_table(t03, "type", "chemin")
        or _match_table(t03, "type", "contrat")
        or _match_table(t03, "interface")
    )
    stores = _match_table(t03, "support", "store") or _match_table(t03, "persistance") or _match_table(t03, "support")
    risks = _match_table(t03, "sévérité") or _match_table(t03, "constat")
    if not risks and audit_data:
        for f in audit_data.get("findings") or []:
            if isinstance(f, dict):
                risks.append(
                    [
                        str(f.get("finding_id") or "-"),
                        str(f.get("severity") or "medium"),
                        str(f.get("title") or "-"),
                        str(f.get("impact") or "-"),
                    ]
                )

    uc_matches = re.findall(r"^###\s+(UC-\d+)\s+[—-]\s+(.+)$", doc02, re.MULTILINE)

    # Traceability
    c_total = int((traceability or {}).get("citations_total") or 0)
    c_verified = int((traceability or {}).get("citations_verified") or 0)
    by_doc_counts: dict[str, int] = defaultdict(int)
    for item in (traceability or {}).get("citations", []):
        by_doc_counts[str(item.get("document", "autre"))] += 1

    return {
        "project_name": project_name,
        "topology": topology,
        "generated_at": str((traceability or {}).get("generated_at") or date.today().isoformat()),
        "actors": actors,
        "external_systems": external_systems,
        "applications": applications,
        "feat_items": feat_items,
        "permissions": permissions,
        "use_cases": uc_matches,
        "business_rules": business_rules,
        "tech_stack": tech_stack,
        "interfaces": interfaces,
        "stores": stores,
        "risks": risks,
        "citations_total": c_total,
        "citations_verified": c_verified,
        "citations_by_doc": dict(by_doc_counts),
        "audit_data": audit_data,
    }


def render_spec_coverage_dashboard(metrics: dict[str, Any], output_path: Path) -> Path:
    """Tableau de bord exécutif : couverture des artefacts de spécification & traçabilité code."""
    fig, (ax_left, ax_right) = plt.subplots(
        1,
        2,
        figsize=(10.6, 4.3),
        gridspec_kw={"width_ratios": [1.35, 1.0]},
    )

    labels = [
        "Fonctionnalités (FEAT)",
        "Cas d'usage (UC)",
        "Règles métier (RG)",
        "Acteurs / Clients",
        "Systèmes externes",
        "Interfaces / APIs",
        "Modèles / Stores",
        "Dettes / Risques tech.",
    ]
    counts = [
        len(metrics["feat_items"]),
        len(metrics["use_cases"]),
        len(metrics["business_rules"]),
        len(metrics["actors"]),
        len(metrics["external_systems"]),
        len(metrics["interfaces"]),
        len(metrics["stores"]),
        len(metrics["risks"]),
    ]
    colors = [PRIMARY, SECONDARY, TEAL, INDIGO, PURPLE, "#0284C7", GREEN, AMBER]

    y = np.arange(len(labels))
    bars = ax_left.barh(y, counts, color=colors, height=0.62, edgecolor="white")
    ax_left.set_yticks(y)
    ax_left.set_yticklabels(labels, fontsize=8.8, color="#1E293B")
    ax_left.invert_yaxis()
    max_c = max(counts) if counts else 1
    ax_left.set_xlim(0, max(5, int(max_c * 1.24)))
    ax_left.spines["top"].set_visible(False)
    ax_left.spines["right"].set_visible(False)
    ax_left.grid(axis="x", linestyle="--", alpha=0.32)
    ax_left.set_xlabel("Nombre d'artefacts documentés", fontsize=8.8, color=SLATE)
    ax_left.set_title("Couverture des artefacts de spécification", fontsize=10.5, fontweight="bold", color=PRIMARY, pad=8)
    for bar, val in zip(bars, counts):
        ax_left.text(val + max(0.25, max_c * 0.025), bar.get_y() + bar.get_height() / 2.0, str(val), va="center", fontsize=8.8, fontweight="bold", color=PRIMARY)

    # Panneau droit : anneau de vérification des preuves
    c_total = metrics["citations_total"]
    c_ver = metrics["citations_verified"]
    ax_right.set_aspect("equal")
    if c_total > 0:
        ratio = 100.0 * c_ver / c_total
        ring_vals = [max(c_ver, 0), max(c_total - c_ver, 0)]
        ring_colors = [GREEN if ratio >= 99.0 else AMBER, "#E2E8F0"]
        center_txt = f"{ratio:.0f} %"
        center_col = PRIMARY
    else:
        ring_vals = [1]
        ring_colors = ["#94A3B8"]
        center_txt = "N/A"
        center_col = SLATE
    ax_right.pie(
        ring_vals,
        radius=0.88,
        startangle=90,
        counterclock=False,
        colors=ring_colors,
        wedgeprops={"width": 0.24, "edgecolor": "white", "linewidth": 2},
    )
    ax_right.text(0, 0.08, center_txt, ha="center", va="center", fontsize=19, fontweight="bold", color=center_col)
    ax_right.text(0, -0.14, f"{c_ver}/{c_total} citations\nvérifiées", ha="center", va="center", fontsize=8.5, color=SLATE)

    by_doc = metrics["citations_by_doc"]
    breakdown = " · ".join(
        f"0{idx}: {by_doc.get(fname, 0)}"
        for idx, fname in enumerate(
            ("01-project-overview.md", "02-functional-specifications.md", "03-technical-specifications.md"),
            start=1,
        )
    )
    ax_right.text(0, -1.08, breakdown, ha="center", va="center", fontsize=8.0, color=SECONDARY, fontweight="bold")
    ax_right.set_title("Traçabilité code vérifiée (path:lignes)", fontsize=10.5, fontweight="bold", color=PRIMARY, pad=8)

    fig.suptitle(f"Synthèse des spécifications — {metrics['project_name']}", fontsize=12, fontweight="bold", color=PRIMARY, y=1.02)
    return _save_fig(fig, output_path)


def render_functional_capability_map(metrics: dict[str, Any], output_path: Path) -> Path | None:
    """Cartographie visuelle par domaines fonctionnels et fonctionnalités FEAT-*."""
    feat_rows = metrics["feat_items"]
    if not feat_rows:
        return None

    # Regroupement par domaine en conservant l'ordre d'apparition
    grouped: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    for row in feat_rows:
        fid = _clean_md_inline(row[0]) if len(row) > 0 else "FEAT"
        dom = _clean_md_inline(row[1]) if len(row) > 1 else "Domaine"
        fname = _clean_md_inline(row[2]) if len(row) > 2 else fid
        desc = _clean_md_inline(row[3]) if len(row) > 3 else ""
        grouped[dom].append((fid, fname, desc))

    domains = list(grouped.items())
    n_dom = len(domains)
    cols = 3 if n_dom >= 5 else max(1, min(2, n_dom))
    rows_grid = math.ceil(n_dom / cols)

    fig_w = cols * 4.5 + 0.6
    fig_h = rows_grid * 2.85 + 1.25
    fig, ax = plt.subplots(figsize=(min(14.5, fig_w), min(12.0, fig_h)))
    ax.set_xlim(0, cols * 4.5)
    ax.set_ylim(0, rows_grid * 2.9 + 0.8)
    ax.axis("off")

    top_y = rows_grid * 2.9 + 0.2
    card_w = 4.18
    card_h = 2.55

    for idx, (dom_name, items) in enumerate(domains):
        r_idx = idx // cols
        c_idx = idx % cols
        x0 = 0.16 + c_idx * 4.5
        y0 = top_y - (r_idx + 1) * 2.82

        card = patches.FancyBboxPatch(
            (x0, y0),
            card_w,
            card_h,
            boxstyle="round,pad=0.02,rounding_size=0.10",
            facecolor=BG_LIGHT,
            edgecolor=BORDER_GRAY,
            linewidth=1.3,
            zorder=2,
        )
        ax.add_patch(card)

        header = patches.FancyBboxPatch(
            (x0, y0 + card_h - 0.50),
            card_w,
            0.50,
            boxstyle="round,pad=0.01,rounding_size=0.08",
            facecolor=PRIMARY,
            edgecolor=PRIMARY,
            zorder=3,
        )
        ax.add_patch(header)
        ax.text(
            x0 + 0.16,
            y0 + card_h - 0.25,
            textwrap.shorten(dom_name, width=38, placeholder="…"),
            ha="left",
            va="center",
            fontsize=9.0,
            fontweight="bold",
            color="white",
            zorder=4,
        )

        # Affichage jusqu'à 3 FEAT par carte (titre complet wrappé si 1 carte / domaine)
        item_y = y0 + card_h - 0.80
        for fid, fname, desc in items[:3]:
            badge = patches.FancyBboxPatch(
                (x0 + 0.14, item_y - 0.14),
                0.88,
                0.28,
                boxstyle="round,pad=0.01,rounding_size=0.05",
                facecolor="#DBEAFE",
                edgecolor=SECONDARY,
                linewidth=0.8,
                zorder=3,
            )
            ax.add_patch(badge)
            ax.text(x0 + 0.58, item_y, fid, ha="center", va="center", fontsize=7.5, fontweight="bold", color=PRIMARY, zorder=4)

            if len(items) == 1:
                title_lines = textwrap.wrap(fname, width=34)[:2]
                title_txt = "\n".join(title_lines)
                ax.text(
                    x0 + 1.12,
                    item_y + (0.04 if len(title_lines) == 1 else -0.05),
                    title_txt,
                    ha="left",
                    va="center",
                    fontsize=8.2,
                    fontweight="bold",
                    color="#0F172A",
                    zorder=4,
                )
                if desc:
                    desc_short = textwrap.shorten(desc, width=185, placeholder="…")
                    wrapped_d = "\n".join(textwrap.wrap(desc_short, width=48)[:4])
                    desc_y = item_y - (0.72 if len(title_lines) == 1 else 0.86)
                    ax.text(x0 + 0.16, desc_y, wrapped_d, ha="left", va="center", fontsize=7.6, color=SLATE, zorder=4)
            else:
                title_short = textwrap.shorten(fname, width=36, placeholder="…")
                ax.text(x0 + 1.12, item_y, title_short, ha="left", va="center", fontsize=8.2, fontweight="bold", color="#0F172A", zorder=4)
            item_y -= 0.56

    ax.text(
        (cols * 4.5) / 2.0,
        top_y + 0.36,
        f"Cartographie fonctionnelle par domaines — {metrics['project_name']} "
        f"({len(feat_rows)} fonctionnalités · {len(metrics['use_cases'])} UC · {len(metrics['business_rules'])} RG)",
        ha="center",
        va="center",
        fontsize=11.0,
        fontweight="bold",
        color=PRIMARY,
    )
    return _save_fig(fig, output_path)


def _security_posture(rights_text: str) -> tuple[str, str, str, str]:
    low = rights_text.lower()
    if any(
        k in low
        for k in (
            "non authentifi",
            "sans auth",
            "aucune auth",
            "désactivé par défaut",
            "no auth",
            "anonyme",
            "permitall",
            "allowanonymous",
            "à préciser",
        )
    ):
        return "Sans auth native", "#FEE2E2", RED, DARK_RED
    if any(
        k in low
        for k in (
            "oauth",
            "jwt",
            "bearer",
            "tls",
            "hmac",
            "scope",
            "approbation",
            "preauthorize",
            "authorize",
            "hasrole",
            "authenticated",
        )
    ):
        return "Auth / Garde-fou fort", "#DCFCE7", GREEN, "#166534"
    return "Accès restreint / mixte", "#FEF3C7", AMBER, "#92400E"


def render_actor_surface_matrix(metrics: dict[str, Any], output_path: Path) -> Path | None:
    """Visualisation des acteurs, surfaces d'accès et posture de contrôle."""
    rows = metrics["permissions"] or metrics["actors"]
    if not rows:
        return None

    display = rows[:10]
    n = len(display)
    fig_h = max(3.6, n * 0.78 + 1.35)
    fig, ax = plt.subplots(figsize=(10.6, min(9.5, fig_h)))
    total_h = n * 0.92 + 1.05
    ax.set_xlim(0, 10.6)
    ax.set_ylim(0, total_h)
    ax.axis("off")

    for idx, row in enumerate(display):
        actor = textwrap.shorten(_clean_md_inline(row[0] if len(row) > 0 else "-"), width=26, placeholder="…")
        surface = textwrap.shorten(_clean_md_inline(row[1] if len(row) > 1 else "-"), width=68, placeholder="…")
        rights = textwrap.shorten(_clean_md_inline(row[2] if len(row) > 2 else "-"), width=72, placeholder="…")
        posture_lbl, p_bg, p_border, p_txt = _security_posture(rights + " " + surface)

        cy = total_h - 0.95 - idx * 0.90
        # Fond de ligne
        ax.add_patch(
            patches.FancyBboxPatch(
                (0.15, cy - 0.34),
                10.3,
                0.68,
                boxstyle="round,pad=0.01,rounding_size=0.08",
                facecolor=BG_LIGHT,
                edgecolor=BORDER_GRAY,
                linewidth=1.0,
                zorder=1,
            )
        )
        # Badge acteur
        ax.add_patch(
            patches.FancyBboxPatch(
                (0.28, cy - 0.24),
                2.55,
                0.48,
                boxstyle="round,pad=0.01,rounding_size=0.07",
                facecolor=PRIMARY,
                edgecolor=PRIMARY,
                zorder=2,
            )
        )
        ax.text(1.55, cy, actor, ha="center", va="center", fontsize=8.3, fontweight="bold", color="white", zorder=3)

        # Pilule posture
        ax.add_patch(
            patches.FancyBboxPatch(
                (3.00, cy - 0.22),
                2.05,
                0.44,
                boxstyle="round,pad=0.01,rounding_size=0.07",
                facecolor=p_bg,
                edgecolor=p_border,
                linewidth=1.1,
                zorder=2,
            )
        )
        ax.text(4.02, cy, posture_lbl, ha="center", va="center", fontsize=7.8, fontweight="bold", color=p_txt, zorder=3)

        # Surface + droits
        ax.text(5.25, cy + 0.12, f"Surface : {surface}", ha="left", va="center", fontsize=8.0, fontweight="bold", color="#0F172A", zorder=3)
        ax.text(5.25, cy - 0.14, rights, ha="left", va="center", fontsize=7.6, color=SLATE, zorder=3)

    ax.text(
        5.3,
        total_h - 0.26,
        f"Matrice Acteurs, Surfaces & Posture de Sécurité — {metrics['project_name']}",
        ha="center",
        va="center",
        fontsize=11.0,
        fontweight="bold",
        color=PRIMARY,
    )
    return _save_fig(fig, output_path)


def render_tech_landscape(metrics: dict[str, Any], output_path: Path) -> Path | None:
    """Paysage technique : empreinte stack/persistance & sévérité des dettes techniques."""
    stack = metrics["tech_stack"]
    stores = metrics["stores"]
    risks = metrics["risks"]
    if not (stack or stores or risks):
        return None

    fig, (ax_l, ax_r) = plt.subplots(1, 2, figsize=(10.6, 4.1), gridspec_kw={"width_ratios": [1.15, 1.0]})

    # Panneau gauche : synthèse des couches techniques recensées
    l_labels = ["Apps / Services", "Stack & Libs", "Interfaces / APIs", "Supports données"]
    l_vals = [
        len(metrics["applications"]),
        len(stack),
        len(metrics["interfaces"]),
        len(stores),
    ]
    l_cols = [PRIMARY, SECONDARY, "#0284C7", TEAL]
    y_l = np.arange(len(l_labels))
    bars_l = ax_l.barh(y_l, l_vals, color=l_cols, height=0.58, edgecolor="white")
    ax_l.set_yticks(y_l)
    ax_l.set_yticklabels(l_labels, fontsize=8.8, color="#1E293B")
    ax_l.invert_yaxis()
    from matplotlib.ticker import MaxNLocator

    ax_l.set_xlim(0, max(4, int(max(l_vals or [1]) * 1.28)))
    ax_l.xaxis.set_major_locator(MaxNLocator(integer=True))
    ax_l.spines["top"].set_visible(False)
    ax_l.spines["right"].set_visible(False)
    ax_l.grid(axis="x", linestyle="--", alpha=0.3)
    ax_l.set_title("Empreinte des composants & contrats", fontsize=10.5, fontweight="bold", color=PRIMARY, pad=8)
    for bar, v in zip(bars_l, l_vals):
        ax_l.text(v + 0.2, bar.get_y() + bar.get_height() / 2.0, str(v), va="center", fontsize=8.8, fontweight="bold", color=PRIMARY)

    # Panneau droit : répartition des dettes/risques techniques par sévérité
    sev_buckets: dict[str, list[str]] = {"critical": [], "high": [], "medium": [], "low": []}
    for row in risks:
        rid = _clean_md_inline(row[0] if len(row) > 0 else "")
        sev_raw = _clean_md_inline(row[1] if len(row) > 1 else "").lower()
        if "crit" in sev_raw:
            sev_buckets["critical"].append(rid)
        elif "high" in sev_raw or "élev" in sev_raw or "elev" in sev_raw:
            sev_buckets["high"].append(rid)
        elif "med" in sev_raw or "moy" in sev_raw:
            sev_buckets["medium"].append(rid)
        else:
            sev_buckets["low"].append(rid)

    sev_labels = ["Critique", "Élevée", "Moyenne", "Faible / Info"]
    sev_keys = ["critical", "high", "medium", "low"]
    sev_cols = [DARK_RED, RED, AMBER, "#64748B"]
    sev_vals = [len(sev_buckets[k]) for k in sev_keys]

    ax_r.set_title("Dettes & risques techniques par sévérité", fontsize=10.5, fontweight="bold", color=PRIMARY, pad=8)
    if sum(sev_vals) == 0:
        ax_r.axis("off")
        ax_r.add_patch(
            patches.FancyBboxPatch(
                (0.06, 0.22),
                0.88,
                0.56,
                boxstyle="round,pad=0.02,rounding_size=0.06",
                facecolor=BG_LIGHT,
                edgecolor=BORDER_GRAY,
                linewidth=1.2,
                transform=ax_r.transAxes,
            )
        )
        ax_r.text(
            0.50,
            0.54,
            "Aucune dette technique consolidée",
            ha="center",
            va="center",
            fontsize=9.5,
            fontweight="bold",
            color=PRIMARY,
            transform=ax_r.transAxes,
        )
        ax_r.text(
            0.50,
            0.39,
            "(coupler un fichier audit-results.json)",
            ha="center",
            va="center",
            fontsize=8.2,
            color=SLATE,
            transform=ax_r.transAxes,
        )
    else:
        y_r = np.arange(len(sev_labels))
        bars_r = ax_r.barh(y_r, sev_vals, color=sev_cols, height=0.55, edgecolor="white")
        ax_r.set_yticks(y_r)
        ax_r.set_yticklabels(sev_labels, fontsize=8.8, color="#1E293B")
        ax_r.invert_yaxis()
        ax_r.set_xlim(0, max(3, int(max(sev_vals) * 1.45)))
        ax_r.xaxis.set_major_locator(MaxNLocator(integer=True))
        ax_r.spines["top"].set_visible(False)
        ax_r.spines["right"].set_visible(False)
        ax_r.grid(axis="x", linestyle="--", alpha=0.3)
        for bar, k, v in zip(bars_r, sev_keys, sev_vals):
            ids_txt = ", ".join(sev_buckets[k][:4])
            suffix = f" ({ids_txt})" if ids_txt else ""
            ax_r.text(v + 0.12, bar.get_y() + bar.get_height() / 2.0, f"{v}{suffix}", va="center", fontsize=8.2, fontweight="bold", color="#1E293B")

    fig.suptitle(f"Paysage technique & dettes — {metrics['project_name']}", fontsize=12, fontweight="bold", color=PRIMARY, y=1.02)
    return _save_fig(fig, output_path)


def generate_spec_visuals(
    docs_text: dict[str, str],
    traceability: dict[str, Any] | None,
    output_dir: Path,
    audit_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Génère les 4 graphiques analytiques + le rendu PNG de tous les blocs Mermaid."""
    figures_dir = Path(output_dir) / "figures"
    figures_dir.mkdir(parents=True, exist_ok=True)

    metrics = parse_spec_metrics(docs_text, traceability=traceability, audit_data=audit_data)
    charts: dict[str, Path] = {}

    dash = render_spec_coverage_dashboard(metrics, figures_dir / "spec-coverage-dashboard.png")
    charts["coverage_dashboard"] = dash

    fmap = render_functional_capability_map(metrics, figures_dir / "functional-map.png")
    if fmap is not None:
        charts["functional_map"] = fmap

    amat = render_actor_surface_matrix(metrics, figures_dir / "actor-surface-matrix.png")
    if amat is not None:
        charts["actor_surface_matrix"] = amat

    tlands = render_tech_landscape(metrics, figures_dir / "tech-landscape.png")
    if tlands is not None:
        charts["tech_landscape"] = tlands

    mermaid_figures: list[dict[str, Any]] = []
    for doc_idx, fname in enumerate(
        ("01-project-overview.md", "02-functional-specifications.md", "03-technical-specifications.md"),
        start=1,
    ):
        md_src = docs_text.get(fname, "")
        for blk in extract_mermaid_blocks(md_src):
            out_png = figures_dir / f"mermaid-doc0{doc_idx}-{blk['index']:02d}.png"
            render_mermaid_diagram_png(
                blk["source"],
                out_png,
                title=f"{blk['section_title']} — {metrics['project_name']}",
            )
            mermaid_figures.append(
                {
                    "document": fname,
                    "index": blk["index"],
                    "section_title": blk["section_title"],
                    "diagram_type": blk["diagram_type"],
                    "path": out_png,
                }
            )

    return {
        "figures_dir": figures_dir,
        "metrics": metrics,
        "charts": charts,
        "mermaid_figures": mermaid_figures,
    }
