"""Graphe des flux Kafka : services producteurs → topics → consommateurs, et accès base de données."""

from __future__ import annotations

from pathlib import Path

from myarchitec.repo_mcp.db_access import scan_file_for_database, summarize_database
from myarchitec.repo_mcp.kafka_flow import build_kafka_flow, database_label, extract_kafka_flow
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
        "billing:\n  input-topic: orders.created\n  dead-letter-topic: billing.dlq\nspring:\n  datasource:\n    url: ${DB_URL:jdbc:mysql://db/billing}\n",
    )
    _write(root, "notifier/pom.xml", POM.format(name="notifier", deps=""))
    _write(
        root,
        "notifier/src/main/java/shop/notifier/Notifier.java",
        """package shop.notifier;
import org.apache.kafka.clients.consumer.KafkaConsumer;
public class Notifier {
    void run(KafkaConsumer<String, String> consumer) {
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

    mmd = graph["mermaid"]
    assert "svc_orders -->|produit| topic_orders_created" in mmd
    assert "topic_orders_created -->|consomme| svc_billing" in mmd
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
