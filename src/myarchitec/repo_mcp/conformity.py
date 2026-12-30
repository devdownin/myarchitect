"""Preuves de conformité lues dans le dépôt, exigence par exigence.

Une exigence n'est « conforme » que si **chacun** de ses critères est prouvé par un emplacement du dépôt. Un critère qui
n'a pas pu être lu (gabarit, réglage servi d'ailleurs, langage non couvert) vaut « non prouvé », jamais « conforme » :
l'exigence reste non vérifiable, et le rapport dit ce qui est prouvé et ce qui manque. Rien ici ne crée d'écart.

Les exigences qui demandent un jugement ou une mesure (absence de secret, contrôle d'accès, idempotence, délais de tous les
appels…) ne sont jamais conclues : ``CLUES`` relève seulement les éléments favorables, pour guider la revue.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import nullcontext
from itertools import islice
from pathlib import Path
import re
from typing import Any

from myarchitec.common.models import SourceKind
from myarchitec.common.workspace import IsolatedWorkspace, resolve_source

from .conformity_code import CODE_RULES
from .conformity_repo import Check, Repo, SourceFile, listed
from .heuristics import _NON_ROOT_IMAGE_RE, _confirm_untagged_image, _root_container

# --- STD-021 : versions, images, CVE, compte du conteneur ------------------------------------------------------

_SCAN_ACTION_RE = re.compile(r"^(?:aquasecurity/trivy-action|anchore/scan-action|snyk/actions/|google/osv-scanner|dependency-check/)", re.I)
_SCAN_RUN_RE = re.compile(
    r"\btrivy\s+(?:image|fs|filesystem|repo|rootfs|sbom)\b|\bgrype\s+\S|\bosv-scanner\b|\bsnyk\s+(?:test|container)\b|\b(?:npm|pnpm)\s+audit\b"
    r"|\byarn\s+(?:npm\s+)?audit\b|\bpip-audit\b|\bgovulncheck\b|dependency-check(?:-maven)?:(?:check|aggregate)|\bdependencyCheck(?:Analyze|Aggregate)\b"
    r"|\bdotnet\s+list\b.*--vulnerable|\bcargo\s+audit\b|\bdocker\s+scout\s+cves\b")
_LOCKS = {"package.json": ("package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb"),
          "pyproject.toml": ("uv.lock", "poetry.lock", "pdm.lock"), "Cargo.toml": ("Cargo.lock",), "composer.json": ("composer.lock",),
          "Gemfile": ("Gemfile.lock",), "go.mod": ("go.sum",)}
_LOOSE_VERSION_RE = {
    "pom.xml": re.compile(r"<version>\s*[\[(]|<version>\s*(?:LATEST|RELEASE)\s*<"),
    "gradle": re.compile(r"""[:"'](?:\d[\w.]*\.)?\+["']|latest\.(?:release|integration)|["'][^"']*:[\[(]\d"""),
    ".csproj": re.compile(r'Version\s*=\s*"[^"]*[*\[(]'),
}


def _loose_install(line: str) -> bool:
    """`pip install x` ou `npm install -g x` sans version, hors fichiers de verrouillage."""
    if m := re.search(r"\bpip3?\s+install\s+([^&|;]+)", line):
        words = m[1].split()
        return "-r" not in words and "--requirement" not in words and any(
            not w.startswith(("-", ".", "/", "$")) and "==" not in w and not re.fullmatch(r"\\|\d+", w) for w in words)
    if m := re.search(r"\bnpm\s+(?:i|install)\s+([^&|;]*-g\b[^&|;]*|--global\b[^&|;]*)", line):
        return any(not w.startswith("-") and "@" not in w[1:] and w != "\\" for w in m[1].split())
    return False


