"""Modèles de connaissance d'architecture (AKM) pour le moteur Argos Architect Auto-DAT."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

DAT_SCHEMA_VERSION = "1.4.0"
DAT_TEMPLATE_VERSION = "1.4.0"
DAT_GENERATOR_NAME = "Argos Architect Auto-DAT Engine"


class FactQualification(StrEnum):
    """Qualification épistémique obligatoire d'une information du DAT."""

    DECLARED = "DECLARED"
    OBSERVED = "OBSERVED"
    INFERRED = "INFERRED"
    UNKNOWN = "UNKNOWN"
    STALE = "STALE"
    CONFLICT = "CONFLICT"


class ConfidenceLevel(StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    NONE = "NONE"


class CompletenessStatus(StrEnum):
    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    NEEDS_REVIEW = "NEEDS_REVIEW"


class MappingStatus(StrEnum):
    PROPOSED = "PROPOSED"
    VALIDATED = "VALIDATED"
    REJECTED = "REJECTED"


class DatBaseModel(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Provenance(DatBaseModel):
    source: str = Field(min_length=1)
    source_type: Literal[
        "git",
        "iac",
        "catalog",
        "octopus",
        "deployment",
        "supervision",
        "static_analysis",
        "human",
        "ai",
        "unknown",
    ] = "git"
    observed_at: str | None = None
    evidence_refs: list[str] = Field(default_factory=list)
    freshness_days: int | None = None


class QualifiedFact(DatBaseModel):
    fact_id: str = Field(min_length=1)
    domain: str = Field(min_length=1)
    label: str = Field(min_length=1)
    value: Any = None
    qualification: FactQualification = FactQualification.UNKNOWN
    confidence: ConfidenceLevel = ConfidenceLevel.NONE
    provenance: Provenance
    notes: str | None = None


class GeneratorMetadata(DatBaseModel):
    name: str = DAT_GENERATOR_NAME
    version: str = DAT_TEMPLATE_VERSION


class GitMetadata(DatBaseModel):
    repository_url: str | None = None
    branch: str | None = None
    commit_sha: str | None = None
    commit_date: str | None = None
    source_kind: Literal["git", "directory"] = "directory"


class DeploymentConnectorMetadata(DatBaseModel):
    provider: str = "octopus"
    enabled: bool = False
    available: bool = False
    instance_url: str | None = None
    space_id: str | None = None
    project_id: str | None = None
    mapping_status: str = "MISSING"
    last_sync_at: str | None = None


class GenerationMetadata(DatBaseModel):
    generator: GeneratorMetadata = Field(default_factory=GeneratorMetadata)
    generated_at: str
    template_version: str = DAT_TEMPLATE_VERSION
    strict_mode: bool = False
    git: GitMetadata = Field(default_factory=GitMetadata)
    deployment: DeploymentConnectorMetadata = Field(default_factory=DeploymentConnectorMetadata)


class SourceSyncRecord(DatBaseModel):
    source_name: str
    provider: str
    configured: bool = False
    available: bool = False
    queried: bool = False
    last_sync_at: str | None = None
    freshness_days: int | None = None
    freshness_status: FactQualification = FactQualification.UNKNOWN
    error: str | None = None


class MappingHistoryEntry(DatBaseModel):
    timestamp: str
    action: Literal["proposed", "validated", "rejected", "updated"]
    actor: str
    previous_status: MappingStatus | None = None
    new_status: MappingStatus
    notes: str | None = None


class DeploymentMapping(DatBaseModel):
    component_id: str = Field(min_length=1)
    provider: str = "octopus"
    instance_url: str | None = None
    space_id: str | None = None
    project_id: str | None = None
    pipeline_ids: list[str] = Field(default_factory=list)
    status: MappingStatus = MappingStatus.PROPOSED
    validated_by: str | None = None
    validated_at: str | None = None
    notes: str | None = None
    history: list[MappingHistoryEntry] = Field(default_factory=list)


class DeploymentArtifact(DatBaseModel):
    package_id: str
    version: str | None = None
    feed: str | None = None


class DeploymentRelease(DatBaseModel):
    release_id: str
    version: str
    channel: str | None = None
    created_at: str | None = None
    commit_sha: str | None = None
    packages: list[DeploymentArtifact] = Field(default_factory=list)


class DeploymentExecution(DatBaseModel):
    deployment_id: str
    release_id: str
    release_version: str
    environment: str
    channel: str | None = None
    state: Literal["queued", "executing", "succeeded", "failed", "canceled", "timed_out", "unknown"] = "unknown"
    started_at: str | None = None
    completed_at: str | None = None
    is_rollback: bool = False
    commit_sha: str | None = None
    targets: list[str] = Field(default_factory=list)
    target_roles: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)


class EnvironmentActiveState(DatBaseModel):
    environment: str
    active_version: str | None = None
    active_release_id: str | None = None
    active_deployment_id: str | None = None
    active_commit_sha: str | None = None
    deployed_at: str | None = None
    last_attempt_state: str | None = None
    last_attempt_version: str | None = None
    rollback_detected: bool = False
    qualification: FactQualification = FactQualification.UNKNOWN


class DeploymentSuccessMetrics(DatBaseModel):
    period_days: int = 30
    scope: str = "all_environments"
    total_deployments: int = 0
    succeeded_deployments: int = 0
    failed_deployments: int = 0
    rollback_count: int = 0
    success_rate_pct: float | None = None
    calculation_method: str = (
        "Nombre de déploiements terminés avec état `succeeded` divisé par le nombre total "
        "de déploiements terminés (`succeeded` + `failed` + `timed_out`) sur la période."
    )


class DeploymentVariableRef(DatBaseModel):
    """Référence de variable sans JAMAIS stocker sa valeur."""

    name: str
    is_sensitive: bool = False
    scopes: list[str] = Field(default_factory=list)
    usage: str | None = None


class DeploymentSnapshot(DatBaseModel):
    provider: str = "octopus"
    instance_url: str | None = None
    space_id: str | None = None
    project_id: str | None = None
    synced_at: str | None = None
    releases: list[DeploymentRelease] = Field(default_factory=list)
    executions: list[DeploymentExecution] = Field(default_factory=list)
    environments: list[EnvironmentActiveState] = Field(default_factory=list)
    variable_refs: list[DeploymentVariableRef] = Field(default_factory=list)
    success_metrics: DeploymentSuccessMetrics = Field(default_factory=DeploymentSuccessMetrics)


class C4Element(DatBaseModel):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    kind: Literal["person", "system", "external_system", "container", "database", "broker", "component"]
    technology: str | None = None
    description: str | None = None
    boundary: str | None = None
    status: Literal["DECLARED", "OBSERVED", "INFERRED", "TO_CONFIRM"] = "INFERRED"
    evidence_refs: list[str] = Field(default_factory=list)


class C4Relation(DatBaseModel):
    source_id: str = Field(min_length=1)
    target_id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    protocol: str | None = None
    status: Literal["DECLARED", "OBSERVED", "INFERRED", "TO_CONFIRM"] = "INFERRED"
    evidence_refs: list[str] = Field(default_factory=list)


class C4DiagramSpec(DatBaseModel):
    level: Literal["context", "container", "component", "deployment"]
    title: str
    elements: list[C4Element] = Field(default_factory=list)
    relations: list[C4Relation] = Field(default_factory=list)
    mermaid_code: str = ""
    syntax_valid: bool = True
    syntax_errors: list[str] = Field(default_factory=list)
    omitted_reason: str | None = None
    notes: list[str] = Field(default_factory=list)  # ce que le schéma ne montre pas ou montre sous réserve
    source: str | None = None  # `fichier:ligne` d'un schéma écrit par l'équipe


class RuntimeLink(DatBaseModel):
    target: str
    reason: str
    qualification: FactQualification = FactQualification.INFERRED


class RuntimeWorkload(DatBaseModel):
    """Charge déployée, telle que le dépôt la déclare. Ne porte aucune valeur de variable ou de secret."""

    name: str
    kind: str
    platform: Literal["kubernetes", "helm", "compose", "aspire", "aspire-local"]
    environment: str | None = None
    namespace: str | None = None
    role: Literal["application", "database", "broker", "platform"] = "application"
    images: list[str] = Field(default_factory=list)
    replicas: int | None = None
    autoscaling: str | None = None
    schedule: str | None = None
    ports: list[str] = Field(default_factory=list)
    probes: list[str] = Field(default_factory=list)
    resources: str | None = None
    secrets: list[str] = Field(default_factory=list)
    configs: list[str] = Field(default_factory=list)
    service_account: str | None = None
    volumes: list[str] = Field(default_factory=list)
    depends_on: list[RuntimeLink] = Field(default_factory=list)
    qualification: FactQualification = FactQualification.DECLARED
    evidence: str


class RuntimeExposure(DatBaseModel):
    name: str
    kind: str
    platform: Literal["kubernetes", "helm", "compose", "aspire", "aspire-local"]
    environment: str | None = None
    namespace: str | None = None
    hosts: list[str] = Field(default_factory=list)
    ports: list[str] = Field(default_factory=list)
    tls: bool = False
    external: bool = False
    targets: list[str] = Field(default_factory=list)
    evidence: str


class RuntimeFinding(DatBaseModel):
    finding_id: str
    severity: Literal["high", "medium", "low"]
    title: str
    detail: str
    advice: str
    evidence: list[str] = Field(default_factory=list)


class RuntimeTopology(DatBaseModel):
    workloads: list[RuntimeWorkload] = Field(default_factory=list)
    exposures: list[RuntimeExposure] = Field(default_factory=list)
    findings: list[RuntimeFinding] = Field(default_factory=list)
    network_policies: list[str] = Field(default_factory=list)
    unrendered_charts: list[str] = Field(default_factory=list)
    limits: list[str] = Field(default_factory=list)


class OpenQuestion(DatBaseModel):
    """Ce que le dépôt n'établit pas, adressé à la personne qui peut répondre."""

    question_id: str
    topic: str = ""
    question: str
    recipient: str
    why: str
    suggestion: str = ""  # réponse proposée par un LLM : elle ne ferme jamais la question
    to_confirm: str = ""
    suggestion_proof: str = ""


class SuggestedAnswer(DatBaseModel):
    """Ce que le code laisse penser d'une question, à valider par son destinataire."""

    topic: str
    answer: str
    to_confirm: str
    trust: str
    evidence_refs: list[str] = Field(default_factory=list)


class DeploymentReading(DatBaseModel):
    """Ce qu'un LLM a lu dans des gabarits que l'outil ne rend pas (Helm)."""

    title: str
    text: str
    workloads: list[str] = Field(default_factory=list)
    gap: str = ""
    trust: str = ""
    evidence_refs: list[str] = Field(default_factory=list)


class ContradictionRecord(DatBaseModel):
    """Phrase d'un dossier que le code dément, relevée par la contre-lecture."""

    title: str
    claim: str
    code_says: str
    correction: str
    trust: str = ""
    evidence_refs: list[str] = Field(default_factory=list)


class SupportedComponent(DatBaseModel):
    """Composant principal et version lue dans le dépôt. Les dates sont calculées au rendu, depuis le catalogue embarqué."""

    product: str
    generic_java: bool = False
    version: str
    cycle: str | None = None
    evidence: str
    note: str = ""
    count: int = 1


class AnsweredQuestion(DatBaseModel):
    """Réponse signée d'une personne (`myarchitec.answers.yml`), déclarée et non lue dans le code."""

    topic: str
    question: str
    recipient: str
    answer: str
    author: str
    date: str
    source: str
    evidence: str = ""
    stale: bool = False


class ContainerBlock(DatBaseModel):
    name: str
    kind: str
    technology: str | None = None
    responsibility: str | None = None
    reading: str = ""  # niveau de certitude et preuves, quand un LLM a lu ce rôle dans le code
    interfaces: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    qualification: FactQualification = FactQualification.INFERRED
    evidence_refs: list[str] = Field(default_factory=list)


class FlowScenario(DatBaseModel):
    name: str
    kind: Literal["nominal", "error", "async"] = "nominal"
    description: str
    participants: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    errors: str = ""
    trust: str = ""
    qualification: FactQualification = FactQualification.INFERRED
    evidence_refs: list[str] = Field(default_factory=list)


class ExternalSystem(DatBaseModel):
    """Système que l'équipe ne maîtrise pas, lu dans le code par un LLM."""

    name: str
    role: str
    callers: list[str] = Field(default_factory=list)
    exchanged: str = ""
    outage: str = ""
    trust: str = ""
    evidence_refs: list[str] = Field(default_factory=list)


class ChapterReading(DatBaseModel):
    """Lecture du code par un LLM, écrite dans son chapitre."""

    kind: str
    title: str
    text: str
    covers: list[str] = Field(default_factory=list)
    before: str = ""
    after: str = ""
    limits: str = ""
    trust: str = ""
    evidence_refs: list[str] = Field(default_factory=list)


class ReadingState(DatBaseModel):
    """Ce que la lecture du code a apporté au dossier, et ce qui lui manque encore."""

    state: Literal["none", "partial", "complete"] = "none"
    chapters_without_reading: list[int] = Field(default_factory=list)
    blocks_without_role: list[str] = Field(default_factory=list)
    readers: str = ""  # modèles qui ont lu, et ce qu'une personne a validé


class SecurityAxisItem(DatBaseModel):
    axis: str
    summary: str
    qualification: FactQualification = FactQualification.UNKNOWN
    confidence: ConfidenceLevel = ConfidenceLevel.NONE
    evidence_refs: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)


