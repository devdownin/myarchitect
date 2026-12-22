"""DAA en portail HTML autonome : aucune ressource externe, aucun plafond de lignes, tout est relié.

Le texte vient du même rendu Markdown que ``daa.md`` et ``daa.docx``. S'y ajoutent ce qu'un écran permet : schémas
vectoriels, recherche, et une fiche par entité (attributs, relations, points d'entrée qui l'atteignent, écarts).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
import html
from pathlib import Path
import re
import tempfile
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.project import current_project
from myarchitec.common.redaction import contains_unredacted_secret, redact_text
from myarchitec.repo_mcp.data_model import display_names, group_entities
from myarchitec.report_mcp.portal_theme import (
    SHARED_DARK_AND_PRINT_CSS,
    SHARED_PRINT_DETAILS_JS,
    refresh_portal_navs,
    render_portal_cross_nav,
)

from .blocks import parse_blocks
from .figures import render_figure
from .generator import SCREEN, render_daa_markdown

FOLD = 40  # lignes montrées d'emblée ; le reste s'ouvre d'un clic et reste cherchable
_SEVERITY_CLASS = {"élevée": "b-conf", "moyenne": "b-inf", "faible": "b-unk"}


def _esc(text: Any) -> str:
    return html.escape(str(text), quote=True)


def _soft(escaped: str) -> str:
    """Coupure permise après ``/``, ``.`` et ``_`` dans un long identifiant déjà échappé."""
    return re.sub(r"([/._])(?=\w)", r"\1<wbr>", escaped) if len(escaped) > 24 else escaped


def _inline(text: str) -> str:
    """Markdown en ligne du DAA : code, gras. Le contenu d'un code n'est jamais interprété."""
    out = []
    for part in re.split(r"(`[^`]*`)", text):
        if len(part) > 1 and part[0] == part[-1] == "`":
            out.append(f"<code>{_soft(_esc(part[1:-1]))}</code>")
        else:
            out.append(re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", _esc(part)))
    return "".join(out)


class _Entities:
    """Adresse des fiches d'entités. Un nom porté par deux entités ne reçoit pas de lien : il serait arbitraire."""

    def __init__(self, k: dict[str, Any]) -> None:
        self.all: list[dict[str, Any]] = k["data_model"]["entities"]
        self.anchor = {id(e): f"entite-{i}" for i, e in enumerate(self.all, 1)}
        names = Counter(e["name"] for e in self.all)
        tables = Counter(e["table"].casefold() for e in self.all)
        self.by_name = {e["name"]: e for e in self.all if names[e["name"]] == 1}
        self.by_table = {e["table"].casefold(): e for e in self.all if tables[e["table"].casefold()] == 1}
        self.by_id: dict[tuple[str, str], dict[str, Any]] = {(e["service"], e["id"]): e for e in self.all}
        self.diagrams = {
            d["mermaid"].strip(): {name: self.anchor[id(self.by_id[key])] for key, name in display_names(group).items()}
            for d, (_t, group) in zip(k["data_model"]["diagrams"], group_entities(self.all), strict=True)
        }

    def link(self, entity: dict[str, Any] | None, label: str) -> str:
        return f'<a href="#{self.anchor[id(entity)]}">{label}</a>' if entity else label


def _table(head: Sequence[str], rows: Sequence[Sequence[str]], fold: int = FOLD) -> str:
    """Tableau dont les cellules sont déjà en HTML."""
    ths = "".join(f'<th scope="col">{_esc(h)}</th>' for h in head)
    trs = "".join(f'<tr{" class=more" if i >= fold else ""}>' + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for i, r in enumerate(rows))
    more = (f'<button type="button" class="btn-sm btn-more">Afficher les {len(rows)} lignes</button>' if len(rows) > fold else "")
    return (f'<div class="tbl{" folded" if more else ""}"><div class="scroll"><table><thead><tr>{ths}</tr></thead><tbody>{trs}</tbody>'
            f"</table></div>{more}</div>")


