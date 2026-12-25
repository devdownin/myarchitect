"""Dossier d'une application faite de plusieurs dépôts : ce qu'elle fait, le rôle de chacun, ce qu'ils s'échangent.

Un dossier par dépôt décrit chaque pièce ; aucun ne dit ce que l'ensemble accomplit. Celui-ci se lit en premier.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
import json
from pathlib import Path
import re
from typing import Any

from myarchitec.common.application_story import Sources, load_story, outdated, story_sections
from myarchitec.common.code_notes import CodeNote, current_notes, load_notes
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.project import PLACES_FILENAME
from myarchitec.common.redaction import html_secret_error, redact_text
from myarchitec.common.workspace import IsolatedWorkspace, prepare_output_dir, resolve_source
from myarchitec.repo_mcp.application_map import INFRA_RE, KIND_FR, application_view, map_root, outages, repositories_of, source_label
from myarchitec.repo_mcp.coherence import COHERENCE_FILENAME, coherence_summary, load_target, measure_coherence
from myarchitec.repo_mcp.reading_plan import source_reader

APPLICATIONS_DIR = "applications"
TITLE = "Dossier d'application"


def _slug(name: str) -> str:
    return re.sub(r"[^\w.-]+", "-", name).strip("-.").lower() or "application"


def _names(items: Sequence[str]) -> str:
    items = list(dict.fromkeys(items))
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} et {items[-1]}"


def _role(part: dict[str, Any], links: Sequence[dict[str, Any]], notes: Sequence[CodeNote], sources: Sources) -> list[str]:
    """Une partie : ce qu'elle fait selon la lecture, puis sa place dans les échanges."""
    name = part["name"]
    read = next((n for n in notes if n.kind == "purpose" and n.subject.casefold() == name.casefold()), None)
    out = [f"### {name}", ""]
    if read:
        out += [f"{read.statement} {sources.mark(read.evidence)}", ""]
    calls = [x["target"] for x in links if x["source"] == name and x["kind"] != "database"]
    called = [x["source"] for x in links if x["target"] == name and x["kind"] != "database"]
    shares = [x["target"] if x["source"] == name else x["source"] for x in links if x["kind"] == "database" and name in (x["source"], x["target"])]
    said = [f"{verb} {_names(who)}" for verb, who in (("s'adresse à", calls), ("est sollicité par", called), ("partage sa base avec", shares)) if who]
    place = f"Ce composant {', '.join(said)}." if said else "Aucun échange avec les autres composants n'a été lu dans son code."
    built = f" Il repose sur {_names(part['stack'][:4])}" + (f" et conserve ses données dans {_names(part['datastores'])}." if part["datastores"] else ".") if part["stack"] else ""
    if idle := part.get("declared_datastores"):
        built += f" Il déclare {_names(idle)} parmi ses dépendances, mais aucun accès à une base n'a été lu dans son code ni dans sa configuration."
    return [*out, place + built, ""]


def _diagram(parts: Sequence[dict[str, Any]], links: Sequence[dict[str, Any]]) -> list[str]:
    ids = {p["name"]: f"P{i}" for i, p in enumerate(parts)}
    lines = [f'    {i}["{n}"]' for n, i in ids.items()]
    for a, b in dict.fromkeys((x["source"], x["target"]) for x in links):
        lines.append(f"    {ids[a]} --> {ids[b]}")
    return ["```mermaid", "flowchart LR", *lines, "```", ""]


def _exchanges(view: dict[str, Any], notes: Sequence[CodeNote], sources: Sources) -> list[str]:
    links = view["links"]
    if not links:
        return []
    out = ["Le schéma montre les échanges lus dans le code. Une flèche va de l'appelant vers l'appelé, ou du producteur vers le consommateur.", "",
           *_diagram(view["parts"], links)]
    calls = {frozenset((x["source"], x["target"])) for x in links if x["kind"] != "database"}
    for x in links:
        if x["kind"] == "database" and frozenset((x["source"], x["target"])) not in calls:
            out += [f"{x['source']} et {x['target']} ne s'appellent pas : leur lien passe par une base commune ({x['label']}).", ""]
    for a, b in dict.fromkeys((x["source"], x["target"]) for x in links):
        if read := next((n for n in notes if n.kind == "exchange" and n.subject.casefold() == f"{a} → {b}".casefold()), None):
            out += [f"### {a} vers {b}", "", f"{read.statement} {sources.mark(read.evidence)}", ""]
            # L'effet d'une panne d'appel ou de messagerie se lit dans le chapitre sur les arrêts.
            out += [f"**Si cela échoue.** {read.errors}", ""] if read.errors and frozenset((a, b)) not in calls else []
    return out


