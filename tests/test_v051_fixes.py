"""Tests unitaires pour les correctifs v0.5.1 (slug ASCII + 1 DOCX specs, synthèse Kafka, résolution terrain)."""

from __future__ import annotations

import json
from pathlib import Path

from myarchitec.repo_mcp.kafka_flow import extract_kafka_flow, render_kafka_flow_html, render_kafka_flow_markdown
from myarchitec.repo_mcp.kafka_landscape import (
    build_kafka_landscape,
    build_landscape_topology_graph,
    render_landscape_dot,
    render_landscape_html,
    render_landscape_mermaid,
)
from myarchitec.repo_mcp.kafka_polyglot import extract_csharp_options_bindings
from myarchitec.repo_mcp.kafka_topics import (
    extract_java_producer_topics,
    extract_properties_groups,
    extract_properties_topics,
    extract_yaml_topics,
    resolve_code_topics,
)
from myarchitec.report_mcp.bootstrap import _slugify
from myarchitec.report_mcp.dossier import build_project_dossier
from myarchitec.report_mcp.spec_docx_generator import generate_spec_docx


def test_slugify_normalizes_french_accents() -> None:
    assert _slugify("Conformité (Backoffice VA)") == "conformite-backoffice-va"
    assert _slugify("Dédoublonnage Messages Kafka (Frontal Métier Péage)") == (
        "dedoublonnage-messages-kafka-frontal-metier-peage"
    )
    assert _slugify("Événement & Contrôle — À vérifier") == "evenement-controle-a-verifier"


def test_generate_spec_docx_uses_audit_slug_even_with_project_name(tmp_path: Path) -> None:
    audit_path = tmp_path / "audit-results.json"
    audit_path.write_text(
        json.dumps(
            {
                "schema_version": "1.2",
                "audit_id": "AUD-TEST",
                "metadata": {"project": "Dédoublonnage Messages Kafka", "project_slug": "dedoublonnage-kafka"},
                "summary": {"overall_maturity": {"score_0_100": 75.0, "level": "medium"}},
                "findings": [],
            }
        ),
        encoding="utf-8",
    )
    specs_dir = tmp_path / "specs"
    specs_dir.mkdir()
    (specs_dir / "01-project-overview.md").write_text("# Vue d'ensemble\n\n- **Date d'analyse** : `2026-12-21`\n", encoding="utf-8")
    (specs_dir / "02-functional-specifications.md").write_text("# Spécifications fonctionnelles\n\n## Domaines\n", encoding="utf-8")
    (specs_dir / "03-technical-specifications.md").write_text("# Spécifications techniques\n\n## Architecture\n", encoding="utf-8")

    r1 = generate_spec_docx(
        output_dir=specs_dir,
        project_name="Dédoublonnage Messages Kafka (Frontal Métier Péage)",
        audit_results_path=audit_path,
        generate_html=False,
    )
    r2 = generate_spec_docx(
        output_dir=specs_dir,
        project_name=None,
        audit_results_path=audit_path,
        generate_html=False,
    )
    assert r1["project_slug"] == "dedoublonnage-kafka"
    assert r2["project_slug"] == "dedoublonnage-kafka"
    assert r1["docx_path"] == r2["docx_path"]
    assert len(list(specs_dir.glob("*.docx"))) == 1


def test_properties_topic_prefix_and_listener_group_resolution() -> None:
    props = (
        "dmk.listeners[0].topicLecture=cof.peage.voie.tracabilite.tsp.brut\n"
        "dmk.listeners[0].topicEcriture=cof.peage.voie.tracabilite.tsp\n"
        "dmk.listeners[0].group=COF.PEAGE.DEDOUBLONNAGEDEV\n"
        "dmk.listeners[0].topicPrefix=ignored.prefix\n"
    )
    topics = extract_properties_topics(props, "src/main/resources/application.properties")
    topic_names = {e["details"]["topic"] for e in topics if "topic" in e["details"]}
    assert "cof.peage.voie.tracabilite.tsp.brut" in topic_names
    assert "cof.peage.voie.tracabilite.tsp" in topic_names
    assert "ignored.prefix" not in topic_names

    groups = extract_properties_groups(props, "src/main/resources/application.properties")
    assert any(g["details"].get("group") == "COF.PEAGE.DEDOUBLONNAGEDEV" for g in groups)

    java_code = """
import org.apache.kafka.clients.producer.ProducerRecord;
class Demo {
    void send(Listener listener) {
        new ProducerRecord<>(listener.getTopicEcriture(), "k", "v");
    }
}
"""
    prods = extract_java_producer_topics(java_code, "Demo", "src/main/java/Demo.java")
    assert len(prods) == 1
    assert prods[0]["details"].get("property_hint") == "topic-ecriture"

    combined = [*topics, *prods]
    resolve_code_topics(combined, lambda _: "svc")
    assert prods[0]["details"].get("topic") == "cof.peage.voie.tracabilite.tsp"


