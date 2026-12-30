"""Paramétrage des clients Kafka : chaque réglage écrit dans le dépôt, avec sa preuve, ramené au nom officiel de Kafka.

Un même réglage s'écrit de dix façons (``spring.kafka.producer.acks``, ``ProducerConfig.ACKS_CONFIG``, ``Acks = Acks.All``,
``acks='all'``…). Ce module les ramène à la clé Kafka (``acks``), puis assemble un client par usage :

- **configuration** : Spring Boot, Spring Cloud Stream, Quarkus / MicroProfile, ``appsettings*.json``, fichiers
  ``producer.properties`` / ``consumer.properties``, clés propres à l'application sous un préfixe ``…kafka…`` ;
- **code** : Java et Kotlin (constantes ``…Config`` et clés littérales, fabriques Spring, ``@KafkaListener``), C#
  (Confluent.Kafka), Python (kafka-python, aiokafka, confluent-kafka), TypeScript / JavaScript (KafkaJS).

Rien n'est deviné : une valeur calculée reste une expression, ``${VAR}`` sans défaut reste inconnue, et le défaut d'une
variable est dit tel. Les valeurs par défaut des bibliothèques sont ajoutées à part, jamais présentées comme écrites.
La valeur d'un réglage secret n'est jamais conservée.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any

import yaml

from myarchitec.common.redaction import redact_text

from .db_access import is_test_path
from .kafka_topics import (
    IDENT_RE,
    LITERAL_RE,
    PLACEHOLDER_RE,
    STRING_CONST_RE,
    VALUE_FIELD_RE,
    _resolve_composite_value,
    _yaml_doc_profiles,
    blank_java_comments,
    is_application_config,
    normalize_property,
    split_call_args,
)

PRODUCER, CONSUMER, STREAMS, ADMIN, COMMON = "producer", "consumer", "streams", "admin", "common"
ROLE_LABELS = {PRODUCER: "producteur", CONSUMER: "consommateur", STREAMS: "Kafka Streams", ADMIN: "administration", COMMON: "commun"}
# Bibliothèque cliente : elle décide des valeurs par défaut.
JAVA, SPRING, QUARKUS, LIBRDKAFKA, KAFKA_PYTHON, AIOKAFKA, KAFKAJS = (
    "kafka-clients", "spring-kafka", "smallrye-kafka", "librdkafka", "kafka-python", "aiokafka", "kafkajs")

_PRODUCER_KEYS = """acks enable.idempotence retries retry.backoff.ms delivery.timeout.ms linger.ms batch.size buffer.memory
max.in.flight.requests.per.connection compression.type max.request.size max.block.ms transactional.id transaction.timeout.ms
key.serializer value.serializer partitioner.class queue.buffering.max.messages auto.register.schemas""".split()
_CONSUMER_KEYS = """group.id group.instance.id group.protocol auto.offset.reset enable.auto.commit auto.commit.interval.ms
enable.auto.offset.store max.poll.records max.poll.interval.ms session.timeout.ms heartbeat.interval.ms isolation.level fetch.min.bytes
fetch.max.bytes fetch.max.wait.ms max.partition.fetch.bytes partition.assignment.strategy key.deserializer value.deserializer
allow.auto.create.topics specific.avro.reader spring.deserializer.key.delegate.class spring.deserializer.value.delegate.class
spring.json.trusted.packages spring.json.value.default.type spring.json.use.type.headers exclude.internal.topics""".split()
_STREAMS_KEYS = """application.id processing.guarantee replication.factor num.stream.threads num.standby.replicas
commit.interval.ms state.dir default.key.serde default.value.serde statestore.cache.max.bytes cache.max.bytes.buffering
default.deserialization.exception.handler deserialization.exception.handler default.production.exception.handler
production.exception.handler processing.exception.handler default.timestamp.extractor topology.optimization""".split()
_COMMON_KEYS = """bootstrap.servers client.id client.rack client.dns.lookup security.protocol sasl.mechanism sasl.jaas.config sasl.username sasl.password
sasl.login.callback.handler.class sasl.client.callback.handler.class sasl.kerberos.service.name sasl.oauthbearer.token.endpoint.url
ssl.truststore.location ssl.truststore.password ssl.truststore.type ssl.keystore.location ssl.keystore.password ssl.keystore.type
ssl.key.password ssl.endpoint.identification.algorithm ssl.ca.location ssl.certificate.location ssl.key.location ssl.protocol
ssl.enabled.protocols enable.ssl.certificate.verification request.timeout.ms default.api.timeout.ms reconnect.backoff.ms
reconnect.backoff.max.ms connections.max.idle.ms metadata.max.age.ms socket.timeout.ms schema.registry.url
basic.auth.credentials.source basic.auth.user.info interceptor.classes metric.reporters""".split()
KEY_ROLE: dict[str, str] = {
    **dict.fromkeys(_COMMON_KEYS, COMMON), **dict.fromkeys(_STREAMS_KEYS, STREAMS),
    **dict.fromkeys(_CONSUMER_KEYS, CONSUMER), **dict.fromkeys(_PRODUCER_KEYS, PRODUCER),
}


def _norm(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", key.lower())


# Synonymes : raccourcis Spring, alias librdkafka, options KafkaJS.
_ALIASES: dict[str, str] = {
    "transactionidprefix": "transactional.id", "fetchminsize": "fetch.min.bytes", "fetchmaxwait": "fetch.max.wait.ms",
    "autocommitinterval": "auto.commit.interval.ms", "heartbeatinterval": "heartbeat.interval.ms", "maxpollinterval": "max.poll.interval.ms",
    "sessiontimeout": "session.timeout.ms", "ssltruststorelocation": "ssl.truststore.location", "ssltruststorepassword": "ssl.truststore.password",
    "sslkeystorelocation": "ssl.keystore.location", "sslkeystorepassword": "ssl.keystore.password", "sslkeypassword": "ssl.key.password",
    "messagetimeoutms": "delivery.timeout.ms", "messagesendmaxretries": "retries", "maxinflight": "max.in.flight.requests.per.connection",
    "maxinflightrequests": "max.in.flight.requests.per.connection", "requestrequiredacks": "acks", "queuebufferingmaxms": "linger.ms",
    "compressioncodec": "compression.type", "metadatabrokerlist": "bootstrap.servers", "brokers": "bootstrap.servers",
    "bootstrapserver": "bootstrap.servers", "bootstrapservers": "bootstrap.servers", "requiredacks": "acks", "saslmechanisms": "sasl.mechanism",
    "schemaregistryurl": "schema.registry.url",
}
_CANON: dict[str, str] = {**{_norm(k): k for k in KEY_ROLE}, **_ALIASES}
_KAFKAJS_KEYS = {
    "idempotent": "enable.idempotence", "autoCommit": "enable.auto.commit", "autoCommitInterval": "auto.commit.interval.ms",
    "allowAutoTopicCreation": "allow.auto.create.topics", "compression": "compression.type", "transactionalId": "transactional.id",
    "clientId": "client.id", "groupId": "group.id", "brokers": "bootstrap.servers", "acks": "acks", "sessionTimeout": "session.timeout.ms",
    "heartbeatInterval": "heartbeat.interval.ms", "maxInFlightRequests": "max.in.flight.requests.per.connection",
    "requestTimeout": "request.timeout.ms", "transactionTimeout": "transaction.timeout.ms", "maxBytesPerPartition": "max.partition.fetch.bytes",
}
_BOOLEAN_KEYS = {"enable.idempotence", "enable.auto.commit", "enable.auto.offset.store", "allow.auto.create.topics", "auto.register.schemas",
                 "enable.ssl.certificate.verification"}
_SECRET_KEY_RE = re.compile(r"password|passwd|secret|jaas|user\.info|token(?!\.endpoint)|sasl\.username|private", re.I)
_DURATION_RE = re.compile(r"^(?:PT)?(\d+)\s*(ms|s|m|h|d)$", re.I)
_DURATION_MS = {"ms": 1, "s": 1000, "m": 60_000, "h": 3_600_000, "d": 86_400_000}
MASKED = "•••"
# Texte à remplacer d'un exemple (« <mot de passe> », « your-secret ») : ce n'est pas un secret exposé.
_DUMMY_SECRET_RE = re.compile(r"^(?:<[^<>]*>|\*+|x{3,}|your[-_ ].*|todo)$", re.I)
MAX_BYTES = 1024 * 1024


@dataclass
class Setting:
    """Un réglage écrit : clé Kafka, valeur montrée, valeur effective quand elle se lit, et son site."""

    key: str
    shown: str
    value: str | None
    site: str
    # ``written`` · ``variable_default`` (défaut d'un ``${VAR:…}``) · ``unresolved`` (variable, expression)
    state: str = "written"
    secret: bool = False
    secret_literal: bool = False


@dataclass
class _Block:
    """Des réglages lus ensemble, avant assemblage."""

    name: str
    role: str
    library: str
    path: str
    profile: str = ""
    settings: dict[str, Setting] = field(default_factory=dict)
    spring_base: bool = False
    parents: list[_Block] = field(default_factory=list)
    folded: bool = False
    replaces_factory: bool = False
    # Méthodes d'autres classes à qui le client confie ses réglages : `KafkaGroups.configure(props, …)`.
    helpers: set[str] = field(default_factory=set)
    # Pour un ``@KafkaListener`` : la fabrique de conteneurs nommée, ou « » pour celle par défaut.
    container_factory: str | None = None

    def put(self, s: Setting) -> None:
        self.settings[s.key] = s


def canonical_key(raw: str) -> str | None:
    return _CANON.get(_norm(raw))


def _clean_value(key: str, value: str) -> str:
    v = value.strip().strip("\"'").strip()
    if key.endswith(".ms") and (m := _DURATION_RE.match(v)):
        return str(int(m.group(1)) * _DURATION_MS[m.group(2).lower()])
    v = v.replace("_", "") if re.fullmatch(r"\d[\d_]*", v) else v
    low = v.lower()
    if key in _BOOLEAN_KEYS or low in ("true", "false"):
        return low
    if key == "acks":
        return "all" if low in ("all", "-1") else {"none": "0", "leader": "1"}.get(low, low)
    if key in ("auto.offset.reset", "compression.type", "processing.guarantee"):
        return {"largest": "latest", "end": "latest", "smallest": "earliest", "beginning": "earliest"}.get(low, low)
    if key == "isolation.level":
        return re.sub(r"[-\s]", "_", low) if "_" in low or "-" in low else low.replace("read", "read_")
    if key == "security.protocol":
        flat = _norm(v)
        return {"plaintext": "PLAINTEXT", "ssl": "SSL", "saslplaintext": "SASL_PLAINTEXT", "saslssl": "SASL_SSL"}.get(flat, v.upper())
    if key.endswith((".class", "serializer", "deserializer", ".handler")):
        return re.sub(r"(?:::class(?:\.java)?|\.class)$", "", v).rsplit(".", 1)[-1]
    return v


def make_setting(key: str, raw: str, site: str, *, literal: bool = True, ctx: dict[str, str] | None = None) -> Setting:
    """``literal=False`` : ``raw`` est une expression de code que rien ne résout."""
    raw = " ".join(str(raw).split())
    secret = bool(_SECRET_KEY_RE.search(key))
    m = PLACEHOLDER_RE.match(raw)
    resolved = _resolve_composite_value(raw, ctx or {}) if "${" in raw else raw
    if not literal:
        return Setting(key, MASKED if secret else redact_text(raw).text[:80], None, site, "unresolved", secret)
    if "${" in resolved:
        return Setting(key, redact_text(raw).text[:80], None, site, "unresolved", secret)
    if "{{" in resolved:
        # Variable posée au déploiement (Jinja, Ansible, Helm) : inconnue comme un ``${VAR}``. Un secret n'est montré que
        # s'il se réduit à cette variable.
        hidden = secret and not re.fullmatch(r"\{\{[^{}]*\}\}", resolved)
        return Setting(key, MASKED if hidden else redact_text(raw).text[:80], None, site, "unresolved", secret)
    if secret:
        inline = raw if m is None else ""
        # Un jaas.config écrit en clair mais dont le mot de passe vient d'une variable n'expose rien.
        exposed = bool(inline) and "${" not in inline and not _DUMMY_SECRET_RE.match(inline.strip("\"'")) and not inline.lower().startswith(("enc(", "vault:", "{cipher}")) and (
            "jaas" not in key or bool(re.search(r"password\s*=", inline, re.I)))
        return Setting(key, MASKED, None, site, "written" if inline else "variable_default", True, exposed and key not in ("sasl.username",))
    value = _clean_value(key, resolved)
    shown = redact_text(value).text[:120]
    if "${" in raw:
        from_var = m is None or normalize_property(m.group(1)) not in (ctx or {})
        return Setting(key, f"{shown} ({redact_text(raw).text[:60]})" if from_var else shown, value, site,
                       "variable_default" if from_var else "written")
    return Setting(key, shown, value, site)


# --- Fichiers de configuration -----------------------------------------------------------------

_SPRING_ROLE = {"producer": PRODUCER, "consumer": CONSUMER, "streams": STREAMS, "admin": ADMIN, "listener": CONSUMER}
_LISTENER_KEYS = {"ackmode": "listener.ack-mode", "concurrency": "listener.concurrency", "type": "listener.type",
                  "missingtopicsfatal": "listener.missing-topics-fatal", "polltimeout": "listener.poll-timeout",
                  "ackcount": "listener.ack-count", "acktime": "listener.ack-time", "autostartup": "listener.auto-startup"}
_BINDING_KEYS = {"enabledlq": "binding.enable-dlq", "dlqname": "binding.dlq-name", "ackmode": "listener.ack-mode",
                 "autocommitoffset": "binding.auto-commit-offset", "autocommitonerror": "binding.auto-commit-on-error",
                 "startoffset": "auto.offset.reset", "maxattempts": "binding.max-attempts", "concurrency": "listener.concurrency",
                 "sync": "binding.sync", "requiredacks": "acks"}
_CHANNEL_KEYS = {"failurestrategy": "channel.failure-strategy", "commitstrategy": "channel.commit-strategy",
                 "deadletterqueuetopic": "channel.dead-letter-queue.topic", "failondeserializationfailure": "channel.fail-on-deserialization-failure",
                 "waitforwritecompletion": "channel.wait-for-write-completion", "concurrency": "listener.concurrency"}
SPRING_BASE = "spring.kafka"


def _flat_yaml(node: yaml.Node | None, path: str, out: list[tuple[str, str, int]]) -> None:
    if isinstance(node, yaml.MappingNode):
        for k, v in node.value:
            if isinstance(k, yaml.ScalarNode):
                key = str(k.value).strip().removeprefix("[").removesuffix("]").replace(":", ".")
                _flat_yaml(v, f"{path}.{key}" if path else key, out)
    elif isinstance(node, yaml.SequenceNode):
        if node.value and all(isinstance(i, yaml.ScalarNode) for i in node.value):
            out.append((path, ",".join(str(i.value) for i in node.value), node.start_mark.line + 1))
    elif isinstance(node, yaml.ScalarNode) and path and not node.tag.endswith(":null"):
        out.append((path, str(node.value), node.start_mark.line + 1))


def _flat_properties(text: str) -> list[tuple[str, str, int]]:
    out: list[tuple[str, str, int]] = []
    pending, start = "", 0
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not pending:
            if not s or s[0] in "#!":
                continue
            start = n
        if s.endswith("\\"):
            pending += s[:-1]
            continue
        s, pending = pending + s, ""
        m = re.match(r"^((?:\\.|[^=:\s\\])+)\s*[=:]\s*(.*)$", s)
        if m:
            out.append((m.group(1).replace("\\", "").replace("[", "").replace("]", ""), m.group(2), start))
    return out


def _config_documents(text: str, name: str) -> list[tuple[str, list[tuple[str, str, int]]]]:
    """``(profil, clés à plat)`` : le profil vient du nom de fichier, ou du document YAML / ``#---``."""
    stem = name.rsplit(".", 1)[0].lower()
    profile = stem.split("-", 1)[1] if stem.startswith("application-") else ""
    if stem.startswith("appsettings."):
        profile = stem.split(".", 1)[1]
    if name.lower().endswith(".properties"):
        flat = _flat_properties(text)
        on = next((v for k, v, _ in flat if k in ("spring.config.activate.on-profile", "spring.profiles")), "")
        # Un fichier à plusieurs documents (« #--- ») mêlerait les profils : seul le premier est lu.
        if "\n#---" in text.replace("\r", ""):
            first = text.replace("\r", "").split("\n#---", 1)[0]
            flat = _flat_properties(first)
            on = ""
        return [(on or profile, flat)]
    docs: list[tuple[str, list[tuple[str, str, int]]]] = []
    try:
        for doc in yaml.compose_all(text, Loader=yaml.SafeLoader):
            if doc is None:
                continue
            flat = []
            _flat_yaml(doc, "", flat)
            docs.append((",".join(sorted(_yaml_doc_profiles(doc))) or profile, flat))
    except yaml.YAMLError:
        return docs
    return docs


