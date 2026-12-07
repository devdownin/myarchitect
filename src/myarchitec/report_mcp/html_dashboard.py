"""Génération du portail HTML interactif autonome (Audit + Spécifications, 100 % offline)."""

from __future__ import annotations

import base64
from collections.abc import Mapping
import html
import json
from pathlib import Path
import re
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.labels import (
    COMPLIANCE_STATUS_FR,
    CONFIDENCE_FR,
    FINDING_STATUS_FR,
    HUMAN_REVIEW_FR,
    MATURITY_LEVEL_FR,
    SEVERITY_FR,
)
from myarchitec.common.models import AuditResults
from myarchitec.common.redaction import contains_unredacted_secret

from .docx_theme import clean_md_inline
from .spec_charts import parse_spec_metrics

_SPEC_FILES = (
    "01-project-overview.md",
    "02-functional-specifications.md",
    "03-technical-specifications.md",
)


def _img_data_uri(path: Path) -> str | None:
    if not path.exists() or not path.is_file():
        return None
    raw = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{raw}"


def _esc(val: object) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def _badge_class(value: str) -> str:
    v = value.lower()
    if v in ("compliant", "low", "info", "validated", "fact", "conforme"):
        return "badge-ok"
    if v in ("partially_compliant", "medium", "hypothesis", "deduction", "moyenne"):
        return "badge-warn"
    if v in ("non_compliant", "critical", "high", "contested", "critique", "élevée", "elevee"):
        return "badge-bad"
    return "badge-muted"


def _render_html_table(headers: list[str], rows: list[list[str]], *, table_id: str | None = None, semantic_col: int | None = None) -> str:
    id_attr = f' id="{_esc(table_id)}"' if table_id else ""
    th = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    trs: list[str] = []
    for row in rows:
        tds: list[str] = []
        for idx, cell in enumerate(row):
            cleaned = clean_md_inline(cell)
            if semantic_col is not None and idx == semantic_col:
                tds.append(f'<td><span class="badge {_badge_class(cleaned)}">{_esc(cleaned)}</span></td>')
            else:
                tds.append(f"<td>{_esc(cleaned)}</td>")
        trs.append(f"<tr>{''.join(tds)}</tr>")
    body = "".join(trs) or f'<tr><td colspan="{len(headers)}">Aucune donnée renseignée.</td></tr>'
    return f"<table{id_attr}><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table>"


def _extract_use_case_details_html(doc02_text: str) -> str:
    blocks = re.split(r"(?=^###\s+UC-\d+\b)", doc02_text, flags=re.MULTILINE)
    cards: list[str] = []
    for blk in blocks:
        stripped = blk.strip()
        if not stripped.startswith("### UC-"):
            continue
        lines = stripped.splitlines()
        title = clean_md_inline(lines[0][4:])
        body_lines: list[str] = []
        for ln in lines[1:]:
            s = ln.strip()
            if not s or s.startswith("## "):
                continue
            if s.startswith("```"):
                break
            body_lines.append(f"<p>{_esc(clean_md_inline(s.lstrip('- ').strip()))}</p>")
        cards.append(
            f'<details class="finding-card" data-uc="true">'
            f'<summary><span class="badge badge-ok">UC</span> <strong>{_esc(title)}</strong></summary>'
            f'<div class="finding-body">{"".join(body_lines)}</div></details>'
        )
    return "".join(cards) or "<p>Aucun cas d'usage détaillé.</p>"


