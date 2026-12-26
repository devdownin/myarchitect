"""Figures d'audit en PNG, dessinées à leur taille imprimée : le contenu vient de ``audit_figures``."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import MaxNLocator  # noqa: E402
import numpy as np  # noqa: E402

from myarchitec.common.models import AuditResults, ComplianceStatus  # noqa: E402
from myarchitec.common.visual_theme import (  # noqa: E402
    AMBER,
    BAR,
    BORDER_GRAY,
    DARK_RED,
    GRAY,
    GREEN,
    INK,
    LIGHT_GRAY,
    PRIMARY,
    RED,
    SECONDARY,
    SLATE,
    TRACK,
    configure_matplotlib,
    save_figure,
)

from .audit_figures import (  # noqa: E402
    STATUS_WORDS,
    action_title,
    compliance_view,
    days,
    findings_view,
    hotspot_view,
    level_word,
    risk_name,
    risk_view,
    roadmap_view,
)

configure_matplotlib()

WIDTH = 440.0  # points : tient dans une page Word sans réduction
MARGIN = 3.0
TITLE, BODY, SMALL = 10.5, 9.0, 8.4
SEVERITY_COLORS = {"critical": DARK_RED, "high": RED, "medium": AMBER, "low": "#60A5FA", "info": GRAY}
RISK_TINTS = ("#F5F7FA", "#F5F7FA", "#FCEFEF", "#F9DFE1", "#F5CCD1", "#EFB4BC", "#EFB4BC")  # par probabilité + impact


def _wrap(text: str, width: float, size: float = SMALL, bold: bool = False) -> list[str]:
    from myarchitec.daa.figures import split_name, text_width

    lines: list[str] = []
    for word in text.split():
        joined = f"{lines[-1]} {word}" if lines else word
        if lines and text_width(joined, size, bold) <= width:
            lines[-1] = joined
        else:
            lines += split_name(word, width, size, bold)
    return lines


class _Sheet:
    """Feuille à hauteur libre : les tracés sont notés, puis joués une fois la hauteur connue."""

    def __init__(self, title: str, subtitle: str = "") -> None:
        self.y = 4.0
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        for line in _wrap(title, WIDTH, TITLE, True):
            self.text(0, line, TITLE, bold=True, color=PRIMARY, dy=6)
            self.y += 14
        for line in _wrap(subtitle, WIDTH):
            self.text(0, line, SMALL, color=SLATE, dy=5)
            self.y += 12
        self.y += 6

    def text(self, x: float, s: str, size: float = BODY, *, bold: bool = False, color: str = INK, ha: str = "left", dy: float = 0) -> None:
        self.calls.append(("text", (x + MARGIN, self.y + dy, s), {"size": size, "bold": bold, "color": color, "ha": ha}))

    def rect(self, x: float, w: float, h: float, fill: str, *, dy: float = 0, edge: str = "none", lw: float = 0.0, r: float = 0) -> None:
        self.calls.append(("rect", (x + MARGIN, self.y + dy, w, h, fill), {"edge": edge, "lw": lw, "r": r}))

    def line(self, *pts: tuple[float, float], color: str = "#FFFFFF", lw: float = 1.0) -> None:
        self.calls.append(("line", ([(x + MARGIN, self.y + y) for x, y in pts],), {"color": color, "lw": lw, "z": 5}))

    def heading(self, text: str) -> None:
        self.y += 6
        self.text(0, text, BODY, bold=True, dy=5)
        self.y += 15

    def save(self, path: Path) -> Path:
        """PNG à taille d'impression, ou SVG pour une page, selon le suffixe."""
        from myarchitec.daa.figures import _canvas, set_print_width

        canvas = _canvas(path, WIDTH + 2 * MARGIN, self.y + 4)
        for name, args, kwargs in self.calls:
            getattr(canvas, name)(*args, **kwargs)
        canvas.save(path)
        set_print_width(path, WIDTH + 2 * MARGIN)
        return path


