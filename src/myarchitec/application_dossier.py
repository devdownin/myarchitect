"""Dossier d'une application faite de plusieurs dépôts : ce qu'elle fait, le rôle de chacun, ce qu'ils s'échangent.

Un dossier par dépôt décrit chaque pièce ; aucun ne dit ce que l'ensemble accomplit. Celui-ci se lit en premier.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import date
import json
from pathlib import Path
import re
from typing import Any

from myarchitec.common.application_story import Sources, load_story, outdated, story_sections
from myarchitec.common.code_notes import CodeNote, current_notes, load_notes, without_dismissed
from myarchitec.common.domain_filter import DOMAIN_SYNONYMS_FILENAME, load_domain_synonyms
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.project import PLACES_FILENAME
from myarchitec.common.redaction import html_secret_error, redact_text
from myarchitec.common.workspace import IsolatedWorkspace, prepare_output_dir, resolve_source
from myarchitec.repo_mcp.application_map import INFRA_RE, KIND_FR, MESSAGES, application_view, map_root, outages, repositories_of, source_label
from myarchitec.repo_mcp.coherence import COHERENCE_FILENAME, coherence_summary, load_target, measure_coherence
from myarchitec.repo_mcp.concept_alignment import align_polyglot_concepts
from myarchitec.repo_mcp.contracts import compare_contracts
from myarchitec.repo_mcp.reading_plan import source_reader

APPLICATIONS_DIR = "applications"
TITLE = "Dossier d'application"


def _slug(name: str) -> str:
    return re.sub(r"[^\w.-]+", "-", name).strip("-.").lower() or "application"


def _names(items: Sequence[str]) -> str:
    items = list(dict.fromkeys(items))
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} et {items[-1]}"


def _of(name: str) -> str:
    return f"d'{name}" if name[:1].casefold() in "aeiouéè" else f"de {name}"


def _nature(link: dict[str, Any]) -> str:
    return "vérification de jetons" if link.get("auth") else KIND_FR[link["kind"]]


def _peers(name: str, links: Sequence[dict[str, Any]]) -> dict[str, list[str]]:
    """Les autres composants, par façon d'être relié à celui-ci."""
    direct = [x for x in links if x["kind"] != "database" and not x.get("auth")]
    return {
        "calls": [x["target"] for x in direct if x["source"] == name], "called": [x["source"] for x in direct if x["target"] == name],
        "trusts": [x["target"] for x in links if x.get("auth") and x["source"] == name], "trusted": [x["source"] for x in links if x.get("auth") and x["target"] == name],
        "shares": [x["target"] if x["source"] == name else x["source"] for x in links if x["kind"] == "database" and name in (x["source"], x["target"])],
    }


def _roles(view: dict[str, Any], notes: Sequence[CodeNote], sources: Sources, holders: Sequence[str] = ()) -> list[str]:
    """Une partie lue par le LLM a son paragraphe ; les autres tiennent dans un tableau, plus rapide à parcourir qu'une phrase répétée."""
    links = view["links"]
    out: list[str] = []
    rows: list[str] = []
    for part in view["parts"]:
        name = part["name"]
        if read := next((n for n in notes if n.kind == "purpose" and n.subject.casefold() == name.casefold()), None):
            out += _role(part, read, links, sources)
            continue
        peers = _peers(name, links)
        shares = [f"base partagée avec {_names(peers['shares'])}"] if peers["shares"] else []
        cells = [", ".join(dict.fromkeys(v)) or "–" for v in ([*peers["calls"], *(f"{n} (jetons)" for n in peers["trusts"])], [*peers["called"], *(f"{n} (jetons)" for n in peers["trusted"])],
                                                              part["stack"][:4], [*(part["datastores"] or (["base lue, moteur non reconnu"] if name in holders else [])), *shares])]
        rows.append(f"| {name} | {' | '.join(cells)} |")
    if rows:
        out += [*(["### Les autres composants", ""] if out else []), "| Composant | S'adresse à | Sollicité par | Repose sur | Données |", "|---|---|---|---|---|", *rows, ""]
    for part in view["parts"]:
        if idle := part.get("declared_datastores"):
            out += [f"{part['name']} déclare {_names(idle)} parmi ses dépendances, mais aucun accès à une base n'a été lu dans son code ni dans sa configuration.", ""]
    return out


