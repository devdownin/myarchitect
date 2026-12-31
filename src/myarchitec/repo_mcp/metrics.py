"""Métriques disponibles d'une application : celles du code, les ensembles des librairies, leur exposition et leurs absences.

Trois lectures sont rapprochées, par application exécutable :

- le **code** (``metrics_code``) : chaque métrique propre au projet ;
- les **dépendances** : un paquet comme Spring Boot Actuator apporte des ensembles de métriques, selon ce qui l'accompagne ;
- la **configuration** : une métrique qu'aucun point de collecte ne publie n'est pas disponible.

Rien n'est compilé ni exécuté. Une absence est dite « non lue » : un agent ou une configuration externe peut la combler.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
import tomllib
from typing import Any
import xml.etree.ElementTree as ET

import yaml

from myarchitec.common.dockerfiles import is_dockerfile
from myarchitec.common.exclusions import iter_audit_files

from .db_access import is_test_path
from .csharp_env import development_spans
from .kafka_topics import blank_java_comments
from .metrics_code import _PY_COMMENT, CODE_EXTENSIONS, TIMER, CodeMetrics
from .spec_surfaces import scan_roots

SCHEMA_VERSION = "1.0"
_MAX_BYTES = 2 * 1024 * 1024
_MANIFESTS = ("pom.xml", "build.gradle", "build.gradle.kts", "package.json", "pyproject.toml", "requirements.txt", "go.mod")
_CONFIG_EXT = (".yml", ".yaml", ".properties")
_ENTRY = {
    ".java": re.compile(r"@SpringBootApplication\b|@QuarkusMain\b|SpringApplication\s*\.\s*run\s*\("),
    ".kt": re.compile(r"@SpringBootApplication\b|@QuarkusMain\b|\brunApplication\s*<"),
    ".py": re.compile(r"\b(?:FastAPI|Flask|Celery|Starlette)\s*\(|\bget_[aw]sgi_application\s*\("),
    ".go": re.compile(r"^func\s+main\s*\(\s*\)", re.M),
}
_MAIN = re.compile(r"\bstatic\s+void\s+main\s*\(|^\s*fun\s+main\s*\(", re.M)
_NODE_SERVERS = re.compile(r"^(?:express|fastify|koa|@nestjs/core|@hapi/hapi|next|kafkajs)$")
# Ce qui rend les métriques lisibles de l'extérieur, hors Spring Boot.
_EXPOSERS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("endpoint Prometheus", re.compile(r"\bMapMetrics\s*\(|\bUseMetricServer\s*\(|\bnew\s+(?:Kestrel)?MetricServer\s*\(|PrometheusScrapingEndpoint\s*\(")),
    ("envoi OTLP", re.compile(r"\b(?:Add|Use)OtlpExporter\s*\(|OtlpHttpMetricExporter|OtlpGrpcMetricExporter|\bOTLPMetricExporter\s*\(")),
    ("endpoint Prometheus", re.compile(r"\bstart_http_server\s*\(|\bmake_[aw]sgi_app\s*\(|\bgenerate_latest\s*\(|Instrumentator\s*\([^)]*\)[\s\S]{0,200}?\.expose\s*\(|PrometheusMetrics\s*\(")),
    ("endpoint Prometheus", re.compile(r"\bpromhttp\s*\.\s*Handler(?:For)?\s*\(")),
    ("endpoint Prometheus", re.compile(r"\b(?:register|registry|client\.register)\s*\.\s*metrics\s*\(\s*\)|\bpromBundle\s*\(|PrometheusModule\s*\.\s*register")),
    ("endpoint Prometheus", re.compile(r"io\.prometheus[\w.]*\.(?:HTTPServer|MetricsServlet|PrometheusMetricsServlet)|\bPrometheusHttpServer\b")),
)
_AGENTS: tuple[tuple[str, str, str, re.Pattern[str]], ...] = (
    ("Agent OpenTelemetry Java", "http.server.request.duration, jvm.*, db.client.connections.*", "HTTP, JVM et pools, sans modifier le code",
     re.compile(r"-javaagent:\S*opentelemetry-javaagent")),
    ("JMX Exporter Prometheus", "jvm_*, java_*, MBeans choisis dans sa configuration", "MBeans de la JVM et du serveur",
     re.compile(r"-javaagent:\S*jmx_prometheus_javaagent")),
)


def _lit(*alts: str) -> re.Pattern[str]:
    return re.compile(r"^(?:" + "|".join(alts) + r")$", re.I)


@dataclass
class _App:
    """Ce qui décide des ensembles présents dans une application, dépendances internes comprises."""

    deps: dict[str, tuple[str, int]]
    config: dict[str, list[tuple[str, str, int]]]
    code: Callable[[str], bool]

    def dep(self, pattern: str) -> tuple[str, int] | None:
        rx = _lit(pattern)
        return next((e for name, e in self.deps.items() if rx.match(name)), None)

    def values(self, key: str) -> list[str]:
        return [v for v, _p, _l in self.config.get(key, [])]


# (ensemble, familles, ce qui est mesuré, condition, note)
_Family = tuple[str, str, str, Callable[[_App], Any], str]
_always: Callable[[_App], Any] = lambda a: True  # noqa: E731


def _has(pattern: str) -> Callable[[_App], Any]:
    return lambda a: a.dep(pattern)


ACTUATOR: tuple[_Family, ...] = (
    ("JVM", "jvm.memory.*, jvm.buffer.*, jvm.gc.*, jvm.threads.*, jvm.classes.*, jvm.info", "Mémoire, ramasse-miettes, threads, classes", _always, ""),
    ("Système et processus", "system.*, process.*, disk.*", "CPU, charge, descripteurs de fichiers, durée de fonctionnement, disque", _always, ""),
    ("Démarrage", "application.started.time, application.ready.time", "Durée de démarrage de l'application", _always, ""),
    ("Journaux", "logback.events", "Nombre d'événements par niveau de journal",
     lambda a: not a.dep(r"spring-boot-starter-log4j2"), ""),
    ("Journaux", "log4j2.events", "Nombre d'événements par niveau de journal", _has(r"spring-boot-starter-log4j2"), ""),
    ("HTTP entrant", "http.server.requests", "Nombre et durée des requêtes, par route, méthode et statut",
     _has(r"spring-boot-starter-(?:web|webmvc|webflux|jersey|data-rest|graphql)|spring-cloud(?:-starter)?-gateway.*"), ""),
    ("HTTP sortant", "http.client.requests", "Nombre et durée des appels sortants",
     lambda a: a.code(r"\b(?:RestTemplateBuilder|RestClient\s*\.\s*Builder|WebClient\s*\.\s*Builder)\b"), "clients créés avec le builder de Spring Boot"),
    ("Tomcat", "tomcat.*", "Threads, sessions et requêtes du serveur", lambda a: "true" in a.values("server.tomcat.mbeanregistry.enabled"), ""),
    ("Exécuteurs et ordonnanceurs", "executor.*", "File d'attente et threads des pools", lambda a: a.code(r"@Enable(?:Async|Scheduling)\b|ThreadPoolTask(?:Executor|Scheduler)\b"), ""),
    ("Tâches planifiées", "tasks.scheduled.execution", "Durée et erreurs des méthodes @Scheduled", lambda a: a.code(r"@Scheduled\b"), "Spring Boot 3.2 et plus"),
    ("Pool de connexions", "jdbc.connections.*, hikaricp.connections.*", "Connexions actives, libres, en attente",
     _has(r"spring-boot-starter-(?:data-jpa|data-jdbc|jdbc|batch)|HikariCP|mybatis-spring-boot-starter|spring-boot-starter-jooq"), ""),
    ("Hibernate", "hibernate.*", "Sessions, requêtes et caches de l'ORM", _has(r"hibernate-micrometer"), "exige hibernate.generate_statistics=true"),
    ("Dépôts Spring Data", "spring.data.repository.invocations", "Nombre et durée des appels aux dépôts", _has(r"spring-boot-starter-data-(?!redis|rest).+"), ""),
    ("Caches", "cache.*", "Succès, échecs et évictions", lambda a: a.dep(r"spring-boot-starter-cache") or a.code(r"@EnableCaching\b"), "caches déclarés au démarrage"),
    ("Kafka", "kafka.consumer.*, kafka.producer.*, spring.kafka.listener, spring.kafka.template", "Retard, débit et erreurs des clients, durée des traitements",
     _has(r"spring-kafka|spring-boot-starter-kafka|spring-cloud-(?:stream-binder|starter-stream)-kafka"), "clients créés par Spring Boot"),
    ("RabbitMQ", "rabbitmq.*, spring.rabbitmq.listener", "Connexions, messages publiés et consommés", _has(r"spring-boot-starter-amqp|spring-rabbit"), ""),
    ("JMS", "jms.message.publish, jms.message.process", "Messages publiés et traités", _has(r"spring-boot-starter-(?:activemq|artemis)|spring-jms"), ""),
    ("MongoDB", "mongodb.driver.commands, mongodb.driver.pool.*", "Commandes et pool de connexions", _has(r"spring-boot-starter-data-mongodb.*"), ""),
    ("Redis", "lettuce.*", "Latence des commandes", _has(r"spring-boot-starter-data-redis.*"), "client Lettuce"),
    ("Spring Batch", "spring.batch.*", "Durée des jobs, étapes et lots", _has(r"spring-boot-starter-batch.*"), ""),
    ("Spring Integration", "spring.integration.*", "Canaux et traitements", _has(r"spring-boot-starter-integration|spring-integration-.+"), ""),
    ("Spring Security", "spring.security.*", "Authentifications, autorisations, filtres", _has(r"spring-boot-starter-security.*|spring-boot-starter-oauth2-.+"), "Spring Boot 3 et plus"),
    ("Spring GraphQL", "graphql.request, graphql.datafetcher", "Requêtes et lecteurs de données", _has(r"spring-boot-starter-graphql"), ""),
    ("Spring Cloud Gateway", "spring.cloud.gateway.*", "Durée des requêtes, par route de la passerelle", _has(r"spring-cloud(?:-starter)?-gateway.*"), ""),
)

# (librairie, motif de dépendance, familles). Hors Actuator, chaque paquet apporte ses propres noms.
PACKAGES: tuple[tuple[str, str, tuple[_Family, ...]], ...] = (
    ("Resilience4j", r"resilience4j-(?:micrometer|spring-boot\d?)|spring-cloud-starter-circuitbreaker-(?:reactor-)?resilience4j", (
        ("Resilience4j", "resilience4j.circuitbreaker.*, resilience4j.retry.*, resilience4j.bulkhead.*, resilience4j.ratelimiter.*, resilience4j.timelimiter.*",
         "État des disjoncteurs, reprises, limites", _always, "pour les composants configurés"),)),
    ("OpenFeign", r"feign-micrometer", (("Clients Feign", "feign.Client.*", "Durée et erreurs des appels Feign", _always, ""),)),
    ("Quarkus Micrometer", r"quarkus-micrometer.*", (
        ("JVM et système", "jvm.*, process.*, system.*", "Mémoire, ramasse-miettes, threads, CPU", _always, ""),
        ("HTTP entrant", "http.server.*", "Nombre et durée des requêtes", _always, ""),
        ("Kafka", "kafka.*", "Clients Kafka", _has(r"quarkus-(?:messaging|smallrye-reactive-messaging)-kafka|quarkus-kafka-.+"), ""))),
    ("SmallRye Metrics", r"quarkus-smallrye-metrics|smallrye-metrics", (
        ("MicroProfile", "base_*, vendor_*", "JVM, système et serveur", _always, ""),)),
    ("Micronaut Micrometer", r"micronaut-micrometer-.+", (
        ("JVM et système", "jvm.*, process.*, system.*, executor.*, logback.events", "Mémoire, threads, CPU, journaux", _always, ""),
        ("HTTP", "http.server.requests, http.client.requests", "Requêtes entrantes et sortantes", _always, ""))),
    ("Client Prometheus Java", r"simpleclient_hotspot|prometheus-metrics-instrumentation-jvm", (
        ("JVM", "jvm_*, process_*", "Mémoire, ramasse-miettes, threads, CPU", lambda a: a.code(r"DefaultExports\s*\.\s*(?:initialize|register)|JvmMetrics\s*\.\s*builder"), ""),)),
    ("Dropwizard Metrics", r"metrics-jvm", (("JVM", "noms choisis à l'enregistrement", "Mémoire, ramasse-miettes, threads", _always, ""),)),
    ("prometheus-net", r"prometheus-net", (
        ("Processus et .NET", "process_*, dotnet_*", "CPU, mémoire, ramasse-miettes", _always, ""),)),
    ("prometheus-net.AspNetCore", r"prometheus-net\.AspNetCore", (
        ("HTTP entrant", "http_requests_received_total, http_requests_in_progress, http_request_duration_seconds", "Nombre, durée et statut des requêtes",
         lambda a: a.code(r"\bUseHttpMetrics\s*\("), ""),)),
    ("prometheus-net.DotNetRuntime", r"prometheus-net\.DotNetRuntime", (("Moteur .NET", "dotnet_*", "Ramasse-miettes, pool de threads, contention", _always, ""),)),
    ("OpenTelemetry .NET, ASP.NET Core", r"OpenTelemetry\.Instrumentation\.AspNetCore", (
        ("HTTP entrant", "http.server.request.duration, http.server.active_requests, kestrel.*", "Requêtes entrantes et connexions",
         lambda a: a.code(r"\bWithMetrics\s*\("), ""),)),
    ("OpenTelemetry .NET, HttpClient", r"OpenTelemetry\.Instrumentation\.Http", (
        ("HTTP sortant", "http.client.request.duration, http.client.open_connections", "Appels sortants", lambda a: a.code(r"\bWithMetrics\s*\("), ""),)),
    ("OpenTelemetry .NET, moteur", r"OpenTelemetry\.Instrumentation\.(?:Runtime|Process)", (
        ("Moteur .NET", "dotnet.*, process.runtime.dotnet.*", "Ramasse-miettes, threads, exceptions", lambda a: a.code(r"Add(?:Runtime|Process)Instrumentation\s*\("), ""),)),
    ("prometheus_client", r"prometheus[-_]client", (("Processus et Python", "process_*, python_gc_*, python_info", "CPU, mémoire, ramasse-miettes", _always, "Linux"),)),
    ("prometheus-fastapi-instrumentator", r"prometheus-fastapi-instrumentator", (
        ("HTTP entrant", "http_requests_total, http_request_duration_seconds, http_request_size_bytes, http_response_size_bytes", "Requêtes entrantes", _always, ""),)),
    ("starlette-exporter", r"starlette[-_]exporter", (("HTTP entrant", "starlette_*", "Requêtes entrantes", _always, ""),)),
    ("django-prometheus", r"django-prometheus", (("Django", "django_http_*, django_db_*, django_cache_*", "Requêtes, base et cache", _always, ""),)),
    ("prometheus-flask-exporter", r"prometheus-flask-exporter", (("HTTP entrant", "flask_*", "Requêtes entrantes", _always, ""),)),
    ("prom-client", r"prom-client", (
        ("Processus et Node.js", "process_*, nodejs_*", "CPU, mémoire, boucle d'événements", lambda a: a.code(r"\bcollectDefaultMetrics\s*\(|PrometheusModule\s*\.\s*register"), ""),)),
    ("express-prom-bundle", r"express-prom-bundle", (("HTTP entrant", "http_request_duration_seconds", "Requêtes entrantes", _always, ""),)),
    ("client_golang", r"github\.com/prometheus/client_golang", (("Processus et Go", "go_*, process_*", "Goroutines, mémoire, CPU", _always, "registre par défaut"),)),
)


# --- Santé, journaux, traces ----------------------------------------------------------------------
# (motif de dépendance, motif de code) : ce qui prouve qu'une application porte déjà ce signal.
_HEALTH = (r"spring-boot-starter-actuator|spring-boot-actuator|quarkus-smallrye-health|micronaut-management|@nestjs/terminus|@godaddy/terminus|django-health-check",
           r"\.MapHealthChecks\s*\(|\bimplements\s+HealthIndicator\b|[\"'`](?:/(?:api|health))?/(?:health|healthz|livez|readyz|ready|live)[\"'`]")
_JSON_LOGS = (r"logstash-logback-encoder|log4j-layout-template-json|logback-ecs-encoder|quarkus-logging-json|Serilog\.Formatting\.Compact|python-json-logger|structlog|pino|nestjs-pino|go\.uber\.org/zap",
              r"\bAddJsonConsole\s*\(|\bslog\s*\.\s*NewJSONHandler\s*\(")
_TRACES = (r"micrometer-tracing-bridge-.+|spring-boot-starter-opentelemetry|spring-boot-starter-zipkin|spring-cloud-starter-(?:sleuth|zipkin)|opentelemetry-spring-boot-starter"
           r"|quarkus-opentelemetry|micronaut-tracing-.+|@opentelemetry/(?:sdk-node|sdk-trace-.+|auto-instrumentations-node)|opentelemetry-instrumentation.*|go\.opentelemetry\.io/otel/sdk"
           r"|dd-trace|elastic-apm-node",
           r"\bWithTracing\s*\(")
_PLATFORM: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("probes", re.compile(r"^\s*(?:-\s*)?(?:liveness|readiness|startup)Probe\s*:", re.M)),
    ("workloads", re.compile(r"^kind\s*:\s*[\"']?(?:Deployment|StatefulSet|DaemonSet)\b", re.M)),
    ("alerts", re.compile(r"^\s*-\s*alert\s*:\s*\S+(?=[\s\S]{0,400}?\bexpr\s*:)", re.M)),
)
_LOG_CONFIG = re.compile(r"LogstashEncoder|JsonLayout|JsonTemplateLayout|StructuredLogEncoder|EcsLayout|EcsEncoder")
_STACKS = (("spring", r"spring-(?:boot|cloud).*"), ("quarkus", r"quarkus-.+"), ("micronaut", r"micronaut-.+"))


def _stack(m: _Module, app: _App) -> str:
    """La pile de l'application : elle décide de l'exemple donné dans une recommandation."""
    if found := next((name for name, pattern in _STACKS if app.dep(pattern)), None):
        return found
    name = PurePosixPath(m.manifest).name
    if name.endswith((".csproj", ".fsproj")):
        return "dotnet"
    return {"package.json": "node", "pyproject.toml": "python", "requirements.txt": "python", "go.mod": "go",
            "pom.xml": "java", "build.gradle": "java", "build.gradle.kts": "java"}.get(name, "")


_DEV_HEALTH = r"\.MapHealthChecks\s*\("


def _observability(app: _App, search: Callable[[str], tuple[str, int] | None], log_config: tuple[str, int] | None) -> dict[str, str | None]:
    """Preuve de chaque signal lu dans l'application ; ``None`` : rien n'a été lu."""

    def signal(rules: tuple[str, str]) -> tuple[str, int] | None:
        return app.dep(rules[0]) or search(rules[1])

    def setting(pattern: str, value: str = r".+") -> tuple[str, int] | None:
        return next(((p, ln) for k, vals in app.config.items() if re.fullmatch(pattern, k) for v, p, ln in vals if re.fullmatch(value, _default(v)[0])), None)

    found = {
        "health": signal(_HEALTH),
        # Une route de santé servie en développement seulement : lue, mais absente en production.
        "health_development": None if signal(_HEALTH) else search(_DEV_HEALTH),
        "logs": signal(_JSON_LOGS) or setting(r"logging\.structured\.format\..+") or log_config,
        "traces": signal(_TRACES),
        "histograms": setting(r"management\.metrics\.distribution\.(?:percentiles-histogram|percentiles|slo)\..+", r"(?!false$).+"),
        "open_endpoints": setting(re.escape(_EXPOSURE), r"(?:.*[,\s])?\*(?:[,\s].*)?"),
    }
    return {name: _evidence(at) if at else None for name, at in found.items()}


# --- Modules et dépendances -----------------------------------------------------------------------
@dataclass
class _Module:
    path: str
    name: str
    manifest: str
    deps: dict[str, tuple[str, int]] = field(default_factory=dict)
    links: set[str] = field(default_factory=set)
    entry: tuple[str, int] | None = None
    parent: str | None = None
    group: str = ""
    groups: dict[str, str] = field(default_factory=dict)
    weak_entry: bool = False
    config: dict[str, list[tuple[str, str, int]]] = field(default_factory=dict)


def _line(text: str, pos: int) -> int:
    return text.count("\n", 0, max(0, pos)) + 1


def _commented(text: str, pos: int) -> bool:
    return text[text.rfind("\n", 0, pos) + 1: pos].lstrip().startswith("#")


def _tag(e: ET.Element) -> str:
    return e.tag.rsplit("}", 1)[-1] if isinstance(e.tag, str) else ""


def _child(e: ET.Element, name: str) -> str:
    return next(((c.text or "").strip() for c in e if _tag(c) == name), "")


def _read_pom(m: _Module, text: str) -> None:
    try:
        root = ET.fromstring(text) if "<!ENTITY" not in text else None
    except ET.ParseError:
        root = None
    if root is None:
        return
    m.name = _child(root, "artifactId") or m.name
    m.group = _child(root, "groupId") or next((_child(b, "groupId") for b in root if _tag(b) == "parent"), "")
    if _child(root, "packaging") == "war":
        m.entry = (m.manifest, _line(text, text.find("<packaging>")))
    for block in root:
        if _tag(block) == "parent":
            m.parent = _child(block, "artifactId")
            m.groups[m.parent] = _child(block, "groupId")
        blocks = [block] if _tag(block) == "dependencies" else [
            d for p in block for d in p if _tag(d) == "dependencies"] if _tag(block) == "profiles" else []
        for dep in (d for b in blocks for d in b if _tag(d) == "dependency"):
            art = _child(dep, "artifactId")
            if art and _child(dep, "scope") != "test":
                found = re.search(rf"<artifactId>\s*{re.escape(art)}\s*</artifactId>", text)
                m.deps.setdefault(art, (m.manifest, _line(text, found.start() if found else 0)))
                m.groups[art] = re.sub(r"\$\{(?:project|pom)\.groupId\}", m.group, _child(dep, "groupId"))


def _read_gradle(m: _Module, text: str, root_path: str, catalog: dict[str, list[str]]) -> None:
    code = re.sub(r"/\*.*?\*/|(?<!:)//[^\n]*", lambda x: re.sub(r"[^\n]", " ", x[0]), text, flags=re.S)
    for x in re.finditer(r"^[ \t]*(?!test|androidTest)(\w*(?:[iI]mplementation|[aA]pi|[cC]ompile|[rR]untime(?:Only)?|compileOnly))\b[ \t(]+(.+)$", code, re.M):
        if re.match(r"test|integrationTest", x[1], re.I):
            continue
        at = (m.manifest, _line(code, x.start(1)))
        for p in re.finditer(r"project\(\s*(?:path\s*[:=]\s*)?[\"']:?([^\"']+)[\"']", x[2]):
            m.links.add(posixpath.normpath(posixpath.join(root_path, p[1].replace(":", "/"))))
        for d in re.finditer(r"[\"'][\w.-]+:([\w.-]+)(?::[^\"']*)?[\"']|name\s*[:=]\s*[\"']([\w.-]+)[\"']", x[2]):
            m.deps.setdefault(d[1] or d[2], at)
        for d in re.finditer(r"\blibs\.([\w.]+)", x[2]):
            for art in catalog.get(d[1].removesuffix(".get").replace("-", ".").replace("_", ".").lower(), []):
                m.deps.setdefault(art, at)
    if x2 := re.search(r"id\s*\(?\s*[\"']io\.quarkus[\"']", code):
        m.entry = (m.manifest, _line(code, x2.start()))


def _catalog(text: str) -> dict[str, list[str]]:
    """Catalogue de versions Gradle : alias (points) vers artefacts."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return {}
    out: dict[str, list[str]] = {}
    libs = data.get("libraries") or {}
    for alias, spec in libs.items():
        ref = spec if isinstance(spec, str) else spec.get("module") or f"x:{spec.get('name', '')}" if isinstance(spec, dict) else ""
        if ":" in ref:
            out[re.sub(r"[-_]", ".", alias).lower()] = [ref.split(":")[1]]
    for alias, names in (data.get("bundles") or {}).items():
        out["bundles." + re.sub(r"[-_]", ".", alias).lower()] = [a for n in names for a in out.get(re.sub(r"[-_]", ".", n).lower(), [])]
    return out


