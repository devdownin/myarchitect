"""Paramétrage des clients Kafka : lecture par langage, valeurs par défaut, masquage des secrets et analyse critique."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from docx import Document
import pytest

from myarchitec.dat.knowledge_builder import _kafka_clients
from myarchitec.repo_mcp.kafka_client_review import review_rows, settings_rows
from myarchitec.repo_mcp.kafka_clients import canonical_key, library_defaults
from myarchitec.repo_mcp.kafka_flow import extract_kafka_flow, filter_kafka_flow
from myarchitec.repo_mcp.kafka_landscape import extract_kafka_landscape, write_landscape
from myarchitec.report_mcp.kafka_findings import kafka_flow_signals

BOOT = ("<project><parent><artifactId>spring-boot-starter-parent</artifactId><version>{v}</version></parent>"
        "<artifactId>orders</artifactId></project>")
SECRET = "s3cr3tValue"


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _spring(root: Path, yml: str, version: str = "3.3.0", java: str = "") -> dict[str, Any]:
    _write(root, "pom.xml", BOOT.format(v=version))
    _write(root, "src/main/resources/application.yml", yml)
    if java:
        _write(root, "src/main/java/a/Conf.java", "package a;\nimport org.apache.kafka.clients.producer.ProducerConfig;\n"
               "import org.apache.kafka.clients.consumer.ConsumerConfig;\nimport org.springframework.kafka.core.*;\n" + java)
    return extract_kafka_flow(root)["client_settings"]


def _client(data: dict[str, Any], role: str, profile: str = "", **match: str) -> dict[str, Any]:
    found = [c for c in data["clients"] if c["role"] == role and c["profile"] == profile and all(c[k] == v for k, v in match.items())]
    assert len(found) == 1, [(c["client"], c["role"], c["profile"]) for c in data["clients"]]
    return found[0]


def _values(client: dict[str, Any]) -> dict[str, str]:
    return {s["key"]: s["value"] for s in client["settings"]}


def _defaults(client: dict[str, Any]) -> dict[str, str]:
    return {d["key"]: d["value"] for d in client["defaults"]}


def _codes(data: dict[str, Any], severity: str | None = None) -> set[str]:
    return {f["code"] for f in data["findings"] if severity in (None, f["severity"])}


@pytest.mark.parametrize("raw, key", [
    ("EnableAutoCommit", "enable.auto.commit"), ("enable_auto_commit", "enable.auto.commit"), ("enable-auto-commit", "enable.auto.commit"),
    ("message.timeout.ms", "delivery.timeout.ms"), ("sasl.mechanisms", "sasl.mechanism"), ("nom.de.topic", None),
])
def test_same_setting_has_one_name_in_every_language(raw: str, key: str | None) -> None:
    assert canonical_key(raw) == key


def test_spring_boot_settings_are_shared_then_split_by_role(tmp_path: Path) -> None:
    data = _spring(tmp_path, f"""spring:
  kafka:
    bootstrap-servers: ${{KAFKA:localhost:9092}}
    properties:
      security.protocol: SASL_PLAINTEXT
      sasl.jaas.config: org.apache.kafka.PlainLoginModule required username="u" password="{SECRET}";
    producer:
      acks: 1
    consumer:
      group-id: orders
      enable-auto-commit: true
      properties:
        session.timeout.ms: 6s
    listener:
      ack-mode: manual
