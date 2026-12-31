"""Génération du rapport Word (.docx) enrichi, de `architecture-overview.md` et `audit-dashboard.html`."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
import json
import re
from pathlib import Path
from typing import Any, Literal

from docx import Document
from docx.enum.section import WD_ORIENT

from myarchitec.common.application_story import folder_story, story_sections
from myarchitec.common.code_notes import DOCUMENT_KINDS, KIND_TITLES, CodeNote, folder_notes, notes_banner, render_notes
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.governance import compute_cat_verdict, format_score, is_score_significant, is_unconfirmed_hint, partial_text
from myarchitec.common.labels import (
    CONFIDENCE_FR,
    HINT_FR,
    HUMAN_REVIEW_FR,
    INFO_LEVEL_FR,
    MATURITY_LEVEL_FR,
    SEVERITY_FR,
    compliance_label,
    display_finding_title,
    finding_label,
    review_with_origin,
)
from myarchitec.common.models import AuditResults, ComplianceStatus, Finding, HumanReviewStatus, Severity
from myarchitec.common.redaction import contains_unredacted_secret, redact_text
from myarchitec.common.workspace import prepare_output_dir

from .audit_figures import compliance_view, findings_view, risk_view, roadmap_view
from .charts import generate_all_charts
from .docx_theme import (
    add_callout_box as _add_callout_box,
    add_code_block as _add_code_block,
    add_cover_page as _add_cover_page,
    add_kpi_cards as _add_kpi_cards,
    add_rich_runs as _add_rich_runs,
    clean_md_inline as _clean_md_inline,
    convert_docx_to_pdf,
    embed_picture as _embed_picture,
    ensure_a4_section as _ensure_a4_section,
    ensure_orientation as _ensure_orientation,
    is_landscape_active as _is_landscape_active,
    populate_toc as _populate_toc,
    safe_save_docx as _safe_save_docx,
    set_header_text as _set_header_text,
    switch_orientation as _switch_orientation,
    verify_docx_no_secrets,
    add_styled_table as _theme_add_styled_table,
)
from .evidence import get_evidence
from myarchitec.repo_mcp.frontend import commercial_line
from myarchitec.repo_mcp.kafka_flow import KAFKA_FLOW_TITLE, kafka_client_tables, kafka_events_table, kafka_flow_table, load_kafka_flow

from .html_dashboard import build_html_dashboard
from .examination import examination_rows, examination_sentence, search_sentence
from .remediation_guide import proposals_note
from .template_builder import build_default_template, default_template_path
from .validator import validate_results


def _add_styled_table(
    doc: Document,
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    semantic_cols: set[int] | None = None,
) -> None:
    _theme_add_styled_table(
        doc,
        headers,
        rows,
        semantic_cols=semantic_cols,
        landscape=_is_landscape_active(doc),
        rich_inline=True,
    )


def _load_diagrams(output_dir: Path) -> tuple[list[Path], list[Path]]:
    diagrams_dir = output_dir / "evidence" / "diagrams"
    if not diagrams_dir.exists():
        return [], []
    pngs = sorted(diagrams_dir.glob("*.png"))
    mmds = sorted(diagrams_dir.glob("*.mmd"))
    return pngs, mmds


def _add_rich_paragraph(
    doc: Document,
    text: str,
    *,
    style: str | None = None,
    font_size: float = 9.6,
) -> None:
    p = doc.add_paragraph(style=style) if style else doc.add_paragraph()
    _add_rich_runs(p, text, font_size=font_size)


def _friendly_diagram_title(stem: str) -> str:
    low = stem.lower()
    if low == "context":
        return "Diagramme de contexte (C4)"
    if low == "containers":
        return "Vue conteneurs & modules (C4)"
    if low == "dependency-graph":
        return "Graphe des dépendances internes"
    if low == "kafka-flow":
        return KAFKA_FLOW_TITLE
    if low == "kafka-flow-detail":
        return "Flux Kafka détaillé (tous les topics)"
    if low.startswith("sequence-"):
        return f"Diagramme de séquence — {stem[len('sequence-'):]}"
    return f"Diagramme — {stem}"


def _maturity_sentence(summary: Any, level_fr: str) -> str:
    """Phrase de maturité : masque le score lorsqu'il n'est pas significatif (couverture insuffisante)."""
    mat = summary.overall_maturity
    if not is_score_significant(summary.not_verifiable_rate, summary.compliance_stats.evaluable):
        _, label = format_score(summary)
        return f"Maturité globale : {label} — score non publié"
    return f"Maturité globale : {level_fr} ({mat.score_0_100}/100)"


_SEV_RANK: dict[Severity, int] = {
    Severity.CRITICAL: 0,
    Severity.HIGH: 1,
    Severity.MEDIUM: 2,
    Severity.LOW: 3,
    Severity.INFO: 4,
}


def _sorted_risks(results: AuditResults) -> list[Any]:
    return sorted(
        results.risks,
        key=lambda r: (_SEV_RANK[r.level], _SEV_RANK[r.impact], _SEV_RANK[r.likelihood], r.risk_id),
    )


def _sorted_findings(results: AuditResults) -> list[Any]:
    return sorted(
        results.findings,
        key=lambda f: (_SEV_RANK[f.severity], f.priority.value, f.finding_id),
    )


def _add_note(doc: Any, text: str) -> None:
    if text:
        doc.add_paragraph(text)


def _format_human_review_cell(hr: Any, origin: str) -> str:
    base = review_with_origin(HUMAN_REVIEW_FR[hr.status], origin)
    if hr.status == HumanReviewStatus.PENDING:
        return base
    extras: list[str] = []
    if hr.reviewer:
        extras.append(hr.reviewer)
    if hr.waiver_reason:
        exp = f" (exp. {hr.waiver_expires_at.isoformat()})" if hr.waiver_expires_at else ""
        extras.append(f"motif : {hr.waiver_reason}{exp}")
    elif hr.comment:
        extras.append(hr.comment[:120])
    return f"{base} — {' · '.join(extras)}" if extras else base


_EVIDENCE_TYPE_FR: dict[str, str] = {
    "source_reference": "Référence code",
    "tool_result": "Résultat d'outil",
    "config_excerpt": "Configuration",
    "document_excerpt": "Document",
    "diagram": "Diagramme",
}

_CAT_STATUS_ORDER: dict[ComplianceStatus, int] = {
    ComplianceStatus.NON_COMPLIANT: 0,
    ComplianceStatus.NOT_VERIFIABLE: 1,
    ComplianceStatus.PARTIALLY_COMPLIANT: 2,
    ComplianceStatus.COMPLIANT: 3,
    ComplianceStatus.NOT_APPLICABLE: 4,
}


def _effort_summary_rows(actions: Sequence[Any]) -> list[list[str]]:
    rows: list[list[str]] = []
    tot_min = 0.0
    tot_max = 0.0
    tot_qw = 0
    for prio in ("P0", "P1", "P2", "P3"):
        grp = [a for a in actions if a.priority.value == prio]
        if not grp:
            continue
        mn = sum(float(a.effort_estimate.min_days) for a in grp)
        mx = sum(float(a.effort_estimate.max_days) for a in grp)
        qw = sum(1 for a in grp if a.is_quick_win)
        tot_min += mn
        tot_max += mx
        tot_qw += qw
        rows.append([prio, str(len(grp)), str(qw), f"{mn:g}–{mx:g} j-h"])
    if rows:
        rows.append(["Total", str(len(actions)), str(tot_qw), f"{tot_min:g}–{tot_max:g} j-h"])
    return rows


_DEPLOYMENT_FR = {"kubernetes_manifest": "manifeste Kubernetes", "helm_chart": "charte Helm", "docker_compose": "Docker Compose",
                  "dockerfile": "Dockerfile", "kustomize": "Kustomize", "terraform": "Terraform"}


def _repository_label(location: str) -> str:
    """Un chemin local n'a de sens que sur le poste qui a lancé l'analyse : seul le nom du dossier est imprimé."""
    raw = str(location or "-")
    return raw if "://" in raw or raw.startswith("git@") else re.split(r"[\\/]", raw.rstrip("\\/"))[-1] or raw


def _fmt_deployment(items: Sequence[Any]) -> str:
    kinds = Counter(str(x.get("kind") or x.get("name") or "-") if isinstance(x, dict) else str(x) for x in items)
    return ", ".join(_DEPLOYMENT_FR.get(k, k) + (f" ({n} fichiers)" if n > 1 else "") for k, n in kinds.items()) or "Non détecté"


def _key_dependencies(items: Sequence[Any]) -> list[Any]:
    """Une ligne par dépendance : la même bibliothèque revient dans chaque module."""
    seen: dict[str, Any] = {}
    for x in items:
        seen.setdefault(str(x.get("name") or x.get("artifact_id") or x) if isinstance(x, dict) else str(x), x)
    return list(seen.values())


def _fmt_inventory_items(items: Sequence[Any], *, limit: int = 20) -> str:
    formatted: list[str] = []
    for x in list(items)[:limit]:
        if isinstance(x, dict):
            name = str(x.get("name") or x.get("artifact_id") or x.get("kind") or x.get("path") or "-").strip()
            ver = str(x.get("version") or "").strip()
            formatted.append(f"{name} ({ver})" if ver else name)
        else:
            formatted.append(str(x))
    if not formatted:
        return "Non détecté"
    extra = f" (+{len(items) - limit} autres)" if len(items) > limit else ""
    return ", ".join(formatted) + extra


def _compute_cat_verdict(results: AuditResults) -> tuple[str, list[Any], list[Any], list[Any], list[Any]]:
    cat = compute_cat_verdict(results.compliance_matrix)
    return cat.verdict, cat.entries, cat.non_compliant, cat.partial, cat.not_verifiable


def _cat_pending(results: AuditResults) -> str:
    cat = compute_cat_verdict(results.compliance_matrix)
    return "".join(f", {len(entries)} {text}" for entries, text in (
        (cat.unconfirmed, "conforme(s) d'après l'outil à confirmer"), (cat.undated, "dérogation(s) sans date de fin"),
        (cat.expired, "dérogation(s) expirée(s)")) if entries)


def _build_executive_narrative(results: AuditResults, display_project: str) -> str:
    """Récit exécutif pédagogique en 3 paragraphes (verdict, couverture hors code, effort/priorités)."""
    summary = results.summary
    mat = summary.overall_maturity
    stats = summary.compliance_stats
    fbs = summary.findings_by_severity
    level_fr = MATURITY_LEVEL_FR[mat.level]
    cat_verdict, cat_entries, cat_nc, cat_partial, cat_nv = _compute_cat_verdict(results)
    score_sig = is_score_significant(summary.not_verifiable_rate, stats.evaluable)

    # Paragraphe 1 — Verdict & causes concrètes
    indicative_note = (
        " (score indicatif car plus de 25 % des exigences restent hors périmètre du code source)"
        if (mat.is_indicative and score_sig)
        else ""
    )
    capped_note = (
        " ; le niveau est par ailleurs plafonné à Moyenne tant qu'au moins un constat Critique reste ouvert"
        if mat.capped_by_critical_finding
        else ""
    )
    if cat_entries:
        if cat_verdict == "GO CAT":
            cat_explain = (
                f"En Comité d'Architecture Technique (CAT), le verdict est {cat_verdict} : "
                f"les {len(cat_entries)} exigences bloquantes sont satisfaites."
            )
        else:
            reasons: list[str] = []
            if cat_nc:
                reasons.append(f"{len(cat_nc)} non conforme(s)")
            if cat_nv:
                reasons.append(f"{len(cat_nv)} non vérifiable(s) dans le code seul")
            if cat_partial:
                reasons.append(partial_text(cat_partial))
            cat = compute_cat_verdict(results.compliance_matrix)
            if cat.unconfirmed:
                reasons.append(f"{len(cat.unconfirmed)} conforme(s) d'après l'outil mais à confirmer par une personne")
            if cat.undated:
                reasons.append(f"{len(cat.undated)} sous dérogation sans date de fin")
            cat_explain = (
                f"En Comité d'Architecture Technique (CAT), le verdict est {cat_verdict} : "
                f"sur {len(cat_entries)} exigence(s) bloquante(s), {', '.join(reasons)} empêche(nt) "
                "d'accorder un feu vert sans action préalable."
            )
    else:
        cat_explain = f"Verdict du Comité d'Architecture Technique (CAT) : {cat_verdict}."

    top_issues = [
        f"{f.finding_id} ({display_finding_title(f.title)})"
        for f in _sorted_findings(results)
        if f.severity in (Severity.CRITICAL, Severity.HIGH)
    ][:3]
    issues_txt = (
        f" Les sujets prioritaires qui motivent cette appréciation concernent notamment : {'; '.join(top_issues)}."
        if top_issues
        else " Aucun constat Critique ou Élevé n'a été relevé sur le périmètre analysé."
    )
    p1 = f"L'audit de « {display_project} » conclut à une {_maturity_sentence(summary, level_fr).lower()}{indicative_note}{capped_note}. {cat_explain}{issues_txt}"

    # Paragraphe 2 — Couverture factuelle & distinction hors code
    applicable = max(0, stats.total - stats.not_applicable)
    nv_pct = summary.not_verifiable_rate * 100.0
    p2 = (
        f"Sur les {applicable} exigence(s) applicable(s) du référentiel, {stats.evaluable} ont pu être évaluées "
        f"directement sur preuves dans le code source ({stats.compliant} conforme(s), "
        f"{partial_text(results.compliance_matrix)} et {stats.non_compliant} non conforme(s)). "
        f"Les {stats.not_verifiable} exigence(s) restante(s) ({nv_pct:.1f} %) sont classées « non vérifiables » : "
        "il ne s'agit pas de défauts du code, mais d'éléments d'exploitation ou de gouvernance situés hors dépôt "
        "(sauvegardes, PRA, politiques d'exploitation, déploiement) à instruire lors de la revue d'équipe."
    )

    # Paragraphe 3 — Effort global & gains rapides
    if results.remediation_plan:
        tot_min = sum(float(a.effort_estimate.min_days) for a in results.remediation_plan)
        tot_max = sum(float(a.effort_estimate.max_days) for a in results.remediation_plan)
        p0_actions = [a for a in results.remediation_plan if a.priority.value == "P0"]
        qw_count = sum(1 for a in results.remediation_plan if a.is_quick_win)
        p0_txt = ""
        if p0_actions:
            p0_min = sum(float(a.effort_estimate.min_days) for a in p0_actions)
            p0_max = sum(float(a.effort_estimate.max_days) for a in p0_actions)
            p0_txt = f", dont {p0_min:g}–{p0_max:g} j-h pour les {len(p0_actions)} action(s) immédiate(s) P0"
        p3 = (
            f"La feuille de route de remédiation regroupe {len(results.remediation_plan)} action(s) pour un effort "
            f"global estimé à {tot_min:g}–{tot_max:g} jours-homme{p0_txt}. "
            f"{qw_count} « Quick Win(s) » (fort impact pour un effort réduit) permettent de sécuriser rapidement "
            "les points les plus exposés avant d'engager les chantiers structurels."
        )
    else:
        p3 = (
            f"L'audit recense {len(results.findings)} constat(s) ({fbs.critical} critique(s), {fbs.high} élevé(s), "
            f"{fbs.medium} moyen(s)) à prioriser avec l'équipe technique."
        )

    return f"{p1}\n\n{p2}\n\n{p3}"


def _build_reading_guide_text() -> str:
    """Guide de lecture synthétique permettant à tout lecteur d'interpréter les indicateurs."""
    return "\n".join(
        [
            "• **Score de maturité (0–100)** : moyenne pondérée des exigences évaluées (Conforme = 100 %, Partiel = 50 %, Non conforme = 0 %), plafonnée à « Moyenne » tant qu'un constat Critique reste ouvert.",
            "• **Verdict CAT (Comité d'Architecture Technique)** : porte de validation Go / No-Go calculée sur les exigences marquées [CAT] ; une seule exigence bloquante non conforme donne un NO-GO CAT ; une exigence bloquante sans preuve donne « NON STATUABLE CAT » : la preuve reste à fournir ; une conformité posée par l'outil et non confirmée, ou une dérogation sans date de fin, donne un GO SOUS RÉSERVE CAT.",
            "• **Non vérifiable ≠ Non conforme** : signale qu'aucune preuve n'existe dans le code source (ex. sauvegardes, PRA, déploiement, SLO) ; ces points sont regroupés dans la section « À instruire ».",
            "• **Priorités P0 à P3 & Quick Wins** : P0 = urgence critique, P1 = consolidation court terme, P2 = industrialisation moyen terme, P3 = amélioration continue. Un Quick Win offre un gain de sécurité ou de fiabilité rapide pour un faible effort.",
        ]
    )


