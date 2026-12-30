"""Graphe des flux Kafka : services producteurs → topics → services consommateurs, avec leurs bases.

Construit sur ``extract_spec_surfaces`` (envois, lectures, écouteurs, configuration) et sur un relevé
des accès base de données par service. Ce que le graphe s'interdit :

- inventer un nom — un appel dont le topic n'a pas pu être lu reste dans ``unresolved``, avec son
  fichier et sa ligne, et ``coverage.complete`` passe à faux ;
- conclure à l'absence d'une base — un service sans indice est « non détecté », pas « sans base » ;
- confondre configurer et utiliser — un topic seulement présent dans la configuration d'un service
  est relié par une arête « configure », en pointillés, pas « produit » ni « consomme ».
"""

from __future__ import annotations

from collections.abc import Sequence
from html import escape as _html_escape
from pathlib import Path
import re
import tempfile
from typing import Any

from myarchitec.common.visual_theme import ROLES
from myarchitec.common.workspace import prepare_output_dir

from .catalog_info import IdentityResolver, merge_identities
from .kafka_client_review import REVIEW_HEADERS, REVIEW_TITLE, SETTINGS_HEADERS, SETTINGS_TITLE, build_client_settings, review_rows, settings_rows, settings_sentence
from .kafka_clients import CONSUMER, PRODUCER, STREAMS, ClientSettingsCollector
from .kafka_constants import SharedConstants, resolve_shared_constants
from .kafka_polyglot import options_note
from .db_access import declared_drivers, scan_file_for_database, summarize_database
from .kafka_topics import (
    BINDING_DESTINATION_RE,
    BINDING_GROUP_RE,
    BUILTIN_BINDINGS,
    FUNCTIONAL_BINDING_RE,
    GROUP_NAME_RE,
    PLACEHOLDER_RE,
    TOPIC_NAME_RE,
    extract_kafka_serialization,
    normalize_property,
)
from .landscape_page import DARK_BUTTON, DARK_JS, HTML_STYLE
from .spec_surfaces import _scan_root, new_buckets, resolve_messaging, scan_roots

LISTENER_TOPICS_RE = re.compile(r"\btopics\s*=\s*(\{[^}]*\}?|\"[^\"]*\"|[^,)]+)")
QUOTED_RE = re.compile(r'"([^"]*)"')
MAX_TOPICS = 200
_DLT_TOPIC_RE = re.compile(r"(?:^|[._-])(?:dlt|dlq|dead[_-]?letter)(?:$|[._-])", re.IGNORECASE)
_RETRY_TOPIC_RE = re.compile(r"(?:^|[._-])retry(?:$|[._-]|\d)", re.IGNORECASE)
_PROTO_MSG_RE = re.compile(r"^\s*message\s+([A-Za-z_]\w*)\s*\{", re.MULTILINE)


def classify_topic_role(name: str) -> str:
    """Classe un topic Kafka : ``streams_internal``, ``dlt_dlq``, ``retry`` ou ``business``."""
    if (
        name.endswith(("-changelog", "-repartition"))
        or "-KSTREAM-" in name
        or "-KTABLE-" in name
    ):
        return "streams_internal"
    if _DLT_TOPIC_RE.search(name):
        return "dlt_dlq"
    if _RETRY_TOPIC_RE.search(name):
        return "retry"
    return "business"


_ROLE_LABELS = {"dlt_dlq": "file d'erreurs", "retry": "nouvel essai", "streams_internal": "interne à Kafka Streams"}


def topic_role_label(topic: dict[str, Any]) -> str:
    """« nouvel essai · OrderCreated » : rôle technique du topic, s'il en a un, puis ses deux premiers types de message."""
    role = topic.get("role") or classify_topic_role(topic["name"])
    return " · ".join(x for x in (_ROLE_LABELS.get(role, ""), ", ".join((topic.get("message_types") or [])[:2])) if x)


def _class_def(name: str, role: str) -> str:
    fill, edge, ink = ROLES[role]
    return f"    classDef {name} fill:{fill},stroke:{edge},color:{ink}"


def dot_colors(role: str) -> str:
    fill, edge, ink = ROLES[role]
    return f'fillcolor="{fill}", color="{edge}", fontcolor="{ink}"'


def _site(entry: dict[str, Any]) -> str:
    return f"{entry['path']}:{entry.get('start_line', 0)}"


def _listener_topics(
    entry: dict[str, Any], config: dict[tuple[str, str], set[str]], constants: SharedConstants | None = None
) -> tuple[list[str], list[str]]:
    """Les topics d'un ``@KafkaListener`` : littéraux, ou ``${prop}`` résolu dans le même service."""
    details = entry.get("details", {})
    # La clause complète d'abord : l'annotation affichée est coupée à 120 caractères.
    annotation = f"topics = {details['topics_clause']}" if details.get("topics_clause") else details.get("annotation", "")
    m = LISTENER_TOPICS_RE.search(annotation)
    if not m:
        reason = "motif de topics (topicPattern)" if "topicPattern" in annotation else "écouteur sans topics lisibles"
        return [], [reason]
    topics: list[str] = []
    problems: list[str] = []
    quoted = QUOTED_RE.findall(m.group(1))
    if not quoted:
        return _listener_constant_topics(entry, m.group(1), constants)
    # « #{'${app.topics}'.split(',')} » : la liste est celle de la clé.
    for raw in (x for q in quoted for x in (re.findall(r"\$\{[^}]+\}", q) if q.lstrip().startswith("#{") and "${" in q else [q])):
        raw = raw.strip()
        m_ph = PLACEHOLDER_RE.match(raw)
        if m_ph:
            values = config.get((entry.get("service", ""), normalize_property(m_ph.group(1))), set())
            if len(values) == 1 or values and any("split(" in q for q in quoted):
                topics += sorted(values)
            elif m_ph.group(2) and TOPIC_NAME_RE.match(m_ph.group(2)):
                topics.append(m_ph.group(2))
            else:
                problems.append(f"nom paramétré « {raw} », non résolu")
        elif TOPIC_NAME_RE.match(raw):
            topics.append(raw)
        else:
            problems.append(f"nom « {raw} » illisible")
    if len(annotation) >= 120 and not details.get("topics_clause"):
        problems.append("annotation coupée à 120 caractères : la liste peut manquer")
    return topics, problems


def _listener_constant_topics(
    entry: dict[str, Any], raw: str, constants: SharedConstants | None
) -> tuple[list[str], list[str]]:
    """``topics = Topics.ORDERS`` ou ``{Topics.A, Topics.B}`` : chaque constante lue dans le dépôt, ou rien."""
    refs = [r.strip() for r in raw.strip().strip("{}").split(",") if r.strip()]
    topics: list[str] = []
    problems: list[str] = []
    for ref in refs:
        value, _, candidates = constants.resolve(ref, entry["path"], TOPIC_NAME_RE) if constants else (None, [], [])
        if value:
            topics.append(value)
        elif candidates:
            problems.append(f"topics donnés par une constante ({ref}), valeurs possibles : {', '.join(candidates)}")
        else:
            problems.append(f"topics donnés par une constante ({ref})")
    return topics, problems


def _is_streams_property(prop: str) -> bool:
    return "streams" in prop.lower() and "application" in prop.lower()


class _Groups:
    """Les groupes de consommateurs de chaque service : configuration, code, écouteurs.

    Ne nomme un groupe que s'il est lu sans ambiguïté ; un ``${…}`` sans valeur ou un identifiant
    calculé reste une expression, que l'appelant range parmi les appels non résolus.
    """

    def __init__(self, events: list[dict[str, Any]]) -> None:
        self.config: dict[tuple[str, str], set[str]] = {}
        self.declared: dict[str, dict[str, list[str]]] = {}
        self.by_path: dict[tuple[str, str, str], set[str]] = {}
        self.referenced: set[tuple[str, str]] = set()
        for e in events:
            d = e.get("details", {})
            if e.get("kind") == "kafka_group_config" and d.get("group"):
                svc = e.get("service", "")
                if d.get("referenced"):
                    # Clé désignée par un écouteur : elle vaut pour lui, pas pour tout le service.
                    self.referenced.add((svc, normalize_property(d["property"])))
                self.config.setdefault((svc, normalize_property(d["property"])), set()).add(d["group"])
                self.declare(svc, d["group"], _site(e))

    def declare(self, service: str, group: str, site: str) -> None:
        sites = self.declared.setdefault(service, {}).setdefault(group, [])
        if site not in sites:
            sites.append(site)

    def _single(self, service: str, streams: bool) -> str | None:
        values = {
            g for (svc, prop), gs in self.config.items() if svc == service
            and (svc, prop) not in self.referenced and _is_streams_property(prop) == streams and "bindings" not in prop for g in gs
        }
        return next(iter(values)) if len(values) == 1 else None

    def default(self, service: str) -> str | None:
        """``spring.kafka.consumer.group-id`` et ses pareils, quand une seule valeur est lue."""
        return self._single(service, streams=False)

    def streams_id(self, service: str) -> str | None:
        return self._single(service, streams=True)

    def resolve(self, service: str, raw: str) -> str | None:
        m_ph = PLACEHOLDER_RE.match(raw)
        if not m_ph:
            return raw if GROUP_NAME_RE.match(raw) else None
        values = self.config.get((service, normalize_property(m_ph.group(1))), set())
        if len(values) == 1:
            return next(iter(values))
        default = m_ph.group(2)
        return default if default and GROUP_NAME_RE.match(default) else None