def _cells(head: list[str], row: list[str], ents: _Entities) -> list[str]:
    out = []
    for name, cell in zip(head, row, strict=True):
        shown, bare = _inline(cell), cell.strip("*`")
        if name in ("Entité", "Vers"):
            shown = ents.link(ents.by_name.get(bare), shown)
        elif name == "Entités atteintes":
            shown = ", ".join(ents.link(ents.by_name.get(n), _esc(n)) for n in cell.split(", "))
        elif name == "De":
            shown = ents.link(ents.by_name.get(bare.split(".")[0]), shown)
        elif name == "Table" and "Entité" not in head:
            shown = ents.link(ents.by_table.get(bare.casefold()), shown)
        elif name == "Gravité":
            shown = f'<span class="qbadge {_SEVERITY_CLASS.get(bare, "b-unk")}">{shown}</span>'
        out.append(shown)
    return out


def _figures(mermaid: str, caption: str, ents: _Entities, work: Path) -> str:
    anchors = ents.diagrams.get(mermaid.strip(), {})
    kind = mermaid.split(None, 1)[0]
    out = []
    for fig in render_figure(mermaid, work / "figure.svg"):
        svg = fig.path.read_text(encoding="utf-8").strip()
        if anchors:  # une entité mène à sa fiche, même sans script
            svg = re.sub(r'<g class="node" data-a="([^"]+)">(.*?)</g>',
                         lambda m: f'<a href="#{anchors[m[1]]}">{m[0]}</a>' if m[1] in anchors else m[0], svg)
        elif kind == "flowchart":
            svg = svg.replace('<g class="node"', '<g class="node" tabindex="0" role="button"')
        svg = svg.replace("<svg ", f'<svg role="img" aria-label="{_esc(caption)}" ', 1)
        hint = '<span class="hint">Touchez un composant pour ne garder que ses liens.</span>' if kind == "flowchart" and 'class="edge"' in svg else ""
        note = " ".join(x for x in (_inline(fig.note), hint) if x)
        out.append(f'<figure class="fig"><div class="fig-bar"><button type="button" class="btn-sm btn-zoom" hidden>Ajuster à la largeur</button></div>'
                   f'<div class="scroll fig-scroll" tabindex="0">{svg}</div>' + (f"<figcaption>{note}</figcaption>" if note else "") + "</figure>")
    return "".join(out)


