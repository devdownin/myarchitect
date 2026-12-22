"""Tests des packs YAML modulaires, filtres tags/gate, heuristiques thématiques et verdict Go/No-Go CAT."""

from __future__ import annotations

import asyncio
from datetime import date
import json
from pathlib import Path

from docx import Document
import pytest

from myarchitec.cli import main as cli_main
from myarchitec.common.errors import AuditError
from myarchitec.common.labels import compute_maturity
from myarchitec.common.models import (
    AuditMetadata,
    AuditResults,
    ComplianceEntry,
    ComplianceStatus,
    Confidence,
    Finding,
    FindingProof,
    FindingStatus,
    InfoLevel,
    InventorySection,
    Priority,
    Severity,
)
from myarchitec.repo_mcp.heuristics import run_heuristics_scan
from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
from myarchitec.report_mcp.report_generator import generate_report
from myarchitec.report_mcp.requirements import list_requirement_packs, load_requirements_catalog
from myarchitec.report_mcp.server import create_server as create_report_server
from myarchitec.unified_mcp.server import create_unified_server


def _create_polyglot_thematic_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "polyglot-app"
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / "helm").mkdir(parents=True)
    (repo / "ai-service").mkdir(parents=True)
    (repo / "web-ui" / "src").mkdir(parents=True)

    # Dockerfile Java sans MaxRAMPercentage -> déclenche ECO-H01
    (repo / "Dockerfile").write_text(
        "FROM eclipse-temurin:21-jre-alpine\n"
        "COPY app.jar /app.jar\n"
        'ENTRYPOINT ["java", "-jar", "/app.jar"]\n',
        encoding="utf-8",
    )

    # Workflow CI avec action non épinglée + curl|sh -> déclenche SC-H01 et SC-H02
    (repo / ".github" / "workflows" / "ci.yml").write_text(
        "name: CI\n"
        "on: [push]\n"
        "jobs:\n"
        "  build:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
        "      - run: curl -sSL https://example.com/install.sh | bash\n",
        encoding="utf-8",
    )

    # YAML hors .github/workflows ne doit PAS déclencher SC-H02
    (repo / "helm" / "values.yaml").write_text(
        "image:\n"
        "  uses: example/chart@v1\n",
        encoding="utf-8",
    )

    # Service Python IA/MCP -> déclenche AI-H01, AI-H02 + détection ai-mcp dans pyproject.toml
    (repo / "ai-service" / "pyproject.toml").write_text(
        '[project]\nname = "ai-agent"\ndependencies = ["fastmcp>=1.0", "openai>=1.0"]\n',
        encoding="utf-8",
    )
    (repo / "ai-service" / "agent.py").write_text(
        "import subprocess\n"
        "from openai import OpenAI\n"
        "client = OpenAI()\n"
        "def run_tool(cmd: str) -> bytes:\n"
        "    return subprocess.run(cmd, shell=True).stdout\n",
        encoding="utf-8",
    )

    # Frontend React -> déclenche FE-H01, FE-H02 + détection frontend-rgaa dans package.json
    (repo / "web-ui" / "package.json").write_text(
        '{"name": "web-ui", "dependencies": {"react": "^18.3.0"}}\n',
        encoding="utf-8",
    )
    (repo / "web-ui" / "src" / "Panel.tsx").write_text(
        "export function Panel({ html }: { html: string }) {\n"
        "  return <div><img src='/logo.png' /><div dangerouslySetInnerHTML={{ __html: html }} /></div>;\n"
        "}\n",
        encoding="utf-8",
    )
    return repo