def _build_specs_panel_html(specs_dir: Path | None) -> dict[str, Any] | None:
    if specs_dir is None or not specs_dir.is_dir():
        return None
    if not all((specs_dir / fname).is_file() for fname in _SPEC_FILES):
        return None

    docs_text = {
        fname: (specs_dir / fname).read_text(encoding="utf-8", errors="replace")
        for fname in _SPEC_FILES
    }
    trace_path = specs_dir / "spec-traceability.json"
    traceability = json.loads(trace_path.read_text(encoding="utf-8")) if trace_path.is_file() else None
    metrics = parse_spec_metrics(docs_text, traceability=traceability)

    c_ver = metrics["citations_verified"]
    c_tot = metrics["citations_total"]
    ver_pct = f"{(100.0 * c_ver / c_tot):.0f} %" if c_tot else "N/A"

    # Galerie figures specs (`figures/*.png`)
    fig_cards: list[str] = []
    figures_dir = specs_dir / "figures"
    if figures_dir.is_dir():
        for png in sorted(figures_dir.glob("*.png")):
            uri = _img_data_uri(png)
            if uri:
                fig_cards.append(
                    f'<div class="vis-card"><h4>{_esc(png.stem.replace("-", " "))}</h4>'
                    f'<img src="{uri}" alt="{_esc(png.stem)}" onclick="openLightbox(this.src, this.alt)" /></div>'
                )

    kpi_html = f"""
    <div class="kpi-grid">
      <div class="kpi"><div class="val">{len(metrics['feat_items'])}</div><div class="lbl">Fonctionnalités (FEAT)</div></div>
      <div class="kpi"><div class="val">{len(metrics['use_cases'])}</div><div class="lbl">Cas d'usage (UC)</div></div>
      <div class="kpi"><div class="val">{len(metrics['business_rules'])}</div><div class="lbl">Règles métier (RG)</div></div>
      <div class="kpi"><div class="val">{_esc(ver_pct)}</div><div class="lbl">Preuves vérifiées ({c_ver}/{c_tot})</div></div>
    </div>
    """

    feat_table = _render_html_table(
        ["ID", "Domaine", "Fonctionnalité", "Description", "Preuves"],
        metrics["feat_items"],
        table_id="specFeatTable",
        semantic_col=0,
    )
    perm_table = _render_html_table(
        ["Acteur / Client", "Surface", "Droits / garde-fous", "Preuves"],
        metrics["permissions"] or metrics["actors"],
    )
    rg_table = _render_html_table(
        ["ID", "Règle métier", "Paramètres / seuils", "Niveau", "Preuves"],
        metrics["business_rules"],
        semantic_col=3,
    )
    uc_cards_html = _extract_use_case_details_html(docs_text["02-functional-specifications.md"])

    functional_html = f"""
    {kpi_html}
    <section>
      <h2>Domaines & fonctionnalités ({len(metrics['feat_items'])})</h2>
      <div class="filters">
        <input type="search" id="specFeatSearch" placeholder="Filtrer fonctionnalités, domaines..." oninput="filterTable('specFeatSearch','specFeatTable')" />
      </div>
      {feat_table}
    </section>
    <section>
      <h2>Matrice acteurs, rôles & permissions</h2>
      {perm_table}
    </section>
    <section>
      <h2>Cas d'usage détaillés ({len(metrics['use_cases'])})</h2>
      {uc_cards_html}
    </section>
    <section>
      <h2>Règles métier & seuils ({len(metrics['business_rules'])})</h2>
      {rg_table}
    </section>
    """

    stack_table = _render_html_table(
        ["Composant", "Version", "Rôle", "Statut / Notes", "Preuves"] if any(len(r) >= 5 for r in metrics["tech_stack"]) else ["Composant", "Version", "Rôle", "Preuves"],
        [r[:5] if any(len(x) >= 5 for x in metrics["tech_stack"]) else r[:4] for r in metrics["tech_stack"]],
    )
    iface_table = _render_html_table(
        ["Type", "Méthode / Outil", "Chemin / Nom", "Contrat", "Sécurité", "Preuves"][: len(metrics["interfaces"][0])] if metrics["interfaces"] else ["Type", "Surface", "Contrat", "Sécurité", "Preuves"],
        metrics["interfaces"],
    )
    stores_table = _render_html_table(
        ["Support / Store", "Entité / Table", "Rôle", "Rétention / Tx", "Preuves"][: len(metrics["stores"][0])] if metrics["stores"] else ["Support / Store", "Entité", "Rôle", "Rétention", "Preuves"],
        metrics["stores"],
    )
    risks_table = _render_html_table(
        ["ID", "Sévérité", "Constat / Dette", "Impact", "Référence"][: len(metrics["risks"][0])] if metrics["risks"] else ["ID", "Sévérité", "Constat / Dette", "Impact"],
        metrics["risks"],
        semantic_col=1,
    )

    technical_html = f"""
    <section>
      <h2>Cartographies & diagrammes des spécifications</h2>
      <div class="vis-grid">
        {''.join(fig_cards) if fig_cards else '<p>Aucune figure générée (exécuter `myarchitec spec-docx`).</p>'}
      </div>
    </section>
    <section>
      <h2>Stack technique & versions</h2>
      {stack_table}
    </section>
    <section>
      <h2>Interfaces, API & contrats d'événements</h2>
      {iface_table}
    </section>
    <section>
      <h2>Modèle de données & persistance</h2>
      {stores_table}
    </section>
    <section>
      <h2>Dettes & risques techniques ({len(metrics['risks'])})</h2>
      {risks_table}
    </section>
    """

    return {
        "metrics": metrics,
        "functional_html": functional_html,
        "technical_html": technical_html,
    }


