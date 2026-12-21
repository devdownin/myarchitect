"""Tests unitaires Lot 1 (Auto-DAT C4 sans repr, safe_save_docx, pédagogie MD/Specs) & Lot 2 (Kafka v2.2)."""

from __future__ import annotations

import json
from pathlib import Path

from docx import Document

from myarchitec.dat.generator import generate_dat
from myarchitec.repo_mcp.kafka_flow import build_kafka_flow, extract_kafka_flow
from myarchitec.repo_mcp.kafka_polyglot import (
    extract_csharp_kafka,
    extract_csharp_options_bindings,
    resolve_csharp_options,
)
from myarchitec.repo_mcp.kafka_topics import (
    extract_java_producer_topics,
    extract_properties_topics,
    extract_yaml_topics,
    resolve_code_topics,
)
from myarchitec.report_mcp.docx_theme import safe_save_docx
from myarchitec.report_mcp.kafka_findings import kafka_flow_signals
from myarchitec.report_mcp.spec_docx_generator import generate_spec_docx


def test_dat_dotnet_c4_components_have_no_dict_repr(tmp_path: Path) -> None:
    repo = tmp_path / "dotnet-app"
    for proj in ("WebApi", "Business", "Repositories", "BusinessUnitTests"):
        pdir = repo / proj
        pdir.mkdir(parents=True)
        (pdir / f"{proj}.csproj").write_text(
            '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>\n',
            encoding="utf-8",
        )
        (pdir / "Program.cs").write_text("public class Demo {}\n", encoding="utf-8")
    (repo / "App.sln").write_text("Microsoft Visual Studio Solution File, Format Version 12.00\n", encoding="utf-8")

    out = tmp_path / "dat"
    generate_dat(repo, output_dir=out, formats=("md", "json"))
    md = (out / "dat.md").read_text(encoding="utf-8")
    assert "{'" not in md
    assert "cmp__path_" not in md
    assert "WebApi" in md and "Business" in md


def test_safe_save_docx_falls_back_on_permission_error(tmp_path: Path, monkeypatch) -> None:
    doc = Document()
    doc.add_paragraph("Test")
    target = tmp_path / "locked.docx"
    doc_cls = type(doc)
    orig_save = doc_cls.save

    def _flaky_save(self, path_or_stream):
        if Path(str(path_or_stream)) == target:
            raise PermissionError("Locked by Word")
        return orig_save(self, path_or_stream)

    monkeypatch.setattr(doc_cls, "save", _flaky_save)
    saved_path, warning = safe_save_docx(doc, target)
    assert saved_path != target
    assert saved_path.is_file()
    assert warning is not None and "verrouillé" in warning


def test_spec_docx_includes_pedagogical_reading_guide(tmp_path: Path) -> None:
    specs_dir = tmp_path / "specs"
    specs_dir.mkdir()
    (specs_dir / "01-project-overview.md").write_text("# Vue d'ensemble\n\n## Finalité\nService métier.\n", encoding="utf-8")
    (specs_dir / "02-functional-specifications.md").write_text("# Spécifications fonctionnelles\n\n## Domaines\n", encoding="utf-8")
    (specs_dir / "03-technical-specifications.md").write_text("# Spécifications techniques\n\n## Architecture\n", encoding="utf-8")

    res = generate_spec_docx(output_dir=specs_dir, project_name="Demo", generate_html=False)
    doc = Document(res["docx_path"])
    txt = "\n".join(p.text for p in doc.paragraphs)
    assert "À retenir & Guide de lecture" in txt
    assert "Structure en 3 volets" in txt


def test_java_indexed_routing_list_resolves_all_topics() -> None:
    props = (
        "pjk.routage.0.topic=cof.peage.voie.comptage.transaction\n"
        "pjk.routage.1.topic=cof.peage.voie.comptage.bol\n"
        "pjk.routage.8.prolog.topic=cof.peage.voie.tracabilite.brut\n"
        "pjk.routage.8.topic=cof.peage.voie.passagesortieva.brut\n"
    )
    java = """
import org.apache.kafka.clients.producer.ProducerRecord;
class PontKafkaProducer {
    void sendToTopic(String topic, String key, String body) {
        new ProducerRecord<>(topic, key, body);
    }
}
"""
    cfg = extract_properties_topics(props, "src/main/resources/application.properties")
    prods = extract_java_producer_topics(java, "PontKafkaProducer", "src/main/java/PontKafkaProducer.java")
    assert len(prods) == 1
    assert prods[0]["details"].get("property_hint") == "topic"

    entries = [*cfg, *prods]
    resolve_code_topics(entries, lambda _: "pont-jms-kafka")
    assert sorted(prods[0]["details"].get("topics") or []) == [
        "cof.peage.voie.comptage.bol",
        "cof.peage.voie.comptage.transaction",
        "cof.peage.voie.passagesortieva.brut",
        "cof.peage.voie.tracabilite.brut",
    ]
    for e in entries:
        e["service"] = "pont-jms-kafka"
    flow = build_kafka_flow(entries, {})
    assert len(flow["unresolved"]) == 0
    assert set(flow["services"][0]["produces"]) == set(prods[0]["details"]["topics"])


