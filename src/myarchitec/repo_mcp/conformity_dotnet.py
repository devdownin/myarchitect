"""Preuves de conformité propres au C# : domaine, validation des API, tests. Une partie rend ses preuves et ses manques."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import re
from typing import TYPE_CHECKING

from tree_sitter import Node

from .ast_analyzer import _node_text, _walk
from .conformity_repo import Repo, SourceFile

if TYPE_CHECKING:
    from .conformity_code import Code

Part = tuple[list[dict], list[str]]
_TYPES = ("class_declaration", "record_declaration", "struct_declaration", "enum_declaration", "interface_declaration")


@dataclass(frozen=True)
class CsType:
    file: SourceFile
    raw: bytes
    node: Node
    name: str

    def text(self, node: Node | None) -> str:
        return _node_text(node, self.raw) if node is not None else ""

    def child(self, *kinds: str) -> Node | None:
        return next((c for c in self.node.children if c.type in kinds), None)

    @property
    def attributes(self) -> str:
        return attributes(self.node, self.raw)

    @property
    def bases(self) -> list[str]:
        found = self.child("base_list")
        return [self.text(c) for c in found.children if c.type not in (":", ",", "argument_list")] if found else []

    def members(self, kind: str) -> Iterator[Node]:
        body = self.node.child_by_field_name("body") or self.child("declaration_list")
        return (c for c in (body.children if body else []) if c.type == kind)

    def parameters(self) -> list[Node]:
        found = self.child("parameter_list")
        return [c for c in found.children if c.type == "parameter"] if found else []

    def fields(self) -> list[tuple[str, str]]:
        """Type et attributs des propriétés, paramètres d'un record compris."""
        nodes = [*self.members("property_declaration"), *(self.parameters() if self.node.type == "record_declaration" else [])]
        return [(self.text(n.child_by_field_name("type")), attributes(n, self.raw)) for n in nodes]

    def site(self, node: Node | None = None) -> dict:
        return self.file.at(((node or self.node.child_by_field_name("name") or self.node).start_point[0]) + 1)

    def where(self, node: Node) -> str:
        return f"{self.file.rel}:{node.start_point[0] + 1}"


def attributes(node: Node, raw: bytes) -> str:
    return " ".join(_node_text(c, raw) for c in node.children if c.type == "attribute_list")


def types_of(trees: list[tuple[SourceFile, bytes, Node]]) -> list[CsType]:
    return [CsType(f, raw, n, _node_text(n.child_by_field_name("name"), raw)) for f, raw, root in trees for n in _walk(root)
            if n.type in _TYPES and n.child_by_field_name("name") is not None]


# --- STD-003 ----------------------------------------------------------------------------------------------------

_DOMAIN_PROJECT_RE = re.compile(r"(?:^|\.)Domain\.csproj$")
_INFRA_NAME_RE = re.compile(r"\b(?:Microsoft\.(?:EntityFrameworkCore|AspNetCore|Data|Extensions)|System\.(?:Data|Net\.Http)|Npgsql|Dapper|MassTransit|Confluent)\.")
_INFRA_USING_RE = re.compile(r"^System\.(?:Data|Net|Web|ServiceModel|Messaging)\b(?!\.DataAnnotations)")
_LOGIC = {"if_statement", "throw_statement", "throw_expression", "foreach_statement", "for_statement", "while_statement", "switch_statement", "switch_expression", "conditional_expression"}


