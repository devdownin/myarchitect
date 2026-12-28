"""Le README annonce les outils, Resources et Prompts des serveurs MCP : il doit dire ce qui existe.

Il a annoncé 33 outils quand il y en avait 35 ; ce test fait échouer la CI au lieu d'attendre un lecteur.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import re

from myarchitec.repo_mcp.server import IMPLEMENTED_TOOLS as REPO_TOOLS
from myarchitec.report_mcp.server import IMPLEMENTED_TOOLS as REPORT_TOOLS
from myarchitec.tools_mcp.server import IMPLEMENTED_TOOLS as EXEC_TOOLS
from myarchitec.unified_mcp.server import _unique_tools_list, create_unified_server

README_FILES = [
    p
    for p in (
        Path(__file__).resolve().parents[1] / "README.md",
        Path(__file__).resolve().parents[1] / "README.fr.md",
    )
    if p.is_file()
]


def _row(readme: Path, server: str) -> list[str]:
    line = next(ln for ln in readme.read_text(encoding="utf-8").splitlines() if ln.startswith(f"| **`{server}`**"))
    return [c.strip() for c in line.strip().strip("|").split(" | ")]


def _tools(cell: str) -> list[str]:
    return re.findall(r"`([a-z_]+)`", cell)


def test_le_readme_liste_les_outils_de_chaque_serveur() -> None:
    for readme in README_FILES:
        for server, implemented in (
            ("myarchitec-repo-mcp", REPO_TOOLS),
            ("myarchitec-tools-mcp", EXEC_TOOLS),
            ("myarchitec-report-mcp", REPORT_TOOLS),
        ):
            listed = _tools(_row(readme, server)[2])
            expected = ["server_info", *[t for t in implemented if t != "server_info"]]
            assert sorted(listed) == sorted(expected), (
                f"{readme.name} {server} : {sorted(set(listed) ^ set(expected))}"
            )
            assert len(listed) == len(set(listed)), f"{readme.name} {server} : outil listé deux fois"


def test_le_readme_compte_les_outils_resources_et_prompts_du_serveur_unifie() -> None:
    srv = create_unified_server(profile="full")
    tools = asyncio.run(srv.list_tools())
    assert sorted(t.name for t in tools) == sorted(_unique_tools_list())
    expected_counts = {
        "tools": len(_unique_tools_list()),
        "Resources": len(asyncio.run(srv.list_resources())),
        "Prompts": len(asyncio.run(srv.list_prompts())),
    }
    for readme in README_FILES:
        cell = _row(readme, "myarchitec-mcp")[2]
        # Indexé par libellé : par nombre, deux comptes égaux (12 Resources, 12 Prompts) se masquaient.
        counts = {
            ("tools" if label in ("outils uniques", "unique tools") else label): int(n)
            for n, label in re.findall(r"`(\d+)` (outils uniques|unique tools|Resources|Prompts)", cell)
        }
        assert counts == expected_counts, f"{readme.name}: {counts} != {expected_counts}"


def test_le_readme_compte_les_resources_et_prompts_partout_de_meme() -> None:
    srv = create_unified_server(profile="read-only")
    n_res, n_prompts = len(asyncio.run(srv.list_resources())), len(asyncio.run(srv.list_prompts()))
    for readme in README_FILES:
        text = readme.read_text(encoding="utf-8")
        assert set(map(int, re.findall(r"\*?\*?(\d+) Resources", text))) == {n_res}, readme.name
        assert set(map(int, re.findall(r"\*?\*?(\d+) Prompts", text))) == {n_prompts}, readme.name
