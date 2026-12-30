"""Appels entre services d'un même dépôt : l'hôte écrit dans le code ou la configuration est un service du dépôt.

Un hôte inconnu n'est jamais rapproché d'un service par ressemblance vague : il faut son nom exact, son
``spring.application.name``, ou une fin de nom qui ne désigne qu'un seul service.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
import re
from typing import Any

import yaml

from myarchitec.common.exclusions import iter_audit_files

from .db_access import is_test_path

_CODE = {".java", ".kt", ".cs", ".py", ".ts", ".tsx", ".js", ".go"}
_CONFIG = {".yml", ".yaml", ".properties", ".json", ".config"}
_FEIGN_RE = re.compile(r"@FeignClient\s*\(\s*(?:[^)]*?\b(?:name|value)\s*=\s*)?[\"']([\w.-]+)[\"']")
# Une adresse commence une valeur : après un guillemet, un « : », un « = », un espace ou un défaut ``${VAR:http://…}``.
_URL_RE = re.compile(r"(?<![\w/])(https\+http|https?|lb|grpc|dns)://+([A-Za-z0-9][\w.-]*)")
# L'hôte est ajouté à part : ``"http://" + host``, ``"http://%s"``, `http://${host}`.
_ASSEMBLED_RE = re.compile(r"[\"'`](?:https?|grpc)://(?:[\"'`]|%s|\$?\{)")
_LITERAL_RE = re.compile(r"[\"']([A-Za-z][\w-]*)[\"']")
# Noms de service qui sont aussi des mots courants du code : une chaîne isolée ne les désigne pas.
_COMMON = frozenset({"api", "app", "application", "web", "data", "db", "test", "config", "admin", "server", "client", "service", "common", "core", "main", "default"})
_APP_NAME_RE = re.compile(r"^\s*spring\.application\.name\s*[=:]\s*([\w.-]+)\s*$", re.M)
_BLOCK_RE = re.compile(r"/\*.*?\*/", re.S)
_PROTOCOLS = {"lb": "HTTP réparti", "grpc": "gRPC", "dns": "gRPC"}


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _without_comments(text: str, suffix: str) -> str:
    """Commentaires vidés, numéros de ligne conservés."""
    if suffix in _CODE and suffix != ".py":
        text = _BLOCK_RE.sub(lambda m: "\n" * m[0].count("\n"), text)
        return re.sub(r"^\s*//.*$", "", text, flags=re.M)
    return re.sub(r"^\s*#.*$", "", text, flags=re.M) if suffix in (".py", ".yml", ".yaml", ".properties") else text


def _declared_names(text: str, suffix: str) -> list[str]:
    """``spring.application.name``, à plat ou imbriqué ; une valeur calculée (``${…}``) ne nomme rien."""
    out = [m[1] for m in _APP_NAME_RE.finditer(text)]
    if suffix in (".yml", ".yaml"):
        try:
            for doc in yaml.safe_load_all(text):
                spring = doc.get("spring") if isinstance(doc, dict) else None
                app = spring.get("application") if isinstance(spring, dict) else None
                if isinstance(app, dict) and isinstance(app.get("name"), str) and "$" not in app["name"]:
                    out.append(app["name"])
        except yaml.YAMLError:
            pass  # gabarit ou YAML illisible : le nom du dossier reste connu
    return out


def _matcher(names: dict[str, set[str]]) -> Any:
    def find(host: str) -> str | None:
        wanted = _norm(host.split(".")[0])
        if not wanted:
            return None
        exact = [n for n, aliases in names.items() if wanted in aliases]
        if exact:
            return exact[0] if len(exact) == 1 else None
        ends = [n for n in names if "-" in wanted and _norm(n).endswith("-" + wanted)]
        return ends[0] if len(ends) == 1 else None
    return find


def _host_sites(text: str, suffix: str, names: Mapping[str, set[str]]) -> list[tuple[int, str, str]]:
    """``(position, protocole, hôte)`` de chaque adresse, dans l'ordre du texte ; un protocole vide : adresse assemblée."""
    hits = [(m.start(), "http", m[1]) for m in _FEIGN_RE.finditer(text)]
    hits += [(m.start(), m[1], m[2]) for m in _URL_RE.finditer(text)]
    if suffix in _CODE and _ASSEMBLED_RE.search(text):
        known = {a for aliases in names.values() for a in aliases} - _COMMON
        hits += [(m.start(1), "", m[1]) for m in _LITERAL_RE.finditer(text) if _norm(m[1]) in known]
    return sorted(hits)


