"""Bases partagées entre applications : même nom de base sur le même serveur, et tables que chacune lit ou crée.

Le nom seul ne suffit pas : chaque service peut avoir sa base ``data`` sur son propre serveur.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
import re
from typing import Any

from myarchitec.common.exclusions import iter_audit_files

from .data_model import TOOL_TABLES, expected_tables, extract_data_model
from .db_access import is_test_path

_SUFFIXES = frozenset({".java", ".kt", ".cs", ".py", ".ts", ".tsx", ".js", ".yml", ".yaml", ".properties", ".json", ".config"})
_DB_URL_RE = re.compile(
    r"""jdbc:(?:postgresql|mysql|mariadb)://(?P<h1>[^/\s"'`]+)/(?P<d1>[a-zA-Z0-9_.-]+)|"""
    r"""jdbc:oracle:thin:@(?://)?(?P<h2>[^/:\s"'`]+)(?::\d+)?[:/](?P<d2>[a-zA-Z0-9_.-]+)|"""
    r"""jdbc:sqlserver://(?P<h3>[^;\s"'`]+);[^"'`\n]*?databaseName=(?P<d3>[a-zA-Z0-9_.-]+)|"""
    r"""(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?)://(?P<h4>[^/\s"'`]+)/(?P<d4>[a-zA-Z0-9_.-]+)|"""
    r"""(?:(?:Server|Host|Data Source)=(?P<h5>[^;"'\n]+);[^"'\n]*?)?\bDatabase=(?P<d5>[a-zA-Z0-9_.-]+)""",
    re.I,
)
_VAR_RE = re.compile(r"\$\{[^:}]+:-?([^}]*)\}")
_LOCAL = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1", "host.docker.internal", "."})


def _server(raw: str) -> str | None:
    """Le serveur d'une adresse, sans identifiants ni port ; ``None`` s'il n'est pas écrit ou s'il désigne le poste local."""
    host = _VAR_RE.sub(r"\1", raw).rpartition("@")[2].split(",")[0].strip().lower()
    host = re.sub(r"^tcp:", "", host).split(":")[0].split("\\")[0]
    return host if re.fullmatch(r"[\w.-]+", host) and host not in _LOCAL else None


def database_addresses(repo_root: Path, extra_excludes: Sequence[str] = ()) -> dict[str, dict[str, Any]]:
    """``{base: {"servers": {…}, "evidence": "chemin:ligne"}}`` lus hors des tests ; ``servers`` vide si aucun n'est écrit."""
    base, out = repo_root.resolve(), {}
    for path in iter_audit_files(repo_root, extra_excludes=extra_excludes):
        rel = path.relative_to(base).as_posix()
        if path.suffix.lower() not in _SUFFIXES or is_test_path(rel):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for m in _DB_URL_RE.finditer(text):
            n = next(i for i in "12345" if m[f"d{i}"])
            found = out.setdefault(m[f"d{n}"].lower(), {"servers": set(), "evidence": f"{rel}:{text.count(chr(10), 0, m.start()) + 1}"})
            if server := _server(m[f"h{n}"] or ""):
                found["servers"].add(server)
    return out


def _same_server(users: Mapping[str, set[str]]) -> list[list[str]]:
    """Applications réunies par un serveur commun. Celles dont le serveur n'est pas écrit rejoignent l'unique groupe, s'il n'y en a qu'un."""
    groups: list[tuple[set[str], set[str]]] = []
    for name in sorted(n for n, servers in users.items() if servers):
        near = [g for g in groups if g[1] & users[name]]
        groups = [g for g in groups if g not in near] + [({name}.union(*(g[0] for g in near)), users[name].union(*(g[1] for g in near)))]
    unknown = {n for n, servers in users.items() if not servers}
    if len(groups) == 1:
        groups = [(groups[0][0] | unknown, groups[0][1])]
    elif unknown:
        groups.append((unknown, set()))
    return [sorted(names) for names, _servers in groups if len(names) > 1]


