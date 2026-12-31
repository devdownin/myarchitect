"""Envois et lectures Kafka déclarés à un cadre applicatif, sans appel à un client Kafka.

- Spring : ``@KafkaListener`` posé sur la classe (``@KafkaHandler`` par méthode), ``StreamBridge`` ;
- Micronaut : ``@Topic`` d'une interface ``@KafkaClient`` ou d'une classe ``@KafkaListener`` ;
- MicroProfile (Quarkus, SmallRye) : canaux ``@Incoming``, ``@Outgoing``, ``@Channel``, nommés dans ``mp.messaging.*`` ;
- .NET : Kafka de MassTransit (``AddProducer``, ``TopicEndpoint``) et KafkaFlow.

Même règle qu'ailleurs : un nom n'est rendu que s'il est lu ; sinon l'expression reste, et l'appel est compté non résolu.
"""

from __future__ import annotations

import re
from typing import Any

from myarchitec.common.redaction import redact_text

from .kafka_topics import (
    GROUP_NAME_RE,
    LITERAL_RE,
    STRING_CONST_RE,
    TOPIC_NAME_RE,
    blank_java_comments,
    listener_group,
    listener_group_constant,
    listener_message_type,
    message_type,
    split_call_args,
    value_reference,
)

_ANNOTATION_RE = re.compile(r"\s*@[\w.]+")
_OWNER_RE = re.compile(r"\s*(?:(?:public|protected|private|abstract|final|static|sealed|non-sealed)\s+)*(?:class|interface|record)\s+(\w+)")


def _event(kind: str, symbol: str, rel: str, text: str, pos: int, details: dict[str, Any], **extra: Any) -> dict[str, Any]:
    ln = text[:pos].count("\n") + 1
    return {"kind": kind, "symbol": symbol, "path": rel, "start_line": ln, "end_line": ln, "details": details, **extra}


def _close(code: str, open_idx: int) -> int:
    """La parenthèse qui ferme celle d'``open_idx``, chaînes ignorées ; -1 si elle manque."""
    depth, i = 0, open_idx
    while i < len(code):
        c = code[i]
        if c == '"':
            i += 1
            while i < len(code) and code[i] not in '"\n':
                i += 2 if code[i] == "\\" else 1
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def annotation_body(text: str, name: str) -> str | None:
    """Ce que contient ``@name( … )``, parenthèses imbriquées comprises (``#{bean.topic()}``, ``@TopicPartition(…)``)."""
    m = re.search(rf"@(?:[\w.]+\.)?{name}\s*\(", text)
    end = _close(text, m.end() - 1) if m else -1
    return text[m.end():end] if m and end >= 0 else None


def _annotated_owner(code: str, pos: int) -> str | None:
    """La classe annotée à ``pos``, ou None si l'annotation porte sur une méthode."""
    i = pos
    while m := _ANNOTATION_RE.match(code, i):
        i = m.end()
        if m_open := re.compile(r"\s*\(").match(code, i):
            i = _close(code, m_open.end() - 1) + 1
            if not i:
                return None
    m_owner = _OWNER_RE.match(code, i)
    return m_owner.group(1) if m_owner else None


def listener_details(body: str) -> dict[str, Any]:
    """Topics et groupe d'un ``@KafkaListener`` : la clause entière, que l'extrait affiché peut couper."""
    out: dict[str, Any] = {"annotation": redact_text(body).text[:120]}
    args = split_call_args(f"({body})", 0) or []
    named = {m.group(1): m.group(2).strip() for a in args if (m := re.match(r"\s*(\w+)\s*=(?!=)\s*(.*)$", a, re.S))}
    clause = named.get("topics")
    if not clause and named.get("topicPartitions"):
        parts = re.findall(r"@TopicPartition\s*\([^@]*?\btopic\s*=\s*(\"[^\"]*\"|[\w.]+)", named["topicPartitions"])
        clause = "{" + ", ".join(parts) + "}" if parts else None
    if clause:
        out["topics_clause"] = redact_text(" ".join(clause.split())).text
    if g := listener_group(body):
        out["group_id"] = g
    if gc := listener_group_constant(body):
        out["group_constant"] = gc
    return out


