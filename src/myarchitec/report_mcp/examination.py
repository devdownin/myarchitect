"""Instruction de l'audit par un LLM : que relire, comment chercher ce qui contredit, et ce que cela donne dans ce code.

L'analyse statique propose des constats à partir de règles générales. Ici l'agent relit chacun d'eux, cherche ce qui
l'infirmerait, puis explique le problème dans le code du projet. L'outil contrôle les citations et fait lui-même les
recherches. Une relecture ne change ni criticité, ni score, ni verdict : elle prépare la décision d'une personne.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from pathlib import Path
import re
from typing import Any

from pydantic import ValidationError

from myarchitec.common.code_notes import MIN_QUOTE, passages, quoted
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.labels import SEVERITY_FR
from myarchitec.common.models import AuditResults, ComplianceEntry, ComplianceStatus, Examination, ExaminationSearch, Finding, HumanReviewStatus, Severity
from myarchitec.common.pagination import paginate_items
from myarchitec.common.redaction import contains_unredacted_secret
from myarchitec.common.workspace import IsolatedWorkspace, resolve_source
from myarchitec.repo_mcp.reading_plan import count_terms, source_reader, whole_span

from .remediation_guide import rule_theme
from .requirements import all_requirements
from .state import _load_audit_results, _save_with_recalculated_summary

VERDICT_FR = {"confirmed": "Confirmé", "nuanced": "Nuancé", "refuted": "Écarté", "nothing_found": "Rien trouvé"}
MIN_TEXT = 40
_RANK = {Severity.CRITICAL: 0, Severity.HIGH: 1, Severity.MEDIUM: 2, Severity.LOW: 3, Severity.INFO: 4}
_GATES = ("blocking_cat", "recommended", "advisory")
_GRAVE = (Severity.CRITICAL, Severity.HIGH)
_FIELDS = {"id", "verdict", "why", "scenario", "fix", "evidence", "quote", "counter_terms", "counter", "proposed_severity"}

# Thème du constat -> ce qui le contredirait. Une relecture qui ne cherche que des confirmations en trouve toujours.
COUNTER = {
    "secrets": "Est-ce une vraie valeur ou un exemple ? Est-elle remplacée au déploiement (variable, coffre) ? Sert-elle seulement en local ?",
    "intrusion": "Un filtre, un proxy, un port séparé ou un profil protège-t-il déjà cet accès ? Le réglage s'applique-t-il hors du développement ?",
    "tiers": "La version est-elle fixée ailleurs (verrou, miroir, politique d'organisation) ? Le composant part-il vraiment en production ?",
    "conteneurs": "Le réglage vient-il d'un autre manifeste, d'une surcouche Helm ou Kustomize, ou d'une politique du cluster ? Ce fichier sert-il en production ?",
    "rgpd": "La donnée est-elle personnelle ? Est-elle masquée ou chiffrée avant ce point ?",
    "cascade": "Un délai, une reprise ou un disjoncteur est-il posé plus haut, dans le client ou la configuration ?",
    "messages": "La configuration ou le conteneur d'écoute gère-t-il déjà l'erreur, la reprise ou les doublons ?",
    "donnees": "Un outil de migration, un autre profil ou un appel transactionnel plus haut couvre-t-il ce cas ?",
    "lenteur": "Quel est le volume réel ? Une pagination, un cache ou une jointure explicite limite-t-il déjà la charge ?",
    "obsolescence": "La version lue est-elle celle qui s'exécute ? Un support étendu est-il souscrit ?",
    "evolution": "Est-ce un choix assumé et borné à cet endroit ? Des tests ou une interface en limitent-ils l'effet ?",
    "diagnostic": "L'erreur est-elle tracée ou relancée plus haut ? L'ignorer est-il voulu, et commenté ?",
    "accessibilite": "L'élément est-il décoratif, ou un texte voisin joue-t-il déjà ce rôle ?",
}
_COUNTER_DEFAULT = "Qu'est-ce qui, ailleurs dans le code ou la configuration, rendrait ce constat faux ou sans effet ?"


def _title(text: str) -> str:
    return text.removeprefix("[Indice automatique] ")


def _spans(f: Finding) -> list[str]:
    return [f"{p.path}:{p.start_line}" + (f"-{p.end_line}" if p.end_line and p.end_line != p.start_line else "") if p.start_line else p.path for p in f.proofs]


def _open_finding(f: Finding) -> bool:
    return f.origin in ("deterministic", "tool") and f.examination is None and f.human_review.status == HumanReviewStatus.PENDING


def _open_requirement(c: ComplianceEntry) -> bool:
    return c.status == ComplianceStatus.NOT_VERIFIABLE and c.origin == "deterministic" and c.examination is None and c.human_review.status == HumanReviewStatus.PENDING


def examination_stats(results: AuditResults) -> dict[str, int]:
    """Ce qui a été relu, pour que le rapport ne laisse pas croire à une instruction complète."""
    candidates = [f for f in results.findings if f.origin in ("deterministic", "tool")]
    done = [f.examination.verdict for f in candidates if f.examination]
    return {"findings": len(candidates), "examined": len(done), **{v: done.count(v) for v in ("confirmed", "nuanced", "refuted")},
            "searched_requirements": sum(1 for c in results.compliance_matrix if c.examination)}


def examination_sentence(results: AuditResults) -> str:
    """La part relue, en une phrase. Vide tant que personne n'a relu : le rapport sans LLM ne change pas."""
    s = examination_stats(results)
    if not s["examined"] and not s["searched_requirements"]:
        return ""
    parts = [f"{s[k]} {label}" for k, label in (("confirmed", "confirmé(s)"), ("nuanced", "nuancé(s)"), ("refuted", "écarté(s)")) if s[k]]
    text = f"Un LLM a relu {s['examined']} des {s['findings']} constats automatiques dans le code" + (f" : {', '.join(parts)}." if parts else ".")
    if s["searched_requirements"]:
        text += f" Il a cherché sans succès la preuve de {s['searched_requirements']} exigence(s)."
    return text + " Ses avis ne changent ni le score ni les verdicts ; une personne doit les valider."


