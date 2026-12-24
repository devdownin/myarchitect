"""Style commun des pages transverses (Kafka, système, portefeuille, flux d'un dépôt) : charte, mode sombre, impression."""

from __future__ import annotations

from myarchitec.common.visual_theme import ROLES, SECONDARY, SLATE, css_color, dark_figures_css, font_face_css

# Type de nœud d'une carte Kafka -> rôle de la charte.
NODE_ROLES = {"app": "app", "topic": "topic", "group": "component"}

HTML_STYLE = font_face_css() + dark_figures_css() + """
:root{--primary:#1B365D;--bg:#FFFFFF;--card:#F8FAFC;--field:#FFFFFF;--border:#CBD5E1;--text:#0F172A;--muted:#475569;--bad:#991B1B;--warn:#92400E}
body.dark-mode{--primary:#A9C5EE;--bg:#0F172A;--card:#1B2B44;--field:#16243A;--border:#3A4B66;--text:#E9EEF6;--muted:#A5B2C8;--bad:#FBD5DA;--warn:#FDE68A}
*{box-sizing:border-box}
body{font-family:Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:2rem auto;max-width:1400px;color:var(--text);background:var(--bg);padding:0 1rem;line-height:1.45}
h1{font-size:1.6rem;margin:0 0 .3rem;color:var(--primary)}h2{font-size:1.2rem;margin-top:2rem;border-bottom:2px solid var(--border);padding-bottom:.3rem;color:var(--primary)}
a{color:var(--primary)}code{overflow-wrap:anywhere}
button,select,input{font:inherit;color:var(--text)}button:focus-visible,select:focus-visible,input:focus-visible{outline:2px solid #2F6DB5;outline-offset:2px}
#btnDark{float:right;margin-left:1rem;padding:.35rem .7rem;border:1px solid var(--border);border-radius:6px;background:var(--field);font-size:.84rem;cursor:pointer}
.note{background:var(--card);border-left:4px solid #2F6DB5;padding:.6rem 1rem;margin:1rem 0}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(8.5rem,1fr));gap:.8rem}.kpi{background:var(--card);border:1px solid var(--border);border-radius:8px;padding:.6rem 1rem;overflow-wrap:anywhere}
.kpi b{display:block;font-size:1.5rem;color:var(--primary);font-variant-numeric:tabular-nums}
.badge{display:inline-block;padding:.1rem .45rem;border-radius:999px;font-size:.75rem;font-weight:600;margin-left:.35rem;background:var(--card);border:1px solid var(--border);color:var(--muted)}
.badge-dlt_dlq{border-color:#C2263B;color:var(--bad)}.badge-retry{border-color:#F2A600;color:var(--warn)}
table{border-collapse:collapse;width:100%;font-size:.88rem;margin:.6rem 0}th,td{border:1px solid var(--border);padding:.35rem .5rem;text-align:left;vertical-align:top}
th{background:var(--card);position:sticky;top:0}tr:nth-child(even) td{background:var(--card)}
.sev-élevée{color:var(--bad);font-weight:600}.sev-moyenne{color:var(--warn);font-weight:600}.sev-info{color:var(--muted)}
input.filter{margin:.5rem 0;padding:.4rem .6rem;width:22rem;max-width:100%;border:1px solid var(--border);border-radius:6px;background:var(--field)}
.figure{overflow-x:auto;margin:1rem 0;border:1px solid var(--border);border-radius:8px;padding:.8rem;background:""" + css_color("#FFFFFF") + """}
@media(max-width:760px){body{margin:1rem auto}table{display:block;overflow-x:auto}th{position:static}td{min-width:9rem}}
@media print{body.dark-mode{--primary:#1B365D;--bg:#FFFFFF;--card:#F8FAFC;--field:#FFFFFF;--border:#CBD5E1;--text:#0F172A;--muted:#475569;--bad:#991B1B;--warn:#92400E}
#btnDark,.toolbar,input.filter{display:none}tr{break-inside:avoid}}
"""

DARK_BUTTON = '<button type="button" id="btnDark" aria-pressed="false">Mode sombre</button>'