def extract_class_listeners(text: str, rel: str) -> list[dict[str, Any]]:
    """``@KafkaListener`` posé sur une classe : une lecture par ``@KafkaHandler``, qui donne le type du message."""
    if "@KafkaListener" not in text or "org.springframework.kafka" not in text:
        return []
    code = blank_java_comments(text)
    out = []
    for m in re.finditer(r"@KafkaListener\s*\(", code):
        owner = _annotated_owner(code, m.start())
        end = _close(code, m.end() - 1)
        if not owner or end < 0:
            continue
        details = listener_details(code[m.end():end])
        # listener_message_type attend une annotation à parenthèses : @KafkaHandler n'en a presque jamais.
        handled = re.sub(r"@KafkaHandler\b(?!\s*\()", "@KafkaHandler()", code[end:])
        types = [listener_message_type(handled, handled[:h.start()].count("\n") + 1, "KafkaHandler") for h in re.finditer(r"@KafkaHandler\s*\(", handled)]
        for t in list(dict.fromkeys(types)) or [None]:
            out.append(_event("kafka_listener", owner, rel, text, m.start(), {**details, **({"message_type": t} if t else {})}))
    return out


def extract_stream_bridge(text: str, symbol: str, rel: str) -> list[dict[str, Any]]:
    """``streamBridge.send("orders-out-0", …)`` : un envoi vers la destination du binding, ou vers ce nom s'il n'est pas lié."""
    if "StreamBridge" not in text:
        return []
    code = blank_java_comments(text)
    consts = {m.group(1): m.group(2) for m in STRING_CONST_RE.finditer(code)}
    names = {m.group(1) for m in re.finditer(r"\bStreamBridge\s+(\w+)\s*[;=,)]", code)} | {"getStreamBridge"}
    out = []
    for m in re.finditer(r"\b(\w+)\s*(?:\(\s*\))?\s*\.\s*send\s*\(", code):
        args = split_call_args(code, m.end() - 1) if m.group(1) in names else None
        if not args or len(args) < 2:
            continue
        m_lit = LITERAL_RE.match(args[0])
        binding = m_lit.group(1) if m_lit else consts.get(args[0].rsplit(".", 1)[-1])
        out.append(_event("scs_bridge", symbol, rel, text, m.start(),
                          {"call": "StreamBridge.send", **({"binding": binding} if binding else {"topic_expression": redact_text(args[0]).text[:120]})}))
    return out


# --- Micronaut -----------------------------------------------------------------------------------


def extract_micronaut_kafka(text: str, rel: str) -> list[dict[str, Any]]:
    """``@Topic`` : un envoi dans une interface ``@KafkaClient``, une lecture dans une classe ``@KafkaListener``."""
    if "io.micronaut.configuration.kafka" not in text:
        return []
    code = blank_java_comments(text)
    consts = {m.group(1): m.group(2) for m in STRING_CONST_RE.finditer(code)}
    owners: list[tuple[int, str, str, str | None]] = []
    for m in re.finditer(r"@(KafkaClient|KafkaListener)\b(\s*\()?", code):
        owner = _annotated_owner(code, m.start())
        if not owner:
            continue
        end = _close(code, m.end() - 1) if m.group(2) else -1
        body = code[m.end():end] if end >= 0 else ""
        m_group = re.search(r'\bgroupId\s*=\s*"([^"]+)"|^\s*(?:value\s*=\s*)?"([^"]+)"', body) if m.group(1) == "KafkaListener" else None
        owners.append((m.start(), "kafka_producer" if m.group(1) == "KafkaClient" else "kafka_consumer", owner, m_group and (m_group.group(1) or m_group.group(2))))
    out = []
    for m in re.finditer(r"@Topic\s*\(", code):
        held = next((o for o in reversed(owners) if o[0] < m.start()), None)
        args = split_call_args(code, m.end() - 1)
        if not held or not args:
            continue
        _, kind, owner, group = held
        line = text[:m.start()].count("\n") + 1
        value = listener_message_type(re.sub(r"@KafkaKey\b", "@Header", text), line, "Topic")
        for arg in args:
            if re.match(r"patterns\s*=", arg):
                details: dict[str, Any] = {"topic_pattern": re.sub(r"^patterns\s*=\s*", "", arg).strip('"{} ')}
                found = [details]
            else:
                arg = re.sub(r"^value\s*=\s*", "", arg)
                items = (split_call_args(arg, 0) or []) if arg.startswith("{") else [arg]
                found = [_java_name(i, consts) for i in items if i]
            for details in found:
                details = {"call": "@Topic", **details, **({"message_type": value} if value else {})}
                if group and kind == "kafka_consumer":
                    details.update({"group": group} if GROUP_NAME_RE.match(group) else {"group_property": value_reference(group.strip("${}")).get("property", "")})
                out.append(_event(kind, owner, rel, text, m.start(), details))
    return out


