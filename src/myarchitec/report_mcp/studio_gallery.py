"""Découverte multi-projets des livrables d'audit/spécifications et rendu HTML de galerie."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
import html
import json
from pathlib import Path
from typing import Any, Literal

from myarchitec.common.domain_filter import (
    DOMAIN_SYNONYMS_FILENAME,
    load_domain_synonyms,
    normalize_concept_stem,
    save_domain_synonym,
)
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.governance import CAT_UNDETERMINED, compute_cat_verdict, format_score, is_open_finding
from myarchitec.common.project import PLACES_FILENAME, PROJECTS_DIR
from myarchitec.common.redaction import contains_unredacted_secret
from myarchitec.common.visual_theme import app_icon_uri, font_face_css
from myarchitec.common.labels import MATURITY_LEVEL_FR, MaturityLevel
from myarchitec.report_mcp.project_views import project_profile, source_segments

# Un portefeuille garde l'arborescence des dépôts, jusqu'à quatre dossiers, sous `projets/` ; leurs livrables sont un cran plus bas.
_PORTFOLIO_DEPTH = 5


def _too_deep(folders: Sequence[str], max_depth: int = 3) -> bool:
    """Vrai pour une copie enfouie (sauvegarde), faux pour un projet rangé dans un portefeuille."""
    if PROJECTS_DIR in folders:
        return len(folders) - folders.index(PROJECTS_DIR) - 1 > _PORTFOLIO_DEPTH
    return len(folders) > max_depth


def _application_of(root: Path, rel_dir: str, cache: dict[Path, dict[str, Any]]) -> str | None:
    """L'application à laquelle l'analyse du portefeuille a rattaché ce projet."""
    base, found, name = f"/{rel_dir}".partition(f"/{PROJECTS_DIR}/")
    if not found:
        return None
    path = root / base.strip("/") / PLACES_FILENAME
    if path not in cache:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        cache[path] = raw if isinstance(raw, dict) else {}
    place = cache[path].get(name)
    return str(place["application"]) if isinstance(place, dict) and place.get("application") else None


def _rel_posix(path: Path, root: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None


def _newest_matching(folder: Path, pattern: str, root: Path) -> str | None:
    if not folder.is_dir():
        return None
    matches = sorted(folder.glob(pattern), key=lambda p: p.name.lower(), reverse=True)
    for item in matches:
        rel = _rel_posix(item, root)
        if rel:
            return rel
    return None


def _score_display(summary: dict[str, Any]) -> str:
    try:
        value, label = format_score(summary)
    except (TypeError, ValueError):
        return ""
    if value == "N/S":
        return label
    return f"{value} ({label.removeprefix('Maturité : ')})"


def _count_open_review_items(data: dict[str, Any]) -> int:
    """Compte les exigences/indices AUTO encore en attente d'instruction humaine."""
    count = 0
    for c in data.get("compliance_matrix") or []:
        if not isinstance(c, dict):
            continue
        review_status = str(((c.get("human_review") or {}).get("status")) or "pending")
        is_nv = str(c.get("status") or "") == "not_verifiable"
        is_auto = str(c.get("origin") or "") == "deterministic"
        if (is_nv or is_auto) and review_status == "pending":
            count += 1
    for f in data.get("findings") or []:
        if not isinstance(f, dict):
            continue
        review_status = str(((f.get("human_review") or {}).get("status")) or "pending")
        if str(f.get("origin") or "") == "deterministic" and review_status == "pending":
            count += 1
    return count


def _compute_cat_status(matrix: Sequence[dict[str, Any]]) -> tuple[str, int, int]:
    cat = compute_cat_verdict(e for e in matrix if isinstance(e, dict))
    return cat.verdict, len(cat.entries), len(cat.non_compliant)


def _iter_results_files(root: Path, max_depth: int = 3) -> list[Path]:
    if not root.is_dir():
        return []
    found: list[Path] = []
    root_resolved = root.resolve()
    for path in root.rglob("audit-results.json"):
        try:
            rel_parts = path.resolve().relative_to(root_resolved).parts
        except ValueError:
            continue
        # Ignorer work/ ou backup profonds (> max_depth sous-dossiers)
        if _too_deep(rel_parts[:-1], max_depth) or "work" in rel_parts:
            continue
        found.append(path)
    return sorted(found, key=lambda p: p.as_posix().lower())


