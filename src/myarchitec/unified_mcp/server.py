"""Serveur MCP unifié `myarchitec-mcp` (`--profile read-only|full`)."""

from __future__ import annotations

import argparse
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from myarchitec import __version__
from myarchitec.common.mcp_transport import (
    add_transport_args,
    register_health_route,
    run_mcp_server,
)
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


def _unique_tools_list() -> list[str]:
    ordered: list[str] = ["server_info"]
    for group in (REPO_TOOLS, EXEC_TOOLS, REPORT_TOOLS):
        for name in group:
            if name not in ordered:
                ordered.append(name)
    return ordered


def get_unified_server_info(profile: Literal["read-only", "full"]) -> dict[str, Any]:
    """Retourne les métadonnées du serveur MCP unifié."""
    allow_exec = profile == "full"
    return {
        "name": "myarchitec-mcp",
        "version": __version__,
        "profile": profile,
        "allow_exec": allow_exec,
        "permission_mode": "unified_full" if allow_exec else "unified_read_only",
        "implemented_tools": _unique_tools_list(),
        "planned_tools": [],
        "schema_version": "1.2",
    }


def create_unified_server(profile: Literal["read-only", "full"] = "read-only") -> MCPServer:
    """Construit le serveur MCP unifié selon le profil de sécurité demandé."""
    allow_exec = profile == "full"
    server = MCPServer(
        name="myarchitec-mcp",
        version=__version__,
        instructions=(
            "Serveur MCP unifié MyArchitec (inventaire, graphes, cartographie, "
            "heuristiques, preuves, QA Phase 8, génération DOCX/MD et outils isolés)."
        ),
    )

    @server.tool(
        name="server_info",
        description="Retourne le profil, le statut allow_exec et la liste complète des outils unifiés.",
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def server_info() -> dict[str, Any]:
        return get_unified_server_info(profile=profile)

    register_repo_tools(server, include_server_info=False)
    register_exec_tools(server, allow_exec=allow_exec, include_server_info=False)
    register_report_tools(server, allow_exec=allow_exec, include_server_info=False)
    register_resources_and_prompts(server)
    register_health_route(server, lambda: get_unified_server_info(profile=profile))
    return server


def main(argv: list[str] | None = None) -> None:
    """Parse `--profile` / `--allow-exec` et démarre le serveur MCP unifié."""
    parser = argparse.ArgumentParser(description="Serveur MCP unifié MyArchitec")
    parser.add_argument(
        "--profile",
        choices=["read-only", "full"],
        default="read-only",
        help="Profil d'autorisation : read-only (défaut) ou full (active --allow-exec).",
    )
    parser.add_argument(
        "--allow-exec",
        action="store_true",
        default=False,
        help="Alias pour --profile full.",
    )
    add_transport_args(parser)
    args = parser.parse_args(argv)
    profile: Literal["read-only", "full"] = "full" if args.allow_exec else args.profile
    server = create_unified_server(profile=profile)
    run_mcp_server(server, args)


if __name__ == "__main__":
    main()
