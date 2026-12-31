"""Adaptateurs d'analyse statique isolée (`gitleaks`, `semgrep`, `trivy`, `osv-scanner`, `syft`, `hadolint`, `trufflehog`)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any

from myarchitec.common.dockerfiles import is_dev_dockerfile, is_dockerfile
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.exclusions import ensure_within_root, iter_audit_files
from myarchitec.common.models import Confidence, EvidenceType, Severity
from myarchitec.common.redaction import FALLBACK_KIND, hide_secret, mask_secret, redact_text
from myarchitec.common.workspace import IsolatedWorkspace, prepare_output_dir, resolve_source

from .runner import CommandExecution, run_command_isolated, save_tool_artifact

ALL_STATIC_TOOLS: tuple[str, ...] = (
    "gitleaks",
    "semgrep",
    "trivy",
    "osv-scanner",
    "syft",
    "hadolint",
    "trufflehog",
)


def _relativize(raw_path: str, workdir: Path) -> str:
    try:
        return Path(raw_path).resolve().relative_to(workdir.resolve()).as_posix()
    except (OSError, ValueError):
        return re.sub(r"^(?:\.?/)+", "", raw_path.replace("\\", "/"))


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


_TRIVY_ID_RE = re.compile(r"^(?:AVD-)?([A-Z]+)-?0*(\d+)$")
# Contrôles qui portent sur un secret écrit dans la configuration, et non sur le conteneur.
_TRIVY_SECRET_CHECKS = frozenset({"DS-31", "KSV-109"})
_TRIVY_PROBE_CHECKS = frozenset({"DS-26"})
_TRIVY_RESOURCE_CHECKS = frozenset({"KSV-11", "KSV-15", "KSV-16", "KSV-18"})
_TRIVY_CLOUD_TYPES = ("terraform", "cloudformation", "azure-arm", "ansible")
# Trivy écrit ses titres en anglais : les plus fréquents sont repris en français.
_TRIVY_TITLES = {
    "DS-1": "Image de base en `latest`",
    "DS-2": "Image exécutée en root",
    "DS-26": "Aucun HEALTHCHECK dans l'image",
    "DS-29": "`apt-get` sans `--no-install-recommends`",
    "DS-31": "Secret passé à l'image par ENV, ARG ou COPY",
    "KSV-1": "Conteneur autorisé à élever ses privilèges",
    "KSV-3": "Capacités Linux par défaut non retirées",
    "KSV-9": "Accès au réseau du nœud",
    "KSV-11": "Processeur non limité",
    "KSV-12": "Conteneur exécuté en root",
    "KSV-13": "Image en `latest`",
    "KSV-14": "Système de fichiers racine modifiable",
    "KSV-15": "Processeur demandé non précisé",
    "KSV-16": "Mémoire demandée non précisée",
    "KSV-17": "Conteneur privilégié",
    "KSV-18": "Mémoire non limitée",
    "KSV-104": "Profil seccomp désactivé",
    "KSV-118": "Contexte de sécurité par défaut",
    "AWS-107": "SSH ou RDP ouvert à toutes les adresses",
}


def trivy_check_id(raw: str) -> str:
    """`DS-0002`, `DS002` et `AVD-DS-0002` désignent le même contrôle selon la version de Trivy : `DS-2`."""
    m = _TRIVY_ID_RE.match(raw)
    return f"{m[1]}-{m[2]}" if m else raw


def _trivy_requirement(check: str, block_type: str) -> str:
    if check in _TRIVY_SECRET_CHECKS:
        return "STD-019"
    if check in _TRIVY_PROBE_CHECKS:
        return "STD-024"
    if check in _TRIVY_RESOURCE_CHECKS:
        return "STD-018"
    # Réseau ouvert, stockage public, chiffrement : l'accès, pas le contenu de l'image.
    return "STD-020" if block_type.startswith(_TRIVY_CLOUD_TYPES) else "STD-021"


def _is_default_secret(workdir: Path | None, rel_path: str, line: int) -> bool:
    """Valeur de développement ou de repli : même tri que la règle SEC-002."""
    if workdir is None:
        return False
    try:
        lines = ensure_within_root(workdir, workdir / rel_path).read_text(encoding="utf-8", errors="replace").splitlines()
    except (OSError, AuditError):
        return False
    return 0 < line <= len(lines) and redact_text(lines[line - 1]).secret_types == [FALLBACK_KIND]


def _load_trivy(raw_json: str) -> list[dict[str, Any]] | None:
    """Blocs de résultats, ou ``None`` si la sortie n'est pas un rapport Trivy lisible."""
    try:
        payload = json.loads(raw_json)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict) or not payload:
        return None
    return [b for b in payload.get("Results") or [] if isinstance(b, dict)]


