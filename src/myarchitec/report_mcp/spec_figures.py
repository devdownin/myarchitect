"""Dessin des figures de spécifications : PNG à taille d'impression pour Word, SVG pour la page HTML.

Le contenu vient de ``spec_charts``, qui lit les trois volets Markdown.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import replace
import html
from pathlib import Path
import re
from typing import Any

from myarchitec.common.diagram_labels import shared_prefix
from myarchitec.common.models import ComplianceStatus
from myarchitec.common.visual_theme import AMBER, BAR, DARK_RED, GREEN, INK, PRIMARY, RED, SLATE, TRACK
from myarchitec.daa.figures import (
    DiagramEdge,
    DiagramNode,
    RenderedFigure,
    draw_sequence,
    render_diagram,
    render_overview,
    render_split,
    text_width,
)

from .charts import BODY, SMALL, WIDTH, _Sheet, _status_box, _wrap
from .docx_theme import translate_spec_token_fr
from .spec_charts import _clean_md_inline, extract_mermaid_blocks, parse_spec_metrics


def _decode_mermaid_label(raw: str) -> str:
    txt = html.unescape(raw.strip().strip('"').strip("'"))
    txt = re.sub(r"</?(?:i|b|small|em|strong)>", "", re.sub(r"<br\s*/?>", "\n", txt.replace("\\n", "\n")))
    lines = [re.sub(r"\s+", " ", part).strip() for part in txt.splitlines()]
    return "\n".join(p for p in lines if p)


# Forme Mermaid -> rôle, puis mots du nom quand la forme ne dit rien.
_SHAPE_TONES = (("[(", "database"), ("[[", "topic"), ("{{", "topic"), ("([", "link"), ("((", "link"))
_WORD_TONES = (
    ("link", r"users?|utilisateurs?|clients?|op[ée]rateurs?|operators?|browser|navigateur|partenaires?|externes?"),
    ("database", r"postgres\w*|mysql|mariadb|oracle|sql ?server|mongo\w*|redis|h2|elasticsearch|bdd|database|base de données|db"),
    ("topic", r"kafka|rabbit\w*|brokers?|queues?|files? de messages|topics?|dlq|event hubs?|service bus"),
)


def _node_tone(token: str, label: str) -> str:
    shape = re.sub(r"^[\w.\-]+", "", token.strip())
    for mark, tone in _SHAPE_TONES:
        if shape.startswith(mark):
            return tone
    return next((tone for tone, words in _WORD_TONES if re.search(rf"\b(?:{words})\b", label, re.IGNORECASE)), "component")


def _parse_node_token(token: str) -> tuple[str, str | None]:
    tok = token.strip().rstrip(";")
    if not tok:
        return "", None
    tok = re.sub(r":::\w+$", "", tok)
    patterns = (
        r'^([A-Za-z0-9_.\-]+)\{\{"?(.+?)"?\}\}$',
        r'^([A-Za-z0-9_.\-]+)\(\["?(.+?)"?\]\)$',
        r'^([A-Za-z0-9_.\-]+)\[\["(.+?)"\]\]$',
        r'^([A-Za-z0-9_.\-]+)\[\[(.+?)\]\]$',
        r'^([A-Za-z0-9_.\-]+)\[\("(.+?)"\)\]$',
        r'^([A-Za-z0-9_.\-]+)\(\("(.+?)"\)\)$',
        r'^([A-Za-z0-9_.\-]+)\["(.+?)"\]$',
        r'^([A-Za-z0-9_.\-]+)\[\((.+?)\)\]$',
        r'^([A-Za-z0-9_.\-]+)\(\((.+?)\)\)$',
        r'^([A-Za-z0-9_.\-]+)\[(.+?)\]$',
        r'^([A-Za-z0-9_.\-]+)\("(.+?)"\)$',
        r'^([A-Za-z0-9_.\-]+)\((.+?)\)$',
        r'^([A-Za-z0-9_.\-]+)\{"(.+?)"\}$',
        r'^([A-Za-z0-9_.\-]+)\{(.+?)\}$',
    )
    for pat in patterns:
        m = re.match(pat, tok)
        if m:
            return m.group(1), _decode_mermaid_label(m.group(2))
    m_id = re.match(r"^([A-Za-z0-9_.\-]+)$", tok)
    if m_id:
        return m_id.group(1), None
    return "", None


_ARROW_TOKEN_RE = re.compile(
    r'(\-\.\-\>\|"[^"]*"\||'
    r'\-\.\-\>\|[^|]*\||'
    r'\-\.\-\>|'
    r'==>\|"[^"]*"\||'
    r'==>\|[^|]*\||'
    r'==>|'
    r'\-\-\>\|"[^"]*"\||'
    r'\-\-\>\|[^|]*\||'
    r'\-\-\>|'
    r'\-\-\s+[^\-]+\s+\-\-\>|'
    r'---|'
    r'<-->)'
)


def _extract_arrow_label(op: str) -> tuple[str, bool]:
    """Texte du lien, et vrai s'il est en pointillé."""
    m = re.search(r"\|(.+?)\|", op) or re.match(r"^--\s+(.+?)\s+-->$", op.strip())
    return _decode_mermaid_label(m.group(1)).replace("\n", " ") if m else "", "-." in op