def _pinned_dependencies(repo: Repo) -> Check:
    check = Check("versions des dépendances fixées")
    loose: list[str] = []
    for f in repo.prod:
        locks = _LOCKS.get(f.name)
        if locks:
            if f.name == "package.json" and '"dependencies"' not in f.text and '"devDependencies"' not in f.text:
                continue
            if f.name == "pyproject.toml" and not re.search(r"^\s*dependencies\s*=|^\[tool\.poetry", f.text, re.M):
                continue
            folder = f.path.parent
            held = any((d / n).is_file() for d in (folder, *folder.parents) if d == repo.root or repo.root in d.parents for n in locks)
            (check.sites.append(f.at(1)) if held else loose.append(f"{f.rel} (sans fichier de verrouillage)"))
            continue
        if re.fullmatch(r"requirements[\w.-]*\.txt", f.name):
            free = [x for x in f.lines if x.strip() and not x.lstrip().startswith(("#", "-")) and "==" not in x and " @ " not in x]
            (loose.append(f.rel) if free else check.sites.append(f.at(1)))
            continue
        rule = _LOOSE_VERSION_RE.get(f.name) or _LOOSE_VERSION_RE.get(f.suffix) or (
            _LOOSE_VERSION_RE["gradle"] if f.name.endswith((".gradle", ".gradle.kts")) else None)
        if rule:
            # `<rules>` du plugin enforcer borne la version de Maven ou de Java, pas une dépendance.
            (loose.append(f.rel) if rule.search(re.sub(r"<rules>.*?</rules>", "", f.code, flags=re.S)) else check.sites.append(f.at(1)))
    loose += [f.rel for f in repo.dockerfiles if any(_loose_install(x) for x in re.sub(r"\\\n\s*", " ", f.code).splitlines())]
    if loose:
        check.gap = f"versions non fixées dans {listed(loose)}"
    elif not check.sites:
        check.gap = "aucun manifeste de dépendances lu"
    return check


def _images(repo: Repo) -> Check:
    check = Check("images à version fixe, sans `latest`")
    loose, unknown = [], list(repo.unseen_dockerfiles)
    for f in repo.dockerfiles:
        froms = [i for i, x in enumerate(f.lines, 1) if re.match(r"^\s*FROM\s+\S", x, re.I)]
        if not froms or any("$" in f.lines[i - 1] for i in froms):
            unknown.append(f.rel)
        elif any(_confirm_untagged_image(f.lines, i, f.rel) for i in froms):
            loose.append(f.rel)
        else:
            check.sites.append(f.at(froms[-1]))
    for f in repo.of(".yml", ".yaml"):
        if "/.github/" in f"/{f.rel}" or f.rel in repo.ci_paths():
            continue
        for i, x in enumerate(f.lines, 1):
            if not (m := re.match(r"""^\s*(?:-\s*)?image:\s*["']?([^\s"'#]+)""", x)):
                continue
            image = m[1]
            if "{" in image or "$" in image:
                unknown.append(f.rel)
            elif "@sha256:" not in image and image.rsplit("/", 1)[-1].partition(":")[2] in ("", "latest"):
                loose.append(f"{f.rel}:{i}")
    if loose:
        check.gap = f"image sans version ou `latest` : {listed(loose)}"
    elif unknown:
        check.gap = f"image dont la version n'a pas pu être lue : {listed(unknown)}"
    elif not check.sites:
        check.gap = "aucun Dockerfile lu"
    return check


def _non_root(repo: Repo) -> Check:
    check = Check("conteneurs livrés sans compte root")
    bad = []
    for f in repo.dockerfiles:
        users = [(i, m[1]) for i, x in enumerate(f.lines, 1) if (m := re.match(r"^\s*USER\s+(\S+)", x, re.I))]
        if _root_container(f.lines) or users and "$" in users[-1][1]:
            bad.append(f.rel)
        else:
            check.sites.append(f.at(users[-1][0]) if users else f.site(_NON_ROOT_IMAGE_RE) or f.at(1))
    if bad or repo.unseen_dockerfiles:
        check.gap = f"compte non root non établi pour {listed(bad + repo.unseen_dockerfiles)}"
    elif not check.sites:
        check.gap = "aucun Dockerfile lu"
    return check


