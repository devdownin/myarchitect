"""Le graphe du système : blocs livrés, bases, messageries, systèmes voisins et liens, lus une fois dans le dépôt.

Le DAT, le DAA, le DEX, les spécifications et l'audit dessinent tous ce graphe. Un bloc ou un lien ne peut donc pas manquer dans
l'un et figurer dans l'autre ; chaque document n'en choisit que l'étendue.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import re
from typing import Any

from myarchitec.common.french import ROLE_FR, TOPOLOGY_FR, count
from myarchitec.common.project import current_project
from myarchitec.common.scan_cache import digest, remember, tree_digest
from myarchitec.repo_mcp.aspire import databases as aspire_databases, read_app_host
from myarchitec.repo_mcp.block_links import DIRECTORY_NAMES, extract_block_links, named_root
from myarchitec.repo_mcp.catalog_info import IdentityResolver
from myarchitec.repo_mcp.data_model import extract_data_model
from myarchitec.repo_mcp.db_access import split_declared
from myarchitec.repo_mcp.dependencies import extract_dependency_graph
from myarchitec.repo_mcp.external_hosts import external_hosts
from myarchitec.repo_mcp.inventory import collect_repository_inventory
from myarchitec.repo_mcp.kafka_flow import extract_kafka_flow
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces
from myarchitec.repo_mcp.topology import NOT_DEPLOYED_ROLES, discover_project_topology

from .block_facts import LANGUAGES, block_role, block_technology, exchanges
from .c4_builder import build_c4_diagrams
from .code_reading import describe_blocks, external_systems
from .declared_views import compose_engines, compose_links, disabled_engines, entrance, identity_provider, neighbours, undeployed
from .models import C4DiagramSpec, ContainerBlock, DeploymentSnapshot, ExternalSystem, FactQualification, RuntimeTopology
from .runtime_topology import DEV_PLATFORMS, build_runtime_topology

# Un nom de répertoire de sources n'est pas un composant.
_DIRECTORY_NAMES = DIRECTORY_NAMES


def _library_uses(apps: list[dict[str, Any]], graph: dict[str, Any]) -> dict[str, list[str]]:
    """Bloc → dossiers des bibliothèques du dépôt dont il est le seul usager : leur code est le sien."""
    paths = {str(a.get("name")): str(a.get("path") or "") for a in apps if a.get("role") == "library" and a.get("path") not in (None, "", ".")}
    ignored = {str(a.get("name")) for a in apps if a.get("role") in ("test", "orchestrator")} | set(paths)
    users: dict[str, set[str]] = {}
    for e in (graph.get("module_graph") or {}).get("edges") or []:
        if e["to"] in paths and e["from"] not in ignored:
            users.setdefault(e["to"], set()).add(str(e["from"]))
    out: dict[str, list[str]] = {}
    for lib, who in users.items():
        if len(who) == 1:
            out.setdefault(next(iter(who)), []).append(paths[lib])
    return out


def _nested_in(path: str, parent: str) -> bool:
    return path not in ("", ".") and (parent in ("", ".") or path.startswith(parent.rstrip("/") + "/"))


def _broker_name(raw: str) -> str:
    low = raw.strip().lower()
    return "Apache Kafka" if "kafka" in low else "RabbitMQ" if "rabbit" in low or "amqp" in low else raw.strip()


@dataclass
class SystemView:
    """Ce que le DAT reprend de la lecture du système ; les autres documents n'en gardent que ``graph_of``."""

    topo_apps: list[dict[str, Any]]
    selected_comps: list[dict[str, Any]]
    raw_containers: list[ContainerBlock]
    service_links: list[dict[str, Any]]
    c4_diagrams: list[C4DiagramSpec]
    brokers: list[str]
    stacks: list[str]
    topics: list[Any]
    mods_list: list[Any]
    read_externals: list[ExternalSystem]
    project: Any
    notes: list[Any]


