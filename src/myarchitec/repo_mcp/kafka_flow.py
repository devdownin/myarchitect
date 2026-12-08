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
from pathlib import Path
import re
from typing import Any

from myarchitec.common.workspace import prepare_output_dir

from .db_access import declared_drivers, scan_file_for_database, summarize_database
from .kafka_topics import PLACEHOLDER_RE, TOPIC_NAME_RE, normalize_property
from .spec_surfaces import _scan_root, new_buckets, resolve_messaging, scan_roots

LISTENER_TOPICS_RE = re.compile(r"\btopics\s*=\s*(\{[^}]*\}?|\"[^\"]*\"|[^,)]+)")
QUOTED_RE = re.compile(r'"([^"]*)"')
MAX_TOPICS = 200


def _site(entry: dict[str, Any]) -> str:
    return f"{entry['path']}:{entry.get('start_line', 0)}"


def _listener_topics(
    entry: dict[str, Any], config: dict[tuple[str, str], set[str]]
) -> tuple[list[str], list[str]]:
    """Les topics d'un ``@KafkaListener`` : littéraux, ou ``${prop}`` résolu dans le même service."""
    annotation = entry.get("details", {}).get("annotation", "")
    m = LISTENER_TOPICS_RE.search(annotation)
    if not m:
        reason = "motif de topics (topicPattern)" if "topicPattern" in annotation else "écouteur sans topics lisibles"
        return [], [reason]
    topics: list[str] = []
    problems: list[str] = []
    quoted = QUOTED_RE.findall(m.group(1))
    if not quoted:
        return [], [f"topics donnés par une constante ({m.group(1).strip()})"]
    for raw in quoted:
        raw = raw.strip()
        m_ph = PLACEHOLDER_RE.match(raw)
        if m_ph:
            values = config.get((entry.get("service", ""), normalize_property(m_ph.group(1))), set())
            if len(values) == 1:
                topics.append(next(iter(values)))
            elif m_ph.group(2) and TOPIC_NAME_RE.match(m_ph.group(2)):
                topics.append(m_ph.group(2))
            else:
                problems.append(f"nom paramétré « {raw} », non résolu")
        elif TOPIC_NAME_RE.match(raw):
            topics.append(raw)
        else:
            problems.append(f"nom « {raw} » illisible")
    if len(annotation) >= 120:
        problems.append("annotation coupée à 120 caractères : la liste peut manquer")
    return topics, problems


