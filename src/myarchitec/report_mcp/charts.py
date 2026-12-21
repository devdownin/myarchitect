"""Génération de graphiques analytiques haute résolution (PNG) via matplotlib (headless)."""

from __future__ import annotations

from collections import defaultdict
import math
from pathlib import Path
import textwrap
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.patches as patches  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import MaxNLocator  # noqa: E402
import numpy as np  # noqa: E402

from myarchitec.common.governance import format_score, is_score_significant  # noqa: E402
from myarchitec.common.labels import MATURITY_LEVEL_FR, SEVERITY_FR  # noqa: E402
from myarchitec.common.models import (  # noqa: E402
    AuditResults,
    ComplianceStatus,
    Severity,
)
from myarchitec.common.visual_theme import (  # noqa: E402
    AMBER,
    DARK_RED,
    GRAY,
    GREEN,
    LIGHT_GRAY,
    PRIMARY,
    RED,
    SECONDARY,
    SLATE,
    configure_matplotlib,
    save_figure,
)

from .docx_theme import clean_md_inline  # noqa: E402

configure_matplotlib()


def _save_fig(fig: plt.Figure, output_path: Path) -> Path:
    return save_figure(fig, output_path)


def render_maturity_gauge(results: AuditResults, output_path: Path) -> Path:
    """Jauge semi-circulaire 0–100 avec zones de maturité, aiguille et badges."""
    mat = results.summary.overall_maturity
    score = float(mat.score_0_100)
    nv_rate = float(results.summary.not_verifiable_rate) * 100.0
    significant = is_score_significant(
        results.summary.not_verifiable_rate, results.summary.compliance_stats.evaluable
    )

    fig, ax = plt.subplots(figsize=(6.4, 3.8), subplot_kw={"aspect": "equal"})
    ax.set_xlim(-1.25, 1.25)
    ax.set_ylim(-0.35, 1.25)
    ax.axis("off")

    zones = [
        (180, 108, RED, "Faible (<40)"),        # 0..40 -> 180°..108°
        (108, 54, AMBER, "Moyenne (40-69)"),   # 40..70 -> 108°..54°
        (54, 18, "#22C55E", "Bonne (70-89)"),  # 70..90 -> 54°..18°
        (18, 0, GREEN, "Élevée (≥90)"),        # 90..100 -> 18°..0°
    ]
    for start_deg, end_deg, color, _ in zones:
        wedge = patches.Wedge(
            (0, 0),
            1.0,
            end_deg,
            start_deg,
            width=0.28,
            facecolor=color if significant else "#CBD5E1",
            edgecolor="white",
            linewidth=2.0,
            alpha=0.88,
        )
        ax.add_patch(wedge)

    # Marqueur radial sur la bande de jauge (n'écrase jamais le score central)
    # Masqué lorsque la couverture est insuffisante : un score non significatif n'est pas positionné.
    angle_rad = math.radians(180.0 - (score / 100.0) * 180.0)
    r_inner, r_outer, r_dot = 0.66, 1.02, 0.86
    if significant:
        needle_color = DARK_RED if mat.capped_by_critical_finding else PRIMARY
        ax.plot(
            [r_inner * math.cos(angle_rad), r_outer * math.cos(angle_rad)],
            [r_inner * math.sin(angle_rad), r_outer * math.sin(angle_rad)],
            color=needle_color,
            linewidth=3.4,
            solid_capstyle="round",
            zorder=5,
        )
        ax.add_patch(
            patches.Circle(
                (r_dot * math.cos(angle_rad), r_dot * math.sin(angle_rad)),
                0.052,
                facecolor="white",
                edgecolor=needle_color,
                linewidth=2.6,
                zorder=6,
            )
        )
        if mat.capped_by_critical_finding:
            cap_rad = math.radians(180.0 - (69.0 / 100.0) * 180.0)
            ax.plot(
                [0.68 * math.cos(cap_rad), 1.04 * math.cos(cap_rad)],
                [0.68 * math.sin(cap_rad), 1.04 * math.sin(cap_rad)],
                color=DARK_RED,
                linewidth=2.0,
                linestyle="--",
                zorder=4,
            )

    # Labels extrêmes et repères
    for val in (0, 40, 70, 90, 100):
        ang = math.radians(180.0 - (val / 100.0) * 180.0)
        tx = 1.13 * math.cos(ang)
        ty = 1.13 * math.sin(ang)
        ax.text(tx, ty, str(val), ha="center", va="center", fontsize=8.5, color=SLATE, fontweight="bold")

    level_fr = MATURITY_LEVEL_FR[mat.level]
    score_val, score_lbl = format_score(results.summary)
    if not significant:
        level_fr = score_lbl
    ax.text(0, 0.34, score_val, ha="center", va="center", fontsize=23, fontweight="bold", color=PRIMARY)
    ax.text(
        0, 0.12, level_fr if not significant else f"Maturité : {level_fr}",
        ha="center", va="center", fontsize=11.5 if significant else 10, fontweight="bold", color=SECONDARY,
    )

    sub_parts = [f"Non vérifiable : {nv_rate:.1f} %"]
    if mat.is_indicative and significant:
        sub_parts.append("Score indicatif (>25 % NV)")
    if mat.capped_by_critical_finding:
        sub_parts.append("Plafonné par CRITIQUE ouvert")
    ax.text(0, -0.18, " · ".join(sub_parts), ha="center", va="center", fontsize=9, color=DARK_RED if mat.capped_by_critical_finding else SLATE)
    ax.set_title("Indice de maturité architecturale", fontsize=12, fontweight="bold", color=PRIMARY, pad=6)

    return _save_fig(fig, output_path)