def _read_manifest(m: _Module, text: str, root_path: str, catalog: dict[str, list[str]]) -> None:
    name = PurePosixPath(m.manifest).name
    if name == "pom.xml":
        _read_pom(m, text)
    elif name.startswith("build.gradle"):
        _read_gradle(m, text, root_path, catalog)
    elif name.endswith((".csproj", ".fsproj")):
        m.name = PurePosixPath(m.manifest).stem
        for x in re.finditer(r"<PackageReference\s[^>]*?Include=\"([^\"]+)\"", text):
            m.deps.setdefault(x[1], (m.manifest, _line(text, x.start())))
        for x in re.finditer(r"<ProjectReference\s[^>]*?Include=\"([^\"]+)\"", text):
            m.links.add(posixpath.dirname(posixpath.normpath(posixpath.join(m.path, x[1].replace("\\", "/")))))
        exe = re.search(r"Microsoft\.NET\.Sdk\.(?:Web|Worker)\b|<OutputType>\s*(?:Win)?Exe\s*<", text)
        if exe and not re.search(r"Aspire(?:\.Hosting)?\.AppHost|<UseMaui>\s*true|<UseW(?:PF|indowsForms)>\s*true|<IsTestProject>\s*true|Microsoft\.NET\.Test\.Sdk|Microsoft\.NET\.Sdk\.BlazorWebAssembly", text):
            m.entry = (m.manifest, _line(text, exe.start()))
    elif name == "package.json":
        try:
            data = json.loads(text)
        except ValueError:
            return
        if not isinstance(data, dict):
            return
        m.name = str(data.get("name") or m.name)
        for dep in data.get("dependencies") or {}:
            at = (m.manifest, _line(text, text.find(f'"{dep}"', text.find('"dependencies"'))))
            m.deps.setdefault(dep, at)
            if _NODE_SERVERS.match(dep) and m.entry is None:
                m.entry = at
    elif name in ("requirements.txt", "pyproject.toml"):
        pat = r"^\s*([A-Za-z][\w.-]*)" if name == "requirements.txt" else r"[\"']([A-Za-z][\w.-]*)(?:\[[^\]]*\])?\s*(?:[<>=~!;][^\"']*)?[\"']|^([A-Za-z][\w.-]*)\s*="
        for x in re.finditer(pat, text, re.M):
            m.deps.setdefault(next(g for g in x.groups() if g), (m.manifest, _line(text, x.start())))
    elif name == "go.mod":
        for x in re.finditer(r"^\s*(?:require\s+)?([\w.-]+\.[\w.-]+/[\w./-]+?)(?:/v\d+)?\s+v\S+(?!.*//\s*indirect)", text, re.M):
            m.deps.setdefault(x[1], (m.manifest, _line(text, x.start(1))))


