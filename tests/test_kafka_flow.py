"""Graphe des flux Kafka : services producteurs → topics → consommateurs, et accès base de données."""

from __future__ import annotations

from pathlib import Path

from myarchitec.repo_mcp.db_access import scan_file_for_database, summarize_database
from myarchitec.repo_mcp.kafka_flow import build_kafka_flow, database_label, extract_kafka_flow, load_kafka_flow
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces
from myarchitec.unified_mcp.server import create_unified_server

POM = "<project><artifactId>{name}</artifactId>{deps}</project>\n"
PG = "<dependency><groupId>org.postgresql</groupId><artifactId>postgresql</artifactId></dependency>"


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_shop(root: Path) -> Path:
    """Trois modules Maven : orders (JPA, produit), billing (JDBC, consomme et produit), notifier (sans base)."""
    _write(root, "pom.xml", POM.format(name="shop", deps=""))
    _write(root, "orders/pom.xml", POM.format(name="orders", deps=PG))
    _write(
        root,
        "orders/src/main/java/shop/orders/OrderService.java",
        """package shop.orders;
import jakarta.persistence.EntityManager;
import org.springframework.kafka.core.KafkaTemplate;
public class OrderService {
    void place(KafkaTemplate<String, String> kafkaTemplate) {
        kafkaTemplate.send("orders.created", id, json);
    }
}
""",
    )
    _write(root, "orders/src/main/resources/application.yml", "spring:\n  datasource:\n    url: jdbc:postgresql://db:5432/orders\n")
    _write(root, "billing/pom.xml", POM.format(name="billing", deps=""))
    _write(
        root,
        "billing/src/main/java/shop/billing/BillingListener.java",
        """package shop.billing;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.kafka.core.KafkaTemplate;
public class BillingListener {
    @KafkaListener(topics = "${billing.input-topic}")
    public void on(String order) {
        kafkaTemplate.send("invoices.issued", key, invoice);
    }
    @KafkaListener(topicPattern = "audit\\\\..*")
    public void audit(String any) { }
}
""",
    )
    _write(
        root,
        "billing/src/main/resources/application.yml",
        "billing:\n  input-topic: orders.created\n  dead-letter-topic: billing.dlq\nspring:\n  kafka:\n    consumer:\n      group-id: billing\n  datasource:\n    url: ${DB_URL:jdbc:mysql://db/billing}\n",
    )
    _write(root, "notifier/pom.xml", POM.format(name="notifier", deps=""))
    _write(
        root,
        "notifier/src/main/java/shop/notifier/Notifier.java",
        """package shop.notifier;
import org.apache.kafka.clients.consumer.KafkaConsumer;
public class Notifier {
    void run(KafkaConsumer<String, String> consumer) {
        props.put(ConsumerConfig.GROUP_ID_CONFIG, "notifier");
        consumer.subscribe(List.of("invoices.issued", "orders.created"));
        consumer.subscribe(topicsFromCaller);
    }
}
""",
    )
    # Un test n'est ni une base ni un flux du service.
    _write(root, "notifier/src/test/java/shop/notifier/NotifierTest.java", "import java.sql.Connection;\n")
    return root


def _service(graph: dict, name: str) -> dict:
    return next(s for s in graph["services"] if s["name"] == name)


def test_graphe_services_topics_bases(tmp_path: Path) -> None:
    graph = extract_kafka_flow(make_shop(tmp_path / "shop"))

    orders, billing, notifier = (_service(graph, n) for n in ("orders", "billing", "notifier"))
    assert orders["produces"] == ["orders.created"] and orders["consumes"] == []
    assert billing["consumes"] == ["orders.created"] and billing["produces"] == ["invoices.issued"]
    assert billing["configures"] == ["billing.dlq"]
    assert notifier["consumes"] == ["invoices.issued", "orders.created"]

    assert orders["database"]["detected"] is True
    assert orders["database"]["technologies"][0] == "PostgreSQL"
    assert {"JPA", "PostgreSQL"} <= set(orders["database"]["technologies"])
    assert billing["database"]["technologies"][0] == "MySQL"
    assert notifier["database"]["detected"] is False
    assert "ne prouve pas une absence" in notifier["database"]["note"]

    topics = {t["name"]: t for t in graph["topics"]}
    assert topics["orders.created"]["producers"] == ["orders"]
    assert topics["orders.created"]["consumers"] == ["billing", "notifier"]
    assert topics["billing.dlq"]["note"].startswith("seulement configuré")
    assert "aucun consommateur" in topics["invoices.issued"].get("note", "") or topics["invoices.issued"]["consumers"]

    reasons = sorted(u["reason"] for u in graph["unresolved"])
    assert reasons == ["motif de topics (topicPattern)", "« topicsFromCaller » non résolu"]
    assert graph["coverage"]["complete"] is False

    # Le groupe relie le code au cluster : celui de la configuration du service, celui posé dans le code.
    assert billing["consumer_groups"] == [{"group": "billing", "sites": ["billing/src/main/resources/application.yml:7"], "topics": ["orders.created"]}]
    assert [g["group"] for g in notifier["consumer_groups"]] == ["notifier"]
    consumes = {(e["service"], e["topic"]): e["groups"] for e in graph["edges"] if e["kind"] == "consumes"}
    assert consumes[("billing", "orders.created")] == ["billing"]
    assert consumes[("notifier", "invoices.issued")] == ["notifier"]

    mmd = graph["mermaid"]
    assert "svc_orders -->|produit| topic_orders_created" in mmd
    assert 'topic_orders_created -->|"consomme · billing"| svc_billing' in mmd
    assert "svc_billing -.-|configure| topic_billing_dlq" in mmd
    assert 'db_orders[("PostgreSQL / JPA")]' in mmd
    assert "db_notifier" not in mmd
    assert 'svc_notifier["notifier<br/><i>aucun accès BDD lu</i>"]' in mmd


def test_artefacts_mmd_json_png(tmp_path: Path) -> None:
    out = tmp_path / "out"
    graph = extract_kafka_flow(make_shop(tmp_path / "shop"), output_dir=out, render_png=True)
    arts = graph["artifacts"]
    assert Path(arts["mmd_files"][0]).read_text(encoding="utf-8") == graph["mermaid"]
    assert Path(arts["json_files"][0]).name == "kafka-flow.json"
    assert Path(arts["png_files"][0]).stat().st_size > 10_000


