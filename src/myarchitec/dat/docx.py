"""DAT au format Word : le même contenu que ``dat.md``, avec les diagrammes C4 et de déploiement en images."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re
from typing import Any

from docx import Document
from docx.shared import Pt

from myarchitec.daa.blocks import split_cells
from myarchitec.daa.docx import PAGE_CM, breakable, column_widths
from myarchitec.daa.figures import render_overview, render_split
from myarchitec.report_mcp.docx_theme import (
    add_callout_box,
    add_cover_page,
    add_figures,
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

from .c4_builder import STATUS_FR, c4_drawing
from .models import ArchitectureKnowledgeModel, C4DiagramSpec

DOC_TITLE = "Dossier d'architecture technique"
LEGEND = "La couleur donne le rôle de chaque élément. Un trait pointillé est un lien déduit ou à confirmer."
SEMANTIC_HEADERS = {"Sévérité", "Criticité", "Gravité"}


def _blocks(markdown: str) -> list[tuple[str, Any]]:
    """Découpe ``dat.md``. Un gabarit personnalisé est accepté : une ligne de tableau trop courte est complétée."""
    lines = re.sub(r"\A---\n.*?\n---\n", "", markdown, count=1, flags=re.S).splitlines()
    out: list[tuple[str, Any]] = []
    i = 0
    while i < len(lines):
        raw = lines[i]
        s = raw.strip()
        i += 1
        if not s or re.fullmatch(r"-{3,}|\*{3,}", s):
            continue
        if s.startswith("```"):
            body = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                body.append(lines[i])
                i += 1
            i += 1
            out.append(("mermaid" if s[3:].strip() == "mermaid" else "code", "\n".join(body)))
        elif m := re.match(r"^(#{1,6}) (.*)$", s):
            out.append((f"h{min(len(m[1]) - 1, 3)}", m[2]))
        elif s.startswith("|") and i < len(lines) and re.fullmatch(r"\|(\s*:?-+:?\s*\|)+", lines[i].strip()):
            head, rows = split_cells(s), []
            i += 1
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = split_cells(lines[i])
                # Les cellules en trop rejoignent la dernière : rien n'est retiré.
                if len(cells) > len(head):
                    cells = [*cells[: len(head) - 1], " | ".join(cells[len(head) - 1 :])]
                rows.append(cells + [""] * (len(head) - len(cells)))
                i += 1
            out.append(("table", (head, rows)))
        elif s.startswith(">"):
            out.append(("quote", s.lstrip("> ")))
        elif re.match(r"^[-*] ", s):
            out.append(("bullet", s[2:]))
        else:
            out.append(("text", s))
    return out


# Le Markdown et le JSON gardent les codes du schéma ; le document imprimé les dit en français.
CODES_FR = {**STATUS_FR, "TO_CONFIRM": "à confirmer", "UNKNOWN": "inconnu", "CONFLICT": "contradiction", "STALE": "périmé", "HIGH": "élevée",
            "MEDIUM": "moyenne", "LOW": "faible", "NONE": "aucune", "NEEDS_REVIEW": "à relire", "COMPLETE": "complet", "PARTIAL": "partiel",
            "MISSING": "absent", "PROPOSED": "proposé", "VALIDATED": "validé", "REJECTED": "refusé"}
_CODE_RE = re.compile(r"`(critical|high|medium|low)`|(?<![\w`./-])(`?)(" + "|".join(CODES_FR) + r")\2(?![\w`./-])")
_LEVELS_FR = {"critical": "critique", "high": "élevée", "medium": "moyenne", "low": "faible"}


def _in_french(text: str) -> str:
    return _CODE_RE.sub(lambda m: _LEVELS_FR[m[1]] if m[1] else CODES_FR[m[3]], text)


def _inline(text: str) -> str:
    """``_italique_`` et ``**`code`**`` s'écrivent autrement dans les styles Word du projet ; le code reste tel quel."""
    text = re.sub(r"\*\*(`[^`]+`)\*\*", r"\1", text)
    return "".join(p if p.startswith("`") else re.sub(r"(?<!\w)_(\S.*?)_(?!\w)", r"*\1*", p) for p in re.split(r"(`[^`]*`)", text))


def _widths(head: list[str], rows: list[list[str]], wide: bool) -> tuple[list[float], bool]:
    return column_widths(head, [[breakable(c) for c in r] for r in rows], PAGE_CM[wide])


def _relations(spec: C4DiagramSpec) -> list[str]:
    """Nature de chaque lien, que la figure ne porte pas ; les liens de même nature partent de la même ligne."""
    names = {e.id: e.name for e in spec.elements}
    kinds: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for r in spec.relations:
        kind = r.label + (f" ({r.protocol})" if r.protocol else "") + f", {STATUS_FR[r.status]}"
        kinds[kind][names.get(r.source_id, r.source_id)].append(names.get(r.target_id, r.target_id))
    out = []
    for kind, by in kinds.items():
        users: dict[str, list[str]] = defaultdict(list)
        for a, targets in by.items():
            for b in dict.fromkeys(targets):
                users[b].append(a)
        # Le côté qui compte le moins de noms ouvre la phrase : cinq services vers une base font une ligne, pas cinq.
        said = [f"{', '.join(a)} → {b}" for b, a in users.items()] if len(users) < len(by) else [f"{a} → {', '.join(dict.fromkeys(b))}" for a, b in by.items()]
        out.append(f"**{kind}** : " + " ; ".join(said))
    return out


