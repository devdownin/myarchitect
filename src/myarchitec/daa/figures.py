"""Figures du DAA, dessinées à partir des mêmes sources Mermaid que ``daa.md`` : PNG à taille d'impression ou SVG.

Tout est exprimé en points : une police de 9 pt dans la figure fait 9 pt sur la page. Un nom n'est jamais
tronqué. Quand un schéma ne tient pas lisiblement, il est simplifié (attributs, puis matrice), jamais rétréci.
Un chemin en ``.svg`` donne la version écran : la page défile, le schéma garde donc tous ses attributs.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from functools import lru_cache
import html
from pathlib import Path
import re
from typing import Any

import matplotlib

matplotlib.use("Agg")
from matplotlib.figure import Figure  # noqa: E402
from matplotlib.font_manager import FontProperties  # noqa: E402
from matplotlib.patches import FancyBboxPatch, Polygon, Rectangle  # noqa: E402
from matplotlib.path import Path as MplPath  # noqa: E402
from matplotlib.patches import PathPatch  # noqa: E402
from matplotlib.textpath import text_to_path  # noqa: E402

from myarchitec.common.visual_theme import (  # noqa: E402
    BG_LIGHT, BORDER_GRAY, CYCLE_RED, FONT_SANS, MODULE_BG, PRIMARY, ROLES, ROLES_FR, SECONDARY, SLATE, css_color,
)

DPI = 240
CM = 72 / 2.54
# Zone laissée à une figure, titres et légende déduits.
PORTRAIT = (16.8 * CM, 20.0 * CM)
LANDSCAPE = (25.6 * CM, 12.4 * CM)
SCREEN = (1100.0, 1430.0)
PX = 1.45  # pixels par point à l'écran : le texte y fait 13 px
FONT = 9.0
NOTE = 8.4
MIN_SCALE = 0.96  # soit 8 pt imprimés au plus petit
OVERVIEW_SCALE = 0.72  # vue d'ensemble : les noms restent à 6,5 pt, le détail suit dans les figures partagées
LINE = 1.45
LABEL_W = 96.0  # largeur du texte d'un lien avant retour à la ligne
MAX_ARROWS = 28  # au-delà, des flèches ne se suivent plus à l'œil : matrice
# La mesure et le dessin utilisent la même police, livrée avec le paquet.
_FAMILY = FONT_SANS
_BOLD = FontProperties(family=_FAMILY, weight="bold")
_REGULAR = FontProperties(family=_FAMILY)


@dataclass(frozen=True)
class RenderedFigure:
    path: Path
    landscape: bool
    note: str = ""
    height: float = 0.0  # en points, une fois imprimée
    matrix: bool = False


@lru_cache(maxsize=16384)
def text_width(text: str, size: float = FONT, bold: bool = False) -> float:
    """Largeur réelle du texte, en points, avec la police effectivement utilisée."""
    if not text:
        return 0.0
    probe = f"|{text}|"  # les espaces de bord n'ont pas d'emprise mesurable
    prop = _BOLD if bold else _REGULAR
    wide, bars = (text_to_path.get_text_width_height_descent(s, prop, False)[0] for s in (probe, "||"))
    return float(wide - bars) * size / prop.get_size_in_points()


def split_name(name: str, width: float, size: float = FONT, bold: bool = True) -> list[str]:
    """Coupe un identifiant entre ses mots (``OrderItemService``, ``a.b.c``) sans rien en retirer."""
    parts = re.findall(r"[^\s._/-]*?[a-z0-9)](?=[A-Z])|[^\s._/-]+[\s._/-]*|[\s._/-]+", name) or [name]
    lines, cur = [], ""
    for p in parts:
        while text_width(p, size, bold) > width and len(p) > 4:  # mot seul plus large que la boîte
            cut = max(4, int(len(p) * width / text_width(p, size, bold)))
            lines, cur, p = [*lines, *([cur] if cur else []), p[:cut]], "", p[cut:]
        if cur and text_width(cur + p, size, bold) > width:
            lines.append(cur)
            cur = p
        else:
            cur += p
    return [*lines, cur] if cur else lines


class Canvas:
    """Repère en points, origine en haut à gauche."""

    def __init__(self, width: float, height: float) -> None:
        self.w, self.h = width, height
        self.fig = Figure(figsize=(width / 72, height / 72), dpi=DPI)
        self.ax = self.fig.add_axes((0, 0, 1, 1))
        self.ax.set_xlim(0, width)
        self.ax.set_ylim(height, 0)
        self.ax.axis("off")

    def text(self, x: float, y: float, s: str, size: float = FONT, bold: bool = False, color: str = "#0F172A",
             ha: str = "center", halo: bool = False, rotation: float = 0) -> None:
        box = {"boxstyle": "square,pad=0.12", "facecolor": "white", "edgecolor": "none"} if halo else None
        self.ax.text(x, y, s.replace("$", r"\$"), fontsize=size, family=_FAMILY,
                     fontweight="bold" if bold else "normal", color=color, ha=ha, va="center", bbox=box, zorder=6,
                     rotation=rotation)

    def rect(self, x: float, y: float, w: float, h: float, fill: str, edge: str = SECONDARY, lw: float = 0.8, z: int = 4,
             r: float = 0, dashed: bool = False) -> None:
        style: dict[str, Any] = {"facecolor": fill, "edgecolor": edge, "linewidth": lw, "zorder": z, "linestyle": (0, (3, 2)) if dashed else "-"}
        self.ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle=f"round,pad=0,rounding_size={r}", **style) if r else Rectangle((x, y), w, h, **style))

    def line(self, pts: list[tuple[float, float]], color: str = SECONDARY, lw: float = 0.9, dashed: bool = False, z: int = 2) -> None:
        self.ax.add_patch(PathPatch(MplPath(pts), facecolor="none", edgecolor=color, linewidth=lw, zorder=z,
                                    linestyle=(0, (3, 2)) if dashed else "-"))

    def arrow(self, x: float, y: float, dx: int, color: str = SECONDARY, hollow: bool = False, z: int = 5) -> None:
        """Pointe horizontale en ``(x, y)``, tournée vers ``dx``."""
        self.ax.add_patch(Polygon([(x, y), (x - dx * 6, y - 3), (x - dx * 6, y + 3)], closed=True, zorder=z,
                                  facecolor="white" if hollow else color, edgecolor=color, linewidth=0.8))

    def curve(self, pts: list[tuple[float, float]], color: str, dashed: bool = False) -> None:
        """Passe par ``pts`` : droite à hauteur égale, courbe sinon."""
        verts, codes = [pts[0]], [MplPath.MOVETO]
        for p, q in zip(pts, pts[1:], strict=False):
            steps = _steps(p, q)
            verts += steps
            codes += [MplPath.LINETO if len(steps) == 1 else MplPath.CURVE4] * len(steps)
        self.ax.add_patch(PathPatch(MplPath(verts, codes), facecolor="none", edgecolor=color, linewidth=0.9, zorder=2,
                                    linestyle=(0, (3, 2)) if dashed else "-"))

    def group(self, kind: str, *names: str, title: str = "", attrs: str = "") -> Any:
        """Regroupe un élément du schéma ; sans effet dans une image."""
        return nullcontext()

    def save(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.fig.savefig(str(path), dpi=DPI, facecolor="white", metadata={"Software": None})
        return path


def _steps(p: tuple[float, float], q: tuple[float, float]) -> list[tuple[float, float]]:
    if abs(p[1] - q[1]) < 0.5:
        return [q]
    m = (p[0] + q[0]) / 2
    return [(m, p[1]), (m, q[1]), q]


class _SvgCanvas:
    """Même repère que ``Canvas``, en SVG : texte sélectionnable, éléments nommés pour la mise en évidence."""

    def __init__(self, width: float, height: float) -> None:
        self.w, self.h = width, height
        self.out: list[str] = []

    def text(self, x: float, y: float, s: str, size: float = FONT, bold: bool = False, color: str = "#0F172A",
             ha: str = "center", halo: bool = False, rotation: float = 0) -> None:
        if not s.strip():
            return
        s = s.rstrip()
        w = text_width(s, size, bold)
        if halo:
            left = x - {"left": 0, "center": w / 2, "right": w}[ha]
            self.out.append(f'<rect x="{left - 1:.1f}" y="{y - size * 0.62:.1f}" width="{w + 2:.1f}" height="{size * 1.24:.1f}" fill="{css_color("#FFFFFF")}"/>')
        # ``textLength`` : la largeur mesurée est tenue même si la police du poste diffère.
        anchor = {"left": "start", "center": "middle", "right": "end"}[ha]
        self.out.append(f'<text x="{x:.1f}" y="{y + size * 0.35:.1f}" font-size="{size:g}" text-anchor="{anchor}" fill="{css_color(color)}"'
                        + (' font-weight="700"' if bold else "") + f' textLength="{w:.1f}" lengthAdjust="spacingAndGlyphs"'
                        + f' xml:space="preserve">{html.escape(s)}</text>')

    def rect(self, x: float, y: float, w: float, h: float, fill: str, edge: str = SECONDARY, lw: float = 0.8, z: int = 4,
             r: float = 0, dashed: bool = False) -> None:
        self.out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}"' + (f' rx="{r:g}"' if r else "")
                        + f' fill="{css_color(fill)}" stroke="{css_color(edge)}" stroke-width="{lw:g}"' + (' stroke-dasharray="3 2"' if dashed else "") + "/>")

    def line(self, pts: list[tuple[float, float]], color: str = SECONDARY, lw: float = 0.9, dashed: bool = False, z: int = 2) -> None:
        self._path("M" + "L".join(f"{x:.1f} {y:.1f}" for x, y in pts), color, lw, dashed)

    def curve(self, pts: list[tuple[float, float]], color: str, dashed: bool = False) -> None:
        d = f"M{pts[0][0]:.1f} {pts[0][1]:.1f}"
        for p, q in zip(pts, pts[1:], strict=False):
            steps = _steps(p, q)
            d += ("L" if len(steps) == 1 else "C") + " ".join(f"{x:.1f} {y:.1f}" for x, y in steps)
        self._path(d, color, 0.9, dashed)

    def _path(self, d: str, color: str, lw: float, dashed: bool) -> None:
        dash = ' stroke-dasharray="3 2"' if dashed else ""
        self.out.append(f'<path d="{d}" fill="none" stroke="{css_color(color)}" stroke-width="{lw:g}"{dash}/>')

    def arrow(self, x: float, y: float, dx: int, color: str = SECONDARY, hollow: bool = False, z: int = 5) -> None:
        self.out.append(f'<path d="M{x:.1f} {y:.1f}L{x - dx * 6:.1f} {y - 3:.1f}L{x - dx * 6:.1f} {y + 3:.1f}Z" '
                        f'fill="{css_color("#FFFFFF" if hollow else color)}" stroke="{css_color(color)}" stroke-width="0.8"/>')

    @contextmanager
    def group(self, kind: str, *names: str, title: str = "", attrs: str = "") -> Iterator[None]:
        attrs = (" " + attrs if attrs else "") + "".join(f' data-{k}="{html.escape(n, quote=True)}"' for k, n in zip(("a", "b"), names, strict=False))
        self.out.append(f'<g class="{kind}"{attrs}>' + (f"<title>{html.escape(title)}</title>" if title else ""))
        yield
        self.out.append("</g>")

    def save(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.markup() + "\n", encoding="utf-8")
        return path

    def markup(self) -> str:
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w:.1f} {self.h:.1f}" width="{self.w * PX:.0f}" '
                f'height="{self.h * PX:.0f}" font-family="Inter, Segoe UI, Arial, sans-serif">' + "".join(self.out) + "</svg>")


def _is_screen(path: Path | None) -> bool:
    return path is not None and path.suffix == ".svg"


def _canvas(path: Path, width: float, height: float) -> Canvas | _SvgCanvas:
    return _SvgCanvas(width, height) if _is_screen(path) else Canvas(width, height)


# --- Schéma en couches -------------------------------------------------------------------------------------


@dataclass
class _Node:
    id: str
    title: str
    rows: list[tuple[str, str]] = field(default_factory=list)
    w: float = 0
    h: float = 0
    x: float = 0
    y: float = 0
    rank: int = 0
    note: list[str] = field(default_factory=list)  # sous le titre, en petit
    colors: tuple[str, str, str] = (MODULE_BG, SECONDARY, PRIMARY)  # fond, bord, texte
    dashed: bool = False  # à confirmer, ou hors du système
    attrs: str = ""  # attributs du groupe, dans un SVG
    full: str = ""  # nom complet, quand le titre est abrégé


@dataclass(frozen=True)
class _Edge:
    source: str
    target: str
    label: str = ""
    start: str = ""
    end: str = ""
    kind: str = "arrow"  # arrow | soft (pointillé) | cycle | relation | inherit


def _ranks(ids: list[str], edges: list[_Edge]) -> dict[str, int]:
    """Couche de chaque nœud ; les arêtes qui ferment un cycle sont ignorées pour le classement."""
    out: dict[str, list[str]] = defaultdict(list)
    for e in edges:
        if e.source != e.target and e.target not in out[e.source]:
            out[e.source].append(e.target)
    state: dict[str, int] = {}
    order: list[str] = []
    forward: set[tuple[str, str]] = set()
    for root in ids:
        if root in state:
            continue
        state[root] = 1
        stack = [(root, iter(out[root]))]
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                state[node] = 2
                order.append(node)
                stack.pop()
            elif state.get(nxt) != 1:
                forward.add((node, nxt))
                if nxt not in state:
                    state[nxt] = 1
                    stack.append((nxt, iter(out[nxt])))
    rank = dict.fromkeys(ids, 0)
    for n in reversed(order):
        for t in out[n]:
            if (n, t) in forward:
                rank[t] = max(rank[t], rank[n] + 1)
    # Une source est rapprochée de ce qu'elle utilise : flèches plus courtes.
    incoming = {t for _s, t in forward}
    for n in ids:
        targets = [rank[t] for t in out[n] if (n, t) in forward]
        if targets and n not in incoming:
            rank[n] = min(targets) - 1
    return rank


def _layered(nodes: list[_Node], edges: list[_Edge], gap_x: float, gap_y: float, max_h: float, labels: bool = False) -> tuple[float, float, dict[_Edge, list[float]]]:
    """Place les nœuds en colonnes ; rend la taille et, par arête, l'ordonnée de passage dans chaque colonne traversée."""
    by_id = {n.id: n for n in nodes}
    linked = {x for e in edges if e.source != e.target for x in (e.source, e.target)}
    body = [n for n in nodes if n.id in linked]
    alone = [n for n in nodes if n.id not in linked]
    rank = _ranks([n.id for n in body], edges)
    for n in body:
        n.rank = rank[n.id]
    # Une arête longue réserve un couloir dans chaque colonne traversée : elle ne passe jamais derrière une boîte.
    columns: dict[int, list[str]] = defaultdict(list)
    for n in body:
        columns[n.rank].append(n.id)
    chains: dict[_Edge, list[str]] = {}
    near: dict[str, list[str]] = defaultdict(list)
    for i, e in enumerate(edges):
        if e.source == e.target:
            continue
        a, b = sorted((e.source, e.target), key=lambda x: rank[x])
        chain = [a, *(f"\0{i}:{r}" for r in range(rank[a] + 1, rank[b])), b]
        for r, d in zip(range(rank[a] + 1, rank[b]), chain[1:-1], strict=True):
            columns[r].append(d)
        chains[e] = chain
        for u, v in zip(chain, chain[1:], strict=False):
            near[u].append(v)
            near[v].append(u)

    def height(i: str) -> float:
        return by_id[i].h if i in by_id else 5.0

    pos: dict[str, float] = {}

    def place(col: list[str]) -> None:
        y = 0.0
        for i in col:
            pos[i] = y + height(i) / 2
            y += height(i) + (gap_y if i in by_id else gap_y / 2)
        for i in col:
            pos[i] -= y / 2

    keys = sorted(columns)
    for r in keys:
        place(columns[r])
    for sweep in range(24):
        for r in keys if sweep % 2 == 0 else reversed(keys):
            side = {i for q in ((r - 1,) if sweep % 2 == 0 else (r + 1,)) for i in columns.get(q, [])} if sweep < 20 else set(pos)
            bary = {i: (sum(pos[j] for j in js) / len(js) if (js := [j for j in near[i] if j in side]) else pos[i]) for i in columns[r]}
            columns[r].sort(key=lambda i: bary[i])
            place(columns[r])
    # Rapproche chaque nœud de ses voisins sans chevauchement ni changement d'ordre.
    for _ in range(12):
        for r in keys:
            col = columns[r]
            want = [sum(pos[j] for j in near[i]) / len(near[i]) if near[i] else pos[i] for i in col]
            low: list[float] = []
            for k, i in enumerate(col):
                need = low[-1] + (height(col[k - 1]) + height(i)) / 2 + gap_y * (1 if i in by_id and col[k - 1] in by_id else 0.6) if k else want[k]
                low.append(max(want[k], need))
            shift = sum(w - v for w, v in zip(want, low, strict=True)) / len(col)
            for i, v in zip(col, low, strict=True):
                pos[i] = v + shift
    # Bande vide sur toute la largeur, entre deux groupes sans lien : resserrée.
    end = shift = 0.0
    for k, i in enumerate(sorted(pos, key=lambda i: pos[i] - height(i) / 2)):
        start = pos[i] - height(i) / 2
        if k and start - end > gap_y * 1.4:
            shift += start - end - gap_y * 1.4
        end = max(end, pos[i] + height(i) / 2) if k else pos[i] + height(i) / 2
        pos[i] -= shift
    top = min((pos[i] - height(i) / 2 for i in pos), default=0.0)
    # L'intervalle qui suit une colonne s'élargit au texte des liens qui y partent.
    room: dict[int, float] = defaultdict(lambda: gap_x)
    for e in edges if labels else []:
        if e.label and e.source != e.target:
            r = rank[e.source] - (rank[e.target] < rank[e.source])
            room[r] = max(room[r], label_size(e.label)[1] + 26)
    x = bottom = last = 0.0
    col_x: dict[int, tuple[float, float]] = {}
    for r in keys:
        w = max((by_id[i].w for i in columns[r] if i in by_id), default=10.0)
        col_x[r] = (x, w)
        for i in columns[r]:
            pos[i] -= top
            bottom = max(bottom, pos[i] + height(i) / 2)
            if i in by_id:
                by_id[i].x, by_id[i].y = x + (w - by_id[i].w) / 2, pos[i] - height(i) / 2
        last = room[r]
        x += w + last
    width = max(0.0, x - last)
    # Nœuds sans lien : sous le schéma, en lignes.
    if alone:
        limit = max(width, max(n.w for n in alone), PORTRAIT[0] if not body or bottom < max_h * 0.7 else 0)
        cx, cy, row_h = 0.0, bottom + (gap_y * 1.6 if body else 0), 0.0
        for n in sorted(alone, key=lambda n: -n.h):
            if cx and cx + n.w > limit:
                cx, cy, row_h = 0.0, cy + row_h + gap_y, 0.0
            n.x, n.y = cx, cy
            cx += n.w + gap_y
            row_h = max(row_h, n.h)
            width = max(width, cx - gap_y)
        bottom = cy + row_h
    tracks = {e: [pos[i] for i in c] if c[0] == e.source else [pos[i] for i in reversed(c)] for e, c in chains.items()}
    for n in nodes:
        n.rank = rank.get(n.id, 0)
    _layered.columns = col_x  # type: ignore[attr-defined]
    return width, bottom, tracks


