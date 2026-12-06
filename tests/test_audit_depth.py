"""Tests de profondeur d'audit (#5 AST tree-sitter, #6 séquences, #7 hotspots dette, #8 EOL)."""

from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path
import subprocess

from myarchitec.repo_mcp.architecture import build_architecture_map
from myarchitec.repo_mcp.ast_analyzer import analyze_code_ast
from myarchitec.repo_mcp.eol import evaluate_eol_status
from myarchitec.repo_mcp.hotspots import compute_debt_hotspots
from myarchitec.repo_mcp.inventory import collect_repository_inventory
from myarchitec.repo_mcp.server import create_server as create_repo_server
from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
from myarchitec.unified_mcp.server import create_unified_server


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout.strip()


def _create_depth_sample_repo(base: Path) -> Path:
    repo = base / "depth-sample"
    (repo / "src" / "main" / "java" / "com" / "acme").mkdir(parents=True)
    (repo / "src" / "main" / "cs").mkdir(parents=True)

    # pom.xml avec Java 8 + Spring Boot 2.7.18 (EOL)
    (repo / "pom.xml").write_text(
        """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <parent>
    <groupId>org.springframework.boot</groupId>
    <artifactId>spring-boot-starter-parent</artifactId>
    <version>2.7.18</version>
  </parent>
  <groupId>com.acme</groupId>
  <artifactId>depth-demo</artifactId>
  <version>1.0.0</version>
  <properties><java.version>1.8</java.version></properties>
</project>
""",
        encoding="utf-8",
    )

    # Entité JPA
    (repo / "src" / "main" / "java" / "com" / "acme" / "OrderEntity.java").write_text(
        "package com.acme;\nimport jakarta.persistence.Entity;\n@Entity\npublic class OrderEntity {}\n",
        encoding="utf-8",
    )

    # Repository
    (repo / "src" / "main" / "java" / "com" / "acme" / "OrderRepository.java").write_text(
        "package com.acme;\npublic interface OrderRepository { void save(String id); }\n",
        encoding="utf-8",
    )

    # Service avec @Transactional private multi-ligne, catch vide multi-ligne, haute complexité,
    # ET un faux positif dans un commentaire qui ne doit PAS être déclenché par AST
    (repo / "src" / "main" / "java" / "com" / "acme" / "OrderService.java").write_text(
        """package com.acme;
import org.springframework.transaction.annotation.Transactional;

public class OrderService {
    private final OrderRepository orderRepository;
    public OrderService(OrderRepository orderRepository) { this.orderRepository = orderRepository; }

    /* @Transactional private void fakeInComment() {}
       catch (Exception ignored) { } */
    @Transactional
    private void saveInternal(String id) {
        orderRepository.save(id);
    }

    public int complexDecision(int a, int b, int c, int d, int e) {
        int res = 0;
        if (a > 0 && b > 0) { res += 1; }
        if (c > 0 || d > 0) { res += 2; }
        for (int i = 0; i < e; i++) {
            if (i % 2 == 0) { res += i; }
            else if (i % 3 == 0) { res -= i; }
        }
        try {
            saveInternal("x");
        } catch (RuntimeException ex) {
            // commentaire seul dans catch vide multi-lignes
        }
        return a > 10 ? res : (b > 5 ? res + 1 : res - 1);
    }
}
""",
        encoding="utf-8",
    )

    # Contrôleur exposant OrderEntity + appelant OrderService (pour sequence diagram)
    (repo / "src" / "main" / "java" / "com" / "acme" / "OrderController.java").write_text(
        """package com.acme;
import org.springframework.web.bind.annotation.*;

@RestController
public class OrderController {
    private final OrderService orderService;
    public OrderController(OrderService orderService) { this.orderService = orderService; }

    @PostMapping("/orders")
    public OrderEntity create(String id) {
        orderService.complexDecision(1, 2, 3, 4, 5);
        return new OrderEntity();
    }
}
""",
        encoding="utf-8",
    )

    # C# avec async void + .Result + catch vide
    (repo / "src" / "main" / "cs" / "LegacyWorker.cs").write_text(
        """using System.Threading.Tasks;
namespace Acme;
public class LegacyWorker {
    public async void RunBad(Task<string> job) {
        var val = job.Result;
        try {
            await Task.Delay(10);
        } catch (System.Exception) {
            /* empty */
        }
    }
}
""",
        encoding="utf-8",
    )

    _git(repo, "init")
    _git(repo, "config", "user.name", "DepthTest")
    _git(repo, "config", "user.email", "depth@example.com")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    return repo


