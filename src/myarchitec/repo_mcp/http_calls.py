"""Appels HTTP sortants d'un composant Java, C# ou Python : verbe, adresse, donnée envoyée, donnée attendue.

L'adresse est reconstituée depuis le code et la configuration. Une partie calculée devient ``{}`` ; un appel dont l'hôte reste
inconnu est rendu avec ``host=""`` et ne donnera jamais d'écart.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
import re
from typing import Any
from urllib.parse import urljoin

from tree_sitter import Node
import yaml

from .code_types import parse, split_generic, text_of, walk
from .kafka_topics import blank_java_comments

UNREAD = "{}"
_CONFIG_RE = re.compile(r"(?:^|/)(?:application|bootstrap)[^/]*\.(?:ya?ml|properties)$|(?:^|/)appsettings[^/]*\.json$", re.I)
_JAVA_CLIENT_RE = re.compile(r"RestTemplate|WebClient|RestClient|@FeignClient|@HttpExchange|@(?:Get|Post|Put|Delete|Patch)Exchange|io\.micronaut\.http\.client")
_CS_CLIENT_RE = re.compile(r"HttpClient|\bRefit\b|\bRestEase\b|HttpRequestMessage")
_PY_CLIENT_RE = re.compile(r"^\s*(?:import|from)\s+(?:requests|httpx)\b", re.M)
_CONST_RE = re.compile(r"\b(?:static\s+final\s+String|const\s+string|static\s+readonly\s+string)\s+(\w+)\s*=\s*\"([^\"]*)\"\s*;")
_VALUE_RE = re.compile(r"@Value\(\s*\"([^\"]*)\"\s*\)\s*(?:(?:private|protected|public|final|static)\s+)*String\s+(\w+)")
_VERBS = ("get", "post", "put", "delete", "patch")
_TEMPLATE = {"getForObject": "GET", "getForEntity": "GET", "postForObject": "POST", "postForEntity": "POST", "postForLocation": "POST", "put": "PUT", "delete": "DELETE",
             "patchForObject": "PATCH", "exchange": ""}


@dataclass
class Call:
    verb: str  # vide : non lu
    url: str
    path: str
    line: int
    response: str | None = None
    request: str | None = None
    host: str = ""  # hôte écrit dans l'annotation : l'URL ne le porte pas


@dataclass
class Settings:
    """Configuration et constantes d'un composant, telles que son code les nomme."""

    values: dict[str, str] = field(default_factory=dict)
    constants: dict[str, set[str]] = field(default_factory=dict)

    @staticmethod
    def key(raw: str) -> str:
        return re.sub(r"[_\-]", "", raw.replace(":", ".").replace("__", ".")).lower()

    def read(self, path: str, text: str) -> None:
        if _CONFIG_RE.search(path):
            for k, v in _flat(path, text):
                self.values.setdefault(self.key(k), v)
        elif path.endswith((".java", ".cs")):
            for m in _CONST_RE.finditer(text):
                self.constants.setdefault(m[1], set()).add(m[2])

    def get(self, key: str, depth: int = 0) -> str | None:
        value = self.values.get(self.key(key))
        return self.fill(value, depth + 1) if value is not None else None

    def fill(self, text: str, depth: int = 0) -> str:
        """``${orders.url:http://orders}`` : la valeur du dépôt, sinon celle de repli."""
        def one(m: re.Match[str]) -> str:
            found = self.get(m[1], depth) if depth < 5 else None
            return found if found is not None else self.fill(m[2], depth + 1) if m[2] is not None and depth < 5 else UNREAD
        return re.sub(r"\$\{([^:{}]+)(?::((?:[^{}]|\{[^{}]*\})*))?\}", one, text)

    def by_tail(self, name: str) -> str | None:
        """Adresse portée par la seule clé qui finit par ce nom : ``options.Value.OrdersUrl``."""
        tail = self.key(name)
        found = {v for k, v in self.values.items() if k.rpartition(".")[2] == tail and "://" in v}
        return self.fill(found.pop()) if len(found) == 1 and len(tail) > 3 else None

    def constant(self, name: str) -> str | None:
        found = self.constants.get(name, set())
        return next(iter(found)) if len(found) == 1 else None


