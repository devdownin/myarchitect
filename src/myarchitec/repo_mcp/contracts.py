"""Contrats entre composants : ce que l'un appelle ou envoie, face à ce que l'autre expose ou attend.

Un écart n'est rendu que si les deux côtés ont été lus. Une route absente, un verbe refusé, un champ attendu mais jamais
envoyé ou un type différent citent chacun leur ligne. Tout échange qui n'a pas pu être comparé est rendu avec sa raison.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from difflib import get_close_matches
from pathlib import Path
import posixpath
import re
from typing import Any

from tree_sitter import Node

from myarchitec.common.exclusions import iter_audit_files

from .application_map import INFRA_RE
from .code_types import UNKNOWN, Member, Shape, Types, fold, parse, split_generic, text_of, walk
from .db_access import is_test_path
from .http_calls import UNREAD, Call, Settings, outgoing_calls
from .kafka_topics import blank_java_comments
from .schema_files import Proto, compare_avro, compare_message, read_avro, read_proto
from .service_links import LOCAL, host_finder

_READ = (".java", ".cs", ".py", ".kt", ".proto", ".avsc", ".yml", ".yaml", ".properties", ".json", ".xml", ".gradle", ".kts", ".csproj")
_URL_RE = re.compile(r"^([a-z][a-z+]*)://([^/:?#]+)(?::(\d+))?([^?#]*)", re.I)
# Routes que le cadre ajoute sans les écrire dans le code.
_FRAMEWORK_RE = re.compile(r"^/?(?:actuator|health\w*|alive|ready|metrics|swagger|openapi|v3/api-docs|connect|oauth2?|\.well-known|realms|hubs?|graphql|error|login|logout)(?:/|$)", re.I)
# Ce qui expose des routes que la lecture ne voit pas : une route introuvable ne prouve alors rien.
_OPEN_RES = (
    (re.compile(r"\bRouterFunctions?\b|\bcoRouter\b"), "routes déclarées par fonctions (RouterFunction)"),
    (re.compile(r"@(?:Repository|BasePathAware)Rest(?:Resource|Controller)\b|spring-boot-starter-data-rest"), "routes ajoutées par Spring Data REST"),
    (re.compile(r"\.addPathPrefix\(|\bIApplicationModelConvention\b"), "préfixe de route ajouté par le code"),
    (re.compile(r"@(?:RestController|Controller)\b[^{]*\bclass\s+\w+[^{]*\bimplements\s+\w*(?:Api|Operations|Resource|Contract|Delegate)\b"), "routes portées par une interface"),
    (re.compile(r"@(?:(?:Get|Post|Put|Delete|Patch|Request)Mapping|Path)\s*\((?:\s*\{?\s*[A-Za-z_][\w.]*\s*[,)+}]|[^)]*\b(?:value|path)\s*=\s*\{?\s*[A-Za-z_]|[^)]*\"\s*\+)"), "route écrite par une constante"),
    (re.compile(r"@(?:Get|Post|Put|Delete|Patch|Request)Mapping\s*\([^)]*\{\s*\"[^\"]*\"\s*,"), "plusieurs chemins sur une même méthode"),
    (re.compile(r"\bHttp(?:Get|Post|Put|Delete|Patch)\s*\(\s*(?!Name\b|Order\b)[A-Za-z_]|\[Route\s*\(\s*[A-Za-z_]"), "route écrite par une constante"),
    (re.compile(r"\bMapMethods\(|\bMapReverseProxy\(|\bUseOcelot\(|:\s*(?:Endpoint|EndpointWithoutRequest)\b|\bMapIdentityApi\b|\bAddOData\("), "routes ajoutées par une bibliothèque"),
    (re.compile(r"\bio\.micronaut\.http\.annotation\b"), "contrôleurs Micronaut"),
    (re.compile(r"^\s*urlpatterns\s*[+=]", re.M), "routes Django"),
)
_KOTLIN_ROUTES_RE = re.compile(r"@(?:RestController|Path)\b|\brouting\s*\{")
_PREFIX_KEYS = ("server.servlet.context-path", "spring.webflux.base-path", "spring.mvc.servlet.path", "quarkus.http.root-path", "server.contextPath")
_DECODED_RE = re.compile(r"\breadValue\s*\([^;]*?,\s*(\w+)\.class|\b(?:Deserialize|DeserializeObject)\s*<\s*([\w.]+)\s*>")
_TOOL_PORTS = frozenset(("8500", "8761", "8888", "9090", "9200", "9411", "4317", "4318", "11434"))  # annuaire, configuration, supervision, recherche, LLM
KIND_NAMES = {"http": "Contrat HTTP", "kafka": "Contrat de message", "message": "Contrat de message", "grpc": "Contrat gRPC"}
RANK = {"élevée": 0, "moyenne": 1, "info": 2}


@dataclass
class _Route:
    verb: str
    segments: list[str]
    route: str
    path: str
    line: int
    kind: str
    details: Mapping[str, Any]


@dataclass
class _Part:
    name: str
    files: list[str]
    types: Types
    routes: list[_Route] = field(default_factory=list)
    unread_routes: str = ""
    away: bool = False  # réglages tenus par un serveur de configuration : un préfixe de route peut s'y trouver


def _split(route: str) -> list[str]:
    return [s for s in route.split("?")[0].strip("/").split("/") if s]


def _pattern(segment: str) -> re.Pattern[str]:
    return re.compile("".join(".*" if p.startswith("{") else ".*" if p == "*" else re.escape(p) for p in re.split(r"(\{[^{}]*\}|\*)", segment) if p), re.I)


def _same(asked: str, exposed: str) -> bool:
    """Une partie calculée peut valoir n'importe quoi : elle correspond à tout."""
    if "{" not in asked and "*" not in exposed and "{" not in exposed:
        return asked.lower() == exposed.lower()
    plain = re.sub(r"\{[^{}]*\}", "x", asked)
    return bool(_pattern(exposed).fullmatch(plain) or _pattern(asked).fullmatch(re.sub(r"\{[^{}]*\}", "x", exposed)))


