"""Lecture des volets Markdown des spécifications : tableaux, schémas Mermaid et décomptes. Le dessin est dans ``spec_figures``."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
import html
import re
from typing import Any


def _clean_md_inline(text: str) -> str:
    """Nettoie les marqueurs Markdown et entités HTML sans altérer les globs dans `code`."""
    txt = html.unescape(str(text or "")).strip()
    parts = re.split(r"(`[^`]*`)", txt)
    cleaned_parts: list[str] = []
    for part in parts:
        if part.startswith("`") and part.endswith("`") and len(part) >= 2:
            cleaned_parts.append(part[1:-1])
        else:
            p = re.sub(r"\*\*([^*]+)\*\*", r"\1", part)
            p = re.sub(r"(?<!\w)\*([^*\n]+)\*(?!\w)", r"\1", p)
            cleaned_parts.append(p)
    return re.sub(r"\s+", " ", "".join(cleaned_parts)).strip()


def _split_md_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [c.strip() for c in stripped.split("|")]


def _is_separator_row(cells: list[str]) -> bool:
    return bool(cells) and all(bool(re.fullmatch(r":?-{3,}:?", c.replace(" ", ""))) for c in cells)


def parse_markdown_tables(md_text: str) -> list[dict[str, Any]]:
    """Extrait tous les tableaux Markdown hors blocs de code avec leur titre H2/H3 parent."""
    lines = md_text.splitlines()
    tables: list[dict[str, Any]] = []
    current_h2 = ""
    current_h3 = ""
    in_code = False
    i = 0

    while i < len(lines):
        stripped = lines[i].strip()
        if stripped.startswith("```"):
            in_code = not in_code
            i += 1
            continue
        if in_code:
            i += 1
            continue

        if stripped.startswith("## "):
            current_h2 = _clean_md_inline(stripped[3:])
            current_h3 = ""
            i += 1
            continue
        if stripped.startswith("### "):
            current_h3 = _clean_md_inline(stripped[4:])
            i += 1
            continue

        if stripped.startswith("|") and i + 1 < len(lines) and lines[i + 1].strip().startswith("|"):
            headers = _split_md_row(lines[i])
            sep = _split_md_row(lines[i + 1])
            if len(headers) >= 2 and _is_separator_row(sep):
                rows: list[list[str]] = []
                j = i + 2
                while j < len(lines) and lines[j].strip().startswith("|"):
                    row_cells = _split_md_row(lines[j])
                    if len(row_cells) < len(headers):
                        row_cells.extend([""] * (len(headers) - len(row_cells)))
                    elif len(row_cells) > len(headers):
                        row_cells = row_cells[: len(headers)]
                    rows.append(row_cells)
                    j += 1
                tables.append(
                    {
                        "h2": current_h2,
                        "h3": current_h3,
                        "title": current_h3 or current_h2,
                        "headers": headers,
                        "rows": rows,
                    }
                )
                i = j
                continue
        i += 1
    return tables


def extract_mermaid_blocks(md_text: str) -> list[dict[str, Any]]:
    """Extrait tous les blocs ```mermaid avec leur contexte de section."""
    blocks: list[dict[str, Any]] = []
    lines = md_text.splitlines()
    current_section = ""
    in_mermaid = False
    in_other_code = False
    buf: list[str] = []
    idx = 0

    for line in lines:
        stripped = line.strip()
        if not in_mermaid and not in_other_code:
            if stripped.startswith("## "):
                current_section = _clean_md_inline(stripped[3:])
            elif stripped.startswith("### "):
                current_section = _clean_md_inline(stripped[4:])
            elif stripped.lower().startswith("```mermaid"):
                in_mermaid = True
                buf = []
            elif stripped.startswith("```"):
                in_other_code = True
        elif in_other_code:
            if stripped.startswith("```"):
                in_other_code = False
        elif in_mermaid:
            if stripped.startswith("```"):
                src = "\n".join(buf).strip()
                if src:
                    idx += 1
                    first_line = src.splitlines()[0].strip().lower()
                    if first_line.startswith(("statediagram-v2", "statediagram")):
                        dtype = "state"
                    elif first_line.startswith("sequencediagram"):
                        dtype = "sequence"
                    else:
                        dtype = "flowchart"
                    blocks.append(
                        {
                            "index": idx,
                            "section_title": current_section or f"Diagramme {idx}",
                            "diagram_type": dtype,
                            "source": src,
                        }
                    )
                in_mermaid = False
                buf = []
            else:
                buf.append(line)
    return blocks