def _flat(path: str, text: str) -> Iterator[tuple[str, str]]:
    if path.endswith(".properties"):
        for m in re.finditer(r"^\s*([\w.\-\[\]]+)\s*[=:]\s*(.*?)\s*$", text, re.M):
            yield m[1], m[2]
        return
    try:
        docs = list(yaml.safe_load_all(text.lstrip("\ufeff") if not path.endswith(".json") else re.sub(r"^\s*//.*$", "", text.lstrip("\ufeff"), flags=re.M).replace("\t", " ")))
    except yaml.YAMLError:
        return
    stack: list[tuple[str, Any]] = [("", d) for d in reversed(docs)]
    while stack:
        prefix, node = stack.pop()
        if isinstance(node, dict):
            stack += [(f"{prefix}.{k}" if prefix else str(k), v) for k, v in node.items()]
        elif isinstance(node, (str, int, float)) and not isinstance(node, bool):
            yield prefix, str(node)


def _args(call: Node | None) -> list[Node]:
    node = call.child_by_field_name("arguments") or next((c for c in call.children if c.type == "argument_list"), None) if call is not None else None
    return [c.named_children[-1] if c.type == "argument" and c.named_children else c for c in (node.named_children if node else ()) if "comment" not in c.type]


class _Scope:
    """Ce que valent les noms au point d'un appel : variables de la méthode, champs de la classe, configuration."""

    def __init__(self, root: Node, text: str, settings: Settings) -> None:
        self.settings = settings
        self.fields: dict[str, Node] = {}
        self.types: dict[str, str] = {}
        self.injected = {m[2]: settings.fill(m[1]) for m in _VALUE_RE.finditer(text)}
        for n in walk(root):
            if n.type in ("field_declaration", "constant_declaration"):
                holder = n if n.type != "field_declaration" or n.child_by_field_name("type") else next((c for c in n.children if c.type == "variable_declaration"), n)
                self._declare(holder, self.fields, self.types)
            elif n.type == "property_declaration":
                self.types[text_of(n.child_by_field_name("name"))] = text_of(n.child_by_field_name("type"))
            elif n.type == "assignment_expression" and (left := text_of(n.child_by_field_name("left")).removeprefix("this.")) and re.fullmatch(r"_?\w+", left):
                right = n.child_by_field_name("right")
                if right is not None and text_of(right) != left:
                    self.fields.setdefault(left, right)
                elif right is not None and left in self.injected:
                    continue

    @staticmethod
    def _declare(node: Node, values: dict[str, Node], types: dict[str, str]) -> None:
        kind = text_of(node.child_by_field_name("type"))
        for d in node.children:
            if d.type != "variable_declarator":
                continue
            name = text_of(d.child_by_field_name("name"))
            value = d.child_by_field_name("value") or (d.named_children[-1] if len(d.named_children) > 1 else None)
            if value is not None:
                values[name] = value
                if kind in ("var", "") and value.type == "object_creation_expression":
                    kind = text_of(value.child_by_field_name("type"))
            if kind not in ("var", ""):
                types[name] = kind

    def local(self, at: Node) -> tuple[dict[str, Node], dict[str, str]]:
        values: dict[str, Node] = {}
        types: dict[str, str] = {}
        node = at.parent
        while node is not None and node.type not in ("method_declaration", "constructor_declaration", "local_function_statement"):
            node = node.parent
        for n in walk(node) if node is not None else ():
            if n.type in ("local_variable_declaration", "variable_declaration") and n.start_byte < at.start_byte:
                self._declare(n, values, types)
            elif n.type in ("formal_parameter", "parameter"):
                types[text_of(n.child_by_field_name("name"))] = text_of(n.child_by_field_name("type"))
        return values, types

    def text(self, node: Node | None, values: Mapping[str, Node], depth: int = 0) -> str:
        """Le texte que vaut une expression ; ``{}`` à la place de ce qui est calculé."""
        if node is None or depth > 12:
            return UNREAD
        kind = node.type

        def sub(n: Node | None) -> str:
            return self.text(n, values, depth + 1)

        if kind in ("string_literal", "verbatim_string_literal", "raw_string_literal"):
            return re.sub(r'^@?"+|"+$', "", text_of(node))
        if kind == "interpolated_string_expression":
            return "".join(sub(next((x for x in c.named_children if x.type != "interpolation_brace"), None)) if c.type == "interpolation" else text_of(c)
                           for c in node.children if c.type in ("interpolation", "string_content", "escape_sequence"))
        if kind == "binary_expression":
            return sub(node.child_by_field_name("left")) + sub(node.child_by_field_name("right")) if "+" in [text_of(c) for c in node.children] else UNREAD
        if kind in ("parenthesized_expression", "postfix_unary_expression", "await_expression"):
            return sub(node.named_children[0] if node.named_children else None)
        if kind in ("object_creation_expression", "implicit_object_creation_expression"):
            args = _args(node)
            if kind.startswith("implicit") or re.search(r"\b(?:URI|URL|Uri)$", text_of(node.child_by_field_name("type"))):
                if len(args) == 2 and "UriKind" not in text_of(args[1]) and args[0].type != "string_literal":
                    return _join(sub(args[0]), sub(args[1]))
                return sub(args[0]) if args else UNREAD
            return UNREAD
        if kind == "element_access_expression":
            return self.settings.get("".join(re.findall(r'"([^"]*)"', text_of(node)))) or UNREAD
        if kind in ("identifier", "field_access", "member_access_expression"):
            raw = text_of(node)
            name = raw.removeprefix("this.")
            if name in values and depth < 10 and not (values[name].start_byte <= node.start_byte <= values[name].end_byte):
                return sub(values[name])
            if name in self.injected:
                return self.injected[name]
            if name in self.fields and not (self.fields[name].start_byte <= node.start_byte <= self.fields[name].end_byte):
                found = sub(self.fields[name])
                if found != UNREAD:
                    return found
                source = text_of(self.fields[name])
                if source in self.injected:
                    return self.injected[source]
            tail = name.rpartition(".")[2]
            return self.settings.constant(tail) or (self.settings.by_tail(tail) if "." in name else None) or UNREAD
        if kind in ("method_invocation", "invocation_expression"):
            fn = node.child_by_field_name("function")
            name = text_of(node.child_by_field_name("name")) if kind == "method_invocation" else re.sub(r"<.*$", "", text_of(fn), flags=re.S).rpartition(".")[2]
            owner = node.child_by_field_name("object") if kind == "method_invocation" else (fn.child_by_field_name("expression") if fn is not None else None)
            args = _args(node)
            if name in ("GetValue", "GetSection", "getProperty", "GetEnvironmentVariable", "GetConnectionString", "GetRequiredValue") and args:
                return self.settings.get(sub(args[0])) or (sub(args[1]) if len(args) > 1 else UNREAD)
            if name in ("create", "fromUriString", "fromHttpUrl", "fromPath", "of", "valueOf", "ToString") and args:
                return sub(args[0])
            if name in ("path", "pathSegment", "replacePath"):
                before = sub(owner)
                base = "" if owner is None or owner.type == "identifier" and before == UNREAD else before
                return base + "".join(("/" if name == "pathSegment" else "") + sub(a) for a in args)
            if name in ("queryParam", "queryParams", "build", "buildAndExpand", "encode", "expand", "toUri", "toUriString", "toString", "trim", "strip", "queryParamIfPresent", "TrimEnd",
                        "ToString", "scheme"):
                return sub(owner)
            if name in ("format", "Format", "formatted") and (args or owner is not None):
                return re.sub(r"%\w|\{\d[^}]*\}", UNREAD, sub(args[0]) if name != "formatted" else sub(owner))
            if re.match(r"get[A-Z]\w*$", name) and not args:
                return self.settings.by_tail(name[3:]) or UNREAD
            if owner is not None and owner.type == "identifier" and not args:
                return self.settings.by_tail(name) or UNREAD
        return UNREAD

    def type_of(self, node: Node | None, values: Mapping[str, Node], types: Mapping[str, str]) -> str | None:
        """Le type déclaré d'une donnée envoyée ; ``None`` quand il faudrait suivre un appel."""
        if node is None:
            return None
        if node.type == "object_creation_expression":
            kind = text_of(node.child_by_field_name("type"))
            if re.match(r"(?:HttpEntity|RequestEntity|StringContent)\b", kind):
                args = _args(node)
                return self.type_of(args[0], values, types) if args else None
            return kind
        if node.type in ("identifier", "field_access"):
            name = text_of(node).removeprefix("this.")
            found = types.get(name) or self.types.get(name)
            if found and re.match(r"(?:HttpEntity|RequestEntity|StringContent|HttpContent)\b", found):
                inner = split_generic(found)[1]
                return inner[0] if inner else self.type_of(values.get(name), values, types)
            return found
        if node.type in ("method_invocation", "invocation_expression"):
            raw = text_of(node)
            if m := re.match(r"(?:\w+\.)*(\w+)\.(?:just|fromValue|fromObject|Serialize|SerializeObject|Create)\s*\(", raw):
                args = _args(node)
                return self.type_of(args[0], values, types) if m[1] in ("Mono", "BodyInserters", "JsonSerializer", "JsonConvert", "JsonContent") and args else None
            if m := re.match(r"([A-Z]\w*)\.(?:builder|newBuilder)\(\)", raw):
                return m[1]
        return None