def _cve_scan(repo: Repo) -> Check:
    check = Check("analyse des vulnérabilités dans la CI")
    for s in repo.steps:
        config_only = str(s.options.get("scan-type", "")) == "config" or str(s.options.get("scanners", "")) in ("secret", "misconfig", "config", "license")
        if s.events & {"push", "pull_request", "schedule"} and not s.optional and (
                _SCAN_ACTION_RE.match(s.uses) and not config_only or _SCAN_RUN_RE.search(s.run)):
            check.sites.append(s.site())
    if not check.sites:
        models = [t for t in (repo.gitlab.templates if repo.gitlab else []) if re.search(r"(?:Dependency|Container)-Scanning", t)]
        if models:  # tâche facultative par défaut, et l'analyse des dépendances suit la licence GitLab
            check.gap = f"modèle GitLab {listed(models)} inclus : son échec ne bloque rien et son lancement dépend de l'instance"
            return check
        check.gap = "aucune analyse de vulnérabilités bloquante lue dans la CI" + (
            f" ({listed(repo.other_ci)} non lu)" if repo.other_ci else "")
    return check


def _std021(repo: Repo) -> list[Check]:
    return [_pinned_dependencies(repo), _images(repo), _non_root(repo), _cve_scan(repo)]


# --- STD-024 et ECO-001 : charges Kubernetes -------------------------------------------------------------------


# Charges d'infrastructure : leur présence ne dit pas que l'application, elle, est déployée ainsi.
_INFRA_IMAGE_RE = re.compile(r"(?:^|/)(?:postgres|postgis|mysql|mariadb|mongo|redis|valkey|memcached|kafka|cp-|zookeeper|rabbitmq|nginx|traefik|envoy|grafana|prom"
                             r"|prometheus|zipkin|jaeger|otel|opentelemetry|elasticsearch|kibana|keycloak|busybox|activemq|minio|adminer)", re.I)


def _deployed(repo: Repo) -> Check:
    check = Check("chaque application a son manifeste Kubernetes", [w.file.at(w.line) for w in repo.workloads])
    if repo.unread_manifests:
        check.gap = f"manifestes en gabarit, valeurs non lues : {listed(repo.unread_manifests)}"
    elif not repo.workloads:
        check.gap = "aucun manifeste Kubernetes lu"
    else:
        own = {w.name for w in repo.workloads if not all(_INFRA_IMAGE_RE.search(str(c.get("image", ""))) for c in w.containers)}
        if not repo.applications or len(repo.applications) > len(own):
            check.gap = f"{len(repo.applications)} application(s) reconnue(s) pour {len(own)} charge(s) applicative(s) déployée(s)"
    return check


def _handler(probe: Any) -> Any:
    """Ce que la sonde interroge, sans ses délais."""
    if not isinstance(probe, dict):
        return None
    return {k: v for k, v in probe.items() if k in ("httpGet", "tcpSocket", "exec", "grpc")} or None


def _probes(repo: Repo) -> Check:
    check = Check("sondes de vie et de disponibilité distinctes")
    bad = []
    for w in repo.workloads:
        pairs = [(_handler(c.get("livenessProbe")), _handler(c.get("readinessProbe"))) for c in w.containers]
        if pairs and all(a and b and a != b for a, b in pairs):
            check.sites.append(w.file.site(r"^\s*livenessProbe:") or w.file.at(w.line))
        else:
            bad.append(w.name)
    if bad or not check.sites:
        check.gap = f"sondes absentes ou identiques : {listed(bad)}" if bad else "aucune charge lue"
    return check


_SAFE_ENDPOINTS = {"health", "info", "prometheus", "metrics"}


def _management(repo: Repo) -> Check:
    check = Check("points d'exploitation restreints")
    apps = repo.applications
    if repo.other_backends or not apps:
        check.gap = f"points d'exploitation non lus ({listed(repo.other_backends) or 'aucune application Spring ou .NET reconnue'})"
        return check
    if any(f.suffix == ".java" for f in apps):
        if repo.external_settings or repo.unreadable_settings:
            check.gap = "réglages Spring servis d'ailleurs ou illisibles"
            return check
        if not any("spring-boot-starter-actuator" in f.code for f in repo.files if f.name in ("pom.xml", "build.gradle", "build.gradle.kts")):
            check.gap = "aucun Actuator déclaré : autres points d'exploitation à vérifier"
            return check
        exposed = repo.setting("management.endpoints.web.exposure.include") + repo.env_setting("MANAGEMENT_ENDPOINTS_WEB_EXPOSURE_INCLUDE") \
            + repo.env_setting("management.endpoints.web.exposure.include")
        extra = {(f.rel, v) for f, v in exposed if not {x.strip(" \"'[]") for x in v.split(",")} <= _SAFE_ENDPOINTS}
        if extra:
            check.gap = "Actuator expose plus que l'état et les métriques : " + listed([f"{p} ({v})" for p, v in sorted(extra)])
            return check
        if exposed:
            check.sites += [s for f, _ in exposed if (s := f.site(r"(?i)exposure|include"))]
        else:
            check.text += " (Actuator n'expose que `health` par défaut)"
            check.sites += [s for f in repo.files if f.name in ("pom.xml", "build.gradle", "build.gradle.kts") and (s := f.site("spring-boot-starter-actuator"))]
    for f in apps:
        if f.suffix == ".cs":
            if any(re.search(r"\bMapMetrics\s*\(|UseDeveloperExceptionPage|MapPrometheusScrapingEndpoint|UseSwaggerUI|MapDefaultEndpoints", x.code)
                   for x in repo.of(".cs")):
                check.gap = "points de diagnostic .NET à vérifier"
                return check
            check.sites.append(f.at(1))
    return check