def _role(part: dict[str, Any], read: CodeNote, links: Sequence[dict[str, Any]], sources: Sources) -> list[str]:
    """Une partie : ce qu'elle fait selon la lecture, puis sa place dans les échanges."""
    peers = _peers(part["name"], links)
    said = [f"{verb} {_names(who)}" for verb, who in (("s'adresse à", peers["calls"]), ("est sollicité par", peers["called"]), ("fait vérifier ses jetons par", peers["trusts"]),
                                                      ("vérifie les jetons de", peers["trusted"]), ("partage sa base avec", peers["shares"])) if who]
    place = f"Ce composant {', '.join(said[:-1])}{', et ' if len(said) > 1 else ''}{said[-1]}." if said else "Aucun échange avec les autres composants n'a été lu dans son code."
    built = f" Il repose sur {_names(part['stack'][:4])}" + (f" et conserve ses données dans {_names(part['datastores'])}." if part["datastores"] else ".") if part["stack"] else ""
    return [f"### {part['name']}", "", f"{read.statement} {sources.mark(read.evidence)}", "", place + built, ""]


def _brief(view: dict[str, Any], coherence: dict[str, Any] | None) -> list[str]:
    """L'essentiel en quelques phrases, tant que le récit n'est pas écrit : taille, entrée, point sensible, écarts."""
    parts, links = view["parts"], view["links"]
    if not links:
        return []
    repos = len({p["repository"] for p in parts})
    natures = Counter(nature for _a, _b, nature in {(x["source"], x["target"], _nature(x)) for x in links})
    total = sum(natures.values())
    plural = {"base partagée": "bases partagées", "vérification de jetons": "vérifications de jetons"}
    plural |= {n: re.sub(r"^(appel|message)", r"\1s", n) for n in natures if n not in plural}
    counted = [f"{n} {nature if n == 1 else plural[nature]}" for nature, n in natures.most_common()]
    out = [f"L'application réunit {len(parts)} composants" + (f" répartis dans {repos} dépôts" if repos > 1 else "")
           + f". {'Un lien a été lu' if total == 1 else f'{total} liens ont été lus'} entre eux : {_names(counted) if len(counted) > 1 else counted[0].partition(' ')[2]}.", ""]
    peers = {p["name"]: _peers(p["name"], links) for p in parts}
    doors = [n for n, x in peers.items() if len(set(x["calls"])) > 1 and not x["called"]]
    if len(doors) == 1:
        out += [f"**Entrée probable.** {doors[0]} s'adresse à {len(set(peers[doors[0]]['calls']))} composants et aucun ne s'adresse à lui.", ""]
    heavy = outages(parts, links)
    reach = {o["part"]: len({x["name"] for x in (*o["failing"], *o["starved"])} | set(o["indirect"])) for o in heavy}
    top = max(reach.values())
    if top > 1:
        worst = [n for n, k in reach.items() if k == top]
        if len(worst) <= 3:
            out += [f"**Point sensible.** L'arrêt {_of(_names(worst))} touche {'chaque fois ' if len(worst) > 1 else ''}{top} autres composants, directement ou par ricochet.", ""]
    if serious := [g for g in (coherence or {}).get("gaps", []) if g["severity"] == "élevée"]:
        out += [f"**À traiter d'abord.** {len(serious)} écart{'s' if len(serious) > 1 else ''} de gravité élevée entre composants : {_names([g['name'][0].lower() + g['name'][1:] for g in serious])}.", ""]
    return out


def _diagram(parts: Sequence[dict[str, Any]], links: Sequence[dict[str, Any]]) -> list[str]:
    ids = {p["name"]: f"P{i}" for i, p in enumerate(parts)}
    lines = [f'    {i}["{n}"]' for n, i in ids.items()]
    for a, b in dict.fromkeys((x["source"], x["target"]) for x in links):
        lines.append(f"    {ids[a]} --> {ids[b]}")
    return ["```mermaid", "flowchart LR", *lines, "```", ""]


MAX_ROUTES = 4


def _content(labels: Sequence[str]) -> str:
    """Contenu d'un échange : quatre routes suffisent ici, toutes sont dans la référence."""
    items = [i for label in dict.fromkeys(labels) for i in re.split(r", (?=`)", label)]
    return ", ".join(items[:MAX_ROUTES]) + (f" et {len(items) - MAX_ROUTES} de plus" if len(items) > MAX_ROUTES else "")