def _status_box(sheet: _Sheet, x: float, status: ComplianceStatus, dy: float = 0) -> None:
    """L'état se lit aussi sans la couleur : plein, à moitié plein, barré ou vide."""
    size = 9.0
    if status is ComplianceStatus.COMPLIANT:
        sheet.rect(x, size, size, GREEN, dy=dy, r=1.5)
    elif status is ComplianceStatus.PARTIALLY_COMPLIANT:
        sheet.rect(x, size, size, "#FDEFD3", dy=dy, edge=AMBER, lw=0.8)
        sheet.rect(x, size, size / 2, AMBER, dy=dy + size / 2, edge=AMBER, lw=0.8)
    elif status is ComplianceStatus.NON_COMPLIANT:
        sheet.rect(x, size, size, RED, dy=dy, r=1.5)
        sheet.line((x + 2.5, dy + 2.5), (x + size - 2.5, dy + size - 2.5))
        sheet.line((x + size - 2.5, dy + 2.5), (x + 2.5, dy + size - 2.5))
    elif status is ComplianceStatus.NOT_VERIFIABLE:
        sheet.rect(x, size, size, "#FFFFFF", dy=dy, edge="#94A3B8", lw=0.8, r=1.5)
    else:
        sheet.rect(x, size, size, LIGHT_GRAY, dy=dy, r=1.5)