def _rest(segment: str) -> bool:
    return segment == "**" or segment.startswith(("{*", "{**")) or bool(re.fullmatch(r"\{(?:everything|catch-?all|remainder|\w+:path|\w+:\.[*+])\}", segment, re.I))


def _fits(asked: list[str], exposed: list[str]) -> bool:
    for i, segment in enumerate(exposed):
        if _rest(segment):
            return True
        if i >= len(asked):
            return all(s.endswith("?}") for s in exposed[i:])
        if not _same(asked[i], segment):
            return False
    return len(asked) == len(exposed)


def _precision(route: _Route, asked: Sequence[str] = ()) -> int:
    """Parties écrites en toutes lettres ; une partie calculée par l'appelant vise d'abord un paramètre de la route."""
    literal = sum("{" not in s and "*" not in s for s in route.segments)
    return literal - 2 * sum(a.startswith("{") and "{" not in s for a, s in zip(asked, route.segments, strict=False))


class _Reader:
    """Les fichiers d'une application et le composant qui les tient."""

    def __init__(self, root: Path, parts: Sequence[Mapping[str, Any]], endpoints: Sequence[Mapping[str, Any]], linked: set[str], extra_excludes: Sequence[str]) -> None:
        self.root = root.resolve()
        self.texts: dict[str, str] = {}
        self.at = {str(p["name"]): "" if p["path"] == "." else f"{p['path']}/" for p in parts}
        self.repository = {str(p["name"]): str(p["repository"]) for p in parts}
        roots = {r: next((f"{r}/" for p in parts if p["repository"] == r and str(p["path"]).startswith(f"{r}/") or p["path"] == r), "") for r in self.repository.values()}
        mine: dict[str, list[str]] = {n: [] for n in self.at}
        shared: dict[str, list[str]] = {}
        self.owner: dict[str, str] = {}
        for f in iter_audit_files(self.root, extra_excludes=extra_excludes):
            rel = f.relative_to(self.root).as_posix()
            if f.suffix.lower() not in _READ or is_test_path(rel) or re.search(r"(?:^|/)[\w.]*Tests?/", rel):
                continue
            name = self._holder(rel)
            if name is not None:
                mine[name].append(rel)
                self.owner[rel] = name
            else:
                repo = next((r for r, at in sorted(roots.items(), key=lambda x: -len(x[1])) if rel.startswith(at)), "")
                shared.setdefault(repo, []).append(rel)
        # Un module de modèles communs, compté comme composant : personne ne l'appelle, tous s'en servent.
        serving = linked | {self.owner[ep["path"]] for ep in endpoints if ep["path"] in self.owner}
        common = [f for n, files in mine.items() if n not in serving for f in files]
        self.shared = {n: [*shared.get(self.repository[n], []), *(f for f in common if self.owner[f] != n)] for n in self.at}
        self.parts = {n: _Part(n, files, Types([*files, *self.shared[n]], self.read, lambda p, n=n: 0 if self.owner.get(p) == n else 1)) for n, files in mine.items()}
        for ep in endpoints:
            d = ep.get("details") or {}
            if (n := self.owner.get(ep["path"])) and d.get("method") not in ("gRPC", "SOAP") and str(d.get("route", "")).startswith("/"):
                self.parts[n].routes.append(_Route(str(d.get("method") or "").upper(), _split(str(d["route"])), str(d["route"]), ep["path"], int(ep["start_line"]), str(ep["kind"]), d))

    def _holder(self, rel: str) -> str | None:
        inside = [n for n, at in self.at.items() if rel.startswith(at)]
        if inside:
            return max(inside, key=lambda n: len(self.at[n]))
        # `Booking.Api` et `Booking` sous `services/booking` : le voisin le plus proche, s'il est seul.
        common = {n: next((i for i, (a, b) in enumerate(zip(rel.split("/"), at.split("/"), strict=False)) if a != b), 0) for n, at in self.at.items()}
        best = max(common.values(), default=0)
        closest = [n for n, v in common.items() if v == best]
        others = max((v for n, v in common.items() if n not in closest), default=0)
        return closest[0] if len(closest) == 1 and best > max(others, 1) else None

    def read(self, rel: str) -> str:
        if rel not in self.texts:
            try:
                self.texts[rel] = (self.root / rel).read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                self.texts[rel] = ""
        return self.texts[rel]

    def finish_routes(self, part: _Part) -> None:
        """Préfixe commun des routes, et raison de douter qu'elles aient toutes été lues."""
        settings = Settings()
        for f in sorted(part.files, key=lambda p: (len(p.rpartition("/")[2]), p)):
            settings.read(f, self.read(f))
            part.away = part.away or bool(re.search(r"spring-cloud-starter-config|spring-cloud-config-client|configserver:", self.read(f)) and f.endswith((".xml", ".gradle", ".kts", ".yml", ".yaml", ".properties")))
        # Un serveur de configuration rangé avec les dépôts tient les réglages dans `<service>.yml`.
        names = {fold(n) for n in (part.name.rpartition("/")[2], *re.findall(r"^\s*(?:spring\.application\.)?name\s*[:=]\s*([\w-]+)", "\n".join(self.read(f) for f in part.files if re.search(r"(?:application|bootstrap)\.\w+$", f)), re.M))}
        for f in (f for p in self.parts.values() for f in p.files if p is not part):
            stem, _, suffix = f.rpartition("/")[2].rpartition(".")
            if suffix in ("yml", "yaml", "properties") and fold(stem) in names:
                settings.read(f"application.{suffix}", self.read(f))
                part.away = False
        prefixes = [settings.get(k) or "" for k in _PREFIX_KEYS]
        for f in part.files:
            if f.endswith((".java", ".cs", ".py", ".xml", ".gradle")) and not part.unread_routes:
                code = blank_java_comments(self.read(f)) if f.endswith((".java", ".cs")) else self.read(f)
                part.unread_routes = next((why for rx, why in _OPEN_RES if rx.search(code)), "")
            elif f.endswith(".kt") and _KOTLIN_ROUTES_RE.search(self.read(f)):
                part.unread_routes = "routes écrites en Kotlin"
            if f.endswith(".cs"):
                prefixes += re.findall(r"\bUsePathBase\(\s*\"([^\"]+)\"", self.read(f))
        for prefix in {p for p in prefixes if _split(p)}:
            if UNREAD in prefix:
                part.unread_routes = part.unread_routes or "préfixe de route calculé"
            part.routes += [_Route(r.verb, [*_split(prefix), *r.segments], prefix.rstrip("/") + r.route, r.path, r.line, r.kind, r.details) for r in list(part.routes)]

    # --- Types d'une route -------------------------------------------------------------------------------

    def exposed(self, part: _Part, route: _Route) -> tuple[Shape, Shape]:
        """``(donnée reçue, donnée rendue)`` par la méthode qui sert la route."""
        text = self.read(route.path)
        if route.path.endswith(".py"):
            return self._python_route(part, route, text)
        suffix = route.path[route.path.rindex("."):]
        if suffix not in (".java", ".cs"):
            return UNKNOWN, UNKNOWN
        root = parse(suffix, text.encode())

        def shape(raw: str | None) -> Shape:
            return part.types.shape(raw, route.path)

        if route.kind == "aspnet_minimal_api":
            return self._minimal_route(root, route, shape)
        node = next((n for n in walk(root) if n.type == "method_declaration" and n.start_point[0] + 1 == route.line), None)
        return self._method(node, shape) if node is not None else (UNKNOWN, UNKNOWN)

    def _method(self, node: Node, shape: Callable[[str | None], Shape]) -> tuple[Shape, Shape]:
        marks = " ".join(text_of(c) for c in node.children if c.type in ("modifiers", "attribute_list"))
        got = shape(text_of(node.child_by_field_name("type") or node.child_by_field_name("returns")))
        if got.kind == "unknown" and (told := re.findall(r"ProducesResponseType(?:<([\w.<>\[\]]+)>\(\s*|\(\s*(?:Type\s*=\s*)?typeof\(([\w.<>\[\]]+)\)\s*,?\s*)(?:(?:\w+\.)*Status20\d\w*|\(int\)\s*HttpStatusCode\.(?:OK|Created|Accepted)|20\d)?\s*\)", marks)):
            got = shape(told[0][0] or told[0][1]) if len(told) == 1 else UNKNOWN
        params = [p for p in (node.child_by_field_name("parameters") or node).children if p.type in ("formal_parameter", "parameter")]
        body = next((p for p in params if re.search(r"@RequestBody\b|\[FromBody\b|@Body\b", text_of(p))), None)
        if body is None:
            bare = [p for p in params if not re.search(r"@|\[From(?:Query|Route|Header|Services|Form|Keyed)", text_of(p)) and shape(text_of(p.child_by_field_name("type"))).kind == "object"]
            body = bare[0] if len(bare) == 1 and re.search(r"\bHttp(?:Post|Put|Patch)\b|@(?:POST|PUT|PATCH)\b", marks) else None
        return shape(text_of(body.child_by_field_name("type"))) if body is not None else UNKNOWN, got

    def _minimal_route(self, root: Node, route: _Route, shape: Callable[[str | None], Shape]) -> tuple[Shape, Shape]:
        call = next((n for n in walk(root) if n.type == "invocation_expression" and n.start_point[0] + 1 <= route.line <= n.end_point[0] + 1
                     and re.search(rf"\.Map{route.verb}$", text_of(n.child_by_field_name("function")), re.I)
                     and (n.child_by_field_name("function") or n).end_point[0] + 1 == route.line), None)
        if call is None:
            return UNKNOWN, UNKNOWN
        top = call
        while top.parent is not None and top.parent.type in ("member_access_expression", "invocation_expression"):
            top = top.parent
        after = text_of(top)[len(text_of(call)):]
        told = re.findall(r"\.Produces<([\w.<>\[\]]+)>\(\s*(?:StatusCodes\.Status20\d\w*|20\d)?\s*[,)]", after)
        arguments = (call.child_by_field_name("arguments") or call).named_children
        handler = arguments[-1].named_children[-1] if arguments and arguments[-1].named_children else None
        sent = got = UNKNOWN
        if handler is not None and handler.type == "lambda_expression":
            params = [p for n in handler.children if n.type == "parameter_list" for p in n.children if p.type == "parameter"]
            data = [s for p in params if not re.search(r"\[(?:From(?!Body)|AsParameters)", text_of(p)) and (s := shape(text_of(p.child_by_field_name("type")))).kind == "object" and s.members]
            sent = data[0] if len(data) == 1 and route.verb in ("POST", "PUT", "PATCH") else UNKNOWN
        elif handler is not None and handler.type == "identifier":
            named = [n for n in walk(root) if n.type == "method_declaration" and text_of(n.child_by_field_name("name")) == text_of(handler)]
            if len(named) == 1:
                sent, got = self._method(named[0], shape)
                if sent.kind == "unknown" and route.verb in ("POST", "PUT", "PATCH"):
                    params = [p for p in (named[0].child_by_field_name("parameters") or named[0]).children if p.type == "parameter" and not re.search(r"\[(?:From(?!Body)|AsParameters)", text_of(p))]
                    data = [s for p in params if (s := shape(text_of(p.child_by_field_name("type")))).kind == "object" and s.members and not re.search(r"Services?$", s.label)]
                    sent = data[0] if len(data) == 1 else UNKNOWN
        return sent, shape(told[0]) if len(told) == 1 else got

    def _python_route(self, part: _Part, route: _Route, text: str) -> tuple[Shape, Shape]:
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            return UNKNOWN, UNKNOWN
        node = next((n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                     and min([n.lineno, *(d.lineno for d in n.decorator_list)]) <= route.line <= n.lineno), None)
        if node is None:
            return UNKNOWN, UNKNOWN
        model = next((k.value for d in node.decorator_list if isinstance(d, ast.Call) for k in d.keywords if k.arg == "response_model"), node.returns)
        data = [s for a in node.args.args if a.annotation is not None and (s := part.types.shape(ast.unparse(a.annotation), route.path)).kind == "object"]
        return data[0] if len(data) == 1 and route.verb in ("POST", "PUT", "PATCH") else UNKNOWN, part.types.shape(ast.unparse(model), route.path) if model is not None else UNKNOWN

    # --- Données -----------------------------------------------------------------------------------------

    def filled_by_hand(self, part: _Part, name: str, declared_in: str) -> bool:
        """Le lecteur renseigne lui-même ce champ ailleurs : son absence dans l'échange peut être voulue."""
        upper = re.escape(name[:1].upper() + name[1:])
        rx = {".java": rf"\.(?:set{upper}|with{upper})\s*\(", ".cs": rf"(?:\.|[{{,]\s*){upper}\s*=(?![=>])"}.get(declared_in[declared_in.rindex("."):])
        return bool(rx) and any(re.search(rx, self.read(f)) for f in (*part.files, *self.shared[part.name]) if f != declared_in and f.endswith((".java", ".cs")))