def _config_target(path: str) -> tuple[str, str, str, str, str] | None:
    """``(client, rôle, clé, bibliothèque, profil)`` d'une clé de configuration, ou None si elle ne règle pas un client Kafka."""
    profile = ""
    if m := re.match(r"^%([\w,-]+)\.(.+)$", path):
        profile, path = m.group(1), m.group(2)
    low = path.lower()
    if low.startswith("spring.kafka."):
        parts = path.split(".")[2:]
        role = _SPRING_ROLE.get(parts[0].lower(), COMMON)
        rest = parts[1:] if role != COMMON else parts
        if not rest or parts[0].lower() in ("template", "jaas"):
            return None
        if parts[0].lower() == "retry":
            return SPRING_BASE, CONSUMER, "listener.retry." + ".".join(parts[1:]), SPRING, profile
        if parts[0].lower() == "listener":
            key = _LISTENER_KEYS.get(_norm(".".join(rest)))
            return (SPRING_BASE, CONSUMER, key, SPRING, profile) if key else None
        raw = ".".join(rest[1:]) if rest[0].lower() == "properties" else ".".join(rest)
        # Une clé libre de « properties » est passée telle quelle au client : elle compte même si elle n'est pas connue ici.
        key = canonical_key(raw) or (raw if rest[0].lower() == "properties" else None)
        if role == COMMON and key and rest[0].lower() == "properties" and KEY_ROLE.get(key) in (PRODUCER, CONSUMER, STREAMS):
            role = KEY_ROLE[key]
        return (SPRING_BASE, role, key, SPRING, profile) if key else None
    if m := re.match(r"^spring\.cloud\.stream\.kafka\.(?:streams\.)?binder\.(.+)$", path, re.I):
        rest = m.group(1).split(".")
        head = _norm(rest[0])
        role = {"producerproperties": PRODUCER, "consumerproperties": CONSUMER}.get(head, COMMON)
        raw = ".".join(rest[1:]) if head in ("configuration", "producerproperties", "consumerproperties") else ".".join(rest)
        if head == "autocreatetopics":
            return "Spring Cloud Stream (binder)", COMMON, "binder.auto-create-topics", SPRING, profile
        key = canonical_key(raw)
        if role == COMMON and key and KEY_ROLE[key] in (PRODUCER, CONSUMER):
            role = KEY_ROLE[key]
        return ("Spring Cloud Stream (binder)", role, key, SPRING, profile) if key else None
    if m := re.match(r"^spring\.cloud\.stream\.(kafka\.(?:streams\.)?)?(?:bindings\.([^.]+)|default)\.(consumer|producer)\.(.+)$", path, re.I):
        raw = m.group(4)
        raw = raw.split(".", 1)[1] if raw.lower().startswith("configuration.") else raw
        key = _BINDING_KEYS.get(_norm(raw)) or canonical_key(raw)
        return (f"binding {m.group(2) or 'default'}", _SPRING_ROLE[m.group(3).lower()], key, "scs-core" if not m.group(1) else SPRING, profile) if key else None
    if m := re.match(r"^mp\.messaging\.(incoming|outgoing|connector)\.([^.]+)\.(.+)$", path, re.I):
        role = {"incoming": CONSUMER, "outgoing": PRODUCER}.get(m.group(1).lower(), COMMON)
        if role == COMMON and "kafka" not in m.group(2).lower():
            return None
        if _norm(m.group(3)) == "connector":
            return f"canal {m.group(2)}", role, "connector", QUARKUS, profile
        key = _CHANNEL_KEYS.get(_norm(m.group(3))) or canonical_key(m.group(3))
        name = "kafka.*" if role == COMMON else f"canal {m.group(2)}"
        return (name, KEY_ROLE.get(key, COMMON) if role == COMMON else role, key, QUARKUS, profile) if key else None
    if m := re.match(r"^(?:quarkus\.)?kafka-streams\.(?:(?:main\.)?(consumer|producer)\.)?(.+)$", path, re.I):
        # Les clients internes de Kafka Streams : la bibliothèque impose leurs autres réglages (validation automatique coupée, par exemple).
        key = canonical_key(m.group(2))
        return ("Kafka Streams", STREAMS, f"{m.group(1).lower()}.{key}" if m.group(1) else key, QUARKUS, profile) if key else None
    if low.startswith("kafka.") and (key := canonical_key(path[6:])):
        return "kafka.*", KEY_ROLE[key], key, "", profile
    # Clé propre à l'application (« app.kafka.producer.acks », « Kafka:Consumer:GroupId ») : la plus longue fin connue.
    parts = path.split(".")
    if not any("kafka" in p.lower() for p in parts[:-1]) or low.startswith(("management.", "logging.", "spring.autoconfigure")):
        return None
    for i in range(1, len(parts)):
        if not any("kafka" in p.lower() for p in parts[:i]):
            continue
        if key := canonical_key(".".join(parts[i:])):
            prefix = ".".join(parts[:i])
            side = next((r for p in reversed(parts[:i]) for word, r in _SPRING_ROLE.items() if word in p.lower()), None)
            return prefix, side or KEY_ROLE[key], key, "", profile
    return None


