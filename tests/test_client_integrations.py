"""Tests d'intégration CLI & Studio pour Gemini, Claude, ChatGPT et Codex."""

from __future__ import annotations

import json
from pathlib import Path
import tomllib

from starlette.testclient import TestClient

from myarchitec.cli import main as cli_main, run_setup
from myarchitec.common.client_integrations import (
    CHATGPT_INSTRUCTIONS_MAX_CHARS,
    build_agent_instructions_markdown,
    resolve_user_config_path,
)
from myarchitec.common.redaction import contains_unredacted_secret
from myarchitec.web_ui import create_studio_app


def test_setup_gemini_merges_settings_skills_instructions_and_http(tmp_path: Path) -> None:
    proj = tmp_path / "gemini-proj"
    (proj / ".gemini").mkdir(parents=True)
    (proj / ".gemini" / "settings.json").write_text(
        json.dumps({"theme": "GitHub Dark", "mcpServers": {"other": {"command": "node"}}}),
        encoding="utf-8",
    )

    res = run_setup(
        client="gemini",
        mode="unified",
        profile="read-only",
        target_dir=proj,
        write_instructions=True,
    )
    assert res["client"] == "gemini"
    assert res["transport"] == "stdio"
    assert res["instructions_action"] == "written"

    settings = json.loads((proj / ".gemini" / "settings.json").read_text(encoding="utf-8"))
    assert settings["theme"] == "GitHub Dark"
    assert "other" in settings["mcpServers"]
    assert "myarchitec" in settings["mcpServers"]
    assert (proj / ".gemini" / "skills" / "software-architecture-audit" / "SKILL.md").is_file()
    assert (proj / ".gemini" / "skills" / "software-specification-discovery" / "SKILL.md").is_file()
    gemini_md = (proj / "GEMINI.md").read_text(encoding="utf-8")
    assert "<!-- myarchitec:start -->" in gemini_md
    assert "bootstrap_audit" in gemini_md

    # Mode HTTP : Gemini utilise `httpUrl` + Bearer env placeholder
    res_http = run_setup(
        client="gemini",
        target_dir=proj,
        transport="http",
        http_url="http://127.0.0.1:8090/mcp",
    )
    settings_http = json.loads((proj / ".gemini" / "settings.json").read_text(encoding="utf-8"))
    assert settings_http["mcpServers"]["myarchitec"]["httpUrl"] == "http://127.0.0.1:8090/mcp"
    assert res_http["transport"] == "http"


def test_setup_claude_and_claude_desktop_project_and_user_paths(tmp_path: Path) -> None:
    home = tmp_path / "home"
    win_p = resolve_user_config_path(
        "claude-desktop",
        platform="win32",
        env={"APPDATA": str(tmp_path / "AppData" / "Roaming")},
        home=home,
    )
    assert win_p == tmp_path / "AppData" / "Roaming" / "Claude" / "claude_desktop_config.json"

    mac_p = resolve_user_config_path("claude-desktop", platform="darwin", env={}, home=home)
    assert mac_p == home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"

    lin_p = resolve_user_config_path("claude-desktop", platform="linux", env={}, home=home)
    assert lin_p == home / ".config" / "Claude" / "claude_desktop_config.json"

    assert resolve_user_config_path("gemini", home=home) == home / ".gemini" / "settings.json"
    assert resolve_user_config_path("codex", home=home) == home / ".codex" / "config.toml"

    proj = tmp_path / "claude-proj"
    proj.mkdir()
    (proj / "CLAUDE.md").write_text("# Règles projet\n", encoding="utf-8")
    r1 = run_setup(client="claude", target_dir=proj, write_instructions=True)
    r2 = run_setup(client="claude", target_dir=proj, write_instructions=True)
    assert r1["instructions_action"] == "updated"
    assert r2["instructions_action"] == "updated"
    claude_md = (proj / "CLAUDE.md").read_text(encoding="utf-8")
    assert "# Règles projet" in claude_md
    assert claude_md.count("<!-- myarchitec:start -->") == 1


def test_setup_codex_generates_valid_merged_toml_and_agents_md(tmp_path: Path) -> None:
    proj = tmp_path / "codex-proj"
    (proj / ".codex").mkdir(parents=True)
    (proj / ".codex" / "config.toml").write_text('model = "gpt-5"\n', encoding="utf-8")

    res = run_setup(client="codex", target_dir=proj, write_instructions=True)
    assert res["config_path"].endswith("config.toml")
    raw_toml = (proj / ".codex" / "config.toml").read_text(encoding="utf-8")
    parsed = tomllib.loads(raw_toml)
    assert parsed["model"] == "gpt-5"
    assert "myarchitec" in parsed["mcp_servers"]
    assert parsed["mcp_servers"]["myarchitec"]["env"]["PYTHONUTF8"] == "1"

    # Idempotence sur ré-exécution
    run_setup(client="codex", target_dir=proj, write_instructions=True)
    raw_toml_2 = (proj / ".codex" / "config.toml").read_text(encoding="utf-8")
    assert raw_toml_2.count("# BEGIN MYARCHITEC MCP") == 1
    assert tomllib.loads(raw_toml_2)["model"] == "gpt-5"
    assert (proj / "AGENTS.md").is_file()
    assert (proj / ".agents" / "skills" / "software-architecture-audit" / "SKILL.md").is_file()


