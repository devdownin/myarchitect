"""Tests ONTO-1 (filtre boilerplate + normalisation polyglotte) & ONTO-2 (alignement Java/C# + réparation AKM v2)."""

from __future__ import annotations

import json
from pathlib import Path

from myarchitec.common.domain_filter import (
    boilerplate_reason,
    filter_domain_symbols,
    is_framework_boilerplate,
    load_domain_synonyms,
    normalize_concept_stem,
)
from myarchitec.common.graph_models import GraphEdge, GraphEdgeKind, GraphNode, GraphNodeKind
from myarchitec.dat.models import FactQualification
from myarchitec.repo_mcp.concept_alignment import align_polyglot_concepts, compute_pair_similarity
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces
from myarchitec.repo_mcp.system_landscape import extract_system_landscape
from myarchitec.report_mcp.graph_builder import repair_graph_consistency


def test_onto1_boilerplate_filter_and_stem_normalization(tmp_path: Path) -> None:
    # Boilerplate détecté (Java, C#, migrations)
    assert is_framework_boilerplate("SecurityConfiguration", annotations=["@Configuration"])
    assert is_framework_boilerplate("ServiceCollectionExtensions")
    assert is_framework_boilerplate("AlarmeExploitationOptions")
    assert is_framework_boilerplate("OrderEntityConfig", bases=["IEntityTypeConfiguration<Order>"])
    assert is_framework_boilerplate("GlobalUsings")
    assert is_framework_boilerplate("CreateOrders", path="src/App/Migrations/20260101_CreateOrders.cs")
    assert boilerplate_reason("AppDbContext") is not None

    # Concepts métier conservés
    assert not is_framework_boilerplate("Order")
    assert not is_framework_boilerplate("PassageAcquisition")
    assert not is_framework_boilerplate("ParcoursRcst")
    assert not is_framework_boilerplate("InvoiceDto")

    kept, filtered = filter_domain_symbols(
        [
            {"symbol": "Order", "path": "src/Order.java"},
            {"symbol": "AppConfiguration", "path": "src/AppConfiguration.java"},
            {"symbol": "Passage", "path": "src/Passage.cs"},
        ]
    )
    assert [x["symbol"] for x in kept] == ["Order", "Passage"]
    assert filtered == 1

    # Normalisation polyglotte des radicaux
    assert normalize_concept_stem("OrderEntity") == "order"
    assert normalize_concept_stem("OrderDto") == "order"
    assert normalize_concept_stem("order_record") == "order"
    assert normalize_concept_stem("OrdersResponse") == "order"
    assert normalize_concept_stem("PassagePéageEvent") == "passage peage"
    assert normalize_concept_stem("PassagePeageDto") == "passage peage"
    assert normalize_concept_stem("ParcoursEntity") == "parcours"  # invariant 'parcours'
    assert normalize_concept_stem("Entity") == "entity"  # jamais vide

    # Synonymes YAML
    syn_file = tmp_path / "synonyms.yml"
    syn_file.write_text("client:\n  - customer\n  - acheteur\n", encoding="utf-8")
    syns = load_domain_synonyms(syn_file)
    assert normalize_concept_stem("CustomerDto", synonyms=syns) == "client"
    assert normalize_concept_stem("AcheteurEntity", synonyms=syns) == "client"


def test_onto1_spec_surfaces_annotates_data_models(tmp_path: Path) -> None:
    repo = tmp_path / "mini-java"
    (repo / "src" / "main" / "java" / "com" / "acme").mkdir(parents=True)
    (repo / "pom.xml").write_text("<project><artifactId>mini-java</artifactId></project>\n", encoding="utf-8")
    (repo / "src" / "main" / "java" / "com" / "acme" / "OrderEntity.java").write_text(
        """package com.acme;
import jakarta.persistence.Entity;
@Entity
public class OrderEntity {
    private String orderId;
    private String customerId;
}
""",
        encoding="utf-8",
    )
    res = extract_specification_surfaces(repo)
    assert "boilerplate_models_count" in res
    models = res["surfaces"]["data_models"]
    order_model = next(m for m in models if m["symbol"] == "OrderEntity")
    assert order_model["details"]["canonical_stem"] == "order"
    assert order_model["details"]["is_boilerplate"] is False