def _stops(view: dict[str, Any], notes: Sequence[CodeNote], sources: Sources) -> list[str]:
    """Ce que chaque arrêt fait aux autres : la lecture du LLM si elle existe, sinon ce que le code montre."""
    links = [*view["links"], *view["outside"]]
    effects = outages(view["parts"], links)
    hurt = [o for o in effects if o["failing"] or o["starved"]]
    if not hurt:
        return []

    def told(a: str, b: str) -> CodeNote | None:
        return next((n for n in notes if n.kind == "exchange" and n.errors and n.subject.casefold() == f"{a} → {b}".casefold()), None)

    out = ["Ces effets sont déduits des échanges lus dans le code ; aucune panne n'a été jouée.", ""]
    for o in hurt:
        name, said = o["part"], []
        failing = {x["name"]: x["fallback"] for x in o["failing"]}
        if failing:
            said.append(f"Son arrêt touche directement {_names(list(failing))}, qui {'appelle' if len(failing) == 1 else 'appellent'} ce composant.")
        for topic in dict.fromkeys(x["label"] for x in o["starved"]):
            who = [x["name"] for x in o["starved"] if x["label"] == topic]
            said.append(f"{_names(who)} ne {'reçoit' if len(who) == 1 else 'reçoivent'} plus ses messages ({topic}).")
        if o["indirect"]:
            said.append(f"Par ricochet, {_names(o['indirect'])} {'peut' if len(o['indirect']) == 1 else 'peuvent'} aussi être touché{'s' if len(o['indirect']) > 1 else ''}.")
        if o["waiting"]:
            said.append(f"Les messages qui lui sont destinés ({_names(o['waiting'])}) attendent son retour, dans la limite de rétention du broker.")
        shared = {x["target"] if x["source"] == name else x["source"] for x in links if x["kind"] == "database" and name in (x["source"], x["target"])}
        if apart := sorted(shared - set(failing) - {x["name"] for x in o["starved"]}):
            said.append(f"{_names(apart)}, qui {'partage' if len(apart) == 1 else 'partagent'} sa base sans l'appeler, {'continue' if len(apart) == 1 else 'continuent'} tant que la base répond.")
        if INFRA_RE.search(name):
            said.append("C'est un composant d'infrastructure : un service qui démarre et un service déjà lancé n'y réagissent pas de la même façon, un essai doit le vérifier.")
        out += [f"### {name}", "", " ".join(said), ""]
        if own := next((n for n in notes if n.kind == "component" and n.errors and n.subject.casefold() == name.casefold()), None):
            out += [f"{own.errors} {sources.mark(own.evidence)}", ""]
        silent = []
        for a in dict.fromkeys((*failing, *(x["name"] for x in o["starved"]))):
            if read := told(a, name) if a in failing else told(name, a):
                out += [f"**Pour {a}.** {read.errors} {sources.mark(read.evidence)}", ""]
            elif failing.get(a):
                out += [f"**Pour {a}.** Un repli ou un disjoncteur est écrit dans {_names([f'`{r}`' for r in failing[a]])}. Vérifier qu'il couvre bien cet appel.", ""]
            elif a in failing:
                silent.append(a)
        if silent and not INFRA_RE.search(name):
            out += [f"Aucun repli n'a été lu autour des appels de {_names(silent)} : ils échouent tant que {name} est arrêté.", ""]
    if quiet := [o["part"] for o in effects if o not in hurt]:
        out += [f"D'après les échanges lus, aucun autre composant n'est touché par ces arrêts : {_names(quiet)}.", ""]
    return out


MAX_COLUMNS = 5


def _gap(g: dict[str, Any]) -> str:
    against = {"declared": "la cible déclarée", "majority": "la version de la majorité"}.get(g["basis"])
    seen = f"{g['observed']} au lieu de {g['expected']}, {against}" if against else g["observed"]
    seen = seen[0].upper() + seen[1:]
    # Quand le constat nomme déjà les composants, les répéter dans le titre suffit.
    text = f"**{g['name']} : {_names(g['parts'])}** (gravité {g['severity']}). {seen}. {g['advice']}"
    if (waiver := g.get("accepted")) and waiver["expired"]:
        text += f" Cet écart était accepté ({waiver['reason'].rstrip('.')}), mais sa revue était attendue le {waiver['review']}."
    return text + (f" Lu dans {_names([f'`{e}`' for e in g['evidence'][:4]])}." if g["evidence"] else "")


