"""DAA au format Word : le même contenu que ``daa.md``, avec les diagrammes en images à taille d'impression."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt, RGBColor

from myarchitec.report_mcp.docx_theme import (
    add_cover_page,
    add_rich_runs,
    add_styled_table,
    clean_md_inline,
    ensure_a4_section,
    ensure_orientation,
    is_landscape_active,
    populate_toc,
    safe_save_docx,
    set_header_text,
    set_picture_alt_text,
    verify_docx_no_secrets,
)
from myarchitec.report_mcp.spec_charts import _is_separator_row, _split_md_row
from myarchitec.report_mcp.template_builder import build_default_template, default_template_path

from .figures import LANDSCAPE, RenderedFigure, render_figure

DOC_TITLE = "Dossier d'architecture applicative"
PAGE_CM = {False: 16.8, True: 25.6}


def _blocks(md: str) -> list[tuple[str, Any]]:
    """Découpe le Markdown produit par ``render_daa_markdown`` (titres, tableaux, puces, diagrammes, paragraphes)."""
    out: list[tuple[str, Any]] = []
    lines = md.splitlines()
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if not s:
            i += 1
        elif s.startswith("```"):
            j = next(k for k in range(i + 1, len(lines)) if lines[k].strip().startswith("```"))
            out.append(("mermaid", "\n".join(lines[i + 1 : j])))
            i = j + 1
        elif m := re.match(r"^(#{1,3}) (.*)$", s):
            out.append((f"h{len(m[1]) - 1}", m[2]))
            i += 1
        elif s.startswith("|") and i + 1 < len(lines) and _is_separator_row(_split_md_row(lines[i + 1])):
            head = _split_cells(s)
            rows = []
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(_split_cells(lines[i].strip()))
                i += 1
            if any(len(r) != len(head) for r in rows):
                raise ValueError(f"Tableau du DAA mal formé : {head}")
            out.append(("table", (head, [[_breakable(c) for c in r] for r in rows])))
        elif s.startswith("- "):
            out.append(("bullet", s[2:]))
            i += 1
        else:
            out.append(("text", s))
            i += 1
    return out


def _split_cells(line: str) -> list[str]:
    """Cellules d'une ligne ; ``\\|`` est un caractère de la cellule, pas une séparation."""
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line.strip()[1:-1])]


def _longest_word_cm(cell: str, header: bool = False) -> float:
    """Largeur du plus long fragment insécable d'une cellule, marges comprises."""
    words = [(w, "`" in part) for part in re.split(r"(`[^`]*`)", cell) for w in re.split(r"[\s\u200b]+", part.strip("`*"))]
    # Consolas 7,5 pt : 0,146 cm par caractère ; Segoe UI 8,3 pt : 0,16 cm en moyenne haute, 0,19 en gras.
    return max((len(w.strip("*")) * (0.19 if header or cell.startswith("**") else 0.146 if code else 0.16) for w, code in words),
               default=0) + 0.45


def _breakable(cell: str) -> str:
    """Autorise le retour à la ligne après ``/`` et entre ``Classe.méthode`` dans les fragments longs."""
    return re.sub(r"[^\s`]{24,}", lambda m: re.sub(r"(/|\.(?=[A-Za-z_]\w*(?:$|\.)))", "\\1\u200b", m.group()), cell)


def _column_widths(head: list[str], rows: list[list[str]], total: float) -> tuple[list[float], bool]:
    """Largeurs de colonnes, et vrai si aucun mot n'est coupé. L'espace restant va aux colonnes les plus chargées."""
    floor = [max(_longest_word_cm(h, True), *(_longest_word_cm(r[i]) for r in rows)) if rows else 2.0 for i, h in enumerate(head)]
    if sum(floor) > total:
        return [f * total / sum(floor) for f in floor], False
    want = [max(sum(len(r[i]) for r in rows) / max(1, len(rows)) * 0.15, 0.1) for i in range(len(head))]
    spare = total - sum(floor)
    need = [max(0.0, w - f) + 0.05 for w, f in zip(want, floor, strict=True)]
    return [f + spare * n / sum(need) for f, n in zip(floor, need, strict=True)], True


def _add_figure(doc: Any, fig: RenderedFigure, caption: str, number: int) -> None:
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.keep_with_next = True
    set_picture_alt_text(p.add_run().add_picture(str(fig.path)), caption)  # largeur lue dans le PNG : échelle 1
    cap = doc.add_paragraph()
    cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
    cap.paragraph_format.space_after = Pt(8)
    run = cap.add_run(f"Figure {number} — {clean_md_inline(caption)}")
    run.italic = True
    run.font.size = Pt(8.5)
    run.font.color.rgb = RGBColor(0x47, 0x55, 0x69)
    if fig.note:
        cap.paragraph_format.keep_with_next = True
        note = doc.add_paragraph()
        note.alignment = WD_ALIGN_PARAGRAPH.CENTER
        note.paragraph_format.space_after = Pt(8)
        add_rich_runs(note, fig.note, font_size=8.5)


