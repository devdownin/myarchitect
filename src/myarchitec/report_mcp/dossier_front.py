"""Les deux documents que l'on ouvre en premier : la synthèse d'une page et la liste unique des questions.

Tout vient des JSON déjà écrits dans le dossier : rien n'est recalculé, rien n'est rédigé par un LLM.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Sequence
from datetime import date
import json
from pathlib import Path
import re
from typing import Any

from myarchitec import __version__
from myarchitec.common.answers import ANSWERS_FILENAME, TOPIC_REQUIREMENTS, TOPICS, AnswerBook, write_answers_template
from myarchitec.common.architecture_judgment import PATCHES_DIR, Judgment, Option, load_judgment, patch_name
from myarchitec.common.code_notes import CodeNote, dismissed, folder_notes
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.governance import CAT_GO, CAT_GO_WITH_RESERVES, CAT_NO_GO, CAT_UNDETERMINED, compute_cat_verdict, format_score, is_unconfirmed_hint
from myarchitec.common.project import current_project
from myarchitec.common.redaction import contains_unredacted_secret, html_secret_error

from .portal_theme import refresh_portal_navs
from .pre_evaluation import _is_secondary
from .remediation_guide import EXAMPLE, GENERIC_FIX
from .synthesis_page import render_synthesis_html, unexamined
from .whats_new import compare_dossiers, dossier_facts, render_whats_new, synthesis_line, update_state

_BY_DOMAIN = {
    "Sécurité & secrets": "Sécurité", "Conformité RGPD": "Responsable des données", "Release & Exploitation SRE": "Exploitation",
    "Supervision d'exploitation batch & Risque legacy": "Exploitation", "Observabilité": "Exploitation", "FinOps & Écoconception": "Exploitation",
    "Conformité croisée VAP / DAT": "Architecte", "Modularité & couplage": "Architecte", "Conception & SOLID": "Architecte",
}
_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
_SEVERITY = {"critical": "critique", "high": "élevée", "medium": "moyenne", "low": "faible", "info": "info"}
MAX_PROBLEMS = 5
_FIX_ROOM = 190
SYNTHESIS_JSON = "work/synthese.json"
# Rang (gravité, doute, -occurrences), sujet, puis ce qui s'affiche.
Row = tuple[tuple[int, int, int, int], str, dict[str, str]]
_GENERIC = GENERIC_FIX.split(" ;")[0]


def _read(*paths: Path) -> dict[str, Any]:
    for path in paths:
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                return data
    return {}


def _cell(text: Any) -> str:
    return re.sub(r"(?<!\\)\|", r"\\|", re.sub(r"\s+", " ", str(text))).strip() or "–"


def _table(head: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head), *("| " + " | ".join(_cell(c) for c in r) + " |" for r in rows), ""]


def collect_questions(audit: dict[str, Any], daa: dict[str, Any], dat: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Questions ouvertes sans doublon, réponses à reconfirmer, exigences sans preuve."""
    merged: dict[str, dict[str, Any]] = {}
    stale: dict[str, dict[str, Any]] = {}
    for doc, data, key, done in (("DAA", daa, "questions", "answers"), ("DAT", dat, "open_questions", "answered_questions")):
        for q in data.get(key) or []:
            topic = q.get("topic") or q["question"]
            if topic in merged:
                merged[topic]["docs"].append(doc)
            else:
                merged[topic] = {"topic": topic, "question": q["question"], "recipient": q["recipient"], "why": q["why"], "docs": [doc]}
            if q.get("suggestion"):
                merged[topic].update(suggestion=q["suggestion"], to_confirm=q.get("to_confirm") or "", suggestion_proof=q.get("suggestion_proof") or "")
        for a in data.get(done) or []:
            if a.get("stale"):
                stale.setdefault(a["topic"], a)
    applicable = {e["req_id"]: e for e in audit.get("compliance_matrix") or []}
    for q in merged.values():
        q["requirements"] = [r for r in TOPIC_REQUIREMENTS.get(q["topic"], ()) if applicable.get(r, {}).get("status") == "not_verifiable"]
    waived = {id(e) for e in compute_cat_verdict(applicable.values()).waived}
    requirements = [{"topic": e["req_id"], "question": e["requirement"], "recipient": _BY_DOMAIN.get(e["domain"], "Équipe de développement"),
                     "blocking": e.get("gate") == "blocking_cat", "not_applicable": (e.get("examination") or {}).get("verdict") == "not_applicable"}
                    for e in applicable.values() if e["status"] == "not_verifiable" and id(e) not in waived]
    requirements.sort(key=lambda r: not r["blocking"])
    return {"questions": list(merged.values()), "stale": list(stale.values()), "requirements": requirements}