def _coherence(view: dict[str, Any], result: dict[str, Any] | None) -> list[str]:
    """Ce qui est aligné et ce qui diverge entre les composants : la matrice, puis chaque écart avec sa preuve."""
    if not result or not result["measures"]:
        return []
    stack = [m for m in result["measures"] if m["axis"] == "stack"]
    diverging = {(g["subject"], n) for g in result["gaps"] for n in g["parts"]}
    accepted = {(g["subject"], n) for g in result["accepted"] for n in g["parts"]}
    basis = "la cible déclarée par l'équipe" if result["declared"] else "la version de la majorité, faute de cible déclarée"
    out = [f"Les versions sont comparées à {basis}. Un écart n'est pas forcément une erreur ; une version non lue n'est pas un écart.", ""]
    said = []
    for s in coherence_summary(result):
        if s["compared"]:
            said.append(f"{s['aligned']} version{'s' if s['aligned'] > 1 else ''} sur {s['compared']} {'suivent' if s['aligned'] > 1 else 'suit'} la référence" if s["axis"] == "stack"
                        else f"{s['aligned']} composant{'s' if s['aligned'] > 1 else ''} sur {s['compared']} {'gardent leurs données pour eux' if s['aligned'] > 1 else 'garde ses données pour lui'}")
    if said:
        out += [f"**{' ; '.join(said)}.**", ""]
    shown = sorted(stack, key=lambda m: (-(m["compared"] - (m["aligned"] if m["aligned"] is not None else 0 if m["lines"] > 1 else m["compared"])), -m["compared"], m["name"]))[:MAX_COLUMNS]
    data = next((m for m in result["measures"] if m["subject"] == "data"), None)

    def mark(subject: str, name: str) -> str:
        return " (écart)" if (subject, name) in diverging else " (accepté)" if (subject, name) in accepted else ""

    rows = []
    for name in (p["name"] for p in view["parts"]):
        cells = [", ".join(dict.fromkeys(v["version"] for v in m["versions"][name])) + mark(m["subject"], name) if name in m["versions"]
                 else "non lue" if name in m["unread"] else "–" for m in shown]
        if data:
            cells.append("–" if name not in data["parts"] else "partagées" + mark("data", name) if mark("data", name) else "à lui")
        rows.append(f"| {name} | {' | '.join(cells)} |")
    heads = ["Composant", *(m["name"] for m in shown), *(["Données"] if data else [])]
    reference = [m["reference"] or "aucune" for m in shown]
    out += [f"| {' | '.join(heads)} |", "|" + "---|" * len(heads), *([f"| **Référence** | {' | '.join([*reference, *(['un propriétaire'] if data else [])])} |"] if shown else []), *rows, ""]
    if rest := [m["name"] for m in stack if m not in shown]:
        out += [f"Aussi comparés, dans `application.json` : {_names(rest)}.", ""]
    for m in stack:
        if m["reference"] is None and m["lines"] > 1:
            seen = _names([f"{', '.join(dict.fromkeys(v['version'] for v in found))} pour {n}" for n, found in m["versions"].items()])
            out += [f"**{m['name']} : pas de version commune.** {seen}. Aucune ne domine : la choisir dans `{COHERENCE_FILENAME}`.", ""]
        elif m["reference_support"] == "past":
            out += [f"**{m['name']} {m['reference']} n'est plus maintenue**, alors que c'est la référence : l'alignement ne suffit pas.", ""]
    if result["gaps"]:
        out += ["### Les écarts à examiner", ""]
        out += [x for g in result["gaps"] for x in (_gap(g), "")]
    else:
        out += ["Aucun écart n'a été trouvé sur ce qui a pu être comparé.", ""]
    if result["accepted"]:
        out += ["### Les écarts acceptés", ""]
        for g in result["accepted"]:
            review = f" À revoir le {g['accepted']['review']}." if g["accepted"]["review"] else ""
            out += [f"**{g['name']} : {_names(g['parts'])}.** {g['observed'][0].upper()}{g['observed'][1:]}. Motif : {g['accepted']['reason'].rstrip('.')}.{review}", ""]
    return [*out, "Les contrats d'échange, les pratiques transverses, la structure du code et les décisions ne sont pas encore comparés.", ""]


