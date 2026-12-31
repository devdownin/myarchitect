"""Ce qu'une personne (ou un auditeur) a décidé survit à une nouvelle analyse.

À chaque analyse, l'état produit par l'outil est gardé dans ``work/audit-results.initial.json``. À la suivante, ce qui en
diffère est une saisie : elle est reprise, avec le commit sur lequel elle portait. Puis viennent les réponses de
``myarchitec.answers.yml``, qui l'emportent.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, time, timezone
import json
from pathlib import Path
import re
from typing import Any

from pydantic import ValidationError

from myarchitec.common.answers import Answer, AnswerBook
from myarchitec.common.models import (
    ComplianceEntry,
    ComplianceStatus,
    Confidence,
    Examination,
    Finding,
    FindingProof,
    HumanReview,
    HumanReviewStatus,
    Priority,
    RemediationAction,
    RiskItem,
    Severity,
)

from .examination import still_valid
from .pre_evaluation import CONFORMITY_OUT, REVIEWED_OUT

INITIAL_NAME = "audit-results.initial.json"
_EDITED = ("status", "confidence", "justification", "evidence_refs", "severity", "human_review")
_RULE_RE = re.compile(r"\bLa règle ([A-Z][A-Z0-9-]+) ne se déclenche plus")
_STATUS_FR = {"compliant": "conforme", "partially_compliant": "partiellement conforme", "non_compliant": "non conforme",
              "not_applicable": "non applicable", "not_verifiable": "non vérifiable"}
_PRIORITY = {Severity.CRITICAL: Priority.P0, Severity.HIGH: Priority.P1, Severity.MEDIUM: Priority.P2}


def _load(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def finding_key(f: dict[str, Any]) -> tuple[str, tuple[str, ...]]:
    """Identité d'un constat d'une analyse à l'autre : les numéros ``F-AUTO-*`` et les comptes changent, pas le reste."""
    rule = _RULE_RE.search(str(f.get("acceptance_criteria")))
    if rule and rule[1].startswith("AST-"):  # le titre décrit l'occurrence quand il n'y en a qu'une
        return rule[1], tuple(sorted(f.get("related_requirements") or []))
    title = re.sub(r"\b\d+ (?=occurrence)", "", str(f.get("title")))
    return title, tuple(sorted(f.get("related_requirements") or []))


def _touched(review: dict[str, Any] | None) -> bool:
    return bool(review) and (review.get("status") not in (None, "pending") or bool(review.get("comment")))


def _changed(item: dict[str, Any], before: dict[str, Any] | None, fields: Sequence[str]) -> bool:
    if before is None:
        return item.get("origin") in ("auditor", "human") or _touched(item.get("human_review"))
    return any(item.get(f) != before.get(f) for f in fields)