class _Functions:
    """Spring Cloud Stream : quels bindings ``<fonction>-in-<n>`` / ``-out-<n>`` sont actifs.

    Un binding n'est lu comme une lecture ou un envoi que si sa fonction est active : nommée dans
    ``spring.cloud.function.definition`` du service, ou, sans définition, seul ``@Bean`` fonctionnel du
    service — la détection automatique de Spring Cloud Stream ne lie rien quand il y en a plusieurs. Sinon
    le topic reste « configuré » : sa destination est écrite, rien ne dit qu'elle est utilisée.

    Ancien style : un binding est actif s'il est un canal ``@Input`` / ``@Output`` d'une interface que le
    service lie par ``@EnableBinding`` (``Sink``, ``Source``, ``Processor`` ou une interface du dépôt).
    """

    def __init__(self, events: list[dict[str, Any]]) -> None:
        self.defined: dict[str, set[str]] = {}
        self.beans: dict[str, dict[str, dict[str, Any]]] = {}
        self.groups: dict[tuple[str, str], str] = {}
        # Ancien style : interfaces liées par @EnableBinding, canaux de chaque interface, types des @StreamListener.
        self.enabled: dict[str, set[str]] = {}
        self.channels: dict[str, dict[str, str]] = {k: dict(v) for k, v in BUILTIN_BINDINGS.items()}
        self.channel_constants: dict[tuple[str, str], str] = {}
        self.listener_types: dict[tuple[str, str], str] = {}
        for e in events:
            d, svc, kind = e.get("details", {}), e.get("service", ""), e.get("kind")
            if kind == "scs_function_definition":
                # Une définition illisible (« ${…} ») laisse le service sans fonction active connue.
                self.defined.setdefault(svc, set()).update(d.get("functions", []))
            elif kind == "scs_function_bean":
                self.beans.setdefault(svc, {})[d["function"]] = d
            elif kind == "scs_enable_binding":
                self.enabled.setdefault(svc, set()).update(d.get("interfaces", []))
            elif kind == "scs_channel" and d.get("binding"):
                self.channels.setdefault(d["interface"], {})[d["binding"]] = d["direction"]
                if d.get("constant"):
                    self.channel_constants[(d["interface"], d["constant"])] = d["binding"]
            elif kind == "kafka_group_config" and d.get("group"):
                m = BINDING_GROUP_RE.search(d.get("property", ""))
                if m:
                    self.groups[(svc, m.group(1))] = d["group"]

        for e in events:
            d = e.get("details", {})
            if e.get("kind") == "scs_stream_listener" and d.get("message_type"):
                binding = d.get("binding")
                if not binding and "." in d.get("target", ""):
                    iface, const = d["target"].rsplit(".", 1)
                    binding = self.channel_constants.get((iface.rsplit(".", 1)[-1], const))
                if binding:
                    self.listener_types[(e.get("service", ""), binding)] = d["message_type"]

    def legacy(self, service: str, binding: str) -> str | None:
        """La direction d'un canal d'une interface liée par ``@EnableBinding`` dans le service."""
        for iface in self.enabled.get(service, set()):
            direction = self.channels.get(iface, {}).get(binding)
            if direction:
                return direction
        return None

    def active(self, service: str) -> set[str]:
        if service in self.defined:
            return self.defined[service]
        beans = self.beans.get(service, {})
        return set(beans) if len(beans) == 1 else set()

    def binding(self, e: dict[str, Any]) -> tuple[str, str | None, str] | None:
        """``(rôle, type de message, binding)`` pour la destination d'un binding fonctionnel actif."""
        service = e.get("service", "")
        m = BINDING_DESTINATION_RE.search(e.get("details", {}).get("property", ""))
        mb = FUNCTIONAL_BINDING_RE.match(m.group(1)) if m else None
        if m and not (mb and mb.group(1) in self.active(service)):
            direction = self.legacy(service, m.group(1))
            if not direction:
                return None
            role = "consumes" if direction == "in" else "produces"
            value_type = self.listener_types.get((service, m.group(1))) if direction == "in" else None
            return role, value_type, m.group(1)
        if not m or not mb:
            return None
        bean = self.beans.get(service, {}).get(mb.group(1), {})
        types = bean.get("inputs" if mb.group(2) == "in" else "outputs", [])
        index = int(mb.group(3))
        return ("consumes" if mb.group(2) == "in" else "produces",
                types[index] if index < len(types) else None, m.group(1))

    def group(self, service: str, binding: str) -> str | None:
        return self.groups.get((service, binding))