def _join(base: str, relative: str) -> str:
    """Règle de ``HttpClient`` : un chemin qui commence par « / » remplace celui de l'adresse de base."""
    if "://" in relative or not base:
        return relative
    scheme, sep, rest = base.partition("://")
    return urljoin(f"http://{rest}", relative.replace(UNREAD, "%7B%7D")).replace("%7B%7D", UNREAD).replace("http://", scheme + sep, 1) if sep else base.rstrip("/") + "/" + relative.lstrip("/")


def _class_literal(node: Node | None) -> str | None:
    """Le type attendu, écrit ``X.class`` ou ``ParameterizedTypeReference<X>`` ; vide quand il est déduit par le compilateur."""
    raw = text_of(node)
    if raw.endswith(".class"):
        return raw[:-6]
    m = re.search(r"ParameterizedTypeReference\s*<(.*)>\s*\(", raw, re.S)
    return m[1].strip() if m else None


def _annotated(mods: str, names: str) -> list[tuple[str, str]]:
    """``(annotation, premier chemin)`` ; un chemin qui n'est pas une chaîne vaut ``{}``."""
    out = []
    for m in re.finditer(rf"@({names})\b(?:\s*\(((?:[^()\"]|\"[^\"]*\")*)\))?", mods):
        body = m[2] or ""
        named = re.search(r"\b(?:value|path|url|uri)\s*=\s*\{?\s*(\"([^\"]*)\"|[\w.]+)", body)
        bare = re.match(r"\s*\{?\s*(\"([^\"]*)\"|[A-Za-z_][\w.]*(?=\s*(?:[,)}]|$)))", body)
        got = named or bare
        out.append((m[1], (got[2] if got[2] is not None else UNREAD) if got else ""))
    return out


