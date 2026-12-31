"""Appels entre les blocs d'un dépôt, toutes lectures réunies : adresses, clients gRPC, AppHost Aspire, écran servi par son application.

Les documents lisent cette liste plutôt que les seules adresses : un lien connu d'une lecture et absent d'un schéma ferait
croire que deux blocs ne se parlent pas.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import re
from typing import Any

from .aspire import project_links, read_app_host
from .service_links import _sources, extract_service_links
from .typed_links import extract_typed_links

# Une adresse sans hôte part vers le serveur qui a servi la page.
_RELATIVE_RE = re.compile(r"(?:\bfetch|\baxios(?:\.\w+)?|\$http(?:\.\w+)?|\b(?:http|api|client)\w*\.(?:get|post|put|delete|patch|request))\s*(?:<[^>()]{0,80}>)?\(\s*[\"'`]/(?!/)[\w-]"
                          r"|\bnew\s+(?:EventSource|WebSocket)\(\s*[\"'`]/(?!/)", re.I)
_SCRIPTS = frozenset({".js", ".jsx", ".ts", ".tsx", ".vue", ".svelte", ".html"})
# Un dossier de copie de travail, pas un nom d'application.
DIRECTORY_NAMES = frozenset({"src", "app", "source", "sources", "main", "code", "."})
_IGNORED = ("test", "library", "orchestrator")


def named_root(root: Path, applications: Sequence[dict[str, Any]], project: str) -> list[dict[str, Any]]:
    """La copie analysée s'appelle souvent « src » : l'application rangée à la racine porte alors le nom du projet, le même dans chaque document."""
    if root.name.lower() not in DIRECTORY_NAMES:
        return list(applications)
    return [{**a, "name": project} if str(a.get("path") or ".") == "." and str(a.get("name")) == root.name else a for a in applications]


def _link(source: str, target: str, protocol: str, path: str, line: int, *, auth: bool = False) -> dict[str, Any]:
    return {"source": source, "target": target, "host": target, "protocol": protocol, "path": path, "line": line,
            "assembled": False, "auth": auth, "local": False, "sites": [{"path": path, "line": line}]}


def _served_screens(root: Path, blocks: Sequence[dict[str, Any]], extra_excludes: Sequence[str]) -> list[dict[str, Any]]:
    """Un écran rangé dans une application, qui appelle une adresse sans hôte, appelle cette application."""
    out = []
    for front in (b for b in blocks if b.get("role") == "frontend"):
        path = str(front.get("path") or ".")
        around = [b for b in blocks if b is not front and b.get("role") != "frontend"
                  and (str(b.get("path") or ".") == "." or path.startswith(str(b["path"]) + "/"))]
        if not around or path == ".":
            continue
        host = max(around, key=lambda b: len(str(b.get("path") or ".")))
        for rel, _name, text in _sources(root / path, extra_excludes):
            if Path(rel).suffix.lower() in _SCRIPTS and (m := _RELATIVE_RE.search(text)):
                out.append(_link(str(front["name"]), str(host["name"]), "HTTP", f"{path}/{rel}", text.count("\n", 0, m.start()) + 1))
                break
    return out


def extract_block_links(root: Path, applications: Sequence[dict[str, Any]], extra_excludes: Sequence[str] = ()) -> list[dict[str, Any]]:
    """Même forme que ``extract_service_links``. Une passerelle déclarée par l'AppHost, sans projet, garde le nom de sa ressource."""
    root = root.resolve()
    links = {(x["source"], x["target"]): x for x in extract_service_links(root, applications, extra_excludes)}

    def add(new: dict[str, Any]) -> None:
        kept = links.setdefault((new["source"], new["target"]), new)
        if kept is not new:
            kept["sites"] += [s for s in new["sites"] if s not in kept["sites"]]

    if host := read_app_host(root, applications, extra_excludes):
        for x in project_links(host):
            add(_link(x["source"], x["target"], "HTTP (jetons)" if x["auth"] else "HTTP", host["path"], x["line"], auth=x["auth"]))
            kept = links[x["source"], x["target"]]
            if x["auth"] and not kept["auth"] and all(Path(s["path"]).suffix == ".json" for s in kept["sites"] if s["path"] != host["path"]):
                # Une adresse d'``appsettings.json`` ne dit pas son usage ; la variable de l'AppHost, si.
                kept["auth"], kept["protocol"] = True, f"{kept['protocol']} (jetons)"
    blocks = [a for a in applications if a.get("name") and a.get("role") not in _IGNORED]
    folders = {str(a["name"]): str(a["path"]) for a in blocks if str(a.get("path") or ".") != "."}
    if len(folders) > 1:
        typed = extract_typed_links({n: [root / p] for n, p in folders.items()}, extra_excludes, {n: f"{p}/" for n, p in folders.items()})
        for x in (t for t in typed if t["kind"] == "grpc"):
            path, _, line = x["sends"][0].rpartition(":")
            add(_link(x["source"], x["target"], "gRPC", path, int(line)))
            if not links[x["source"], x["target"]]["auth"]:
                links[x["source"], x["target"]]["protocol"] = "gRPC"
    for x in _served_screens(root, blocks, extra_excludes):
        add(x)
    return sorted(links.values(), key=lambda x: (x["source"], x["target"]))


__all__ = ["extract_block_links"]
