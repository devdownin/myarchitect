"""Vue transverse système en HTML autonome et en Word : applications, liens, bases partagées et constats."""

from __future__ import annotations

from collections import Counter
import html
from pathlib import Path
import re
import tempfile
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.redaction import html_secret_error
from myarchitec.common.visual_theme import PRIMARY, page_svg

from .kafka_landscape import SEVERITY_ORDER
from .landscape_page import DARK_BUTTON, DARK_JS, HTML_STYLE

TITLE = "Vue transverse système — applications, flux et bases partagées"
NOTE = ("Lecture statique du code et de la configuration : un lien absent ici n'est pas une preuve d'absence. Une application "
        "correspond à un dépôt ; le détail des services et des groupes de consommateurs est dans la vue transverse Kafka.")
LEGEND = ("En bleu les applications, en ambre les messages (topics Kafka, files RabbitMQ, types d'un bus .NET), en vert les bases partagées, en gris les appels "
          "HTTP ou gRPC et les dépendances déclarées. Une flèche va de l'émetteur ou de l'appelant vers le destinataire.")
KIND_FR = {"kafka": "Kafka", "rabbitmq": "RabbitMQ", "message": "Message (bus .NET)", "http": "HTTP/REST", "grpc": "gRPC", "shared_db": "Base partagée", "backstage_depends_on": "Dépendance déclarée"}
FILTER_JS = """document.querySelectorAll('input.filter').forEach(function(i){i.addEventListener('input',function(){
var q=i.value.toLowerCase();document.querySelectorAll('#'+i.dataset.table+' tbody tr').forEach(function(r){
r.style.display=r.textContent.toLowerCase().indexOf(q)>=0?'':'none';});});});"""

_MESSAGES = {"kafka": "topic Kafka", "rabbitmq": "file RabbitMQ", "message": "message d'un bus .NET"}

Section = tuple[str, list[str], list[list[str]], str]


def edge_detail(edge: dict[str, Any]) -> str:
    """Ce que porte le lien, sans répéter sa nature : nom du topic, de la file ou du service, hôte appelé."""
    said = str(edge["detail"])
    if edge["kind"] == "http":
        return f"{'vérification des jetons, ' if said.startswith('jetons') else ''}hôte {said.partition(' → ')[2] or said}"
    return re.sub(r"^(?:topic|queue|service|type):", "", said)


def system_sections(landscape: dict[str, Any]) -> list[Section]:
    """``(titre, en-têtes, lignes, texte si vide)`` : les mêmes tableaux dans les deux formats."""
    edges, apps = landscape["edges"], landscape["applications"]
    count = Counter(x for e in edges for x in {e["source"], e["target"]})
    tables = [[d["datastore"], f"{t['schema']}.{t['table']}" if t["schema"] else t["table"], a["name"], ", ".join(a["entities"]) or "–",
               "oui" if a["creates"] else "non", a["evidence"]]
              for d in landscape["shared_datastores"] for t in d["tables"] for a in t["applications"]]
    findings = sorted(landscape["findings"], key=lambda f: (SEVERITY_ORDER.get(f["severity"], 9), f["code"], f["subject"]))
    sections: list[Section] = [
        ("Liens entre applications", ["Source", "Cible", "Nature", "Détail", "Preuve chez la source"],
         [[e["source"], e["target"].removeprefix("db:"), KIND_FR.get(e["kind"], e["kind"]), edge_detail(e), ", ".join(e.get("evidence") or []) or "–"]
          for e in sorted(edges, key=lambda e: (e["kind"], e["source"], e["target"], e["detail"]))],
         "Aucun lien lu entre les applications analysées."),
        ("Points d'attention", ["Gravité", "Code", "Sujet", "Constat"],
         [[f["severity"], f["code"], f["subject"], f["message"]] for f in findings], "Aucun constat."),
        ("Tables partagées", ["Base", "Table", "Application", "Entités", "Crée la table", "Preuve"], tables, "Aucune table commune lue."),
        ("Applications", *_without_empty(["Application", "Dépôt", "Système", "Responsable", "Moteurs", "Bases nommées", "Liens"],
         [[a["name"], a["repository"] if a["repository"] != a["name"] else "–", a["system"] or "–", a["owner"] or "–", ", ".join(a["engines"]) or "–", ", ".join(a["datastores"]) or "–",
           str(count[a["name"]] or "aucun lu")] for a in sorted(apps, key=lambda a: a["name"])]), "Aucune application lue."),
    ]
    concepts = (landscape.get("domain_ontology") or {}).get("canonical_concepts") or []
    if concepts:
        sections.append(
            (
                "Ontologie métier & concepts partagés",
                ["Concept", "Applications", "Langages", "Score", "Canaux / Champs communs", "Statut"],
                [
                    [
                        f"{c['canonical_name']} ({c['concept_id']})",
                        ", ".join(c.get("applications") or []),
                        ", ".join(c.get("languages") or []),
                        str(c.get("score") or ""),
                        ", ".join((c.get("shared_channels") or []) + (c.get("shared_fields") or [])[:5]) or "–",
                        str(c.get("qualification") or "INFERRED"),
                    ]
                    for c in concepts
                ],
                "Aucun concept partagé inféré.",
            )
        )
    return sections