def _ports(nodes: dict[str, _Node], edges: list[_Edge], tracks: dict[_Edge, list[float]]) -> dict[tuple[_Edge, str], tuple[float, float, int]]:
    """Point d'attache de chaque bout d'arête, réparti sur le côté de la boîte dans l'ordre des voisins."""
    sides: dict[tuple[str, int], list[tuple[float, _Edge, str]]] = defaultdict(list)
    for e in edges:
        if e.source == e.target:
            continue
        a, b, t = nodes[e.source], nodes[e.target], tracks[e]
        d = 1 if b.rank > a.rank else -1
        sides[(a.id, d)].append((t[1], e, "s"))
        sides[(b.id, -d)].append((t[-2], e, "t"))
    out = {}
    for (nid, d), items in sides.items():
        n = nodes[nid]
        items.sort(key=lambda x: x[0])
        for k, (_y, e, end) in enumerate(items):
            out[(e, end)] = (n.x + (n.w if d > 0 else 0), n.y + n.h * (k + 1) / (len(items) + 1), d)
    return out


def _draw_layered(nodes: list[_Node], edges: list[_Edge], path: Path | None, *, gap_x: float, only_landscape: bool = False,
                  screen: bool = False, force: bool = False, only_portrait: bool = False, legend: str = "", labels: bool = False,
                  min_scale: float = MIN_SCALE) -> RenderedFigure | None:
    """Dessine le schéma si une orientation l'accueille sans descendre sous la taille lisible ; sans ``path``, vérifie seulement.

    À l'écran, la figure garde sa taille ; ``force`` accepte celle qui dépasse la zone prévue. ``labels`` écrit le texte des liens.
    """
    # La boîte grandit avec ses liens, pour que chacun garde son point d'attache et sa cardinalité lisible.
    for n in nodes:
        links = max(sum(e.source == n.id for e in edges), sum(e.target == n.id for e in edges))
        n.h = max(n.h, links * (8.0 if edges[0].kind in ("arrow", "soft", "cycle") and not labels else 10.5) + 4) if links else n.h
    width, height, tracks = _layered(nodes, edges, gap_x, 13.0, PORTRAIT[1], labels)
    columns: dict[int, tuple[float, float]] = _layered.columns  # type: ignore[attr-defined]
    pad = 8.0
    loops = any(e.source == e.target for e in edges)
    full = (width + 2 * pad + (26 if loops else 0), height + 2 * pad + (10 if loops else 0))
    keys = _legend_rows(nodes, edges, legend, max(full[0], 260.0) - 2 * pad) if legend else []
    body = full[1]
    full = (max(full[0], 260.0) if keys else full[0], full[1] + len(keys) * 15 + (6 if keys else 0))
    fits = {ls: min(1.0, page[0] / full[0], page[1] / full[1]) for ls, page in ((False, PORTRAIT), (True, LANDSCAPE))}
    landscape = only_landscape or not only_portrait and fits[False] < 1.0 and fits[True] > fits[False] + 0.05
    if screen:
        landscape = False
        fits[landscape] = 1.0 if force or full[0] <= SCREEN[0] and full[1] <= SCREEN[1] else 0.0
    if fits[landscape] < min_scale and not force:
        return None
    if path is None:
        return RenderedFigure(Path(), landscape)
    c = _canvas(path, *full)
    scale = fits[landscape]
    by_id = {n.id: n for n in nodes}
    for n in nodes:
        n.x += pad
        n.y += pad + (10 if loops else 0)
    tracks = {e: [y + pad + (10 if loops else 0) for y in t] for e, t in tracks.items()}
    ports = _ports(by_id, edges, tracks)
    names = {n.id: n.title.replace("\n", "") for n in nodes}
    routes: list[tuple[str, list[tuple[float, float]]]] = []
    for e in edges:
        with c.group("edge", names[e.source], names[e.target], title=f"{names[e.source]} → {names[e.target]}"
                     + (f" : {e.label}" if e.label else "")):
            color = {"inherit": SLATE, "cycle": CYCLE_RED}.get(e.kind, SECONDARY)
            if e.source == e.target:
                n = by_id[e.source]
                x, y = n.x + n.w, n.y + 9
                c.line([(x, y), (x + 14, y), (x + 14, n.y - 8), (x - 18, n.y - 8), (x - 18, n.y)], color)
                c.text(x + 3, y + 6, e.label if labels else e.end, NOTE, color=SLATE, ha="left")
                c.text(x - 21, n.y - 5, e.start, NOTE, color=SLATE, ha="right")
                continue
            (sx, sy, sd), (tx, ty, td) = ports[(e, "s")], ports[(e, "t")]
            lo, hi = sorted((by_id[e.source].rank, by_id[e.target].rank))
            mids = [r for r in range(lo + 1, hi)]
            pts = [(sx, sy)]
            for r, y in zip(mids if sd > 0 else reversed(mids), tracks[e][1:-1], strict=True):
                cx, cw = columns[r]
                span = [(cx + pad, y), (cx + cw + pad, y)]
                pts += span if sd > 0 else span[::-1]
            pts.append((tx, ty))
            c.curve(pts, color, dashed=e.kind in ("inherit", "soft"))
            if labels and e.label:
                routes.append((e.label, pts))
            if e.kind in ("arrow", "soft", "cycle"):
                c.arrow(tx, ty, -td, color)
            elif e.kind == "inherit":
                c.arrow(sx, sy, -sd, color, hollow=True)
            else:
                for (x, y, d), s in (((sx, sy, sd), e.start), ((tx, ty, td), e.end)):
                    c.text(x + d * 3, y - 5.4, s, NOTE, bold=True, color=PRIMARY, ha="left" if d > 0 else "right", halo=True)
    _edge_labels(c, routes)
    for n in nodes:
        with c.group("node", names[n.id], title=n.full if n.full != names[n.id] else "", attrs=n.attrs):
            head = FONT * LINE + 5
            titles = n.title.split("\n")
            fill, edge, ink = n.colors
            c.rect(n.x, n.y, n.w, n.h, "#FFFFFF" if n.rows else fill, SECONDARY if n.rows else edge, r=0 if n.rows else 4, dashed=n.dashed)
            if n.rows:
                c.rect(n.x, n.y, n.w, head, MODULE_BG, SECONDARY)
                c.text(n.x + n.w / 2, n.y + head / 2, n.title, bold=True, color=PRIMARY)
                for k, (left, right) in enumerate(n.rows):
                    y = n.y + head + 3 + FONT * LINE * (k + 0.5)
                    c.text(n.x + 5, y, left, ha="left", bold=right.endswith("PK"))
                    c.text(n.x + n.w - 5, y, right, NOTE, ha="right", color=SLATE)
            else:
                y = n.y + n.h / 2 - (len(titles) * FONT + len(n.note) * NOTE) * LINE / 2
                for size, bold, group in ((FONT, True, titles), (NOTE, False, n.note)):
                    for s in group:
                        c.text(n.x + n.w / 2, y + size * LINE / 2, s, size, bold=bold, color=ink)
                        y += size * LINE
    for k, row in enumerate(keys):
        x, y = pad, body + 4 + 15 * (k + 0.5)
        for role, label, w in row:
            if role in ROLES:
                c.rect(x, y - 4.5, 9, 9, ROLES[role][0], ROLES[role][1], r=2, dashed=role == "link")
            elif role:
                c.line([(x, y), (x + 16, y)], CYCLE_RED if role == "cycle-line" else SECONDARY, 1.2, dashed=role == "soft")
            c.text(x + (0 if not role else 13 if role in ROLES else 20), y, label, NOTE, color=SLATE, ha="left")
            x += w
    out = c.save(path)
    set_print_width(out, full[0] * scale)
    return RenderedFigure(out, landscape, height=full[1] * scale)


