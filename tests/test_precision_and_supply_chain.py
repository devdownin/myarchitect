"""Tests des améliorations Lot 1 (context_signals, couverture, co-change, SARIF) & Lot 2 (Supply Chain, EOL sync)."""

from __future__ import annotations

import asyncio
from datetime import date
import json
from pathlib import Path
import shutil
import subprocess

import yaml

from myarchitec.common.redaction import contains_unredacted_secret
from myarchitec.repo_mcp.context_signals import analyze_context_signals
from myarchitec.repo_mcp.coverage import discover_and_parse_coverage
from myarchitec.repo_mcp.eol import DEFAULT_CATALOG_PATH, evaluate_eol_status
from myarchitec.repo_mcp.eol_sync import sync_eol_catalog
from myarchitec.repo_mcp.hotspots import compute_debt_hotspots
from myarchitec.repo_mcp.server import create_server as create_repo_server
from myarchitec.report_mcp.evidence import get_evidence
from myarchitec.report_mcp.sarif import import_sarif_report
from myarchitec.tools_mcp.runner import CommandExecution, list_tools_status
from myarchitec.tools_mcp.static_analysis import execute_static_analysis
from myarchitec.unified_mcp.server import create_unified_server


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


def test_context_signals_adrs_cross_cutting_api_and_migrations(tmp_path: Path) -> None:
    repo = tmp_path / "context-repo"
    (repo / "docs" / "adr").mkdir(parents=True)
    (repo / "orders-service" / "src" / "main" / "java" / "com" / "acme").mkdir(parents=True)
    (repo / "orders-service" / "src" / "main" / "resources" / "db" / "migration").mkdir(parents=True)
    (repo / "billing-service" / "Middleware").mkdir(parents=True)
    (repo / "billing-service" / "Migrations").mkdir(parents=True)
    (repo / "contracts").mkdir(parents=True)

    (repo / "docs" / "adr" / "ADR-001-modular-monolith.md").write_text(
        "# ADR-001 : Monolithe modulaire\n\nStatus: Accepted\n\nNous assumons un monolithe modulaire.\n",
        encoding="utf-8",
    )
    (repo / "orders-service" / "src" / "main" / "java" / "com" / "acme" / "GlobalAdvice.java").write_text(
        "package com.acme;\nimport org.springframework.web.bind.annotation.RestControllerAdvice;\n"
        "@RestControllerAdvice\npublic class GlobalAdvice {\n"
        "  @ExceptionHandler(Exception.class) public void handle() {}\n}\n",
        encoding="utf-8",
    )
    (repo / "orders-service" / "src" / "main" / "java" / "com" / "acme" / "SecConfig.java").write_text(
        "package com.acme;\npublic class SecConfig { SecurityFilterChain chain() { return null; } }\n",
        encoding="utf-8",
    )
    (repo / "billing-service" / "Middleware" / "Startup.cs").write_text(
        "namespace Billing;\npublic class Startup {\n"
        "  void Configure() { app.UseExceptionHandler(); services.AddAuthentication().AddResilienceHandler(); }\n}\n",
        encoding="utf-8",
    )

    (repo / "contracts" / "openapi.yaml").write_text(
        yaml.safe_dump(
            {
                "openapi": "3.0.3",
                "info": {"title": "Orders API"},
                "paths": {
                    "/orders": {
                        "get": {"responses": {"200": {"description": "OK"}}}
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (repo / "contracts" / "asyncapi.yaml").write_text(
        yaml.safe_dump(
            {
                "asyncapi": "2.6.0",
                "info": {"title": "Orders Events", "version": "1.0.0"},
                "channels": {"order.created": {"publish": {"message": {"name": "OrderCreated"}}}},
            }
        ),
        encoding="utf-8",
    )

    (repo / "orders-service" / "src" / "main" / "resources" / "db" / "migration" / "V1__init.sql").write_text(
        """
        CREATE TABLE orders (id BIGINT PRIMARY KEY, customer_id BIGINT NOT NULL);
        ALTER TABLE orders ADD COLUMN tenant_id VARCHAR(32) NOT NULL;
        ALTER TABLE orders ADD CONSTRAINT fk_cust FOREIGN KEY (customer_id) REFERENCES customers(id);
        ALTER TABLE orders DROP COLUMN legacy_flag;
        """,
        encoding="utf-8",
    )
    (repo / "billing-service" / "Migrations" / "202601_Orders.cs").write_text(
        'namespace Billing.Migrations;\npublic partial class Orders : Migration {\n'
        '  protected override void Up() { migrationBuilder.CreateTable(name: "orders"); }\n}\n',
        encoding="utf-8",
    )

    res = analyze_context_signals(repo)
    assert res["summary"]["adrs_count"] == 1
    assert res["adrs"][0]["status"] == "Accepted"

    categories = set(res["cross_cutting"]["categories_present"])
    assert {"error_handling", "security", "resilience"} <= categories
    assert len(res["cross_cutting"]["false_positive_guard_notes"]) >= 2

    api_rules = {i["rule_id"] for i in res["api_contracts"]["issues"]}
    assert {"API-001", "API-002", "API-003", "API-004"} <= api_rules

    db_rules = {i["rule_id"] for i in res["database_migrations"]["issues"]}
    assert {"DB-001", "DB-002", "DB-003", "DB-004"} <= db_rules

    # Vérification via outil MCP repo_mcp
    srv = create_repo_server()
    mcp_res = asyncio.run(srv.call_tool("analyze_context_signals", {"source_path": str(repo)}))
    assert mcp_res.is_error is False
    assert mcp_res.structured_content["summary"]["adrs_count"] == 1


def test_coverage_and_git_cochange_in_debt_hotspots(tmp_path: Path) -> None:
    repo = tmp_path / "hotspot-repo"
    (repo / "src" / "main" / "java" / "com" / "acme" / "order").mkdir(parents=True)
    (repo / "src" / "main" / "java" / "com" / "acme" / "billing").mkdir(parents=True)
    (repo / "target" / "site" / "jacoco").mkdir(parents=True)
    (repo / "TestResults").mkdir(parents=True)

    _git(repo, "init")
    _git(repo, "config", "user.name", "Tester")
    _git(repo, "config", "user.email", "tester@example.com")

    order_f = repo / "src" / "main" / "java" / "com" / "acme" / "order" / "OrderService.java"
    bill_f = repo / "src" / "main" / "java" / "com" / "acme" / "billing" / "InvoiceService.java"
    for step in range(1, 4):
        order_f.write_text(
            f"package com.acme.order;\npublic class OrderService {{ int v = {step}; void run(boolean a) {{ if (a) {{ }} }} }}\n",
            encoding="utf-8",
        )
        bill_f.write_text(
            f"package com.acme.billing;\npublic class InvoiceService {{ int v = {step}; }}\n",
            encoding="utf-8",
        )
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", f"change {step}")

    (repo / "target" / "site" / "jacoco" / "jacoco.xml").write_text(
        """<report name="demo">
  <package name="com/acme/order">
    <sourcefile name="OrderService.java">
      <counter type="LINE" missed="80" covered="20"/>
    </sourcefile>
  </package>
</report>""",
        encoding="utf-8",
    )
    (repo / "TestResults" / "coverage.cobertura.xml").write_text(
        """<coverage lines-valid="10" lines-covered="8">
  <packages><package name="Billing"><classes>
    <class name="Billing" filename="BillingService.cs" line-rate="0.8"/>
  </classes></package></packages>
</coverage>""",
        encoding="utf-8",
    )

    cov = discover_and_parse_coverage(repo)
    assert len(cov["reports_parsed"]) == 2
    assert cov["files"]["com/acme/order/OrderService.java"] == 20.0
    assert cov["files"]["BillingService.cs"] == 80.0

    hot = compute_debt_hotspots(repo)
    assert hot["coverage_summary"]["files_count"] == 2
    assert len(hot["co_change_couplings"]) >= 1
    top_pair = hot["co_change_couplings"][0]
    assert top_pair["co_changes"] == 3
    assert top_pair["cross_package"] is True

    by_path = {h["path"]: h for h in hot["hotspots"]}
    order_entry = by_path["src/main/java/com/acme/order/OrderService.java"]
    assert order_entry["line_coverage_pct"] == 20.0
    assert "couverture=20%" in order_entry["rationale"]


def test_import_sarif_masks_secrets_and_records_evidence(tmp_path: Path) -> None:
    sarif_file = tmp_path / "codeql-results.sarif"
    sarif_payload = {
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "CodeQL",
                        "semanticVersion": "2.19.0",
                        "rules": [
                            {
                                "id": "java/sql-injection",
                                "properties": {"security-severity": "9.3", "tags": ["security", "sql"]},
                            },
                            {
                                "id": "secrets/aws-key",
                                "properties": {"tags": ["secret"]},
                            },
                        ],
                    }
                },
                "results": [
                    {
                        "ruleId": "java/sql-injection",
                        "level": "error",
                        "message": {"text": "SQL query built from user input"},
                        "locations": [
                            {
                                "physicalLocation": {
                                    "artifactLocation": {"uri": "src/OrderRepo.java"},
                                    "region": {"startLine": 42, "snippet": {"text": "stmt.execute(q);"}},
                                }
                            }
                        ],
                    },
                    {
                        "ruleId": "secrets/aws-key",
                        "level": "error",
                        "message": {"text": "Exposed key AKIAIOSFODNN7EXAMPLE in config"},
                        "locations": [
                            {
                                "physicalLocation": {
                                    "artifactLocation": {"uri": "src/main/resources/app.yml"},
                                    "region": {"startLine": 5, "snippet": {"text": "aws: AKIAIOSFODNN7EXAMPLE"}},
                                }
                            }
                        ],
                    },
                ],
            }
        ],
    }
    sarif_file.write_text(json.dumps(sarif_payload), encoding="utf-8")
    out = tmp_path / "audit-output"

    imported = import_sarif_report(sarif_file, out, audit_id="AUD-SARIF-1")
    assert imported["findings_count"] == 2
    assert imported["by_severity"]["critical"] == 2
    assert "AKIAIOSFODNN7EXAMPLE" not in json.dumps(imported)
    assert contains_unredacted_secret(Path(imported["artifact_path"]).read_text(encoding="utf-8")) == []

    evs = get_evidence(out, evidence_id=imported["evidence_id"])
    assert evs["count"] == 1

    # Appel via serveur unifié
    unified = create_unified_server(profile="read-only")
    out2 = tmp_path / "audit-output-mcp"
    mcp_res = asyncio.run(
        unified.call_tool("import_sarif", {"sarif_path": str(sarif_file), "output_dir": str(out2)})
    )
    assert mcp_res.is_error is False
    assert mcp_res.structured_content["findings_count"] == 2


def test_supply_chain_and_infra_adapters(tmp_path: Path) -> None:
    repo = tmp_path / "supply-repo"
    repo.mkdir()
    (repo / "Dockerfile").write_text("FROM openjdk:17\nUSER root\n", encoding="utf-8")
    (repo / "pom.xml").write_text("<project><modelVersion>4.0.0</modelVersion></project>", encoding="utf-8")
    out = tmp_path / "out-supply"

    status = list_tools_status()
    names = {t["name"] for t in status["tools"]}
    assert {"syft", "osv-scanner", "hadolint", "trufflehog"} <= names

    def fake_which(name: str) -> str | None:
        return f"/usr/local/bin/{name}" if name in {"osv-scanner", "syft", "hadolint", "trufflehog"} else None

    def fake_exec(cmd: list[str], cwd: Path, timeout: int) -> CommandExecution:
        exe = Path(cmd[0]).name
        if exe == "osv-scanner":
            payload = {
                "results": [
                    {
                        "source": {"path": "pom.xml"},
                        "packages": [
                            {
                                "package": {"name": "org.apache.logging.log4j:log4j-core", "version": "2.14.1", "ecosystem": "Maven"},
                                "vulnerabilities": [{"id": "CVE-2021-44228", "summary": "RCE", "database_specific": {"severity": "CRITICAL"}}],
                            }
                        ],
                    }
                ]
            }
            return CommandExecution(command=" ".join(cmd), exit_code=1, stdout=json.dumps(payload), stderr="", duration_ms=10)
        if exe == "syft":
            payload = {
                "bomFormat": "CycloneDX",
                "specVersion": "1.5",
                "components": [
                    {"name": "spring-boot-starter-web", "version": "3.3.0", "type": "library", "purl": "pkg:maven/org.springframework.boot/spring-boot-starter-web@3.3.0"},
                    {"name": "Newtonsoft.Json", "version": "13.0.3", "type": "library", "purl": "pkg:nuget/Newtonsoft.Json@13.0.3"},
                ],
            }
            return CommandExecution(command=" ".join(cmd), exit_code=0, stdout=json.dumps(payload), stderr="", duration_ms=10)
        if exe == "hadolint":
            payload = [{"file": str(cwd / "Dockerfile"), "line": 2, "code": "DL3002", "level": "warning", "message": "Last USER should not be root"}]
            return CommandExecution(command=" ".join(cmd), exit_code=1, stdout=json.dumps(payload), stderr="", duration_ms=10)
        if exe == "trufflehog":
            raw_line = json.dumps(
                {
                    "DetectorName": "GitHub",
                    "Verified": False,
                    "Raw": "ghp_1234567890abcdef1234567890abcdef1234",
                    "SourceMetadata": {"Data": {"Git": {"file": "config.yml", "line": 3, "commit": "abc1234"}}},
                }
            )
            return CommandExecution(command=" ".join(cmd), exit_code=0, stdout=raw_line + "\n", stderr="", duration_ms=10)
        return CommandExecution(command=" ".join(cmd), exit_code=0, stdout="", stderr="", duration_ms=1)

    res = execute_static_analysis(
        source_path=repo,
        output_dir=out,
        tools=("all",),
        allow_exec=True,
        which_fn=fake_which,
        exec_fn=fake_exec,
    )
    assert res["sbom"]["components_count"] == 2
    assert res["sbom"]["ecosystems"] == {"maven": 1, "nuget": 1}

    tools_found = {f["tool"] for f in res["normalized_findings"]}
    assert {"osv-scanner", "hadolint", "trufflehog"} <= tools_found
    serialized = json.dumps(res)
    assert "ghp_1234567890abcdef1234567890abcdef1234" not in serialized
    truffle_art = (out / "evidence" / "tools" / "trufflehog.json").read_text(encoding="utf-8")
    assert "ghp_1234567890abcdef1234567890abcdef1234" not in truffle_art
    assert contains_unredacted_secret(truffle_art) == []


def test_eol_catalog_sync_and_workflows_and_dockerfile(tmp_path: Path) -> None:
    cat_copy = tmp_path / "eol_catalog.json"
    shutil.copyfile(DEFAULT_CATALOG_PATH, cat_copy)

    def fake_fetcher(slug: str) -> list[dict]:
        if slug == "eclipse-temurin":
            return [{"cycle": "99", "eol": "2034-09-30", "lts": True, "support": False}]
        if slug == "dotnet":
            return [{"cycle": "12", "eol": "2029-11-12", "lts": False}]
        return []

    sync_res = sync_eol_catalog(
        catalog_path=cat_copy,
        fetcher=fake_fetcher,
        write=True,
        today=date(2027, 1, 15),
    )
    assert sync_res["changed"] is True
    assert sync_res["written"] is True
    updated = json.loads(cat_copy.read_text(encoding="utf-8"))
    assert updated["products"]["eclipse-temurin"]["cycles"]["99"] == {"eol": "2034-09-30", "support": False, "lts": True}
    assert updated["products"]["dotnet"]["cycles"]["12"] == {"eol": "2029-11-12"}
    assert updated["products"]["eclipse-temurin"]["cycles"]["17"]["eol"] == "2029-01-31"

    # Rétrocompatibilité evaluate_eol_status
    eol_eval = evaluate_eol_status(
        {"modules": {"maven": [{"path": "pom.xml", "java_version": "21", "parent": {}}]}},
        reference_date=date(2026, 12, 6),
    )
    assert eol_eval["counts"]["supported"] == 1

    # Vérification workflow sync EOL et Dockerfile
    root = Path(__file__).resolve().parents[1]
    sync_wf = yaml.safe_load((root / ".github" / "workflows" / "sync-eol-catalog.yml").read_text(encoding="utf-8"))
    triggers = sync_wf.get("on") or sync_wf.get(True) or {}
    assert {"schedule", "workflow_dispatch"} <= set(triggers.keys())
    assert "sync-eol" in sync_wf["jobs"]

    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    for binary in ("gitleaks", "trivy", "syft", "osv-scanner", "hadolint", "trufflehog"):
        assert binary in dockerfile


def test_db_002_ignores_add_column_with_default_before_not_null(tmp_path: Path) -> None:
    repo = tmp_path / "db-default-order"
    mig_dir = repo / "src" / "main" / "resources" / "db" / "migration"
    mig_dir.mkdir(parents=True)
    (mig_dir / "V9__skill_reads.sql").write_text(
        "\n".join(
            [
                "ALTER TABLE kex_agent_learning ADD COLUMN reads INTEGER DEFAULT 0 NOT NULL;",
                "ALTER TABLE orders ADD COLUMN status VARCHAR(32) NOT NULL DEFAULT 'NEW';",
                "ALTER TABLE orders ADD COLUMN tenant_id UUID NOT NULL;",
            ]
        ),
        encoding="utf-8",
    )

    res = analyze_context_signals(repo)
    db002_issues = [i for i in res["database_migrations"]["issues"] if i["rule_id"] == "DB-002"]
    assert len(db002_issues) == 1
    assert "tenant_id" in db002_issues[0]["message"]


def test_un_sarif_illisible_est_une_erreur_d_entree_pas_une_exception(tmp_path: Path) -> None:
    """Le code d'erreur nommé n'existait pas : un JSON invalide levait AttributeError au lieu d'AuditError."""
    import pytest

    from myarchitec.common.errors import AuditError, ErrorCode

    bad = tmp_path / "bad.sarif"
    bad.write_text("{ pas du json", encoding="utf-8")
    with pytest.raises(AuditError) as caught:
        import_sarif_report(bad, tmp_path / "out")
    assert caught.value.code == ErrorCode.INVALID_INPUT
    with pytest.raises(AuditError) as caught:
        import_sarif_report(_write(tmp_path / "x.sarif", {"runs": "pas une liste"}), tmp_path / "out")
    assert caught.value.code == ErrorCode.INVALID_INPUT


def _write(path: Path, payload: dict) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path
