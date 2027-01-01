"""Serveur MCP unifié `myarchitec-mcp` (`--profile read-only|full`)."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from myarchitec import __version__
from myarchitec.common.code_notes import READ_FIRST
from myarchitec.common.graph_models import GRAPH_SCHEMA_VERSION
from myarchitec.common.mcp_transport import (
    add_transport_args,
    register_health_route,
    run_mcp_server,
)
from myarchitec.common.compact_results import compact_tool_results
from myarchitec.common.tool_errors import explain_tool_failures
from myarchitec.repo_mcp.server import (
    IMPLEMENTED_TOOLS as REPO_TOOLS,
    register_tools as register_repo_tools,
)
from myarchitec.report_mcp.server import (
    IMPLEMENTED_TOOLS as REPORT_TOOLS,
    register_tools as register_report_tools,
)
from myarchitec.tools_mcp.server import (
    IMPLEMENTED_TOOLS as EXEC_TOOLS,
    register_tools as register_exec_tools,
)

from .resources_prompts import register_resources_and_prompts

READ_ONLY_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


TOOLSET_GROUPS: dict[str, set[str]] = {
    "core": {"server_info", "read_source_slice", "search_code", "find_callers"},
    # Le parcours courant : ce que citent les compétences, les décisions humaines et la vue Kafka. Le reste s'ajoute par son toolset.
    "essential": {
        "server_info",
        "repository_inventory",
        "architecture_map",
        "analyze_context_signals",
        "discover_topology",
        "extract_spec_surfaces",
        "kafka_flow_graph",
        "kafka_landscape",
        "data_model_graph",
        "read_source_slice",
        "search_code",
        "find_callers",
        "get_reading_plan",
        "get_story_brief",
        "system_landscape",
        "list_application_repositories",
        "align_polyglot_concepts",
        "get_ontology_arbitration_brief",
        "record_ontology_arbitrations",
        "diff_architecture_runs",
        "run_static_analysis",
        "run_architecture_rules",
        "bootstrap_audit",
        "run_pre_audit",
        "record_audit_evidence",
        "upsert_finding",
        "set_compliance_status",
        "get_audit_plan",
        "record_examination",
        "start_mission",
        "next_mission_step",
        "submit_mission_step",
        "upsert_risk",
        "upsert_remediation_action",
        "set_human_review",
        "export_review_sheet",
        "apply_human_review",
        "validate_audit_results",
        "generate_audit_report",
        "import_sarif",
        "validate_and_render_specs",
        "record_code_notes",
        "record_application_story",
        "generate_application_dossier",
        "generate_daa",
        "generate_dex",
        "build_project_dossier",
        "bootstrap_spec_workspace",
        "generate_dat",
        "manage_dat_mapping",
        "get_review_queue",
        "review_dat_decision",
        "get_architecture_choices",
        "decide_architecture_choice",
        "list_audits",
        "get_audit_summary",
        "get_component_context",
        "get_documentation_impact",
        "validate_dossier_consistency",
        "apply_batch_review",
    },
    "audit": {
        "server_info",
        "read_source_slice",
        "search_code",
        "find_callers",
        "get_reading_plan",
        "record_code_notes",
        "get_story_brief",
        "record_application_story",
        "generate_application_dossier",
        "repository_inventory",
        "dependency_graph",
        "architecture_map",
        "scan_heuristics",
        "analyze_ast",
        "analyze_debt_hotspots",
        "analyze_context_signals",
        "analyze_vap_dat",
        "bootstrap_audit",
        "run_pre_audit",
        "load_requirements",
        "record_audit_evidence",
        "get_audit_evidence",
        "upsert_finding",
        "set_compliance_status",
        "get_audit_plan",
        "record_examination",
        "start_mission",
        "next_mission_step",
        "submit_mission_step",
        "get_architecture_choices",
        "decide_architecture_choice",
        "upsert_risk",
        "upsert_remediation_action",
        "set_human_review",
        "get_review_queue",
        "export_review_sheet",
        "apply_human_review",
        "validate_audit_results",
        "generate_audit_report",
        "compare_audits",
        "import_sarif",
        "export_remediation_issues",
        "build_project_dossier",
        "list_audits",
        "get_audit_summary",
        "get_component_context",
        "get_documentation_impact",
        "validate_dossier_consistency",
        "build_architecture_graph",
        "get_audit_history",
        "apply_batch_review",
        "system_landscape",
        "align_polyglot_concepts",
        "get_ontology_arbitration_brief",
        "record_ontology_arbitrations",
        "diff_architecture_runs",
    },
    "specs": {
        "server_info",
        "read_source_slice",
        "search_code",
        "find_callers",
        "get_reading_plan",
        "record_code_notes",
        "get_story_brief",
        "record_application_story",
        "generate_application_dossier",
        "discover_topology",
        "extract_spec_surfaces",
        "data_model_graph",
        "generate_daa",
        "bootstrap_spec_workspace",
        "validate_and_render_specs",
        "generate_spec_report",
        "export_spec_artifacts",
        "build_project_dossier",
        "get_component_context",
        "get_business_rules",
        "get_documentation_impact",
        "validate_dossier_consistency",
        "build_architecture_graph",
        "apply_batch_review",
        "align_polyglot_concepts",
        "get_ontology_arbitration_brief",
        "record_ontology_arbitrations",
        "diff_architecture_runs",
    },
    "dat": {
        "server_info",
        "read_source_slice",
        "search_code",
        "find_callers",
        "get_reading_plan",
        "record_code_notes",
        "get_story_brief",
        "record_application_story",
        "generate_application_dossier",
        "generate_dat",
        "generate_dex",
        "compare_dat",
        "manage_dat_mapping",
        "review_dat_decision",
        "get_architecture_choices",
        "decide_architecture_choice",
        "build_architecture_graph",
        "get_component_context",
        "get_documentation_impact",
        "validate_dossier_consistency",
        "diff_architecture_runs",
    },
    "kafka": {
        "server_info",
        "read_source_slice",
        "search_code",
        "find_callers",
        "kafka_flow_graph",
        "kafka_landscape",
        "import_kafka_crosscheck",
        "system_landscape",
        "align_polyglot_concepts",
        "get_ontology_arbitration_brief",
        "record_ontology_arbitrations",
    },
    "argos": {
        "server_info",
        "read_source_slice",
        "search_code",
        "find_callers",
        "commit_impact",
        "propose_nfr_candidates",
        "extract_nfr_specs",
        "export_supervision_manifest",
        "export_rag_corpus",
    },
    "exec": {
        "server_info",
        "list_available_tools",
        "run_static_analysis",
        "run_architecture_rules",
    },
}


def resolve_allowed_tools(toolsets: Sequence[str] | str | None) -> tuple[list[str], set[str] | None]:
    """Résout la liste des toolsets actifs et l'ensemble des noms d'outils autorisés (`None` = tous)."""
    if not toolsets:
        return ["all"], None
    raw_list = [t.strip().lower() for t in (toolsets.split(",") if isinstance(toolsets, str) else toolsets) if str(t).strip()]
    if not raw_list or "all" in raw_list:
        return ["all"], None
    allowed: set[str] = {"server_info"}
    active: list[str] = []
    for ts in raw_list:
        if ts in TOOLSET_GROUPS:
            active.append(ts)
            allowed.update(TOOLSET_GROUPS[ts])
    if not active:
        return ["all"], None
    return active, allowed


def _slim(schema: Any) -> Any:
    """Un paramètre facultatif s'omet : l'annoncer aussi comme « ou null, null par défaut » n'apprend rien au modèle."""
    if isinstance(schema, list):
        return [_slim(x) for x in schema]
    if not isinstance(schema, dict):
        return schema
    # Le titre répète le nom du paramètre (« Output Dir » pour `output_dir`) ; un paramètre nommé `title` est un objet, il reste.
    out = {k: v if k in ("default", "enum", "const", "examples") else _slim(v) for k, v in schema.items() if not (k == "title" and isinstance(v, str))}
    options = out.get("anyOf")
    if isinstance(options, list) and {"type": "null"} in options and "default" in out and out["default"] is None:
        del out["default"]
        kept = [x for x in options if x != {"type": "null"}]
        if len(kept) == 1:
            del out["anyOf"]
            return {**kept[0], **out}
        out["anyOf"] = kept
    return out


