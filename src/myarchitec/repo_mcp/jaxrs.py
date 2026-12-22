"""Points d'entrée JAX-RS (``javax.ws.rs`` et ``jakarta.ws.rs``) : Jersey, RESTEasy, Quarkus, CXF.

Trois écritures sont suivies :

- ``@Path`` sur la classe ;
- ``@Path`` sur une interface, dont la classe d'implémentation porte le traitement ;
- la sous-ressource : une méthode ``@Path`` sans verbe, qui rend l'objet traitant la suite de la route.

Une interface annotée que rien n'implémente dans le dépôt est le contrat d'un service appelé, pas une route
exposée : elle n'est pas comptée.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from pathlib import PurePosixPath
import re
from typing import Any

from tree_sitter import Language, Node, Parser
import tree_sitter_java as ts_java

from .java_constants import JavaConstants

VERBS = frozenset({"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"})
KIND = "jaxrs_http"
MAX_DEPTH = 8
_CLIENT_RE = re.compile(r"@(?:RegisterRestClient|FeignClient)\b")
_ANN_RE = re.compile(r"\b(?:javax|jakarta)\.ws\.rs\b")
_TYPES = ("class_declaration", "interface_declaration", "record_declaration")
_LANG = Language(ts_java.language())

MetaFn = Callable[[Node, bytes, str, str], dict[str, Any]]


def _text(node: Node | None) -> str:
    return node.text.decode("utf-8", errors="replace") if node is not None and node.text else ""


def _simple(name: str) -> str:
    return re.sub(r"<.*", "", name, flags=re.S).strip().rsplit(".", 1)[-1]


def clean_route(route: str) -> str:
    """``{id: [0-9]+}`` devient ``{id}``, accolades imbriquées comprises."""
    out, depth, name_done = "", 0, False
    for ch in route:
        if ch == "{":
            depth += 1
            if depth == 1:
                out, name_done = out + "{", False
            continue
        if ch == "}":
            depth -= 1
            if depth == 0:
                out = out.rstrip() + "}"
            continue
        if depth == 0:
            out += ch
        elif depth == 1 and not name_done:
            if ch == ":":
                name_done = True
            elif not ch.isspace():
                out += ch
    return re.sub(r"/{2,}", "/", "/" + out.strip("/")) if out.strip("/") else "/"


class _Annotation:
    def __init__(self, node: Node) -> None:
        self.name = _text(node.child_by_field_name("name")).rsplit(".", 1)[-1]
        args = node.child_by_field_name("arguments")
        self.expr = ""
        for c in args.named_children if args is not None else []:
            if c.type == "element_value_pair":
                if _text(c.child_by_field_name("key")) == "value":
                    self.expr = _text(c.child_by_field_name("value"))
            elif "comment" not in c.type:
                self.expr = _text(c)


def _annotations(node: Node) -> tuple[dict[str, _Annotation], str]:
    mods = next((c for c in node.children if c.type == "modifiers"), None)
    anns = [_Annotation(c) for c in (mods.children if mods is not None else [])
            if c.type in ("annotation", "marker_annotation")]
    return {a.name: a for a in anns}, _text(mods)


class _Reader:
    def __init__(self, files: Sequence[tuple[str, bytes]]) -> None:
        self.raw = dict(files)
        self.by_stem: dict[str, list[str]] = {}
        for rel in self.raw:
            self.by_stem.setdefault(PurePosixPath(rel).stem, []).append(rel)
        self.parser = Parser(_LANG)
        self.types: dict[str, list[dict[str, Any]]] = {}
        self.parsed: set[str] = set()
        self.constants = JavaConstants()

    def parse(self, rel: str) -> None:
        if rel in self.parsed:
            return
        self.parsed.add(rel)
        root = self.parser.parse(self.raw[rel]).root_node
        package, imports = "", {}
        for c in root.children:
            if c.type == "package_declaration":
                package = _text(c).removeprefix("package").strip(" ;\n\t")
            elif c.type == "import_declaration":
                target = _text(c).removeprefix("import").strip(" ;\n\t")
                imports[target.rsplit(".", 1)[-1]] = target
        self._visit(root, rel, package, imports)

    def _visit(self, node: Node, rel: str, package: str, imports: dict[str, str]) -> None:
        for c in node.children:
            if c.type not in _TYPES:
                continue
            name, body = _text(c.child_by_field_name("name")), c.child_by_field_name("body")
            anns, mods = _annotations(c)
            supers = c.child_by_field_name("superclass")
            ifaces = c.child_by_field_name("interfaces") or next((x for x in c.children if x.type == "extends_interfaces"), None)
            lst = next((x for x in ifaces.children if x.type == "type_list"), None) if ifaces is not None else None
            t: dict[str, Any] = {
                "name": name, "package": package, "imports": imports, "rel": rel, "anns": anns, "mods": mods,
                "interface": c.type == "interface_declaration", "abstract": bool(re.search(r"\babstract\b", mods)),
                "extends": _simple(_text(supers).removeprefix("extends")) if supers is not None else None,
                "implements": [_simple(_text(x)) for x in lst.named_children] if lst is not None else [], "methods": [],
            }
            self.types.setdefault(name, []).append(t)
            if body is None:
                continue
            self.constants.index(body, name)
            for m in body.children:
                if m.type == "method_declaration":
                    m_anns, m_mods = _annotations(m)
                    params = m.child_by_field_name("parameters")
                    t["methods"].append({
                        "name": _text(m.child_by_field_name("name")), "node": m, "anns": m_anns, "mods": m_mods,
                        "returns": _text(m.child_by_field_name("type")), "owner": t,
                        "signature": tuple(_simple(_text(p.child_by_field_name("type"))) for p in params.named_children
                                           if p.type == "formal_parameter") if params is not None else ()})
            self._visit(body, rel, package, imports)

    def resolve(self, name: str, ctx: dict[str, Any]) -> dict[str, Any] | None:
        """Le type que ``name`` désigne depuis ``ctx`` ; ``None`` si plusieurs conviennent également."""
        simple = _simple(name)
        for rel in self.by_stem.get(simple, []):
            self.parse(rel)
        cands = self.types.get(simple, [])
        if len(cands) <= 1:
            return cands[0] if cands else None
        target = ctx["imports"].get(simple)
        near = [c for c in cands if f"{c['package']}.{simple}" == target] or [
            c for c in cands if c["rel"] == ctx["rel"]] or [c for c in cands if c["package"] == ctx["package"]]
        return near[0] if len(near) == 1 else None

    def string(self, expr: str, ctx: dict[str, Any]) -> str | None:
        """Valeur d'un ``@Path``, en ne lisant que les fichiers des classes citées."""
        bare = re.sub(r'"[^"]*"', "", expr)
        for word in re.findall(r"(?<![\w.])[A-Za-z_]\w*(?![\w.])", bare):
            target = ctx["imports"].get(word, "")
            if target.startswith("static "):  # import static a.b.Constantes.CHEMIN
                expr = re.sub(rf"(?<![\w.]){word}(?![\w.])", ".".join(target.split(".")[-2:]), expr)
        for owner in re.findall(r"\b([A-Z]\w*)\.\w+", re.sub(r'"[^"]*"', "", expr)):
            for rel in self.by_stem.get(owner, []):
                self.parse(rel)
        return self.constants.resolve(expr, ctx["name"]) if expr else ""

    def implementers(self, iface: dict[str, Any]) -> list[dict[str, Any]]:
        found = [t for group in self.types.values() for t in group
                 if not t["interface"] and not t["abstract"] and iface["name"] in t["implements"]]
        return [t for t in found if self.resolve(iface["name"], t) is iface]

    def methods(self, t: dict[str, Any]) -> list[dict[str, Any]]:
        """Méthodes exposées : annotations de la classe, sinon de l'interface ou de la classe mère qu'elle redéfinit."""
        out: dict[tuple[str, tuple[str, ...]], dict[str, Any]] = {}
        seen: set[int] = set()

        def walk(cur: dict[str, Any], depth: int) -> None:
            if id(cur) in seen or depth > MAX_DEPTH:
                return
            seen.add(id(cur))
            for m in cur["methods"]:
                key = (m["name"], m["signature"])
                known = out.get(key)
                if known is None:
                    out[key] = {**m, "class_mods": cur["mods"]}
                elif not _exposed(known) and _exposed(m):
                    # Le corps vient de la classe, la route et les droits de l'interface.
                    out[key] = {**known, "anns": m["anns"], "mods": f"{known['mods']}\n{m['mods']}",
                                "class_mods": f"{known['class_mods']}\n{cur['mods']}", "path_ctx": cur}
            for sup in [cur["extends"], *cur["implements"]]:
                parent = self.resolve(sup, cur) if sup else None
                if parent is not None:
                    walk(parent, depth + 1)

        walk(t, 0)
        return [m for m in out.values() if _exposed(m)]