# --- Java et Kotlin ----------------------------------------------------------------------------

_JAVA_KEY_RE = re.compile(
    r"\b(ProducerConfig|ConsumerConfig|StreamsConfig|CommonClientConfigs|AdminClientConfig|SaslConfigs|SslConfigs|"
    r"JsonDeserializer|ErrorHandlingDeserializer|AbstractKafkaSchemaSerDeConfig|AbstractKafkaAvroSerDeConfig|KafkaAvroSerializerConfig|"
    r"KafkaAvroDeserializerConfig)\s*\.\s*([A-Z][A-Z0-9_]+)|\"([a-z][a-z0-9]*(?:\.[a-z0-9]+)+|acks|retries)\"")
_JAVA_SEP_RE = re.compile(r"\s*\)?\s*(?:,|\bto\b|\]\s*=(?!=))\s*")
_JAVA_SPECIAL = {
    "TRUSTED_PACKAGES": "spring.json.trusted.packages", "VALUE_DEFAULT_TYPE": "spring.json.value.default.type",
    "USE_TYPE_INFO_HEADERS": "spring.json.use.type.headers", "KEY_DESERIALIZER_CLASS": "spring.deserializer.key.delegate.class",
    "VALUE_DESERIALIZER_CLASS": "spring.deserializer.value.delegate.class", "AUTO_REGISTER_SCHEMAS": "auto.register.schemas",
}
_JAVA_GATE_RE = re.compile(r"org\.(?:apache|springframework)\.kafka|\bKafkaListener\b|io\.confluent\.kafka")
_JAVA_SETTER_RE = re.compile(r"\.\s*(setConcurrency|setAckMode|setBatchListener|setMissingTopicsFatal|setCommonErrorHandler)\s*\("
                             r"|\bcontainerProperties\s*\.\s*(ackMode)\s*=\s*|\b(concurrency)\s*=\s*(?=\w)")
_SETTER_KEYS = {"setConcurrency": "listener.concurrency", "setAckMode": "listener.ack-mode", "ackMode": "listener.ack-mode",
                "concurrency": "listener.concurrency", "setBatchListener": "listener.batch", "setMissingTopicsFatal": "listener.missing-topics-fatal",
                "setCommonErrorHandler": "listener.error-handler"}