def unused_answers(book: AnswerBook, daa: dict[str, Any], dat: dict[str, Any]) -> list[str]:
    """Réponses à une question que le code tranche déjà : gardées dans le fichier, absentes des documents."""
    used = {a["topic"] for a in [*(daa.get("answers") or []), *(dat.get("answered_questions") or [])]}
    return [f"`{a.ref}` : `{key}` n'apparaît pas dans les documents, car le code y répond déjà ou n'est pas concerné."
            for key, a in book.answers.items() if key in TOPICS and key not in used]


def _by_recipient(rows: list[dict[str, Any]]) -> list[tuple[str, list[dict[str, Any]]]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        groups[r["recipient"]].append(r)
    return sorted(groups.items(), key=lambda g: (-len(g[1]), g[0]))


def render_questions(project: str, found: dict[str, list[dict[str, Any]]], problems: Sequence[str] = ()) -> str:
    qs, reqs, stale = found["questions"], found["requirements"], found["stale"]
    out = [f"# Questions ouvertes : {project}", "",
           f"Le code ne répond pas à ces questions. Pour répondre, complétez `{ANSWERS_FILENAME}` et placez-le à la racine du dépôt : "
           "la prochaine analyse reprendra chaque réponse signée et datée.", ""]
    if problems:
        out += ["## Réponses non reprises", "", *(f"- {p}" for p in problems), ""]
    if qs:
        out += [f"## Questions ({len(qs)})", ""]
        for who, rows in _by_recipient(qs):
            linked = any(r["requirements"] for r in rows)
            hinted = any(r.get("suggestion") for r in rows)
            out += [f"### {who} ({len(rows)})", "",
                    *_table(["Identifiant", "Question", "Pourquoi", *(["Réponse proposée par un LLM, à valider"] if hinted else []), *(["Exigences liées"] if linked else [])],
                            [[f"`{r['topic']}`", r["question"], r["why"], *([f"{r['suggestion']} À confirmer : {r['to_confirm']}" if r.get("suggestion") else "–"] if hinted else []), *([", ".join(r["requirements"]) or "–"] if linked else [])] for r in rows])]
    if stale:
        out += ["## Réponses à reconfirmer", "", *_table(["Identifiant", "Question", "Réponse", "Répondu par", "Date"],
                [[f"`{a['topic']}`", a["question"], a["answer"], a["author"], a["date"]] for a in stale])]
    if unneeded := [r for r in reqs if r.get("not_applicable")]:
        out += [f"## Exigences proposées « sans objet » ({len(unneeded)})", "",
                "Un LLM n'a trouvé dans le dépôt aucune trace de la technique visée. Pour confirmer, donnez à chacune le `status` `not_applicable`.", "",
                *_table(["Identifiant", "Exigence", "Bloquante"], [[f"`{r['topic']}`", r["question"], "oui" if r["blocking"] else "non"] for r in unneeded])]
        reqs = [r for r in reqs if not r.get("not_applicable")]
    if reqs:
        out += [f"## Exigences d'audit sans preuve ({len(reqs)})", "",
                "Indiquez un `status` et sa justification. Une exigence « bloquante » empêche le CAT de statuer.", ""]
        for who, rows in _by_recipient(reqs):
            out += [f"### {who} : {len(rows)} exigence{'s' if len(rows) > 1 else ''}", "",
                    *_table(["Identifiant", "Exigence", "Bloquante"], [[f"`{r['topic']}`", r["question"], "oui" if r["blocking"] else "non"] for r in rows])]
    if not (qs or reqs or stale or problems):
        out[2] = "Aucune question ouverte."
    return "\n".join(out).rstrip() + "\n"


def _ref(path: str, line: Any = None) -> str:
    return f"`{path}{f':{line}' if line else ''}`"


def _option(option: Option) -> str:
    return _short(f"{option.name.rstrip('.')} : {option.change}", _FIX_ROOM)


def _proposed_fix(note: CodeNote, judgment: Judgment, stale: Collection[str]) -> tuple[str, str]:
    """Ce qui est proposé pour un risque lu par l'IA : le patch d'abord, sinon l'option conseillée. Rien n'est inventé s'il n'y a rien."""
    choice = next((c for c in judgment.choices if note.id in c.addresses and c.id not in stale and not (c.verdict and not c.verdict.option)), None)
    decided = choice.options[choice.verdict.option - 1] if choice and choice.verdict else None
    # Une personne a tranché : son choix passe avant tout ce que l'IA conseille.
    if choice and decided:
        return f"{_option(decided)} Décidé par {choice.verdict.by}." if choice.verdict else "", ""
    fix = next((f for f in judgment.fixes if f.id == note.id and f.id not in stale and not (f.verdict and not f.verdict.option)), None)
    if fix:
        return _short(fix.summary, _FIX_ROOM), f"{PATCHES_DIR}/{patch_name(fix)}"
    if choice:
        return f"{_option(choice.options[choice.recommended - 1])} Conseillé, à trancher (`{choice.id}`).", ""
    return "Aucun correctif rédigé pour l'instant : corriger la cause aux lignes citées.", ""


def _noted_risks(notes: Sequence[CodeNote], judgment: Judgment, stale: Collection[str]) -> list[Row]:
    """Risques lus dans le code par l'IA. Leur gravité n'est pas notée : seule une personne la donne."""
    said = {"stands": "trouvé par l'IA, contre-vérifié", "unsure": "trouvé par l'IA, contesté", "": "trouvé par l'IA, non contre-vérifié"}
    rows: list[Row] = []
    for n in notes:
        if n.kind != "risk" or n.review == "rejected" or dismissed(n):
            continue
        kept = n.review == "validated"
        solid = kept or n.challenge == "stands" and n.certainty != "hypothesis"
        action, patch = _proposed_fix(n, judgment, stale)
        rows.append(((1 if solid else 2, 0 if solid or n.challenge == "stands" else 1, 1, 0), n.id, {
            "title": n.subject, "severity": "", "severity_label": "gravité à fixer", "evidence": f"`{n.evidence[0]}`", "action": action, "patch": patch,
            "source": (f"trouvé par l'IA, validé par {n.reviewer}" if kept else said.get(n.challenge, said[""])) + (", hypothèse" if n.certainty == "hypothesis" and not kept else ""),
            "why": n.postconditions or n.statement}))
    return rows


# À gravité et preuve égales : ce qui touche à l'architecture ou à la sécurité, puis le reste, puis le style du code et la chaîne de livraison.
_FIRST_THEMES = frozenset({"secrets", "intrusion", "rgpd", "cascade", "messages", "contrats", "donnees"})
_LAST_THEMES = frozenset({"evolution"})


def _weight(theme: str, proofs: Sequence[dict[str, Any]]) -> int:
    if theme in _LAST_THEMES or all(p["path"].startswith((".github/", ".gitlab", "scripts/", "build/")) for p in proofs):
        return 2
    return int(theme not in _FIRST_THEMES)


def top_risks(audit: dict[str, Any], daa: dict[str, Any], dat: dict[str, Any], limit: int = MAX_PROBLEMS, *, notes: Sequence[CodeNote] = (),
              judgment: Judgment | None = None, stale: Collection[str] = ()) -> tuple[list[dict[str, str]], int]:
    """Problèmes les plus graves, sur des sujets différents, et le nombre total de constats élevés ou critiques.

    À gravité égale, ce qui a été vérifié dans le code passe avant un indice de règle automatique. Un risque lu par l'IA et
    contre-vérifié se place avec les constats élevés, sans recevoir de gravité.
    """
    rows = _noted_risks(notes, judgment or Judgment(), stale)
    # Ce qui motive un NO-GO passe avant le reste.
    blocking = {i for e in compute_cat_verdict(audit.get("compliance_matrix") or []).non_compliant for i in e.get("finding_ids") or []}
    today = date.today().isoformat()
    register = {i: r["risk_id"] for r in audit.get("risks") or [] for i in r.get("related_findings") or []}
    for f in audit.get("findings") or []:
        review = f.get("human_review") or {}
        if review.get("status") == "contested" or review.get("status") == "waived" and (review.get("waiver_expires_at") or "9999") >= today:
            continue
        proof = f["proofs"][0]
        auto = f.get("origin") == "deterministic"
        # Toutes les occurrences sont dans la documentation, les tests ou des exemples : rarement un risque réel.
        aside = auto and (f.get("occurrences") or 1) <= len(f["proofs"]) and all(_is_secondary(p["path"]) for p in f["proofs"])
        read = f.get("examination") or {}
        action = f["recommendation"]
        if action.startswith(_GENERIC):
            action = "Confirmer, puis corriger ou accorder une dérogation."
        action = _short(action.split(EXAMPLE)[0], _FIX_ROOM)
        if read.get("verdict") == "confirmed":
            action = _short(read["fix"], _FIX_ROOM)
        elif read:
            action = f"Trancher : la relecture par un LLM {'écarte' if read['verdict'] == 'refuted' else 'nuance'} ce constat."
        source = "règle automatique" if auto else "scanner" if f.get("origin") == "tool" else "constat d'audit"
        if review.get("status") == "validated":
            source += ", validé par une personne"
        elif read:
            source += {"confirmed": ", confirmé par l'IA", "refuted": ", écarté par l'IA"}.get(read["verdict"], ", nuancé par l'IA")
        elif auto:
            source += ", à confirmer"
        # Vérifié, puis indice, puis indice faible, puis écarté par la relecture.
        doubt = 0 if review.get("status") == "validated" or read.get("verdict") == "confirmed" or not (auto or read) else 3 if read.get("verdict") == "refuted" else 2 if f.get("confidence") == "low" else 1
        times = f.get("occurrences") or 1
        risk_id = register.get(f["finding_id"], "")
        weight = _weight(risk_id.removeprefix("R-").lower(), f["proofs"])
        source += f", risque {risk_id}" if risk_id else ""
        rows.append(((-1 if f["finding_id"] in blocking else _RANK[f["severity"]] + 2 * aside, doubt, weight, -times), risk_id or f["domain"], {
            "title": f["title"].removeprefix("[Indice automatique] ") + (f" ({times} endroits)" if times > 1 else ""),
            "severity": f["severity"], "severity_label": _SEVERITY[f["severity"]], "source": source, "evidence": _ref(proof["path"], proof.get("start_line")),
            "why": read.get("scenario") or read.get("why") or f.get("impact") or "", "action": action, "patch": "", "risk_id": risk_id}))
    high = [m for m in (daa.get("data_model") or {}).get("mismatches") or [] if m["severity"] == "high"]
    if high:
        rows.append(((1, 0, 0, -len(high)), "schema", {
            "title": f"{len(high)} écart{'s' if len(high) > 1 else ''} entre le code et le schéma", "severity": "high", "severity_label": _SEVERITY["high"],
            "source": "comparaison du code et du schéma", "why": high[0]["detail"],
            "evidence": f"`{high[0].get('code_evidence') or high[0].get('schema_evidence') or '–'}`",
            "action": "Ajouter la migration manquante, ou corriger le modèle.", "patch": ""}))
    for x in (dat.get("runtime") or {}).get("findings") or []:
        if x.get("severity") == "high":
            ev = (x.get("evidence") or ["–"])[0]
            rows.append(((1, 0, 0, -1), f"runtime:{x['title']}", {
                "title": x["title"], "severity": "high", "severity_label": _SEVERITY["high"], "source": "lecture du déploiement", "why": x["detail"],
                "evidence": f"`{ev}`", "action": _short(x["advice"], _FIX_ROOM), "patch": ""}))
    rows.sort(key=lambda r: r[0])
    chosen: list[Row] = []
    for rank in range(-1, 3):  # le plus grave d'abord ; à gravité égale, un problème par sujet, puis les suivants
        for fresh in (True, False):
            for r in rows:
                if len(chosen) < limit and r[0][0] == rank and r not in chosen and (not fresh or r[1] not in {c[1] for c in chosen}):
                    chosen.append(r)
    chosen.sort(key=lambda r: r[0])
    return [r[2] for r in chosen], sum(r[0][0] <= 1 and bool(r[2]["severity"]) for r in rows)


def _ids(entries: Sequence[dict[str, Any]], most: int = 5) -> str:
    ids = [e["req_id"] for e in entries]
    return ", ".join(ids[:most]) + (f" et {len(ids) - most} autre{'s' if len(ids) - most > 1 else ''}" if len(ids) > most else "")


def _short(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    # Une phrase entière vaut mieux qu'une phrase coupée, tant qu'il reste de quoi comprendre.
    whole = re.match(rf"(.{{{limit // 3},{limit - 1}}}[.!?])\s", text)
    return whole[1] if whole else text[:limit].rsplit(" ", 1)[0] + "…"


def _sum(n: int, one: str, many: str) -> str:
    return f"{n} {one if n < 2 else many}"


def build_synthesis(project: str, audit: dict[str, Any], daa: dict[str, Any], dat: dict[str, Any], found: dict[str, list[dict[str, Any]]],
                    news: str = "", *, folder: Path | None = None) -> dict[str, Any]:
    """Une page : où en est l'audit, cinq problèmes avec preuve et correctif, ce qui n'a pas été examiné, les décisions attendues."""
    meta, src = audit.get("metadata") or {}, daa.get("source") or {}
    commit, branch = str(meta.get("commit") or src.get("commit") or ""), meta.get("branch") or src.get("branch")
    ctx = current_project()
    notes = ctx.code_notes if ctx else folder_notes(folder) if folder else []
    judgment = ctx.judgment if ctx else load_judgment(folder) if folder else Judgment()
    application: list[str] = []
    said = next((a for a in daa.get("answers") or [] if a["topic"] == "application.objet"), None)
    purpose = daa.get("purpose")
    if said:
        application.append(f"{_short(said['answer'], 300)} ({said['author']}, {said['date']})")
    elif told := (daa.get("story") or {}).get("essentiel"):
        by = "validé par une personne" if daa["story"].get("reviewer") else "à valider"
        application.append(f"{_short(told[0]['text'], 300)} (rédigé par un LLM à partir du code, {by}, `{told[0]['evidence'][0]}`)")
    elif read := next((n for n in daa.get("code_notes") or [] if n["kind"] == "purpose"), None):
        application.append(f"{_short(read['statement'], 300)} (lecture du code par un LLM{'' if read['review'] == 'validated' else ', à valider'}, `{read['evidence'][0]}`)")
    elif purpose:
        application.append(f"« {_short(purpose['text'], 300)} » (`{purpose['evidence']}`)")
    elif daa:
        application.append("Le dépôt ne dit pas à quoi elle sert : c'est la première question à poser.")
    if daa:
        s, i = daa["data_model"]["summary"], daa["interfaces"]
        size = [_sum(n, a, b) for n, a, b in ((daa["components"]["total"], "composant", "composants"), (len(i["endpoints"]), "point d'entrée", "points d'entrée"),
                                              (s["entities"], "entité", "entités"), (len(i["messages"]), "échange de messages", "échanges de messages")) if n]
        names = [d["name"] for d in daa["domains"]]
        application.append(", ".join(size) + "." + (f" Principaux domaines : {', '.join(names[:5])}" + (f", et {len(names) - 5} autres." if len(names) > 5 else ".")
                                         if names else ""))
    decisions: list[str] = []
    verdict: list[str] = []
    if audit:
        cat = compute_cat_verdict(audit.get("compliance_matrix") or [])
        stats = audit["summary"]["compliance_stats"]
        score, label = format_score(audit["summary"])
        if cat.entries:
            hints = sum(map(is_unconfirmed_hint, cat.partial))
            states = ((len(cat.non_compliant), _sum(len(cat.non_compliant), "non conforme", "non conformes")),
                      (hints, f"{hints} avec un indice à vérifier"),
                      (len(cat.partial) - hints, _sum(len(cat.partial) - hints, "en partie satisfaite", "en partie satisfaites")),
                      (len(cat.not_verifiable), f"{len(cat.not_verifiable)} sans preuve"),
                      (len(cat.waived), f"{len(cat.waived)} sous dérogation" + (f" (dont {len(cat.undated)} sans date de fin)" if cat.undated else "")),
                      (len(cat.unconfirmed), _sum(len(cat.unconfirmed), "conforme d'après l'outil, à confirmer", "conformes d'après l'outil, à confirmer")))
            verdict.append(f"**{cat.verdict}** : sur {_sum(len(cat.entries), 'exigence bloquante', 'exigences bloquantes')}, "
                           + (", ".join(t for n, t in states if n) or "toutes satisfaites") + ".")
        verdict.append(f"{stats['evaluable']} exigences évaluées sur {stats['total'] - stats['not_applicable']}. "
                       + (f"Score : {score}." if score != "N/S" else f"{label} : aucun score n'est publié."))
        if cat.verdict == CAT_NO_GO:
            decisions.append(f"**Corriger ou déroger** : {_sum(len(cat.non_compliant), 'exigence bloquante non conforme', 'exigences bloquantes non conformes')} ({_ids(cat.non_compliant)}).")
        elif cat.verdict == CAT_UNDETERMINED:
            decisions.append(f"**Fournir une preuve** pour {_sum(len(cat.not_verifiable), 'exigence bloquante', 'exigences bloquantes')} ({_ids(cat.not_verifiable)}). "
                             "Sans elle, le CAT ne peut pas statuer.")
        elif cat.verdict == CAT_GO_WITH_RESERVES:
            if cat.partial:
                decisions.append(f"**Accepter les réserves** sur {_sum(len(cat.partial), 'exigence bloquante', 'exigences bloquantes')} ({_ids(cat.partial)}), ou fixer une échéance.")
        elif cat.verdict == CAT_GO and cat.entries:
            decisions.append("**Prononcer le GO** : toutes les exigences bloquantes sont satisfaites.")
        if cat.unconfirmed:
            decisions.append(f"**Confirmer** {_sum(len(cat.unconfirmed), 'conformité posée', 'conformités posées')} par l'outil sur des exigences bloquantes ({_ids(cat.unconfirmed)}).")
        if cat.undated:
            decisions.append(f"**Dater** {_sum(len(cat.undated), 'dérogation', 'dérogations')} sans fin ({_ids(cat.undated)}).")
        if cat.expired:
            decisions.append(f"**Renouveler ou lever** {_sum(len(cat.expired), 'dérogation expirée', 'dérogations expirées')} ({_ids(cat.expired)}).")
    risks, total = top_risks(audit, daa, dat, notes=notes, judgment=judgment, stale=ctx.judgment_stale if ctx else ())
    if total > 1:
        decisions.append(f"**Dater la correction** des {total} constats élevés ou critiques, ou accorder une dérogation.")
    elif total == 1:
        decisions.append("**Dater la correction** du constat élevé, ou accorder une dérogation.")
    if open_choices := [c for c in judgment.choices if not c.verdict]:
        decisions.append(f"**Trancher {_sum(len(open_choices), 'choix', 'choix')} d'architecture** ({', '.join(f'`{c.id}`' for c in open_choices)}) avec `myarchitec decide`. Options dans le DAT, chapitre 9.")
    if unneeded := [r for r in found["requirements"] if r.get("not_applicable")]:
        decisions.append(f"**Confirmer** que {_sum(len(unneeded), 'exigence est', 'exigences sont')} sans objet ({', '.join(r['topic'] for r in unneeded[:5])}"
                         + (f" et {_sum(len(unneeded) - 5, 'autre', 'autres')}" if len(unneeded) > 5 else "") + "), comme le propose la relecture par un LLM.")
    if found["questions"]:
        who = ", ".join(f"{w} ({len(r)})" for w, r in _by_recipient(found["questions"])[:4])
        decisions.append(f"**Répondre à {_sum(len(found['questions']), 'question ouverte', 'questions ouvertes')}** : {who}. Liste dans `questions.md`.")
    return {
        "project": project, "subtitle": ", ".join(x for x in (date.today().isoformat(), f"branche {branch}" if branch else "", f"commit {commit[:8]}" if commit else "") if x),
        "news": news, "application": [x for x in application if x], "verdict": verdict, "decisions": decisions,
        "problems": [{**r, "title": _short(r["title"], 140), "why": _short(r["why"], 190), "action": r["action"],
                      "patch": r["patch"] if folder and r["patch"] and (folder / r["patch"]).is_file() else ""} for r in risks],
        "problems_title": "Le problème à traiter" if len(risks) == 1 else f"Les {len(risks)} problèmes à traiter" if risks else "Problèmes",
        "no_problem": "Aucun problème critique, élevé ou moyen n'a été relevé dans le code." if audit else
        "Aucun problème élevé dans le schéma de données ni dans le déploiement. Le reste n'a pas été audité.",
        "unexamined": unexamined(folder, audit, daa, examined=bool(notes), stale=len(ctx.stale_notes) if ctx else 0,
                                 unchallenged=sum(n.kind == "risk" and n.review == "pending" and not n.challenge for n in notes)),
    }


def _brief_path(evidence: str) -> str:
    """``src/…/Fichier.java:12`` : dans le Word, un chemin Java entier ferait déborder la synthèse sur une seconde page."""
    parts = evidence.strip("`").split("/")
    return f"`{parts[0]}/…/{parts[-1]}`" if len(parts) > 3 else evidence


def render_synthesis(data: dict[str, Any], *, brief: bool = False) -> str:
    """La synthèse en Markdown. ``brief`` : la version dont vient le Word, qui tient sur une page A4."""
    def section(title: str, rows: Sequence[str], numbered: bool = False) -> list[str]:
        return [f"## {title}", "", *(f"{n}. {x}" if numbered else f"- {x}" for n, x in enumerate(rows, 1)), ""] if rows else []

    out = [f"# Synthèse : {data['project']}", "", f"_{data['subtitle']}_", ""]
    for x in (data["news"], *([" ".join(data["verdict"])] if brief else data["verdict"])):
        out += [x, ""] if x else []
    out += [f"## {data['problems_title']}", ""]
    out += _table(["Problème", "Preuve", "Correctif proposé"], [
        [f"**{p['title']}** ({p['severity_label']} ; {p['source']}). {p['why']}", _brief_path(p["evidence"]) if brief else p["evidence"], p["action"] + (f" Patch à relire : `{p['patch']}`." if p["patch"] else "")]
        for p in data["problems"]]) if data["problems"] else [data["no_problem"], ""]
    out += section("Ce qui n'a pas été examiné", data["unexamined"]) + section("Décisions attendues", data["decisions"], numbered=True)
    if data["application"]:
        out += ["## L'application", "", *(x for line in data["application"][:1 if brief else None] for x in (line, ""))]
    return "\n".join(out).rstrip() + "\n"


def _linked(md: str, url: Callable[[str], str | None]) -> str:
    return re.sub(r"(?<!\[)`([^`\n]+)`", lambda m: f"[{m[0]}]({u})" if m[1] != ANSWERS_FILENAME and (u := url(m[1])) else m[0], md)


def write_front_docx(md: str, path: Path, project: str, *, compact: bool = False) -> str:
    """Version Word de ces documents courts : sans page de garde ni sommaire. ``compact`` : marges et texte resserrés, pour une seule page."""
    from docx import Document
    from docx.shared import Cm, Pt

    from myarchitec.daa.blocks import parse_blocks

    from .docx_theme import add_rich_runs, add_styled_table, ensure_a4_section, safe_save_docx, set_header_text, verify_docx_no_secrets
    from .template_builder import build_default_template, default_template_path

    template = default_template_path()
    doc = Document(str(template if template.is_file() else build_default_template(template)))
    for el in list(doc.element.body):
        if not el.tag.endswith("sectPr"):
            doc.element.body.remove(el)
    section = doc.sections[0]
    ensure_a4_section(section)
    section.top_margin, section.bottom_margin = Cm(1.3 if compact else 1.7), Cm(1.2 if compact else 1.5)
    if compact:
        section.left_margin = section.right_margin = Cm(1.7)
    set_header_text(section, f"Argos Architect — {project}")
    first = True
    for kind, body in parse_blocks(md):
        if kind == "table":
            head, rows = body
            fixed = {("Problème", "Preuve", "Correctif proposé"): [7.6, 3.7, 6.3], ("Identifiant", "Exigence", "Bloquante"): [2.8, 11.8, 2.2],
                     ("Exigence", "Avant", "Maintenant"): [10.8, 3.0, 3.0], ("Constat", "Gravité", "Preuve"): [9.0, 1.8, 6.0],
                     ("Constat", "Gravité"): [15.0, 1.8], ("Constat", "Décision"): [13.6, 3.2],
                     ("Table", "Changement", "Détail", "Preuve"): [3.4, 2.7, 6.2, 4.5], ("Charge", "Changement", "Détail", "Preuve"): [3.4, 2.7, 6.2, 4.5],
                     ("Identifiant", "Question", "Pourquoi"): [4.4, 6.8, 5.6], ("Identifiant", "Question", "Pourquoi", "Exigences liées"): [4.2, 5.8, 4.3, 2.5]}
            add_styled_table(doc, head, rows, col_widths_cm=fixed.get(tuple(head)), semantic_cols={head.index("Gravité")} if "Gravité" in head else None)
            doc.paragraphs[-1].paragraph_format.space_after = Pt(0)
            for run in doc.paragraphs[-1].runs or [doc.paragraphs[-1].add_run("")]:
                run.font.size = Pt(4)
            continue
        if kind[0] == "h" and kind[1:].isdigit():
            p = doc.add_heading(re.sub(r"[`*]", "", body), level=max(1, int(kind[1:])) if kind != "h0" else 1)
            p.paragraph_format.space_before = Pt(0 if first else 5 if compact else 8)
            p.paragraph_format.space_after = Pt(3)
            first = False
            continue
        bullet = kind == "bullet" or bool(re.match(r"\d+\. ", body))
        p = doc.add_paragraph(style="List Bullet") if kind == "bullet" else doc.add_paragraph()
        p.paragraph_format.space_after = Pt((1 if compact else 3) if bullet else 3 if compact else 5)
        italic = body.startswith("_") and body.endswith("_")
        add_rich_runs(p, body.strip("_") if italic else body, font_size=8.8 if italic else 9 if compact else 10)
    saved, _warning = safe_save_docx(doc, path)
    verify_docx_no_secrets(saved, label="de synthèse")
    return str(saved)


def _load(out: Path, project: str | None) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], str]:
    audit = _read(out / "audit-results.json")
    daa = _read(out / "daa" / "daa-knowledge.json", out / "daa-knowledge.json")
    dat = _read(out / "dat" / "dat-knowledge.json", out / "dat-knowledge.json")
    return audit, daa, dat, project or (audit.get("metadata") or {}).get("project") or daa.get("project_name") or dat.get("component_name") or out.name


