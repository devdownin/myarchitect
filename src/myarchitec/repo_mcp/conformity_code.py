"""Preuves de conformité lues dans le code Java, C# et Python : injection, erreurs, API, schéma, domaine, tests."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
import re

from tree_sitter import Node, Parser

from .code_tables import created_tables
from .ast_analyzer import _GENERATED_RE, CSHARP_LANGUAGE, JAVA_LANGUAGE, _node_text, _walk
from . import conformity_dotnet as dotnet, conformity_python as python
from .conformity_repo import Check, Repo, SourceFile, Step, listed

_TYPES = ("class_declaration", "record_declaration", "interface_declaration", "enum_declaration")


@dataclass(frozen=True)
class JavaType:
    file: SourceFile
    raw: bytes
    node: Node
    name: str
    marks: str  # modificateurs et annotations

    def has(self, *annotations: str) -> bool:
        return any(re.search(rf"@(?:[\w.]+\.)?{a}\b", self.marks) for a in annotations)

    def text(self, node: Node | None) -> str:
        return _node_text(node, self.raw) if node is not None else ""

    def members(self, kind: str) -> Iterator[Node]:
        body = self.node.child_by_field_name("body")
        return (c for c in (body.children if body else []) if c.type == kind)

    def fields(self) -> list[tuple[str, str]]:
        """Type et modificateurs des champs, composants d'un record compris."""
        params = self.node.child_by_field_name("parameters") if self.node.type == "record_declaration" else None
        nodes = [*self.members("field_declaration"), *(c for c in (params.children if params else []) if c.type == "formal_parameter")]
        return [(self.text(n.child_by_field_name("type")), marks(n, self.raw)) for n in nodes]

    def site(self, node: Node | None = None) -> dict:
        return self.file.at(((node or self.node.child_by_field_name("name") or self.node).start_point[0]) + 1)


def marks(node: Node, raw: bytes) -> str:
    return " ".join(_node_text(c, raw) for c in node.children if c.type == "modifiers")


def _parse(files: list[SourceFile], language: object) -> list[tuple[SourceFile, bytes, Node]]:
    parser = Parser(language)  # type: ignore[arg-type]
    out = []
    for f in files:
        raw = f.text.encode("utf-8")
        out.append((f, raw, parser.parse(raw).root_node))
    return out


class Code:
    """Arbres et types Java, C# et Python du dépôt, lus une fois pour toutes les exigences."""

    def __init__(self, repo: Repo) -> None:
        self.repo = repo
        self.java_trees = _parse(repo.of(".java"), JAVA_LANGUAGE)
        self.cs_trees = _parse([f for f in repo.of(".cs") if not _GENERATED_RE.search(f.rel)], CSHARP_LANGUAGE)
        self.types = list(self._types(self.java_trees))
        self.tests = list(self._types(_parse(repo.of(".java", tests=True), JAVA_LANGUAGE)))
        self.cs_types = dotnet.types_of(self.cs_trees)
        self.cs_tests = dotnet.types_of(_parse(repo.of(".cs", tests=True), CSHARP_LANGUAGE))
        self.py_trees, unread = python.parse(repo.of(".py")) if "Python" in repo.other_backends else ([], [])
        self.py_tests = python.parse(repo.of(".py", tests=True))[0] if self.py_trees else []
        self.broken = [f.rel for f, _, root in self.java_trees + self.cs_trees if root.has_error] + unread
        self.entities = {t.name for t in self.types if t.has("Entity", "Document", "Table", "MappedSuperclass", "Embeddable")}
        self.controllers = [t for t in self.types if t.has("RestController", "Controller")]

    @staticmethod
    def _types(trees: list[tuple[SourceFile, bytes, Node]]) -> Iterator[JavaType]:
        for f, raw, root in trees:
            for n in _walk(root):
                if n.type in _TYPES:
                    yield JavaType(f, raw, n, _node_text(n.child_by_field_name("name"), raw), marks(n, raw))

    @property
    def languages(self) -> list[str]:
        return [name for name, trees in (("Java", self.java_trees), ("C#", self.cs_trees), ("Python", self.py_trees)) if trees]

    def limits(self, *covered: str) -> str:
        """Pourquoi le code lu ne couvre pas toute l'application ; vide s'il la couvre."""
        covered = covered or ("Java", "C#", "Python")
        others = sorted({*self.repo.other_backends, *self.languages} - set(covered))
        if others:
            return f"code non couvert par cette lecture : {listed(others)}"
        if self.broken:
            return f"fichiers mal lus : {listed(self.broken)}"
        return "" if self.languages else f"aucun code {' ou '.join(covered)}"


def code_of(repo: Repo) -> Code:
    found = getattr(repo, "_code", None)
    if found is None:
        found = Code(repo)
        repo._code = found  # type: ignore[attr-defined]
    return found


def _check(text: str, sites: list[dict], bad: list[str], why: str, limits: str = "", none: str = "rien à lire") -> Check:
    gap = limits or (f"{why} : {listed(bad)}" if bad else "" if sites else none)
    return Check(text, sites, gap)


Part = tuple[list[dict], list[str]]


