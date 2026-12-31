"""Design System Word (.docx) unifié pour les rapports d'audit et les spécifications."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
import html
from io import BytesIO
from pathlib import Path
import re
import shutil
import tempfile

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Inches, Pt, RGBColor
from PIL import Image

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.project import current_project
from myarchitec.common.redaction import contains_unredacted_secret, redact_text

from .template_builder import PRIMARY_HEX
from .toc_pages import fill_toc_page_numbers, run_soffice_to_pdf

MAX_EXCERPT_LINES = 15

_INLINE_TOKEN_RE = re.compile(
    r"(`[^`]+`|\[[^\]\n]+\]\([^\)\n]+\)|(?<!/)\*\*(?!\s)(?:(?!\*\*).)+?(?<!\s)(?<!/)\*\*|(?<!\w)(?<!/)\*[^*\n]+\*(?!\w)(?!/))"
)

_SPEC_TOKEN_FR: dict[str, str] = {
    "critical": "CRITIQUE",
    "high": "ÉLEVÉE",
    "medium": "MOYENNE",
    "low": "FAIBLE",
    "info": "INFORMATION",
    "fact": "Fait",
    "deduction": "Déduction",
    "hypothesis": "Hypothèse",
}


def translate_spec_token_fr(text: str) -> str:
    """Traduit les énumérations anglaises courantes (sévérité, niveau) en libellés français."""
    raw = str(text or "").strip()
    mapped = _SPEC_TOKEN_FR.get(raw.lower())
    return mapped if mapped is not None else raw


def _replace_md_links(text: str) -> str:
    return re.sub(r"\[([^\]\n]+)\]\([^\)\n]+\)", r"\1", text)


def clean_md_inline(text: str) -> str:
    """Nettoie les marqueurs Markdown et entités HTML sans altérer les globs dans `code`."""
    txt = html.unescape(str(text or "")).strip()
    parts = re.split(r"(`[^`]*`)", txt)
    cleaned: list[str] = []
    for part in parts:
        if part.startswith("`") and part.endswith("`") and len(part) >= 2:
            cleaned.append(part[1:-1])
        else:
            p = _replace_md_links(part)
            p = re.sub(r"(?<!/)\*\*(?!\s)((?:(?!\*\*).)+?)(?<!\s)(?<!/)\*\*", r"\1", p)
            p = re.sub(r"(?<!\w)(?<!/)\*([^*\n]+)\*(?!\w)(?!/)", r"\1", p)
            cleaned.append(p)
    return re.sub(r"\s+", " ", "".join(cleaned)).strip()


def set_cell_shading(cell, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    for existing in tc_pr.findall(qn("w:shd")):
        tc_pr.remove(existing)
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    tc_pr.append(shd)


def set_cell_margins(cell, top: int = 80, bottom: int = 80, left: int = 120, right: int = 120) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tc_mar.append(node)
    tc_pr.append(tc_mar)


def set_table_borders(table) -> None:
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


def mark_header_row(row) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    tr_pr.append(OxmlElement("w:tblHeader"))
    tr_pr.append(OxmlElement("w:cantSplit"))


def mark_row_cant_split(row) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    if tr_pr.find(qn("w:cantSplit")) is None:
        tr_pr.append(OxmlElement("w:cantSplit"))


def set_header_text(section, text: str) -> None:
    """Met à jour l'en-tête de section Word en préservant le style Segoe UI 8.5pt gris."""
    hp = section.header.paragraphs[0]
    hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    hp.clear()
    hrun = hp.add_run(text)
    hrun.font.name = "Segoe UI"
    hrun.font.size = Pt(8.5)
    hrun.font.color.rgb = RGBColor(0x55, 0x60, 0x70)


def _soft_break_long_paths(text: str) -> str:
    """Insère des points de césure invisibles (`\\u200b`) après `/` dans les chemins longs."""
    def _brk(match: re.Match[str]) -> str:
        tok = match.group(0)
        if len(tok) > 28 and "/" in tok:
            return tok.replace("/", "/\u200b")
        return tok

    return re.sub(r"[^\s]{29,}", _brk, text)


def apply_run_shading(run, fill_hex: str = "F1F5F9") -> None:
    r_pr = run._r.get_or_add_rPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    r_pr.append(shd)


def _make_clickable(paragraph, run, url: str | None) -> None:
    """Place ``run`` dans un lien externe. Seules les adresses http(s) sont posées."""
    if not url or not url.startswith(("https://", "http://")):
        return
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
    run._r.addprevious(link)
    link.append(run._r)


