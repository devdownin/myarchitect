"""Envois, lectures et groupes Kafka en C# (Confluent.Kafka) et en Python (kafka-python, confluent-kafka, aiokafka).

Mêmes entrées que pour Java (``kafka_producer``, ``kafka_consumer``, ``kafka_consumer_group``) et même
règle : un nom de topic n'est rendu que s'il est lu en clair — littéral ou constante du fichier. Une
lecture de configuration (``configuration["Kafka:Topic"]``, ``os.getenv("TOPIC")``, ``settings.topic``)
reste ``topic_expression`` avec la clé qu'elle lit, pour que la résolution par service la relie.
"""

from __future__ import annotations

import ast
import re
from typing import Any

from myarchitec.common.redaction import redact_text

from .kafka_frameworks import cs_assigned
from .kafka_topics import (
    GROUP_NAME_RE,
    TOPIC_NAME_RE,
    _is_parameter,
    blank_java_comments,
    message_type,
    split_call_args,
)

# --- C# ------------------------------------------------------------------------------------------

# Le « using » peut être global, posé par le projet, ou remplacé par l'espace de noms : le client typé suffit alors.
CS_IMPORT_RE = re.compile(r"\bConfluent\.Kafka\b|\bI(?:Producer|Consumer)\s*<[^<>;(){}]+,[^;(){}]+>|\bnew\s+(?:Producer|Consumer)(?:Builder|Config)\b")
CS_CLIENT_DECL_RE = re.compile(r"\bI(Producer|Consumer)\s*<[^;(){}=]*?,[^;(){}=]*?>\s*\??\s*(\w+)\s*[;=,){]")
CS_CLIENT_BUILT_RE = re.compile(r"\b(\w+)\s*=\s*new\s+(Producer|Consumer)Builder\b")
# Producteurs d'un cadre : leur premier argument est la clé du message, pas le topic.
CS_KEYED_PRODUCER_RE = re.compile(r"\b(?:ITopicProducer|IMessageProducer|IProducerAccessor)\b\s*(?:<[^;(){}=]*?>)?\s*\??\s*(\w+)")
CS_PRODUCE_RE = re.compile(r"\b(\w+)\s*\.\s*(Produce|ProduceAsync)\s*\(")
CS_SUBSCRIBE_RE = re.compile(r"\b(\w+)\s*\.\s*(Subscribe|Assign)\s*\(")
CS_CONST_RE = re.compile(r"\b(?:const|static\s+readonly)\s+string\s+(\w+)\s*=\s*\"([^\"]*)\"\s*;")
CS_CONFIG_RE = re.compile(r"""\b\w*[Cc]onfig(?:uration)?\s*\[\s*"([^"]+)"\s*\]""")
CS_GET_VALUE_RE = re.compile(r"""\bGetValue\s*<\s*string\s*>\s*\(\s*"([^"]+)"\s*\)""")
CS_GROUP_RE = re.compile(r"\bGroupId\s*=(?![=>])\s*([^,;}\n]+)")
CS_TYPED_RE = re.compile(r"\bI(?:Producer|Consumer)\s*<")
CS_MESSAGE_ARGS_RE = re.compile(r"\s*new\s+Message\s*<\s*[\w.?]+\s*,\s*([\w.?]+)\s*>")
CS_COLLECTION_RE = re.compile(r"^new\s*(?:\w+\s*)?(?:<[^>]*>\s*)?(?:\[\s*\])?\s*(?:\(\s*\))?\s*\{(.*)\}$", re.S)
CS_TOPIC_PARTITION_RE = re.compile(r"^new\s+TopicPartition(?:Offset)?\s*\(")


# --- Options C# (IOptions<T>) --------------------------------------------------------------------
#
# Un service .NET lit rarement ses topics par configuration["Kafka:Topic"] : il injecte IOptions<T>, et
# T est lié à une section dans Program.cs (Configure<T>(…GetSection("Kafka:Orders"))). Le nom de la
# propriété lue (« Topic ») ne suffit pas — deux classes d'options ont chacune leur « Topic ». La section
# liée à T donne la clé complète, que la résolution par service relie à appsettings.json.