def _by_language(code: Code, parts: dict[str, Callable[[], list[Part]]], limits: str, *criteria: tuple[str, str, str]) -> list[Check]:
    """Un critère n'est prouvé que s'il l'est dans chaque langage présent."""
    read = {name: parts[name]() for name in code.languages if name in parts}
    out = []
    for i, (text, why, none) in enumerate(criteria):
        sites = [s for part in read.values() for s in part[i][0]]
        empty = [name for name, part in read.items() if not part[i][0] and not part[i][1]]
        out.append(_check(text, [] if empty else sites, [b for part in read.values() for b in part[i][1]], why, limits, f"{none} ({listed(empty)})" if empty else none))
    return out


# --- STD-005 : injection par constructeur, pas d'état global mutable -------------------------------------------

_INJECT_RE = re.compile(r"@(?:[\w.]+\.)?(?:Autowired|Inject|Resource|Value|EJB|PersistenceContext)\b")
_MUTABLE_VALUE_RE = re.compile(r"\{|\bnew\s+\w+\s*\[|\b(?:Lists|Maps|Sets)\.new|Collections\.synchronized")
_FROZEN = {"Object", "String", "BigDecimal", "BigInteger", "ObjectMapper", "ParameterizedTypeReference", "TypeReference", "SecureRandom", "BCryptPasswordEncoder"}


def _constant(whole: str, types: dict[str, JavaType]) -> bool:
    """Champ `static final` dont la valeur ne change pas : `new Money(0)` si `Money` n'a que des champs finaux."""
    value = whole.partition("=")[2]
    if made := re.match(r"\s*new\s+([\w.]+)", value):
        name = made[1].rsplit(".", 1)[-1]
        known = types.get(name)
        return name in _FROZEN or known is not None and (known.node.type != "class_declaration" or all("final" in m.split() for _, m in known.fields()))
    return not _MUTABLE_VALUE_RE.search(value)
_COMPONENTS = ("Service", "Component", "Repository", "RestController", "Controller", "Configuration")


def _std005(repo: Repo) -> list[Check]:
    code = code_of(repo)
    injected, by_field, state = [], [], []
    types = {t.name: t for t in code.types}
    for t in code.types:
        for f in t.members("field_declaration"):
            m, whole = marks(f, t.raw), t.text(f)
            where = f"{t.file.rel}:{f.start_point[0] + 1}"
            if _INJECT_RE.search(m):
                by_field.append(where)
            if re.search(r"\bstatic\b", m) and not (re.search(r"\bfinal\b", m) and _constant(whole, types)):
                state.append(where)
        by_field += [f"{t.file.rel}:{n.start_point[0] + 1}" for n in t.members("method_declaration") if re.search(r"@Autowired\b", marks(n, t.raw))]
        if t.has(*_COMPONENTS):
            ctor = next((c for c in t.members("constructor_declaration") if "(" in t.text(c) and t.text(c.child_by_field_name("parameters")).strip("() \n")), None)
            if ctor is not None or t.has("RequiredArgsConstructor", "AllArgsConstructor"):
                injected.append(t.site(ctor))
    for f, raw, root in code.cs_trees:
        for n in _walk(root):
            if n.type not in ("field_declaration", "property_declaration", "class_declaration"):
                continue
            words = {_node_text(c, raw) for c in n.children if c.type == "modifier"}
            where = f"{f.rel}:{n.start_point[0] + 1}"
            if n.type == "class_declaration":
                if any(c.type == "parameter_list" for c in n.children) or any(
                        c.type == "constructor_declaration" and re.search(r"\(\s*[^)\s]", _node_text(c, raw)) and "static" not in _node_text(c, raw).split("(")[0]
                        for c in (n.child_by_field_name("body").children if n.child_by_field_name("body") else [])):
                    injected.append(f.at(n.start_point[0] + 1))
                continue
            whole = _node_text(n, raw)
            if re.search(r"\[(?:Inject|FromServices)\b", whole):
                by_field.append(where)
            if "static" in words and (n.type == "property_declaration" and re.search(r"\bset\s*;", whole) or n.type == "field_declaration" and (
                    not words & {"readonly", "const"} or re.search(r"\b(?:List|Dictionary|HashSet|Queue|Concurrent\w+)<", whole))):
                state.append(where)
        if not re.search(r"(?:Program|Startup|Extensions?|Factory)\.cs$", f.rel):
            by_field += [f"{f.rel} (GetService)" for _ in [0] if re.search(r"\.Get(?:Required)?Service\s*[<(]", f.code)]
    by_field += [f"{t.file.rel} (getBean)" for t in code.types if re.search(r"\.getBean\s*\(", t.file.code)]
    limits = code.limits("Java", "C#")
    return [_check("dépendances reçues par le constructeur", injected, by_field, "injection hors constructeur", limits, "aucun composant injecté lu"),
            _check("aucun état statique modifiable", injected, state, "état statique modifiable", limits, "aucun composant lu")]


# --- STD-006 : erreurs ------------------------------------------------------------------------------------------

_LOG_CALL_RE = re.compile(r"\b(?:_?log(?:ger)?|LOG(?:GER)?)\s*\??\.\s*(?:error|warn|info|debug|trace|log|Log\w*)\s*\(|\.Log(?:Error|Warning|Critical|Information|Debug|Trace)\s*\(", re.I)
_REACTIVE_RE = re.compile(r"\.(?:onErrorReturn|onErrorResume|onErrorComplete|onErrorContinue|exceptionally)\s*\(")