def _told(source: str, links: Sequence[dict[str, Any]]) -> str:
    """Tout ce qu'un composant fait des autres, en une phrase."""
    groups: dict[str, dict[str, list[str]]] = {}
    for x in sorted(links, key=lambda x: bool(x.get("auth"))):
        verb = "fait vérifier ses jetons par" if x.get("auth") else "appelle" if x["kind"] == "http" else "appelle en gRPC" if x["kind"] == "grpc" else "envoie des messages à"
        groups.setdefault(verb, {}).setdefault(x["target"], []).append(x["label"])
    said = []
    for verb, targets in groups.items():
        # Un topic lu par trois composants se dit une fois.
        same: dict[str, list[str]] = {}
        for target, labels in targets.items():
            same.setdefault("" if verb.startswith("fait") else f" ({_content(labels)})", []).append(target)
        said.append(f"{verb} {_names([_names(who) + content for content, who in same.items()])}")
    return f"**{source}** {' ; '.join(said)}."


def _exchanges(view: dict[str, Any], notes: Sequence[CodeNote], sources: Sources) -> list[str]:
    links = view["links"]
    if not links:
        return []
    out = ["Le schéma montre les échanges lus dans le code. Une flèche va de l'appelant vers l'appelé, ou du producteur vers le consommateur.", "",
           *_diagram(view["parts"], links)]
    calls = {frozenset((x["source"], x["target"])) for x in links if x["kind"] != "database"}
    read = {(a, b): n for a, b in dict.fromkeys((x["source"], x["target"]) for x in links)
            if (n := next((n for n in notes if n.kind == "exchange" and n.subject.casefold() == f"{a} → {b}".casefold()), None))}
    for name in (p["name"] for p in view["parts"]):
        if mine := [x for x in links if x["source"] == name and x["kind"] != "database" and (name, x["target"]) not in read]:
            out += [_told(name, mine), ""]
    for x in links:
        if x["kind"] == "database" and frozenset((x["source"], x["target"])) not in calls:
            out += [f"{x['source']} et {x['target']} ne s'appellent pas : leur lien passe par une base commune ({x['label']}).", ""]
    for (a, b), note in read.items():
        out += [f"### {a} vers {b}", "", f"{note.statement} {sources.mark(note.evidence)}", ""]
        # L'effet d'une panne d'appel ou de messagerie se lit dans le chapitre sur les arrêts.
        out += [f"**Si cela échoue.** {note.errors}", ""] if note.errors and frozenset((a, b)) not in calls else []
    return out


