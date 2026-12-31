"""Indices d'accès à une base de données, par fichier : code (imports, API) et configuration.

Un indice dit qu'un service *lit ou écrit* une base, pas seulement qu'il en déclare la dépendance :
un pilote dans le ``pom.xml`` ne prouve pas un accès, un ``JdbcTemplate`` ou un ``spring.datasource.url``
si. L'absence d'indice n'est jamais une preuve d'absence — la sortie le dit.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import re
from typing import Any

from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.redaction import redact_text

# (technologie, motif) par langage. Les imports suffisent : un import inutilisé est rare et visible.
JAVA_SIGNALS: list[tuple[str, re.Pattern[str]]] = [
    ("JPA", re.compile(r"^\s*import\s+(?:jakarta|javax)\.persistence\.", re.M)),
    ("Spring Data JPA", re.compile(r"^\s*import\s+org\.springframework\.data\.jpa\.", re.M)),
    ("Spring Data JDBC", re.compile(r"^\s*import\s+org\.springframework\.data\.jdbc\.", re.M)),
    ("Spring Data R2DBC", re.compile(r"^\s*import\s+org\.springframework\.(?:data\.)?r2dbc\.", re.M)),
    ("MongoDB", re.compile(r"^\s*import\s+(?:org\.springframework\.data\.mongodb|com\.mongodb)\.", re.M)),
    ("Redis", re.compile(r"^\s*import\s+(?:org\.springframework\.data\.redis|redis\.clients|io\.lettuce)\.", re.M)),
    ("Cassandra", re.compile(r"^\s*import\s+(?:org\.springframework\.data\.cassandra|com\.datastax)\.", re.M)),
    ("Elasticsearch", re.compile(r"^\s*import\s+(?:org\.springframework\.data\.elasticsearch|co\.elastic|org\.elasticsearch|org\.opensearch)\.", re.M)),
    ("JDBC", re.compile(r"^\s*import\s+(?:org\.springframework\.jdbc\.core\.|java\.sql\.(?:DriverManager|Connection|PreparedStatement)|javax\.sql\.DataSource)", re.M)),
    ("Hibernate", re.compile(r"^\s*import\s+org\.hibernate\.", re.M)),
    ("jOOQ", re.compile(r"^\s*import\s+org\.jooq\.", re.M)),
    ("MyBatis", re.compile(r"^\s*import\s+org\.(?:apache\.ibatis|mybatis)\.", re.M)),
    ("Spring Data", re.compile(r"\bextends\s+(?:Jpa|Crud|PagingAndSorting|ListCrud|Mongo|Reactive\w*)Repository\s*<")),
]
CSHARP_SIGNALS: list[tuple[str, re.Pattern[str]]] = [
    ("EF Core", re.compile(r"^\s*using\s+Microsoft\.EntityFrameworkCore\b", re.M)),
    ("EF Core", re.compile(r":\s*(?:Identity)?DbContext\b")),
    ("Dapper", re.compile(r"^\s*using\s+Dapper\b", re.M)),
    ("ADO.NET", re.compile(r"\bnew\s+(?:Sql|Npgsql|MySql|Oracle)Connection\s*\(")),
    ("MongoDB", re.compile(r"^\s*using\s+MongoDB\.Driver\b", re.M)),
]
PYTHON_SIGNALS: list[tuple[str, re.Pattern[str]]] = [
    ("SQLAlchemy", re.compile(r"^\s*(?:from|import)\s+sqlalchemy\b", re.M)),
    ("Django ORM", re.compile(r"^\s*from\s+django\.db\b", re.M)),
    ("PostgreSQL", re.compile(r"^\s*(?:from|import)\s+(?:psycopg2?|asyncpg)\b", re.M)),
    ("MySQL", re.compile(r"^\s*(?:from|import)\s+(?:pymysql|MySQLdb|mysql\.connector)\b", re.M)),
    ("SQLite", re.compile(r"^\s*(?:from|import)\s+sqlite3\b", re.M)),
    ("MongoDB", re.compile(r"^\s*(?:from|import)\s+(?:pymongo|motor)\b", re.M)),
]
TS_SIGNALS: list[tuple[str, re.Pattern[str]]] = [
    ("TypeORM", re.compile(r"""from\s+['"]typeorm['"]""")),
    ("Prisma", re.compile(r"""from\s+['"]@prisma/client['"]""")),
    ("Mongoose", re.compile(r"""from\s+['"]mongoose['"]""")),
    ("Sequelize", re.compile(r"""from\s+['"]sequelize['"]""")),
    ("Knex", re.compile(r"""from\s+['"]knex['"]""")),
    ("PostgreSQL", re.compile(r"""from\s+['"]pg['"]""")),
]

