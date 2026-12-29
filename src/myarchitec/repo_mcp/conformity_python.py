"""Preuves de conformité propres à Python : domaine, erreurs, migrations, tests, lus par le module ``ast``."""

from __future__ import annotations

import ast
from collections.abc import Iterator
import gc
import re
import sys
import warnings

from .conformity_repo import Repo, SourceFile

Part = tuple[list[dict], list[str]]
Trees = list[tuple[SourceFile, ast.Module]]

_LOG = {"exception", "error", "critical", "warning", "info", "debug"}
_INFRA_STD = {"sqlite3", "http", "socket", "urllib", "smtplib", "ftplib", "xmlrpc", "socketserver", "imaplib", "poplib", "ssl"}


def parse(files: list[SourceFile]) -> tuple[Trees, list[str]]:
    trees, broken = [], []
    # Les arbres ne font qu'ajouter des objets : sans cette pause, le ramasse-miettes les reparcourt sans cesse.
    active = gc.isenabled()
    gc.disable()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            for f in files:
                try:
                    trees.append((f, ast.parse(f.text)))
                except (SyntaxError, ValueError, RecursionError):
                    broken.append(f.rel)
    finally:
        if active:
            gc.enable()
    return trees, broken


def _is_migration(rel: str) -> bool:
    return bool(re.search(r"(?:^|/)(?:migrations|versions)/", rel))


def _home(repo: Repo, rel: str) -> str:
    """Dossier du projet Python : celui du manifeste le plus proche."""
    homes = {f.rel.rpartition("/")[0] for f in repo.prod if re.fullmatch(r"pyproject\.toml|setup\.py|Pipfile|requirements\.txt", f.name)}
    folder = rel.rpartition("/")[0]
    while folder and folder not in homes:
        folder = folder.rpartition("/")[0]
    return folder


def domain(trees: Trees) -> list[Part]:
    clean, foreign, logic = [], [], 0
    for f, tree in trees:
        if "domain" not in f.rel.split("/")[:-1]:
            continue
        logic += sum(isinstance(n, (ast.If, ast.Raise, ast.For, ast.While, ast.IfExp, ast.Match)) for n in ast.walk(tree))
        odd = []
        for n in ast.walk(tree):
            names = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""] if isinstance(n, ast.ImportFrom) else []
            relative = isinstance(n, ast.ImportFrom) and n.level
            for name in names:
                top = name.split(".")[0]
                # `from . import x` et `from .y import z` restent dans le paquet ; `from ..infra` en sort.
                inside = relative == 1 or "domain" in name.split(".")
                if not inside and (relative or top not in sys.stdlib_module_names or top in _INFRA_STD):
                    odd.append(name or "import relatif")
        if odd:
            foreign.append(f"{f.rel} ({odd[0]})")
        elif f.text.strip():
            clean.append(f.at(1))
    return [(clean, foreign), (clean if logic >= 3 else [], [])]


def _kept(handler: ast.ExceptHandler) -> bool:
    """Relancée, ou journalisée avec l'exception."""
    for n in ast.walk(handler):
        if isinstance(n, ast.Raise):
            # Sans `from None`, Python garde la cause ; une autre erreur levée la porte donc.
            if not (isinstance(n.cause, ast.Constant) and n.cause.value is None):
                return True
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in _LOG and re.search(r"log", ast.unparse(n.func.value), re.I):
            named = handler.name and any(isinstance(x, ast.Name) and x.id == handler.name for a in [*n.args, *(k.value for k in n.keywords)] for x in ast.walk(a))
            if n.func.attr == "exception" or named or any(k.arg == "exc_info" for k in n.keywords):
                return True
    return False


