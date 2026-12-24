"""Génération du portail HTML interactif autonome (Audit + Spécifications, 100 % offline)."""

from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence
import html
import json
from pathlib import Path
import re
from typing import Any

from myarchitec.common.code_notes import KIND_TITLES, CodeNote, notes_banner
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.governance import (
    MIN_SIGNIFICANT_COVERAGE,
    cat_counts_text,
    compute_cat_verdict,
    evaluated_coverage,
    format_score,
)
from myarchitec.common.labels import (
    COMPLIANCE_STATUS_FR,
    CONFIDENCE_FR,
    FINDING_STATUS_FR,
    HUMAN_REVIEW_FR,
    SEVERITY_FR,
)
from myarchitec.common.models import AuditResults, ComplianceStatus, Finding
from myarchitec.common.project import current_project
from myarchitec.common.redaction import contains_unredacted_secret_in_html
from myarchitec.common.visual_theme import page_svg
from myarchitec.repo_mcp.kafka_flow import kafka_client_tables, kafka_flow_table, load_kafka_flow

from .docx_theme import clean_md_inline
from .examination import VERDICT_FR, examination_rows, examination_sentence, search_sentence
from .graph_view import build_component_context_index
from .portal_theme import (
    SHARED_C4_DRAWER_JS,
    SHARED_DARK_AND_PRINT_CSS,
    SHARED_PRINT_DETAILS_JS,
    render_portal_cross_nav,
)
from .remediation_guide import proposals_note
from .spec_charts import parse_spec_metrics

_DIFF_STATUS_RANK: dict[ComplianceStatus, int] = {
    ComplianceStatus.NON_COMPLIANT: 0,
    ComplianceStatus.PARTIALLY_COMPLIANT: 1,
    ComplianceStatus.COMPLIANT: 2,
}

_SPEC_FILES = (
    "01-project-overview.md",
    "02-functional-specifications.md",
    "03-technical-specifications.md",
)


def _img_data_uri(path: Path) -> str | None:
    if not path.exists() or not path.is_file():
        return None
    raw_bytes = path.read_bytes()
    if len(raw_bytes) > 250_000 and path.suffix.lower() == ".png":
        try:
            import io
            from PIL import Image

            with Image.open(io.BytesIO(raw_bytes)) as img:
                w, h = img.size
                if max(w, h) > 2200:
                    scale = 2200.0 / float(max(w, h))
                    img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                img.save(buf, format="PNG", optimize=True)
                candidate = buf.getvalue()
                if len(candidate) > 400_000:
                    q_img = img.convert("RGBA").quantize(colors=256, method=Image.Quantize.FASTOCTREE)
                    q_buf = io.BytesIO()
                    q_img.save(q_buf, format="PNG", optimize=True)
                    if len(q_buf.getvalue()) < len(candidate):
                        candidate = q_buf.getvalue()
                if len(candidate) < len(raw_bytes):
                    raw_bytes = candidate
        except Exception:  # noqa: BLE001
            pass
    raw = base64.b64encode(raw_bytes).decode("ascii")
    return f"data:image/png;base64,{raw}"


_AUTO_TITLE_PREFIX = "[Indice automatique]"

_DIAGRAM_LABELS = {
    "context": "Diagramme de contexte (C4)",
    "containers": "Vue conteneurs & modules (C4)",
    "dependency-graph": "Graphe des dépendances internes",
    "kafka-flow": "Flux Kafka — producteurs, topics, consommateurs et bases de données",
    "kafka-flow-detail": "Flux Kafka détaillé (tous les topics)",
}


def _display_finding_title(title: str) -> str:
    """Retire le préfixe technique « [Indice automatique] » : l'origine est portée par le badge AUTO."""
    stripped = title.strip()
    if stripped.startswith(_AUTO_TITLE_PREFIX):
        return stripped[len(_AUTO_TITLE_PREFIX):].strip() or stripped
    return stripped


def _diagram_label(stem: str) -> str:
    """Titre lisible d'un diagramme à partir du nom de fichier (`sequence-ownercontroller-findowner`)."""
    if stem in _DIAGRAM_LABELS:
        return _DIAGRAM_LABELS[stem]
    if stem.startswith("sequence-"):
        parts = stem[len("sequence-"):].split("-", 1)
        if len(parts) == 2:
            return f"Séquence · {parts[0]} › {parts[1]}"
        return f"Séquence · {parts[0]}"
    return stem.replace("-", " ").capitalize()


def _short_ref(value: str | None) -> str:
    """Raccourcit un SHA de commit (40 car.) ou une empreinte SHA-256 pour l'en-tête."""
    if not value:
        return "-"
    return value[:7] if re.fullmatch(r"[0-9a-fA-F]{12,64}", value) else value


def _esc(val: object) -> str:
    return html.escape("" if val is None else str(val), quote=True)