CONFIG_KEYS_RE = re.compile(
    r"^(?:spring\.datasource\.(?:url|jdbc-url)|spring\.r2dbc\.url|spring\.data\.mongodb\.(?:uri|host|database)"
    r"|spring\.data\.redis\.(?:url|host)|spring\.redis\.(?:url|host)|spring\.elasticsearch\.uris"
    r"|spring\.data\.cassandra\.contact-points|quarkus\.datasource\.jdbc\.url|connectionstrings\.\w+"
    r"|[\w.-]*\.(?:jdbc-url|jdbc\.url|jdbcurl|datasource\.url|r2dbc-url))$",
    re.I,
)
URL_ENGINES: list[tuple[str, re.Pattern[str]]] = [
    ("PostgreSQL", re.compile(r"postgres", re.I)),
    ("MySQL", re.compile(r"mysql|mariadb", re.I)),
    ("Oracle", re.compile(r"oracle", re.I)),
    ("SQL Server", re.compile(r"sqlserver|mssql", re.I)),
    ("H2", re.compile(r"jdbc:h2", re.I)),
    ("MongoDB", re.compile(r"mongodb", re.I)),
    ("Redis", re.compile(r"redis", re.I)),
]


def is_sample_path(rel: str) -> bool:
    """Test, documentation, exemple ou valeurs d'essai d'une charte Helm (``ci/``) : la valeur ne sert pas à l'application livrée."""
    low = rel.lower()
    parts = low.split("/")[:-1]
    return low.endswith((".md", ".adoc", ".rst", ".txt", ".example", ".sample", ".template")) or ".example." in low or ".md." in low or is_test_path(rel) or any(
        p in ("docs", "doc", "samples", "sample", "examples", "example", "integration-test", "tests") for p in parts) or (
        "ci" in parts and any(p in ("charts", "chart", "helm") for p in parts))


def is_test_path(rel: str) -> bool:
    low = f"/{rel}".lower()
    return any(seg in low for seg in ("/src/test/", "/tests/", "/test/", "/__tests__/")) or bool(
        # `OrderTest.java`, `order.spec.ts`, `a_test.py` ; ni `Contest.java`, ni `latest.ts`
        re.search(r"(?:(?<=[A-Za-z0-9])(?:Test|Tests|Spec)|(?:^|[/._-])(?i:test|tests|spec))\.(?:java|cs|py|ts|tsx)$", rel)
    )


def _engine(value: str) -> str | None:
    return next((name for name, pat in URL_ENGINES if pat.search(value)), None)


def _signal(rel: str, line: int, technology: str, kind: str, detail: str) -> dict[str, Any]:
    return {"path": rel, "line": line, "technology": technology, "kind": kind, "detail": detail}


def connection_target(value: str) -> dict[str, Any] | None:
    """L'identité d'une base dans une URL de connexion : schéma, hôte, port et base, sans secret.

    ``${VAR:jdbc:…}`` donne son défaut, marqué ``default_only`` : l'environnement peut le remplacer,
    et deux services qui partagent ce défaut ne partagent peut-être pas la base en production.
    """
    value = value.strip().strip("'\"")
    default_only = False
    m_ph = re.match(r"^\$\{[^}:]+:(.+)\}$", value)
    if m_ph:
        value, default_only = m_ph.group(1).strip(), True
    if "${" in value or not re.match(r"^(?:jdbc:)?[a-z][\w+.-]*:(?://|@|[a-z])", value, re.I):
        return None
    if "@" in value:
        # Tout ce qui précède le dernier « @ » peut porter un identifiant ou un mot de passe.
        scheme = re.match(r"^(?:jdbc:)?([a-z][\w+.-]*)", value, re.I)
        value = f"{scheme.group(1) if scheme else 'db'}://{value.rsplit('@', 1)[1].lstrip('/')}"
    value = re.sub(r"[?;].*$", "", value)  # paramètres
    m = re.match(r"^(?:jdbc:)?([a-z][\w+.-]*):(?://)?([^/]+)?(?:/([^/]+))?", value, re.I)
    if not m or not m.group(2) or m.group(1).lower() == "h2":
        return None
    target = f"{m.group(1).lower()}://{m.group(2).lower()}" + (f"/{m.group(3)}" if m.group(3) else "")
    return {"target": target, "default_only": default_only}