def label_size(label: str) -> tuple[list[str], float]:
    """Lignes du texte d'un lien, et leur largeur."""
    lines = [s.strip() for s in split_name(label, LABEL_W, NOTE, bold=False)]
    return lines, max(text_width(s, NOTE) for s in lines)


def _edge_labels(c: Canvas | _SvgCanvas, routes: list[tuple[str, list[tuple[float, float]]]]) -> None:
    """Écrit le texte de chaque lien dans l'intervalle d'où il part, décalé le long du trait s'il en couvre un autre."""
    placed: list[tuple[float, float, float, float]] = []
    for label, pts in routes:
        lines, width = label_size(label)
        w, h = width / 2 + 1, len(lines) * NOTE * 1.3 / 2
        (x0, y0), (x1, y1) = pts[:2]
        spots = [(x0 + (x1 - x0) * (1.5 * t * (1 - t) + t**3), y0 + (y1 - y0) * (3 * t * t - 2 * t**3)) for t in (0.5, 0.42, 0.58, 0.34, 0.66)]
        hits = [sum(abs(x - a) < w + b and abs(y - d) < h + e for a, d, b, e in placed) for x, y in spots]
        x, y = spots[hits.index(min(hits))]
        placed.append((x, y, w, h))
        for k, s in enumerate(lines):
            c.text(x, y + (k - (len(lines) - 1) / 2) * NOTE * 1.3, s, NOTE, color=SLATE, halo=True)