def parse_trivy_json(raw_json: str, scan_date: str, workdir: Path | None = None) -> list[dict[str, Any]]:
    """Normalise une sortie JSON trivy : CVE datées, erreurs de configuration et secrets (jamais leur valeur)."""
    findings: list[dict[str, Any]] = []
    sev_map = {
        "CRITICAL": Severity.CRITICAL.value,
        "HIGH": Severity.HIGH.value,
        "MEDIUM": Severity.MEDIUM.value,
        "LOW": Severity.LOW.value,
        "UNKNOWN": Severity.INFO.value,
    }

    for block in _load_trivy(raw_json) or []:
        target = str(block.get("Target") or "")
        block_type = str(block.get("Type") or "").lower()
        base = {"tool": "trivy", "confidence": Confidence.HIGH.value, "path": target, "scan_date": scan_date}
        for vuln in block.get("Vulnerabilities") or []:
            if not isinstance(vuln, dict):
                continue
            cve_id = str(vuln.get("VulnerabilityID") or "UNKNOWN-CVE")
            pkg = str(vuln.get("PkgName") or "")
            installed = str(vuln.get("InstalledVersion") or "")
            fixed = str(vuln.get("FixedVersion") or "")
            findings.append(
                {
                    **base,
                    "kind": "vulnerability",
                    "cve_id": cve_id,
                    "pkg_name": pkg,
                    "installed_version": installed,
                    "fixed_version": fixed or None,
                    "req_id": "STD-021",
                    "severity": sev_map.get(str(vuln.get("Severity") or "MEDIUM").upper(), Severity.MEDIUM.value),
                    "message": f"{cve_id} sur {pkg}@{installed}"
                    + (f" (corrigé en {fixed})" if fixed else ""),
                }
            )
        for mis in block.get("Misconfigurations") or []:
            if not isinstance(mis, dict) or str(mis.get("Status") or "FAIL").upper() != "FAIL":
                continue
            if block_type == "dockerfile" and is_dev_dockerfile(target):
                continue  # Une image de développement n'est pas livrée.
            check = trivy_check_id(str(mis.get("ID") or ""))
            cause = mis.get("CauseMetadata") or {}
            title = _TRIVY_TITLES.get(check) or str(mis.get("Title") or mis.get("Message") or check)
            findings.append(
                {
                    **base,
                    "kind": "misconfiguration",
                    "rule_id": check,
                    "req_id": _trivy_requirement(check, block_type),
                    "severity": sev_map.get(str(mis.get("Severity") or "MEDIUM").upper(), Severity.MEDIUM.value),
                    "start_line": cause.get("StartLine") or None,
                    "message": redact_text(title).text,
                }
            )
        for sec in block.get("Secrets") or []:
            if not isinstance(sec, dict):
                continue
            line = int(sec.get("StartLine") or 1)
            default = _is_default_secret(workdir, target, line)
            rule_id = str(sec.get("RuleID") or "secret")
            findings.append(
                {
                    **base,
                    "kind": "default_secret" if default else "secret",
                    "rule_id": rule_id,
                    "req_id": "STD-019",
                    "severity": Severity.MEDIUM.value if default else sev_map.get(
                        str(sec.get("Severity") or "CRITICAL").upper(), Severity.CRITICAL.value),
                    "start_line": line,
                    "message": redact_text(str(sec.get("Title") or f"Secret potentiel ({rule_id})")).text,
                    "excerpt": hide_secret(str(sec.get("Match") or "")),
                }
            )
    return findings