_LISTENER_RE = re.compile(r"@KafkaListener\s*\(")
_METHOD_NAME_RE = re.compile(r"\b([A-Za-z_]\w*)\s*\((?:[^;{}()]|\([^()]*\))*\)\s*(?:(?:throws\s+[\w.,\s]+)|(?::\s*[\w<>?,.\s*]+=?))?\s*$")
_BUILDS_FROM_SPRING_RE = re.compile(r"\bbuild(?:Producer|Consumer|Streams|Admin)Properties\s*\(|DefaultKafka(?:Producer|Consumer)FactoryCustomizer"
                                    r"|ConcurrentKafkaListenerContainerFactoryConfigurer")
_FACTORY_BEAN_RE = re.compile(r"@Bean\b[^;{}]*?(?:\b(Producer|Consumer)Factory\s*<[^;{}]*\(|\)\s*:\s*(Producer|Consumer)Factory\s*<)", re.S)
_NOT_METHODS = {"if", "for", "while", "switch", "catch", "synchronized", "try", "when"}


@dataclass
class _Method:
    name: str
    header: int
    start: int
    end: int


def _methods(code: str) -> list[_Method]:
    """Les méthodes d'un fichier : chaque bloc dont l'en-tête se termine par une liste de paramètres, le plus extérieur d'abord."""
    out: list[_Method] = []
    stack: list[tuple[int, str | None, int]] = []
    last, i, n = 0, 0, len(code)
    while i < n:
        c = code[i]
        if c in "\"'":
            q = c
            i += 1
            while i < n and code[i] != q and code[i] != "\n":
                i += 2 if code[i] == "\\" else 1
        elif c == "{":
            header = code[last:i].rstrip()
            m = _METHOD_NAME_RE.search(header[-1500:])
            name = m.group(1) if m and m.group(1) not in _NOT_METHODS and not re.search(r"\bnew\s+[\w.]*$", header[-1500:][: m.start(1)]) else None
            stack.append((i, name if not any(s[1] for s in stack) else None, last))
            last = i + 1
        elif c == "}":
            if stack:
                start, name, head = stack.pop()
                if name:
                    out.append(_Method(name, head, start, i))
            last = i + 1
        elif c == ";":
            last = i + 1
        i += 1
    return sorted(out, key=lambda m: m.start)


def _java_key(owner: str | None, const: str | None, literal: str | None) -> str | None:
    if literal:
        return canonical_key(literal) if literal in KEY_ROLE or "." in literal and _norm(literal) in _CANON else None
    assert const is not None
    if owner in ("JsonDeserializer", "ErrorHandlingDeserializer") or const == "AUTO_REGISTER_SCHEMAS":
        return _JAVA_SPECIAL.get(const)
    base = re.sub(r"_(?:CONFIG|DOC)$", "", const)
    return canonical_key(base) or canonical_key(re.sub(r"_CLASS$", "", base))


class _JavaValues:
    """Résout une expression Java : littéral, constante du fichier, champ ``@Value`` relié à la configuration."""

    def __init__(self, code: str, config: Callable[[str], str | None]) -> None:
        self.consts = {m.group(1): m.group(2) for m in STRING_CONST_RE.finditer(code)}
        self.consts.update({m.group(1): m.group(2) for m in re.finditer(r"\b(?:int|long|Integer|Long|boolean|Boolean)\s+([A-Z][A-Z0-9_]*)\s*=\s*([\w]+?)[lL]?\s*;", code)})
        self.props = {m.group(2): m.group(0) for m in VALUE_FIELD_RE.finditer(code)}
        for m in re.finditer(r'@Value\s*\(\s*"([^"]+)"\s*\)\s*(?:(?:private|protected|public|final|lateinit|var|val)\s+)*(?:[\w<>\[\]]+\s+)?(\w+)', code):
            self.props[m.group(2)] = m.group(1)
        self.config = config

    def setting(self, key: str, expr: str, site: str) -> Setting:
        expr = " ".join(expr.split())
        if m := LITERAL_RE.match(expr):
            return make_setting(key, m.group(1).replace("\\$", "$"), site)
        if re.fullmatch(r"-?[\d_]+[lL]?|true|false|Boolean\.(?:TRUE|FALSE)", expr):
            return make_setting(key, re.sub(r"[lL]$", "", expr).rsplit(".", 1)[-1], site)
        if re.fullmatch(r"[\w.]+(?:::class(?:\.java)?|\.class)(?:\.getName\(\)|\.name)?", expr):
            return make_setting(key, re.sub(r"\.getName\(\)$|\.name$", "", expr), site)
        if m := re.fullmatch(r"(?:Integer|Long|String|Boolean)\.(?:valueOf|toString)\((.+)\)", expr):
            return self.setting(key, m.group(1), site)
        if m := re.fullmatch(r"(?:\w+\.)*(?:AckMode|OffsetResetStrategy|SecurityProtocol|CompressionType|StreamsConfig|IsolationLevel)\.(\w+)(?:\.name(?:\(\))?|\.toString\(\)|\.toString\(\)\.toLowerCase\([^)]*\))?", expr):
            return make_setting(key, m.group(1), site)
        if m := re.fullmatch(r"Duration\.of(Millis|Seconds|Minutes|Hours)\((\d+)\)(?:\.toMillis\(\))?", expr):
            return make_setting(key, m.group(2) + {"Millis": "ms", "Seconds": "s", "Minutes": "m", "Hours": "h"}[m.group(1)], site)
        if re.fullmatch(r"\d+(?:\s*\*\s*\d+)+", expr):
            total = 1
            for x in expr.split("*"):
                total *= int(x)
            return make_setting(key, str(total), site)
        ident = expr.removeprefix("this.")
        if IDENT_RE.match(ident):
            if ident in self.consts:
                return make_setting(key, self.consts[ident], site)
            if ident in self.props:
                raw = self.props[ident]
                m_ph = PLACEHOLDER_RE.match(raw)
                known = self.config(m_ph.group(1)) if m_ph else None
                return make_setting(key, known if known is not None else raw, site)
        return make_setting(key, expr, site, literal=False)


def _role_of(owner: str | None, key: str, context: str) -> str:
    fixed = {"ProducerConfig": PRODUCER, "ConsumerConfig": CONSUMER, "StreamsConfig": STREAMS, "AdminClientConfig": ADMIN}.get(owner or "")
    if fixed and KEY_ROLE.get(key) != COMMON:
        return fixed if fixed != STREAMS or KEY_ROLE.get(key) == STREAMS else KEY_ROLE.get(key, STREAMS)
    if fixed:
        return fixed
    own = KEY_ROLE.get(key, COMMON)
    if own != COMMON:
        return own
    if re.search(r"\bStreamsConfig\b|KafkaStreamsConfiguration", context):
        return STREAMS
    prod, cons = bool(re.search(r"Producer", context)), bool(re.search(r"Consumer|Listener", context))
    return PRODUCER if prod and not cons else CONSUMER if cons and not prod else COMMON


