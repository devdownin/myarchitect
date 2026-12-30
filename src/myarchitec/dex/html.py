"""DEX en page HTML autonome, pensée pour l'astreinte : fiche en tête, recherche, filtres et commandes à copier."""

from __future__ import annotations

from pathlib import Path
import re
import tempfile
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.project import current_project
from myarchitec.common.french import count
from myarchitec.common.redaction import html_secret_error
from myarchitec.daa.blocks import parse_blocks
from myarchitec.daa.figures import render_figure
from myarchitec.daa.html import _CSS, _JS, _PRINT, _esc, _inline, _table, _toc
from myarchitec.report_mcp.portal_theme import SHARED_DARK_AND_PRINT_CSS, SHARED_PRINT_DETAILS_JS, refresh_portal_navs, render_portal_cross_nav

from .render import STATUS
from .standard import MISSING

_MISSING_HTML = f'<mark class="todo">{_esc(MISSING)}</mark>'
_LEVEL_CLASS = {"Non conforme": "v-red", "Insuffisant": "v-red", "Partiellement exploitable": "v-orange", "Conforme": "v-light", "Industrialisé": "v-green"}


def _text(value: str) -> str:
    # Une URL saisie devient un lien ; seuls http et https sont reconnus.
    linked = re.sub(r"(?<![\w\"=>])(https?://[^\s<,;)&]+(?:&amp;[^\s<,;)&]+)*)", r'<a href="\1" rel="noopener noreferrer">\1</a>', _inline(value))
    return linked.replace(_esc(MISSING), _MISSING_HTML)


def _slug(title: str) -> str:
    m = re.match(r"(?:Annexe ([A-D])|(\d+))\.", title)
    if title.startswith("À compléter"):
        return "priorites"
    return f"annexe-{m[1].lower()}" if m and m[1] else f"s{m[2]}" if m else "s"


def blocks_html(markdown: str) -> tuple[str, str]:
    body: list[str] = []
    toc: list[tuple[str, list[str]]] = []
    anchor, heading, listing = "", "", False
    with tempfile.TemporaryDirectory() as tmp:
        for kind, value in parse_blocks(markdown):
            if listing and kind != "bullet":
                body.append("</ul>")
                listing = False
            if kind == "h0" or (kind == "text" and not anchor):
                continue
            if kind == "h1":
                body.append("</section>" if anchor else "")
                anchor, heading = _slug(value), value
                toc.append((f'<a class="toc-link" href="#{anchor}">{_esc(value)}</a>', []))
                body.append(f'<section id="{anchor}"><h2>{_esc(value)}</h2>')
            elif kind == "h2":
                ops = re.match(r"((?:OPS|INC)-\d{3})\b", value)
                heading, sub = value, ops[1].lower() if ops else f"{anchor}-{len(toc[-1][1]) + 1}"
                toc[-1][1].append(f'<a class="toc-sub" href="#{sub}">{_inline(value)}</a>')
                body.append(f'<h3 id="{sub}">{_text(value)}</h3>')
            elif kind == "mermaid":
                for fig in render_figure(value, Path(tmp) / "figure.svg"):
                    svg = fig.path.read_text(encoding="utf-8").strip().replace("<svg ", f'<svg role="img" aria-label="{_esc(heading)}" ', 1)
                    svg = svg.replace('<g class="node"', '<g class="node" tabindex="0" role="button"')
                    body.append('<figure class="fig"><div class="fig-bar"><button type="button" class="btn-sm btn-zoom" hidden>Ajuster à la largeur</button></div>'
                                f'<div class="scroll fig-scroll" tabindex="0">{svg}</div>' + (f"<figcaption>{_inline(fig.note)}</figcaption>" if fig.note else "")
                                + "</figure>")
            elif kind == "table":
                head, rows = value
                body.append(_table(head, [[_text(c) for c in r] for r in rows], fold=10**9))
            elif kind == "code":
                lang, code = value
                # Une fiche dépliée : la recherche commune la parcourt comme les lignes de tableau.
                body.append(f'<details class="entity cmd" open><summary>Commandes <span class="sub">{_esc(lang)}</span></summary>'
                            f'<button type="button" class="btn-sm btn-copy" hidden>Copier</button><pre><code>{_esc(code)}</code></pre></details>')
            elif kind == "bullet":
                if not listing:
                    body.append("<ul>")
                    listing = True
                body.append(f"<li>{_text(value)}</li>")
            elif value.startswith("_") and value.endswith("_"):
                body.append(f'<p class="sub">{_text(value[1:-1])}</p>')
            else:
                body.append(f"<p>{_text(value)}</p>")
        body.append("</ul></section>" if listing else "</section>")
    return "".join(body), "".join(_toc(*t) for t in toc)


