"""Règles de gouvernance partagées : verdict Go/No-Go CAT et significativité du score.

Source unique utilisée par les livrables DOCX, HTML, Markdown et le portail Studio,
afin d'éviter toute divergence de calcul entre les restitutions.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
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


@dataclass(frozen=True)
class CatVerdict:
    """Verdict de la porte Go/No-Go CAT et ventilation des exigences bloquantes."""

    verdict: str
    level: CatLevel
    entries: list[Any] = field(default_factory=list)
    non_compliant: list[Any] = field(default_factory=list)
    partial: list[Any] = field(default_factory=list)
    not_verifiable: list[Any] = field(default_factory=list)


def compute_cat_verdict(compliance_matrix: Iterable[Any]) -> CatVerdict:
    """Calcule le verdict CAT à partir de la matrice (modèles Pydantic ou dictionnaires JSON).

    - `NO-GO CAT` : au moins une exigence bloquante non conforme ;
    - `NON STATUABLE CAT` : au moins une exigence bloquante non vérifiable (preuve manquante :
      on ne peut ni accorder ni refuser le Go) ;
    - `GO SOUS RÉSERVE CAT` : uniquement des écarts partiels sur les exigences bloquantes ;
    - `GO CAT` : toutes les exigences bloquantes sont conformes ou non applicables.
    """
    entries = [e for e in compliance_matrix if _field(e, "gate") == "blocking_cat"]
    nc = [e for e in entries if _field(e, "status") == "non_compliant"]
    partial = [e for e in entries if _field(e, "status") == "partially_compliant"]
    nv = [e for e in entries if _field(e, "status") == "not_verifiable"]
    if nc:
        verdict = CAT_NO_GO
    elif nv:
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
    return (
        f"{len(cat.entries)} exigence(s) bloquante(s) CAT — {len(cat.non_compliant)} non conforme(s), "
        f"{len(cat.partial)} partielle(s), {len(cat.not_verifiable)} non vérifiable(s)"
    )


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
    "is_score_significant",
)