def domain(repo: Repo, code: Code) -> list[Part]:
    projects = {f.rel: f for f in repo.of(".csproj")}
    folder = {rel: f.rel.rpartition("/")[0] for rel, f in projects.items()}
    links = {rel: {str(m).replace("\\", "/").rsplit("/", 1)[-1] for m in re.findall(r"<ProjectReference\s+Include=\"([^\"]+)\"", f.code)} for rel, f in projects.items()}
    domains = [rel for rel, f in projects.items() if _DOMAIN_PROJECT_RE.search(f.name)]
    by_name = {f.name: rel for rel, f in projects.items()}
    foreign: list[str] = []
    clean: list[dict] = []
    logic = 0
    # Leurs propres espaces de noms, tels que déclarés : le reste vient d'ailleurs.
    own = {m for g, _, _ in code.cs_trees if repo.module(g.rel) in {folder[rel] for rel in domains} for m in re.findall(r"^\s*namespace\s+([\w.]+)", g.code, re.M)}
    for rel in domains:
        f = projects[rel]
        odd = [x for x in links[rel] if not _DOMAIN_PROJECT_RE.search(x)] + re.findall(r"<(?:PackageReference|FrameworkReference)\s+Include=\"([^\"]+)\"", f.code)
        if "Microsoft.NET.Sdk.Web" in f.text or odd:
            foreign.append(f"{rel} ({odd[0] if odd else 'SDK web'})")
        inside = [(g, root) for g, _, root in code.cs_trees if repo.module(g.rel) == folder[rel]]
        for g, root in inside:
            logic += sum(1 for n in _walk(root) if n.type in _LOGIC)
            used = re.findall(r"^\s*(?:global\s+)?using\s+(?:static\s+)?(?:\w+\s*=\s*)?([\w.]+)\s*;", g.code, re.M)
            bad = [u for u in used if _INFRA_USING_RE.match(u) or not u.startswith("System") and not any(u == o or u.startswith(o + ".") or o.startswith(u + ".") for o in own)]
            if not bad and (named := _INFRA_NAME_RE.search(g.code)):
                bad = [named[0].rstrip(".")]
            (foreign.append(f"{g.rel} ({bad[0]})") if bad else clean.append(g.at(1)))
    without = []
    for rel, f in projects.items():
        if "Microsoft.NET.Sdk.Web" not in f.text:
            continue
        seen, todo = set(), [rel]
        while todo:
            now = todo.pop()
            if now not in seen:
                seen.add(now)
                todo += [by_name[x] for x in links.get(now, ()) if x in by_name]
        if not seen & set(domains):
            without.append(rel)
    return [(clean, foreign), (clean if logic >= 3 else [], without)]


# --- STD-008 ----------------------------------------------------------------------------------------------------

_CONSTRAINT_RE = re.compile(r"\b(?:Required|Range|StringLength|MinLength|MaxLength|Length|RegularExpression|EmailAddress|Url|Phone|CreditCard|AllowedValues)\b")
_NUMBERS = {"int", "long", "short", "byte", "uint", "ulong", "decimal", "double", "float"}
_VALUES = _NUMBERS | {"void", "string", "bool", "char", "Guid", "DateTime", "DateTimeOffset", "DateOnly", "TimeOnly", "TimeSpan", "Uri", "ProblemDetails", "ValidationProblemDetails", "FileResult",
                      "FileContentResult", "FileStreamResult"}
_WRAPPERS = {"Task", "ValueTask", "ActionResult", "IEnumerable", "ICollection", "IReadOnlyCollection", "IReadOnlyList", "IList", "List", "IAsyncEnumerable", "Nullable"}
_OTHER_API_RE = re.compile(r"\.Map(?:Get|Post|Put|Delete|Patch|Methods|GrpcService|GraphQL|Hub)\s*(?:<[^>]*>)?\s*\(|\bAddGraphQLServer\b|:\s*(?:Endpoint|EndpointBaseAsync|CarterModule|ICarterModule)\b")
_VERB_RE = re.compile(r"\bHttp(?:Get|Post|Put|Patch|Delete)\b")
_BARE_RESULT_RE = re.compile(r"^(?:NoContent|Ok|NotFound|BadRequest|Conflict|Accepted|Unauthorized|Forbid)\s*\(\s*\)$")


def _leaves(type_text: str) -> set[str]:
    return {n.rsplit(".", 1)[-1] for n in re.findall(r"[\w.]+", type_text)} - _WRAPPERS


def entities(repo: Repo) -> set[str]:
    text = "\n".join(f.code for f in repo.of(".cs"))
    return {x.rsplit(".", 1)[-1] for x in re.findall(r"\b(?:DbSet|IEntityTypeConfiguration|IMongoCollection|\w*[mM]odelBuilder\s*\.\s*Entity)\s*<\s*([\w.]+)\s*>", text)}


def _dto_problem(by_name: dict[str, list[CsType]], stored: set[str], name: str, seen: set[str]) -> str:
    if name in stored:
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
    if t.node.type == "interface_declaration" or t.child("type_parameter_list") or any(not re.match(r"I[A-Z]", b) for b in t.bases):
        return f"type {name} à lire (héritage ou générique)"
    for type_text, _ in t.fields():
        for leaf in sorted(_leaves(type_text) - {"Dictionary", "IDictionary", "IReadOnlyDictionary"}):
            if why := _dto_problem(by_name, stored, leaf, seen):
                return why
    return ""


def _bare_results(t: CsType, method: Node) -> bool:
    """Une action sans type déclaré qui ne rend que des codes, sans corps."""
    exits = [c for n in _walk(method) if n.type in ("return_statement", "arrow_expression_clause") for c in n.children if c.is_named]
    return bool(exits) and all(_BARE_RESULT_RE.match(t.text(e)) for e in exits)


