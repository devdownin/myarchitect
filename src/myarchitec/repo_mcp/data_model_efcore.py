"""Modèle EF Core lu dans le source C# : conventions, annotations, Fluent API et ``ModelSnapshot``.

Ordre de priorité d'EF Core respecté : Fluent API, puis annotations, puis conventions. L'instantané
de migration (``ModelSnapshot``) est lu à part, comme schéma physique de référence : le comparer au code
montre les évolutions du modèle qui n'ont pas de migration.
"""

from __future__ import annotations

from pathlib import PurePosixPath
import re
from typing import Any

from tree_sitter import Language, Node, Parser
import tree_sitter_c_sharp as ts_csharp

_LANG = Language(ts_csharp.language())
_COLLECTION_RE = re.compile(
    r"^(?:[\w.]*\.)?(?:I?List|I?Collection|IEnumerable|I?HashSet|ISet|IReadOnly(?:Collection|List|Set)|ObservableCollection"
    r"|SortedSet)<(.+)>$"
)
_VALUE_TYPES = frozenset(
    "bool byte sbyte short ushort int uint long ulong float double decimal char nint DateTime DateTimeOffset DateOnly "
    "TimeOnly TimeSpan Guid Int16 Int32 Int64 Boolean Decimal Double Single Byte Char Half Int128 BigInteger".split()
)
_REF_SCALARS = frozenset(
    "string String byte[] Uri IPAddress PhysicalAddress JsonDocument JsonElement Geometry Point Polygon LineString "
    "Version BitArray NpgsqlTsVector HierarchyId object Type".split()
)


# Appels Fluent API sans effet sur les tables et colonnes. Un appel hors de cette liste (extension maison ou d'une
# bibliothèque) peut ajouter des colonnes : l'entité est alors marquée incomplète.
_NEUTRAL_CALLS = frozenset(
    "HasIndex HasQueryFilter HasData Navigation AutoInclude HasComment HasAlternateKey HasCheckConstraint OnDelete "
    "HasPrincipalKey HasConstraintName HasDatabaseName HasFilter IncludeProperties IsClustered HasDefaultValue "
    "HasDefaultValueSql ValueGeneratedOnAdd ValueGeneratedNever ValueGeneratedOnUpdate ValueGeneratedOnAddOrUpdate "
    "IsConcurrencyToken IsRowVersion IsUnicode IsFixedLength HasPrecision UsePropertyAccessMode UseCollation "
    "HasField Metadata HasValue IsComplete HasAnnotation WithOwner UseIdentityColumn UseHiLo HasName IsDescending "
    "HasChangeTrackingStrategy Navigation IsMemoryOptimized HasTrigger HasValueGenerator SetPropertyAccessMode "
    "UseIdentityAlwaysColumn UseIdentityByDefaultColumn HasMethod HasOperators FindNavigation Property PrimitiveCollection "
    "ToTable ToView HasKey HasNoKey ComplexProperty OwnsOne OwnsMany Ignore HasOne HasMany WithOne WithMany HasForeignKey "
    "UsingEntity IsRequired HasColumnName HasMaxLength HasColumnType HasConversion HasComputedColumnSql IsUnique "
    "HasBaseType HasDiscriminator UseTptMappingStrategy UseTpcMappingStrategy UseTphMappingStrategy ToJson HasColumnOrder "
    "HasSentinel ToSqlQuery ToFunction ElementType UseSequence IsSparse HasJsonPropertyName GetNavigations".split()
)
_IDENTITY_TABLES = ("AspNetUsers", "AspNetRoles", None, "AspNetUserClaims", "AspNetUserRoles", "AspNetUserLogins",
                    "AspNetRoleClaims", "AspNetUserTokens")


def snake_case(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name).lower()


def _text(node: Node | None) -> str:
    return node.text.decode("utf-8", errors="replace") if node is not None and node.text else ""


def _string(node: Node | None) -> str | None:
    if node is None or node.type not in ("string_literal", "verbatim_string_literal"):
        return None
    return _text(node).lstrip("@").strip('"')


def _named(node: Node, *skip: str) -> list[Node]:
    return [c for c in node.named_children if c.type != "comment" and c.type not in skip]


def _args(node: Node | None) -> tuple[list[Node], dict[str, Node]]:
    """Arguments positionnels et nommés d'un appel ou d'un attribut."""
    pos: list[Node] = []
    named: dict[str, Node] = {}
    for a in _named(node) if node is not None else []:
        if a.type not in ("argument", "attribute_argument"):
            continue
        name = a.child_by_field_name("name")
        value = _named(a)[-1] if _named(a) else a
        if name is not None:
            named[_text(name)] = value
        else:
            pos.append(value)
    return pos, named


def _attributes(node: Node) -> dict[str, tuple[list[Node], dict[str, Node]]]:
    out: dict[str, tuple[list[Node], dict[str, Node]]] = {}
    for lst in node.children:
        if lst.type == "attribute_list":
            for a in lst.named_children:
                if a.type == "attribute":
                    name = _text(a.child_by_field_name("name")).rsplit(".", 1)[-1].removesuffix("Attribute")
                    out[name] = _args(next((c for c in a.children if c.type == "attribute_argument_list"), None))
    return out


def _bases(node: Node) -> list[str]:
    lst = next((c for c in node.children if c.type == "base_list"), None)
    out = []
    for c in _named(lst) if lst is not None else []:
        if c.type == "primary_constructor_base_type":
            c = _named(c)[0]
        if c.type != "argument_list":
            out.append(_text(c))
    return out


def _simple(type_name: str) -> str:
    return re.sub(r"<.*", "", type_name, flags=re.S).rsplit(".", 1)[-1].rstrip("?")


def _members_of(lam: Node | None) -> list[str]:
    """``x => x.A`` donne ``[A]``, ``x => new { x.A, x.B }`` donne ``[A, B]``, ``"A"`` donne ``[A]``."""
    if lam is None:
        return []
    lit = _string(lam)
    if lit is not None:
        return [lit]
    if lam.type != "lambda_expression":
        m = re.fullmatch(r"nameof\((?:\w+\.)*(\w+)\)", _text(lam))
        return [m.group(1)] if m else []
    body = lam.child_by_field_name("body")
    return re.findall(r"\b\w+!?\.(\w+)", _text(body)) if body is not None else []


def _chain(node: Node) -> tuple[Node, list[tuple[str, str | None, list[Node], dict[str, Node], int]]]:
    """Déplie ``a.B(..).C<T>(..)`` en ``(a, [(B, None, args), (C, T, args)])``."""
    calls: list[tuple[str, str | None, list[Node], dict[str, Node], int]] = []
    while node.type == "invocation_expression":
        fn = node.child_by_field_name("function")
        if fn is None or fn.type != "member_access_expression":
            break
        name = fn.child_by_field_name("name")
        generic = None
        if name is not None and name.type == "generic_name":
            tl = next((c for c in name.children if c.type == "type_argument_list"), None)
            generic = ", ".join(_text(c) for c in _named(tl)) if tl is not None else None
            name = name.named_children[0]
        pos, named = _args(node.child_by_field_name("arguments"))
        calls.append((_text(name), generic, pos, named, (name or node).start_point[0] + 1))
        nxt = fn.child_by_field_name("expression")
        if nxt is None:
            break
        node = nxt
    return node, list(reversed(calls))


def _invocations(node: Node) -> list[Node]:
    """Les chaînes d'appels les plus externes sous ``node``, sans entrer dans leurs arguments."""
    if node.type == "invocation_expression":
        return [node]
    return [x for c in node.named_children for x in _invocations(c)]


def _lambda(nodes: list[Node]) -> tuple[str, Node] | None:
    for n in nodes:
        if n.type == "lambda_expression":
            params = _text(n.child_by_field_name("parameters")).strip("()").split()
            body = n.child_by_field_name("body")
            if params and body is not None:
                return params[-1], body
    return None


def _is_false(pos: list[Node]) -> bool:
    return bool(pos) and _text(pos[0]) == "false"