def _link_procedures(page: str) -> str:
    """``OPS-006`` mène à sa fiche quand elle existe ; le contenu d'un code ou d'un lien n'est pas touché."""
    known = set(re.findall(r'<h3 id="(ops-\d{3})"', page))
    parts = re.split(r"(<pre>.*?</pre>|<code>.*?</code>|<h3.*?</h3>|<a .*?</a>|<svg.*?</svg>|<[^>]+>)", page, flags=re.S)
    return "".join(p if i % 2 else re.sub(r"\bOPS-\d{3}\b", lambda m: f'<a href="#{m[0].lower()}">{m[0]}</a>' if m[0].lower() in known else m[0], p)
                   for i, p in enumerate(parts))


def render_dex_html(k: dict[str, Any], markdown: str, portal_file: Path | None = None) -> str:
    q, src = k["quality"], k["source"]
    body, toc = blocks_html(markdown)
    files = "".join(f'<a class="btn-hdr" href="{n}">{t}</a>' for n, t in (("dex.docx", "Word"), ("dex-knowledge.json", "JSON"))
                    if portal_file and portal_file.with_name(n).is_file())
    score = f"{q['score']:.1f} %".replace(".", ",")
    banner = (f'<div class="verdict {_LEVEL_CLASS[q["verdict"]]}" role="status"><strong>{_esc(q["verdict"])}</strong> · {score} · '
              f'<a href="#s22">{count(len(q["blocking"]), "point bloquant", "points bloquants")}, {count(len(q["reserves"]), "réserve")}</a> · <a href="#priorites">{count(len(q["priorities"]), "point")} à traiter avant la production</a></div>')
    where = " · ".join(x for x in (f"{k['standard']['reference']} v{k['standard']['version']}", f"Statut : {STATUS[q['status']]}", f"Généré le {k['generated_at']}",
                                   f"Commit : {src['commit'][:8]}" if src["commit"] else "") if x)
    return blocks_page("Dossier d'exploitation", k["project_name"], where, banner + _link_procedures(body), toc, files=files, hint="OPS-006, MON-001, commande…",
                       nav=render_portal_cross_nav("dex", portal_file) if portal_file else "")


def blocks_page(title: str, name: str, where: str, body: str, toc: str, *, files: str = "", hint: str = "Mot, composant, fichier…", nav: str = "") -> str:
    """Page autonome d'un dossier écrit en Markdown : sommaire, recherche, impression."""
    values = {"css": _CSS + _DEX_CSS + SHARED_DARK_AND_PRINT_CSS + _PRINT + _DEX_PRINT, "js": SHARED_PRINT_DETAILS_JS + _JS + _DEX_JS,
              "title": _esc(title), "hint": _esc(hint), "name": _esc(name), "nav": nav, "where": _esc(where), "files": files,
              "toc": toc, "body": body}
    if project := current_project():
        values["body"] = project.link_html(values["body"])
    return re.sub(r"@@(\w+)@@", lambda m: values[m[1]], _PAGE)


def write_dex_html(k: dict[str, Any], markdown: str, output_dir: Path) -> str:
    path = output_dir / "dex.html"
    text = render_dex_html(k, markdown, path)
    if leak := html_secret_error(text, "dex.html"):
        raise AuditError(ErrorCode.SECRET_EXPOSURE_BLOCKED, leak)
    path.write_text(text, encoding="utf-8")
    refresh_portal_navs(output_dir.parent if output_dir.name == "dex" else output_dir)
    return str(path)


_PAGE = """<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>@@title@@ — @@name@@</title>
<style>@@css@@</style>
</head>
<body>
<a class="skip" href="#contenu">Aller au contenu</a>
<header>
  <div>@@nav@@
    <h1>@@title@@ · @@name@@</h1>
    <div class="where">@@where@@</div>
  </div>
  <div class="hdr-actions">@@files@@
    <button type="button" class="btn-hdr" id="btnDark" aria-pressed="false">Mode sombre</button>
    <button type="button" class="btn-hdr" id="btnPrint">Imprimer / PDF</button>
  </div>
</header>
<div class="shell">
  <aside id="daaSidebar">
    <input type="search" id="daaSearch" aria-label="Rechercher dans le dossier" placeholder="@@hint@@" />
    <p id="daaCount" class="sub" role="status"></p>
    <label class="flt" hidden>Environnement <select id="fltEnv" data-col="Environnement"></select></label>
    <label class="flt" hidden>Composant <select id="fltComp" data-col="Composant"></select></label>
    <nav aria-label="Sommaire">@@toc@@</nav>
  </aside>
  <main id="contenu">@@body@@</main>
</div>
<script>@@js@@</script>
</body>
</html>
"""

