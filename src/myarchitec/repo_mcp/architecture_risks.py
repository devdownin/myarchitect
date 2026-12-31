"""Risques d'architecture qu'une ligne isolée ne montre pas : écritures ouvertes, rejeu, base partagée, migration au démarrage.

Chaque risque est rendu dans la forme des indices de la pré-évaluation. Rien n'est signalé quand un contrôle global, un filtre ou le corps
de la méthode peut faire le travail : l'absence de contrôle lu n'est dite que là où elle se lit.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
import re
from typing import Any

from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.models import Severity
from myarchitec.common.redaction import redact_text

from .aspire import databases, read_app_host
from .csharp_env import development_only
from .db_access import is_test_path
from .kafka_topics import blank_java_comments
from .spec_surfaces import extract_specification_surfaces
from .topology import NOT_DEPLOYED_ROLES, discover_project_topology

_WRITES = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_READ_KINDS = frozenset({"spring_http", "aspnet_controller", "aspnet_minimal_api"})
# Ce qui peut protéger toutes les routes d'une application sans se voir sur chacune.
_GLOBAL_GUARD_RE = re.compile(
    r"SecurityFilterChain|SecurityWebFilterChain|@Enable(?:Web|WebFlux|Method|GlobalMethod|ReactiveMethod)Security|OncePerRequestFilter|\bimplements\s+(?:Filter|WebFilter|HandlerInterceptor)\b"
    r"|FallbackPolicy|AuthorizeFilter|MapControllers\s*\(\s*\)\s*\.\s*RequireAuthorization|UseMiddleware\s*<\s*\w*(?:Auth|ApiKey|Token)\w*|UseWhen\s*\(")
# Entrées qui s'ouvrent par nature, ou que leur propre signature protège.
_OPEN_BY_NATURE_RE = re.compile(r"log-?(?:in|out)|sign-?(?:in|out|up)|register|callback|webhook|/token\b|/health|/error", re.I)
_CHECKED_INSIDE_RE = re.compile(r"Unauthorized|Unauthenticated|Forbid|Forbidden|GetUserIdentity|\bIsAuthenticated\b|SecurityContextHolder|ApiKey|x-api-key|\.VerifyToken|ValidateToken|isGranted", re.I)
_NO_AUTH_RE = re.compile(
    r"(?i)\b(?:no|without(?:\s+any)?)\s+(?:built-in\s+)?(?:authentication|login)\b(?!\s+(?:is\s+)?(?:required|needed|for|on|to|when|if|error|issue)\b)"
    r"|\b(?:sans|aucune?|pas d['’])\s*(?:authentification|contrôle d['’]accès)\b(?!\s+(?:n['’]est\s+)?(?:requise?|nécessaire|pour|sur|si)\b)")
_MIGRATE_RE = re.compile(r"\.\s*Database\s*\.\s*Migrate(?:Async)?\s*\(")
_STANDARD_HANDLER_RE = re.compile(r"\.\s*AddStandard(?:Resilience|Hedging)Handler\s*\(")
_UNSAFE_OFF_RE = re.compile(r"DisableForUnsafeHttpMethods|DisableFor\s*\(")
_YAML_RETRY_RE = re.compile(r"^(\s*)-\s*(?:name:\s*Retry\b|Retry=)")


def declared_open(root: Path) -> dict[str, str] | None:
    """La phrase de SECURITY.md ou du README qui dit que l'application n'authentifie pas ses utilisateurs."""
    for name in ("SECURITY.md", ".github/SECURITY.md", "docs/SECURITY.md", "README.md"):
        path = root / name
        if not path.is_file():
            continue
        lines = [(n, re.sub(r"[*_`]{1,3}", "", line).strip()) for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1)]
        found = [(n, line) for n, line in lines if _NO_AUTH_RE.search(line)]
        # Une phrase plutôt qu'un titre.
        for n, line in sorted(found, key=lambda x: (x[1].startswith("#"), x[0])):
            quote = redact_text(re.sub(r"^(?:#+|[-+>]|\d+\.)\s+", "", line).rstrip(" .:")).text
            return {"quote": quote if len(quote) <= 200 else quote[:199] + "…", "ref": f"{name}:{n}"}
    return None


def _line(text: str, position: int) -> int:
    return text.count("\n", 0, position) + 1


def _site(path: str, line: int) -> dict[str, Any]:
    return {"path": path, "line": line}


def _signal(rule: str, title: str, requirements: Sequence[str], matches: list[dict[str, Any]], cap: Severity, observation: str, occurrences: int | None = None) -> dict[str, Any]:
    return {"rule_id": rule, "title": title, "requirements": list(requirements), "occurrences": occurrences or len(matches), "matches": matches,
            "structural": True, "severity_cap": cap, "observation": observation}


def _names(names: Sequence[str], most: int = 4) -> str:
    kept = list(dict.fromkeys(names))
    return ", ".join(kept[:most]) + (f" et {len(kept) - most} de plus" if len(kept) > most else "")


def _open_writes(root: Path, applications: Sequence[dict[str, Any]], texts: Sequence[tuple[str, str]], endpoints: Sequence[dict[str, Any]],
                 told: dict[str, str] | None) -> list[dict[str, Any]]:
    folders = sorted({str(a.get("path") or ".") for a in applications if a.get("role") not in NOT_DEPLOYED_ROLES}, key=len, reverse=True)

    def owner(path: str) -> str:
        return next((f for f in folders if f == "." or path.startswith(f + "/")), ".")

    guarded = {owner(rel) for rel, text in texts if _GLOBAL_GUARD_RE.search(text)}
    by_path = dict(texts)
    found: list[dict[str, Any]] = []
    declared: list[dict[str, Any]] = []
    for e in endpoints:
        det, path = e.get("details") or {}, str(e.get("path"))
        method, route = str(det.get("method") or "").upper(), str(det.get("route") or "")
        if method not in _WRITES or e.get("kind") not in _READ_KINDS or is_test_path(path) or det.get("access") or _OPEN_BY_NATURE_RE.search(f"{route} {path}"):
            continue
        declared.append(e)
        if owner(path) in guarded or _CHECKED_INSIDE_RE.search(_body(by_path.get(path, ""), e)):
            continue
        found.append(e)
    if told and declared:
        path, line = told["ref"].rsplit(":", 1)
        return [_signal("ARCH-002", "Application sans authentification, d'après sa documentation", ("STD-020",),
                        [_site(path, int(line)), *(_site(str(e["path"]), int(e["start_line"])) for e in declared[:2])], Severity.HIGH,
                        f"La documentation dit : « {told['quote']} ». {len(declared)} route(s) d'écriture ne montrent aucun contrôle ({_names(_routes(declared))}). "
                        "Tout dépend donc de ce qui protège le réseau : à nommer dans le dossier.", len(declared))]
    if not found:
        return []
    controlled = any((e.get("details") or {}).get("access") for e in endpoints)
    where = "D'autres routes du dépôt en ont un : l'écart est peut-être un oubli." if controlled else "Aucune route du dépôt n'en montre."
    return [_signal("ARCH-001", "Écritures sans contrôle d'accès lu", ("STD-020",), [_site(str(e["path"]), int(e["start_line"])) for e in found], Severity.HIGH,
                    f"{len(found)} route(s) d'écriture sans contrôle lu, ni sur la route, ni dans la méthode, ni pour toute l'application : {_names(_routes(found))}. "
                    f"{where} Un contrôle fait en amont (passerelle, réseau) ne se voit pas ici.")]


def _routes(endpoints: Sequence[dict[str, Any]]) -> list[str]:
    return [f"{e['details']['method']} {e['details'].get('route') or '/'}" for e in endpoints]


def _body(text: str, endpoint: dict[str, Any]) -> str:
    """Les lignes de la méthode qui répond : après sa déclaration, jusqu'à la suivante."""
    name = str(endpoint.get("symbol") or "").rpartition(".")[2]
    lines = text.splitlines()
    start = int(endpoint.get("start_line") or 1) - 1
    handler = (endpoint.get("details") or {}).get("handler") or {}
    if "from" in handler:
        return "\n".join(lines[int(handler["from"]) - 1: int(handler["to"])])
    if endpoint.get("kind") == "aspnet_minimal_api" and name and (m := re.search(rf"\bstatic\b[^;=\n]*\b{re.escape(name)}\s*\(", text)):
        start = _line(text, m.start()) - 1
    return "\n".join(lines[start: start + 40])