def test_default_and_all_yaml_packs_catalog() -> None:
    default_cat = load_requirements_catalog()
    assert default_cat["count"] == 35
    assert default_cat["catalog"]["active_packs"] == ["core", "enterprise-vap"]
    default_ids = [r["id"] for r in default_cat["catalog"]["requirements"]]
    assert default_ids[0] == "STD-001"
    assert default_ids[-1] == "STD-035"
    reqs_by_id = {r["id"]: r for r in default_cat["catalog"]["requirements"]}
    assert reqs_by_id["STD-019"]["gate"] == "blocking_cat"
    assert reqs_by_id["STD-019"]["pack"] == "core"
    assert "security" in reqs_by_id["STD-019"]["tags"]
    assert reqs_by_id["STD-019"]["weight"] > 1.0
    assert reqs_by_id["STD-028"]["pack"] == "enterprise-vap"

    all_cat = load_requirements_catalog(profiles=["all"])
    assert all_cat["count"] == 60
    assert len(all_cat["catalog"]["active_packs"]) == 10
    all_ids = {r["id"] for r in all_cat["catalog"]["requirements"]}
    assert len(all_ids) == 60
    assert {"AI-001", "SC-002", "FE-002", "ECO-001", "MT-001", "OPS-001", "DORA-001", "HDS-001"} <= all_ids

    packs_meta = list_requirement_packs()
    assert len(packs_meta) == 10
    assert sum(p["count"] for p in packs_meta) == 60


def test_requirements_tags_and_gate_filters_and_validation() -> None:
    rgpd_cat = load_requirements_catalog(profiles="all", tags=["rgpd"])
    rgpd_ids = {r["id"] for r in rgpd_cat["catalog"]["requirements"]}
    assert {"STD-022", "STD-030", "STD-031", "AI-002", "MT-002"} <= rgpd_ids

    nis2_cat = load_requirements_catalog(profiles="all", tags=["nis2"])
    nis2_ids = {r["id"] for r in nis2_cat["catalog"]["requirements"]}
    assert {"STD-019", "STD-020", "SC-001", "SC-002", "SC-003"} <= nis2_ids

    cat_blocking = load_requirements_catalog(profiles="all", gate="blocking_cat")
    assert all(r["gate"] == "blocking_cat" for r in cat_blocking["catalog"]["requirements"])
    assert cat_blocking["count"] >= 15

    with pytest.raises(AuditError):
        load_requirements_catalog(profiles=["pack-inexistant"])
    with pytest.raises(AuditError):
        load_requirements_catalog(gate="invalid_gate")
    with pytest.raises(AuditError):
        load_requirements_catalog(tags=["tag-introuvable-xyz"])


def test_thematic_heuristics_and_bootstrap_auto_packs(tmp_path: Path) -> None:
    repo = _create_polyglot_thematic_repo(tmp_path)

    heur = run_heuristics_scan(repo)
    triggered = {h["rule_id"]: h for h in heur["heuristics"]}
    assert {"AI-H01", "AI-H02", "SC-H01", "SC-H02", "FE-H01", "FE-H02", "ECO-H01"} <= set(triggered)

    # Vérifier que SC-H02 ne matche que .github/workflows/ et pas helm/values.yaml
    sc_paths = {m["path"] for m in triggered["SC-H02"]["matches"]}
    assert sc_paths == {".github/workflows/ci.yml"}

    out = tmp_path / "boot-auto"
    boot = bootstrap_audit_workspace(
        source_path=repo,
        output_dir=out,
        profiles="auto",
    )
    active = set(boot["overview"]["active_packs"])
    assert {"core", "enterprise-vap", "ai-mcp", "supply-chain-nis2", "frontend-rgaa", "finops-greenit", "release-ops"} <= active
    assert boot["overview"]["requirements_count"] > 35
    assert boot["overview"]["cat_blocking_count"] > 0

    results_data = json.loads(Path(boot["files"]["audit_results"]).read_text(encoding="utf-8"))
    entries = {e["req_id"]: e for e in results_data["compliance_matrix"]}
    assert "SC-002" in entries
    assert entries["SC-002"]["gate"] == "blocking_cat"
    assert "supply-chain" in entries["SC-002"]["tags"]