_BASE_CSS = """
  :root {{
    --primary: #1B365D; --secondary: #2B4C7E; --bg: #F8FAFC; --card: #FFFFFF;
    --border: #E2E8F0; --text: #1E293B; --muted: #64748B;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: "Segoe UI", system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); line-height: 1.5; }}
  header {{ background: linear-gradient(135deg, var(--primary), var(--secondary)); color: #fff; padding: 24px 32px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 16px; }}
  header h1 {{ margin: 0; font-size: 1.5rem; }}
  header .sub {{ font-size: 0.9rem; opacity: 0.9; margin-top: 4px; }}
  .btn-print {{ background: #fff; color: var(--primary); border: none; padding: 8px 14px; border-radius: 6px; font-weight: 600; cursor: pointer; }}
  .tab-bar {{ background: #fff; border-bottom: 1px solid var(--border); padding: 0 32px; display: flex; gap: 8px; flex-wrap: wrap; }}
  .tab-btn {{ background: none; border: none; border-bottom: 3px solid transparent; padding: 12px 16px; font-weight: 600; color: var(--muted); cursor: pointer; font-size: 0.92rem; }}
  .tab-btn.active {{ color: var(--primary); border-bottom-color: var(--primary); }}
  .tab-panel {{ display: none; }}
  .tab-panel.active {{ display: block; }}
  main {{ max-width: 1360px; margin: 0 auto; padding: 24px; }}
  .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 16px; margin-bottom: 24px; }}
  .kpi {{ background: var(--card); border: 1px solid var(--border); border-left: 4px solid var(--primary); border-radius: 8px; padding: 16px; }}
  .kpi .val {{ font-size: 1.7rem; font-weight: 700; color: var(--primary); }}
  .kpi .lbl {{ font-size: 0.85rem; color: var(--muted); }}
  section {{ background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 20px; margin-bottom: 24px; }}
  h2 {{ margin-top: 0; color: var(--primary); border-bottom: 2px solid var(--border); padding-bottom: 8px; font-size: 1.15rem; }}
  .vis-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 16px; }}
  .vis-card {{ border: 1px solid var(--border); border-radius: 8px; padding: 12px; background: #fff; text-align: center; }}
  .vis-card h4 {{ margin: 0 0 8px 0; color: var(--secondary); font-size: 0.95rem; }}
  .vis-card img {{ max-width: 100%; height: auto; cursor: zoom-in; border-radius: 4px; }}
  .filters {{ display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 14px; align-items: center; }}
  .filters input, .filters select {{ padding: 6px 10px; border: 1px solid var(--border); border-radius: 6px; font-size: 0.9rem; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.88rem; }}
  th {{ background: var(--primary); color: #fff; text-align: left; padding: 8px 10px; position: sticky; top: 0; }}
  td {{ padding: 8px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }}
  tr:nth-child(even) {{ background: #F8FAFC; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 12px; font-size: 0.78rem; font-weight: 700; white-space: nowrap; }}
  .badge-ok {{ background: #DCFCE7; color: #166534; }}
  .badge-warn {{ background: #FEF3C7; color: #92400E; }}
  .badge-bad {{ background: #FEE2E2; color: #991B1B; }}
  .badge-muted {{ background: #F1F5F9; color: #475569; }}
  .badge-cat {{ background: #EDE9FE; color: #5B21B6; border: 1px solid #C4B5FD; margin-left: 4px; }}
  .tag-list {{ margin-top: 4px; display: flex; flex-wrap: wrap; gap: 4px; }}
  .tag-pill {{ display: inline-block; background: #EFF6FF; color: #1E40AF; border: 1px solid #BFDBFE; border-radius: 10px; padding: 1px 7px; font-size: 0.72rem; font-weight: 600; }}
  .cat-banner {{ border-radius: 8px; padding: 14px 18px; margin-bottom: 20px; border: 1px solid var(--border); display: flex; flex-wrap: wrap; gap: 10px; align-items: center; justify-content: space-between; }}
  .cat-banner-go {{ background: #F0FDF4; border-color: #86EFAC; }}
  .cat-banner-warn {{ background: #FFFBEB; border-color: #FCD34D; }}
  .cat-banner-nogo {{ background: #FEF2F2; border-color: #FCA5A5; }}
  .finding-card {{ border: 1px solid var(--border); border-radius: 8px; margin-bottom: 10px; background: #fff; }}
  .finding-card summary {{ padding: 12px 14px; cursor: pointer; display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
  .finding-body {{ padding: 0 16px 14px 16px; border-top: 1px solid var(--border); }}
  .meta-pill {{ font-size: 0.8rem; color: var(--muted); margin-left: auto; }}
  pre {{ background: #F1F5F9; padding: 10px; border-radius: 6px; overflow-x: auto; font-size: 0.82rem; }}
  #lightbox {{ display: none; position: fixed; inset: 0; background: rgba(15, 23, 42, 0.85); z-index: 1000; justify-content: center; align-items: center; flex-direction: column; padding: 20px; }}
  #lightbox img {{ max-width: 92vw; max-height: 85vh; border-radius: 8px; background: #fff; }}
  #lightbox p {{ color: #fff; margin-top: 10px; }}
  @media print {{
    .filters, .btn-print, .tab-bar {{ display: none !important; }}
    .tab-panel {{ display: block !important; }}
    section {{ break-inside: avoid; }}
    details {{ open: true; }}
  }}
"""