def _read_config(text: str, rel: str) -> list[tuple[str, str, int]]:
    """Clés aplaties d'un fichier de configuration, avec leur ligne."""
    if rel.endswith(".properties"):
        return [(m[1], m[2].strip(), i) for i, ln in enumerate(text.splitlines(), 1)
                if (m := re.match(r"^\s*([^#!=:\s]+)\s*[=:]\s*(.*)$", ln))]
    out: list[tuple[str, str, int]] = []

    def walk(node: yaml.Node, prefix: str) -> None:
        if isinstance(node, yaml.MappingNode):
            for k, v in node.value:
                walk(v, f"{prefix}.{k.value}" if prefix else str(k.value))
        elif isinstance(node, yaml.SequenceNode):
            if all(isinstance(v, yaml.ScalarNode) for v in node.value):
                out.append((prefix, ",".join(v.value for v in node.value), node.start_mark.line + 1))
        elif isinstance(node, yaml.ScalarNode):
            out.append((prefix, node.value, node.start_mark.line + 1))

    try:
        for doc in yaml.compose_all(text, Loader=yaml.SafeLoader):
            if doc is not None:
                walk(doc, "")
    except (yaml.YAMLError, RecursionError):
        return []
    return out


# --- Exposition ------------------------------------------------------------------------------------
_CONFIG_KEYS = re.compile(r"^(?:management\.|logging\.structured\.|server\.tomcat\.mbeanregistry|spring\.config\.import|spring\.cloud\.config\.(?:uri|server)|quarkus\.micrometer|endpoints\.prometheus)")
_EXPOSURE = "management.endpoints.web.exposure.include"
_ENV_EXPOSURE = re.compile(r"MANAGEMENT_ENDPOINTS_WEB_EXPOSURE_INCLUDE[\"']?(?:\s*[:=]\s*|\s*\n\s*value\s*:\s*)[\"']?([\w*,\s-]+?)[\"']?\s*$", re.M)