def test_extract_spec_surfaces_nomme_le_service_de_chaque_entree(tmp_path: Path) -> None:
    res = extract_specification_surfaces(make_shop(tmp_path / "shop"))
    services = {e["service"] for e in res["surfaces"]["messaging_and_events"]}
    assert services == {"orders", "billing", "notifier"}


def test_indices_de_base() -> None:
    def scan(tmp: Path, rel: str, text: str) -> list[dict]:
        _write(tmp, rel, text)
        return scan_file_for_database(tmp / rel, rel)

    import tempfile

    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        assert [s["technology"] for s in scan(tmp, "a/Repo.java", "interface R extends JpaRepository<A, Long> {}")] == ["Spring Data"]
        assert [s["technology"] for s in scan(tmp, "a/Ctx.cs", "class C : DbContext {}")] == ["EF Core"]
        assert [s["technology"] for s in scan(tmp, "a/db.py", "from sqlalchemy import create_engine\n")] == ["SQLAlchemy"]
        props = scan(tmp, "application.properties", "spring.data.mongodb.uri=mongodb://u:secret@h/db\n")
        assert props[0]["technology"] == "MongoDB" and "secret" not in props[0]["detail"]
        custom = scan(tmp, "application.yml", "app:\n  history:\n    jdbc-url: jdbc:postgresql://h/db\n    empty-url: ''\n")
        assert [s["technology"] for s in custom] == ["PostgreSQL"]
        assert scan(tmp, "application.yml", "app:\n  history:\n    jdbc-url: ''\n") == []
        assert scan(tmp, "src/test/java/A.java", "import java.sql.Connection;") == []
        assert scan(tmp, "other.yml", "spring.datasource.url: jdbc:h2:mem\n") == []


def test_libelle_de_base_et_pilote_declare() -> None:
    db = summarize_database(
        [{"path": "A.java", "line": 1, "technology": "JDBC", "kind": "code", "detail": "import java.sql.Connection"}],
        ["PostgreSQL"],
    )
    assert database_label(db) == "JDBC (pilote PostgreSQL)"
    # Un pilote seul ne prouve pas un accès.
    assert summarize_database([], ["PostgreSQL"])["detected"] is False


def test_graphe_sans_lecture_de_fichiers() -> None:
    events = [
        {"kind": "kafka_listener", "service": "a", "path": "A.java", "start_line": 3,
         "details": {"annotation": 'topics = {"x.one", "x.two"}, groupId = "g"'}},
        {"kind": "kafka_listener", "service": "a", "path": "A.java", "start_line": 9,
         "details": {"annotation": "topics = Topics.ALL"}},
        {"kind": "kafka_producer", "service": "b", "path": "B.java", "start_line": 4,
         "details": {"call": "KafkaTemplate.send", "topic_expression": "p.getTopic()", "candidates": ["y.1", "y.2"]}},
        {"kind": "kafka_topic_config", "service": "b", "path": "B.java", "start_line": 1,
         "details": {"property": "app.topic", "topic": "z.default", "source": "java_default"}},
    ]
    graph = build_kafka_flow(events, {})
    assert {t["name"] for t in graph["topics"]} == {"x.one", "x.two"}
    reasons = [u["reason"] for u in graph["unresolved"]]
    assert "topics donnés par une constante (Topics.ALL)" in reasons
    assert "« p.getTopic() » non résolu (valeurs possibles : y.1, y.2)" in reasons
    # Un défaut de classe de configuration n'est pas une arête « configure ».
    assert all(e["topic"] != "z.default" for e in graph["edges"])


def test_groupes_de_consommateurs() -> None:
    from myarchitec.repo_mcp.kafka_topics import (
        extract_java_consumer_groups,
        extract_properties_groups,
        extract_yaml_groups,
        listener_group,
    )

    assert listener_group('topics = "a", groupId = "g1"') == "g1"
    assert listener_group('id = "l1", topics = "a"') == "l1"
    assert listener_group('id = "l1", idIsGroup = false, topics = "a"') is None
    assert listener_group('topics = "a"') is None

    java = """import org.apache.kafka.clients.consumer.ConsumerConfig;
class C {
    static final String GROUP = "orders-reader";
    void f() {
        props.put(ConsumerConfig.GROUP_ID_CONFIG, GROUP);
        props.put("group.id", prefix + session);
        props.put(StreamsConfig.APPLICATION_ID_CONFIG, "stream-app");
        group.groupId();
    }
}
"""
    found = [(e["start_line"], e["details"]) for e in extract_java_consumer_groups(java, "C", "C.java")]
    assert found == [
        (5, {"call": "group.id", "group": "orders-reader", "constant": "GROUP"}),
        (6, {"call": "group.id", "group_expression": "prefix + session"}),
        (7, {"call": "application.id", "group": "stream-app"}),
    ]

    yml = "spring:\n  kafka:\n    consumer:\n      group-id: ${GROUP:shop}\n    streams:\n      application-id: shop-streams\n  cloud:\n    stream:\n      bindings:\n        in:\n          group: binder\napp:\n  kafka:\n    group.id: ${G}\n"
    groups = [(e["start_line"], e["details"].get("group") or e["details"]["group_expression"]) for e in extract_yaml_groups(yml, "a.yml")]
    assert groups == [(4, "shop"), (6, "shop-streams"), (11, "binder"), (14, "${G}")]
    assert extract_properties_groups("spring.kafka.consumer.group-id=p1\nother.id=x\n", "a.properties")[0]["details"]["group"] == "p1"

    # Un identifiant calculé n'est pas deviné : il rend le relevé partiel.
    events = [
        {"kind": "kafka_listener", "service": "a", "path": "A.java", "start_line": 3,
         "details": {"annotation": 'topics = "t.one", groupId = "${app.group}"', "group_id": "${app.group}"}},
        {"kind": "kafka_group_config", "service": "a", "path": "a.yml", "start_line": 2,
         "details": {"property": "app.group", "group": "resolved-g"}},
        {"kind": "kafka_consumer_group", "service": "b", "path": "B.java", "start_line": 7,
         "details": {"call": "group.id", "group_expression": "prefix + session"}},
    ]
    graph = build_kafka_flow(events, {})
    assert graph["edges"][0]["groups"] == ["resolved-g"]
    assert [u["reason"] for u in graph["unresolved"]] == ["identifiant de groupe « prefix + session » non résolu"]
    assert "1 groupe(s) de consommateurs sans identifiant lisible" in graph["coverage"]["reasons"]


