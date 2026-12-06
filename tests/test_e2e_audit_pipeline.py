"""Tests bout-en-bout du pipeline complet (Java Git, .NET, dossier sans Git) et `compare_audits`."""

from __future__ import annotations

import asyncio
from datetime import date
import json
from pathlib import Path
import subprocess

from docx import Document

from myarchitec.common.models import (
    AuditMetadata,
    AuditResults,
    ComplianceEntry,
    ComplianceStatus,
    Confidence,
    EffortEstimate,
    Finding,
    FindingProof,
    FindingStatus,
    HumanReview,
    HumanReviewStatus,
    InfoLevel,
    InventorySection,
    Priority,
    RemediationAction,
    RiskItem,
    Severity,
)
from myarchitec.common.redaction import contains_unredacted_secret
from myarchitec.repo_mcp.server import create_server as create_repo_server
from myarchitec.report_mcp.compare import compare_audit_results
from myarchitec.report_mcp.server import create_server as create_report_server
from myarchitec.tools_mcp.server import create_server as create_tools_server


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


def _make_java_repo(base: Path) -> Path:
    repo = base / "e2e-java-service"
    (repo / "src" / "main" / "java" / "com" / "acme").mkdir(parents=True)
    (repo / "src" / "main" / "resources").mkdir(parents=True)
    (repo / "pom.xml").write_text(
        """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>com.acme</groupId>
  <artifactId>e2e-java-service</artifactId>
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
    public String get() { return "ok"; }
}
""",
        encoding="utf-8",
    )
    (repo / "src" / "main" / "resources" / "application.yml").write_text(
        "spring:\n  datasource:\n    password: ${DB_PASSWORD}\n",
        encoding="utf-8",
    )
    _git(repo, "init")
    _git(repo, "config", "user.name", "E2E")
    _git(repo, "config", "user.email", "e2e@example.com")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial commit")
    return repo


def _make_dotnet_repo(base: Path) -> Path:
    root = base / "e2e-dotnet-service"
    (root / "App").mkdir(parents=True)
    (root / "App.sln").write_text(
        'Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "App", "App\\App.csproj", "{11111111-1111-1111-1111-111111111111}"\nEndProject\n',
        encoding="utf-8",
    )
    (root / "App" / "App.csproj").write_text(
        '<Project Sdk="Microsoft.NET.Sdk.Web"><PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>\n',
        encoding="utf-8",
    )
    (root / "App" / "HealthController.cs").write_text(
        "using Microsoft.AspNetCore.Mvc;\nnamespace App;\n[ApiController]\npublic class HealthController : ControllerBase {\n    [HttpGet(\"/health\")] public string Get() => \"ok\";\n}\n",
        encoding="utf-8",
    )
    return root


def _make_plain_dir_with_secret(base: Path) -> Path:
    folder = base / "e2e-plain-folder"
    (folder / "src").mkdir(parents=True)
    (folder / "src" / "Config.java").write_text(
        'package com.acme;\npublic class Config { String key = "AKIAIOSFODNN7EXAMPLE"; }\n',
        encoding="utf-8",
    )
    return folder


def _build_full_matrix(catalog: list[dict], non_compliant_req: str | None, finding_id: str | None) -> list[ComplianceEntry]:
    entries: list[ComplianceEntry] = []
    for req in catalog:
        rid = req["id"]
        if non_compliant_req and rid == non_compliant_req and finding_id:
            entries.append(
                ComplianceEntry(
                    req_id=rid,
                    domain=req["domain"],
                    requirement=req["title"],
                    status=ComplianceStatus.NON_COMPLIANT,
                    severity=Severity(req["severity"]),
                    confidence=Confidence.HIGH,
                    justification="Écart démontré par preuve vérifiable.",
                    evidence_refs=["EV-001"],
                    finding_ids=[finding_id],
                )
            )
        elif req["applicability"] == "Toujours":
            entries.append(
                ComplianceEntry(
                    req_id=rid,
                    domain=req["domain"],
                    requirement=req["title"],
                    status=ComplianceStatus.COMPLIANT,
                    severity=Severity(req["severity"]),
                    confidence=Confidence.HIGH,
                    justification="Vérifié sur le dépôt audité.",
                )
            )
        else:
            entries.append(
                ComplianceEntry(
                    req_id=rid,
                    domain=req["domain"],
                    requirement=req["title"],
                    status=ComplianceStatus.NOT_APPLICABLE,
                    severity=Severity(req["severity"]),
                    confidence=Confidence.HIGH,
                    justification=f"Condition '{req['applicability']}' non applicable au périmètre.",
                )
            )
    return entries


