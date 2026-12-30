"""Génération du dossier de spécifications fonctionnelles & techniques au format Word (.docx)."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.redaction import contains_unredacted_secret
from myarchitec.common.workspace import prepare_output_dir

from .bootstrap import _slugify
from .docx_theme import (
    _apply_fixed_table_layout,
    add_callout_box,
    add_cover_page,
    add_kpi_cards,
    add_rich_runs,
    add_styled_table,
    clean_md_inline,
    convert_docx_to_pdf,
    embed_picture,
    ensure_a4_section,
    ensure_orientation,
    is_landscape_active,
    populate_toc,
    safe_save_docx,
    set_cell_margins,
    set_cell_shading,
    set_header_text,
    set_table_borders,
    translate_spec_token_fr,
    verify_docx_no_secrets,
)
from .html_dashboard import build_specs_html_dashboard
from .spec_charts import _is_separator_row, _split_md_row
from .template_builder import PRIMARY_HEX, build_default_template, default_template_path

if TYPE_CHECKING:
    from myarchitec.daa.figures import RenderedFigure

SPEC_FILENAMES = (
    "01-project-overview.md",
    "02-functional-specifications.md",
    "03-technical-specifications.md",
)


def _render_use_case_card(doc: Document, heading_text: str, block_lines: list[str]) -> None:
    """Rend un cas d'usage `### UC-xxx — ...` sous forme de carte + fiche structurée."""
    p_hdr = doc.add_paragraph()
    p_hdr.paragraph_format.space_before = Pt(8)
    p_hdr.paragraph_format.space_after = Pt(3)
    p_hdr.paragraph_format.keep_with_next = True
    p_hdr.paragraph_format.left_indent = Cm(0.15)
    p_pr = p_hdr._element.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), "EFF6FF")
    p_pr.append(shd)
    p_bdr = OxmlElement("w:pBdr")
    left_b = OxmlElement("w:left")
    left_b.set(qn("w:val"), "single")
    left_b.set(qn("w:sz"), "24")
    left_b.set(qn("w:space"), "8")
    left_b.set(qn("w:color"), PRIMARY_HEX)
    p_bdr.append(left_b)
    p_pr.append(p_bdr)
    r_title = p_hdr.add_run(f" {clean_md_inline(heading_text)}")
    r_title.bold = True
    r_title.font.size = Pt(10.5)
    r_title.font.color.rgb = RGBColor(0x1B, 0x36, 0x5D)

    fields: list[tuple[str, str]] = []
    current_key: str | None = None
    current_parts: list[str] = []

    def _flush() -> None:
        nonlocal current_key, current_parts
        if current_key is not None:
            fields.append((current_key, "\n".join(current_parts).strip()))
            current_key = None
            current_parts = []

    for raw in block_lines:
        s = raw.strip()
        if not s:
            continue
        m_kv = re.match(r"^-\s+\*\*([^*]+)\*\*\s*:\s*(.*)$", s)
        if m_kv:
            _flush()
            current_key = m_kv.group(1).strip()
            val = m_kv.group(2).strip()
            if current_key.lower().startswith(("fonctionnalit", "niveau")):
                val = re.sub(
                    r"\b(fact|deduction|hypothesis)\b",
                    lambda m: translate_spec_token_fr(m.group(1)),
                    val,
                    flags=re.I,
                )
            if val:
                current_parts.append(val)
        elif current_key is not None:
            sub = re.sub(r"^-\s+", "• ", s)
            current_parts.append(sub)
        else:
            fields.append(("Détail", s))
    _flush()

    if not fields:
        return

    table = doc.add_table(rows=len(fields), cols=2)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    set_table_borders(table)
    # Sans grille verrouillée, les libellés prenaient la moitié de la page.
    _apply_fixed_table_layout(table, (3.6, 13.2))
    for idx, (k, v) in enumerate(fields):
        row = table.rows[idx]
        c_key, c_val = row.cells[0], row.cells[1]
        c_key.width = Cm(3.6)
        c_val.width = Cm(13.2)
        set_cell_shading(c_key, "F1F5F9")
        set_cell_shading(c_val, "FFFFFF" if idx % 2 == 0 else "F8FAFC")
        set_cell_margins(c_key, top=65, bottom=65, left=100, right=100)
        set_cell_margins(c_val, top=65, bottom=65, left=105, right=105)

        pk = c_key.paragraphs[0]
        pk.paragraph_format.space_after = Pt(0)
        rk = pk.add_run(clean_md_inline(k))
        rk.bold = True
        rk.font.size = Pt(8.5)
        rk.font.color.rgb = RGBColor(0x1B, 0x36, 0x5D)

        lines_v = v.splitlines() or ["-"]
        for l_idx, lv in enumerate(lines_v):
            pv = c_val.paragraphs[0] if l_idx == 0 else c_val.add_paragraph()
            pv.paragraph_format.space_after = Pt(1.5 if l_idx + 1 < len(lines_v) else 0)
            pv.paragraph_format.line_spacing = 1.08
            add_rich_runs(pv, lv, font_size=8.4)

    doc.add_paragraph()