def test_setup_chatgpt_generates_http_bundle_and_bounded_instructions(tmp_path: Path) -> None:
    proj = tmp_path / "chatgpt-proj"
    proj.mkdir()
    res = run_setup(
        client="chatgpt",
        target_dir=proj,
        http_url="https://demo.example.com/mcp",
    )
    assert res["transport"] == "http"
    bundle = json.loads((proj / ".chatgpt" / "chatgpt-mcp.json").read_text(encoding="utf-8"))
    assert bundle["mcp_server"]["transport"] == "streamable-http"
    assert bundle["mcp_server"]["url"] == "https://demo.example.com/mcp"
    assert contains_unredacted_secret(json.dumps(bundle)) == []

    instr_path = proj / ".chatgpt" / "chatgpt-instructions.md"
    assert instr_path.is_file()
    instr_text = instr_path.read_text(encoding="utf-8")
    assert len(instr_text) <= CHATGPT_INSTRUCTIONS_MAX_CHARS
    assert "discover_topology" in instr_text
    assert "bootstrap_audit" in instr_text


def test_setup_all_clients_in_one_command_and_cli(tmp_path: Path, capsys) -> None:
    proj = tmp_path / "all-proj"
    proj.mkdir()
    rc = cli_main(
        [
            "setup",
            "--client",
            "all",
            "--write-instructions",
            "--target-dir",
            str(proj),
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["client"] == "all"
    assert payload["installed_clients"] == ["claude", "gemini", "antigravity", "codex", "chatgpt"]
    assert (proj / ".mcp.json").is_file()
    assert (proj / ".gemini" / "settings.json").is_file()
    assert (proj / ".codex" / "config.toml").is_file()
    assert (proj / ".chatgpt" / "chatgpt-mcp.json").is_file()
    assert (proj / "CLAUDE.md").is_file()
    assert (proj / "GEMINI.md").is_file()
    assert (proj / "AGENTS.md").is_file()
    assert (proj / ".chatgpt" / "chatgpt-instructions.md").is_file()


def test_studio_integrations_endpoint_and_tab(tmp_path: Path) -> None:
    app = create_studio_app(reports_dir=tmp_path / "audit-output", allow_exec=False)
    client = TestClient(app)

    home_resp = client.get("/")
    assert home_resp.status_code == 200
    assert "panelIntegrations" in home_resp.text
    assert "Connecter IA" in home_resp.text

    api_resp = client.get("/api/integrations?profile=read-only")
    assert api_resp.status_code == 200
    data = api_resp.json()
    assert {"gemini", "claude", "chatgpt", "codex"} <= set(data.keys())
    assert data["chatgpt"]["instructions_chars"] <= CHATGPT_INSTRUCTIONS_MAX_CHARS
    assert contains_unredacted_secret(json.dumps(data)) == []


def test_setup_antigravity_uses_the_folders_it_reads(tmp_path: Path) -> None:
    res = run_setup(client="antigravity", target_dir=tmp_path, write_instructions=True)
    config = json.loads((tmp_path / ".agents" / "mcp_config.json").read_text(encoding="utf-8"))
    assert "command" in config["mcpServers"]["myarchitec"] and "project-dossiers" in res["installed_skills"]
    assert (tmp_path / ".agents" / "skills" / "project-dossiers" / "SKILL.md").is_file() and not (tmp_path / ".gemini").exists()
    run_setup(client="antigravity", target_dir=tmp_path, transport="http", http_url="http://127.0.0.1:8090/mcp")
    config = json.loads((tmp_path / ".agents" / "mcp_config.json").read_text(encoding="utf-8"))
    assert config["mcpServers"]["myarchitec"]["serverUrl"] == "http://127.0.0.1:8090/mcp"
    assert resolve_user_config_path("antigravity", home=tmp_path) == tmp_path / ".gemini" / "config" / "mcp_config.json"


def test_every_client_is_told_to_read_before_generating() -> None:
    for client in ("antigravity", "gemini", "claude", "codex", "chatgpt"):
        text = build_agent_instructions_markdown(client)
        assert text.index("`get_reading_plan(") < text.index("`record_code_notes(") < text.index("`generate_dat(")
        assert len(text) <= CHATGPT_INSTRUCTIONS_MAX_CHARS and "Consolide le dossier" in text, "non tronqué"