_DEX_CSS = """
  .verdict { padding:10px 14px; border-radius:8px; border-left:6px solid; margin-bottom:8px; } .verdict a { color:inherit; }
  .v-red { background:#FEE2E2; color:#7F1D1D; border-color:#B91C1C; } .v-orange { background:#FEF3C7; color:#78350F; border-color:#D97706; }
  .v-light { background:#ECFCCB; color:#365314; border-color:#84CC16; } .v-green { background:#DCFCE7; color:#14532D; border-color:#15803D; }
  mark.todo { background:#FDE68A; color:#78350F; padding:0 4px; border-radius:3px; white-space:nowrap; }
  .cmd { position:relative; } .cmd pre { overflow-x:auto; margin:8px 0 2px; } .cmd pre code { overflow-wrap:normal; white-space:pre; }
  .btn-copy { position:absolute; right:10px; top:6px; }
  .flt { display:block; font-size:.8rem; font-weight:600; margin:6px 0; } .flt[hidden] { display:none; }
  .flt select { width:100%; margin-top:3px; padding:6px; border:1px solid var(--border); border-radius:6px; background:var(--bg); color:var(--text); }
  .flt-hidden { display:none; } .toc-link.here { background:var(--even); box-shadow:inset 3px 0 0 var(--link); }
"""
_DEX_PRINT = """
  @media print { .btn-copy { display:none !important; } .cmd, .verdict { break-inside:avoid; } .cmd pre code { white-space:pre-wrap; } mark.todo { border:1px solid #D97706; } }
"""
_DEX_JS = """
(function() {
  const $ = (s, r) => Array.from((r || document).querySelectorAll(s));
  // Copie ; une page ouverte depuis un disque n'a pas toujours accès au presse-papiers moderne.
  function copy(text) {
    if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text);
    const t = document.createElement('textarea');
    t.value = text; t.style.position = 'fixed'; t.style.opacity = '0';
    document.body.appendChild(t); t.select();
    const ok = document.execCommand('copy');
    t.remove();
    return ok ? Promise.resolve() : Promise.reject(new Error('copie refusée'));
  }
  $('.btn-copy').forEach(b => {
    b.hidden = false;
    b.addEventListener('click', () => {
      const say = s => { b.textContent = s; setTimeout(() => { b.textContent = 'Copier'; }, 1600); };
      copy(b.parentElement.querySelector('pre').textContent).then(() => say('Copié'), () => say('Échec'));
    });
  });

  // Filtres : une ligne sans valeur connue reste visible, pour ne rien cacher à l'astreinte.
  const open = /^(–|non précisé|<à renseigner>)?$/;
  const cells = [];
  $('main table').forEach(t => {
    const heads = $('thead th', t).map(h => h.textContent.trim());
    ['Environnement', 'Composant'].forEach(col => {
      const i = heads.indexOf(col);
      if (i >= 0) $('tbody tr', t).forEach(tr => cells.push({ tr: tr, col: col, value: tr.cells[i].textContent.trim() }));
    });
  });
  const selects = $('.flt select');
  selects.forEach(s => {
    const values = Array.from(new Set(cells.filter(c => c.col === s.dataset.col && !open.test(c.value)).map(c => c.value))).sort();
    if (values.length < 2) return;
    s.append(new Option('Tous', ''));
    values.forEach(v => s.append(new Option(v, v)));
    s.parentElement.hidden = false;
    s.addEventListener('change', () => {
      $('.flt-hidden').forEach(e => e.classList.remove('flt-hidden'));
      cells.forEach(c => {
        const want = selects.find(x => x.dataset.col === c.col).value;
        if (want && !open.test(c.value) && c.value !== want) c.tr.classList.add('flt-hidden');
      });
    });
  });

  // Rubrique en cours de lecture.
  if ('IntersectionObserver' in window) {
    const seen = new IntersectionObserver(list => list.forEach(e => {
      if (!e.isIntersecting) return;
      $('.toc-link').forEach(a => {
        const here = a.getAttribute('href') === '#' + e.target.id;
        a.classList.toggle('here', here);
        if (here) a.setAttribute('aria-current', 'true'); else a.removeAttribute('aria-current');
      });
    }), { rootMargin: '-10% 0px -80% 0px' });
    $('main section').forEach(s => seen.observe(s));
  }
})();
"""
