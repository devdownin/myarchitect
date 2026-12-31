"""Preuves de conformité : un dépôt exemplaire sort conforme, et chaque défaut introduit retire la conformité visée."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from myarchitec.common.models import AuditResults
from myarchitec.repo_mcp.conformity import CLUES, RULES, assess
from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
from myarchitec.report_mcp.state import set_human_review_status
from myarchitec.report_mcp.validator import validate_results

SHA = "@" + "a1b2c3d4e5" * 4
SRC = "src/main/java/com/acme/"
TST = "src/test/java/com/acme/"

GOOD: dict[str, str] = {
    "pom.xml": """<project><modelVersion>4.0.0</modelVersion>
  <parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId><version>3.5.0</version></parent>
  <groupId>com.acme</groupId><artifactId>orders</artifactId><version>1.0.0</version>
  <dependencies>
    <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-actuator</artifactId></dependency>
    <dependency><groupId>org.flywaydb</groupId><artifactId>flyway-core</artifactId></dependency>
    <dependency><groupId>org.postgresql</groupId><artifactId>postgresql</artifactId></dependency>
  </dependencies>
</project>
""",
    SRC + "App.java": "package com.acme;\n@SpringBootApplication\npublic class App { public static void main(String[] a) { SpringApplication.run(App.class, a); } }\n",
    SRC + "domain/Order.java": """package com.acme.domain;
import java.util.UUID;
public class Order {
  private final UUID id;
  private final int quantity;
  public Order(UUID id, int quantity) {
    if (quantity < 1) { throw new IllegalArgumentException("quantité"); }
    this.id = id; this.quantity = quantity;
  }
  public int price(int unit) { return quantity > 10 ? unit * quantity * 9 / 10 : unit * quantity; }
  public UUID id() { return id; }
}
""",
    SRC + "app/OrderService.java": """package com.acme.app;
import com.acme.domain.Order;
@Service
public class OrderService {
  private static final Logger log = LoggerFactory.getLogger(OrderService.class);
  private final OrderRepository orders;
  public OrderService(OrderRepository orders) { this.orders = orders; }
  public int price(Order order) {
    try {
      return orders.unit(order.id()) * order.price(1);
    } catch (DataAccessException e) {
      log.error("prix illisible pour {}", order.id(), e);
      throw new PriceException("prix", e);
    }
  }
}
""",
    SRC + "data/OrderEntity.java": "package com.acme.data;\n@Entity\npublic class OrderEntity { @Id private Long id; }\n",
    SRC + "data/OrderRepository.java": "package com.acme.data;\npublic interface OrderRepository extends JpaRepository<OrderEntity, Long> {\n  int unit(UUID id);\n}\n",
    SRC + "web/OrderRequest.java": "package com.acme.web;\npublic record OrderRequest(@NotNull UUID product, @Min(1) int quantity) {}\n",
    SRC + "web/OrderResponse.java": "package com.acme.web;\npublic record OrderResponse(UUID id, int price) {}\n",
    SRC + "web/OrderController.java": """package com.acme.web;
@RestController
public class OrderController {
  private final OrderService service;
  public OrderController(OrderService service) { this.service = service; }
  @PostMapping("/orders")
  public ResponseEntity<OrderResponse> create(@Valid @RequestBody OrderRequest request) { return null; }
  @GetMapping("/orders/{id}")
  public OrderResponse get(@PathVariable UUID id) { return null; }
}
""",
    SRC + "web/Errors.java": """package com.acme.web;
@RestControllerAdvice
public class Errors extends ResponseEntityExceptionHandler {
  @ExceptionHandler(Exception.class)
  public ProblemDetail any(Exception e) { return ProblemDetail.forStatus(500); }
}
""",
    "src/main/resources/application.yml": """spring:
  jpa:
    hibernate:
      ddl-auto: validate
management:
  endpoints:
    web:
      exposure:
        include: health,prometheus
