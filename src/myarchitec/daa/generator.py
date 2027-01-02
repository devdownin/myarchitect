"""Générateur du dossier d'architecture applicative (DAA).

Le DAA ne contient que ce que le dépôt permet d'établir. Une rubrique sans matière n'est pas imprimée :
l'inconnue devient une question, avec la personne à qui la poser. Argos Architect n'appelle aucun LLM : une lecture du code rédigée
par l'agent (``code-notes.json``) est reprise si ses citations sont exactes, et signalée comme telle.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path
import re
from typing import Any

from myarchitec.common.application_story import Sources, Story, story_sections
from myarchitec.common.code_notes import DOCUMENT_KINDS, CodeNote, find_note, render_notes, stale_line
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.french import JOB_FR, count, settle_plurals
from myarchitec.common.project import current_project, use_project
from myarchitec.common.redaction import redact_text
from myarchitec.common.table_takeaways import KIND as TAKEAWAY, describe, mark, place, sort_notes
from myarchitec.common.workspace import IsolatedWorkspace, infer_project_name, prepare_output_dir, resolve_source
from myarchitec.repo_mcp.architecture import SIDE_MODULE_RE, build_architecture_map
from myarchitec.repo_mcp.csharp_events import CONSUMER_KIND, PRODUCER_KIND
from myarchitec.repo_mcp.data_model import extract_data_model
from myarchitec.repo_mcp.db_access import is_test_path
from myarchitec.repo_mcp.dependencies import extract_dependency_graph
from myarchitec.repo_mcp.metrics import extract_metrics
from myarchitec.repo_mcp.code_tables import code_tables
from myarchitec.repo_mcp.external_hosts import external_hosts
from myarchitec.repo_mcp.orm_tables import python_tables
from myarchitec.repo_mcp.purpose import read_purpose
from myarchitec.repo_mcp.block_links import extract_block_links, named_root
from myarchitec.repo_mcp.support_table import collect_support_table, support_markdown
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces
from myarchitec.repo_mcp.event_flows import short_event, surface_flows
from myarchitec.repo_mcp.topology import discover_project_topology
from myarchitec.report_mcp.spec_bootstrap import _assign_http_domains, _split_rules, _topic_of

from .supervision import supervision_advice

SCHEMA_VERSION = "1.7"
MAX_ROWS = 40
MAX_NODES = 25
MAX_FLOWS = 6
MAX_DIAGRAMS = 6
_ROLE_RE = re.compile(r"(?:Service|Repository|Dao|Store|Client|Gateway|Facade|Manager|Provider|Handler|Adapter|Port|UseCase)(?:Impl)?$")
_READ_RPC_RE = re.compile(r"(?:Get|List|Find|Read|Search|Watch|Fetch|Query|Check|Count|Stream)(?![a-z])")
_OUTBOUND_FR = {"http_client": "client HTTP", "cache_client": "client de cache", "kafka_producer": "producteur de messages"}
_CONSUMER_RE, _PRODUCER_RE = re.compile(r"consum|listen|subscri", re.I), re.compile(r"produc", re.I)
_SEVERITY = {"high": "élevée", "medium": "moyenne", "low": "faible"}


def _route(item: dict[str, Any]) -> str:
    """Route lisible : ASP.NET remplace ``[action]`` par le nom de la méthode."""
    route = str((item.get("details") or {}).get("route") or "")
    action = str(item.get("symbol") or "").rpartition(".")[2].removesuffix("Async")
    return "/" + route.replace("[action]", action).lstrip("/")


def _handler(item: dict[str, Any]) -> str:
    owner = str(item.get("symbol") or "").split(".")[0]
    if owner.startswith("Map") and str(item.get("path") or "").endswith(".cs"):  # API minimale : le fichier regroupe
        owner = Path(str(item["path"])).stem
    return re.sub(r"(?:Rest)?(?:Controller|Resource|Endpoints?|Api)$", "", owner) or owner or "Cœur"


def _domain_name(tagged: dict[str, Any]) -> str:
    return re.sub(r"\.html?$", "", tagged["domain"])


def _ref(item: dict[str, Any]) -> str:
    return f"{item.get('path')}:{item.get('start_line') or item.get('line') or 1}"


def _common_prefix(names: Sequence[str]) -> str:
    """Préfixe de paquet commun à tous les noms, coupé sur un point : ``com.acme.shop.``."""
    if len(names) < 2:
        return ""
    split = [n.split(".") for n in names]
    out: list[str] = []
    for parts in zip(*split, strict=False):
        if len(set(parts)) > 1:
            break
        out.append(parts[0])
    if out and any(len(s) == len(out) for s in split):  # le paquet racine doit garder un nom
        out.pop()
    return ".".join(out) + "." if out else ""


def _components(deps: dict[str, Any], model: dict[str, Any]) -> dict[str, Any]:
    """Modules de build s'il y en a plusieurs, sinon paquets ou espaces de noms."""
    modules, packages = deps.get("module_graph") or {}, deps.get("package_graph") or {}

    def view(graph: dict[str, Any], level: str) -> dict[str, Any]:
        nodes = [n for n in graph.get("nodes") or [] if not SIDE_MODULE_RE.search(n)]
        keep = set(nodes)
        edges = [e for e in graph.get("edges") or [] if e["from"] in keep and e["to"] in keep]
        prefix = _common_prefix(nodes) if level == "package" else ""
        # Compté sur les liens montrés : un projet de test ne fait pas d'une application une bibliothèque.
        pairs = {(e["from"], e["to"]) for e in edges if e["from"] != e["to"]}
        uses, used = Counter(a for a, _b in pairs), Counter(b for _a, b in pairs)
        ranked = sorted(nodes, key=lambda n: (-(used[n] + uses[n]), n))
        entities = Counter(e["package"] for e in model["entities"]) if level == "package" else Counter()
        return {
            "level": level, "prefix": prefix.rstrip("."), "total": len(nodes),
            "nodes": [{"id": n, "label": n.removeprefix(prefix) or n, "used_by": used[n], "uses": uses[n],
                       "entities": entities.get(n, 0)} for n in ranked],
            "edges": edges, "cycles": graph.get("cycles") or [],
        }

    m, p = view(modules, "module"), view(packages, "package")
    shown = m if m["total"] > 1 else p if p["total"] else m
    return {**shown, "package_cycles": p["cycles"] if shown is m else []}


def _entities_reached(item: dict[str, Any], model: dict[str, Any]) -> list[str]:
    """Entités atteintes par les appels d'un point d'entrée : l'entité elle-même, ou son dépôt d'accès."""
    names = {e["name"] for e in model["entities"]}
    typed = {r["name"]: r["entity"] for r in model.get("repositories") or []}
    # Lues par le contexte EF Core dans le corps des méthodes ; les dépôts d'accès s'y ajoutent.
    out = [n for n in (item.get("details") or {}).get("entities") or [] if n in names]
    for call in (item.get("details") or {}).get("calls") or []:
        owner = call["symbol"].split(".")[0]
        bare = re.sub(r"^I(?=[A-Z])", "", owner)
        hit = typed.get(owner) or next((n for n in (bare, re.sub(r"(?:Repository|Dao|Store)$", "", bare)) if n in names), None)
        if hit:
            out.append(hit)
    return out


def _writes(item: dict[str, Any]) -> bool:
    """Le verbe dit l'écriture ; ``ANY`` ne dit rien. Une méthode gRPC n'a que son nom."""
    method = str((item.get("details") or {}).get("method") or "?").upper()
    if method == "GRPC":
        return not _READ_RPC_RE.match(str(item.get("symbol") or "").rpartition(".")[2])
    return method not in ("GET", "HEAD", "OPTIONS", "ANY", "?")


def _domains(http: list[dict[str, Any]], model: dict[str, Any]) -> list[dict[str, Any]]:
    """Domaines tirés des routes, avec les entités que leurs appels atteignent."""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in http:
        groups[_domain_name(t)].append(t["item"])
    out = []
    for name, items in groups.items():
        touched: Counter[str] = Counter()
        for it in items:
            touched.update(_entities_reached(it, model))
        handlers = sorted({str(i.get("symbol") or "").split(".")[0] for i in items} - {""})
        out.append({"name": name, "endpoints": len(items), "writes": sum(_writes(i) for i in items), "handlers": handlers, "entities": [n for n, _c in touched.most_common()],
                    "evidence": _ref(items[0])})
    return sorted(out, key=lambda d: (-d["endpoints"], d["name"]))


