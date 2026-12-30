"""Vue transverse Kafka sur plusieurs dépôts : pour chaque topic, qui produit, qui consomme, sous quel groupe.

``kafka_flow_graph`` lit un dépôt. Un parc applicatif en compte des dizaines, souvent organisés en
sous-répertoires (plusieurs applications par dépôt), et un topic y relie des applications de dépôts
différents : c'est seulement en les mettant côte à côte qu'on voit un topic lu sans producteur connu, ou
un groupe de consommateurs partagé par deux applications qui se volent alors les partitions.

Chaque dépôt est lu séparément (``extract_kafka_flow``), puis les graphes sont fusionnés par nom de
topic exact. Ce que cette vue s'interdit, comme le graphe dont elle part :

- conclure à une absence — un topic « sans producteur » l'est dans le périmètre lu, et la phrase le dit,
  surtout quand un dépôt a laissé des appels sans nom ;
- rapprocher deux noms différents — ``orders`` et ``${env}.orders`` restent deux topics ;
- taire un dépôt illisible — il figure dans ``repositories`` avec son erreur.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
import html
import json
from pathlib import Path
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.visual_theme import BORDER_GRAY, PRIMARY, RED
from myarchitec.common.workspace import is_git_remote_url, prepare_output_dir

from .kafka_client_review import REVIEW_HEADERS, REVIEW_TITLE, SETTINGS_HEADERS, SETTINGS_TITLE, build_client_settings, review_rows, settings_rows, settings_sentence
from .kafka_flow import classify_topic_role, dot_colors, extract_kafka_flow, topic_role_label
from .landscape_page import DARK_BUTTON, DARK_JS, HTML_STYLE, map_style

SKIP_DIRS = {"node_modules", "target", "build", "bin", "obj", "dist", "out", "vendor", "__pycache__"}
MAX_DEPTH = 4
MAX_UNRESOLVED_LISTED = 300
MAX_MERMAID_TOPICS = 60
FORMATS = ("json", "md", "html", "docx", "dot")

SEVERITY_ORDER = {"élevée": 0, "moyenne": 1, "info": 2}

STATIC_NOTE = (
    "Lecture statique du code et de la configuration : un topic sans producteur ou sans consommateur l'est "
    "dans les dépôts lus, pas forcément sur le cluster. Un appel dont le nom de topic n'a pas pu être lu "
    "est listé, jamais deviné ; tant qu'il en reste, une absence n'est pas prouvée."
)


# --- Découverte des dépôts ---------------------------------------------------------------------


def _is_repo(path: Path) -> bool:
    return (path / ".git").exists()


_PROJECT_ROOT_MARKERS = (
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "package.json",
    "pyproject.toml",
    "requirements.txt",
    "go.mod",
    "Cargo.toml",
    "catalog-info.yaml",
    ".gitlab-ci.yml",
)


def _is_project_root(d: Path) -> bool:
    if any((d / m).is_file() for m in _PROJECT_ROOT_MARKERS):
        return True
    try:
        return any(d.glob("*.sln")) or any(d.glob("*.slnx")) or any(d.glob("*.csproj")) or any(d.glob("*.pro"))
    except OSError:
        return False


def discover_repositories(root: str | Path, max_depth: int = MAX_DEPTH) -> list[Path]:
    """Les dépôts sous ``root`` : chaque dossier qui porte un ``.git``, sans descendre dedans.

    ``root`` lui-même s'il est un dépôt, sauf s'il ne fait que contenir des clones. Une copie exportée sans ``.git`` compte aussi, à la racine de son projet
    (manifeste build / ``.sln``), même quand ses voisins sont des dépôts Git. À défaut de tout cela, chaque
    sous-dossier direct — et ``root`` seul s'il n'en a pas.
    """
    base = Path(root)
    if not base.is_dir():
        raise AuditError(ErrorCode.REPO_INACCESSIBLE, f"Dossier introuvable : {base}")

    def walk(d: Path, depth: int) -> tuple[list[Path], bool]:
        """Dépôts et projets sous ``d``, et vrai si l'un d'eux porte un ``.git``."""
        try:
            children = sorted(p for p in d.iterdir() if p.is_dir())
        except OSError:
            return [], False
        found: list[Path] = []
        has_git = False
        for child in children:
            if child.name.startswith(".") or child.name in SKIP_DIRS:
                continue
            if _is_repo(child):
                found.append(child)
                has_git = True
                continue
            below, git_below = walk(child, depth + 1) if depth < max_depth else ([], False)
            # Un dossier de regroupement peut porter un manifeste : ses dépôts Git passent avant lui.
            found += [child] if _is_project_root(child) and not git_below else below
            has_git = has_git or git_below
        return found, has_git

    if _is_repo(base):
        # Un `.git` posé sur un dossier de clones ne les réunit pas : un clone a son propre dossier `.git`, un sous-module
        # n'a qu'un fichier.
        clones = [d for d in walk(base, 1)[0] if (d / ".git").is_dir()]
        return clones if len(clones) >= 2 else [base]

    found, _ = walk(base, 1)
    if found:
        return found

    direct = sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith(".") and p.name not in SKIP_DIRS)
    return direct or [base]


def _repo_label(path: Path, root: Path | None) -> str:
    if root is not None:
        try:
            rel = path.resolve().relative_to(root.resolve()).as_posix()
            if rel and rel != ".":
                return rel
        except ValueError:
            pass
    return path.name or str(path)


# --- Fusion ------------------------------------------------------------------------------------


def unique_label(label: str, seen: set[str]) -> str:
    """Nom d'un dépôt dans la vue ; un homonyme reçoit un numéro."""
    name, n = label, 2
    while name in seen:
        name, n = f"{label} ({n})", n + 1
    seen.add(name)
    return name


def _app_key(repo: str, service: str) -> str:
    return repo if service in ("", repo, repo.rsplit("/", 1)[-1]) else f"{repo} › {service}"


def _component(identity: dict[str, Any] | None) -> str | None:
    if identity and identity.get("status") == "declared":
        return identity.get("component_id")
    return None


def build_kafka_landscape(flows: Sequence[tuple[str, dict[str, Any]]], errors: dict[str, str] | None = None) -> dict[str, Any]:
    """La vue transverse à partir des graphes de chaque dépôt — sans lecture de fichiers : ce que les tests exercent.

    ``flows`` : ``(nom du dépôt, graphe de extract_kafka_flow)``. ``errors`` : dépôt → message.
    """
    errors = errors or {}
    repositories: list[dict[str, Any]] = []
    topics: dict[str, dict[str, Any]] = {}
    groups: dict[str, dict[str, dict[str, Any]]] = {}
    applications: dict[str, dict[str, Any]] = {}
    unresolved: list[dict[str, Any]] = []
    method_links: list[dict[str, Any]] = []
    clients: list[dict[str, Any]] = []

    def topic(name: str) -> dict[str, Any]:
        return topics.setdefault(
            name,
            {
                "name": name,
                "producers": {},
                "consumers": {},
                "configured_by": {},
                "message_types": set(),
                "producer_message_types": set(),
                "consumer_message_types": set(),
                "partition_keys": set(),
                "has_pkey_flags": [],
            },
        )

    for repo, graph in flows:
        identities = {s["name"]: s.get("identity") for s in graph.get("services", [])}
        cov = graph.get("coverage", {})
        repo_unresolved = list(graph.get("unresolved", []))
        repositories.append(
            {
                "name": repo,
                "has_kafka": bool(graph.get("has_kafka")),
                "services": sum(1 for s in graph.get("services", []) if s.get("produces") or s.get("consumes")
                                or s.get("configures") or s.get("consumer_groups") or s.get("unresolved")),
                "topics": len(graph.get("topics", [])),
                "unresolved": len(repo_unresolved),
                "complete": bool(cov.get("complete", True)),
                "reasons": list(cov.get("reasons", [])),
                "files_scanned": graph.get("files_scanned"),
            }
        )
        for u in repo_unresolved:
            unresolved.append({"repository": repo, "application": _app_key(repo, u.get("service", "")), **u})
        # Le service prend son nom dans la vue : deux dépôts peuvent avoir chacun leur « api ».
        clients += [{**c, "service": _app_key(repo, c["service"])} for c in (graph.get("client_settings") or {}).get("clients", [])]
        for ml in graph.get("method_links", []):
            method_links.append({**ml, "repository": repo, "application": _app_key(repo, ml.get("service", ""))})
        for s in graph.get("services", []):
            key = _app_key(repo, s["name"])
            if not (s.get("produces") or s.get("consumes") or s.get("configures") or s.get("consumer_groups")):
                continue
            applications[key] = {
                "application": key,
                "repository": repo,
                "service": s["name"],
                "node_type": s.get("node_type", "service"),
                "component_id": _component(s.get("identity")),
                "produces": list(s.get("produces", [])),
                "consumes": list(s.get("consumes", [])),
                "configures": list(s.get("configures", [])),
                "groups": [g["group"] for g in s.get("consumer_groups", [])],
                "serializers": list(s.get("serializers", [])),
                "unresolved": s.get("unresolved", 0),
            }
        for e in graph.get("edges", []):
            key = _app_key(repo, e["service"])
            row = topic(e["topic"])
            bucket = {"produces": "producers", "consumes": "consumers", "configures": "configured_by"}[e["kind"]]
            member = row[bucket].setdefault(
                key,
                {"application": key, "repository": repo, "service": e["service"],
                 "component_id": _component(identities.get(e["service"])), "sites": [], "groups": set()},
            )
            member["sites"].extend(site for site in e.get("sites", []) if site not in member["sites"])
            msg_types = e.get("message_types", [])
            row["message_types"].update(msg_types)
            if e["kind"] == "produces":
                row["producer_message_types"].update(msg_types)
                row["partition_keys"].update(e.get("partition_keys", []))
                if "has_partition_key" in e:
                    row["has_pkey_flags"].append(bool(e["has_partition_key"]))
            elif e["kind"] == "consumes":
                row["consumer_message_types"].update(msg_types)
                member["groups"].update(e.get("groups", []))
                for g in e.get("groups", []):
                    gm = groups.setdefault(g, {}).setdefault(
                        key, {"application": key, "repository": repo, "service": e["service"], "topics": set()}
                    )
                    gm["topics"].add(e["topic"])
        # Un groupe déclaré sans lecture reliée (groupe de configuration d'un service qui ne lit rien de nommé).
        for s in graph.get("services", []):
            key = _app_key(repo, s["name"])
            for g in s.get("consumer_groups", []):
                groups.setdefault(g["group"], {}).setdefault(
                    key, {"application": key, "repository": repo, "service": s["name"], "topics": set()}
                )
    for repo, message in sorted(errors.items()):
        repositories.append({"name": repo, "has_kafka": False, "services": 0, "topics": 0, "unresolved": 0,
                             "complete": False, "reasons": [f"dépôt non lu : {message}"], "error": message})

    partial = sorted(r["name"] for r in repositories if not r["complete"])
    topic_rows = [_topic_row(t, partial) for _, t in sorted(topics.items())]
    group_rows = [
        {
            "group": g,
            "applications": [
                {**m, "topics": sorted(m["topics"])} for _, m in sorted(members.items())
            ],
        }
        for g, members in sorted(groups.items())
    ]
    for row in topic_rows:
        for c in row["consumers"]:
            if not c.get("groups") and applications.get(c["application"], {}).get("node_type") == "streams_app":
                c["streams"] = True
    findings = _findings(topic_rows, group_rows, partial)
    orphans = _build_orphan_report(topic_rows, group_rows)
    for row in group_rows:
        if len(row["applications"]) > 1:
            row["shared"] = True
    repositories.sort(key=lambda r: r["name"])
    with_kafka = [r for r in repositories if r["has_kafka"]]
    summary = {
        "repositories": len(repositories),
        "repositories_with_kafka": len(with_kafka),
        "applications": len(applications),
        "topics": len(topic_rows),
        "consumer_groups": len(group_rows),
        "unresolved": len(unresolved),
        "orphans": orphans["count"],
        "findings": {sev: sum(1 for f in findings if f["severity"] == sev) for sev in SEVERITY_ORDER},
    }
    result = {
        "summary": summary,
        "repositories": repositories,
        "topics": topic_rows,
        "consumer_groups": group_rows,
        "applications": [a for _, a in sorted(applications.items())],
        "method_links": method_links,
        "findings": findings,
        "orphans": orphans,
        "unresolved": unresolved,
        "client_settings": build_client_settings(clients),
        "coverage": {
            "complete": not partial,
            "partial_repositories": partial,
            "note": STATIC_NOTE,
        },
    }
    result["topology_graph"] = build_landscape_topology_graph(result)
    result["mermaid"] = render_landscape_mermaid(result)
    return result


