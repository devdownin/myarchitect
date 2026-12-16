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

from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.models import SourceKind
from myarchitec.common.redaction import redact_text
from myarchitec.common.workspace import IsolatedWorkspace, resolve_source

from .kafka_polyglot import (
    extract_csharp_kafka,
    extract_csharp_options_bindings,
    extract_python_kafka,
    extract_typescript_kafka,
    resolve_csharp_options,
)
from .kafka_topics import (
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
    listener_group,
    listener_group_constant,
    listener_message_type,
    is_application_config,
    resolve_code_topics,
)
from .topology import discover_project_topology

JAVA_LANGUAGE = Language(ts_java.language())
CSHARP_LANGUAGE = Language(ts_csharp.language())

SPRING_MAPPING_RE = re.compile(
    r"@(Request|Get|Post|Put|Delete|Patch)Mapping(?:\s*\(([^)]*)\))?"
)
MCP_TOOL_RE = re.compile(r"@McpTool\s*\((.*?)\)", re.DOTALL)
CONFIG_PROPS_RE = re.compile(r'@ConfigurationProperties\s*\(\s*(?:prefix\s*=\s*)?"([^"]+)"')
VALUE_PROP_RE = re.compile(r'@Value\s*\(\s*"\$\{([^}:]+)')

CS_MINIMAL_API_RE = re.compile(
    r"""\bMap(Get|Post|Put|Delete|Patch)\s*\(\s*"([^"]+)\""""
)
CS_CLASS_ROUTE_RE = re.compile(r'\b(?:RoutePrefix|Route)\s*\(\s*@?"([^"]*)"')
CS_ROUTE_ATTR_RE = re.compile(r'\bRoute\s*\(\s*@?"([^"]*)"')
CS_HTTP_VERB_RE = re.compile(r"""\bHttp(Get|Post|Put|Delete|Patch)\b(?:\s*\(\s*@?"([^"]*)")?""")
CS_SERVICE_CONTRACT_RE = re.compile(r"\bServiceContract(?:Attribute)?\b")
CS_OPERATION_CONTRACT_RE = re.compile(r"\bOperationContract(?:Attribute)?\b")
CS_QUARTZ_JOB_RE = re.compile(r"\b(?:Quartz\.)?IJob\b")
JAVA_QUARTZ_BASE_RE = re.compile(r"\bextends\s+QuartzJobBean\b|\bimplements\b[^{]*\b(?:org\.quartz\.)?Job\b")
PY_ROUTE_RE = re.compile(
    r"""^\s*@(?:app|router)\.(get|post|put|delete|patch)\s*\(\s*["']([^"']+)["']""",
    re.MULTILINE,
)
TS_ROUTE_RE = re.compile(r"""<Route\b[^>]*\bpath\s*=\s*["']([^"']+)["']""")
TS_OBJ_ROUTE_RE = re.compile(r"""\bpath\s*:\s*["'](/[-a-zA-Z0-9_/:*?.]+)["']""")
TS_API_CALL_RE = re.compile(
    r"""\b(?:axios|api)\.(get|post|put|delete|patch)\s*(?:<[^>]+>)?\s*\(\s*[`"']([^`"']+)[`"']"""
)
SQL_CREATE_TABLE_RE = re.compile(
    r"""CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`"'\[]?([A-Za-z_][A-Za-z0-9_.]*)[`"'\]]?""",
    re.IGNORECASE,
)
KAFKA_TOPIC_ANN_RE = re.compile(r"""@KafkaListener\s*\(([^)]+)\)""", re.DOTALL)
SCHEDULED_RE = re.compile(r"""@(Scheduled|Async)\s*(?:\(([^)]*)\))?""")
CONST_LIMIT_RE = re.compile(
    r"""\b((?:MAX|MIN|DEFAULT|HARD_MAX|LIMIT|TIMEOUT|RETENTION)_[A-Z0-9_]+)\s*=\s*([^;,\n]{1,40})"""
)


