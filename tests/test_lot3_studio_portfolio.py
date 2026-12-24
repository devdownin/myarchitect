"""Tests Lot 3 : onglet Portefeuille SI Studio, /api/portfolio, templates CI impact-pr et CHANGELOG."""

from __future__ import annotations

import json
from pathlib import Path
import re

from starlette.testclient import TestClient
import yaml

from myarchitec.report_mcp.studio_gallery import scan_portfolio_overview, scan_reports_gallery
from myarchitec.web_ui import create_studio_app

ROOT = Path(__file__).resolve().parents[1]


def _write_audit(
    proj_dir: Path,
    *,
    project: str,
    slug: str,
    score: float,
    verdict_nc: bool,
    critical: int,
    high: int,
    p0_count: int,
    nv_rate: float,
    with_kafka_html: bool = False,
) -> None:
    proj_dir.mkdir(parents=True, exist_ok=True)
    compliance = [
        {
            "requirement_id": "STD-001",
            "title": "Sécurité secrets",
            "gate": "blocking_cat",
            "status": "non_compliant" if verdict_nc else "compliant",
        }
    ]
    remediation = [{"id": f"REM-{i}", "priority": "P0", "title": f"Action {i}"} for i in range(p0_count)] + [
        {"id": "REM-P2", "priority": "P2", "title": "Action mineure"}
    ]
    payload = {
        "audit_id": f"AUD-{slug.upper()}-01",
        "metadata": {
            "project": project,
            "project_slug": slug,
            "audit_date": "2026-04-12",
            "referential": "SOCLE",
            "referential_version": "1.0",
        },
        "summary": {
            "overall_maturity": {"score_0_100": score, "level": "defined"},
            "findings_by_severity": {"critical": critical, "high": high, "medium": 1, "low": 0},
            "not_verifiable_rate": nv_rate,
        },
        "compliance_matrix": compliance,
        "findings": [],
        "remediation_plan": remediation,
    }
    (proj_dir / "audit-results.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    (proj_dir / "audit-dashboard.html").write_text("<html><body>Audit</body></html>", encoding="utf-8")
    if with_kafka_html:
        (proj_dir / "kafka-flow.html").write_text("<html><body>Kafka Flow</body></html>", encoding="utf-8")
        (proj_dir / "kafka-flow.md").write_text("# Kafka Flow\n", encoding="utf-8")


def _build_synthetic_portfolio(root: Path) -> None:
    _write_audit(
        root / "app-alpha",
        project="App Alpha",
        slug="app-alpha",
        score=82.0,
        verdict_nc=False,
        critical=0,
        high=1,
        p0_count=1,
        nv_rate=10.0,
        with_kafka_html=True,
    )
    _write_audit(
        root / "app-beta",
        project="App Beta",
        slug="app-beta",
        score=54.0,
        verdict_nc=True,
        critical=2,
        high=3,
        p0_count=2,
        nv_rate=30.0,
        with_kafka_html=False,
    )

    kl_dir = root / "_portfolio" / "kafka"
    kl_dir.mkdir(parents=True, exist_ok=True)
    (kl_dir / "kafka-landscape.json").write_text(
        json.dumps(
            {
                "summary": {
                    "repositories": 2,
                    "repositories_with_kafka": 2,
                    "applications": 2,
                    "topics": 12,
                    "consumer_groups": 3,
                    "unresolved": 1,
                    "orphans": 2,
                },
                "findings": [
                    {"id": "KL-001", "severity": "moyenne", "title": "Topic orphelin orders.v1"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (kl_dir / "kafka-landscape.html").write_text("<html><body><svg id='topo-svg'></svg></body></html>", encoding="utf-8")
    (kl_dir / "kafka-landscape.docx").write_bytes(b"PK\x03\x04fake-docx")
    (kl_dir / "kafka-landscape.md").write_text("# Kafka Landscape\n", encoding="utf-8")
    (kl_dir / "kafka-landscape.mmd").write_text("flowchart LR\n  A --> B\n", encoding="utf-8")
    (kl_dir / "kafka-landscape.dot").write_text("digraph G { A -> B; }\n", encoding="utf-8")

    sl_dir = root / "_portfolio" / "system"
    sl_dir.mkdir(parents=True, exist_ok=True)
    (sl_dir / "system-landscape.json").write_text(
        json.dumps(
            {
                "summary": {
                    "repositories_count": 2,
                    "applications_count": 2,
                    "edges_count": 1,
                    "shared_datastores_count": 1,
                    "findings_count": 1,
                },
                "shared_datastores": [{"datastore": "oracle", "applications": ["app-alpha", "app-beta"]}],
                "edges": [{"source": "app-alpha", "target": "oracle", "kind": "shared_db"}],
                "findings": [{"id": "SL-SHARED-DB", "severity": "moyenne", "title": "Base Oracle partagée"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (sl_dir / "system-landscape.md").write_text("# System Landscape\n", encoding="utf-8")
    (sl_dir / "system-landscape.mmd").write_text("flowchart LR\n  Alpha --> Oracle\n", encoding="utf-8")


def test_scan_portfolio_overview_aggregates_kpis_and_landscapes(tmp_path: Path) -> None:
    _build_synthetic_portfolio(tmp_path)

    gallery = scan_reports_gallery(tmp_path)
    by_slug = {p["slug"]: p for p in gallery}
    assert by_slug["app-alpha"]["actions_p0"] == 1
    assert by_slug["app-alpha"]["kafka_present"] is True
    assert by_slug["app-alpha"]["kafka_html_rel"] == "app-alpha/kafka-flow.html"
    assert by_slug["app-beta"]["actions_p0"] == 2
    assert by_slug["app-beta"]["kafka_present"] is False

    overview = scan_portfolio_overview(tmp_path)
    kpis = overview["kpis"]
    assert kpis["projects_total"] == 2
    assert kpis["audits_total"] == 2
    assert kpis["avg_maturity"] == 68.0
    assert kpis["go_count"] == 1
    assert kpis["nogo_count"] == 1
    assert kpis["critical_total"] == 2
    assert kpis["high_total"] == 4
    assert kpis["p0_actions_total"] == 3
    assert kpis["avg_not_verifiable_rate"] == 20.0

    assert len(overview["kafka_landscapes"]) == 1
    kl = overview["kafka_landscapes"][0]
    assert kl["summary"]["topics"] == 12
    assert kl["rel_html"] == "_portfolio/kafka/kafka-landscape.html"
    assert kl["rel_dot"] == "_portfolio/kafka/kafka-landscape.dot"
    assert kl["rel_docx"] == "_portfolio/kafka/kafka-landscape.docx"
    assert kl["findings_count"] == 1

    assert len(overview["system_landscapes"]) == 1
    sl = overview["system_landscapes"][0]
    assert sl["summary"]["shared_datastores_count"] == 1
    assert sl["shared_datastores"][0]["datastore"] == "oracle"


def test_studio_portfolio_tab_api_and_report_downloads(tmp_path: Path) -> None:
    _build_synthetic_portfolio(tmp_path)
    app = create_studio_app(reports_dir=tmp_path)
    client = TestClient(app)

    home = client.get("/")
    assert home.status_code == 200
    for marker in ("tabPortfolio", "panelPortfolio", "Portefeuille SI", "siKafkaIframe", "/api/portfolio"):
        assert marker in home.text

    resp = client.get("/api/portfolio")
    assert resp.status_code == 200
    body = resp.json()
    assert body["kpis"]["audits_total"] == 2
    assert body["kpis"]["p0_actions_total"] == 3
    assert len(body["kafka_landscapes"]) == 1
    assert len(body["system_landscapes"]) == 1

    html_resp = client.get("/reports/_portfolio/kafka/kafka-landscape.html")
    assert html_resp.status_code == 200
    assert "topo-svg" in html_resp.text

    dot_resp = client.get("/reports/_portfolio/kafka/kafka-landscape.dot")
    assert dot_resp.status_code == 200
    assert "digraph G" in dot_resp.text


def test_ci_templates_are_valid_yaml_with_impact_pr_flags() -> None:
    ci_dir = ROOT / "docs" / "ci-templates"
    gitlab_path = ci_dir / "gitlab-ci-impact-pr.yml"
    github_path = ci_dir / "github-actions-impact-pr.yml"
    readme_path = ci_dir / "README.md"

    assert gitlab_path.is_file()
    assert github_path.is_file()
    assert readme_path.is_file()

    gitlab_text = gitlab_path.read_text(encoding="utf-8")
    github_text = github_path.read_text(encoding="utf-8")
    gitlab_data = yaml.safe_load(gitlab_text)
    github_data = yaml.safe_load(github_text)

    assert isinstance(gitlab_data, dict)
    assert "myarchitec:impact-pr" in gitlab_data
    assert isinstance(github_data, dict)
    assert "impact-pr" in github_data["jobs"]

    for text in (gitlab_text, github_text):
        for flag in ("myarchitec impact-pr", "--baseline", "--apply-stale", "--out"):
            assert flag in text

    # Vérifier que les liens Markdown de docs/ci-templates/README.md existent
    link_re = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
    for match in link_re.finditer(readme_path.read_text(encoding="utf-8")):
        target = match.group(1).strip().split("#")[0]
        if target and not target.startswith(("http://", "https://")):
            assert (readme_path.parent / target).resolve().exists(), f"Lien cassé : {target}"


def test_changelog_exists_and_tracks_releases() -> None:
    changelog = ROOT / "CHANGELOG.md"
    assert changelog.is_file()
    content = changelog.read_text(encoding="utf-8")
    for version in ("[0.9.0]", "[0.8.1]", "[0.5.1]", "[0.5.0]", "[0.4.0]"):
        assert version in content