def trivy_blind_spots(raw_json: str, workdir: Path) -> list[str]:
    """Ce que Trivy n'a pas pu examiner et qu'il ne signale pas : zéro faille n'y veut pas dire aucune faille."""
    notes: list[str] = []
    targets: set[str] = set()
    for block in _load_trivy(raw_json) or []:
        target = str(block.get("Target") or "")
        targets.add(target)
        packages = [p for p in block.get("Packages") or [] if isinstance(p, dict) and p.get("Relationship") != "root"]
        unknown = [str(p.get("Name") or "") for p in packages if not p.get("Version")]
        if unknown:
            notes.append(
                f"Trivy : {len(unknown)} dépendance(s) sur {len(packages)} de `{target}` sans version connue, donc sans recherche "
                f"de failles ({', '.join(unknown[:3])}{'…' if len(unknown) > 3 else ''}). La version vient souvent d'un parent ou d'un BOM Maven."
            )

    def _locked(folder: Path, names: tuple[str, ...]) -> bool:
        folders = [folder, *folder.parents]
        return any((f / n).is_file() for f in folders if f == root or root in f.parents for n in names)

    root = workdir.resolve()
    unread: dict[str, list[str]] = {}
    for path in iter_audit_files(root):
        rel, name = path.relative_to(root).as_posix(), path.name.lower()
        if name.endswith((".csproj", ".fsproj", ".vbproj")):
            marker, locks, fix = "<PackageReference", ("Directory.Packages.props",), "packages.lock.json"
            locked = (path.parent / "packages.lock.json").is_file() or _locked(path.parent, locks)
        elif name in ("build.gradle", "build.gradle.kts"):
            marker, fix = "dependencies", "gradle.lockfile"
            locked = (path.parent / "gradle.lockfile").is_file()
        elif name == "package.json":
            marker, fix = '"dependencies"', "package-lock.json, yarn.lock ou pnpm-lock.yaml"
            locked = _locked(path.parent, ("package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock"))
        else:
            continue
        if not locked and rel not in targets and marker in path.read_text(encoding="utf-8", errors="replace"):
            unread.setdefault(fix, []).append(rel)
    for fix, files in unread.items():
        notes.append(
            f"Trivy ne lit pas les dépendances de {len(files)} fichier(s) sans verrou, dont `{files[0]}` : failles non recherchées. "
            f"Il lui faut {fix}."
        )
    settings = [n for n in (".trivyignore", ".trivyignore.yaml", "trivy.yaml", "trivy-secret.yaml") if (root / n).is_file()]
    if settings:
        notes.append(f"Trivy suit les réglages du dépôt ({', '.join(settings)}) : des alertes ont pu y être écartées.")
    return notes


def parse_osv_scanner_json(raw_json: str, scan_date: str) -> list[dict[str, Any]]:
    """Normalise une sortie JSON `osv-scanner` (vulnérabilités transitives OSV/CVE)."""
    if not raw_json.strip():
        return []
    try:
        payload = json.loads(raw_json)
    except json.JSONDecodeError:
        return []
    if not isinstance(payload, dict):
        return []

    findings: list[dict[str, Any]] = []
    for res in payload.get("results") or []:
        if not isinstance(res, dict):
            continue
        source_info = res.get("source") or {}
        src_path = str(source_info.get("path") or "dependencies")
        for pkg_block in res.get("packages") or []:
            if not isinstance(pkg_block, dict):
                continue
            pkg_meta = pkg_block.get("package") or {}
            pkg_name = str(pkg_meta.get("name") or "")
            pkg_ver = str(pkg_meta.get("version") or "")
            ecosystem = str(pkg_meta.get("ecosystem") or "")
            for vuln in pkg_block.get("vulnerabilities") or []:
                if not isinstance(vuln, dict):
                    continue
                vuln_id = str(vuln.get("id") or "OSV-UNKNOWN")
                db_spec = vuln.get("database_specific") or {}
                raw_sev = str(db_spec.get("severity") or "HIGH").upper()
                sev_map = {
                    "CRITICAL": Severity.CRITICAL.value,
                    "HIGH": Severity.HIGH.value,
                    "MODERATE": Severity.MEDIUM.value,
                    "MEDIUM": Severity.MEDIUM.value,
                    "LOW": Severity.LOW.value,
                }
                summary = redact_text(str(vuln.get("summary") or "")).text
                findings.append(
                    {
                        "tool": "osv-scanner",
                        "kind": "vulnerability",
                        "cve_id": vuln_id,
                        "pkg_name": pkg_name,
                        "ecosystem": ecosystem,
                        "installed_version": pkg_ver,
                        "req_id": "STD-021",
                        "severity": sev_map.get(raw_sev, Severity.HIGH.value),
                        "confidence": Confidence.HIGH.value,
                        "path": src_path,
                        "scan_date": scan_date,
                        "message": f"{vuln_id} sur {pkg_name}@{pkg_ver}"
                        + (f" — {summary}" if summary else ""),
                    }
                )
    return findings


