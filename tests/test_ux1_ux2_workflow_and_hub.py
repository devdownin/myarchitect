"""Tests UX-1 & UX-2 : myarchitec analyze, inspect_source_target, Studio Express/Hub Projet, barre croisée 4 portails."""

from __future__ import annotations

import json
from pathlib import Path
import re
import time

from starlette.testclient import TestClient

from myarchitec.cli import inspect_source_target, main as cli_main, run_analyze
from myarchitec.repo_mcp.kafka_flow import render_kafka_flow_html
from myarchitec.report_mcp.portal_theme import render_portal_cross_nav
from myarchitec.web_ui import create_studio_app


def _create_mini_java_repo(repo: Path, name: str = "orders-api") -> None:
    (repo / "src" / "main" / "java" / "com" / "acme").mkdir(parents=True, exist_ok=True)
    (repo / "pom.xml").write_text(
        f"<project><modelVersion>4.0.0</modelVersion><groupId>com.acme</groupId>"
        f"<artifactId>{name}</artifactId><version>1.0.0</version></project>\n",
        encoding="utf-8",
    )
    (repo / "src" / "main" / "java" / "com" / "acme" / "App.java").write_text(
        "package com.acme;\npublic class App { public static void main(String[] args) {} }\n",
        encoding="utf-8",
    )


def test_inspect_source_target_variants(tmp_path: Path) -> None:
    missing = inspect_source_target(str(tmp_path / "does-not-exist"))
    assert missing["exists"] is False
    assert missing["kind"] == "missing"

    git_url = inspect_source_target("https://github.com/org/order-service.git")
    assert git_url["exists"] is True
    assert git_url["kind"] == "git_url"
    assert git_url["suggested_mode"] == "all-in-one"
    assert git_url["suggested_subdir"] == "order-service"

    single = tmp_path / "billing-app"
    _create_mini_java_repo(single, "billing-app")
    s_diag = inspect_source_target(str(single))
    assert s_diag["exists"] is True
    assert s_diag["kind"] == "single_repo"
    assert "Java / Spring" in s_diag["detected_stacks"]
    assert s_diag["suggested_mode"] == "all-in-one"

    portfolio = tmp_path / "si-repos"
    _create_mini_java_repo(portfolio / "svc-a", "svc-a")
    _create_mini_java_repo(portfolio / "svc-b", "svc-b")
    p_diag = inspect_source_target(str(portfolio))
    assert p_diag["exists"] is True
    assert p_diag["kind"] == "portfolio_dir"
    assert p_diag["suggested_mode"] == "portfolio"
    assert set(p_diag["child_repos"]) == {"svc-a", "svc-b"}


def test_inspect_finds_grouped_repositories_but_not_modules(tmp_path: Path) -> None:
    grouped = tmp_path / "repos"
    for name in ("equipe-a/svc-a", "equipe-b/svc-b"):
        _create_mini_java_repo(grouped / name, name.split("/")[1])
        (grouped / name / ".git").mkdir(exist_ok=True)
    diag = inspect_source_target(str(grouped))
    assert diag["kind"] == "portfolio_dir"
    assert diag["child_repos"] == ["equipe-a/svc-a", "equipe-b/svc-b"]

    # Un manifeste isolé à la racine n'en fait pas un projet unique
    (grouped / "package.json").write_text("{}", encoding="utf-8")
    assert inspect_source_target(str(grouped))["kind"] == "portfolio_dir"

    # Des modules sans `.git` restent un projet
    modules = tmp_path / "projet"
    for name in ("back", "front"):
        _create_mini_java_repo(modules / "src" / name, name)
        assert not (modules / "src" / name / ".git").exists()
    assert inspect_source_target(str(modules))["kind"] == "single_repo"


def test_inspect_finds_clones_under_a_git_root_and_exports_without_git(tmp_path: Path) -> None:
    from myarchitec.repo_mcp.kafka_landscape import discover_repositories

    clones = tmp_path / "repos"
    for name in ("svc-a", "svc-b"):
        _create_mini_java_repo(clones / name, name)
        (clones / name / ".git").mkdir(exist_ok=True)
    (clones / ".git").mkdir()
    assert inspect_source_target(str(clones))["kind"] == "portfolio_dir"
    assert [d.name for d in discover_repositories(clones)] == ["svc-a", "svc-b"]

    # Des sous-modules (fichier `.git`) restent dans leur dépôt
    for name in ("svc-a", "svc-b"):
        (clones / name / ".git").rmdir()
        (clones / name / ".git").write_text("gitdir: ../.git/modules/x", encoding="utf-8")
    assert inspect_source_target(str(clones))["kind"] == "single_repo"
    assert discover_repositories(clones) == [clones]

    # Copies sans `.git`, projet un niveau plus bas
    exports = tmp_path / "exports"
    for name in ("app-a", "app-b"):
        (exports / name / "src").mkdir(parents=True)
        (exports / name / "src" / f"{name}.sln").write_text("", encoding="utf-8")
    assert inspect_source_target(str(exports))["kind"] == "portfolio_dir"


