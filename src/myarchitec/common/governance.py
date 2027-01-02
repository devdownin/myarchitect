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


def _review_status(entry: Any) -> str:
    review = entry.get("human_review") if isinstance(entry, dict) else getattr(entry, "human_review", None)
    return str(_field(review, "status") or "").strip().lower() if review is not None else ""


def _waiver_end(entry: Any) -> str:
    review = entry.get("human_review") if isinstance(entry, dict) else getattr(entry, "human_review", None)
    return str(_field(review, "waiver_expires_at") or "").strip()[:10] if review is not None else ""


def is_open_finding(finding: Any) -> bool:
    """Un constat compte tant qu'il n'est ni contesté en revue, ni couvert par une dérogation encore valable."""
    review = finding.get("human_review") if isinstance(finding, dict) else getattr(finding, "human_review", None)
    status = str(_field(review, "status") or "").strip().lower() if review is not None else ""
    return status != "contested" and not _is_active_waiver(finding)


def is_unconfirmed_hint(item: Any) -> bool:
    """« Partiel » posé par l'outil et que personne n'a confirmé : un indice relevé, pas un écart établi."""
    return _field(item, "status") == "partially_compliant" and _field(item, "origin") == "deterministic" and _review_status(item) in ("", "pending")


def partial_text(items: Iterable[Any]) -> str:
    """Compte des exigences « partielles » : les indices à vérifier à part des écarts partiels confirmés."""
    partial = [i for i in items if _field(i, "status") == "partially_compliant"]
    hints = sum(map(is_unconfirmed_hint, partial))
    said = [f"{hints} avec un indice à vérifier"] if hints or not partial else []
    return ", ".join([*said, *([f"{len(partial) - hints} partiellement conforme(s)"] if len(partial) > hints else [])])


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
    # Conformités posées par l'outil et pas encore relues par une personne.
    unconfirmed: list[Any] = field(default_factory=list)
    # Dérogations actives sans date de fin : elles ne se terminent jamais d'elles-mêmes.
    undated: list[Any] = field(default_factory=list)
    # Dérogations dont la date est passée : l'exigence compte de nouveau avec son statut.
    expired: list[Any] = field(default_factory=list)

    def reserves(self) -> list[tuple[list[Any], str, str]]:
        """Motifs de réserve non vides : exigences, libellé au singulier, libellé au pluriel."""
        hints = [e for e in self.partial if is_unconfirmed_hint(e)]
        return [r for r in ((hints, "avec un indice à vérifier", "avec un indice à vérifier"),
                            ([e for e in self.partial if not is_unconfirmed_hint(e)], "en partie satisfaite", "en partie satisfaites"),
                            (self.unconfirmed, "conforme d'après l'outil, à confirmer", "conformes d'après l'outil, à confirmer"),
                            (self.undated, "sous dérogation sans date de fin", "sous dérogation sans date de fin")) if r[0]]


def compute_cat_verdict(compliance_matrix: Iterable[Any]) -> CatVerdict:
    """Calcule le verdict CAT à partir de la matrice (modèles Pydantic ou dictionnaires JSON).

    - `NO-GO CAT` : au moins une exigence bloquante non conforme (hors dérogation active) ;
    - `NON STATUABLE CAT` : au moins une exigence bloquante non vérifiable (preuve manquante :
      on ne peut ni accorder ni refuser le Go), ou aucune exigence bloquante dans le référentiel actif ;
    - `GO SOUS RÉSERVE CAT` : il ne reste que des écarts partiels, des conformités posées par l'outil qu'aucune personne
      n'a confirmées, ou des dérogations sans date de fin ;
    - `GO CAT` : toutes les exigences bloquantes sont conformes, non applicables ou sous dérogation active et datée.
    """
    entries = [e for e in compliance_matrix if _field(e, "gate") == "blocking_cat"]
    waived = [e for e in entries if _is_active_waiver(e)]
    waived_ids = {id(e) for e in waived}
    active_entries = [e for e in entries if id(e) not in waived_ids]
    nc = [e for e in active_entries if _field(e, "status") == "non_compliant"]
    partial = [e for e in active_entries if _field(e, "status") == "partially_compliant"]
    nv = [e for e in active_entries if _field(e, "status") == "not_verifiable"]
    unconfirmed = [e for e in active_entries if _field(e, "status") == "compliant" and _field(e, "origin") == "deterministic"
                   and _review_status(e) in ("", "pending")]
    undated = [e for e in waived if not _waiver_end(e)]
    expired = [e for e in active_entries if _review_status(e) == "waived"]
    if nc:
        verdict = CAT_NO_GO
    elif nv or not entries:  # sans exigence bloquante examinée, rien ne fonde un Go
        verdict = CAT_UNDETERMINED
    elif partial or unconfirmed or undated:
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
        unconfirmed=unconfirmed,
        undated=undated,
        expired=expired,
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


def linked_score(audit_data: dict[str, Any]) -> str:
    """Le score d'un audit cité dans un autre document : la même règle que dans l'audit, qui le tait sous le seuil."""
    summary = audit_data.get("summary") or {}
    if (summary.get("overall_maturity") or {}).get("score_0_100") is None:
        return "sans score"
    value, label = format_score(summary)
    return label[:1].lower() + label[1:] if value == "N/S" else f"score `{value}`"


def cat_counts_text(cat: CatVerdict) -> str:
    base = (
        f"{len(cat.entries)} exigence(s) bloquante(s) CAT — {len(cat.non_compliant)} non conforme(s), "
        f"{partial_text(cat.partial)}, {len(cat.not_verifiable)} non vérifiable(s)"
    )
    if cat.waived:
        base += f", {len(cat.waived)} dérogation(s) active(s)"
        if cat.undated:
            base += f" dont {len(cat.undated)} sans date de fin"
    if cat.expired:
        base += f", {len(cat.expired)} dérogation(s) expirée(s)"
    if cat.unconfirmed:
        base += f", {len(cat.unconfirmed)} conformité(s) automatique(s) à confirmer"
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