_KIND_FR = {"string": "un texte", "integer": "un entier", "number": "un nombre décimal", "boolean": "un booléen", "date": "une date", "enum": "une valeur d'énumération",
            "array": "une liste", "map": "un dictionnaire", "object": "un objet"}


class _Differences:
    """Ce que le lecteur attend et que l'émetteur n'envoie pas, ou pas sous cette forme."""

    def __init__(self, reader: _Reader, writer: _Part, into: _Part, *, request: bool = False) -> None:
        self.reader, self.writer, self.into, self.request = reader, writer, into, request
        self.found: list[dict[str, Any]] = []
        self.compared = 0
        self.seen: set[tuple[str, int, str, int]] = set()

    def add(self, code: str, name: str, severity: str, text: str, sent: str, read: str) -> None:
        self.found.append({"code": code, "field": name, "severity": severity, "text": text, "writer": sent, "reader": read})

    def compare(self, w: Shape, r: Shape, at: str = "", sent: str = "", read: str = "", depth: int = 0) -> None:
        if "unknown" in (w.kind, r.kind) or depth > 5:
            return
        self.compared += 1
        if w.kind == r.kind == "array":
            self.compare(w.item or UNKNOWN, r.item or UNKNOWN, at, sent, read, depth + 1)
        elif w.kind == r.kind == "object":
            self._objects(w, r, at, depth)
        elif w.kind == r.kind == "enum":
            if w.values and r.values and (w.path, w.line) != (r.path, r.line) and (extra := sorted(w.values - r.values)):
                self.add("enum", at, "moyenne", f"{f'`{at}`' if at else 'la valeur'} peut valoir {', '.join(f'`{v}`' for v in extra[:4])}{'…' if len(extra) > 4 else ''}, "
                         f"que `{r.label}` ne connaît pas chez {self.into.name}", f"{w.path}:{w.line}", f"{r.path}:{r.line}")
        elif severity := _clash(w.kind, r.kind):
            what = f"`{at}` est" if at else "la donnée est"
            self.add("type", at, severity, f"{what} {_KIND_FR[w.kind]} (`{w.label}`) chez {self.writer.name} et {_KIND_FR[r.kind]} (`{r.label}`) chez {self.into.name}", sent, read)

    def _objects(self, w: Shape, r: Shape, at: str, depth: int) -> None:
        if (w.path, w.line) == (r.path, r.line) and w.path or (key := (w.path, w.line, r.path, r.line)) in self.seen:
            return
        self.seen.add(key)
        sent = {k: e for e in w.members if e[0].sent for k in e[0].keys}
        read = {k for e in r.members for k in e[0].keys}
        unknown = {fold(e[0].name): e[0].name for e in w.members if e[0].sent and not e[0].keys & read}
        for entry in r.members:
            m = entry[0]
            name = f"{at}.{m.name}" if at else m.name
            given = next((sent[k] for k in sorted(m.keys) if k in sent), None)
            if given is not None:
                self.compare(self.writer.types.member(given), self.into.types.member(entry), name, f"{given[1]}:{given[0].line}" if given[1] else "", f"{entry[1]}:{m.line}", depth + 1)
                continue
            if not m.settable or not w.complete:
                continue
            close = get_close_matches(fold(m.name), list(unknown), 1, 0.6)
            if m.required:
                severity = "élevée"
            elif m.tolerated or self.request and not unknown or not self.request and self.reader.filled_by_hand(self.into, m.name, entry[1]):
                severity = "info"
            else:
                severity = "moyenne"
            hint = f" ; `{unknown[close[0]]}`, au nom proche, est envoyé sans être lu" if close else ""
            if self.request and unknown and not close:
                hint = f" ; {', '.join(f'`{n}`' for n in list(unknown.values())[:3])} {'est envoyé' if len(unknown) == 1 else 'sont envoyés'} sans être {'lu' if len(unknown) == 1 else 'lus'}"
            self.add("missing", name, severity, f"`{name}` est {'obligatoire' if m.required else 'attendu'} chez {self.into.name} et {self.writer.name} ne l'envoie pas{hint}",
                     f"{w.path}:{w.line}" if w.path else "", f"{entry[1]}:{m.line}")