def scan_reports_gallery(reports_root: str | Path) -> list[dict[str, Any]]:
    """Scanne un répertoire de livrables et retourne la fiche synthétique de chaque projet."""
    root = Path(reports_root).resolve()
    if not root.is_dir():
        return []

    projects: list[dict[str, Any]] = []
    covered_dirs: set[Path] = set()

    for res_file in _iter_results_files(root):
        proj_dir = res_file.parent.resolve()
        covered_dirs.add(proj_dir)
        try:
            data = json.loads(res_file.read_text(encoding="utf-8"))
        except Exception:
            continue

        meta = data.get("metadata") or {}
        summary = data.get("summary") or {}
        mat = summary.get("overall_maturity") or {}
        fbs = summary.get("findings_by_severity") or {}
        matrix = data.get("compliance_matrix") or []
        cat_verdict, cat_total, cat_nc = _compute_cat_status(matrix)

        raw_level = str(mat.get("level") or "initial")
        try:
            level_fr = MATURITY_LEVEL_FR[MaturityLevel(raw_level)]
        except ValueError:
            level_fr = raw_level

        rel_dir = "." if proj_dir == root else proj_dir.relative_to(root).as_posix()
        specs_dir = proj_dir / "specs"
        if specs_dir.is_dir():
            covered_dirs.add(specs_dir.resolve())

        dat_dir = proj_dir / "dat"
        dat_json_path = proj_dir / "dat-knowledge.json"
        if not dat_json_path.is_file() and (dat_dir / "dat-knowledge.json").is_file():
            dat_json_path = dat_dir / "dat-knowledge.json"
            covered_dirs.add(dat_dir.resolve())
        dat_html_path = dat_json_path.parent / "dat.html" if dat_json_path.is_file() else (proj_dir / "dat.html")
        dat_comp: str | None = None
        dat_divs = 0
        if dat_json_path.is_file():
            try:
                dat_data = json.loads(dat_json_path.read_text(encoding="utf-8"))
                dat_comp = (dat_data.get("completeness") or {}).get("status")
                dat_divs = len(dat_data.get("divergences") or [])
            except Exception:
                pass
        kafka_html_rel = _rel_posix(proj_dir / "kafka-flow.html", root)
        kafka_md_rel = _rel_posix(proj_dir / "kafka-flow.md", root) or _newest_matching(proj_dir, "kafka-*.md", root)
        kafka_present = bool(
            (proj_dir / "kafka-flow.json").is_file()
            or (proj_dir / "work" / "kafka-flow.json").is_file()
            or (proj_dir / "evidence" / "kafka-flow.json").is_file()
            or kafka_html_rel
            or kafka_md_rel
        )
        argos_present = bool(list(proj_dir.glob("supervision-manifest*.json")))
        rem_plan = data.get("remediation_plan") or []
        actions_p0 = sum(
            1
            for a in rem_plan
            if isinstance(a, dict) and str(a.get("priority") or "").upper() == "P0"
        )

        projects.append(
            {
                "kind": "audit",
                "project": str(meta.get("project") or proj_dir.name),
                "slug": str(meta.get("project_slug") or proj_dir.name),
                "audit_id": str(data.get("audit_id") or ""),
                "audit_date": str(meta.get("audit_date") or ""),
                "referential": str(meta.get("referential") or ""),
                "referential_version": str(meta.get("referential_version") or ""),
                "rel_dir": rel_dir,
                "results_rel_path": _rel_posix(res_file, root),
                "maturity_score": float(mat.get("score_0_100") or 0.0),
                "maturity_level": raw_level,
                "maturity_level_fr": level_fr,
                "score_display": _score_display(summary),
                "not_verifiable_rate": float(summary.get("not_verifiable_rate") or 0.0),
                "findings_critical": int(fbs.get("critical") or 0),
                "findings_high": int(fbs.get("high") or 0),
                "findings_total": len(data.get("findings") or []),
                "actions_total": len(rem_plan),
                "actions_p0": actions_p0,
                "cat_verdict": cat_verdict,
                "cat_blocking_count": cat_total,
                "cat_nc_count": cat_nc,
                "review_open_count": _count_open_review_items(data),
                "html_rel": _rel_posix(proj_dir / "audit-dashboard.html", root),
                "specs_html_rel": _rel_posix(specs_dir / "specs-dashboard.html", root),
                "docx_rel": _newest_matching(proj_dir, "audit-architecture-*.docx", root),
                "exec_docx_rel": _newest_matching(proj_dir, "audit-executive-*.docx", root),
                "specs_docx_rel": _newest_matching(specs_dir, "specifications-*.docx", root),
                "md_rel": _rel_posix(proj_dir / "architecture-overview.md", root),
                "index_rel": _rel_posix(proj_dir / "dossier-index.md", root),
                "synthesis_html_rel": _rel_posix(proj_dir / "synthese.html", root),
                "synthesis_docx_rel": _rel_posix(proj_dir / "synthese.docx", root),
                "news_docx_rel": _rel_posix(proj_dir / "quoi-de-neuf.docx", root),
                "questions_docx_rel": _rel_posix(proj_dir / "questions.docx", root),
                "daa_html_rel": _rel_posix(proj_dir / "daa" / "daa.html", root),
                "daa_docx_rel": _rel_posix(proj_dir / "daa" / "daa.docx", root),
                "dex_html_rel": _rel_posix(proj_dir / "dex" / "dex.html", root),
                "dex_docx_rel": _rel_posix(proj_dir / "dex" / "dex.docx", root),
                "dat_html_rel": _rel_posix(dat_html_path, root),
                "dat_docx_rel": _rel_posix(dat_html_path.with_name("dat.docx"), root),
                "dat_json_rel": _rel_posix(dat_json_path, root),
                "dat_completeness": dat_comp,
                "dat_divergences_count": dat_divs,
                "kafka_present": kafka_present,
                "kafka_html_rel": kafka_html_rel,
                "kafka_md_rel": kafka_md_rel,
                "argos_present": argos_present,
                **project_profile(data, rel_dir, str(meta.get("project") or proj_dir.name)),
            }
        )

    # Spécifications autonomes sans audit associé
    for spec_html in root.rglob("specs-dashboard.html"):
        spec_dir = spec_html.parent.resolve()
        if spec_dir in covered_dirs or spec_dir.parent.resolve() in covered_dirs:
            continue
        try:
            rel_parts = spec_dir.relative_to(root).parts
        except ValueError:
            continue
        if _too_deep(rel_parts):
            continue
        rel_dir = "." if spec_dir == root else spec_dir.relative_to(root).as_posix()
        projects.append(
            {
                "kind": "specs",
                "project": spec_dir.parent.name if spec_dir.name == "specs" else spec_dir.name,
                "slug": spec_dir.parent.name if spec_dir.name == "specs" else spec_dir.name,
                "audit_id": "",
                "audit_date": "",
                "referential": "Spécifications",
                "referential_version": "",
                "rel_dir": rel_dir,
                "results_rel_path": None,
                "maturity_score": None,
                "maturity_level": "",
                "maturity_level_fr": "Spécifications seules",
                "not_verifiable_rate": 0.0,
                "findings_critical": 0,
                "findings_high": 0,
                "findings_total": 0,
                "actions_total": 0,
                "actions_p0": 0,
                "cat_verdict": None,
                "cat_blocking_count": 0,
                "cat_nc_count": 0,
                "review_open_count": 0,
                "html_rel": _rel_posix(spec_html, root),
                "specs_html_rel": _rel_posix(spec_html, root),
                "docx_rel": None,
                "exec_docx_rel": None,
                "specs_docx_rel": _newest_matching(spec_dir, "specifications-*.docx", root),
                "md_rel": None,
                "index_rel": None,
                "dat_html_rel": None,
                "dat_docx_rel": None,
                "dat_json_rel": None,
                "dat_completeness": None,
                "dat_divergences_count": 0,
                "kafka_present": False,
                "kafka_html_rel": None,
                "kafka_md_rel": None,
                "argos_present": False,
            }
        )

    # Dossiers DAT arc42 autonomes sans audit associé
    for dat_json in root.rglob("dat-knowledge.json"):
        d_dir = dat_json.parent.resolve()
        if d_dir in covered_dirs or d_dir.parent.resolve() in covered_dirs:
            continue
        try:
            rel_parts = d_dir.relative_to(root).parts
        except ValueError:
            continue
        if _too_deep(rel_parts):
            continue
        try:
            d_data = json.loads(dat_json.read_text(encoding="utf-8"))
        except Exception:
            continue
        rel_dir = "." if d_dir == root else d_dir.relative_to(root).as_posix()
        comp_st = (d_data.get("completeness") or {}).get("status") or "PARTIAL"
        gen_at = str((d_data.get("generation_metadata") or {}).get("generated_at") or "")[:10]
        projects.append(
            {
                "kind": "dat",
                "project": str(d_data.get("component_name") or d_data.get("component_id") or d_dir.name),
                "slug": str(d_data.get("component_id") or d_dir.name),
                "audit_id": str(d_data.get("snapshot_hash") or "")[:14],
                "audit_date": gen_at,
                "referential": "DAT arc42",
                "referential_version": str(d_data.get("template_version") or "1.0.0"),
                "rel_dir": rel_dir,
                "results_rel_path": None,
                "maturity_score": None,
                "maturity_level": "",
                "maturity_level_fr": f"DAT {comp_st}",
                "score_display": f"DAT arc42 · {comp_st}",
                "not_verifiable_rate": 0.0,
                "findings_critical": 0,
                "findings_high": 0,
                "findings_total": 0,
                "actions_total": 0,
                "actions_p0": 0,
                "cat_verdict": None,
                "cat_blocking_count": 0,
                "cat_nc_count": 0,
                "review_open_count": len(d_data.get("adrs_proposed") or [])
                + sum(1 for dv in (d_data.get("divergences") or []) if dv.get("requires_human_validation")),
                "html_rel": _rel_posix(d_dir / "dat.html", root),
                "specs_html_rel": None,
                "docx_rel": None,
                "exec_docx_rel": None,
                "specs_docx_rel": None,
                "md_rel": _rel_posix(d_dir / "dat.md", root),
                "index_rel": None,
                "dat_html_rel": _rel_posix(d_dir / "dat.html", root),
                "dat_docx_rel": _rel_posix(d_dir / "dat.docx", root),
                "dat_json_rel": _rel_posix(dat_json, root),
                "dat_completeness": comp_st,
                "dat_divergences_count": len(d_data.get("divergences") or []),
                "kafka_present": False,
                "kafka_html_rel": None,
                "kafka_md_rel": None,
                "argos_present": False,
            }
        )

    places: dict[Path, dict[str, Any]] = {}
    for p in projects:
        p["application"] = _application_of(root, p["rel_dir"], places)
        # Sans audit, l'emplacement des livrables tient lieu d'emplacement du code.
        p.setdefault("source_segments", source_segments("", p["rel_dir"], p["project"]))
    projects.sort(key=lambda p: (p["audit_date"] or "", p["project"].lower()), reverse=True)
    return projects


