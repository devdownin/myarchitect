"""Noms de topics Kafka lus dans les producteurs Java et la configuration Spring."""

from __future__ import annotations

from pathlib import Path

from myarchitec.repo_mcp.kafka_topics import (
    blank_java_comments,
    extract_config_class_topic_defaults,
    extract_java_consumer_topics,
    extract_java_producer_topics,
    extract_properties_topics,
    extract_yaml_topics,
    method_start,
    resolve_code_topics,
    resolve_producer_topics,
    split_call_args,
)
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces

PRODUCER = """\
package demo;

import org.springframework.kafka.core.KafkaTemplate;
import org.apache.kafka.clients.producer.ProducerRecord;
import org.springframework.messaging.handler.annotation.SendTo;

public class OrderPublisher {
    private static final String SHIPPED = "orders.shipped";

    @Value("${app.kafka.refund-topic}")
    private String refundTopic;

    void publish(KafkaTemplate<String, String> kafkaTemplate, Producer<String, String> producer) {
        kafkaTemplate.send("orders.created", key, payload(a, b));
        kafkaTemplate.send(SHIPPED, key, value);
        kafkaTemplate.send(refundTopic, key, value);
        kafkaTemplate.send(new ProducerRecord<>("orders.via-record", key, value));
        kafkaTemplate.send(props.getCancelTopic(), key, value);
        kafkaTemplate.send("prefix." + tenant, key, value);
        producer.send(record, (md, ex) -> {});
        httpClient.send(request, handler);
        new org.apache.kafka.clients.producer.ProducerRecord<byte[], byte[]>(target, k, v);
        // kafkaTemplate.send("commented.out", key, value);
        /* kafkaTemplate.send("block.commented", key, value); */
        kafkaTemplate.setDefaultTopic("orders.default");
    }

    @SendTo("orders.replies")
    String reply(String in) { return in; }
}
"""


def _by_line(entries):
    return {e["start_line"]: e["details"] for e in entries}


def _line(fragment: str) -> int:
    return next(i for i, line in enumerate(PRODUCER.splitlines(), 1) if fragment in line)


def test_producteurs_java_un_site_par_appel() -> None:
    entries = extract_java_producer_topics(PRODUCER, "OrderPublisher", "src/main/java/demo/OrderPublisher.java")
    assert all(e["kind"] == "kafka_producer" for e in entries)
    topics = [e["details"].get("topic") for e in entries]
    assert topics.count("orders.created") == 1
    assert "orders.shipped" in topics
    assert "orders.via-record" in topics
    assert "orders.default" in topics
    assert "orders.replies" in topics
    assert "commented.out" not in topics and "block.commented" not in topics

    by_line = _by_line(entries)
    assert by_line[_line('send("orders.created"')] == {"call": "KafkaTemplate.send", "topic": "orders.created"}
    assert by_line[_line("send(SHIPPED")]["constant"] == "SHIPPED"
    assert by_line[_line("send(refundTopic")] == {"call": "KafkaTemplate.send", "topic_expression": "refundTopic", "property": "app.kafka.refund-topic"}
    assert by_line[_line("getCancelTopic")]["property_hint"] == "cancel-topic"
    assert "topic" not in by_line[_line("tenant")] and by_line[_line("tenant")]["topic_expression"] == '"prefix." + tenant'
    # producer.send(record, callback) : le premier argument est un enregistrement, pas un topic.
    assert _line("producer.send") not in by_line
    assert _line("httpClient") not in by_line
    assert by_line[_line("<byte[], byte[]>")] == {"call": "ProducerRecord", "topic_expression": "target"}


def test_fichier_sans_kafka_ignore() -> None:
    assert extract_java_producer_topics('class A { void f() { client.send("x", y); } }', "A", "A.java") == []


def test_commentaires_blanchis_positions_conservees() -> None:
    src = 'a("//pas un commentaire"); // vrai\n/* b\nc */ d'
    out = blank_java_comments(src)
    assert len(out) == len(src) and out.count("\n") == src.count("\n")
    assert '"//pas un commentaire"' in out and "vrai" not in out and "c */" not in out


def test_arguments_avec_parentheses_et_chaines() -> None:
    text = 'send("a,b", f(x, y), new int[]{1, 2})'
    assert split_call_args(text, text.index("(")) == ['"a,b"', "f(x, y)", "new int[]{1, 2}"]
    assert split_call_args("send(", 4) is None


YAML = """\
spring:
  kafka:
    template:
      default-topic: orders.default
  cloud:
    stream:
      bindings:
        out-0:
          destination: payments.out
app:
  kafka:
    refund-topic: ${REFUND_TOPIC:orders.refund}
    secret-topic: ${SECRET_TOPIC:}
    topics:
      - audit.a
      - audit.b
    internal-topic-prefix: tenant
    topic-provisioning: true
    events-topics: "x.one, x.two"
---
spring.config.activate.on-profile: prod
app.kafka.cancel-topic: orders.cancel
"""