def read_system(root: Path, *, name: str, project_name: str, inv: dict[str, Any], topo: dict[str, Any], surfaces: dict[str, Any], deps_graph: dict[str, Any],
                kafka: dict[str, Any], entities: list[dict[str, Any]], runtime: RuntimeTopology | None, declared_identity: bool = False, identity_refs: Sequence[str] = (),
                system_name: str | None = None, deployment_snap: DeploymentSnapshot | None = None) -> SystemView:
    """Réunit les lectures du dépôt en blocs, bases, messageries, voisins et liens prouvés."""
    qualification = FactQualification.DECLARED if declared_identity else FactQualification.INFERRED
    # Conteneurs, stockages, brokers et systèmes externes
    raw_mods = inv.get("modules")
    mods_list: list[Any] = []
    if isinstance(raw_mods, dict):
        for eco_key, v in raw_mods.items():
            if eco_key == "dotnet_solutions":
                continue
            if isinstance(v, list):
                mods_list.extend(v)
            elif v:
                mods_list.append(v)
    elif isinstance(raw_mods, list):
        mods_list = list(raw_mods)
    modules: list[str] = []
    block_dirs = {str(a.get("path") or ".") for a in topo.get("applications") or [] if a.get("role") not in ("test", "library")} | {"."}
    for m in mods_list:
        # Le manifeste d'un bloc, ou de la racine, peut porter un autre nom que lui : ce n'est pas un module de plus.
        if isinstance(m, dict) and m.get("type") == "node" and PurePosixPath(str(m.get("path") or "")).parent.as_posix() in block_dirs:
            continue
        mname = str(m.get("name") or m.get("path") or "").strip() if isinstance(m, dict) else str(m or "").strip()
        if mname and mname not in modules:
            modules.append(mname)
    non_test_mods = [m for m in modules if "test" not in m.lower()]
    if len(non_test_mods) >= 2:
        modules = non_test_mods

    # Stacks : compatibilité `inv["stacks"]` + clés réelles `frameworks` & `languages`
    stacks: list[str] = []
    for raw_s in inv.get("stacks") or []:
        s_val = str(raw_s).strip()
        if s_val and s_val not in stacks:
            stacks.append(s_val)
    for fw in inv.get("frameworks") or []:
        fw_name = str(fw.get("name") if isinstance(fw, dict) else fw).strip()
        if fw_name and fw_name not in stacks:
            stacks.append(fw_name)
    for app in topo.get("applications") or []:
        if app.get("role") not in NOT_DEPLOYED_ROLES:
            stacks += [fw for fw in app.get("frameworks") or [] if fw not in stacks]
    for lang in inv.get("languages") or []:
        lang_name = str(lang.get("name") if isinstance(lang, dict) else lang).strip()
        if lang_name in LANGUAGES and lang_name not in stacks:
            stacks.append(lang_name)

    topo_apps = [
        c for c in (topo.get("components") or topo.get("applications") or [])
        if isinstance(c, dict)
    ]
    topo_apps = named_root(root, topo_apps, project_name)
    # Compléter les modules C4 Niveau 3 avec les sous-projets non-tests si l'inventaire n'a pas déjà >= 2 modules
    if len(modules) < 2:
        for app in topo_apps:
            if str(app.get("role") or "") == "test":
                continue
            aname = str(app.get("name") or app.get("id") or "").strip()
            if aname and aname not in modules:
                modules.append(aname)

    deployable_comps = [
        c for c in topo_apps if str(c.get("role") or "") not in ("test", "library", "orchestrator")
    ]
    selected_comps = (
        deployable_comps
        or [c for c in topo_apps if str(c.get("role") or "") != "test"]
        or topo_apps
    )

    service_links = extract_block_links(root, topo_apps)
    app_host = read_app_host(root, topo_apps)
    uses = _library_uses(topo_apps, deps_graph)
    raw_containers: list[ContainerBlock] = []
    ways: list[str] = []
    for comp in selected_comps[:14]:
        cname = str(comp.get("name") or comp.get("id") or name)
        if len(selected_comps) == 1 and cname.lower() in _DIRECTORY_NAMES:
            cname = name
        cpath = str(comp.get("path") or ".")
        inner = [p for c in selected_comps if (p := str(c.get("path") or ".")) != cpath and _nested_in(p, cpath)]
        ways.append(exchanges([cpath, *uses.get(cname, [])], surfaces, inner))
        raw_containers.append(
            ContainerBlock(
                name=cname,
                kind="application cliente" if ".NET MAUI" in (comp.get("frameworks") or [])
                else "service" if comp.get("role") == "module" and len(selected_comps) > 1
                else ROLE_FR.get(kind := str(comp.get("kind") or comp.get("role") or "service"), kind),
                technology=block_technology(comp, stacks, len(selected_comps) == 1),
                responsibility=block_role([cpath, *uses.get(cname, [])], surfaces, entities,
                                          calls=[str(x["target"]) for x in service_links if x["source"] == cname],
                                          brokers=[_broker_name(str(b)) for b in comp.get("brokers") or []],
                                          nested=inner),
                qualification=FactQualification.DECLARED if declared_identity else FactQualification.INFERRED,
                evidence_refs=[f"{cpath}"] if cpath else [],
            )
        )
    described = [{"name": c.name, "kind": c.kind, "path": str(comp.get("path") or ".")} for c, comp in zip(raw_containers, selected_comps[:14], strict=True)]
    for gate, row in (app_host["resources"] if app_host else {}).items():
        if row["kind"] == "gateway" and not row["optional"]:
            relayed = [str(x["target"]) for x in service_links if x["source"] == gate]
            raw_containers.append(ContainerBlock(
                name=gate, kind="passerelle", technology=row["engine"],
                responsibility=(f"Relaie vers {', '.join(relayed)}" if relayed else "Passerelle") + f". Déclarée dans l'AppHost, sans projet (`{app_host['path']}:{row['line']}`).",
                qualification=FactQualification.DECLARED, evidence_refs=[f"{app_host['path']}:{row['line']}"]))
    if not raw_containers:
        raw_containers.append(
            ContainerBlock(
                name=name,
                kind="application",
                technology=", ".join(stacks[:3]) if stacks else "Application",
                responsibility="Application principale analysée.",
                qualification=qualification,
                evidence_refs=list(identity_refs),
            )
        )

    dep_names_low = " ".join(str(d.get("name", "")).lower() for d in inv.get("dependencies", []) if isinstance(d, dict))
    ds_norm_map = {
        "postgres": "PostgreSQL",
        "postgresql": "PostgreSQL",
        "mysql": "MySQL",
        "oracle": "Oracle DB",
        "oracle db": "Oracle DB",
        "sqlserver": "SQL Server",
        "sql server": "SQL Server",
        "mongo": "MongoDB",
        "mongodb": "MongoDB",
        "redis": "Redis",
        "elastic": "Elasticsearch",
        "elasticsearch": "Elasticsearch",
        "h2": "H2",
    }
    datastores: list[str] = []

    def _add_ds(raw_label: str) -> None:
        low = raw_label.strip().lower()
        if not low:
            return
        canonical = ds_norm_map.get(low, raw_label.strip())
        if canonical not in datastores:
            datastores.append(canonical)

    for ds_item in inv.get("datastores") or []:
        _add_ds(str(ds_item.get("name") if isinstance(ds_item, dict) else ds_item))
    for app in topo_apps:
        for ds_item in app.get("datastores") or []:
            _add_ds(str(ds_item))
    for kw, label in (
        ("postgres", "PostgreSQL"),
        ("mysql", "MySQL"),
        ("oracle", "Oracle DB"),
        ("sqlserver", "SQL Server"),
        ("mongo", "MongoDB"),
        ("redis", "Redis"),
        ("elastic", "Elasticsearch"),
    ):
        if kw in dep_names_low:
            _add_ds(label)

    # Un cluster qui déploie un moteur relationnel tranche entre ceux que le code sait utiliser.
    deployed = {engine for w in (runtime.workloads if runtime else []) if w.platform not in DEV_PLATFORMS for i in w.images
                for token, engine in (("postgres", "PostgreSQL"), ("mysql", "MySQL"), ("mariadb", "MySQL"),
                                      ("mssql", "SQL Server"), ("oracle", "Oracle DB")) if token in i.lower()}
    if deployed & set(datastores):
        relational = {"PostgreSQL", "MySQL", "SQL Server", "Oracle DB", "H2"}
        datastores = [d for d in datastores if d not in relational or d in deployed]

    # Un AppHost nomme les bases : cinq services sur un moteur ne partagent pas une base pour autant.
    named_bases = aspire_databases(app_host) if app_host else []
    engines = [*datastores, *(b["engine"] for b in named_bases if b["engine"] not in datastores)]
    datastores = [d for d in datastores if d not in {b["engine"] for b in named_bases}]

    # Le code ne nomme aucune base : celle que Docker Compose lui fait attendre est le seul indice.
    awaited = {} if engines else compose_engines(runtime, described)
    datastores += sorted({e for found_engines in awaited.values() for e in found_engines})

    brokers: list[str] = []

    def _add_broker(raw_label: str) -> None:
        low = raw_label.strip().lower()
        if not low:
            return
        canonical = _broker_name(raw_label)
        if canonical not in brokers:
            brokers.append(canonical)

    for br_item in inv.get("brokers") or []:
        _add_broker(str(br_item.get("name") if isinstance(br_item, dict) else br_item))
    for app in topo_apps:
        for br_item in app.get("brokers") or []:
            _add_broker(str(br_item))
    if kafka.get("topics") or kafka.get("has_kafka") or "kafka" in dep_names_low:
        _add_broker("Apache Kafka")
    if "rabbit" in dep_names_low or "amqp" in dep_names_low:
        _add_broker("RabbitMQ")

    # Ce qu'un LLM a lu dans le code précise les blocs et nomme les systèmes tiers.
    project = current_project()
    notes = project.code_notes if project else []
    block_names = [c.name for c in raw_containers]
    describe_blocks(raw_containers, notes)
    read_externals = external_systems(notes, block_names)
    external_links: list[tuple[str, str, str]] = []
    if deployment_snap is not None:
        external_links.append(("Octopus Deploy", "CD / REST", "OBSERVED"))
    if "Apache Kafka" not in brokers:
        for topic in [str(t.get("name") or t) for t in (kafka.get("topics") or [])[:4]]:
            if topic:
                external_links.append((f"Topic {topic}", "Kafka", "INFERRED"))

    hosts, deps = external_hosts(root), [d for d in inv.get("dependencies") or [] if isinstance(d, dict)]
    issuer, provider = identity_provider(service_links, hosts, deps, runtime)
    found, found_callers = neighbours(hosts, deps, described or [{"name": raw_containers[0].name, "path": "."}],
                                      [*(x.name for x in read_externals), *datastores, *brokers])
    operated = {str(b) for w in (runtime.workloads if runtime else []) if w.platform not in DEV_PLATFORMS and w.role == "broker" for b in (_broker_name(w.images[0]), _broker_name(w.name))}
    context_notes = []
    if issuer:
        context_notes.append(f"L'identité est gérée dans le périmètre, par `{issuer}` : aucun fournisseur tiers n'est lu.")
    if not entrance(runtime):
        open_ = [e.name for e in runtime.exposures if e.external and e.platform == "aspire"] if runtime else []
        context_notes.append(f"L'AppHost Aspire ouvre {', '.join(f'`{n}`' for n in open_)} à l'extérieur ; ce qui les protège (pare-feu, proxy) n'est pas dans le dépôt." if open_
                             else "Aucun point d'entrée réseau (Ingress, passerelle externe) n'est déclaré dans le dépôt.")
    gone, off = undeployed(runtime, described), disabled_engines(root)
    container_notes = []
    if gone:
        container_notes.append(f"Ce schéma est celui du code. {gone['where'][0].upper()}{gone['where'][1:]} ne lance pas {', '.join(f'`{n}`' for n in gone['names'])} (`{gone['evidence']}`)"
                               + (" ; Docker Compose les lance" + ("." if gone["compose"] == gone["names"] else f" en partie : {', '.join(f'`{n}`' for n in gone['compose'])}.") if gone["compose"] else "."))
    off = {e: ref for e, ref in off.items() if e in datastores}
    container_notes += [f"La charte Helm coupe {e} par défaut (`{ref}`) : les blocs qui s'y relient utilisent alors une autre base." for e, ref in off.items()]
    if gone or off:
        container_notes.append("Ces éléments et leurs liens sont dessinés en pointillés.")

    libraries = [root / str(c.get("path") or ".") for c in topo_apps if str(c.get("role") or "") == "library"]

    # Un pilote déclaré sans accès lu ne relie pas un bloc à une base, dès lors qu'un autre bloc y accède vraiment.
    # Si aucun accès n'est lu nulle part, les pilotes restent le seul indice.
    declared = [[str(d) for d in c.get("datastores") or awaited.get(str(b["name"]), [])] for c, b in zip(selected_comps, described, strict=False)]
    read = [split_declared(root / str(c.get("path") or "."), d, libraries=libraries)[0] for c, d in zip(selected_comps, declared, strict=False)]
    proven = {d for stores in read for d in stores}
    reached = [[d for d in all_ if d in got or d not in proven] for all_, got in zip(declared, read, strict=True)] or [[]]

    roles = {str(c.get("name")): str(c.get("role") or "") for c in topo_apps}
    topics = kafka.get("topics") or []
    drawn_links = [*service_links, *compose_links(runtime, described, {(str(x["source"]), str(x["target"])) for x in service_links})]
    c4_diagrams = build_c4_diagrams(
        component_id=name,
        component_name=name,
        system_name=system_name,
        identity_declared=declared_identity,
        containers=[
            {"name": c.name, "technology": c.technology or "Service", "status": c.qualification.value,
             "datastores": [ds_norm_map.get(str(d).strip().lower(), str(d).strip()) for d in stores],
             "brokers": [_broker_name(str(b)) for b in used.get("brokers") or []], "exchanges": way}
            for c, used, stores, way in zip(raw_containers, selected_comps[:14] or [{}], reached, ways or [""], strict=False)
        ] + [{"name": c.name, "technology": c.technology, "status": c.qualification.value} for c in raw_containers if c.kind == "passerelle"],
        service_links=drawn_links,
        databases=named_bases,
        absent={*gone.get("names", []), *off},
        datastores=datastores,
        brokers=brokers,
        external_systems=external_links + [(x.name, "Système tiers", "INFERRED") for x in read_externals if x.name not in {*engines, *brokers}] + found,
        external_callers={**found_callers, **{x.name: x.callers for x in read_externals}},
        ingress=entrance(runtime),
        identity_provider=provider,
        shared_brokers=[b for b in brokers if b not in operated],
        context_notes=context_notes,
        container_notes=container_notes,
        modules_for_components=[m for m in modules if m.lower() not in _DIRECTORY_NAMES and m != name and roles.get(m) != "orchestrator"],
        module_links=[(str(e["from"]), str(e["to"])) for e in (deps_graph.get("module_graph") or {}).get("edges") or []],
    )
    return SystemView(topo_apps=topo_apps, selected_comps=selected_comps, raw_containers=raw_containers, service_links=service_links, c4_diagrams=c4_diagrams, brokers=brokers,
                      stacks=stacks, topics=topics, mods_list=mods_list, read_externals=read_externals, project=project, notes=notes)


