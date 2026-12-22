"""Tests Kafka Topology v2.1 : method_links, partition keys, serializers, CONSUMER_GROUP nodes, fusion cluster & SVG HTML."""

from __future__ import annotations

import json
from pathlib import Path

from myarchitec.cli import main as cli_main
from myarchitec.repo_mcp.kafka_flow import (
    build_kafka_flow,
    extract_kafka_flow,
    render_mermaid,
    trace_topic,
)
from myarchitec.repo_mcp.kafka_landscape import (
    build_kafka_landscape,
    enrich_landscape_with_cluster,
    render_landscape_html,
    trace_landscape_topic,
)
from myarchitec.repo_mcp.kafka_topics import extract_java_producer_topics, extract_kafka_serialization


def test_method_level_trace_avoids_false_cartesian_product(tmp_path: Path) -> None:
    """Un service consommant 2 topics et produisant 2 topics dans 2 méthodes distinctes ne croise pas les flux."""
    repo = tmp_path / "inventory-svc"
    (repo / "src" / "main" / "java" / "com" / "acme").mkdir(parents=True)
    (repo / "pom.xml").write_text("<project><artifactId>inventory-svc</artifactId></project>", encoding="utf-8")
    (repo / "src" / "main" / "java" / "com" / "acme" / "InventoryHandler.java").write_text(
        """package com.acme;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.kafka.core.KafkaTemplate;
import io.confluent.kafka.serializers.KafkaAvroSerializer;

public class InventoryHandler {
    private KafkaTemplate<String, String> kafkaTemplate;

    @KafkaListener(topics = "orders.created", groupId = "inventory-cg")
    public void onOrderCreated(String payload) {
        kafkaTemplate.send("stock.reserved", "order-1", payload);
    }

    @KafkaListener(topics = "payments.failed", groupId = "inventory-cg")
    public void onPaymentFailed(String payload) {
        kafkaTemplate.send("stock.released", payload);
    }
}
""",
        encoding="utf-8",
    )

    flow = extract_kafka_flow(repo, trace="orders.created")
    assert len(flow["method_links"]) == 2
    assert {(m["from_topic"], m["to_topic"], m["qualification"]) for m in flow["method_links"]} == {
        ("orders.created", "stock.reserved", "OBSERVED"),
        ("payments.failed", "stock.released", "OBSERVED"),
    }

    # Trace de orders.created : UNIQUEMENT stock.reserved (PAS stock.released !)
    tr_order = flow["trace"]
    assert tr_order["final_destinations"] == ["stock.reserved"]
    assert tr_order["paths"][0]["hops"][-1]["link_qualification"] == "OBSERVED"

    # Trace de payments.failed : UNIQUEMENT stock.released (PAS stock.reserved !)
    tr_fail = trace_topic(flow, "payments.failed")
    assert tr_fail["final_destinations"] == ["stock.released"]

    # Sérialiseurs & clés de partitionnement détectés
    svc = flow["services"][0]
    assert "Avro" in svc["serializers"]
    topics_by_name = {t["name"]: t for t in flow["topics"]}
    assert topics_by_name["stock.reserved"].get("partition_keys") == ['"order-1"']
    assert topics_by_name["stock.reserved"].get("missing_partition_key") is not True
    assert topics_by_name["stock.released"].get("missing_partition_key") is True


def test_partition_key_extraction_and_serializers() -> None:
    java_src = """
import org.springframework.kafka.core.KafkaTemplate;
import org.apache.kafka.clients.producer.ProducerRecord;
import org.springframework.kafka.support.serializer.JsonSerializer;
class Pub {
    KafkaTemplate<String, String> kafkaTemplate;
    void publish(String id, String body) {
        kafkaTemplate.send("t.with.key", id, body);
        kafkaTemplate.send("t.no.key", body);
        kafkaTemplate.send("t.null.key", null, body);
        new ProducerRecord<>("t.rec.key", id, body);
    }
}
"""
    entries = extract_java_producer_topics(java_src, "Pub", "Pub.java")
    by_topic = {e["details"]["topic"]: e for e in entries}
    assert by_topic["t.with.key"]["has_partition_key"] is True
    assert by_topic["t.with.key"]["partition_key"] == "id"
    assert by_topic["t.with.key"]["enclosing_method"] == "publish"
    assert by_topic["t.no.key"]["has_partition_key"] is False
    assert by_topic["t.null.key"]["has_partition_key"] is False
    assert by_topic["t.rec.key"]["has_partition_key"] is True
    assert "JSON" in extract_kafka_serialization(java_src)


def test_topology_graph_consumer_group_nodes_and_mermaid_groups() -> None:
    events = [
        {"kind": "kafka_producer", "service": "order-svc", "path": "A.java", "start_line": 1, "details": {"topic": "orders.created", "has_partition_key": False}},
        {"kind": "kafka_consumer", "service": "billing-svc", "path": "B.java", "start_line": 1, "details": {"topic": "orders.created", "group": "billing-cg"}},
    ]
    flow = build_kafka_flow(events, {})
    tg = flow["topology_graph"]
    node_types = {n["id"]: n["type"] for n in tg["nodes"]}
    assert node_types["app:order-svc"] == "APPLICATION"
    assert node_types["app:billing-svc"] == "APPLICATION"
    assert node_types["group:billing-cg"] == "CONSUMER_GROUP"
    assert node_types["topic:orders.created"] == "TOPIC"

    edge_triples = {(e["source"], e["type"], e["target"]) for e in tg["edges"]}
    assert ("app:order-svc", "PRODUCES", "topic:orders.created") in edge_triples
    assert ("app:billing-svc", "DEPLOYS", "group:billing-cg") in edge_triples
    assert ("topic:orders.created", "CONSUMES", "group:billing-cg") in edge_triples

    mmd_groups = render_mermaid(flow, group="groups")
    assert "DEPLOYS" in mmd_groups
    assert "CONSUMES" in mmd_groups
    assert "billing-cg [CG]" in mmd_groups


