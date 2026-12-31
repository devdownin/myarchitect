"""La synthèse d'une page en HTML, pensée pour un téléphone, et la liste de ce que l'analyse n'a pas examiné."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import html
from pathlib import Path
import re
from typing import Any

from myarchitec.common.redaction import redact_text
from myarchitec.common.visual_theme import font_face_css

from .portal_theme import portal_links

_CSS = font_face_css() + """
:root{--navy:#1B365D;--bg:#F3F6FA;--card:#FFFFFF;--border:#CBD5E1;--text:#0F172A;--muted:#475569;--fix:#E8F6F2;--fix-ink:#0B3B34;--bad:#991B1B;--bad-bg:#FBE4E7;--warn:#5B3A00;--warn-bg:#FDEFD3;--ai:#1B365D;--ai-bg:#EAF1FB}
@media(prefers-color-scheme:dark){:root{--navy:#A9C5EE;--bg:#0F172A;--card:#1B2B44;--border:#3A4B66;--text:#E9EEF6;--muted:#A5B2C8;--fix:#12352F;--fix-ink:#CDEFE6;--bad:#FBD5DA;--bad-bg:#5A1A26;--warn:#FDE68A;--warn-bg:#4A3508;--ai:#CFE0F8;--ai-bg:#22395C}}
*{box-sizing:border-box}
body{font-family:Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif;font-size:1rem;line-height:1.5;margin:0 auto;max-width:44rem;padding:1.1rem 1rem 2rem;color:var(--text);background:var(--bg);overflow-wrap:anywhere}
h1{font-size:1.45rem;line-height:1.25;margin:0;color:var(--navy)}h2{font-size:1.1rem;margin:1.6rem 0 .6rem;color:var(--navy)}h3{font-size:1rem;line-height:1.35;margin:.4rem 0 .3rem}
p{margin:.35rem 0}a{color:var(--navy)}ul,ol{margin:.3rem 0;padding-left:1.3rem}li{margin:.35rem 0}
.meta{color:var(--muted);font-size:.88rem}code{font-family:ui-monospace,Consolas,monospace;font-size:.86em}
.problems{list-style:none;padding:0;display:grid;gap:.8rem}.problems li{margin:0;background:var(--card);border:1px solid var(--border);border-radius:10px;padding:.8rem .9rem;break-inside:avoid}
.tag{display:inline-block;border-radius:999px;padding:.05rem .6rem;font-size:.8rem;font-weight:600;margin-right:.4rem;background:var(--ai-bg);color:var(--ai)}
.tag.critical,.tag.high{background:var(--bad-bg);color:var(--bad)}.tag.medium{background:var(--warn-bg);color:var(--warn)}
.source{color:var(--muted);font-size:.84rem}.proof{font-size:.9rem}.proof span{display:block;color:var(--muted);font-size:.78rem}
.fix{background:var(--fix);color:var(--fix-ink);border-radius:8px;padding:.5rem .7rem;margin-top:.5rem}.fix a{color:inherit}
nav{display:flex;flex-wrap:wrap;gap:.5rem}nav a{background:var(--card);border:1px solid var(--border);border-radius:8px;padding:.55rem .8rem;text-decoration:none;font-weight:600;font-size:.92rem}
@media print{body{max-width:none;background:#fff}nav{display:none}}
"""


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n < 2 else many}"


def _mission(folder: Path, examined: bool) -> list[str]:
    """Ce que la mission IA a laissé de côté. Sans mission ni lecture, le dire en premier : c'est la plus grande zone d'ombre."""
    from myarchitec.mission import MISSION_FILENAME, PHASES, load_mission, spending

    state = load_mission(folder) if (folder / MISSION_FILENAME).is_file() else None
    if state is None:
        return [] if examined else ["**Le code n'a pas été lu par une IA.** Les problèmes viennent de règles automatiques, qui ne voient pas une erreur de logique métier. "
                                    "Pour la demander : `myarchitec analyze --ai`."]
    held, spent = state.get("held") or {}, spending(state)
    names = {"reading": ("sujet de lecture", "sujets de lecture"), "audit": ("constat ou exigence d'audit", "constats ou exigences d'audit"),
             "options": ("étape de choix d'architecture", "étapes de choix d'architecture"), "fixes": ("correctif à proposer", "correctifs à proposer")}
    left = ", ".join(_plural(n, *names[k]) for k, n in held.items() if n)
    cost = f"{spent['known_cost_usd']:.2f} $ sur {spent['limit_usd']:.2f} $".replace(".", ",") if spent["cost_usd"] is not None else ""
    unfinished = state["status"] != "done" and (state.get("current") or {}).get("phase") != "documents"
    out = []
    if unfinished:
        out.append("**La mission IA n'est pas terminée.**" + (f" Restent au moins : {left}." if left else ""))
    elif left or state.get("stopped") == "budget":
        out.append("**Le budget de la mission IA n'a pas suffi**" + (f" ({cost})" if cost else "") + (f". Non traités : {left}." if left else ".")
                   + " Un budget plus élevé (`--ai-budget`) reprend là où elle s'est arrêtée.")
    aside: dict[str, int] = {}
    for key, item in state["items"].items():
        if item.get("aside"):
            aside[key.partition(":")[0]] = aside.get(key.partition(":")[0], 0) + 1
    if aside:
        out.append("Mis de côté par la mission IA : " + ", ".join(f"{PHASES.get(k, k).lower()} ({n})" for k, n in aside.items()) + ". Raisons dans `mission.md`.")
    return out


def unexamined(folder: Path | None, audit: dict[str, Any], daa: dict[str, Any], *, examined: bool, unchallenged: int = 0, stale: int = 0) -> list[str]:
    """Ce que l'analyse n'a pas regardé, du plus important au moins important."""
    out = _mission(folder, examined) if folder else []
    if unchallenged:
        out.append(f"{_plural(unchallenged, 'risque trouvé', 'risques trouvés')} par l'IA sans contre-vérification.")
    if stale:
        out.append(f"{_plural(stale, 'lecture de l’IA écartée', 'lectures de l’IA écartées')}, car le code cité a changé depuis.")
    if audit:
        matrix = [e for e in audit.get("compliance_matrix") or [] if e["status"] != "not_applicable"]
        blind = [e for e in matrix if e["status"] == "not_verifiable"]
        if blind:
            blocking = sum(e.get("gate") == "blocking_cat" for e in blind)
            out.append(f"**{_plural(len(blind), 'exigence', 'exigences')} d'audit sur {len(matrix)} sans preuve** dans le dépôt" + (f", dont {_plural(blocking, 'bloquante', 'bloquantes')}." if blocking else "."))
        meta = audit.get("metadata") or {}
        limits = [x for x in meta.get("limitations") or [] if not x.startswith("Contrôles dynamiques/externes")]
        if not meta.get("tools_executed"):
            out.append("**Aucun scanner externe lancé** (failles connues, secrets dans l'historique) : ajouter `--allow-exec`.")
        out += [redact_text(re.sub(r"\s+", " ", x)).text for x in limits[:3]]
        if len(limits) > 3:
            out.append(f"{_plural(len(limits) - 3, 'autre limite', 'autres limites')}, dans le rapport d'audit.")
    elif daa:
        out.append("**Aucun audit dans ce dossier** : sécurité, exploitation et dépendances n'ont pas été contrôlées.")
    if n := len(daa.get("tables_unread") or []):
        out.append(f"{_plural(n, 'table repérée mais non lue', 'tables repérées mais non lues')}, dans le document d'architecture applicative.")
    return out


def _inline(text: str, url: Callable[[str], str | None]) -> str:
    """Le peu de Markdown que la synthèse emploie : gras et code, avec un lien quand la preuve en a un."""
    out = []
    for part in re.split(r"(`[^`\n]+`|\*\*[^*\n]+\*\*)", text):
        if part.startswith("`") and len(part) > 2:
            code, link = f"<code>{html.escape(part[1:-1])}</code>", url(part[1:-1])
            out.append(f'<a href="{html.escape(link, quote=True)}">{code}</a>' if link else code)
        elif part.startswith("**") and len(part) > 4:
            out.append(f"<strong>{html.escape(part[2:-2])}</strong>")
        else:
            out.append(html.escape(part))
    return "".join(out)


def _proof(evidence: str, url: Callable[[str], str | None]) -> str:
    """Le nom du fichier d'abord : sur un téléphone, un chemin Java entier remplit trois lignes avant de le dire."""
    ref = evidence.strip("`")
    folder, _, name = ref.rpartition("/")
    link = url(ref)
    shown = f"<code>{html.escape(name)}</code>"
    return (f'<a href="{html.escape(link, quote=True)}">{shown}</a>' if link else shown) + (f"<span>{html.escape(folder)}/</span>" if folder else "")


def render_synthesis_html(data: dict[str, Any], url: Callable[[str], str | None], page: Path) -> str:
    def say(text: str) -> str:
        return _inline(text, url)

    cards = "".join(
        f'<li><span class="tag {html.escape(p["severity"])}">{html.escape(p["severity_label"])}</span><span class="source">{html.escape(p["source"])}</span>'
        f'<h3>{n}. {say(p["title"])}</h3>' + (f'<p>{say(p["why"])}</p>' if p["why"] else "")
        + f'<div class="proof">Preuve : {_proof(p["evidence"], url)}</div><div class="fix"><strong>Correctif proposé.</strong> {say(p["action"])}'
        + (f' <a href="{html.escape(p["patch"], quote=True)}">Voir le patch</a>' if p["patch"] else "") + "</div></li>"
        for n, p in enumerate(data["problems"], 1))

    def block(title: str, rows: Sequence[str], tag: str = "ul") -> str:
        return f"<h2>{html.escape(title)}</h2><{tag}>{''.join(f'<li>{say(r)}</li>' for r in rows)}</{tag}>" if rows else ""

    links = "".join(f'<a href="{html.escape(rel, quote=True)}">{html.escape(label)}</a>' for label, rel in portal_links(page))
    return "\n".join([
        '<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light dark">',
        f"<title>Synthèse : {html.escape(data['project'])}</title><style>{_CSS}</style></head><body>",
        f"<h1>{html.escape(data['project'])}</h1><p class=\"meta\">Synthèse, {html.escape(data['subtitle'])}</p>",
        *(f"<p>{say(x)}</p>" for x in (data["news"], *data["verdict"]) if x),
        f"<h2>{html.escape(data['problems_title'])}</h2>" + (f'<ol class="problems">{cards}</ol>' if cards else f"<p>{say(data['no_problem'])}</p>"),
        block("Ce qui n'a pas été examiné", data["unexamined"]),
        block("Décisions attendues", data["decisions"], "ol"),
        *(["<h2>L'application</h2>", *(f"<p>{say(x)}</p>" for x in data["application"])] if data["application"] else []),
        f"<h2>Documents complets</h2><nav>{links}</nav>" if links else "",
        "</body></html>"])


__all__ = ["render_synthesis_html", "unexamined"]