def _java_blocks(text: str, rel: str, config: Callable[[str], str | None]) -> list[_Block]:
    if not _JAVA_GATE_RE.search(text):
        return []
    code = blank_java_comments(text)
    values = _JavaValues(code, config)
    methods = _methods(code)
    stem = Path(rel).stem
    blocks: dict[tuple[str, str], _Block] = {}
    owner_method: dict[tuple[str, str], _Method | None] = {}

    def line(pos: int) -> str:
        return f"{rel}:{code[:pos].count(chr(10)) + 1}"

    def method_at(pos: int) -> _Method | None:
        return next((m for m in methods if m.start < pos <= m.end), None)

    def block(m: _Method | None, role: str) -> _Block:
        name = f"{stem}.{m.name}" if m else stem
        key = (name, role)
        if key not in blocks:
            blocks[key] = _Block(name, role, SPRING if "springframework" in text else JAVA, rel)
            owner_method[key] = m
        return blocks[key]

    for m in _JAVA_KEY_RE.finditer(code):
        sep = _JAVA_SEP_RE.match(code, m.end())
        if not sep:
            continue
        key = _java_key(m.group(1), m.group(2), m.group(3))
        if not key:
            continue
        if sep.group().strip().endswith(","):
            args = split_call_args(code, code.index(",", m.end()))
            expr = args[0] if args else ""
        else:
            expr = re.split(r"[\n;]|,\s*$", code[sep.end():sep.end() + 300], maxsplit=1)[0].strip().rstrip(",").strip()
            expr = expr[:-1] if expr.endswith(")") and expr.count("(") < expr.count(")") else expr
        if not expr:
            continue
        owner = method_at(m.start())
        context = code[owner.header:owner.end] if owner else stem
        block(owner, _role_of(m.group(1), key, context)).put(values.setting(key, expr, line(m.start())))

    for m in _JAVA_SETTER_RE.finditer(code):
        owner = method_at(m.start())
        if owner is None or not re.search(r"ListenerContainer|ContainerProperties", code[owner.header:owner.end]):
            continue
        setter = m.group(1) or m.group(2) or m.group(3)
        if m.group(1):
            args = split_call_args(code, m.end() - 1)
            expr = args[0] if args else ""
        else:
            expr = code[m.end():m.end() + 200].split("\n", 1)[0].strip()
        if expr:
            block(owner, CONSUMER).put(values.setting(_SETTER_KEYS[setter], expr, line(m.start())))

    # Une méthode reprend les réglages de celles qu'elle nomme dans le même fichier (appel, ou bean injecté en paramètre).
    by_name = {m.name: m for m in methods}
    calls = {m.name: {n for n in re.findall(r"\b([A-Za-z_]\w*)\b", code[m.header:m.end]) if n in by_name and n != m.name} for m in methods}

    def reach(name: str) -> list[str]:
        seen: list[str] = []
        todo = sorted(calls.get(name, ()))
        while todo:
            n = todo.pop(0)
            if n not in seen and n != name:
                seen.append(n)
                todo += sorted(calls.get(n, ()))
        return seen

    for (name, role), b in list(blocks.items()):
        method = owner_method[(name, role)]
        if method is None:
            continue
        below = reach(method.name)
        for parent in below:
            for r in dict.fromkeys((role, COMMON)):
                p = blocks.get((f"{stem}.{parent}", r))
                if p is not None and p is not b:
                    b.parents.append(p)
        spans = [by_name[n] for n in [method.name, *below]]
        b.helpers = {f"{m[1]}.{m[2]}" for s in spans for m in re.finditer(r"\b([A-Z]\w*)\.(\w+)\s*\(", code[s.start:s.end])}
        b.spring_base = any(_BUILDS_FROM_SPRING_RE.search(code[s.header:s.end]) for s in spans)
    for b in blocks.values():
        for p in b.parents:
            if b not in p.parents:
                p.folded = True

    for m in _FACTORY_BEAN_RE.finditer(code):
        kind = PRODUCER if "Producer" in (m.group(1) or m.group(2)) else CONSUMER
        owner = next((x for x in methods if x.start >= m.start()), None)
        if owner is None:
            continue
        spans = [by_name[n] for n in [owner.name, *reach(owner.name)]]
        if not any(_BUILDS_FROM_SPRING_RE.search(code[s.header:s.end]) or "KafkaProperties" in code[s.header:s.end] for s in spans):
            marker = _Block(f"{stem}.{owner.name}", kind, SPRING, rel, replaces_factory=True)
            marker.settings["__site__"] = Setting("__site__", "", None, line(owner.start))
            blocks[(f"!{owner.name}", kind)] = marker

    for m in _LISTENER_RE.finditer(code):
        args = split_call_args(code, m.end() - 1) or []
        after = re.search(r"\b([A-Za-z_]\w*)\s*\([^()]*(?:\([^()]*\)[^()]*)*\)\s*(?:throws[\w.,\s]+)?(?::\s*[\w<>?]+\s*)?[{=]", code[m.end():m.end() + 1500])
        b = _Block(f"{stem}.{after.group(1)}" if after else stem, CONSUMER, SPRING, rel, spring_base=True, container_factory="")
        for a in args:
            k, _, v = a.partition("=")
            k = k.strip()
            if k == "containerFactory":
                b.container_factory = v.strip().strip('"')
            if k == "concurrency":
                b.put(values.setting("listener.concurrency", v.strip(), line(m.start())))
            elif k == "properties":
                for lit in re.findall(r'"((?:[^"\\]|\\.)*)"', v):
                    pk, _, pv = re.sub(r"\\\$", "$", lit).replace("=", ":", 1).partition(":")
                    if (ck := canonical_key(pk)) and pv:
                        b.put(make_setting(ck, pv, line(m.start())))
        if b.settings:
            blocks[(f"@{b.name}:{m.start()}", CONSUMER)] = b
    return list(blocks.values())


# --- C# ----------------------------------------------------------------------------------------

_CS_NEW_RE = re.compile(r"\bnew\s+(ProducerConfig|ConsumerConfig|AdminClientConfig|ClientConfig)\s*(?:\([^()]*(?:\([^()]*\))?[^()]*\)\s*)?\{")
_CS_TARGET_NEW_RE = re.compile(r"\b(ProducerConfig|ConsumerConfig|AdminClientConfig|ClientConfig)\s+\w+\s*=\s*new\s*\([^()]*\)\s*\{")
_CS_ROLE = {"ProducerConfig": PRODUCER, "ConsumerConfig": CONSUMER, "AdminClientConfig": ADMIN, "ClientConfig": COMMON}


def _cs_setting(key: str, expr: str, site: str, consts: dict[str, str], config: Callable[[str], str | None]) -> Setting:
    expr = " ".join(expr.split())
    if m := re.fullmatch(r'[@$]?"([^"{}]*)"', expr):
        return make_setting(key, m.group(1), site)
    if re.fullmatch(r"-?[\d_]+|true|false", expr):
        return make_setting(key, expr, site)
    if m := re.fullmatch(r"(?:\w+\.)*(?:Acks|AutoOffsetReset|SecurityProtocol|CompressionType|IsolationLevel|SaslMechanism|PartitionAssignmentStrategy|SslEndpointIdentificationAlgorithm)\.(\w+)", expr):
        return make_setting(key, m.group(1), site)
    if expr in consts:
        return make_setting(key, consts[expr], site)
    m_cfg = re.search(r'\[\s*"([^"]+)"\s*\]|GetValue\s*<[^>]+>\s*\(\s*"([^"]+)"', expr)
    if m_cfg:
        known = config((m_cfg.group(1) or m_cfg.group(2)).replace(":", "."))
        if known is not None:
            return make_setting(key, known, site)
    return make_setting(key, expr, site, literal=False)


def _csharp_blocks(text: str, rel: str, config: Callable[[str], str | None]) -> list[_Block]:
    if "Kafka" not in text or not re.search(r"\b(?:Producer|Consumer|AdminClient|Client)Config\b", text):
        return []
    code = blank_java_comments(text)
    consts = {m.group(1): m.group(2) for m in re.finditer(r'\b(?:const|static\s+readonly)\s+string\s+(\w+)\s*=\s*"([^"]*)"\s*;', code)}
    stem = Path(rel).stem
    out: list[_Block] = []

    def site(pos: int) -> str:
        return f"{rel}:{code[:pos].count(chr(10)) + 1}"

    for m in [*_CS_NEW_RE.finditer(code), *_CS_TARGET_NEW_RE.finditer(code)]:
        b = _Block(stem, _CS_ROLE[m.group(1)], LIBRDKAFKA, rel)
        pos = m.end()
        for arg in split_call_args(code, m.end() - 1) or []:
            at = code.find(arg, pos)
            pos = at + len(arg) if at >= 0 else pos
            name, eq, expr = arg.partition("=")
            if eq and (key := canonical_key(name.strip())):
                b.put(_cs_setting(key, expr, site(max(at, m.start())), consts, config))
        if b.settings:
            out.append(b)
    for m in re.finditer(r"\b(\w*[Cc]onfig\w*)\s*\.\s*([A-Z]\w+)\s*=(?![=>])\s*([^;]+);", code):
        decl = re.search(r"\b(ProducerConfig|ConsumerConfig|AdminClientConfig|ClientConfig)\s+" + m.group(1) + r"\b|\b"
                         + m.group(1) + r"\s*=\s*new\s+(ProducerConfig|ConsumerConfig|AdminClientConfig|ClientConfig)\b", code)
        key = canonical_key(m.group(2))
        if decl and key:
            role = _CS_ROLE[decl.group(1) or decl.group(2)]
            b = next((x for x in out if x.role == role), None)
            if b is None:
                b = _Block(stem, role, LIBRDKAFKA, rel)
                out.append(b)
            b.put(_cs_setting(key, m.group(3), site(m.start()), consts, config))
    return out


# --- Python ------------------------------------------------------------------------------------