def test_cluster_hybrid_enrichment_and_interactive_svg_html(tmp_path: Path) -> None:
    flow_a = build_kafka_flow(
        [
            {"kind": "kafka_producer", "service": "order-svc", "path": "O.java", "start_line": 1, "details": {"topic": "orders.created", "has_partition_key": False}},
        ],
        {},
    )
    flow_b = build_kafka_flow(
        [
            {"kind": "kafka_consumer", "service": "billing-svc", "path": "B.java", "start_line": 1, "details": {"topic": "orders.created", "group": "billing-cg"}},
            {"kind": "kafka_producer", "service": "billing-svc", "path": "B.java", "start_line": 2, "details": {"topic": "invoices.issued", "has_partition_key": True, "partition_key": "invId"}},
        ],
        {},
    )
    flow_legacy = build_kafka_flow(
        [
            {"kind": "kafka_consumer", "service": "pricing-old", "path": "P.java", "start_line": 1, "details": {"topic": "legacy.prices", "group": "pricing-old-cg"}},
        ],
        {},
    )
    landscape = build_kafka_landscape([("repo-a", flow_a), ("repo-b", flow_b), ("repo-legacy", flow_legacy)])
    assert any(f["code"] == "KL-MISSING-PARTITION-KEY" and f["subject"] == "orders.created" for f in landscape["findings"])

    snapshot = {
        "topics": [
            {"name": "orders.created", "partitions": 12, "replication_factor": 3, "message_count": 42000},
            {"name": "invoices.issued", "partitions": 6, "replication_factor": 3, "message_count": 15000},
            {"name": "audit.external", "partitions": 3, "replication_factor": 3, "message_count": 900},
        ],
        "consumer_groups": [
            {"group": "billing-cg", "topics": [{"topic": "orders.created", "lag": 25000, "committed_offsets": 17000}]},
        ],
    }
    enrich_landscape_with_cluster(landscape, snapshot, high_lag_threshold=10_000)

    assert landscape["cluster_enriched"] is True
    orders_t = next(t for t in landscape["topics"] if t["name"] == "orders.created")
    assert orders_t["runtime"] == {"observed": True, "partitions": 12, "replication_factor": 3, "message_count": 42000}

    obs_edge = next(
        e for e in landscape["topology_graph"]["edges"]
        if e["type"] == "CONSUMES" and e["source"] == "topic:orders.created" and e["target"] == "group:billing-cg"
    )
    assert obs_edge["qualification"] == "OBSERVED"
    assert obs_edge["lag"] == 25000

    codes = {f["code"] for f in landscape["findings"]}
    assert {"KL-UNLINKED-APPLICATION", "KL-BROKER-ONLY-TOPIC", "KL-HIGH-LAG"} <= codes

    # Vérifier le graphe SVG interactif offline dans kafka-landscape.html
    html_doc = render_landscape_html(landscape)
    assert 'id="topo-svg"' in html_doc
    assert "window.__KAFKA_TOPOLOGY__" in html_doc
    assert 'id="node-inspector"' in html_doc
    assert 'id="zoom-in"' in html_doc

    # Vérifier trace multi-dépôts
    tr = trace_landscape_topic(landscape, "orders.created")
    assert tr["final_destinations"] == ["invoices.issued"]

    # Vérifier CLI --cluster-snapshot et --group groups
    snap_file = tmp_path / "cluster.json"
    snap_file.write_text(json.dumps(snapshot), encoding="utf-8")
    repo_dir = tmp_path / "r1"
    (repo_dir / "src" / "main" / "java").mkdir(parents=True)
    (repo_dir / "pom.xml").write_text("<project><artifactId>r1</artifactId></project>", encoding="utf-8")
    (repo_dir / "src" / "main" / "java" / "A.java").write_text(
        'import org.springframework.kafka.annotation.KafkaListener;\nclass A { @KafkaListener(topics="orders.created", groupId="billing-cg") void f(String s){} }\n',
        encoding="utf-8",
    )
    rc_flow = cli_main(["kafka-flow", str(repo_dir), "--out", str(tmp_path / "out_f"), "--group", "groups"])
    assert rc_flow == 0
    rc_land = cli_main([
        "kafka-landscape", str(repo_dir), "--no-discover",
        "--cluster-snapshot", str(snap_file),
        "--out", str(tmp_path / "out_l"), "--format", "json,html",
    ])
    assert rc_land == 0
    land_json = json.loads((tmp_path / "out_l" / "kafka-landscape.json").read_text(encoding="utf-8"))
    assert land_json["cluster_enriched"] is True