def add_rich_runs(
    paragraph,
    text: str,
    *,
    font_size: float = 9.5,
    base_color: RGBColor | None = None,
    base_bold: bool = False,
) -> None:
    """Rend le Markdown inline (`code`, **gras**, *italique*) sans marqueurs bruts."""
    decoded = html.unescape(str(text or ""))
    project = current_project()
    linker = project.linker if project else None
    pos = 0
    for m in _INLINE_TOKEN_RE.finditer(decoded):
        if m.start() > pos:
            r = paragraph.add_run(decoded[pos : m.start()])
            r.font.size = Pt(font_size)
            r.bold = base_bold
            if base_color is not None:
                r.font.color.rgb = base_color

        tok = m.group(0)
        if tok.startswith("`") and tok.endswith("`"):
            r = paragraph.add_run(tok[1:-1])
            r.font.name = "Consolas"
            r.font.size = Pt(max(7.5, font_size - 0.8))
            r.font.color.rgb = RGBColor(0x0F, 0x17, 0x2A)
            apply_run_shading(r, "F1F5F9")
            if linker is not None and (url := linker.url(tok[1:-1].replace("\u200b", ""))):
                r.font.color.rgb = RGBColor(0x1D, 0x4E, 0xD8)
                _make_clickable(paragraph, r, url)
        elif tok.startswith("[") and "](" in tok and tok.endswith(")"):
            lbl = tok[1 : tok.index("](")]
            r = paragraph.add_run(lbl)
            r.font.size = Pt(font_size)
            r.bold = base_bold
            r.font.color.rgb = RGBColor(0x1D, 0x4E, 0xD8)
            r.underline = True
            _make_clickable(paragraph, r, tok[tok.index("](") + 2 : -1])
        elif tok.startswith("**") and tok.endswith("**"):
            r = paragraph.add_run(tok[2:-2])
            r.font.size = Pt(font_size)
            r.bold = True
            if base_color is not None:
                r.font.color.rgb = base_color
        elif tok.startswith("*") and tok.endswith("*"):
            r = paragraph.add_run(tok[1:-1])
            r.font.size = Pt(font_size)
            r.italic = True
            r.bold = base_bold
            if base_color is not None:
                r.font.color.rgb = base_color
        pos = m.end()

    if pos < len(decoded):
        r = paragraph.add_run(decoded[pos:])
        r.font.size = Pt(font_size)
        r.bold = base_bold
        if base_color is not None:
            r.font.color.rgb = base_color


def semantic_fill(text: str, *, col_header: str = "") -> tuple[str, RGBColor | None] | None:
    """Retourne `(fill_hex, text_rgb)` unifié pour les statuts d'audit et de spécification."""
    cleaned_low = clean_md_inline(text).strip("[] ").lower()
    upper = cleaned_low.upper()
    hdr_low = clean_md_inline(col_header).lower()

    # Sur une colonne Confiance, ÉLEVÉE est positif (vert), FAIBLE est ambre (jamais rouge sévérité)
    if "confiance" in hdr_low:
        if cleaned_low in ("high", "elevee", "élevée"):
            return "DCFCE7", RGBColor(0x16, 0x65, 0x34)
        if cleaned_low in ("medium", "moyenne"):
            return "FEF3C7", RGBColor(0x92, 0x40, 0x0E)
        if cleaned_low in ("low", "faible"):
            return "FFEDD5", RGBColor(0x9A, 0x34, 0x12)
        return None

    # Priorités P0-P3
    if upper == "P0":
        return "FEE2E2", RGBColor(0x99, 0x1B, 0x1B)
    if upper == "P1":
        return "FFEDD5", RGBColor(0x9A, 0x34, 0x12)
    if upper == "P2":
        return "FEF3C7", RGBColor(0x92, 0x40, 0x0E)
    if upper == "P3":
        return "EFF6FF", RGBColor(0x1B, 0x36, 0x5D)

    # Revue humaine
    if "dérogation" in cleaned_low or "derogation" in cleaned_low or cleaned_low == "waived":
        return "F3E8FF", RGBColor(0x6B, 0x21, 0xA8)
    if "contesté" in cleaned_low or "conteste" in cleaned_low or cleaned_low == "contested":
        return "FEE2E2", RGBColor(0x99, 0x1B, 0x1B)
    if cleaned_low.startswith("validé") or cleaned_low.startswith("valide") or cleaned_low == "validated":
        return "DCFCE7", RGBColor(0x16, 0x65, 0x34)

    # Statuts de conformité
    if upper == "CONFORME" or upper == "OUI":
        return "DCFCE7", RGBColor(0x16, 0x65, 0x34)
    if "PARTIELLEMENT CONFORME" in upper or "INDICE À VÉRIFIER" in upper:
        return "FEF3C7", RGBColor(0x92, 0x40, 0x0E)
    if "NON CONFORME" in upper:
        return "FEE2E2", RGBColor(0x99, 0x1B, 0x1B)
    if "NON VÉRIFIABLE" in upper or "NON APPLICABLE" in upper:
        return "F3F4F6", RGBColor(0x47, 0x55, 0x69)

    # Sévérités (CRITIQUE = rouge soutenu, ÉLEVÉE = orange soutenu)
    if cleaned_low in ("critical", "critique", "sans auth native") or "aucune auth" in cleaned_low:
        return "FEE2E2", RGBColor(0x99, 0x1B, 0x1B)
    if cleaned_low in ("high", "elevee", "élevée"):
        return "FFEDD5", RGBColor(0x9A, 0x34, 0x12)
    if cleaned_low in ("medium", "moyenne", "hypothesis") or "hypoth" in cleaned_low:
        return "FEF3C7", RGBColor(0x92, 0x40, 0x0E)
    if cleaned_low in ("observation", "information", "info"):
        return "DBEAFE", RGBColor(0x1E, 0x40, 0xAF)
    if cleaned_low in ("deduction",) or "déduction" in cleaned_low:
        return "EEF2FF", RGBColor(0x37, 0x30, 0xA3)
    if cleaned_low in ("fact", "fait", "low", "faible"):
        return "DCFCE7", RGBColor(0x16, 0x65, 0x34)
    if re.fullmatch(r"(FEAT|UC|RG|NFR|APP|F|STD)-\d+", upper):
        return "EFF6FF", RGBColor(0x1B, 0x36, 0x5D)
    return None