def test_html_dashboard_and_docx_cat_governance_rendering(tmp_path: Path) -> None:
    repo = tmp_path / "cat-demo"
    (repo / "src").mkdir(parents=True)
    demo_file = repo / "src" / "Main.java"
    demo_file.write_text("public class Main {}\n", encoding="utf-8")

    out = tmp_path / "audit-out"
    out.mkdir(parents=True)

    finding = Finding(
        finding_id="F-001",
        title="Secret ou faille critique bloquante CAT",
        domain="Sécurité & secrets",
        severity=Severity.CRITICAL,
        confidence=Confidence.HIGH,
        status=FindingStatus.NON_COMPLIANT,
        related_requirements=["STD-019"],
        info_level=InfoLevel.FACT,
        observation="Clé exposée dans le fichier de configuration.",
        proofs=[
            FindingProof(
                path="src/Main.java",
                start_line=1,
                end_line=1,
                excerpt="public class Main {}",
            )
        ],
        impact="Compromission des accès en production.",
        recommendation="Externaliser dans un gestionnaire de secrets.",
        priority=Priority.P0,
        acceptance_criteria="Zéro secret en clair.",
    )
    matrix = [
        ComplianceEntry(
            req_id="STD-019",
            domain="Sécurité & secrets",
            requirement="Aucun secret en dur",
            status=ComplianceStatus.NON_COMPLIANT,
            severity=Severity.CRITICAL,
            confidence=Confidence.HIGH,
            justification="Constat F-001 ouvert.",
            finding_ids=["F-001"],
            tags=["security", "cat"],
            gate="blocking_cat",
        ),
        ComplianceEntry(
            req_id="ECO-002",
            domain="FinOps & Écoconception",
            requirement="Rétention logs/artefacts bornée",
            status=ComplianceStatus.COMPLIANT,
            severity=Severity.MEDIUM,
            confidence=Confidence.HIGH,
            justification="Conforme.",
            tags=["finops", "green-it"],
            gate="advisory",
        ),
    ]
    comp = compute_maturity(matrix, [finding])
    results = AuditResults(
        audit_id="AUD-CAT-TEST",
        metadata=AuditMetadata(
            project="CAT Demo",
            project_slug="cat-demo",
            repository=str(repo),
            audit_date=date(2026, 12, 7),
            referential="Référentiel test",
            referential_version="1.3",
        ),
        summary={
            "overall_maturity": comp.overall_maturity,
            "compliance_stats": comp.compliance_stats,
            "findings_by_severity": comp.findings_by_severity,
            "not_verifiable_rate": comp.not_verifiable_rate,
            "strengths": ["Sobriété des logs vérifiée."],
        },
        inventory=InventorySection(languages=[{"name": "Java", "files": 1}]),
        compliance_matrix=matrix,
        findings=[finding],
        risks=[],
        remediation_plan=[],
    )
    res_path = out / "audit-results.json"
    res_path.write_text(json.dumps(results.model_dump(mode="json"), indent=2), encoding="utf-8")

    gen = generate_report(
        audit_results_path=res_path,
        output_dir=out,
        formats=["docx", "html", "md"],
        source_path=repo,
    )
    assert gen["qa_valid"] is True
    html_text = Path(gen["generated_files"]["html"]).read_text(encoding="utf-8")
    assert "catGovernanceBanner" in html_text
    assert "NO-GO CAT" in html_text
    assert 'id="tagFilter"' in html_text
    assert 'id="catOnly"' in html_text
    assert 'data-gate="blocking_cat"' in html_text
    assert 'data-tags="security,cat"' in html_text
    assert '<span class="badge badge-cat">CAT</span>' in html_text

    doc = Document(gen["generated_files"]["docx"])
    full_text = "\n".join(p.text for p in doc.paragraphs)
    table_text = "\n".join(
        cell.text for tbl in doc.tables for row in tbl.rows for cell in row.cells
    )
    assert "NO-GO CAT" in (full_text + "\n" + table_text)
    assert "STD-019 [CAT]" in table_text