def _parse_flowchart(src: str) -> tuple[list[DiagramNode], list[DiagramEdge]]:
    labels: dict[str, str] = {}
    tones: dict[str, str] = {}
    edges: list[DiagramEdge] = []
    for raw in src.splitlines():
        ln = raw.strip()
        if not ln or ln.lower().startswith(("flowchart", "graph ", "%%", "subgraph", "end", "classdef", "class ", "style ", "click ", "linkstyle", "direction ")):
            continue
        parts = _ARROW_TOKEN_RE.split(ln)
        chain: list[str] = []
        for part in parts[::2]:
            nid, label = _parse_node_token(part)
            if not nid:
                continue
            if label or nid not in labels:
                labels[nid] = label or nid
                tones[nid] = _node_tone(part, labels[nid])
            chain.append(nid)
        for a, b, op in zip(chain, chain[1:], parts[1::2], strict=False):
            text, dashed = _extract_arrow_label(op)
            edges.append(DiagramEdge(a, b, dashed=dashed, label=text))
    # L'élément que le schéma décrit est relié à tous les autres ; sans lui, aucun service ne ressort plus qu'un autre.
    degree = Counter(x for e in edges if e.source != e.target for x in (e.source, e.target))
    linked = sum(e.source != e.target for e in edges)
    hub = max((n for n in labels if tones[n] == "component"), key=lambda n: degree[n], default="")
    nodes = []
    for nid, label in labels.items():
        name, _, note = label.partition("\n")
        nodes.append(DiagramNode(nid, name, note.replace("\n", " "), "app" if nid == hub and degree[nid] > 1 and degree[nid] == linked else tones[nid]))
    return nodes, edges


def _parse_states(src: str) -> tuple[list[DiagramNode], list[DiagramEdge]]:
    names: dict[str, DiagramNode] = {}
    edges: list[DiagramEdge] = []
    for raw in src.splitlines():
        m = re.match(r"^\s*(\[\*\]|[\w.\-]+)\s*-->\s*(\[\*\]|[\w.\-]+)\s*(?::\s*(.+))?$", raw)
        if not m:
            continue
        ends = []
        for state, edge_name in ((m[1], "Début"), (m[2], "Fin")):
            nid = f"*{edge_name}" if state == "[*]" else state
            names.setdefault(nid, DiagramNode(nid, edge_name, tone="platform") if state == "[*]" else DiagramNode(nid, state, tone="component"))
            ends.append(nid)
        edges.append(DiagramEdge(ends[0], ends[1], label=_decode_mermaid_label(m[3] or "").replace("\n", " ")))
    return list(names.values()), edges


def _parse_sequence(src: str) -> tuple[dict[str, str], list[tuple[str, str, str, bool]]]:
    names: dict[str, str] = {}
    messages: list[tuple[str, str, str, bool]] = []
    for raw in src.splitlines():
        ln = raw.strip()
        if m := re.match(r"^(?:participant|actor)\s+([\w.\-]+)(?:\s+as\s+(.+))?$", ln, re.IGNORECASE):
            names[m[1]] = _decode_mermaid_label(m[2] or m[1]).replace("\n", " ")
        elif m := re.match(r"^([\w.\-]+?)\s*(-?->>?)\s*[+-]?([\w.\-]+)\s*:\s*(.+)$", ln):
            for p in (m[1], m[3]):
                names.setdefault(p, p)
            messages.append((m[1], m[3], _decode_mermaid_label(m[4]).replace("\n", " "), m[2].startswith("--")))
    return names, messages


SEQUENCE_STEPS = {False: 22, True: 12}  # messages par figure, en portrait et en paysage


