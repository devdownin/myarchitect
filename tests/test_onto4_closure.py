"""Tests unitaires et d'intégration pour ONTO-4 (synonymes YAML, arbitrage IA bande grise, Studio, Dossier d'Application, RAG & MCP)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from myarchitec.application_dossier import generate_application_dossiers
from myarchitec.common.domain_filter import (
    DOMAIN_SYNONYMS_FILENAME,
    load_domain_synonyms,
    save_domain_synonym,
)
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.rag_export import export_rag_corpus
from myarchitec.repo_mcp.ontology_arbitration import (
    build_ontology_arbitration_brief,
    record_ontology_arbitrations,
)
from myarchitec.repo_mcp.system_landscape import extract_system_landscape
from myarchitec.report_mcp.studio_gallery import apply_ontology_review_decision
from myarchitec.unified_mcp.server import create_unified_server
from myarchitec.web_ui import create_studio_app


def _make_polyglot_repos(base: Path) -> tuple[Path, Path]:
    java_repo = base / "peage-java"
    (java_repo / "src" / "main" / "java" / "com" / "acme").mkdir(parents=True)
    (java_repo / "pom.xml").write_text(
        "<project><artifactId>peage-java</artifactId><dependencies><dependency><artifactId>spring-kafka</artifactId></dependency></dependencies></project>\n",
        encoding="utf-8",
    )
    (java_repo / "src" / "main" / "java" / "com" / "acme" / "TrajetEntity.java").write_text(
        "package com.acme;\n"
        "public class TrajetEntity {\n"
        "    private Long trajetId;\n"
        "    private String badgeId;\n"
        "    private String gareEntree;\n"
        "    private String gareSortie;\n"
        "    private Integer montantCentimes;\n"
        "}\n",
        encoding="utf-8",
    )
    (java_repo / "src" / "main" / "java" / "com" / "acme" / "TrajetProducer.java").write_text(
        "package com.acme;\n"
        "public class TrajetProducer {\n"
        "    public void publish(TrajetEntity payload) {\n"
        '        kafkaTemplate.send("peage.parcours", payload);\n'
        "    }\n"
        "}\n",
        encoding="utf-8",
    )

    cs_repo = base / "parcours-dotnet"
    (cs_repo / "Models").mkdir(parents=True)
    (cs_repo / "Parcours.csproj").write_text(
        '<Project Sdk="Microsoft.NET.Sdk.Web"><ItemGroup><PackageReference Include="Confluent.Kafka" Version="2.5.0" /></ItemGroup></Project>\n',
        encoding="utf-8",
    )
    (cs_repo / "Models" / "ParcoursDto.cs").write_text(
        "namespace Parcours.Models;\n"
        "public class ParcoursDto {\n"
        "    public long TrajetId { get; set; }\n"
        "    public string BadgeId { get; set; }\n"
        "    public string GareEntree { get; set; }\n"
        "    public string GareSortie { get; set; }\n"
        "    public string MontantCentimes { get; set; }\n"
        "}\n",
        encoding="utf-8",
    )
    (cs_repo / "Consumer.cs").write_text(
        "using Confluent.Kafka;\n"
        "public class ParcoursConsumer {\n"
        '    public void Run() { consumer.Subscribe("peage.parcours"); }\n'
        "}\n",
        encoding="utf-8",
    )
    return java_repo, cs_repo


def test_save_and_auto_load_domain_synonyms(tmp_path: Path) -> None:
    syn_file = tmp_path / DOMAIN_SYNONYMS_FILENAME
    saved = save_domain_synonym(syn_file, "parcours", ["trajet", "contexte parcours"])
    assert saved == {"parcours": ["contexte parcours", "trajet"]}
    loaded = load_domain_synonyms(syn_file)
    assert loaded["trajet"] == "parcours"
    assert loaded["contexte parcours"] == "parcours"

    # Fusion idempotente avec un nouvel alias
    saved2 = save_domain_synonym(syn_file, "parcours", ["trajet", "itineraire"])
    assert saved2["parcours"] == ["contexte parcours", "itineraire", "trajet"]

    # Auto-détection dans system_landscape grâce à domain_synonyms.yml dans le dossier parent
    repos_root = tmp_path / "repos"
    _make_polyglot_repos(repos_root)
    save_domain_synonym(repos_root / DOMAIN_SYNONYMS_FILENAME, "parcours", ["trajet"])
    sl_out = tmp_path / "sl_out"
    res = extract_system_landscape([str(repos_root)], output_dir=sl_out, formats=["json"])
    concepts = res["domain_ontology"]["canonical_concepts"]
    assert any(c["canonical_stem"] == "parcours" and c["cross_language"] for c in concepts)


def test_ontology_arbitration_brief_and_record_proposed_only(tmp_path: Path) -> None:
    repos_root = tmp_path / "repos"
    java_repo, cs_repo = _make_polyglot_repos(repos_root)
    sl_file = tmp_path / "system-landscape.json"
    sl_file.write_text(
        json.dumps(
            {
                "applications": [
                    {"name": "peage-java", "path": str(java_repo)},
                    {"name": "parcours-dotnet", "path": str(cs_repo)},
                ],
                "domain_ontology": {
                    "summary": {"canonical_concepts_count": 0, "ambiguous_candidates_count": 1},
                    "canonical_concepts": [],
                    "ambiguous_candidates": [
                        {
                            "pair_id": "AMB-001",
                            "score": 0.54,
                            "left": {
                                "app": "peage-java",
                                "language": "java",
                                "name": "TrajetEntity",
                                "evidence": "src/main/java/com/acme/TrajetEntity.java:2",
                            },
                            "right": {
                                "app": "parcours-dotnet",
                                "language": "csharp",
                                "name": "ParcoursDto",
                                "evidence": "Models/ParcoursDto.cs:2",
                            },
                            "shared_fields": ["badgeid", "gareentree", "garesortie"],
                            "shared_channels": [],
                        }
                    ],
                    "drift_findings": [],
                },
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    brief = build_ontology_arbitration_brief(sl_file, repos_root=repos_root)
    assert brief["pending_pairs_count"] == 1
    p0 = brief["pairs"][0]
    assert p0["pair_id"] == "AMB-001"
    assert "TrajetEntity" in p0["left"]["source_slice"]
    assert "ParcoursDto" in p0["right"]["source_slice"]

    # Enregistrement de la proposition IA -> status == "proposed" (jamais auto-validé)
    rec = record_ontology_arbitrations(
        sl_file,
        decisions=[
            {
                "pair_id": "AMB-001",
                "verdict": "SAME_CONCEPT",
                "canonical_name": "Parcours",
                "rationale": "Mêmes champs métier (badgeId, gareEntree, gareSortie) échangés sur le domaine péage.",
                "confidence": "high",
                "challenger_verdict": "stands",
            },
            {"pair_id": "AMB-999", "verdict": "SAME_CONCEPT", "rationale": "Inexistant"},
            {"pair_id": "AMB-001", "verdict": "INVALID_VERDICT", "rationale": "Invalide"},
        ],
        model="gemini-pro",
        challenger_model="claude-sonnet",
    )
    assert rec["recorded_count"] == 1
    assert rec["rejected_count"] == 2

    updated = json.loads(sl_file.read_text(encoding="utf-8"))
    assert updated["domain_ontology"]["canonical_concepts"] == []
    prop = updated["domain_ontology"]["ambiguous_candidates"][0]["ai_proposal"]
    assert prop["status"] == "proposed"
    assert prop["verdict"] == "SAME_CONCEPT"
    assert prop["challenger_verdict"] == "stands"

    # Garde anti-secret
    with pytest.raises(AuditError) as exc_info:
        record_ontology_arbitrations(
            sl_file,
            decisions=[
                {
                    "pair_id": "AMB-001",
                    "verdict": "SAME_CONCEPT",
                    "rationale": "Fuite ghp_" + "B" * 36,
                    "confidence": "high",
                }
            ],
        )
    assert exc_info.value.code == ErrorCode.SECRET_EXPOSURE_BLOCKED


def test_studio_promote_ambiguous_pair_and_persist_synonym(tmp_path: Path) -> None:
    reports_root = tmp_path / "reports"
    sl_dir = reports_root / "si-peage"
    sl_dir.mkdir(parents=True)
    sl_file = sl_dir / "system-landscape.json"
    sl_file.write_text(
        json.dumps(
            {
                "summary": {"applications_count": 2},
                "domain_ontology": {
                    "summary": {"canonical_concepts_count": 0, "ambiguous_candidates_count": 1},
                    "canonical_concepts": [],
                    "ambiguous_candidates": [
                        {
                            "pair_id": "AMB-001",
                            "score": 0.56,
                            "left": {"app": "peage-java", "language": "java", "name": "TrajetEntity", "evidence": "TrajetEntity.java:1"},
                            "right": {"app": "parcours-dotnet", "language": "csharp", "name": "ParcoursDto", "evidence": "ParcoursDto.cs:1"},
                            "shared_fields": ["badgeid", "gareentree"],
                            "shared_channels": [],
                            "ai_proposal": {"status": "proposed", "verdict": "SAME_CONCEPT", "canonical_name": "Parcours", "rationale": "Identiques"},
                        }
                    ],
                    "drift_findings": [],
                },
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    app = create_studio_app(reports_dir=reports_root)
    client = TestClient(app)

    resp = client.post(
        "/api/portfolio/ontology/decision",
        json={
            "rel_json": "si-peage/system-landscape.json",
            "pair_id": "AMB-001",
            "decision": "validated",
            "reviewer": "Architecte SI",
            "save_synonym": True,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["concept"]["concept_id"] == "CONCEPT-001"
    assert body["concept"]["qualification"] == "VALIDATED"
    assert body["concept"]["canonical_name"] == "Parcours"
    assert body["synonyms_count"] >= 2

    syn_file = sl_dir / DOMAIN_SYNONYMS_FILENAME
    assert syn_file.is_file()
    loaded = load_domain_synonyms(syn_file)
    assert loaded.get("trajet") == "parcours"

    # Vérifie que la paire ambiguë a été promue et retirée de ambiguous_candidates
    sl_after = json.loads(sl_file.read_text(encoding="utf-8"))
    assert len(sl_after["domain_ontology"]["canonical_concepts"]) == 1
    assert len(sl_after["domain_ontology"]["ambiguous_candidates"]) == 0

    # Vérifie aussi apply_ontology_review_decision sur contestation
    sl_after["domain_ontology"]["ambiguous_candidates"].append(
        {"pair_id": "AMB-002", "score": 0.49, "left": {"app": "a", "name": "Foo"}, "right": {"app": "b", "name": "Bar"}}
    )
    sl_file.write_text(json.dumps(sl_after, indent=2), encoding="utf-8")
    res_contest = apply_ontology_review_decision(sl_file, pair_id="AMB-002", decision="contested", reviewer="Lead")
    assert res_contest["concept"]["review_status"] == "contested"


def test_application_dossier_and_rag_export_ontology_and_arch_diff(tmp_path: Path) -> None:
    repos_root = tmp_path / "suite"
    _make_polyglot_repos(repos_root)
    (repos_root / "myarchitec.applications.yml").write_text(
        "applications:\n  PeageSuite:\n    - peage-java\n    - parcours-dotnet\n",
        encoding="utf-8",
    )
    save_domain_synonym(repos_root / DOMAIN_SYNONYMS_FILENAME, "parcours", ["trajet"])
    out_dir = tmp_path / "dossier_out"

    dossier_res = generate_application_dossiers(repos_root, out_dir)
    assert dossier_res["applications"], "L'application polyglotte reliée par Kafka doit produire un dossier"
    app_entry = dossier_res["applications"][0]
    app_json = json.loads(Path(app_entry["files"]["json"]).read_text(encoding="utf-8"))
    app_md = Path(app_entry["files"]["md"]).read_text(encoding="utf-8")

    assert "domain_ontology" in app_json
    assert any(c["canonical_stem"] == "parcours" for c in app_json["domain_ontology"]["canonical_concepts"])
    assert "Concepts métier partagés & dérives" in app_md
    assert "SL-CONCEPT-DRIFT" in app_md

    # Ajouter aussi arch-diff.md et system-landscape.md pour vérifier la classification RAG
    (out_dir / "arch-diff.md").write_text("# Diff d'architecture\n\nEvolution test.\n", encoding="utf-8")
    (out_dir / "system-landscape.md").write_text("# Paysage système\n\nVue SI.\n", encoding="utf-8")

    rag_res = export_rag_corpus(
        out_dir,
        output_dir=tmp_path / "rag_out",
        component_id="peage-suite",
        system="peage",
        owner="team-peage",
    )
    doc_types = {d["source_file"]: d["doc_type"] for d in rag_res["documents"]}
    assert doc_types.get("domain-ontology.md") == "ONTOLOGY"
    assert doc_types.get("arch-diff.md") == "ARCH_DIFF"
    assert doc_types.get("system-landscape.md") == "SYSTEM_LANDSCAPE"
    onto_rag = (tmp_path / "rag_out" / "peage-suite" / "domain-ontology.md").read_text(encoding="utf-8")
    assert 'argos_doc_type: "ONTOLOGY"' in onto_rag
    assert "Parcours" in onto_rag


def test_onto4_mcp_tools_profiles() -> None:
    strict_srv = create_unified_server(profile="strict-read-only")
    strict_names = {t.name for t in asyncio.run(strict_srv.list_tools())}
    assert "get_ontology_arbitration_brief" in strict_names
    assert "record_ontology_arbitrations" not in strict_names

    full_srv = create_unified_server(profile="full")
    full_names = {t.name for t in asyncio.run(full_srv.list_tools())}
    assert "get_ontology_arbitration_brief" in full_names
    assert "record_ontology_arbitrations" in full_names
    assert "diff_architecture_runs" in full_names