def _short(ref: str, name: str, view: dict[str, Any]) -> str:
    """Le chemin dans le composant, quand la phrase ou la colonne nomme déjà celui-ci."""
    path = next((p["path"] for p in view["parts"] if p["name"] == name), ".")
    return ref if path == "." else ref.removeprefix(f"{path}/")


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
    rows, plain = [], []
    for o in hurt:
        failing = {x["name"]: x["fallback"] for x in o["failing"]}
        covered = [n for n, f in failing.items() if f]
        direct = [*(f"{x['name']} (jetons)" if x["auth"] else x["name"] for x in o["failing"]), *(f"{x['name']} (messages)" for x in o["starved"])]
        failing = {n: f for n, f in failing.items() if not any(x["auth"] for x in o["failing"] if x["name"] == n)}
        covered = [n for n in covered if n in failing]
        fallback = "–" if not failing else "aucun" if not covered else "oui" if len(covered) == len(failing) else f"pour {_names(covered)}"
        rows.append(f"| {o['part']} | {', '.join(dict.fromkeys(direct))} | {', '.join(o['indirect']) or '–'} | {fallback} |")
    out += ["| Arrêt de | Touche directement | Par ricochet | Repli lu |", "|---|---|---|---|", *rows, ""]
    for o in hurt:
        name, said = o["part"], []
        shared = {x["target"] if x["source"] == name else x["source"] for x in links if x["kind"] == "database" and name in (x["source"], x["target"])}
        spoken = any(told(x["name"], name) for x in o["failing"]) or any(n.kind == "component" and n.errors and n.subject.casefold() == name.casefold() for n in notes)
        if not (o["starved"] or o["waiting"] or o["indirect"] or shared or spoken or INFRA_RE.search(name) or any(x["fallback"] or x["auth"] for x in o["failing"])):
            plain.append(name)
            continue
        failing = {x["name"]: x["fallback"] for x in o["failing"] if not x["auth"]}
        if failing:
            said.append(f"Son arrêt touche directement {_names(list(failing))}, qui {'appelle' if len(failing) == 1 else 'appellent'} ce composant.")
        for topic in dict.fromkeys(x["label"] for x in o["starved"]):
            who = [x["name"] for x in o["starved"] if x["label"] == topic]
            said.append(f"{_names(who)} ne {'reçoit' if len(who) == 1 else 'reçoivent'} plus ses messages ({topic}).")
        if o["indirect"]:
            said.append(f"Par ricochet, {_names(o['indirect'])} {'peut' if len(o['indirect']) == 1 else 'peuvent'} aussi être touché{'s' if len(o['indirect']) > 1 else ''}.")
        if o["waiting"]:
            said.append(f"Les messages qui lui sont destinés ({_names(o['waiting'])}) attendent son retour, dans la limite de rétention du broker.")
        if trusting := [x["name"] for x in o["failing"] if x["auth"]]:
            said.append(f"{_names(trusting)} {'vérifie' if len(trusting) == 1 else 'vérifient'} les jetons d'accès avec ses clés : celles déjà lues servent encore un temps, "
                        "mais un service qui démarre pendant l'arrêt ne peut pas les lire.")
        if apart := sorted(shared - {x["name"] for x in (*o["failing"], *o["starved"])}):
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
                out += [f"**Pour {a}.** Un repli ou un disjoncteur est écrit dans {_names([f'`{_short(r, a, view)}`' for r in failing[a]])}. Vérifier qu'il couvre bien cet appel.", ""]
            elif a in failing:
                silent.append(a)
        if silent and not INFRA_RE.search(name):
            out += [f"Aucun repli n'a été lu autour des appels {_of(_names(silent))} : ils échouent pendant l'arrêt.", ""]
    if plain:
        out += [f"Rien de plus n'a été lu pour {_names(plain)} : seuls {'ses' if len(plain) == 1 else 'leurs'} appelants directs sont touchés, et aucun repli n'a été lu autour de ces appels.", ""]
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
    out = [f"{f'Les versions sont comparées à {basis}. ' if stack else ''}Un écart n'est pas forcément une erreur ; {'une version non lue' if stack else 'ce qui n’a pas été lu'} n'est pas un écart.".replace("’", "'"), ""]
    said = []
    for s in coherence_summary(result):
        if s["compared"] and s["axis"] == "contracts":
            said.append(f"{s['aligned']} échange{'s' if s['aligned'] > 1 else ''} sur {s['compared']} {'suivent' if s['aligned'] > 1 else 'suit'} le même contrat des deux côtés")
        elif s["compared"]:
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
            cells.append("–" if name not in data["parts"] else "partagées" + mark("data", name) if mark("data", name) else "propres")
        rows.append(f"| {name} | {' | '.join(cells)} |")
    heads = ["Composant", *(m["name"] for m in shown), *(["Données"] if data else [])]
    reference = [m["reference"] or "aucune" for m in shown]
    if len(heads) > 1:
        out += [f"| {' | '.join(heads)} |", "|" + "---|" * len(heads), *([f"| **Référence** | {' | '.join([*reference, *(['un propriétaire'] if data else [])])} |"] if shown else []), *rows, ""]
    if rest := [m["name"] for m in stack if m not in shown]:
        out += [f"Aussi comparés, dans `application.json` : {_names(rest)}.", ""]
    for m in stack:
        if m["reference"] is None and m["lines"] > 1:
            seen = _names([f"{', '.join(dict.fromkeys(v['version'] for v in found))} pour {n}" for n, found in m["versions"].items()])
            out += [f"**{m['name']} : pas de version commune.** {seen}. Aucune ne domine : la choisir dans `{COHERENCE_FILENAME}`.", ""]
        elif m["reference_support"] == "past":
            out += [f"**{m['name']} {m['reference']} n'est plus maintenue**, alors que c'est la référence : l'alignement ne suffit pas.", ""]
    if agreed := next((m for m in result["measures"] if m["axis"] == "contracts"), None):
        out += _contracts(agreed)
    if result["gaps"]:
        out += ["### Les écarts à examiner", ""]
        out += [x for g in result["gaps"] for x in (_gap(g), "")]
    elif any(m["compared"] for m in result["measures"]):
        out += ["Aucun écart n'a été trouvé sur ce qui a pu être comparé.", ""]
    if result["accepted"]:
        out += ["### Les écarts acceptés", ""]
        for g in result["accepted"]:
            review = f" À revoir le {g['accepted']['review']}." if g["accepted"]["review"] else ""
            out += [f"**{g['name']} : {_names(g['parts'])}.** {g['observed'][0].upper()}{g['observed'][1:]}. Motif : {g['accepted']['reason'].rstrip('.')}.{review}", ""]
    return [*out, "Les pratiques transverses, la structure du code et les décisions ne sont pas encore comparés.", ""]