def _catch_kept(body: str, name: str) -> bool:
    """L'exception part avec son contexte : relancée, ou journalisée en la nommant."""
    if re.search(r"\bthrow\s*;", body):
        return True
    used = re.compile(rf"\b{re.escape(name)}\b") if name else None
    return any((re.search(r"\bthrow\b", part) or _LOG_CALL_RE.search(part)) and used and used.search(part) for part in body.split(";"))


def _catches(trees: list[tuple[SourceFile, bytes, Node]]) -> Iterator[tuple[SourceFile, int, bool]]:
    for f, raw, root in trees:
        for n in _walk(root):
            if n.type != "catch_clause":
                continue
            block = n.child_by_field_name("body")
            head = _node_text(n, raw).split("{", 1)[0]
            name = re.search(r"(\w+)\s*\)\s*(?:when\b.*)?$", head.strip(), re.S)
            typed = re.search(r"\(\s*(?:final\s+)?[\w.|\s]+\s+\w+\s*\)", head)
            code = re.sub(r"//[^\n]*|/\*.*?\*/", "", _node_text(block, raw), flags=re.S) if block is not None else ""
            yield f, n.start_point[0] + 1, _catch_kept(code, name[1] if name and typed else "")


def _web_modules(repo: Repo, code: Code) -> dict[str, str]:
    """Modules qui exposent une API, avec un fichier pour les nommer."""
    out = {repo.module(t.file.rel): t.file.rel for t in code.controllers}
    out.update({repo.module(f.rel): f.rel for f in repo.of(".csproj") if "Microsoft.NET.Sdk.Web" in f.text})
    return out


def _handlers(code: Code) -> list[JavaType]:
    return [t for t in code.types if t.has("ControllerAdvice", "RestControllerAdvice") and ("@ExceptionHandler" in t.text(t.node) or "ResponseEntityExceptionHandler" in t.text(t.node))]


def _std006(repo: Repo) -> list[Check]:
    code = code_of(repo)
    limits = code.limits()
    web = _web_modules(repo, code)
    central = {repo.module(t.file.rel): t.site() for t in _handlers(code)}
    for f in repo.of(".cs"):
        if site := f.site(r"\bUseExceptionHandler\s*\(|:\s*IExceptionHandler\b"):
            central.setdefault(repo.module(f.rel), site)
    found = list(_catches(code.java_trees + code.cs_trees))
    lost = [f"{f.rel}:{n}" for f, n, kept in found if not kept] + [f"{f.rel} (flux réactif)" for f in repo.of(".java") if _REACTIVE_RE.search(f.code)]
    kept = [f.at(n) for f, n, ok in found if ok]
    (py_central, py_without), (py_kept, py_lost) = python.errors(code.py_trees)
    kept += py_kept
    lost += py_lost
    return [_check("gestionnaire d'erreurs central dans chaque API", [central[m] for m in web if m in central] + py_central, [r for m, r in web.items() if m not in central] + py_without,
                   "API sans gestionnaire lu", limits, "aucune API lue"),
            _check("chaque exception capturée est journalisée ou relancée avec sa cause" if kept else "aucune exception capturée puis perdue",
                   kept or list(central.values()), lost, "exception ni journalisée ni relancée avec sa cause", limits)]


# --- STD-008 : validation et DTO --------------------------------------------------------------------------------

_MAPPING_RE = re.compile(r"@(?:Get|Post|Put|Patch|Delete|Request)Mapping\b")
_CONSTRAINT_RE = re.compile(r"@(?:[\w.]+\.)?(?:NotNull|NotBlank|NotEmpty|Size|Min|Max|Pattern|Email|Positive\w*|Negative\w*|Past\w*|Future\w*|Digits|Decimal\w+|Valid|Length|Range|UUID)\b")
_WRAPPERS = {"ResponseEntity", "List", "Set", "Collection", "Iterable", "Page", "Slice", "Optional", "Mono", "Flux", "PagedModel", "EntityModel", "CollectionModel", "HttpEntity"}
_VALUES = {"void", "Void", "String", "int", "long", "double", "float", "boolean", "short", "byte", "Integer", "Long", "Double", "Float", "Boolean", "Short", "Byte",
           "BigDecimal", "BigInteger", "UUID", "LocalDate", "LocalDateTime", "LocalTime", "Instant", "OffsetDateTime", "ZonedDateTime", "Date", "Duration", "URI",
           "ProblemDetail", "Resource", "StreamingResponseBody"}
_NUMBERS = {"int", "long", "double", "float", "short", "byte", "Integer", "Long", "Double", "Float", "Short", "Byte", "BigDecimal", "BigInteger"}
_PLUMBING = {"Pageable", "Principal", "Authentication", "Locale", "UriComponentsBuilder", "BindingResult", "Errors", "HttpServletResponse", "Jwt"}
_OTHER_API_RE = re.compile(r"@(?:QueryMapping|MutationMapping|SchemaMapping|DgsComponent|RepositoryRestResource|RepositoryRestController|GrpcService|Path)\b|\bRouterFunction\s*<")