def _heirs(reader: _Reader, t: dict[str, Any]) -> list[dict[str, Any]]:
    """Classes qui étendent ``t`` : leurs routes couvrent déjà les siennes."""
    return [x for group in reader.types.values() for x in group if x["extends"] == t["name"]]


def _exposed(m: dict[str, Any]) -> bool:
    return "Path" in m["anns"] or bool(VERBS & set(m["anns"]))


def extract_jaxrs_endpoints(files: Iterable[tuple[str, bytes]], prefixes: Sequence[str], meta: MetaFn) -> list[dict[str, Any]]:
    """Routes JAX-RS des fichiers Java ``(chemin, contenu)``, au format des points d'entrée de ``spec_surfaces``."""
    java = [(rel, raw) for rel, raw in files if rel.endswith(".java")]
    annotated = [rel for rel, raw in java if _ANN_RE.search(raw.decode("utf-8", errors="replace"))]
    if not annotated:
        return []
    reader = _Reader(java)
    for rel in annotated:
        reader.parse(rel)
    contracts = {t["name"] for group in reader.types.values() for t in group if t["interface"] and (
        "Path" in t["anns"] or any(_exposed(m) for m in t["methods"]))}
    if contracts:  # une implémentation n'importe pas forcément ws.rs
        pattern = re.compile(rb"\bimplements\b[^{]*\b(?:" + b"|".join(re.escape(c.encode()) for c in sorted(contracts)) + rb")\b")
        for rel, raw in java:
            if rel not in reader.parsed and pattern.search(raw):
                reader.parse(rel)

    def service_of(rel: str) -> str:
        return max((p for p in prefixes if p and rel.startswith(p + "/")), key=len, default="")

    app_paths: dict[str, set[str | None]] = {}
    for group in list(reader.types.values()):
        for t in list(group):
            if "ApplicationPath" in t["anns"]:
                app_paths.setdefault(service_of(t["rel"]), set()).add(reader.string(t["anns"]["ApplicationPath"].expr, t))

    out: list[dict[str, Any]] = []
    mounted: set[int] = set()

    def expose(t: dict[str, Any], prefix: str, base: str, trail: tuple[int, ...], unresolved: bool) -> None:
        """``base`` est le service où la route est montée, ``trail`` évite les sous-ressources récursives."""
        mounted.add(id(t))
        for m in reader.methods(t):
            ctx = m.get("path_ctx") or m["owner"]
            sub = reader.string(m["anns"]["Path"].expr, ctx) if "Path" in m["anns"] else ""
            missing = unresolved or sub is None
            route = clean_route(f"{prefix}/{sub if sub is not None else '{?}'}")
            verbs = sorted(VERBS & set(m["anns"]))
            owner, node = m["owner"], m["node"]
            if not verbs:
                target = reader.resolve(m["returns"], owner)
                if target is None:  # « Object » ou « Response » : l'objet construit, s'il n'y en a qu'un
                    made = set(re.findall(r"\breturn\s+new\s+([A-Z]\w*)", _text(node.child_by_field_name("body"))))
                    target = reader.resolve(made.pop(), owner) if len(made) == 1 else None
                if target is not None and target["interface"]:
                    impls = reader.implementers(target)
                    target = impls[0] if len(impls) == 1 else target
                if target is not None and id(target) not in trail and len(trail) < MAX_DEPTH:
                    expose(target, route, base, (*trail, id(target)), missing)
                continue
            start, end = node.start_point[0] + 1, node.end_point[0] + 1
            params = _text(node.child_by_field_name("parameters"))
            for verb in verbs:
                details: dict[str, Any] = {
                    "method": verb, "route": route, "validated": "@Valid" in params,
                    **meta(node, reader.raw[owner["rel"]], m["mods"], m["class_mods"])}
                access = details.get("access")
                if access and access["rule"].startswith("@RolesAllowed"):
                    # @RolesAllowed({Constantes.ROLE, "admin"}) : la valeur de la constante, sinon le nom écrit.
                    items = re.findall(r'"([^"]*)"|([A-Za-z_][\w.]*)', access["rule"].partition("(")[2])
                    details["access"] = {**access, "roles": [lit or reader.string(name, ctx) or name for lit, name in items]}
                if missing:
                    details["route_unresolved"] = True
                out.append({"kind": KIND, "symbol": f"{t['name']}.{m['name']}" if owner is t else f"{owner['name']}.{m['name']}",
                            "path": owner["rel"], "start_line": start, "end_line": min(end, start + 8), "details": details})

    roots = [t for group in list(reader.types.values()) for t in list(group) if "Path" in t["anns"]]
    for t in sorted(roots, key=lambda x: (x["rel"], x["name"])):
        if _CLIENT_RE.search(t["mods"]):
            continue
        handlers = reader.implementers(t) if t["interface"] else [] if t["abstract"] else [t]
        path = reader.string(t["anns"]["Path"].expr, t)
        for h in handlers:
            if h is not t and "Path" in h["anns"]:
                continue  # la classe redéfinit sa route : elle est traitée pour elle-même
            service = service_of(h["rel"])
            declared = app_paths.get(service, set())
            app = next(iter(declared)) if len(declared) == 1 else ""
            expose(h, f"{app or ''}/{path if path is not None else '{?}'}", service, (id(h),), path is None or app is None)
    # Classes à verbes HTTP qu'aucune route lue n'atteint : montées à l'exécution (extension, fabrique, réflexion).
    # Les taire cacherait une surface exposée ; leur préfixe est marqué inconnu.
    for t in sorted((t for group in list(reader.types.values()) for t in list(group)), key=lambda x: (x["rel"], x["name"])):
        if id(t) in mounted or t["interface"] or t["abstract"] or _CLIENT_RE.search(t["mods"]):
            continue
        if any(_exposed(m) for m in t["methods"]) and not any(id(sub) in mounted for sub in _heirs(reader, t)):
            expose(t, "/{?}", service_of(t["rel"]), (id(t),), True)
    # Une même méthode peut être montée à plusieurs endroits ; un montage inconnu ne compte que faute de mieux.
    known = {(e["path"], e["start_line"], e["details"]["method"]) for e in out if "route_unresolved" not in e["details"]}
    unique: dict[tuple[Any, ...], dict[str, Any]] = {}
    for e in out:
        place = (e["path"], e["start_line"], e["details"]["method"])
        if "route_unresolved" not in e["details"]:
            unique.setdefault((*place, e["details"]["route"]), e)
        elif place not in known:
            unique.setdefault(place, e)
    return sorted(unique.values(), key=lambda e: (e["path"], e["start_line"], e["details"]["route"]))