class SecurityPosture(DatBaseModel):
    axes: list[SecurityAxisItem] = Field(default_factory=list)
    sensitive_variables_detected: int = 0
    secrets_redaction_verified: bool = True


class QualityDexItem(DatBaseModel):
    metric: str
    category: Literal["objective", "configuration", "observation"]
    value: str
    qualification: FactQualification = FactQualification.UNKNOWN
    evidence_refs: list[str] = Field(default_factory=list)
    notes: str | None = None


class QualityDexPosture(DatBaseModel):
    declared_objectives: list[QualityDexItem] = Field(default_factory=list)
    declared_configurations: list[QualityDexItem] = Field(default_factory=list)
    observed_metrics: list[QualityDexItem] = Field(default_factory=list)
    missing_items: list[str] = Field(default_factory=list)


class AdrEntry(DatBaseModel):
    adr_id: str
    title: str
    status: Literal["VALIDATED", "PROPOSED_TO_CONFIRM"]
    decision: str
    rationale: str | None = None
    qualification: FactQualification = FactQualification.DECLARED
    source_ref: str | None = None
    context: str = ""
    consequences: str = ""
    considered_options: list[str] = Field(default_factory=list)
    trust: str = ""  # renseigné quand la proposition vient d'une lecture du code par un LLM
    since: str = ""  # premier commit connu des lignes qui portent la décision
    linked_components: list[str] = Field(default_factory=list)
    linked_findings: list[str] = Field(default_factory=list)
    linked_requirements: list[str] = Field(default_factory=list)


