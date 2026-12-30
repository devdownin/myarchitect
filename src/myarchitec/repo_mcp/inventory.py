"""Inventaire technique lecture seule d'un dépôt Git ou d'un dossier local (Java, .NET)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from contextlib import nullcontext
import json
from pathlib import Path
import re
import subprocess
from typing import Any
import xml.etree.ElementTree as ET

from myarchitec.common.exclusions import is_excluded, iter_audit_files
from myarchitec.common.models import SourceKind
from myarchitec.common.workspace import IsolatedWorkspace, resolve_source

from .eol import evaluate_eol_status
from .frontend import scan_frontend
from .stack_evidence import stack_text

LANGUAGE_BY_EXT: dict[str, str] = {
    ".java": "Java",
    ".kt": "Kotlin",
    ".kts": "Kotlin",
    ".cs": "C#",
    ".fs": "F#",
    ".vb": "VB.NET",
    ".py": "Python",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".go": "Go",
    ".php": "PHP",
    ".rb": "Ruby",
    ".rs": "Rust",
    ".scala": "Scala",
    ".swift": "Swift",
    ".dart": "Dart",
    ".c": "C/C++",
    ".h": "C/C++",
    ".cc": "C/C++",
    ".cpp": "C/C++",
    ".hpp": "C/C++",
    ".cbl": "COBOL",
    ".cob": "COBOL",
    ".cpy": "COBOL",
    ".sql": "SQL",
    ".xml": "XML",
    ".yml": "YAML",
    ".yaml": "YAML",
    ".json": "JSON",
    ".properties": "Properties",
    ".md": "Markdown",
    ".sh": "Shell",
    ".ps1": "PowerShell",
    ".fmb": "Oracle Forms",
    ".mmb": "Oracle Forms",
    ".pll": "Oracle Forms",
    ".rdf": "Oracle Forms",
    ".fmt": "Oracle Forms",
    ".pks": "PL/SQL",
    ".pkb": "PL/SQL",
    ".pls": "PL/SQL",
    ".plb": "PL/SQL",
    ".dsx": "IBM DataStage",
    ".isx": "IBM DataStage",
}

SOURCE_CODE_EXTENSIONS = frozenset(
    {".java", ".kt", ".cs", ".fs", ".vb", ".py", ".ts", ".tsx", ".js", ".jsx", ".go"}
)

FRAMEWORK_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    ("Spring Boot", "java", re.compile(r"spring-boot-starter", re.I)),
    ("Spring Cloud", "java", re.compile(r"spring-cloud", re.I)),
    ("Spring Kafka", "java", re.compile(r"spring-kafka", re.I)),
    ("Spring Data JPA", "java", re.compile(r"spring-boot-starter-data-jpa|spring-data-jpa", re.I)),
    ("NHibernate", "dotnet", re.compile(r"\bnhibernate\b", re.I)),
    ("Hibernate", "java", re.compile(r"(?<!n)\bhibernate\b", re.I)),
    ("Flyway", "java", re.compile(r"flyway", re.I)),
    ("Liquibase", "java", re.compile(r"liquibase", re.I)),
    ("Resilience4j", "java", re.compile(r"resilience4j", re.I)),
    ("Micrometer", "java", re.compile(r"micrometer", re.I)),
    ("OpenTelemetry", "multi", re.compile(r"opentelemetry", re.I)),
    ("ASP.NET Core", "dotnet", re.compile(r"Microsoft\.NET\.Sdk\.Web|Microsoft\.AspNetCore", re.I)),
    ("Entity Framework Core", "dotnet", re.compile(r"Microsoft\.EntityFrameworkCore", re.I)),
    (".NET MAUI", "dotnet", re.compile(r"<UseMaui>\s*true", re.I)),
    ("Confluent.Kafka", "dotnet", re.compile(r"Confluent\.Kafka", re.I)),
    ("MassTransit", "dotnet", re.compile(r"MassTransit", re.I)),
    ("Polly", "dotnet", re.compile(r"\bPolly\b", re.I)),
    ("Serilog", "dotnet", re.compile(r"\bSerilog\b", re.I)),
    ("React", "frontend", re.compile(r'"react"\s*:', re.I)),
    ("Vue", "frontend", re.compile(r'"vue"\s*:', re.I)),
    ("Spring Batch", "java", re.compile(r"spring-boot-starter-batch|spring-batch", re.I)),
    ("Quartz", "java", re.compile(r"\bquartz\b", re.I)),
    ("Oracle Forms", "legacy", re.compile(r"oracle\.forms|frmservlet|webutil", re.I)),
    ("IBM DataStage", "legacy", re.compile(r"\b(?:datastage|dsjob)\b", re.I)),
]

DATASTORE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("PostgreSQL", re.compile(r"postgresql|npgsql|jdbc:postgresql|\bpsycopg|\basyncpg\b", re.I)),
    ("MySQL", re.compile(r"mysql-connector|pomelo\.entityframeworkcore\.mysql|jdbc:mysql|\bpymysql\b|\bmysqlclient\b", re.I)),
    ("Oracle", re.compile(r"ojdbc|oracle\.entityframeworkcore|jdbc:oracle", re.I)),
    ("SQL Server", re.compile(r"mssql-jdbc|sqlserver|Microsoft\.Data\.SqlClient", re.I)),
    ("MongoDB", re.compile(r"mongodb|spring-boot-starter-data-mongodb|MongoDB\.Driver|\bpymongo\b", re.I)),
    ("Redis", re.compile(r"(?<![a-z])(?:redis(?!cover|trib)|lettuce|jedis)", re.I)),
    ("Elasticsearch", re.compile(r"elasticsearch|opensearch", re.I)),
    ("H2", re.compile(r"com\.h2database|jdbc:h2", re.I)),
]

BROKER_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Kafka", re.compile(r"kafka|spring-kafka|Confluent\.Kafka", re.I)),
    ("RabbitMQ", re.compile(r"rabbitmq|spring-rabbit|RabbitMQ\.Client|amqp", re.I)),
    ("Azure Service Bus", re.compile(r"Azure\.Messaging\.ServiceBus|azure-servicebus", re.I)),
    ("ActiveMQ", re.compile(r"activemq|artemis", re.I)),
]

QUALITY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("JUnit", re.compile(r"junit|org\.junit", re.I)),
    ("Testcontainers", re.compile(r"testcontainers", re.I)),
    ("ArchUnit", re.compile(r"archunit", re.I)),
    ("xUnit", re.compile(r"\bxunit\b", re.I)),
    ("NUnit", re.compile(r"\bnunit\b", re.I)),
    ("MSTest", re.compile(r"MSTest", re.I)),
    ("NetArchTest", re.compile(r"NetArchTest", re.I)),
    ("ArchUnitNET", re.compile(r"ArchUnitNET", re.I)),
]


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _find_child_text(elem: ET.Element, name: str) -> str | None:
    for child in elem:
        if _local_tag(child.tag) == name and child.text:
            return child.text.strip()
    return None


def _find_child(elem: ET.Element, name: str) -> ET.Element | None:
    for child in elem:
        if _local_tag(child.tag) == name:
            return child
    return None


def _resolve_props(value: str | None, props: dict[str, str]) -> str | None:
    if not value:
        return value
    return re.sub(r"\$\{([^}]+)\}", lambda m: props.get(m.group(1), m.group(0)), value)


def _parse_pom_xml(path: Path, rel_posix: str) -> dict[str, Any]:
    try:
        root = ET.fromstring(path.read_text(encoding="utf-8", errors="replace"))
    except ET.ParseError as exc:
        return {"path": rel_posix, "type": "maven", "parse_error": str(exc)}

    props: dict[str, str] = {}
    props_el = _find_child(root, "properties")
    if props_el is not None:
        for child in props_el:
            if child.text:
                props[_local_tag(child.tag)] = child.text.strip()

    parent_el = _find_child(root, "parent")
    parent_info: dict[str, str | None] | None = None
    if parent_el is not None:
        parent_info = {
            "group_id": _find_child_text(parent_el, "groupId"),
            "artifact_id": _find_child_text(parent_el, "artifactId"),
            "version": _find_child_text(parent_el, "version"),
        }

    group_id = _find_child_text(root, "groupId") or (
        parent_info["group_id"] if parent_info else None
    )
    artifact_id = _find_child_text(root, "artifactId") or path.parent.name
    version = _find_child_text(root, "version") or (
        parent_info["version"] if parent_info else None
    )

    modules: list[str] = []
    modules_el = _find_child(root, "modules")
    if modules_el is not None:
        for child in modules_el:
            if _local_tag(child.tag) == "module" and child.text:
                modules.append(child.text.strip())

    deps: list[dict[str, str | None]] = []
    deps_el = _find_child(root, "dependencies")
    if deps_el is not None:
        for dep in deps_el:
            if _local_tag(dep.tag) != "dependency":
                continue
            deps.append(
                {
                    "group_id": _find_child_text(dep, "groupId"),
                    "artifact_id": _find_child_text(dep, "artifactId"),
                    "version": _resolve_props(_find_child_text(dep, "version"), props),
                    "scope": _find_child_text(dep, "scope"),
                }
            )

    java_version = (
        props.get("java.version")
        or props.get("maven.compiler.release")
        or props.get("maven.compiler.target")
        or props.get("maven.compiler.source")
    )

    return {
        "path": rel_posix,
        "type": "maven",
        "name": artifact_id,
        "group_id": group_id,
        "artifact_id": artifact_id,
        "version": version,
        "java_version": java_version,
        "parent": parent_info,
        "submodules": modules,
        "dependencies": deps,
    }


def _parse_gradle_file(path: Path, rel_posix: str) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace")
    deps: list[dict[str, str | None]] = []
    for match in re.finditer(
        r"""(?:implementation|api|compileOnly|runtimeOnly|testImplementation)\s*\(?\s*["']([^:"']+):([^:"']+)(?::([^"']+))?["']""",
        text,
    ):
        deps.append(
            {
                "group_id": match.group(1),
                "artifact_id": match.group(2),
                "version": match.group(3),
                "scope": None,
            }
        )

    boot_match = re.search(
        r"""id\s*\(?\s*["']org\.springframework\.boot["']\s*\)?\s*version\s*["']([^"']+)["']""",
        text,
    )
    java_match = re.search(
        r"""JavaLanguageVersion\.of\(\s*(\d+)\s*\)|sourceCompatibility\s*=\s*['"]?([0-9.]+)['"]?""",
        text,
    )
    java_ver = (java_match.group(1) or java_match.group(2)) if java_match else None

    return {
        "path": rel_posix,
        "type": "gradle",
        "name": path.parent.name,
        "java_version": java_ver,
        "spring_boot_version": boot_match.group(1) if boot_match else None,
        "dependencies": deps,
    }


def _parse_settings_gradle(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    modules: list[str] = []
    for match in re.finditer(r"""include\s*\(?\s*([^)\n]+)\)?""", text):
        raw = match.group(1)
        for item in re.findall(r"""["']:?([^"']+)["']""", raw):
            modules.append(item.lstrip(":"))
    return modules


def _parse_sln(path: Path, rel_posix: str) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace")
    projects: list[dict[str, str]] = []
    for match in re.finditer(
        r"""Project\([^)]*\)\s*=\s*"([^"]+)"\s*,\s*"([^"]+\.(?:csproj|fsproj|vbproj))"\s*,""",
        text,
    ):
        projects.append({"name": match.group(1), "path": match.group(2).replace("\\", "/")})
    return {"path": rel_posix, "name": path.stem, "projects": projects}


def _parse_directory_packages_props(path: Path) -> dict[str, str]:
    versions: dict[str, str] = {}
    try:
        root = ET.fromstring(path.read_text(encoding="utf-8", errors="replace"))
    except ET.ParseError:
        return versions
    for elem in root.iter():
        if _local_tag(elem.tag) == "PackageVersion":
            inc = elem.attrib.get("Include")
            ver = elem.attrib.get("Version")
            if inc and ver:
                versions[inc] = ver
    return versions


def _parse_csproj(
    path: Path,
    rel_posix: str,
    central_versions: dict[str, str],
) -> dict[str, Any]:
    try:
        root = ET.fromstring(path.read_text(encoding="utf-8", errors="replace"))
    except ET.ParseError as exc:
        return {"path": rel_posix, "type": "dotnet", "name": path.stem, "parse_error": str(exc)}

    sdk = root.attrib.get("Sdk")
    target_frameworks: list[str] = []
    project_refs: list[str] = []
    package_refs: list[dict[str, str | None]] = []

    for elem in root.iter():
        tag = _local_tag(elem.tag)
        if tag in ("TargetFramework", "TargetFrameworks") and elem.text:
            target_frameworks.extend(
                [tf.strip() for tf in elem.text.split(";") if tf.strip()]
            )
        elif tag == "ProjectReference":
            inc = elem.attrib.get("Include")
            if inc:
                project_refs.append(inc.replace("\\", "/"))
        elif tag == "PackageReference":
            inc = elem.attrib.get("Include")
            if inc:
                ver = elem.attrib.get("Version") or central_versions.get(inc)
                package_refs.append({"name": inc, "version": ver})

    return {
        "path": rel_posix,
        "type": "dotnet",
        "name": path.stem,
        "sdk": sdk,
        "target_frameworks": target_frameworks,
        "project_references": project_refs,
        "package_references": package_refs,
    }


def _parse_package_json(path: Path, rel_posix: str) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None

    deps_raw = payload.get("dependencies") if isinstance(payload.get("dependencies"), dict) else {}
    dev_deps_raw = payload.get("devDependencies") if isinstance(payload.get("devDependencies"), dict) else {}
    all_deps: dict[str, str] = {}
    for k, v in {**deps_raw, **dev_deps_raw}.items():
        if isinstance(k, str) and isinstance(v, str):
            all_deps[k] = v

    engines = payload.get("engines") if isinstance(payload.get("engines"), dict) else {}
    node_engine = str(engines.get("node") or "").strip() or None
    angular_version = str(all_deps.get("@angular/core") or "").strip() or None
    dep_list = [{"name": k, "version": v} for k, v in sorted(all_deps.items())]

    return {
        "path": rel_posix,
        "type": "node",
        "name": str(payload.get("name") or path.parent.name or path.stem),
        "node_engine": node_engine,
        "angular_version": angular_version,
        "dependencies": dep_list,
    }


def _collect_git_hotspots(
    git_root: Path,
    extra_excludes: Sequence[str],
    max_hotspots: int,
) -> list[dict[str, Any]]:
    proc = subprocess.run(
        ["git", "log", "--relative", "--format=", "--name-only", "-n", "500"],
        cwd=git_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        return []
    counter: Counter[str] = Counter()
    for line in proc.stdout.splitlines():
        rel = line.strip().replace("\\", "/")
        if not rel or is_excluded(rel, extra_excludes):
            continue
        if (git_root / rel).is_file():
            counter[rel] += 1
    return [
        {"path": path, "commit_touches": count}
        for path, count in counter.most_common(max_hotspots)
    ]


def _inspect_root(
    root: Path,
    source_dict: dict[str, Any],
    extra_excludes: Sequence[str],
    include_git_hotspots: bool,
    max_hotspots: int,
) -> dict[str, Any]:
    files = list(iter_audit_files(root, extra_excludes=extra_excludes))

    lang_counts: Counter[str] = Counter()
    lang_lines: Counter[str] = Counter()
    source_file_sizes: list[tuple[int, str]] = []
    test_files: list[str] = []
    config_files: list[str] = []
    deployment_files: list[dict[str, str]] = []
    ci_cd_files: list[dict[str, str]] = []
    contract_files: list[dict[str, str]] = []

    pom_files: list[tuple[Path, str]] = []
    gradle_files: list[tuple[Path, str]] = []
    settings_gradle_modules: list[str] = []
    sln_files: list[tuple[Path, str]] = []
    csproj_files: list[tuple[Path, str]] = []
    package_json_files: list[tuple[Path, str]] = []
    central_package_versions: dict[str, str] = {}
    legacy_components: list[dict[str, str]] = []
    seen_legacy: set[tuple[str, str]] = set()

    def _add_legacy(tech: str, path_rel: str, kind: str) -> None:
        key = (tech, path_rel)
        if key not in seen_legacy:
            seen_legacy.add(key)
            legacy_components.append({"technology": tech, "path": path_rel, "kind": kind})

    detected_frameworks: dict[str, set[str]] = {}
    detected_datastores: dict[str, set[str]] = {}
    detected_brokers: dict[str, set[str]] = {}
    detected_quality: dict[str, set[str]] = {}

    def _add_hit(bucket: dict[str, set[str]], name: str, rel_posix: str) -> None:
        bucket.setdefault(name, set()).add(rel_posix)

    for path in files:
        rel_posix = path.relative_to(root).as_posix()
        name_lower = path.name.lower()
        suffix = path.suffix.lower()

        if name_lower == "dockerfile" or name_lower.startswith("dockerfile."):
            lang = "Dockerfile"
        else:
            lang = LANGUAGE_BY_EXT.get(suffix, "Other")

        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        line_count = text.count("\n") + (1 if text and not text.endswith("\n") else 0)

        lang_counts[lang] += 1
        lang_lines[lang] += line_count

        if suffix in SOURCE_CODE_EXTENSIONS:
            source_file_sizes.append((line_count, rel_posix))
            stem_lower = path.stem.lower()
            parts_lower = [p.lower() for p in path.relative_to(root).parts]
            if (
                stem_lower.endswith(("test", "tests", "it", "spec"))
                or "test" in parts_lower
                or "tests" in parts_lower
            ):
                test_files.append(rel_posix)

        if name_lower == "pom.xml":
            pom_files.append((path, rel_posix))
        elif name_lower in ("build.gradle", "build.gradle.kts"):
            gradle_files.append((path, rel_posix))
        elif name_lower in ("settings.gradle", "settings.gradle.kts"):
            settings_gradle_modules.extend(_parse_settings_gradle(path))
        elif suffix == ".sln":
            sln_files.append((path, rel_posix))
        elif suffix in (".csproj", ".fsproj"):
            csproj_files.append((path, rel_posix))
        elif name_lower == "directory.packages.props":
            central_package_versions.update(_parse_directory_packages_props(path))
        elif name_lower == "package.json":
            package_json_files.append((path, rel_posix))

        # Composants legacy explicites par extension ou descripteur
        if suffix in (".fmb", ".mmb", ".pll", ".rdf", ".fmt"):
            _add_legacy("Oracle Forms", rel_posix, "artifact")
        elif suffix in (".dsx", ".isx"):
            _add_legacy("IBM DataStage", rel_posix, "etl_export")
        elif name_lower == "struts-config.xml":
            _add_legacy("Apache Struts", rel_posix, "descriptor")
        elif name_lower == "faces-config.xml":
            _add_legacy("JSF", rel_posix, "descriptor")
        elif suffix == ".aspx":
            _add_legacy("ASP.NET WebForms", rel_posix, "webform")
        elif suffix in (".cbl", ".cob"):
            _add_legacy("COBOL", rel_posix, "source")
        elif suffix in (".frm", ".vbp"):
            _add_legacy("Visual Basic 6", rel_posix, "source")

        # Configs
        if re.match(r"^(application|bootstrap|appsettings).*?\.(yml|yaml|properties|json)$", name_lower):
            config_files.append(rel_posix)

        # Déploiement & K8s
        if name_lower == "dockerfile" or name_lower.startswith("dockerfile."):
            deployment_files.append({"kind": "dockerfile", "path": rel_posix})
        elif re.fullmatch(r"(?:docker-)?compose(?:[.-][\w.-]+)?\.ya?ml", name_lower):
            deployment_files.append({"kind": "docker_compose", "path": rel_posix})
        elif name_lower == "chart.yaml":
            deployment_files.append({"kind": "helm_chart", "path": rel_posix})
        elif suffix in (".yml", ".yaml") and ("apiVersion:" in text and "kind:" in text):
            deployment_files.append({"kind": "kubernetes_manifest", "path": rel_posix})

        # CI/CD
        if rel_posix.startswith(".github/workflows/") and suffix in (".yml", ".yaml"):
            ci_cd_files.append({"kind": "github_actions", "path": rel_posix})
        elif name_lower == ".gitlab-ci.yml":
            ci_cd_files.append({"kind": "gitlab_ci", "path": rel_posix})
        elif name_lower == "azure-pipelines.yml":
            ci_cd_files.append({"kind": "azure_pipelines", "path": rel_posix})
        elif name_lower == "jenkinsfile":
            ci_cd_files.append({"kind": "jenkins", "path": rel_posix})

        # Contrats API / événements
        if suffix == ".proto":
            contract_files.append({"kind": "protobuf", "path": rel_posix})
        elif suffix == ".avsc":
            contract_files.append({"kind": "avro", "path": rel_posix})
        elif suffix in (".yml", ".yaml", ".json") and (
            "openapi:" in text or '"openapi"' in text or "swagger:" in text
        ):
            contract_files.append({"kind": "openapi", "path": rel_posix})
        elif suffix in (".yml", ".yaml", ".json") and ("asyncapi:" in text or '"asyncapi"' in text):
            contract_files.append({"kind": "asyncapi", "path": rel_posix})

        # Détection frameworks / datastores / brokers / outils qualité sur manifests & configs
        if suffix in (".xml", ".gradle", ".kts", ".csproj", ".props", ".yml", ".yaml", ".properties", ".json"):
            used = stack_text(rel_posix, text)
            for fw_name, _, pat in FRAMEWORK_PATTERNS:
                if pat.search(used):
                    _add_hit(detected_frameworks, fw_name, rel_posix)
            for ds_name, pat in DATASTORE_PATTERNS:
                if pat.search(used):
                    _add_hit(detected_datastores, ds_name, rel_posix)
            for br_name, pat in BROKER_PATTERNS:
                if pat.search(used):
                    _add_hit(detected_brokers, br_name, rel_posix)
            for q_name, pat in QUALITY_PATTERNS:
                if pat.search(text):
                    _add_hit(detected_quality, q_name, rel_posix)

    maven_modules = [_parse_pom_xml(p, rel) for p, rel in pom_files]
    gradle_modules = [_parse_gradle_file(p, rel) for p, rel in gradle_files]
    solutions = [_parse_sln(p, rel) for p, rel in sln_files]
    dotnet_projects = [_parse_csproj(p, rel, central_package_versions) for p, rel in csproj_files]
    node_modules = [
        parsed
        for p, rel in package_json_files
        if (parsed := _parse_package_json(p, rel)) is not None
    ]

    front = scan_frontend(root, extra_excludes, files)
    libraries = front.libraries()
    for nmod in node_modules:  # version installée, si un fichier de verrouillage la donne
        installed = next((h["version"] for h in libraries if h["path"] == nmod["path"] and h["product"] == "angular"), None)
        nmod["angular_version"] = installed or nmod["angular_version"]

    for rel_hit in detected_frameworks.get("Oracle Forms", ()):
        _add_legacy("Oracle Forms", rel_hit, "reference")
    for rel_hit in detected_frameworks.get("IBM DataStage", ()):
        _add_legacy("IBM DataStage", rel_hit, "reference")

    source_file_sizes.sort(key=lambda item: (-item[0], item[1]))
    largest_files = [
        {"path": rel, "lines": cnt} for cnt, rel in source_file_sizes[:max_hotspots]
    ]

    total_source_files = len(source_file_sizes)
    hotspots: list[dict[str, Any]] = []
    if include_git_hotspots and source_dict.get("kind") in (
        SourceKind.GIT_LOCAL.value,
        SourceKind.GIT_REMOTE.value,
    ):
        hotspots = _collect_git_hotspots(root, extra_excludes, max_hotspots)

    languages = [
        {"name": lang, "files": cnt, "lines": lang_lines[lang]}
        for lang, cnt in lang_counts.most_common()
        if lang != "Other"
    ]

    external_deps: list[dict[str, Any]] = []
    for mod in maven_modules:
        for dep in mod.get("dependencies", []):
            external_deps.append({"ecosystem": "maven", "module": mod.get("name"), **dep})
    for mod in gradle_modules:
        for dep in mod.get("dependencies", []):
            external_deps.append({"ecosystem": "gradle", "module": mod.get("name"), **dep})
    for proj in dotnet_projects:
        for pkg in proj.get("package_references", []):
            external_deps.append({"ecosystem": "nuget", "module": proj.get("name"), **pkg})
    for nmod in node_modules:
        for pkg in nmod.get("dependencies", []):
            external_deps.append({"ecosystem": "npm", "module": nmod.get("name"), **pkg})

    payload = {
        "source": source_dict,
        "summary_counts": {
            "total_files": len(files),
            "total_source_files": total_source_files,
            "test_files": len(test_files),
            "test_ratio": round(len(test_files) / total_source_files, 3)
            if total_source_files
            else 0.0,
            "sampling_recommended": total_source_files > 2000,
        },
        "languages": languages,
        "modules": {
            "maven": maven_modules,
            "gradle": gradle_modules,
            "gradle_settings_subprojects": sorted(set(settings_gradle_modules)),
            "dotnet_solutions": solutions,
            "dotnet_projects": dotnet_projects,
            "node": node_modules,
        },
        "legacy_components": sorted(legacy_components, key=lambda x: (x["technology"], x["path"])),
        "frameworks": sorted(
            [{"name": k, "evidence_files": sorted(v)} for k, v in detected_frameworks.items()] + front.frameworks(),
            key=lambda f: f["name"],
        ),
        "frontend_libraries": libraries,
        "commercial_components": front.commercial(),
        "datastores": [
            {"name": k, "evidence_files": sorted(v)}
            for k, v in sorted(detected_datastores.items())
        ],
        "brokers": [
            {"name": k, "evidence_files": sorted(v)}
            for k, v in sorted(detected_brokers.items())
        ],
        "quality_tooling": [
            {"name": k, "evidence_files": sorted(v)}
            for k, v in sorted(detected_quality.items())
        ],
        "dependencies": external_deps,
        "config_files": config_files,
        "deployment": deployment_files,
        "ci_cd": ci_cd_files,
        "contracts": contract_files,
        "largest_source_files": largest_files,
        "git_hotspots": hotspots,
    }
    payload["eol_assessment"] = evaluate_eol_status(payload)
    return payload


def collect_repository_inventory(
    source_path: str | Path,
    ref: str | None = None,
    extra_excludes: Sequence[str] = (),
    include_git_hotspots: bool = True,
    max_hotspots: int = 10,
) -> dict[str, Any]:
    """Inventorie en lecture seule les langages, modules, dépendances et configs d'une source."""
    descriptor = resolve_source(source_path, ref=ref, extra_excludes=extra_excludes)
    source_dict = descriptor.model_dump(mode="json")

    use_isolated = descriptor.kind == SourceKind.GIT_REMOTE or (
        ref is not None and descriptor.kind == SourceKind.GIT_LOCAL
    )
    ctx = (
        IsolatedWorkspace(descriptor, extra_excludes=extra_excludes)
        if use_isolated
        else nullcontext(Path(descriptor.resolved_root))
    )
    with ctx as root:
        return _inspect_root(
            root=Path(root),
            source_dict=source_dict,
            extra_excludes=extra_excludes,
            include_git_hotspots=include_git_hotspots,
            max_hotspots=max_hotspots,
        )