""",
    "src/main/resources/db/migration/V1__init.sql": "CREATE TABLE orders (id BIGINT PRIMARY KEY);\n",
    TST + "app/OrderServiceTest.java": """package com.acme.app;
class OrderServiceTest {
  @Test
  void price() { assertEquals(3, new OrderService(repository).price(order)); }
}
""",
    TST + "data/OrderRepositoryTest.java": """package com.acme.data;
class OrderRepositoryTest {
  @Container static PostgreSQLContainer<?> db = new PostgreSQLContainer<>("postgres:17");
  @Autowired OrderRepository orders;
  @Test
  void unit() { assertThat(orders.unit(id)).isEqualTo(2); }
}
""",
    TST + "ArchitectureTest.java": "package com.acme;\n@AnalyzeClasses(packages = \"com.acme\")\nclass ArchitectureTest {\n  @ArchTest static final ArchRule layers = layeredArchitecture();\n}\n",
    "Dockerfile": 'FROM eclipse-temurin:21-jre\nCOPY app.jar /app.jar\nUSER 1000\nENTRYPOINT ["java", "-XX:MaxRAMPercentage=75", "-jar", "/app.jar"]\n',
    "k8s/orders.yml": """apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders
spec:
  template:
    spec:
      containers:
        - name: orders
          image: registry.acme.io/orders:1.0.0
          livenessProbe:
            httpGet: {path: /actuator/health/liveness, port: 8080}
          readinessProbe:
            httpGet: {path: /actuator/health/readiness, port: 8080}
          securityContext:
            runAsNonRoot: true
          resources:
            requests: {cpu: 100m, memory: 512Mi}
            limits: {memory: 512Mi}
""",
    ".github/workflows/ci.yml": f"""name: ci
on: [push, pull_request]
permissions:
  contents: read
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout{SHA}
      - run: ./mvnw verify
      - run: ./mvnw checkstyle:check
      - uses: aquasecurity/trivy-action{SHA}
        with:
          scan-type: fs
""",
    ".github/workflows/release.yml": f"""name: release
on:
  push:
    tags: ["v*"]
permissions:
  contents: read
  packages: write
  id-token: write
  attestations: write
jobs:
  image:
    runs-on: ubuntu-latest
    steps:
      - uses: docker/build-push-action{SHA}
        with:
          push: true
          sbom: true
      - uses: actions/attest-build-provenance{SHA}