def render_mermaid_figures(src: str, path: Path, *, landscape: bool = False) -> list[RenderedFigure]:
    """Un schéma Mermaid (flowchart, état, séquence) en une ou plusieurs figures.

    En PNG, trop grand pour la page, il est découpé : ``path`` porte alors un numéro. En SVG, il est toujours entier.
    """
    screen = path.suffix == ".svg"
    kind = src.split(None, 1)[0].lower() if src.strip() else ""
    if kind.startswith("sequencediagram"):
        names, messages = _parse_sequence(src)
        if not messages:
            return []
        size = len(messages) if screen else SEQUENCE_STEPS[landscape or len(names) > 6]
        parts = [messages[k:k + size] for k in range(0, len(messages), size)]
        return [draw_sequence(names, part, path if len(parts) == 1 else path.with_name(f"{path.stem}-{k + 1:02d}{path.suffix}"), k * size + 1)
                for k, part in enumerate(parts)]
    states = kind.startswith("statediagram")
    nodes, edges = _parse_states(src) if states else _parse_flowchart(src)
    legend = "" if states else "|"  # des états n'ont pas de rôle à expliquer
    if not nodes:
        return []
    if not states and (prefix := shared_prefix(n.title for n in nodes if n.tone in ("app", "component"))):
        nodes = [replace(n, title=n.title.removeprefix(prefix), full=n.full or n.title) if n.tone in ("app", "component") else n for n in nodes]
        legend = f"|=Préfixe commun retiré : {prefix}"
    if screen:
        return [render_diagram(nodes, edges, path, legend=legend)]
    figures = render_split(nodes, edges, path.parent, path.stem, landscape=landscape or None, legend=legend)
    if len(figures) > 1 and not states:
        # Partagé, le schéma garde d'abord une page qui montre tout.
        if whole := render_overview(nodes, edges, path.with_name(f"{path.stem}-00.png"), landscape=landscape, legend=legend):
            figures = [replace(whole, note="Vue d'ensemble ; le détail suit."), *figures]
    if len(figures) == 1:
        figures = [replace(figures[0], path=figures[0].path.replace(path))]
    return figures


PAGE_H = {False: 500.0, True: 320.0}  # points laissés à une figure sous son titre de chapitre


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n < 2 else many}"


def _bar(sheet: _Sheet, label: str, n: int, peak: int, *, left: float = 150.0, color: str = BAR, note: str = "") -> None:
    """Une ligne : libellé, barre, nombre, et au besoin une précision à droite du nombre."""
    room = 130.0 if note else WIDTH - left - 34
    sheet.text(0, label, dy=6)
    width = room * n / (peak or 1)
    if n:
        sheet.rect(left, width, 8, color, dy=2, r=min(2, width / 2))
    x = left + width + (6 if n else 0)
    sheet.text(x, str(n), bold=True, dy=6)
    x += text_width(str(n), BODY, True) + 8
    lines = _wrap(note, WIDTH - x) if note else []
    for k, line in enumerate(lines):
        sheet.text(x, line, SMALL, color=SLATE, dy=6 + 12 * k)
    sheet.y += max(17, 12 * len(lines) + 5)


def render_spec_coverage_dashboard(metrics: dict[str, Any], output_path: Path) -> Path:
    """Part des citations retrouvées dans le code, puis nombre d'éléments décrits."""
    total, verified = metrics["citations_total"], metrics["citations_verified"]
    title = (f"{verified} citations sur {total} retrouvées dans le code" if total else "Citations non contrôlées dans le code")
    sheet = _Sheet(title, "Une citation donne un fichier et ses lignes. Elle est retrouvée quand ces lignes existent dans le dépôt lu."
                   if total else "Aucune citation n'a été comparée au dépôt : les affirmations restent à vérifier.")
    if total:
        sheet.rect(0, WIDTH, 8, TRACK, dy=0, r=3)
        if verified:
            sheet.rect(0, max(6, WIDTH * verified / total), 8, GREEN if verified == total else AMBER, dy=0, r=3)
        sheet.y += 15
        by_doc = metrics["citations_by_doc"]
        counts = [(label, by_doc.get(name, 0)) for label, name in (
            ("vue d'ensemble", "01-project-overview.md"), ("fonctionnel", "02-functional-specifications.md"),
            ("technique", "03-technical-specifications.md"))]
        sheet.text(0, "Citations par volet : " + ", ".join(f"{label} {n}" for label, n in counts) + ".", SMALL, color=SLATE, dy=5)
        sheet.y += 14
    sheet.heading("Éléments décrits")
    rows = [(label, len(metrics[key])) for label, key in (
        ("Fonctionnalités (FEAT)", "feat_items"), ("Cas d'usage (UC)", "use_cases"), ("Règles métier (RG)", "business_rules"),
        ("Acteurs", "actors"), ("Systèmes externes", "external_systems"), ("Interfaces", "interfaces"),
        ("Modèles de données", "stores"), ("Dettes et risques", "risks"))]
    peak = max(n for _label, n in rows)
    for label, n in rows:
        _bar(sheet, label, n, peak)
    return sheet.save(output_path)