def _build_tech_stack_narrative(results: AuditResults, display_project: str) -> str:
    """Phrase pédagogique résumant la pile technique observée avant le tableau d'inventaire."""
    inv = results.inventory
    langs = ", ".join(
        f"{x.get('name')} ({x.get('files', '?')} fichiers)" if isinstance(x, dict) else str(x)
        for x in inv.languages[:3]
    )
    fws = ", ".join(x.get("name", str(x)) if isinstance(x, dict) else str(x) for x in inv.frameworks[:4])
    ds = ", ".join(x.get("name", str(x)) if isinstance(x, dict) else str(x) for x in inv.datastores[:4])
    brk = ", ".join(x.get("name", str(x)) if isinstance(x, dict) else str(x) for x in inv.brokers[:3])
    parts = [f"Le composant « {display_project} » s'appuie principalement sur {langs or 'une pile non détectée'}"]
    if fws:
        parts.append(f"avec les frameworks {fws}")
    if ds:
        parts.append(f", utilise {ds} pour la persistance ou le cache")
    if brk:
        parts.append(f" et s'intègre de manière asynchrone via {brk}")
    return " ".join(parts).replace(" ,", ",") + ". Le tableau ci-dessous récapitule l'inventaire complet détecté dans le dépôt."


def _build_pillar_syntheses(results: AuditResults) -> list[tuple[str, str, list[Any]]]:
    """Construit 3 sous-bilans pédagogiques (Sécurité, Résilience, Exploitabilité) pour la Section 6."""
    pillars = [
        (
            "Sécurité applicative, secrets & chaîne logicielle",
            ("sécurité", "securite", "security", "rgpd", "gdpr", "supply chain", "nis2"),
            {"security", "gdpr", "rgpd", "supply-chain", "nis2"},
            "Ce pilier évalue la protection des accès, la gestion des secrets et certificats, le durcissement des conteneurs et la sécurité de la chaîne CI/CD.",
        ),
        (
            "Résilience, messaging & données",
            ("résilience", "resilience", "messaging", "données", "donnees", "perf", "reliability"),
            {"resilience", "reliability", "messaging", "performance"},
            "Ce pilier examine la capacité du service à absorber les pannes (timeouts, retries bornés, DLQ, arrêt gracieux) sans perte de données ni blocage.",
        ),
        (
            "Exploitabilité, observabilité & exploitation SRE",
            ("observabilité", "observabilite", "observability", "sre", "exploitation", "ops", "batch", "legacy"),
            {"observability", "ops", "sre"},
            "Ce pilier mesure la visibilité opérationnelle en production (logs structurés, métriques, traces distribuées, sondes de santé et supervision).",
        ),
    ]
    req_tags_by_id = {c.req_id: {t.lower() for t in c.tags} for c in results.compliance_matrix}
    out: list[tuple[str, str, list[Any]]] = []
    for title, dom_kws, tags_set, intro in pillars:
        reqs = [
            c for c in results.compliance_matrix
            if any(kw in c.domain.lower() for kw in dom_kws) or bool({t.lower() for t in c.tags} & tags_set)
        ]
        fnds = [
            f for f in _sorted_findings(results)
            if any(kw in f.domain.lower() for kw in dom_kws)
            or any(req_tags_by_id.get(rid, set()) & tags_set for rid in f.related_requirements)
        ]
        n_ok = sum(1 for c in reqs if c.status == ComplianceStatus.COMPLIANT)
        n_nc = sum(1 for c in reqs if c.status == ComplianceStatus.NON_COMPLIANT)
        n_nv = sum(1 for c in reqs if c.status == ComplianceStatus.NOT_VERIFIABLE)
        n_crit_hi = sum(1 for f in fnds if f.severity in (Severity.CRITICAL, Severity.HIGH))
        summary_txt = (
            f"{intro} Sur ce pilier ({len(reqs)} exigences), on relève {n_ok} conforme(s), "
            f"{partial_text(reqs)}, {n_nc} non conforme(s) et {n_nv} hors périmètre code. "
            + (
                f"{n_crit_hi} constat(s) Critique/Élevé nécessitent une action prioritaire (détail et preuves en Section 8)."
                if n_crit_hi
                else "Aucun constat Critique ou Élevé n'est ouvert sur ce pilier."
            )
        )
        out.append((title, summary_txt, fnds))
    return out