def _java_interface(node: Node, rel: str, settings: Settings, bases: Mapping[str, str]) -> Iterator[Call]:
    """Client déclaré par une interface : Feign, ``@HttpExchange`` de Spring, ``@Client`` de Micronaut."""
    mods = " ".join(text_of(c) for c in node.children if c.type == "modifiers")
    feign = re.search(r"@(?:FeignClient|Client)\s*\(((?:[^()\"]|\"[^\"]*\")*)\)", mods)
    exchange = _annotated(mods, "HttpExchange")
    if not feign and not exchange and not re.search(r"@(?:Get|Post|Put|Delete|Patch)Exchange", text_of(node)):
        return
    body = feign[1] if feign else ""

    def attribute(*names: str) -> str:
        return next((m[1] for n in names if (m := re.search(rf"\b{n}\s*=\s*\"([^\"]*)\"", body))), "")

    first = re.match(r"\s*\"([^\"]*)\"", body)
    url = settings.fill(attribute("url"))
    host = settings.fill(attribute("name", "value", "id") or (first[1] if first else "")).strip("/")
    if "://" in host:
        url, host = host, ""
    known = bases.get(text_of(node.child_by_field_name("name")), "") if not feign else ""
    base = (url if "://" in url else known.rstrip("/")) + _slashed(settings.fill(attribute("path"))) + _slashed(exchange[0][1] if exchange else "")
    base += _slashed(next((p for _a, p in _annotated(mods, "RequestMapping")), ""))
    for member in (node.child_by_field_name("body") or node).children:
        if member.type != "method_declaration":
            continue
        m = " ".join(text_of(c) for c in member.children if c.type == "modifiers")
        found = _annotated(m, "(?:Get|Post|Put|Delete|Patch|Request)Mapping|(?:Get|Post|Put|Delete|Patch)Exchange|Get|Post|Put|Delete|Patch")
        if not found:
            continue
        name, path = found[0]
        verb = re.sub(r"Mapping|Exchange", "", name).upper()
        if verb == "REQUEST":
            verb = v[1] if (v := re.search(r"\bmethod\s*=\s*\{?\s*(?:RequestMethod\.)?(\w+)", m)) else ""
        sent = None
        for p in (member.child_by_field_name("parameters") or member).children:
            if p.type == "formal_parameter":
                marks = " ".join(text_of(c) for c in p.children if c.type == "modifiers")
                if "@RequestBody" in marks or "@Body" in marks or not marks.replace("final", "").strip() and verb in ("POST", "PUT", "PATCH") and "io.micronaut" not in body:
                    sent = text_of(p.child_by_field_name("type"))
        yield Call(verb, base + _slashed(settings.fill(path)), rel, member.start_point[0] + 1, _answer(text_of(member.child_by_field_name("type"))), sent, host if "://" not in base else "")