_PY_CLASSES = {
    "KafkaProducer": (PRODUCER, KAFKA_PYTHON), "KafkaConsumer": (CONSUMER, KAFKA_PYTHON), "KafkaAdminClient": (ADMIN, KAFKA_PYTHON),
    "AIOKafkaProducer": (PRODUCER, AIOKAFKA), "AIOKafkaConsumer": (CONSUMER, AIOKAFKA),
    "Producer": (PRODUCER, LIBRDKAFKA), "SerializingProducer": (PRODUCER, LIBRDKAFKA), "Consumer": (CONSUMER, LIBRDKAFKA),
    "DeserializingConsumer": (CONSUMER, LIBRDKAFKA), "AdminClient": (ADMIN, LIBRDKAFKA),
}


def _python_blocks(text: str, rel: str) -> list[_Block]:
    if not re.search(r"^\s*(?:from|import)\s+(?:kafka|confluent_kafka|aiokafka)\b", text, re.M):
        return []
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    confluent = bool(re.search(r"^\s*(?:from|import)\s+confluent_kafka\b", text, re.M))
    consts: dict[str, Any] = {}
    dicts: dict[str, ast.Dict] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            name = target.id if isinstance(target, ast.Name) else target.attr if isinstance(target, ast.Attribute) else ""
            if name and isinstance(node.value, ast.Constant):
                consts[name] = node.value.value
            elif name and isinstance(node.value, ast.Dict):
                dicts[name] = node.value

    def setting(key: str, value: ast.AST) -> Setting:
        site = f"{rel}:{getattr(value, 'lineno', 1)}"
        if isinstance(value, ast.UnaryOp) and isinstance(value.op, ast.USub) and isinstance(value.operand, ast.Constant):
            return make_setting(key, f"-{value.operand.value}", site)
        if isinstance(value, ast.Name) and value.id in consts:
            return make_setting(key, str(consts[value.id]), site)
        if isinstance(value, ast.Constant):
            return make_setting(key, str(value.value), site)
        if isinstance(value, (ast.List, ast.Tuple)) and all(isinstance(e, ast.Constant) for e in value.elts):
            return make_setting(key, ",".join(str(e.value) for e in value.elts if isinstance(e, ast.Constant)), site)
        if isinstance(value, ast.Call) and ast.unparse(value.func) in ("os.getenv", "os.environ.get", "getenv") and value.args and isinstance(value.args[0], ast.Constant):
            default = value.args[1] if len(value.args) > 1 else None
            has = isinstance(default, ast.Constant) and default.value is not None
            return make_setting(key, "${" + str(value.args[0].value) + (f":{default.value}" if has else "") + "}", site)  # type: ignore[union-attr]
        return make_setting(key, ast.unparse(value), site, literal=False)

    out: list[_Block] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        cls = node.func.id if isinstance(node.func, ast.Name) else node.func.attr if isinstance(node.func, ast.Attribute) else ""
        if cls not in _PY_CLASSES or (_PY_CLASSES[cls][1] == LIBRDKAFKA and not confluent):
            continue
        role, library = _PY_CLASSES[cls]
        b = _Block(f"{Path(rel).stem} ({cls})", role, library, rel)
        sources: list[ast.expr] = [k.value for k in node.keywords if k.arg is None] + list(node.args[:1])
        for src in sources:
            d = src if isinstance(src, ast.Dict) else dicts.get(src.id if isinstance(src, ast.Name) else src.attr if isinstance(src, ast.Attribute) else "")
            if d is not None:
                for k, v in zip(d.keys, d.values, strict=True):
                    if isinstance(k, ast.Constant) and (key := canonical_key(str(k.value))):
                        b.put(setting(key, v))
        for k in node.keywords:
            if k.arg and (key := canonical_key(k.arg)):
                b.put(setting(key, k.value))
        out.append(b)
    return out


# --- TypeScript / JavaScript (KafkaJS) -----------------------------------------------------------

_TS_CALL_RE = re.compile(r"\bnew\s+Kafka\s*\(|\.\s*(producer|consumer|run|subscribe|send|sendBatch)\s*\(")
_TS_ROLE = {None: COMMON, "producer": PRODUCER, "send": PRODUCER, "sendBatch": PRODUCER, "consumer": CONSUMER, "run": CONSUMER, "subscribe": CONSUMER}


def _ts_blocks(text: str, rel: str) -> list[_Block]:
    if not re.search(r"""from\s+['"]kafkajs['"]|require\(\s*['"]kafkajs['"]\s*\)""", text):
        return []
    code = blank_java_comments(text)
    stem = Path(rel).stem
    blocks: dict[str, _Block] = {}
    for m in _TS_CALL_RE.finditer(code):
        args = split_call_args(code, m.end() - 1) or []
        role = _TS_ROLE[m.group(1)]
        if m.group(1) in ("producer", "consumer", None):
            blocks.setdefault(role, _Block(stem, role, KAFKAJS, rel))
        if not args or not args[0].startswith("{"):
            continue
        site = f"{rel}:{code[:m.start()].count(chr(10)) + 1}"
        b = blocks.setdefault(role, _Block(stem, role, KAFKAJS, rel))
        for prop in split_call_args(args[0], 0) or []:
            name, colon, expr = prop.partition(":")
            name, expr = name.strip().strip("'\""), expr.strip()
            if not colon:
                continue
            if name == "ssl":
                b.put(make_setting("ssl", "true" if expr != "false" else "false", site))
            elif name == "sasl":
                b.put(make_setting("sasl", "configuré", site))
                if re.search(r"""password\s*:\s*['"][^'"$]+['"]""", expr):
                    b.put(make_setting("sasl.password", "littéral", site))
            elif name == "fromBeginning" and expr in ("true", "false"):
                b.put(make_setting("auto.offset.reset", "earliest" if expr == "true" else "latest", site))
            elif name == "readUncommitted" and expr in ("true", "false"):
                b.put(make_setting("isolation.level", "read_uncommitted" if expr == "true" else "read_committed", site))
            elif key := _KAFKAJS_KEYS.get(name):
                if re.fullmatch(r"-?\d+|true|false|(['\"]).*\1", expr):
                    b.put(make_setting(key, expr, site))
                elif ce := re.fullmatch(r"(?:\w+\.)*CompressionTypes\.(\w+)", expr):
                    b.put(make_setting(key, ce.group(1), site))
                elif env := re.search(r"""process\.env\.(\w+)(?:\s*(?:\|\||\?\?)\s*['"]([^'"]*)['"])?""", expr):
                    b.put(make_setting(key, "${" + env.group(1) + (f":{env.group(2)}" if env.group(2) else "") + "}", site))
                elif (lits := re.findall(r"""['"]([^'"]+)['"]""", expr)) and expr.startswith("["):
                    b.put(make_setting(key, ",".join(lits), site))
                else:
                    b.put(make_setting(key, expr, site, literal=False))
    common = blocks.get(COMMON)
    if common is not None:
        s = common.settings
        if "ssl" in s or "sasl" in s:
            tls = "ssl" in s and s["ssl"].value == "true"
            name = ("SASL_" if "sasl" in s else "") + ("SSL" if tls else "PLAINTEXT")
            s["security.protocol"] = Setting("security.protocol", name, name, (s.get("ssl") or s["sasl"]).site)
        s.pop("ssl", None)
        s.pop("sasl", None)
        for role, b in blocks.items():
            if role != COMMON:
                b.parents.append(common)
                common.folded = True
    return list(blocks.values())


# --- Relevé et assemblage ------------------------------------------------------------------------

_JAVA_VERSION_RES = (
    re.compile(r"<artifactId>\s*kafka-clients\s*</artifactId>\s*<version>\s*(\d+)\.(\d+)"),
    re.compile(r"org\.apache\.kafka:kafka-clients:(\d+)\.(\d+)"),
    re.compile(r"<kafka(?:-clients)?\.version>\s*(\d+)\.(\d+)"),
)
_BOOT_VERSION_RES = (
    re.compile(r"<artifactId>\s*spring-boot-(?:starter-parent|dependencies)\s*</artifactId>\s*<version>\s*(\d+)\.(\d+)"),
    re.compile(r"org\.springframework\.boot['\"]?\)?\s*version\s*\(?['\"](\d+)\.(\d+)"),
    re.compile(r"<spring-boot\.version>\s*(\d+)\.(\d+)|springBootVersion\s*=\s*['\"](\d+)\.(\d+)"),
)