def render_compliance_by_domain(results: AuditResults, output_path: Path) -> Path:
    """Barres horizontales empilées des 5 statuts de conformité par domaine."""
    by_dom: dict[str, dict[ComplianceStatus, int]] = defaultdict(
        lambda: {s: 0 for s in ComplianceStatus}
    )
    for entry in results.compliance_matrix:
        by_dom[entry.domain][entry.status] += 1

    domains = sorted(by_dom.keys())
    if not domains:
        domains = ["Aucun domaine"]

    fig_h = max(3.6, 0.48 * len(domains) + 1.8)
    fig, ax = plt.subplots(figsize=(7.2, fig_h))

    series_spec = [
        (ComplianceStatus.COMPLIANT, "CONFORME", GREEN, None),
        (ComplianceStatus.PARTIALLY_COMPLIANT, "PARTIELLEMENT CONFORME", AMBER, None),
        (ComplianceStatus.NON_COMPLIANT, "NON CONFORME", RED, None),
        (ComplianceStatus.NOT_VERIFIABLE, "NON VÉRIFIABLE", GRAY, "///"),
        (ComplianceStatus.NOT_APPLICABLE, "NON APPLICABLE", LIGHT_GRAY, None),
    ]

    row_totals = np.array([sum(by_dom[d].values()) for d in domains], dtype=float)
    y = np.arange(len(domains))
    left = np.zeros(len(domains))
    for status, label, color, hatch in series_spec:
        vals = np.array([by_dom[d][status] for d in domains], dtype=float)
        bars = ax.barh(
            y,
            vals,
            left=left,
            height=0.62,
            label=label,
            color=color,
            edgecolor="white",
            hatch=hatch,
        )
        for idx, bar in enumerate(bars):
            tot = row_totals[idx] if row_totals[idx] > 0 else 1.0
            if vals[idx] >= 1 and (vals[idx] / tot) >= 0.08:
                cx = left[idx] + vals[idx] / 2.0
                txt_color = "white" if status in (ComplianceStatus.COMPLIANT, ComplianceStatus.NON_COMPLIANT) else "#111827"
                bbox_kw = {"facecolor": "white", "alpha": 0.78, "edgecolor": "none", "pad": 1.2} if hatch else None
                ax.text(cx, y[idx], f"{int(vals[idx])}", ha="center", va="center", fontsize=8.5, fontweight="bold", color=txt_color, bbox=bbox_kw)
        left += vals

    ax.set_yticks(y)
    ax.set_yticklabels(domains, fontsize=9.5, color="#1F2937")
    ax.invert_yaxis()
    ax.set_xlabel("Nombre d'exigences", fontsize=9.5, color=SLATE)
    ax.set_title("Répartition des statuts de conformité par domaine", fontsize=11.5, fontweight="bold", color=PRIMARY, pad=26)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.xaxis.set_major_locator(MaxNLocator(integer=True))
    ax.grid(axis="x", linestyle="--", alpha=0.35)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, 1.13), ncol=3, frameon=False, fontsize=8.5)

    return _save_fig(fig, output_path)


