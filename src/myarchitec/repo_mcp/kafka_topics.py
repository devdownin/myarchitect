"""Noms de topics Kafka lus dans le code et la configuration, sans exécuter quoi que ce soit.

Deux sources, parce qu'un nom de topic vit rarement là où on l'envoie :

- les appels producteurs Java (``KafkaTemplate.send("t", …)``, ``new ProducerRecord<>("t", …)``,
  ``@SendTo("t")``, ``setDefaultTopic("t")``) ;
- les fichiers ``application*.yml|yaml|properties`` (clés finissant par ``topic``/``topics``,
  ``destination`` des bindings Spring Cloud Stream).

Un argument non littéral n'est jamais deviné : il reste une expression (``topic_expression``), avec,
quand c'est lisible, la propriété qui le porte (``property`` pour un champ ``@Value``,
``property_hint`` pour un accesseur ``getXxxTopic()``). ``resolve_producer_topics`` relie ensuite ces
indices aux valeurs trouvées dans la configuration du même service — et seulement quand une seule
valeur correspond.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import re
from typing import Any

import yaml

from myarchitec.common.redaction import redact_text

# Un nom de topic Kafka légal (KIP : 249 caractères, [a-zA-Z0-9._-]).
TOPIC_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,249}$")
PLACEHOLDER_RE = re.compile(r"^\$\{([^}:]+)(?::([^}]*))?\}$")
_INLINE_PLACEHOLDER_RE = re.compile(r"\$\{([^}:]+)(?::([^}]*))?\}")
_PLACEHOLDER_DUMMY_VALUES = frozenset({"change_me", "replace_me", "todo", "tbd", "example", "changeme"})

KAFKA_IMPORT_RE = re.compile(r"^\s*import\s+(?:static\s+)?org\.(?:apache|springframework)\.kafka\.", re.MULTILINE)
PRODUCER_RECORD_RE = re.compile(r"\bnew\s+(?:[\w.]+\.)?ProducerRecord\s*(?:<[^()]*?>)?\s*\(")
TEMPLATE_DECL_RE = re.compile(r"\b\w*Kafka(?:Template|Operations|ProducerTemplate)\s*(?:<[^;(){}=]*?>)?\s+(\w+)\s*[;=,)]")
CONSUMER_DECL_RE = re.compile(r"\b(?:Kafka)?Consumer\s*<[^;(){}=]*?,[^;(){}=]*?>\s+(\w+)\s*[;=,)]")
_OTHER_TEMPLATE_RE = re.compile(r"rabbit|jms|rest|simp|messaging|mail|amqp|stomp|sqs|sns|pubsub", re.I)
HEADER_TOPIC_RE = re.compile(r"\b(?:setHeader(?:IfAbsent)?|put|of|entry|RecordHeader)\s*(\()\s*KafkaHeaders\s*\.\s*TOPIC\s*,")
SEND_CALL_RE = re.compile(r"\b(\w+)\s*(?:\(\s*\))?\s*\.\s*send\s*\(")
SET_DEFAULT_TOPIC_RE = re.compile(r"\.\s*setDefaultTopic\s*\(")
SEND_TO_RE = re.compile(r"@SendTo\s*\(([^)]*)\)")
STRING_CONST_RE = re.compile(
    r"\b(?:static\s+final|final\s+static)\s+String\s+(\w+)\s*=\s*\"((?:[^\"\\]|\\.)*)\"\s*;"
)
VALUE_FIELD_RE = re.compile(
    r"@Value\s*\(\s*\"\$\{([^}]+)\}\"\s*\)\s*(?:(?:private|protected|public|final)\s+)*String\s+(\w+)"
)
CONFIG_PREFIX_RE = re.compile(r'@ConfigurationProperties\s*\(\s*(?:(?:prefix|value)\s*=\s*)?"([^"]+)"')
TOPIC_FIELD_DEFAULT_RE = re.compile(
    r"^\s*(?:private|protected|public)?\s*String\s+(\w*[Tt]opics?)\s*=\s*\"((?:[^\"\\]|\\.)*)\"\s*;",
    re.MULTILINE,
)
GETTER_TOPIC_RE = re.compile(r"\bget(\w*Topics?[A-Za-z0-9]*)\s*\(\s*\)$")
CONSUMER_CALL_RE = re.compile(r"\b(\w+)\s*(?:\(\s*\))?\s*\.\s*(subscribe|assign)\s*\(")
STREAMS_SOURCE_RE = re.compile(r"\b(\w+)\s*\.\s*(stream|table|globalTable)\s*\(")
STREAMS_SINK_RE = re.compile(r"\.\s*(to|through|repartition)\s*\(")
STREAMS_IMPORT_RE = re.compile(r"^\s*import\s+org\.apache\.kafka\.streams\.", re.MULTILINE)
COLLECTION_RE = re.compile(
    r"^(?:List|Set|Collections|Arrays|Stream|ImmutableList|ImmutableSet)\s*\.\s*"
    r"(?:<[^>]*>\s*)?(?:of|copyOf|asList|singletonList|singleton)\s*\("
)
PATTERN_RE = re.compile(r'^Pattern\s*\.\s*compile\s*\(\s*"((?:[^"\\]|\\.)*)"')
TOPIC_PARTITION_RE = re.compile(r"\bnew\s+TopicPartition(?:Offset)?\s*\(")
# Conteneurs d'écoute déclarés en code, sans @KafkaListener : les topics sont dans ContainerProperties
# ou dans l'appel createContainer d'une fabrique.
CONTAINER_PROPERTIES_RE = re.compile(r"\bnew\s+ContainerProperties\s*\(")
CREATE_CONTAINER_RE = re.compile(r"\b(\w+)\s*(?:\(\s*\))?\s*\.\s*createContainer\s*\(")
PARTITIONS_FOR_RE = re.compile(r"\.\s*partitionsFor\s*\(")
IDENT_RE = re.compile(r"^[A-Za-z_]\w*$")
LITERAL_RE = re.compile(r'^"((?:[^"\\]|\\.)*)"$')

# Envoi sans topic : Spring prend celui du modèle, donné par la configuration ou par setDefaultTopic.
DEFAULT_TOPIC = "topic par défaut du KafkaTemplate"
DEFAULT_TOPIC_PROPERTY = "spring.kafka.template.default-topic"

MAX_ARGS_SCAN = 4000
# Chaînes d'abord : un « // » dans une chaîne n'ouvre pas un commentaire. Quantificateurs possessifs, sans retour arrière.
_STRING_OR_COMMENT_RE = re.compile(
    r'''"(?:\\.?|[^"\\\n])*+["\n]?|'(?:\\.?|[^'\\\n])*+['\n]?|//[^\n]*+|/\*.*?(?:\*/|\Z)''', re.DOTALL
)
_NOT_NEWLINE_RE = re.compile(r"[^\n]")


def blank_java_comments(text: str) -> str:
    """Remplace les commentaires par des espaces, positions et sauts de ligne conservés.

    Un ``template.send("x", …)`` commenté n'envoie rien : le lire comme un producteur inventerait un
    topic.
    """
    return _STRING_OR_COMMENT_RE.sub(
        lambda m: _NOT_NEWLINE_RE.sub(" ", m.group()) if m.group().startswith("/") else m.group(), text)


def split_call_args(text: str, open_idx: int) -> list[str] | None:
    """Les arguments de l'appel dont la parenthèse ouvrante est à ``open_idx``, ou None si illisible."""
    args: list[str] = []
    depth = 0
    start = open_idx + 1
    i = start
    limit = min(len(text), open_idx + MAX_ARGS_SCAN)
    while i < limit:
        c = text[i]
        if c in "\"'":
            q = c
            i += 1
            while i < limit and text[i] != q:
                i += 2 if text[i] == "\\" else 1
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                last = text[start:i].strip()
                if last or args:
                    args.append(last)
                return args
            depth -= 1
        elif c == "," and depth == 0:
            args.append(text[start:i].strip())
            start = i + 1
        i += 1
    return None


