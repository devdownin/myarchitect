"""Extraction déterministe des surfaces fonctionnelles et techniques (Java, .NET, Python, TS)."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path
import re
from typing import Any

from tree_sitter import Language, Node, Parser
import tree_sitter_c_sharp as ts_csharp
import tree_sitter_java as ts_java
import yaml

from myarchitec.common.domain_filter import is_framework_boilerplate, normalize_concept_stem
from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.models import SourceKind
from myarchitec.common.redaction import redact_text
from myarchitec.common.scan_cache import digest, remember
from myarchitec.common.workspace import IsolatedWorkspace, resolve_source

from .kafka_polyglot import (
    extract_csharp_kafka,
    extract_csharp_options_bindings,
    extract_python_kafka,
    extract_typescript_kafka,
    resolve_csharp_options,
)
from .kafka_topics import (
    blank_java_comments,
    extract_config_class_topic_defaults,
    extract_function_beans,
    extract_function_definitions,
    extract_java_consumer_groups,
    extract_legacy_bindings,
    extract_java_consumer_topics,
    extract_java_producer_topics,
    extract_properties_groups,
    extract_properties_topics,
    extract_yaml_groups,
    extract_yaml_topics,
    listener_message_type,
    is_application_config,
    resolve_code_topics,
)
from .call_graph import CONSTRUCTOR, build_call_graph, innermost_spans
from .csharp_events import CONSUMER_KIND, extract_csharp_events
from .csharp_routes import conventional_route, extract_minimal_api, is_action, resolve_mounts
from .db_access import is_test_path
from .jaxrs import extract_jaxrs_endpoints
from .kafka_config import (
    default_destinations,
    drop_other_binders,
    extract_binders,
    extract_config_values,
    link_config_values,
    prefer_base_profile,
    resolve_bridges,
    resolve_channels,
)
from .kafka_frameworks import (
    annotation_body,
    extract_class_listeners,
    extract_dotnet_kafka_buses,
    extract_micronaut_kafka,
    extract_reactive_channels,
    extract_stream_bridge,
    listener_details,
)
from .python_routes import PythonRoutes
from .topology import discover_project_topology

JAVA_LANGUAGE = Language(ts_java.language())
CSHARP_LANGUAGE = Language(ts_csharp.language())

SPRING_MAPPING_RE = re.compile(
    r"@(Request|Get|Post|Put|Delete|Patch)Mapping(?:\s*\(([^)]*)\))?"
)
# Un texte peut contenir une parenthèse, et l'annotation en imbrique une autre (`@McpAnnotations(…)`).
_JAVA_ARGS = r'(?:"""(?:.*?)"""|"(?:[^"\\\n]|\\.)*"|[^()"]|\((?:"(?:[^"\\\n]|\\.)*"|[^()"])*+\))*+'
MCP_TOOL_RE = re.compile(rf"@McpTool\s*\(({_JAVA_ARGS})\)", re.DOTALL)
CONFIG_PROPS_RE = re.compile(r'@ConfigurationProperties\s*\(\s*(?:prefix\s*=\s*)?"([^"]+)"')
VALUE_PROP_RE = re.compile(r'@Value\s*\(\s*"\$\{([^}:]+)')

CS_DBCONTEXT_BASE_RE = re.compile(r"[:,]\s*(?:\w+\.)*\w*DbContext\b")
CS_HOSTED_BASE_RE = re.compile(r"\b(?:IHostedService|IHostedLifecycleService|BackgroundService)\b")
CS_GRPC_BASE_RE = re.compile(r"\b(\w+)\.\1Base\b")
JAVA_GRPC_BASE_RE = re.compile(r"\bextends\s+(?:\w+\.)*(\w+)Grpc\s*\.\s*\w+ImplBase\b")
CS_UI_USING_RE = re.compile(r"^\s*using\s+(?:Microsoft\.Maui|System\.Windows|Avalonia|Xamarin|Microsoft\.UI)\b", re.M)
CS_CLASS_ROUTE_RE = re.compile(r'\b(?:RoutePrefix|Route)\s*\(\s*@?"([^"]*)"')
CS_ROUTE_ATTR_RE = re.compile(r'\bRoute\s*\(\s*@?"([^"]*)"')
CS_HTTP_VERB_RE = re.compile(r"""\bHttp(Get|Post|Put|Delete|Patch)\b(?:\s*\(\s*@?"([^"]*)")?""")
CS_SERVICE_CONTRACT_RE = re.compile(r"\bServiceContract(?:Attribute)?\b")
CS_OPERATION_CONTRACT_RE = re.compile(r"\bOperationContract(?:Attribute)?\b")
CS_QUARTZ_JOB_RE = re.compile(r"\b(?:Quartz\.)?IJob\b")
JAVA_QUARTZ_BASE_RE = re.compile(r"\bextends\s+QuartzJobBean\b|\bimplements\b[^{]*\b(?:org\.quartz\.)?Job\b")
TS_ROUTE_RE = re.compile(r"""<Route\b[^>]*\bpath\s*=\s*["']([^"']+)["']""")
TS_OBJ_ROUTE_RE = re.compile(r"""\bpath\s*:\s*["'](/[-a-zA-Z0-9_/:*?.]+)["']""")
TS_API_CALL_RE = re.compile(
    r"""\b(?:axios|api)\.(get|post|put|delete|patch)\s*(?:<[^>]+>)?\s*\(\s*[`"']([^`"']+)[`"']"""
)
SQL_CREATE_TABLE_RE = re.compile(
    r"""CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`"'\[]?([A-Za-z_][A-Za-z0-9_.]*)[`"'\]]?""",
    re.IGNORECASE,
)
SCHEDULED_RE = re.compile(r"""@(Scheduled|Async)\s*(?:\(([^)]*)\))?""")
CONST_LIMIT_RE = re.compile(
    r"""\b((?:MAX|MIN|DEFAULT|HARD_MAX|LIMIT|TIMEOUT|RETENTION)_[A-Z0-9_]+)\s*=\s*([^;,\n]{1,40})"""
)