def _std024(repo: Repo) -> list[Check]:
    return [_deployed(repo), _probes(repo), _management(repo)]


def _limits(repo: Repo) -> Check:
    check = Check("demandes et limites de ressources sur chaque conteneur")
    bad = []
    for w in repo.workloads:
        res = [c.get("resources") if isinstance(c.get("resources"), dict) else {} for c in w.containers]
        ok = res and all({"cpu", "memory"} <= set(r.get("requests") or {}) and "memory" in (r.get("limits") or {}) for r in res)
        (check.sites.append(w.file.site(r"^\s*limits:") or w.file.at(w.line)) if ok else bad.append(w.name))
    if bad or not check.sites:
        check.gap = f"ressources incomplètes : {listed(bad)}" if bad else "aucune charge lue"
    return check


def _jvm_memory(repo: Repo) -> Check:
    check = Check("mémoire de la JVM réglée")
    java = [f for f in repo.applications if f.suffix in (".java", ".kt")]
    if not java:
        check.text = "aucune JVM à régler"
        check.sites = [f.at(1) for f in repo.applications]
        check.gap = "" if check.sites else "aucune application reconnue"
        return check
    rx = r"MaxRAMPercentage|-Xmx\d"
    check.sites = [s for f in repo.dockerfiles if (s := f.site(rx))]
    if len(check.sites) < len(java):  # une seule image réglée ne vaut pas pour les autres applications
        check.gap = f"réglage lu dans {len(check.sites)} Dockerfile pour {len(java)} application(s) Java"
    return check


def _eco001(repo: Repo) -> list[Check]:
    return [_deployed(repo), _limits(repo), _jvm_memory(repo)]


# --- SC-001 et SC-002 : chaîne de livraison --------------------------------------------------------------------

_PUBLISH_RUN_RE = re.compile(r"\bdocker\s+(?:image\s+)?push\b|\bdocker\s+buildx\b.*--push|\bmvnw?\b.*\bdeploy\b|\b(?:npm|pnpm|yarn)\s+publish\b|\bgradlew?\b.*\bpublish|"
                             r"/kaniko/executor\b(?!.*--no-push)|\b(?:buildah|podman)\s+push\b|\bcrane\s+(?:push|copy)\b|\bdotnet\s+nuget\s+push\b|\buv\s+publish\b|\bpoetry\s+publish\b|\btwine\s+upload\b|\bgh\s+release\s+(?:create|upload)\b|jib:build\b|\bjib\b(?!Docker)|build-image\b.*publish|\bhelm\s+push\b")
_PUBLISH_ACTION_RE = re.compile(r"^(?:softprops/action-gh-release|pypa/gh-action-pypi-publish|goreleaser/goreleaser-action|JS-DevTools/npm-publish)", re.I)


def _publishes(step: Any) -> bool:
    pushed = str(step.options.get("push", "false")).strip().lower() not in ("false", "")
    return bool(step.uses.startswith("docker/build-push-action") and pushed or _PUBLISH_ACTION_RE.match(step.uses) or _PUBLISH_RUN_RE.search(step.run))