def _domain_scores(results: AuditResults) -> dict[str, float]:
    points_by_dom: dict[str, float] = defaultdict(float)
    weight_by_dom: dict[str, float] = defaultdict(float)
    status_scores = {
        ComplianceStatus.COMPLIANT: 100.0,
        ComplianceStatus.PARTIALLY_COMPLIANT: 50.0,
        ComplianceStatus.NON_COMPLIANT: 0.0,
    }
    for entry in results.compliance_matrix:
        if entry.status in status_scores:
            w = float(getattr(entry, "weight", 1.0) or 1.0)
            points_by_dom[entry.domain] += w * status_scores[entry.status]
            weight_by_dom[entry.domain] += w
    return {
        dom: round(points_by_dom[dom] / weight_by_dom[dom], 1)
        for dom in sorted(weight_by_dom)
        if weight_by_dom[dom] > 0
    }


def render_domain_radar(
    results: AuditResults,
    output_path: Path,
    baseline_results: AuditResults | None = None,
) -> Path:
    """Radar polaire par domaine (ou barres horizontales si < 5 domaines évaluables)."""
    scores = _domain_scores(results)
    base_scores = _domain_scores(baseline_results) if baseline_results else {}

    domains = sorted(set(scores.keys()) | set(base_scores.keys()))
    if len(domains) < 5:
        # Repli lisible en barres horizontales si < 5 domaines évaluables (un radar à 3-4 axes est trompeur)
        fig, ax = plt.subplots(figsize=(6.8, max(3.2, len(domains) * 0.65 + 1.4)))
        labels = domains or ["Aucune exigence évaluable"]
        vals = [scores.get(d, 0.0) for d in labels]
        y = np.arange(len(labels))
        if base_scores:
            b_vals = [base_scores.get(d, 0.0) for d in labels]
            ax.barh(y - 0.18, b_vals, color="#94A3B8", height=0.34, label="Référence")
            ax.barh(y + 0.18, vals, color=SECONDARY, height=0.34, label="Audit courant")
            ax.legend(loc="upper right", frameon=False, fontsize=8.5)
        else:
            ax.barh(y, vals, color=SECONDARY, height=0.5)
        ax.set_yticks(y)
        ax.set_yticklabels(labels, fontsize=9.5)
        ax.set_xlim(0, 108)
        ax.set_xlabel("Score (%)")
        ax.set_title("Maturité par domaine évaluable", fontsize=11.5, fontweight="bold", color=PRIMARY)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        for i, v in enumerate(vals):
            ax.text(v + 2, i + (0.18 if base_scores else 0), f"{v:.0f}%", va="center", fontsize=8.8, fontweight="bold", color=PRIMARY)
        return _save_fig(fig, output_path)

    n = len(domains)
    angles = np.linspace(0, 2 * np.pi, n, endpoint=False).tolist()
    angles += angles[:1]

    curr_vals = [scores.get(d, 0.0) for d in domains]
    curr_vals += curr_vals[:1]

    fig_w, fig_h = (9.2, 7.6) if n >= 9 else (7.4, 6.2)
    fig, ax = plt.subplots(figsize=(fig_w, fig_h), subplot_kw={"polar": True})
    ax.set_theta_offset(np.pi / 2)
    ax.set_theta_direction(-1)
    ax.set_ylim(0, 100)
    ax.set_yticks([25, 50, 75, 100])
    ax.set_yticklabels(["25%", "50%", "75%", "100%"], fontsize=7.5, color=SLATE)
    ax.set_rlabel_position(180.0 / max(n, 3))
    ax.set_xticks(angles[:-1])
    ax.set_xticklabels([])

    ax.plot(angles, curr_vals, color=PRIMARY, linewidth=2.2, label=f"Audit courant ({results.metadata.audit_date})")
    ax.fill(angles, curr_vals, color=SECONDARY, alpha=0.22)

    if baseline_results is not None and base_scores:
        b_vals = [base_scores.get(d, 0.0) for d in domains]
        b_vals += b_vals[:1]
        ax.plot(
            angles,
            b_vals,
            color=AMBER,
            linewidth=2.0,
            linestyle="--",
            label=f"Baseline ({baseline_results.metadata.audit_date})",
        )
        ax.fill(angles, b_vals, color=AMBER, alpha=0.08)

    # Placement radial extérieur sans chevauchement pour 9..15+ domaines
    for ang, dom in zip(angles[:-1], domains):
        wrapped = "\n".join(textwrap.wrap(dom, width=18))
        x_dir = math.sin(ang)
        y_dir = math.cos(ang)
        ha = "left" if x_dir > 0.16 else ("right" if x_dir < -0.16 else "center")
        va = "bottom" if y_dir > 0.72 else ("top" if y_dir < -0.72 else "center")
        ax.text(
            ang,
            110,
            wrapped,
            ha=ha,
            va=va,
            fontsize=8.2 if n >= 9 else 8.8,
            fontweight="bold",
            color="#1F2937",
            clip_on=False,
        )

    ax.set_title("Profil de conformité par domaine (%)", fontsize=12.0, fontweight="bold", color=PRIMARY, pad=36)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.14), ncol=2, frameon=False, fontsize=8.5)
    fig.subplots_adjust(top=0.84, bottom=0.14, left=0.18, right=0.82)
    return _save_fig(fig, output_path)


