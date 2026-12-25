"""Analyse d'un dossier multi-dépôts : tous les documents de chaque projet, les vues transverses et une page d'accueil.

Le dossier analysé n'est qu'un lieu de rangement. Chaque projet qu'il contient, à sa racine ou dans un sous-dossier, reçoit
le même dossier que s'il était analysé seul, dans ``projets/<chemin du projet>``. Un projet ou une vue en échec est signalé
et n'arrête pas les autres.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
import html
from pathlib import Path
from typing import Any
from urllib.parse import quote

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.project import PROJECTS_DIR
from myarchitec.common.redaction import html_secret_error, redact_text

INDEX_FILENAME = "index.html"
# Colonnes de la page d'accueil : titre, puis motifs des fichiers dans le dossier du projet et leur libellé.
DOCUMENTS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    ("Audit", (("audit-dashboard.html", "HTML"), ("audit-*.docx", "Word"))),
    ("DAA", (("daa/daa.html", "HTML"), ("daa/daa.docx", "Word"))),
    ("DAT", (("dat/dat.html", "HTML"), ("dat/dat.docx", "Word"))),
    ("DEX", (("dex/dex.html", "HTML"), ("dex/dex.docx", "Word"))),
    ("Synthèse", (("synthese.docx", "Word"),)),
)
Progress = Callable[[str], None]


def _reason(exc: Exception) -> str:
    message = exc.message if isinstance(exc, AuditError) else f"{type(exc).__name__}: {exc}"
    return redact_text(message).text[:300]


def _documents(folder: Path, before: dict[Path, int]) -> dict[str, dict[str, str]]:
    """Les documents écrits par cette analyse ; ceux d'une analyse précédente, restés après un échec, sont ignorés."""
    found: dict[str, dict[str, str]] = {}
    for title, patterns in DOCUMENTS:
        for pattern, label in patterns:
            fresh = [p for p in folder.glob(pattern) if before.get(p) != p.stat().st_mtime_ns]
            if fresh:
                found.setdefault(title, {})[label] = str(max(fresh, key=lambda p: p.stat().st_mtime_ns))
    return found


def analyze_projects(source: Path, repos: list[Path], out: Path, analyze: Callable[[Path, Path], dict[str, Any]],
                     progress: Progress | None = None) -> list[dict[str, Any]]:
    """Le dossier complet de chaque projet : ``{"name", "output_dir", "documents", "notes", "error"}``."""
    projects: list[dict[str, Any]] = []
    for n, repo in enumerate(repos, 1):
        name = repo.relative_to(source).as_posix() if repo != source else repo.name
        folder = out / PROJECTS_DIR / name
        if progress:
            progress(f"Projet {n}/{len(repos)} : {name}")
        before = {p: p.stat().st_mtime_ns for _, patterns in DOCUMENTS for pattern, _ in patterns for p in folder.glob(pattern)}
        entry: dict[str, Any] = {"name": name, "output_dir": str(folder), "documents": {}, "notes": [], "error": None}
        try:
            entry["notes"] = analyze(repo, folder).get("notes") or []
        except Exception as exc:  # noqa: BLE001 — un projet en échec ne doit pas priver les autres de leurs documents
            entry["error"] = _reason(exc)
        entry["documents"] = _documents(folder, before)
        projects.append(entry)
    return projects


def render_portfolio_index(source: Path, projects: list[dict[str, Any]], views: list[tuple[str, dict[str, str]]], out: Path,
                           applications: Sequence[dict[str, Any]] = ()) -> str:
    from myarchitec.repo_mcp.landscape_page import DARK_BUTTON, DARK_JS, HTML_STYLE
    from myarchitec.repo_mcp.system_landscape_render import FILTER_JS

    esc = html.escape

    def links(files: dict[str, str]) -> str:
        return " · ".join(f'<a href="{esc(quote(Path(path).resolve().relative_to(out.resolve()).as_posix()))}">{esc(label)}</a>'
                          for label, path in files.items())

    rows = "".join(
        f"<tr><td>{esc(p['name'])}</td>" + "".join(f"<td>{links(p['documents'].get(title, {})) or '–'}</td>" for title, _ in DOCUMENTS)
        + f"<td>{esc('échec : ' + p['error'] if p['error'] else 'terminé')}</td></tr>" for p in projects)
    failed = sum(1 for p in projects if p["error"])
    shared = "".join(f"<li>{esc(title)} : {links(files)}</li>" for title, files in views if files)
    measured = [(a, {s["axis"]: s for s in a["coherence"]}) for a in applications if any(s["compared"] or s["without_reference"] for s in a.get("coherence") or [])]

    def rate(s: dict[str, Any]) -> str:
        return f"{s['aligned']} sur {s['compared']}" if s["compared"] else "sans référence" if s["without_reference"] else "non lu"

    coherence = "".join(f"<tr><td>{links({a['name']: a['files']['html']})}</td><td>{rate(s['stack'])}</td><td>{rate(s['data'])}</td>"
                        f"<td>{sum(x['gaps'] for x in s.values())}</td><td>{sum(x['accepted'] for x in s.values())}</td></tr>" for a, s in measured)
    return "\n".join([
        '<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>Portefeuille — {esc(source.name)}</title><style>{HTML_STYLE}</style></head><body>",
        f"{DARK_BUTTON}<h1>Portefeuille — {esc(source.name)}</h1>",
        f'<div class="kpis"><div class="kpi"><b>{len(projects)}</b>projets</div>'
        f'<div class="kpi"><b>{len(projects) - failed}</b>terminés</div><div class="kpi"><b>{failed}</b>en échec</div></div>',
        "<h2>Documents transverses</h2>", f"<ul>{shared}</ul>" if shared else "<p>Aucune vue produite.</p>",
        "<h2>Cohérence des applications</h2><table><thead><tr><th>Application</th><th>Versions alignées</th><th>Composants seuls maîtres de leurs données</th>"
        f"<th>Écarts à examiner</th><th>Écarts acceptés</th></tr></thead><tbody>{coherence}</tbody></table>" if coherence else "",
        "<h2>Documents par projet</h2>",
        '<input class="filter" data-table="t-projets" aria-label="Filtrer les projets" placeholder="Filtrer…">' if len(projects) > 8 else "",
        '<table id="t-projets"><thead><tr><th>Projet</th>' + "".join(f"<th>{esc(title)}</th>" for title, _ in DOCUMENTS)
        + f"<th>État</th></tr></thead><tbody>{rows}</tbody></table>",
        f"<script>{DARK_JS}{FILTER_JS}</script></body></html>"])