def _entity_cards(k: dict[str, Any], ents: _Entities) -> str:
    """Une fiche par entité : tous ses attributs, ses relations dans les deux sens, son usage et ses écarts."""
    reached: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ep in k["interfaces"]["endpoints"]:
        for name in ep["entities"]:
            reached[name].append(ep)
    gaps: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for x in k["data_model"]["mismatches"]:
        gaps[x["table"].casefold()].append(x)
    incoming: dict[int, list[str]] = defaultdict(list)
    for e in ents.all:
        for r in e["relations"]:
            target = ents.by_id.get((e["service"], r["target"]))
            if target is not None and r["owning"]:
                incoming[id(target)].append(ents.link(e, _esc(e["name"])) + f" ({_esc(r['cardinality'])})")
    cards = []
    for e in ents.all:
        parts = []
        if e["attributes"]:
            rows = []
            for a in e["attributes"]:
                marks = [t for t, on in (("clé", a["pk"]), ("unique", a["unique"]), ("version", a["version"]),
                                         ("généré", a["generated"]), ("calculé", a["computed"])) if on]
                null = "non lu" if a["nullable"] is None else "oui" if a["nullable"] else "non"
                rows.append([f"<strong>{_esc(a['name'])}</strong>" + (f'<br><span class="sub">{_esc(a["origin"])}</span>' if a["origin"] else ""),
                             _esc(a["type"]) + (f" ({a['length']})" if a["length"] else ""), f"<code>{_esc(a['column'])}</code>", null,
                             ", ".join(marks) or "–", f"<code>{_soft(_esc(a['path']) + ':' + str(a['line']))}</code>"])
            parts.append(_table(["Attribut", "Type", "Colonne", "Accepte null", "Rôle", "Preuve"], rows, fold=10**9))
        lines = []
        for r in e["relations"]:
            target = ents.by_id.get((e["service"], r["target"]))
            held = ", ".join(f"<code>{_esc(c['name'])}</code>" for c in r["columns"]) or (
                f"table <code>{_esc(r['join_table'])}</code>" if r["join_table"] else "")
            field = "" if r["field"].startswith("→") else f"<code>{_esc(r['field'])}</code> : "
            lines.append(f"<li>{field}{_esc(r['cardinality'])} vers {ents.link(target, _esc(r['target_name']))}"
                         + (f", porté par {held}" if held else "") + "</li>")
        if lines:
            parts.append(f"<h4>Relations</h4><ul>{''.join(lines)}</ul>")
        if incoming[id(e)]:
            parts.append(f"<h4>Référencée par</h4><p>{', '.join(dict.fromkeys(incoming[id(e)]))}</p>")
        if ents.by_name.get(e["name"]) is e and reached[e["name"]]:
            parts.append("<h4>Points d'entrée qui l'atteignent</h4><ul>" + "".join(
                f"<li><strong>{_esc(p['method'])}</strong> <code>{_soft(_esc(p['route']))}</code> · <code>{_soft(_esc(p['handler']))}</code></li>"
                for p in reached[e["name"]]) + "</ul>")
        if ents.by_table.get(e["table"].casefold()) is e and (mine := gaps[e["table"].casefold()]):
            word = {"high": "élevée", "medium": "moyenne", "low": "faible"}
            parts.append("<h4>Écarts avec le schéma</h4><ul>" + "".join(
                f'<li><span class="qbadge {_SEVERITY_CLASS[word[x["severity"]]]}">{word[x["severity"]]}</span> {_esc(x["detail"])}</li>'
                for x in mine) + "</ul>")
        cards.append(f'<details class="entity" id="{ents.anchor[id(e)]}"><summary><strong>{_esc(e["name"])}</strong> '
                     f'<code>{_esc(e["table"])}</code> <span class="sub">{len(e["attributes"])} attribut(s)</span></summary>'
                     f'<p class="sub"><code>{_soft(_esc(e["path"]) + ":" + str(e["line"]))}</code></p>{"".join(parts)}</details>')
    return "".join(cards)


def _toc(link: str, subs: list[str]) -> str:
    """Une rubrique du sommaire ; ses sous-titres sont repliés quand ils noieraient les autres."""
    if len(subs) <= 12:
        return link + "".join(subs)
    return f'{link}<details class="toc-more"><summary>{len(subs)} sous-rubriques</summary>{"".join(subs)}</details>'


def _steps(flow: dict[str, Any]) -> str:
    rows = [[str(n), f"<code>{_esc(s['from'])}</code>", f"<code>{_esc(s['to'])}.{_esc(s['label'])}</code>",
             f"<code>{_soft(_esc(s['evidence']))}</code>"] for n, s in enumerate(flow["steps"], 2)]
    return (f"<details><summary>Preuve de chaque appel ({len(rows)})</summary>"
            + _table(["Étape", "Appelant", "Appel", "Preuve"], rows, fold=10**9) + "</details>") if rows else ""