CS_OPTIONS_DECL_RE = re.compile(r"\bIOptions(?:Monitor|Snapshot)?\s*<\s*([\w.]+)\s*>\s+(\w+)\b")
CS_PLAIN_DECL_RE = re.compile(r"\b([A-Z]\w*)\s+(\w+)\s*(?=[;=,){])")
_SECTION_CALL = r"(?:\w+\s*\.\s*)*GetSection\s*\(\s*([^()]*(?:\([^()]*\))?[^()]*?)\s*\)"
CS_NAMED_CONFIGURE_RE = re.compile(
    r'\bConfigure\s*<\s*([\w.]+)\s*>\s*\(\s*"([^"]+)"\s*,\s*' + _SECTION_CALL
)
CS_OPTIONS_BIND_RES = (
    re.compile(r"\bConfigure\s*<\s*([\w.]+)\s*>\s*\(\s*" + _SECTION_CALL),
    re.compile(r"\bAddOptions\s*<\s*([\w.]+)\s*>\s*\(\s*\)\s*\.\s*Bind\s*\(\s*" + _SECTION_CALL),
    re.compile(r"\bAddOptions\s*<\s*([\w.]+)\s*>\s*\(\s*\)\s*\.\s*BindConfiguration\s*\(\s*([^()]*(?:\([^()]*\))?[^()]*?)\s*\)"),
)
CS_OPTIONS_GET_NAMED_RE = re.compile(r'\b(\w+)\s*=\s*\w+\s*\.\s*Get\s*\(\s*"([^"]+)"\s*\)')
CS_BASE_SIDE_RE = re.compile(r':\s*base\s*\(\s*"([a-zA-Z0-9_-]+)"\s*,')
CS_WRAPPER_PRODUCE_RE = re.compile(r'\bProduce(?:Kafka)?\s*(?:<[^>]*>)?\s*\(\s*(Topics\.\w+)\b')
CS_SECTION_GET_RE = re.compile(_SECTION_CALL + r"\s*\.\s*(?:Get|Bind)\s*<\s*([\w.]+)\s*>")
SECTION_NAME_RE = re.compile(r"^[\w.:-]{1,200}$")
OPTIONS_ACCESSORS = ("Value", "CurrentValue")


def _cs_section(expr: str, consts: dict[str, str]) -> dict[str, Any]:
    expr = " ".join(expr.split())
    m_lit = re.fullmatch(r'@?"([^"]*)"', expr)
    if m_lit and SECTION_NAME_RE.match(m_lit.group(1)):
        return {"section": m_lit.group(1)}
    m_nameof = re.fullmatch(r"nameof\s*\(\s*([\w.]+)\s*\)", expr)
    if m_nameof:
        return {"section": m_nameof.group(1).rsplit(".", 1)[-1]}
    ident = expr.rsplit(".", 1)[-1] if re.fullmatch(r"[\w.]+", expr) else ""
    if ident in consts and SECTION_NAME_RE.match(consts[ident]):
        return {"section": consts[ident], "constant": ident}
    return {"section_expression": redact_text(expr).text[:120]}


def extract_csharp_options_bindings(text: str, symbol: str, rel: str) -> list[dict[str, Any]]:
    """Les liaisons ``T`` → section : ``Configure<T>(…GetSection(s))``, ``AddOptions<T>().Bind(…)``, ``GetSection(s).Get<T>()``.

    Lues dans tout fichier C# : Program.cs n'importe pas Confluent.Kafka.
    """
    if "GetSection" not in text and "BindConfiguration" not in text:
        return []
    code = blank_java_comments(text)
    consts = {m.group(1): m.group(2) for m in CS_CONST_RE.finditer(code)}
    out: list[dict[str, Any]] = []
    found: list[tuple[int, str, str, str | None]] = []
    for m in CS_NAMED_CONFIGURE_RE.finditer(code):
        found.append((m.start(), m.group(1), m.group(3), m.group(2)))
    for rx in CS_OPTIONS_BIND_RES:
        found.extend((m.start(), m.group(1), m.group(2), None) for m in rx.finditer(code))
    found.extend((m.start(), m.group(2), m.group(1), None) for m in CS_SECTION_GET_RE.finditer(code))
    for pos, type_name, section_expr, opt_name in sorted(found):
        ln = text[:pos].count("\n") + 1
        details: dict[str, Any] = {"options_type": type_name.rsplit(".", 1)[-1], **_cs_section(section_expr, consts)}
        if opt_name:
            details["options_name"] = opt_name
        out.append({"kind": "cs_options_binding", "symbol": symbol, "path": rel, "start_line": ln, "end_line": ln,
                    "details": details})
    return out