def _default(value: str) -> tuple[str, str | None]:
    """Valeur par défaut d'un ``${VAR:défaut}`` et sa variable."""
    m = re.fullmatch(r"\s*\$\{([^:}]+)(?::([^}]*))?\}\s*", value)
    return (m[2] or "", m[1]) if m else (value, None)


def _spring_exposure(app: _App, env: list[tuple[str, str, int]]) -> dict[str, Any]:
    """Ce que Spring Boot publie : registre d'export, endpoint ouvert, chemin et port."""
    registries = {n.removeprefix("micrometer-registry-"): e for n, e in app.deps.items() if n.startswith("micrometer-registry-")}
    if (e := app.dep(r"spring-boot-starter-opentelemetry")) and "otlp" not in registries:
        registries["otlp"] = e
    prom = next((registries[r] for r in ("prometheus", "prometheus-simpleclient") if r in registries), None)
    pushed = sorted(r for r in registries if not r.startswith("prometheus"))
    out: dict[str, Any] = {"status": "non", "ways": [], "evidence": [], "detail": ""}
    if pushed:
        out["status"] = "oui"
        out["ways"] = [f"envoi vers {r}" for r in pushed]
        out["evidence"] = [registries[r] for r in pushed]
    base = next(iter(app.values("management.endpoints.web.base-path")), "/actuator").rstrip("/")
    if not prom:
        if not pushed:
            out["detail"] = "Aucun registre d'export (`micrometer-registry-…`) dans les dépendances."
            shown = next(((p, ln) for v, p, ln in app.config.get(_EXPOSURE, []) if re.search(r"(?:^|[,\s])(?:metrics|\*)(?:$|[,\s])", _default(v)[0])), None)
            if shown:
                out["evidence"].append(shown)
                out["detail"] += f" Elles se consultent une à une sur `{base}/metrics`, sans être collectées."
        return out
    settings = [*app.config.get(_EXPOSURE, []), *env]
    opened = [(v, p, ln) for v, p, ln in settings if re.search(r"(?:^|[,\s])(?:prometheus|\*)(?:$|[,\s])", _default(v)[0])]
    closed = [(k, p, ln) for k, vals in app.config.items() for v, p, ln in vals
              if re.fullmatch(r"management\.(?:endpoint\.prometheus\.(?:enabled|access)|prometheus\.metrics\.export\.enabled|metrics\.export\.prometheus\.enabled)", k)
              and v.lower() in ("false", "none")]
    hidden = [(v, p, ln) for v, p, ln in app.config.get("management.endpoints.web.exposure.exclude", []) if re.search(r"prometheus|\*", v)]
    remote = next(((p, ln) for v, p, ln in app.config.get("spring.config.import", []) if "configserver:" in v), None)
    if opened and not closed and not hidden:
        port = next(iter(app.values("management.server.port")), "")
        path = next(iter(app.values("management.endpoints.web.path-mapping.prometheus")), "prometheus")
        out["ways"].insert(0, f"`{base}/{path}`" + (f", port {_default(port)[0] or port}" if port else ""))
        out["evidence"].insert(0, opened[0][1:])
        out["status"] = "oui"
    elif closed or hidden:
        out["evidence"].append((closed or hidden)[0][1:])
        out["detail"] = "L'endpoint `prometheus` est fermé par la configuration."
    elif var := next(((v, p, ln) for v, p, ln in settings if _default(v)[1]), None):
        out["evidence"].append(var[1:])
        out["detail"] = f"L'endpoint `prometheus` est fermé par défaut ; la variable `{_default(var[0])[1]}` peut l'ouvrir."
    elif remote:
        out["evidence"].append(remote)
        out["detail"] = "La configuration vient d'un serveur de configuration, hors du dépôt : l'ouverture de l'endpoint `prometheus` n'a pas pu être lue."
        out["status"] = out["status"] if pushed else "à vérifier"
    else:
        out["evidence"].append(settings[0][1:] if settings else prom)
        out["detail"] = f"L'endpoint `prometheus` n'est pas ouvert (`{_EXPOSURE}`)."
    return out