def build_kafka_flow(
    events: list[dict[str, Any]],
    databases: dict[str, list[dict[str, Any]]],
    drivers: dict[str, list[str]] | None = None,
    schemas: dict[str, str] | None = None,
    constants: SharedConstants | None = None,
    serializers: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Le graphe, sans lecture de fichiers : ce que les tests exercent.

    ``schemas`` : nom d'un enregistrement Avro/Protobuf/AsyncAPI → fichier, pour rattacher un type de message.
    """
    config: dict[tuple[str, str], set[str]] = {}
    for e in events:
        d = e.get("details", {})
        if e.get("kind") == "kafka_topic_config" and d.get("topic"):
            config.setdefault((e.get("service", ""), normalize_property(d["property"])), set()).add(d["topic"])

    edges: dict[tuple[str, str, str], list[str]] = {}
    edge_groups: dict[tuple[str, str], set[str]] = {}
    edge_types: dict[tuple[str, str, str], set[str]] = {}
    edge_pkeys: dict[tuple[str, str], set[str]] = {}
    edge_has_pkey_flags: dict[tuple[str, str], list[bool]] = {}
    method_consumes: dict[tuple[str, str, str], list[tuple[str, str]]] = {}
    method_produces: dict[tuple[str, str, str], list[tuple[str, str]]] = {}
    unresolved: list[dict[str, Any]] = []
    groups = _Groups(events)
    functions = _Functions(events)
    configured: list[tuple[str, str, str]] = []

    def _event_method(e: dict[str, Any]) -> str | None:
        if e.get("enclosing_method"):
            return str(e["enclosing_method"])
        d = e.get("details") or {}
        if d.get("enclosing_method"):
            return str(d["enclosing_method"])
        sym = str(e.get("symbol") or "")
        if e.get("kind") == "kafka_listener" and "." in sym:
            return sym.rsplit(".", 1)[-1]
        return None

    replay_sites: set[tuple[str, str, str]] = set()

    def edge(service: str, topic: str, kind: str, site: str, message_type: str | None = None) -> None:
        sites = edges.setdefault((service, topic, kind), [])
        if site not in sites:
            sites.append(site)
        if message_type:
            edge_types.setdefault((service, topic, kind), set()).add(message_type)

    def miss(e: dict[str, Any], role: str, reason: str) -> None:
        unresolved.append(
            {"service": e.get("service", ""), "role": role, "path": e["path"], "line": e.get("start_line", 0),
             "call": e.get("details", {}).get("call", e.get("kind")), "reason": reason}
        )

    for e in events:
        d = e.get("details", {})
        service = e.get("service", "")
        if e.get("kind") == "kafka_consumer_group":
            name = d.get("group")
            if not name and d.get("property"):
                name = groups.resolve(service, "${" + d["property"] + "}")
            if name:
                name = str(name).strip().rstrip(".")
            if name:
                groups.declare(service, name, _site(e))
                groups.by_path.setdefault((service, e["path"], d.get("call", "")), set()).add(name)
            else:
                miss(e, "groupe", f"identifiant de groupe « {d.get('group_expression', '?')} » non résolu" + options_note(d))
        elif e.get("kind") == "kafka_group_config" and not d.get("group"):
            miss(e, "groupe", f"groupe « {d.get('group_expression', '?')} » non résolu ({d.get('property')})")

    def consumer_group(e: dict[str, Any]) -> str | None:
        """Le groupe sous lequel lit un appel : le sien s'il est écrit, sinon celui du service."""
        service, d = e.get("service", ""), e.get("details", {})
        # Un conteneur déclaré en code porte le groupe de sa méthode : il prime sur celui du fichier.
        if d.get("group"):
            return str(d["group"]).strip().rstrip(".") or None
        if d.get("group_property") and (g := groups.resolve(service, "${" + d["group_property"] + "}")):
            return str(g).strip().rstrip(".") or None
        if str(d.get("call", "")).startswith("StreamsBuilder"):
            in_file = groups.by_path.get((service, e["path"], "application.id"), set())
            res = next(iter(in_file)) if len(in_file) == 1 else groups.streams_id(service)
            return str(res).strip().rstrip(".") if res else None
        in_file = set().union(
            *(v for (svc, path, call), v in groups.by_path.items()
              if svc == service and path == e["path"] and call != "application.id")
        )
        res = next(iter(in_file)) if len(in_file) == 1 else groups.default(service)
        return str(res).strip().rstrip(".") if res else None

    for e in events:
        kind = e.get("kind")
        d = e.get("details", {})
        service = e.get("service", "")
        if kind in ("kafka_producer", "kafka_consumer"):
            role = "produces" if kind == "kafka_producer" else "consumes"
            resolved_topics = [d["topic"]] if d.get("topic") else [str(t) for t in (d.get("topics") or []) if t]
            if resolved_topics:
                m_name = _event_method(e)
                has_pk = e["has_partition_key"] if "has_partition_key" in e else d.get("has_partition_key")
                pk_val = e.get("partition_key") or d.get("partition_key")
                cg = consumer_group(e) if role == "consumes" else None
                for tname in resolved_topics:
                    edge(service, tname, role, _site(e), d.get("message_type"))
                    if d.get("replay"):
                        replay_sites.add((service, tname, _site(e)))
                    if m_name and e.get("path"):
                        if role == "produces":
                            method_produces.setdefault((service, e["path"], m_name), []).append((tname, _site(e)))
                        else:
                            method_consumes.setdefault((service, e["path"], m_name), []).append((tname, _site(e)))
                    if role == "produces":
                        if has_pk is not None:
                            edge_has_pkey_flags.setdefault((service, tname), []).append(bool(has_pk))
                        if pk_val:
                            edge_pkeys.setdefault((service, tname), set()).add(str(pk_val))
                    if cg:
                        edge_groups.setdefault((service, tname), set()).add(cg)
            elif d.get("topic_pattern"):
                miss(e, role, f"motif « {d['topic_pattern']} »")
            else:
                reason = f"« {d.get('topic_expression', '?')} » non résolu"
                if d.get("candidates"):
                    reason += f" (valeurs possibles : {', '.join(d['candidates'])})"
                reason += options_note(d)
                miss(e, role, reason)
        elif kind == "kafka_listener":
            topics, problems = _listener_topics(e, config, constants)
            group = None
            if d.get("group_id"):
                group = groups.resolve(service, d["group_id"])
                if group:
                    groups.declare(service, group, _site(e))
                else:
                    problems.append(f"groupe « {d['group_id']} » non résolu")
            elif d.get("group_constant"):
                # Une constante n'est pas un nom : sans valeur unique dans le dépôt, le groupe reste inconnu.
                group = constants.resolve(d["group_constant"], e["path"], GROUP_NAME_RE)[0] if constants else None
                if group:
                    groups.declare(service, group, _site(e))
                else:
                    problems.append(f"groupe donné par une constante ({d['group_constant']}), non résolu")
            else:
                group = groups.default(service)
            m_name = _event_method(e)
            for t in topics:
                edge(service, t, "consumes", _site(e), d.get("message_type"))
                if m_name and e.get("path"):
                    method_consumes.setdefault((service, e["path"], m_name), []).append((t, _site(e)))
                if group:
                    edge_groups.setdefault((service, t), set()).add(group)
            for p in problems:
                miss(e, "consumes", p)
        elif kind == "kafka_topic_config" and (bound := functions.binding(e)):
            role, value_type, binding = bound
            if d.get("topic"):
                edge(service, d["topic"], role, _site(e), value_type)
                if role == "consumes" and (g := functions.group(service, binding)):
                    edge_groups.setdefault((service, d["topic"]), set()).add(g)
            else:
                miss(e, role, f"destination du binding {binding} « {d.get('topic_expression', '?')} » non résolue")
        elif kind == "kafka_topic_config" and d.get("topic") and d.get("source") != "java_default":
            configured.append((service, d["topic"], _site(e)))

    for service, topic, site in configured:
        if not any((service, topic, k) in edges for k in ("produces", "consumes")):
            edge(service, topic, "configures", site)

    clients = {e.get("service", "") for e in events if e.get("kind") == "kafka_client"}
    services = sorted(
        {s for s, _, _ in edges} | {u["service"] for u in unresolved} | clients | set(databases) | set(groups.declared)
    )
    topics_all = sorted({t for _, t, _ in edges})
    topics = topics_all[:MAX_TOPICS]

    topic_rows = []
    for t in topics:
        role = classify_topic_role(t)
        p_flags = [fl for (s, tt), fls in edge_has_pkey_flags.items() if tt == t for fl in fls]
        p_keys = sorted({pk for (s, tt), pks in edge_pkeys.items() if tt == t for pk in pks})
        t_row: dict[str, Any] = {
            "name": t,
            "role": role,
            "is_internal": role != "business",
            "producers": sorted({s for s, tt, k in edges if tt == t and k == "produces"}),
            "consumers": sorted({s for s, tt, k in edges if tt == t and k == "consumes"}),
            "configured_by": sorted({s for s, tt, k in edges if tt == t and k == "configures"}),
        }
        if p_keys:
            t_row["partition_keys"] = p_keys
        if p_flags and not any(p_flags):
            t_row["missing_partition_key"] = True
        topic_rows.append(t_row)
    for row in topic_rows:
        if not row["producers"] and not row["consumers"]:
            row["note"] = "seulement configuré : aucun envoi ni lecture lu"
        elif not row["producers"]:
            row["note"] = "aucun producteur lu dans ce code (producteur externe ou non résolu)"
        elif not row["consumers"]:
            row["note"] = "aucun consommateur lu dans ce code (consommateur externe ou non résolu)"

    streams_services: set[str] = {
        e.get("service", "")
        for e in events
        if str(e.get("details", {}).get("call", "")).startswith("StreamsBuilder")
        or e.get("details", {}).get("call") == "application.id"
    }
    internal_streams_topics = [t for t in topics_all if classify_topic_role(t) == "streams_internal"]

    service_rows = []
    for s in services:
        svc_groups = sorted(groups.declared.get(s, {}).items())
        is_streams = s in streams_services or any(
            t.startswith(f"{g}-") for g, _ in svc_groups for t in internal_streams_topics
        )
        svc_entry: dict[str, Any] = {
            "name": s,
            "node_type": "streams_app" if is_streams else "service",
            "produces": sorted({t for ss, t, k in edges if ss == s and k == "produces"}),
            "consumes": sorted({t for ss, t, k in edges if ss == s and k == "consumes"}),
            "configures": sorted({t for ss, t, k in edges if ss == s and k == "configures"}),
            "consumer_groups": [
                {"group": g, "sites": sites, "topics": sorted(t for (ss, t), gs in edge_groups.items() if ss == s and g in gs)}
                for g, sites in svc_groups
            ],
            "unresolved": sum(1 for u in unresolved if u["service"] == s),
            "database": summarize_database(databases.get(s, []), (drivers or {}).get(s)),
        }
        if serializers and serializers.get(s):
            svc_entry["serializers"] = sorted(set(serializers[s]))
        service_rows.append(svc_entry)

    edge_rows = []
    for (s, t, k), sites in sorted(edges.items()):
        if t not in topics:
            continue
        row: dict[str, Any] = {"service": s, "topic": t, "kind": k, "sites": sites}
        if k != "configures":
            row["message_types"] = sorted(edge_types.get((s, t, k), set()))
        if k == "produces":
            p_flags = edge_has_pkey_flags.get((s, t), [])
            p_keys = sorted(edge_pkeys.get((s, t), set()))
            if p_keys:
                row["partition_keys"] = p_keys
            if p_flags:
                row["has_partition_key"] = any(p_flags)
        if k == "consumes":
            # Vide : le groupe n'a pas été lu, ce qui ne veut pas dire que la lecture n'en a pas.
            row["groups"] = sorted(edge_groups.get((s, t), set()))
            if all((s, t, site) in replay_sites for site in sites):
                row["replay"] = True
        edge_rows.append(row)

    # Liens précis au niveau méthode (élimine le faux produit cartésien sur un service multi-topics)
    method_links: list[dict[str, Any]] = []
    seen_mlinks: set[tuple[str, str, str, str]] = set()
    for (svc, fpath, mname), src_items in sorted(method_consumes.items()):
        dst_items = method_produces.get((svc, fpath, mname), [])
        for src_t, _ in src_items:
            for dst_t, dst_site in dst_items:
                if src_t in topics and dst_t in topics:
                    k_ml = (svc, src_t, dst_t, mname)
                    if k_ml not in seen_mlinks:
                        seen_mlinks.add(k_ml)
                        method_links.append(
                            {
                                "service": svc,
                                "from_topic": src_t,
                                "to_topic": dst_t,
                                "method": mname,
                                "site": dst_site,
                                "qualification": "OBSERVED",
                            }
                        )
    reasons = []
    unnamed_topics = sum(1 for u in unresolved if u["role"] != "groupe")
    unnamed_groups = len(unresolved) - unnamed_topics
    if unnamed_topics:
        reasons.append(f"{unnamed_topics} appel(s) Kafka sans nom de topic lisible")
    if unnamed_groups:
        reasons.append(f"{unnamed_groups} groupe(s) de consommateurs sans identifiant lisible")
    if len(topics_all) > MAX_TOPICS:
        reasons.append(f"{len(topics_all) - MAX_TOPICS} topic(s) au-delà du plafond de {MAX_TOPICS}")
    for row in topic_rows:
        row["message_types"] = sorted(
            {m for (s, t, k), ms in edge_types.items() if t == row["name"] and k != "configures" for m in ms}
        )
    events: dict[str, dict[str, Any]] = {}
    for (s, t, k), types in sorted(edge_types.items()):
        if t not in topics:
            continue
        for m in types:
            ev = events.setdefault(m, {"type": m, "topics": set(), "producers": set(), "consumers": set()})
            ev["topics"].add(t)
            ev["producers" if k == "produces" else "consumers"].add(s)
    event_rows = []
    for m, ev in sorted(events.items()):
        row = {"type": m, **{key: sorted(ev[key]) for key in ("topics", "producers", "consumers")}}
        if schemas and m in schemas:
            row["schema"] = schemas[m]
        event_rows.append(row)
    result = {
        "services": service_rows,
        "topics": topic_rows,
        # Catalogue des événements : un type sans topic lisible n'y entre pas, il resterait sans adresse.
        "events": event_rows,
        "consumer_groups": [
            {
                "group": g,
                "services": sorted(s["name"] for s in service_rows if any(x["group"] == g for x in s["consumer_groups"])),
                "topics": sorted({t for s in service_rows for x in s["consumer_groups"] if x["group"] == g for t in x["topics"]}),
            }
            for g in sorted({x["group"] for s in service_rows for x in s["consumer_groups"]})
        ],
        "edges": edge_rows,
        "method_links": method_links,
        "unresolved": unresolved,
        "coverage": {
            "complete": not reasons,
            "reasons": reasons,
            "note": (
                "Un graphe statique partiel ne prouve ni l'absence d'un flux ni celle d'une base ; "
                "un groupe non lu n'est pas une lecture sans groupe."
            ),
        },
    }
    result["topology_graph"] = build_topology_graph(result)
    result["mermaid"] = render_mermaid(result)
    return result


def avro_record_names(path: Path) -> list[str]:
    """Les enregistrements nommés d'un schéma Avro (``.avsc``), types imbriqués compris."""
    import json

    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    names: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "record" and isinstance(node.get("name"), str):
                names.append(node["name"].rsplit(".", 1)[-1])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    return names


def proto_message_names(path: Path) -> list[str]:
    """Les messages nommés d'un schéma Protobuf (``.proto``)."""
    try:
        text = path.read_text(encoding="utf-8-sig", errors="ignore")
    except OSError:
        return []
    return list(dict.fromkeys(_PROTO_MSG_RE.findall(text)))


def asyncapi_message_names(path: Path) -> list[str]:
    """Les messages et schémas nommés d'une spécification AsyncAPI (``.yml`` / ``.yaml`` / ``.json``)."""
    import json
    import yaml

    try:
        raw = path.read_text(encoding="utf-8-sig", errors="ignore")
        data = json.loads(raw) if path.suffix.lower() == ".json" else yaml.safe_load(raw)
    except Exception:
        return []
    if not isinstance(data, dict) or "asyncapi" not in data:
        return []
    names: list[str] = []
    comps = data.get("components")
    if isinstance(comps, dict):
        for bucket in ("messages", "schemas"):
            sec = comps.get(bucket)
            if isinstance(sec, dict):
                for k, v in sec.items():
                    if isinstance(v, dict) and isinstance(v.get("name"), str) and v["name"].strip():
                        names.append(v["name"].strip())
                    elif isinstance(k, str) and k.strip():
                        names.append(k.strip())
    return list(dict.fromkeys(names))


def trace_topic(
    graph: dict[str, Any],
    topic_name: str,
    max_depth: int = 12,
    max_paths: int = 100,
) -> dict[str, Any]:
    """Trace tous les chemins multi-sauts aval depuis un topic (Topic → Service → Topic → …) avec détection de cycle."""
    topic_map = {t["name"]: t for t in graph.get("topics", [])}
    if topic_name not in topic_map:
        return {
            "start_topic": topic_name,
            "found": False,
            "paths_count": 0,
            "paths": [],
            "final_destinations": [],
            "impacted_services": [],
            "impacted_topics": [],
            "has_cycles": False,
        }

    consumes_by_topic: dict[str, list[dict[str, Any]]] = {}
    produces_by_service: dict[str, list[dict[str, Any]]] = {}
    for e in graph.get("edges", []):
        if e.get("kind") == "consumes":
            consumes_by_topic.setdefault(e["topic"], []).append(e)
        elif e.get("kind") == "produces":
            produces_by_service.setdefault(e["service"], []).append(e)

    method_links_map: dict[tuple[str, str], set[str]] = {}
    for ml in graph.get("method_links", []):
        method_links_map.setdefault((ml["service"], ml["from_topic"]), set()).add(ml["to_topic"])

    paths: list[dict[str, Any]] = []
    impacted_services: set[str] = set()
    impacted_topics: set[str] = {topic_name}

    def _dfs(
        kind: str,
        name: str,
        hops: list[dict[str, Any]],
        visited: set[tuple[str, str]],
        depth: int,
        incoming_topic: str | None = None,
    ) -> None:
        if len(paths) >= max_paths:
            return
        if kind == "topic":
            next_edges = sorted(consumes_by_topic.get(name, []), key=lambda x: x["service"])
            if not next_edges or depth >= max_depth:
                paths.append({"hops": list(hops), "destination": name, "length": len(hops), "cycle_detected": False})
                return
            progressed = False
            saw_cycle = False
            for edge in next_edges:
                svc = edge["service"]
                key = ("service", svc)
                if key in visited:
                    saw_cycle = True
                    continue
                progressed = True
                impacted_services.add(svc)
                hop = {
                    "kind": "service",
                    "name": svc,
                    "groups": list(edge.get("groups", [])),
                    "message_types": list(edge.get("message_types", [])),
                }
                visited.add(key)
                hops.append(hop)
                _dfs("service", svc, hops, visited, depth + 1, incoming_topic=name)
                hops.pop()
                visited.remove(key)
            if not progressed:
                paths.append({"hops": list(hops), "destination": name, "length": len(hops), "cycle_detected": saw_cycle})
        else:
            all_prod = sorted(produces_by_service.get(name, []), key=lambda x: x["topic"])
            observed_targets = method_links_map.get((name, incoming_topic or ""), set())
            if observed_targets:
                next_edges = [e for e in all_prod if e["topic"] in observed_targets]
                link_qual = "OBSERVED"
            else:
                next_edges = all_prod
                link_qual = "INFERRED"
            if not next_edges or depth >= max_depth:
                paths.append({"hops": list(hops), "destination": name, "length": len(hops), "cycle_detected": False})
                return
            progressed = False
            saw_cycle = False
            for edge in next_edges:
                nxt = edge["topic"]
                key = ("topic", nxt)
                if key in visited:
                    saw_cycle = True
                    continue
                progressed = True
                impacted_topics.add(nxt)
                hop = {
                    "kind": "topic",
                    "name": nxt,
                    "role": classify_topic_role(nxt),
                    "message_types": list(edge.get("message_types", [])),
                    "link_qualification": link_qual,
                }
                visited.add(key)
                hops.append(hop)
                _dfs("topic", nxt, hops, visited, depth + 1, incoming_topic=nxt)
                hops.pop()
                visited.remove(key)
            if not progressed:
                paths.append({"hops": list(hops), "destination": name, "length": len(hops), "cycle_detected": saw_cycle})

    start_hop = {
        "kind": "topic",
        "name": topic_name,
        "role": topic_map[topic_name].get("role", classify_topic_role(topic_name)),
        "message_types": list(topic_map[topic_name].get("message_types", [])),
    }
    _dfs("topic", topic_name, [start_hop], {("topic", topic_name)}, 0, incoming_topic=topic_name)

    final_destinations = list(dict.fromkeys(p["destination"] for p in paths))
    return {
        "start_topic": topic_name,
        "found": True,
        "paths_count": len(paths),
        "paths": paths,
        "final_destinations": final_destinations,
        "impacted_services": sorted(impacted_services),
        "impacted_topics": sorted(impacted_topics),
        "has_cycles": any(p["cycle_detected"] for p in paths),
    }


def build_topology_graph(graph: dict[str, Any]) -> dict[str, Any]:
    """Modèle canonique de topologie avec nœuds ``CONSUMER_GROUP`` de 1er ordre (``DEPLOYS`` / ``CONSUMES`` / ``PRODUCES``)."""
    nodes: dict[str, dict[str, Any]] = {}
    edges_out: list[dict[str, Any]] = []
    seen_edges: set[tuple[str, str, str]] = set()

    def _add_node(nid: str, ntype: str, name: str, **meta: Any) -> None:
        if nid not in nodes:
            nodes[nid] = {"id": nid, "type": ntype, "name": name, **{k: v for k, v in meta.items() if v is not None}}

    def _add_edge(src: str, dst: str, etype: str, qualification: str = "INFERRED", **meta: Any) -> None:
        key = (src, dst, etype)
        if key not in seen_edges:
            seen_edges.add(key)
            edges_out.append({"source": src, "target": dst, "type": etype, "qualification": qualification, **meta})

    for s in graph.get("services", []):
        stype = "STREAMS_APP" if s.get("node_type") == "streams_app" else "APPLICATION"
        app_id = f"app:{s['name']}"
        _add_node(app_id, stype, s["name"], serializers=s.get("serializers") or [])
        for g in s.get("consumer_groups", []):
            gid = f"group:{g['group']}"
            gtype = "STREAMS_APP" if stype == "STREAMS_APP" else "CONSUMER_GROUP"
            _add_node(gid, gtype, g["group"])
            _add_edge(app_id, gid, "DEPLOYS", qualification="INFERRED")

    for t in graph.get("topics", []):
        tid = f"topic:{t['name']}"
        _add_node(
            tid,
            "TOPIC",
            t["name"],
            role=t.get("role", classify_topic_role(t["name"])),
            is_internal=bool(t.get("is_internal")),
            message_types=t.get("message_types") or [],
        )

    for e in graph.get("edges", []):
        app_id = f"app:{e['service']}"
        tid = f"topic:{e['topic']}"
        if e["kind"] == "produces":
            _add_edge(
                app_id,
                tid,
                "PRODUCES",
                qualification="INFERRED",
                message_types=e.get("message_types") or [],
                **({"partition_keys": e["partition_keys"]} if e.get("partition_keys") else {}),
            )
        elif e["kind"] == "consumes":
            grps = e.get("groups") or []
            if grps:
                for g in grps:
                    gid = f"group:{g}"
                    _add_node(gid, "CONSUMER_GROUP", g)
                    _add_edge(app_id, gid, "DEPLOYS", qualification="INFERRED")
                    _add_edge(tid, gid, "CONSUMES", qualification="INFERRED", message_types=e.get("message_types") or [])
            else:
                _add_edge(tid, app_id, "CONSUMES", qualification="INFERRED", message_types=e.get("message_types") or [])

    return {"nodes": list(nodes.values()), "edges": edges_out}


def render_mermaid_groups(graph: dict[str, Any], hide_internal: bool = False) -> str:
    """Mermaid ``flowchart LR`` avec nœuds ``CONSUMER_GROUP`` explicites (``DEPLOYS`` / ``CONSUMES`` / ``PRODUCES``)."""
    tg = graph.get("topology_graph") or build_topology_graph(graph)
    hidden_tids = {
        n["id"]
        for n in tg["nodes"]
        if hide_internal and n["type"] == "TOPIC" and n.get("is_internal")
    }
    lines = [
        "flowchart LR",
        _class_def("app", "app"),
        _class_def("group", "component"),
        _class_def("topic", "topic"),
    ]
    for n in tg["nodes"]:
        if n["id"] in hidden_tids:
            continue
        mid = _id("n_", n["id"])
        lbl = _label(n["name"])
        if n["type"] == "TOPIC":
            lines.append(f'    {mid}{{{{"{lbl}"}}}}:::topic')
        elif n["type"] == "CONSUMER_GROUP":
            lines.append(f'    {mid}(["{lbl} [CG]"]):::group')
        elif n["type"] == "STREAMS_APP":
            lines.append(f'    {mid}{{"{lbl} [Streams]"}}:::group')
        else:
            lines.append(f'    {mid}["{lbl}"]:::app')
    for e in tg["edges"]:
        if e["source"] in hidden_tids or e["target"] in hidden_tids:
            continue
        s_mid, t_mid = _id("n_", e["source"]), _id("n_", e["target"])
        if e["type"] == "DEPLOYS":
            lines.append(f"    {s_mid} -.->|DEPLOYS| {t_mid}")
        else:
            lines.append(f"    {s_mid} -->|{e['type']}| {t_mid}")
    return "\n".join(lines) + "\n"


def render_dot(graph: dict[str, Any], hide_internal: bool = False) -> str:
    """Export Graphviz DOT (``digraph kafka_topology``) avec formes distinctes par type de nœud."""
    topics = [
        t for t in graph.get("topics", [])
        if not (hide_internal and t.get("is_internal", classify_topic_role(t["name"]) != "business"))
    ]
    topic_names = {t["name"] for t in topics}
    edges = [e for e in graph.get("edges", []) if e["topic"] in topic_names]
    shown_services = {e["service"] for e in edges}

    lines = [
        "digraph kafka_topology {",
        '    rankdir=LR;',
        '    node [fontname="Helvetica", fontsize=10];',
        '    edge [fontname="Helvetica", fontsize=9];',
    ]
    for s in graph.get("services", []):
        if s["name"] not in shown_services:
            continue
        sid = _id("svc_", s["name"])
        is_streams = s.get("node_type") == "streams_app"
        shape = "diamond" if is_streams else "box"
        lines.append(f'    {sid} [label="{_label(s["name"])}", shape={shape}, style="filled,rounded", {dot_colors("app")}];')
    for t in topics:
        tid = _id("topic_", t["name"])
        role = t.get("role", classify_topic_role(t["name"]))
        note = topic_role_label({**t, "role": role})
        lbl = f"{t['name']}\\n({note})" if note else t["name"]
        lines.append(f'    {tid} [label="{_label(lbl)}", shape=hexagon, style=filled, {dot_colors("topic")}];')
    for e in edges:
        sid, tid = _id("svc_", e["service"]), _id("topic_", e["topic"])
        if e["kind"] == "produces":
            lines.append(f'    {sid} -> {tid} [label="produit"];')
        elif e["kind"] == "consumes":
            grp = f" · {', '.join(e['groups'][:2])}" if e.get("groups") else ""
            lines.append(f'    {tid} -> {sid} [label="{_label("consomme" + grp)}"];')
        else:
            lines.append(f'    {sid} -> {tid} [label="configure", style=dashed];')
    lines.append("}")
    return "\n".join(lines) + "\n"


def _id(prefix: str, value: str) -> str:
    return prefix + re.sub(r"[^A-Za-z0-9_]", "_", value)


def _label(value: str) -> str:
    return value.replace('"', "'")


def database_label(database: dict[str, Any]) -> str:
    """« PostgreSQL / JPA », ou « JDBC (pilote PostgreSQL) » quand seul le manifeste nomme le moteur."""
    label = " / ".join(database.get("technologies", [])[:3])
    extra = [d for d in database.get("declared_drivers", []) if d not in database.get("technologies", [])]
    return f"{label} (pilote {', '.join(extra[:2])})" if extra else label


GROUP_THRESHOLD = 15

_NUMERIC_SUFFIX_TOPIC_RE = re.compile(r"^\d+([A-Za-z][A-Za-z0-9]+)$")


def topic_family(name: str) -> str:
    """``orders.created`` → ``orders`` : premier segment séparé par ``.``, ``-`` ou ``_``,
    ou suffixe commun pour les topics préfixés numériquement (ex. ``25005050TopicIn`` → ``num-TopicIn``)."""
    parts = [p for p in re.split(r"[._-]", name) if p]
    if len(parts) > 1:
        return parts[0]
    m_num = _NUMERIC_SUFFIX_TOPIC_RE.match(name)
    if m_num:
        return f"num-{m_num.group(1)}"
    return name


def render_mermaid(graph: dict[str, Any], group: str = "auto", hide_internal: bool = False) -> str:
    """``flowchart LR`` : services en rectangles, topics en hexagones, bases en cylindres.

    ``group`` : ``none`` (un nœud par topic), ``prefix`` (un nœud par famille de topics), ``auto`` (familles
    au-delà de ``GROUP_THRESHOLD`` topics, où un nœud par topic devient illisible).
    """
    if hide_internal:
        vis_topics = [
            t for t in graph["topics"]
            if not t.get("is_internal", classify_topic_role(t["name"]) != "business")
        ]
        vis_names = {t["name"] for t in vis_topics}
        graph = {
            **graph,
            "topics": vis_topics,
            "edges": [e for e in graph["edges"] if e["topic"] in vis_names],
        }
    if group == "groups":
        return render_mermaid_groups(graph, hide_internal=hide_internal)
    if group == "prefix" or (group == "auto" and len(graph["topics"]) > GROUP_THRESHOLD):
        return _render_grouped(graph)
    lines = [
        "flowchart LR",
        _class_def("service", "app"),
        _class_def("topic", "topic"),
        _class_def("db", "database"),
    ]
    shown_services = {e["service"] for e in graph["edges"]} | {
        s["name"] for s in graph["services"] if s["database"]["detected"]
    }
    for s in graph["services"]:
        if s["name"] not in shown_services:
            continue
        sid = _id("svc_", s["name"])
        suffix = "" if s["database"]["detected"] else "<br/><i>aucun accès BDD lu</i>"
        lines.append(f'    {sid}["{_label(s["name"])}{suffix}"]:::service')
        if s["database"]["detected"]:
            did = _id("db_", s["name"])
            lines.append(f'    {did}[("{_label(database_label(s["database"]))}")]:::db')
            lines.append(f"    {sid} -.-|BDD| {did}")
    for t in graph["topics"]:
        types = t.get("message_types") or []
        suffix = f"<br/><small>{_label(', '.join(types[:2]))}</small>" if types else ""
        lines.append(f'    {_id("topic_", t["name"])}{{{{"{_label(t["name"])}{suffix}"}}}}:::topic')
    for e in graph["edges"]:
        sid, tid = _id("svc_", e["service"]), _id("topic_", e["topic"])
        if e["kind"] == "produces":
            lines.append(f"    {sid} -->|produit| {tid}")
        elif e["kind"] == "consumes":
            if e.get("groups"):
                lines.append(f'    {tid} -->|"consomme · {_label(", ".join(e["groups"][:2]))}"| {sid}')
            else:
                lines.append(f"    {tid} -->|consomme| {sid}")
        else:
            lines.append(f"    {sid} -.-|configure| {tid}")
    return "\n".join(lines) + "\n"


def _render_grouped(graph: dict[str, Any]) -> str:
    """Un nœud par famille de topics ; une arête par service, famille et sens, avec le nombre de topics."""
    families: dict[str, list[str]] = {}
    for t in graph["topics"]:
        families.setdefault(topic_family(t["name"]), []).append(t["name"])
    family_of = {t: f for f, ts in families.items() for t in ts}
    lines = [
        "flowchart LR",
        f"    %% Vue regroupée : {len(graph['topics'])} topics en {len(families)} familles (premier segment du nom).",
        _class_def("service", "app"),
        _class_def("topic", "topic"),
    ]
    for s in graph["services"]:
        if any(e["service"] == s["name"] for e in graph["edges"]):
            lines.append(f'    {_id("svc_", s["name"])}["{_label(s["name"])}"]:::service')
    for fam, names in sorted(families.items()):
        if len(names) == 1:
            label = names[0]
        elif fam.startswith("num-"):
            label = f"<num>{fam[4:]} · {len(names)} topics"
        else:
            label = f"{fam}.* · {len(names)} topics"
        lines.append(f'    {_id("fam_", fam)}{{{{"{_label(label)}"}}}}:::topic')
    agg: dict[tuple[str, str, str], set[str]] = {}
    for e in graph["edges"]:
        agg.setdefault((e["service"], family_of.get(e["topic"], e["topic"]), e["kind"]), set()).add(e["topic"])
    verbs = {"produces": "produit", "consumes": "consomme", "configures": "configure"}
    for (svc, fam, kind), topics in sorted(agg.items()):
        sid, fid = _id("svc_", svc), _id("fam_", fam)
        verb = verbs[kind] + (f" ×{len(topics)}" if len(topics) > 1 else "")
        if kind == "produces":
            lines.append(f'    {sid} -->|"{verb}"| {fid}')
        elif kind == "consumes":
            lines.append(f'    {fid} -->|"{verb}"| {sid}')
        else:
            lines.append(f'    {sid} -.-|"{verb}"| {fid}')
    return "\n".join(lines) + "\n"


def _settings_view(data: dict[str, Any], kept: set[str]) -> dict[str, Any]:
    return build_client_settings([c for c in data["clients"] if c["service"] in kept])


def filter_kafka_flow(
    graph: dict[str, Any],
    services: Sequence[str] = (),
    topic_prefix: str | None = None,
    group: str = "auto",
    hide_internal: bool = False,
) -> dict[str, Any]:
    """Une vue du graphe : les topics d'un ou plusieurs services (et qui d'autre les touche), ou d'un préfixe.

    Le graphe complet n'est pas modifié. La vue dit ce qu'elle a retenu (``view``) : un service absent de
    la vue n'est pas un service sans flux.
    """
    focus = set(services)
    topics = {
        t["name"]
        for t in graph["topics"]
        if not (hide_internal and t.get("is_internal", classify_topic_role(t["name"]) != "business"))
    }
    if focus:
        topics &= {e["topic"] for e in graph["edges"] if e["service"] in focus}
    if topic_prefix:
        topics = {t for t in topics if t.startswith(topic_prefix)}
    edges = [e for e in graph["edges"] if e["topic"] in topics]
    kept = {e["service"] for e in edges} | (focus & {s["name"] for s in graph["services"]})
    view = {
        **graph,
        "services": [s for s in graph["services"] if s["name"] in kept],
        "topics": [t for t in graph["topics"] if t["name"] in topics],
        "edges": edges,
        "events": [
            {**ev, "topics": [t for t in ev["topics"] if t in topics]}
            for ev in graph.get("events", []) if any(t in topics for t in ev["topics"])
        ],
        "unresolved": [u for u in graph["unresolved"] if not focus or u["service"] in focus],
        **({"client_settings": _settings_view(graph["client_settings"], kept | focus)} if graph.get("client_settings") else {}),
        "view": {
            "services": sorted(focus),
            "topic_prefix": topic_prefix,
            "hide_internal": hide_internal,
            "topics": len(topics),
            "of_topics": len(graph["topics"]),
            "note": "Vue filtrée du graphe : ce qu'elle ne montre pas n'est pas absent du code.",
        },
    }
    view["mermaid"] = render_mermaid(view, group, hide_internal=hide_internal)
    return view


def _client_usage(graph: dict[str, Any]) -> dict[str, set[str]]:
    """Rôles de client vus dans le code de chaque service : un appel au topic illisible compte aussi."""
    usage: dict[str, set[str]] = {}
    for s in graph["services"]:
        roles = {PRODUCER} if s["produces"] else set()
        if s["consumes"]:
            roles.add(CONSUMER)
        usage[s["name"]] = roles
    for u in graph["unresolved"]:
        if u["role"] in ("produces", "consumes"):
            usage.setdefault(u["service"], set()).add(PRODUCER if u["role"] == "produces" else CONSUMER)
    for s in graph["services"]:
        if s["node_type"] == "streams_app" and usage[s["name"]]:
            usage[s["name"]] = {STREAMS}
    return {name: roles for name, roles in usage.items() if roles}


def extract_kafka_flow(
    source_path: str | Path,
    ref: str | None = None,
    extra_excludes: Sequence[str] = (),
    output_dir: str | Path | None = None,
    render_png: bool = False,
    write_if_empty: bool = True,
    focus_services: Sequence[str] = (),
    topic_prefix: str | None = None,
    group: str = "auto",
    trace: str | None = None,
    hide_internal: bool = False,
    render_dot_file: bool = False,
) -> dict[str, Any]:
    """Lit le dépôt et rend le graphe des flux Kafka, avec les accès base de données par service.

    ``write_if_empty=False`` n'écrit aucun fichier quand le code ne contient aucun échange Kafka :
    c'est ce que veut un rapport, où un graphe vide serait une section sans objet.

    ``focus_services`` / ``topic_prefix`` rendent une vue filtrée (``filter_kafka_flow``) ; ``group`` règle le
    regroupement des topics en familles dans le Mermaid. Le JSON écrit reste le graphe complet.
    """
    buckets = new_buckets()
    databases: dict[str, list[dict[str, Any]]] = {}
    drivers: dict[str, list[str]] = {}
    schemas: dict[str, str] = {}
    serializers: dict[str, list[str]] = {}
    files_scanned = 0
    constants = SharedConstants()
    client_settings = ClientSettingsCollector()

    # Service → identités distinctes de ses fichiers (une par catalog-info.yaml rencontré).
    file_identities: dict[str, dict[str, dict[str, Any]]] = {}

    def on_file(path: Path, rel: str, rel_prefixed: str, service: str) -> None:
        constants.read(path, rel_prefixed)
        client_settings.read(path, rel_prefixed, service)
        suf = path.suffix.lower()
        low_name = path.name.lower()
        if suf == ".avsc":
            schemas.update({name: rel_prefixed for name in avro_record_names(path)})
        elif suf == ".proto":
            schemas.update({name: rel_prefixed for name in proto_message_names(path)})
        elif "asyncapi" in low_name and suf in (".yml", ".yaml", ".json"):
            schemas.update({name: rel_prefixed for name in asyncapi_message_names(path)})
        if suf in (".java", ".kt", ".cs", ".yml", ".yaml", ".properties", ".json"):
            try:
                ser_found = extract_kafka_serialization(path.read_text(encoding="utf-8", errors="ignore")[:80_000])
                if ser_found:
                    serializers.setdefault(service, []).extend(ser_found)
            except OSError:
                pass
        signals = scan_file_for_database(path, rel_prefixed)
        if signals:
            databases.setdefault(service, []).extend(signals)
        found = declared_drivers(path)
        if found:
            drivers.setdefault(service, []).extend(found)

    with scan_roots(source_path, ref=ref, extra_excludes=extra_excludes) as (topology, roots):
        for root, prefix, label in roots:
            resolver = IdentityResolver(root)

            def on_root_file(path: Path, rel: str, rel_prefixed: str, service: str,
                             resolver: IdentityResolver = resolver) -> None:
                identity = resolver.identity_of(path.parent)
                key = repr(sorted((k, repr(v)) for k, v in identity.items()))
                file_identities.setdefault(service, {})[key] = identity
                on_file(path, rel, rel_prefixed, service)

            files_scanned += _scan_root(root, prefix, extra_excludes, buckets, label=label, on_file=on_root_file)
    # Une constante d'un module partagé nomme le topic avant toute configuration : c'est une valeur écrite.
    resolve_shared_constants(buckets["messaging_and_events"], constants)
    resolve_messaging(buckets, constants)

    # Les bases d'un service sans aucun échange Kafka restent hors du graphe : il n'en parle pas.
    kafka_services = {e.get("service", "") for e in buckets["messaging_and_events"] if str(e.get("kind", "")).startswith("kafka")}
    graph = build_kafka_flow(
        buckets["messaging_and_events"],
        {s: sig for s, sig in databases.items() if s in kafka_services},
        drivers,
        schemas,
        constants,
        serializers,
    )
    # Le nom du service reste celui du répertoire (les croisements existants s'y rattachent) ;
    # l'identité déclarée l'accompagne, ou dit qu'elle manque.
    for row in graph["services"]:
        row["identity"] = merge_identities(file_identities.get(row["name"], {}).values())
    graph["client_settings"] = build_client_settings(client_settings.build(_client_usage(graph)))
    graph = {
        "topology": topology["topology"],
        "source": topology["source"],
        "files_scanned": files_scanned,
        **graph,
        "artifacts": {"mmd_files": [], "png_files": [], "json_files": [], "md_files": [], "html_files": []},
    }

    graph["has_kafka"] = bool(graph["edges"] or [u for u in graph["unresolved"] if u["role"] != "groupe"])
    full = graph
    if group != "auto" or hide_internal:
        full = {**graph, "mermaid": render_mermaid(graph, group, hide_internal=hide_internal)}
    if focus_services or topic_prefix or hide_internal:
        graph = filter_kafka_flow(full, focus_services, topic_prefix, group, hide_internal=hide_internal)
    else:
        graph = full
    if trace:
        graph["trace"] = trace_topic(full, trace)
    if output_dir is not None and (write_if_empty or graph["has_kafka"]):
        import json

        out = prepare_output_dir(Path(output_dir))
        diagrams = out / "evidence" / "diagrams"
        diagrams.mkdir(parents=True, exist_ok=True)
        mmd = diagrams / "kafka-flow.mmd"
        mmd.write_text(graph["mermaid"], encoding="utf-8")
        graph["artifacts"]["mmd_files"].append(str(mmd))
        if "%% Vue regroupée" in graph["mermaid"]:
            detail = diagrams / "kafka-flow-detail.mmd"
            detail.write_text(render_mermaid(graph, "none", hide_internal=hide_internal), encoding="utf-8")
            graph["artifacts"]["mmd_files"].append(str(detail))
        if render_dot_file:
            dot_p = diagrams / "kafka-flow.dot"
            dot_p.write_text(render_dot(graph, hide_internal=hide_internal), encoding="utf-8")
            graph["artifacts"].setdefault("dot_files", []).append(str(dot_p))
        data = out / "work" / "kafka-flow.json"
        # Le graphe complet, même quand la réponse est une vue : les rapports et le croisement le relisent.
        data.write_text(json.dumps({k: v for k, v in full.items() if k != "artifacts"}, indent=2, ensure_ascii=False), encoding="utf-8")
        graph["artifacts"]["json_files"].append(str(data))
        if render_png:
            from .diagram_renderer import render_kafka_flow_figure

            png = render_kafka_flow_figure(graph, diagrams / "kafka-flow.png")
            render_kafka_flow_figure(graph, diagrams / "kafka-flow.svg")
            if png is not None:
                graph["artifacts"]["png_files"].append(str(png))
        md_p = out / "kafka-flow.md"
        md_p.write_text(render_kafka_flow_markdown(graph), encoding="utf-8")
        graph["artifacts"]["md_files"].append(str(md_p))
        html_p = out / "kafka-flow.html"
        from myarchitec.report_mcp.portal_theme import render_portal_cross_nav

        cross_nav = render_portal_cross_nav("kafka", html_p)
        html_p.write_text(
            render_kafka_flow_html(
                graph,
                cross_nav_html=cross_nav,
            ),
            encoding="utf-8",
        )
        graph["artifacts"]["html_files"].append(str(html_p))
    return graph


KAFKA_FLOW_FILE = ("work", "kafka-flow.json")
KAFKA_FLOW_TITLE = "Flux Kafka — producteurs, topics, consommateurs et bases de données"


def load_kafka_flow(output_dir: str | Path) -> dict[str, Any] | None:
    """Le graphe écrit par ``architecture_map`` / ``kafka_flow_graph`` dans ce dossier d'audit, s'il existe."""
    import json

    path = Path(output_dir).joinpath(*KAFKA_FLOW_FILE)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("services"), list) else None