def _clash(w: str, r: str) -> str:
    """Gravité d'un changement de nature ; vide quand la lecture reste possible."""
    pair = {w, r}
    if w == r or w == "integer" and r == "number" or pair <= {"object", "map"} or "enum" in pair and pair <= {"enum", "string", "integer"}:
        return ""
    if "date" in pair:
        return "" if pair & {"string", "integer", "number", "array"} else "élevée"
    return "élevée" if pair & {"object", "map", "array"} else "moyenne"


def _label(call: Call) -> str:
    m = _URL_RE.match(call.url)
    path = (m[4] if m else call.url.split("?")[0]) or "/"
    return f"{call.verb or 'appel'} {path if path.startswith(('/', '{')) else '/' + path}"


class _Comparison:
    def __init__(self, reader: _Reader) -> None:
        self.reader = reader
        self.compared: list[dict[str, Any]] = []
        self.unread: list[dict[str, Any]] = []

    def skip(self, source: str, target: str, kind: str, what: str, why: str, at: Sequence[str] = ()) -> None:
        self.unread.append({"source": source, "target": target, "kind": kind, "what": what, "why": why, "evidence": [x for x in at if x]})

    def keep(self, source: str, target: str, kind: str, what: str, differences: Sequence[Mapping[str, Any]], sends: str, receives: str, *, typed: bool = True) -> None:
        self.compared.append({"source": source, "target": target, "kind": kind, "what": what, "differences": sorted(differences, key=lambda d: (RANK[d["severity"]], d["field"])),
                              "sends": sends, "receives": receives, "typed": typed})

    # --- HTTP --------------------------------------------------------------------------------------------

    def http(self, find: Callable[[str, str], str | None], links: Sequence[Mapping[str, Any]]) -> None:
        relays: dict[str, list[tuple[str, list[str]]]] = {}
        for x in links:
            for p in x.get("relays") or []:
                relays.setdefault(x["source"], []).append((x["target"], _split(p)))
        by_file: dict[str, set[str]] = {}
        for x in links:
            if x["kind"] == "http" and not x.get("auth"):
                for ref in x["sends"]:
                    by_file.setdefault(ref.rpartition(":")[0], set()).add(x["target"])
        for name, part in self.reader.parts.items():
            seen: set[tuple[str, int, str]] = set()
            for call in outgoing_calls(part.files, self.reader.shared[name], self.reader.read):
                if (call.path, call.line, call.url) in seen:
                    continue
                seen.add((call.path, call.line, call.url))
                url = _URL_RE.match(call.url)
                host, port, path = (url[2], url[3] or "", url[4]) if url else (call.host, "", call.url)
                loose = not host or UNREAD in host
                if loose:
                    around = by_file.get(call.path, set())
                    target = next(iter(around)) if len(around) == 1 else None
                    path = path.split(UNREAD, 1)[1] if path.startswith(UNREAD) else path
                else:
                    target = find(host, port)
                    if target is None and host.lower() in LOCAL and port and port not in _TOOL_PORTS:
                        self.skip(name, "", "http", _label(call), f"aucun dépôt n'écoute sur le port {port} de `{host}`", [f"{call.path}:{call.line}"])
                if target is None or target == name or target not in self.reader.parts or INFRA_RE.search(target):
                    continue
                self._call(part, self.reader.parts[target], call, _split(path), loose, relays.get(target, []))

    def _call(self, part: _Part, target: _Part, call: Call, asked: list[str], loose: bool, relays: Sequence[tuple[str, list[str]]]) -> None:
        what, at = _label(call), f"{call.path}:{call.line}"
        if _FRAMEWORK_RE.match("/".join(asked)):
            return

        def matching(routes: Sequence[_Route], segments: list[str]) -> list[_Route]:
            hits = [r for r in routes if _fits(segments, r.segments) or loose and segments and r.segments and (
                _fits(segments[-len(r.segments):], r.segments) or _fits(segments, r.segments[-len(segments):]))]
            return sorted(hits, key=lambda r: -_precision(r, segments))

        served, hits = target, matching(target.routes, asked)
        for behind, pattern in relays if not hits else ():
            if behind not in self.reader.parts or not _fits(asked, pattern):
                continue
            fixed = next((i for i, s in enumerate(pattern) if "{" in s or "*" in s), len(pattern))
            served = self.reader.parts[behind]
            if hits := next((h for i in range(fixed + 1) if (h := matching(served.routes, asked[i:]))), []):
                break
        if not hits:
            if relays:
                why = f"{target.name} relaie les appels et peut réécrire leur chemin"
            elif not target.routes:
                why = f"aucune route lue chez {target.name}"
            else:
                why = target.unread_routes and f"{target.name} : {target.unread_routes}" or ("adresse calculée" if loose or not asked or asked[0].startswith(UNREAD) else "")
            if why:
                self.skip(part.name, target.name, "http", what, why, [at])
                return
            close = get_close_matches("/".join(asked).lower(), ["/".join(r.segments).lower() for r in target.routes], 1, 0.6)
            near = next((r for r in target.routes if close and "/".join(r.segments).lower() == close[0]), None)
            text = f"{target.name} n'expose pas ce chemin" + (f" ; le plus proche est `{near.verb} {near.route}`" if near else "")
            self.keep(part.name, target.name, "http", what, [{"code": "route", "field": "", "severity": "élevée", "text": text, "writer": at, "reader": f"{near.path}:{near.line}" if near else ""}],
                      at, f"{near.path}:{near.line}" if near else "")
            return
        allowed = [r for r in hits if not call.verb or r.verb in (call.verb, "REQUEST", "ANY", "")]
        if not allowed:
            if served is not target and served.unread_routes or loose or served.unread_routes:
                self.skip(part.name, served.name, "http", what, f"{served.name} : {served.unread_routes or 'adresse calculée'}", [at])
                return
            verbs = ", ".join(dict.fromkeys(r.verb for r in hits))
            self.keep(part.name, served.name, "http", what, [{"code": "verb", "field": "", "severity": "élevée", "text": f"{served.name} n'accepte que {verbs} sur `{hits[0].route}`",
                                                              "writer": at, "reader": f"{hits[0].path}:{hits[0].line}"}], at, f"{hits[0].path}:{hits[0].line}")
            return
        route = allowed[0]
        if len(asked) == len(route.segments) and [r for r in allowed[1:] if _precision(r, asked) == _precision(route, asked) and (r.path, r.line) != (route.path, route.line)]:
            self.keep(part.name, served.name, "http", what, [], at, f"{route.path}:{route.line}", typed=False)
            return
        takes, gives = self.reader.exposed(served, route)
        expected = part.types.shape(call.response, call.path)
        if "string" in (gives.kind, expected.kind):  # le corps est pris tel quel, sans être découpé en champs
            gives = UNKNOWN
        answer, sent = _Differences(self.reader, served, part), _Differences(self.reader, part, served, request=True)
        answer.compare(gives, expected, "", f"{route.path}:{route.line}", at)
        given = _keys(call) if call.request and call.request.startswith("json:") else part.types.shape(call.request, call.path)
        sent.compare(given, takes, "", at, f"{route.path}:{route.line}")
        found = [*({**d, "text": f"réponse : {d['text']}"} for d in answer.found), *({**d, "text": f"demande : {d['text']}"} for d in sent.found)]
        self.keep(part.name, served.name, "http", what, found, at, f"{route.path}:{route.line}", typed=bool(answer.compared or sent.compared))

    def doubt_prefixes(self) -> None:
        """Sans aucun appel abouti chez un composant réglé ailleurs, un préfixe inconnu explique mieux la route introuvable qu'un écart."""
        reached = {x["target"] for x in self.compared if not any(d["code"] == "route" for d in x["differences"])}
        kept = []
        for x in self.compared:
            if x["target"] not in reached and self.reader.parts[x["target"]].away and any(d["code"] == "route" for d in x["differences"]):
                self.skip(x["source"], x["target"], "http", x["what"], f"{x['target']} : réglages tenus par un serveur de configuration, un préfixe de route peut manquer", [x["sends"]])
            else:
                kept.append(x)
        self.compared = kept

    # --- Messages ----------------------------------------------------------------------------------------

    def messages(self, links: Sequence[Mapping[str, Any]], read: Mapping[tuple[str, str, str], Mapping[str, Any]]) -> None:
        for x in links:
            if x["kind"] not in ("kafka", "message") or x["source"] not in self.reader.parts or x["target"] not in self.reader.parts:
                continue
            a, b = self.reader.parts[x["source"]], self.reader.parts[x["target"]]
            name = x["label"].partition("`")[2].rstrip("`")
            what = f"{'topic' if x['kind'] == 'kafka' else 'message'} {name}"
            sends, receives = next(iter(x["sends"]), ""), next(iter(x["receives"]), "")
            if x["kind"] == "message":
                self._message(a, b, x["kind"], what, name, name, sends, receives)
                continue
            made, taken = read.get((a.name, name, "produces"), {}), read.get((b.name, name, "consumes"), {})
            sends, receives = sends or next(iter(made.get("sites", [])), ""), receives or next(iter(taken.get("sites", [])), "")
            written = set(made.get("types", ())) or self._sent_types(a, made.get("sites", ()))
            wanted = set(taken.get("types", ())) or self._decoded_types(taken.get("sites", ()))
            pairs = [(n, n) for n in sorted(written & wanted)] or ([(next(iter(written)), next(iter(wanted)))] if len(written) == len(wanted) == 1 else [])
            if not pairs:
                missing = [p.name for p, t in ((a, written), (b, wanted)) if not t]
                self.skip(a.name, b.name, "kafka", what, f"type du message non lu chez {' et '.join(missing)}" if missing else "plusieurs types de message sur le même topic", [sends, receives])
            for w, r in pairs:
                self._message(a, b, "kafka", what, w, r, sends, receives)

    def _message(self, a: _Part, b: _Part, kind: str, what: str, written: str, wanted: str, sends: str, receives: str) -> None:
        def at(ref: str) -> str:
            return ref.rpartition(":")[0]

        w, r = a.types.shape(written, at(sends)), b.types.shape(wanted, at(receives))
        if "unknown" in (w.kind, r.kind):
            left, right = self._schemas(a).get(written), self._schemas(b).get(wanted)
            if left and right:
                found = [{**d, "writer": left[1], "reader": right[1]} for d in compare_avro(left[0], right[0])]
                self.keep(a.name, b.name, kind, what, found, sends, receives)
                return
            absent = [f"`{n}` chez {p.name}" for p, n, s in ((a, written, w), (b, wanted, r)) if s.kind == "unknown"]
            self.skip(a.name, b.name, kind, what, f"type non lu dans les sources : {' et '.join(absent)}", [sends, receives])
            return
        found = _Differences(self.reader, a, b)
        found.compare(w, r, "", sends, receives)
        self.keep(a.name, b.name, kind, what, found.found, sends, receives)

    def _schemas(self, part: _Part) -> dict[str, tuple[Mapping[str, Any], str]]:
        out: dict[str, tuple[Mapping[str, Any], str]] = {}
        for f in part.files:
            if f.endswith(".avsc"):
                out.update({n: (fields, f"{f}:1") for n, fields in read_avro(self.reader.read(f)).items()})
        return out

    def _sent_types(self, part: _Part, sites: Sequence[str]) -> set[str]:
        """Type de la valeur envoyée quand le client est déclaré sans type utile (``KafkaTemplate<String, Object>``, texte JSON)."""
        from .http_calls import _args, _Scope

        out: set[str] = set()
        for site in sites:
            path, _, line = site.rpartition(":")
            if not path.endswith((".java", ".cs")) or not line.isdigit():
                continue
            text = self.reader.read(path)
            root = parse(path[path.rindex("."):], text.encode())
            scope = _Scope(root, text, Settings())
            for n in walk(root):
                if not n.start_point[0] + 1 <= int(line) <= n.end_point[0] + 1 or n.type not in ("method_invocation", "object_creation_expression", "invocation_expression"):
                    continue
                called = text_of(n.child_by_field_name("name") or n.child_by_field_name("type") or n.child_by_field_name("function"))
                if not re.search(r"(?:^|\.)(?:send|ProducerRecord(?:<.*>)?|Produce(?:Async)?)$", called, re.S) or len(args := _args(n)) < 2:
                    continue
                values, types = scope.local(n)
                value: Node | None = args[-1]
                if path.endswith(".cs"):
                    value = next((a.child_by_field_name("right") for a in walk(n) if a.type == "assignment_expression" and text_of(a.child_by_field_name("left")) == "Value"), None)
                if value is not None and value.type == "identifier" and types.get(text_of(value), "string") in ("String", "string"):
                    value = values.get(text_of(value), value)
                if value is not None and (m := re.match(r"(?:\w+\.)*(?:writeValueAs(?:String|Bytes)|Serialize(?:ToUtf8Bytes)?|SerializeObject)\b", text_of(value))) and m and _args(value):
                    value = _args(value)[0]
                kind = scope.type_of(value, values, types)
                if kind and part.types.shape(kind, path).kind == "object":
                    out.add(split_generic(kind)[0].rpartition(".")[2])
        return out

    def _decoded_types(self, sites: Sequence[str]) -> set[str]:
        found = {m[1] or m[2].rpartition(".")[2] for s in sites for m in _DECODED_RE.finditer(self.reader.read(s.rpartition(":")[0]))}
        return found if len(found) == 1 else set()

    # --- gRPC --------------------------------------------------------------------------------------------

    def grpc(self, links: Sequence[Mapping[str, Any]]) -> None:
        protos: dict[str, Proto] = {}

        def of(part: _Part) -> Proto:
            if part.name not in protos:
                p = protos[part.name] = Proto()
                for f in part.files:
                    if f.endswith(".proto"):
                        read_proto(p, f, self.reader.read(f))
                for f in part.files:
                    # Un projet .NET peut compiler le fichier d'un autre dépôt, sans copie.
                    for m in re.finditer(r"<Protobuf\s[^>]*Include=\"([^\"*]+\.proto)\"", self.reader.read(f)) if f.endswith(".csproj") else ():
                        linked = posixpath.normpath(posixpath.join(posixpath.dirname(f), m[1].replace("\\", "/")))
                        if linked not in part.files and not linked.startswith("..") and (text := self.reader.read(linked)):
                            read_proto(p, linked, text)
            return protos[part.name]

        for x in links:
            if x["kind"] != "grpc" or x["source"] not in self.reader.parts or x["target"] not in self.reader.parts:
                continue
            a, b = self.reader.parts[x["source"]], self.reader.parts[x["target"]]
            name = x["label"].partition("`")[2].rstrip("`")
            sends, receives = next(iter(x["sends"]), ""), next(iter(x["receives"]), "")
            client, server = of(a), of(b)
            if name not in client.services or name not in server.services or name in client.twice | server.twice:
                lost = [p.name for p, proto in ((a, client), (b, server)) if name not in proto.services]
                self.skip(a.name, b.name, "grpc", f"service {name}", f"fichier .proto non trouvé chez {' et '.join(lost)}" if lost else "service déclaré plusieurs fois", [sends, receives])
                continue
            found: list[dict[str, Any]] = []
            (mine, here), (theirs, there) = client.packages[name], server.packages[name]
            if mine != theirs:
                found.append({"code": "route", "field": "", "severity": "élevée", "text": f"le service est dans le package `{mine or 'vide'}` chez {a.name} et `{theirs or 'vide'}` chez {b.name} : l'appel n'aboutit pas",
                              "writer": here, "reader": there})
            asked: set[str] = set()
            answered: set[str] = set()
            for method, (request, response, stream, where) in client.services[name].items():
                if method not in server.services[name]:
                    found.append({"code": "route", "field": method, "severity": "élevée", "text": f"la méthode `{method}` n'existe pas chez {b.name}", "writer": where, "reader": there})
                    continue
                takes, gives, flow, line = server.services[name][method]
                if flow != stream:
                    found.append({"code": "verb", "field": method, "severity": "élevée", "text": f"la méthode `{method}` n'a pas le même mode de flux des deux côtés", "writer": where, "reader": line})
                if request == takes:
                    found += [{**d, "severity": "info" if d["code"] == "missing" else d["severity"]} for d in compare_message(request, client, server, asked)]
                if response == gives:
                    found += compare_message(response, server, client, answered)
            self.keep(a.name, b.name, "grpc", f"service {name}", found, sends, receives)