_COMMON_JS = """
function openLightbox(src, caption) {{
  document.getElementById('lightboxImg').src = src;
  document.getElementById('lightboxCaption').textContent = caption;
  document.getElementById('lightbox').style.display = 'flex';
}}
function switchTab(panelId, btn) {{
  document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
  const target = document.getElementById(panelId);
  if (target) target.classList.add('active');
  if (btn) btn.classList.add('active');
}}
function filterTable(inputId, tableId) {{
  const q = document.getElementById(inputId).value.toLowerCase();
  document.querySelectorAll('#' + tableId + ' tbody tr').forEach(tr => {{
    tr.style.display = (!q || tr.textContent.toLowerCase().includes(q)) ? '' : 'none';
  }});
}}
function filterMatrix() {{
  const q = document.getElementById('matrixSearch').value.toLowerCase();
  const st = document.getElementById('matrixStatus').value;
  const dom = document.getElementById('matrixDomain').value;
  const tagEl = document.getElementById('tagFilter');
  const tag = tagEl ? tagEl.value.toLowerCase() : '';
  const catEl = document.getElementById('catOnly');
  const catOnly = catEl ? catEl.checked : false;
  document.querySelectorAll('#matrixTable tbody tr').forEach(tr => {{
    const okQ = !q || tr.textContent.toLowerCase().includes(q);
    const okS = !st || tr.dataset.status === st;
    const okD = !dom || tr.dataset.domain === dom;
    const rowTags = (tr.dataset.tags || '').split(',').filter(Boolean);
    const okT = !tag || rowTags.includes(tag);
    const okC = !catOnly || tr.dataset.gate === 'blocking_cat';
    tr.style.display = (okQ && okS && okD && okT && okC) ? '' : 'none';
  }});
}}
function filterFindings() {{
  const q = document.getElementById('findingSearch').value.toLowerCase();
  const sev = document.getElementById('findingSeverity').value;
  document.querySelectorAll('#findingsList .finding-card').forEach(card => {{
    const okQ = !q || card.textContent.toLowerCase().includes(q);
    const okS = !sev || card.dataset.severity === sev;
    card.style.display = (okQ && okS) ? '' : 'none';
  }});
}}
function filterRemediation() {{
  const qwOnly = document.getElementById('quickWinOnly').checked;
  document.querySelectorAll('#remediationTable tbody tr').forEach(tr => {{
    tr.style.display = (!qwOnly || tr.dataset.quickwin === 'true') ? '' : 'none';
  }});
}}
"""