def method_start(code: str, pos: int) -> int:
    """Le début du corps de méthode qui contient ``pos`` : la dernière accolade ouverte au niveau 1 → 2.

    Approché (une classe imbriquée élargit la fenêtre à elle), mais assez pour borner la recherche
    d'une variable locale à la méthode où elle est lue.
    """
    depth, start, i = 0, 0, 0
    while i < pos:
        c = code[i]
        if c in "\"'":
            q = c
            i += 1
            while i < pos and code[i] != q and code[i] != "\n":
                i += 2 if code[i] == "\\" else 1
        elif c == "{":
            depth += 1
            if depth == 2:
                start = i
        elif c == "}":
            depth -= 1
        i += 1
    return start


def _local_hop(code: str, window_start: int, pos: int, expr: str) -> tuple[str, str | None]:
    """Une variable locale est remplacée par ce qui lui a été affecté en dernier avant ``pos``."""
    expr = " ".join(expr.split())
    if not IDENT_RE.match(expr):
        return expr, None
    window = code[window_start:pos]
    assigned = None
    for m in re.finditer(r"\b(?:final\s+)?(?:String|var)\s+" + expr + r"\s*=\s*([^;]+);", window):
        assigned = " ".join(m.group(1).split())
    return (assigned, expr) if assigned else (expr, None)


def _kebab(camel: str) -> str:
    return re.sub(r"(?<=[a-z0-9])([A-Z])", r"-\1", camel).lower()


def normalize_property(name: str) -> str:
    """La forme relâchée de Spring : ``audit-history-topic`` = ``auditHistoryTopic`` = ``audit_history_topic``."""
    return re.sub(r"[-_]", "", name).lower()


def value_reference(raw: str) -> dict[str, Any]:
    """``app.topic:orders`` (dans ``${…}``) → la clé, et le nom employé quand rien ne la définit."""
    prop, _, default = raw.partition(":")
    return {"property": prop.strip(), **({"default": default.strip()} if TOPIC_NAME_RE.match(default.strip()) else {})}


def _field_value(code: str, name: str) -> str | None:
    """Ce qu'une classe Java donne à un champ, si elle ne le donne qu'une fois (déclaration ou ``this.x = …``)."""
    field_re = rf"(?:\bthis\s*\.\s*|\b(?:private|protected|public|final|static)\s+(?:[\w.]+\s+)*?String\s+){re.escape(name)}\s*=(?!=)\s*([^;]+);"
    values = {" ".join(m.group(1).split()) for m in re.finditer(field_re, code)}
    return next(iter(values)) if len(values) == 1 else None


def _is_parameter(code: str, pos: int, name: str) -> bool:
    """Vrai si ``name`` est un paramètre de la méthode qui contient ``pos`` : il masque le champ du même nom."""
    header = re.split(r"[;{}]", code[max(0, (start := method_start(code, pos)) - 1000):start])[-1]
    return bool(re.search(rf"\bstring\s+{re.escape(name)}\b", header, re.I))


def _topic_details(expr: str, consts: dict[str, str], value_fields: dict[str, str]) -> dict[str, Any]:
    expr = " ".join(expr.split())
    if expr == DEFAULT_TOPIC:
        return {"topic_expression": expr, "property": DEFAULT_TOPIC_PROPERTY}
    m_lit = LITERAL_RE.match(expr)
    if m_lit:
        value = m_lit.group(1)
        if TOPIC_NAME_RE.match(value):
            return {"topic": value}
        return {"topic_expression": redact_text(expr).text[:120]}
    ident = expr.rsplit(".", 1)[-1] if re.fullmatch(r"[\w.]+", expr) else ""
    if ident and ident in consts and TOPIC_NAME_RE.match(consts[ident]):
        return {"topic": consts[ident], "constant": ident}
    details: dict[str, Any] = {"topic_expression": redact_text(expr).text[:120]}
    if ident and ident in value_fields:
        details.update(value_reference(value_fields[ident]))
    else:
        m_get = GETTER_TOPIC_RE.search(expr)
        if m_get:
            details["property_hint"] = _kebab(m_get.group(1))
        elif ident and ident.lower() in ("topic", "topicname", "desttopic", "targettopic"):
            details["property_hint"] = "topic"
    return details


def _enclosing_java_method(code: str, pos: int) -> str | None:
    """Nom de la méthode Java englobant ``pos`` (via ``method_start``), ou None."""
    ms = method_start(code, pos)
    if ms <= 0:
        return None
    header = code[max(0, ms - 260):ms].rstrip(" \t\r\n{")
    m_all = list(re.finditer(r"\b([A-Za-z_]\w*)\s*\([^;{}()]*\)\s*(?:throws\s+[\w.,\s]+)?$", header))
    if m_all:
        name = m_all[-1].group(1)
        if name not in ("if", "for", "while", "switch", "catch", "synchronized", "try"):
            return name
    return None


def _annotated_java_method(code: str, pos: int) -> str | None:
    """Nom de la méthode Java immédiatement après une annotation comme ``@SendTo``."""
    m = re.search(r"\b([A-Za-z_]\w*)\s*\(", code[pos : min(len(code), pos + 400)])
    while m and m.group(1) in (
        "SendTo", "KafkaListener", "StreamListener", "Transactional",
        "Timed", "Retryable", "RetryableTopic", "Override", "SuppressWarnings",
    ):
        nxt = code.find(")", pos + m.end() - 1)
        if nxt < 0:
            break
        pos = nxt + 1
        m = re.search(r"\b([A-Za-z_]\w*)\s*\(", code[pos : min(len(code), pos + 400)])
    return m.group(1) if m else None


_SERIALIZER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Avro", re.compile(r"\bKafkaAvro(?:Serializer|Deserializer)\b|io\.confluent\.kafka\.serializers\.KafkaAvro", re.I)),
    ("Protobuf", re.compile(r"\bKafkaProtobuf(?:Serializer|Deserializer)\b", re.I)),
    ("JSON", re.compile(r"\bJson(?:Serializer|Deserializer)\b|KafkaJson(?:Schema)?(?:Serializer|Deserializer)", re.I)),
    ("String", re.compile(r"\bString(?:Serializer|Deserializer)\b", re.I)),
    ("Schema Registry", re.compile(r"\bSchemaRegistryClient\b|Confluent\.SchemaRegistry|schema\.registry\.url", re.I)),
)


def extract_kafka_serialization(text: str) -> list[str]:
    """Détecte les sérialiseurs / désérialiseurs Kafka et l'usage de Schema Registry dans un fichier."""
    return [label for label, pat in _SERIALIZER_PATTERNS if pat.search(text)]


