"""Modèles canoniques AKM v2 (Graphe de connaissances unifié & Registre typé des spécifications)."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import Field, model_validator

from myarchitec.common.models import Confidence, HumanReview, HumanReviewStatus, StrictModel
from myarchitec.dat.models import FactQualification

GRAPH_SCHEMA_VERSION = "2.1"
SPEC_REGISTRY_SCHEMA_VERSION = "1.0"


class GraphNodeKind(StrEnum):
    APPLICATION = "application"
    COMPONENT = "component"
    REQUIREMENT = "requirement"
    SPEC_ITEM = "spec_item"
    FINDING = "finding"
    ADR = "adr"
    EVIDENCE = "evidence"
    DATA_ENTITY = "data_entity"  # 2.1
    DATA_STORE = "data_store"  # 2.1


class GraphEdgeKind(StrEnum):
    CONTAINS = "contains"
    DEPENDS_ON = "depends_on"
    IMPLEMENTS = "implements"
    EVALUATED_BY = "evaluated_by"
    VIOLATES = "violates"
    IMPACTS = "impacts"
    DECIDED_BY = "decided_by"
    EVIDENCED_BY = "evidenced_by"
    DERIVED_FROM = "derived_from"
    ACCESSES = "accesses"  # 2.1 : spécification -> entité
    STORED_IN = "stored_in"  # 2.1 : entité -> base
    RELATES_TO = "relates_to"  # 2.1 : entité -> entité


class SpecItemType(StrEnum):
    FEATURE = "feature"
    USE_CASE = "use_case"
    BUSINESS_RULE = "business_rule"
    NFR = "nfr"


class SpecExtractionMethod(StrEnum):
    DETERMINISTIC = "deterministic"
    LLM_BOUNDED = "llm_bounded"
    HYBRID = "hybrid"
    HUMAN = "human"


class SpecSourceAnchor(StrictModel):
    """Ancre source vérifiable pour un élément de spécification ou un nœud du graphe."""

    file: str = Field(min_length=1)
    symbol: str | None = None
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    commit: str | None = None

    @model_validator(mode="after")
    def validate_line_range(self) -> SpecSourceAnchor:
        if self.start_line > self.end_line:
            raise ValueError("start_line doit être inférieur ou égal à end_line.")
        return self


class SpecExtractionMeta(StrictModel):
    """Métadonnées sur la méthode d'extraction d'une spécification ou règle métier."""

    method: SpecExtractionMethod = SpecExtractionMethod.DETERMINISTIC
    model: str | None = None
    deterministic_anchors: list[str] = Field(default_factory=list)


class SpecItemRecord(StrictModel):
    """Élément typé de spécification (`FEAT-*`, `UC-*`, `RG-*`, `NFR-*`) avec provenance et revue humaine."""

    schema_version: str = Field(default=SPEC_REGISTRY_SCHEMA_VERSION)
    id: str = Field(min_length=1)
    fingerprint: str = Field(min_length=1)
    type: SpecItemType
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    domain: str | None = None
    values: str | None = None
    qualification: FactQualification = FactQualification.OBSERVED
    confidence: Confidence = Confidence.MEDIUM
    extraction: SpecExtractionMeta = Field(default_factory=SpecExtractionMeta)
    sources: list[SpecSourceAnchor] = Field(default_factory=list)
    limits: list[str] = Field(default_factory=list)
    linked_components: list[str] = Field(default_factory=list)
    linked_features: list[str] = Field(default_factory=list)
    linked_requirements: list[str] = Field(default_factory=list)
    last_verified_commit: str | None = None
    human_review: HumanReview = Field(default_factory=HumanReview)

    @model_validator(mode="after")
    def validate_provenance_or_limits(self) -> SpecItemRecord:
        if self.qualification in (FactQualification.OBSERVED, FactQualification.INFERRED):
            if not self.sources and not self.limits:
                raise ValueError(
                    f"L'élément '{self.id}' ({self.qualification.value}) doit déclarer "
                    "au moins une source vérifiable (sources) ou une limite explicite (limits)."
                )
        return self

    @property
    def is_unvalidated_inferred(self) -> bool:
        return (
            self.qualification == FactQualification.INFERRED
            and self.human_review.status != HumanReviewStatus.VALIDATED
        )


class SpecRegistry(StrictModel):
    """Registre canonique versionné des spécifications et règles métier (`spec-registry.json`)."""

    schema_version: str = Field(default=SPEC_REGISTRY_SCHEMA_VERSION)
    project_name: str = Field(min_length=1)
    project_slug: str = Field(min_length=1)
    commit: str | None = None
    generated_at: str = Field(min_length=1)
    items: list[SpecItemRecord] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_unique_item_ids(self) -> SpecRegistry:
        seen: set[str] = set()
        duplicates: list[str] = []
        for item in self.items:
            if item.id in seen:
                duplicates.append(item.id)
            seen.add(item.id)
        if duplicates:
            raise ValueError(f"Identifiants de spécification dupliqués: {', '.join(duplicates)}")
        return self


class GraphNode(StrictModel):
    """Nœud typé du Graphe de Connaissances Unifié (AKM v2)."""

    id: str = Field(min_length=1)
    kind: GraphNodeKind
    label: str = Field(min_length=1)
    external_id: str | None = None
    fingerprint: str | None = None
    qualification: FactQualification = FactQualification.OBSERVED
    confidence: Confidence | None = None
    status: str | None = None
    human_review: HumanReview | None = None
    sources: list[SpecSourceAnchor] = Field(default_factory=list)
    attributes: dict[str, Any] = Field(default_factory=dict)


class GraphEdge(StrictModel):
    """Relation orientée typée entre deux nœuds du Graphe de Connaissances Unifié."""

    source_id: str = Field(min_length=1)
    target_id: str = Field(min_length=1)
    kind: GraphEdgeKind
    qualification: FactQualification = FactQualification.OBSERVED
    evidence_refs: list[str] = Field(default_factory=list)
    attributes: dict[str, Any] = Field(default_factory=dict)


class GraphSourceArtifact(StrictModel):
    """Empreinte d'un artefact source agrégé dans `myarchitec-graph.json`."""

    kind: Literal[
        "audit_results",
        "dat_knowledge",
        "spec_registry",
        "spec_traceability",
        "evidence_index",
        "daa_knowledge",
    ]
    path: str = Field(min_length=1)
    schema_version: str | None = None
    sha256: str = Field(min_length=1)