def _render_markdown_document(
    doc: Document,
    md_text: str,
    *,
    mermaid_lookup: dict[int, list[RenderedFigure]],
    figure_counter: int,
    extra_after_h2: dict[str, tuple[Path, str, str, bool]] | None = None,
    callout_h3_prefixes: tuple[str, ...] = (),
    default_landscape: bool = False,
    section_prefix: str = "",
) -> tuple[int, int]:
    """Rend un document Markdown dans Word en regroupant proprement Portrait et Paysage."""
    lines = md_text.splitlines()
    i = 0
    mermaid_idx = 0
    images_added = 0
    current_h2 = ""
    pending_extra: tuple[Path, str, str, bool] | None = None

    ensure_orientation(doc, default_landscape)

    def _flush_pending_extra() -> None:
        nonlocal figure_counter, images_added, pending_extra
        if pending_extra is not None:
            img_path, caption, alt, use_landscape = pending_extra
            if img_path.is_file():
                ensure_orientation(doc, use_landscape)
                added = embed_picture(
                    doc,
                    img_path,
                    caption,
                    alt,
                    figure_counter,
                    width_inches=(9.1 if use_landscape else 6.1),
                )
                images_added += added
                figure_counter += added
            pending_extra = None

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        if stripped.startswith("# "):
            i += 1
            continue

        # Bloc de code (Mermaid -> Figure PNG ; autre -> CodeBlock)
        if stripped.startswith("```"):
            lang = stripped[3:].strip().lower()
            buf: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            i += 1
            if lang == "mermaid":
                mermaid_idx += 1
                parts = mermaid_lookup.get(mermaid_idx, [])
                for k, fig in enumerate(parts, 1):
                    use_ls = default_landscape or fig.landscape
                    ensure_orientation(doc, use_ls)
                    part = f" ({k}/{len(parts)})" if len(parts) > 1 else ""
                    added = embed_picture(
                        doc,
                        fig.path,
                        f"Diagramme — {current_h2 or 'Flux'}{part}",
                        f"Diagramme {current_h2}{part}",
                        figure_counter,
                        width_inches=(9.1 if use_ls else 6.6),
                    )
                    images_added += added
                    figure_counter += added
                if parts:
                    ensure_orientation(doc, default_landscape)
            else:
                code_txt = "\n".join(buf)
                if code_txt.strip():
                    doc.add_paragraph(code_txt, style="CodeBlock")
            continue

        # H2 : renumérotation hiérarchique cohérente (`2.1`, `3.1`, `4.1`...)
        if stripped.startswith("## "):
            _flush_pending_extra()
            raw_h2 = clean_md_inline(stripped[3:])
            if section_prefix:
                raw_h2 = re.sub(r"^(\d+)\.\s+", rf"{section_prefix}.\1 ", raw_h2)
            current_h2 = raw_h2
            doc.add_heading(current_h2, level=2)
            if extra_after_h2:
                low_h2 = current_h2.lower()
                for key_kw, payload in extra_after_h2.items():
                    if key_kw.lower() in low_h2:
                        pending_extra = payload
                        break
            i += 1
            continue

        # H3 (cartes UC-* en Portrait, encadrés Callout)
        if stripped.startswith("### "):
            h3_title = clean_md_inline(stripped[4:])
            if re.match(r"^UC-\d+\b", h3_title):
                ensure_orientation(doc, False)
                block: list[str] = []
                i += 1
                while i < len(lines):
                    nxt = lines[i].strip()
                    if nxt.startswith(("## ", "### ", "```")):
                        break
                    block.append(lines[i])
                    i += 1
                _render_use_case_card(doc, h3_title, block)
                continue

            if any(h3_title.lower().startswith(pref.lower()) for pref in callout_h3_prefixes):
                ensure_orientation(doc, False)
                bullets: list[str] = []
                i += 1
                while i < len(lines):
                    nxt = lines[i].strip()
                    if nxt.startswith(("## ", "### ", "```", "|")):
                        break
                    if nxt:
                        cleaned = re.sub(r"^[-*]\s+", "• ", clean_md_inline(nxt))
                        bullets.append(cleaned)
                    i += 1
                add_callout_box(
                    doc,
                    h3_title,
                    "\n".join(bullets) if bullets else "Aucun élément renseigné.",
                    border_hex="D97706",
                    fill_hex="FFFBEB",
                )
                continue

            doc.add_heading(h3_title, level=3)
            i += 1
            continue

        # H4 : sous-titre gras sans marqueurs bruts
        if stripped.startswith("#### "):
            p_h4 = doc.add_paragraph()
            p_h4.paragraph_format.space_before = Pt(6)
            p_h4.paragraph_format.space_after = Pt(2)
            p_h4.paragraph_format.keep_with_next = True
            r_h4 = p_h4.add_run(clean_md_inline(stripped[5:]))
            r_h4.bold = True
            r_h4.font.size = Pt(10)
            r_h4.font.color.rgb = RGBColor(0x2B, 0x4C, 0x7E)
            i += 1
            continue

        # Blockquote (`> ...`, ex. bandeau Brouillon non instruit) -> Callout ambre
        if stripped.startswith("> "):
            bq_lines: list[str] = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                bq_lines.append(re.sub(r"^>\s?", "", lines[i].strip()))
                i += 1
            # La barre de navigation entre fichiers Markdown n'a pas d'objet dans un document unique.
            bq_text = "\n".join(ln for ln in bq_lines if ln.strip() and not ln.startswith("[01 Vue d'ensemble]("))
            if not bq_text:
                continue
            add_callout_box(
                doc,
                "Avertissement éditorial",
                bq_text,
                border_hex="D97706",
                fill_hex="FFFBEB",
            )
            continue

        # Tableau Markdown (respecte l'orientation courante de la partie pour éviter le yo-yo Portrait/Paysage)
        if stripped.startswith("|") and i + 1 < len(lines) and lines[i + 1].strip().startswith("|"):
            headers = _split_md_row(lines[i])
            sep = _split_md_row(lines[i + 1])
            if len(headers) >= 2 and _is_separator_row(sep):
                rows: list[list[str]] = []
                j = i + 2
                while j < len(lines) and lines[j].strip().startswith("|"):
                    cells = _split_md_row(lines[j])
                    if len(cells) < len(headers):
                        cells.extend([""] * (len(headers) - len(cells)))
                    elif len(cells) > len(headers):
                        cells = cells[: len(headers)]
                    rows.append(cells)
                    j += 1
                use_ls = is_landscape_active(doc)
                norm_rows = [[translate_spec_token_fr(c) for c in row] for row in rows]
                add_styled_table(
                    doc,
                    headers,
                    norm_rows,
                    auto_semantic=True,
                    landscape=use_ls,
                    rich_inline=True,
                )
                i = j
                _flush_pending_extra()
                continue

        if stripped.startswith(("- ", "* ")):
            p = doc.add_paragraph(style="List Bullet")
            p.paragraph_format.space_after = Pt(2.5)
            add_rich_runs(p, stripped[2:], font_size=9.3)
            i += 1
            continue

        m_num = re.match(r"^(\d+\.)\s+(.+)$", stripped)
        if m_num:
            p = doc.add_paragraph(style="List Number")
            p.paragraph_format.space_after = Pt(2.5)
            add_rich_runs(p, m_num.group(2), font_size=9.3)
            i += 1
            continue

        para_parts = [stripped]
        i += 1
        while i < len(lines):
            nxt = lines[i].strip()
            if not nxt or nxt.startswith(("#", "```", "|", "- ", "* ")) or re.match(r"^\d+\.\s+", nxt):
                break
            para_parts.append(nxt)
            i += 1
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(5)
        add_rich_runs(p, " ".join(para_parts), font_size=9.6)

    _flush_pending_extra()
    return figure_counter, images_added


