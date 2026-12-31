"""Socle visuel et interactif partagé entre les 5 portails HTML offline Argos Architect.

Centralise :
- les tokens CSS light/dark conformes au contraste WCAG AA,
- la feuille `@media print` propre (mode clair forcé, pas de coupure de grands tableaux),
- les hooks JS `beforeprint`/`afterprint` pour déplier les `<details>` à l'impression PDF,
- la barre de navigation inter-portails (Audit / Spécifications / DAA / DAT / DEX / Kafka / Dossier), remise à jour quand un portail s'ajoute,
- le tiroir contextuel C4 unifié (sans fallback trompeur sur les nœuds externes/acteurs/BDD).
"""

from __future__ import annotations

import html
import os
from pathlib import Path
import re
from typing import Literal

from myarchitec.common.visual_theme import dark_figures_css, font_face_css

SHARED_DARK_AND_PRINT_CSS = font_face_css() + dark_figures_css() + """
  .vis-card, .c4-card, .figure { overflow-x: auto; }
  body.dark-mode { --primary: #60A5FA; --secondary: #93C5FD; --bg: #0F172A; --card: #1E293B; --border: #334155; --text: #F1F5F9; --muted: #94A3B8; --even: #0B1220; --code-bg: #0B1220; }
  .portal-cross-nav { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin-top: 6px; }
  .portal-cross-link { display: inline-block; padding: 2px 9px; border-radius: 999px; font-size: 0.74rem; font-weight: 600; color: #E2E8F0; background: rgba(255,255,255,0.14); border: 1px solid rgba(255,255,255,0.28); text-decoration: none; }
  .portal-cross-link:hover { background: rgba(255,255,255,0.26); color: #fff; }
  .portal-cross-current { display: inline-block; padding: 2px 9px; border-radius: 999px; font-size: 0.74rem; font-weight: 700; color: #1B365D; background: #FFFFFF; border: 1px solid #FFFFFF; }
  @media print {
    body, body.dark-mode { --primary: #1B365D !important; --secondary: #2B4C7E !important; --bg: #FFFFFF !important; --card: #FFFFFF !important; --border: #CBD5E1 !important; --text: #1E293B !important; --muted: #475569 !important; --even: #F8FAFC !important; --code-bg: #F1F5F9 !important; background: #FFFFFF !important; color: #1E293B !important; }
    .portal-cross-nav, .filters, .btn-print, .btn-toolbar, .btn-hdr, .btn-sm, .btn-copy, .review-bar, .review-controls, .sidebar-nav, .tab-bar, #datSidebar, #datQualFilters, #daaSidebar, #c4ContextDrawer, #c4DrawerBackdrop, #dashCmdModal, .drawer, .drawer-backdrop, .mermaid-src, #lightbox { display: none !important; }
    .layout-shell, .shell { display: block !important; max-width: none !important; margin: 0 !important; padding: 0 !important; }
    main { border: none !important; padding: 0 !important; background: #FFFFFF !important; }
    .col-just { display: table-cell !important; }
    .tab-panel { display: block !important; }
    section, table { break-inside: auto !important; page-break-inside: auto !important; }
    tr, .kpi, .c4-card, .vis-card { break-inside: avoid !important; page-break-inside: avoid !important; }
    h1, h2, h3 { break-after: avoid !important; page-break-after: avoid !important; }
  }
"""

SHARED_PRINT_DETAILS_JS = """
(function() {
  let _openedForPrint = [];
  window.addEventListener('beforeprint', function() {
    _openedForPrint = [];
    document.querySelectorAll('details').forEach(function(el) {
      if (!el.open && !el.classList.contains('mermaid-src')) {
        el.open = true;
        _openedForPrint.push(el);
      }
    });
  });
  window.addEventListener('afterprint', function() {
    _openedForPrint.forEach(function(el) { el.open = false; });
    _openedForPrint = [];
  });
})();
"""