def exchanges(repo: Repo, code: Code) -> tuple[list[Part], str]:
    """Entrées et réponses des contrôleurs `[ApiController]`, qui refusent d'eux-mêmes un modèle invalide."""
    if other := [f.rel for f in repo.of(".cs") if _OTHER_API_RE.search(f.code)]:
        return [([], []), ([], [])], f"routes minimales, gRPC ou GraphQL non lues : {', '.join(other[:3])}"
    by_name: dict[str, list[CsType]] = {}
    for t in code.cs_types:
        by_name.setdefault(t.name, []).append(t)

    def api(t: CsType, seen: frozenset[str] = frozenset()) -> bool:
        """`[ApiController]` posé sur la classe ou hérité."""
        seen = seen | {t.name}
        return "ApiController" in t.attributes or any(api(p, seen) for b in t.bases if (name := b.split("<")[0]) not in seen for p in by_name.get(name, []))

    controllers = [t for t in code.cs_types if t.node.type == "class_declaration" and (t.name.endswith("Controller") or api(t) or {"Controller", "ControllerBase"} & set(t.bases))]
    if odd := [t.file.rel for t in controllers if not api(t) and next(t.members("method_declaration"), None) is not None]:
        return [([], []), ([], [])], f"contrôleurs sans `[ApiController]` : {', '.join(odd[:3])}"
    if any("SuppressModelStateInvalidFilter" in f.code for f in repo.of(".cs")):
        return [([], []), ([], [])], "contrôle automatique des modèles coupé"
    whole = "\n".join(f.code for f in repo.of(".cs"))
    # Un validateur ne compte que s'il est branché : filtre automatique, ou étape MediatR qui appelle les validateurs.
    wired = "AddFluentValidationAutoValidation" in whole or bool(
        re.search(r":\s*IPipelineBehavior<", whole) and re.search(r"IEnumerable<\s*IValidator<", whole) and re.search(r"typeof\(IPipelineBehavior<,>\)|AddOpenBehavior|AddBehavior", whole))
    validators = set(re.findall(r":\s*AbstractValidator<\s*([\w.]+)\s*>", whole)) if wired else set()
    stored = entities(repo)
    valid, invalid, apart, mixed = [], [], [], []
    bodies = 0
    for t in controllers:
        for m in t.members("method_declaration"):
            if not _VERB_RE.search(attributes(m, t.raw)):
                if "public" in {t.text(c) for c in m.children if c.type == "modifier"} and "NonAction" not in attributes(m, t.raw):
                    invalid.append(f"{t.where(m)} (verbe non déclaré)")
                continue
            ret = t.text(m.child_by_field_name("returns") or m.child_by_field_name("type"))
            why = ""
            if re.fullmatch(r"(?:(?:Value)?Task<)?I?ActionResult>?|IResult|(?:Value)?Task<IResult>", ret):
                why = "" if _bare_results(t, m) else "réponse sans type"
            else:
                why = next((w for x in sorted(_leaves(ret)) if (w := _dto_problem(by_name, stored, x, set()))), "")
            params = m.child_by_field_name("parameters")
            for p in (params.children if params else []):
                if p.type != "parameter":
                    continue
                marks, p_type = attributes(p, t.raw), t.text(p.child_by_field_name("type")).rstrip("?")
                leaves = _leaves(p_type)
                if leaves <= {"CancellationToken"} or "FromServices" in marks:
                    continue
                if leaves <= _VALUES:
                    free = "string" in leaves or leaves & _NUMBERS and not re.search(r"(?i)id$|^page(?:number|index)?$", t.text(p.child_by_field_name("name")))
                    ok = not free or _CONSTRAINT_RE.search(marks)
                else:
                    known = by_name.get(p_type, [])
                    if len(known) == 1 and known[0].node.type == "enum_declaration":
                        ok = True
                    else:
                        bodies += 1
                        why = why or next((w for x in sorted(leaves) if (w := _dto_problem(by_name, stored, x, set()))), "")
                        ok = len(known) == 1 and (p_type in validators or any(_CONSTRAINT_RE.search(a) for _, a in known[0].fields()))
                (valid.append(t.site(p)) if ok else invalid.append(t.where(p)))
            (mixed.append(f"{t.where(m)} ({why})") if why else apart.append(t.site(m)))
    return [(valid if bodies else [], invalid), (apart, mixed)], ""


# --- STD-025 et STD-026 ------------------------------------------------------------------------------------------