def parse_syft_cyclonedx_json(raw_json: str) -> dict[str, Any]:
    """Extrait un résumé SBOM structuré depuis une sortie CycloneDX JSON de Syft."""
    if not raw_json.strip():
        return {"components_count": 0, "ecosystems": {}, "components": []}
    try:
        payload = json.loads(raw_json)
    except json.JSONDecodeError:
        return {"components_count": 0, "ecosystems": {}, "components": []}
    if not isinstance(payload, dict):
        return {"components_count": 0, "ecosystems": {}, "components": []}

    components: list[dict[str, Any]] = []
    ecosystems: dict[str, int] = {}
    for comp in payload.get("components") or []:
        if not isinstance(comp, dict):
            continue
        purl = str(comp.get("purl") or "")
        eco = "unknown"
        if purl.startswith("pkg:"):
            eco = purl[4:].split("/", 1)[0]
        ecosystems[eco] = ecosystems.get(eco, 0) + 1
        components.append(
            {
                "name": str(comp.get("name") or ""),
                "version": str(comp.get("version") or ""),
                "type": str(comp.get("type") or "library"),
                "ecosystem": eco,
                "purl": purl or None,
            }
        )
    return {
        "bom_format": str(payload.get("bomFormat") or "CycloneDX"),
        "spec_version": str(payload.get("specVersion") or ""),
        "components_count": len(components),
        "ecosystems": ecosystems,
        "components": components[:200],
    }


def parse_hadolint_json(raw_json: str, workdir: Path) -> list[dict[str, Any]]:
    """Normalise une sortie JSON `hadolint` (sécurité & qualité Dockerfile)."""
    if not raw_json.strip():
        return []
    try:
        items = json.loads(raw_json)
    except json.JSONDecodeError:
        return []
    if not isinstance(items, list):
        return []

    sev_map = {
        "error": Severity.HIGH.value,
        "warning": Severity.MEDIUM.value,
        "info": Severity.LOW.value,
        "style": Severity.LOW.value,
    }
    findings: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_lvl = str(item.get("level") or "warning").lower()
        code = str(item.get("code") or "DL0000")
        findings.append(
            {
                "tool": "hadolint",
                "rule_id": code,
                "req_id": "STD-024",
                "severity": sev_map.get(raw_lvl, Severity.MEDIUM.value),
                "confidence": Confidence.HIGH.value,
                "path": _relativize(str(item.get("file") or "Dockerfile"), workdir),
                "start_line": int(item.get("line") or 1),
                "message": redact_text(str(item.get("message") or code)).text,
            }
        )
    return findings


