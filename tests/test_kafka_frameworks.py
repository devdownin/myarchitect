"""Producteurs et consommateurs Kafka : écritures courantes autrefois ignorées sans être signalées."""

from __future__ import annotations

from pathlib import Path

import pytest

from myarchitec.repo_mcp.kafka_flow import extract_kafka_flow

SPRING = "import org.springframework.kafka.annotation.*;\nimport org.springframework.kafka.core.KafkaTemplate;\n"
FIELD = " private final KafkaTemplate<String, Ev> kafkaTemplate;\n"
MASS = "using MassTransit;\nservices.AddMassTransit(x => x.AddRider(r => {\n"


def _read(root: Path, files: dict[str, str]) -> dict:
    files = {("pom.xml" if any(f.endswith(".java") for f in files) else "app.csproj" if any(f.endswith(".cs") for f in files) else "pyproject.toml"): "<project/>" , **files}
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return extract_kafka_flow(root)


def _edges(graph: dict) -> set[str]:
    return {f"{e['kind']} {e['topic']}" + "".join(f" ({g})" for g in e.get("groups", [])) for e in graph["edges"]}


@pytest.mark.parametrize(("files", "expected"), [
    pytest.param({"A.java": SPRING + '@KafkaListener(topics = "multi", groupId = "g")\npublic class A {\n @KafkaHandler\n void a(OrderEvent e) {}\n @KafkaHandler\n void b(PayEvent e) {}\n}\n'},
                 {"consumes multi (g)"}, id="ecouteur-de-classe"),
    pytest.param({"A.java": SPRING + 'class A {\n @KafkaListener(id = "x", topicPartitions = { @TopicPartition(topic = "part", partitions = {"0", "1"}) })\n void a(Ev e) {}\n}\n'},
                 {"consumes part (x)"}, id="partitions"),
    pytest.param({"A.java": SPRING + 'class A {\n @KafkaListener(topics = {"topic-number-one-abcdefghijklmnop", "topic-number-two-abcdefghijklmnop", "topic-number-three-abcdefghijkl", "four"}, groupId = "g")\n void a(Ev e) {}\n}\n'},
                 {f"consumes {t} (g)" for t in ("topic-number-one-abcdefghijklmnop", "topic-number-two-abcdefghijklmnop", "topic-number-three-abcdefghijkl", "four")}, id="liste-longue"),
    pytest.param({"A.java": SPRING + "class A {\n" + FIELD + ' void s(Ev e) { kafkaTemplate.send(MessageBuilder.withPayload(e).setHeader(KafkaHeaders.TOPIC, "head").build()); }\n}\n'},
                 {"produces head"}, id="en-tete"),
    pytest.param({"A.java": SPRING + 'class A {\n private final KafkaTemplate<String, Ev> publisher;\n void s(Ev e) { publisher.send("named", e); }\n}\n'}, {"produces named"}, id="nom-libre"),
    pytest.param({"A.java": SPRING + "class A {\n" + FIELD + ' @Value("${none:fallback}") private String out;\n void s(Ev e) { kafkaTemplate.send(out, e); kafkaTemplate.sendDefault(e); }\n}\n',
                  "src/main/resources/application.properties": "spring.kafka.template.default-topic=dflt\n"}, {"produces fallback", "produces dflt"}, id="valeurs-par-defaut"),
    pytest.param({"A.java": SPRING + "class A {\n private final String dest;\n" + FIELD + ' A(@Value("${app.kafka.out}") String t) { this.dest = t; }\n void s(Ev e) { kafkaTemplate.send(dest, e); }\n}\n',
                  "src/main/resources/application.yml": "app:\n  kafka:\n    out: ctor\n"}, {"produces ctor"}, id="constructeur-et-cle-sans-topic"),
    pytest.param({"A.java": SPRING + 'class A {\n @KafkaListener(topics = "${app.orders.name}", groupId = "g")\n void a(Ev e) {}\n}\n',
                  "src/main/resources/application.yml": "app: {orders: {name: orders}}\n", "src/main/resources/application-dev.yml": "app: {orders: {name: orders-dev}}\n"},
                 {"consumes orders (g)"}, id="profil"),
    pytest.param({"A.java": 'import org.apache.kafka.streams.*;\nclass A {\n static final String OUT = "out";\n void t(StreamsBuilder b) { KStream<String, Ev> s = b.stream("in"); s.to(OUT); s.to(Topics.OTHER, Produced.with(a, c)); }\n}\n',
                  "Topics.java": 'class Topics { public static final String OTHER = "other"; }\n'}, {"consumes in", "produces out", "produces other"}, id="streams"),
    pytest.param({"A.java": 'import org.springframework.cloud.stream.function.StreamBridge;\nclass A {\n private final StreamBridge streamBridge;\n void s(Ev e) { streamBridge.send("orders-out-0", e); streamBridge.send("free", e); }\n}\n',
                  "src/main/resources/application.yml": "spring.cloud.stream.bindings:\n  orders-out-0: {destination: bridged}\n"}, {"produces bridged", "produces free"}, id="stream-bridge"),
    pytest.param({"A.java": 'import io.micronaut.configuration.kafka.annotation.*;\n@KafkaClient\npublic interface A {\n @Topic("mn")\n void s(@KafkaKey String k, Ev e);\n}\n',
                  "B.java": 'import io.micronaut.configuration.kafka.annotation.*;\n@KafkaListener(groupId = "g")\npublic class B {\n @Topic("mn")\n void r(Ev e) {}\n}\n'},
                 {"produces mn", "consumes mn (g)"}, id="micronaut"),
    pytest.param({"P.cs": 'namespace X;\npublic class P(IProducer<string, string> bus) {\n public Task S(string v) => bus.ProduceAsync("glob", new Message<string, string> { Value = v });\n}\n',
                  "GlobalUsings.cs": "global using Confluent.Kafka;\n"}, {"produces glob"}, id="using-global"),
    pytest.param({"P.cs": 'using Confluent.Kafka;\npublic class P {\n private readonly string _dest;\n public P(IConfiguration configuration) { _dest = configuration["Kafka:Out"]!; }\n'
                          ' public Task S() { return _producer.ProduceAsync(_dest, m); }\n public Task L() { var t = "local"; return _producer.ProduceAsync(t, m); }\n}\n',
                  "appsettings.json": '{"Kafka": {"Out": "conf"}}', "appsettings.Development.json": '{"Kafka": {"Out": "conf-dev"}}'}, {"produces conf", "produces local"}, id="champ-csharp"),
    pytest.param({"P.cs": 'using Confluent.Kafka;\npublic class P {\n static readonly string Name = Environment.GetEnvironmentVariable("T") ?? "env";\n IConsumer<string, string> c;\n'
                          ' void R() { c.Subscribe(Name); c.Subscribe(["a", "b"]); }\n}\n'}, {"consumes env", "consumes a", "consumes b"}, id="collection-csharp"),
    pytest.param({"P.cs": MASS + ' r.AddProducer<string, OrderPlaced>("mt");\n r.UsingKafka((c, k) => k.TopicEndpoint<string, OrderPlaced>("mt", "g", e => { }));\n}));\n'},
                 {"produces mt", "consumes mt (g)"}, id="masstransit"),
    pytest.param({"P.cs": 'using KafkaFlow;\nconst string t = "kf";\nservices.AddKafka(k => k.AddCluster(c => c.AddProducer("p", p => p.DefaultTopic(t)).AddConsumer(x => x.Topic(t).WithGroupId("g"))));\nawait producer.ProduceAsync("key", message);\n'},
                 {"produces kf", "consumes kf (g)"}, id="kafkaflow"),
    pytest.param({"a.py": 'from confluent_kafka import Producer, Consumer\np = Producer({})\np.produce(topic="kw", value=b"")\nconf = {"group.id": "g"}\nc = Consumer(conf)\nTOPICS = ["pa", "pb"]\nc.subscribe(TOPICS)\n'},
                 {"produces kw", "consumes pa (g)", "consumes pb (g)"}, id="python"),
])
def test_usual_forms_are_read(tmp_path: Path, files: dict[str, str], expected: set[str]) -> None:
    graph = _read(tmp_path, files)
    assert _edges(graph) == expected
    assert graph["unresolved"] == []