def _slashed(path: str) -> str:
    return "/" + path.strip("/") if path.strip("/") else ""


def _answer(raw: str) -> str | None:
    return None if raw in ("void", "Void", "") else raw


def _java_calls(root: Node, text: str, rel: str, settings: Settings, base: str, bases: Mapping[str, str]) -> Iterator[Call]:
    scope = _Scope(root, text, settings)
    mine = {c for n in walk(root) if n.type == "method_invocation" and text_of(n.child_by_field_name("name")) in ("baseUrl", "rootUri")
            for a in _args(n)[:1] for c in [scope.text(a, scope.local(n)[0])]} - {UNREAD}
    base = mine.pop() if len(mine) == 1 else "" if mine else base
    for n in walk(root):
        if n.type == "interface_declaration":
            yield from _java_interface(n, rel, settings, bases)
        if n.type != "method_invocation":
            continue
        name, args = text_of(n.child_by_field_name("name")), _args(n)
        owner = n.child_by_field_name("object")
        if name in _TEMPLATE and args and owner is not None:
            values, types = scope.local(n)
            holder = text_of(owner).removeprefix("this.")
            if (types.get(holder) or scope.types.get(holder)) not in ("RestTemplate", "RestOperations", "TestRestTemplate"):
                continue
            verb, sent, got = _TEMPLATE[name], None, None
            if name == "exchange":
                verb = v[1] if len(args) > 1 and (v := re.search(r"HttpMethod\.(\w+)", text_of(args[1]))) else ""
                sent = scope.type_of(args[2], values, types) if len(args) > 2 else None
                got = _class_literal(args[3]) if len(args) > 3 else None
            elif verb == "GET":
                got = _class_literal(args[1]) if len(args) > 1 else None
            elif verb != "DELETE":
                sent = scope.type_of(args[1], values, types) if len(args) > 1 else None
                got = _class_literal(args[2]) if len(args) > 2 and name != "put" else None
            yield Call(verb, _full(base, scope.text(args[0], values)), rel, args[0].start_point[0] + 1, got, sent)
        elif name == "uri" and args and owner is not None and owner.type == "method_invocation":
            before = text_of(owner.child_by_field_name("name"))
            verb = before.upper() if before in _VERBS else v[1] if before == "method" and (v := re.search(r"HttpMethod\.(\w+)", text_of(owner))) else ""
            if not verb and before != "method":
                continue
            values, types = scope.local(n)
            target = args[0]
            if target.type == "lambda_expression":
                target = target.child_by_field_name("body") or target
            sent = got = None
            up, last = n.parent, n
            while up is not None and up.type == "method_invocation" and up.child_by_field_name("object") == last:
                step, given = text_of(up.child_by_field_name("name")), _args(up)
                literal = _class_literal(given[-1]) if given else None
                if step in ("bodyToMono", "toEntity", "body") and literal is not None and (step != "body" or len(given) == 1):
                    got = literal or None
                elif step in ("bodyToFlux", "toEntityList") and literal:
                    got = f"List<{literal}>"
                elif step in ("bodyValue", "body", "syncBody") and given:
                    sent = scope.type_of(given[0], values, types)
                    sent = split_generic(sent)[1][0] if sent and split_generic(sent)[0] in ("Mono", "Flux") and split_generic(sent)[1] else sent
                last, up = up, up.parent
            yield Call(verb, _full(base, scope.text(target, values)), rel, args[0].start_point[0] + 1, got, sent)


def _full(base: str, path: str) -> str:
    if "://" in path or not base or path.startswith(UNREAD):
        return path
    return base.rstrip("/") + "/" + path.lstrip("/")


_CS_CALLS = re.compile(r"^(Get|Post|Put|Patch|Delete)(FromJson|AsJson|String|Stream|ByteArray)?Async$")
_CS_READS = re.compile(r"\b(?:ReadFromJsonAsync|ReadAsAsync|ReadContentAs|Deserialize(?:Async)?|DeserializeObject)\s*<((?:[^<>()]|<[^<>()]*>)+)>")