def _doubts(view: dict[str, Any], notes: Sequence[CodeNote], story_missing: Sequence[str] | None) -> list[str]:
    """Ce que le dossier ne sait pas : le lecteur doit savoir où s'arrête la preuve."""
    links, out = view["links"], []
    if lost := [f"{x['source']} vers {x['target']}" for x in links if not x["receives"] and not x.get("relay")]:
        out.append(f"L'appel est visible chez l'appelant, mais la route appelée n'a pas été retrouvée chez l'appelé : {_names(lost)}.")
    linked = {n for x in links for n in (x["source"], x["target"])}
    if alone := [p["name"] for p in view["parts"] if p["name"] not in linked and not INFRA_RE.search(p["name"])]:
        out.append(f"Aucun échange n'a été trouvé pour {_names(alone)}. Le lien peut passer par une configuration absente des dépôts.")
    if not view["group"].get("declared", True):
        out.append("Le regroupement des dépôts est déduit de leurs échanges. Le corriger dans `myarchitec.applications.yml` s'il est inexact.")
    told = {n.subject.casefold() for n in notes if n.kind in ("purpose", "exchange")}
    if unread := [p["name"] for p in view["parts"] if p["name"].casefold() not in told and not INFRA_RE.search(p["name"])]:
        out.append(f"Le rôle de {_names(unread)} n'a pas encore été lu dans le code par un LLM (`get_reading_plan`).")
    if story_missing is None:
        out.append("Le récit de l'application n'est pas écrit : `get_story_brief`, puis `record_application_story`.")
    elif story_missing:
        out.append(f"Chapitres du récit non écrits : {', '.join(story_missing)}.")
    return [x for line in out for x in (line, "")]


def _reference(view: dict[str, Any]) -> list[str]:
    def cell(refs: Sequence[str]) -> str:
        return ", ".join(f"`{r}`" for r in refs) or "non trouvé"

    rows = [f"| {x['source']} | {x['target']} | {KIND_FR[x['kind']]} | {x['label'].replace('|', '/')} | {cell(x['sends'])} | {cell(x['receives']) if x['receives'] or not x.get('relay') else 'toutes les routes'} |"
            for x in [*view["links"], *view["outside"]]]
    return ["| De | Vers | Nature | Contenu | Code émetteur | Code récepteur |", "|---|---|---|---|---|---|", *rows, ""] if rows else []


def render_application_markdown(name: str, view: dict[str, Any], notes: Sequence[CodeNote], story: Any, stale: set[str],
                                coherence: dict[str, Any] | None = None) -> str:
    sources = Sources(stale)
    chapters = story_sections(story, stale=stale, shared=sources)
    roles = [line for p in view["parts"] for line in _role(p, view["links"], notes, sources)]
    outside = [f"{x['source']} échange avec {x['target']}, qui n'appartient pas à cette application ({x['label']})." for x in view["outside"]]
    several = len({p["repository"] for p in view["parts"]}) > 1
    sections = [*chapters, ("Le rôle de chaque dépôt" if several else "Le rôle de chaque composant", roles),
                ("Comment ils travaillent ensemble", _exchanges(view, notes, sources)),
                ("Si un dépôt s'arrête" if several else "Si un composant s'arrête", _stops(view, notes, sources)),
                ("Ce qui tient ensemble, ce qui diverge", _coherence(view, coherence)), ("Liens avec l'extérieur", [x for o in outside for x in (o, "")]),
                ("Ce qui reste à vérifier", _doubts(view, notes, story.missing() if story else None)), ("Référence : tous les échanges", _reference(view)),
                ("Sources", sources.table())]
    lines = [f"# {TITLE} : {name}", "", f"_Généré le {date.today().isoformat()}. Les échanges viennent d'une lecture statique du code._", ""]
    for n, (title, body) in enumerate((s for s in sections if s[1]), 1):
        lines += [f"## {n}. {title}", "", *body]
    return redact_text("\n".join(lines).rstrip() + "\n", code_context=True).text


def _write(folder: Path, name: str, view: dict[str, Any], markdown: str, coherence: dict[str, Any]) -> dict[str, str]:
    from myarchitec.daa.docx import write_blocks_docx
    from myarchitec.dex.html import blocks_html, blocks_page

    folder.mkdir(parents=True, exist_ok=True)
    files = {k: folder / f"application.{k}" for k in ("md", "json", "docx", "html")}
    files["md"].write_text(markdown, encoding="utf-8")
    files["json"].write_text(redact_text(json.dumps({"name": name, **view, "outages": outages(view["parts"], [*view["links"], *view["outside"]]), "coherence": coherence}, indent=2, ensure_ascii=False), code_context=True).text, encoding="utf-8")
    size = f"{len(view['parts'])} composants, {len({(x['source'], x['target']) for x in view['links']})} relations"
    word = write_blocks_docx(markdown, files["docx"], title=TITLE, header=TITLE, project=name, label="d'application",
                             meta=[["Application", name], ["Date", date.today().isoformat()], ["Taille", size], ["Dépôts", ", ".join(view["group"]["repositories"])]])
    body, toc = blocks_html(markdown)
    page = blocks_page(TITLE, name, f"{size} · Généré le {date.today().isoformat()}", body, toc, files='<a class="btn-hdr" href="application.docx">Word</a>')
    if leak := html_secret_error(page, "application.html"):
        raise AuditError(ErrorCode.SECRET_EXPOSURE_BLOCKED, leak)
    files["html"].write_text(page, encoding="utf-8")
    return {**{k: str(v) for k, v in files.items()}, "docx": word["path"]}