def test_appsettings_producer_topics_map_and_named_csharp_options() -> None:
    appsettings = json.dumps(
        {
            "Kafka": {
                "SortieConsumer": {"Topic": "asf.peage.acquisition.passagesortieva"},
                "ProducerTopics": {
                    "EntreeConforme": "asf.peage.backoffice.conformite.entree.conforme",
                    "SortieDLT": "asf.peage.backoffice.conformite.sortie.conforme.dlt",
                },
            }
        }
    )
    topics = extract_yaml_topics(appsettings, "WebApi/appsettings.json")
    names = {e["details"]["topic"] for e in topics if "topic" in e["details"]}
    assert "asf.peage.acquisition.passagesortieva" in names
    assert "asf.peage.backoffice.conformite.entree.conforme" in names
    assert "asf.peage.backoffice.conformite.sortie.conforme.dlt" in names

    cs_di = """
services
    .Configure<KafkaOptions>("sortie-consumer", builder.Configuration.GetSection("Kafka:SortieConsumer"))
    .Configure<TopicsOptions>(builder.Configuration.GetSection("Kafka:ProducerTopics"));
"""
    bindings = extract_csharp_options_bindings(cs_di, "DIExtensions", "Business/DIExtensions.cs")
    sections = {(b["details"]["options_type"], b["details"].get("section")) for b in bindings}
    assert ("KafkaOptions", "Kafka:SortieConsumer") in sections
    assert ("TopicsOptions", "Kafka:ProducerTopics") in sections