def _legend_rows(nodes: list[_Node], edges: list[_Edge], legend: str, room: float) -> list[list[tuple[str, str, float]]]:
    """Clé des couleurs présentes, puis des traits : ``legend`` liste ``trait=libellé`` séparés par ``|``."""
    used, drawn = {n.colors for n in nodes}, {e.kind for e in edges}
    items = [(r, ROLES_FR[r]) for r, c in ROLES.items() if c in used]
    items = (items if len(items) > 1 else []) + [(k, v) for k, _, v in (x.partition("=") for x in legend.split("|") if x)
                                              if not k or k.removesuffix("-line") in drawn]
    rows: list[list[tuple[str, str, float]]] = [[]]
    x = 0.0
    for role, label in items:
        w = text_width(label, NOTE) + (0 if not role else 13 if role in ROLES else 20) + 16
        if x and x + w - 16 > room:
            rows.append([])
            x = 0.0
        rows[-1].append((role, label, w))
        x += w
    return rows if rows[0] else []


def set_print_width(path: Path, points: float) -> None:
    """Inscrit dans le PNG la résolution qui donne ``points`` de large une fois posé dans Word."""
    if _is_screen(path):
        return
    from PIL import Image

    with Image.open(path) as img:
        img.load()
        dpi = img.width * 72 / points
        img.convert("RGB").save(path, dpi=(dpi, dpi), optimize=False)


