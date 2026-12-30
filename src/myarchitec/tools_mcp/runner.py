"""Exécution isolée d'outils externes, détection des binaires et archivage expurgé."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any

from myarchitec.common.redaction import mask_secret, redact_text
from myarchitec.common.workspace import prepare_output_dir

KNOWN_TOOLS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("git", ("--version",), "Résolution des dépôts Git et création de worktrees"),
    ("gitleaks", ("version",), "Détection de secrets"),
    ("trufflehog", ("--version",), "Détection étendue de secrets (incluant historique Git)"),
    ("semgrep", ("--version",), "Analyse statique SAST multi-langages"),
    ("trivy", ("--version",), "Scan vulnérabilités CVE, dépendances et misconfigs"),
    ("osv-scanner", ("--version",), "Scan vulnérabilités transitives OSV (Maven/NuGet/lockfiles)"),
    ("syft", ("version",), "Génération SBOM CycloneDX / SPDX"),
    ("hadolint", ("--version",), "Linter sécurité et bonnes pratiques Dockerfile"),
    ("mvn", ("--version",), "Build / tests ArchUnit Java Maven"),
    ("gradle", ("--version",), "Build / tests ArchUnit Java Gradle"),
    ("dotnet", ("--version",), "Build / tests NetArchTest .NET"),
    ("mmdc", ("--version",), "Rendu PNG des diagrammes Mermaid"),
    ("soffice", ("--version",), "Conversion LibreOffice DOCX -> PDF"),
)


@dataclass(frozen=True)
class CommandExecution:
    """Résultat d'une commande exécutée dans un workspace isolé (sorties masquées)."""

    command: str
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool = False


def list_tools_status(
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, Any]:
    """Détecte en lecture seule les binaires disponibles et leurs versions."""
    tools: list[dict[str, Any]] = []
    for name, ver_args, role in KNOWN_TOOLS:
        exe = which_fn(name)
        if not exe:
            tools.append(
                {
                    "name": name,
                    "available": False,
                    "path": None,
                    "version": None,
                    "role": role,
                }
            )
            continue

        version_str: str | None = None
        try:
            proc = run_fn(
                [exe, *ver_args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
            raw = (proc.stdout or proc.stderr or "").strip()
            if raw:
                first_line = raw.splitlines()[0].strip()
                version_str = redact_text(first_line).text[:120]
        except (OSError, subprocess.SubprocessError):
            version_str = None

        tools.append(
            {
                "name": name,
                "available": True,
                "path": exe,
                "version": version_str,
                "role": role,
            }
        )

    available_names = [t["name"] for t in tools if t["available"]]
    return {
        "tools": tools,
        "available_count": len(available_names),
        "available_tools": available_names,
    }


def _redact_json(node: Any) -> Any:
    if isinstance(node, str):
        return redact_text(node).text
    if isinstance(node, list):
        return [_redact_json(item) for item in node]
    if isinstance(node, dict):
        # La clé dit parfois seule qu'une valeur est un secret : `{"password": "…"}`.
        return {
            k: mask_secret(v) if isinstance(v, str) and (safe := redact_text(v).text) == v and redact_text(f'"{k}": "{v}"').redaction_count
            else safe if isinstance(v, str) else _redact_json(v)
            for k, v in node.items()
        }
    return node


def redact_output(text: str) -> str:
    """Masque les secrets d'une sortie d'outil. Une sortie JSON le reste.

    Masquée comme du texte, `\\"password=…\\"` perd l'échappement de son guillemet : le JSON devient illisible et tous les
    résultats du scanner disparaissent.
    """
    safe = redact_text(text).text
    if safe == text or not text.lstrip().startswith(("{", "[")):
        return safe
    try:
        return json.dumps(_redact_json(json.loads(text)), indent=2, ensure_ascii=False)
    except json.JSONDecodeError:
        pass
    lines = []
    for line in text.splitlines():  # JSONL
        try:
            lines.append(json.dumps(_redact_json(json.loads(line)), ensure_ascii=False))
        except json.JSONDecodeError:
            lines.append(redact_text(line).text)
    # Un secret peut courir sur plusieurs lignes d'un texte qui n'est pas du JSON.
    return redact_text("\n".join(lines)).text if any(not ln.startswith(("{", "[")) for ln in lines if ln.strip()) else "\n".join(lines)


def run_command_isolated(
    cmd: list[str],
    cwd: Path,
    timeout_sec: int = 120,
) -> CommandExecution:
    """Exécute un binaire sans shell, capture stdout/stderr et masque tout secret."""
    start = time.monotonic()
    cmd_str = redact_text(" ".join(cmd)).text
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            shell=False,
            check=False,
        )
        elapsed = int((time.monotonic() - start) * 1000)
        return CommandExecution(
            command=cmd_str,
            exit_code=proc.returncode,
            stdout=redact_output(proc.stdout or ""),
            stderr=redact_text(proc.stderr or "").text,
            duration_ms=elapsed,
            timed_out=False,
        )
    except subprocess.TimeoutExpired as exc:
        elapsed = int((time.monotonic() - start) * 1000)
        stdout_raw = exc.stdout if isinstance(exc.stdout, str) else ""
        stderr_raw = exc.stderr if isinstance(exc.stderr, str) else ""
        return CommandExecution(
            command=cmd_str,
            exit_code=124,
            stdout=redact_output(stdout_raw),
            stderr=redact_text(stderr_raw or f"Timeout après {timeout_sec}s").text,
            duration_ms=elapsed,
            timed_out=True,
        )


def save_tool_artifact(output_dir: Path, filename: str, content: str) -> Path:
    """Expurge les secrets puis écrit l'artefact dans `<output_dir>/evidence/tools/`."""
    out = prepare_output_dir(output_dir)
    tools_dir = out / "evidence" / "tools"
    tools_dir.mkdir(parents=True, exist_ok=True)
    target = tools_dir / filename
    safe_content = redact_output(content)
    target.write_text(safe_content, encoding="utf-8")
    return target