def _make_java_csharp_portfolio(root: Path) -> tuple[Path, Path]:
    java_repo = root / "orders-java"
    (java_repo / "src" / "main" / "java" / "com" / "acme").mkdir(parents=True)
    (java_repo / "src" / "main" / "resources").mkdir(parents=True)
    (java_repo / "pom.xml").write_text("<project><artifactId>orders-java</artifactId></project>\n", encoding="utf-8")
    (java_repo / "src" / "main" / "resources" / "application.yml").write_text(
        "spring:\n  application:\n    name: orders-java\n",
        encoding="utf-8",
    )
    (java_repo / "src" / "main" / "java" / "com" / "acme" / "OrderEntity.java").write_text(
        """package com.acme;
import java.math.BigDecimal;
import java.time.Instant;
public class OrderEntity {
    private String orderId;
    private String customerId;
    private BigDecimal amount;
    private Instant createdAt;
}
""",
        encoding="utf-8",
    )
    (java_repo / "src" / "main" / "java" / "com" / "acme" / "AppConfiguration.java").write_text(
        """package com.acme;
public class AppConfiguration {
    private String endpoint;
    private int timeout;
}
""",
        encoding="utf-8",
    )
    (java_repo / "src" / "main" / "java" / "com" / "acme" / "OrderProducer.java").write_text(
        """package com.acme;
import org.springframework.kafka.core.KafkaTemplate;
public class OrderProducer {
    private KafkaTemplate<String, OrderEntity> kafkaTemplate;
    public void send(OrderEntity evt) {
        kafkaTemplate.send("orders.events", evt);
    }
}
""",
        encoding="utf-8",
    )
    # Type non relié (faux positif potentiel sur 1 seul champ générique 'id')
    (java_repo / "src" / "main" / "java" / "com" / "acme" / "StatusReport.java").write_text(
        """package com.acme;
public class StatusReport {
    private String id;
    private String label;
}
""",
        encoding="utf-8",
    )

    cs_repo = root / "billing-csharp"
    (cs_repo / "src").mkdir(parents=True)
    (cs_repo / "Billing.csproj").write_text(
        "<Project Sdk=\"Microsoft.NET.Sdk\"><PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>\n",
        encoding="utf-8",
    )
    (cs_repo / "src" / "OrderDto.cs").write_text(
        """namespace Billing;
public sealed class OrderDto
{
    public string OrderId { get; set; } = "";
    public string CustomerId { get; set; } = "";
    public string Amount { get; set; } = ""; // Dérive intentionnelle : string vs BigDecimal (number)
    public DateTime CreatedAt { get; set; }
}
""",
        encoding="utf-8",
    )
    (cs_repo / "src" / "ServiceCollectionExtensions.cs").write_text(
        """namespace Billing;
public sealed class ServiceCollectionExtensions
{
    public string Endpoint { get; set; } = "";
    public int Timeout { get; set; }
}
""",
        encoding="utf-8",
    )
    (cs_repo / "src" / "OrderConsumer.cs").write_text(
        """namespace Billing;
using Confluent.Kafka;
public class OrderConsumer
{
    public void Run(IConsumer<string, OrderDto> consumer)
    {
        consumer.Subscribe("orders.events");
    }
}
""",
        encoding="utf-8",
    )
    (cs_repo / "src" / "StatusSummary.cs").write_text(
        """namespace Billing;
public sealed class StatusSummary
{
    public string Id { get; set; } = "";
    public int Count { get; set; }
}
""",
        encoding="utf-8",
    )
    return java_repo, cs_repo


def test_onto2_polyglot_alignment_drift_and_system_landscape(tmp_path: Path) -> None:
    portfolio_dir = tmp_path / "portfolio"
    java_repo, cs_repo = _make_java_csharp_portfolio(portfolio_dir)
    out_dir = tmp_path / "out"

    # 1. Test direct de align_polyglot_concepts avec canal Kafka explicite
    onto = align_polyglot_concepts(
        {"orders-java": [java_repo], "billing-csharp": [cs_repo]},
        edges=[{"source": "orders-java", "target": "billing-csharp", "kind": "kafka", "detail": "topic:orders.events", "evidence": ["OrderProducer.java:6"]}],
        kafka_data={
            "topics": [
                {
                    "name": "orders.events",
                    "message_types": ["OrderEntity", "OrderDto"],
                    "producers": [{"repository": "orders-java", "message_types": ["OrderEntity"]}],
                    "consumers": [{"repository": "billing-csharp", "message_types": ["OrderDto"]}],
                }
            ]
        },
    )
    assert onto["summary"]["boilerplate_filtered_count"] >= 2
    assert onto["summary"]["canonical_concepts_count"] == 1
    assert onto["summary"]["cross_language_concepts_count"] == 1

    concept = onto["canonical_concepts"][0]
    assert concept["canonical_stem"] == "order"
    assert concept["qualification"] == "INFERRED"
    assert concept["cross_language"] is True
    assert set(concept["languages"]) == {"csharp", "java"}
    assert set(concept["applications"]) == {"billing-csharp", "orders-java"}
    assert "orderid" in concept["shared_fields"]
    assert "customerid" in concept["shared_fields"]
    assert "topic:orders.events" in concept["shared_channels"]

    # Détection SL-CONCEPT-DRIFT sur amount (number vs string)
    assert len(concept["field_divergences"]) == 1
    assert concept["field_divergences"][0]["field"] == "amount"
    assert len(onto["drift_findings"]) == 1
    assert onto["drift_findings"][0]["code"] == "SL-CONCEPT-DRIFT"

    # Relations sémantiques induites
    rel_kinds = {r["relation"] for r in onto["semantic_relations"]}
    assert {"publishes_concept", "consumes_concept", "triggers"} <= rel_kinds

    # 2. Intégration complète dans extract_system_landscape (JSON, MD, HTML)
    sl = extract_system_landscape(
        [java_repo, cs_repo],
        output_dir=out_dir,
        formats=("json", "md", "mmd", "html"),
        discover=False,
    )
    assert sl["summary"]["canonical_concepts_count"] >= 1
    assert sl["summary"]["cross_language_concepts_count"] >= 1
    assert sl["summary"]["boilerplate_filtered_count"] >= 2
    assert any(f["code"] == "SL-CONCEPT-DRIFT" for f in sl["findings"])

    sl_json = json.loads((out_dir / "system-landscape.json").read_text(encoding="utf-8"))
    assert "domain_ontology" in sl_json
    assert len(sl_json["domain_ontology"]["canonical_concepts"]) >= 1

    sl_md = (out_dir / "system-landscape.md").read_text(encoding="utf-8")
    assert "## Ontologie métier & concepts partagés" in sl_md
    assert "SL-CONCEPT-DRIFT" in sl_md

    sl_html = (out_dir / "system-landscape.html").read_text(encoding="utf-8")
    assert "Ontologie métier &amp; concepts partagés" in sl_html