# --- Lecture ---------------------------------------------------------------------------------------
def prometheus_name(name: str, kind: str, unit: str | None, api: str) -> str | None:
    """Le nom vu dans Prometheus, selon la convention du client ; ``None`` si elle dépend de l'export."""
    clean = lambda s: re.sub(r"[^A-Za-z0-9_{}]", "_", s)  # noqa: E731
    if api.startswith("Micrometer"):
        parts = re.split(r"(\{[^{}]*\})", name)
        base = "".join(p if p.startswith("{") else clean(p) for p in parts)
        if kind.startswith(("minuteur", "observation")):
            return base if base.endswith("_seconds") else base + "_seconds"
        if unit and "{" not in unit and not base.endswith(clean(unit)):
            base += "_" + clean(unit)
        return base + "_total" if kind == "compteur" and not base.endswith("_total") else base
    if api in ("Client Prometheus Java", "prometheus_client"):
        return name + "_total" if kind == "compteur" and not name.endswith("_total") else name
    if api in ("prometheus-net", "prom-client", "client_golang"):
        return name
    return None


def _scan(source_path: str | Path, ref: str | None, extra_excludes: Sequence[str]) -> dict[str, Any]:
    modules: dict[str, _Module] = {}
    texts: list[tuple[str, str, str]] = []
    config_files: list[tuple[str, str]] = []
    agents: list[tuple[int, str, int]] = []
    env: list[tuple[str, str, int]] = []
    platform: dict[str, list[tuple[str, int]]] = {"probes": [], "workloads": [], "alerts": [], "dashboards": [], "log_config": []}
    with scan_roots(source_path, ref=ref, extra_excludes=extra_excludes) as (_topology, roots):
        for root, prefix, label in roots:
            found: list[tuple[str, Path]] = [(f"{prefix}/{r}" if prefix else r, f) for f in iter_audit_files(root, extra_excludes=extra_excludes)
                                             for r in [f.relative_to(root).as_posix()]]
            found = [(rel, f) for rel, f in found if not is_test_path(rel) and f.stat().st_size <= _MAX_BYTES]

            def read(f: Path) -> str:
                return f.read_text(encoding="utf-8-sig", errors="replace")

            catalog = next((_catalog(read(f)) for rel, f in found if rel.endswith("libs.versions.toml")), {})
            manifests = [(rel, f) for rel, f in found if f.name in _MANIFESTS or f.suffix.lower() in (".csproj", ".fsproj")]
            for rel, f in manifests:
                where = posixpath.dirname(rel)
                m = modules.get(where) or _Module(where, posixpath.basename(where) or label, rel)
                m.manifest = rel
                _read_manifest(m, read(f), prefix, catalog)
                modules[where] = m
            modules.setdefault(prefix, _Module(prefix, label, ""))
            for rel, f in found:
                ext, name = f.suffix.lower(), f.name.lower()
                if ext in CODE_EXTENSIONS:
                    text = read(f)
                    where = _module_of(rel, modules)
                    texts.append((where, rel, text))
                    m = modules[where]
                    if ext in _ENTRY and (m.entry is None or m.weak_entry):
                        if x := _search(_ENTRY[ext], text, ext):
                            m.entry, m.weak_entry = (rel, _line(text, x.start())), False
                        elif m.entry is None and ext in (".java", ".kt") and (x := _search(_MAIN, text, ext)):
                            m.entry, m.weak_entry = (rel, _line(text, x.start())), True
                elif ext in _CONFIG_EXT or is_dockerfile(name) or ext in (".sh", ".env"):
                    text = read(f)
                    if ext in _CONFIG_EXT:
                        config_files.append((rel, text))
                        for kind, rx in _PLATFORM:
                            if x := rx.search(text):
                                platform[kind].append((rel, _line(text, x.start() + len(x[0]) - len(x[0].lstrip()))))
                    agents += [(i, rel, _line(text, x.start())) for i, a in enumerate(_AGENTS) if (x := a[3].search(text)) and not _commented(text, x.start())]
                    env += [(x[1], rel, _line(text, x.start())) for x in _ENV_EXPOSURE.finditer(text) if not _commented(text, x.start())]
                elif ext == ".xml" and name.startswith(("logback", "log4j2")):
                    text = read(f)
                    if x := _LOG_CONFIG.search(text):
                        platform["log_config"].append((rel, _line(text, x.start())))
                elif ext == ".json" and re.search(r"dashboard|grafana", rel, re.I) and '"panels"' in read(f):
                    platform["dashboards"].append((rel, 1))
    for rel, text in config_files:
        if "/resources/" in f"/{rel}" or PurePosixPath(rel).name.startswith(("application", "bootstrap")):
            target = modules[_module_of(rel, modules)].config
            for key, value, line in _read_config(text, rel):
                if _CONFIG_KEYS.match(key):
                    target.setdefault(key, []).append((value, rel, line))
    return {"modules": modules, "texts": texts, "agents": agents, "env": env, "platform": platform}