_APP_RE = re.compile(r"\b(?:FastAPI|Flask|Starlette)\s*\(|\bROOT_URLCONF\s*=")
_OTHER_WEB_RE = re.compile(r"^[ \t]*(?:from|import)\s+(?:aiohttp\.web|tornado|sanic|litestar|falcon|bottle|grpc)\b|\bfrom\s+aiohttp\s+import\s+web\b", re.M)
_CENTRAL_RE = re.compile(r"@\w+\.(?:exception_handler|errorhandler)\s*\(\s*Exception\b|\.add_exception_handler\s*\(\s*Exception\b|EXCEPTION_HANDLER[\"']\s*:")


def errors(trees: Trees) -> list[Part]:
    apps = [f for f, _ in trees if _APP_RE.search(f.code) or _OTHER_WEB_RE.search(f.code)]
    central = [s for f, _ in trees if (s := f.site(_CENTRAL_RE))]
    kept, lost = [], []
    for f, tree in trees:
        for n in ast.walk(tree):
            if isinstance(n, ast.ExceptHandler):
                (kept.append(f.at(n.lineno)) if _kept(n) else lost.append(f"{f.rel}:{n.lineno}"))
            elif isinstance(n, ast.Call) and "suppress" in (getattr(n.func, "id", ""), getattr(n.func, "attr", "")):
                lost.append(f"{f.rel}:{n.lineno} (suppress)")
    # Un gestionnaire ne vaut que pour l'application où il est déclaré : une seule application, ou un par application.
    enough = apps and len(central) >= len(apps) and not any(_OTHER_WEB_RE.search(f.code) for f in apps)
    return [(central if enough else [], [] if enough or not apps else [f.rel for f in apps]), (kept or central, lost)]


def schema(repo: Repo, trees: Trees) -> list[Part]:
    """Alembic ou migrations Django ; aucune création de tables par l'application."""
    whole = {f.rel: f.code for f, _ in trees}
    owners = [f for f, _ in trees if not _is_migration(f.rel) and re.search(
        r"\bDeclarativeBase\b|\bdeclarative_base\s*\(|\btable\s*=\s*True\b|\bcreate_(?:async_)?engine\s*\(|\b__tablename__\b|\bdb\.Model\b"
        r"|\b(?:psycopg2?|asyncpg|sqlite3|pymysql|aiomysql)\.(?:connect|create_pool)\b|\bfrom\s+(?:peewee|tortoise|pony)\b", f.code)]
    django = [f for f, _ in trees if re.search(r"\(\s*models\.Model\s*\)", f.code) and not _is_migration(f.rel)]
    versions = [f for f, _ in trees if re.search(r"(?:^|/)versions/", f.rel) and re.search(r"^def upgrade\b", f.code, re.M) and re.search(r"^revision\b", f.code, re.M)]
    sites, missing = [], []
    versioned = {_home(repo, f.rel): f for f in reversed(versions)}
    for home, f in {_home(repo, f.rel): f for f in owners}.items():
        (sites.append(versioned[home].at(1)) if home in versioned else missing.append(f.rel))
    for f in django:
        app = f.rel.rpartition("/")[0].removesuffix("/models")
        first = next((g for g, _ in trees if g.rel.startswith(f"{app}/migrations/") and re.search(r"class Migration\b", g.code)), None)
        (sites.append(first.at(1)) if first else missing.append(f.rel))
    auto = [rel for rel, text in whole.items() if re.search(r"\.create_all\b|\bgenerate_schemas\s*\(|--run-syncdb|\bSchemaGenerator\b", text) or not _is_migration(rel) and re.search(r"\bCREATE\s+TABLE\b|\bcreate_tables\s*\(", text, re.I)]
    auto += [f.rel for f in repo.prod if f.suffix in (".sh", ".yml", ".yaml") and "--run-syncdb" in f.code]
    return [(sites, missing), (sites, auto)]


def _tests(trees: Trees) -> Iterator[tuple[SourceFile, ast.FunctionDef | ast.AsyncFunctionDef]]:
    for f, tree in trees:
        if not re.search(r"^test_.*\.py$|_test\.py$|^tests\.py$", f.name):
            continue
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test") and not any(
                    re.search(r"\bskip\b|\bxfail\b", ast.unparse(d)) for d in n.decorator_list):
                yield f, n