def build_html_dashboard(
    results: AuditResults,
    output_dir: Path,
    chart_paths: Mapping[str, Path],
    diagram_paths: list[Path],
    html_path: Path | None = None,
    specs_dir: Path | None = None,
) -> Path:
    """Construit le portail HTML unique offline (Audit d'architecture + onglets Spécifications si présents)."""
    target = html_path or (Path(output_dir) / "audit-dashboard.html")
    target.parent.mkdir(parents=True, exist_ok=True)

    meta = results.metadata
    summary = results.summary
    mat = summary.overall_maturity
    stats = summary.compliance_stats
    fbs = summary.findings_by_severity
    quick_wins = sum(
        1 for a in results.remediation_plan if a.is_quick_win and a.priority.value in ("P0", "P1")
    )

    gallery_cards: list[str] = []
    visual_items = [
        ("Indice de maturité", chart_paths["maturity_gauge"]) if "maturity_gauge" in chart_paths else None,
        ("Constats par criticité", chart_paths["findings_severity"]) if "findings_severity" in chart_paths else None,
        ("Radar par domaine", chart_paths["domain_radar"]) if "domain_radar" in chart_paths else None,
        ("Conformité par domaine", chart_paths["compliance_by_domain"]) if "compliance_by_domain" in chart_paths else None,
        ("Cartographie des risques", chart_paths["risk_heatmap"]) if "risk_heatmap" in chart_paths else None,
        ("Feuille de route P0–P3", chart_paths["remediation_roadmap"]) if "remediation_roadmap" in chart_paths else None,
        ("Hotspots de dette technique", chart_paths["debt_hotspots"]) if "debt_hotspots" in chart_paths else None,
    ]
    for item in visual_items:
        if item is None:
            continue
        title, p = item
        uri = _img_data_uri(p)
        if uri:
            gallery_cards.append(
                f'<div class="vis-card"><h4>{_esc(title)}</h4>'
                f'<img src="{uri}" alt="{_esc(title)}" onclick="openLightbox(this.src, this.alt)" /></div>'
            )

    for diag in diagram_paths:
        uri = _img_data_uri(diag)
        if uri:
            gallery_cards.append(
                f'<div class="vis-card"><h4>Diagramme : {_esc(diag.stem)}</h4>'
                f'<img src="{uri}" alt="{_esc(diag.stem)}" onclick="openLightbox(this.src, this.alt)" /></div>'
            )

    domains = sorted({c.domain for c in results.compliance_matrix})
    domain_options = "".join(f'<option value="{_esc(d)}">{_esc(d)}</option>' for d in domains)
    all_tags = sorted({t.lower() for c in results.compliance_matrix for t in c.tags if t})
    tag_options = "".join(f'<option value="{_esc(t)}">{_esc(t)}</option>' for t in all_tags)

    cat_entries = [c for c in results.compliance_matrix if c.gate == "blocking_cat"]
    cat_nc = [c for c in cat_entries if c.status.value == "non_compliant"]
    cat_partial = [c for c in cat_entries if c.status.value == "partially_compliant"]
    cat_nv = [c for c in cat_entries if c.status.value == "not_verifiable"]
    if cat_nc:
        cat_verdict = "NO-GO CAT"
        cat_banner_cls = "cat-banner-nogo"
        cat_badge_cls = "badge-bad"
    elif cat_partial or cat_nv:
        cat_verdict = "GO SOUS RÉSERVE CAT"
        cat_banner_cls = "cat-banner-warn"
        cat_badge_cls = "badge-warn"
    else:
        cat_verdict = "GO CAT"
        cat_banner_cls = "cat-banner-go"
        cat_badge_cls = "badge-ok"
    cat_banner_html = (
        f'<div class="cat-banner {cat_banner_cls}" id="catGovernanceBanner">'
        f'<div><strong>Porte Go/No-Go CAT :</strong> '
        f'<span class="badge {cat_badge_cls}">{_esc(cat_verdict)}</span></div>'
        f'<div>{len(cat_entries)} exigence(s) bloquante(s) CAT — '
        f'{len(cat_nc)} non conforme(s), {len(cat_partial)} partielle(s), {len(cat_nv)} non vérifiable(s)</div>'
        f"</div>"
    )

    matrix_rows: list[str] = []
    for c in results.compliance_matrix:
        st_fr = COMPLIANCE_STATUS_FR[c.status]
        sev_fr = SEVERITY_FR[c.severity]
        conf_fr = CONFIDENCE_FR[c.confidence]
        rev_fr = HUMAN_REVIEW_FR[c.human_review.status]
        cat_badge_html = ' <span class="badge badge-cat">CAT</span>' if c.gate == "blocking_cat" else ""
        tags_html = (
            '<div class="tag-list">'
            + "".join(f'<span class="tag-pill">{_esc(t)}</span>' for t in c.tags)
            + "</div>"
            if c.tags
            else ""
        )
        matrix_rows.append(
            f'<tr data-status="{_esc(c.status.value)}" data-domain="{_esc(c.domain)}" '
            f'data-review="{_esc(c.human_review.status.value)}" '
            f'data-gate="{_esc(c.gate)}" data-tags="{_esc(",".join(t.lower() for t in c.tags))}">'
            f"<td><strong>{_esc(c.req_id)}</strong>{cat_badge_html}</td>"
            f"<td>{_esc(c.domain)}</td>"
            f"<td>{_esc(c.requirement)}{tags_html}</td>"
            f'<td><span class="badge {_badge_class(c.status.value)}">{_esc(st_fr)}</span></td>'
            f'<td><span class="badge {_badge_class(c.severity.value)}">{_esc(sev_fr)}</span></td>'
            f"<td>{_esc(conf_fr)}</td>"
            f"<td>{_esc(', '.join(c.finding_ids) or '-')}</td>"
            f'<td><span class="badge {_badge_class(c.human_review.status.value)}">{_esc(rev_fr)}</span></td>'
            f"<td>{_esc(c.justification)}</td>"
            "</tr>"
        )

    finding_cards: list[str] = []
    for f in results.findings:
        sev_fr = SEVERITY_FR[f.severity]
        st_fr = FINDING_STATUS_FR[f.status]
        rev_fr = HUMAN_REVIEW_FR[f.human_review.status]
        proof_blocks = []
        for pr in f.proofs:
            loc = pr.path
            if pr.start_line is not None:
                loc += f":{pr.start_line}"
                if pr.end_line is not None and pr.end_line != pr.start_line:
                    loc += f"-{pr.end_line}"
            proof_blocks.append(
                f'<div class="proof"><strong>{_esc(loc)}</strong>'
                + (f' · <code>{_esc(pr.symbol)}</code>' if pr.symbol else "")
                + f"<pre><code>{_esc(pr.excerpt)}</code></pre></div>"
            )

        finding_cards.append(
            f'<details class="finding-card" data-severity="{_esc(f.severity.value)}" '
            f'data-domain="{_esc(f.domain)}" data-review="{_esc(f.human_review.status.value)}">'
            f'<summary>'
            f'<span class="badge {_badge_class(f.severity.value)}">{_esc(sev_fr)}</span> '
            f'<strong>{_esc(f.finding_id)}</strong> — {_esc(f.title)} '
            f'<span class="meta-pill">{_esc(f.priority.value)} · {_esc(f.domain)} · {_esc(rev_fr)}</span>'
            f"</summary>"
            f'<div class="finding-body">'
            f'<p><strong>Statut :</strong> {_esc(st_fr)} · <strong>Confiance :</strong> {_esc(CONFIDENCE_FR[f.confidence])}</p>'
            f"<p><strong>Observation :</strong> {_esc(f.observation)}</p>"
            f"<p><strong>Impact :</strong> {_esc(f.impact)}</p>"
            f"<p><strong>Recommandation :</strong> {_esc(f.recommendation)}</p>"
            f"<p><strong>Critère d'acceptation :</strong> {_esc(f.acceptance_criteria)}</p>"
            f"{''.join(proof_blocks)}"
            f"</div></details>"
        )

    rem_rows: list[str] = []
    ordered_rem = sorted(
        results.remediation_plan,
        key=lambda a: (a.priority.value, not a.is_quick_win, a.action_id),
    )
    for act in ordered_rem:
        qw = "true" if act.is_quick_win else "false"
        qw_badge = '<span class="badge badge-ok">Quick Win</span>' if act.is_quick_win else "-"
        rem_rows.append(
            f'<tr data-quickwin="{qw}" data-priority="{_esc(act.priority.value)}">'
            f"<td><strong>{_esc(act.action_id)}</strong></td>"
            f'<td><span class="badge {_badge_class("critical" if act.priority.value=="P0" else "high" if act.priority.value=="P1" else "medium")}">{_esc(act.priority.value)}</span></td>'
            f"<td>{qw_badge}</td>"
            f"<td>{_esc(act.title)}</td>"
            f"<td>{_esc(f'{act.effort_estimate.min_days:g}–{act.effort_estimate.max_days:g} j (estimé)')}</td>"
            f"<td>{_esc(', '.join(act.related_findings) or '-')}</td>"
            f"<td>{_esc(act.acceptance_criteria)}</td>"
            "</tr>"
        )

    strengths_html = (
        "".join(f"<li>{_esc(s)}</li>" for s in summary.strengths)
        if summary.strengths
        else "<li>Aucun point fort consigné.</li>"
    )

    resolved_specs = specs_dir or (Path(output_dir) / "specs")
    specs_panel = _build_specs_panel_html(resolved_specs)

    tab_bar_html = ""
    specs_panels_html = ""
    if specs_panel is not None:
        tab_bar_html = """
        <nav class="tab-bar">
          <button class="tab-btn active" onclick="switchTab('tabAudit', this)">Audit d'architecture</button>
          <button class="tab-btn" onclick="switchTab('tabSpecFunc', this)">Spécifications fonctionnelles (FEAT / UC / RG)</button>
          <button class="tab-btn" onclick="switchTab('tabSpecTech', this)">Spécifications techniques & Figures</button>
        </nav>
        """
        specs_panels_html = f"""
        <div id="tabSpecFunc" class="tab-panel">{specs_panel['functional_html']}</div>
        <div id="tabSpecTech" class="tab-panel">{specs_panel['technical_html']}</div>
        """

    css = _BASE_CSS.replace("{{", "{").replace("}}", "}")
    js = _COMMON_JS.replace("{{", "{").replace("}}", "}")

    page = f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Audit d'architecture — {_esc(meta.project)}</title>
