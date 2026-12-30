"""Graphe d'appels et de références Java & C# par `tree-sitter`, avec ce qui n'a pas pu être résolu.

Le graphe sert à ``commit_impact`` : savoir qui dépend d'une méthode ou d'un type modifié. Il est
construit sans compilateur, donc il résout ce que le code source dit explicitement (type déclaré
d'un champ, d'un paramètre ou d'une variable, ``new T()``, appel statique ``T.m()``, imports et
``using``) et **classe tout le reste au lieu de le deviner** :

- ``resolved`` : la cible est un type ou une méthode déclaré dans le dépôt ;
- ``external`` : le receveur est d'un type connu et hors du dépôt (bibliothèque, JDK, BCL) ;
- ``external_chain`` : le receveur est le résultat d'un appel externe, dont le type n'est pas suivi ;
- ``unresolved`` : rien ne permet de dire où va l'appel, avec la raison.

Un outil qui range un appel non résolu parmi les « aucun appelant » conclut à l'absence de
dépendance là où il n'a simplement pas su lire (constat sur Trail-Code : un appel statique Java
inter-modules ignoré, et un rapport d'impact « rien ne dépend de ce code »). Ici les appels non
résolus sont gardés, par nom de méthode, pour que l'appelant puisse les signaler comme impacts
*possibles*.

Approximations assumées, toutes dans le sens de la sur-déclaration d'impact :

- les surcharges d'une méthode sont confondues (clé ``Type#nom``) ;
- un appel via un supertype déclaré dans le dépôt atteint les implémentations qui redéfinissent la
  méthode (répartition dynamique) ;
- un changement hors méthode (champ, propriété, annotation, en-tête de classe) est un changement du
  type, dont dépend tout ce qui le référence.
"""

from __future__ import annotations

import ast as py_ast
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
import re

from tree_sitter import Language, Node, Parser
import tree_sitter_c_sharp as ts_csharp
import tree_sitter_java as ts_java

JAVA_LANGUAGE = Language(ts_java.language())
CSHARP_LANGUAGE = Language(ts_csharp.language())

LANGUAGE_BY_SUFFIX = {
    ".java": "java",
    ".cs": "csharp",
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
}
CONSTRUCTOR = "<init>"

JAVA_TYPE_DECLS = frozenset(
    {"class_declaration", "interface_declaration", "enum_declaration", "record_declaration",
     "annotation_type_declaration"}
)
CS_TYPE_DECLS = frozenset(
    {"class_declaration", "struct_declaration", "interface_declaration", "record_declaration",
     "record_struct_declaration", "enum_declaration"}
)
JAVA_PRIMITIVES = frozenset(
    {"var", "void", "int", "long", "short", "byte", "char", "boolean", "float", "double"}
)
LOMBOK_ANNOTATIONS = frozenset(
    {"Data", "Getter", "Setter", "Value", "Builder", "SuperBuilder", "With", "Wither", "Accessors",
     "RequiredArgsConstructor", "AllArgsConstructor", "NoArgsConstructor"}
)
# Méthodes que tout objet hérite de la racine du langage : un appel à l'une d'elles est externe.
OBJECT_METHODS = frozenset(
    {"toString", "equals", "hashCode", "getClass", "clone", "wait", "notify", "notifyAll", "finalize",
     "ToString", "Equals", "GetHashCode", "GetType", "MemberwiseClone", "name", "ordinal", "values", "valueOf",
     "compareTo", "Deconstruct"}
)
JAVA_IMPORT_RE = re.compile(r"import\s+(static\s+)?([\w.]+?)(\.\*)?\s*;")