# --- Composants --------------------------------------------------------------------------------------------


def _matrix(names: list[str], edges: list[_Edge], path: Path) -> RenderedFigure:
    """Matrice de dépendances : la ligne utilise la colonne."""
    ids = [str(i) for i in range(len(names))]
    pairs = {(int(e.source), int(e.target)) for e in edges if e.source != e.target}
    cell = 14.0
    room = 260.0 if _is_screen(path) else PORTRAIT[0] - cell * (len(ids) + 1) - 24
    label = min(max(text_width(n, NOTE) for n in names), room)
    wrapped = [split_name(n, label, NOTE, bold=False) for n in names]
    heights = [max(cell, len(w) * NOTE * 1.25 + 3) for w in wrapped]
    x0, y0 = label + 24, 16.0
    c = _canvas(path, x0 + cell * len(ids) + 6, y0 + sum(heights) + 6)
    y = y0
    for i, (lines, h) in enumerate(zip(wrapped, heights, strict=True)):
        if i % 2 == 0:
            c.rect(0, y, c.w - 6, h, BG_LIGHT, "none", 0, 1)
        for k, s in enumerate(lines):
            c.text(x0 - 20, y + h / 2 + (k - (len(lines) - 1) / 2) * NOTE * 1.25, s, NOTE, ha="right")
        c.text(x0 - 9, y + h / 2, str(i + 1), NOTE, bold=True, color=PRIMARY)
        c.text(x0 + cell * (i + 0.5), y0 / 2 + 2, str(i + 1), NOTE, bold=True, color=PRIMARY)
        for j in range(len(names)):
            x = x0 + cell * j
            both = (i, j) in pairs and (j, i) in pairs
            fill = BORDER_GRAY if i == j else CYCLE_RED if both else SECONDARY if (i, j) in pairs else "none"
            used = i != j and (i, j) in pairs
            with c.group("cell", title=f"{names[i]} → {names[j]}" if used else "") if used else nullcontext():
                c.rect(x, y, cell, h, fill, BORDER_GRAY, 0.4, 3)
        y += h
    out = c.save(path)
    set_print_width(out, c.w)
    mutual = any((b, a) in pairs for a, b in pairs)
    return RenderedFigure(out, False, "Une case pleine : le composant de la ligne utilise celui de la colonne."
                          + (" En rouge, la dépendance va dans les deux sens." if mutual else ""), height=c.h, matrix=True)


