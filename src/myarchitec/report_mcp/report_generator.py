"""Génération du rapport Word (.docx) enrichi, de `architecture-overview.md` et `audit-dashboard.html`."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
import json
from pathlib import Path
from typing import Any, Literal

from docx import Document
from docx.enum.section import WD_ORIENT

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.governance import compute_cat_verdict, format_score, is_score_significant
from myarchitec.common.labels import (
    COMPLIANCE_STATUS_FR,
    CONFIDENCE_FR,
    FINDING_STATUS_FR,
    HUMAN_REVIEW_FR,
    INFO_LEVEL_FR,
    MATURITY_LEVEL_FR,
    SEVERITY_FR,
    display_finding_title,
    review_with_origin,
)
from myarchitec.common.models import AuditResults, ComplianceStatus, HumanReviewStatus, Severity
from myarchitec.common.redaction import contains_unredacted_secret, redact_text
from myarchitec.common.workspace import prepare_output_dir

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
    is_landscape_active as _is_landscape_active,
    populate_toc as _populate_toc,
    set_header_text as _set_header_text,
    switch_orientation as _switch_orientation,
    verify_docx_no_secrets,
    add_styled_table as _theme_add_styled_table,
)
from .evidence import get_evidence
from myarchitec.repo_mcp.kafka_flow import KAFKA_FLOW_TITLE, kafka_events_table, kafka_flow_table, load_kafka_flow

from .html_dashboard import build_html_dashboard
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


def _compute_cat_verdict(results: AuditResults) -> tuple[str, list[Any], list[Any], list[Any], list[Any]]:
    cat = compute_cat_verdict(results.compliance_matrix)
    return cat.verdict, cat.entries, cat.non_compliant, cat.partial, cat.not_verifiable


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
    level_fr = MATURITY_LEVEL_FR[mat.level]
    quick_wins_count = sum(
        1 for a in results.remediation_plan if a.is_quick_win and a.priority.value in ("P0", "P1")
    )
    kpi_crit_color = "DC2626" if fbs.critical else ("D97706" if fbs.high else "16A34A")
    _add_kpi_cards(
        doc,
        [
            (*format_score(summary), "1B365D"),
            (f"{fbs.critical + fbs.high}", f"Critiques ({fbs.critical}) / Élevés ({fbs.high})", kpi_crit_color),
            (f"{stats.evaluable}/{stats.total}", f"Évaluables (NV: {summary.not_verifiable_rate * 100:.1f}%)", "2B4C7E"),
            (f"{quick_wins_count}", "Quick Wins P0/P1", "16A34A"),
        ],
    )

    cat_verdict, cat_entries, cat_nc, cat_partial, cat_nv = _compute_cat_verdict(results)
    score_sig = is_score_significant(summary.not_verifiable_rate, stats.evaluable)
    indicative_note = " (score indicatif : > 25 % non vérifiable)" if (mat.is_indicative and score_sig) else ""
    capped_note = " (plafonné par constat CRITIQUE ouvert)" if mat.capped_by_critical_finding else ""
    active_findings_count = sum(
        1
        for f in results.findings
        if f.human_review.status not in (HumanReviewStatus.WAIVED, HumanReviewStatus.CONTESTED)
    )
    waived_count = sum(1 for f in results.findings if f.human_review.status == HumanReviewStatus.WAIVED)
    waived_suffix = f", dont {waived_count} sous dérogation" if waived_count else ""
    is_red_verdict = mat.capped_by_critical_finding or bool(cat_nc) or bool(cat_nv)
    _add_callout_box(
        doc,
        f"Verdict exécutif — {cat_verdict}",
        f"{_maturity_sentence(summary, level_fr)}{indicative_note}{capped_note}. "
        f"Exigences bloquantes CAT : {len(cat_entries)} "
        f"({len(cat_nc)} non conforme(s), {len(cat_partial)} partielle(s), {len(cat_nv)} non vérifiable(s)). "
        f"Constats actifs : {active_findings_count}/{len(results.findings)} "
        f"(Critique: {fbs.critical}, Élevée: {fbs.high}{waived_suffix}).",
        border_hex="991B1B" if is_red_verdict else "1B365D",
        fill_hex="FEF2F2" if is_red_verdict else "EFF6FF",
    )

    for key, cap, alt in (
        ("maturity_gauge", "Indice de maturité architecturale", "Jauge de maturité 0-100"),
        ("findings_severity", "Répartition des constats par criticité", "Graphique des constats"),
    ):
        if key in chart_paths:
            added = _embed_picture(doc, chart_paths[key], cap, alt, figure_counter, width_inches=5.0)
            images_embedded += added
            figure_counter += added

    if summary.strengths:
        _add_callout_box(
            doc,
            "Atouts architecturaux majeurs",
            "\n".join(f"• {s}" for s in summary.strengths[:6]),
            border_hex="16A34A",
            fill_hex="F0FDF4",
        )

    # Section 2 : Porte Go/No-Go CAT & Top 5 risques
    doc.add_heading("2. Porte Go/No-Go CAT & Top 5 risques", level=1)
    if cat_entries:
        _add_styled_table(
            doc,
            ["ID", "Domaine", "Exigence bloquante CAT", "Statut", "Constats"],
            [
                [
                    c.req_id,
                    c.domain,
                    c.requirement,
                    f"[{COMPLIANCE_STATUS_FR[c.status]}]",
                    ", ".join(c.finding_ids) or "-",
                ]
                for c in cat_entries
            ],
            semantic_cols={3},
        )
    else:
        doc.add_paragraph("Aucune exigence marquée `blocking_cat` dans le référentiel actif.")

    if "domain_radar" in chart_paths:
        added = _embed_picture(
            doc, chart_paths["domain_radar"], "Couverture et maturité par axe", "Radar par domaine", figure_counter, width_inches=5.2
        )
        images_embedded += added
        figure_counter += added

    if results.risks:
        _add_styled_table(
            doc,
            ["ID", "Risque prioritaire", "Probabilité", "Impact", "Niveau"],
            [
                [r.risk_id, r.description, SEVERITY_FR[r.likelihood], SEVERITY_FR[r.impact], SEVERITY_FR[r.level]]
                for r in _sorted_risks(results)[:5]
            ],
            semantic_cols={4},
        )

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
            "Feuille de route de remédiation P0–P3",
            "Feuille de route de remédiation",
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
        _add_styled_table(
            doc,
            ["ID", "Priorité", "Quick Win", "Action", "Effort estimé", "Critère d'acceptation"],
            [
                [
                    a.action_id,
                    a.priority.value,
                    "Oui" if a.is_quick_win else "Non",
                    a.title,
                    f"{a.effort_estimate.min_days:g}–{a.effort_estimate.max_days:g} j",
                    a.acceptance_criteria,
                ]
                for a in prio_actions
            ],
        )
    else:
        doc.add_paragraph("Aucune action P0/P1 ou Quick Win définie.")

    _populate_toc(doc)
    doc.save(str(docx_path))

    reopened = verify_docx_no_secrets(docx_path, label="exécutif")
    heading1s = [p.text for p in reopened.paragraphs if p.style and p.style.name == "Heading 1"]
    return {
        "audience": "executive",
        "heading1_count": len(heading1s),
        "total_sections": len(heading1s) + 1,
        "table_count": len(reopened.tables),
        "images_embedded": images_embedded,
        "landscape_sections": sum(1 for s in reopened.sections if s.orientation == WD_ORIENT.LANDSCAPE),
    }


def _build_docx(
    results: AuditResults,
    output_dir: Path,
    docx_path: Path,
    template_file: Path,
    qa_report: dict[str, Any],
    chart_paths: dict[str, Path],
    project_name_override: str | None = None,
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
            ["Repository", f"`{meta.repository}`"],
            ["Branche / Commit", f"`{meta.branch or '-'}` / `{meta.commit or meta.directory_sha256 or '-'}`"],
            ["Date de l'audit", meta.audit_date.isoformat()],
            ["Référentiel", f"{meta.referential} (v{meta.referential_version})"],
            ["Classification", meta.classification],
            ["Version du schéma", results.schema_version],
        ],
    )

    figure_counter = 1
    images_embedded = 0

    # 2. Synthèse exécutive
    doc.add_heading("1. Synthèse exécutive", level=1)
    level_fr = MATURITY_LEVEL_FR[mat.level]
    quick_wins_count = sum(
        1 for a in results.remediation_plan if a.is_quick_win and a.priority.value in ("P0", "P1")
    )
    kpi_crit_color = "DC2626" if fbs.critical else ("D97706" if fbs.high else "16A34A")
    _add_kpi_cards(
        doc,
        [
            (*format_score(summary), "1B365D"),
            (f"{fbs.critical + fbs.high}", f"Critiques ({fbs.critical}) / Élevés ({fbs.high})", kpi_crit_color),
            (f"{stats.evaluable}/{stats.total}", f"Évaluables (NV: {summary.not_verifiable_rate * 100:.1f}%)", "2B4C7E"),
            (f"{quick_wins_count}", "Quick Win P0/P1" if quick_wins_count <= 1 else "Quick Wins P0/P1", "16A34A"),
        ],
    )

    cat_verdict, cat_entries, cat_nc, cat_partial, cat_nv = _compute_cat_verdict(results)

    score_sig = is_score_significant(summary.not_verifiable_rate, stats.evaluable)
    indicative_note = " (score indicatif : > 25 % non vérifiable)" if (mat.is_indicative and score_sig) else ""
    capped_note = " (plafonné par constat CRITIQUE ouvert)" if mat.capped_by_critical_finding else ""
    is_red_verdict = mat.capped_by_critical_finding or bool(cat_nc) or bool(cat_nv)
    _add_callout_box(
        doc,
        "Verdict exécutif",
        f"{_maturity_sentence(summary, level_fr)}{indicative_note}{capped_note}. "
        f"Verdict CAT (Go/No-Go) : {cat_verdict} ({len(cat_entries)} bloquante(s) CAT : "
        f"{len(cat_nc)} non conforme(s), {len(cat_partial)} partielle(s), {len(cat_nv)} non vérifiable(s)). "
        f"Taux d'exigences non vérifiables : {summary.not_verifiable_rate * 100:.1f} %. "
        f"Constats recensés : {len(results.findings)} "
        f"(Critique: {fbs.critical}, Élevée: {fbs.high}, Moyenne: {fbs.medium}, Faible: {fbs.low}).",
        border_hex="991B1B" if is_red_verdict else "1B365D",
        fill_hex="FEF2F2" if is_red_verdict else "EFF6FF",
    )

    if "maturity_gauge" in chart_paths:
        added = _embed_picture(
            doc,
            chart_paths["maturity_gauge"],
            "Indice de maturité architecturale",
            "Jauge de maturité architecturale 0-100",
            figure_counter,
            width_inches=5.2,
        )
        images_embedded += added
        figure_counter += added

    if "findings_severity" in chart_paths:
        added = _embed_picture(
            doc,
            chart_paths["findings_severity"],
            "Répartition des constats par criticité",
            "Graphique des constats par criticité",
            figure_counter,
            width_inches=5.2,
        )
        images_embedded += added
        figure_counter += added

    _add_styled_table(
        doc,
        ["Statut de conformité", "Nombre", "Part"],
        [
            [
                "CONFORME",
                str(stats.compliant),
                f"{(100.0 * stats.compliant / stats.total):.1f} %" if stats.total else "0.0 %",
            ],
            [
                "PARTIELLEMENT CONFORME",
                str(stats.partially_compliant),
                f"{(100.0 * stats.partially_compliant / stats.total):.1f} %" if stats.total else "0.0 %",
            ],
            [
                "NON CONFORME",
                str(stats.non_compliant),
                f"{(100.0 * stats.non_compliant / stats.total):.1f} %" if stats.total else "0.0 %",
            ],
            [
                "NON VÉRIFIABLE",
                str(stats.not_verifiable),
                f"{(100.0 * stats.not_verifiable / stats.total):.1f} %" if stats.total else "0.0 %",
            ],
            [
                "NON APPLICABLE",
                str(stats.not_applicable),
                f"{(100.0 * stats.not_applicable / stats.total):.1f} %" if stats.total else "0.0 %",
            ],
        ],
        semantic_cols={0},
    )

    doc.add_heading("Points forts relevés", level=2)
    if summary.strengths:
        _add_callout_box(
            doc,
            "Atouts architecturaux observés",
            "\n".join(f"• {s}" for s in summary.strengths),
            border_hex="16A34A",
            fill_hex="F0FDF4",
        )
    else:
        doc.add_paragraph("Aucun point fort explicite consigné.")

    doc.add_heading("Top 5 risques prioritaires", level=2)
    if results.risks:
        _add_styled_table(
            doc,
            ["ID", "Description", "Probabilité", "Impact", "Niveau", "Constats"],
            [
                [
                    r.risk_id,
                    r.description,
                    SEVERITY_FR[r.likelihood],
                    SEVERITY_FR[r.impact],
                    SEVERITY_FR[r.level],
                    ", ".join(r.related_findings) or "-",
                ]
                for r in _sorted_risks(results)[:5]
            ],
            semantic_cols={4},
        )
    else:
        doc.add_paragraph("Aucun risque formalisé.")

    # 3. Périmètre, méthodologie et limites
    doc.add_heading("2. Périmètre, méthodologie et limites", level=1)
    doc.add_paragraph(
        f"Audit réalisé sur '{meta.repository}' (commit: {meta.commit or '-'}, "
        f"empreinte dossier: {meta.directory_sha256 or '-'}) selon le référentiel "
        f"'{meta.referential}' v{meta.referential_version}."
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
    inv = results.inventory
    tech_rows = [
        ["Langages", ", ".join(str(x.get("name", x)) for x in inv.languages) or "-"],
        ["Frameworks", ", ".join(str(x.get("name", x)) for x in inv.frameworks) or "-"],
        ["Modules", ", ".join(str(x.get("name", x)) for x in inv.modules) or "-"],
        ["Datastores", ", ".join(str(x.get("name", x)) for x in inv.datastores) or "-"],
        ["Brokers", ", ".join(str(x.get("name", x)) for x in inv.brokers) or "-"],
        ["Services externes", ", ".join(str(x.get("name", x)) for x in inv.external_services) or "-"],
        ["Déploiement", ", ".join(str(x.get("kind", x.get("path", x))) for x in inv.deployment) or "-"],
    ]
    _add_styled_table(doc, ["Composant technique", "Éléments détectés"], tech_rows)

    # 5. Architecture existante
    doc.add_heading("4. Architecture existante", level=1)
    pngs, mmds = _load_diagrams(output_dir)
    if pngs:
        for png in pngs:
            friendly = _friendly_diagram_title(png.stem)
            doc.add_heading(friendly, level=2)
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

    # 6. Analyse détaillée par domaine
    doc.add_heading("5. Analyse détaillée par domaine", level=1)
    for chart_key, cap_txt in (
        ("domain_radar", "Profil de conformité par domaine (%)"),
        ("compliance_by_domain", "Répartition des statuts de conformité par domaine"),
        ("debt_hotspots", "Matrice des hotspots de dette technique (Complexité/Couplage × Churn Git)"),
    ):
        if chart_key in chart_paths:
            added = _embed_picture(
                doc,
                chart_paths[chart_key],
                cap_txt,
                cap_txt,
                figure_counter,
                width_inches=5.6,
            )
            images_embedded += added
            figure_counter += added

    # Par domaine : uniquement les exigences évaluées (écarts d'abord, puis conformités).
    # Les non vérifiables sont regroupées dans un tableau « À instruire », les non applicables en une ligne.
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
        doc.add_heading(domain, level=2)
        for entry in sorted(entries, key=lambda e: (evaluated_order[e.status], e.req_id)):
            status_fr = COMPLIANCE_STATUS_FR[entry.status]
            auto_note = (
                " (pré-évaluation automatique, à confirmer)"
                if entry.origin == "deterministic" and entry.human_review.status == HumanReviewStatus.PENDING
                else ""
            )
            _add_rich_paragraph(
                doc,
                f"**{status_fr} · {entry.req_id}** — {entry.requirement} : "
                f"{entry.justification or 'Voir matrice.'}{auto_note}",
                font_size=9.3,
            )
    if to_investigate:
        doc.add_heading(f"À instruire — {len(to_investigate)} exigence(s) non vérifiable(s)", level=2)
        doc.add_paragraph(
            "Exigences pour lesquelles aucune preuve n'a encore été établie. Les exigences bloquantes CAT "
            "sont listées en premier : tant qu'elles restent non vérifiables, la porte CAT n'est pas statuable."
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
    if not_applicable:
        doc.add_paragraph(
            "Non applicables : " + ", ".join(f"{e.req_id} ({e.justification})" for e in not_applicable) + "."
        )

    # 7. Sécurité, résilience, exploitabilité
    doc.add_heading("6. Sécurité, résilience et exploitabilité", level=1)
    sec_res_findings = [
        f
        for f in results.findings
        if any(
            kw in f.domain.lower()
            for kw in ("sécurité", "securite", "résilience", "resilience", "observabilité", "observabilite", "rgpd", "batch", "legacy")
        )
    ]
    if sec_res_findings:
        doc.add_paragraph(
            f"Synthèse transversale des {len(sec_res_findings)} constat(s) touchant la sécurité applicative, "
            "la conformité RGPD, la résilience d'exécution et l'observabilité opérationnelle :"
        )
        _add_styled_table(
            doc,
            ["ID", "Domaine", "Titre", "Criticité", "Priorité"],
            [
                [
                    f.finding_id,
                    f.domain,
                    display_finding_title(f.title),
                    SEVERITY_FR[f.severity],
                    f.priority.value,
                ]
                for f in sec_res_findings
            ],
            semantic_cols={3, 4},
        )
    else:
        doc.add_paragraph("Aucun constat spécifique enregistré dans les domaines sécurité/résilience/observabilité.")

    # 8. Matrice de conformité (Section PAYSAGE pour lisibilité optimale)
    _switch_orientation(doc, landscape=True)
    doc.add_heading("7. Matrice de conformité", level=1)
    _add_styled_table(
        doc,
        ["ID", "Domaine", "Exigence", "Statut", "Criticité", "Confiance", "Constats", "Revue humaine"],
        [
            [
                f"{c.req_id} [CAT]" if c.gate == "blocking_cat" else c.req_id,
                c.domain,
                c.requirement,
                COMPLIANCE_STATUS_FR[c.status],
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

    # 9. Registre des constats (cartes structurées)
    doc.add_heading("8. Registre des constats", level=1)
    if not results.findings:
        doc.add_paragraph("Aucun constat ouvert.")
    for f in _sorted_findings(results):
        clean_title = display_finding_title(f.title)
        doc.add_heading(
            _clean_md_inline(f"{f.finding_id} — {clean_title} ({SEVERITY_FR[f.severity]})"),
            level=2,
        )
        _add_styled_table(
            doc,
            ["Domaine & Statut", "Criticité & Priorité", "Confiance & Niveau", "Revue humaine"],
            [
                [
                    f"{f.domain} · {FINDING_STATUS_FR[f.status]}",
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
            f"**Observation :** {f.observation}\n"
            f"**Impact :** {f.impact}\n"
            f"**Recommandation :** {f.recommendation}\n"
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
            p_pr = doc.add_paragraph(f"Preuve ({loc}{f' · {proof.symbol}' if proof.symbol else ''}) :")
            p_pr.paragraph_format.keep_with_next = True
            _add_code_block(doc, proof.excerpt)

    # 10. Analyse des risques
    doc.add_heading("9. Analyse des risques", level=1)
    if "risk_heatmap" in chart_paths:
        added = _embed_picture(
            doc,
            chart_paths["risk_heatmap"],
            "Cartographie des risques (Probabilité × Impact)",
            "Heatmap des risques 4x4",
            figure_counter,
            width_inches=5.2,
        )
        images_embedded += added
        figure_counter += added

    if results.risks:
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

    # 11. Architecture cible et recommandations
    doc.add_heading("10. Architecture cible et recommandations", level=1)
    doc.add_paragraph(
        "La trajectoire cible est structurée par vague de priorité afin de traiter d'abord "
        "l'exposition sécurité (P0), puis le découplage modulaire (P1) et l'industrialisation des contrats et logs (P2–P3)."
    )
    prio_labels = {
        "P0": "Priorité P0 — Sécurisation critique immédiate",
        "P1": "Priorité P1 — Découplage architectural & garde-fous CI",
        "P2": "Priorité P2 — Contrats, migrations, RGPD & observabilité",
        "P3": "Priorité P3 — Hygiène & alignement opérationnel",
    }
    for prio_code, prio_title in prio_labels.items():
        group_f = [f for f in results.findings if f.priority.value == prio_code and f.status.value != "observation"]
        if not group_f:
            continue
        doc.add_heading(prio_title, level=2)
        for f in group_f:
            _add_rich_paragraph(
                doc,
                f"**{f.finding_id}** ({f.domain}) : {f.recommendation}",
                style="List Bullet",
                font_size=9.3,
            )

    # 12. Plan de remédiation P0-P3 (Section PAYSAGE)
    _switch_orientation(doc, landscape=True)
    doc.add_heading("11. Plan de remédiation P0–P3", level=1)
    if "remediation_roadmap" in chart_paths:
        added = _embed_picture(
            doc,
            chart_paths["remediation_roadmap"],
            "Feuille de route de remédiation P0–P3 (efforts estimés)",
            "Feuille de route P0-P3",
            figure_counter,
            width_inches=7.6,
        )
        images_embedded += added
        figure_counter += added

    if results.remediation_plan:
        ordered = sorted(
            results.remediation_plan,
            key=lambda a: (a.priority.value, not a.is_quick_win, a.action_id),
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
        f"Audit ID : {results.audit_id} · Repository : {meta.repository} · "
        f"Commit : {meta.commit or '-'} · Échantillonnage : {'Oui' if meta.sampling.is_sampled else 'Non'}."
    )
    doc.add_heading("Annexe B — Outils exécutés", level=2)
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
    if ev["items"]:
        _add_styled_table(
            doc,
            ["ID Preuve", "Type", "Chemin / Artefact", "Lignes", "Confiance"],
            [
                [
                    item["evidence_id"],
                    item["type"],
                    item.get("path") or item.get("artifact_path") or "-",
                    f"{item.get('start_line') or '-'}-{item.get('end_line') or '-'}",
                    item.get("confidence", "-"),
                ]
                for item in ev["items"]
            ],
        )
    proof_rows = [
        [
            f.finding_id,
            proof.path,
            f"{proof.start_line or '-'}-{proof.end_line or proof.start_line or '-'}",
            CONFIDENCE_FR[f.confidence],
        ]
        for f in results.findings
        for proof in f.proofs
    ]
    if proof_rows:
        doc.add_paragraph("Preuves citées par les constats (vérifiées verbatim sur la source lors de la QA) :")
        _add_styled_table(doc, ["Constat", "Fichier", "Lignes", "Confiance"], proof_rows)
    elif not ev["items"]:
        doc.add_paragraph("Index des preuves vide.")

    doc.add_heading("Annexe D — Vérification QA (Phase 8)", level=2)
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
    doc.save(str(docx_path))

    # Contrôle post-génération (réouverture du DOCX + absence de secrets en clair)
    reopened = verify_docx_no_secrets(docx_path, label="d'audit")
    heading1s = [p.text for p in reopened.paragraphs if p.style and p.style.name == "Heading 1"]

    return {
        "audience": "full",
        "heading1_count": len(heading1s),
        "total_sections": len(heading1s) + 1,  # 12 Heading 1 + Page de garde = 13 sections
        "table_count": len(reopened.tables),
        "images_embedded": images_embedded,
        "landscape_sections": sum(
            1 for s in reopened.sections if s.orientation == WD_ORIENT.LANDSCAPE
        ),
    }


def _build_markdown_overview(results: AuditResults, output_dir: Path, md_path: Path) -> None:
    meta = results.metadata
    summary = results.summary
    mat = summary.overall_maturity
    stats = summary.compliance_stats
    _, mmds = _load_diagrams(output_dir)

    lines = [
        f"# Architecture Overview — {meta.project}",
        "",
        f"- **Audit ID :** `{results.audit_id}`",
        f"- **Repository :** `{meta.repository}` (`{meta.branch or '-'}` @ `{meta.commit or meta.directory_sha256 or '-'}`)",
        f"- **Date :** {meta.audit_date.isoformat()}",
        f"- **Référentiel :** {meta.referential} (v{meta.referential_version})",
        f"- **Maturité :** {_maturity_sentence(summary, MATURITY_LEVEL_FR[mat.level]).removeprefix('Maturité globale : ')} · Non vérifiable : {summary.not_verifiable_rate * 100:.1f} %",
        "",
        "## Répartition de conformité",
        "",
        f"- CONFORME : {stats.compliant}",
        f"- PARTIELLEMENT CONFORME : {stats.partially_compliant}",
        f"- NON CONFORME : {stats.non_compliant}",
        f"- NON VÉRIFIABLE : {stats.not_verifiable}",
        f"- NON APPLICABLE : {stats.not_applicable}",
        "",
    ]

    if summary.strengths:
        lines.append("## Points forts")
        lines.append("")
        for s in summary.strengths:
            lines.append(f"- {s}")
        lines.append("")

    if mmds:
        lines.append("## Diagrammes d'architecture")
        lines.append("")
        for mmd in mmds:
            lines.append(f"### {mmd.stem}")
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

    priority_actions = [a for a in results.remediation_plan if a.priority.value in ("P0", "P1")]
    if priority_actions:
        lines.append("## Actions prioritaires (P0 / P1)")
        lines.append("")
        for act in priority_actions:
            lines.append(
                f"- **[{act.priority.value}] {act.action_id} — {act.title}** "
                f"({act.effort_estimate.min_days:g}–{act.effort_estimate.max_days:g} j-h estimés)"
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
            )
        generated["docx"] = str(docx_path)

        if convert_pdf:
            pdf_path, pdf_err = convert_docx_to_pdf(docx_path, out)
            if pdf_path is not None:
                generated["pdf"] = str(pdf_path)
            elif pdf_err:
                limitations.append(pdf_err)

    if "md" in formats:
        md_path = out / "architecture-overview.md"
        _build_markdown_overview(results, out, md_path)
        generated["md"] = str(md_path)

    if "html" in formats:
        diag_pngs, _ = _load_diagrams(out)
        html_path = build_html_dashboard(
            results=results,
            output_dir=out,
            chart_paths=chart_paths,
            diagram_paths=diag_pngs,
            baseline_results=baseline_results,
        )
        generated["html"] = str(html_path)

    return {
        "generated_files": generated,
        "charts": {k: str(v) for k, v in chart_paths.items()},
        "qa_valid": qa_report["valid"],
        "checks": checks,
        "limitations": limitations,
    }
