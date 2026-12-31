"""Aides d'intégration multi-clients IA (Gemini, Claude, ChatGPT, Codex, Argos Supervisor)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
import tomllib
from typing import Any, Literal

ClientName = Literal[
    "generic",
    "claude",
    "claude-desktop",
    "gemini",
    "antigravity",
    "codex",
    "chatgpt",
    "kex-anharness",
    "all",
]
ScopeName = Literal["project", "user"]
TransportName = Literal["stdio", "http"]

CHATGPT_INSTRUCTIONS_MAX_CHARS = 8000

TOML_BEGIN_MARKER = "# BEGIN MYARCHITEC MCP"
TOML_END_MARKER = "# END MYARCHITEC MCP"
MD_BEGIN_MARKER = "<!-- myarchitec:start -->"
MD_END_MARKER = "<!-- myarchitec:end -->"


def resolve_user_config_path(
    client: str,
    *,
    platform: str | None = None,
    env: dict[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Retourne le chemin de configuration utilisateur standard pour le client ciblé."""
    plat = platform or sys.platform
    env_map = env if env is not None else dict(os.environ)
    user_home = home or Path.home()

    if client == "claude":
        return user_home / ".claude.json"
    if client == "claude-desktop":
        if plat.startswith("win"):
            appdata = env_map.get("APPDATA")
            base = Path(appdata) if appdata else (user_home / "AppData" / "Roaming")
            return base / "Claude" / "claude_desktop_config.json"
        if plat == "darwin":
            return user_home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
        xdg = env_map.get("XDG_CONFIG_HOME")
        base = Path(xdg) if xdg else (user_home / ".config")
        return base / "Claude" / "claude_desktop_config.json"
    if client == "gemini":
        return user_home / ".gemini" / "settings.json"
    if client == "antigravity":
        return user_home / ".gemini" / "config" / "mcp_config.json"
    if client == "codex":
        return user_home / ".codex" / "config.toml"
    if client == "chatgpt":
        return user_home / ".chatgpt" / "chatgpt-mcp.json"
    return user_home / ".config" / "myarchitec" / "mcp_config.json"


def build_mcp_servers_config(
    mode: Literal["unified", "split"] = "unified",
    profile: Literal["read-only", "full"] = "read-only",
    python_executable: str | None = None,
    *,
    transport: TransportName = "stdio",
    http_url: str = "http://127.0.0.1:8090/mcp",
    client: str = "generic",
) -> dict[str, Any]:
    """Construit le bloc `mcpServers` adapté au client et au transport demandés."""
    if transport == "http":
        headers = {"Authorization": "Bearer ${MYARCHITEC_MCP_AUTH_TOKEN}"}
        if client == "gemini":
            return {
                "myarchitec": {
                    "httpUrl": http_url,
                    "headers": headers,
                }
            }
        if client == "antigravity":
            return {"myarchitec": {"serverUrl": http_url, "headers": headers}}
        if client in ("claude", "claude-desktop"):
            return {
                "myarchitec": {
                    "type": "http",
                    "url": http_url,
                    "headers": headers,
                }
            }
        return {
            "myarchitec": {
                "transport": "streamable-http",
                "url": http_url,
                "headers": headers,
            }
        }

    py_cmd = Path(python_executable or sys.executable).as_posix()
    env = {"PYTHONUTF8": "1"}

    if mode == "unified":
        args = ["-m", "myarchitec.unified_mcp", "--profile", profile]
        return {
            "myarchitec": {
                "command": py_cmd,
                "args": args,
                "env": env,
            }
        }

    tools_args = ["-m", "myarchitec.tools_mcp"]
    if profile == "full":
        tools_args.append("--allow-exec")
    return {
        "myarchitec-repo": {
            "command": py_cmd,
            "args": ["-m", "myarchitec.repo_mcp"],
            "env": env,
        },
        "myarchitec-tools": {
            "command": py_cmd,
            "args": tools_args,
            "env": env,
        },
        "myarchitec-report": {
            "command": py_cmd,
            "args": ["-m", "myarchitec.report_mcp"],
            "env": env,
        },
    }