def _java_client_before_3(text: str) -> bool | None:
    """Vrai si le client Java date d'avant Kafka 3.0 (``acks=1``, sans idempotence) ; Spring Boot 2.5 livrait encore 2.7."""
    for rx in _JAVA_VERSION_RES:
        if m := rx.search(text):
            return int(m.group(1)) < 3
    for rx in _BOOT_VERSION_RES:
        if m := rx.search(text):
            major, minor = (int(x) for x in m.groups() if x is not None)
            return (major, minor) < (2, 6)
    return None


def _python_kafka_before_3(text: str) -> bool | None:
    m = re.search(r"^\s*['\"]?kafka-python(?:-ng)?\s*(?:==|~=|<=|=\s*['\"][\^~]?)\s*(\d+)", text, re.M)
    return int(m.group(1)) < 3 if m else None


@dataclass
class ClientSettingsCollector:
    """Reçoit chaque fichier du relevé Kafka, puis assemble les clients de chaque service."""

    files: dict[str, list[tuple[str, str, str]]] = field(default_factory=dict)
    old_client: dict[str, dict[str, bool]] = field(default_factory=dict)

    def read(self, path: Path, rel: str, service: str) -> None:
        low, ext = path.name.lower(), path.suffix.lower()
        if is_test_path(rel):
            return
        manifest = low in ("pom.xml", "build.gradle", "build.gradle.kts", "pyproject.toml") or low.startswith("requirements") and ext == ".txt"
        config = is_application_config(path) or (ext == ".json" and low.startswith("appsettings")) or (
            ext == ".properties" and re.search(r"producer|consumer|kafka|client", low) is not None and "server" not in low) or low == "microprofile-config.properties"
        if not (manifest or config or ext in (".java", ".kt", ".cs", ".py", ".ts", ".tsx", ".js", ".mjs", ".cjs")):
            return
        if ".test." in low or ".spec." in low:
            return
        try:
            if path.stat().st_size > MAX_BYTES:
                return
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            return
        if manifest:
            for lib, found in (("java", _java_client_before_3(text)), (KAFKA_PYTHON, _python_kafka_before_3(text))):
                if found is not None:
                    self.old_client.setdefault(lib, {})[service] = found
            return
        if config or "kafka" in text.lower():
            self.files.setdefault(service, []).append((rel, "config" if config else ext, text))

    def _is_old(self, lib: str, service: str) -> bool:
        known = self.old_client.get(lib, {})
        if service in known:
            return known[service]
        # Le module hérite de la version du projet quand tous les manifestes disent la même chose.
        return bool(known) and all(known.values())

    def build(self, usage: dict[str, set[str]]) -> list[dict[str, Any]]:
        """Les clients de chaque service ; ``usage`` : rôles vus dans le graphe des flux (envois, lectures)."""
        out: list[dict[str, Any]] = []
        for service in sorted(set(self.files) | set(usage)):
            out += self._service(service, usage.get(service, set()))
        return out

    def _service(self, service: str, used: set[str]) -> list[dict[str, Any]]:
        files = self.files.get(service, [])
        base, ctx = self._config_blocks([f for f in files if f[1] == "config"])

        def lookup(prop: str) -> str | None:
            return ctx.get(normalize_property(prop))

        code: list[_Block] = []
        for rel, kind, text in files:
            if kind in (".java", ".kt"):
                code += _java_blocks(text, rel, lookup)
            elif kind == ".cs":
                code += _csharp_blocks(text, rel, lookup)
            elif kind == ".py":
                code += _python_blocks(text, rel)
            elif kind in (".ts", ".tsx", ".js", ".mjs", ".cjs"):
                code += _ts_blocks(text, rel)
        for b in code:
            shared_by = [x for x in code if x.name in b.helpers and x.path != b.path and x.role in (b.role, COMMON) and b not in x.parents]
            b.parents += shared_by
            for x in shared_by:
                x.folded = True
        replaced = {b.role: b for b in code if b.replaces_factory}
        code = [b for b in code if not b.replaces_factory]
        if not (code or base or used):
            return []

        has_dotnet = any(kind == ".cs" for _, kind, _ in files)
        for b in base:
            b.library = b.library or (LIBRDKAFKA if has_dotnet or b.path.lower().endswith(".json") else QUARKUS if any(
                x.library == QUARKUS for x in base) else JAVA)
        spring = {(b.role, b.profile): b for b in base if b.name == SPRING_BASE}
        clients: list[dict[str, Any]] = []

        def chain(role: str, profile: str) -> list[_Block]:
            """Du plus général au plus précis : commun puis rôle, sans profil puis avec."""
            keys = [(COMMON, ""), (role, "")] + ([(COMMON, profile), (role, profile)] if profile else [])
            return [spring[k] for k in keys if k in spring]

        # Spring Boot : un client par rôle employé ou réglé, et un par profil qui le modifie.
        if spring:
            written = {r for r, _ in spring if r != COMMON}
            covered = {b.role for b in code}
            roles = [r for r in (PRODUCER, CONSUMER, STREAMS, ADMIN) if r in written or r in used - covered]
            for role in roles or [COMMON]:
                clients.append(self._client(service, SPRING_BASE, role, SPRING, chain(role, ""), used, replaced.get(role)))
                for profile in sorted({p for r, p in spring if p and r in (role, COMMON)}):
                    clients.append(self._client(service, SPRING_BASE, role, SPRING, chain(role, profile), used, None, profile))
        # Les autres configurations : liens Spring Cloud Stream, canaux Quarkus, préfixes de l'application.
        others = [b for b in base if b.name != SPRING_BASE]
        shared = {"Spring Cloud Stream (binder)": "binding ", "kafka.*": "canal "}
        names = list(dict.fromkeys((b.name, b.role) for b in others))
        for name, role in names:
            child = next((s for s, prefix in shared.items() if name.startswith(prefix)), None)
            if name in shared and any(n.startswith(shared[name]) and (r == role or role == COMMON) for n, r in names):
                continue
            own = [b for b in others if b.name == name and b.role == role]
            if role == COMMON and name not in shared and any(n == name and r != COMMON for n, r in names):
                continue
            above = [b for b in others if not b.profile and (
                (child and b.name == child and b.role in (role, COMMON)) or (b.name == name and b.role == COMMON and role != COMMON))]
            plain = [b for b in own if not b.profile]
            clients.append(self._client(service, name, role, own[0].library, above + plain, used))
            for profile in sorted({b.profile for b in own if b.profile}):
                clients.append(self._client(service, name, role, own[0].library, above + plain + [b for b in own if b.profile == profile], used, None, profile))
        def code_chain(b: _Block) -> list[_Block]:
            parents = list(reversed(b.parents)) + [x for x in code if b.role != COMMON and x.role == COMMON and x.path == b.path and x not in b.parents]
            return (chain(b.role, "") if b.spring_base else []) + parents + [b]

        factories = [b for b in code if b.role == CONSUMER and b.container_factory is None and not b.folded]
        for b in code:
            if b.folded or (b.role == COMMON and any(x.path == b.path and x.role != COMMON for x in code)):
                continue
            blocks = code_chain(b)
            if b.container_factory is not None:
                # Un écouteur suit sa fabrique : celle qu'il nomme, sinon la seule du service quand elle remplace celle de Spring Boot.
                named = [f for f in factories if b.container_factory and f.name.endswith(f".{b.container_factory}")]
                own_factory = named or (factories if CONSUMER in replaced else [])
                if len(own_factory) == 1:
                    blocks = [*code_chain(own_factory[0]), b]
                elif CONSUMER in replaced:
                    blocks = [b]
            clients.append(self._client(service, b.name, b.role, b.library, blocks, used))
        # Un usage vu dans le graphe sans aucun réglage lu : le client existe, son paramétrage n'est pas dans le dépôt.
        seen = {c["role"] for c in clients}
        for role in sorted(used - seen):
            if COMMON not in seen:
                clients.append({"service": service, "client": "non lu", "role": role, "library": "", "profile": "", "settings": [],
                                "defaults": [], "used": True})
        return _merge_identical(clients)

    def _config_blocks(self, files: Iterable[tuple[str, str, str]]) -> tuple[list[_Block], dict[str, str]]:
        blocks: dict[tuple[str, str, str], _Block] = {}
        docs = [(rel, prof, flat) for rel, _, text in files for prof, flat in _config_documents(text, Path(rel).name)]
        docs.sort(key=lambda d: bool(d[1]))
        ctx: dict[str, str] = {}
        for _, prof, flat in docs:
            if not prof:
                ctx.update({normalize_property(k): v for k, v, _ in flat if v})
        ctx = {k: _resolve_composite_value(v, {n: x for n, x in ctx.items() if n != k}) for k, v in ctx.items()}
        resolved = {k: v for k, v in ctx.items() if "${" not in v}
        foreign: set[str] = set()
        has_kafka_binder = any(re.search(r"spring\.cloud\.stream\.kafka\.|binder\.brokers", k, re.I) for _, _, flat in docs for k, _, _ in flat)
        for rel, prof, flat in docs:
            name = Path(rel).name.lower()
            bare = not (name.startswith(("application", "appsettings", "microprofile")))
            for raw_key, raw, line in flat:
                target: tuple[str, str, str, str, str] | None
                if bare:
                    key = canonical_key(raw_key)
                    side = PRODUCER if "producer" in name else CONSUMER if "consumer" in name else None
                    target = (Path(rel).name, side or KEY_ROLE[key], key, JAVA, "") if key else None
                else:
                    target = _config_target(raw_key)
                if target is None:
                    continue
                client, role, key, lib, own_profile = target
                if lib == "scs-core":
                    if not has_kafka_binder:
                        continue
                    lib = SPRING
                if key == "connector":
                    if "kafka" not in raw.lower():
                        foreign.add(client)
                    continue
                profile = own_profile or prof
                b = blocks.setdefault((client, role, profile), _Block(client, role, lib, rel, profile))
                b.library = b.library or lib
                b.put(make_setting(key, raw, f"{rel}:{line}", ctx=resolved))
        return [b for b in blocks.values() if b.name not in foreign], resolved

    def _client(self, service: str, name: str, role: str, library: str, chain: list[_Block], used: set[str],
                replaced_by: _Block | None = None, profile: str = "") -> dict[str, Any]:
        merged: dict[str, tuple[Setting, bool]] = {}
        for b in chain:
            for key, s in b.settings.items():
                merged[key] = (s, not profile or b.profile == profile)
        old = self._is_old("java", service) if library in (JAVA, SPRING, QUARKUS) else self._is_old(KAFKA_PYTHON, service)
        settings = [
            {"key": k, "value": s.value, "shown": s.shown, "site": s.site, "state": s.state, "own": own,
             **({"secret_literal": True} if s.secret_literal else {})}
            for k, (s, own) in sorted(merged.items(), key=lambda kv: _key_order(kv[0]))
        ]
        defaults = library_defaults(library, role, old)
        if role == PRODUCER and "enable.idempotence" in defaults and library in (JAVA, SPRING, QUARKUS, KAFKA_PYTHON) and not old:
            # Le client active l'idempotence de lui-même, sauf si acks ou retries l'en empêchent.
            value = {k: merged[k][0].value if k in merged else defaults.get(k) for k in ("acks", "retries")}
            defaults["enable.idempotence"] = "false" if value["acks"] in ("0", "1") or value["retries"] == "0" else "true"
        client: dict[str, Any] = {
            "service": service, "client": name, "role": role, "library": library, "profile": profile, "settings": settings,
            "defaults": [{"key": k, "value": v} for k, v in defaults.items() if k not in merged],
            "used": role in used or role == COMMON,
        }
        if replaced_by is not None:
            client["replaced_by"] = {"client": replaced_by.name, "site": replaced_by.settings["__site__"].site}
        return client


