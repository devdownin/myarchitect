"""Tests complets de `repo_mcp` (Java/Spring Boot Git + .NET dossier local + appels MCP)."""

from __future__ import annotations

import asyncio
from pathlib import Path
import subprocess

from myarchitec.repo_mcp.architecture import build_architecture_map
from myarchitec.repo_mcp.dependencies import extract_dependency_graph, find_cycles_tarjan
from myarchitec.repo_mcp.heuristics import run_heuristics_scan
from myarchitec.repo_mcp.inventory import collect_repository_inventory
from myarchitec.repo_mcp.server import create_server


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout.strip()


def _create_java_git_repo(base: Path) -> Path:
    repo = base / "java-orders"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.name", "Auditor")
    _git(repo, "config", "user.email", "auditor@example.com")

    (repo / "pom.xml").write_text(
        """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>com.acme</groupId>
  <artifactId>orders-parent</artifactId>
  <version>1.0.0</version>
  <properties>
    <java.version>21</java.version>
  </properties>
  <modules>
    <module>orders-core</module>
    <module>orders-api</module>
  </modules>
</project>
""",
        encoding="utf-8",
    )

    core = repo / "orders-core"
    (core / "src" / "main" / "java" / "com" / "acme" / "core" / "domain").mkdir(parents=True)
    (core / "src" / "main" / "java" / "com" / "acme" / "core" / "service").mkdir(parents=True)
    (core / "pom.xml").write_text(
        """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>com.acme</groupId>
  <artifactId>orders-core</artifactId>
  <version>1.0.0</version>
  <dependencies>
    <dependency>
      <groupId>org.postgresql</groupId>
      <artifactId>postgresql</artifactId>
      <version>42.7.3</version>
    </dependency>
    <dependency>
      <groupId>org.springframework.kafka</groupId>
      <artifactId>spring-kafka</artifactId>
      <version>3.1.0</version>
    </dependency>
  </dependencies>
</project>
""",
        encoding="utf-8",
    )
    # Cycle intentionnel entre com.acme.core.domain et com.acme.core.service
    (core / "src" / "main" / "java" / "com" / "acme" / "core" / "domain" / "Order.java").write_text(
        """package com.acme.core.domain;
import com.acme.core.service.OrderHelper;
import org.springframework.stereotype.Component;
public class Order {
    private OrderHelper helper;
}
""",
        encoding="utf-8",
    )
    (core / "src" / "main" / "java" / "com" / "acme" / "core" / "service" / "OrderHelper.java").write_text(
        """package com.acme.core.service;
import com.acme.core.domain.Order;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.web.client.RestTemplate;
public class OrderHelper {
    @Autowired
    private Order order;
    public RestTemplate client() { return new RestTemplate(); }
}
""",
        encoding="utf-8",
    )

    api = repo / "orders-api"
    (api / "src" / "main" / "java" / "com" / "acme" / "api" / "controller").mkdir(parents=True)
    (api / "src" / "main" / "resources").mkdir(parents=True)
    (api / "src" / "test" / "java" / "com" / "acme" / "api").mkdir(parents=True)
    (api / "pom.xml").write_text(
        """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <parent>
    <groupId>org.springframework.boot</groupId>
    <artifactId>spring-boot-starter-parent</artifactId>
    <version>3.2.5</version>
  </parent>
  <groupId>com.acme</groupId>
  <artifactId>orders-api</artifactId>
  <version>1.0.0</version>
  <dependencies>
    <dependency>
      <groupId>com.acme</groupId>
      <artifactId>orders-core</artifactId>
      <version>1.0.0</version>
    </dependency>
    <dependency>
      <groupId>org.springframework.boot</groupId>
      <artifactId>spring-boot-starter-web</artifactId>
    </dependency>
  </dependencies>
</project>
""",
        encoding="utf-8",
    )
    (api / "src" / "main" / "java" / "com" / "acme" / "api" / "controller" / "OrderController.java").write_text(
        """package com.acme.api.controller;
import org.springframework.web.bind.annotation.*;
import org.springframework.kafka.annotation.KafkaListener;
@RestController
public class OrderController {
    @GetMapping("/orders")
    public String list() { return "ok"; }

    @KafkaListener(topics = "orders.events")
    public void onEvent(String payload) {}
}
""",
        encoding="utf-8",
    )
    (api / "src" / "test" / "java" / "com" / "acme" / "api" / "OrderControllerTest.java").write_text(
        "class OrderControllerTest {}\n", encoding="utf-8"
    )
    (api / "src" / "main" / "resources" / "application.yml").write_text(
        """spring:
  jpa:
    hibernate:
      ddl-auto: update
    open-in-view: true
aws:
  key: AKIAIOSFODNN7EXAMPLE
""",
        encoding="utf-8",
    )
    (repo / "Dockerfile").write_text("FROM eclipse-temurin:latest\nCOPY app.jar /app.jar\n", encoding="utf-8")

    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init java sample")
    return repo