def test_outil_mcp_declare() -> None:
    server = create_unified_server("read-only")
    import asyncio

    tools = asyncio.run(server.list_tools())
    names = {t.name for t in (tools.tools if hasattr(tools, "tools") else tools)}
    assert "kafka_flow_graph" in names


def test_cli_kafka_flow(tmp_path: Path, capsys) -> None:
    from myarchitec.cli import main

    rc = main(["kafka-flow", str(make_shop(tmp_path / "shop")), "--out", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert rc == 0
    assert "- orders : produit ['orders.created'], consomme — ; BDD : PostgreSQL, JPA" in out
    assert "- notifier : produit —, consomme ['invoices.issued', 'orders.created'] ; BDD : aucun accès lu" in out
    assert (tmp_path / "out" / "evidence" / "diagrams" / "kafka-flow.mmd").is_file()


def test_architecture_map_integre_le_graphe(tmp_path: Path) -> None:
    from myarchitec.repo_mcp.architecture import build_architecture_map

    out = tmp_path / "out"
    amap = build_architecture_map(make_shop(tmp_path / "shop"), output_dir=out)
    assert amap["kafka_flow"]["topics"] and "artifacts" not in amap["kafka_flow"]
    assert amap["diagrams_mermaid"]["kafka_flow"] == amap["kafka_flow"]["mermaid"]
    assert any(f.endswith("kafka-flow.mmd") for f in amap["artifacts"]["mmd_files"])
    assert (out / "work" / "kafka-flow.json").is_file()


def test_architecture_map_sans_kafka_n_ecrit_rien(tmp_path: Path) -> None:
    from myarchitec.repo_mcp.architecture import build_architecture_map

    repo = tmp_path / "plain"
    _write(repo, "pom.xml", POM.format(name="plain", deps=""))
    _write(repo, "src/main/java/a/A.java", "package a;\npublic class A { void f() { } }\n")
    out = tmp_path / "out"
    amap = build_architecture_map(repo, output_dir=out)
    assert amap["kafka_flow"] is None
    assert "kafka_flow" not in amap["diagrams_mermaid"]
    assert not (out / "work" / "kafka-flow.json").exists()
    assert not (out / "evidence" / "diagrams" / "kafka-flow.mmd").exists()


def test_rapports_word_markdown_html(tmp_path: Path) -> None:
    from docx import Document

    from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
    from myarchitec.report_mcp.report_generator import generate_report
    from myarchitec.report_mcp.spec_docx_generator import _find_audit_diagrams

    out = tmp_path / "out"
    bootstrap_audit_workspace(make_shop(tmp_path / "shop"), out, project_name="Shop", render_png=True)
    files = generate_report(out / "audit-results.json", out, skip_validation=True)["generated_files"]

    doc = Document(files["docx"])
    texts = [p.text for p in doc.paragraphs]
    assert "Flux Kafka par service" in texts
    assert any("source : kafka-flow.png" in t for t in texts)
    table = next(t for t in doc.tables if t.rows[0].cells[0].text == "Service")
    rows = {r.cells[0].text: [c.text for c in r.cells] for r in table.rows[1:]}
    assert rows["orders"] == ["orders", "orders.created", "—", "—", "PostgreSQL / JPA", "0"]
    assert rows["notifier"][3:5] == ["notifier", "aucun accès lu"]

    md = Path(files["md"]).read_text(encoding="utf-8")
    assert "## Flux Kafka par service" in md and "| orders | orders.created | — | — | PostgreSQL / JPA | 0 |" in md

    html = Path(files["html"]).read_text(encoding="utf-8")
    assert 'id="sec-kafka"' in html and 'href="#sec-kafka"' in html and 'id="kafkaFlowTable"' in html

    captions = [c for _, c in _find_audit_diagrams(out / "audit-results.json")]
    assert any(c.startswith("Flux Kafka") for c in captions)


def test_constats_d_audit_tires_du_graphe(tmp_path: Path) -> None:
    from myarchitec.report_mcp.kafka_findings import kafka_flow_signals

    shop = make_shop(tmp_path / "shop")
    # notifier pointe la base d'orders ; billing relit ses propres reprises.
    _write(shop, "notifier/src/main/resources/application.properties",
           "spring.datasource.url=jdbc:postgresql://appuser:s3cret@DB:5432/orders?ssl=true\n")
    _write(
        shop,
        "billing/src/main/java/shop/billing/Retry.java",
        """package shop.billing;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.kafka.core.KafkaTemplate;
public class Retry {
    @KafkaListener(topics = "billing.retry")
    public void retry(String order) {
        kafkaTemplate.send("billing.retry", key, order);
    }
}
""",
    )
    flow = extract_kafka_flow(shop)
    notifier = _service(flow, "notifier")
    assert notifier["database"]["targets"][0]["target"] == "postgresql://db:5432/orders"
    assert "s3cret" not in str(flow)

    signals = {s["rule_id"]: s for s in kafka_flow_signals(flow)}
    assert signals["KAFKA-001"]["title"] == "Base partagée entre services : postgresql://db:5432/orders"
    assert signals["KAFKA-001"]["structural"] is True
    assert {m["path"] for m in signals["KAFKA-001"]["matches"]} == {
        "orders/src/main/resources/application.yml", "notifier/src/main/resources/application.properties"}
    assert signals["KAFKA-002"]["title"].endswith("billing.dlq")
    assert "consommateur externe" in signals["KAFKA-002"]["observation"]
    assert signals["KAFKA-003"]["title"] == "Service qui consomme son propre topic : billing ↔ billing.retry"
    assert len(signals["KAFKA-003"]["matches"]) == 2
    assert kafka_flow_signals(None) == []

    # Dans le brouillon d'audit : constats candidats, à confirmer par un humain.
    from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace

    out = tmp_path / "out"
    bootstrap_audit_workspace(shop, out, project_name="Shop")
    import json

    results = json.loads((out / "audit-results.json").read_text(encoding="utf-8"))
    kafka = [f for f in results["findings"] if "Base partagée" in f["title"] or "File de rejets" in f["title"]
             or "propre topic" in f["title"]]
    assert {tuple(f["related_requirements"]) for f in kafka} == {("STD-002",), ("STD-014",), ("STD-013",)}
    assert all(f["origin"] == "deterministic" and f["human_review"]["status"] == "pending" for f in kafka)
    shared = next(f for f in kafka if "Base partagée" in f["title"])
    assert shared["confidence"] == "medium" and len(shared["proofs"]) == 2
    assert all("s3cret" not in p["excerpt"] for p in shared["proofs"])


def test_constats_d_absence_tires_du_graphe(tmp_path: Path) -> None:
    from myarchitec.report_mcp.kafka_findings import kafka_flow_signals

    def svc(name: str, produces=(), consumes=(), configures=()) -> dict:
        return {"name": name, "produces": list(produces), "consumes": list(consumes),
                "configures": list(configures), "database": {}}

    def edge(service: str, topic: str, kind: str, groups=None) -> dict:
        row = {"service": service, "topic": topic, "kind": kind, "sites": [f"{service}/App.java:3"]}
        if kind == "consumes":
            row["groups"] = groups or []
        return row

    flow = {
        "services": [
            svc("orders", produces=["orders.created", "orders.audit"]),
            svc("billing", produces=["billing.retry-5s"], consumes=["orders.created", "billing.retry-5s"]),
            svc("ledger", consumes=["orders.created"], configures=["ledger.dlq"]),
        ],
        "topics": [
            {"name": "orders.created", "producers": ["orders"], "consumers": ["billing", "ledger"]},
            {"name": "orders.audit", "producers": ["orders"], "consumers": []},
            {"name": "billing.retry-5s", "producers": ["billing"], "consumers": ["billing"]},
            {"name": "ledger.dlq", "producers": [], "consumers": [], "configured_by": ["ledger"]},
        ],
        "edges": [
            edge("orders", "orders.created", "produces"), edge("orders", "orders.audit", "produces"),
            edge("billing", "orders.created", "consumes", ["billing"]),
            edge("billing", "billing.retry-5s", "produces"), edge("billing", "billing.retry-5s", "consumes", ["billing"]),
            edge("ledger", "orders.created", "consumes"),
        ],
        "unresolved": [],
    }
    signals = {(s["rule_id"], s["title"].rsplit(" : ", 1)[-1]): s for s in kafka_flow_signals(flow)}
    rules = sorted(k for k in signals if k[0] >= "KAFKA-004")
    assert rules == [("KAFKA-004", "orders"), ("KAFKA-006", "billing"), ("KAFKA-007", "ledger")]
    assert "orders.audit" in signals[("KAFKA-004", "orders")]["observation"]
    assert "orders.created" not in signals[("KAFKA-004", "orders")]["observation"].split("et aucun")[0]
    assert all(not s["structural"] for k, s in signals.items() if k[0] >= "KAFKA-004")

    # Un groupe resté illisible dans le service : l'absence de groupe ne se conclut plus.
    flow["unresolved"] = [{"service": "ledger", "role": "groupe", "reason": "x"}]
    assert ("KAFKA-007", "ledger") not in {(s["rule_id"], s["title"].rsplit(" : ", 1)[-1])
                                          for s in kafka_flow_signals(flow)}

    # Sur « shop » : notifier lit sans aucune file de rejets ni de reprise.
    shop_signals = kafka_flow_signals(extract_kafka_flow(make_shop(tmp_path / "shop")))
    assert [s["title"] for s in shop_signals if s["rule_id"] == "KAFKA-005"] == [
        "Lectures sans file de rejets visible : notifier"]


def test_grands_graphes_regroupes_et_vues_filtrees(tmp_path: Path) -> None:
    from starlette.testclient import TestClient

    from myarchitec.repo_mcp.kafka_flow import filter_kafka_flow, render_mermaid
    from myarchitec.web_ui import create_studio_app

    events = []
    for i in range(30):
        events.append({"kind": "kafka_producer", "service": "orders", "path": "o/A.java", "start_line": i + 1,
                       "details": {"topic": f"orders.v{i}"}})
        events.append({"kind": "kafka_consumer", "service": "billing", "path": "b/B.java", "start_line": i + 1,
                       "details": {"topic": f"orders.v{i}"}})
    for i in range(15):
        events.append({"kind": "kafka_producer", "service": "audit", "path": "a/C.java", "start_line": i + 1,
                       "details": {"topic": f"audit-e{i}"}})
    events.append({"kind": "kafka_producer", "service": "audit", "path": "a/C.java", "start_line": 99,
                   "details": {"topic": "lonely"}})
    graph = build_kafka_flow(events, {})
    assert len(graph["topics"]) == 46
    # Au-delà de 40 topics : un nœud par famille, et le nombre de topics sur chaque arête.
    assert "%% Vue regroupée : 46 topics en 3 familles" in graph["mermaid"]
    assert '"orders.* · 30 topics"' in graph["mermaid"]
    assert 'svc_orders -->|"produit ×30"| fam_orders' in graph["mermaid"]
    assert '"lonely"' in graph["mermaid"]
    assert "Vue regroupée" not in render_mermaid(graph, "none")

    view = filter_kafka_flow(graph, ["audit"])
    assert {t["name"] for t in view["topics"]} == {f"audit-e{i}" for i in range(15)} | {"lonely"}
    assert [s["name"] for s in view["services"]] == ["audit"]
    assert view["view"]["of_topics"] == 46 and "pas absent" in view["view"]["note"]
    view = filter_kafka_flow(graph, topic_prefix="orders.v1")
    assert len(view["topics"]) == 11 and {s["name"] for s in view["services"]} == {"orders", "billing"}
    assert "Vue regroupée" not in view["mermaid"]

    # Sur disque : le .mmd regroupé, le détail à côté, et le JSON complet même pour une vue.
    repo = tmp_path / "big"
    for i in range(45):
        _write(repo, f"svc/src/main/java/shop/P{i}.java",
               "package shop;\nimport org.springframework.kafka.core.KafkaTemplate;\n"
               f"class P{i} {{ KafkaTemplate<String, String> template; void s() {{ template.send(\"fam{i % 3}.t{i}\", x); }} }}\n")
    _write(repo, "svc/pom.xml", "<project/>\n")
    out = tmp_path / "audit-output" / "big"
    res = extract_kafka_flow(repo, output_dir=out, topic_prefix="fam1.")
    assert len(res["topics"]) == 15
    assert (out / "evidence" / "diagrams" / "kafka-flow-detail.mmd").exists() is False
    assert len(load_kafka_flow(out)["topics"]) == 45
    extract_kafka_flow(repo, output_dir=out)
    assert (out / "evidence" / "diagrams" / "kafka-flow-detail.mmd").is_file()

    client = TestClient(create_studio_app(reports_dir=tmp_path / "audit-output", allow_exec=False))
    r = client.get("/api/kafka-flow", params={"rel_dir": "big", "topic_prefix": "fam2.", "group": "none"})
    assert r.status_code == 200 and len(r.json()["topics"]) == 15
    assert r.json()["view"]["of_topics"] == 45
    assert client.get("/api/kafka-flow", params={"rel_dir": "../etc"}).status_code == 403
    assert client.get("/api/kafka-flow", params={"rel_dir": "nothing"}).status_code == 404


def test_types_des_messages_et_catalogue_des_evenements(tmp_path: Path) -> None:
    repo = tmp_path / "events"
    _write(repo, "pom.xml", POM.format(name="events", deps=""))
    _write(
        repo,
        "src/main/java/shop/Orders.java",
        """package shop;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.kafka.core.KafkaTemplate;
import org.apache.kafka.clients.producer.ProducerRecord;
public class Orders {
    private final KafkaTemplate<String, shop.events.OrderCreated> kafkaTemplate;
    private final KafkaTemplate<String, String> auditTemplate;
    void place() {
        kafkaTemplate.send("orders.created", id, event);
        auditTemplate.send("orders.audit", id, json);
        producer.send(new ProducerRecord<String, Invoice>("invoices.issued", id, invoice));
    }
    @KafkaListener(topics = "orders.created", groupId = "billing")
    public void on(@Payload OrderCreated evt, @Header(KafkaHeaders.RECEIVED_KEY) String key) { }
    @KafkaListener(topics = "invoices.issued")
    void batch(List<ConsumerRecord<String, Invoice>> records) { }
}
""",
    )
    _write(repo, "src/main/avro/order.avsc",
           '{"type": "record", "name": "OrderCreated", "namespace": "shop.events", "fields": ['
           '{"name": "line", "type": {"type": "record", "name": "OrderLine", "fields": []}}]}')
    graph = extract_kafka_flow(repo)

    types = {(e["topic"], e["kind"]): e["message_types"] for e in graph["edges"]}
    assert types[("orders.created", "produces")] == ["OrderCreated"]
    assert types[("orders.created", "consumes")] == ["OrderCreated"]
    assert types[("invoices.issued", "produces")] == ["Invoice"]
    assert types[("invoices.issued", "consumes")] == ["Invoice"]
    # String ne dit rien de l'événement : pas de type plutôt qu'un type vide de sens.
    assert types[("orders.audit", "produces")] == []

    events = {e["type"]: e for e in graph["events"]}
    assert events["OrderCreated"] == {"type": "OrderCreated", "topics": ["orders.created"], "producers": ["events"],
                                      "consumers": ["events"], "schema": "src/main/avro/order.avsc"}
    assert "schema" not in events["Invoice"]
    assert 'topic_orders_created{{"orders.created<br/><small>OrderCreated</small>"}}' in graph["mermaid"]


def test_catalogue_des_evenements_en_tableau() -> None:
    from myarchitec.repo_mcp.kafka_flow import kafka_events_table

    headers, rows = kafka_events_table({"events": [
        {"type": "OrderCreated", "topics": ["orders.created"], "producers": ["orders"], "consumers": [],
         "schema": "order.avsc"},
        {"type": "Invoice", "topics": ["invoices"], "producers": [], "consumers": ["billing"]}]})
    assert headers[0] == "Type de message"
    assert rows == [["OrderCreated", "orders.created", "orders", "—", "order.avsc"],
                    ["Invoice", "invoices", "—", "billing", "aucun .avsc lu"]]


def test_csharp_et_python(tmp_path: Path) -> None:
    repo = tmp_path / "poly"
    _write(repo, "Billing/Billing.csproj", "<Project Sdk=\"Microsoft.NET.Sdk\"></Project>\n")
    _write(
        repo,
        "Billing/Worker.cs",
        """using Confluent.Kafka;
namespace Billing;
public class Worker {
    private const string Invoices = "invoices.issued";
    private readonly IProducer<string, InvoiceIssued> _producer;
    private readonly IConsumer<string, OrderCreated> _consumer;
    public void Run(IConfiguration configuration) {
        var config = new ConsumerConfig { GroupId = "billing-dotnet", BootstrapServers = "k:9092" };
        _consumer.Subscribe(new[] { "orders.created", configuration["Kafka:AuditTopic"] });
        // _producer.Produce("commented.out", msg);
        _producer.Produce(Invoices, new Message<string, InvoiceIssued> { Key = id, Value = inv });
        await _producer.ProduceAsync(topicFromCaller, msg);
    }
}
""",
    )
    _write(repo, "Billing/appsettings.json", '{"Kafka": {"AuditTopic": "billing.audit"}}\n')
    _write(repo, "notifier/pyproject.toml", "[project]\nname = 'notifier'\n")
    _write(
        repo,
        "notifier/app/main.py",
        """import os
from kafka import KafkaConsumer, KafkaProducer
from confluent_kafka import Consumer

ALERTS = "alerts.sent"
consumer = KafkaConsumer("invoices.issued", group_id="notifier", bootstrap_servers="k:9092")
producer = KafkaProducer()
producer.send(ALERTS, value=b"x")
producer.send(os.getenv("DLQ_TOPIC", "notifier.dlq"), value=b"x")
dlq_consumer = Consumer({"group.id": os.environ["GROUP"], "bootstrap.servers": "k"})
dlq_consumer.subscribe([settings.orders_topic])
""",
    )
    graph = extract_kafka_flow(repo)
    billing, notifier = _service(graph, "Billing"), _service(graph, "notifier")
    assert billing["consumes"] == ["billing.audit", "orders.created"]
    assert billing["produces"] == ["invoices.issued"]
    assert [g["group"] for g in billing["consumer_groups"]] == ["billing-dotnet"]
    assert notifier["consumes"] == ["invoices.issued"]
    assert notifier["produces"] == ["alerts.sent", "notifier.dlq"]
    assert [g["group"] for g in notifier["consumer_groups"]] == ["notifier"]

    reasons = sorted(u["reason"] for u in graph["unresolved"])
    assert reasons == [
        "identifiant de groupe « os.environ['GROUP'] » non résolu",
        "« settings.orders_topic » non résolu",
        "« topicFromCaller » non résolu",
    ]
    types = {(e["service"], e["topic"], e["kind"]): e["message_types"] for e in graph["edges"]}
    assert types[("Billing", "invoices.issued", "produces")] == ["InvoiceIssued"]
    assert types[("Billing", "orders.created", "consumes")] == ["OrderCreated"]
    # Le topic produit par Billing en C# est lu par notifier en Python : le graphe les relie.
    topic = next(t for t in graph["topics"] if t["name"] == "invoices.issued")
    assert topic["producers"] == ["Billing"] and topic["consumers"] == ["notifier"]


def test_typescript_kafkajs(tmp_path: Path) -> None:
    repo = tmp_path / "ts"
    _write(repo, "notifier/package.json", '{"name": "notifier"}\n')
    _write(
        repo,
        "notifier/src/worker.ts",
        """import { Kafka } from 'kafkajs';
const ALERTS = 'alerts.sent';
export const Topics = { Orders: 'orders.created', Dlq: 'notifier.dlq' };
const kafka = new Kafka({ clientId: 'n', brokers: ['k:9092'] });
const consumer = kafka.consumer({ groupId: 'notifier-js' });
const producer = kafka.producer();
await consumer.subscribe({ topics: [Topics.Orders, 'invoices.issued'], fromBeginning: true });
await consumer.subscribe({ topic: /audit\\..*/ });
// await producer.send({ topic: 'commented.out', messages });
await producer.send({ topic: ALERTS, messages: [{ value: 'x' }] });
await producer.send({ topic: process.env.RETRY_TOPIC ?? 'notifier.retry', messages });
await producer.sendBatch({ topicMessages: [{ topic: Topics.Dlq, messages }, { topic: this.target, messages }] });
""",
    )
    _write(repo, "web/src/app.ts", "const producer = { send: (x) => x };\nproducer.send({ topic: 'not.kafka' });\n")
    graph = extract_kafka_flow(repo)
    notifier = _service(graph, "notifier")
    assert notifier["consumes"] == ["invoices.issued", "orders.created"]
    assert notifier["produces"] == ["alerts.sent", "notifier.dlq", "notifier.retry"]
    assert [g["group"] for g in notifier["consumer_groups"]] == ["notifier-js"]
    groups = {(e["topic"]): e.get("groups") for e in graph["edges"] if e["kind"] == "consumes"}
    assert groups["orders.created"] == ["notifier-js"]
    # Sans import de kafkajs, un « producer.send » n'est pas un envoi Kafka.
    assert "not.kafka" not in [t["name"] for t in graph["topics"]]
    reasons = sorted(u["reason"] for u in graph["unresolved"])
    assert reasons == ["motif « /audit\\..*/ »", "« this.target » non résolu"]


def test_spring_cloud_stream_fonctionnel(tmp_path: Path) -> None:
    repo = tmp_path / "scs"
    _write(repo, "billing/pom.xml", "<project/>\n")
    _write(
        repo,
        "billing/src/main/java/shop/Billing.java",
        """package shop;
import java.util.function.Function;
import java.util.function.Consumer;
public class Billing {
    @Bean
    public Function<Message<OrderCreated>, InvoiceIssued> invoice() { return o -> null; }
    @Bean
    public Consumer<PaymentReceived> settle() { return p -> {}; }
    @Bean
    public Consumer<String> legacy() { return s -> {}; }
}
""",
    )
    _write(
        repo,
        "billing/src/main/resources/application.yml",
        """spring:
  cloud:
    function:
      definition: invoice;settle
    stream:
      bindings:
        invoice-in-0:
          destination: orders.created
          group: billing
        invoice-out-0:
          destination: invoices.issued
        settle-in-0:
          destination: ${PAYMENTS_TOPIC}
        legacy-in-0:
          destination: legacy.events
""",
    )
    _write(repo, "audit/pom.xml", "<project/>\n")
    _write(
        repo,
        "audit/src/main/java/shop/Audit.java",
        "package shop;\npublic class Audit {\n    @Bean\n    public Consumer<AuditEvent> record() { return e -> {}; }\n}\n",
    )
    _write(
        repo,
        "audit/src/main/resources/application.properties",
        "spring.cloud.stream.bindings.record-in-0.destination=invoices.issued\n",
    )
    graph = extract_kafka_flow(repo)
    billing, audit = _service(graph, "billing"), _service(graph, "audit")
    assert billing["consumes"] == ["orders.created"]
    assert billing["produces"] == ["invoices.issued"]
    # « legacy » n'est pas dans la définition : sa destination est écrite, rien ne dit qu'elle est lue.
    assert billing["configures"] == ["legacy.events"]
    # Sans définition, la seule fonction du service est liée automatiquement.
    assert audit["consumes"] == ["invoices.issued"]
    edges = {(e["service"], e["topic"], e["kind"]): e for e in graph["edges"]}
    assert edges[("billing", "orders.created", "consumes")]["groups"] == ["billing"]
    assert edges[("billing", "orders.created", "consumes")]["message_types"] == ["OrderCreated"]
    assert edges[("billing", "invoices.issued", "produces")]["message_types"] == ["InvoiceIssued"]
    assert edges[("audit", "invoices.issued", "consumes")]["message_types"] == ["AuditEvent"]
    assert [u["reason"] for u in graph["unresolved"]] == [
        "destination du binding settle-in-0 « ${PAYMENTS_TOPIC} » non résolue"
    ]


def test_spring_cloud_stream_ancien_style(tmp_path: Path) -> None:
    repo = tmp_path / "legacy"
    _write(repo, "shared/pom.xml", "<project/>\n")
    _write(
        repo,
        "shared/src/main/java/shop/ShopChannels.java",
        """package shop;
public interface ShopChannels {
    String PAYMENTS = "payments-in";
    @Input(PAYMENTS)
    SubscribableChannel payments();
    @Output
    MessageChannel refunds();
}
""",
    )
    _write(repo, "billing/pom.xml", "<project/>\n")
    _write(
        repo,
        "billing/src/main/java/shop/Billing.java",
        """package shop;
@EnableBinding({Processor.class, ShopChannels.class})
public class Billing {
    @StreamListener(Processor.INPUT)
    @SendTo(Processor.OUTPUT)
    public InvoiceIssued handle(OrderCreated order) { return null; }
    @StreamListener(ShopChannels.PAYMENTS)
    public void pay(Message<PaymentReceived> p) {}
}
""",
    )
    _write(
        repo,
        "billing/src/main/resources/application.yml",
        """spring:
  cloud:
    stream:
      bindings:
        input: {destination: orders.created, group: billing}
        output: {destination: invoices.issued}
        payments-in: {destination: payments.received}
        refunds: {destination: refunds.issued}
        unknown: {destination: never.bound}
""",
    )
    graph = extract_kafka_flow(repo)
    billing = _service(graph, "billing")
    assert billing["consumes"] == ["orders.created", "payments.received"]
    assert billing["produces"] == ["invoices.issued", "refunds.issued"]
    # Un binding qu'aucune interface liée ne déclare reste une destination écrite, pas un flux.
    assert billing["configures"] == ["never.bound"]
    edges = {(e["topic"], e["kind"]): e for e in graph["edges"]}
    assert edges[("orders.created", "consumes")]["groups"] == ["billing"]
    assert edges[("orders.created", "consumes")]["message_types"] == ["OrderCreated"]
    assert edges[("payments.received", "consumes")]["message_types"] == ["PaymentReceived"]


def test_constantes_partagees_entre_fichiers(tmp_path: Path) -> None:
    """Un nom de topic rangé dans un module partagé n'est plus « non résolu » chez qui l'importe."""
    repo = tmp_path / "shared"
    _write(repo, "common/pom.xml", "<project/>\n")
    _write(
        repo,
        "common/src/main/java/shop/common/Topics.java",
        """package shop.common;
public final class Topics {
    public static final String ORDERS = "orders.created";
    public static final String INVOICES = "invoices.issued";
    public static final class Groups { public static final String BILLING = "billing"; }
}
""",
    )
    _write(repo, "other/pom.xml", "<project/>\n")
    _write(
        repo,
        "other/src/main/java/shop/other/Topics.java",
        "package shop.other;\npublic final class Topics {\n    public static final String INVOICES = \"invoices.v2\";\n}\n",
    )
    _write(repo, "billing/pom.xml", "<project/>\n")
    _write(
        repo,
        "billing/src/main/java/shop/billing/Billing.java",
        """package shop.billing;
import static shop.common.Topics.ORDERS;
import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.kafka.core.KafkaTemplate;
import shop.common.Topics;
public class Billing {
    private KafkaTemplate<String, String> template;
    @KafkaListener(topics = Topics.ORDERS, groupId = Topics.Groups.BILLING)
    public void on(String m) {
        template.send(Topics.INVOICES, m);
        template.send(ORDERS, m);
    }
}
""",
    )
    _write(repo, "notifier/package.json", '{"name": "notifier"}\n')
    _write(repo, "notifier/src/topics.ts", "export const TOPICS = { Alerts: 'alerts.sent' };\nexport const DLQ = 'notifier.dlq';\n")
    _write(
        repo,
        "notifier/src/worker.ts",
        """import { Kafka } from 'kafkajs';
import { TOPICS, DLQ } from './topics';
const producer = new Kafka({ brokers: [] }).producer();
await producer.send({ topic: TOPICS.Alerts, messages });
await producer.send({ topic: DLQ, messages });
""",
    )
    _write(repo, "audit/pyproject.toml", "[project]\nname = 'audit'\n")
    _write(repo, "audit/app/topics.py", 'AUDIT = "audit.events"\n')
    _write(
        repo,
        "audit/app/main.py",
        "from kafka import KafkaProducer\nfrom app import topics\nproducer = KafkaProducer()\nproducer.send(topics.AUDIT, b'x')\n",
    )
    graph = extract_kafka_flow(repo)
    billing = _service(graph, "billing")
    assert billing["consumes"] == ["orders.created"]
    assert billing["produces"] == ["orders.created"]
    assert [g["group"] for g in billing["consumer_groups"]] == ["billing"]
    assert _service(graph, "notifier")["produces"] == ["alerts.sent", "notifier.dlq"]
    assert _service(graph, "audit")["produces"] == ["audit.events"]
    # Deux classes Topics nomment INVOICES autrement : on montre les deux valeurs, on n'en choisit aucune.
    [miss] = graph["unresolved"]
    assert miss["reason"] == "« Topics.INVOICES » non résolu (valeurs possibles : invoices.issued, invoices.v2)"


def test_import_du_croisement_cluster_en_constats_candidats(tmp_path: Path) -> None:
    """Le résultat réel de kafka_topology_crosscheck sur le dépôt « shop » et un vrai cluster Kafka."""
    import json

    from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
    from myarchitec.report_mcp.kafka_crosscheck import import_kafka_crosscheck

    shop = make_shop(tmp_path / "shop")
    out = tmp_path / "out"
    bootstrap_audit_workspace(shop, out, project_name="Shop")
    fixture = Path(__file__).parent / "fixtures" / "kafka_topology_crosscheck_shop.json"

    report = import_kafka_crosscheck(fixture, out, source_path=shop)
    assert report["source_verified"] is True and report["requirement"] == "STD-013"
    assert report["findings"] == [
        "[Croisement cluster] Topic produit dans le code, vide dans le cluster : invoices.issued",
        "[Croisement cluster] Consommateur du code sans groupe actif : notifier sur invoices.issued",
        "[Croisement cluster] Consommateur du code sans groupe actif : notifier sur orders.created",
        "[Croisement cluster] Groupe du cluster que le code ne déclare pas : legacy-reporting sur orders.created",
    ]
    results = json.loads((out / "audit-results.json").read_text(encoding="utf-8"))
    imported = [f for f in results["findings"] if f["title"].startswith("[Croisement cluster]")]
    assert all(f["origin"] == "tool" and f["human_review"]["status"] == "pending" for f in imported)
    notifier = next(f for f in imported if "notifier sur orders.created" in f["title"])
    assert notifier["proofs"][0]["path"] == "notifier/src/main/java/shop/notifier/Notifier.java"
    assert "consumer.subscribe" in notifier["proofs"][0]["excerpt"]
    # Le code a des appels sans nom : le groupe non déclaré reste une déduction de faible confiance.
    legacy = next(f for f in imported if "legacy-reporting" in f["title"])
    assert legacy["confidence"] == "low" and "relevé du code est partiel" in legacy["observation"]
    assert (out / "evidence" / "tools" / "kafka-topology-crosscheck.json").is_file()

    # Réimporter ne double rien ; sans source lisible, aucune preuve, donc aucun constat.
    import_kafka_crosscheck(fixture, out, source_path=shop)
    again = json.loads((out / "audit-results.json").read_text(encoding="utf-8"))
    assert len([f for f in again["findings"] if f["title"].startswith("[Croisement cluster]")]) == 4
    blind = import_kafka_crosscheck(fixture, out, source_path=tmp_path / "absent")
    assert blind["findings"] == [] and blind["source_verified"] is False


def test_import_du_croisement_ne_conclut_pas_d_un_releve_partiel(tmp_path: Path) -> None:
    from myarchitec.report_mcp.kafka_crosscheck import kafka_crosscheck_findings

    crosscheck = {"declared": [], "flows": {"read": True, "rows": [
        {"service": "a", "role": "consomme", "topic": "t", "groups": ["g"], "verdict": "GROUP_NOT_FOUND_PARTIAL"},
        {"service": "a", "role": "consomme", "topic": "u", "groups": [], "verdict": "GROUP_UNKNOWN"},
        {"service": "a", "role": "produit", "topic": "v", "verdict": "SIZE_UNMEASURED"}]}}
    findings, skipped = kafka_crosscheck_findings(crosscheck, None, "STD-013")
    assert findings == []
    assert [s["reason"] for s in skipped] == [
        "groupe non retrouvé dans un relevé partiel",
        "groupe non lu dans le code : comparaison impossible",
        "taille non mesurée"]
    _, unread = kafka_crosscheck_findings({"declared": [], "flows": {"read": False, "reason": "outil absent"}}, None, None)
    assert unread == [{"title": "flux par service", "reason": "outil absent"}]


def test_sources_avec_bom_utf8(tmp_path: Path) -> None:
    """Visual Studio écrit les .cs et appsettings.json avec un BOM : ils doivent être lus comme les autres."""
    repo = tmp_path / "bom"
    _write(repo, "Billing/Billing.csproj", "<Project Sdk=\"Microsoft.NET.Sdk\"></Project>\n")
    worker = repo / "Billing" / "Worker.cs"
    worker.write_bytes(
        "\ufeffusing Confluent.Kafka;\n"
        "public class Worker {\n"
        "    private readonly IConsumer<string, string> _consumer;\n"
        "    public void Run(IConfiguration configuration) {\n"
        "        _consumer.Subscribe(new[] { \"orders.created\", configuration[\"Kafka:AuditTopic\"] });\n"
        "    }\n"
        "}\n".encode("utf-8")
    )
    (repo / "Billing" / "appsettings.json").write_bytes(
        "\ufeff{\"Kafka\": {\"AuditTopic\": \"billing.audit\"}}\n".encode("utf-8")
    )
    graph = extract_kafka_flow(repo)
    assert _service(graph, "Billing")["consumes"] == ["billing.audit", "orders.created"]


def test_import_du_croisement_en_ligne_par_l_outil_mcp_avec_la_fiche(tmp_path: Path) -> None:
    """Argos Supervisor transmet le croisement tel quel : pas de fichier, et la fiche de revue sort du même appel."""
    import asyncio
    import json

    from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
    from myarchitec.unified_mcp.server import create_unified_server

    shop = make_shop(tmp_path / "shop")
    out = tmp_path / "out"
    bootstrap_audit_workspace(shop, out, project_name="Shop")
    crosscheck = json.loads(
        (Path(__file__).parent / "fixtures" / "kafka_topology_crosscheck_shop.json").read_text(encoding="utf-8"))
    server = create_unified_server(profile="read-only")

    def call(**args):
        return asyncio.run(server.call_tool("import_kafka_crosscheck", {"output_dir": str(out), **args}))

    done = call(crosscheck=crosscheck, source_path=str(shop), export_sheet=True)
    assert done.is_error is False
    report = done.structured_content
    assert len(report["findings"]) == 4
    sheet = Path(report["review_sheet"]["review_sheet_path"])
    assert sheet.is_file() and "legacy-reporting" in sheet.read_text(encoding="utf-8")

    # L'un des deux, jamais les deux ni aucun ; un croisement échoué n'archive rien.
    both = call(crosscheck=crosscheck, crosscheck_path="x.json").structured_content
    neither = call().structured_content
    failed = call(crosscheck={"error": "Argos Architect n'a pas pu lire le dépôt"}).structured_content
    assert both["error"]["code"] == neither["error"]["code"] == "INVALID_INPUT"
    assert "pas abouti" in failed["error"]["message"]
    # Un fichier illisible est une erreur d'entrée, pas une exception : le code nommé n'existait pas.
    unreadable = tmp_path / "bad.json"
    unreadable.write_text("{ pas du json", encoding="utf-8")
    assert call(crosscheck_path=str(unreadable)).structured_content["error"]["code"] == "INVALID_INPUT"