def _guard(text: str, name: str) -> None:
    if contains_unredacted_secret(text):
        raise AuditError(ErrorCode.SECRET_EXPOSURE_BLOCKED, f"Secret détecté dans {name}.")


def write_synthesis(output_dir: str | Path, project: str | None = None, *, news: str = "", url: Callable[[str], str | None] | None = None) -> dict[str, str]:
    """La synthèse d'une page, en HTML pour un téléphone, en Word et en Markdown. ``{}`` si le dossier ne contient aucune analyse."""
    out = Path(output_dir)
    audit, daa, dat, name = _load(out, project)
    if not (audit or daa or dat):
        return {}
    ctx = current_project()
    url = url or (ctx.linker.url if ctx and ctx.linker else lambda _ref: None)
    data = build_synthesis(name, audit, daa, dat, collect_questions(audit, daa, dat), news, folder=out)
    md = render_synthesis(data)
    _guard(md, "synthese.md")
    page = render_synthesis_html(data, url, out / "synthese.html")
    if leak := html_secret_error(page, "synthese.html"):
        raise AuditError(ErrorCode.SECRET_EXPOSURE_BLOCKED, leak)
    (out / "work").mkdir(parents=True, exist_ok=True)
    (out / SYNTHESIS_JSON).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out / "synthese.html").write_text(page, encoding="utf-8")
    (out / "synthese.md").write_text(_linked(md, url), encoding="utf-8")
    refresh_portal_navs(out)
    return {"synthesis_html": str(out / "synthese.html"), "synthesis_md": str(out / "synthese.md"),
            "synthesis_docx": write_front_docx(render_synthesis(data, brief=True), out / "synthese.docx", name, compact=True)}


