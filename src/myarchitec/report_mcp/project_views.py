"""Vues d'une longue liste de projets : par répertoires, langage, socle technique, application ou verdict.

Le Studio et la page d'accueil d'un portefeuille partagent le même code JavaScript, sans dépendance ni réseau.
"""

from __future__ import annotations

from collections.abc import Sequence
import re
from typing import Any

from myarchitec.common.project import PROJECTS_DIR

# Un fichier de configuration ou de documentation ne dit pas dans quel langage un projet est écrit.
_NOT_CODE = frozenset({"XML", "YAML", "JSON", "Properties", "Markdown", "Dockerfile"})
# Présents dans presque tous les dépôts : ils ne comptent que si rien d'autre n'est écrit.
_SCRIPTS = frozenset({"SQL", "Shell", "PowerShell"})
# Du plus structurant au plus accessoire : le premier trouvé donne le socle du projet.
_STACKS = ("Spring Boot", "ASP.NET Core", "Angular", "AngularJS", "React", "Vue", "Oracle Forms", "IBM DataStage")


def _names(items: Any) -> list[str]:
    return [str(x["name"]) for x in items or [] if isinstance(x, dict) and x.get("name")]


def code_languages(languages: Sequence[Any]) -> list[dict[str, Any]]:
    """Langages de programmation du projet, du plus présent au moins présent, avec leur part des fichiers de code."""
    known = [x for x in languages or [] if isinstance(x, dict) and x.get("name") not in _NOT_CODE and isinstance(x.get("files"), int) and x["files"] > 0]
    kept = [x for x in known if x["name"] not in _SCRIPTS] or known
    total = sum(x["files"] for x in kept)
    return [{"name": str(x["name"]), "share": round(100 * x["files"] / total)} for x in sorted(kept, key=lambda x: (-x["files"], str(x["name"])))]


def _segments(path: str) -> list[str]:
    path = re.sub(r"^[a-z+]+://(?:[^/@]*@)?", "", path.strip().rstrip("/"), flags=re.I)
    if m := re.match(r"^[\w.-]+@([\w.-]+):(.+)$", path):  # git@hôte:groupe/projet.git
        path = f"{m[1]}/{m[2]}"
    found = [s for s in re.split(r"[\\/]+", path.removesuffix(".git")) if s not in ("", ".")]
    return [f"/{found[0]}", *found[1:]] if found and path.startswith("/") else found


def source_segments(repository: str, rel_dir: str, project: str) -> list[str]:
    """Emplacement du projet analysé, dossier par dossier ; à défaut, celui de ses livrables."""
    if found := _segments(repository or ""):
        return found
    parts = [] if rel_dir == "." else rel_dir.split("/")
    if PROJECTS_DIR in parts[:-1]:
        parts = parts[parts.index(PROJECTS_DIR) + 1:]
    return parts or [project]


def project_profile(results: dict[str, Any], rel_dir: str, project: str) -> dict[str, Any]:
    """Ce qui permet de ranger un projet, lu dans son ``audit-results.json``."""
    inventory = results.get("inventory") or {}
    languages = code_languages(inventory.get("languages") or [])
    frameworks = _names(inventory.get("frameworks"))
    present = {*frameworks, *(x["name"] for x in languages)}
    return {
        "source_segments": source_segments(str((results.get("metadata") or {}).get("repository") or ""), rel_dir, project),
        "languages": languages[:5],
        "main_language": languages[0]["name"] if languages else None,
        "stack": next((s for s in _STACKS if s in present), None),
        "frameworks": frameworks[:12],
    }


def views_toolbar(prefix: str, *, cards: bool = False) -> str:
    """Barre de choix de la vue ; ``pvSetup`` la remplit et l'affiche."""
    shape = ('<span class="pv-seg" role="group" aria-label="Affichage"><button type="button" data-pv-shape="cartes">Cartes</button>'
             '<button type="button" data-pv-shape="liste">Liste</button></span>') if cards else ""
    return (f'<div class="pv-bar" id="{prefix}Bar" style="display:none"><span class="pv-lbl">Organiser par</span><span class="pv-seg" role="group" aria-label="Organiser les projets par"></span>{shape}'
            '<span class="pv-fold"><button type="button" data-pv-fold="1">Tout déplier</button><button type="button" data-pv-fold="0">Tout replier</button></span>'
            '<span class="pv-count" role="status"></span></div>')


