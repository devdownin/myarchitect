"""Tests complets pour Kafka Topology v2 (YAML multi-profils, trace multi-sauts, rôles, orphelins, contrats, DOT)."""

from __future__ import annotations

from pathlib import Path

from myarchitec.cli import main as cli_main
from myarchitec.repo_mcp.kafka_flow import (
    asyncapi_message_names,
    build_kafka_flow,
    classify_topic_role,
    extract_kafka_flow,
    proto_message_names,
    render_dot,
    render_mermaid,
    trace_topic,
)
from myarchitec.repo_mcp.kafka_landscape import (
    build_kafka_landscape,
    render_landscape_dot,
    render_landscape_html,
    trace_landscape_topic,
    write_landscape,
)
from myarchitec.repo_mcp.kafka_topics import extract_yaml_groups, extract_yaml_topics


def test_spring_multidoc_yaml_profiles_composite_interpolation_and_dummy_filtering() -> None:
    yml = """
shop:
  kafka:
    consumer:
      reindex:
        group-id-base: catalog-reindex-group-v1
    topics:
      orders-topic: CHANGE_ME
      base-prefix: prod-orders
---
spring:
  config:
    activate:
      on-profile: [qa]
shop:
  kafka:
    consumer:
      reindex:
        group-id: "qa-${shop.kafka.consumer.reindex.group-id-base}"
    topics:
      orders-topic: "${shop.kafka.topics.base-prefix}.created"
---
spring:
  config:
    activate:
      on-profile: [prod]
shop:
  kafka:
    consumer:
      reindex:
        group-id: "prod-${shop.kafka.consumer.reindex.group-id-base}"
"""
    qa_groups = extract_yaml_groups(yml, "application.yml", profile="qa")
    assert [g["details"]["group"] for g in qa_groups] == ["qa-catalog-reindex-group-v1"]

    prod_groups = extract_yaml_groups(yml, "application.yml", profile="prod")
    assert [g["details"]["group"] for g in prod_groups] == ["prod-catalog-reindex-group-v1"]

    # CHANGE_ME est ignoré ; l'interpolation composée est résolue
    qa_topics = extract_yaml_topics(yml, "application.yml", profile="qa")
    assert [t["details"]["topic"] for t in qa_topics] == ["prod-orders.created"]


def test_classify_topic_role_streams_app_hide_internal_and_dot() -> None:
    assert classify_topic_role("orders.created") == "business"
    assert classify_topic_role("orders.created.retry") == "retry"
    assert classify_topic_role("orders.created.DLT") == "dlt_dlq"
    assert classify_topic_role("orders-dead-letter") == "dlt_dlq"
    assert classify_topic_role("analytics-app-store-changelog") == "streams_internal"
    assert classify_topic_role("analytics-app-KSTREAM-REPARTITION-0-repartition") == "streams_internal"

    events = [
        {"kind": "kafka_consumer_group", "service": "analytics", "path": "Streams.java", "start_line": 5, "details": {"call": "application.id", "group": "analytics-app"}},
        {"kind": "kafka_consumer", "service": "analytics", "path": "Streams.java", "start_line": 10, "details": {"call": "StreamsBuilder.stream", "topic": "orders.created", "message_type": "OrderEvent"}},
        {"kind": "kafka_producer", "service": "analytics", "path": "Streams.java", "start_line": 12, "details": {"call": "KStream.to", "topic": "analytics.totals", "message_type": "OrderTotal"}},
        {"kind": "kafka_producer", "service": "analytics", "path": "Streams.java", "start_line": 14, "details": {"call": "KStream.to", "topic": "orders.created.DLT"}},
        {"kind": "kafka_topic_config", "service": "analytics", "path": "application.yml", "start_line": 3, "details": {"property": "internal.topic", "topic": "analytics-app-store-changelog"}},
    ]
    graph = build_kafka_flow(events, {})

    svc = next(s for s in graph["services"] if s["name"] == "analytics")
    assert svc["node_type"] == "streams_app"

    roles = {t["name"]: t["role"] for t in graph["topics"]}
    assert roles["orders.created"] == "business"
    assert roles["orders.created.DLT"] == "dlt_dlq"
    assert roles["analytics-app-store-changelog"] == "streams_internal"

    mmd_clean = render_mermaid(graph, group="none", hide_internal=True)
    assert "orders.created" in mmd_clean
    assert "orders.created.DLT" not in mmd_clean
    assert "analytics-app-store-changelog" not in mmd_clean

    dot = render_dot(graph, hide_internal=False)
    assert "digraph kafka_topology" in dot
    assert "shape=diamond" in dot
    assert "orders.created.DLT" in dot


def test_proto_and_asyncapi_schema_extraction(tmp_path: Path) -> None:
    proto = tmp_path / "orders.proto"
    proto.write_text('syntax = "proto3";\nmessage OrderCreated {\n  string id = 1;\n}\nmessage OrderCancelled {}\n', encoding="utf-8")
    assert proto_message_names(proto) == ["OrderCreated", "OrderCancelled"]

    asyncapi = tmp_path / "asyncapi.yaml"
    asyncapi.write_text(
        "asyncapi: '2.6.0'\ncomponents:\n  messages:\n    PaymentCaptured:\n      name: PaymentCaptured\n  schemas:\n    PaymentPayload:\n      type: object\n",
        encoding="utf-8",
    )
    assert asyncapi_message_names(asyncapi) == ["PaymentCaptured", "PaymentPayload"]