GRAPH_VERSION = 2


def system_graph(root: Path, project_name: str, extra_excludes: Sequence[str] = ()) -> dict[str, Any]:
    """Le graphe d'un dépôt déjà ouvert : ``style``, ``context`` et ``nodes`` / ``links`` des blocs livrés, avec leur provenance.

    Relu une seule fois tant que le contenu, le nom et les lectures validées ne changent pas.
    """
    root = root.resolve()
    project = current_project()

    def read() -> dict[str, Any]:
        found = IdentityResolver(root).identity_of(root)
        declared = bool(found and found.get("status") == "declared" and found.get("component_id"))
        topo = discover_project_topology(root, extra_excludes=extra_excludes)
        view = read_system(root, name=str(found["component_id"]) if declared else project_name, project_name=project_name,
                           inv=collect_repository_inventory(root, extra_excludes=extra_excludes, include_git_hotspots=False), topo=topo,
                           surfaces=extract_specification_surfaces(root, extra_excludes=extra_excludes, max_items_per_category=5000)["surfaces"],
                           deps_graph=extract_dependency_graph(root, extra_excludes=extra_excludes),
                           kafka=extract_kafka_flow(root, extra_excludes=extra_excludes, write_if_empty=False),
                           entities=extract_data_model(root, extra_excludes=extra_excludes)["entities"], runtime=build_runtime_topology(root)[0], declared_identity=declared)
        spec = {d.level: d for d in view.c4_diagrams}
        return {"style": system_style(topo, view.raw_containers), "context": spec["context"].model_dump(mode="json"), **graph_of(spec["container"])}

    notes = [repr(n) for n in project.code_notes] if project else []
    return remember(digest("system-graph", GRAPH_VERSION, tree_digest(root, extra_excludes), project_name, list(extra_excludes), notes), read)


