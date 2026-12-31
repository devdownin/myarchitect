"""Faits faux ou manquants relevés dans les documents de KafkaExplorer."""

from __future__ import annotations

import json
from pathlib import Path

from myarchitec.daa.generator import generate_daa
from myarchitec.dat.block_facts import block_role
from myarchitec.dat.runtime_topology import build_runtime_topology
from myarchitec.dex.facts import collect_facts
from myarchitec.repo_mcp.conformity import delivery_proofs
from myarchitec.repo_mcp.external_hosts import external_hosts
from myarchitec.repo_mcp.kafka_flow import extract_kafka_flow, kafka_client_tables
from myarchitec.repo_mcp.purpose import readme_purpose
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces
from myarchitec.repo_mcp.topology import discover_project_topology
from myarchitec.report_mcp.spec_bootstrap import _assign_http_domains


def _write(root: Path, rel: str, text: str) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text, encoding="utf-8")


def test_readme_purpose_goes_past_the_slogan() -> None:
    head = "# Shop\n\n### Explore. Buy.\n\n**Watch your shop. Query it like a database.**\n\n---\n\n"
    text = "Shop answers these questions from a browser, one screen at a time.\n"
    assert readme_purpose(head + text + "\n## Start\n") == (text.strip(), 9)
    # Sans paragraphe rédigé, l'accroche vaut mieux que rien ; une rubrique d'installation ne dit rien de l'objet.
    found = readme_purpose(head + "## Start\n\nRun the container and open the page in a browser.\n")
    assert found and found[0].startswith("Watch your shop")
    assert readme_purpose("# Shop\n\n## Start\n\nOpen the page in a browser and log in to it.\n") is None


def test_each_application_keeps_its_own_bricks(tmp_path: Path) -> None:
    _write(tmp_path, "pom.xml", "<project><artifactId>shop</artifactId><dependencies><dependency><artifactId>spring-boot-starter-web</artifactId></dependency></dependencies></project>")
    _write(tmp_path, "services/model/pyproject.toml", '[project]\nname = "model"\ndependencies = ["fastapi"]\n')
    _write(tmp_path, "src/main/webapp/package.json", json.dumps({"name": "kafka-shop-ui", "homepage": "https://kafka.exemple.fr", "dependencies": {"react": "19.0.0"}}))
    apps = {a["path"]: a for a in discover_project_topology(tmp_path)["applications"]}
    assert "FastAPI" not in apps["."]["frameworks"] and "FastAPI" in apps["services/model"]["frameworks"]
    assert apps["src/main/webapp"]["brokers"] == [] and "React" in apps["src/main/webapp"]["frameworks"]


def test_block_counts_what_it_serves_and_receives() -> None:
    route = {"kind": "spring_http", "path": "src/A.java"}
    surfaces = {"endpoints": [route, {"kind": "mcp_tool", "path": "src/T.java"}, {"kind": "fastapi", "path": "services/model/app.py"}],
                "messaging_and_events": [{"kind": "kafka_consumer", "path": "src/A.java", "details": {"topic": "a"}},
                                         {"kind": "kafka_client", "path": "src/A.java"}, {"kind": "kafka_producer", "path": "src/A.java"}]}
    assert block_role(["."], surfaces, [], nested=["services/model"]) == "Expose 1 route HTTP ; offre 1 outil MCP ; traite 1 message (`.`)."


def test_jobs_started_by_the_code_are_read(tmp_path: Path) -> None:
    _write(tmp_path, "src/main/java/shop/Lag.java", """package shop;
import java.util.concurrent.ScheduledExecutorService;
class Lag {
  void start(ScheduledExecutorService s) {
    s.scheduleAtFixedRate(this::refresh, 10, 30, SECONDS);
    // s.scheduleAtFixedRate(this::old, 10, 30, SECONDS);
  }
}
""")
    jobs = extract_specification_surfaces(tmp_path)["surfaces"]["scheduled_and_async_jobs"]
    assert [(j["kind"], j["symbol"], j["start_line"]) for j in jobs] == [("java_executor", "Lag.refresh", 5)]


def test_public_hosts_come_from_the_configuration(tmp_path: Path) -> None:
    _write(tmp_path, "src/main/resources/application.yml", "ia:\n  base-url: https://openrouter.ai/api/v1\nregistre:\n  url: http://localhost:8081\nstock:\n  url: http://stock.shop.svc.cluster.local/\n"
                                                           "doc:\n  note: https://doc.fr/x\n")
    _write(tmp_path, "Api/appsettings.json", '{"Paie": {"BaseAddress": "https://api.paie.fr/v2"}}')
    assert [(h["host"], h["line"]) for h in external_hosts(tmp_path)] == [("api.paie.fr", 1), ("openrouter.ai", 2)]


