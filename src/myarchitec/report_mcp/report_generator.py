"""Génération du rapport Word (.docx) et de la synthèse Markdown (`architecture-overview.md`)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
import json
from pathlib import Path
import shutil
import subprocess
from typing import Any, Literal

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Inches, Pt, RGBColor

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.labels import (
    COMPLIANCE_STATUS_FR,
    CONFIDENCE_FR,
    FINDING_STATUS_FR,
    HUMAN_REVIEW_FR,
    INFO_LEVEL_FR,
    MATURITY_LEVEL_FR,
    SEVERITY_FR,
)
from myarchitec.common.models import AuditResults
from myarchitec.common.redaction import contains_unredacted_secret, redact_text
from myarchitec.common.workspace import prepare_output_dir

from .evidence import get_evidence
from .template_builder import PRIMARY_HEX, build_default_template, default_template_path
from .validator import validate_results

MAX_EXCERPT_LINES = 15


def _set_cell_shading(cell, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    for existing in tc_pr.findall(qn("w:shd")):
        tc_pr.remove(existing)
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    tc_pr.append(shd)


def _set_cell_margins(cell, top: int = 80, bottom: int = 80, left: int = 120, right: int = 120) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tc_mar.append(node)
    tc_pr.append(tc_mar)


def _set_table_borders(table) -> None:
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for name in ("top", "left", "bottom", "right", "insideH", "insideV"):
        b = OxmlElement(f"w:{name}")
        b.set(qn("w:val"), "single")
        b.set(qn("w:sz"), "4")
        b.set(qn("w:space"), "0")
        b.set(qn("w:color"), "D1D5DB")
        borders.append(b)
    tbl_pr.append(borders)


def _mark_header_row(row) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    tr_pr.append(OxmlElement("w:tblHeader"))


def _add_styled_table(
    doc: Document,
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
) -> None:
    table = doc.add_table(rows=1 + len(rows), cols=len(headers))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(table)

    hdr_row = table.rows[0]
    _mark_header_row(hdr_row)
    for col_idx, header_text in enumerate(headers):
        cell = hdr_row.cells[col_idx]
        _set_cell_shading(cell, PRIMARY_HEX)
        _set_cell_margins(cell)
        p = cell.paragraphs[0]
        p.paragraph_format.space_after = Pt(0)
        run = p.add_run(header_text)
        run.bold = True
        run.font.size = Pt(9)
        run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)

    for row_idx, row_vals in enumerate(rows):
        row = table.rows[1 + row_idx]
        bg = "F8FAFC" if row_idx % 2 == 1 else "FFFFFF"
        for col_idx, val in enumerate(row_vals):
            cell = row.cells[col_idx]
            _set_cell_shading(cell, bg)
            _set_cell_margins(cell)
            p = cell.paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            run = p.add_run(str(val))
            run.font.size = Pt(9)

    doc.add_paragraph()


def _add_code_block(doc: Document, code_text: str) -> tuple[str, bool]:
    lines = redact_text(code_text).text.splitlines()
    truncated = len(lines) > MAX_EXCERPT_LINES
    shown = lines[:MAX_EXCERPT_LINES]
    body = "\n".join(shown)
    if truncated:
        body += f"\n... [extrait tronqué à {MAX_EXCERPT_LINES} lignes — voir dossier evidence/]"
    doc.add_paragraph(body, style="CodeBlock")
    return body, truncated


def _add_toc_block(doc: Document) -> None:
    p = doc.add_paragraph()
    run = p.add_run()
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = ' TOC \\o "1-3" \\h \\z \\u '
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(qn("w:fldCharType"), "separate")
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    run._r.append(fld_begin)
    run._r.append(instr)
    run._r.append(fld_sep)
    run._r.append(fld_end)


def _set_picture_alt_text(inline_shape, alt_text: str) -> None:
    doc_pr = inline_shape._inline.docPr
    doc_pr.set("descr", alt_text)


def _load_diagrams(output_dir: Path) -> tuple[list[Path], list[Path]]:
    diagrams_dir = output_dir / "evidence" / "diagrams"
    if not diagrams_dir.exists():
        return [], []
    pngs = sorted(diagrams_dir.glob("*.png"))
    mmds = sorted(diagrams_dir.glob("*.mmd"))
    return pngs, mmds


def _build_docx(
    results: AuditResults,
    output_dir: Path,
    docx_path: Path,
    template_file: Path,
    qa_report: dict[str, Any],
) -> dict[str, Any]:
    doc = Document(str(template_file))
    meta = results.metadata
    summary = results.summary
    mat = summary.overall_maturity
    stats = summary.compliance_stats

    # Mettre à jour l'en-tête avec le nom du projet et la classification
    for section in doc.sections:
        header_p = section.header.paragraphs[0]
        header_p.text = f"Audit d'architecture — {meta.project} | {meta.classification}"

    # 1. Page de garde
    title_p = doc.add_paragraph()
    title_p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    title_p.paragraph_format.space_before = Pt(36)
    trun = title_p.add_run("Rapport d'audit d'architecture logicielle")
    trun.font.size = Pt(24)
    trun.font.bold = True
    trun.font.color.rgb = RGBColor(0x1B, 0x36, 0x5D)

    sub_p = doc.add_paragraph()
    srun = sub_p.add_run(meta.project)
    srun.font.size = Pt(16)
    srun.font.color.rgb = RGBColor(0x2B, 0x4C, 0x7E)

    _add_styled_table(
        doc,
        ["Propriété", "Valeur"],
        [
            ["Identifiant d'audit", results.audit_id],
            ["Projet", f"{meta.project} ({meta.project_slug})"],
            ["Repository", meta.repository],
            ["Branche / Commit", f"{meta.branch or '-'} / {meta.commit or meta.directory_sha256 or '-'}"],
            ["Date de l'audit", meta.audit_date.isoformat()],
            ["Référentiel", f"{meta.referential} (v{meta.referential_version})"],
            ["Classification", meta.classification],
            ["Version du schéma", results.schema_version],
        ],
    )
    doc.add_heading("Table des matières", level=2)
    _add_toc_block(doc)
    doc.add_page_break()

    # 2. Synthèse exécutive
    doc.add_heading("1. Synthèse exécutive", level=1)
    level_fr = MATURITY_LEVEL_FR[mat.level]
    indicative_note = " (score indicatif : > 25 % non vérifiable)" if mat.is_indicative else ""
    capped_note = " (plafonné par constat CRITIQUE ouvert)" if mat.capped_by_critical_finding else ""
    doc.add_paragraph(
        f"Maturité globale : {level_fr} ({mat.score_0_100}/100){indicative_note}{capped_note}. "
        f"Taux d'exigences non vérifiables : {summary.not_verifiable_rate * 100:.1f} %. "
        f"Constats recensés : {len(results.findings)} "
        f"(Critique: {summary.findings_by_severity.critical}, "
        f"Élevée: {summary.findings_by_severity.high}, "
        f"Moyenne: {summary.findings_by_severity.medium}, "
        f"Faible: {summary.findings_by_severity.low})."
    )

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
    )

    doc.add_heading("Points forts relevés", level=2)
    if summary.strengths:
        for strength in summary.strengths:
            doc.add_paragraph(strength, style="List Bullet")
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
                for r in results.risks[:5]
            ],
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
        doc.add_heading("Limites et contrôles non exécutés", level=2)
        for lim in meta.limitations:
            doc.add_paragraph(lim, style="List Bullet")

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
    images_embedded = 0
    if pngs:
        for idx, png in enumerate(pngs, start=1):
            doc.add_heading(f"Diagramme {idx} : {png.stem}", level=2)
            pic_p = doc.add_paragraph()
            run = pic_p.add_run()
            inline = run.add_picture(str(png), width=Inches(6.0))
            _set_picture_alt_text(inline, f"Diagramme d'architecture {png.stem}")
            cap = doc.add_paragraph(f"Figure {idx} — {png.stem} (source : {png.name})")
            cap.italic = True
            images_embedded += 1
    elif mmds:
        doc.add_paragraph(
            "Aucun rendu PNG disponible ; les sources Mermaid générées depuis les éléments observés figurent ci-dessous."
        )
        for mmd in mmds:
            doc.add_heading(f"Diagramme Mermaid : {mmd.stem}", level=2)
            _add_code_block(doc, mmd.read_text(encoding="utf-8"))
    else:
        doc.add_paragraph("Aucun diagramme généré dans `evidence/diagrams/` pour cet audit.")

    # 6. Analyse détaillée par domaine
    doc.add_heading("5. Analyse détaillée par domaine", level=1)
    by_domain: dict[str, list] = defaultdict(list)
    for entry in results.compliance_matrix:
        by_domain[entry.domain].append(entry)
    for domain, entries in sorted(by_domain.items()):
        doc.add_heading(domain, level=2)
        for entry in entries:
            status_fr = COMPLIANCE_STATUS_FR[entry.status]
            doc.add_paragraph(
                f"[{status_fr}] {entry.req_id} — {entry.requirement} : {entry.justification or 'Voir matrice.'}"
            )

    # 7. Sécurité, résilience, exploitabilité
    doc.add_heading("6. Sécurité, résilience et exploitabilité", level=1)
    sec_res_findings = [
        f
        for f in results.findings
        if any(
            kw in f.domain.lower()
            for kw in ("sécurité", "securite", "résilience", "resilience", "observabilité", "observabilite")
        )
    ]
    if sec_res_findings:
        _add_styled_table(
            doc,
            ["ID", "Domaine", "Titre", "Criticité", "Priorité"],
            [
                [
                    f.finding_id,
                    f.domain,
                    f.title,
                    f"[{SEVERITY_FR[f.severity]}] {SEVERITY_FR[f.severity]}",
                    f.priority.value,
                ]
                for f in sec_res_findings
            ],
        )
    else:
        doc.add_paragraph("Aucun constat spécifique enregistré dans les domaines sécurité/résilience/observabilité.")

    # 8. Matrice de conformité
    doc.add_heading("7. Matrice de conformité", level=1)
    _add_styled_table(
        doc,
        ["ID", "Domaine", "Exigence", "Statut", "Criticité", "Confiance", "Constats", "Revue humaine"],
        [
            [
                c.req_id,
                c.domain,
                c.requirement,
                f"[{COMPLIANCE_STATUS_FR[c.status]}]",
                SEVERITY_FR[c.severity],
                CONFIDENCE_FR[c.confidence],
                ", ".join(c.finding_ids) or "-",
                HUMAN_REVIEW_FR[c.human_review.status],
            ]
            for c in results.compliance_matrix
        ],
    )

    # 9. Registre des constats
    doc.add_heading("8. Registre des constats", level=1)
    if not results.findings:
        doc.add_paragraph("Aucun constat ouvert.")
    for f in results.findings:
        doc.add_heading(
            f"{f.finding_id} — {f.title} [{SEVERITY_FR[f.severity]}]",
            level=2,
        )
        doc.add_paragraph(
            f"Domaine : {f.domain} · Statut : [{FINDING_STATUS_FR[f.status]}] · "
            f"Confiance : {CONFIDENCE_FR[f.confidence]} · Niveau : {INFO_LEVEL_FR[f.info_level]} · "
            f"Priorité : {f.priority.value} · Revue humaine : {HUMAN_REVIEW_FR[f.human_review.status]}"
        )
        doc.add_paragraph(f"Observation : {f.observation}")
        doc.add_paragraph(f"Impact : {f.impact}")
        doc.add_paragraph(f"Recommandation : {f.recommendation}")
        doc.add_paragraph(f"Critère d'acceptation : {f.acceptance_criteria}")
        for proof in f.proofs:
            loc = proof.path
            if proof.start_line is not None:
                loc += f":{proof.start_line}"
                if proof.end_line is not None and proof.end_line != proof.start_line:
                    loc += f"-{proof.end_line}"
            doc.add_paragraph(f"Preuve ({loc}{f' · {proof.symbol}' if proof.symbol else ''}) :")
            _add_code_block(doc, proof.excerpt)

    # 10. Analyse des risques
    doc.add_heading("9. Analyse des risques", level=1)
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
                    f"[{SEVERITY_FR[r.level]}]",
                    ", ".join(r.related_findings) or "-",
                ]
                for r in results.risks
            ],
        )
    else:
        doc.add_paragraph("Aucun risque enregistré.")

    # 11. Architecture cible et recommandations
    doc.add_heading("10. Architecture cible et recommandations", level=1)
    doc.add_paragraph(
        "Les propositions ci-dessous constituent une trajectoire d'évolution incrémentale "
        "et doivent être validées lors de la revue d'architecture."
    )
    for f in results.findings:
        doc.add_paragraph(
            f"[{f.priority.value}] {f.finding_id} ({f.domain}) : {f.recommendation}",
            style="List Bullet",
        )

    # 12. Plan de remédiation P0-P3
    doc.add_heading("11. Plan de remédiation P0–P3", level=1)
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
                    f"{a.effort_estimate.min_days:g}–{a.effort_estimate.max_days:g} j (estimation)",
                    ", ".join(a.related_findings) or "-",
                    a.acceptance_criteria,
                ]
                for a in ordered
            ],
        )
    else:
        doc.add_paragraph("Aucune action de remédiation définie.")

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
    else:
        doc.add_paragraph("Index des preuves vide.")

    doc.add_heading("Annexe D — Vérification QA (Phase 8)", level=2)
    doc.add_paragraph(
        f"Statut QA : {'VALIDE' if qa_report.get('valid') else 'NON VALIDE'} · "
        f"Exigences vérifiées : {qa_report.get('checked_counts', {}).get('requirements', 0)} · "
        f"Preuves vérifiées : {qa_report.get('checked_counts', {}).get('proofs_verified', 0)}."
    )

    doc.save(str(docx_path))

    # Contrôle post-génération (réouverture du DOCX + absence de secrets en clair)
    reopened = Document(str(docx_path))
    heading1s = [p.text for p in reopened.paragraphs if p.style and p.style.name == "Heading 1"]
    all_text = "\n".join(p.text for p in reopened.paragraphs)
    for tbl in reopened.tables:
        for row in tbl.rows:
            for cell in row.cells:
                all_text += "\n" + cell.text

    leaked = contains_unredacted_secret(all_text)
    if leaked:
        docx_path.unlink(missing_ok=True)
        raise AuditError(
            ErrorCode.SECRET_EXPOSURE_BLOCKED,
            f"Secret non masqué détecté dans le rapport DOCX généré: {', '.join(leaked)}.",
        )

    return {
        "heading1_count": len(heading1s),
        "total_sections": len(heading1s) + 1,  # 12 Heading 1 + Page de garde = 13 sections
        "table_count": len(reopened.tables),
        "images_embedded": images_embedded,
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
        f"- **Maturité :** **{MATURITY_LEVEL_FR[mat.level]}** ({mat.score_0_100}/100) · Non vérifiable : {summary.not_verifiable_rate * 100:.1f} %",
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
    formats: Sequence[Literal["docx", "md"]] = ("docx", "md"),
    template_path: str | Path | None = None,
    skip_validation: bool = False,
    convert_pdf: bool = False,
) -> dict[str, Any]:
    """Valide `audit-results.json` puis génère les livrables DOCX et/ou Markdown."""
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
    generated: dict[str, str] = {}
    checks: dict[str, Any] = {}
    limitations: list[str] = []

    if "docx" in formats:
        tpl = Path(template_path) if template_path else default_template_path()
        if not tpl.exists():
            tpl = build_default_template(tpl)
        docx_name = f"audit-architecture-{results.metadata.project_slug}-{results.metadata.audit_date.isoformat()}.docx"
        docx_path = out / docx_name
        checks["docx"] = _build_docx(results, out, docx_path, tpl, qa_report)
        generated["docx"] = str(docx_path)

        if convert_pdf:
            soffice = shutil.which("soffice")
            if soffice:
                proc = subprocess.run(
                    [soffice, "--headless", "--convert-to", "pdf", "--outdir", str(out), str(docx_path)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )
                pdf_path = docx_path.with_suffix(".pdf")
                if proc.returncode == 0 and pdf_path.exists():
                    generated["pdf"] = str(pdf_path)
                else:
                    limitations.append(f"Conversion PDF échouée: {proc.stderr.strip()}")
            else:
                limitations.append("Conversion PDF ignorée : `soffice` absent du PATH.")

    if "md" in formats:
        md_path = out / "architecture-overview.md"
        _build_markdown_overview(results, out, md_path)
        generated["md"] = str(md_path)

    return {
        "generated_files": generated,
        "qa_valid": qa_report["valid"],
        "checks": checks,
        "limitations": limitations,
    }
