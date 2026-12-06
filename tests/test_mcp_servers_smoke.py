"""Tests smoke des serveurs MCP (séparés et unifié `myarchitec-mcp`)."""

from __future__ import annotations

import asyncio
import subprocess
import sys

from myarchitec.repo_mcp.server import (
    IMPLEMENTED_TOOLS as REPO_TOOLS,
    create_server as create_repo_server,
    get_server_info as repo_info,
)
from myarchitec.report_mcp.server import (
    IMPLEMENTED_TOOLS as REPORT_TOOLS,
    create_server as create_report_server,
    get_server_info as report_info,
)
from myarchitec.tools_mcp.server import (
    IMPLEMENTED_TOOLS as TOOLS_LIST,
    create_server as create_tools_server,
    get_server_info as tools_info,
)
from myarchitec.unified_mcp.server import create_unified_server, get_unified_server_info


def test_mcp_servers_expose_expected_tools_and_modes() -> None:
    repo_srv = create_repo_server()
    tools_srv_default = create_tools_server()
    tools_srv_exec = create_tools_server(allow_exec=True)
    report_srv = create_report_server()
    unified_ro = create_unified_server(profile="read-only")
    unified_full = create_unified_server(profile="full")

    repo_listed = [t.name for t in asyncio.run(repo_srv.list_tools())]
    assert repo_listed == REPO_TOOLS

    report_listed = [t.name for t in asyncio.run(report_srv.list_tools())]
    assert report_listed == REPORT_TOOLS

    for srv in (tools_srv_default, tools_srv_exec):
        tools = asyncio.run(srv.list_tools())
        assert [t.name for t in tools] == TOOLS_LIST
        assert tools[0].annotations is not None
        assert tools[0].annotations.read_only_hint is True

    unified_ro_names = {t.name for t in asyncio.run(unified_ro.list_tools())}
    unified_full_names = {t.name for t in asyncio.run(unified_full.list_tools())}
    expected_all = set(REPO_TOOLS) | set(TOOLS_LIST) | set(REPORT_TOOLS)
    assert unified_ro_names == expected_all
    assert unified_full_names == expected_all

    assert repo_info()["permission_mode"] == "read_only"
    assert report_info()["permission_mode"] == "state_write_output_only"
    assert tools_info(allow_exec=False)["allow_exec"] is False
    assert tools_info(allow_exec=True)["allow_exec"] is True
    assert get_unified_server_info("read-only")["allow_exec"] is False
    assert get_unified_server_info("full")["allow_exec"] is True

    repo_res = asyncio.run(repo_srv.call_tool("server_info", {}))
    assert repo_res.is_error is False
    assert repo_res.structured_content["name"] == "myarchitec-repo-mcp"
    assert repo_res.structured_content["planned_tools"] == []

    tools_res = asyncio.run(tools_srv_default.call_tool("server_info", {}))
    assert tools_res.is_error is False
    assert tools_res.structured_content["allow_exec"] is False
    assert tools_res.structured_content["planned_tools"] == []
    assert "gitleaks" in tools_res.structured_content["v1_adapters"]

    report_res = asyncio.run(report_srv.call_tool("server_info", {}))
    assert report_res.is_error is False
    assert report_res.structured_content["schema_version"] == "1.2"
    assert report_res.structured_content["planned_tools"] == []

    uni_res = asyncio.run(unified_ro.call_tool("server_info", {}))
    assert uni_res.is_error is False
    assert uni_res.structured_content["name"] == "myarchitec-mcp"
    assert uni_res.structured_content["profile"] == "read-only"


def test_standalone_module_imports_have_no_circular_dependency() -> None:
    """Chaque point d'entrée doit pouvoir être importé isolément sans ImportError circulaire."""
    entrypoints = (
        "myarchitec.cli",
        "myarchitec.repo_mcp.server",
        "myarchitec.tools_mcp.server",
        "myarchitec.report_mcp.server",
        "myarchitec.unified_mcp.server",
    )
    for mod in entrypoints:
        proc = subprocess.run(
            [sys.executable, "-c", f"import {mod}"],
            check=False,
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, f"Échec import isolé `{mod}`:\n{proc.stderr}"
