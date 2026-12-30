"""Routes ASP.NET Core telles que l'application les expose : groupes, extensions, convention MVC et gRPC.

``v1.MapGet("/items", GetAllItems)`` ne dit ni que la route est ``/api/catalog/items``, ni qui la traite. Le préfixe vient
de ``MapGroup``, parfois posé dans un autre fichier que la route, et le contrôle d'accès du même groupe. Ce module suit
ces trois informations dans l'arbre syntaxique. Un préfixe calculé à l'exécution est écrit ``{?}``, jamais omis en silence.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
import re
from typing import Any

from tree_sitter import Node

UNKNOWN_SEGMENT = "{?}"
MOUNT_KIND = "cs_route_mount"
METHOD_KIND = "cs_route_method"
_VERB_RE = re.compile(r"^Map(Get|Post|Put|Delete|Patch)$")
_MOUNT_NAME_RE = re.compile(r"^(?:Map|Use|Add|Register|Configure)\w+$")
_ROUTE_BUILDERS = ("IEndpointRouteBuilder", "RouteGroupBuilder", "WebApplication", "IVersionedEndpointRouteBuilder")
_SCOPES = ("method_declaration", "local_function_statement", "constructor_declaration")
_MAX_PATHS = 6  # un même groupe monté plus souvent que cela est une fabrique, pas une liste de routes
_MAX_DEPTH = 5

Meta = Callable[[Node, bytes, str, str], dict[str, Any]]


def _text(node: Node | None, raw: bytes) -> str:
    return "" if node is None else raw[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def _walk(node: Node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.children))


def join_route(*parts: str) -> str:
    return "/" + "/".join(p.strip("/") for p in parts if p.strip("/"))


def _call(node: Node, raw: bytes) -> tuple[str, Node | None, list[Node]] | None:
    """``(nom, receveur, arguments)`` d'un appel ; le receveur est ``None`` pour ``Map(...)`` sans objet."""
    if node.type != "invocation_expression" or not node.named_children:
        return None
    fn = node.named_children[0]
    args_node = next((c for c in node.named_children if c.type == "argument_list"), None)
    args = [a for a in args_node.named_children if a.type == "argument"] if args_node is not None else []
    receiver = None
    if fn.type == "member_access_expression":
        receiver = fn.named_children[0]
        fn = fn.named_children[-1]
    if fn.type == "generic_name":
        fn = fn.named_children[0]
    return (_text(fn, raw), receiver, args) if fn.type == "identifier" else None


def _value(arg: Node) -> Node:
    return arg.named_children[-1] if arg.type == "argument" and arg.named_children else arg


def _string(node: Node, raw: bytes, constants: dict[str, str]) -> str | None:
    node = _value(node)
    if node.type in ("string_literal", "verbatim_string_literal", "raw_string_literal"):
        return "".join(_text(c, raw) for c in node.named_children if c.type in ("string_literal_content", "raw_string_content"))
    if node.type == "interpolated_string_expression":
        out = []
        for c in node.named_children:
            if c.type == "string_content":
                out.append(_text(c, raw))
            elif c.type == "interpolation":
                out.append(constants.get(_text(c, raw).strip("{}").split(".")[-1], UNKNOWN_SEGMENT))
        return "".join(out)
    if node.type == "identifier":
        return constants.get(_text(node, raw))
    return None


def _access(name: str, args: list[Node], raw: bytes, scope: str) -> dict[str, Any] | None:
    if name == "AllowAnonymous":
        return {"scope": scope, "rule": "AllowAnonymous()", "roles": [], "anonymous": True}
    if name != "RequireAuthorization":
        return None
    shown = ", ".join(_text(a, raw) for a in args)
    policies = re.findall(r'^"([^"]+)"$', shown) if len(args) == 1 else [p.strip('"') for p in shown.split(", ") if p.startswith('"')]
    if len(shown) > 80:
        shown = "…"
    return {"scope": scope, "rule": f"RequireAuthorization({shown})", "roles": policies, "anonymous": False}