SHARED_C4_DRAWER_JS = """
(function() {
  function _esc(s) { return String(s || '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
  function _nk(s) { return String(s || '').toLowerCase().replace(/[^a-z0-9._-]+/g, '-').replace(/^-+|-+$/g, ''); }
  function _qualBadgeClass(q) {
    const u = String(q || '').toUpperCase();
    if (['DECLARED', 'COMPLIANT', 'VALIDATED', 'CONFORME'].includes(u)) return 'b-decl';
    if (['OBSERVED', 'FACT', 'FAIT'].includes(u)) return 'b-obs';
    if (['STALE'].includes(u)) return 'b-stale';
    if (['CONFLICT', 'DIVERGENT', 'CONFLICTING', 'NON_COMPLIANT', 'CRITICAL', 'CRITIQUE'].includes(u)) return 'b-conf';
    if (['INFERRED', 'PROPOSED', 'PARTIALLY_COMPLIANT', 'DEDUCTION', 'HYPOTHESIS'].includes(u)) return 'b-inf';
    return 'b-unk';
  }
  const _EXTERNAL_KINDS = new Set(['person', 'actor', 'database', 'broker', 'queue', 'external_system', 'external', 'edge_gateway']);
  let _c4ReturnFocus = null;

  window._qualBadgeClass = _qualBadgeClass;

  window.closeC4Drawer = function() {
    const d = document.getElementById('c4ContextDrawer');
    const bd = document.getElementById('c4DrawerBackdrop');
    if (d) { d.classList.remove('open'); d.setAttribute('aria-hidden', 'true'); }
    if (bd) bd.classList.remove('open');
    if (_c4ReturnFocus && typeof _c4ReturnFocus.focus === 'function') _c4ReturnFocus.focus();
    _c4ReturnFocus = null;
  };

  window.openC4Drawer = function(compId, compName, compKind, compStatus) {
    _c4ReturnFocus = document.activeElement;
    const ctx = window.__MYARCHITEC_GRAPH_CONTEXT__ || {};
    const comps = ctx.components || {};
    const kindLow = String(compKind || 'component').toLowerCase();
    const isExternal = _EXTERNAL_KINDS.has(kindLow);
    const kName = _nk(compName);
    const kId = _nk(compId);
    let rec = comps[kName] || comps[kId] || null;
    if (!rec && !isExternal) {
      rec = comps[_nk(ctx.project_slug)] || null;
    }
    const titleEl = document.getElementById('c4DrawerTitle');
    const metaEl = document.getElementById('c4DrawerMeta');
    const bodyEl = document.getElementById('c4DrawerBody');
    if (titleEl) titleEl.textContent = compName || compId || 'Composant';
    const staleTxt = (rec && rec.stale_count > 0) ? ' · STALE : ' + rec.stale_count : '';
    if (metaEl) {
      metaEl.textContent = (compKind || 'component') + ' · ' + (compStatus || (rec && rec.status) || 'OBSERVED') + staleTxt + (ctx.commit ? ' · ' + String(ctx.commit).slice(0, 8) : '');
    }
    const parts = [];
    if (rec) {
      if (rec.requirements && rec.requirements.length) {
        parts.push('<div class="drawer-sec"><h4>Exigences (' + rec.requirements.length + ')</h4>' + rec.requirements.map(r => '<div class="drawer-item"><strong>' + _esc(r.id) + '</strong> · <span class="qbadge ' + _qualBadgeClass(r.qualification || r.status) + '">' + _esc(r.status) + '</span><div>' + _esc(r.title) + '</div></div>').join('') + '</div>');
      }
      if (rec.spec_items && rec.spec_items.length) {
        parts.push('<div class="drawer-sec"><h4>Règles métier &amp; Specs (' + rec.spec_items.length + ')</h4>' + rec.spec_items.map(s => '<div class="drawer-item"><strong>' + _esc(s.id) + '</strong> · <span class="qbadge ' + _qualBadgeClass(s.qualification) + '">' + _esc(s.qualification) + '</span><div>' + _esc(s.title) + '</div></div>').join('') + '</div>');
      }
      if (rec.adrs && rec.adrs.length) {
        parts.push('<div class="drawer-sec"><h4>Décisions ADR (' + rec.adrs.length + ')</h4>' + rec.adrs.map(a => '<div class="drawer-item"><strong>' + _esc(a.id) + '</strong> · <span class="qbadge ' + _qualBadgeClass(a.qualification || a.status) + '">' + _esc(a.status) + '</span><div>' + _esc(a.title) + '</div></div>').join('') + '</div>');
      }
      if (rec.divergences && rec.divergences.length) {
        parts.push('<div class="drawer-sec"><h4>Divergences &amp; Évolutions (' + rec.divergences.length + ')</h4>' + rec.divergences.map(dv => '<div class="drawer-item"><strong>' + _esc(dv.id) + '</strong> · <span class="qbadge b-conf">' + _esc(dv.severity) + '</span><div>' + _esc(dv.title) + '</div></div>').join('') + '</div>');
      }
      if (rec.sources && rec.sources.length) {
        parts.push('<div class="drawer-sec"><h4>Evidence Viewer (' + rec.sources.length + ')</h4>' + rec.sources.map(src => '<div class="drawer-item"><code>' + _esc(src.file) + ':' + _esc(src.start_line) + '</code>' + (src.symbol ? ' — ' + _esc(src.symbol) : '') + '</div>').join('') + '</div>');
      }
    }
    if (!parts.length) {
      parts.push(
        isExternal
          ? '<p style="color:var(--muted);">Nœud externe ou d\\'infrastructure (' + _esc(compKind) + ') : aucun constat ni règle métier directement rattaché à ce nœud dans le graphe AKM v2.</p>'
          : '<p style="color:var(--muted);">Aucun élément associé dans le graphe AKM v2 pour ce composant.</p>'
      );
    }
    if (ctx.truncated) {
      parts.push('<p style="font-size:0.76rem;color:var(--muted);">Index inline tronqué (budget HTML offline) — voir <code>' + _esc(ctx.graph_file || 'myarchitec-graph.json') + '</code>.</p>');
    }
    if (bodyEl) bodyEl.innerHTML = parts.join('');
    const d = document.getElementById('c4ContextDrawer');
    const bd = document.getElementById('c4DrawerBackdrop');
    if (d) { d.classList.add('open'); d.setAttribute('aria-hidden', 'false'); }
    if (bd) bd.classList.add('open');
    const closeBtn = document.getElementById('btnCloseC4Drawer');
    if (closeBtn) closeBtn.focus();
  };
})();
"""