def compute_col_widths_cm(headers: Sequence[str], rows: Sequence[Sequence[str]], total_cm: float) -> list[float]:
    n = len(headers)
    if n == 0:
        return []
    narrow_headers = {
        "id", "type", "sévérité", "severite", "niveau", "méthode", "branche",
        "priorité", "quick win", "statut", "criticité", "probabilité", "impact",
        "confiance", "nombre", "part", "lignes", "exécuté", "code retour", "version", "constats",
    }
    weights: list[float] = []
    for idx, hdr in enumerate(headers):
        h_low = clean_md_inline(hdr).lower()
        sample_lens = [len(clean_md_inline(r[idx])) for r in rows[:25] if idx < len(r)]
        max_len = max([len(clean_md_inline(hdr))] + sample_lens)
        if h_low in narrow_headers:
            w = max(1.6, min(2.7, max_len * 0.14 + 0.8))
        elif "preuve" in h_low or "référence" in h_low:
            w = max(4.0, min(7.6, max_len * 0.11 + 1.4))
        else:
            w = max(2.4, min(7.5, max_len * 0.12 + 1.2))
        weights.append(w)

    total_w = sum(weights) or 1.0
    widths = [total_cm * w / total_w for w in weights]
    floors = [max([_longest_word_cm(headers[i], bold=True), *(_longest_word_cm(r[i], bold=clean_md_inline(r[i]).isupper()) for r in rows if i < len(r))])
              for i in range(n)]
    if sum(floors) >= total_cm:
        return [round(w, 2) for w in widths]
    # Une colonne ne descend pas sous son mot le plus long ; les autres se partagent le reste.
    fixed: set[int] = set()
    while short := [i for i in range(n) if i not in fixed and widths[i] < floors[i]]:
        fixed.update(short)
        rest = total_cm - sum(floors[i] for i in fixed)
        free = sum(weights[i] for i in range(n) if i not in fixed)
        widths = [floors[i] if i in fixed else rest * weights[i] / free for i in range(n)]
    return [round(w, 2) for w in widths]


def _longest_word_cm(text: str, *, bold: bool) -> float:
    """Largeur du plus long mot, marges de cellule comprises. Un chemin ou un identifiant long peut se couper."""
    words = [w for w in re.split(r"[\s/\u200b-]+", clean_md_inline(str(text))) if len(w) <= 22]
    units = max((sum(0.74 if c.isupper() else 0.32 if c in "iljtf.,:;|'()[]" else 0.58 for c in w) for w in words), default=0.0)
    return units * (8.8 if bold else 8.3) * 0.03528 + 0.45


def _apply_fixed_table_layout(table, widths_cm: Sequence[float]) -> None:
    """Verrouille les largeurs de colonnes OOXML (`w:tblLayout fixed`, `w:tblGrid`, `w:tcW`)."""
    dxa_widths = [max(300, int(round(w * 566.929))) for w in widths_cm]
    total_dxa = sum(dxa_widths)
    tbl_pr = table._tbl.tblPr
    for tag in ("w:tblLayout", "w:tblW"):
        for existing in tbl_pr.findall(qn(tag)):
            tbl_pr.remove(existing)
    tbl_w = OxmlElement("w:tblW")
    tbl_w.set(qn("w:w"), str(total_dxa))
    tbl_w.set(qn("w:type"), "dxa")
    tbl_pr.append(tbl_w)
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tbl_pr.append(layout)

    old_grid = table._tbl.find(qn("w:tblGrid"))
    if old_grid is not None:
        table._tbl.remove(old_grid)
    grid = OxmlElement("w:tblGrid")
    for w_dxa in dxa_widths:
        gc = OxmlElement("w:gridCol")
        gc.set(qn("w:w"), str(w_dxa))
        grid.append(gc)
    tbl_pr.addnext(grid)

    for row in table.rows:
        for col_idx, w_dxa in enumerate(dxa_widths):
            if col_idx >= len(row.cells):
                break
            tc_pr = row.cells[col_idx]._tc.get_or_add_tcPr()
            for existing in tc_pr.findall(qn("w:tcW")):
                tc_pr.remove(existing)
            tc_w = OxmlElement("w:tcW")
            tc_w.set(qn("w:w"), str(w_dxa))
            tc_w.set(qn("w:type"), "dxa")
            tc_pr.append(tc_w)