def _search(rx: re.Pattern[str], text: str, ext: str, operated: bool = False) -> re.Match[str] | None:
    """Première occurrence hors commentaire ; avec ``operated``, hors de ce qu'un code C# ne fait qu'en développement."""
    if not rx.search(text):
        return None
    code = _PY_COMMENT.sub(lambda m: m[1] or " " * len(m[0]), text) if ext == ".py" else blank_java_comments(text)
    aside = development_spans(text) if operated and ext == ".cs" else []
    return next((m for m in rx.finditer(code) if not any(a <= m.start() <= b for a, b in aside)), None)


def _module_of(rel: str, modules: dict[str, _Module]) -> str:
    where = posixpath.dirname(rel)
    while where and where not in modules:
        where = posixpath.dirname(where)
    return where if where in modules else min(modules, key=len)


def _used(m: _Module, modules: dict[str, _Module], by_name: dict[tuple[str, str], str]) -> list[_Module]:
    """Les modules du dépôt dont ``m`` dépend directement."""
    paths = [x for x in m.links if x in modules] + [by_name[(m.groups.get(d, ""), d)] for d in m.deps if (m.groups.get(d, ""), d) in by_name]
    return [modules[p] for p in paths if p != m.path]


def _closure(start: _Module, modules: dict[str, _Module], by_name: dict[tuple[str, str], str]) -> list[_Module]:
    """Le module et ceux du dépôt dont il se sert, parents de build compris."""
    seen: dict[str, _Module] = {}
    todo = [start]
    while todo:
        m = todo.pop()
        if m.path in seen:
            continue
        seen[m.path] = m
        todo += _used(m, modules, by_name)
        parent = by_name.get((m.groups.get(m.parent or "", ""), m.parent or ""))
        if parent is not None:
            todo.append(modules[parent])
    return list(seen.values())