def _sbom(step: Any) -> bool:
    if step.uses.startswith("docker/build-push-action"):
        return str(step.options.get("sbom", "")).lower() == "true"  # rangé avec l'image dans le registre
    if step.job and re.search(r"\b(?:syft|cyclonedx|trivy\b.*\b(?:cyclonedx|spdx))", step.run, re.I) and step.options.get("kept"):
        return True
    return step.uses.startswith(("actions/attest-sbom", "anchore/sbom-action")) and str(step.options.get("upload-artifact", "true")).lower() != "false" \
        or bool(re.search(r"\bcosign\s+attest\b.*\b(?:cyclonedx|spdx)", step.run))


def delivery_proofs(root: Path, beside: Path | None = None) -> tuple[list[Any], list[Any]]:
    """Où la CI produit un SBOM, et où elle signe ou atteste ce qu'elle publie."""
    steps = Repo(root, beside=beside).steps
    return [s.site() for s in steps if _sbom(s)], [s.site() for s in steps if _signs(s)]


def _signs(step: Any) -> bool:
    return step.uses.startswith(("actions/attest-build-provenance", "actions/attest@")) or bool(re.search(r"\bcosign\s+sign\b", step.run))


def _chain(step: Any) -> str:
    return "GitLab CI" if step.job else step.file.rel


def _sc001(repo: Repo) -> list[Check]:
    published: dict[str, set[str]] = {}
    for s in repo.steps:
        if _publishes(s):
            published.setdefault(_chain(s), set()).update(s.events)
    out = []
    for text, test in (("SBOM produit et conservé à chaque publication", _sbom),
                       ("artefacts publiés signés", _signs)):
        check = Check(text)
        missing = []
        for rel, events in published.items():
            # Signer les versions ne dit rien des images publiées depuis une branche : mêmes événements exigés.
            step = next((s for s in repo.steps if _chain(s) == rel and not s.optional and events <= s.events and test(s)), None)
            (check.sites.append(step.site()) if step else missing.append(rel))
        if not published or repo.other_ci:
            check.gap = "aucune publication lue dans la CI" if not published else f"CI non lue : {listed(repo.other_ci)}"
        elif missing:
            check.gap = f"rien de tel dans {listed(missing)}"
        out.append(check)
    return out


_STATIC_SECRET_RE = re.compile(r"secrets\.(?!GITHUB_TOKEN\b)(\w+)|secrets\[")


def _permissions_ok(value: Any) -> bool:
    return isinstance(value, dict) or value == "read-all"


def _sc002(repo: Repo) -> list[Check]:
    pinned, rights, secrets = Check("actions tierces fixées par empreinte"), Check("droits du jeton restreints"), Check("aucun secret statique dans les workflows")
    loose, open_rights, held, unread = [], [], [], []
    for f, doc in repo.workflows:
        if doc is None:
            unread.append(f.rel)
            continue
        refs = [(i, m[1]) for i, x in enumerate(f.lines, 1) if (m := re.match(r"""^\s*(?:-\s*)?["']?uses["']?:\s*["']?([^\s"'#]+)""", x))]
        remote = [(i, r) for i, r in refs if not r.startswith("./")]
        if any(not re.search(r"@(?:[0-9a-fA-F]{40}|sha256:[0-9a-f]{64})$", r) for _, r in remote):
            loose.append(f.rel)
        elif remote:
            pinned.sites.append(f.at(remote[0][0]))
        jobs = repo.jobs(doc)
        if jobs and (_permissions_ok(doc.get("permissions")) and all("permissions" not in j or _permissions_ok(j["permissions"]) for j in jobs)
                     or all(_permissions_ok(j.get("permissions")) for j in jobs)):
            rights.sites.append(f.site(r"^\s*permissions:") or f.at(1))
        else:
            open_rights.append(f.rel)
        on = doc.get("on", doc.get(True))
        if _STATIC_SECRET_RE.search(f.code) or re.search(r"secrets:\s*inherit", f.code) or "pull_request_target" in str(on):
            held.append(f.rel)
        else:
            secrets.sites.append(f.at(1))
    if repo.gitlab:
        # Droits du jeton de tâche, variables protégées : réglés dans le projet GitLab, invisibles d'ici.
        unread.append("droits et variables réglés dans GitLab, hors du dépôt")
    for check, bad, why in ((pinned, loose, "action sans empreinte"), (rights, open_rights, "bloc `permissions` absent ou large"),
                            (secrets, held, "secret ou déclencheur à justifier")):
        if bad or unread or repo.other_ci:
            check.gap = f"{why} : {listed(bad)}" if bad else f"CI non lue : {listed(unread + repo.other_ci)}"
        elif not check.sites:
            check.gap = "aucune CI lue"
    return [pinned, rights, secrets]