def test_quarkus_channels(tmp_path: Path) -> None:
    """Le topic vient de la configuration, ou du nom du canal ; un canal interne n'est pas un topic."""
    code = ('import org.eclipse.microprofile.reactive.messaging.*;\npublic class A {\n A(@Channel("fights") Emitter<Fight> e) {}\n'
            ' @Incoming("orders")\n @Outgoing("stats")\n public Stat on(Order o) { return null; }\n @Channel("stats") Multi<Stat> s;\n @Incoming("mails")\n void m(Mail m) {}\n}\n')
    conf = ("mp.messaging.outgoing.fights.connector=smallrye-kafka\nmp.messaging.outgoing.fights.topic=fight-events\n%test.mp.messaging.outgoing.fights.topic=t\n"
            "mp.messaging.incoming.orders.connector=smallrye-kafka\nmp.messaging.incoming.orders.group.id=g\nmp.messaging.incoming.mails.connector=smallrye-amqp\n")
    assert _edges(_read(tmp_path, {"A.java": code, "src/main/resources/application.properties": conf})) == {"produces fight-events", "consumes orders (g)"}


def test_rabbit_bindings_are_not_kafka(tmp_path: Path) -> None:
    files = {"A.java": "class A { @Bean Consumer<Ev> handle() { return e -> {}; } }\n", "src/main/resources/application.yml": "spring.cloud.stream.bindings:\n  handle-in-0: {destination: q}\n"}
    for binder, expected in (("rabbit", set()), ("kafka", {"consumes q"})):
        pom = f"<project><artifactId>spring-cloud-stream-binder-{binder}</artifactId></project>"
        assert _edges(_read(tmp_path / binder, {**files, "pom.xml": pom})) == expected


