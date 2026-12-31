"""Tests d'isolation licence, sécurité et configuration du sidecar Repowise MCP (Lot B)."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml

from myarchitec.common.redaction import contains_unredacted_secret


ROOT = Path(__file__).resolve().parents[1]


def test_core_license_and_dependencies_stay_isolated_from_repowise() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8").lower()
    assert "repowise" not in pyproject
    assert "gitnexus" not in pyproject

    base_dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8").lower()
    assert "repowise" not in base_dockerfile
    assert "gitnexus" not in base_dockerfile


def test_repowise_sidecar_dockerfile_constraints() -> None:
    dockerfile_path = ROOT / "compose" / "Dockerfile.repowise-sidecar"
    assert dockerfile_path.is_file()
    raw = dockerfile_path.read_text(encoding="utf-8")

    assert contains_unredacted_secret(raw) == []
    assert "AGPL-3.0-or-later" in raw
    assert "REPOWISE_VERSION=0.63.0" in raw
    assert 'repowise==${REPOWISE_VERSION}' in raw
    assert "USER repowise" in raw
    assert "EXPOSE 7338" in raw
    assert "REPOWISE_ACCEPT_AGPL_LICENSE=false" in raw
    assert "HEALTHCHECK" in raw


def test_repowise_sidecar_entrypoint_lf_and_fail_closed() -> None:
    ep_path = ROOT / "compose" / "repowise-sidecar-entrypoint.sh"
    assert ep_path.is_file()
    raw_bytes = ep_path.read_bytes()
    assert b"\r\n" not in raw_bytes, "L'entrypoint POSIX doit utiliser uniquement des fins de ligne LF."

    text = raw_bytes.decode("utf-8")
    assert contains_unredacted_secret(text) == []
    assert 'REPOWISE_ACCEPT_AGPL_LICENSE' in text
    assert 'AGPL-3.0-or-later' in text
    assert 'shutil.copytree' in text
    assert '"/target"' in text
    assert '"/work/repo"' in text
    assert 'if [ ! -d /work/repo/.git ]' in text
    # Une clé vide, transmise par Compose, ferait refuser tous les appels (401)
    assert text.index('unset REPOWISE_API_KEY') < text.index('exec repowise mcp')
    assert 'repowise init --yes --no-prose --no-editor-setup' in text
    assert 'repowise mcp /work/repo' in text
    assert '--transport streamable-http' in text
    assert 'set_finding_status' not in text
    assert 'generate_refactoring_code' not in text


def test_repowise_compose_overlay_and_governance_and_docs() -> None:
    overlay_path = ROOT / "compose" / "repowise-sidecar.yml"
    assert overlay_path.is_file()
    overlay_raw = overlay_path.read_text(encoding="utf-8")
    assert contains_unredacted_secret(overlay_raw) == []
    assert "AGPL-3.0-or-later" in overlay_raw

    overlay = yaml.safe_load(overlay_raw)
    services = overlay["services"]
    assert "repowise-mcp" in services
    assert "kex-anharness" in services

    rw = services["repowise-mcp"]
    assert rw["build"]["dockerfile"] == "compose/Dockerfile.repowise-sidecar"
    assert any(":/target:ro" in v for v in rw["volumes"])
    assert any("127.0.0.1" in p and ":7338" in p for p in rw["ports"])
    assert any("/work" in t for t in rw["tmpfs"])
    assert "myarchitec-net" in rw["networks"]
    assert "healthcheck" in rw

    rw_env = rw["environment"]
    assert "REPOWISE_ACCEPT_AGPL_LICENSE" in rw_env
    assert ":?" in rw_env["REPOWISE_ACCEPT_AGPL_LICENSE"]
    default_tools = rw_env["REPOWISE_MCP_TOOLS"]
    assert "set_finding_status" not in default_tools
    assert "generate_refactoring_code" not in default_tools
    assert "get_execution_flows" in default_tools
    assert "get_dependency_path" in default_tools

    kex = services["kex-anharness"]
    assert kex["depends_on"]["repowise-mcp"]["condition"] == "service_healthy"
    kex_env = kex["environment"]
    assert kex_env["SPRING_AI_MCP_CLIENT_STREAMABLEHTTP_CONNECTIONS_REPOWISE_URL"] == "http://repowise-mcp:7338"
    assert kex_env["SPRING_AI_MCP_CLIENT_STREAMABLEHTTP_CONNECTIONS_REPOWISE_ENDPOINT"] == "/mcp"

    gov_raw = (ROOT / "compose" / "kex-myarchitec.yml").read_text(encoding="utf-8")
    assert contains_unredacted_secret(gov_raw) == []
    gov = yaml.safe_load(gov_raw)
    rules = gov["kex"]["agent"]["tools"]["rules"]
    assert rules["set_finding_status"]["governed-only"] is True
    assert rules["generate_refactoring_code"]["governed-only"] is True
    ttl = gov["kex"]["agent"]["tools"]["read-cache"]["ttl"]
    assert {"get_overview", "get_execution_flows", "discover_topology", "extract_spec_surfaces"} <= set(ttl.keys())

    env_example = (ROOT / ".env.kex-anharness.example").read_text(encoding="utf-8")
    assert contains_unredacted_secret(env_example) == []
    assert "REPOWISE_ACCEPT_AGPL_LICENSE" in env_example

    master_skill = (ROOT / "skills" / "software-specification-discovery" / "SKILL.md").read_text(encoding="utf-8")
    assert "get_execution_flows" in master_skill
    assert "verify_references=True" in master_skill
    assert "AGPL-3.0-or-later" in master_skill

    dotnet_skill = (ROOT / "skills" / "spec-dotnet" / "SKILL.md").read_text(encoding="utf-8")
    assert "VB.NET" in dotnet_skill and "repowise" in dotnet_skill

    for doc_rel in ("docs/integration-clients.md", "README.md"):
        doc_text = (ROOT / doc_rel).read_text(encoding="utf-8")
        assert "compose/repowise-sidecar.yml" in doc_text
        assert "AGPL-3.0-or-later" in doc_text


def test_repowise_compose_config_renders_only_when_license_accepted() -> None:
    docker_bin = shutil.which("docker")
    if not docker_bin:
        pytest.skip("Docker CLI indisponible sur cette machine.")

    compose_args = [
        docker_bin,
        "compose",
        "-f",
        str(ROOT / "docker-compose.kex-anharness.yml"),
        "-f",
        str(ROOT / "compose" / "repowise-sidecar.yml"),
        "config",
    ]

    # 1) Sans REPOWISE_ACCEPT_AGPL_LICENSE, Compose doit refuser le rendu (fail-closed)
    env_without = os.environ.copy()
    env_without.pop("REPOWISE_ACCEPT_AGPL_LICENSE", None)
    denied = subprocess.run(compose_args, cwd=ROOT, env=env_without, capture_output=True, text=True)
    assert denied.returncode != 0

    # 2) Avec REPOWISE_ACCEPT_AGPL_LICENSE=true, le manifeste fusionné est valide
    env_with = os.environ.copy()
    env_with["REPOWISE_ACCEPT_AGPL_LICENSE"] = "true"
    accepted = subprocess.run(compose_args, cwd=ROOT, env=env_with, capture_output=True, text=True)
    assert accepted.returncode == 0, accepted.stderr
    rendered = yaml.safe_load(accepted.stdout)
    assert "repowise-mcp" in rendered["services"]
    kex_env = rendered["services"]["kex-anharness"]["environment"]
    assert kex_env["SPRING_AI_MCP_CLIENT_STREAMABLEHTTP_CONNECTIONS_REPOWISE_URL"] == "http://repowise-mcp:7338"
