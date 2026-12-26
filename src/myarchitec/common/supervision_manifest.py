"""Modèle du manifeste de supervision exporté vers Argos Supervisor (ARGOS, action A1.1).

Les règles de version et d'empreinte sont dans `docs/supervision-manifest.md` ; ce module n'en
porte que la forme. Le calcul de `content_hash` viendra avec l'outil d'export (A1.4).
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, model_validator

SUPERVISION_MANIFEST_SCHEMA_VERSION = "1.0.0"

# Nom d'entité Backstage : l'identité se déclare dans catalog-info.yaml (constat A0.1), elle
# doit donc s'écrire dans le format que ce fichier accepte.
COMPONENT_ID_PATTERN = r"^[A-Za-z0-9]([A-Za-z0-9._-]{0,61}[A-Za-z0-9])?$"
SEMVER_PATTERN = r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$"
CONTENT_HASH_PATTERN = r"^sha256:[0-9a-f]{64}$"
# Citation `chemin:ligne` ou `chemin:début-fin`, comme les sites que kafka_flow_graph rend.
SOURCE_PATTERN = r"^[^\s:][^:]*:[1-9]\d*(-[1-9]\d*)?$"

# Un seuil est un nombre, jamais une chaîne : "2000" et 2000 donneraient deux empreintes, et un
# lecteur Java ne comparerait pas une chaîne à une mesure. Le mode strict refuse la conversion.
Number = StrictInt | StrictFloat
SourceRef = Annotated[str, Field(pattern=SOURCE_PATTERN)]


class ManifestModel(BaseModel):
    """Base tolérante : un lecteur de la version N lit un fichier N+0.1 en ignorant le reste.

    C'est la règle de compatibilité mineure ; un `extra="forbid"` la rendrait fausse, puisqu'un
    champ optionnel ajouté ferait refuser le fichier par tout lecteur plus ancien.
    """

    model_config = ConfigDict(extra="ignore")


class NfrType(StrEnum):
    INFRASTRUCTURE = "infrastructure"
    KAFKA = "kafka"
    APPLICATION = "application"
    BUSINESS = "business"
    ARCHITECTURE = "architecture"
    RESILIENCE = "resilience"


class NfrScope(StrEnum):
    COMPONENT = "component"
    PROCESS = "process"


class DataSource(StrEnum):
    """Source capable de mesurer une ENF. Absente, l'ENF est NON_SUPERVISED côté Argos Supervisor."""

    PROMETHEUS = "prometheus"
    KAFKA_EXPLORER = "kafka_explorer"
    TRACES = "traces"
    BUSINESS_EVENTS = "business_events"
    FLOW_CONFORMANCE = "flow_conformance"


class Aggregation(StrEnum):
    AVG = "avg"
    MIN = "min"
    MAX = "max"
    SUM = "sum"
    COUNT = "count"
    RATE = "rate"
    RATIO = "ratio"
    P50 = "p50"
    P90 = "p90"
    P95 = "p95"
    P99 = "p99"


class Comparator(StrEnum):
    LT = "lt"
    LTE = "lte"
    GT = "gt"
    GTE = "gte"


