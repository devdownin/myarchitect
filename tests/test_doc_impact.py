"""Tests du moteur d'impact documentaire (`doc_impact`), reproductibilité CI, CLI `impact-pr` et workflow YAML."""

from __future__ import annotations

from datetime import date
import hashlib
import json
from pathlib import Path
import subprocess

import yaml

from myarchitec.cli import main as cli_main
from myarchitec.common.labels import compute_maturity
from myarchitec.common.models import (
    AuditMetadata,
    AuditResults,
    ComplianceEntry,
    ComplianceStatus,
    Confidence,
    EvidenceRecord,
    EvidenceType,
    Finding,
    FindingProof,
    FindingStatus,
    InfoLevel,
    Priority,
    Severity,
)
from myarchitec.dat.models import (
    AdrEntry,
    ArchitectureKnowledgeModel,
    FactQualification,
    GenerationMetadata,
    GitMetadata,
)
from myarchitec.report_mcp.doc_impact import compute_documentation_impact, render_pr_impact_markdown
from myarchitec.report_mcp.graph_builder import build_unified_graph
from myarchitec.report_mcp.spec_registry import build_spec_registry_from_draft, load_spec_registry, save_spec_registry


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _create_two_commit_repo(repo: Path) -> tuple[str, str]:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "pom.xml").write_text(
        "<project><artifactId>order-service</artifactId></project>\n",
        encoding="utf-8",
    )
    pkg = repo / "src" / "main" / "java" / "com" / "acme"
    pkg.mkdir(parents=True)
    (pkg / "OrderService.java").write_text(
        "package com.acme;\n"
        "public class OrderService {\n"
        "    public void shipOrder(boolean cancelled) {\n"
        "        if (cancelled) throw new IllegalStateException();\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    (pkg / "OrderController.java").write_text(
        "package com.acme;\n"
        "public class OrderController {\n"
        "    private final OrderService svc = new OrderService();\n"
        "    public void ship() { svc.shipOrder(false); }\n"
        "}\n",
        encoding="utf-8",
    )
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@myarchitec.local")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "v1")
    base_sha = _git(repo, "rev-parse", "HEAD")

    # Commit 2 : modification de OrderService.shipOrder
    (pkg / "OrderService.java").write_text(
        "package com.acme;\n"
        "public class OrderService {\n"
        "    public void shipOrder(boolean cancelled) {\n"
        "        if (cancelled) throw new IllegalArgumentException(\"cancelled\");\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "v2: change exception in shipOrder")
    head_sha = _git(repo, "rev-parse", "HEAD")
    return base_sha, head_sha


def _seed_baseline(baseline: Path, commit_sha: str, *, compliant: bool = True) -> Path:
    baseline.mkdir(parents=True, exist_ok=True)
    (baseline / "evidence").mkdir(exist_ok=True)
    (baseline / "specs").mkdir(exist_ok=True)
    (baseline / "dat").mkdir(exist_ok=True)

    ev = EvidenceRecord(
        evidence_id="EV-001",
        audit_id="AUD-IMP-1",
        type=EvidenceType.SOURCE_REFERENCE,
        path="src/main/java/com/acme/OrderService.java",
        start_line=3,
        end_line=5,
        symbol="shipOrder",
        excerpt="if (cancelled) throw new IllegalStateException();",
    )
    (baseline / "evidence" / "evidence-index.json").write_text(
        json.dumps([ev.model_dump(mode="json")], indent=2), encoding="utf-8"
    )

    findings = []
    if not compliant:
        findings.append(
            Finding(
                finding_id="F-001",
                title="Exception non métier",
                domain="Résilience",
                severity=Severity.HIGH,
                confidence=Confidence.HIGH,
                status=FindingStatus.NON_COMPLIANT,
                related_requirements=["STD-012"],
                impacted_features=["FEAT-001"],
                info_level=InfoLevel.FACT,
                observation="Exception générique.",
                proofs=[
                    FindingProof(
                        path="src/main/java/com/acme/OrderService.java",
                        start_line=4,
                        end_line=4,
                        excerpt="throw new IllegalArgumentException",
                        evidence_id="EV-001",
                    )
                ],
                affected_components=["order-service"],
                impact="Erreurs mal typées.",
                recommendation="Utiliser une exception métier.",
                priority=Priority.P1,
                acceptance_criteria="Exception dédiée.",
            )
        )
    matrix = [
        ComplianceEntry(
            req_id="STD-012",
            domain="Résilience",
            requirement="Gestion d'erreurs cohérente",
            status=ComplianceStatus.COMPLIANT if compliant else ComplianceStatus.NON_COMPLIANT,
            severity=Severity.HIGH,
            confidence=Confidence.HIGH,
            justification="Vérifié.",
            evidence_refs=["EV-001"],
            finding_ids=[] if compliant else ["F-001"],
        )
    ]
    comp = compute_maturity(matrix, findings)
    audit = AuditResults(
        audit_id="AUD-IMP-1",
        metadata=AuditMetadata(
            project="Order Service",
            project_slug="order-service",
            repository="org/order-service",
            commit=commit_sha,
            audit_date=date(2026, 12, 19),
            referential="Standard",
            referential_version="1.2",
        ),
        summary={
            "overall_maturity": comp.overall_maturity,
            "compliance_stats": comp.compliance_stats,
            "findings_by_severity": comp.findings_by_severity,
            "not_verifiable_rate": comp.not_verifiable_rate,
        },
        compliance_matrix=matrix,
        findings=findings,
    )
    audit_path = baseline / "audit-results.json"
    audit_path.write_text(json.dumps(audit.model_dump(mode="json"), indent=2), encoding="utf-8")

    dat = ArchitectureKnowledgeModel(
        generation_metadata=GenerationMetadata(
            generated_at="2026-12-19T12:00:00+00:00",
            git=GitMetadata(commit_sha=commit_sha, source_kind="git"),
        ),
        component_id="order-service",
        component_name="Order Service",
        adrs_validated=[
            AdrEntry(
                adr_id="ADR-001",
                title="Exceptions domaine",
                status="VALIDATED",
                decision="Exceptions typées",
                qualification=FactQualification.DECLARED,
            )
        ],
    )
    (baseline / "dat" / "dat-knowledge.json").write_text(
        json.dumps(dat.model_dump(mode="json"), indent=2), encoding="utf-8"
    )

    draft = {
        "project_name": "Order Service",
        "commit": commit_sha,
        "applications": [{"id": "APP-01", "name": "order-service"}],
        "functional_domains": [
            {
                "id": "FEAT-001",
                "domain": "orders",
                "name": "Expédition commandes",
                "summary": "Expédition",
                "symbol": "OrderService",
                "evidence": "`src/main/java/com/acme/OrderService.java:2`",
            }
        ],
        "use_cases": [
            {
                "id": "UC-001",
                "title": "Expédier une commande",
                "info_level": "deduction",
                "symbol": "OrderController.ship",
                "evidence": ["`src/main/java/com/acme/OrderController.java:4`"],
                "main_flow": "Appelle shipOrder.",
            }
        ],
        "business_rules": [
            {
                "id": "RG-001",
                "rule": "Une commande annulée ne peut être expédiée",
                "values": "cancelled",
                "info_level": "deduction",
                "symbol": "OrderService.shipOrder",
                "evidence": "`src/main/java/com/acme/OrderService.java:3-5`",
                "linked_features": ["FEAT-001"],
                "linked_requirements": ["STD-012"],
            }
        ],
    }
    reg, _ = build_spec_registry_from_draft(draft, project_slug="order-service")
    save_spec_registry(reg, baseline / "specs" / "spec-registry.json")
    build_unified_graph(baseline)
    return audit_path


def test_doc_impact_detects_stale_items_and_is_strictly_reproducible(tmp_path: Path) -> None:
    repo = tmp_path / "order-service"
    base_sha, head_sha = _create_two_commit_repo(repo)
    baseline = tmp_path / "baseline"
    _seed_baseline(baseline, base_sha)

    res1 = compute_documentation_impact(repo, baseline, base_ref=base_sha, head_ref=head_sha)
    res2 = compute_documentation_impact(repo, baseline, base_ref=base_sha, head_ref=head_sha)

    # Reproductibilité stricte
    assert res1["impact_hash"] == res2["impact_hash"]
    assert res1["stale_specs"] == res2["stale_specs"]
    assert res1["stale_requirements"] == res2["stale_requirements"]

    stale_spec_ids = {s["id"] for s in res1["stale_specs"]}
    assert "RG-001" in stale_spec_ids
    assert "FEAT-001" in stale_spec_ids
    assert any(r["id"] == "STD-012" for r in res1["stale_requirements"])
    assert any(a["id"] == "ADR-001" for a in res1["stale_adrs"])
    assert res1["summary"]["stale_arc42_sections_count"] >= 1

    # apply_stale est non destructif sur baseline
    base_graph_hash = hashlib.sha256((baseline / "myarchitec-graph.json").read_bytes()).hexdigest()
    stale_out = tmp_path / "stale-out"
    res_apply = compute_documentation_impact(
        repo, baseline, base_ref=base_sha, head_ref=head_sha, apply_stale=True, output_dir=stale_out
    )
    assert hashlib.sha256((baseline / "myarchitec-graph.json").read_bytes()).hexdigest() == base_graph_hash
    updated_reg = load_spec_registry(res_apply["written_files"]["spec_registry"])
    rg1 = next(i for i in updated_reg.items if i.id == "RG-001")
    assert rg1.qualification == FactQualification.STALE

    md = render_pr_impact_markdown(res1)
    assert "RG-001" in md
    assert "STD-012" in md
    assert "unresolved_calls" in md


def test_cli_impact_pr_exit_codes_and_workflow_yaml(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "order-service"
    base_sha, head_sha = _create_two_commit_repo(repo)
    baseline = tmp_path / "baseline"
    _seed_baseline(baseline, base_sha, compliant=True)

    current_dir = tmp_path / "current"
    curr_audit = _seed_baseline(current_dir, head_sha, compliant=False)

    out_dir = tmp_path / "pr-out"
    rc_ok = cli_main(
        ["impact-pr", str(repo), "--baseline", str(baseline), "--base", base_sha, "--head", head_sha, "--out", str(out_dir)]
    )
    assert rc_ok == 0
    assert (out_dir / "pr-impact.md").is_file()
    assert (out_dir / "pr-impact.json").is_file()
    _ = capsys.readouterr()

    # --fail-on-stale -> code 2
    rc_stale = cli_main(
        ["impact-pr", str(repo), "--baseline", str(baseline), "--base", base_sha, "--head", head_sha, "--fail-on-stale", "--json"]
    )
    assert rc_stale == 2
    _ = capsys.readouterr()

    # --fail-on-regression -> code 2
    rc_reg = cli_main(
        [
            "impact-pr",
            str(repo),
            "--baseline",
            str(baseline),
            "--base",
            base_sha,
            "--head",
            head_sha,
            "--current-audit",
            str(curr_audit),
            "--fail-on-regression",
            "--json",
        ]
    )
    assert rc_reg == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["has_audit_regression"] is True

    # Workflow YAML valide
    wf_path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "architecture-pr-impact.yml"
    wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
    assert "pr-impact" in wf["jobs"]


def test_render_pr_impact_markdown_uses_racine_for_unnamed_component() -> None:
    impact = {
        "project_name": "SpectraLLM",
        "project_slug": "spectrallm",
        "base": "5410cb10aaaa",
        "commit": "7cf52a24bbbb",
        "impact_hash": "sha256:0123456789abcdef0123456789abcdef",
        "summary": {
            "changed_files": 4,
            "components_modified": 1,
            "components_impacted": 0,
            "components_possibly_impacted": 0,
            "stale_specs_count": 0,
            "stale_requirements_count": 0,
            "stale_adrs_count": 0,
            "stale_arc42_sections_count": 0,
            "unresolved_calls": 0,
        },
        "components": [
            {"name": None, "path": ".", "verdict": "modified", "changed_files": ["README.md"], "impacted_count": 0, "unresolved_calls": 0}
        ],
        "stale_specs": [],
        "stale_requirements": [],
        "stale_adrs": [],
        "stale_arc42_sections": [],
        "coverage": {"resolved_ratio": 1.0, "reasons": []},
    }
    md = render_pr_impact_markdown(impact)
    assert "`(racine)`" in md
    assert "`None`" not in md