def _cs_options_variables(code: str) -> dict[str, str]:
    """Variable → type d'options : ``IOptions<T> x``, et toute déclaration ``T x`` (T n'est retenu que s'il est lié)."""
    out: dict[str, str] = {}
    for m in CS_PLAIN_DECL_RE.finditer(code):
        out.setdefault(m.group(2), m.group(1))
    for m in CS_OPTIONS_DECL_RE.finditer(code):
        out[m.group(2)] = m.group(1).rsplit(".", 1)[-1]
    return out


def _cs_options_member(expr: str, options_vars: dict[str, str]) -> dict[str, Any]:
    """``_options.Value.Topic`` → ``{options_type: T, options_member: "Topic"}`` quand ``_options`` est typé."""
    if not re.fullmatch(r"[\w.]+", expr):
        return {}
    parts = expr.split(".")
    if parts[0] == "this":
        parts = parts[1:]
    if len(parts) < 2 or parts[0] not in options_vars:
        return {}
    rest = parts[1:]
    if rest[0] in OPTIONS_ACCESSORS:
        rest = rest[1:]
    if not rest:
        return {}
    return {"options_type": options_vars[parts[0]], "options_member": ".".join(rest)}


def options_note(details: dict[str, Any]) -> str:
    """Ce qui a manqué pour relier une lecture d'options C# à sa valeur, en clair."""
    if not details.get("options_type"):
        return ""
    t = details["options_type"]
    if details.get("options_sections"):
        return f" (IOptions<{t}> lié à plusieurs sections : {', '.join(details['options_sections'])})"
    if details.get("options_section"):
        return f" (IOptions<{t}> lié à la section {details['options_section']} : clé absente de appsettings*.json)"
    return f" (IOptions<{t}> : aucune liaison Configure<{t}>/Bind lue dans le dépôt)"


def resolve_csharp_options(events: list[dict[str, Any]], constants: Any = None) -> int:
    """Donne une ``property`` complète aux lectures ``IOptions<T>`` dont la section de T est connue.

    Gère d'abord les options nommées exactes ``Configure<T>("nom", GetSection(...))``, puis la section
    cherchée dans le service et dans le dépôt ; deux sections possibles ne se départagent pas
    (``options_sections``). Rend le nombre de lectures reliées.
    """
    by_named: dict[tuple[str, str], set[str]] = {}
    by_service: dict[tuple[str, str], set[str]] = {}
    repo: dict[str, set[str]] = {}
    for e in events:
        if e.get("kind") != "cs_options_binding":
            continue
        d = e["details"]
        section = d.get("section")
        if not section and constants is not None and d.get("section_expression"):
            section = constants.resolve(d["section_expression"], e["path"], SECTION_NAME_RE)[0]
        if not section:
            continue
        if d.get("options_name"):
            by_named.setdefault((d["options_type"], str(d["options_name"]).lower()), set()).add(section)
        by_service.setdefault((e.get("service", ""), d["options_type"]), set()).add(section)
        repo.setdefault(d["options_type"], set()).add(section)
    linked = 0
    for e in events:
        d = e.get("details", {})
        if not d.get("options_member") or d.get("topic") or d.get("group"):
            continue
        sections: set[str] = set()
        if d.get("options_name"):
            sections = by_named.get((d["options_type"], str(d["options_name"]).lower()), set())
        if not sections:
            sections = by_service.get((e.get("service", ""), d["options_type"])) or repo.get(d["options_type"], set())
        if len(sections) == 1:
            section = next(iter(sections))
            d["options_section"] = section
            d["property"] = f"{section}:{d['options_member']}".replace(":", ".")
            d.pop("property_hint", None)
            linked += 1
        elif sections:
            d["options_sections"] = sorted(sections)
    return linked


