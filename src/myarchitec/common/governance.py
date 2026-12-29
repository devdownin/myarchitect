"""Règles de gouvernance partagées : verdict Go/No-Go CAT et significativité du score.

Source unique utilisée par les livrables DOCX, HTML, Markdown et le portail Studio,
afin d'éviter toute divergence de calcul entre les restitutions.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

CAT_GO = "GO CAT"
CAT_GO_WITH_RESERVES = "GO SOUS RÉSERVE CAT"
CAT_UNDETERMINED = "NON STATUABLE CAT"
CAT_NO_GO = "NO-GO CAT"

CatLevel = Literal["ok", "warn", "undetermined", "bad"]

CAT_VERDICT_LEVELS: dict[str, CatLevel] = {
    CAT_GO: "ok",
    CAT_GO_WITH_RESERVES: "warn",
    CAT_UNDETERMINED: "undetermined",
    CAT_NO_GO: "bad",
}

# Couverture minimale (exigences évaluées / exigences applicables) en dessous de laquelle
# le score de maturité n'est pas présenté comme un indicateur fiable.
MIN_SIGNIFICANT_COVERAGE = 0.6


def _field(entry: Any, name: str) -> Any:
    if isinstance(entry, dict):
        return entry.get(name)
    value = getattr(entry, name, None)
    return getattr(value, "value", value)


def _is_active_waiver(entry: Any) -> bool:
    """Retourne True si l'exigence bénéficie d'une dérogation humaine active (non expirée)."""
    hr = entry.get("human_review") if isinstance(entry, dict) else getattr(entry, "human_review", None)
    if hr is None:
        return False
    hr_status = _field(hr, "status")
    if str(hr_status or "").strip().lower() != "waived":
        return False
    exp = _field(hr, "waiver_expires_at")
    if exp is None or str(exp).strip() == "":
        return True
    try:
        exp_date = exp if isinstance(exp, date) else date.fromisoformat(str(exp).strip()[:10])
    except ValueError:
        return False
    return exp_date >= date.today()


def is_open_finding(finding: Any) -> bool:
    """Un constat compte tant qu'il n'est ni contesté en revue, ni couvert par une dérogation encore valable."""
    review = finding.get("human_review") if isinstance(finding, dict) else getattr(finding, "human_review", None)
    status = str(_field(review, "status") or "").strip().lower() if review is not None else ""
    return status != "contested" and not _is_active_waiver(finding)


@dataclass(frozen=True)
class CatVerdict:
    """Verdict de la porte Go/No-Go CAT et ventilation des exigences bloquantes."""

    verdict: str
    level: CatLevel
    entries: list[Any] = field(default_factory=list)
    non_compliant: list[Any] = field(default_factory=list)
    partial: list[Any] = field(default_factory=list)
    not_verifiable: list[Any] = field(default_factory=list)
    waived: list[Any] = field(default_factory=list)


def compute_cat_verdict(compliance_matrix: Iterable[Any]) -> CatVerdict:
    """Calcule le verdict CAT à partir de la matrice (modèles Pydantic ou dictionnaires JSON).

    - `NO-GO CAT` : au moins une exigence bloquante non conforme (hors dérogation active) ;
    - `NON STATUABLE CAT` : au moins une exigence bloquante non vérifiable (preuve manquante :
      on ne peut ni accorder ni refuser le Go), ou aucune exigence bloquante dans le référentiel actif ;
    - `GO SOUS RÉSERVE CAT` : uniquement des écarts partiels sur les exigences bloquantes ;
    - `GO CAT` : toutes les exigences bloquantes sont conformes, non applicables ou sous dérogation active.
    """
    entries = [e for e in compliance_matrix if _field(e, "gate") == "blocking_cat"]
    waived = [e for e in entries if _is_active_waiver(e)]
    waived_ids = {id(e) for e in waived}
    active_entries = [e for e in entries if id(e) not in waived_ids]
    nc = [e for e in active_entries if _field(e, "status") == "non_compliant"]
    partial = [e for e in active_entries if _field(e, "status") == "partially_compliant"]
    nv = [e for e in active_entries if _field(e, "status") == "not_verifiable"]
    if nc:
        verdict = CAT_NO_GO
    elif nv or not entries:  # sans exigence bloquante examinée, rien ne fonde un Go
        verdict = CAT_UNDETERMINED
    elif partial:
        verdict = CAT_GO_WITH_RESERVES
    else:
        verdict = CAT_GO
    return CatVerdict(
        verdict=verdict,
        level=CAT_VERDICT_LEVELS[verdict],
        entries=entries,
        non_compliant=nc,
        partial=partial,
        not_verifiable=nv,
        waived=waived,
    )


def evaluated_coverage(not_verifiable_rate: float, evaluable: int) -> float:
    """Part des exigences applicables réellement évaluées (0.0 si aucune)."""
    if evaluable <= 0:
        return 0.0
    return max(0.0, min(1.0, 1.0 - float(not_verifiable_rate)))


def is_score_significant(not_verifiable_rate: float, evaluable: int) -> bool:
    """Le score n'est significatif que si au moins `MIN_SIGNIFICANT_COVERAGE` des exigences sont évaluées."""
    return evaluable > 0 and evaluated_coverage(not_verifiable_rate, evaluable) >= MIN_SIGNIFICANT_COVERAGE


def format_score(summary: Any) -> tuple[str, str]:
    """Retourne (valeur, libellé) du score de maturité pour une carte KPI.

    Accepte un `AuditSummary` ou son dictionnaire JSON.
    """
    from myarchitec.common.labels import MATURITY_LEVEL_FR
    from myarchitec.common.models import MaturityLevel

    if isinstance(summary, dict):
        mat = summary.get("overall_maturity", {}) or {}
        score = float(mat.get("score_0_100") or 0.0)
        level = MaturityLevel(mat.get("level", "low"))
        nv_rate = float(summary.get("not_verifiable_rate") or 0.0)
        evaluable = int((summary.get("compliance_stats") or {}).get("evaluable") or 0)
    else:
        score = float(summary.overall_maturity.score_0_100)
        level = summary.overall_maturity.level
        nv_rate = float(summary.not_verifiable_rate)
        evaluable = int(summary.compliance_stats.evaluable)
    coverage_pct = evaluated_coverage(nv_rate, evaluable) * 100.0
    if not is_score_significant(nv_rate, evaluable):
        return "N/S", f"Score non significatif (couverture {coverage_pct:.0f} %)"
    return f"{score:.1f}/100", f"Maturité : {MATURITY_LEVEL_FR[level]}"


def cat_counts_text(cat: CatVerdict) -> str:
    base = (
        f"{len(cat.entries)} exigence(s) bloquante(s) CAT — {len(cat.non_compliant)} non conforme(s), "
        f"{len(cat.partial)} partielle(s), {len(cat.not_verifiable)} non vérifiable(s)"
    )
    if cat.waived:
        base += f", {len(cat.waived)} dérogation(s) active(s)"
    return base


__all__: Sequence[str] = (
    "CAT_GO",
    "CAT_GO_WITH_RESERVES",
    "CAT_NO_GO",
    "CAT_UNDETERMINED",
    "CAT_VERDICT_LEVELS",
    "CatVerdict",
    "MIN_SIGNIFICANT_COVERAGE",
    "cat_counts_text",
    "compute_cat_verdict",
    "evaluated_coverage",
    "format_score",
    "is_open_finding",
    "is_score_significant",
)