def test_portfolio_survives_a_repository_without_commit(tmp_path: Path) -> None:
    import subprocess

    root = tmp_path / "repos"
    _create_mini_java_repo(root / "sain", "sain")
    _create_mini_java_repo(root / "sans-commit", "sans-commit")
    subprocess.run(["git", "init", "-q", str(root / "sans-commit")], check=True)
    res = run_analyze(str(root), output_dir=tmp_path / "out")
    assert res["profile"] == "portfolio"
    data = json.loads((tmp_path / "out/system/system-landscape.json").read_text(encoding="utf-8"))
    assert {a["repository"] for a in data["applications"]} == {"sain", "sans-commit"}
    assert [f["subject"] for f in data["findings"] if f["code"] == "SL-REPO-UNREAD"] == ["sans-commit"]


def test_portfolio_gives_every_project_its_documents(tmp_path: Path, capsys) -> None:
    import subprocess

    root = tmp_path / "repos"
    _create_mini_java_repo(root / "direct", "direct")
    _create_mini_java_repo(root / "equipe" / "svc", "svc")
    _create_mini_java_repo(root / "casse", "casse")
    subprocess.run(["git", "init", "-q", str(root / "casse")], check=True)
    (root / "outil").mkdir()
    (root / "outil" / "requirements.txt").write_text("flask==3.0.0\n", encoding="utf-8")
    (root / "notes").mkdir()
    (root / "notes" / "a.txt").write_text("x", encoding="utf-8")
    out = tmp_path / "out"

    assert cli_main(["analyze", str(root), "--out", str(out)]) == 0
    printed = capsys.readouterr()
    assert "Projet 4/4" in printed.err
    assert "3 projet(s) terminé(s) sur 4" in printed.out
    assert "non analysé(s) : notes" in printed.out
    assert "`casse` : analyse incomplète" in printed.out

    page = (out / "index.html").read_text(encoding="utf-8")
    for name in ("direct", "equipe/svc", "outil"):
        folder = out / "projets" / name
        assert list(folder.glob("audit-architecture-*.docx"))
        for rel in ("audit-dashboard.html", "daa/daa.docx", "dat/dat.html", "dat/dat.docx", "dex/dex.html"):
            assert (folder / rel).is_file(), rel
            assert f'href="projets/{name}/{rel}"' in page
    assert "échec" in page
    assert 'href="kafka/kafka-landscape.html"' in page and 'href="system/system-landscape.docx"' in page