def _cs_details(expr: str, consts: dict[str, str], options_vars: dict[str, str] | None = None) -> dict[str, Any]:
    expr = " ".join(expr.split())
    m_lit = re.fullmatch(r'@?"([^"]*)"', expr)
    if m_lit:
        return {"topic": m_lit.group(1)} if TOPIC_NAME_RE.match(m_lit.group(1)) else {
            "topic_expression": redact_text(expr).text[:120]}
    ident = expr.rsplit(".", 1)[-1] if re.fullmatch(r"[\w.]+", expr) else ""
    if ident in consts and TOPIC_NAME_RE.match(consts[ident]):
        return {"topic": consts[ident], "constant": ident}
    details: dict[str, Any] = {"topic_expression": redact_text(expr).text[:120]}
    m_cfg = CS_CONFIG_RE.search(expr) or CS_GET_VALUE_RE.search(expr)
    # « … ?? "orders" », GetValue<string>("Kafka:Topic", "orders") : le nom employé quand rien d'autre n'est donné.
    m_def = re.search(r'\?\?\s*@?"([^"]+)"\s*$', expr) or re.search(r'GetValue\s*<\s*string\s*>\s*\([^,()]+,\s*"([^"]+)"\s*\)', expr)
    if m_def and TOPIC_NAME_RE.match(m_def.group(1)):
        if not m_cfg:
            return {"topic": m_def.group(1), "default_only": True, "topic_expression": details["topic_expression"]}
        details["default"] = m_def.group(1)
    if m_cfg:
        # « Kafka:OrdersTopic » → kafka.orders-topic : la même forme qu'une clé de appsettings.json lue à plat.
        details["property"] = m_cfg.group(1).replace(":", ".")
    elif ident:
        details["property_hint"] = re.sub(r"(?<!^)(?=[A-Z])", "-", ident).lower()
    details.update(_cs_options_member(expr, options_vars or {}))
    return details