def carry_previous(out: Path, project_slug: str, matrix: list[ComplianceEntry], findings: list[Finding],
                   root: Path | None = None) -> tuple[list[ComplianceEntry], list[Finding], list[RiskItem], list[RemediationAction], list[str]]:
    """Reprend les saisies de l'audit précédent du même projet. Retourne aussi les notes à publier dans les limites."""
    old = _load(out / "audit-results.json")
    if old is None or (old.get("metadata") or {}).get("project_slug") != project_slug:
        return matrix, findings, [], [], []
    initial = _load(out / "work" / INITIAL_NAME) or {}
    if initial.get("audit_id") != old.get("audit_id"):
        initial = {}
    meta = old["metadata"]
    origin = f"audit {old.get('audit_id')}" + (f", commit {str(meta['commit'])[:8]}" if meta.get("commit") else "")
    first_f = {f["finding_id"]: f for f in initial.get("findings") or []}
    first_r = {e["req_id"]: e for e in initial.get("compliance_matrix") or []}
    # Venu de ``myarchitec.answers.yml`` : ce fichier fait foi, une réponse retirée ne doit pas revenir par ici.
    declared: dict[str, Any] = initial.get("declared") or {}
    notes: list[str] = []

    # Constats : la revue d'un constat automatique le suit ; un constat ajouté par l'auditeur est repris entier.
    now_by_key = {finding_key(f.model_dump(mode="json")): i for i, f in enumerate(findings)}
    out_f = list(findings)
    ids: dict[str, str] = {}
    lost: list[str] = []
    reviewed = added = 0
    used = {f.finding_id for f in findings}
    expired = 0
    for f in old.get("findings") or []:
        if declared.get(f["finding_id"]) == f:
            continue
        at = now_by_key.get(finding_key(f))
        auto = f.get("origin") in ("deterministic", "tool")
        if at is not None:
            ids[f["finding_id"]] = out_f[at].finding_id
            if f.get("examination"):
                if root is not None and still_valid(f["examination"], root):
                    out_f[at] = out_f[at].model_copy(update={"examination": Examination.model_validate(f["examination"])})
                else:
                    expired += 1
            if _touched(f.get("human_review")):
                out_f[at] = out_f[at].model_copy(update={"human_review": HumanReview.model_validate(f["human_review"])})
                reviewed += 1
            elif not auto or _changed(f, first_f.get(f["finding_id"]), ("severity", "impact", "recommendation", "observation", "priority")):
                keep = {k: f[k] for k in ("severity", "confidence", "impact", "recommendation", "priority", "acceptance_criteria", "origin")}
                out_f[at] = Finding.model_validate({**out_f[at].model_dump(mode="json"), **keep})
                reviewed += 1
        elif not auto:
            fid = f["finding_id"]
            while fid in used:
                fid = f"{fid}-R"
            used.add(fid)
            ids[f["finding_id"]] = fid
            out_f.append(Finding.model_validate({**f, "finding_id": fid}))
            added += 1
        elif _touched(f.get("human_review")):
            lost.append(f["title"].removeprefix("[Indice automatique] "))
    if lost:
        notes.append(f"{len(lost)} constat(s) déjà revu(s) ne se déclenchent plus : {', '.join(lost[:5])}{'…' if len(lost) > 5 else ''}.")

    for e in old.get("compliance_matrix") or []:
        if e.get("examination"):
            at = next((i for i, m in enumerate(matrix) if m.req_id == e["req_id"]), None)
            if at is not None and root is not None and still_valid(e["examination"], root):
                matrix[at] = matrix[at].model_copy(update={"examination": Examination.model_validate(e["examination"])})
            else:
                expired += 1
    if expired:
        notes.append(f"{expired} relecture(s) par un LLM non reprise(s) : le code relu a changé.")

    out_m: list[ComplianceEntry] = []
    previous = {e["req_id"]: e for e in old.get("compliance_matrix") or []}
    taken = 0
    for entry in matrix:
        prev = previous.get(entry.req_id)
        if prev is None or declared.get(entry.req_id) == prev or not (prev.get("origin") in ("auditor", "human") or _changed(prev, first_r.get(entry.req_id), _EDITED)):
            out_m.append(entry)
            continue
        if prev.get("origin") == "deterministic" and str(prev.get("justification")).startswith((REVIEWED_OUT, CONFORMITY_OUT)):
            # Effet recalculé après la reprise des revues : le figer cacherait un nouveau constat sur la même exigence.
            if _touched(prev.get("human_review")):
                entry = entry.model_copy(update={"human_review": HumanReview.model_validate(prev["human_review"])})
                taken += 1
            out_m.append(entry)
            continue
        data = entry.model_dump(mode="json")
        data.update({k: prev[k] for k in (*_EDITED, "origin") if k in prev})
        data["finding_ids"] = list(dict.fromkeys([ids[i] for i in prev.get("finding_ids") or [] if i in ids]))
        if data["status"] in ("partially_compliant", "non_compliant") and not data["finding_ids"]:
            notes.append(f"{entry.req_id} : le constat qui motivait « {_STATUS_FR[data['status']]} » a disparu ; l'exigence est à réévaluer.")
            out_m.append(entry)
            continue
        try:
            out_m.append(ComplianceEntry.model_validate(data))
            taken += 1
        except ValidationError:
            out_m.append(entry)
            notes.append(f"{entry.req_id} : la saisie précédente n'est plus valide et n'a pas été reprise.")

    def linked(items: Any) -> list[str]:
        return [ids[i] for i in items or [] if i in ids]

    risks = [RiskItem.model_validate({**r, "related_findings": linked(r.get("related_findings"))}) for r in old.get("risks") or [] if r.get("origin") != "deterministic"]
    plan = [RemediationAction.model_validate({**a, "related_findings": linked(a.get("related_findings"))}) for a in old.get("remediation_plan") or [] if a.get("origin") != "deterministic"]
    parts = [f"{n} {label}" for n, label in ((taken, "exigence(s)"), (reviewed + added, "constat(s)"), (len(risks), "risque(s)"),
                                             (len(plan), "action(s)")) if n]
    if parts:
        notes.insert(0, f"Saisies reprises de l'{origin} : {', '.join(parts)}. À revoir si le code concerné a changé.")
    return out_m, out_f, risks, plan, notes


def save_initial_state(path: Path, audit_id: str, tool: tuple[Sequence[ComplianceEntry], Sequence[Finding]],
                       before: tuple[Sequence[ComplianceEntry], Sequence[Finding]], after: dict[str, Any]) -> None:
    """Garde l'état de l'outil et ce que les réponses versionnées ont ajouté, pour reconnaître les saisies à la prochaine analyse.

    ``before`` est l'état juste avant les réponses, ``after`` le JSON publié.
    """
    old = {**{e.req_id: e.model_dump(mode="json") for e in before[0]}, **{f.finding_id: f.model_dump(mode="json") for f in before[1]}}
    published = {**{e["req_id"]: e for e in after["compliance_matrix"]}, **{f["finding_id"]: f for f in after["findings"]}}
    payload = {"audit_id": audit_id, "compliance_matrix": [e.model_dump(mode="json") for e in tool[0]],
               "findings": [f.model_dump(mode="json") for f in tool[1]],
               "declared": {k: v for k, v in published.items() if old.get(k) != v}}
    path.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")


