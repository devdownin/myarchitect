"""Résultats d'outils MCP sans indentation.

Le SDK MCP met en forme le texte d'un résultat avec deux espaces par niveau. Personne ne lit cette
mise en page : elle occupe la fenêtre du modèle, et fait dépasser plus tôt le plafond au-delà duquel
l'agent coupe un résultat. Le contenu ne change pas, seuls les blancs disparaissent.
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.utilities.func_metadata import FuncMetadata
from mcp.types import CallToolResult, TextContent
import pydantic_core


class _CompactMetadata(FuncMetadata):
    def convert_result(self, result: Any) -> Any:
        converted = super().convert_result(result)
        # Une liste devient un bloc par élément, un texte est rendu tel quel : seul un objet est réécrit.
        if isinstance(converted, CallToolResult) and isinstance(result, dict):
            text = pydantic_core.to_json(result, fallback=str).decode()
            return converted.model_copy(update={"content": [TextContent(type="text", text=text)]})
        return converted


def compact_tool_results(server: MCPServer) -> None:
    """À appeler une fois tous les outils enregistrés."""
    for tool in getattr(getattr(server, "_tool_manager", None), "_tools", {}).values():
        metadata = tool.fn_metadata
        tool.fn_metadata = _CompactMetadata(**{name: getattr(metadata, name) for name in type(metadata).model_fields})