def extract_java_producer_topics(text: str, symbol: str, rel: str) -> list[dict[str, Any]]:
    """Les envois Kafka d'un fichier Java, un par site d'appel (avec clé de partitionnement & méthode englobante)."""
    if not KAFKA_IMPORT_RE.search(text) and "ProducerRecord" not in text and "KafkaTemplate" not in text:
        return []
    code = blank_java_comments(text)
    consts = {m.group(1): m.group(2) for m in STRING_CONST_RE.finditer(code)}
    value_fields = {m.group(2): m.group(1) for m in VALUE_FIELD_RE.finditer(code)}
    found: list[tuple[int, str, str]] = []
    extra_by_pos: dict[tuple[int, str], dict[str, Any]] = {}

    for m in PRODUCER_RECORD_RE.finditer(code):
        args = split_call_args(code, m.end() - 1)
        if args:
            found.append((m.start(), "ProducerRecord", args[0]))
            if len(args) == 2:
                extra_by_pos[(m.start(), "ProducerRecord")] = {"has_partition_key": False}
            elif len(args) == 3:
                k_expr = " ".join(args[1].split())
                extra_by_pos[(m.start(), "ProducerRecord")] = {
                    "has_partition_key": k_expr != "null",
                    **({"partition_key": redact_text(k_expr).text[:80]} if k_expr != "null" else {}),
                }
            elif len(args) >= 4:
                k_expr = " ".join(args[2].split())
                extra_by_pos[(m.start(), "ProducerRecord")] = {
                    "has_partition_key": k_expr != "null",
                    **({"partition_key": redact_text(k_expr).text[:80]} if k_expr != "null" else {}),
                }

    templates = {m.group(1) for m in TEMPLATE_DECL_RE.finditer(code)}
    headers = [(m.start(), args[1]) for m in HEADER_TOPIC_RE.finditer(code) if len(args := split_call_args(code, m.start(1)) or []) > 1]
    found += [(pos, "KafkaHeaders.TOPIC", expr) for pos, expr in headers]
    for m in re.finditer(r"\b(\w+)\s*\.\s*sendDefault\s*\(", code):
        if m.group(1) in templates and not SET_DEFAULT_TOPIC_RE.search(code):
            found.append((m.start(), "KafkaTemplate.sendDefault", DEFAULT_TOPIC))
    for m in SEND_CALL_RE.finditer(code):
        receiver = m.group(1)
        # KafkaTemplate.send(topic, …) a le topic en tête ; KafkaProducer.send(record[, callback])
        # jamais. Un récepteur nommé « producer » est donc lu par son ProducerRecord, pas ici.
        if receiver not in templates and (_OTHER_TEMPLATE_RE.search(receiver) or not (re.search(r"template", receiver, re.I) or (re.search(r"kafka", receiver, re.I) and not re.search(r"producer", receiver, re.I)))):
            continue
        args = split_call_args(code, m.end() - 1)
        if args and len(args) == 1 and args[0] and receiver in templates and not (headers or "ProducerRecord" in code or SET_DEFAULT_TOPIC_RE.search(code)):
            found.append((m.start(), "KafkaTemplate.send", DEFAULT_TOPIC))
        if not args or len(args) < 2 or args[0].startswith(("new ", "MessageBuilder")):
            continue
        found.append((m.start(), "KafkaTemplate.send", args[0]))
        if len(args) == 2:
            extra_by_pos[(m.start(), "KafkaTemplate.send")] = {"has_partition_key": False}
        else:
            k_expr = " ".join(args[1].split())
            extra_by_pos[(m.start(), "KafkaTemplate.send")] = {
                "has_partition_key": k_expr != "null",
                **({"partition_key": redact_text(k_expr).text[:80]} if k_expr != "null" else {}),
            }

    for m in SET_DEFAULT_TOPIC_RE.finditer(code):
        args = split_call_args(code, m.end() - 1)
        if args:
            found.append((m.start(), "KafkaTemplate.setDefaultTopic", args[0]))

    if KAFKA_IMPORT_RE.search(code):
        for m in SEND_TO_RE.finditer(code):
            ann_method = _annotated_java_method(code, m.end())
            if ann_method:
                extra_by_pos[(m.start(), "@SendTo")] = {"enclosing_method": ann_method}
            literals = re.findall(r'"((?:[^"\\]|\\.)*)"', m.group(1))
            if literals:
                found.extend((m.start(), "@SendTo", f'"{lit}"') for lit in literals)
            elif m.group(1).strip():
                found.append((m.start(), "@SendTo", m.group(1).strip()))

    if STREAMS_IMPORT_RE.search(code):
        for m in STREAMS_SINK_RE.finditer(code):
            args = split_call_args(code, m.end() - 1)
            # Un nom, une constante ou « Topics.X.name() » : seul le littéral était lu, le reste se perdait sans être dit.
            if args and (LITERAL_RE.match(args[0]) or m.group(1) != "repartition" and re.fullmatch(r"[\w.]+(?:\(\s*\))?", args[0]) and not args[0].endswith(".class")):
                found.append((m.start(), f"KStream.{m.group(1)}", args[0]))

    return _entries("kafka_producer", found, code, text, symbol, rel, consts, value_fields, extra_by_pos=extra_by_pos)


# --- Types des messages ---------------------------------------------------------------------------
#
# Le type de la valeur, lu dans les génériques d'un client (``KafkaTemplate<String, OrderEvent>``),
# d'un ``ProducerRecord<…>`` ou dans le paramètre d'un écouteur. Un type sans information (String,
# byte[], une variable de type) n'est pas rendu : il ne dit rien de l'événement échangé.

CLIENT_DECL_RE = re.compile(
    r"\b(?:KafkaTemplate|KafkaOperations|KafkaProducer|Producer|KafkaConsumer|Consumer"
    r"|ReactiveKafkaProducerTemplate|ReactiveKafkaConsumerTemplate)\s*<"
)
UNINFORMATIVE_TYPES = {"String", "Object", "byte[]", "Bytes", "?", "GenericRecord", "JsonNode", "Void"}
WRAPPER_TYPES = ("ConsumerRecord", "ConsumerRecords", "Message", "List", "Collection", "ProducerRecord",
                 "Mono", "Flux", "Optional", "KStream", "KTable", "GlobalKTable")


def _generic_args(code: str, open_idx: int) -> tuple[list[str], int] | None:
    """Les arguments du générique ouvert à ``open_idx`` (``<``), et l'index après le ``>`` fermant."""
    depth, start, args = 0, open_idx + 1, []
    for i in range(open_idx + 1, min(len(code), open_idx + 300)):
        c = code[i]
        if c == "<":
            depth += 1
        elif c == ">":
            if depth == 0:
                args.append(code[start:i].strip())
                return args, i + 1
            depth -= 1
        elif c == "," and depth == 0:
            args.append(code[start:i].strip())
            start = i + 1
        elif c in ";(){}=":
            return None
    return None


def message_type(raw: str) -> str | None:
    """``ConsumerRecord<String, shop.OrderEvent>`` → ``OrderEvent`` ; rien pour un type sans information."""
    t = " ".join(raw.split())
    t = re.sub(r"^(?:final\s+)?(?:@\w+(?:\([^)]*\))?\s+)*", "", t)
    t = re.sub(r"^\?\s+extends\s+", "", t)
    for _ in range(3):
        m = re.match(r"^([\w.]+)\s*<(.*)>$", t)
        if not m or m.group(1).rsplit(".", 1)[-1] not in WRAPPER_TYPES:
            break
        inner = _generic_args(t, t.index("<"))
        if not inner:
            return None
        t = inner[0][-1]
        t = re.sub(r"^\?\s+extends\s+", "", t)
    t = t.rsplit(".", 1)[-1] if "<" not in t else t
    if not t or t in UNINFORMATIVE_TYPES or re.fullmatch(r"[A-Z]", t):
        return None
    return t


def typed_client_variables(code: str) -> dict[str, str]:
    """Variable (champ ou paramètre) d'un client Kafka → type de ses valeurs."""
    out: dict[str, str] = {}
    for m in CLIENT_DECL_RE.finditer(code):
        parsed = _generic_args(code, m.end() - 1)
        if not parsed or len(parsed[0]) < 2:
            continue
        m_var = re.match(r"\s*(\w+)\s*[;=,)]", code[parsed[1]:])
        value = message_type(parsed[0][-1])
        if m_var and value:
            out[m_var.group(1)] = value
    return out


def _call_message_type(code: str, pos: int, typed: dict[str, str]) -> str | None:
    """Le type de valeur d'un appel : son ``ProducerRecord<…>`` explicite, sa déclaration, ou son client."""
    m_rec = PRODUCER_RECORD_RE.match(code, pos)
    if m_rec:
        lt = code.find("<", pos, m_rec.end())
        parsed = _generic_args(code, lt) if lt >= 0 else None
        if parsed and len(parsed[0]) >= 2:
            return message_type(parsed[0][-1])
        m_decl = re.search(r"ProducerRecord\s*<([^;=]*)>\s+\w+\s*=\s*$", code[max(0, pos - 200):pos])
        if m_decl:
            args = _generic_args("<" + m_decl.group(1) + ">", 0)
            return message_type(args[0][-1]) if args and len(args[0]) >= 2 else None
        return None
    m_recv = re.match(r"(\w+)", code[pos:])
    return typed.get(m_recv.group(1)) if m_recv else None