def test_binding_without_destination_takes_its_name(tmp_path: Path) -> None:
    files = {"pom.xml": "<project><artifactId>spring-cloud-stream-binder-kafka</artifactId></project>", "A.java": "class A { @Bean Function<Ev, Out> handle() { return e -> null; } }\n"}
    assert _edges(_read(tmp_path, files)) == {"consumes handle-in-0", "produces handle-out-0"}


def test_a_parameter_hides_the_field(tmp_path: Path) -> None:
    """Un nom reçu en paramètre n'est pas celui du champ homonyme : l'appel reste non résolu, et il est dit."""
    code = SPRING + "class A {\n private String dest = \"field\";\n" + FIELD + " void s(String dest, Ev e) { kafkaTemplate.send(dest, e); }\n}\n"
    graph = _read(tmp_path, {"A.java": code})
    assert _edges(graph) == set() and len(graph["unresolved"]) == 1


def test_other_templates_are_not_kafka(tmp_path: Path) -> None:
    code = SPRING + 'class A {\n void s(Ev e) { rabbitTemplate.send("exchange", e); jmsTemplate.send("queue", e); }\n}\n'
    assert _edges(_read(tmp_path, {"A.java": code})) == set()


def test_unreferenced_configuration_stays_out(tmp_path: Path) -> None:
    graph = _read(tmp_path, {"A.java": SPRING + 'class A {\n @KafkaListener(topics = "a", groupId = "${app.grp}")\n void a(Ev e) {}\n}\n',
                             "src/main/resources/application.yml": "app: {grp: g, other: secret-like-value}\n"})
    assert _edges(graph) == {"consumes a (g)"} and "secret-like-value" not in str(graph)