<style>
{css}
</style>
</head>
<body>
<header>
  <div>
    <h1>{'Portail Architecture & Spécifications' if specs_panel else "Audit d'architecture"} — {_esc(meta.project)}</h1>
    <div class="sub">
      Audit ID : {_esc(results.audit_id)} · Commit/Empreinte : {_esc(meta.commit or meta.directory_sha256 or '-')} ·
      Date : {_esc(meta.audit_date.isoformat())} · Référentiel : {_esc(meta.referential)} v{_esc(meta.referential_version)}
    </div>
  </div>
  <button class="btn-print" onclick="window.print()">Imprimer / Export PDF</button>
</header>
{tab_bar_html}
<main>
  <div id="tabAudit" class="tab-panel active">
    <div class="kpi-grid">
      <div class="kpi">
        <div class="val">{mat.score_0_100:.1f}/100</div>
        <div class="lbl">Maturité : {_esc(MATURITY_LEVEL_FR[mat.level])}{' (indicatif)' if mat.is_indicative else ''}</div>
      </div>
      <div class="kpi">
        <div class="val">{fbs.critical + fbs.high}</div>
        <div class="lbl">Constats Critiques ({fbs.critical}) / Élevés ({fbs.high})</div>
      </div>
      <div class="kpi">
        <div class="val">{stats.evaluable}/{stats.total}</div>
        <div class="lbl">Exigences évaluables (NV : {summary.not_verifiable_rate * 100:.1f} %)</div>
      </div>
      <div class="kpi">
        <div class="val">{quick_wins}</div>
        <div class="lbl">Quick Wins prioritaires (P0/P1)</div>
      </div>
    </div>
    {cat_banner_html}

    <section>
      <h2>Points forts relevés</h2>
      <ul>{strengths_html}</ul>
    </section>

    <section>
      <h2>Visualisations analytiques et cartographie</h2>
      <div class="vis-grid">
        {''.join(gallery_cards) if gallery_cards else '<p>Aucun graphique disponible.</p>'}
      </div>
    </section>

    <section>
      <h2>Matrice de conformité ({stats.total} exigences)</h2>
      <div class="filters">
        <input type="search" id="matrixSearch" placeholder="Rechercher exigence, ID, justification..." oninput="filterMatrix()" />
        <select id="matrixStatus" onchange="filterMatrix()">
          <option value="">Tous statuts</option>
          <option value="compliant">CONFORME</option>
          <option value="partially_compliant">PARTIELLEMENT CONFORME</option>
          <option value="non_compliant">NON CONFORME</option>
          <option value="not_verifiable">NON VÉRIFIABLE</option>
          <option value="not_applicable">NON APPLICABLE</option>
        </select>
        <select id="matrixDomain" onchange="filterMatrix()">
          <option value="">Tous domaines</option>
          {domain_options}
        </select>
        <select id="tagFilter" onchange="filterMatrix()">
          <option value="">Tous les tags</option>
          {tag_options}
        </select>
        <label><input type="checkbox" id="catOnly" onchange="filterMatrix()" /> Bloquantes CAT uniquement</label>
      </div>
      <table id="matrixTable">
        <thead>
          <tr><th>ID</th><th>Domaine</th><th>Exigence</th><th>Statut</th><th>Criticité</th><th>Confiance</th><th>Constats</th><th>Revue</th><th>Justification</th></tr>
        </thead>
        <tbody>{''.join(matrix_rows)}</tbody>
      </table>
    </section>

    <section>
      <h2>Registre des constats ({len(results.findings)})</h2>
      <div class="filters">
        <input type="search" id="findingSearch" placeholder="Filtrer les constats..." oninput="filterFindings()" />
        <select id="findingSeverity" onchange="filterFindings()">
          <option value="">Toutes criticités</option>
          <option value="critical">CRITIQUE</option>
          <option value="high">ÉLEVÉE</option>
          <option value="medium">MOYENNE</option>
          <option value="low">FAIBLE</option>
          <option value="info">INFORMATION</option>
        </select>
      </div>
      <div id="findingsList">
        {''.join(finding_cards) if finding_cards else '<p>Aucun constat ouvert.</p>'}
      </div>
    </section>

    <section>
      <h2>Plan de remédiation P0–P3</h2>
      <div class="filters">
        <label><input type="checkbox" id="quickWinOnly" onchange="filterRemediation()" /> Quick Wins uniquement</label>
      </div>
      <table id="remediationTable">
        <thead>
          <tr><th>ID</th><th>Priorité</th><th>Quick Win</th><th>Action</th><th>Effort estimé</th><th>Constats</th><th>Critère d'acceptation</th></tr>
        </thead>
        <tbody>{''.join(rem_rows) if rem_rows else '<tr><td colspan="7">Aucune action définie.</td></tr>'}</tbody>
      </table>
    </section>
  </div>
  {specs_panels_html}