def render_codex_toml_block(
    servers_block: dict[str, Any],
    *,
    transport: TransportName = "stdio",
) -> str:
    """Rend un bloc TOML valide et idempotent pour `.codex/config.toml`."""
    lines: list[str] = [TOML_BEGIN_MARKER]
    for name, cfg in servers_block.items():
        if not isinstance(cfg, dict):
            continue
        lines.append(f"[mcp_servers.{name}]")
        if transport == "http" or "url" in cfg:
            lines.append(f"url = {json.dumps(str(cfg.get('url', 'http://127.0.0.1:8090/mcp')))}")
            lines.append('bearer_token_env_var = "MYARCHITEC_MCP_AUTH_TOKEN"')
        else:
            lines.append(f"command = {json.dumps(str(cfg.get('command', sys.executable)))}")
            raw_args = cfg.get("args") or []
            args_toml = ", ".join(json.dumps(str(a)) for a in raw_args)
            lines.append(f"args = [{args_toml}]")
            env_map = cfg.get("env")
            if isinstance(env_map, dict) and env_map:
                lines.append("")
                lines.append(f"[mcp_servers.{name}.env]")
                for env_k, env_v in env_map.items():
                    lines.append(f"{env_k} = {json.dumps(str(env_v))}")
        lines.append("")
    lines.append(TOML_END_MARKER)
    return "\n".join(lines).rstrip() + "\n"


def merge_codex_toml(
    existing_text: str,
    servers_block: dict[str, Any],
    *,
    transport: TransportName = "stdio",
) -> str:
    """Fusionne de manière idempotente le bloc Argos Architect dans un `config.toml` Codex."""
    block = render_codex_toml_block(servers_block, transport=transport).rstrip()
    pattern = re.compile(
        re.escape(TOML_BEGIN_MARKER) + r".*?" + re.escape(TOML_END_MARKER),
        re.DOTALL,
    )
    if pattern.search(existing_text):
        merged = pattern.sub(lambda _m: block, existing_text, count=1)
        merged = merged.rstrip() + "\n"
    elif existing_text.strip():
        merged = existing_text.rstrip() + "\n\n" + block + "\n"
    else:
        merged = block + "\n"

    tomllib.loads(merged)
    return merged