def render_daa_html(k: dict[str, Any], portal_file: Path | None = None) -> str:
    ents = _Entities(k)
    flows = {f["mermaid"].strip(): f for f in k["flows"]}
    body: list[str] = []
    toc: list[tuple[str, list[str]]] = []
    section = sub = intro = number = ""
    listing = False
    with tempfile.TemporaryDirectory() as tmp:

        def close() -> None:
            nonlocal listing
            if listing:
                body.append("</ul>")
                listing = False
            if section == "Modèle de données":
                body.append(f'<h3 id="entites">Fiches des entités</h3>{redact_text(_entity_cards(k, ents), code_context=True).text}')
                toc[-1][1].append('<a class="toc-sub" href="#entites">Fiches des entités</a>')
            if section:
                body.append("</section>")

        for kind, value in parse_blocks(render_daa_markdown(k, SCREEN)):
            if listing and kind != "bullet":
                body.append("</ul>")
                listing = False
            if kind == "h0":
                continue
            if kind == "h1":
                close()
                number, section = re.match(r"(\d+)\. (.*)$", value).groups()  # type: ignore[union-attr]
                sub = ""
                toc.append((f'<a class="toc-link" href="#s{number}">{_esc(value)}</a>', []))
                body.append(f'<section id="s{number}"><h2>{_esc(value)}</h2>')
            elif kind == "h2":
                sub = value
                anchor = f"s{number}-{len(toc[-1][1]) + 1}"
                toc[-1][1].append(f'<a class="toc-sub" href="#{anchor}">{_inline(value)}</a>')
                body.append(f'<h3 id="{anchor}">{_inline(value)}</h3>')
            elif kind == "mermaid":
                body.append(_figures(value, re.sub(r"[`*]", "", sub or section), ents, Path(tmp)))
                if flow := flows.get(value.strip()):
                    body.append(_steps(flow))
            elif kind == "table":
                head, rows = value
                body.append(_table(head, [_cells(head, r, ents) for r in rows]))
            elif kind == "bullet":
                if not listing:
                    body.append("<ul>")
                    listing = True
                body.append(f"<li>{_inline(value)}</li>")
            elif not section:
                intro = value.strip("_")
            else:
                body.append(f"<p>{_inline(value)}</p>")
        close()
    nav = render_portal_cross_nav("daa", portal_file) if portal_file else ""
    siblings = [(n, t) for n, t in (("daa.docx", "Word"), ("daa-knowledge.json", "JSON")) if portal_file and portal_file.with_name(n).is_file()]
    files = "".join(f'<a class="btn-hdr" href="{n}">{t}</a>' for n, t in siblings)
    commit = k["source"]["commit"]
    where = " · ".join(x for x in (f"Branche : {k['source']['branch']}" if k["source"]["branch"] else "",
                                   f"Commit : {commit[:8]}" if commit else "") if x)
    values = {"css": _CSS + SHARED_DARK_AND_PRINT_CSS + _PRINT, "js": SHARED_PRINT_DETAILS_JS + _JS, "name": _esc(k["project_name"]),
              "nav": nav, "where": _esc(where), "files": files, "toc": "".join(_toc(*t) for t in toc), "intro": _inline(intro), "body": "".join(body)}
    project = current_project()
    if project:
        values["body"] = project.link_html(values["body"])
    # Un seul passage : un texte du dépôt qui ressemblerait à un repère n'est pas remplacé.
    return re.sub(r"@@(\w+)@@", lambda m: values[m[1]], _PAGE)


def write_daa_html(k: dict[str, Any], output_dir: Path) -> str:
    """Écrit ``daa.html`` et ajoute son lien aux portails déjà présents dans le dossier."""
    path = output_dir / "daa.html"
    text = render_daa_html(k, path)
    if contains_unredacted_secret(text):
        raise AuditError(ErrorCode.SECRET_EXPOSURE_BLOCKED, "Secret détecté dans daa.html.")
    path.write_text(text, encoding="utf-8")
    refresh_portal_navs(output_dir.parent if output_dir.name == "daa" else output_dir)
    return str(path)