def _cs_typed_variables(code: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in CS_TYPED_RE.finditer(code):
        lt = code.index("<", m.start())
        depth, end = 0, -1
        for i in range(lt, min(len(code), lt + 200)):
            if code[i] == "<":
                depth += 1
            elif code[i] == ">":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        if end < 0:
            continue
        args = [a.strip() for a in code[lt + 1:end].split(",")]
        m_var = re.match(r"\s*(\w+)\s*[;=,)]", code[end + 1:])
        value = message_type(args[-1]) if len(args) >= 2 else None
        if m_var and value and value.lower() != "string":
            out[m_var.group(1)] = value
    return out


def _cs_message_type(args: list[str], typed: dict[str, str], receiver: str) -> str | None:
    # split_call_args coupe aussi sur la virgule des chevrons : le reste de l'appel est recollé.
    m = CS_MESSAGE_ARGS_RE.match(", ".join(args[1:]))
    if m:
        value = message_type(m.group(1))
        if value and value.lower() != "string":
            return value
    return typed.get(receiver)


def extract_csharp_kafka(text: str, symbol: str, rel: str) -> list[dict[str, Any]]:
    """``producer.Produce(Async)(topic, …)``, ``consumer.Subscribe/Assign(…)`` et ``GroupId = …``."""
    if not CS_IMPORT_RE.search(text):
        return []
    code = blank_java_comments(text)
    consts = {m.group(1): m.group(2) for m in CS_CONST_RE.finditer(code)}
    typed = _cs_typed_variables(code)
    options_vars = _cs_options_variables(code)
    named_opts = {m.group(1): m.group(2) for m in CS_OPTIONS_GET_NAMED_RE.finditer(code)}
    out: list[dict[str, Any]] = []
    clients: dict[str, set[str]] = {"Producer": set(), "Consumer": set()}
    for m in CS_CLIENT_DECL_RE.finditer(code):
        clients[m.group(1)].add(m.group(2))
    for m in CS_CLIENT_BUILT_RE.finditer(code):
        clients[m.group(2)].add(m.group(1))
    keyed = {m.group(1) for m in CS_KEYED_PRODUCER_RE.finditer(code)}

    def add(kind: str, pos: int, details: dict[str, Any]) -> None:
        ln = text[:pos].count("\n") + 1
        out.append({"kind": kind, "symbol": symbol, "path": rel, "start_line": ln, "end_line": ln, "details": details})

    def named(expr: str, pos: int) -> dict[str, Any]:
        """Le nom écrit, ou la seule valeur donnée à la variable ou au champ employé."""
        details = _cs_details(expr, consts, options_vars)
        name = expr.strip().removeprefix("this.")
        if details.keys() & {"topic", "property", "options_member"} or not re.fullmatch(r"\w+", name) or _is_parameter(code, pos, name):
            return details
        given = cs_assigned(code, name)
        hop = _cs_details(given, consts, options_vars) if given else {}
        return {**hop, "variable": name} if hop.keys() & {"topic", "property", "options_member"} else details

    for m in CS_PRODUCE_RE.finditer(code):
        if m.group(1) in keyed or m.group(1) not in clients["Producer"] and "producer" not in m.group(1).lower():
            continue
        args = split_call_args(code, m.end() - 1)
        if not args or not args[0]:
            continue
        details = {"call": f"IProducer.{m.group(2)}", **named(args[0], m.start())}
        value = _cs_message_type(args, typed, m.group(1))
        if value:
            details["message_type"] = value
        add("kafka_producer", m.start(), details)
    # Wrappers hérités C# : Produce(Topics.EntreeConforme, ...) relié à TopicsOptions
    for m in CS_WRAPPER_PRODUCE_RE.finditer(code):
        expr = m.group(1)
        member = expr.split(".", 1)[1]
        add(
            "kafka_producer",
            m.start(),
            {
                "call": "Produce",
                "topic_expression": expr,
                "options_type": "TopicsOptions",
                "options_member": member,
            },
        )
    # Sous-classes C# passant le nom de section au constructeur base("entree", ...) / base("sortie", ...)
    for m in CS_BASE_SIDE_RE.finditer(code):
        side = m.group(1)
        add(
            "kafka_consumer",
            m.start(),
            {
                "call": "BaseBackgroundService.Subscribe",
                "topic_expression": f"Kafka:{side}-consumer:Topic",
                "options_type": "KafkaOptions",
                "options_name": f"{side}-consumer",
                "options_member": "Topic",
            },
        )
    for m in CS_SUBSCRIBE_RE.finditer(code):
        if m.group(1) not in clients["Consumer"] and "consumer" not in m.group(1).lower():
            continue
        args = split_call_args(code, m.end() - 1)
        if not args or not args[0]:
            continue
        arg = " ".join(args[0].split())
        if re.fullmatch(r"\w+", arg) and (given := cs_assigned(code, arg)) and (CS_COLLECTION_RE.match(given) or given.startswith("[")):
            arg = given
        m_coll = CS_COLLECTION_RE.match(arg) or re.match(r"^\[(.*)\]$", arg)
        sources = [s for s in (split_call_args("(" + m_coll.group(1) + ")", 0) or []) if s] if m_coll else [arg]
        for src in sources:
            m_tp = CS_TOPIC_PARTITION_RE.match(src)
            if m_tp:
                tp_args = split_call_args(src, m_tp.end() - 1)
                src = tp_args[0] if tp_args else src
            details = {"call": f"IConsumer.{m.group(2)}", **named(src, m.start())}
            root_var = src.split(".", 1)[0]
            if root_var in named_opts and "options_name" not in details:
                details["options_name"] = named_opts[root_var]
            if typed.get(m.group(1)):
                details["message_type"] = typed[m.group(1)]
            add("kafka_consumer", m.start(), details)
    for m in CS_GROUP_RE.finditer(code):
        expr = " ".join(m.group(1).split())
        m_lit = re.fullmatch(r'@?"([^"]*)"', expr)
        if m_lit and GROUP_NAME_RE.match(m_lit.group(1)):
            details: dict[str, Any] = {"call": "GroupId", "group": m_lit.group(1)}
        elif expr in consts and GROUP_NAME_RE.match(consts[expr]):
            details = {"call": "GroupId", "group": consts[expr], "constant": expr}
        else:
            details = {"call": "GroupId", "group_expression": redact_text(expr).text[:120]}
            m_cfg = CS_CONFIG_RE.search(expr) or CS_GET_VALUE_RE.search(expr)
            if m_cfg:
                details["property"] = m_cfg.group(1).replace(":", ".")
            else:
                details.update(_cs_options_member(expr, options_vars))
        add("kafka_consumer_group", m.start(), details)
    return out


# --- Python --------------------------------------------------------------------------------------

PY_IMPORT_RE = re.compile(r"^\s*(?:from|import)\s+(?:kafka|confluent_kafka|aiokafka)\b", re.MULTILINE)
PY_SEND_METHODS = {"send", "send_and_wait", "produce"}
PY_CONSUMER_CLASSES = {"KafkaConsumer", "AIOKafkaConsumer"}
PY_CONFLUENT_CONSUMERS = {"Consumer", "DeserializingConsumer", "AvroConsumer"}
PY_PRODUCER_CLASSES = {"KafkaProducer", "AIOKafkaProducer", "Producer", "SerializingProducer", "AvroProducer"}


def _py_constants(tree: ast.AST) -> dict[str, str]:
    consts: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    consts[target.id] = node.value.value
        elif (isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
              and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
            consts[node.target.id] = node.value.value
    return consts


def _py_env_key(node: ast.AST) -> str | None:
    """``os.getenv("X")``, ``os.environ.get("X")``, ``os.environ["X"]`` → ``X``."""
    if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
        func = ast.unparse(node.func)
        if func in ("os.getenv", "getenv", "os.environ.get", "environ.get"):
            return str(node.args[0].value)
    if isinstance(node, ast.Subscript) and ast.unparse(node.value) in ("os.environ", "environ"):
        key = node.slice
        if isinstance(key, ast.Constant):
            return str(key.value)
    return None


def _py_details(node: ast.AST, consts: dict[str, str], name_re: re.Pattern[str], key: str) -> dict[str, Any]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        if name_re.match(node.value):
            return {key: node.value}
        return {f"{key}_expression": redact_text(repr(node.value)).text[:120]}
    if isinstance(node, ast.Name) and node.id in consts and name_re.match(consts[node.id]):
        return {key: consts[node.id], "constant": node.id}
    details: dict[str, Any] = {f"{key}_expression": redact_text(ast.unparse(node)).text[:120]}
    env = _py_env_key(node)
    if env:
        details["property"] = env
        # os.getenv("X", "défaut") : le défaut nomme le topic tant que l'environnement ne le remplace pas.
        if isinstance(node, ast.Call) and len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
            default = node.args[1].value
            if isinstance(default, str) and name_re.match(default):
                details = {key: default, "property": env, "default_only": True}
    elif isinstance(node, ast.Attribute):
        details["property_hint"] = node.attr.replace("_", "-").lower()
    return details


def _py_clients(tree: ast.AST) -> tuple[set[str], set[str]]:
    """Variables et attributs qui tiennent un producteur ou un consommateur, quel que soit leur nom."""
    producers: set[str] = set()
    consumers: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
            continue
        value = node.value.value if isinstance(node.value, ast.Await) else node.value
        if not isinstance(value, ast.Call):
            continue
        made = ast.unparse(value.func).rsplit(".", 1)[-1]
        held = producers if made in PY_PRODUCER_CLASSES else consumers if made in {*PY_CONSUMER_CLASSES, *PY_CONFLUENT_CONSUMERS} else None
        if held is not None:
            held.update(ast.unparse(t).rsplit(".", 1)[-1] for t in (node.targets if isinstance(node, ast.Assign) else [node.target]))
    return producers, consumers


def _py_assigned(tree: ast.AST) -> dict[str, ast.AST]:
    """Nom ou ``self.attribut`` → sa valeur, s'il n'en reçoit qu'une dans le fichier et n'est jamais un paramètre."""
    given: dict[str, list[ast.AST]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                given.setdefault(ast.unparse(t), []).append(node.value)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            given.setdefault(ast.unparse(node.target), []).append(node.value)
    params = {a.arg for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) for a in (*f.args.args, *f.args.kwonlyargs)}
    return {name: values[0] for name, values in given.items() if len(values) == 1 and name not in params}


def _receiver(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Attribute):
        return ast.unparse(func.value).rsplit(".", 1)[-1]
    return ""


def extract_python_kafka(text: str, symbol: str, rel: str) -> list[dict[str, Any]]:
    """Envois (``send``, ``produce``), lectures (``subscribe``, ``assign``, topics du constructeur) et ``group_id``."""
    if not PY_IMPORT_RE.search(text):
        return []
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    consts = _py_constants(tree)
    out: list[dict[str, Any]] = []

    def add(kind: str, node: ast.AST, details: dict[str, Any]) -> None:
        ln = getattr(node, "lineno", 1)
        out.append({"kind": kind, "symbol": symbol, "path": rel, "start_line": ln, "end_line": ln, "details": details})

    producers, consumers = _py_clients(tree)
    assigned = _py_assigned(tree)

    def given(node: ast.AST) -> ast.AST:
        """La valeur d'une variable ou d'un attribut, quand elle est lisible ; sinon l'expression elle-même."""
        value = assigned.get(ast.unparse(node)) if isinstance(node, (ast.Name, ast.Attribute)) else None
        return value if value is not None and (isinstance(value, (ast.Constant, ast.List, ast.Tuple, ast.Set, ast.Dict)) or _py_env_key(value)) else node

    def topic_nodes(node: ast.AST) -> list[ast.AST]:
        node = given(node.value if isinstance(node, ast.Starred) else node)
        return [given(x) for x in node.elts] if isinstance(node, (ast.List, ast.Tuple, ast.Set)) else [node]

    def group(call: ast.Call, name: str, value: ast.AST) -> None:
        add("kafka_consumer_group", call, {"call": name, **_py_details(value, consts, GROUP_NAME_RE, "group")})

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        fname = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
        receiver = _receiver(node).lower()
        sent = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "topic"), None)
        if fname in PY_SEND_METHODS and ("producer" in receiver or _receiver(node) in producers) and sent is not None:
            add("kafka_producer", node, {"call": f"producer.{fname}",
                                          **_py_details(given(sent), consts, TOPIC_NAME_RE, "topic")})
        elif fname in ("subscribe", "assign") and ("consumer" in receiver or _receiver(node) in consumers):
            arg = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "topics"), None)
            for t in topic_nodes(arg) if arg is not None else []:
                if isinstance(t, ast.Call) and ast.unparse(t.func).endswith("TopicPartition") and t.args:
                    t = t.args[0]
                add("kafka_consumer", node, {"call": f"consumer.{fname}",
                                              **_py_details(t, consts, TOPIC_NAME_RE, "topic")})
        elif fname in PY_CONSUMER_CLASSES:
            for t in (x for a in node.args for x in topic_nodes(a)):
                add("kafka_consumer", node, {"call": fname, **_py_details(t, consts, TOPIC_NAME_RE, "topic")})
            for kw in node.keywords:
                if kw.arg == "group_id":
                    group(node, "group_id", given(kw.value))
        elif fname in PY_CONFLUENT_CONSUMERS and node.args and isinstance(conf := given(node.args[0]), ast.Dict):
            for k, v in zip(conf.keys, conf.values, strict=False):
                if isinstance(k, ast.Constant) and k.value == "group.id":
                    group(node, "group.id", given(v))
    out.sort(key=lambda e: e["start_line"])
    return out


