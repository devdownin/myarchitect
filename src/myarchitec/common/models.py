"""Modèles de données Pydantic v2 unifiés pour l'audit d'architecture (v1.2)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from enum import StrEnum
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]*$")


class SourceKind(StrEnum):
    GIT_LOCAL = "git_local"
    GIT_REMOTE = "git_remote"
    LOCAL_DIR = "local_dir"


class ComplianceStatus(StrEnum):
    COMPLIANT = "compliant"
    PARTIALLY_COMPLIANT = "partially_compliant"
    NON_COMPLIANT = "non_compliant"
    NOT_VERIFIABLE = "not_verifiable"
    NOT_APPLICABLE = "not_applicable"


class FindingStatus(StrEnum):
    NON_COMPLIANT = "non_compliant"
    PARTIALLY_COMPLIANT = "partially_compliant"
    OBSERVATION = "observation"


class Severity(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


class Confidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class InfoLevel(StrEnum):
    FACT = "fact"
    DEDUCTION = "deduction"
    HYPOTHESIS = "hypothesis"


class Priority(StrEnum):
    P0 = "P0"
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"


class HumanReviewStatus(StrEnum):
    PENDING = "pending"
    VALIDATED = "validated"
    CONTESTED = "contested"
    WAIVED = "waived"


class EvidenceType(StrEnum):
    SOURCE_REFERENCE = "source_reference"
    TOOL_RESULT = "tool_result"
    CONFIG_REFERENCE = "config_reference"
    DIAGRAM = "diagram"
    DOCUMENTATION = "documentation"


class MaturityLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    GOOD = "good"
    HIGH = "high"


class StrictModel(BaseModel):
    """Base stricte interdisant les champs inattendus."""

    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# 1. Manifeste d'audit (audit-manifest.schema.json)
# ---------------------------------------------------------------------------


class SourceDescriptor(StrictModel):
    kind: SourceKind
    location: str = Field(min_length=1)
    # Le dossier analysé. Pour un sous-dossier d'un dépôt Git, c'est ce sous-dossier, et `git_root` la
    # racine du dépôt : un audit demandé sur `services/billing` ne lit pas le monorepo entier.
    resolved_root: str | None = None
    git_root: str | None = None
    branch: str | None = None
    tag: str | None = None
    commit: str | None = None
    directory_sha256: str | None = None
    submodules: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_traceability(self) -> SourceDescriptor:
        if self.kind == SourceKind.LOCAL_DIR and not self.directory_sha256:
            raise ValueError(
                "directory_sha256 est obligatoire lorsque source.kind == 'local_dir'."
            )
        if self.kind in (SourceKind.GIT_LOCAL, SourceKind.GIT_REMOTE) and not self.commit:
            raise ValueError(
                "commit est obligatoire pour une source Git afin de garantir la reproductibilité."
            )
        return self


class AuditScope(StrictModel):
    included_paths: list[str] = Field(default_factory=list)
    excluded_paths: list[str] = Field(default_factory=list)
    target_languages: list[str] = Field(default_factory=lambda: ["java", "dotnet"])
    target_environment: str | None = None
    business_context: str | None = None


class ExecutionPolicy(StrictModel):
    allow_external_tools: bool = False
    allow_build: bool = False
    allow_tests: bool = False
    allow_network: bool = False
    allowed_tools: list[str] = Field(default_factory=list)


class ReferentialRef(StrictModel):
    name: str = Field(min_length=1)
    version: str = Field(min_length=1)
    path: str | None = None
    sha256: str | None = None


class SamplingInfo(StrictModel):
    is_sampled: bool = False
    reason: str | None = None
    total_source_files: int = Field(default=0, ge=0)
    sampled_files: list[str] = Field(default_factory=list)


class AuditManifest(StrictModel):
    schema_version: str = Field(default="1.2")
    audit_id: str = Field(min_length=1)
    project_slug: str = Field(min_length=1)
    project_name: str = Field(min_length=1)
    organization: str | None = None
    classification: str = Field(default="Confidentiel – usage interne")
    language: str = Field(default="fr")
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    source: SourceDescriptor
    scope: AuditScope = Field(default_factory=AuditScope)
    execution_policy: ExecutionPolicy = Field(default_factory=ExecutionPolicy)
    referential: ReferentialRef
    sampling: SamplingInfo = Field(default_factory=SamplingInfo)
    assumptions: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_project_slug(self) -> AuditManifest:
        if not SLUG_PATTERN.match(self.project_slug):
            raise ValueError(
                "project_slug doit respecter le format minuscules [a-z0-9-] (ex: 'order-service')."
            )
        return self


# ---------------------------------------------------------------------------
# 2. Référentiel d'exigences (requirements.schema.json)
# ---------------------------------------------------------------------------


class Requirement(StrictModel):
    id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    description: str = Field(min_length=1)
    domain: str = Field(min_length=1)
    severity: Severity
    applicability: str = Field(min_length=1)
    verification_methods: list[str] = Field(default_factory=list)
    expected_evidence: list[str] = Field(default_factory=list)
    automatable: bool = False
    acceptance_criteria: list[str] = Field(default_factory=list)
    exceptions: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    gate: Literal["blocking_cat", "recommended", "advisory"] = "recommended"
    weight: float = Field(default=1.0, gt=0.0)
    pack: str = Field(default="core", min_length=1)


class RequirementCatalog(StrictModel):
    schema_version: str = Field(default="1.2")
    name: str = Field(min_length=1)
    version: str = Field(min_length=1)
    source_path: str | None = None
    active_packs: list[str] = Field(default_factory=list)
    requirements: list[Requirement] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_unique_ids(self) -> RequirementCatalog:
        seen: set[str] = set()
        duplicates: list[str] = []
        for req in self.requirements:
            if req.id in seen:
                duplicates.append(req.id)
            seen.add(req.id)
        if duplicates:
            raise ValueError(f"Identifiants d'exigences dupliqués: {', '.join(duplicates)}")
        return self


# ---------------------------------------------------------------------------
# 3. Preuves (evidence.schema.json)
# ---------------------------------------------------------------------------


class EvidenceRecord(StrictModel):
    evidence_id: str = Field(min_length=1)
    audit_id: str = Field(min_length=1)
    type: EvidenceType
    path: str | None = None
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)
    symbol: str | None = None
    excerpt: str | None = None
    tool_name: str | None = None
    tool_version: str | None = None
    command: str | None = None
    exit_code: int | None = None
    artifact_path: str | None = None
    collected_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    redacted: bool = True
    redaction_count: int = Field(default=0, ge=0)
    confidence: Confidence = Confidence.HIGH
    limitations: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_line_range_and_anchor(self) -> EvidenceRecord:
        if self.start_line is not None and self.end_line is not None:
            if self.start_line > self.end_line:
                raise ValueError("start_line doit être inférieur ou égal à end_line.")
        if self.end_line is not None and self.start_line is None:
            raise ValueError("start_line est obligatoire lorsque end_line est renseigné.")
        if not any([self.path, self.artifact_path, self.tool_name]):
            raise ValueError(
                "Une preuve doit référencer au moins path, artifact_path ou tool_name."
            )
        return self


# ---------------------------------------------------------------------------
# 4. Résultats d'audit unifiés v1.2 (audit-results.schema.json)
# ---------------------------------------------------------------------------


class ToolExecutionRecord(StrictModel):
    name: str = Field(min_length=1)
    version: str | None = None
    command: str | None = None
    executed: bool = True
    exit_code: int | None = None
    notes: str | None = None


class AuditMetadata(StrictModel):
    project: str = Field(min_length=1)
    project_slug: str = Field(min_length=1)
    repository: str = Field(min_length=1)
    branch: str | None = None
    commit: str | None = None
    directory_sha256: str | None = None
    audit_date: date
    referential: str = Field(min_length=1)
    referential_version: str = Field(min_length=1)
    classification: str = Field(default="Confidentiel – usage interne")
    tools_executed: list[ToolExecutionRecord] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    sampling: SamplingInfo = Field(default_factory=SamplingInfo)


class OverallMaturity(StrictModel):
    score_0_100: float = Field(ge=0.0, le=100.0)
    level: MaturityLevel
    method: str = Field(min_length=1)
    is_indicative: bool = False
    capped_by_critical_finding: bool = False


class ComplianceStats(StrictModel):
    total: int = Field(ge=0)
    compliant: int = Field(ge=0)
    partially_compliant: int = Field(ge=0)
    non_compliant: int = Field(ge=0)
    not_verifiable: int = Field(ge=0)
    not_applicable: int = Field(ge=0)
    evaluable: int = Field(ge=0)


class FindingsBySeverity(StrictModel):
    critical: int = Field(default=0, ge=0)
    high: int = Field(default=0, ge=0)
    medium: int = Field(default=0, ge=0)
    low: int = Field(default=0, ge=0)
    info: int = Field(default=0, ge=0)


class AuditSummary(StrictModel):
    overall_maturity: OverallMaturity
    compliance_stats: ComplianceStats
    findings_by_severity: FindingsBySeverity
    not_verifiable_rate: float = Field(ge=0.0, le=1.0)
    strengths: list[str] = Field(default_factory=list)


class InventorySection(StrictModel):
    languages: list[dict[str, Any]] = Field(default_factory=list)
    frameworks: list[dict[str, Any]] = Field(default_factory=list)
    modules: list[dict[str, Any]] = Field(default_factory=list)
    dependencies: list[dict[str, Any]] = Field(default_factory=list)
    datastores: list[dict[str, Any]] = Field(default_factory=list)
    brokers: list[dict[str, Any]] = Field(default_factory=list)
    external_services: list[dict[str, Any]] = Field(default_factory=list)
    deployment: list[dict[str, Any]] = Field(default_factory=list)
    commercial_components: list[dict[str, Any]] = Field(default_factory=list)


# Origine d'un statut ou d'un constat : pré-évaluation déterministe (bootstrap), outil externe,
# auditeur (agent IA ou humain via les outils MCP) ou décision de revue humaine.
Origin = Literal["deterministic", "tool", "auditor", "human"]


class HumanReview(StrictModel):
    status: HumanReviewStatus = HumanReviewStatus.PENDING
    reviewer: str | None = None
    reviewed_at: datetime | None = None
    comment: str | None = None
    waiver_reason: str | None = None
    waiver_expires_at: date | None = None

    @model_validator(mode="after")
    def validate_waiver(self) -> HumanReview:
        if self.status == HumanReviewStatus.WAIVED and not (
            self.waiver_reason and self.waiver_reason.strip()
        ):
            raise ValueError("waiver_reason est obligatoire lorsque status == 'waived'.")
        return self


class ExaminationSearch(StrictModel):
    """Texte cherché dans le code pendant la contre-lecture ; le compte est fait par l'outil, pas par l'agent."""

    term: str = Field(min_length=2, max_length=120)
    matches: int = Field(ge=0)


class Examination(StrictModel):
    """Relecture d'un constat ou d'une exigence par un LLM. Ne change ni la criticité, ni le score, ni la revue humaine."""

    verdict: Literal["confirmed", "nuanced", "refuted", "evidence_found", "nothing_found", "not_applicable"]
    why: str = ""
    scenario: str = ""
    fix: str = ""
    counter: str = Field(default="", description="Ce que la recherche d'éléments contraires a donné.")
    searches: list[ExaminationSearch] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    digests: list[str] = Field(default_factory=list)
    proofs_read: int = Field(default=0, ge=0, description="Preuves du constat couvertes par les lignes relues.")
    proposed_severity: Severity | None = None
    proposed_status: ComplianceStatus | None = Field(default=None, description="Statut proposé pour une exigence dont la preuve a été trouvée ; une personne tranche.")
    examiner: str = ""
    examined_on: date | None = None


class FindingProof(StrictModel):
    path: str = Field(min_length=1)
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)
    symbol: str | None = None
    excerpt: str = Field(min_length=1)
    evidence_id: str | None = None

    @model_validator(mode="after")
    def validate_lines(self) -> FindingProof:
        if self.start_line is not None and self.end_line is not None:
            if self.start_line > self.end_line:
                raise ValueError("start_line doit être <= end_line.")
        return self


class Finding(StrictModel):
    finding_id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    domain: str = Field(min_length=1)
    severity: Severity
    confidence: Confidence
    status: FindingStatus
    related_requirements: list[str] = Field(default_factory=list)
    impacted_features: list[str] = Field(default_factory=list)
    info_level: InfoLevel = InfoLevel.FACT
    observation: str = Field(min_length=1)
    proofs: list[FindingProof] = Field(min_length=1)
    occurrences: int | None = Field(default=None, ge=1)
    affected_components: list[str] = Field(default_factory=list)
    impact: str = Field(min_length=1)
    recommendation: str = Field(min_length=1)
    priority: Priority
    acceptance_criteria: str = Field(min_length=1)
    origin: Origin = "auditor"
    human_review: HumanReview = Field(default_factory=HumanReview)
    examination: Examination | None = None

    @model_validator(mode="after")
    def validate_critical_confidence(self) -> Finding:
        if self.severity == Severity.CRITICAL and self.confidence == Confidence.LOW:
            raise ValueError(
                "Un constat 'critical' avec confiance 'low' est interdit : "
                "obtenir une preuve directe ou requalifier en 'high'/hypothèse."
            )
        return self


class ComplianceEntry(StrictModel):
    req_id: str = Field(min_length=1)
    domain: str = Field(min_length=1)
    requirement: str = Field(min_length=1)
    status: ComplianceStatus
    severity: Severity
    confidence: Confidence
    justification: str = Field(default="")
    evidence_refs: list[str] = Field(default_factory=list)
    finding_ids: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    gate: Literal["blocking_cat", "recommended", "advisory"] = "recommended"
    weight: float = Field(default=1.0, gt=0.0)
    origin: Origin = "auditor"
    human_review: HumanReview = Field(default_factory=HumanReview)
    examination: Examination | None = None

    @model_validator(mode="after")
    def validate_status_invariants(self) -> ComplianceEntry:
        if self.status in (ComplianceStatus.NOT_VERIFIABLE, ComplianceStatus.NOT_APPLICABLE):
            if not self.justification.strip():
                raise ValueError(
                    f"Une justification écrite est obligatoire pour le statut '{self.status.value}'."
                )
        if self.status in (ComplianceStatus.NON_COMPLIANT, ComplianceStatus.PARTIALLY_COMPLIANT):
            if not self.finding_ids:
                raise ValueError(
                    f"Le statut '{self.status.value}' pour {self.req_id} doit référencer au moins un finding_id."
                )
        return self


class RiskItem(StrictModel):
    risk_id: str = Field(min_length=1)
    description: str = Field(min_length=1)
    likelihood: Severity
    impact: Severity
    level: Severity
    related_findings: list[str] = Field(default_factory=list)
    origin: Origin = "auditor"


class EffortEstimate(StrictModel):
    min_days: float = Field(gt=0.0)
    max_days: float = Field(gt=0.0)
    is_estimate: Literal[True] = True

    @model_validator(mode="after")
    def validate_range(self) -> EffortEstimate:
        if self.min_days > self.max_days:
            raise ValueError("min_days doit être <= max_days.")
        return self


class RemediationAction(StrictModel):
    action_id: str = Field(min_length=1)
    priority: Priority
    title: str = Field(min_length=1)
    related_findings: list[str] = Field(default_factory=list)
    effort_estimate: EffortEstimate
    dependencies: list[str] = Field(default_factory=list)
    acceptance_criteria: str = Field(min_length=1)
    is_quick_win: bool = False
    origin: Origin = "auditor"


class AuditResults(StrictModel):
    schema_version: Literal["1.2"] = "1.2"
    audit_id: str = Field(min_length=1)
    metadata: AuditMetadata
    summary: AuditSummary
    inventory: InventorySection = Field(default_factory=InventorySection)
    compliance_matrix: list[ComplianceEntry] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    risks: list[RiskItem] = Field(default_factory=list)
    remediation_plan: list[RemediationAction] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 5. Traçabilité des spécifications (spec-traceability.schema.json)
# ---------------------------------------------------------------------------


class SpecCitation(StrictModel):
    document: str = Field(min_length=1)
    path: str = Field(min_length=1)
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    verified: bool = False


class SpecLinkedAudit(StrictModel):
    audit_id: str | None = None
    commit: str | None = None
    maturity_score: float | None = None
    maturity_level: str | None = None
    findings_count: int = Field(default=0, ge=0)


class SpecTraceability(StrictModel):
    schema_version: str = Field(default="1.0")
    generated_at: str = Field(min_length=1)
    valid: bool
    linked_audit: SpecLinkedAudit | None = None
    files: dict[str, str | None] = Field(default_factory=dict)
    registry_path: str | None = None
    docx_path: str | None = None
    html_path: str | None = None
    figures: dict[str, str] = Field(default_factory=dict)
    spec_ids: dict[str, list[str]] = Field(default_factory=dict)
    citations_total: int = Field(default=0, ge=0)
    citations_verified: int = Field(default=0, ge=0)
    citations: list[SpecCitation] = Field(default_factory=list)
    errors: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    completeness_status: Literal["draft", "instructed"] = Field(
        default="instructed",
        description="`draft` tant qu'il reste des marqueurs « à compléter » hors des zones d'ombre.",
    )
    draft_markers: dict[str, int] = Field(
        default_factory=dict,
        description="Marqueurs de brouillon par document, hors section « Zones d'ombre & hypothèses ».",
    )
    coverage: dict[str, Any] | None = Field(
        default=None,
        description="Couverture du brouillon (`spec-bootstrap`) : déclencheurs, domaines et règles trouvés / retenus, "
        "extraction plafonnée. `partial` quand quelque chose a été laissé de côté.",
    )