def _code_signals(text: str, rel: str, signals: list[tuple[str, re.Pattern[str]]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for tech, pat in signals:
        m = pat.search(text)
        if m and tech not in seen:
            seen.add(tech)
            ln = text[: m.start()].count("\n") + 1
            out.append(_signal(rel, ln, tech, "code", m.group(0).strip()[:100]))
    return out


def _flatten(node: Any, prefix: str = "") -> list[tuple[str, Any]]:
    if isinstance(node, dict):
        out: list[tuple[str, Any]] = []
        for k, v in node.items():
            out.extend(_flatten(v, f"{prefix}.{k}" if prefix else str(k)))
        return out
    return [(prefix, node)]


def _config_signals(text: str, rel: str) -> list[dict[str, Any]]:
    """Clés de connexion d'un ``application*.yml|properties`` ou d'un ``appsettings*.json``."""
    pairs: list[tuple[str, str]] = []
    low = rel.lower()
    if low.endswith(".properties"):
        for line in text.splitlines():
            m = re.match(r"^\s*([^#!=:\s]+)\s*[=:]\s*(.*)$", line)
            if m:
                pairs.append((m.group(1), m.group(2)))
    else:
        import json

        import yaml

        try:
            docs = list(yaml.safe_load_all(text)) if not low.endswith(".json") else [json.loads(text)]
        except Exception:
            return []
        for doc in docs:
            pairs.extend((k, str(v)) for k, v in _flatten(doc) if v is not None and not isinstance(v, (dict, list)))
    out: list[dict[str, Any]] = []
    for key, value in pairs:
        if not CONFIG_KEYS_RE.match(key):
            continue
        value = value.strip()
        if not value or value in ("${}", '""'):
            continue
        # Une valeur entièrement paramétrée sans défaut ne nomme pas de moteur, mais la clé dit l'accès.
        engine = _engine(value) or _engine(key) or "base de données"
        line = next((i for i, ln in enumerate(text.splitlines(), 1) if key.rsplit(".", 1)[-1] in ln), 1)
        sig = _signal(rel, line, engine, "config", f"{key} = {redact_text(value).text[:100]}")
        target = connection_target(value)
        if target:
            sig.update(target)
        out.append(sig)
    return out


def scan_file_for_database(path: Path, rel: str) -> list[dict[str, Any]]:
    """Les indices d'accès à une base dans ce fichier ; rien pour un fichier de test."""
    if is_test_path(rel):
        return []
    ext = path.suffix.lower()
    name = path.name.lower()
    if ext not in (".java", ".kt", ".cs", ".py", ".ts", ".tsx", ".yml", ".yaml", ".properties", ".json"):
        return []
    if ext == ".json" and not name.startswith("appsettings"):
        return []
    if ext in (".yml", ".yaml", ".properties") and not name.startswith(("application", "bootstrap")):
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    if ext in (".java", ".kt"):
        return _code_signals(text, rel, JAVA_SIGNALS)
    if ext == ".cs":
        return _code_signals(text, rel, CSHARP_SIGNALS)
    if ext == ".py":
        return _code_signals(text, rel, PYTHON_SIGNALS)
    if ext in (".ts", ".tsx"):
        return _code_signals(text, rel, TS_SIGNALS)
    return _config_signals(text, rel)


MANIFEST_NAMES = ("pom.xml", "build.gradle", "build.gradle.kts", "package.json", "pyproject.toml", "requirements.txt")


def declared_drivers(path: Path) -> list[str]:
    """Les pilotes de base déclarés dans un manifeste de build : une dépendance, pas un accès."""
    if path.name not in MANIFEST_NAMES and path.suffix.lower() != ".csproj":
        return []
    from .inventory import DATASTORE_PATTERNS

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [name for name, pat in DATASTORE_PATTERNS if name != "H2" and pat.search(text)]


RELATIONAL = frozenset({"PostgreSQL", "MySQL", "Oracle", "SQL Server", "H2"})
_JS = frozenset({".js", ".jsx", ".mjs", ".cjs"})
_JVM_UNREAD = frozenset({".scala", ".groovy"})


def split_declared(root: Path, engines: Sequence[str], extra_excludes: Sequence[str] = (), libraries: Sequence[Path] = ()) -> tuple[list[str], list[str]]:
    """``(employées, déclarées seulement)`` : un pilote dans le manifeste, sans accès lu, n'est pas une base employée.

    Ne conclut que pour les bases relationnelles, et seulement si tout langage qui pourrait y accéder est lu.
    ``libraries`` : modules du même dépôt ; si l'un d'eux porte l'accès, un service peut passer par lui.
    """
    if not RELATIONAL.intersection(engines):
        return list(engines), []
    if any(not split_declared(lib, engines, extra_excludes)[1] for lib in libraries):
        return list(engines), []
    from .inventory import DATASTORE_PATTERNS
    from .stack_evidence import stack_text

    patterns = {name: pat for name, pat in DATASTORE_PATTERNS if name in RELATIONAL and name in engines}
    named: set[str] = set()
    suffixes: set[str] = set()
    node = False
    for path in iter_audit_files(root, extra_excludes=extra_excludes):
        rel = path.relative_to(root.resolve()).as_posix()
        if is_test_path(rel):
            continue
        suffix = path.suffix.lower()
        if suffix == ".sql" or scan_file_for_database(path, rel):
            return list(engines), []
        suffixes.add(suffix)
        if path.name in MANIFEST_NAMES or suffix == ".csproj":
            node = node or path.name == "package.json" and bool(declared_drivers(path))
        elif suffix in (".yml", ".yaml", ".toml", ".properties"):
            text = stack_text(rel, path.read_text(encoding="utf-8", errors="replace"))
            named |= {name for name, pat in patterns.items() if pat.search(text)}
    if suffixes & _JVM_UNREAD or node and suffixes & _JS or not suffixes & {".java", ".kt", ".cs", ".py", ".ts", ".tsx"}:
        return list(engines), []
    idle = [e for e in engines if e in patterns and e not in named]
    return [e for e in engines if e not in idle], idle


def summarize_database(
    signals: list[dict[str, Any]], drivers: list[str] | None = None, max_evidence: int = 8
) -> dict[str, Any]:
    """Le verdict d'un service : technologies lues et preuves, ou « non détecté » sans conclure.

    Les pilotes du manifeste ne valent que comme précision d'un accès lu : seuls, ils ne disent pas
    que le service se sert d'une base.
    """
    if not signals:
        return {
            "detected": False,
            "technologies": [],
            "evidence": [],
            "note": "Aucun accès lu dans le code ni la configuration ; un relevé statique ne prouve pas une absence.",
        }
    techs: list[str] = []
    for s in signals:
        if s["technology"] not in techs:
            techs.append(s["technology"])
    # Un moteur nommé (PostgreSQL…) passe avant l'API d'accès (JPA…) : c'est ce qu'un lecteur cherche.
    engines = [t for t in techs if t in {n for n, _ in URL_ENGINES} | {"Cassandra", "Elasticsearch", "SQLite"}]
    ordered = engines + [t for t in techs if t not in engines]
    result: dict[str, Any] = {
        "detected": True,
        "technologies": ordered,
        "evidence": signals[:max_evidence],
        "evidence_count": len(signals),
    }
    targets: dict[str, dict[str, Any]] = {}
    for sig in signals:
        if sig.get("target") and sig["target"] not in targets:
            targets[sig["target"]] = {"target": sig["target"], "path": sig["path"], "line": sig["line"],
                                      "default_only": sig.get("default_only", False)}
    if targets:
        result["targets"] = list(targets.values())
    if drivers:
        result["declared_drivers"] = sorted(set(drivers))
    return result