def _cs_name(node: Node) -> tuple[str, str | None, Node | None]:
    """``(méthode, type entre chevrons, récepteur)`` d'un appel C#."""
    fn = node.child_by_field_name("function")
    called = fn.child_by_field_name("name") if fn is not None and fn.type == "member_access_expression" else fn
    generic = next((c for c in called.children if c.type == "type_argument_list"), None) if called is not None and called.type == "generic_name" else None
    return re.sub(r"<.*$", "", text_of(called), flags=re.S), text_of(generic)[1:-1] if generic is not None else None, fn.child_by_field_name("expression") if fn is not None else None


def cs_clients(text: str, settings: Settings) -> dict[str, str]:
    """``{classe, interface ou nom du client: adresse de base}`` : ``AddHttpClient``, ``AddRefitClient``, ``RestService.For``, ``RestClient.For``."""
    if not re.search(r"Add(?:HttpClient|RefitClient)\b|\bRest(?:Client|Service)\.For\s*<", text):
        return {}
    root = parse(".cs", text.encode())
    scope, out = _Scope(root, text, settings), {}
    for n in walk(root):
        if n.type != "invocation_expression":
            continue
        name, generic, holder = _cs_name(n)
        if name == "For" and generic and text_of(holder) in ("RestClient", "RestService"):
            values, args = scope.local(n)[0], _args(n)
            address = scope.text(args[0], values) if args else UNREAD
            if "://" not in address and args:  # un ``HttpClient`` déjà réglé
                made = values.get(text_of(args[0]), args[0])
                address = next((scope.text(a.child_by_field_name("right"), values) for a in walk(made)
                                if a.type == "assignment_expression" and text_of(a.child_by_field_name("left")).endswith("BaseAddress")), UNREAD)
            if address != UNREAD:
                out[generic.rpartition(".")[2]] = address
        if name not in ("AddHttpClient", "AddRefitClient"):
            continue
        top = n
        while top.parent is not None and top.parent.type in ("member_access_expression", "invocation_expression"):
            top = top.parent
        written = next((_args(n)[0] for _ in (0,) if _args(n)), None)
        names = [x.rpartition(".")[2] for x in split_generic(f"X<{generic}>")[1]] if generic else []
        if written is not None and written.type == "string_literal":
            names.append(scope.text(written, {}))
        for a in walk(top):
            if a.type == "assignment_expression" and text_of(a.child_by_field_name("left")).endswith("BaseAddress"):
                found = scope.text(a.child_by_field_name("right"), scope.local(a)[0])
                out.update({x: found for x in names if found != UNREAD})
    return out


