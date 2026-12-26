"""Argos Architect Auto-DAT Engine — Vue documentaire arc42 générée depuis l'Architecture Knowledge Model."""

from .c4_builder import build_c4_diagrams, render_c4_mermaid, validate_mermaid_diagram
from .generator import default_dat_template_path, generate_dat, regenerate_dat_from_snapshot, render_dat_outputs
from .knowledge_builder import build_architecture_knowledge, compare_dat_snapshots, reconcile_knowledge
from .models import (
    ArchitectureKnowledgeModel,
    CompletenessStatus,
    ConfidenceLevel,
    DeploymentMapping,
    DeploymentSnapshot,
    FactQualification,
    MappingStatus,
    QualifiedFact,
)
from .octopus import (
    OctopusReadOnlyClient,
    build_deployment_snapshot_from_raw,
    load_deployment_mappings,
    load_deployment_snapshot,
    manage_mapping_record,
    resolve_component_mapping,
    save_deployment_mappings,
)
from .template_engine import TemplateRenderError, render_dat_template

__all__ = [
    "ArchitectureKnowledgeModel",
    "CompletenessStatus",
    "ConfidenceLevel",
    "DeploymentMapping",
    "DeploymentSnapshot",
    "FactQualification",
    "MappingStatus",
    "OctopusReadOnlyClient",
    "QualifiedFact",
    "TemplateRenderError",
    "build_architecture_knowledge",
    "build_c4_diagrams",
    "build_deployment_snapshot_from_raw",
    "compare_dat_snapshots",
    "default_dat_template_path",
    "generate_dat",
    "load_deployment_mappings",
    "load_deployment_snapshot",
    "manage_mapping_record",
    "reconcile_knowledge",
    "regenerate_dat_from_snapshot",
    "render_c4_mermaid",
    "render_dat_outputs",
    "render_dat_template",
    "resolve_component_mapping",
    "save_deployment_mappings",
    "validate_mermaid_diagram",
]