class Criticality(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class ComponentIdentity(ManifestModel):
    """Identité déclarée dans catalog-info.yaml, jamais déduite du code."""

    component_id: str = Field(pattern=COMPONENT_ID_PATTERN)
    system: str = Field(pattern=COMPONENT_ID_PATTERN)
    previous_ids: list[Annotated[str, Field(pattern=COMPONENT_ID_PATTERN)]] = Field(default_factory=list)
    owner: str | None = Field(default=None, min_length=1)
    version: str | None = Field(default=None, min_length=1, description="Version publiée par l'équipe.")

    @model_validator(mode="after")
    def _no_self_reference(self) -> ComponentIdentity:
        if self.component_id in self.previous_ids:
            raise ValueError("previous_ids ne peut pas contenir component_id lui-même.")
        return self


class SourceInfo(ManifestModel):
    """D'où vient le manifeste. Exclu de l'empreinte : bouge sans changer le contrat."""

    repository: str = Field(min_length=1)
    commit: str = Field(min_length=1, description="SHA Git, ou empreinte du dossier hors Git.")
    source_file: str | None = Field(default=None, min_length=1, description="Chemin de catalog-info.yaml.")


class ProducedTopic(ManifestModel):
    logical_topic: str = Field(min_length=1)
    event_type: str = Field(min_length=1)
    schema_ref: str | None = Field(default=None, min_length=1)
    business_key_path: str | None = Field(
        default=None,
        min_length=1,
        description="Chemin de la clé métier dans la valeur, déclaré (le code ne la fournit pas).",
    )
    source: SourceRef | None = None


class ConsumedTopic(ManifestModel):
    logical_topic: str = Field(min_length=1)
    consumer_group: str = Field(min_length=1)
    event_type: str | None = Field(default=None, min_length=1)
    source: SourceRef | None = None


class KafkaContract(ManifestModel):
    produces: list[ProducedTopic] = Field(default_factory=list)
    consumes: list[ConsumedTopic] = Field(default_factory=list)

    @model_validator(mode="after")
    def _natural_keys_unique(self) -> KafkaContract:
        _require_unique(
            [(p.logical_topic, p.event_type) for p in self.produces],
            "kafka.produces",
            "(logical_topic, event_type)",
        )
        _require_unique(
            [(c.logical_topic, c.consumer_group) for c in self.consumes],
            "kafka.consumes",
            "(logical_topic, consumer_group)",
        )
        return self

    def logical_topics(self) -> set[str]:
        return {p.logical_topic for p in self.produces} | {c.logical_topic for c in self.consumes}


class FlowLink(ManifestModel):
    """Place du composant dans un processus métier ; Argos Supervisor assemble les liens en instantané."""

    process_id: str = Field(min_length=1)
    step_name: str = Field(min_length=1)
    step_order: StrictInt | None = Field(default=None, ge=0)
    input_topic: str | None = Field(default=None, min_length=1)
    output_topic: str | None = Field(default=None, min_length=1)
    business_key_path: str | None = Field(default=None, min_length=1)
    source: SourceRef | None = None


class Threshold(ManifestModel):
    comparator: Comparator
    value: Number


class Coverage(ManifestModel):
    """Sous ce plancher, une mesure vaut INCONCLUSIVE et ne prouve rien."""

    min_messages: StrictInt | None = Field(default=None, ge=1)
    min_keys: StrictInt | None = Field(default=None, ge=1)


class NfrSpec(ManifestModel):
    """Spécification de supervision d'une ENF : typée, car le type désigne la source qui la mesure."""

    id: str = Field(min_length=1)
    type: NfrType
    scope: NfrScope = NfrScope.COMPONENT
    process_id: str | None = Field(default=None, min_length=1)
    metric: str = Field(min_length=1)
    unit: str = Field(min_length=1)
    method: str | None = Field(default=None, min_length=1, description="Méthode de calcul.")
    aggregation: Aggregation
    window: str = Field(pattern=r"^[1-9]\d*(s|m|h|d)$", description="Fenêtre, ex. 5m, 1h, 7d.")
    data_source: DataSource | None = Field(
        default=None, description="Absente : aucune source raccordée, l'ENF reste visible en NON_SUPERVISED."
    )
    threshold: Threshold
    criticality: Criticality
    applies_to: list[str] = Field(default_factory=list, description="Environnements ; vide = tous.")
    min_coverage: Coverage | None = None
    source: SourceRef | None = None

    @model_validator(mode="after")
    def _process_scope_names_its_process(self) -> NfrSpec:
        if self.scope == NfrScope.PROCESS and not self.process_id:
            raise ValueError(f"ENF {self.id} : une portée 'process' exige process_id.")
        if self.scope == NfrScope.COMPONENT and self.process_id:
            raise ValueError(f"ENF {self.id} : process_id n'a de sens qu'avec la portée 'process'.")
        return self


class EnvironmentOverride(ManifestModel):
    """Résolution : d'abord `topics` (explicite), sinon `topic_prefix` + topic logique."""

    topic_prefix: str | None = None
    topics: dict[str, str] = Field(default_factory=dict, description="Topic logique → topic physique.")


class SupervisionManifest(ManifestModel):
    """Manifeste de supervision d'un composant, produit par commit."""

    schema_version: str = Field(default=SUPERVISION_MANIFEST_SCHEMA_VERSION, pattern=SEMVER_PATTERN)
    content_hash: str = Field(pattern=CONTENT_HASH_PATTERN, description="Calculée, jamais saisie.")
    component: ComponentIdentity
    source: SourceInfo
    kafka: KafkaContract = Field(default_factory=KafkaContract)
    flow_links: list[FlowLink] = Field(default_factory=list)
    nfrs: list[NfrSpec] = Field(default_factory=list)
    environments: dict[str, EnvironmentOverride] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _consistency(self) -> SupervisionManifest:
        _require_unique([(n.id,) for n in self.nfrs], "nfrs", "id")
        _require_unique([(f.process_id, f.step_name) for f in self.flow_links], "flow_links", "(process_id, step_name)")

        declared = self.kafka.logical_topics()
        for env, override in self.environments.items():
            unknown = sorted(set(override.topics) - declared)
            if unknown:
                # Un mapping vers un topic que le composant ne déclare pas serait une supervision
                # silencieuse d'autre chose ; mieux vaut refuser à la production qu'à la lecture.
                raise ValueError(f"environments.{env}.topics nomme des topics non déclarés : {', '.join(unknown)}.")
        known_envs = set(self.environments)
        for nfr in self.nfrs:
            unknown_envs = sorted(set(nfr.applies_to) - known_envs) if known_envs else []
            if unknown_envs:
                raise ValueError(f"ENF {nfr.id} : environnements inconnus {', '.join(unknown_envs)}.")
        return self


def _require_unique(keys: list[tuple[str | None, ...]], where: str, key_name: str) -> None:
    seen: set[tuple[str | None, ...]] = set()
    duplicates: list[str] = []
    for key in keys:
        if key in seen:
            duplicates.append(" / ".join(str(part) for part in key))
        seen.add(key)
    if duplicates:
        raise ValueError(f"{where} : clé {key_name} en double ({', '.join(sorted(set(duplicates)))}).")


__all__ = [
    "Aggregation",
    "COMPONENT_ID_PATTERN",
    "Comparator",
    "ComponentIdentity",
    "ConsumedTopic",
    "Coverage",
    "Criticality",
    "DataSource",
    "EnvironmentOverride",
    "FlowLink",
    "KafkaContract",
    "NfrScope",
    "NfrSpec",
    "NfrType",
    "ProducedTopic",
    "SUPERVISION_MANIFEST_SCHEMA_VERSION",
    "SourceInfo",
    "SupervisionManifest",
    "Threshold",
]