VIEWS_CSS = """
  .pv-bar { display: flex; flex-wrap: wrap; gap: 8px 12px; align-items: center; margin: 0 0 12px; font-size: 0.84rem; }
  .pv-lbl, .pv-count { color: var(--muted); } .pv-count { margin-left: auto; }
  .pv-seg { display: inline-flex; flex-wrap: wrap; border: 1px solid var(--border); border-radius: 8px; overflow: hidden; }
  .pv-seg button { border: 0; background: var(--card); color: var(--text); padding: 6px 11px; font: inherit; font-weight: 600; cursor: pointer; }
  .pv-seg button + button { border-left: 1px solid var(--border); }
  .pv-seg button[aria-pressed=true] { background: #1B365D; color: #fff; }
  body.dark-mode .pv-seg button[aria-pressed=true] { background: #2563EB; }
  .pv-fold button { border: 0; background: none; color: var(--text); text-decoration: underline; text-underline-offset: 3px; font: inherit; cursor: pointer; padding: 4px 6px; }
  .pv-bar button:focus-visible, .pv-tog:focus-visible { outline: 2px solid #2F6DB5; outline-offset: -2px; }
  .pv-root { color: var(--muted); font-size: 0.84rem; margin: 0 0 8px; overflow-wrap: anywhere; }
  .pv-tog { border: 0; background: none; color: inherit; font: inherit; font-weight: 700; cursor: pointer; padding: 2px 4px; text-align: left; overflow-wrap: anywhere; }
  .pv-tog::before { content: '▸'; display: inline-block; width: 1.1em; } .pv-tog[aria-expanded=true]::before { content: '▾'; }
  .pv-sum { font-weight: 400; color: var(--muted); margin-left: 8px; } .pv-sum b { color: var(--text); }
  table.pv-table tr.pv-group th { position: static; background: var(--even, var(--card)); color: var(--text); text-align: left; font-weight: 400; padding: 6px 8px; border-bottom: 1px solid var(--border); }
  .pv-table td:first-child { overflow-wrap: anywhere; min-width: 11rem; }
  .pv-sec { margin: 0 0 8px; padding: 6px 8px; background: var(--even, var(--card)); border: 1px solid var(--border); border-radius: 8px; }
  .pv-cards { margin-bottom: 14px; }
  @media (max-width: 760px) { .pv-count { margin-left: 0; width: 100%; } .pv-sum { display: block; margin-left: 1.4em; } }
  @media print { .pv-bar { display: none; } }
"""