def _without_empty(head: list[str], rows: list[list[str]]) -> tuple[list[str], list[list[str]]]:
    """Retire les colonnes où aucune ligne ne dit rien : sans catalog-info.yaml, ni système ni responsable."""
    kept = [i for i in range(len(head)) if i == 0 or not rows or any(r[i] != "–" for r in rows)]
    return [head[i] for i in kept], [[r[i] for i in kept] for r in rows]


def _kpis(landscape: dict[str, Any]) -> list[tuple[str, str]]:
    s, kinds = landscape["summary"], landscape["summary"]["edges_by_kind"]
    return [(str(s["applications_count"]), "applications"), (str(s["edges_count"]), "liens"),
            (str(sum(kinds.get(k, 0) for k in ("http", "grpc"))), "appels"), (str(sum(kinds.get(k, 0) for k in _MESSAGES)), "liens par message"), (str(s["shared_datastores_count"]), "bases partagées"),
            (str(s["findings_count"]), "constats")]


def _figures(landscape: dict[str, Any], folder: Path, suffix: str) -> list[Any]:
    """Émetteur → topic, appel ou base → destinataire. Une application sans lien n'est pas dessinée : elle est dans le tableau."""
    from myarchitec.daa.figures import DiagramEdge, DiagramNode, render_split

    # Un appel se range avec ceux de la même source ou de la même cible, selon ce qui réunit le plus de flèches.
    calls = {(e["kind"], e["source"], e["target"]) for e in landscape["edges"] if e["kind"] not in _MESSAGES and e["kind"] != "shared_db"}
    out, into = Counter((k, s) for k, s, _t in calls), Counter((k, t) for k, _s, t in calls)
    nodes: dict[str, DiagramNode] = {}
    links: dict[DiagramEdge, None] = {}
    for e in sorted(landscape["edges"], key=lambda e: (e["kind"] not in _MESSAGES, e["kind"], e["detail"], e["target"])):
        src, dst, kind = e["source"], e["target"], e["kind"]
        left = f"s:{src}"
        nodes[left] = DiagramNode(left, src)
        if kind == "shared_db":
            mid = f"m:{dst}"
            nodes[mid] = DiagramNode(mid, dst.removeprefix("db:"), "base partagée", "database")
        else:
            mid = f"m:{kind}:{edge_detail(e)}" if kind in _MESSAGES else f"m:{kind}:{f'de {src}' if out[kind, src] >= into[kind, dst] else f'vers {dst}'}"
            nodes[mid] = DiagramNode(mid, edge_detail(e), _MESSAGES[kind], "topic") if kind in _MESSAGES else \
                DiagramNode(mid, KIND_FR.get(kind, kind), "catalog-info.yaml" if kind == "backstage_depends_on" else "", "link")
            right = f"t:{dst}"
            nodes[right] = DiagramNode(right, dst)
            links[DiagramEdge(mid, right, group=mid)] = None
        links[DiagramEdge(left, mid, group=mid)] = None
    # Les liens d'un même intermédiaire se suivent : une découpe ne les sépare que s'ils ne tiennent pas ensemble.
    order = {m: k for k, m in enumerate(dict.fromkeys(x.group for x in links))}
    return render_split(list(nodes.values()), sorted(links, key=lambda x: order[x.group]), folder, "system-landscape", suffix=suffix) if links else []