def _node_text(node: Node, raw: bytes) -> str:
    return raw[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _walk(node: Node):
    """Parcours préfixe. Itératif : un générateur récursif repasse par tous ses ancêtres à chaque nœud."""
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        if current.child_count:
            stack.extend(reversed(current.children))


# --- Ce que dit une méthode d'entrée sur elle-même : titre, droits d'accès, erreurs (lot 3) -------------

JAVA_OPERATION_RE = re.compile(r"@Operation\s*\((.*?)\)\s*(?:@|public|protected|private|$)", re.DOTALL)
JAVA_PREAUTHORIZE_RE = re.compile(r'@PreAuthorize\s*\(\s*"((?:[^"\\]|\\.)*)"')
JAVA_SECURED_RE = re.compile(r"@(Secured|RolesAllowed)\s*\(([^)]*)\)")
JAVA_ROLE_RE = re.compile(r"""has(?:Any)?(?:Role|Authority)\s*\(([^)]*)\)""")
JAVA_API_RESPONSE_RE = re.compile(r'@ApiResponse\s*\(\s*(?:responseCode\s*=\s*)?"([45]\d\d)"(?:[^)]*?description\s*=\s*"([^"]*)")?')
JAVA_RESPONSE_STATUS_RE = re.compile(r"@ResponseStatus\s*\(\s*(?:(?:code|value)\s*=\s*)?HttpStatus\.(\w+)")
JAVA_BODY_STATUS_RE = re.compile(
    r"ResponseStatusException\s*\(\s*HttpStatus\.(\w+)|ResponseEntity\s*\.\s*status\s*\(\s*HttpStatus\.(\w+)"
    r"|ResponseEntity\s*\.\s*(notFound|badRequest|unprocessableEntity|internalServerError)\s*\("
)
JAVA_PATH_RULE_RE = re.compile(
    r"\b(?:requestMatchers|antMatchers|mvcMatchers|pathMatchers)\s*\(((?:[^()]|\([^()]*\))*)\)\s*"
    r"\.\s*(permitAll|authenticated|denyAll|hasRole|hasAnyRole|hasAuthority|hasAnyAuthority)\s*\(([^)]*)\)"
)
THROW_RE = re.compile(r"\bthrow\s+new\s+([A-Z]\w*(?:Exception|Error|Fault))\b")
CS_SUMMARY_RE = re.compile(r"<summary>(.*?)</summary>", re.DOTALL)
CS_AUTHORIZE_RE = re.compile(r"\bAuthorize(?:Attribute)?\b(?:\s*\(([^)]*)\))?")
CS_PRODUCES_RE = re.compile(r"ProducesResponseType\s*\(([^)]*)\)")
CS_RESULT_ERROR_RE = re.compile(
    r"\b(NotFound|BadRequest|Unauthorized|Forbid|Conflict|UnprocessableEntity|ValidationProblem|Problem)(?:<[^<>()]*>)?\s*\("
    r"|\bStatusCode\s*\(\s*(?:StatusCodes\.Status|\(int\)\s*HttpStatusCode\.)?(\w+)"
)
CS_FAULT_CONTRACT_RE = re.compile(r"FaultContract\s*\(\s*typeof\s*\(\s*(\w+)\s*\)")
# Ce que configure une classe d'authentification, du plus précis au plus général.
CS_AUTH_SETUP = (("AddJwtBearer", "jetons JWT vérifiés à l'entrée"), ("AddOpenIdConnect", "connexion OpenID Connect"),
                 ("AddMicrosoftIdentityWebApi", "jetons Microsoft Entra vérifiés à l'entrée"),
                 ("AuthorizationPolicyBuilder", "politique d'autorisation"))
MAX_ERRORS = 8


def _dedupe(items: list[str]) -> list[str]:
    return list(dict.fromkeys(i for i in items if i))[:MAX_ERRORS]


def _quoted(text: str) -> list[str]:
    return re.findall(r"""["']([^"']+)["']""", text)


def _cs_summary(node: Node, raw: bytes) -> str:
    """Le `/// <summary>` qui précède une déclaration C#, ramené à sa première phrase."""
    parts: list[str] = []
    prev = node.prev_sibling
    while prev is not None and prev.type in ("comment", "documentation_comment"):
        parts.insert(0, _node_text(prev, raw))
        prev = prev.prev_sibling
    doc = "\n".join(re.sub(r"^\s*///\s?", "", ln) for ln in "\n".join(parts).splitlines() if ln.strip().startswith("///"))
    m = CS_SUMMARY_RE.search(doc)
    if not m:
        return ""
    text = " ".join(re.sub(r"<[^>]*?(?:cref|name)=\"([^\"]+)\"[^>]*/?>|<[^>]+>", r"\1", m.group(1)).split())
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    return redact_text(first[:160]).text


def java_method_meta(member: Node, raw: bytes, m_mods: str, class_mods: str) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    m_op = JAVA_OPERATION_RE.search(m_mods)
    summary = ""
    if m_op:
        m_sum = re.search(r'(?:summary|description)\s*=\s*"([^"]*)"', m_op.group(1))
        summary = m_sum.group(1) if m_sum else ""
    # Pas de repli sur la Javadoc : sa première phrase décrit souvent un cas limite (« 404 sans
    # manifeste… »), pas l'opération. `@Operation` est écrit pour être un titre.
    if summary:
        meta["summary"] = summary
    for scope, mods in (("method", m_mods), ("class", class_mods)):
        m_pre = JAVA_PREAUTHORIZE_RE.search(mods)
        m_sec = JAVA_SECURED_RE.search(mods)
        if m_pre:
            roles = [r for args in JAVA_ROLE_RE.findall(m_pre.group(1)) for r in _quoted(args)]
            meta["access"] = {"scope": scope, "rule": f"@PreAuthorize(\"{m_pre.group(1)}\")", "roles": roles,
                              "anonymous": "permitAll" in m_pre.group(1)}
        elif m_sec:
            meta["access"] = {"scope": scope, "rule": f"@{m_sec.group(1)}({m_sec.group(2).strip()})",
                              "roles": _quoted(m_sec.group(2)), "anonymous": False}
        elif re.search(r"@PermitAll\b", mods):
            meta["access"] = {"scope": scope, "rule": "@PermitAll", "roles": [], "anonymous": True}
        if "access" in meta:
            break
    body = member.child_by_field_name("body")
    body_txt = _node_text(body, raw) if body is not None else ""
    errors = [f"{code} {desc}".strip() for code, desc in JAVA_API_RESPONSE_RE.findall(m_mods)]
    errors += [f"HTTP {st}" for st in JAVA_RESPONSE_STATUS_RE.findall(m_mods) if not st.startswith(("OK", "CREATED", "ACCEPTED", "NO_CONTENT"))]
    for groups in JAVA_BODY_STATUS_RE.findall(body_txt):
        st = next(g for g in groups if g)
        if not st.startswith(("OK", "CREATED", "ACCEPTED", "NO_CONTENT")):
            errors.append(f"HTTP {st}")
    # Son statut est déjà relevé par JAVA_BODY_STATUS_RE.
    errors += [e for e in THROW_RE.findall(body_txt) if e != "ResponseStatusException"]
    if errors := _dedupe(errors):
        meta["errors"] = errors
    return meta


def _cs_authorize_rule(found: re.Match[str]) -> str:
    args = (found.group(1) or "").strip()
    return f"[Authorize{f'({args})' if args else ''}]"


def _cs_authorize_roles(found: re.Match[str]) -> list[str]:
    args = found.group(1) or ""
    roles = [r.strip() for v in re.findall(r'Roles\s*=\s*"([^"]+)"', args) for r in v.split(",")]
    return roles + (re.findall(r'Policy\s*=\s*"([^"]+)"', args) or re.findall(r'^\s*"([^"]+)"', args))


def cs_method_meta(member: Node, raw: bytes, m_attrs: str, class_attrs: str) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    summary = _cs_summary(member, raw)
    if summary:
        meta["summary"] = summary
    for scope, attrs in (("method", m_attrs), ("class", class_attrs)):
        if re.search(r"\bAllowAnonymous\b", attrs):
            meta["access"] = {"scope": scope, "rule": "[AllowAnonymous]", "roles": [], "anonymous": True}
            break
        m_auth = CS_AUTHORIZE_RE.search(attrs)
        if m_auth:
            meta["access"] = {"scope": scope, "rule": _cs_authorize_rule(m_auth), "roles": _cs_authorize_roles(m_auth),
                              "anonymous": False}
            break
    body = member.child_by_field_name("body")
    body_txt = _node_text(body, raw) if body is not None else ""
    errors: list[str] = []
    for args in CS_PRODUCES_RE.findall(m_attrs):
        m_code = re.search(r"Status([45]\d\d)|\b([45]\d\d)\b", args)
        if m_code:
            errors.append(m_code.group(1) or m_code.group(2))
    for name, code in CS_RESULT_ERROR_RE.findall(body_txt):
        if name:
            errors.append(f"{name}()")
        elif code and not code.startswith(("2", "OK", "Created", "Accepted", "NoContent")):
            errors.append(f"StatusCode({code})")
    errors += [f"FaultContract({f})" for f in CS_FAULT_CONTRACT_RE.findall(m_attrs)]
    errors += THROW_RE.findall(body_txt)
    if errors := _dedupe(errors):
        meta["errors"] = errors
    return meta


# --- Règles métier (lot 4) ------------------------------------------------------------------------------

STATE_ENUM_TOKENS = ("Status", "State", "Statut", "Etat", "Mode", "Outcome", "Phase", "Level", "Severity", "Direction",
                     "Step", "Etape", "Stage")
JAVA_CONSTRAINT_RE = re.compile(
    r"@(Min|Max|Size|Pattern|DecimalMin|DecimalMax|Positive|PositiveOrZero|Negative|NegativeOrZero|Email|Past|"
    r"PastOrPresent|Future|FutureOrPresent|Digits|NotBlank|NotEmpty)\b(\s*\((?:[^()]|\([^()]*\))*\))?"
    r"((?:\s*@\w+(?:\s*\((?:[^()]|\([^()]*\))*\))?)*)\s+(?:final\s+)?[\w.<>\[\],? ]+?\s+(\w+)\s*[,;)=]"
)
CS_CONSTRAINT_RE = re.compile(
    r"\[(Range|StringLength|MaxLength|MinLength|RegularExpression|EmailAddress|Required|Compare)\b"
    r"(\s*\((?:[^()\]]|\([^()]*\))*\))?\s*\]"
    r"((?:\s*\[[^\]]*\])*)\s*public\s+[\w.<>\[\],? ]+?\s+(\w+)\s*\{"
)
CS_FLUENT_RULE_RE = re.compile(r"RuleFor\s*\(\s*\w+\s*=>\s*\w+\.(\w+)\s*\)((?:\s*\.\s*\w+\s*(?:<[^>]*>)?\s*\((?:[^()]|\([^()]*\))*\))+)")
CS_CONST_RE = re.compile(
    r"\b(?:const|static\s+readonly)\s+[\w.<>]+\s+((?:Max|Min|Default|Limit|Timeout|Retention|Seuil|Plafond|Delai|Nb|Nombre)"
    r"\w*)\s*=\s*([^;]{1,60});"
)


def _enum_values(node: Node, raw: bytes) -> list[str]:
    body = node.child_by_field_name("body")
    if body is None:
        return []
    member_type = "enum_constant" if body.type == "enum_body" else "enum_member_declaration"
    values = []
    for c in body.children:
        if c.type == member_type:
            ident = c.child_by_field_name("name") or next((x for x in c.children if x.type == "identifier"), None)
            if ident is not None:
                values.append(_node_text(ident, raw))
    return values


def _line_of(text: str, pos: int) -> int:
    return text[:pos].count("\n") + 1


_MESSAGE_ARG_RE = re.compile(r',?\s*\b(?:ErrorMessage\w*|message)\s*=\s*(?:"(?:[^"\\]|\\.)*"|[\w.()]+)')


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " …"


def _constraint_hints(text: str, rel: str, owner: str, lang: str) -> list[dict[str, Any]]:
    """Contraintes de validation déclarées sur un champ : `@Min(1) int qty`, `[Range(1, 99)] public int Qty`."""
    out: list[dict[str, Any]] = []

    def add(pos: int, field: str, constraints: list[str]) -> None:
        ln = _line_of(text, pos)
        # Le texte montré à l'utilisateur n'est pas la règle, et il coupait la règle au milieu d'un mot.
        constraints = [re.sub(r"\(\s*\)$", "", _MESSAGE_ARG_RE.sub("", c)).replace("(, ", "(") for c in constraints]
        out.append({"kind": "validation_constraint", "symbol": f"{owner}.{field}", "path": rel, "start_line": ln,
                    "end_line": ln, "details": {"field": field, "value": _short(redact_text(" ".join(constraints)).text, 160)}})

    if lang == "java":
        for m in JAVA_CONSTRAINT_RE.finditer(text):
            others = re.findall(r"@(?!NotNull\b|Valid\b|JsonProperty\b)\w+(?:\s*\((?:[^()]|\([^()]*\))*\))?", m.group(3) or "")
            add(m.start(), m.group(4), [f"@{m.group(1)}{(m.group(2) or '').strip()}", *others])
    else:
        for m in CS_CONSTRAINT_RE.finditer(text):
            others = re.findall(r"\[(?:Range|StringLength|MaxLength|MinLength|RegularExpression|EmailAddress|Required)[^\]]*\]",
                                m.group(3) or "")
            add(m.start(), m.group(4), [f"[{m.group(1)}{(m.group(2) or '').strip()}]", *others])
        for m in CS_FLUENT_RULE_RE.finditer(text):
            chain = re.findall(r"\.\s*(\w+\s*(?:<[^>]*>)?\s*\((?:[^()]|\([^()]*\))*\))", m.group(2))
            chain = [c for c in chain if not c.startswith(("WithMessage", "WithName", "WithErrorCode", "When", "Unless"))]
            if chain:
                add(m.start(), m.group(1), [" ".join(chain)])
    return out


def _cs_attributes(node: Node, raw: bytes) -> str:
    """Les attributs C# portés par la déclaration elle-même (`[HttpGet]`, `[ServiceContract]`…)."""
    return " ".join(_node_text(c, raw) for c in node.children if c.type == "attribute_list")


def _cs_members(node: Node) -> list[Node]:
    """Les méthodes déclarées directement dans un type (pas celles des types imbriqués)."""
    body = next((c for c in node.children if c.type == "declaration_list"), None)
    return [c for c in body.children if c.type == "method_declaration"] if body is not None else []


def _cs_method(node: Node, name: str) -> Node | None:
    for member in _cs_members(node):
        n = member.child_by_field_name("name")
        if n is not None and n.text is not None and n.text.decode("utf-8", errors="replace") == name:
            return member
    return None


def _first_string_arg(arg_text: str | None) -> str:
    if not arg_text:
        return ""
    m = re.search(r"""\b(?:value|path)\s*=\s*\{?\s*["']([^"']*)["']""", arg_text)
    if m:
        return m.group(1)
    # `consumes = "application/json"` n'est pas une route.
    arg_text = re.sub(r"""\b(?:consumes|produces|params|headers|name)\s*=\s*(?:\{[^}]*\}|"[^"]*"|[\w.]+)""", "", arg_text)
    m2 = re.search(r"""["']([^"']*)["']""", arg_text)
    return m2.group(1) if m2 else ""


def _join_route(prefix: str, sub: str) -> str:
    p = prefix.strip("/")
    s = sub.strip("/")
    if not p and not s:
        return "/"
    if not p:
        return "/" + s
    if not s:
        return "/" + p
    return f"/{p}/{s}"


_EXECUTOR_RE = re.compile(r"\.\s*(?:scheduleAtFixedRate|scheduleWithFixedDelay)\s*\(\s*(?:this\s*::\s*(\w+)|\(\s*\)\s*->\s*(?:this\.)?(\w+)\s*\()?")


def _executor_jobs(text: str, symbol: str, rel: str) -> list[dict[str, Any]]:
    """Tâches répétées lancées par le code (``ScheduledExecutorService``), sans annotation Spring."""
    if not re.search(r"\bScheduledExecutorService\b|\bScheduledThreadPoolExecutor\b", text):
        return []
    code, out = blank_java_comments(text), {}
    for m in _EXECUTOR_RE.finditer(code):
        name = f"{symbol}.{task}" if (task := m.group(1) or m.group(2)) else symbol
        line = code.count("\n", 0, m.start()) + 1
        out.setdefault(name, {"kind": "java_executor", "symbol": name, "path": rel, "start_line": line, "end_line": line, "details": {}})
    return list(out.values())


def _extract_java_file(path: Path, rel: str, parser: Parser, buckets: dict[str, list[dict[str, Any]]]) -> None:
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig", errors="replace")
    tree = parser.parse(raw)
    is_test = "/src/test/" in f"/{rel}"

    for node in _walk(tree.root_node):
        if node.type in ("class_declaration", "record_declaration", "interface_declaration", "enum_declaration"):
            name_node = node.child_by_field_name("name")
            sym = _node_text(name_node, raw) if name_node else path.stem
            mods_node = next((c for c in node.children if c.type == "modifiers"), None)
            mods_txt = _node_text(mods_node, raw) if mods_node else ""
            s_line = node.start_point[0] + 1
            e_line = node.end_point[0] + 1

            # ConfigProperties
            m_cfg = CONFIG_PROPS_RE.search(mods_txt)
            if m_cfg and not is_test:
                buckets["config_properties"].append(
                    {
                        "kind": "configuration_properties",
                        "symbol": sym,
                        "path": rel,
                        "start_line": s_line,
                        "end_line": min(e_line, s_line + 15),
                        "details": {"prefix": m_cfg.group(1)},
                    }
                )

            # Data models (@Entity, @Table, records in domain/dto/model/contract)
            if not is_test and (
                re.search(r"@(?:Entity|Table)\b", mods_txt)
                or (
                    node.type == "record_declaration"
                    and (
                        any(seg in f"/{rel}/" for seg in ("/domain/", "/dto/", "/model/", "/contract/", "/forecast/", "/entity/"))
                        or sym.endswith(("Dto", "DTO", "Request", "Response", "Event", "Entity", "Model", "Command", "Payload"))
                    )
                )
            ):
                buckets["data_models"].append(
                    {
                        "kind": "jpa_entity" if "@Entity" in mods_txt else "domain_record",
                        "symbol": sym,
                        "path": rel,
                        "start_line": s_line,
                        "end_line": min(e_line, s_line + 20),
                        "details": {"declaration": node.type.replace("_declaration", "")},
                    }
                )

            # Security boundaries
            if not is_test and (
                "OncePerRequestFilter" in text
                or "SecurityFilterChain" in text
                or "@PreAuthorize" in mods_txt
                or "SecurityConfig" in sym
                or "AuthFilter" in sym
            ):
                if node.type == "class_declaration":
                    buckets["security_boundaries"].append(
                        {
                            "kind": "java_security_component",
                            "symbol": sym,
                            "path": rel,
                            "start_line": s_line,
                            "end_line": min(e_line, s_line + 20),
                            "details": {"has_pre_authorize": "@PreAuthorize" in mods_txt},
                        }
                    )

            # Business rule hints: enum states & Policy/Validator/Guard/Eligibility classes
            if not is_test and (
                node.type == "enum_declaration"
                and any(k in sym for k in STATE_ENUM_TOKENS)
            ):
                buckets["business_rules_hints"].append(
                    {
                        "kind": "state_enum",
                        "symbol": sym,
                        "path": rel,
                        "start_line": s_line,
                        "end_line": min(e_line, s_line + 15),
                        "details": {"type": "enum", "values": _enum_values(node, raw)},
                    }
                )
            elif not is_test and node.type == "class_declaration" and any(
                k in sym for k in ("Validator", "Policy", "Guard", "Eligibility", "Scrubber", "Limiter", "Switches")
            ):
                buckets["business_rules_hints"].append(
                    {
                        "kind": "rule_component",
                        "symbol": sym,
                        "path": rel,
                        "start_line": s_line,
                        "end_line": min(e_line, s_line + 15),
                        "details": {"type": "class"},
                    }
                )

            # Tâche Quartz : `extends QuartzJobBean`, ou `implements Job` quand org.quartz est importé.
            if node.type == "class_declaration" and not is_test:
                header = raw[node.start_byte : (node.child_by_field_name("body") or node).start_byte].decode(
                    "utf-8", errors="replace"
                )
                if JAVA_QUARTZ_BASE_RE.search(header) and ("QuartzJobBean" in header or "org.quartz" in text):
                    buckets["scheduled_and_async_jobs"].append(
                        {
                            "kind": "quartz_job",
                            "symbol": sym,
                            "path": rel,
                            "start_line": s_line,
                            "end_line": min(e_line, s_line + 10),
                            "details": {"framework": "Quartz"},
                        }
                    )

            # Controller endpoints inside class
            if node.type == "class_declaration" and not is_test:
                class_prefix = ""
                cm = SPRING_MAPPING_RE.search(mods_txt)
                if cm:
                    class_prefix = _first_string_arg(cm.group(2))
                is_ctrl = "@RestController" in mods_txt or "@Controller" in mods_txt
                body = node.child_by_field_name("body")
                grpc = JAVA_GRPC_BASE_RE.search(header)
                if body is not None:
                    for member in body.children:
                        if member.type != "method_declaration":
                            continue
                        if grpc and "StreamObserver<" in _node_text(member.child_by_field_name("parameters") or member, raw):
                            rpc = _node_text(member.child_by_field_name("name"), raw)
                            ln = member.start_point[0] + 1
                            # Le nom Java commence par une minuscule, celui du contrat par une majuscule.
                            buckets["endpoints"].append(
                                {"kind": "grpc_method", "symbol": f"{sym}.{rpc}", "path": rel, "start_line": ln,
                                 "end_line": min(member.end_point[0] + 1, ln + 5),
                                 "details": {"method": "gRPC", "route": f"/{grpc.group(1)}/{rpc[:1].upper() + rpc[1:]}"}}
                            )
                            continue
                        m_name_node = member.child_by_field_name("name")
                        m_sym = f"{sym}.{_node_text(m_name_node, raw)}" if m_name_node else sym
                        m_mods_node = next((c for c in member.children if c.type == "modifiers"), None)
                        m_mods = _node_text(m_mods_node, raw) if m_mods_node else ""
                        ms = member.start_point[0] + 1
                        me = member.end_point[0] + 1
                        meta = (
                            java_method_meta(member, raw, m_mods, mods_txt)
                            if ("Mapping" in m_mods or "@McpTool" in m_mods)
                            else {}
                        )

                        if is_ctrl or "@RequestMapping" in m_mods or "Mapping" in m_mods:
                            for mm in SPRING_MAPPING_RE.finditer(m_mods):
                                verb = mm.group(1).upper()
                                if verb == "REQUEST":
                                    verb_m = re.search(r"RequestMethod\.(\w+)", mm.group(2) or "")
                                    verb = verb_m.group(1) if verb_m else "REQUEST"
                                sub_path = _first_string_arg(mm.group(2))
                                full_route = _join_route(class_prefix, sub_path)
                                params_node = member.child_by_field_name("parameters")
                                params_txt = _node_text(params_node, raw) if params_node else ""
                                buckets["endpoints"].append(
                                    {
                                        "kind": "spring_http",
                                        "symbol": m_sym,
                                        "path": rel,
                                        "start_line": ms,
                                        "end_line": min(me, ms + 8),
                                        "details": {
                                            "method": verb,
                                            "route": full_route,
                                            "validated": "@Valid" in params_txt or "@Validated" in params_txt,
                                            **meta,
                                        },
                                    }
                                )

                        mmcp = MCP_TOOL_RE.search(m_mods)
                        if mmcp:
                            tname_m = re.search(r"""name\s*=\s*"([^"]+)\"""", mmcp.group(1))
                            tdesc_m = re.search(r'description\s*=\s*(?:"""(.*?)"""|"([^"]+)")', mmcp.group(1), re.DOTALL)
                            if tdesc_m and "summary" not in meta:
                                said = re.sub(r"\s+", " ", tdesc_m.group(1) or tdesc_m.group(2)).strip()
                                meta = {**meta, "summary": redact_text(said[:400]).text}
                            buckets["endpoints"].append(
                                {
                                    "kind": "mcp_tool",
                                    "symbol": m_sym,
                                    "path": rel,
                                    "start_line": ms,
                                    "end_line": min(me, ms + 8),
                                    "details": {
                                        "tool_name": tname_m.group(1) if tname_m else m_sym,
                                        "read_only": "readOnlyHint = true" in mmcp.group(1),
                                        **meta,
                                    },
                                }
                            )

                        listener = annotation_body(m_mods, "KafkaListener") if "@KafkaListener" in m_mods else None
                        if listener:
                            buckets["messaging_and_events"].append(
                                {
                                    "kind": "kafka_listener",
                                    "symbol": m_sym,
                                    "path": rel,
                                    "start_line": ms,
                                    "end_line": min(me, ms + 5),
                                    "details": {
                                        **listener_details(listener),
                                        **(
                                            {"message_type": t}
                                            if (t := listener_message_type(text, ms))
                                            else {}
                                        ),
                                    },
                                }
                            )

                        m_sched = SCHEDULED_RE.search(m_mods)
                        if m_sched:
                            buckets["scheduled_and_async_jobs"].append(
                                {
                                    "kind": f"spring_{m_sched.group(1).lower()}",
                                    "symbol": m_sym,
                                    "path": rel,
                                    "start_line": ms,
                                    "end_line": min(me, ms + 5),
                                    "details": {"config": (m_sched.group(2) or "").strip()[:100]},
                                }
                            )

    if not is_test:
        # Règles d'accès par chemin d'une chaîne de filtres : `requestMatchers(GET, "/x").hasRole("A")`,
        # `.permitAll()` (chemin ouvert sans authentification). L'ordre compte : la première gagne.
        for m_rule in JAVA_PATH_RULE_RE.finditer(text):
            paths = _quoted(m_rule.group(1))
            if not paths:
                continue
            verb = re.search(r"HttpMethod\.(\w+)", m_rule.group(1))
            ln = text[: m_rule.start()].count("\n") + 1
            buckets["security_boundaries"].append(
                {
                    "kind": "path_rule",
                    "symbol": ", ".join(paths)[:120],
                    "path": rel,
                    "start_line": ln,
                    "end_line": text[: m_rule.end()].count("\n") + 1,
                    "details": {
                        "paths": paths,
                        "http_method": verb.group(1) if verb else None,
                        "rule": f"{m_rule.group(2)}({m_rule.group(3).strip()})",
                        "roles": _quoted(m_rule.group(3)),
                        "anonymous": m_rule.group(2) == "permitAll",
                        "denied": m_rule.group(2) == "denyAll",
                    },
                }
            )
        for m in SQL_CREATE_TABLE_RE.finditer(text):
            ln = text[: m.start()].count("\n") + 1
            buckets["data_models"].append(
                {
                    "kind": "embedded_sql_table",
                    "symbol": m.group(1),
                    "path": rel,
                    "start_line": ln,
                    "end_line": ln,
                    "details": {"table": m.group(1)},
                }
            )
        if any(k in text for k in ("new KafkaProducer<", "new KafkaConsumer<", "KafkaTemplate<")):
            ln = 1
            for idx, line_txt in enumerate(text.splitlines(), 1):
                if any(k in line_txt for k in ("new KafkaProducer<", "new KafkaConsumer<", "KafkaTemplate<")):
                    ln = idx
                    break
            buckets["messaging_and_events"].append(
                {
                    "kind": "kafka_client",
                    "symbol": path.stem,
                    "path": rel,
                    "start_line": ln,
                    "end_line": ln,
                    "details": {"client": "KafkaProducer/KafkaConsumer/KafkaTemplate"},
                }
            )
        buckets["scheduled_and_async_jobs"].extend(_executor_jobs(text, path.stem, rel))
        buckets["messaging_and_events"].extend(extract_java_producer_topics(text, path.stem, rel))
        buckets["messaging_and_events"].extend(extract_java_consumer_topics(text, path.stem, rel))
        buckets["messaging_and_events"].extend(extract_java_consumer_groups(text, path.stem, rel))
        if "@Bean" in text:
            buckets["messaging_and_events"].extend(extract_function_beans(text, path.stem, rel))
        buckets["messaging_and_events"].extend(extract_legacy_bindings(text, path.stem, rel))
        buckets["messaging_and_events"].extend(extract_class_listeners(text, rel))
        buckets["messaging_and_events"].extend(extract_stream_bridge(text, path.stem, rel))
        buckets["messaging_and_events"].extend(extract_micronaut_kafka(text, rel))
        buckets["messaging_and_events"].extend(extract_reactive_channels(text, path.stem, rel))
        buckets["messaging_and_events"].extend(extract_config_class_topic_defaults(text, rel))
        for m_val in VALUE_PROP_RE.finditer(text):
            ln = text[: m_val.start()].count("\n") + 1
            buckets["config_properties"].append(
                {
                    "kind": "spring_value",
                    "symbol": m_val.group(1),
                    "path": rel,
                    "start_line": ln,
                    "end_line": ln,
                    "details": {"property": m_val.group(1)},
                }
            )
        # Hors commentaires : une Javadoc qui cite « MAX_TOPICS = 30} beside… » n'est pas une constante.
        for m_lim in CONST_LIMIT_RE.finditer(blank_java_comments(text)):
            ln = text[: m_lim.start()].count("\n") + 1
            buckets["business_rules_hints"].append(
                {
                    "kind": "threshold_constant",
                    "symbol": m_lim.group(1),
                    "path": rel,
                    "start_line": ln,
                    "end_line": ln,
                    "details": {"value": redact_text(m_lim.group(2).strip()).text},
                }
            )
        buckets["business_rules_hints"].extend(_constraint_hints(blank_java_comments(text), rel, path.stem, "java"))


def _extract_csharp_file(path: Path, rel: str, parser: Parser, buckets: dict[str, list[dict[str, Any]]]) -> None:
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig", errors="replace")
    tree = parser.parse(raw)
    if is_test_path(rel) or re.search(r"(?:^|/)(?:[\w.]*\.)?(?:[A-Z]\w*)?Tests?/", rel):
        return

    code = blank_java_comments(text)  # mêmes délimiteurs de commentaires en C#
    buckets["business_rules_hints"].extend(_constraint_hints(code, rel, path.stem, "csharp"))
    for m_const in CS_CONST_RE.finditer(code):
        ln = _line_of(text, m_const.start())
        buckets["business_rules_hints"].append(
            {"kind": "threshold_constant", "symbol": m_const.group(1), "path": rel, "start_line": ln, "end_line": ln,
             "details": {"value": redact_text(m_const.group(2).strip()).text}}
        )
    for node in _walk(tree.root_node):
        if node.type == "enum_declaration":
            name_node = node.child_by_field_name("name")
            sym = _node_text(name_node, raw) if name_node else path.stem
            # L'état d'une animation ou d'un contrôle d'écran n'est pas un état du métier.
            if any(k in sym for k in STATE_ENUM_TOKENS) and not CS_UI_USING_RE.search(text) and "/animations/" not in rel.lower():
                s_line = node.start_point[0] + 1
                buckets["business_rules_hints"].append(
                    {"kind": "state_enum", "symbol": sym, "path": rel, "start_line": s_line,
                     "end_line": min(node.end_point[0] + 1, s_line + 15),
                     "details": {"type": "enum", "values": _enum_values(node, raw)}}
                )
        if node.type == "class_declaration":
            name_node = node.child_by_field_name("name")
            sym = _node_text(name_node, raw) if name_node else path.stem
            base_node = next((c for c in node.children if c.type == "base_list"), None)
            if any(k in sym for k in ("Validator", "Policy", "Rule", "Specification", "Eligibility", "Guard")) or (
                base_node is not None and "AbstractValidator<" in _node_text(base_node, raw)
            ):
                s_line = node.start_point[0] + 1
                buckets["business_rules_hints"].append(
                    {"kind": "rule_component", "symbol": sym, "path": rel, "start_line": s_line,
                     "end_line": min(node.end_point[0] + 1, s_line + 15), "details": {"type": "class"}}
                )
            s_line = node.start_point[0] + 1
            e_line = node.end_point[0] + 1
            class_attrs = _cs_attributes(node, raw)
            bases = _node_text(base_node, raw) if base_node is not None else ""

            # La classe de base fait le contexte : une migration, un jeu d'essai ou un service qui le reçoit n'en est pas un.
            if CS_DBCONTEXT_BASE_RE.search(bases) or (sym.endswith("DbContext") and "DbSet<" in _node_text(node, raw)):
                buckets["data_models"].append(
                    {
                        "kind": "ef_dbcontext",
                        "symbol": sym,
                        "path": rel,
                        "start_line": s_line,
                        "end_line": min(e_line, s_line + 15),
                        "details": {"dbsets": re.findall(r"DbSet<(\w+)>", _node_text(node, raw))},
                    }
                )
            if CS_HOSTED_BASE_RE.search(bases):
                buckets["scheduled_and_async_jobs"].append(
                    {
                        "kind": "dotnet_hosted_service",
                        "symbol": sym,
                        "path": rel,
                        "start_line": s_line,
                        "end_line": min(e_line, s_line + 10),
                        "details": {},
                    }
                )
            guard = CS_AUTHORIZE_RE.search(class_attrs)
            body_txt = _node_text(node, raw)
            configures = next((label for token, label in CS_AUTH_SETUP if token in body_txt), "")
            if guard or configures:
                buckets["security_boundaries"].append(
                    {
                        "kind": "dotnet_auth",
                        "symbol": sym,
                        "path": rel,
                        "start_line": s_line,
                        "end_line": min(e_line, s_line + 10),
                        "details": {"authorize": bool(guard), "rule": _cs_authorize_rule(guard) if guard else configures,
                                    "roles": _cs_authorize_roles(guard) if guard else []},
                    }
                )

            if CS_QUARTZ_JOB_RE.search(bases):
                execute = _cs_method(node, "Execute")
                buckets["scheduled_and_async_jobs"].append(
                    {
                        "kind": "quartz_job",
                        "symbol": sym,
                        "path": rel,
                        "start_line": (execute.start_point[0] + 1) if execute is not None else s_line,
                        "end_line": min(e_line, ((execute.start_point[0] + 1) if execute is not None else s_line) + 5),
                        "details": {"framework": "Quartz.NET"},
                    }
                )

            # [RoutePrefix] (Web API 2) comme [Route] (ASP.NET Core) : sans lui, les routes d'un
            # contrôleur Web API 2 étaient réduites à « / ».
            class_prefix = ""
            m_rt = CS_CLASS_ROUTE_RE.search(class_attrs)
            if m_rt:
                class_prefix = re.sub(
                    r"\[controller\]", sym.removesuffix("Controller").lower(), m_rt.group(1), flags=re.IGNORECASE
                )

            grpc = CS_GRPC_BASE_RE.search(bases)
            for member in _cs_members(node):
                m_name = member.child_by_field_name("name")
                name = _node_text(m_name, raw) if m_name else sym
                msym = f"{sym}.{name}"
                if grpc:
                    if any(c.type == "modifier" and _node_text(c, raw) == "override" for c in member.children):
                        ln = member.start_point[0] + 1
                        buckets["endpoints"].append(
                            {"kind": "grpc_method", "symbol": msym, "path": rel, "start_line": ln,
                             "end_line": min(member.end_point[0] + 1, ln + 5),
                             "details": {"method": "gRPC", "route": f"/{grpc.group(1)}/{name}",
                                         **cs_method_meta(member, raw, _cs_attributes(member, raw), class_attrs)}}
                        )
                    continue
                ms = member.start_point[0] + 1
                # Les attributs du membre lui-même : une fenêtre de lignes autour de la méthode
                # attrapait ceux de la méthode voisine.
                m_attrs = _cs_attributes(member, raw)
                verbs = [(v.upper(), path) for v, path in CS_HTTP_VERB_RE.findall(m_attrs)]
                m_route = CS_ROUTE_ATTR_RE.search(m_attrs)
                if not verbs and m_route:
                    prefix_verb = re.match(r"(Get|Post|Put|Delete|Patch)", name)
                    verbs = [(prefix_verb.group(1).upper() if prefix_verb else "ANY", "")]
                conventional = None
                if not m_rt and not (m_route or any(p for _v, p in verbs)) and (verbs or is_action(member, raw, m_attrs)):
                    renamed = re.search(r'\bActionName\s*\(\s*"([^"]+)"', m_attrs)
                    conventional = conventional_route(sym, renamed.group(1) if renamed else name, class_attrs, bases)
                    if conventional and not verbs:
                        prefix_verb = re.match(r"(Get|Post|Put|Delete|Patch)", name) if "ApiController" in bases else None
                        verbs = [(prefix_verb.group(1).upper() if prefix_verb else "ANY", "")]
                meta = cs_method_meta(member, raw, m_attrs, class_attrs) if verbs else {}
                for verb, sub_path in verbs:
                    sub_path = sub_path or (m_route.group(1) if m_route else "")
                    if conventional:
                        route = conventional
                        meta = {**meta, "conventional": True}
                    elif sub_path.startswith(("~/", "/")):
                        route = _join_route("", sub_path.lstrip("~"))
                    else:
                        route = _join_route(class_prefix, sub_path)
                    buckets["endpoints"].append(
                        {
                            "kind": "aspnet_controller",
                            "symbol": msym,
                            "path": rel,
                            "start_line": ms,
                            "end_line": min(member.end_point[0] + 1, ms + 5),
                            "details": {"method": verb, "route": route, **meta},
                        }
                    )

        elif node.type == "interface_declaration" and CS_SERVICE_CONTRACT_RE.search(_cs_attributes(node, raw)):
            # Contrat WCF : chaque [OperationContract] est un point d'entrée, que l'extraction HTTP ne voit pas.
            name_node = node.child_by_field_name("name")
            contract = _node_text(name_node, raw) if name_node else path.stem
            for member in _cs_members(node):
                if not CS_OPERATION_CONTRACT_RE.search(_cs_attributes(member, raw)):
                    continue
                m_name = member.child_by_field_name("name")
                op = _node_text(m_name, raw) if m_name else "?"
                ms = member.start_point[0] + 1
                buckets["endpoints"].append(
                    {
                        "kind": "wcf_operation",
                        "symbol": f"{contract}.{op}",
                        "path": rel,
                        "start_line": ms,
                        "end_line": min(member.end_point[0] + 1, ms + 3),
                        "details": {
                            "method": "SOAP",
                            "route": f"{contract}/{op}",
                            "contract": contract,
                            "operation": op,
                            **cs_method_meta(member, raw, _cs_attributes(member, raw), ""),
                        },
                    }
                )

    buckets["endpoints"].extend(extract_minimal_api(tree.root_node, raw, rel, path.stem, cs_method_meta))
    exchanged = extract_csharp_events(text, path.stem, rel)
    buckets["messaging_and_events"].extend(exchanged)
    # Un type d'événement lu en dit plus que le seul nom du fichier.
    if not exchanged and ("IConsumer<" in text or "Confluent.Kafka" in text):
        ln = 1
        for idx, lt in enumerate(text.splitlines(), 1):
            if "IConsumer<" in lt or "ConsumerBuilder" in lt or "ProducerBuilder" in lt:
                ln = idx
                break
        buckets["messaging_and_events"].append(
            {
                "kind": "dotnet_messaging",
                "symbol": path.stem,
                "path": rel,
                "start_line": ln,
                "end_line": ln,
                "details": {"consumers": re.findall(r"IConsumer<(\w+)>", text)},
            }
        )
    buckets["messaging_and_events"].extend(extract_csharp_kafka(text, path.stem, rel))
    buckets["messaging_and_events"].extend(extract_dotnet_kafka_buses(text, path.stem, rel))
    buckets["messaging_and_events"].extend(extract_csharp_options_bindings(text, path.stem, rel))


def _extract_python_file(path: Path, rel: str, buckets: dict[str, list[dict[str, Any]]], routes: PythonRoutes) -> None:
    if "/tests/" in f"/{rel}" or path.name.startswith("test_"):
        return
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    routes.add(rel, text)
    for m in re.finditer(r"^\s*class\s+(\w+)\s*\([^)]*BaseModel[^)]*\)\s*:", text, re.MULTILINE):
        ln = text[: m.start()].count("\n") + 1
        buckets["data_models"].append(
            {
                "kind": "pydantic_model",
                "symbol": m.group(1),
                "path": rel,
                "start_line": ln,
                "end_line": ln,
                "details": {},
            }
        )
    buckets["messaging_and_events"].extend(extract_python_kafka(text, path.stem, rel))
    for m in re.finditer(r"""os\.environ\.get\(\s*["']([A-Z0-9_]+)["']""", text):
        ln = text[: m.start()].count("\n") + 1
        buckets["config_properties"].append(
            {
                "kind": "python_env",
                "symbol": m.group(1),
                "path": rel,
                "start_line": ln,
                "end_line": ln,
                "details": {"env": m.group(1)},
            }
        )


def _extract_ts_file(path: Path, rel: str, buckets: dict[str, list[dict[str, Any]]]) -> None:
    if ".test." in path.name or ".spec." in path.name:
        return
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    buckets["messaging_and_events"].extend(extract_typescript_kafka(text, path.stem, rel))
    for pat, kind in ((TS_ROUTE_RE, "ui_route"), (TS_OBJ_ROUTE_RE, "ui_route")):
        for m in pat.finditer(text):
            ln = text[: m.start()].count("\n") + 1
            buckets["endpoints"].append(
                {
                    "kind": kind,
                    "symbol": path.stem,
                    "path": rel,
                    "start_line": ln,
                    "end_line": ln,
                    "details": {"route": m.group(1)},
                }
            )
    for m in TS_API_CALL_RE.finditer(text):
        ln = text[: m.start()].count("\n") + 1
        buckets["endpoints"].append(
            {
                "kind": "frontend_api_client",
                "symbol": path.stem,
                "path": rel,
                "start_line": ln,
                "end_line": ln,
                "details": {"method": m.group(1).upper(), "target": m.group(2)},
            }
        )


_PROPERTIES_KEY_RE = re.compile(r"^\s*([A-Za-z0-9_\-]+)(?:[.\[][^=:\s]*)?\s*[=:]")


def _properties_root_sections(text: str, rel: str) -> list[dict[str, Any]]:
    """Une entrée par section racine d'un `application*.properties` (`spring`, `management`…).

    Équivalent des `yaml_root_section` des fichiers YAML. Seules les clés sont relevées, jamais les valeurs
    (qui peuvent contenir des secrets). Le profil Spring est déduit du nom (`application-mysql` → `mysql`).
    """
    stem = Path(rel).stem
    profile = stem.split("-", 1)[1] if "-" in stem else None
    sections: dict[str, dict[str, Any]] = {}
    for ln, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith(("#", "!")):
            continue
        m = _PROPERTIES_KEY_RE.match(line)
        if not m:
            continue
        sec = sections.setdefault(m.group(1), {"start": ln, "end": ln, "keys": 0})
        sec["end"] = ln
        sec["keys"] += 1
    return [
        {
            "kind": "properties_root_section",
            "symbol": name,
            "path": rel,
            "start_line": sec["start"],
            "end_line": sec["end"],
            "details": {"section": name, "keys": sec["keys"], **({"profile": profile} if profile else {})},
        }
        for name, sec in sections.items()
    ]


def _extract_yaml_and_sql(path: Path, rel: str, buckets: dict[str, list[dict[str, Any]]]) -> None:
    low = path.name.lower()
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    if path.suffix.lower() == ".sql":
        for m in SQL_CREATE_TABLE_RE.finditer(text):
            ln = text[: m.start()].count("\n") + 1
            buckets["data_models"].append(
                {
                    "kind": "sql_migration_table",
                    "symbol": m.group(1),
                    "path": rel,
                    "start_line": ln,
                    "end_line": ln,
                    "details": {"table": m.group(1)},
                }
            )
        return

    if is_application_config(path) and "/src/test/" not in f"/{rel}":
        if path.suffix.lower() == ".properties":
            buckets["messaging_and_events"].extend(extract_properties_topics(text, rel))
            buckets["messaging_and_events"].extend(extract_properties_groups(text, rel))
            buckets["messaging_and_events"].extend(extract_config_values(text, rel, properties=True))
            buckets["messaging_and_events"].extend(extract_function_definitions(text, rel, properties=True))
            buckets["config_properties"].extend(_properties_root_sections(text, rel))
            return
        buckets["messaging_and_events"].extend(extract_yaml_topics(text, rel))
        buckets["messaging_and_events"].extend(extract_yaml_groups(text, rel))
        buckets["messaging_and_events"].extend(extract_config_values(text, rel))
        buckets["messaging_and_events"].extend(extract_function_definitions(text, rel))

    if low.startswith("application") and path.suffix.lower() in (".yml", ".yaml"):
        try:
            loaded = yaml.safe_load(text)
        except Exception:
            return
        if isinstance(loaded, dict):
            for top_key in loaded.keys():
                buckets["config_properties"].append(
                    {
                        "kind": "yaml_root_section",
                        "symbol": str(top_key),
                        "path": rel,
                        "start_line": 1,
                        "end_line": min(10, len(text.splitlines()) or 1),
                        "details": {"section": str(top_key)},
                    }
                )


BUILD_MANIFESTS = ("pom.xml", "build.gradle", "build.gradle.kts", "package.json", "pyproject.toml", "setup.py", "go.mod")


def service_namer(root: Path, label: str, nested_prefix: str = "") -> Callable[[str], str]:
    """Le service d'un fichier : le dossier du manifeste de build le plus proche, sinon la racine.

    Un monorepo Maven/Gradle a un module par dossier : c'est la frontière qu'un lecteur appelle
    « service ». La racine prend ``label`` (le nom du dépôt ou du service déclaré) ; un module à
    l'intérieur d'un service déclaré se nomme ``<service>/<module>``.
    """
    cache: dict[str, str] = {}
    modules: dict[str, str] = {}

    def has_manifest(directory: Path) -> bool:
        if any((directory / m).is_file() for m in BUILD_MANIFESTS):
            return True
        return any(directory.glob("*.csproj"))

    def name_of(rel: str) -> str:
        parent = Path(rel).parent
        key = parent.as_posix()
        if key in cache:
            return cache[key]
        name = label
        for candidate in [parent, *parent.parents]:
            if candidate.as_posix() in ("", "."):
                break
            if has_manifest(root / candidate):
                name = f"{nested_prefix}/{candidate.name}" if nested_prefix else candidate.name
                modules[key] = candidate.as_posix()
                break
        cache[key] = name
        return name

    name_of.module_of = lambda rel: modules.get(Path(rel).parent.as_posix())  # type: ignore[attr-defined]
    return name_of


def service_names(root: Path, rels: Sequence[str], label: str, nested_prefix: str = "") -> dict[str, str]:
    """Le service de chaque fichier, deux modules homonymes distingués par leur chemin.

    ``domains/ventes/api`` et ``domains/facturation/api`` donnaient un seul service « api », et
    leurs flux se confondaient. Un nom porté par un seul module reste le nom du dossier — les
    croisements existants s'y rattachent ; des homonymes prennent leur chemin dans le dépôt.
    """
    name_of = service_namer(root, label, nested_prefix=nested_prefix)
    named = {rel: name_of(rel) for rel in rels}
    owners: dict[str, set[str]] = {}
    for rel, service in named.items():
        module = name_of.module_of(rel)  # type: ignore[attr-defined]
        if module is not None:
            owners.setdefault(service, set()).add(module)
    clashing = {service for service, modules in owners.items() if len(modules) > 1}
    for rel, service in named.items():
        module = name_of.module_of(rel) if service in clashing else None  # type: ignore[attr-defined]
        if module is not None:
            named[rel] = f"{nested_prefix}/{module}" if nested_prefix else module
    return named


def _code_surfaces(path: Path, rel: str, parser: Parser) -> dict[str, list[dict[str, Any]]]:
    """Surfaces d'un fichier Java ou C# ; elles ne dépendent que de son chemin et de son contenu."""
    def compute() -> dict[str, list[dict[str, Any]]]:
        found = new_buckets()
        extract = _extract_java_file if path.suffix.lower() == ".java" else _extract_csharp_file
        extract(path, rel, parser, found)
        return {name: items for name, items in found.items() if items}

    return remember(digest("code-surfaces", path.name, rel, path.read_bytes()), compute)


def _link_code(buckets: dict[str, list[dict[str, Any]]], code_files: list[tuple[str, bytes]]) -> None:
    """Appels et transitions lus dans le graphe d'appels.

    ``link_entry_calls`` et ``link_state_transitions`` ne lisent que la nature, le symbole, la position et le détail
    des éléments, et n'écrivent que ``details`` : c'est ce qui forme la clé et ce qui est repris.
    """
    items = [it for name in ("endpoints", "messaging_and_events", "scheduled_and_async_jobs", "business_rules_hints")
             for it in buckets[name]]

    def compute() -> list[dict[str, Any] | None]:
        graph = build_call_graph(code_files)
        link_entry_calls(buckets, graph)
        link_state_transitions(buckets, graph)
        return [it.get("details") for it in items]

    facts = [[it.get(k) for k in ("kind", "symbol", "path", "start_line", "details")] for it in items]
    details = remember(digest("code-links", facts, *(x for pair in code_files for x in pair)), compute)
    for item, value in zip(items, details, strict=True):
        if value is not None:
            item["details"] = value


def _scan_root(
    root: Path,
    prefix: str,
    extra_excludes: Sequence[str],
    buckets: dict[str, list[dict[str, Any]]],
    label: str = "",
    on_file: Callable[[Path, str, str, str], None] | None = None,
) -> int:
    java_parser = Parser(JAVA_LANGUAGE)
    cs_parser = Parser(CSHARP_LANGUAGE)
    files = list(iter_audit_files(root, extra_excludes=extra_excludes))
    service_of = service_names(root, [f.relative_to(root).as_posix() for f in files], prefix or label,
                               nested_prefix=prefix)
    first_event, first_endpoint = len(buckets["messaging_and_events"]), len(buckets["endpoints"])
    python = PythonRoutes()
    rel_service: dict[str, str] = {}
    for f in files:
        rel = f.relative_to(root).as_posix()
        rel_prefixed = f"{prefix}/{rel}" if prefix else rel
        rel_service[rel_prefixed] = service_of[rel]
        ext = f.suffix.lower()
        if ext in (".java", ".cs"):
            for name, items in _code_surfaces(f, rel_prefixed, java_parser if ext == ".java" else cs_parser).items():
                buckets[name].extend(items)
        elif ext == ".py":
            _extract_python_file(f, rel_prefixed, buckets, python)
        elif ext in (".ts", ".tsx"):
            _extract_ts_file(f, rel_prefixed, buckets)
        elif ext in (".js", ".mjs", ".cjs") and ".test." not in f.name and ".spec." not in f.name:
            js = f.read_text(encoding="utf-8-sig", errors="replace")
            buckets["messaging_and_events"].extend(extract_typescript_kafka(js, f.stem, rel_prefixed))
        elif ext in (".yml", ".yaml", ".sql") or (ext == ".properties" and is_application_config(f)):
            _extract_yaml_and_sql(f, rel_prefixed, buckets)
        elif ext == ".json" and f.name.lower().startswith("appsettings"):
            # Le JSON est du YAML : « Kafka:OrdersTopic » se lit comme une clé Spring à plat.
            settings = f.read_text(encoding="utf-8-sig", errors="replace")
            buckets["messaging_and_events"].extend(extract_yaml_topics(settings, rel_prefixed))
            buckets["messaging_and_events"].extend(extract_yaml_groups(settings, rel_prefixed))
            buckets["messaging_and_events"].extend(extract_config_values(settings, rel_prefixed))
        buckets["messaging_and_events"].extend(extract_binders(f, rel_prefixed))
        if on_file is not None:
            on_file(f, rel, rel_prefixed, rel_service[rel_prefixed])
    # Le préfixe d'une route peut être posé dans un autre fichier : il faut avoir tout lu.
    buckets["endpoints"][first_endpoint:] = resolve_mounts(buckets["endpoints"][first_endpoint:]) + python.endpoints()
    for entry in buckets["messaging_and_events"][first_event:]:
        entry["service"] = rel_service.get(entry["path"], prefix or label)
    return len(files)


def new_buckets() -> dict[str, list[dict[str, Any]]]:
    return {
        "endpoints": [],
        "data_models": [],
        "messaging_and_events": [],
        "scheduled_and_async_jobs": [],
        "config_properties": [],
        "security_boundaries": [],
        "business_rules_hints": [],
    }


def _source_label(location: str) -> str:
    name = Path(str(location).rstrip("/")).name
    return name.removesuffix(".git") or "application"


@contextmanager
def scan_roots(
    source_path: str | Path,
    ref: str | None = None,
    extra_excludes: Sequence[str] = (),
) -> Iterator[tuple[dict[str, Any], list[tuple[Path, str, str]]]]:
    """La topologie et les racines à lire : ``(racine, préfixe de chemin, nom de service)``.

    Les clones isolés restent ouverts le temps du ``with`` : un appelant peut y faire plusieurs passes.
    """
    topology = discover_project_topology(source_path, ref=ref, extra_excludes=extra_excludes)
    roots: list[tuple[Path, str, str]] = []
    with ExitStack() as stack:
        if topology["topology"] == "multi_microservices":
            for svc_desc in topology["source"].get("services", []):
                s_name = svc_desc["name"]
                desc = resolve_source(
                    svc_desc["source"]["location"],
                    ref=svc_desc["source"].get("branch") or svc_desc["source"].get("tag") or svc_desc["source"].get("commit"),
                    extra_excludes=extra_excludes,
                )
                cm = (
                    IsolatedWorkspace(desc, extra_excludes=extra_excludes)
                    if desc.kind == SourceKind.GIT_REMOTE
                    else nullcontext(Path(desc.resolved_root))
                )
                s_root = stack.enter_context(cm)
                assert s_root is not None
                roots.append((Path(s_root), s_name, s_name))
        else:
            desc = resolve_source(source_path, ref=ref, extra_excludes=extra_excludes)
            cm = (
                IsolatedWorkspace(desc, extra_excludes=extra_excludes)
                if desc.kind == SourceKind.GIT_REMOTE or ref is not None and desc.kind == SourceKind.GIT_LOCAL
                else nullcontext(Path(desc.resolved_root))
            )
            root = stack.enter_context(cm)
            assert root is not None
            roots.append((Path(root), "", _source_label(desc.location)))
        yield topology, roots


def resolve_messaging(buckets: dict[str, list[dict[str, Any]]], constants: Any = None) -> None:
    """Relie les envois et lectures non littéraux à la configuration de leur service.

    Les options C# (``IOptions<T>``) passent d'abord : leur section liée donne la clé de configuration.
    """
    events = buckets["messaging_and_events"]
    resolve_csharp_options(events, constants)
    events = [e for e in events if e.get("kind") != "cs_options_binding"]
    events += default_destinations(events)
    events = drop_other_binders(resolve_channels(events, [e for e in events if e.get("kind") == "kafka_config_value"]))
    events = buckets["messaging_and_events"] = prefer_base_profile(link_config_values(events))
    resolve_bridges(events)
    by_path = {e["path"]: e.get("service", "") for e in events}
    resolve_code_topics(events, lambda p: by_path.get(p, ""))


# Déclencheurs dont on suit les appels vers le code du dépôt.
CALL_TRACED_KINDS = frozenset(
    {"spring_http", "jaxrs_http", "aspnet_controller", "mcp_tool", "wcf_operation", "kafka_listener", "kafka_consumer",
     "scs_stream_listener", "spring_scheduled", "quartz_job", "dotnet_hosted_service", "aspnet_minimal_api", "python_http",
     "grpc_method", CONSUMER_KIND}
)
CALL_DEPTH = 2
MAX_CALLS = 6
JOB_ENTRY_METHODS = ("execute", "Execute", "executeInternal", "ExecuteAsync", "StartAsync")


def _ant_match(pattern: str, route: str) -> bool:
    """Motif Spring (`/a/*/b`, `/a/**`) contre une route extraite (`/a/{id}/b`)."""
    pat = pattern.rstrip("/") or "/"
    regex = "".join(
        ".*" if tok == "**" else "[^/]+" if tok == "*" else re.escape(tok)
        for tok in re.split(r"(\*\*|\*)", pat)
    )
    regex = regex.replace("/.*", "(?:/.*)?")
    concrete = re.sub(r"\{[^}]+\}", "x", route.rstrip("/") or "/")
    return re.fullmatch(regex, concrete) is not None


def apply_path_rules(buckets: dict[str, list[dict[str, Any]]], prefixes: Sequence[str]) -> None:
    """Rattache à chaque route HTTP sans règle de méthode la première règle de chemin qui la couvre."""
    rules = [b for b in buckets["security_boundaries"] if b.get("kind") == "path_rule"]
    if not rules:
        return

    def root_of(path: str) -> str:
        return max((p for p in prefixes if p and path.startswith(p + "/")), key=len, default="")

    for ep in buckets["endpoints"]:
        det = ep.get("details") or {}
        if ep.get("kind") not in ("spring_http", "jaxrs_http") or det.get("access"):
            continue
        for rule in rules:
            rd = rule["details"]
            if root_of(rule["path"]) != root_of(ep["path"]):
                continue
            if rd.get("http_method") and rd["http_method"] != det.get("method"):
                continue
            if any(_ant_match(pat, str(det.get("route") or "")) for pat in rd["paths"]):
                det["access"] = {
                    "scope": "config",
                    "rule": rd["rule"],
                    "roles": rd["roles"],
                    "anonymous": rd["anonymous"],
                    "evidence": {"path": rule["path"], "start_line": rule["start_line"], "end_line": rule["end_line"]},
                }
                break


def _handler_of(item: dict[str, Any]) -> dict[str, Any]:
    return (item.get("details") or {}).get("handler") or {}


_MEDIATOR_HANDLER_RE = re.compile(r"\bI(?:Request|Command|Query|Notification)Handler\s*<\s*(\w+)")
_MEDIATOR_SEND_RE = re.compile(r"\.\s*(?:Send|SendAsync|Publish)\s*(?:<[^()]*>)?\s*\(")


def _mediator_targets(graph: Any) -> tuple[dict[str, list[tuple[str, int]]], dict[tuple[str, str], list[tuple[str, int]]]]:
    """``mediator.Send(new CreateOrderCommand(…))`` va au ``Handle`` de cette commande.

    Le compilateur ne relie pas les deux : c'est le type de la commande qui choisit le traitement. Seul un type cité
    dans la méthode qui envoie, et traité par une seule classe du dépôt, est suivi.

    Le second résultat, ``{(émetteur, enveloppe): [(traitement, ligne)]}``, dit la commande qu'une enveloppe porte :
    ``new IdentifiedCommand<CreateOrderCommand, bool>(…)`` va au traitement de l'enveloppe, qui envoie la commande à son tour.
    """
    handlers: dict[str, set[str]] = {}
    for parsed in graph.files.values():
        for key, node in parsed.type_nodes:
            if parsed.ctx.lang != "csharp":
                continue
            base = next((c for c in node.children if c.type == "base_list"), None)
            for request in _MEDIATOR_HANDLER_RE.findall(_node_text(base, parsed.src)) if base is not None else []:
                if (target := graph.lookup_method(key, "Handle")) and target in graph.symbol_loc:
                    handlers.setdefault(request, set()).add(target)
    single = {request: next(iter(found)) for request, found in handlers.items() if len(found) == 1}
    out: dict[str, list[tuple[str, int]]] = {}
    wrapped: dict[tuple[str, str], list[tuple[str, int]]] = {}
    sends = {m.key: m.node.start_point[0] + 1 + body[: at.start()].count("\n") for parsed in graph.files.values() if single and parsed.ctx.lang == "csharp"
             for m in parsed.members if m.key in set(single.values()) and (at := _MEDIATOR_SEND_RE.search(body := _node_text(m.node, m.src)))}
    for parsed in graph.files.values() if single else ():
        for member in parsed.members if parsed.ctx.lang == "csharp" else ():
            body = _node_text(member.node, member.src)
            if not (sent := _MEDIATOR_SEND_RE.search(body)):
                continue
            line = member.node.start_point[0] + 1 + body[: sent.start()].count("\n")
            inside: set[str] = set()
            for wrapper, args in re.findall(r"\bnew\s+(?:\w+\.)*(\w+)\s*<([^<>()]+)>\s*\(", body):
                target = single.get(wrapper)
                if target in sends and target != member.key:
                    carried = [w for w in re.findall(r"\w+", args) if w in single and single[w] not in (target, member.key)]
                    inside |= set(carried)
                    wrapped.setdefault((member.key, target), []).extend((single[w], sends[target]) for w in carried)
            found = [(single[w], line) for w in dict.fromkeys(re.findall(r"\b[A-Z]\w+", body)) if w in single and single[w] != member.key and w not in inside]
            if found and member.key in graph.symbol_loc:
                out.setdefault(member.key, []).extend(found)
    return out, wrapped


# `interface VetRepository extends JpaRepository<Vet, Integer>`
JAVA_REPOSITORY_RE = re.compile(r"\binterface\s+(\w+)\s+extends\s+[^{]*?\b\w*Repository\s*<\s*(\w+)\s*,")


class _EntityUse:
    """Entités qu'une méthode lit ou écrit : contexte EF Core (``db.Orders``) ou dépôt Spring Data (``orders.save``).

    `findAll` ou `save` viennent du cadriciel : le graphe d'appels, limité au dépôt, ne les voit pas.
    """

    def __init__(self, graph: Any) -> None:
        self.graph = graph
        self.sets: dict[str, str] = {}
        for parsed in graph.files.values():
            if parsed.ctx.lang == "csharp" and b"DbSet<" in parsed.src:
                self.sets.update({prop: entity for entity, prop in
                                  re.findall(r"\bDbSet<\s*(\w+)\s*>\??\s+(\w+)", parsed.src.decode("utf-8", errors="replace"))})
        self.pattern = re.compile(r"\.\s*(" + "|".join(map(re.escape, sorted(self.sets))) + r")\b(?!\s*\()|\.\s*Set<\s*(\w+)\s*>") if self.sets else None
        self.repositories: dict[str, str] = {}
        for parsed in graph.files.values():
            if parsed.ctx.lang == "java" and b"Repository<" in parsed.src:
                self.repositories.update(JAVA_REPOSITORY_RE.findall(parsed.src.decode("utf-8", errors="replace")))
        self._fields: dict[str, dict[str, str]] = {}

    def of(self, item: dict[str, Any], starts: Sequence[str], reached: set[str]) -> list[str]:
        if self.pattern is None and not self.repositories:
            return []
        handler, out = _handler_of(item), []
        for key in [*starts, *sorted(reached - set(starts))]:
            if key not in self.graph.symbol_loc:
                continue
            out += self._in(key, key in starts, handler)
            # Un appel par interface : c'est l'implémentation qui touche la base.
            owner, _, method = key.partition("#")
            for sub in sorted(self.graph.subtypes.get(owner, ())):
                if f"{sub}#{method}" in self.graph.symbol_loc and f"{sub}#{method}" not in reached:
                    out += self._in(f"{sub}#{method}", False, handler)
        return list(dict.fromkeys(out))

    def _in(self, key: str, is_start: bool, handler: dict[str, Any]) -> list[str]:
        path, start, end, _kind = self.graph.symbol_loc[key]
        if is_start and "from" in handler:
            start, end = handler["from"], handler["to"]
        parsed = self.graph.files[path]
        if parsed.ctx.lang == "java":
            return self._spring_data(path, parsed, start, end)
        # `order.Orders` d'une classe quelconque n'est pas un accès : le fichier doit manier un contexte.
        if self.pattern is None or parsed.ctx.lang != "csharp" or not re.search(rb"Context\b", parsed.src):
            return []
        body = "\n".join(parsed.src.decode("utf-8", errors="replace").splitlines()[start - 1:end])
        return [self.sets.get(prop) or generic for prop, generic in self.pattern.findall(body)]

    def _spring_data(self, path: str, parsed: Any, start: int, end: int) -> list[str]:
        if not self.repositories:
            return []
        text = parsed.src.decode("utf-8", errors="replace")
        if path not in self._fields:
            self._fields[path] = {name: self.repositories[kind] for kind, name in
                                  re.findall(r"\b(\w+)\s+(\w+)\s*[;,)=]", text) if kind in self.repositories}
        fields = self._fields[path]
        body = "\n".join(text.splitlines()[start - 1:end])
        return [fields[name] for name in re.findall(r"(?<![\w.])(?:this\s*\.\s*)?(\w+)\s*(?:\.|::)\s*\w+", body) if name in fields]


def link_entry_calls(buckets: dict[str, list[dict[str, Any]]], graph: Any) -> None:
    """Ce qu'un déclencheur appelle dans le dépôt, sur deux niveaux, avec le graphe de `commit_impact`.

    Un cas d'usage écrit « traitement par `XController.create` (à détailler) » ne dit rien du métier ;
    le service appelé, cité `fichier:ligne`, en est le premier fait.
    """
    # Dans l'ordre des lignes de l'appelant : le flux se lit comme le code.
    by_source: dict[str, list[tuple[int, str]]] = {}
    sites: dict[str, list[tuple[str, int, str]]] = {}
    for target, edges in graph.reverse.items():
        for edge in edges:
            if edge.kind == "call":
                by_source.setdefault(edge.source, []).append((edge.line, target))
                sites.setdefault(edge.source, []).append((edge.file, edge.line, target))
    direct, wrapped = _mediator_targets(graph)
    envelopes = {key for _source, key in wrapped}
    for source, targets in direct.items():
        if source in envelopes:  # l'enveloppe envoie ce qu'on lui confie, pas les commandes qu'elle cite
            continue
        by_source.setdefault(source, []).extend((ln, t) for t, ln in targets)
        sites.setdefault(source, []).extend((graph.symbol_loc[source][0], ln, t) for t, ln in targets)
    forward = {src: list(dict.fromkeys(t for _ln, t in sorted(pairs))) for src, pairs in by_source.items()}
    spans_by_path = {path: [sp for sp in parsed.spans if sp.kind == "method"] for path, parsed in graph.files.items()}
    type_spans = {path: [sp for sp in parsed.spans if sp.kind == "type"] for path, parsed in graph.files.items()}

    def entry_keys(item: dict[str, Any]) -> list[str]:
        path, line = str(item.get("path")), int(item.get("start_line") or 0)
        if handler := _handler_of(item):
            # `MapGet("/x", GetX)` : c'est `GetX` qui répond, pas la méthode qui enregistre les routes.
            if handler.get("line"):
                return [sp.key for sp in innermost_spans(spans_by_path.get(path, []), int(handler["line"]))]
            if symbol := handler.get("symbol"):
                owner, _, name = symbol.rpartition(".")
                found = [k for t in graph.by_simple.get(owner, []) if (k := f"{t}#{name}") in graph.symbol_loc]
                return found if len(found) == 1 else []
            line = int(handler["from"])
        keys = [sp.key for sp in innermost_spans(spans_by_path.get(path, []), line)]
        if item.get("kind") == "wcf_operation":
            # Le contrat est une interface : ce sont ses implémentations qui appellent quelque chose.
            iface = keys[0].split("#", 1)[0] if keys else None
            op = (item.get("details") or {}).get("operation")
            keys = [f"{sub}#{op}" for sub in sorted(graph.subtypes.get(iface or "", ()))] if iface and op else []
        elif not keys:
            for sp in innermost_spans(type_spans.get(path, []), line):
                keys += [f"{sp.key}#{m}" for m in JOB_ENTRY_METHODS if f"{sp.key}#{m}" in graph.symbol_loc]
        return keys

    def own_targets(item: dict[str, Any], key: str) -> list[str]:
        """Appels du seul point d'entrée : deux surcharges partagent leur clé, pas leurs lignes."""
        path, line = item.get("path"), int(item.get("start_line") or 0)
        handler = _handler_of(item)
        if "from" in handler:  # fonction anonyme : seulement ses propres lignes
            return list(dict.fromkeys(t for f, ln, t in sorted(sites.get(key, []), key=lambda s: s[1])
                                      if f == path and handler["from"] <= ln <= handler["to"]))
        line = int(handler.get("line") or line)
        same = [sp for sp in spans_by_path.get(str(path), []) if sp.key == key]
        here = [sp for sp in innermost_spans(same, line)]
        if len(same) < 2 or not here:
            return forward.get(key, [])
        return list(dict.fromkeys(t for f, ln, t in sorted(sites.get(key, []), key=lambda s: s[1])
                                  if f == path and any(sp.start <= ln <= sp.end for sp in here)))

    def short(key: str) -> str:
        owner, _, name = key.partition("#")
        return f"{owner.rsplit('.', 1)[-1]}.{name}"

    def carried_by(source: str, key: str) -> list[str]:
        """Appels de ``key`` quand ``source`` lui confie une commande : celle-ci prend sa place, à la ligne où l'enveloppe l'envoie."""
        pairs = [*by_source.get(key, []), *((ln, t) for t, ln in wrapped[source, key])]
        return list(dict.fromkeys(t for _ln, t in sorted(pairs)))

    def in_order(calls: list[dict[str, Any]], roots: Sequence[str]) -> list[dict[str, Any]]:
        """L'ordre d'exécution lu dans le code : les appels d'une méthode suivent l'appel qui y entre."""
        children: dict[str, list[dict[str, Any]]] = {}
        for c in calls:
            children.setdefault(c["from"], []).append(c)
        out: list[dict[str, Any]] = []
        stack = [c for r in reversed(list(dict.fromkeys(roots))) for c in reversed(children.pop(r, []))]
        while stack:
            c = stack.pop()
            out.append(c)
            stack += reversed(children.pop(c["symbol"], []))
        return [*out, *(c for c in calls if c not in out)]

    data = _EntityUse(graph)

    items = [it for bucket in ("endpoints", "messaging_and_events", "scheduled_and_async_jobs")
             for it in buckets[bucket] if it.get("kind") in CALL_TRACED_KINDS]
    for item in items:
        starts = entry_keys(item)
        seen = set(starts)
        frontier = list(starts)
        calls: list[dict[str, Any]] = []
        entered: dict[str, str] = {}  # méthode -> celle qui l'appelle
        through = any(source in seen for source, _key in wrapped)  # une enveloppe est un relais : elle ne compte pas comme un niveau
        for depth in range(CALL_DEPTH + through):
            nxt: list[str] = []
            for key in frontier:
                if not depth:
                    targets = own_targets(item, key)
                else:
                    targets = carried_by(entered[key], key) if (entered.get(key, ""), key) in wrapped else forward.get(key, [])
                for target in targets:
                    if target in seen or target.endswith("#" + CONSTRUCTOR) or target not in graph.symbol_loc:
                        continue
                    seen.add(target)
                    nxt.append(target)
                    entered[target] = key
                    t_path, t_start, _t_end, _kind = graph.symbol_loc[target]
                    calls.append({"symbol": short(target), "path": t_path, "line": t_start, "from": short(key)})
            frontier = nxt
        if calls:
            item.setdefault("details", {})["calls"] = in_order(calls[:MAX_CALLS + 3 * through], [short(k) for k in starts])
        if used := data.of(item, starts, seen):
            item.setdefault("details", {})["entities"] = used


MAX_TRANSITIONS = 15


def link_state_transitions(buckets: dict[str, list[dict[str, Any]]], graph: Any) -> None:
    """Transitions d'une énumération d'états, lues méthode par méthode, sans en inventer.

    Une méthode qui compare l'état à `A` puis l'affecte à `B` donne `A --> B` ; une affectation dans
    un constructeur ou une méthode de création sans comparaison donne l'état initial. Une affectation
    sans état d'origine lisible est seulement relevée (`assigned`) : elle ne devient pas une flèche.
    """
    enums = [h for h in buckets["business_rules_hints"] if h.get("kind") == "state_enum" and (h.get("details") or {}).get("values")]
    if not enums:
        return
    members = [(m, parsed.ctx.path, m.src[m.node.start_byte : m.node.end_byte].decode("utf-8", errors="replace"))
               for parsed in graph.files.values() for m in parsed.members]
    for hint in enums:
        name = str(hint["symbol"])
        values = set(hint["details"]["values"])
        esc = re.escape(name)
        # Seule une affectation d'un champ d'état compte : `x = E.A` dans une variable locale ou un
        # `return` de correspondance n'est pas un changement d'état.
        assign_re = re.compile(
            rf"(?:\bset\w*(?:status|state|etat|statut)\s*\(|\b\w*(?:status|state|etat|statut)\w*\s*=(?!=))\s*{esc}\.(\w+)",
            re.IGNORECASE,
        )
        guard_re = re.compile(
            rf"(?:==|!=|\bequals\s*\(|\bcase\b|\bis\b)\s*\(?\s*{esc}\.(\w+)|{esc}\.(\w+)\s*(?:==|!=|\.\s*equals\b)"
        )
        transitions: list[dict[str, Any]] = []
        assigned: dict[str, str] = {}
        for member, path, body in members:
            if name not in body:
                continue
            base_line = member.node.start_point[0] + 1
            targets = [(m.group(1), base_line + body[: m.start()].count("\n")) for m in assign_re.finditer(body)
                       if m.group(1) in values]
            if not targets:
                continue
            # Une méthode qui teste ou affecte beaucoup de valeurs est une correspondance (switch,
            # conversion), pas une transition : elle produirait toutes les paires.
            if len({t for t, _ln in targets}) > 1:
                continue
            first_assign = min(m.start() for m in assign_re.finditer(body) if m.group(1) in values)
            guards = {g for m in guard_re.finditer(body) if m.start() < first_assign for g in m.groups() if g in values}
            if len(guards) > 2:
                continue
            method = member.key.rsplit(".", 1)[-1].replace("#", ".")
            simple = member.key.rsplit("#", 1)[-1]
            for target, line in targets:
                assigned.setdefault(target, f"{path}:{line}")
                sources = sorted(guards - {target})
                if not sources and (simple == CONSTRUCTOR or re.match(r"(?i)(create|new|init|open|register|submit)", simple)):
                    sources = ["[*]"]
                for src in sources:
                    if len(transitions) < MAX_TRANSITIONS and not any(
                        t["from"] == src and t["to"] == target for t in transitions
                    ):
                        transitions.append({"from": src, "to": target, "by": method, "path": path, "line": line})
        if assigned:
            hint["details"]["assigned"] = assigned
        if transitions:
            hint["details"]["transitions"] = transitions


def extract_specification_surfaces(
    source_path: str | Path,
    ref: str | None = None,
    extra_excludes: Sequence[str] = (),
    max_items_per_category: int = 200,
) -> dict[str, Any]:
    """Extrait endpoints, modèles de données, messaging, jobs, sécurité, config et règles métier."""
    buckets = new_buckets()
    files_scanned = 0
    code_files: list[tuple[str, bytes]] = []

    def keep_code(f: Path, _rel: str, rel_prefixed: str, _service: str) -> None:
        if f.suffix.lower() in (".java", ".cs", ".py") and "/src/test/" not in f"/{rel_prefixed}":
            code_files.append((rel_prefixed, f.read_bytes()))

    with scan_roots(source_path, ref=ref, extra_excludes=extra_excludes) as (topology, roots):
        for root, prefix, label in roots:
            files_scanned += _scan_root(root, prefix, extra_excludes, buckets, label=label, on_file=keep_code)
        prefixes = [prefix for _root, prefix, _label in roots]
    buckets["endpoints"] += extract_jaxrs_endpoints(code_files, prefixes, java_method_meta)
    resolve_messaging(buckets)
    apply_path_rules(buckets, prefixes)
    if code_files:
        _link_code(buckets, code_files)

    cap = max(1, max_items_per_category)
    counts: dict[str, int] = {}
    truncated: dict[str, bool] = {}
    surfaces: dict[str, list[dict[str, Any]]] = {}
    for k, items in buckets.items():
        # Dédoublonnage conservant l'ordre
        seen: set[tuple[Any, ...]] = set()
        unique: list[dict[str, Any]] = []
        for it in items:
            sig = (it.get("kind"), it.get("symbol"), it.get("path"), it.get("start_line"), str(it.get("details")))
            if sig not in seen:
                seen.add(sig)
                unique.append(it)
        counts[k] = len(unique)
        truncated[k] = len(unique) > cap
        surfaces[k] = unique[:cap]

    boilerplate_models_count = 0
    for it in surfaces.get("data_models") or []:
        sym = str(it.get("symbol") or "")
        path_str = str(it.get("path") or "")
        det = it.setdefault("details", {})
        if isinstance(det, dict):
            det["canonical_stem"] = normalize_concept_stem(sym)
            is_bp = is_framework_boilerplate(sym, path=path_str)
            det["is_boilerplate"] = is_bp
            if is_bp:
                boilerplate_models_count += 1

    return {
        "topology": topology["topology"],
        "source": topology["source"],
        "files_scanned": files_scanned,
        "counts": counts,
        "truncated": truncated,
        "boilerplate_models_count": boilerplate_models_count,
        "surfaces": surfaces,
    }
