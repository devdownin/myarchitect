"""Tests complets de `tools_mcp` (runner, opt-in --allow-exec, gitleaks/semgrep/trivy, ArchUnit/NetArchTest)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess

import pytest

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.redaction import contains_unredacted_secret
from myarchitec.tools_mcp.arch_rules import execute_architecture_rules
from myarchitec.tools_mcp.runner import CommandExecution, list_tools_status
from myarchitec.tools_mcp.server import create_server
from myarchitec.tools_mcp.static_analysis import execute_static_analysis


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


def _create_sample_git_repo(base: Path) -> Path:
    repo = base / "tools-sample"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.name", "Tester")
    _git(repo, "config", "user.email", "tester@example.com")

    (repo / "pom.xml").write_text(
        """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>com.acme</groupId>
  <artifactId>demo</artifactId>
  <version>1.0.0</version>
  <dependencies>
    <dependency>
      <groupId>com.tngtech.archunit</groupId>
      <artifactId>archunit-junit5</artifactId>
      <version>1.2.1</version>
      <scope>test</scope>
    </dependency>
  </dependencies>
</project>
""",
        encoding="utf-8",
    )
    (repo / "src" / "main" / "java" / "com" / "acme" / "domain").mkdir(parents=True)
    (repo / "src" / "test" / "java" / "com" / "acme").mkdir(parents=True)
    (repo / "src" / "main" / "resources").mkdir(parents=True)

    (repo / "src" / "main" / "java" / "com" / "acme" / "domain" / "Item.java").write_text(
        "package com.acme.domain;\nimport org.springframework.stereotype.Service;\npublic class Item {}\n",
        encoding="utf-8",
    )
    (repo / "src" / "test" / "java" / "com" / "acme" / "LayerArchTest.java").write_text(
        "package com.acme;\nclass LayerArchTest {}\n",
        encoding="utf-8",
    )
    (repo / "src" / "main" / "resources" / "application.yml").write_text(
        "aws:\n  key: AKIAIOSFODNN7EXAMPLE\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    return repo


def test_list_available_tools_and_opt_in_guard(tmp_path: Path) -> None:
    status = list_tools_status()
    assert "git" in status["available_tools"]

    repo = _create_sample_git_repo(tmp_path)
    out = tmp_path / "audit-output"

    with pytest.raises(AuditError) as exc_static:
        execute_static_analysis(repo, out, allow_exec=False)
    assert exc_static.value.code == ErrorCode.EXECUTION_NOT_AUTHORIZED

    with pytest.raises(AuditError) as exc_arch:
        execute_architecture_rules(repo, out, allow_exec=False)
    assert exc_arch.value.code == ErrorCode.EXECUTION_NOT_AUTHORIZED

    # Vérification via MCPServer sans --allow-exec
    srv = create_server(allow_exec=False)
    list_res = asyncio.run(srv.call_tool("list_available_tools", {}))
    assert list_res.is_error is False
    assert "git" in list_res.structured_content["available_tools"]

    denied_res = asyncio.run(
        srv.call_tool("run_static_analysis", {"source_path": str(repo), "output_dir": str(out)})
    )
    assert denied_res.structured_content["error"]["code"] == "EXECUTION_NOT_AUTHORIZED"


def test_static_analysis_fallback_and_mocked_external_adapters(tmp_path: Path) -> None:
    repo = _create_sample_git_repo(tmp_path)
    out1 = tmp_path / "out-fallback"

    # 1) Aucun binaire externe présent -> fallback Python secrets + unavailability propres
    res_fallback = execute_static_analysis(
        source_path=repo,
        output_dir=out1,
        tools=("gitleaks", "semgrep", "trivy"),
        allow_exec=True,
        which_fn=lambda _: None,
    )
    assert any(
        ex["name"] == "gitleaks" and ex.get("fallback_used") is True
        for ex in res_fallback["tool_executions"]
    )
    assert len(res_fallback["normalized_findings"]) == 1
    finding = res_fallback["normalized_findings"][0]
    assert "AKIAIOSFODNN7EXAMPLE" not in finding["excerpt"]
    assert "AKIA****…" in finding["excerpt"]
    # L'artefact stocké sur disque ne contient aucun secret en clair
    artifact_text = Path(res_fallback["artifacts"][0]).read_text(encoding="utf-8")
    assert contains_unredacted_secret(artifact_text) == []
    assert _git(repo, "status", "--porcelain") == ""

    # 2) Tous les binaires mockés (gitleaks, semgrep, trivy)
    out2 = tmp_path / "out-mocked"

    def fake_which(name: str) -> str | None:
        return f"/usr/bin/{name}" if name in {"gitleaks", "semgrep", "trivy"} else None

    def fake_exec(cmd: list[str], cwd: Path, timeout: int) -> CommandExecution:
        exe = Path(cmd[0]).name
        if exe == "gitleaks":
            payload = json.dumps(
                [
                    {
                        "RuleID": "aws-access-token",
                        "Description": "AWS Access Key",
                        "File": str(cwd / "src" / "main" / "resources" / "application.yml"),
                        "StartLine": 2,
                        "Match": "AKIAIOSFODNN7EXAMPLE",
                    }
                ]
            )
            return CommandExecution(command=" ".join(cmd), exit_code=0, stdout=payload, stderr="", duration_ms=12)
        if exe == "semgrep":
            payload = json.dumps(
                {
                    "results": [
                        {
                            "check_id": "java.lang.security.audit.xss",
                            "path": str(cwd / "src" / "main" / "java" / "com" / "acme" / "domain" / "Item.java"),
                            "start": {"line": 1},
                            "end": {"line": 1},
                            "extra": {"severity": "ERROR", "message": "Test SAST", "lines": "class Item {}"},
                        }
                    ]
                }
            )
            return CommandExecution(command=" ".join(cmd), exit_code=0, stdout=payload, stderr="", duration_ms=15)
        if exe == "trivy":
            payload = json.dumps(
                {
                    "Results": [
                        {
                            "Target": "pom.xml",
                            "Vulnerabilities": [
                                {
                                    "VulnerabilityID": "CVE-2024-99999",
                                    "PkgName": "org.example:lib",
                                    "InstalledVersion": "1.0.0",
                                    "FixedVersion": "1.0.1",
                                    "Severity": "HIGH",
                                }
                            ],
                        }
                    ]
                }
            )
            return CommandExecution(command=" ".join(cmd), exit_code=0, stdout=payload, stderr="", duration_ms=20)
        raise AssertionError(f"Unexpected cmd: {cmd}")

    res_mocked = execute_static_analysis(
        source_path=repo,
        output_dir=out2,
        tools=("gitleaks", "semgrep", "trivy"),
        allow_exec=True,
        which_fn=fake_which,
        exec_fn=fake_exec,
    )
    tools_found = {f["tool"] for f in res_mocked["normalized_findings"]}
    assert tools_found == {"gitleaks", "semgrep", "trivy"}
    trivy_hit = [f for f in res_mocked["normalized_findings"] if f["tool"] == "trivy"][0]
    assert trivy_hit["cve_id"] == "CVE-2024-99999"
    assert trivy_hit["scan_date"] == res_mocked["scan_date"]
    assert "AKIAIOSFODNN7EXAMPLE" not in json.dumps(res_mocked)


def test_architecture_rules_static_and_native_adapters(tmp_path: Path) -> None:
    repo = _create_sample_git_repo(tmp_path)
    out = tmp_path / "out-arch"

    # Sans build : ARCH-003 doit détecter la fuite du domaine vers Spring
    res_no_build = execute_architecture_rules(
        source_path=repo,
        output_dir=out,
        stack="java",
        allow_exec=True,
        allow_build=False,
    )
    rules = {r["rule_id"]: r for r in res_no_build["static_rules"]}
    assert rules["ARCH-003"]["passed"] is False
    assert res_no_build["native_detection"]["has_archunit_dep"] is True
    assert res_no_build["native_executions"] == []

    # Avec build mocké (ArchUnit mvn + NetArchTest dotnet)
    dotnet_dir = tmp_path / "dotnet-arch"
    dotnet_dir.mkdir()
    (dotnet_dir / "App.Tests.csproj").write_text(
        '<Project Sdk="Microsoft.NET.Sdk"><ItemGroup><PackageReference Include="NetArchTest.Rules" Version="1.3.2" /></ItemGroup></Project>',
        encoding="utf-8",
    )
    (dotnet_dir / "ArchTests.cs").write_text("class ArchTests {}\n", encoding="utf-8")

    def fake_which(name: str) -> str | None:
        return f"/bin/{name}" if name in {"mvn", "dotnet"} else None

    def fake_exec(cmd: list[str], cwd: Path, timeout: int) -> CommandExecution:
        return CommandExecution(command=" ".join(cmd), exit_code=0, stdout="Tests passed", stderr="", duration_ms=50)

    res_java_build = execute_architecture_rules(
        source_path=repo,
        output_dir=out,
        stack="java",
        allow_exec=True,
        allow_build=True,
        which_fn=fake_which,
        exec_fn=fake_exec,
    )
    assert res_java_build["native_executions"][0]["adapter"] == "ArchUnit"
    assert res_java_build["native_executions"][0]["passed"] is True

    res_dotnet_build = execute_architecture_rules(
        source_path=dotnet_dir,
        output_dir=out,
        stack="dotnet",
        allow_exec=True,
        allow_build=True,
        which_fn=fake_which,
        exec_fn=fake_exec,
    )
    assert res_dotnet_build["native_executions"][0]["adapter"] == "NetArchTest"
    assert res_dotnet_build["native_executions"][0]["passed"] is True


def test_static_analysis_records_silent_tool_errors_in_limitations(tmp_path: Path) -> None:
    """A2 : un scanner sortant avec exit_code != 0 et sortie vide expose stderr (masqué) dans limitations."""
    repo = _create_sample_git_repo(tmp_path)
    out = tmp_path / "out-err"

    def fake_which(name: str) -> str | None:
        return "/usr/local/bin/trivy" if name == "trivy" else None

    def fake_exec(cmd: list[str], cwd: Path, timeout: int) -> CommandExecution:
        return CommandExecution(
            command=" ".join(cmd),
            exit_code=1,
            stdout="",
            stderr="FATAL failed to resolve pom.xml parent: 401 token=ghp_123456789012345678901234567890123456",
            duration_ms=15,
        )

    res = execute_static_analysis(
        source_path=repo,
        output_dir=out,
        tools=("trivy",),
        allow_exec=True,
        which_fn=fake_which,
        exec_fn=fake_exec,
    )
    trivy_exec = res["tool_executions"][0]
    assert trivy_exec["exit_code"] == 1
    assert "error" in trivy_exec
    assert "ghp_123456789012345678901234567890123456" not in trivy_exec["error"]
    assert any("trivy" in lim and "code 1" in lim for lim in res["limitations"])
