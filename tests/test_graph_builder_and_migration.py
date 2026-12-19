"""Tests du constructeur de graphe AKM v2 (`graph_builder`), migration non destructive, dossier et CLI `graph`."""

from __future__ import annotations

from datetime import date
import hashlib
import json
from pathlib import Path

import jsonschema

from myarchitec.cli import main as cli_main
from myarchitec.common.export_schemas import default_schemas_dir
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
    ContainerBlock,
    FactQualification,
    GenerationMetadata,
    GitMetadata,
)
from myarchitec.report_mcp.dossier import build_project_dossier
from myarchitec.report_mcp.graph_builder import build_unified_graph, migrate_dossier_to_graph
from myarchitec.report_mcp.spec_registry import build_spec_registry_from_draft, save_spec_registry


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _seed_full_dossier(root: Path, *, with_spec_registry: bool = True) -> dict[str, Path]:
    root.mkdir(parents=True, exist_ok=True)
    ev_dir = root / "evidence"
    ev_dir.mkdir(exist_ok=True)
    specs_dir = root / "specs"
    specs_dir.mkdir(exist_ok=True)
    dat_dir = root / "dat"
    dat_dir.mkdir(exist_ok=True)

    # 1. Evidence index
    ev = EvidenceRecord(
        evidence_id="EV-001",
        audit_id="AUD-GRAPH-001",
        type=EvidenceType.SOURCE_REFERENCE,
        path="src/OrderService.java",
        start_line=10,
        end_line=20,
        symbol="shipOrder",
        excerpt="if (cancelled) throw new IllegalStateException();",
    )
    ev_file = ev_dir / "evidence-index.json"
    ev_file.write_text(json.dumps([ev.model_dump(mode="json")], indent=2), encoding="utf-8")

    # 2. Audit results
    finding = Finding(
        finding_id="F-001",
        title="Timeout absent",
        domain="Résilience",
        severity=Severity.HIGH,
        confidence=Confidence.HIGH,
        status=FindingStatus.NON_COMPLIANT,
        related_requirements=["STD-016"],
        impacted_features=["FEAT-001"],
        info_level=InfoLevel.FACT,
        observation="Pas de timeout configuré.",
        proofs=[
            FindingProof(
                path="src/OrderService.java",
                start_line=10,
                end_line=15,
                excerpt="new RestTemplate()",
                evidence_id="EV-001",
            )
        ],
        affected_components=["order-service"],
        impact="Blocage threads.",
        recommendation="Ajouter timeouts.",
        priority=Priority.P1,
        acceptance_criteria="Timeout vérifié.",
    )
    matrix = [
        ComplianceEntry(
            req_id="STD-016",
            domain="Résilience",
            requirement="Timeouts explicites",
            status=ComplianceStatus.NON_COMPLIANT,
            severity=Severity.HIGH,
            confidence=Confidence.HIGH,
            justification="Timeout absent.",
            evidence_refs=["EV-001"],
            finding_ids=["F-001"],
        )
    ]
    comp = compute_maturity(matrix, [finding])
    audit = AuditResults(
        audit_id="AUD-GRAPH-001",
        metadata=AuditMetadata(
            project="Order Service",
            project_slug="order-service",
            repository="org/order-service",
            branch="main",
            commit="deadbeef1234",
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
        findings=[finding],
    )
    audit_file = root / "audit-results.json"
    audit_file.write_text(json.dumps(audit.model_dump(mode="json"), indent=2), encoding="utf-8")

    # 3. DAT knowledge
    dat = ArchitectureKnowledgeModel(
        generation_metadata=GenerationMetadata(
            generated_at="2026-12-19T12:00:00+00:00",
            git=GitMetadata(repository_url="org/order-service", branch="main", commit_sha="deadbeef1234", source_kind="git"),
        ),
        component_id="order-service",
        component_name="Order Service",
        containers=[
            ContainerBlock(
                name="order-api",
                kind="service",
                technology="Spring Boot",
                dependencies=["orders-db"],
                qualification=FactQualification.OBSERVED,
            )
        ],
        adrs_validated=[
            AdrEntry(
                adr_id="ADR-001",
                title="Utilisation de Kafka",
                status="VALIDATED",
                decision="Kafka pour événements commandes",
                qualification=FactQualification.DECLARED,
            )
        ],
    )
    dat_file = dat_dir / "dat-knowledge.json"
    dat_file.write_text(json.dumps(dat.model_dump(mode="json"), indent=2), encoding="utf-8")

    # 4. Specs
    draft = {
        "project_name": "Order Service",
        "commit": "deadbeef1234",
        "applications": [{"id": "APP-01", "name": "order-service"}],
        "functional_domains": [
            {
                "id": "FEAT-001",
                "domain": "orders",
                "name": "Gestion commandes",
                "summary": "Cycle de vie commande",
                "symbol": "OrderController",
                "evidence": "`src/OrderService.java:10`",
            }
        ],
        "business_rules": [
            {
                "id": "RG-001",
                "rule": "Commande annulée non expédiable",
                "values": "CANCELLED",
                "info_level": "deduction",
                "symbol": "shipOrder",
                "evidence": "`src/OrderService.java:10-20`",
                "linked_features": ["FEAT-001"],
                "linked_requirements": ["STD-016"],
            }
        ],
    }
    paths = {"audit": audit_file, "dat": dat_file, "evidence": ev_file}
    if with_spec_registry:
        reg, _ = build_spec_registry_from_draft(draft, project_slug="order-service")
        paths["spec_registry"] = save_spec_registry(reg, specs_dir / "spec-registry.json")
    else:
        work_dir = specs_dir / "work"
        work_dir.mkdir(exist_ok=True)
        draft_file = work_dir / "spec-data.draft.json"
        draft_file.write_text(json.dumps(draft, indent=2), encoding="utf-8")
        trace_file = specs_dir / "spec-traceability.json"
        trace_file.write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "generated_at": "2026-12-19",
                    "valid": True,
                    "spec_ids": {"FEAT": ["FEAT-001"], "RG": ["RG-001"]},
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        paths["spec_trace"] = trace_file
        paths["spec_draft"] = draft_file
    return paths


def test_build_unified_graph_combines_all_sources_and_matches_schema(tmp_path: Path) -> None:
    _seed_full_dossier(tmp_path, with_spec_registry=True)
    res = build_unified_graph(tmp_path)
    graph_path = Path(res["graph_path"])
    assert graph_path.is_file()

    raw = json.loads(graph_path.read_text(encoding="utf-8"))
    schema = json.loads((default_schemas_dir() / "myarchitec-graph.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(instance=raw, schema=schema)

    kinds = res["stats"]["nodes_by_kind"]
    assert kinds["application"] == 1
    assert kinds["component"] >= 2
    assert kinds["requirement"] == 1
    assert kinds["finding"] == 1
    assert kinds["adr"] == 1
    assert kinds["evidence"] == 1
    assert kinds["spec_item"] == 2
    assert res["stats"]["edges_total"] >= 8


def test_migrate_legacy_dossier_is_strictly_non_destructive(tmp_path: Path) -> None:
    paths = _seed_full_dossier(tmp_path, with_spec_registry=False)
    hashes_before = {k: _sha256(p) for k, p in paths.items()}

    res = migrate_dossier_to_graph(tmp_path)
    assert res["migrated"] is True
    assert Path(res["graph_path"]).is_file()
    assert any("spec-registry.json absent" in w for w in res["warnings"])

    hashes_after = {k: _sha256(p) for k, p in paths.items()}
    assert hashes_before == hashes_after


def test_dossier_and_cli_graph_commands(tmp_path: Path, capsys) -> None:
    _seed_full_dossier(tmp_path, with_spec_registry=True)

    dos_res = build_project_dossier(tmp_path)
    assert dos_res["graph_path"] is not None
    assert Path(dos_res["graph_path"]).is_file()
    index_txt = Path(dos_res["index_path"]).read_text(encoding="utf-8")
    assert "myarchitec-graph.json" in index_txt

    # CLI graph build & migrate
    custom_out = tmp_path / "custom-graph.json"
    rc_build = cli_main(["graph", "build", str(tmp_path), "--out", str(custom_out), "--json"])
    assert rc_build == 0
    out_build = json.loads(capsys.readouterr().out)
    assert Path(out_build["graph_path"]) == custom_out.resolve()

    rc_mig = cli_main(["graph", "migrate", str(tmp_path), "--json"])
    assert rc_mig == 0
    out_mig = json.loads(capsys.readouterr().out)
    assert out_mig["migrated"] is True