def test_csharp_named_options_and_topics_wrapper_resolution() -> None:
    appsettings = json.dumps(
        {
            "Kafka": {
                "SortieConsumer": {"Topic": "asf.peage.acquisition.passagesortieva"},
                "RedisConsumer": {"Topic": "asf.peage.backoffice.conformite.redis"},
                "ProducerTopics": {
                    "SortieConforme": "asf.peage.backoffice.conformite.sortie.conforme",
                },
            }
        }
    )
    di_cs = """
services
    .Configure<KafkaOptions>("sortie-consumer", builder.Configuration.GetSection("Kafka:SortieConsumer"))
    .Configure<KafkaOptions>("redis-consumer", builder.Configuration.GetSection("Kafka:RedisConsumer"))
    .Configure<TopicsOptions>(builder.Configuration.GetSection("Kafka:ProducerTopics"));
"""
    redis_cs = """
using Confluent.Kafka;
class RedisBackgroundService {
    public KafkaOptions ConsumerOptions { get; set; }
    public RedisBackgroundService(IOptionsMonitor<KafkaOptions> options) {
        ConsumerOptions = options.Get("redis-consumer");
    }
    void Run(IConsumer<string, string> Consumer) {
        Consumer.Subscribe(ConsumerOptions.Topic);
    }
}
"""
    sortie_cs = """
using Confluent.Kafka;
class SortieBackgroundService : BaseBackgroundService {
    public SortieBackgroundService() : base("sortie", null) {}
    void Handle() {
        Produce(Topics.SortieConforme, null, null, null);
    }
}
"""
    events = [
        *extract_yaml_topics(appsettings, "WebApi/appsettings.json"),
        *extract_csharp_options_bindings(di_cs, "DIExtensions", "Business/DIExtensions.cs"),
        *extract_csharp_kafka(redis_cs, "RedisBackgroundService", "Business/RedisBackgroundService.cs"),
        *extract_csharp_kafka(sortie_cs, "SortieBackgroundService", "Business/SortieBackgroundService.cs"),
    ]
    for e in events:
        e["service"] = "conformite"
    linked = resolve_csharp_options(events)
    assert linked >= 3
    resolve_code_topics(events, lambda _: "conformite")
    resolved_topics = {
        (e["kind"], e["details"].get("topic"))
        for e in events
        if e["kind"] in ("kafka_producer", "kafka_consumer") and e["details"].get("topic")
    }
    assert ("kafka_consumer", "asf.peage.backoffice.conformite.redis") in resolved_topics
    assert ("kafka_consumer", "asf.peage.acquisition.passagesortieva") in resolved_topics
    assert ("kafka_producer", "asf.peage.backoffice.conformite.sortie.conforme") in resolved_topics


def test_kafka_findings_emits_kafka_008_and_kafka_009() -> None:
    flow = {
        "services": [
            {
                "name": "svc-a",
                "produces": ["orders.created"],
                "consumes": [],
                "configures": [],
                "consumer_groups": [{"group": "orphan-grp", "topics": [], "sites": ["application.yml:4"]}],
                "database": {"targets": []},
            }
        ],
        "topics": [{"name": "orders.created", "producers": ["svc-a"], "consumers": [], "configured_by": []}],
        "edges": [
            {
                "service": "svc-a",
                "topic": "orders.created",
                "kind": "produces",
                "sites": ["Producer.java:12"],
                "has_partition_key": False,
            }
        ],
        "unresolved": [],
    }
    sigs = kafka_flow_signals(flow)
    rule_ids = {s["rule_id"] for s in sigs}
    assert "KAFKA-008" in rule_ids
    assert "KAFKA-009" in rule_ids