def _cat_badge(verdict: str | None) -> str:
    if not verdict:
        return '<span class="pill pill-muted">Specs uniquement</span>'
    if verdict == "NO-GO CAT":
        return '<span class="pill pill-bad">NO-GO CAT</span>'
    if verdict == "GO SOUS RÉSERVE CAT":
        return '<span class="pill pill-warn">GO SOUS RÉSERVE CAT</span>'
    if verdict == CAT_UNDETERMINED:
        return f'<span class="pill pill-nv">{CAT_UNDETERMINED}</span>'
    return '<span class="pill pill-ok">GO CAT</span>'


def render_reports_gallery_html(
    reports_root: str | Path,
    *,
    url_prefix: str = "/reports",
    extra_raw_links: Sequence[str] = (),
    studio_link: bool = False,
) -> str:
    """Rend une page HTML 100 % offline listant les projets et livrables disponibles."""
    root = Path(reports_root).resolve()
    projects = scan_reports_gallery(root)
    prefix = url_prefix.rstrip("/")

    cards_html: list[str] = []
    for p in projects:
        links: list[str] = []
        for key, label, primary in (
            ("synthesis_html_rel", "Synthèse d'une page", True),
            ("html_rel", "Ouvrir portail HTML", True),
            ("docx_rel", "Rapport Word (.docx)", False),
            ("exec_docx_rel", "Synthèse CODIR (.docx)", False),
            ("daa_html_rel", "Architecture applicative", False),
            ("daa_docx_rel", "Architecture applicative Word (.docx)", False),
            ("dex_html_rel", "Dossier d'exploitation", False),
            ("dex_docx_rel", "Dossier d'exploitation Word (.docx)", False),
            ("specs_html_rel", "Portail Specs", False),
            ("specs_docx_rel", "Specs Word (.docx)", False),
            ("md_rel", "Synthèse MD", False),
        ):
            rel = p.get(key)
            if rel and not (key == "specs_html_rel" and rel == p.get("html_rel")):
                cls = "btn btn-primary" if primary else "btn"
                links.append(
                    f'<a class="{cls}" href="{html.escape(prefix + "/" + rel)}">{html.escape(label)}</a>'
                )

        if p["kind"] == "audit":
            score_txt = p.get("score_display") or f"{p['maturity_score']:.1f}/100 ({p['maturity_level_fr']})"
            meta_txt = (
                f"ID : {p['audit_id'] or '-'} · Date : {p['audit_date'] or '-'} · "
                f"Critiques : {p['findings_critical']} · Élevés : {p['findings_high']}"
            )
        else:
            score_txt = "Dossier Spécifications"
            meta_txt = f"Dossier : {p['rel_dir']}"

        cards_html.append(
            '<article class="card">'
            f'<div class="card-head"><h3>{html.escape(p["project"])}</h3>{_cat_badge(p.get("cat_verdict"))}</div>'
            f'<div class="score">{html.escape(score_txt)}</div>'
            f'<div class="meta">{html.escape(meta_txt)}</div>'
            f'<div class="actions">{"".join(links) or "<span class=muted>Aucun fichier généré</span>"}</div>'
            "</article>"
        )

    raw_items = sorted(
        {
            *(rel for rel in extra_raw_links if rel),
            *(
                p[k]
                for p in projects
                for k in ("html_rel", "docx_rel", "exec_docx_rel", "daa_html_rel", "daa_docx_rel", "dex_html_rel", "dex_docx_rel", "specs_html_rel", "specs_docx_rel", "md_rel", "results_rel_path")
                if p.get(k)
            ),
        }
    )
    raw_list_html = (
        "<ul>"
        + "".join(
            f'<li><a href="{html.escape(prefix + "/" + rel)}">{html.escape(rel)}</a></li>'
            for rel in raw_items
        )
        + "</ul>"
        if raw_items
        else "<p>Aucun livrable détecté dans ce dossier.</p>"
    )

    studio_btn = (
        '<a class="btn btn-studio" href="/">Ouvrir Argos Architect Studio</a>'
        if studio_link
        else ""
    )

    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Argos Architect — Galerie des livrables</title>