""",
}


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _compliant(root: Path) -> set[str]:
    return {k for k, v in assess(root).items() if v["compliant"]}


def test_an_exemplary_repository_proves_every_decidable_requirement(tmp_path: Path) -> None:
    found = assess(_write(tmp_path, GOOD))
    assert {k: v["missing"] for k, v in found.items() if v["decidable"] and v["missing"]} == {}
    assert {k for k, v in found.items() if v["compliant"]} == set(RULES)
    for v in found.values():
        for check in v["proved"]:
            for site in check["sites"]:
                assert 1 <= site["line"] <= len((tmp_path / site["path"]).read_text(encoding="utf-8").splitlines())


CI, REL, K8S, YML, POM = ".github/workflows/ci.yml", ".github/workflows/release.yml", "k8s/orders.yml", "src/main/resources/application.yml", "pom.xml"
SERVICE, WEB, ERRORS = SRC + "app/OrderService.java", SRC + "web/OrderController.java", SRC + "web/Errors.java"


@pytest.mark.parametrize(("req", "path", "old", "new"), [
    # Domaine
    ("STD-003", SRC + "domain/Order.java", "import java.util.UUID;", "import java.util.UUID;\nimport org.springframework.stereotype.Component;"),
    ("STD-003", SRC + "domain/Order.java", "import java.util.UUID;", "import java.util.UUID;\nimport com.acme.data.OrderEntity;"),
    ("STD-003", SRC + "domain/Order.java", "public class Order", "@jakarta.persistence.Entity public class Order"),
    # Injection et état
    ("STD-005", SERVICE, "private final OrderRepository orders;", "@Autowired private OrderRepository orders;"),
    ("STD-005", SERVICE, "private final OrderRepository orders;", 'private final OrderRepository orders;\n  @Value("${x}") String x;'),
    ("STD-005", SERVICE, "private final OrderRepository orders;", "private final OrderRepository orders;\n  static int count;"),
    ("STD-005", SERVICE, "private final OrderRepository orders;", "private final OrderRepository orders;\n  static final Map<String, String> CACHE = new HashMap<>();"),
    ("STD-005", SRC + "Tool.kt", "", "class Tool\n"),
    ("STD-005", "api/main.py", "", "from fastapi import FastAPI\n"),
    # Erreurs
    ("STD-006", SERVICE, 'log.error("prix illisible pour {}", order.id(), e);\n      throw new PriceException("prix", e);', "return 0;"),
    ("STD-006", SERVICE, 'log.error("prix illisible pour {}", order.id(), e);\n      throw new PriceException("prix", e);', 'log.error("prix illisible");\n return 0;'),
    ("STD-006", SERVICE, 'log.error("prix illisible pour {}", order.id(), e);\n      throw new PriceException("prix", e);', "// throw new PriceException(e);\n return 0;"),
    ("STD-006", ERRORS, "@RestControllerAdvice", ""),
    # API
    ("STD-008", WEB, "@Valid ", ""),
    ("STD-008", WEB, "public OrderResponse get", "public OrderEntity get"),
    ("STD-008", WEB, "public OrderResponse get", "public ResponseEntity<?> get"),
    ("STD-008", WEB, "@PathVariable UUID id", "@PathVariable String id"),
    ("STD-008", WEB, "@PathVariable UUID id", "@RequestParam int amount"),
    ("STD-008", SRC + "web/OrderResponse.java", "int price", "List<OrderEntity> lines"),
    ("STD-008", SRC + "web/OrderRequest.java", "@NotNull UUID product, @Min(1) int quantity", "UUID product, int quantity"),
    ("STD-009", ERRORS, "public ProblemDetail any", "public Map<String, String> any"),
    ("STD-009", ERRORS, "Exception.class", "OrderException.class"),
    ("STD-009", WEB, "create(@Valid @RequestBody OrderRequest request) { return null; }",
     'create(@Valid @RequestBody OrderRequest request) { return ResponseEntity.badRequest().body("non"); }'),
    ("STD-009", YML, "spring:\n", "server:\n  error:\n    include-stacktrace: always\nspring:\n"),
    # Schéma
    ("STD-010", YML, "ddl-auto: validate", "ddl-auto: update"),
    ("STD-010", "src/main/resources/application-prod.properties", "", "spring.jpa.hibernate.ddl-auto=create\n"),
    ("STD-010", K8S, "          livenessProbe:", "          env:\n            - name: SPRING_JPA_HIBERNATE_DDL_AUTO\n              value: update\n          livenessProbe:"),
    ("STD-010", YML, "spring:\n", "spring:\n  flyway:\n    enabled: false\n"),
    ("STD-010", YML, "spring:\n", "spring:\n  config:\n    import: 'configserver:http://config'\n"),
    ("STD-010", POM, "<version>3.5.0</version>", "<version>4.1.0</version>"),
    ("STD-010", POM, "flyway-core", "autre"),
    ("STD-010", "web/package.json", "", '{"dependencies": {"typeorm": "1.0.0"}}'),
    # Livraison
    ("STD-021", "Dockerfile", "eclipse-temurin:21-jre", "eclipse-temurin"),
    ("STD-021", "Dockerfile", "USER 1000\n", ""),
    ("STD-021", "Dockerfile", "USER 1000", "USER $APP_USER"),
    ("STD-021", "build/Dockerfile", "", "FROM alpine\n"),
    ("STD-021", K8S, "orders:1.0.0", "orders:latest"),
    ("STD-021", "web/package.json", "", '{"dependencies": {"react": "^19.0.0"}}'),
    ("STD-021", POM, "<artifactId>postgresql</artifactId>", "<artifactId>postgresql</artifactId><version>[42,43)</version>"),
    ("STD-021", CI, "scan-type: fs", "scan-type: config"),
    ("STD-021", CI, "      - uses: aquasecurity/trivy-action", "      - if: false\n        uses: aquasecurity/trivy-action"),
    ("STD-021", CI, "      - uses: aquasecurity/trivy-action", "      - continue-on-error: true\n        uses: aquasecurity/trivy-action"),
    ("STD-024", K8S, "/actuator/health/readiness", "/actuator/health/liveness"),
    ("STD-024", K8S, "readinessProbe", "startupProbe"),
    ("STD-024", YML, "health,prometheus", "health,env"),
    ("STD-024", K8S, "image: registry.acme.io/orders:1.0.0", "image: postgres:17"),
    ("STD-024", "charts/x/templates/d.yaml", "", "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: {{ .Values.name }}\n"),
    # Tests
    ("STD-025", TST + "app/OrderServiceTest.java", "assertEquals(3, new OrderService(repository).price(order));", "new OrderService(repository).price(order);"),
    ("STD-025", TST + "app/OrderServiceTest.java", "new OrderService(repository)", "mock(OrderService.class)"),
    ("STD-025", TST + "app/OrderServiceTest.java", "@Test", "@Disabled @Test"),
    ("STD-026", TST + "data/OrderRepositoryTest.java", 'new PostgreSQLContainer<>("postgres:17")', "null"),
    ("STD-026", POM, "  </dependencies>", "<dependency><groupId>com.h2database</groupId><artifactId>h2</artifactId></dependency></dependencies>"),
    ("STD-026", CI, "./mvnw verify", "./mvnw verify -DskipTests"),
    ("STD-026", CI, "[push, pull_request]", "[push]"),
    ("STD-027", TST + "ArchitectureTest.java", "@ArchTest static final ArchRule", "static final Object"),
    ("STD-027", CI, "./mvnw checkstyle:check", "echo ok"),
    ("STD-027", CI, "./mvnw checkstyle:check", "./mvnw checkstyle:check || true"),
    # Chaîne de livraison
    ("SC-001", REL, "          sbom: true\n", ""),
    ("SC-001", REL, "actions/attest-build-provenance", "actions/checkout"),
    ("SC-001", ".github/workflows/lib.yml", "", "on: push\njobs:\n  x:\n    steps:\n      - run: mvn deploy\n"),
    ("SC-002", CI, f"actions/checkout{SHA}", "actions/checkout@v5"),
    ("SC-002", CI, "permissions:\n  contents: read\n", ""),
    ("SC-002", CI, "permissions:\n  contents: read\n", "permissions: write-all\n"),
    ("SC-002", CI, "- run: ./mvnw verify", "- run: ./mvnw verify -Dkey=${{ secrets.CLOUD_KEY }}"),
    ("SC-002", "ci.yml", "", "trigger:\n  - main\npool:\n  vmImage: ubuntu-latest\nsteps:\n  - script: make\n"),
    ("ECO-001", K8S, "            limits: {memory: 512Mi}\n", ""),
    ("ECO-001", "Dockerfile", '"-XX:MaxRAMPercentage=75", ', ""),
])
def test_one_defect_is_enough_to_lose_the_conclusion(tmp_path: Path, req: str, path: str, old: str, new: str) -> None:
    files = dict(GOOD)
    if old:
        assert old in files[path]
        files[path] = files[path].replace(old, new)
    else:
        files[path] = new
    found = assess(_write(tmp_path, files))[req]
    assert not found["compliant"]
    assert found["missing"] and all(m["why"] for m in found["missing"])


def test_an_empty_repository_proves_nothing(tmp_path: Path) -> None:
    assert _compliant(_write(tmp_path, {"README.md": "# Rien\n"})) == set()


def test_clues_never_conclude(tmp_path: Path) -> None:
    root = _write(tmp_path, {**GOOD, "SECURITY.md": "Écrire à securite@acme.io\n", "app.properties": "server.shutdown=graceful\n"})
    found = assess(root)
    assert not set(CLUES) & set(RULES)
    assert found["STD-018"]["proved"] and not found["STD-018"]["compliant"]
    assert not any(found[r]["compliant"] for r in CLUES if r in found)


# --- Dans l'audit ----------------------------------------------------------------------------------------------


def _audit(repo: Path, out: Path) -> tuple[Path, dict]:
    bootstrap_audit_workspace(repo, out, render_png=False, profiles="auto")
    path = out / "audit-results.json"
    return path, {e.req_id: e for e in AuditResults.model_validate(json.loads(path.read_text(encoding="utf-8"))).compliance_matrix}


def _entries(path: Path) -> dict:
    return {e.req_id: e for e in AuditResults.model_validate(json.loads(path.read_text(encoding="utf-8"))).compliance_matrix}


def test_the_audit_cites_its_proofs_and_stays_to_review(tmp_path: Path) -> None:
    repo = _write(tmp_path / "repo", GOOD)
    path, matrix = _audit(repo, tmp_path / "out")
    entry = matrix["STD-010"]
    assert entry.status == "compliant" and entry.origin == "deterministic" and entry.confidence == "medium"
    assert entry.human_review.status == "pending" and "src/main/resources/application.yml:4" in entry.evidence_refs
    # Ce qui demande un jugement reste à instruire, même dans un dépôt exemplaire.
    assert matrix["STD-019"].status == "not_verifiable"
    # Sa route d'écriture ne montre aucun contrôle d'accès : l'outil le signale, une personne tranche.
    assert matrix["STD-020"].status == "partially_compliant" and "ARCH-001" in matrix["STD-020"].justification
    assert validate_results(path, source_path=repo, rewrite_summary=False)["valid"]


def test_a_partial_proof_says_what_is_missing(tmp_path: Path) -> None:
    files = {**GOOD, K8S: GOOD[K8S].replace("/actuator/health/readiness", "/actuator/health/liveness")}
    _, matrix = _audit(_write(tmp_path / "repo", files), tmp_path / "out")
    entry = matrix["STD-024"]
    assert entry.status == "not_verifiable"
    assert "Prouvé" in entry.justification and "Non établi" in entry.justification and "orders" in entry.justification


def test_a_signal_wins_over_a_proof(tmp_path: Path) -> None:
    files = {**GOOD, "Dockerfile": GOOD["Dockerfile"].replace("USER 1000\n", "")}
    _, matrix = _audit(_write(tmp_path / "repo", files), tmp_path / "out")
    assert matrix["STD-021"].status == "partially_compliant" and matrix["STD-021"].finding_ids


def test_contesting_a_conclusion_withdraws_it_and_survives_a_new_audit(tmp_path: Path) -> None:
    repo, out = _write(tmp_path / "repo", GOOD), tmp_path / "out"
    path, _ = _audit(repo, out)
    set_human_review_status(path, "requirement", "STD-010", "contested", reviewer="Dana", comment="Schéma géré ailleurs.")
    assert _entries(path)["STD-010"].status == "not_verifiable"
    assert "(STD-010)" not in path.read_text(encoding="utf-8")
    _, matrix = _audit(repo, out)
    assert matrix["STD-010"].status == "not_verifiable" and matrix["STD-010"].human_review.reviewer == "Dana"
    set_human_review_status(path, "requirement", "STD-010", "validated", reviewer="Dana")
    entry = _entries(path)["STD-010"]
    assert entry.status == "compliant" and entry.justification.startswith("Pré-évaluation déterministe")