def listener_message_type(text: str, line: int, annotation: str = "KafkaListener") -> str | None:
    """Le type du premier paramètre utile de la méthode annotée (``@KafkaListener`` par défaut) à partir de ``line``."""
    code = blank_java_comments(text)
    offset = sum(len(ln) + 1 for ln in code.splitlines()[: max(0, line - 1)])
    m_ann = re.compile(rf"@{annotation}\s*\(").search(code, offset)
    if not m_ann or m_ann.start() - offset > 2000:
        return None
    ann_args = split_call_args(code, m_ann.end() - 1)
    if ann_args is None:
        return None
    # Fin de l'annotation : la parenthèse fermante qui suit ses arguments.
    depth, i = 0, m_ann.end() - 1
    while i < len(code):
        if code[i] == "(":
            depth += 1
        elif code[i] == ")":
            depth -= 1
            if depth == 0:
                break
        i += 1
    m_method = re.compile(r"\b(\w+)\s*\(").search(code, i + 1)
    while m_method and m_method.group(1) in ("KafkaListener", "StreamListener", "SendTo", "Transactional", "Timed", "Retryable",
                                             "RetryableTopic", "KafkaHandler", "Override", "Valid", "Payload"):
        close = split_call_args(code, m_method.end() - 1)
        nxt = code.find(")", m_method.end()) if close is not None else -1
        m_method = re.compile(r"\b(\w+)\s*\(").search(code, nxt + 1) if nxt >= 0 else None
    params: list[str] = []
    # split_call_args ignore les chevrons : « Map<String, X> » revient en deux morceaux, recollés ici.
    for piece in (split_call_args(code, m_method.end() - 1) or []) if m_method else []:
        if params and params[-1].count("<") > params[-1].count(">"):
            params[-1] += ", " + piece
        else:
            params.append(piece)
    for param in params:
        if re.search(r"@Header|\bAcknowledgment\b|\bConsumer\s*<|\bConsumer\b\s+\w+$", param):
            continue
        parts = param.rsplit(None, 1)
        if len(parts) == 2:
            return message_type(parts[0])
    return None