# Un projet y est décrit par : path, language, stack, application, state {rank, label}, score, blocked, critical, open.
VIEWS_JS = r"""
const PV_MODES = [['repertoires', 'Répertoires'], ['langages', 'Langage principal'], ['socles', 'Socle technique'], ['applications', 'Application'], ['verdicts', 'Verdict'], ['aucun', 'Sans regroupement']];
const PV_FEW = 12, PV_MANY = 60;
function pvEsc(s) { return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }
function pvName(a, b) { return String(a).localeCompare(String(b), 'fr', { numeric: true, sensitivity: 'base' }); }
function pvAvailable(items) {
  return PV_MODES.filter(m => (m[0] !== 'socles' || items.some(p => p.stack)) && (m[0] !== 'applications' || items.some(p => p.application))
    && (m[0] !== 'langages' || items.some(p => p.language)) && (m[0] !== 'verdicts' || items.some(p => p.state)));
}
function pvStats(items) {
  const scores = items.filter(p => typeof p.score === 'number').map(p => p.score);
  const sum = k => items.reduce((n, p) => n + Number(p[k] || 0), 0);
  const out = ['<b>' + items.length + '</b> projet' + (items.length > 1 ? 's' : '')];
  if (scores.length) out.push((scores.length > 1 ? 'score moyen ' : 'score ') + '<b>' + Math.round(scores.reduce((a, b) => a + b, 0) / scores.length) + '</b>');
  const add = (n, one, many) => { if (n) out.push('<b>' + n + '</b> ' + (n > 1 ? many : one)); };
  add(sum('blocked'), 'NO-GO', 'NO-GO');
  add(sum('critical'), 'constat critique', 'constats critiques');
  add(sum('open'), 'élément à instruire', 'éléments à instruire');
  add(items.filter(p => p.failed).length, 'analyse en échec', 'analyses en échec');
  return out.join(' · ');
}
function pvTree(items) {
  const make = (label, key) => ({ label: label, key: key, dirs: new Map(), items: [] });
  const top = make('', 'd:');
  items.forEach(p => {
    let node = top;
    p.path.slice(0, -1).forEach(s => {
      if (!node.dirs.has(s)) node.dirs.set(s, make(s, node.key + '/' + s));
      node = node.dirs.get(s);
    });
    node.items.push(p);
  });
  const finish = node => {
    let kids = [...node.dirs.values()].map(finish);
    // Une suite de dossiers sans autre contenu tient sur une ligne : a/b/c.
    if (kids.length === 1 && !node.items.length && node !== top) return { label: node.label + '/' + kids[0].label, key: kids[0].key, groups: kids[0].groups, items: kids[0].items, all: kids[0].all };
    kids.sort((a, b) => pvName(a.label, b.label));
    return { label: node.label, key: node.key, groups: kids, items: node.items, all: kids.flatMap(k => k.all).concat(node.items) };
  };
  return finish(top);
}
/* {root, groups, items} ; un groupe : {label, key, groups, items, all}. */
function pvGroup(items, mode) {
  if (mode === 'aucun') return { groups: [], items: items };
  if (mode === 'repertoires') {
    const t = pvTree(items);
    return t.groups.length === 1 && !t.items.length ? { root: t.groups[0].label, groups: t.groups[0].groups, items: t.groups[0].items } : t;
  }
  const of = {
    langages: p => p.language, socles: p => p.stack, applications: p => p.application, verdicts: p => p.state && p.state.label
  }[mode];
  const none = { langages: 'Langage non déterminé', socles: 'Aucun socle reconnu', applications: 'Projets sans échange repéré', verdicts: 'Sans verdict' }[mode];
  const by = new Map();
  items.forEach(p => {
    const v = of(p) || '';
    if (!by.has(v)) by.set(v, { label: v || none, key: mode + ':' + v, last: !v, rank: p.state ? p.state.rank : 9, groups: [], items: [] });
    by.get(v).items.push(p);
  });
  const groups = [...by.values()];
  groups.forEach(g => { g.all = g.items; });
  groups.sort((a, b) => (a.last - b.last) || (mode === 'verdicts' ? a.rank - b.rank : 0) || (b.items.length - a.items.length) || pvName(a.label, b.label));
  return { groups: groups, items: [] };
}
/* opts : name, items(), el, bar, head [titres] , row(p) -> cellules, card(p) -> html, empty, onChange(). */
function pvSetup(opts) {
  const v = { mode: null, shape: null, open: {}, filtered: false };
  const store = 'myarchitec-vue-' + opts.name;
  try { Object.assign(v, JSON.parse(localStorage.getItem(store) || '{}')); } catch (e) {}
  v.open = {};
  const seg = opts.bar.querySelector('.pv-seg');
  const save = () => { try { localStorage.setItem(store, JSON.stringify({ mode: v.mode, shape: v.shape })); } catch (e) {} };
  v.resolved = () => {
    const all = opts.all ? opts.all() : opts.items();
    const modes = pvAvailable(all).map(m => m[0]);
    return {
      mode: modes.includes(v.mode) ? v.mode : (all.length > PV_FEW ? 'repertoires' : 'aucun'),
      shape: !opts.card ? 'liste' : (v.shape === 'cartes' || v.shape === 'liste') ? v.shape : (all.length > PV_FEW ? 'liste' : 'cartes')
    };
  };
  v.set = (mode, shape) => { v.mode = mode || v.mode; v.shape = shape || v.shape; v.open = {}; save(); v.render(); if (opts.onChange) opts.onChange(); };
  v.render = () => {
    const items = opts.items(), all = opts.all ? opts.all() : items, now = v.resolved(), modes = pvAvailable(all);
    opts.bar.style.display = all.length > 1 ? '' : 'none';
    seg.innerHTML = modes.map(m => '<button type="button" data-pv-mode="' + m[0] + '" aria-pressed="' + (m[0] === now.mode) + '">' + m[1] + '</button>').join('');
    opts.bar.querySelectorAll('[data-pv-shape]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.pvShape === now.shape)));
    opts.bar.querySelector('.pv-count').textContent = items.length === all.length ? all.length + ' projets' : items.length + ' projets sur ' + all.length;
    if (!items.length) { opts.el.innerHTML = '<p class="muted">' + pvEsc(opts.empty || 'Aucun projet ne correspond aux filtres.') + '</p>'; return; }
    const tree = pvGroup(items, now.mode), cards = now.shape === 'cartes';
    opts.bar.querySelector('.pv-fold').style.display = tree.groups.length ? '' : 'none';
    // Repliée, une longue liste se lit d'abord comme un bilan par groupe ; une recherche montre toujours ses résultats.
    const isOpen = g => g.key in v.open ? v.open[g.key] : items.length < all.length || items.length <= PV_MANY;
    const button = g => '<button type="button" class="pv-tog" data-pv-key="' + pvEsc(g.key) + '" aria-expanded="' + isOpen(g) + '">' + pvEsc(g.label) + '</button><span class="pv-sum">' + pvStats(g.all) + '</span>';
    const pad = d => d ? ' style="padding-left:' + (8 + d * 22) + 'px"' : '';
    const rows = (node, d) => node.groups.map(g => '<tr class="pv-group"><th scope="rowgroup" colspan="' + opts.head.length + '"' + pad(d) + '>' + button(g) + '</th></tr>' + (isOpen(g) ? rows(g, d + 1) : '')).join('')
      + node.items.map(p => '<tr>' + opts.row(p, now.mode).map((c, i) => '<td' + (i ? '' : pad(d)) + '>' + c + '</td>').join('') + '</tr>').join('');
    const blocks = (node, d) => node.groups.map(g => '<div style="margin-left:' + Math.min(d, 4) * 14 + 'px"><div class="pv-sec">' + button(g) + '</div></div>' + (isOpen(g) ? blocks(g, d + 1) : '')).join('')
      + (node.items.length ? '<div class="grid pv-cards" style="margin-left:' + Math.min(d, 4) * 14 + 'px">' + node.items.map(p => opts.card(p, now.mode)).join('') + '</div>' : '');
    opts.el.innerHTML = (tree.root ? '<p class="pv-root">Dossier commun : <code>' + pvEsc(tree.root) + '</code></p>' : '')
      + (cards ? blocks(tree, 0) : '<div style="overflow-x:auto"><table class="pv-table"><thead><tr>' + opts.head.map(h => '<th scope="col">' + pvEsc(h) + '</th>').join('') + '</tr></thead><tbody>' + rows(tree, 0) + '</tbody></table></div>');
  };
  opts.bar.addEventListener('click', ev => {
    const b = ev.target.closest('button');
    if (!b) return;
    if (b.dataset.pvFold) {
      const walk = gs => gs.forEach(g => { v.open[g.key] = b.dataset.pvFold === '1'; walk(g.groups); });
      walk(pvGroup(opts.items(), v.resolved().mode).groups);
      v.render();
      return;
    }
    const mode = b.dataset.pvMode, bar = opts.bar;
    v.set(mode, b.dataset.pvShape);
    // Les boutons viennent d'être refaits : le clavier garde sa place.
    if (mode) bar.querySelector('[data-pv-mode="' + mode + '"]').focus();
  });
  opts.el.addEventListener('click', ev => {
    const b = ev.target.closest('.pv-tog');
    if (!b) return;
    const key = b.dataset.pvKey;
    v.open[key] = b.getAttribute('aria-expanded') !== 'true';
    v.render();
    [...opts.el.querySelectorAll('.pv-tog')].find(x => x.dataset.pvKey === key)?.focus();
  });
  return v;
}
const PV_STATES = { 'NO-GO CAT': 0, 'NON STATUABLE CAT': 1, 'GO SOUS RÉSERVE CAT': 2, 'GO CAT': 3 };
/* D'une fiche de `scan_reports_gallery` à un projet rangeable. */
function pvItem(p) {
  return {
    path: p.source_segments && p.source_segments.length ? p.source_segments : [p.project], language: p.main_language, stack: p.stack, application: p.application,
    state: p.cat_verdict ? { label: p.cat_verdict, rank: PV_STATES[p.cat_verdict] ?? 8 } : null,
    score: p.kind === 'audit' && typeof p.maturity_score === 'number' && !/^Score non significatif/.test(p.score_display || '') ? p.maturity_score : null,
    blocked: p.cat_verdict === 'NO-GO CAT' ? 1 : 0, critical: p.findings_critical, open: p.review_open_count, p: p
  };
}
function pvLanguages(p) {
  const l = p.languages || [];
  return l.length ? l.slice(0, 3).map((x, i) => (i ? '' : '<strong>') + pvEsc(x.name) + (i ? '' : '</strong>') + (l.length > 1 ? ' ' + (x.share < 1 ? '&lt;1' : x.share) + ' %' : '')).join(' · ') : '<span class="muted">—</span>';
}
"""


__all__ = ["VIEWS_CSS", "VIEWS_JS", "code_languages", "project_profile", "source_segments", "views_toolbar"]