def _members(bucket: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for _, m in sorted(bucket.items()):
        row = {k: v for k, v in m.items() if k != "groups"}
        if m.get("groups"):
            row["groups"] = sorted(m["groups"])
        out.append(row)
    return out


def _topic_row(t: dict[str, Any], partial: list[str]) -> dict[str, Any]:
    producers = _members(t["producers"])
    consumers = _members(t["consumers"])
    for c in consumers:
        c.setdefault("groups", [])
    configured = _members(t["configured_by"])
    repos = sorted({m["repository"] for m in producers + consumers + configured})
    if producers and consumers:
        status = "relié"
    elif consumers:
        status = "sans producteur lu"
    elif producers:
        status = "sans consommateur lu"
    else:
        status = "seulement configuré"
    role = classify_topic_role(t["name"])
    p_flags = t.get("has_pkey_flags") or []
    p_keys = sorted(t.get("partition_keys") or set())
    row: dict[str, Any] = {
        "name": t["name"],
        "role": role,
        "is_internal": role != "business",
        "status": status,
        "producers": producers,
        "consumers": consumers,
        "configured_by": configured,
        "repositories": repos,
        "cross_repository": len({m["repository"] for m in producers + consumers}) > 1,
        "message_types": sorted(t["message_types"]),
        "producer_message_types": sorted(t.get("producer_message_types", set())),
        "consumer_message_types": sorted(t.get("consumer_message_types", set())),
    }
    if p_keys:
        row["partition_keys"] = p_keys
    if p_flags and not any(p_flags):
        row["missing_partition_key"] = True
    return row


def _build_orphan_report(topics: list[dict[str, Any]], groups: list[dict[str, Any]]) -> dict[str, Any]:
    """Rapport structuré d'orphelins : topics retry/DLT sans consommateur et groupes sans topic consommé."""
    items: list[dict[str, Any]] = []
    for t in topics:
        if t.get("role") in ("dlt_dlq", "retry") and not t["consumers"]:
            items.append(
                {
                    "kind": "topic",
                    "name": t["name"],
                    "role": t["role"],
                    "reason": "UNUSED_RETRY_OR_DLT_TOPIC",
                    "description": "Topic retry ou dead-letter sans consommateur de rejeu détecté.",
                    "repositories": t.get("repositories", []),
                }
            )
    for g in groups:
        if all(not a.get("topics") for a in g.get("applications", [])):
            items.append(
                {
                    "kind": "consumer_group",
                    "name": g["group"],
                    "reason": "UNCONSUMED_GROUP",
                    "description": "Groupe de consommateurs déclaré sans topic consommé relié dans le code.",
                    "applications": [a["application"] for a in g.get("applications", [])],
                }
            )
    return {"count": len(items), "items": items}


def _finding(code: str, severity: str, subject: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"code": code, "severity": severity, "subject": subject, "message": message, **extra}


def _findings(topics: list[dict[str, Any]], groups: list[dict[str, Any]], partial: list[str]) -> list[dict[str, Any]]:
    caveat = (
        f" Relevé partiel dans {len(partial)} dépôt(s) : ce constat peut venir d'un appel non résolu."
        if partial else ""
    )
    out: list[dict[str, Any]] = []
    for g in groups:
        apps = g["applications"]
        if all(not a.get("topics") for a in apps):
            out.append(_finding(
                "KL-ORPHAN-GROUP", "info", g["group"],
                f"Le groupe « {g['group']} » ({', '.join(a['application'] for a in apps)}) est déclaré sans "
                "aucune lecture de topic nommé reliée dans le code.",
                applications=[a["application"] for a in apps],
            ))
        if len(apps) < 2:
            continue
        by_topic: dict[str, list[str]] = {}
        for a in apps:
            for t in a["topics"]:
                by_topic.setdefault(t, []).append(a["application"])
        shared_topics = {t: a for t, a in by_topic.items() if len(a) > 1}
        names = ", ".join(a["application"] for a in apps)
        if shared_topics:
            detail = "; ".join(f"{t} ← {', '.join(a)}" for t, a in sorted(shared_topics.items()))
            out.append(_finding(
                "KL-GROUP-SHARED-TOPIC", "élevée", g["group"],
                f"Le groupe « {g['group']} » est utilisé par {len(apps)} applications distinctes qui lisent le même "
                f"topic ({detail}) : Kafka répartit les partitions entre elles, chacune ne reçoit qu'une partie "
                "des messages. Voulu seulement s'il s'agit d'instances d'une même application.",
                applications=[a["application"] for a in apps], topics=sorted(shared_topics),
            ))
        else:
            out.append(_finding(
                "KL-GROUP-SHARED", "moyenne", g["group"],
                f"Le groupe « {g['group']} » est déclaré par plusieurs applications ({names}) sur des topics "
                "différents : un rééquilibrage de l'une interrompt les autres, et leurs décalages se lisent "
                "sous un même nom de groupe.",
                applications=[a["application"] for a in apps],
            ))
    for t in topics:
        consumers = ", ".join(c["application"] for c in t["consumers"])
        producers = ", ".join(p["application"] for p in t["producers"])
        if t["status"] == "sans producteur lu":
            out.append(_finding(
                "KL-NO-PRODUCER", "moyenne", t["name"],
                f"Topic lu par {consumers} sans producteur dans les dépôts analysés (producteur hors périmètre, "
                "externe, ou appel non résolu)." + caveat,
            ))
        elif t["status"] == "sans consommateur lu":
            out.append(_finding(
                "KL-NO-CONSUMER", "info", t["name"],
                f"Topic produit par {producers} sans consommateur dans les dépôts analysés." + caveat,
            ))
        elif t["status"] == "seulement configuré":
            out.append(_finding(
                "KL-CONFIG-ONLY", "info", t["name"],
                "Nom présent dans la configuration seulement : aucun envoi ni lecture relié dans le code.",
            ))
        producer_repos = {p["repository"] for p in t["producers"]}
        if len(t["producers"]) > 1 and len(producer_repos) > 1:
            out.append(_finding(
                "KL-MULTI-PRODUCER", "info", t["name"],
                f"Topic produit depuis {len(producer_repos)} dépôts ({producers}) : à confirmer, un topic a "
                "d'ordinaire un seul propriétaire, et un schéma partagé doit l'être aussi.",
            ))
        # Kafka Streams n'a pas de group.id à écrire : son application.id en tient lieu.
        no_group = [c["application"] for c in t["consumers"] if not c.get("groups") and not c.get("streams")]
        if no_group:
            out.append(_finding(
                "KL-CONSUMER-NO-GROUP", "info", t["name"],
                f"Lecture sans groupe lu ({', '.join(no_group)}) : groupe calculé, posé hors du code lu, ou "
                "lecture par assign() sans groupe. Non lu ne veut pas dire absent.",
            ))
        if t.get("role") in ("dlt_dlq", "retry") and not t["consumers"]:
            out.append(_finding(
                "KL-UNUSED-DLT", "moyenne", t["name"],
                f"Topic technique ({t['role']}) sans aucun consommateur de rejeu détecté dans les dépôts analysés : "
                "vérifier la stratégie de replay et de supervision." + caveat,
            ))
        p_types = t.get("producer_message_types") or []
        c_types = t.get("consumer_message_types") or []
        if p_types and c_types:
            p_norm = {x.rsplit(".", 1)[-1].lower() for x in p_types}
            c_norm = {x.rsplit(".", 1)[-1].lower() for x in c_types}
            if not (p_norm & c_norm):
                out.append(_finding(
                    "KL-MESSAGE-CONTRACT-MISMATCH", "moyenne", t["name"],
                    f"Divergence potentielle de contrat de message sur « {t['name']} » : produit "
                    f"[{', '.join(p_types)}] mais consommé [{', '.join(c_types)}].",
                    producer_message_types=p_types,
                    consumer_message_types=c_types,
                ))
        if t.get("role") == "business" and t.get("missing_partition_key"):
            out.append(_finding(
                "KL-MISSING-PARTITION-KEY", "info", t["name"],
                f"Les appels producteurs relevés sur « {t['name']} » ({producers}) ne renseignent aucune clé de "
                "partitionnement explicite : vérifier si l'ordonnancement par entité métier est requis.",
            ))
    out.sort(key=lambda f: (SEVERITY_ORDER[f["severity"]], f["code"], f["subject"]))
    return out


def build_landscape_topology_graph(landscape: dict[str, Any]) -> dict[str, Any]:
    """Graphe canonique multi-dépôts avec nœuds ``CONSUMER_GROUP`` de 1er ordre."""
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

    for app in landscape.get("applications", []):
        atype = "STREAMS_APP" if app.get("node_type") == "streams_app" else "APPLICATION"
        aid = f"app:{app['application']}"
        _add_node(
            aid,
            atype,
            app["application"],
            repository=app.get("repository"),
            service=app.get("service"),
            serializers=app.get("serializers") or [],
        )
        for g in app.get("groups", []):
            gid = f"group:{g}"
            gtype = "STREAMS_APP" if atype == "STREAMS_APP" else "CONSUMER_GROUP"
            _add_node(gid, gtype, g)
            _add_edge(aid, gid, "DEPLOYS", qualification="INFERRED")

    for t in landscape.get("topics", []):
        tid = f"topic:{t['name']}"
        _add_node(
            tid,
            "TOPIC",
            t["name"],
            role=t.get("role", classify_topic_role(t["name"])),
            is_internal=bool(t.get("is_internal")),
            status=t.get("status"),
            repositories=t.get("repositories") or [],
            message_types=t.get("message_types") or [],
            runtime=t.get("runtime"),
        )
        for p in t.get("producers", []):
            aid = f"app:{p['application']}"
            _add_node(aid, "APPLICATION", p["application"], repository=p.get("repository"), service=p.get("service"))
            _add_edge(aid, tid, "PRODUCES", qualification="INFERRED", message_types=t.get("producer_message_types") or [])
        for c in t.get("consumers", []):
            aid = f"app:{c['application']}"
            _add_node(aid, "APPLICATION", c["application"], repository=c.get("repository"), service=c.get("service"))
            grps = c.get("groups") or []
            if grps:
                for g in grps:
                    gid = f"group:{g}"
                    _add_node(gid, "CONSUMER_GROUP", g)
                    _add_edge(aid, gid, "DEPLOYS", qualification="INFERRED")
                    _add_edge(tid, gid, "CONSUMES", qualification="INFERRED", message_types=t.get("consumer_message_types") or [])
            else:
                _add_edge(tid, aid, "CONSUMES", qualification="INFERRED", message_types=t.get("consumer_message_types") or [])
        linked_apps = {p["application"] for p in t.get("producers", [])} | {c["application"] for c in t.get("consumers", [])}
        for cfg in t.get("configured_by", []):
            if cfg["application"] in linked_apps:
                continue
            aid = f"app:{cfg['application']}"
            _add_node(aid, "APPLICATION", cfg["application"], repository=cfg.get("repository"), service=cfg.get("service"))
            _add_edge(aid, tid, "CONFIGURES", qualification="DECLARED")

    return {"nodes": list(nodes.values()), "edges": edges_out}


def _load_cluster_snapshot(path: Path) -> dict[str, Any]:
    """Charge un snapshot broker JSON ou une liste texte brute (`kafka-topics --list`, 1 topic par ligne)."""
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    stripped = raw.lstrip()
    if path.suffix.lower() == ".json" or stripped.startswith(("{", "[")):
        loaded = json.loads(raw)
        if isinstance(loaded, list):
            names = [str(item).strip() for item in loaded if str(item).strip()]
            return {
                "topics": [{"name": n} for n in dict.fromkeys(names)],
                "consumer_groups": [],
                "source_format": "topic_list_json",
            }
        if isinstance(loaded, dict):
            return loaded
    names: list[str] = []
    for line in raw.splitlines():
        item = line.strip()
        if not item or item.startswith("#"):
            continue
        names.append(item)
    return {
        "topics": [{"name": n} for n in dict.fromkeys(names)],
        "consumer_groups": [],
        "source_format": "topic_list_txt",
    }


def enrich_landscape_with_cluster(
    landscape: dict[str, Any],
    cluster_snapshot: dict[str, Any] | str | Path,
    high_lag_threshold: int = 10_000,
) -> dict[str, Any]:
    """Fusionne les métadonnées runtime du broker (JSON structuré ou liste `.txt`) dans le paysage statique."""
    if isinstance(cluster_snapshot, (str, Path)):
        snap = _load_cluster_snapshot(Path(cluster_snapshot))
    else:
        snap = cluster_snapshot
    source_format = str(snap.get("source_format") or "json")

    broker_topics = {
        str(t["name"]): t for t in (snap.get("topics") or []) if isinstance(t, dict) and t.get("name")
    }
    broker_groups: dict[str, dict[str, Any]] = {}
    observed_consumes: dict[tuple[str, str], dict[str, Any]] = {}
    for g in snap.get("consumer_groups") or []:
        if not isinstance(g, dict) or not g.get("group"):
            continue
        gname = str(g["group"])
        broker_groups[gname] = g
        for gt in g.get("topics") or []:
            if isinstance(gt, dict) and gt.get("topic"):
                observed_consumes[(str(gt["topic"]), gname)] = gt

    # 1. Enrichir les topics connus
    known_topic_names: set[str] = set()
    for t in landscape.get("topics", []):
        known_topic_names.add(t["name"])
        if t["name"] in broker_topics:
            bt = broker_topics[t["name"]]
            t["runtime"] = {
                "observed": True,
                "partitions": bt.get("partitions"),
                "replication_factor": bt.get("replication_factor"),
                "message_count": bt.get("message_count"),
            }

    # 2. Mettre à jour topology_graph (qualification OBSERVED + métriques runtime)
    tg = landscape.get("topology_graph") or build_landscape_topology_graph(landscape)
    for n in tg["nodes"]:
        if n["type"] == "TOPIC" and n["name"] in broker_topics:
            bt = broker_topics[n["name"]]
            n["runtime"] = {
                "observed": True,
                "partitions": bt.get("partitions"),
                "replication_factor": bt.get("replication_factor"),
                "message_count": bt.get("message_count"),
            }
    for e in tg["edges"]:
        if e["type"] == "CONSUMES" and e["source"].startswith("topic:") and e["target"].startswith("group:"):
            tname = e["source"][6:]
            gname = e["target"][6:]
            if (tname, gname) in observed_consumes:
                obs = observed_consumes[(tname, gname)]
                e["qualification"] = "OBSERVED"
                if obs.get("lag") is not None:
                    e["lag"] = obs["lag"]
                if obs.get("committed_offsets") is not None:
                    e["committed_offsets"] = obs["committed_offsets"]
    landscape["topology_graph"] = tg

    # 3. Constats hybrides code × cluster
    findings = list(landscape.get("findings", []))
    for f in findings:
        if f.get("code") in ("KL-NO-PRODUCER", "KL-UNUSED-DLT"):
            subj = str(f.get("subject") or "")
            tag = "[présent sur le broker]" if subj in broker_topics else "[absent du snapshot broker]"
            if tag not in str(f.get("message") or ""):
                f["message"] = f"{f.get('message', '')} {tag}".strip()
            f["broker_present"] = subj in broker_topics

    for app in landscape.get("applications", []):
        app_topics = set(app.get("produces", [])) | set(app.get("consumes", [])) | set(app.get("configures", []))
        app_groups = set(app.get("groups", []))
        if (app_topics or app_groups) and not (app_topics & set(broker_topics)) and not (app_groups & set(broker_groups)):
            findings.append(_finding(
                "KL-UNLINKED-APPLICATION", "moyenne", app["application"],
                f"Aucun topic ni groupe de l'application « {app['application']} » n'existe dans le snapshot cluster "
                "(service décommissionné, autre environnement ou noms divergents).",
            ))
    broker_only_business = [
        (tname, bt)
        for tname, bt in sorted(broker_topics.items())
        if tname not in known_topic_names and classify_topic_role(tname) == "business"
    ]
    if source_format in ("topic_list_txt", "topic_list_json") and len(broker_only_business) > 30:
        sample_names = ", ".join(tname for tname, _ in broker_only_business[:10])
        findings.append(_finding(
            "KL-BROKER-ONLY-TOPICS-SUMMARY", "info", f"{len(broker_only_business)} topics broker",
            f"{len(broker_only_business)} topic(s) métier observé(s) sur le broker mais absents des dépôts analysés "
            f"(ex. {sample_names}…).",
        ))
    else:
        for tname, bt in broker_only_business:
            findings.append(_finding(
                "KL-BROKER-ONLY-TOPIC", "info", tname,
                f"Topic métier « {tname} » observé sur le cluster (partitions={bt.get('partitions')}, "
                f"messages={bt.get('message_count')}) mais absent des dépôts analysés.",
            ))
    for (tname, gname), obs in sorted(observed_consumes.items()):
        lag = obs.get("lag")
        if isinstance(lag, (int, float)) and lag >= high_lag_threshold:
            sev = "élevée" if lag >= high_lag_threshold * 10 else "moyenne"
            findings.append(_finding(
                "KL-HIGH-LAG", sev, f"{gname} @ {tname}",
                f"Lag consommateur élevé observé sur le cluster : {int(lag)} message(s) en retard "
                f"(seuil : {high_lag_threshold}).",
                lag=int(lag), topic=tname, group=gname,
            ))

    matched_code_topics = sorted(known_topic_names & set(broker_topics))
    code_only_topics = sorted(known_topic_names - set(broker_topics))
    landscape["cluster_runtime"] = {
        "source_format": source_format,
        "broker_topics_count": len(broker_topics),
        "matched_code_topics_count": len(matched_code_topics),
        "code_only_topics_count": len(code_only_topics),
        "code_only_topics": code_only_topics,
        "broker_only_business_topics_count": len(broker_only_business),
    }

    findings.sort(key=lambda f: (SEVERITY_ORDER[f["severity"]], f["code"], f["subject"]))
    landscape["findings"] = findings
    landscape["summary"]["findings"] = {
        sev: sum(1 for f in findings if f["severity"] == sev) for sev in SEVERITY_ORDER
    }
    landscape["cluster_enriched"] = True
    return landscape


def trace_landscape_topic(
    landscape: dict[str, Any],
    topic_name: str,
    max_depth: int = 12,
    max_paths: int = 100,
) -> dict[str, Any]:
    """Trace tous les chemins bout-en-bout multi-dépôts depuis un topic (Topic → Application → Topic → …)."""
    topic_map = {t["name"]: t for t in landscape.get("topics", [])}
    if topic_name not in topic_map:
        return {
            "start_topic": topic_name,
            "found": False,
            "paths_count": 0,
            "paths": [],
            "final_destinations": [],
            "impacted_applications": [],
            "impacted_topics": [],
            "has_cycles": False,
        }

    produces_by_app: dict[str, list[str]] = {}
    for app in landscape.get("applications", []):
        produces_by_app[app["application"]] = sorted(app.get("produces", []))
    method_links_map: dict[tuple[str, str], set[str]] = {}
    for ml in landscape.get("method_links", []):
        method_links_map.setdefault((ml.get("application", ""), ml.get("from_topic", "")), set()).add(ml.get("to_topic", ""))

    paths: list[dict[str, Any]] = []
    impacted_apps: set[str] = set()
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
            consumers = topic_map.get(name, {}).get("consumers", [])
            if not consumers or depth >= max_depth:
                paths.append({"hops": list(hops), "destination": name, "length": len(hops), "cycle_detected": False})
                return
            progressed = False
            saw_cycle = False
            for c in consumers:
                app_name = c["application"]
                key = ("app", app_name)
                if key in visited:
                    saw_cycle = True
                    continue
                progressed = True
                impacted_apps.add(app_name)
                visited.add(key)
                hops.append({"kind": "application", "name": app_name, "groups": list(c.get("groups", []))})
                _dfs("app", app_name, hops, visited, depth + 1, incoming_topic=name)
                hops.pop()
                visited.remove(key)
            if not progressed:
                paths.append({"hops": list(hops), "destination": name, "length": len(hops), "cycle_detected": saw_cycle})
        else:
            all_next = produces_by_app.get(name, [])
            obs_targets = method_links_map.get((name, incoming_topic or ""), set())
            if obs_targets:
                next_topics = [t for t in all_next if t in obs_targets]
                link_qual = "OBSERVED"
            else:
                next_topics = all_next
                link_qual = "INFERRED"
            if not next_topics or depth >= max_depth:
                paths.append({"hops": list(hops), "destination": name, "length": len(hops), "cycle_detected": False})
                return
            progressed = False
            saw_cycle = False
            for nxt in next_topics:
                key = ("topic", nxt)
                if key in visited:
                    saw_cycle = True
                    continue
                progressed = True
                impacted_topics.add(nxt)
                visited.add(key)
                t_info = topic_map.get(nxt, {})
                hops.append({
                    "kind": "topic",
                    "name": nxt,
                    "role": t_info.get("role", classify_topic_role(nxt)),
                    "message_types": list(t_info.get("message_types", [])),
                    "link_qualification": link_qual,
                })
                _dfs("topic", nxt, hops, visited, depth + 1, incoming_topic=nxt)
                hops.pop()
                visited.remove(key)
            if not progressed:
                paths.append({"hops": list(hops), "destination": name, "length": len(hops), "cycle_detected": saw_cycle})

    t0 = topic_map[topic_name]
    _dfs(
        "topic",
        topic_name,
        [{"kind": "topic", "name": topic_name, "role": t0.get("role", "business"), "message_types": list(t0.get("message_types", []))}],
        {("topic", topic_name)},
        0,
        incoming_topic=topic_name,
    )
    final_destinations = list(dict.fromkeys(p["destination"] for p in paths))
    return {
        "start_topic": topic_name,
        "found": True,
        "paths_count": len(paths),
        "paths": paths,
        "final_destinations": final_destinations,
        "impacted_applications": sorted(impacted_apps),
        "impacted_topics": sorted(impacted_topics),
        "has_cycles": any(p["cycle_detected"] for p in paths),
    }


def render_landscape_dot(landscape: dict[str, Any], hide_internal: bool = False) -> str:
    """Export Graphviz DOT multi-dépôts (`kafka-landscape.dot`)."""
    topics = [
        t for t in landscape.get("topics", [])
        if (t["producers"] or t["consumers"]) and not (hide_internal and t.get("is_internal"))
    ]
    config_fallback = False
    if not topics:
        topics = [
            t for t in landscape.get("topics", [])
            if t.get("configured_by") and not (hide_internal and t.get("is_internal"))
        ][:MAX_MERMAID_TOPICS]
        config_fallback = bool(topics)
    lines = [
        "digraph kafka_landscape {",
        "  rankdir=LR;",
        '  node [fontname="Helvetica", fontsize=10];',
        '  edge [fontname="Helvetica", fontsize=9];',
    ]
    apps_by_repo: dict[str, dict[str, str]] = {}
    for t in topics:
        members = (t.get("configured_by") or []) if config_fallback else (t["producers"] + t["consumers"])
        for m in members:
            apps_by_repo.setdefault(m["repository"], {})[m["application"]] = m["service"]
    for idx, (repo, members) in enumerate(sorted(apps_by_repo.items())):
        lines.append(f'  subgraph cluster_{idx} {{')
        lines.append(f'    label="{repo}"; style=rounded; color="{BORDER_GRAY}";')
        for app, svc in sorted(members.items()):
            lines.append(f'    {_mid("a", app)} [label="{svc}", shape=box, style="filled,rounded", {dot_colors("app")}];')
        lines.append("  }")
    for t in topics:
        tid = _mid("t", t["name"])
        role = t.get("role", classify_topic_role(t["name"]))
        note = topic_role_label({**t, "role": role})
        lbl = f"{t['name']}\\n({note})" if note else t["name"]
        lines.append(f'  {tid} [label="{lbl}", shape=hexagon, style=filled, {dot_colors("topic")}];')
        if config_fallback:
            for cfg in t.get("configured_by", []):
                lines.append(f'  {_mid("a", cfg["application"])} -> {tid} [label="configure", style=dashed];')
        else:
            for p in t["producers"]:
                lines.append(f'  {_mid("a", p["application"])} -> {tid} [label="produit"];')
            for c in t["consumers"]:
                grp = ", ".join(c.get("groups", []))
                lbl_e = f"consomme · {grp}" if grp else "consomme"
                lines.append(f'  {tid} -> {_mid("a", c["application"])} [label="{lbl_e}"];')
    lines.append("}")
    return "\n".join(lines) + "\n"


# --- Lecture -----------------------------------------------------------------------------------


def extract_kafka_landscape(
    sources: Sequence[str | Path],
    output_dir: str | Path | None = None,
    formats: Iterable[str] = ("json", "md", "html", "docx"),
    extra_excludes: Sequence[str] = (),
    discover: bool = True,
    trace_topic: str | None = None,
    cluster_snapshot_path: str | Path | None = None,
) -> dict[str, Any]:
    """Lit chaque dépôt et rend la vue transverse ; avec ``output_dir``, écrit les formats demandés.

    Une source qui n'est pas un dépôt est un dossier parent : ses dépôts sont découverts (``discover``).
    Un dépôt qui échoue n'arrête pas les autres : son erreur figure dans la vue.
    """
    repos: list[tuple[str, str | Path]] = []
    for src in sources:
        if is_git_remote_url(src):
            repos.append((str(src).rstrip("/").rsplit("/", 1)[-1].removesuffix(".git"), src))
            continue
        path = Path(src)
        found = discover_repositories(path) if discover else [path]
        root = path if found != [path] else path.parent
        repos.extend((_repo_label(p, root), p) for p in found)
    flows: list[tuple[str, dict[str, Any]]] = []
    errors: dict[str, str] = {}
    seen: set[str] = set()
    for label, src in repos:
        name = unique_label(label, seen)
        try:
            flows.append((name, extract_kafka_flow(src, extra_excludes=extra_excludes)))
        except AuditError as exc:
            errors[name] = exc.message
        except Exception as exc:  # noqa: BLE001 — un dépôt illisible ne doit pas cacher les autres
            errors[name] = f"{type(exc).__name__}: {exc}"
    landscape = build_kafka_landscape(flows, errors)
    if cluster_snapshot_path:
        enrich_landscape_with_cluster(landscape, cluster_snapshot_path)
    if trace_topic:
        landscape["trace"] = trace_landscape_topic(landscape, trace_topic)
    landscape["sources"] = [str(s) for s in sources]
    landscape["artifacts"] = {}
    if output_dir is not None:
        landscape["artifacts"] = write_landscape(landscape, output_dir, formats)
    return landscape


def write_landscape(landscape: dict[str, Any], output_dir: str | Path, formats: Iterable[str] = ("json", "md", "html", "docx")) -> dict[str, str]:
    out = prepare_output_dir(Path(output_dir))
    wanted = {f.strip().lower() for f in formats if f.strip()}
    unknown = wanted - set(FORMATS)
    if unknown:
        raise ValueError(f"Format(s) inconnu(s) : {', '.join(sorted(unknown))} (attendus : {', '.join(FORMATS)})")
    written: dict[str, str] = {}
    data = {k: v for k, v in landscape.items() if k != "artifacts"}
    if "json" in wanted:
        p = out / "kafka-landscape.json"
        p.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        written["json"] = str(p)
    mmd = out / "kafka-landscape.mmd"
    mmd.write_text(landscape["mermaid"], encoding="utf-8")
    written["mmd"] = str(mmd)
    if "dot" in wanted:
        p = out / "kafka-landscape.dot"
        p.write_text(render_landscape_dot(landscape), encoding="utf-8")
        written["dot"] = str(p)
    if "md" in wanted:
        p = out / "kafka-landscape.md"
        p.write_text(render_landscape_markdown(landscape), encoding="utf-8")
        written["md"] = str(p)
    if "html" in wanted:
        p = out / "kafka-landscape.html"
        p.write_text(render_landscape_html(landscape), encoding="utf-8")
        written["html"] = str(p)
    if "docx" in wanted:
        p = out / "kafka-landscape.docx"
        render_landscape_docx(landscape, p)
        written["docx"] = str(p)
    return written


# --- Tableaux partagés par les trois rendus ----------------------------------------------------


def _apps(members: list[dict[str, Any]], with_groups: bool = False) -> str:
    parts = []
    for m in members:
        txt = m["application"]
        if with_groups:
            txt += f" [{', '.join(m['groups'])}]" if m.get("groups") else " [application.id de Kafka Streams]" if m.get("streams") else " [groupe non lu]"
        parts.append(txt)
    return ", ".join(parts) or "—"


def landscape_tables(landscape: dict[str, Any]) -> dict[str, tuple[list[str], list[list[str]]]]:
    """En-têtes et lignes de chaque tableau, communs au Markdown, au HTML et au Word."""
    s = landscape["summary"]
    tables: dict[str, tuple[list[str], list[list[str]]]] = {}
    tables["summary"] = (
        ["Indicateur", "Valeur"],
        [
            ["Dépôts analysés", str(s["repositories"])],
            ["Dépôts avec Kafka", str(s["repositories_with_kafka"])],
            ["Applications Kafka", str(s["applications"])],
            ["Topics nommés", str(s["topics"])],
            ["Groupes de consommateurs", str(s["consumer_groups"])],
            ["Appels non résolus", str(s["unresolved"])],
            ["Constats (élevée / moyenne / info)",
             f"{s['findings']['élevée']} / {s['findings']['moyenne']} / {s['findings']['info']}"],
            ["Constats de paramétrage (élevée / moyenne / info)",
             " / ".join(str((landscape.get("client_settings") or {}).get("summary", {}).get(k, 0)) for k in SEVERITY_ORDER)],
        ],
    )
    raw_findings = landscape["findings"]
    config_only = [f for f in raw_findings if f.get("code") == "KL-CONFIG-ONLY"]
    if len(config_only) > 5:
        topic_repos = {t["name"]: ", ".join(t.get("repositories") or []) or "—" for t in landscape.get("topics", [])}
        finding_rows = [
            [f["severity"], f["code"], f["subject"], f["message"]]
            for f in raw_findings
            if f.get("code") != "KL-CONFIG-ONLY"
        ]
        by_repo: dict[str, list[str]] = {}
        for f in config_only:
            r_lbl = topic_repos.get(f["subject"], "—")
            by_repo.setdefault(r_lbl, []).append(f["subject"])
        for r_lbl, subjects in sorted(by_repo.items()):
            sample = ", ".join(subjects[:3]) + (f", … (+{len(subjects) - 3})" if len(subjects) > 3 else "")
            finding_rows.append(
                [
                    "info",
                    "KL-CONFIG-ONLY",
                    f"{len(subjects)} topic(s) ({r_lbl})",
                    f"Noms présents dans la configuration seulement ({sample}) : aucun envoi ni lecture relié dans le code (détail dans le JSON).",
                ]
            )
    else:
        # Le même constat sur dix topics est une ligne, pas dix.
        alike: dict[tuple[str, str, str], list[str]] = {}
        for f in raw_findings:
            alike.setdefault((f["severity"], f["code"], f["message"]), []).append(str(f["subject"]))
        finding_rows = [[sev, code, ", ".join(dict.fromkeys(subjects)), message] for (sev, code, message), subjects in alike.items()]
    tables["findings"] = (
        ["Gravité", "Code", "Sujet", "Constat"],
        finding_rows,
    )
    tables["topics"] = (
        ["Topic", "Producteurs", "Consommateurs [groupes]", "Dépôts", "Statut"],
        [
            [t["name"], _apps(t["producers"]), _apps(t["consumers"], with_groups=True),
             ", ".join(t["repositories"]) or "—",
             t["status"] + (" · inter-dépôts" if t["cross_repository"] else "")]
            for t in landscape["topics"]
        ],
    )
    tables["groups"] = (
        ["Groupe", "Applications", "Topics lus", "Partagé"],
        [
            [g["group"], ", ".join(a["application"] for a in g["applications"]),
             ", ".join(sorted({t for a in g["applications"] for t in a["topics"]})) or "aucun topic relié",
             "oui" if g.get("shared") else "non"]
            for g in landscape["consumer_groups"]
        ],
    )
    tables["applications"] = (
        ["Dépôt", "Application", "Composant", "Produit", "Consomme", "Groupes", "Non résolus"],
        [
            [a["repository"], a["service"], a["component_id"] or "—", ", ".join(a["produces"]) or "—",
             ", ".join(a["consumes"]) or "—", ", ".join(a["groups"]) or "—", str(a["unresolved"])]
            for a in landscape["applications"]
        ],
    )
    settings = landscape.get("client_settings") or {"clients": [], "findings": []}
    tables["client_settings"] = (SETTINGS_HEADERS, settings_rows(settings["clients"], "\n"))
    tables["client_review"] = (REVIEW_HEADERS, review_rows(settings["findings"]))
    tables["repositories"] = (
        ["Dépôt", "Kafka", "Applications", "Topics", "Non résolus", "Couverture"],
        [
            [r["name"], "oui" if r["has_kafka"] else "non", str(r["services"]), str(r["topics"]),
             str(r["unresolved"]),
             "complète" if r["complete"] else "partielle : " + " ; ".join(r["reasons"])]
            for r in landscape["repositories"]
        ],
    )
    tables["unresolved"] = (
        ["Dépôt", "Application", "Rôle", "Site", "Appel", "Raison"],
        [
            [u["repository"], u["application"], u["role"], f"{u['path']}:{u['line']}", str(u.get("call", "")),
             u["reason"]]
            for u in landscape["unresolved"][:MAX_UNRESOLVED_LISTED]
        ],
    )
    return tables


def _high_count(landscape: dict[str, Any]) -> int:
    """Constats élevés de la vue : ceux des flux et ceux du paramétrage."""
    settings = (landscape.get("client_settings") or {}).get("summary", {})
    return int(landscape["summary"]["findings"]["élevée"]) + int(settings.get("élevée", 0))


def _section_intro(landscape: dict[str, Any], key: str) -> str:
    settings = landscape.get("client_settings") or {}
    return settings_sentence(settings) if key == "client_settings" and settings.get("clients") else ""


SECTIONS = (
    ("summary", "Synthèse", None),
    ("findings", "Points d'attention", "Aucun constat."),
    ("topics", "Matrice des topics", "Aucun topic nommé dans les dépôts lus."),
    ("groups", "Groupes de consommateurs", "Aucun groupe lu."),
    ("applications", "Applications", "Aucune application Kafka lue."),
    ("client_settings", SETTINGS_TITLE, "Aucun client Kafka lu."),
    ("client_review", REVIEW_TITLE, "Aucun constat sur les réglages lus."),
    ("repositories", "Dépôts analysés", None),
    ("unresolved", "Appels non résolus", "Aucun : chaque appel Kafka lu a un nom de topic et de groupe."),
)

LIMITS = [
    "Topics rapprochés par nom exact : un nom paramétré par environnement (${env}.orders) reste distinct.",
    "Java : KafkaTemplate, ProducerRecord, @KafkaListener (méthode ou classe), @SendTo, subscribe/assign, Kafka Streams, "
    "Spring Cloud Stream (StreamBridge compris), Micronaut (@Topic), Quarkus (@Incoming, @Outgoing, @Channel), conteneurs déclarés en code (new ContainerProperties, fabrique.createContainer) "
    "avec le setGroupId de leur méthode.",
    "C# (Confluent.Kafka, MassTransit, KafkaFlow) : Produce/Subscribe, GroupId, topics déclarés ; IOptions<T> / IOptionsMonitor<T> relié à "
    "appsettings*.json quand la section de T est liée en code (Configure<T>(GetSection(…)), "
    "AddOptions<T>().Bind(…), BindConfiguration, GetSection(…).Get<T>()). Une section liée hors du dépôt, "
    "par réflexion ou options nommées (Get(\"nom\")) reste non résolue, avec la raison.",
    "Non couverts : valeurs injectées seulement à l'exécution (variables d'environnement, Helm, Vault), "
    "topics construits par concaténation, clients Kafka maison qui enveloppent le producteur, "
    "code Kotlin, Go et Scala, FastStream et Faust en Python.",
    "Quand une valeur existe dans la configuration commune, celle d'un profil (application-dev.yml, appsettings.Development.json) est ignorée.",
    "Paramétrage des clients : lu dans la configuration et le code (Spring, Spring Cloud Stream, Quarkus, client Java, "
    "Confluent .NET, Python, KafkaJS). Non lus : variables SPRING_KAFKA_* des manifestes, serveur de configuration, "
    "NestJS, node-rdkafka, Go.",
]


def _md_cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def render_landscape_markdown(landscape: dict[str, Any]) -> str:
    tables = landscape_tables(landscape)
    lines = ["# Vue transverse Kafka — producteurs, consommateurs et topics", ""]
    lines.append(f"> {landscape['coverage']['note']}")
    lines.append("")
    for key, title, empty in SECTIONS:
        headers, rows = tables[key]
        lines.append(f"## {title}")
        lines.append("")
        if intro := _section_intro(landscape, key):
            lines.extend([intro, ""])
        if key == "unresolved" and len(landscape["unresolved"]) > MAX_UNRESOLVED_LISTED:
            lines.append(f"{MAX_UNRESOLVED_LISTED} premiers sur {len(landscape['unresolved'])} (liste complète dans le JSON).")
            lines.append("")
        if not rows and empty:
            lines.append(empty)
            lines.append("")
            continue
        lines.append("| " + " | ".join(headers) + " |")
        lines.append("|" + "---|" * len(headers))
        lines.extend("| " + " | ".join(_md_cell(c.replace("\n", " ; ")) for c in r) + " |" for r in rows)
        lines.append("")
        if key == "topics" and landscape["topics"]:
            lines.append("```mermaid")
            lines.append(landscape["mermaid"].rstrip())
            lines.append("```")
            lines.append("")
    lines.append("## Périmètre de lecture")
    lines.append("")
    lines.extend(f"- {item}" for item in LIMITS)
    lines.append("")
    return "\n".join(lines)


HTML_SCRIPT = """
(function(){
var topo=window.__KAFKA_TOPOLOGY__||{nodes:[],edges:[]};
var traces=window.__KAFKA_TRACES__||{};
var MAX_NODES=90,BOX_W=236,GAP=100,PAD=14,LINE=15;
var ROLE_FR={dlt_dlq:"file d'erreurs",retry:'nouvel essai',streams_internal:'interne à Kafka Streams'};
var zoom=1,selectedId=null,traceNodes=new Set(),traceEdges=new Set();
var svg=document.getElementById('topo-svg');
var pen=document.createElement('canvas').getContext('2d');
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return '&#'+c.charCodeAt(0)+';';});}
function hideInternal(){var c=document.getElementById('hide-internal');return Boolean(c&&c.checked);}
function el(tag,attrs,parent,text){
var e=document.createElementNS(svg.namespaceURI,tag);
Object.keys(attrs).forEach(function(k){e.setAttribute(k,attrs[k]);});
if(text!=null)e.textContent=text;
parent.appendChild(e);return e;
}
// Un nom passe à la ligne entre ses mots ; il n'est jamais coupé par des points de suspension.
function wrap(text,font){
pen.font=font+' Inter, sans-serif';
var out=[],cur='',max=BOX_W-20;
(text.match(/[^\\s._\\/-]+[\\s._\\/-]*|[\\s._\\/-]+/g)||[]).forEach(function(part){
if(cur&&pen.measureText((cur+part).trim()).width>max){out.push(cur);cur='';}
while(pen.measureText(part.trim()).width>max&&part.length>4){
var n=part.length;while(n>4&&pen.measureText(part.slice(0,n)).width>max)n--;
out.push(part.slice(0,n));part=part.slice(n);}
cur+=part;});
if(cur.trim())out.push(cur);
return out;
}
function groupOwners(){
var names={},out={};topo.nodes.forEach(function(n){names[n.id]=n.name;});
topo.edges.forEach(function(e){if(e.type==='DEPLOYS')(out[e.target]=out[e.target]||[]).push(names[e.source]||e.source);});
return out;
}
var owners=groupOwners();
function kind(n){return n.type==='TOPIC'?'topic':(n.id.indexOf('group:')===0?'group':'app');}
function subtitle(n){
if(n.type==='TOPIC')return [ROLE_FR[n.role]].concat((n.message_types||[]).slice(0,2)).filter(Boolean).join(' · ');
if(kind(n)==='group')return 'groupe de '+(owners[n.id]||['?']).join(', ');
return n.type==='STREAMS_APP'?'application Kafka Streams':'';
}
function columns(nodes,edges){
var cols=[[],[],[]],near={},row={};
nodes.forEach(function(n){cols[{app:0,topic:1,group:2}[kind(n)]].push(n);near[n.id]=[];});
edges.forEach(function(e){near[e.source].push(e.target);near[e.target].push(e.source);});
function number(col){col.forEach(function(n,i){row[n.id]=(i+.5)/col.length;});}
cols.forEach(number);
// Chaque colonne se range selon ses voisins : moins de traits croisés. Un nœud sans lien va en bas.
[1,2,1,0,1,2].forEach(function(c){
var key={};cols[c].forEach(function(n){var v=near[n.id];
key[n.id]=v.length?v.reduce(function(s,i){return s+row[i];},0)/v.length:9;});
cols[c].sort(function(a,b){return key[a.id]-key[b.id]||(a.name<b.name?-1:1);});number(cols[c]);});
return cols;
}
function renderSvg(){
if(!svg)return;
var visible=topo.nodes.filter(function(n){return !(hideInternal()&&n.type==='TOPIC'&&n.is_internal);});
var nodes=visible.slice(0,MAX_NODES),ids=new Set(nodes.map(function(n){return n.id;}));
var edges=topo.edges.filter(function(e){return e.type!=='DEPLOYS'&&ids.has(e.source)&&ids.has(e.target);});
document.getElementById('topo-note').textContent=visible.length>nodes.length?nodes.length+' éléments dessinés sur '+visible.length+' : les autres sont dans les tableaux.':'';
var pos={},H=0;
var cols=columns(nodes,edges).map(function(col,c){
var y=34;
col.forEach(function(n){
var name=wrap(n.name,'600 12px'),sub=subtitle(n)?wrap(subtitle(n),'400 11px'):[];
var h=(name.length+sub.length)*LINE+13;
pos[n.id]={x:PAD+c*(BOX_W+GAP),y:y,h:h,name:name,sub:sub};y+=h+12;});
H=Math.max(H,y);return {nodes:col,height:y};});
cols.forEach(function(c){c.nodes.forEach(function(n){pos[n.id].y+=Math.min(90,(H-c.height)/2);});});
var W=2*PAD+3*BOX_W+2*GAP,base=Math.min(1150,Math.max(760,svg.parentNode.clientWidth-2));
svg.setAttribute('viewBox','0 0 '+W+' '+H);
svg.style.width=(base*zoom)+'px';svg.style.height=(base*zoom*H/W)+'px';
svg.innerHTML='<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerUnits="userSpaceOnUse" markerWidth="8" markerHeight="8" orient="auto"><path d="M0 1L10 5L0 9z"/></marker></defs>';
var lit=new Set(traceNodes);
if(selectedId&&pos[selectedId]){lit=new Set([selectedId]);topo.edges.forEach(function(e){if(e.source===selectedId)lit.add(e.target);if(e.target===selectedId)lit.add(e.source);});}
svg.classList.toggle('pick',lit.size>0);
['Applications','Topics','Groupes de consommateurs'].forEach(function(t,c){if(cols[c].nodes.length)el('text',{x:PAD+c*(BOX_W+GAP)+BOX_W/2,y:20,'text-anchor':'middle','class':'col'},svg,t);});
edges.forEach(function(e){
var a=pos[e.source],b=pos[e.target],right=b.x>=a.x;
var x1=a.x+(right?BOX_W:0),y1=a.y+a.h/2,x2=b.x+(right?0:BOX_W),y2=b.y+b.h/2,mx=(x1+x2)/2;
var on=selectedId?(e.source===selectedId||e.target===selectedId):traceEdges.has(e.source+'->'+e.target);
el('path',{d:'M'+x1+' '+y1+'C'+mx+' '+y1+' '+mx+' '+y2+' '+x2+' '+y2,'marker-end':'url(#arr)',
'class':'edge'+(on?' on':'')+(e.qualification==='OBSERVED'?' observed':'')+(e.type==='CONFIGURES'?' configures':'')},svg);});
nodes.forEach(function(n){
var p=pos[n.id];
var g=el('g',{'class':'node k-'+kind(n)+(lit.has(n.id)?' on':''),tabindex:0,role:'button','aria-pressed':String(selectedId===n.id),'data-id':n.id},svg);
el('title',{},g,[n.name,subtitle(n)].filter(Boolean).join(' — '));
el('rect',{x:p.x,y:p.y,width:BOX_W,height:p.h,rx:5},g);
p.name.concat(p.sub).forEach(function(s,i){
el('text',{x:p.x+BOX_W/2,y:p.y+17+i*LINE,'text-anchor':'middle','class':i<p.name.length?'name':'sub'},g,s.trim());});
function pick(){selectedId=selectedId===n.id?null:n.id;showInspector(selectedId?n:null);renderSvg();
var again=Array.from(svg.querySelectorAll('.node')).find(function(x){return x.getAttribute('data-id')===n.id;});if(again)again.focus();}
g.addEventListener('click',pick);
g.addEventListener('keydown',function(ev){if(ev.key==='Enter'||ev.key===' '){ev.preventDefault();pick();}});
});
}
var box=document.getElementById('node-inspector'),intro=box?box.innerHTML:'';
function showInspector(n){
if(!box)return;
if(!n){box.innerHTML=intro;return;}
var lines=['<h3>'+esc(n.name)+'</h3>'];
function add(label,value){if(value&&value.length)lines.push('<div><strong>'+label+' :</strong> '+esc(Array.isArray(value)?value.join(', '):value)+'</div>');}
add('Type',{app:n.type==='STREAMS_APP'?'application Kafka Streams':'application',topic:'topic',group:'groupe de consommateurs'}[kind(n)]);
add('Rôle',ROLE_FR[n.role]);add('Applications',owners[n.id]);add('Dépôt',n.repository);add('Messages',n.message_types);add('Sérialiseurs',n.serializers);
if(n.runtime)add('Sur le cluster',(n.runtime.partitions||'?')+' partitions, '+(n.runtime.message_count||'?')+' messages');
box.innerHTML=lines.join('');
}
function on(id,type,fn){var e=document.getElementById(id);if(e)e.addEventListener(type,fn);}
on('zoom-in','click',function(){zoom=Math.min(2,zoom+0.2);renderSvg();});
on('zoom-out','click',function(){zoom=Math.max(0.5,zoom-0.2);renderSvg();});
on('zoom-reset','click',function(){zoom=1;selectedId=null;showInspector(null);renderSvg();});
document.querySelectorAll('input.filter').forEach(function(inp){inp.addEventListener('input',function(){
var q=inp.value.toLowerCase();
document.querySelectorAll('#'+inp.dataset.table+' tbody tr').forEach(function(tr){
var match=tr.textContent.toLowerCase().indexOf(q)>=0;
var hiddenInt=hideInternal()&&tr.dataset.internal==='true';
tr.style.display=(match&&!hiddenInt)?'':'none';});});});
on('hide-internal','change',function(){
var hide=hideInternal();
document.querySelectorAll('#t-topics tbody tr').forEach(function(tr){
if(tr.dataset.internal==='true'){tr.style.display=hide?'none':'';}});
renderSvg();});
var traceSel=document.getElementById('trace-topic-select');
var traceBox=document.getElementById('trace-result');
if(traceSel&&traceBox){
traceSel.addEventListener('change',function(){
traceNodes.clear();traceEdges.clear();selectedId=null;showInspector(null);
var t=traceSel.value;if(!t||!traces[t]){traceBox.style.display='none';traceBox.innerHTML='';renderSvg();return;}
var tr=traces[t];
var h='<strong>Trace bout-en-bout : '+esc(t)+'</strong> — '+tr.paths_count+' chemin(s), destinations finales : '+esc(tr.final_destinations.join(', ')||'—');
if(tr.has_cycles){h+=' <span class="badge badge-retry">cycle détecté</span>';}
tr.paths.slice(0,25).forEach(function(p){
var prevId=null;
var chain=p.hops.map(function(hop){
var nid=(hop.kind==='topic'?'topic:':'app:')+hop.name;traceNodes.add(nid);
if(prevId)traceEdges.add(prevId+'->'+nid);
// La lecture passe par le groupe : c'est lui que la carte relie au topic.
(hop.groups||[]).forEach(function(g){traceNodes.add('group:'+g);if(prevId)traceEdges.add(prevId+'->group:'+g);});
prevId=nid;
var qBadge=hop.link_qualification==='OBSERVED'?' <span class="badge">confirmé par le cluster</span>':'';
return (hop.kind==='topic'?'['+esc(hop.name)+']':esc(hop.name)+(hop.groups&&hop.groups.length?' ('+esc(hop.groups.join(', '))+')':''))+qBadge;
}).join(' → ');
h+='<div class="trace-path">'+chain+(p.cycle_detected?' ↺':'')+'</div>';});
traceBox.innerHTML=h;traceBox.style.display='block';renderSvg();});}
renderSvg();
if(document.fonts&&document.fonts.ready)document.fonts.ready.then(renderSvg);
window.addEventListener('resize',renderSvg);
})();
"""


def _map_key(topology: dict[str, Any]) -> str:
    """Légende limitée à ce que la carte dessine."""
    edges = [e for e in topology["edges"] if e["type"] != "DEPLOYS"]
    types = {n["type"] for n in topology["nodes"]}
    items = [f'<span><i class="k-{kind}"></i>{label}</span>' for kind, label, present in (
        ("app", "Application", types & {"APPLICATION", "STREAMS_APP"}), ("topic", "Topic", "TOPIC" in types),
        ("group", "Groupe de consommateurs", "CONSUMER_GROUP" in types)) if present]
    items += [f'<span><u class="{css}"></u>{label}</span>' for css, label, present in (
        ("", "Envoi ou lecture, lu dans le code", any(e["type"] != "CONFIGURES" and e["qualification"] != "OBSERVED" for e in edges)),
        ("observed", "Confirmé par le cluster", any(e["qualification"] == "OBSERVED" for e in edges)),
        ("configures", "Configure le topic, sans envoi ni lecture lus", any(e["type"] == "CONFIGURES" for e in edges))) if present]
    return f'<div class="key">{"".join(items)}</div>'


def render_landscape_html(landscape: dict[str, Any]) -> str:
    """Une page autonome (aucune ressource externe), avec graphe SVG interactif et trace bout-en-bout."""
    esc = html.escape
    tables = landscape_tables(landscape)
    s = landscape["summary"]
    topics_by_name = {t["name"]: t for t in landscape.get("topics", [])}
    traces_index = {
        t["name"]: trace_landscape_topic(landscape, t["name"])
        for t in landscape.get("topics", [])[:80]
        if t.get("producers") or t.get("consumers")
    }
    traces_json = json.dumps(traces_index, ensure_ascii=False).replace("</", "<\\/")
    topology = landscape.get("topology_graph") or build_landscape_topology_graph(landscape)
    topo_json = json.dumps(topology, ensure_ascii=False).replace("</", "<\\/")
    parts = [
        "<!DOCTYPE html><html lang=\"fr\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">",
        "<title>Vue transverse Kafka</title>",
        f"<style>{HTML_STYLE}{map_style()}</style></head><body>{DARK_BUTTON}",
        "<h1>Vue transverse Kafka — producteurs, consommateurs et topics</h1>",
        f"<div class=\"note\">{esc(landscape['coverage']['note'])}</div>",
        "<div class=\"kpis\">",
    ]
    for value, label in (
        (s["repositories"], "dépôts"), (s["repositories_with_kafka"], "avec Kafka"), (s["applications"], "applications"),
        (s["topics"], "topics"), (s["consumer_groups"], "groupes"), (s["unresolved"], "non résolus"),
        (_high_count(landscape), "constats élevés"),
    ):
        parts.append(f"<div class=\"kpi\"><b>{value}</b>{esc(label)}</div>")
    parts.append("</div>")
    opts = "".join(f"<option value=\"{esc(name)}\">{esc(name)}</option>" for name in sorted(traces_index))
    parts.append(
        "<div class=\"toolbar\">"
        "<label><input type=\"checkbox\" id=\"hide-internal\"> Masquer topics techniques (retry / DLT / Streams)</label>"
        f"<label>Tracer un topic bout-en-bout : <select id=\"trace-topic-select\"><option value=\"\">— Choisir un topic —</option>{opts}</select></label>"
        "<span><button type=\"button\" id=\"zoom-in\">Zoom +</button> <button type=\"button\" id=\"zoom-out\">Zoom −</button> <button type=\"button\" id=\"zoom-reset\">Réinitialiser</button></span>"
        "</div><div id=\"trace-result\" class=\"trace-box\"></div>"
        "<div class=\"graph-wrap\"><div class=\"svg-stage\"><svg id=\"topo-svg\"></svg></div>"
        "<div id=\"node-inspector\" class=\"inspector\"><h3>Détail</h3><p>Choisissez un élément de la carte : ses liens ressortent et son détail s'affiche ici.</p></div></div>"
        + _map_key(topology)
        + "<p class=\"sev-info\" id=\"topo-note\" role=\"status\"></p>"
    )
    for key, title, empty in SECTIONS[1:]:
        headers, rows = tables[key]
        parts.append(f"<h2>{esc(title)}</h2>")
        if intro := _section_intro(landscape, key):
            parts.append(f"<p>{esc(intro)}</p>")
        if not rows and empty:
            parts.append(f"<p>{esc(empty)}</p>")
            continue
        if len(rows) > 8:
            parts.append(f"<input class=\"filter\" data-table=\"t-{key}\" placeholder=\"Filtrer…\">")
        parts.append(f"<table id=\"t-{key}\"><thead><tr>" + "".join(f"<th>{esc(h)}</th>" for h in headers)
                     + "</tr></thead><tbody>")
        for r in rows:
            tr_attr = ""
            badge_html = ""
            if key == "topics" and r:
                t_meta = topics_by_name.get(r[0], {})
                if t_meta.get("is_internal"):
                    tr_attr = " data-internal=\"true\""
                    role = str(t_meta.get("role") or "")
                    badge_html = f"<span class=\"badge badge-{esc(role)}\">{esc(topic_role_label({'role': role}))}</span>"
            cells = []
            for i, c in enumerate(r):
                cls = f" class=\"sev-{esc(c)}\"" if key in ("findings", "client_review") and i == 0 else ""
                extra = badge_html if (key == "topics" and i == 0) else ""
                cells.append(f"<td{cls}>{esc(str(c))}{extra}</td>")
            parts.append(f"<tr{tr_attr}>" + "".join(cells) + "</tr>")
        parts.append("</tbody></table>")
    orphans = landscape.get("orphans") or {}
    if orphans.get("count"):
        parts.append(f"<h2>Orphelins détectés ({orphans['count']})</h2><ul>")
        for item in orphans.get("items", []):
            parts.append(f"<li><code>{esc(item['name'])}</code> ({esc(item['reason'])}) — {esc(item['description'])}</li>")
        parts.append("</ul>")
    parts.append("<h2>Périmètre de lecture</h2><ul>" + "".join(f"<li>{esc(i)}</li>" for i in LIMITS) + "</ul>")
    parts.append(f"<script>window.__KAFKA_TOPOLOGY__={topo_json};window.__KAFKA_TRACES__={traces_json};{DARK_JS}{HTML_SCRIPT}</script></body></html>")
    return "\n".join(parts)


def _add_landscape_figures(doc: Any, landscape: dict[str, Any], figures_dir: Path) -> None:
    """Graphe producteurs → topics → consommateurs, en autant de figures qu'il faut pour rester lisible."""
    from myarchitec.daa.figures import DiagramEdge, DiagramNode, render_split
    from myarchitec.report_mcp.docx_theme import add_figures

    topics, config_only = _drawable_topics(landscape)
    shown = topics[:MAX_MERMAID_TOPICS]
    nodes: dict[str, DiagramNode] = {}
    edges: list[DiagramEdge] = []
    for t in shown:
        tid = f"t:{t['name']}"
        nodes[tid] = DiagramNode(tid, t["name"], topic_role_label(t), "topic")
        for m in t["configured_by"] if config_only else t["producers"]:
            pid = f"p:{m['application']}"
            nodes[pid] = DiagramNode(pid, m["application"], "", "app")
            edges.append(DiagramEdge(pid, tid, dashed=config_only, group=tid))
        for m in [] if config_only else t["consumers"]:
            label = ", ".join(m.get("groups") or [])
            cid = f"c:{m['application']}|{label}"
            nodes[cid] = DiagramNode(cid, m["application"], f"groupe : {label}" if label else "Kafka Streams" if m.get("streams") else "groupe non lu", "app")
            edges.append(DiagramEdge(tid, cid, group=tid))
    legend = "En bleu les applications, en ambre les topics. " + (
        "Pointillé : l'application configure le topic, aucun envoi ni lecture n'a été lu." if config_only else
        "Une flèche va du producteur vers le topic, puis du topic vers chaque consommateur ; une application qui fait les deux figure des deux côtés.")
    if len(topics) > len(shown):
        legend += f" {len(topics) - len(shown)} topic(s) au-delà de {MAX_MERMAID_TOPICS} ne sont pas dessinés : ils sont dans la matrice."
    add_figures(doc, render_split(list(nodes.values()), edges, figures_dir, "kafka-landscape"),
                "Producteurs, topics et consommateurs Kafka", legend)


def render_landscape_docx(landscape: dict[str, Any], path: str | Path) -> Path:
    from docx import Document
    from docx.shared import Cm

    from myarchitec.report_mcp.docx_theme import add_callout_box, add_kpi_cards, add_styled_table, ensure_a4_section

    doc = Document()
    ensure_a4_section(doc.sections[0], landscape=True)
    doc.sections[0].left_margin = doc.sections[0].right_margin = Cm(1.8)
    doc.add_heading("Vue transverse Kafka — producteurs, consommateurs et topics", level=0)
    add_callout_box(doc, "Lecture statique", landscape["coverage"]["note"])
    s = landscape["summary"]
    navy = PRIMARY.lstrip("#")
    add_kpi_cards(doc, [
        (str(s["repositories"]), "Dépôts", navy),
        (str(s["applications"]), "Applications", navy),
        (str(s["topics"]), "Topics", navy),
        (str(s["consumer_groups"]), "Groupes", navy),
        (str(_high_count(landscape)), "Constats élevés", RED.lstrip("#") if _high_count(landscape) else navy),
    ])
    tables = landscape_tables(landscape)
    for key, title, empty in SECTIONS:
        headers, rows = tables[key]
        doc.add_heading(title, level=1)
        if intro := _section_intro(landscape, key):
            doc.add_paragraph(intro)
        if not rows and empty:
            doc.add_paragraph(empty)
            continue
        if key == "topics":
            _add_landscape_figures(doc, landscape, Path(path).parent / "figures")
        add_styled_table(doc, headers, rows, landscape=True, rich_inline=False)
    doc.add_heading("Périmètre de lecture", level=1)
    for item in LIMITS:
        doc.add_paragraph(item, style="List Bullet")
    target = Path(path)
    doc.save(str(target))
    return target


# --- Mermaid -----------------------------------------------------------------------------------


def _mid(prefix: str, value: str) -> str:
    return prefix + "_" + "".join(c if c.isalnum() else "_" for c in value)


def _drawable_topics(landscape: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    """Topics à dessiner, et vrai s'il n'y a que des topics configurés."""
    topics = [t for t in landscape["topics"] if t["producers"] or t["consumers"]]
    config_fallback = False
    if not topics:
        topics = [t for t in landscape["topics"] if t.get("configured_by")]
        config_fallback = bool(topics)
    # Les topics inter-dépôts d'abord : ce sont eux que cette vue existe pour montrer.
    topics.sort(key=lambda t: (not t["cross_repository"], t["name"]))
    return topics, config_fallback


def render_landscape_mermaid(landscape: dict[str, Any]) -> str:
    """Applications regroupées par dépôt → topics → applications ; borné à ``MAX_MERMAID_TOPICS`` topics."""
    topics, config_fallback = _drawable_topics(landscape)
    shown = topics[:MAX_MERMAID_TOPICS]
    lines = ["flowchart LR"]
    if len(topics) > len(shown):
        lines.append(f"  %% {len(topics) - len(shown)} topic(s) au-delà de {MAX_MERMAID_TOPICS} non dessinés (voir la matrice)")
    apps: dict[str, dict[str, str]] = {}
    for t in shown:
        members = (t.get("configured_by") or []) if config_fallback else (t["producers"] + t["consumers"])
        for m in members:
            apps.setdefault(m["repository"], {})[m["application"]] = m["service"]
    for repo, members in sorted(apps.items()):
        lines.append(f"  subgraph {_mid('r', repo)}[\"{repo}\"]")
        for app, service in sorted(members.items()):
            lines.append(f"    {_mid('a', app)}[\"{service}\"]")
        lines.append("  end")
    for t in shown:
        tid = _mid("t", t["name"])
        lines.append(f"  {tid}[[\"{t['name']}\"]]")
        if config_fallback:
            for cfg in t.get("configured_by", []):
                lines.append(f"  {_mid('a', cfg['application'])} -.->|configure| {tid}")
        else:
            for p in t["producers"]:
                lines.append(f"  {_mid('a', p['application'])} --> {tid}")
            for c in t["consumers"]:
                label = ", ".join(c.get("groups", []))
                arrow = f" -->|{label}| " if label else " --> "
                lines.append(f"  {tid}{arrow}{_mid('a', c['application'])}")
    return "\n".join(lines) + "\n"


__all__ = [
    "build_kafka_landscape",
    "build_landscape_topology_graph",
    "discover_repositories",
    "enrich_landscape_with_cluster",
    "extract_kafka_landscape",
    "render_landscape_docx",
    "render_landscape_dot",
    "render_landscape_html",
    "render_landscape_markdown",
    "render_landscape_mermaid",
    "trace_landscape_topic",
    "write_landscape",
]