def test_kafka_flow_writes_md_and_html_synthesis(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src/main/java").mkdir(parents=True)
    (repo / "src/main/resources").mkdir(parents=True)
    (repo / "pom.xml").write_text("<project><artifactId>demo</artifactId></project>", encoding="utf-8")
    (repo / "src/main/resources/application.properties").write_text(
        "dmk.listeners[0].topicLecture=orders.raw\n"
        "dmk.listeners[0].topicEcriture=orders.clean\n"
        "dmk.listeners[0].group=orders-dedup-group\n",
        encoding="utf-8",
    )
    (repo / "src/main/java/App.java").write_text(
        "import org.apache.kafka.clients.producer.ProducerRecord;\n"
        "import org.springframework.kafka.listener.ContainerProperties;\n"
        "class App {\n"
        "  void run(Listener listener) {\n"
        "    new ContainerProperties(listener.getTopicLecture());\n"
        "    new ProducerRecord<>(listener.getTopicEcriture(), \"k\", \"v\");\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"
    graph = extract_kafka_flow(repo, output_dir=out, render_png=False, render_dot_file=True)
    assert (out / "kafka-flow.md").is_file()
    assert (out / "kafka-flow.html").is_file()
    md = render_kafka_flow_markdown(graph)
    html = render_kafka_flow_html(graph)
    assert "orders.raw" in md and "orders.clean" in md
    assert "orders.raw" in html and "https://cdn" not in html


def test_kafka_landscape_non_empty_for_config_only_topics() -> None:
    flow = {
        "has_kafka": True,
        "services": [
            {
                "name": "WebApi",
                "produces": [],
                "consumes": [],
                "configures": ["asf.peage.voie.passageentreeva"],
                "consumer_groups": [{"group": "va.conformite", "topics": []}],
                "unresolved": 0,
            }
        ],
        "topics": [
            {
                "name": "asf.peage.voie.passageentreeva",
                "producers": [],
                "consumers": [],
                "configured_by": ["WebApi"],
                "message_types": [],
            }
        ],
        "edges": [
            {
                "service": "WebApi",
                "topic": "asf.peage.voie.passageentreeva",
                "kind": "configures",
                "sites": ["WebApi/appsettings.json:57"],
            }
        ],
        "unresolved": [],
        "coverage": {"complete": True, "reasons": []},
    }
    landscape = build_kafka_landscape([("conformite", flow)])
    mmd = render_landscape_mermaid(landscape)
    dot = render_landscape_dot(landscape)
    tg = build_landscape_topology_graph(landscape)
    html = render_landscape_html(landscape)

    assert "asf.peage.voie.passageentreeva" in mmd
    assert "-.->|configure|" in mmd
    assert "asf.peage.voie.passageentreeva" in dot
    assert any(e["type"] == "CONFIGURES" for e in tg["edges"])
    assert "id=\"topo-svg\"" in html


def test_audit_docx_pedagogical_synthesis_and_deduplication(tmp_path: Path) -> None:
    from docx import Document
    from myarchitec.report_mcp.report_generator import generate_report

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "App.java").write_text("public class App {}\n", encoding="utf-8")
    ar = tmp_path / "audit-results.json"
    ar.write_text(
        json.dumps(
            {
                "schema_version": "1.2",
                "audit_id": "AUD-PED-001",
                "metadata": {
                    "project": "Démo Pédagogie",
                    "project_slug": "demo-pedagogie",
                    "repository": str(repo),
                    "audit_date": "2026-12-21",
                    "referential": "Référentiel test",
                    "referential_version": "1.3",
                },
                "summary": {
                    "overall_maturity": {
                        "score_0_100": 45.0,
                        "level": "medium",
                        "method": "weighted_requirements_v1.2",
                        "is_indicative": False,
                    },
                    "compliance_stats": {
                        "total": 2,
                        "compliant": 0,
                        "partially_compliant": 1,
                        "non_compliant": 1,
                        "not_verifiable": 0,
                        "not_applicable": 0,
                        "evaluable": 2,
                    },
                    "findings_by_severity": {"critical": 1, "high": 0, "medium": 0, "low": 0, "info": 0},
                    "not_verifiable_rate": 0.0,
                    "strengths": ["Socle modulaire propre."],
                },
                "inventory": {"languages": [{"name": "Java", "files": 1, "lines": 1}]},
                "compliance_matrix": [
                    {
                        "req_id": "STD-019",
                        "domain": "Sécurité & secrets",
                        "requirement": "Aucun secret en dur",
                        "status": "non_compliant",
                        "severity": "critical",
                        "confidence": "high",
                        "justification": "Clé privée présente.",
                        "finding_ids": ["F-001"],
                        "gate": "blocking_cat",
                        "tags": ["security"],
                    },
                    {
                        "req_id": "STD-023",
                        "domain": "Observabilité",
                        "requirement": "Métriques et traces",
                        "status": "partially_compliant",
                        "severity": "medium",
                        "confidence": "high",
                        "justification": "Métriques présentes sans traceId.",
                        "finding_ids": ["F-001"],
                        "gate": "recommended",
                        "tags": ["observability"],
                    },
                ],
                "findings": [
                    {
                        "finding_id": "F-001",
                        "title": "Clé privée exposée dans le dépôt",
                        "domain": "Sécurité & secrets",
                        "severity": "critical",
                        "confidence": "high",
                        "status": "non_compliant",
                        "related_requirements": ["STD-019"],
                        "observation": "Clé présente.",
                        "impact": "Compromission directe.",
                        "recommendation": "Révoquer et purger.",
                        "priority": "P0",
                        "acceptance_criteria": "0 clé dans Git.",
                        "origin": "auditor",
                        "proofs": [{"path": "App.java", "start_line": 1, "end_line": 1, "excerpt": "public class App {}"}],
                    }
                ],
                "risks": [
                    {
                        "risk_id": "R-001",
                        "description": "Compromission des accès via clé exposée.",
                        "likelihood": "high",
                        "impact": "high",
                        "level": "critical",
                        "related_findings": ["F-001"],
                    }
                ],
                "remediation_plan": [
                    {
                        "action_id": "ACT-001",
                        "priority": "P0",
                        "title": "Purger la clé privée",
                        "related_findings": ["F-001"],
                        "effort_estimate": {"min_days": 1.0, "max_days": 2.0, "is_estimate": True},
                        "acceptance_criteria": "0 clé dans Git.",
                        "is_quick_win": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "out"
    res = generate_report(ar, out, source_path=repo, formats=("docx",), skip_validation=True)
    doc = Document(res["generated_files"]["docx"])
    all_text = "\n".join(p.text for p in doc.paragraphs)
    all_tables_text = "\n".join(c.text for t in doc.tables for r in t.rows for c in r.cells)
    combined = all_text + "\n" + all_tables_text

    assert "Comité d'Architecture Technique" in combined
    assert "Guide de lecture" in combined
    assert "Non vérifiable ≠ Non conforme" in combined
    assert "NV:" not in combined
    assert "Sécurité applicative, secrets & chaîne logicielle" in all_text
    assert res["checks"]["docx"]["heading1_count"] == 12
    assert res["checks"]["docx"]["total_sections"] == 13
    # Individual findings use Heading 3 so TOC stays compact
    h2s = [p.text for p in doc.paragraphs if p.style and p.style.name == "Heading 2"]
    assert not any(h.startswith("F-001") for h in h2s)