def add_styled_table(
    doc: Document,
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    *,
    semantic_cols: set[int] | None = None,
    auto_semantic: bool = False,
    landscape: bool = False,
    rich_inline: bool = True,
    col_widths_cm: Sequence[float] | None = None,
) -> None:
    """Tableau stylé uniforme à largeurs pondérées verrouillées et coloration sémantique."""
    table = doc.add_table(rows=1 + len(rows), cols=len(headers))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    set_table_borders(table)

    total_cm = 25.8 if landscape else 16.8
    widths_cm = list(col_widths_cm) if col_widths_cm is not None else compute_col_widths_cm(headers, rows, total_cm)
    _apply_fixed_table_layout(table, widths_cm)

    hdr_row = table.rows[0]
    mark_header_row(hdr_row)
    for col_idx, header_text in enumerate(headers):
        cell = hdr_row.cells[col_idx]
        if col_idx < len(widths_cm):
            cell.width = Cm(widths_cm[col_idx])
        set_cell_shading(cell, PRIMARY_HEX)
        set_cell_margins(cell, top=85, bottom=85, left=105, right=105)
        p = cell.paragraphs[0]
        p.paragraph_format.space_after = Pt(0)
        run = p.add_run(clean_md_inline(header_text))
        run.bold = True
        run.font.size = Pt(8.8)
        run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)

    for row_idx, row_vals in enumerate(rows):
        row = table.rows[1 + row_idx]
        mark_row_cant_split(row)
        default_bg = "F8FAFC" if row_idx % 2 == 1 else "FFFFFF"
        for col_idx, val in enumerate(row_vals):
            cell = row.cells[col_idx]
            if col_idx < len(widths_cm):
                cell.width = Cm(widths_cm[col_idx])
            text_val = str(val)
            col_hdr = headers[col_idx] if col_idx < len(headers) else ""
            use_sem = auto_semantic or bool(semantic_cols and col_idx in semantic_cols)
            sem = semantic_fill(text_val, col_header=col_hdr) if use_sem else None
            set_cell_shading(cell, sem[0] if sem else default_bg)
            set_cell_margins(cell, top=75, bottom=75, left=105, right=105)
            p = cell.paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.08
            display_val = _soft_break_long_paths(text_val)
            if rich_inline:
                add_rich_runs(
                    p,
                    display_val,
                    font_size=8.3,
                    base_color=(sem[1] if sem else None),
                    base_bold=bool(sem is not None),
                )
            else:
                run = p.add_run(display_val)
                run.font.size = Pt(8.5)
                if sem and sem[1] is not None:
                    run.bold = True
                    run.font.color.rgb = sem[1]

    doc.add_paragraph()


def add_kpi_cards(doc: Document, cards: Sequence[tuple[str, str, str]]) -> None:
    """Ajoute une rangée de cartes KPI stylisées en Synthèse exécutive."""
    table = doc.add_table(rows=1, cols=len(cards))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    set_table_borders(table)
    if cards:
        equal_w = [round(16.8 / len(cards), 2)] * len(cards)
        _apply_fixed_table_layout(table, equal_w)
    row = table.rows[0]
    mark_row_cant_split(row)
    for idx, (value, label, accent_hex) in enumerate(cards):
        cell = row.cells[idx]
        set_cell_shading(cell, "F8FAFC")
        set_cell_margins(cell, top=110, bottom=110, left=140, right=140)
        tc_pr = cell._tc.get_or_add_tcPr()
        borders = OxmlElement("w:tcBorders")
        top_b = OxmlElement("w:top")
        top_b.set(qn("w:val"), "single")
        top_b.set(qn("w:sz"), "24")
        top_b.set(qn("w:space"), "0")
        top_b.set(qn("w:color"), accent_hex)
        borders.append(top_b)
        tc_pr.append(borders)

        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_after = Pt(2)
        r_val = p.add_run(value)
        r_val.bold = True
        r_val.font.size = Pt(15)
        r_val.font.color.rgb = RGBColor.from_string(accent_hex)

        p2 = cell.add_paragraph()
        p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p2.paragraph_format.space_after = Pt(0)
        r_lbl = p2.add_run(label)
        r_lbl.font.size = Pt(8.5)
        r_lbl.font.color.rgb = RGBColor(0x47, 0x55, 0x69)

    doc.add_paragraph()