def _contracts(measure: dict[str, Any]) -> list[str]:
    """Ce que la comparaison des contrats couvre, et ce qu'elle n'a pas pu lire : un silence ne vaut pas accord."""
    said = []
    if measure["compared"]:
        said.append("Chaque appel et chaque message est comparé à ce que l'autre composant expose ou attend : chemin, verbe, champs et types.")
    if untyped := measure["untyped"]:
        said.append(f"Pour {untyped} appel{'s' if untyped > 1 else ''}, seuls le chemin et le verbe ont pu l'être : le code n'écrit pas le type des données.")
    if minor := len(measure["minor"]):
        said.append(f"{minor} différence{'s' if minor > 1 else ''} sans effet attendu {'sont' if minor > 1 else 'est'} dans `application.json`.")
    out = [f"**Contrats d'échange.** {' '.join(said)}", ""] if said else []
    if unread := measure["unread"]:
        reasons = Counter(x["why"] for x in unread)
        shown = [f"{why} ({n})" for why, n in reasons.most_common(4)]
        out += [f"{len(unread)} échange{'s' if len(unread) > 1 else ''} {'n’ont' if len(unread) > 1 else 'n’a'} pas pu être comparé{'s' if len(unread) > 1 else ''} : "
                f"{' ; '.join(shown)}{' ; …' if len(reasons) > 4 else ''}.".replace("’", "'"), ""]
    return out


def _doubts(view: dict[str, Any], notes: Sequence[CodeNote], story_missing: Sequence[str] | None) -> list[str]:
    """Ce que le dossier ne sait pas : le lecteur doit savoir où s'arrête la preuve."""
    links, out = view["links"], []
    if lost := [f"{x['source']} vers {x['target']}" for x in links if not x["receives"] and not x.get("relay") and not x.get("auth")]:
        out.append(f"L'appel est visible chez l'appelant, mais la route appelée n'a pas été retrouvée chez l'appelé : {_names(lost)}.")
    for x in links:
        if x.get("built_only"):
            out.append(f"{x['source']} construit le {x['label']} que lit {x['target']}, mais l'envoi lui-même n'a pas été lu.")
        if spaces := x.get("namespaces"):
            out.append(f"Le {x['label']} est déclaré dans `{spaces[0]}` chez {x['source']} et dans `{spaces[1]}` chez {x['target']}. MassTransit distingue les messages par leur type complet : "
                       "vérifier qu'un nom commun est fixé, sinon le message n'arrive pas.")
    talking = {n for x in [*links, *view["outside"]] if x["kind"] in MESSAGES for n in (x["source"], x["target"])}
    if mute := [f"{p['name']} ({', '.join(p['brokers'])})" for p in view["parts"] if p.get("brokers") and p["name"] not in talking]:
        out.append(f"Une messagerie est configurée, mais aucun de ses messages n'a pu être relié à un autre composant : {_names(mute)}. Des échanges manquent peut-être au schéma.")
    for p in view["parts"]:
        if unread := p.get("unread_relays"):
            out.append(f"{p['name']} relaie {_names(unread)} vers une adresse que son code calcule ou que le dépôt ne contient pas : le composant appelé n'est pas connu.")
    linked = {n for x in links for n in (x["source"], x["target"])}
    if alone := [p["name"] for p in view["parts"] if p["name"] not in linked and not INFRA_RE.search(p["name"])]:
        out.append(f"Aucun échange n'a été trouvé pour {_names(alone)}. Le lien peut passer par une configuration absente des dépôts.")
    if not view["group"].get("declared", True):
        out.append("Le regroupement des dépôts est déduit de leurs échanges. Le corriger dans `myarchitec.applications.yml` s'il est inexact.")
    told = {n.subject.casefold() for n in notes if n.kind in ("purpose", "exchange")}
    if unread := [p["name"] for p in view["parts"] if p["name"].casefold() not in told and not INFRA_RE.search(p["name"])]:
        everyone = len(unread) == sum(not INFRA_RE.search(p["name"]) for p in view["parts"])
        out.append(f"Le rôle {'des composants' if everyone else f'de {_names(unread)}'} n'a pas encore été lu dans le code par un LLM (`get_reading_plan`).")
    if story_missing is None:
        out.append("Le récit de l'application n'est pas écrit : `get_story_brief`, puis `record_application_story`.")
    elif story_missing:
        out.append(f"Chapitres du récit non écrits : {', '.join(story_missing)}.")
    return [x for line in out for x in (line, "")]