def _components(src: str, path: Path, only_landscape: bool = False) -> RenderedFigure:
    names = dict(re.findall(r'^\s*(\w+)\["(.*)"\]\s*$', src, re.M))
    edges = list(dict.fromkeys(_Edge(a, b) for a, b in re.findall(r"^\s*(\w+) --> (\w+)\s*$", src, re.M) if a != b))
    if len(edges) <= MAX_ARROWS:
        nodes = []
        for i, name in names.items():
            lines = split_name(name, 105)
            nodes.append(_Node(i, "\n".join(lines), w=max(text_width(s, bold=True) for s in lines) + 14, h=len(lines) * FONT * LINE + 11))
        if fig := _draw_layered(nodes, edges, path, gap_x=42, only_landscape=only_landscape,
                                screen=_is_screen(path)):
            return fig
    index = {i: str(k) for k, i in enumerate(names)}
    return _matrix(list(names.values()), [_Edge(index[e.source], index[e.target]) for e in edges], path)


# --- Graphes découpés -------------------------------------------------------------------------------------

@dataclass(frozen=True)
class DiagramNode:
    id: str
    title: str
    note: str = ""
    tone: str = "app"
    dashed: bool = False
    attrs: str = ""  # attributs ajoutés au groupe SVG
    full: str = ""  # nom complet, au survol


@dataclass(frozen=True)
class DiagramEdge:
    source: str
    target: str
    dashed: bool = False
    group: str = ""  # les liens d'un même groupe restent ensemble tant qu'ils tiennent
    cycle: bool = False
    label: str = ""


def _boxes(nodes: Iterable[DiagramNode]) -> list[_Node]:
    out = []
    for n in nodes:
        lines, note = split_name(n.title, 135), split_name(n.note, 135, NOTE, bold=False) if n.note else []
        width = max([text_width(s, bold=True) for s in lines] + [text_width(s, NOTE) for s in note])
        out.append(_Node(n.id, "\n".join(lines), w=width + 16, h=(len(lines) * FONT + len(note) * NOTE) * LINE + 11, note=note,
                         colors=ROLES[n.tone], dashed=n.dashed, attrs=n.attrs, full=n.full))
    return out


def _links(edges: Iterable[DiagramEdge]) -> list[_Edge]:
    return list(dict.fromkeys(_Edge(e.source, e.target, e.label, kind="cycle" if e.cycle else "soft" if e.dashed else "arrow") for e in edges))


def render_diagram(nodes: list[DiagramNode], edges: list[DiagramEdge], path: Path, *, legend: str = "", max_edges: int = 40) -> RenderedFigure:
    """Dessine un graphe en une seule figure ; trop dense pour des flèches, il devient une matrice."""
    if len(edges) <= max_edges or _is_screen(path):
        fig = _draw_layered(_boxes(nodes), _links(edges), path, gap_x=52, screen=_is_screen(path), legend=legend, labels=any(e.label for e in edges),
                            force=_is_screen(path) or not edges)
        if fig:
            return fig
    index = {n.id: str(k) for k, n in enumerate(nodes)}
    return _matrix([n.title for n in nodes], [_Edge(index[e.source], index[e.target]) for e in edges], path)


def render_whole(nodes: list[DiagramNode], edges: list[DiagramEdge], path: Path, legend: str = "") -> Path | None:
    """Dessine le graphe entier, ou rien s'il ne tient pas lisiblement dans une page."""
    if len(edges) > 40 and not _is_screen(path):
        return None
    fig = _draw_layered(_boxes(nodes), _links(edges), path, gap_x=60, screen=_is_screen(path), legend=legend, force=_is_screen(path))
    return fig.path if fig else None


def render_overview(nodes: list[DiagramNode], edges: list[DiagramEdge], path: Path, *, landscape: bool = False, legend: str = "") -> RenderedFigure | None:
    """Le graphe entier sur une page, noms seuls ; rien si même les noms n'y seraient pas lisibles."""
    bare = [replace(n, note="") for n in nodes]
    plain = [replace(e, label="") for e in edges]
    for gap in (60, 40, 26):
        fig = _draw_layered(_boxes(bare), _links(plain), path, gap_x=gap, legend=legend, only_landscape=landscape, only_portrait=not landscape,
                            min_scale=OVERVIEW_SCALE)
        if fig:
            return fig
    return None


