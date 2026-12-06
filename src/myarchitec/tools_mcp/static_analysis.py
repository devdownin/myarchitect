"""Adaptateurs d'analyse statique isolée (`gitleaks`, `semgrep`, `trivy` + fallback secrets)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import tempfile
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.models import Confidence, EvidenceType, Severity
from myarchitec.common.redaction import redact_text
from myarchitec.common.workspace import IsolatedWorkspace, prepare_output_dir, resolve_source

from .runner import CommandExecution, run_command_isolated, save_tool_artifact


def _relativize(raw_path: str, workdir: Path) -> str:
    try:
        return Path(raw_path).resolve().relative_to(workdir.resolve()).as_posix()
    except (OSError, ValueError):
        return raw_path.replace("\\", "/").lstrip("./")


def parse_gitleaks_json(raw_json: str, workdir: Path) -> list[dict[str, Any]]:
    """Normalise une sortie JSON gitleaks en masquant systématiquement les extraits."""
    if not raw_json.strip():
        return []
    try:
        items = json.loads(raw_json)
    except json.JSONDecodeError:
        return []
    if not isinstance(items, list):
        return []

    findings: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        file_rel = _relativize(str(item.get("File") or ""), workdir)
        line = int(item.get("StartLine") or 1)
        rule_id = str(item.get("RuleID") or "secret")
        match_raw = str(item.get("Match") or item.get("Secret") or "")
        safe_excerpt = redact_text(match_raw).text
        if safe_excerpt == match_raw and len(match_raw) > 4:
            safe_excerpt = f"{match_raw[:4]}****…"
        findings.append(
            {
                "tool": "gitleaks",
                "rule_id": rule_id,
                "req_id": "STD-019",
                "severity": Severity.CRITICAL.value,
                "confidence": Confidence.HIGH.value,
                "path": file_rel,
                "start_line": line,
                "message": str(item.get("Description") or f"Secret potentiel ({rule_id})"),
                "excerpt": safe_excerpt,
            }
        )
    return findings


def parse_semgrep_json(raw_json: str, workdir: Path) -> list[dict[str, Any]]:
    """Normalise une sortie JSON semgrep en masquant les extraits."""
    if not raw_json.strip():
        return []
    try:
        payload = json.loads(raw_json)
    except json.JSONDecodeError:
        return []
    results = payload.get("results", []) if isinstance(payload, dict) else []
    findings: list[dict[str, Any]] = []
    sev_map = {"ERROR": Severity.HIGH.value, "WARNING": Severity.MEDIUM.value, "INFO": Severity.LOW.value}

    for item in results:
        if not isinstance(item, dict):
            continue
        extra = item.get("extra") or {}
        start = (item.get("start") or {}).get("line") or 1
        end = (item.get("end") or {}).get("line") or start
        raw_sev = str(extra.get("severity") or "WARNING").upper()
        lines_txt = str(extra.get("lines") or "")
        findings.append(
            {
                "tool": "semgrep",
                "rule_id": str(item.get("check_id") or "semgrep-rule"),
                "req_id": "STD-020",
                "severity": sev_map.get(raw_sev, Severity.MEDIUM.value),
                "confidence": Confidence.MEDIUM.value,
                "path": _relativize(str(item.get("path") or ""), workdir),
                "start_line": int(start),
                "end_line": int(end),
                "message": redact_text(str(extra.get("message") or "")).text,
                "excerpt": redact_text(lines_txt).text[:240],
            }
        )
    return findings


def parse_trivy_json(raw_json: str, scan_date: str) -> list[dict[str, Any]]:
    """Normalise une sortie JSON trivy (CVE datées et misconfigs)."""
    if not raw_json.strip():
        return []
    try:
        payload = json.loads(raw_json)
    except json.JSONDecodeError:
        return []
    results = payload.get("Results", []) if isinstance(payload, dict) else []
    findings: list[dict[str, Any]] = []
    sev_map = {
        "CRITICAL": Severity.CRITICAL.value,
        "HIGH": Severity.HIGH.value,
        "MEDIUM": Severity.MEDIUM.value,
        "LOW": Severity.LOW.value,
        "UNKNOWN": Severity.INFO.value,
    }

    for block in results:
        if not isinstance(block, dict):
            continue
        target = str(block.get("Target") or "")
        for vuln in block.get("Vulnerabilities") or []:
            if not isinstance(vuln, dict):
                continue
            cve_id = str(vuln.get("VulnerabilityID") or "UNKNOWN-CVE")
            pkg = str(vuln.get("PkgName") or "")
            installed = str(vuln.get("InstalledVersion") or "")
            fixed = str(vuln.get("FixedVersion") or "")
            raw_sev = str(vuln.get("Severity") or "MEDIUM").upper()
            findings.append(
                {
                    "tool": "trivy",
                    "kind": "vulnerability",
                    "cve_id": cve_id,
                    "pkg_name": pkg,
                    "installed_version": installed,
                    "fixed_version": fixed or None,
                    "req_id": "STD-021",
                    "severity": sev_map.get(raw_sev, Severity.MEDIUM.value),
                    "confidence": Confidence.HIGH.value,
                    "path": target,
                    "scan_date": scan_date,
                    "message": f"{cve_id} sur {pkg}@{installed}"
                    + (f" (corrigé en {fixed})" if fixed else ""),
                }
            )
        for mis in block.get("Misconfigurations") or []:
            if not isinstance(mis, dict):
                continue
            raw_sev = str(mis.get("Severity") or "MEDIUM").upper()
            findings.append(
                {
                    "tool": "trivy",
                    "kind": "misconfiguration",
                    "rule_id": str(mis.get("ID") or ""),
                    "req_id": "STD-021",
                    "severity": sev_map.get(raw_sev, Severity.MEDIUM.value),
                    "confidence": Confidence.HIGH.value,
                    "path": target,
                    "scan_date": scan_date,
                    "message": redact_text(str(mis.get("Title") or mis.get("Message") or "")).text,
                }
            )
    return findings


def _python_secrets_fallback(workdir: Path) -> list[dict[str, Any]]:
    resolved_workdir = workdir.resolve()
    findings: list[dict[str, Any]] = []
    for path in iter_audit_files(resolved_workdir):
        rel = path.relative_to(resolved_workdir).as_posix()
        parts_lower = [p.lower() for p in Path(rel).parts]
        if "test" in parts_lower or "tests" in parts_lower:
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for idx, line in enumerate(lines, start=1):
            red = redact_text(line)
            if red.redaction_count > 0:
                findings.append(
                    {
                        "tool": "python-secrets-fallback",
                        "rule_id": ",".join(red.secret_types),
                        "req_id": "STD-019",
                        "severity": Severity.CRITICAL.value,
                        "confidence": Confidence.HIGH.value,
                        "path": rel,
                        "start_line": idx,
                        "message": f"Secret potentiel ({', '.join(red.secret_types)})",
                        "excerpt": red.text.strip()[:240],
                    }
                )
    return findings


def execute_static_analysis(
    source_path: str | Path,
    output_dir: str | Path,
    tools: Sequence[str] = ("gitleaks", "semgrep", "trivy"),
    ref: str | None = None,
    allow_exec: bool = False,
    timeout_sec: int = 180,
    extra_excludes: Sequence[str] = (),
    which_fn: Callable[[str], str | None] = shutil.which,
    exec_fn: Callable[[list[str], Path, int], CommandExecution] = run_command_isolated,
) -> dict[str, Any]:
    """Exécute en workspace isolé les analyseurs V1 (`gitleaks`, `semgrep`, `trivy`)."""
    if not allow_exec:
        raise AuditError(
            ErrorCode.EXECUTION_NOT_AUTHORIZED,
            "Exécution refusée : relancer `myarchitec-tools-mcp` avec `--allow-exec` "
            "ou utiliser `repo_mcp.scan_heuristics` en lecture seule.",
            {"requested_tools": list(tools)},
        )

    descriptor = resolve_source(source_path, ref=ref, extra_excludes=extra_excludes)
    out = prepare_output_dir(
        Path(output_dir),
        source_root=Path(descriptor.resolved_root) if descriptor.resolved_root else None,
    )
    scan_date = datetime.now(timezone.utc).isoformat()
    audit_id = f"AUD-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"

    executions: list[dict[str, Any]] = []
    normalized_findings: list[dict[str, Any]] = []
    artifacts: list[str] = []
    limitations: list[str] = []

    from myarchitec.report_mcp.evidence import record_evidence

    with IsolatedWorkspace(descriptor, extra_excludes=extra_excludes) as workdir:
        for tool_name in tools:
            exe = which_fn(tool_name)

            if tool_name == "gitleaks":
                if exe:
                    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
                        report_tmp = Path(tf.name)
                    try:
                        cmd = [
                            exe,
                            "detect",
                            "--source",
                            str(workdir),
                            "--no-git",
                            "--redact",
                            "--report-format",
                            "json",
                            "--report-path",
                            str(report_tmp),
                            "--exit-code",
                            "0",
                        ]
                        res = exec_fn(cmd, workdir, timeout_sec)
                        raw_report = (
                            report_tmp.read_text(encoding="utf-8", errors="replace")
                            if report_tmp.exists() and report_tmp.stat().st_size > 0
                            else res.stdout or "[]"
                        )
                    finally:
                        report_tmp.unlink(missing_ok=True)
                    parsed = parse_gitleaks_json(raw_report, workdir)
                    art = save_tool_artifact(out, "gitleaks.json", raw_report)
                    artifacts.append(str(art))
                    executions.append(
                        {
                            "name": "gitleaks",
                            "executed": True,
                            "fallback_used": False,
                            "command": res.command,
                            "exit_code": res.exit_code,
                            "findings_count": len(parsed),
                        }
                    )
                    normalized_findings.extend(parsed)
                else:
                    parsed = _python_secrets_fallback(workdir)
                    art = save_tool_artifact(
                        out,
                        "gitleaks-fallback.json",
                        json.dumps(parsed, indent=2, ensure_ascii=False),
                    )
                    artifacts.append(str(art))
                    limitations.append(
                        "Binaire `gitleaks` absent : fallback Python regex appliqué sur le workspace isolé."
                    )
                    executions.append(
                        {
                            "name": "gitleaks",
                            "executed": True,
                            "fallback_used": True,
                            "command": "python-secrets-fallback",
                            "exit_code": 0,
                            "findings_count": len(parsed),
                        }
                    )
                    normalized_findings.extend(parsed)

                record_evidence(
                    output_dir=out,
                    verify_source=False,
                    evidence={
                        "evidence_id": "EV-TOOL-SECRETS",
                        "audit_id": audit_id,
                        "type": EvidenceType.TOOL_RESULT.value,
                        "tool_name": "gitleaks" if exe else "python-secrets-fallback",
                        "command": executions[-1]["command"],
                        "exit_code": executions[-1]["exit_code"],
                        "artifact_path": str(Path(artifacts[-1]).relative_to(out).as_posix()),
                        "excerpt": f"{len(parsed)} alerte(s) secrets détectée(s) (extraits masqués).",
                    },
                )

            elif tool_name == "semgrep":
                if not exe:
                    limitations.append("Binaire `semgrep` absent : contrôle SAST non exécuté.")
                    executions.append(
                        {"name": "semgrep", "executed": False, "status": "unavailable"}
                    )
                    continue
                cmd = [exe, "--config", "auto", "--json", "--quiet", str(workdir)]
                res = exec_fn(cmd, workdir, timeout_sec)
                parsed = parse_semgrep_json(res.stdout, workdir)
                art = save_tool_artifact(out, "semgrep.json", res.stdout or "{}")
                artifacts.append(str(art))
                executions.append(
                    {
                        "name": "semgrep",
                        "executed": True,
                        "command": res.command,
                        "exit_code": res.exit_code,
                        "findings_count": len(parsed),
                    }
                )
                normalized_findings.extend(parsed)
                record_evidence(
                    output_dir=out,
                    verify_source=False,
                    evidence={
                        "evidence_id": "EV-TOOL-SEMGREP",
                        "audit_id": audit_id,
                        "type": EvidenceType.TOOL_RESULT.value,
                        "tool_name": "semgrep",
                        "command": res.command,
                        "exit_code": res.exit_code,
                        "artifact_path": str(Path(art).relative_to(out).as_posix()),
                        "excerpt": f"{len(parsed)} résultat(s) SAST semgrep.",
                    },
                )

            elif tool_name == "trivy":
                if not exe:
                    limitations.append("Binaire `trivy` absent : scan CVE/misconfig non exécuté.")
                    executions.append(
                        {"name": "trivy", "executed": False, "status": "unavailable"}
                    )
                    continue
                cmd = [
                    exe,
                    "fs",
                    "--format",
                    "json",
                    "--scanners",
                    "vuln,misconfig,secret",
                    "--quiet",
                    str(workdir),
                ]
                res = exec_fn(cmd, workdir, timeout_sec)
                parsed = parse_trivy_json(res.stdout, scan_date=scan_date)
                art = save_tool_artifact(out, "trivy.json", res.stdout or "{}")
                artifacts.append(str(art))
                executions.append(
                    {
                        "name": "trivy",
                        "executed": True,
                        "command": res.command,
                        "exit_code": res.exit_code,
                        "findings_count": len(parsed),
                    }
                )
                normalized_findings.extend(parsed)
                record_evidence(
                    output_dir=out,
                    verify_source=False,
                    evidence={
                        "evidence_id": "EV-TOOL-TRIVY",
                        "audit_id": audit_id,
                        "type": EvidenceType.TOOL_RESULT.value,
                        "tool_name": "trivy",
                        "command": res.command,
                        "exit_code": res.exit_code,
                        "artifact_path": str(Path(art).relative_to(out).as_posix()),
                        "excerpt": f"{len(parsed)} résultat(s) Trivy ({scan_date}).",
                    },
                )

            else:
                limitations.append(f"Outil non supporté en V1 ignoré: '{tool_name}'.")

    return {
        "source": descriptor.model_dump(mode="json"),
        "scan_date": scan_date,
        "tool_executions": executions,
        "normalized_findings": normalized_findings,
        "artifacts": artifacts,
        "limitations": limitations,
    }