def build_kafka_flow(
    events: list[dict[str, Any]],
    databases: dict[str, list[dict[str, Any]]],
    drivers: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Le graphe, sans lecture de fichiers : ce que les tests exercent."""
    config: dict[tuple[str, str], set[str]] = {}
    for e in events:
        d = e.get("details", {})
        if e.get("kind") == "kafka_topic_config" and d.get("topic"):
            config.setdefault((e.get("service", ""), normalize_property(d["property"])), set()).add(d["topic"])

    edges: dict[tuple[str, str, str], list[str]] = {}
    unresolved: list[dict[str, Any]] = []
    configured: list[tuple[str, str, str]] = []

    def edge(service: str, topic: str, kind: str, site: str) -> None:
        sites = edges.setdefault((service, topic, kind), [])
        if site not in sites:
            sites.append(site)

    def miss(e: dict[str, Any], role: str, reason: str) -> None:
        unresolved.append(
            {"service": e.get("service", ""), "role": role, "path": e["path"], "line": e.get("start_line", 0),
             "call": e.get("details", {}).get("call", e.get("kind")), "reason": reason}
        )

    for e in events:
        kind = e.get("kind")
        d = e.get("details", {})
        service = e.get("service", "")
        if kind in ("kafka_producer", "kafka_consumer"):
            role = "produces" if kind == "kafka_producer" else "consumes"
            if d.get("topic"):
                edge(service, d["topic"], role, _site(e))
            elif d.get("topic_pattern"):
                miss(e, role, f"motif « {d['topic_pattern']} »")
            else:
                reason = f"« {d.get('topic_expression', '?')} » non résolu"
                if d.get("candidates"):
                    reason += f" (valeurs possibles : {', '.join(d['candidates'])})"
                miss(e, role, reason)
        elif kind == "kafka_listener":
            topics, problems = _listener_topics(e, config)
            for t in topics:
                edge(service, t, "consumes", _site(e))
            for p in problems:
                miss(e, "consumes", p)
        elif kind == "kafka_topic_config" and d.get("topic") and d.get("source") != "java_default":
            configured.append((service, d["topic"], _site(e)))

    for service, topic, site in configured:
        if not any((service, topic, k) in edges for k in ("produces", "consumes")):
            edge(service, topic, "configures", site)

    clients = {e.get("service", "") for e in events if e.get("kind") == "kafka_client"}
    services = sorted({s for s, _, _ in edges} | {u["service"] for u in unresolved} | clients | set(databases))
    topics_all = sorted({t for _, t, _ in edges})
    topics = topics_all[:MAX_TOPICS]

    topic_rows = []
    for t in topics:
        topic_rows.append(
            {
                "name": t,
                "producers": sorted({s for s, tt, k in edges if tt == t and k == "produces"}),
                "consumers": sorted({s for s, tt, k in edges if tt == t and k == "consumes"}),
                "configured_by": sorted({s for s, tt, k in edges if tt == t and k == "configures"}),
            }
        )
    for row in topic_rows:
        if not row["producers"] and not row["consumers"]:
            row["note"] = "seulement configuré : aucun envoi ni lecture lu"
        elif not row["producers"]:
            row["note"] = "aucun producteur lu dans ce code (producteur externe ou non résolu)"
        elif not row["consumers"]:
            row["note"] = "aucun consommateur lu dans ce code (consommateur externe ou non résolu)"

    service_rows = []
    for s in services:
        service_rows.append(
            {
                "name": s,
                "produces": sorted({t for ss, t, k in edges if ss == s and k == "produces"}),
                "consumes": sorted({t for ss, t, k in edges if ss == s and k == "consumes"}),
                "configures": sorted({t for ss, t, k in edges if ss == s and k == "configures"}),
                "unresolved": sum(1 for u in unresolved if u["service"] == s),
                "database": summarize_database(databases.get(s, []), (drivers or {}).get(s)),
            }
        )

    edge_rows = [
        {"service": s, "topic": t, "kind": k, "sites": sites}
        for (s, t, k), sites in sorted(edges.items())
        if t in topics
    ]
    reasons = []
    if unresolved:
        reasons.append(f"{len(unresolved)} appel(s) Kafka sans nom de topic lisible")
    if len(topics_all) > MAX_TOPICS:
        reasons.append(f"{len(topics_all) - MAX_TOPICS} topic(s) au-delà du plafond de {MAX_TOPICS}")
    result = {
        "services": service_rows,
        "topics": topic_rows,
        "edges": edge_rows,
        "unresolved": unresolved,
        "coverage": {
            "complete": not reasons,
            "reasons": reasons,
            "note": "Un graphe statique partiel ne prouve ni l'absence d'un flux ni celle d'une base.",
        },
    }
    result["mermaid"] = render_mermaid(result)
    return result


def _id(prefix: str, value: str) -> str:
    return prefix + re.sub(r"[^A-Za-z0-9_]", "_", value)


def _label(value: str) -> str:
    return value.replace('"', "'")


def database_label(database: dict[str, Any]) -> str:
    """« PostgreSQL / JPA », ou « JDBC (pilote PostgreSQL) » quand seul le manifeste nomme le moteur."""
    label = " / ".join(database.get("technologies", [])[:3])
    extra = [d for d in database.get("declared_drivers", []) if d not in database.get("technologies", [])]
    return f"{label} (pilote {', '.join(extra[:2])})" if extra else label


def render_mermaid(graph: dict[str, Any]) -> str:
    """``flowchart LR`` : services en rectangles, topics en hexagones, bases en cylindres."""
    lines = [
        "flowchart LR",
        "    classDef service fill:#EEF2FF,stroke:#4338CA,color:#111827",
        "    classDef topic fill:#FEF3C7,stroke:#B45309,color:#111827",
        "    classDef db fill:#ECFDF5,stroke:#047857,color:#111827",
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
        lines.append(f'    {_id("topic_", t["name"])}{{{{"{_label(t["name"])}"}}}}:::topic')
    for e in graph["edges"]:
        sid, tid = _id("svc_", e["service"]), _id("topic_", e["topic"])
        if e["kind"] == "produces":
            lines.append(f"    {sid} -->|produit| {tid}")
        elif e["kind"] == "consumes":
            lines.append(f"    {tid} -->|consomme| {sid}")
        else:
            lines.append(f"    {sid} -.-|configure| {tid}")
    return "\n".join(lines) + "\n"


def extract_kafka_flow(
    source_path: str | Path,
    ref: str | None = None,
    extra_excludes: Sequence[str] = (),
    output_dir: str | Path | None = None,
    render_png: bool = False,
    write_if_empty: bool = True,
) -> dict[str, Any]:
    """Lit le dépôt et rend le graphe des flux Kafka, avec les accès base de données par service.

    ``write_if_empty=False`` n'écrit aucun fichier quand le code ne contient aucun échange Kafka :
    c'est ce que veut un rapport, où un graphe vide serait une section sans objet.
    """
    buckets = new_buckets()
    databases: dict[str, list[dict[str, Any]]] = {}
    drivers: dict[str, list[str]] = {}
    files_scanned = 0

    def on_file(path: Path, rel: str, rel_prefixed: str, service: str) -> None:
        signals = scan_file_for_database(path, rel_prefixed)
        if signals:
            databases.setdefault(service, []).extend(signals)
        found = declared_drivers(path)
        if found:
            drivers.setdefault(service, []).extend(found)

    with scan_roots(source_path, ref=ref, extra_excludes=extra_excludes) as (topology, roots):
        for root, prefix, label in roots:
            files_scanned += _scan_root(root, prefix, extra_excludes, buckets, label=label, on_file=on_file)
    resolve_messaging(buckets)

    # Les bases d'un service sans aucun échange Kafka restent hors du graphe : il n'en parle pas.
    kafka_services = {e.get("service", "") for e in buckets["messaging_and_events"] if str(e.get("kind", "")).startswith("kafka")}
    graph = build_kafka_flow(
        buckets["messaging_and_events"],
        {s: sig for s, sig in databases.items() if s in kafka_services},
        drivers,
    )
    graph = {
        "topology": topology["topology"],
        "source": topology["source"],
        "files_scanned": files_scanned,
        **graph,
        "artifacts": {"mmd_files": [], "png_files": [], "json_files": []},
    }

    graph["has_kafka"] = bool(graph["edges"] or graph["unresolved"])
    if output_dir is not None and (write_if_empty or graph["has_kafka"]):
        import json

        out = prepare_output_dir(Path(output_dir))
        diagrams = out / "evidence" / "diagrams"
        diagrams.mkdir(parents=True, exist_ok=True)
        mmd = diagrams / "kafka-flow.mmd"
        mmd.write_text(graph["mermaid"], encoding="utf-8")
        graph["artifacts"]["mmd_files"].append(str(mmd))
        data = out / "work" / "kafka-flow.json"
        data.write_text(json.dumps({k: v for k, v in graph.items() if k != "artifacts"}, indent=2, ensure_ascii=False), encoding="utf-8")
        graph["artifacts"]["json_files"].append(str(data))
        if render_png:
            from .diagram_renderer import render_kafka_flow_png

            png = render_kafka_flow_png(graph, diagrams / "kafka-flow.png")
            if png is not None:
                graph["artifacts"]["png_files"].append(str(png))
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
    headers = ["Service", "Produit", "Consomme", "Base de données", "Appels sans nom"]
    rows: list[list[str]] = []
    for s in graph.get("services", []):
        db = s.get("database", {})
        rows.append(
            [
                s["name"],
                ", ".join(s.get("produces", [])) or "—",
                ", ".join(s.get("consumes", [])) or "—",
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