def test_yaml_cles_de_topic_avec_lignes_et_profils() -> None:
    entries = extract_yaml_topics(YAML, "src/main/resources/application.yml")
    found = {(e["details"]["property"], e["details"].get("topic")): e for e in entries}
    assert found[("spring.kafka.template.default-topic", "orders.default")]["start_line"] == 4
    assert ("spring.cloud.stream.bindings.out-0.destination", "payments.out") in found
    refund = found[("app.kafka.refund-topic", "orders.refund")]["details"]
    assert refund["placeholder"] == "${REFUND_TOPIC:orders.refund}" and refund["default_only"] is True
    assert found[("app.kafka.secret-topic", None)]["details"]["topic_expression"] == "${SECRET_TOPIC:}"
    assert ("app.kafka.topics", "audit.a") in found and ("app.kafka.topics", "audit.b") in found
    assert ("app.kafka.events-topics", "x.one") in found and ("app.kafka.events-topics", "x.two") in found
    assert ("app.kafka.cancel-topic", "orders.cancel") in found
    props = {e["details"]["property"] for e in entries}
    assert "app.kafka.internal-topic-prefix" not in props and "app.kafka.topic-provisioning" not in props


def test_yaml_illisible_ne_casse_rien() -> None:
    assert extract_yaml_topics("a: [b\n", "application.yml") == []


def test_properties() -> None:
    text = "# commentaire\napp.kafka.cancel-topic=orders.cancel\napp.kafka.retry-topics: r.one,r.two\napp.name=demo\n"
    entries = extract_properties_topics(text, "application.properties")
    assert [(e["start_line"], e["details"]["topic"]) for e in entries] == [
        (2, "orders.cancel"),
        (3, "r.one"),
        (3, "r.two"),
    ]


CONFIG_CLASS = """\
@ConfigurationProperties(prefix = "app.kafka")
public class KafkaProps {
    private String cancelTopic = "orders.cancel.default";
    private String refundTopic = "orders.refund.default";
    // private String oldTopic = "orders.old";
}
"""


def test_defauts_de_classe_de_configuration() -> None:
    entries = extract_config_class_topic_defaults(CONFIG_CLASS, "KafkaProps.java")
    assert [(e["details"]["property"], e["details"]["topic"], e["start_line"]) for e in entries] == [
        ("app.kafka.cancel-topic", "orders.cancel.default", 3),
        ("app.kafka.refund-topic", "orders.refund.default", 4),
    ]
    assert extract_config_class_topic_defaults('class A { private String xTopic = "a"; }', "A.java") == []


def test_resolution_fichier_avant_defaut_et_ambiguite() -> None:
    def producer(detail, path="svc/P.java"):
        return {"kind": "kafka_producer", "path": path, "start_line": 1, "details": dict(detail)}

    entries = [
        producer({"topic_expression": "p.getCancelTopic()", "property_hint": "cancel-topic"}),
        producer({"topic_expression": "refundTopic", "property": "app.kafka.refund-topic"}),
        producer({"topic_expression": "p.getRetryTopic()", "property_hint": "retry-topic"}),
        producer({"topic_expression": "p.getCancelTopic()", "property_hint": "cancel-topic"}, path="other/P.java"),
        *extract_config_class_topic_defaults(CONFIG_CLASS, "svc/KafkaProps.java"),
        *extract_yaml_topics("app.kafka.cancel-topic: orders.cancel\n", "svc/application.yml"),
        *extract_properties_topics("a.retry-topic=r.one\nb.retry-topic=r.two\n", "svc/application.properties"),
    ]
    resolve_producer_topics(entries, lambda p: p.split("/", 1)[0])
    cancel, refund, retry, other = (e["details"] for e in entries[:4])
    assert cancel["topic"] == "orders.cancel" and cancel["resolved_via"] == "svc/application.yml:1 app.kafka.cancel-topic"
    assert refund["topic"] == "orders.refund.default"
    assert "topic" not in retry and retry["candidates"] == ["r.one", "r.two"]
    # Un autre service ne prête pas sa configuration.
    assert "topic" not in other and "candidates" not in other


def test_integration_extract_spec_surfaces(tmp_path: Path) -> None:
    main = tmp_path / "src" / "main"
    (main / "java" / "demo").mkdir(parents=True)
    (main / "resources").mkdir(parents=True)
    (main / "java" / "demo" / "OrderPublisher.java").write_text(PRODUCER, encoding="utf-8")
    (main / "java" / "demo" / "KafkaProps.java").write_text(CONFIG_CLASS, encoding="utf-8")
    (main / "resources" / "application.yml").write_text(YAML, encoding="utf-8")
    (main / "resources" / "application-dev.properties").write_text("app.kafka.dev-topic=dev.only\n", encoding="utf-8")
    test_dir = tmp_path / "src" / "test" / "resources"
    test_dir.mkdir(parents=True)
    (test_dir / "application.yml").write_text("app.kafka.test-topic: test.only\n", encoding="utf-8")

    res = extract_specification_surfaces(tmp_path)
    events = res["surfaces"]["messaging_and_events"]
    topics = {e["details"].get("topic") for e in events}
    assert {"orders.created", "orders.cancel", "dev.only", "payments.out"} <= topics
    assert "test.only" not in topics
    cancel = next(
        e["details"] for e in events if e["kind"] == "kafka_producer" and e["details"].get("property_hint") == "cancel-topic"
    )
    # Le profil prod redéfinit la propriété : la valeur du fichier l'emporte sur le défaut de la classe.
    assert cancel["topic"] == "orders.cancel"
    refund = next(e["details"] for e in events if e["details"].get("property") == "app.kafka.refund-topic" and e["kind"] == "kafka_producer")
    assert refund["topic"] == "orders.refund"