def render_compliance(results: AuditResults, output_path: Path, baseline_results: AuditResults | None = None) -> Path:
    """Une case par exigence, les domaines à compléter d'abord."""
    from myarchitec.daa.figures import text_width

    view = compliance_view(results, baseline_results)
    sheet = _Sheet(view.title, view.subtitle)
    left, step = 210.0, 12.0
    per_line = int((WIDTH - left - 48) // step)
    for label, rows in view.groups:
        sheet.heading(label)
        for row in rows:
            names = _wrap(row.domain, left - 12, BODY)
            for k, line in enumerate(names):
                sheet.text(0, line, dy=6 + 12 * k)
            for k, entry in enumerate(row.entries):
                _status_box(sheet, left + step * (k % per_line), entry.status, 1.5 + step * (k // per_line))
            if row.change_text:
                sheet.text(WIDTH, row.change_text, SMALL, color=SLATE, ha="right", dy=6)
            sheet.y += max(12 * len(names), step * -(-len(row.entries) // per_line)) + 4
    for label, rows in view.waiting:
        sheet.heading(label)
        for line in _wrap(", ".join(f"{r.domain} ({len(r.entries)})" for r in rows), WIDTH):
            sheet.text(0, line, SMALL, color=SLATE, dy=5)
            sheet.y += 12
    if view.statuses:
        sheet.y += 8
        x = 0.0
        for status in view.statuses:
            _status_box(sheet, x, status, 0.5)
            sheet.text(x + 13, STATUS_WORDS[status], SMALL, color=SLATE, dy=5)
            x += 13 + text_width(STATUS_WORDS[status], SMALL) + 16
        sheet.y += 12
    return sheet.save(output_path)


def render_findings_by_severity(results: AuditResults, output_path: Path) -> Path:
    title, rows = findings_view(results)
    sheet = _Sheet(title, "Nombre de constats par criticité")
    peak = max((n for _k, _l, n in rows), default=0) or 1
    left, room = 74.0, WIDTH - 74 - 30
    for key, label, n in rows:
        sheet.text(0, label, dy=6)
        width = room * n / peak
        if n:
            sheet.rect(left, width, 8, SEVERITY_COLORS[key], dy=2, r=min(2, width / 2))
        sheet.text(left + width + (6 if n else 0), str(n), bold=True, dy=6)
        sheet.y += 17
    return sheet.save(output_path)


def render_remediation_roadmap(results: AuditResults, output_path: Path, *, priorities_filter: set[str] | None = None) -> Path | None:
    """Ce qu'il faut faire, puis la fourchette d'effort sur une échelle commune."""
    view = roadmap_view(results, priorities_filter)
    if view is None:
        return None
    sheet = _Sheet(view.title, view.subtitle)
    left, right = 232.0, 62.0
    room = WIDTH - left - right
    for label, actions in view.groups:
        sheet.heading(label)
        for action in actions:
            low, high = action.effort_estimate.min_days, action.effort_estimate.max_days
            names = _wrap(action_title(action), left - 14, BODY)
            for k, line in enumerate(names):
                sheet.text(0, line, dy=6 + 12 * k)
            sheet.rect(left, room, 6, TRACK, dy=3, r=3)
            start = min(room * low / view.scale, room - 6) if low < high else 0
            sheet.rect(left + start, max(6, room * high / view.scale - start), 6, BAR, dy=3, r=3)
            sheet.text(WIDTH, days(low, high), bold=True, ha="right", dy=6)
            sheet.y += 12 * len(names) + 5
    if view.hidden:
        sheet.y += 4
        sheet.text(0, f"{view.hidden} autre{'s' if view.hidden > 1 else ''} action{'s' if view.hidden > 1 else ''} dans le tableau du plan.", SMALL, color=SLATE, dy=5)
        sheet.y += 12
    return sheet.save(output_path)


def render_risk_heatmap(results: AuditResults, output_path: Path) -> Path | None:
    """Matrice probabilité et impact, avec le nom des risques ; une ligne vide reste basse."""
    view = risk_view(results)
    if view is None:
        return None
    sheet = _Sheet(view.title, view.subtitle)
    left = 62.0
    cell = (WIDTH - left) / 4
    sheet.text(0, "Probabilité", SMALL, bold=True, color=PRIMARY, dy=5)
    sheet.y += 14
    for i in (3, 2, 1, 0):
        texts = [[_wrap(risk_name(r), cell - 12, SMALL, True) for r in view.cells.get((i, j), ())] for j in range(4)]
        tall = [sum(11 * len(name) + 5 for name in names) for names in texts]
        height = max(24.0, max(tall) + 7)
        sheet.text(0, level_word(i), SMALL, color=SLATE, dy=height / 2)
        for j, names in enumerate(texts):
            sheet.rect(left + j * cell, cell - 2, height - 2, RISK_TINTS[i + j], r=2)
            y = (height - 2 - tall[j] + 5) / 2 + 5.5
            for name in names:
                for line in name:
                    sheet.text(left + j * cell + cell / 2 - 1, line, SMALL, bold=True, ha="center", dy=y)
                    y += 11
                y += 5
        sheet.y += height
    for j in range(4):
        sheet.text(left + (j + 0.5) * cell, level_word(j), SMALL, color=SLATE, ha="center", dy=7)
    sheet.y += 14
    sheet.text(left + 2 * cell, "Impact", SMALL, bold=True, color=PRIMARY, ha="center", dy=6)
    sheet.y += 16
    for risk in view.unnamed:
        for line in _wrap(f"{risk.risk_id} : {re.sub(r'[*`]', '', risk.description)}", WIDTH):
            sheet.text(0, line, SMALL, color=SLATE, dy=5)
            sheet.y += 12
    return sheet.save(output_path)


def render_debt_hotspots_chart(hotspots_items: list[dict[str, Any]], output_path: Path) -> Path | None:
    """Classement par score de risque : le score réunit déjà taille, modifications, complexité, alertes et couplage."""
    view = hotspot_view(hotspots_items)
    if view is None:
        return None
    sheet = _Sheet(view.title, view.subtitle)
    left, room = 232.0, WIDTH - 232 - 30
    for row in view.rows:
        names = _wrap(row.name, left - 14, BODY, True)
        for k, line in enumerate(names):
            sheet.text(0, line, bold=True, dy=6 + 12 * k)
        sheet.rect(left, room, 6, TRACK, dy=3, r=3)
        sheet.rect(left, max(6, room * min(row.score, 100) / 100), 6, BAR, dy=3, r=3)
        sheet.text(WIDTH, f"{row.score:.0f}", bold=True, ha="right", dy=6)
        sheet.y += 12 * len(names)
        sheet.text(0, row.detail, SMALL, color=SLATE, dy=5)
        sheet.y += 17
    return sheet.save(output_path)


def generate_all_charts(results: AuditResults, output_dir: Path, baseline_results: AuditResults | None = None) -> dict[str, Path]:
    """Écrit les figures d'audit dans ``<output_dir>/evidence/charts/``."""
    charts_dir = Path(output_dir) / "evidence" / "charts"
    charts_dir.mkdir(parents=True, exist_ok=True)
    # Figures d'une version précédente : laissées en place, elles contrediraient les nouvelles.
    for old in ("maturity-gauge.png", "domain-maturity-radar.png"):
        (charts_dir / old).unlink(missing_ok=True)
    made = {
        "compliance_by_domain": render_compliance(results, charts_dir / "compliance-by-domain.png", baseline_results),
        "findings_severity": render_findings_by_severity(results, charts_dir / "findings-severity.png"),
        "risk_heatmap": render_risk_heatmap(results, charts_dir / "risk-heatmap.png"),
        "remediation_roadmap": render_remediation_roadmap(results, charts_dir / "remediation-roadmap.png"),
    }
    return {key: path for key, path in made.items() if path is not None}


def render_history_trend_png(points: list[dict[str, Any]], output_path: Path, *, title: str = "Tendance multi-audits") -> Path | None:
    """Évolution entre audits : deux graphiques l'un sous l'autre, car les pourcentages et les constats n'ont pas la même échelle."""
    if not points:
        return None
    labels = [str(p.get("audit_date") or p.get("audit_id") or f"v{i + 1}") for i, p in enumerate(points)]
    scores = [float(p.get("maturity_score") or 0.0) for p in points]
    p01 = [int(p.get("open_p0_p1_findings") or 0) for p in points]
    nv_pct = [float(p.get("not_verifiable_rate") or 0.0) * 100.0 for p in points]
    x = np.arange(len(points))

    fig, (top, low) = plt.subplots(2, 1, figsize=(WIDTH / 72, 4.0), sharex=True, height_ratios=(3, 1.4))
    top.plot(x, scores, marker="o", linewidth=2, color=PRIMARY, label="Maturité (sur 100)")
    top.plot(x, nv_pct, marker="s", linewidth=1.6, linestyle="--", color=SLATE, label="À instruire (%)")
    top.set_ylim(0, 105)
    top.legend(loc="lower left", bbox_to_anchor=(0, 1.0), ncol=2, fontsize=SMALL, frameon=False, borderaxespad=0.2)
    top.set_title(title, fontsize=TITLE, fontweight="bold", color=PRIMARY, pad=24, loc="left")
    low.bar(x, p01, width=0.28, color=SECONDARY)
    low.set_title("Constats critiques ou élevés ouverts", fontsize=SMALL, color=SLATE, loc="left")
    low.set_ylim(0, max(p01 + [1]) * 1.35)
    for i, n in enumerate(p01):
        low.text(i, n, f" {n}", ha="center", va="bottom", fontsize=SMALL, fontweight="bold", color=INK)
    low.yaxis.set_major_locator(MaxNLocator(integer=True, nbins=3))
    low.set_xticks(x)
    low.set_xticklabels(labels, fontsize=SMALL, color=SLATE, **({"rotation": 30, "ha": "right"} if len(points) >= 6 else {}))
    for ax in (top, low):
        ax.spines[["top", "right", "left"]].set_visible(False)
        ax.spines["bottom"].set_color(BORDER_GRAY)
        ax.tick_params(length=0, labelsize=SMALL, labelcolor=SLATE)
        ax.grid(axis="y", color=LIGHT_GRAY, linewidth=0.8)
        ax.set_axisbelow(True)
    fig.tight_layout()
    return save_figure(fig, output_path)
