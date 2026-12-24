"""Une base, un broker ou un framework n'est retenu que si l'application s'en sert."""

from __future__ import annotations

from pathlib import Path

import pytest

from myarchitec.repo_mcp.inventory import DATASTORE_PATTERNS, collect_repository_inventory
from myarchitec.repo_mcp.stack_evidence import stack_text
from myarchitec.repo_mcp.topology import discover_project_topology

POM = """<project><modelVersion>4.0.0</modelVersion><groupId>a</groupId><artifactId>shop</artifactId><version>1</version><dependencies>
<!-- Le client Kafka seul, sans spring-kafka -->
<dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency>
<dependency><groupId>org.postgresql</groupId><artifactId>postgresql</artifactId><scope>runtime</scope></dependency>
<dependency><groupId>com.h2database</groupId><artifactId>h2</artifactId><scope>test</scope></dependency>
</dependencies></project>"""


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def test_seule_la_base_de_l_application_est_retenue(tmp_path: Path) -> None:
    repo = _write(tmp_path / "shop", {
        "pom.xml": POM,
        "src/main/java/a/App.java": "package a;\npublic class App {}\n",
        "src/main/resources/application.yml": "spring:\n  # un jour, jdbc:oracle peut-être\n  datasource:\n    url: jdbc:postgresql://db/shop\n",
        "src/test/resources/flux.json": '{"url": "jdbc:mysql://db/x", "store": "mongodb"}',
        ".github/dependabot.yml": "version: 2 # des branches qui se contredisent\n",
        ".github/workflows/ci.yml": "jobs:\n  t:\n    services:\n      cache: {image: redis:7}\n",
        "docs/exemple.yml": "broker: rabbitmq\n",
    })
    inventory = collect_repository_inventory(repo)
    assert [d["name"] for d in inventory["datastores"]] == ["PostgreSQL"]
    assert inventory["datastores"][0]["evidence_files"] == ["pom.xml", "src/main/resources/application.yml"]
    assert inventory["brokers"] == []
    assert "Spring Kafka" not in {f["name"] for f in inventory["frameworks"]}
    [app] = discover_project_topology(repo)["applications"]
    assert (app["datastores"], app["brokers"]) == (["PostgreSQL"], [])


@pytest.mark.parametrize(("rel", "text", "expected"), [
    ("pom.xml", POM.replace("<scope>test</scope>", "<scope>runtime</scope>"), {"PostgreSQL", "H2"}),
    ("build.gradle", "dependencies {\n  runtimeOnly 'com.mysql:mysql-connector-j'\n  testImplementation 'com.h2database:h2'\n}\n", {"MySQL"}),
    ("build.gradle.kts", 'dependencies {\n  implementation("redis.clients:jedis:5.1")\n  testRuntimeOnly("com.h2database:h2")\n}\n', {"Redis"}),
    ("docker-compose.yml", "services:\n  cache:\n    image: redis:7 # cache\n", {"Redis"}),
    ("src/main/resources/application.properties", "spring.data.redis.host=cache\nspring.datasource.url=jdbc:h2:mem:x\n", {"Redis", "H2"}),
    ("src/Shop.Api/Shop.Api.csproj", '<PackageReference Include="StackExchange.Redis" Version="2.8" />', {"Redis"}),
    ("test/Shop.Api.Tests/Shop.Api.Tests.csproj", '<PackageReference Include="MongoDB.Driver" />', set()),
    ("src/Shop.Tests/Shop.Tests.csproj", '<PackageReference Include="MongoDB.Driver" />', set()),
    ("application.yml", "note: redistribution et rediscover\nurl: redis://cache:6379#0\n", {"Redis"}),
    ("application.yml", "note: redistribution, rediscover, contredisent\n", set()),
])
def test_les_vraies_briques_restent_trouvees(rel: str, text: str, expected: set[str]) -> None:
    used = stack_text(rel, text)
    assert {name for name, pattern in DATASTORE_PATTERNS if pattern.search(used)} == expected