_TEST_RE = re.compile(r"\b(?:Fact|Theory|Test|TestCase|TestCaseSource|TestMethod|DataTestMethod)\b")
_OFF_RE = re.compile(r"\bSkip\s*=|\bIgnore\b|\bExplicit\b")
_ASSERT_RE = re.compile(r"\bAssert\s*\.|\.\s*Should\w*\s*(?:<[^>]*>)?\(|\.\s*Verify\w*\s*\(|\.\s*(?:Received|DidNotReceive)\w*\s*\(|\bExpect\s*\(|\bVerify\s*\(")
_BUSINESS_RE = re.compile(r"(?:Service|Handler|UseCase|Manager)$")


def unit_tests(repo: Repo, code: Code) -> list[Part]:
    checked, silent = [], []
    made: set[str] = set()
    for t in code.cs_tests:
        live, whole = False, t.text(t.node)
        for m in t.members("method_declaration"):
            marks = attributes(m, t.raw)
            if not _TEST_RE.search(marks):
                continue
            if _OFF_RE.search(marks + t.attributes):
                whole = whole.replace(t.text(m), "")  # un test coupé n'essaie rien
                continue
            if _ASSERT_RE.search(re.sub(r"//[^\n]*", "", t.text(m))):
                checked.append(t.site(m.child_by_field_name("name")))
                live = True
            else:
                silent.append(t.where(m))
        if live:
            made |= set(re.findall(r"\bnew\s+(?:\w+\.)*(\w+)\s*(?:<[^>]*>)?\s*\(", whole))
    whole = "\n".join(f.code for f in repo.of(".cs"))
    registered = set(re.findall(r"\.(?:Try)?Add(?:Scoped|Transient|Singleton)\s*<\s*(?:[\w.<>]+\s*,\s*)?(?:\w+\.)*(\w+)\s*>", whole))
    business = [t for t in code.cs_types if t.node.type == "class_declaration" and "abstract" not in {t.text(c) for c in t.node.children if c.type == "modifier"}
                and (_BUSINESS_RE.search(t.name) or t.name in registered)]
    return [(checked, silent), ([t.site() for t in business], [t.name for t in business if t.name not in made])]


_ENGINES = {
    "PostgreSQL": (r"Npgsql", "PostgreSql"), "SQL Server": (r"EntityFrameworkCore\.SqlServer|Microsoft\.Data\.SqlClient|System\.Data\.SqlClient", "MsSql"),
    "MySQL": (r"MySql", "MySql"), "Oracle": (r"Oracle\.(?:EntityFrameworkCore|ManagedDataAccess)", "Oracle"), "MongoDB": (r"MongoDB\.Driver", "MongoDb"),
    "Redis": (r"StackExchange\.?Redis", "Redis"), "Kafka": (r"Confluent\.Kafka|MassTransit\.Kafka", "Kafka"), "RabbitMQ": (r"RabbitMQ\.Client|MassTransit\.RabbitMQ", "RabbitMq")}


def real_engines(repo: Repo, code: Code) -> list[Part]:
    declared = "\n".join(f.code for f in repo.of(".csproj"))
    packages = "\n".join(re.findall(r"<PackageReference\s+Include=\"([^\"]+)\"", declared))
    tests = repo.of(".cs", tests=True)
    real, missing = [], []
    for engine, (package, container) in _ENGINES.items():
        if re.search(package, packages):
            site = next((s for f in tests if (s := f.site(rf"\bnew\s+(?:\w+\.)*{container}Builder\s*\("))), None)
            (real.append(site) if site else missing.append(f"{engine} (.NET)"))
    memory = [f.rel for f in tests if re.search(r"\bUseInMemoryDatabase\s*\(|\bUseSqlite\s*\(|AddMassTransitTestHarness", f.code)]
    mentioned = "\n".join(t.text(t.node) for t in code.cs_tests)
    # Qui reçoit le contexte de base écrit des requêtes.
    asking = [t for t in code.cs_types if t.node.type == "class_declaration" and not any("DbContext" in b for b in t.bases) and any(
        re.search(r"\b\w*DbContext\b|\bIDbConnection\w*\b|\bIMongo\w+", t.text(p)) for p in [t.child("parameter_list"), *(c.child_by_field_name("parameters") for c in t.members("constructor_declaration"))] if p is not None)]
    unseen = [t.name for t in asking if not re.search(rf"\b{t.name}\b", mentioned)]
    return [(real, missing), (real, memory), ([t.site() for t in asking] or real, unseen)]


__all__ = ["CsType", "domain", "entities", "exchanges", "real_engines", "types_of", "unit_tests"]