def _leaves(type_text: str) -> set[str]:
    return {n.rsplit(".", 1)[-1] for n in re.findall(r"[\w.]+|\?", re.sub(r"@\w+(?:\([^)]*\))?", "", type_text))} - _WRAPPERS - {"extends"}


def _dto_problem(code: Code, by_name: dict[str, list[JavaType]], name: str, seen: set[str]) -> str:
    """Raison pour laquelle ce type ne peut pas être dit distinct de la persistance ; vide sinon."""
    if name in code.entities:
        return f"entité {name}"
    if name in _VALUES or name in seen:
        return ""
    seen.add(name)
    found = by_name.get(name, [])
    if len(found) != 1:
        return f"type {name} non résolu"
    t = found[0]
    if t.node.type == "enum_declaration":
        return ""
    if t.node.type == "interface_declaration" or t.node.child_by_field_name("superclass") is not None or t.node.child_by_field_name("type_parameters") is not None:
        return f"type {name} à lire (héritage ou générique)"
    for type_text, _ in t.fields():
        for leaf in _leaves(type_text) - {"Map", "Logger"}:
            if why := _dto_problem(code, by_name, leaf, seen):
                return why
    return ""


def _std008(repo: Repo) -> list[Check]:
    code = code_of(repo)
    limits = code.limits("Java", "C#")
    cs_parts: list[Part] = []
    if not limits and code.cs_trees:
        cs_parts, limits = dotnet.exchanges(repo, code)
    parts: dict[str, Callable[[], list[Part]]] = {"C#": lambda: cs_parts or [([], []), ([], [])]}
    if code.java_trees:
        java, limits = _java_exchanges(repo, code, limits)
        parts["Java"] = lambda: java
    return _by_language(code, parts, limits, ("entrées validées sur chaque route", "entrée sans validation lue", "aucun corps de requête lu"),
                        ("types d'échange distincts des entités", "à vérifier", "aucune route lue"))


def _java_exchanges(repo: Repo, code: Code, limits: str) -> tuple[list[Part], str]:
    if not limits and (other := [f.rel for f in repo.of(".java") if _OTHER_API_RE.search(f.code)]):
        limits = f"API non lue ici : {listed(other)}"
    if not limits and any("spring-boot-starter-data-rest" in f.code for f in repo.files if f.name in ("pom.xml", "build.gradle", "build.gradle.kts")):
        limits = "Spring Data REST expose les entités sans contrôleur"
    if not limits and (views := [t.file.rel for t in code.controllers if not t.has("RestController")]):
        limits = f"contrôleurs sans `@RestController`, non couverts : {listed(views)}"
    by_name: dict[str, list[JavaType]] = {}
    for t in code.types:
        by_name.setdefault(t.name, []).append(t)
    valid, invalid, apart, mixed = [], [], [], []
    bodies = 0
    for t in code.controllers:
        for m in t.members("method_declaration"):
            m_marks, where = marks(m, t.raw), f"{t.file.rel}:{m.start_point[0] + 1}"
            if not _MAPPING_RE.search(m_marks):
                if "@Override" in m_marks:
                    invalid.append(f"{where} (contrat hérité)")
                continue
            ret = t.text(m.child_by_field_name("type"))
            why = next((w for x in sorted(_leaves(ret)) if (w := _dto_problem(code, by_name, x, set()))), "") or ("réponse sans type" if ret in ("ResponseEntity", "Object") else "")
            for p in m.child_by_field_name("parameters").children:
                if p.type != "formal_parameter":
                    continue
                p_marks, p_type = marks(p, t.raw), t.text(p.child_by_field_name("type"))
                leaves = _leaves(p_type)
                if leaves <= _PLUMBING or "@AuthenticationPrincipal" in p_marks:
                    continue
                if "@RequestBody" in p_marks:
                    bodies += 1
                    why = why or next((w for x in sorted(leaves) if (w := _dto_problem(code, by_name, x, set()))), "")
                    body = by_name.get(p_type, [])
                    ok = re.search(r"@Valid(?:ated)?\b", p_marks) and len(body) == 1 and any(_CONSTRAINT_RE.search(a) for _, a in body[0].fields())
                elif re.search(r"@(?:PathVariable|RequestParam|RequestHeader)\b", p_marks):
                    # Un nombre n'est borné par son type que s'il désigne une ressource : un montant, une taille se contrôlent.
                    number = leaves & _NUMBERS and not re.search(r"(?i)id$|^page$", t.text(p.child_by_field_name("name")))
                    typed = leaves <= _VALUES - {"String", "Resource"} and not number or all(len(by_name.get(x, [])) == 1 and by_name[x][0].node.type == "enum_declaration" for x in leaves)
                    ok = typed or _CONSTRAINT_RE.search(p_marks) and t.has("Validated")
                else:
                    ok = False
                (valid.append(t.site(p)) if ok else invalid.append(where))
            (mixed.append(f"{where} ({why})") if why else apart.append(t.site(m)))
    return [(valid if bodies else [], invalid), (apart, mixed)], limits


# --- STD-009 : format d'erreur ----------------------------------------------------------------------------------

