"""Extraction factuelle de diagrammes de séquence de flux critiques (Java & C#) via `tree-sitter`."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import re
from typing import Any

from tree_sitter import Language, Node, Parser
import tree_sitter_c_sharp as ts_csharp
import tree_sitter_java as ts_java

from myarchitec.common.exclusions import iter_audit_files

from .db_access import is_test_path

JAVA_LANGUAGE = Language(ts_java.language())
CSHARP_LANGUAGE = Language(ts_csharp.language())

SINK_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("BDD / Repository", re.compile(r"(?:Repository|Repo|Dao|EntityManager|JdbcTemplate|DbContext)$", re.I)),
    ("Broker / Messaging", re.compile(r"(?:KafkaTemplate|KafkaProducer|RabbitTemplate|IProducer|IPublishEndpoint)$", re.I)),
    ("Service HTTP externe", re.compile(r"(?:RestTemplate|WebClient|RestClient|HttpClient|FeignClient|Client)$", re.I)),
]


def _txt(node: Node | None, src: bytes) -> str:
    if node is None:
        return ""
    return src[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _walk(node: Node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        if current.child_count:
            stack.extend(reversed(current.children))


def _classify_sink(type_name: str, receiver_name: str) -> str | None:
    for label, pat in SINK_PATTERNS:
        if pat.search(type_name) or pat.search(receiver_name):
            return f"{label} ({type_name or receiver_name})"
    return None


def _index_classes(files: list[Path]) -> dict[str, dict[str, Any]]:
    """Indexe les classes Java et C# (annotations, champs typés, méthodes et appels sortants)."""
    java_parser = Parser(JAVA_LANGUAGE)
    cs_parser = Parser(CSHARP_LANGUAGE)
    classes: dict[str, dict[str, Any]] = {}

    for path in files:
        suffix = path.suffix.lower()
        if suffix not in (".java", ".cs"):
            continue
        raw = path.read_bytes()
        tree = (java_parser if suffix == ".java" else cs_parser).parse(raw)

        for node in _walk(tree.root_node):
            if node.type != "class_declaration":
                continue
            cls_name = _txt(node.child_by_field_name("name"), raw)
            if not cls_name:
                continue

            if suffix == ".java":
                mods = next((c for c in node.children if c.type == "modifiers"), None)
                cls_header = _txt(mods, raw)
            else:
                attrs = [c for c in node.children if c.type == "attribute_list"]
                cls_header = " ".join(_txt(a, raw) for a in attrs) + " " + _txt(node, raw)[:200]

            is_entry = bool(
                re.search(
                    r"@(?:RestController|Controller)\b|\[ApiController\]|\bControllerBase\b",
                    cls_header,
                )
            )

            fields: dict[str, str] = {}
            methods: list[dict[str, Any]] = []
            body = node.child_by_field_name("body")
            if body is not None:
                for member in body.children:
                    if member.type == "field_declaration":
                        if suffix == ".java":
                            t_node = member.child_by_field_name("type")
                            ftype = _txt(t_node, raw).split("<")[0].strip()
                            for sub in _walk(member):
                                if sub.type == "variable_declarator":
                                    fname = _txt(sub.child_by_field_name("name"), raw)
                                    if fname and ftype:
                                        fields[fname] = ftype
                        else:
                            for sub in _walk(member):
                                if sub.type == "variable_declaration":
                                    t_node = sub.child_by_field_name("type")
                                    ftype = _txt(t_node, raw).split("<")[0].strip()
                                    for dec in sub.children:
                                        if dec.type == "variable_declarator":
                                            fname = _txt(dec.child_by_field_name("name"), raw)
                                            if fname and ftype:
                                                fields[fname] = ftype
                    elif member.type == "constructor_declaration":
                        params = member.child_by_field_name("parameters")
                        if params:
                            for pnode in _walk(params):
                                if pnode.type in ("formal_parameter", "parameter"):
                                    ptype = _txt(pnode.child_by_field_name("type"), raw).split("<")[0].strip()
                                    pname = _txt(pnode.child_by_field_name("name"), raw)
                                    if pname and ptype:
                                        fields[pname] = ptype

                for member in body.children:
                    if member.type != "method_declaration":
                        continue
                    mname = _txt(member.child_by_field_name("name"), raw)
                    mline = member.start_point[0] + 1
                    m_mods = _txt(next((c for c in member.children if c.type in ("modifiers", "attribute_list")), None), raw)
                    if suffix == ".cs":
                        attrs = [c for c in member.children if c.type == "attribute_list"]
                        m_mods = " ".join(_txt(a, raw) for a in attrs)

                    is_handler = is_entry or bool(
                        re.search(
                            r"@(?:GetMapping|PostMapping|PutMapping|DeleteMapping|PatchMapping|RequestMapping|KafkaListener|RabbitListener|Scheduled)|\[Http(?:Get|Post|Put|Delete)",
                            m_mods,
                        )
                    )

                    calls: list[tuple[str, str]] = []
                    m_body = member.child_by_field_name("body")
                    if m_body is not None:
                        for sub in _walk(m_body):
                            if suffix == ".java" and sub.type == "method_invocation":
                                obj_node = sub.child_by_field_name("object")
                                obj = _txt(obj_node, raw) if obj_node is not None else "this"
                                if obj.startswith("this."):
                                    obj = obj[5:]
                                fn = _txt(sub.child_by_field_name("name"), raw)
                                if obj and fn:
                                    calls.append((obj, fn))
                            elif suffix == ".cs" and sub.type == "invocation_expression":
                                fn_expr = sub.child_by_field_name("function")
                                if fn_expr and fn_expr.type == "member_access_expression":
                                    obj = _txt(fn_expr.child_by_field_name("expression"), raw)
                                    if obj.startswith("this."):
                                        obj = obj[5:]
                                    fn = _txt(fn_expr.child_by_field_name("name"), raw)
                                    if obj and fn:
                                        calls.append((obj, fn))
                                elif fn_expr and fn_expr.type == "identifier_name":
                                    fn = _txt(fn_expr, raw)
                                    if fn:
                                        calls.append(("this", fn))

                    methods.append(
                        {
                            "name": mname,
                            "line": mline,
                            "is_handler": is_handler,
                            "calls": calls,
                        }
                    )

            classes[cls_name] = {
                "name": cls_name,
                "path": path.as_posix(),
                "is_entry": is_entry,
                "fields": fields,
                "methods": methods,
            }

    return classes