""")
    producer, consumer = _client(data, "producer"), _client(data, "consumer")
    assert _values(producer)["acks"] == "1" and "group.id" not in _values(producer)
    assert _values(consumer)["session.timeout.ms"] == "6000"
    assert _values(consumer)["security.protocol"] == _values(producer)["security.protocol"] == "SASL_PLAINTEXT"
    assert next(s for s in consumer["settings"] if s["key"] == "bootstrap.servers")["state"] == "variable_default"
    # acks=1 coupe l'idempotence que le client activerait seul : la valeur par défaut montrée doit le dire.
    assert _defaults(producer)["enable.idempotence"] == "false"
    assert {"KC-SECURITY", "KC-SECRET", "KC-AUTO-COMMIT"} <= _codes(data, "élevée")
    assert SECRET not in json.dumps(data, ensure_ascii=False)


@pytest.mark.parametrize("version, acks, session", [("2.5.0", "1", "10000"), ("3.3.0", "all", "45000")])
def test_defaults_follow_the_client_version(tmp_path: Path, version: str, acks: str, session: str) -> None:
    data = _spring(tmp_path, "spring.kafka:\n  producer.linger: 5\n  producer.batch-size: 1000\n  consumer.group-id: g\n", version)
    assert _defaults(_client(data, "producer"))["acks"] == acks
    assert _defaults(_client(data, "consumer"))["session.timeout.ms"] == session
    # Une valeur par défaut n'est pas un choix écrit : elle ne donne jamais un constat élevé.
    assert not _codes(data, "élevée")
    assert ("KC-ACKS" in _codes(data)) is (acks == "1")


def test_dev_profile_only_gives_information(tmp_path: Path) -> None:
    data = _spring(tmp_path, "spring.kafka.producer.acks: all\n---\nspring:\n  config.activate.on-profile: dev\n  kafka.producer.acks: 0\n")
    assert _values(_client(data, "producer"))["acks"] == "all"
    dev = [f for f in data["findings"] if f["profile"] == "dev"]
    assert dev and {f["severity"] for f in dev} == {"info"}
    assert not [f for f in data["findings"] if f["code"] == "KC-ACKS" and not f["profile"]]


def test_unresolved_variable_is_not_judged(tmp_path: Path) -> None:
    data = _spring(tmp_path, "spring.kafka.producer.acks: ${ACKS}\n")
    acks = next(s for s in _client(data, "producer")["settings"] if s["key"] == "acks")
    assert acks["state"] == "unresolved" and acks["value"] is None
    assert not {"KC-ACKS", "KC-IDEMPOTENCE"} & _codes(data, "élevée")


@pytest.mark.parametrize("password, exposed", [(SECRET, True), ("${KAFKA_PASSWORD}", False), ("<votre mot de passe>", False)])
def test_only_a_real_literal_secret_is_reported(tmp_path: Path, password: str, exposed: bool) -> None:
    data = _spring(tmp_path, f'spring.kafka:\n  producer.acks: all\n  ssl.key-store-password: "{password}"\n')
    assert ("KC-SECRET" in _codes(data)) is exposed
    assert SECRET not in json.dumps(data)


JAVA_FACTORIES = """
@Configuration class Conf {
  @Bean public Map<String,Object> consumerConfigs() {
    Map<String,Object> p = new HashMap<>();
    p.put(ConsumerConfig.GROUP_ID_CONFIG, "audit");
    p.put(ConsumerConfig.MAX_POLL_RECORDS_CONFIG, 10);
    return p;
  }
  @Bean public ConsumerFactory<String,String> consumerFactory() { return new DefaultKafkaConsumerFactory<>(consumerConfigs()); }
  @Bean ConcurrentKafkaListenerContainerFactory<String,String> lf(ConsumerFactory<String,String> consumerFactory) {
    var f = new ConcurrentKafkaListenerContainerFactory<String,String>();
    f.setConsumerFactory(consumerFactory);
    f.getContainerProperties().setAckMode(ContainerProperties.AckMode.RECORD);
    return f;
  }
  @KafkaListener(topics="orders", concurrency="5", properties={"max.poll.interval.ms:600000"})
  void on(String s) { template.send("audit", s); }
}
"""


def test_java_listener_inherits_from_its_factory_and_ignored_config_is_reported(tmp_path: Path) -> None:
    data = _spring(tmp_path, "spring.kafka.consumer:\n  group-id: ignored\n  auto-offset-reset: earliest\n", java=JAVA_FACTORIES)
    listener = next(c for c in data["clients"] if c["client"].endswith(".on"))
    values = _values(listener)
    assert values["max.poll.records"] == "10" and values["listener.ack-mode"] == "RECORD"
    assert values["max.poll.interval.ms"] == "600000" and values["listener.concurrency"] == "5"
    assert values["group.id"] == "audit" and "auto.offset.reset" not in values
    assert "KC-IGNORED-CONFIG" in _codes(data, "moyenne")


def test_csharp_initializer_assignments_and_identical_clients(tmp_path: Path) -> None:
    admin = 'using (var a{i} = new AdminClientBuilder(new AdminClientConfig {{ BootstrapServers = "b1:9092,b2:9092" }}).Build()) {{ }}\n'
    _write(tmp_path, "net.csproj", "<Project/>")
    _write(tmp_path, "W.cs", f"""using Confluent.Kafka;
