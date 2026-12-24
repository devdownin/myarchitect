"""Figures d'audit du tableau de bord, en HTML : lisibles sur un téléphone, détail au survol ou au toucher."""

from __future__ import annotations

from collections.abc import Sequence
import html
from typing import Any

from myarchitec.common.models import AuditResults, ComplianceStatus

from .audit_figures import (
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
from .docx_theme import clean_md_inline

_BOX = {
    ComplianceStatus.COMPLIANT: "c",
    ComplianceStatus.PARTIALLY_COMPLIANT: "p",
    ComplianceStatus.NON_COMPLIANT: "n",
    ComplianceStatus.NOT_VERIFIABLE: "v",
    ComplianceStatus.NOT_APPLICABLE: "a",
}

CARDS_CSS = """
  .fig-card { text-align: left; --fig-bar: #2F6DB5; --risk: 194, 38, 59; }
  body.dark-mode .fig-card { --fig-bar: #6FA8EE; --risk: 240, 128, 143; }
  .fig-card h4 { margin: 0; font-size: 1.05rem; line-height: 1.3; color: var(--text); }
  .fig-card .fig-sub { margin: 2px 0 12px; font-size: 0.8rem; color: var(--muted); }
  .fig-card h5 { margin: 14px 0 4px; font-size: 0.84rem; color: var(--text); }
  .fig-card button, .fig-card summary { font: inherit; color: var(--text); background: none; border: none; text-align: left; cursor: pointer; border-radius: 4px; }
  .fig-card button:hover, .fig-card summary:hover { background: var(--even); }
  .fig-card button:focus-visible, .fig-card summary:focus-visible { outline: 2px solid var(--secondary); outline-offset: 1px; }
  .fig-card summary { list-style: none; } .fig-card summary::-webkit-details-marker { display: none; }
  .fig-card details p { margin: 2px 4px 8px; font-size: 0.8rem; color: var(--muted); }
  .dom-row { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; gap: 4px 12px; align-items: center; width: 100%; padding: 5px 4px; font-size: 0.85rem; border-bottom: 1px solid var(--border) !important; }
  .boxes { display: flex; flex-wrap: wrap; justify-content: flex-start; gap: 4px; width: 96px; }
  .dom-row small { color: var(--muted); white-space: nowrap; }
  .box { display: inline-block; box-sizing: border-box; width: 12px; height: 12px; border-radius: 2px; border: 1px solid transparent; }
  .box-c { background: #0E9F7E; }
  .box-p { border-color: #F2A600; background: linear-gradient(transparent 50%, #F2A600 50%); }
  .box-n { background: linear-gradient(45deg, transparent 43%, #fff 43% 57%, transparent 57%), linear-gradient(-45deg, #C2263B 43%, #fff 43% 57%, #C2263B 57%); }
  .box-v { border-color: #94A3B8; } .box-a { background: var(--border); }
  .box-key { display: flex; flex-wrap: wrap; gap: 4px 16px; margin-top: 12px; font-size: 0.8rem; color: var(--muted); } .box-key .box { margin-right: 6px; vertical-align: -1px; }
  .fig-waiting { display: flex; flex-wrap: wrap; gap: 4px 12px; font-size: 0.8rem; } .fig-waiting button { padding: 0 2px; color: var(--muted); text-decoration: underline; text-decoration-color: var(--border); }
  .range { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 3px 10px; padding: 6px 4px; font-size: 0.85rem; line-height: 1.35; }
  .range b { font-variant-numeric: tabular-nums; white-space: nowrap; }
  .range .track { grid-column: 1 / -1; position: relative; height: 8px; border-radius: 4px; background: var(--code-bg); overflow: hidden; }
  .range .track i { position: absolute; top: 0; bottom: 0; min-width: 6px; border-radius: 4px; background: var(--fig-bar); }
  .range em { grid-column: 1 / -1; font-style: normal; font-size: 0.8rem; color: var(--muted); }
  .range .path { overflow-wrap: anywhere; }
  .risk-grid { display: grid; gap: 3px; font-size: 0.78rem; }
  .risk-grid > span { align-self: center; padding: 2px 6px 2px 0; color: var(--muted); } .risk-grid > .col { text-align: center; padding: 2px 0; }
  .risk-cell { min-height: 30px; padding: 4px; border-radius: 4px; overflow-wrap: anywhere; hyphens: auto; }
  .risk-cell button { display: block; width: 100%; padding: 4px 2px; font-weight: 600; line-height: 1.25; text-align: center; }
  .risk-cell button:hover, .risk-cell button[aria-expanded="true"] { background: var(--card); }
  .risk-text { margin-top: 10px; font-size: 0.82rem; color: var(--text); } .risk-text p { margin: 0; }
  @media (max-width: 480px) { .risk-grid { font-size: 0.7rem; gap: 2px; } .risk-cell { padding: 2px; } }
  @media print { .risk-text p[hidden] { display: block !important; } body .fig-card { --fig-bar: #2F6DB5; --risk: 194, 38, 59; } }
"""

CARDS_JS = """
function showRisk(btn) {
  const open = btn.getAttribute('aria-expanded') !== 'true';
  const card = btn.closest('.fig-card');
  card.querySelectorAll('.risk-cell button').forEach(b => b.setAttribute('aria-expanded', 'false'));
  card.querySelectorAll('.risk-text p').forEach(p => { p.hidden = true; });
  btn.setAttribute('aria-expanded', String(open));
  document.getElementById(btn.getAttribute('aria-controls')).hidden = !open;
}
"""


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _card(card_id: str, title: str, subtitle: str, body: str) -> str:
    return f'<div class="vis-card fig-card" id="{card_id}"><h4>{_esc(title)}</h4><p class="fig-sub">{_esc(subtitle)}</p>{body}</div>'


def compliance_card(results: AuditResults, baseline: AuditResults | None = None) -> str:
    """Une case par exigence ; toucher un domaine filtre la matrice."""
    view = compliance_view(results, baseline)
    out: list[str] = []
    for label, rows in view.groups:
        out.append(f"<h5>{_esc(label)}</h5>")
        for row in rows:
            boxes = "".join(f'<i class="box box-{_BOX[e.status]}" title="{_esc(f"{e.req_id}, {STATUS_WORDS[e.status].lower()} : {e.requirement}")}"></i>' for e in row.entries)
            out.append(f'<button type="button" class="dom-row" data-domain="{_esc(row.domain)}" onclick="filterByDomain(this.dataset.domain)" '
                       f'aria-label="{_esc(f"{row.domain} : {row.detail}")}"><span>{_esc(row.domain)}</span>'
                       f'<small>{_esc(row.change_text)}</small><span class="boxes">{boxes}</span></button>')
    for label, rows in view.waiting:
        names = "".join(f'<button type="button" data-domain="{_esc(r.domain)}" onclick="filterByDomain(this.dataset.domain)">{_esc(r.domain)} ({len(r.entries)})</button>'
                          for r in rows)
        out.append(f'<h5>{_esc(label)}</h5><div class="fig-waiting">{names}</div>')
    if view.statuses:
        out.append('<div class="box-key">' + "".join(f'<span><i class="box box-{_BOX[s]}"></i>{_esc(STATUS_WORDS[s])}</span>' for s in view.statuses) + "</div>")
        out.append('<div class="vis-hint">Toucher un domaine filtre la matrice.</div>')
    return _card("chartComplianceByDomain", view.title, view.subtitle, "".join(out))


def findings_card(results: AuditResults) -> str:
    title, rows = findings_view(results)
    peak = max((n for _k, _l, n in rows), default=0) or 1
    body = "".join(
        f'<button type="button" class="hbar" onclick="filterBySeverity(\'{key}\')" aria-label="{_esc(f"{label} : {n}")}">'
        f'<span class="lbl">{_esc(label)}</span><span class="trk"><span class="sev-{key}" style="width:{100 * n / peak:.2f}%"></span></span>'
        f'<span class="num">{n}</span></button>'
        for key, label, n in rows
    )
    return _card("chartFindingsSeverity", title, "Nombre de constats par criticité",
                 f'<div class="hbars">{body}</div><div class="vis-hint tech-only">Toucher une criticité filtre le registre des constats.</div>')


def _bar(start: float, width: float) -> str:
    return f'<span class="track"><i style="left:{start:.1f}%;width:{width:.1f}%"></i></span>'


def roadmap_card(results: AuditResults) -> str:
    view = roadmap_view(results)
    if view is None:
        return ""
    out: list[str] = []
    for label, actions in view.groups:
        out.append(f"<h5>{_esc(label)}</h5>")
        for a in actions:
            low, high = a.effort_estimate.min_days, a.effort_estimate.max_days
            start = 100 * low / view.scale if low < high else 0
            after = f" Après {', '.join(a.dependencies)}." if a.dependencies else ""
            out.append(f'<details><summary class="range"><span>{_esc(action_title(a))}</span><b>{days(low, high)}</b>{_bar(start, 100 * high / view.scale - start)}</summary>'
                       f"<p>{_esc(a.action_id)}. Terminé quand : {_esc(clean_md_inline(a.acceptance_criteria))}{_esc(after)}</p></details>")
    hint = "Toucher une action donne son critère de fin."
    if view.hidden:
        hint += f" {view.hidden} autre{'s' if view.hidden > 1 else ''} dans le tableau du plan."
    return _card("chartRoadmap", view.title, view.subtitle, "".join(out) + f'<div class="vis-hint">{hint}</div>')


def risk_card(results: AuditResults) -> str:
    view = risk_view(results)
    if view is None:
        return ""
    ids = {id(r): f"riskText{n}" for n, r in enumerate(results.risks, 1)}
    # Une colonne vide se resserre : sur un téléphone, les noms gardent la place.
    widths = " ".join(f"minmax(0,{2 if any(col == j for _row, col in view.cells) else 1}fr)" for j in range(4))
    out = [f'<div class="risk-grid" style="grid-template-columns:auto {widths}"><span>Probabilité</span><span class="col" style="grid-column:2/-1">Impact</span><span></span>'
           + "".join(f'<span class="col">{level_word(j)}</span>' for j in range(4))]
    for i in (3, 2, 1, 0):
        out.append(f"<span>{level_word(i)}</span>")
        for j in range(4):
            names = "".join(f'<button type="button" aria-expanded="false" aria-controls="{ids[id(r)]}" title="{_esc(r.description)}" onclick="showRisk(this)">{_esc(risk_name(r))}</button>'
                            for r in view.cells.get((i, j), ()))
            out.append(f'<div class="risk-cell" style="background:rgba(var(--risk),{0.03 + 0.06 * max(0, i + j - 1):.2f})">{names}</div>')
    texts = "".join(f'<p id="{ids[id(r)]}" hidden><strong>{_esc(risk_name(r))}.</strong> {_esc(clean_md_inline(r.description))}</p>' for r in results.risks)
    return _card("chartRisks", view.title, view.subtitle,
                 "".join(out) + f'</div><div class="risk-text" aria-live="polite">{texts}</div><div class="vis-hint">Toucher un risque donne sa description.</div>')


def hotspots_card(items: Sequence[dict[str, Any]]) -> str:
    view = hotspot_view(items)
    if view is None:
        return ""
    body = "".join(f'<details><summary class="range"><span><strong>{_esc(r.name)}</strong></span><b>{r.score:.0f}</b>{_bar(0, min(r.score, 100))}<em>{_esc(r.detail)}</em></summary>'
                   f'<p class="path">{_esc(r.path)}</p></details>' for r in view.rows)
    return _card("chartHotspots", view.title, view.subtitle, body + '<div class="vis-hint">Toucher un fichier donne son chemin.</div>')
