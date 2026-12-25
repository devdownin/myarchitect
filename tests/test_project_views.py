"""Vues d'une longue liste de projets : ce qui permet de ranger un projet, puis le rangement lui-même (JavaScript)."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

from myarchitec.portfolio import render_portfolio_index
from myarchitec.report_mcp.project_views import VIEWS_JS, code_languages, source_segments
from myarchitec.report_mcp.studio_gallery import build_project_history, scan_reports_gallery


def _audit(folder: Path, repository: str, languages: dict[str, int], frameworks: tuple[str, ...] = (), day: str = "2026-12-01") -> None:
    folder.mkdir(parents=True)
    (folder / "audit-results.json").write_text(json.dumps({
        "audit_id": "A", "metadata": {"project": folder.name, "project_slug": folder.name, "repository": repository, "audit_date": day},
        "summary": {"overall_maturity": {"score_0_100": 50, "level": "defined"}},
        "inventory": {"languages": [{"name": k, "files": v} for k, v in languages.items()], "frameworks": [{"name": f} for f in frameworks]},
        "compliance_matrix": [], "findings": [], "remediation_plan": []}), encoding="utf-8")


def test_langage_principal_ignore_configuration_et_scripts() -> None:
    langs = code_languages([{"name": "XML", "files": 90}, {"name": "SQL", "files": 40}, {"name": "TypeScript", "files": 10}, {"name": "Java", "files": 30}])
    assert langs == [{"name": "Java", "share": 75}, {"name": "TypeScript", "share": 25}]
    assert code_languages([{"name": "YAML", "files": 3}, {"name": "SQL", "files": 2}]) == [{"name": "SQL", "share": 100}]
    assert code_languages([{"name": "Markdown", "files": 3}]) == []


@pytest.mark.parametrize(("repository", "expected"), [
    ("/srv/depots/equipe/api", ["/srv", "depots", "equipe", "api"]),
    (r"C:\dev\depots\api", ["C:", "dev", "depots", "api"]),
    ("./depots/api/", ["depots", "api"]),
    ("https://jeton@git.exemple.fr/equipe/api.git/", ["git.exemple.fr", "equipe", "api"]),
    ("git@git.exemple.fr:equipe/api.git", ["git.exemple.fr", "equipe", "api"]),
    (".", ["equipe", "api"]),
])
def test_emplacement_du_code_analyse(repository: str, expected: list[str]) -> None:
    assert source_segments(repository, "_portfolio/projets/equipe/api", "api") == expected


def test_un_projet_range_profond_reste_visible(tmp_path: Path) -> None:
    base = tmp_path / "_portfolio"
    _audit(base / "projets/a/b/c/api", "/src/a/b/c/api", {"Java": 3}, ("Flyway", "Spring Boot"))
    _audit(base / "projets/z/api", "/src/z/api", {"PHP": 3})
    _audit(tmp_path / "x/y/z/copie", "/src/copie", {"Java": 1})
    (base / "application-map.json").write_text(json.dumps({"a/b/c/api": {"application": "boutique"}}), encoding="utf-8")

    found = {p["rel_dir"]: p for p in scan_reports_gallery(tmp_path)}
    assert set(found) == {"_portfolio/projets/a/b/c/api", "_portfolio/projets/z/api"}, "les copies enfouies restent ignorées"
    deep = found["_portfolio/projets/a/b/c/api"]
    assert (deep["main_language"], deep["stack"], deep["application"]) == ("Java", "Spring Boot", "boutique")
    assert found["_portfolio/projets/z/api"]["application"] is None

    series = build_project_history(tmp_path)["series"]
    assert [(s["project"], s["snapshots_count"]) for s in series] == [("api (a/b/c/api)", 1), ("api (z/api)", 1)], "deux projets homonymes ne font pas une tendance"


def test_accueil_ne_reprend_pas_le_score_d_une_analyse_precedente(tmp_path: Path) -> None:
    projects = [{"name": "a/<api>", "documents": {}, "error": None}, {"name": "b", "documents": {}, "error": "illisible"}]
    fact = {"languages": [{"name": "Java", "share": 100}], "main_language": "Java", "score_display": "71.0/100", "cat_verdict": "GO CAT", "maturity_score": 71.0}
    page = render_portfolio_index(tmp_path, projects, [], tmp_path, (), {"a/<api>": fact, "b": fact})
    assert page.count("71.0/100</td>") == 1 and page.count('"cat_verdict": "GO CAT"') == 1
    assert "<api>" not in page and page.count("<td>Java</td>") == 2


@pytest.mark.skipif(shutil.which("node") is None, reason="node absent")
def test_rangement_des_projets() -> None:
    script = VIEWS_JS + """
    const mk = (path, language, state) => ({ path: path.split('/'), language, state });
    const items = [mk('src/web/front', 'TypeScript', { label: 'GO CAT', rank: 3 }), mk('src/paie/lot/calcul', 'Java', { label: 'NO-GO CAT', rank: 0 }),
      mk('src/paie/lot/api10', 'Java', null), mk('src/seul', null, { label: 'GO CAT', rank: 3 })];
    const dump = g => ({ label: g.label, n: g.all.length, in: g.groups.map(dump), items: g.items.map(p => p.path[p.path.length - 1]) });
    const show = m => { const t = pvGroup(items, m); return { root: t.root, groups: t.groups.map(dump), items: t.items.map(p => p.path.join('/')) }; };
    console.log(JSON.stringify({ rep: show('repertoires'), lang: show('langages'), ver: show('verdicts'), modes: pvAvailable(items).map(m => m[0]) }));
    """
    out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, encoding="utf-8").stdout)
    assert out["rep"]["root"] == "src" and out["rep"]["items"] == ["src/seul"]
    assert [(g["label"], g["n"]) for g in out["rep"]["groups"]] == [("paie/lot", 2), ("web", 1)]
    assert [(g["label"], g["n"]) for g in out["lang"]["groups"]] == [("Java", 2), ("TypeScript", 1), ("Langage non déterminé", 1)]
    assert [g["label"] for g in out["ver"]["groups"]] == ["NO-GO CAT", "GO CAT", "Sans verdict"]
    assert out["modes"] == ["repertoires", "langages", "verdicts", "aucun"], "une vue sans donnée n'est pas proposée"