class _Scope:
    """Une méthode, une fonction locale ou les instructions de premier niveau d'un fichier."""

    def __init__(self, nodes: list[Node], raw: bytes, constants: dict[str, str], name: str, params: list[tuple[str, str]]) -> None:
        self.raw, self.constants, self.name = raw, constants, name
        self.params = {p for p, _t in params}
        self.nodes = nodes
        self.locals: dict[str, Node] = {}
        self.group_access: dict[str, dict[str, Any]] = {}
        for n in nodes:
            if n.type == "variable_declarator" and len(n.named_children) >= 2:
                self.locals.setdefault(_text(n.named_children[0], raw), n.named_children[-1])
        for n in nodes:
            # `api.RequireAuthorization();` posé seul vaut pour tout le groupe.
            if n.type == "expression_statement" and n.named_children and (found := self._statement_access(n.named_children[0])):
                self.group_access.setdefault(*found)

    def _statement_access(self, node: Node) -> tuple[str, dict[str, Any]] | None:
        access = None
        while (call := _call(node, self.raw)) is not None:
            name, receiver, args = call
            if _VERB_RE.match(name) or receiver is None:
                return None
            access = access or _access(name, args, self.raw, "group")
            node = receiver
        return (_text(node, self.raw), access) if access and node.type == "identifier" else None

    def origin(self, node: Node | None, seen: frozenset[str] = frozenset()) -> tuple[str, dict[str, Any] | None, bool]:
        """``(préfixe, contrôle d'accès, vient d'un paramètre)`` de l'objet sur lequel une route est posée."""
        prefix: list[str] = []
        access: dict[str, Any] | None = None
        while node is not None:
            if node.type in ("parenthesized_expression", "await_expression") and node.named_children:
                node = node.named_children[0]
                continue
            if call := _call(node, self.raw):
                name, receiver, args = call
                access = access or _access(name, args, self.raw, "group")
                if name == "MapGroup" and args:
                    text = _string(args[0], self.raw, self.constants)
                    prefix.insert(0, UNKNOWN_SEGMENT if text is None else text)
                node = receiver
                continue
            break
        if node is None or node.type != "identifier":
            return join_route(*prefix), access, False
        name = _text(node, self.raw)
        access = access or self.group_access.get(name)
        if name in self.locals and name not in seen:
            head, inherited, from_param = self.origin(self.locals[name], seen | {name})
            return join_route(head, *prefix), access or inherited, from_param
        return join_route(*prefix), access, name in self.params


def _chain(node: Node, raw: bytes) -> list[tuple[str, list[Node]]]:
    """Les appels enchaînés après ``node`` : ``.WithSummary("…").RequireAuthorization()``."""
    out = []
    while (parent := node.parent) is not None and parent.type == "member_access_expression" and parent.named_children[0] == node:
        outer = parent.parent
        call = _call(outer, raw) if outer is not None else None
        if call is None or outer is None:
            break
        out.append((call[0], call[2]))
        node = outer
    return out


def _params(node: Node, raw: bytes) -> list[tuple[str, str]]:
    plist = next((c for c in node.children if c.type == "parameter_list"), None)
    out = []
    for p in plist.named_children if plist is not None else []:
        if p.type == "parameter":
            name = p.child_by_field_name("name")
            out.append((_text(name, raw), _text(p, raw)))
    return out


def _scopes(root: Node, raw: bytes, constants: dict[str, str]) -> list[_Scope]:
    def inside(node: Node) -> list[Node]:
        """Les nœuds d'une portée, sans ceux des fonctions locales, qui forment la leur."""
        out, stack = [], list(node.children)
        while stack:
            n = stack.pop()
            if n.type in _SCOPES or n.type == "class_declaration":
                continue
            out.append(n)
            stack.extend(n.children)
        return sorted(out, key=lambda n: (n.start_byte, -n.end_byte))

    scopes = [_Scope([x for g in root.children if g.type == "global_statement" for x in inside(g)], raw, constants, "", [])]
    for n in _walk(root):
        if n.type in _SCOPES:
            scopes.append(_Scope(inside(n), raw, constants, _text(n.child_by_field_name("name"), raw), _params(n, raw)))
    return scopes


def _owner_type(node: Node, raw: bytes) -> str:
    current: Node | None = node
    while current is not None:
        if current.type in ("class_declaration", "record_declaration", "struct_declaration"):
            return _text(current.child_by_field_name("name"), raw)
        current = current.parent
    return ""