def _node_text(node: Node, raw: bytes) -> str:
    return raw[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _walk(node: Node):
    yield node
    for ch in node.children:
        yield from _walk(ch)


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
    m = re.search(r"""(?:value|path)\s*=\s*["']([^"']*)["']""", arg_text)
    if m:
        return m.group(1)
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
                and any(k in sym for k in ("Status", "State", "Mode", "Outcome", "Phase", "Level", "Severity", "Direction"))
            ):
                buckets["business_rules_hints"].append(
                    {
                        "kind": "state_enum",
                        "symbol": sym,
                        "path": rel,
                        "start_line": s_line,
                        "end_line": min(e_line, s_line + 15),
                        "details": {"type": "enum"},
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
                if body is not None:
                    for member in body.children:
                        if member.type != "method_declaration":
                            continue
                        m_name_node = member.child_by_field_name("name")
                        m_sym = f"{sym}.{_node_text(m_name_node, raw)}" if m_name_node else sym
                        m_mods_node = next((c for c in member.children if c.type == "modifiers"), None)
                        m_mods = _node_text(m_mods_node, raw) if m_mods_node else ""
                        ms = member.start_point[0] + 1
                        me = member.end_point[0] + 1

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
                                        },
                                    }
                                )

                        mmcp = MCP_TOOL_RE.search(m_mods)
                        if mmcp:
                            tname_m = re.search(r"""name\s*=\s*"([^"]+)\"""", mmcp.group(1))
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
                                    },
                                }
                            )

                        m_kafka = KAFKA_TOPIC_ANN_RE.search(m_mods)
                        if m_kafka:
                            buckets["messaging_and_events"].append(
                                {
                                    "kind": "kafka_listener",
                                    "symbol": m_sym,
                                    "path": rel,
                                    "start_line": ms,
                                    "end_line": min(me, ms + 5),
                                    "details": {
                                        "annotation": redact_text(m_kafka.group(1)).text[:120],
                                        # Lu sur l'annotation entière : la coupe à 120 caractères le perdrait.
                                        **(
                                            {"group_id": g}
                                            if (g := listener_group(m_kafka.group(1)))
                                            else {}
                                        ),
                                        **(
                                            {"group_constant": gc}
                                            if (gc := listener_group_constant(m_kafka.group(1)))
                                            else {}
                                        ),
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
        buckets["messaging_and_events"].extend(extract_java_producer_topics(text, path.stem, rel))
        buckets["messaging_and_events"].extend(extract_java_consumer_topics(text, path.stem, rel))
        buckets["messaging_and_events"].extend(extract_java_consumer_groups(text, path.stem, rel))
        if "@Bean" in text:
            buckets["messaging_and_events"].extend(extract_function_beans(text, path.stem, rel))
        buckets["messaging_and_events"].extend(extract_legacy_bindings(text, path.stem, rel))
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
        for m_lim in CONST_LIMIT_RE.finditer(text):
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


def _extract_csharp_file(path: Path, rel: str, parser: Parser, buckets: dict[str, list[dict[str, Any]]]) -> None:
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig", errors="replace")
    tree = parser.parse(raw)
    is_test = any(k in rel.lower() for k in ("/tests/", ".tests/", "test.cs", "tests.cs"))
    if is_test:
        return

    for node in _walk(tree.root_node):
        if node.type == "class_declaration":
            name_node = node.child_by_field_name("name")
            sym = _node_text(name_node, raw) if name_node else path.stem
            s_line = node.start_point[0] + 1
            e_line = node.end_point[0] + 1
            lines_list = text.splitlines()
            head_txt = "\n".join(lines_list[max(0, s_line - 6) : min(len(lines_list), s_line + 10)])

            if "DbContext" in _node_text(node, raw)[:300] or "DbSet<" in _node_text(node, raw):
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
            if "IHostedService" in head_txt or "BackgroundService" in head_txt:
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
            if "[Authorize" in head_txt or "AddJwtBearer" in text or "AuthorizationPolicy" in text:
                buckets["security_boundaries"].append(
                    {
                        "kind": "dotnet_auth",
                        "symbol": sym,
                        "path": rel,
                        "start_line": s_line,
                        "end_line": min(e_line, s_line + 10),
                        "details": {"authorize": "[Authorize" in head_txt},
                    }
                )

            class_attrs = _cs_attributes(node, raw)
            base_list = next((c for c in node.children if c.type == "base_list"), None)
            bases = _node_text(base_list, raw) if base_list is not None else ""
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

            for member in _cs_members(node):
                m_name = member.child_by_field_name("name")
                name = _node_text(m_name, raw) if m_name else sym
                msym = f"{sym}.{name}"
                ms = member.start_point[0] + 1
                # Les attributs du membre lui-même : une fenêtre de lignes autour de la méthode
                # attrapait ceux de la méthode voisine.
                m_attrs = _cs_attributes(member, raw)
                verbs = [(v.upper(), path) for v, path in CS_HTTP_VERB_RE.findall(m_attrs)]
                m_route = CS_ROUTE_ATTR_RE.search(m_attrs)
                if not verbs and m_route:
                    prefix_verb = re.match(r"(Get|Post|Put|Delete|Patch)", name)
                    verbs = [(prefix_verb.group(1).upper() if prefix_verb else "ANY", "")]
                for verb, sub_path in verbs:
                    sub_path = sub_path or (m_route.group(1) if m_route else "")
                    if sub_path.startswith(("~/", "/")):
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
                            "details": {"method": verb, "route": route},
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
                        "details": {"method": "SOAP", "route": f"{contract}/{op}", "contract": contract, "operation": op},
                    }
                )

    for m_min in CS_MINIMAL_API_RE.finditer(text):
        ln = text[: m_min.start()].count("\n") + 1
        buckets["endpoints"].append(
            {
                "kind": "aspnet_minimal_api",
                "symbol": f"Map{m_min.group(1)}",
                "path": rel,
                "start_line": ln,
                "end_line": ln,
                "details": {"method": m_min.group(1).upper(), "route": m_min.group(2)},
            }
        )
    if "IConsumer<" in text or "Confluent.Kafka" in text:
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
    buckets["messaging_and_events"].extend(extract_csharp_options_bindings(text, path.stem, rel))


def _extract_python_file(path: Path, rel: str, buckets: dict[str, list[dict[str, Any]]]) -> None:
    if "/tests/" in f"/{rel}" or path.name.startswith("test_"):
        return
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    for m in PY_ROUTE_RE.finditer(text):
        ln = text[: m.start()].count("\n") + 1
        buckets["endpoints"].append(
            {
                "kind": "python_http",
                "symbol": path.stem,
                "path": rel,
                "start_line": ln,
                "end_line": min(ln + 3, len(text.splitlines())),
                "details": {"method": m.group(1).upper(), "route": m.group(2)},
            }
        )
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
            buckets["messaging_and_events"].extend(extract_function_definitions(text, rel, properties=True))
            return
        buckets["messaging_and_events"].extend(extract_yaml_topics(text, rel))
        buckets["messaging_and_events"].extend(extract_yaml_groups(text, rel))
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
    first_event = len(buckets["messaging_and_events"])
    rel_service: dict[str, str] = {}
    for f in files:
        rel = f.relative_to(root).as_posix()
        rel_prefixed = f"{prefix}/{rel}" if prefix else rel
        rel_service[rel_prefixed] = service_of[rel]
        ext = f.suffix.lower()
        if ext == ".java":
            _extract_java_file(f, rel_prefixed, java_parser, buckets)
        elif ext == ".cs":
            _extract_csharp_file(f, rel_prefixed, cs_parser, buckets)
        elif ext == ".py":
            _extract_python_file(f, rel_prefixed, buckets)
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
        if on_file is not None:
            on_file(f, rel, rel_prefixed, rel_service[rel_prefixed])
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
                if desc.kind == SourceKind.GIT_REMOTE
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
    events = buckets["messaging_and_events"] = [e for e in events if e.get("kind") != "cs_options_binding"]
    by_path = {e["path"]: e.get("service", "") for e in events}
    resolve_code_topics(events, lambda p: by_path.get(p, ""))


def extract_specification_surfaces(
    source_path: str | Path,
    ref: str | None = None,
    extra_excludes: Sequence[str] = (),
    max_items_per_category: int = 200,
) -> dict[str, Any]:
    """Extrait endpoints, modèles de données, messaging, jobs, sécurité, config et règles métier."""
    buckets = new_buckets()
    files_scanned = 0
    with scan_roots(source_path, ref=ref, extra_excludes=extra_excludes) as (topology, roots):
        for root, prefix, label in roots:
            files_scanned += _scan_root(root, prefix, extra_excludes, buckets, label=label)
    resolve_messaging(buckets)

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

    return {
        "topology": topology["topology"],
        "source": topology["source"],
        "files_scanned": files_scanned,
        "counts": counts,
        "truncated": truncated,
        "surfaces": surfaces,
    }