# Même clé que les autres portails : le choix du lecteur le suit d'une page à l'autre.
DARK_JS = """(function(){var b=document.getElementById('btnDark');
function set(on){document.body.classList.toggle('dark-mode',on);b.textContent=on?'Mode clair':'Mode sombre';b.setAttribute('aria-pressed',String(on));}
b.addEventListener('click',function(){var on=!document.body.classList.contains('dark-mode');set(on);
try{localStorage.setItem('myarchitec-dark-mode',on?'1':'0');}catch(e){}});
try{if(localStorage.getItem('myarchitec-dark-mode')==='1')set(true);}catch(e){}})();"""


def map_style() -> str:
    """Couleurs et disposition de la carte interactive : celles de ``ROLES``, comme dans les figures Word."""
    nodes = ""
    for kind, role in NODE_ROLES.items():
        fill, edge, ink = map(css_color, ROLES[role])
        nodes += f".k-{kind} rect,.key .k-{kind}{{fill:{fill};stroke:{edge};background:{fill};border-color:{edge}}}.k-{kind} text{{fill:{ink}}}"
    return nodes + f"""
.toolbar{{display:flex;flex-wrap:wrap;align-items:center;gap:1rem;background:var(--card);border:1px solid var(--border);border-radius:8px;padding:.7rem 1rem;margin:1rem 0}}
.toolbar select,.toolbar button{{padding:.35rem .6rem;border:1px solid var(--border);border-radius:6px;background:var(--field);cursor:pointer}}.toolbar label{{max-width:100%}}.toolbar select{{max-width:min(26rem,100%)}}
.graph-wrap{{display:grid;grid-template-columns:minmax(0,1fr) 290px;gap:1rem;margin:1rem 0 .5rem}}@media(max-width:960px){{.graph-wrap{{grid-template-columns:minmax(0,1fr)}}}}
.svg-stage{{border:1px solid var(--border);border-radius:8px;background:{css_color("#FFFFFF")};overflow:auto;min-height:280px;max-height:640px}}
.svg-stage svg{{display:block}}.svg-stage .col{{fill:{css_color(SLATE)};font-size:12px;font-weight:600}}
.svg-stage path{{fill:none;stroke:{css_color(SECONDARY)};stroke-width:1.3}}.svg-stage marker path{{fill:{css_color(SECONDARY)};stroke:none}}
.svg-stage .observed{{stroke-width:2.8}}.svg-stage .configures{{stroke-dasharray:4 3}}
.svg-stage .node{{cursor:pointer;outline:none}}.svg-stage .node:focus-visible rect{{stroke:#F2A600;stroke-width:3}}
.svg-stage .name{{font-size:12px;font-weight:600}}.svg-stage .sub{{font-size:11px}}
svg.pick .node,svg.pick .edge{{opacity:.15}}svg.pick .on{{opacity:1}}
.key{{display:flex;flex-wrap:wrap;gap:.3rem 1.2rem;font-size:.84rem;color:var(--muted);margin:0 0 .4rem}}.key span{{display:inline-flex;align-items:center;gap:.4rem}}
.key i{{width:13px;height:13px;border:1px solid;border-radius:3px}}.key u{{width:22px;border-top:1.5px solid {css_color(SECONDARY)}}}.key u.observed{{border-top-width:3px}}.key u.configures{{border-top-style:dashed}}
.inspector,.trace-box{{border:1px solid var(--border);border-radius:8px;background:var(--card);padding:.8rem 1rem;font-size:.86rem;overflow-wrap:anywhere}}.inspector h3{{margin:.1rem 0 .5rem;font-size:1rem}}
.trace-box{{margin:.8rem 0;display:none}}
.trace-path{{font-family:ui-monospace,Consolas,monospace;font-size:.84rem;background:var(--field);border:1px solid var(--border);border-radius:6px;padding:.4rem .6rem;margin:.35rem 0}}
#t-client_settings td{{white-space:pre-line;overflow-wrap:anywhere}}#t-client_settings td:nth-child(3),#t-client_settings td:nth-child(4){{font-family:ui-monospace,Consolas,monospace;font-size:.8rem}}
"""


__all__ = ["DARK_BUTTON", "DARK_JS", "HTML_STYLE", "NODE_ROLES", "map_style"]