CONSUMER = """\
package demo;

import org.apache.kafka.clients.consumer.Consumer;
import org.apache.kafka.common.TopicPartition;
import org.apache.kafka.streams.StreamsBuilder;

public class OrderReader {
    private static final String STOCK = "stock.levels";

    void subscribeLiterals(Consumer<String, String> consumer) {
        consumer.subscribe(List.of("orders.created", STOCK));
        consumer.subscribe(Collections.singletonList(cfg.getAuditTopic()));
        consumer.subscribe(Pattern.compile("orders\\..*"));
        consumer.assign(List.of(new TopicPartition("payments.settled", 0)));
        flux.subscribe(v -> {});
    }

    void readHistory() {
        String topic = explorerConfig.getAuditHistoryTopic();
        try (Consumer<byte[], byte[]> consumer = createConsumer()) {
            List<PartitionInfo> infos = consumer.partitionsFor(topic);
            List<TopicPartition> partitions = infos.stream()
                .map(info -> new TopicPartition(info.topic(), info.partition())).toList();
            consumer.assign(partitions);
        }
    }

    void readGiven(Map<TopicPartition, Long> offsets) {
        consumer.assign(new ArrayList<>(offsets.keySet()));
    }

    void topology(StreamsBuilder builder) {
        builder.stream("clicks.raw").to("clicks.clean");
        builder.table(List.of("users.profile"));
    }
}
"""


def test_consommateurs_java() -> None:
    entries = extract_java_consumer_topics(CONSUMER, "OrderReader", "src/main/java/demo/OrderReader.java")
    assert all(e["kind"] == "kafka_consumer" for e in entries)
    by_topic = {e["details"].get("topic"): e["details"] for e in entries if "topic" in e["details"]}
    assert set(by_topic) == {"orders.created", "stock.levels", "payments.settled", "clicks.raw", "users.profile"}
    assert by_topic["stock.levels"]["constant"] == "STOCK"
    assert by_topic["clicks.raw"]["call"] == "StreamsBuilder.stream"
    details = [e["details"] for e in entries]
    assert {"call": "consumer.subscribe", "topic_pattern": "orders\\..*"} in details
    assert {"call": "consumer.subscribe", "topic_expression": "cfg.getAuditTopic()", "property_hint": "audit-topic"} in details
    # La variable de partitions mène à partitionsFor(topic), puis à son affectation locale.
    history = next(d for d in details if d.get("variable") == "topic")
    assert history == {
        "call": "consumer.assign",
        "topic_expression": "explorerConfig.getAuditHistoryTopic()",
        "property_hint": "audit-history-topic",
        "variable": "topic",
    }
    # Des partitions reçues en paramètre ne nomment rien : l'expression reste telle quelle.
    assert {"call": "consumer.assign", "topic_expression": "new ArrayList<>(offsets.keySet())"} in details
    # flux.subscribe n'est pas un consommateur Kafka.
    assert len([d for d in details if d["call"] == "consumer.subscribe"]) == 4


def test_kafka_streams_sortie_est_un_producteur() -> None:
    entries = extract_java_producer_topics(CONSUMER, "OrderReader", "OrderReader.java")
    assert [e["details"] for e in entries] == [{"call": "KStream.to", "topic": "clicks.clean"}]


def test_sans_import_kafka_aucune_lecture() -> None:
    assert extract_java_consumer_topics("class A { void f() { consumer.subscribe(List.of(\"x\")); } }", "A", "A.java") == []


def test_debut_de_methode() -> None:
    code = "class A {\n  void f() {\n    if (x) { y(); }\n    z();\n  }\n}"
    assert code[method_start(code, code.index("z();"))] == "{"
    assert method_start(code, code.index("z();")) == code.index("{", code.index("f()"))


def test_resolution_des_lectures_et_ancien_nom() -> None:
    assert resolve_producer_topics is resolve_code_topics
    entries = [
        *extract_java_consumer_topics(CONSUMER, "OrderReader", "OrderReader.java"),
        *extract_yaml_topics("explorer:\n  audit-history-topic: internal.audit.history\n", "application.yml"),
    ]
    resolve_code_topics(entries, lambda p: "")
    history = next(e["details"] for e in entries if e["details"].get("variable") == "topic")
    assert history["topic"] == "internal.audit.history"
    pattern = next(e["details"] for e in entries if "topic_pattern" in e["details"])
    assert "topic" not in pattern