# --- TypeScript / JavaScript (kafkajs) -----------------------------------------------------------

TS_IMPORT_RE = re.compile(
    r"""(?:\bfrom\s*|\brequire\s*\(\s*|\bimport\s*\(\s*)['"](?:kafkajs|@confluentinc/kafka-javascript)['"]""")
TS_SEND_RE = re.compile(r"\b(\w+)\s*\.\s*(send|sendBatch)\s*\(")
TS_SUBSCRIBE_RE = re.compile(r"\b(\w+)\s*\.\s*subscribe\s*\(")
TS_CONSUMER_FACTORY_RE = re.compile(r"\.\s*consumer\s*\(")
TS_CONST_RE = re.compile(r"""\b(?:const|let|var)\s+(\w+)\s*(?::\s*string\s*)?=\s*(['"`])([^'"`\n$]*)\2""")
TS_OBJECT_RE = re.compile(r"\b(?:const|enum)\s+(\w+)\s*(?::[^={]+)?=?\s*\{([^{}]*)\}")
TS_MEMBER_RE = re.compile(r"""\b(\w+)\s*[:=]\s*(['"`])([^'"`\n$]*)\2""")
TS_ENV_RE = re.compile(r"""^process\.env(?:\.(\w+)|\[\s*['"]([^'"]+)['"]\s*\])""")
TS_DEFAULT_RE = re.compile(r"""(?:\?\?|\|\|)\s*(['"`])([^'"`$]*)\1\s*$""")
TS_CONFIG_GET_RE = re.compile(r"""\.get(?:<[^>]*>)?\s*\(\s*['"]([^'"]+)['"]""")