class DivergenceRecord(DatBaseModel):
    divergence_id: str
    severity: Literal["critical", "high", "medium", "low"] = "medium"
    category: Literal[
        "git_vs_deployment",
        "stale_source",
        "unvalidated_mapping",
        "ambiguous_mapping",
        "missing_info",
        "security_gap",
        "dex_gap",
        "inferred_unconfirmed",
    ]
    title: str
    description: str
    declared_value: str | None = None
    observed_value: str | None = None
    evidence_refs: list[str] = Field(default_factory=list)
    recommendation: str
    requires_human_validation: bool = False


class RiskItemDat(DatBaseModel):
    risk_id: str
    title: str
    criticality: Literal["critical", "high", "medium", "low"]
    impact: str
    probability: Literal["high", "medium", "low"]
    recommendation: str
    qualification: FactQualification = FactQualification.INFERRED
    evidence_refs: list[str] = Field(default_factory=list)
    source: Literal["dat", "audit"] = "dat"  # « audit » : même identifiant, même criticité que dans le rapport d'audit


class GlossaryEntry(DatBaseModel):
    term: str
    definition: str


class CompletenessAssessment(DatBaseModel):
    status: CompletenessStatus
    covered_sections: int
    total_sections: int
    uncovered_sections: list[str] = Field(default_factory=list)
    qualified_facts_by_status: dict[str, int] = Field(default_factory=dict)
    missing_items: list[str] = Field(default_factory=list)
    conflicts_count: int = 0
    stale_sources_count: int = 0
    human_validations_required: list[str] = Field(default_factory=list)
    calculation_method: str = (
        "COMPLETE si 0 conflit, 0 source périmée/indisponible requise, mapping validé (si activé) et <=2 lacunes majeures ; "
        "NEEDS_REVIEW si >=1 conflit, mapping non validé/ambigu, ou source périmée ; "
        "PARTIAL sinon (aucun pourcentage arbitraire)."
    )
    static_and_ai_limits: list[str] = Field(default_factory=list)