def build_agent_instructions_markdown(
    client: str,
    skills: Literal["all", "audit", "specs"] = "all",
) -> str:
    """Génère les instructions agent prêtes pour Gemini, Claude, Codex et ChatGPT (<= 8 000 car.)."""
    label_map = {
        "gemini": "Gemini (Gemini CLI / Antigravity)",
        "antigravity": "Gemini (Gemini CLI / Antigravity)",
        "claude": "Claude (Claude Code / Claude Desktop / Claude Projects)",
        "claude-desktop": "Claude Desktop / Claude Projects",
        "codex": "OpenAI Codex CLI",
        "chatgpt": "ChatGPT (Streamable HTTP / Custom GPT / Projets ChatGPT)",
        "kex-anharness": "Argos Supervisor",
        "generic": "Agent MCP Argos Architect",
    }
    target_label = label_map.get(client, "Agent MCP Argos Architect")

    sections: list[str] = [
        f"# Argos Architect — Instructions d'intégration ({target_label})",
        "",
        "## Règles impératives de sécurité et de preuve",
        "- **Lecture seule sur la cible** : ne jamais modifier le dépôt ou dossier analysé ; écrire uniquement dans `./audit-output/`.",
        "- **Preuves obligatoires** : chaque constat, exigence, `FEAT-*`, `UC-*` ou `RG-*` cite au moins une preuve `chemin/relatif:debut-fin`. Ne jamais marquer `CONFORME` sans preuve vérifiée.",
        "- **Zéro secret en clair** : ne jamais exposer de secret réel dans les réponses, fichiers JSON, Markdown ou Word.",
        "- **Contre-vérification contextuelle** : avant tout constat `critical` ou `high`, exécuter `analyze_context_signals` pour vérifier les ADR et mécanismes transverses (sécurité, gestion d'erreurs, résilience, migrations).",
    ]

    if skills in ("all", "audit"):
        sections.extend(
            [
                "",
                "## Parcours 1 — Audit d'architecture logicielle",
                "1. Lire la ressource MCP `myarchitec://skill/software-architecture-audit` (et `myarchitec://referential/packs` si besoin).",
                "2. Appeler `bootstrap_audit(source_path, output_dir=\"./audit-output\")` pour exécuter inventaire/EOL, graphe de dépendances/cycles, cartographie, heuristiques, AST `tree-sitter`, hotspots et signaux de contexte.",
                "3. Lire le code autour de chaque indice, enregistrer les preuves (`record_audit_evidence`), qualifier les constats (`upsert_finding`) et évaluer les exigences (`set_compliance_status`).",
                "4. Formaliser les risques (`upsert_risk`) et le plan P0–P3 (`upsert_remediation_action`).",
                "5. Valider avec `validate_audit_results(rewrite_summary=True)` puis `False` jusqu'à `valid == true`, puis livrer avec `generate_audit_report(formats=[\"docx\", \"md\", \"html\"])`.",
            ]
        )

    if skills in ("all", "specs"):
        sections.extend(
            [
                "",
                "## Parcours 2 — Découverte des spécifications (01 / 02 / 03)",
                "1. Lire `myarchitec://skill/software-specification-discovery`.",
                "2. Appeler `discover_topology(source_path)` puis `extract_spec_surfaces(source_path)`.",
                "3. Rédiger `01-project-overview.md`, `02-functional-specifications.md` et `03-technical-specifications.md` dans `./audit-output/specs/`.",
                "4. Valider et rendre avec `validate_and_render_specs(..., verify_references=True, generate_docx=True)` (et `export_spec_artifacts` / `build_project_dossier` si un audit existe).",
            ]
        )

    if skills == "all":
        sections.extend(
            [
                "",
                "## Parcours 3 — Dossiers d'architecture et d'exploitation (DAA, DAT, DEX)",
                "Générer un dossier sans avoir lu le code ne donne qu'un inventaire. Dans cet ordre :",
                "1. `get_reading_plan(source_path, output_dir=\"./audit-output\")` : les passages à lire, et dans `what_to_explain` ce qu'il faut en dire.",
                "2. `read_source_slice` pour chaque entrée de `read_once` ; `find_callers` pour suivre un appel, `search_code` pour un texte.",
                "3. `record_code_notes(source_path, output_dir=\"./audit-output\", notes=[...], reader=\"<modèle>\")` : `quote` copié mot pour mot, `to_cover` reporté dans `covers`. Corriger chaque refus.",
                "4. Reprendre au point 1 tant que `remaining` n'est pas à 0. Ne pas s'arrêter à la première page du plan.",
                "5. `get_story_brief`, puis `record_application_story`.",
                "6. `generate_dat(source_path, output_dir=\"./audit-output/dat\")`, de même `generate_daa` et `generate_dex`. Si la réponse porte `next_step`, le suivre avant de rendre le dossier.",
            ]
        )

    sections.extend(
        [
            "",
            "## Exemples de prompts prêts à l'emploi",
            '- *"Lance un audit d\'architecture complet en lecture seule sur `.` avec Argos Architect et génère le dossier dans `./audit-output/`."*',
            '- *"Découvre la topologie et génère les spécifications fonctionnelles et techniques `01`/`02`/`03` de `.` dans `./audit-output/specs/`."*',
            '- *"Lis tout le code de `.` avec le plan de lecture d\'Argos Architect, enregistre tes lectures, puis génère le DAT dans `./audit-output/dat`."*',
            '- *"Consolide le dossier Word unifié + portail HTML avec `build_project_dossier`."*',
        ]
    )

    body = "\n".join(sections).strip()
    if len(body) > CHATGPT_INSTRUCTIONS_MAX_CHARS:
        body = body[: CHATGPT_INSTRUCTIONS_MAX_CHARS - 1].rstrip() + "\n"
    return body


def merge_instructions_file(
    path: Path,
    markdown_body: str,
    *,
    dry_run: bool = False,
) -> str:
    """Écrit ou met à jour de façon idempotente la section Argos Architect dans un fichier Markdown."""
    wrapped = f"{MD_BEGIN_MARKER}\n{markdown_body.strip()}\n{MD_END_MARKER}"
    existed = path.is_file()
    existing = path.read_text(encoding="utf-8") if existed else ""

    pattern = re.compile(
        re.escape(MD_BEGIN_MARKER) + r".*?" + re.escape(MD_END_MARKER),
        re.DOTALL,
    )
    if pattern.search(existing):
        final_text = pattern.sub(lambda _m: wrapped, existing, count=1).rstrip() + "\n"
        action = "would_update" if dry_run else "updated"
    elif existing.strip():
        final_text = existing.rstrip() + "\n\n" + wrapped + "\n"
        action = "would_update" if dry_run else "updated"
    else:
        final_text = wrapped + "\n"
        action = "would_write" if dry_run else "written"

    if not dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(final_text, encoding="utf-8")
    return action