def _merged(spans: list[str]) -> list[str]:
    """Réunit les passages qui se recouvrent dans un même fichier : le même code n'est lu qu'une fois."""
    whole = [s for s in spans if ":" not in s]
    found: dict[str, list[list[int]]] = {}
    for span in spans:
        path, sep, lines = span.rpartition(":")
        if sep:
            first, _, last = lines.partition("-")
            found.setdefault(path, []).append([int(first), int(last or first)])
    out = list(dict.fromkeys(whole))
    for path, ranges in found.items():
        kept: list[list[int]] = []
        for first, last in sorted(ranges):
            if kept and first <= kept[-1][1] + 1:
                kept[-1][1] = max(kept[-1][1], last)
            else:
                kept.append([first, last])
        out += [f"{path}:{a}-{b}" if a != b else f"{path}:{a}" for a, b in kept]
    return out


def build_audit_plan(audit_results_path: str | Path, source_path: str | Path, *, ref: str | None = None, limit: int = 5, cursor: str | None = None) -> dict[str, Any]:
    """Constats à relire et exigences à prouver, ceux qui pèsent le plus d'abord."""
    _, results = _load_audit_results(audit_results_path)
    catalog = all_requirements()
    findings = sorted((f for f in results.findings if _open_finding(f)), key=lambda f: (_RANK[f.severity], f.finding_id))
    needs = sorted((c for c in results.compliance_matrix if _open_requirement(c)), key=lambda c: (_GATES.index(c.gate), _RANK[c.severity], c.req_id))
    # Un manque de preuve bloquant pèse plus qu'un constat mineur.
    rows: list[Finding | ComplianceEntry] = [f for f in findings if f.severity in _GRAVE]
    rows += [c for c in needs if c.gate == "blocking_cat"]
    rows += [f for f in findings if f.severity not in _GRAVE]
    rows += [c for c in needs if c.gate != "blocking_cat"]
    page = paginate_items(rows, cursor=cursor, limit=min(max(1, limit), 20))
    items: list[dict[str, Any]] = []
    with IsolatedWorkspace(resolve_source(source_path, ref=ref)) as root:
        for x in page["items"]:
            if isinstance(x, Finding):
                read = [whole_span(root, s) if ":" in s else s for s in _spans(x)[:6]]
                items.append({"id": x.finding_id, "kind": "finding", "severity": x.severity.value, "title": _title(x.title), "observation": x.observation,
                              "occurrences": x.occurrences or len(x.proofs), "read": _merged(read),
                              "question": "Ce constat est-il vrai dans ce code, et quel effet a-t-il ici ?",
                              "look_for_the_opposite": COUNTER.get(rule_theme(x), _COUNTER_DEFAULT), "counter_check_required": x.severity in _GRAVE})
            else:
                known = catalog.get(x.req_id)
                items.append({"id": x.req_id, "kind": "requirement", "gate": x.gate, "severity": x.severity.value, "title": x.requirement,
                              "criteria": known.acceptance_criteria if known else [], "expected_evidence": known.expected_evidence if known else [],
                              "applicability": known.applicability if known else "",
                              "question": "Le code ou la configuration en apporte-t-il la preuve, ou montre-t-il le contraire ?"})
    stats = examination_stats(results)
    return {
        "progress": {"findings_examined": f"{stats['examined']}/{stats['findings']}", "findings_left": len(findings), "requirements_left": len(needs),
                     "blocking_left": sum(c.gate == "blocking_cat" for c in needs)},
        "how": {
            "finding": "Lire `read`, chercher avec `search_code` ce qui répond à `look_for_the_opposite`, puis `record_examination`. "
                       "`why`, `scenario` et `fix` parlent de ce code : noms, valeurs, conséquences réelles. Un texte général est inutile, le rapport l'a déjà.",
            "requirement": "Preuve trouvée : `set_compliance_status`, avec un constat si elle est négative. Rien trouvé après une vraie recherche : `record_examination`, "
                           "verdict `nothing_found`, avec les textes cherchés. Une absence ne prouve pas une non-conformité.",
        },
        "next": items, "total": page["total"], "next_cursor": page["next_cursor"],
    }