def synthesis_lines(output_dir: str | Path) -> list[str]:
    """La synthèse en quelques lignes, pour la fin d'une commande : les problèmes, ce qui manque, où lire la suite."""
    data = _read(Path(output_dir) / SYNTHESIS_JSON)
    if not data:
        return []
    plain = [re.sub(r"\*\*", "", x) for x in data["unexamined"]]
    lines = ["", f"{data['problems_title']} :" if data["problems"] else data["no_problem"]]
    for n, p in enumerate(data["problems"], 1):
        lines += [f"  {n}. {p['title']} [{p['severity_label']}, {p['source']}]", f"     Preuve : {p['evidence'].strip('`')}", f"     Correctif : {p['action']}" + (f" Patch : {p['patch']}" if p["patch"] else "")]
    if plain:
        lines += ["Ce qui n'a pas été examiné :", *(f"  - {x}" for x in plain)]
    return [*lines, "", f"À lire d'abord : {Path(output_dir) / 'synthese.html'}"]


def write_dossier_front(output_dir: Path, project: str | None = None) -> dict[str, str]:
    """Écrit la synthèse, ``quoi-de-neuf.md``, ``questions.md``, leurs versions Word et le fichier de réponses à compléter."""
    out = Path(output_dir)
    audit, daa, dat, name = _load(out, project)
    if not (audit or daa or dat):
        return {}
    ctx = current_project()
    found = collect_questions(audit, daa, dat)
    previous = update_state(out, audit, daa, dat)
    diff = compare_dossiers(previous, dossier_facts(audit, daa, dat, __version__)) if previous else None
    if diff is None:
        for old in (out / "quoi-de-neuf.md", out / "quoi-de-neuf.docx"):
            old.unlink(missing_ok=True)
    files = write_synthesis(out, name, news=synthesis_line(diff) if diff else "")
    url = ctx.linker.url if ctx and ctx.linker else lambda _ref: None
    for key, md in (*([("news", render_whats_new(name, diff))] if diff else []),
                    ("questions", render_questions(name, found, [*ctx.answers.problems, *(unused_answers(ctx.answers, daa, dat) if daa and dat else [])] if ctx else ()))):
        stem = {"news": "quoi-de-neuf", "questions": "questions"}[key]
        _guard(md, f"{stem}.md")
        (out / f"{stem}.md").write_text(_linked(md, url), encoding="utf-8")
        files[f"{key}_md"] = str(out / f"{stem}.md")
        files[f"{key}_docx"] = write_front_docx(md, out / f"{stem}.docx", name)
    write_answers_template(out / ANSWERS_FILENAME, [*found["questions"], *found["requirements"]])
    if (out / ANSWERS_FILENAME).is_file():
        files["answers"] = str(out / ANSWERS_FILENAME)
    return files


__all__ = ["build_synthesis", "collect_questions", "render_questions", "render_synthesis", "synthesis_lines", "top_risks", "write_dossier_front", "write_synthesis"]