def add_callout_box(
    doc: Document,
    title: str,
    body: str,
    border_hex: str = PRIMARY_HEX,
    fill_hex: str = "EFF6FF",
) -> None:
    """Ajoute un encadré Callout à bordure gauche épaisse et fond doux."""
    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Cm(0.35)
    p.paragraph_format.right_indent = Cm(0.25)
    p.paragraph_format.space_before = Pt(4)
    p.paragraph_format.space_after = Pt(6)
    p.paragraph_format.line_spacing = 1.15
    p_pr = p._element.get_or_add_pPr()

    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    p_pr.append(shd)

    p_bdr = OxmlElement("w:pBdr")
    left_b = OxmlElement("w:left")
    left_b.set(qn("w:val"), "single")
    left_b.set(qn("w:sz"), "24")
    left_b.set(qn("w:space"), "10")
    left_b.set(qn("w:color"), border_hex)
    p_bdr.append(left_b)
    p_pr.append(p_bdr)

    r_title = p.add_run(f"{clean_md_inline(title)}\n")
    r_title.bold = True
    r_title.font.size = Pt(9.5)
    r_title.font.color.rgb = RGBColor.from_string(border_hex)
    lines_body = [ln for ln in str(body or "").splitlines() if ln.strip()]
    if len(lines_body) <= 6:
        p.paragraph_format.keep_together = True
    for idx, line in enumerate(lines_body):
        if idx > 0:
            p.add_run("\n")
        add_rich_runs(p, line, font_size=9.5)


def ensure_a4_section(section, *, landscape: bool = False) -> None:
    """Impose le format A4 (21,0 × 29,7 cm ou 29,7 × 21,0 cm en Paysage)."""
    if landscape:
        section.orientation = WD_ORIENT.LANDSCAPE
        section.page_width = Cm(29.7)
        section.page_height = Cm(21.0)
    else:
        section.orientation = WD_ORIENT.PORTRAIT
        section.page_width = Cm(21.0)
        section.page_height = Cm(29.7)


def is_landscape_active(doc: Document) -> bool:
    return doc.sections[-1].orientation == WD_ORIENT.LANDSCAPE


def switch_orientation(doc: Document, landscape: bool) -> None:
    new_sec = doc.add_section(WD_SECTION.NEW_PAGE)
    ensure_a4_section(new_sec, landscape=landscape)
    new_sec.different_first_page_header_footer = False
    margin = Cm(1.8) if landscape else Cm(2.0)
    new_sec.top_margin = margin
    new_sec.bottom_margin = margin
    new_sec.left_margin = margin
    new_sec.right_margin = margin


def ensure_orientation(doc: Document, landscape: bool) -> None:
    if is_landscape_active(doc) != landscape:
        switch_orientation(doc, landscape=landscape)


def add_code_block(doc: Document, code_text: str) -> tuple[str, bool]:
    lines = redact_text(code_text).text.splitlines()
    truncated = len(lines) > MAX_EXCERPT_LINES
    shown = lines[:MAX_EXCERPT_LINES]
    body = "\n".join(shown)
    if truncated:
        body += f"\n... [extrait tronqué à {MAX_EXCERPT_LINES} lignes — voir dossier evidence/]"
    cp = doc.add_paragraph(body, style="CodeBlock")
    cp.paragraph_format.keep_together = True
    return body, truncated


def enable_update_fields_on_open(doc: Document) -> None:
    """Configure Word pour recalculer automatiquement les champs (TOC, PAGEREF) à l'ouverture."""
    settings_el = doc.settings.element
    if settings_el.find(qn("w:updateFields")) is None:
        update_el = OxmlElement("w:updateFields")
        update_el.set(qn("w:val"), "true")
        settings_el.append(update_el)


def _make_field_char_run(fld_type: str, *, dirty: bool = False) -> OxmlElement:
    run = OxmlElement("w:r")
    fld_char = OxmlElement("w:fldChar")
    fld_char.set(qn("w:fldCharType"), fld_type)
    if dirty:
        fld_char.set(qn("w:dirty"), "true")
    run.append(fld_char)
    return run


def _make_instr_run(instr_text: str) -> OxmlElement:
    run = OxmlElement("w:r")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = instr_text
    run.append(instr)
    return run