def _java_name(expr: str, consts: dict[str, str]) -> dict[str, Any]:
    m_lit = LITERAL_RE.match(expr)
    value = m_lit.group(1) if m_lit else consts.get(expr.rsplit(".", 1)[-1])
    if value and TOPIC_NAME_RE.match(value):
        return {"topic": value}
    if value and (m_ph := re.fullmatch(r"\$\{([^}]+)\}", value)):
        return {"topic_expression": value, **value_reference(m_ph.group(1))}
    return {"topic_expression": redact_text(expr).text[:120]}


# --- MicroProfile Reactive Messaging (Quarkus, SmallRye) -----------------------------------------


def extract_reactive_channels(text: str, symbol: str, rel: str) -> list[dict[str, Any]]:
    """Les canaux d'une classe et leur sens ; leur topic est dans ``mp.messaging.<sens>.<canal>.topic``."""
    if "reactive.messaging" not in text:
        return []
    code = blank_java_comments(text)
    consts = {m.group(1): m.group(2) for m in STRING_CONST_RE.finditer(code)}
    out = []
    for m in re.finditer(r"@(Incoming|Outgoing|Channel)\s*\(", code):
        args = split_call_args(code, m.end() - 1)
        if not args:
            continue
        m_lit = LITERAL_RE.match(args[0])
        channel = m_lit.group(1) if m_lit else consts.get(args[0].rsplit(".", 1)[-1])
        end = _close(code, m.end() - 1) + 1
        value, sense = None, "incoming" if m.group(1) == "Incoming" else "outgoing"
        if m.group(1) == "Channel":
            m_type = re.match(r"(?:\s*(?:@\w+(?:\([^)]*\))?|private|protected|public|final))*\s*([\w.]+)\s*(?:<\s*([\w.<>, ]+?)\s*>)?\s+\w+\s*[;,)=]", code[end:])
            if not m_type:
                continue
            sense = "outgoing" if re.search(r"Emitter|KafkaTransactions", m_type.group(1)) else "incoming"
            value = message_type(m_type.group(2)) if m_type.group(2) else None
        elif sense == "incoming":
            value = listener_message_type(text, text[:m.start()].count("\n") + 1, "Incoming")
        if channel:
            out.append(_event("mp_channel", symbol, rel, text, m.start(),
                              {"call": f"@{m.group(1)}", "channel": channel, "sense": sense, **({"message_type": value} if value else {})}))
    return out


# --- .NET : MassTransit, KafkaFlow ---------------------------------------------------------------

_CS_LITERAL_RE = re.compile(r'^@?"([^"]*)"$')


def cs_assigned(code: str, name: str) -> str | None:
    """La seule valeur donnée à une variable ou un champ C# ; None si deux affectations diffèrent."""
    values = {" ".join(m.group(1).split()).rstrip("!") for m in re.finditer(rf"(?<![\w.]){re.escape(name)}\s*=(?![=>])\s*([^;]+);", re.sub(r"\bthis\s*\.\s*", "", code))}
    values |= {" ".join(m.group(1).split()) for m in re.finditer(rf"\bstring\s+{re.escape(name)}\s*=>\s*([^;]+);", code)}
    return next(iter(values)) if len(values) == 1 else None


