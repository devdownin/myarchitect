"""Entités JPA/Hibernate lues dans le source Java : attributs, clés, relations, héritage et valeurs embarquées.

Un nom écrit dans une annotation est ``DECLARED`` ; un nom tiré d'une convention JPA ou Spring Boot est
``INFERRED``. Ce qui ne se résout pas (constante calculée, type introuvable) est listé en limite.
"""

from __future__ import annotations

import re
from typing import Any

from tree_sitter import Language, Node, Parser
import tree_sitter_java as ts_java

_LANG = Language(ts_java.language())
RELATIONS = {"ManyToOne": "N-1", "OneToOne": "1-1", "OneToMany": "1-N", "ManyToMany": "N-N"}
_TYPE_DECLS = ("class_declaration", "record_declaration")
_PERSISTENT = ("Entity", "MappedSuperclass", "Embeddable")
_COLLECTION_RE = re.compile(r"^(?:[\w.]*\.)?(?:Collection|List|Set|SortedSet|Map|SortedMap|Iterable)\s*<")


def snake_case(name: str) -> str:
    """``CamelCaseToUnderscoresNamingStrategy``, la stratégie physique par défaut de Spring Boot."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z][a-z0-9])", "_", name.replace(".", "_")).lower()


def _text(node: Node | None) -> str:
    return node.text.decode("utf-8", errors="replace") if node is not None and node.text else ""


def _value(node: Node) -> Any:
    if node.type == "string_literal":
        return _text(node)[1:-1]
    if node.type in ("annotation", "marker_annotation"):
        return _annotation(node)
    if node.type == "element_value_array_initializer":
        return [_value(c) for c in node.named_children]
    if node.type in ("true", "false"):
        return node.type == "true"
    if node.type == "decimal_integer_literal":
        return int(_text(node).replace("_", "").rstrip("lL"))
    return {"$expr": _text(node)}


def _annotation(node: Node) -> dict[str, Any]:
    args: dict[str, Any] = {}
    lst = node.child_by_field_name("arguments")
    for child in lst.named_children if lst is not None else []:
        if child.type == "element_value_pair":
            val = child.child_by_field_name("value")
            if val is not None:
                args[_text(child.child_by_field_name("key"))] = _value(val)
        elif "comment" not in child.type:
            args["value"] = _value(child)
    return {"name": _text(node.child_by_field_name("name")).rsplit(".", 1)[-1], "args": args,
            "line": node.start_point[0] + 1}


def _modifiers(node: Node) -> tuple[dict[str, dict[str, Any]], set[str], list[dict[str, Any]]]:
    mods = next((c for c in node.children if c.type == "modifiers"), None)
    anns: list[dict[str, Any]] = []
    words: set[str] = set()
    for c in mods.children if mods is not None else []:
        if c.type in ("annotation", "marker_annotation"):
            anns.append(_annotation(c))
        else:
            words.add(c.type)
    return {a["name"]: a for a in anns}, words, anns


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [] if value is None else [value]


def _nested(value: Any) -> list[dict[str, Any]]:
    return [v for v in _as_list(value) if isinstance(v, dict) and "args" in v]


def _overrides(anns: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """``{attribut: args de @Column}`` pour ``@AttributeOverride(s)``."""
    out: dict[str, dict[str, Any]] = {}
    for a in anns:
        items = [a] if a["name"] == "AttributeOverride" else (
            _nested(a["args"].get("value")) if a["name"] == "AttributeOverrides" else [])
        for it in items:
            col = it["args"].get("column")
            if isinstance(it["args"].get("name"), str) and isinstance(col, dict) and "args" in col:
                out[it["args"]["name"]] = col["args"]
    return out


class JpaReader:
    """Deux passes : ``add`` indexe chaque fichier, ``build`` résout les types et rend les entités."""

    def __init__(self, spring_naming: dict[str, bool] | None = None, custom_naming: set[str] | None = None) -> None:
        self._parser = Parser(_LANG)
        self.classes: dict[tuple[str, str], dict[str, Any]] = {}
        self.constants: dict[str, set[tuple[str, str]]] = {}  # nom -> (expression, classe)
        self.spring_naming = spring_naming or {}
        self.custom_naming = custom_naming or set()
        self.limits: list[dict[str, Any]] = []

    # --- Passe 1 : index -------------------------------------------------------------------------
    def add(self, service: str, rel: str, raw: bytes) -> None:
        persistent = re.search(rb"@(?:[\w.]+\.)?(?:Entity|MappedSuperclass|Embeddable)\b", raw)
        if not persistent and not re.search(rb"\bString\s+[A-Z][A-Z0-9_]*\s*=", raw):
            return
        root = self._parser.parse(raw).root_node
        package, imports = "", {}
        for c in root.children:
            if c.type == "package_declaration":
                package = _text(c).removeprefix("package").strip(" ;\n\t")
            elif c.type == "import_declaration":
                target = _text(c).removeprefix("import").strip(" ;\n\t")
                imports[target.rsplit(".", 1)[-1]] = target
        self._visit(root, service, rel, package, imports, "")

    def _visit(self, node: Node, service: str, rel: str, package: str, imports: dict[str, str], outer: str) -> None:
        for c in node.children:
            if c.type not in (*_TYPE_DECLS, "interface_declaration", "enum_declaration"):
                continue
            name = _text(c.child_by_field_name("name"))
            nested = f"{outer}.{name}" if outer else name
            body = c.child_by_field_name("body")
            if body is not None:
                self._constants(body, name)
                self._visit(body, service, rel, package, imports, nested)
                for sub in body.children:
                    if sub.type == "enum_body_declarations":
                        self._constants(sub, name)
            if c.type not in _TYPE_DECLS:
                continue
            anns, words, ann_list = _modifiers(c)
            # Une classe sans annotation compte aussi : base intermédiaire, ou clé visée par @EmbeddedId.
            kind = next((k for k in _PERSISTENT if k in anns), "Plain")
            sup = c.child_by_field_name("superclass")
            sup_name = re.sub(r"<.*", "", _text(sup).removeprefix("extends").strip(), flags=re.S) if sup else None
            qname = f"{package}.{nested}" if package else nested
            self.classes[(service, qname)] = {
                "qname": qname, "name": name, "package": package, "service": service, "path": rel,
                "line": next((ch.start_point[0] + 1 for ch in c.children if ch.type in ("class", "record")),
                             c.start_point[0] + 1),
                "end_line": c.end_point[0] + 1, "kind": kind, "abstract": "abstract" in words, "anns": anns,
                "overrides": _overrides(ann_list), "super": sup_name, "imports": imports,
                "members": self._members(c, body),
            }

    def _constants(self, body: Node, owner: str) -> None:
        for c in body.children:
            if c.type not in ("field_declaration", "constant_declaration"):
                continue
            for d in c.children_by_field_name("declarator"):
                val = d.child_by_field_name("value")
                if val is not None and _text(c.child_by_field_name("type")).endswith("String"):
                    n = _text(d.child_by_field_name("name"))
                    for key in (n, f"{owner}.{n}"):
                        self.constants.setdefault(key, set()).add((_text(val), owner))

    @staticmethod
    def _members(decl: Node, body: Node | None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        params = decl.child_by_field_name("parameters") if decl.type == "record_declaration" else None
        for p in params.named_children if params is not None else []:
            if p.type == "formal_parameter":
                anns, _w, lst = _modifiers(p)
                out.append({"via": "field", "name": _text(p.child_by_field_name("name")), "anns": anns,
                            "overrides": _overrides(lst), "type": _text(p.child_by_field_name("type")),
                            "line": p.start_point[0] + 1})
        for c in body.children if body is not None else []:
            if c.type == "field_declaration":
                anns, words, lst = _modifiers(c)
                if words & {"static", "transient"} or "Transient" in anns:
                    continue
                typ = _text(c.child_by_field_name("type"))
                for d in c.children_by_field_name("declarator"):
                    out.append({"via": "field", "name": _text(d.child_by_field_name("name")), "type": typ, "anns": anns,
                                "overrides": _overrides(lst), "line": d.start_point[0] + 1})
            elif c.type == "method_declaration":
                m = re.match(r"^(?:get|is)([A-Z]\w*)$", _text(c.child_by_field_name("name")))
                ps = c.child_by_field_name("parameters")
                anns, words, lst = _modifiers(c)
                if m and ps is not None and not ps.named_children and "static" not in words and "Transient" not in anns:
                    prop = m.group(1)
                    prop = prop if prop[:2].isupper() else prop[0].lower() + prop[1:]
                    out.append({"via": "getter", "name": prop, "type": _text(c.child_by_field_name("type")),
                                "anns": anns, "overrides": _overrides(lst),
                                "line": (c.child_by_field_name("name") or c).start_point[0] + 1})
        return out

    # --- Résolution ------------------------------------------------------------------------------
    def resolve(self, name: str, ctx: dict[str, Any]) -> dict[str, Any] | None:
        """La classe persistante que ``name`` désigne depuis ``ctx`` : import, même paquet, puis nom unique."""
        name = name.strip()
        simple = name.rsplit(".", 1)[-1]
        candidates = [name, ctx["imports"].get(simple, ""), f"{ctx['package']}.{name}", f"{ctx['qname']}.{name}",
                      f"{ctx['qname'].rsplit('.', 1)[0]}.{name}"]
        for q in candidates:
            if (ctx["service"], q) in self.classes:
                return self.classes[(ctx["service"], q)]
        if simple in ctx["imports"]:
            hits = [c for (_s, q), c in self.classes.items() if q == ctx["imports"][simple]]
            return hits[0] if len(hits) == 1 else None
        hits = [c for c in self.classes.values() if c["name"] == simple and c["kind"] != "Plain"]
        return hits[0] if len(hits) == 1 else None

    def _constant(self, expr: str, owner: str, depth: int = 0) -> str | None:
        """Littéral, constante, alias de constante ou concaténation ; ``None`` si une seule partie échappe."""
        if depth > 6:
            return None
        parts = re.findall(r'"(?:[^"\\]|\\.)*"|[^+\s"]+', expr)
        out = ""
        for part in parts:
            if part.startswith('"'):
                out += part[1:-1]
                continue
            hits = (self.constants.get(f"{owner}.{part}") or self.constants.get(".".join(part.split(".")[-2:]))
                    or self.constants.get(part) or set())
            values = {self._constant(e, o, depth + 1) for e, o in hits}
            if len(values) != 1 or None in values:
                return None
            out += str(next(iter(values)))
        return out if parts else None

    def _string(self, value: Any, ctx: dict[str, Any], what: str) -> tuple[str | None, bool]:
        """``(valeur, lisible)`` ; une constante du dépôt se résout si son nom n'a qu'une valeur."""
        if value is None or value == "":
            return None, True
        if isinstance(value, str):
            return value.strip('`"'), True
        expr = value.get("$expr", "") if isinstance(value, dict) else ""
        resolved = self._constant(expr, ctx["name"])
        if resolved is not None:
            return resolved, True
        self.limits.append({"kind": "unresolved_name", "path": ctx["path"], "line": ctx["line"],
                            "detail": f"{ctx['name']} : {what} « {expr[:80]} » non résolu."})
        return None, False

    def _physical(self, name: str, service: str) -> str:
        return snake_case(name) if self.spring_naming.get(service) else name

    def _named(self, declared: str | None, readable: bool, default: str, service: str) -> tuple[str, str]:
        """``(nom physique, qualification)`` : DECLARED, INFERRED par convention, ou UNKNOWN."""
        basis = "DECLARED" if declared else "INFERRED"
        if not readable or (service in self.custom_naming):
            basis = "UNKNOWN"
        return self._physical(declared or default, service), basis

    # --- Passe 2 : construction ------------------------------------------------------------------
    def _ancestors(self, cls: dict[str, Any]) -> list[dict[str, Any]]:
        out, seen, cur = [], {cls["qname"]}, cls
        while cur["super"]:
            sup = self.resolve(cur["super"], cur)
            if sup is None or sup["qname"] in seen:
                break
            seen.add(sup["qname"])
            out.append(sup)
            cur = sup
        return out

    def _uses_getters(self, chain: list[dict[str, Any]]) -> bool:
        for c in chain:
            for m in c["members"]:
                if "Id" in m["anns"] or "EmbeddedId" in m["anns"]:
                    return m["via"] == "getter"
        return False

    def _collect(self, cls: dict[str, Any], owner: dict[str, Any], getters: bool, *, prefix: str = "",
                 overrides: dict[str, dict[str, Any]] | None = None, origin: str | None = None, pk: bool = False,
                 stack: tuple[str, ...] = ()) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        attrs: list[dict[str, Any]] = []
        rels: list[dict[str, Any]] = []
        svc = owner["service"]
        for m in cls["members"]:
            explicit_access = "Access" in m["anns"]
            if m["via"] != ("getter" if getters else "field") and not explicit_access:
                continue
            a, where = m["anns"], {"path": cls["path"], "line": m["line"]}
            rel_kind = next((k for k in RELATIONS if k in a), None)
            if rel_kind:
                rels.append(self._relation(m, rel_kind, cls, prefix, where))
                continue
            path_name = f"{prefix}{m['name']}"
            over = dict(overrides or {})
            typ = re.sub(r"\s+", " ", m["type"])
            if "ElementCollection" in a:
                ct = a.get("CollectionTable", {}).get("args", {})
                name, _ok = self._string(ct.get("name"), cls, "table de collection")
                rels.append({"kind": "ElementCollection", "field": path_name, "type": typ, "table": name, **where})
                continue
            embedded = None if _COLLECTION_RE.match(typ) else self.resolve(re.sub(r"<.*", "", typ), cls)
            if embedded is not None and "Convert" not in a and (
                embedded["kind"] == "Embeddable" or {"EmbeddedId", "Embedded"} & set(a)):
                if embedded["qname"] in stack:
                    continue
                sub_over = {**m["overrides"],
                            **{k[len(m["name"]) + 1 :]: v for k, v in over.items() if k.startswith(m["name"] + ".")}}
                sub_a, sub_r = self._collect(embedded, owner, getters and any(
                    x["via"] == "getter" and x["anns"] for x in embedded["members"]), prefix=f"{path_name}.",
                    overrides=sub_over, origin=f"embarqué de {embedded['name']}", pk=pk or "EmbeddedId" in a,
                    stack=(*stack, embedded["qname"]))
                attrs += sub_a
                rels += sub_r
                continue
            col = {**a.get("Column", {}).get("args", {}), **over.get(m["name"], {})}
            declared, ok = self._string(col.get("name"), cls, f"colonne de {m['name']}")
            column, basis = self._named(declared, ok, m["name"], svc)
            is_pk = pk or "Id" in a
            nullable: bool | None = None
            if is_pk or col.get("nullable") is False or re.match(r"^(?:int|long|short|byte|boolean|double|float|char)$", typ):
                nullable = False
            elif col.get("nullable") is True:
                nullable = True
            length = col.get("length") if isinstance(col.get("length"), int) else None
            size = a.get("Size", {}).get("args", {}).get("max")
            table2, _ok2 = self._string(col.get("table"), cls, f"table secondaire de {m['name']}")
            attrs.append({
                "name": path_name, "type": typ, "column": column, "qualification": basis, "pk": is_pk,
                "nullable": nullable, "nullable_declared": "nullable" in col, "unique": col.get("unique") is True,
                "length": length or (size if isinstance(size, int) else None),
                "version": "Version" in a, "generated": "GeneratedValue" in a, "origin": origin,
                "secondary_table": table2,
                "computed": "Formula" in a, **where,
            })
        return attrs, rels

    def _relation(self, m: dict[str, Any], kind: str, cls: dict[str, Any], prefix: str,
                  where: dict[str, Any]) -> dict[str, Any]:
        a = m["anns"]
        args = a[kind]["args"]
        target = args.get("targetEntity")
        if isinstance(target, dict) and "$expr" in target:
            t_name = target["$expr"].removesuffix(".class")
        else:
            inner = re.search(r"<(.*)>\s*$", m["type"], re.S)
            t_name = re.sub(r"@\w+(?:\([^)]*\))?\s*|<.*", "", inner.group(1).split(",")[-1] if inner else m["type"],
                            flags=re.S).strip().removeprefix("? extends ")
        joins = [a["JoinColumn"]] if "JoinColumn" in a else _nested(a.get("JoinColumns", {}).get("args", {}).get("value"))
        jt = a.get("JoinTable")
        mapped = args.get("mappedBy")
        return {
            "kind": kind, "field": f"{prefix}{m['name']}", "target_name": t_name, "target_ctx": cls,
            "mapped_by": self._string(mapped, cls, "mappedBy")[0] if mapped else None,
            "optional": args.get("optional") is not False and all(j["args"].get("nullable") is not False for j in joins)
            and "Id" not in a and "MapsId" not in a,
            "pk": "Id" in a or "MapsId" in a, "shared_pk": "MapsId" in a or "PrimaryKeyJoinColumn" in a,
            "joins": [j["args"] for j in joins],
            "join_table": jt["args"] if jt else None, "cascade": args.get("cascade") is not None, **where,
        }

    def build(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        raw: dict[tuple[str, str], tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]] = {}
        for key, cls in sorted(self.classes.items()):
            if cls["kind"] != "Entity":
                continue
            ancestors = self._ancestors(cls)
            parent = next((x for x in ancestors if x["kind"] == "Entity"), None)
            mapped = []
            for x in ancestors:
                if x["kind"] == "Entity":
                    break
                if x["kind"] == "MappedSuperclass":
                    mapped.append(x)
            if cls["super"] and not ancestors:
                self.limits.append({"kind": "unread_superclass", "path": cls["path"], "line": cls["line"],
                                    "detail": f"{cls['name']} étend {cls['super']}, hors du code lu ou sans annotation "
                                              "de persistance : ses champs hérités peuvent manquer."})
            getters = self._uses_getters([cls, *ancestors])
            attrs: list[dict[str, Any]] = []
            rels: list[dict[str, Any]] = []
            for src in [*reversed(mapped), cls]:
                origin = None if src is cls else f"hérité de {src['name']}"
                a, r = self._collect(src, cls, getters, overrides=cls["overrides"] if src is not cls else None,
                                     origin=origin)
                attrs += a
                rels += r
            strategy = None
            root = cls
            for x in [cls, *[y for y in ancestors if y["kind"] == "Entity"]]:
                root = x
                if "Inheritance" in x["anns"]:
                    v = x["anns"]["Inheritance"]["args"].get("strategy", {})
                    strategy = str(v.get("$expr", "SINGLE_TABLE") if isinstance(v, dict) else v).rsplit(".", 1)[-1]
            if parent and strategy is None:
                strategy = "SINGLE_TABLE"
            t_args = cls["anns"].get("Table", {}).get("args", {})
            declared, ok = self._string(t_args.get("name"), cls, "nom de table")
            schema, _ = self._string(t_args.get("schema"), cls, "schéma")
            e_name = self._string(cls["anns"]["Entity"]["args"].get("name"), cls, "nom d'entité")[0]
            table, basis = self._named(declared, ok, e_name or cls["name"], cls["service"])
            entity = {
                "id": cls["qname"], "name": cls["name"], "language": "java", "service": cls["service"],
                "package": cls["package"], "table": table, "schema": schema, "table_qualification": basis,
                "abstract": cls["abstract"], "extends": parent["qname"] if parent else None, "strategy": strategy,
                "root": root["qname"], "attributes": attrs, "relations": [], "path": cls["path"], "line": cls["line"],
                "end_line": cls["end_line"], "view": "Subselect" in cls["anns"], "incomplete": bool(cls["super"] and not ancestors),
                "discriminator": self._discriminator(root) if strategy else None,
            }
            raw[key] = (entity, rels, attrs)
        by_id = {(e["service"], e["id"]): e for e, _r, _a in raw.values()}
        for entity, _r, _a in raw.values():
            if entity["strategy"] == "SINGLE_TABLE" and entity["extends"]:
                root_e = by_id.get((entity["service"], entity["root"]))
                if root_e:
                    entity.update(table=root_e["table"], schema=root_e["schema"],
                                  table_qualification=root_e["table_qualification"])
        for entity, rels, _a in raw.values():
            for r in rels:
                self._finish_relation(entity, r, by_id)
        return [e for e, _r, _a in raw.values()], self.limits

    def _discriminator(self, cls: dict[str, Any]) -> str | None:
        if "DiscriminatorFormula" in cls["anns"]:
            return None
        args = cls["anns"].get("DiscriminatorColumn", {}).get("args", {})
        return self._physical(self._string(args.get("name"), cls, "discriminant")[0] or "DTYPE", cls["service"])

    def _pk_of(self, entity: dict[str, Any], by_id: dict[tuple[str, str], dict[str, Any]]) -> list[str]:
        cur: dict[str, Any] | None = entity
        while cur is not None:
            pk = [a["column"] for a in cur["attributes"] if a["pk"]]
            if pk or not cur["extends"]:
                return pk
            cur = by_id.get((cur["service"], cur["extends"]))
        return []

    def _finish_relation(self, entity: dict[str, Any], r: dict[str, Any],
                         by_id: dict[tuple[str, str], dict[str, Any]]) -> None:
        where = {"path": r["path"], "line": r["line"]}
        svc = entity["service"]
        if r["kind"] == "ElementCollection":
            entity["relations"].append({
                "field": r["field"], "target": None, "target_name": r["type"], "cardinality": "1-N", "owning": True,
                "optional": True, "columns": [], "join_table": self._physical(r["table"], svc) if r["table"] else None,
                "element_collection": True, "qualification": "DECLARED" if r["table"] else "INFERRED", **where})
            return
        cls = self.resolve(r["target_name"], r["target_ctx"])
        target = by_id.get((cls["service"], cls["qname"])) if cls else None
        if target is None:
            self.limits.append({"kind": "unresolved_target", "detail": f"{entity['name']}.{r['field']} : "
                                f"entité cible « {r['target_name']} » introuvable dans le code lu.", **where})
        ctx = r["target_ctx"]
        out: dict[str, Any] = {
            "field": r["field"], "target": target["id"] if target else None,
            "target_name": target["name"] if target else r["target_name"], "cardinality": RELATIONS[r["kind"]],
            "owning": not r["mapped_by"], "mapped_by": r["mapped_by"], "optional": r["optional"], "pk": r["pk"],
            "columns": [], "join_table": None, "qualification": "DECLARED", **where,
        }

        def names(joins: list[dict[str, Any]], default_field: str, ref: dict[str, Any] | None) -> list[dict[str, Any]]:
            cols = []
            pks = self._pk_of(ref, by_id) if ref else []
            for i in range(max(len(joins), len(pks) if not joins else 0, 1)):
                declared, ok = self._string(joins[i].get("name") if i < len(joins) else None, ctx, "colonne de jointure")
                pk = pks[i] if i < len(pks) else "id"
                name, basis = self._named(declared, ok, f"{default_field}_{pk}", svc)
                if not declared and ref is None:
                    basis = "UNKNOWN"
                cols.append({"name": name, "qualification": basis})
            return cols

        leaf = r["field"].rsplit(".", 1)[-1]
        if r["join_table"] is not None:
            jt = r["join_table"]
            name, ok = self._string(jt.get("name"), ctx, "table de jointure")
            out["join_table"] = self._physical(name, svc) if name else None
            out["join_table_columns"] = [
                *names([j["args"] for j in _nested(jt.get("joinColumns"))], entity["name"], entity),
                *names([j["args"] for j in _nested(jt.get("inverseJoinColumns"))], leaf, target)]
            out["qualification"] = "DECLARED" if name else "INFERRED"
        elif not out["owning"]:
            pass
        elif r["kind"] in ("ManyToOne", "OneToOne"):
            if not r["shared_pk"] or r["joins"]:
                out["columns"] = names(r["joins"], leaf, target)
                out["column_table"] = entity["table"]
        elif r["kind"] == "OneToMany" and r["joins"]:
            out["columns"] = names(r["joins"], leaf, entity)
            out["column_table"] = target["table"] if target else None
        else:
            out["qualification"] = "INFERRED"
            self.limits.append({"kind": "implicit_join_table", "detail": f"{entity['name']}.{r['field']} : table de "
                                "jointure implicite, nom non affirmé.", **where})
        entity["relations"].append(out)
