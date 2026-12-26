"""Tests unitaires et visuels pour la génération du document Word de spécifications et ses graphiques."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import struct

from docx import Document
from docx.enum.section import WD_ORIENT
import pytest

from myarchitec.cli import main as cli_main
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.report_mcp.spec_charts import (
    extract_mermaid_blocks,
    parse_markdown_tables,
)
from myarchitec.report_mcp.spec_docx_generator import generate_spec_docx
from myarchitec.report_mcp.spec_figures import render_mermaid_figures
from myarchitec.report_mcp.spec_renderer import validate_and_render_spec_bundle
from myarchitec.unified_mcp.server import create_unified_server


def _png_dimensions(path: Path) -> tuple[int, int]:
    raw = path.read_bytes()
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", raw[16:24])
    return width, height


def test_render_all_mermaid_diagram_types_to_png(tmp_path: Path) -> None:
    diagrams = {
        "lr": (
            "flowchart LR\n"
            "  User[\"Utilisateur\\nClient\"] -->|\"HTTP :8080\"| App[\"Core Service\"]\n"
            "  App -->|\"JDBC\"| PG[\"PostgreSQL\"]\n"
            "  App -.->|\"Events\"| Kafka[\"Apache Kafka\"]\n"
        ),
        "tb": (
            "flowchart TB\n"
            "  SPA[\"SPA React\"] --> Web[\"Web Controllers\"] --> Svc[\"Business Service\"]\n"
            "  Svc --> DB[\"Database\"]\n"
        ),
        "state": (
            "stateDiagram-v2\n"
            "  [*] --> SHADOW: \"Initialisation\"\n"
            "  SHADOW --> ACTIVE: \"Validation OK\"\n"
            "  ACTIVE --> DEGRADED: \"Dérive détectée\"\n"
            "  DEGRADED --> SHADOW: \"Réinitialisation\"\n"
        ),
        "seq": (
            "sequenceDiagram\n"
            "  participant Client\n"
            "  participant API\n"
            "  participant Broker\n"
            "  Client->>API: POST /orders\n"
            "  API->>Broker: publish OrderCreated\n"
            "  API-->>Client: 202 Accepted\n"
        ),
    }
    for name, src in diagrams.items():
        out_png = tmp_path / f"{name}.png"
        figures = render_mermaid_figures(src, out_png)
        assert figures, name
        for figure in figures:
            w, h = _png_dimensions(figure.path)
            assert w > 300 and h > 100


def test_validate_and_render_specs_creates_docx_and_figures(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    src_file = repo / "OrderController.java"
    src_file.write_text(
        "@RestController\npublic class OrderController {\n"
        "  public String get() { return \"ok\"; }\n"
        "}\n",
        encoding="utf-8",
    )

    out_dir = tmp_path / "specs"
    spec_data = {
        "project_name": "Orders Platform",
        "topology": "plain_directory",
        "repository": str(repo),
        "branch": "main",
        "commit": "abc1234",
        "purpose": "Plateforme de gestion et suivi des commandes temps réel.",
        "actors": [
            {"name": "Opérateur", "role": "Suit les commandes", "auth": "OAuth 2.1", "evidence": "`OrderController.java:1-4`"},
            {"name": "Client API", "role": "Soumet commandes", "auth": "Sans auth native", "evidence": "`OrderController.java:1-4`"},
        ],
        "external_systems": [
            {"name": "Kafka", "protocol": "Kafka Protocol", "purpose": "Bus événements", "evidence": "`OrderController.java:1-4`"}
        ],
        "applications": [
            {"id": "APP-01", "name": "orders-api", "role": "Backend REST", "stack": "Java 21 / Spring", "path": "."}
        ],
        "context_mermaid": (
            "flowchart LR\n"
            "  Op[\"Opérateur\"] -->|\"HTTPS\"| Api[\"Orders Platform\"] -->|\"Events\"| Kafka[\"Kafka Cluster\"]"
        ),
        "functional_domains": [
            {"id": "FEAT-001", "domain": "Commandes", "name": "Création commande", "summary": "Validation et enregistrement", "evidence": "`OrderController.java:2-3`"},
            {"id": "FEAT-002", "domain": "Suivi", "name": "Consultation statut", "summary": "Lecture temps réel", "evidence": "`OrderController.java:3-4`"},
        ],
        "permissions_matrix": [
            {"actor": "Opérateur", "surface": "/api/orders", "rights": "OAuth 2.1 Bearer requis", "evidence": "`OrderController.java:1-4`"},
            {"actor": "Client public", "surface": "/public/health", "rights": "Accès non authentifié", "evidence": "`OrderController.java:1-4`"},
        ],
        "use_cases": [
            {
                "id": "UC-001",
                "title": "Consulter une commande",
                "info_level": "fact",
                "evidence": ["`OrderController.java:3`"],
                "actor": "Opérateur",
                "trigger": "GET /api/orders/{id}",
                "preconditions": "Jeton OAuth valide",
                "main_flow": "1. Vérifier les droits.\n2. Retourner la fiche commande.",
                "error_flows": "404 si inconnue.",
                "postconditions": "Statut retourné.",
            }
        ],
        "business_rules": [
            {"id": "RG-001", "rule": "Identifiant non vide", "values": "len >= 1", "info_level": "fact", "evidence": "`OrderController.java:3`"}
        ],
        "tech_stack": [
            {"component": "Java", "version": "21 LTS", "role": "Runtime", "evidence": "`OrderController.java:1-4`"}
        ],
        "interfaces": [
            {"kind": "REST", "name": "GET /api/orders/{id}", "contract": "JSON", "auth": "OAuth 2.1", "evidence": "`OrderController.java:3`"}
        ],
        "data_models": [
            {"store": "PostgreSQL", "name": "orders_tbl", "role": "Persistance", "retention": "365j", "evidence": "`OrderController.java:1-4`"}
        ],
        "technical_risks": [
            {"id": "F-001", "severity": "high", "title": "Endpoint public sans rate-limit", "impact": "Risque de saturation"}
        ],
    }

    res = validate_and_render_spec_bundle(
        output_dir=out_dir,
        source_path=repo,
        spec_data=spec_data,
        verify_references=True,
        generate_docx=True,
    )
    assert res["valid"] is True
    assert res["docx_path"] is not None
    docx_file = Path(res["docx_path"])
    assert docx_file.is_file()
    assert res["images_embedded"] >= 4
    assert Path(res["figures"]["coverage_dashboard"]).is_file()
    assert Path(res["figures"]["functional_map"]).is_file()
    assert Path(res["figures"]["actor_surface_matrix"]).is_file()
    assert Path(res["figures"]["tech_landscape"]).is_file()

    # Inspection python-docx : images, tableaux, sections Paysage, aucun marqueur brut
    doc = Document(str(docx_file))
    assert len(doc.inline_shapes) >= 4
    assert any(s.orientation == WD_ORIENT.LANDSCAPE for s in doc.sections)
    all_text = "\n".join(p.text for p in doc.paragraphs)
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                all_text += "\n" + cell.text
    assert "Dossier de spécifications fonctionnelles et techniques" in all_text
    assert "Orders Platform" in all_text
    assert "flowchart LR" not in all_text
    assert "**" not in all_text
    assert "TOC" in doc._element.xml
    from docx.oxml.ns import qn

    assert "updateFields" in doc.settings.element.xml
    assert 'w:dirty="true"' in doc._element.body.xml
    toc_links = [
        "".join(hl.itertext())
        for hl in doc._element.body.findall(f".//{qn('w:hyperlink')}")
        if (hl.get(qn("w:anchor")) or "").startswith("_Toc")
    ]
    assert len(toc_links) >= 5
    assert any("1. Synthèse exécutive" in t for t in toc_links)
    assert any("2. Vue d'ensemble du projet" in t for t in toc_links)
    bm_names = {
        bm.get(qn("w:name"))
        for bm in doc._element.body.findall(f".//{qn('w:bookmarkStart')}")
    }
    assert any((name or "").startswith("_Toc") for name in bm_names)
    assert not any(
        p.text.strip() == "Table des matières" and p.style and p.style.name == "Heading 2"
        for p in doc.paragraphs
    )

    # Test CLI `spec-docx` & MCP tool `generate_spec_report`
    docx_file.unlink()
    rc = cli_main(["spec-docx", str(out_dir), "--json"])
    assert rc == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert Path(cli_out["docx_path"]).is_file()

    srv = create_unified_server(profile="read-only")
    tools = {t.name for t in asyncio.run(srv.list_tools())}
    assert "generate_spec_report" in tools


def test_generate_spec_docx_blocks_unredacted_secrets(tmp_path: Path) -> None:
    out_dir = tmp_path / "bad-specs"
    out_dir.mkdir()
    (out_dir / "01-project-overview.md").write_text("# 01 — Projet : Leak\nToken: AKIAIOSFODNN7EXAMPLE\n", encoding="utf-8")
    (out_dir / "02-functional-specifications.md").write_text("# 02 — Spec\n", encoding="utf-8")
    (out_dir / "03-technical-specifications.md").write_text("# 03 — Tech\n", encoding="utf-8")

    with pytest.raises(AuditError) as exc_info:
        generate_spec_docx(out_dir)
    assert exc_info.value.code == ErrorCode.SECRET_EXPOSURE_BLOCKED


def test_markdown_helpers_handle_mermaid_and_tables() -> None:
    sample = (
        "## 3. Acteurs\n"
        "| Acteur | Rôle |\n|---|---|\n| Admin | Gestion |\n\n"
        "```mermaid\nflowchart LR\n  A --> B\n```\n"
    )
    tables = parse_markdown_tables(sample)
    blocks = extract_mermaid_blocks(sample)
    assert len(tables) == 1
    assert tables[0]["rows"][0] == ["Admin", "Gestion"]
    assert len(blocks) == 1
    assert blocks[0]["diagram_type"] == "flowchart"