def _new_cfg() -> dict[str, Any]:
    return {"table": None, "table_seen": False, "schema": None, "key": [], "props": {}, "ignored": set(), "rels": [],
            "owned": {}, "strategy": None, "keyless": False, "view": False, "base": None, "discriminator": None,
            "unique": [], "contexts": set(), "json": None, "extended": False}


def _stored_as_json(p: dict[str, Any]) -> bool:
    """Attribut du projet qui range l'objet dans une colonne : ``[JsonColumn]``. ``[JsonConverter]`` ne concerne que l'API."""
    return any(re.search(r"^Json(?:Column|b)", a) for a in p["attrs"])


class EfCoreReader:
    def __init__(self, nullable_dirs: dict[str, bool] | None = None) -> None:
        self._parser = Parser(_LANG)
        self._files: list[tuple[str, str, Node]] = []
        self.nullable_dirs = nullable_dirs or {}
        self.classes: dict[str, list[dict[str, Any]]] = {}
        self.scalars: set[str] = set()
        self.structs: set[str] = set()
        self.constants: dict[str, set[str]] = {}
        self.contexts: dict[tuple[str, str], dict[str, Any]] = {}
        self.cfg: dict[tuple[str, str], dict[str, Any]] = {}
        self.default_schema: dict[str, str] = {}
        self.snake: set[str] = set()
        self.dynamic: set[str] = set()
        self.snapshots: list[dict[str, Any]] = []
        self.limits: list[dict[str, Any]] = []
        self.global_usings: dict[str, set[str]] = {}

    # --- Index -----------------------------------------------------------------------------------
    def add(self, service: str, rel: str, raw: bytes) -> None:
        root = self._parser.parse(raw).root_node
        usings: set[str] = set()
        for c in root.children:
            if c.type == "using_directive":
                m = re.match(r"(global\s+)?using\s+(?:static\s+)?(?:\w+\s*=\s*)?([\w.]+)\s*;", _text(c))
                if m:
                    (self.global_usings.setdefault(service, set()) if m.group(1) else usings).add(m.group(2))
        self._files.append((service, rel, root))
        self._visit(root, service, rel, "", usings)

    def _nullable(self, rel: str, root_has: bool) -> bool:
        if root_has:
            return True
        for p in PurePosixPath(rel).parents:
            if p.as_posix() in self.nullable_dirs:
                return self.nullable_dirs[p.as_posix()]
        return False

    def _visit(self, node: Node, service: str, rel: str, ns: str, usings: set[str]) -> None:
        for c in node.children:
            if c.type == "file_scoped_namespace_declaration":
                ns = _text(c.child_by_field_name("name"))
                self._visit(c, service, rel, ns, usings)
            elif c.type == "namespace_declaration":
                name = _text(c.child_by_field_name("name"))
                self._visit(c.child_by_field_name("body") or c, service, rel, f"{ns}.{name}" if ns else name, usings)
            elif c.type == "enum_declaration":
                self.scalars.add(_text(c.child_by_field_name("name")))
            elif c.type in ("struct_declaration", "record_struct_declaration"):
                self.structs.add(_text(c.child_by_field_name("name")))
            elif c.type in ("class_declaration", "record_declaration"):
                self._class(c, service, rel, ns, usings)
            elif c.type == "declaration_list":
                self._visit(c, service, rel, ns, usings)

    def _class(self, c: Node, service: str, rel: str, ns: str, usings: set[str]) -> None:
        name = _text(c.child_by_field_name("name"))
        if any(ch.type == "struct" for ch in c.children):
            self.structs.add(name)
            return
        body = c.child_by_field_name("body")
        bases = _bases(c)
        if {"Migration", "ModelSnapshot"} & {_simple(b) for b in bases} or rel.endswith(".Designer.cs"):
            return  # code généré des migrations : un nom de migration peut être celui d'une entité
        qname = f"{ns}.{name}" if ns else name
        words = {_text(m) for m in c.children if m.type == "modifier"}
        cls = next((x for x in self.classes.get(name, []) if x["qname"] == qname and x["service"] == service), None)
        if cls is None:
            head = c.text.decode("utf-8", "replace") if c.text else ""
            cls = {"qname": qname, "name": name, "ns": ns, "service": service, "path": rel,
                   "line": (c.child_by_field_name("name") or c).start_point[0] + 1, "end_line": c.end_point[0] + 1,
                   "bases": [], "attrs": {}, "props": [], "fields": {}, "usings": usings, "abstract": "abstract" in words,
                   "generic": bool(re.match(r"[^{]*\b" + re.escape(name) + r"\s*<", head))}
            self.classes.setdefault(name, []).append(cls)
        cls["bases"] += bases  # classe partielle : les fichiers s'ajoutent
        cls["attrs"].update(_attributes(c))
        params = next((x for x in c.children if x.type == "parameter_list"), None)
        if c.type == "record_declaration" and params is not None:
            for p in params.named_children:
                if p.type == "parameter":
                    self._prop(cls, p, _text(p.child_by_field_name("type")), {"required"}, True)
        for m in body.children if body is not None else []:
            if m.type == "property_declaration":
                mods = {_text(x) for x in m.children if x.type == "modifier"}
                if "static" in mods or not mods & {"public", "internal", "required"}:
                    continue
                acc = _text(m.child_by_field_name("accessors"))
                self._prop(cls, m, _text(m.child_by_field_name("type")), mods, bool(re.search(r"\b(?:set|init)\b", acc)),
                           bool(acc))
            elif m.type == "field_declaration":
                fm = re.search(r"([\w.<>?\[\]]+)\s+(_?\w+)\s*(?:=|;)", _text(m))
                if fm and not re.search(r"\b(?:const|static)\b", _text(m)):
                    cls["fields"][fm.group(2)] = fm.group(1)
                for lit in re.finditer(r'\bconst\s+string\s+(\w+)\s*=\s*"([^"]*)"', _text(m)):
                    for key in (lit.group(1), f"{name}.{lit.group(1)}"):
                        self.constants.setdefault(key, set()).add(lit.group(2))
            elif m.type in ("class_declaration", "record_declaration", "enum_declaration", "struct_declaration"):
                if m.type == "enum_declaration":
                    self.scalars.add(_text(m.child_by_field_name("name")))
                elif m.type == "struct_declaration":
                    self.structs.add(_text(m.child_by_field_name("name")))
                else:
                    self._class(m, service, rel, qname, usings)

    def _prop(self, cls: dict[str, Any], node: Node, typ: str, mods: set[str], settable: bool, auto: bool = True) -> None:
        cls["props"].append({"name": _text(node.child_by_field_name("name")), "type": re.sub(r"\s+", "", typ),
                             "attrs": _attributes(node), "settable": settable, "auto": auto, "path": None,
                             "line": (node.child_by_field_name("name") or node).start_point[0] + 1})

    def resolve(self, name: str, ctx: dict[str, Any]) -> dict[str, Any] | None:
        full = re.sub(r"<.*", "", name).rstrip("?")
        cands = self.classes.get(_simple(name), [])
        if "." in full:  # nom qualifié, parfois relativement à l'espace de noms courant
            dotted = [c for c in cands if c["qname"] == full or c["qname"].endswith("." + full)]
            if dotted:
                return dotted[0]
        local = [c for c in cands if c["service"] == ctx["service"]] or cands
        if len(local) <= 1:
            return local[0] if local else None
        near = [c for c in local if c["ns"] == ctx["ns"]] or [c for c in local if ctx["ns"].startswith(c["ns"] + ".")]
        near = near or [c for c in local if c["ns"] in ctx["usings"] | self.global_usings.get(ctx["service"], set())]
        near = near or [c for c in cands if c["ns"] in ctx["usings"]]
        return near[0] if len(near) == 1 else None

    # --- Fluent API ------------------------------------------------------------------------------
    def _name_of(self, node: Node | None, where: dict[str, Any]) -> tuple[str | None, bool]:
        if node is None or re.sub(r"[\s()]|string\??", "", _text(node)) == "null":
            return None, True
        lit = _string(node)
        if lit is not None:
            return lit, True
        expr = _text(node)
        m = re.fullmatch(r"nameof\((?:\w+\.)*(\w+)\)", expr)
        if m:
            return m.group(1), True
        vals = self.constants.get(".".join(expr.split(".")[-2:])) or self.constants.get(expr) or set()
        if len(vals) == 1:
            return next(iter(vals)), True
        self.limits.append({"kind": "unresolved_name", "detail": f"Nom « {expr[:80]} » non résolu.", **where})
        return None, False

    def _entity_cfg(self, cls: dict[str, Any], context: str | None) -> dict[str, Any]:
        cfg = self.cfg.setdefault((cls["service"], cls["qname"]), _new_cfg())
        if context:
            cfg["contexts"].add(context)
        return cfg

    def _run(self, body: Node, env: dict[str, tuple[str, Any]], owner: dict[str, Any], rel: str,
             context: str | None) -> None:
        """Interprète un corps de configuration ; ``env`` lie les variables au modèle ou à une entité."""
        for decl in self._declarations(body):
            name, value = decl
            root, calls = _chain(value)
            bound = env.get(_text(root))
            if bound and bound[0] == "model" and calls and calls[0][0] == "Entity" and calls[0][1]:
                cls = self.resolve(calls[0][1], owner)
                if cls:
                    env = {**env, name: ("cfg", (cls, self._entity_cfg(cls, context)))}
        for inv in _invocations(body):
            root, calls = _chain(inv)
            bound = env.get(_text(root))
            if not bound or not calls:
                if re.search(r"\.GetEntityTypes\(", _text(inv)):
                    self._mark_dynamic(owner, rel, inv)
                continue
            if bound[0] == "model":
                self._model_call(calls, env, owner, rel, context, inv)
            else:
                self._entity_calls(bound[1][0], bound[1][1], calls, env, owner, rel, context)

    def _mark_dynamic(self, owner: dict[str, Any], rel: str, node: Node) -> None:
        loop = node
        while loop.parent is not None and loop.type not in ("foreach_statement", "block"):
            loop = loop.parent
        if re.search(r"SetTableName|SetColumnName|SetSchema|\.ToTable\(", _text(loop)) and owner["service"] not in self.dynamic:
            self.dynamic.add(owner["service"])
            self.limits.append({"kind": "dynamic_naming", "path": rel, "line": node.start_point[0] + 1,
                                "detail": "Noms physiques recalculés par une boucle sur le modèle : non affirmés."})

    @staticmethod
    def _declarations(body: Node) -> list[tuple[str, Node]]:
        out = []
        for st in body.named_children:
            if st.type == "local_declaration_statement":
                decl = next((c for c in st.named_children if c.type == "variable_declaration"), None)
                for v in decl.named_children if decl is not None else []:
                    if v.type == "variable_declarator":
                        val = next((c for c in v.named_children if c.type == "invocation_expression"), None)
                        if val is not None:
                            out.append((_text(v.child_by_field_name("name")), val))
        return out

    def _model_call(self, calls: list[Any], env: dict[str, Any], owner: dict[str, Any], rel: str, context: str | None,
                    inv: Node) -> None:
        name, generic, pos, _named_args, line = calls[0]
        if name == "HasDefaultSchema" and pos:
            schema, _ok = self._name_of(pos[0], {"path": rel, "line": line})
            if schema:
                self.default_schema[owner["service"]] = schema
        elif name in ("Entity", "Owned") and (generic or pos):
            t_name = generic or next((m.group(1) for p in pos[:1] if (m := re.match(r"typeof\((.+)\)", _text(p)))), None)
            cls = self.resolve(t_name, owner) if t_name else None
            if cls is None:
                if t_name:
                    self.limits.append({"kind": "unresolved_target", "path": rel, "line": line,
                                        "detail": f"Entité configurée « {t_name} » introuvable dans le code lu."})
                return
            if name == "Owned":
                cls["attrs"].setdefault("Owned", ([], {}))
                return
            cfg = self._entity_cfg(cls, context)
            lam = _lambda(pos)
            if lam:
                self._run(lam[1], {**env, lam[0]: ("cfg", (cls, cfg))}, owner, rel, context)
            self._entity_calls(cls, cfg, calls[1:], env, owner, rel, context)
        elif name == "Ignore" and generic:
            cls = self.resolve(generic, owner)
            if cls:
                cls["attrs"].setdefault("NotMapped", ([], {}))
        elif re.search(r"GetEntityTypes", _text(inv)):
            self._mark_dynamic(owner, rel, inv)

    def _entity_calls(self, cls: dict[str, Any], cfg: dict[str, Any], calls: list[Any], env: dict[str, Any],
                      owner: dict[str, Any], rel: str, context: str | None) -> None:
        prop: dict[str, Any] | None = None
        relation: dict[str, Any] | None = None
        owned: dict[str, Any] | None = None
        for name, generic, pos, named, line in calls:
            where = {"path": rel, "line": line}
            if name in ("ToTable", "ToView"):
                target = owned if owned is not None else cfg
                first = named.get("name") or (pos[0] if pos and pos[0].type != "lambda_expression" else None)
                if name == "ToView":
                    target["view"] = True
                if first is not None:
                    target["table"], ok = self._name_of(first, where)
                    target["table_seen"] = ok
                    target["table_unread"] = not ok
                sch = named.get("schema") or (pos[1] if len(pos) > 1 and pos[1].type != "lambda_expression" else None)
                if sch is not None:
                    target["schema"] = self._name_of(sch, where)[0]
            elif name == "HasKey":
                cfg["key"] = [m for p in pos for m in _members_of(p)]
            elif name == "HasNoKey":
                cfg["keyless"] = True
            elif name in ("Property", "PrimitiveCollection") and pos:
                mem = _members_of(pos[0])
                if mem:
                    prop = cfg["props"].setdefault(mem[-1], {"shadow_type": generic, **where})
                    relation = None
            elif name == "ComplexProperty" and pos or name in ("OwnsOne", "OwnsMany") and pos:
                mem = _members_of(pos[0])
                if mem:
                    owned = cfg["owned"].setdefault(mem[-1], {**_new_cfg(), "many": name == "OwnsMany"})
                    owned["type"] = generic
                    owned["complex"] = name == "ComplexProperty"
                    lam = _lambda(pos[1:])
                    if lam:
                        o_prop = next((p for p in cls["props"] if p["name"] == mem[-1]), None)
                        o_type = o_prop["type"] if o_prop else generic or cls["fields"].get(mem[-1])
                        o_cls = self.resolve(self._element(o_type), cls) if o_type else None
                        self._run(lam[1], {**env, lam[0]: ("cfg", (o_cls or cls, owned))}, owner, rel, context)
            elif name == "ToJson":
                (owned if owned is not None else cfg)["json"] = (_string(pos[0]) if pos else None) or True
            elif name not in _NEUTRAL_CALLS:
                cfg["extended"] = True
            elif name == "Ignore" and pos:
                cfg["ignored"].update(_members_of(pos[0]))
            elif name in ("HasOne", "HasMany"):
                relation = {"many": name == "HasMany", "nav": (_members_of(pos[0]) or [None])[0] if pos else None,
                            "target": generic, "inverse": None, "inverse_many": None, "fk": [], "fk_on": None,
                            "required": None, "join": None, **where}
                cfg["rels"].append(relation)
                prop = None
            elif name in ("WithOne", "WithMany") and relation is not None:
                relation["inverse_many"] = name == "WithMany"
                relation["inverse"] = (_members_of(pos[0]) or [None])[0] if pos else None
            elif name == "HasForeignKey" and relation is not None:
                relation["fk"] = [m for p in pos for m in _members_of(p)]
                relation["fk_on"] = generic
                if len(relation["fk"]) > 1 and not generic and all(p.type != "lambda_expression" for p in pos):
                    t_cls = self.resolve(relation["fk"][0], owner)
                    if t_cls is not None:  # HasForeignKey("TypeDépendant", "Propriété")
                        relation["fk_on"], relation["fk"] = t_cls["name"], relation["fk"][1:]
            elif name == "UsingEntity" and relation is not None:
                jt = _string(pos[0]) if pos else None
                m = next((re.search(r"\.ToTable\(\s*\"([^\"]+)\"", _text(p)) for p in pos if "ToTable" in _text(p)), None)
                relation["join"] = m.group(1) if m else jt
                relation["join_entity"] = generic
            elif name == "IsRequired":
                if relation is not None:
                    relation["required"] = not _is_false(pos)
                elif prop is not None:
                    prop["required"] = not _is_false(pos)
            elif name == "HasColumnName" and prop is not None and pos:
                prop["column"], ok = self._name_of(pos[0], where)
                prop["column_unread"] = not ok
            elif name == "HasMaxLength" and prop is not None and pos and _text(pos[0]).isdigit():
                prop["length"] = int(_text(pos[0]))
            elif name == "HasColumnType" and prop is not None and pos:
                prop["db_type"] = _string(pos[0])
            elif re.fullmatch(r"Has\w*Conversion", name) and prop is not None:  # et ses variantes maison : HasJsonConversion…
                prop["converted"] = True
            elif name in ("HasComputedColumnSql",) and prop is not None:
                prop["computed"] = True
            elif name == "HasIndex":
                prop = {"index": [m for p in pos for m in _members_of(p)]}
            elif name == "IsUnique" and prop is not None and "index" in prop and not _is_false(pos):
                cfg["unique"].append(prop["index"])
            elif name == "HasBaseType":
                cfg["base"] = generic or (_string(pos[0]) if pos else None)
            elif name == "HasDiscriminator":
                cfg["discriminator"] = (_members_of(pos[0]) or [None])[0] if pos else None
            elif name in ("UseTptMappingStrategy", "UseTpcMappingStrategy", "UseTphMappingStrategy"):
                cfg["strategy"] = {"UseTpt": "JOINED", "UseTpc": "TABLE_PER_CLASS", "UseTph": "SINGLE_TABLE"}[name[:6]]

    @staticmethod
    def _element(typ: str) -> str:
        m = _COLLECTION_RE.match(typ.rstrip("?"))
        return m.group(1).rstrip("?") if m else typ.rstrip("?")

    # --- Construction ----------------------------------------------------------------------------
    def build(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        self._find_contexts()
        if not self.contexts and not self.snapshots:
            return [], [], self.limits
        self._configure()
        model = self._discover()
        entities = {k: self._entity(k, cls, model) for k, cls in sorted(model.items())}
        self._relations(model, entities)
        ordered = [e for e in entities.values() if e is not None]
        return ordered, self.snapshots, self.limits

    def _is_context(self, cls: dict[str, Any], depth: int = 0) -> bool:
        for b in cls["bases"]:
            if re.fullmatch(r"\w*DbContext", _simple(b)):
                return True
            sup = self.resolve(b, cls)
            if sup is not None and sup is not cls and depth < 5 and self._is_context(sup, depth + 1):
                return True
        return False

    def _find_contexts(self) -> None:
        for group in list(self.classes.values()):
            for cls in group:
                if self._is_context(cls):
                    self.contexts[(cls["service"], cls["qname"])] = cls

    def _configure(self) -> None:
        for service, rel, root in self._files:
            raw = root.text or b""
            if b"UseSnakeCaseNamingConvention" in raw:
                self.snake.add(service)
            if b"ModelBuilder" not in raw and b"EntityTypeBuilder" not in raw:
                continue
            stack = [root]
            while stack:
                n = stack.pop()
                if n.type == "class_declaration":
                    bases = [_simple(b) for b in _bases(n)]
                    if "ModelSnapshot" in bases or "Migration" in bases or (
                        "BuildTargetModel" in _text(n) and rel.endswith(".Designer.cs")):
                        if "ModelSnapshot" in bases:
                            self._snapshot(n, service, rel)
                        continue
                if n.type == "method_declaration":
                    self._config_method(n, service, rel)
                stack.extend(n.children)

    def _config_method(self, n: Node, service: str, rel: str) -> None:
        params = n.child_by_field_name("parameters")
        body = n.child_by_field_name("body")
        if params is None or body is None:
            return
        holder = n.parent
        while holder is not None and holder.type != "class_declaration":
            holder = holder.parent
        h_name = _text(holder.child_by_field_name("name")) if holder is not None else ""
        owner = next((c for c in self.classes.get(h_name, []) if c["path"] == rel or c["service"] == service), None)
        if owner is None:
            return
        context = owner["qname"] if (service, owner["qname"]) in self.contexts else None
        env: dict[str, tuple[str, Any]] = {}
        for p in params.named_children:
            typ, name = _text(p.child_by_field_name("type")), _text(p.child_by_field_name("name"))
            if _simple(typ) == "ModelBuilder":
                env[name] = ("model", None)
            elif _simple(typ) == "EntityTypeBuilder" and "<" in typ:
                cls = self.resolve(typ[typ.index("<") + 1 : -1], owner)
                if cls is not None:
                    env[name] = ("cfg", (cls, self._entity_cfg(cls, None)))
        if env:
            self._run(body, env, owner, rel, context)

    def _discover(self) -> dict[tuple[str, str], dict[str, Any]]:
        """Entités du modèle : ``DbSet``, Fluent API, puis fermeture par les navigations."""
        model: dict[tuple[str, str], dict[str, Any]] = {}
        self.dbset: dict[tuple[str, str], str] = {}
        queue: list[tuple[dict[str, Any], set[str]]] = []
        for (_svc, q), ctx in sorted(self.contexts.items()):
            for b in ctx["bases"]:
                m = re.match(r"Identity(?:User)?DbContext<(.+)>$", re.sub(r"\s+", "", b), re.S)
                for arg, t_name in zip(m.group(1).split(",") if m else (), _IDENTITY_TABLES, strict=False):
                    user = self.resolve(arg, ctx) if t_name else None
                    if user is not None:
                        self.dbset.setdefault((user["service"], user["qname"]), str(t_name))
                        queue.append((user, {q}))
            for p in ctx["props"]:
                m = re.match(r"(?:[\w.]*\.)?(?:Db|IDb)Set<(.+)>\??$", p["type"])
                if not m:
                    continue
                cls = self.resolve(m.group(1), ctx)
                if cls is None:
                    self.limits.append({"kind": "unresolved_target", "path": ctx["path"], "line": p["line"],
                                        "detail": f"DbSet<{m.group(1)}> : classe introuvable dans le code lu."})
                    continue
                self.dbset.setdefault((cls["service"], cls["qname"]), p["name"])
                queue.append((cls, {q}))
        by_q = {k: c for group in self.classes.values() for c in group for k in [(c["service"], c["qname"])]}
        for key, cfg in self.cfg.items():
            if key in by_q:
                queue.append((by_q[key], set(cfg["contexts"])))
        # Un contexte dérivé (OmbiSqliteContext : OmbiContext) porte les entités de sa base.
        derived: dict[str, set[str]] = {}
        for ctx in self.contexts.values():
            cur, up = ctx, self._base(ctx)
            while up is not None and up is not cur and ctx["qname"] not in derived.setdefault(up["qname"], set()):
                derived[up["qname"]].add(ctx["qname"])
                cur, up = up, self._base(up)
        queue = [(c, ctxs | {d for q in ctxs for d in derived.get(q, ())}) for c, ctxs in queue]
        self.entity_contexts: dict[tuple[str, str], set[str]] = {}
        while queue:
            cls, ctxs = queue.pop()
            key = (cls["service"], cls["qname"])
            known = self.entity_contexts.setdefault(key, set())
            if key in model and ctxs <= known:
                continue
            known |= ctxs
            if "Owned" in cls["attrs"] or "NotMapped" in cls["attrs"] or "ComplexType" in cls["attrs"]:
                continue
            model[key] = cls
            cfg = self.cfg.get(key, _new_cfg())
            for p, src in self._all_props(cls, None):
                if p["name"] in cfg["ignored"] or "NotMapped" in p["attrs"] or p["name"] in cfg["owned"]:
                    continue
                target = self._navigation(p, src, cfg)
                if target is not None:
                    queue.append((target, set(ctxs)))
        return model

    def _navigation(self, p: dict[str, Any], src: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any] | None:
        """La classe visée si la propriété est une navigation, sinon ``None``."""
        el = self._element(p["type"])
        name = _simple(el)
        if name in _VALUE_TYPES or el in _REF_SCALARS or name in _REF_SCALARS or name in self.scalars or name in self.structs:
            return None
        backed = {f"_{p['name']}".lower(), p["name"].lower()} & {f.lower() for f in src["fields"]}
        if p["name"] in cfg["props"] or p["name"] in cfg["key"] or not p["auto"] and not backed:
            return None  # configurée comme propriété ou clé : identifiant typé, conversion, JSON…
        if _stored_as_json(p):
            return None
        # En lecture seule, EF Core ne la voit pas de lui-même ; nommée par HasOne(x => x.Y), il la remplit.
        named = p["name"] in {r["nav"] for r in cfg["rels"]}
        if not p["settable"] and not named and not _COLLECTION_RE.match(p["type"].rstrip("?")):
            return None
        target = self.resolve(el, src)
        if target is None or {"Owned", "ComplexType", "NotMapped"} & set(target["attrs"]):
            return None
        return target

    def _base(self, cls: dict[str, Any]) -> dict[str, Any] | None:
        for b in cls["bases"]:
            sup = self.resolve(b, cls)
            if sup is None or sup is cls:  # même nom simple dans un autre projet : Core.Order : Domain.Order
                others = [c for c in self.classes.get(_simple(b), []) if c is not cls]
                imported = [c for c in others if c["ns"] in cls["usings"]]
                sup = imported[0] if len(imported) == 1 else others[0] if len(others) == 1 and sup is cls else None
            if sup is not None:
                return sup
        return None

    def _all_props(self, cls: dict[str, Any],
                   model: dict[tuple[str, str], dict[str, Any]] | None) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        """Propriétés de la classe et de ses bases ; s'arrête à une base qui est elle-même une entité."""
        out = [(p, cls) for p in cls["props"]]
        cur, seen = cls, {cls["qname"]}
        while (sup := self._base(cur)) is not None and sup["qname"] not in seen:
            if model is not None and (sup["service"], sup["qname"]) in model:
                break
            seen.add(sup["qname"])
            names = {p["name"] for p, _c in out}
            out = [(p, sup) for p in sup["props"] if p["name"] not in names] + out
            cur = sup
        return out

    def _physical(self, name: str, service: str) -> str:
        return snake_case(name) if service in self.snake else name

    def _root(self, cls: dict[str, Any], model: dict[Any, Any]) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        """``(entité parente directe, racine de la hiérarchie)``."""
        parent, root, cur, seen = None, cls, cls, {cls["qname"]}
        while (sup := self._base(cur)) is not None and sup["qname"] not in seen:
            seen.add(sup["qname"])
            if (sup["service"], sup["qname"]) in model:
                parent = parent or sup
                root = sup
            cur = sup
        return parent, root

    def _attr(self, p: dict[str, Any], src: dict[str, Any], conf: dict[str, Any], service: str,
              prefix: str = "") -> dict[str, Any]:
        a = p["attrs"]
        where = {"path": src["path"], "line": p["line"]}
        declared = conf.get("column")
        unread = conf.get("column_unread", False)
        if not declared and not unread and "Column" in a:
            pos, named = a["Column"]
            if pos or "Name" in named:
                declared, ok = self._name_of(pos[0] if pos else named["Name"], where)
                unread = not ok
        typ = p["type"]
        base = typ.rstrip("?")
        value_type = _simple(base) in _VALUE_TYPES or _simple(base) in self.scalars or _simple(base) in self.structs
        nrt = self._nullable(src["path"], src.get("nullable_on", False))
        required = conf.get("required")
        if required is None:
            required = "Required" in a or (value_type or nrt) and not typ.endswith("?")
        db_type = conf.get("db_type")
        if not db_type and "Column" in a and "TypeName" in a["Column"][1]:
            db_type = _string(a["Column"][1]["TypeName"])
        length = conf.get("length")
        for ann in ("MaxLength", "StringLength"):
            if length is None and ann in a and a[ann][0] and _text(a[ann][0][0]).isdigit():
                length = int(_text(a[ann][0][0]))
        return {
            "name": f"{prefix}{p['name']}", "type": typ, "db_type": db_type,
            "column": declared or self._physical(f"{prefix.replace('.', '_')}{p['name']}", service),
            "qualification": "UNKNOWN" if unread or bool(self.dynamic) else "DECLARED" if declared else "INFERRED",
            "pk": False, "nullable": not required, "nullable_declared": True, "unique": False, "length": length,
            "version": "Timestamp" in a, "generated": False, "origin": None, "secondary_table": None,
            "computed": bool(conf.get("computed")), **where,
        }

    def _json_attr(self, p: dict[str, Any], src: dict[str, Any], o_cfg: dict[str, Any], service: str) -> dict[str, Any]:
        """Objet stocké dans une seule colonne JSON."""
        conf = {"column": o_cfg["json"] if isinstance(o_cfg["json"], str) else None, "db_type": "json"}
        at = self._attr({**p, "attrs": {}}, src, conf, service)
        at.update(origin="colonne JSON", nullable_declared=False)
        return at

    def _flatten(self, cls: dict[str, Any], cfg: dict[str, Any], service: str, prefix: str, origin: str,
                 optional: bool, depth: int = 0) -> list[dict[str, Any]]:
        out = []
        for p, src in self._all_props(cls, None):
            if p["name"] in cfg["ignored"] or "NotMapped" in p["attrs"] or not (p["settable"] or p["name"] in cfg["props"]):
                continue
            sub = self.resolve(self._element(p["type"]), src)
            if sub is not None and depth < 4 and p["name"] not in cfg["props"] and (
                p["name"] in cfg["owned"] or {"Owned", "ComplexType"} & set(sub["attrs"])):
                out += self._flatten(sub, cfg["owned"].get(p["name"], _new_cfg()), service, f"{prefix}{p['name']}.",
                                     f"embarqué de {sub['name']}", optional or p["type"].endswith("?"), depth + 1)
                continue
            if sub is not None and _simple(self._element(p["type"])) not in self.scalars | self.structs and not (
                cfg["props"].get(p["name"], {}).get("converted") or _stored_as_json(p)):
                continue
            at = self._attr(p, src, cfg["props"].get(p["name"], {}), service, prefix)
            at["origin"] = origin
            at["nullable"] = at["nullable"] or optional
            at["nullable_declared"] = not optional
            out.append(at)
        return out

    def _entity(self, key: tuple[str, str], cls: dict[str, Any], model: dict[Any, Any]) -> dict[str, Any] | None:
        service = cls["service"]
        cfg = self.cfg.get(key, _new_cfg())
        parent, root = self._root(cls, model)
        attrs: list[dict[str, Any]] = []
        rels: list[dict[str, Any]] = []
        for p, src in self._all_props(cls, model):
            conf = cfg["props"].get(p["name"], {})
            if p["name"] in cfg["ignored"] or "NotMapped" in p["attrs"]:
                continue
            el_cls = self.resolve(self._element(p["type"]), src)
            o_cfg = cfg["owned"].get(p["name"])
            is_owned = o_cfg is not None or (
                el_cls is not None and {"Owned", "ComplexType"} & set(el_cls["attrs"]) and p["settable"])
            if is_owned and o_cfg and (o_cfg["json"] or o_cfg.get("complex") and _COLLECTION_RE.match(p["type"].rstrip("?"))):
                attrs.append(self._json_attr(p, src, o_cfg, service))
                continue
            if is_owned and el_cls is not None:
                o_cfg = o_cfg or _new_cfg()
                many = bool(_COLLECTION_RE.match(p["type"].rstrip("?")))
                if many or o_cfg["table"]:
                    rels.append({"field": p["name"], "target": None, "target_name": el_cls["name"], "owning": True,
                                 "cardinality": "1-N" if many else "1-1", "optional": True, "columns": [],
                                 "join_table": self._physical(o_cfg["table"], service) if o_cfg["table"] else None,
                                 "element_collection": True, "path": src["path"], "line": p["line"],
                                 "qualification": "DECLARED" if o_cfg["table"] else "INFERRED"})
                else:
                    attrs += self._flatten(el_cls, o_cfg, service, f"{p['name']}.", f"embarqué de {el_cls['name']}",
                                           p["type"].endswith("?") or not self._nullable(src["path"], False))
                continue
            if self._navigation(p, src, cfg) is not None:
                continue
            if not p["settable"] and not conf and p["name"] not in cfg["key"]:
                continue
            element = self._element(p["type"])
            known = (_simple(element) in _VALUE_TYPES or element in _REF_SCALARS or _simple(element) in _REF_SCALARS
                     or _simple(element) in self.scalars | self.structs or bool(conf) or "Column" in p["attrs"])
            if not known and _COLLECTION_RE.match(p["type"].rstrip("?")) and p["name"] not in cfg["key"]:
                self.limits.append({"kind": "unresolved_target", "path": src["path"], "line": p["line"],
                                    "detail": f"{cls['name']}.{p['name']} : type « {element} » hors du code lu."})
                continue
            at = self._attr(p, src, conf, service)
            if not known and p["name"] not in cfg["key"]:
                at["qualification"] = "UNKNOWN"  # type externe : colonne convertie ou navigation, le code lu ne tranche pas
            at["origin"] = None if src is cls else f"hérité de {src['name']}"
            attrs.append(at)
        for name, o_cfg in cfg["owned"].items():  # DDD : b.OwnsOne<Term>("_term", …) sur un champ privé
            typ = o_cfg.get("type") or cls["fields"].get(name)
            el_cls = self.resolve(self._element(typ), cls) if typ else None
            if el_cls is None or any(p["name"] == name for p, _s in self._all_props(cls, model)):
                continue
            if o_cfg["json"]:
                attrs.append(self._json_attr({"name": name, "type": typ, "line": cls["line"]}, cls, o_cfg, service))
            elif o_cfg["many"] or o_cfg["table"]:
                rels.append({"field": name, "target": None, "target_name": el_cls["name"], "owning": True,
                             "cardinality": "1-N" if o_cfg["many"] else "1-1", "optional": True, "columns": [],
                             "join_table": self._physical(o_cfg["table"], service) if o_cfg["table"] else None,
                             "element_collection": True, "path": cls["path"], "line": cls["line"],
                             "qualification": "DECLARED" if o_cfg["table"] else "INFERRED"})
            else:
                attrs += self._flatten(el_cls, o_cfg, service, f"{name}.", f"embarqué de {el_cls['name']}", True)
        names = {a["name"] for a in attrs}
        for name, conf in cfg["props"].items():
            typ = conf.get("shadow_type") or cls["fields"].get(name)
            if name not in names and typ:  # b.Property<int>("X"), ou champ privé b.Property("_x")
                at = self._attr({"name": name, "type": typ, "attrs": {}, "line": conf["line"]},
                                {"path": conf["path"]}, conf, service)
                at["origin"] = "champ privé" if name in cls["fields"] else "propriété fantôme EF"
                attrs.append(at)
        if parent is None and not cfg["keyless"] and "Keyless" not in cls["attrs"]:
            keys = cfg["key"] or [a["name"] for (p, _s) in self._all_props(cls, model) if "Key" in p["attrs"]
                                  for a in attrs if a["name"] == p["name"]]
            if not keys and "PrimaryKey" in cls["attrs"]:
                keys = [m for n in cls["attrs"]["PrimaryKey"][0] for m in _members_of(n)]
            keys = keys or next(([a["name"]] for cand in ("id", f"{cls['name']}id".lower()) for a in attrs
                                 if a["name"].lower() == cand), [])
            for a in attrs:
                if a["name"] in keys:
                    a.update(pk=True, nullable=False)
            if not keys and not self._external_base(cls):
                self.limits.append({"kind": "no_key", "path": cls["path"], "line": cls["line"],
                                    "detail": f"{cls['name']} : aucune clé primaire lue."})
        for u in cfg["unique"]:
            for a in attrs:
                if u == [a["name"]]:
                    a["unique"] = True
        external = self._external_base(cls)
        if external:
            self.limits.append({"kind": "unread_superclass", "path": cls["path"], "line": cls["line"],
                                "detail": f"{cls['name']} hérite de {external}, hors du code lu : ses propriétés héritées "
                                          "peuvent manquer."})
        t_name, schema, declared, unread = cfg["table"], cfg["schema"], bool(cfg["table"]), cfg.get("table_unread", False)
        if not t_name and "Table" in cls["attrs"]:
            pos, named = cls["attrs"]["Table"]
            t_name, ok = self._name_of(pos[0] if pos else None, {"path": cls["path"], "line": cls["line"]})
            declared, unread = bool(t_name), unread or not ok
            if "Schema" in named:
                schema = schema or self._name_of(named["Schema"], {"path": cls["path"], "line": cls["line"]})[0]
        root_cfg = self.cfg.get((root["service"], root["qname"]), _new_cfg())
        strategy = None
        if parent is not None:
            strategy = root_cfg["strategy"] or ("JOINED" if declared else "SINGLE_TABLE")
        elif cfg["strategy"]:
            strategy = cfg["strategy"]
        return {
            "id": cls["qname"], "name": cls["name"], "language": "csharp", "service": service, "package": cls["ns"],
            "table": t_name if declared else self._physical(self.dbset.get(key) or cls["name"], service),
            "schema": schema or self.default_schema.get(service),
            "table_qualification": "UNKNOWN" if unread or bool(self.dynamic) else
            "DECLARED" if declared else "INFERRED",
            "abstract": cls["abstract"], "extends": parent["qname"] if parent else None, "strategy": strategy,
            "root": root["qname"], "attributes": attrs, "relations": rels, "path": cls["path"], "line": cls["line"],
            "end_line": cls["end_line"], "discriminator": root_cfg["discriminator"] or "Discriminator",
            "view": cfg["view"], "incomplete": bool(external) or cfg["extended"], "contexts": sorted(self.entity_contexts.get(key, ())),
        }

    def _external_base(self, cls: dict[str, Any]) -> str | None:
        """Première classe de base (pas une interface) que le code lu ne contient pas."""
        cur, seen = cls, {cls["qname"]}
        while cur["bases"]:
            sup = self._base(cur)
            if sup is None:
                b = cur["bases"][0]
                return None if re.match(r"I[A-Z]", _simple(b)) else b
            if sup["qname"] in seen:
                return None
            seen.add(sup["qname"])
            cur = sup
        return None

    # --- Relations -------------------------------------------------------------------------------
    def _relations(self, model: dict[Any, dict[str, Any]], entities: dict[Any, dict[str, Any] | None]) -> None:
        for key, e in entities.items():
            if e and e["strategy"] == "SINGLE_TABLE" and e["extends"]:
                root = entities.get((e["service"], e["root"]))
                if root:
                    e.update(table=root["table"], schema=root["schema"], table_qualification=root["table_qualification"])
        navs: dict[tuple[Any, str], dict[str, Any]] = {}
        for key, cls in model.items():
            cfg = self.cfg.get(key, _new_cfg())
            for p, src in self._all_props(cls, model):
                if p["name"] in cfg["ignored"] or "NotMapped" in p["attrs"] or p["name"] in cfg["owned"]:
                    continue
                t = self._navigation(p, src, cfg)
                if t is not None and (t["service"], t["qname"]) in model:
                    navs[(key, p["name"])] = {"prop": p, "src": src, "target": (t["service"], t["qname"]),
                                              "many": bool(_COLLECTION_RE.match(p["type"].rstrip("?")))}
        used: set[tuple[Any, str]] = set()
        for key, cls in model.items():
            for r in self.cfg.get(key, _new_cfg())["rels"]:
                if r["inverse_many"] is None and r["nav"]:
                    continue  # HasMany(x => x.A) sans WithOne : EF apparie par convention
                nav = navs.get((key, r["nav"])) if r["nav"] else None
                t_cls = self.resolve(r["target"], cls) if r["target"] else None
                other = nav["target"] if nav else (t_cls["service"], t_cls["qname"]) if t_cls else None
                if other is None or other not in entities:
                    continue
                if r["nav"]:
                    used.add((key, r["nav"]))
                if r["inverse"]:
                    used.add((other, r["inverse"]))
                self._link(entities, navs, key, other, r["nav"], r["inverse"], r["many"], bool(r["inverse_many"]), r)
        for (key, name), nav in sorted(navs.items(), key=lambda x: (x[1]["many"], x[0])):
            if (key, name) in used:
                continue
            other = nav["target"]
            back = [n for (k, n), v in navs.items() if k == other and v["target"] == key and (k, n) not in used
                    and (k, n) != (key, name)]
            mine = [n for (k, n), v in navs.items() if k == key and v["target"] == other and (k, n) not in used]
            inv_attr = nav["prop"]["attrs"].get("InverseProperty")
            inverse = (_members_of(inv_attr[0][0]) or [None])[0] if inv_attr and inv_attr[0] else None
            inverse = inverse or next((n for n in back if (ia := navs[(other, n)]["prop"]["attrs"].get("InverseProperty"))
                                       and ia[0] and _members_of(ia[0][0]) == [name]), None)
            if inverse is None and len(back) == 1 and len(mine) == 1 and other != key:
                inverse = back[0]
            elif inverse is None and back and other != key:
                self.limits.append({"kind": "ambiguous_relation", "path": nav["src"]["path"], "line": nav["prop"]["line"],
                                    "detail": f"{model[key]['name']}.{name} : plusieurs navigations possibles, "
                                              "appariement non affirmé."})
            used.add((key, name))
            if inverse:
                used.add((other, inverse))
            inv_many = navs[(other, inverse)]["many"] if inverse and (other, inverse) in navs else not nav["many"]
            self._link(entities, navs, key, other, name, inverse, nav["many"], inv_many, None)

    def _link(self, entities: dict[Any, Any], navs: dict[Any, Any], a: Any, b: Any, a_nav: str | None, b_nav: str | None,
              a_many: bool, b_many: bool, fluent: dict[str, Any] | None) -> None:
        """``a_nav`` pointe vers ``b`` ; ``a_many`` : c'est une collection."""
        ea, eb = entities[a], entities[b]
        if ea is None or eb is None:
            return

        def where(key: Any, nav: str | None) -> dict[str, Any]:
            n = navs.get((key, nav)) if nav else None
            if n:
                return {"path": n["src"]["path"], "line": n["prop"]["line"]}
            if fluent:
                return {"path": fluent["path"], "line": fluent["line"]}
            return {"path": entities[key]["path"], "line": entities[key]["line"]}

        if a_many and b_many:
            join = fluent.get("join") if fluent else None
            j_ent = fluent.get("join_entity") if fluent else None
            for key, e, o, nav, inv, owning in ((a, ea, eb, a_nav, b_nav, True), (b, eb, ea, b_nav, a_nav, False)):
                if nav:
                    e["relations"].append({"field": nav, "target": o["id"], "target_name": o["name"], "cardinality": "N-N",
                                           "owning": owning, "mapped_by": None if owning else inv, "optional": True,
                                           "columns": [], "join_table": join, "join_entity": j_ent, "pk": False,
                                           "qualification": "DECLARED" if join else "INFERRED", **where(key, nav)})
            return
        if not a_many and not b_many:  # 1-1 : le côté qui porte la clé étrangère est dépendant
            dep_is_a = self._dependent_is_a(ea, eb, a_nav, b_nav, fluent)
            if dep_is_a is None:
                self.limits.append({"kind": "ambiguous_dependent", "detail": f"{ea['name']} – {eb['name']} : côté "
                                    "dépendant du 1-1 non déterminé.", **where(a, a_nav)})
                dep_is_a = True
        else:
            dep_is_a = not a_many
        dep_k, dep, prin, d_nav, p_nav = (a, ea, eb, a_nav, b_nav) if dep_is_a else (b, eb, ea, b_nav, a_nav)
        prin_k = b if dep_is_a else a
        card = "1-1" if not a_many and not b_many else "N-1"
        fks = list(fluent["fk"]) if fluent else []
        fks = fks or self._fk_annotation(navs, dep_k, dep, d_nav)
        cols, optional = self._fk_columns(dep, prin, d_nav, fks, entities)
        if fluent and fluent["required"] is not None:
            optional = not fluent["required"]
        elif d_nav and (dep_k, d_nav) in navs and "Required" in navs[(dep_k, d_nav)]["prop"]["attrs"]:
            optional = False
        dep["relations"].append({
            "field": d_nav or f"→ {prin['name']}", "target": prin["id"], "target_name": prin["name"], "cardinality": card,
            "owning": True, "mapped_by": None, "optional": optional, "columns": cols, "column_table": dep["table"],
            "join_table": None, "pk": False, "qualification": "DECLARED" if fks else "INFERRED", **where(dep_k, d_nav)})
        if p_nav:
            prin["relations"].append({
                "field": p_nav, "target": dep["id"], "target_name": dep["name"], "owning": False,
                "cardinality": "1-1" if card == "1-1" else "1-N", "mapped_by": d_nav, "optional": True, "columns": [],
                "join_table": None, "pk": False, "qualification": "DECLARED" if fks else "INFERRED",
                **where(prin_k, p_nav)})

    @staticmethod
    def _convention_fk(dep: dict[str, Any], prin: dict[str, Any], nav: str | None, pks: list[str]) -> str | None:
        names = {a["name"].lower(): a["name"] for a in dep["attributes"]}
        pk = pks[0] if len(pks) == 1 else "Id"
        for cand in ([f"{nav}{pk}", f"{nav}Id"] if nav else []) + [f"{prin['name']}{pk}", f"{prin['name']}Id"]:
            if cand.lower() in names:
                return names[cand.lower()]
        return None

    def _dependent_is_a(self, ea: dict[str, Any], eb: dict[str, Any], a_nav: str | None, b_nav: str | None,
                        fluent: dict[str, Any] | None) -> bool | None:
        if fluent and fluent["fk_on"]:
            on = _simple(fluent["fk_on"])
            return on == ea["name"] if on in (ea["name"], eb["name"]) else None
        a_fk = self._convention_fk(ea, eb, a_nav, [x["name"] for x in eb["attributes"] if x["pk"]])
        b_fk = self._convention_fk(eb, ea, b_nav, [x["name"] for x in ea["attributes"] if x["pk"]])
        if bool(a_fk) != bool(b_fk):
            return bool(a_fk)
        if a_nav and not b_nav and not a_fk:
            return True
        return None

    @staticmethod
    def _fk_annotation(navs: dict[Any, Any], key: Any, dep: dict[str, Any], nav: str | None) -> list[str]:
        """``[ForeignKey]`` sur la navigation (nomme la propriété) ou sur la propriété (nomme la navigation)."""
        if not nav or (key, nav) not in navs:
            return []
        info = navs[(key, nav)]
        fk = info["prop"]["attrs"].get("ForeignKey")
        if fk and fk[0]:
            return [x.strip() for m in _members_of(fk[0][0]) for x in m.split(",")]
        return [p["name"] for p in info["src"]["props"]
                if (f := p["attrs"].get("ForeignKey")) and f[0] and _members_of(f[0][0]) == [nav]]

    def _fk_columns(self, dep: dict[str, Any], prin: dict[str, Any], nav: str | None, fks: list[str],
                    entities: dict[Any, Any]) -> tuple[list[dict[str, Any]], bool]:
        root = entities.get((prin["service"], prin["root"])) or prin
        pks = [a["name"] for a in root["attributes"] if a["pk"]]
        if not fks:
            conv = self._convention_fk(dep, prin, nav, pks)
            fks = [conv] if conv else []
        by_name = {a["name"]: a for a in dep["attributes"]}
        svc = dep["service"]
        if fks:
            out, optional = [], False
            for f in fks:
                a = by_name.get(f)
                out.append({"name": a["column"] if a else self._physical(f, svc), "attribute": a["name"] if a else None,
                            "qualification": a["qualification"] if a else "INFERRED"})
                optional = optional or (a["nullable"] and not a["pk"] if a else True)
            return out, bool(optional)
        # Clé étrangère fantôme : EF la crée en base, elle n'existe pas dans la classe.
        return [{"name": self._physical(f"{nav or prin['name']}{pk}", svc), "attribute": None, "shadow": True,
                 "qualification": "UNKNOWN" if bool(self.dynamic) else "INFERRED"} for pk in (pks or ["Id"])], True

    # --- ModelSnapshot ---------------------------------------------------------------------------
    def _snapshot(self, node: Node, service: str, rel: str) -> None:
        holder = node
        attrs = _attributes(holder)
        ctx = None
        if "DbContext" in attrs and attrs["DbContext"][0]:
            m = re.match(r"typeof\((?:\w+\.)*(\w+)\)", _text(attrs["DbContext"][0][0]))
            ctx = m.group(1) if m else None
        types: dict[str, dict[str, Any]] = {}

        def table_for(name: str, line: int) -> dict[str, Any]:
            return types.setdefault(name, {"table": None, "schema": None, "columns": {}, "key": [], "fks": [], "base": None,
                                           "view": False, "line": line, "owner": None, "nav": None, "unique": []})

        def run(body: Node, var: str, t: dict[str, Any], t_name: str) -> None:
            for inv in _invocations(body):
                root, calls = _chain(inv)
                if _text(root) != var or not calls:
                    continue
                name, generic, pos, _n, line = calls[0]
                if name in ("Property", "PrimitiveCollection") and pos:
                    pname = _string(pos[0]) or ""
                    base = (generic or "").rstrip("?")
                    col = {"name": None, "prop": pname, "type": None, "pk": False, "unique": False, "has_default": True,
                           "nullable": (generic or "").endswith("?") or _simple(base) not in _VALUE_TYPES
                           and base not in ("",) and (base in _REF_SCALARS or base.endswith("[]")),
                           "path": rel, "line": line}
                    for c_name, _g, c_pos, _cn, _l in calls[1:]:
                        if c_name == "HasColumnName" and c_pos:
                            col["name"] = _string(c_pos[0])
                        elif c_name == "HasColumnType" and c_pos:
                            col["type"] = _string(c_pos[0])
                        elif c_name == "IsRequired":
                            col["nullable"] = _is_false(c_pos)
                    t["columns"][pname] = col
                elif name == "HasKey":
                    t["key"] = [s for p in pos if (s := _string(p))]
                elif name == "ToTable" and pos:
                    t["table"] = _string(pos[0])
                    t["schema"] = _string(pos[1]) if len(pos) > 1 else None
                    t["no_table"] = t["table"] is None
                elif name == "ToView":
                    t["view"] = True
                    t["view_name"] = _string(pos[0]) if pos else None
                elif name == "ToJson":
                    t["json"] = (_string(pos[0]) if pos else None) or t["nav"]
                elif name == "HasBaseType" and pos:
                    t["base"] = _string(pos[0])
                elif name == "HasIndex" and any(c[0] == "IsUnique" for c in calls):
                    t["unique"].append([s for p in pos if (s := _string(p))])
                elif name == "HasOne" and pos:
                    fk = next((c for c in calls if c[0] == "HasForeignKey"), None)
                    names = [s for p in (fk[2] if fk else []) if (s := _string(p))]
                    if fk and names and names[0] in types:  # HasForeignKey("Ns.Type", "Col") des 1-1
                        names = names[1:]
                    t["fks"].append({"target": _string(pos[0]), "props": names, "line": line})
                elif name in ("OwnsOne", "OwnsMany", "ComplexProperty") and pos:
                    o_name = f"{t_name}.{_string(pos[1]) if len(pos) > 1 else line}#{_string(pos[0])}"
                    lam = _lambda(pos)
                    o = table_for(o_name, line)
                    texts = [s for p in pos if (s := _string(p))]
                    # OwnsOne("Type", "Nav", …) mais ComplexProperty("Nav", "Type#Clr", …)
                    nav = (texts[0] if name == "ComplexProperty" else texts[-1]) if texts else None
                    o.update(owner=t_name, nav=nav, many=name == "OwnsMany")
                    if lam:
                        run(lam[1], lam[0], o, o_name)

        method = next((m for m in _walk_type(node, "method_declaration")
                       if _text(m.child_by_field_name("name")) == "BuildModel"), None)
        body = method.child_by_field_name("body") if method is not None else None
        if body is None:
            return
        # Premier passage pour connaître tous les types avant de lire les relations.
        entries = []
        for inv in _invocations(body):
            _root, calls = _chain(inv)
            if calls and calls[0][0] == "Entity" and calls[0][2]:
                t_name = _string(calls[0][2][0])
                lam = _lambda(calls[0][2])
                if t_name and lam:
                    table_for(t_name, calls[0][4])
                    entries.append((t_name, lam))
        for t_name, lam in entries:
            run(lam[1], lam[0], types[t_name], t_name)
        self.snapshots.append({"id": rel, "service": service, "origin": "ef_snapshot", "vendor": None, "context": ctx,
                               "scripts": [rel], "tables": self._snapshot_tables(types, rel), "limits": [],
                               "views": {t["view_name"].casefold() for t in types.values() if t.get("view_name")},
                               "partial": False})

    @staticmethod
    def _snapshot_tables(types: dict[str, dict[str, Any]], rel: str) -> dict[str, dict[str, Any]]:
        def physical(name: str) -> tuple[dict[str, Any], str | None, str | None]:
            t = types[name]
            seen = set()
            while not t["table"] and (t["base"] in types or t["owner"] in types) and id(t) not in seen:
                seen.add(id(t))
                t = types[t["base"] if t["base"] in types else t["owner"]]
            return t, t["table"], t["schema"]

        tables: dict[str, dict[str, Any]] = {}
        for name, t in types.items():
            _holder, table, schema = physical(name)
            if not table or t["view"]:
                continue
            row = tables.setdefault(table.casefold(), {
                "name": table, "schema": schema, "path": rel, "line": t["line"], "columns": {}, "primary_key": [],
                "foreign_keys": [], "indexes": [], "uncertain": False})
            owner_table = physical(t["owner"])[1] if t["owner"] in types else None
            split = t["owner"] is not None and owner_table == table
            if split and t.get("json"):
                row["columns"].setdefault(t["json"].casefold(), {
                    "name": t["json"], "type": "json", "pk": False, "unique": False, "has_default": True, "nullable": True,
                    "path": rel, "line": t["line"]})
                continue
            if split and types.get(t["owner"], {}).get("json"):
                continue  # imbriqué dans la colonne JSON du propriétaire
            names: dict[str, str] = {}
            for pname, col in t["columns"].items():
                if split and pname in t["key"]:
                    continue  # clé de l'objet embarqué : c'est la clé du propriétaire
                col = dict(col, name=col["name"] or (f"{t['nav']}_{pname}" if split else pname))
                if split or t["base"]:
                    col["nullable"] = True if t["base"] else col["nullable"]
                    col["optional_owner"] = split
                col["pk"] = pname in t["key"] and not split
                col["unique"] = [pname] in t["unique"]
                names[pname] = col["name"]
                row["columns"][col["name"].casefold()] = col
            if t["key"] and not split and not t["base"]:
                row["primary_key"] = [names.get(k, k) for k in t["key"]]
            for fk in t["fks"]:
                if fk["target"] in types:
                    row["foreign_keys"].append({"columns": [names.get(p, p) for p in fk["props"]], "line": fk["line"],
                                                "table": physical(fk["target"])[1] or "?", "target_columns": []})
        return tables


def _walk_type(node: Node, kind: str) -> list[Node]:
    out, stack = [], [node]
    while stack:
        n = stack.pop()
        if n.type == kind:
            out.append(n)
        stack.extend(reversed(n.children))
    return out