MAX_PARTICIPANTS = 7  # au-delà, une figure imprimée ne se lit plus
MAX_STEPS = 14


def _richness(flow: dict[str, Any]) -> tuple[bool, int, int, str]:
    """Ordre de choix : lisible d'abord, puis le plus de participants, puis le plus d'étapes."""
    people, steps = len(flow["participants"]), len(flow["steps"])
    return people > MAX_PARTICIPANTS or steps > MAX_STEPS, -people, -steps, flow["entry_symbol"]


def extract_critical_sequences(
    root_path: Path,
    extra_excludes: Sequence[str] = (),
    max_flows: int = 3,
) -> list[dict[str, Any]]:
    """Les `max_flows` flux qui traversent le plus de participants, un par point d'entrée, et qui restent lisibles."""
    files = [f for f in iter_audit_files(root_path, extra_excludes=extra_excludes) if not is_test_path(f.relative_to(root_path).as_posix())]
    classes = _index_classes(files)
    flows: list[dict[str, Any]] = []

    def _safe_alias(label: str) -> str:
        return re.sub(r"[^A-Za-z0-9_]", "_", label)

    for cls_name in sorted(classes.keys()):
        cls_info = classes[cls_name]
        for method in cls_info["methods"]:
            if not method["is_handler"]:
                continue
            calls: list[tuple[str, str]] = method["calls"]
            if not calls:
                continue

            steps: list[dict[str, str]] = [
                {"from": "Client", "to": cls_name, "label": f"{method['name']}()"}
            ]
            participants: list[str] = ["Client", cls_name]

            def _add_step(src_p: str, dst_p: str, lbl: str) -> None:
                if dst_p not in participants:
                    participants.append(dst_p)
                step = {"from": src_p, "to": dst_p, "label": lbl}
                if step not in steps:
                    steps.append(step)

            def _expand_service_calls(
                service_name: str,
                method_name: str,
                depth: int = 0,
                visited: set[tuple[str, str]] | None = None,
            ) -> None:
                if depth > 2 or service_name not in classes:
                    return
                seen = visited if visited is not None else set()
                if (service_name, method_name) in seen:
                    return
                seen.add((service_name, method_name))

                svc = classes[service_name]
                svc_method = next((m for m in svc["methods"] if m["name"] == method_name), None)
                if not svc_method:
                    return
                for sub_recv, sub_fn in svc_method["calls"]:
                    if sub_recv == "this":
                        _expand_service_calls(service_name, sub_fn, depth=depth + 1, visited=seen)
                        continue
                    sub_type = svc["fields"].get(sub_recv, "")
                    sub_sink = _classify_sink(sub_type, sub_recv)
                    if sub_sink:
                        _add_step(service_name, sub_sink, f"{sub_fn}()")
                    elif sub_type in classes and sub_type != cls_name:
                        _add_step(service_name, sub_type, f"{sub_fn}()")
                        _expand_service_calls(sub_type, sub_fn, depth=depth + 1, visited=seen)

            for receiver, called_fn in calls:
                if receiver == "this":
                    continue
                target_type = cls_info["fields"].get(receiver, "")
                sink_label = _classify_sink(target_type, receiver)
                if sink_label:
                    _add_step(cls_name, sink_label, f"{called_fn}()")
                elif target_type in classes:
                    _add_step(cls_name, target_type, f"{called_fn}()")
                    _expand_service_calls(target_type, called_fn)

            if len(steps) <= 1:
                continue

            mmd_lines = ["sequenceDiagram"]
            for p in participants:
                mmd_lines.append(f'    participant {_safe_alias(p)} as "{p}"')
            for st in steps:
                mmd_lines.append(
                    f"    {_safe_alias(st['from'])}->>{_safe_alias(st['to'])}: {st['label']}"
                )

            rel_path = Path(cls_info["path"]).relative_to(root_path).as_posix()
            slug = re.sub(r"[^a-z0-9]+", "-", f"{cls_name}-{method['name']}".lower()).strip("-")
            flows.append(
                {
                    "slug": slug,
                    "entry_symbol": f"{cls_name}.{method['name']}",
                    "entry_path": rel_path,
                    "entry_line": method["line"],
                    "participants": participants,
                    "steps": steps,
                    "mermaid": "\n".join(mmd_lines) + "\n",
                }
            )
    best: dict[str, dict[str, Any]] = {}
    for flow in sorted(flows, key=_richness):
        best.setdefault(flow["entry_symbol"].split(".")[0], flow)
    return sorted(best.values(), key=_richness)[:max_flows]