def _cell(row: list[str], k: int, default: str = "") -> str:
    return (_clean_md_inline(row[k]) if len(row) > k else "") or default


def _fitted(draw: Callable[[int], _Sheet], levels: int, limit: float) -> _Sheet:
    """Première version, de la plus détaillée à la plus courte, qui tient dans ``limit``."""
    sheet = draw(0)
    for level in range(1, levels):
        if sheet.y <= limit:
            break
        sheet = draw(level)
    return sheet


def render_functional_capability_map(metrics: dict[str, Any], output_path: Path) -> Path | None:
    """Fonctionnalités par domaine. Ce qui ne tient pas dans la page est annoncé, jamais coupé en silence."""
    grouped: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    for row in metrics["feat_items"]:
        fid = _cell(row, 0, "FEAT")
        grouped[_cell(row, 1, "Domaine")].append((fid, _cell(row, 2, fid), _cell(row, 3)))
    # Un domaine qui porte le nom de sa seule fonctionnalité : la figure répéterait la première colonne du tableau.
    if all(len(items) == 1 and items[0][1].casefold() == domain.replace("-", " ").casefold() for domain, items in grouped.items()):
        return None
    limit = float("inf") if output_path.suffix == ".svg" else PAGE_H[False]
    total = sum(map(len, grouped.values()))
    left = 64.0

    def draw(level: int) -> _Sheet:
        sheet = _Sheet(f"{_plural(total, 'fonctionnalité', 'fonctionnalités')} dans {_plural(len(grouped), 'domaine', 'domaines')}",
                       f"{_plural(len(metrics['use_cases']), 'cas d’usage', 'cas d’usage')} et "
                       f"{_plural(len(metrics['business_rules']), 'règle métier', 'règles métier')} les détaillent.")
        for k, (domain, items) in enumerate(grouped.items()):
            if level == 2 and sheet.y > limit - 60:
                rest = len(grouped) - k
                sheet.text(0, f"Et {_plural(rest, 'autre domaine', 'autres domaines')}, dans le tableau.", SMALL, color=SLATE, dy=9)
                sheet.y += 16
                break
            for line in _wrap(domain, WIDTH, BODY, True):
                sheet.text(0, line, bold=True, color=PRIMARY, dy=7)
                sheet.y += 13
            sheet.rect(0, WIDTH, 0.8, TRACK, dy=1)
            sheet.y += 5
            if level == 2:
                for line in _wrap(", ".join(name for _fid, name, _desc in items), WIDTH)[:3]:
                    sheet.text(0, line, SMALL, dy=5)
                    sheet.y += 12
            else:
                for fid, name, desc in items:
                    sheet.text(0, fid, SMALL, color=SLATE, dy=6)
                    for line in _wrap(name, WIDTH - left, BODY):
                        sheet.text(left, line, dy=6)
                        sheet.y += 12
                    for line in _wrap(desc, WIDTH - left) if level == 0 else []:
                        sheet.text(left, line, SMALL, color=SLATE, dy=5)
                        sheet.y += 12
                    sheet.y += 3
            sheet.y += 7
        return sheet

    return _fitted(draw, 3, limit).save(output_path)


_POSTURES = (
    (ComplianceStatus.NON_COMPLIANT, "Sans auth native",
     ("non authentifi", "sans auth", "aucune auth", "désactivé par défaut", "no auth", "anonyme", "permitall", "allowanonymous")),
    (ComplianceStatus.NOT_VERIFIABLE, "À préciser", ("à préciser",)),
    (ComplianceStatus.COMPLIANT, "Auth / Garde-fou fort",
     ("oauth", "jwt", "bearer", "tls", "hmac", "scope", "approbation", "preauthorize", "authorize", "requireauthorization", "hasrole", "authenticated")),
)


