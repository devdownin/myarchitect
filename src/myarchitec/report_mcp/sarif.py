"""Ingestion universelle de rapports SARIF 2.1.0 (CodeQL, Roslyn, SpotBugs, Semgrep, Trivy, Checkov)."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.models import Confidence, EvidenceType, Severity
from myarchitec.common.redaction import redact_structure, redact_text
from myarchitec.common.workspace import prepare_output_dir

from .evidence import record_evidence


def _slugify(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", raw.lower()).strip("-")
    return slug or "report"


def _infer_req_id(rule_id: str, text_blob: str, tags: list[str]) -> str:
    joined = f"{rule_id} {text_blob} {' '.join(tags)}".lower()
    if any(k in joined for k in ("secret", "credential", "private-key", "api-key", "aws-access")):
        return "STD-019"
    if any(k in joined for k in ("sql", "xss", "ssrf", "auth", "csrf", "crypto", "deserial", "injection")):
        return "STD-020"
    if any(k in joined for k in ("cve-", "vuln", "dependency", "outdated", "eol", "cvss")):
        return "STD-021"
    if any(k in joined for k in ("docker", "k8s", "kubernetes", "helm", "terraform", "iac", "dockerfile")):
        return "STD-024"
    if any(k in joined for k in ("thread", "lock", "async", "deadlock", "perf", "timeout", "resilien")):
        return "STD-017"
    return "STD-004"


def _map_severity(
    sarif_level: str | None,
    req_id: str,
    security_severity: float | None,
) -> str:
    lvl = (sarif_level or "warning").strip().lower()
    if lvl == "error":
        if req_id == "STD-019" or (security_severity is not None and security_severity >= 9.0):
            return Severity.CRITICAL.value
        return Severity.HIGH.value
    if lvl == "warning":
        if security_severity is not None and security_severity >= 7.0:
            return Severity.HIGH.value
        return Severity.MEDIUM.value
    if lvl in ("note", "none"):
        return Severity.LOW.value
    return Severity.MEDIUM.value


def _index_rules(run: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rules_index: dict[str, dict[str, Any]] = {}
    tool = run.get("tool") or {}
    driver = tool.get("driver") or {}
    sources: list[dict[str, Any]] = [driver]
    for ext in tool.get("extensions") or []:
        if isinstance(ext, dict):
            sources.append(ext)
    for src in sources:
        for rule in src.get("rules") or []:
            if not isinstance(rule, dict):
                continue
            rid = str(rule.get("id") or "").strip()
            if rid:
                rules_index[rid] = rule
    return rules_index


def parse_sarif_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Valide et normalise un document SARIF 2.1.0 en constats et métriques."""
    if not isinstance(payload, dict) or not isinstance(payload.get("runs"), list):
        raise AuditError(
            ErrorCode.SCHEMA_VALIDATION_FAILED,
            "Document SARIF invalide : le champ racine `runs` doit être une liste.",
        )

    runs_meta: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []

    for run in payload["runs"]:
        if not isinstance(run, dict):
            raise AuditError(
                ErrorCode.SCHEMA_VALIDATION_FAILED,
                "Entrée SARIF invalide : chaque élément de `runs` doit être un objet.",
            )
        tool_obj = run.get("tool") or {}
        driver = tool_obj.get("driver") or {}
        tool_name = str(driver.get("name") or "sarif-tool").strip()
        tool_version = driver.get("semanticVersion") or driver.get("version")
        rules_index = _index_rules(run)

        runs_meta.append(
            {
                "name": tool_name,
                "version": str(tool_version) if tool_version else None,
                "results_count": len(run.get("results") or []),
            }
        )

        for res in run.get("results") or []:
            if not isinstance(res, dict):
                continue
            rule_id = str(res.get("ruleId") or "").strip()
            rule_def = rules_index.get(rule_id, {})
            rule_props = rule_def.get("properties") if isinstance(rule_def.get("properties"), dict) else {}
            res_props = res.get("properties") if isinstance(res.get("properties"), dict) else {}

            raw_tags = rule_props.get("tags") or res_props.get("tags") or []
            tags = [str(t) for t in raw_tags] if isinstance(raw_tags, list) else []

            sec_sev_raw = rule_props.get("security-severity") or res_props.get("security-severity")
            sec_sev: float | None = None
            if sec_sev_raw is not None:
                try:
                    sec_sev = float(sec_sev_raw)
                except (TypeError, ValueError):
                    sec_sev = None

            msg_obj = res.get("message") or {}
            raw_msg = str(msg_obj.get("text") or msg_obj.get("markdown") or rule_id or "Alerte SARIF")
            safe_msg = redact_text(raw_msg).text.strip()

            rel_path = ""
            start_line: int | None = None
            end_line: int | None = None
            excerpt = ""
            locations = res.get("locations") or []
            if isinstance(locations, list) and locations:
                phys = (locations[0] or {}).get("physicalLocation") or {}
                art_loc = phys.get("artifactLocation") or {}
                rel_path = str(art_loc.get("uri") or "").replace("\\", "/")
                if rel_path.startswith("file:///"):
                    rel_path = rel_path[len("file:///") :]
                rel_path = rel_path.lstrip("./")
                region = phys.get("region") or {}
                if region.get("startLine") is not None:
                    start_line = int(region["startLine"])
                    end_line = int(region.get("endLine") or start_line)
                snippet = (region.get("snippet") or {}).get("text")
                if isinstance(snippet, str) and snippet.strip():
                    excerpt = redact_text(snippet).text.strip()[:240]

            if not excerpt:
                excerpt = safe_msg[:240]

            req_id = _infer_req_id(rule_id, safe_msg, tags)
            level = res.get("level") or (rule_def.get("defaultConfiguration") or {}).get("level")
            severity = _map_severity(str(level) if level else None, req_id, sec_sev)

            findings.append(
                {
                    "tool": tool_name,
                    "rule_id": rule_id or "sarif-rule",
                    "req_id": req_id,
                    "severity": severity,
                    "confidence": Confidence.HIGH.value,
                    "path": rel_path or "repository",
                    "start_line": start_line,
                    "end_line": end_line,
                    "message": safe_msg,
                    "excerpt": excerpt,
                }
            )

    sev_counts = Counter(f["severity"] for f in findings)
    by_severity = {
        sev.value: int(sev_counts.get(sev.value, 0))
        for sev in (Severity.CRITICAL, Severity.HIGH, Severity.MEDIUM, Severity.LOW, Severity.INFO)
    }

    return {
        "sarif_version": str(payload.get("version") or "2.1.0"),
        "tools": runs_meta,
        "findings_count": len(findings),
        "by_severity": by_severity,
        "normalized_findings": findings,
    }