def _cs_name(expr: str, code: str, key: str = "topic") -> dict[str, Any]:
    expr = " ".join(expr.split())
    value = (cs_assigned(code, expr) or expr) if re.fullmatch(r"\w+", expr) else expr
    m_lit = _CS_LITERAL_RE.match(value)
    name_re = TOPIC_NAME_RE if key == "topic" else GROUP_NAME_RE
    if m_lit and name_re.match(m_lit.group(1)):
        return {key: m_lit.group(1)}
    if m_lit and key == "topic" and m_lit.group(1).startswith("^"):
        return {"topic_pattern": m_lit.group(1)}
    details: dict[str, Any] = {f"{key}_expression": redact_text(value).text[:120]}
    if m_cfg := re.search(r"""\[\s*"([^"]+)"\s*\]|GetValue\s*<\s*string\s*>\s*\(\s*"([^"]+)\"""", value):
        details["property"] = (m_cfg.group(1) or m_cfg.group(2)).replace(":", ".")
    return details


def extract_dotnet_kafka_buses(text: str, symbol: str, rel: str) -> list[dict[str, Any]]:
    """Topics déclarés au Kafka de MassTransit et à KafkaFlow, avec le groupe de lecture."""
    code = blank_java_comments(text)
    out: list[dict[str, Any]] = []

    def add(kind: str, pos: int, call: str, expr: str, message: str | None = None, group: str | None = None) -> None:
        named = _cs_name(group, code, "group") if group else {}
        details = {"call": call, **_cs_name(expr, code), **({"group": named["group"]} if "group" in named else {})}
        if named.get("property"):
            details["group_property"] = named["property"]
        if message:
            details["message_type"] = message
        out.append(_event(kind, symbol, rel, text, pos, details))

    if "TopicEndpoint" in code or "AddRider" in code:
        generic = r"\s*<([^;(){}]+)>\s*\("
        for m in re.finditer(r"\.\s*(TopicEndpoint|AddProducer)" + generic, code):
            args = split_call_args(code, m.end() - 1)
            if not args or not args[0]:
                continue
            message = message_type(m.group(2).rsplit(",", 1)[-1].strip())
            if m.group(1) == "AddProducer":
                add("kafka_producer", m.start(), "MassTransit.AddProducer", args[0], message)
            else:
                add("kafka_consumer", m.start(), "MassTransit.TopicEndpoint", args[0], message, args[1] if len(args) > 1 and "=>" not in args[1] else None)
    if re.search(r"^\s*(?:global\s+)?using\s+KafkaFlow\b", code, re.M) or "AddKafka(" in code and "AddCluster(" in code:
        for m in re.finditer(r"\.\s*(AddConsumer|AddProducer)\s*(?:<([^;(){}]+)>)?\s*\(", code):
            end = _close(code, m.end() - 1)
            body = code[m.end():end] if end >= 0 else ""
            group = re.search(r"\.\s*WithGroupId\s*\(([^)]*)\)", body)
            for t in re.finditer(r"\.\s*(DefaultTopic|Topics?)\s*\(", body):
                if (t.group(1) == "DefaultTopic") != (m.group(1) == "AddProducer"):
                    continue
                for arg in split_call_args(body, t.end() - 1) or []:
                    if arg:
                        add("kafka_consumer" if m.group(1) == "AddConsumer" else "kafka_producer", m.end() + t.start(), f"KafkaFlow.{t.group(1)}", arg,
                            group=group.group(1) if group else None)
    return out


__all__ = ["annotation_body", "cs_assigned", "extract_class_listeners", "extract_dotnet_kafka_buses", "extract_micronaut_kafka",
           "extract_reactive_channels", "extract_stream_bridge", "listener_details"]