_ERROR_BODY_RE = re.compile(r"ResponseEntity\s*\.\s*(?:badRequest|internalServerError|unprocessableEntity|status)\s*\([^;]*\)\s*\.\s*body\s*\(|new\s+ResponseEntity\s*<[^;]*HttpStatus\.(?!OK|CREATED|ACCEPTED|NO_CONTENT)")
_CS_ERROR_BODY_RE = re.compile(r"\b(?:BadRequest|NotFound|Conflict|UnprocessableEntity)(?:<[^>]*>)?\s*\(\s*[^)\s]|\bStatusCode\s*\(\s*[45]\d\d\s*,")


def _std009(repo: Repo) -> list[Check]:
    code = code_of(repo)
    limits = code.limits("Java", "C#") or ("réglages Spring servis d'ailleurs" if repo.external_settings else "")
    web = _web_modules(repo, code)
    good: dict[str, dict] = {}
    odd: list[str] = []
    for t in _handlers(code):
        handlers = [m for m in t.members("method_declaration") if "@ExceptionHandler" in marks(m, t.raw)]
        types = [t.text(m.child_by_field_name("type")) for m in handlers]
        whole = t.text(t.node)
        catch_all = re.search(r"@ExceptionHandler\s*\([^)]*\b(?:Exception|Throwable)\.class", whole)
        if "ResponseEntityExceptionHandler" in whole and catch_all and all(re.fullmatch(r"(?:ResponseEntity<)?(?:ProblemDetail|ErrorResponse)>?", x) for x in types) \
                and not re.search(r"getStackTrace|printStackTrace", whole):
            good[repo.module(t.file.rel)] = t.site()
        else:
            odd.append(t.file.rel)
    for f in repo.of(".cs"):
        if (site := f.site(r"\bAddProblemDetails\s*\(")) and any(re.search(r"\bUseExceptionHandler\s*\(", x.code) for x in repo.of(".cs") if repo.module(x.rel) == repo.module(f.rel)):
            good[repo.module(f.rel)] = site
    odd += [f.rel for f in repo.of(".java") if _ERROR_BODY_RE.search(f.code)] + [f.rel for f in repo.of(".cs") if _CS_ERROR_BODY_RE.search(f.code)]
    odd += [f"{f.rel} (trace renvoyée)" for f, v in repo.setting("server.error.include-stacktrace") if v.lower() != "never"]
    return [_check("erreurs au format RFC 9457 dans chaque API", [good[m] for m in web if m in good], [r for m, r in web.items() if m not in good],
                   "format commun non établi", limits, "aucune API lue"),
            _check("aucune erreur écrite à part", list(good.values()), odd, "erreur hors du format commun", limits, "aucun format commun lu")]


# --- STD-010 : schéma -------------------------------------------------------------------------------------------

_OTHER_ORM_RE = re.compile(r'"(?:typeorm|sequelize|@prisma/client|knex|@mikro-orm/core|drizzle-orm|mongoose)"\s*:')
_VERSIONED_SQL_RE = re.compile(r"(?:^|/)V\d[\w.]*__[^/]+\.(?:sql|java)$")


def _runs_migrations(manifests: str) -> bool:
    """Depuis Spring Boot 4, `flyway-core` ou `liquibase-core` seul ne lance plus rien : il faut le module de Spring Boot."""
    boot = re.search(r"spring-boot-(?:starter-parent|dependencies)</artifactId>\s*<version>\s*(\d+)|org\.springframework\.boot[\"')\s]+version\s*[(\"'\s]*(\d+)", manifests)
    major = int(boot[1] or boot[2]) if boot else 0
    return major < 4 or bool(re.search(r"spring-boot-(?:starter-)?(?:flyway|liquibase)", manifests))