def write_places(out: Path, amap: dict[str, Any]) -> None:
    """Dit à chaque projet du portefeuille dans quelle application il vit et avec qui il parle."""
    places = {}
    for g in amap["applications"]:
        view = application_view(amap, g["name"])
        story = load_story(out, g["name"])
        for repo in g["repositories"]:
            mine = [p["name"] for p in view["parts"] if p["repository"] == repo]
            journeys = [j.title for j in story.parcours if any(s.source in mine or s.target in mine for s in j.steps)] if story else []
            places[repo] = {"application": g["name"], "part": mine, "links": [x for x in view["links"] if x["source"] in mine or x["target"] in mine],
                            "journeys": journeys, "dossier": f"{APPLICATIONS_DIR}/{_slug(g['name'])}/application.html"}
    path = out / PLACES_FILENAME
    if places:
        path.write_text(redact_text(json.dumps(places, indent=2, ensure_ascii=False), code_context=True).text, encoding="utf-8")
    else:
        path.unlink(missing_ok=True)


def generate_application_dossiers(source_path: str | Path, output_dir: str | Path, *, ref: str | None = None,
                                  extra_excludes: Sequence[str] = ()) -> dict[str, Any]:
    """Un dossier par application trouvée dans la source : ``applications/<nom>/application.{md,json,docx,html}``."""
    local = Path(str(source_path)).expanduser()
    out = prepare_output_dir(Path(output_dir), local if local.is_dir() else None, create_evidence=False, create_work=False)
    done = []
    with IsolatedWorkspace(resolve_source(source_path, ref=ref)) as root:
        read = source_reader(Path(root))
        amap = map_root(Path(root), label=source_label(source_path), folders=[out], extra_excludes=extra_excludes,
                        repositories=None if ref else repositories_of(source_path))
        notes = current_notes(load_notes(out), read)[0]
        write_places(out, amap)
        views = [(g["name"], g["name"], application_view(amap, g["name"])) for g in amap["applications"] if len(g["parts"]) > 1]
        if not views and len(amap["parts"]) > 1 and len({p["repository"] for p in amap["parts"]}) == 1:
            # Un seul dépôt à plusieurs services : le même besoin d'une vue d'ensemble.
            name = source_label(source_path)
            views = [(name, "", {"group": {"name": name, "repositories": [name]}, "parts": amap["parts"], "links": amap["links"], "outside": []})]
        target = load_target([Path(root), out], [p["repository"] for p in amap["parts"]]) if views else None
        for name, key, view in views:
            story = load_story(out, key)
            coherence = measure_coherence(Path(root), view["parts"], view["links"], target, extra_excludes=extra_excludes)
            markdown = render_application_markdown(name, view, notes, story, outdated(story, read) if story else set(), coherence)
            folder = out / APPLICATIONS_DIR / _slug(name)
            done.append({"name": name, "repositories": view["group"]["repositories"], "links": len(view["links"]), "story": bool(story), "coherence": coherence_summary(coherence),
                         "files": _write(folder, name, view, markdown, coherence)})
    alone = [p["repository"] for p in amap["parts"] if not any(p["repository"] in g["repositories"] for g in amap["applications"])] if amap["applications"] else []
    result: dict[str, Any] = {"applications": done, "standalone_repositories": sorted(set(alone))}
    if not done:
        result["message"] = "Aucun ensemble de composants reliés n'a été trouvé. Si ces dépôts forment une application, le déclarer dans `myarchitec.applications.yml`."
    elif not all(a["story"] for a in done):
        result["next_step"] = "Le récit manque : `get_story_brief`, puis `record_application_story`, puis relancer cet outil."
    return result


__all__ = ["APPLICATIONS_DIR", "generate_application_dossiers", "render_application_markdown", "write_places"]
