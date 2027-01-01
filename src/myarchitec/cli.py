"""Interface ligne de commande `myarchitec` (`doctor` et `setup`)."""

from __future__ import annotations

import argparse
from collections.abc import Callable
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
from typing import Any, Literal
import webbrowser

from myarchitec import __version__
from myarchitec.common.client_integrations import (
    ClientName,
    ScopeName,
    TransportName,
    build_agent_instructions_markdown,
    build_chatgpt_bundle_config,
    build_mcp_servers_config as _build_mcp_servers_config_impl,
    merge_codex_toml,
    merge_instructions_file,
    resolve_user_config_path,
)
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.export_schemas import export_all
from myarchitec.common.kex_integration import (
    build_kex_compact_skill,
    build_kex_spec_skill,
    export_compact_skill_file,
    import_kex_skills,
    probe_kex_integration,
)
from myarchitec.common.llm_usage import write_usage
from myarchitec.common.mcp_transport import add_transport_args, run_mcp_server
from myarchitec.common.paths import resolve_project_root
from myarchitec.common.project import CONFIG_FILENAME, CONFIG_TEMPLATE, ProjectConfig, current_project, use_project
from myarchitec.common.workspace import is_git_remote_url, prepare_output_dir, resolve_sources_once
from myarchitec.repo_mcp.heuristics import run_heuristics_scan
from myarchitec.repo_mcp.inventory import collect_repository_inventory
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces
from myarchitec.repo_mcp.topology import discover_project_topology
from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
from myarchitec.report_mcp.compare import compare_audit_results
from myarchitec.report_mcp.cross_validator import validate_dossier_consistency
from myarchitec.report_mcp.doc_impact import compute_documentation_impact, render_pr_impact_markdown
from myarchitec.report_mcp.dossier import build_project_dossier
from myarchitec.report_mcp.dossier_front import synthesis_lines, write_dossier_front, write_synthesis
from myarchitec.report_mcp.graph_builder import build_unified_graph, migrate_dossier_to_graph
from myarchitec.report_mcp.issue_exporter import export_remediation_issues
from myarchitec.report_mcp.report_generator import generate_report
from myarchitec.report_mcp.whats_new import remember_dossier
from myarchitec.report_mcp.requirements import (
    default_referential_path,
    list_requirement_packs,
    load_requirements_catalog,
    recommend_packs_for_inventory,
)
from myarchitec.report_mcp.spec_bootstrap import bootstrap_spec_workspace
from myarchitec.report_mcp.spec_docx_generator import SPEC_FILENAMES
from myarchitec.report_mcp.spec_docx_generator import generate_spec_docx
from myarchitec.report_mcp.spec_exporters import export_spec_artifacts
from myarchitec.report_mcp.template_builder import default_template_path
from myarchitec.report_mcp.toc_pages import fill_toc_page_numbers
from myarchitec.tools_mcp.runner import list_tools_status

INSTALL_HINTS: dict[str, str] = {
    "git": "Installer Git : https://git-scm.com/downloads",
    "gitleaks": "winget install Gitleaks.Gitleaks  |  brew install gitleaks (fallback Python actif si absent)",
    "trufflehog": "brew install trufflehog  |  https://github.com/trufflesecurity/trufflehog/releases",
    "semgrep": "pip install semgrep  |  brew install semgrep",
    "trivy": "winget install AquaSecurity.Trivy  |  brew install trivy",
    "osv-scanner": "winget install Google.OSVScanner  |  brew install osv-scanner",
    "syft": "winget install Anchore.Syft  |  brew install syft",
    "hadolint": "winget install Hadolint.Hadolint  |  brew install hadolint",
    "mvn": "Installer Apache Maven (requis seulement pour exécuter ArchUnit)",
    "gradle": "Installer Gradle (optionnel)",
    "dotnet": "Installer .NET SDK (requis seulement pour exécuter NetArchTest)",
    "mmdc": "npm install -g @mermaid-js/mermaid-cli (pour rendu PNG ; .mmd toujours générés)",
    "soffice": "Installer LibreOffice (optionnel, pour export PDF du .docx)",
}


def _repo_root() -> Path:
    return resolve_project_root(__file__, 2)


def _skill_source_dir() -> Path:
    return _repo_root() / "skills" / "software-architecture-audit"


def run_doctor() -> dict[str, Any]:
    """Vérifie l'environnement Python, les artefacts internes, les schémas et les outils externes."""
    py_ok = sys.version_info >= (3, 11)
    required_modules = [
        "mcp",
        "pydantic",
        "jsonschema",
        "docx",
        "yaml",
        "matplotlib",
        "PIL",
        "tree_sitter",
        "tree_sitter_java",
        "tree_sitter_c_sharp",
    ]
    deps = {
        mod: importlib.util.find_spec(mod) is not None
        for mod in required_modules
    }

    skill_dir = _skill_source_dir()
    spec_skill_file = _repo_root() / "skills" / "software-specification-discovery" / "SKILL.md"
    assets = {
        "skill_md": (skill_dir / "SKILL.md").is_file(),
        "referentiel_standard": default_referential_path().is_file(),
        "heuristiques_detection": (skill_dir / "heuristiques-detection.md").is_file(),
        "docx_template": default_template_path().is_file(),
        "spec_discovery_skill": spec_skill_file.is_file(),
    }

    schema_drifts = export_all(check=True)
    tools_status = list_tools_status()
    enriched_tools = []
    for t in tools_status["tools"]:
        item = dict(t)
        if not item["available"] and item["name"] in INSTALL_HINTS:
            item["install_hint"] = INSTALL_HINTS[item["name"]]
        enriched_tools.append(item)

    core_ok = py_ok and all(deps.values()) and all(assets.values()) and not schema_drifts
    return {
        "version": __version__,
        "core_ok": core_ok,
        "python": {
            "executable": sys.executable,
            "version": sys.version.split()[0],
            "ok": py_ok,
        },
        "dependencies": deps,
        "assets": assets,
        "schemas_synchronized": not schema_drifts,
        "schema_drifts": schema_drifts,
        "external_tools": enriched_tools,
        "available_external_tools": tools_status["available_tools"],
    }


def _print_doctor_human(report: dict[str, Any]) -> None:
    print(f"Argos Architect Doctor v{report['version']}")
    print(f"- Python : {report['python']['version']} ({report['python']['executable']})")
    deps_missing = [k for k, ok in report["dependencies"].items() if not ok]
    print(
        f"- Dépendances Python : {'OK' if not deps_missing else 'MANQUANTES: ' + ', '.join(deps_missing)}"
    )
    assets_missing = [k for k, ok in report["assets"].items() if not ok]
    print(
        f"- Ressources skill/template : {'OK' if not assets_missing else 'MANQUANTES: ' + ', '.join(assets_missing)}"
    )
    print(
        f"- JSON Schemas : {'Synchronisés' if report['schemas_synchronized'] else 'Dérive: ' + ', '.join(report['schema_drifts'])}"
    )
    print("\nOutils externes :")
    for tool in report["external_tools"]:
        if tool["available"]:
            ver = f" ({tool['version']})" if tool.get("version") else ""
            print(f"  [OK]   {tool['name']}{ver}")
        else:
            hint = f" -> {tool['install_hint']}" if tool.get("install_hint") else ""
            print(f"  [ABS]  {tool['name']}{hint}")
    print(f"\nStatut global : {'PRÊT' if report['core_ok'] else 'INCOMPLET'}")


def build_mcp_servers_config(
    mode: Literal["unified", "split"] = "unified",
    profile: Literal["read-only", "full"] = "read-only",
    python_executable: str | None = None,
    *,
    transport: TransportName = "stdio",
    http_url: str = "http://127.0.0.1:8090/mcp",
    client: str = "generic",
) -> dict[str, Any]:
    """Construit le bloc `mcpServers` avec le chemin absolu de l'interpréteur courant."""
    return _build_mcp_servers_config_impl(
        mode=mode,
        profile=profile,
        python_executable=python_executable,
        transport=transport,
        http_url=http_url,
        client=client,
    )


def _resolve_skill_dirs(skills_mode: Literal["audit", "specs", "all"]) -> list[Path]:
    skills_root = _skill_source_dir().parent.resolve()
    selected: list[Path] = []
    if skills_mode in ("audit", "all"):
        audit_dir = skills_root / "software-architecture-audit"
        if audit_dir.is_dir():
            selected.append(audit_dir)
    if skills_mode in ("specs", "all"):
        master_spec = skills_root / "software-specification-discovery"
        if master_spec.is_dir():
            selected.append(master_spec)
        for sub in sorted(skills_root.glob("spec-*")):
            if sub.is_dir():
                selected.append(sub)
    if skills_mode == "all":
        # Dossiers, ADR, multi-dépôts : sans elles, l'agent ne sait pas qu'un DAT demande de lire le code.
        selected += [p.parent for p in sorted(skills_root.glob("*/SKILL.md")) if p.parent not in selected]
    return selected


def _resolve_setup_config_path(
    client: str,
    scope: ScopeName,
    target_root: Path,
    output_config: str | Path | None,
) -> Path:
    if output_config is not None:
        return Path(output_config).expanduser().resolve()
    if scope == "user":
        return resolve_user_config_path(client)
    project_paths = {
        "claude": target_root / ".mcp.json",
        "claude-desktop": target_root / "claude_desktop_config.json",
        "gemini": target_root / ".gemini" / "settings.json",
        "antigravity": target_root / ".agents" / "mcp_config.json",
        "codex": target_root / ".codex" / "config.toml",
        "chatgpt": target_root / ".chatgpt" / "chatgpt-mcp.json",
    }
    return project_paths.get(client, target_root / "mcp_config.json")


def _resolve_setup_skills_dir(client: str, scope: ScopeName, target_root: Path) -> Path:
    base_root = Path.home() if scope == "user" else target_root
    if client in ("claude", "claude-desktop"):
        return (base_root / ".claude" / "skills").resolve()
    if client == "gemini":
        return (base_root / ".gemini" / "skills").resolve()
    if client == "antigravity" and scope == "user":
        return (base_root / ".gemini" / "config" / "skills").resolve()
    return (base_root / ".agents" / "skills").resolve()


def _resolve_setup_instructions_path(client: str, target_root: Path) -> Path:
    if client == "claude":
        return (target_root / "CLAUDE.md").resolve()
    if client == "claude-desktop":
        return (target_root / ".claude" / "claude-project-instructions.md").resolve()
    if client in ("gemini", "antigravity"):
        return (target_root / "GEMINI.md").resolve()
    if client == "chatgpt":
        return (target_root / ".chatgpt" / "chatgpt-instructions.md").resolve()
    return (target_root / "AGENTS.md").resolve()


