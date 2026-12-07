"""Export du plan de remédiation P0–P3 vers Jira CSV, CSV générique ou GitHub Issues Markdown."""

from __future__ import annotations

from collections.abc import Sequence
import csv
import io
from pathlib import Path
from typing import Any, Literal

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.models import Finding, RemediationAction
from myarchitec.common.redaction import contains_unredacted_secret

from .state import _load_audit_results

JIRA_PRIORITY_MAP: dict[str, str] = {
    "P0": "Highest",
    "P1": "High",
    "P2": "Medium",
    "P3": "Low",
}

DEFAULT_EXPORT_NAMES: dict[str, str] = {
    "jira-csv": "remediation-jira.csv",
    "csv": "remediation-plan.csv",
    "github-md": "remediation-issues.md",
}


def _collect_finding_context(
    action: RemediationAction,
    findings_by_id: dict[str, Finding],
) -> tuple[list[str], list[str], list[str]]:
    domains: list[str] = []
    affected: list[str] = []
    summaries: list[str] = []
    for fid in action.related_findings:
        finding = findings_by_id.get(fid)
        if finding is None:
            continue
        if finding.domain and finding.domain not in domains:
            domains.append(finding.domain)
        summaries.append(f"- **{finding.finding_id}** ({finding.severity.value}): {finding.title}")
        for comp in finding.affected_components:
            if comp not in affected:
                affected.append(comp)
        for pr in finding.proofs:
            if pr.path not in affected:
                affected.append(pr.path)
    return domains, affected, summaries


def export_remediation_issues(
    audit_results_path: str | Path,
    output_path: str | Path | None = None,
    fmt: Literal["jira-csv", "csv", "github-md"] = "jira-csv",
    priorities: Sequence[str] | None = None,
    quick_wins_only: bool = False,
) -> dict[str, Any]:
    """Exporte les actions du plan de remédiation vers Jira CSV, CSV ou GitHub Issues Markdown."""
    if fmt not in DEFAULT_EXPORT_NAMES:
        raise AuditError(
            ErrorCode.INVALID_INPUT,
            f"Format d'export non supporté: '{fmt}' (attendus: jira-csv, csv, github-md).",
        )

    results_file, results = _load_audit_results(audit_results_path)
    target = (
        Path(output_path).expanduser().resolve()
        if output_path is not None
        else results_file.parent / DEFAULT_EXPORT_NAMES[fmt]
    )
    target.parent.mkdir(parents=True, exist_ok=True)

    wanted_priorities = (
        {str(p).strip().upper() for p in priorities if str(p).strip()}
        if priorities
        else set()
    )
    actions = list(results.remediation_plan)
    if wanted_priorities:
        actions = [a for a in actions if a.priority.value.upper() in wanted_priorities]
    if quick_wins_only:
        actions = [a for a in actions if a.is_quick_win]
    actions.sort(key=lambda a: (a.priority.value, not a.is_quick_win, a.action_id))

    findings_by_id = {f.finding_id: f for f in results.findings}

    if fmt == "jira-csv":
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(
            [
                "Summary",
                "Issue Type",
                "Priority",
                "Labels",
                "Effort (days)",
                "Description",
                "Acceptance Criteria",
                "Related Findings",
                "Quick Win",
            ]
        )
        for act in actions:
            domains, affected, f_summaries = _collect_finding_context(act, findings_by_id)
            labels = ["architecture-audit", results.metadata.project_slug, act.priority.value.lower()]
            if act.is_quick_win:
                labels.append("quick-win")
            for dom in domains:
                slug_dom = dom.lower().replace(" ", "-").replace("&", "").replace("--", "-").strip("-")
                if slug_dom and slug_dom not in labels:
                    labels.append(slug_dom)
            desc_parts = [f"Action d'audit {act.action_id} ({results.metadata.project})."]
            if f_summaries:
                desc_parts.append("Constats associés :\n" + "\n".join(f_summaries))
            if affected:
                desc_parts.append("Composants / fichiers concernés : " + ", ".join(affected[:15]))
            writer.writerow(
                [
                    f"[{act.action_id}] {act.title}",
                    "Task",
                    JIRA_PRIORITY_MAP.get(act.priority.value, "Medium"),
                    " ".join(labels),
                    f"{act.effort_estimate.min_days:g}-{act.effort_estimate.max_days:g}",
                    "\n\n".join(desc_parts),
                    act.acceptance_criteria,
                    ", ".join(act.related_findings),
                    "Oui" if act.is_quick_win else "Non",
                ]
            )
        content = buf.getvalue()
        encoding = "utf-8-sig"
    elif fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(
            [
                "ID",
                "Priorité",
                "Quick Win",
                "Action",
                "Effort estimé (j)",
                "Constats liés",
                "Dépendances",
                "Critère d'acceptation",
            ]
        )
        for act in actions:
            writer.writerow(
                [
                    act.action_id,
                    act.priority.value,
                    "Oui" if act.is_quick_win else "Non",
                    act.title,
                    f"{act.effort_estimate.min_days:g}-{act.effort_estimate.max_days:g}",
                    ", ".join(act.related_findings),
                    ", ".join(act.dependencies),
                    act.acceptance_criteria,
                ]
            )
        content = buf.getvalue()
        encoding = "utf-8-sig"
    else:
        lines: list[str] = [
            f"# Plan d'actions d'architecture — {results.metadata.project} (`{results.audit_id}`)",
            "",
            f"- **Actions exportées :** {len(actions)} / {len(results.remediation_plan)}",
            "",
        ]
        for act in actions:
            domains, affected, f_summaries = _collect_finding_context(act, findings_by_id)
            labels = [act.priority.value, *domains]
            if act.is_quick_win:
                labels.append("quick-win")
            lines.extend(
                [
                    f"## [{act.action_id}] {act.title}",
                    "",
                    f"- **Priorité :** `{act.priority.value}` · **Quick Win :** {'Oui' if act.is_quick_win else 'Non'} · **Effort estimé :** {act.effort_estimate.min_days:g}–{act.effort_estimate.max_days:g} j",
                    f"- **Labels :** {', '.join(f'`{lbl}`' for lbl in labels)}",
                    f"- **Constats liés :** {', '.join(act.related_findings) or '-'}",
                ]
            )
            if affected:
                lines.append(f"- **Fichiers / composants :** {', '.join(f'`{c}`' for c in affected[:15])}")
            if f_summaries:
                lines.extend(["", "### Contexte", *f_summaries])
            lines.extend(
                [
                    "",
                    "### Critère d'acceptation",
                    f"- [ ] {act.acceptance_criteria or 'À définir'}",
                    "",
                    "---",
                    "",
                ]
            )
        content = "\n".join(lines)
        encoding = "utf-8"

    leaked = contains_unredacted_secret(content)
    if leaked:
        raise AuditError(
            ErrorCode.SECRET_EXPOSURE_BLOCKED,
            f"Secret non masqué détecté lors de l'export des issues: {', '.join(leaked)}.",
        )

    target.write_text(content, encoding=encoding)
    return {
        "output_path": str(target),
        "format": fmt,
        "exported_count": len(actions),
        "total_actions": len(results.remediation_plan),
    }