def _outside(view: dict[str, Any]) -> list[str]:
    """Une phrase par voisin, et non par lien : dix services qui lisent la même configuration ne font pas dix phrases."""
    inside = {p["name"] for p in view["parts"]}
    neighbours: dict[tuple[str, bool], list[tuple[str, dict[str, Any]]]] = {}
    for x in view["outside"]:
        away, mine = (x["target"], x["source"]) if x["source"] in inside else (x["source"], x["target"])
        neighbours.setdefault((away, x["target"] == away), []).append((mine, x))
    out = []
    for (away, reached), found in neighbours.items():
        who = list(dict.fromkeys(n for n, _x in found))
        said = "tous les composants" if len(who) == len(inside) > 2 else _names(who)
        natures = _names([_nature(x) for _n, x in found])
        kind = "un composant d'infrastructure" if INFRA_RE.search(away) else "hors de cette application"
        out += [f"**{away}**, {kind}, {'est sollicité par' if reached else 'sollicite'} {said} ({natures}).", ""]
    return out


def _reference(view: dict[str, Any]) -> list[str]:
    def cell(refs: Sequence[str], name: str) -> str:
        return ", ".join(f"`{r}`" for r in dict.fromkeys(_short(r, name, view) for r in refs)) or "non lu"

    def received(x: dict[str, Any]) -> str:
        if not x["receives"] and (x.get("relay") or x.get("auth") or INFRA_RE.search(x["target"])):
            return "routes relayées" if x.get("relay") else "–"
        return cell(x["receives"], x["target"])

    rows = [f"| {x['source']} | {x['target']} | {_nature(x)} | {x['label'].replace('|', '/')} | {cell(x['sends'], x['source'])} | {received(x)} |"
            for x in [*view["links"], *view["outside"]]]
    return ["Chaque chemin part de la racine du composant nommé dans la ligne.", "",
            "| De | Vers | Nature | Contenu | Code émetteur | Code récepteur |", "|---|---|---|---|---|---|", *rows, ""] if rows else []


def _ontology(ontology: dict[str, Any] | None) -> list[str]:
    """Glossaire canonique des concepts métier partagés et alertes de dérive polyglotte (ONTO-4)."""
    if not ontology:
        return []
    concepts = ontology.get("canonical_concepts") or []
    drifts = ontology.get("drift_findings") or []
    if not concepts and not drifts:
        return []
    out = [
        "Concepts métier alignés automatiquement entre les composants de l'application (qualification `INFERRED`, à confirmer en revue).",
        "",
    ]
    if concepts:
        rows = []
        for c in concepts[:25]:
            apps = ", ".join(c.get("applications") or [])
            langs = " / ".join(c.get("languages") or [])
            fields = ", ".join((c.get("shared_fields") or [])[:5]) or "–"
            rows.append(
                f"| {c.get('canonical_name', '')} (`{c.get('concept_id', '')}`) | {apps} ({langs}) | {c.get('score', '')} | {fields} | {c.get('qualification', 'INFERRED')} |"
            )
        out += [
            "| Concept canonique | Composants & langages | Score | Champs partagés | Statut |",
            "|---|---|---|---|---|",
            *rows,
            "",
        ]
    if drifts:
        out += ["### Dérives de types détectées (`SL-CONCEPT-DRIFT`)", ""]
        for df in drifts[:15]:
            out += [f"- **{df.get('subject', '')}** : {df.get('message', '')}"]
        out.append("")
    return out


def render_application_markdown(name: str, view: dict[str, Any], notes: Sequence[CodeNote], story: Any, stale: set[str],
                                coherence: dict[str, Any] | None = None, ontology: dict[str, Any] | None = None) -> str:
    sources = Sources(stale)
    chapters = story_sections(story, stale=stale, shared=sources)
    holders = next((m["parts"] for m in (coherence or {}).get("measures", []) if m["subject"] == "data"), [])
    roles = _roles(view, notes, sources, holders)
    several = len({p["repository"] for p in view["parts"]}) > 1
    sections = [*(chapters or [("En bref", _brief(view, coherence))]), ("Le rôle de chaque dépôt" if several else "Le rôle de chaque composant", roles),
                ("Comment ils travaillent ensemble", _exchanges(view, notes, sources)),
                ("Si un dépôt s'arrête" if several else "Si un composant s'arrête", _stops(view, notes, sources)),
                ("Ce qui tient ensemble, ce qui diverge", _coherence(view, coherence)),
                ("Concepts métier partagés & dérives", _ontology(ontology)),
                ("Liens avec l'extérieur", _outside(view)),
                ("Ce qui reste à vérifier", _doubts(view, notes, story.missing() if story else None)), ("Référence : tous les échanges", _reference(view)),
                ("Sources", sources.table())]
    lines = [f"# {TITLE} : {name}", "", f"_Généré le {date.today().isoformat()}. Les échanges viennent d'une lecture statique du code._", ""]
    for n, (title, body) in enumerate((s for s in sections if s[1]), 1):
        lines += [f"## {n}. {title}", "", *body]
    return redact_text("\n".join(lines).rstrip() + "\n", code_context=True).text


