"""Un outil MCP qui échoue sur un fichier dit pourquoi à l'agent."""

from __future__ import annotations

import asyncio
from pathlib import Path
import shutil

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
import pytest
import yaml

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.tool_errors import describe_os_error, explain_tool_failures
from myarchitec.unified_mcp.server import create_unified_server

ROOT = Path(__file__).resolve().parents[1]


def _message(server: MCPServer, tool: str, arguments: dict[str, object] | None = None) -> str:
    with pytest.raises(ToolError) as caught:
        asyncio.run(server.call_tool(tool, arguments or {}))
    return str(caught.value)


def test_unwritable_output_names_the_folder_and_the_remedy() -> None:
    server = MCPServer(name="essai")

    @server.tool(name="ecrire")
    def ecrire() -> dict[str, str]:
        raise PermissionError(13, "Permission denied", "/audit-output/evidence")

    explain_tool_failures(server)
    message = _message(server, "ecrire")
    assert "/audit-output/evidence" in message
    assert "droit d'écrire" in message


def test_business_errors_are_told_and_other_crashes_stay_silent() -> None:
    server = MCPServer(name="essai")

    @server.tool(name="metier")
    async def metier() -> dict[str, str]:
        raise AuditError(ErrorCode.INVALID_INPUT, "Référentiel inconnu")

    @server.tool(name="plantage")
    def plantage() -> dict[str, str]:
        raise RuntimeError("detail-interne")

    explain_tool_failures(server)
    assert "INVALID_INPUT : Référentiel inconnu" in _message(server, "metier")
    assert "detail-interne" not in _message(server, "plantage")


def test_partial_copy_is_counted_without_listing_every_file() -> None:
    text = describe_os_error(shutil.Error([("/src/a", "/tmp/x", "refus"), ("/src/b", "/tmp/y", "refus")]))
    assert "2 élément(s)" in text
    assert "/src/a" in text
    assert "/src/b" not in text


def test_a_unified_tool_explains_its_failure(tmp_path: Path) -> None:
    blocker = tmp_path / "fichier"
    blocker.write_text("x", encoding="utf-8")
    source = tmp_path / "src"
    source.mkdir()
    (source / "a.py").write_text("x = 1\n", encoding="utf-8")
    message = _message(
        create_unified_server(),
        "generate_daa",
        {"source_path": str(source), "output_dir": str(blocker / "sortie")},
    )
    assert str(blocker) in message


@pytest.mark.parametrize(
    ("name", "consumers"),
    [
        ("docker-compose.kex-anharness.yml", ("myarchitec-mcp", "myarchitec-pre-audit")),
        ("docker-compose.audit.yml", ("myarchitec-pre-audit",)),
    ],
)
def test_compose_gives_the_output_folder_to_the_auditor_first(name: str, consumers: tuple[str, ...]) -> None:
    services = yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))["services"]
    assert "chown auditor:" in services["myarchitec-output"]["command"][0]
    for consumer in consumers:
        waited = services[consumer]["depends_on"]["myarchitec-output"]
        assert waited["condition"] == "service_completed_successfully"


def test_kex_workspace_is_written_in_its_persistent_volume() -> None:
    services = yaml.safe_load((ROOT / "docker-compose.kex-anharness.yml").read_text(encoding="utf-8"))["services"]
    kex = services["kex-anharness"]
    assert kex["environment"]["KEX_AGENT_WORKSPACE_STORAGE_DIRECTORY"].startswith("/var/lib/kex/")
    assert "kex_agent_state:/var/lib/kex" in kex["volumes"]


def test_audit_compose_is_offline_unless_the_online_overlay_is_added() -> None:
    audit = yaml.safe_load((ROOT / "docker-compose.audit.yml").read_text(encoding="utf-8"))["services"]
    online = yaml.safe_load((ROOT / "compose" / "audit-online.yml").read_text(encoding="utf-8"))["services"]
    assert audit["myarchitec-pre-audit"]["network_mode"] == "none"
    # Racine en lecture seule : sans HOME inscriptible, semgrep s'arrête avant même de chercher ses règles.
    assert online == {"myarchitec-pre-audit": {"network_mode": "bridge", "environment": {"HOME": "/tmp"}}}
    for service in audit.values():
        assert "${AUDIT_OUTPUT_DIR:-./audit-output}:/audit-output" in service["volumes"]