_PAGE = """<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Architecture applicative — @@name@@</title>
<style>@@css@@</style>
</head>
<body>
<a class="skip" href="#contenu">Aller au contenu</a>
<header>
  <div>@@nav@@
    <h1>Architecture applicative · @@name@@</h1>
    <div class="where">@@where@@</div>
  </div>
  <div class="hdr-actions">@@files@@
    <button type="button" class="btn-hdr" id="btnDark" aria-pressed="false">Mode sombre</button>
    <button type="button" class="btn-hdr" id="btnPrint">Imprimer / PDF</button>
  </div>
</header>
<div class="shell">
  <aside id="daaSidebar">
    <input type="search" id="daaSearch" aria-label="Rechercher dans le dossier" placeholder="Classe, table, route…" />
    <p id="daaCount" class="sub" role="status"></p>
    <nav aria-label="Sommaire">@@toc@@</nav>
  </aside>
  <main id="contenu"><p class="sub">@@intro@@</p>@@body@@</main>
</div>
<script>@@js@@</script>
</body>
</html>
"""

_CSS = """
  :root { --primary:#1B365D; --link:#1D4ED8; --bg:#F8FAFC; --card:#FFFFFF; --border:#E2E8F0; --text:#1E293B; --muted:#475569; --even:#F1F5F9; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:"Segoe UI",system-ui,sans-serif; background:var(--bg); color:var(--text); line-height:1.55; }
  body.dark-mode { --link:#93C5FD; }
  a { color:var(--link); }
  .skip { position:absolute; left:-9999px; } .skip:focus { left:8px; top:8px; background:#fff; padding:6px 10px; z-index:9; }
  header { background:linear-gradient(135deg,#1B365D,#2B4C7E); color:#fff; padding:14px 24px; display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; }
  header h1 { font-size:1.15rem; margin:8px 0 0; overflow-wrap:anywhere; } .where { font-size:.8rem; opacity:.9; }
  .hdr-actions { display:flex; gap:8px; flex-wrap:wrap; }
  .btn-hdr { background:rgba(255,255,255,.14); border:1px solid rgba(255,255,255,.35); color:#fff; border-radius:6px; padding:6px 11px; font-family:inherit; font-size:.8rem; line-height:1.4; font-weight:600; text-decoration:none; cursor:pointer; }
  .btn-sm { background:var(--card); border:1px solid var(--border); color:var(--text); border-radius:6px; padding:5px 10px; font-size:.8rem; font-weight:600; cursor:pointer; }
  .shell { max-width:1440px; margin:18px auto; padding:0 18px; display:grid; grid-template-columns:260px minmax(0,1fr); gap:18px; align-items:start; }
  #daaSidebar { position:sticky; top:14px; background:var(--card); border:1px solid var(--border); border-radius:10px; padding:14px; max-height:calc(100vh - 28px); overflow-y:auto; }
  #daaSearch { width:100%; padding:8px 10px; border:1px solid var(--border); border-radius:6px; background:var(--bg); color:var(--text); font-size:16px; }
  #daaCount { margin:6px 2px; min-height:1.2em; }
  .toc-link, .toc-sub { display:block; padding:4px 8px; border-radius:6px; color:var(--text); text-decoration:none; font-size:.86rem; font-weight:600; overflow-wrap:anywhere; }
  .toc-sub { font-weight:400; padding-left:20px; font-size:.8rem; color:var(--muted); }
  .toc-link:hover, .toc-sub:hover { background:var(--even); }
  .toc-more { border:0; padding:0 0 0 20px; margin:0; font-size:.8rem; color:var(--muted); } .toc-more .toc-sub { padding-left:0; }
  main { overflow-wrap:anywhere; background:var(--card); border:1px solid var(--border); border-radius:10px; padding:20px 24px; min-width:0; }
  h2 { color:var(--primary); border-bottom:2px solid var(--border); padding-bottom:6px; margin:30px 0 14px; font-size:1.3rem; }
  h3 { font-size:1.05rem; margin:24px 0 8px; overflow-wrap:anywhere; } h4 { margin:14px 0 4px; font-size:.9rem; }
  section, h3, details { scroll-margin-top:14px; } section:first-of-type h2 { margin-top:10px; }
  .sub { color:var(--muted); font-size:.84rem; }
  code { font-family:Consolas,ui-monospace,Menlo,monospace; font-size:.9em; overflow-wrap:anywhere; }
  .scroll { overflow-x:auto; }
  table { width:100%; border-collapse:collapse; margin:10px 0; font-size:.87rem; }
  th { background:#1B365D; color:#fff; text-align:left; padding:8px 10px; white-space:nowrap; }
  td { overflow-wrap:break-word; padding:7px 10px; border-bottom:1px solid var(--border); vertical-align:top; min-width:64px; } td code { overflow-wrap:break-word; }
  tbody tr:nth-child(even) { background:var(--even); }
  .folded tr.more, .hidden-row { display:none; } .searching .folded tr.more:not(.hidden-row) { display:table-row; } .searching .btn-more { display:none; }
  .fig { margin:12px 0 18px; } .fig-scroll { background:#fff; border:1px solid var(--border); border-radius:8px; padding:10px; }
  .fig-scroll svg { display:block; margin:0 auto; } .fig.fit svg { width:100%; height:auto; }
  .fig-bar { text-align:right; margin-bottom:5px; } figcaption { color:var(--muted); font-size:.84rem; margin-top:5px; }
  .fig a:focus-visible rect, .node:focus-visible rect { stroke:#D97706; stroke-width:2; } .node { cursor:pointer; outline:none; }
  svg.pick .edge, svg.pick .node { opacity:.13; } svg.pick .on { opacity:1; }
  details { border:1px solid var(--border); border-radius:8px; padding:8px 12px; margin:8px 0; }
  summary { cursor:pointer; overflow-wrap:anywhere; } details:target { border-color:var(--link); }
  .qbadge { display:inline-block; padding:1px 8px; border-radius:999px; font-size:.76rem; font-weight:700; }
  .b-inf { background:#FEF3C7; color:#92400E; } .b-unk { background:#E2E8F0; color:#334155; } .b-conf { background:#FEE2E2; color:#991B1B; }
  :focus-visible { outline:2px solid #D97706; outline-offset:2px; }
  @media (max-width:900px) {
    .shell { grid-template-columns:minmax(0,1fr); padding:0 10px; margin:10px auto; } header { padding:12px 14px; } main { padding:12px 14px; }
    #daaSidebar { position:static; max-height:none; } #daaSidebar .toc-sub, .toc-more { display:none; }
  }
"""