class W {{ void R(){{
 var c = new ConsumerConfig {{ BootstrapServers = "b1:9092,b2:9092", GroupId = "bill",
   SslEndpointIdentificationAlgorithm = SslEndpointIdentificationAlgorithm.None }};
 var producerConfig = new ProducerConfig(); producerConfig.Acks = Acks.Leader; producerConfig.SaslPassword = "{SECRET}";
 {admin.format(i=1)}{admin.format(i=2)}
}}}}""")
    data = extract_kafka_flow(tmp_path)["client_settings"]
    assert _values(_client(data, "producer"))["acks"] == "1"
    assert _defaults(_client(data, "consumer"))["enable.auto.offset.store"] == "true"
    assert "KC-TLS" in _codes(data, "élevée")
    # Deux clients d'administration identiques : une seule ligne, deux preuves.
    row = next(r for r in settings_rows(data["clients"]) if "administration" in r[1])
    assert row[4] == "W.cs:6, 7"
    assert SECRET not in json.dumps(data)


def test_python_and_kafkajs(tmp_path: Path) -> None:
    _write(tmp_path, "py/pyproject.toml", "[project]\nname='py'\n")
    _write(tmp_path, "py/app.py", "import os\nfrom kafka import KafkaConsumer, KafkaProducer\n"
           "p = KafkaProducer(bootstrap_servers=os.getenv('KB', 'k:9092'), acks=0)\n"
           "c = KafkaConsumer('bills', group_id='g', enable_auto_commit=False)\n")
    _write(tmp_path, "node/package.json", '{"name":"n"}')
    _write(tmp_path, "node/a.js", "const { Kafka } = require('kafkajs')\nconst kafka = new Kafka({ clientId: 'n', brokers: ['a:9092'] })\n"
           "const consumer = kafka.consumer({ groupId: 'n1', sessionTimeout: 6000, heartbeatInterval: 3000 })\n"
           "await consumer.subscribe({ topic: 'orders', fromBeginning: true })\n")
    data = extract_kafka_flow(tmp_path)["client_settings"]
    assert _values(_client(data, "producer", library="kafka-python"))["acks"] == "0"
    assert _values(_client(data, "consumer", library="kafka-python"))["enable.auto.commit"] == "false"
    node = _values(_client(data, "consumer", library="kafkajs"))
    assert node["session.timeout.ms"] == "6000" and node["group.id"] == "n1"
    assert "KC-ACKS" in _codes(data, "élevée") and "KC-SESSION" in _codes(data)


def test_quarkus_channels_and_streams(tmp_path: Path) -> None:
    _write(tmp_path, "pom.xml", "<project><artifactId>q</artifactId></project>")
    _write(tmp_path, "src/main/resources/application.properties", """kafka.bootstrap.servers=b1:9092,b2:9092
mp.messaging.outgoing.prices.connector=smallrye-kafka
mp.messaging.outgoing.prices.value.serializer=org.apache.kafka.common.serialization.IntegerSerializer
mp.messaging.incoming.mail.connector=smallrye-amqp
mp.messaging.incoming.mail.group.id=nope
quarkus.kafka-streams.application-id=agg
kafka-streams.consumer.heartbeat.interval.ms=200
""")
    data = extract_kafka_flow(tmp_path)["client_settings"]
    channel = _client(data, "producer")
    assert channel["client"] == "canal prices" and _defaults(channel)["acks"] == "1"
    assert not any("mail" in c["client"] for c in data["clients"])
    # Le consommateur interne de Kafka Streams n'est pas un client à part : la validation automatique y est coupée.
    streams = _client(data, "streams")
    assert _values(streams)["consumer.heartbeat.interval.ms"] == "200"
    assert "KC-AUTO-COMMIT" not in _codes(data)


def test_no_default_is_claimed_for_an_unknown_library() -> None:
    assert library_defaults("inconnue", "producer") == {"security.protocol": "PLAINTEXT"}


RISKY = f"""spring:
  kafka:
    bootstrap-servers: b1:9092,b2:9092
    properties:
      security.protocol: SASL_PLAINTEXT
    ssl.key-store-password: "{SECRET}"
    producer:
      acks: 0
    consumer:
      group-id: orders
      enable-auto-commit: true
