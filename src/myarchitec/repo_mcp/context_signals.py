"""Analyse contextuelle avancée : ADR, mécanismes transverses globaux, contrats OpenAPI/AsyncAPI et migrations BDD."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from contextlib import nullcontext
import json
from pathlib import Path
import re
from typing import Any

import yaml

from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.models import Confidence, Severity, SourceKind
from myarchitec.common.redaction import redact_text
from myarchitec.common.workspace import IsolatedWorkspace, resolve_source

from .vap_dat import analyze_vap_dat_documents

ADR_DIR_NAMES = frozenset({"adr", "adrs", "decisions"})
ADR_STATUS_RE = re.compile(
    r"(?im)^(?:#{1,3}\s*(?:status|statut)\s*[:\-]?\s*|(?:\*\*|\*)?(?:status|statut)(?:\*\*|\*)?\s*[:\-]\s*)(accepted|accept[ée]|proposed|propos[ée]|deprecated|d[ée]pr[ée]ci[ée]|superseded|remplac[ée]|rejected|rejet[ée]|draft)\b"
)
ADR_HEADING_STATUS_RE = re.compile(
    r"(?is)##\s*(?:status|statut)\s*\n+\s*(accepted|accept[ée]|proposed|propos[ée]|deprecated|d[ée]pr[ée]ci[ée]|superseded|remplac[ée]|rejected|rejet[ée]|draft)\b"
)
MD_H1_RE = re.compile(r"(?m)^#\s+(.+)$")

CROSS_CUTTING_PATTERNS: tuple[tuple[str, str, str, re.Pattern[str], tuple[str, ...]], ...] = (
    # Java / Spring Boot
    ("error_handling", "spring", "@RestControllerAdvice / @ControllerAdvice", re.compile(r"@(?:Rest)?ControllerAdvice\b"), (".java", ".kt")),
    ("error_handling", "spring", "@ExceptionHandler global", re.compile(r"@ExceptionHandler\b"), (".java", ".kt")),
    ("security", "spring-security", "SecurityFilterChain / @EnableWebSecurity", re.compile(r"\bSecurityFilterChain\b|@Enable(?:Web|Method|GlobalMethod)Security\b"), (".java", ".kt")),
    ("middleware_filters", "spring-web", "OncePerRequestFilter / HandlerInterceptor / GlobalFilter", re.compile(r"\b(?:OncePerRequestFilter|HandlerInterceptor|GlobalFilter)\b"), (".java", ".kt")),
    ("resilience", "resilience4j", "Resilience4j annotations ou configuration", re.compile(r"@(?:CircuitBreaker|Retry|RateLimiter|Bulkhead)\b|resilience4j\."), (".java", ".kt", ".yml", ".yaml", ".properties")),
    ("observability", "spring-actuator", "Spring Actuator / OpenTelemetry", re.compile(r"management\.endpoints\.|@Timed\b|OpenTelemetry|MeterRegistry"), (".java", ".kt", ".yml", ".yaml", ".properties")),
    # .NET / ASP.NET Core
    ("error_handling", "aspnet", "UseExceptionHandler / IExceptionHandler / IExceptionFilter", re.compile(r"\b(?:UseExceptionHandler|IExceptionHandler|IExceptionFilter|ProblemDetails)\b"), (".cs",)),
    ("security", "aspnet-security", "AddAuthentication / AddAuthorization / UseAuthorization", re.compile(r"\b(?:AddAuthentication|AddAuthorization|UseAuthentication|UseAuthorization)\b"), (".cs",)),
    ("middleware_filters", "aspnet", "IMiddleware / ActionFilter", re.compile(r"\b(?:IMiddleware|IAsyncActionFilter|IActionFilter)\b"), (".cs",)),
    ("resilience", "polly", "Polly / AddResilienceHandler", re.compile(r"\b(?:AddResilienceHandler|AddStandardResilienceHandler|Policy\.Handle)\b"), (".cs",)),
    ("observability", "aspnet-otel", "AddHealthChecks / OpenTelemetry", re.compile(r"\b(?:AddHealthChecks|MapHealthChecks|AddOpenTelemetry)\b"), (".cs", ".json")),
)

DESTRUCTIVE_SQL_RE = re.compile(r"(?i)\b(DROP\s+TABLE|DROP\s+COLUMN|TRUNCATE\s+TABLE)\b")
DESTRUCTIVE_EF_RE = re.compile(r"\b(DropTable|DropColumn)\s*\(")
ADD_NOT_NULL_NO_DEFAULT_RE = re.compile(
    r"(?is)\bALTER\s+TABLE\s+([A-Za-z0-9_.\"`]+)\s+ADD\s+(?:COLUMN\s+)?([A-Za-z0-9_\"`]+)\s+"
    r"(?:(?!\bDEFAULT\b)[^;])*?\bNOT\s+NULL\b(?![^;]*\bDEFAULT\b)"
)
SQL_CREATE_OR_ALTER_TABLE_RE = re.compile(
    r"(?i)\b(?:CREATE|ALTER)\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:[A-Za-z0-9_\"`]+\.)?([A-Za-z0-9_\"`]+)"
)
SQL_FK_RE = re.compile(
    r"(?i)\bFOREIGN\s+KEY\s*\(\s*([A-Za-z0-9_\"`]+)\s*\)|\bREFERENCES\s+[A-Za-z0-9_.\"`]+\s*\("
)
SQL_INDEX_COL_RE = re.compile(
    r"(?i)\bCREATE\s+(?:UNIQUE\s+)?INDEX\b[^;]*\(\s*([A-Za-z0-9_\"`,\s]+)\)"
)
EF_CREATE_OR_ALTER_TABLE_RE = re.compile(
    r'(?:CreateTable|AddColumn)\s*[^;]*?table\s*:\s*"([A-Za-z0-9_]+)"|(?:migrationBuilder\.CreateTable\s*\(\s*name:\s*"([A-Za-z0-9_]+)")'
)
EF_FK_RE = re.compile(r'AddForeignKey\s*\(|foreignKey\s*:\s*x\s*=>\s*x\.Column')
EF_INDEX_RE = re.compile(r'CreateIndex\s*\(')
LIQUIBASE_TABLE_RE = re.compile(r'tableName\s*[=:]\s*["\']?([A-Za-z0-9_]+)')


def _normalize_adr_status(raw: str | None) -> str:
    if not raw:
        return "Unknown"
    low = raw.strip().lower()
    if low.startswith("accept"):
        return "Accepted"
    if low.startswith("propos"):
        return "Proposed"
    if low.startswith("deprec") or low.startswith("dépr"):
        return "Deprecated"
    if low.startswith("supersed") or low.startswith("remplac"):
        return "Superseded"
    if low.startswith("reject") or low.startswith("rejet"):
        return "Rejected"
    if low == "draft":
        return "Draft"
    return raw.strip().capitalize()


def _is_adr_file(rel: str) -> bool:
    p = Path(rel)
    if p.suffix.lower() != ".md":
        return False
    parts_lower = [part.lower() for part in p.parts[:-1]]
    name_upper = p.name.upper()
    if name_upper == "ARCHITECTURE.MD":
        return True
    if name_upper.startswith("ADR-") or name_upper.startswith("ADR_"):
        return True
    if any(d in parts_lower for d in ADR_DIR_NAMES) and name_upper not in ("README.MD", "INDEX.MD", "TEMPLATE.MD"):
        return True
    return False


def _extract_adrs(root_path: Path, files: list[Path]) -> list[dict[str, Any]]:
    adrs: list[dict[str, Any]] = []
    for path in files:
        rel = path.relative_to(root_path).as_posix()
        if not _is_adr_file(rel):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        h1 = MD_H1_RE.search(text)
        title = h1.group(1).strip() if h1 else path.stem
        st_match = ADR_STATUS_RE.search(text) or ADR_HEADING_STATUS_RE.search(text)
        status = _normalize_adr_status(st_match.group(1) if st_match else None)
        body_lines = [
            ln.strip()
            for ln in text.splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        excerpt_raw = " ".join(body_lines)[:220]
        adrs.append(
            {
                "path": rel,
                "title": redact_text(title).text,
                "status": status,
                "excerpt": redact_text(excerpt_raw).text,
            }
        )
    return adrs


def _extract_cross_cutting(root_path: Path, files: list[Path]) -> dict[str, Any]:
    mechanisms: list[dict[str, Any]] = []
    categories_present: set[str] = set()
    seen: set[tuple[str, str, int]] = set()

    for path in files:
        rel = path.relative_to(root_path).as_posix()
        parts_lower = [p.lower() for p in Path(rel).parts]
        if "test" in parts_lower or "tests" in parts_lower:
            continue
        suffix = path.suffix.lower()
        if suffix not in (".java", ".kt", ".cs", ".yml", ".yaml", ".properties", ".json"):
            continue
        if suffix == ".json" and not path.name.lower().startswith("appsettings"):
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for category, framework, label, regex, exts in CROSS_CUTTING_PATTERNS:
            if suffix not in exts:
                continue
            for idx, line in enumerate(lines, start=1):
                if regex.search(line):
                    key = (label, rel, idx)
                    if key not in seen:
                        seen.add(key)
                        categories_present.add(category)
                        mechanisms.append(
                            {
                                "category": category,
                                "framework": framework,
                                "mechanism": label,
                                "path": rel,
                                "line": idx,
                            }
                        )
                    break  # une occurrence par pattern et par fichier suffit

    notes: list[str] = []
    if "error_handling" in categories_present:
        notes.append(
            "Gestion globale des erreurs détectée (@ControllerAdvice / UseExceptionHandler) : "
            "vérifier qu'un endpoint sans try/catch local n'est pas déjà couvert globalement."
        )
    if "security" in categories_present or "middleware_filters" in categories_present:
        notes.append(
            "Chaîne de sécurité ou filtre HTTP global détecté : vérifier la configuration "
            "transverse avant de signaler une route sans annotation locale."
        )
    if "resilience" in categories_present:
        notes.append(
            "Mécanismes de résilience globaux (Resilience4j / Polly) détectés : "
            "corréler avec les appels sortants avant d'évaluer STD-017/STD-018."
        )
    return {
        "mechanisms": mechanisms,
        "categories_present": sorted(categories_present),
        "false_positive_guard_notes": notes,
    }


def _analyze_api_contracts(root_path: Path, files: list[Path]) -> dict[str, Any]:
    specs: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []

    for path in files:
        suffix = path.suffix.lower()
        if suffix not in (".yaml", ".yml", ".json"):
            continue
        rel = path.relative_to(root_path).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        if not any(k in text for k in ("openapi", "swagger", "asyncapi")):
            continue

        try:
            data = json.loads(text) if suffix == ".json" else yaml.safe_load(text)
        except (json.JSONDecodeError, yaml.YAMLError):
            continue
        if not isinstance(data, dict):
            continue

        kind: str | None = None
        spec_ver = ""
        if "openapi" in data:
            kind = "openapi"
            spec_ver = str(data.get("openapi") or "")
        elif "swagger" in data:
            kind = "swagger"
            spec_ver = str(data.get("swagger") or "")
        elif "asyncapi" in data:
            kind = "asyncapi"
            spec_ver = str(data.get("asyncapi") or "")
        if not kind:
            continue

        info = data.get("info") if isinstance(data.get("info"), dict) else {}
        title = str(info.get("title") or path.stem)
        api_version = str(info.get("version") or "").strip()

        if kind in ("openapi", "swagger"):
            paths = data.get("paths") if isinstance(data.get("paths"), dict) else {}
            op_count = 0
            ops_without_errors: list[str] = []
            ops_without_doc: list[str] = []
            has_versioned_path = any(re.search(r"/v\d+(?:/|$)", str(p)) for p in paths)
            has_problem_details = (
                "application/problem+json" in text or "ProblemDetails" in text
            )

            for p_key, p_item in paths.items():
                if not isinstance(p_item, dict):
                    continue
                for method, op in p_item.items():
                    if str(method).lower() not in (
                        "get", "post", "put", "patch", "delete", "head", "options"
                    ) or not isinstance(op, dict):
                        continue
                    op_count += 1
                    op_label = f"{str(method).upper()} {p_key}"
                    if not (op.get("summary") or op.get("description")):
                        ops_without_doc.append(op_label)
                    responses = op.get("responses") if isinstance(op.get("responses"), dict) else {}
                    has_err_resp = any(
                        str(code).startswith(("4", "5")) or str(code).lower() == "default"
                        for code in responses
                    )
                    if not has_err_resp:
                        ops_without_errors.append(op_label)

            components = data.get("components") if isinstance(data.get("components"), dict) else {}
            sec_schemes = components.get("securitySchemes") or data.get("securityDefinitions") or {}
            has_security = bool(sec_schemes) or bool(data.get("security"))

            if not api_version and not has_versioned_path:
                issues.append(
                    {
                        "rule_id": "API-001",
                        "req_id": "STD-009",
                        "severity": Severity.MEDIUM.value,
                        "confidence": Confidence.HIGH.value,
                        "path": rel,
                        "message": f"Contrat {kind.upper()} sans version (`info.version` ou préfixe `/vN/`) dans '{rel}'.",
                    }
                )
            if not has_security:
                issues.append(
                    {
                        "rule_id": "API-002",
                        "req_id": "STD-010",
                        "severity": Severity.HIGH.value,
                        "confidence": Confidence.HIGH.value,
                        "path": rel,
                        "message": f"Contrat {kind.upper()} '{rel}' sans `securitySchemes` ni clause `security` déclarée.",
                    }
                )
            if ops_without_errors or (op_count > 0 and not has_problem_details):
                detail = (
                    f"{len(ops_without_errors)} opération(s) sans réponse 4xx/5xx"
                    if ops_without_errors
                    else "aucun schéma `application/problem+json` / `ProblemDetails`"
                )
                issues.append(
                    {
                        "rule_id": "API-003",
                        "req_id": "STD-011",
                        "severity": Severity.MEDIUM.value,
                        "confidence": Confidence.HIGH.value,
                        "path": rel,
                        "message": f"Gestion d'erreur API incomplète dans '{rel}' ({detail}).",
                    }
                )
            if ops_without_doc:
                issues.append(
                    {
                        "rule_id": "API-004",
                        "req_id": "STD-012",
                        "severity": Severity.LOW.value,
                        "confidence": Confidence.HIGH.value,
                        "path": rel,
                        "message": f"{len(ops_without_doc)} opération(s) sans `summary`/`description` dans '{rel}'.",
                    }
                )

            specs.append(
                {
                    "path": rel,
                    "kind": kind,
                    "spec_version": spec_ver,
                    "api_version": api_version or None,
                    "title": title,
                    "operations_count": op_count,
                    "channels_count": 0,
                    "has_security": has_security,
                }
            )
        else:
            channels = data.get("channels") if isinstance(data.get("channels"), dict) else {}
            channels_without_payload: list[str] = []
            for ch_name, ch_val in channels.items():
                if not isinstance(ch_val, dict):
                    continue
                if "payload" not in json.dumps(ch_val):
                    channels_without_payload.append(str(ch_name))
            if channels_without_payload:
                issues.append(
                    {
                        "rule_id": "API-004",
                        "req_id": "STD-012",
                        "severity": Severity.LOW.value,
                        "confidence": Confidence.MEDIUM.value,
                        "path": rel,
                        "message": (
                            f"Contrat AsyncAPI '{rel}' : {len(channels_without_payload)} canal/canaux "
                            "sans schéma `payload` explicite."
                        ),
                    }
                )
            specs.append(
                {
                    "path": rel,
                    "kind": "asyncapi",
                    "spec_version": spec_ver,
                    "api_version": api_version or None,
                    "title": title,
                    "operations_count": 0,
                    "channels_count": len(channels),
                    "has_security": bool(
                        (data.get("components") or {}).get("securitySchemes")
                        if isinstance(data.get("components"), dict)
                        else False
                    ),
                }
            )

    return {"specs": specs, "issues": issues}


def _module_root_of(rel: str) -> str:
    parts = Path(rel).parts
    if len(parts) >= 2 and parts[0].lower() in ("services", "modules", "apps", "packages", "src"):
        return f"{parts[0]}/{parts[1]}" if len(parts) > 2 else parts[0]
    return parts[0] if len(parts) > 1 else "root"


def _detect_migration_tool(rel: str, text: str) -> str | None:
    p = Path(rel)
    name_low = p.name.lower()
    rel_low = rel.lower()
    if p.suffix.lower() == ".sql":
        if re.match(r"^[vr]\d*__.*\.sql$", name_low) or "db/migration" in rel_low or "flyway" in rel_low:
            return "flyway"
        if "liquibase" in rel_low or "-- liquibase formatted sql" in text.lower():
            return "liquibase"
    if "changelog" in name_low and p.suffix.lower() in (".xml", ".yaml", ".yml"):
        return "liquibase"
    if p.suffix.lower() == ".cs" and "migrations" in [x.lower() for x in p.parts] and ": Migration" in text:
        return "ef-core"
    return None


def _analyze_database_migrations(root_path: Path, files: list[Path]) -> dict[str, Any]:
    migrations: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    table_modules: dict[str, set[str]] = defaultdict(set)
    table_paths: dict[str, list[str]] = defaultdict(list)

    all_migration_texts: list[tuple[str, str, str]] = []
    for path in files:
        rel = path.relative_to(root_path).as_posix()
        if path.suffix.lower() not in (".sql", ".xml", ".yaml", ".yml", ".cs"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        tool = _detect_migration_tool(rel, text)
        if tool:
            all_migration_texts.append((rel, tool, text))

    # Collecte globale des colonnes indexées pour DB-003
    indexed_cols: set[str] = set()
    has_ef_create_index = False
    for _, tool, text in all_migration_texts:
        for m in SQL_INDEX_COL_RE.finditer(text):
            for col in m.group(1).split(","):
                cleaned = col.strip().strip('"`').lower()
                if cleaned:
                    indexed_cols.add(cleaned)
        if tool == "ef-core" and EF_INDEX_RE.search(text):
            has_ef_create_index = True

    for rel, tool, text in all_migration_texts:
        lines = text.splitlines()
        tables: set[str] = set()
        if tool == "ef-core":
            for m in EF_CREATE_OR_ALTER_TABLE_RE.finditer(text):
                tname = (m.group(1) or m.group(2) or "").strip().lower()
                if tname:
                    tables.add(tname)
        elif tool == "liquibase" and Path(rel).suffix.lower() in (".xml", ".yaml", ".yml"):
            for m in LIQUIBASE_TABLE_RE.finditer(text):
                tables.add(m.group(1).strip().lower())
        else:
            for m in SQL_CREATE_OR_ALTER_TABLE_RE.finditer(text):
                tname = m.group(1).strip().strip('"`').lower()
                if tname:
                    tables.add(tname)

        mod_root = _module_root_of(rel)
        for tname in tables:
            table_modules[tname].add(mod_root)
            table_paths[tname].append(rel)

        migrations.append({"tool": tool, "path": rel, "module": mod_root, "tables": sorted(tables)})

        # DB-001: opérations destructives sans expand-contract
        safe_marker = "expand-contract" in text.lower() or "safe-drop" in text.lower()
        if not safe_marker:
            for idx, ln in enumerate(lines, start=1):
                m_destr = DESTRUCTIVE_EF_RE.search(ln) if tool == "ef-core" else DESTRUCTIVE_SQL_RE.search(ln)
                if m_destr:
                    issues.append(
                        {
                            "rule_id": "DB-001",
                            "req_id": "STD-014",
                            "severity": Severity.HIGH.value,
                            "confidence": Confidence.HIGH.value,
                            "path": rel,
                            "line": idx,
                            "message": f"Migration destructive `{m_destr.group(1)}` sans stratégie `expand-contract`.",
                        }
                    )
                    break

        # DB-002: ALTER TABLE ADD ... NOT NULL sans DEFAULT
        if tool != "ef-core":
            for m_nn in ADD_NOT_NULL_NO_DEFAULT_RE.finditer(text):
                line_no = text[: m_nn.start()].count("\n") + 1
                issues.append(
                    {
                        "rule_id": "DB-002",
                        "req_id": "STD-014",
                        "severity": Severity.MEDIUM.value,
                        "confidence": Confidence.HIGH.value,
                        "path": rel,
                        "line": line_no,
                        "message": f"Ajout de colonne `NOT NULL` sans `DEFAULT` sur `{m_nn.group(1)}.{m_nn.group(2)}` (risque d'échec en rolling upgrade).",
                    }
                )

        # DB-003: FK sans index correspondant détecté
        if tool == "ef-core":
            if EF_FK_RE.search(text) and not has_ef_create_index:
                issues.append(
                    {
                        "rule_id": "DB-003",
                        "req_id": "STD-015",
                        "severity": Severity.MEDIUM.value,
                        "confidence": Confidence.MEDIUM.value,
                        "path": rel,
                        "line": 1,
                        "message": f"Clé étrangère EF Core dans '{rel}' sans `CreateIndex` explicite détecté.",
                    }
                )
        else:
            for m_fk in SQL_FK_RE.finditer(text):
                fk_col = (m_fk.group(1) or "").strip().strip('"`').lower()
                if fk_col and fk_col not in indexed_cols:
                    line_no = text[: m_fk.start()].count("\n") + 1
                    issues.append(
                        {
                            "rule_id": "DB-003",
                            "req_id": "STD-015",
                            "severity": Severity.MEDIUM.value,
                            "confidence": Confidence.MEDIUM.value,
                            "path": rel,
                            "line": line_no,
                            "message": f"Clé étrangère sur colonne `{fk_col}` sans `CREATE INDEX` détecté dans les migrations.",
                        }
                    )

    # DB-004: Shared Database multi-modules
    for tname, mods in sorted(table_modules.items()):
        if len(mods) > 1:
            paths_sample = sorted(set(table_paths[tname]))[:4]
            issues.append(
                {
                    "rule_id": "DB-004",
                    "req_id": "STD-013",
                    "severity": Severity.HIGH.value,
                    "confidence": Confidence.MEDIUM.value,
                    "path": paths_sample[0],
                    "line": 1,
                    "message": (
                        f"Table '{tname}' modifiée par plusieurs modules/services ({', '.join(sorted(mods))}) : "
                        "risque d'anti-pattern Shared Database."
                    ),
                }
            )

    return {"migrations": migrations, "issues": issues}


def _analyze_rgpd_and_batch_signals(root_path: Path, files: list[Path]) -> dict[str, Any]:
    """Détecte les signaux transverses RGPD (PII, purge, cloisonnement) et batch/MFT/legacy."""
    pii_re = re.compile(
        r"\b(?:email|iban|bic|nir|ssn|immatriculation|plaque|badge|obu|telephone|phone|adresse|dateNaissance|birthDate)\b",
        re.I,
    )
    retention_re = re.compile(r"\b(?:retention|purge|anonymiz|anonymis|pseudonym|gdpr|rgpd)\b", re.I)
    tenant_re = re.compile(r"\b(?:tenant_id|tenantId|sca_id|scaId|concession_id|concessionId|code_sca|locataire)\b", re.I)
    batch_re = re.compile(
        r"\b(?:JobBuilder|StepBuilder|FlatFileItemReader|JobExecutionContext|IHostedService|Hangfire|ChannelSftp|SftpClient|JSch)\b|@EnableBatchProcessing\b"
    )
    batch_resilience_re = re.compile(
        r"\b(?:idempoten|checksum|sha256|md5|acquittement|reconcili|quarantaine|dlq|dead[-_]?letter|alert|micrometer|prometheus)\b",
        re.I,
    )
    legacy_re = re.compile(
        r"\b(?:oracle\.forms|frmservlet|webutil|datastage|dsjob|org\.apache\.struts|weblogic|websphere)\b",
        re.I,
    )

    pii_files: list[str] = []
    retention_files: list[str] = []
    tenant_files: list[str] = []
    batch_files: list[str] = []
    batch_resilience_files: list[str] = []
    legacy_hits: list[dict[str, str]] = []

    code_exts = frozenset({".java", ".kt", ".cs", ".py", ".ts", ".js", ".sql", ".yml", ".yaml", ".properties", ".xml", ".sh"})
    legacy_exts = frozenset({".fmb", ".mmb", ".pll", ".rdf", ".fmt", ".dsx", ".isx", ".aspx", ".cbl", ".cob", ".frm", ".vbp"})

    for path in files:
        rel = path.relative_to(root_path).as_posix()
        parts_low = [p.lower() for p in Path(rel).parts]
        if "test" in parts_low or "tests" in parts_low:
            continue
        suffix = path.suffix.lower()
        if suffix in legacy_exts:
            legacy_hits.append({"path": rel, "kind": suffix.lstrip(".")})
            continue
        if suffix not in code_exts:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if pii_re.search(text):
            pii_files.append(rel)
        if retention_re.search(text):
            retention_files.append(rel)
        if tenant_re.search(text):
            tenant_files.append(rel)
        if batch_re.search(text):
            batch_files.append(rel)
        if batch_resilience_re.search(text):
            batch_resilience_files.append(rel)
        if legacy_re.search(text):
            legacy_hits.append({"path": rel, "kind": "reference"})

    rgpd_issues: list[dict[str, Any]] = []
    if pii_files and not retention_files:
        rgpd_issues.append(
            {
                "rule_id": "RGPD-CTX-001",
                "req_id": "STD-031",
                "severity": Severity.MEDIUM.value,
                "confidence": Confidence.MEDIUM.value,
                "path": pii_files[0],
                "message": (
                    f"Champs potentiellement PII détectés dans {len(pii_files)} fichier(s) "
                    "sans mécanisme explicite de purge, rétention ou anonymisation détecté."
                ),
            }
        )

    batch_legacy_issues: list[dict[str, Any]] = []
    if batch_files and not batch_resilience_files:
        batch_legacy_issues.append(
            {
                "rule_id": "BATCH-CTX-001",
                "req_id": "STD-032",
                "severity": Severity.HIGH.value,
                "confidence": Confidence.MEDIUM.value,
                "path": batch_files[0],
                "message": (
                    f"Traitements batch/MFT détectés dans {len(batch_files)} fichier(s) sans indice "
                    "d'idempotence, de contrôle d'intégrité, de réconciliation d'AR ou de supervision."
                ),
            }
        )
    if legacy_hits:
        batch_legacy_issues.append(
            {
                "rule_id": "LEGACY-CTX-001",
                "req_id": "STD-033",
                "severity": Severity.HIGH.value,
                "confidence": Confidence.HIGH.value,
                "path": legacy_hits[0]["path"],
                "message": (
                    f"{len(legacy_hits)} composant(s) ou référence(s) legacy détecté(s) : "
                    "vérifier la maintenabilité, le PRA et la trajectoire de décommissionnement."
                ),
            }
        )

    return {
        "rgpd": {
            "pii_files_count": len(pii_files),
            "pii_files": pii_files[:20],
            "retention_mechanisms_count": len(retention_files),
            "tenant_isolation_markers_count": len(tenant_files),
            "issues": rgpd_issues,
        },
        "batch_legacy": {
            "batch_files_count": len(batch_files),
            "batch_files": batch_files[:20],
            "resilience_markers_count": len(batch_resilience_files),
            "legacy_hits": legacy_hits[:20],
            "issues": batch_legacy_issues,
        },
    }


def analyze_context_signals(
    source_path: str | Path,
    ref: str | None = None,
    extra_excludes: Sequence[str] = (),
    arch_doc_paths: Sequence[str | Path] = (),
) -> dict[str, Any]:
    """Collecte en lecture seule ADR, mécanismes transverses globaux, contrats API, migrations BDD, VAP/DAT, RGPD et batch/legacy."""
    descriptor = resolve_source(source_path, ref=ref, extra_excludes=extra_excludes)
    use_isolated = descriptor.kind == SourceKind.GIT_REMOTE or (
        ref is not None and descriptor.kind == SourceKind.GIT_LOCAL
    )
    ctx = (
        IsolatedWorkspace(descriptor, extra_excludes=extra_excludes)
        if use_isolated
        else nullcontext(Path(descriptor.resolved_root))
    )

    with ctx as root:
        root_path = Path(root).resolve()
        files = list(iter_audit_files(root_path, extra_excludes=extra_excludes))
        adrs = _extract_adrs(root_path, files)
        cross_cutting = _extract_cross_cutting(root_path, files)
        api_contracts = _analyze_api_contracts(root_path, files)
        db_migrations = _analyze_database_migrations(root_path, files)
        extra_signals = _analyze_rgpd_and_batch_signals(root_path, files)

    vap_dat = analyze_vap_dat_documents(
        source_path=source_path,
        ref=ref,
        arch_doc_paths=arch_doc_paths,
        cross_check_code=False,
        extra_excludes=extra_excludes,
    )

    return {
        "source": descriptor.model_dump(mode="json"),
        "adrs": adrs,
        "cross_cutting": cross_cutting,
        "api_contracts": api_contracts,
        "database_migrations": db_migrations,
        "vap_dat": vap_dat,
        "rgpd_signals": extra_signals["rgpd"],
        "batch_legacy_signals": extra_signals["batch_legacy"],
        "summary": {
            "adrs_count": len(adrs),
            "cross_cutting_count": len(cross_cutting["mechanisms"]),
            "api_specs_count": len(api_contracts["specs"]),
            "api_issues_count": len(api_contracts["issues"]),
            "migrations_count": len(db_migrations["migrations"]),
            "db_issues_count": len(db_migrations["issues"]),
            "vap_dat_docs_count": vap_dat["summary"]["documents_count"],
            "vap_dat_issues_count": vap_dat["summary"]["issues_count"],
            "rgpd_issues_count": len(extra_signals["rgpd"]["issues"]),
            "batch_legacy_issues_count": len(extra_signals["batch_legacy"]["issues"]),
        },
    }