def _extract_meta_bullet(doc01_text: str, key_pattern: str, default: str = "-") -> str:
    m = re.search(
        rf"^\s*-\s*\*\*(?:{key_pattern})\*\*\s*:\s*(.+)$",
        doc01_text,
        re.IGNORECASE | re.MULTILINE,
    )
    if m and m.group(1):
        return clean_md_inline(m.group(1))
    return default


def _extract_purpose_paragraph(doc01_text: str) -> str:
    m = re.search(r"^##\s+2\.\s+[^\n]+\n+(.*?)(?=^##\s+|\Z)", doc01_text, re.MULTILINE | re.DOTALL)
    if not m:
        return ""
    body_lines = [
        clean_md_inline(ln)
        for ln in m.group(1).strip().splitlines()
        if ln.strip() and not ln.strip().startswith("```")
    ]
    return "\n".join(ln for ln in body_lines[:8] if ln)


def _find_audit_diagrams(audit_results_path: Path | None) -> list[tuple[Path, str]]:
    if audit_results_path is None:
        return []
    diag_dir = audit_results_path.parent / "evidence" / "diagrams"
    if not diag_dir.is_dir():
        return []
    selected: list[tuple[Path, str]] = []
    for preferred, caption in (
        ("dependency-graph.png", "Graphe des dépendances internes issu de l'audit statique"),
        ("containers.png", "Vue conteneurs & modules issue de l'audit"),
        ("kafka-flow.png", "Flux Kafka : services producteurs, topics, consommateurs et bases de données"),
    ):
        cand = diag_dir / preferred
        if cand.is_file():
            selected.append((cand, caption))
    seq_count = 0
    for seq in sorted(diag_dir.glob("sequence-*.png")):
        selected.append((seq, f"Diagramme de séquence — {seq.stem.replace('sequence-', '')}"))
        seq_count += 1
        if seq_count >= 2:
            break
    return selected


