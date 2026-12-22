"""Tests des fonctionnalités d'industrialisation (#3, #6, #7, #8, #9)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import tomllib

import pytest
import yaml

from myarchitec import __version__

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
    dispatch_inputs = (ci_triggers.get("workflow_dispatch") or {}).get("inputs") or {}
    assert "image_version" in dispatch_inputs
    assert "v*" in (ci_triggers.get("push") or {}).get("tags", [])
    assert {
        "test-linux",
        "test-windows",
        "docker-validate",
        "docker-publish",
        "github-release",
    } <= set(ci_yml["jobs"].keys())

    # Lot 1 : test-windows ne doit pas conditionner ruff sur une matrix inexistante
    win_ruff = next(s for s in ci_yml["jobs"]["test-windows"]["steps"] if "ruff check" in str(s.get("run", "")))
    assert "matrix.python-version" not in str(win_ruff.get("if", ""))

    # Lot 3 : docker-validate exécute hadolint + trivy + vérification des 7 scanners + pre-audit --allow-exec depuis l'image construite
    dv_steps = ci_yml["jobs"]["docker-validate"]["steps"]
    assert not any("aquasecurity/trivy-action" in str(s.get("uses", "")) for s in dv_steps)
    assert any("doctor --json" in str(s.get("run", "")) and "osv-scanner" in str(s.get("run", "")) for s in dv_steps)
    assert any("hadolint" in str(s.get("run", "")) and "myarchitec:ci" in str(s.get("run", "")) for s in dv_steps)
    assert any("trivy" in str(s.get("run", "")) and "myarchitec:ci" in str(s.get("run", "")) for s in dv_steps)
    assert any("pre-audit" in str(s.get("run", "")) and "--allow-exec" in str(s.get("run", "")) and "myarchitec:ci" in str(s.get("run", "")) for s in dv_steps)

    pub = ci_yml["jobs"]["docker-publish"]
    assert {"test-linux", "test-windows", "docker-validate"} <= set(pub["needs"])
    assert pub["permissions"]["packages"] == "write"
    assert pub["permissions"]["id-token"] == "write"
    assert "pull_request" in str(pub["if"])
    steps = pub["steps"]
    version_step = next(s for s in steps if s.get("id") == "version")
    assert "pyproject.toml" in str(version_step.get("run", ""))
    assert any(str(s.get("uses", "")).startswith("sigstore/cosign-installer@") for s in steps)
    login_step = next(s for s in steps if str(s.get("uses", "")).startswith("docker/login-action@"))
    assert login_step["with"]["registry"] == "ghcr.io"
    meta_steps = [s for s in steps if str(s.get("uses", "")).startswith("docker/metadata-action@")]
    assert len(meta_steps) >= 2
    assert "ghcr.io/${{ github.repository }}" in str(meta_steps[0]["with"]["images"])
    dockerhub_check = next(s for s in steps if s.get("id") == "dockerhub-check")
    dh_env = dockerhub_check.get("env") or {}
    assert dh_env.get("DOCKERHUB_REPOSITORY") == "${{ vars.DOCKERHUB_REPOSITORY }}"
    assert dh_env.get("DOCKERHUB_USERNAME") == "${{ secrets.DOCKERHUB_USERNAME }}"
    assert dh_env.get("DOCKERHUB_TOKEN") == "${{ secrets.DOCKERHUB_TOKEN }}"
    assert "repository=" in str(dockerhub_check.get("run", ""))
    assert "image=docker.io/" in str(dockerhub_check.get("run", ""))
    assert meta_steps[1]["with"]["images"] == "${{ steps.dockerhub-check.outputs.image }}"
    for meta_step in meta_steps:
        tags_str = str(meta_step["with"]["tags"])
        labels_str = str(meta_step["with"]["labels"])
        assert "steps.version.outputs.version" in tags_str
        assert "steps.version.outputs.major_minor" in tags_str
        assert "org.opencontainers.image.version=${{ steps.version.outputs.version }}" in labels_str
    push_steps = [s for s in steps if str(s.get("uses", "")).startswith("docker/build-push-action@")]
    assert len(push_steps) == 2
    for push_step in push_steps:
        assert push_step["with"]["push"] is True
        assert push_step["with"]["provenance"] == "mode=max"
        assert push_step["with"]["sbom"] is True
    cosign_steps = [s for s in steps if "cosign sign --yes" in str(s.get("run", ""))]
    assert len(cosign_steps) == 2
    dh_desc = next(s for s in steps if str(s.get("uses", "")).startswith("peter-evans/dockerhub-description@v5"))
    assert dh_desc.get("continue-on-error") is True
    assert dh_desc["with"]["repository"] == "${{ steps.dockerhub-check.outputs.repository }}"

    # Lot 4 : GitHub Release automatique sur tag v*
    rel = ci_yml["jobs"]["github-release"]
    assert rel["needs"] == ["docker-publish"]
    assert rel["permissions"]["contents"] == "write"
    assert "startsWith(github.ref, 'refs/tags/v')" in str(rel["if"])
    assert any("gh release create" in str(s.get("run", "")) for s in rel["steps"])

    pre_yml = yaml.safe_load(
        (root / ".github" / "workflows" / "architecture-pre-audit.yml").read_text(encoding="utf-8")
    )
    assert "permissions" in pre_yml
    assert "jobs" in pre_yml
    triggers = pre_yml.get("on") or pre_yml.get(True) or {}
    assert {"workflow_dispatch", "workflow_call"} <= set(triggers.keys())
    for trig in ("workflow_dispatch", "workflow_call"):
        assert "docker_image" in ((triggers.get(trig) or {}).get("inputs") or {})
        assert (
            (triggers[trig]["inputs"]["docker_image"]).get("default")
            == "ghcr.io/devdownin/myarchitect:latest"
        )
    pre_steps = pre_yml["jobs"]["pre-audit"]["steps"]
    assert any("docker run" in str(s.get("run", "")) and "pre-audit" in str(s.get("run", "")) for s in pre_steps)

    for tpl_name in ("github-actions-dossier.yml", "gitlab-ci-dossier.yml"):
        tpl_text = (root / "docs" / "ci-templates" / tpl_name).read_text(encoding="utf-8")
        tpl_data = yaml.safe_load(tpl_text)
        assert isinstance(tpl_data, dict)
        assert "MYARCHITEC_ALLOW_EXEC" in tpl_text
        assert "--allow-exec" in tpl_text


def test_ci_docker_image_version_resolution(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]

    with (root / "pyproject.toml").open("rb") as fh:
        pyproject_version = str(tomllib.load(fh)["project"]["version"]).strip()
    assert pyproject_version == __version__

    ci_yml = yaml.safe_load((root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    version_step = next(s for s in ci_yml["jobs"]["docker-publish"]["steps"] if s.get("id") == "version")
    run_block = str(version_step["run"])
    marker = "python3 - <<'EOF'\n"
    assert marker in run_block
    py_script = textwrap.dedent(run_block.split(marker, 1)[1].rsplit("\nEOF", 1)[0])

    def _run_resolver(extra_env: dict[str, str], out_name: str) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
        out_file = tmp_path / out_name
        env = os.environ.copy()
        env.pop("GITHUB_OUTPUT", None)
        env.update(
            {
                "GITHUB_OUTPUT": str(out_file),
                "INPUT_IMAGE_VERSION": "",
                "GITHUB_REF_TYPE": "branch",
                "GITHUB_REF_NAME": "main",
                "GITHUB_REF": "refs/heads/main",
                "PYTHONUTF8": "1",
                "PYTHONIOENCODING": "utf-8",
            }
        )
        env.update(extra_env)
        proc = subprocess.run(
            [sys.executable, "-c", py_script],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        outputs: dict[str, str] = {}
        if out_file.is_file():
            for line in out_file.read_text(encoding="utf-8").splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    outputs[k] = v
        return proc, outputs

    # 1. Push sur main sans input -> fallback pyproject.toml
    proc, out = _run_resolver({}, "out_main.txt")
    assert proc.returncode == 0, proc.stderr
    major, minor, _ = __version__.split(".", 2)
    assert out == {
        "version": __version__,
        "major_minor": f"{major}.{minor}",
        "is_stable": "true",
        "publish_latest": "true",
        "source": "pyproject.toml",
    }

    # 2. workflow_dispatch pré-release sur main -> ne pollue pas major.minor ni latest
    proc, out = _run_resolver({"INPUT_IMAGE_VERSION": "v0.4.0-rc.1"}, "out_prerelease.txt")
    assert proc.returncode == 0, proc.stderr
    assert out == {
        "version": "0.4.0-rc.1",
        "major_minor": "0.4",
        "is_stable": "false",
        "publish_latest": "false",
        "source": "workflow_dispatch",
    }

    # 3. Push d'un tag Git v* aligné sur pyproject.toml -> source git-tag, publish_latest=false
    proc, out = _run_resolver(
        {
            "GITHUB_REF_TYPE": "tag",
            "GITHUB_REF_NAME": f"v{__version__}",
            "GITHUB_REF": f"refs/tags/v{__version__}",
        },
        "out_tag.txt",
    )
    assert proc.returncode == 0, proc.stderr
    assert out == {
        "version": __version__,
        "major_minor": f"{major}.{minor}",
        "is_stable": "true",
        "publish_latest": "false",
        "source": "git-tag",
    }

    # 4. Push d'un tag Git v* incohérent avec pyproject.toml -> garde-fou bloquant
    proc, _ = _run_resolver(
        {
            "GITHUB_REF_TYPE": "tag",
            "GITHUB_REF_NAME": "v9.9.9",
            "GITHUB_REF": "refs/tags/v9.9.9",
        },
        "out_tag_mismatch.txt",
    )
    assert proc.returncode != 0
    assert "Incohérence de version" in proc.stderr

    # 5. Version invalide -> erreur explicite
    proc, _ = _run_resolver({"INPUT_IMAGE_VERSION": "invalid version!"}, "out_invalid.txt")
    assert proc.returncode != 0


def test_bootstrap_allow_exec_requests_all_static_tools(tmp_path: Path, monkeypatch) -> None:
    from myarchitec.report_mcp import bootstrap as boot_mod

    repo = tmp_path / "mini-repo"
    repo.mkdir()
    (repo / "README.md").write_text("# Mini\n", encoding="utf-8")
    out = tmp_path / "audit-out"

    captured: dict[str, object] = {}

    def fake_static(**kwargs):
        captured.update(kwargs)
        return {
            "tool_executions": [],
            "normalized_findings": [],
            "artifacts": [],
            "limitations": [],
        }

    def fake_arch_rules(**kwargs):
        return {"native_executions": [], "limitations": []}

    monkeypatch.setattr("myarchitec.tools_mcp.static_analysis.execute_static_analysis", fake_static)
    monkeypatch.setattr("myarchitec.tools_mcp.arch_rules.execute_architecture_rules", fake_arch_rules)

    boot_mod.bootstrap_audit_workspace(
        source_path=repo,
        output_dir=out,
        run_tools=True,
        allow_exec=True,
        render_png=False,
        pre_evaluate=False,
    )
    assert captured.get("allow_exec") is True
    assert captured.get("tools") == ("all",)
