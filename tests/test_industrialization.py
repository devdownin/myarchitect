"""Tests des fonctionnalités d'industrialisation (#3, #6, #7, #8, #9)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess

import pytest
import yaml

from myarchitec.cli import main as cli_main
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.models import MaturityLevel, SourceKind
from myarchitec.common.workspace import is_git_remote_url, resolve_source
from myarchitec.repo_mcp.dependencies import extract_dependency_graph
from myarchitec.repo_mcp.inventory import collect_repository_inventory
from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
from myarchitec.report_mcp.review import (
    apply_human_review_sheet,
    export_human_review_sheet,
)
from myarchitec.report_mcp.state import (
    set_compliance_entry,
    upsert_finding_entry,
)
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


def _create_bare_remote_repo(base: Path) -> tuple[str, Path]:
    src = base / "remote-src"
    (src / "src" / "main" / "java" / "com" / "acme" / "a").mkdir(parents=True)
    (src / "src" / "main" / "java" / "com" / "acme" / "b").mkdir(parents=True)
    (src / "src" / "main" / "resources").mkdir(parents=True)
    (src / "pom.xml").write_text(
        """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>com.acme</groupId>
  <artifactId>remote-demo</artifactId>
  <version>1.0.0</version>
</project>
""",
        encoding="utf-8",
    )
    (src / "src" / "main" / "java" / "com" / "acme" / "a" / "Alpha.java").write_text(
        "package com.acme.a;\nimport com.acme.b.Beta;\npublic class Alpha { Beta b; }\n",
        encoding="utf-8",
    )
    (src / "src" / "main" / "java" / "com" / "acme" / "b" / "Beta.java").write_text(
        "package com.acme.b;\nimport com.acme.a.Alpha;\npublic class Beta { Alpha a; }\n",
        encoding="utf-8",
    )
    (src / "src" / "main" / "resources" / "application.yml").write_text(
        "aws:\n  key: AKIAIOSFODNN7EXAMPLE\n",
        encoding="utf-8",
    )
    _git(src, "init")
    _git(src, "config", "user.name", "RemoteTest")
    _git(src, "config", "user.email", "remote@example.com")
    _git(src, "add", ".")
    _git(src, "commit", "-m", "initial")

    bare = base / "remote-bare.git"
    _git(base, "clone", "--bare", str(src), str(bare))
    return bare.resolve().as_uri(), src


def test_remote_git_url_resolution_and_audit(tmp_path: Path) -> None:
    assert is_git_remote_url("https://github.com/org/repo.git") is True
    assert is_git_remote_url("git@github.com:org/repo.git") is True
    assert is_git_remote_url(r"C:\app\GitHub\myarchitec") is False

    remote_url, _ = _create_bare_remote_repo(tmp_path)
    descriptor = resolve_source(remote_url)
    assert descriptor.kind == SourceKind.GIT_REMOTE
    assert descriptor.commit is not None

    with pytest.raises(AuditError) as missing_ref:
        resolve_source(remote_url, ref="missing-branch-xyz")
    assert missing_ref.value.code == ErrorCode.COMMIT_NOT_FOUND

    inv = collect_repository_inventory(remote_url)
    assert inv["source"]["kind"] == "git_remote"
    assert any(m["artifact_id"] == "remote-demo" for m in inv["modules"]["maven"])

    deps = extract_dependency_graph(remote_url)
    assert ["com.acme.a", "com.acme.b"] in deps["package_graph"]["cycles"]


def test_human_review_yaml_export_and_apply(tmp_path: Path) -> None:
    _, src = _create_bare_remote_repo(tmp_path)
    out = tmp_path / "out-review"
    boot = bootstrap_audit_workspace(source_path=src, output_dir=out, pre_evaluate=False)
    results_path = Path(boot["files"]["audit_results"])

    upsert_finding_entry(
        audit_results_path=results_path,
        source_path=src,
        finding={
            "title": "Secret AWS codé en dur",
            "domain": "Sécurité & secrets",
            "severity": "critical",
            "confidence": "high",
            "status": "non_compliant",
            "related_requirements": ["STD-019"],
            "info_level": "fact",
            "observation": "Clé AWS détectée.",
            "proofs": [
                {
                    "path": "src/main/resources/application.yml",
                    "start_line": 2,
                    "end_line": 2,
                    "excerpt": "  key: AKIAIOSFODNN7EXAMPLE",
                }
            ],
            "impact": "Compromission cloud.",
            "recommendation": "Utiliser Vault.",
            "priority": "P0",
            "acceptance_criteria": "0 alerte gitleaks",
        },
    )
    set_compliance_entry(
        audit_results_path=results_path,
        req_id="STD-019",
        status="non_compliant",
        confidence="high",
        justification="Secret exposé.",
        finding_ids=["F-001"],
    )
    for rid in ("STD-001", "STD-002", "STD-003", "STD-004", "STD-005", "STD-006"):
        set_compliance_entry(
            audit_results_path=results_path,
            req_id=rid,
            status="compliant",
            confidence="high",
            justification="Conforme.",
        )

    exported = export_human_review_sheet(results_path)
    sheet_path = Path(exported["review_sheet_path"])
    assert sheet_path.is_file()
    assert exported["findings_count"] == 1
    assert exported["requirements_count"] >= 1

    # L'architecte valide une dérogation sur F-001 dans human-review.yml
    sheet_data = yaml.safe_load(sheet_path.read_text(encoding="utf-8"))
    sheet_data["findings"][0]["status"] = "waived"
    sheet_data["findings"][0]["reviewer"] = "Architecte SI"
    sheet_data["findings"][0]["waiver_reason"] = "Clé de démo isolée hors prod"
    sheet_path.write_text(yaml.safe_dump(sheet_data, sort_keys=False, allow_unicode=True), encoding="utf-8")

    applied = apply_human_review_sheet(
        audit_results_path=results_path,
        review_sheet_path=sheet_path,
        regenerate_report=True,
        output_dir=out,
        source_path=src,
    )
    assert applied["applied_findings"] == ["F-001"]
    assert applied["summary"]["overall_maturity"]["capped_by_critical_finding"] is False
    assert applied["summary"]["overall_maturity"]["level"] == MaturityLevel.GOOD.value
    assert Path(applied["regenerated_files"]["docx"]).is_file()


def test_unified_mcp_resources_and_prompts() -> None:
    srv = create_unified_server(profile="read-only")

    resources = asyncio.run(srv.list_resources())
    uris = {str(r.uri) for r in resources}
    assert {
        "myarchitec://skill/software-architecture-audit",
        "myarchitec://referential/standard",
        "myarchitec://heuristics/detection",
        "myarchitec://schemas/audit-results",
    } <= uris

    ref_contents = asyncio.run(srv.read_resource("myarchitec://referential/standard"))
    assert "STD-001" in ref_contents[0].content

    prompts = asyncio.run(srv.list_prompts())
    prompt_names = {p.name for p in prompts}
    assert {"audit-readonly", "audit-full", "audit-compare"} <= prompt_names

    p_res = asyncio.run(srv.get_prompt("audit-readonly", {"source_path": "/repos/demo"}))
    assert "bootstrap_audit" in p_res.messages[0].content.text


def test_cli_pre_audit_gates_and_clean_repo(tmp_path: Path, capsys) -> None:
    _, dirty_src = _create_bare_remote_repo(tmp_path)
    out_dirty = tmp_path / "out-dirty"
    exit_dirty = cli_main(
        [
            "pre-audit",
            str(dirty_src),
            "--out",
            str(out_dirty),
            "--fail-on-cycles",
            "--fail-on-secrets",
            "--json",
        ]
    )
    assert exit_dirty == 2
    payload_dirty = json.loads(capsys.readouterr().out)
    assert payload_dirty["gates_passed"] is False
    assert payload_dirty["metrics"]["package_cycles"] >= 1
    assert payload_dirty["metrics"]["secret_alerts"] >= 1
    assert Path(payload_dirty["summary_path"]).is_file()
    assert Path(payload_dirty["files"]["docx"]).is_file()
    assert Path(payload_dirty["files"]["html"]).is_file()
    assert Path(payload_dirty["files"]["md"]).is_file()

    # Dépôt sain sans cycle ni secret
    clean = tmp_path / "clean-repo"
    (clean / "src").mkdir(parents=True)
    (clean / "src" / "Main.java").write_text("package com.acme;\npublic class Main {}\n", encoding="utf-8")
    out_clean = tmp_path / "out-clean"
    exit_clean = cli_main(
        [
            "pre-audit",
            str(clean),
            "--out",
            str(out_clean),
            "--audience",
            "executive",
            "--fail-on-cycles",
            "--fail-on-secrets",
            "--json",
        ]
    )
    assert exit_clean == 0
    payload_clean = json.loads(capsys.readouterr().out)
    assert payload_clean["gates_passed"] is True
    assert Path(payload_clean["files"]["docx"]).name.startswith("audit-executive-")
    assert Path(payload_clean["files"]["html"]).is_file()
    assert Path(payload_clean["files"]["md"]).is_file()

    out_norep = tmp_path / "out-norep"
    exit_norep = cli_main(["pre-audit", str(clean), "--out", str(out_norep), "--no-report", "--json"])
    assert exit_norep == 0
    payload_norep = json.loads(capsys.readouterr().out)
    assert "docx" not in payload_norep["files"]
    assert "html" not in payload_norep["files"]


def test_docker_and_github_workflows_are_valid() -> None:
    root = Path(__file__).resolve().parents[1]
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    assert "USER auditor" in dockerfile
    assert "ENTRYPOINT" in dockerfile
    assert "LICENSE" in dockerfile
    assert "MYARCHITEC_HOME=/app" in dockerfile
    assert "semgrep-venv" in dockerfile
    assert "TRIVY_VERSION=0.77.0" in dockerfile

    compose = yaml.safe_load((root / "docker-compose.audit.yml").read_text(encoding="utf-8"))
    svc = compose["services"]["myarchitec-pre-audit"]
    assert svc["network_mode"] == "none"
    assert svc["read_only"] is True
    assert "ghcr.io/devdownin/myarchitect:latest" in svc["image"]
    assert "build" not in svc

    ci_yml = yaml.safe_load((root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    assert "permissions" in ci_yml
    assert "concurrency" in ci_yml
    ci_triggers = ci_yml.get("on") or ci_yml.get(True) or {}
    assert "workflow_dispatch" in ci_triggers
    assert "v*" in (ci_triggers.get("push") or {}).get("tags", [])
    assert {"test-linux", "test-windows", "docker-validate", "docker-publish"} <= set(ci_yml["jobs"].keys())

    pub = ci_yml["jobs"]["docker-publish"]
    assert {"test-linux", "test-windows", "docker-validate"} <= set(pub["needs"])
    assert pub["permissions"]["packages"] == "write"
    assert "pull_request" in str(pub["if"])
    steps = pub["steps"]
    login_step = next(s for s in steps if str(s.get("uses", "")).startswith("docker/login-action@"))
    assert login_step["with"]["registry"] == "ghcr.io"
    meta_step = next(s for s in steps if str(s.get("uses", "")).startswith("docker/metadata-action@"))
    assert "ghcr.io/${{ github.repository }}" in str(meta_step["with"]["images"])
    push_step = next(s for s in steps if str(s.get("uses", "")).startswith("docker/build-push-action@"))
    assert push_step["with"]["push"] is True

    pre_yml = yaml.safe_load(
        (root / ".github" / "workflows" / "architecture-pre-audit.yml").read_text(encoding="utf-8")
    )
    assert "permissions" in pre_yml
    assert "jobs" in pre_yml
    triggers = pre_yml.get("on") or pre_yml.get(True) or {}
    assert {"workflow_dispatch", "workflow_call"} <= set(triggers.keys())
