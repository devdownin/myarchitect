"""Tests des 6 contrôles de validation croisée inter-livrables (`validate_dossier_consistency`)."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path

import pytest
import yaml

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
    Priority,
    Severity,
)
from myarchitec.dat.models import (
    ArchitectureKnowledgeModel,
    C4DiagramSpec,
    C4Element,
    GenerationMetadata,
    GitMetadata,
)
from myarchitec.report_mcp.cross_validator import validate_dossier_consistency
from myarchitec.report_mcp.dossier import build_project_dossier
from myarchitec.report_mcp.graph_builder import build_unified_graph
from myarchitec.report_mcp.spec_registry import build_spec_registry_from_draft, save_spec_registry


def _make_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "pom.xml").write_text("<project><artifactId>orders</artifactId></project>\n", encoding="utf-8")
    src = repo / "src" / "main" / "java" / "com" / "acme"
    src.mkdir(parents=True)
    (src / "OrderController.java").write_text(
        "package com.acme;\n"
        "import org.springframework.web.bind.annotation.*;\n"
        "@RestController\n"
        "@RequestMapping(\"/api/orders\")\n"
        "public class OrderController {\n"
        "    @GetMapping(\"/{id}\")\n"
        "    public String get(@PathVariable String id) { return id; }\n"
        "}\n",
        encoding="utf-8",
    )
    return repo


def _make_dossier(root: Path, *, commit: str = "deadbeef12", spec_commit: str | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    specs = root / "specs"
    specs.mkdir(exist_ok=True)
    dat_dir = root / "dat"
    dat_dir.mkdir(exist_ok=True)

    f1 = Finding(
        finding_id="F-001",
        title="Contrôle auth",
        domain="Sécurité",
        severity=Severity.HIGH,
        confidence=Confidence.HIGH,
        status=FindingStatus.NON_COMPLIANT,
        related_requirements=["STD-019"],
        impacted_features=["FEAT-001"],
        info_level=InfoLevel.FACT,
        observation="Auth absente.",
        proofs=[
            FindingProof(
                path="src/main/java/com/acme/OrderController.java",
                start_line=6,
                end_line=7,
                excerpt='@GetMapping("/{id}")',
            )
        ],
        affected_components=["orders"],
        impact="Exposition.",
        recommendation="Protéger.",
        priority=Priority.P1,
        acceptance_criteria="OK.",
    )
    matrix = [
        ComplianceEntry(
            req_id="STD-019",
            domain="Sécurité",
            requirement="Auth",
            status=ComplianceStatus.NON_COMPLIANT,
            severity=Severity.HIGH,
            confidence=Confidence.HIGH,
            justification="Non protégé.",
            finding_ids=["F-001"],
        )
    ]
    comp = compute_maturity(matrix, [f1])
    audit = AuditResults(
        audit_id="AUD-CV-001",
        metadata=AuditMetadata(
            project="Orders",
            project_slug="orders",
            repository="org/orders",
            commit=commit,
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
        findings=[f1],
    )
    (root / "audit-results.json").write_text(json.dumps(audit.model_dump(mode="json"), indent=2), encoding="utf-8")

    draft = {
        "project_name": "Orders",
        "commit": spec_commit or commit,
        "applications": [{"id": "APP-01", "name": "orders"}],
        "functional_domains": [
            {
                "id": "FEAT-001",
                "domain": "orders",
                "name": "Gestion commandes",
                "summary": "Commandes",
                "symbol": "OrderController",
                "evidence": "`src/main/java/com/acme/OrderController.java:5-7`",
            }
        ],
    }
    reg, _ = build_spec_registry_from_draft(draft, project_slug="orders")
    save_spec_registry(reg, specs / "spec-registry.json")
    build_unified_graph(root)
    return root


def test_cross_validation_passes_on_consistent_dossier(tmp_path: Path, capsys) -> None:
    repo = _make_repo(tmp_path / "repo")
    out = _make_dossier(tmp_path / "dossier")
    # OpenAPI cohérent avec OrderController
    (out / "specs" / "openapi-inferred.yaml").write_text(
        yaml.safe_dump({"openapi": "3.1.0", "paths": {"/api/orders/{id}": {"get": {"summary": "get"}}}}),
        encoding="utf-8",
    )

    res = validate_dossier_consistency(out, source_path=repo, baseline_dir=out)
    assert res["valid"] is True
    assert res["errors"] == []
    assert res["checks"]["api_vs_code"]["status"] == "passed"
    assert res["checks"]["req_and_rules_vs_evidence"]["status"] == "passed"
    assert res["checks"]["word_html_json_alignment"]["status"] == "passed"
    assert res["checks"]["version_diff_reproducibility"]["status"] == "passed"

    rc = cli_main(["validate-dossier", str(out), "--source", str(repo), "--json"])
    assert rc == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["valid"] is True


def test_cross_validation_blocks_phantom_openapi_and_broken_proof_and_c4_and_commit_drift(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "repo")
    out = _make_dossier(tmp_path / "dossier", commit="aaaaaaa1", spec_commit="bbbbbbb2")

    # 1. Endpoint OpenAPI fantôme
    (out / "specs" / "openapi-inferred.yaml").write_text(
        yaml.safe_dump({"openapi": "3.1.0", "paths": {"/api/ghost": {"delete": {"summary": "ghost"}}}}),
        encoding="utf-8",
    )

    # 2. Élément C4 OBSERVED sans preuve ni module observé
    dat = ArchitectureKnowledgeModel(
        generation_metadata=GenerationMetadata(
            generated_at="2026-12-19T12:00:00+00:00",
            git=GitMetadata(commit_sha="aaaaaaa1", source_kind="git"),
        ),
        component_id="orders",
        component_name="Orders",
        c4_diagrams=[
            C4DiagramSpec(
                level="container",
                title="Containers",
                elements=[
                    C4Element(id="phantom_svc", name="PhantomService", kind="container", status="OBSERVED", evidence_refs=[])
                ],
            )
        ],
    )
    (out / "dat" / "dat-knowledge.json").write_text(json.dumps(dat.model_dump(mode="json"), indent=2), encoding="utf-8")

    # 3. Preuve SpecSourceAnchor cassée (ligne 999)
    reg_file = out / "specs" / "spec-registry.json"
    reg_raw = json.loads(reg_file.read_text(encoding="utf-8"))
    reg_raw["items"][0]["sources"][0]["start_line"] = 999
    reg_raw["items"][0]["sources"][0]["end_line"] = 999
    reg_file.write_text(json.dumps(reg_raw, indent=2), encoding="utf-8")

    res = validate_dossier_consistency(out, source_path=repo)
    assert res["valid"] is False
    assert res["checks"]["api_vs_code"]["status"] == "failed"
    assert res["checks"]["c4_vs_code"]["status"] == "failed"
    assert res["checks"]["req_and_rules_vs_evidence"]["status"] == "failed"
    assert res["checks"]["word_html_json_alignment"]["status"] == "failed"

    # build_project_dossier bloque en mode strict
    with pytest.raises(AuditError):
        build_project_dossier(out, source_path=repo, strict_cross_validation=True)

    # CLI validate-dossier retourne 2
    rc = cli_main(["validate-dossier", str(out), "--source", str(repo)])
    assert rc == 2


def test_cross_validation_normalizes_sha256_prefix_on_plain_directories(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "repo")
    # 1. Même empreinte avec préfixe sha256: dans DAT vs hex brut dans spec-registry/graph -> valide
    out_ok = _make_dossier(tmp_path / "dossier-ok", commit="edaa1c900001", spec_commit="edaa1c900001")
    dat_ok = ArchitectureKnowledgeModel(
        generation_metadata=GenerationMetadata(
            generated_at="2026-12-19T12:00:00+00:00",
            git=GitMetadata(commit_sha="sha256:edaa1c900001", source_kind="directory"),
        ),
        component_id="orders",
        component_name="Orders",
    )
    (out_ok / "dat" / "dat-knowledge.json").write_text(
        json.dumps(dat_ok.model_dump(mode="json"), indent=2), encoding="utf-8"
    )
    res_ok = validate_dossier_consistency(out_ok, source_path=repo)
    assert res_ok["valid"] is True
    assert res_ok["checks"]["word_html_json_alignment"]["status"] == "passed"

    # 2. Deux empreintes sha256: distinctes -> doit ÉCHOUER (pas de faux positif 'sha256:' == 'sha256:')
    out_ko = _make_dossier(tmp_path / "dossier-ko", commit="sha256:aaaaaaa1111", spec_commit="sha256:bbbbbbb2222")
    res_ko = validate_dossier_consistency(out_ko, source_path=repo)
    assert res_ko["valid"] is False
    assert res_ko["checks"]["word_html_json_alignment"]["status"] == "failed"