<link rel="icon" type="image/svg+xml" href="{app_icon_uri()}" />
<style>
  {font_face_css()}
  body {{ margin: 0; font-family: Inter, "Segoe UI", system-ui, sans-serif; background: #F8FAFC; color: #1E293B; }}
  header {{ background: linear-gradient(135deg, #1B365D, #2B4C7E); color: #fff; padding: 20px 28px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; }}
  header .app-icon {{ flex: none; }}
  header .app-icon + div {{ flex: 1; min-width: 240px; }}
  header h1 {{ margin: 0; font-size: 1.4rem; }}
  main {{ max-width: 1220px; margin: 24px auto; padding: 0 20px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(330px, 1fr)); gap: 16px; margin-bottom: 24px; }}
  .card {{ background: #fff; border: 1px solid #E2E8F0; border-left: 4px solid #1B365D; border-radius: 10px; padding: 16px; display: flex; flex-direction: column; gap: 8px; }}
  .card-head {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; }}
  .card-head h3 {{ margin: 0; font-size: 1.05rem; color: #1B365D; }}
  .score {{ font-weight: 700; color: #0F172A; font-size: 0.96rem; }}
  .meta {{ font-size: 0.82rem; color: #64748B; }}
  .actions {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }}
  .btn {{ display: inline-block; padding: 5px 10px; border-radius: 6px; border: 1px solid #CBD5E1; color: #1B365D; background: #fff; text-decoration: none; font-size: 0.8rem; font-weight: 600; }}
  .btn-primary {{ background: #1B365D; color: #fff; border-color: #1B365D; }}
  .btn-studio {{ background: #fff; color: #1B365D; border: none; }}
  .pill {{ display: inline-block; padding: 2px 8px; border-radius: 12px; font-size: 0.74rem; font-weight: 700; white-space: nowrap; }}
  .pill-ok {{ background: #DCFCE7; color: #166534; }}
  .pill-warn {{ background: #FEF3C7; color: #92400E; }}
  .pill-bad {{ background: #FEE2E2; color: #991B1B; }}
  .pill-muted {{ background: #F1F5F9; color: #475569; }}
  .pill-nv {{ background: #E2E8F0; color: #334155; border: 1px solid #94A3B8; }}
  details {{ background: #fff; border: 1px solid #E2E8F0; border-radius: 8px; padding: 12px 16px; }}
  summary {{ cursor: pointer; font-weight: 600; color: #1B365D; }}
</style>
</head>
<body>
<header>
  <img class="app-icon" src="{app_icon_uri()}" alt="" width="44" height="44" />
  <div>
    <h1>Livrables d'audit Argos Architect</h1>
    <div style="font-size:0.85rem;opacity:0.9;">Répertoire : {html.escape(str(root))} · {len(projects)} projet(s)</div>
  </div>
  {studio_btn}
</header>
<main>
  <div class="grid">
    {''.join(cards_html) if cards_html else '<p>Aucun audit ou dossier de spécifications trouvé dans ce répertoire.</p>'}
  </div>
  <details open>
    <summary>Fichiers bruts disponibles ({len(raw_items)})</summary>
    {raw_list_html}
  </details>
</main>
</body>
</html>"""


def _count_stale_nodes_in_dir(proj_dir: Path) -> int:
    graph_file = proj_dir / "myarchitec-graph.json"
    if not graph_file.is_file():
        return 0
    try:
        raw = json.loads(graph_file.read_text(encoding="utf-8"))
        return int((raw.get("stats") or {}).get("nodes_by_qualification", {}).get("STALE") or 0)
    except Exception:
        return 0


def _split_homonyms(by_slug: dict[str, list[dict[str, Any]]]) -> list[tuple[str, list[dict[str, Any]]]]:
    """Dans un portefeuille, `a/api` et `b/api` sont deux projets : leurs scores ne forment pas une tendance."""
    out: list[tuple[str, list[dict[str, Any]]]] = []
    for slug, points in sorted(by_slug.items()):
        named: dict[str, list[dict[str, Any]]] = {}
        for p in points:
            named.setdefault(f"/{p['rel_dir']}".partition(f"/{PROJECTS_DIR}/")[2], []).append(p)
        if len(named.keys() - {""}) < 2:
            out.append((slug, points))
            continue
        for name, mine in sorted(named.items()):
            out.append((slug, [{**p, "project": f"{p['project']} ({name})"} for p in mine] if name else mine))
    return out


def build_project_history(
    reports_root: str | Path,
    *,
    project_slug: str | None = None,
) -> dict[str, Any]:
    """Agrège N instantanés `audit-results.json` par projet pour suivre les tendances dans le temps."""
    root = Path(reports_root).expanduser().resolve()
    by_slug: dict[str, list[dict[str, Any]]] = {}

    for res_file in _iter_results_files(root):
        try:
            data = json.loads(res_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        meta = data.get("metadata") or {}
        slug = str(meta.get("project_slug") or res_file.parent.name).strip()
        if project_slug and slug != project_slug:
            continue
        summary = data.get("summary") or {}
        mat = summary.get("overall_maturity") or {}
        open_p0_p1 = sum(
            1
            for f in (data.get("findings") or [])
            if isinstance(f, dict)
            and f.get("severity") in ("critical", "high")
            and is_open_finding(f)
        )
        proj_dir = res_file.parent.resolve()
        rel_dir = "." if proj_dir == root else proj_dir.relative_to(root).as_posix()
        by_slug.setdefault(slug, []).append(
            {
                "project": str(meta.get("project") or slug),
                "slug": slug,
                "audit_id": str(data.get("audit_id") or ""),
                "audit_date": str(meta.get("audit_date") or ""),
                "commit": str(meta.get("commit") or ""),
                "rel_dir": rel_dir,
                "results_rel_path": _rel_posix(res_file, root),
                "maturity_score": float(mat.get("score_0_100") or 0.0),
                "maturity_level": str(mat.get("level") or "low"),
                "open_p0_p1_findings": open_p0_p1,
                "findings_total": len(data.get("findings") or []),
                "not_verifiable_rate": round(float(summary.get("not_verifiable_rate") or 0.0), 4),
                "stale_count": _count_stale_nodes_in_dir(proj_dir),
            }
        )

    series: list[dict[str, Any]] = []
    for slug, points in _split_homonyms(by_slug):
        points.sort(key=lambda p: (p["audit_date"], p["audit_id"], p["rel_dir"]))
        latest = points[-1]
        first = points[0]
        prev = points[-2] if len(points) >= 2 else first
        delta_prev = round(latest["maturity_score"] - prev["maturity_score"], 1)
        delta_first = round(latest["maturity_score"] - first["maturity_score"], 1)
        if delta_prev > 0.5:
            trend = "improving"
        elif delta_prev < -0.5:
            trend = "regressing"
        else:
            trend = "stable"
        series.append(
            {
                "project": latest["project"],
                "slug": slug,
                "snapshots_count": len(points),
                "trend_direction": trend,
                "deltas": {
                    "score_vs_previous": delta_prev,
                    "score_vs_first": delta_first,
                    "open_p0_p1_vs_previous": latest["open_p0_p1_findings"] - prev["open_p0_p1_findings"],
                    "nv_rate_vs_previous": round(latest["not_verifiable_rate"] - prev["not_verifiable_rate"], 4),
                },
                "points": points,
                "trend_svg": render_history_trend_svg(points, title=f"Tendance — {latest['project']}"),
            }
        )

    return {
        "reports_root": str(root),
        "projects_count": len(series),
        "series": series,
    }


def render_history_trend_svg(
    points: Sequence[dict[str, Any]],
    *,
    title: str = "Évolution de la maturité",
) -> str:
    """Courbe du score de maturité (0 à 100) d'un audit à l'autre, avec les constats P0/P1 ouverts sous chaque date.

    Le titre visible dit le résultat ; ``title`` nomme la figure pour un lecteur d'écran.
    """
    pts = list(points)
    if not pts:
        return ""
    scores = [max(0.0, min(100.0, float(p.get("maturity_score") or 0.0))) for p in pts]
    first, last = f"{scores[0]:.0f}", f"{scores[-1]:.0f}"
    heading = (f"Score : {last} sur 100" if len(pts) == 1 else f"Score stable à {last} sur {len(pts)} audits" if first == last
               else f"Score de {first} à {last} en {len(pts)} audits")
    w, h, left, right, top, bottom = 560, 214, 40, 34, 46, 152
    text, muted, line = "var(--text,#1E293B)", "var(--muted,#475569)", "var(--fig-bar,#2F6DB5)"
    xs = [left + (w - left - right) * (i / (len(pts) - 1) if len(pts) > 1 else 0.5) for i in range(len(pts))]
    ys = [top + (bottom - top) * (1 - s / 100) for s in scores]
    # Au-delà de sept audits, les textes se toucheraient : une partie des dates suffit, le détail est au survol.
    step = -(-len(pts) // 7)
    labelled = {i for i in range(len(pts)) if (len(pts) - 1 - i) % step == 0}

    def label(x: float, y: float, s: str, *, size: float = 11, fill: str = muted, anchor: str = "middle", bold: bool = False) -> str:
        return (f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}" font-size="{size:g}" fill="{fill}"'
                + (' font-weight="700"' if bold else "") + f">{html.escape(s)}</text>")

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" font-family="Inter, Segoe UI, system-ui, sans-serif" '
        f'aria-label="{html.escape(f"{title}. {heading}", quote=True)}" '
        'style="width:100%;height:auto;max-width:560px;background:var(--card,#FFFFFF);">',
        label(4, 17, heading, size=14, fill=text, anchor="start", bold=True),
    ]
    for tick in (0, 50, 100):
        y = top + (bottom - top) * (1 - tick / 100)
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{w - right}" y2="{y:.1f}" stroke="var(--border,#E2E8F0)" />')
        parts.append(label(left - 8, y + 4, str(tick), anchor="end"))
    if len(pts) > 1:
        path = " ".join(f"{x:.1f},{y:.1f}" for x, y in zip(xs, ys, strict=True))
        parts.append(f'<polyline fill="none" stroke="{line}" stroke-width="2.2" stroke-linejoin="round" points="{path}" />')
    for i, (p, x, y, score) in enumerate(zip(pts, xs, ys, scores, strict=True)):
        p01 = int(p.get("open_p0_p1_findings") or 0)
        stale = int(p.get("stale_count") or 0)
        commit = str(p.get("commit") or "")[:8]
        day = str(p.get("audit_date") or p.get("audit_id") or f"v{i + 1}")[-10:]
        tip = f"{day} · Score {score:.1f}/100 · P0/P1 : {p01}" + (f" · à relire : {stale}" if stale else "") + (f" · {commit}" if commit else "")
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4.5" fill="{line}" stroke="var(--card,#FFFFFF)" stroke-width="1.5"><title>{html.escape(tip)}</title></circle>')
        if i in labelled:
            parts.append(label(x, y - 9, f"{score:.0f}", size=12, fill=text, bold=True))
            parts.append(label(x, bottom + 19, day))
            parts.append(label(x, bottom + 35, f"{p01} P0/P1", fill=text if p01 else muted, bold=p01 > 0))
    parts.append(label(4, h - 6, "Sous chaque date : constats prioritaires (P0 et P1) encore ouverts.", anchor="start"))
    parts.append("</svg>")
    return "\n".join(parts)


def _iter_named_files(root: Path, filename: str, *, max_depth: int = 3) -> list[Path]:
    if not root.is_dir():
        return []
    found: list[Path] = []
    root_resolved = root.resolve()
    for path in root.rglob(filename):
        try:
            rel_parts = path.resolve().relative_to(root_resolved).parts
        except ValueError:
            continue
        if len(rel_parts) - 1 > max_depth or "work" in rel_parts:
            continue
        found.append(path)
    return sorted(found, key=lambda p: p.as_posix().lower())


def scan_portfolio_overview(reports_root: str | Path, *, max_depth: int = 3) -> dict[str, Any]:
    """Agrège une vue consolidée Portefeuille SI : matrice projets + kafka-landscape + system-landscape."""
    root = Path(reports_root).resolve()
    projects = scan_reports_gallery(root) if root.is_dir() else []

    audits = [p for p in projects if p.get("kind") == "audit"]
    specs_only = [p for p in projects if p.get("kind") == "specs"]
    dat_only = [p for p in projects if p.get("kind") == "dat"]

    scores = [float(p["maturity_score"]) for p in audits if isinstance(p.get("maturity_score"), (int, float))]
    nv_rates = [float(p.get("not_verifiable_rate") or 0.0) for p in audits]

    kpis: dict[str, Any] = {
        "projects_total": len(projects),
        "audits_total": len(audits),
        "specs_only_total": len(specs_only),
        "dat_only_total": len(dat_only),
        "avg_maturity": round(sum(scores) / len(scores), 1) if scores else None,
        "go_count": sum(1 for p in audits if p.get("cat_verdict") == "GO CAT"),
        "reserve_count": sum(1 for p in audits if p.get("cat_verdict") == "GO SOUS RÉSERVE CAT"),
        "nogo_count": sum(
            1 for p in audits if p.get("cat_verdict") in ("NO-GO CAT", "NON STATUABLE CAT")
        ),
        "critical_total": sum(int(p.get("findings_critical") or 0) for p in audits),
        "high_total": sum(int(p.get("findings_high") or 0) for p in audits),
        "p0_actions_total": sum(int(p.get("actions_p0") or 0) for p in audits),
        "review_open_total": sum(int(p.get("review_open_count") or 0) for p in projects),
        "avg_not_verifiable_rate": round(sum(nv_rates) / len(nv_rates), 1) if nv_rates else 0.0,
    }

    kafka_landscapes: list[dict[str, Any]] = []
    for kl_file in _iter_named_files(root, "kafka-landscape.json", max_depth=max_depth):
        try:
            kl_data = json.loads(kl_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(kl_data, dict):
            continue
        folder = kl_file.parent.resolve()
        rel_folder = "." if folder == root else folder.relative_to(root).as_posix()
        raw_findings = kl_data.get("findings") or []
        top_findings: list[dict[str, Any]] = []
        for f in raw_findings[:12]:
            if not isinstance(f, dict):
                continue
            top_findings.append(
                {
                    "id": str(f.get("id") or f.get("code") or ""),
                    "severity": str(f.get("severity") or "info"),
                    "title": str(f.get("title") or f.get("topic") or f.get("message") or ""),
                    "message": str(f.get("message") or f.get("description") or f.get("detail") or ""),
                }
            )
        kafka_landscapes.append(
            {
                "name": rel_folder,
                "summary": kl_data.get("summary") or {},
                "rel_json": _rel_posix(kl_file, root),
                "rel_html": _rel_posix(folder / "kafka-landscape.html", root),
                "rel_docx": _rel_posix(folder / "kafka-landscape.docx", root),
                "rel_md": _rel_posix(folder / "kafka-landscape.md", root),
                "rel_mmd": _rel_posix(folder / "kafka-landscape.mmd", root),
                "rel_dot": _rel_posix(folder / "kafka-landscape.dot", root),
                "findings_count": len(raw_findings),
                "top_findings": top_findings,
            }
        )

    system_landscapes: list[dict[str, Any]] = []
    for sl_file in _iter_named_files(root, "system-landscape.json", max_depth=max_depth):
        try:
            sl_data = json.loads(sl_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(sl_data, dict):
            continue
        folder = sl_file.parent.resolve()
        rel_folder = "." if folder == root else folder.relative_to(root).as_posix()
        domain_onto = sl_data.get("domain_ontology") or {}
        syn_file = folder / DOMAIN_SYNONYMS_FILENAME
        synonyms_count = len(load_domain_synonyms(syn_file)) if syn_file.is_file() else 0
        ai_proposals_count = sum(
            1
            for a in (domain_onto.get("ambiguous_candidates") or [])
            if isinstance(a, dict) and isinstance(a.get("ai_proposal"), dict)
        )
        system_landscapes.append(
            {
                "name": rel_folder,
                "summary": sl_data.get("summary") or {},
                "shared_datastores": sl_data.get("shared_datastores") or [],
                "edges_preview": (sl_data.get("edges") or [])[:30],
                "findings": (sl_data.get("findings") or [])[:20],
                "domain_ontology": domain_onto,
                "synonyms_count": synonyms_count,
                "ai_proposals_count": ai_proposals_count,
                "rel_json": _rel_posix(sl_file, root),
                "rel_html": _rel_posix(folder / "system-landscape.html", root),
                "rel_docx": _rel_posix(folder / "system-landscape.docx", root),
                "rel_md": _rel_posix(folder / "system-landscape.md", root),
                "rel_mmd": _rel_posix(folder / "system-landscape.mmd", root),
            }
        )

    kpis["canonical_concepts_total"] = sum(
        len(((sl.get("domain_ontology") or {}).get("canonical_concepts")) or [])
        for sl in system_landscapes
    )
    kpis["concept_drifts_total"] = sum(
        len(((sl.get("domain_ontology") or {}).get("drift_findings")) or [])
        for sl in system_landscapes
    )

    return {
        "reports_dir": str(root),
        "kpis": kpis,
        "projects": projects,
        "kafka_landscapes": kafka_landscapes,
        "system_landscapes": system_landscapes,
    }


def apply_ontology_review_decision(
    sl_file: Path,
    *,
    concept_id: str = "",
    pair_id: str = "",
    decision: Literal["validated", "contested", "pending"],
    reviewer: str = "",
    notes: str = "",
    save_synonym: bool = False,
    canonical_name: str = "",
) -> dict[str, Any]:
    """Enregistre une décision de revue humaine sur un concept ou une paire ambiguë de `system-landscape.json` (ONTO-3/4)."""
    if decision not in ("validated", "contested", "pending"):
        raise AuditError(
            ErrorCode.INVALID_INPUT,
            f"Décision invalide '{decision}' (attendu : validated, contested ou pending).",
        )
    if not concept_id and not pair_id:
        raise AuditError(ErrorCode.INVALID_INPUT, "concept_id ou pair_id requis.")
    if not sl_file.is_file():
        raise AuditError(ErrorCode.INVALID_INPUT, "Fichier system-landscape.json introuvable.")

    try:
        data = json.loads(sl_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AuditError(ErrorCode.INVALID_INPUT, f"JSON invalide : {exc}") from exc

    onto = data.get("domain_ontology")
    if not isinstance(onto, dict):
        raise AuditError(ErrorCode.INVALID_INPUT, "Aucune section domain_ontology dans ce system-landscape.json.")
    concepts = onto.setdefault("canonical_concepts", [])
    if not isinstance(concepts, list):
        raise AuditError(ErrorCode.INVALID_INPUT, "Format invalide pour canonical_concepts.")
    ambiguous = onto.setdefault("ambiguous_candidates", [])
    if not isinstance(ambiguous, list):
        ambiguous = []
        onto["ambiguous_candidates"] = ambiguous

    now_iso = datetime.now(timezone.utc).isoformat()
    review_block = {
        "status": decision,
        "reviewer": reviewer.strip() or None,
        "notes": notes.strip() or None,
        "updated_at": now_iso,
    }
    synonyms_path: str | None = None
    synonyms_count: int | None = None
    target: dict[str, Any] | None = None

    if pair_id:
        pair_idx = next(
            (
                i
                for i, p in enumerate(ambiguous)
                if isinstance(p, dict) and str(p.get("pair_id") or f"AMB-{i + 1:03d}") == pair_id
            ),
            None,
        )
        if pair_idx is None:
            raise AuditError(ErrorCode.INVALID_INPUT, f"Paire ambiguë '{pair_id}' introuvable.")
        pair = ambiguous[pair_idx]
        if decision == "validated":
            left = pair.get("left") or {}
            right = pair.get("right") or {}
            l_name = str(left.get("name") or "")
            r_name = str(right.get("name") or "")
            ai_prop = pair.get("ai_proposal") if isinstance(pair.get("ai_proposal"), dict) else {}
            l_stem = normalize_concept_stem(l_name)
            r_stem = normalize_concept_stem(r_name)
            chosen_name = (
                canonical_name.strip()
                or str(ai_prop.get("canonical_name") or "").strip()
                or " ".join(w.capitalize() for w in min((s for s in (l_stem, r_stem) if s), key=len, default=l_name).split())
                or l_name
            )
            chosen_stem = normalize_concept_stem(chosen_name) or l_stem or r_stem or chosen_name.lower()
            existing_nums = [
                int(str(c.get("concept_id") or "").removeprefix("CONCEPT-"))
                for c in concepts
                if isinstance(c, dict) and str(c.get("concept_id") or "").startswith("CONCEPT-") and str(c.get("concept_id") or "").removeprefix("CONCEPT-").isdigit()
            ]
            next_cid = f"CONCEPT-{(max(existing_nums, default=0) + 1):03d}"
            langs = sorted({str(left.get("language") or ""), str(right.get("language") or "")} - {""})
            apps = sorted({str(left.get("app") or ""), str(right.get("app") or "")} - {""})
            promoted: dict[str, Any] = {
                "concept_id": next_cid,
                "canonical_name": chosen_name,
                "canonical_stem": chosen_stem,
                "qualification": "VALIDATED",
                "confidence": "high",
                "score": pair.get("score", 0.5),
                "languages": langs,
                "applications": apps,
                "cross_language": len(langs) > 1,
                "occurrences": [
                    {
                        "app": str(side.get("app") or ""),
                        "language": str(side.get("language") or ""),
                        "name": str(side.get("name") or ""),
                        "evidence": str(side.get("evidence") or ""),
                    }
                    for side in (left, right)
                ],
                "shared_fields": list(pair.get("shared_fields") or []),
                "shared_channels": list(pair.get("shared_channels") or []),
                "field_divergences": [],
                "promoted_from_pair_id": pair_id,
                "human_review": review_block,
            }
            concepts.append(promoted)
            ambiguous.pop(pair_idx)
            target = promoted
            if save_synonym:
                syn_file = sl_file.parent / DOMAIN_SYNONYMS_FILENAME
                aliases = [x for x in (l_stem, r_stem, l_name.lower(), r_name.lower()) if x and x != chosen_stem]
                saved = save_domain_synonym(syn_file, chosen_stem, aliases)
                synonyms_path = str(syn_file)
                synonyms_count = sum(len(v) for v in saved.values())
        else:
            pair["review_status"] = decision
            pair["human_review"] = review_block
            target = pair
    else:
        target = next(
            (c for c in concepts if isinstance(c, dict) and str(c.get("concept_id") or "") == concept_id),
            None,
        )
        if target is None:
            raise AuditError(ErrorCode.INVALID_INPUT, f"Concept '{concept_id}' introuvable.")
        qual_map = {"validated": "VALIDATED", "contested": "CONFLICT", "pending": "INFERRED"}
        target["qualification"] = qual_map[decision]
        target["human_review"] = review_block
        if decision == "validated" and save_synonym:
            chosen_stem = str(target.get("canonical_stem") or normalize_concept_stem(str(target.get("canonical_name") or ""))).strip().lower()
            if chosen_stem:
                aliases = []
                for occ in target.get("occurrences") or []:
                    if isinstance(occ, dict) and occ.get("name"):
                        ostem = normalize_concept_stem(str(occ["name"]))
                        if ostem and ostem != chosen_stem:
                            aliases.append(ostem)
                        aliases.append(str(occ["name"]).strip().lower())
                if aliases:
                    syn_file = sl_file.parent / DOMAIN_SYNONYMS_FILENAME
                    saved = save_domain_synonym(syn_file, chosen_stem, aliases)
                    synonyms_path = str(syn_file)
                    synonyms_count = sum(len(v) for v in saved.values())

    summary = onto.setdefault("summary", {})
    if isinstance(summary, dict):
        summary["canonical_concepts_count"] = len(concepts)
        summary["cross_language_concepts_count"] = sum(
            1 for c in concepts if isinstance(c, dict) and c.get("cross_language")
        )
        summary["ambiguous_candidates_count"] = len(ambiguous)

    serialized = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    leaked = contains_unredacted_secret(serialized)
    if leaked:
        raise AuditError(
            ErrorCode.SECRET_EXPOSURE_BLOCKED,
            f"Secret détecté lors de la sauvegarde de {sl_file.name}: {', '.join(leaked)}.",
        )
    sl_file.write_text(serialized, encoding="utf-8")
    out: dict[str, Any] = {"concept": target, "summary": summary}
    if synonyms_path is not None:
        out["synonyms_path"] = synonyms_path
        out["synonyms_count"] = synonyms_count
    return out