HELPER = """package shop;
import org.apache.kafka.clients.consumer.ConsumerConfig;
public final class Groups {
  static void configure(Properties props) {
    props.put(ConsumerConfig.ENABLE_AUTO_COMMIT_CONFIG, "false");
  }
}
"""
READER = """package shop;
import org.apache.kafka.clients.consumer.ConsumerConfig;
import org.apache.kafka.clients.consumer.KafkaConsumer;
public class Reader%s {
  void read() {
    Properties props = new Properties();
    Groups.configure(props);
    props.put(ConsumerConfig.AUTO_OFFSET_RESET_CONFIG, "earliest");
    var consumer = new KafkaConsumer<>(props);
    consumer.subscribe(java.util.List.of("orders"));
  }
}
"""


def test_settings_given_by_a_helper_class_belong_to_the_client(tmp_path: Path) -> None:
    _write(tmp_path, "pom.xml", "<project><artifactId>shop</artifactId></project>")
    _write(tmp_path, "src/main/java/shop/Groups.java", HELPER)
    for n in ("A", "B"):
        _write(tmp_path, f"src/main/java/shop/Reader{n}.java", READER % n)
    _write(tmp_path, "src/main/resources/application.yml", "kafka:\n  bootstrap-servers: localhost:9092\n")
    tables = kafka_client_tables(extract_kafka_flow(tmp_path))
    rows = {r[1].split(".")[0]: r for r in tables[0][3]}
    assert "Groups" not in rows and "enable.auto.commit=false" in rows["ReaderA"][2]
    assert "max.poll.records=500" in rows["ReaderA"][3] and rows["ReaderB"][3] == "comme ReaderA.read (consommateur)"
    said = " ".join(c for t in tables[1:] for r in t[3] for c in r)
    assert "validées automatiquement" not in said and "sans variable" not in said and "adresse locale par défaut" in said


def test_compose_reset_and_variable_image(tmp_path: Path) -> None:
    _write(tmp_path, "docker-compose.yml", "services:\n  model:\n    build: ./model\n  kafka:\n    image: ${KAFKA_IMAGE:-apache/kafka:4.4.0}\n")
    _write(tmp_path, "compose.demo.yml", "services:\n  model:\n    build: !reset null\n")
    topology, diagrams = build_runtime_topology(tmp_path)
    assert topology and not any("null" in i for w in topology.workloads for i in w.images)
    assert {e.technology for d in diagrams for e in d.elements if e.name == "kafka"} == {"kafka:4.4.0"}


def test_wildcard_is_not_a_domain() -> None:
    tagged = [{"item": {"symbol": "SpaController.missing", "details": {"route": "/api/**"}}}]
    _assign_http_domains(tagged)
    assert tagged[0]["domain"] == "Spa"


def test_sbom_and_attestation_are_found_in_the_ci(tmp_path: Path) -> None:
    _write(tmp_path, ".github/workflows/release.yml", """on: push
jobs:
  image:
    runs-on: ubuntu-latest
    steps:
      - uses: docker/build-push-action@v6
        with: {push: true, sbom: true}
      - uses: actions/attest-build-provenance@v2
""")
    sbom, signed = delivery_proofs(tmp_path)
    assert [s["path"] for s in (*sbom, *signed)] == [".github/workflows/release.yml"] * 2


def test_operations_need_the_java_of_the_image(tmp_path: Path) -> None:
    _write(tmp_path, "pom.xml", "<project><artifactId>shop</artifactId><properties><java.version>21</java.version></properties></project>")
    _write(tmp_path, "Dockerfile", "FROM eclipse-temurin:25-jre-alpine\nUSER app\n")
    assert [(v["version"], v["evidence_path"]) for v in collect_facts(tmp_path)["versions"] if v["technology"] == "Java"] == [("25", "Dockerfile:1")]


def test_package_cycle_is_a_group_not_a_path(tmp_path: Path) -> None:
    _write(tmp_path, "pom.xml", "<project><artifactId>shop</artifactId></project>")
    for name, other in (("a", "b"), ("b", "a")):
        _write(tmp_path, f"src/main/java/shop/{name}/{name.upper()}.java", f"package shop.{name};\nimport shop.{other}.{other.upper()};\npublic class {name.upper()} {{}}\n")
    out = tmp_path / "out"
    generate_daa(tmp_path, output_dir=out)
    text = "\n".join(p.read_text(encoding="utf-8") for p in out.rglob("*.md"))
    assert "1 cycle de dépendances" in text and "l'ordre ne dit rien" in text and "` → `" not in text