def _entries(
    kind: str,
    found: list[tuple[int, str, str]],
    code: str,
    text: str,
    symbol: str,
    rel: str,
    consts: dict[str, str],
    value_fields: dict[str, str],
    extra_by_pos: dict[tuple[int, str], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    typed = typed_client_variables(code)
    for pos, call, expr in sorted(found):
        ln = text[:pos].count("\n") + 1
        m_pat = PATTERN_RE.match(expr)
        if m_pat:
            details: dict[str, Any] = {"call": call, "topic_pattern": m_pat.group(1)}
        else:
            resolved, variable = _local_hop(code, method_start(code, pos), pos, expr)
            details = {"call": call, **_topic_details(resolved, consts, value_fields)}
            name = resolved.removeprefix("this.")
            if "topic" not in details and "property" not in details and IDENT_RE.match(name) and not _is_parameter(code, pos, name):
                given = _field_value(code, name)
                hop = _topic_details(given, consts, value_fields) if given and given != name else {}
                if hop.keys() & {"topic", "property", "property_hint"}:
                    details = {"call": call, **hop}
                    variable, resolved = name, given or name
            if variable and resolved != variable:
                details["variable"] = variable
        value_type = _call_message_type(code, pos, typed)
        if value_type:
            details["message_type"] = value_type
        entry: dict[str, Any] = {
            "kind": kind,
            "symbol": symbol,
            "path": rel,
            "start_line": ln,
            "end_line": ln,
            "details": details,
        }
        if extra_by_pos and (pos, call) in extra_by_pos:
            entry.update(extra_by_pos[(pos, call)])
        if "enclosing_method" not in entry:
            enc = _enclosing_java_method(code, pos)
            if enc:
                entry["enclosing_method"] = enc
        entries.append(entry)
    return entries


def _consumer_sources(code: str, pos: int, arg: str) -> list[str]:
    """Ce que lit un ``subscribe``/``assign`` : les topics de sa collection, ou d'où vient sa variable."""
    arg = " ".join(arg.split())
    if PATTERN_RE.match(arg):
        return [arg]
    m_coll = COLLECTION_RE.match(arg)
    if m_coll:
        elements = split_call_args(arg, m_coll.end() - 1) or []
        out: list[str] = []
        for el in elements:
            m_tp = TOPIC_PARTITION_RE.match(el)
            tp_args = split_call_args(el, m_tp.end() - 1) if m_tp else None
            out.append(tp_args[0] if tp_args else el)
        if out:
            return out
    # Une variable de partitions : le topic est celui de partitionsFor(…) ou de new TopicPartition(…)
    # dans la même méthode. pi.topic() reprend le topic de partitionsFor : il n'en nomme pas d'autre.
    start = method_start(code, pos)
    window = code[start:pos]
    sources: list[str] = []
    for rx in (PARTITIONS_FOR_RE, TOPIC_PARTITION_RE):
        for m in rx.finditer(window):
            args = split_call_args(window, m.end() - 1)
            if args and args[0] and not re.search(r"\.\s*topic\s*\(\s*\)$", args[0]) and args[0] not in sources:
                sources.append(args[0])
    return sources or [arg]


def _is_replay(code: str, pos: int) -> bool:
    """Vrai si l'``assign`` à ``pos`` relit un topic depuis une position choisie, sans rien valider.

    C'est la lecture d'un topic de stockage (état restauré au démarrage, journal consulté) : il n'y a ni boucle de
    traitement, ni message à rejeter, ni position de groupe à tenir.
    """
    after = code[pos:]
    end = re.search(r"\n[ \t]{0,4}\}", after)  # fin de la méthode, selon l'indentation usuelle
    body = after[: end.start()] if end else after
    return bool(re.search(r"\bseek(?:ToBeginning)?\s*\(", body)) and not re.search(r"\bcommit(?:Sync|Async)\s*\(", code)


def extract_java_consumer_topics(text: str, symbol: str, rel: str) -> list[dict[str, Any]]:
    """Les lectures Kafka d'un fichier Java : ``subscribe``/``assign`` d'un consommateur, sources Streams."""
    if not KAFKA_IMPORT_RE.search(text):
        return []
    code = blank_java_comments(text)
    consts = {m.group(1): m.group(2) for m in STRING_CONST_RE.finditer(code)}
    value_fields = {m.group(2): m.group(1) for m in VALUE_FIELD_RE.finditer(code)}
    found: list[tuple[int, str, str]] = []
    declared = {m.group(1) for m in CONSUMER_DECL_RE.finditer(code)}
    for m in CONSUMER_CALL_RE.finditer(code):
        # Flux.subscribe, Observable.subscribe… : seul un récepteur nommé consommateur est lu.
        if not re.search(r"consumer", m.group(1), re.I) and m.group(1) not in declared:
            continue
        args = split_call_args(code, m.end() - 1)
        if not args or not args[0]:
            continue
        for src in _consumer_sources(code, m.start(), args[0]):
            found.append((m.start(), f"consumer.{m.group(2)}", src))
    if STREAMS_IMPORT_RE.search(code):
        for m in STREAMS_SOURCE_RE.finditer(code):
            if not re.search(r"builder", m.group(1), re.I) and not re.search(rf"\bStreamsBuilder\s+{m.group(1)}\b", code):
                continue
            args = split_call_args(code, m.end() - 1)
            if args and args[0]:
                arg = " ".join(args[0].split())
                m_coll = COLLECTION_RE.match(arg)
                for src in (split_call_args(arg, m_coll.end() - 1) or [arg]) if m_coll else [arg]:
                    found.append((m.start(), f"StreamsBuilder.{m.group(2)}", src))
    container_groups: dict[int, dict[str, Any]] = {}
    for m in CONTAINER_PROPERTIES_RE.finditer(code):
        args = split_call_args(code, m.end() - 1)
        for src in _container_sources(args or []):
            found.append((m.start(), "ContainerProperties", src))
        container_groups[m.start()] = _container_group(code, m.start(), consts, value_fields)
    for m in CREATE_CONTAINER_RE.finditer(code):
        # Seul le récepteur nommé fabrique est lu : createContainer est un nom trop commun.
        if not re.search(r"factory", m.group(1), re.I):
            continue
        args = split_call_args(code, m.end() - 1)
        for src in _container_sources(args or []):
            found.append((m.start(), "ListenerContainerFactory.createContainer", src))
        container_groups[m.start()] = _container_group(code, m.start(), consts, value_fields)
    entries = _entries("kafka_consumer", found, code, text, symbol, rel, consts, value_fields)
    replays = {text[:pos].count("\n") + 1 for pos, call, _ in found if call == "consumer.assign" and _is_replay(code, pos)}
    by_line = {text[:pos].count("\n") + 1: g for pos, g in container_groups.items() if g}
    for entry in entries:
        d = entry["details"]
        if d["call"] == "consumer.assign" and entry["start_line"] in replays:
            d["replay"] = True
        if d["call"] in ("ContainerProperties", "ListenerContainerFactory.createContainer"):
            group = by_line.get(entry["start_line"], {})
            if group.get("group"):
                d["group"] = group["group"]
            elif group:
                d["group_expression"] = group["group_expression"]
                if group.get("property"):
                    d["group_property"] = group["property"]
    return entries


def _container_sources(args: list[str]) -> list[str]:
    """Les topics d'un ``new ContainerProperties(…)`` / ``createContainer(…)`` : un par argument."""
    out: list[str] = []
    for arg in args:
        arg = " ".join(arg.split())
        if not arg:
            continue
        m_tp = TOPIC_PARTITION_RE.match(arg)
        if m_tp:
            tp_args = split_call_args(arg, m_tp.end() - 1)
            arg = tp_args[0] if tp_args else arg
        out.append(arg)
    return out


def method_end(code: str, start: int) -> int:
    """La fin du bloc ouvert à ``start`` (l'accolade de ``method_start``), ou la fin du texte."""
    depth, i = 0, start
    while i < len(code):
        c = code[i]
        if c in "\"'":
            q = c
            i += 1
            while i < len(code) and code[i] != q and code[i] != "\n":
                i += 2 if code[i] == "\\" else 1
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return len(code)


def _container_group(code: str, pos: int, consts: dict[str, str], value_fields: dict[str, str]) -> dict[str, Any]:
    """Le ``setGroupId(…)`` de la méthode qui déclare le conteneur, s'il n'y en a qu'un.

    Deux conteneurs dans la même méthode avec deux groupes : aucun n'est attribué, le groupe du service
    ou du fichier prend le relais comme pour un appel subscribe.
    """
    start = method_start(code, pos)
    window = code[start:method_end(code, start)] if start else ""
    exprs = set()
    for m in GROUP_SETTER_RE.finditer(window):
        args = split_call_args(window, m.end() - 1)
        if args and args[0]:
            exprs.add(" ".join(args[0].split()))
    if len(exprs) != 1:
        return {}
    return _group_details(next(iter(exprs)), consts, value_fields)


def extract_config_class_topic_defaults(text: str, rel: str) -> list[dict[str, Any]]:
    """Les valeurs par défaut des champs ``…Topic`` d'une classe ``@ConfigurationProperties``.

    C'est le nom qu'emploie l'application quand aucun fichier de configuration ne le redéfinit :
    sans lui, un envoi via ``getXxxTopic()`` resterait sans nom alors que le code le porte.
    """
    m_prefix = CONFIG_PREFIX_RE.search(text)
    if not m_prefix:
        return []
    out: list[dict[str, Any]] = []
    for m in TOPIC_FIELD_DEFAULT_RE.finditer(blank_java_comments(text)):
        prop = f"{m_prefix.group(1)}.{_kebab(m.group(1))}"
        ln = text[: m.start(1)].count("\n") + 1
        for entry in _config_entry(prop, m.group(2), rel, ln):
            entry["details"]["source"] = "java_default"
            out.append(entry)
    return out


_NON_TOPIC_PREFIX_KEYS = frozenset({
    "topicprefix",
    "topicpattern",
    "topiccount",
    "topicenabled",
    "topicautocreate",
    "topicpartitions",
    "topicreplication",
    "topicretention",
    "topicretentionms",
})
_NON_TOPIC_PARENT_LEAVES = frozenset({
    "bootstrap",
    "servers",
    "bootstrapservers",
    "group",
    "groupid",
    "protocol",
    "securityprotocol",
    "timeout",
    "enabled",
    "concurrency",
    "clientid",
    "serializer",
    "deserializer",
    "acks",
    "retries",
    "compression",
    "compressiontype",
})


def _is_topic_key(path: list[str]) -> bool:
    # Une clé YAML peut porter des points (``spring.cloud.stream.bindings:``) : elle est redécoupée.
    path = [q for p in path for q in p.split(".") if q]
    if not path:
        return False
    leaf = path[-1].lower()
    if leaf.endswith(("topic", "topics")):
        return True
    # Spring Cloud Stream : spring.cloud.stream.bindings.<canal>.destination
    if leaf == "destination" and "bindings" in [p.lower() for p in path]:
        return True
    norm_leaf = re.sub(r"[-_]", "", leaf)
    # Clés préfixées « topic... » (ex. dmk.listeners[0].topicLecture, topicEcriture, topicName, topic_in)
    if norm_leaf.startswith("topic") and len(norm_leaf) > 5 and norm_leaf not in _NON_TOPIC_PREFIX_KEYS:
        return True
    # Maps de topics dont la clé parente se termine par « topics » (ex. Kafka.ProducerTopics.EntreeConforme)
    if len(path) >= 2:
        parent = re.sub(r"[-_\[\]0-9]", "", path[-2].lower())
        if parent.endswith("topics") and norm_leaf not in _NON_TOPIC_PARENT_LEAVES:
            return True
    return False


def _resolve_composite_value(raw: str, props_ctx: dict[str, str]) -> str:
    """Résout les expressions Spring ``${cle}`` / ``${cle:defaut}`` y compris dans une chaîne composée."""
    val = raw.strip()
    if "${" not in val:
        return val
    for _ in range(4):
        if "${" not in val:
            break

        def _sub(match: re.Match[str]) -> str:
            key = normalize_property(match.group(1))
            default = match.group(2)
            if key in props_ctx and props_ctx[key]:
                return props_ctx[key]
            if default is not None and default.strip():
                return default.strip()
            return match.group(0)

        new_val = _INLINE_PLACEHOLDER_RE.sub(_sub, val)
        if new_val == val:
            break
        val = new_val
    return val


def _flatten_yaml_scalars(node: yaml.Node, path: list[str], out: dict[str, str]) -> None:
    if isinstance(node, yaml.MappingNode):
        for k_node, v_node in node.value:
            if isinstance(k_node, yaml.ScalarNode):
                _flatten_yaml_scalars(v_node, [*path, str(k_node.value)], out)
    elif isinstance(node, yaml.ScalarNode) and node.tag.endswith(":str") and path:
        val = str(node.value).strip()
        if val and val.lower() not in _PLACEHOLDER_DUMMY_VALUES:
            out[normalize_property(".".join(path))] = val


def _yaml_doc_profiles(node: yaml.Node) -> set[str]:
    """Profils déclarés via ``spring.config.activate.on-profile`` ou ``spring.profiles``."""
    profiles: set[str] = set()

    def _walk(n: yaml.Node, path: list[str]) -> None:
        if isinstance(n, yaml.MappingNode):
            for k_node, v_node in n.value:
                if isinstance(k_node, yaml.ScalarNode):
                    _walk(v_node, [*path, str(k_node.value)])
        else:
            key = ".".join(path).lower()
            if key in ("spring.config.activate.on-profile", "spring.profiles"):
                if isinstance(n, yaml.ScalarNode):
                    for tok in re.split(r"[,\s|&!]+", str(n.value)):
                        if tok.strip():
                            profiles.add(tok.strip())
                elif isinstance(n, yaml.SequenceNode):
                    for item in n.value:
                        if isinstance(item, yaml.ScalarNode) and str(item.value).strip():
                            profiles.add(str(item.value).strip())

    _walk(node, [])
    return profiles


def _extract_yaml_docs_with_context(text: str, profile: str | None = None) -> list[tuple[yaml.Node, dict[str, str]]]:
    """Sépare les documents YAML (``---``), gère les profils Spring et fusionne le contexte de résolution."""
    docs: list[tuple[yaml.Node, set[str], dict[str, str]]] = []
    try:
        for doc in yaml.compose_all(text, Loader=yaml.SafeLoader):
            if doc is None:
                continue
            profs = _yaml_doc_profiles(doc)
            flat: dict[str, str] = {}
            _flatten_yaml_scalars(doc, [], flat)
            docs.append((doc, profs, flat))
    except yaml.YAMLError:
        return []

    default_ctx: dict[str, str] = {}
    for _, profs, flat in docs:
        if not profs:
            default_ctx.update(flat)

    if profile:
        selected = [(d, {**default_ctx, **flat}) for d, profs, flat in docs if profile in profs]
        if selected:
            return selected
        return [(d, {**default_ctx, **flat}) for d, profs, flat in docs if not profs]

    return [(d, {**default_ctx, **flat}) for d, _, flat in docs]


def _config_entry(prop: str, raw: str, rel: str, line: int, props_ctx: dict[str, str] | None = None) -> list[dict[str, Any]]:
    raw = raw.strip()
    if raw.lower() in _PLACEHOLDER_DUMMY_VALUES:
        return []
    resolved = _resolve_composite_value(raw, props_ctx) if props_ctx else raw
    if resolved.lower() in _PLACEHOLDER_DUMMY_VALUES:
        return []
    base = {"kind": "kafka_topic_config", "symbol": prop, "path": rel, "start_line": line, "end_line": line}
    m_ph = PLACEHOLDER_RE.match(raw)
    if m_ph:
        ph_key = normalize_property(m_ph.group(1))
        if props_ctx and ph_key in props_ctx and props_ctx[ph_key]:
            resolved_ph = _resolve_composite_value(props_ctx[ph_key], props_ctx)
            names = [t.strip() for t in resolved_ph.split(",") if t.strip()]
            if names and all(TOPIC_NAME_RE.match(t) for t in names):
                return [{**base, "details": {"property": prop, "topic": t, "placeholder": raw}} for t in names]
        default = (m_ph.group(2) or "").strip()
        if default and default.lower() not in _PLACEHOLDER_DUMMY_VALUES and all(TOPIC_NAME_RE.match(t.strip()) for t in default.split(",")):
            return [
                {**base, "details": {"property": prop, "topic": t.strip(), "placeholder": raw, "default_only": True}}
                for t in default.split(",")
            ]
        return [{**base, "details": {"property": prop, "topic_expression": redact_text(raw).text[:120]}}]
    if resolved != raw and "${" not in resolved:
        names = [t.strip() for t in resolved.split(",") if t.strip()]
        if names and all(TOPIC_NAME_RE.match(t) for t in names):
            return [
                {**base, "details": {"property": prop, "topic": t, "placeholder": raw}}
                for t in names
            ]
    names = [t.strip() for t in raw.split(",") if t.strip()]
    if names and all(TOPIC_NAME_RE.match(t) for t in names):
        return [{**base, "details": {"property": prop, "topic": t}} for t in names]
    if "${" in raw:
        return [{**base, "details": {"property": prop, "topic_expression": redact_text(raw).text[:120]}}]
    return []


def _walk_yaml(node: yaml.Node, path: list[str], rel: str, out: list[dict[str, Any]], props_ctx: dict[str, str] | None = None) -> None:
    if isinstance(node, yaml.MappingNode):
        for k_node, v_node in node.value:
            if isinstance(k_node, yaml.ScalarNode):
                _walk_yaml(v_node, [*path, str(k_node.value)], rel, out, props_ctx)
    elif isinstance(node, yaml.SequenceNode):
        if _is_topic_key(path):
            for item in node.value:
                if isinstance(item, yaml.ScalarNode) and item.tag.endswith(":str"):
                    out.extend(_config_entry(".".join(path), item.value, rel, item.start_mark.line + 1, props_ctx))
        else:
            for idx, item in enumerate(node.value):
                _walk_yaml(item, [*path, f"[{idx}]"], rel, out, props_ctx)
    elif isinstance(node, yaml.ScalarNode) and node.tag.endswith(":str") and _is_topic_key(path):
        out.extend(_config_entry(".".join(path), node.value, rel, node.start_mark.line + 1, props_ctx))


def extract_yaml_topics(text: str, rel: str, profile: str | None = None) -> list[dict[str, Any]]:
    """Les topics d'un ``application*.yml``, multi-documents/profils Spring et interpolations composées compris."""
    out: list[dict[str, Any]] = []
    for doc, ctx in _extract_yaml_docs_with_context(text, profile=profile):
        _walk_yaml(doc, [], rel, out, ctx)
    return out


def extract_properties_topics(text: str, rel: str) -> list[dict[str, Any]]:
    """Les topics d'un ``application*.properties``."""
    out: list[dict[str, Any]] = []
    for ln, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s or s[0] in "#!":
            continue
        m = re.match(r"^([^=:\s]+)\s*[=:]\s*(.*)$", s)
        if not m:
            continue
        key = m.group(1)
        if _is_topic_key(re.split(r"\.", key)):
            out.extend(_config_entry(key, m.group(2), rel, ln))
    return out


_INDEXED_PROP_RE = re.compile(r"(?:\[\d+\]|\.\d+(?=\.))")


def _indexed_list_prefix(props: list[str]) -> str | None:
    """Retourne le préfixe commun si toutes les propriétés appartiennent à une même liste indexée (ex. `pjk.routage[*]`)."""
    prefixes: set[str] = set()
    for p in props:
        m = _INDEXED_PROP_RE.search(p)
        if not m:
            return None
        prefixes.add(p[: m.start()].rstrip(".").lower())
    return next(iter(prefixes)) if len(prefixes) == 1 else None


def resolve_code_topics(entries: list[dict[str, Any]], service_of: Callable[[str], str]) -> None:
    """Relie les envois et lectures non littéraux à la valeur de configuration qui les nomme, dans le même service.

    N'écrit ``topic`` que si une seule valeur correspond : deux candidats, c'est une ambiguïté à
    montrer (``candidates``), pas un choix à faire à la place du lecteur — sauf lorsque tous les
    candidats proviennent d'une même liste de routage indexée (ex. ``pjk.routage.0.topic``,
    ``pjk.routage.1.topic``), auquel cas ``topics`` recense la liste complète routée dynamiquement.
    """
    config_entries = [e for e in entries if e.get("kind") == "kafka_topic_config" and "topic" in e["details"]]
    # Une valeur de fichier de configuration l'emporte sur le défaut de la classe pour la même propriété.
    overridden = {
        (service_of(e["path"]), normalize_property(e["details"]["property"]))
        for e in config_entries
        if e["details"].get("source") != "java_default"
    }
    config: dict[tuple[str, str], list[dict[str, Any]]] = {}
    repo_config: dict[str, list[dict[str, Any]]] = {}
    for e in config_entries:
        key = (service_of(e["path"]), normalize_property(e["details"]["property"]))
        if e["details"].get("source") == "java_default" and key in overridden:
            continue
        prop = e["details"]["property"]
        svc = service_of(e["path"])
        norm_prop = normalize_property(prop)
        config.setdefault((svc, norm_prop), []).append(e)
        repo_config.setdefault(norm_prop, []).append(e)
        leaf = normalize_property(prop.rsplit(".", 1)[-1])
        config.setdefault((svc, "leaf:" + leaf), []).append(e)

    for e in entries:
        d = e.get("details", {})
        if e.get("kind") not in ("kafka_producer", "kafka_consumer") or "topic" in d or "topics" in d or "topic_pattern" in d:
            continue
        svc = service_of(e["path"])
        if "property" in d:
            norm_p = normalize_property(d["property"])
            matches = config.get((svc, norm_p), []) or repo_config.get(norm_p, [])
        elif "property_hint" in d:
            matches = config.get((svc, "leaf:" + normalize_property(d["property_hint"])), [])
        else:
            continue
        topics = sorted({m["details"]["topic"] for m in matches})
        if len(topics) == 1:
            src = matches[0]
            d["topic"] = topics[0]
            d["resolved_via"] = f"{src['path']}:{src['start_line']} {src['details']['property']}"
        elif len(topics) > 1:
            idx_prefix = _indexed_list_prefix([m["details"]["property"] for m in matches])
            if idx_prefix:
                d["topics"] = topics
                d["resolved_via"] = f"indexed_config_list:{idx_prefix} ({len(topics)} topics)"
            else:
                d["candidates"] = topics
        elif d.get("default"):
            d["topic"], d["default_only"] = d["default"], True


def is_application_config(path: Path) -> bool:
    return path.name.lower().startswith("application") and path.suffix.lower() in (".yml", ".yaml", ".properties")


# Ancien nom, gardé pour les appelants existants.
resolve_producer_topics = resolve_code_topics


# --- Groupes de consommateurs -------------------------------------------------------------------
#
# Un service du code ne se relie à ce qu'un cluster montre que par son groupe : le cluster connaît
# des groupes, pas des classes. Un identifiant calculé (préfixe + session, par exemple) reste une
# expression : le deviner donnerait un nom qu'aucun cluster ne porte.

GROUP_NAME_RE = re.compile(r"^[A-Za-z0-9._:-]{1,249}$")
GROUP_KEY_RE = re.compile(
    r"(ConsumerConfig\s*\.\s*GROUP_ID_CONFIG|StreamsConfig\s*\.\s*APPLICATION_ID_CONFIG"
    r'|"group\.id"|"application\.id")\s*,'
)
GROUP_SETTER_RE = re.compile(r"\.\s*(?:set)?[gG]roupId\s*\(")
LISTENER_GROUP_RE = re.compile(r'\bgroupId\s*=\s*"([^"]*)"')
LISTENER_ID_RE = re.compile(r'(?<![\w.])id\s*=\s*"([^"]*)"')


def listener_group(annotation: str) -> str | None:
    """Le groupe d'un ``@KafkaListener`` : ``groupId``, sinon ``id`` tant que ``idIsGroup`` n'est pas faux."""
    m = LISTENER_GROUP_RE.search(annotation)
    if m and m.group(1).strip():
        return m.group(1).strip()
    if re.search(r"\bidIsGroup\s*=\s*false\b", annotation):
        return None
    m_id = LISTENER_ID_RE.search(annotation)
    return m_id.group(1).strip() if m_id and m_id.group(1).strip() else None


LISTENER_GROUP_CONST_RE = re.compile(r"\bgroupId\s*=\s*([A-Za-z_$][\w$.]*)")


def listener_group_constant(annotation: str) -> str | None:
    """``groupId = Groups.BILLING`` : la référence, à résoudre dans le dépôt, jamais un nom de groupe en soi."""
    m = LISTENER_GROUP_CONST_RE.search(annotation)
    return m.group(1) if m else None


def _group_details(expr: str, consts: dict[str, str], value_fields: dict[str, str]) -> dict[str, Any]:
    expr = " ".join(expr.split())
    m_lit = LITERAL_RE.match(expr)
    if m_lit and GROUP_NAME_RE.match(m_lit.group(1)):
        return {"group": m_lit.group(1)}
    ident = expr.rsplit(".", 1)[-1] if re.fullmatch(r"[\w.]+", expr) else ""
    if ident and ident in consts and GROUP_NAME_RE.match(consts[ident]):
        return {"group": consts[ident], "constant": ident}
    details: dict[str, Any] = {"group_expression": redact_text(expr).text[:120]}
    if ident and ident in value_fields:
        details["property"] = value_reference(value_fields[ident])["property"]
    return details


def extract_java_consumer_groups(text: str, symbol: str, rel: str) -> list[dict[str, Any]]:
    """Les ``group.id`` / ``application.id`` posés dans le code : ``props.put(…)``, ``.groupId(…)``."""
    if not KAFKA_IMPORT_RE.search(text):
        return []
    code = blank_java_comments(text)
    consts = {m.group(1): m.group(2) for m in STRING_CONST_RE.finditer(code)}
    value_fields = {m.group(2): m.group(1) for m in VALUE_FIELD_RE.finditer(code)}
    out: list[dict[str, Any]] = []

    def add(pos: int, call: str, expr: str) -> None:
        ln = text[:pos].count("\n") + 1
        details = {"call": call, **_group_details(expr, consts, value_fields)}
        out.append({"kind": "kafka_consumer_group", "symbol": symbol, "path": rel,
                    "start_line": ln, "end_line": ln, "details": details})

    for m in GROUP_KEY_RE.finditer(code):
        open_idx = code.rfind("(", 0, m.start())
        args = split_call_args(code, open_idx) if open_idx >= 0 else []
        if len(args) >= 2 and args[1]:
            call = "application.id" if "APPLICATION" in m.group(1) or "application" in m.group(1) else "group.id"
            add(m.start(), call, args[1])
    for m in GROUP_SETTER_RE.finditer(code):
        args = split_call_args(code, m.end() - 1)
        if args and args[0]:
            add(m.start(), "groupId", args[0])
    return out


def _is_group_key(path: list[str]) -> bool:
    # Une clé YAML peut porter des points (``group.id: x``) : elle est redécoupée.
    low = [q for p in path for q in p.lower().split(".")]
    if not low:
        return False
    leaf = low[-1]
    if leaf in ("group-id", "groupid", "group_id") or low[-2:] == ["group", "id"]:
        return True
    if leaf == "group":
        if "bindings" in low:  # Spring Cloud Stream : bindings.<canal>.group
            return True
        if any(any(tok in seg for tok in ("listener", "consumer", "kafka", "dmk")) for seg in low[:-1]):
            return True
    return "streams" in low and (leaf in ("application-id", "applicationid") or low[-2:] == ["application", "id"])


def _group_config_entry(prop: str, raw: str, rel: str, line: int, props_ctx: dict[str, str] | None = None) -> list[dict[str, Any]]:
    raw = raw.strip()
    if raw.lower() in _PLACEHOLDER_DUMMY_VALUES:
        return []
    resolved = _resolve_composite_value(raw, props_ctx) if props_ctx else raw
    if resolved.lower() in _PLACEHOLDER_DUMMY_VALUES:
        return []
    base = {"kind": "kafka_group_config", "symbol": prop, "path": rel, "start_line": line, "end_line": line}
    m_ph = PLACEHOLDER_RE.match(raw)
    if m_ph:
        ph_key = normalize_property(m_ph.group(1))
        if props_ctx and ph_key in props_ctx and props_ctx[ph_key]:
            resolved_ph = _resolve_composite_value(props_ctx[ph_key], props_ctx)
            if GROUP_NAME_RE.match(resolved_ph):
                return [{**base, "details": {"property": prop, "group": resolved_ph, "placeholder": raw}}]
        default = (m_ph.group(2) or "").strip()
        if default and default.lower() not in _PLACEHOLDER_DUMMY_VALUES and GROUP_NAME_RE.match(default):
            return [{**base, "details": {"property": prop, "group": default, "placeholder": raw, "default_only": True}}]
        return [{**base, "details": {"property": prop, "group_expression": redact_text(raw).text[:120]}}]
    if resolved != raw and "${" not in resolved and GROUP_NAME_RE.match(resolved):
        return [{**base, "details": {"property": prop, "group": resolved, "placeholder": raw}}]
    if GROUP_NAME_RE.match(raw):
        return [{**base, "details": {"property": prop, "group": raw}}]
    if "${" in raw:
        return [{**base, "details": {"property": prop, "group_expression": redact_text(raw).text[:120]}}]
    return []


def _walk_yaml_groups(node: yaml.Node, path: list[str], rel: str, out: list[dict[str, Any]], props_ctx: dict[str, str] | None = None) -> None:
    if isinstance(node, yaml.MappingNode):
        for k_node, v_node in node.value:
            if isinstance(k_node, yaml.ScalarNode):
                _walk_yaml_groups(v_node, [*path, str(k_node.value)], rel, out, props_ctx)
    elif isinstance(node, yaml.SequenceNode):
        for idx, item in enumerate(node.value):
            _walk_yaml_groups(item, [*path, f"[{idx}]"], rel, out, props_ctx)
    elif isinstance(node, yaml.ScalarNode) and node.tag.endswith(":str") and _is_group_key(path):
        out.extend(_group_config_entry(".".join(path), node.value, rel, node.start_mark.line + 1, props_ctx))


def extract_yaml_groups(text: str, rel: str, profile: str | None = None) -> list[dict[str, Any]]:
    """Les groupes d'un ``application*.yml`` : ``spring.kafka.consumer.group-id``, ``bindings.*.group``…"""
    out: list[dict[str, Any]] = []
    for doc, ctx in _extract_yaml_docs_with_context(text, profile=profile):
        _walk_yaml_groups(doc, [], rel, out, ctx)
    return out


def extract_properties_groups(text: str, rel: str) -> list[dict[str, Any]]:
    """Les groupes d'un ``application*.properties``."""
    out: list[dict[str, Any]] = []
    for ln, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s or s[0] in "#!":
            continue
        m = re.match(r"^([^=:\s]+)\s*[=:]\s*(.*)$", s)
        if m and _is_group_key(m.group(1).split(".")):
            out.extend(_group_config_entry(m.group(1), m.group(2), rel, ln))
    return out


# --- Spring Cloud Stream, style fonctionnel ------------------------------------------------------

FUNCTION_DEFINITION_PROPS = {"springcloudfunctiondefinition", "springcloudstreamfunctiondefinition"}
FUNCTION_BEAN_RE = re.compile(
    r"@Bean\b(?:\s*\([^)]*\))?(?:\s+@\w+(?:\([^)]*\))?)*\s+(?:(?:public|protected|private|static)\s+)*"
    r"(?:java\.util\.function\.)?(Function|Consumer|Supplier|BiFunction|BiConsumer)\s*<"
)
BINDING_DESTINATION_RE = re.compile(r"(?:^|\.)bindings\.([^.]+)\.destination$", re.I)
BINDING_GROUP_RE = re.compile(r"(?:^|\.)bindings\.([^.]+)\.group$", re.I)
FUNCTIONAL_BINDING_RE = re.compile(r"^(.+)-(in|out)-(\d+)$")


def _function_definition_entry(prop: str, raw: str, rel: str, line: int) -> list[dict[str, Any]]:
    """``spring.cloud.function.definition: process;audit|enrich`` → ``process``, ``auditenrich``.

    Une composition ``a|b`` est liée sous le nom accolé de ses parties : c'est celui de ses bindings.
    """
    base = {"kind": "scs_function_definition", "symbol": prop, "path": rel, "start_line": line, "end_line": line}
    raw = raw.strip()
    parts = [d.strip() for d in raw.split(";") if d.strip()]
    if not parts or not all(re.fullmatch(r"[A-Za-z_$][\w$]*(?:\s*\|\s*[A-Za-z_$][\w$]*)*", d) for d in parts):
        return [{**base, "details": {"property": prop, "definition_expression": redact_text(raw).text[:120]}}]
    functions = ["".join(x.strip() for x in d.split("|")) for d in parts]
    return [{**base, "details": {"property": prop, "functions": functions}}]


def extract_function_definitions(text: str, rel: str, properties: bool = False) -> list[dict[str, Any]]:
    """``spring.cloud.function.definition`` d'un ``application*.yml`` ou ``.properties``."""
    out: list[dict[str, Any]] = []
    if properties:
        for ln, line in enumerate(text.splitlines(), 1):
            m = re.match(r"^\s*([^#!=:\s][^=:\s]*)\s*[=:]\s*(.*)$", line)
            if m and normalize_property(m.group(1).replace(".", "")) in FUNCTION_DEFINITION_PROPS:
                out.extend(_function_definition_entry(m.group(1), m.group(2), rel, ln))
        return out

    def walk(node: yaml.Node, path: list[str]) -> None:
        if isinstance(node, yaml.MappingNode):
            for k_node, v_node in node.value:
                if isinstance(k_node, yaml.ScalarNode):
                    walk(v_node, [*path, str(k_node.value)])
        elif (isinstance(node, yaml.ScalarNode) and node.tag.endswith(":str")
              and normalize_property("".join(path).replace(".", "")) in FUNCTION_DEFINITION_PROPS):
            out.extend(_function_definition_entry(".".join(path), node.value, rel, node.start_mark.line + 1))

    try:
        for doc in yaml.compose_all(text, Loader=yaml.SafeLoader):
            if doc is not None:
                walk(doc, [])
    except yaml.YAMLError:
        return out
    return out


def extract_function_beans(text: str, symbol: str, rel: str) -> list[dict[str, Any]]:
    """Les ``@Bean`` ``Function``/``Consumer``/``Supplier`` : ce que Spring Cloud Stream lie à des topics.

    Le type d'entrée et de sortie, quand il dit quelque chose, devient le type de message du binding.
    """
    code = blank_java_comments(text)
    out: list[dict[str, Any]] = []
    for m in FUNCTION_BEAN_RE.finditer(code):
        parsed = _generic_args(code, m.end() - 1)
        if not parsed:
            continue
        args, end = parsed
        m_name = re.match(r"\s*(\w+)\s*\(", code[end:])
        if not m_name:
            continue
        shape = m.group(1)
        inputs = {"Function": args[:1], "BiFunction": args[:2], "Consumer": args[:1], "BiConsumer": args[:2]}.get(shape, [])
        outputs = {"Function": args[1:2], "BiFunction": args[2:3], "Supplier": args[:1]}.get(shape, [])
        ln = text[: m.start()].count("\n") + 1
        out.append({
            "kind": "scs_function_bean", "symbol": symbol, "path": rel, "start_line": ln, "end_line": ln,
            "details": {
                "function": m_name.group(1), "shape": shape,
                "inputs": [message_type(a) for a in inputs], "outputs": [message_type(a) for a in outputs],
            },
        })
    return out


# --- Spring Cloud Stream, ancien style (@EnableBinding) ------------------------------------------

ENABLE_BINDING_RE = re.compile(r"@EnableBinding\s*\(\s*(?:value\s*=\s*)?(\{[^}]*\}|[^)]*)\)")
CHANNEL_RE = re.compile(
    r"@(Input|Output)\b\s*(?:\(\s*([^)]*?)\s*\))?\s*(?:public\s+)?[\w.]+(?:<[^>]*>)?\s+(\w+)\s*\(\s*\)"
)
STREAM_LISTENER_RE = re.compile(r"@StreamListener\s*\(\s*(?:value\s*=\s*|target\s*=\s*)?([^,)]+)")
IFACE_STRING_RE = re.compile(r"\bString\s+(\w+)\s*=\s*\"([^\"\n]*)\"\s*;")
# Les interfaces fournies par Spring Cloud Stream : Sink.INPUT = « input », Source.OUTPUT = « output ».
BUILTIN_BINDINGS = {
    "Sink": {"input": "in"},
    "Source": {"output": "out"},
    "Processor": {"input": "in", "output": "out"},
}
BUILTIN_CONSTANTS = {"INPUT": "input", "OUTPUT": "output"}


def extract_legacy_bindings(text: str, symbol: str, rel: str) -> list[dict[str, Any]]:
    """``@EnableBinding(…)``, les canaux ``@Input`` / ``@Output`` d'une interface et les ``@StreamListener``.

    Un canal sans nom prend celui de sa méthode, comme le fait Spring Cloud Stream ; un nom donné par une
    constante est lu dans le fichier, et garde sa constante pour que ``@StreamListener(Iface.X)`` le retrouve.
    """
    if not any(k in text for k in ("@EnableBinding", "@Input", "@Output", "@StreamListener")):
        return []
    code = blank_java_comments(text)
    consts = {m.group(1): m.group(2) for m in IFACE_STRING_RE.finditer(code)}
    out: list[dict[str, Any]] = []

    def add(kind: str, pos: int, details: dict[str, Any]) -> None:
        ln = text[:pos].count("\n") + 1
        out.append({"kind": kind, "symbol": symbol, "path": rel, "start_line": ln, "end_line": ln, "details": details})

    for m in ENABLE_BINDING_RE.finditer(code):
        names = re.findall(r"(\w+)\s*\.\s*class\b", m.group(1))
        if names:
            add("scs_enable_binding", m.start(), {"interfaces": names})
    owners = [(m.start(), m.group(1)) for m in re.finditer(r"\binterface\s+(\w+)", code)]
    for m in CHANNEL_RE.finditer(code):
        owner = next((name for pos, name in reversed(owners) if pos < m.start()), symbol)
        raw = (m.group(2) or "").strip()
        raw = re.sub(r"^value\s*=\s*", "", raw)
        details: dict[str, Any] = {"interface": owner, "direction": "in" if m.group(1) == "Input" else "out"}
        m_lit = re.fullmatch(r'"([^"]*)"', raw)
        if not raw:
            details["binding"] = m.group(3)
        elif m_lit:
            details["binding"] = m_lit.group(1)
        elif raw.rsplit(".", 1)[-1] in consts:
            details["binding"] = consts[raw.rsplit(".", 1)[-1]]
            details["constant"] = raw.rsplit(".", 1)[-1]
        else:
            details["binding_expression"] = redact_text(raw).text[:120]
        add("scs_channel", m.start(), details)
    for m in STREAM_LISTENER_RE.finditer(code):
        target = " ".join(m.group(1).split())
        details = {"target": target}
        m_lit = re.fullmatch(r'"([^"]*)"', target)
        if m_lit:
            details["binding"] = m_lit.group(1)
        elif target.rsplit(".", 1)[-1] in BUILTIN_CONSTANTS and target.split(".")[0] in BUILTIN_BINDINGS:
            details["binding"] = BUILTIN_CONSTANTS[target.rsplit(".", 1)[-1]]
        value = listener_message_type(text, text[: m.start()].count("\n") + 1, "StreamListener")
        if value:
            details["message_type"] = value
        add("scs_stream_listener", m.start(), details)
    return out
