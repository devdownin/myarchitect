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
from myarchitec.common.workspace import is_git_remote_url, prepare_output_dir

from .kafka_flow import classify_topic_role, extract_kafka_flow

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
    "go.mod",
    "catalog-info.yaml",
)


def _is_project_root(d: Path) -> bool:
    if any((d / m).is_file() for m in _PROJECT_ROOT_MARKERS):
        return True
    try:
        return any(d.glob("*.sln"))
    except OSError:
        return False


def discover_repositories(root: str | Path, max_depth: int = MAX_DEPTH) -> list[Path]:
    """Les dépôts sous ``root`` : chaque dossier qui porte un ``.git``, sans descendre dedans.

    ``root`` lui-même s'il est un dépôt. Sans aucun ``.git`` (copies exportées), recherche les
    racines de projets (manifeste build / `.sln`) jusqu'à ``max_depth`` ; à défaut, chaque
    sous-dossier direct — et ``root`` seul s'il n'en a pas.
    """
    base = Path(root)
    if not base.is_dir():
        raise AuditError(ErrorCode.REPO_INACCESSIBLE, f"Dossier introuvable : {base}")
    if _is_repo(base):
        return [base]
    found: list[Path] = []

    def walk(d: Path, depth: int) -> None:
        try:
            children = sorted(p for p in d.iterdir() if p.is_dir())
        except OSError:
            return
        for child in children:
            if child.name.startswith(".") or child.name in SKIP_DIRS:
                continue
            if _is_repo(child):
                found.append(child)
            elif depth < max_depth:
                walk(child, depth + 1)

    walk(base, 1)
    if found:
        return found

    # Copies exportées sans `.git` : découvrir les projets imbriqués (ex. Domaine/Sous-domaine/Projet)
    projects: list[Path] = []

    def walk_projects(d: Path, depth: int) -> None:
        try:
            children = sorted(p for p in d.iterdir() if p.is_dir())
        except OSError:
            return
        for child in children:
            if child.name.startswith(".") or child.name in SKIP_DIRS:
                continue
            if _is_project_root(child):
                projects.append(child)
            elif depth < max_depth:
                walk_projects(child, depth + 1)

    walk_projects(base, 1)
    if projects:
        return projects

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
        for s in graph.get("services", []):
            key = _app_key(repo, s["name"])
            if not (s.get("produces") or s.get("consumes") or s.get("configures") or s.get("consumer_groups")):
                continue
            applications[key] = {
                "application": key,
                "repository": repo,
                "service": s["name"],
                "component_id": _component(s.get("identity")),
                "produces": list(s.get("produces", [])),
                "consumes": list(s.get("consumes", [])),
                "configures": list(s.get("configures", [])),
                "groups": [g["group"] for g in s.get("consumer_groups", [])],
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
        "findings": findings,
        "orphans": orphans,
        "unresolved": unresolved,
        "coverage": {
            "complete": not partial,
            "partial_repositories": partial,
            "note": STATIC_NOTE,
        },
    }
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
    return {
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
        no_group = [c["application"] for c in t["consumers"] if not c.get("groups")]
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
    out.sort(key=lambda f: (SEVERITY_ORDER[f["severity"]], f["code"], f["subject"]))
    return out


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

    paths: list[dict[str, Any]] = []
    impacted_apps: set[str] = set()
    impacted_topics: set[str] = {topic_name}

    def _dfs(
        kind: str,
        name: str,
        hops: list[dict[str, Any]],
        visited: set[tuple[str, str]],
        depth: int,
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
                _dfs("app", app_name, hops, visited, depth + 1)
                hops.pop()
                visited.remove(key)
            if not progressed:
                paths.append({"hops": list(hops), "destination": name, "length": len(hops), "cycle_detected": saw_cycle})
        else:
            next_topics = produces_by_app.get(name, [])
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
                })
                _dfs("topic", nxt, hops, visited, depth + 1)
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
    lines = [
        "digraph kafka_landscape {",
        "  rankdir=LR;",
        '  node [fontname="Helvetica", fontsize=10];',
        '  edge [fontname="Helvetica", fontsize=9];',
    ]
    apps_by_repo: dict[str, dict[str, str]] = {}
    for t in topics:
        for m in t["producers"] + t["consumers"]:
            apps_by_repo.setdefault(m["repository"], {})[m["application"]] = m["service"]
    for idx, (repo, members) in enumerate(sorted(apps_by_repo.items())):
        lines.append(f'  subgraph cluster_{idx} {{')
        lines.append(f'    label="{repo}"; style=rounded; color="#CBD5E1";')
        for app, svc in sorted(members.items()):
            lines.append(f'    {_mid("a", app)} [label="{svc}", shape=box, style="filled,rounded", fillcolor="#EEF2FF", color="#4338CA"];')
        lines.append("  }")
    for t in topics:
        tid = _mid("t", t["name"])
        role = t.get("role", classify_topic_role(t["name"]))
        style = "filled,dashed" if role != "business" else "filled"
        fill = "#FEE2E2" if role == "dlt_dlq" else ("#FEF3C7" if role == "retry" else "#ECFDF5")
        color = "#B91C1C" if role == "dlt_dlq" else ("#B45309" if role == "retry" else "#047857")
        types = t.get("message_types") or []
        lbl = f"{t['name']}\\n({', '.join(types[:2])})" if types else t["name"]
        lines.append(f'  {tid} [label="{lbl}", shape=hexagon, style="{style}", fillcolor="{fill}", color="{color}"];')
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
        name, n = label, 2
        while name in seen:
            name, n = f"{label} ({n})", n + 1
        seen.add(name)
        try:
            flows.append((name, extract_kafka_flow(src, extra_excludes=extra_excludes)))
        except AuditError as exc:
            errors[name] = exc.message
        except Exception as exc:  # noqa: BLE001 — un dépôt illisible ne doit pas cacher les autres
            errors[name] = f"{type(exc).__name__}: {exc}"
    landscape = build_kafka_landscape(flows, errors)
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
            txt += f" [{', '.join(m['groups'])}]" if m.get("groups") else " [groupe non lu]"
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
        finding_rows = [[f["severity"], f["code"], f["subject"], f["message"]] for f in raw_findings]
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


