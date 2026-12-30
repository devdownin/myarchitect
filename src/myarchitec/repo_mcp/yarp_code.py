"""Routes YARP écrites en C# : ``RouteConfig`` et ``ClusterConfig`` chargés en mémoire, et ``MapForwarder``.

Chaque chemin public est rapproché de l'adresse de son groupe de serveurs : une adresse écrite dans le code, ou la clé de
configuration qui la contient. Une adresse calculée autrement n'est pas devinée : la route est rendue sans adresse.
"""

from __future__ import annotations

from collections.abc import Iterator
import re
from typing import Any, Final

from tree_sitter import Language, Node, Parser
import tree_sitter_c_sharp as ts_csharp

from .csharp_routes import _call, _string, _text, _value, _walk

_LANG: Final = Language(ts_csharp.language())
_CONST_RE = re.compile(r'\b(?:const|static\s+readonly)\s+string\s+(\w+)\s*=\s*"([^"]*)"')
_CONFIG_RE = re.compile(r'(?:[Cc]onfig\w*\s*(?:\[|\.\s*Get(?:Value(?:<string\??>)?|ConnectionString|RequiredSection|Section)\s*\())\s*"([\w:.-]+)"')
_NEW = ("object_creation_expression", "implicit_object_creation_expression")


def uses_yarp(text: str) -> bool:
    return "RouteConfig" in text and "ClusterId" in text or "MapForwarder" in text


def _fields(node: Node, raw: bytes) -> dict[str, Node]:
    """``{propriété: valeur}`` de l'initialiseur d'un ``new X { … }``."""
    init = next((c for c in node.named_children if c.type == "initializer_expression"), None)
    return {_text(a.named_children[0], raw): a.named_children[-1] for a in (init.named_children if init else ())
            if a.type == "assignment_expression" and len(a.named_children) >= 2}


def _name(node: Node | None, raw: bytes, constants: dict[str, str]) -> str | None:
    if node is None:
        return None
    if m := re.fullmatch(r"nameof\(\s*(?:\w+\.)*(\w+)\s*\)", _text(node, raw)):
        return m[1]
    said = _string(node, raw, constants)
    return said if said is not None else constants.get(_text(node, raw).split(".")[-1])


def _typed(root: Node, raw: bytes, name: str) -> Iterator[Node]:
    for n in _walk(root):
        if n.type == "object_creation_expression" and _text(n.child_by_field_name("type"), raw).split(".")[-1] == name:
            yield n


def _address(node: Node, raw: bytes, constants: dict[str, str], locals_: dict[str, Node], depth: int = 0) -> dict[str, Any]:
    """Où est l'adresse : ``line`` du texte qui l'écrit, ``key`` de configuration, ou rien si elle est calculée."""
    node = _value(node)
    said = _string(node, raw, constants)
    if said and "://" in said and node.type != "identifier":
        return {"line": node.start_point[0] + 1}
    if m := _CONFIG_RE.search(_text(node, raw)):
        return {"key": m[1]}
    if node.type == "postfix_unary_expression" and node.named_children:  # `adresse!`
        node = node.named_children[0]
    if node.type == "identifier" and depth < 3 and (origin := locals_.get(_text(node, raw))) is not None:
        return _address(origin, raw, constants, locals_, depth + 1)
    return {}


def yarp_routes(raw: bytes) -> list[dict[str, Any]]:
    """``[{path, at, line?, key?}]`` : chemin public, ligne de la route, et place de l'adresse quand elle est écrite."""
    text = raw.decode("utf-8", errors="replace")
    if not uses_yarp(text):
        return []
    root = Parser(_LANG).parse(raw).root_node
    constants = dict(_CONST_RE.findall(text))
    locals_: dict[str, Node] = {}
    twice: set[str] = set()
    for n in _walk(root):
        if n.type == "variable_declarator" and len(n.named_children) >= 2:
            name = _text(n.named_children[0], raw)
            twice |= {name} & set(locals_)
            locals_[name] = n.named_children[-1]
    for name in twice:  # deux variables du même nom : on ne choisit pas
        locals_.pop(name)

    addresses: dict[str, list[dict[str, Any]]] = {}
    for cluster in _typed(root, raw, "ClusterConfig"):
        fields = _fields(cluster, raw)
        cid = _name(fields.get("ClusterId"), raw, constants)
        servers = fields.get("Destinations")
        if cid is None or servers is None:
            continue
        for n in _walk(servers):
            if n.type in _NEW and (address := _fields(n, raw).get("Address")) is not None:
                addresses.setdefault(cid, []).append(_address(address, raw, constants, locals_))
    out: list[dict[str, Any]] = []
    for route in _typed(root, raw, "RouteConfig"):
        fields = _fields(route, raw)
        match = fields.get("Match")
        path = _name(_fields(match, raw).get("Path"), raw, constants) if match is not None and match.type in _NEW else None
        if path is None:
            continue
        cid = _name(fields.get("ClusterId"), raw, constants)
        found = addresses.get(cid or "") or [{}]
        out += [{"path": "/" + path.lstrip("/"), "at": route.start_point[0] + 1, **a} for a in found]
    for n in _walk(root):
        call = _call(n, raw)
        if call and call[0] == "MapForwarder" and len(call[2]) >= 2 and (path := _name(_value(call[2][0]), raw, constants)) is not None:
            out.append({"path": "/" + path.lstrip("/"), "at": n.start_point[0] + 1, **_address(call[2][1], raw, constants, locals_)})
    return out


__all__ = ["uses_yarp", "yarp_routes"]
