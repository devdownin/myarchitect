"""Serveur MCP `myarchitec-tools-mcp` (exécution isolée sur opt-in `--allow-exec`)."""

from __future__ import annotations

import argparse
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from myarchitec import __version__
from myarchitec.common.errors import AuditError
from myarchitec.common.mcp_transport import (
    add_transport_args,
    register_health_route,
    run_mcp_server,
)
from myarchitec.common.compact_results import compact_tool_results
from myarchitec.common.tool_errors import explain_tool_failures

from .arch_rules import execute_architecture_rules
from .runner import list_tools_status
from .static_analysis import execute_static_analysis

READ_ONLY_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)

ISOLATED_EXEC_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)

V1_ADAPTERS = [
    "gitleaks",
    "semgrep",
    "trivy",
    "ArchUnit",
    "NetArchTest",
    "syft",
    "osv-scanner",
    "hadolint",
    "trufflehog",
]
IMPLEMENTED_TOOLS = [
    "server_info",
    "list_available_tools",
    "run_static_analysis",
    "run_architecture_rules",
]


def get_server_info(allow_exec: bool) -> dict[str, Any]:
    """Retourne les métadonnées et le statut d'autorisation d'exécution."""
    return {
        "name": "myarchitec-tools-mcp",
        "version": __version__,
        "permission_mode": "isolated_exec",
        "allow_exec": allow_exec,
        "implemented_tools": IMPLEMENTED_TOOLS,
        "planned_tools": [],
        "v1_adapters": V1_ADAPTERS,
    }


def register_tools(
    server: MCPServer,
    allow_exec: bool = False,
    include_server_info: bool = True,
) -> None:
    """Enregistre les outils d'exécution isolée de `tools_mcp` sur une instance `MCPServer`."""
    if include_server_info:
        @server.tool(
            name="server_info",
            description="Retourne la version, le statut allow_exec et les adaptateurs V1 de tools_mcp.",
            annotations=READ_ONLY_ANNOTATIONS,
        )
        def server_info() -> dict[str, Any]:
            return get_server_info(allow_exec=allow_exec)

    @server.tool(
        name="list_available_tools",
        description=(
            "Détecte en lecture seule les binaires externes disponibles sur l'hôte "
            "(git, gitleaks, trufflehog, semgrep, trivy, osv-scanner, syft, hadolint, mvn, gradle, dotnet, mmdc, soffice)."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def list_available_tools() -> dict[str, Any]:
        return list_tools_status()

    @server.tool(
        name="run_static_analysis",
        description=(
            "Exécute en workspace isolé les analyseurs statiques et supply-chain "
            "(gitleaks, semgrep, trivy, osv-scanner, syft, hadolint, trufflehog ou 'all') "
            "et archive les sorties expurgées dans evidence/tools/."
        ),
        annotations=ISOLATED_EXEC_ANNOTATIONS,
    )
    def run_static_analysis(
        source_path: str,
        output_dir: str,
        tools: list[str] | None = None,
        ref: str | None = None,
        timeout_sec: int = 180,
        extra_excludes: list[str] | None = None,
    ) -> dict[str, Any]:
        try:
            return execute_static_analysis(
                source_path=source_path,
                output_dir=output_dir,
                tools=tuple(tools) if tools is not None else ("gitleaks", "semgrep", "trivy"),
                ref=ref,
                allow_exec=allow_exec,
                timeout_sec=timeout_sec,
                extra_excludes=extra_excludes or (),
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="run_architecture_rules",
        description=(
            "Évalue les règles statiques ARCH-001..004 et exécute ArchUnit (Java) / "
            "NetArchTest (.NET) en workspace isolé si allow_build=True."
        ),
        annotations=ISOLATED_EXEC_ANNOTATIONS,
    )
    def run_architecture_rules(
        source_path: str,
        output_dir: str,
        stack: Literal["auto", "java", "dotnet", "all"] = "auto",
        ref: str | None = None,
        allow_build: bool = False,
        timeout_sec: int = 300,
        extra_excludes: list[str] | None = None,
    ) -> dict[str, Any]:
        try:
            return execute_architecture_rules(
                source_path=source_path,
                output_dir=output_dir,
                stack=stack,
                ref=ref,
                allow_exec=allow_exec,
                allow_build=allow_build,
                timeout_sec=timeout_sec,
                extra_excludes=extra_excludes or (),
            )
        except AuditError as exc:
            return exc.to_dict()


def create_server(allow_exec: bool = False) -> MCPServer:
    """Construit l'instance `MCPServer` avec exécution isolée désactivée par défaut."""
    server = MCPServer(
        name="myarchitec-tools-mcp",
        version=__version__,
        instructions=(
            "Serveur MCP d'exécution isolée pour outils d'analyse statique et règles "
            "d'architecture. L'exécution est désactivée par défaut sans --allow-exec."
        ),
    )
    register_tools(server, allow_exec=allow_exec, include_server_info=True)
    explain_tool_failures(server)
    compact_tool_results(server)
    register_health_route(server, lambda: get_server_info(allow_exec=allow_exec))
    return server


def main(argv: list[str] | None = None) -> None:
    """Parse `--allow-exec` (défaut False) et démarre le serveur MCP."""
    parser = argparse.ArgumentParser(description="Serveur MCP myarchitec-tools-mcp")
    parser.add_argument(
        "--allow-exec",
        action="store_true",
        default=False,
        help="Autorise l'exécution isolée des outils externes approuvés.",
    )
    add_transport_args(parser)
    args = parser.parse_args(argv)
    server = create_server(allow_exec=args.allow_exec)
    run_mcp_server(server, args)


if __name__ == "__main__":
    main()