def _esc_code(text: str) -> str:
    """Texte échappé, avec le code entre accents graves en ``<code>``."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", _esc(text))


def _badge_class(value: str) -> str:
    v = value.strip("[] ").lower()
    if v in ("compliant", "low", "info", "validated", "fact", "fait", "conforme", "declared", "observed"):
        return "badge-ok"
    if v in ("partially_compliant", "medium", "hypothesis", "hypothèse", "hypothese", "deduction", "déduction", "moyenne", "inferred", "stale"):
        return "badge-warn"
    if v in ("non_compliant", "critical", "high", "contested", "critique", "élevée", "elevee", "conflict", "divergent"):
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
        in_fence = False
        for ln in lines[1:]:
            s = ln.strip()
            if s.startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence or not s or s.startswith("## "):
                continue
            body_lines.append(f"<p>{_esc(clean_md_inline(s.lstrip('- ').strip()))}</p>")
        cards.append(
            f'<details class="finding-card" data-uc="true">'
            f'<summary><span class="badge badge-ok">UC</span> <strong>{_esc(title)}</strong></summary>'
            f'<div class="finding-body">{"".join(body_lines)}</div></details>'
        )
    return "".join(cards) or "<p>Aucun cas d'usage détaillé.</p>"


_SPEC_FIGURE_LABELS: dict[str, str] = {
    "spec-coverage-dashboard": "Couverture & traçabilité code",
    "functional-map": "Cartographie fonctionnelle (FEAT)",
    "actor-surface-matrix": "Matrice acteurs × surfaces exposées",
    "tech-landscape": "Paysage technique & interfaces",
}


def _spec_figure_title(stem: str) -> str:
    if stem in _SPEC_FIGURE_LABELS:
        return _SPEC_FIGURE_LABELS[stem]
    if stem.startswith("mermaid-"):
        return f"Diagramme de flux ({stem.removeprefix('mermaid-')})"
    return stem.replace("-", " ").capitalize()


def _extract_md_section_bullets(md_text: str, heading_pattern: str) -> list[str]:
    m = re.search(heading_pattern, md_text, flags=re.IGNORECASE | re.MULTILINE)
    if not m:
        return []
    tail = md_text[m.end() :]
    items: list[str] = []
    for ln in tail.splitlines():
        s = ln.strip()
        if s.startswith("## ") or s.startswith("### "):
            break
        if s.startswith("- "):
            items.append(clean_md_inline(s[2:].strip()))
    return items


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
                fig_title = _spec_figure_title(png.stem)
                fig_cards.append(
                    f'<div class="vis-card"><h4>{_esc(fig_title)}</h4>'
                    f'<img src="{uri}" alt="{_esc(fig_title)}" tabindex="0" onclick="openLightbox(this.src, this.alt)" '
                    f'onkeydown="if(event.key===\'Enter\'||event.key===\' \'){{event.preventDefault();openLightbox(this.src,this.alt);}}" /></div>'
                )

    # Vue d'ensemble (01-project-overview.md)
    doc01 = docs_text["01-project-overview.md"]
    doc02 = docs_text["02-functional-specifications.md"]
    doc03 = docs_text["03-technical-specifications.md"]
    m_purp = re.search(r"^##\s+2\.\s+Finalité[^\n]*\n+(.+?)(?=\n##\s+|\Z)", doc01, flags=re.DOTALL | re.MULTILINE)
    purpose_html = f"<p>{_esc(clean_md_inline(m_purp.group(1).strip()))}</p>" if m_purp else "<p>Non renseignée.</p>"
    in_scope = _extract_md_section_bullets(doc01, r"^###\s+Inclus dans le périmètre\s*$")
    out_scope = _extract_md_section_bullets(doc01, r"^###\s+Hors périmètre\s*$")
    doc_gaps = _extract_md_section_bullets(doc01, r"^###\s+Écarts constatés[^\n]*$")
    degraded = _extract_md_section_bullets(doc02, r"^###\s+Comportements dégradés[^\n]*$")
    hypotheses = _extract_md_section_bullets(doc02, r"^###\s+Zones d'ombre[^\n]*$")
    nfrs_bullets = _extract_md_section_bullets(doc03, r"^##\s+5\.\s+Exigences non fonctionnelles[^\n]*$")

    def _ul_html(items: list[str], empty_msg: str) -> str:
        if not items:
            return f"<p class=\"vis-hint\">{_esc(empty_msg)}</p>"
        return "<ul>" + "".join(f"<li>{_esc(it)}</li>" for it in items[:20]) + "</ul>"

    actors_table = _render_html_table(["Acteur", "Rôle", "Accès", "Preuve"], metrics["actors"])
    ext_table = _render_html_table(["Système", "Protocole", "Rôle", "Preuve"], metrics["external_systems"])
    apps_table = _render_html_table(["ID", "Application", "Rôle", "Stack", "Emplacement"], metrics["applications"])

    overview_html = f"""
    <section>
      <h2>Finalité & périmètre</h2>
      {purpose_html}
      <div class="vis-grid">
        <div class="vis-card"><h4>Inclus dans le périmètre</h4>{_ul_html(in_scope, "Non renseigné.")}</div>
        <div class="vis-card"><h4>Hors périmètre</h4>{_ul_html(out_scope, "Non renseigné.")}</div>
      </div>
    </section>
    <section>
      <h2>Acteurs & systèmes externes</h2>
      {actors_table}
      {ext_table}
    </section>
    <section>
      <h2>Applications & services ({len(metrics['applications'])})</h2>
      {apps_table}
    </section>
    <section>
      <h2>Écarts documentation / code, modes dégradés & hypothèses</h2>
      <div class="vis-grid">
        <div class="vis-card"><h4>Écarts documentation / code</h4>{_ul_html(doc_gaps, "Aucun écart signalé.")}</div>
        <div class="vis-card"><h4>Comportements dégradés</h4>{_ul_html(degraded, "Aucun mode dégradé signalé.")}</div>
        <div class="vis-card"><h4>Hypothèses à confirmer</h4>{_ul_html(hypotheses, "Aucune hypothèse en attente.")}</div>
      </div>
    </section>
    """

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
        "overview_html": overview_html,
        "functional_html": functional_html,
        "technical_html": technical_html + (
            f'<section><h2>Exigences non fonctionnelles</h2>{_ul_html(nfrs_bullets, "Non renseignées.")}</section>'
            if nfrs_bullets
            else ""
        ),
    }


_BASE_CSS = """
  :root {{
    --primary: #1B365D; --secondary: #2B4C7E; --bg: #F8FAFC; --card: #FFFFFF;
    --border: #E2E8F0; --text: #1E293B; --muted: #64748B; --even: #F8FAFC; --code-bg: #F1F5F9;
  }}
  body.dark-mode {{
    --primary: #60A5FA; --secondary: #38BDF8; --bg: #0F172A; --card: #1E293B;
    --border: #334155; --text: #F1F5F9; --muted: #94A3B8; --even: #162032; --code-bg: #0F172A;
  }}
  body.dark-mode header {{ background: linear-gradient(135deg, #0F172A, #1E3A5F); border-bottom: 1px solid var(--border); }}
  body.dark-mode th {{ background: #1E3A5F; }}
  body.dark-mode .tab-bar, body.dark-mode .vis-card, body.dark-mode .finding-card {{ background: var(--card); }}
  body.dark-mode input, body.dark-mode select {{ background: #0F172A; color: var(--text); border-color: var(--border); }}
  body.dark-mode .cat-banner-go {{ background: #052E16; border-color: #166534; }}
  body.dark-mode .cat-banner-warn {{ background: #451A03; border-color: #92400E; }}
  body.dark-mode .cat-banner-nogo {{ background: #450A0A; border-color: #991B1B; }}
  body.dark-mode .cat-banner-nv {{ background: #1E293B; border-color: #475569; }}
  * {{ box-sizing: border-box; }}
  html {{ scroll-behavior: smooth; }}
  body {{ margin: 0; font-family: Inter, "Segoe UI", system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); line-height: 1.5; }}
  header {{ background: linear-gradient(135deg, #1B365D, #2B4C7E); color: #fff; padding: 20px 32px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 16px; }}
  header h1 {{ margin: 0; font-size: 1.45rem; }}
  header .sub {{ font-size: 0.9rem; opacity: 0.9; margin-top: 4px; }}
  .header-actions {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
  .btn-print, .btn-toolbar {{ background: #fff; color: #1B365D; border: none; padding: 7px 12px; border-radius: 6px; font-weight: 600; cursor: pointer; font-size: 0.85rem; transition: transform 140ms cubic-bezier(0.23, 1, 0.32, 1), filter 140ms ease; }}
  .btn-print:active, .btn-toolbar:active, .btn-sm:active {{ transform: scale(0.97); }}
  .btn-toolbar.btn-ghost {{ background: rgba(255, 255, 255, 0.16); color: #fff; border: 1px solid rgba(255, 255, 255, 0.35); }}
  .btn-toolbar.active {{ background: #FACC15; color: #0F172A; }}
  .btn-sm {{ background: var(--card); color: var(--primary); border: 1px solid var(--border); padding: 5px 10px; border-radius: 6px; font-weight: 600; cursor: pointer; font-size: 0.8rem; transition: transform 140ms cubic-bezier(0.23, 1, 0.32, 1), filter 140ms ease; }}
  @media (hover: hover) and (pointer: fine) {{ .btn-sm:hover {{ filter: brightness(0.96); }} }}
  .btn-copy {{ margin-left: 8px; padding: 2px 8px; font-size: 0.74rem; border-radius: 4px; border: 1px solid var(--border); background: var(--card); color: var(--primary); cursor: pointer; }}
  .tab-bar {{ background: var(--card); border-bottom: 1px solid var(--border); padding: 0 32px; display: flex; gap: 8px; flex-wrap: wrap; }}
  .tab-btn {{ background: none; border: none; border-bottom: 3px solid transparent; padding: 12px 16px; font-weight: 600; color: var(--muted); cursor: pointer; font-size: 0.92rem; }}
  .tab-btn.active {{ color: var(--primary); border-bottom-color: var(--primary); }}
  .tab-panel {{ display: none; }}
  .tab-panel.active {{ display: block; }}
  .layout-shell {{ max-width: 1460px; margin: 0 auto; padding: 20px 24px; display: grid; grid-template-columns: 210px minmax(0, 1fr); gap: 20px; align-items: start; }}
  .sidebar-nav {{ position: sticky; top: 16px; background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 14px; display: flex; flex-direction: column; gap: 6px; }}
  .sidebar-nav .nav-title {{ font-size: 0.75rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); margin-bottom: 4px; }}
  .sidebar-nav a {{ color: var(--text); text-decoration: none; font-size: 0.85rem; padding: 6px 8px; border-radius: 6px; border-left: 3px solid transparent; }}
  .sidebar-nav a:hover {{ background: var(--even); border-left-color: var(--primary); color: var(--primary); }}
  main {{ min-width: 0; }}
  @media (max-width: 1100px) {{
    .layout-shell {{ grid-template-columns: 1fr; }}
    .sidebar-nav {{ position: static; flex-direction: row; flex-wrap: wrap; }}
  }}
  body.executive-mode .tech-only {{ display: none !important; }}
  .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 16px; margin-bottom: 20px; }}
  .kpi {{ background: var(--card); border: 1px solid var(--border); border-left: 4px solid var(--primary); border-radius: 8px; padding: 16px; }}
  .kpi .val {{ font-size: 1.7rem; font-weight: 700; color: var(--primary); display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; }}
  .kpi .lbl {{ font-size: 0.85rem; color: var(--muted); }}
  .delta-pill {{ font-size: 0.78rem; padding: 2px 8px; border-radius: 10px; font-weight: 700; }}
  section {{ background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 20px; margin-bottom: 22px; overflow-x: auto; }}
  h2 {{ margin-top: 0; color: var(--primary); border-bottom: 2px solid var(--border); padding-bottom: 8px; font-size: 1.15rem; display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px; }}
  .count-pill {{ font-size: 0.78rem; font-weight: 600; background: var(--code-bg); color: var(--muted); border: 1px solid var(--border); padding: 2px 9px; border-radius: 10px; }}
  .vis-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 16px; }}
  .vis-grid.vis-wide {{ grid-template-columns: minmax(0, 1fr); }}
  .vis-card {{ border: 1px solid var(--border); border-radius: 8px; padding: 12px; background: var(--card); text-align: center; }}
  .vis-card h4 {{ margin: 0 0 8px 0; color: var(--secondary); font-size: 0.95rem; }}
  .vis-card img {{ max-width: 100%; height: auto; cursor: zoom-in; border-radius: 4px; background: #fff; }}
  .filters {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; align-items: center; }}
  .filters input, .filters select {{ padding: 6px 10px; border: 1px solid var(--border); border-radius: 6px; font-size: 0.88rem; }}
  .review-bar {{ display: flex; flex-wrap: wrap; gap: 10px; align-items: center; padding: 10px 12px; margin-bottom: 12px; background: var(--even); border: 1px solid var(--border); border-radius: 8px; }}
  .review-controls {{ margin-top: 6px; display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }}
  .review-select, .review-note {{ padding: 4px 7px; border: 1px solid var(--border); border-radius: 5px; font-size: 0.78rem; }}
  .review-note {{ min-width: 160px; flex: 1; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.86rem; }}
  th {{ background: #1B365D; color: #fff; text-align: left; padding: 8px 10px; position: sticky; top: 0; }}
  td {{ padding: 8px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }}
  tr:nth-child(even) {{ background: var(--even); }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 12px; font-size: 0.76rem; font-weight: 700; white-space: nowrap; }}
  .badge-ok {{ background: #DCFCE7; color: #166534; }}
  .badge-warn {{ background: #FEF3C7; color: #92400E; }}
  .badge-bad {{ background: #FEE2E2; color: #991B1B; }}
  .badge-muted {{ background: #F1F5F9; color: #475569; }}
  .badge-nv {{ background: #E2E8F0; color: #334155; border: 1px solid #94A3B8; }}
  .badge-info {{ background: #DBEAFE; color: #1E40AF; }}
  .badge-auto {{ background: #E0F2FE; color: #075985; border: 1px dashed #38BDF8; margin-left: 4px; }}
  .badge-cat {{ background: #EDE9FE; color: #5B21B6; border: 1px solid #C4B5FD; margin-left: 4px; }}
  .tag-list {{ margin-top: 4px; display: flex; flex-wrap: wrap; gap: 4px; }}
  .tag-pill {{ display: inline-block; background: #EFF6FF; color: #1E40AF; border: 1px solid #BFDBFE; border-radius: 10px; padding: 1px 7px; font-size: 0.72rem; font-weight: 600; }}
  .cat-banner {{ border-radius: 8px; padding: 14px 18px; margin-bottom: 18px; border: 1px solid var(--border); display: flex; flex-wrap: wrap; gap: 10px; align-items: center; justify-content: space-between; }}
  .cat-banner-go {{ background: #F0FDF4; border-color: #86EFAC; }}
  .cat-banner-warn {{ background: #FFFBEB; border-color: #FCD34D; }}
  .cat-banner-nogo {{ background: #FEF2F2; border-color: #FCA5A5; }}
  .cat-banner-nv {{ background: #F1F5F9; border-color: #94A3B8; }}
  .diff-banner {{ border-radius: 8px; padding: 10px 16px; margin-bottom: 18px; background: var(--card); border: 1px solid var(--border); display: flex; flex-wrap: wrap; gap: 10px; align-items: center; justify-content: space-between; font-size: 0.88rem; }}
  .next-steps {{ display: grid; grid-template-columns: minmax(0, 1.3fr) minmax(0, 1fr); gap: 16px; margin-bottom: 20px; }}
  .next-card {{ background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 16px; }}
  .next-card h3 {{ margin: 0 0 6px 0; font-size: 0.95rem; color: var(--muted); font-weight: 600; }}
  .next-row {{ display: flex; justify-content: space-between; align-items: center; gap: 10px; padding: 6px 0; border-bottom: 1px solid var(--border); }}
  .next-row:last-child {{ border-bottom: none; }}
  .btn-cta {{ background: var(--primary); color: #fff; border: 1px solid var(--primary); padding: 6px 12px; border-radius: 6px; font-weight: 600; cursor: pointer; font-size: 0.82rem; }}
  body.dark-mode .btn-cta {{ color: #0F172A; }}
  .cov-big {{ font-size: 1.7rem; font-weight: 700; color: var(--primary); }}
  .cov-bar {{ display: flex; height: 12px; border-radius: 6px; overflow: hidden; background: var(--code-bg); margin: 10px 0 8px 0; }}
  .cov-bar span {{ display: block; height: 100%; }}
  .cov-legend {{ display: flex; flex-wrap: wrap; gap: 12px; font-size: 0.8rem; color: var(--muted); }}
  .cov-legend i {{ display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: 4px; vertical-align: -1px; }}
  .seg-c {{ background: #0E9F7E; }} .seg-p {{ background: #F2A600; }} .seg-n {{ background: #C2263B; }} .seg-a {{ background: #94A3B8; }}
  .seg-v {{ background: repeating-linear-gradient(45deg, #E2E8F0 0 4px, #CBD5E1 4px 8px); }}
  .chips {{ display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }}
  .chip {{ background: var(--card); color: var(--primary); border: 1px solid var(--border); border-radius: 999px; padding: 5px 12px; font-weight: 600; font-size: 0.82rem; cursor: pointer; }}
  .chip.active {{ background: var(--primary); color: #fff; border-color: var(--primary); }}
  body.dark-mode .chip.active {{ color: #0F172A; }}
  #matrixTable tbody tr {{ cursor: pointer; }}
  #matrixTable tbody tr:hover td {{ background: rgba(59, 130, 246, 0.06); }}
  #matrixTable tbody tr.row-open td {{ background: rgba(59, 130, 246, 0.12); }}
  #matrixTable tbody tr:focus-visible {{ outline: 2px solid var(--primary); outline-offset: -2px; }}
  .col-just {{ display: none; }}
  .req-detail[hidden] {{ display: none !important; }}
  .drawer-backdrop {{ position: fixed; inset: 0; background: rgba(15, 23, 42, 0.45); z-index: 890; opacity: 0; pointer-events: none; transition: opacity 180ms ease; }}
  .drawer-backdrop.open {{ opacity: 1; pointer-events: auto; }}
  .drawer {{ position: fixed; top: 0; right: 0; bottom: 0; width: min(460px, 100vw); background: var(--card); border-left: 1px solid var(--border); box-shadow: -8px 0 24px rgba(15, 23, 42, 0.18); z-index: 900; transform: translateX(105%); transition: transform 200ms cubic-bezier(0.32, 0.72, 0, 1); display: flex; flex-direction: column; }}
  .drawer.open {{ transform: none; }}
  .cmd-item {{ padding: 8px 10px; border-bottom: 1px solid var(--border, #e2e8f0); cursor: pointer; border-radius: 6px; display: flex; align-items: center; gap: 8px; }}
  .cmd-item.cmd-selected {{ background: var(--even, #f1f5f9); outline: 1px solid var(--primary, #1B365D); }}
  .drawer-head {{ padding: 14px 16px; border-bottom: 1px solid var(--border); display: flex; justify-content: space-between; gap: 10px; align-items: flex-start; }}
  .drawer-head h3 {{ margin: 0; font-size: 1rem; color: var(--primary); }}
  .drawer-body {{ padding: 14px 16px; overflow-y: auto; flex: 1; font-size: 0.88rem; }}
  .drawer-body dt {{ font-size: 0.76rem; color: var(--muted); font-weight: 600; margin-top: 10px; }}
  .drawer-body dd {{ margin: 2px 0 0 0; }}
  .drawer-body .review-controls {{ flex-direction: column; align-items: stretch; }}
  .drawer-body .review-note {{ min-height: 34px; }}
  @media (prefers-reduced-motion: reduce) {{ .drawer, .drawer-backdrop, .btn-print, .btn-toolbar, .btn-sm {{ transition: none !important; }} }}
  .hbars {{ display: grid; gap: 6px; text-align: left; font-size: 0.8rem; }}
  .hbar {{ display: grid; grid-template-columns: minmax(100px, 48%) minmax(0, 1fr) 2.6em; gap: 8px; align-items: center; background: none; border: none; padding: 2px 4px; border-radius: 4px; cursor: pointer; color: var(--text); font: inherit; text-align: left; }}
  .hbar:hover, .hbar:focus-visible {{ background: var(--even); outline: none; }}
  .hbar .lbl {{ overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
  .hbar .trk {{ display: flex; height: 12px; border-radius: 4px; overflow: hidden; background: var(--code-bg); }}
  .hbar .trk span {{ display: block; height: 100%; }}
  .hbar .num {{ text-align: right; font-variant-numeric: tabular-nums; color: var(--muted); }}
  .sev-critical {{ background: #7F1D2D; }} .sev-high {{ background: #C2263B; }} .sev-medium {{ background: #F2A600; }} .sev-low {{ background: #60A5FA; }} .sev-info {{ background: #94A3B8; }}
  .vis-hint {{ font-size: 0.76rem; color: var(--muted); margin-top: 8px; }}
  .empty-state {{ padding: 14px; border: 1px dashed var(--border); border-radius: 8px; color: var(--muted); }}
  .tab-btn:focus-visible, .btn-sm:focus-visible, .btn-cta:focus-visible, .btn-toolbar:focus-visible {{ outline: 3px solid #FACC15; outline-offset: 2px; }}
  @media (max-width: 800px) {{ .next-steps {{ grid-template-columns: 1fr; }} }}
  .finding-card {{ border: 1px solid var(--border); border-radius: 8px; margin-bottom: 10px; background: var(--card); }}
  .finding-card summary {{ padding: 12px 14px; cursor: pointer; display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }}
  .finding-body {{ padding: 0 16px 14px 16px; border-top: 1px solid var(--border); }}
  .meta-pill {{ font-size: 0.8rem; color: var(--muted); margin-left: auto; }}
  pre {{ background: var(--code-bg); padding: 10px; border-radius: 6px; overflow-x: auto; font-size: 0.82rem; }}
  #lightbox {{ display: none; position: fixed; inset: 0; background: rgba(15, 23, 42, 0.85); z-index: 1000; justify-content: center; align-items: center; flex-direction: column; padding: 20px; }}
  #lightbox img {{ max-width: 92vw; max-height: 85vh; border-radius: 8px; background: #fff; }}
  #lightbox p {{ color: #fff; margin-top: 10px; }}
  #lightbox .lightbox-close {{ position: absolute; top: 16px; right: 20px; background: rgba(255,255,255,0.18); color: #fff; border: 1px solid rgba(255,255,255,0.4); border-radius: 6px; padding: 6px 12px; font-weight: 600; cursor: pointer; }}
  .qbadge {{ display: inline-block; padding: 1px 7px; border-radius: 999px; font-size: 0.74rem; font-weight: 700; }}
  .b-decl {{ background: #DCFCE7; color: #166534; }} .b-obs {{ background: #DBEAFE; color: #1E40AF; }}
  .b-inf {{ background: #FEF3C7; color: #92400E; }} .b-unk {{ background: #E2E8F0; color: #334155; }}
  .b-stale {{ background: #FFEDD5; color: #9A3412; }} .b-conf {{ background: #FEE2E2; color: #991B1B; }}
"""

_COMMON_JS = """
function closeLightbox() {{
  const lb = document.getElementById('lightbox');
  if (lb) {{ lb.style.display = 'none'; lb.setAttribute('aria-hidden', 'true'); }}
}}
function openLightbox(src, caption) {{
  const lb = document.getElementById('lightbox');
  document.getElementById('lightboxImg').src = src;
  document.getElementById('lightboxCaption').textContent = caption;
  lb.style.display = 'flex';
  lb.setAttribute('aria-hidden', 'false');
}}
function switchTab(panelId, btn) {{
  document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab-btn').forEach(b => {{ b.classList.remove('active'); b.setAttribute('aria-selected', 'false'); }});
  const target = document.getElementById(panelId);
  if (target) target.classList.add('active');
  if (btn) {{ btn.classList.add('active'); btn.setAttribute('aria-selected', 'true'); }}
}}
function focusMatrix(preset) {{
  resetMatrixFilters();
  const st = document.getElementById('matrixStatus');
  const cat = document.getElementById('catOnly');
  if (preset === 'nv-cat' || preset === 'nv') {{ if (st) st.value = 'not_verifiable'; }}
  if (preset === 'nv-cat' && cat) cat.checked = true;
  if (preset === 'auto') {{
    document.querySelectorAll('#matrixTable tbody tr').forEach(tr => {{
      tr.style.display = tr.dataset.origin === 'deterministic' && tr.dataset.status !== 'not_verifiable' ? '' : 'none';
    }});
  }} else {{
    filterMatrix();
  }}
  const sec = document.getElementById('sec-matrix');
  if (sec) sec.scrollIntoView({{ behavior: 'smooth', block: 'start' }});
}}
function setMatrixChip(preset) {{
  document.querySelectorAll('#matrixChips .chip').forEach(c => {{
    const on = c.dataset.preset === preset;
    c.classList.toggle('active', on);
    c.setAttribute('aria-pressed', on ? 'true' : 'false');
  }});
  resetMatrixFilters();
  const st = document.getElementById('matrixStatus');
  const cat = document.getElementById('catOnly');
  if (preset === 'nv' && st) st.value = 'not_verifiable';
  if (preset === 'cat' && cat) cat.checked = true;
  if (preset === 'auto') {{
    let visible = 0;
    const rows = document.querySelectorAll('#matrixTable tbody tr');
    rows.forEach(tr => {{
      const show = tr.dataset.origin === 'deterministic' && tr.dataset.status !== 'not_verifiable';
      tr.style.display = show ? '' : 'none';
      if (show) visible += 1;
    }});
    const cnt = document.getElementById('matrixCount');
    if (cnt) cnt.textContent = 'Affichées : ' + visible + ' / ' + rows.length;
    return;
  }}
  filterMatrix();
}}
function filterByDomain(domain) {{
  setMatrixChip('all');
  const dom = document.getElementById('matrixDomain');
  if (dom) dom.value = domain;
  filterMatrix();
  const sec = document.getElementById('sec-matrix');
  if (sec) sec.scrollIntoView({{ behavior: 'smooth', block: 'start' }});
}}
function filterBySeverity(sev) {{
  resetFindingFilters();
  const el = document.getElementById('findingSeverity');
  if (el) el.value = sev;
  filterFindings();
  const sec = document.getElementById('sec-findings');
  if (sec) sec.scrollIntoView({{ behavior: 'smooth', block: 'start' }});
}}
let _openReqRow = null;
function closeReqDrawer() {{
  const drawer = document.getElementById('reqDrawer');
  if (!drawer) return;
  if (_openReqRow) {{
    const detail = drawer.querySelector('.req-detail');
    const home = _openReqRow.querySelector('.req-detail-home');
    if (detail && home) {{ detail.hidden = true; home.appendChild(detail); }}
    _openReqRow.classList.remove('row-open');
    _openReqRow.focus();
  }}
  _openReqRow = null;
  drawer.classList.remove('open');
  drawer.setAttribute('aria-hidden', 'true');
}}
function openReqDrawer(tr) {{
  const drawer = document.getElementById('reqDrawer');
  if (!drawer || !tr) return;
  if (_openReqRow === tr) {{ closeReqDrawer(); return; }}
  if (_openReqRow) closeReqDrawer();
  const detail = tr.querySelector('.req-detail');
  if (!detail) return;
  document.getElementById('reqDrawerTitle').textContent = tr.dataset.reqId + ' · ' + (tr.dataset.reqTitle || '');
  document.getElementById('reqDrawerMeta').textContent = tr.dataset.domain + (tr.dataset.gate === 'blocking_cat' ? ' · bloquante CAT' : '');
  const body = document.getElementById('reqDrawerBody');
  detail.hidden = false;
  body.appendChild(detail);
  tr.classList.add('row-open');
  _openReqRow = tr;
  drawer.classList.add('open');
  drawer.setAttribute('aria-hidden', 'false');
  const firstCtrl = detail.querySelector('select, input, textarea');
  if (firstCtrl) firstCtrl.focus();
}}
function focusFindings(preset) {{
  resetFindingFilters();
  document.querySelectorAll('#findingsList .finding-card').forEach(card => {{
    let show = true;
    if (preset === 'auto') show = card.dataset.origin === 'deterministic' && card.dataset.review === 'pending';
    if (preset === 'high') show = card.dataset.severity === 'critical' || card.dataset.severity === 'high';
    card.style.display = show ? '' : 'none';
  }});
  const sec = document.getElementById('sec-findings');
  if (sec) sec.scrollIntoView({{ behavior: 'smooth', block: 'start' }});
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
  const rows = document.querySelectorAll('#matrixTable tbody tr');
  let visible = 0;
  rows.forEach(tr => {{
    const okQ = !q || tr.textContent.toLowerCase().includes(q);
    const okS = !st || tr.dataset.status === st;
    const okD = !dom || tr.dataset.domain === dom;
    const rowTags = (tr.dataset.tags || '').split(',').filter(Boolean);
    const okT = !tag || rowTags.includes(tag);
    const okC = !catOnly || tr.dataset.gate === 'blocking_cat';
    const show = (okQ && okS && okD && okT && okC);
    tr.style.display = show ? '' : 'none';
    if (show) visible += 1;
  }});
  const cnt = document.getElementById('matrixCount');
  if (cnt) cnt.textContent = 'Affichées : ' + visible + ' / ' + rows.length;
}}
function resetMatrixFilters() {{
  ['matrixSearch', 'matrixStatus', 'matrixDomain', 'tagFilter'].forEach(id => {{
    const el = document.getElementById(id);
    if (el) el.value = '';
  }});
  const cat = document.getElementById('catOnly');
  if (cat) cat.checked = false;
  filterMatrix();
}}
function filterFindings() {{
  const q = document.getElementById('findingSearch').value.toLowerCase();
  const sev = document.getElementById('findingSeverity').value;
  const cards = document.querySelectorAll('#findingsList .finding-card');
  let visible = 0;
  cards.forEach(card => {{
    const okQ = !q || card.textContent.toLowerCase().includes(q);
    const okS = !sev || card.dataset.severity === sev;
    const show = (okQ && okS);
    card.style.display = show ? '' : 'none';
    if (show) visible += 1;
  }});
  const cnt = document.getElementById('findingsCount');
  if (cnt) cnt.textContent = 'Affichés : ' + visible + ' / ' + cards.length;
}}
function resetFindingFilters() {{
  const s = document.getElementById('findingSearch');
  const v = document.getElementById('findingSeverity');
  if (s) s.value = '';
  if (v) v.value = '';
  filterFindings();
}}
function filterRemediation() {{
  const qwOnly = document.getElementById('quickWinOnly').checked;
  const rows = document.querySelectorAll('#remediationTable tbody tr');
  let visible = 0;
  let total = 0;
  rows.forEach(tr => {{
    if (!tr.dataset.priority) return;
    total += 1;
    const show = (!qwOnly || tr.dataset.quickwin === 'true');
    tr.style.display = show ? '' : 'none';
    if (show) visible += 1;
  }});
  const cnt = document.getElementById('remediationCount');
  if (cnt) cnt.textContent = 'Affichées : ' + visible + ' / ' + total;
}}
function toggleDarkMode(btn) {{
  const active = document.body.classList.toggle('dark-mode');
  if (btn) btn.textContent = active ? 'Mode clair' : 'Mode sombre';
  try {{ localStorage.setItem('myarchitec-dark-mode', active ? '1' : '0'); }} catch (e) {{}}
}}
function toggleExecutiveMode(btn) {{
  const active = document.body.classList.toggle('executive-mode');
  if (btn) {{
    btn.classList.toggle('active', active);
    btn.textContent = active ? 'Vue Technique' : 'Vue Exécutive';
  }}
}}
function copyText(text, btn) {{
  const done = () => {{
    if (!btn) return;
    const old = btn.textContent;
    btn.textContent = 'Copié !';
    setTimeout(() => {{ btn.textContent = old; }}, 1400);
  }};
  if (navigator.clipboard && navigator.clipboard.writeText) {{
    navigator.clipboard.writeText(text).then(done).catch(() => done());
  }} else {{
    const ta = document.createElement('textarea');
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    try {{ document.execCommand('copy'); }} catch (e) {{}}
    document.body.removeChild(ta);
    done();
  }}
}}
function copyProof(btn) {{
  const box = btn.closest('.proof');
  if (!box) return;
  const pre = box.querySelector('pre');
  const loc = box.querySelector('strong');
  const content = (loc ? loc.textContent + '\\n' : '') + (pre ? pre.textContent : '');
  copyText(content, btn);
}}
function copyFindingIssue(btn) {{
  const card = btn.closest('.finding-card');
  if (!card) return;
  const title = card.dataset.title || '';
  const id = card.dataset.findingId || '';
  const sev = card.dataset.severity || '';
  const dom = card.dataset.domain || '';
  const body = card.querySelector('.finding-body');
  const txt = '### [' + id + '] ' + title + '\\n**Criticité :** ' + sev + ' · **Domaine :** ' + dom + '\\n\\n' + (body ? body.innerText : '');
  copyText(txt, btn);
}}
function exportTableCsv(tableId, filename) {{
  const tbl = document.getElementById(tableId);
  if (!tbl) return;
  const lines = [];
  tbl.querySelectorAll('tr').forEach(tr => {{
    if (tr.style.display === 'none') return;
    const cols = [];
    tr.querySelectorAll('th, td').forEach(cell => {{
      const clone = cell.cloneNode(true);
      clone.querySelectorAll('.review-controls, .tag-list, .req-detail-home').forEach(el => el.remove());
      const val = (clone.textContent || '').replace(/\\s+/g, ' ').trim().replace(/"/g, '""');
      cols.push('"' + val + '"');
    }});
    if (cols.length) lines.push(cols.join(','));
  }});
  const blob = new Blob(['\\uFEFF' + lines.join('\\r\\n')], {{ type: 'text/csv;charset=utf-8;' }});
  downloadBlob(blob, filename);
}}
function downloadBlob(blob, filename) {{
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}}
function yamlQuote(val) {{
  const s = String(val || '').replace(/\\\\/g, '\\\\\\\\').replace(/"/g, '\\\\"').replace(/\\r?\\n/g, ' ');
  return '"' + s + '"';
}}
function _reviewStorageKey() {{
  const meta = window.__MYARCHITEC_AUDIT_META__ || {{}};
  return 'myarchitec-review-' + (meta.audit_id || 'default');
}}
function _readReviewState() {{
  const state = {{ reviewer: '', items: {{}} }};
  const rEl = document.getElementById('reviewerName');
  if (rEl) state.reviewer = rEl.value.trim();
  document.querySelectorAll('.review-select').forEach(sel => {{
    const key = sel.dataset.targetType + ':' + sel.dataset.targetId;
    const noteEl = document.querySelector('.review-note[data-target-type="' + sel.dataset.targetType + '"][data-target-id="' + sel.dataset.targetId + '"]');
    state.items[key] = {{
      status: sel.value,
      note: noteEl ? noteEl.value.trim() : ''
    }};
  }});
  return state;
}}
function updateReviewCounter() {{
  let modified = 0;
  document.querySelectorAll('.review-select').forEach(sel => {{
    if (sel.value !== sel.dataset.initialStatus) modified += 1;
  }});
  const el = document.getElementById('reviewModifiedCount');
  if (el) el.textContent = modified + ' décision(s) modifiée(s)';
}}
function onReviewChange() {{
  updateReviewCounter();
  try {{ localStorage.setItem(_reviewStorageKey(), JSON.stringify(_readReviewState())); }} catch (e) {{}}
}}
function exportReviewYaml() {{
  const meta = window.__MYARCHITEC_AUDIT_META__ || {{ audit_id: '', project: '' }};
  const rEl = document.getElementById('reviewerName');
  const reviewer = rEl ? rEl.value.trim() : '';
  const missingWaivers = [];
  const findings = [];
  const requirements = [];

  document.querySelectorAll('#findingsList .finding-card').forEach(card => {{
    const fid = card.dataset.findingId;
    const sel = card.querySelector('.review-select');
    const noteEl = card.querySelector('.review-note');
    if (!fid || !sel) return;
    const status = sel.value || 'pending';
    const note = noteEl ? noteEl.value.trim() : '';
    const isWaived = status === 'waived';
    if (isWaived && !note) missingWaivers.push(fid);
    findings.push({{
      finding_id: fid,
      title: card.dataset.title || '',
      domain: card.dataset.domain || '',
      severity: card.dataset.severity || '',
      status,
      reviewer,
      comment: isWaived ? '' : note,
      waiver_reason: isWaived ? note : '',
      waiver_expires_at: ''
    }});
  }});

  document.querySelectorAll('#matrixTable tbody tr').forEach(tr => {{
    const rid = tr.dataset.reqId;
    const sel = document.querySelector('.review-select[data-target-type="requirement"][data-target-id="' + rid + '"]');
    const noteEl = document.querySelector('.review-note[data-target-type="requirement"][data-target-id="' + rid + '"]');
    if (!rid || !sel) return;
    const status = sel.value || 'pending';
    const note = noteEl ? noteEl.value.trim() : '';
    if (status === tr.dataset.initialReview && !note && tr.dataset.status !== 'not_verifiable') return;
    const isWaived = status === 'waived';
    if (isWaived && !note) missingWaivers.push(rid);
    requirements.push({{
      req_id: rid,
      domain: tr.dataset.domain || '',
      requirement: tr.dataset.reqTitle || '',
      compliance_status: tr.dataset.status || '',
      status,
      reviewer,
      comment: isWaived ? '' : note,
      waiver_reason: isWaived ? note : '',
      waiver_expires_at: ''
    }});
  }});

  if (missingWaivers.length) {{
    alert('Renseignez un motif de dérogation pour : ' + missingWaivers.join(', '));
    return;
  }}

  const out = [
    '# Fiche de revue contradictoire humaine — MyArchitec (export portail HTML)',
    'audit_id: ' + yamlQuote(meta.audit_id),
    'project: ' + yamlQuote(meta.project),
    'instructions: "Importer via myarchitec-report:apply_human_review"',
    'findings:'
  ];
  findings.forEach(f => {{
    out.push('  - finding_id: ' + yamlQuote(f.finding_id));
    out.push('    title: ' + yamlQuote(f.title));
    out.push('    domain: ' + yamlQuote(f.domain));
    out.push('    severity: ' + yamlQuote(f.severity));
    out.push('    status: ' + yamlQuote(f.status));
    out.push('    reviewer: ' + yamlQuote(f.reviewer));
    out.push('    comment: ' + yamlQuote(f.comment));
    out.push('    waiver_reason: ' + yamlQuote(f.waiver_reason));
    out.push('    waiver_expires_at: ' + yamlQuote(f.waiver_expires_at));
  }});
  if (!findings.length) out.push('  []');
  out.push('requirements:');
  requirements.forEach(r => {{
    out.push('  - req_id: ' + yamlQuote(r.req_id));
    out.push('    domain: ' + yamlQuote(r.domain));
    out.push('    requirement: ' + yamlQuote(r.requirement));
    out.push('    compliance_status: ' + yamlQuote(r.compliance_status));
    out.push('    status: ' + yamlQuote(r.status));
    out.push('    reviewer: ' + yamlQuote(r.reviewer));
    out.push('    comment: ' + yamlQuote(r.comment));
    out.push('    waiver_reason: ' + yamlQuote(r.waiver_reason));
    out.push('    waiver_expires_at: ' + yamlQuote(r.waiver_expires_at));
  }});
  if (!requirements.length) out.push('  []');

  downloadBlob(new Blob([out.join('\\n') + '\\n'], {{ type: 'text/yaml;charset=utf-8;' }}), 'human-review.yml');
}}
window.addEventListener('DOMContentLoaded', () => {{
  try {{
    if (localStorage.getItem('myarchitec-dark-mode') === '1') {{
      document.body.classList.add('dark-mode');
      const dBtn = document.getElementById('btnDarkMode');
      if (dBtn) dBtn.textContent = 'Mode clair';
    }}
    const saved = localStorage.getItem(_reviewStorageKey());
    if (saved) {{
      const parsed = JSON.parse(saved);
      const rEl = document.getElementById('reviewerName');
      if (rEl && parsed.reviewer) rEl.value = parsed.reviewer;
      if (parsed.items) {{
        Object.keys(parsed.items).forEach(k => {{
          const parts = k.split(':');
          if (parts.length < 2) return;
          const tType = parts[0];
          const tId = parts.slice(1).join(':');
          const sel = document.querySelector('.review-select[data-target-type="' + tType + '"][data-target-id="' + tId + '"]');
          const noteEl = document.querySelector('.review-note[data-target-type="' + tType + '"][data-target-id="' + tId + '"]');
          if (sel && parsed.items[k].status) sel.value = parsed.items[k].status;
          if (noteEl && typeof parsed.items[k].note === 'string') noteEl.value = parsed.items[k].note;
        }});
      }}
    }}
  }} catch (e) {{}}
  updateReviewCounter();
  const mt = document.getElementById('matrixTable');
  if (mt) {{
    mt.addEventListener('click', ev => {{
      if (ev.target.closest('select, input, textarea, button, a')) return;
      const tr = ev.target.closest('tbody tr');
      if (tr && tr.dataset.reqId) openReqDrawer(tr);
    }});
    mt.addEventListener('keydown', ev => {{
      const tr = ev.target.closest('tbody tr');
      if (tr && tr.dataset.reqId && (ev.key === 'Enter' || ev.key === ' ') && ev.target === tr) {{
        ev.preventDefault();
        openReqDrawer(tr);
      }}
    }});
  }}
  document.addEventListener('keydown', ev => {{ if (ev.key === 'Escape') closeReqDrawer(); }});
  if (document.getElementById('matrixTable')) filterMatrix();
  if (document.getElementById('findingsList')) filterFindings();
  if (document.getElementById('remediationTable')) filterRemediation();
}});
"""


def _pct(part: int, total: int) -> float:
    return (100.0 * part / total) if total else 0.0


def _build_next_steps_html(results: AuditResults, cat: Any, score_is_ns: bool) -> str:
    """Bloc « À traiter maintenant » : couverture de l'évaluation + prochaines actions de revue."""
    stats = results.summary.compliance_stats
    total = stats.total
    cat_nv = len(cat.not_verifiable)
    auto_reqs = [
        c
        for c in results.compliance_matrix
        if c.origin == "deterministic"
        and c.status != ComplianceStatus.NOT_VERIFIABLE
        and c.human_review.status.value == "pending"
    ]
    auto_findings = [
        f for f in results.findings if f.origin == "deterministic" and f.human_review.status.value == "pending"
    ]
    high_findings = results.summary.findings_by_severity.critical + results.summary.findings_by_severity.high

    rows: list[str] = []
    if cat_nv:
        rows.append(
            f'<div class="next-row"><span><strong>{cat_nv}</strong> exigence(s) bloquante(s) CAT non vérifiable(s) '
            f"— le verdict CAT en dépend</span>"
            f'<button type="button" class="btn-cta" onclick="focusMatrix(\'nv-cat\')">Instruire</button></div>'
        )
    if stats.not_verifiable:
        rows.append(
            f'<div class="next-row"><span><strong>{stats.not_verifiable}</strong> exigence(s) à instruire au total</span>'
            f'<button type="button" class="btn-sm" onclick="focusMatrix(\'nv\')">Voir</button></div>'
        )
    if auto_reqs:
        rows.append(
            f'<div class="next-row"><span><strong>{len(auto_reqs)}</strong> statut(s) pré-évalué(s) AUTO à confirmer</span>'
            f'<button type="button" class="btn-sm" onclick="focusMatrix(\'auto\')">Revoir</button></div>'
        )
    if auto_findings:
        rows.append(
            f'<div class="next-row tech-only"><span><strong>{len(auto_findings)}</strong> constat(s) AUTO à confirmer ou écarter</span>'
            f'<button type="button" class="btn-sm" onclick="focusFindings(\'auto\')">Revoir</button></div>'
        )
    if high_findings:
        rows.append(
            f'<div class="next-row tech-only"><span><strong>{high_findings}</strong> constat(s) critique(s) ou élevé(s)</span>'
            f'<button type="button" class="btn-sm" onclick="focusFindings(\'high\')">Voir</button></div>'
        )
    if not rows and not score_is_ns:
        return ""

    segs = [
        ("seg-c", stats.compliant, "conforme(s)"),
        ("seg-p", stats.partially_compliant, "partielle(s)"),
        ("seg-n", stats.non_compliant, "non conforme(s)"),
        ("seg-a", stats.not_applicable, "N/A"),
        ("seg-v", stats.not_verifiable, "à instruire"),
    ]
    bar = "".join(
        f'<span class="{cls}" style="width:{_pct(n, total):.2f}%" title="{n} {_esc(lbl)}"></span>'
        for cls, n, lbl in segs
        if n
    )
    legend = "".join(f"<span><i class=\"{cls}\"></i>{n} {_esc(lbl)}</span>" for cls, n, lbl in segs if n)
    coverage = evaluated_coverage(results.summary.not_verifiable_rate, stats.evaluable) * 100.0
    threshold = f"{MIN_SIGNIFICANT_COVERAGE * 100:.0f} %"
    cov_note = (
        f"score affiché à partir de {threshold} de couverture"
        if score_is_ns
        else "part des exigences applicables effectivement évaluées"
    )
    actions = "".join(rows) or '<div class="next-row"><span>Aucune action de revue en attente.</span></div>'
    return (
        '<div class="next-steps" id="sec-next">'
        '<div class="next-card" id="coverageCard"><h3>Couverture de l\'évaluation</h3>'
        f'<div><span class="cov-big">{coverage:.0f} %</span> <span class="lbl" style="color:var(--muted);font-size:0.85rem;">· {_esc(cov_note)}</span></div>'
        f'<div class="cov-bar" role="img" aria-label="Répartition des {total} exigences">{bar}</div>'
        f'<div class="cov-legend">{legend}</div></div>'
        f'<div class="next-card" id="nextActions"><h3>À traiter maintenant</h3>{actions}</div>'
        "</div>"
    )


_STATUS_SEGMENTS: tuple[tuple[ComplianceStatus, str, str], ...] = (
    (ComplianceStatus.COMPLIANT, "seg-c", "conforme"),
    (ComplianceStatus.PARTIALLY_COMPLIANT, "seg-p", "partiel"),
    (ComplianceStatus.NON_COMPLIANT, "seg-n", "non conforme"),
    (ComplianceStatus.NOT_APPLICABLE, "seg-a", "N/A"),
    (ComplianceStatus.NOT_VERIFIABLE, "seg-v", "à instruire"),
)


def _compliance_by_domain_card(results: AuditResults) -> str:
    """Barres empilées HTML par domaine (libellés lisibles, clic = filtre de la matrice)."""
    by_domain: dict[str, dict[ComplianceStatus, int]] = {}
    for c in results.compliance_matrix:
        by_domain.setdefault(c.domain, {}).setdefault(c.status, 0)
        by_domain[c.domain][c.status] += 1
    rows: list[str] = []
    for domain in sorted(by_domain):
        counts = by_domain[domain]
        total = sum(counts.values())
        segs = "".join(
            f'<span class="{cls}" style="width:{_pct(counts.get(st, 0), total):.2f}%" '
            f'title="{counts.get(st, 0)} {_esc(lbl)}"></span>'
            for st, cls, lbl in _STATUS_SEGMENTS
            if counts.get(st, 0)
        )
        detail = ", ".join(f"{counts.get(st, 0)} {lbl}" for st, _cls, lbl in _STATUS_SEGMENTS if counts.get(st, 0))
        rows.append(
            f'<button type="button" class="hbar" data-domain="{_esc(domain)}" '
            f'onclick="filterByDomain(this.dataset.domain)" title="{_esc(domain)} : {_esc(detail)}">'
            f'<span class="lbl">{_esc(domain)}</span><span class="trk">{segs}</span><span class="num">{total}</span></button>'
        )
    legend = "".join(f'<span><i class="{cls}"></i>{_esc(lbl)}</span>' for _st, cls, lbl in _STATUS_SEGMENTS)
    return (
        '<div class="vis-card" id="chartComplianceByDomain"><h4>Conformité par domaine</h4>'
        f'<div class="hbars">{"".join(rows) or "<p>Aucune exigence.</p>"}</div>'
        f'<div class="cov-legend" style="margin-top:10px;">{legend}</div>'
        '<div class="vis-hint">Cliquer un domaine filtre la matrice.</div></div>'
    )


def _findings_severity_card(results: AuditResults) -> str:
    """Barres HTML des constats par criticité (clic = filtre du registre des constats)."""
    fbs = results.summary.findings_by_severity
    items = [
        ("critical", "Critique", fbs.critical),
        ("high", "Élevée", fbs.high),
        ("medium", "Moyenne", fbs.medium),
        ("low", "Faible", fbs.low),
        ("info", "Information", fbs.info),
    ]
    peak = max((n for _k, _l, n in items), default=0) or 1
    rows = "".join(
        f'<button type="button" class="hbar" onclick="filterBySeverity(\'{key}\')" title="{n} constat(s) {lbl.lower()}">'
        f'<span class="lbl">{lbl}</span><span class="trk"><span class="sev-{key}" style="width:{_pct(n, peak):.2f}%"></span></span>'
        f'<span class="num">{n}</span></button>'
        for key, lbl, n in items
    )
    return (
        '<div class="vis-card" id="chartFindingsSeverity"><h4>Constats par criticité</h4>'
        f'<div class="hbars">{rows}</div>'
        '<div class="vis-hint tech-only">Cliquer une criticité filtre le registre des constats.</div></div>'
    )


def _review_select_options(current_val: str) -> str:
    labels = [
        ("pending", "À valider"),
        ("validated", "Validé"),
        ("contested", "Contesté"),
        ("waived", "Dérogation"),
    ]
    return "".join(
        f'<option value="{val}"' + (" selected" if val == current_val else "") + f">{lbl}</option>"
        for val, lbl in labels
    )


def _analysis_html(f: Finding) -> str:
    """L'analyse propre au code quand elle existe ; sinon le texte général de la règle."""
    if f.examination is None:
        rows = [("Impact", f.impact), ("Recommandation", f.recommendation)]
    else:
        rows = examination_rows(f.examination, len(f.proofs))
        if f.examination.verdict != "confirmed":
            rows.append(("Impact, selon la règle", f.impact))
    return "".join(f"<p><strong>{_esc(label)} :</strong> {_esc_code(text)}</p>" for label, text in rows)


def _story_html(story: Sequence[tuple[str, list[str]]]) -> str:
    if not story:
        return ""
    parts = []
    for title, body in story:
        parts.append(f"<h2>{_esc(title)}</h2>")
        for line in filter(None, body):
            small = line.startswith(("_", "Sources :"))
            text = re.sub(r"`([^`]+)`", r"<code>\1</code>", _esc(line.strip("_")))
            parts.append(f'<p class="vis-hint">{text}</p>' if small else f"<p>{text}</p>")
    return f'<section id="sec-story">{"".join(parts)}</section>'


def _code_notes_html(notes: Sequence[CodeNote]) -> str:
    if not notes:
        return ""
    rows = "".join(f"<tr><td>{_esc(KIND_TITLES[n.kind])}</td><td><strong>{_esc(n.subject)}</strong></td><td>{_esc(n.statement)}</td>"
                   f"<td>{', '.join(f'<code>{_esc(e)}</code>' for e in n.evidence)}</td></tr>" for n in notes)
    return (f'<section id="sec-reading"><h2>Lecture du code par un LLM <span class="count-pill">{len(notes)}</span></h2>'
            f'<p class="vis-hint">{_esc(notes_banner(notes).strip("_"))}</p>'
            f"<table><thead><tr><th>Nature</th><th>Sujet</th><th>Lecture</th><th>Preuve</th></tr></thead><tbody>{rows}</tbody></table></section>")


def build_html_dashboard(
    results: AuditResults,
    output_dir: Path,
    chart_paths: Mapping[str, Path],
    diagram_paths: list[Path],
    html_path: Path | None = None,
    specs_dir: Path | None = None,
    baseline_results: AuditResults | None = None,
    code_notes: Sequence[CodeNote] = (),
    story: Sequence[tuple[str, list[str]]] = (),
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

    score_val, score_lbl = format_score(results.summary)
    score_is_ns = score_val == "N/S"
    gallery_cards: list[str] = []
    diagram_cards: list[str] = []
    visual_items = [
        # Jauge masquée tant que le score n'est pas significatif : la barre de couverture la remplace.
        ("Indice de maturité", chart_paths["maturity_gauge"]) if "maturity_gauge" in chart_paths and not score_is_ns else None,
        # « Constats par criticité » et « Conformité par domaine » sont rendus en HTML interactif ci-dessous.
        ("Radar par domaine", chart_paths["domain_radar"]) if "domain_radar" in chart_paths else None,
        ("Cartographie des risques", chart_paths["risk_heatmap"]) if "risk_heatmap" in chart_paths else None,
        ("Feuille de route P0–P3", chart_paths["remediation_roadmap"]) if "remediation_roadmap" in chart_paths else None,
        ("Hotspots de dette technique", chart_paths["debt_hotspots"]) if "debt_hotspots" in chart_paths else None,
    ]
    gallery_cards.append(_findings_severity_card(results))
    gallery_cards.append(_compliance_by_domain_card(results))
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
        screen = diag.with_suffix(".svg")
        if screen.is_file():
            label = _diagram_label(diag.stem)
            diagram_cards.append(f'<div class="vis-card"><h4>{_esc(label)}</h4>{page_svg(screen.read_text(encoding="utf-8"), label)}</div>')
            continue
        uri = _img_data_uri(diag)
        if uri:
            label = _diagram_label(diag.stem)
            diagram_cards.append(
                f'<div class="vis-card"><h4>{_esc(label)}</h4>'
                f'<img src="{uri}" alt="{_esc(label)}" onclick="openLightbox(this.src, this.alt)" /></div>'
            )

    kafka_flow = load_kafka_flow(output_dir)
    kafka_html = ""
    if kafka_flow is not None:
        k_headers, k_rows, k_sentence = kafka_flow_table(kafka_flow)
        kafka_html = (
            '<section id="sec-kafka">'
            f'<h2>Flux Kafka par service <span class="count-pill">{len(k_rows)} service(s)</span></h2>'
            f"<p>{_esc(k_sentence)}</p>"
            f'{_render_html_table(k_headers, k_rows, table_id="kafkaFlowTable")}'
            + "".join(
                f"<h3>{_esc(c_title)}</h3><p>{_esc(c_text)}</p>{_render_html_table(c_headers, c_rows, table_id=f'kafkaClientTable{n}')}"
                for n, (c_title, c_text, c_headers, c_rows) in enumerate(kafka_client_tables(kafka_flow), 1))
            + "</section>"
        )

    domains = sorted({c.domain for c in results.compliance_matrix})
    domain_options = "".join(f'<option value="{_esc(d)}">{_esc(d)}</option>' for d in domains)
    all_tags = sorted({t.lower() for c in results.compliance_matrix for t in c.tags if t})
    tag_options = "".join(f'<option value="{_esc(t)}">{_esc(t)}</option>' for t in all_tags)

    # Diff optionnel vs baseline
    base_reqs = {e.req_id: e for e in baseline_results.compliance_matrix} if baseline_results else {}
    base_f_keys = (
        {(f.title.strip().lower(), f.domain.strip().lower()) for f in baseline_results.findings}
        if baseline_results
        else set()
    )
    curr_f_keys = {(f.title.strip().lower(), f.domain.strip().lower()) for f in results.findings}
    score_delta_html = ""
    diff_banner_html = ""
    if baseline_results is not None:
        s_delta = round(mat.score_0_100 - baseline_results.summary.overall_maturity.score_0_100, 1)
        sign = "+" if s_delta > 0 else ""
        delta_cls = "badge-ok" if s_delta > 0 else ("badge-bad" if s_delta < 0 else "badge-muted")
        score_delta_html = f'<span class="delta-pill {delta_cls}">{sign}{s_delta:.1f} pts</span>'
        resolved_count = len(base_f_keys - curr_f_keys)
        new_count = len(curr_f_keys - base_f_keys)
        diff_banner_html = (
            '<div class="diff-banner" id="baselineDiffBanner">'
            f'<div><strong>Comparaison baseline ({_esc(baseline_results.audit_id)}) :</strong> '
            f'delta maturité <strong>{sign}{s_delta:.1f} pts</strong></div>'
            f'<div><span class="badge badge-ok">{resolved_count} résolu(s)</span> '
            f'<span class="badge badge-info">{new_count} nouveau(x) constat(s)</span></div>'
            "</div>"
        )

    cat = compute_cat_verdict(results.compliance_matrix)
    cat_verdict = cat.verdict
    cat_banner_cls = {
        "ok": "cat-banner-go",
        "warn": "cat-banner-warn",
        "undetermined": "cat-banner-nv",
        "bad": "cat-banner-nogo",
    }[cat.level]
    cat_badge_cls = {"ok": "badge-ok", "warn": "badge-warn", "undetermined": "badge-nv", "bad": "badge-bad"}[cat.level]
    cat_banner_html = (
        f'<div class="cat-banner {cat_banner_cls}" id="catGovernanceBanner">'
        f'<div><strong>Porte Go/No-Go CAT :</strong> '
        f'<span class="badge {cat_badge_cls}">{_esc(cat_verdict)}</span></div>'
        f'<div>{_esc(cat_counts_text(cat))}</div>'
        f"</div>"
    )

    next_steps_html = _build_next_steps_html(results, cat, score_is_ns)
    auto_eval_count = sum(
        1
        for c in results.compliance_matrix
        if c.origin == "deterministic" and c.status != ComplianceStatus.NOT_VERIFIABLE
    )

    matrix_rows: list[str] = []
    for c in results.compliance_matrix:
        st_fr = COMPLIANCE_STATUS_FR[c.status]
        sev_fr = SEVERITY_FR[c.severity]
        conf_fr = CONFIDENCE_FR[c.confidence]
        rev_fr = HUMAN_REVIEW_FR[c.human_review.status]
        cat_badge_html = ' <span class="badge badge-cat">CAT</span>' if c.gate == "blocking_cat" else ""
        if c.origin == "deterministic" and c.status != ComplianceStatus.NOT_VERIFIABLE:
            cat_badge_html += ' <span class="badge badge-auto" title="Pré-évaluation automatique à confirmer">AUTO</span>'
        diff_badge_html = ""
        if baseline_results is not None:
            b_e = base_reqs.get(c.req_id)
            if b_e is None:
                diff_badge_html = ' <span class="badge badge-info">NOUVEAU</span>'
            elif b_e.status in _DIFF_STATUS_RANK and c.status in _DIFF_STATUS_RANK:
                if _DIFF_STATUS_RANK[c.status] > _DIFF_STATUS_RANK[b_e.status]:
                    diff_badge_html = ' <span class="badge badge-ok">AMÉLIORÉ</span>'
                elif _DIFF_STATUS_RANK[c.status] < _DIFF_STATUS_RANK[b_e.status]:
                    diff_badge_html = ' <span class="badge badge-bad">RÉGRESSION</span>'
        tags_html = (
            '<div class="tag-list">'
            + "".join(f'<span class="tag-pill">{_esc(t)}</span>' for t in c.tags)
            + "</div>"
            if c.tags
            else ""
        )
        req_note = _esc(c.human_review.waiver_reason or c.human_review.comment or "")
        review_ctrl = (
            '<div class="review-controls">'
            f'<select class="review-select" data-target-type="requirement" data-target-id="{_esc(c.req_id)}" '
            f'data-initial-status="{_esc(c.human_review.status.value)}" onchange="onReviewChange()">'
            f"{_review_select_options(c.human_review.status.value)}</select>"
            f'<input type="text" class="review-note" data-target-type="requirement" data-target-id="{_esc(c.req_id)}" '
            f'value="{req_note}" placeholder="Commentaire / dérogation..." oninput="onReviewChange()" '
            f'aria-label="Commentaire de revue {_esc(c.req_id)}" />'
            "</div>"
        )
        findings_txt = ", ".join(c.finding_ids) or "-"
        detail_html = (
            '<div class="req-detail-home"><div class="req-detail" hidden><dl>'
            f"<dt>Statut</dt><dd><span class=\"badge {_badge_class(c.status.value)}\">{_esc(st_fr)}</span>"
            f" · criticité {_esc(sev_fr)} · confiance {_esc(conf_fr)}</dd>"
            f"<dt>Justification</dt><dd>{_esc(' '.join(filter(None, (c.justification, search_sentence(c))))) or '—'}</dd>"
            f"<dt>Constats liés</dt><dd>{_esc(findings_txt)}</dd>"
            + (f"<dt>Tags</dt><dd>{tags_html}</dd>" if tags_html else "")
            + '<dt class="tech-only">Revue contradictoire</dt>'
            f'<dd class="tech-only">{review_ctrl}</dd>'
            "</dl></div></div>"
        )
        matrix_rows.append(
            f'<tr data-req-id="{_esc(c.req_id)}" data-req-title="{_esc(c.requirement)}" '
            f'data-status="{_esc(c.status.value)}" data-domain="{_esc(c.domain)}" '
            f'data-review="{_esc(c.human_review.status.value)}" '
            f'data-initial-review="{_esc(c.human_review.status.value)}" '
            f'data-gate="{_esc(c.gate)}" data-origin="{_esc(c.origin)}" data-tags="{_esc(",".join(t.lower() for t in c.tags))}" '
            f'tabindex="0" aria-label="Ouvrir le détail de {_esc(c.req_id)}">'
            f"<td><strong>{_esc(c.req_id)}</strong>{cat_badge_html}{diff_badge_html}</td>"
            f"<td>{_esc(c.requirement)}{detail_html}</td>"
            f"<td>{_esc(c.domain)}</td>"
            f'<td><span class="badge {_badge_class(c.status.value)}">{_esc(st_fr)}</span></td>'
            f'<td><span class="badge {_badge_class(c.severity.value)}">{_esc(sev_fr)}</span></td>'
            f"<td>{_esc(findings_txt)}</td>"
            f'<td><span class="badge {_badge_class(c.human_review.status.value)}">{_esc(rev_fr)}</span></td>'
            f'<td class="col-just">{_esc(c.justification)}</td>'
            "</tr>"
        )

    finding_cards: list[str] = []
    for f in results.findings:
        sev_fr = SEVERITY_FR[f.severity]
        st_fr = FINDING_STATUS_FR[f.status]
        rev_fr = HUMAN_REVIEW_FR[f.human_review.status]
        is_new_f = baseline_results is not None and (
            f.title.strip().lower(),
            f.domain.strip().lower(),
        ) not in base_f_keys
        new_f_badge = ' <span class="badge badge-info">NOUVEAU</span>' if is_new_f else ""
        proof_blocks = []
        for pr in f.proofs:
            loc = pr.path
            if pr.start_line is not None:
                loc += f":{pr.start_line}"
                if pr.end_line is not None and pr.end_line != pr.start_line:
                    loc += f"-{pr.end_line}"
            proof_blocks.append(
                f'<div class="proof"><strong><code>{_esc(loc)}</code></strong>'
                + (f' · <code>{_esc(pr.symbol)}</code>' if pr.symbol else "")
                + ' <button type="button" class="btn-copy" onclick="copyProof(this)">Copier extrait</button>'
                + f"<pre><code>{_esc(pr.excerpt)}</code></pre></div>"
            )
        f_note = _esc(f.human_review.waiver_reason or f.human_review.comment or "")
        finding_review_ctrl = (
            '<div class="review-controls">'
            "<label><strong>Revue :</strong></label>"
            f'<select class="review-select" data-target-type="finding" data-target-id="{_esc(f.finding_id)}" '
            f'data-initial-status="{_esc(f.human_review.status.value)}" onchange="onReviewChange()">'
            f"{_review_select_options(f.human_review.status.value)}</select>"
            f'<input type="text" class="review-note" data-target-type="finding" data-target-id="{_esc(f.finding_id)}" '
            f'value="{f_note}" placeholder="Commentaire / motif dérogation..." oninput="onReviewChange()" />'
            '<button type="button" class="btn-copy" onclick="copyFindingIssue(this)">Copier ticket MD</button>'
            "</div>"
        )

        auto_f_badge = (
            ' <span class="badge badge-auto" title="Pré-évaluation automatique à confirmer">AUTO</span>'
            if f.origin == "deterministic"
            else ""
        )
        if f.examination:
            auto_f_badge += f' <span class="badge badge-info" title="Avis d\'un LLM, à valider">{_esc(VERDICT_FR[f.examination.verdict])} à la relecture</span>'
        finding_cards.append(
            f'<details class="finding-card" data-finding-id="{_esc(f.finding_id)}" '
            f'data-title="{_esc(_display_finding_title(f.title))}" data-severity="{_esc(f.severity.value)}" '
            f'data-domain="{_esc(f.domain)}" data-review="{_esc(f.human_review.status.value)}" '
            f'data-origin="{_esc(f.origin)}">'
            f'<summary>'
            f'<span class="badge {_badge_class(f.severity.value)}">{_esc(sev_fr)}</span> '
            f'<strong>{_esc(f.finding_id)}</strong> — {_esc(_display_finding_title(f.title))}{new_f_badge}{auto_f_badge} '
            f'<span class="meta-pill">{_esc(f.priority.value)} · {_esc(f.domain)} · {_esc(rev_fr)}</span>'
            f"</summary>"
            f'<div class="finding-body">'
            f'<p><strong>Statut :</strong> {_esc(st_fr)} · <strong>Confiance :</strong> {_esc(CONFIDENCE_FR[f.confidence])}</p>'
            f"<p><strong>Observation :</strong> {_esc(f.observation)}</p>"
            f"{_analysis_html(f)}"
            f"<p><strong>Critère d'acceptation :</strong> {_esc(f.acceptance_criteria)}</p>"
            f"{finding_review_ctrl}"
            f'<div class="tech-only">{"".join(proof_blocks)}</div>'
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

    if results.findings:
        rem_empty_text = (
            f"Aucune action pour l'instant : le plan P0–P3 se construit une fois les "
            f"{len(results.findings)} constat(s) confirmés en revue (pré-évaluation automatique à valider)."
        )
    else:
        rem_empty_text = "Aucune action définie : aucun constat ouvert."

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
        <nav class="tab-bar" role="tablist">
          <button class="tab-btn active" role="tab" aria-selected="true" aria-controls="tabAudit" onclick="switchTab('tabAudit', this)">Audit d'architecture</button>
          <button class="tab-btn" role="tab" aria-selected="false" aria-controls="tabSpecFunc" onclick="switchTab('tabSpecFunc', this)">Spécifications fonctionnelles (FEAT / UC / RG)</button>
          <button class="tab-btn" role="tab" aria-selected="false" aria-controls="tabSpecTech" onclick="switchTab('tabSpecTech', this)">Spécifications techniques & Figures</button>
        </nav>
        """
        specs_panels_html = f"""
        <div id="tabSpecFunc" class="tab-panel" role="tabpanel">{specs_panel['functional_html']}</div>
        <div id="tabSpecTech" class="tab-panel" role="tabpanel">{specs_panel['technical_html']}</div>
        """

    css = _BASE_CSS.replace("{{", "{").replace("}}", "}")
    js = _COMMON_JS.replace("{{", "{").replace("}}", "}")
    audit_meta_json = json.dumps(
        {"audit_id": results.audit_id, "project": meta.project},
        ensure_ascii=False,
    ).replace("</", "<\\/")

    # Contexte AKM v2 & diagramme C4 SVG interactif (si dat-knowledge.json présent)
    out_path = Path(output_dir)
    dat_model_for_c4 = None
    c4_interactive_html = ""
    c4_svg_count = 0
    for dat_cand in (out_path / "dat-knowledge.json", out_path / "dat" / "dat-knowledge.json"):
        if dat_cand.is_file():
            try:
                from myarchitec.dat.c4_builder import render_c4_svg
                from myarchitec.dat.models import ArchitectureKnowledgeModel

                dat_model_for_c4 = ArchitectureKnowledgeModel.model_validate(
                    json.loads(dat_cand.read_text(encoding="utf-8"))
                )
                svgs = [
                    f'<div class="vis-card"><h4>{_esc(d.title)}</h4>{render_c4_svg(d)}</div>'
                    for d in dat_model_for_c4.c4_diagrams
                    if d.elements and d.syntax_valid
                ]
                c4_svg_count = len(svgs)
                if svgs:
                    c4_interactive_html = (
                        '<div class="vis-grid vis-wide" id="c4InteractiveGrid">'
                        + "".join(svgs)
                        + "</div>"
                    )
            except Exception:
                dat_model_for_c4 = None
            break

    graph_ctx = build_component_context_index(out_path, dat_model=dat_model_for_c4)
    graph_ctx_json = json.dumps(graph_ctx, ensure_ascii=False).replace("</", "<\\/")
    cross_nav_html = render_portal_cross_nav("audit", target)
    arch_diagram_total = len(diagram_cards) + c4_svg_count

    page = f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Audit d'architecture — {_esc(meta.project)}</title>
<style>
{css}
{SHARED_DARK_AND_PRINT_CSS}
</style>
</head>
<body>
<header>
  <div>
    {cross_nav_html}
    <h1>{'Portail Architecture & Spécifications' if specs_panel else "Audit d'architecture"} — {_esc(meta.project)}</h1>
    <div class="sub">
      Audit ID : {_esc(results.audit_id)} · Commit/Empreinte :
      <span title="{_esc(meta.commit or meta.directory_sha256 or '-')}">{_esc(_short_ref(meta.commit or meta.directory_sha256))}</span><button type="button" class="btn-copy" aria-label="Copier l'empreinte complète" onclick="copyText({_esc(json.dumps(meta.commit or meta.directory_sha256 or ''))}, this)">Copier</button> ·
      Date : {_esc(meta.audit_date.isoformat())} ·
      <span title="{_esc(meta.referential)}">Référentiel v{_esc(meta.referential_version)} ({stats.total} exigences)</span>
    </div>
  </div>
  <div class="header-actions">
    <button type="button" class="btn-toolbar btn-ghost" id="btnDashCmd" onclick="openDashCmd()" aria-label="Recherche rapide Ctrl+K">Recherche (Ctrl+K)</button>
    <button type="button" class="btn-toolbar btn-ghost" id="btnViewMode" onclick="toggleExecutiveMode(this)">Vue Exécutive</button>
    <button type="button" class="btn-toolbar btn-ghost" id="btnDarkMode" onclick="toggleDarkMode(this)">Mode sombre</button>
    <button type="button" class="btn-toolbar" id="btnExportReviewYaml" onclick="exportReviewYaml()">Exporter human-review.yml</button>
    <button type="button" class="btn-print" onclick="window.print()">Imprimer / Export PDF</button>
  </div>
</header>
{tab_bar_html}
<div class="layout-shell">
<aside class="sidebar-nav" aria-label="Navigation rapide">
  <div class="nav-title">Sommaire rapide</div>
  <a href="#sec-kpis">Synthèse & CAT</a>
  {'<a href="#sec-next">À traiter</a>' if next_steps_html else ''}
  {'<a href="#sec-story">Comprendre</a>' if story else ''}
  <a href="#sec-strengths">Points forts</a>
  <a href="#sec-visuals">Indicateurs</a>
  {'<a href="#sec-architecture">Architecture</a>' if (diagram_cards or c4_interactive_html) else ''}
  {'<a href="#sec-kafka">Flux Kafka</a>' if kafka_html else ''}
  {'<a href="#sec-reading">Lecture du code</a>' if code_notes else ''}
  <a href="#sec-matrix">Matrice ({stats.total})</a>
  <a href="#sec-findings" class="tech-only">Constats ({len(results.findings)})</a>
  <a href="#sec-remediation">Remédiation ({len(results.remediation_plan)})</a>
</aside>
<main>
  <div id="tabAudit" class="tab-panel active" role="tabpanel">
    <div class="kpi-grid" id="sec-kpis">
      <div class="kpi" id="kpiScore">
        <div class="val">{_esc(score_val)} {score_delta_html}</div>
        <div class="lbl">{_esc(score_lbl)}{' (indicatif)' if mat.is_indicative and score_val != 'N/S' else ''}</div>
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
    {diff_banner_html}
    {next_steps_html}

    <section id="sec-strengths">
      <h2>Points forts relevés</h2>
      <ul>{strengths_html}</ul>
    </section>

    {_story_html(story)}

    <section id="sec-visuals">
      <h2>Indicateurs</h2>
      <div class="vis-grid">
        {''.join(gallery_cards) if gallery_cards else '<p>Aucun graphique disponible.</p>'}
      </div>
    </section>
    {f'''<section id="sec-architecture">
      <h2>Architecture existante <span class="count-pill">{arch_diagram_total} diagramme(s)</span></h2>
      {c4_interactive_html}
      <div class="vis-grid vis-wide">{''.join(diagram_cards)}</div>
    </section>''' if (diagram_cards or c4_interactive_html) else ''}
    {kafka_html}
    {_code_notes_html(code_notes)}

    <section id="sec-matrix">
      <h2>Matrice de conformité ({stats.total} exigences) <span class="count-pill" id="matrixCount"></span></h2>
      <div class="chips" id="matrixChips" role="group" aria-label="Filtres rapides">
        <button type="button" class="chip active" data-preset="all" aria-pressed="true" onclick="setMatrixChip('all')">Tout ({stats.total})</button>
        <button type="button" class="chip" data-preset="nv" aria-pressed="false" onclick="setMatrixChip('nv')">À instruire ({stats.not_verifiable})</button>
        <button type="button" class="chip" data-preset="cat" aria-pressed="false" onclick="setMatrixChip('cat')">Bloquantes CAT ({len(cat.entries)})</button>
        <button type="button" class="chip" data-preset="auto" aria-pressed="false" onclick="setMatrixChip('auto')">Pré-évaluées AUTO ({auto_eval_count})</button>
        <span class="vis-hint">Cliquer une ligne (ou Entrée) ouvre le détail, la justification et la revue.</span>
      </div>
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
        <button type="button" class="btn-sm" id="btnResetMatrixFilters" onclick="resetMatrixFilters()">Réinitialiser</button>
        <button type="button" class="btn-sm" id="btnExportMatrixCsv" onclick="exportTableCsv('matrixTable', 'matrice-conformite.csv')">Export CSV</button>
      </div>
      <table id="matrixTable">
        <thead>
          <tr><th>ID</th><th>Exigence</th><th>Domaine</th><th>Statut</th><th>Criticité</th><th>Constats</th><th>Revue</th><th class="col-just">Justification</th></tr>
        </thead>
        <tbody>{''.join(matrix_rows)}</tbody>
      </table>
    </section>

    <section id="sec-findings" class="tech-only">
      <h2>Registre des constats ({len(results.findings)}) <span class="count-pill" id="findingsCount"></span></h2>
      {f'<p>{_esc(read_by_llm)}</p>' if (read_by_llm := examination_sentence(results)) else ''}
      <div class="review-bar">
        <label for="reviewerName"><strong>Relecteur :</strong></label>
        <input type="text" id="reviewerName" placeholder="Nom / rôle du relecteur..." oninput="onReviewChange()" />
        <span class="count-pill" id="reviewModifiedCount">0 décision(s) modifiée(s)</span>
        <button type="button" class="btn-sm" onclick="exportReviewYaml()">Télécharger human-review.yml</button>
      </div>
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
        <button type="button" class="btn-sm" id="btnResetFindingFilters" onclick="resetFindingFilters()">Réinitialiser</button>
      </div>
      <div id="findingsList">
        {''.join(finding_cards) if finding_cards else '<p>Aucun constat ouvert.</p>'}
      </div>
    </section>

    <section id="sec-remediation">
      <h2>Plan de remédiation P0–P3 <span class="count-pill" id="remediationCount"></span></h2>
      <div class="filters">
        <label><input type="checkbox" id="quickWinOnly" onchange="filterRemediation()" /> Quick Wins uniquement</label>
        <button type="button" class="btn-sm" id="btnExportRemediationCsv" onclick="exportTableCsv('remediationTable', 'plan-remediation.csv')">Export CSV</button>
      </div>
      {f'<p class="vis-hint">{_esc(rem_note)}</p>' if (rem_note := proposals_note(results.remediation_plan)) else ''}
      <table id="remediationTable">
        <thead>
          <tr><th>ID</th><th>Priorité</th><th>Quick Win</th><th>Action</th><th>Effort estimé</th><th>Constats</th><th>Critère d'acceptation</th></tr>
        </thead>
        <tbody>{''.join(rem_rows) if rem_rows else f'<tr><td colspan="7"><div class="empty-state" id="remediationEmpty">{_esc(rem_empty_text)}</div></td></tr>'}</tbody>
      </table>
    </section>
  </div>
  {specs_panels_html}
</main>
</div>

<aside class="drawer" id="reqDrawer" role="dialog" aria-modal="true" aria-labelledby="reqDrawerTitle" aria-hidden="true">
  <div class="drawer-head">
    <div><h3 id="reqDrawerTitle"></h3><div class="vis-hint" id="reqDrawerMeta"></div></div>
    <button type="button" class="btn-sm" onclick="closeReqDrawer()" aria-label="Fermer le détail">Fermer</button>
  </div>
  <div class="drawer-body" id="reqDrawerBody"></div>
</aside>

<div id="c4DrawerBackdrop" class="drawer-backdrop" onclick="closeC4Drawer()"></div>
<aside class="drawer" id="c4ContextDrawer" role="dialog" aria-modal="true" aria-labelledby="c4DrawerTitle" aria-hidden="true">
  <div class="drawer-head">
    <div><h3 id="c4DrawerTitle">Composant C4</h3><div class="vis-hint" id="c4DrawerMeta"></div></div>
    <button type="button" id="btnCloseC4Drawer" class="btn-sm" onclick="closeC4Drawer()" aria-label="Fermer le contexte composant">Fermer</button>
  </div>
  <div class="drawer-body" id="c4DrawerBody"></div>
</aside>

<div id="dashCmdModal" role="dialog" aria-modal="true" aria-label="Recherche rapide Ctrl+K" aria-hidden="true" style="display:none;position:fixed;inset:0;background:rgba(15,23,42,0.55);z-index:920;align-items:flex-start;justify-content:center;padding-top:10vh;" onclick="if(event.target===this)closeDashCmd()">
  <div style="background:var(--card,#fff);color:var(--text,#1e293b);width:min(640px,94vw);border-radius:10px;border:1px solid var(--border,#e2e8f0);padding:14px;box-shadow:0 18px 40px rgba(0,0,0,0.28);">
    <div style="display:flex;gap:8px;align-items:center;margin-bottom:10px;">
      <input type="search" id="dashCmdInput" placeholder="Rechercher STD-*, F-*, RG-*, ADR-*, composant ou fichier..." style="flex:1;padding:8px 10px;border:1px solid var(--border,#cbd5e1);border-radius:6px;background:var(--bg,#fff);color:var(--text,#1e293b);" oninput="renderDashCmdResults()" />
      <button type="button" class="btn-sm" onclick="closeDashCmd()" aria-label="Fermer">Échap</button>
    </div>
    <div id="dashCmdList" role="listbox" style="max-height:52vh;overflow-y:auto;font-size:0.86rem;"></div>
  </div>
</div>

<div id="lightbox" role="dialog" aria-modal="true" aria-hidden="true" aria-label="Aperçu agrandi" onclick="if(event.target===this)closeLightbox()">
  <button type="button" class="lightbox-close" onclick="closeLightbox()" aria-label="Fermer l'aperçu">Fermer (Échap)</button>
  <img id="lightboxImg" src="" alt="" />
  <p id="lightboxCaption"></p>
</div>

<script>
window.__MYARCHITEC_AUDIT_META__ = {audit_meta_json};
window.__MYARCHITEC_GRAPH_CONTEXT__ = {graph_ctx_json};
{js}
{SHARED_PRINT_DETAILS_JS}
{SHARED_C4_DRAWER_JS}
(function() {{
  function _e(s) {{ return String(s || '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c])); }}
  let _cmdReturnFocus = null;
  let _cmdMatches = [];
  let _cmdSelected = 0;

  function _activateCmdItem(it) {{
    if (!it) return;
    window.closeDashCmd();
    if (it.kind === 'component') {{
      window.openC4Drawer(it.id, it.label, 'component', it.status);
    }} else if (it.kind === 'requirement') {{
      const auditTab = document.querySelector('[aria-controls="tabAudit"]');
      if (auditTab && typeof switchTab === 'function') switchTab('tabAudit', auditTab);
      const ms = document.getElementById('matrixSearch');
      if (ms) {{ ms.value = it.id; if (typeof filterMatrix === 'function') filterMatrix(); }}
      document.getElementById('sec-matrix')?.scrollIntoView({{ behavior: 'smooth', block: 'start' }});
    }} else if (it.kind === 'finding') {{
      const auditTab = document.querySelector('[aria-controls="tabAudit"]');
      if (auditTab && typeof switchTab === 'function') switchTab('tabAudit', auditTab);
      const fs = document.getElementById('findingSearch');
      if (fs) {{ fs.value = it.id; if (typeof filterFindings === 'function') filterFindings(); }}
      document.getElementById('sec-findings')?.scrollIntoView({{ behavior: 'smooth', block: 'start' }});
    }} else {{
      window.openC4Drawer(it.component || it.id, it.component || it.label, it.kind, it.status);
    }}
  }}

  function _syncCmdSelection() {{
    const box = document.getElementById('dashCmdList');
    if (!box) return;
    box.querySelectorAll('[data-cmd-idx]').forEach((el, idx) => {{
      const sel = idx === _cmdSelected;
      el.classList.toggle('cmd-selected', sel);
      el.setAttribute('aria-selected', String(sel));
      if (sel) el.scrollIntoView({{ block: 'nearest' }});
    }});
  }}

  window.openDashCmd = function() {{
    const m = document.getElementById('dashCmdModal');
    if (!m) return;
    _cmdReturnFocus = document.activeElement;
    m.style.display = 'flex';
    m.setAttribute('aria-hidden', 'false');
    const inp = document.getElementById('dashCmdInput');
    if (inp) {{ inp.value = ''; inp.focus(); }}
    window.renderDashCmdResults();
  }};
  window.closeDashCmd = function() {{
    const m = document.getElementById('dashCmdModal');
    if (m) {{ m.style.display = 'none'; m.setAttribute('aria-hidden', 'true'); }}
    if (_cmdReturnFocus && typeof _cmdReturnFocus.focus === 'function') _cmdReturnFocus.focus();
    _cmdReturnFocus = null;
  }};
  window.renderDashCmdResults = function() {{
    const q = (document.getElementById('dashCmdInput')?.value || '').trim().toLowerCase();
    _cmdMatches = (window.__MYARCHITEC_GRAPH_CONTEXT__?.search_index || []).filter(it => !q || (it.id + ' ' + it.label + ' ' + it.kind + ' ' + it.component).toLowerCase().includes(q)).slice(0, 30);
    _cmdSelected = 0;
    const box = document.getElementById('dashCmdList');
    if (!box) return;
    box.innerHTML = _cmdMatches.length
      ? _cmdMatches.map((it, idx) => '<div class="cmd-item' + (idx === 0 ? ' cmd-selected' : '') + '" role="option" aria-selected="' + (idx === 0 ? 'true' : 'false') + '" data-cmd-idx="' + idx + '"><span class="badge badge-muted">' + _e(it.kind) + '</span> <strong>' + _e(it.id) + '</strong> — <span>' + _e(it.label) + '</span></div>').join('')
      : '<p style="color:var(--muted);padding:8px;">Aucun résultat.</p>';
  }};

  document.getElementById('dashCmdList')?.addEventListener('click', ev => {{
    const row = ev.target.closest('[data-cmd-idx]');
    if (!row) return;
    const idx = parseInt(row.dataset.cmdIdx || '-1', 10);
    if (idx >= 0 && _cmdMatches[idx]) _activateCmdItem(_cmdMatches[idx]);
  }});
  document.getElementById('dashCmdList')?.addEventListener('mousemove', ev => {{
    const row = ev.target.closest('[data-cmd-idx]');
    if (!row) return;
    const idx = parseInt(row.dataset.cmdIdx || '-1', 10);
    if (idx >= 0 && idx !== _cmdSelected) {{ _cmdSelected = idx; _syncCmdSelection(); }}
  }});
  document.getElementById('dashCmdInput')?.addEventListener('keydown', ev => {{
    if (!_cmdMatches.length) return;
    if (ev.key === 'ArrowDown') {{ ev.preventDefault(); _cmdSelected = (_cmdSelected + 1) % _cmdMatches.length; _syncCmdSelection(); }}
    else if (ev.key === 'ArrowUp') {{ ev.preventDefault(); _cmdSelected = (_cmdSelected - 1 + _cmdMatches.length) % _cmdMatches.length; _syncCmdSelection(); }}
    else if (ev.key === 'Enter') {{ ev.preventDefault(); _activateCmdItem(_cmdMatches[_cmdSelected]); }}
  }});
  document.addEventListener('click', ev => {{
    const node = ev.target.closest('.c4-node[data-component-id]');
    if (node) openC4Drawer(node.dataset.componentId, node.dataset.componentName, node.dataset.componentKind, node.dataset.componentStatus);
  }});
  document.addEventListener('keydown', ev => {{
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'k') {{ ev.preventDefault(); openDashCmd(); }}
    if (ev.key === 'Escape') {{ closeC4Drawer(); closeDashCmd(); closeLightbox(); }}
  }});
}})();
</script>
</body>
</html>
"""

    # Contrôle sur le texte déséchappé : `&quot;****…&quot;` (extrait déjà masqué puis échappé HTML)
    # ne doit pas être pris pour un secret en clair, et un secret échappé ne doit pas passer inaperçu.
    leaked = contains_unredacted_secret_in_html(page)
    if leaked:
        raise AuditError(
            ErrorCode.SECRET_EXPOSURE_BLOCKED,
            f"Secret non masqué détecté dans audit-dashboard.html: {', '.join(leaked)}.",
        )

    if project := current_project():
        page = project.link_html(page)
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

    trace_path = resolved_dir / "spec-traceability.json"
    trace_data = json.loads(trace_path.read_text(encoding="utf-8")) if trace_path.is_file() else {}
    comp_status = str(trace_data.get("completeness_status") or "").strip().lower()
    raw_dm = trace_data.get("draft_markers")
    if isinstance(raw_dm, dict):
        draft_markers = int(raw_dm.get("total")) if "total" in raw_dm else sum(
            int(v) for v in raw_dm.values() if isinstance(v, (int, float))
        )
    else:
        draft_markers = int(raw_dm or 0)
    status_badge = ""
    if comp_status == "draft":
        status_badge = f' <span class="badge badge-warn">Brouillon ({draft_markers} à instruire)</span>'
    elif comp_status == "instructed":
        status_badge = ' <span class="badge badge-ok">Instruit</span>'

    css = _BASE_CSS.replace("{{", "{").replace("}}", "}")
    specs_js = """
function closeLightbox() {
  const lb = document.getElementById('lightbox');
  if (lb) { lb.style.display = 'none'; lb.setAttribute('aria-hidden', 'true'); }
}
function openLightbox(src, caption) {
  const lb = document.getElementById('lightbox');
  document.getElementById('lightboxImg').src = src;
  document.getElementById('lightboxCaption').textContent = caption;
  lb.style.display = 'flex';
  lb.setAttribute('aria-hidden', 'false');
}
function switchTab(panelId, btn) {
  document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab-btn').forEach(b => { b.classList.remove('active'); b.setAttribute('aria-selected', 'false'); });
  const target = document.getElementById(panelId);
  if (target) target.classList.add('active');
  if (btn) { btn.classList.add('active'); btn.setAttribute('aria-selected', 'true'); }
}
function filterTable(inputId, tableId) {
  const q = (document.getElementById(inputId)?.value || '').trim().toLowerCase();
  document.querySelectorAll('#' + tableId + ' tbody tr').forEach(tr => {
    tr.style.display = (!q || (tr.textContent || '').toLowerCase().includes(q)) ? '' : 'none';
  });
}
function toggleDarkMode(btn) {
  const isDark = document.body.classList.toggle('dark-mode');
  if (btn) btn.textContent = isDark ? 'Mode clair' : 'Mode sombre';
  try { localStorage.setItem('myarchitec-dark-mode', isDark ? '1' : '0'); } catch (e) {}
}
document.addEventListener('keydown', ev => { if (ev.key === 'Escape') closeLightbox(); });
try {
  if (localStorage.getItem('myarchitec-dark-mode') === '1') {
    document.body.classList.add('dark-mode');
    const b = document.getElementById('btnDarkMode');
    if (b) b.textContent = 'Mode clair';
  }
} catch (e) {}
"""
    cross_nav_html = render_portal_cross_nav("specs", target)

    page = f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Spécifications — {_esc(m['project_name'])}</title>
<style>
{css}
{SHARED_DARK_AND_PRINT_CSS}
</style>
</head>
<body>
<header>
  <div>
    {cross_nav_html}
    <h1>Spécifications fonctionnelles &amp; techniques — {_esc(m['project_name'])}{status_badge}</h1>
    <div class="sub">Topologie : {_esc(m['topology'])} · Date : {_esc(m['generated_at'])}{_esc(audit_info)}</div>
  </div>
  <div class="header-actions">
    <button type="button" class="btn-toolbar btn-ghost" id="btnDarkMode" onclick="toggleDarkMode(this)">Mode sombre</button>
    <button type="button" class="btn-print" onclick="window.print()">Imprimer / Export PDF</button>
  </div>
</header>
<nav class="tab-bar" role="tablist">
  <button class="tab-btn active" role="tab" aria-selected="true" aria-controls="tabOverview" onclick="switchTab('tabOverview', this)">Vue d'ensemble (01)</button>
  <button class="tab-btn" role="tab" aria-selected="false" aria-controls="tabFunc" onclick="switchTab('tabFunc', this)">Spécifications fonctionnelles (02)</button>
  <button class="tab-btn" role="tab" aria-selected="false" aria-controls="tabTech" onclick="switchTab('tabTech', this)">Spécifications techniques &amp; Figures (03)</button>
</nav>
<div class="layout-shell">
  <aside class="sidebar-nav" aria-label="Sommaire des spécifications">
    <div class="nav-title">Navigation</div>
    <a href="#tabOverview" onclick="switchTab('tabOverview', document.querySelector('[aria-controls=tabOverview]'))">Vue d'ensemble (01)</a>
    <a href="#tabFunc" onclick="switchTab('tabFunc', document.querySelector('[aria-controls=tabFunc]'))">Fonctionnalités ({len(m['feat_items'])})</a>
    <a href="#tabFunc" onclick="switchTab('tabFunc', document.querySelector('[aria-controls=tabFunc]'))">Cas d'usage ({len(m['use_cases'])})</a>
    <a href="#tabFunc" onclick="switchTab('tabFunc', document.querySelector('[aria-controls=tabFunc]'))">Règles métier ({len(m['business_rules'])})</a>
    <a href="#tabTech" onclick="switchTab('tabTech', document.querySelector('[aria-controls=tabTech]'))">Stack &amp; Interfaces</a>
    <a href="#tabTech" onclick="switchTab('tabTech', document.querySelector('[aria-controls=tabTech]'))">Modèles &amp; Dettes</a>
  </aside>
  <main>
    <div id="tabOverview" class="tab-panel active" role="tabpanel">{panel['overview_html']}</div>
    <div id="tabFunc" class="tab-panel" role="tabpanel">{panel['functional_html']}</div>
    <div id="tabTech" class="tab-panel" role="tabpanel">{panel['technical_html']}</div>
  </main>
</div>
<div id="lightbox" role="dialog" aria-modal="true" aria-hidden="true" aria-label="Aperçu agrandi" onclick="if(event.target===this)closeLightbox()">
  <button type="button" class="lightbox-close" onclick="closeLightbox()" aria-label="Fermer l'aperçu">Fermer (Échap)</button>
  <img id="lightboxImg" src="" alt="" />
  <p id="lightboxCaption"></p>
</div>
<script>
{specs_js}
{SHARED_PRINT_DETAILS_JS}
</script>
</body>
</html>
"""

    # Contrôle sur le texte déséchappé : `&quot;****…&quot;` (extrait déjà masqué puis échappé HTML)
    # ne doit pas être pris pour un secret en clair, et un secret échappé ne doit pas passer inaperçu.
    leaked = contains_unredacted_secret_in_html(page)
    if leaked:
        raise AuditError(
            ErrorCode.SECRET_EXPOSURE_BLOCKED,
            f"Secret non masqué détecté dans specs-dashboard.html: {', '.join(leaked)}.",
        )

    if project := current_project():
        page = project.link_html(page)
    target.write_text(page, encoding="utf-8")
    return target