def test_trace_topic_multihop_and_cycle_detection() -> None:
    events = [
        {"kind": "kafka_producer", "service": "order-svc", "path": "A.java", "start_line": 1, "details": {"topic": "orders.created", "message_type": "OrderCreated"}},
        {"kind": "kafka_consumer", "service": "payment-svc", "path": "B.java", "start_line": 1, "details": {"topic": "orders.created", "group": "payment-cg", "message_type": "OrderCreated"}},
        {"kind": "kafka_producer", "service": "payment-svc", "path": "B.java", "start_line": 2, "details": {"topic": "payments.captured", "message_type": "PaymentCaptured"}},
        {"kind": "kafka_consumer", "service": "shipping-svc", "path": "C.java", "start_line": 1, "details": {"topic": "payments.captured", "group": "shipping-cg"}},
        {"kind": "kafka_producer", "service": "shipping-svc", "path": "C.java", "start_line": 2, "details": {"topic": "shipments.sent"}},
        {"kind": "kafka_consumer", "service": "notif-svc", "path": "D.java", "start_line": 1, "details": {"topic": "shipments.sent", "group": "notif-cg"}},
        # Boucle de retour vers orders.created depuis notif-svc
        {"kind": "kafka_producer", "service": "notif-svc", "path": "D.java", "start_line": 2, "details": {"topic": "orders.created"}},
    ]
    graph = build_kafka_flow(events, {})
    tr = trace_topic(graph, "orders.created")
    assert tr["found"] is True
    assert tr["paths_count"] == 1
    assert tr["has_cycles"] is True
    assert tr["final_destinations"] == ["notif-svc"]
    assert tr["impacted_services"] == ["notif-svc", "payment-svc", "shipping-svc"]
    assert tr["impacted_topics"] == ["orders.created", "payments.captured", "shipments.sent"]


def test_landscape_new_findings_orphans_trace_dot_and_interactive_html(tmp_path: Path) -> None:
    flow_orders = build_kafka_flow(
        [
            {"kind": "kafka_producer", "service": "order-svc", "path": "Order.java", "start_line": 1, "details": {"topic": "orders.created", "message_type": "OrderEventV2"}},
            {"kind": "kafka_producer", "service": "order-svc", "path": "Order.java", "start_line": 2, "details": {"topic": "orders.created.DLT"}},
            {"kind": "kafka_consumer_group", "service": "order-svc", "path": "Order.java", "start_line": 3, "details": {"group": "orphan-cg"}},
        ],
        {},
    )
    flow_billing = build_kafka_flow(
        [
            {"kind": "kafka_consumer", "service": "billing-svc", "path": "Bill.java", "start_line": 1, "details": {"topic": "orders.created", "group": "billing-cg", "message_type": "OrderEventV1"}},
            {"kind": "kafka_producer", "service": "billing-svc", "path": "Bill.java", "start_line": 2, "details": {"topic": "invoices.issued", "message_type": "InvoiceIssued"}},
        ],
        {},
    )
    landscape = build_kafka_landscape([("repo-orders", flow_orders), ("repo-billing", flow_billing)])

    codes = {f["code"] for f in landscape["findings"]}
    assert "KL-UNUSED-DLT" in codes
    assert "KL-ORPHAN-GROUP" in codes
    assert "KL-MESSAGE-CONTRACT-MISMATCH" in codes

    assert landscape["orphans"]["count"] == 2
    reasons = {o["reason"] for o in landscape["orphans"]["items"]}
    assert reasons == {"UNUSED_RETRY_OR_DLT_TOPIC", "UNCONSUMED_GROUP"}

    tr = trace_landscape_topic(landscape, "orders.created")
    assert tr["found"] is True
    assert tr["final_destinations"] == ["invoices.issued"]
    assert tr["impacted_applications"] == ["repo-billing › billing-svc"]

    dot = render_landscape_dot(landscape)
    assert "digraph kafka_landscape" in dot
    assert "orders.created" in dot

    html_doc = render_landscape_html(landscape)
    assert "hide-internal" in html_doc
    assert "trace-topic-select" in html_doc
    assert "window.__KAFKA_TRACES__" in html_doc
    assert "Orphelins détectés" in html_doc

    out_dir = tmp_path / "land-out"
    written = write_landscape(landscape, out_dir, formats=("json", "md", "html", "dot"))
    assert Path(written["dot"]).is_file()


def test_cli_kafka_flow_trace_dot_and_hide_internal(tmp_path: Path) -> None:
    repo = tmp_path / "demo-kafka"
    (repo / "src" / "main" / "java" / "com" / "acme").mkdir(parents=True)
    (repo / "pom.xml").write_text("<project><artifactId>demo-kafka</artifactId></project>", encoding="utf-8")
    (repo / "src" / "main" / "java" / "com" / "acme" / "App.java").write_text(
        """package com.acme;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.kafka.core.KafkaTemplate;
public class App {
    KafkaTemplate<String, String> kafkaTemplate;
    @KafkaListener(topics = "orders.in", groupId = "demo-cg")
    public void onOrder(String payload) {
        kafkaTemplate.send("orders.out", payload);
        kafkaTemplate.send("orders.in.DLT", payload);
    }
}
""",
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"
    rc = cli_main([
        "kafka-flow", str(repo), "--out", str(out_dir),
        "--trace", "orders.in", "--hide-internal", "--dot",
    ])
    assert rc == 0
    assert (out_dir / "evidence" / "diagrams" / "kafka-flow.dot").is_file()
    mmd = (out_dir / "evidence" / "diagrams" / "kafka-flow.mmd").read_text(encoding="utf-8")
    assert "orders.in.DLT" not in mmd

    g = extract_kafka_flow(repo, trace="orders.in")
    assert g["trace"]["found"] is True
    assert "orders.out" in g["trace"]["final_destinations"]