def _flows(tagged: list[dict[str, Any]], model: dict[str, Any]) -> list[dict[str, Any]]:
    """Une séquence par domaine : le point d'entrée dont les appels traversent le plus de classes.

    Les appels viennent du graphe d'appels (deux niveaux, six appels au plus). Lire ou écrire un attribut
    d'entité n'est pas une étape du flux : ces accesseurs sont retirés.
    """
    entities = {e["name"] for e in model["entities"]}
    best: dict[str, tuple[tuple[int, int, int], dict[str, Any]]] = {}
    for t in tagged:
        it, det = t["item"], t["item"].get("details") or {}
        entry = str(it.get("symbol") or "")
        children: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for c in det.get("calls") or []:
            owner, _, name = c["symbol"].partition(".")
            data = owner in entities or re.search(r"(?:Entity|Model|Message|Dto|DTO|Request|Response)$", owner)
            accessor = re.match(r"(?:get|set|is)[A-Z]", name) and not _ROLE_RE.search(owner)
            if owner == entry.split(".")[0] or not (data or accessor):
                children[c.get("from") or entry].append(c)
        steps: list[dict[str, Any]] = []

        def walk(caller: str, seen: frozenset[str]) -> None:
            for c in children.get(caller, []):
                if c["symbol"] in seen:
                    continue
                steps.append({"from": caller.split(".")[0], "to": c["symbol"].split(".")[0],
                              "label": f"{c['symbol'].partition('.')[2]}()", "evidence": f"{c['path']}:{c['line']}"})
                walk(c["symbol"], seen | {c["symbol"]})

        walk(entry, frozenset({entry}))
        classes = list(dict.fromkeys([entry.split(".")[0], *(s["to"] for s in steps)]))
        if len(classes) < 2:
            continue
        method, domain = str(det["method"]).upper(), _domain_name(t)
        rank = (len(classes), int(method not in ("GET", "HEAD")), len(steps))
        if domain not in best or rank > best[domain][0]:
            lines = ["sequenceDiagram", '    participant Client as "Client"',
                     *(f'    participant {re.sub(r"[^A-Za-z0-9_]", "_", c)} as "{c}"' for c in classes),
                     f"    Client->>{re.sub(r'[^A-Za-z0-9_]', '_', classes[0])}: {method} {_route(it)}",
                     *(f"    {re.sub(r'[^A-Za-z0-9_]', '_', s['from'])}->>{re.sub(r'[^A-Za-z0-9_]', '_', s['to'])}: {s['label']}"
                       for s in steps)]
            best[domain] = (rank, {"domain": domain, "title": f"{method} {_route(it)}", "entry_symbol": entry,
                                   "evidence": _ref(it), "participants": classes, "steps": steps,
                                   "mermaid": "\n".join(lines).replace(";", ",")})
    return [f for _r, f in sorted(best.values(), key=lambda x: (tuple(-v for v in x[0]), x[1]["title"]))]


def _outbound(arch: dict[str, Any]) -> list[dict[str, Any]]:
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for o in arch.get("outbound_integrations") or []:
        if o["kind"] == "jpa_repository" or is_test_path(o["path"]):
            continue
        out.setdefault((o["kind"], o["path"]), {"kind": o["kind"], "component": Path(o["path"]).stem, "path": o["path"],
                                                "line": o["line"]})
    return list(out.values())