def _ts_constants(code: str) -> dict[str, str]:
    consts = {m.group(1): m.group(3) for m in TS_CONST_RE.finditer(code)}
    for m in TS_OBJECT_RE.finditer(code):
        for mm in TS_MEMBER_RE.finditer(m.group(2)):
            consts[f"{m.group(1)}.{mm.group(1)}"] = mm.group(3)
    return consts


def _ts_props(obj: str) -> dict[str, str]:
    """Les propriétés de premier niveau d'un objet littéral ``{ topic: …, messages: … }``."""
    obj = obj.strip()
    if not (obj.startswith("{") and obj.endswith("}")):
        return {}
    out: dict[str, str] = {}
    for item in split_call_args("(" + obj[1:-1] + ")", 0) or []:
        m = re.match(r"""^\s*['"]?(\w+)['"]?\s*(?::\s*(.*))?$""", item, re.S)
        if m:
            # Raccourci ES6 : « { topic } » vaut « { topic: topic } ».
            out[m.group(1)] = " ".join((m.group(2) or m.group(1)).split())
    return out


def _ts_details(expr: str, consts: dict[str, str], name_re: re.Pattern[str], key: str) -> dict[str, Any]:
    expr = " ".join(expr.split())
    m_lit = re.fullmatch(r"""(['"`])([^'"`$]*)\1""", expr)
    if m_lit:
        if name_re.match(m_lit.group(2)):
            return {key: m_lit.group(2)}
        return {f"{key}_expression": redact_text(expr).text[:120]}
    if key == "topic" and re.fullmatch(r"/.+/[a-z]*", expr):
        return {"topic_pattern": expr[:120]}
    bare = re.sub(r"^this\.", "", expr)
    for name in (bare, bare.rsplit(".", 1)[-1]):
        if name in consts and name_re.match(consts[name]):
            return {key: consts[name], "constant": name}
    details: dict[str, Any] = {f"{key}_expression": redact_text(expr).text[:120]}
    m_env = TS_ENV_RE.match(expr)
    m_cfg = TS_CONFIG_GET_RE.search(expr)
    if m_env:
        details["property"] = m_env.group(1) or m_env.group(2)
        m_def = TS_DEFAULT_RE.search(expr)
        # process.env.X ?? 'défaut' : le défaut nomme le topic tant que l'environnement ne le remplace pas.
        if m_def and name_re.match(m_def.group(2)):
            details = {key: m_def.group(2), "property": details["property"], "default_only": True}
    elif m_cfg:
        details["property"] = m_cfg.group(1)
    elif re.fullmatch(r"[\w.]+", bare):
        details["property_hint"] = re.sub(r"(?<!^)(?=[A-Z])", "-", bare.rsplit(".", 1)[-1]).replace("_", "-").lower()
    return details