def _make_toc_text_run(
    text: str,
    *,
    size_half_pt: int = 20,
    color_hex: str = "1E293B",
    bold: bool = False,
    italic: bool = False,
) -> OxmlElement:
    run = OxmlElement("w:r")
    r_pr = OxmlElement("w:rPr")
    r_fonts = OxmlElement("w:rFonts")
    r_fonts.set(qn("w:ascii"), "Segoe UI")
    r_fonts.set(qn("w:hAnsi"), "Segoe UI")
    r_pr.append(r_fonts)
    if bold:
        r_pr.append(OxmlElement("w:b"))
    if italic:
        r_pr.append(OxmlElement("w:i"))
    color = OxmlElement("w:color")
    color.set(qn("w:val"), color_hex)
    r_pr.append(color)
    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), str(size_half_pt))
    r_pr.append(sz)
    sz_cs = OxmlElement("w:szCs")
    sz_cs.set(qn("w:val"), str(size_half_pt))
    r_pr.append(sz_cs)
    run.append(r_pr)
    t = OxmlElement("w:t")
    t.set(qn("xml:space"), "preserve")
    t.text = text
    run.append(t)
    return run


def _apply_toc_ppr(p_el: OxmlElement, level: int) -> None:
    ind_left = {1: 0, 2: 280, 3: 560}.get(level, 560)
    sp_before, sp_after = {1: (80, 30), 2: (20, 20), 3: (10, 15)}.get(level, (10, 15))
    p_pr = OxmlElement("w:pPr")
    spacing = OxmlElement("w:spacing")
    spacing.set(qn("w:before"), str(sp_before))
    spacing.set(qn("w:after"), str(sp_after))
    p_pr.append(spacing)
    if ind_left > 0:
        ind = OxmlElement("w:ind")
        ind.set(qn("w:left"), str(ind_left))
        p_pr.append(ind)
    tabs = OxmlElement("w:tabs")
    tab = OxmlElement("w:tab")
    tab.set(qn("w:val"), "right")
    tab.set(qn("w:leader"), "dot")
    tab.set(qn("w:pos"), "9638")
    tabs.append(tab)
    p_pr.append(tabs)
    p_el.append(p_pr)


def _build_toc_hyperlink(level: int, title: str, anchor: str) -> OxmlElement:
    styles = {
        1: (True, 21, "1B365D"),
        2: (False, 19, "1E293B"),
        3: (False, 18, "475569"),
    }
    bold, size_half_pt, color_hex = styles.get(level, (False, 18, "475569"))

    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("w:anchor"), anchor)
    hyperlink.set(qn("w:history"), "1")
    hyperlink.append(
        _make_toc_text_run(
            title,
            size_half_pt=size_half_pt,
            color_hex=color_hex,
            bold=bold,
        )
    )

    tab_run = OxmlElement("w:r")
    tab_run.append(OxmlElement("w:tab"))
    hyperlink.append(tab_run)

    hyperlink.append(_make_field_char_run("begin", dirty=True))
    hyperlink.append(_make_instr_run(f" PAGEREF {anchor} \\h "))
    hyperlink.append(_make_field_char_run("separate"))
    hyperlink.append(
        _make_toc_text_run(
            "—",
            size_half_pt=size_half_pt,
            color_hex="64748B",
        )
    )
    hyperlink.append(_make_field_char_run("end"))
    return hyperlink


def add_toc_block(doc: Document) -> None:
    enable_update_fields_on_open(doc)
    p = doc.add_paragraph()
    p._p.append(_make_field_char_run("begin", dirty=True))
    p._p.append(_make_instr_run(' TOC \\o "1-3" \\h \\z \\u '))
    p._p.append(_make_field_char_run("separate"))
    p._p.append(
        _make_toc_text_run(
            "Table des matières — clic droit → Mettre à jour les champs (F9).",
            size_half_pt=18,
            color_hex="64748B",
            italic=True,
        )
    )
    p._p.append(_make_field_char_run("end"))

    hint = doc.add_paragraph()
    hint.paragraph_format.space_before = Pt(4)
    hint.paragraph_format.space_after = Pt(6)
    hrun = hint.add_run(
        "Astuce Word : clic droit sur la table des matières → « Mettre à jour les champs » (ou F9) pour recalculer la pagination exacte."
    )
    hrun.italic = True
    hrun.font.size = Pt(8)
    hrun.font.color.rgb = RGBColor(0x64, 0x74, 0x8B)