def _roadmap_alt(results: AuditResults) -> str:
    view = roadmap_view(results)
    return view.title if view else "Feuille de route"


def _risk_alt(results: AuditResults) -> str:
    view = risk_view(results)
    return view.title if view else "Matrice des risques"


def _discovered_hotspots(out: Path) -> list[dict[str, Any]]:
    """Fichiers à risque relevés par la pré-évaluation ; sans elle, le tableau de bord n'en montre pas."""
    try:
        bundle = json.loads((out / "work" / "discovery-bundle.json").read_text(encoding="utf-8"))
        return list((bundle.get("debt_hotspots") or {}).get("hotspots") or [])
    except (OSError, ValueError, AttributeError):
        return []


def _build_executive_docx(
    results: AuditResults,
    docx_path: Path,
    template_file: Path,
    chart_paths: dict[str, Path],
    project_name_override: str | None = None,
) -> dict[str, Any]:
    """Construit une synthèse exécutive CODIR/CAT concise (4 sections H1 + couverture)."""
    doc = Document(str(template_file))
    meta = results.metadata
    summary = results.summary
    mat = summary.overall_maturity
    stats = summary.compliance_stats
    fbs = summary.findings_by_severity
    display_project = project_name_override or meta.project

    for section in doc.sections:
        _ensure_a4_section(section, landscape=(section.orientation == WD_ORIENT.LANDSCAPE))
        _set_header_text(section, f"Synthèse exécutive — {display_project} | {meta.classification}")

    _add_cover_page(
        doc,
        doc_title="Synthèse exécutive d'audit d'architecture",
        project_name=display_project,
        subtitle_badge="CODIR / CAT",
        meta_rows=[
            ["Identifiant d'audit", results.audit_id],
            ["Projet", f"`{display_project}` (`{meta.project_slug}`)"],
            ["Branche / Commit", f"`{meta.branch or '-'}` / `{(meta.commit or meta.directory_sha256 or '-')[:12]}`"],
            ["Date de l'audit", meta.audit_date.isoformat()],
            ["Référentiel", f"{meta.referential} (v{meta.referential_version})"],
            ["Audience", "Comité Architecture & Direction (CODIR / CAT)"],
            ["Classification", meta.classification],
        ],
    )

    figure_counter = 1
    images_embedded = 0

    # Section 1 : Synthèse & Verdict CAT
    doc.add_heading("1. Synthèse exécutive & Verdict CAT", level=1)
    quick_wins_count = sum(
        1 for a in results.remediation_plan if a.is_quick_win and a.priority.value in ("P0", "P1")
    )
    kpi_crit_color = "DC2626" if fbs.critical else ("D97706" if fbs.high else "16A34A")
    _add_kpi_cards(
        doc,
        [
            (*format_score(summary), "1B365D"),
            (f"{fbs.critical + fbs.high}", f"{fbs.critical} critique(s) · {fbs.high} élevé(s)", kpi_crit_color),
            (f"{stats.evaluable}/{stats.total}", f"Exigences évaluées ({summary.not_verifiable_rate * 100:.1f} % hors code)", "2B4C7E"),
            (f"{quick_wins_count}", "Quick Win P0/P1" if quick_wins_count <= 1 else "Quick Wins P0/P1", "16A34A"),
        ],
    )

    cat_verdict, cat_entries, cat_nc, cat_partial, cat_nv = _compute_cat_verdict(results)
    score_sig = is_score_significant(summary.not_verifiable_rate, stats.evaluable)
    is_red_verdict = mat.capped_by_critical_finding or bool(cat_nc) or bool(cat_nv)
    _add_callout_box(
        doc,
        f"Synthèse décisionnelle — {cat_verdict}",
        _build_executive_narrative(results, display_project),
        border_hex="991B1B" if is_red_verdict else "1B365D",
        fill_hex="FEF2F2" if is_red_verdict else "EFF6FF",
    )
    _add_callout_box(
        doc,
        "Guide de lecture — Comprendre les indicateurs",
        _build_reading_guide_text(),
        border_hex="2B4C7E",
        fill_hex="F8FAFC",
    )

    if meta.sampling.is_sampled or meta.limitations or not score_sig:
        scope_lines = [
            f"Couverture évaluée : {stats.evaluable}/{stats.total - stats.not_applicable} exigence(s) applicable(s) "
            f"({(1.0 - summary.not_verifiable_rate) * 100:.0f} %)."
        ]
        if meta.sampling.is_sampled:
            scope_lines.append(
                f"Échantillonnage : {len(meta.sampling.sampled_files)}/{meta.sampling.total_source_files} fichiers "
                f"({meta.sampling.reason or 'dépôt volumineux'})."
            )
        for lim in meta.limitations[:4]:
            scope_lines.append(f"• {lim}")
        _add_callout_box(
            doc,
            "Périmètre & réserves méthodologiques",
            "\n".join(scope_lines),
            border_hex="D97706",
            fill_hex="FFFBEB",
        )

    if "findings_severity" in chart_paths:
        added = _embed_picture(
            doc, chart_paths["findings_severity"], "Constats par criticité", findings_view(results)[0], figure_counter, width_inches=6.3
        )
        images_embedded += added
        figure_counter += added

    if summary.strengths:
        shown_s = summary.strengths[:6]
        extra_s = f"\n• (+{len(summary.strengths) - 6} autre(s) dans le rapport complet)" if len(summary.strengths) > 6 else ""
        _add_callout_box(
            doc,
            "Atouts architecturaux majeurs",
            "\n".join(f"• {s}" for s in shown_s) + extra_s,
            border_hex="16A34A",
            fill_hex="F0FDF4",
        )

    # Section 2 : Porte Go/No-Go CAT & Top 5 risques
    doc.add_heading("2. Porte Go/No-Go CAT & Top 5 risques", level=1)
    doc.add_heading("2.1 Porte Go/No-Go CAT", level=2)
    if cat_entries:
        sorted_cat = sorted(cat_entries, key=lambda c: (_CAT_STATUS_ORDER.get(c.status, 9), c.req_id))
        _add_styled_table(
            doc,
            ["ID", "Domaine", "Exigence bloquante CAT", "Statut", "Constats"],
            [
                [
                    c.req_id,
                    c.domain,
                    c.requirement,
                    compliance_label(c),
                    ", ".join(c.finding_ids) or "-",
                ]
                for c in sorted_cat
            ],
            semantic_cols={3},
        )
    else:
        doc.add_paragraph("Aucune exigence bloquante CAT définie dans le référentiel actif.")

    if "compliance_by_domain" in chart_paths:
        doc.add_heading("2.2 Conformité par domaine", level=2)
        added = _embed_picture(
            doc, chart_paths["compliance_by_domain"], "Conformité par domaine", compliance_view(results).title, figure_counter, width_inches=6.3
        )
        images_embedded += added
        figure_counter += added

    doc.add_heading("2.3 Top 5 risques prioritaires", level=2)
    if results.risks:
        _add_note(doc, proposals_note(results.risks))
        _add_styled_table(
            doc,
            ["ID", "Risque prioritaire", "Probabilité", "Impact", "Niveau"],
            [
                [r.risk_id, r.description, SEVERITY_FR[r.likelihood], SEVERITY_FR[r.impact], SEVERITY_FR[r.level]]
                for r in _sorted_risks(results)[:5]
            ],
            semantic_cols={4},
        )
    else:
        doc.add_paragraph("Aucun risque formalisé.")

    # Section 3 : Constats Critiques & Élevés (vue décisionnelle)
    doc.add_heading("3. Constats Critiques & Élevés (décision)", level=1)
    key_findings = [f for f in _sorted_findings(results) if f.severity in (Severity.CRITICAL, Severity.HIGH)]
    if key_findings:
        _add_styled_table(
            doc,
            ["ID", "Domaine", "Constat", "Criticité", "Priorité", "Revue humaine"],
            [
                [
                    f.finding_id,
                    f.domain,
                    display_finding_title(f.title),
                    SEVERITY_FR[f.severity],
                    f.priority.value,
                    _format_human_review_cell(f.human_review, f.origin),
                ]
                for f in key_findings
            ],
            semantic_cols={3, 4, 5},
        )
    else:
        doc.add_paragraph("Aucun constat Critique ou Élevé ouvert.")

    # Section 4 : Feuille de route P0-P1 & Quick Wins (Paysage)
    _switch_orientation(doc, landscape=True)
    doc.add_heading("4. Plan d'action prioritaire P0–P1 & Quick Wins", level=1)
    if "remediation_roadmap" in chart_paths:
        added = _embed_picture(
            doc,
            chart_paths["remediation_roadmap"],
            "Actions de remédiation et effort estimé",
            _roadmap_alt(results),
            figure_counter,
            width_inches=8.0,
        )
        images_embedded += added
        figure_counter += added

    prio_actions = sorted(
        [a for a in results.remediation_plan if a.priority.value in ("P0", "P1") or a.is_quick_win],
        key=lambda a: (a.priority.value, not a.is_quick_win, a.action_id),
    )
    if prio_actions:
        _add_note(doc, proposals_note(prio_actions))
        eff_rows = _effort_summary_rows(prio_actions)
        if eff_rows:
            _add_styled_table(
                doc,
                ["Vague", "Actions", "Quick Wins", "Effort estimé (j-h)"],
                eff_rows,
                semantic_cols={0},
            )
        _add_styled_table(
            doc,
            ["ID", "Priorité", "Quick Win", "Action", "Effort estimé (j-h)", "Constats", "Critère d'acceptation"],
            [
                [
                    a.action_id,
                    a.priority.value,
                    "Oui" if a.is_quick_win else "Non",
                    a.title,
                    f"{a.effort_estimate.min_days:g}–{a.effort_estimate.max_days:g} j-h",
                    ", ".join(a.related_findings) or "-",
                    a.acceptance_criteria,
                ]
                for a in prio_actions
            ],
            semantic_cols={1, 2},
        )
    else:
        doc.add_paragraph("Aucune action P0/P1 ou Quick Win définie.")

    _populate_toc(doc)
    saved_path, save_warning = _safe_save_docx(doc, docx_path)

    reopened = verify_docx_no_secrets(saved_path, label="exécutif")
    heading1s = [p.text for p in reopened.paragraphs if p.style and p.style.name == "Heading 1"]
    return {
        "audience": "executive",
        "saved_path": str(saved_path),
        "save_warning": save_warning,
        "heading1_count": len(heading1s),
        "total_sections": len(heading1s) + 1,
        "table_count": len(reopened.tables),
        "images_embedded": images_embedded,
        "landscape_sections": sum(1 for s in reopened.sections if s.orientation == WD_ORIENT.LANDSCAPE),
    }