class GraphStats(StrictModel):
    """Compteurs agrégés du graphe unifié."""

    nodes_total: int = Field(default=0, ge=0)
    edges_total: int = Field(default=0, ge=0)
    nodes_by_kind: dict[str, int] = Field(default_factory=dict)
    edges_by_kind: dict[str, int] = Field(default_factory=dict)
    nodes_by_qualification: dict[str, int] = Field(default_factory=dict)


class UnifiedArchitectureGraph(StrictModel):
    """Modèle canonique AKM v2 (`myarchitec-graph.json`) unifiant Audit, DAT, Spécifications et Preuves."""

    schema_version: Literal["2.0", "2.1"] = "2.1"
    graph_id: str = Field(min_length=1)
    project_name: str = Field(min_length=1)
    project_slug: str = Field(min_length=1)
    repository: str | None = None
    branch: str | None = None
    commit: str | None = None
    generated_at: str = Field(min_length=1)
    source_artifacts: list[GraphSourceArtifact] = Field(default_factory=list)
    nodes: list[GraphNode] = Field(default_factory=list)
    edges: list[GraphEdge] = Field(default_factory=list)
    stats: GraphStats = Field(default_factory=GraphStats)
    warnings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_graph_integrity(self) -> UnifiedArchitectureGraph:
        node_ids: set[str] = set()
        duplicates: list[str] = []
        for node in self.nodes:
            if node.id in node_ids:
                duplicates.append(node.id)
            node_ids.add(node.id)
        if duplicates:
            raise ValueError(f"Identifiants de nœuds dupliqués dans le graphe: {', '.join(duplicates)}")

        dangling: list[str] = []
        for edge in self.edges:
            if edge.source_id not in node_ids:
                dangling.append(f"source_id='{edge.source_id}'")
            if edge.target_id not in node_ids:
                dangling.append(f"target_id='{edge.target_id}'")
        if dangling:
            raise ValueError(
                "Arête(s) référençant des nœuds inexistants dans le graphe: "
                + ", ".join(sorted(set(dangling)))
            )
        return self
