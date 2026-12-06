"""Serveur MCP `myarchitec-report-mcp` (écriture limitée à `audit-output/`)."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from myarchitec import __version__
from myarchitec.common.errors import AuditError

from .compare import compare_audit_results
from .evidence import get_evidence, record_evidence
from .report_generator import generate_report
from .requirements import load_requirements_catalog
from .validator import validate_results

READ_ONLY_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)

OUTPUT_WRITE_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)

IMPLEMENTED_TOOLS = [
    "server_info",
    "load_requirements",
    "record_audit_evidence",
    "get_audit_evidence",
    "validate_audit_results",
    "generate_audit_report",
    "compare_audits",
]

PLANNED_TOOLS: list[str] = []


def get_server_info() -> dict[str, Any]:
    """Retourne les métadonnées et capacités du serveur `report_mcp`."""
    return {
        "name": "myarchitec-report-mcp",
        "version": __version__,
        "permission_mode": "state_write_output_only",
        "implemented_tools": IMPLEMENTED_TOOLS,
        "planned_tools": PLANNED_TOOLS,
        "schema_version": "1.2",
    }


def create_server() -> MCPServer:
    """Construit l'instance `MCPServer` pour le référentiel, les preuves et les rapports."""
    server = MCPServer(
        name="myarchitec-report-mcp",
        version=__version__,
        instructions=(
            "Serveur MCP de gestion des référentiels, preuves vérifiables, validation QA "
            "et génération des livrables (.docx, .json, .md) dans audit-output/."
        ),
    )

    @server.tool(
        name="server_info",
        description="Retourne la version, le mode d'écriture et les outils du serveur report_mcp.",
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def server_info() -> dict[str, Any]:
        return get_server_info()

    @server.tool(
        name="load_requirements",
        description=(
            "Charge et normalise un référentiel d'exigences (Markdown par défaut "
            "`referentiel-standard.md`, ou JSON/YAML/CSV)."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def load_requirements(referential_path: str | None = None) -> dict[str, Any]:
        try:
            return load_requirements_catalog(referential_path=referential_path)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="record_audit_evidence",
        description=(
            "Masque les secrets, valide et enregistre une preuve dans "
            "`<output_dir>/evidence/evidence-index.json` avec vérification optionnelle sur le repo."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def record_audit_evidence(
        output_dir: str,
        evidence: dict[str, Any],
        source_path: str | None = None,
        verify_source: bool = True,
    ) -> dict[str, Any]:
        try:
            return record_evidence(
                output_dir=output_dir,
                evidence=evidence,
                source_path=source_path,
                verify_source=verify_source,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="get_audit_evidence",
        description="Consulte et filtre les preuves enregistrées dans `evidence-index.json`.",
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def get_audit_evidence(
        output_dir: str,
        evidence_id: str | None = None,
        evidence_type: str | None = None,
        path_contains: str | None = None,
    ) -> dict[str, Any]:
        try:
            return get_evidence(
                output_dir=output_dir,
                evidence_id=evidence_id,
                evidence_type=evidence_type,
                path_contains=path_contains,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="validate_audit_results",
        description=(
            "Exécute les contrôles QA Phase 8 sur `audit-results.json` : schéma JSON, "
            "intégrité référentielle, recalcul de summary, vérification des preuves et anti-secrets."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def validate_audit_results(
        audit_results_path: str,
        source_path: str | None = None,
        referential_path: str | None = None,
        output_dir: str | None = None,
        rewrite_summary: bool = False,
    ) -> dict[str, Any]:
        try:
            return validate_results(
                audit_results_path=audit_results_path,
                source_path=source_path,
                referential_path=referential_path,
                output_dir=output_dir,
                rewrite_summary=rewrite_summary,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="generate_audit_report",
        description=(
            "Valide `audit-results.json` et génère le rapport Word (.docx) 13 sections "
            "ainsi que `architecture-overview.md` dans `output_dir`."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def generate_audit_report(
        audit_results_path: str,
        output_dir: str,
        source_path: str | None = None,
        referential_path: str | None = None,
        formats: list[Literal["docx", "md"]] | None = None,
        template_path: str | None = None,
        skip_validation: bool = False,
        convert_pdf: bool = False,
    ) -> dict[str, Any]:
        try:
            return generate_report(
                audit_results_path=audit_results_path,
                output_dir=output_dir,
                source_path=source_path,
                referential_path=referential_path,
                formats=formats or ("docx", "md"),
                template_path=template_path,
                skip_validation=skip_validation,
                convert_pdf=convert_pdf,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="compare_audits",
        description=(
            "Compare deux fichiers audit-results.json (baseline vs current) : "
            "évolution de maturité, exigences améliorées/régressées et constats résolus/nouveaux."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def compare_audits(
        baseline_results_path: str,
        current_results_path: str,
    ) -> dict[str, Any]:
        try:
            return compare_audit_results(
                baseline_results_path=baseline_results_path,
                current_results_path=current_results_path,
            )
        except AuditError as exc:
            return exc.to_dict()

    return server


def main() -> None:
    """Lance le serveur MCP sur stdio."""
    server = create_server()
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