def test_mcp_and_cli_packs_integration(tmp_path: Path, capsys) -> None:
    report_srv = create_report_server(allow_exec=False)
    mcp_res = asyncio.run(
        report_srv.call_tool("load_requirements", {"profiles": ["ai-mcp"], "gate": "blocking_cat"})
    )
    payload = (
        mcp_res.structuredContent
        if getattr(mcp_res, "structuredContent", None)
        else json.loads(mcp_res.content[0].text)
    )
    assert payload["count"] == 1
    assert payload["catalog"]["requirements"][0]["id"] == "AI-001"
    assert len(payload["available_packs"]) == 10

    unified = create_unified_server(profile="read-only")
    resources = asyncio.run(unified.list_resources())
    assert "myarchitec://referential/packs" in {str(r.uri) for r in resources}
    packs_res = asyncio.run(unified.read_resource("myarchitec://referential/packs"))
    packs_json = json.loads(packs_res[0].content)
    assert len(packs_json["packs"]) == 10

    repo = _create_polyglot_thematic_repo(tmp_path)
    out = tmp_path / "cli-out"
    code = cli_main(
        [
            "pre-audit",
            str(repo),
            "--out",
            str(out),
            "--packs",
            "auto",
            "--json",
        ]
    )
    assert code == 0
    cli_payload = json.loads(capsys.readouterr().out)
    assert "ai-mcp" in cli_payload["metrics"]["active_packs"]
    assert cli_payload["metrics"]["requirements_count"] > 35


def test_recommend_packs_ignores_scanned_but_undetected_stacks() -> None:
    """`active_stacks` liste les piles scannées : seules les piles avec indices doivent activer un pack."""
    from myarchitec.report_mcp.requirements import recommend_packs_for_inventory

    inventory = {
        "languages": [{"name": "Java", "files": 50, "lines": 4000}],
        "frameworks": [{"name": "Spring Boot", "evidence_files": ["pom.xml"]}],
        "dependencies": [
            {"ecosystem": "maven", "group_id": "org.springframework.boot", "artifact_id": "spring-boot-starter-web"}
        ],
        "deployment": [],
        "ci_cd": [],
    }
    heuristics = {
        "active_stacks": ["ai_mcp", "container", "finops", "frontend", "java", "kafka", "rgpd", "supply_chain"],
        "detected_stacks": ["java"],
        "heuristics": [{"rule_id": "JAVA-005", "stack": "java", "total_occurrences": 2}],
        "by_requirement": {"STD-012": ["JAVA-005"]},
    }
    packs = recommend_packs_for_inventory(inventory=inventory, heuristics=heuristics)
    assert packs == ["core", "enterprise-vap"]

    # Rétro-compatibilité : sans `detected_stacks`, déduction depuis les indices réels.
    legacy = dict(heuristics)
    legacy.pop("detected_stacks")
    assert recommend_packs_for_inventory(inventory=inventory, heuristics=legacy) == ["core", "enterprise-vap"]


def test_recommend_packs_reads_inventory_dicts() -> None:
    from myarchitec.report_mcp.requirements import recommend_packs_for_inventory

    inventory = {
        "languages": [{"name": "Java"}],
        "dependencies": [{"ecosystem": "maven", "group_id": "org.springframework.ai", "artifact_id": "spring-ai-openai"}],
        "deployment": [{"kind": "dockerfile", "path": "Dockerfile"}],
        "ci_cd": [{"kind": "github_actions", "path": ".github/workflows/ci.yml"}],
    }
    packs = recommend_packs_for_inventory(inventory=inventory, heuristics={"detected_stacks": []})
    assert "ai-mcp" in packs
    assert "supply-chain-nis2" in packs
    assert "release-ops" in packs
    assert "frontend-rgaa" not in packs