def render_system_html(landscape: dict[str, Any]) -> str:
    """Page autonome, sans ressource externe ; le graphe est un SVG dont le texte se sélectionne."""
    esc = html.escape
    with tempfile.TemporaryDirectory() as tmp:
        figures = [f.path.read_text(encoding="utf-8") for f in _figures(landscape, Path(tmp), ".svg")]
    parts = ['<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
             f"<title>Vue transverse système</title><style>{HTML_STYLE}</style></head><body>",
             f'{DARK_BUTTON}<h1>{esc(TITLE)}</h1><div class="note">{esc(NOTE)}</div><div class="kpis">',
             *(f'<div class="kpi"><b>{esc(v)}</b>{esc(label)}</div>' for v, label in _kpis(landscape)), "</div>"]
    if figures:
        parts += ["<h2>Graphe des liens</h2>", f"<p>{esc(LEGEND)}</p>", *(f'<div class="figure">{page_svg(svg, "Liens entre applications")}</div>' for svg in figures)]
    for n, (title, head, rows, empty) in enumerate(system_sections(landscape)):
        parts.append(f"<h2>{esc(title)}</h2>")
        if not rows:
            parts.append(f"<p>{esc(empty)}</p>")
            continue
        if len(rows) > 8:
            parts.append(f'<input class="filter" data-table="t-{n}" aria-label="Filtrer {esc(title)}" placeholder="Filtrer…">')
        parts.append(f'<table id="t-{n}"><thead><tr>' + "".join(f"<th>{esc(h)}</th>" for h in head) + "</tr></thead><tbody>")
        for r in rows:
            parts.append("<tr>" + "".join(f'<td class="sev-{esc(c)}">{esc(c)}</td>' if head[i] == "Gravité" else f"<td>{esc(c)}</td>"
                                          for i, c in enumerate(r)) + "</tr>")
        parts.append("</tbody></table>")
    parts.append(f"<script>{DARK_JS}{FILTER_JS}</script></body></html>")
    return "\n".join(parts)


def render_system_docx(landscape: dict[str, Any], path: Path) -> Path:
    from docx import Document
    from docx.shared import Cm

    from myarchitec.report_mcp.docx_theme import (
        add_callout_box, add_figures, add_kpi_cards, add_styled_table, ensure_a4_section, safe_save_docx, verify_docx_no_secrets,
    )

    doc = Document()
    ensure_a4_section(doc.sections[0], landscape=True)
    doc.sections[0].left_margin = doc.sections[0].right_margin = Cm(1.8)
    doc.add_heading(TITLE, level=0)
    add_callout_box(doc, "Lecture statique", NOTE)
    add_kpi_cards(doc, [(v, label.capitalize(), PRIMARY.lstrip("#")) for v, label in _kpis(landscape)])
    if figures := _figures(landscape, path.parent / "figures", ".png"):
        doc.add_heading("Graphe des liens", level=1)
        add_figures(doc, figures, "Liens entre applications", LEGEND)
    for title, head, rows, empty in system_sections(landscape):
        doc.add_heading(title, level=1)
        if rows:
            add_styled_table(doc, head, rows, landscape=True, rich_inline=False)
        else:
            doc.add_paragraph(empty)
    target, _warning = safe_save_docx(doc, path)
    verify_docx_no_secrets(target, label="de la vue système")
    return target


def write_system_documents(landscape: dict[str, Any], out: Path, formats: set[str]) -> dict[str, str]:
    """Écrit ``system-landscape.html`` et ``system-landscape.docx`` selon ``formats``."""
    written: dict[str, str] = {}
    if "html" in formats:
        text = render_system_html(landscape)
        if leak := html_secret_error(text, "system-landscape.html"):
            raise AuditError(ErrorCode.SECRET_EXPOSURE_BLOCKED, leak)
        path = out / "system-landscape.html"
        path.write_text(text, encoding="utf-8")
        written["html"] = str(path)
    if "docx" in formats:
        written["docx"] = str(render_system_docx(landscape, out / "system-landscape.docx"))
    return written