def _write(folder: Path, name: str, view: dict[str, Any], markdown: str, coherence: dict[str, Any],
           ontology: dict[str, Any] | None = None) -> dict[str, str]:
    from myarchitec.daa.docx import write_blocks_docx
    from myarchitec.dex.html import blocks_html, blocks_page

    folder.mkdir(parents=True, exist_ok=True)
    files = {k: folder / f"application.{k}" for k in ("md", "json", "docx", "html")}
    files["md"].write_text(markdown, encoding="utf-8")
    payload: dict[str, Any] = {
        "name": name,
        **view,
        "outages": outages(view["parts"], [*view["links"], *view["outside"]]),
        "coherence": coherence,
    }
    if ontology is not None:
        payload["domain_ontology"] = ontology
    files["json"].write_text(redact_text(json.dumps(payload, indent=2, ensure_ascii=False), code_context=True).text, encoding="utf-8")
    size = f"{len(view['parts'])} composants, {len({(x['source'], x['target']) for x in view['links']})} relations"
    word = write_blocks_docx(markdown, files["docx"], title=TITLE, header=TITLE, project=name, label="d'application",
                             meta=[["Application", name], ["Date", date.today().isoformat()], ["Taille", size], ["Dépôts", ", ".join(view["group"]["repositories"])]])
    body, toc = blocks_html(markdown)
    page = blocks_page(TITLE, name, f"{size} · Généré le {date.today().isoformat()}", body, toc, files='<a class="btn-hdr" href="application.docx">Word</a>')
    if leak := html_secret_error(page, "application.html"):
        raise AuditError(ErrorCode.SECRET_EXPOSURE_BLOCKED, leak)
    files["html"].write_text(page, encoding="utf-8")
    return {**{k: str(v) for k, v in files.items()}, "docx": word["path"]}


def _own_gaps(gaps: Sequence[dict[str, Any]], parts: Sequence[dict[str, Any]], root: Path) -> list[dict[str, Any]]:
    """Les écarts de contrat d'un dépôt, avec ses seules lignes : l'audit les relit dans sa propre source."""
    mine = {p["name"]: p["path"] for p in parts}
    inside = "" if (base := parts[0]["repository"]) == "." or not (root / base).is_dir() else f"{base}/"
    out = []
    for g in gaps:
        if g["axis"] != "contracts" or not set(g["parts"]) & set(mine):
            continue
        source, target = g["parts"]
        # Un chemin absent ou un verbe refusé se corrige chez l'appelant : l'appelé n'a pas de ligne en faute.
        kept = [d for d in g["differences"] if source in mine or d["code"] not in ("route", "verb")]
        sites = []
        for ref in dict.fromkeys(r for r in [*(x for d in kept for x in (d["writer"], d["reader"])), *g["evidence"][:2]] if r.startswith(inside)):
            path, _, span = ref.rpartition(":")
            line = int(span.partition("-")[0])
            try:
                text = (root / path).read_text(encoding="utf-8-sig", errors="replace").splitlines()[line - 1].strip()
            except (OSError, IndexError):
                continue
            if text:
                sites.append({"path": path.removeprefix(inside), "line": line, "excerpt": text})
        if kept and sites:
            out.append({"kind": g["kind"], "with": target if source in mine else source, "source": source, "target": target, "severity": g["severity"],
                        "observed": g["observed"], "advice": g["advice"], "sites": sites})
    return out