def _replayed_writes(texts: Sequence[tuple[str, str]]) -> list[dict[str, Any]]:
    gate: list[dict[str, Any]] = []
    client: list[dict[str, Any]] = []
    for rel, text in texts:
        if rel.endswith((".yml", ".yaml")) and "Retry" in text and "gateway" in text:
            lines = text.splitlines()
            for i, line in enumerate(lines):
                if not (m := _YAML_RETRY_RE.match(line)):
                    continue
                block = [line]
                for follow in lines[i + 1:]:
                    if follow.strip() and len(follow) - len(follow.lstrip()) <= len(m[1]):
                        break
                    block.append(follow)
                if re.search(r"methods?:[\s\S]*\b(?:POST|PATCH)\b|Retry=[^\n]*\b(?:POST|PATCH)\b", "\n".join(block)):
                    gate.append(_site(rel, i + 1))
        elif rel.endswith(".cs") and not _UNSAFE_OFF_RE.search(text):
            client += [_site(rel, _line(text, m.start())) for m in _STANDARD_HANDLER_RE.finditer(blank_java_comments(text))]
    out = []
    if gate:
        out.append(_signal("ARCH-003", "Écritures rejouées par la passerelle", ("STD-017",), gate, Severity.HIGH,
                           "La passerelle renvoie un POST après un échec. Si le premier appel a abouti avant l'erreur, l'écriture est faite deux fois, "
                           "sauf si le service reconnaît la répétition."))
    if client:
        out.append(_signal("ARCH-004", "Écritures rejouées par le client HTTP", ("STD-017",), client, Severity.MEDIUM,
                           "`AddStandardResilienceHandler` relance toutes les méthodes HTTP par défaut, POST compris. Une écriture qui a abouti avant l'erreur "
                           "est refaite, sauf si le service reconnaît la répétition."))
    return out