def build_chatgpt_bundle_config(
    profile: Literal["read-only", "full"] = "read-only",
    http_url: str = "http://127.0.0.1:8090/mcp",
    python_executable: str | None = None,
) -> dict[str, Any]:
    """Construit le bundle JSON d'intégration ChatGPT (Streamable HTTP + instructions Custom GPT)."""
    py_cmd = Path(python_executable or sys.executable).as_posix()
    start_cmd = (
        f"{py_cmd} -m myarchitec.unified_mcp --profile {profile} "
        "--transport streamable-http --host 127.0.0.1 --port 8090 --path /mcp "
        "--serve-reports ./audit-output"
    )
    return {
        "mcp_server": {
            "name": "myarchitec",
            "transport": "streamable-http",
            "url": http_url,
            "auth_header": "Authorization: Bearer ${MYARCHITEC_MCP_AUTH_TOKEN}",
        },
        "start_command": start_cmd,
        "https_tunnel_hint": (
            "Pour ChatGPT Web (Mode Développeur / Apps MCP), exposer l'URL locale en HTTPS "
            "avec un jeton MYARCHITEC_MCP_AUTH_TOKEN (ex: cloudflared tunnel --url http://127.0.0.1:8090 "
            "ou ngrok http 8090)."
        ),
        "instructions_file": "chatgpt-instructions.md",
        "instructions_max_chars": CHATGPT_INSTRUCTIONS_MAX_CHARS,
    }


def build_kex_snippet(profile: Literal["read-only", "full"] = "read-only") -> dict[str, Any]:
    """Fiche Argos Supervisor : une pile à démarrer puis à vérifier, pas un fichier de configuration à écrire."""
    return {
        "title": "Argos Supervisor (agent gouverné)",
        "config_file": "docker-compose.kex-anharness.yml",
        "hint": (
            "Argos Supervisor démarre avec Argos Architect déjà raccordé. Les décisions humaines et l'exécution de code y attendent "
            "une approbation ; les livrables s'ouvrent depuis ses réponses."
        ),
        "blocks": [
            {
                "label": "1. Réglages (.env)",
                "text": (
                    "KEX_AGENT_API_KEY=<openssl rand -hex 32>\n"
                    "MYARCHITEC_MCP_AUTH_TOKEN=<openssl rand -hex 32>\n"
                    "ANTHROPIC_API_KEY=<votre clé>\n"
                    "AUDIT_TARGET=<dossier du projet>\n"
                    "AUDIT_OUTPUT_DIR=./audit-output\n"
                    f"MYARCHITEC_PROFILE={profile}"
                ),
            },
            {"label": "2. Démarrer", "text": "docker compose -f docker-compose.kex-anharness.yml up -d"},
            {
                "label": "Ou, avec OpenRouter (OPENROUTER_API_KEY dans .env)",
                "text": "docker compose -f docker-compose.openrouter.yml up -d",
            },
            {
                "label": "3. Vérifier et proposer les compétences",
                "text": "myarchitec kex-probe --kex-url http://127.0.0.1:8081 --import-skills",
            },
        ],
    }