def kafka_flow_table(graph: dict[str, Any]) -> tuple[list[str], list[list[str]], str]:
    """En-têtes, lignes par service et phrase de couverture, partagés par les rapports Word, Markdown et HTML."""
    headers = ["Service", "Produit", "Consomme", "Groupes", "Base de données", "Appels sans nom"]
    rows: list[list[str]] = []
    for s in graph.get("services", []):
        db = s.get("database", {})
        rows.append(
            [
                s["name"],
                ", ".join(s.get("produces", [])) or "—",
                ", ".join(s.get("consumes", [])) or "—",
                ", ".join(g["group"] for g in s.get("consumer_groups", [])) or "—",
                database_label(db) if db.get("detected") else "aucun accès lu",
                str(s.get("unresolved", 0)),
            ]
        )
    cov = graph.get("coverage", {})
    topics = len(graph.get("topics", []))
    sentence = f"{len(rows)} service(s), {topics} topic(s) nommé(s)."
    if not cov.get("complete", True):
        sentence += " Relevé partiel : " + " ; ".join(cov.get("reasons", [])) + "."
    sentence += " " + cov.get("note", "Un graphe statique partiel ne prouve ni l'absence d'un flux ni celle d'une base.")
    return headers, rows, sentence


def kafka_events_table(graph: dict[str, Any]) -> tuple[list[str], list[list[str]]]:
    """Le catalogue des événements échangés : type, topics, producteurs, consommateurs, schéma Avro."""
    headers = ["Type de message", "Topics", "Producteurs", "Consommateurs", "Schéma"]
    rows = [
        [
            ev["type"],
            ", ".join(ev.get("topics", [])) or "—",
            ", ".join(ev.get("producers", [])) or "—",
            ", ".join(ev.get("consumers", [])) or "—",
            ev.get("schema") or "aucun .avsc lu",
        ]
        for ev in graph.get("events", [])
    ]
    return headers, rows