def system_style(topo: dict[str, Any], containers: Sequence[ContainerBlock]) -> str:
    shape = str(topo.get("mode") or topo.get("topology") or "un dépôt")
    return f"{TOPOLOGY_FR.get(shape, shape)} ({count(len(containers), 'bloc livrable', 'blocs livrables')})"


def graph_of(spec: C4DiagramSpec) -> dict[str, Any]:
    """Les nœuds et les liens d'un schéma C4, nommés, sans la mise en page."""
    names = {e.id: e.name for e in spec.elements}
    return {"nodes": [{"name": e.name, "kind": e.kind, "technology": e.technology or "", "status": e.status} for e in spec.elements],
            "links": [{"source": names[r.source_id], "target": names[r.target_id], "label": r.label, "protocol": r.protocol or "", "status": r.status}
                      for r in spec.relations if r.source_id in names and r.target_id in names],
            "container": spec.model_dump(mode="json")}


def names_of(graph: dict[str, Any], *kinds: str) -> list[str]:
    return [n["name"] for n in graph.get("nodes") or [] if n["kind"] in kinds]


def links_between(graph: dict[str, Any], *kinds: str) -> list[dict[str, Any]]:
    """Les liens dont les deux bouts sont de ces natures."""
    known = set(names_of(graph, *kinds))
    return [x for x in graph.get("links") or [] if x["source"] in known and x["target"] in known]


