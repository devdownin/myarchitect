"""DEX au format Word : le contenu de ``dex.md``, avec page de garde, sommaire et champs manquants surlignés."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from docx import Document
from docx.enum.text import WD_COLOR_INDEX
from docx.shared import Pt

from myarchitec.common.french import count
from myarchitec.common.redaction import redact_text
from myarchitec.daa.blocks import parse_blocks
from myarchitec.daa.docx import PAGE_CM, column_widths
from myarchitec.daa.figures import LANDSCAPE, RenderedFigure, render_figure
from myarchitec.report_mcp.docx_theme import (
    add_callout_box,
    add_cover_page,
    add_figure,
    add_rich_runs,
    add_styled_table,
    clean_md_inline,
    ensure_a4_section,
    ensure_orientation,
    is_landscape_active,
    populate_toc,
    safe_save_docx,
    set_header_text,
    verify_docx_no_secrets,
)
from myarchitec.report_mcp.template_builder import build_default_template, default_template_path

from .render import STATUS
from .standard import MISSING, STANDARD_REF, STANDARD_VERSION

COLORS = {"Non conforme": ("B91C1C", "FEE2E2"), "Insuffisant": ("B91C1C", "FEE2E2"), "Partiellement exploitable": ("B45309", "FEF3C7"),
          "Conforme": ("15803D", "DCFCE7"), "Industrialisé": ("166534", "DCFCE7")}


def _highlight(paragraphs: Any) -> None:
    """Surligne en jaune chaque ``<à renseigner>``, y compris au milieu d'un texte."""
    for p in paragraphs:
        for run in list(p.runs):
            if MISSING not in run.text:
                continue
            parts = re.split(f"({re.escape(MISSING)})", run.text)
            last = run
            run.text = parts[0]
            for part in parts[1:]:
                new = p.add_run(part)
                new.font.size, new.font.name, new.bold, new.italic = run.font.size, run.font.name, run.bold, run.italic
                if part == MISSING:
                    new.font.highlight_color = WD_COLOR_INDEX.YELLOW
                last._r.addnext(new._r)
                last = new


def write_dex_docx(k: dict[str, Any], markdown: str, output_dir: Path) -> dict[str, Any]:
    template = default_template_path()
    doc = Document(str(template if template.exists() else build_default_template(template)))
    q, src, name = k["quality"], k["source"], k["project_name"]
    for section in doc.sections:
        ensure_a4_section(section)
        set_header_text(section, f"Dossier d'exploitation — {name} — {STATUS[q['status']]}")
    score = f"{q['score']:.1f} %".replace(".", ",")
    add_cover_page(doc, doc_title="Dossier d'exploitation (DEX)", project_name=name, meta_rows=[
        ["Application", f"`{name}`"], ["Standard", f"{STANDARD_REF} v{STANDARD_VERSION}"], ["Statut", STATUS[q["status"]]], ["Date de génération", k["generated_at"]],
        *([["Version analysée", f"`{src['commit'][:8]}`" + (f" (branche `{src['branch']}`)" if src["branch"] else "")]] if src["commit"] else []),
        ["Note de conformité", f"{score}, {q['level'].lower()}"], ["Verdict", f"**{q['verdict']}**"], ["Points bloquants", str(len(q["blocking"]))], ["À traiter avant la production", f"{len(q['priorities'])} points, en tête du dossier"],
        ["Champs à renseigner", f"{q['missing_fields']}, dont {q['deferred_fields']} secondaires (annexe D)"]])
    border, fill = COLORS[q["verdict"]]
    add_callout_box(doc, f"{q['verdict']} : {score}",
                    f"{count(len(q['blocking']), 'point bloquant', 'points bloquants')} et {count(len(q['reserves']), 'réserve')}, détaillés au chapitre 22.", border_hex=border, fill_hex=fill)

    blocks = parse_blocks(markdown)
    figures_dir = output_dir / "figures"
    for old in figures_dir.glob("dex-*.png"):
        old.unlink()
    figures: dict[int, list[RenderedFigure]] = {}
    for n, (kind, body) in enumerate(blocks):
        if kind == "mermaid":
            figures_dir.mkdir(parents=True, exist_ok=True)
            figures[n] = render_figure(body, figures_dir / f"dex-{n:03d}.png")
    title, number = "", 0
    for n, (kind, body) in enumerate(blocks):
        if kind == "h0" or (kind == "text" and not title):
            continue
        if kind == "h1":
            end = next((j for j in range(n + 1, len(blocks)) if blocks[j][0] == "h1"), len(blocks))
            wide = any(any(x.landscape for x in figures.get(j, [])) or blocks[j][0] == "table" and not column_widths(*blocks[j][1], PAGE_CM[False])[1]
                       for j in range(n, end))
            if wide:
                for j in range(n, end):
                    if any(x.height > LANDSCAPE[1] for x in figures.get(j, [])):
                        figures[j] = render_figure(blocks[j][1], figures_dir / f"dex-{j:03d}.png", only_landscape=True) or figures[j]
            ensure_orientation(doc, wide)
            title = clean_md_inline(body)
            doc.add_heading(title, level=1)
        elif kind == "h2":
            title = clean_md_inline(body)
            doc.add_heading(title, level=2)
        elif kind == "mermaid":
            wide = is_landscape_active(doc)
            for fig in figures[n]:
                number += 1
                if wide:
                    ensure_orientation(doc, fig.height <= LANDSCAPE[1])
                add_figure(doc, fig, re.sub(r"^[\d.]+\s+", "", title), number)
            ensure_orientation(doc, wide)
        elif kind == "table":
            head, rows = body
            wide = is_landscape_active(doc)
            add_styled_table(doc, head, rows, landscape=wide, col_widths_cm=column_widths(head, rows, PAGE_CM[wide])[0])
        elif kind == "code":
            p = doc.add_paragraph(redact_text(body[1]).text, style="CodeBlock")
            p.paragraph_format.keep_together = body[1].count("\n") < 30
        elif kind == "bullet":
            p = doc.add_paragraph(style="List Bullet")
            p.paragraph_format.space_after = Pt(2.5)
            add_rich_runs(p, body, font_size=9.5)
        else:
            italic = body.startswith("_") and body.endswith("_")
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(5)
            p.paragraph_format.keep_with_next = n + 1 < len(blocks) and blocks[n + 1][0] in ("mermaid", "table", "code", "bullet")
            add_rich_runs(p, body[1:-1] if italic else body, font_size=8.8 if italic else 9.8)
            for run in p.runs if italic else []:
                run.italic = True
    _highlight(doc.paragraphs)
    for table in doc.tables:
        for cell in table._cells:
            _highlight(cell.paragraphs)
    populate_toc(doc)
    path, warning = safe_save_docx(doc, output_dir / "dex.docx")
    verify_docx_no_secrets(path, label="d'exploitation")
    return {"path": str(path), "warning": warning}
