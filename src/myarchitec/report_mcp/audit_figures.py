"""Ce que disent les figures d'audit : titre, sous-titre et lignes, communs à l'image Word et au tableau de bord HTML."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from myarchitec.common.governance import format_score, is_score_significant
from myarchitec.common.labels import SEVERITY_FR
from myarchitec.common.models import AuditResults, ComplianceEntry, ComplianceStatus, RemediationAction, RiskItem, Severity

from .docx_theme import clean_md_inline
from .remediation_guide import RISK_NAMES

_WORDS = ("Aucune", "Une", "Deux", "Trois", "Quatre", "Cinq", "Six", "Sept", "Huit", "Neuf", "Dix")
_ORDER = (ComplianceStatus.NON_COMPLIANT, ComplianceStatus.PARTIALLY_COMPLIANT, ComplianceStatus.COMPLIANT,
          ComplianceStatus.NOT_VERIFIABLE, ComplianceStatus.NOT_APPLICABLE)
STATUS_WORDS = {
    ComplianceStatus.COMPLIANT: "Conforme",
    ComplianceStatus.PARTIALLY_COMPLIANT: "Partielle",
    ComplianceStatus.NON_COMPLIANT: "Non conforme",
    ComplianceStatus.NOT_VERIFIABLE: "À instruire",
    ComplianceStatus.NOT_APPLICABLE: "Sans objet",
}
RISK_LEVELS = (Severity.LOW, Severity.MEDIUM, Severity.HIGH, Severity.CRITICAL)
MAX_ACTIONS = 15
MAX_HOTSPOTS = 8


def number(value: float) -> str:
    return f"{value:.1f}".removesuffix(".0").replace(".", ",")


def days(low: float, high: float) -> str:
    return f"{number(low)} j" if low == high else f"{number(low)} à {number(high)} j"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n > 1 else ''}"


# --- Conformité --------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class DomainRow:
    domain: str
    entries: tuple[ComplianceEntry, ...]
    change: float | None = None  # points gagnés ou perdus depuis l'audit de référence

    @property
    def detail(self) -> str:
        counts = Counter(e.status for e in self.entries)
        return ", ".join(f"{counts[s]} {STATUS_WORDS[s].lower()}" for s in _ORDER if counts[s])

    @property
    def change_text(self) -> str:
        return "" if not self.change else f"{'+' if self.change > 0 else '−'}{number(abs(self.change))} pts"


@dataclass(frozen=True)
class ComplianceView:
    title: str
    subtitle: str
    groups: tuple[tuple[str, tuple[DomainRow, ...]], ...]  # domaines où au moins une exigence est évaluée
    waiting: tuple[tuple[str, tuple[DomainRow, ...]], ...]  # domaines sans rien d'évalué : cités, pas dessinés
    statuses: tuple[ComplianceStatus, ...]


def domain_scores(results: AuditResults) -> dict[str, float]:
    points: dict[str, float] = defaultdict(float)
    weights: dict[str, float] = defaultdict(float)
    scale = {ComplianceStatus.COMPLIANT: 100.0, ComplianceStatus.PARTIALLY_COMPLIANT: 50.0, ComplianceStatus.NON_COMPLIANT: 0.0}
    for entry in results.compliance_matrix:
        if entry.status in scale:
            w = float(getattr(entry, "weight", 1.0) or 1.0)
            points[entry.domain] += w * scale[entry.status]
            weights[entry.domain] += w
    return {d: round(points[d] / weights[d], 1) for d in sorted(weights) if weights[d] > 0}


def compliance_view(results: AuditResults, baseline: AuditResults | None = None) -> ComplianceView:
    scores, before = domain_scores(results), domain_scores(baseline) if baseline else {}
    by_domain: dict[str, list[ComplianceEntry]] = defaultdict(list)
    for entry in results.compliance_matrix:
        by_domain[entry.domain].append(entry)

    gaps: list[DomainRow] = []
    good: list[DomainRow] = []
    waiting: list[DomainRow] = []
    without: list[DomainRow] = []
    for domain in sorted(by_domain, key=str.casefold):
        entries = tuple(sorted(by_domain[domain], key=lambda e: _ORDER.index(e.status)))
        change = scores[domain] - before[domain] if domain in scores and domain in before else None
        row, found = DomainRow(domain, entries, change), {e.status for e in entries}
        if found & {ComplianceStatus.NON_COMPLIANT, ComplianceStatus.PARTIALLY_COMPLIANT}:
            gaps.append(row)
        elif ComplianceStatus.COMPLIANT in found:
            good.append(row)
        else:
            (waiting if ComplianceStatus.NOT_VERIFIABLE in found else without).append(row)
    gaps.sort(key=lambda r: scores[r.domain])

    counts = Counter(e.status for e in results.compliance_matrix)
    compliant = counts[ComplianceStatus.COMPLIANT]
    evaluated = compliant + counts[ComplianceStatus.PARTIALLY_COMPLIANT] + counts[ComplianceStatus.NON_COMPLIANT]
    total = len(results.compliance_matrix) - counts[ComplianceStatus.NOT_APPLICABLE]
    if not evaluated:
        title = f"Aucune exigence évaluée sur {total}" if total else "Aucune exigence dans le périmètre"
    else:
        title = f"{_plural(evaluated, 'exigence')} évaluée{'s' if evaluated > 1 else ''} sur {total}, dont "
        title += f"{_plural(compliant, 'conforme')}" if compliant else "aucune conforme"
    subtitle = "Une case par exigence"
    if is_score_significant(results.summary.not_verifiable_rate, results.summary.compliance_stats.evaluable):
        value, level = format_score(results.summary)
        subtitle += f" · score {value.replace('.', ',')}, {level[0].lower()}{level[1:].lower()}"
        if results.summary.overall_maturity.capped_by_critical_finding:
            subtitle += ", plafonné par un constat critique"
    if baseline and any(r.change for r in [*gaps, *good]):
        subtitle += f" · écart avec l'audit du {baseline.metadata.audit_date:%d/%m/%Y}"
    drawn = {e.status for r in [*gaps, *good] for e in r.entries}
    return ComplianceView(
        title, subtitle,
        tuple((label, tuple(rows)) for label, rows in (("À compléter", gaps), ("Conformes sur ce qui est évalué", good)) if rows),
        tuple((label, tuple(rows)) for label, rows in (("Rien d'évalué", waiting), ("Sans objet", without)) if rows),
        tuple(s for s in reversed(_ORDER[:3]) if s in drawn) + tuple(s for s in _ORDER[3:] if s in drawn),
    )


# --- Feuille de route --------------------------------------------------------------------------------------

@dataclass(frozen=True)
class RoadmapView:
    title: str
    subtitle: str
    groups: tuple[tuple[str, tuple[RemediationAction, ...]], ...]
    scale: float
    hidden: int


def action_title(action: RemediationAction) -> str:
    return clean_md_inline(action.title) + (", gain rapide" if action.is_quick_win else "")


def roadmap_view(results: AuditResults, priorities: set[str] | None = None) -> RoadmapView | None:
    actions = sorted((a for a in results.remediation_plan if not priorities or a.priority.value in priorities),
                     key=lambda a: (a.priority.value, not a.is_quick_win, a.action_id))
    if not actions:
        return None
    first = actions[0].priority.value
    urgent = [a.effort_estimate for a in actions if a.priority.value == first]
    low, high, n = sum(e.min_days for e in urgent), sum(e.max_days for e in urgent), len(urgent)
    effort = f"de {number(low)} à {number(high)} jours" if low != high else f"{number(low)} jour{'s' if low >= 2 else ''}"
    title = f"{_WORDS[n] if n < len(_WORDS) else n} action{'s' if n > 1 else ''} {first}, {effort}{' en tout' if n > 1 else ''}"
    shown = actions[:MAX_ACTIONS]
    scale = max(a.effort_estimate.max_days for a in shown)
    groups: dict[str, list[RemediationAction]] = defaultdict(list)
    for a in shown:
        groups[a.priority.value].append(a)
    return RoadmapView(title, f"Effort estimé en jours-homme, échelle de 0 à {number(scale)}",
                       tuple((f"{p}, à traiter d'abord" if p == first and len(groups) > 1 else p, tuple(rows)) for p, rows in groups.items()),
                       scale, len(actions) - len(shown))


# --- Risques -----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class RiskView:
    title: str
    subtitle: str
    cells: dict[tuple[int, int], tuple[RiskItem, ...]]  # (probabilité, impact), de faible à critique
    unnamed: tuple[RiskItem, ...]  # désignés par leur code : la figure donne leur texte dessous


def risk_name(risk: RiskItem) -> str:
    return RISK_NAMES.get(risk.risk_id.removeprefix("R-").lower(), risk.risk_id)


def risk_view(results: AuditResults) -> RiskView | None:
    if not results.risks:
        return None
    cells: dict[tuple[int, int], list[RiskItem]] = defaultdict(list)
    for risk in results.risks:
        cells[(_level(risk.likelihood), _level(risk.impact))].append(risk)
    n, total = sum(_level(r.level) >= 2 for r in results.risks), len(results.risks)
    title = (f"{_plural(n, 'risque')} élevé{'s' if n > 1 else ''} ou critique{'s' if n > 1 else ''} sur {total}" if n
             else f"{_plural(total, 'risque')}, aucun élevé ni critique")
    return RiskView(title, "Probabilité et impact estimés de chaque risque", {k: tuple(v) for k, v in cells.items()},
                    tuple(r for r in results.risks if risk_name(r) == r.risk_id))


def _level(severity: Severity) -> int:
    return RISK_LEVELS.index(severity) if severity in RISK_LEVELS else 0


def level_word(index: int) -> str:
    return SEVERITY_FR[RISK_LEVELS[index]].capitalize()


# --- Constats ----------------------------------------------------------------------------------------------

def findings_view(results: AuditResults) -> tuple[str, tuple[tuple[str, str, int], ...]]:
    """Titre, puis (clé, libellé, nombre) par criticité ; « information » seulement si elle sert."""
    by = results.summary.findings_by_severity
    rows = [("critical", "Critique", by.critical), ("high", "Élevée", by.high), ("medium", "Moyenne", by.medium), ("low", "Faible", by.low)]
    if by.info:
        rows.append(("info", "Information", by.info))
    total = sum(n for _k, _l, n in rows)
    if not total:
        return "Aucun constat ouvert", tuple(rows)
    top = by.critical + by.high
    words = ("critique" if not by.high else "élevé" if not by.critical else "critique{0} ou élevé").format("s" if top > 1 else "")
    return (f"{_plural(total, 'constat')}, dont {top} {words}{'s' if top > 1 else ''}" if top
            else f"{_plural(total, 'constat')}, aucun critique ni élevé"), tuple(rows)


# --- Points chauds -----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Hotspot:
    name: str
    path: str
    score: float
    detail: str


@dataclass(frozen=True)
class HotspotView:
    title: str
    subtitle: str
    rows: tuple[Hotspot, ...]


def hotspot_view(items: Sequence[dict[str, Any]]) -> HotspotView | None:
    if not items:
        return None
    top = sorted(items, key=lambda i: -float(i["debt_risk_score"]))[:MAX_HOTSPOTS]
    stems = Counter(PurePosixPath(i["path"]).stem for i in top)
    # Le même nombre de modifications partout ne classe rien : clone sans historique, le plus souvent.
    history = len({int(i["git_touches"]) for i in items}) > 1
    rows = []
    for i in top:
        path, alerts, lines, touches = PurePosixPath(i["path"]), int(i["total_alerts"]), int(i["lines"]), int(i["git_touches"])
        name = path.stem if stems[path.stem] == 1 or path.parent.name == "" else f"{path.parent.name}/{path.stem}"
        parts = [_plural(alerts, "alerte") if alerts else "aucune alerte", f"complexité {int(i['max_complexity'])}", _plural(lines, "ligne")]
        if history:
            parts.append(_plural(touches, "modification"))
        rows.append(Hotspot(name, str(path), float(i["debt_risk_score"]), ", ".join(parts)))
    return HotspotView(f"{rows[0].name} est le premier fichier à reprendre",
                       "Score de risque de dette, échelle de 0 à 100" + ("" if history else " · sans historique Git exploitable"), tuple(rows))