def test_cli_analyze_express_and_portfolio(tmp_path: Path, capsys) -> None:
    single = tmp_path / "demo-svc"
    _create_mini_java_repo(single, "demo-svc")
    out_express = tmp_path / "out-express"

    rc = cli_main(["analyze", str(single), "--profile", "express", "--out", str(out_express), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["profile"] == "express"
    assert Path(payload["primary_html"]).is_file()

    # Auto-détection portefeuille multi-dépôts
    portfolio = tmp_path / "portfolio-src"
    _create_mini_java_repo(portfolio / "app-one", "app-one")
    _create_mini_java_repo(portfolio / "app-two", "app-two")
    out_port = tmp_path / "out-portfolio"

    res_p = run_analyze(str(portfolio), output_dir=out_port, profile="auto")
    assert res_p["profile"] == "portfolio"
    assert (out_port / "kafka" / "kafka-landscape.json").is_file()
    assert (out_port / "kafka" / "kafka-landscape.html").is_file()
    assert (out_port / "system" / "system-landscape.json").is_file()


def test_studio_ux1_ux2_endpoints_html_and_jobs(tmp_path: Path) -> None:
    reports_root = tmp_path / "reports"
    reports_root.mkdir()
    app = create_studio_app(reports_dir=reports_root, allow_exec=False)
    client = TestClient(app)

    home = client.get("/")
    assert home.status_code == 200
    body = home.text
    for marker in (
        "wizIntentCards",
        "wizAdvancedDetails",
        "inspectWizardSource",
        "projectHubOverlay",
        "openProjectHub",
        "nav-spacer",
        "tab-util",
        "wizPackAllOpt",
        "Tous les packs (60 exigences)",
    ):
        assert marker in body
    assert "alert(" not in body.split("<script>")[1]

    # POST /api/source/inspect
    portfolio = tmp_path / "multi-repos"
    _create_mini_java_repo(portfolio / "repo-a", "repo-a")
    _create_mini_java_repo(portfolio / "repo-b", "repo-b")
    insp = client.post("/api/source/inspect", json={"source_path": str(portfolio)})
    assert insp.status_code == 200
    insp_data = insp.json()
    assert insp_data["kind"] == "portfolio_dir"
    assert insp_data["suggested_mode"] == "portfolio"

    # Job mode="portfolio"
    j_resp = client.post(
        "/api/jobs",
        json={"mode": "portfolio", "source_path": str(portfolio), "output_subdir": "_portfolio"},
    )
    assert j_resp.status_code == 202
    jid = j_resp.json()["job_id"]
    final_job = {}
    for _ in range(1600):  # 4 min au plus : la CI Windows a déjà dépassé 60 s, tests en parallèle
        final_job = client.get(f"/api/jobs/{jid}").json()
        if final_job.get("status") != "running":
            break
        time.sleep(0.15)
    assert final_job.get("status") == "done", final_job
    assert (reports_root / "_portfolio" / "kafka" / "kafka-landscape.html").is_file()
    assert (reports_root / "_portfolio" / "system" / "system-landscape.json").is_file()

    # Vérifier que /api/portfolio le découvre immédiatement
    pf = client.get("/api/portfolio").json()
    assert len(pf["kafka_landscapes"]) == 1
    assert len(pf["system_landscapes"]) == 1


def test_cross_nav_includes_kafka_portal_and_current_indicator(tmp_path: Path) -> None:
    (tmp_path / "audit-dashboard.html").write_text("<html>Audit</html>", encoding="utf-8")
    (tmp_path / "specs").mkdir()
    (tmp_path / "specs" / "specs-dashboard.html").write_text("<html>Specs</html>", encoding="utf-8")
    (tmp_path / "dat").mkdir()
    (tmp_path / "dat" / "dat.html").write_text("<html>DAT</html>", encoding="utf-8")
    (tmp_path / "kafka-flow.html").write_text("<html>Kafka</html>", encoding="utf-8")
    (tmp_path / "dossier-index.md").write_text("# Index\n", encoding="utf-8")

    nav_from_audit = render_portal_cross_nav("audit", tmp_path / "audit-dashboard.html")
    assert "kafka-flow.html" in nav_from_audit
    assert "portal-cross-current" in nav_from_audit
    assert "Portail Audit" in nav_from_audit

    nav_from_kafka = render_portal_cross_nav("kafka", tmp_path / "kafka-flow.html")
    assert "audit-dashboard.html" in nav_from_kafka
    assert "specs/specs-dashboard.html" in nav_from_kafka
    assert "dat/dat.html" in nav_from_kafka
    assert "Flux Kafka" in nav_from_kafka

    kf_html = render_kafka_flow_html(
        {"services": [], "topics": [], "consumer_groups": [], "unresolved": [], "mermaid": "flowchart LR"},
        cross_nav_html=nav_from_kafka,
    )
    assert "portal-cross-nav" in kf_html
    assert "audit-dashboard.html" in kf_html


def test_analyze_sans_specification_garde_registre_et_controles(tmp_path: Path) -> None:
    repo = tmp_path / "orders"
    _create_mini_java_repo(repo)
    plain, full = tmp_path / "plain", tmp_path / "full"
    res = run_analyze(str(repo), output_dir=plain, profile="full")
    run_analyze(str(repo), output_dir=full, profile="full", with_specs=True)

    assert not list((plain / "specs").glob("*.md")) and (full / "specs" / "01-project-overview.md").is_file()
    assert Path(res["artifacts"]["daa_docx"]).is_file()

    def items(out: Path) -> list[dict]:
        return json.loads((out / "specs" / "spec-registry.json").read_text(encoding="utf-8"))["items"]

    assert items(plain) == items(full)
    assert cli_main(["validate-dossier", str(plain), "--source", str(repo)]) == 0
    index = (plain / "dossier-index.md").read_text(encoding="utf-8")
    assert "spec-registry.json" in index and "daa/daa.docx" in index
    # Chaque portail mène aux autres, y compris à ceux générés après lui.
    assert Path(res["artifacts"]["daa_html"]).is_file() and "daa/daa.html" in index
    for portal, others in (("audit-dashboard.html", ("specs/specs-dashboard.html", "daa/daa.html", "dat/dat.html")),
                           ("specs/specs-dashboard.html", ("../audit-dashboard.html", "../daa/daa.html", "../dat/dat.html")),
                           ("daa/daa.html", ("../audit-dashboard.html", "../specs/specs-dashboard.html", "../dat/dat.html")),
                           ("dat/dat.html", ("../audit-dashboard.html", "../specs/specs-dashboard.html", "../daa/daa.html"))):
        page = (full / portal).read_text(encoding="utf-8")
        assert all(f'class="portal-cross-link" href="{o}"' in page for o in others), portal
    assert [ln[3:5] for ln in index.splitlines() if re.match(r"## \d", ln)][:3] == ["1.", "2.", "3."]

    # Une spécification déjà rédigée n'est ni effacée ni présentée comme à jour.
    again = run_analyze(str(repo), output_dir=full, profile="full")
    assert "--with-specs" in again["notes"][0] and (full / "specs" / "01-project-overview.md").is_file()