RULES: dict[str, Callable[[Repo], list[Check]]] = {
    **CODE_RULES, "STD-021": _std021, "STD-024": _std024, "ECO-001": _eco001, "SC-001": _sc001, "SC-002": _sc002}


# --- Éléments favorables, sans conclusion -----------------------------------------------------------------------

_BUILD = r"(?:^|/)(?:pom\.xml|build\.gradle(?:\.kts)?|[^/]+\.csproj|Directory\.Packages\.props|package\.json|pyproject\.toml|requirements[^/]*\.txt|go\.mod)$"
_CODE = r"\.(?:java|kt|cs|py|ts|tsx|js|go)$"
_CONF = r"\.(?:ya?ml|properties|json)$"

CLUES: dict[str, tuple[tuple[str, str, str], ...]] = {
    "STD-007": (("contrat OpenAPI, AsyncAPI ou protobuf versionné", r"\.(?:ya?ml|json|proto)$", r"^\s*[\"']?(?:openapi|swagger|asyncapi)[\"']?\s*:|^\s*syntax\s*=\s*\"proto"),),
    "STD-012": (("`open-in-view` désactivé", _CONF, r"open-in-view\s*[:=]\s*[\"']?false"), ("pagination", r"\.(?:java|kt|cs)$", r"\bPageable\b|\.Skip\s*\(")),
    "STD-013": (("traitement idempotent ou déduplication", _CODE, r"(?i)idempoten|processed_?message|dedup"),),
    "STD-014": (("file des messages en échec", rf"{_CODE}|{_CONF}", r"DeadLetter|@RetryableTopic|\bdlq\b|\.DLT\b|dead-letter"),),
    "STD-015": (("registre de schémas ou table d'envoi (outbox)", rf"{_CODE}|{_CONF}|{_BUILD}", r"(?i)schema\.registry\.url|\boutbox|debezium|IntegrationEventLog"),),
    "STD-016": (("délais réglés sur des appels", rf"{_CODE}|{_CONF}", r"(?i)(?:connect|read|response|socket)-?timeout|\.Timeout\s*="),),
    "STD-017": (("coupe-circuit ou nouvelles tentatives", rf"{_CODE}|{_CONF}|{_BUILD}", r"(?i)resilience4j|@CircuitBreaker|\bPolly\b|AddStandardResilienceHandler|Http\.Resilience"),),
    "STD-018": (("arrêt progressif", rf"{_CONF}|{_CODE}", r"shutdown\s*[:=]\s*[\"']?graceful|terminationGracePeriodSeconds|UseShutdownTimeout"),),
    "STD-019": (("secrets lus hors du dépôt", _CONF, r"secretKeyRef|SealedSecret|ExternalSecret|vault:|KeyVault"),),
    "STD-020": (("contrôle d'accès configuré", _CODE, r"SecurityFilterChain|oauth2ResourceServer|@PreAuthorize|AddJwtBearer|\.RequireAuthorization\s*\(|OAuth2PasswordBearer"),),
    "STD-022": (("journaux structurés", rf"{_BUILD}|\.xml$|{_CONF}|{_CODE}", r"logstash-logback-encoder|JsonEncoder|JsonLayout|logging\.structured|JsonFormatter|AddJsonConsole|structlog"),),
    "STD-023": (("traces ou métriques", rf"{_BUILD}|{_CODE}", r"(?i)micrometer-(?:tracing|registry)|opentelemetry"),),
    "STD-030": (("chiffrement du transport vers les données", _CONF, r"(?i)sslmode=(?:require|verify)|useSSL=true|security\.protocol\s*[:=]\s*[\"']?(?:SASL_)?SSL"),),
    "FE-001": (("contrôle d'accessibilité outillé", rf"{_BUILD}|{_CODE}", r"jsx-a11y|@axe-core|axe-core|jest-axe"),),
    "FE-002": (("politique de sécurité du contenu (CSP)", r"\.(?:conf|html|ya?ml|java|cs|ts|js|py)$", r"(?i)Content-Security-Policy|contentSecurityPolicy"),),
    "FE-003": (("chargement différé", r"\.(?:ts|tsx|js|jsx|vue)$", r"loadChildren|loadComponent|\blazy\s*\(\s*\(\s*\)|component:\s*\(\)\s*=>\s*import"),),
    "OPS-001": (("déploiement progressif", _CONF, r"type:\s*[\"']?RollingUpdate|kind:\s*Rollout\b"),),
    "OPS-002": (("règles d'alerte", _CONF, r"kind:\s*PrometheusRule|^\s*-\s*alert:"),),
    "OPS-003": (("sauvegarde planifiée", rf"{_CONF}|\.(?:sh|tf)$", r"\bpg_dump\b|\bmysqldump\b|kind:\s*(?:ScheduledBackup|Schedule)\b|backup_retention_period"),),
    "SC-003": (("canal d'alerte ou mises à jour outillées", r"(?i)(?:^|/)(?:SECURITY\.md|dependabot\.ya?ml|renovate\.json5?)$", r"\S"),),
}