def _cs_calls(root: Node, text: str, rel: str, settings: Settings, clients: Mapping[str, str]) -> Iterator[Call]:
    scope = _Scope(root, text, settings)
    for node in walk(root):
        if node.type not in ("class_declaration", "interface_declaration", "record_declaration"):
            continue
        owner = text_of(node.child_by_field_name("name"))
        base = clients.get(owner, "")
        body = text_of(node)
        if not base and (named := re.search(r"\bCreateClient\(\s*\"([^\"]+)\"", body)):
            base = clients.get(named[1], "")
        if node.type == "interface_declaration":
            for member in (node.child_by_field_name("body") or node).children:
                attrs = " ".join(text_of(c) for c in member.children if c.type == "attribute_list")
                if member.type != "method_declaration" or not (m := re.search(r"\b(Get|Post|Put|Patch|Delete)\b(?:\s*\(\s*\"([^\"]*))?", attrs)):
                    continue
                route = (m[2] or "").rstrip("\\")
                params = [p for p in (member.child_by_field_name("parameters") or member).children if p.type == "parameter"]
                sent = next((text_of(p.child_by_field_name("type")) for p in params if re.search(r"\[Body\b", text_of(p))), None)
                loose = [p for p in params if "[" not in text_of(p).split(text_of(p.child_by_field_name("type")))[0] and f"{{{text_of(p.child_by_field_name('name'))}" not in route
                         and "CancellationToken" not in text_of(p)]
                if sent is None and m[1] in ("Post", "Put", "Patch") and len(loose) == 1:
                    sent = text_of(loose[0].child_by_field_name("type"))
                got = re.sub(r"^(?:Task|ValueTask)$", "", text_of(member.child_by_field_name("returns")))
                yield Call(m[1].upper(), _base(base, route, refit=True), rel, member.start_point[0] + 1, got or None, sent)
            continue
        local_base = {scope.text(a.child_by_field_name("right"), scope.local(a)[0]) for a in walk(node)
                      if a.type == "assignment_expression" and re.search(r"(?:^|\.)BaseAddress$", text_of(a.child_by_field_name("left")))} - {UNREAD}
        if len(local_base) == 1:
            base = local_base.pop()
        for n in walk(node):
            if n.type == "object_creation_expression" and text_of(n.child_by_field_name("type")).endswith("HttpRequestMessage"):
                args = _args(n)
                verb = re.search(r"HttpMethod\.(\w+)", text_of(args[0])) if args else None
                if verb and len(args) > 1:
                    yield Call(verb[1].upper(), _base(base, scope.text(args[1], scope.local(n)[0])), rel, n.start_point[0] + 1)
                continue
            if n.type != "invocation_expression":
                continue
            name, generic, receiver = _cs_name(n)
            args = _args(n)
            if not (m := _CS_CALLS.match(name)) or not args or receiver is None:
                continue
            values, types = scope.local(n)
            holder = text_of(receiver).removeprefix("this.").split(".")[0]
            known = types.get(holder) or scope.types.get(holder)
            if known is None:  # constructeur principal, ou variable tirée de la fabrique
                known = "HttpClient" if re.search(rf"\bHttpClient\s+{re.escape(holder)}\b", text) or "CreateClient" in text_of(values.get(holder)) else ""
            if known.rstrip("?") != "HttpClient":
                continue
            sent = got = None
            if m[2] == "AsJson":
                sent = generic if generic and "," not in generic else scope.type_of(args[1], values, types) if len(args) > 1 else None
            elif m[1] in ("Post", "Put", "Patch") and len(args) > 1:
                sent = scope.type_of(args[1], values, types)
            if m[2] == "FromJson":
                got = generic
            else:
                around = n.parent
                while around is not None and around.type not in ("method_declaration", "local_function_statement"):
                    around = around.parent
                raw = text_of(around)
                reads = _CS_READS.findall(raw)
                if len(set(reads)) == 1 and len(re.findall(r"\b(?:Get|Post|Put|Patch|Delete|Send)\w*Async\s*[<(]", raw)) == 1:
                    got = reads[0]
            yield Call(m[1].upper(), _base(base, scope.text(args[0], values)), rel, n.start_point[0] + 1, got, sent)


def _base(base: str, path: str, *, refit: bool = False) -> str:
    if "://" in path or path.startswith(UNREAD) or not base:
        return path
    return base.rstrip("/") + "/" + path.lstrip("/") if refit else _join(base, path)


class _Python:
    def __init__(self, tree: ast.Module, settings: Settings) -> None:
        self.settings, self.names = settings, {}
        self.bases: dict[str, str] = {}
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], (ast.Name, ast.Attribute)):
                name = ast.unparse(n.targets[0])
                self.names[name] = None if name in self.names else n.value  # deux valeurs : aucune n'est retenue
        for name, value in list(self.names.items()):
            if isinstance(value, ast.Call) and re.search(r"(?:httpx\.)?(?:Async)?Client$", ast.unparse(value.func)):
                self.bases[name] = next((self.text(k.value) for k in value.keywords if k.arg == "base_url"), "")
            elif isinstance(value, ast.Call) and re.search(r"\bSession$", ast.unparse(value.func)):
                self.bases[name] = ""
        for n in ast.walk(tree):
            if isinstance(n, (ast.With, ast.AsyncWith)):
                for item in n.items:
                    if isinstance(item.context_expr, ast.Call) and item.optional_vars is not None and re.search(r"(?:Async)?Client$|\bSession$", ast.unparse(item.context_expr.func)):
                        self.bases[ast.unparse(item.optional_vars)] = next((self.text(k.value) for k in item.context_expr.keywords if k.arg == "base_url"), "")

    def text(self, node: ast.expr | None, depth: int = 0) -> str:
        if node is None or depth > 8:
            return UNREAD
        if isinstance(node, ast.Constant):
            return str(node.value)
        if isinstance(node, ast.JoinedStr):
            return "".join(self.text(v.value if isinstance(v, ast.FormattedValue) else v, depth + 1) for v in node.values)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return self.text(node.left, depth + 1) + self.text(node.right, depth + 1)
        if isinstance(node, (ast.Name, ast.Attribute)):
            value = self.names.get(ast.unparse(node))
            return self.text(value, depth + 1) if value is not None else UNREAD
        if isinstance(node, ast.BoolOp):
            return next((t for v in node.values if (t := self.text(v, depth + 1)) != UNREAD), UNREAD)
        if isinstance(node, ast.Call):
            called = ast.unparse(node.func)
            if called in ("os.getenv", "os.environ.get", "getenv", "environ.get") and len(node.args) > 1:
                return self.text(node.args[1], depth + 1)
            if called.endswith((".rstrip", ".strip")) and isinstance(node.func, ast.Attribute):
                return self.text(node.func.value, depth + 1).rstrip("/")
            if called.endswith(".format") and isinstance(node.func, ast.Attribute):
                return re.sub(r"\{[^}]*\}", UNREAD, self.text(node.func.value, depth + 1))
        return UNREAD