def _figures(spec: C4DiagramSpec, folder: Path, prefix: str, landscape: bool) -> list[Any]:
    nodes, edges, legend = c4_drawing(spec)
    parts = render_split(nodes, edges, folder, prefix, landscape=landscape, max_edges=40, legend=legend)
    # Partagé en plusieurs figures, le schéma garde d'abord une page qui montre tout.
    whole = render_overview(nodes, edges, folder / f"{prefix}-00.png", landscape=landscape, legend=legend) if len(parts) > 1 else None
    return [whole, *parts] if whole else parts


def write_dat_docx(model: ArchitectureKnowledgeModel, markdown: str, output_dir: Path) -> dict[str, Any]:
    """Écrit ``dat.docx`` et ses figures (``figures/``) ; ``markdown`` est le contenu de ``dat.md``."""
    template = default_template_path()
    doc = Document(str(template if template.exists() else build_default_template(template)))
    for section in doc.sections:
        ensure_a4_section(section)
        set_header_text(section, f"Architecture technique — {model.component_name}")
    git = model.generation_metadata.git
    meta = [["Composant", f"`{model.component_id}`"], ["Date", str(model.generation_metadata.generated_at)[:10]]]
    if git.commit_sha:
        meta.append(["Version analysée", f"`{git.commit_sha[:8]}`" + (f" (branche `{git.branch}`)" if git.branch else "")])
    if model.completeness:
        meta.append(["État de complétude", _in_french(f"`{getattr(model.completeness.status, 'value', model.completeness.status)}`")])
    meta += [["Instantané", f"`{model.snapshot_hash[:19]}`"], ["Questions ouvertes", str(len(model.open_questions))]]
    add_cover_page(doc, doc_title=DOC_TITLE, project_name=model.component_name, meta_rows=meta)

    blocks = [(kind, body if kind in ("mermaid", "code") else ([_in_french(c) for c in body[0]], [[_in_french(c) for c in r] for r in body[1]])
               if kind == "table" else _in_french(body)) for kind, body in _blocks(markdown)]
    folder = output_dir / "figures"
    for old in folder.glob("dat-*.png"):
        old.unlink()
    specs = {d.mermaid_code.strip(): d for d in (*model.c4_diagrams, *model.documented_diagrams) if d.elements}
    number, title, legend_done = 0, "", False
    for k, (kind, body) in enumerate(blocks):
        if kind == "h0":
            continue
        if kind.startswith("h"):
            title = clean_md_inline(_inline(body))
            if kind == "h1":
                end = next((j for j in range(k + 1, len(blocks)) if blocks[j][0] == "h1"), len(blocks))
                ensure_orientation(doc, any(b[0] == "table" and not _widths(*b[1], False)[1] for b in blocks[k:end]))
            doc.add_heading(title, level=int(kind[1]))
        elif kind == "mermaid":
            spec = specs.get(body.strip())
            if spec is None:
                p = doc.add_paragraph()
                add_rich_runs(p, "Ce diagramme vient d'un gabarit personnalisé : il est dans `dat.md`.", font_size=9.6)
                continue
            # Dans le sens de la page : un titre n'est jamais séparé de sa figure par un changement d'orientation.
            figs = _figures(spec, folder, f"dat-{k:03d}", is_landscape_active(doc))
            whole = figs[0].path.stem.endswith("-00") if figs else False
            for i, fig in enumerate(figs, 0 if whole else 1):
                parts = len(figs) - whole
                caption = spec.title + (", vue d'ensemble" if not i else f", détail {i}/{parts}" if whole else f" ({i}/{parts})" if parts > 1 else "")
                number = add_figures(doc, [fig], caption, "" if legend_done else LEGEND, number)
                legend_done = True
            for line in _relations(spec) if spec.level != "deployment" else []:
                add_rich_runs(doc.add_paragraph(style="List Bullet"), line, font_size=9.5)
        elif kind == "table":
            head, rows = body
            wide = is_landscape_active(doc)
            add_styled_table(doc, head, rows, landscape=wide, col_widths_cm=_widths(head, rows, wide)[0],
                             semantic_cols={i for i, h in enumerate(head) if h in SEMANTIC_HEADERS} or None)
        elif kind == "quote":
            if not title:
                continue  # état, identité et instantané : déjà sur la page de garde
            if m := re.match(r"\*\*([^*]+?)\s*:\*\*\s*(.*)", body):
                add_callout_box(doc, m[1], _inline(m[2]))
            else:
                add_callout_box(doc, "À savoir", _inline(body))
        elif kind == "code":
            doc.add_paragraph(body, style="CodeBlock")
        else:
            p = doc.add_paragraph(style="List Bullet" if kind == "bullet" else None)
            p.paragraph_format.space_after = Pt(2.5 if kind == "bullet" else 5)
            p.paragraph_format.keep_with_next = kind == "text" and k + 1 < len(blocks) and blocks[k + 1][0] in ("mermaid", "table")
            italic = kind == "text" and body.startswith("_") and body.endswith("_")
            add_rich_runs(p, body[1:-1] if italic else _inline(body), font_size=9.5)
            for run in p.runs if italic else []:
                run.italic = True
    populate_toc(doc)
    path, warning = safe_save_docx(doc, output_dir / "dat.docx")
    verify_docx_no_secrets(path, label="d'architecture technique")
    return {"path": str(path), "figures": number, "warning": warning}