def _clues(repo: Repo, req: str) -> list[Check]:
    out = []
    for text, where, pattern in CLUES.get(req, ()):
        rx = re.compile(pattern)
        files: Sequence[SourceFile] = [f for f in repo.prod if re.search(where, f.rel)]
        if sites := list(islice((s for f in files if (s := f.site(rx))), 5)):  # quelques exemples suffisent
            out.append(Check(text, sites))
    return out


def scan_conformity(source_path: str | Path, ref: str | None = None, extra_excludes: Sequence[str] = ()) -> dict[str, Any]:
    """Critères prouvés et manquants par exigence : ``{"STD-021": {"compliant": bool, "proved": […], "missing": […]}}``."""
    descriptor = resolve_source(source_path, ref=ref, extra_excludes=extra_excludes)
    isolated = descriptor.kind == SourceKind.GIT_REMOTE or ref is not None and descriptor.kind == SourceKind.GIT_LOCAL
    with IsolatedWorkspace(descriptor, extra_excludes=extra_excludes) if isolated else nullcontext(Path(descriptor.resolved_root)) as root:
        home = descriptor.git_root or descriptor.resolved_root if descriptor.kind != SourceKind.GIT_REMOTE else None
        return assess(Path(root), extra_excludes, Path(home) if home else None)


def _name_borrowed(repo: Repo, checks: list[Check]) -> None:
    """Une preuve prise dans un autre projet le dit : seule son inclusion se vérifie dans ce dépôt."""
    borrowed: dict[tuple[Any, Any], set[str]] = {}
    for s in repo.steps:
        if s.borrowed:
            site = s.site()
            borrowed.setdefault((site["path"], site["line"]), set()).add(s.borrowed)
    for c in checks if borrowed else ():
        if origins := sorted({o for site in c.sites for o in borrowed.get((site["path"], site["line"]), ())}):
            c.text += f" (écrit dans {listed([f'`{o}`' for o in origins])}, lu dans la copie locale de ce projet)"


def assess(root: Path, extra_excludes: Sequence[str] = (), beside: Path | None = None) -> dict[str, Any]:
    repo = Repo(root, extra_excludes, beside)
    out: dict[str, Any] = {}
    for req in sorted({*RULES, *CLUES}):
        checks = RULES[req](repo) if req in RULES else _clues(repo, req)
        _name_borrowed(repo, checks)
        for c in checks:
            if c.proved and not c.sites:  # une affirmation sans emplacement n'est pas une preuve
                c.gap = "aucun emplacement à citer"
        proved = [{"text": c.text, "sites": c.sites} for c in checks if c.proved]
        missing = [{"text": c.text, "why": c.gap} for c in checks if not c.proved]
        if proved or missing:
            out[req] = {"decidable": req in RULES, "compliant": req in RULES and bool(proved) and not missing, "proved": proved, "missing": missing}
    return out


__all__ = ["CLUES", "RULES", "assess", "scan_conformity"]