def test_onto2_anti_false_positive_guard() -> None:
    from myarchitec.repo_mcp.concept_alignment import ConceptCandidate

    a = ConceptCandidate(
        app="app-a",
        language="java",
        name="UserProfile",
        path="UserProfile.java",
        line=1,
        evidence="UserProfile.java:1",
        stem="user profile",
        tokens=frozenset({"user", "profile"}),
        field_keys=frozenset({"id", "avatar"}),
        field_types={"id": "string", "avatar": "string"},
        channels=frozenset(),
    )
    b = ConceptCandidate(
        app="app-b",
        language="csharp",
        name="UserSettings",
        path="UserSettings.cs",
        line=1,
        evidence="UserSettings.cs:1",
        stem="user",
        tokens=frozenset({"user"}),
        field_keys=frozenset({"id", "theme"}),
        field_types={"id": "string", "theme": "string"},
        channels=frozenset(),
    )
    score, bd = compute_pair_similarity(a, b)
    assert bd["schema"] == 0.0
    assert score <= 0.45  # Plafonné sous le seuil d'alignement (0.72)


def test_onto2_repair_graph_consistency_prunes_redundant_and_breaks_cycles() -> None:
    nodes = {
        "app:a": GraphNode(id="app:a", kind=GraphNodeKind.APPLICATION, label="App A"),
        "comp:c1": GraphNode(id="comp:c1", kind=GraphNodeKind.COMPONENT, label="Comp 1"),
        "comp:c2": GraphNode(id="comp:c2", kind=GraphNodeKind.COMPONENT, label="Comp 2"),
        "ent:1": GraphNode(id="ent:1", kind=GraphNodeKind.DATA_ENTITY, label="OrderEntity"),
        "ent:2": GraphNode(id="ent:2", kind=GraphNodeKind.DATA_ENTITY, label="OrderDto"),
        "store:pg": GraphNode(id="store:pg", kind=GraphNodeKind.DATA_STORE, label="PostgreSQL"),
    }
    edges = [
        # Auto-boucle à supprimer
        GraphEdge(source_id="comp:c1", target_id="comp:c1", kind=GraphEdgeKind.DEPENDS_ON, qualification=FactQualification.INFERRED),
        # Doublon exact à fusionner
        GraphEdge(source_id="ent:1", target_id="store:pg", kind=GraphEdgeKind.STORED_IN, qualification=FactQualification.DECLARED, evidence_refs=["a:1"]),
        GraphEdge(source_id="ent:1", target_id="store:pg", kind=GraphEdgeKind.STORED_IN, qualification=FactQualification.DECLARED, evidence_refs=["b:2"]),
        # DEPENDS_ON générique redondant avec STORED_IN
        GraphEdge(source_id="ent:1", target_id="store:pg", kind=GraphEdgeKind.DEPENDS_ON, qualification=FactQualification.INFERRED),
        # Cycle taxonomique CONTAINS : c1 -> c2 -> c1
        GraphEdge(source_id="comp:c1", target_id="comp:c2", kind=GraphEdgeKind.CONTAINS, qualification=FactQualification.INFERRED),
        GraphEdge(source_id="comp:c2", target_id="comp:c1", kind=GraphEdgeKind.CONTAINS, qualification=FactQualification.INFERRED),
    ]
    warnings: list[str] = []
    repaired, stats = repair_graph_consistency(nodes, edges, warnings)

    assert stats["removed_self_loops"] == 1
    assert stats["deduped_edges"] == 1
    assert stats["pruned_redundant_depends_on"] == 1
    assert stats["broken_taxonomy_cycles"] == 1
    assert stats["duplicate_entity_stems"] == 1

    assert len(repaired) == 2  # STORED_IN (fusionné) + CONTAINS c1->c2
    stored = next(e for e in repaired if e.kind == GraphEdgeKind.STORED_IN)
    assert stored.evidence_refs == ["a:1", "b:2"]
    assert any("Cycle taxonomique CONTAINS rompu" in w for w in warnings)
    assert any("Entités potentiellement dupliquées sur le radical 'order'" in w for w in warnings)