def render_risk_heatmap(results: AuditResults, output_path: Path) -> Path | None:
    """Heatmap 4x4 Probabilité × Impact avec placement des IDs de risques R-XXX."""
    if not results.risks:
        return None

    levels = [Severity.LOW, Severity.MEDIUM, Severity.HIGH, Severity.CRITICAL]
    idx_map = {sev: idx for idx, sev in enumerate(levels)}
    labels_fr = [SEVERITY_FR[s].capitalize() for s in levels]

    cell_colors = [
        ["#DCFCE7", "#DCFCE7", "#FEF3C7", "#FED7AA"],
        ["#DCFCE7", "#FEF3C7", "#FED7AA", "#FECACA"],
        ["#FEF3C7", "#FED7AA", "#FECACA", "#FCA5A5"],
        ["#FED7AA", "#FECACA", "#FCA5A5", "#F87171"],
    ]

    placed: dict[tuple[int, int], list[str]] = defaultdict(list)
    for r in results.risks:
        row = idx_map.get(r.likelihood, 1)
        col = idx_map.get(r.impact, 1)
        placed[(row, col)].append(r.risk_id)

    fig, ax = plt.subplots(figsize=(6.4, 5.0))
    for r_idx in range(4):
        for c_idx in range(4):
            rect = patches.Rectangle(
                (c_idx, r_idx),
                1,
                1,
                facecolor=cell_colors[r_idx][c_idx],
                edgecolor="white",
                linewidth=2.0,
            )
            ax.add_patch(rect)
            ids = placed.get((r_idx, c_idx), [])
            if ids:
                txt = "\n".join(ids[:4]) + ("\n…" if len(ids) > 4 else "")
                ax.text(
                    c_idx + 0.5,
                    r_idx + 0.5,
                    txt,
                    ha="center",
                    va="center",
                    fontsize=8.5,
                    fontweight="bold",
                    color="#111827",
                )

    ax.set_xlim(0, 4)
    ax.set_ylim(0, 4)
    ax.set_xticks([0.5, 1.5, 2.5, 3.5])
    ax.set_xticklabels(labels_fr, fontsize=9, color="#1F2937")
    ax.set_yticks([0.5, 1.5, 2.5, 3.5])
    ax.set_yticklabels(labels_fr, fontsize=9, color="#1F2937")
    ax.set_xlabel("Impact", fontsize=10, fontweight="bold", color=PRIMARY)
    ax.set_ylabel("Probabilité", fontsize=10, fontweight="bold", color=PRIMARY)
    ax.set_title("Cartographie des risques (Probabilité × Impact)", fontsize=11.5, fontweight="bold", color=PRIMARY, pad=10)

    return _save_fig(fig, output_path)


def render_findings_by_severity(results: AuditResults, output_path: Path) -> Path:
    """Barres horizontales du nombre de constats par niveau de criticité."""
    fbs = results.summary.findings_by_severity
    items = [
        ("CRITIQUE", fbs.critical, DARK_RED),
        ("ÉLEVÉE", fbs.high, RED),
        ("MOYENNE", fbs.medium, AMBER),
        ("FAIBLE", fbs.low, SECONDARY),
        ("INFORMATION", fbs.info, GRAY),
    ]
    labels = [it[0] for it in items]
    counts = [it[1] for it in items]
    colors = [it[2] for it in items]

    fig, ax = plt.subplots(figsize=(6.4, 3.2))
    y = np.arange(len(labels))
    bars = ax.barh(y, counts, color=colors, height=0.58)
    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=9, fontweight="bold", color="#1F2937")
    ax.invert_yaxis()
    max_val = max(counts) if counts else 1
    ax.set_xlim(0, max(3, max_val + 1.5))
    ax.set_xlabel("Nombre de constats", fontsize=9.5, color=SLATE)
    ax.set_title("Répartition des constats par criticité", fontsize=11.5, fontweight="bold", color=PRIMARY, pad=8)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.xaxis.set_major_locator(MaxNLocator(integer=True))
    ax.grid(axis="x", linestyle="--", alpha=0.35)

    for idx, bar in enumerate(bars):
        ax.text(counts[idx] + 0.15, y[idx], str(counts[idx]), va="center", fontsize=9, fontweight="bold", color="#111827")

    return _save_fig(fig, output_path)