def _slim_schemas(server: MCPServer) -> None:
    """Allège les contrats que le client renvoie au modèle à chaque tour. Un ``null`` explicite reste accepté à l'appel."""
    for tool in getattr(getattr(server, "_tool_manager", None), "_tools", {}).values():
        tool.parameters = _slim(tool.parameters)


def _unique_tools_list(allowed: set[str] | None = None) -> list[str]:
    ordered: list[str] = ["server_info"]
    for group in (REPO_TOOLS, EXEC_TOOLS, REPORT_TOOLS):
        for name in group:
            if name not in ordered:
                ordered.append(name)
    if allowed is not None:
        return [name for name in ordered if name in allowed]
    return ordered


def _unknown_toolsets(toolsets: Sequence[str] | str | None) -> list[str]:
    if not toolsets:
        return []
    raw_list = [t.strip().lower() for t in (toolsets.split(",") if isinstance(toolsets, str) else toolsets) if str(t).strip()]
    return sorted({ts for ts in raw_list if ts != "all" and ts not in TOOLSET_GROUPS})


def get_unified_server_info(
    profile: Literal["strict-read-only", "read-only", "full"],
    toolsets: Sequence[str] | str | None = None,
    server: MCPServer | None = None,
) -> dict[str, Any]:
    """Retourne les métadonnées du serveur MCP unifié."""
    allow_exec = profile == "full"
    active_ts, allowed = resolve_allowed_tools(toolsets)
    if server is not None:
        tool_mgr = getattr(server, "_tool_manager", None)
        tools_dict = getattr(tool_mgr, "_tools", None)
        tools = sorted(tools_dict.keys()) if isinstance(tools_dict, dict) else _unique_tools_list(allowed)
    else:
        tools = _unique_tools_list(allowed)
    permission_mode = (
        "unified_full"
        if allow_exec
        else ("unified_strict_read_only" if profile == "strict-read-only" else "unified_read_only")
    )
    return {
        "name": "myarchitec-mcp",
        "version": __version__,
        "profile": profile,
        "allow_exec": allow_exec,
        "active_toolsets": active_ts,
        "available_toolsets": sorted(TOOLSET_GROUPS.keys()),
        "unknown_toolsets": _unknown_toolsets(toolsets),
        "permission_mode": permission_mode,
        "tools_count": len(tools),
        "implemented_tools": tools,
        "planned_tools": [],
        "schema_version": "1.2",
        "graph_schema_version": GRAPH_SCHEMA_VERSION,
        "served_reports_enabled": bool(getattr(server, "_served_reports_root", None)),
    }