def _match_table(tables: list[dict[str, Any]], *header_keywords: str) -> list[list[str]]:
    for tbl in tables:
        hdr_join = " ".join(_clean_md_inline(h).lower() for h in tbl["headers"])
        if all(kw.lower() in hdr_join for kw in header_keywords):
            return tbl["rows"]
    return []


def parse_spec_metrics(
    docs_text: dict[str, str],
    traceability: dict[str, Any] | None = None,
    audit_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Agrège les artefacts fonctionnels et techniques extraits des 3 livrables Markdown."""
    doc01 = docs_text.get("01-project-overview.md", "")
    doc02 = docs_text.get("02-functional-specifications.md", "")
    doc03 = docs_text.get("03-technical-specifications.md", "")

    t01 = parse_markdown_tables(doc01)
    t02 = parse_markdown_tables(doc02)
    t03 = parse_markdown_tables(doc03)

    # Titre projet
    project_name = "Projet"
    m_title = re.search(r"^#\s+01\s+[—-]\s+[^:]+:\s*(.+)$", doc01, re.MULTILINE)
    if m_title:
        project_name = _clean_md_inline(m_title.group(1))
    elif audit_data:
        project_name = str(audit_data.get("metadata", {}).get("project") or project_name)

    topology = "single_repo_local"
    m_topo = re.search(r"\*\*Topologie[^*]*\*\*\s*:\s*`([^`]+)`", doc01)
    if m_topo:
        topology = m_topo.group(1).strip()

    actors = _match_table(t01, "acteur")
    external_systems = _match_table(t01, "système") or _match_table(t01, "protocole")
    applications = _match_table(t01, "application")
    feat_items = _match_table(t02, "domaine", "fonctionnalit")
    permissions = _match_table(t02, "surface") or _match_table(t02, "droits")
    business_rules = _match_table(t02, "règle")
    if not business_rules:
        for tbl in t02:
            rg_only = [r for r in tbl["rows"] if r and re.match(r"^RG-\d+$", _clean_md_inline(r[0]))]
            if rg_only:
                business_rules = rg_only
                break
    tech_stack = _match_table(t03, "composant", "version") or _match_table(t03, "version")
    interfaces = (
        _match_table(t03, "type", "sécurité")
        or _match_table(t03, "type", "chemin")
        or _match_table(t03, "type", "contrat")
        or _match_table(t03, "interface")
    )
    stores = _match_table(t03, "support", "store") or _match_table(t03, "persistance") or _match_table(t03, "support")
    risks = _match_table(t03, "sévérité") or _match_table(t03, "constat")
    if not risks and audit_data:
        for f in audit_data.get("findings") or []:
            if isinstance(f, dict):
                risks.append(
                    [
                        str(f.get("finding_id") or "-"),
                        str(f.get("severity") or "medium"),
                        str(f.get("title") or "-"),
                        str(f.get("impact") or "-"),
                    ]
                )

    uc_matches = re.findall(r"^###\s+(UC-\d+)\s+[—-]\s+(.+)$", doc02, re.MULTILINE)

    # Traceability
    c_total = int((traceability or {}).get("citations_total") or 0)
    c_verified = int((traceability or {}).get("citations_verified") or 0)
    by_doc_counts: dict[str, int] = defaultdict(int)
    for item in (traceability or {}).get("citations", []):
        by_doc_counts[str(item.get("document", "autre"))] += 1

    return {
        "project_name": project_name,
        "topology": topology,
        "generated_at": str((traceability or {}).get("generated_at") or date.today().isoformat()),
        "actors": actors,
        "external_systems": external_systems,
        "applications": applications,
        "feat_items": feat_items,
        "permissions": permissions,
        "use_cases": uc_matches,
        "business_rules": business_rules,
        "tech_stack": tech_stack,
        "interfaces": interfaces,
        "stores": stores,
        "risks": risks,
        "citations_total": c_total,
        "citations_verified": c_verified,
        "citations_by_doc": dict(by_doc_counts),
        "audit_data": audit_data,
    }