def analyze_portfolio(source_path: str | Path, output_dir: str | Path, *, analyze: Callable[[Path, Path], dict[str, Any]],
                      progress: Progress | None = None) -> dict[str, Any]:
    """Produit les vues transverses, le dossier de chaque projet et ``index.html``.

    ``analyze(projet, dossier de sortie)`` produit le dossier d'un projet. La première erreur n'est levée que si rien
    n'a pu être produit.
    """
    from myarchitec.application_dossier import generate_application_dossiers
    from myarchitec.repo_mcp.kafka_landscape import SKIP_DIRS, discover_repositories, extract_kafka_landscape
    from myarchitec.repo_mcp.system_landscape import extract_system_landscape

    source, out = Path(source_path).expanduser().resolve(), Path(output_dir)
    repos = discover_repositories(source)
    notes: list[str] = []
    if repos != [source]:
        kept = {r.relative_to(source).parts[0] for r in repos}
        ignored = sorted(d.name for d in source.iterdir()
                         if d.is_dir() and not d.name.startswith(".") and d.name not in SKIP_DIRS | kept | {"audit-output"})
        if ignored:
            notes.append(f"Dossier(s) sans dépôt Git ni projet reconnu, non analysé(s) : {', '.join(ignored)}")
    errors: list[Exception] = []

    def view(title: str, build: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        if progress:
            progress(title)
        try:
            return build()
        except Exception as exc:  # noqa: BLE001 — les documents des projets restent utiles sans cette vue
            errors.append(exc)
            notes.append(f"{title} non produite : {_reason(exc)}")
            return {}

    kafka = view("Vue transverse Kafka", lambda: extract_kafka_landscape(
        [str(source)], output_dir=out / "kafka", formats=["json", "md", "html", "docx", "dot"], discover=True))
    system = view("Vue transverse système", lambda: extract_system_landscape(sources=[str(source)], output_dir=out / "system", discover=True))
    # Avant les projets : chacun y lit sa place dans l'ensemble.
    apps = view("Dossier d'application", lambda: generate_application_dossiers(source, out)).get("applications") or []
    projects = analyze_projects(source, repos, out, analyze, progress)
    failed = [p for p in projects if p["error"]]
    if errors and not kafka and not system and len(failed) == len(projects):
        raise errors[0]
    for p in projects:
        notes += [f"`{p['name']}` : {note}" for note in p["notes"]]
        if p["error"]:
            notes.append(f"`{p['name']}` : analyse incomplète. {p['error']}")

    kafka_files, system_files = kafka.get("artifacts") or {}, system.get("written_files") or {}
    labels = (("html", "HTML"), ("docx", "Word"))
    views = [(title, {label: files[key] for key, label in labels if files.get(key)})
             for title, files in (("Vue transverse Kafka", kafka_files), ("Vue transverse système", system_files))]
    views = [(f"Application {a['name']} ({len(a['repositories'])} dépôts)", {"HTML": a["files"]["html"], "Word": a["files"]["docx"]}) for a in apps] + views
    page = render_portfolio_index(source, projects, views, out, apps)
    if leak := html_secret_error(page, INDEX_FILENAME):
        raise AuditError(ErrorCode.SECRET_EXPOSURE_BLOCKED, leak)
    index = out / INDEX_FILENAME
    index.write_text(page, encoding="utf-8")
    return {"index": str(index), "projects": projects, "notes": notes, "kafka": kafka, "system": system, "applications": apps,
            "artifacts": {"kafka": kafka_files, "system": system_files}}