def test_ast_analyzer_java_and_csharp_rules(tmp_path: Path) -> None:
    repo = _create_depth_sample_repo(tmp_path)
    res = analyze_code_ast(repo, complexity_threshold=10)

    rules = res["issues_by_rule"]
    assert rules["AST-TRANSACTIONAL-INVALID"] == 1  # celui dans le commentaire est ignoré
    assert rules["AST-EMPTY-CATCH"] == 2            # 1 Java + 1 C# (celui en commentaire ignoré)
    assert rules["AST-ENTITY-EXPOSED"] == 1
    assert rules["AST-COMPLEXITY"] >= 1
    assert rules["AST-ASYNC-ANTIPATTERN"] >= 2      # async void + .Result

    # Vérifier absence de faux positif sur fakeInComment
    symbols = {i["symbol"] for i in res["issues"]}
    assert "fakeInComment" not in symbols


def test_critical_sequence_diagrams_mmd_and_png(tmp_path: Path, monkeypatch) -> None:
    repo = _create_depth_sample_repo(tmp_path)
    out = tmp_path / "out-seq"
    monkeypatch.setattr("myarchitec.repo_mcp.architecture.shutil.which", lambda _: None)

    arch = build_architecture_map(repo, output_dir=out, render_png=True)
    flows = arch["critical_flows"]
    assert len(flows) >= 1
    flow = flows[0]
    assert "OrderController" in flow["participants"]
    assert "OrderService" in flow["participants"]
    assert any("BDD / Repository" in p for p in flow["participants"])

    seq_mmd = out / "evidence" / "diagrams" / f"sequence-{flow['slug']}.mmd"
    seq_png = out / "evidence" / "diagrams" / f"sequence-{flow['slug']}.png"
    assert seq_mmd.is_file()
    assert "sequenceDiagram" in seq_mmd.read_text(encoding="utf-8")
    assert seq_png.is_file()
    assert seq_png.read_bytes().startswith(b"\x89PNG")


def test_debt_hotspots_and_eol_and_mcp_tools(tmp_path: Path) -> None:
    repo = _create_depth_sample_repo(tmp_path)
    out = tmp_path / "out-boot"

    inv = collect_repository_inventory(repo)
    eol = inv["eol_assessment"]
    assert eol["counts"]["eol"] >= 2  # Java 1.8 et Spring Boot 2.7.18
    tech_status = {(i["technology"], i["version"]): i["status"] for i in eol["items"]}
    assert tech_status[("Java", "1.8")] == "eol"
    assert tech_status[("Spring Boot", "2.7.18")] == "eol"

    # Vérifier aussi .NET EOL vs supporté
    dotnet_eval = evaluate_eol_status(
        {
            "modules": {
                "maven": [],
                "gradle": [],
                "dotnet_projects": [
                    {"path": "Legacy.csproj", "target_frameworks": ["net6.0"]},
                    {"path": "Modern.csproj", "target_frameworks": ["net10.0"]},
                ],
            }
        },
        reference_date=date(2026, 12, 6),
    )
    dn_map = {i["version"]: i["status"] for i in dotnet_eval["items"]}
    assert dn_map["net6.0"] == "eol"
    assert dn_map["net10.0"] == "supported"

    hot = compute_debt_hotspots(repo)
    assert hot["total_files_scored"] >= 4
    assert hot["hotspots"][0]["path"].endswith("OrderService.java")

    boot = bootstrap_audit_workspace(source_path=repo, output_dir=out)
    assert boot["overview"]["ast_total_issues"] >= 6
    assert boot["overview"]["eol_counts"]["eol"] >= 2
    assert (out / "evidence" / "charts" / "debt-hotspots.png").is_file()

    # Appels MCP via repo_mcp et unified_mcp
    repo_srv = create_repo_server()
    ast_call = asyncio.run(repo_srv.call_tool("analyze_ast", {"source_path": str(repo)}))
    assert ast_call.is_error is False
    assert ast_call.structured_content["total_issues"] >= 6

    uni_srv = create_unified_server(profile="read-only")
    hot_call = asyncio.run(uni_srv.call_tool("analyze_debt_hotspots", {"source_path": str(repo)}))
    assert hot_call.is_error is False
    assert len(hot_call.structured_content["hotspots"]) >= 1