def render_split(nodes: list[DiagramNode], edges: list[DiagramEdge], folder: Path, prefix: str, *, landscape: bool | None = True,
                 max_edges: int = MAX_ARROWS, suffix: str = ".png", legend: str = "") -> list[RenderedFigure]:
    """Dessine un graphe en une ou plusieurs figures : trop grand, il est partagé, jamais rétréci ni amputé.

    ``landscape`` à ``None`` : entier dans l'orientation qui l'accueille, sinon en parties en portrait.
    """
    for old in folder.glob(f"{prefix}-*{suffix}"):
        old.unlink()
    by_id = {n.id: n for n in nodes}
    linked = {x for e in edges for x in (e.source, e.target)}
    out: list[RenderedFigure] = []

    def draw(ids: list[str], part: list[DiagramEdge], free: bool = False) -> bool:
        if len(part) > max_edges:
            return False
        path = folder / f"{prefix}-{len(out) + 1:02d}{suffix}"
        fig = _draw_layered(_boxes(by_id[i] for i in ids), _links(part), path, legend=legend, labels=any(e.label for e in part), gap_x=60, only_landscape=bool(landscape), only_portrait=not landscape and not free,
                            screen=_is_screen(path), force=len(ids) <= 2)
        if fig:
            out.append(fig)
        return fig is not None

    def split(part: list[DiagramEdge]) -> None:
        if draw(list(dict.fromkeys(x for e in part for x in (e.source, e.target))), part) or len(part) == 1:
            return
        # Coupe au changement de groupe le plus proche du milieu ; un groupe seul trop grand est coupé en deux.
        cuts = [k for k in range(1, len(part)) if part[k].group != part[k - 1].group]
        cut = min(cuts, key=lambda k: abs(k - len(part) / 2)) if cuts else len(part) // 2
        split(part[:cut])
        split(part[cut:])

    def split_alone(ids: list[str]) -> None:
        if draw(ids, []) or len(ids) == 1:
            return
        split_alone(ids[: len(ids) // 2])
        split_alone(ids[len(ids) // 2 :])

    alone = [n.id for n in nodes if n.id not in linked]
    if landscape is None and draw([n.id for n in nodes], edges, free=True):
        return out
    if edges and alone and draw([n.id for n in nodes], edges):
        return out
    if edges:
        split(edges)
    if alone:
        split_alone(alone)
    return out


# --- Modèle de données -------------------------------------------------------------------------------------

_END = {"||": "1", "|o": "0..1", "o|": "0..1", "}o": "0..n", "o{": "0..n", "}|": "1..n", "|{": "1..n"}


def _entities(src: str, path: Path, only_landscape: bool = False) -> list[RenderedFigure]:
    order: list[str] = []
    rows: dict[str, list[tuple[str, str]]] = {}
    edges: list[_Edge] = []
    current = None
    for line in src.splitlines()[1:]:
        s = line.strip()
        if current and s == "}":
            current = None
        elif current:
            typ, name, *key = s.split()
            rows[current].append((name.replace("_", " ") + " en plus", "") if typ == "autres" else (name, " ".join([typ, *key])))
        elif m := re.match(r"^(\w+)\s+(\S\S)--(\S\S)\s+(\w+)\s*:\s*\"(.*)\"$", s):
            inherit = m[5] == "hérite"
            edges.append(_Edge(m[1], m[4], m[5], "" if inherit else _END[m[2]], "" if inherit else _END[m[3]],
                               "inherit" if inherit else "relation"))
        elif m := re.match(r"^(\w+)(\s*\{)?$", s):
            order.append(m[1])
            rows[m[1]] = []
            current = m[1] if m[2] else None
    edges = list(dict.fromkeys(edges))
    screen = _is_screen(path)
    if screen and (fig := _draw_layered([_entity(e, rows[e], "all") for e in order], edges, path, gap_x=58 if edges else 20, screen=True)):
        return [fig]
    for detail, note in () if screen else (("all", ""), ("keys", "Seules les clés sont dessinées ; les autres attributs sont dans `daa-knowledge.json`."),
                         ("names", "Seuls les noms sont dessinés ; les attributs sont dans `daa-knowledge.json`.")):
        if fig := _draw_layered([_entity(e, rows[e], detail) for e in order], edges, path, gap_x=58 if edges else 20,
                                 only_landscape=only_landscape):
            return [replace(fig, note=note)]
    for size in (16, 12, 9, 6, 4):
        if parts := _entity_parts(order, rows, edges, size, path, only_landscape, force=screen and size == 4):
            return parts
    return []


def _entity(name: str, rows: list[tuple[str, str]], detail: str) -> _Node:
    shown = rows if detail == "all" else [r for r in rows if detail == "keys" and r[1].endswith((" PK", " FK"))]
    w = max([text_width(name, bold=True) + 14, *(text_width(a, bold=b.endswith("PK")) + text_width(b, NOTE) + 20 for a, b in shown)])
    return _Node(name, name, shown, w, FONT * LINE + 5 + (6 + len(shown) * FONT * LINE if shown else 6))


def _entity_parts(order: list[str], rows: dict[str, list[tuple[str, str]]], edges: list[_Edge], size: int, path: Path,
                  only_landscape: bool, force: bool = False) -> list[RenderedFigure]:
    """Modèle découpé en figures de ``size`` entités liées. Chaque entité est détaillée une fois, chaque relation tracée une fois."""
    near: dict[str, list[str]] = defaultdict(list)
    for e in edges:
        near[e.source].append(e.target)
        near[e.target].append(e.source)
    left = dict.fromkeys(sorted(order, key=lambda n: -len(near[n])))
    groups: list[list[str]] = []
    while left:
        group = [next(iter(left))]
        del left[group[0]]
        for n in group:  # la liste s'allonge pendant le parcours : voisins, puis voisins des voisins
            for m in near[n]:
                if len(group) < size and m in left:
                    group.append(m)
                    del left[m]
        if groups and len(groups[-1]) + len(group) <= size:
            groups[-1] += group
        else:
            groups.append(group)

    def draw(k: int, detail: str, target: Path | None) -> RenderedFigure | None:
        inside = set(groups[k])
        mine = [e for e in edges if e.source in inside]
        others = list(dict.fromkeys(e.target for e in mine if e.target not in inside))
        nodes = [_entity(n, rows[n], detail) for n in groups[k]]
        for n in nodes:
            n.rows = n.rows or [("sans clé ni attribut lu" if detail == "all" else "aucune clé lue", "")]
            n.w = max(n.w, text_width(n.rows[0][0]) + 20)
            n.h = FONT * LINE + 11 + len(n.rows) * FONT * LINE
        fig = _draw_layered([*nodes, *(_entity(n, [], "names") for n in others)], mine, target, gap_x=58, only_landscape=only_landscape,
                            screen=_is_screen(path), force=force)
        note = f"Partie {k + 1} sur {len(groups)}." + (" Seules les clés sont dessinées." if detail == "keys" else "") + (
            " Fond clair : entité détaillée dans une autre partie." if others else "")
        return replace(fig, note=note) if fig else None

    details = [next((d for d in (("all",) if _is_screen(path) else ("all", "keys")) if draw(k, d, None)), None) for k in range(len(groups))]
    if None in details:
        return []
    return [f for k, d in enumerate(details) if (f := draw(k, d or "keys", path.with_name(f"{path.stem}-{k + 1:02d}{path.suffix}")))]


# --- Séquence ----------------------------------------------------------------------------------------------


def _sequence(src: str, path: Path) -> RenderedFigure:
    names = dict(re.findall(r'^\s*participant (\w+) as "(.*)"\s*$', src, re.M))
    # ``-)`` : un message envoyé sans attendre la réponse. Une note ouvre la suite, comme un traitement qui se déclenche seul.
    steps = [(m[1], m[1], m[2].strip(), False) if m[1] else (m[3], m[5], m[6].strip(), m[4] == "-)")
             for m in re.finditer(r"^\s*(?:Note over (\w+): (.*)|(\w+)(->>|-\))(\w+): (.*))$", src, re.M)]
    return draw_sequence(names, steps, path)


def draw_sequence(names: dict[str, str], messages: list[tuple[str, str, str, bool]], path: Path, first: int = 1) -> RenderedFigure:
    """``messages`` : émetteur, destinataire, texte, réponse (en pointillé) ; ``first`` : numéro du premier message."""
    steps = [m[:3] for m in messages]
    dashed = [m[3] for m in messages]
    ids = list(names)
    size = 8.4
    landscape = len(ids) > 6 and not _is_screen(path)
    page = SCREEN[0] if _is_screen(path) else (LANDSCAPE if landscape else PORTRAIT)[0]
    step_x = min(page / len(ids), 132.0)
    box_w = step_x - 8
    heads = {i: split_name(n, box_w - 6, size) for i, n in names.items()}
    head_h = max(len(h) for h in heads.values()) * size * 1.3 + 8
    width = max(step_x * len(ids), 250.0)
    xs = {i: step_x * (k + 0.5) for k, i in enumerate(ids)}
    wrapped = []
    for a, b, m in steps:
        # Le texte part de la ligne de vie la plus à gauche et peut dépasser la flèche, pas la figure.
        left = min(xs[a], xs[b])
        room = max(width - left - 24, 120.0)
        wrapped.append(split_name(m, room, size, bold=False))
    heights = [len(w) * size * 1.3 + (18 if a == b else 11) for (a, b, _m), w in zip(steps, wrapped, strict=True)]
    c = _canvas(path, width, head_h + sum(heights) + 14)
    for i in ids:
        c.line([(xs[i], head_h), (xs[i], c.h - 4)], "#94A3B8", 0.7, dashed=True, z=1)
        c.rect(xs[i] - box_w / 2, 1, box_w, head_h - 1, *ROLES["component"][:2], r=4)
        for k, s in enumerate(heads[i]):
            c.text(xs[i], head_h / 2 + (k - (len(heads[i]) - 1) / 2) * size * 1.3, s, size, bold=True, color=PRIMARY)
    # Barre d'activation : du premier au dernier message auquel le participant prend part.
    marks: dict[str, list[float]] = defaultdict(list)
    at = head_h + 6
    for (a, b, _m), lines, h in zip(steps, wrapped, heights, strict=True):
        marks[a].append(at + len(lines) * size * 1.3 + 3)
        marks[b].append(at + len(lines) * size * 1.3 + (11 if a == b else 3))
        at += h
    for i, seen in marks.items():
        c.rect(xs[i] - 2.5, min(seen) - 2, 5, max(seen) - min(seen) + 5, MODULE_BG, SECONDARY, 0.6, 2, r=1.5)
    y = head_h + 6
    for n, ((a, b, _m), lines, h) in enumerate(zip(steps, wrapped, heights, strict=True), first):
        text_h = len(lines) * size * 1.3
        left = min(xs[a], xs[b]) + 6
        need = max(text_width(s, size) for s in lines) + 14
        left = max(2.0, min(left, width - need - 2))
        for k, s in enumerate(lines):
            c.text(left, y + (k + 0.5) * size * 1.3, (f"{n}. " if k == 0 else "    ") + s, size, ha="left", halo=True, color=SLATE if a == b else "#0F172A")
        ay = y + text_h + 3
        if a == b:
            c.line([(xs[a] + 2.5, ay), (xs[a] + 17, ay), (xs[a] + 17, ay + 8), (xs[a] + 7, ay + 8)], SLATE, 0.9, z=3)
            c.arrow(xs[a] + 2.5, ay + 8, -1, SLATE)
        else:
            d = 1 if xs[b] > xs[a] else -1
            c.line([(xs[a] + d * 2.5, ay), (xs[b] - d * 7, ay)], lw=1.0, dashed=dashed[n - first], z=3)
            c.arrow(xs[b] - d * 2.5, ay, d)
        y += h
    out = c.save(path)
    set_print_width(out, width)
    return RenderedFigure(out, landscape, height=c.h)


_TYPED_RE = re.compile(r'^\s*\w+(?:\[\(|\[\[|\(\[)"|-\.->', re.M)  # le graphe du système : bases, messageries, voisins, liens déduits


def render_figure(mermaid: str, path: Path, only_landscape: bool = False) -> list[RenderedFigure]:
    """Figures imprimables d'un diagramme du DAA : une, plusieurs si le modèle est trop grand, aucune s'il est illisible.

    ``only_landscape`` impose une mise en page qui tient en paysage, quand la rubrique l'est déjà.
    """
    kind = mermaid.split(None, 1)[0]
    if kind == "erDiagram":
        return _entities(mermaid, path, only_landscape)
    if kind == "flowchart" and _TYPED_RE.search(mermaid):
        from myarchitec.report_mcp.spec_figures import render_mermaid_figures

        return render_mermaid_figures(mermaid, path, landscape=only_landscape)
    return [_sequence(mermaid, path) if kind == "sequenceDiagram" else _components(mermaid, path, only_landscape)]