def _asserts(node: ast.AST) -> bool:
    return any(isinstance(n, ast.Assert) or isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and re.match(r"assert|(?:raises|warns|fail)$", n.func.attr) for n in ast.walk(node))


def unit_tests(trees: Trees, tests: Trees) -> list[Part]:
    checked, silent = [], []
    named: set[tuple[str, str]] = set()  # (module importé ou vide, nom)
    imported = {f.rel: {a.asname or a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names} for f, tree in tests}
    for f, n in _tests(tests):
        if _asserts(n):
            checked.append(f.at(n.lineno))
            known = imported[f.rel]
            named |= {("", x.id) for x in ast.walk(n) if isinstance(x, ast.Name) and x.id in known}
            named |= {(x.value.id, x.attr) for x in ast.walk(n) if isinstance(x, ast.Attribute) and isinstance(x.value, ast.Name) and x.value.id in known}
        else:
            silent.append(f"{f.rel}:{n.lineno}")
    business, untested = [], []
    for f, tree in trees:
        if not set(f.rel.split("/")[:-1]) & {"services", "service", "service_layer", "domain", "usecases", "use_cases"} and not re.search(r"(?:^|_)services?\.py$", f.name):
            continue
        for n in tree.body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and not n.name.startswith("_"):
                business.append(f.at(n.lineno))
                if not {("", n.name), (f.name.removesuffix(".py"), n.name)} & named:
                    untested.append(f"{n.name} ({f.rel})")
    return [(checked, silent), (business, untested)]


_ENGINES = {
    "PostgreSQL": (r"\b(?:psycopg2?|psycopg2-binary|asyncpg|pg8000)\b", "Postgres"), "MySQL": (r"\b(?:pymysql|mysqlclient|aiomysql|mysql-connector-python)\b", "MySql"),
    "MongoDB": (r"\b(?:pymongo|motor)\b", "MongoDb"), "Redis": (r"^\W*redis\b|[\"']redis\b", "Redis"),
    "Kafka": (r"\b(?:confluent-kafka|aiokafka|kafka-python)\b", "Kafka"), "RabbitMQ": (r"\b(?:pika|aio-pika)\b", "RabbitMq")}


def real_engines(repo: Repo, trees: Trees, tests: Trees) -> list[Part]:
    declared = "\n".join(f.code for f in repo.prod if re.fullmatch(r"pyproject\.toml|setup\.py|Pipfile|requirements[\w.-]*\.txt", f.name))
    files = [f for f, _ in tests]
    real, missing = [], []
    for engine, (package, container) in _ENGINES.items():
        if re.search(package, declared, re.I | re.M):
            site = next((s for f in files if "testcontainers" in f.code and (s := f.site(rf"\b{container}Container\s*\("))), None)
            (real.append(site) if site else missing.append(f"{engine} (Python)"))
    memory = [f.rel for f in files if re.search(r"sqlite(?:\+\w+)?://|\bfakeredis\b|\bmongomock\b", f.code)]
    mentioned = {x.id for f, n in _tests(tests) for x in ast.walk(n) if isinstance(x, ast.Name)} | {
        a.name for _, tree in tests for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
    # Le texte entre les lignes du nœud, bien moins coûteux que de le régénérer.
    asking = [(f, n) for f, tree in trees if not _is_migration(f.rel) for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and re.search(
        r"\b(?:select|insert|update|delete|text)\(|\.query\(|\.objects\.|\.execute\(", "\n".join(f.lines[n.lineno - 1:n.end_lineno]))]
    return [(real, missing), (real, memory), ([f.at(n.lineno) for f, n in asking] or real, [f"{n.name} ({f.rel})" for f, n in asking if n.name not in mentioned])]


__all__ = ["domain", "errors", "parse", "real_engines", "schema", "unit_tests"]