def _py_calls(text: str, rel: str, settings: Settings) -> Iterator[Call]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return
    scope = _Python(tree, settings)
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call) or not isinstance(n.func, ast.Attribute) or n.func.attr not in (*_VERBS, "request"):
            continue
        holder = ast.unparse(n.func.value)
        if holder not in ("requests", "httpx") and holder not in scope.bases:
            continue
        args, verb = list(n.args), n.func.attr.upper()
        if verb == "REQUEST":
            verb = scope.text(args.pop(0)).upper().replace(UNREAD, "") if args else ""
        url = args[0] if args else next((k.value for k in n.keywords if k.arg == "url"), None)
        if url is None:
            continue
        sent = next((k.value for k in n.keywords if k.arg == "json"), None)
        keys = [k.value for k in sent.keys if isinstance(k, ast.Constant)] if isinstance(sent, ast.Dict) and all(isinstance(k, ast.Constant) for k in sent.keys) else None
        yield Call(verb, _full(scope.bases.get(holder, ""), scope.text(url)), rel, n.lineno, request="json:" + ",".join(map(str, keys)) if keys else None)


def outgoing_calls(files: Sequence[str], shared: Sequence[str], read: Callable[[str], str]) -> list[Call]:
    """Appels d'un composant ; ``shared`` : fichiers des bibliothèques de son dépôt, lus pour les seuls clients qu'il enregistre."""
    settings = Settings()
    for path in sorted(files, key=lambda p: (len(p.rpartition("/")[2]), p)):  # `application.yml` avant `application-dev.yml`
        settings.read(path, read(path))
    out: list[Call] = []
    java = [p for p in files if p.endswith(".java")]
    proxies: dict[str, str] = {}
    bases = {found for p in java if re.search(r"\.(?:baseUrl|rootUri)\(", read(p)) for found in _java_bases(read(p), settings, proxies)}
    common = bases.pop() if len(bases) == 1 else ""
    clients: dict[str, str] = {}
    for p in files:
        if p.endswith(".cs"):
            clients.update(cs_clients(read(p), settings))
    for p in files:
        text = read(p)
        if p.endswith(".java") and _JAVA_CLIENT_RE.search(text):
            out += _java_calls(parse(".java", text.encode()), text, p, settings, common, proxies)
        elif p.endswith(".cs") and (_CS_CLIENT_RE.search(text) or any(c in text for c in clients)):
            out += _cs_calls(parse(".cs", blank_java_comments(text).encode()), text, p, settings, clients)
        elif p.endswith(".py") and _PY_CLIENT_RE.search(text):
            out += _py_calls(text, p, settings)
    sought = {c for c in clients if re.fullmatch(r"\w+", c) and not any(re.search(rf"\b(?:class|interface)\s+{c}\b", read(p)) for p in files if p.endswith(".cs"))}
    for p in shared:
        if p.endswith(".cs") and (here := {c for c in sought if re.search(rf"\b(?:class|interface)\s+{c}\b", read(p))}):
            sought -= here
            out += _cs_calls(parse(".cs", blank_java_comments(read(p)).encode()), read(p), p, settings, clients)
    return out


def _java_bases(text: str, settings: Settings, proxies: dict[str, str]) -> Iterator[str]:
    """Adresses de base écrites dans un fichier ; ``proxies`` reçoit celle de chaque interface ``@HttpExchange`` créée à côté."""
    root = parse(".java", text.encode())
    scope = _Scope(root, text, settings)
    for n in walk(root):
        if n.type != "method_invocation" or text_of(n.child_by_field_name("name")) not in ("baseUrl", "rootUri") or not _args(n):
            continue
        found = scope.text(_args(n)[0], scope.local(n)[0])
        yield found
        around: Node | None = n
        while around is not None and around.type != "method_declaration":
            around = around.parent
        proxies.update({m[1]: found for m in re.finditer(r"\.createClient\(\s*(\w+)\.class", text_of(around))})


__all__ = ["Call", "Settings", "UNREAD", "outgoing_calls"]