def _keys(call: Call) -> Shape:
    """Corps JSON écrit en dictionnaire Python : ses clés, sans leur type."""
    names = (call.request or "")[5:].split(",")
    return Shape("object", "dict", call.path, call.line, members=tuple((Member(n, "?", call.line), call.path, (), call.path) for n in names))


def compare_contracts(root: Path, parts: Sequence[Mapping[str, Any]], links: Sequence[Mapping[str, Any]], read: Mapping[str, Any],
                      extra_excludes: Sequence[str] = ()) -> dict[str, Any]:
    """``{"compared": [...], "unread": [...]}`` : chaque échange comparé avec ses différences, et ceux qui n'ont pas pu l'être.

    ``read`` vient d'``application_map.map_root``.
    """
    reader = _Reader(root, parts, read.get("endpoints") or [], {n for x in links for n in (x["source"], x["target"])}, extra_excludes)
    for part in reader.parts.values():
        reader.finish_routes(part)
    out = _Comparison(reader)
    out.http(host_finder(root, [dict(p) for p in parts], extra_excludes), links)
    out.doubt_prefixes()
    out.messages(links, read.get("messages") or {})
    out.grpc(links)
    return {"compared": out.compared, "unread": out.unread}


def _advice(kind: str, codes: set[str], source: str, target: str) -> str:
    if "route" in codes or "verb" in codes:
        return f"Vérifier la version déployée des deux côtés, puis corriger l'appel de {source} ou rétablir l'ancien accès chez {target}."
    if kind in ("kafka", "message"):
        return f"S'accorder sur le message, puis livrer {target} avant {source} ; un schéma commun versionné évite que l'écart revienne."
    return f"S'accorder sur le contrat entre {source} et {target}, et le vérifier à chaque livraison (schéma commun ou test de contrat)."