def render_remediation_roadmap(
    results: AuditResults,
    output_path: Path,
    *,
    priorities_filter: set[str] | None = None,
) -> Path | None:
    """Feuille de route visuelle P0–P3 avec fourchettes d'effort estimées (j-h) et Quick Wins."""
    if not results.remediation_plan:
        return None

    filtered = [
        a
        for a in results.remediation_plan
        if not priorities_filter or a.priority.value in priorities_filter
    ]
    if not filtered:
        return None
    total_actions = len(filtered)
    ordered = sorted(
        filtered,
        key=lambda a: (a.priority.value, not a.is_quick_win, a.action_id),
    )[:15]

    prio_colors = {"P0": DARK_RED, "P1": RED, "P2": AMBER, "P3": SECONDARY}
    fig_h = max(3.4, 0.48 * len(ordered) + 1.5)
    fig, ax = plt.subplots(figsize=(9.5, fig_h))

    y = np.arange(len(ordered))
    labels: list[str] = []
    max_days = 0.0
    for idx, act in enumerate(ordered):
        qw = " [QW]" if act.is_quick_win else ""
        cleaned_t = clean_md_inline(act.title)
        short_title = textwrap.shorten(cleaned_t, width=52, placeholder="…")
        labels.append(f"[{act.priority.value}] {act.action_id}{qw} — {short_title}")
        lo = float(act.effort_estimate.min_days)
        hi = float(act.effort_estimate.max_days)
        max_days = max(max_days, hi)
        color = prio_colors.get(act.priority.value, SECONDARY)
        # Barre pleine jusqu'à min, barre transparente jusqu'à max
        ax.barh(idx, lo, height=0.52, color=color, alpha=0.92)
        if hi > lo:
            ax.barh(idx, hi - lo, left=lo, height=0.52, color=color, alpha=0.38, hatch="///", edgecolor=color)
        ax.text(hi + 0.25, idx, f"{lo:g}–{hi:g} j-h", va="center", fontsize=8.5, color="#1F2937", fontweight="bold")

    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=9, color="#1F2937")
    ax.invert_yaxis()
    ax.set_xlim(0, max(5.0, max_days * 1.25))
    ax.set_xlabel("Effort estimé (j-h · valeur indicative [QW] = Quick Win)", fontsize=9.5, color=SLATE)
    trunc_note = f" (Top 15 / {total_actions} actions)" if total_actions > 15 else ""
    ax.set_title(f"Feuille de route de remédiation P0–P3{trunc_note}", fontsize=11.5, fontweight="bold", color=PRIMARY, pad=10)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.xaxis.set_major_locator(MaxNLocator(integer=True))
    ax.grid(axis="x", linestyle="--", alpha=0.35)

    return _save_fig(fig, output_path)


def generate_all_charts(
    results: AuditResults,
    output_dir: Path,
    baseline_results: AuditResults | None = None,
) -> dict[str, Path]:
    """Génère tous les graphiques analytiques dans `<output_dir>/evidence/charts/`."""
    charts_dir = Path(output_dir) / "evidence" / "charts"
    charts_dir.mkdir(parents=True, exist_ok=True)
    generated: dict[str, Path] = {}

    generated["maturity_gauge"] = render_maturity_gauge(results, charts_dir / "maturity-gauge.png")
    generated["findings_severity"] = render_findings_by_severity(results, charts_dir / "findings-severity.png")
    generated["domain_radar"] = render_domain_radar(
        results, charts_dir / "domain-maturity-radar.png", baseline_results=baseline_results
    )
    generated["compliance_by_domain"] = render_compliance_by_domain(
        results, charts_dir / "compliance-by-domain.png"
    )

    heatmap = render_risk_heatmap(results, charts_dir / "risk-heatmap.png")
    if heatmap is not None:
        generated["risk_heatmap"] = heatmap

    roadmap = render_remediation_roadmap(results, charts_dir / "remediation-roadmap.png")
    if roadmap is not None:
        generated["remediation_roadmap"] = roadmap

    return generated