def shared_databases(addresses: Mapping[str, Mapping[str, dict[str, Any]]], folders: Mapping[str, Sequence[Path]],
                     extra_excludes: Sequence[str] = ()) -> list[dict[str, Any]]:
    """Bases utilisées par plusieurs applications, avec leurs tables communes.

    ``addresses`` : application → ``database_addresses`` ; ``folders`` : application → dossiers où lire ses tables.
    """
    by_name: dict[str, dict[str, set[str]]] = {}
    for app, bases in addresses.items():
        for name, found in bases.items():
            by_name.setdefault(name, {})[app] = set(found["servers"])
    tables: dict[str, dict[str, Any]] = {}
    out = []
    for name, users in sorted(by_name.items()):
        groups = _same_server(users)
        for group in groups:
            for app in group:
                if app not in tables:
                    tables[app] = {}
                    for folder in folders[app]:
                        tables[app].update(app_tables(folder, extra_excludes))
            servers = sorted({s for app in group for s in users[app]})
            out.append({"datastore": f"{name} ({servers[0]})" if len(groups) > 1 and servers else name, "servers": servers, "applications": group,
                        "tables": shared_tables(group, tables), "applications_without_tables_read": [a for a in group if not tables[a]],
                        "applications_without_server": [a for a in group if not users[a]]})
    return out


_DEFAULT_SCHEMA_RE = re.compile(
    r"(?:default[_-]schema|currentSchema|flyway\.(?:schemas|default-?schema))[\"']?\s*[:=]\s*[\"']?([A-Za-z_][\w$]*)", re.I)


def _default_schema(repo_root: Path, extra_excludes: Sequence[str]) -> str | None:
    """Schéma par défaut écrit dans la configuration, s'il n'y en a qu'un."""
    base, found = repo_root.resolve(), set()
    for path in iter_audit_files(repo_root, extra_excludes=extra_excludes):
        if path.suffix.lower() in (".properties", ".yml", ".yaml", ".json", ".config") and not is_test_path(path.relative_to(base).as_posix()):
            found |= {m.group(1).casefold() for m in _DEFAULT_SCHEMA_RE.finditer(path.read_text(encoding="utf-8", errors="replace"))}
    return found.pop() if len(found) == 1 else None


def app_tables(repo_root: Path, extra_excludes: Sequence[str]) -> dict[str, Any]:
    """Tables qu'une application lit ou crée : ``{nom replié: {name, schema, entities, created, evidence}}``."""
    model = extract_data_model(repo_root, extra_excludes=extra_excludes)
    tables: dict[str, dict[str, Any]] = {}
    for (_svc, key), t in expected_tables(model["entities"]).items():
        if t["qualification"] != "UNKNOWN":
            item = tables.setdefault(key, {"name": t["name"], "schema": t["schema"], "entities": [], "created": None, "evidence": f"{t['path']}:{t['line']}"})
            item["entities"] += t["entities"]
    for s in model["schemas"]:
        for t in s["tables"] if s["origin"] == "sql" else []:
            key = t["name"].casefold()
            if TOOL_TABLES.match(t["name"]):
                continue
            item = tables.setdefault(key, {"name": t["name"], "schema": t["schema"], "entities": [], "created": None, "evidence": f"{t['path']}:{t['line']}"})
            item["created"] = item["created"] or f"{t['path']}:{t['line']}"
    default = _default_schema(repo_root, extra_excludes) if tables else None
    for item in tables.values():
        item["schema"] = item["schema"] or default
    return tables


def shared_tables(apps: Sequence[str], tables: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Tables portées par au moins deux applications ; deux schémas écrits et différents désignent deux tables."""
    out = []
    for key in sorted({k for a in apps for k in tables[a]}):
        holders = [(a, tables[a][key]) for a in sorted(apps) if key in tables[a]]
        schemas = {str(t["schema"]).casefold() for _a, t in holders if t["schema"]}
        groups = [[(a, t) for a, t in holders if not t["schema"] or str(t["schema"]).casefold() == s] for s in sorted(schemas)] if len(schemas) > 1 else [holders]
        for group in groups:
            if len(group) < 2:
                continue
            out.append({"table": group[0][1]["name"], "schema": next((t["schema"] for _a, t in group if t["schema"]), None),
                        "applications": [{"name": a, "entities": t["entities"], "creates": bool(t["created"]), "evidence": t["created"] or t["evidence"]}
                                         for a, t in group]})
    return out


__all__ = ["app_tables", "database_addresses", "shared_databases", "shared_tables"]