</main>

<div id="lightbox" onclick="this.style.display='none'">
  <img id="lightboxImg" src="" alt="" />
  <p id="lightboxCaption"></p>
</div>

<script>
{js}
</script>
</body>
</html>
"""

    leaked = contains_unredacted_secret(page)
    if leaked:
        raise AuditError(
            ErrorCode.SECRET_EXPOSURE_BLOCKED,
            f"Secret non masqué détecté dans audit-dashboard.html: {', '.join(leaked)}.",
        )

    target.write_text(page, encoding="utf-8")
    return target


def build_specs_html_dashboard(
    specs_dir: Path,
    audit_results_path: Path | None = None,
    html_path: Path | None = None,
) -> Path:
    """Construit un tableau de bord HTML autonome pour les spécifications (`specs-dashboard.html`)."""
    resolved_dir = Path(specs_dir)
    target = html_path or (resolved_dir / "specs-dashboard.html")
    panel = _build_specs_panel_html(resolved_dir)
    if panel is None:
        raise AuditError(
            ErrorCode.INVALID_INPUT,
            f"Dossier de spécifications incomplet pour rendu HTML: '{resolved_dir}'.",
        )

    m = panel["metrics"]
    audit_info = ""
    if audit_results_path and audit_results_path.is_file():
        ad = json.loads(audit_results_path.read_text(encoding="utf-8"))
        audit_info = f" · Audit lié : {ad.get('audit_id')}"

    css = _BASE_CSS.replace("{{", "{").replace("}}", "}")
    js = _COMMON_JS.replace("{{", "{").replace("}}", "}")

    page = f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Spécifications — {_esc(m['project_name'])}</title>
<style>
{css}
</style>
</head>
<body>
<header>
  <div>
    <h1>Spécifications fonctionnelles & techniques — {_esc(m['project_name'])}</h1>
    <div class="sub">Topologie : {_esc(m['topology'])} · Date : {_esc(m['generated_at'])}{_esc(audit_info)}</div>
  </div>
  <button class="btn-print" onclick="window.print()">Imprimer / Export PDF</button>
</header>
<nav class="tab-bar">
  <button class="tab-btn active" onclick="switchTab('tabFunc', this)">Spécifications fonctionnelles</button>
  <button class="tab-btn" onclick="switchTab('tabTech', this)">Spécifications techniques & Figures</button>
</nav>
<main>
  <div id="tabFunc" class="tab-panel active">{panel['functional_html']}</div>
  <div id="tabTech" class="tab-panel">{panel['technical_html']}</div>
</main>
<div id="lightbox" onclick="this.style.display='none'">
  <img id="lightboxImg" src="" alt="" />
  <p id="lightboxCaption"></p>
</div>
<script>
{js}
</script>
</body>
</html>
"""

    leaked = contains_unredacted_secret(page)
    if leaked:
        raise AuditError(
            ErrorCode.SECRET_EXPOSURE_BLOCKED,
            f"Secret non masqué détecté dans specs-dashboard.html: {', '.join(leaked)}.",
        )

    target.write_text(page, encoding="utf-8")
    return target
