"""Versions des composants principaux et leurs dates de fin de support.

Seuls les composants dont dépend la vie de l'application sont retenus : runtime, framework, interface, base de données,
messagerie, cache, moteur de recherche, serveur et gestion des identités. Une version est toujours lue dans le dépôt,
avec sa ligne ; celle qui n'y est pas est dite « non précisée ». Les dates viennent du catalogue embarqué (`eol.py`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import date
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any

from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.models import SourceKind
from myarchitec.common.workspace import IsolatedWorkspace, resolve_source

from .db_access import is_test_path
from .frontend import COMMERCIAL, FLOATING, UNSPECIFIED, FrontScan, NpmVersions, installed_note, scan_frontend
from .eol import APPROACHING_DAYS, EOL_CATALOG_DATE, JAVA_DEFAULT, PRODUCTS, dotnet_product, find_cycle, java_major, support_of

_ORDER = ("eclipse-temurin", "oracle-jdk", "amazon-corretto", "microsoft-build-of-openjdk", "azul-zulu", "dotnet", "dotnetfx", "nodejs", "python",
          "spring-boot", "quarkus-framework", "micronaut", "angular", "angularjs", "react", "vue", "nextjs", *COMMERCIAL, "postgresql", "mysql", "mariadb", "mssqlserver",
          "oracle-database", "mongodb", "redis", "valkey", "elasticsearch", "opensearch", "apache-kafka", "rabbitmq", "tomcat", "keycloak")
JAVA_PRODUCTS = _JAVA = frozenset(_ORDER[:5])
_UI = frozenset({"angular", "angularjs", "react", "vue", "nextjs", *COMMERCIAL})
_ASIDE = re.compile(r"(?:^|/)(?:samples?|examples?|demos?|templates?|docs?|benchmarks?|perf(?:ormance)?|e2e|integration-?tests?|test-?utils?|"
                    r"\.devcontainer|test(?:s|ing|suite|[-_.][^/]*)?|[^/]*(?:\.|-)(?:unit|integration|functional)?tests?)(?:/|$)", re.I)

# Dernier ou deux derniers segments d'une image -> produit.
_IMAGES: tuple[tuple[re.Pattern[str], str], ...] = tuple((re.compile(rx, re.I), p) for rx, p in (
    (r"(?:^|/)eclipse-temurin$", "eclipse-temurin"), (r"(?:^|/)amazoncorretto$|/corretto$", "amazon-corretto"),
    (r"openjdk/jdk$", "microsoft-build-of-openjdk"), (r"/zulu-openjdk(?:-\w+)?$", "azul-zulu"), (r"java/jdk(?:-no-fee-term)?$", "oracle-jdk"),
    (r"(?:^|/)(?:openjdk|java|liberica-\w+(?:-\w+)*|sapmachine|ibm-semeru-runtimes|openjdk-\d+(?:-\w+)?|distroless/java\d*(?:-\w+)?)$", "java"),
    (r"dotnet/(?:aspnet|runtime|runtime-deps)$", "dotnet"), (r"dotnet/framework/(?:aspnet|runtime|wcf)$", "dotnetfx"),
    (r"(?:^|/)node$", "nodejs"), (r"(?:^|/)python$", "python"),
    (r"(?:^|/)(?:postgres|postgresql|postgresql-repmgr|postgis|pgvector|timescaledb(?:-ha)?)$", "postgresql"), (r"(?:^|/)mysql(?:-server)?$", "mysql"),
    (r"(?:^|/)mariadb(?:-galera)?$", "mariadb"), (r"mssql/server$|(?:^|/)mssql-server(?:-linux)?$", "mssqlserver"),
    (r"(?:^|/)oracle-(?:xe|free)(?:-\w+)?$|database/(?:enterprise|express|free|standard)$|(?:^|/)oracle/database$", "oracle-database"),
    (r"(?:^|/)mongo(?:db)?(?:-(?:community|enterprise)-server)?$", "mongodb"), (r"(?:^|/)redis(?:-stack(?:-server)?|-cluster)?$", "redis"),
    (r"(?:^|/)valkey(?:-cluster)?$", "valkey"), (r"(?:^|/)elasticsearch$", "elasticsearch"), (r"(?:^|/)opensearch$", "opensearch"),
    (r"(?:^|/)kafka(?:-native)?$|(?:^|/)cp-(?:server|kafka)$", "apache-kafka"), (r"(?:^|/)rabbitmq$", "rabbitmq"), (r"(?:^|/)tomcat$", "tomcat"),
    (r"(?:^|/)keycloak$", "keycloak")))
# Pilote ou bibliothèque -> produit utilisé, sans version de serveur.
_DRIVERS: tuple[tuple[re.Pattern[str], str], ...] = tuple((re.compile(rx, re.I), p) for rx, p in (
    (r"org\.postgresql[:/]postgresql|\"(?:Npgsql(?:\.EntityFrameworkCore\.PostgreSQL)?|Aspire\.Npgsql[\w.]*)\"|\"pg\"\s*:", "postgresql"),
    (r"com\.mysql[:/]mysql-connector|mysql[:/]mysql-connector|\"(?:Pomelo\.EntityFrameworkCore\.MySql|MySql\.Data|MySqlConnector)\"|\"mysql2?\"\s*:", "mysql"),
    (r"org\.mariadb\.jdbc[:/]", "mariadb"),
    (r"com\.microsoft\.sqlserver[:/]|\"(?:Microsoft\.EntityFrameworkCore\.SqlServer|Microsoft\.Data\.SqlClient|System\.Data\.SqlClient)\"", "mssqlserver"),
    (r"com\.oracle\.(?:database\.jdbc|ojdbc)[:/]|\"Oracle\.(?:EntityFrameworkCore|ManagedDataAccess(?:\.Core)?)\"", "oracle-database"),
    (r"spring-boot-starter-data-mongodb|org\.mongodb[:/]|\"MongoDB\.Driver\"|\"(?:mongodb|mongoose)\"\s*:", "mongodb"),
    (r"spring-boot-starter-data-redis|redis\.clients[:/]jedis|io\.lettuce[:/]|org\.redisson[:/]|\"(?:StackExchange\.Redis|Microsoft\.Extensions\.Caching\.StackExchangeRedis)\"", "redis"),
    (r"spring-boot-starter-data-elasticsearch|co\.elastic\.clients[:/]elasticsearch|\"(?:Elastic\.Clients\.Elasticsearch|NEST)\"", "elasticsearch"),
    (r"spring-kafka(?!-test)|org\.apache\.kafka[:/]kafka-(?:clients|streams)|\"(?:Confluent\.Kafka|MassTransit\.Kafka)\"|\"kafkajs\"\s*:", "apache-kafka"),
    (r"spring-boot-starter-amqp|com\.rabbitmq[:/]amqp-client|\"(?:RabbitMQ\.Client|MassTransit\.RabbitMQ|Aspire\.RabbitMQ\.Client)\"|\"amqplib\"\s*:", "rabbitmq")))
_CONFLUENT = {7: 3, 8: 4}  # Confluent Platform 7.6 embarque Kafka 3.6
_VAR = re.compile(r"\$\{([\w.-]+)(?::?-([^}]*))?\}|\$\(([\w.]+)\)|\$([A-Za-z_]\w*)")


@dataclass
class _Hit:
    product: str
    version: str
    evidence: str
    note: str = ""


@dataclass
class _Repo:
    files: dict[str, str] = field(default_factory=dict)
    hits: list[_Hit] = field(default_factory=list)

    def add(self, product: str, version: str, rel: str, pos: int, note: str = "") -> None:
        self.hits.append(_Hit(product, version.strip().strip("\"'"), f"{rel}:{self.files[rel].count(chr(10), 0, pos) + 1}", note))


def _resolver(*scopes: dict[str, str]) -> Callable[[str], str]:
    def resolve(text: str) -> str:
        for _ in range(5):
            new = _VAR.sub(lambda m: next((s[k] for s in scopes if (k := m[1] or m[3] or m[4]) in s), m[2] if m[2] is not None else m[0]), text)
            if new == text:
                break
            text = new
        return text

    return resolve


def _aside(rel: str) -> bool:
    return is_test_path(rel) or bool(_ASIDE.search(PurePosixPath(rel).parent.as_posix()))


def _license_notes(hits: list[_Hit], front: FrontScan) -> None:
    """Rappel de licence sur les composants commerciaux, avec ce que le dépôt dit de la clé."""
    keys = ", ".join(f"`{p}`" for p in front.key_files[:3])
    uses = ", ".join(f"`{p}`" for p in front.key_uses[:3])
    for h in hits:
        if h.product in COMMERCIAL:
            h.note = " ; ".join(filter(None, (
                h.note, f"licence {COMMERCIAL[h.product][1]}, nominative par développeur : à vérifier auprès du titulaire du contrat",
                f"clé de licence présente dans le dossier ({keys}), à ne pas versionner" if keys else "", f"clé activée dans {uses}" if uses else "")))


def _is_version(text: str) -> bool:
    return bool(re.search(r"\d", text)) and not _VAR.search(text)


def _blank_comments(text: str) -> str:
    """Neutralise les commentaires XML sans décaler les lignes."""
    return re.sub(r"<!--.*?-->", lambda m: re.sub(r"[^\n]", " ", m[0]), text, flags=re.S)


def _maven(repo: _Repo) -> None:
    poms = {rel: _blank_comments(t) for rel, t in repo.files.items() if PurePosixPath(rel).name == "pom.xml"}
    props: dict[str, dict[str, str]] = {}
    for rel, text in poms.items():
        props[rel] = {k: v.strip() for block in re.findall(r"<properties>(.*?)</properties>", text, re.S)
                      for k, v in re.findall(r"<([\w.-]+)>([^<]+)</\1>", block)}
    shared: dict[str, str] = {}
    for rel in sorted(poms, key=lambda r: r.count("/"), reverse=True):
        shared.update(props[rel])  # le pom le plus proche de la racine l'emporte
    for rel, text in poms.items():
        resolve = _resolver(props[rel], shared)
        for tag in ("maven.compiler.release", "java.version", "maven.compiler.target", "release", "target", "maven.compiler.source"):
            scope = r"maven-compiler-plugin</artifactId>(?:(?!</plugin>).)*?" if tag in ("release", "target") else ""
            m = re.search(scope + rf"<{re.escape(tag)}>\s*([^<\s]+)\s*</{re.escape(tag)}>", text, re.S)
            if m and _is_version(version := resolve(m[1])):
                repo.add("java", version, rel, m.start(1))
                break
        for m in re.finditer(r"<(parent|dependency|plugin)>((?:(?!<\1>).)*?)</\1>", text, re.S):
            art = re.search(r"<artifactId>\s*([^<\s]+)", m[2])
            ver = re.search(r"<version>\s*([^<\s]+)", m[2])
            if not art:
                continue
            product = {"spring-boot-starter-parent": "spring-boot", "spring-boot-dependencies": "spring-boot", "spring-boot-maven-plugin": "spring-boot",
                       "quarkus-bom": "quarkus-framework", "quarkus-maven-plugin": "quarkus-framework", "quarkus-universe-bom": "quarkus-framework",
                       "micronaut-parent": "micronaut", "micronaut-platform": "micronaut", "micronaut-bom": "micronaut"}.get(resolve(art[1]))
            if product and ver and _is_version(version := resolve(ver[1])):
                repo.add(product, version, rel, m.start(2) + ver.start(1))


def _gradle(repo: _Repo) -> None:
    files = {rel: re.sub(r"(?m)^\s*//[^\n]*", "", t) for rel, t in repo.files.items() if rel.endswith((".gradle", ".gradle.kts", ".versions.toml"))
             or PurePosixPath(rel).name == "gradle.properties"}
    scope: dict[str, str] = {}
    for text in files.values():
        for k, v in re.findall(r"""(?m)^\s*(?:(?:val|var|def|const|set\()\s*)?["']?([\w.-]+)["']?\s*[=,:]\s*["']?(\d[\w.-]*)["')]*\s*$""", text):
            scope.setdefault(k, v)
            scope.setdefault(k.removeprefix("ext."), v)
    base = _resolver(scope)

    def value(raw: str) -> str:
        raw = raw.strip().strip("\"'")
        return base(scope.get(raw, scope.get(raw.split(".")[-1], raw)) if re.fullmatch(r"[A-Za-z][\w.]*", raw) else raw)

    java = (r"JavaLanguageVersion\.of\(\s*([\w.\"']+)\s*\)", r"options\.release(?:\.set\(|\s*=)\s*([\w.\"']+)",
            r"(?:source|target)Compatibility\s*=?\s*(?:JavaVersion\.(?:toVersion\()?)?([\w.\"']+)")
    boot = (r"""org\.springframework\.boot["']\s*\)?\s*version\s*\(?\s*["']([^"']+)["']""", r"spring-boot-gradle-plugin:([^\"'@\s]+)",
            r"spring-boot-dependencies:([^\"'@\s]+)", r"""org\.springframework\.boot["'][^}\n]*?version(?:\.ref)?\s*=\s*["']([^"']+)["']""")
    other = ((r"quarkusPlatformVersion\s*=\s*([\d.]+)", "quarkus-framework"), (r"io\.quarkus:quarkus-bom:([^\"'@\s]+)", "quarkus-framework"),
             (r"micronautVersion\s*=\s*([\d.]+)", "micronaut"))
    for rel, text in files.items():
        if rel.endswith("gradle") or rel.endswith("kts"):
            for rx in java:
                m = re.search(rx, text)
                if m and _is_version(version := value(m[1])):
                    repo.hits.append(_Hit("java", version.replace("VERSION_", "").replace("_", "."), f"{rel}:{_line_like(repo.files[rel], m[0])}"))
                    break
        for rx, product in (*((b, "spring-boot") for b in boot), *other):
            for m in re.finditer(rx, text):
                if _is_version(version := value(m[1])):
                    repo.hits.append(_Hit(product, version, f"{rel}:{_line_like(repo.files[rel], m[0])}"))


def _line_like(text: str, found: str) -> int:
    return text.count("\n", 0, max(0, text.find(found))) + 1


def _dotnet(repo: _Repo) -> None:
    files = {rel: _blank_comments(t) for rel, t in repo.files.items() if rel.lower().endswith((".csproj", ".fsproj", ".vbproj", ".props", ".targets"))}
    scope: dict[str, str] = {}
    for rel, text in files.items():
        if rel.lower().endswith((".props", ".targets")):
            for k, v in re.findall(r"<([\w.]+)(?:\s[^>]*)?>([^<]+)</\1>", text):
                scope.setdefault(k, v.strip())
    resolve = _resolver(scope)

    def weight(rel: str) -> tuple[int, int]:
        """Réglage commun, puis application web, puis bibliothèques et outils."""
        return 0 if rel.lower().endswith(".props") else 1 if "Microsoft.NET.Sdk.Web" in files[rel] else 2, rel.count("/")

    for rel in sorted(files, key=weight):
        text = files[rel]
        if re.search(r"Microsoft\.NET\.Test\.Sdk|<IsTestProject>\s*true", text) and not rel.lower().endswith(".props"):
            continue
        m = re.search(r"<(TargetFrameworks?|TargetFrameworkVersion)(?:\s[^>]*)?>([^<]+)</\1>", text)
        for tf in resolve(m[2]).split(";") if m else ():
            if known := dotnet_product(tf):
                repo.add(known[0], known[1], rel, m.start(2))  # type: ignore[union-attr]


def _node(repo: _Repo, npm: NpmVersions) -> bool:
    """Interfaces web, et ``True`` si une application serveur tourne sur Node.js."""
    server = False
    for rel, text in repo.files.items():
        if PurePosixPath(rel).name != "package.json":
            continue
        try:
            data = json.loads(text)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        prod, dev = ({k: v for k, v in (data.get(s) or {}).items() if isinstance(v, str)} if isinstance(data.get(s), dict) else {}
                     for s in ("dependencies", "devDependencies"))
        for name, product in (("next", "nextjs"), ("react", "react"), ("vue", "vue")):
            raw = prod.get(name) or (dev.get(name) if name != "react" else None)
            if raw:
                at = re.search(rf'"{re.escape(name)}"\s*:', text)
                version, declared, lock = npm.resolve(rel, name, raw)
                repo.add(product, version, rel, at.start() if at else 0, installed_note(version, declared, lock))
        if {"express", "@nestjs/core", "fastify", "koa", "next", "@hapi/hapi"} & set(prod):
            server = True
    return server


def _docker_stages(text: str) -> tuple[str, int] | None:
    """Image de base de l'étape finale d'un Dockerfile, et sa position."""
    args = {k: v.strip("\"'") for k, v in re.findall(r"(?mi)^\s*ARG\s+(\w+)=(\S+)", text)}
    resolve = _resolver(args)
    stages: dict[str, tuple[str, int]] = {}
    last = None
    for m in re.finditer(r"(?mi)^\s*FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?", text):
        image = resolve(m[1])
        last = stages.get(image.lower(), (image, m.start(1)))
        if m[2]:
            stages[m[2].lower()] = last
    return last


def image_product(image: str) -> tuple[str, str] | None:
    """``postgres:16-alpine`` → (``postgresql``, ``16``). ``None`` si l'image n'est pas un composant principal."""
    ref = image.split("@")[0].strip()
    head, sep, tag = ref.rpartition(":")
    repo, tag = (head, tag) if sep and "/" not in tag else (ref, "")
    product = next((p for rx, p in _IMAGES if rx.search(repo)), None)
    if product is None:
        return None
    if product == "java" and (m := re.search(r"(\d+)", repo.rsplit("/", 1)[-1])):  # ``openjdk-21-runtime:1.24`` : Java 21
        tag = m[1]
    if product == "postgresql" and (m := re.search(r"pg(\d+)", tag)):
        return product, m[1]
    if product == "postgresql" and re.search(r"pgvector|timescale", repo):
        return product, FLOATING
    m = re.match(r"v?(\d+(?:[._]\d+)*)", tag)
    if not m:
        return product, FLOATING
    if repo.endswith(("cp-kafka", "cp-server")):
        major, _, minor = m[1].partition(".")
        base = _CONFLUENT.get(int(major))
        return product, f"{base}.{minor.split('.')[0]} (Confluent Platform {m[1]})" if base and minor else f"Confluent Platform {m[1]}"
    return product, m[1]


def _collect(root: Path, extra_excludes: Sequence[str]) -> list[_Hit]:
    from myarchitec.dat.runtime_topology import build_runtime_topology

    repo = _Repo()
    for f in iter_audit_files(root, extra_excludes=extra_excludes):
        rel = f.relative_to(root).as_posix()
        name = f.name.lower()
        wanted = name in ("pom.xml", "package.json", "gradle.properties", ".nvmrc", ".node-version", ".python-version") or name.endswith(
            (".gradle", ".gradle.kts", ".versions.toml", ".csproj", ".fsproj", ".vbproj", ".props", ".targets")) or "dockerfile" in name
        if wanted and not _aside(rel) and f.stat().st_size < 1_000_000:
            repo.files[rel] = f.read_text(encoding="utf-8-sig", errors="replace")
    _maven(repo)
    _gradle(repo)
    _dotnet(repo)
    server = _node(repo, NpmVersions(root))
    front = scan_frontend(root, extra_excludes)
    repo.hits += [_Hit(h.product, h.version, h.evidence, h.note) for h in front.hits if h.product in _ORDER and not _aside(h.path)]
    _license_notes(repo.hits, front)
    built = {h.product for h in repo.hits}

    runtime: list[_Hit] = []
    for rel, text in repo.files.items():
        if "dockerfile" not in rel.rsplit("/", 1)[-1].lower() or rel.endswith((".dockerignore", ".md")):
            continue
        final = _docker_stages(text)
        found = image_product(final[0]) if final else None
        if final and found:
            line = f"{rel}:{text.count(chr(10), 0, final[1]) + 1}"
            runtime.append(_Hit(found[0], found[1], line))
            tag = final[0].rpartition(":")[2]
            if found[0] == "tomcat" and (m := re.search(r"(?:jdk|jre|java)-?(\d+)", tag)):
                runtime.append(_Hit("java", m[1], line, ))
    topology, _diagrams = build_runtime_topology(root)
    rank = {"kubernetes": 0, "helm": 0, "aspire": 0, "compose": 1, "aspire-local": 1}
    declared: dict[str, tuple[int, list[_Hit]]] = {}
    for w in topology.workloads if topology else ():
        if _ASIDE.search(PurePosixPath(w.evidence.rsplit(":", 1)[0]).parent.as_posix()):
            continue
        for image in w.images:
            found = image_product(_resolver()(image))
            if found is None or found[0] in ("java", "dotnet", "dotnetfx", "nodejs", "python") or found[0] in _JAVA:
                continue
            best = declared.get(found[0])
            hit = _Hit(found[0], found[1], w.evidence, "version de Docker Compose" if w.platform == "compose" else "")
            if best is None or rank[w.platform] < best[0]:
                declared[found[0]] = (rank[w.platform], [hit])
            elif rank[w.platform] == best[0]:
                best[1].append(hit)
    hits = _with_java(repo.hits, runtime)
    # Node.js et Python ne comptent que s'ils exécutent l'application, pas comme outils de construction.
    for product, files in (("nodejs", (".nvmrc", ".node-version")), ("python", (".python-version",))):
        mine = [h for h in runtime if h.product == product]
        if product == "nodejs" and not server and built & {"java", "dotnet", "dotnetfx"}:
            mine = []
        if not mine and product == "nodejs" and server:
            for rel, text in repo.files.items():
                if PurePosixPath(rel).name in files and _is_version(text):
                    mine.append(_Hit(product, text.strip().lstrip("v"), f"{rel}:1"))
                elif PurePosixPath(rel).name == "package.json" and (m := re.search(r'"engines"\s*:\s*\{[^}]*?"node"\s*:\s*"([^"]+)"', text)):
                    mine.append(_Hit(product, m[1], f"{rel}:{text.count(chr(10), 0, m.start(1)) + 1}"))
        hits += mine
    hits += [h for h in runtime if h.product in ("dotnet", "dotnetfx") and h.product not in built] + [h for h in runtime if h.product in ("tomcat", "keycloak")]
    for _rank, rows in declared.values():
        hits += rows
    present = {h.product for h in hits}
    same = {"redis": "valkey", "elasticsearch": "opensearch"}
    for product in dict.fromkeys(p for _rx, p in _DRIVERS):
        if product in present or same.get(product) in present:
            continue
        if where := _driver(repo.files, product):
            hits.append(_Hit(product, UNSPECIFIED, where))
    return hits


def _driver(files: dict[str, str], product: str) -> str | None:
    patterns = [rx for rx, p in _DRIVERS if p == product]
    for rel, text in files.items():
        name = PurePosixPath(rel).name
        if name == "pom.xml":  # ``groupId:artifactId`` recomposé, portée de test écartée
            for m in re.finditer(r"<dependency>(.*?)</dependency>", _blank_comments(text), re.S):
                group, art = (re.search(rf"<{t}>\s*([^<\s]+)", m[1]) for t in ("groupId", "artifactId"))
                if group and art and not re.search(r"<scope>\s*test", m[1]) and any(rx.search(f"{group[1]}:{art[1]}") for rx in patterns):
                    return f"{rel}:{text.count(chr(10), 0, m.start(1) + art.start(1)) + 1}"
        elif name == "package.json" or name.endswith((".gradle", ".gradle.kts", ".csproj", ".fsproj", ".vbproj")):
            if name.endswith("proj") and "Microsoft.NET.Test.Sdk" in text:
                continue
            for i, line in enumerate(text.splitlines(), 1):
                if not re.match(r"\s*(?://|test|\"?test|integrationTest)", line) and any(rx.search(line) for rx in patterns):
                    return f"{rel}:{i}"
    return None


def _main(hits: list[_Hit], chosen: _Hit) -> list[_Hit]:
    """La version principale ; les autres versions visées par des modules sont citées en note."""
    others: dict[str, list[_Hit]] = {}
    for h in hits:
        if h.version != chosen.version:
            others.setdefault(h.version, []).append(h)
    if others:
        ranked = sorted(others.items(), key=lambda o: -len(o[1]))
        chosen.note = "des modules visent aussi " + ", ".join(
            f"{v} ({len(rows)}, `{rows[0].evidence}`)" for v, rows in ranked[:4]) + (f" et {len(ranked) - 4} autres versions" if len(ranked) > 4 else "")
    return [chosen]


def _main_dotnet(hits: list[_Hit]) -> list[_Hit]:
    out = [h for h in hits if h.product not in ("dotnet", "dotnetfx")]
    for product in ("dotnet", "dotnetfx"):
        if mine := [h for h in hits if h.product == product]:
            common = next((h for h in mine if ".props:" in h.evidence), None)
            top = common.version if common else max(dict.fromkeys(h.version for h in mine), key=lambda v: sum(h.version == v for h in mine))
            out += _main(mine, next(h for h in mine if h.version == top))
    return out


def _with_java(built: list[_Hit], runtime: list[_Hit]) -> list[_Hit]:
    """Java réellement exécuté (image) ; à défaut, version visée par la compilation."""
    others = _main_dotnet([h for h in built if h.product != "java"])
    source = [_Hit("java", major, h.evidence) for h in built if h.product == "java" and (major := java_major(h.version))]
    images = [_Hit(h.product, java_major(h.version) or FLOATING, h.evidence) for h in runtime if h.product == "java" or h.product in _JAVA]
    images = [h for h in images if h.version != FLOATING]
    if not images or not source:
        return [*(_main(source, min(source, key=lambda h: h.evidence.count("/"))) if source else images), *others]
    chosen = min(source, key=lambda h: h.evidence.count("/"))
    target, where = chosen.version, chosen.evidence
    for h in images:
        if h.version != target:
            h.note = f"code compilé pour Java {target} (`{where}`)"
    return [*images, *others]


def build_support_table(root: Path, extra_excludes: Sequence[str] = ()) -> list[dict[str, Any]]:
    """Une ligne par composant principal et par version suivie séparément."""
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    counts: dict[tuple[str, str], dict[str, int]] = {}
    for h in _collect(root.resolve(), extra_excludes):
        product = JAVA_DEFAULT if h.product == "java" else h.product
        found = None if h.version in (UNSPECIFIED, FLOATING) else find_cycle(product, h.version)
        key = (h.product, found[0] if found else h.version)
        votes = counts.setdefault(key, {})
        votes[h.version] = votes.get(h.version, 0) + 1
        row = merged.get(key)
        if row is None:
            merged[key] = {"product": product, "generic_java": h.product == "java", "version": h.version, "cycle": found[0] if found else None,
                           "evidence": h.evidence, "note": h.note, "count": 1}
        else:
            row["count"] += 1
            ui = h.product in _UI  # note propre à un manifeste : elle suit la version et la preuve retenues
            row["note"] = row["note"] if ui else row["note"] or h.note
            if votes[h.version] > votes[row["version"]]:
                row["version"], row["evidence"] = h.version, h.evidence
                row["note"] = h.note if ui else row["note"]
    rows = list(merged.values())
    # Un produit dont la version est lue quelque part n'est pas aussi « non figé ».
    known = {r["product"] for r in rows if r["version"] not in (UNSPECIFIED, FLOATING)}
    rows = [r for r in rows if r["product"] not in known or r["version"] not in (UNSPECIFIED, FLOATING)]
    rows.sort(key=lambda r: (_ORDER.index(r["product"]), -r["count"], r["version"]))
    return rows


def collect_support_table(source_path: str | Path, ref: str | None = None, extra_excludes: Sequence[str] = ()) -> list[dict[str, Any]]:
    """``build_support_table`` pour un chemin, une URL Git ou une révision."""
    desc = resolve_source(source_path, ref=ref, extra_excludes=extra_excludes)
    isolated = desc.kind == SourceKind.GIT_REMOTE or ref is not None and desc.kind == SourceKind.GIT_LOCAL
    with IsolatedWorkspace(desc, extra_excludes=extra_excludes) if isolated else nullcontext(Path(str(desc.resolved_root))) as root:
        return build_support_table(Path(root), extra_excludes)


# --- Présentation -----------------------------------------------------------------------------------------------

SUPPORT_HEADERS = ("Composant", "Version", "LTS", "Fin de support", "Support étendu", "Source")


def _when(value: str | None, today: date, none: str) -> str:
    if value is None:
        return "–"
    if value == "none":
        return none
    if value == "past":
        return "dépassée"
    days = (date.fromisoformat(value) - today).days
    return value + (" (dépassée)" if days < 0 else f" (dans {days} jour{'s' if days > 1 else ''})" if days <= APPROACHING_DAYS else "")


def support_name(row: dict[str, Any]) -> str:
    if row["product"] in COMMERCIAL:
        return COMMERCIAL[row["product"]][0]
    name = PRODUCTS[row["product"]]["name"]
    return "Java" if row["generic_java"] else f"Java ({name})" if row["product"] in _JAVA else name


def support_rows(table: Iterable[dict[str, Any]], today: date | None = None) -> list[list[str]]:
    """Cellules Markdown, dans l'ordre de ``SUPPORT_HEADERS``."""
    now = today or date.today()
    out = []
    for r in table:
        info = PRODUCTS.get(r["product"]) or {"cycles": {}}
        name = support_name(r)
        version = r["version"] + (" (minimum déclaré)" if r["version"].startswith(">") else "")
        cycle = info["cycles"].get(r["cycle"]) if r["cycle"] else None
        if cycle is None:
            major = re.match(r"\d+", r["version"])
            blank = ("selon le contrat" if r["product"] in COMMERCIAL else "–" if r["version"] in (UNSPECIFIED, FLOATING) else "selon la version mineure"
                     if major and any(c.startswith(f"{major[0]}.") for c in info["cycles"]) and re.fullmatch(r"\d+", r["version"]) else "absente du catalogue")
            out.append([f"**{name}**", version, "–", blank, "–", f"`{r['evidence']}`"])
            continue
        s = support_of(r["product"], cycle, now)
        lts = f"dès le {s['lts_from']}" if s["lts_from"] else "–" if s["lts"] is None else "oui" if s["lts"] else "non"
        by = info.get("extended_by")
        extended = _when(s["extended"], now, "sans date annoncée")
        if s["extended"] and by:
            extended += f", {by}"
        out.append([f"**{name}**", version, lts, _when(s["end"], now, "aucune date annoncée"), extended, f"`{r['evidence']}`"])
    return out


def support_notes(table: Sequence[dict[str, Any]], today: date | None = None) -> list[str]:
    """Ce qu'il faut savoir pour lire les dates du tableau."""
    now = today or date.today()
    notes = []
    generic = [r for r in table if r["generic_java"] and r["cycle"]]
    if generic:
        oracle = []
        for r in generic:
            if cycle := PRODUCTS["oracle-jdk"]["cycles"].get(r["cycle"]):
                s = support_of("oracle-jdk", cycle, now)
                oracle.append(f"Oracle JDK {r['cycle']} : {_when(s['end'], now, 'aucune date')}"
                              + (f", étendu jusqu'au {_when(s['extended'], now, '')}" if s["extended"] else ""))
        notes.append("Java : la distribution n'est pas identifiée, et les dates en dépendent. Celle du tableau est la date d'Eclipse Temurin."
                     + (f" {' ; '.join(oracle)}." if oracle else ""))
    if any(r["product"] in _JAVA and r["cycle"] == "8" for r in table):
        notes.append("Java 8 : l'audit le classe hors support (STD-034), même si des éditeurs le maintiennent.")
    names = {r["product"]: support_name(r) for r in table}
    notes += [f"{support_name(r)} {r['version']} : {r['note']}." for r in table if r["note"] and r["note"] != "version de Docker Compose"]
    compose = list(dict.fromkeys(names[r["product"]] for r in table if r["note"] == "version de Docker Compose"
                                 and r["version"] not in (UNSPECIFIED, FLOATING)))
    if compose:
        notes.append(f"{', '.join(compose)} : version lue dans Docker Compose, à confirmer pour la production.")
    if missing := list(dict.fromkeys(names[r["product"]] for r in table if r["version"] in (UNSPECIFIED, FLOATING))):
        notes.append(f"{', '.join(missing)} : le dépôt ne fixe pas la version, à demander à l'exploitation.")
    notes.append(f"LTS : « – » quand l'éditeur n'a pas de version à support long. Dates : endoflife.date, relevé du {EOL_CATALOG_DATE}.")
    return notes


def support_markdown(table: Sequence[dict[str, Any]], today: date | None = None) -> list[str]:
    """Tableau et notes en Markdown ; vide si aucun composant principal n'a été lu."""
    if not table:
        return []

    def cell(text: str) -> str:
        return re.sub(r"\s+", " ", text).replace("|", "\\|").strip()

    return ["| " + " | ".join(SUPPORT_HEADERS) + " |", "|" + "---|" * len(SUPPORT_HEADERS),
            *("| " + " | ".join(cell(c) for c in row) + " |" for row in support_rows(table, today)), "",
            *(f"- {n}" for n in support_notes(table, today)), ""]


__all__ = ["JAVA_PRODUCTS", "SUPPORT_HEADERS", "build_support_table", "collect_support_table", "image_product", "support_markdown", "support_name", "support_notes", "support_rows"]