def _create_dotnet_plain_dir(base: Path) -> Path:
    root = base / "dotnet-billing"
    (root / "Billing.Domain").mkdir(parents=True)
    (root / "Billing.Api").mkdir(parents=True)

    (root / "Billing.sln").write_text(
        """Microsoft Visual Studio Solution File, Format Version 12.00
Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "Billing.Domain", "Billing.Domain\\Billing.Domain.csproj", "{11111111-1111-1111-1111-111111111111}"
EndProject
Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "Billing.Api", "Billing.Api\\Billing.Api.csproj", "{22222222-2222-2222-2222-222222222222}"
EndProject
""",
        encoding="utf-8",
    )
    (root / "Billing.Domain" / "Billing.Domain.csproj").write_text(
        """<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <TargetFramework>net8.0</TargetFramework>
  </PropertyGroup>
</Project>
""",
        encoding="utf-8",
    )
    (root / "Billing.Api" / "Billing.Api.csproj").write_text(
        """<Project Sdk="Microsoft.NET.Sdk.Web">
  <PropertyGroup>
    <TargetFramework>net8.0</TargetFramework>
  </PropertyGroup>
  <ItemGroup>
    <ProjectReference Include="..\\Billing.Domain\\Billing.Domain.csproj" />
    <PackageReference Include="Microsoft.EntityFrameworkCore" Version="8.0.4" />
  </ItemGroup>
</Project>
""",
        encoding="utf-8",
    )
    (root / "Billing.Domain" / "Invoice.cs").write_text(
        "namespace Billing.Domain;\npublic class Invoice {}\n", encoding="utf-8"
    )
    (root / "Billing.Api" / "InvoiceController.cs").write_text(
        """using Billing.Domain;
using Microsoft.AspNetCore.Mvc;
namespace Billing.Api;
[ApiController]
[AllowAnonymous]
public class InvoiceController : ControllerBase {
    [HttpGet("/invoices")]
    public string Get() {
        var c = new HttpClient();
        return c.GetStringAsync("https://example.com").Result;
    }
}
""",
        encoding="utf-8",
    )
    return root


def test_tarjan_cycle_detection() -> None:
    cycles = find_cycles_tarjan(
        ["A", "B", "C", "D"],
        [("A", "B"), ("B", "C"), ("C", "A"), ("C", "D")],
    )
    assert cycles == [["A", "B", "C"]]


def test_java_git_repo_inventory_dependencies_architecture_and_heuristics(tmp_path: Path) -> None:
    repo = _create_java_git_repo(tmp_path)
    out = tmp_path / "audit-output"

    inv = collect_repository_inventory(repo)
    assert inv["summary_counts"]["test_files"] == 1
    assert any(m["artifact_id"] == "orders-api" for m in inv["modules"]["maven"])
    assert any(f["name"] == "Spring Boot" for f in inv["frameworks"])
    assert any(d["name"] == "PostgreSQL" for d in inv["datastores"])
    assert any(b["name"] == "Kafka" for b in inv["brokers"])
    assert len(inv["git_hotspots"]) >= 1

    deps = extract_dependency_graph(repo)
    assert {"from": "orders-api", "to": "orders-core", "kind": "maven_dependency"} in deps["module_graph"]["edges"]
    assert ["com.acme.core.domain", "com.acme.core.service"] in deps["package_graph"]["cycles"]

    arch = build_architecture_map(repo, output_dir=out, render_png=False)
    kinds = {ep["kind"] for ep in arch["entry_points"]}
    assert {"rest_controller", "http_endpoint", "kafka_listener"} <= kinds
    assert any(sig["kind"] == "domain_depends_on_framework_or_orm" for sig in arch["layer_leak_signals"])
    assert (out / "evidence" / "diagrams" / "context.mmd").exists()
    assert (out / "evidence" / "diagrams" / "containers.mmd").exists()

    heur = run_heuristics_scan(repo)
    triggered = {h["rule_id"]: h for h in heur["heuristics"]}
    assert {"JAVA-001", "JAVA-002", "JAVA-004", "JAVA-005", "CONTAINER-001", "CONTAINER-002", "SEC-001"} <= set(
        triggered.keys()
    )
    # Le secret AWS ne doit JAMAIS apparaître en clair dans la sortie heuristique
    sec_excerpt = triggered["SEC-001"]["matches"][0]["excerpt"]
    assert "AKIAIOSFODNN7EXAMPLE" not in sec_excerpt
    assert "AKIA****…" in sec_excerpt


def test_dotnet_plain_dir_and_mcp_server_calls(tmp_path: Path) -> None:
    dotnet_dir = _create_dotnet_plain_dir(tmp_path)

    inv = collect_repository_inventory(dotnet_dir)
    assert len(inv["modules"]["dotnet_solutions"]) == 1
    assert len(inv["modules"]["dotnet_projects"]) == 2
    assert any(f["name"] == "ASP.NET Core" for f in inv["frameworks"])
    assert any(f["name"] == "Entity Framework Core" for f in inv["frameworks"])

    deps = extract_dependency_graph(dotnet_dir)
    assert {
        "from": "Billing.Api",
        "to": "Billing.Domain",
        "kind": "dotnet_project_reference",
    } in deps["module_graph"]["edges"]
    assert deps["module_graph"]["cycles"] == []

    heur = run_heuristics_scan(dotnet_dir)
    rule_ids = {h["rule_id"] for h in heur["heuristics"]}
    assert {"DOTNET-001", "DOTNET-002", "DOTNET-003"} <= rule_ids

    # Appel réel via MCPServer.call_tool
    srv = create_server()
    res_inv = asyncio.run(srv.call_tool("repository_inventory", {"source_path": str(dotnet_dir)}))
    assert res_inv.is_error is False
    assert res_inv.structured_content["source"]["kind"] == "local_dir"

    res_err = asyncio.run(
        srv.call_tool("repository_inventory", {"source_path": str(tmp_path / "missing")})
    )
    assert res_err.structured_content["error"]["code"] == "REPO_INACCESSIBLE"