def kafka_client_tables(graph: dict[str, Any], sep: str = " ; ") -> list[tuple[str, str, list[str], list[list[str]]]]:
    """``(titre, phrase, en-têtes, lignes)`` du paramétrage des clients puis de son analyse ; vide sans client Kafka."""
    data = graph.get("client_settings") or {}
    if not data.get("clients"):
        return []
    tables = [(SETTINGS_TITLE, settings_sentence(data), SETTINGS_HEADERS, settings_rows(data["clients"], sep))]
    if data["findings"]:
        tables.append((REVIEW_TITLE, "", REVIEW_HEADERS, review_rows(data["findings"])))
    return tables


def _kf_md_cell(val: Any) -> str:
    return str(val if val is not None else "—").replace("|", "\\|").replace("\n", " ")


def render_kafka_flow_markdown(graph: dict[str, Any]) -> str:
    """Synthèse Markdown autonome des flux Kafka d'un dépôt (`kafka-flow.md`)."""
    svc_headers, svc_rows, sentence = kafka_flow_table(graph)
    topics = graph.get("topics") or []
    groups = graph.get("consumer_groups") or []
    unresolved = graph.get("unresolved") or []
    producers_n = sum(len(s.get("produces") or []) for s in graph.get("services") or [])
    consumers_n = sum(len(s.get("consumes") or []) for s in graph.get("services") or [])
    serializers = sorted({ser for s in graph.get("services") or [] for ser in (s.get("serializers") or [])})

    lines = [
        f"# {KAFKA_FLOW_TITLE}",
        "",
        f"> {sentence}",
        "",
        "## Synthèse",
        "",
        "| Indicateur | Valeur |",
        "|---|---|",
        f"| Services analysés | {len(graph.get('services') or [])} |",
        f"| Topics nommés | {len(topics)} |",
        f"| Liaisons producteurs / consommateurs | {producers_n} / {consumers_n} |",
        f"| Groupes de consommateurs | {len(groups)} |",
        f"| Appels non résolus | {len(unresolved)} |",
        f"| Sérialisation détectée | {', '.join(serializers) if serializers else '—'} |",
        "",
        "## Services & accès BDD",
        "",
    ]
    if svc_rows:
        lines.append("| " + " | ".join(svc_headers) + " |")
        lines.append("|" + "---|" * len(svc_headers))
        lines.extend("| " + " | ".join(_kf_md_cell(c) for c in r) + " |" for r in svc_rows)
    else:
        lines.append("Aucun service Kafka détecté.")
    lines.append("")

    lines.extend(["## Topics nommés", ""])
    if topics:
        t_headers = ["Topic", "Rôle", "Producteurs", "Consommateurs", "Configuré par", "Types de message"]
        lines.append("| " + " | ".join(t_headers) + " |")
        lines.append("|" + "---|" * len(t_headers))
        for t in topics:
            role = t.get("role") or classify_topic_role(t["name"])
            lines.append(
                "| "
                + " | ".join(
                    _kf_md_cell(c)
                    for c in (
                        t["name"],
                        role,
                        ", ".join(t.get("producers") or []) or "—",
                        ", ".join(t.get("consumers") or []) or "—",
                        ", ".join(t.get("configured_by") or []) or "—",
                        ", ".join(t.get("message_types") or []) or "—",
                    )
                )
                + " |"
            )
    else:
        lines.append("Aucun topic nommé détecté.")
    lines.append("")

    ev_headers, ev_rows = kafka_events_table(graph)
    if ev_rows:
        lines.extend(["## Catalogue des événements", ""])
        lines.append("| " + " | ".join(ev_headers) + " |")
        lines.append("|" + "---|" * len(ev_headers))
        lines.extend("| " + " | ".join(_kf_md_cell(c) for c in r) + " |" for r in ev_rows)
        lines.append("")

    for title, text, headers, rows in kafka_client_tables(graph):
        lines.extend([f"## {title}", ""] + ([text, ""] if text else []))
        lines.append("| " + " | ".join(headers) + " |")
        lines.append("|" + "---|" * len(headers))
        lines.extend("| " + " | ".join(_kf_md_cell(c) for c in r) + " |" for r in rows)
        lines.append("")

    trace = graph.get("trace")
    if isinstance(trace, dict) and trace.get("start_topic"):
        lines.extend([f"## Traçage aval — `{trace['start_topic']}`", ""])
        if trace.get("paths"):
            for idx, p in enumerate(trace["paths"], 1):
                chain = " → ".join(h.get("name", "?") for h in p.get("hops", []))
                lines.append(f"{idx}. {chain}")
        else:
            lines.append("Aucun chemin aval résolu depuis ce topic.")
        lines.append("")

    lines.extend(["## Diagramme des flux (Mermaid)", "", "```mermaid", (graph.get("mermaid") or "flowchart LR").rstrip(), "```", ""])

    if unresolved:
        lines.extend(["## Appels non résolus", "", "| Service | Rôle | Site | Appel | Raison |", "|---|---|---|---|---|"])
        for u in unresolved[:100]:
            lines.append(
                "| "
                + " | ".join(
                    _kf_md_cell(c)
                    for c in (u.get("service"), u.get("role"), f"{u.get('path')}:{u.get('line')}", u.get("call"), u.get("reason"))
                )
                + " |"
            )
        lines.append("")

    return "\n".join(lines)


