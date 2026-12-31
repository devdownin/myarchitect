"""Indices propres à Python, lus par le module ``ast`` : un appel tient souvent sur plusieurs lignes."""

from __future__ import annotations

import ast
from collections.abc import Iterator
import warnings

_VERBS = {"get", "post", "put", "patch", "delete", "head", "options", "request"}
_SAFE_LOADERS = {"SafeLoader", "CSafeLoader", "BaseLoader", "CBaseLoader"}


def _dotted(node: ast.AST) -> str:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    return ".".join(reversed([*parts, node.id])) if isinstance(node, ast.Name) else ""


def _imports(tree: ast.Module) -> dict[str, str]:
    """Nom utilisé dans le fichier -> nom complet importé (`import requests as r`, `from yaml import load`)."""
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                names[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for a in node.names:
                names[a.asname or a.name] = f"{node.module}.{a.name}"
    return names


def _last(node: ast.AST) -> str:
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def python_hits(text: str) -> Iterator[tuple[str, int]]:
    """Couples (règle, ligne). Un fichier que l'interpréteur ne sait pas lire ne donne rien."""
    if not any(word in text for word in ("requests", "urlopen", "httpx", "yaml", "pickle", "create_all")):
        return
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return
    names = _imports(tree)

    def full(node: ast.AST) -> str:
        head, _, rest = _dotted(node).partition(".")
        target = names.get(head, "")
        return f"{target}.{rest}" if target and rest else target

    sessions = {_last(t) for n in ast.walk(tree) if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                and full(n.value.func) in ("requests.Session", "requests.session") for t in n.targets}
    sessions |= {_last(i.optional_vars) for n in ast.walk(tree) if isinstance(n, ast.With) for i in n.items
                 if i.optional_vars is not None and isinstance(i.context_expr, ast.Call)
                 and full(i.context_expr.func) in ("requests.Session", "requests.session")}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = full(node.func)
        keywords = {k.arg: k.value for k in node.keywords}
        timeout = keywords.get("timeout")
        unbounded = isinstance(timeout, ast.Constant) and timeout.value is None
        # `**options` peut porter le délai : on ne conclut pas.
        silent = "timeout" not in keywords and None not in keywords
        method = node.func.attr if isinstance(node.func, ast.Attribute) else ""
        by_requests = name.startswith("requests.") and name.removeprefix("requests.") in _VERBS
        by_session = method in _VERBS and isinstance(node.func, ast.Attribute) and _last(node.func.value) in sessions - {""}
        if by_requests or by_session:
            if silent or unbounded:
                yield "PY-001", node.lineno
        elif name == "urllib.request.urlopen":
            if (silent and len(node.args) < 3) or unbounded:
                yield "PY-001", node.lineno
        elif name.startswith("httpx.") and unbounded:
            yield "PY-001", node.lineno
        elif name in ("yaml.load", "yaml.load_all"):
            loader = keywords.get("Loader") or (node.args[1] if len(node.args) > 1 else None)
            if loader is None or _last(loader) not in _SAFE_LOADERS and _last(loader) in ("Loader", "UnsafeLoader", "FullLoader", "CLoader"):
                yield "PY-002", node.lineno
        elif name in ("yaml.unsafe_load", "yaml.unsafe_load_all", "pickle.loads", "pickle.load", "cPickle.loads", "dill.loads"):
            yield "PY-002", node.lineno
        elif method == "create_all" and isinstance(node.func, ast.Attribute) and _last(node.func.value) in ("metadata", "db"):
            yield "PY-003", node.lineno