SECTIONS = (
    ("summary", "Synthèse", None),
    ("findings", "Points d'attention", "Aucun constat."),
    ("topics", "Matrice des topics", "Aucun topic nommé dans les dépôts lus."),
    ("groups", "Groupes de consommateurs", "Aucun groupe lu."),
    ("applications", "Applications", "Aucune application Kafka lue."),
    ("repositories", "Dépôts analysés", None),
    ("unresolved", "Appels non résolus", "Aucun : chaque appel Kafka lu a un nom de topic et de groupe."),
)

LIMITS = [
    "Topics rapprochés par nom exact : un nom paramétré par environnement (${env}.orders) reste distinct.",
    "Java : KafkaTemplate, ProducerRecord, @KafkaListener, @SendTo, subscribe/assign, Kafka Streams, "
    "Spring Cloud Stream, conteneurs déclarés en code (new ContainerProperties, fabrique.createContainer) "
    "avec le setGroupId de leur méthode.",
    "C# (Confluent.Kafka) : Produce/Subscribe, GroupId ; IOptions<T> / IOptionsMonitor<T> relié à "
    "appsettings*.json quand la section de T est liée en code (Configure<T>(GetSection(…)), "
    "AddOptions<T>().Bind(…), BindConfiguration, GetSection(…).Get<T>()). Une section liée hors du dépôt, "
    "par réflexion ou options nommées (Get(\"nom\")) reste non résolue, avec la raison.",
    "Non couverts : valeurs injectées seulement à l'exécution (variables d'environnement, Helm, Vault), "
    "topics construits par concaténation, clients Kafka maison qui enveloppent le producteur.",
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
        if key == "unresolved" and len(landscape["unresolved"]) > MAX_UNRESOLVED_LISTED:
            lines.append(f"{MAX_UNRESOLVED_LISTED} premiers sur {len(landscape['unresolved'])} (liste complète dans le JSON).")
            lines.append("")
        if not rows and empty:
            lines.append(empty)
            lines.append("")
            continue
        lines.append("| " + " | ".join(headers) + " |")
        lines.append("|" + "---|" * len(headers))
        lines.extend("| " + " | ".join(_md_cell(c) for c in r) + " |" for r in rows)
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


HTML_STYLE = """
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:2rem auto;max-width:1400px;color:#0f172a;padding:0 1rem}
h1{font-size:1.6rem;margin-bottom:.3rem}h2{font-size:1.2rem;margin-top:2rem;border-bottom:2px solid #e2e8f0;padding-bottom:.3rem}
.note{background:#eff6ff;border-left:4px solid #2563eb;padding:.6rem 1rem;margin:1rem 0}
.kpis{display:flex;flex-wrap:wrap;gap:.8rem}.kpi{background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:.6rem 1rem;min-width:9rem}
.kpi b{display:block;font-size:1.5rem}
.toolbar{display:flex;flex-wrap:wrap;align-items:center;gap:1rem;background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:.7rem 1rem;margin:1rem 0}
.toolbar select{padding:.35rem .6rem;border:1px solid #cbd5e1;border-radius:6px;max-width:26rem}
.trace-box{background:#f8fafc;border:1px solid #cbd5e1;border-radius:8px;padding:.8rem 1rem;margin:.8rem 0;display:none}
.trace-path{font-family:ui-monospace,Consolas,monospace;font-size:.84rem;background:#fff;border:1px solid #e2e8f0;border-radius:6px;padding:.4rem .6rem;margin:.35rem 0}
.badge{display:inline-block;padding:.1rem .45rem;border-radius:999px;font-size:.75rem;font-weight:600;margin-left:.35rem}
.badge-dlt_dlq{background:#fee2e2;color:#b91c1c}.badge-retry{background:#fef3c7;color:#b45309}.badge-streams_internal{background:#ede9fe;color:#6d28d9}
table{border-collapse:collapse;width:100%;font-size:.88rem}th,td{border:1px solid #e2e8f0;padding:.35rem .5rem;text-align:left;vertical-align:top}
th{background:#f1f5f9;position:sticky;top:0}tr:nth-child(even) td{background:#fafafa}
.sev-élevée{color:#b91c1c;font-weight:600}.sev-moyenne{color:#b45309;font-weight:600}.sev-info{color:#475569}
input.filter{margin:.5rem 0;padding:.4rem .6rem;width:22rem;max-width:100%;border:1px solid #cbd5e1;border-radius:6px}
"""

HTML_SCRIPT = """
document.querySelectorAll('input.filter').forEach(function(inp){inp.addEventListener('input',function(){
var q=inp.value.toLowerCase();var hideInt=document.getElementById('hide-internal')&&document.getElementById('hide-internal').checked;
document.querySelectorAll('#'+inp.dataset.table+' tbody tr').forEach(function(tr){
var match=tr.textContent.toLowerCase().indexOf(q)>=0;
var hiddenInt=hideInt&&tr.dataset.internal==='true';
tr.style.display=(match&&!hiddenInt)?'':'none';});});});
var hideChk=document.getElementById('hide-internal');
if(hideChk){hideChk.addEventListener('change',function(){
var hide=hideChk.checked;
document.querySelectorAll('#t-topics tbody tr').forEach(function(tr){
if(tr.dataset.internal==='true'){tr.style.display=hide?'none':'';}});});}
var traceSel=document.getElementById('trace-topic-select');
var traceBox=document.getElementById('trace-result');
if(traceSel&&traceBox&&window.__KAFKA_TRACES__){
traceSel.addEventListener('change',function(){
var t=traceSel.value;if(!t||!window.__KAFKA_TRACES__[t]){traceBox.style.display='none';traceBox.innerHTML='';return;}
var tr=window.__KAFKA_TRACES__[t];
var h='<strong>Trace bout-en-bout : '+t+'</strong> — '+tr.paths_count+' chemin(s), destinations finales : '+(tr.final_destinations.join(', ')||'—');
if(tr.has_cycles){h+=' <span class="badge badge-retry">cycle détecté</span>';}
tr.paths.slice(0,25).forEach(function(p){
var chain=p.hops.map(function(hop){return hop.kind==='topic'?'['+hop.name+']':hop.name+(hop.groups&&hop.groups.length?' ('+hop.groups.join(', ')+')':'');}).join(' → ');
h+='<div class="trace-path">'+chain+(p.cycle_detected?' ↺':'')+'</div>';});
traceBox.innerHTML=h;traceBox.style.display='block';});}
"""


def render_landscape_html(landscape: dict[str, Any]) -> str:
    """Une page autonome (aucune ressource externe), filtrable avec trace bout-en-bout, qui s'ouvre hors ligne."""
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
    parts = [
        "<!DOCTYPE html><html lang=\"fr\"><head><meta charset=\"utf-8\">",
        "<title>Vue transverse Kafka</title>",
        f"<style>{HTML_STYLE}</style></head><body>",
        "<h1>Vue transverse Kafka — producteurs, consommateurs et topics</h1>",
        f"<div class=\"note\">{esc(landscape['coverage']['note'])}</div>",
        "<div class=\"kpis\">",
    ]
    for value, label in (
        (s["repositories"], "dépôts"), (s["repositories_with_kafka"], "avec Kafka"), (s["applications"], "applications"),
        (s["topics"], "topics"), (s["consumer_groups"], "groupes"), (s["unresolved"], "non résolus"),
        (s["findings"]["élevée"], "constats élevés"),
    ):
        parts.append(f"<div class=\"kpi\"><b>{value}</b>{esc(label)}</div>")
    parts.append("</div>")
    # Barre interactive : masquer topics techniques + trace multi-sauts
    opts = "".join(f"<option value=\"{esc(name)}\">{esc(name)}</option>" for name in sorted(traces_index))
    parts.append(
        "<div class=\"toolbar\">"
        "<label><input type=\"checkbox\" id=\"hide-internal\"> Masquer topics techniques (retry / DLT / Streams)</label>"
        f"<label>Tracer un topic bout-en-bout : <select id=\"trace-topic-select\"><option value=\"\">— Choisir un topic —</option>{opts}</select></label>"
        "</div><div id=\"trace-result\" class=\"trace-box\"></div>"
    )
    for key, title, empty in SECTIONS[1:]:
        headers, rows = tables[key]
        parts.append(f"<h2>{esc(title)}</h2>")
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
                    badge_html = f"<span class=\"badge badge-{esc(role)}\">{esc(role)}</span>"
            cells = []
            for i, c in enumerate(r):
                cls = f" class=\"sev-{esc(c)}\"" if key == "findings" and i == 0 else ""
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
    parts.append(f"<script>window.__KAFKA_TRACES__={traces_json};{HTML_SCRIPT}</script></body></html>")
    return "\n".join(parts)


def render_landscape_docx(landscape: dict[str, Any], path: str | Path) -> Path:
    from docx import Document

    from myarchitec.report_mcp.docx_theme import add_callout_box, add_kpi_cards, add_styled_table, ensure_a4_section

    doc = Document()
    ensure_a4_section(doc.sections[0], landscape=True)
    doc.add_heading("Vue transverse Kafka — producteurs, consommateurs et topics", level=0)
    add_callout_box(doc, "Lecture statique", landscape["coverage"]["note"])
    s = landscape["summary"]
    add_kpi_cards(doc, [
        (str(s["repositories"]), "Dépôts", "2563EB"),
        (str(s["applications"]), "Applications", "0EA5E9"),
        (str(s["topics"]), "Topics", "10B981"),
        (str(s["consumer_groups"]), "Groupes", "8B5CF6"),
        (str(s["findings"]["élevée"]), "Constats élevés", "DC2626"),
    ])
    tables = landscape_tables(landscape)
    for key, title, empty in SECTIONS:
        headers, rows = tables[key]
        doc.add_heading(title, level=1)
        if not rows and empty:
            doc.add_paragraph(empty)
            continue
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


def render_landscape_mermaid(landscape: dict[str, Any]) -> str:
    """Applications regroupées par dépôt → topics → applications ; borné à ``MAX_MERMAID_TOPICS`` topics."""
    topics = [t for t in landscape["topics"] if t["producers"] or t["consumers"]]
    # Les topics inter-dépôts d'abord : ce sont eux que cette vue existe pour montrer.
    topics.sort(key=lambda t: (not t["cross_repository"], t["name"]))
    shown = topics[:MAX_MERMAID_TOPICS]
    lines = ["flowchart LR"]
    if len(topics) > len(shown):
        lines.append(f"  %% {len(topics) - len(shown)} topic(s) au-delà de {MAX_MERMAID_TOPICS} non dessinés (voir la matrice)")
    apps: dict[str, dict[str, str]] = {}
    for t in shown:
        for m in t["producers"] + t["consumers"]:
            apps.setdefault(m["repository"], {})[m["application"]] = m["service"]
    for repo, members in sorted(apps.items()):
        lines.append(f"  subgraph {_mid('r', repo)}[\"{repo}\"]")
        for app, service in sorted(members.items()):
            lines.append(f"    {_mid('a', app)}[\"{service}\"]")
        lines.append("  end")
    for t in shown:
        tid = _mid("t", t["name"])
        lines.append(f"  {tid}[[\"{t['name']}\"]]")
        for p in t["producers"]:
            lines.append(f"  {_mid('a', p['application'])} --> {tid}")
        for c in t["consumers"]:
            label = ", ".join(c.get("groups", []))
            arrow = f" -->|{label}| " if label else " --> "
            lines.append(f"  {tid}{arrow}{_mid('a', c['application'])}")
    return "\n".join(lines) + "\n"


__all__ = [
    "build_kafka_landscape",
    "discover_repositories",
    "extract_kafka_landscape",
    "render_landscape_docx",
    "render_landscape_dot",
    "render_landscape_html",
    "render_landscape_markdown",
    "render_landscape_mermaid",
    "trace_landscape_topic",
    "write_landscape",
]
