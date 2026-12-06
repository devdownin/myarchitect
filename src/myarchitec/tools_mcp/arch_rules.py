"""Adaptateurs de règles d'architecture (`ArchUnit`, `NetArchTest` et règles statiques)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
from typing import Any, Literal

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.models import EvidenceType
from myarchitec.common.workspace import IsolatedWorkspace, prepare_output_dir, resolve_source
from myarchitec.repo_mcp.architecture import build_architecture_map
from myarchitec.repo_mcp.dependencies import extract_dependency_graph

from .runner import CommandExecution, run_command_isolated, save_tool_artifact


def _detect_native_arch_tests(workdir: Path) -> dict[str, Any]:
    resolved_workdir = workdir.resolve()
    java_arch_files: list[str] = []
    dotnet_arch_files: list[str] = []
    has_archunit_dep = False
    has_netarch_dep = False

    for path in iter_audit_files(resolved_workdir):
        rel = path.relative_to(resolved_workdir).as_posix()
        name_lower = path.name.lower()
        text = path.read_text(encoding="utf-8", errors="replace")

        if name_lower in ("pom.xml", "build.gradle", "build.gradle.kts") and "archunit" in text.lower():
            has_archunit_dep = True
        if path.suffix.lower() == ".csproj" and (
            "netarchtest" in text.lower() or "archunitnet" in text.lower()
        ):
            has_netarch_dep = True

        if path.suffix.lower() == ".java" and (
            "archunit" in text.lower() or "arch" in path.stem.lower()
        ):
            java_arch_files.append(rel)
        if path.suffix.lower() == ".cs" and (
            "netarchtest" in text.lower()
            or "archunitnet" in text.lower()
            or "arch" in path.stem.lower()
        ):
            dotnet_arch_files.append(rel)

    return {
        "has_archunit_dep": has_archunit_dep,
        "java_arch_files": java_arch_files,
        "has_netarch_dep": has_netarch_dep,
        "dotnet_arch_files": dotnet_arch_files,
    }


def execute_architecture_rules(
    source_path: str | Path,
    output_dir: str | Path,
    stack: Literal["auto", "java", "dotnet", "all"] = "auto",
    ref: str | None = None,
    allow_exec: bool = False,
    allow_build: bool = False,
    timeout_sec: int = 300,
    extra_excludes: Sequence[str] = (),
    which_fn: Callable[[str], str | None] = shutil.which,
    exec_fn: Callable[[list[str], Path, int], CommandExecution] = run_command_isolated,
) -> dict[str, Any]:
    """Évalue les règles statiques `ARCH-001..004` et exécute ArchUnit/NetArchTest si autorisé."""
    if not allow_exec:
        raise AuditError(
            ErrorCode.EXECUTION_NOT_AUTHORIZED,
            "Exécution refusée : relancer `myarchitec-tools-mcp` avec `--allow-exec`.",
        )

    descriptor = resolve_source(source_path, ref=ref, extra_excludes=extra_excludes)
    out = prepare_output_dir(
        Path(output_dir),
        source_root=Path(descriptor.resolved_root) if descriptor.resolved_root else None,
    )
    audit_id = f"AUD-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
    limitations: list[str] = []
    native_executions: list[dict[str, Any]] = []

    with IsolatedWorkspace(descriptor, extra_excludes=extra_excludes) as workdir:
        deps = extract_dependency_graph(
            workdir, granularity="both", extra_excludes=extra_excludes
        )
        arch = build_architecture_map(
            workdir, output_dir=None, render_png=False, extra_excludes=extra_excludes
        )

        mod_cycles = deps.get("module_graph", {}).get("cycles", [])
        pkg_cycles = deps.get("package_graph", {}).get("cycles", [])
        leaks = arch.get("layer_leak_signals", [])
        domain_leaks = [s for s in leaks if s["kind"] == "domain_depends_on_framework_or_orm"]
        ctrl_leaks = [s for s in leaks if s["kind"] == "controller_references_persistence"]

        static_rules = [
            {
                "rule_id": "ARCH-001",
                "req_id": "STD-001",
                "title": "Aucune dépendance circulaire entre modules",
                "passed": len(mod_cycles) == 0,
                "violations": mod_cycles,
            },
            {
                "rule_id": "ARCH-002",
                "req_id": "STD-001",
                "title": "Aucune dépendance circulaire entre packages/namespaces",
                "passed": len(pkg_cycles) == 0,
                "violations": pkg_cycles,
            },
            {
                "rule_id": "ARCH-003",
                "req_id": "STD-003",
                "title": "Le domaine ne dépend ni du framework web ni de l'ORM",
                "passed": len(domain_leaks) == 0,
                "violations": domain_leaks,
            },
            {
                "rule_id": "ARCH-004",
                "req_id": "STD-004",
                "title": "Les contrôleurs ne référencent pas la persistance directement",
                "passed": len(ctrl_leaks) == 0,
                "violations": ctrl_leaks,
            },
        ]

        native_info = _detect_native_arch_tests(workdir)
        run_java = stack in ("auto", "java", "all") and (
            native_info["has_archunit_dep"] or bool(native_info["java_arch_files"])
        )
        run_dotnet = stack in ("auto", "dotnet", "all") and (
            native_info["has_netarch_dep"] or bool(native_info["dotnet_arch_files"])
        )

        if not allow_build:
            limitations.append(
                "Compilation/tests non autorisés (allow_build=False) : "
                "seules les règles statiques sans build ont été évaluées."
            )
        else:
            if run_java:
                mvn = which_fn("mvn")
                if mvn:
                    res = exec_fn([mvn, "-B", "test", "-Dtest=*Arch*Test"], workdir, timeout_sec)
                    log_path = save_tool_artifact(
                        out, "archunit-mvn.log", f"{res.stdout}\n{res.stderr}"
                    )
                    native_executions.append(
                        {
                            "adapter": "ArchUnit",
                            "executed": True,
                            "command": res.command,
                            "exit_code": res.exit_code,
                            "passed": res.exit_code == 0,
                            "artifact_path": str(log_path),
                        }
                    )
                else:
                    limitations.append("Maven (`mvn`) absent : tests ArchUnit non exécutés.")
                    native_executions.append(
                        {"adapter": "ArchUnit", "executed": False, "status": "unavailable"}
                    )

            if run_dotnet:
                dotnet = which_fn("dotnet")
                if dotnet:
                    res = exec_fn(
                        [dotnet, "test", "--filter", "FullyQualifiedName~Arch"],
                        workdir,
                        timeout_sec,
                    )
                    log_path = save_tool_artifact(
                        out, "netarchtest-dotnet.log", f"{res.stdout}\n{res.stderr}"
                    )
                    native_executions.append(
                        {
                            "adapter": "NetArchTest",
                            "executed": True,
                            "command": res.command,
                            "exit_code": res.exit_code,
                            "passed": res.exit_code == 0,
                            "artifact_path": str(log_path),
                        }
                    )
                else:
                    limitations.append("CLI `dotnet` absent : tests NetArchTest non exécutés.")
                    native_executions.append(
                        {"adapter": "NetArchTest", "executed": False, "status": "unavailable"}
                    )

        report_payload = {
            "source": descriptor.model_dump(mode="json"),
            "stack": stack,
            "allow_build": allow_build,
            "static_rules": static_rules,
            "native_detection": native_info,
            "native_executions": native_executions,
            "limitations": limitations,
        }
        artifact = save_tool_artifact(
            out,
            f"architecture-rules-{stack}.json",
            json.dumps(report_payload, indent=2, ensure_ascii=False),
        )
        from myarchitec.report_mcp.evidence import record_evidence

        record_evidence(
            output_dir=out,
            verify_source=False,
            evidence={
                "evidence_id": f"EV-TOOL-ARCH-{stack.upper()}",
                "audit_id": audit_id,
                "type": EvidenceType.TOOL_RESULT.value,
                "tool_name": "architecture-rules",
                "artifact_path": str(artifact.relative_to(out).as_posix()),
                "excerpt": (
                    f"{sum(1 for r in static_rules if r['passed'])}/{len(static_rules)} "
                    "règles statiques conformes."
                ),
            },
        )
        report_payload["artifact_path"] = str(artifact)
        return report_payload