def write_daa_docx(knowledge: dict[str, Any], markdown: str, output_dir: Path) -> dict[str, Any]:
    """Écrit ``daa.docx`` et ses figures (``figures/``) ; ``markdown`` est le contenu de ``daa.md``."""
    template = default_template_path()
    doc = Document(str(template if template.exists() else build_default_template(template)))
    project = knowledge["project_name"]
    for section in doc.sections:
        ensure_a4_section(section)
        set_header_text(section, f"Architecture applicative — {project}")
    src, comp, model = knowledge["source"], knowledge["components"], knowledge["data_model"]["summary"]
    meta = [["Projet", f"`{project}`"], ["Date", knowledge["generated_at"]]]
    if src["commit"]:
        meta.append(["Version analysée", f"`{src['commit'][:8]}`" + (f" (branche `{src['branch']}`)" if src["branch"] else "")])
    meta += [["Taille", f"{comp['total']} composants, {len(knowledge['interfaces']['endpoints'])} points d'entrée HTTP, {model['entities']} entités"],
             ["Origine", "Lecture statique du code, sans LLM. Chaque ligne cite sa preuve."],
             ["Questions ouvertes", str(len(knowledge["questions"]))]]
    add_cover_page(doc, doc_title=DOC_TITLE, project_name=project, meta_rows=meta)

    blocks = _blocks(markdown)
    figures_dir = output_dir / "figures"
    for old in figures_dir.glob("daa-*.png"):
        old.unlink()
    figures: dict[int, list[RenderedFigure]] = {
        k: render_figure(body, figures_dir / f"daa-{k:03d}.png") for k, (kind, body) in enumerate(blocks) if kind == "mermaid"}

    section, sub, number, missing = "", "", 0, 0
    for k, (kind, body) in enumerate(blocks):
        if kind == "h0":
            continue
        if kind == "h1":
            # Une seule orientation par rubrique : pas d'alternance portrait et paysage d'une page à l'autre.
            end = next((j for j in range(k + 1, len(blocks)) if blocks[j][0] == "h1"), len(blocks))
            wide = any(any(f.landscape for f in figures.get(j, []))
                       or blocks[j][0] == "table" and not _column_widths(*blocks[j][1], PAGE_CM[False])[1] for j in range(k, end))
            if wide:
                # Une figure haute, prévue pour une page portrait, serait rognée ici : elle est redessinée en paysage.
                for j in range(k, end):
                    if any(f.height > LANDSCAPE[1] for f in figures.get(j, [])):
                        # Sans solution en paysage, elle garde sa propre page portrait.
                        figures[j] = render_figure(blocks[j][1], figures_dir / f"daa-{j:03d}.png", only_landscape=True) or figures[j]
            ensure_orientation(doc, wide)
            section, sub = re.sub(r"^\d+\.\s*", "", clean_md_inline(body)), ""
            doc.add_heading(clean_md_inline(body), level=1)
        elif kind == "h2":
            sub = clean_md_inline(body)
            doc.add_heading(sub, level=2)
        elif kind == "mermaid":
            if not figures[k]:
                missing += 1
                p = doc.add_paragraph()
                add_rich_runs(p, "Ce diagramme ne tient pas lisiblement sur une page. Il est dans `daa.md` ; les tableaux "
                                 "ci-dessous en donnent le contenu.", font_size=9.6)
                continue
            wide = is_landscape_active(doc)
            for fig in figures[k]:
                number += 1
                if wide:
                    ensure_orientation(doc, fig.height <= LANDSCAPE[1])
                _add_figure(doc, fig, sub or section, number)
            ensure_orientation(doc, wide)
        elif kind == "table":
            head, rows = body
            wide = is_landscape_active(doc)
            add_styled_table(doc, head, rows, landscape=wide, col_widths_cm=_column_widths(head, rows, PAGE_CM[wide])[0],
                             semantic_cols={head.index("Gravité")} if "Gravité" in head else None)
        elif kind == "bullet":
            p = doc.add_paragraph(style="List Bullet")
            p.paragraph_format.space_after = Pt(2.5)
            add_rich_runs(p, body, font_size=9.5)
        elif not (body.startswith("_Généré le ") and not section):
            italic = body.startswith("_") and body.endswith("_")
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(5)
            nxt = k + 1 < len(blocks) and blocks[k + 1][0]
            p.paragraph_format.keep_with_next = nxt in ("mermaid", "table", "h2")
            if nxt == "mermaid" and any(f.matrix for f in figures[k + 1]):
                body = body.replace("Une flèche va de l'utilisateur vers l'utilisé. ", "")
            add_rich_runs(p, body[1:-1] if italic else body, font_size=8.8 if italic else 9.8)
            if italic:
                for run in p.runs:
                    run.italic = True
    populate_toc(doc)
    path, warning = safe_save_docx(doc, output_dir / "daa.docx")
    verify_docx_no_secrets(path, label="d'architecture applicative")
    return {"path": str(path), "figures": number, "figures_omitted": missing, "warning": warning}