def _shared_databases(root: Path, applications: Sequence[dict[str, Any]], extra_excludes: Sequence[str]) -> list[dict[str, Any]]:
    host = read_app_host(root, applications, extra_excludes)
    shared = [d for d in databases(host) if len(d["users"]) > 1 and d["engine"] not in ("Redis", "Valkey", "Garnet")] if host else []
    if not shared:
        return []
    said = " ; ".join(f"`{d['name']}` par {_names([f'`{u}`' for u in d['users']])}" for d in shared)
    return [_signal("ARCH-005", "Base partagée par plusieurs applications", ("STD-002",), [_site(host["path"], d["line"]) for d in shared], Severity.MEDIUM,
                    f"Une même base sert à plusieurs applications : {said}. Un changement de schéma les oblige à être livrées ensemble.")]


def _startup_migrations(texts: Sequence[tuple[str, str]]) -> list[dict[str, Any]]:
    sites = [_site(rel, _line(text, m.start())) for rel, text in texts if rel.endswith(".cs")
             for m in _MIGRATE_RE.finditer(blank_java_comments(text)) if not development_only(text, m.start())]
    if not sites:
        return []
    return [_signal("ARCH-006", "Migration de schéma jouée au démarrage de l'application", ("STD-010",), sites, Severity.MEDIUM,
                    "L'application migre sa base en démarrant. Elle a donc besoin des droits de modifier le schéma, une migration qui échoue l'empêche de démarrer, "
                    "et l'ancienne version encore en service peut trouver un schéma changé.")]


def startup_migrations(files: Sequence[tuple[str, Path]]) -> list[str]:
    """``fichier:ligne`` des migrations Entity Framework jouées au démarrage, pour le dossier d'exploitation."""
    texts = [(rel, f.read_text(encoding="utf-8-sig", errors="replace")) for rel, f in files if f.suffix == ".cs"]
    return [f"{m['path']}:{m['line']}" for s in _startup_migrations(texts) for m in s["matches"]]


def architecture_signals(root: Path, extra_excludes: Sequence[str] = ()) -> list[dict[str, Any]]:
    root = root.resolve()
    texts: list[tuple[str, str]] = []
    for f in iter_audit_files(root, extra_excludes=extra_excludes):
        rel = f.relative_to(root).as_posix()
        if f.suffix.lower() in (".cs", ".java", ".kt", ".yml", ".yaml") and not is_test_path(rel):
            texts.append((rel, f.read_text(encoding="utf-8-sig", errors="replace")))
    applications = discover_project_topology(root, extra_excludes=extra_excludes)["applications"]
    endpoints = extract_specification_surfaces(root, extra_excludes=extra_excludes, max_items_per_category=5000)["surfaces"]["endpoints"]
    readers: tuple[Callable[[], list[dict[str, Any]]], ...] = (
        lambda: _open_writes(root, applications, texts, endpoints, declared_open(root)), lambda: _replayed_writes(texts),
        lambda: _shared_databases(root, applications, extra_excludes), lambda: _startup_migrations(texts))
    return [s for read in readers for s in read()]


__all__ = ["architecture_signals", "declared_open", "startup_migrations"]