def _said(raw: dict[str, Any], field: str, *, required: bool) -> str:
    text = " ".join(str(raw.get(field) or "").split())
    if (required or text) and len(text) < MIN_TEXT:
        raise ValueError(f"`{field}` : {MIN_TEXT} caractères au moins, propres à ce code")
    if len(text) > 900:
        raise ValueError(f"`{field}` : 900 caractères au plus")
    return text


def _norm(text: str) -> str:
    return re.sub(r"\W+", " ", text).casefold().strip()


def _examine(raw: dict[str, Any], target: Finding | ComplianceEntry, root: Path, examiner: str) -> Examination:
    read = source_reader(root)
    verdict = str(raw.get("verdict") or "")
    finding = target if isinstance(target, Finding) else None
    allowed = ("confirmed", "nuanced", "refuted") if finding else ("nothing_found",)
    if verdict not in allowed:
        raise ValueError(f"`verdict` attendu : {', '.join(allowed)}" + ("" if finding else " ; une preuve trouvée s'enregistre par `set_compliance_status`"))
    if finding is None and isinstance(target, ComplianceEntry) and target.status != ComplianceStatus.NOT_VERIFIABLE:
        raise ValueError("cette exigence a déjà un statut")
    why = _said(raw, "why", required=finding is not None)
    scenario = _said(raw, "scenario", required=verdict == "confirmed")
    fix = _said(raw, "fix", required=verdict in ("confirmed", "nuanced"))
    grave = finding is not None and finding.severity in _GRAVE
    must_search = grave or verdict != "confirmed"
    counter = _said(raw, "counter", required=must_search)
    given = raw.get("counter_terms") or []
    if not isinstance(given, list) or not all(isinstance(t, str) and 2 <= len(t.strip()) <= 120 for t in given) or len(given) > 10:
        raise ValueError("`counter_terms` : 10 textes au plus, de 2 à 120 caractères")
    terms = list(dict.fromkeys(t.strip() for t in given))
    if must_search and len(terms) < 2:
        raise ValueError("`counter_terms` : au moins 2 textes à chercher, qui contrediraient ce constat" if finding else "`counter_terms` : au moins 2 textes cherchés comme preuve")
    if finding and any(text and _norm(text) in (_norm(finding.impact), _norm(finding.recommendation)) for text in (why, scenario, fix)):
        raise ValueError("ce texte est celui du catalogue : dire ce que le constat signifie dans ce code")
    severity = None
    if verdict == "nuanced" and finding:
        try:
            severity = Severity(str(raw.get("proposed_severity") or ""))
        except ValueError as exc:
            raise ValueError("`proposed_severity` est obligatoire pour `nuanced` : critical, high, medium, low ou info") from exc
        if severity == finding.severity:
            raise ValueError("`proposed_severity` est celle du constat : utiliser `confirmed`")
    refs = raw.get("evidence") or []
    if not isinstance(refs, list) or not all(isinstance(r, str) for r in refs) or len(refs) > 8 or (finding and not refs):
        raise ValueError("`evidence` : de 1 à 8 passages `chemin:début-fin`")
    found = passages(refs, read)
    quote = " ".join(str(raw.get("quote") or "").split())
    if refs:
        if len(quote) < MIN_QUOTE or not quoted(quote, [text for _r, _d, text in found]):
            raise ValueError("`quote` ne se trouve pas dans les lignes citées : copier le texte exact")
    if leak := contains_unredacted_secret(" ".join([why, scenario, fix, counter, *terms])):
        raise ValueError(f"secret en clair ({', '.join(leak)}) : le décrire sans le citer")
    counts = count_terms(root, terms)
    return Examination(
        verdict=verdict, why=why, scenario=scenario, fix=fix, counter=counter, searches=[ExaminationSearch(term=t, matches=n) for t, n in counts.items()],
        evidence=[r for r, _d, _t in found], digests=[d for _r, d, _t in found], proofs_read=_proofs_read(finding, [r for r, _d, _t in found]) if finding else 0,
        proposed_severity=severity, examiner=" ".join(examiner.split())[:80], examined_on=date.today())


