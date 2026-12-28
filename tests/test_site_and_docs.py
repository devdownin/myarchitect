"""Vérifie la cohérence du site statique GitHub Pages, des workflows YAML et de la documentation."""

from __future__ import annotations

import asyncio
from pathlib import Path
import re

import yaml

from myarchitec.unified_mcp.server import _unique_tools_list, create_unified_server

ROOT = Path(__file__).resolve().parents[1]


def test_static_site_files_and_pages_workflow() -> None:
    site_dir = ROOT / "site"
    for rel in ("index.html", "styles.css", "app.js", ".nojekyll"):
        assert (site_dir / rel).is_file(), f"Fichier site manquant : site/{rel}"

    static_wf = yaml.safe_load((ROOT / ".github" / "workflows" / "static.yml").read_text(encoding="utf-8"))
    upload_step = next(
        step
        for step in static_wf["jobs"]["deploy"]["steps"]
        if str(step.get("uses", "")).startswith("actions/upload-pages-artifact")
    )
    assert upload_step["with"]["path"] == "site"

    ci_wf = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    assert "docker-publish" in ci_wf["jobs"]


def test_site_catalog_matches_unified_mcp_server() -> None:
    srv = create_unified_server(profile="full")
    expected_tools = sorted(_unique_tools_list())
    expected_resources = len(asyncio.run(srv.list_resources()))
    expected_prompts = len(asyncio.run(srv.list_prompts()))

    app_js = (ROOT / "site" / "app.js").read_text(encoding="utf-8")
    tools_block = app_js.split("const MCP_TOOLS = [", 1)[1].split("];", 1)[0]
    listed_tools = sorted(re.findall(r'\{\s*name:\s*"([a-z_]+)"', tools_block))
    assert listed_tools == expected_tools

    res_block = app_js.split("const MCP_RESOURCES = [", 1)[1].split("];", 1)[0]
    listed_resources = re.findall(r'\{\s*uri:\s*"([^"]+)"', res_block)
    assert len(listed_resources) == expected_resources

    prompts_block = app_js.split("const MCP_PROMPTS = [", 1)[1].split("];", 1)[0]
    listed_prompts = re.findall(r'\{\s*name:\s*"([^"]+)"', prompts_block)
    assert len(listed_prompts) == expected_prompts

    index_html = (ROOT / "site" / "index.html").read_text(encoding="utf-8")
    assert f"{len(expected_tools)} outils MCP" in index_html
    assert f"{expected_resources} Resources" in index_html
    assert f"{expected_prompts} Prompts" in index_html


def test_markdown_relative_links_are_valid() -> None:
    link_re = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
    md_files = [
        ROOT / "README.md",
        ROOT / "README.fr.md",
        *sorted((ROOT / "docs").glob("*.md")),
        *sorted((ROOT / "skills").rglob("*.md")),
    ]
    missing: list[str] = []
    for md in md_files:
        text = md.read_text(encoding="utf-8")
        for match in link_re.finditer(text):
            target = match.group(1).strip().split("#")[0]
            if not target or target.startswith(("http://", "https://", "mailto:", "myarchitec://")):
                continue
            if not (md.parent / target).resolve().exists():
                missing.append(f"{md.relative_to(ROOT).as_posix()} -> {target}")
    assert not missing, "Liens Markdown cassés :\n" + "\n".join(missing)


def test_docker_commands_use_a_published_image() -> None:
    """``devdownin/myarchitect`` n'existe pas sur Docker Hub : sans registre, l'image est ``compagnonsdudev/myarchitect``."""
    root = Path(__file__).resolve().parent.parent
    for rel in ("docs/DOCKERHUB.md", "README.md", "README.fr.md", "site/index.html", "docs/integration-clients.md"):
        text = (root / rel).read_text(encoding="utf-8")
        assert not re.search(r"(?<![\w./-])devdownin/myarchitect:", text), rel
    assert "compagnonsdudev/myarchitect:latest" in (root / "docs" / "DOCKERHUB.md").read_text(encoding="utf-8")