def import_sarif_report(
    sarif_path: str | Path,
    output_dir: str | Path,
    audit_id: str | None = None,
) -> dict[str, Any]:
    """Importe un rapport SARIF 2.1.0, masque les secrets et enregistre la preuve d'audit."""
    src = Path(sarif_path).resolve()
    if not src.exists() or not src.is_file():
        raise AuditError(
            ErrorCode.REPO_INACCESSIBLE,
            f"Fichier SARIF introuvable : '{sarif_path}'.",
        )

    try:
        raw_payload = json.loads(src.read_text(encoding="utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        raise AuditError(
            ErrorCode.SCHEMA_VALIDATION_FAILED,
            f"Fichier SARIF JSON invalide '{src.name}': {exc}",
        ) from exc

    parsed = parse_sarif_payload(raw_payload)
    out = prepare_output_dir(Path(output_dir))
    effective_audit_id = audit_id or f"AUD-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"

    tool_slug = _slugify(
        parsed["tools"][0]["name"] if parsed["tools"] else src.stem
    )
    artifact_rel = Path("evidence") / "tools" / f"sarif-{tool_slug}.json"
    artifact_abs = out / artifact_rel
    artifact_abs.parent.mkdir(parents=True, exist_ok=True)

    safe_parsed, _, _ = redact_structure(parsed)
    artifact_abs.write_text(
        json.dumps(safe_parsed, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    evidence_id = f"EV-SARIF-{tool_slug.upper().replace('-', '_')}"
    record_evidence(
        output_dir=out,
        verify_source=False,
        evidence={
            "evidence_id": evidence_id,
            "audit_id": effective_audit_id,
            "type": EvidenceType.TOOL_RESULT.value,
            "tool_name": parsed["tools"][0]["name"] if parsed["tools"] else "sarif",
            "artifact_path": artifact_rel.as_posix(),
            "excerpt": f"{safe_parsed['findings_count']} résultat(s) SARIF importé(s) depuis {src.name}.",
        },
    )

    return {
        **safe_parsed,
        "artifact_path": str(artifact_abs),
        "evidence_id": evidence_id,
    }