def _finding_analysis(f: Finding) -> str:
    """L'analyse propre au code quand elle existe ; sinon le texte général de la règle."""
    if f.examination is None:
        return f"**Impact :** {f.impact}\n**Recommandation :** {f.recommendation}\n"
    return "".join(f"**{label} :** {text}\n" for label, text in examination_rows(f.examination, len(f.proofs))) + (
        f"**Impact, selon la règle :** {f.impact}\n" if f.examination.verdict != "confirmed" else "")


def _build_docx(
    results: AuditResults,
    output_dir: Path,
    docx_path: Path,
    template_file: Path,
    qa_report: dict[str, Any],
    chart_paths: dict[str, Path],
    project_name_override: str | None = None,
    baseline_results: AuditResults | None = None,
    code_notes: Sequence[CodeNote] = (),
    story: Sequence[tuple[str, list[str]]] = (),
) -> dict[str, Any]:
    doc = Document(str(template_file))
    meta = results.metadata
    summary = results.summary
    mat = summary.overall_maturity
    stats = summary.compliance_stats
    fbs = summary.findings_by_severity
    display_project = project_name_override or meta.project

    for section in doc.sections:
        _ensure_a4_section(section, landscape=(section.orientation == WD_ORIENT.LANDSCAPE))
        _set_header_text(section, f"Audit d'architecture — {display_project} | {meta.classification}")

    # 1. Page de garde unifiée
    _add_cover_page(
        doc,
        doc_title="Rapport d'audit d'architecture logicielle",
        project_name=display_project,
        meta_rows=[
            ["Identifiant d'audit", results.audit_id],
            ["Projet", f"`{display_project}` (`{meta.project_slug}`)"],
            ["Dépôt", f"`{_repository_label(meta.repository)}`"],
            ["Branche / Commit", f"`{meta.branch or '-'}` / `{(meta.commit or meta.directory_sha256 or '-')[:12]}`"],
            ["Date de l'audit", meta.audit_date.isoformat()],
            ["Référentiel", f"{meta.referential} (v{meta.referential_version})"],
            ["Classification", meta.classification],
        ],
    )

    figure_counter = 1
    images_embedded = 0

    # 2. Synthèse exécutive
    doc.add_heading("1. Synthèse exécutive", level=1)
    quick_wins_count = sum(
        1 for a in results.remediation_plan if a.is_quick_win and a.priority.value in ("P0", "P1")
    )
    kpi_crit_color = "DC2626" if fbs.critical else ("D97706" if fbs.high else "16A34A")
    _add_kpi_cards(
        doc,
        [
            (*format_score(summary), "1B365D"),
            (f"{fbs.critical + fbs.high}", f"{fbs.critical} critique(s) · {fbs.high} élevé(s)", kpi_crit_color),
            (f"{stats.evaluable}/{stats.total}", f"Exigences évaluées ({summary.not_verifiable_rate * 100:.1f} % hors code)", "2B4C7E"),
            (f"{quick_wins_count}", "Quick Win P0/P1" if quick_wins_count <= 1 else "Quick Wins P0/P1", "16A34A"),
        ],
    )

    cat_verdict, cat_entries, cat_nc, cat_partial, cat_nv = _compute_cat_verdict(results)
    is_red_verdict = mat.capped_by_critical_finding or bool(cat_nc) or bool(cat_nv)
    _add_callout_box(
        doc,
        f"Synthèse décisionnelle — {cat_verdict}",
        _build_executive_narrative(results, display_project),
        border_hex="991B1B" if is_red_verdict else "1B365D",
        fill_hex="FEF2F2" if is_red_verdict else "EFF6FF",
    )
    _add_callout_box(
        doc,
        "Guide de lecture — Comprendre les indicateurs",
        _build_reading_guide_text(),
        border_hex="2B4C7E",
        fill_hex="F8FAFC",
    )

    if baseline_results is not None:
        b_mat = baseline_results.summary.overall_maturity
        delta = round(mat.score_0_100 - b_mat.score_0_100, 1)
        b_f_count = len(baseline_results.findings)
        c_f_count = len(results.findings)
        _add_callout_box(
            doc,
            f"Évolution par rapport à l'audit de référence ({baseline_results.audit_id})",
            f"Score de maturité : {b_mat.score_0_100}/100 → {mat.score_0_100}/100 (delta {delta:+.1f} pts) · "
            f"Constats recensés : {b_f_count} → {c_f_count} ({c_f_count - b_f_count:+d}).",
            border_hex="16A34A" if delta >= 0 else "DC2626",
            fill_hex="F0FDF4" if delta >= 0 else "FEF2F2",
        )

    if "findings_severity" in chart_paths:
        added = _embed_picture(
            doc,
            chart_paths["findings_severity"],
            "Constats par criticité",
            findings_view(results)[0],
            figure_counter,
            width_inches=6.3,
        )
        images_embedded += added
        figure_counter += added

    if read_by_llm := examination_sentence(results):
        _add_rich_paragraph(doc, read_by_llm)
    for title, body in story:
        doc.add_heading(title, level=2)
        for line in filter(None, body):
            _add_rich_paragraph(doc, line.strip("_"))

    doc.add_heading("Points forts relevés", level=2)
    if summary.strengths:
        doc.add_paragraph(
            "Malgré les écarts prioritaires identifiés, l'application dispose d'atouts solides sur lesquels capitaliser :"
        )
        _add_callout_box(
            doc,
            "Atouts architecturaux observés",
            "\n".join(f"• {s}" for s in summary.strengths),
            border_hex="16A34A",
            fill_hex="F0FDF4",
        )
    else:
        doc.add_paragraph("Aucun point fort explicite consigné.")

    doc.add_heading("Principaux risques à retenir", level=2)
    if results.risks:
        doc.add_paragraph(
            "Les risques ci-dessous synthétisent les conséquences métier et opérationnelles les plus exposées "
            "(la cartographie complète Probabilité × Impact et le tableau détaillé figurent en Section 9) :"
        )
        for r in _sorted_risks(results)[:5]:
            rel = f" (constats : {', '.join(r.related_findings)})" if r.related_findings else ""
            _add_rich_paragraph(
                doc,
                f"**[{SEVERITY_FR[r.level]}] {r.risk_id}** — {r.description}{rel}",
                style="List Bullet",
                font_size=9.3,
            )
    else:
        doc.add_paragraph("Aucun risque formalisé.")

    # 3. Périmètre, méthodologie et limites
    doc.add_heading("2. Périmètre, méthodologie et limites", level=1)
    doc.add_paragraph(
        f"Cet audit d'architecture porte sur le dépôt « {_repository_label(meta.repository)} » "
        f"(commit : {meta.commit or 'non versionné Git'}, empreinte dossier : {(meta.directory_sha256 or '-')[:12]}) "
        f"et s'appuie sur le référentiel « {meta.referential} » (version {meta.referential_version})."
    )
    doc.add_paragraph(
        "La démarche repose sur une analyse statique en lecture seule vérifiée par preuves verbatim extraites du code source. "
        "Chaque exigence reçoit un statut (Conforme, Partiellement conforme, Non conforme, Non vérifiable ou Non applicable) "
        "et un niveau de confiance (Haute, Moyenne, Faible). « Indice à vérifier » veut dire que l'outil a relevé un signe d'écart que personne n'a encore confirmé. Les points marqués « Non vérifiable » signalent une absence de preuve "
        "dans le code source (ex. exploitation, sauvegardes, PRA) et non un dysfonctionnement avéré."
    )
    if meta.sampling.is_sampled:
        doc.add_paragraph(
            f"Échantillonnage appliqué : {meta.sampling.reason or 'Dépôt volumineux'} "
            f"({len(meta.sampling.sampled_files)}/{meta.sampling.total_source_files} fichiers)."
        )
    if meta.limitations:
        _add_callout_box(
            doc,
            "Limites et contrôles non exécutés",
            "\n".join(f"• {lim}" for lim in meta.limitations),
            border_hex="D97706",
            fill_hex="FFFBEB",
        )

    # 4. Cartographie technique
    doc.add_heading("3. Cartographie technique", level=1)
    doc.add_paragraph(_build_tech_stack_narrative(results, display_project))
    inv = results.inventory
    tech_rows = [
        ["Langages", _fmt_inventory_items(inv.languages)],
        ["Frameworks", _fmt_inventory_items(inv.frameworks)],
        ["Modules", _fmt_inventory_items(inv.modules)],
        ["Bases & stockages", _fmt_inventory_items(inv.datastores)],
        ["Bus de messages", _fmt_inventory_items(inv.brokers)],
        ["Services externes", _fmt_inventory_items(inv.external_services)],
        ["Déploiement", _fmt_deployment(inv.deployment)],
    ]
    if inv.commercial_components:
        tech_rows.append(["Composants sous licence commerciale", "\n".join(commercial_line(c) for c in inv.commercial_components)])
    if inv.dependencies:
        tech_rows.append(["Dépendances clés", _fmt_inventory_items(_key_dependencies(inv.dependencies), limit=12)])
    _add_styled_table(doc, ["Composant technique", "Éléments détectés"], tech_rows)

    # 5. Architecture existante
    doc.add_heading("4. Architecture existante", level=1)
    doc.add_paragraph(
        "Cette section restitue l'architecture réellement observée dans le code source : frontières système (C4), "
        "dépendances internes entre modules et flux événementiels Kafka."
    )
    _diag_intros = {
        "c4-context": "Le diagramme de contexte situe le service face à ses utilisateurs, bases de données, brokers et systèmes externes.",
        "c4-containers": "La vue conteneurs détaille les briques déployables et modules logiciels qui composent l'application.",
        "dependencies": "Le graphe des dépendances met en évidence le couplage entre modules et permet de vérifier l'absence de cycles.",
        "kafka-flow": "Ce schéma cartographie les producteurs, topics, consommateurs et groupes Kafka détectés statiquement.",
    }
    pngs, mmds = _load_diagrams(output_dir)
    if pngs:
        for png in pngs:
            friendly = _friendly_diagram_title(png.stem)
            doc.add_heading(friendly, level=2)
            intro_d = _diag_intros.get(png.stem.lower())
            if intro_d:
                doc.add_paragraph(intro_d)
            added = _embed_picture(
                doc,
                png,
                f"{friendly} (source : {png.name})",
                f"Diagramme d'architecture {png.stem}",
                figure_counter,
                width_inches=6.0,
            )
            images_embedded += added
            figure_counter += added
    elif mmds:
        doc.add_paragraph(
            "Aucun rendu PNG disponible ; les sources Mermaid générées depuis les éléments observés figurent ci-dessous."
        )
        for mmd in mmds:
            doc.add_heading(_friendly_diagram_title(mmd.stem), level=2)
            _add_code_block(doc, mmd.read_text(encoding="utf-8"))
    else:
        doc.add_paragraph("Aucun diagramme généré dans `evidence/diagrams/` pour cet audit.")

    kafka_flow = load_kafka_flow(output_dir)
    if kafka_flow is not None:
        doc.add_heading("Flux Kafka par service", level=2)
        k_headers, k_rows, k_sentence = kafka_flow_table(kafka_flow)
        doc.add_paragraph(k_sentence)
        if k_rows:
            _add_styled_table(doc, k_headers, k_rows)
        e_headers, e_rows = kafka_events_table(kafka_flow)
        if e_rows:
            doc.add_heading("Catalogue des événements Kafka", level=3)
            _add_styled_table(doc, e_headers, e_rows)
        client_tables = kafka_client_tables(kafka_flow, "\n")
        was_landscape = _is_landscape_active(doc)
        if client_tables:
            # Cinq ou six colonnes de clés longues : en portrait, les mots y seraient coupés.
            _ensure_orientation(doc, True)
        for c_title, c_text, c_headers, c_rows in client_tables:
            doc.add_heading(c_title, level=3)
            if c_text:
                doc.add_paragraph(c_text)
            _add_styled_table(doc, c_headers, c_rows)
        if client_tables:
            _ensure_orientation(doc, was_landscape)

    # 6. Analyse détaillée par domaine
    doc.add_heading("5. Analyse détaillée par domaine", level=1)
    doc.add_paragraph(
        "Pour chaque domaine évalué, le tableau synthétise les exigences en plaçant les écarts (Non conforme / Partiel) "
        "avant les points conformes. Les exigences non vérifiables dans le code sont regroupées en fin de section dans « À instruire »."
    )
    for chart_key, cap_txt in (
        ("compliance_by_domain", "Conformité par domaine, une case par exigence"),
        ("debt_hotspots", "Fichiers à reprendre en premier, par score de risque de dette"),
    ):
        if chart_key in chart_paths:
            added = _embed_picture(
                doc,
                chart_paths[chart_key],
                cap_txt,
                cap_txt,
                figure_counter,
                width_inches=6.3,
            )
            images_embedded += added
            figure_counter += added

    evaluated_order = {
        ComplianceStatus.NON_COMPLIANT: 0,
        ComplianceStatus.PARTIALLY_COMPLIANT: 1,
        ComplianceStatus.COMPLIANT: 2,
    }
    by_domain: dict[str, list] = defaultdict(list)
    to_investigate: list = []
    not_applicable: list = []
    for entry in results.compliance_matrix:
        if entry.status in evaluated_order:
            by_domain[entry.domain].append(entry)
        elif entry.status == ComplianceStatus.NOT_VERIFIABLE:
            to_investigate.append(entry)
        else:
            not_applicable.append(entry)
    if not by_domain:
        doc.add_paragraph("Aucune exigence n'a encore été évaluée : voir le tableau « À instruire » ci-dessous.")
    for domain, entries in sorted(by_domain.items()):
        n_ok = sum(1 for e in entries if e.status == ComplianceStatus.COMPLIANT)
        n_p = sum(1 for e in entries if e.status == ComplianceStatus.PARTIALLY_COMPLIANT)
        n_nc = sum(1 for e in entries if e.status == ComplianceStatus.NON_COMPLIANT)
        doc.add_heading(f"{domain} ({n_ok} conforme · {n_p} partiel · {n_nc} non conforme)", level=3)
        dom_rows: list[list[str]] = []
        for entry in sorted(entries, key=lambda e: (evaluated_order[e.status], e.req_id)):
            auto_note = (
                " [pré-évaluation auto]"
                if entry.origin == "deterministic" and entry.human_review.status == HumanReviewStatus.PENDING
                else ""
            )
            dom_rows.append(
                [
                    f"{entry.req_id} — {entry.requirement}",
                    compliance_label(entry),
                    f"{entry.justification or 'Voir matrice.'}{auto_note}",
                ]
            )
        _add_styled_table(
            doc,
            ["Exigence", "Statut", "Synthèse de l'évaluation"],
            dom_rows,
            semantic_cols={1},
        )
    if to_investigate:
        doc.add_heading(f"À instruire — {len(to_investigate)} exigence(s) non vérifiable(s)", level=2)
        doc.add_paragraph(
            "Ces exigences ne peuvent pas être tranchées par la seule lecture du code source (éléments d'infrastructure, "
            "d'exploitation ou d'organisation). Les exigences marquées [CAT] sont prioritaires pour lever un NO-GO CAT."
        )
        _add_styled_table(
            doc,
            ["ID", "Domaine", "Exigence", "Criticité"],
            [
                [
                    f"{e.req_id} [CAT]" if e.gate == "blocking_cat" else e.req_id,
                    e.domain,
                    e.requirement,
                    f"[{SEVERITY_FR[e.severity]}]",
                ]
                for e in sorted(to_investigate, key=lambda e: (e.gate != "blocking_cat", e.req_id))
            ],
            semantic_cols={3},
        )
        started = [e for e in to_investigate if e.origin == "deterministic" and e.evidence_refs]
        if started:
            doc.add_paragraph("Pour certaines, l'analyse a déjà lu une partie des preuves :")
            for e in started:
                _add_rich_paragraph(doc, f"**{e.req_id}.** {e.justification.removeprefix('Pré-évaluation déterministe : ')}", style="List Bullet")
        for e in to_investigate:
            if searched := search_sentence(e):
                _add_rich_paragraph(doc, f"**{e.req_id}.** {searched}")
    if not_applicable:
        doc.add_paragraph(
            "Exigences non applicables au périmètre : "
            + " ; ".join(f"{e.req_id} ({e.justification})" for e in not_applicable)
            + "."
        )

    # 7. Sécurité, résilience, exploitabilité (vue transversale par pilier, sans doublon de tableau)
    doc.add_heading("6. Sécurité, résilience et exploitabilité", level=1)
    doc.add_paragraph(
        "Cette synthèse transversale regroupe les constats et exigences selon les trois piliers critiques pour la mise "
        "en production : sécurité, résilience d'exécution et exploitabilité opérationnelle."
    )
    for pillar_title, pillar_summary, pillar_findings in _build_pillar_syntheses(results):
        doc.add_heading(pillar_title, level=2)
        doc.add_paragraph(pillar_summary)
        for f in pillar_findings[:6]:
            _add_rich_paragraph(
                doc,
                f"**{f.finding_id} ({SEVERITY_FR[f.severity]} · {f.priority.value})** — {display_finding_title(f.title)}",
                style="List Bullet",
                font_size=9.2,
            )

    if code_notes:
        doc.add_heading("Lecture du code par un LLM", level=2)
        _add_rich_paragraph(doc, notes_banner(code_notes).strip("_"))
        _add_styled_table(doc, ["Nature", "Sujet", "Lecture", "Preuve"],
                          [[KIND_TITLES[n.kind], n.subject, n.statement, ", ".join(n.evidence)] for n in code_notes])

    # 8. Matrice de conformité (Section PAYSAGE pour lisibilité optimale)
    _switch_orientation(doc, landscape=True)
    doc.add_heading("7. Matrice de conformité", level=1)
    doc.add_paragraph(
        "Registre exhaustif des exigences du référentiel évaluées lors de cet audit. Les exigences suivies de [CAT] "
        "conditionnent le feu vert en Comité d'Architecture Technique."
    )
    _add_styled_table(
        doc,
        ["ID", "Domaine", "Exigence", "Statut", "Criticité", "Confiance", "Constats", "Revue humaine"],
        [
            [
                f"{c.req_id} [CAT]" if c.gate == "blocking_cat" else c.req_id,
                c.domain,
                c.requirement,
                compliance_label(c),
                SEVERITY_FR[c.severity],
                CONFIDENCE_FR[c.confidence],
                ", ".join(c.finding_ids) or "-",
                _format_human_review_cell(c.human_review, c.origin),
            ]
            for c in results.compliance_matrix
        ],
        semantic_cols={3, 4, 5, 7},
    )
    _switch_orientation(doc, landscape=False)

    # 9. Registre des constats (cartes structurées, Heading 3 pour garder une TOC lisible)
    doc.add_heading("8. Registre des constats", level=1)
    doc.add_paragraph(
        "Chaque fiche détaille un constat vérifié sur le code source selon la séquence : Observation factuelle → "
        "Impact métier ou technique → Recommandation actionnable → Critère d'acceptation → Preuve verbatim."
    )
    if not results.findings:
        doc.add_paragraph("Aucun constat ouvert.")
    for f in _sorted_findings(results):
        clean_title = display_finding_title(f.title)
        doc.add_heading(
            _clean_md_inline(f"{f.finding_id} — {clean_title} ({SEVERITY_FR[f.severity]})"),
            level=3,
        )
        _add_styled_table(
            doc,
            ["Domaine & Statut", "Criticité & Priorité", "Confiance & Niveau", "Revue humaine"],
            [
                [
                    f"{f.domain} · {finding_label(f)}",
                    f"{SEVERITY_FR[f.severity]} · {f.priority.value}",
                    f"{CONFIDENCE_FR[f.confidence]} · {INFO_LEVEL_FR[f.info_level]}",
                    _format_human_review_cell(f.human_review, f.origin),
                ]
            ],
            semantic_cols={1, 3},
        )
        _add_callout_box(
            doc,
            f"Analyse et action — {f.finding_id}",
            f"**Observation :** {f.observation}\n{_finding_analysis(f)}"
            f"**Critère d'acceptation :** {f.acceptance_criteria}",
            border_hex="DC2626" if f.severity in (Severity.CRITICAL, Severity.HIGH) else "2B4C7E",
            fill_hex="FEF2F2" if f.severity == Severity.CRITICAL else "F8FAFC",
        )
        for proof in f.proofs:
            loc = proof.path
            if proof.start_line is not None:
                loc += f":{proof.start_line}"
                if proof.end_line is not None and proof.end_line != proof.start_line:
                    loc += f"-{proof.end_line}"
            p_pr = doc.add_paragraph()
            _add_rich_runs(p_pr, f"Preuve (`{loc}`{f' · {proof.symbol}' if proof.symbol else ''}) :", font_size=10)
            p_pr.paragraph_format.keep_with_next = True
            _add_code_block(doc, proof.excerpt)

    # 10. Analyse des risques
    doc.add_heading("9. Analyse des risques", level=1)
    doc.add_paragraph(
        "Cette analyse traduit les écarts techniques du registre (Section 8) en risques métier et opérationnels, "
        "positionnés sur la matrice Probabilité × Impact ci-dessous afin d'orienter les décisions d'arbitrage."
    )
    if "risk_heatmap" in chart_paths:
        added = _embed_picture(
            doc,
            chart_paths["risk_heatmap"],
            "Risques selon leur probabilité et leur impact",
            _risk_alt(results),
            figure_counter,
            width_inches=6.3,
        )
        images_embedded += added
        figure_counter += added

    if results.risks:
        _add_note(doc, proposals_note(results.risks))
        _add_styled_table(
            doc,
            ["ID", "Description", "Probabilité", "Impact", "Niveau", "Constats liés"],
            [
                [
                    r.risk_id,
                    r.description,
                    SEVERITY_FR[r.likelihood],
                    SEVERITY_FR[r.impact],
                    SEVERITY_FR[r.level],
                    ", ".join(r.related_findings) or "-",
                ]
                for r in _sorted_risks(results)
            ],
            semantic_cols={4},
        )
    else:
        doc.add_paragraph("Aucun risque enregistré.")

    # 11. Architecture cible et recommandations (trajectoire par horizon, sans copier-coller de la Section 8)
    doc.add_heading("10. Architecture cible et recommandations", level=1)
    non_obs = [f for f in _sorted_findings(results) if f.status.value != "observation"]
    if non_obs:
        doc.add_paragraph(
            "Plutôt qu'une refonte globale, la trajectoire cible s'articule en horizons successifs : "
            "lever d'abord les risques bloquants immédiats (P0), consolider la fiabilité et les tests (P1), "
            "puis industrialiser la maintenabilité et la chaîne logicielle (P2–P3). Le détail chiffré et les critères "
            "d'acceptation de chaque action figurent en Section 11."
        )
        waves = [
            ("P0", "Horizon immédiat (P0) — Sécurisation & levée des blocages CAT", ("P0",)),
            ("P1", "Horizon court terme (P1) — Consolidation structurelle & résilience", ("P1",)),
            ("P2–P3", "Horizon moyen terme (P2–P3) — Industrialisation & réduction de la dette", ("P2", "P3")),
        ]
        for _wkey, w_title, prios in waves:
            w_findings = [f for f in non_obs if f.priority.value in prios]
            w_actions = [a for a in results.remediation_plan if a.priority.value in prios]
            if not w_findings and not w_actions:
                continue
            doms = ", ".join(sorted({f.domain for f in w_findings})) or "Transverse"
            eff_note = ""
            if w_actions:
                mn = sum(float(a.effort_estimate.min_days) for a in w_actions)
                mx = sum(float(a.effort_estimate.max_days) for a in w_actions)
                qw = sum(1 for a in w_actions if a.is_quick_win)
                eff_note = f" — Effort estimé : {mn:g}–{mx:g} j-h ({len(w_actions)} action(s), dont {qw} Quick Win(s))."
            doc.add_heading(w_title, level=2)
            doc.add_paragraph(f"Domaines concernés : {doms}{eff_note}")
            if w_actions:
                for a in sorted(w_actions, key=lambda x: (x.priority.value, not x.is_quick_win, x.action_id)):
                    qw_tag = " [Quick Win]" if a.is_quick_win else ""
                    f_ref = f" — traite {', '.join(a.related_findings)}" if a.related_findings else ""
                    _add_rich_paragraph(
                        doc,
                        f"**{a.action_id}{qw_tag}** : {a.title}{f_ref}",
                        style="List Bullet",
                        font_size=9.3,
                    )
            else:
                for f in w_findings:
                    _add_rich_paragraph(
                        doc,
                        f"**{f.finding_id}** ({f.domain}) : {display_finding_title(f.title)}",
                        style="List Bullet",
                        font_size=9.3,
                    )
    else:
        doc.add_paragraph("Aucun écart de conformité ouvert ne nécessite de trajectoire de remédiation dédiée.")

    # 12. Plan de remédiation P0-P3 (Section PAYSAGE)
    _switch_orientation(doc, landscape=True)
    doc.add_heading("11. Plan de remédiation P0–P3", level=1)
    doc.add_paragraph(
        "Le plan ci-dessous ordonne les actions par vague de priorité (P0 en premier, puis P1 à P3, en privilégiant "
        "les Quick Wins). Les charges en jours-homme (j-h) constituent des ordres de grandeur indicatifs à affiner en chiffrage équipe."
    )
    if "remediation_roadmap" in chart_paths:
        added = _embed_picture(
            doc,
            chart_paths["remediation_roadmap"],
            "Actions de remédiation et effort estimé",
            _roadmap_alt(results),
            figure_counter,
            width_inches=8.6,
        )
        images_embedded += added
        figure_counter += added

    if results.remediation_plan:
        _add_note(doc, proposals_note(results.remediation_plan))
        ordered = sorted(
            results.remediation_plan,
            key=lambda a: (a.priority.value, not a.is_quick_win, a.action_id),
        )
        eff_rows = _effort_summary_rows(ordered)
        if eff_rows:
            _add_styled_table(
                doc,
                ["Vague", "Actions", "Quick Wins", "Effort estimé (j-h)"],
                eff_rows,
                semantic_cols={0},
            )
        _add_styled_table(
            doc,
            ["ID", "Priorité", "Quick Win", "Action", "Effort estimé (j-h)", "Constats", "Critère d'acceptation"],
            [
                [
                    a.action_id,
                    a.priority.value,
                    "Oui" if a.is_quick_win else "Non",
                    f"{a.title} (Dépendances : {', '.join(a.dependencies)})" if a.dependencies else a.title,
                    f"{a.effort_estimate.min_days:g}–{a.effort_estimate.max_days:g} j-h",
                    ", ".join(a.related_findings) or "-",
                    a.acceptance_criteria,
                ]
                for a in ordered
            ],
            semantic_cols={1, 2},
        )
    else:
        doc.add_paragraph("Aucune action de remédiation définie.")
    _switch_orientation(doc, landscape=False)

    # 13. Annexes
    doc.add_heading("12. Annexes", level=1)
    doc.add_heading("Annexe A — Manifeste et échantillonnage", level=2)
    doc.add_paragraph(
        "Traçabilité technique de l'exécution permettant de reproduire exactement cet audit à une version donnée du dépôt :"
    )
    doc.add_paragraph(
        f"Identifiant d'audit : {results.audit_id} · Dépôt : {_repository_label(meta.repository)} · "
        f"Commit : {meta.commit or '-'} · Échantillonnage : {'Oui' if meta.sampling.is_sampled else 'Non'} · "
        f"Schéma JSON : v{results.schema_version}."
    )
    doc.add_heading("Annexe B — Outils exécutés", level=2)
    doc.add_paragraph(
        "Liste des outils d'analyse tiers éventuellement exécutés en complément de la revue statique :"
    )
    if meta.tools_executed:
        _add_styled_table(
            doc,
            ["Outil", "Version", "Exécuté", "Code retour", "Commande"],
            [
                [
                    t.name,
                    t.version or "-",
                    "Oui" if t.executed else "Non",
                    str(t.exit_code) if t.exit_code is not None else "-",
                    redact_text(t.command or "-").text,
                ]
                for t in meta.tools_executed
            ],
        )
    else:
        doc.add_paragraph("Aucun outil externe enregistré.")

    doc.add_heading("Annexe C — Index des preuves", level=2)
    ev = get_evidence(output_dir)
    indexed_keys: set[tuple[str, str]] = set()
    if ev["items"]:
        _add_styled_table(
            doc,
            ["ID Preuve", "Type", "Chemin / Artefact", "Lignes", "Confiance"],
            [
                [
                    item["evidence_id"],
                    _EVIDENCE_TYPE_FR.get(str(item["type"]).lower(), str(item["type"])),
                    item.get("path") or item.get("artifact_path") or "-",
                    f"{item.get('start_line') or '-'}-{item.get('end_line') or '-'}",
                    CONFIDENCE_FR.get(
                        next((c for c in CONFIDENCE_FR if c.value == str(item.get("confidence", "")).lower()), None),
                        str(item.get("confidence", "-")),
                    ),
                ]
                for item in ev["items"]
            ],
        )
        for item in ev["items"]:
            indexed_keys.add((str(item.get("path") or ""), f"{item.get('start_line') or '-'}-{item.get('end_line') or '-'}"))
    proof_rows = [
        [
            f.finding_id,
            proof.path,
            f"{proof.start_line or '-'}-{proof.end_line or proof.start_line or '-'}",
            CONFIDENCE_FR[f.confidence],
        ]
        for f in results.findings
        for proof in f.proofs
        if (proof.path, f"{proof.start_line or '-'}-{proof.end_line or proof.start_line or '-'}") not in indexed_keys
    ]
    if proof_rows:
        doc.add_paragraph("Preuves citées par les constats (vérifiées verbatim lors de la QA) :")
        _add_styled_table(doc, ["Constat", "Fichier", "Lignes", "Confiance"], proof_rows)
    elif not ev["items"]:
        doc.add_paragraph("Index des preuves vide.")

    doc.add_heading("Annexe D — Vérification QA (contrôle qualité automatisé)", level=2)
    checked_counts = qa_report.get("checked_counts", {})
    proofs_indexed = len(ev["items"])
    proofs_verified = int(checked_counts.get("proofs_verified") or 0)
    proofs_label = (
        f"Preuves indexées : {proofs_indexed} (vérifiées verbatim : {proofs_verified})"
        if proofs_verified > 0
        else f"Preuves indexées et vérifiées à la collecte : {proofs_indexed}"
    )
    doc.add_paragraph(
        f"Statut QA : {'VALIDE' if qa_report.get('valid') else 'NON VALIDE'} · "
        f"Exigences évaluées : {checked_counts.get('requirements', 0)} · "
        f"{proofs_label}."
    )

    _populate_toc(doc)
    saved_path, save_warning = _safe_save_docx(doc, docx_path)

    # Contrôle post-génération (réouverture du DOCX + absence de secrets en clair)
    reopened = verify_docx_no_secrets(saved_path, label="d'audit")
    heading1s = [p.text for p in reopened.paragraphs if p.style and p.style.name == "Heading 1"]

    return {
        "audience": "full",
        "saved_path": str(saved_path),
        "save_warning": save_warning,
        "heading1_count": len(heading1s),
        "total_sections": len(heading1s) + 1,  # 12 Heading 1 + Page de garde = 13 sections
        "table_count": len(reopened.tables),
        "images_embedded": images_embedded,
        "landscape_sections": sum(
            1 for s in reopened.sections if s.orientation == WD_ORIENT.LANDSCAPE
        ),
    }