MAX_TOLD = 4


def contract_gaps(result: Mapping[str, Any], names: Sequence[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(mesure, écarts)`` au format de ``coherence``, pour les échanges entre ces composants.

    Une différence sans effet attendu (``info``) reste dans le détail et ne fait pas un écart.
    """
    inside = set(names)
    compared = [x for x in result["compared"] if x["source"] in inside and x["target"] in inside]
    unread = [x for x in result["unread"] if x["source"] in inside and x["target"] in {*inside, ""}]
    if not compared and not unread:
        return [], []
    gaps = []
    for x in compared:
        serious = [d for d in x["differences"] if d["severity"] != "info"]
        if not serious:
            continue
        told = [d["text"] for d in serious[:MAX_TOLD]] + ([f"et {len(serious) - MAX_TOLD} autre(s) différence(s)"] if len(serious) > MAX_TOLD else [])
        evidence = [x["sends"], x["receives"], *(ref for d in serious for ref in (d["writer"], d["reader"]))]
        gaps.append({"axis": "contracts", "subject": "contracts", "name": KIND_NAMES[x["kind"]], "parts": [x["source"], x["target"]], "expected": "le même contrat des deux côtés", "basis": "rule",
                     "observed": f"`{x['what']}` : {' ; '.join(told)}", "evidence": list(dict.fromkeys(e for e in evidence if e)), "severity": serious[0]["severity"],
                     "advice": _advice(x["kind"], {d["code"] for d in serious}, x["source"], x["target"]), "kind": x["kind"], "differences": serious})
    measure = {"axis": "contracts", "subject": "contracts", "name": "Échanges au même contrat", "compared": len(compared), "aligned": len(compared) - len(gaps), "parts": sorted(inside), "basis": "rule",
               "untyped": sum(not x["typed"] for x in compared), "unread": unread,
               "minor": [{"source": x["source"], "target": x["target"], "what": x["what"], "text": d["text"]} for x in compared for d in x["differences"] if d["severity"] == "info"]}
    return [measure], gaps


__all__ = ["compare_contracts", "contract_gaps"]