def create_unified_server(
    profile: Literal["strict-read-only", "read-only", "full"] = "read-only",
    toolsets: Sequence[str] | str | None = None,
) -> MCPServer:
    """Construit le serveur MCP unifié selon le profil de sécurité et les toolsets demandés."""
    allow_exec = profile == "full"
    _, allowed = resolve_allowed_tools(toolsets)
    server = MCPServer(
        name="myarchitec-mcp",
        version=__version__,
        instructions=(
            "Serveur MCP unifié Argos Architect (inventaire, graphes, cartographie, "
            "heuristiques, preuves, QA Phase 8, génération DOCX/MD/DAT et outils isolés). " + READ_FIRST
        ),
    )

    @server.tool(
        name="server_info",
        description="Retourne le profil, le statut allow_exec, les toolsets actifs et la liste des outils.",
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def server_info() -> dict[str, Any]:
        return get_unified_server_info(profile=profile, toolsets=toolsets, server=server)

    register_repo_tools(server, include_server_info=False)
    register_exec_tools(server, allow_exec=allow_exec, include_server_info=False)
    register_report_tools(server, allow_exec=allow_exec, include_server_info=False)

    tool_mgr = getattr(server, "_tool_manager", None)
    tools_dict = getattr(tool_mgr, "_tools", None)
    if isinstance(tools_dict, dict):
        if allowed is not None:
            for name in list(tools_dict.keys()):
                if name not in allowed:
                    del tools_dict[name]
        if profile == "strict-read-only":
            for name, tool_obj in list(tools_dict.items()):
                ann = getattr(tool_obj, "annotations", None)
                is_ro = getattr(ann, "read_only_hint", getattr(ann, "readOnlyHint", False))
                if is_ro is not True:
                    del tools_dict[name]

    _slim_schemas(server)
    explain_tool_failures(server)
    compact_tool_results(server)
    register_resources_and_prompts(server)
    register_health_route(server, lambda: get_unified_server_info(profile=profile, toolsets=toolsets, server=server))
    return server


def main(argv: list[str] | None = None) -> None:
    """Parse `--profile` / `--allow-exec` / `--toolsets` et démarre le serveur MCP unifié."""
    parser = argparse.ArgumentParser(description="Serveur MCP unifié Argos Architect")
    parser.add_argument(
        "--profile",
        choices=["strict-read-only", "read-only", "full"],
        default="read-only",
        help="Profil d'autorisation : strict-read-only (zéro écriture), read-only (défaut, sans exécution externe) ou full (active --allow-exec).",
    )
    parser.add_argument(
        "--allow-exec",
        action="store_true",
        default=False,
        help="Alias pour --profile full.",
    )
    parser.add_argument(
        "--toolsets",
        default=None,
        help="Sous-ensembles d'outils à exposer (virgule) : all, essential, audit, specs, dat, kafka, argos, exec.",
    )
    add_transport_args(parser)
    args = parser.parse_args(argv)
    profile: Literal["strict-read-only", "read-only", "full"] = "full" if args.allow_exec else args.profile
    server = create_unified_server(profile=profile, toolsets=args.toolsets)
    run_mcp_server(server, args)


if __name__ == "__main__":
    main()