def _evidence(e: tuple[str, int]) -> str:
    return f"{e[0]}:{e[1]}"


def extract_metrics(source_path: str | Path, ref: str | None = None, extra_excludes: Sequence[str] = ()) -> dict[str, Any]:
    """Métriques du code, ensembles des librairies, exposition et absences, par application."""
    src = _scan(source_path, ref, extra_excludes)
    modules: dict[str, _Module] = src["modules"]
    by_name = {(m.group, m.name): p for p, m in modules.items() if m.manifest.endswith("pom.xml")}
    # Un simple ``main`` dans un module dont d'autres se servent est un outil, pas une application.
    used = {x.path for m in modules.values() for x in _used(m, modules, by_name)}
    for m in modules.values():
        if m.weak_entry and m.path in used:
            m.entry = None
    custom = CodeMetrics(src["texts"]).extract()
    apps = [m for m in modules.values() if m.entry]
    whole = not apps
    if whole and src["texts"]:
        apps = [min(modules.values(), key=lambda m: len(m.path))]
    code_of: dict[str, list[tuple[str, str]]] = {}
    for where, rel, text in src["texts"]:
        code_of.setdefault(where, []).append((rel, text))
    hits: dict[tuple[str, str], tuple[str, int] | None] = {}

    def first_hit(where: str, pattern: str) -> tuple[str, int] | None:
        """Première preuve d'un motif dans un module ; plusieurs applications partagent les mêmes modules."""
        if (where, pattern) not in hits:
            rx = re.compile(pattern)
            hits[where, pattern] = next(((rel, _line(t, x.start())) for rel, t in code_of.get(where, [])
                                         if (x := _search(rx, t, PurePosixPath(rel).suffix.lower(), operated=pattern == _HEALTH[1]))), None)
        return hits[where, pattern]

    rows: list[dict[str, Any]] = []
    packages: dict[tuple[str, str, str], dict[str, Any]] = {}
    absences: list[dict[str, Any]] = []
    prom_modules: set[str] = set()
    names: dict[str, int] = {}
    for m in apps:
        names[m.name] = names.get(m.name, 0) + 1
    for m in sorted(apps, key=lambda m: (m.name, m.path)):
        members = list(modules.values()) if whole else _closure(m, modules, by_name)
        if not whole:
            members += [x for p, x in modules.items() if x not in members and x.manifest.endswith((".gradle", ".gradle.kts"))
                        and (p == "" or m.path.startswith(p + "/")) and m.manifest.endswith((".gradle", ".gradle.kts"))]
        paths = {x.path for x in members}
        deps: dict[str, tuple[str, int]] = {}
        config: dict[str, list[tuple[str, str, int]]] = {}
        for x in members:
            for d, e in x.deps.items():
                deps.setdefault(d, e)
        for x in [m] if not whole else members:
            for key, vals in x.config.items():
                config.setdefault(key, []).extend(vals)
        for x in members:  # la configuration d'un module partagé ne vaut que si l'application ne dit rien
            for key, vals in x.config.items():
                config.setdefault(key, vals)

        def search(pattern: str, paths: list[str] = sorted(paths)) -> tuple[str, int] | None:
            return next((h for p in paths if (h := first_hit(p, pattern))), None)

        app = _App(deps, config, lambda p, search=search: search(p) is not None)  # type: ignore[misc]
        name = m.name if names[m.name] == 1 else m.path
        mine = [c for c in custom if paths & set(c["modules"])]
        sets: list[dict[str, Any]] = []
        off = [k.removeprefix("management.metrics.enable.") for k, vals in config.items()
               if k.startswith("management.metrics.enable.") and any(v.lower() == "false" for v, _p, _l in vals)]

        def bring(library: str, families: tuple[_Family, ...], at: tuple[str, int], app: _App = app, sets: list[dict[str, Any]] = sets,
                  off: list[str] = off, name: str = name) -> None:
            for title, prefixes, measures, wanted, note in families:
                if not wanted(app):
                    continue
                disabled = [p for p in off if p == "all" or any(x.strip().startswith(p) for x in prefixes.split(","))]
                s = {"set": title, "library": library, "metrics": prefixes, "measures": measures, "note": note, "disabled": disabled}
                sets.append(s)
                row = packages.setdefault((library, title, prefixes), {**s, "apps": [], "evidence": _evidence(at)})
                row["apps"].append(name)
                row["disabled"] = sorted({*row["disabled"], *disabled})

        actuator = app.dep(r"spring-boot-starter-actuator|spring-boot-actuator(?:-autoconfigure)?|spring-boot-starter-(?:opentelemetry|micrometer-metrics)"
                           # Ces librairies amènent Actuator elles-mêmes.
                           r"|spring-cloud-(?:starter-)?netflix-eureka-server|spring-boot-admin-(?:starter-)?server")
        if actuator:
            bring("Spring Boot Actuator", ACTUATOR, actuator)
        for library, pattern, families in PACKAGES:
            if at := app.dep(pattern):
                if library in ("Resilience4j",) and not actuator and not app.dep(r"resilience4j-micrometer"):
                    continue
                bring(library, families, at)
        for i, rel, line in src["agents"]:
            if len(apps) == 1 or m.path and rel.startswith(m.path + "/"):
                a = _AGENTS[i]
                bring(a[0], ((a[0], a[1], a[2], _always, ""),), (rel, line))

        # Exposition
        micrometer = app.dep(r"micrometer-registry-.+") or actuator
        if actuator:
            exposure = _spring_exposure(app, [e for e in src["env"] if len(apps) == 1 or m.path and e[1].startswith(m.path + "/")])
        else:
            exposure = {"status": "non", "ways": [], "evidence": [], "detail": "Aucun point de collecte n'a été lu dans le code ni la configuration."}
        for way, rx in _EXPOSERS:
            if (at := search(rx.pattern)) and way not in exposure["ways"]:
                exposure["ways"].append(way)
                exposure["evidence"].append(at)
                exposure.update(status="oui", detail="")
        if not actuator and (at := app.dep(r"quarkus-micrometer-registry-prometheus|quarkus-smallrye-metrics")):
            exposure = {"status": "oui", "ways": ["`/q/metrics`"], "evidence": [at], "detail": ""}
        if not actuator and (at := app.dep(r"micronaut-micrometer-registry-prometheus")):
            exposure = {"status": "oui", "ways": ["`/prometheus`"], "evidence": [at], "detail": ""}
        for i, rel, line in src["agents"]:
            if any(s["library"] == _AGENTS[i][0] for s in sets):
                exposure["ways"].append(_AGENTS[i][0])
                exposure["evidence"].append((rel, line))
                exposure["status"] = "oui" if exposure["status"] == "oui" else "partiel"
        if any("prometheus" in d for d in deps) and micrometer:
            prom_modules |= paths

        observability = _observability(app, search, next((e for e in src["platform"]["log_config"] if _module_of(e[0], modules) in paths), None))
        if actuator:  # certaines librairies amènent Actuator, donc le contrôle de santé, sans le nommer
            observability["health"] = observability["health"] or _evidence(actuator)
            observability["health_development"] = None
        if not observability["traces"] and (agent := next((e for e in src["agents"] if e[0] == 0 and any(s["library"] == _AGENTS[0][0] for s in sets)), None)):
            observability["traces"] = _evidence(agent[1:])

        # Absences
        if not mine and not sets:
            exposure = {"status": "sans objet", "ways": [], "evidence": [], "detail": ""}
            absences.append({"kind": "no_metrics", "app": name, "evidence": _evidence(m.entry) if m.entry else m.manifest or None,
                             "detail": "Aucune métrique lue : ni dans le code, ni par une librairie déclarée."})
        else:
            if not mine:
                absences.append({"kind": "no_custom", "app": name, "evidence": None,
                                 "detail": "Aucune métrique spécifique : seules des mesures techniques de librairies sont disponibles."})
            if not sets:
                absences.append({"kind": "no_package", "app": name, "evidence": None,
                                 "detail": "Aucun ensemble technique (moteur d'exécution, HTTP, base) fourni par une librairie."})
            if exposure["status"] in ("non", "à vérifier", "partiel") and exposure["detail"]:
                at = exposure["evidence"][0] if exposure["evidence"] else None
                absences.append({"kind": "not_exported" if exposure["status"] == "non" else "export_unknown", "app": name,
                                 "evidence": _evidence(at) if at else None, "detail": exposure["detail"]})
        annotated = [c for c in mine if re.search(r"Micrometer \(@", c["api"])]
        native = app.dep(r"quarkus-.+|micronaut-.+") or "true" in app.values("management.observations.annotations.enabled")
        for ann in ("Timed", "Counted", "Observed"):
            used = [c for c in annotated if c["api"].endswith(f"(@{ann})")]
            if used and not native and not search(rf"\b{ann}Aspect\b"):
                absences.append({"kind": "inactive_annotation", "app": name, "evidence": _evidence((used[0]["evidence"][0]["path"], used[0]["evidence"][0]["line"])),
                                 "detail": f"`@{ann}` est posé sur {len(used)} métrique(s), mais aucun `{ann}Aspect` n'a été lu : sans lui, elles peuvent ne jamais être mesurées."})
        rows.append({"name": name, "path": m.path, "whole_repository": whole, "entry": _evidence(m.entry) if m.entry else None,
                     "modules": sorted(paths),
                     "custom": len(mine), "sets": len(sets), "libraries": sorted({s["library"] for s in sets}),
                     "set_names": sorted({s["set"] for s in sets}), "stack": _stack(m, app), "observability": observability,
                     "exposure": {**exposure, "evidence": [_evidence(e) for e in exposure["evidence"]]}})
        for c in mine:
            c.setdefault("apps", []).append(name)

    for c in custom:
        c.setdefault("apps", [])
        native_client = not c["api"].startswith("Micrometer")
        c["prometheus_name"] = prometheus_name(c["name"], c["type"], c["unit"], c["api"]) if native_client or prom_modules & set(c["modules"]) else None
        if c["api"].startswith("Micrometer") and c["type"] == TIMER:
            c["unit"] = c["unit"] or "secondes"
    orphans = [c for c in custom if not c["apps"]]
    if orphans and not whole:
        absences.append({"kind": "unattached", "app": None, "evidence": _evidence((orphans[0]["evidence"][0]["path"], orphans[0]["evidence"][0]["line"])),
                         "detail": f"{len(orphans)} métrique(s) du code n'appartiennent à aucune application exécutable reconnue."})
    return {
        "schema_version": SCHEMA_VERSION,
        "summary": {"custom": len(custom), "sets": len(packages), "applications": len(rows),
                    "without_metrics": sum(a["kind"] == "no_metrics" for a in absences),
                    "without_custom": sum(a["kind"] in ("no_metrics", "no_custom") for a in absences),
                    "not_exported": sum(a["kind"] == "not_exported" for a in absences)},
        "applications": rows, "custom": custom, "packages": list(packages.values()), "absences": absences,
        "platform": {kind: [_evidence(e) for e in found] for kind, found in src["platform"].items() if kind != "log_config"},
        "coverage": {"files_scanned": len(src["texts"]),
                     "note": "Lecture statique : une métrique ajoutée par un agent, une librairie interne compilée ou une configuration "
                             "hors du dépôt n'est pas vue."},
    }


__all__ = ["extract_metrics", "prometheus_name"]