def _std010(repo: Repo) -> list[Check]:
    code = code_of(repo)
    limits = code.limits()
    if not limits and any(f.name == "package.json" and _OTHER_ORM_RE.search(f.text) for f in repo.prod):
        limits = "un accès aux données par Node.js n'est pas lu"
    if not limits and (repo.external_settings or repo.unreadable_settings):
        limits = "réglages Spring servis d'ailleurs ou illisibles"
    owners: dict[str, str] = {}
    for f in repo.of(".java"):
        if re.search(r"@Entity\b|\bJdbcTemplate\b|\bJdbcClient\b|\bJpaRepository\b|@Table\b|\bDSLContext\b|\bSqlSession\b|\borg\.apache\.ibatis\b|\bDriverManager\b|\bPreparedStatement\b", f.code):
            owners.setdefault(repo.module(f.rel), f.rel)
    versioned: dict[str, dict] = {}
    for f in repo.prod:
        module = repo.module(f.rel)
        flyway = _VERSIONED_SQL_RE.search(f.rel) and re.search(r"flyway-|-flyway", repo.manifests(module))
        liquibase = re.search(r"changelog", f.rel, re.I) and re.search(r"changeSet|--\s*changeset", f.text) and re.search(r"liquibase-|-liquibase", repo.manifests(module))
        if (flyway or liquibase) and _runs_migrations(repo.manifests(module)):
            versioned.setdefault(module, f.at(1))
    contexts = [(f, m[1]) for f, _, _ in code.cs_trees for m in re.finditer(r"class\s+(\w+)[^{;]*:\s*(?:\w+\.)*\w*DbContext\b", f.code)]
    snapshots = {m[1]: f for f in repo.of(".cs") for m in re.finditer(r"\[DbContext\(typeof\((?:\w+\.)*(\w+)\)\)\]", f.text)}
    sites = [versioned[m] for m in owners if m in versioned] + [snapshots[c].at(1) for _, c in contexts if c in snapshots]
    missing = [r for m, r in owners.items() if m not in versioned] + [f"{f.rel} ({c})" for f, c in contexts if c not in snapshots]

    auto = [f"{f.rel} ({v})" for f, v in repo.setting("spring.jpa.hibernate.ddl-auto", "spring.jpa.properties.hibernate.hbm2ddl.auto", "hibernate.hbm2ddl.auto", "hibernate.ddl-auto")
            + repo.env_setting("SPRING_JPA_HIBERNATE_DDL_AUTO") + repo.env_setting("spring.jpa.hibernate.ddl-auto") if v.lower() not in ("none", "validate")]
    auto += [f"{f.rel} (generate-ddl)" for f, v in repo.setting("spring.jpa.generate-ddl") if v.lower() != "false"]
    auto += [f"{f.rel} (migrations coupées)" for f, v in repo.setting("spring.flyway.enabled", "spring.liquibase.enabled") if v.lower() != "true"]
    auto += [f"{f.rel} (scripts au démarrage)" for f, v in repo.setting("spring.sql.init.mode", "spring.datasource.initialization-mode") if v.lower() != "never"]
    auto += [f.rel for f in repo.of(".java") if re.search(r"hbm2ddl|setGenerateDdl\s*\(\s*true|SchemaExport|SchemaUpdate", f.code)]
    auto += [f.rel for f in repo.of(".cs") if re.search(r"\bEnsureCreated(?:Async)?\s*\(|Database\s*\.\s*Migrate(?:Async)?\s*\(|MigrateDbContext", f.code)]
    created = {f.rel: t for f in repo.of(".java", ".cs") if (t := created_tables(f.text, f.suffix))}
    auto += [f"{rel} (crée {', '.join(sorted({t['name'] for t in tables}))})" for rel, tables in created.items()]
    (py_sites, py_missing), (_, py_auto) = python.schema(repo, code.py_trees)
    sites, missing, auto = sites + py_sites, missing + py_missing, auto + py_auto
    explicit = [s for f, _ in repo.setting("spring.jpa.hibernate.ddl-auto") if (s := f.site(r"ddl-auto"))]
    text = "aucune création de schéma par l'application" + ("" if explicit or not owners else " (valeur par défaut `none` avec Flyway ou Liquibase)")
    return [_check("migrations versionnées pour chaque accès aux données", sites, missing, "migrations non lues", limits, "aucune base relationnelle lue"),
            _check(text, explicit or sites, auto, "schéma créé ou modifié hors migration", limits)]


# --- STD-003 : domaine ------------------------------------------------------------------------------------------

_NEUTRAL_IMPORT_RE = re.compile(r"^(?:java\.(?!sql\b|net\.http\b|rmi\b)|(?:javax|jakarta)\.(?:validation|annotation)\.|lombok\.|org\.slf4j\.|org\.jspecify\.|org\.jetbrains\.annotations\.|org\.apache\.commons\.lang3\.)")
_INFRA_NAME_RE = re.compile(r"\b(?:org\.springframework|(?:jakarta|javax)\.(?:persistence|servlet|ws|jms|inject|transaction)|org\.hibernate|org\.apache\.kafka|java\.sql)\b")
_BRANCHES = {"if_statement", "for_statement", "enhanced_for_statement", "while_statement", "switch_expression", "throw_statement", "ternary_expression"}


def _std003(repo: Repo) -> list[Check]:
    code = code_of(repo)
    return _by_language(code, {"Java": lambda: _java_domain(repo, code), "C#": lambda: dotnet.domain(repo, code), "Python": lambda: python.domain(code.py_trees)}, code.limits(),
                        ("domaine sans dépendance au web, à la persistance ni au broker", "dépendance à vérifier", "aucun domaine isolé lu"),
                        ("logique métier portée par le domaine", "module sans domaine isolé", "domaine sans logique lisible"))


def _java_domain(repo: Repo, code: Code) -> list[Part]:
    domain = [(f, raw, root) for f, raw, root in code.java_trees if "domain" in f.rel.split("/")[:-1]]
    modules = {repo.module(f.rel) for f, _, _ in domain}
    without = {repo.module(t.file.rel): t.file.rel for t in code.types if t.has("Service", "RestController", "Controller", "Entity") and repo.module(t.file.rel) not in modules}
    foreign, clean, logic = [], [], 0
    for f, _, root in domain:
        logic += sum(1 for n in _walk(root) if n.type in _BRANCHES)
        imports = re.findall(r"^\s*import\s+(?:static\s+)?([\w.*]+)\s*;", f.code, re.M)
        odd = [i for i in imports if not _NEUTRAL_IMPORT_RE.match(i) and "domain" not in i.split(".")]
        (foreign.append(f"{f.rel} ({odd[0] if odd else 'nom complet'})") if odd or _INFRA_NAME_RE.search(f.code) else clean.append(f.site(r"^\s*package\s") or f.at(1)))
    return [(clean, foreign), (clean if logic >= 3 else [], list(without.values()))]