def populate_toc(doc: Document, max_level: int = 2) -> int:
    """Pré-remplit la table des matières OOXML avec les titres générés et active updateFields."""
    enable_update_fields_on_open(doc)

    toc_idx: int | None = None
    toc_p = None
    for idx, para in enumerate(doc.paragraphs):
        if any("TOC" in (el.text or "") for el in para._p.iter(qn("w:instrText"))):
            toc_idx = idx
            toc_p = para
            break
    if toc_idx is None or toc_p is None:
        return 0

    heading_map = {
        "Heading 1": 1,
        "Heading 2": 2,
        "Heading 3": 3,
        "Titre 1": 1,
        "Titre 2": 2,
        "Titre 3": 3,
    }
    headings: list[tuple[int, str, object]] = []
    for para in doc.paragraphs[toc_idx + 1 :]:
        style_name = para.style.name if para.style else ""
        level = heading_map.get(style_name)
        title = para.text.strip()
        if level is not None and 1 <= level <= max_level and title:
            headings.append((level, title, para))
    if not headings:
        return 0

    max_bm_id = 999
    for bm in doc.element.body.iter(qn("w:bookmarkStart")):
        raw_id = bm.get(qn("w:id"))
        if raw_id and raw_id.isdigit():
            max_bm_id = max(max_bm_id, int(raw_id))

    entries: list[tuple[int, str, str]] = []
    for level, title, h_para in headings:
        max_bm_id += 1
        bm_id_str = str(max_bm_id)
        anchor = f"_Toc{bm_id_str}"

        bm_start = OxmlElement("w:bookmarkStart")
        bm_start.set(qn("w:id"), bm_id_str)
        bm_start.set(qn("w:name"), anchor)
        bm_end = OxmlElement("w:bookmarkEnd")
        bm_end.set(qn("w:id"), bm_id_str)

        p_el = h_para._p
        p_pr = p_el.find(qn("w:pPr"))
        insert_pos = list(p_el).index(p_pr) + 1 if p_pr is not None else 0
        p_el.insert(insert_pos, bm_start)
        p_el.append(bm_end)
        entries.append((level, title, anchor))

    toc_el = toc_p._p
    for child in list(toc_el):
        toc_el.remove(child)

    first_level, first_title, first_anchor = entries[0]
    _apply_toc_ppr(toc_el, first_level)
    toc_el.append(_make_field_char_run("begin", dirty=True))
    toc_el.append(_make_instr_run(f' TOC \\o "1-{max_level}" \\h \\z \\u '))
    toc_el.append(_make_field_char_run("separate"))
    toc_el.append(_build_toc_hyperlink(first_level, first_title, first_anchor))

    last_p = toc_el
    for level, title, anchor in entries[1:]:
        new_p = OxmlElement("w:p")
        _apply_toc_ppr(new_p, level)
        new_p.append(_build_toc_hyperlink(level, title, anchor))
        last_p.addnext(new_p)
        last_p = new_p

    last_p.append(_make_field_char_run("end"))
    return len(entries)


def set_picture_alt_text(inline_shape, alt_text: str) -> None:
    doc_pr = inline_shape._inline.docPr
    doc_pr.set("descr", alt_text)


def embed_picture(
    doc: Document,
    image_path: Path,
    caption: str,
    alt_text: str,
    figure_num: int,
    width_inches: float = 5.9,
) -> int:
    if not image_path.exists() or not image_path.is_file():
        return 0
    pic_p = doc.add_paragraph()
    pic_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    pic_p.paragraph_format.keep_with_next = True
    run = pic_p.add_run()
    # Jamais agrandie : au-delà de sa taille de dessin, une petite figure aurait un texte plus gros que celui de la page.
    inline = run.add_picture(str(image_path))
    if inline.width > Inches(width_inches):
        inline.height = int(inline.height * Inches(width_inches) / inline.width)
        inline.width = Inches(width_inches)
    # Plus haute que la page, l'image laissait une page vide avant elle et sa légende seule sur la suivante.
    section = doc.sections[-1]
    room = section.page_height - section.top_margin - section.bottom_margin - Cm(3)
    if inline.height > room > 0:
        inline.width = int(inline.width * room / inline.height)
        inline.height = int(room)
    set_picture_alt_text(inline, alt_text)
    cap = doc.add_paragraph()
    cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
    cap.paragraph_format.space_before = Pt(2)
    cap.paragraph_format.space_after = Pt(8)
    cap_run = cap.add_run(f"Figure {figure_num} — {caption}")
    cap_run.italic = True
    cap_run.font.size = Pt(8.5)
    cap_run.font.color.rgb = RGBColor(0x47, 0x55, 0x69)
    return 1


def add_figure(doc: Document, fig, caption: str, number: int) -> None:
    """Pose une figure de ``daa.figures`` : sa largeur imprimée est inscrite dans le PNG, l'échelle reste 1."""
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.keep_with_next = True
    set_picture_alt_text(p.add_run().add_picture(str(fig.path)), caption)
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


def add_figures(doc: Document, figures: Sequence, caption: str, legend: str = "", number: int = 0) -> int:
    """Pose une série de figures sous leur légende ; rend le numéro de la dernière."""
    if legend and figures:
        p = doc.add_paragraph()
        p.paragraph_format.keep_with_next = True
        add_rich_runs(p, legend, font_size=9.5)
    for k, fig in enumerate(figures, 1):
        number += 1
        add_figure(doc, fig, caption + (f" ({k}/{len(figures)})" if len(figures) > 1 else ""), number)
    return number