def _workspace_facts(source_path: str | Path, ref: str | None, extra_excludes: Sequence[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Les appels entre services, les adresses publiques de la configuration, et les tables déclarées en Python ou créées en JDBC ou ADO.NET : celles que le modèle de données n'a pas lues sont annoncées."""
    source = resolve_source(source_path, ref=ref, extra_excludes=extra_excludes)
    with IsolatedWorkspace(source, extra_excludes=extra_excludes) as root:
        apps = named_root(root, discover_project_topology(root, extra_excludes=extra_excludes)["applications"], infer_project_name(source, fallback=root.name))
        return extract_block_links(root, apps, extra_excludes), python_tables(root, extra_excludes) + code_tables(root, extra_excludes), external_hosts(root, extra_excludes)


def _system_graph(source_path: str | Path, ref: str | None, extra_excludes: Sequence[str]) -> dict[str, Any]:
    from myarchitec.dat.system_graph import system_graph

    source = resolve_source(source_path, ref=ref, extra_excludes=extra_excludes)
    with IsolatedWorkspace(source, extra_excludes=extra_excludes) as root:
        graph = system_graph(root, infer_project_name(source, fallback=root.name), extra_excludes)
    return {key: graph[key] for key in ("style", "nodes", "links")}


def _service_flows(source_path: str | Path, ref: str | None, k: dict[str, Any], surfaces: dict[str, Any], extra_excludes: Sequence[str]) -> dict[str, Any]:
    with IsolatedWorkspace(resolve_source(source_path, ref=ref), extra_excludes=extra_excludes) as root:
        applications = named_root(root, discover_project_topology(root, extra_excludes=extra_excludes)["applications"], k["project_name"])
        return surface_flows(root, surfaces, applications, extra_excludes)


def _engines(arch: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """Un moteur cité seulement dans un JSON d'outillage n'est pas une base de l'application."""
    out = []
    for d in arch.get(key) or []:
        files = [f for f in d["evidence_files"] if not f.endswith(".json") or "appsettings" in f.lower()]
        if files:
            # Le projet qui s'en sert d'abord ; la liste centrale des versions et le lancement local ensuite.
            files.sort(key=lambda f: (Path(f).name == "Directory.Packages.props", "AppHost" in f))
            out.append({"name": d["name"], "evidence_files": files})
    return out


def _access(surfaces: dict[str, Any], http: list[dict[str, Any]]) -> dict[str, Any]:
    keys = ("roles", "authorize", "access", "policy", "anonymous", "security", "auth")
    guarded = [i for i in http if any((i.get("details") or {}).get(k) for k in keys)]
    components = []
    seen: set[str] = set()
    for b in surfaces.get("security_boundaries") or []:
        if b["path"] not in seen:
            seen.add(b["path"])
            det = b.get("details") or {}
            components.append({"component": b.get("symbol"), "kind": b["kind"], "rule": det.get("rule") or "",
                               "roles": det.get("roles") or [], "evidence": _ref(b)})
    return {"guarded_endpoints": len(guarded), "endpoints": len(http), "components": components}


# Ensembles de librairie qui mesurent déjà un traitement, selon sa nature.
_COVERED_BY = {"tâche planifiée": ("Tâches planifiées", "Spring Batch"), "tâche répétée": (), "traitement de fond": (), "message": ("Kafka", "RabbitMQ", "JMS"),
               "appel sortant": ("HTTP sortant", "HTTP", "Clients Feign"), "accès au cache": ("Cache",)}


def _unmetered(k: dict[str, Any]) -> list[dict[str, Any]]:
    """Traitements dont la classe ne porte aucune métrique spécifique, avec l'ensemble de librairie qui les mesure s'il existe."""
    metrics, i = k["metrics"], k["interfaces"]
    metered = {e["path"] for m in metrics["custom"] for e in m["evidence"]}
    apps = metrics["applications"]
    modules = sorted({x for a in apps for x in a["modules"]}, key=len, reverse=True)
    nature = {"dotnet_hosted_service": "traitement de fond", "quartz_job": "traitement de fond", "java_executor": "tâche répétée"}
    found = [(j["name"], nature.get(j["kind"], "tâche planifiée"), j["evidence"]) for j in i["jobs"]]
    found += [(str(x["component"]).rpartition(".")[0] or x["component"] if x["kind"] == CONSUMER_KIND else f"{x['component']} ({x['topic']})", "message", x["evidence"]) for x in i["messages"]
              if x["kind"] != PRODUCER_KIND]
    found += [(o["component"], "accès au cache" if o["kind"] == "cache_client" else "appel sortant", f"{o['path']}:{o['line']}") for o in i["outbound"]]
    out, seen = [], set()
    for name, kind, evidence in found:
        path = evidence.rpartition(":")[0]
        if path in metered or (name, evidence) in seen:
            continue
        seen.add((name, evidence))
        module = next((x for x in modules if not x or path.startswith(x + "/")), None)
        inside = {a["name"] for a in apps if module in a["modules"]}
        # L'ensemble doit être présent dans chaque application qui embarque le traitement.
        covered = next((p for p in metrics["packages"] if p["set"] in _COVERED_BY[kind] and inside and inside <= set(p["apps"])), None)
        out.append({"name": name, "nature": kind, "covered_by": covered["metrics"] if covered else None, "evidence": evidence})
    return sorted(out, key=lambda x: (x["covered_by"] is not None, x["nature"], x["name"]))


def _questions(k: dict[str, Any], declared: bool = False) -> list[dict[str, str]]:
    """Ce que le code ne dit pas, adressé à quelqu'un. Le sujet (``topic``) reste stable d'une analyse à l'autre."""
    q: list[tuple[str, str, str, str]] = []
    if not k["purpose"] or declared:
        q.append(("application.objet", "À quoi sert l'application, et pour qui ?", "Responsable applicatif",
                  "Ni le README ni le catalogue ne le disent."))
    # Un cache ou un moteur de recherche s'ajoute à la base, il ne la remplace pas.
    engines = [d["name"] for d in k["interfaces"]["datastores"]
               if re.match(r"(?:PostgreSQL|MySQL|MariaDB|SQL Server|Oracle|H2|SQLite|DB2|MongoDB|HSQL|Derby)", d["name"], re.I)]
    if len(engines) > 1:
        names = ", ".join(engines)
        q.append(("donnees.moteur", f"Quel moteur de base sert en production, parmi {names} ?", "Exploitation",
                  "Plusieurs moteurs sont déclarés ; le code ne dit pas lequel est actif."))
    if k["interfaces"]["endpoints"] and not k["access"]["components"] and not k["access"]["guarded_endpoints"]:
        q.append(("acces.controle", "Qui a le droit d'appeler ces points d'entrée, et où est-ce contrôlé ?", "Sécurité",
                  "Aucun contrôle d'accès n'a été lu dans le code : il est peut-être porté par une passerelle."))
    floating = sum("{?}" in e["route"] for e in k["interfaces"]["endpoints"])
    if floating:
        q.append(("architecture.routes-montees", f"Sous quel chemin sont montés les {floating} points d'entrée notés `{{?}}` ?", "Équipe de développement",
                  "Leur préfixe est fixé à l'exécution, par une extension ou une fabrique."))
    high = [m for m in k["data_model"]["mismatches"] if m["severity"] == "high"]
    if high:
        q.append(("donnees.ecarts-schema", f"Les {len(high)} écarts élevés entre le code et les scripts sont-ils connus ?", "Équipe de développement",
                  "Une migration peut manquer, ou un script lu n'être plus utilisé."))
    if k["data_model"]["entities"] or k["tables_unread"]:
        q.append(("donnees.sensibles", "Quelles données sont personnelles ou sensibles, et combien de temps sont-elles conservées ?",
                  "Responsable des données", "Ni la classification ni la rétention ne se lisent dans le modèle."))
    if any(lim["kind"] == "python_migrations_unread" for lim in k["data_model"]["limits"]):
        q.append(("donnees.migrations-python", "Les migrations Alembic ou Django produisent-elles le schéma attendu par le code ?", "Équipe de développement",
                  "Elles ne sont pas rejouées par l'outil : lancer `alembic check` ou `manage.py makemigrations --check` dans la CI."))
    if any(lim["kind"] == "liquibase_unread" for lim in k["data_model"]["limits"]):
        q.append(("donnees.liquibase", "Le schéma produit par Liquibase correspond-il au modèle du code ?", "Équipe de développement",
                  "Les changelogs ne sont pas encore rejoués par l'outil."))
    if k["interfaces"]["outbound"]:
        q.append(("architecture.systemes-externes", "Quels systèmes sont appelés, avec quels engagements de disponibilité ?", "Architecte",
                  "Le code montre des clients, pas toujours leur cible réelle."))
    if not k["rules"]:
        q.append(("metier.regles", "Où sont décrites les règles de gestion ?", "Métier", "Aucune règle explicite n'a été lue dans le code."))
    absent = [a for a in k["metrics"]["absences"] if a["kind"] in ("no_metrics", "no_custom", "not_exported", "export_unknown")]
    if absent:
        silent = {a["app"] for a in absent if a["kind"] in ("no_metrics", "no_custom")}
        closed = {a["app"] for a in absent if a["kind"] in ("not_exported", "export_unknown")}
        said = [f"{count(len(silent), 'application')} sans métrique spécifique"] * bool(silent) + [
            f"{len(closed)} sans collecte lue dans le dépôt"] * bool(closed)
        q.append(("exploitation.metriques", "Quels indicateurs l'exploitation suit-elle, et avec quel outil sont-ils collectés ?", "Exploitation",
                  ", ".join(said) + "."))
    q.append(("architecture.decisions", "Quelles décisions d'architecture ont été prises, et pourquoi ?", "Architecte",
              "Le code montre le résultat d'un choix, jamais sa raison."))
    return [{"id": f"Q-{i:02d}", "topic": t, "question": a, "recipient": b, "why": c} for i, (t, a, b, c) in enumerate(q, 1)]


def _own_rules(rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """« Composant de règles X, à lire » n'apprend rien quand les règles de ce même fichier sont déjà lues une à une."""
    def named(r: dict[str, Any]) -> str:
        return next(iter(re.findall(r"`([\w]+)", str(r["rule"]))), "")

    read = {named(r) for r in rules if r["values"] != "-"}
    return [r for r in rules if r["values"] != "-" or named(r) not in read]


def build_daa_knowledge(source_path: str | Path, ref: str | None = None, extra_excludes: Sequence[str] = (),
                        project_name: str | None = None) -> dict[str, Any]:
    """Les faits du DAA, chacun avec sa preuve ``fichier:ligne``."""
    spec = extract_specification_surfaces(source_path, ref=ref, extra_excludes=extra_excludes, max_items_per_category=5000)
    surfaces = spec["surfaces"]
    arch = build_architecture_map(source_path, ref=ref, extra_excludes=extra_excludes)
    deps = extract_dependency_graph(source_path, ref=ref, extra_excludes=extra_excludes)
    model = extract_data_model(source_path, ref=ref, extra_excludes=extra_excludes)

    endpoints = [e for e in surfaces["endpoints"] if not is_test_path(e["path"])]
    http = [e for e in endpoints if (e.get("details") or {}).get("route") and (e.get("details") or {}).get("method")]
    tagged = [{"item": e, "domain": ""} for e in http]
    if tagged:
        _assign_http_domains(tagged)
        handlers = {_handler(t["item"]) for t in tagged}
        if len({_domain_name(t) for t in tagged}) > max(8, len(handlers)):
            # Les routes ne regroupent rien (une action par route) : le contrôleur est le meilleur regroupement lu.
            for t in tagged:
                t["domain"] = _handler(t["item"])
    messages: dict[tuple[Any, ...], dict[str, Any]] = {}
    for ev in surfaces["messaging_and_events"]:
        topic = _topic_of(ev)
        if topic and not is_test_path(ev["path"]):
            messages.setdefault((topic, ev["kind"], ev.get("symbol"), ev.get("service")),
                                {"topic": topic, "kind": ev["kind"], "component": ev.get("symbol"), "service": ev.get("service") or "",
                                 "evidence": _ref(ev)})
    ranked, _technical = _split_rules([h for h in surfaces["business_rules_hints"] if not is_test_path(h["path"])], [])
    source = spec["source"]
    location = str(source.get("location") or source_path)
    k: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "project_name": project_name or Path(location.rstrip("/")).name.removesuffix(".git") or "application",
        "generated_at": date.today().isoformat(),
        "source": {"location": location, "branch": source.get("branch"), "commit": source.get("commit")},
        "purpose": read_purpose(source_path, ref=ref, extra_excludes=extra_excludes),
        "support": collect_support_table(source_path, ref=ref, extra_excludes=extra_excludes),
        "topology": spec["topology"],
        "style": arch.get("architectural_style_observation"),
        "domains": _domains(tagged, model),
        "components": _components(deps, model),
        "data_model": model,
        "interfaces": {
            "endpoints": [{"method": str(t["item"]["details"]["method"]).upper(), "route": _route(t["item"]),
                           "handler": t["item"].get("symbol"), "domain": _domain_name(t),
                           "entities": list(dict.fromkeys(_entities_reached(t["item"], model))),
                           "evidence": _ref(t["item"])} for t in tagged],
            "messages": sorted(messages.values(), key=lambda m: (m["topic"], m["kind"], m["evidence"])),
            "jobs": [{"name": j.get("symbol"), "kind": j["kind"], "evidence": _ref(j)}
                     for j in surfaces["scheduled_and_async_jobs"] if not is_test_path(j["path"])],
            "outbound": _outbound(arch), "datastores": _engines(arch, "datastores"), "brokers": _engines(arch, "brokers"),
        },
        "flows": _flows(tagged, model),
        "rules": _own_rules([r["row"] for r in ranked]),
        "state_machines": [r["states"] for r in ranked if r.get("states")],
        "access": _access(surfaces, http),
        "layer_leaks": [x for x in arch.get("layer_leak_signals") or [] if not is_test_path(x["path"])],
    }
    k["service_links"], k["tables_unread"], k["external_hosts"] = _workspace_facts(source_path, ref, extra_excludes)
    known = {(e["path"], e["line"]) for e in model["entities"]} | {e["table"].casefold() for e in model["entities"]}
    k["tables_unread"] = [t for t in k["tables_unread"] if (t["path"], t["line"]) not in known and t["name"].casefold() not in known]
    by_file = {(s["path"], x["target"]) for x in k["service_links"] for s in x["sites"]}
    caches = [d["name"] for d in k["interfaces"]["datastores"] if re.search(r"redis|memcached|hazelcast", d["name"], re.I)]
    for o in k["interfaces"]["outbound"]:
        o["targets"] = sorted({t for path, t in by_file if path == o["path"]}) or (caches if o["kind"] == "cache_client" and len(caches) == 1 else [])
    k["system_graph"] = _system_graph(source_path, ref, extra_excludes)
    k["style"] = k["system_graph"]["style"]
    k["service_flows"] = _service_flows(source_path, ref, k, surfaces, extra_excludes)
    k["metrics"] = extract_metrics(source_path, ref=ref, extra_excludes=extra_excludes)
    k["metrics"]["unmetered"] = _unmetered(k)
    k["supervision_advice"] = supervision_advice(k)
    project = current_project()
    # Une personne le dit mieux que le README : sa réponse est reprise même si la question ne se posait pas.
    asked = _questions(k, declared=bool(project and project.answers.get("application.objet")))
    k["questions"], k["answers"] = project.answers.split(asked) if project else (asked, [])
    k["code_notes"] = [n.model_dump(mode="json") for n in project.code_notes if n.kind in DOCUMENT_KINDS["daa"]] if project else []
    k["story"] = project.story.model_dump(mode="json", exclude_defaults=True) if project and project.story else None
    k["outdated_evidence"] = sorted(project.outdated) if project else []
    k["place"] = project.place if project else {}
    k["stale_code_notes"] = [n.model_dump(mode="json") for n in project.stale_notes if n.kind in DOCUMENT_KINDS["daa"]] if project else []
    # Sans plafond : une ligne ajoutée au-delà de celles que le papier montre change aussi le tableau.
    k["tables"] = describe([line for _title, body in _sections(k, SCREEN) for line in body])
    return k


# --- Rendu Markdown ------------------------------------------------------------------------------
@dataclass(frozen=True)
class Caps:
    """Longueurs maximales d'un rendu ; ``None`` : tout est écrit."""

    rows: int | None = MAX_ROWS
    long_rows: int | None = 2 * MAX_ROWS
    components: int | None = MAX_NODES
    nodes: int = MAX_NODES
    diagrams: int | None = MAX_DIAGRAMS
    flows: int | None = MAX_FLOWS
    names: int | None = 8


PAPER = Caps()
SCREEN = Caps(rows=None, long_rows=None, components=None, nodes=60, diagrams=None, flows=None, names=None)


def _few(names: Sequence[str], cap: int | None) -> str:
    """Liste courte et sans doublon ; ce qui est omis est compté."""
    names = list(dict.fromkeys(names))
    left = len(names) - len(names[:cap])
    return ", ".join(names[:cap]) + (f" et {left} autre{'s' if left > 1 else ''}" if left else "")


def _cell(value: Any) -> str:
    return re.sub(r"(?<!\\)\|", r"\\|", re.sub(r"\s*\n\s*", " ", str(value if value not in (None, "") else "–")))


def _table(headers: Sequence[str], rows: Sequence[Sequence[Any]], total: int | None = None, key: str = "") -> list[str]:
    """``key`` : tableau qui peut recevoir une phrase à retenir (voir ``table_takeaways``)."""
    out = [*([mark(key)] if key and rows else []), "| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    out += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rows]
    if total is not None and total > len(rows):
        out += ["", f"_{len(rows)} lignes sur {total} ; la liste complète est dans `daa-knowledge.json`._"]
    return [*out, ""]


def _mmd(text: str) -> list[str]:
    return ["```mermaid", text.rstrip(), "```", ""]


def _component_diagram(comp: dict[str, Any], cap: int = MAX_NODES) -> str:
    shown = comp["nodes"][:cap]
    ids = {n["id"]: f"c{i}" for i, n in enumerate(shown)}
    lines = ["flowchart LR", *(f'    {ids[n["id"]]}["{n["label"]}"]' for n in shown)]
    lines += [f"    {ids[e['from']]} --> {ids[e['to']]}" for e in comp["edges"] if e["from"] in ids and e["to"] in ids]
    return "\n".join(lines)


def _entry_points(k: dict[str, Any]) -> str:
    """« 46 points d'entrée HTTP et 3 méthodes gRPC » : un appel gRPC n'est pas une route."""
    grpc = sum(e["method"] == "GRPC" for e in k["interfaces"]["endpoints"])
    http = len(k["interfaces"]["endpoints"]) - grpc
    return " et ".join([count(http, "point d'entrée HTTP", "points d'entrée HTTP")] * bool(http or not grpc) + [count(grpc, "méthode gRPC", "méthodes gRPC")] * bool(grpc))


def size_line(k: dict[str, Any]) -> str:
    s, parts = k["data_model"]["summary"], []
    if k["components"]["total"]:  # sans module ni paquet lu (Python), « 0 composant » serait faux
        parts.append(count(k["components"]["total"], "composant"))
    parts.append(_entry_points(k))
    if s["entities"] or not k["tables_unread"]:
        parts += [count(s["entities"], "entité"), count(s["relations"], "relation")]
    if k["tables_unread"]:
        parts.append(count(len(k["tables_unread"]), "table repérée, sans ses colonnes", "tables repérées, sans leurs colonnes"))
    return ", ".join(parts)


def _component(symbol: Any) -> str:
    """``WebHooksApi.lambda`` : le traitement n'a pas de nom, le dire vaut mieux que le nommer « lambda »."""
    owner, _, name = str(symbol).rpartition(".")
    return f"`{owner}` (fonction anonyme)" if name == "lambda" and owner else f"`{symbol}`"


def _exchanges(messages: Sequence[dict[str, Any]], cap: int | None) -> list[list[str]]:
    """Une ligne par topic ou événement : qui publie, qui reçoit. C'est l'échange qui intéresse, pas chaque classe."""
    rows: dict[str, dict[str, list[str]]] = {}
    for m in messages:
        row = rows.setdefault(m["topic"], {"out": [], "in": [], "other": [], "evidence": []})
        side = "in" if _CONSUMER_RE.search(m["kind"]) else "out" if _PRODUCER_RE.search(m["kind"]) else "other"
        who = f"`{m['service']}`" if m["service"] and m["kind"] in (CONSUMER_KIND, PRODUCER_KIND) else f"`{m['component']}`"
        if side != "other":
            row[side].append(who)
        row["evidence"].insert(0 if side == "out" else len(row["evidence"]), f"`{m['evidence']}`")  # qui publie, puis qui reçoit
    return [[f"`{topic}`", _few(r["out"], cap) or "–", _few(r["in"], cap) or "–", _few(r["evidence"], 3 if cap else None)] for topic, r in rows.items()]


def _scope(k: dict[str, Any], caps: Caps = PAPER) -> list[str]:
    commit = k["source"]["commit"]
    out = [f"- **Dépôt :** `{k['project_name']}`"
           + (f", branche `{k['source']['branch']}`" if k["source"]["branch"] else "")
           + (f", commit `{commit[:8]}`" if commit else ""),
           f"- **Taille :** {size_line(k)}"]
    said = next((a for a in k.get("answers", []) if a["topic"] == "application.objet"), None)
    if said:
        out.insert(0, f"- **Objet :** {said['answer']} ({said['author']}, {said['date']})")
    elif k.get("purpose"):
        out.insert(0, f"- **Objet déclaré :** « {k['purpose']['text']} » (`{k['purpose']['evidence']}`)")
    if place := k.get("place"):
        out.insert(0, f"- **Fait partie de l'application :** {place['application']}. {_neighbours(place)}"
                   + (f" Il intervient dans : {', '.join(place['journeys'])}." if place.get("journeys") else ""))
    # Une réponse humaine l'emporte ; sinon la lecture complète la phrase du README, qui dit rarement ce que fait le code.
    if not said and (read := next((n for n in _notes(k) if n.kind == "purpose"), None)):
        out.insert(0, f"- **Objet, selon la lecture du code par un LLM :** {read.statement} ({', '.join(f'`{e}`' for e in read.evidence)})")
    if k["style"]:
        out.append(f"- **Style observé :** {k['style']}")
    out.append("")
    if k["domains"]:
        out += ["Les domaines viennent des routes, ou des contrôleurs quand les routes ne regroupent pas. Les entités sont celles que "
                "leurs appels atteignent.", ""]
        out += _table(["Domaine", "Points d'entrée", "Dont écritures", "Entités atteintes", "Preuve"],
                      [[f"**{d['name']}**", d["endpoints"], d["writes"], _few(d["entities"], caps.names) or "–",
                        f"`{d['evidence']}`"] for d in k["domains"][: caps.rows]], len(k["domains"]), key="domaines")
    return out


def _calls(k: dict[str, Any]) -> list[dict[str, Any]]:
    """Les liens entre blocs du graphe commun, avec la ligne qui les prouve quand le code en a une."""
    read = {(x["source"], x["target"]): x for x in k.get("service_links") or []}
    if "system_graph" not in k:
        return list(read.values())
    from myarchitec.dat.system_graph import links_between

    return [read.get((x["source"], x["target"]), x) for x in links_between(k["system_graph"], "container")]


def _render_components(k: dict[str, Any], caps: Caps = PAPER) -> list[str]:
    c = k["components"]
    if not c["total"]:
        return []
    what = "modules de build" if c["level"] == "module" else "paquets"
    out = [f"{c['total']} {what}" + (f", sous `{c['prefix']}`" if c["prefix"] else "") + ". Une flèche va de l'utilisateur vers "
           "l'utilisé." + (f" Le diagramme montre les {caps.nodes} plus reliés." if c["total"] > caps.nodes else ""), ""]
    if c["edges"]:
        out += _mmd(_component_diagram(c, caps.nodes))
    elif c["total"] > 1:
        out[0] = f"{c['total']} {what}, sans dépendance de compilation entre eux."
    with_ent = any(n["entities"] for n in c["nodes"])
    out += _table(["Composant", "Utilisé par", "Utilise", *(["Entités"] if with_ent else [])],
                  [[f"`{n['label']}`", n["used_by"], n["uses"], *([n["entities"] or "–"] if with_ent else [])]
                   for n in c["nodes"][: caps.components]], c["total"], key="composants")
    if c.get("package_cycles"):
        out += [f"**{count(len(c['package_cycles']), 'cycle')} de dépendances entre paquets.** Les paquets d'une ligne dépendent les uns des autres, directement ou non ; l'ordre ne dit rien.", "",
                *(f"- {', '.join(f'`{x}`' for x in cyc)}" for cyc in c["package_cycles"][: caps.rows]), ""]
    if links := _calls(k):
        from myarchitec.dat.system_graph import graph_mermaid

        called = {n for x in links for n in (x["source"], x["target"])}
        graph = k.get("system_graph") or {"nodes": [{"name": n, "kind": "container", "technology": ""} for n in dict.fromkeys(n for x in links for n in (x["source"], x["target"]))],
                                          "links": [{**x, "status": "DECLARED"} for x in links]}
        out += ["### Appels entre services", "", "Une flèche va de l'appelant vers l'appelé. Chaque appel est lu dans le code, la configuration ou l'orchestration du dépôt.", ""]
        out += _mmd(graph_mermaid(graph, kinds=("container",), hide=[n["name"] for n in graph["nodes"] if n["name"] not in called]))
        out += _table(["Appelant", "Appelé", "Protocole", "Preuve"],
                      [[f"`{x['source']}`", f"`{x['target']}`", x["protocol"], f"`{x['path']}:{x['line']}`" if x.get("path") else "–"] for x in links[: caps.long_rows]], len(links), key="appels")
    if c["cycles"]:
        out += [f"**{count(len(c['cycles']), 'cycle')} de dépendances.** Les éléments d'une ligne dépendent les uns des autres, directement ou non ; l'ordre ne dit rien.", "",
                *(f"- {', '.join(f'`{x}`' for x in cyc)}" for cyc in c["cycles"][: caps.rows]), ""]
        if caps.rows is not None and len(c["cycles"]) > caps.rows:
            out += [f"_{caps.rows} cycles sur {len(c['cycles'])} ; la liste complète est dans `daa-knowledge.json`._", ""]
    return out


def _render_support(k: dict[str, Any]) -> list[str]:
    body = support_markdown(k.get("support") or [])
    return [mark("versions"), *body] if body else []


def _render_model(k: dict[str, Any], caps: Caps = PAPER) -> list[str]:
    m, found = k["data_model"], k["tables_unread"]
    unread = [f"{count(len(found), 'table est déclarée', 'tables sont déclarées')} dans le code ({_few(sorted({t['orm'] for t in found}), None)}). Leurs colonnes et leurs "
                "relations ne sont pas analysées par l'outil : le diagramme est à établir par l'équipe.", "",
                *_table(["Table déclarée", "Preuve"], [[f"**{t['name']}**", f"`{t['path']}:{t['line']}`"] for t in found[: caps.long_rows]], len(found))] if found else []
    if not m["entities"]:
        return unread
    out: list[str] = []
    shown = sorted(m["diagrams"], key=lambda d: -d["mermaid"].count("\n"))[: caps.diagrams]
    if len(m["diagrams"]) > len(shown):
        out += [f"{len(m['entities'])} entités, soit {len(m['diagrams'])} diagrammes par paquet. Les {len(shown)} plus grands sont "
                "ici, tous sont dans `daa-knowledge.json`.", ""]
    for d in sorted(shown, key=lambda d: d["title"]):
        out += ([f"### {d['title']}", ""] if d["title"] else []) + _mmd(d["mermaid"])
    rows = []
    for e in m["entities"][: caps.long_rows]:
        key = ", ".join(a["column"] for a in e["attributes"] if a["pk"]) or ("héritée" if e["extends"] else "–")
        name = f"{e['schema']}.{e['table']}" if e["schema"] else e["table"]
        rows.append([f"**{e['name']}**", f"`{name}`", key, len(e["attributes"]), {"DECLARED": "déclaré", "INFERRED": "convention",
                     "UNKNOWN": "non résolu"}[e["table_qualification"]], f"`{e['path']}:{e['line']}`"])
    out += _table(["Entité", "Table", "Clé", "Attributs", "Nom de table", "Preuve"], rows, len(m["entities"]), key="entites")
    owned = [(e, r) for e in m["entities"] for r in e["relations"] if r["owning"]]
    if owned:
        out += ["### Relations", ""]
        out += _table(["De", "Vers", "Cardinalité", "Porté par", "Obligatoire", "Preuve"],
                      [[e["name"] if r["field"].startswith("→") else f"{e['name']}.{r['field']}", r["target_name"], r["cardinality"],
                        ", ".join(f"`{c['name']}`" for c in r["columns"]) or (f"table `{r['join_table']}`" if r["join_table"]
                                                                            else "–"),
                        "non" if r["optional"] else "oui", f"`{r['path']}:{r['line']}`"]
                       for e, r in owned[: caps.long_rows]], len(owned), key="relations")
    read = [s for s in m["schemas"] if s["compared"]]
    if read:
        n = len(m["mismatches"])
        out += [f"Le modèle a été comparé à {len(read)} schéma(s) lu(s) dans le dépôt ({', '.join('`' + s['id'] + '`' for s in read[:4])}"
                + ("…" if len(read) > 4 else "") + ") : " + (f"**{n} écart(s)**, détaillés plus bas." if n else "**aucun écart**."), ""]
    return [*out, *unread]


def _render_interfaces(k: dict[str, Any], caps: Caps = PAPER) -> list[str]:
    i, out = k["interfaces"], []
    if i["endpoints"]:
        out += ["### API HTTP et gRPC" if any(e["method"] == "GRPC" for e in i["endpoints"]) else "### API HTTP", "", *_table(["Méthode", "Route", "Traitement", "Preuve"],
                [[{"GRPC": "gRPC", "ANY": "toutes"}.get(e["method"], e["method"]), f"`{e['route']}`", _component(e["handler"]), f"`{e['evidence']}`"] for e in
                 sorted(i["endpoints"], key=lambda e: (e["domain"], e["route"], e["method"]))[: caps.long_rows]],
                len(i["endpoints"]), key="api")]
    if i["messages"]:
        rows = _exchanges(i["messages"], caps.names)
        dotnet = any(x["kind"] == PRODUCER_KIND or x["kind"] == CONSUMER_KIND for x in i["messages"])
        note = ["Le nom d'un événement est son type C# ; la file utilisée se lit dans la configuration du bus.", ""] if dotnet else []
        out += ["### Événements", "", *note, *_table(["Événement" if dotnet else "Topic", "Publié par", "Reçu par", "Preuve"], rows[: caps.rows],
                len(rows), key="evenements")]
    if i["jobs"]:
        out += ["### Traitements planifiés et de fond", "", *_table(["Traitement", "Type", "Preuve"],
                [[f"`{j['name']}`", JOB_FR.get(j["kind"], j["kind"]), f"`{j['evidence']}`"] for j in i["jobs"][: caps.rows]], len(i["jobs"]), key="traitements")]
    ext = [[d["name"], "base de données", _few([f"`{f}`" for f in d["evidence_files"]], 3 if caps.names else None)] for d in i["datastores"]]
    ext += [[d["name"], "messagerie", _few([f"`{f}`" for f in d["evidence_files"]], 3 if caps.names else None)] for d in i.get("brokers") or []]
    ext += [[f"`{h['host']}`", f"adresse de configuration (`{h['key']}`)", f"`{h['path']}:{h['line']}`"] for h in k.get("external_hosts") or []]
    ext += [[(", ".join(f"`{t}`" for t in o.get("targets") or []) or "cible non lue") + f", via `{o['component']}`", _OUTBOUND_FR.get(o["kind"], o["kind"].replace("_", " ")),
             f"`{o['path']}:{o['line']}`"] for o in i["outbound"]]
    if ext:
        out += ["### Systèmes externes", "", *_table(["Système", "Nature", "Preuve"], ext[: caps.rows], len(ext), key="externes")]
    return out


def _render_service_flows(k: dict[str, Any], caps: Caps) -> list[str]:
    found = k.get("service_flows") or {}
    flows, untraced = found.get("flows") or [], found.get("untraced") or []
    if not flows:
        return []
    shown = flows[: caps.diagrams]
    out = ["### Flux entre services", "",
           "Un service publie un événement, un autre y réagit et publie à son tour. Les événements issus d'un même traitement peuvent s'exclure : "
           "le schéma montre tous les cas."
           + (f" Les {len(shown)} plus étendus sont ici ; les {len(flows)} sont dans `daa-knowledge.json`." if len(shown) < len(flows) else ""), ""]
    for f in shown:
        start = f"**{f['title']}**, dans `{f['service']}` (`{f['evidence']}`), touche {count(len(f['services']) - 1, 'autre service', 'autres services')}."
        if f.get("also"):
            start += f" Une partie de cette suite part aussi de {_few([f'`{a}`' for a in f['also']], 4)}."
        out += [start, "", *_mmd(f["mermaid"])]
        rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for s in f["steps"]:
            rows[s["event"]].append(s)
        # Une ligne par événement ; la preuve de réception est au chapitre des interfaces.
        out += _table(["Événement", "Publié par", "Reçu par", "Événements qui suivent", "Preuve"],
                      [[f"`{event}`", f"`{each[0]['from']}`", ", ".join(f"`{s['to']}`" for s in each),
                        ", ".join(dict.fromkeys(f"`{short_event(e)}`" for s in each for e in s["then"])) or "–", f"`{each[0]['sent']}`"] for event, each in rows.items()])
    if untraced:
        out += ["Le déclencheur de ces événements n'a pas été suivi jusqu'à une route ou un traitement : "
                + _few([f"`{u['event']}` (de `{u['from']}`, `{u['evidence']}`)" for u in untraced], caps.names) + ".", ""]
    return out


def _render_flows(k: dict[str, Any], caps: Caps = PAPER) -> list[str]:
    between = _render_service_flows(k, caps)
    if not k["flows"]:
        return between
    shown = k["flows"][: caps.flows]
    out = [*between, *(["### Flux dans un service", ""] if between else []), "Un flux par domaine, celui qui traverse le plus de classes. Les appels sont suivis sur deux niveaux."
           + (f" Les {len(shown)} plus étendus sont ici ; les {len(k['flows'])} sont dans `daa-knowledge.json`."
              if len(shown) < len(k["flows"]) else ""), ""]
    for f in shown:
        # Le chemin d'abord : « reset-password : … » serait pris pour un mot de passe et masqué.
        out += [f"### `{f['title']}` ({f['domain']})", "", f"Traité par `{f['entry_symbol']}` (`{f['evidence']}`).", "",
                *_mmd(f["mermaid"])]
    return out


def _neighbours(place: dict[str, Any]) -> str:
    """Qui dépend de ce projet et de qui il dépend, en une phrase."""
    me = place["part"]
    calls = [f"{x['target']} ({x['label']})" for x in place["links"] if x["source"] in me and x["target"] not in me and x["kind"] != "database"]
    called = [f"{x['source']} ({x['label']})" for x in place["links"] if x["target"] in me and x["source"] not in me and x["kind"] != "database"]
    shares = [(x["target"] if x["source"] in me else x["source"]) + f" ({x['label']})" for x in place["links"] if x["kind"] == "database"
              and (x["source"] in me) != (x["target"] in me)]
    said = [f"{verb} {', '.join(dict.fromkeys(who))}" for verb, who in (("s'adresse à", calls), ("est sollicité par", called), ("partage une base avec", shares)) if who]
    return f"Ce projet {' ; il '.join(said)}." if said else "Aucun échange avec les autres dépôts n'a été lu dans son code."


def _story(k: dict[str, Any], sources: Sources | None = None) -> list[tuple[str, list[str]]]:
    raw = k.get("story")
    return story_sections(Story.model_validate(raw), shared=sources) if raw else []


def _notes(k: dict[str, Any], key: str = "code_notes") -> list[CodeNote]:
    return [CodeNote.model_validate(n) for n in k.get(key) or []]


def _rule_value(rule: dict[str, Any], notes: Sequence[CodeNote]) -> str:
    """Valeur lue dans le code ; pour un composant dont on n'a que le nom, l'explication du LLM si elle existe."""
    if rule["values"] != "-":
        return str(rule["values"])
    note = find_note(notes, "rule", names=re.findall(r"`([^`]+)`", str(rule["rule"])), ref=str(rule["evidence"]))
    return f"{note.statement} (lecture LLM)" if note else "à lire"


def _render_reading(k: dict[str, Any]) -> list[str]:
    kinds = [x for x in DOCUMENT_KINDS["daa"] if x not in ("purpose", TAKEAWAY)]
    redo = sort_notes([*_notes(k), *_notes(k, "stale_code_notes")], k.get("tables") or [])[1]
    return [*render_notes(_notes(k), kinds), *stale_line(_notes(k, "stale_code_notes"), kinds),
            *([f"Phrases à retenir retirées parce que leur tableau ou le code cité a changé, à refaire : {', '.join(redo)}.", ""] if redo else [])]


def _origin(k: dict[str, Any]) -> str:
    if k.get("story"):
        return "un LLM pour les premiers chapitres, par lecture statique du code pour les suivants"
    if k.get("code_notes"):
        return "lecture statique du code, complétée par les lectures d'un LLM, signalées comme telles"
    return "lecture statique du code, sans LLM"


def _by_class(rules: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Les règles d'un même fichier se lisent ensemble, dans l'ordre du premier rang de chacun."""
    first: dict[str, int] = {}
    for n, r in enumerate(rules):
        first.setdefault(str(r["evidence"]).strip("`").rpartition(":")[0], n)
    return sorted(rules, key=lambda r: first[str(r["evidence"]).strip("`").rpartition(":")[0]])


def _render_rules(k: dict[str, Any], caps: Caps = PAPER) -> list[str]:
    out: list[str] = []
    notes = _notes(k)
    if k["rules"]:
        out += _table(["Règle lue dans le code", "Valeur", "Preuve"],
                      [[r["rule"].replace(" (contenu à détailler)", ""), _rule_value(r, notes), f"`{str(r['evidence']).strip('`')}`"] for r in _by_class(k["rules"][: caps.rows])], len(k["rules"]), key="regles")
    a = k["access"]
    if a["components"] or a["guarded_endpoints"]:
        out += ["### Contrôles d'accès", ""]
        if a["guarded_endpoints"]:
            n = a["guarded_endpoints"]
            out += [f"{n} point{'s' if n > 1 else ''} d'entrée sur {a['endpoints']} porte{'nt' if n > 1 else ''} un contrôle lisible dans le code.", ""]
        if a["components"]:
            out += _table(["Composant", "Règle", "Rôles", "Preuve"],
                          [[f"`{c['component']}`", c["rule"], ", ".join(map(str, c["roles"])), f"`{c['evidence']}`"]
                           for c in a["components"][: caps.rows]], len(a["components"]), key="acces")
    return out


def _tags(tags: Sequence[dict[str, Any]]) -> str:
    """Étiquettes d'une métrique, avec leurs valeurs quand le code les écrit."""
    return ", ".join("variables" if t["key"].startswith("{") else f"`{t['key']}`" + (f" ({', '.join(t['values'][:6])})" if t["values"] else "")
                     for t in tags)


def _app_names(names: Sequence[str], total: int, cap: int | None) -> str:
    return "toutes" if len(names) == total else _few(names, cap) or "aucune reconnue"


def _health_rows(k: dict[str, Any], short: int | None, names: int | None) -> list[list[Any]]:
    m = k["metrics"]
    apps, many = m["applications"], len(m["applications"]) > 1
    signals = (("Contrôle de santé", "health"), ("Journaux structurés", "logs"), ("Traces distribuées", "traces"))
    rows = []
    for title, key in signals:
        seen_in = [a for a in apps if a["observability"][key]]
        if key == "health" and not seen_in and (dev := [a for a in apps if a["observability"].get("health_development")]):
            rows.append([title, "**en développement seulement**", _few([f"`{a['observability']['health_development']}`" for a in dev], short)])
            continue
        rows.append([title, (_app_names([a["name"] for a in seen_in], len(apps), names) if many else "oui") if seen_in else "**rien lu**",
                     _few([f"`{a['observability'][key]}`" for a in seen_in], short) or "–"])
    for title, key in (("Sondes Kubernetes", "probes"), ("Règles d'alerte", "alerts"), ("Tableaux de bord", "dashboards")):
        found = m["platform"][key]
        if key != "probes" or found or m["platform"]["workloads"]:
            rows.append([title, f"{len(found)} fichier(s)" if found else "**rien lu**", _few([f"`{e}`" for e in found], short) or "–"])
    return rows


def _render_supervision(k: dict[str, Any], caps: Caps = PAPER) -> list[str]:
    """Une page : ce qui est observé, ce qu'il faut faire d'abord. Le reste est en annexe."""
    m, advice = k["metrics"], k["supervision_advice"]
    if not m["applications"]:
        return []
    out = [f"**{len(m['custom'])} métrique(s) spécifique(s)** écrite(s) dans le code et **{len(m['packages'])} ensemble(s)** fourni(s) par des librairies. "
           "Le détail est en annexe.", "",
           "### Santé, journaux, traces et alertes", "", *_table(["Signal", "Lu dans le dépôt", "Preuve"], _health_rows(k, 2, 3))]
    if advice["actions"]:
        out += ["### Recommandations de supervision", "", ADVICE_NOTE, "",
                *_table(["N°", "Action recommandée", "Pourquoi ici", "Comment"],
                        [[a["id"], a["action"], a["why"] + (f" (`{a['evidence']}`)" if a["evidence"] else ""), a["how"]] for a in advice["actions"][:5]],
                        len(advice["actions"]))]
    if advice["indicators"]:
        out += [f"Indicateurs à suivre d'abord : {', '.join(i['subject'][:1].lower() + i['subject'][1:] for i in advice['indicators'][:5])}. "
                "Leurs alertes, les KPI et les métriques métier proposées sont en annexe.", ""]
    return out


ADVICE_NOTE = ("**Ce qui suit est une recommandation d'Argos Architect, pas un état des lieux.** Elle est déduite de ce que fait le code et de ce qui n'y a pas été lu. "
               "L'équipe et l'exploitation la valident ; les seuils viennent de leurs objectifs de service et de leurs mesures.")


def _render_metrics(k: dict[str, Any], caps: Caps = PAPER) -> list[str]:
    """Annexe : métriques du code (toutes, sans plafond), ensembles des librairies, exposition et absences."""
    m = k["metrics"]
    apps, custom, packages = m["applications"], m["custom"], m["packages"]
    if not apps:
        return []
    many, short = len(apps) > 1, 3 if caps.names else None
    out = [f"**{len(custom)} métrique(s) spécifique(s)** écrite(s) dans le code et **{len(packages)} ensemble(s)** fourni(s) par des librairies. "
           + m["coverage"]["note"], ""]
    out += ["### Métriques par application", ""]
    out += _table(["Application", "Spécifiques", "Ensembles", "Collecte", "Preuve"],
                  [["dépôt entier" if a["whole_repository"] else f"**{a['name']}**", a["custom"] or "**aucune**", a["sets"] or "**aucun**",
                    ", ".join(a["exposure"]["ways"]) or {"sans objet": "sans objet", "à vérifier": "à vérifier"}.get(a["exposure"]["status"], "**aucune lue**"),
                    f"`{(a['exposure']['evidence'] or [a['entry'] or '–'])[0]}`"] for a in apps[: caps.rows]], len(apps), key="metriques-applications")
    out += ["### Métriques spécifiques", ""]
    if custom:
        seen = any(c["prometheus_name"] for c in custom)
        rows = []
        for c in custom:
            kind = c["type"] + (f" ({c['unit']})" if c["unit"] else "") + "".join(f", {o}" for o in c["options"])
            rows.append([f"`{c['name']}`", *([f"`{c['prometheus_name']}`" if c["prometheus_name"] else "–"] if seen else []), kind, c["description"],
                         _tags(c["tags"]), *([_app_names(c["apps"], len(apps), short)] if many else []),
                         _few([f"`{e['path']}:{e['line']}`" for e in c["evidence"]], short)])
        out += _table(["Métrique", *(["Nom Prometheus"] if seen else []), "Type", "Description", "Étiquettes",
                       *(["Applications"] if many else []), "Preuve"], rows, key="metriques")
        notes = []
        if any(c["type"] in ("minuteur", "distribution", "observation") and c["prometheus_name"] for c in custom):
            notes.append("Dans Prometheus, un minuteur ou une distribution donne plusieurs séries : `_count`, `_sum` et `_max`.")
        if any(not c["name_resolved"] for c in custom):
            notes.append("Une partie de nom entre accolades est calculée à l'exécution.")
        if via := sorted({c["via"].split(".")[0] for c in custom if c["via"]}):
            notes.append(f"Les métriques créées par une fabrique du projet ({_few([f'`{v}`' for v in via], 4)}) sont citées là où elle est appelée.")
        if any(c["default_name"] for c in custom):
            notes.append("Une annotation sans nom prend celui de la librairie, par exemple `method.timed`.")
        out += [" ".join(notes), ""] if notes else []
    else:
        out += ["**Aucune métrique spécifique n'a été lue dans le code.** L'activité métier de l'application n'est donc pas mesurée par elle-même.", ""]
    out += ["### Ensembles fournis par des librairies", ""]
    if packages:
        out += _table(["Ensemble", "Métriques", "Ce qui est mesuré", "Fourni par", *(["Applications"] if many else []), "Preuve"],
                      [[p["set"], ", ".join(f"`{x.strip()}`" for x in p["metrics"].split(",")),
                        p["measures"] + (f" ({p['note']})" if p["note"] else "") + (" ; **désactivé en partie ou en totalité par la configuration**" if p["disabled"] else ""),
                        p["library"], *([_app_names(p["apps"], len(apps), short)] if many else []), f"`{p['evidence']}`"] for p in packages], key="ensembles")
    else:
        out += ["**Aucun ensemble de métriques n'est apporté par une librairie connue.** Ni le moteur d'exécution, ni les requêtes HTTP, ni la base ne sont mesurés.", ""]
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for a in m["absences"]:
        grouped[a["detail"]].append(a)
    nameless = [c for c in custom if not c["description"]]
    if grouped or nameless:
        out += ["### Absences constatées", ""]
        rows = [[detail, _app_names([a["app"] for a in items if a["app"]], len(apps), caps.names) if items[0]["app"] else "–",
                 _few([f"`{a['evidence']}`" for a in items if a["evidence"]], short)] for detail, items in grouped.items()]
        if nameless:
            rows.append([f"{len(nameless)} métrique(s) spécifique(s) sur {len(custom)} sans description.", "–", "–"])
        out += _table(["Constat", "Applications", "Preuve"], rows)
    if m["unmetered"]:
        total = len(m["unmetered"])
        out += ["### Traitements sans métrique spécifique", "",
                "La classe de ces traitements ne porte aucune métrique. La dernière colonne dit si une librairie les mesure malgré tout.", ""]
        out += _table(["Traitement", "Nature", "Preuve", "Mesuré par une librairie"],
                      [[f"`{x['name']}`", x["nature"], f"`{x['evidence']}`",
                        ", ".join(f"`{y.strip()}`" for y in x["covered_by"].split(",")) if x["covered_by"] else "**non**"] for x in m["unmetered"][: caps.rows]], total, key="sans-metrique")
    return out


def _render_supervision_advice(k: dict[str, Any], caps: Caps = PAPER) -> list[str]:
    """Ce qu'il faudrait superviser. Chaque titre dit « recommandation » : rien ici n'est un constat."""
    advice = k["supervision_advice"]
    if not advice["actions"] and not advice["indicators"]:
        return []
    apps = k["metrics"]["applications"]
    many = len(apps) > 1

    def where(names: Sequence[str]) -> list[str]:
        return [_app_names(names, len(apps), 3 if caps.names else None)] if many else []

    out = [ADVICE_NOTE, "", advice["summary"], ""]
    if advice["kpis"]:
        out += ["### Recommandation : KPI à suivre", "",
                "Un KPI se compare à un objectif et se lit sur la durée ; un indicateur, plus bas, sert à alerter. "
                "**Les objectifs restent à fixer** par la personne citée : le code ne les donne pas.", ""]
        out += _table(["KPI", "Famille", "Calcul", "Mesuré avec", "Période", "Objectif fixé par"],
                      [[x["kpi"], x["family"], x["formula"], x["source"], x["period"], x["owner"]] for x in advice["kpis"]])
    if advice["indicators"]:
        out += ["### Recommandation : indicateurs à suivre et alertes", ""]
        out += _table(["À surveiller", "Indicateur", *(["Applications"] if many else []), "Aujourd'hui", "Alerter quand", "Regarder d'abord"],
                      [[i["subject"], i["indicator"], *where(i["apps"]), i["status"], i["alert"], i["first_look"]] for i in advice["indicators"]])
    if advice["business"]:
        rows = advice["business"][: caps.rows]
        out += ["### Recommandation : métriques métier à ajouter", "",
                "Les noms sont des propositions, formées sur les routes et les traitements du code. Une étiquette `resultat` (`succes`, `refus`, `erreur`) évite un nom par cas ; "
                "un identifiant de client ou de commande n'a pas sa place dans une étiquette.", ""]
        out += _table(["Métrique proposée", "Type", "Ce qu'elle dirait", "Où la poser"],
                      [[f"`{b['name']}`", b["type"], b["question"], f"{_component(b['component'])} (`{b['evidence']}`)"] for b in rows], len(advice["business"]))
    return out


def _render_gaps(k: dict[str, Any], caps: Caps = PAPER) -> list[str]:
    m, out = k["data_model"], []
    if m["mismatches"]:
        main = [x for x in m["mismatches"] if x["severity"] != "low" or caps.rows is None] or m["mismatches"]
        out += ["### Écarts entre le code et le schéma", ""]
        low = len(m["mismatches"]) - len(main)
        out += _table(["Gravité", "Table", "Colonne", "Constat", "Code", "Schéma"],
                      [[_SEVERITY[x["severity"]], f"`{x['table']}`", f"`{x['column']}`" if x["column"] else "–", x["detail"],
                        f"`{x['code_evidence']}`" if x["code_evidence"] else "–",
                        f"`{x['schema_evidence']}`" if x["schema_evidence"] else "–"] for x in main[: caps.rows]], len(main), key="ecarts")
        if low:
            out += [f"{low} écart(s) de gravité faible sont dans `daa-knowledge.json`.", ""]
    if k["layer_leaks"]:
        kinds = defaultdict(list)
        for x in k["layer_leaks"]:
            kinds[x["detail"]].append(x["path"])
        out += ["### Couplages entre couches", "",
                *(f"- {d} {len(p)} fichier(s), par exemple `{p[0]}`." for d, p in kinds.items()), ""]
    limits = Counter(x["kind"] for x in m["limits"])
    if limits:
        first = {x["kind"]: x for x in reversed(m["limits"])}
        out += ["### Limites de lecture du modèle de données", "",
                *(f"- {first[kind]['detail']}" + (f" ({n} cas de ce type)" if n > 1 else "") for kind, n in limits.most_common()), ""]
    return out


def _render_answers(answers: list[dict[str, Any]]) -> list[str]:
    if not answers:
        return []
    return ["Ces réponses sont déclarées par une personne, pas lues dans le code.", "",
            *_table(["Question", "Réponse", "Répondu par", "Date", "Référence"],
                    [[a["question"], a["answer"], a["author"], a["date"] + (" (à reconfirmer)" if a["stale"] else ""), a["evidence"] or "–"]
                     for a in answers])]


SUPERVISION_ANNEX = "Annexe : supervision en détail"


def _sections(k: dict[str, Any], caps: Caps) -> list[tuple[str, list[str]]]:
    # Accordé ici : la phrase à retenir d'un tableau se rattache au texte tel qu'il est imprimé.
    return [(title, [settle_plurals(line) for line in body]) for title, body in _bodies(k, caps)]


def _bodies(k: dict[str, Any], caps: Caps) -> list[tuple[str, list[str]]]:
    return [
        ("Périmètre et domaines", _scope(k, caps)),
        ("Composants et dépendances", _render_components(k, caps)),
        ("Versions et fin de support", _render_support(k)),
        ("Modèle de données", _render_model(k, caps)),
        ("Interfaces", _render_interfaces(k, caps)),
        ("Flux principaux", _render_flows(k, caps)),
        ("Règles de gestion et contrôles d'accès", _render_rules(k, caps)),
        ("Lecture du code par un LLM", _render_reading(k)),
        ("Supervision applicative", _render_supervision(k, caps)),
        ("Écarts et dettes", _render_gaps(k, caps)),
        ("Réponses apportées", _render_answers(k.get("answers", []))),
        ("Questions ouvertes", ["Le code ne répond pas à ces questions. Chacune a un destinataire.", "",
                               *_table(["N°", "Question", "À poser à", "Pourquoi"],
                                       [[q["id"], q["question"], q["recipient"], q["why"]] for q in k["questions"]])]
         if k["questions"] else []),
        (SUPERVISION_ANNEX, [*_render_metrics(k, caps), *_render_supervision_advice(k, caps)]),
    ]


def render_daa_markdown(k: dict[str, Any], caps: Caps = PAPER) -> str:
    """Le dossier en Markdown ; ``SCREEN`` lève les limites de longueur prévues pour le papier."""
    kept = sort_notes(_notes(k), k.get("tables") or [])[0]
    sections = [(title, place(body, kept)) for title, body in _sections(k, caps)]
    sources = Sources(set(k.get("outdated_evidence") or []))
    if story := _story(k, sources):
        # Le récit d'abord, puis ce qui appelle une réponse ; les inventaires servent de référence et ferment le dossier.
        asked = [s for s in sections if s[0] == "Questions ouvertes"]
        sections = [*story, *asked, *(s for s in sections if s not in asked), ("Sources du récit", sources.table())]
        first = len(story) + len([s for s in asked if s[1]]) + 1
        story[0][1].insert(1, f"_Les chapitres 1 à {len(story)} racontent l'application. À partir du chapitre {first}, le dossier devient un inventaire de référence, à consulter au besoin._")
    lines = [f"# Dossier d'architecture applicative : {k['project_name']}", "",
             f"_Généré le {k['generated_at']} par {_origin(k)}. Chaque ligne cite sa preuve._", ""]
    for n, (title, body) in enumerate(((t, b) for t, b in sections if b), 1):
        lines += [f"## {n}. {title}", "", *body]
    return redact_text("\n".join(lines).rstrip() + "\n", code_context=True).text


DAA_FORMATS = ("md", "json", "docx", "html")


def generate_daa(source_path: str | Path, output_dir: str | Path, ref: str | None = None,
                 extra_excludes: Sequence[str] = (), project_name: str | None = None,
                 formats: Sequence[str] | None = None) -> dict[str, Any]:
    """Écrit ``daa.md``, ``daa-knowledge.json``, ``daa.docx`` (avec ses ``figures/``) et ``daa.html`` dans ``output_dir``."""
    if unknown := [f for f in formats or () if f not in DAA_FORMATS]:
        raise AuditError(ErrorCode.INVALID_INPUT, f"Format(s) de DAA inconnu(s) : {', '.join(unknown)}. Attendu : {', '.join(DAA_FORMATS)}.")
    if formats is not None and not formats:
        raise AuditError(ErrorCode.INVALID_INPUT, "Aucun format de DAA demandé.")
    local = Path(str(source_path)).expanduser()
    out = prepare_output_dir(Path(output_dir), local if local.is_dir() else None, create_evidence=False, create_work=False)
    with use_project(source_path, ref=ref, output_dirs=(out, out.parent)) as project:
        return _write_daa(out, build_daa_knowledge(source_path, ref=ref, extra_excludes=extra_excludes,
                                                   project_name=project_name or project.config.project_name),
                          formats if formats is not None else project.config.daa_formats or DAA_FORMATS)


def _write_daa(out: Path, k: dict[str, Any], formats: Sequence[str]) -> dict[str, Any]:
    markdown = render_daa_markdown(k)
    files: dict[str, str] = {}
    warnings: list[str] = []
    if "md" in formats:
        (out / "daa.md").write_text(markdown, encoding="utf-8")
        files["md"] = str(out / "daa.md")
    if "json" in formats:
        (out / "daa-knowledge.json").write_text(json.dumps(k, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
        files["json"] = str(out / "daa-knowledge.json")
    if "docx" in formats:
        from .docx import write_daa_docx

        word = write_daa_docx(k, markdown, out)
        files["docx"] = word["path"]
        warnings += [word["warning"]] if word["warning"] else []
    if "html" in formats:
        from .html import write_daa_html

        files["html"] = write_daa_html(k, out)
    written = len(sort_notes(_notes(k), k["tables"])[0])
    # Les phrases se demandent sur un DAA déjà généré : l'agent qui lit le code doit savoir qu'il reste ce pas.
    left = len(k["tables"]) - written if k["code_notes"] and "json" in formats else 0
    return {"project_name": k["project_name"], "generated_files": files, "warnings": warnings,
            **({"next_step": f"{left} tableau(x) sans phrase à retenir : `get_reading_plan` les donne (`takeaway`), `record_code_notes` les enregistre, puis relancer cet outil."} if left else {}),
            "summary": {"domains": len(k["domains"]), "components": k["components"]["total"],
                        "endpoints": len(k["interfaces"]["endpoints"]), "flows": len(k["flows"]), "rules": len(k["rules"]),
                        "questions": len(k["questions"]), "tables": len(k["tables"]), "takeaways": written, "story_chapters": len(_story(k)), "code_notes": len(k.get("code_notes") or []), "stale_code_notes": len(k.get("stale_code_notes") or []), "metrics": k["metrics"]["summary"], **k["data_model"]["summary"]}}