def _review(a: Answer, status: HumanReviewStatus) -> HumanReview:
    waived = status == HumanReviewStatus.WAIVED
    return HumanReview(status=status, reviewer=a.author, reviewed_at=datetime.combine(a.date, time(), timezone.utc),
                       comment=None if waived else a.answer, waiver_reason=a.answer if waived else None,
                       waiver_expires_at=a.expires if waived else None)


def apply_audit_answers(book: AnswerBook, matrix: list[ComplianceEntry], findings: list[Finding],
                        ) -> tuple[list[ComplianceEntry], list[Finding], list[str]]:
    """Applique les réponses qui portent sur une exigence ou une règle. Une déclaration n'efface pas une preuve du code."""
    notes: list[str] = []
    out_m, out_f = list(matrix), list(findings)
    known = {e.req_id for e in matrix}
    rules: dict[str, list[int]] = {}
    for i, f in enumerate(findings):
        if f.origin == "deterministic" and (m := _RULE_RE.search(f.acceptance_criteria)):
            rules.setdefault(m[1], []).append(i)
    for i, entry in enumerate(out_m):
        a = book.get(entry.req_id)
        if a is None or not a.status:
            continue
        where = f" (`{a.ref}`)" + (" ; réponse ancienne, à reconfirmer" if a.stale else "")
        if a.status == "waived":
            out_m[i] = entry.model_copy(update={"human_review": _review(a, HumanReviewStatus.WAIVED)})
            continue
        if a.status not in _STATUS_FR:
            notes.append(f"`{a.ref}` : le statut `{a.status}` ne s'applique pas à une exigence.")
            continue
        seen = entry.status != ComplianceStatus.NOT_VERIFIABLE and entry.origin == "deterministic"
        if seen and a.status != entry.status.value and not a.override:
            notes.append(f"{entry.req_id} : {a.author} déclare « {_STATUS_FR[a.status]} », le code montre « {_STATUS_FR[entry.status.value]} ». "
                         "Le constat du code est gardé (`override: true` pour l'assumer).")
            continue
        data = entry.model_dump(mode="json")
        said = f"Déclaré par {a.author} le {a.date.isoformat()} : {a.answer}" + (f" Référence : {a.evidence}." if a.evidence else "") + where
        if seen and a.status != entry.status.value:
            said += f". L'outil avait relevé « {_STATUS_FR[entry.status.value]} » : {entry.justification}"
        fids = list(entry.finding_ids)
        if a.status in ("partially_compliant", "non_compliant") and not fids:
            path, _, line = a.ref.rpartition(":")
            fid = f"F-DECL-{entry.req_id}"
            severity = Severity.HIGH if entry.severity == Severity.CRITICAL else entry.severity
            out_f.append(Finding(
                finding_id=fid, title=f"Écart déclaré : {entry.requirement}", domain=entry.domain, severity=severity,
                confidence=Confidence.MEDIUM, status=a.status, related_requirements=[entry.req_id], observation=said,
                proofs=[FindingProof(path=path, start_line=int(line), end_line=int(line), excerpt=a.answer[:400])],
                impact="Écart reconnu par l'équipe, non mesuré par l'outil.", recommendation="Définir une action et une échéance.",
                priority=_PRIORITY.get(severity, Priority.P3), acceptance_criteria=f"L'exigence {entry.req_id} est satisfaite et la réponse mise à jour.",
                origin="human"))
            fids = [fid]
        data.update(status=a.status, confidence=Confidence.LOW.value if a.stale else Confidence.MEDIUM.value, justification=said,
                    finding_ids=fids if a.status in ("partially_compliant", "non_compliant") else [], origin="human",
                    human_review=_review(a, HumanReviewStatus.VALIDATED).model_dump(mode="json"))
        out_m[i] = ComplianceEntry.model_validate(data)
    for key, a in book.answers.items():
        if key in known or not a.status:
            continue
        if key not in rules:
            book.problems.append(f"`{a.ref}` : `{key}` ne correspond à aucune exigence du référentiel ni à aucune règle déclenchée.")
        elif a.status not in ("validated", "contested", "waived"):
            notes.append(f"`{a.ref}` : le statut `{a.status}` ne s'applique pas à une règle automatique.")
        else:
            for i in rules[key]:
                out_f[i] = out_f[i].model_copy(update={"human_review": _review(a, HumanReviewStatus(a.status))})
    return out_m, out_f, notes


__all__ = ["INITIAL_NAME", "apply_audit_answers", "carry_previous", "finding_key", "save_initial_state"]