def _range(ref: str) -> tuple[str, int, int]:
    path, _, lines = ref.rpartition(":")
    first, _, last = lines.partition("-")
    return path, int(first), int(last or first)


def _proofs_read(f: Finding, refs: Sequence[str]) -> int:
    seen = [_range(r) for r in refs]
    # Une preuve à la ligne 1 porte sur tout le fichier (un réglage absent n'a pas de ligne).
    return sum(any(p.path == path and (p.start_line in (None, 1) or first <= p.start_line <= last) for path, first, last in seen) for p in f.proofs)


def record_examinations(audit_results_path: str | Path, source_path: str | Path, examinations: Sequence[dict[str, Any]], *, examiner: str = "",
                        ref: str | None = None) -> dict[str, Any]:
    """Enregistre des relectures contrôlées ; un refus dit quoi corriger et n'arrête pas les autres."""
    if not 1 <= len(examinations) <= 20:
        raise AuditError(ErrorCode.INVALID_INPUT, "`examinations` attend de 1 à 20 relectures par appel.")
    target, results = _load_audit_results(audit_results_path)
    accepted, refused = [], []
    with IsolatedWorkspace(resolve_source(source_path, ref=ref)) as root:
        for raw in examinations:
            key = str(raw.get("id") or "") if isinstance(raw, dict) else ""
            try:
                if not isinstance(raw, dict) or set(raw) - _FIELDS:
                    raise ValueError(f"champs attendus : {', '.join(sorted(_FIELDS))}")
                item: Finding | ComplianceEntry | None = next((f for f in results.findings if f.finding_id == key), None) or next(
                    (c for c in results.compliance_matrix if c.req_id == key), None)
                if item is None:
                    raise ValueError("ni un constat ni une exigence de cet audit")
                item.examination = _examine(raw, item, Path(root), examiner)
                accepted.append(key)
            except ValidationError as exc:
                refused.append({"id": key, "reason": exc.errors()[0]["msg"]})
            except ValueError as exc:
                refused.append({"id": key, "reason": str(exc)})
    if accepted:
        _save_with_recalculated_summary(target, results)
    stats = examination_stats(results)
    left = sum(map(_open_finding, results.findings)) + sum(map(_open_requirement, results.compliance_matrix))
    return {"accepted": accepted, "refused": refused, "progress": stats, "left": left,
            "next_step": "Continuer avec `get_audit_plan`." if left else "Tout est instruit : `validate_audit_results`, puis `generate_audit_report`."}