def _security_posture(rights_text: str) -> tuple[str, ComplianceStatus]:
    """Contrôle d'accès lu dans le texte ; une règle non trouvée reste « à préciser », ce n'est pas une absence d'authentification."""
    low = rights_text.lower()
    for status, label, words in _POSTURES:
        if any(w in low for w in words):
            return label, status
    return "Accès restreint / mixte", ComplianceStatus.PARTIALLY_COMPLIANT


def render_actor_surface_matrix(metrics: dict[str, Any], output_path: Path) -> Path | None:
    """Qui accède à quoi, et sous quel contrôle."""
    rows = metrics["permissions"] or metrics["actors"]
    if not rows:
        return None
    entries = []
    for row in rows:
        actor, surface, rights = (_cell(row, k, "-") for k in range(3))
        entries.append((actor, surface, rights, *_security_posture(f"{rights} {surface}")))
    count = Counter(status for *_x, status in entries)
    unsafe, unknown = count[ComplianceStatus.NON_COMPLIANT], count[ComplianceStatus.NOT_VERIFIABLE]
    accesses = _plural(len(entries), "accès", "accès")
    if unsafe:
        title = f"{_plural(unsafe, 'accès', 'accès')} sur {len(entries)} sans authentification"
    elif unknown:
        title = "Contrôle d'accès à préciser" + (f" pour {unknown} accès sur {len(entries)}" if unknown < len(entries) else "")
    else:
        title = f"{accesses} : un contrôle est décrit pour chacun" if len(entries) > 1 else "Un accès, avec un contrôle décrit"
    limit = float("inf") if output_path.suffix == ".svg" else PAGE_H[False]
    sheet = _Sheet(title, "Contrôle lu dans le texte des spécifications, pas testé sur l'application.")
    control, surface_x = 112.0, 238.0
    for x, head in ((0, "Acteur"), (control, "Contrôle"), (surface_x, "Surface et droits")):
        sheet.text(x, head, SMALL, bold=True, color=SLATE, dy=5)
    sheet.y += 14
    for k, (actor, surface, rights, label, status) in enumerate(entries):
        names = _wrap(actor, control - 10, BODY, True)
        texts = [(s, BODY) for s in _wrap(surface, WIDTH - surface_x, BODY)] + [(s, SMALL) for s in _wrap(rights, WIDTH - surface_x)]
        height = 12 * max(len(names), len(texts)) + 9
        if sheet.y + height > limit:
            sheet.text(0, f"Et {_plural(len(entries) - k, 'autre accès', 'autres accès')}, dans le tableau.", SMALL, color=SLATE, dy=9)
            sheet.y += 16
            break
        sheet.rect(0, WIDTH, 0.8, TRACK, dy=0)
        sheet.y += 4
        for n, line in enumerate(names):
            sheet.text(0, line, bold=True, dy=6 + 12 * n)
        _status_box(sheet, control, status, 1.5)
        sheet.text(control + 14, label, SMALL, dy=6)
        for n, (line, size) in enumerate(texts):
            sheet.text(surface_x, line, size, color=SLATE if size == SMALL else INK, dy=6 + 12 * n)
        sheet.y += height - 4
    return sheet.save(output_path)


_SEVERITIES = (("Critique", DARK_RED, ("crit",)), ("Élevée", RED, ("high", "élev", "elev")), ("Moyenne", AMBER, ("med", "moy")))


def _kinds(rows: list[list[str]], limit: int = 5) -> str:
    """« REST 17, Kafka 3 » : les lignes d'un tableau, comptées par leur première colonne."""
    counts = Counter(translate_spec_token_fr(_cell(r, 0, "non précisé")) for r in rows).most_common()
    text = ", ".join(name.replace("_", " ") + (f" {n}" if n > 1 else "") for name, n in counts[:limit])
    return text + (f", et {len(counts) - limit} autres" if len(counts) > limit else "")