def _ts_list(expr: str) -> list[str]:
    expr = expr.strip()
    if expr.startswith("[") and expr.endswith("]"):
        return [a for a in (split_call_args("(" + expr[1:-1] + ")", 0) or []) if a]
    return [expr]


def extract_typescript_kafka(text: str, symbol: str, rel: str) -> list[dict[str, Any]]:
    """kafkajs : ``producer.send({ topic })``, ``sendBatch({ topicMessages })``, ``consumer.subscribe({ topic | topics })``
    et ``kafka.consumer({ groupId })``."""
    if not TS_IMPORT_RE.search(text):
        return []
    code = blank_java_comments(text)
    consts = _ts_constants(code)
    out: list[dict[str, Any]] = []

    def add(kind: str, pos: int, details: dict[str, Any]) -> None:
        ln = text[:pos].count("\n") + 1
        out.append({"kind": kind, "symbol": symbol, "path": rel, "start_line": ln, "end_line": ln, "details": details})

    def first_object(pos: int) -> dict[str, str]:
        args = split_call_args(code, pos)
        return _ts_props(args[0]) if args else {}

    for m in TS_SEND_RE.finditer(code):
        receiver = m.group(1).lower()
        if "producer" not in receiver and "transaction" not in receiver:
            continue
        props = first_object(m.end() - 1)
        if m.group(2) == "send":
            topics = [props["topic"]] if "topic" in props else []
        else:
            topics = [_ts_props(o).get("topic", "") for o in _ts_list(props.get("topicMessages", ""))]
        for t in topics:
            if t:
                add("kafka_producer", m.start(), {"call": f"producer.{m.group(2)}",
                                                  **_ts_details(t, consts, TOPIC_NAME_RE, "topic")})
            else:
                add("kafka_producer", m.start(), {"call": f"producer.{m.group(2)}", "topic_expression": "?"})
    for m in TS_SUBSCRIBE_RE.finditer(code):
        if "consumer" not in m.group(1).lower():
            continue
        props = first_object(m.end() - 1)
        sources = _ts_list(props["topics"]) if "topics" in props else [props["topic"]] if "topic" in props else []
        for src in sources:
            add("kafka_consumer", m.start(), {"call": "consumer.subscribe",
                                              **_ts_details(src, consts, TOPIC_NAME_RE, "topic")})
    for m in TS_CONSUMER_FACTORY_RE.finditer(code):
        props = first_object(m.end() - 1)
        if "groupId" in props:
            add("kafka_consumer_group", m.start(), {"call": "groupId",
                                                    **_ts_details(props["groupId"], consts, GROUP_NAME_RE, "group")})
    out.sort(key=lambda e: e["start_line"])
    return out
