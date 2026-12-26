"""Export et vérification des JSON Schemas générés depuis les modèles Pydantic."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Type

from pydantic import BaseModel

from myarchitec.dat.models import ArchitectureKnowledgeModel
from myarchitec.dex.inputs import DexInput

from .graph_models import SpecRegistry, UnifiedArchitectureGraph
from .models import AuditManifest, AuditResults, EvidenceRecord, RequirementCatalog, SpecTraceability
from .paths import resolve_project_root
from .supervision_manifest import SupervisionManifest

SCHEMA_MODELS: dict[str, Type[BaseModel]] = {
    "audit-manifest.schema.json": AuditManifest,
    "requirements.schema.json": RequirementCatalog,
    "evidence.schema.json": EvidenceRecord,
    "audit-results.schema.json": AuditResults,
    "spec-traceability.schema.json": SpecTraceability,
    "spec-registry.schema.json": SpecRegistry,
    "supervision-manifest.schema.json": SupervisionManifest,
    "dat-knowledge.schema.json": ArchitectureKnowledgeModel,
    "dex-input.schema.json": DexInput,
    "myarchitec-graph.schema.json": UnifiedArchitectureGraph,
}


def default_schemas_dir() -> Path:
    """Retourne le répertoire `schemas/` à la racine du projet."""
    return resolve_project_root(__file__, 3) / "schemas"


def render_schema(model: Type[BaseModel]) -> str:
    """Sérialise un modèle Pydantic en JSON Schema Draft 2020-12 formaté."""
    schema = model.model_json_schema()
    schema.setdefault("$schema", "https://json-schema.org/draft/2020-12/schema")
    return json.dumps(schema, indent=2, ensure_ascii=False) + "\n"


def export_all(output_dir: Path | None = None, check: bool = False) -> list[str]:
    """Exporte les schémas ou vérifie qu'ils sont à jour (--check)."""
    target_dir = output_dir or default_schemas_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    drifts: list[str] = []

    for filename, model in SCHEMA_MODELS.items():
        path = target_dir / filename
        expected = render_schema(model)
        if check:
            if not path.exists() or path.read_text(encoding="utf-8") != expected:
                drifts.append(filename)
        else:
            path.write_text(expected, encoding="utf-8")

    return drifts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Exporte ou vérifie les JSON Schemas Argos Architect."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Vérifie que schemas/*.schema.json est synchronisé avec les modèles Pydantic.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Répertoire cible (défaut: ./schemas).",
    )
    args = parser.parse_args(argv)

    drifts = export_all(output_dir=args.output_dir, check=args.check)
    if args.check:
        if drifts:
            print(
                f"Schémas non synchronisés: {', '.join(drifts)}",
                file=sys.stderr,
            )
            return 1
        print("Tous les JSON Schemas sont synchronisés.")
        return 0

    print(f"{len(SCHEMA_MODELS)} JSON Schemas exportés dans {args.output_dir or default_schemas_dir()}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
