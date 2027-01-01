"""Tests ONTO-3 : outil MCP align_polyglot_concepts + Studio Portefeuille SI (revue humaine ontologie)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from starlette.testclient import TestClient

from myarchitec.repo_mcp.server import create_server as create_repo_server
from myarchitec.repo_mcp.system_landscape import extract_system_landscape
from myarchitec.unified_mcp.server import create_unified_server
from myarchitec.web_ui import create_studio_app


def _extract_mcp_payload(res: object) -> dict:
    if getattr(res, "structuredContent", None):
        return dict(res.structuredContent)
    return json.loads(res.content[0].text)


def _create_polyglot_pair(root: Path) -> tuple[Path, Path]:
    java_repo = root / "orders-java"
    (java_repo / "src" / "main" / "java" / "com" / "acme").mkdir(parents=True)
    (java_repo / "pom.xml").write_text("<project><artifactId>orders-java</artifactId></project>\n", encoding="utf-8")
    (java_repo / "src" / "main" / "java" / "com" / "acme" / "CustomerEntity.java").write_text(
        """package com.acme;
public class CustomerEntity {
    private String customerId;
    private String email;
    private int loyaltyPoints;
}
""",
        encoding="utf-8",
    )

    cs_repo = root / "crm-csharp"
    (cs_repo / "src").mkdir(parents=True)
    (cs_repo / "Crm.csproj").write_text(
        "<Project Sdk=\"Microsoft.NET.Sdk\"><PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>\n",
        encoding="utf-8",
    )
    (cs_repo / "src" / "ClientDto.cs").write_text(
        """namespace Crm;
public sealed class ClientDto
{
    public string CustomerId { get; set; } = "";
    public string Email { get; set; } = "";
    public string LoyaltyPoints { get; set; } = ""; // Dérive string vs int
}
""",
        encoding="utf-8",
    )
    return java_repo, cs_repo


def test_mcp_align_polyglot_concepts_tool_and_synonyms(tmp_path: Path) -> None:
    java_repo, cs_repo = _create_polyglot_pair(tmp_path / "repos")
    syn_file = tmp_path / "synonyms.yml"
    syn_file.write_text("client:\n  - customer\n", encoding="utf-8")

    # 1. Serveur repo_mcp dédié
    repo_srv = create_repo_server()
    res = asyncio.run(
        repo_srv.call_tool(
            "align_polyglot_concepts",
            {
                "sources": [str(java_repo), str(cs_repo)],
                "discover": False,
                "synonyms_path": str(syn_file),
            },
        )
    )
    payload = _extract_mcp_payload(res)
    assert payload["summary"]["canonical_concepts_count"] == 1
    assert payload["summary"]["cross_language_concepts_count"] == 1
    concept = payload["canonical_concepts"][0]
    assert concept["canonical_stem"] == "client"
    assert concept["cross_language"] is True
    assert payload["summary"]["concept_drifts_count"] == 1
    assert payload["drift_findings"][0]["code"] == "SL-CONCEPT-DRIFT"

    # 2. Serveur unifié read-only expose bien l'outil
    uni_srv = create_unified_server(profile="read-only")
    tool_names = {t.name for t in asyncio.run(uni_srv.list_tools())}
    assert "align_polyglot_concepts" in tool_names


def test_studio_portfolio_ontology_ui_and_human_review_endpoint(tmp_path: Path) -> None:
    java_repo, cs_repo = _create_polyglot_pair(tmp_path / "repos")
    # Renommer ClientDto en CustomerDto pour alignement automatique sans fichier de synonymes
    (cs_repo / "src" / "CustomerDto.cs").write_text(
        """namespace Crm;
public sealed class CustomerDto
{
    public string CustomerId { get; set; } = "";
    public string Email { get; set; } = "";
    public string LoyaltyPoints { get; set; } = "";
}
""",
        encoding="utf-8",
    )
    reports_root = tmp_path / "reports"
    sl_out = reports_root / "_portfolio" / "system"
    extract_system_landscape(
        [java_repo, cs_repo],
        output_dir=sl_out,
        formats=("json", "md"),
        discover=False,
    )

    app = create_studio_app(reports_dir=reports_root, allow_exec=False)
    client = TestClient(app)

    # 1. HTML contient les éléments UI ONTO-3 sans alert()
    home = client.get("/")
    assert home.status_code == 200
    for marker in ("si-ontology-box", "submitOntologyDecision", "/api/portfolio/ontology/decision"):
        assert marker in home.text
    assert "alert(" not in home.text.split("<script>")[1]

    # 2. GET /api/portfolio remonte domain_ontology et les KPIs
    pf = client.get("/api/portfolio").json()
    assert pf["kpis"]["canonical_concepts_total"] >= 1
    assert pf["kpis"]["concept_drifts_total"] >= 1
    sl_entry = pf["system_landscapes"][0]
    concept_id = sl_entry["domain_ontology"]["canonical_concepts"][0]["concept_id"]
    rel_json = sl_entry["rel_json"]

    # 3. Validation humaine -> VALIDATED persisté sur disque
    r_val = client.post(
        "/api/portfolio/ontology/decision",
        json={
            "rel_json": rel_json,
            "concept_id": concept_id,
            "decision": "validated",
            "reviewer": "Archi SI",
            "notes": "Confirmé avec équipe CRM",
        },
    )
    assert r_val.status_code == 200
    assert r_val.json()["concept"]["qualification"] == "VALIDATED"
    assert r_val.json()["concept"]["human_review"]["status"] == "validated"

    saved = json.loads((sl_out / "system-landscape.json").read_text(encoding="utf-8"))
    assert saved["domain_ontology"]["canonical_concepts"][0]["qualification"] == "VALIDATED"

    # 4. Contestation -> CONFLICT
    r_con = client.post(
        "/api/portfolio/ontology/decision",
        json={"rel_json": rel_json, "concept_id": concept_id, "decision": "contested"},
    )
    assert r_con.status_code == 200
    assert r_con.json()["concept"]["qualification"] == "CONFLICT"

    # 5. Path traversal bloqué en 403
    r_esc = client.post(
        "/api/portfolio/ontology/decision",
        json={"rel_json": "../secret.json", "concept_id": concept_id, "decision": "validated"},
    )
    assert r_esc.status_code == 403