def _build_markdown_overview(
    results: AuditResults,
    output_dir: Path,
    md_path: Path,
    project_name_override: str | None = None,
    code_notes: Sequence[CodeNote] = (),
    story: Sequence[tuple[str, list[str]]] = (),
) -> None:
    meta = results.metadata
    summary = results.summary
    mat = summary.overall_maturity
    stats = summary.compliance_stats
    display_project = project_name_override or meta.project
    cat_verdict, cat_entries, cat_nc, cat_partial, cat_nv = _compute_cat_verdict(results)
    score_val, score_lbl = format_score(summary)
    score_sig = is_score_significant(summary.not_verifiable_rate, stats.evaluable)
    flags: list[str] = []
    if mat.is_indicative and score_sig:
        flags.append("score indicatif : > 25 % non vérifiable")
    if mat.capped_by_critical_finding:
        flags.append("plafonné par constat CRITIQUE ouvert")
    flags_txt = f" ({'; '.join(flags)})" if flags else ""
    _, mmds = _load_diagrams(output_dir)

    def _pct(n: int) -> str:
        return f"{(100.0 * n / stats.total):.1f} %" if stats.total else "0.0 %"

    lines = [
        f"# Synthèse d'audit d'architecture — {display_project}",
        "",
        f"- **Identifiant d'audit :** `{results.audit_id}`",
        f"- **Dépôt :** `{_repository_label(meta.repository)}` (`{meta.branch or '-'}` @ `{(meta.commit or meta.directory_sha256 or '-')[:12]}`)",
        f"- **Date :** {meta.audit_date.isoformat()}",
        f"- **Référentiel :** {meta.referential} (v{meta.referential_version})",
        f"- **Verdict CAT :** **`{cat_verdict}`** ({len(cat_entries)} bloquante(s) : {len(cat_nc)} NC, {len(cat_partial)} partielle(s), {len(cat_nv)} non vérifiable(s){_cat_pending(results)})",
        f"- **Maturité :** `{score_val}` — {score_lbl}{flags_txt} · Non vérifiable : {summary.not_verifiable_rate * 100:.1f} %",
        "",
        "## Synthèse décisionnelle",
        "",
        _build_executive_narrative(results, display_project),
        "",
        "> **Guide de lecture — Comprendre les indicateurs**",
        ">",
        *[f"> {ln}" for ln in _build_reading_guide_text().splitlines()],
        "",
    ]
    lines += [line for title, body in story for line in (f"## {title}", "", *body)]

    if meta.sampling.is_sampled or meta.limitations:
        lines.extend(["## Périmètre & limites", ""])
        if meta.sampling.is_sampled:
            lines.append(
                f"- **Échantillonnage :** {len(meta.sampling.sampled_files)}/{meta.sampling.total_source_files} fichiers ({meta.sampling.reason or 'dépôt volumineux'})"
            )
        for lim in meta.limitations:
            lines.append(f"- {lim}")
        lines.append("")

    hints = sum(map(is_unconfirmed_hint, results.compliance_matrix))
    lines.extend(
        [
            "## Répartition de conformité",
            "",
            "| Statut | Nombre | Part |",
            "|---|---:|---:|",
            f"| CONFORME | {stats.compliant} | {_pct(stats.compliant)} |",
            f"| {HINT_FR} | {hints} | {_pct(hints)} |",
            f"| PARTIELLEMENT CONFORME | {stats.partially_compliant - hints} | {_pct(stats.partially_compliant - hints)} |",
            f"| NON CONFORME | {stats.non_compliant} | {_pct(stats.non_compliant)} |",
            f"| NON VÉRIFIABLE | {stats.not_verifiable} | {_pct(stats.not_verifiable)} |",
            f"| NON APPLICABLE | {stats.not_applicable} | {_pct(stats.not_applicable)} |",
            "",
        ]
    )

    if summary.strengths:
        lines.append("## Points forts")
        lines.append("")
        for s in summary.strengths:
            lines.append(f"- {s}")
        lines.append("")

    key_findings = [f for f in _sorted_findings(results) if f.severity in (Severity.CRITICAL, Severity.HIGH)]
    if key_findings:
        lines.extend(
            [
                "## Constats Critiques & Élevés",
                "",
                "| ID | Domaine | Constat | Criticité | Priorité |",
                "|---|---|---|---|---|",
            ]
        )
        for f in key_findings:
            lines.append(
                f"| `{f.finding_id}` | {f.domain} | {display_finding_title(f.title).replace('|', '/')} | {SEVERITY_FR[f.severity]} | {f.priority.value} |"
            )
        lines.append("")

    if results.risks:
        lines.extend(
            [
                "## Top 5 risques prioritaires",
                "",
                *([note, ""] if (note := proposals_note(results.risks)) else []),
                "| ID | Risque | Probabilité | Impact | Niveau |",
                "|---|---|---|---|---|",
            ]
        )
        for r in _sorted_risks(results)[:5]:
            lines.append(
                f"| `{r.risk_id}` | {r.description.replace('|', '/')} | {SEVERITY_FR[r.likelihood]} | {SEVERITY_FR[r.impact]} | {SEVERITY_FR[r.level]} |"
            )
        lines.append("")

    examined = [f for f in _sorted_findings(results) if f.examination]
    if sentence := examination_sentence(results):
        lines += ["## Relecture de l'audit par un LLM", "", sentence, ""]
        for f in examined:
            if f.examination:
                lines += [f"### {f.finding_id} — {display_finding_title(f.title)}", ""]
                lines += [x for label, text in examination_rows(f.examination, len(f.proofs)) for x in (f"**{label}.** {text}", "")]
        for c in results.compliance_matrix:
            if c.examination:
                lines += [f"**{c.req_id}, {c.requirement}.** {search_sentence(c)}", ""]

    if code_notes:
        lines += ["## Lecture du code par un LLM", "", *render_notes(code_notes, DOCUMENT_KINDS["audit"])]

    if mmds:
        lines.append("## Diagrammes d'architecture")
        lines.append("")
        mmd_stems = {m.stem.lower() for m in mmds}
        for mmd in mmds:
            if mmd.stem.lower() == "kafka-flow-detail" and "kafka-flow" in mmd_stems:
                lines.append(
                    f"> *Vue détaillée complète ({_friendly_diagram_title(mmd.stem)}) :* "
                    f"[`evidence/diagrams/{mmd.name}`](evidence/diagrams/{mmd.name})"
                )
                lines.append("")
                continue
            lines.append(f"### {_friendly_diagram_title(mmd.stem)}")
            lines.append("")
            lines.append("```mermaid")
            lines.append(mmd.read_text(encoding="utf-8").strip())
            lines.append("```")
            lines.append("")

    kafka_flow = load_kafka_flow(output_dir)
    if kafka_flow is not None:
        k_headers, k_rows, k_sentence = kafka_flow_table(kafka_flow)
        lines.extend(["## Flux Kafka par service", "", k_sentence, ""])
        if k_rows:
            lines.append("| " + " | ".join(k_headers) + " |")
            lines.append("|" + "---|" * len(k_headers))
            for row in k_rows:
                lines.append("| " + " | ".join(cell.replace("|", "\\|") for cell in row) + " |")
            lines.append("")
        e_headers, e_rows = kafka_events_table(kafka_flow)
        if e_rows:
            lines.extend(["### Catalogue des événements Kafka", ""])
            lines.append("| " + " | ".join(e_headers) + " |")
            lines.append("|" + "---|" * len(e_headers))
            for row in e_rows:
                lines.append("| " + " | ".join(cell.replace("|", "\\|") for cell in row) + " |")
            lines.append("")
        for c_title, c_text, c_headers, c_rows in kafka_client_tables(kafka_flow):
            lines.extend([f"### {c_title}", ""] + ([c_text, ""] if c_text else []))
            lines.append("| " + " | ".join(c_headers) + " |")
            lines.append("|" + "---|" * len(c_headers))
            lines.extend("| " + " | ".join(cell.replace("|", "\\|") for cell in row) + " |" for row in c_rows)
            lines.append("")

    priority_actions = sorted(
        [a for a in results.remediation_plan if a.priority.value in ("P0", "P1")],
        key=lambda a: (a.priority.value, not a.is_quick_win, a.action_id),
    )
    if priority_actions:
        lines.extend(
            [
                "## Actions prioritaires (P0 / P1)",
                "",
                *([note, ""] if (note := proposals_note(priority_actions)) else []),
                "| ID | Priorité | Quick Win | Action | Effort (j-h) | Constats | Critère d'acceptation |",
                "|---|---|---|---|---|---|---|",
            ]
        )
        for act in priority_actions:
            lines.append(
                f"| `{act.action_id}` | {act.priority.value} | {'Oui' if act.is_quick_win else 'Non'} | "
                f"{act.title.replace('|', '/')} | {act.effort_estimate.min_days:g}–{act.effort_estimate.max_days:g} | "
                f"{', '.join(act.related_findings) or '-'} | {act.acceptance_criteria.replace('|', '/')} |"
            )
        lines.append("")

    content = "\n".join(lines)
    leaked = contains_unredacted_secret(content)
    if leaked:
        raise AuditError(
            ErrorCode.SECRET_EXPOSURE_BLOCKED,
            f"Secret non masqué détecté dans architecture-overview.md: {', '.join(leaked)}.",
        )
    md_path.write_text(content, encoding="utf-8")


