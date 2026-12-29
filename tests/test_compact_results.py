"""Le texte d'un résultat d'outil ne porte aucune mise en page."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent
import pytest

from myarchitec.common.compact_results import compact_tool_results
from myarchitec.repo_mcp.server import create_server as create_repo_server
from myarchitec.report_mcp.server import create_server as create_report_server
from myarchitec.tools_mcp.server import create_server as create_tools_server
from myarchitec.unified_mcp.server import create_unified_server


def _call(server: MCPServer, tool: str) -> CallToolResult:
    result = asyncio.run(server.call_tool(tool, {}))
    assert isinstance(result, CallToolResult)
    return result


def _texts(result: CallToolResult) -> list[str]:
    return [block.text for block in result.content if isinstance(block, TextContent)]


@pytest.mark.parametrize(
    "create", [create_unified_server, create_repo_server, create_report_server, create_tools_server]
)
def test_every_server_answers_without_indentation(create: Any) -> None:
    result = _call(create(), "server_info")
    (text,) = _texts(result)
    assert "\n" not in text
    assert json.loads(text) == result.structured_content


def test_only_the_layout_changes() -> None:
    server = MCPServer(name="essai")

    @server.tool(name="objet")
    def objet() -> dict[str, Any]:
        return {"titre": "Évolution\n  en deux lignes", "vide": None, "liste": [1, {"a": True}]}

    @server.tool(name="liste")
    def liste() -> list[str]:
        return ["a", "b"]

    before = {name: _call(server, name) for name in ("objet", "liste")}
    compact_tool_results(server)
    after = {name: _call(server, name) for name in ("objet", "liste")}

    assert json.loads(_texts(after["objet"])[0]) == json.loads(_texts(before["objet"])[0])
    assert "Évolution" in _texts(after["objet"])[0]
    assert after["objet"].structured_content == before["objet"].structured_content
    assert after["liste"] == before["liste"]