_SHAPES = {"database": ("ds_", '[("', '")]'), "broker": ("br_", '[["', '"]]'), "external_system": ("ext_", '(["', '"])')}


def graph_mermaid(graph: dict[str, Any], *, kinds: Sequence[str] = (), hide: Sequence[str] = (), before: Sequence[str] = (),
                  entries: Sequence[tuple[str, str]] = (), more: Sequence[tuple[str, str]] = ()) -> str:
    """Le graphe en Mermaid, trait plein pour un lien déclaré, pointillé pour un lien déduit.

    ``kinds`` et ``hide`` réduisent ce qui est montré. ``entries`` et ``more`` ajoutent les liens propres à un document, vers des nœuds
    du graphe ou des nœuds qu'ils nomment.
    """
    nodes = [n for n in graph.get("nodes") or [] if (not kinds or n["kind"] in kinds) and n["name"] not in hide]
    ids: dict[str, str] = {}
    lines = []

    def add(name: str, kind: str, technology: str = "") -> None:
        prefix, left, right = _SHAPES.get(kind, ("", '["', '"]'))
        ident = prefix + (re.sub(r"\W", "_", name) or "bloc")
        if re.match(r"\d|end|graph|subgraph|style|class|click|direction|linkstyle|flowchart", ident, re.I):  # mots réservés de Mermaid
            ident = f"n_{ident}"
        while ident in ids.values():
            ident += "_"
        ids[name] = ident
        label = f"{name} ({technology})" if kind == "database" and technology not in ("", "Stockage") and technology.casefold() != name.casefold() else name
        lines.append(f"    {ident}{left}{label.replace(chr(34), '')}{right}")

    for name in before:
        add(name, "person")
    for n in nodes:
        add(n["name"], n["kind"], n["technology"])
    edges = []
    for a, b in entries:
        edges.append((a, b, "-->"))
    for x in graph.get("links") or []:
        if x["source"] in ids and x["target"] in ids:
            edges.append((x["source"], x["target"], "-->" if x["status"] in ("DECLARED", "OBSERVED") else "-.->"))
    edges += [(a, b, "-->") for a, b in more]
    drawn: dict[tuple[str, str], str] = {}
    for a, b, arrow in edges:
        if a != b:
            drawn.setdefault((a, b), arrow)
    for a, b in drawn:
        for name in (a, b):
            if name not in ids:
                add(name, "")
    return "\n".join(["flowchart LR", *lines, *(f"    {ids[a]} {arrow} {ids[b]}" for (a, b), arrow in drawn.items())])


__all__ = ["graph_mermaid", "graph_of", "links_between", "names_of", "read_system", "system_graph", "system_style"]