_PRINT = """
  @media print {
    @page { size:A4 landscape; margin:12mm; }
    .fig-bar, .btn-more, .skip, .hdr-actions, .hint {  display:none !important; }
    .folded tr.more { display:table-row !important; } .scroll { overflow:visible !important; }
    .fig-scroll svg { max-width:100%; max-height:170mm; width:auto; height:auto; } .fig { break-inside:avoid; }
    th { background:#F1F5F9; color:#1B365D; border-bottom:1.5px solid #1B365D; }
    header { background:none; color:#1B365D; padding:0 0 8px; }
  }
"""

_JS = """
(function() {
  const $ = (s, r) => Array.from((r || document).querySelectorAll(s));
  const dark = document.getElementById('btnDark');
  function setDark(on) {
    document.body.classList.toggle('dark-mode', on);
    dark.textContent = on ? 'Mode clair' : 'Mode sombre';
    dark.setAttribute('aria-pressed', String(on));
  }
  dark.addEventListener('click', () => {
    const on = !document.body.classList.contains('dark-mode');
    setDark(on);
    try { localStorage.setItem('myarchitec-dark-mode', on ? '1' : '0'); } catch (e) {}
  });
  try { if (localStorage.getItem('myarchitec-dark-mode') === '1') setDark(true); } catch (e) {}
  document.getElementById('btnPrint').addEventListener('click', () => window.print());

  // Un lien vers une fiche fermée l'ouvre, et annule une recherche qui la cacherait.
  function reveal() {
    const el = location.hash && document.getElementById(decodeURIComponent(location.hash.slice(1)));
    if (!el) return;
    if (el.closest('.hidden-row')) { search.value = ''; apply(); }
    if (el.tagName === 'DETAILS') el.open = true;
    el.scrollIntoView();
  }
  window.addEventListener('hashchange', reveal);
  document.addEventListener('click', ev => {
    const a = ev.target.closest('a[href^="#"]');
    if (a && a.getAttribute('href') === location.hash) reveal();
  });

  $('.btn-more').forEach(b => b.addEventListener('click', () => { b.closest('.tbl').classList.remove('folded'); b.remove(); }));

  // Recherche : lignes, puces et fiches. Tous les mots doivent être présents.
  const search = document.getElementById('daaSearch'), count = document.getElementById('daaCount');
  const norm = s => s.normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase();
  const items = $('main tbody tr, main li, main details.entity').filter(el => !el.parentElement.closest('details'))
    .map(el => ({ el: el, text: norm(el.textContent) }));
  function apply() {
    const words = norm(search.value).split(/\\s+/).filter(Boolean);
    let n = 0;
    items.forEach(it => {
      const hit = words.every(w => it.text.includes(w));
      it.el.classList.toggle('hidden-row', !hit);
      if (hit) n++;
    });
    document.body.classList.toggle('searching', words.length > 0);
    $('main .tbl').forEach(t => t.classList.toggle('hidden-row', words.length > 0 && !t.closest('details') && !t.querySelector('tbody tr:not(.hidden-row)')));
    count.textContent = words.length ? (n ? n + (n > 1 ? ' résultats' : ' résultat') : 'Aucun résultat') : '';
  }
  search.addEventListener('input', apply);
  document.addEventListener('keydown', ev => {
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName);
    if (((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'k') || (ev.key === '/' && !typing)) { ev.preventDefault(); search.focus(); search.select(); }
  });

  // Un schéma plus large que la page défile à taille lisible ; un bouton le montre en entier.
  function fit() {
    $('.fig').forEach(f => {
      const svg = f.querySelector('svg'), b = f.querySelector('.btn-zoom'), room = f.querySelector('.fig-scroll').clientWidth - 20;
      const w = Number(svg.getAttribute('width'));
      b.hidden = w <= room;
      if (w <= room) f.classList.remove('fit');
      else if (!f.dataset.set) f.classList.toggle('fit', room / w >= 0.85);
      b.textContent = f.classList.contains('fit') ? 'Taille réelle' : 'Ajuster à la largeur';
    });
  }
  $('.btn-zoom').forEach(b => b.addEventListener('click', () => { const f = b.closest('.fig'); f.dataset.set = '1'; f.classList.toggle('fit'); fit(); }));
  window.addEventListener('resize', fit);
  fit();

  // Composants : isoler les liens d'un nœud.
  $('.node[role=button]').forEach(node => {
    const svg = node.closest('svg'), me = node.dataset.a;
    function pick() {
      const again = svg.dataset.pick === me;
      svg.dataset.pick = again ? '' : me;
      svg.classList.toggle('pick', !again);
      const near = new Set([me]);
      $('.edge', svg).forEach(e => {
        const on = e.dataset.a === me || e.dataset.b === me;
        e.classList.toggle('on', on);
        if (on) { near.add(e.dataset.a); near.add(e.dataset.b); }
      });
      $('.node', svg).forEach(n => { n.classList.toggle('on', near.has(n.dataset.a)); n.setAttribute('aria-pressed', String(!again && n === node)); });
    }
    node.addEventListener('click', pick);
    node.addEventListener('keydown', ev => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); pick(); } });
  });
  reveal();
})();
"""
