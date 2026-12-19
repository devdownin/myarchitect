"""Tests des modèles canoniques AKM v2 (UnifiedArchitectureGraph & SpecRegistry) et de leurs JSON Schemas."""

from __future__ import annotations

import json

import jsonschema
import pytest
from pydantic import ValidationError

from myarchitec.common.export_schemas import default_schemas_dir, export_all
from myarchitec.common.graph_models import (
    GraphEdge,
    GraphEdgeKind,
    GraphNode,
    GraphNodeKind,
    GraphSourceArtifact,
    GraphStats,
    SpecExtractionMeta,
    SpecExtractionMethod,
    SpecItemRecord,
    SpecItemType,
    SpecRegistry,
    SpecSourceAnchor,
    UnifiedArchitectureGraph,
)
from myarchitec.common.models import Confidence, HumanReview, HumanReviewStatus
from myarchitec.dat.models import FactQualification


def _load_schema(filename: str) -> dict:
    return json.loads((default_schemas_dir() / filename).read_text(encoding="utf-8"))


def test_all_schemas_including_akm_v2_are_synchronized() -> None:
    assert export_all(check=True) == []
    assert (default_schemas_dir() / "myarchitec-graph.schema.json").is_file()
    assert (default_schemas_dir() / "spec-registry.schema.json").is_file()


def test_spec_registry_validates_against_json_schema() -> None:
    item = SpecItemRecord(
        id="RG-001",
        fingerprint="sha256:" + "a" * 64,
        type=SpecItemType.BUSINESS_RULE,
        title="Interdiction d'expédition d'une commande annulée",
        description="Une commande CANCELLED ne peut plus être expédiée.",
        qualification=FactQualification.INFERRED,
        confidence=Confidence.HIGH,
        extraction=SpecExtractionMeta(
            method=SpecExtractionMethod.LLM_BOUNDED,
            model="test-model",
            deterministic_anchors=["OrderService.shipOrder"],
        ),
        sources=[
            SpecSourceAnchor(
                file="src/main/java/OrderService.java",
                symbol="OrderService.shipOrder",
                start_line=114,
                end_line=128,
                commit="abc123def",
            )
        ],
        limits=["Appel dynamique non résolu vers OrderPolicy.check"],
        linked_components=["order-service"],
        linked_features=["FEAT-001"],
        linked_requirements=["STD-012"],
        last_verified_commit="abc123def",
    )
    assert item.is_unvalidated_inferred is True

    reg = SpecRegistry(
        project_name="Order Service",
        project_slug="order-service",
        commit="abc123def",
        generated_at="2026-12-19",
        items=[item],
    )
    jsonschema.validate(
        instance=reg.model_dump(mode="json"),
        schema=_load_schema("spec-registry.schema.json"),
    )

    validated_item = item.model_copy(
        update={"human_review": HumanReview(status=HumanReviewStatus.VALIDATED, reviewer="alice")}
    )
    assert validated_item.is_unvalidated_inferred is False


def test_spec_item_rejects_missing_provenance_and_limits() -> None:
    with pytest.raises(ValidationError):
        SpecItemRecord(
            id="RG-002",
            fingerprint="sha256:" + "b" * 64,
            type=SpecItemType.BUSINESS_RULE,
            title="Règle sans preuve ni limite",
            description="Doit échouer la validation.",
            qualification=FactQualification.INFERRED,
            sources=[],
            limits=[],
        )

    # UNKNOWN sans source ni limite reste autorisé
    unknown_item = SpecItemRecord(
        id="RG-003",
        fingerprint="sha256:" + "c" * 64,
        type=SpecItemType.BUSINESS_RULE,
        title="Règle à clarifier",
        description="Origine inconnue.",
        qualification=FactQualification.UNKNOWN,
        sources=[],
        limits=[],
    )
    assert unknown_item.qualification == FactQualification.UNKNOWN

    # start_line > end_line interdit
    with pytest.raises(ValidationError):
        SpecSourceAnchor(file="OrderService.java", start_line=20, end_line=10)


def test_unified_graph_validates_schema_and_rejects_dangling_or_duplicate_nodes() -> None:
    graph = UnifiedArchitectureGraph(
        graph_id="GRAPH-order-service",
        project_name="Order Service",
        project_slug="order-service",
        commit="abc123def",
        generated_at="2026-12-19T15:00:00+00:00",
        source_artifacts=[
            GraphSourceArtifact(
                kind="audit_results",
                path="audit-results.json",
                schema_version="1.2",
                sha256="0" * 64,
            )
        ],
        nodes=[
            GraphNode(
                id="app:order-service",
                kind=GraphNodeKind.APPLICATION,
                label="Order Service",
                external_id="order-service",
            ),
            GraphNode(
                id="comp:order-service",
                kind=GraphNodeKind.COMPONENT,
                label="order-service",
                external_id="order-service",
            ),
        ],
        edges=[
            GraphEdge(
                source_id="app:order-service",
                target_id="comp:order-service",
                kind=GraphEdgeKind.CONTAINS,
            )
        ],
        stats=GraphStats(
            nodes_total=2,
            edges_total=1,
            nodes_by_kind={"application": 1, "component": 1},
            edges_by_kind={"contains": 1},
            nodes_by_qualification={"OBSERVED": 2},
        ),
    )
    jsonschema.validate(
        instance=graph.model_dump(mode="json"),
        schema=_load_schema("myarchitec-graph.schema.json"),
    )

    # Arête pendante interdite
    with pytest.raises(ValidationError):
        UnifiedArchitectureGraph(
            graph_id="GRAPH-bad",
            project_name="Bad",
            project_slug="bad",
            generated_at="2026-12-19T15:00:00+00:00",
            nodes=[
                GraphNode(id="app:bad", kind=GraphNodeKind.APPLICATION, label="Bad"),
            ],
            edges=[
                GraphEdge(
                    source_id="app:bad",
                    target_id="comp:missing",
                    kind=GraphEdgeKind.CONTAINS,
                )
            ],
        )

    # Nœuds dupliqués interdits
    with pytest.raises(ValidationError):
        UnifiedArchitectureGraph(
            graph_id="GRAPH-dup",
            project_name="Dup",
            project_slug="dup",
            generated_at="2026-12-19T15:00:00+00:00",
            nodes=[
                GraphNode(id="app:dup", kind=GraphNodeKind.APPLICATION, label="Dup 1"),
                GraphNode(id="app:dup", kind=GraphNodeKind.APPLICATION, label="Dup 2"),
            ],
        )