class KafkaClientRow(DatBaseModel):
    """Un client Kafka : ses réglages écrits, et les valeurs par défaut qui s'appliquent au reste."""

    service: str
    client: str
    written: str
    defaults: str
    evidence: str


class KafkaClientFinding(DatBaseModel):
    severity: str
    service: str
    client: str
    observation: str
    risk: str
    recommendation: str


class KafkaClientsPosture(DatBaseModel):
    summary: str = ""
    clients: list[KafkaClientRow] = Field(default_factory=list)
    findings: list[KafkaClientFinding] = Field(default_factory=list)


class ArchitectureKnowledgeModel(DatBaseModel):
    """Modèle de connaissance centralisé dont le DAT est une vue documentaire."""

    schema_version: str = DAT_SCHEMA_VERSION
    template_version: str = DAT_TEMPLATE_VERSION
    snapshot_hash: str = ""
    generation_metadata: GenerationMetadata
    component_id: str
    component_name: str
    system: str | None = None
    owner: str | None = None
    identity_qualification: FactQualification = FactQualification.INFERRED
    business_criticality: QualifiedFact | None = None
    sources: list[SourceSyncRecord] = Field(default_factory=list)
    mapping: DeploymentMapping | None = None
    mapping_issues: list[str] = Field(default_factory=list)
    deployment: DeploymentSnapshot | None = None
    runtime: RuntimeTopology | None = None
    open_questions: list[OpenQuestion] = Field(default_factory=list)
    answered_questions: list[AnsweredQuestion] = Field(default_factory=list)
    suggested_answers: list[SuggestedAnswer] = Field(default_factory=list)
    deployment_readings: list[DeploymentReading] = Field(default_factory=list)
    contradictions: list[ContradictionRecord] = Field(default_factory=list)
    chapter_readings: list[ChapterReading] = Field(default_factory=list)
    reading: ReadingState | None = None
    facts: list[QualifiedFact] = Field(default_factory=list)
    constraints: list[QualifiedFact] = Field(default_factory=list)
    support: list[SupportedComponent] = Field(default_factory=list)
    architecture_strategy: list[QualifiedFact] = Field(default_factory=list)
    containers: list[ContainerBlock] = Field(default_factory=list)
    dynamics: list[FlowScenario] = Field(default_factory=list)
    external_systems: list[ExternalSystem] = Field(default_factory=list)
    c4_diagrams: list[C4DiagramSpec] = Field(default_factory=list)
    documented_diagrams: list[C4DiagramSpec] = Field(default_factory=list)
    security: SecurityPosture = Field(default_factory=SecurityPosture)
    kafka_clients: KafkaClientsPosture | None = None
    quality_dex: QualityDexPosture = Field(default_factory=QualityDexPosture)
    adrs_validated: list[AdrEntry] = Field(default_factory=list)
    adrs_proposed: list[AdrEntry] = Field(default_factory=list)
    divergences: list[DivergenceRecord] = Field(default_factory=list)
    risks: list[RiskItemDat] = Field(default_factory=list)
    glossary: list[GlossaryEntry] = Field(default_factory=list)
    completeness: CompletenessAssessment | None = None
    generation_warnings: list[str] = Field(default_factory=list)
