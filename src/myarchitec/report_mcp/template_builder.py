"""Génération du modèle Word (.docx) versionné dans `templates/audit-report-template.docx`."""

from __future__ import annotations

import argparse
from pathlib import Path

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from myarchitec.common.paths import resolve_project_root

PRIMARY_HEX = "1B365D"
SECONDARY_HEX = "2B4C7E"
ACCENT_HEX = "4A6572"
CODE_BG_HEX = "F2F4F7"


def default_template_path() -> Path:
    """Retourne le chemin par défaut du template Word versionné."""
    return resolve_project_root(__file__, 3) / "templates" / "audit-report-template.docx"


def _add_field(run, field_text: str) -> None:
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = f" {field_text} "
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(qn("w:fldCharType"), "separate")
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    run._r.append(fld_begin)
    run._r.append(instr)
    run._r.append(fld_sep)
    run._r.append(fld_end)


def _set_paragraph_shading(style_or_para, fill_hex: str) -> None:
    p_pr = style_or_para._element.get_or_add_pPr()
    for existing in p_pr.findall(qn("w:shd")):
        p_pr.remove(existing)
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    p_pr.append(shd)


def build_default_template(output_path: Path | None = None) -> Path:
    """Construit et sauvegarde le modèle Word standard avec styles, en-tête et pied de page."""
    target = Path(output_path) if output_path else default_template_path()
    target.parent.mkdir(parents=True, exist_ok=True)

    doc = Document()

    for section in doc.sections:
        section.page_width = Cm(21.0)
        section.page_height = Cm(29.7)
        section.top_margin = Cm(2.0)
        section.bottom_margin = Cm(2.0)
        section.left_margin = Cm(2.0)
        section.right_margin = Cm(2.0)
        section.different_first_page_header_footer = True

        header = section.header
        hp = header.paragraphs[0]
        hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        hrun = hp.add_run("Audit d'architecture logicielle")
        hrun.font.name = "Segoe UI"
        hrun.font.size = Pt(8.5)
        hrun.font.color.rgb = RGBColor(0x55, 0x60, 0x70)

        footer = section.footer
        fp = footer.paragraphs[0]
        fp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        fr1 = fp.add_run("Argos Architect · Page ")
        fr1.font.name = "Segoe UI"
        fr1.font.size = Pt(8.5)
        fr1.font.color.rgb = RGBColor(0x55, 0x60, 0x70)
        fr_page = fp.add_run()
        fr_page.font.name = "Segoe UI"
        fr_page.font.size = Pt(8.5)
        fr_page.font.color.rgb = RGBColor(0x55, 0x60, 0x70)
        _add_field(fr_page, "PAGE")
        fr2 = fp.add_run(" / ")
        fr2.font.name = "Segoe UI"
        fr2.font.size = Pt(8.5)
        fr2.font.color.rgb = RGBColor(0x55, 0x60, 0x70)
        fr_num = fp.add_run()
        fr_num.font.name = "Segoe UI"
        fr_num.font.size = Pt(8.5)
        fr_num.font.color.rgb = RGBColor(0x55, 0x60, 0x70)
        _add_field(fr_num, "NUMPAGES")

    normal = doc.styles["Normal"]
    normal.font.name = "Segoe UI"
    normal.font.size = Pt(10)
    normal.font.color.rgb = RGBColor(0x1F, 0x29, 0x37)
    normal.paragraph_format.space_after = Pt(5)
    normal.paragraph_format.line_spacing = 1.15

    h1 = doc.styles["Heading 1"]
    h1.font.name = "Segoe UI"
    h1.font.size = Pt(16)
    h1.font.bold = True
    h1.font.color.rgb = RGBColor(0x1B, 0x36, 0x5D)
    h1.paragraph_format.space_before = Pt(14)
    h1.paragraph_format.space_after = Pt(6)
    h1.paragraph_format.keep_with_next = True

    h2 = doc.styles["Heading 2"]
    h2.font.name = "Segoe UI"
    h2.font.size = Pt(13)
    h2.font.bold = True
    h2.font.color.rgb = RGBColor(0x2B, 0x4C, 0x7E)
    h2.paragraph_format.space_before = Pt(10)
    h2.paragraph_format.space_after = Pt(4)
    h2.paragraph_format.keep_with_next = True

    h3 = doc.styles["Heading 3"]
    h3.font.name = "Segoe UI"
    h3.font.size = Pt(11)
    h3.font.bold = True
    h3.font.color.rgb = RGBColor(0x4A, 0x65, 0x72)
    h3.paragraph_format.space_before = Pt(8)
    h3.paragraph_format.space_after = Pt(3)
    h3.paragraph_format.keep_with_next = True

    if "CodeBlock" not in [s.name for s in doc.styles]:
        code_style = doc.styles.add_style("CodeBlock", WD_STYLE_TYPE.PARAGRAPH)
        code_style.base_style = doc.styles["Normal"]
        code_style.font.name = "Consolas"
        code_style.font.size = Pt(9)
        code_style.font.color.rgb = RGBColor(0x11, 0x18, 0x27)
        code_style.paragraph_format.left_indent = Cm(0.4)
        code_style.paragraph_format.right_indent = Cm(0.4)
        code_style.paragraph_format.space_before = Pt(4)
        code_style.paragraph_format.space_after = Pt(6)
        code_style.paragraph_format.line_spacing = 1.05
        _set_paragraph_shading(code_style, CODE_BG_HEX)

    doc.save(str(target))
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Génère le template Word Argos Architect.")
    parser.add_argument("--output", type=Path, default=None, help="Chemin du fichier .docx cible.")
    args = parser.parse_args(argv)
    out = build_default_template(args.output)
    print(f"Template généré: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