def flow_svg(graph: dict[str, Any]) -> str:
    from myarchitec.common.visual_theme import page_svg

    from .diagram_renderer import render_kafka_flow_figure

    with tempfile.TemporaryDirectory() as tmp:
        path = render_kafka_flow_figure(graph, Path(tmp) / "kafka-flow.svg")
        return page_svg(path.read_text(encoding="utf-8"), "Flux Kafka : services, topics et bases de données") if path else ""


def render_kafka_flow_html(
    graph: dict[str, Any],
    *,
    cross_nav_html: str = "",
) -> str:
    """Page HTML autonome (100 % offline) de synthèse des flux Kafka d'un dépôt (`kafka-flow.html`)."""
    esc = _html_escape
    svc_headers, svc_rows, sentence = kafka_flow_table(graph)
    topics = graph.get("topics") or []
    groups = graph.get("consumer_groups") or []
    unresolved = graph.get("unresolved") or []
    ev_headers, ev_rows = kafka_events_table(graph)
    serializers = sorted({ser for s in graph.get("services") or [] for ser in (s.get("serializers") or [])})

    css = HTML_STYLE + (
        "body{margin:0;max-width:none;padding:0}"
        "header.kf-hdr{background:linear-gradient(135deg,#1B365D,#2B4C7E);padding:1.1rem 1.5rem}header.kf-hdr h1{font-size:1.35rem;color:#fff}"
        "header.kf-hdr #btnDark{background:rgba(255,255,255,.14);border-color:rgba(255,255,255,.35);color:#fff}"
        "main.kf-main{margin:0 auto 2rem;max-width:1280px;padding:0 1.25rem}td{white-space:pre-line;overflow-wrap:anywhere}td .badge{margin:0}"
        ".portal-cross-nav{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-top:8px}"
        ".portal-cross-link,.portal-cross-current{display:inline-block;padding:2px 9px;border-radius:999px;font-size:.74rem;font-weight:600;border:1px solid rgba(255,255,255,.28)}"
        ".portal-cross-link{color:#E2E8F0;background:rgba(255,255,255,.14);text-decoration:none}.portal-cross-link:hover{background:rgba(255,255,255,.26);color:#fff}"
        ".portal-cross-current{color:#1B365D;background:#fff}"
        "summary{cursor:pointer}pre{background:#0f172a;color:#e2e8f0;padding:1rem;border-radius:8px;overflow:auto;font-size:.83rem}"
        "@media print{.portal-cross-nav{display:none!important}}"
    )
    figure = flow_svg(graph)

    def _tbl(headers: list[str], rows: list[list[str]]) -> str:
        th = "".join(f"<th>{esc(h)}</th>" for h in headers)
        tb = "".join("<tr>" + "".join(f"<td>{esc(str(c))}</td>" for c in r) + "</tr>" for r in rows)
        return f"<table><thead><tr>{th}</tr></thead><tbody>{tb}</tbody></table>"

    parts = [
        "<!DOCTYPE html><html lang=\"fr\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">",
        f"<title>{esc(KAFKA_FLOW_TITLE)}</title>",
        f"<style>{css}</style></head><body>",
        f"<header class=\"kf-hdr\">{DARK_BUTTON}<h1>{esc(KAFKA_FLOW_TITLE)}</h1>{cross_nav_html}</header>",
        "<main class=\"kf-main\">",
        f"<div class=\"note\">{esc(sentence)}</div>",
        "<div class=\"kpis\">",
        f"<div class=\"kpi\"><b>{len(graph.get('services') or [])}</b>Services</div>",
        f"<div class=\"kpi\"><b>{len(topics)}</b>Topics nommés</div>",
        f"<div class=\"kpi\"><b>{len(groups)}</b>Groupes</div>",
        f"<div class=\"kpi\"><b>{len(unresolved)}</b>Appels non résolus</div>",
        f"<div class=\"kpi\"><b>{esc(', '.join(serializers) if serializers else '—')}</b>Sérialisation</div>",
        "</div>",
        *(["<h2>Schéma des flux</h2>", f"<div class=\"figure\">{figure}</div>"] if figure else []),
        "<h2>Services et accès aux bases</h2>",
        _tbl(svc_headers, svc_rows) if svc_rows else "<p>Aucun service Kafka détecté.</p>",
        "<h2>Topics nommés</h2>",
    ]
    if topics:
        t_rows = []
        for t in topics:
            role = t.get("role") or classify_topic_role(t["name"])
            t_rows.append(
                "<tr>"
                f"<td><code>{esc(t['name'])}</code></td>"
                f"<td><span class=\"badge badge-{esc(role)}\">{esc(_ROLE_LABELS.get(role, 'métier'))}</span></td>"
                f"<td>{esc(', '.join(t.get('producers') or []) or '—')}</td>"
                f"<td>{esc(', '.join(t.get('consumers') or []) or '—')}</td>"
                f"<td>{esc(', '.join(t.get('configured_by') or []) or '—')}</td>"
                f"<td>{esc(', '.join(t.get('message_types') or []) or '—')}</td>"
                "</tr>"
            )
        parts.append(
            "<table><thead><tr><th>Topic</th><th>Rôle</th><th>Producteurs</th><th>Consommateurs</th>"
            "<th>Configuré par</th><th>Types de message</th></tr></thead><tbody>"
            + "".join(t_rows)
            + "</tbody></table>"
        )
    else:
        parts.append("<p>Aucun topic nommé détecté.</p>")

    if ev_rows:
        parts.extend(["<h2>Catalogue des événements</h2>", _tbl(ev_headers, ev_rows)])

    for title, text, headers, rows in kafka_client_tables(graph, "\n"):
        parts.extend([f"<h2>{esc(title)}</h2>", f"<p>{esc(text)}</p>" if text else "", _tbl(headers, rows)])

    parts.append(f"<details><summary>Source Mermaid du schéma</summary><pre>{esc((graph.get('mermaid') or 'flowchart LR').rstrip())}</pre></details>")

    if unresolved:
        u_rows = [
            [str(u.get("service", "")), str(u.get("role", "")), f"{u.get('path')}:{u.get('line')}", str(u.get("call", "")), str(u.get("reason", ""))]
            for u in unresolved[:100]
        ]
        parts.extend(["<h2>Appels non résolus</h2>", _tbl(["Service", "Rôle", "Site", "Appel", "Raison"], u_rows)])

    parts.append(f"</main><script>{DARK_JS}</script></body></html>")
    return "\n".join(parts)