def generate_report(
    audit_results_path: str | Path,
    output_dir: str | Path,
    source_path: str | Path | None = None,
    referential_path: str | Path | None = None,
    formats: Sequence[Literal["docx", "md", "html"]] = ("docx", "md", "html"),
    template_path: str | Path | None = None,
    skip_validation: bool = False,
    convert_pdf: bool = False,
    baseline_results_path: str | Path | None = None,
    project_name_override: str | None = None,
    audience: Literal["full", "executive"] = "full",
) -> dict[str, Any]:
    """Valide `audit-results.json`, génère les graphiques puis les livrables DOCX, MD et HTML."""
    out = prepare_output_dir(Path(output_dir))
    results_file = Path(audit_results_path).expanduser().resolve()

    qa_report = validate_results(
        audit_results_path=results_file,
        source_path=source_path,
        referential_path=referential_path,
        output_dir=out,
        rewrite_summary=False,
    )
    if not qa_report["valid"] and not skip_validation:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            "Génération du rapport bloquée par l'échec de la validation QA Phase 8.",
            {"errors": qa_report["errors"]},
        )

    results = AuditResults.model_validate(json.loads(results_file.read_text(encoding="utf-8")))
    baseline_results: AuditResults | None = None
    if baseline_results_path is not None:
        b_path = Path(baseline_results_path).expanduser().resolve()
        if b_path.is_file():
            baseline_results = AuditResults.model_validate(
                json.loads(b_path.read_text(encoding="utf-8"))
            )

    chart_paths: dict[str, Path] = {}
    if "docx" in formats or "html" in formats:
        chart_paths = generate_all_charts(results, out, baseline_results=baseline_results)
        hotspots_png = out / "evidence" / "charts" / "debt-hotspots.png"
        if hotspots_png.is_file():
            chart_paths["debt_hotspots"] = hotspots_png

    code_notes = [n for n in folder_notes(out, source_path) if n.kind in DOCUMENT_KINDS["audit"]]
    code_notes.sort(key=lambda n: (DOCUMENT_KINDS["audit"].index(n.kind), n.subject.casefold()))
    told, old = folder_story(out, source_path)
    story = story_sections(told, ("essentiel", "fragilites"), stale=old, diagrams=False)
    generated: dict[str, str] = {}
    checks: dict[str, Any] = {}
    limitations: list[str] = []

    if "docx" in formats:
        tpl = Path(template_path) if template_path else default_template_path()
        if not tpl.exists():
            tpl = build_default_template(tpl)
        prefix = "audit-executive" if audience == "executive" else "audit-architecture"
        docx_name = f"{prefix}-{results.metadata.project_slug}-{results.metadata.audit_date.isoformat()}.docx"
        docx_path = out / docx_name
        if audience == "executive":
            checks["docx"] = _build_executive_docx(
                results,
                docx_path,
                tpl,
                chart_paths,
                project_name_override=project_name_override,
            )
        else:
            checks["docx"] = _build_docx(
                results,
                out,
                docx_path,
                tpl,
                qa_report,
                chart_paths,
                project_name_override=project_name_override,
                baseline_results=baseline_results,
                code_notes=code_notes,
                story=story,
            )
        actual_docx = Path(checks["docx"].get("saved_path") or docx_path)
        if checks["docx"].get("save_warning"):
            limitations.append(str(checks["docx"]["save_warning"]))
        generated["docx"] = str(actual_docx)

        if convert_pdf:
            pdf_path, pdf_err = convert_docx_to_pdf(actual_docx, out)
            if pdf_path is not None:
                generated["pdf"] = str(pdf_path)
            elif pdf_err:
                limitations.append(pdf_err)

    if "md" in formats:
        md_path = out / "architecture-overview.md"
        _build_markdown_overview(results, out, md_path, project_name_override=project_name_override, code_notes=code_notes, story=story)
        generated["md"] = str(md_path)

    if "html" in formats:
        diag_pngs, _ = _load_diagrams(out)
        html_path = build_html_dashboard(
            results=results,
            output_dir=out,
            hotspots=_discovered_hotspots(out),
            diagram_paths=diag_pngs,
            baseline_results=baseline_results,
            code_notes=code_notes,
            story=story,
        )
        generated["html"] = str(html_path)

    return {
        "generated_files": generated,
        "charts": {k: str(v) for k, v in chart_paths.items()},
        "qa_valid": qa_report["valid"],
        "checks": checks,
        "limitations": limitations,
    }