def _text(node: Node | None, src: bytes) -> str:
    if node is None:
        return ""
    return src[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def _walk(node: Node) -> Iterable[Node]:
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        if current.child_count:
            stack.extend(reversed(current.children))


def _node_id(node: Node) -> tuple[int, int, str]:
    # Les objets Node sont recréés à chaque accès : id() ne les identifie pas.
    return node.start_byte, node.end_byte, node.type


def _base_type_name(raw: str) -> str:
    """``List<Foo>[]`` → ``List`` ; ``a.b.C<T>?`` → ``a.b.C``."""
    raw = raw.strip()
    depth, out = 0, []
    for ch in raw:
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(ch)
    name = "".join(out).replace("[]", "").replace("?", "").replace("global::", "").strip()
    return name.split("[")[0].strip()


@dataclass
class FileContext:
    path: str
    lang: str
    namespace: str = ""
    imports: dict[str, str] = field(default_factory=dict)  # nom simple → nom qualifié (Java), alias (C#)
    wildcards: list[str] = field(default_factory=list)  # paquets Java en .*, namespaces C# en using
    static_members: dict[str, str] = field(default_factory=dict)  # Java : membre importé en static → type
    static_types: list[str] = field(default_factory=list)  # Java import static T.* ; C# using static
    global_wildcards: list[str] = field(default_factory=list)  # C# global using : valent pour tout le projet


@dataclass
class TypeInfo:
    key: str
    simple: str
    ctx: FileContext
    outer: str | None
    supers_raw: list[str] = field(default_factory=list)
    fields: dict[str, str] = field(default_factory=dict)  # nom → type brut (champs, propriétés, constantes)
    methods: dict[str, str | None] = field(default_factory=dict)  # nom → type de retour brut (surcharges confondues)
    supers: list[str] = field(default_factory=list)  # supertypes du dépôt, résolus
    has_external_super: bool = False
    implicit_external_super: bool = False  # enum, record, struct : base implicite hors dépôt
    generated_members: bool = False  # Lombok : accesseurs écrits par le compilateur, pas dans le source


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    key: str
    kind: str  # "type" | "method"


@dataclass
class CallSite:
    file: str
    line: int
    enclosing: str
    name: str
    text: str
    category: str  # external | external_chain | unresolved
    reason: str


@dataclass
class _Member:
    key: str
    type_key: str
    node: Node
    src: bytes
    ctx: FileContext


@dataclass
class ParsedFile:
    ctx: FileContext
    src: bytes
    tree_root: Node | None
    spans: list[Span]
    members: list[_Member]
    type_nodes: list[tuple[str, Node]]
    types: list[TypeInfo] = field(default_factory=list)
    polyglot_calls: list[tuple[str, str, str | None, int, str]] = field(default_factory=list)


_PY_BUILTINS = frozenset(
    {
        "print", "len", "str", "int", "float", "bool", "dict", "list", "set", "tuple",
        "range", "enumerate", "zip", "sorted", "min", "max", "sum", "any", "all",
        "isinstance", "issubclass", "hasattr", "getattr", "setattr", "open", "super",
        "ValueError", "TypeError", "KeyError", "RuntimeError", "Exception",
    }
)
_TS_BUILTINS = frozenset(
    {
        "console", "log", "error", "warn", "Promise", "Array", "Object", "JSON", "Math",
        "Date", "Number", "String", "Boolean", "Map", "Set", "fetch", "setTimeout",
        "clearTimeout", "parseInt", "parseFloat", "Error", "require",
    }
)


def _python_file(parsed: ParsedFile, src: bytes) -> None:
    text = src.decode("utf-8", errors="replace")
    try:
        tree = py_ast.parse(text, filename=parsed.ctx.path)
    except SyntaxError:
        return
    mod_key = parsed.ctx.path.removesuffix(".py").replace("/", ".").strip(".") or "module"
    parsed.ctx.namespace = mod_key
    mod_info = TypeInfo(key=mod_key, simple=mod_key.rsplit(".", 1)[-1], ctx=parsed.ctx, outer=None)
    parsed.types.append(mod_info)

    for node in tree.body:
        if isinstance(node, py_ast.Import):
            for alias in node.names:
                parsed.ctx.imports[alias.asname or alias.name.rsplit(".", 1)[-1]] = alias.name
        elif isinstance(node, py_ast.ImportFrom) and node.module:
            for alias in node.names:
                if alias.name == "*":
                    parsed.ctx.wildcards.append(node.module)
                else:
                    parsed.ctx.imports[alias.asname or alias.name] = f"{node.module}.{alias.name}"

    def _collect_calls(body_node: py_ast.AST, enclosing_key: str) -> None:
        for sub in py_ast.walk(body_node):
            if not isinstance(sub, py_ast.Call):
                continue
            line_no = getattr(sub, "lineno", 1)
            if isinstance(sub.func, py_ast.Name):
                parsed.polyglot_calls.append((enclosing_key, sub.func.id, None, line_no, f"{sub.func.id}(...)"))
            elif isinstance(sub.func, py_ast.Attribute):
                recv_name = sub.func.value.id if isinstance(sub.func.value, py_ast.Name) else None
                parsed.polyglot_calls.append(
                    (enclosing_key, sub.func.attr, recv_name, line_no, f"{recv_name or 'expr'}.{sub.func.attr}(...)")
                )

    for node in tree.body:
        if isinstance(node, (py_ast.FunctionDef, py_ast.AsyncFunctionDef)):
            end_ln = getattr(node, "end_lineno", node.lineno) or node.lineno
            fkey = f"{mod_key}#{node.name}"
            mod_info.methods[node.name] = None
            parsed.spans.append(Span(node.lineno, end_ln, fkey, "method"))
            _collect_calls(node, fkey)
        elif isinstance(node, py_ast.ClassDef):
            c_end = getattr(node, "end_lineno", node.lineno) or node.lineno
            ckey = f"{mod_key}.{node.name}"
            supers = [b.id for b in node.bases if isinstance(b, py_ast.Name)]
            cinfo = TypeInfo(key=ckey, simple=node.name, ctx=parsed.ctx, outer=None, supers_raw=supers)
            parsed.types.append(cinfo)
            parsed.spans.append(Span(node.lineno, c_end, ckey, "type"))
            for item in node.body:
                if isinstance(item, (py_ast.FunctionDef, py_ast.AsyncFunctionDef)):
                    m_end = getattr(item, "end_lineno", item.lineno) or item.lineno
                    mkey = f"{ckey}#{item.name}"
                    cinfo.methods[item.name] = None
                    parsed.spans.append(Span(item.lineno, m_end, mkey, "method"))
                    _collect_calls(item, mkey)


_TS_IMPORT_RE = re.compile(r"""import\s+(?:\{([^}]+)\}|([A-Za-z_$][\w$]*))\s+from\s+['"]([^'"]+)['"]""")
_TS_CLASS_RE = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?(?:class|interface)\s+([A-Za-z_$][\w$]*)")
_TS_CALL_RE = re.compile(r"(?:([A-Za-z_$][\w$]*)\.)?([A-Za-z_$][\w$]*)\s*\(")
_TS_KEYWORDS = frozenset({"if", "for", "while", "switch", "catch", "function", "return", "new", "typeof", "super"})


def _typescript_file(parsed: ParsedFile, src: bytes) -> None:
    from .ast_analyzer import _TS_FUNC_RE, _strip_ts_comments_and_strings

    text = _strip_ts_comments_and_strings(src.decode("utf-8", errors="replace"))
    lines = text.splitlines()
    mod_key = re.sub(r"\.tsx?$", "", parsed.ctx.path).replace("/", ".").strip(".") or "module"
    parsed.ctx.namespace = mod_key
    mod_info = TypeInfo(key=mod_key, simple=mod_key.rsplit(".", 1)[-1], ctx=parsed.ctx, outer=None)
    parsed.types.append(mod_info)

    for m in _TS_IMPORT_RE.finditer(text):
        src_mod = m.group(3)
        if m.group(1):
            for part in m.group(1).split(","):
                tok = part.strip().split(" as ")[-1].strip()
                if tok:
                    parsed.ctx.imports[tok] = f"{src_mod}.{tok}"
        elif m.group(2):
            parsed.ctx.imports[m.group(2)] = src_mod

    n_lines = len(lines)
    current_class: TypeInfo | None = None
    class_end = -1
    for i, ln in enumerate(lines):
        if i > class_end:
            current_class = None
        cm = _TS_CLASS_RE.match(ln)
        if cm:
            cname = cm.group(1)
            depth = ln.count("{") - ln.count("}")
            j = i
            while depth > 0 and j + 1 < n_lines:
                j += 1
                depth += lines[j].count("{") - lines[j].count("}")
            ckey = f"{mod_key}.{cname}"
            current_class = TypeInfo(key=ckey, simple=cname, ctx=parsed.ctx, outer=None)
            parsed.types.append(current_class)
            parsed.spans.append(Span(i + 1, j + 1, ckey, "type"))
            class_end = j
            continue

        fm = _TS_FUNC_RE.match(ln)
        if fm:
            fname = fm.group(1) or fm.group(2)
            if not fname or fname in _TS_KEYWORDS:
                continue
            depth = ln.count("{") - ln.count("}")
            j = i
            while depth > 0 and j + 1 < n_lines:
                j += 1
                depth += lines[j].count("{") - lines[j].count("}")
            owner = current_class if (current_class is not None and i <= class_end) else mod_info
            mkey = f"{owner.key}#{fname}"
            owner.methods[fname] = None
            parsed.spans.append(Span(i + 1, j + 1, mkey, "method"))
            for k in range(i + 1, min(j + 1, n_lines)):
                for call_m in _TS_CALL_RE.finditer(lines[k]):
                    recv, callee = call_m.group(1), call_m.group(2)
                    if callee in _TS_KEYWORDS:
                        continue
                    parsed.polyglot_calls.append((mkey, callee, recv, k + 1, call_m.group(0)))


def parse_declarations(path: str, src: bytes, lang: str) -> ParsedFile:
    """Passe 1 : types, membres et portées d'un fichier, sans rien résoudre."""
    ctx = FileContext(path=path, lang=lang)
    if lang == "python":
        parsed = ParsedFile(ctx=ctx, src=src, tree_root=None, spans=[], members=[], type_nodes=[])
        _python_file(parsed, src)
        return parsed
    if lang == "typescript":
        parsed = ParsedFile(ctx=ctx, src=src, tree_root=None, spans=[], members=[], type_nodes=[])
        _typescript_file(parsed, src)
        return parsed

    parser = Parser(JAVA_LANGUAGE if lang == "java" else CSHARP_LANGUAGE)
    root = parser.parse(src).root_node
    parsed = ParsedFile(ctx=ctx, src=src, tree_root=root, spans=[], members=[], type_nodes=[])
    if lang == "java":
        _java_file(parsed, root)
    else:
        _cs_container(parsed, root, "")
    return parsed


def _add_type(parsed: ParsedFile, node: Node, key: str, simple: str, outer: str | None, supers: list[str],
              ctx: FileContext | None = None) -> TypeInfo:
    info = TypeInfo(key=key, simple=simple, ctx=ctx or parsed.ctx, outer=outer, supers_raw=supers)
    parsed.types.append(info)
    parsed.spans.append(Span(node.start_point[0] + 1, node.end_point[0] + 1, key, "type"))
    parsed.type_nodes.append((key, node))
    return info


def _add_method(parsed: ParsedFile, info: TypeInfo, node: Node, name: str, returns: str | None) -> None:
    key = f"{info.key}#{name}"
    if name not in info.methods or info.methods[name] is None:
        info.methods[name] = returns
    parsed.spans.append(Span(node.start_point[0] + 1, node.end_point[0] + 1, key, "method"))
    parsed.members.append(_Member(key=key, type_key=info.key, node=node, src=parsed.src, ctx=info.ctx))


# --- Java : déclarations --------------------------------------------------------------------------

def _has_annotation(node: Node, src: bytes, names: frozenset[str]) -> bool:
    for child in node.children:
        if child.type == "modifiers":
            for a in child.named_children:
                if a.type in ("marker_annotation", "annotation"):
                    if _text(a.child_by_field_name("name"), src).rsplit(".", 1)[-1] in names:
                        return True
    return False


def _java_type_heads(node: Node | None, src: bytes) -> list[str]:
    if node is None:
        return []
    heads: list[str] = []
    for n in _walk(node):
        if n.type == "scoped_type_identifier" and (n.parent is None or n.parent.type != "scoped_type_identifier"):
            heads.append(_text(n, src))
        elif n.type == "type_identifier" and (n.parent is None or n.parent.type != "scoped_type_identifier"):
            heads.append(_text(n, src))
    return heads


def _java_file(parsed: ParsedFile, root: Node) -> None:
    src, ctx = parsed.src, parsed.ctx
    for child in root.named_children:
        if child.type == "package_declaration":
            ctx.namespace = _text(child, src).removeprefix("package").strip().rstrip(";").strip()
        elif child.type == "import_declaration":
            m = JAVA_IMPORT_RE.search(_text(child, src))
            if not m:
                continue
            is_static, name, star = bool(m.group(1)), m.group(2), bool(m.group(3))
            if is_static and star:
                ctx.static_types.append(name)
            elif is_static:
                owner, _, member = name.rpartition(".")
                ctx.static_members[member] = owner
            elif star:
                ctx.wildcards.append(name)
            else:
                ctx.imports[name.rsplit(".", 1)[-1]] = name
    for child in root.named_children:
        if child.type in JAVA_TYPE_DECLS:
            _java_type(parsed, child, None)


def _java_type(parsed: ParsedFile, node: Node, outer: TypeInfo | None) -> None:
    src = parsed.src
    simple = _text(node.child_by_field_name("name"), src)
    if not simple:
        return
    prefix = outer.key if outer else parsed.ctx.namespace
    key = f"{prefix}.{simple}" if prefix else simple
    supers: list[str] = []
    for part in ("superclass", "interfaces"):
        sub = node.child_by_field_name(part)
        supers += _java_type_heads(sub, src)
    for child in node.named_children:
        if child.type == "extends_interfaces":
            supers += _java_type_heads(child, src)
    info = _add_type(parsed, node, key, simple, outer.key if outer else None, supers)
    # Un enum étend java.lang.Enum, un record java.lang.Record : leurs méthodes héritées sont externes.
    info.implicit_external_super = node.type in ("enum_declaration", "record_declaration", "annotation_type_declaration")
    info.generated_members = _has_annotation(node, src, LOMBOK_ANNOTATIONS)
    params = node.child_by_field_name("parameters")  # composants d'un record : champ et accesseur implicite
    if params is not None:
        for p in params.named_children:
            pname = _text(p.child_by_field_name("name"), src)
            if pname:
                ptype = _text(p.child_by_field_name("type"), src)
                info.fields[pname] = ptype
                info.methods.setdefault(pname, ptype)
    body = node.child_by_field_name("body")
    if body is None:
        return
    members = list(body.named_children)
    for child in list(members):
        if child.type == "enum_body_declarations":
            members += list(child.named_children)
    for m in members:
        if m.type in JAVA_TYPE_DECLS:
            _java_type(parsed, m, info)
        elif m.type == "method_declaration":
            _add_method(parsed, info, m, _text(m.child_by_field_name("name"), src),
                        _text(m.child_by_field_name("type"), src) or None)
        elif m.type in ("constructor_declaration", "compact_constructor_declaration"):
            _add_method(parsed, info, m, CONSTRUCTOR, None)
        elif m.type in ("field_declaration", "constant_declaration"):
            raw = _text(m.child_by_field_name("type"), src)
            for d in m.children_by_field_name("declarator"):
                info.fields[_text(d.child_by_field_name("name"), src)] = raw
        elif m.type == "enum_constant":
            info.fields[_text(m.child_by_field_name("name"), src)] = simple


# --- C# : déclarations ----------------------------------------------------------------------------

def _cs_type_heads(node: Node | None, src: bytes) -> list[str]:
    if node is None:
        return []
    t = node.type
    if t in ("identifier", "qualified_name", "alias_qualified_name"):
        return [_text(node, src)]
    if t == "generic_name":
        heads: list[str] = []
        for c in node.named_children:
            if c.type == "identifier":
                heads.append(_text(c, src))
            elif c.type == "type_argument_list":
                for a in c.named_children:
                    heads += _cs_type_heads(a, src)
        return heads
    if t in ("array_type", "nullable_type", "pointer_type", "ref_type"):
        return _cs_type_heads(node.child_by_field_name("type") or (node.named_children[0] if node.named_children else None), src)
    if t in ("tuple_type", "tuple_element", "type_argument_list", "primary_constructor_base_type"):
        heads = []
        for c in node.named_children:
            heads += _cs_type_heads(c, src)
        return heads
    return []


def _cs_container(parsed: ParsedFile, node: Node, namespace: str, outer: TypeInfo | None = None) -> None:
    src, ctx = parsed.src, parsed.ctx
    current_ns = namespace
    for child in node.named_children:
        if child.type == "using_directive":
            text = _text(child, src)
            alias = child.child_by_field_name("name")
            target = next((c for c in child.named_children if c.type in ("qualified_name", "identifier", "generic_name", "alias_qualified_name") and c != alias), None)
            target_text = _text(target, src)
            if alias is not None:
                ctx.imports[_text(alias, src)] = target_text
            elif re.search(r"\busing\s+static\b", text):
                ctx.static_types.append(target_text)
            elif target_text:
                ctx.wildcards.append(target_text)
                if re.match(r"\s*global\b", text):
                    ctx.global_wildcards.append(target_text)
        elif child.type == "namespace_declaration":
            name = _text(child.child_by_field_name("name"), src)
            full = f"{current_ns}.{name}" if current_ns else name
            body = child.child_by_field_name("body")
            if body is not None:
                _cs_container(parsed, body, full)
        elif child.type == "file_scoped_namespace_declaration":
            name = _text(child.child_by_field_name("name"), src)
            # Selon la version de la grammaire, la suite du fichier en est l'enfant ou la sœur.
            current_ns = f"{current_ns}.{name}" if current_ns else name
            _cs_container(parsed, child, current_ns)
        elif child.type in CS_TYPE_DECLS:
            _cs_type(parsed, child, current_ns, outer)
    if node.type == "compilation_unit":
        _cs_top_level(parsed, node)


def _cs_top_level(parsed: ParsedFile, root: Node) -> None:
    """Instructions de premier niveau d'un ``Program.cs`` : le compilateur en fait ``Program.Main``."""
    statements = [c for c in root.named_children if c.type == "global_statement"]
    if not statements:
        return
    folder = parsed.ctx.path.rpartition("/")[0].replace("/", ".")
    info = TypeInfo(key=f"{folder}.Program" if folder else "Program", simple="Program", ctx=parsed.ctx, outer=None)
    parsed.types.append(info)
    for statement in statements:
        _add_method(parsed, info, statement, "Main", None)


def _cs_type(parsed: ParsedFile, node: Node, namespace: str, outer: TypeInfo | None) -> None:
    src = parsed.src
    simple = _text(node.child_by_field_name("name"), src)
    if not simple:
        return
    prefix = outer.key if outer else namespace
    key = f"{prefix}.{simple}" if prefix else simple
    supers: list[str] = []
    for child in node.named_children:
        if child.type == "base_list":
            for b in child.named_children:
                supers += _cs_type_heads(b, src)[:1]
    # Le namespace d'un type est figé à sa déclaration : un fichier peut en ouvrir plusieurs.
    ctx = parsed.ctx
    if ctx.namespace != namespace:
        ctx = FileContext(path=ctx.path, lang=ctx.lang, namespace=namespace, imports=ctx.imports,
                          wildcards=ctx.wildcards, static_members=ctx.static_members, static_types=ctx.static_types)
    info = _add_type(parsed, node, key, simple, outer.key if outer else None, supers, ctx)
    info.implicit_external_super = node.type in ("enum_declaration", "struct_declaration", "record_declaration",
                                                 "record_struct_declaration")
    params = node.child_by_field_name("parameters")  # constructeur primaire / record positionnel
    if params is not None:
        for p in params.named_children:
            pname = _text(p.child_by_field_name("name"), src)
            if pname:
                info.fields[pname] = _text(p.child_by_field_name("type"), src)
    body = node.child_by_field_name("body")
    if body is None:
        return
    for m in body.named_children:
        if m.type in CS_TYPE_DECLS:
            _cs_type(parsed, m, namespace, info)
        elif m.type in ("method_declaration", "operator_declaration"):
            name = _text(m.child_by_field_name("name"), src)
            returns = _text(m.child_by_field_name("returns") or m.child_by_field_name("type"), src) or None
            if name:
                _add_method(parsed, info, m, name, returns)
        elif m.type == "constructor_declaration":
            _add_method(parsed, info, m, CONSTRUCTOR, None)
        elif m.type in ("field_declaration", "event_field_declaration"):
            decl = next((c for c in m.named_children if c.type == "variable_declaration"), None)
            if decl is not None:
                raw = _text(decl.child_by_field_name("type"), src)
                for d in decl.named_children:
                    if d.type == "variable_declarator":
                        info.fields[_text(d.child_by_field_name("name") or d.named_children[0], src)] = raw
        elif m.type == "property_declaration":
            info.fields[_text(m.child_by_field_name("name"), src)] = _text(m.child_by_field_name("type"), src)
        elif m.type == "enum_member_declaration":
            info.fields[_text(m.child_by_field_name("name"), src)] = simple


# --- Index et résolution --------------------------------------------------------------------------

@dataclass
class Edge:
    source: str
    target: str
    file: str
    line: int
    kind: str  # call | reference


class CallGraph:
    """Index des types du dépôt, arêtes résolues et sites d'appel non résolus."""

    def __init__(self) -> None:
        self.types: dict[str, TypeInfo] = {}
        self.by_simple: dict[str, list[str]] = defaultdict(list)
        self.files: dict[str, ParsedFile] = {}
        self.reverse: dict[str, list[Edge]] = defaultdict(list)
        self.symbol_loc: dict[str, tuple[str, int, int, str]] = {}
        self.non_resolved_calls: dict[str, list[CallSite]] = defaultdict(list)
        self.unknown_type_refs: dict[str, list[CallSite]] = defaultdict(list)
        self.calls = {"total": 0, "resolved": 0, "external": 0, "external_chain": 0, "unresolved": 0}
        self.unresolved_by_reason: dict[str, int] = defaultdict(int)
        self.subtypes: dict[str, set[str]] = defaultdict(set)

    # Passe 1
    def add_file(self, parsed: ParsedFile) -> None:
        self.files[parsed.ctx.path] = parsed
        for info in parsed.types:
            existing = self.types.get(info.key)
            if existing is not None:  # classe partielle C# : une seule entité, plusieurs fichiers
                existing.fields.update(info.fields)
                for k, v in info.methods.items():
                    existing.methods.setdefault(k, v)
                existing.supers_raw += info.supers_raw
                continue
            self.types[info.key] = info
            self.by_simple[info.simple].append(info.key)
        for span in parsed.spans:
            self.symbol_loc.setdefault(span.key, (parsed.ctx.path, span.start, span.end, span.kind))

    def link_supertypes(self) -> None:
        for info in self.types.values():
            for raw in info.supers_raw:
                status, target = self.resolve_type(raw, info.ctx, info.outer or None, self_key=info.key)
                if status == "repo" and target != info.key:
                    if target not in info.supers:
                        info.supers.append(target)
                        self.subtypes[target].add(info.key)
                else:
                    info.has_external_super = True

    def resolve_type(self, raw: str, ctx: FileContext, scope_type: str | None, self_key: str | None = None) -> tuple[str, str | list[str] | None]:
        """``("repo", clé)``, ``("ambiguous", [clés])`` ou ``("external", None)``."""
        name = _base_type_name(raw)
        if not name or name in JAVA_PRIMITIVES:
            return "external", None
        if name in self.types and "." in name:
            return "repo", name
        head, _, rest = name.partition(".")
        # Types englobants, du plus proche au plus lointain, et leurs types imbriqués.
        chain = [k for k in (self_key, scope_type) if k]
        seen: set[str] = set()
        for start in chain:
            current: str | None = start
            while current and current not in seen:
                seen.add(current)
                candidate = f"{current}.{head}"
                if candidate in self.types:
                    return self._with_rest(candidate, rest)
                if current.rsplit(".", 1)[-1] == head and current in self.types and not rest:
                    return "repo", current
                current = self.types[current].outer if current in self.types else None
        if head in ctx.imports:
            target = ctx.imports[head]
            return self._with_rest(target, rest) if target in self.types else ("external", None)
        ns = ctx.namespace
        namespaces = [ns]
        if ctx.lang == "csharp":
            parts = ns.split(".") if ns else []
            namespaces = [".".join(parts[:i]) for i in range(len(parts), -1, -1)]
        for n in namespaces:
            candidate = f"{n}.{head}" if n else head
            if candidate in self.types:
                return self._with_rest(candidate, rest)
        found = sorted({f"{w}.{head}" for w in ctx.wildcards if f"{w}.{head}" in self.types})
        if len(found) == 1:
            return self._with_rest(found[0], rest)
        if len(found) > 1:
            return "ambiguous", found
        return "external", None

    def _with_rest(self, key: str, rest: str) -> tuple[str, str | None]:
        if not rest:
            return "repo", key
        nested = f"{key}.{rest}"
        return ("repo", nested) if nested in self.types else ("external", None)

    def supertype_closure(self, key: str) -> list[str]:
        out, stack, seen = [], list(self.types[key].supers) if key in self.types else [], {key}
        while stack:
            k = stack.pop(0)
            if k in seen or k not in self.types:
                continue
            seen.add(k)
            out.append(k)
            stack.extend(self.types[k].supers)
        return out

    def _chain_has_external_super(self, key: str) -> bool:
        return any(self.types[k].has_external_super or self.types[k].implicit_external_super
                   for k in [key, *self.supertype_closure(key)] if k in self.types)

    def _chain_has_generated(self, key: str) -> bool:
        return any(self.types[k].generated_members for k in [key, *self.supertype_closure(key)] if k in self.types)

    def lookup_method(self, type_key: str, name: str) -> str | None:
        for k in [type_key, *self.supertype_closure(type_key)]:
            if k in self.types and name in self.types[k].methods:
                return f"{k}#{name}"
        return None

    def lookup_field(self, type_key: str, name: str) -> tuple[str, TypeInfo] | None:
        for k in [type_key, *self.supertype_closure(type_key)]:
            info = self.types.get(k)
            if info is not None and name in info.fields:
                return info.fields[name], info
        return None

    # Passe 2
    def build_edges(self, interest_type_names: set[str] | None = None) -> None:
        interest_type_names = interest_type_names or set()
        # Index des méthodes par nom simple pour la résolution polyglotte (Python / TypeScript)
        methods_by_name: dict[str, list[str]] = defaultdict(list)
        for tkey, info in self.types.items():
            for mname in info.methods:
                methods_by_name[mname].append(f"{tkey}#{mname}")

        for parsed in self.files.values():
            if parsed.ctx.lang in ("python", "typescript"):
                builtins = _PY_BUILTINS if parsed.ctx.lang == "python" else _TS_BUILTINS
                for enclosing, callee, recv, line_no, raw_txt in parsed.polyglot_calls:
                    self.calls["total"] += 1
                    if callee in builtins or (recv and recv in builtins):
                        self.calls["external"] += 1
                        continue
                    enclosing_owner = enclosing.partition("#")[0]
                    # 1. Appel self/this ou dans le même module
                    if recv in (None, "self", "cls", "this"):
                        same_target = self.lookup_method(enclosing_owner, callee)
                        if same_target and same_target != enclosing:
                            self.add_edge(enclosing, same_target, parsed.ctx.path, line_no, "call")
                            self.calls["resolved"] += 1
                            continue
                    # 2. Constructeur / type importé du dépôt
                    if recv is None and callee in self.by_simple and len(self.by_simple[callee]) == 1:
                        self.add_edge(enclosing, self.by_simple[callee][0], parsed.ctx.path, line_no, "reference")
                        self.calls["resolved"] += 1
                        continue
                    # 3. Méthode unique dans le dépôt
                    cands = [c for c in methods_by_name.get(callee, []) if c != enclosing]
                    if len(cands) == 1:
                        self.add_edge(enclosing, cands[0], parsed.ctx.path, line_no, "call")
                        self.calls["resolved"] += 1
                        continue
                    self.calls["unresolved"] += 1
                    reason = "cible ambiguë" if len(cands) > 1 else "receveur ou symbole non résolu"
                    self.unresolved_by_reason[reason] += 1
                    self.non_resolved_calls[callee].append(
                        CallSite(
                            file=parsed.ctx.path,
                            line=line_no,
                            enclosing=enclosing,
                            name=callee,
                            text=raw_txt[:120],
                            category="unresolved",
                            reason=reason,
                        )
                    )
                continue

            member_nodes = {_node_id(m.node) for m in parsed.members}
            for member in parsed.members:
                _MemberWalker(self, member, interest_type_names).run()
            for type_key, node in parsed.type_nodes:
                info = self.types[type_key]
                _TypeLevelWalker(self, info, node, parsed, member_nodes, interest_type_names).run()

    def add_edge(self, source: str, target: str, file: str, line: int, kind: str) -> None:
        if source == target:
            return
        self.reverse[target].append(Edge(source, target, file, line, kind))


_LAMBDA_PARAM = object()
_QUALIFIED_RE = re.compile(r"^[a-z_]\w*(\.\w+)+$")


@dataclass
class _Receiver:
    status: str  # type | static | super | external | external_chain | unresolved
    keys: list[str] = field(default_factory=list)
    reason: str = ""


class _MemberWalker:
    """Passe 2 sur un membre : variables locales, appels, créations et références de type."""

    def __init__(self, graph: CallGraph, member: _Member, interest: set[str],
                 node: Node | None = None, enclosing: str | None = None) -> None:
        self.g = graph
        self.member = member
        self.node = node or member.node
        self.enclosing = enclosing or member.key
        self.src = member.src
        self.ctx = member.ctx
        self.type_key = member.type_key
        self.lang = member.ctx.lang
        self.interest = interest
        self.locals: dict[str, str | Node | object | None] = {}
        self._evaluating: set[str] = set()
        self._active_cs_nodes: set[tuple[int, int, str]] = set()

    def run(self) -> None:
        nodes = list(_walk(self.node))
        self._collect_locals(nodes)
        for n in nodes:
            if self.lang == "java":
                self._java_node(n)
            else:
                self._cs_node(n)

    def line(self, n: Node) -> int:
        return n.start_point[0] + 1

    # Variables locales et paramètres, sans gestion du masquage : un nom, un type par membre.
    def _collect_locals(self, nodes: Iterable[Node]) -> None:
        src = self.src
        for n in nodes:
            t = n.type
            if t in ("lambda_expression", "simple_lambda_expression", "parenthesized_lambda_expression"):
                params = n.child_by_field_name("parameters") or (n.named_children[0] if n.named_children else None)
                if params is not None:
                    names = [params] if params.type == "identifier" else [
                        c.child_by_field_name("name") or c for c in params.named_children]
                    for c in names:
                        if c is not None and c.type == "identifier":
                            self.locals.setdefault(_text(c, src), _LAMBDA_PARAM)
            if self.lang == "java":
                if t in ("local_variable_declaration", "resource", "formal_parameter", "spread_parameter",
                         "enhanced_for_statement", "catch_formal_parameter"):
                    tnode = n.child_by_field_name("type")
                    if tnode is None and t == "catch_formal_parameter":
                        tnode = next((c for c in n.named_children if c.type == "catch_type"), None)
                    raw = _text(tnode, src)
                    declarators = n.children_by_field_name("declarator") or [n]
                    for d in declarators:
                        name = _text(d.child_by_field_name("name"), src)
                        if not name:
                            continue
                        value = d.child_by_field_name("value")
                        if raw == "var":
                            # Le type se lit sur l'initialiseur, évalué à la demande.
                            self.locals[name] = value
                        else:
                            self.locals[name] = raw.split("|")[0].strip() or None
            else:
                if t == "variable_declaration":
                    tnode = n.child_by_field_name("type")
                    raw = _text(tnode, src)
                    for d in n.named_children:
                        if d.type != "variable_declarator":
                            continue
                        name = _text(d.child_by_field_name("name") or d.named_children[0], src)
                        if tnode is not None and tnode.type == "implicit_type":
                            values = [c for c in d.named_children if c.start_byte > d.named_children[0].end_byte]
                            value = values[-1] if values else None
                            if value is not None and value.type == "equals_value_clause" and value.named_children:
                                value = value.named_children[-1]
                            self.locals[name] = value
                        else:
                            self.locals[name] = raw
                elif t in ("parameter", "declaration_expression", "catch_declaration"):
                    name = _text(n.child_by_field_name("name"), src)
                    raw = _text(n.child_by_field_name("type"), src)
                    if name:
                        self.locals[name] = None if raw in ("", "var") else raw
                elif t == "foreach_statement":
                    left = n.child_by_field_name("left")
                    raw = _text(n.child_by_field_name("type"), src)
                    if left is not None and left.type == "identifier":
                        self.locals[_text(left, src)] = None if raw in ("", "var") else raw

    # --- Résolution d'un type brut dans le contexte du membre
    def _type(self, raw: str, ctx: FileContext | None = None, scope: str | None = None) -> _Receiver:
        status, target = self.g.resolve_type(raw, ctx or self.ctx, scope or self.type_key, self_key=scope or self.type_key)
        if status == "repo":
            return _Receiver("type", [target])  # type: ignore[list-item]
        if status == "ambiguous":
            return _Receiver("unresolved", reason=f"type ambigu ({', '.join(target)})")  # type: ignore[arg-type]
        return _Receiver("external")

    def _identifier(self, name: str) -> _Receiver:
        if name in ("this",):
            return _Receiver("type", [self.type_key])
        if name == ("super" if self.lang == "java" else "base"):
            supers = self.g.types[self.type_key].supers if self.type_key in self.g.types else []
            if supers:
                return _Receiver("super", supers)
            return _Receiver("external")
        if name in self.locals:
            raw = self.locals[name]
            if raw is _LAMBDA_PARAM:
                return _Receiver("unresolved", reason="paramètre de lambda au type inféré non suivi")
            if raw is None or name in self._evaluating:
                return _Receiver("unresolved", reason="variable au type inféré (var) non suivi")
            if isinstance(raw, str):
                return self._type(raw)
            self._evaluating.add(name)
            try:
                return self._java_expr(raw) if self.lang == "java" else self._cs_expr(raw)
            finally:
                self._evaluating.discard(name)
        current: str | None = self.type_key
        while current:
            found = self.g.lookup_field(current, name)
            if found is not None:
                raw, owner = found
                return self._type(raw, owner.ctx, owner.key)
            current = self.g.types[current].outer if current in self.g.types else None
        as_type = self._type(name)
        if as_type.status == "type":
            return _Receiver("static", as_type.keys)
        if as_type.status == "unresolved":
            return as_type
        if name[:1].isupper():
            return _Receiver("external")  # classe hors dépôt appelée en statique (Math, String, Guid…)
        if self.type_key in self.g.types and self.g._chain_has_external_super(self.type_key):
            return _Receiver("external_chain", reason="champ peut-être hérité d'un type externe")
        return _Receiver("unresolved", reason="identifiant au type inconnu")

    def _member_of(self, recv: _Receiver, name: str) -> _Receiver:
        """Type d'un champ ``recv.name``."""
        if recv.status not in ("type", "static"):
            return recv if recv.status != "super" else _Receiver("unresolved", reason="champ d'un supertype")
        found = self.g.lookup_field(recv.keys[0], name)
        if found is None:
            if self.g._chain_has_external_super(recv.keys[0]):
                return _Receiver("external_chain", reason="champ hérité d'un type externe")
            nested = f"{recv.keys[0]}.{name}"
            if nested in self.g.types:
                return _Receiver("static", [nested])
            return _Receiver("unresolved", reason=f"champ {name} absent du type")
        raw, owner = found
        return self._type(raw, owner.ctx, owner.key)

    def _call_result(self, targets: list[str]) -> _Receiver:
        returns = set()
        for key in targets:
            owner, _, mname = key.partition("#")
            info = self.g.types.get(owner)
            raw = info.methods.get(mname) if info else None
            if raw is None:
                return _Receiver("unresolved", reason="type de retour non déclaré")
            returns.add((raw, owner))
        if len(returns) != 1:
            return _Receiver("unresolved", reason="types de retour divergents")
        raw, owner = next(iter(returns))
        return self._type(raw, self.g.types[owner].ctx, owner)

    # --- Résolution d'un appel
    def _resolve_call(self, recv: _Receiver | None, name: str) -> tuple[str, list[str], str]:
        """→ (catégorie, cibles, raison)."""
        g = self.g
        if name in OBJECT_METHODS and (recv is None or recv.status in ("type", "static", "super")):
            hits = [h for h in (g.lookup_method(k, name) for k in (recv.keys if recv else [self.type_key])) if h]
            if hits:
                return "resolved", hits, ""
            return "external", [], ""
        if recv is None:  # appel sans receveur
            current: str | None = self.type_key
            ext = False
            while current:
                hit = g.lookup_method(current, name)
                if hit:
                    return "resolved", [hit], ""
                ext = ext or (current in g.types and g._chain_has_external_super(current))
                current = g.types[current].outer if current in g.types else None
            owner = self.ctx.static_members.get(name)
            if owner is not None:
                r = self._type(owner)
                if r.status == "type":
                    hit = g.lookup_method(r.keys[0], name)
                    return ("resolved", [hit], "") if hit else ("unresolved", [], "méthode absente du type importé")
                return "external", [], ""
            for owner in self.ctx.static_types:
                r = self._type(owner)
                if r.status == "type":
                    hit = g.lookup_method(r.keys[0], name)
                    if hit:
                        return "resolved", [hit], ""
            if ext or self.ctx.static_types:
                return "external_chain", [], "méthode peut-être héritée d'un type externe ou importée en statique"
            return "unresolved", [], "méthode introuvable dans le type et ses supertypes du dépôt"
        if recv.status in ("type", "static", "super"):
            hits = [h for h in (g.lookup_method(k, name) for k in recv.keys) if h]
            if hits:
                return "resolved", hits, ""
            if any(g._chain_has_external_super(k) for k in recv.keys if k in g.types):
                return "external_chain", [], "méthode héritée d'un type externe"
            if any(g._chain_has_generated(k) for k in recv.keys if k in g.types):
                return "external_chain", [], "méthode générée à la compilation (Lombok)"
            return "unresolved", [], f"méthode absente du type {recv.keys[0]} (méthode d'extension ?)"
        if recv.status == "external":
            return "external", [], ""
        return recv.status, [], recv.reason or "receveur non typé"

    def _record_call(self, node: Node, recv: _Receiver | None, name: str) -> list[str]:
        g = self.g
        category, targets, reason = self._resolve_call(recv, name)
        g.calls["total"] += 1
        g.calls[category] += 1
        if category == "resolved":
            for t in targets:
                g.add_edge(self.enclosing, t, self.ctx.path, self.line(node), "call")
            return targets
        if category == "unresolved":
            g.unresolved_by_reason[reason] += 1
        g.non_resolved_calls[name].append(CallSite(
            file=self.ctx.path, line=self.line(node), enclosing=self.enclosing, name=name,
            text=_text(node, self.src).split("\n")[0][:160], category=category, reason=reason,
        ))
        return []

    def _record_creation(self, node: Node, type_node: Node | None) -> None:
        if type_node is None:
            return
        r = self._type(_text(type_node, self.src))
        if r.status == "type":
            key = r.keys[0]
            target = f"{key}#{CONSTRUCTOR}"
            if CONSTRUCTOR in self.g.types[key].methods:
                self.g.add_edge(self.enclosing, target, self.ctx.path, self.line(node), "call")
            self.g.add_edge(self.enclosing, key, self.ctx.path, self.line(node), "reference")

    def _record_type_ref(self, node: Node, raw: str) -> None:
        r = self._type(raw)
        if r.status == "type":
            if r.keys[0] != self.type_key:
                self.g.add_edge(self.enclosing, r.keys[0], self.ctx.path, self.line(node), "reference")
            return
        simple = _base_type_name(raw).rsplit(".", 1)[-1]
        if simple in self.interest:
            self.g.unknown_type_refs[simple].append(CallSite(
                file=self.ctx.path, line=self.line(node), enclosing=self.enclosing, name=simple,
                text=_text(node.parent or node, self.src).split("\n")[0][:160], category="unresolved",
                reason="type introuvable dans le dépôt à ce commit"))

    # --- Java
    def _java_expr(self, n: Node | None) -> _Receiver:
        if n is None:
            return _Receiver("unresolved", reason="receveur absent")
        t = n.type
        if t in ("this", "super", "identifier"):
            return self._identifier(_text(n, self.src))
        if t == "field_access":
            text = _text(n, self.src)
            head = text.split(".", 1)[0]
            if _QUALIFIED_RE.match(text) and head not in self.locals and self._identifier(head).status == "unresolved":
                # Nom pleinement qualifié (org.x.Y) : un type, du dépôt ou non, pas une variable.
                r = self._type(text)
                return _Receiver("static", r.keys) if r.status == "type" else _Receiver("external")
            obj = self._java_expr(n.child_by_field_name("object"))
            return self._member_of(obj, _text(n.child_by_field_name("field"), self.src))
        if t == "method_invocation":
            inner_recv = n.child_by_field_name("object")
            recv = self._java_expr(inner_recv) if inner_recv is not None else None
            cat, targets, reason = self._resolve_call(recv, _text(n.child_by_field_name("name"), self.src))
            if cat == "resolved":
                return self._call_result(targets)
            if cat == "external":
                return _Receiver("external_chain", reason="résultat d'un appel externe")
            return _Receiver(cat, reason=reason)
        if t == "object_creation_expression":
            return self._type(_text(n.child_by_field_name("type"), self.src))
        if t == "parenthesized_expression" and n.named_children:
            return self._java_expr(n.named_children[0])
        if t == "cast_expression":
            return self._type(_text(n.child_by_field_name("type"), self.src))
        if t in ("string_literal", "text_block", "class_literal"):
            return _Receiver("external")
        if t == "scoped_identifier" or t == "type_identifier":
            return self._identifier(_text(n, self.src))
        return _Receiver("unresolved", reason=f"receveur non typé ({t})")

    def _java_node(self, n: Node) -> None:
        t, src = n.type, self.src
        if t == "method_invocation":
            obj = n.child_by_field_name("object")
            recv = self._java_expr(obj) if obj is not None else None
            self._record_call(n, recv, _text(n.child_by_field_name("name"), src))
        elif t == "object_creation_expression":
            self._record_creation(n, n.child_by_field_name("type"))
        elif t == "method_reference":
            parts = n.named_children
            if not parts:
                return
            name = _text(parts[-1], src) if len(parts) > 1 else "new"
            if _text(n, src).rstrip().endswith("::new"):
                self._record_creation(n, parts[0])
                return
            self._record_call(n, self._java_expr(parts[0]), name)
        elif t in ("type_identifier", "scoped_type_identifier"):
            if n.parent is not None and n.parent.type == "scoped_type_identifier":
                return
            self._record_type_ref(n, _text(n, src))
        elif t in ("marker_annotation", "annotation"):
            self._record_type_ref(n, _text(n.child_by_field_name("name"), src))

    # --- C#
    def _cs_conditional_holder(self, n: Node) -> Node | None:
        """Retourne le `conditional_access_expression` englobant dont `n` vient de la branche droite."""
        child: Node = n
        holder = n.parent
        while holder is not None:
            if holder.type == "conditional_access_expression":
                cond = holder.named_children[0] if holder.named_children else None
                if cond is None or _node_id(child) != _node_id(cond):
                    return holder
            child = holder
            holder = holder.parent
        return None

    def _cs_expr(self, n: Node | None) -> _Receiver:
        if n is None:
            return _Receiver("unresolved", reason="receveur absent")
        nid = _node_id(n)
        if nid in self._active_cs_nodes or len(self._active_cs_nodes) > 40:
            return _Receiver("unresolved", reason="récursion accès conditionnel")
        self._active_cs_nodes.add(nid)
        try:
            t, src = n.type, self.src
            text = _text(n, src)
            if t in ("identifier", "this_expression", "base_expression") or text in ("this", "base"):
                return self._identifier(text)
            if t == "generic_name":
                return self._identifier(_text(n.named_children[0], src))
            if t == "member_access_expression":
                obj = self._cs_expr(n.child_by_field_name("expression"))
                name_node = n.child_by_field_name("name")
                if name_node is not None and name_node.type == "generic_name":
                    name_node = name_node.named_children[0]
                return self._member_of(obj, _text(name_node, src))
            if t == "conditional_access_expression":
                if n.named_children:
                    return self._cs_expr(n.named_children[-1])
                return _Receiver("unresolved", reason="accès conditionnel")
            if t == "member_binding_expression":
                name_node = n.child_by_field_name("name")
                if name_node is not None and name_node.type == "generic_name":
                    name_node = name_node.named_children[0]
                holder = self._cs_conditional_holder(n)
                recv = (
                    self._cs_expr(holder.named_children[0])
                    if holder is not None and holder.named_children
                    else _Receiver("unresolved", reason="accès conditionnel")
                )
                return self._member_of(recv, _text(name_node, src))
            if t == "invocation_expression":
                recv, name = self._cs_callee(n)
                if name is None:
                    return _Receiver("unresolved", reason="appel non nommé")
                cat, targets, reason = self._resolve_call(recv, name)
                if cat == "resolved":
                    return self._call_result(targets)
                if cat == "external":
                    return _Receiver("external_chain", reason="résultat d'un appel externe")
                return _Receiver(cat, reason=reason)
            if t == "await_expression" and n.named_children:
                return self._cs_awaited(n.named_children[-1])
            if t == "object_creation_expression":
                return self._type(_text(n.child_by_field_name("type"), src))
            if t in ("parenthesized_expression",) and n.named_children:
                return self._cs_expr(n.named_children[0])
            if t == "cast_expression":
                return self._type(_text(n.child_by_field_name("type"), src))
            if t in ("predefined_type", "string_literal", "interpolated_string_expression"):
                return _Receiver("external")
            if t == "qualified_name":
                return self._identifier(text)
            return _Receiver("unresolved", reason=f"receveur non typé ({t})")
        finally:
            self._active_cs_nodes.discard(nid)

    def _cs_awaited(self, n: Node) -> _Receiver:
        """``await svc.GetAsync()`` : le type porté par la ``Task<T>`` rendue."""
        if n.type != "invocation_expression":
            return self._cs_expr(n)
        recv, name = self._cs_callee(n)
        cat, targets, reason = self._resolve_call(recv, name) if name else ("unresolved", [], "appel non nommé")
        if cat != "resolved":
            return _Receiver("external_chain" if cat == "external" else cat, reason=reason or "résultat d'un appel externe")
        owner, _, method = targets[0].partition("#")
        raw = (self.g.types[owner].methods.get(method) or "") if owner in self.g.types else ""
        inner = re.match(r"(?:[\w.]+\.)?(?:Task|ValueTask)\s*<(.+)>\s*$", raw, re.S)
        return self._type(inner.group(1), self.g.types[owner].ctx, owner) if inner else self._call_result(targets)

    def _cs_callee(self, n: Node) -> tuple[_Receiver | None, str | None]:
        fn = n.child_by_field_name("function")
        if fn is None:
            return None, None
        src = self.src
        if fn.type == "identifier":
            return None, _text(fn, src)
        if fn.type == "generic_name":
            return None, _text(fn.named_children[0], src)
        if fn.type == "member_access_expression":
            name_node = fn.child_by_field_name("name")
            if name_node is not None and name_node.type == "generic_name":
                name_node = name_node.named_children[0]
            return self._cs_expr(fn.child_by_field_name("expression")), _text(name_node, src)
        if fn.type == "member_binding_expression":  # a?.M() / a?.B()?.C()
            name_node = fn.child_by_field_name("name")
            if name_node is not None and name_node.type == "generic_name":
                name_node = name_node.named_children[0]
            holder = self._cs_conditional_holder(n)
            recv = (
                self._cs_expr(holder.named_children[0])
                if holder is not None and holder.named_children
                else _Receiver("unresolved", reason="accès conditionnel")
            )
            return recv, _text(name_node, src)
        return _Receiver("unresolved", reason=f"appelé non typé ({fn.type})"), _text(fn, src).rsplit(".", 1)[-1][:60]

    def _cs_node(self, n: Node) -> None:
        src = self.src
        t = n.type
        if t == "invocation_expression":
            recv, name = self._cs_callee(n)
            if name and name != "nameof":
                self._record_call(n, recv, name)
        elif t == "object_creation_expression":
            self._record_creation(n, n.child_by_field_name("type"))
        elif t == "base_list" or t == "type_argument_list":
            for c in n.named_children:
                for head in _cs_type_heads(c, src)[:1] if t == "base_list" else _cs_type_heads(c, src):
                    self._record_type_ref(c, head)
        elif t == "attribute":
            self._record_type_ref(n, _text(n.child_by_field_name("name"), src))
        if t == "object_creation_expression" or not n.child_count:
            return
        for i, c in enumerate(n.children):
            if n.field_name_for_child(i) in ("type", "returns"):
                for head in _cs_type_heads(c, src)[:1]:
                    self._record_type_ref(c, head)


class _TypeLevelWalker:
    """Ce qui est dans un type hors de ses méthodes : en-tête, champs, propriétés, initialiseurs."""

    def __init__(self, graph: CallGraph, info: TypeInfo, node: Node, parsed: ParsedFile,
                 member_nodes: set[tuple[int, int, str]], interest: set[str]) -> None:
        self.g, self.info, self.node, self.parsed = graph, info, node, parsed
        self.member_nodes = member_nodes
        self.interest = interest

    def run(self) -> None:
        pseudo = _Member(key=self.info.key, type_key=self.info.key, node=self.node,
                         src=self.parsed.src, ctx=self.info.ctx)
        walker = _MemberWalker(self.g, pseudo, self.interest)
        type_decls = JAVA_TYPE_DECLS if self.info.ctx.lang == "java" else CS_TYPE_DECLS
        stack = list(reversed(self.node.children))
        while stack:
            n = stack.pop()
            # Méthodes et types imbriqués ont leur propre passe.
            if _node_id(n) in self.member_nodes or n.type in type_decls:
                continue
            if self.info.ctx.lang == "java":
                walker._java_node(n)
            else:
                walker._cs_node(n)
            stack.extend(reversed(n.children))


def build_call_graph(files: Iterable[tuple[str, bytes]], interest_type_names: set[str] | None = None) -> CallGraph:
    """Construit le graphe sur des fichiers ``(chemin relatif, contenu)`` Java/C#."""
    graph = CallGraph()
    for path, src in files:
        lang = LANGUAGE_BY_SUFFIX.get("." + path.rsplit(".", 1)[-1].lower()) if "." in path else None
        if lang is None:
            continue
        graph.add_file(parse_declarations(path, src, lang))
    _spread_global_usings(graph)
    graph.link_supertypes()
    graph.build_edges(interest_type_names)
    return graph


def _spread_global_usings(graph: CallGraph) -> None:
    """Un ``global using`` vaut pour tous les fichiers du projet, pas pour le seul ``GlobalUsings.cs``."""
    declared = {p.rpartition("/")[0].removesuffix("/Properties"): f.ctx.global_wildcards
                for p, f in graph.files.items() if f.ctx.global_wildcards}
    if not declared:
        return
    seen: set[int] = set()
    for path, parsed in graph.files.items():
        usings = [u for folder, names in declared.items() if not folder or path.startswith(folder + "/") for u in names]
        for ctx in (parsed.ctx, *(t.ctx for t in parsed.types), *(m.ctx for m in parsed.members)):
            if usings and id(ctx.wildcards) not in seen:  # la liste est partagée par les contextes d'un même fichier
                seen.add(id(ctx.wildcards))
                ctx.wildcards.extend(u for u in dict.fromkeys(usings) if u not in ctx.wildcards)


def innermost_spans(spans: list[Span], line: int) -> list[Span]:
    """Les plus petites portées contenant la ligne. Plusieurs à égalité (membres écrits sur une même
    ligne) : toutes, faute de colonne dans un diff par lignes."""
    containing = [s for s in spans if s.start <= line <= s.end]
    if not containing:
        return []
    smallest = min(s.end - s.start for s in containing)
    return [s for s in containing if s.end - s.start == smallest]