def extract_minimal_api(root: Node, raw: bytes, rel: str, stem: str, meta_of: Meta) -> list[dict[str, Any]]:
    """Points d'entrée ``MapGet``…, et ce qu'il faut pour les monter une fois tous les fichiers lus."""
    if not re.search(rb"\bMap[A-Z]\w*\s*(?:<[^>]*>)?\s*\(|RouteBuilder|RouteGroupBuilder", raw):
        return []
    constants = {m.group(1): m.group(2) for m in re.finditer(r'\b(?:const|static\s+readonly)\s+string\s+(\w+)\s*=\s*"([^"]*)"',
                                                           raw.decode("utf-8", errors="replace"))}
    methods = {}
    for n in _walk(root):
        if n.type in ("method_declaration", "local_function_statement"):
            methods.setdefault((_owner_type(n, raw), _text(n.child_by_field_name("name"), raw)), n)
    items: list[dict[str, Any]] = []
    for scope in _scopes(root, raw, constants):
        for node in scope.nodes:
            call = _call(node, raw)
            if call is None:
                continue
            name, receiver, args = call
            fn = node.named_children[0]
            line = (fn.named_children[-1] if fn.type == "member_access_expression" else fn).start_point[0] + 1
            place = {"path": rel, "start_line": line, "end_line": line}
            if (verb := _VERB_RE.match(name)) and len(args) >= 2:
                route = _string(args[0], raw, constants)
                prefix, access, from_param = scope.origin(receiver)
                owner = _owner_type(node, raw) or stem
                handler = _value(args[-1])
                details: dict[str, Any] = {"method": verb.group(1).upper(),
                                           "route": join_route(prefix, UNKNOWN_SEGMENT if route is None else route)}
                if handler.type in ("identifier", "member_access_expression"):
                    target = _text(handler, raw)
                    symbol = target if "." in target else f"{owner}.{target}"
                    symbol = ".".join(symbol.split(".")[-2:])
                    details["handler"] = {"symbol": symbol}
                    decl = methods.get((symbol.split(".")[0], symbol.split(".")[-1])) or methods.get(("", target))
                    if decl is not None:
                        attrs = " ".join(_text(c, raw) for c in decl.children if c.type == "attribute_list")
                        details |= meta_of(decl, raw, attrs, "")
                        details["handler"]["line"] = decl.start_point[0] + 1
                else:
                    symbol = f"{owner}.lambda"
                    details["handler"] = {"from": handler.start_point[0] + 1, "to": handler.end_point[0] + 1}
                    attrs = " ".join(_text(c, raw) for c in handler.children if c.type == "attribute_list")
                    details |= meta_of(handler, raw, attrs, "")
                errors = []
                own = None
                if "Redirect(" in _text(handler, raw) and any(step == "ExcludeFromDescription" for step, _a in _chain(node, raw)):
                    continue  # renvoi vers la page de documentation, que l'auteur retire lui-même de l'API
                for step, step_args in _chain(node, raw):
                    own = own or _access(step, step_args, raw, "method")
                    if step in ("WithSummary", "WithDescription") and step_args and (step == "WithSummary" or "summary" not in details):
                        if text := _string(step_args[0], raw, constants):
                            details["summary"] = text
                    elif step in ("Produces", "ProducesProblem", "ProducesValidationProblem"):
                        code = re.search(r"\b([45]\d\d)\b|Status([45]\d\d)", " ".join(_text(a, raw) for a in step_args))
                        if code or step == "ProducesValidationProblem":
                            errors.append((code.group(1) or code.group(2)) if code else "400")
                if errors:
                    details["errors"] = list(dict.fromkeys([*errors, *details.get("errors", [])]))
                if own or (access and not details.get("access")):
                    details["access"] = own or access
                if from_param and scope.name:
                    details["mounted_by"] = scope.name
                items.append({"kind": "aspnet_minimal_api", "symbol": symbol, **place, "details": details})
            elif name == "MapGrpcService":
                continue
            elif _MOUNT_NAME_RE.match(name) and name != "MapGroup" and not _VERB_RE.match(name):
                static_call = receiver is None or (receiver.type == "identifier" and _text(receiver, raw)[:1].isupper())
                chained = next((a for step, step_args in _chain(node, raw) if (a := _access(step, step_args, raw, "group"))), None)
                for via, target in (("receiver", None if static_call else receiver), ("argument", _value(args[0]) if args else None)):
                    if target is None:
                        continue
                    prefix, access, from_param = scope.origin(target)
                    items.append({"kind": MOUNT_KIND, "symbol": name, **place, "details": {
                        "via": via, "prefix": prefix, "access": chained or access, "mounted_by": scope.name if from_param else ""}})
    for (owner, name), node in methods.items():
        params = _params(node, raw)
        if params and any(t in params[0][1] for t in _ROUTE_BUILDERS):
            line = node.start_point[0] + 1
            items.append({"kind": METHOD_KIND, "symbol": name, "path": rel, "start_line": line, "end_line": line,
                          "details": {"extension": bool(re.search(r"\bthis\b", params[0][1]))}})
    return items