def run_setup(
    client: ClientName = "generic",
    mode: Literal["unified", "split"] = "unified",
    profile: Literal["read-only", "full"] = "read-only",
    target_dir: str | Path = ".",
    output_config: str | Path | None = None,
    install_skill: bool = True,
    dry_run: bool = False,
    skills: Literal["audit", "specs", "all"] = "all",
    *,
    scope: ScopeName = "project",
    transport: TransportName | None = None,
    http_url: str = "http://127.0.0.1:8090/mcp",
    write_instructions: bool = False,
) -> dict[str, Any]:
    """Génère la config MCP fusionnée et installe les skills demandés pour le client."""
    if client == "all":
        multi_clients: tuple[ClientName, ...] = ("claude", "gemini", "antigravity", "codex", "chatgpt")
        results = [
            run_setup(
                client=sub_client,
                mode=mode,
                profile=profile,
                target_dir=target_dir,
                output_config=None,
                install_skill=install_skill,
                dry_run=dry_run,
                skills=skills,
                scope=scope,
                transport=transport,
                http_url=http_url,
                write_instructions=write_instructions,
            )
            for sub_client in multi_clients
        ]
        return {
            "client": "all",
            "mode": mode,
            "profile": profile,
            "skills": skills,
            "scope": scope,
            "dry_run": dry_run,
            "installed_clients": [r["client"] for r in results],
            "results": results,
        }

    resolved_transport: TransportName = transport or ("http" if client == "chatgpt" else "stdio")
    target_root = Path(target_dir).expanduser().resolve()
    config_path = _resolve_setup_config_path(client, scope, target_root, output_config)
    servers_block = build_mcp_servers_config(
        mode=mode,
        profile=profile,
        transport=resolved_transport,
        http_url=http_url,
        client=client,
    )

    skills_root_dst = _resolve_setup_skills_dir(client, scope, target_root)
    skill_sources = _resolve_skill_dirs(skills)
    primary_name = "software-specification-discovery" if skills == "specs" else "software-architecture-audit"
    skill_dst = (skills_root_dst / primary_name).resolve()

    skill_action = "skipped"
    installed_skills: list[str] = []
    if install_skill and skill_sources:
        all_in_place = all(src.resolve() == (skills_root_dst / src.name).resolve() for src in skill_sources)
        if all_in_place:
            skill_action = "already_in_place"
        else:
            skill_action = "would_copy" if dry_run else "copied"
            if not dry_run:
                for src in skill_sources:
                    dst = (skills_root_dst / src.name).resolve()
                    if src.resolve() != dst:
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copytree(src, dst, dirs_exist_ok=True)
        installed_skills = [src.name for src in skill_sources]

    final_config: dict[str, Any]
    if client == "codex":
        existing_toml = config_path.read_text(encoding="utf-8") if config_path.exists() else ""
        merged_toml = merge_codex_toml(existing_toml, servers_block, transport=resolved_transport)
        final_config = {"toml": merged_toml, "mcpServers": servers_block}
        if not dry_run:
            config_path.parent.mkdir(parents=True, exist_ok=True)
            config_path.write_text(merged_toml, encoding="utf-8")
    elif client == "chatgpt":
        final_config = build_chatgpt_bundle_config(profile=profile, http_url=http_url)
        if not dry_run:
            config_path.parent.mkdir(parents=True, exist_ok=True)
            config_path.write_text(
                json.dumps(final_config, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
    else:
        existing_data: dict[str, Any] = {}
        if config_path.exists():
            loaded = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing_data = loaded

        merged_servers = dict(existing_data.get("mcpServers") or {})
        merged_servers.update(servers_block)
        final_config = dict(existing_data)
        final_config["mcpServers"] = merged_servers
        if not dry_run:
            config_path.parent.mkdir(parents=True, exist_ok=True)
            config_path.write_text(
                json.dumps(final_config, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

    instructions_path: str | None = None
    instructions_action = "skipped"
    if write_instructions or client == "chatgpt":
        instr_target = _resolve_setup_instructions_path(client, target_root)
        instr_md = build_agent_instructions_markdown(client, skills=skills)
        instructions_path = str(instr_target)
        instructions_action = merge_instructions_file(instr_target, instr_md, dry_run=dry_run)

    return {
        "client": client,
        "scope": scope,
        "transport": resolved_transport,
        "mode": mode,
        "profile": profile,
        "skills": skills,
        "dry_run": dry_run,
        "config_path": str(config_path),
        "skill_destination": str(skill_dst) if install_skill else None,
        "skill_action": skill_action,
        "installed_skills": installed_skills,
        "instructions_path": instructions_path,
        "instructions_action": instructions_action,
        "config": final_config,
    }


def _open_in_browser(path: Path) -> bool:
    """Ouvre un fichier ou dossier local dans le navigateur système."""
    if not path.exists():
        return False
    return bool(webbrowser.open(path.resolve().as_uri()))


def run_pre_audit(
    source_path: str,
    output_dir: str = "./audit-output",
    ref: str | None = None,
    referential_path: str | None = None,
    allow_exec: bool = False,
    allow_build: bool = False,
    baseline: str | None = None,
    fail_on_cycles: bool = False,
    fail_on_secrets: bool = False,
    fail_on_regression: bool = False,
    arch_doc_paths: list[str] | tuple[str, ...] = (),
    packs: str | list[str] | tuple[str, ...] | None = None,
    pre_evaluate: bool = True,
    render_report: bool = True,
    audience: Literal["full", "executive"] = "full",
    convert_pdf: bool = False,
) -> dict[str, Any]:
    """Exécute la pré-collecte déterministe CI/CD, génère Word/HTML/MD par défaut et évalue les portes qualité."""
    boot = bootstrap_audit_workspace(
        source_path=source_path,
        output_dir=output_dir,
        ref=ref,
        referential_path=referential_path,
        run_tools=allow_exec,
        allow_exec=allow_exec,
        allow_build=allow_build,
        render_png=render_report,
        arch_doc_paths=arch_doc_paths,
        profiles=packs,
        pre_evaluate=pre_evaluate,
    )
    overview = boot["overview"]
    module_cycles = overview.get("module_cycles", [])
    package_cycles = overview.get("package_cycles", [])
    total_cycles = len(module_cycles) + len(package_cycles)

    bundle_path = Path(boot["files"]["discovery_bundle"])
    bundle = json.loads(bundle_path.read_text(encoding="utf-8"))
    sec_hits = 0
    for h in bundle.get("heuristics", {}).get("heuristics", []):
        if h.get("rule_id") == "SEC-001":
            sec_hits += int(h.get("total_occurrences") or 0)
    static = bundle.get("static_analysis") or {}
    for nf in static.get("normalized_findings", []):
        # Une valeur de développement n'est pas une fuite (SEC-002), un contrôle de configuration ne montre pas de secret.
        if nf.get("req_id") == "STD-019" and nf.get("kind") not in ("default_secret", "misconfiguration"):
            sec_hits += 1

    diff_result: dict[str, Any] | None = None
    regressions_count = 0
    if baseline is not None:
        diff_result = compare_audit_results(
            baseline_results_path=baseline,
            current_results_path=boot["files"]["audit_results"],
        )
        regressions_count = len(diff_result["requirements_diff"]["regressed"]) + len(
            diff_result["findings_diff"]["new"]
        )

    gate_failures: list[str] = []
    if fail_on_cycles and total_cycles > 0:
        gate_failures.append(f"{total_cycles} cycle(s) de dépendances détecté(s).")
    if fail_on_secrets and sec_hits > 0:
        gate_failures.append(f"{sec_hits} alerte(s) de secret potentiel détectée(s).")
    if fail_on_regression and baseline is not None and regressions_count > 0:
        gate_failures.append(f"{regressions_count} régression(s) par rapport à la baseline.")

    files: dict[str, Any] = dict(boot["files"])
    limitations: list[str] = list(overview.get("limitations", []))
    report_result: dict[str, Any] | None = None
    if render_report:
        src_for_report: Path | None = None
        try:
            candidate = Path(source_path).expanduser()
            if candidate.is_dir():
                src_for_report = candidate.resolve()
        except OSError:
            src_for_report = None
        report_result = generate_report(
            audit_results_path=boot["files"]["audit_results"],
            output_dir=boot["output_dir"],
            source_path=src_for_report,
            referential_path=referential_path,
            formats=("docx", "md", "html"),
            convert_pdf=convert_pdf,
            baseline_results_path=baseline,
            audience=audience,
        )
        files.update(report_result.get("generated_files") or {})
        files.update(write_synthesis(boot["output_dir"]))
        limitations.extend(report_result.get("limitations") or [])

    summary = {
        "audit_id": boot["audit_id"],
        "output_dir": boot["output_dir"],
        "files": files,
        "report": report_result,
        "gates_passed": len(gate_failures) == 0,
        "gate_failures": gate_failures,
        "metrics": {
            "requirements_count": overview.get("requirements_count", 0),
            "active_packs": overview.get("active_packs", []),
            "cat_blocking_count": overview.get("cat_blocking_count", 0),
            "module_cycles": len(module_cycles),
            "package_cycles": len(package_cycles),
            "secret_alerts": sec_hits,
            "heuristics_total_hits": overview.get("heuristics_total_hits", 0),
            "pre_evaluated_requirements": overview.get("pre_evaluated_requirements", 0),
            "candidate_findings": overview.get("candidate_findings", 0),
            "regressions": regressions_count,
        },
        "comparison": diff_result,
        "limitations": limitations,
    }
    summary_path = Path(boot["output_dir"]) / "pre-audit-summary.json"
    summary_path.write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    summary["summary_path"] = str(summary_path)
    return summary


_ROOT_PROJECT_MARKERS = (
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "package.json",
    "pyproject.toml",
    "requirements.txt",
    "go.mod",
    "Cargo.toml",
)


def _detect_dir_stacks(folder: Path) -> list[str]:
    stacks: list[str] = []
    if (folder / "pom.xml").is_file() or (folder / "build.gradle").is_file() or (folder / "build.gradle.kts").is_file():
        stacks.append("Java / Spring")
    if any(folder.glob("*.sln")) or any(folder.glob("*.slnx")) or any(folder.glob("*.csproj")):
        stacks.append(".NET / C#")
    if (folder / "package.json").is_file() or (folder / "tsconfig.json").is_file():
        stacks.append("TypeScript / Node")
    if (folder / "pyproject.toml").is_file() or (folder / "requirements.txt").is_file():
        stacks.append("Python")
    if (folder / "go.mod").is_file():
        stacks.append("Go")
    return stacks


def _is_project_dir(folder: Path) -> bool:
    if not folder.is_dir():
        return False
    if (folder / ".git").exists():
        return True
    if any((folder / m).is_file() for m in _ROOT_PROJECT_MARKERS):
        return True
    if any(folder.glob("*.sln")) or any(folder.glob("*.slnx")) or any(folder.glob("*.csproj")):
        return True
    return False


def _holds_project(folder: Path) -> bool:
    """Vrai pour un dépôt ou un projet, faux pour un simple dossier que la découverte renvoie faute de mieux."""
    from myarchitec.repo_mcp.kafka_landscape import _is_project_root

    return _is_project_dir(folder) or _is_project_root(folder)


def _slugify_target_name(raw: str) -> str:
    import re

    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", raw.strip()).strip(".-").lower()
    return cleaned or "projet"


def inspect_source_target(source_path: str) -> dict[str, Any]:
    """Diagnostique rapidement une cible (URL Git, dépôt unique ou dossier portefeuille multi-dépôts)."""
    raw = str(source_path or "").strip()
    if not raw:
        return {
            "exists": False,
            "kind": "missing",
            "label": "Chemin ou URL vide.",
            "detected_stacks": [],
            "child_repos": [],
            "suggested_mode": "all-in-one",
            "suggested_subdir": "projet",
        }
    if is_git_remote_url(raw):
        tail = raw.rstrip("/").removesuffix(".git").split("/")[-1].split(":")[-1]
        return {
            "exists": True,
            "kind": "git_url",
            "label": f"URL Git distante détectée ({tail or 'dépôt'}).",
            "detected_stacks": [],
            "child_repos": [],
            "suggested_mode": "all-in-one",
            "suggested_subdir": _slugify_target_name(tail or "repo"),
        }

    p = Path(raw).expanduser()
    if not p.exists() or not p.is_dir():
        return {
            "exists": False,
            "kind": "missing",
            "label": f"Dossier introuvable : {raw}",
            "detected_stacks": [],
            "child_repos": [],
            "suggested_mode": "all-in-one",
            "suggested_subdir": _slugify_target_name(p.name or "projet"),
        }

    p = p.resolve()  # `.` n'a pas de nom
    root_stacks = _detect_dir_stacks(p)
    root_is_proj = _is_project_dir(p)
    child_repos: list[str] = []
    child_stacks: set[str] = set()
    try:
        for child in sorted(p.iterdir(), key=lambda x: x.name.lower()):
            if child.name.startswith(".") or child.name in ("node_modules", "target", "bin", "obj", "audit-output", "__pycache__", ".venv", "venv"):
                continue
            if _is_project_dir(child):
                child_repos.append(child.name)
                child_stacks.update(_detect_dir_stacks(child))
                if len(child_repos) >= 50:
                    break
    except OSError:
        pass

    # Dépôts rangés par équipe, manifeste ou `.git` isolé à la racine : plusieurs dépôts Git le prouvent. Sans `.git`,
    # il faut des projets dans au moins deux sous-dossiers : `src/back` et `src/front` restent un seul projet.
    from myarchitec.repo_mcp.kafka_landscape import discover_repositories

    repos = [d for d in discover_repositories(p) if d != p and _holds_project(d)]
    git_repos = [d for d in repos if (d / ".git").exists()]
    branches = {d.relative_to(p).parts[0] for d in repos}
    is_portfolio = len(git_repos) >= 2 or (not root_is_proj and len(branches) >= 2)
    if is_portfolio:
        child_repos = [d.relative_to(p).as_posix() for d in repos]
        child_stacks = {s for d in repos for s in _detect_dir_stacks(d)}

    if is_portfolio:
        stacks_list = sorted(child_stacks)
        return {
            "exists": True,
            "kind": "portfolio_dir",
            "label": f"Portefeuille multi-dépôts détecté : {len(child_repos)} dépôts"
            + (f" ({', '.join(stacks_list)})" if stacks_list else ""),
            "detected_stacks": stacks_list,
            "child_repos": child_repos,
            "suggested_mode": "portfolio",
            "suggested_subdir": "_portfolio",
        }

    stacks_list = root_stacks or sorted(child_stacks)
    stack_hint = f" · {', '.join(stacks_list)}" if stacks_list else ""
    return {
        "exists": True,
        "kind": "single_repo",
        "label": f"Dépôt local détecté ({p.name}{stack_hint})",
        "detected_stacks": stacks_list,
        "child_repos": child_repos,
        "suggested_mode": "all-in-one",
        "suggested_subdir": _slugify_target_name(p.name),
    }


def _is_applications_manifest_file(raw: str | Path | None) -> bool:
    if raw is None:
        return False
    text = str(raw).strip()
    if not text or is_git_remote_url(text):
        return False
    p = Path(text).expanduser()
    if not (p.is_file() and p.suffix.lower() in (".yml", ".yaml")):
        return False
    try:
        import yaml

        loaded = yaml.safe_load(p.read_text(encoding="utf-8-sig"))
    except (OSError, Exception):  # noqa: BLE001
        return p.name == "myarchitec.applications.yml"
    return isinstance(loaded, dict) and "applications" in loaded


def _resolve_single_application_cli(
    *,
    source: str | None,
    applications_file: str | None,
    sources: list[str] | tuple[str, ...],
    app_name: str | None,
    token_env: str | None,
):
    from myarchitec.common.application_scope import resolve_applications

    manifest_file = applications_file
    effective_source = source
    if manifest_file is None and _is_applications_manifest_file(effective_source):
        manifest_file = effective_source
        effective_source = None
    specs = resolve_applications(
        source_path=effective_source,
        applications_file=manifest_file,
        sources=sources,
        app_name=app_name,
        token_env=token_env,
        include_singletons=True,
    )
    if not specs:
        raise AuditError(ErrorCode.INVALID_INPUT, "Aucune application résolue avec ces paramètres.")
    if len(specs) > 1:
        names = ", ".join(s.name for s in specs)
        raise AuditError(
            ErrorCode.INVALID_INPUT,
            f"Plusieurs applications trouvées ({names}) : précisez `--app <nom>`.",
        )
    return specs[0]


@resolve_sources_once()
def run_analyze(
    source_path: str | None = ".",
    *,
    output_dir: str | Path | None = None,
    profile: Literal["auto", "full", "express", "docs", "portfolio"] | None = None,
    audience: Literal["full", "executive"] | None = None,
    ref: str | None = None,
    packs: str | None = None,
    allow_exec: bool = False,
    strict: bool = False,
    open_browser: bool = False,
    with_specs: bool | None = None,
    answers_path: str | Path | None = None,
    fresh: bool = False,
    previous: str | Path | None = None,
    progress: Callable[[str], None] | None = None,
    applications_file: str | Path | None = None,
    app_name: str | None = None,
    sources: list[str] | tuple[str, ...] = (),
    token_env: str | None = None,
) -> dict[str, Any]:
    """Point d'entrée unique (`analyze`) : détecte la cible et génère le dossier complet adapté.

    Une option laissée à ``None`` prend la valeur de ``myarchitec.yml``, puis la valeur par défaut. ``with_specs`` rédige
    aussi les documents de spécification (01 à 03). Sans lui, seul le registre ``specs/spec-registry.json`` est tenu à
    jour : le graphe et la détection ``STALE`` en dépendent. ``fresh`` repart de zéro, sans reprendre les saisies.
    """
    eff_manifest = applications_file
    eff_source = source_path
    if eff_manifest is None and _is_applications_manifest_file(eff_source):
        eff_manifest = eff_source
        eff_source = None

    # Mode application multi-dépôts direct : 1 DAA + 1 DAT + 1 DEX par application uniquement.
    if profile != "portfolio" and (eff_manifest is not None or sources or app_name):
        from myarchitec.application_docs import generate_application_suite
        from myarchitec.common.application_scope import application_slug, resolve_applications

        specs = resolve_applications(
            source_path=eff_source,
            applications_file=eff_manifest,
            sources=sources,
            app_name=app_name,
            token_env=token_env,
            include_singletons=True,
        )
        if not specs:
            raise AuditError(ErrorCode.INVALID_INPUT, "Aucune application résolue.")
        if len(specs) == 1:
            spec = specs[0]
            out = Path(output_dir).expanduser().resolve() if output_dir is not None else (Path("./audit-output") / application_slug(spec.name)).resolve()
            suite = generate_application_suite(spec, out, strict_mode=strict)
            fill_toc_page_numbers(out.rglob("*.docx"))
            res_single: dict[str, Any] = {
                "source": str(eff_manifest or eff_source or ", ".join(sources)),
                "detected": {
                    "exists": True,
                    "kind": "application_multi_repo",
                    "label": f"Application multi-dépôts ({spec.title} · {len(spec.services)} service(s))",
                },
                "profile": "application",
                "output_dir": str(out),
                "application": suite["application"],
                "daa": suite["daa"],
                "dat": suite["dat"],
                "dex": suite["dex"],
                "artifacts": suite["artifacts"],
                "primary_html": suite["primary_html"],
                "notes": [],
            }
            if open_browser and (page := suite["artifacts"].get("synthesis_html") or res_single.get("primary_html")):
                _open_in_browser(Path(page))
            return res_single

        out = Path(output_dir).expanduser().resolve() if output_dir is not None else (Path("./audit-output") / "_applications").resolve()
        out.mkdir(parents=True, exist_ok=True)
        suites: list[dict[str, Any]] = []
        notes_multi: list[str] = []
        for idx, spec in enumerate(specs, 1):
            if progress:
                progress(f"Application {idx}/{len(specs)} : {spec.title} ({len(spec.services)} service(s))")
            app_out = out / "applications" / application_slug(spec.name)
            suites.append(generate_application_suite(spec, app_out, strict_mode=strict))
        fill_toc_page_numbers(out.rglob("*.docx"))
        primary = next((s.get("primary_html") for s in suites if s.get("primary_html")), None)
        res_multi: dict[str, Any] = {
            "source": str(eff_manifest or eff_source or ""),
            "detected": {
                "exists": True,
                "kind": "applications_manifest",
                "label": f"{len(suites)} application(s) déclarée(s) (1 DAA · 1 DAT · 1 DEX par application)",
            },
            "profile": "applications",
            "output_dir": str(out),
            "application_docs": suites,
            "artifacts": {s["application"]["slug"]: s["artifacts"] for s in suites},
            "primary_html": primary,
            "notes": notes_multi,
        }
        if open_browser and primary:
            _open_in_browser(Path(primary))
        return res_multi

    effective_target = eff_source or "."
    diag = inspect_source_target(effective_target)
    if not diag["exists"]:
        raise AuditError(ErrorCode.INVALID_INPUT, diag["label"])
    if profile == "portfolio" or profile in (None, "auto") and diag["kind"] == "portfolio_dir":
        return _analyze(
            effective_target, diag, ProjectConfig(), output_dir=output_dir, profile="portfolio", audience=audience or "full", ref=ref,
            packs=packs, allow_exec=allow_exec, strict=strict, open_browser=open_browser, with_specs=bool(with_specs), fresh=fresh,
            progress=progress, applications_file=eff_manifest, token_env=token_env,
        )
    out = Path(output_dir).expanduser() if output_dir is not None else Path("./audit-output") / diag["suggested_subdir"]
    with use_project(effective_target, ref=ref, output_dirs=(out,), answers_path=answers_path) as project:
        cfg = project.config
        return _analyze(
            effective_target, diag, cfg, output_dir=output_dir, ref=ref, allow_exec=allow_exec, strict=strict, open_browser=open_browser, fresh=fresh, previous=previous,
            profile=profile or cfg.profile or "auto",  # type: ignore[arg-type]
            audience=audience or cfg.audience or "full",  # type: ignore[arg-type]
            packs=packs or ",".join(cfg.packs) or None,
            with_specs=bool(cfg.with_specs) if with_specs is None else with_specs,
            applications_file=eff_manifest, token_env=token_env,
        )


def _analyze(
    source_path: str,
    diag: dict[str, Any],
    config: ProjectConfig,
    *,
    output_dir: str | Path | None,
    profile: Literal["auto", "full", "express", "docs", "portfolio"],
    audience: Literal["full", "executive"],
    ref: str | None,
    packs: str | None,
    allow_exec: bool,
    strict: bool,
    open_browser: bool,
    with_specs: bool,
    fresh: bool,
    previous: str | Path | None = None,
    progress: Callable[[str], None] | None = None,
    applications_file: str | Path | None = None,
    token_env: str | None = None,
) -> dict[str, Any]:
    from myarchitec.application_docs import generate_application_suite
    from myarchitec.daa import generate_daa
    from myarchitec.dat import generate_dat
    from myarchitec.dex import generate_dex
    from myarchitec.portfolio import analyze_portfolio

    effective_profile: Literal["full", "express", "docs", "portfolio"]
    if profile == "auto":
        effective_profile = "portfolio" if diag["kind"] == "portfolio_dir" else "full"
    else:
        effective_profile = profile

    if output_dir is not None:
        out = Path(output_dir).expanduser().resolve()
    elif effective_profile == "portfolio":
        out = (Path("./audit-output") / "_portfolio").resolve()
    else:
        out = (Path("./audit-output") / diag["suggested_subdir"]).resolve()
    out.mkdir(parents=True, exist_ok=True)

    if previous is not None and not remember_dossier(out, previous):
        raise AuditError(ErrorCode.INVALID_INPUT, f"Aucun dossier Argos Architect lisible dans `{previous}`.")
    if previous is None and effective_profile != "portfolio":
        remember_dossier(out)

    stale_specs = not with_specs and any((out / "specs" / name).is_file() for name in SPEC_FILENAMES)
    pack_list = [p.strip() for p in packs.split(",") if p.strip()] if packs else ["auto"]
    result: dict[str, Any] = {
        "source": source_path,
        "detected": diag,
        "profile": effective_profile,
        "output_dir": str(out),
        "primary_html": None,
        "artifacts": {},
        "notes": [],
    }

    if effective_profile == "portfolio":
        def analyze_project(repo: Path, folder: Path) -> dict[str, Any]:
            return run_analyze(str(repo), output_dir=folder, profile="full", audience=audience, packs=packs, allow_exec=allow_exec,
                               strict=strict, with_specs=with_specs or None, fresh=fresh)

        def analyze_member_repo(repo: Path, folder: Path) -> dict[str, Any]:
            # Dépôt rattaché à une application multi-dépôts : audit technique seul (le DAA/DAT/DEX est unique au niveau application).
            pre = run_pre_audit(
                source_path=str(repo),
                output_dir=folder,
                allow_exec=allow_exec,
                packs=packs or "auto",
                render_report=True,
                audience=audience,
            )
            return {"notes": pre.get("limitations") or []}

        def analyze_app(spec: Any, folder: Path) -> dict[str, Any]:
            return generate_application_suite(spec, folder, strict_mode=strict)

        port = analyze_portfolio(
            source_path,
            out,
            analyze=analyze_project,
            analyze_application=analyze_app,
            analyze_member=analyze_member_repo,
            applications_file=applications_file,
            token_env=token_env,
            progress=progress,
        )
        result["kafka_landscape"] = port["kafka"].get("summary")
        result["system_landscape"] = port["system"].get("summary")
        result["artifacts"] = port["artifacts"]
        result["projects"] = port["projects"]
        result["application_docs"] = port.get("application_docs") or []
        result["notes"] += port["notes"]
        result["primary_html"] = port["index"]
    elif effective_profile == "express":
        pre = run_pre_audit(
            source_path=source_path,
            output_dir=out,
            ref=ref,
            allow_exec=allow_exec,
            packs=packs or "auto",
            render_report=True,
            audience="executive",
        )
        result["audit_id"] = pre.get("audit_id")
        result["metrics"] = pre.get("metrics")
        result["artifacts"] = pre.get("files") or {}
        result["primary_html"] = (pre.get("files") or {}).get("html")
    elif effective_profile == "docs":
        spec = bootstrap_spec_workspace(
            source_path=source_path,
            output_dir=out / "specs",
            ref=ref,
            render_initial_docs=with_specs,
            project_name=config.project_name,
        )
        dat_res = generate_dat(
            source_path=source_path,
            output_dir=out / "dat",
            ref=ref,
            strict_mode=strict,
        )
        daa_res = generate_daa(source_path, out / "daa", ref=ref)
        dex_res = generate_dex(source_path, out / "dex", ref=ref, project_name=config.project_name)
        result["daa"] = daa_res["generated_files"]
        result["dex"] = dex_res["generated_files"]
        front = write_dossier_front(out, config.project_name)
        result["specs"] = spec.get("rendered") or spec.get("files")
        result["dat"] = dat_res.get("generated_files")
        result["artifacts"] = {
            "specs_html": (spec.get("rendered") or {}).get("html_path"),
            "dat_html": (dat_res.get("generated_files") or {}).get("html"),
            "dat_docx": (dat_res.get("generated_files") or {}).get("docx"),
            **{f"daa_{f}": daa_res["generated_files"].get(f) for f in ("html", "md", "docx")},
            **{f"dex_{f}": dex_res["generated_files"].get(f) for f in ("html", "md", "docx", "template")},
        }
        result["artifacts"].update(front)
        result["primary_html"] = (dat_res.get("generated_files") or {}).get("html") or (
            spec.get("rendered") or {}
        ).get("html_path")
    else:
        boot = bootstrap_audit_workspace(
            source_path=source_path,
            output_dir=out,
            ref=ref,
            profiles=pack_list,
            run_tools=allow_exec,
            allow_exec=allow_exec,
            keep_previous=not fresh,
        )
        result["notes"] += boot["overview"]["human_notes"]
        bootstrap_spec_workspace(
            source_path=source_path,
            output_dir=out / "specs",
            ref=ref,
            audit_results_path=boot["files"]["audit_results"],
            render_initial_docs=with_specs,
            project_name=config.project_name,
        )
        dat_res = generate_dat(
            source_path=source_path,
            output_dir=out / "dat",
            ref=ref,
            strict_mode=strict,
            audit_results_path=boot["files"]["audit_results"],
        )
        daa_res = generate_daa(source_path, out / "daa", ref=ref)
        dex_res = generate_dex(source_path, out / "dex", ref=ref, project_name=config.project_name)
        dos = build_project_dossier(
            output_dir=out,
            audience=audience,
            source_path=source_path,
            strict_cross_validation=False,
        )
        result["audit_id"] = boot.get("audit_id")
        result["project_slug"] = dos.get("project_slug")
        result["index_path"] = dos.get("index_path")
        result["artifacts"] = {
            "audit_html": ((dos.get("audit") or {}).get("generated_files") or {}).get("html"),
            "audit_docx": ((dos.get("audit") or {}).get("generated_files") or {}).get("docx"),
            "specs_html": (dos.get("specs") or {}).get("html_path"),
            "specs_docx": (dos.get("specs") or {}).get("docx_path"),
            "dat_html": (dat_res.get("generated_files") or {}).get("html"),
            "dat_docx": (dat_res.get("generated_files") or {}).get("docx"),
            **{f"daa_{f}": daa_res["generated_files"].get(f) for f in ("html", "md", "docx")},
            **{f"dex_{f}": dex_res["generated_files"].get(f) for f in ("html", "md", "docx", "template")},
            "kafka_html": str(out / "kafka-flow.html") if (out / "kafka-flow.html").is_file() else None,
            "index": dos.get("index_path"),
            **dos.get("front", {}),
        }
        result["primary_html"] = result["artifacts"].get("audit_html") or result["artifacts"].get("dat_html")

    active = current_project()
    if usage := write_usage(out, active.stale_notes if active else None):
        result["artifacts"]["llm_usage"] = str(usage)
    # Les Word de chaque projet autonome ont déjà leur sommaire paginé.
    folders = [out / "kafka", out / "system", out / "applications"] if effective_profile == "portfolio" else [out]
    fill_toc_page_numbers(p for folder in folders if folder.exists() for p in folder.rglob("*.docx"))
    if stale_specs and effective_profile in ("full", "docs"):
        result["notes"] += ["La spécification présente dans `specs/` vient d'une analyse précédente et n'a pas été régénérée. "
                           "Relancez avec --with-specs pour la mettre à jour."]
    if open_browser and (page := result["artifacts"].get("synthesis_html") or result.get("primary_html")):
        _open_in_browser(Path(page))
    return result


def _code_notes_command(args: argparse.Namespace) -> int:
    from myarchitec.common.application_story import review_story
    from myarchitec.common.code_notes import current_notes, dismissed, load_notes, review_notes
    from myarchitec.common.llm_usage import DEPTH_FR, usage_report
    from myarchitec.common.workspace import IsolatedWorkspace, resolve_source
    from myarchitec.repo_mcp.reading_plan import build_reading_plan, record_source_notes, source_reader

    folder = Path(args.output_dir).expanduser()
    if (args.plan or args.import_file) and not args.source:
        raise AuditError(ErrorCode.INVALID_INPUT, "`--source` est nécessaire avec `--plan` et `--import`.")
    if args.import_file:
        try:
            data = json.loads(Path(args.import_file).expanduser().read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise AuditError(ErrorCode.INVALID_INPUT, f"`{args.import_file}` est illisible.") from exc
        if isinstance(data, dict) and isinstance(data.get("chapters"), dict):
            from myarchitec.repo_mcp.storytelling import record_application_story

            told = record_application_story(args.source, folder, data["chapters"], application=str(data.get("application") or ""), author=args.reader, ref=args.ref)
            if args.json:
                print(json.dumps(told, indent=2, ensure_ascii=False))
            else:
                print(f"Récit : {len(told['accepted'])} chapitre(s) enregistré(s), {len(told['refused'])} refusé(s).")
                for line in [*(f"{r['chapter']} : {r['reason']}" for r in told["refused"]), *told["advice"]]:
                    print(f"  - {line}")
            return 1 if told["refused"] else 0
        notes = data.get("notes") if isinstance(data, dict) else data
        if not isinstance(notes, list) or not notes:
            raise AuditError(ErrorCode.INVALID_INPUT, "Une liste de lectures est attendue.")
        results = [record_source_notes(args.source, folder, notes[i : i + 40], reader=args.reader, ref=args.ref, depth=args.depth) for i in range(0, len(notes), 40)]
        refused = [{**r, "index": r["index"] + 40 * i} for i, res in enumerate(results) for r in res["refused"]]
        accepted = [a for res in results for a in res["accepted"]]
        if args.json:
            print(json.dumps({"accepted": accepted, "refused": refused, "coverage": results[-1]["coverage"]}, indent=2, ensure_ascii=False))
        else:
            print(f"{len(accepted)} lecture(s) enregistrée(s), {len(refused)} refusée(s).")
            for r in refused:
                print(f"  - {r['subject'] or 'lecture ' + str(r['index'] + 1)} : {r['reason']}")
        return 1 if refused else 0
    for ids, decision in ((args.validate, "validated"), (args.reject, "rejected")):
        if ids:
            chosen = {n.id for n in load_notes(folder) if n.review == "pending" and not dismissed(n)} if ids == ["all"] else set(ids)
            print(f"{review_notes(folder, chosen, decision, args.author)} lecture(s) {'validée(s)' if decision == 'validated' else 'rejetée(s)'}. "
                  "Régénérer les documents pour les mettre à jour.")
    if args.validate == ["all"] and (names := review_story(folder, args.author)):
        print(f"Récit validé : {', '.join(n or 'application' for n in names)}.")
    if args.validate or args.reject:
        return 0
    if args.plan:
        plan = build_reading_plan(args.source, folder, ref=args.ref, limit=20, depth=args.depth, changed_only=args.changed)
        if args.json:
            print(json.dumps(plan, indent=2, ensure_ascii=False))
            return 0
        c = plan["coverage"]
        print(f"Passages expliqués : {c['explained']}/{c['total']}")
        b = plan["budget"]
        if args.changed:
            print(f"À relire : {plan['remaining']} lecture(s), {b['left_to_read']['lines']} ligne(s).")
        else:
            print(f"Lecture {DEPTH_FR[b['depth']]} : {b['left_to_read']['lines']} ligne(s) à lire, environ {b['left_to_read']['estimated_tokens']} jetons de code ; "
                  f"{b['left_out']} passage(s) laissé(s) de côté.")
        for t in plan["next"]:
            print(f"  - {t['kind']:<9} {t['subject']} : {', '.join(t['read'])}")
        for g in plan.get("gone", []):
            print(f"  - {g['kind']:<9} {g['subject']} : code disparu ; retirer avec --reject {g['id']}")
        return 0
    notes, stale = load_notes(folder), []
    if args.source:
        with IsolatedWorkspace(resolve_source(args.source, ref=args.ref)) as root:
            stale = current_notes(notes, source_reader(root))[1]
    if args.usage:
        report = usage_report(folder, stale if args.source else None)
        written = write_usage(folder, stale if args.source else None)
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            print(written.read_text(encoding="utf-8") + f"\n-> {written}" if written else f"Aucun usage d'un LLM dans {folder}.")
        return 0
    gone = {n.id for n in stale}
    if args.json:
        print(json.dumps([{**n.model_dump(mode="json"), "stale": n.id in gone} for n in notes], indent=2, ensure_ascii=False))
        return 0
    state = {"pending": "à valider", "validated": "validée", "rejected": "rejetée"}
    print(f"{len(notes)} lecture(s) dans {folder}")
    for n in notes:
        print(f"  - {n.id} [{'périmée' if n.id in gone else 'réfutée par un modèle' if dismissed(n) else state[n.review]}] {n.kind} {n.subject}")
    return 0


def _decide_command(args: argparse.Namespace) -> int:
    from myarchitec.common.architecture_judgment import decide, load_judgment

    folder = Path(args.output_dir).expanduser()
    if not args.id:
        book = load_judgment(folder)
        for c in book.choices:
            state = "à trancher" if not c.verdict else f"option {c.verdict.option} retenue par {c.verdict.by}" if c.verdict.option else f"écarté par {c.verdict.by}"
            print(f"{c.id} [{state}] {c.title}")
            for i, o in enumerate(c.options, 1):
                print(f"    {i}. {o.name}{' (conseillée)' if i == c.recommended else ''}")
        for f in book.fixes:
            print(f"{f.id} [{'à relire' if not f.verdict else 'retenu' if f.verdict.option else 'écarté'}] correctif : {f.title}")
        if not book.choices and not book.fixes:
            print(f"Aucune proposition dans {folder}.")
        return 0
    if args.option is None and not args.reject:
        raise AuditError(ErrorCode.INVALID_INPUT, "Donner `--option N` pour retenir (1 pour un correctif), ou `--reject` pour écarter.")
    decide(folder, args.id, 0 if args.reject else args.option, args.author, args.reason)
    print(f"{args.id} : {'écarté' if args.reject else f'option {args.option} retenue'} par {args.author}. Régénérer les documents pour les mettre à jour.")
    return 0


def _review_pr_command(args: argparse.Namespace) -> int:
    from myarchitec.mission_agents import claude_engine
    from myarchitec.pr_review import REVIEW_MD, review_pr

    say = None if args.json else lambda step: print(f"… {step}", file=sys.stderr, flush=True)
    try:
        done = review_pr(args.repo, args.base, claude_engine(args.ai_model), head=args.head, output_dir=args.out, known_dir=args.known, budget_usd=args.ai_budget,
                         challenger=claude_engine(args.ai_challenger) if args.ai_challenger else None, progress=say)
    except AuditError as exc:
        print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False) if args.json else f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stdout if args.json else sys.stderr)
        return 1
    print(json.dumps(done, indent=2, ensure_ascii=False) if args.json else (Path(done["output_dir"]) / REVIEW_MD).read_text(encoding="utf-8"), end="\n" if args.json else "")
    # Un défaut signalé n'est pas un échec : seule une relecture qui n'a pas eu lieu en est un.
    return 1 if done["failed"] else 0


def _analyze_with_ai(args: argparse.Namespace) -> int:
    """`analyze --ai` : un agent déroule la mission, qui produit elle-même les documents."""
    from myarchitec.mission import load_mission, spending_text
    from myarchitec.mission_agents import claude_engine, run_with_argos, run_with_engine

    ignored = [flag for flag, on in (("--profile", args.profile not in (None, "auto", "full")), ("--app", args.app), ("--applications", args.applications), ("--source", args.sources),
                                     ("--packs", args.packs), ("--allow-exec", args.allow_exec), ("--strict", args.strict), ("--with-specs", args.with_specs), ("--answers", args.answers),
                                     ("--previous", args.previous), ("--fresh", args.fresh), ("--audience", args.audience), ("--token-env", args.token_env),
                                     ("--ai-model avec argos", args.ai == "argos" and args.ai_model),
                                     ("--ai-challenger avec argos", args.ai == "argos" and args.ai_challenger)) if on]
    say = None if args.json else lambda step: print(f"… {step}", file=sys.stderr, flush=True)
    try:
        if ignored:
            raise AuditError(ErrorCode.INVALID_INPUT, f"`--ai` ne se combine pas avec {', '.join(ignored)} : lancer d'abord `analyze` avec ces options, puis `analyze --ai` sur le même dossier.")
        source = args.source or "."
        common: dict[str, Any] = {"ref": args.ref, "depth": args.ai_depth, "budget_usd": args.ai_budget, "progress": say}
        if args.ai == "argos":
            if not args.out:
                raise AuditError(ErrorCode.INVALID_INPUT, "Avec `--ai argos`, préciser `--out` : le dossier de sortie tel que le voit le serveur Argos Architect de l'agent.")
            done = run_with_argos(source, args.out, **common)
        else:
            out = Path(args.out) if args.out else Path("./audit-output") / inspect_source_target(source)["suggested_subdir"]
            challenger = claude_engine(args.ai_challenger) if args.ai_challenger else None
            done = run_with_engine(source, out, claude_engine(args.ai_model), challenger=challenger, **common)
    except AuditError as exc:
        print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False) if args.json else f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stdout if args.json else sys.stderr)
        return 1
    if args.json:
        print(json.dumps(done, indent=2, ensure_ascii=False))
        return 0
    folder = Path(done["output_dir"])
    print(f"Mission terminée -> {folder}")
    if (folder / "mission.json").is_file() and (state := load_mission(folder)):
        print(f"- IA : {spending_text(state)}")
        if state.get("stopped") == "budget":
            print("- Attention : budget atteint, le reste n'a pas été examiné.")
    if aside := (done.get("progress") or {}).get("set_aside"):
        print(f"- Mis de côté : {len(aside)} élément(s), détail dans {folder / 'mission.md'}")
    print("\n".join(synthesis_lines(folder)))
    if args.open and (page := next((p for n in ("synthese.html", "audit-dashboard.html") if (p := folder / n).is_file()), None)):
        _open_in_browser(page)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="myarchitec",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Argos Architect — Spécifications, Auto-DAT arc42, Audit Go/No-Go CAT & Portefeuille SI.",
        epilog=(
            "Parcours recommandés :\n"
            "  Démarrer       : myarchitec analyze <repo_ou_dossier> --open  |  myarchitec ui --open  |  myarchitec doctor\n"
            "  Analyser       : pre-audit, spec-discover, dat, kafka-flow, dossier, validate-dossier\n"
            "  Portefeuille   : kafka-landscape, system-landscape, graph, diff\n"
            "  CI/CD & IA     : impact-pr, review-pr, setup, mcp, packs, export-issues, supervision-candidates, supervision-manifest"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_an = sub.add_parser(
        "analyze",
        help="Point d'entrée unique : détecte la cible (dépôt, application multi-dépôts ou portefeuille) et génère le dossier complet.",
    )
    p_an.add_argument("source", nargs="?", default=None, help="Chemin local (dépôt, dossier multi-dépôts ou manifeste myarchitec.applications.yml) ou URL Git (défaut : dossier courant).")
    p_an.add_argument("--out", default=None, help="Dossier de sortie (défaut: ./audit-output/<projet>).")
    p_an.add_argument(
        "--profile",
        choices=["auto", "full", "express", "docs", "portfolio"],
        default=None,
        help="auto (défaut), full (Audit+DAA+DAT+DEX+Dossier), express (CODIR rapide), docs (DAA+DAT+DEX), portfolio (dossier multi-dépôts : 1 DAA/DAT/DEX par application et vues transverses).",
    )
    p_an.add_argument("--audience", choices=["full", "executive"], default=None, help="Format du Word d'audit (défaut : full).")
    p_an.add_argument("--ref", default=None, help="Branche, tag ou commit cible.")
    p_an.add_argument("--applications", default=None, metavar="FICHIER", help="Manifeste YAML (myarchitec.applications.yml) listant les dépôts d'une ou plusieurs applications.")
    p_an.add_argument("--app", default=None, metavar="NOM", help="Nom de l'application cible à documenter (1 DAA, 1 DAT et 1 DEX consolidés).")
    p_an.add_argument("--source", dest="sources", action="append", default=[], metavar="DEPOT", help="Dépôt membre d'une application multi-dépôts (répétable ; accepte `source@ref`).")
    p_an.add_argument("--token-env", default=None, metavar="VAR", help="Nom de la variable d'environnement portant le jeton Git (HTTPS privé ; jamais la valeur en clair).")
    p_an.add_argument("--packs", default=None, help="Packs YAML (défaut: auto).")
    p_an.add_argument("--allow-exec", action="store_true", help="Active les outils externes isolés.")
    p_an.add_argument("--strict", action="store_true", help="Active le mode strict Auto-DAT.")
    p_an.add_argument("--with-specs", action="store_true",
                      help="Rédige aussi la spécification fonctionnelle et technique (01 à 03, Word, HTML).")
    p_an.add_argument("--answers", default=None, help="Fichier de réponses (défaut : myarchitec.answers.yml du dépôt, puis du dossier de sortie).")
    p_an.add_argument("--previous", default=None, metavar="DOSSIER",
                      help="Dossier précédent auquel comparer (défaut : celui du dossier de sortie). Utile en CI, où la sortie est vide.")
    p_an.add_argument("--fresh", action="store_true", help="Repart de zéro : ne reprend pas les saisies de l'audit précédent.")
    p_an.add_argument("--ai", nargs="?", const="claude", choices=["claude", "argos"], default=None,
                      help="Confie ensuite la lecture du code, la relecture de l'audit et le récit à un agent : claude (Claude Code, défaut) ou argos (Argos Supervisor). Le code est envoyé au modèle.")
    p_an.add_argument("--ai-budget", type=float, default=None, metavar="DOLLARS", help="Dépense maximale de la mission IA (défaut : 5).")
    p_an.add_argument("--ai-model", default=None, metavar="MODELE", help="Modèle demandé à Claude Code (défaut : le sien).")
    p_an.add_argument("--ai-challenger", default=None, metavar="MODELE", help="Modèle demandé à Claude Code pour tenter de réfuter chaque risque (défaut : le même, sans rien savoir de la première lecture).")
    p_an.add_argument("--ai-depth", choices=["quick", "standard", "full"], default=None, help="Volume de code lu par l'IA (défaut : standard, 3 000 lignes).")
    p_an.add_argument("--open", action="store_true", help="Ouvre le portail HTML principal à la fin.")
    p_an.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_apps = sub.add_parser(
        "apps",
        help="Liste les applications résolues et leurs dépôts/services (manifeste, --source, métadonnées ou regroupement).",
    )
    p_apps.add_argument("source", nargs="?", default=None, help="Dossier portefeuille local ou manifeste myarchitec.applications.yml (défaut : dossier courant).")
    p_apps.add_argument("--applications", default=None, metavar="FICHIER", help="Manifeste YAML (myarchitec.applications.yml) à lire.")
    p_apps.add_argument("--app", default=None, metavar="NOM", help="Filtre sur une application précise.")
    p_apps.add_argument("--source", dest="sources", action="append", default=[], metavar="DEPOT", help="Dépôt membre (répétable ; accepte `source@ref`).")
    p_apps.add_argument("--token-env", default=None, metavar="VAR", help="Nom de variable d'environnement portant le jeton Git.")
    p_apps.add_argument("--include-singletons", action="store_true", help="Inclut aussi les dépôts autonomes (applications à 1 seul dépôt).")
    p_apps.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_init = sub.add_parser("init", help="Crée `myarchitec.yml` (réglages du projet) à la racine d'un dépôt.")
    p_init.add_argument("path", nargs="?", default=".", help="Racine du dépôt (défaut : dossier courant).")

    p_doc = sub.add_parser("doctor", help="Vérifie l'environnement, les schémas et les outils externes.")
    p_doc.add_argument("--json", action="store_true", help="Affiche le diagnostic au format JSON.")

    p_set = sub.add_parser("setup", help="Génère la config MCP et installe le skill.")
    p_set.add_argument(
        "--client",
        choices=["generic", "claude", "claude-desktop", "gemini", "antigravity", "codex", "chatgpt", "kex-anharness", "all"],
        default="generic",
        help="Client cible (défaut: generic).",
    )
    p_set.add_argument(
        "--scope",
        choices=["project", "user"],
        default="project",
        help="Portée d'installation : project (défaut) ou user (profil global utilisateur).",
    )
    p_set.add_argument(
        "--transport",
        choices=["stdio", "http"],
        default=None,
        help="Transport MCP : stdio (défaut, sauf chatgpt en http) ou http (Streamable HTTP).",
    )
    p_set.add_argument(
        "--http-url",
        default="http://127.0.0.1:8090/mcp",
        help="URL Streamable HTTP utilisée si --transport http ou --client chatgpt.",
    )
    p_set.add_argument(
        "--write-instructions",
        action="store_true",
        default=False,
        help="Crée/met à jour GEMINI.md, CLAUDE.md, AGENTS.md ou chatgpt-instructions.md.",
    )
    p_set.add_argument(
        "--mode",
        choices=["unified", "split"],
        default="unified",
        help="Serveur MCP unifié (1 entrée) ou split (3 serveurs).",
    )
    p_set.add_argument(
        "--profile",
        choices=["read-only", "full"],
        default="read-only",
        help="read-only (défaut) ou full (active --allow-exec).",
    )
    p_set.add_argument(
        "--target-dir",
        default=".",
        help="Dossier du projet cible où écrire la config et le skill.",
    )
    p_set.add_argument(
        "--output-config",
        default=None,
        help="Chemin explicite du fichier JSON MCP à créer/mettre à jour.",
    )
    p_set.add_argument(
        "--skills",
        choices=["all", "audit", "specs"],
        default="all",
        help="Skills à installer : all (défaut : audit + specs), audit ou specs.",
    )
    p_set.add_argument(
        "--no-install-skill",
        action="store_true",
        help="Ne copie pas les dossiers de skills.",
    )
    p_set.add_argument(
        "--dry-run",
        action="store_true",
        help="Simule sans écrire sur disque.",
    )

    p_pre = sub.add_parser(
        "pre-audit",
        help="Exécute le pré-audit déterministe sans LLM et génère les livrables Word/HTML/MD par défaut.",
    )
    p_pre.add_argument("source", help="Chemin local ou URL Git du dépôt à analyser.")
    p_pre.add_argument("--out", default="./audit-output", help="Dossier de sortie.")
    p_pre.add_argument("--ref", default=None, help="Branche, tag ou commit cible.")
    p_pre.add_argument("--referential", default=None, help="Référentiel personnalisé.")
    p_pre.add_argument(
        "--packs",
        default=None,
        help=(
            "Packs YAML à activer (séparés par virgule) : default, auto, all, "
            "ou noms (core, enterprise-vap, ai-mcp, supply-chain-nis2, frontend-rgaa, "
            "finops-greenit, multitenant-sovereignty, release-ops)."
        ),
    )
    p_pre.add_argument(
        "--arch-doc",
        action="append",
        default=None,
        help="Dossier VAP/DAT (.docx/.md) externe à croiser avec le dépôt (répétable).",
    )
    p_pre.add_argument(
        "--allow-exec",
        action="store_true",
        help="Active gitleaks/semgrep/trivy et règles statiques isolées.",
    )
    p_pre.add_argument(
        "--allow-build",
        action="store_true",
        help="Active ArchUnit/NetArchTest (requiert --allow-exec).",
    )
    p_pre.add_argument("--baseline", default=None, help="audit-results.json de référence pour diff.")
    p_pre.add_argument("--fail-on-cycles", action="store_true", help="Échoue (code 2) si cycles.")
    p_pre.add_argument("--fail-on-secrets", action="store_true", help="Échoue (code 2) si secrets.")
    p_pre.add_argument(
        "--fail-on-regression",
        action="store_true",
        help="Échoue (code 2) si régression par rapport à --baseline.",
    )
    p_pre.add_argument(
        "--no-pre-evaluate",
        action="store_true",
        help="Ne pas pré-remplir la matrice avec les indices déterministes (tout reste non vérifiable).",
    )
    p_pre.add_argument(
        "--no-report",
        action="store_true",
        help="Désactive la génération des livrables Word (.docx), HTML et Markdown.",
    )
    p_pre.add_argument(
        "--audience",
        choices=["full", "executive"],
        default="full",
        help="Profil Word : full (13 sections, défaut) ou executive (synthèse CODIR/CAT).",
    )
    p_pre.add_argument(
        "--convert-pdf",
        action="store_true",
        help="Convertit aussi le rapport Word en PDF via LibreOffice.",
    )
    p_pre.add_argument(
        "--open",
        action="store_true",
        help="Ouvre audit-dashboard.html (ou le dossier de sortie) après exécution.",
    )
    p_pre.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_mcp = sub.add_parser(
        "mcp",
        help="Lance le serveur MCP unifié (`stdio`, `streamable-http` ou `sse`).",
    )
    p_mcp.add_argument(
        "--profile",
        choices=["strict-read-only", "read-only", "full"],
        default="read-only",
        help="Profil d'autorisation : strict-read-only (zéro écriture), read-only (défaut, sans exécution externe) ou full (active --allow-exec).",
    )
    p_mcp.add_argument(
        "--allow-exec",
        action="store_true",
        default=False,
        help="Alias pour --profile full.",
    )
    p_mcp.add_argument(
        "--toolsets",
        default=None,
        help="Sous-ensembles d'outils à exposer (virgule) : all, essential, audit, specs, dat, kafka, argos, exec.",
    )
    add_transport_args(p_mcp)

    p_kex = sub.add_parser(
        "kex-probe",
        help="Vérifie la connexion MCP dans Argos Supervisor et exporte la compétence condensée (<= 3000 car.).",
    )
    p_kex.add_argument(
        "--kex-url",
        default=os.getenv("KEX_AGENT_URL", "http://127.0.0.1:8081"),
        help="URL de base d'Argos Supervisor (défaut : http://127.0.0.1:8081).",
    )
    p_kex.add_argument(
        "--api-key",
        default=os.getenv("KEX_AGENT_API_KEY", ""),
        help="Clé API Bearer Argos Supervisor (défaut : $KEX_AGENT_API_KEY).",
    )
    p_kex.add_argument(
        "--connection",
        default="myarchitec",
        help="Nom de la connexion MCP côté Argos Supervisor (défaut : myarchitec).",
    )
    p_kex.add_argument(
        "--export-skill",
        default=None,
        help="Chemin (.md ou .json) pour exporter la compétence condensée <= 3000 caractères.",
    )
    p_kex.add_argument(
        "--skill-kind",
        choices=["audit", "specs"],
        default="audit",
        help="Compétence à exporter/afficher : audit (défaut) ou specs.",
    )
    p_kex.add_argument(
        "--skill-only",
        action="store_true",
        default=False,
        help="Exporte/affiche uniquement la compétence condensée sans interroger Argos Supervisor.",
    )
    p_kex.add_argument(
        "--import-skills",
        action="store_true",
        default=False,
        help="Déclenche aussi POST /api/agent/skills/import/{connection} dans Argos Supervisor (revue PENDING).",
    )
    p_kex.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_spec = sub.add_parser(
        "spec-discover",
        help="Détecte la topologie (5 modes) et extrait les surfaces pour Software Specification Discovery.",
    )
    p_spec.add_argument("source", help="Chemin local, URL Git ou manifeste spec-workspace.yml/.json.")
    p_spec.add_argument("--out", default="./audit-output/specs", help="Dossier de sortie.")
    p_spec.add_argument("--ref", default=None, help="Branche, tag ou commit cible.")
    p_spec.add_argument("--audit-results", default=None, help="Chemin optionnel vers audit-results.json.")
    p_spec.add_argument("--max-items", type=int, default=200, help="Plafond par catégorie de surfaces.")
    p_spec.add_argument("--bootstrap-draft", action="store_true", help="Génère aussi work/spec-data.draft.json pré-rempli.")
    p_spec.add_argument("--render-docs", action="store_true", help="Rend immédiatement les 3 spécifications + DOCX depuis le brouillon (--bootstrap-draft).")
    p_spec.add_argument("--export-openapi", action="store_true", help="Exporte openapi-inferred.yaml (OpenAPI 3.1.0).")
    p_spec.add_argument("--export-structurizr", action="store_true", help="Exporte workspace.dsl (Structurizr DSL C4).")
    p_spec.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_kflow = sub.add_parser(
        "kafka-flow",
        help="Graphe des flux Kafka : producteurs → topics → consommateurs, avec l'accès BDD de chaque service.",
    )
    p_kflow.add_argument("source", help="Chemin local, URL Git ou manifeste spec-workspace.yml/.json.")
    p_kflow.add_argument("--out", default="./audit-output", help="Dossier de sortie (evidence/diagrams, work).")
    p_kflow.add_argument("--ref", default=None, help="Branche, tag ou commit cible.")
    p_kflow.add_argument("--png", action="store_true", help="Rend aussi evidence/diagrams/kafka-flow.png.")
    p_kflow.add_argument("--service", action="append", default=[], help="Vue centrée sur ce service (répétable).")
    p_kflow.add_argument("--topic-prefix", default=None, help="Vue limitée aux topics de ce préfixe.")
    p_kflow.add_argument(
        "--group", choices=("auto", "prefix", "groups", "none"), default="auto",
        help="Rendu Mermaid : auto (familles > 15 topics), prefix, groups (nœuds CONSUMER_GROUP explicites) ou none.",
    )
    p_kflow.add_argument("--trace", default=None, help="Trace tous les chemins aval multi-sauts depuis ce topic.")
    p_kflow.add_argument("--hide-internal", action="store_true", help="Masque les topics techniques (retry, DLT/DLQ, Streams internes) dans les diagrammes.")
    p_kflow.add_argument("--dot", action="store_true", help="Exporte aussi evidence/diagrams/kafka-flow.dot (Graphviz DOT).")
    p_kflow.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_dm = sub.add_parser(
        "data-model",
        help="Modèle de données lu dans le code (JPA, EF Core) et comparé aux scripts SQL et ModelSnapshot.",
    )
    p_dm.add_argument("source", help="Chemin local, URL Git ou manifeste spec-workspace.yml/.json.")
    p_dm.add_argument("--out", default="./audit-output", help="Dossier de sortie (evidence/diagrams, work).")
    p_dm.add_argument("--ref", default=None, help="Branche, tag ou commit cible.")
    p_dm.add_argument("--fail-on-mismatch", action="store_true", help="Code de sortie 2 s'il reste un écart de gravité élevée.")
    p_dm.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_daa = sub.add_parser(
        "daa",
        help="Dossier d'architecture applicative : domaines, composants, modèle de données, interfaces, flux et questions.",
    )
    p_daa.add_argument("source", nargs="?", default=None, help="Chemin local, URL Git ou manifeste myarchitec.applications.yml / spec-workspace.yml.")
    p_daa.add_argument("--out", default="./audit-output/daa", help="Dossier de sortie (daa.html, daa.md, daa.docx, daa-knowledge.json).")
    p_daa.add_argument("--ref", default=None, help="Branche, tag ou commit cible.")
    p_daa.add_argument("--applications", default=None, metavar="FICHIER", help="Manifeste YAML (myarchitec.applications.yml) listant les dépôts de l'application.")
    p_daa.add_argument("--app", default=None, metavar="NOM", help="Nom de l'application cible à consolider en un unique DAA.")
    p_daa.add_argument("--source", dest="sources", action="append", default=[], metavar="DEPOT", help="Dépôt membre de l'application (répétable ; accepte `source@ref`).")
    p_daa.add_argument("--token-env", default=None, metavar="VAR", help="Nom de la variable d'environnement portant le jeton Git.")
    p_daa.add_argument("--project-name", default=None, help="Nom affiché dans le dossier.")
    p_daa.add_argument("--formats", default=None, help="Formats à écrire (défaut : md,json,docx,html).")
    p_daa.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_dex = sub.add_parser(
        "dex",
        help="Dossier d'exploitation (DEX-STD-001) : faits du dépôt et données de myarchitec.dex.yml, note et points bloquants.",
    )
    p_dex.add_argument("source", nargs="?", default=None, help="Chemin local, URL Git ou manifeste myarchitec.applications.yml.")
    p_dex.add_argument("--out", default="./audit-output/dex", help="Dossier de sortie (dex.html, dex.docx, dex.md, dex-knowledge.json).")
    p_dex.add_argument("--data", default=None, help="Données d'exploitation (défaut : myarchitec.dex.yml du dépôt, puis du dossier de sortie).")
    p_dex.add_argument("--ref", default=None, help="Branche, tag ou commit cible.")
    p_dex.add_argument("--applications", default=None, metavar="FICHIER", help="Manifeste YAML (myarchitec.applications.yml) listant les dépôts de l'application.")
    p_dex.add_argument("--app", default=None, metavar="NOM", help="Nom de l'application cible à consolider en un unique DEX.")
    p_dex.add_argument("--source", dest="sources", action="append", default=[], metavar="DEPOT", help="Dépôt membre de l'application (répétable ; accepte `source@ref`).")
    p_dex.add_argument("--token-env", default=None, metavar="VAR", help="Nom de la variable d'environnement portant le jeton Git.")
    p_dex.add_argument("--project-name", default=None, help="Nom affiché dans le dossier.")
    p_dex.add_argument("--formats", default=None, help="Formats à écrire (défaut : md,json,docx,html).")
    p_dex.add_argument("--fail-on-blocking", action="store_true", help="Code de sortie 2 s'il reste une non-conformité bloquante.")
    p_dex.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_kland = sub.add_parser(
        "kafka-landscape",
        help="Vue transverse Kafka sur plusieurs dépôts : topics, producteurs, consommateurs et leurs groupes.",
    )
    p_kland.add_argument(
        "sources", nargs="+",
        help="Dossier(s) parent(s) de dépôts (découverts par leur .git ou manifeste, à 4 niveaux), dépôts ou URL Git.",
    )
    p_kland.add_argument("--out", default="./audit-output/kafka-landscape", help="Dossier de sortie.")
    p_kland.add_argument(
        "--format", default="md,html,docx,json",
        help="Formats écrits, séparés par des virgules (md, html, docx, json, dot).",
    )
    p_kland.add_argument("--trace", default=None, help="Trace les chemins bout-en-bout multi-dépôts depuis ce topic.")
    p_kland.add_argument("--cluster-snapshot", default=None, help="Snapshot JSON cluster (topics/partitions/lag) ou liste texte .txt (kafka-topics --list) pour fusion hybride code × broker.")
    p_kland.add_argument("--no-discover", action="store_true", help="Chaque source est un dépôt, sans découverte.")
    p_kland.add_argument("--exclude", action="append", default=[], help="Motif d'exclusion supplémentaire (répétable).")
    p_kland.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_scand = sub.add_parser(
        "supervision-candidates",
        help="Propose, sans seuil, les exigences de supervision que l'équipe peut déclarer dans argos-supervision.yaml.",
    )
    p_scand.add_argument("source", help="Chemin local, URL Git ou manifeste spec-workspace.yml/.json.")
    p_scand.add_argument("--out", default=None, help="Dossier où écrire un brouillon commenté par composant.")
    p_scand.add_argument("--ref", default=None, help="Branche, tag ou commit cible.")
    p_scand.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_smf = sub.add_parser(
        "supervision-manifest",
        help="Exporte le manifeste de supervision de chaque composant déclaré (catalog-info.yaml + argos-supervision.yaml).",
    )
    p_smf.add_argument("source", help="Chemin local, URL Git ou manifeste spec-workspace.yml/.json.")
    p_smf.add_argument("--out", default=None, help="Dossier où écrire <component_id>.supervision-manifest.json.")
    p_smf.add_argument("--ref", default=None, help="Branche, tag ou commit cible.")
    p_smf.add_argument("--component", default=None, help="Seulement ce component_id.")
    p_smf.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_pub = sub.add_parser(
        "publish-manifests",
        help="Dépose les manifestes exportés (et leur signature) dans le dépôt des manifestes.",
    )
    p_pub.add_argument("directory", help="Dossier écrit par `supervision-manifest --out`.")
    p_pub.add_argument("--repository", required=True, help="URL du dépôt des manifestes (ex. http://localhost:8095).")
    p_pub.add_argument("--token-env", default="ARGOS_MANIFESTS_TOKEN", help="Variable d'environnement du jeton d'écriture.")
    p_pub.add_argument("--events-out", default=None,
                       help="Fichier où écrire les événements, une ligne `component_id<TAB>json` (kafka-console-producer).")
    p_pub.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_rag = sub.add_parser(
        "rag-export",
        help="Exporte les livrables Markdown d'audit-output avec frontmatter Argos RAG (`argos-rag-doc/v1`) par component_id.",
    )
    p_rag.add_argument("audit_dir", help="Dossier d'audit généré par Argos Architect (contenant dex/, dat/, daa/, specs/…).")
    p_rag.add_argument("--source", default=None, help="Dépôt source contenant `catalog-info.yaml` (et le commit Git).")
    p_rag.add_argument("--out", default=None, help="Dossier racine de sortie (défaut : <audit_dir>/rag).")
    p_rag.add_argument("--component-id", default=None, help="Identifiant du composant (sinon lu depuis catalog-info.yaml ou manifeste).")
    p_rag.add_argument("--system", default=None, help="Système Backstage/Argos (optionnel).")
    p_rag.add_argument("--owner", default=None, help="Équipe propriétaire (optionnel).")
    p_rag.add_argument("--commit", default=None, help="SHA de commit explicite (sinon lu via git rev-parse HEAD).")
    p_rag.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_sexp = sub.add_parser(
        "spec-export",
        help="Exporte OpenAPI 3.1, Structurizr DSL, FINOS CALM (`calm.json`) et/ou Backstage TechDocs (`techdocs/`).",
    )
    p_sexp.add_argument("target", help="Dossier specs/ existant (contenant work/) ou source (chemin/URL Git/manifeste).")
    p_sexp.add_argument("--out", default=None, help="Dossier de sortie (défaut: <target> si specs/, sinon ./audit-output/specs).")
    p_sexp.add_argument("--formats", default="openapi,structurizr", help="Formats séparés par virgule : openapi,structurizr,calm,techdocs.")
    p_sexp.add_argument("--project-name", default=None, help="Nom du projet dans les exports.")
    p_sexp.add_argument("--ref", default=None, help="Branche, tag ou commit cible si target est une source.")
    p_sexp.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_sdocx = sub.add_parser(
        "spec-docx",
        help="Génère le document Word (.docx) et les figures PNG à partir d'un dossier de spécifications.",
    )
    p_sdocx.add_argument("specs_dir", help="Dossier contenant 01-project-overview.md, 02-functional-specifications.md, 03-technical-specifications.md.")
    p_sdocx.add_argument("--project-name", default=None, help="Nom du projet affiché dans le document Word.")
    p_sdocx.add_argument("--audit-results", default=None, help="Chemin optionnel vers audit-results.json.")
    p_sdocx.add_argument("--no-audit-diagrams", action="store_true", help="Ne pas intégrer les diagrammes evidence/diagrams de l'audit lié.")
    p_sdocx.add_argument("--open", action="store_true", help="Ouvre specs-dashboard.html dans le navigateur.")
    p_sdocx.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_dos = sub.add_parser(
        "dossier",
        help="Consolide et harmonise un dossier complet Audit + Spécifications (.docx, HTML unifié, dossier-index.md).",
    )
    p_dos.add_argument("output_dir", help="Dossier contenant audit-results.json et/ou specs/.")
    p_dos.add_argument("--specs-dir", default=None, help="Chemin explicite vers le dossier specs/ (défaut: <output_dir>/specs).")
    p_dos.add_argument("--audit-results", default=None, help="Chemin explicite vers audit-results.json.")
    p_dos.add_argument("--project-name", default=None, help="Nom du projet forcé dans tous les livrables.")
    p_dos.add_argument("--convert-pdf", action="store_true", help="Convertit aussi les Word générés en PDF via soffice.")
    p_dos.add_argument(
        "--audience",
        choices=["full", "executive"],
        default="full",
        help="Profil Word : full (13 sections, défaut) ou executive (synthèse CODIR/CAT).",
    )
    p_dos.add_argument("--source", default=None, help="Dépôt source pour la validation croisée API/C4/preuves.")
    p_dos.add_argument("--baseline", default=None, help="Dossier baseline pour vérifier la reproductibilité du diff.")
    p_dos.add_argument("--no-strict-validation", action="store_true", help="N'interrompt pas la consolidation en cas d'écart QA croisé.")
    p_dos.add_argument("--open", action="store_true", help="Ouvre audit-dashboard.html (ou specs-dashboard.html) dans le navigateur.")
    p_dos.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_packs = sub.add_parser(
        "packs",
        help="Liste les packs YAML du référentiel ou recommande les packs adaptés à un dépôt (`recommend <source>`).",
    )
    p_packs.add_argument(
        "action",
        nargs="?",
        choices=["list", "recommend"],
        default="list",
        help="Action : list (défaut) ou recommend.",
    )
    p_packs.add_argument("source", nargs="?", default=None, help="Chemin local ou URL Git (requis pour `recommend`).")
    p_packs.add_argument("--ref", default=None, help="Branche, tag ou commit cible (pour `recommend`).")
    p_packs.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_issues = sub.add_parser(
        "export-issues",
        help="Exporte le plan de remédiation P0–P3 vers Jira CSV, CSV ou GitHub Issues Markdown.",
    )
    p_issues.add_argument("audit_results", help="Chemin vers audit-results.json.")
    p_issues.add_argument(
        "--format",
        choices=["jira-csv", "csv", "github-md"],
        default="jira-csv",
        help="Format cible (défaut : jira-csv).",
    )
    p_issues.add_argument("--out", default=None, help="Fichier de sortie (optionnel).")
    p_issues.add_argument("--priority", default=None, help="Priorités filtrées séparées par virgule (ex: P0,P1).")
    p_issues.add_argument("--quick-wins", action="store_true", help="Exporte uniquement les Quick Wins.")
    p_issues.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_ui = sub.add_parser(
        "ui",
        help="Lance le portail Web local « Argos Architect Studio » (wizard 3 étapes, galerie multi-projets & comparaison).",
    )
    p_ui.add_argument("--reports-dir", default="./audit-output", help="Répertoire racine des livrables (défaut : ./audit-output).")
    p_ui.add_argument("--host", default="127.0.0.1", help="Adresse d'écoute HTTP (défaut : 127.0.0.1).")
    p_ui.add_argument("--port", type=int, default=8096, help="Port HTTP local (défaut : 8096 ; 8095 est le dépôt de manifestes d'ARGOS).")
    p_ui.add_argument("--allow-exec", action="store_true", default=False, help="Autorise l'option outils externes depuis l'UI.")
    p_ui.add_argument("--open", action="store_true", help="Ouvre automatiquement l'interface Studio dans le navigateur.")

    p_dat = sub.add_parser(
        "dat",
        help="Génère, compare et gouverne les Dossiers d'Architecture Technique arc42 (Auto-DAT Engine).",
    )
    dat_sub = p_dat.add_subparsers(dest="dat_action", required=True)

    p_dat_gen = dat_sub.add_parser("generate", help="Génère un DAT arc42 qualifié (MD/HTML/Word/JSON) depuis le dépôt, une application multi-dépôts ou un instantané.")
    p_dat_gen.add_argument("source", nargs="?", default=None, help="Chemin local, URL Git ou manifeste myarchitec.applications.yml (ignoré si --from-snapshot).")
    p_dat_gen.add_argument("--out", default="./audit-output/dat", help="Dossier de sortie.")
    p_dat_gen.add_argument("--ref", default=None, help="Branche, tag ou commit cible.")
    p_dat_gen.add_argument("--applications", default=None, metavar="FICHIER", help="Manifeste YAML (myarchitec.applications.yml) listant les dépôts de l'application.")
    p_dat_gen.add_argument("--app", default=None, metavar="NOM", help="Nom de l'application cible à consolider en un unique DAT.")
    p_dat_gen.add_argument("--source", dest="sources", action="append", default=[], metavar="DEPOT", help="Dépôt membre de l'application (répétable ; accepte `source@ref`).")
    p_dat_gen.add_argument("--token-env", default=None, metavar="VAR", help="Nom de la variable d'environnement portant le jeton Git.")
    p_dat_gen.add_argument("--component-id", default=None, help="Identifiant composant explicite.")
    p_dat_gen.add_argument("--mapping-file", default=None, help="Registre YAML de mappings Git ↔ Déploiement.")
    p_dat_gen.add_argument("--octopus-url", default=None, help="URL de l'instance Octopus Deploy (lecture seule).")
    p_dat_gen.add_argument("--octopus-space", default=None, help="Space ID Octopus Deploy.")
    p_dat_gen.add_argument("--octopus-project", default=None, help="Project ID Octopus Deploy.")
    p_dat_gen.add_argument("--octopus-api-key-env", default="OCTOPUS_API_KEY", help="Variable d'env portant la clé API Octopus.")
    p_dat_gen.add_argument("--octopus-snapshot", default=None, help="Snapshot local JSON/YAML de déploiements (offline/CI).")
    p_dat_gen.add_argument("--from-snapshot", default=None, help="Régénère de façon reproductible depuis un dat-knowledge.json.")
    p_dat_gen.add_argument("--template", default=None, help="Chemin vers un template Handlebars personnalisé.")
    p_dat_gen.add_argument("--stale-days", type=int, default=7, help="Seuil de fraîcheur en jours (défaut : 7).")
    p_dat_gen.add_argument("--strict", action="store_true", help="Mode strict : refuse les affirmations sans preuve.")
    p_dat_gen.add_argument("--formats", default="md,html,json,docx", help="Formats séparés par virgule : md,html,json,docx.")
    p_dat_gen.add_argument("--open", action="store_true", help="Ouvre dat.html après génération.")
    p_dat_gen.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_dat_cmp = dat_sub.add_parser("compare", help="Compare deux instantanés dat-knowledge.json dans le temps.")
    p_dat_cmp.add_argument("baseline", help="Chemin vers dat-knowledge.json baseline.")
    p_dat_cmp.add_argument("current", help="Chemin vers dat-knowledge.json courant.")
    p_dat_cmp.add_argument("--out", default=None, help="Fichier dat-diff.md optionnel à écrire.")
    p_dat_cmp.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_dat_map = dat_sub.add_parser("mapping", help="Gère le registre validé de mappings Git ↔ Fournisseur de déploiement.")
    p_dat_map.add_argument("action", choices=["list", "propose", "validate", "reject"], help="Action sur le mapping.")
    p_dat_map.add_argument("--file", required=True, help="Chemin vers le registre YAML des mappings.")
    p_dat_map.add_argument("--component", default=None, help="Component ID Argos Architect.")
    p_dat_map.add_argument("--provider", default="octopus", help="Fournisseur de déploiement (défaut : octopus).")
    p_dat_map.add_argument("--instance-url", default=None, help="URL de l'instance de déploiement.")
    p_dat_map.add_argument("--space-id", default=None, help="Space ID Octopus.")
    p_dat_map.add_argument("--project-id", default=None, help="Project ID Octopus.")
    p_dat_map.add_argument("--reviewer", default="architect", help="Responsable de la proposition / validation.")
    p_dat_map.add_argument("--notes", default=None, help="Commentaire de traçabilité.")
    p_dat_map.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_graph = sub.add_parser(
        "graph",
        help="Construit ou migre un dossier vers le graphe de connaissances unifié AKM v2 (myarchitec-graph.json).",
    )
    graph_sub = p_graph.add_subparsers(dest="graph_action", required=True)
    for g_cmd, g_help in (
        ("build", "Construit myarchitec-graph.json depuis les livrables d'un dossier."),
        ("migrate", "Migre en lecture seule un dossier existant vers myarchitec-graph.json."),
    ):
        pg = graph_sub.add_parser(g_cmd, help=g_help)
        pg.add_argument("output_dir", help="Répertoire du dossier contenant les livrables JSON.")
        pg.add_argument("--out", default=None, help="Chemin du fichier myarchitec-graph.json à écrire.")
        pg.add_argument("--schema-version", choices=["2.0", "2.1"], default="2.1",
                        help="Version du graphe : 2.1 (défaut), ou 2.0 pour un outil antérieur, sans entités ni bases.")
        pg.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_imp = sub.add_parser(
        "impact-pr",
        help="Calcule l'impact architectural & documentaire (éléments STALE) d'une PR/commit sans LLM.",
    )
    p_imp.add_argument("repo", help="Chemin vers le dépôt Git local.")
    p_imp.add_argument("--baseline", required=True, help="Dossier baseline contenant myarchitec-graph.json (ou livrables JSON).")
    p_imp.add_argument("--base", default=None, help="Référence Git de base (défaut : premier parent de --head).")
    p_imp.add_argument("--head", default="HEAD", help="Référence Git cible (défaut : HEAD).")
    p_imp.add_argument("--current-audit", default=None, help="Fichier audit-results.json courant optionnel pour calculer le delta.")
    p_imp.add_argument("--current-dat", default=None, help="Fichier dat-knowledge.json courant optionnel pour calculer le delta.")
    p_imp.add_argument("--out", default=None, help="Dossier de sortie pour écrire pr-impact.json et pr-impact.md.")
    p_imp.add_argument("--apply-stale", action="store_true", help="Écrit dans --out les copies du graphe/registre avec statut STALE.")
    p_imp.add_argument("--fail-on-regression", action="store_true", help="Retourne le code 2 en cas de régression d'audit.")
    p_imp.add_argument("--fail-on-stale", action="store_true", help="Retourne le code 2 si au moins un élément devient STALE.")
    p_imp.add_argument("--fail-on-schema-risk", action="store_true",
                       help="Retourne le code 2 si la PR introduit un risque élevé sur les données (écart code/base, perte de données, migration déjà appliquée modifiée).")
    p_imp.add_argument("--no-data-impact", action="store_true", help="N'analyse pas les tables touchées.")
    p_imp.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_rev = sub.add_parser("review-pr", help="Avis d'un modèle sur le code qu'une PR change, chaque défaut étant contre-vérifié. Le code changé est envoyé au modèle.")
    p_rev.add_argument("repo", help="Chemin vers le dépôt Git local, avec tout son historique.")
    p_rev.add_argument("--base", required=True, help="Branche de destination de la PR, par exemple origin/main.")
    p_rev.add_argument("--head", default="HEAD", help="Commit relu (défaut : HEAD).")
    p_rev.add_argument("--out", required=True, help="Dossier de sortie : pr-review.md et pr-review.json. Le garder d'un passage à l'autre évite de relire ce qui n'a pas changé.")
    p_rev.add_argument("--known", default=None, metavar="DOSSIER", help="Dossier d'analyse de la branche principale : les risques déjà signalés ou rejetés n'y sont pas répétés.")
    p_rev.add_argument("--ai-budget", type=float, default=None, metavar="DOLLARS", help="Dépense maximale par passage (défaut : 1).")
    p_rev.add_argument("--ai-model", default=None, metavar="MODELE", help="Modèle demandé à Claude Code (défaut : le sien).")
    p_rev.add_argument("--ai-challenger", default=None, metavar="MODELE", help="Modèle chargé de réfuter chaque défaut (défaut : le même).")
    p_rev.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_val_dos = sub.add_parser(
        "validate-dossier",
        help="Exécute les 6 contrôles de validation croisée inter-livrables sur un dossier Argos Architect.",
    )
    p_val_dos.add_argument("output_dir", help="Dossier contenant les livrables Argos Architect.")
    p_val_dos.add_argument("--source", default=None, help="Chemin vers le dépôt source pour vérifier API/preuves.")
    p_val_dos.add_argument("--baseline", default=None, help="Dossier baseline pour vérifier la reproductibilité du diff.")
    p_val_dos.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_notes = sub.add_parser(
        "code-notes",
        help="Lectures du code par un LLM : plan de lecture, import, validation humaine.",
    )
    p_notes.add_argument("output_dir", help="Dossier des livrables (contient `code-notes.json`).")
    p_notes.add_argument("--source", default=None, help="Dépôt analysé ; nécessaire pour --plan et --import, et pour repérer les lectures périmées.")
    p_notes.add_argument("--plan", action="store_true", help="Affiche les prochains passages à lire et l'avancement.")
    p_notes.add_argument("--depth", choices=("quick", "standard", "full"), default=None, help="Budget de lecture : 600 lignes, 3 000 lignes ou tout le plan.")
    p_notes.add_argument("--changed", action="store_true", help="Avec --plan : seulement les lectures dont le code a changé.")
    p_notes.add_argument("--usage", action="store_true", help="Écrit `usage-llm.md` : lectures, refus et modèles, par document.")
    p_notes.add_argument("--import", dest="import_file", default=None, help="Fichier JSON de lectures (liste, ou objet avec `notes`).")
    p_notes.add_argument("--reader", default="", help="Nom du modèle qui a rédigé les lectures importées.")
    p_notes.add_argument("--validate", nargs="+", default=[], metavar="ID", help="Valide ces lectures (`all` pour toutes celles en attente, et le récit).")
    p_notes.add_argument("--reject", nargs="+", default=[], metavar="ID", help="Rejette ces lectures : elles quittent les documents.")
    p_notes.add_argument("--author", default="", help="Nom de la personne qui valide ou rejette.")
    p_notes.add_argument("--ref", default=None, help="Référence Git à lire.")
    p_notes.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_decide = sub.add_parser("decide", help="Trancher un choix d'architecture ou un correctif proposé par l'IA ; sans identifiant, liste les propositions.")
    p_decide.add_argument("output_dir", help="Dossier des livrables (contient `architecture-judgment.json`).")
    p_decide.add_argument("id", nargs="?", default="", help="Identifiant du choix (`O-…`) ou du risque corrigé.")
    which = p_decide.add_mutually_exclusive_group()
    which.add_argument("--option", type=int, default=None, help="Numéro de l'option retenue ; 1 pour retenir un correctif.")
    which.add_argument("--reject", action="store_true", help="Écarte la proposition : elle quitte les documents.")
    p_decide.add_argument("--author", default="", help="Nom de la personne qui tranche.")
    p_decide.add_argument("--reason", default="", help="Raison, reprise dans la décision.")

    p_sland = sub.add_parser(
        "system-landscape",
        help="Cartographie multi-dépôts généralisée (Kafka, HTTP/REST, BDD partagées et Backstage catalog-info.yaml).",
    )
    p_sland.add_argument("sources", nargs="+", help="Dossier(s) parent(s) ou chemins de dépôts.")
    p_sland.add_argument("--out", default=None, help="Dossier de sortie pour system-landscape.{json,md,mmd,html,docx}.")
    p_sland.add_argument("--no-discover", action="store_true", help="Traite chaque source directement sans découverte de sous-dépôts.")
    p_sland.add_argument("--json", action="store_true", help="Affiche la sortie JSON.")

    p_diff = sub.add_parser(
        "diff",
        help="Compare deux dossiers d'analyse (ou directement deux dépôts sources) avec schéma Mermaid diff.",
    )
    p_diff.add_argument("baseline_dir", help="Dossier d'analyse ou dépôt source de référence (baseline).")
    p_diff.add_argument("current_dir", help="Dossier d'analyse ou dépôt source courant à comparer.")
    p_diff.add_argument("--output", "--out", dest="output", default=None, help="Dossier de sortie pour arch-diff.{json,md,mmd,html}.")
    p_diff.add_argument(
        "--from-source",
        action="store_true",
        help="Force l'analyse préalable des deux chemins comme dépôts sources (détecté automatiquement sinon).",
    )
    p_diff.add_argument("--json", action="store_true", help="Affiche la sortie JSON complète.")

    args = parser.parse_args(argv)

    if args.command == "diff":
        import tempfile

        from myarchitec.report_mcp.arch_diff import compare_architecture_runs, has_comparable_artifacts

        def _unwrap_single_repo_dir(folder: Path) -> Path:
            if not folder.is_dir():
                return folder
            entries = [p for p in folder.iterdir() if not p.name.startswith(".")]
            if len(entries) == 1 and entries[0].is_dir():
                return entries[0]
            return folder

        try:
            b_in = Path(args.baseline_dir).expanduser().resolve()
            c_in = Path(args.current_dir).expanduser().resolve()
            need_b = bool(args.from_source) or (b_in.is_dir() and not has_comparable_artifacts(b_in))
            need_c = bool(args.from_source) or (c_in.is_dir() and not has_comparable_artifacts(c_in))

            with tempfile.TemporaryDirectory(prefix="myarchitec-diff-") as tmp_root:
                b_run = b_in
                c_run = c_in
                if need_b:
                    b_src = _unwrap_single_repo_dir(b_in)
                    b_run = Path(tmp_root) / "baseline"
                    run_analyze(source_path=str(b_src), output_dir=str(b_run), profile="full", allow_exec=False)
                    if not (b_run / "myarchitec-graph.json").is_file():
                        build_unified_graph(b_run)
                if need_c:
                    c_src = _unwrap_single_repo_dir(c_in)
                    c_run = Path(tmp_root) / "current"
                    run_analyze(source_path=str(c_src), output_dir=str(c_run), profile="full", allow_exec=False)
                    if not (c_run / "myarchitec-graph.json").is_file():
                        build_unified_graph(c_run)

                diff_res = compare_architecture_runs(b_run, c_run, output_dir=args.output)
        except AuditError as exc:
            if args.json:
                print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(diff_res, indent=2, ensure_ascii=False))
        else:
            s = diff_res["summary"]
            lines = [
                f"Diff d'architecture : {diff_res['baseline_dir']} -> {diff_res['current_dir']}",
                f"- Constats : +{s['findings_new']} nouveau(x) / -{s['findings_resolved']} résolu(s)",
                f"- Graphe AKM v2 : nœuds +{s['nodes_added']}/-{s['nodes_removed']}/~{s['nodes_modified']} · liens +{s['edges_added']}/-{s['edges_removed']}",
                f"- Surfaces : API +{s['endpoints_added']}/-{s['endpoints_removed']} · Topics +{s['topics_added']}/-{s['topics_removed']} · Tables modifiées : {s['tables_changed']}",
                f"- Ontologie : +{s['concepts_added']} concept(s) · dérives +{s['concept_drifts_new']}/-{s['concept_drifts_resolved']}",
            ]
            if s.get("score_delta") is not None:
                sign = "+" if float(s["score_delta"]) > 0 else ""
                lines.insert(1, f"- Maturité / CAT : {sign}{s['score_delta']} pts ({s.get('baseline_cat_verdict') or '—'} -> {s.get('current_cat_verdict') or '—'})")
            if diff_res.get("output_files"):
                for k, v in diff_res["output_files"].items():
                    lines.append(f"- Fichier {k.upper()} : {v}")
            print("\n".join(lines))
        return 0

    if args.command == "init":
        target = Path(args.path).expanduser() / CONFIG_FILENAME
        if not target.parent.is_dir():
            print(f"Erreur : `{target.parent}` n'est pas un dossier.", file=sys.stderr)
            return 1
        if target.exists():
            print(f"`{target}` existe déjà : il n'a pas été modifié.")
            return 0
        target.write_text(CONFIG_TEMPLATE, encoding="utf-8")
        print(f"Réglages créés -> {target}\n- Lancez ensuite : myarchitec analyze {args.path}")
        return 0

    if args.command == "apps":
        from myarchitec.common.application_scope import resolve_applications

        try:
            manifest_file = args.applications
            effective_source = args.source
            if manifest_file is None and _is_applications_manifest_file(effective_source):
                manifest_file = effective_source
                effective_source = None
            if effective_source is None and manifest_file is None and not args.sources:
                effective_source = "."
            specs = resolve_applications(
                source_path=effective_source,
                applications_file=manifest_file,
                sources=args.sources,
                app_name=args.app,
                token_env=args.token_env,
                include_singletons=args.include_singletons,
            )
        except AuditError as exc:
            if args.json:
                print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
            return 1

        payload_apps = {
            "count": len(specs),
            "applications": [s.as_dict() for s in specs],
        }
        if args.json:
            print(json.dumps(payload_apps, indent=2, ensure_ascii=False))
        elif not specs:
            print("Aucune application multi-dépôts détectée (utilisez --include-singletons pour inclure les dépôts autonomes).")
        else:
            print(f"{len(specs)} application(s) résolue(s) :")
            for spec in specs:
                meta = ", ".join(
                    p for p in (spec.origin, f"owner={spec.owner}" if spec.owner else None, f"system={spec.system}" if spec.system else None) if p
                )
                print(f"- {spec.title} (`{spec.name}`) [{meta}] : {len(spec.services)} service(s)")
                for svc in spec.services:
                    ref_s = f"@{svc.ref}" if svc.ref else ""
                    path_s = f" (subdir={svc.path})" if svc.path else ""
                    role_s = f" [{svc.role}]" if svc.role else ""
                    print(f"    • {svc.name}{role_s} -> {svc.source}{ref_s}{path_s}")
                if spec.deployment_repo:
                    d = spec.deployment_repo
                    ref_s = f"@{d.ref}" if d.ref else ""
                    print(f"    • {d.name} [déploiement] -> {d.source}{ref_s}")
        return 0

    if args.command == "analyze" and args.ai:
        return _analyze_with_ai(args)

    if args.command == "analyze":
        try:
            res_an = run_analyze(
                source_path=args.source,
                output_dir=args.out,
                profile=args.profile,
                audience=args.audience,
                ref=args.ref,
                packs=args.packs,
                allow_exec=args.allow_exec,
                strict=args.strict,
                open_browser=args.open,
                with_specs=True if args.with_specs else None,
                answers_path=args.answers,
                fresh=args.fresh,
                previous=args.previous,
                progress=None if args.json else lambda step: print(f"… {step}", file=sys.stderr, flush=True),
                applications_file=args.applications,
                app_name=args.app,
                sources=args.sources,
                token_env=args.token_env,
            )
        except AuditError as exc:
            if args.json:
                print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
                if args.source:
                    print(f"- Cible : {inspect_source_target(args.source)['label']}", file=sys.stderr)
            return 1

        if args.json:
            print(json.dumps(res_an, indent=2, ensure_ascii=False))
        else:
            print(
                f"Analyse terminée ({res_an['profile']}) -> {res_an['output_dir']}\n"
                f"- Cible : {res_an['detected']['label']}"
            )
            if res_an.get("primary_html"):
                print(f"- Portail principal : {res_an['primary_html']}")
            if res_an.get("index_path"):
                print(f"- Index dossier : {res_an['index_path']}")
            if res_an["profile"] == "portfolio":
                for label, key in (("Vue transverse Kafka", "kafka"), ("Vue transverse système", "system")):
                    files = res_an["artifacts"][key]
                    if files:
                        print(f"- {label} : " + ", ".join(files[f] for f in ("html", "docx") if f in files))
                if app_docs := res_an.get("application_docs"):
                    ok_apps = sum(1 for a in app_docs if not a.get("error"))
                    print(f"- Documents par application (DAA/DAT/DEX) : {ok_apps}/{len(app_docs)} -> {Path(res_an['output_dir']) / 'applications'}")
                projects = res_an["projects"]
                done = sum(1 for p in projects if not p["error"])
                print(f"- Documents par projet : {done} projet(s) terminé(s) sur {len(projects)} -> {Path(res_an['output_dir']) / 'projets'}")
            elif res_an["profile"] == "application":
                app = res_an["application"]
                print(f"- Application consolidée : {app['title']} ({len(app['services'])} dépôt(s)) -> 1 DAA, 1 DAT, 1 DEX")
            elif res_an["profile"] == "applications":
                print(f"- Applications consolidées : {len(res_an.get('application_docs') or [])} -> {Path(res_an['output_dir']) / 'applications'}")
            if answers := res_an["artifacts"].get("answers"):
                print(f"- Questions à compléter : {answers}")
            for note in res_an.get("notes") or []:
                print(f"- Attention : {note}")
            print(f"- Ouvrir dans Studio : myarchitec ui --reports-dir \"{Path(res_an['output_dir']).parent}\" --open")
            if res_an["artifacts"].get("synthesis_html"):
                print("\n".join(synthesis_lines(res_an["output_dir"])))
        return 0

    if args.command == "system-landscape":
        from myarchitec.repo_mcp.system_landscape import extract_system_landscape

        try:
            res_sl = extract_system_landscape(
                sources=args.sources,
                output_dir=args.out,
                discover=not args.no_discover,
            )
        except AuditError as exc:
            if args.json:
                print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(res_sl, indent=2, ensure_ascii=False))
        else:
            sm = res_sl["summary"]
            print(
                f"System Landscape : {sm['applications_count']} app(s), {sm['edges_count']} relation(s), "
                f"{sm['shared_datastores_count']} BDD partagée(s), {sm['findings_count']} constat(s)"
            )
        return 0

    if args.command == "review-pr":
        return _review_pr_command(args)

    if args.command == "impact-pr":
        try:
            res_imp = compute_documentation_impact(
                repo_path=args.repo,
                baseline_dir=args.baseline,
                base_ref=args.base,
                head_ref=args.head,
                current_audit_results_path=args.current_audit,
                current_dat_knowledge_path=args.current_dat,
                apply_stale=args.apply_stale,
                output_dir=args.out,
                data_impact=not args.no_data_impact,
            )
        except AuditError as exc:
            if args.json:
                print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
            return 1

        md_text = render_pr_impact_markdown(res_imp)
        if args.out:
            from myarchitec.common.redaction import contains_unredacted_secret

            out_p = Path(args.out).expanduser().resolve()
            out_p.mkdir(parents=True, exist_ok=True)
            json_file = out_p / "pr-impact.json"
            md_file = out_p / "pr-impact.md"
            serialized_json = json.dumps(res_imp, indent=2, ensure_ascii=False) + "\n"
            leaked_json = contains_unredacted_secret(serialized_json)
            if leaked_json:
                print(
                    f"Erreur [SECRET_EXPOSURE_BLOCKED]: Secret non masqué dans pr-impact.json ({', '.join(leaked_json)}).",
                    file=sys.stderr,
                )
                return 1
            json_file.write_text(serialized_json, encoding="utf-8")
            md_file.write_text(md_text, encoding="utf-8")
            res_imp["written_files"]["impact_json"] = str(json_file)
            res_imp["written_files"]["impact_md"] = str(md_file)

        if args.json:
            print(json.dumps(res_imp, indent=2, ensure_ascii=False))
        else:
            print(md_text, end="")

        s = res_imp["summary"]
        stale_total = s["stale_specs_count"] + s["stale_requirements_count"] + s["stale_adrs_count"]
        if args.fail_on_regression and s.get("has_audit_regression"):
            return 2
        if args.fail_on_stale and stale_total > 0:
            return 2
        if args.fail_on_schema_risk and s.get("schema_risks_high"):
            return 2
        return 0

    if args.command == "validate-dossier":
        try:
            res_cv = validate_dossier_consistency(
                output_dir=args.output_dir,
                source_path=args.source,
                baseline_dir=args.baseline,
            )
        except AuditError as exc:
            if args.json:
                print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
            return 1

        if args.json:
            print(json.dumps(res_cv, indent=2, ensure_ascii=False))
        else:
            sm = res_cv["summary"]
            print(
                f"Validation croisée : {'VALIDE' if res_cv['valid'] else 'ÉCHEC'} "
                f"({sm['passed']} réussis, {sm['failed']} échecs, {sm['skipped']} ignorés)"
            )
            for err in res_cv["errors"]:
                print(f"  [ERR] ({err['check']}) {err['message']}", file=sys.stderr)
            for w in res_cv["warnings"]:
                print(f"  [WARN] {w}")
        return 0 if res_cv["valid"] else 2

    if args.command == "graph":
        try:
            res_g = (
                migrate_dossier_to_graph(args.output_dir, output_path=args.out, schema_version=args.schema_version)
                if args.graph_action == "migrate"
                else build_unified_graph(args.output_dir, output_path=args.out, write_file=True, schema_version=args.schema_version)
            )
        except AuditError as exc:
            if args.json:
                print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(res_g, indent=2, ensure_ascii=False))
        else:
            gs = res_g["stats"]
            print(
                f"Graphe AKM v2 ({res_g['graph_id']}) -> {res_g['graph_path']}\n"
                f"- Nœuds : {gs['nodes_total']} · Arêtes : {gs['edges_total']} · Artefacts : {len(res_g['source_artifacts'])}"
            )
        return 0

    if args.command == "dat":
        from myarchitec.dat.generator import DAT_FORMATS
        from myarchitec.dat import (
            compare_dat_snapshots,
            generate_dat,
            manage_mapping_record,
            regenerate_dat_from_snapshot,
        )

        try:
            if args.dat_action == "generate":
                fmts = tuple(
                    f.strip().lower()
                    for f in str(args.formats).split(",")
                    if f.strip().lower() in DAT_FORMATS
                ) or DAT_FORMATS
                if args.from_snapshot:
                    res = regenerate_dat_from_snapshot(
                        snapshot_path=args.from_snapshot,
                        output_dir=args.out,
                        template_path=args.template,
                        formats=fmts,  # type: ignore[arg-type]
                    )
                elif args.applications or args.sources or args.app or _is_applications_manifest_file(args.source):
                    from myarchitec.application_docs import generate_application_dat

                    spec = _resolve_single_application_cli(
                        source=args.source,
                        applications_file=args.applications,
                        sources=args.sources,
                        app_name=args.app,
                        token_env=args.token_env,
                    )
                    res = generate_application_dat(
                        spec,
                        output_dir=args.out,
                        component_id=args.component_id,
                        mapping_file=args.mapping_file,
                        octopus_url=args.octopus_url,
                        octopus_space=args.octopus_space,
                        octopus_project=args.octopus_project,
                        octopus_api_key_env=args.octopus_api_key_env,
                        octopus_snapshot_path=args.octopus_snapshot,
                        template_path=args.template,
                        stale_after_days=args.stale_days,
                        strict_mode=args.strict,
                        formats=fmts,
                    )
                else:
                    res = generate_dat(
                        source_path=args.source or ".",
                        output_dir=args.out,
                        ref=args.ref,
                        component_id=args.component_id,
                        mapping_file=args.mapping_file,
                        octopus_url=args.octopus_url,
                        octopus_space=args.octopus_space,
                        octopus_project=args.octopus_project,
                        octopus_api_key_env=args.octopus_api_key_env,
                        octopus_snapshot_path=args.octopus_snapshot,
                        template_path=args.template,
                        stale_after_days=args.stale_days,
                        strict_mode=args.strict,
                        formats=fmts,  # type: ignore[arg-type]
                    )
                fill_toc_page_numbers(res.get("generated_files", {}).values())
                if args.open:
                    html_file = res.get("generated_files", {}).get("html")
                    _open_in_browser(Path(html_file) if html_file else Path(res["output_dir"]))
            elif args.dat_action == "compare":
                res = compare_dat_snapshots(args.baseline, args.current)
                if args.out:
                    out_p = Path(args.out).expanduser().resolve()
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    out_p.write_text(res["markdown"], encoding="utf-8")
                    res["diff_file"] = str(out_p)
            else:
                res = manage_mapping_record(
                    mapping_file=args.file,
                    action=args.action,
                    component_id=args.component,
                    provider=args.provider,
                    instance_url=args.instance_url,
                    space_id=args.space_id,
                    project_id=args.project_id,
                    actor=args.reviewer,
                    notes=args.notes,
                )
        except AuditError as exc:
            if args.json:
                print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
            return 1

        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        elif args.dat_action == "generate":
            comp_st = (res.get("completeness") or {}).get("status", "PARTIAL")
            print(
                f"DAT généré ({res['component_id']}) -> {res['output_dir']}\n"
                f"- Complétude : {comp_st} · Divergences : {res['divergences_count']}\n"
                f"- Instantané : {res['snapshot_hash']}\n"
                + "\n".join(f"- {k.upper()} : {v}" for k, v in (res.get("generated_files") or {}).items())
            )
        elif args.dat_action == "compare":
            print(res["markdown"])
        else:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0

    if args.command == "ui":
        from myarchitec.web_ui import run_studio_server

        run_studio_server(
            reports_dir=args.reports_dir,
            host=args.host,
            port=args.port,
            allow_exec=args.allow_exec,
            open_browser=args.open,
        )
        return 0

    if args.command == "packs":
        if args.action == "recommend":
            if not args.source:
                err_msg = "L'argument <source> est requis pour 'myarchitec packs recommend <source>'."
                if args.json:
                    print(json.dumps({"error": err_msg}, indent=2, ensure_ascii=False))
                else:
                    print(f"Erreur: {err_msg}", file=sys.stderr)
                return 1
            try:
                inv = collect_repository_inventory(source_path=args.source, ref=args.ref)
                heur = run_heuristics_scan(source_path=args.source, ref=args.ref, stack="auto")
                rec_packs = recommend_packs_for_inventory(inventory=inv, heuristics=heur)
                cat = load_requirements_catalog(profiles=rec_packs)
            except AuditError as exc:
                if args.json:
                    print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
                else:
                    print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
                return 1

            payload_rec = {
                "source": str(args.source),
                "recommended_packs": rec_packs,
                "requirements_count": cat["count"],
                "cat_blocking_count": sum(
                    1 for r in cat["catalog"]["requirements"] if r.get("gate") == "blocking_cat"
                ),
                "available_packs": list_requirement_packs(),
            }
            if args.json:
                print(json.dumps(payload_rec, indent=2, ensure_ascii=False))
            else:
                print(
                    f"Packs recommandés pour {args.source} : {', '.join(rec_packs)}\n"
                    f"- Total : {payload_rec['requirements_count']} exigences "
                    f"({payload_rec['cat_blocking_count']} bloquantes CAT)"
                )
            return 0

        packs_list = list_requirement_packs()
        payload_list = {
            "packs": packs_list,
            "total_requirements": sum(p["count"] for p in packs_list),
        }
        if args.json:
            print(json.dumps(payload_list, indent=2, ensure_ascii=False))
        else:
            print(f"Packs YAML disponibles ({len(packs_list)} packs, {payload_list['total_requirements']} exigences) :")
            for p in packs_list:
                tag_s = ", ".join(p["tags"])
                def_s = " [défaut]" if p["default"] else ""
                print(
                    f"- {p['name']}{def_s} : {p['count']} exigence(s), "
                    f"{p['blocking_cat_count']} CAT · tags: {tag_s}"
                )
        return 0

    if args.command == "export-issues":
        try:
            prio_list = (
                [p.strip().upper() for p in str(args.priority).split(",") if p.strip()]
                if args.priority
                else None
            )
            res_issues = export_remediation_issues(
                audit_results_path=args.audit_results,
                output_path=args.out,
                fmt=args.format,
                priorities=prio_list,
                quick_wins_only=args.quick_wins,
            )
        except AuditError as exc:
            if args.json:
                print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
            return 1

        if args.json:
            print(json.dumps(res_issues, indent=2, ensure_ascii=False))
        else:
            print(
                f"Export remédiation ({res_issues['format']}) -> {res_issues['output_path']} "
                f"({res_issues['exported_count']}/{res_issues['total_actions']} action(s))"
            )
        return 0

    if args.command == "dossier":
        try:
            res_dos = build_project_dossier(
                output_dir=args.output_dir,
                specs_dir=args.specs_dir,
                audit_results_path=args.audit_results,
                project_name=args.project_name,
                convert_pdf=args.convert_pdf,
                audience=args.audience,
                source_path=args.source,
                baseline_dir=args.baseline,
                strict_cross_validation=not args.no_strict_validation,
            )
        except AuditError as exc:
            if args.json:
                print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
            return 1

        fill_toc_page_numbers(Path(args.output_dir).expanduser().rglob("*.docx"))
        if args.open:
            html_target = (
                (res_dos.get("audit") or {}).get("generated_files", {}).get("html")
                or (res_dos.get("specs") or {}).get("html_path")
            )
            if html_target:
                _open_in_browser(Path(html_target))

        if args.json:
            print(json.dumps(res_dos, indent=2, ensure_ascii=False))
        else:
            print(
                f"Dossier consolidé ({res_dos['project_slug']}) -> {res_dos['index_path']}"
            )
            for part in ("specs", "audit"):
                for note in (res_dos.get(part) or {}).get("limitations") or []:
                    print(f"- Attention : {note}")
        return 0

    if args.command == "spec-docx":
        try:
            res_docx = generate_spec_docx(
                output_dir=args.specs_dir,
                project_name=args.project_name,
                audit_results_path=args.audit_results,
                include_audit_diagrams=not args.no_audit_diagrams,
            )
        except AuditError as exc:
            if args.json:
                print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
            return 1

        if args.open and res_docx.get("html_path"):
            _open_in_browser(Path(res_docx["html_path"]))

        if args.json:
            print(json.dumps(res_docx, indent=2, ensure_ascii=False))
        else:
            print(
                f"Specification DOCX -> {res_docx['docx_path']} "
                f"({res_docx['images_embedded']} figure(s) intégrée(s), dossier figures: {res_docx['figures_dir']})"
            )
        return 0

    if args.command == "spec-export":
        try:
            raw_formats = [f.strip().lower() for f in str(args.formats).split(",") if f.strip()]
            allowed_formats = ("openapi", "structurizr", "calm", "techdocs", "madr")
            valid_formats: list[Literal["openapi", "structurizr", "calm", "techdocs", "madr"]] = [
                f for f in raw_formats if f in allowed_formats
            ]  # type: ignore[assignment]
            if not valid_formats:
                valid_formats = ["openapi", "structurizr"]
            t_path = Path(args.target).expanduser()
            has_work = (t_path / "work" / "topology.json").is_file() and (t_path / "work" / "spec-surfaces.json").is_file()
            out_dir = Path(args.out) if args.out else (t_path if has_work else Path("./audit-output/specs"))
            src_arg = None if has_work and out_dir.resolve() == t_path.resolve() else args.target
            res_exp = export_spec_artifacts(
                output_dir=out_dir,
                source_path=src_arg,
                formats=valid_formats,
                project_name=args.project_name,
                ref=args.ref,
            )
        except AuditError as exc:
            if args.json:
                print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
            return 1

        if args.json:
            print(json.dumps(res_exp, indent=2, ensure_ascii=False))
        else:
            print(
                f"Spec Export ({res_exp['project_name']}) -> {', '.join(res_exp['formats'])} dans {res_exp['output_dir']}"
            )
        return 0

    if args.command == "supervision-candidates":
        from myarchitec.daa.nfr_candidates import propose_supervision_candidates, render_draft, write_drafts

        try:
            proposed = propose_supervision_candidates(args.source, ref=args.ref)
            files = write_drafts(proposed, args.out) if args.out else []
        except AuditError as exc:
            if args.json:
                print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps({**proposed, "files": files}, indent=2, ensure_ascii=False))
        elif files:
            print(f"{proposed['count']} exigence(s) candidate(s), à trier et à chiffrer par l'équipe :")
            for path in files:
                print(f"- {path}")
        elif proposed["count"]:
            print("\n".join(render_draft(c) for c in proposed["components"] if c["candidates"]))
        else:
            print("Aucune exigence candidate : rien de ce qu'Argos Supervisor sait mesurer n'a été lu dans ce code.")
        return 0

    if args.command == "supervision-manifest":
        from myarchitec.repo_mcp.supervision_export import export_supervision_manifests

        try:
            exported = export_supervision_manifests(
                args.source, ref=args.ref, component_id=args.component, output_dir=args.out,
            )
        except AuditError as exc:
            if args.json:
                print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(exported, indent=2, ensure_ascii=False))
        else:
            print(f"Manifestes : {exported['exported']} exporté(s), {exported['refused']} refusé(s)")
            for entry in exported["manifests"]:
                if entry["status"] == "exported":
                    print(f"- {entry['component_id']} ({entry['path']}) : {entry['content_hash']}")
                else:
                    print(f"- {entry['component_id'] or entry['path']} refusé : " + " ; ".join(entry["reasons"]))
            if exported["without_declaration"]:
                print("Sans argos-supervision.yaml : " + ", ".join(exported["without_declaration"]))
            if exported["files"]:
                print("Fichiers : " + ", ".join(exported["files"]))
        # Un refus fait échouer la commande : c'est ce qu'attend la publication en CI (A1.5).
        return 1 if exported["refused"] else 0

    if args.command == "publish-manifests":
        from myarchitec.common.manifest_publish import events_as_key_value_lines, publish_manifests

        published = publish_manifests(args.directory, args.repository, os.environ.get(args.token_env))
        if args.events_out:
            Path(args.events_out).write_text(events_as_key_value_lines(published["events"]), encoding="utf-8")
        if args.json:
            print(json.dumps(published, indent=2, ensure_ascii=False))
        else:
            print(
                f"Dépôt {published['repository']} : {published['published']} publié(s), "
                f"{published['already_published']} déjà présent(s), {published['refused']} refusé(s)"
            )
            for entry in published["results"]:
                detail = entry.get("reason") or f"{entry['location']} (signature : {entry.get('signature')})"
                print(f"- {entry.get('component_id') or entry['file']} : {entry['status']} — {detail}")
        return 1 if published["refused"] else 0

    if args.command == "rag-export":
        from myarchitec.common.rag_export import export_rag_corpus

        try:
            exported = export_rag_corpus(
                args.audit_dir,
                output_dir=args.out,
                source_path=args.source,
                component_id=args.component_id,
                system=args.system,
                owner=args.owner,
                commit=args.commit,
            )
        except AuditError as exc:
            if args.json:
                print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(f"Erreur : {exc.message}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(exported, indent=2, ensure_ascii=False))
        else:
            print(
                f"Export Argos RAG ({exported['component_id']} @ {exported['commit']}) : "
                f"{exported['exported_count']} document(s) exporté(s), {exported['removed_count']} retiré(s) -> {exported['output_dir']}"
            )
        return 0

    if args.command == "kafka-landscape":
        from myarchitec.repo_mcp.kafka_landscape import extract_kafka_landscape

        try:
            land = extract_kafka_landscape(
                args.sources, output_dir=args.out, formats=args.format.split(","),
                extra_excludes=args.exclude, discover=not args.no_discover,
                trace_topic=args.trace, cluster_snapshot_path=args.cluster_snapshot,
            )
        except (AuditError, ValueError) as exc:
            if args.json:
                payload = exc.to_dict() if isinstance(exc, AuditError) else {"error": str(exc)}
                print(json.dumps(payload, indent=2, ensure_ascii=False))
            else:
                print(f"Erreur : {getattr(exc, 'message', exc)}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(land, indent=2, ensure_ascii=False))
            return 0
        s = land["summary"]
        print(
            f"Vue transverse Kafka -> {s['repositories']} dépôt(s) dont {s['repositories_with_kafka']} avec Kafka, "
            f"{s['applications']} application(s), {s['topics']} topic(s), {s['consumer_groups']} groupe(s), "
            f"{s['unresolved']} appel(s) non résolu(s)"
        )
        for f in land["findings"]:
            if f["severity"] != "info":
                print(f"- [{f['severity']}] {f['code']} {f['subject']} : {f['message']}")
        info = s["findings"]["info"]
        if info:
            print(f"- {info} constat(s) d'information dans le rapport")
        for r in land["repositories"]:
            if r.get("error"):
                print(f"- dépôt non lu : {r['name']} ({r['error']})")
        if land.get("trace"):
            tr = land["trace"]
            print(
                f"Trace '{tr['start_topic']}' -> {tr['paths_count']} chemin(s), "
                f"destinations finales : {', '.join(tr['final_destinations']) or '—'}"
            )
        print("Fichiers : " + ", ".join(land["artifacts"].values()))
        return 0

    if args.command == "dex":
        from myarchitec.application_docs import generate_application_dex
        from myarchitec.dex import generate_dex

        try:
            fmts_dex = None if args.formats is None else [f.strip() for f in args.formats.split(",") if f.strip()]
            if args.applications or args.sources or args.app or _is_applications_manifest_file(args.source):
                spec = _resolve_single_application_cli(
                    source=args.source,
                    applications_file=args.applications,
                    sources=args.sources,
                    app_name=args.app,
                    token_env=args.token_env,
                )
                dex = generate_application_dex(spec, args.out, data_path=args.data, formats=fmts_dex)
            else:
                if not args.source:
                    raise AuditError(ErrorCode.INVALID_INPUT, "Un chemin `<source>`, `--source` ou `--applications` est requis.")
                dex = generate_dex(args.source, args.out, ref=args.ref, project_name=args.project_name, data_path=args.data,
                                   formats=fmts_dex)
        except AuditError as exc:
            if args.json:
                print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
            return 1
        fill_toc_page_numbers(dex["generated_files"].values())
        s = dex["summary"]
        failed = args.fail_on_blocking and bool(s["blocking"])
        if args.json:
            print(json.dumps(dex, indent=2, ensure_ascii=False))
            return 2 if failed else 0
        print(f"Dossier d'exploitation -> {', '.join(v for n, v in dex['generated_files'].items() if n != 'template')}")
        print(f"- {s['verdict']} : {s['score']} %, {len(s['blocking'])} point(s) bloquant(s), {s['missing_fields']} champ(s) à renseigner, dont {s['deferred_fields']} secondaires")
        for issue in s["blocking"]:
            print(f"  - {issue}")
        if template := dex["generated_files"].get("template"):
            print(f"- À compléter : {template}, puis à placer à la racine du dépôt")
        return 2 if failed else 0

    if args.command in ("data-model", "daa"):
        try:
            if args.command == "daa":
                from myarchitec.application_docs import generate_application_daa
                from myarchitec.daa import generate_daa

                fmts_daa = None if args.formats is None else [f.strip() for f in args.formats.split(",") if f.strip()]
                if args.applications or args.sources or args.app or _is_applications_manifest_file(args.source):
                    spec = _resolve_single_application_cli(
                        source=args.source,
                        applications_file=args.applications,
                        sources=args.sources,
                        app_name=args.app,
                        token_env=args.token_env,
                    )
                    daa = generate_application_daa(spec, args.out, formats=fmts_daa)
                else:
                    if not args.source:
                        raise AuditError(ErrorCode.INVALID_INPUT, "Un chemin `<source>`, `--source` ou `--applications` est requis.")
                    daa = generate_daa(args.source, args.out, ref=args.ref, project_name=args.project_name,
                                       formats=fmts_daa)
            else:
                from myarchitec.repo_mcp.data_model import extract_data_model

                model = extract_data_model(args.source, ref=args.ref, output_dir=args.out)
        except AuditError as exc:
            if args.json:
                print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
            return 1
        if args.command == "daa":
            fill_toc_page_numbers(daa["generated_files"].values())
            if args.json:
                print(json.dumps(daa, indent=2, ensure_ascii=False))
                return 0
            s = daa["summary"]
            print(f"Dossier d'architecture applicative -> {', '.join(daa['generated_files'].values())}")
            print(f"- {s['domains']} domaine(s), {s['components']} composant(s), {s['endpoints']} point(s) d'entrée")
            print(f"- {s['entities']} entité(s), {s['mismatches']} écart(s) avec le schéma, {s['questions']} question(s) ouverte(s)")
            return 0
        s = model["summary"]
        failed = args.fail_on_mismatch and s["mismatches_high"] > 0
        if args.json:
            print(json.dumps(model, indent=2, ensure_ascii=False, default=str))
            return 2 if failed else 0
        print(f"Modèle de données -> {s['entities']} entité(s), {s['relations']} relation(s), {s['schemas']} schéma(s) lu(s)")
        for m in model["mismatches"][:20]:
            print(f"- [{m['severity']}] {m['label']} : {m['table']}{'.' + m['column'] if m['column'] else ''}"
                  f" ({m['code_evidence'] or m['schema_evidence']})")
        if s["mismatches"] > 20:
            print(f"- … {s['mismatches'] - 20} autre(s) écart(s) dans le JSON")
        if s["limits"]:
            print(f"Relevé partiel : {s['limits']} élément(s) non résolu(s), listés dans le JSON")
        print("Fichiers : " + ", ".join([*model["artifacts"]["mmd_files"], model["artifacts"]["json"]]))
        return 2 if failed else 0

    if args.command == "decide":
        try:
            return _decide_command(args)
        except AuditError as exc:
            print(f"Erreur : {exc.message}", file=sys.stderr)
            return 1
    if args.command == "code-notes":
        try:
            return _code_notes_command(args)
        except AuditError as exc:
            print(f"Erreur : {exc.message}", file=sys.stderr)
            return 1

    if args.command == "kafka-flow":
        from myarchitec.repo_mcp.kafka_flow import extract_kafka_flow

        try:
            graph = extract_kafka_flow(
                args.source, ref=args.ref, output_dir=args.out, render_png=args.png,
                focus_services=args.service, topic_prefix=args.topic_prefix, group=args.group,
                trace=args.trace, hide_internal=args.hide_internal, render_dot_file=args.dot,
            )
        except AuditError as exc:
            if args.json:
                print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(graph, indent=2, ensure_ascii=False))
            return 0
        print(f"Flux Kafka -> {len(graph['services'])} service(s), {len(graph['topics'])} topic(s)")
        for svc in graph["services"]:
            db = svc["database"]
            db_txt = "BDD : " + ", ".join(db["technologies"]) if db["detected"] else "BDD : aucun accès lu"
            print(
                f"- {svc['name']} : produit {svc['produces'] or '—'}, consomme {svc['consumes'] or '—'} ; {db_txt}"
                + (f" ; {svc['unresolved']} appel(s) sans nom" if svc["unresolved"] else "")
            )
        if not graph["coverage"]["complete"]:
            print("Relevé partiel : " + " ; ".join(graph["coverage"]["reasons"]))
        if graph.get("trace"):
            tr = graph["trace"]
            print(
                f"Trace '{tr['start_topic']}' -> {tr['paths_count']} chemin(s), "
                f"destinations finales : {', '.join(tr['final_destinations']) or '—'}"
            )
        files = (
            graph["artifacts"]["mmd_files"]
            + graph["artifacts"].get("dot_files", [])
            + graph["artifacts"]["png_files"]
            + graph["artifacts"]["json_files"]
        )
        print("Fichiers : " + ", ".join(files))
        return 0

    if args.command == "spec-discover":
        try:
            if args.bootstrap_draft or args.render_docs:
                boot_res = bootstrap_spec_workspace(
                    source_path=args.source,
                    output_dir=args.out,
                    ref=args.ref,
                    audit_results_path=args.audit_results,
                    max_items_per_category=args.max_items,
                    render_initial_docs=args.render_docs,
                )
                out_dir = Path(args.out).expanduser().resolve()
                payload: dict[str, Any] = {
                    "topology": boot_res["topology"],
                    "applications_count": boot_res["applications_count"],
                    "recommended_skills": boot_res["recommended_skills"],
                    "surface_counts": boot_res["surface_counts"],
                    "topology_file": boot_res["files"]["topology"],
                    "surfaces_file": boot_res["files"]["surfaces"],
                    "draft_file": boot_res["files"]["draft"],
                    "rendered": boot_res["rendered"],
                    "audit_results_linked": args.audit_results,
                }
            else:
                topo = discover_project_topology(args.source, ref=args.ref)
                surf = extract_specification_surfaces(
                    args.source,
                    ref=args.ref,
                    max_items_per_category=args.max_items,
                )
                out_dir = prepare_output_dir(Path(args.out), create_evidence=False)
                work_dir = out_dir / "work"
                work_dir.mkdir(parents=True, exist_ok=True)
                topo_file = work_dir / "topology.json"
                surf_file = work_dir / "spec-surfaces.json"
                topo_file.write_text(json.dumps(topo, indent=2, ensure_ascii=False), encoding="utf-8")
                surf_file.write_text(json.dumps(surf, indent=2, ensure_ascii=False), encoding="utf-8")
                payload = {
                    "topology": topo["topology"],
                    "applications_count": len(topo["applications"]),
                    "applications": [a["name"] for a in topo["applications"]],
                    "recommended_skills": topo["recommended_skills"],
                    "surface_counts": surf["counts"],
                    "topology_file": str(topo_file),
                    "surfaces_file": str(surf_file),
                    "audit_results_linked": args.audit_results,
                }

            export_formats: list[Literal["openapi", "structurizr"]] = []
            if args.export_openapi:
                export_formats.append("openapi")
            if args.export_structurizr:
                export_formats.append("structurizr")
            if export_formats:
                payload["exports"] = export_spec_artifacts(
                    output_dir=out_dir,
                    formats=export_formats,
                )["artifacts"]
        except AuditError as exc:
            if args.json:
                print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
            return 1

        if args.json:
            print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            apps_txt = ", ".join(payload.get("applications") or [])
            print(
                f"Specification Discovery -> topologie={payload['topology']} "
                f"({payload['applications_count']} app(s)" + (f": {apps_txt}" if apps_txt else "") + ")\n"
                f"- Skills recommandés : {', '.join(payload['recommended_skills'])}\n"
                f"- Surfaces extraites : {payload['surface_counts']}\n"
                f"- Fichiers work : {payload['topology_file']}, {payload['surfaces_file']}"
            )
        return 0

    if args.command == "kex-probe":
        exported = (
            export_compact_skill_file(args.export_skill, kind=args.skill_kind)
            if args.export_skill
            else None
        )
        if args.skill_only:
            skill_obj = build_kex_spec_skill() if args.skill_kind == "specs" else build_kex_compact_skill()
            payload: dict[str, Any] = {"skill": skill_obj}
            if exported:
                payload["exported"] = exported
            if args.json:
                print(json.dumps(payload, indent=2, ensure_ascii=False))
            else:
                print(
                    f"Compétence Argos Supervisor : {payload['skill']['char_count']}/{payload['skill']['max_chars']} car."
                    + (f" -> {exported['exported_path']}" if exported else "")
                )
            return 0

        res_probe = probe_kex_integration(
            args.kex_url,
            args.api_key,
            connection_name=args.connection,
        )
        if exported:
            res_probe["exported"] = exported
        if args.import_skills:
            imp_res = import_kex_skills(
                args.kex_url,
                args.api_key,
                connection_name=args.connection,
            )
            res_probe["skills_import"] = imp_res
            res_probe["ok"] = bool(res_probe["ok"] and imp_res["ok"])
            if imp_res.get("error"):
                res_probe["errors"].append(imp_res["error"])
            elif imp_res["proposed_count"]:
                res_probe["next_steps"] = [s for s in res_probe["next_steps"] if "--import-skills" not in s]
                res_probe["next_steps"].append("Approuver les compétences proposées dans Argos Supervisor (Compétences).")
        if args.json:
            print(json.dumps(res_probe, indent=2, ensure_ascii=False))
        else:
            skills_msg = ""
            if "skills_import" in res_probe:
                imp = res_probe["skills_import"]
                skills_msg = f", skills_proposées={imp['proposed_count']}/{len(imp['outcomes'])}"
            print(
                f"Argos Supervisor ({res_probe['kex_url']}) -> connexion '{res_probe['connection_name']}': "
                f"trouvée={res_probe['server_found']}, initialisée={res_probe['initialized']}, "
                f"outils={res_probe['tools_count']}/{res_probe['tools_reported']}{skills_msg}"
            )
            approved = res_probe["skills_approved"]
            print(
                "  Compétences approuvées : "
                + ("inconnu" if approved is None else f"{len(approved)}/{res_probe['skills_published']}")
            )
            if budget := res_probe["token_budget"]:
                print(f"  Jetons aujourd'hui : {budget['used_today']} / {budget['daily_limit'] or 'sans plafond'}")
            for err in res_probe["errors"]:
                print(f"  - {err}", file=sys.stderr)
            for warning in res_probe["warnings"]:
                print(f"  ! {warning}")
            for step in res_probe["next_steps"]:
                print(f"  > {step}")
        return 0 if res_probe["ok"] else 1

    if args.command == "mcp":
        from myarchitec.unified_mcp.server import create_unified_server

        profile: Literal["strict-read-only", "read-only", "full"] = "full" if args.allow_exec else args.profile
        server = create_unified_server(profile=profile, toolsets=args.toolsets)
        run_mcp_server(server, args)
        return 0

    if args.command == "doctor":
        report = run_doctor()
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            _print_doctor_human(report)
        return 0 if report["core_ok"] else 1

    if args.command == "pre-audit":
        try:
            summary = run_pre_audit(
                source_path=args.source,
                output_dir=args.out,
                ref=args.ref,
                referential_path=args.referential,
                allow_exec=args.allow_exec,
                allow_build=args.allow_build,
                baseline=args.baseline,
                fail_on_cycles=args.fail_on_cycles,
                fail_on_secrets=args.fail_on_secrets,
                fail_on_regression=args.fail_on_regression,
                pre_evaluate=not args.no_pre_evaluate,
                arch_doc_paths=args.arch_doc or (),
                packs=args.packs,
                render_report=not args.no_report,
                audience=args.audience,
                convert_pdf=args.convert_pdf,
            )
        except AuditError as exc:
            if args.json:
                print(json.dumps(exc.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
            return 1

        fill_toc_page_numbers((summary.get("files") or {}).values())
        if args.open:
            html_out = summary.get("files", {}).get("synthesis_html") or summary.get("files", {}).get("html")
            open_target = Path(html_out) if html_out and Path(html_out).is_file() else Path(summary["output_dir"])
            _open_in_browser(open_target)

        if args.json:
            print(json.dumps(summary, indent=2, ensure_ascii=False))
        else:
            m = summary["metrics"]
            files_out = summary.get("files") or {}
            deliverable_lines = ""
            if files_out.get("docx"):
                deliverable_lines += f"\n- Word (.docx) : {files_out['docx']}"
            if files_out.get("html"):
                deliverable_lines += f"\n- Portail HTML : {files_out['html']}"
            if files_out.get("md"):
                deliverable_lines += f"\n- Markdown : {files_out['md']}"
            if files_out.get("pdf"):
                deliverable_lines += f"\n- PDF : {files_out['pdf']}"
            for note in (summary.get("report") or {}).get("limitations") or []:
                deliverable_lines += f"\n- Attention : {note}"
            print(
                f"Pre-audit {summary['audit_id']} -> {summary['output_dir']}\n"
                f"- Packs : {', '.join(m.get('active_packs') or ['custom'])} ({m.get('requirements_count', 0)} exigences, {m.get('cat_blocking_count', 0)} bloquantes CAT)\n"
                f"- Cycles : {m['module_cycles']} module(s), {m['package_cycles']} package(s)\n"
                f"- Alertes secrets : {m['secret_alerts']}\n"
                f"- Indices heuristiques : {m['heuristics_total_hits']}\n"
                f"- Pré-évaluation : {m.get('pre_evaluated_requirements', 0)} exigence(s), {m.get('candidate_findings', 0)} constat(s) candidat(s) à confirmer\n"
                f"- Portes qualité : {'OK' if summary['gates_passed'] else 'ÉCHEC: ' + '; '.join(summary['gate_failures'])}"
                f"{deliverable_lines}"
            )
            if files_out.get("synthesis_html"):
                print("\n".join(synthesis_lines(summary["output_dir"])))
        return 0 if summary["gates_passed"] else 2

    res = run_setup(
        client=args.client,
        mode=args.mode,
        profile=args.profile,
        target_dir=args.target_dir,
        output_config=args.output_config,
        install_skill=not args.no_install_skill,
        dry_run=args.dry_run,
        skills=args.skills,
        scope=args.scope,
        transport=args.transport,
        http_url=args.http_url,
        write_instructions=args.write_instructions,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