def render_tech_landscape(metrics: dict[str, Any], output_path: Path) -> Path | None:
    """Dettes par sévérité, puis composants et contrats de l'application."""
    stack, stores, risks = metrics["tech_stack"], metrics["stores"], metrics["risks"]
    if not (stack or stores or risks):
        return None
    buckets: dict[str, list[str]] = {label: [] for label in (*(s[0] for s in _SEVERITIES), "Faible ou info")}
    for row in risks:
        low = _cell(row, 1).lower()
        buckets[next((label for label, _c, words in _SEVERITIES if any(w in low for w in words)), "Faible ou info")].append(_cell(row, 0))
    worst = next((label for label, ids in buckets.items() if ids), "")
    if risks:
        n = len(buckets[worst])
        title = f"{_plural(len(risks), 'dette ou risque technique', 'dettes et risques techniques')}" + (
            f", dont {n} de sévérité {worst.lower()}" if n < len(risks) else f", de sévérité {worst.lower()}")
    else:
        title = "Aucune dette technique relevée" if metrics["audit_data"] else "Dettes techniques non évaluées"
    sheet = _Sheet(title, "" if risks or metrics["audit_data"] else "Aucun résultat d'audit n'est rattaché à ces spécifications.")
    if risks:
        peak = max(map(len, buckets.values()))
        colors = {label: color for label, color, _w in _SEVERITIES}
        for label, ids in buckets.items():
            _bar(sheet, label, len(ids), peak, left=90, color=colors.get(label, BAR), note=", ".join(ids[:8]) + (f", et {len(ids) - 8} autres" if len(ids) > 8 else ""))
    sheet.heading("Composants et contrats")
    versions = ", ".join(" ".join(x for x in (_cell(r, 0), _cell(r, 1)) if x not in ("", "-") and not x.lower().startswith("voir ")) for r in stack[:6])
    for label, rows, text in (
        ("Applications", metrics["applications"], ", ".join(_cell(r, 1, _cell(r, 0)) for r in metrics["applications"][:6])),
        ("Technologies", stack, versions), ("Interfaces", metrics["interfaces"], _kinds(metrics["interfaces"])),
        ("Modèles de données", stores, _kinds(stores)),
    ):
        sheet.text(0, label, dy=6)
        sheet.text(130, str(len(rows)), bold=True, ha="right", dy=6)
        lines = _wrap(text, WIDTH - 144)[:3]
        for k, line in enumerate(lines):
            sheet.text(144, line, SMALL, color=SLATE, dy=6 + 12 * k)
        sheet.y += max(17, 12 * len(lines) + 5)
    return sheet.save(output_path)


def generate_spec_visuals(
    docs_text: dict[str, str],
    traceability: dict[str, Any] | None,
    output_dir: Path,
    audit_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Écrit les quatre figures de synthèse et les schémas Mermaid : ``.png`` pour Word, ``.svg`` pour la page HTML."""
    figures_dir = Path(output_dir) / "figures"
    figures_dir.mkdir(parents=True, exist_ok=True)
    for old in (*figures_dir.glob("mermaid-doc0*.png"), *figures_dir.glob("mermaid-doc0*.svg")):
        old.unlink()

    metrics = parse_spec_metrics(docs_text, traceability=traceability, audit_data=audit_data)
    charts: dict[str, Path] = {}
    for key, render, stem in (
        ("coverage_dashboard", render_spec_coverage_dashboard, "spec-coverage-dashboard"),
        ("functional_map", render_functional_capability_map, "functional-map"),
        ("actor_surface_matrix", render_actor_surface_matrix, "actor-surface-matrix"),
        ("tech_landscape", render_tech_landscape, "tech-landscape"),
    ):
        png = render(metrics, figures_dir / f"{stem}.png")
        if png is not None:
            charts[key] = png
            render(metrics, figures_dir / f"{stem}.svg")

    mermaid_figures: list[dict[str, Any]] = []
    for doc_idx, fname in enumerate(
        ("01-project-overview.md", "02-functional-specifications.md", "03-technical-specifications.md"),
        start=1,
    ):
        for blk in extract_mermaid_blocks(docs_text.get(fname, "")):
            png = figures_dir / f"mermaid-doc0{doc_idx}-{blk['index']:02d}.png"
            figures = render_mermaid_figures(blk["source"], png, landscape=doc_idx == 3)
            if not figures:
                continue
            render_mermaid_figures(blk["source"], png.with_suffix(".svg"))
            mermaid_figures.append(
                {
                    "document": fname,
                    "index": blk["index"],
                    "section_title": blk["section_title"],
                    "diagram_type": blk["diagram_type"],
                    "path": figures[0].path,
                    "figures": figures,
                }
            )

    return {
        "figures_dir": figures_dir,
        "metrics": metrics,
        "charts": charts,
        "mermaid_figures": mermaid_figures,
    }