def generate_spec_docx(
    output_dir: str | Path,
    project_name: str | None = None,
    audit_results_path: str | Path | None = None,
    template_path: str | Path | None = None,
    include_audit_diagrams: bool = True,
    convert_pdf: bool = False,
    generate_html: bool = True,
) -> dict[str, Any]:
    """Génère le dossier Word (.docx), les figures PNG et le HTML autonome des spécifications."""
    out = prepare_output_dir(Path(output_dir), create_evidence=False)

    docs_text: dict[str, str] = {}
    for fname in SPEC_FILENAMES:
        fpath = out / fname
        if not fpath.is_file():
            raise AuditError(
                ErrorCode.INVALID_INPUT,
                f"Document de spécification introuvable: '{fpath}'.",
                {"missing_file": fname},
            )
        txt = fpath.read_text(encoding="utf-8", errors="replace")
        leaked = contains_unredacted_secret(txt)
        if leaked:
            raise AuditError(
                ErrorCode.SECRET_EXPOSURE_BLOCKED,
                f"Secret non masqué détecté dans '{fname}': {', '.join(leaked)}.",
                {"file": fname, "secret_types": leaked},
            )
        docs_text[fname] = txt

    trace_path = out / "spec-traceability.json"
    traceability: dict[str, Any] | None = None
    if trace_path.is_file():
        traceability = json.loads(trace_path.read_text(encoding="utf-8"))

    resolved_audit_path: Path | None = None
    if audit_results_path:
        cand = Path(audit_results_path).expanduser().resolve()
        if not cand.is_file():
            raise AuditError(
                ErrorCode.INVALID_INPUT,
                f"Fichier audit-results.json introuvable: '{cand}'.",
                {"audit_results_path": str(cand)},
            )
        resolved_audit_path = cand
    elif (out.parent / "audit-results.json").is_file():
        resolved_audit_path = (out.parent / "audit-results.json").resolve()

    audit_data: dict[str, Any] | None = None
    if resolved_audit_path is not None:
        audit_data = json.loads(resolved_audit_path.read_text(encoding="utf-8"))

    from .spec_figures import generate_spec_visuals

    visuals = generate_spec_visuals(
        docs_text=docs_text,
        traceability=traceability,
        output_dir=out,
        audit_data=audit_data,
    )
    metrics = visuals["metrics"]
    charts: dict[str, Path] = visuals["charts"]

    # Alignement d'identité : si lié à un audit, toujours partager son project_slug pour éviter tout doublon DOCX
    audit_slug = str((audit_data or {}).get("metadata", {}).get("project_slug") or "").strip()
    if project_name:
        resolved_project = str(project_name)
        slug = audit_slug or _slugify(resolved_project)
    elif audit_slug:
        resolved_project = str(metrics["project_name"] or audit_data["metadata"].get("project") or "Projet")
        slug = audit_slug
    else:
        resolved_project = str(metrics["project_name"] or "Projet")
        slug = _slugify(resolved_project)

    gen_date = str(metrics.get("generated_at") or date.today().isoformat())
    docx_path = out / f"specifications-{slug}-{gen_date}.docx"

    tpl = Path(template_path) if template_path else default_template_path()
    if not tpl.exists():
        tpl = build_default_template(tpl)

    doc = Document(str(tpl))
    for section in doc.sections:
        ensure_a4_section(section, landscape=(section.orientation == WD_ORIENT.LANDSCAPE))
        set_header_text(section, f"Spécifications fonctionnelles & techniques — {resolved_project}")

    doc01 = docs_text["01-project-overview.md"]
    doc02 = docs_text["02-functional-specifications.md"]
    doc03 = docs_text["03-technical-specifications.md"]

    source_val = _extract_meta_bullet(doc01, "Source", "-")
    vol_val = _extract_meta_bullet(doc01, "Volumétrie", "-")
    conf_val_raw = _extract_meta_bullet(doc01, r"Date d['’]analyse", gen_date)
    conf_val = re.sub(
        r"\b(high|medium|low|critical)\b",
        lambda m: translate_spec_token_fr(m.group(1)).capitalize(),
        conf_val_raw,
        flags=re.I,
    )
    audit_fallback = "-"
    if audit_data:
        mat_a = audit_data.get("summary", {}).get("overall_maturity", {})
        audit_fallback = f"{audit_data.get('audit_id')} (score {mat_a.get('score_0_100')}/100)"
    audit_val_extracted = _extract_meta_bullet(
        doc01,
        "Audit d'architecture associé|Audit d'architecture lié",
        audit_fallback,
    )
    audit_val = audit_val_extracted if audit_val_extracted and audit_val_extracted != "-" else audit_fallback

    # 1. Page de garde unifiée
    comp_status = str((traceability or {}).get("completeness_status") or "").strip().lower()
    raw_dm = (traceability or {}).get("draft_markers")
    if isinstance(raw_dm, dict):
        draft_markers = int(raw_dm.get("total")) if "total" in raw_dm else sum(
            int(v) for v in raw_dm.values() if isinstance(v, (int, float))
        )
    else:
        draft_markers = int(raw_dm or 0)
    if comp_status == "draft":
        editorial_status = f"Brouillon non instruit ({draft_markers} point(s) à instruire)"
    elif comp_status == "instructed":
        editorial_status = "Instruit"
    else:
        editorial_status = "Non précisé"
    cover_meta = [
        ["Projet", f"`{resolved_project}` (`{slug}`)"],
        ["Topologie détectée", f"`{metrics['topology']}`"],
        ["Source / Version", source_val],
        ["Volumétrie", vol_val],
        ["Statut éditorial", editorial_status],
        ["Analyse & confiance", conf_val],
        ["Audit d'architecture lié", audit_val],
        [
            "Traçabilité code",
            f"{metrics['citations_verified']}/{metrics['citations_total']} citations vérifiées (path:lignes)",
        ],
    ]
    cov_info = (traceability or {}).get("coverage") or {}
    if cov_info.get("partial"):
        cover_meta.append(["Couverture du brouillon", "Partielle (voir section Couverture dans 02)"])

    add_cover_page(
        doc,
        doc_title="Dossier de spécifications fonctionnelles et techniques",
        project_name=resolved_project,
        meta_rows=cover_meta,
    )

    figure_counter = 1
    images_embedded = 0

    # 2. Synthèse exécutive
    doc.add_heading("1. Synthèse exécutive", level=1)
    c_ver = metrics["citations_verified"]
    c_tot = metrics["citations_total"]
    ver_pct = f"{(100.0 * c_ver / c_tot):.0f} %" if c_tot > 0 else "N/A"
    add_kpi_cards(
        doc,
        [
            (str(len(metrics["feat_items"])), "Fonctionnalités (FEAT)", "1B365D"),
            (str(len(metrics["use_cases"])), "Cas d'usage (UC)", "2B4C7E"),
            (str(len(metrics["business_rules"])), "Règles métier (RG)", "0F766E"),
            (ver_pct, f"Preuves vérifiées ({c_ver}/{c_tot})", "16A34A" if c_ver == c_tot else "D97706"),
        ],
    )

    purpose_txt = _extract_purpose_paragraph(doc01)
    if purpose_txt:
        add_callout_box(
            doc,
            "Finalité du système (vérité terrain extraite du code)",
            purpose_txt,
            border_hex="1B365D",
            fill_hex="EFF6FF",
        )

    add_callout_box(
        doc,
        "À retenir & Guide de lecture",
        "\n".join(
            [
                "• **Structure en 3 volets** : la Partie I (Vue d'ensemble) situe les acteurs, le périmètre et le contexte ; la Partie II (Fonctionnel) détaille les cas d'usage (UC-*), règles métier (RG-*) et modes dégradés ; la Partie III (Technique) documente l'architecture, les contrats, les données et les dettes.",
                "• **Traçabilité stricte** : chaque affirmation cite les fichiers et numéros de lignes exacts (`chemin:début-fin`), contrôlés automatiquement par l'Annexe QA.",
                "• **Niveaux de qualification** : `Fait` = observé directement dans le code ; `Déduction` = inféré de la structure ; `Hypothèse` = point à confirmer en atelier métier.",
            ]
        ),
        border_hex="2B4C7E",
        fill_hex="F8FAFC",
    )

    if "coverage_dashboard" in charts:
        added = embed_picture(
            doc,
            charts["coverage_dashboard"],
            "Tableau de bord de couverture des spécifications et traçabilité code",
            "Tableau de bord de couverture des spécifications",
            figure_counter,
            width_inches=6.2,
        )
        images_embedded += added
        figure_counter += added

    mermaid_by_doc: dict[str, dict[int, list[RenderedFigure]]] = {}
    for item in visuals["mermaid_figures"]:
        mermaid_by_doc.setdefault(item["document"], {})[item["index"]] = item["figures"]

    # 3. Partie I — Vue d'ensemble du projet (Portrait + bascule ponctuelle si large)
    doc.add_page_break()
    doc.add_heading("2. Vue d'ensemble du projet", level=1)
    figure_counter, added_01 = _render_markdown_document(
        doc,
        doc01,
        mermaid_lookup=mermaid_by_doc.get("01-project-overview.md", {}),
        figure_counter=figure_counter,
        extra_after_h2=(
            {
                "acteurs": (
                    charts["actor_surface_matrix"],
                    "Synthèse visuelle des acteurs, surfaces et posture d'accès",
                    "Matrice visuelle acteurs et surfaces",
                    False,
                )
            }
            if "actor_surface_matrix" in charts
            else None
        ),
        callout_h3_prefixes=("Écarts constatés", "Ecarts constates"),
        default_landscape=False,
        section_prefix="2",
    )
    images_embedded += added_01

    # 4. Partie II — Spécifications fonctionnelles (Portrait pour UC, Paysage pour matrices)
    ensure_orientation(doc, False)
    doc.add_page_break()
    doc.add_heading("3. Spécifications fonctionnelles", level=1)
    extra_02: dict[str, tuple[Path, str, str, bool]] = {}
    if "functional_map" in charts:
        extra_02["domaines"] = (
            charts["functional_map"],
            "Cartographie visuelle des domaines et fonctionnalités (FEAT-*)",
            "Cartographie visuelle des fonctionnalités",
            False,
        )
    figure_counter, added_02 = _render_markdown_document(
        doc,
        doc02,
        mermaid_lookup=mermaid_by_doc.get("02-functional-specifications.md", {}),
        figure_counter=figure_counter,
        extra_after_h2=extra_02 or None,
        callout_h3_prefixes=("Zones d'ombre", "Zones d’ombre"),
        default_landscape=False,
        section_prefix="3",
    )
    images_embedded += added_02

    # 5. Partie III — Spécifications techniques (Bloc Paysage continu pour matrices + diagrammes)
    ensure_orientation(doc, True)
    doc.add_heading("4. Spécifications techniques", level=1)
    extra_03: dict[str, tuple[Path, str, str, bool]] = {}
    if "tech_landscape" in charts:
        extra_03["architecture"] = (
            charts["tech_landscape"],
            "Paysage technique, contrats d'interface et répartition des dettes",
            "Paysage technique et dettes",
            True,
        )
    figure_counter, added_03 = _render_markdown_document(
        doc,
        doc03,
        mermaid_lookup=mermaid_by_doc.get("03-technical-specifications.md", {}),
        figure_counter=figure_counter,
        extra_after_h2=extra_03 or None,
        default_landscape=True,
        section_prefix="4",
    )
    images_embedded += added_03

    if include_audit_diagrams:
        audit_diags = _find_audit_diagrams(resolved_audit_path)
        if audit_diags:
            ensure_orientation(doc, True)
            doc.add_heading("Diagrammes complémentaires issus de l'audit d'architecture", level=2)
            for d_path, d_caption in audit_diags:
                added = embed_picture(
                    doc,
                    d_path,
                    d_caption,
                    d_caption,
                    figure_counter,
                    width_inches=8.6,
                )
                images_embedded += added
                figure_counter += added

    # 6. Annexe — Traçabilité & contrôle qualité (Retour Portrait)
    ensure_orientation(doc, False)
    doc.add_heading("5. Annexe — Traçabilité & vérification qualité", level=1)
    by_doc = metrics["citations_by_doc"]
    add_styled_table(
        doc,
        ["Document source", "Citations (fichier:lignes)", "Statut de vérification"],
        [
            [fname, str(by_doc.get(fname, 0)), "Vérifié" if (traceability or {}).get("valid", True) else "À vérifier"]
            for fname in SPEC_FILENAMES
        ],
    )
    p_trace = doc.add_paragraph()
    add_rich_runs(
        p_trace,
        f"Index machine complet généré dans `spec-traceability.json` "
        f"({metrics['citations_verified']}/{metrics['citations_total']} citations vérifiées).",
    )

    populate_toc(doc)
    saved_docx_path, save_warning = safe_save_docx(doc, docx_path)

    reopened = verify_docx_no_secrets(saved_docx_path, label="de spécifications")
    landscape_sections = sum(1 for s in reopened.sections if s.orientation == WD_ORIENT.LANDSCAPE)

    pdf_path: Path | None = None
    limitations: list[str] = []
    if save_warning:
        limitations.append(save_warning)
    if convert_pdf:
        pdf_path, pdf_err = convert_docx_to_pdf(saved_docx_path, out)
        if pdf_err:
            limitations.append(pdf_err)

    html_path: Path | None = None
    if generate_html:
        html_path = build_specs_html_dashboard(
            specs_dir=out,
            audit_results_path=resolved_audit_path,
        )

    return {
        "docx_path": str(saved_docx_path),
        "pdf_path": str(pdf_path) if pdf_path else None,
        "html_path": str(html_path) if html_path else None,
        "figures_dir": str(visuals["figures_dir"]),
        "figures": {k: str(v) for k, v in charts.items()},
        "mermaid_figures": [
            {
                "document": m["document"],
                "index": m["index"],
                "diagram_type": m["diagram_type"],
                "path": str(m["path"]),
            }
            for m in visuals["mermaid_figures"]
        ],
        "images_embedded": images_embedded,
        "total_sections": len(reopened.sections),
        "landscape_sections": landscape_sections,
        "project_name": resolved_project,
        "project_slug": slug,
        "limitations": limitations,
        "stats": {
            "feat_count": len(metrics["feat_items"]),
            "uc_count": len(metrics["use_cases"]),
            "rg_count": len(metrics["business_rules"]),
            "citations_total": metrics["citations_total"],
            "citations_verified": metrics["citations_verified"],
        },
    }
