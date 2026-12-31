"""Relie les noms de topics et de groupes à la configuration, quelle que soit la clé qui les porte.

``@KafkaListener(topics = "${app.kafka.orders}")`` nomme sa clé : elle suffit, même sans « topic » dans son nom. Toutes les
valeurs sont donc relevées pendant le parcours, puis seules celles qu'un appel Kafka désigne sont gardées.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import re
from typing import Any

import yaml

from .kafka_topics import (
    BINDING_DESTINATION_RE,
    BINDING_GROUP_RE,
    GROUP_NAME_RE,
    TOPIC_NAME_RE,
    _config_entry,
    _extract_yaml_docs_with_context,
    normalize_property,
)

_PROFILE_FILE_RE = re.compile(r"^(?:application-(.+)\.(?:ya?ml|properties)|appsettings\.(.+)\.json)$", re.I)
_CHANNEL_RE = re.compile(r"^(?:%[\w,-]+\.)?mp\.messaging\.(incoming|outgoing)\.(\"[^\"]+\"|[^.]+)\.(.+)$")
_REFERENCE_RE = re.compile(r"\$\{([^}:]+)(?::[^}]*)?\}")
_BINDER_RE = re.compile(r"spring-cloud-(?:stream-binder|starter-stream)-(kafka|rabbit|kinesis|pubsub|pulsar|solace|servicebus|eventhubs)")
BUILD_FILES = ("pom.xml", "build.gradle", "build.gradle.kts")


def extract_config_values(text: str, rel: str, properties: bool = False) -> list[dict[str, Any]]:
    """Toutes les valeurs simples d'un fichier de configuration, le temps de savoir lesquelles sont désignées."""
    out: list[dict[str, Any]] = []

    def keep(prop: str, raw: str, line: int, ctx: dict[str, str] | None) -> None:
        # Une valeur longue ou à espaces n'est ni un topic, ni un groupe, ni une liste des deux.
        if raw.strip() and len(raw) <= 600 and re.fullmatch(r"[\w.,:${}\s-]+", raw):
            out.append({"kind": "kafka_config_value", "symbol": prop, "path": rel, "start_line": line, "end_line": line,
                        "details": {"property": prop, "raw": raw.strip(), "context": ctx}})

    if properties:
        values: list[tuple[str, str, int]] = []
        for ln, line in enumerate(text.splitlines(), 1):
            if m := re.match(r"^\s*([^#!=:\s][^=:\s]*)\s*[=:]\s*(.*)$", line):
                values.append((m.group(1), m.group(2), ln))
        ctx = {normalize_property(k): v.strip() for k, v, _ in values if v.strip()}
        for prop, raw, ln in values:
            keep(prop, raw, ln, ctx)
        return out

    def walk(node: yaml.Node, path: list[str], ctx: dict[str, str]) -> None:
        if isinstance(node, yaml.MappingNode):
            for k, v in node.value:
                if isinstance(k, yaml.ScalarNode):
                    walk(v, [*path, str(k.value)], ctx)
        elif isinstance(node, yaml.SequenceNode):
            for item in node.value:
                if isinstance(item, yaml.ScalarNode):
                    keep(".".join(path), str(item.value), item.start_mark.line + 1, ctx)
        elif isinstance(node, yaml.ScalarNode) and node.tag.endswith(":str") and path:
            keep(".".join(path), str(node.value), node.start_mark.line + 1, ctx)

    for doc, ctx in _extract_yaml_docs_with_context(text):
        walk(doc, [], ctx)
    return out


def extract_binders(path: Path, rel: str) -> list[dict[str, Any]]:
    """Les binders Spring Cloud Stream d'un module : un binding RabbitMQ n'est pas un topic Kafka."""
    if path.name not in BUILD_FILES:
        return []
    found = sorted(set(_BINDER_RE.findall(path.read_text(encoding="utf-8", errors="replace"))))
    return [{"kind": "scs_binder", "symbol": path.name, "path": rel, "start_line": 1, "end_line": 1, "details": {"binders": found}}] if found else []


def _references(events: Sequence[dict[str, Any]]) -> tuple[set[str], set[str]]:
    """Les clés désignées par un appel : ``(topics, groupes)``."""
    topics: set[str] = set()
    groups: set[str] = set()
    for e in events:
        d, kind = e.get("details", {}), e.get("kind")
        if kind in ("kafka_producer", "kafka_consumer") and d.get("property"):
            topics.add(normalize_property(d["property"]))
        elif kind == "kafka_consumer_group" and d.get("property"):
            groups.add(normalize_property(d["property"]))
        elif kind == "kafka_listener":
            topics |= {normalize_property(k) for k in _REFERENCE_RE.findall(d.get("topics_clause") or d.get("annotation") or "")}
            groups |= {normalize_property(k) for k in _REFERENCE_RE.findall(d.get("group_id") or "")}
        if d.get("group_property"):
            groups.add(normalize_property(d["group_property"]))
    return topics, groups