def _merge_identical(clients: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Un même client créé à plusieurs endroits avec les mêmes réglages ne donne qu'une ligne, qui garde tous ses sites."""
    kept: dict[tuple[Any, ...], dict[str, Any]] = {}
    for c in clients:
        ident = (c["client"], c["role"], c["library"], c["profile"],
                 tuple((s["key"], s["shown"], s["state"], s["own"], s.get("secret_literal", False)) for s in c["settings"]))
        first = kept.setdefault(ident, c)
        if first is not c:
            for a, b in zip(first["settings"], c["settings"], strict=True):
                if b["site"] != a["site"] and b["site"] not in a.setdefault("other_sites", []):
                    a["other_sites"].append(b["site"])
    return list(kept.values())


def _key_order(key: str) -> tuple[int, str]:
    first = ("bootstrap.servers", "group.id", "application.id", "client.id", "security.protocol")
    return (first.index(key) if key in first else len(first), key)


def library_defaults(library: str, role: str, old: bool = False) -> dict[str, str]:
    """Valeurs qu'emploie la bibliothèque quand rien n'est écrit, pour les seuls réglages qui engagent la fiabilité ou la sécurité.

    Relevées dans le code des bibliothèques (kafka-clients 2.8 et 4.1, Spring Boot 3.4, SmallRye, librdkafka, kafka-python 2.0
    et 3, aiokafka, KafkaJS). ``old`` : client Java d'avant 3.0, ou kafka-python d'avant 3.0.
    """
    plain = {"security.protocol": "PLAINTEXT"}
    if role == PRODUCER:
        if library in (JAVA, SPRING, QUARKUS):
            acks, idem = ("1", "false") if old else ("all", "true")
            # Le connecteur SmallRye pose acks=1 de lui-même, ce qui coupe l'idempotence du client Java.
            acks, idem = ("1", "false") if library == QUARKUS else (acks, idem)
            return {"acks": acks, "enable.idempotence": idem, "retries": "2147483647", "delivery.timeout.ms": "120000",
                    "max.in.flight.requests.per.connection": "5", "compression.type": "none", **plain}
        if library == LIBRDKAFKA:
            return {"acks": "all", "enable.idempotence": "false", "retries": "2147483647", "delivery.timeout.ms": "300000",
                    "max.in.flight.requests.per.connection": "1000000", "compression.type": "none", **plain}
        if library == KAFKA_PYTHON:
            return {"acks": "1", "retries": "0", "compression.type": "none", **plain} if old else {
                "acks": "all", "enable.idempotence": "true", "delivery.timeout.ms": "120000", "compression.type": "none", **plain}
        if library == AIOKAFKA:
            return {"acks": "1", "enable.idempotence": "false", "compression.type": "none", **plain}
        if library == KAFKAJS:
            return {"acks": "all", "enable.idempotence": "false", "compression.type": "none", "allow.auto.create.topics": "true", **plain}
    if role == CONSUMER:
        if library in (JAVA, SPRING, QUARKUS):
            values = {"enable.auto.commit": "true" if library == JAVA else "false", "auto.offset.reset": "latest", "max.poll.records": "500",
                      "max.poll.interval.ms": "300000", "session.timeout.ms": "10000" if old else "45000", "heartbeat.interval.ms": "3000",
                      "isolation.level": "read_uncommitted", **plain}
            if library == SPRING:
                values |= {"listener.ack-mode": "BATCH", "listener.concurrency": "1"}
            return values
        if library == LIBRDKAFKA:
            return {"enable.auto.commit": "true", "enable.auto.offset.store": "true", "auto.offset.reset": "latest", "max.poll.interval.ms": "300000",
                    "session.timeout.ms": "45000", "heartbeat.interval.ms": "3000", "isolation.level": "read_committed", **plain}
        if library in (KAFKA_PYTHON, AIOKAFKA):
            return {"enable.auto.commit": "true", "auto.offset.reset": "latest", "max.poll.interval.ms": "300000",
                    "session.timeout.ms": "10000" if old or library == AIOKAFKA else "45000", "heartbeat.interval.ms": "3000",
                    "isolation.level": "read_uncommitted", **plain}
        if library == KAFKAJS:
            return {"enable.auto.commit": "true", "auto.offset.reset": "latest", "session.timeout.ms": "30000", "heartbeat.interval.ms": "3000",
                    "isolation.level": "read_committed", "allow.auto.create.topics": "true", **plain}
    if role == STREAMS:
        return {"processing.guarantee": "at_least_once", "replication.factor": "1" if old else "-1", "num.standby.replicas": "0",
                "deserialization.exception.handler": "LogAndFailExceptionHandler", **plain}
    return plain
