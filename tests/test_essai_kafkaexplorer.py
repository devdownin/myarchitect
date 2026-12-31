"""Défauts vus en essayant MyArchitect sur KafkaExplorer : chaque test reprend la forme du code qui les a révélés."""

from __future__ import annotations

from pathlib import Path

from myarchitec.common.dockerfiles import is_dev_dockerfile, is_dockerfile
from myarchitec.common.redaction import FALLBACK_KIND, contains_unredacted_secret, html_secret_error, redact_text
from myarchitec.daa.generator import generate_daa
from myarchitec.dat.knowledge_builder import _build_security_posture
from myarchitec.repo_mcp.architecture_risks import declared_open
from myarchitec.repo_mcp.code_tables import code_tables
from myarchitec.repo_mcp.kafka_flow import extract_kafka_flow
from myarchitec.report_mcp.kafka_findings import kafka_flow_signals


def _write(root: Path, rel: str, text: str) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text, encoding="utf-8")


def test_own_mask_does_not_block_a_document() -> None:
    cell = "<td>ssl.truststore.password=•••</td><td>—</td>"
    assert contains_unredacted_secret(cell) == [] and html_secret_error(cell, "dat.html") is None
    # Le masque ne couvre que lui-même : une valeur collée derrière, ou dans la cellule d'après, reste détectée.
    assert contains_unredacted_secret("password=•••Azerty2024")
    for mask in ("•••", "abcd****…"):
        assert contains_unredacted_secret(f"<td>password={mask}</td><td>password=Azerty2024</td>")


def test_variable_before_a_powershell_line_end_is_not_a_secret() -> None:
    assert redact_text('"${existing}OPENROUTER_API_KEY=$Key`n"').redaction_count == 0
    assert redact_text('"API_KEY=Azerty2024`n"').redaction_count == 1


def test_development_value_is_a_default_not_a_leak() -> None:
    assert redact_text("MCP_AUTH_TOKEN=dev-only-mcp-token").secret_types == [FALLBACK_KIND]
    assert redact_text("MCP_AUTH_TOKEN=dev-9f8a7c6b5e4d").secret_types == ["secret_assignment"]


STORE = """package shop;
import java.sql.Connection;
public class Store {
  void init(Connection c) throws Exception {
    try (var s = c.createStatement()) {
      s.execute(
          "CREATE TABLE IF NOT EXISTS shop_result_v2 (id VARCHAR(64) PRIMARY KEY,"
              + " payload TEXT NOT NULL)");
      s.execute("CREATE INDEX IF NOT EXISTS shop_result_i ON shop_result_v2(id)");
      s.execute("CREATE TABLE shop.lease (name VARCHAR(64))");
    }
  }
}
"""


def test_tables_created_in_jdbc_are_named_in_the_daa(tmp_path: Path) -> None:
    repo = tmp_path / "shop"
    _write(repo, "pom.xml", "<project><artifactId>shop</artifactId></project>")
    _write(repo, "src/main/java/shop/Store.java", STORE)
    _write(repo, "src/test/java/shop/StoreTest.java", STORE)
    assert [(t["name"], t["path"], t["line"]) for t in code_tables(repo)] == [
        ("shop_result_v2", "src/main/java/shop/Store.java", 7), ("lease", "src/main/java/shop/Store.java", 10)]
    out = tmp_path / "daa"
    generate_daa(repo, output_dir=out)
    text = "\n".join(p.read_text(encoding="utf-8") for p in out.rglob("*.md"))
    assert "shop_result_v2" in text and "2 tables repérées, sans leurs colonnes" in text and "0 entité" not in text


def _posture(tmp_path: Path, boundaries: list[dict], deps: list[dict] | None = None, signals: dict | None = None) -> dict[str, tuple[str, str]]:
    posture = _build_security_posture({"heuristics": []}, signals or {}, {"dependencies": deps or []}, None,
                                      security_boundaries=boundaries, declared_open=declared_open(tmp_path))
    return {a.axis: (a.qualification.value, a.summary) for a in posture.axes}


def test_authentication_is_not_deduced_from_words(tmp_path: Path) -> None:
    axes = _posture(tmp_path, [], signals={"adrs": [{"title": "Security policy, JWT and role model"}]})
    assert axes["Authentification & autorisation"][0] == axes["RBAC & permissions"][0] == "UNKNOWN"
    axes = _posture(tmp_path, [], deps=[{"name": "nimbus-jose-jwt"}])
    assert axes["Authentification & autorisation"][0] == "UNKNOWN" and "nimbus-jose-jwt" in axes["Authentification & autorisation"][1]


def test_documented_absence_of_authentication_is_quoted(tmp_path: Path) -> None:
    _write(tmp_path, "SECURITY.md", "# This app has no authentication\n\n- It ships with **no authentication and no authorization**.\n")
    component = {"kind": "java_security_component", "symbol": "McpHttpAuthFilter", "path": "A.java", "start_line": 25, "details": {}}
    axes = _posture(tmp_path, [component])
    said = axes["Authentification & autorisation"][1]
    assert "`McpHttpAuthFilter`" in said and "« It ships with no authentication and no authorization » (SECURITY.md:3)" in said
    assert axes["RBAC & permissions"][0] == "UNKNOWN"
    assert _posture(tmp_path, [])["Authentification & autorisation"][0] == "DECLARED"
    _write(tmp_path, "SECURITY.md", "No authentication is required to read the documentation.\n")
    assert declared_open(tmp_path) is None


HISTORY = """package shop;
import org.apache.kafka.clients.consumer.Consumer;
public class History {
    static final String TOPIC = "shop.history";
    void append(String v) { producer.send(new ProducerRecord<>(TOPIC, "k", v)); }
    void read(Consumer<String, String> consumer) {
        var partitions = java.util.List.of(new TopicPartition(TOPIC, 0));
        consumer.assign(partitions);
        consumer.seekToBeginning(partitions);
        consumer.poll(timeout);%s
    }
}
"""


def test_reading_back_a_storage_topic_is_not_a_loop(tmp_path: Path) -> None:
    def rules(extra: str) -> set[str]:
        _write(tmp_path, "pom.xml", "<project><artifactId>shop</artifactId></project>")
        _write(tmp_path, "src/main/java/shop/History.java", HISTORY % extra)
        flow = extract_kafka_flow(tmp_path)
        assert {e["kind"] for e in flow["edges"]} == {"produces", "consumes"}
        return {s["rule_id"] for s in kafka_flow_signals(flow)}

    assert not rules("") & {"KAFKA-003", "KAFKA-005", "KAFKA-007"}
    # Des positions validées : c'est un vrai traitement, l'indice revient.
    assert "KAFKA-003" in rules("\n        consumer.commitSync();")


def test_dockerignore_and_development_images() -> None:
    assert all(is_dockerfile(n) for n in ("Dockerfile", "Dockerfile.release", "api.Dockerfile", "Containerfile"))
    assert not any(is_dockerfile(n) for n in ("Dockerfile.release.dockerignore", ".dockerignore", "docker-compose.yml"))
    assert is_dev_dockerfile("Dockerfile.dev-backend") and is_dev_dockerfile(".devcontainer/Dockerfile")
    assert not is_dev_dockerfile("Dockerfile.devices") and not is_dev_dockerfile("dev/Dockerfile")
