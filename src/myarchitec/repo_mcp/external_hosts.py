"""Adresses publiques écrites dans la configuration de l'application (``application*.yml``, ``appsettings*.json``).

Le code montre un client HTTP, rarement sa cible ; la configuration la nomme. Une adresse locale, un nom de service interne
ou un exemple de documentation n'est pas un système externe.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
import json
from pathlib import Path
import re
from typing import Any

from .conformity_repo import Repo

_KEY_RE = re.compile(r"(?:url|uri|endpoint|baseaddress|authority|host)$", re.I)
_VALUE_RE = re.compile(r"^(?:\$\{[^:{}]+:)?https?://((?:[\w-]+\.)+[a-z]{2,})(?=[:/}?]|$)", re.I)
_INSIDE_RE = re.compile(r"(?:^|\.)(?:example\.(?:com|org|net)|exemple\.fr|localhost|w3\.org|internal|local|test|invalid|svc|lan)$|\.svc\.", re.I)


def _leaves(node: Any, path: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _leaves(v, f"{path}:{k}" if path else str(k))
    elif isinstance(node, str):
        yield path, node


def external_hosts(root: str | Path, extra_excludes: Sequence[str] = ()) -> list[dict[str, Any]]:
    repo, out = Repo(Path(root), extra_excludes), {}
    pairs = [(f, k, v) for f, k, v in repo.settings if "$" not in k]
    for f in repo.prod:
        if re.fullmatch(r"appsettings(?:\.[\w-]+)?\.json", f.name, re.I):
            try:
                pairs += [(f, k, v) for k, v in _leaves(json.loads(f.text.lstrip("\ufeff")))]
            except ValueError:
                continue
    for f, key, value in pairs:
        m = _VALUE_RE.match(value)
        if not m or not _KEY_RE.search(key) or _INSIDE_RE.search(m[1]):
            continue
        line = next((i for i, x in enumerate(f.lines, 1) if m[0] in x), 1)
        out.setdefault(m[1].lower(), {"host": m[1].lower(), "key": key, "path": f.rel, "line": line})
    return sorted(out.values(), key=lambda h: h["host"])


__all__ = ["external_hosts"]
