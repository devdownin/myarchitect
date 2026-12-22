"""Tests du lot d'automatisation : CLI doctor/setup, serveur unifié, bootstrap_audit et outils incrémentaux."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess

from myarchitec.cli import main as cli_main, run_doctor, run_setup
from myarchitec.common.models import MaturityLevel
from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
from myarchitec.report_mcp.report_generator import generate_report
from myarchitec.report_mcp.state import (
    set_compliance_entry,
    set_human_review_status,
    upsert_finding_entry,
    upsert_remediation_entry,
    upsert_risk_entry,
)
from myarchitec.report_mcp.validator import validate_results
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


def _create_java_repo(base: Path) -> Path:
    repo = base / "auto-java-repo"
    (repo / "src" / "main" / "java" / "com" / "acme").mkdir(parents=True)
    (repo / "src" / "main" / "resources").mkdir(parents=True)
    (repo / "pom.xml").write_text(
        """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>com.acme</groupId>
  <artifactId>auto-java</artifactId>
  <version>1.0.0</version>
  <properties><java.version>21</java.version></properties>
</project>
""",
        encoding="utf-8",
    )
    (repo / "src" / "main" / "java" / "com" / "acme" / "OrderController.java").write_text(
        """package com.acme;
import org.springframework.web.bind.annotation.*;
@RestController
public class OrderController {
    @GetMapping("/orders")
    public String list() { return "ok"; }
}
""",
        encoding="utf-8",
    )
    (repo / "src" / "main" / "resources" / "application.yml").write_text(
        "aws:\n  key: AKIAIOSFODNN7EXAMPLE\n",
        encoding="utf-8",
    )
    _git(repo, "init")
    _git(repo, "config", "user.name", "Tester")
    _git(repo, "config", "user.email", "tester@example.com")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    return repo


def test_cli_doctor_and_setup_modes(tmp_path: Path, capsys) -> None:
    report = run_doctor()
    assert report["core_ok"] is True
    assert report["schemas_synchronized"] is True
    assert "git" in report["available_external_tools"]

    assert cli_main(["doctor", "--json"]) == 0
    out_json = json.loads(capsys.readouterr().out)
    assert out_json["core_ok"] is True

    # Setup Claude en mode unified, fusion avec un .mcp.json pré-existant
    claude_dir = tmp_path / "claude-proj"
    claude_dir.mkdir()
    (claude_dir / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"other-server": {"command": "echo"}}}),
        encoding="utf-8",
    )
    res_claude = run_setup(
        client="claude",
        mode="unified",
        profile="read-only",
        target_dir=claude_dir,
    )
    mcp_data = json.loads((claude_dir / ".mcp.json").read_text(encoding="utf-8"))
    assert "other-server" in mcp_data["mcpServers"]
    assert "myarchitec" in mcp_data["mcpServers"]
    assert "--profile" in mcp_data["mcpServers"]["myarchitec"]["args"]
    assert (claude_dir / ".claude" / "skills" / "software-architecture-audit" / "SKILL.md").is_file()
    assert res_claude["skill_action"] == "copied"

    # Setup kex-anharness en mode split + profile full
    kex_dir = tmp_path / "kex-proj"
    kex_dir.mkdir()
    run_setup(
        client="kex-anharness",
        mode="split",
        profile="full",
        target_dir=kex_dir,
    )
    kex_cfg = json.loads((kex_dir / "mcp_config.json").read_text(encoding="utf-8"))
    assert {"myarchitec-repo", "myarchitec-tools", "myarchitec-report"} <= set(
        kex_cfg["mcpServers"].keys()
    )
    assert "--allow-exec" in kex_cfg["mcpServers"]["myarchitec-tools"]["args"]
    assert (kex_dir / ".agents" / "skills" / "software-architecture-audit" / "SKILL.md").is_file()

    # Dry-run n'écrit rien
    dry_dir = tmp_path / "dry-proj"
    dry_dir.mkdir()
    res_dry = run_setup(client="generic", target_dir=dry_dir, dry_run=True)
    assert res_dry["dry_run"] is True
    assert not (dry_dir / "mcp_config.json").exists()


def test_unified_server_enforces_profile_and_supports_bootstrap(tmp_path: Path) -> None:
    repo = _create_java_repo(tmp_path)
    out_ro = tmp_path / "out-ro"
    out_full = tmp_path / "out-full"

    srv_ro = create_unified_server(profile="read-only")
    denied = asyncio.run(
        srv_ro.call_tool("run_static_analysis", {"source_path": str(repo), "output_dir": str(out_ro)})
    )
    assert denied.structured_content["error"]["code"] == "EXECUTION_NOT_AUTHORIZED"

    srv_full = create_unified_server(profile="full")
    allowed = asyncio.run(
        srv_full.call_tool(
            "run_static_analysis",
            {"source_path": str(repo), "output_dir": str(out_full), "tools": ["gitleaks"]},
        )
    )
    assert "error" not in allowed.structured_content
    assert len(allowed.structured_content["normalized_findings"]) == 1


def test_bootstrap_and_incremental_state_workflow(tmp_path: Path) -> None:
    repo = _create_java_repo(tmp_path)
    out = tmp_path / "out-workflow"

    boot = bootstrap_audit_workspace(
        source_path=repo,
        output_dir=out,
        run_tools=False,
    )
    results_path = Path(boot["files"]["audit_results"])
    assert Path(boot["files"]["manifest"]).is_file()
    assert Path(boot["files"]["discovery_bundle"]).is_file()
    assert results_path.is_file()
    assert boot["overview"]["requirements_count"] == 35

    # Le draft issu du bootstrap doit déjà passer validate_results
    qa_initial = validate_results(results_path, source_path=repo, output_dir=out)
    assert qa_initial["valid"] is True

    # 1. Ajouter un constat CRITIQUE avec secret masqué automatiquement
    up_f = upsert_finding_entry(
        audit_results_path=results_path,
        source_path=repo,
        finding={
            "title": "Secret AWS en dur",
            "domain": "Sécurité & secrets",
            "severity": "critical",
            "confidence": "high",
            "status": "non_compliant",
            "related_requirements": ["STD-019"],
            "info_level": "fact",
            "observation": "Clé AWS détectée dans application.yml.",
            "proofs": [
                {
                    "path": "src/main/resources/application.yml",
                    "start_line": 2,
                    "end_line": 2,
                    "excerpt": "  key: AKIAIOSFODNN7EXAMPLE",
                }
            ],
            "impact": "Compromission cloud.",
            "recommendation": "Externaliser la clé vers Vault.",
            "priority": "P0",
            "acceptance_criteria": "gitleaks clean",
        },
    )
    assert up_f["finding"]["finding_id"] == "F-001"
    assert "AKIAIOSFODNN7EXAMPLE" not in up_f["finding"]["proofs"][0]["excerpt"]

    # 2. Mettre à jour STD-019 (poids 2.0) en non_compliant + STD-001..006 en compliant
    #    STD-034 (poids 1.5) est pré-évalué conforme par le catalogue EOL (versions supportées)
    #    (score pondéré 7.7 / 9.7 = 79.4 -> GOOD, plafonné à MEDIUM par le constat critique)
    set_compliance_entry(
        audit_results_path=results_path,
        req_id="STD-019",
        status="non_compliant",
        confidence="high",
        justification="Clé AWS codée en dur.",
        finding_ids=["F-001"],
    )
    for ok_req in ("STD-001", "STD-002", "STD-004", "STD-005", "STD-006"):
        set_compliance_entry(
            audit_results_path=results_path,
            req_id=ok_req,
            status="compliant",
            confidence="high",
            justification="Vérifié conforme.",
        )
    comp_after_crit = set_compliance_entry(
        audit_results_path=results_path,
        req_id="STD-003",
        status="compliant",
        confidence="high",
        justification="Domaine isolé.",
    )
    assert comp_after_crit["summary"]["overall_maturity"]["score_0_100"] == 79.4
    assert comp_after_crit["summary"]["overall_maturity"]["level"] == MaturityLevel.MEDIUM.value
    assert comp_after_crit["summary"]["overall_maturity"]["capped_by_critical_finding"] is True

    # 3. Ajouter risque + action P0
    r_res = upsert_risk_entry(
        results_path,
        {
            "description": "Fuite de clé AWS",
            "likelihood": "high",
            "impact": "critical",
            "level": "critical",
            "related_findings": ["F-001"],
        },
    )
    assert r_res["risk"]["risk_id"] == "R-001"

    act_res = upsert_remediation_entry(
        results_path,
        {
            "priority": "P0",
            "title": "Révoquer et externaliser la clé AWS",
            "related_findings": ["F-001"],
            "effort_estimate": {"min_days": 0.5, "max_days": 1.0},
            "acceptance_criteria": "gitleaks clean",
            "is_quick_win": True,
        },
    )
    assert act_res["remediation_action"]["action_id"] == "ACT-001"

    # 4. Dérogation humaine sur F-001 -> vérifie mise à jour revue
    rev = set_human_review_status(
        results_path,
        target_type="finding",
        target_id="F-001",
        status="waived",
        reviewer="Lead Architect",
        waiver_reason="Environnement sandbox éphémère en cours de décommissionnement",
    )
    assert rev["summary"]["overall_maturity"]["capped_by_critical_finding"] is False
    assert rev["summary"]["overall_maturity"]["level"] == MaturityLevel.GOOD.value

    # 5. Génération finale DOCX + MD réussie sans erreur
    gen = generate_report(audit_results_path=results_path, output_dir=out, source_path=repo)
    assert gen["qa_valid"] is True
    assert Path(gen["generated_files"]["docx"]).is_file()
    assert Path(gen["generated_files"]["md"]).is_file()