def resolve_mounts(endpoints: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Donne à chaque route le préfixe et le contrôle d'accès du groupe où sa méthode d'extension est appelée."""
    if not any(e["kind"] in (MOUNT_KIND, METHOD_KIND) or (e.get("details") or {}).get("mounted_by") for e in endpoints):
        return endpoints
    extension = {e["symbol"]: e["details"]["extension"] for e in endpoints if e["kind"] == METHOD_KIND}
    sites: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in endpoints:
        if e["kind"] == MOUNT_KIND and e["symbol"] in extension:
            sites[e["symbol"]].append(e)

    def mounts(name: str, depth: int, seen: frozenset[str]) -> list[tuple[str, dict[str, Any] | None]]:
        found: dict[str, tuple[str, dict[str, Any] | None]] = {}
        places: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
        for s in sites.get(name, []):
            places[(s["path"], s["start_line"])].append(s)
        for group in places.values():
            wanted = "receiver" if extension.get(name) else "argument"
            site = next((s for s in group if s["details"]["via"] == wanted), group[0])["details"]
            outer = site["mounted_by"]
            above = mounts(outer, depth + 1, seen | {outer}) if outer and outer not in seen and depth < _MAX_DEPTH else []
            for prefix, access in above or [("", None)]:
                full = join_route(prefix, site["prefix"])
                found.setdefault(full, (full, site["access"] or access))
        return list(found.values())

    out = []
    for e in endpoints:
        if e["kind"] in (MOUNT_KIND, METHOD_KIND):
            continue
        name = (e.get("details") or {}).get("mounted_by")
        if not name:
            out.append(e)
            continue
        details = {k: v for k, v in e["details"].items() if k != "mounted_by"}
        for prefix, access in mounts(name, 0, frozenset({name}))[:_MAX_PATHS] or [("", None)]:
            shown = {**details, "route": join_route(prefix, details["route"])}
            if access and not shown.get("access"):
                shown["access"] = access
            out.append({**e, "details": shown})
    return out


# --- Contrôleurs MVC sans attribut de route -------------------------------------------------------------

_ACTION_RESULT_RE = re.compile(r"\b(?:I?ActionResult|ViewResult|PartialViewResult|JsonResult|RedirectResult|RedirectToActionResult|"
                               r"FileResult|ContentResult|IHttpActionResult|HttpResponseMessage)\b")


def conventional_route(controller: str, action: str, class_attrs: str, bases: str) -> str | None:
    """Route par convention ``{controller}/{action}`` ; ``None`` si le contrôleur exige un attribut."""
    if not controller.endswith("Controller") or re.search(r"\bApiController\b", class_attrs):
        return None
    name = controller.removesuffix("Controller")
    if re.search(r"\bApiController\b", bases):  # Web API 2 : le verbe choisit l'action
        return join_route("api", name)
    area = re.search(r'\bArea\s*\(\s*"([^"]+)"', class_attrs)
    return join_route(area.group(1) if area else "", name, "" if action == "Index" else action)


def is_action(member: Node, raw: bytes, attrs: str) -> bool:
    """Une méthode publique qui rend un résultat MVC répond, même sans ``[HttpGet]``."""
    modifiers = {_text(c, raw) for c in member.children if c.type == "modifier"}
    returns = member.child_by_field_name("returns") or member.child_by_field_name("type")
    return ("public" in modifiers and not modifiers & {"static", "abstract"} and "NonAction" not in attrs
            and bool(_ACTION_RESULT_RE.search(_text(returns, raw))))


__all__ = ["METHOD_KIND", "MOUNT_KIND", "conventional_route", "extract_minimal_api", "is_action", "join_route", "resolve_mounts"]
