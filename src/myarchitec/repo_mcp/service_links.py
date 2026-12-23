"""Appels entre services d'un même dépôt : l'hôte écrit dans le code ou la configuration est un service du dépôt.

Un hôte inconnu n'est jamais rapproché d'un service par ressemblance vague : il faut son nom exact, son
``spring.application.name``, ou une fin de nom qui ne désigne qu'un seul service.
"""

from __future__ import annotations

from collections.abc import Sequence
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


def extract_service_links(root: Path, applications: Sequence[dict[str, Any]], extra_excludes: Sequence[str] = ()) -> list[dict[str, Any]]:
    """``[{source, target, host, protocol, path, line}]`` ; ``applications`` porte ``name`` et ``path`` (voir ``topology``)."""
    apps = {str(a["name"]): str(a.get("path") or ".") for a in applications if a.get("name") and a.get("role") not in ("test", "library")}
    if len(apps) < 2:
        return []
    by_path = sorted(((p, n) for n, p in apps.items() if p != "."), key=lambda x: -len(x[0]))
    names = {n: {_norm(n), _norm(Path(p).name)} - {""} if p != "." else {_norm(n)} for n, p in apps.items()}
    root = root.resolve()
    texts: list[tuple[str, str, str]] = []
    for f in iter_audit_files(root, extra_excludes=extra_excludes):
        suffix = f.suffix.lower()
        if suffix not in _CODE | _CONFIG:
            continue
        rel = f.relative_to(root).as_posix()
        owner = next((n for p, n in by_path if rel.startswith(p + "/")), None)
        if owner is None or is_test_path(rel):
            continue
        try:
            text = _without_comments(f.read_text(encoding="utf-8", errors="replace"), suffix)
        except OSError:
            continue
        if f.name.lower().startswith(("application", "bootstrap")):
            names[owner] |= {_norm(n) for n in _declared_names(text, suffix)} - {""}
        if "://" in text or "@FeignClient" in text:
            texts.append((owner, rel, text))
    find = _matcher(names)
    links: dict[tuple[str, str], dict[str, Any]] = {}
    for owner, rel, text in sorted(texts, key=lambda t: t[1]):
        hits = [(m.start(), "http", m[1]) for m in _FEIGN_RE.finditer(text)]
        hits += [(m.start(), m[1], m[2]) for m in _URL_RE.finditer(text)]
        for start, scheme, host in sorted(hits):
            target = find(host)
            if target is None or target == owner:
                continue
            link = {"source": owner, "target": target, "host": host, "protocol": _PROTOCOLS.get(scheme, "HTTP"), "path": rel,
                    "line": text.count("\n", 0, start) + 1}
            kept = links.setdefault((owner, target), {**link, "sites": []})
            kept["sites"].append({"path": rel, "line": link["line"]})
    return sorted(links.values(), key=lambda x: (x["source"], x["target"]))