def _link(texts: Iterable[tuple[str, str, str]], names: Mapping[str, set[str]]) -> tuple[list[dict[str, Any]], dict[str, set[str]]]:
    """Liens entre services et hôtes écrits, depuis ``(service, chemin, texte sans commentaire)``."""
    find = _matcher(dict(names))
    links: dict[tuple[str, str], dict[str, Any]] = {}
    hosts: dict[str, set[str]] = {}
    for owner, rel, text in sorted(texts, key=lambda t: t[1]):
        for start, scheme, host in _host_sites(text, Path(rel).suffix.lower(), names):
            if scheme:
                hosts.setdefault(owner, set()).add(host.split(".")[0].lower())
            target = find(host)
            if target is None or target == owner:
                continue
            site = {"path": rel, "line": text.count("\n", 0, start) + 1}
            kept = links.setdefault((owner, target), {"source": owner, "target": target, "host": host, "protocol": _PROTOCOLS.get(scheme, "HTTP"),
                                                      **site, "assembled": True, "sites": []})
            kept["assembled"] = kept["assembled"] and not scheme
            if site not in kept["sites"]:
                kept["sites"].append(site)
    return sorted(links.values(), key=lambda x: (x["source"], x["target"])), hosts


def _sources(root: Path, extra_excludes: Sequence[str]) -> Iterable[tuple[str, str, str]]:
    """``(chemin, nom du fichier, texte sans commentaire)`` du code et de la configuration, hors tests."""
    root = root.resolve()
    for f in iter_audit_files(root, extra_excludes=extra_excludes):
        suffix, rel = f.suffix.lower(), f.relative_to(root).as_posix()
        if suffix not in _CODE | _CONFIG or is_test_path(rel):
            continue
        try:
            yield rel, f.name.lower(), _without_comments(f.read_text(encoding="utf-8", errors="replace"), suffix)
        except OSError:
            continue


def links_between(folders: Mapping[str, Sequence[Path]], names: Mapping[str, set[str]],
                  extra_excludes: Sequence[str] = ()) -> tuple[list[dict[str, Any]], dict[str, set[str]]]:
    """Liens entre applications rangées dans des dossiers sans racine commune, et les hôtes que chacune écrit."""
    texts = [(app, rel, text) for app, found in folders.items() for folder in found
             for rel, _name, text in _sources(folder, extra_excludes) if "://" in text or "@FeignClient" in text]
    return _link(texts, {app: {_norm(n) for n in found} - {""} for app, found in names.items()})


def extract_service_links(root: Path, applications: Sequence[dict[str, Any]], extra_excludes: Sequence[str] = ()) -> list[dict[str, Any]]:
    """``[{source, target, host, protocol, path, line, assembled, sites}]`` ; ``applications`` porte ``name`` et ``path`` (voir ``topology``)."""
    apps = {str(a["name"]): str(a.get("path") or ".") for a in applications if a.get("name") and a.get("role") not in ("test", "library", "orchestrator")}
    if len(apps) < 2:
        return []
    by_path = sorted(((p, n) for n, p in apps.items() if p != "."), key=lambda x: -len(x[0]))
    names = {n: {_norm(n), _norm(Path(p).name)} - {""} if p != "." else {_norm(n)} for n, p in apps.items()}
    texts: list[tuple[str, str, str]] = []
    for rel, name, text in _sources(root, extra_excludes):
        owner = next((n for p, n in by_path if rel.startswith(p + "/")), None)
        if owner is None:
            continue
        if name.startswith(("application", "bootstrap")):
            names[owner] |= {_norm(n) for n in _declared_names(text, Path(rel).suffix.lower())} - {""}
        if "://" in text or "@FeignClient" in text:
            texts.append((owner, rel, text))
    return _link(texts, names)[0]