def render_debt_hotspots_chart(
    hotspots_items: list[dict[str, Any]],
    output_path: Path,
) -> Path | None:
    """Graphique à bulles des hotspots de dette (Complexité/Couplage × Churn Git × Taille)."""
    if not hotspots_items:
        return None

    fig, ax = plt.subplots(figsize=(7.6, 5.0))
    xs = [float(it["max_complexity"]) + float(it["package_coupling"]) for it in hotspots_items]
    ys = [float(it["git_touches"]) for it in hotspots_items]
    sizes = [max(80.0, min(900.0, float(it["lines"]) * 2.5)) for it in hotspots_items]
    colors = [float(it["total_alerts"]) for it in hotspots_items]

    sc = ax.scatter(xs, ys, s=sizes, c=colors, cmap="YlOrRd", alpha=0.78, edgecolors=PRIMARY, linewidth=1.2)
    cbar = fig.colorbar(sc, ax=ax)
    cbar.set_label("Nombre d'alertes (AST + heuristiques)", fontsize=8.5, color=SLATE)

    for idx, it in enumerate(hotspots_items[:6]):
        short = Path(it["path"]).name
        # Décalage alterné haut/bas : évite la superposition des libellés sur une même ligne de churn.
        ax.annotate(
            short,
            (xs[idx], ys[idx]),
            textcoords="offset points",
            xytext=(6, 10 if idx % 2 == 0 else -16),
            fontsize=8,
            fontweight="bold",
            color="#111827",
        )

    ax.set_xlabel("Complexité cyclomatique max + Couplage package", fontsize=9.5, color=SLATE)
    ax.set_ylabel("Churn Git (nb commits récents)", fontsize=9.5, color=SLATE)
    if len(set(ys)) <= 1:
        ax.text(
            0.5, 0.04, "Churn Git uniforme : historique indisponible ou clone superficiel",
            transform=ax.transAxes, ha="center", fontsize=8.5, color=SLATE, style="italic",
        )
    ax.set_title("Matrice Hotspots de dette technique (taille = lignes)", fontsize=11.5, fontweight="bold", color=PRIMARY, pad=10)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(True, linestyle="--", alpha=0.35)

    return _save_fig(fig, output_path)


def render_history_trend_png(
    points: list[dict[str, Any]],
    output_path: Path,
    *,
    title: str = "Tendance multi-audits",
) -> Path | None:
    """Graphique PNG 240 DPI d'évolution multi-audits (maturité 0–100 + constats P0/P1 ouverts + taux NV)."""
    if not points:
        return None

    labels = [str(p.get("audit_date") or p.get("audit_id") or f"v{i + 1}") for i, p in enumerate(points)]
    scores = [float(p.get("maturity_score") or 0.0) for p in points]
    p01 = [int(p.get("open_p0_p1_findings") or 0) for p in points]
    nv_pct = [float(p.get("not_verifiable_rate") or 0.0) * 100.0 for p in points]
    x = np.arange(len(points))

    fig, ax1 = plt.subplots(figsize=(7.6, 4.0))
    ax1.plot(x, scores, marker="o", linewidth=2.4, color=PRIMARY, label="Maturité (/100)")
    ax1.plot(x, nv_pct, marker="s", linewidth=1.6, linestyle="--", color=AMBER, label="Non vérifiable (%)")
    ax1.set_ylim(0, 105)
    ax1.set_ylabel("Score / Pourcentage", fontsize=9.5, color=PRIMARY)
    ax1.set_xticks(x)
    if len(points) >= 6:
        ax1.set_xticklabels(labels, fontsize=8.5, color=SLATE, rotation=30, ha="right")
    else:
        ax1.set_xticklabels(labels, fontsize=8.5, color=SLATE)
    ax1.grid(True, linestyle="--", alpha=0.35)
    ax1.spines["top"].set_visible(False)

    ax2 = ax1.twinx()
    ax2.bar(x, p01, width=0.28, alpha=0.25, color=RED, label="Constats Critiques/Élevés ouverts")
    ax2.yaxis.set_major_locator(MaxNLocator(integer=True))
    ax2.set_ylabel("Constats Critiques/Élevés", fontsize=9.5, color=RED)
    ax2.spines["top"].set_visible(False)

    h1, l1 = ax1.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax1.legend(h1 + h2, l1 + l2, loc="upper center", bbox_to_anchor=(0.5, 1.15), ncol=3, fontsize=8.5, frameon=False)
    ax1.set_title(title, fontsize=11.5, fontweight="bold", color=PRIMARY, pad=26)

    return _save_fig(fig, output_path)
