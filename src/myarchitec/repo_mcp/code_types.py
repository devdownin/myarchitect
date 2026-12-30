"""Forme des données échangées : les champs d'un type Java, C# ou Python, tels qu'ils s'écrivent en JSON.

Sert à comparer ce qu'un dépôt envoie et ce qu'un autre attend. Ce qui n'est pas lu avec certitude (type absent des sources,
sérialiseur maison, champ au nom calculé) est ``unknown`` ou ``complete=False`` : aucun écart n'en est tiré.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
import re

from tree_sitter import Language, Node, Parser
import tree_sitter_c_sharp as ts_csharp
import tree_sitter_java as ts_java

_PARSERS = {".java": Language(ts_java.language()), ".cs": Language(ts_csharp.language())}
CODE = (".java", ".cs", ".py")

_SCALARS = {
    **dict.fromkeys(("String", "string", "CharSequence", "char", "Character", "UUID", "Guid", "URI", "Uri", "str", "EmailStr", "AnyUrl", "HttpUrl"), "string"),
    **dict.fromkeys(("int", "Integer", "long", "Long", "short", "Short", "byte", "Byte", "BigInteger", "uint", "ulong", "ushort", "sbyte", "Int32", "Int64", "Int16"), "integer"),
    **dict.fromkeys(("double", "Double", "float", "Float", "decimal", "Decimal", "BigDecimal", "Single", "Number"), "number"),
    **dict.fromkeys(("boolean", "Boolean", "bool"), "boolean"),
    **dict.fromkeys(("Instant", "LocalDate", "LocalDateTime", "LocalTime", "ZonedDateTime", "OffsetDateTime", "Date", "Timestamp", "DateTime", "DateTimeOffset", "DateOnly",
                     "TimeOnly", "TimeSpan", "Duration", "datetime", "date", "time", "timedelta"), "date"),
}
_LISTS = frozenset(("List", "Set", "Collection", "Iterable", "Flux", "IEnumerable", "IList", "ICollection", "IReadOnlyList", "IReadOnlyCollection", "HashSet", "ISet", "ArrayList",
                    "LinkedList", "SortedSet", "ImmutableList", "ImmutableArray", "IAsyncEnumerable", "Stream", "list", "set", "tuple", "frozenset", "Sequence"))
_MAPS = frozenset(("Map", "HashMap", "TreeMap", "LinkedHashMap", "Dictionary", "IDictionary", "IReadOnlyDictionary", "ConcurrentDictionary", "dict", "Dict", "Mapping"))
_WRAPPERS = frozenset(("ResponseEntity", "HttpEntity", "RequestEntity", "Mono", "Uni", "Single", "Maybe", "Optional", "CompletableFuture", "CompletionStage", "Future", "Task", "ValueTask",
                       "ActionResult", "Nullable", "Ok", "Created", "CreatedAtRoute", "Accepted", "JsonHttpResult", "IApiResponse", "ApiResponse", "HttpResponse", "Response", "Call", "Awaitable",
                       "Annotated", "Message", "Batch"))
_OPAQUE_RE = re.compile(r"@(?:JsonTypeInfo|JsonSerialize|JsonDeserialize|JsonFilter|JsonComponent)\b|\bJsonConverter\b|\bJsonPolymorphic\b")
_JAVA_REQUIRED_RE = re.compile(r"@(?:\w+\.)*(?:NotNull|NotBlank|NotEmpty|NonNull)\b|@JsonProperty\([^)]*required\s*=\s*true")
_CS_REQUIRED_RE = re.compile(r"\[(?:[^\]]*[\s,])?(?:Required|JsonRequired|BindRequired|JsonProperty\([^)]*Required\.Always)")
_VALUE_RE = re.compile(r"@(?:JsonValue|JsonCreator|JsonProperty|JsonEnumDefaultValue|SerializedName|JsonAlias)\b")


def fold(name: str) -> str:
    """``order_id``, ``OrderId`` et ``orderId`` désignent le même champ : la convention d'écriture n'est pas comparée."""
    return re.sub(r"[_\-]", "", name).lower()


@dataclass(frozen=True)
class Member:
    name: str
    type: str
    line: int
    aliases: tuple[str, ...] = ()
    required: bool = False
    tolerated: bool = False  # l'absence est prévue : valeur par défaut, type facultatif, test de nullité
    settable: bool = True
    sent: bool = True

    @property
    def keys(self) -> set[str]:
        names = {fold(self.name), *map(fold, self.aliases)}
        # Lombok et Jackson écrivent ``active`` pour un champ booléen ``isActive``.
        return names | ({fold(self.name)[2:]} if self.name.startswith("is") and self.type in ("boolean", "Boolean") else set())


@dataclass
class Declaration:
    name: str
    path: str
    line: int
    kind: str  # class | enum | opaque
    space: str = ""
    params: tuple[str, ...] = ()
    supers: tuple[str, ...] = ()
    members: list[Member] = field(default_factory=list)
    values: frozenset[str] = frozenset()
    complete: bool = True


@dataclass(frozen=True)
class Shape:
    kind: str  # string | integer | number | boolean | date | enum | array | map | object | unknown
    label: str = ""
    path: str = ""
    line: int = 0
    item: Shape | None = None
    values: frozenset[str] = frozenset()
    members: tuple[tuple[Member, str, tuple[tuple[str, str], ...], str], ...] = ()  # champ, fichier, types liés, fichier de lecture
    complete: bool = True


UNKNOWN = Shape("unknown")


def text_of(node: Node | None) -> str:
    return node.text.decode("utf-8", errors="replace") if node is not None and node.text else ""


def walk(node: Node) -> Iterator[Node]:
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.children))


def parse(suffix: str, raw: bytes) -> Node:
    return Parser(_PARSERS[suffix]).parse(raw).root_node


def _modifiers(node: Node) -> str:
    return " ".join(text_of(c) for c in node.children if c.type in ("modifiers", "modifier", "attribute_list"))


def _named(text: str, *annotations: str) -> tuple[str | None, bool]:
    """Nom écrit dans l'annotation, et vrai si elle en donne un qui n'est pas une chaîne."""
    for a in annotations:
        if m := re.search(rf"\b{a}\s*\(([^)]*)\)", text):
            body = re.sub(r"\b(?!value\b|name\b|Name\b|PropertyName\b)\w+\s*=\s*(?:\"[^\"]*\"|[\w.]+)", "", m[1])
            if found := re.search(r'"([^"]*)"', body):
                return found[1], False
            return None, bool(re.search(r"\w", body))
    return None, False


def _java(root: Node, path: str) -> list[Declaration]:
    space = next((re.sub(r"^package\s+|;|\s", "", text_of(c)) for c in root.children if c.type == "package_declaration"), "")
    out = []
    for node in walk(root):
        if node.type not in ("class_declaration", "record_declaration", "enum_declaration", "interface_declaration"):
            continue
        name, mods, body = text_of(node.child_by_field_name("name")), _modifiers(node), node.child_by_field_name("body")
        d = Declaration(name, path, node.start_point[0] + 1, "class", space, tuple(re.findall(r"(\w+)[^,]*,?", text_of(node.child_by_field_name("type_parameters")).strip("<>"))))
        out.append(d)
        if node.type == "interface_declaration" or _OPAQUE_RE.search(mods):
            d.kind = "opaque"
            continue
        if node.type == "enum_declaration":
            d.kind = "opaque" if _VALUE_RE.search(text_of(body)) else "enum"
            d.values = frozenset(text_of(c.child_by_field_name("name")) for c in (body.children if body else ()) if c.type == "enum_constant")
            continue
        d.supers = tuple(text_of(c) for s in (node.child_by_field_name("superclass"),) if s is not None for c in s.children if c.is_named)
        hidden = {fold(n) for m in re.finditer(r"@JsonIgnoreProperties\s*\(([^)]*)\)", mods) for n in re.findall(r'"([^"]+)"', m[1])}
        whole = text_of(body)

        def add(owner: Node, m: str, name: str, kind: str, default: str | None, *, settable: bool = True, d: Declaration = d, whole: str = whole,
                hidden: set[str] = hidden) -> None:
            if re.search(r"@JsonIgnore\b(?!\s*\(\s*false)|\btransient\b", m) or fold(name) in hidden:
                return
            written, odd = _named(m, "JsonProperty", "SerializedName", "JsonbProperty")
            if odd or re.search(r"@(?:JsonUnwrapped|JsonAnyGetter|JsonAnySetter|JsonSerialize|JsonDeserialize)\b", m):
                d.complete = False
                if odd or "JsonUnwrapped" in m or "JsonAny" in m:
                    return
                kind = "?"
            aliases = [n for a in re.finditer(r"@JsonAlias\s*\(([^)]*)\)", m) for n in re.findall(r'"([^"]+)"', a[1])]
            checked = re.search(rf"\b{re.escape(name)}\s*[!=]=\s*null|requireNonNullElse(?:Get)?\(\s*(?:this\.)?{re.escape(name)}\b", whole)
            d.members.append(Member(written or name, kind, owner.start_point[0] + 1, tuple(aliases), bool(_JAVA_REQUIRED_RE.search(m)),
                                    bool(checked) or default not in (None, "null") or kind.startswith("Optional") or "@Nullable" in m, settable, "WRITE_ONLY" not in m))

        for p in (node.child_by_field_name("parameters") or node).children:
            if node.type == "record_declaration" and p.type == "formal_parameter":
                add(p, _modifiers(p), text_of(p.child_by_field_name("name")), text_of(p.child_by_field_name("type")), None)
        for c in body.children if body else ():
            m = _modifiers(c)
            if c.type == "field_declaration" and not re.search(r"\bstatic\b|@Autowired|@Inject\b", m):
                for v in c.children_by_field_name("declarator"):
                    value = v.child_by_field_name("value")
                    add(c, m, text_of(v.child_by_field_name("name")), text_of(c.child_by_field_name("type")), text_of(value) if value else None)
        known = {k for x in d.members for k in x.keys} | hidden
        for c in body.children if body else ():
            m = _modifiers(c)
            if c.type != "method_declaration" or "static" in m or len(text_of(c.child_by_field_name("parameters"))) != 2:
                continue
            if "@JsonAnyGetter" in m:
                d.complete = False
            called, kind = text_of(c.child_by_field_name("name")), text_of(c.child_by_field_name("type"))
            got = re.match(r"(?:get|is)([A-Z]\w*)$", called)
            if got and "public" in m and kind != "void" and fold(got[1]) not in known and called != "getClass":
                add(c, m, got[1][:1].lower() + got[1][1:], kind, None, settable=False)
    return out


def _csharp(root: Node, path: str) -> list[Declaration]:
    out = []
    for node in walk(root):
        if node.type not in ("class_declaration", "record_declaration", "struct_declaration", "record_struct_declaration", "enum_declaration", "interface_declaration"):
            continue
        up, spaces = node.parent, []
        while up is not None:
            if up.type == "namespace_declaration":
                spaces.insert(0, text_of(up.child_by_field_name("name")))
            up = up.parent
        spaces = spaces or [text_of(c.child_by_field_name("name")) for c in root.children if c.type == "file_scoped_namespace_declaration"]
        body = node.child_by_field_name("body") or next((c for c in node.children if c.type in ("declaration_list", "enum_member_declaration_list")), None)
        attrs = _modifiers(node)
        generic = next((c for c in node.children if c.type == "type_parameter_list"), None)
        d = Declaration(text_of(node.child_by_field_name("name")), path, node.start_point[0] + 1, "class", ".".join(spaces), tuple(re.findall(r"\w+", text_of(generic))))
        out.append(d)
        if _OPAQUE_RE.search(attrs):
            d.kind = "opaque"
            continue
        if node.type == "enum_declaration":
            # Un énuméré C# s'écrit en nombre ou en texte selon les réglages : ses valeurs ne sont pas comparées.
            d.kind = "enum"
            continue
        bases = next((c for c in node.children if c.type == "base_list"), None)
        d.supers = tuple(t for t in (text_of(c).split("(")[0] for c in (bases.children if bases else ()) if c.is_named) if not re.match(r"(?:\w+\.)*I[A-Z]", t))
        only_marked = "DataContract" in attrs

        def add(owner: Node, m: str, name: str, kind: str, default: bool, settable: bool, d: Declaration = d, only_marked: bool = only_marked) -> None:
            if re.search(r"\b(?:JsonIgnore|IgnoreDataMember)\b", m) or only_marked and "DataMember" not in m:
                return
            written, odd = _named(m, "JsonPropertyName", "JsonProperty", "DataMember")
            if odd and not re.search(r"JsonProperty\(\s*(?:Required|NullValueHandling|Order)|DataMember\(\s*(?:Order|IsRequired|Emit)", m):
                d.complete = False
                return
            required = bool(_CS_REQUIRED_RE.search(m) or re.search(r"\brequired\b", m))
            d.members.append(Member(written or name, "?" if "JsonConverter" in m or "JsonExtensionData" in m else kind, owner.start_point[0] + 1,
                                    required=required, tolerated=not required and (default or kind.endswith("?")), settable=settable))

        positional = next((c for c in node.children if c.type == "parameter_list"), None)
        if positional is not None and node.type.startswith("record"):
            for p in positional.children:
                if p.type == "parameter":
                    add(p, _modifiers(p), text_of(p.child_by_field_name("name")), text_of(p.child_by_field_name("type")), "=" in text_of(p).rpartition("]")[2], True)
        for c in body.children if body else ():
            m = _modifiers(c)
            if c.type != "property_declaration" or "static" in m or not ("public" in m or node.type == "interface_declaration"):
                continue
            accessors, value = c.child_by_field_name("accessors"), c.child_by_field_name("value")
            computed = accessors is None or value is not None and value.type == "arrow_expression_clause" or "{" in text_of(accessors)[1:] and "set" not in text_of(accessors)
            given = value is not None and not re.search(r"\bnull!?$|\bdefault!?$|\bstring\.Empty$|^\"\"$", text_of(value))
            add(c, m, text_of(c.child_by_field_name("name")), text_of(c.child_by_field_name("type")), given, not computed)
    return out


def _python(text: str, path: str) -> list[Declaration]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        supers = [ast.unparse(b) for b in node.bases]
        data = any("dataclass" in ast.unparse(x) for x in node.decorator_list)
        d = Declaration(node.name, path, node.lineno, "class", supers=tuple(s for s in supers if s.rpartition(".")[2] not in ("BaseModel", "object", "TypedDict", "ABC")))
        out.append(d)
        if any(s.rpartition(".")[2] in ("Enum", "StrEnum", "IntEnum") for s in supers):
            d.kind = "enum"
            d.values = frozenset(str(x.value.value) for x in node.body if isinstance(x, ast.Assign) and isinstance(x.value, ast.Constant))
            continue
        fields = [x for x in node.body if isinstance(x, ast.AnnAssign) and isinstance(x.target, ast.Name) and not x.target.id.startswith("_")]
        if not data and not supers or not fields:
            d.kind = "opaque" if not supers else "class"
            d.complete = bool(supers)
        for x in fields:
            assert isinstance(x.target, ast.Name)
            kind, call = ast.unparse(x.annotation), x.value if isinstance(x.value, ast.Call) else None
            if kind.startswith("ClassVar"):
                continue
            alias = next((k.value.value for k in (call.keywords if call else ()) if k.arg in ("alias", "validation_alias", "serialization_alias")
                          and isinstance(k.value, ast.Constant) and isinstance(k.value.value, str)), None)
            given = x.value is not None and not (call and (any(ast.unparse(a) == "..." for a in call.args) or not call.args and not any(k.arg in ("default", "default_factory") for k in call.keywords)))
            given = given and ast.unparse(x.value or x.annotation) != "..."
            d.members.append(Member(alias or x.target.id, kind, x.lineno, (x.target.id,) if alias else (), required=not given, tolerated=given))
    return out


def split_generic(raw: str) -> tuple[str, list[str]]:
    """``Map<String, List<X>>`` → ``("Map", ["String", "List<X>"])`` ; les crochets Python valent des chevrons."""
    raw = re.sub(r"@\w+(?:\([^)]*\))?\s*", "", raw).strip()
    m = re.match(r"([\w.]+)\s*[<\[](.*)[>\]]$", raw, re.S)
    if not m or not m[2].strip():
        return raw, []
    args, depth, start = [], 0, 0
    for i, c in enumerate(m[2]):
        depth += (c in "<[(") - (c in ">])")
        if c == "," and depth == 0:
            args.append(m[2][start:i].strip())
            start = i + 1
    return m[1], [*args, m[2][start:].strip()]


class Types:
    """Types qu'un composant peut nommer : les siens d'abord, puis ceux des bibliothèques de son dépôt."""

    _NAME_RE = re.compile(r"\b(?:class|record|enum|interface|struct)\s+(?:class\s+|struct\s+)?(\w+)")

    def __init__(self, paths: Sequence[str], read: Callable[[str], str], near: Callable[[str], int]) -> None:
        self.read, self.near = read, near
        self.where: dict[str, list[str]] = {}
        self.parsed: dict[str, list[Declaration]] = {}
        for path in paths:
            if path.endswith(CODE):
                for name in dict.fromkeys(self._NAME_RE.findall(read(path))):
                    self.where.setdefault(name, []).append(path)

    def declared(self, path: str) -> list[Declaration]:
        if path not in self.parsed:
            text = self.read(path)
            if path.endswith(".py"):
                self.parsed[path] = _python(text, path)
            else:
                suffix = path[path.rindex("."):]
                self.parsed[path] = (_java if suffix == ".java" else _csharp)(parse(suffix, text.encode()), path)
        return self.parsed[path]

    def find(self, name: str, at: str) -> Declaration | None:
        """La déclaration que ``name`` désigne dans le fichier ``at`` ; ``None`` si plusieurs restent possibles."""
        simple = name.rpartition(".")[2]
        found = [d for p in self.where.get(simple, ()) if p.rpartition(".")[2] == at.rpartition(".")[2] for d in self.declared(p) if d.name == simple]
        if len(found) > 1:
            here = self.read(at)
            space = next((d.space for d in self.declared(at) if d.space), "") if at.endswith(CODE) else ""
            used = set(re.findall(r"^\s*(?:global\s+)?(?:import|using)\s+(?:static\s+)?([\w.]+)\s*;", here, re.M))
            tests: tuple[Callable[[Declaration], bool], ...] = (
                lambda d: d.path == at, lambda d: f"{d.space}.{simple}" in used, lambda d: bool(space) and d.space == space, lambda d: d.space in used,
                lambda d: self.near(d.path) == min(self.near(x.path) for x in found))
            for test in tests:
                kept = [d for d in found if test(d)]
                if len({(d.path, d.line) for d in kept}) == 1:
                    return kept[0]
                if kept and test is tests[-1]:
                    found = kept
        if len(found) > 1 and len({(d.path.rpartition("/")[0], d.space) for d in found}) == 1 and at.endswith(".cs"):
            # Classe partielle : une même classe écrite dans plusieurs fichiers.
            return replace(found[0], members=[m for d in found for m in d.members], complete=all(d.complete for d in found))
        return found[0] if len(found) == 1 else None

    def shape(self, raw: str | None, at: str, bound: Mapping[str, str] | None = None, depth: int = 0) -> Shape:
        if not raw or depth > 8:
            return UNKNOWN
        raw = raw.strip().strip("'\"")
        if "|" in raw:  # ``str | None`` en Python
            kept = [p.strip() for p in raw.split("|") if p.strip() != "None"]
            return self.shape(kept[0], at, bound, depth + 1) if len(kept) == 1 else UNKNOWN
        raw = re.sub(r"[?!]$", "", re.sub(r"^\?\s*extends\s+", "", raw)).strip()
        if raw.endswith("[]"):
            return UNKNOWN if raw in ("byte[]", "Byte[]") else Shape("array", raw, item=self.shape(raw[:-2], at, bound, depth + 1))
        name, args = split_generic(raw)
        simple = name.rpartition(".")[2]
        if bound and simple in bound and not args:
            return self.shape(bound[simple], at, None, depth + 1)
        args = [bound.get(a, a) for a in args] if bound else args
        declared = self.find(name, at)
        if declared is None:
            if simple in _SCALARS:
                return Shape(_SCALARS[simple], simple)
            if simple in _LISTS or simple == "List":
                return Shape("array", simple, item=self.shape(args[0], at, None, depth + 1) if args else UNKNOWN)
            if simple in _MAPS:
                return Shape("map", simple)
            if simple == "Results":  # ``Results<Ok<T>, NotFound>`` : la réponse normale
                args = [a for a in args if re.match(r"(?:Ok|Created|CreatedAtRoute|Accepted|JsonHttpResult)<", a)]
                return self.shape(args[0], at, None, depth + 1) if len(args) == 1 else UNKNOWN
            if simple in _WRAPPERS and args:
                return self.shape(args[0], at, None, depth + 1)
            return UNKNOWN
        if declared.kind == "opaque":
            return UNKNOWN
        if declared.kind == "enum":
            return Shape("enum", simple, declared.path, declared.line, values=declared.values)
        members, complete = self._members(declared, tuple(zip(declared.params, args, strict=False)), at)
        return Shape("object", simple, declared.path, declared.line, members=tuple(members), complete=complete and bool(members))

    def _members(self, d: Declaration, bound: tuple[tuple[str, str], ...], at: str, depth: int = 0) -> tuple[list[tuple[Member, str, tuple[tuple[str, str], ...], str]], bool]:
        members = [(m, d.path, bound, d.path) for m in d.members]
        complete = d.complete
        for raw in d.supers:
            name, args = split_generic(raw)
            parent = self.find(name, d.path) if depth < 6 else None
            if parent is None or parent.kind != "class":
                complete = False
                continue
            known = dict(bound)
            more, whole = self._members(parent, tuple(zip(parent.params, [known.get(a, a) for a in args], strict=False)), at, depth + 1)
            taken = {k for m, *_ in members for k in m.keys}
            members += [x for x in more if not x[0].keys & taken]
            complete = complete and whole
        return members, complete

    def member(self, entry: tuple[Member, str, tuple[tuple[str, str], ...], str]) -> Shape:
        m, path, bound, _at = entry
        return self.shape(m.type, path, dict(bound))


__all__ = ["CODE", "Declaration", "Member", "Shape", "Types", "UNKNOWN", "fold", "parse", "split_generic", "text_of", "walk"]
