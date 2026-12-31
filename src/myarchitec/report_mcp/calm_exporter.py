"""Export & validation Architecture-as-Code au format FINOS CALM (`calm.json`)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.redaction import contains_unredacted_secret

CALM_SCHEMA_URL = "https://calm.finos.org/release/1.0/meta/calm.json"


def _calm_id(prefix: str, raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9-]+", "-", str(raw or "").strip().lower()).strip("-")
    return f"{prefix}-{cleaned or 'node'}"


def _datastore_protocol(name: str) -> str:
    low = str(name or "").lower()
    if "postgres" in low or "pgsql" in low:
        return "PostgreSQL/SQL"
    if "mysql" in low or "mariadb" in low:
        return "MySQL/SQL"
    if "mssql" in low or "sql server" in low or "sqlserver" in low:
        return "TDS/SQL"
    if "oracle" in low:
        return "Oracle/SQL"
    if "sqlite" in low:
        return "SQLite"
    if "redis" in low or "valkey" in low:
        return "RESP"
    if "mongo" in low:
        return "MongoDB"
    if "elastic" in low or "opensearch" in low:
        return "HTTPS/JSON"
    if "s3" in low or "minio" in low or "blob" in low:
        return "S3/HTTPS"
    return "JDBC/SQL"


def _broker_protocol(name: str) -> str:
    low = str(name or "").lower()
    if "kafka" in low or "redpanda" in low:
        return "Kafka"
    if "rabbit" in low or "amqp" in low:
        return "AMQP"
    if "activemq" in low or "artemis" in low or "jms" in low:
        return "JMS"
    if "sqs" in low or "sns" in low or "eventbridge" in low:
        return "AWS/HTTPS"
    if "nats" in low:
        return "NATS"
    return "Async"


def _belongs_to_app(item: dict[str, Any], app_path: str, multi_app: bool) -> bool:
    if not multi_app or app_path in ("", "."):
        return True
    norm_app = app_path.replace("\\", "/").strip("/")
    norm_item = str(item.get("path") or "").replace("\\", "/").strip("/")
    if not norm_item:
        return False
    return norm_item == norm_app or norm_item.startswith(f"{norm_app}/")


def export_calm_architecture(
    topology_res: dict[str, Any],
    surfaces_res: dict[str, Any] | None,
    output_path: Path,
    *,
    project_name: str = "Application",
) -> dict[str, Any]:
    """Exporte un modèle JSON FINOS CALM (`calm.json`) depuis la topologie et les surfaces extraites."""
    apps = topology_res.get("applications") or []
    surfaces = (surfaces_res or {}).get("surfaces") or {}
    endpoints = surfaces.get("endpoints") or []
    sec_bounds = surfaces.get("security_boundaries") or []

    nodes: list[dict[str, Any]] = []
    relationships: list[dict[str, Any]] = []
    seen_nodes: set[str] = set()
    seen_rels: set[str] = set()

    def _add_node(node: dict[str, Any]) -> None:
        uid = node["unique-id"]
        if uid not in seen_nodes:
            seen_nodes.add(uid)
            nodes.append(node)

    def _add_rel(rel: dict[str, Any]) -> None:
        uid = rel["unique-id"]
        if uid not in seen_rels:
            seen_rels.add(uid)
            relationships.append(rel)

    # Acteur principal (Client / Utilisateur)
    actor_id = "actor-client"
    _add_node(
        {
            "unique-id": actor_id,
            "node-type": "actor",
            "name": "Client / Consommateur",
            "description": f"Consommateur externe des interfaces de {project_name}.",
            "metadata": {"qualification": "INFERRED", "source": "myarchitec"},
        }
    )

    # Services / Applications (ne pas promouvoir les bibliothèques internes / tests si des services déployables existent)
    deployable_apps = [a for a in apps if a.get("role") not in ("test", "library", "orchestrator")]
    selected_apps = deployable_apps or [a for a in apps if a.get("role") != "test"] or apps
    app_list = selected_apps if selected_apps else [{"name": project_name, "ecosystem": "application", "role": "service"}]
    multi_app = len(app_list) > 1
    service_ids: list[str] = []
    service_by_name: dict[str, str] = {}
    for app in app_list:
        aname = str(app.get("name") or project_name)
        app_path = str(app.get("path") or ".")
        sid = _calm_id("service", aname)
        service_ids.append(sid)
        service_by_name[aname.lower()] = sid
        app_endpoints = [ep for ep in endpoints if _belongs_to_app(ep, app_path, multi_app)]
        app_sec_bounds = [sb for sb in sec_bounds if _belongs_to_app(sb, app_path, multi_app)]
        ifaces: list[dict[str, Any]] = []
        if app_endpoints:
            ifaces.append(
                {
                    "unique-id": f"{sid}-http",
                    "protocol": "HTTPS",
                    "description": f"{len(app_endpoints)} endpoint(s) HTTP/API observé(s).",
                }
            )
        controls: dict[str, Any] = {}
        if app_sec_bounds:
            controls["authentication"] = {
                "description": f"{len(app_sec_bounds)} frontière(s) sécurité observée(s) dans le code.",
                "requirements": [{"requirement-url": "myarchitec://referential/standard#STD-019"}],
            }
        _add_node(
            {
                "unique-id": sid,
                "node-type": "service",
                "name": aname,
                "description": f"{app.get('role', 'service')} ({', '.join(app.get('frameworks') or []) or app.get('ecosystem', 'application')})",
                "interfaces": ifaces,
                **({"controls": controls} if controls else {}),
                "metadata": {
                    "qualification": "OBSERVED",
                    "path": app_path,
                    "source": "myarchitec",
                },
            }
        )
        if app_endpoints or not multi_app:
            _add_rel(
                {
                    "unique-id": f"rel-{actor_id}-to-{sid}",
                    "description": f"Appelle les interfaces de {aname}",
                    "relationship-type": {
                        "interacts": {
                            "actor": actor_id,
                            "nodes": [sid],
                        }
                    },
                    "protocol": "HTTPS",
                }
            )

        # Datastores -> database nodes
        for ds in app.get("datastores") or []:
            did = _calm_id("db", str(ds))
            _add_node(
                {
                    "unique-id": did,
                    "node-type": "database",
                    "name": str(ds),
                    "description": f"Persistance utilisée par {aname}.",
                    "metadata": {"qualification": "OBSERVED", "source": "myarchitec"},
                }
            )
            _add_rel(
                {
                    "unique-id": f"rel-{sid}-to-{did}",
                    "description": f"{aname} lit/écrit dans {ds}",
                    "relationship-type": {
                        "connects": {
                            "source": {"node": sid},
                            "destination": {"node": did},
                        }
                    },
                    "protocol": _datastore_protocol(str(ds)),
                }
            )

        # Brokers -> queue nodes
        for br in app.get("brokers") or []:
            bid = _calm_id("queue", str(br))
            _add_node(
                {
                    "unique-id": bid,
                    "node-type": "queue",
                    "name": str(br),
                    "description": f"Broker / bus d'événements utilisé par {aname}.",
                    "metadata": {"qualification": "OBSERVED", "source": "myarchitec"},
                }
            )
            _add_rel(
                {
                    "unique-id": f"rel-{sid}-to-{bid}",
                    "description": f"{aname} publie/consomme via {br}",
                    "relationship-type": {
                        "connects": {
                            "source": {"node": sid},
                            "destination": {"node": bid},
                        }
                    },
                    "protocol": _broker_protocol(str(br)),
                }
            )

    # Dépendances inter-services déclarées via Docker Compose
    compose_deps = topology_res.get("compose_dependencies") or {}
    if isinstance(compose_deps, dict):
        for src_name, targets in compose_deps.items():
            src_id = service_by_name.get(str(src_name).lower())
            if not src_id:
                continue
            for tgt_name in targets or []:
                tgt_id = service_by_name.get(str(tgt_name).lower())
                if tgt_id and tgt_id != src_id:
                    _add_rel(
                        {
                            "unique-id": f"rel-{src_id}-to-{tgt_id}",
                            "description": f"{src_name} dépend de {tgt_name} (Docker Compose)",
                            "relationship-type": {
                                "connects": {
                                    "source": {"node": src_id},
                                    "destination": {"node": tgt_id},
                                }
                            },
                            "protocol": "HTTPS",
                        }
                    )

    calm_doc: dict[str, Any] = {
        "$schema": CALM_SCHEMA_URL,
        "unique-id": _calm_id("arch", project_name),
        "name": project_name,
        "description": f"Architecture FINOS CALM générée par Argos Architect pour {project_name}.",
        "nodes": nodes,
        "relationships": relationships,
        "metadata": {
            "generator": "Argos Architect",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "topology": topology_res.get("topology"),
        },
    }

    serialized = json.dumps(calm_doc, indent=2, ensure_ascii=False) + "\n"
    leaked = contains_unredacted_secret(serialized)
    if leaked:
        raise AuditError(
            ErrorCode.SECRET_EXPOSURE_BLOCKED,
            f"Secret non masqué détecté dans calm.json: {', '.join(leaked)}.",
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(serialized, encoding="utf-8")
    validation = validate_calm_patterns(calm_doc)
    return {
        "path": str(output_path),
        "nodes_count": len(nodes),
        "relationships_count": len(relationships),
        "validation": validation,
    }


def validate_calm_patterns(calm_doc: dict[str, Any]) -> dict[str, Any]:
    """Valide l'intégrité structurelle d'un document CALM et 3 patterns architecturaux déterministes."""
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    nodes = calm_doc.get("nodes") or []
    relationships = calm_doc.get("relationships") or []
    nodes_by_id: dict[str, dict[str, Any]] = {}

    for node in nodes:
        if not isinstance(node, dict) or not node.get("unique-id"):
            errors.append({"rule": "CALM-STRUCT-001", "message": "Nœud CALM sans unique-id."})
            continue
        uid = str(node["unique-id"])
        if uid in nodes_by_id:
            errors.append({"rule": "CALM-STRUCT-002", "message": f"unique-id de nœud dupliqué : '{uid}'."})
        nodes_by_id[uid] = node

    # CALM-PAT-002 : service exposé avec interfaces HTTP sans bloc controls
    for uid, node in nodes_by_id.items():
        if node.get("node-type") == "service" and (node.get("interfaces") or []):
            if not (node.get("controls") or {}):
                warnings.append(
                    {
                        "rule": "CALM-PAT-002",
                        "node_id": uid,
                        "message": f"Le service exposé '{node.get('name', uid)}' ne déclare aucun contrôle de sécurité (`controls`).",
                    }
                )

    for rel in relationships:
        if not isinstance(rel, dict) or not rel.get("unique-id"):
            errors.append({"rule": "CALM-STRUCT-003", "message": "Relation CALM sans unique-id."})
            continue
        rid = str(rel["unique-id"])
        rtype = rel.get("relationship-type") or {}
        if not str(rel.get("protocol") or "").strip():
            warnings.append(
                {
                    "rule": "CALM-PAT-003",
                    "relationship_id": rid,
                    "message": f"La relation '{rid}' ne déclare aucun protocole explicite.",
                }
            )

        # Extraction source/cible selon `interacts` ou `connects`
        if isinstance(rtype.get("interacts"), dict):
            actor = str(rtype["interacts"].get("actor") or "")
            targets = [str(t) for t in (rtype["interacts"].get("nodes") or [])]
            if actor and actor not in nodes_by_id:
                errors.append({"rule": "CALM-STRUCT-004", "message": f"Acteur inexistant '{actor}' dans '{rid}'."})
            for tgt in targets:
                if tgt not in nodes_by_id:
                    errors.append({"rule": "CALM-STRUCT-004", "message": f"Cible inexistante '{tgt}' dans '{rid}'."})
                elif nodes_by_id[tgt].get("node-type") == "database":
                    errors.append(
                        {
                            "rule": "CALM-PAT-001",
                            "relationship_id": rid,
                            "message": f"Violation CALM-PAT-001 : l'acteur '{actor}' accède directement à la base '{tgt}'.",
                        }
                    )
        elif isinstance(rtype.get("connects"), dict):
            src = str(((rtype["connects"].get("source") or {}).get("node")) or "")
            dst = str(((rtype["connects"].get("destination") or {}).get("node")) or "")
            if src and src not in nodes_by_id:
                errors.append({"rule": "CALM-STRUCT-004", "message": f"Source inexistante '{src}' dans '{rid}'."})
            if dst and dst not in nodes_by_id:
                errors.append({"rule": "CALM-STRUCT-004", "message": f"Destination inexistante '{dst}' dans '{rid}'."})
            if (
                src in nodes_by_id
                and dst in nodes_by_id
                and nodes_by_id[src].get("node-type") == "actor"
                and nodes_by_id[dst].get("node-type") == "database"
            ):
                errors.append(
                    {
                        "rule": "CALM-PAT-001",
                        "relationship_id": rid,
                        "message": f"Violation CALM-PAT-001 : l'acteur '{src}' se connecte directement à la base '{dst}'.",
                    }
                )

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "checked_nodes": len(nodes_by_id),
        "checked_relationships": len(relationships),
    }