def parse_trufflehog_jsonl(raw_output: str, workdir: Path) -> list[dict[str, Any]]:
    """Normalise une sortie JSONL `trufflehog` en masquant systématiquement tout secret brut."""
    if not raw_output.strip():
        return []
    findings: list[dict[str, Any]] = []
    for line in raw_output.splitlines():
        line_s = line.strip()
        if not line_s or not line_s.startswith("{"):
            continue
        try:
            item = json.loads(line_s)
        except json.JSONDecodeError:
            continue
        if not isinstance(item, dict):
            continue
        detector = str(item.get("DetectorName") or item.get("DetectorType") or "secret")
        raw_secret = str(item.get("Raw") or item.get("RawV2") or "")
        safe_excerpt = redact_text(raw_secret).text
        if safe_excerpt == raw_secret and raw_secret:
            safe_excerpt = mask_secret(raw_secret, prefix_len=4)

        src_meta = item.get("SourceMetadata") or {}
        data_obj = src_meta.get("Data") or {}
        git_meta = data_obj.get("Git") or {}
        fs_meta = data_obj.get("Filesystem") or {}
        raw_path = str(git_meta.get("file") or fs_meta.get("file") or "")
        rel_path = _relativize(raw_path, workdir) if raw_path else "repository"
        line_no = int(git_meta.get("line") or fs_meta.get("line") or 1)
        commit_sha = git_meta.get("commit")

        findings.append(
            {
                "tool": "trufflehog",
                "rule_id": detector,
                "req_id": "STD-019",
                "severity": Severity.CRITICAL.value,
                "confidence": Confidence.HIGH.value,
                "verified": bool(item.get("Verified", False)),
                "path": rel_path,
                "start_line": line_no,
                "commit": str(commit_sha) if commit_sha else None,
                "message": f"Secret potentiel TruffleHog ({detector})",
                "excerpt": safe_excerpt or "****…",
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


def _record_tool_error(
    tool_name: str,
    res: CommandExecution,
    parsed_count: int,
    limitations: list[str],
    exec_entry: dict[str, Any],
) -> None:
    """Journalise dans `exec_entry` et `limitations` tout échec silencieux d'un scanner (rc != 0 sans résultat)."""
    if not res.timed_out and (res.exit_code == 0 or parsed_count > 0):
        return
    err_excerpt = redact_text((res.stderr or "").strip()).text[:300]
    if err_excerpt:
        exec_entry["error"] = err_excerpt
    if res.timed_out:
        exec_entry["timed_out"] = True
    suffix = f" : {err_excerpt}" if err_excerpt else "."
    limitations.append(
        f"Scanner `{tool_name}` terminé avec le code {res.exit_code} sans résultat exploitable{suffix}"
    )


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
    sbom_summary: dict[str, Any] | None = None

    requested_tools: list[str] = []
    for t in tools:
        expanded = ALL_STATIC_TOOLS if t == "all" else (t,)
        for item in expanded:
            if item not in requested_tools:
                requested_tools.append(item)

    from myarchitec.report_mcp.evidence import record_evidence

    with IsolatedWorkspace(descriptor, extra_excludes=extra_excludes) as workdir:
        for tool_name in requested_tools:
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
                    exec_entry: dict[str, Any] = {
                        "name": "gitleaks",
                        "executed": True,
                        "fallback_used": False,
                        "command": res.command,
                        "exit_code": res.exit_code,
                        "findings_count": len(parsed),
                    }
                    _record_tool_error("gitleaks", res, len(parsed), limitations, exec_entry)
                    executions.append(exec_entry)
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
                exec_entry = {
                    "name": "semgrep",
                    "executed": True,
                    "command": res.command,
                    "exit_code": res.exit_code,
                    "findings_count": len(parsed),
                }
                _record_tool_error("semgrep", res, len(parsed), limitations, exec_entry)
                executions.append(exec_entry)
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
                offline = False
                if res.exit_code != 0 and _load_trivy(res.stdout) is None:
                    # Trivy interroge les dépôts Maven pour chaque `pom.xml`. Un refus (429, réseau fermé) arrête toute l'analyse,
                    # y compris celle des autres langages, de la configuration et des secrets.
                    retry = exec_fn([*cmd[:-1], "--offline-scan", cmd[-1]], workdir, timeout_sec)
                    if _load_trivy(retry.stdout) is not None:
                        why = redact_text((res.stderr or "").strip()).text.replace("\n", " ")[:240]
                        limitations.append(
                            "Trivy a échoué en ligne, puis réussi sans interroger les dépôts Maven : les dépendances indirectes des "
                            f"`pom.xml` peuvent manquer. Cause : {why or f'code {res.exit_code}'}"
                        )
                        res, offline = retry, True
                report = _load_trivy(res.stdout)
                parsed = parse_trivy_json(res.stdout, scan_date=scan_date, workdir=workdir)
                if report is not None:
                    limitations.extend(trivy_blind_spots(res.stdout, workdir))
                elif res.exit_code == 0:
                    limitations.append("Trivy n'a pas rendu de rapport lisible : ses résultats manquent.")
                kinds = Counter(f["kind"] for f in parsed)
                art = save_tool_artifact(out, "trivy.json", res.stdout or "{}")
                artifacts.append(str(art))
                exec_entry = {
                    "name": "trivy",
                    "executed": True,
                    "command": res.command,
                    "exit_code": res.exit_code,
                    "findings_count": len(parsed),
                }
                if offline:
                    exec_entry["note"] = "sans accès aux dépôts Maven"
                _record_tool_error("trivy", res, len(parsed), limitations, exec_entry)
                executions.append(exec_entry)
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
                        "excerpt": (
                            f"Trivy ({scan_date}) : {kinds['vulnerability']} vulnérabilité(s), {kinds['misconfiguration']} erreur(s) de "
                            f"configuration, {kinds['secret'] + kinds['default_secret']} secret(s) (valeurs masquées)."
                        ),
                    },
                )

            elif tool_name == "osv-scanner":
                if not exe:
                    limitations.append("Binaire `osv-scanner` absent : scan OSV transitif non exécuté.")
                    executions.append(
                        {"name": "osv-scanner", "executed": False, "status": "unavailable"}
                    )
                    continue
                cmd = [exe, "scan", "--format", "json", "--recursive", str(workdir)]
                res = exec_fn(cmd, workdir, timeout_sec)
                parsed = parse_osv_scanner_json(res.stdout, scan_date=scan_date)
                art = save_tool_artifact(out, "osv-scanner.json", res.stdout or "{}")
                artifacts.append(str(art))
                exec_entry = {
                    "name": "osv-scanner",
                    "executed": True,
                    "command": res.command,
                    "exit_code": res.exit_code,
                    "findings_count": len(parsed),
                }
                _record_tool_error("osv-scanner", res, len(parsed), limitations, exec_entry)
                executions.append(exec_entry)
                normalized_findings.extend(parsed)
                record_evidence(
                    output_dir=out,
                    verify_source=False,
                    evidence={
                        "evidence_id": "EV-TOOL-OSV",
                        "audit_id": audit_id,
                        "type": EvidenceType.TOOL_RESULT.value,
                        "tool_name": "osv-scanner",
                        "command": res.command,
                        "exit_code": res.exit_code,
                        "artifact_path": str(Path(art).relative_to(out).as_posix()),
                        "excerpt": f"{len(parsed)} vulnérabilité(s) OSV détectée(s).",
                    },
                )

            elif tool_name == "syft":
                if not exe:
                    limitations.append("Binaire `syft` absent : SBOM CycloneDX non généré.")
                    executions.append(
                        {"name": "syft", "executed": False, "status": "unavailable"}
                    )
                    continue
                cmd = [exe, str(workdir), "-o", "cyclonedx-json", "--quiet"]
                res = exec_fn(cmd, workdir, timeout_sec)
                sbom_summary = parse_syft_cyclonedx_json(res.stdout)
                art = save_tool_artifact(out, "sbom-cyclonedx.json", res.stdout or "{}")
                artifacts.append(str(art))
                exec_entry = {
                    "name": "syft",
                    "executed": True,
                    "command": res.command,
                    "exit_code": res.exit_code,
                    "components_count": sbom_summary["components_count"],
                }
                _record_tool_error("syft", res, sbom_summary["components_count"], limitations, exec_entry)
                executions.append(exec_entry)
                record_evidence(
                    output_dir=out,
                    verify_source=False,
                    evidence={
                        "evidence_id": "EV-TOOL-SYFT",
                        "audit_id": audit_id,
                        "type": EvidenceType.TOOL_RESULT.value,
                        "tool_name": "syft",
                        "command": res.command,
                        "exit_code": res.exit_code,
                        "artifact_path": str(Path(art).relative_to(out).as_posix()),
                        "excerpt": f"SBOM CycloneDX généré ({sbom_summary['components_count']} composant(s)).",
                    },
                )

            elif tool_name == "hadolint":
                if not exe:
                    limitations.append("Binaire `hadolint` absent : lint Dockerfile non exécuté.")
                    executions.append(
                        {"name": "hadolint", "executed": False, "status": "unavailable"}
                    )
                    continue
                dockerfiles = [
                    p
                    for p in iter_audit_files(workdir.resolve(), extra_excludes=extra_excludes)
                    if is_dockerfile(p.name)
                ]
                if not dockerfiles:
                    executions.append(
                        {"name": "hadolint", "executed": False, "status": "skipped_no_dockerfile"}
                    )
                    continue
                cmd = [exe, "--format", "json", *[str(df) for df in dockerfiles]]
                res = exec_fn(cmd, workdir, timeout_sec)
                parsed = parse_hadolint_json(res.stdout, workdir)
                art = save_tool_artifact(out, "hadolint.json", res.stdout or "[]")
                artifacts.append(str(art))
                exec_entry = {
                    "name": "hadolint",
                    "executed": True,
                    "command": res.command,
                    "exit_code": res.exit_code,
                    "findings_count": len(parsed),
                }
                _record_tool_error("hadolint", res, len(parsed), limitations, exec_entry)
                executions.append(exec_entry)
                normalized_findings.extend(parsed)
                record_evidence(
                    output_dir=out,
                    verify_source=False,
                    evidence={
                        "evidence_id": "EV-TOOL-HADOLINT",
                        "audit_id": audit_id,
                        "type": EvidenceType.TOOL_RESULT.value,
                        "tool_name": "hadolint",
                        "command": res.command,
                        "exit_code": res.exit_code,
                        "artifact_path": str(Path(art).relative_to(out).as_posix()),
                        "excerpt": f"{len(parsed)} alerte(s) Hadolint sur {len(dockerfiles)} Dockerfile(s).",
                    },
                )

            elif tool_name == "trufflehog":
                if not exe:
                    limitations.append("Binaire `trufflehog` absent : scan étendu/historique secrets non exécuté.")
                    executions.append(
                        {"name": "trufflehog", "executed": False, "status": "unavailable"}
                    )
                    continue
                target_kind = "git" if (workdir / ".git").exists() else "filesystem"
                target_uri = f"file://{workdir}" if target_kind == "git" else str(workdir)
                cmd = [exe, target_kind, target_uri, "--json", "--no-update"]
                res = exec_fn(cmd, workdir, timeout_sec)
                parsed = parse_trufflehog_jsonl(res.stdout, workdir)
                # Archiver uniquement la vue normalisée & masquée pour éviter toute fuite Raw
                art = save_tool_artifact(
                    out,
                    "trufflehog.json",
                    json.dumps(parsed, indent=2, ensure_ascii=False),
                )
                artifacts.append(str(art))
                exec_entry = {
                    "name": "trufflehog",
                    "executed": True,
                    "command": res.command,
                    "exit_code": res.exit_code,
                    "findings_count": len(parsed),
                }
                _record_tool_error("trufflehog", res, len(parsed), limitations, exec_entry)
                executions.append(exec_entry)
                normalized_findings.extend(parsed)
                record_evidence(
                    output_dir=out,
                    verify_source=False,
                    evidence={
                        "evidence_id": "EV-TOOL-TRUFFLEHOG",
                        "audit_id": audit_id,
                        "type": EvidenceType.TOOL_RESULT.value,
                        "tool_name": "trufflehog",
                        "command": res.command,
                        "exit_code": res.exit_code,
                        "artifact_path": str(Path(art).relative_to(out).as_posix()),
                        "excerpt": f"{len(parsed)} secret(s) potentiel(s) TruffleHog (extraits masqués).",
                    },
                )

            else:
                limitations.append(f"Outil non supporté en V1 ignoré: '{tool_name}'.")

    return {
        "source": descriptor.model_dump(mode="json"),
        "scan_date": scan_date,
        "tool_executions": executions,
        "normalized_findings": normalized_findings,
        "sbom": sbom_summary,
        "artifacts": artifacts,
        "limitations": limitations,
    }