def write_places(out: Path, amap: dict[str, Any], gaps: dict[str, list[dict[str, Any]]] | None = None, root: Path | None = None) -> None:
    """Dit à chaque projet du portefeuille dans quelle application il vit, avec qui il parle, et ses écarts de contrat."""
    places = {}
    for g in amap["applications"]:
        view = application_view(amap, g["name"])
        story = load_story(out, g["name"])
        for repo in g["repositories"]:
            mine = [p["name"] for p in view["parts"] if p["repository"] == repo]
            journeys = [j.title for j in story.parcours if any(s.source in mine or s.target in mine for s in j.steps)] if story else []
            own = _own_gaps(gaps.get(g["name"], []), [p for p in view["parts"] if p["repository"] == repo], root) if gaps and root else []
            places[repo] = {**({"contracts": own} if own else {}), "application": g["name"], "part": mine, "links": [x for x in view["links"] if x["source"] in mine or x["target"] in mine],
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
        found: dict[str, Any] = {}
        amap = map_root(Path(root), label=source_label(source_path), folders=[out], extra_excludes=extra_excludes,
                        repositories=None if ref else repositories_of(source_path), read=found)
        notes = current_notes(without_dismissed(load_notes(out)), read)[0]
        write_places(out, amap)
        views = [(g["name"], g["name"], application_view(amap, g["name"])) for g in amap["applications"] if len(g["parts"]) > 1]
        if not views and len(amap["parts"]) > 1 and len({p["repository"] for p in amap["parts"]}) == 1:
            # Un seul dépôt à plusieurs services : le même besoin d'une vue d'ensemble.
            name = source_label(source_path)
            views = [(name, "", {"group": {"name": name, "repositories": [name]}, "parts": amap["parts"], "links": amap["links"], "outside": []})]
        target = load_target([Path(root), out], [p["repository"] for p in amap["parts"]]) if views else None
        contracts = compare_contracts(Path(root), amap["parts"], amap["links"], found, extra_excludes) if views else None
        synonyms: dict[str, str] = {}
        for syn_root in (Path(root), out):
            syn_file = syn_root / DOMAIN_SYNONYMS_FILENAME
            if syn_file.is_file():
                synonyms.update(load_domain_synonyms(syn_file))
        gaps: dict[str, list[dict[str, Any]]] = {}
        for name, key, view in views:
            story = load_story(out, key)
            coherence = measure_coherence(Path(root), view["parts"], view["links"], target, extra_excludes=extra_excludes, contracts=contracts)
            gaps[name] = coherence["gaps"]
            part_folders: dict[str, list[Path]] = {}
            for p in view["parts"]:
                p_rel = str(p.get("path") or ".")
                p_dir = Path(root) if p_rel == "." else (Path(root) / p_rel)
                if p_dir.is_dir():
                    part_folders.setdefault(p["name"], []).append(p_dir)
            link_edges = [
                {
                    "source": x.get("source", ""),
                    "target": x.get("target", ""),
                    "kind": "kafka" if x.get("kind") == "kafka" else ("message" if x.get("kind") in MESSAGES else str(x.get("kind") or "")),
                    "detail": str(x.get("label") or ""),
                    "evidence": list(x.get("sends") or []),
                }
                for x in view["links"]
            ]
            ontology = (
                align_polyglot_concepts(
                    part_folders,
                    edges=link_edges,
                    extra_excludes=extra_excludes,
                    synonyms=synonyms or None,
                )
                if len(part_folders) >= 2
                else None
            )
            markdown = render_application_markdown(name, view, notes, story, outdated(story, read) if story else set(), coherence, ontology)
            folder = out / APPLICATIONS_DIR / _slug(name)
            done.append({"name": name, "repositories": view["group"]["repositories"], "links": len(view["links"]), "story": bool(story), "coherence": coherence_summary(coherence),
                         "files": _write(folder, name, view, markdown, coherence, ontology)})
        if any(g["axis"] == "contracts" for found_gaps in gaps.values() for g in found_gaps):
            write_places(out, amap, gaps, Path(root))
    alone = [p["repository"] for p in amap["parts"] if not any(p["repository"] in g["repositories"] for g in amap["applications"])] if amap["applications"] else []
    result: dict[str, Any] = {"applications": done, "standalone_repositories": sorted(set(alone))}
    if not done:
        result["message"] = "Aucun ensemble de composants reliés n'a été trouvé. Si ces dépôts forment une application, le déclarer dans `myarchitec.applications.yml`."
    elif not all(a["story"] for a in done):
        result["next_step"] = "Le récit manque : `get_story_brief`, puis `record_application_story`, puis relancer cet outil."
    return result


__all__ = ["APPLICATIONS_DIR", "generate_application_dossiers", "render_application_markdown", "write_places"]