# --- STD-025, STD-026, STD-027 : tests --------------------------------------------------------------------------

_TEST_MARK_RE = re.compile(r"@(?:[\w.]+\.)?(?:Test|ParameterizedTest|RepeatedTest)\b")
_ASSERT_RE = re.compile(r"\b(?:assert\w*|verify\w*|expect\w*|andExpect\w*|fail|should\w*|statusCode)\s*\(")
_OFF_RE = re.compile(r"@(?:Disabled|Ignore)\b")


def _std025(repo: Repo) -> list[Check]:
    code = code_of(repo)
    return _by_language(code, {"Java": lambda: _java_unit_tests(code), "C#": lambda: dotnet.unit_tests(repo, code), "Python": lambda: python.unit_tests(code.py_trees, code.py_tests)},
                        code.limits(), ("chaque test porte une assertion", "test sans assertion lue", "aucun test lu"),
                        ("chaque classe de service a son test unitaire", "service sans test unitaire lu", "aucune classe de service reconnue"))


def _java_unit_tests(code: Code) -> list[Part]:
    checked, silent = [], []
    exercised: set[str] = set()
    for t in code.tests:
        whole, live = t.text(t.node), False
        for m in t.members("method_declaration"):
            m_marks = marks(m, t.raw)
            if not _TEST_MARK_RE.search(m_marks):
                continue
            if _OFF_RE.search(m_marks + t.marks):
                whole = whole.replace(t.text(m), "")  # un test coupé n'essaie rien
                continue
            body = re.sub(r"//[^\n]*", "", t.text(m.child_by_field_name("body")))
            if _ASSERT_RE.search(body) or re.search(r"@Test\s*\(\s*expected\b", m_marks):
                checked.append(t.site(m.child_by_field_name("name")))
                live = True
            elif t.text(m.child_by_field_name("name")) != "contextLoads":  # essai de démarrage : l'échec est l'assertion
                silent.append(f"{t.file.rel}:{m.start_point[0] + 1}")
        if live:
            exercised |= set(re.findall(r"\bnew\s+(\w+)\s*(?:<[^>]*>)?\(", whole)) | set(re.findall(r"@InjectMocks\s+(?:private\s+)?(\w+)", whole))
    business = [t for t in code.types if t.has("Service") and t.node.type == "class_declaration"]
    untested = [t.name for t in business if t.name not in exercised]
    return [(checked, silent), ([t.site() for t in business], untested)]


_ENGINES = {
    "PostgreSQL": (r"org\.postgresql", r"PostgreSQLContainer|postgres"), "MySQL": (r"mysql-connector", r"MySQLContainer|mysql"),
    "MariaDB": (r"mariadb-java-client", r"MariaDBContainer|mariadb"), "SQL Server": (r"mssql-jdbc", r"MSSQLServerContainer|sqlserver"),
    "Oracle": (r"\bojdbc\d", r"OracleContainer|oracle"), "MongoDB": (r"data-mongodb|mongodb-driver", r"MongoDBContainer"),
    "Redis": (r"data-redis|jedis|lettuce-core", r"RedisContainer|GenericContainer[^;]*redis"), "Kafka": (r"spring-kafka|kafka-clients|stream-kafka", r"KafkaContainer"),
    "RabbitMQ": (r"starter-amqp|amqp-client|stream-rabbit", r"RabbitMQContainer")}


# Un moteur que la lecture ne sait pas relier à son conteneur d'essai : le critère « chaque moteur » reste ouvert.
_OTHER_ENGINE_RE = re.compile(r"\b(?:elastic\w*|opensearch\w*|cassandra\w*|couchbase\w*|neo4j\w*|pulsar\w*|activemq\w*|artemis\w*|cosmos\w*|dynamodb\w*|servicebus\w*|sqs\w*|pubsub\w*|kinesis\w*|clickhouse\w*|db2\w*|nats\w*)\b", re.I)


def _std026(repo: Repo) -> list[Check]:
    code = code_of(repo)
    limits = code.limits()
    declared = [m[0] for f in repo.files if f.suffix == ".csproj" or f.name in ("pom.xml", "build.gradle", "build.gradle.kts", "pyproject.toml") or re.fullmatch(r"requirements[\w.-]*\.txt", f.name)
                for line in f.lines if re.search(r"artifactId|Include=|[\"'=:]", line) and (m := _OTHER_ENGINE_RE.search(line))]
    if not limits and declared:
        limits = f"moteurs non couverts : {listed(declared)}"
    checks = _by_language(code, {"Java": lambda: _java_engines(repo, code), "C#": lambda: dotnet.real_engines(repo, code), "Python": lambda: python.real_engines(repo, code.py_trees, code.py_tests)},
                          limits, ("chaque base et broker essayé sur un moteur réel", "aucun conteneur d'essai lu pour", "aucun moteur reconnu"),
                          ("aucun substitut en mémoire", "substitut en mémoire", "aucun essai sur moteur réel lu"),
                          ("chaque accès aux données appelé par un test", "requêtes sans test lu", "aucun essai sur moteur réel lu"))
    steps = {name: _test_step(repo, code, name) for name in code.languages}
    return [*checks, _check("essais lancés par la CI à chaque demande de fusion", [s.site() for s in steps.values() if s], [name for name, s in steps.items() if not s],
                            "lancement non lu dans la CI", limits, "lancement non lu dans la CI")]