def add_logo(doc: Document, data: bytes, *, max_width_cm: float = 5.0, max_height_cm: float = 2.2) -> None:
    """Logo du projet, à ses proportions, dans une zone fixe."""
    try:
        with Image.open(BytesIO(data)) as img:
            ratio = img.width / img.height
            clean = BytesIO()
            img.convert("RGBA").save(clean, "PNG")  # une image re-encodée ne transporte ni métadonnée ni contenu inattendu
    except (OSError, ValueError, Image.DecompressionBombError, ZeroDivisionError):
        raise AuditError(ErrorCode.INVALID_INPUT, "Le `logo` de `myarchitec.yml` n'est pas une image lisible.") from None
    clean.seek(0)
    p = doc.add_paragraph()
    set_picture_alt_text(p.add_run().add_picture(clean, width=Cm(min(max_width_cm, max_height_cm * ratio))), "Logo du projet")


def add_cover_page(
    doc: Document,
    *,
    doc_title: str,
    project_name: str,
    meta_rows: Sequence[Sequence[str]],
    subtitle_badge: str | None = None,
) -> None:
    """Page de garde standardisée (Page 1) suivie d'une Table des matières dédiée (Page 2)."""
    project = current_project()
    if project is not None and project.logo:
        add_logo(doc, project.logo)
    title_p = doc.add_paragraph()
    title_p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    title_p.paragraph_format.space_before = Pt(36)
    trun = title_p.add_run(doc_title)
    trun.font.size = Pt(23)
    trun.font.bold = True
    trun.font.color.rgb = RGBColor(0x1B, 0x36, 0x5D)

    sub_p = doc.add_paragraph()
    sub_label = f"{project_name} · {subtitle_badge}" if subtitle_badge else project_name
    srun = sub_p.add_run(sub_label)
    srun.font.size = Pt(15.5)
    srun.font.color.rgb = RGBColor(0x2B, 0x4C, 0x7E)

    add_styled_table(
        doc,
        ["Propriété", "Valeur"],
        meta_rows,
        rich_inline=True,
    )
    doc.add_page_break()

    toc_title_p = doc.add_paragraph()
    toc_title_p.paragraph_format.space_before = Pt(4)
    toc_title_p.paragraph_format.space_after = Pt(6)
    toc_title_p.paragraph_format.keep_with_next = True
    toc_title_run = toc_title_p.add_run("Table des matières")
    toc_title_run.font.name = "Segoe UI"
    toc_title_run.font.size = Pt(13)
    toc_title_run.font.bold = True
    toc_title_run.font.color.rgb = RGBColor(0x2B, 0x4C, 0x7E)
    add_toc_block(doc)
    doc.add_page_break()


def convert_docx_to_pdf(docx_path: Path, output_dir: Path) -> tuple[Path | None, str | None]:
    """Convertit un DOCX en PDF via LibreOffice (`soffice`) si disponible.

    Le sommaire du Word est numéroté d'abord : dans un PDF, personne ne le recalculera.
    """
    soffice = shutil.which("soffice")
    if not soffice:
        return None, "Conversion PDF ignorée : `soffice` absent du PATH."
    fill_toc_page_numbers([docx_path])
    pdf_path = output_dir / f"{docx_path.stem}.pdf"
    with tempfile.TemporaryDirectory() as tmp:
        # Passage par un dossier neuf : un PDF d'une exécution précédente ne passe pas pour le résultat de celle-ci
        said = run_soffice_to_pdf(soffice, [docx_path], Path(tmp))
        fresh = Path(tmp) / pdf_path.name
        if not fresh.is_file():
            return None, f"Conversion PDF échouée : {said}"
        try:
            shutil.copyfile(fresh, pdf_path)
        except OSError as exc:
            return None, f"PDF non écrit dans '{pdf_path}' : {exc.strerror or exc}"
    return pdf_path, None


def safe_save_docx(doc: Document, target_path: Path) -> tuple[Path, str | None]:
    """Sauvegarde un DOCX ; si le fichier est verrouillé (ex. ouvert dans Word), écrit un fichier de secours horodaté."""
    try:
        doc.save(str(target_path))
        return target_path, None
    except PermissionError:
        stamp = datetime.now().strftime("%H%M%S")
        fallback = target_path.with_stem(f"{target_path.stem}-{stamp}")
        doc.save(str(fallback))
        warning = (
            f"Fichier '{target_path.name}' verrouillé (ouvert dans Word) : "
            f"livrable écrit dans '{fallback.name}'."
        )
        return fallback, warning


def verify_docx_no_secrets(docx_path: Path, label: str = "DOCX") -> Document:
    """Rouvre un fichier Word généré et garantit l'absence de secret en clair."""
    reopened = Document(str(docx_path))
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
            f"Secret non masqué détecté dans le document {label} généré: {', '.join(leaked)}.",
        )
    return reopened