def _run_e2e_audit(
    target: Path,
    out_dir: Path,
    project_slug: str,
    proof_rel_path: str,
    proof_line: int,
    proof_excerpt: str,
    non_compliant_req: str | None = None,
) -> Path:
    repo_srv = create_repo_server()
    tools_srv = create_tools_server(allow_exec=True)
    report_srv = create_report_server()

    inv = asyncio.run(repo_srv.call_tool("repository_inventory", {"source_path": str(target)})).structured_content
    asyncio.run(repo_srv.call_tool("dependency_graph", {"source_path": str(target)})).structured_content
    asyncio.run(
        repo_srv.call_tool(
            "architecture_map",
            {"source_path": str(target), "output_dir": str(out_dir)},
        )
    )
    asyncio.run(repo_srv.call_tool("scan_heuristics", {"source_path": str(target)}))

    # Exécution statique isolée (gitleaks ou fallback Python)
    asyncio.run(
        tools_srv.call_tool(
            "run_static_analysis",
            {"source_path": str(target), "output_dir": str(out_dir), "tools": ["gitleaks"]},
        )
    )

    cat_res = asyncio.run(report_srv.call_tool("load_requirements", {})).structured_content
    reqs = cat_res["catalog"]["requirements"]

    asyncio.run(
        report_srv.call_tool(
            "record_audit_evidence",
            {
                "output_dir": str(out_dir),
                "source_path": str(target),
                "evidence": {
                    "evidence_id": "EV-001",
                    "audit_id": f"AUD-{project_slug}",
                    "type": "source_reference",
                    "path": proof_rel_path,
                    "start_line": proof_line,
                    "end_line": proof_line,
                    "excerpt": proof_excerpt,
                },
            },
        )
    )

    findings: list[Finding] = []
    risks: list[RiskItem] = []
    actions: list[RemediationAction] = []
    if non_compliant_req:
        findings.append(
            Finding(
                finding_id="F-001",
                title="Secret détecté dans le code source",
                domain="Sécurité & secrets",
                severity=Severity.CRITICAL,
                confidence=Confidence.HIGH,
                status=FindingStatus.NON_COMPLIANT,
                related_requirements=[non_compliant_req],
                info_level=InfoLevel.FACT,
                observation="Une clé d'accès est présente en dur dans le code.",
                proofs=[
                    FindingProof(
                        path=proof_rel_path,
                        start_line=proof_line,
                        end_line=proof_line,
                        excerpt="public class Config { String key = \"AKIA****…\"; }",
                        evidence_id="EV-001",
                    )
                ],
                impact="Compromission potentielle d'accès.",
                recommendation="Révoquer la clé et utiliser un gestionnaire de secrets.",
                priority=Priority.P0,
                acceptance_criteria="0 alerte gitleaks.",
                human_review=HumanReview(status=HumanReviewStatus.VALIDATED, reviewer="Architecte"),
            )
        )
        risks.append(
            RiskItem(
                risk_id="R-001",
                description="Fuite de secret depuis le code source",
                likelihood=Severity.HIGH,
                impact=Severity.CRITICAL,
                level=Severity.CRITICAL,
                related_findings=["F-001"],
            )
        )
        actions.append(
            RemediationAction(
                action_id="ACT-001",
                priority=Priority.P0,
                title="Supprimer et révoquer la clé exposée",
                related_findings=["F-001"],
                effort_estimate=EffortEstimate(min_days=0.5, max_days=1.0),
                acceptance_criteria="gitleaks clean",
                is_quick_win=True,
            )
        )

    matrix = _build_full_matrix(reqs, non_compliant_req, "F-001" if non_compliant_req else None)
    src_info = inv["source"]
    results_stub = AuditResults(
        audit_id=f"AUD-{project_slug}",
        metadata=AuditMetadata(
            project=project_slug,
            project_slug=project_slug,
            repository=str(target),
            branch=src_info.get("branch"),
            commit=src_info.get("commit"),
            directory_sha256=src_info.get("directory_sha256"),
            audit_date=date(2026, 12, 6),
            referential=cat_res["catalog"]["name"],
            referential_version=cat_res["catalog"]["version"],
        ),
        summary={
            "overall_maturity": {"score_0_100": 0.0, "level": "low", "method": "pending"},
            "compliance_stats": {
                "total": 0,
                "compliant": 0,
                "partially_compliant": 0,
                "non_compliant": 0,
                "not_verifiable": 0,
                "not_applicable": 0,
                "evaluable": 0,
            },
            "findings_by_severity": {},
            "not_verifiable_rate": 0.0,
            "strengths": ["Structure claire"],
        },
        inventory=InventorySection(languages=inv["languages"], frameworks=inv["frameworks"]),
        compliance_matrix=matrix,
        findings=findings,
        risks=risks,
        remediation_plan=actions,
    )
    results_path = out_dir / "audit-results.json"
    results_path.write_text(
        json.dumps(results_stub.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    qa_res = asyncio.run(
        report_srv.call_tool(
            "validate_audit_results",
            {
                "audit_results_path": str(results_path),
                "source_path": str(target),
                "output_dir": str(out_dir),
                "rewrite_summary": True,
            },
        )
    ).structured_content
    assert qa_res["valid"] is True

    gen_res = asyncio.run(
        report_srv.call_tool(
            "generate_audit_report",
            {
                "audit_results_path": str(results_path),
                "output_dir": str(out_dir),
                "source_path": str(target),
            },
        )
    ).structured_content
    assert gen_res["qa_valid"] is True

    docx_path = Path(gen_res["generated_files"]["docx"])
    md_path = Path(gen_res["generated_files"]["md"])
    assert docx_path.exists()
    assert md_path.exists()

    doc = Document(str(docx_path))
    doc_text = "\n".join(p.text for p in doc.paragraphs)
    assert contains_unredacted_secret(doc_text) == []
    assert contains_unredacted_secret(results_path.read_text(encoding="utf-8")) == []
    return results_path


def test_e2e_java_dotnet_and_plain_directory_and_compare_audits(tmp_path: Path) -> None:
    # 1. Java Git repo
    java_repo = _make_java_repo(tmp_path)
    java_out = tmp_path / "out-java"
    java_res = _run_e2e_audit(
        target=java_repo,
        out_dir=java_out,
        project_slug="e2e-java-service",
        proof_rel_path="src/main/java/com/acme/OrderController.java",
        proof_line=3,
        proof_excerpt="@RestController",
    )
    assert _git(java_repo, "status", "--porcelain") == ""

    # 2. .NET local dir
    dotnet_dir = _make_dotnet_repo(tmp_path)
    dotnet_out = tmp_path / "out-dotnet"
    _run_e2e_audit(
        target=dotnet_dir,
        out_dir=dotnet_out,
        project_slug="e2e-dotnet-service",
        proof_rel_path="App/HealthController.cs",
        proof_line=3,
        proof_excerpt="[ApiController]",
    )

    # 3. Dossier sans Git avec secret en dur (vérifie masquage bout-en-bout)
    plain_dir = _make_plain_dir_with_secret(tmp_path)
    plain_out = tmp_path / "out-plain"
    plain_res = _run_e2e_audit(
        target=plain_dir,
        out_dir=plain_out,
        project_slug="e2e-plain-folder",
        proof_rel_path="src/Config.java",
        proof_line=2,
        proof_excerpt='public class Config { String key = "AKIAIOSFODNN7EXAMPLE"; }',
        non_compliant_req="STD-019",
    )

    # 4. compare_audits (baseline = plain_res avec STD-019 NON_COMPLIANT, current = java_res 100% COMPLIANT)
    report_srv = create_report_server()
    cmp_res = asyncio.run(
        report_srv.call_tool(
            "compare_audits",
            {
                "baseline_results_path": str(plain_res),
                "current_results_path": str(java_res),
            },
        )
    ).structured_content
    assert cmp_res["maturity_delta"]["score_delta"] > 0
    assert any(item["req_id"] == "STD-019" for item in cmp_res["requirements_diff"]["improved"])
    assert any(f["finding_id"] == "F-001" for f in cmp_res["findings_diff"]["resolved"])
    # Repository différent -> warning explicite de comparabilité
    assert cmp_res["comparable"] is False
    assert len(cmp_res["comparability_warnings"]) >= 1

    # Vérification comparaison directe sans alerte si même repo/référentiel
    same_cmp = compare_audit_results(java_res, java_res)
    assert same_cmp["comparable"] is True
    assert same_cmp["maturity_delta"]["score_delta"] == 0.0