def build_all_client_snippets(
    profile: Literal["read-only", "full"] = "read-only",
    mode: Literal["unified", "split"] = "unified",
    http_url: str = "http://127.0.0.1:8090/mcp",
    python_executable: str | None = None,
) -> dict[str, Any]:
    """Retourne les configurations, commandes CLI et instructions prêtes à copier pour chaque IA."""
    gemini_stdio = {"mcpServers": build_mcp_servers_config(mode=mode, profile=profile, python_executable=python_executable, transport="stdio", client="gemini")}
    gemini_http = {"mcpServers": build_mcp_servers_config(mode="unified", profile=profile, python_executable=python_executable, transport="http", http_url=http_url, client="gemini")}

    claude_stdio = {"mcpServers": build_mcp_servers_config(mode=mode, profile=profile, python_executable=python_executable, transport="stdio", client="claude")}
    claude_http = {"mcpServers": build_mcp_servers_config(mode="unified", profile=profile, python_executable=python_executable, transport="http", http_url=http_url, client="claude")}

    codex_stdio_block = render_codex_toml_block(
        build_mcp_servers_config(mode=mode, profile=profile, python_executable=python_executable, transport="stdio", client="codex"),
        transport="stdio",
    )
    chatgpt_bundle = build_chatgpt_bundle_config(profile=profile, http_url=http_url, python_executable=python_executable)
    chatgpt_instructions = build_agent_instructions_markdown("chatgpt", skills="all")

    return {
        "profile": profile,
        "mode": mode,
        "http_url": http_url,
        "all_in_one_command": f"myarchitec setup --client all --profile {profile} --mode {mode} --write-instructions --target-dir .",
        "gemini": {
            "title": "Gemini CLI",
            "config_file": ".gemini/settings.json",
            "user_config_file": str(resolve_user_config_path("gemini")),
            "skills_dir": ".gemini/skills/",
            "instructions_file": "GEMINI.md",
            "cli_command": f"myarchitec setup --client gemini --profile {profile} --mode {mode} --write-instructions --target-dir .",
            "cli_user_command": f"myarchitec setup --client gemini --scope user --profile {profile} --mode {mode}",
            "config_json": json.dumps(gemini_stdio, indent=2, ensure_ascii=False),
            "http_json": json.dumps(gemini_http, indent=2, ensure_ascii=False),
            "instructions_markdown": build_agent_instructions_markdown("gemini", skills="all"),
        },
        "antigravity": {
            "title": "Antigravity (Gemini)",
            "config_file": ".agents/mcp_config.json",
            "user_config_file": str(resolve_user_config_path("antigravity")),
            "skills_dir": ".agents/skills/",
            "instructions_file": "GEMINI.md",
            "hint": "Antigravity ne lit pas le dossier .gemini/ du projet. En HTTP, remplacer ${MYARCHITEC_MCP_AUTH_TOKEN} par le jeton : sa documentation ne prévoit pas de variable à cet endroit.",
            "cli_command": f"myarchitec setup --client antigravity --profile {profile} --mode {mode} --write-instructions --target-dir .",
            "cli_user_command": f"myarchitec setup --client antigravity --scope user --profile {profile} --mode {mode}",
            "config_json": json.dumps(gemini_stdio, indent=2, ensure_ascii=False),
            "http_json": json.dumps({"mcpServers": build_mcp_servers_config(mode="unified", profile=profile, python_executable=python_executable, transport="http", http_url=http_url, client="antigravity")},
                                    indent=2, ensure_ascii=False),
            "instructions_markdown": build_agent_instructions_markdown("antigravity", skills="all"),
        },
        "claude": {
            "title": "Claude Code, Claude Desktop & Claude Projects",
            "config_file": ".mcp.json",
            "desktop_config_file": str(resolve_user_config_path("claude-desktop")),
            "skills_dir": ".claude/skills/",
            "instructions_file": "CLAUDE.md",
            "cli_command": f"myarchitec setup --client claude --profile {profile} --mode {mode} --write-instructions --target-dir .",
            "cli_desktop_command": f"myarchitec setup --client claude-desktop --scope user --profile {profile} --mode {mode}",
            "config_json": json.dumps(claude_stdio, indent=2, ensure_ascii=False),
            "http_json": json.dumps(claude_http, indent=2, ensure_ascii=False),
            "instructions_markdown": build_agent_instructions_markdown("claude", skills="all"),
        },
        "chatgpt": {
            "title": "ChatGPT (Streamable HTTP / Apps MCP & Custom GPT)",
            "config_file": ".chatgpt/chatgpt-mcp.json",
            "instructions_file": ".chatgpt/chatgpt-instructions.md",
            "cli_command": f"myarchitec setup --client chatgpt --profile {profile} --http-url {http_url} --target-dir .",
            "server_command": chatgpt_bundle["start_command"],
            "https_tunnel_hint": chatgpt_bundle["https_tunnel_hint"],
            "config_json": json.dumps(chatgpt_bundle, indent=2, ensure_ascii=False),
            "instructions_markdown": chatgpt_instructions,
            "instructions_chars": len(chatgpt_instructions),
            "instructions_max_chars": CHATGPT_INSTRUCTIONS_MAX_CHARS,
        },
        "codex": {
            "title": "OpenAI Codex CLI",
            "config_file": ".codex/config.toml",
            "user_config_file": str(resolve_user_config_path("codex")),
            "skills_dir": ".agents/skills/",
            "instructions_file": "AGENTS.md",
            "cli_command": f"myarchitec setup --client codex --profile {profile} --mode {mode} --write-instructions --target-dir .",
            "config_toml": codex_stdio_block,
            "instructions_markdown": build_agent_instructions_markdown("codex", skills="all"),
        },
        "kex-anharness": build_kex_snippet(profile),
    }
