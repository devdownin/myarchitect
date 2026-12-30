"""Routes FastAPI et Flask avec leur préfixe, leur traitement et leur contrôle d'accès.

``@router.get("/{id}")`` ne donne pas la route : le préfixe est sur ``APIRouter(prefix=…)`` et sur chaque
``include_router``, souvent dans un autre fichier. Un préfixe illisible est écrit ``{?}``.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
import re
from typing import Any

from .csharp_routes import UNKNOWN_SEGMENT, join_route

_VERBS = ("get", "post", "put", "delete", "patch")
_ROUTER_TYPES = ("APIRouter", "FastAPI", "Blueprint", "Flask")
_AUTH_RE = re.compile(r"current_?(?:active_?)?(?:user|admin|superuser)|auth|token|login|permission|api_?key|superuser|jwt|credential|"
                      r"require_?(?:role|user|admin|scope)", re.I)
_FALLBACK_RE = re.compile(r"""^\s*@(\w+)\.(get|post|put|delete|patch)\s*\(\s*["']([^"']*)["'][\s\S]*?^\s*(?:async\s+)?def\s+(\w+)""", re.M)
_ALIAS_RE = re.compile(r"^(\w+)\s*(?::[^=\n]+)?=\s*Annotated\[.*?\b(?:Depends|Security)\(\s*([\w.]+)", re.M)
_CONSTANT_RE = re.compile(r"""^\s*([A-Z][A-Z0-9_]*)\s*(?::\s*[\w\[\]. |]+)?=\s*["']([^"'\n]*)["']""", re.M)
_MAX_DEPTH = 6

Guards = list[str]


@dataclass
class _Router:
    prefix: ast.expr | None = None
    guards: Guards = field(default_factory=list)


@dataclass
class _Mount:
    parent: tuple[str, str]
    child: str  # nom écrit dans ``include_router`` : `router` ou `items.router`
    prefix: ast.expr | None
    guards: Guards


def _name(node: ast.expr | None) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_name(node.value)}.{node.attr}".strip(".")
    return ""


def _keyword(call: ast.Call, *names: str) -> ast.expr | None:
    return next((k.value for k in call.keywords if k.arg in names), None)


def _depends(node: ast.AST | None) -> Guards:
    """Noms des fonctions passées à ``Depends`` ou ``Security`` sous ``node``."""
    found = []
    for sub in ast.walk(node) if node is not None else ():
        if isinstance(sub, ast.Call) and _name(sub.func).rpartition(".")[2] in ("Depends", "Security") and sub.args:
            target = sub.args[0].func if isinstance(sub.args[0], ast.Call) else sub.args[0]
            found.append(_name(target).rpartition(".")[2])
    return found


class PythonRoutes:
    """Lecture en deux temps : chaque fichier, puis les montages une fois tous les fichiers connus."""

    def __init__(self) -> None:
        self.routers: dict[tuple[str, str], _Router] = {}
        self.mounts: list[tuple[str, _Mount]] = []
        self.imports: dict[str, dict[str, str]] = {}
        self.aliases: dict[str, str] = {}
        self.constants: dict[str, set[str]] = {}
        self.routes: list[dict[str, Any]] = []
        self.files: set[str] = set()

    def add(self, rel: str, text: str) -> None:
        self.files.add(rel)
        self.aliases.update(_ALIAS_RE.findall(text))
        for name, value in _CONSTANT_RE.findall(text):
            self.constants.setdefault(name, set()).add(value)
        if not re.search(r"@\w+\.(?:get|post|put|delete|patch|route)\s*\(|include_router|register_blueprint|APIRouter|Blueprint", text):
            return
        try:
            tree = ast.parse(text)
        except SyntaxError:
            # Une syntaxe plus récente que l'interpréteur : la route se lit encore, pas son préfixe.
            for m in _FALLBACK_RE.finditer(text):
                line = text[: m.start(2)].count("\n") + 1
                self._route(rel, m.group(1), m.group(2).upper(), ast.Constant(m.group(3)), m.group(4), line, line, {}, [])
            return
        names = self.imports.setdefault(rel, {})
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                base = "." * node.level + (node.module or "")
                for alias in node.names:
                    names[alias.asname or alias.name] = f"{base}.{alias.name}" if node.module else f"{base}{alias.name}"
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    names[alias.asname or alias.name] = alias.name
            elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and _name(node.value.func).rpartition(".")[2] in _ROUTER_TYPES:
                for target in node.targets:
                    self.routers[(rel, _name(target))] = _Router(_keyword(node.value, "prefix", "url_prefix"),
                                                                _depends(_keyword(node.value, "dependencies")))
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("include_router", "register_blueprint") \
                    and node.args:
                self.mounts.append((rel, _Mount((rel, _name(node.func.value)), _name(node.args[0]), _keyword(node, "prefix", "url_prefix"),
                                                _depends(_keyword(node, "dependencies")))))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self._function(rel, node)

    def _function(self, rel: str, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for deco in node.decorator_list:
            if not (isinstance(deco, ast.Call) and isinstance(deco.func, ast.Attribute) and deco.func.attr in (*_VERBS, "route")):
                continue
            router = _name(deco.func.value)
            if (rel, router) not in self.routers and router.rpartition(".")[2] not in ("app", "router", "api", "bp"):
                continue  # `@mock.get(...)`, `@client.post(...)`
            path = deco.args[0] if deco.args else _keyword(deco, "path", "rule")
            if path is None:
                continue
            verbs = [deco.func.attr.upper()]
            if deco.func.attr == "route":
                listed = _keyword(deco, "methods")
                verbs = [str(e.value).upper() for e in listed.elts if isinstance(e, ast.Constant)] if isinstance(listed, (ast.List, ast.Tuple, ast.Set)) else ["GET"]
            details: dict[str, Any] = {}
            summary = _keyword(deco, "summary")
            doc = summary.value if isinstance(summary, ast.Constant) else (ast.get_docstring(node) or "").strip().split("\n\n")[0]
            if doc:
                details["summary"] = re.split(r"(?<=[.!?])\s", " ".join(str(doc).split()), maxsplit=1)[0][:160]
            guards = _depends(_keyword(deco, "dependencies"))
            params = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
            guards += [g for p in params for g in (_depends(p.annotation) or [_name(p.annotation)]) if g]
            guards += [g for d in (*node.args.defaults, *node.args.kw_defaults) for g in _depends(d)]
            guards += [f"@{n}" for d in node.decorator_list if (n := _name(d.func if isinstance(d, ast.Call) else d)) and "." not in n]
            if errors := self._errors(node):
                details["errors"] = errors
            for verb in verbs:
                self._route(rel, router, verb, path, node.name, deco.lineno, node.lineno, details, guards)

    @staticmethod
    def _errors(node: ast.AST) -> list[str]:
        codes = []
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call) and _name(sub.func).rpartition(".")[2] in ("HTTPException", "abort"):
                code = _keyword(sub, "status_code") or (sub.args[0] if sub.args else None)
                text = str(code.value) if isinstance(code, ast.Constant) else _name(code)
                if m := re.search(r"[45]\d\d", text):
                    codes.append(m.group(0))
        return list(dict.fromkeys(codes))[:8]

    def _route(self, rel: str, router: str, verb: str, path: ast.expr, function: str, line: int, def_line: int,
               details: dict[str, Any], guards: Guards) -> None:
        stem = rel.rsplit("/", 1)[-1].removesuffix(".py")
        self.routes.append({"rel": rel, "router": router, "path": path, "guards": guards, "item": {
            "kind": "python_http", "symbol": f"{stem}.{function}", "path": rel, "start_line": line, "end_line": max(line, def_line),
            "details": {"method": verb, **details, "handler": {"line": def_line}}}})

    # --- Seconde passe
    def _text(self, node: ast.expr | None) -> str:
        if node is None:
            return ""
        if isinstance(node, ast.Constant):
            return str(node.value or "")
        if isinstance(node, ast.JoinedStr):
            return "".join(self._text(v.value if isinstance(v, ast.FormattedValue) else v) for v in node.values)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return self._text(node.left) + self._text(node.right)
        values = self.constants.get(_name(node).rpartition(".")[2], set())
        return next(iter(values)) if len(values) == 1 else UNKNOWN_SEGMENT

    def _resolve(self, rel: str, written: str) -> tuple[str, str] | None:
        """Le routeur désigné par ``items.router`` ou ``api_router`` dans ``rel``."""
        if (rel, written) in self.routers:
            return rel, written
        head, _, var = written.rpartition(".")
        dotted = self.imports.get(rel, {}).get(head or written, "")
        if not head:
            dotted, _, var = dotted.rpartition(".")
        dots = len(dotted) - len(dotted.lstrip("."))
        tail = dotted.lstrip(".").replace(".", "/")
        folder = ""
        if dots:
            parts = rel.split("/")[:-1]
            folder = "/".join(parts[: len(parts) - dots + 1])
        ends = [x for x in (f"{tail}.py", f"{tail}/__init__.py")] if tail else ["__init__.py"]
        found = [f for f in self.files for e in ends
                 if (f == f"{folder}/{e}".lstrip("/") if dots else f == e or f.endswith(f"/{e}")) and (f, var) in self.routers]
        return (found[0], var) if len(found) == 1 else None

    def endpoints(self) -> list[dict[str, Any]]:
        parents: dict[tuple[str, str], list[_Mount]] = {}
        for rel, mount in self.mounts:
            if target := self._resolve(rel, mount.child):
                parents.setdefault(target, []).append(mount)

        def above(key: tuple[str, str], depth: int) -> list[tuple[str, Guards]]:
            own = self.routers.get(key, _Router())
            prefix = self._text(own.prefix)
            mounts = parents.get(key, []) if depth < _MAX_DEPTH else []
            if not mounts:
                return [(join_route(prefix), own.guards)]
            return [(join_route(up, self._text(m.prefix), prefix), [*own.guards, *m.guards, *guards])
                    for m in mounts for up, guards in above(m.parent, depth + 1)]

        out = []
        for r in self.routes:
            seen = set()
            for prefix, inherited in above((r["rel"], r["router"]), 0):
                path = self._text(r["path"])
                # FastAPI distingue `/items/` de `/items` : la barre finale fait partie de la route.
                route = join_route(prefix, path) + ("/" if path.endswith("/") and (path.strip("/") or prefix != "/") else "")
                if route in seen:
                    continue
                seen.add(route)
                details = {**r["item"]["details"], "route": route}
                checks = []
                for g in [*r["guards"], *inherited]:
                    real = self.aliases.get(g, "" if g[:1].isupper() else g)
                    if _AUTH_RE.search(real):
                        checks.append(real if real.startswith("@") else f"Depends({real.rpartition('.')[2]})")
                if checks:
                    details["access"] = {"scope": "method", "rule": ", ".join(dict.fromkeys(checks)), "roles": [], "anonymous": False}
                out.append({**r["item"], "details": details})
        return out


__all__ = ["PythonRoutes"]
