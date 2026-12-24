"""Charte graphique : figures des spécifications, cartes Kafka et Studio."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from myarchitec.common.models import ComplianceStatus
from myarchitec.repo_mcp.diagram_renderer import render_kafka_flow_figure
from myarchitec.repo_mcp.kafka_flow import flow_svg
from myarchitec.repo_mcp.kafka_landscape import build_kafka_landscape, write_landscape
from myarchitec.report_mcp.spec_figures import _security_posture, render_mermaid_figures
from myarchitec.report_mcp.studio_gallery import render_history_trend_svg
from myarchitec.web_ui import create_studio_app


def _graph(topics: int, service: str = "orders") -> dict:
    names = [f"shop.f{i % 5}.evt{i}" for i in range(topics)]
    return {
        "services": [{"name": service, "database": {"detected": False}}, {"name": "billing", "database": {"detected": False}}],
        "topics": [{"name": n} for n in names],
        "edges": [
            {"service": s, "topic": n, "kind": k, "groups": [], "evidence": []}
            for n in names for s, k in ((service, "produces"), ("billing", "consumes"))
        ],
        "unresolved": [],
        "consumer_groups": [],
    }


def test_un_schema_mermaid_garde_le_texte_des_liens(tmp_path: Path) -> None:
    figures = render_mermaid_figures('flowchart LR\n  A["Site"] -->|"HTTPS 8443"| B["API"]\n', tmp_path / "f.svg")
    assert len(figures) == 1
    svg = figures[0].path.read_text(encoding="utf-8")
    assert "HTTPS 8443" in svg and "Site" in svg and "API" in svg


def test_une_reponse_de_sequence_est_en_pointille(tmp_path: Path) -> None:
    src = "sequenceDiagram\n  Client->>API: POST /orders\n  {}\n"
    aller = render_mermaid_figures(src.format("Client->>API: suite"), tmp_path / "a.svg")[0].path.read_text(encoding="utf-8")
    retour = render_mermaid_figures(src.format("API-->>Client: 202"), tmp_path / "b.svg")[0].path.read_text(encoding="utf-8")
    assert retour.count("stroke-dasharray") > aller.count("stroke-dasharray")


def test_un_acces_a_preciser_n_est_pas_declare_ouvert() -> None:
    assert _security_posture("À préciser")[1] is ComplianceStatus.NOT_VERIFIABLE
    assert _security_posture("Anonyme / permitAll")[1] is ComplianceStatus.NON_COMPLIANT
    assert _security_posture("@PreAuthorize('hasRole(ADMIN)')")[1] is ComplianceStatus.COMPLIANT


def test_trop_de_topics_sont_reunis_par_famille(tmp_path: Path) -> None:
    png = render_kafka_flow_figure(_graph(120), tmp_path / "k.png")
    assert png is not None and png.is_file()
    svg = flow_svg(_graph(12))
    assert all(f"evt{i}<" in svg for i in range(12))  # le SVG ne regroupe rien


@pytest.mark.parametrize("name", ["<img src=x onerror=alert(1)>", "</script><script>alert(1)</script>"])
def test_un_nom_lu_dans_le_code_n_est_jamais_du_html(tmp_path: Path, name: str) -> None:
    assert name not in flow_svg(_graph(2, name))
    files = write_landscape(build_kafka_landscape([(name, _graph(2, name))]), tmp_path)
    page = Path(files["html"]).read_text(encoding="utf-8")
    assert "</script><script>" not in page
    head, _, rest = page.partition("window.__KAFKA_TOPOLOGY__=")  # données JSON, jamais lues comme du HTML
    assert name not in head + rest.partition("</script>")[2]


def _points(scores: list[int]) -> list[dict]:
    return [{"maturity_score": s, "open_p0_p1_findings": 1, "audit_date": f"2026-01-{i + 1:02d}"} for i, s in enumerate(scores)]


def test_la_tendance_dit_le_resultat_et_eclaircit_les_dates() -> None:
    assert "Score de 62 à 78 en 4 audits" in render_history_trend_svg(_points([62, 60, 70, 78]))
    assert "Score stable à 50 sur 2 audits" in render_history_trend_svg(_points([50, 50]))
    svg = render_history_trend_svg(_points(list(range(40, 60))))
    assert svg.count("<circle") == 20
    assert svg.count('font-size="12"') <= 7
    assert ">2026-01-20</text>" in svg  # le dernier audit garde sa date


def test_le_studio_dessine_le_flux_kafka(tmp_path: Path) -> None:
    work = tmp_path / "shop" / "work"
    work.mkdir(parents=True)
    (work / "kafka-flow.json").write_text(json.dumps(_graph(3)), encoding="utf-8")
    client = TestClient(create_studio_app(tmp_path))
    data = client.get("/api/kafka-flow", params={"rel_dir": "shop"}).json()
    assert data["figure"].startswith("<svg") and "var(--fig-" in data["figure"]
    vide = client.get("/api/kafka-flow", params={"rel_dir": "shop", "service": "absent"}).json()
    assert vide["figure"] == ""
    page = client.get("/").text
    assert "String(s ?? '')" in page  # un zéro reste affiché
    assert "--fig-paper:" in page