def _java_engines(repo: Repo, code: Code) -> list[Part]:
    real, missing, memory = [], [], []
    for module in {repo.module(f.rel) for f in repo.of(".java")}:
        own = "\n".join(f.code for f in repo.files if f.name in ("pom.xml", "build.gradle", "build.gradle.kts") and f.rel.rpartition("/")[0] == module)
        tests = [f for f in repo.tests if repo.module(f.rel) == module]
        for engine, (driver, container) in _ENGINES.items():
            if not re.search(driver, own):
                continue
            site = next((s for f in tests if (s := f.site(rf"\bnew\s+(?:\w+\.)*(?:{container})|jdbc:tc:(?:{container})|\bnew\s+(?:\w+\.)*GenericContainer\b[^;]*\"[^\"]*(?:{container}|{engine.lower()})"))), None)
            (real.append(site) if site else missing.append(f"{engine} ({module or 'racine'})"))
        if re.search(r"com\.h2database|org\.hsqldb|org\.apache\.derby|de\.flapdoodle", own):
            memory.append(f"{module or 'racine'} (base en mémoire déclarée)")
        memory += [f.rel for f in tests if re.search(r"jdbc:(?:h2|hsqldb)|EmbeddedKafka|EmbeddedDatabase\b(?!.*NONE)|TestChannelBinder", f.code)]
    mentioned = "\n".join(t.text(t.node) for t in code.tests)
    repositories = [t for t in code.types if t.node.type == "interface_declaration" and re.search(r"\bextends\s+[\w.]*(?:Repository|Dao)\b", t.text(t.node).split("{", 1)[0])
                    and next(t.members("method_declaration"), None) is not None]
    unseen = [t.name for t in repositories if not re.search(rf"\b{t.name}\b", mentioned)]
    return [(real, missing), (real, memory), ([t.site() for t in repositories] or real, unseen)]


def _test_step(repo: Repo, code: Code, language: str) -> Step | None:
    """Étape de CI qui lance tous les tests du langage ; avec Maven, les tests `*IT` demandent failsafe et `verify`."""
    step = repo.ci_test_step(language)
    late = language == "Java" and any(re.search(r"(?:^IT|IT$|ITCase$)", t.name) for t in code.tests)
    if step and late and any(f.name == "pom.xml" for f in repo.files) and not (
            re.search(r"\b(?:verify|install)\b", step.run) and any("maven-failsafe-plugin" in f.code for f in repo.files if f.name == "pom.xml")):
        return None
    return step


_ARCH_RE = re.compile(r"@ArchTest\b|\bNetArchTest\b|\bArchUnitNET\b|\bArchRule\b")
_ARCH_RUN_RE = re.compile(r"\blint-imports\b|\bdep(?:endency-)?cruise(?:r)?\b|\bdeptrac\b")
_GATE_RUN_RE = re.compile(r"sonar\.qualitygate\.wait=true|checkstyle:check|spotless:check|spotlessCheck|pmd:check|spotbugs:check|jacoco:check|jacocoTestCoverageVerification"
                          r"|\beslint\b|\b(?:npm|pnpm|yarn)\s+(?:run\s+)?lint\b|\bruff\s+check\b|\bgolangci-lint\b|\bdotnet\s+format\b.*--verify-no-changes")


def _std027(repo: Repo) -> list[Check]:
    in_pr = [s for s in repo.steps if "pull_request" in s.events and not s.optional]
    tests = [f for f in repo.tests if f.suffix in (".java", ".kt", ".cs") and _ARCH_RE.search(f.code) and not re.search(r"@ArchIgnore\b|@Disabled\b", f.code)]
    runners = [repo.ci_test_step(name) for name in sorted({"C#" if f.suffix == ".cs" else "Java" for f in tests})]
    rules = [f.site(_ARCH_RE) for f in tests] + [s.site() for s in runners if s] if tests and all(runners) else [s.site() for s in in_pr if _ARCH_RUN_RE.search(s.run)]
    gates = [s.site() for s in in_pr if _GATE_RUN_RE.search(s.run) or s.uses.startswith(("SonarSource/sonarqube-quality-gate-action", "sonarsource/sonarqube-quality-gate-action"))]
    return [_check("règles d'architecture vérifiées à chaque demande de fusion", [r for r in rules if r], [], "", "", "règles d'architecture non lues, ou non lancées par la CI"),
            _check("porte de qualité à chaque demande de fusion", gates, [], "", "", "porte de qualité non lue dans la CI")]


CODE_RULES: dict[str, Callable[[Repo], list[Check]]] = {
    "STD-003": _std003, "STD-005": _std005, "STD-006": _std006, "STD-008": _std008, "STD-009": _std009, "STD-010": _std010,
    "STD-025": _std025, "STD-026": _std026, "STD-027": _std027}

__all__ = ["CODE_RULES"]