def still_valid(raw: dict[str, Any], root: Path) -> bool:
    """Une relecture ne survit à une nouvelle analyse que si le code relu et le résultat des recherches n'ont pas bougé."""
    try:
        e = Examination.model_validate(raw)
        if [d for _r, d, _t in passages(e.evidence, source_reader(root))] != e.digests:
            return False
    except ValueError:
        return False
    return count_terms(root, [s.term for s in e.searches]) == {s.term: s.matches for s in e.searches} if e.searches else True


def _search_text(e: Examination) -> str:
    return ", ".join(f"« {s.term} » ({s.matches or 'aucun'} résultat{'s' if s.matches > 1 else ''})" for s in e.searches)


def examination_rows(e: Examination, proofs: int = 0) -> list[tuple[str, str]]:
    """``(libellé, texte)`` d'une relecture, dans l'ordre où on la lit."""
    head = VERDICT_FR[e.verdict]
    if e.proposed_severity:
        head += f", criticité proposée : {SEVERITY_FR[e.proposed_severity].lower()}"
    if proofs > 1 and e.verdict != "nothing_found":
        head += f" ({e.proofs_read} preuve{'s' if e.proofs_read > 1 else ''} relue{'s' if e.proofs_read > 1 else ''} sur {proofs})"
    who = f"LLM{f' {e.examiner}' if e.examiner else ''}" + (f", {e.examined_on.isoformat()}" if e.examined_on else "")
    rows = [("Relecture", f"{head}. {who}, à valider par une personne.")]
    rows += [(label, text) for label, text in (("Dans ce code", e.why), ("Ce qui peut arriver", e.scenario), ("Correction ici", e.fix), ("Contre-lecture", e.counter)) if text]
    if e.searches:
        rows.append(("Textes cherchés", _search_text(e) + "."))
    if e.evidence:
        rows.append(("Code relu", ", ".join(f"`{r}`" for r in e.evidence)))
    return rows


def search_sentence(c: ComplianceEntry) -> str:
    """Ce qu'un LLM a cherché pour une exigence restée sans preuve : une absence documentée vaut mieux qu'un « non vérifiable »."""
    e = c.examination
    return f"Recherche par un LLM, sans résultat probant : {e.counter} Textes cherchés : {_search_text(e)}." if e and c.status == ComplianceStatus.NOT_VERIFIABLE else ""


def examination_text(e: Examination | None, proofs: int = 0) -> str:
    return "\n".join(f"{label} : {text}" for label, text in examination_rows(e, proofs)) if e else ""


__all__ = ["VERDICT_FR", "build_audit_plan", "examination_rows", "examination_sentence", "examination_stats", "examination_text", "record_examinations", "search_sentence", "still_valid"]
