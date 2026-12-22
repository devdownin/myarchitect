"""Tests de stabilité des empreintes (`fingerprint`), réconciliation d'IDs, provenance et revue humaine specs."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path

import pytest
import yaml

from myarchitec.common.errors import AuditError
from myarchitec.common.graph_models import (
    SpecItemRecord,
    SpecItemType,
    SpecSourceAnchor,
)
from myarchitec.common.labels import compute_maturity
from myarchitec.common.models import (
    AuditMetadata,
    AuditResults,
    ComplianceEntry,
    ComplianceStatus,
    Confidence,
    HumanReview,
    HumanReviewStatus,
    Severity,
)
from myarchitec.dat.models import FactQualification
from myarchitec.report_mcp.review import apply_human_review_sheet, export_human_review_sheet
from myarchitec.report_mcp.review_queue import apply_review_decision, build_review_queue
from myarchitec.report_mcp.spec_registry import (
    build_spec_registry_from_draft,
    compute_spec_fingerprint,
    load_spec_registry,
    reconcile_spec_items,
    save_spec_registry,
)
from myarchitec.report_mcp.spec_renderer import validate_and_render_spec_bundle


def _write_minimal_audit(path: Path) -> Path:
    matrix = [
        ComplianceEntry(
            req_id="STD-001",
            domain="Modularité",
            requirement="Absence de cycles",
            status=ComplianceStatus.COMPLIANT,
            severity=Severity.HIGH,
            confidence=Confidence.HIGH,
            justification="Vérifié.",
        )
    ]
    comp = compute_maturity(matrix, [])
    results = AuditResults(
        audit_id="AUD-SPEC-REV-001",
        metadata=AuditMetadata(
            project="Orders",
            project_slug="orders",
            repository="org/orders",
            commit="abc12345",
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
        findings=[],
    )
    path.write_text(json.dumps(results.model_dump(mode="json"), indent=2), encoding="utf-8")
    return path


def test_fingerprint_is_stable_across_file_move_and_line_shift() -> None:
    fp1 = compute_spec_fingerprint(
        SpecItemType.BUSINESS_RULE,
        "OrderService.shipOrder",
        "Une commande annulée ne peut plus être expédiée.",
    )
    fp2 = compute_spec_fingerprint(
        SpecItemType.BUSINESS_RULE,
        "OrderService.shipOrder",
        "  Une commande annulee ne peut plus etre expediee!  ",
    )
    assert fp1 == fp2
    assert fp1.startswith("sha256:")

    prev = [
        SpecItemRecord(
            id="RG-001",
            fingerprint=fp1,
            type=SpecItemType.BUSINESS_RULE,
            title="Interdiction expédition",
            description="Une commande annulée ne peut plus être expédiée.",
            qualification=FactQualification.INFERRED,
            sources=[SpecSourceAnchor(file="old/OrderService.java", symbol="OrderService.shipOrder", start_line=10, end_line=20)],
            human_review=HumanReview(status=HumanReviewStatus.VALIDATED, reviewer="alice", comment="OK"),
        ),
        SpecItemRecord(
            id="RG-002",
            fingerprint=compute_spec_fingerprint(SpecItemType.BUSINESS_RULE, "OrderService.cancel", "Ancienne règle retirée"),
            type=SpecItemType.BUSINESS_RULE,
            title="Ancienne règle",
            description="Ancienne règle retirée",
            qualification=FactQualification.OBSERVED,
            sources=[SpecSourceAnchor(file="old/OrderService.java", symbol="OrderService.cancel", start_line=30, end_line=35)],
        ),
    ]

    # Déplacement vers un autre dossier + décalage de lignes + nouvelle règle ajoutée + RG-002 retirée
    curr = [
        SpecItemRecord(
            id="RG-099",
            fingerprint=fp2,
            type=SpecItemType.BUSINESS_RULE,
            title="Interdiction expédition",
            description="Une commande annulée ne peut plus être expédiée.",
            qualification=FactQualification.INFERRED,
            sources=[SpecSourceAnchor(file="new/pkg/OrderService.java", symbol="OrderService.shipOrder", start_line=114, end_line=128)],
        ),
        SpecItemRecord(
            id="RG-002",
            fingerprint=compute_spec_fingerprint(SpecItemType.BUSINESS_RULE, "OrderService.refund", "Remboursement max 30 jours"),
            type=SpecItemType.BUSINESS_RULE,
            title="Délai remboursement",
            description="Remboursement max 30 jours",
            qualification=FactQualification.OBSERVED,
            sources=[SpecSourceAnchor(file="new/pkg/OrderService.java", symbol="OrderService.refund", start_line=200, end_line=215)],
        ),
    ]

    reconciled, report = reconcile_spec_items(prev, curr)
    assert [it.id for it in reconciled] == ["RG-001", "RG-003"]  # RG-002 retiré jamais réutilisé !
    assert reconciled[0].human_review.status == HumanReviewStatus.VALIDATED
    assert reconciled[0].human_review.reviewer == "alice"
    assert report["preserved_ids"] == ["RG-001"]
    assert report["new_ids"] == ["RG-003"]
    assert report["retired_ids"] == ["RG-002"]


def test_spec_renderer_badges_inferred_and_generates_registry(tmp_path: Path) -> None:
    src_dir = tmp_path / "repo"
    src_dir.mkdir()
    (src_dir / "README.md").write_text("# Orders\n", encoding="utf-8")
    (src_dir / "OrderService.java").write_text(
        "public class OrderService {\n    public static final int MAX_QTY = 50;\n}\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "specs"
    draft = {
        "project_name": "Orders",
        "commit": "abc12345",
        "functional_domains": [
            {
                "id": "FEAT-001",
                "domain": "orders",
                "name": "Gestion orders",
                "summary": "Commandes",
                "symbol": "OrderService",
                "evidence": "`OrderService.java:1`",
            }
        ],
        "use_cases": [
            {
                "id": "UC-001",
                "title": "POST /orders",
                "info_level": "deduction",
                "symbol": "OrderService.create",
                "evidence": ["`OrderService.java:1-2`"],
                "main_flow": "Crée une commande.",
            }
        ],
        "business_rules": [
            {
                "id": "RG-001",
                "rule": "Quantité max 50",
                "values": "50",
                "info_level": "deduction",
                "symbol": "MAX_QTY",
                "evidence": "`OrderService.java:2`",
            }
        ],
    }

    res = validate_and_render_spec_bundle(
        output_dir=out_dir,
        source_path=src_dir,
        spec_data=draft,
        verify_references=True,
        generate_docx=False,
    )
    assert res["valid"] is True
    assert res["registry_path"] is not None
    assert Path(res["registry_path"]).is_file()

    doc02 = (out_dir / "02-functional-specifications.md").read_text(encoding="utf-8")
    assert "*(non validée)*" in doc02

    reg = load_spec_registry(res["registry_path"])
    assert len(reg.items) == 3
    rg = next(i for i in reg.items if i.id == "RG-001")
    assert rg.qualification == FactQualification.INFERRED
    assert rg.is_unvalidated_inferred is True


def test_human_review_sheet_and_queue_support_spec_items(tmp_path: Path) -> None:
    audit_path = _write_minimal_audit(tmp_path / "audit-results.json")
    specs_dir = tmp_path / "specs"
    specs_dir.mkdir()
    draft = {
        "project_name": "Orders",
        "commit": "abc12345",
        "business_rules": [
            {
                "id": "RG-001",
                "rule": "Commande annulée non expédiable",
                "values": "CANCELLED",
                "info_level": "deduction",
                "symbol": "shipOrder",
                "evidence": "`OrderService.java:10`",
            }
        ],
    }
    reg, _ = build_spec_registry_from_draft(draft)
    reg_path = save_spec_registry(reg, specs_dir / "spec-registry.json")

    # 1. File d'instruction (build_review_queue + apply_review_decision)
    queue = build_review_queue(audit_path)
    spec_q = [it for it in queue["items"] if it["kind"] == "spec_item"]
    assert len(spec_q) == 1
    assert spec_q[0]["id"] == "RG-001"
    assert spec_q[0]["done"] is False

    # Rejet sans justification -> erreur
    with pytest.raises(AuditError):
        apply_review_decision(audit_path, {"kind": "spec_item", "id": "RG-001", "decision": "dismiss"})

    # Confirmation -> VALIDATED dans spec-registry.json
    updated_queue = apply_review_decision(
        audit_path,
        {"kind": "spec_item", "id": "RG-001", "decision": "confirm", "reviewer": "bob", "justification": "Confirmé métier"},
    )
    spec_q_after = [it for it in updated_queue["items"] if it["kind"] == "spec_item"]
    assert spec_q_after[0]["done"] is True
    assert spec_q_after[0]["review"]["status"] == "validated"

    # 2. Fiche YAML (export_human_review_sheet + apply_human_review_sheet)
    exp = export_human_review_sheet(audit_path)
    assert exp["spec_items_count"] == 1
    sheet_path = Path(exp["review_sheet_path"])
    sheet = yaml.safe_load(sheet_path.read_text(encoding="utf-8"))
    assert sheet["spec_items"][0]["spec_id"] == "RG-001"
    sheet["spec_items"][0]["status"] = "contested"
    sheet["spec_items"][0]["comment"] = "Règle obsolète depuis v2"
    sheet_path.write_text(yaml.safe_dump(sheet, sort_keys=False, allow_unicode=True), encoding="utf-8")

    applied = apply_human_review_sheet(audit_path, sheet_path)
    assert applied["applied_spec_items"] == ["RG-001"]
    reloaded = load_spec_registry(reg_path)
    assert reloaded.items[0].human_review.status == HumanReviewStatus.CONTESTED