Portal = Literal["audit", "specs", "daa", "dat", "dex", "kafka"]
_NAV_RE = re.compile(r"<!--portal-nav:(audit|specs|daa|dat|dex|kafka)-->.*?<!--/portal-nav-->", re.DOTALL)


def portal_links(page: Path) -> list[tuple[str, str]]:
    """Documents HTML présents dans le dossier de ``page`` : libellé et adresse relative."""
    rows = (("Audit", "audit-dashboard.html"), ("Architecture applicative", "daa/daa.html"), ("Architecture technique", "dat/dat.html"),
            ("Exploitation", "dex/dex.html"), ("Spécifications", "specs/specs-dashboard.html"), ("Flux Kafka", "kafka-flow.html"))
    return [(label, rel) for label, rel in rows if (page.parent / rel).is_file()]


def render_portal_cross_nav(
    current_portal: Portal,
    portal_file: Path,
) -> str:
    """Barre de navigation vers les portails voisins présents sur le disque.

    Elle est encadrée de repères, même vide : ``refresh_portal_navs`` la complète quand un autre portail est généré.
    """
    return f"<!--portal-nav:{current_portal}-->{_nav_links(current_portal, portal_file)}<!--/portal-nav-->"


def refresh_portal_navs(output_dir: Path) -> list[Path]:
    """Remet à jour la barre des portails d'un dossier, quel que soit leur ordre de génération."""
    changed: list[Path] = []
    for sub in ("", "specs", "daa", "dat", "dex"):
        for name in ("audit-dashboard.html", "specs-dashboard.html", "daa.html", "dat.html", "dex.html", "kafka-flow.html"):
            path = output_dir / sub / name
            if not path.is_file():
                continue
            text = path.read_bytes().decode("utf-8")
            new = _NAV_RE.sub(lambda m, p=path: render_portal_cross_nav(m[1], p), text, count=1)
            if new != text:
                path.write_bytes(new.encode("utf-8"))
                changed.append(path)
    return changed


def _nav_links(current_portal: Portal, portal_file: Path) -> str:
    base_dir = portal_file.parent
    candidates: list[tuple[str, str, list[Path]]] = [
        ("synthesis", "Synthèse", [base_dir / "synthese.html", base_dir.parent / "synthese.html"]),
        ("audit", "Portail Audit", [base_dir / "audit-dashboard.html", base_dir.parent / "audit-dashboard.html"]),
        ("specs", "Portail Spécifications", [base_dir / "specs-dashboard.html", base_dir / "specs" / "specs-dashboard.html", base_dir.parent / "specs" / "specs-dashboard.html"]),
        ("daa", "Architecture applicative", [base_dir / "daa.html", base_dir / "daa" / "daa.html", base_dir.parent / "daa" / "daa.html"]),
        ("dat", "Auto-DAT arc42", [base_dir / "dat.html", base_dir / "dat" / "dat.html", base_dir.parent / "dat" / "dat.html", base_dir.parent / "dat.html"]),
        ("dex", "Dossier d'exploitation", [base_dir / "dex.html", base_dir / "dex" / "dex.html", base_dir.parent / "dex" / "dex.html"]),
        ("kafka", "Flux Kafka", [base_dir / "kafka-flow.html", base_dir.parent / "kafka-flow.html"]),
        ("dossier", "Index Dossier", [base_dir / "dossier-index.md", base_dir.parent / "dossier-index.md"]),
    ]
    current_labels = {
        "audit": "Portail Audit",
        "specs": "Portail Spécifications",
        "daa": "Architecture applicative",
        "dat": "Auto-DAT arc42",
        "dex": "Dossier d'exploitation",
        "kafka": "Flux Kafka",
    }
    links: list[str] = []
    for key, label, paths in candidates:
        if key == current_portal:
            continue
        found = next((p for p in paths if p.is_file()), None)
        if found is None:
            continue
        rel = os.path.relpath(found, base_dir).replace("\\", "/")
        links.append(f'<a class="portal-cross-link" href="{html.escape(rel, quote=True)}">{html.escape(label)}</a>')
    if not links:
        return ""
    cur_pill = f'<span class="portal-cross-current" aria-current="page">{html.escape(current_labels.get(current_portal, current_portal))}</span>'
    return f'<nav class="portal-cross-nav" aria-label="Autres livrables du dossier">{cur_pill}{"".join(links)}</nav>'