def link_config_values(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Garde les valeurs désignées par un appel, sous la forme des clés déjà reconnues, et oublie les autres."""
    values = [e for e in events if e.get("kind") == "kafka_config_value"]
    kept = [e for e in events if e.get("kind") != "kafka_config_value"]
    if not values:
        return kept
    topics, groups = _references(kept)
    known = {(e["kind"], e["path"], normalize_property(e["details"]["property"])) for e in kept if e.get("kind") in ("kafka_topic_config", "kafka_group_config")}
    for e in values:
        d = e["details"]
        key = re.sub(r"^%[\w,-]+\.", "", normalize_property(d["property"]))
        if key in topics and ("kafka_topic_config", e["path"], normalize_property(d["property"])) not in known:
            kept += [{**x, "service": e.get("service", "")} for x in _config_entry(d["property"], d["raw"], e["path"], e["start_line"], d["context"])]
        if key in groups and ("kafka_group_config", e["path"], normalize_property(d["property"])) not in known and GROUP_NAME_RE.match(d["raw"]):
            kept.append({**{k: v for k, v in e.items() if k != "details"}, "kind": "kafka_group_config",
                         "details": {"property": d["property"], "group": d["raw"], "referenced": True}})
    return kept


def _profile(e: dict[str, Any]) -> str:
    prop = str(e["details"].get("property", ""))
    if prop.startswith("%"):
        return prop[1:].split(".", 1)[0]
    m = _PROFILE_FILE_RE.match(e["path"].rsplit("/", 1)[-1])
    return (m.group(1) or m.group(2)) if m else ""


def prefer_base_profile(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Une valeur d'environnement (``application-dev.yml``) cède à celle du fichier commun : un seul nom, pas deux possibles."""
    def key(e: dict[str, Any]) -> tuple[str, str, str]:
        return e["kind"], e.get("service", ""), re.sub(r"^%[\w,-]+\.", "", normalize_property(e["details"]["property"]))

    kinds = ("kafka_topic_config", "kafka_group_config")
    base = {key(e) for e in events if e.get("kind") in kinds and not _profile(e) and (e["details"].get("topic") or e["details"].get("group"))
            and e["details"].get("source") != "java_default"}
    return [e for e in events if e.get("kind") not in kinds or not (p := _profile(e)) or p.lower() != "test" and key(e) not in base]


def drop_other_binders(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Écarte les bindings d'un module qui déclare un autre broker, et pas Kafka."""
    binders: dict[str, set[str]] = {}
    for e in events:
        if e.get("kind") == "scs_binder":
            binders.setdefault(e.get("service", ""), set()).update(e["details"]["binders"])
    other = {s for s, names in binders.items() if "kafka" not in names}

    def bound(e: dict[str, Any]) -> bool:
        prop = str(e.get("details", {}).get("property", ""))
        return e.get("kind") == "scs_bridge" or bool(BINDING_DESTINATION_RE.search(prop) or BINDING_GROUP_RE.search(prop))

    return [e for e in events if e.get("kind") != "scs_binder" and not (e.get("service", "") in other and bound(e))]


def default_destinations(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Les bindings actifs sans ``destination`` : Spring Cloud Stream donne alors au topic le nom du binding.

    Seulement dans un module dont le binder est Kafka, et pour une fonction active (nommée, ou seule du module).
    """
    kafka = {e.get("service", "") for e in events if e.get("kind") == "scs_binder" and e["details"]["binders"] == ["kafka"]}
    bound = {(e.get("service", ""), m.group(1)) for e in events if e.get("kind") in ("kafka_topic_config", "kafka_config_value")
             and (m := BINDING_DESTINATION_RE.search(str(e["details"].get("property", ""))))}
    out = []
    for e in events:
        # Forme courte : « bindings.process-in-0: words » donne la destination sans la clé.
        if e.get("kind") == "kafka_config_value" and (m := re.search(r"(?:^|\.)stream\.bindings\.([^.]+-(?:in|out)-\d+)$", e["details"]["property"])) and TOPIC_NAME_RE.match(e["details"]["raw"]):
            bound.add((e.get("service", ""), m.group(1)))
            out.append({**e, "kind": "kafka_topic_config", "details": {"property": f"{e['details']['property']}.destination", "topic": e["details"]["raw"]}})
    for service in sorted(kafka):
        beans = {e["details"]["function"]: e for e in events if e.get("kind") == "scs_function_bean" and e.get("service", "") == service}
        defined = [e["details"].get("functions") for e in events if e.get("kind") == "scs_function_definition" and e.get("service", "") == service]
        active = {f for names in defined for f in names or []} if defined else set(beans) if len(beans) == 1 else set()
        for name in sorted(active & set(beans)):
            bean = beans[name]
            for i, sense in [*((i, "in") for i in range(len(bean["details"]["inputs"]))), *((i, "out") for i in range(len(bean["details"]["outputs"])))]:
                if (service, binding := f"{name}-{sense}-{i}") not in bound:
                    out.append({**bean, "kind": "kafka_topic_config", "details": {"property": f"spring.cloud.stream.bindings.{binding}.destination", "topic": binding}})
    return out


def resolve_bridges(events: list[dict[str, Any]]) -> None:
    """``StreamBridge.send("orders-out-0")`` devient un envoi vers la destination du binding ; sans destination, vers ce nom."""
    destinations: dict[tuple[str, str], set[str]] = {}
    for e in events:
        if e.get("kind") == "kafka_topic_config" and e["details"].get("topic") and (m := BINDING_DESTINATION_RE.search(e["details"]["property"])):
            destinations.setdefault((e.get("service", ""), m.group(1)), set()).add(e["details"]["topic"])
    for e in events:
        if e.get("kind") != "scs_bridge":
            continue
        d = e["details"]
        e["kind"] = "kafka_producer"
        if not (binding := d.pop("binding", None)):
            continue
        found = destinations.get((e.get("service", ""), binding)) or {binding}
        if len(found) == 1 and TOPIC_NAME_RE.match(name := next(iter(found))):
            d["topic"] = name
        else:
            d["topic_expression"], d["candidates"] = f'"{binding}"', sorted(found)


def resolve_channels(events: list[dict[str, Any]], values: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Un canal MicroProfile devient un envoi ou une lecture de son topic, si son connecteur est Kafka.

    Sans clé ``topic``, le topic porte le nom du canal. Un canal sans configuration, alimenté et lu dans le même service,
    reste en mémoire ; sinon, son topic est inconnu et l'appel est compté non résolu.
    """
    settings: dict[tuple[str, str, str], dict[str, str]] = {}
    kafka: set[str] = set()
    for v in values:
        d = v["details"]
        if d["property"].startswith("%test"):
            continue
        if "smallrye-kafka" in d["raw"]:
            kafka.add(v.get("service", ""))
        if m := _CHANNEL_RE.match(d["property"]):
            settings.setdefault((v.get("service", ""), m.group(1), m.group(2).strip('"')), {}).setdefault(m.group(3), d["raw"])
    channels = [e for e in events if e.get("kind") == "mp_channel"]
    senses = {(e.get("service", ""), e["details"]["channel"], e["details"]["sense"]) for e in channels}
    used: set[tuple[str, str, str]] = set()
    out = [e for e in events if e.get("kind") != "mp_channel"]
    for e in channels:
        d, service = dict(e["details"]), e.get("service", "")
        channel, sense = d.pop("channel"), d.pop("sense")
        conf = settings.get((service, sense, channel))
        if conf is None:
            other = "outgoing" if sense == "incoming" else "incoming"
            if service not in kafka or (service, channel, other) in senses:
                continue
            d["topic_expression"] = f"canal {channel}, sans configuration"
        elif conf.get("connector", "kafka").endswith("kafka"):
            used.add((service, sense, channel))
            topic = conf.get("topic") or conf.get("topics") or channel
            names = [t.strip() for t in topic.split(",")]
            if m_ph := re.fullmatch(r"\$\{([^}:]+)(?::([^}]+))?\}", topic):
                names = [m_ph.group(2)] if m_ph.group(2) else [topic]
            if all(TOPIC_NAME_RE.match(n) for n in names):
                d.update({"topic": names[0]} if len(names) == 1 else {"topics": names})
            else:
                d["topic_expression"] = topic
            if sense == "incoming" and GROUP_NAME_RE.match(conf.get("group.id", "")):
                d["group"] = conf["group.id"]
        else:
            continue
        out.append({**e, "kind": "kafka_consumer" if sense == "incoming" else "kafka_producer", "details": d})
    return out


__all__ = ["default_destinations", "drop_other_binders", "extract_binders", "extract_config_values", "link_config_values", "prefer_base_profile", "resolve_bridges", "resolve_channels"]