"""


def test_audit_signals_cite_the_setting_but_never_a_secret(tmp_path: Path) -> None:
    _spring(tmp_path, RISKY)
    signals = {s["rule_id"]: s for s in kafka_flow_signals(extract_kafka_flow(tmp_path)) if s["rule_id"] in ("KAFKA-010", "KAFKA-011", "KAFKA-012")}
    assert {r: s["requirements"] for r, s in signals.items()} == {
        "KAFKA-010": ["STD-013"], "KAFKA-011": ["STD-014"], "KAFKA-012": ["STD-020"]}
    lines = RISKY.splitlines()
    cited = [lines[m["line"] - 1] for s in signals.values() for m in s["matches"]]
    assert any("acks" in x for x in cited) and not any(SECRET in x for x in cited)


def test_filtered_flow_keeps_only_the_shown_services(tmp_path: Path) -> None:
    for name in ("a", "b"):
        _write(tmp_path, f"{name}/pyproject.toml", f"[project]\nname='{name}'\n")
        _write(tmp_path, f"{name}/app.py", f"from kafka import KafkaProducer\np = KafkaProducer(acks=1)\np.send('{name}.events', b'x')\n")
    flow = extract_kafka_flow(tmp_path)
    kept = filter_kafka_flow(flow, services=["a"])["client_settings"]
    assert {c["service"] for c in flow["client_settings"]["clients"]} == {"a", "b"}
    assert {c["service"] for c in kept["clients"]} == {f["service"] for f in kept["findings"]} == {"a"}


def test_landscape_and_dat_show_settings_and_review(tmp_path: Path) -> None:
    for name in ("one", "two"):
        _spring(tmp_path / "src" / name, RISKY)
    landscape = extract_kafka_landscape([str(tmp_path / "src")])
    data = landscape["client_settings"]
    assert len({c["service"] for c in data["clients"]}) == 2 and data["summary"]["élevée"] >= 2
    paths = write_landscape(landscape, tmp_path / "out", ("json", "md", "html", "docx"))
    texts = [Path(p).read_text(encoding="utf-8") for p in paths.values() if str(p).endswith((".html", ".md"))]
    doc = Document(str(next(p for p in paths.values() if str(p).endswith(".docx"))))
    texts.append("\n".join([p.text for p in doc.paragraphs] + [c.text for t in doc.tables for r in t.rows for c in r.cells]))
    assert len(texts) == 3 and SECRET not in json.dumps(landscape)
    for text in texts:
        assert "acks=0" in text and "SASL_PLAINTEXT" in text and SECRET not in text
        assert "Paramétrage des clients Kafka" in text and "Analyse critique du paramétrage" in text

    posture = _kafka_clients(extract_kafka_flow(tmp_path / "src" / "one"))
    assert posture is not None and posture.clients and posture.findings[0].severity == "élevée"
    assert _kafka_clients({}) is None


def test_review_rows_name_a_few_clients_only(tmp_path: Path) -> None:
    calls = "\n".join(f"def f{i}():\n    return KafkaProducer(acks=0, client_id='c{i}')\n" for i in range(7))
    _write(tmp_path, "pyproject.toml", "[project]\nname='py'\n")
    _write(tmp_path, "app.py", f"from kafka import KafkaProducer\n{calls}")
    rows = review_rows(extract_kafka_flow(tmp_path)["client_settings"]["findings"])
    assert rows and all(len(r[2]) < 200 for r in rows)


def test_deployment_placeholder_is_unknown_not_a_clear_text_value() -> None:
    from myarchitec.repo_mcp.kafka_clients import MASKED, make_setting

    broker = make_setting("bootstrap.servers", "{{ BROKER_ENDPOINT }}", "a.yml:1")
    assert (broker.shown, broker.value, broker.state) == ("{{ BROKER_ENDPOINT }}", None, "unresolved")
    password = make_setting("ssl.keystore.password", "{{ KS_PASSWORD }}", "a.yml:2")
    assert password.state == "unresolved" and not password.secret_literal
    mixed = make_setting("ssl.keystore.password", "abc{{ SUFFIX }}", "a.yml:3")
    assert mixed.shown == MASKED
