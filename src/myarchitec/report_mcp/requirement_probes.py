"""Par où commencer l'enquête d'une exigence : les textes qui révèlent sa preuve, ou son contraire.

Sans ces indices, le modèle dépense un premier appel à demander des recherches prévisibles. L'outil les fait d'avance
et montre les lignes trouvées. Un texte absent est dit absent : c'est souvent ce qui montre qu'une exigence est sans
objet. Ces listes orientent, elles ne concluent rien.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import re

from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.redaction import redact_text
from myarchitec.repo_mcp.db_access import is_test_path

PROBES: dict[str, tuple[str, ...]] = {
    "STD-001": ("ArchUnit", "slices()", "deptrac", "dependency-cruiser", "import-linter", "madge", "NetArchTest"),
    "STD-002": ("ApplicationModule", "@NamedInterface", "module-info", "InternalsVisibleTo", "schema =", ".internal.", "\"private\": true"),
    "STD-003": (".domain;", ".domain.", "/domain/", "Port ", "import jakarta.persistence", "import org.springframework", "from sqlalchemy", "Microsoft.EntityFrameworkCore"),
    "STD-004": ("@RestController", "[ApiController]", "@Service", "@Repository", "APIRouter", ".application", ".infrastructure", ".adapter"),
    "STD-005": ("@Autowired", "@Inject", "@RequiredArgsConstructor", "static final Map", "public static ", "AddSingleton", "getInstance()", "global "),
    "STD-006": ("@ControllerAdvice", "@RestControllerAdvice", "@ExceptionHandler", "UseExceptionHandler", "IExceptionHandler", "exception_handler", "catch (Exception", "except Exception", "ErrorHandler"),
    "STD-007": ("openapi", "swagger", "asyncapi", "syntax = \"proto", "/v1/", "ApiVersion", "deprecated", "springdoc"),
    "STD-008": ("@Valid", "@Validated", "@NotNull", "@NotBlank", "FluentValidation", "[Required]", "BaseModel", "z.object", "@RequestBody", "Dto"),
    "STD-009": ("ProblemDetail", "problem+json", "AddProblemDetails", "ErrorResponse", "include-stacktrace", "printStackTrace", "traceback"),
    "STD-010": ("flyway", "liquibase", "alembic", "ddl-auto", "Migrate()", "EnsureCreated", "create_all", "db/migration"),
    "STD-011": ("@Transactional", "TransactionTemplate", "BeginTransaction", "SaveChanges", "session.begin", "transaction.atomic", "RestClient", "KafkaTemplate", "HttpClient"),
    "STD-012": ("open-in-view", "Pageable", "PageRequest", "findAll()", "FetchType.EAGER", "JOIN FETCH", "EntityGraph", ".Include(", ".Skip(", "limit="),
    "STD-013": ("@KafkaListener", "@RabbitListener", "IConsumer<", "KafkaConsumer", "idempot", "messageId", "event_id", "enable.idempotence", "exactly_once", "ON CONFLICT"),
    "STD-014": ("DeadLetter", "dead-letter", ".DLT", "dlq", "@RetryableTopic", "DefaultErrorHandler", "BackOff", "max-attempts", "UseMessageRetry", "ack-mode"),
    "STD-015": ("outbox", "avro", "protobuf", "schema.registry", "JsonSerializer", "KafkaTransactionManager", "transactional.id", "debezium", "AddEntityFrameworkOutbox"),
    "STD-016": ("timeout", "connectTimeout", "readTimeout", "responseTimeout", "WebClient", "RestTemplate", "HttpClient", "requests.", "@FeignClient", "axios"),
    "STD-017": ("resilience4j", "@CircuitBreaker", "@Retry", "Polly", "AddResilienceHandler", "tenacity", "bulkhead", "maxAttempts", "exponential", "jitter"),
    "STD-018": ("graceful", "shutdown", "preStop", "HttpSession", "spring-session", "stop_grace_period", "ConcurrentHashMap", "AtomicLong", "replicas"),
    "STD-019": ("vault", "SealedSecret", "ExternalSecret", "secretKeyRef", "password", "api-key", "KeyVault", "secretsmanager", "gitleaks"),
    "STD-020": ("SecurityFilterChain", "oauth2", "@PreAuthorize", "[Authorize", "AddAuthentication", "permitAll", "AllowAnonymous", "cors", "csrf", "ssl"),
    "STD-021": ("FROM ", "USER ", ":latest", "trivy", "dependabot", "grype", "dependency-check", "package-lock", "@sha256"),
    "STD-022": ("logstash", "JsonLayout", "structured.format", "Serilog", "structlog", "log.info", "logger.info", "LogInformation", "email", "mask"),
    "STD-023": ("traceparent", "traceId", "micrometer", "opentelemetry", "otlp", "prometheus", "correlation", "MDC."),
    "STD-024": ("livenessProbe", "readinessProbe", "health/liveness", "health/readiness", "HEALTHCHECK", "MapHealthChecks", "exposure", "actuator", "management.server.port"),
    "STD-025": ("@Test", "[Fact]", "[Theory]", "def test_", "describe(", "assertThat", "Assert.", "@ParameterizedTest", "coverage", "jacoco"),
    "STD-026": ("Testcontainers", "@Container", "@SpringBootTest", "@EmbeddedKafka", "WebApplicationFactory", "services:", "embedded", "h2"),
    "STD-027": ("ArchUnit", "NetArchTest", "sonar", "qualitygate", "quality gate", "checkstyle", "spotless", "ruff", "eslint", "dependency-cruiser"),
    "STD-028": ("DAT", "architecture", "ADR", "C4", "docs/", "decision"),
    "STD-029": ("RPO", "RTO", "RGPD", "GDPR", "chiffrement", "encryption", "réversibilité", "PRA"),
    "STD-030": ("email", "phone", "firstName", "birth", "address", "iban", "mask", "encrypt", "pii", "RGPD"),
    "STD-031": ("retention", "purge", "deleteOlderThan", "anonymi", "ttl", "export", "expire", "log.retention"),
    "STD-032": ("@Scheduled", "@EnableBatchProcessing", "Quartz", "Hangfire", "cron", "sftp", "celery", "reconcil", "JobRepository"),
    "STD-033": ("legacy", "deprecated", "decommission", "sunset", "RPO", "RTO", "restore", "disaster"),
    "STD-034": ("java.version", "FROM ", "TargetFramework", "python_requires", "requires-python", "\"node\":", "spring-boot", "postgres:"),
    "STD-035": ("TODO", "FIXME", "HACK", "sonar", "@Deprecated", "technical debt", "dette", "refactor"),
    "AI-001": ("McpServer", "@Tool", "@mcp.tool", "ToolCallback", "inputSchema", "prompt injection", "allowlist", "sandbox", "approval"),
    "AI-002": ("prompt", "token", "ChatClient", "openai", "anthropic", "redact", "usage", "langfuse"),
    "AI-003": ("max-tokens", "max_tokens", "maxTokens", "timeout", "fallback", "eval", "budget", "circuitBreaker"),
    "SC-001": ("cyclonedx", "spdx", "syft", "sbom", "cosign", "attest", "slsa", "provenance"),
    "SC-002": ("permissions:", "id-token: write", "uses: ", "secrets.", "pull_request_target", "pin", "image: "),
    "SC-003": ("SECURITY.md", "vulnerab", "CVE", "SLA", "incident", "disclosure", "audit log", "NIS2", "DORA"),
    "FE-001": ("aria-", "alt=", "jsx-a11y", "axe-core", "@axe-core", "role=", "lang=", "tabindex", "wcag"),
    "FE-002": ("Content-Security-Policy", "contentSecurityPolicy", "dangerouslySetInnerHTML", "innerHTML", "bypassSecurityTrust", "localStorage", "DOMPurify", "unsafe-inline", "HttpOnly"),
    "FE-003": ("lazy(", "loadChildren", "import(", "manualChunks", "budgets", "size-limit", "bundle", "gzip"),
    "ECO-001": ("limits:", "requests:", "MaxRAMPercentage", "-Xmx", "mem_limit", "max-old-space-size", "maximum-pool-size", "cpus:"),
    "ECO-002": ("compression", "gzip", "Cache-Control", "@Cacheable", "ETag", "retention", "maxHistory", "expireAfterWrite", "retention-days"),
    "MT-001": ("tenant", "TenantId", "tenant_id", "X-Tenant", "HasQueryFilter", "ROW LEVEL SECURITY", "@TenantId", "multiTenancy"),
    "MT-002": ("region", "eu-west", "europe-", "francecentral", "westeurope", "sous-traitant", "subprocessor", "residency"),
    "MT-003": ("kms", "KeyVault", "encryptionKey", "tenant", "export", "key rotation", "BYOK"),
    "OPS-001": ("RollingUpdate", "maxUnavailable", "canary", "blue-green", "rollback", "argo", "helm upgrade", "--atomic", "update_config"),
    "OPS-002": ("slo", "sli", "PrometheusRule", "alertmanager", "alert:", "runbook", "grafana", "expr:"),
    "OPS-003": ("backup", "pg_dump", "restore", "velero", "snapshot", "RPO", "RTO", "pgbackrest"),
    "DORA-001": ("timeout", "circuitbreaker", "CircuitBreaker", "fallback", "retry", "resilience4j", "Polly", "bulkhead"),
    "DORA-002": ("audit", "correlation", "traceId", "@CreatedBy", "@Audited", "append-only", "immutable", "actor"),
    "DORA-003": ("RTO", "RPO", "backup", "restore", "replication", "failover", "min.insync.replicas", "replicas"),
    "DORA-004": ("https://", "Adapter", "Gateway", "@FeignClient", "stripe", "aws", "azure", "third-party"),
    "HDS-001": ("ssl", "tls", "https", "encrypt", "sslmode", "StorageEncrypted", "patient", "keystore"),
    "HDS-002": ("patient", "mfa", "@PreAuthorize", "hasRole", "audit", "[Authorize", "accessLog", "PolicyEnforcement"),
    "HDS-003": ("region", "HDS", "eu-west", "francecentral", "europe-west", "patient", "hébergeur"),
    "HDS-004": ("pseudonym", "anonym", "faker", "synthetic", "patient", "fixture", "seed"),
}
# Ces exigences se prouvent dans les tests : les en exclure ferait conclure à leur absence.
IN_TESTS = {"STD-001", "STD-013", "STD-025", "STD-026", "STD-027", "AI-003", "FE-001", "MT-001"}
_PROSE = {".md", ".adoc", ".rst", ".txt"}
_MAX_LINES = 6
_MAX_SCAN = 1_000_000


def probe(root: Path, req_ids: Sequence[str], room: int = 16_000) -> str:
    """Les lignes qui portent les indices de ces exigences, secrets masqués, en un seul parcours du dépôt."""
    # Un sigle court se cherche en début de mot : « ssl » n'est pas dans « openssl ».
    wanted = {(r, t): re.compile((r"(?<![^\W_])" if t.isalnum() and len(t) <= 4 else "") + re.escape(t.casefold())) for r in req_ids for t in PROBES.get(r, ())}
    hits: dict[tuple[str, str], list[str]] = {k: [] for k in wanted}
    count = dict.fromkeys(wanted, 0)
    base = root.resolve()
    # Le code et la configuration d'abord : une documentation qui parle d'une technique ne prouve pas qu'elle est en place.
    for path in sorted(iter_audit_files(root), key=lambda p: p.suffix.lower() in _PROSE):
        rel = path.relative_to(base).as_posix()
        test = is_test_path(rel)
        keys = [k for k in wanted if not test or k[0] in IN_TESTS]
        if not keys or path.stat().st_size > _MAX_SCAN:
            continue
        raw = path.read_bytes()
        if b"\0" in raw[:4096]:
            continue
        shown: dict[tuple[str, str], int] = {}
        for i, line in enumerate(raw.decode("utf-8", "replace").splitlines(), 1):
            low = line.casefold()
            for k in keys:
                if wanted[k].search(low):
                    count[k] += 1
                    # Deux lignes par fichier au plus : mieux vaut voir plusieurs fichiers que dix fois le même.
                    if len(hits[k]) < _MAX_LINES and shown.get(k, 0) < 2:
                        hits[k].append(f"{rel}:{i}: {line.strip()[:200]}")
                        shown[k] = shown.get(k, 0) + 1
    out: list[str] = []
    each = room // max(1, len(req_ids))
    for r in req_ids:
        absent = [t for t in PROBES.get(r, ()) if not count[(r, t)]]
        text = [f"### {r}", "Absents du dépôt : " + ", ".join(f"« {t} »" for t in absent) if absent else "Aucun texte absent."]
        seen: set[str] = set()
        for t in PROBES.get(r, ()):
            if count[(r, t)]:
                rows = [h for h in hits[(r, t)] if h not in seen]
                seen.update(rows)
                text.append(f"« {t} » : {count[(r, t)]} ligne(s)" + ("" if rows else ", déjà montrées"))
                text += rows
        block = "\n".join(text)
        out.append(block if len(block) <= each else block[:each].rpartition("\n")[0] + "\n(coupé : chercher la suite avec `look`)")
    return redact_text("\n\n".join(out)).text + "\n"


__all__ = ["IN_TESTS", "PROBES", "probe"]
