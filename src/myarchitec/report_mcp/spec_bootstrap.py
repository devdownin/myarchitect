"""Pré-remplissage déterministe (`spec-data.draft.json`) depuis topologie, surfaces et audit lié."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
import json
from pathlib import Path
import re
from typing import Any

from myarchitec.common.application_story import Story, render_chapter, story_banner
from myarchitec.common.code_notes import CodeNote, find_note, level_of
from myarchitec.common.french import ECOSYSTEM_FR, ROLE_FR, TOPOLOGY_FR, count
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.project import use_project
from myarchitec.common.redaction import redact_text
from myarchitec.common.workspace import prepare_output_dir
from myarchitec.dat.system_graph import graph_mermaid, links_between, names_of
from myarchitec.repo_mcp.nfr_candidates import propose_nfr_candidates
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces
from myarchitec.repo_mcp.topology import discover_project_topology

from . import spec_facts
from .case_titles import http_title, job_title, tool_title
from .spec_registry import build_spec_registry_from_draft, load_spec_registry, save_spec_registry
from .spec_renderer import validate_and_render_spec_bundle


def _anchor_dict(item: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not item or not item.get("path"):
        return []
    s_line = max(1, int(item.get("start_line") or 1))
    e_line = max(s_line, int(item.get("end_line") or s_line))
    return [
        {
            "file": str(item["path"]).replace("\\", "/"),
            "symbol": str(item.get("symbol") or "").strip() or None,
            "start_line": s_line,
            "end_line": e_line,
        }
    ]


def _fmt_ev(item: dict[str, Any] | None) -> str:
    if not item or not item.get("path"):
        return "-"
    path = str(item["path"])
    s_line = item.get("start_line")
    e_line = item.get("end_line")
    if s_line is not None and e_line is not None and int(e_line) != int(s_line):
        return f"`{path}:{s_line}-{e_line}`"
    if s_line is not None:
        return f"`{path}:{s_line}`"
    return f"`{path}:1`"


def _safe_id(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", value)
    if not cleaned or cleaned[0].isdigit():
        return f"n_{cleaned}"
    return cleaned


# Un service de Compose lancé depuis une image connue, quand rien d'autre ne dit quelle base l'application utilise.
_BACKING_IMAGES = (("postgres", "datastores", "PostgreSQL"), ("mysql", "datastores", "MySQL"), ("mariadb", "datastores", "MariaDB"),
                   ("mongo", "datastores", "MongoDB"), ("redis", "datastores", "Redis"), ("kafka", "brokers", "Kafka"), ("rabbitmq", "brokers", "RabbitMQ"))


def _graph_context(graph: dict[str, Any], apps: list[dict[str, Any]], entry_paths: list[str]) -> str:
    """Le graphe commun, précédé de ceux qui l'utilisent : ils arrivent là où aucun bloc n'appelle, sauf un traitement de fond."""
    paths = {str(a.get("name")): str(a.get("path") or ".") for a in apps}
    calls = links_between(graph, "container")
    called, calling = {x["target"] for x in calls}, {x["source"] for x in calls}
    behind = {x["source"] for x in links_between(graph, "container", "broker")}
    doors = [n for n in names_of(graph, "container") if n not in called
             and (n in calling or n not in behind or (path := paths.get(n, ".")) == "." or any(p.startswith(path + "/") for p in entry_paths))]
    users = "Utilisateurs / Clients API"
    return graph_mermaid(graph, before=(users,), entries=[(users, n) for n in doors])


def _build_context_mermaid(
    project_name: str,
    topology: dict[str, Any],
    links: list[dict[str, Any]] | None = None,
    entry_paths: list[str] | None = None,
    graph: dict[str, Any] | None = None,
) -> str:
    """``graph`` : le graphe commun aux documents ; ``entry_paths`` : fichiers des points d'entrée, qui disent qui reçoit un appelant.

    Sans ``graph`` (surfaces lues ailleurs), le schéma vient de la topologie et de ``links``.
    """
    apps = topology.get("applications") or []
    if graph and graph.get("nodes"):
        return _graph_context(graph, apps, entry_paths or [])
    inter = topology.get("inter_service_signals") or {}
    shown = spec_facts.deployed(apps)
    if len(shown) < 2:
        shown = [{"name": project_name, "datastores": sorted({d for a in apps for d in a.get("datastores", [])} | set(inter.get("shared_datastores", []))),
                  "brokers": sorted({b for a in apps for b in a.get("brokers", [])} | set(inter.get("shared_brokers", [])))}]
        needed = {str(d).lower() for x in inter.get("compose_dependencies") or [] if isinstance(x, dict) and isinstance(x.get("depends_on"), list) for d in x["depends_on"]}
        for word, key, label in _BACKING_IMAGES:
            if label not in shown[0][key] and any(word in n for n in needed):
                shown[0][key].append(label)
    lines = ["flowchart LR", '    Users["Utilisateurs / Clients API"]']
    names = {str(a["name"]): _safe_id(f"app_{a['name']}") for a in shown[:MAX_CONTEXT_APPS]}
    lines += [f'    {nid}["{name}"]' for name, nid in names.items()]
    if len(shown) > MAX_CONTEXT_APPS:
        lines.append(f'    others["{count(len(shown) - MAX_CONTEXT_APPS, "autre application", "autres applications")}"]')
    for ds in sorted({d for a in shown for d in a.get("datastores", [])})[:8]:
        lines.append(f'    {_safe_id(f"ds_{ds}")}[("{ds}")]')
    for br in sorted({b for a in shown for b in a.get("brokers", [])})[:8]:
        lines.append(f'    {_safe_id(f"br_{br}")}[["{br}"]]')
    edges: list[str] = []
    for link in inter.get("compose_dependencies") or []:
        if not isinstance(link, dict):
            continue
        src = str(link.get("source") or link.get("from") or "")
        targets = link.get("depends_on") if "depends_on" in link else link.get("to")
        for dst in [targets] if isinstance(targets, str) else targets or []:
            # Un service de Compose qui n'est pas une application du dépôt (nginx, zipkin) n'a pas de bloc à relier.
            if src in names and str(dst) in names:
                edges.append(f"    {names[src]} --> {names[str(dst)]}")
    edges += [f"    {names[x['source']]} --> {names[x['target']]}" for x in links or [] if x["source"] in names and x["target"] in names]
    called = {e.rsplit(" ", 1)[-1] for e in edges}
    calling = {e.split()[0] for e in edges}
    # Reçoit les utilisateurs : ce qu'aucune application n'appelle, sauf un traitement de fond (ni route, ni appel, mais une messagerie).
    for app in shown[:MAX_CONTEXT_APPS]:
        nid, path = names[str(app["name"])], str(app.get("path") or ".")
        served = path == "." or any(p.startswith(path + "/") for p in entry_paths or [])
        if nid not in called and (served or nid in calling or not app.get("brokers")):
            lines.append(f"    Users --> {nid}")
    lines += edges
    for app in shown[:MAX_CONTEXT_APPS]:
        nid = names[str(app["name"])]
        lines += [f"    {nid} --> {_safe_id(f'ds_{ds}')}" for ds in app.get("datastores", [])]
        lines += [f"    {nid} --> {_safe_id(f'br_{br}')}" for br in app.get("brokers", [])]
    return "\n".join(dict.fromkeys(lines))


def _derive_project_name(
    project_name: str | None,
    topology: dict[str, Any],
    audit_data: dict[str, Any] | None,
    source_path: str | Path,
) -> str:
    if project_name and project_name.strip():
        return project_name.strip()
    if audit_data and audit_data.get("metadata", {}).get("project"):
        return str(audit_data["metadata"]["project"])
    src = topology.get("source") or {}
    loc = str(src.get("location") or source_path).strip().rstrip("/")
    tail = loc.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if tail.endswith(".git"):
        tail = tail[:-4]
    if tail and not tail.endswith(("-spec-src", "-audit-src")) and not tail.startswith("tmp"):
        return tail
    apps = topology.get("applications") or []
    if apps and apps[0].get("name") and not str(apps[0]["name"]).endswith("-spec-src"):
        return str(apps[0]["name"])
    return "Projet"


# Plafonds du brouillon. Ce qui les dépasse est compté dans `coverage` et affiché dans le document.
MAX_DOMAINS = 20
MAX_USE_CASES = 30
# Connexion, consentement, diagnostic, bus de messages : utiles au système, pas son métier.
_PLUMBING_RE = re.compile(
    r"\b(?:log ?(?:in|out)|sign ?(?:in|out)|register|challenge|callback|consents?|device|grants?|oauth2?|oidc|token|home|index|errors?|fallback|diagnostics?"
    r"|health\w*|actuator|liveness|readiness|ping|version|swagger|redoc|openapi|favicon|access denied|user code capture|event bus|outbox|migrat\w+|seed\w*"
    r"|webhook received|redirect)\b", re.I)
_WRITE_NAME_RE = re.compile(r"^(?i:add|apply|approve|book|buy|cancel|checkout|close|confirm|create|delete|import|open|order|pay|place|process|publish|register|reject|remove|save"
                            r"|send|ship|start|submit|transfer|update|validate"
                            r"|ajouter|annuler|cr[eé]er|enregistrer|envoyer|exp[eé]dier|modifier|payer|supprimer|valider)(?=[A-Z_]|$)")
MAX_RULES = 40
MAX_CONTEXT_APPS = 12
MAX_INTERFACES = 80
MAX_SCENARIOS = 12

# Points d'entrée côté serveur. Une route d'écran ou un appel client n'est pas un déclencheur.
SERVER_ENDPOINT_KINDS = ("spring_http", "jaxrs_http", "aspnet_controller", "aspnet_minimal_api", "python_http", "grpc_method")
CONSUMER_KINDS = ("kafka_listener", "kafka_consumer", "scs_stream_listener", "dotnet_event_consumer")
# @Async exécute en arrière-plan ce qu'un autre appelle : ce n'est pas un déclencheur.
JOB_KINDS = ("spring_scheduled", "java_executor", "dotnet_hosted_service", "quartz_job")
_TOPIC_IN_ANNOTATION_RE = re.compile(r'topics?\s*=\s*\{?\s*"([^"]+)"')
_VERSION_SEG_RE = re.compile(r"^v\d+$", re.IGNORECASE)
# Contrôleur d'exemple des modèles ASP.NET : ce n'est pas une fonctionnalité.
_SAMPLE_SYMBOL_RE = re.compile(r"^WeatherForecast(?:Controller)?\b")
_DI_JOB_SYMBOL_RE = re.compile(r"(?:Extensions|Registration|Startup|DependencyInjection)$", re.IGNORECASE)
_GENERIC_TOPIC_HINTS = frozenset({"topic", "topics", "topicname", "topic_name"})

TRIGGER_FAMILIES = (
    ("http", "Points d'entrée HTTP et gRPC"),
    ("mcp", "Outils MCP"),
    ("wcf", "Opérations WCF"),
    ("consumer", "Consommateurs de messages"),
    ("job", "Tâches planifiées et de fond"),
)


def _owner(symbol: str) -> str:
    return symbol.rsplit(".", 1)[0] if "." in symbol else symbol


def _route_segments(ep: dict[str, Any]) -> list[str]:
    route = str((ep.get("details") or {}).get("route") or "")
    # `/vets` et `/vets.html` présentent la même chose sous deux formes.
    segs = [re.sub(r"(?<=\w)\.(?:html?|json|xml|jsp|do)$", "", s) for s in route.strip("/").split("/") if s and not s.startswith("{") and s.strip("*")]
    while segs and (segs[0].lower() == "api" or _VERSION_SEG_RE.match(segs[0])):
        segs = segs[1:]
    return segs


def _assign_http_domains(http: list[dict[str, Any]]) -> None:
    """Domaine = premier segment de route qui distingue.

    Un préfixe porté par presque toutes les routes (`/api/agent/…`) n'est pas un domaine : il rangeait
    184 routes en 4 domaines, dont un de 180. On le retire tant qu'il couvre 80 % des routes et que
    les routes qu'il couvre se répartissent ensuite sur plusieurs segments.
    """
    segs = {id(t): _route_segments(t["item"]) for t in http}
    while True:
        firsts = [sg[0] for sg in segs.values() if len(sg) >= 2]
        if not firsts:
            break
        head, n = max(((h, firsts.count(h)) for h in set(firsts)), key=lambda hn: (hn[1], hn[0]))
        nexts = {sg[1] for sg in segs.values() if len(sg) >= 2 and sg[0] == head}
        if n < 0.8 * len(segs) or len(nexts) < 2:
            break
        # Ne pas éclater un petit contrôleur/service dédié (ex. 3 routes /conformite/{entree,sortie,update})
        if len(segs) < 5 and len(nexts) < 4:
            break
        segs = {k: (sg[1:] if len(sg) >= 2 and sg[0] == head else sg) for k, sg in segs.items()}
    for t in http:
        sg = segs[id(t)]
        t["domain"] = sg[0] if sg else (_owner(str(t["item"].get("symbol") or "Cœur")).removesuffix("Controller") or "Cœur")


def _topic_of(item: dict[str, Any]) -> str:
    det = item.get("details") or {}
    for key in ("topic", "event", "topic_pattern", "property", "property_hint"):
        val = det.get(key)
        if not val:
            continue
        s_val = str(val).strip()
        if key == "property_hint" and s_val.lower() in _GENERIC_TOPIC_HINTS:
            continue
        return s_val
    m = _TOPIC_IN_ANNOTATION_RE.search(str(det.get("annotation") or ""))
    if m:
        return m.group(1)
    if det.get("candidates"):
        return " | ".join(det["candidates"])
    return "topic non résolu"


MAX_TECHNICAL = 40
# Un nom de constante qui désigne un réglage du mécanisme, pas une règle du métier.
TECHNICAL_NAME_RE = re.compile(
    r"TIMEOUT|RETR(Y|IES)|ATTEMPT|POOL|BUFFER|CACHE|THREAD|BATCH|TOP_?[PK]|TEMPERATURE|TOKEN|PORT|CONNECT|BACKOFF"
    r"|INTERVAL|DELAY|TTL|LOG|PAGE|CHUNK|QUEUE|HEARTBEAT|POLL|SOCKET|MEMORY|HEAP|BYTES|CONCURREN|PARALLEL|WORKER"
    r"|WORD|CHAR|EMBEDDING|VECTOR|PROMPT|MODEL|LLM|SAMPLE|PREVIEW|WIDTH|HEIGHT|DEPTH|BACKLOG"
    r"|PATH|FILE|DIR|URL|HOST|SNAPSHOT|HISTORY",
    re.IGNORECASE,
)
_TRIVIAL_CONSTRAINT_RE = re.compile(r"^(?:@NotBlank|@NotEmpty|@NotNull|\[Required\]|NotEmpty|NotNull)(?:\s+(?:@NotBlank|@NotEmpty|@NotNull|\[Required\]|NotEmpty|NotNull))*$")


# Ce qu'une annotation de validation impose, dans l'ordre où on le dit. Le texte d'origine reste en paramètre.
_MEANINGS: tuple[tuple[str, str], ...] = (
    (r"\b(?:NotBlank|NotEmpty|NotNull|Required)\b", "obligatoire"),
    (r"\b(?:EmailAddress|Email)\b", "adresse e-mail valide"),
    (r"StringLength\((\d+),\s*MinimumLength\s*=\s*(\d+)\)", "{2} à {1} caractères"),
    (r"Size\(\s*min\s*=\s*(\d+)\s*,\s*max\s*=\s*(\d+)\s*\)", "taille de {1} à {2}"),
    (r"Size\(\s*max\s*=\s*(\d+)\s*\)", "taille de {1} au plus"),
    (r"Size\(\s*min\s*=\s*(\d+)\s*\)", "taille de {1} au moins"),
    (r"(?:StringLength|MaxLength|MaximumLength)\((\d+)\)", "{1} caractères au plus"),
    (r"(?:MinLength|MinimumLength)\((\d+)\)", "{1} caractères au moins"),
    (r"Range\(\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*\)", "de {1} à {2}"),
    (r"Digits\([^)]*integer\s*=\s*(\d+)", "nombre de {1} chiffres au plus"),
    (r"(?:Compare|Equal)\(\"(\w+)\"\)", "identique à `{1}`"),
    (r"\b(?:Pattern|RegularExpression|Matches)\b", "format imposé"),
    (r"\bPositiveOrZero\b", "positif ou nul"), (r"\bPositive\b", "strictement positif"), (r"\bPast\b", "date passée"),
    (r"\bFuture\b", "date future"), (r"\bPastOrPresent\b", "date passée ou du jour"), (r"\bFutureOrPresent\b", "date du jour ou future"),
    (r"@Min\((?:value\s*=\s*)?(-?\d+)", "{1} au moins"), (r"@Max\((?:value\s*=\s*)?(-?\d+)", "{1} au plus"),
)


def _constraint_meaning(value: str) -> str:
    said = []
    for pattern, text in _MEANINGS:
        if m := re.search(pattern, value):
            for i, group in enumerate(m.groups(), 1):
                text = text.replace(f"{{{i}}}", group)
            said.append(text)
    return ", ".join(said) or "valeur contrainte"


def _constant_words(name: str) -> str:
    # MaxRetryCount → MAX_RETRY_COUNT : un seul motif pour les deux conventions.
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).upper()


def is_technical_setting(name: str) -> bool:
    return bool(TECHNICAL_NAME_RE.search(_constant_words(name)))


def _split_rules(
    hints: list[dict[str, Any]], nfr_candidates: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Règles métier candidates, rangées par force de preuve, et réglages techniques à part.

    Le brouillon présentait `DEFAULT_TOP_P` ou une longueur minimale de mot comme des règles métier
    « fait », et une énumération d'états par son seul nom.
    """
    ranked: list[tuple[int, dict[str, Any]]] = []
    technical: list[dict[str, str]] = []
    # Un validateur dont les contraintes sont lues n'est plus « à détailler ».
    read = {(h.get("path"), _owner(str(h.get("symbol") or ""))) for h in hints if h.get("kind") == "validation_constraint"}
    for hint in _merge_required(hints):
        det = hint.get("details") or {}
        kind = hint.get("kind")
        sym = str(hint.get("symbol") or "-")
        ev = _fmt_ev(hint)
        if kind == "state_enum":
            values = [str(v) for v in det.get("values") or []]
            transitions = det.get("transitions") or []
            row = {"rule": f"États de `{sym}`", "values": " · ".join(values)[:160] or "-",
                   "info_level": "fact", "evidence": ev}
            states = {"name": sym, "values": values, "transitions": transitions, "assigned": det.get("assigned") or {},
                      "evidence": ev} if values else None
            # Sans transition ni affectation lue, c'est une classification : pas de diagramme à en tirer.
            if states and not transitions and not states["assigned"]:
                states = None
            ranked.append((0 if transitions else 3, {"row": row, "states": states, "item": hint}))
        elif kind == "validation_constraint":
            value = str(det.get("value") or "-")
            if det.get("fields"):
                names = ", ".join(f"`{f}`" for f in det["fields"])
                ranked.append((5, {"row": {"rule": f"`{sym}` : champs obligatoires", "values": names[:200], "info_level": "fact", "evidence": ev},
                                   "item": hint}))
                continue
            trivial = bool(_TRIVIAL_CONSTRAINT_RE.match(value))
            # Pas de « : » après le champ : « Password : obligatoire » a la forme d'un secret, et le contrôle final bloque le document.
            meaning = "obligatoire" if trivial else _constraint_meaning(value)
            ranked.append((5 if trivial else 1, {"row": {
                "rule": f"`{sym}`{'' if meaning.startswith('obligatoire') else ','} {meaning}", "values": value[:120],
                "info_level": "fact", "evidence": ev}, "item": hint}))
        elif kind == "threshold_constant":
            value = str(det.get("value") or "-")
            # Un seuil est un nombre : un chemin ou une chaîne ne se compare à rien.
            if is_technical_setting(sym) or not re.search(r"\d", value):
                technical.append({"name": sym, "value": value[:80], "evidence": ev})
            else:
                ranked.append((2, {"row": {"rule": f"Seuil `{sym}`", "values": value[:80],
                                           "info_level": "deduction", "evidence": ev}, "item": hint}))
        elif kind == "rule_component":
            if any(p == hint.get("path") for p, _owner_name in read):
                continue
            ranked.append((4, {"row": {"rule": f"Composant de règles `{sym}` (contenu à détailler)", "values": "-",
                                       "info_level": "hypothesis", "evidence": ev}, "item": hint}))
    for cand in nfr_candidates:
        if cand.get("type") != "business":
            continue
        thr = cand.get("threshold") or {}
        value = f"{thr.get('comparator', '')} {thr.get('value')} {cand.get('unit') or ''}".strip() if thr else str(cand.get("raw_value"))
        ranked.append((2, {"row": {"rule": f"Seuil de configuration `{cand['key']}` ({cand.get('why')})",
                                   "values": value[:80], "info_level": "deduction",
                                   "symbol": str(cand.get("key") or ""),
                                   "evidence": f"`{cand['source']}`"}}))
    # À tour de rôle entre les familles : vingt énumérations ne doivent pas évincer les seuils.
    groups: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for rank, cand in ranked:
        groups[rank].append({**cand, "rank": rank})
    ordered: list[dict[str, Any]] = []
    queues = [groups[k] for k in sorted(groups)]
    while any(queues):
        for queue in queues:
            if queue:
                ordered.append(queue.pop(0))
    return ordered, technical


def _merge_required(hints: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Les champs obligatoires d'une même classe tiennent en une règle : sept lignes « obligatoire » n'en disent pas plus."""
    by_class: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for h in hints:
        if h.get("kind") == "validation_constraint" and _TRIVIAL_CONSTRAINT_RE.match(str((h.get("details") or {}).get("value") or "-")):
            by_class[(str(h.get("path")), _owner(str(h.get("symbol") or "-")))].append(h)
    groups = {id(hs[0]): (owner, hs) for (_p, owner), hs in by_class.items() if len(hs) > 2}
    drop = {id(h) for _o, hs in groups.values() for h in hs[1:]}
    out = []
    for h in hints:
        if id(h) in groups:
            owner, hs = groups[id(h)]
            fields = [str(x["symbol"]).rsplit(".", 1)[-1] for x in hs]
            lines = [int(x.get("start_line") or 1) for x in hs]
            out.append({**h, "symbol": owner, "start_line": min(lines), "end_line": max(lines), "details": {**h["details"], "fields": fields}})
        elif id(h) not in drop:
            out.append(h)
    return out


def _reached(det: dict[str, Any]) -> str:
    names = [f"`{e}`" for e in det.get("entities") or []]
    return f"Entités lues ou écrites : {', '.join(names)}." if names else ""


def _ref(path: str, line: int) -> str:
    return f"`{path}:{line}`"


def _uc_evidence(item: dict[str, Any]) -> list[str]:
    det = item.get("details") or {}
    refs = [_fmt_ev(item)]
    access_ev = (det.get("access") or {}).get("evidence")
    if access_ev:
        refs.append(_fmt_ev(access_ev))
    refs += [_ref(c["path"], c["line"]) for c in (det.get("calls") or [])[:3]]
    return list(dict.fromkeys(refs))


SCOPE_FR = {"method": "sur la méthode", "class": "sur la classe", "group": "sur le groupe de routes", "config": "règle par chemin"}


def _access_text(item: dict[str, Any]) -> str | None:
    access = (item.get("details") or {}).get("access")
    if not access:
        return None
    rule = f"`{access['rule']}`"
    if access.get("evidence"):
        rule += f" ({_fmt_ev(access['evidence'])})"
    if access.get("anonymous"):
        return f"Accès ouvert sans authentification : {rule}."
    if access.get("roles"):
        return f"Rôle {' ou '.join(access['roles'])} requis : {rule}."
    return f"Appelant authentifié : {rule}."


def _access_actor(item: dict[str, Any]) -> str | None:
    access = (item.get("details") or {}).get("access")
    if not access:
        return None
    if access.get("anonymous"):
        return "Anonyme"
    return ", ".join(access.get("roles") or []) or "Utilisateur authentifié"


def _calls_flow(trig: dict[str, Any]) -> str | None:
    calls = (trig["item"].get("details") or {}).get("calls") or []
    if not calls:
        return None
    steps = [f"1. {trig['entry']}"] + [
        f"{i}. Appelle `{c['symbol']}` ({_ref(c['path'], c['line'])})." for i, c in enumerate(calls, start=2)
    ]
    return "\n".join(steps)


def _errors_text(item: dict[str, Any]) -> str | None:
    errors = (item.get("details") or {}).get("errors") or []
    return "Relevés dans le code : " + ", ".join(f"`{e}`" for e in errors) + "." if errors else None


def _actors_and_permissions(
    triggers: list[dict[str, Any]], sec_bounds: list[dict[str, Any]]
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Acteurs = rôles et politiques lus dans le code, jamais une classe de configuration.

    Le brouillon présentait `SecurityConfig` comme un acteur et ne relevait ni les politiques par
    méthode ni les chemins ouverts sans authentification.
    """
    permissions: list[dict[str, str]] = []
    roles: dict[str, str] = {}
    for sb in sec_bounds:
        if sb.get("kind") != "path_rule":
            continue
        det = sb.get("details") or {}
        actor = "Anonyme" if det.get("anonymous") else (", ".join(det.get("roles") or []) or "Utilisateur authentifié")
        verb = f"{det['http_method']} " if det.get("http_method") else ""
        permissions.append(
            {"actor": actor, "surface": verb + ", ".join(f"`{p}`" for p in det.get("paths") or []),
             "rights": f"`{det.get('rule')}`, règle par chemin", "evidence": _fmt_ev(sb)}
        )
        for r in det.get("roles") or []:
            roles.setdefault(r, _fmt_ev(sb))
    by_rule: dict[str, list[dict[str, Any]]] = defaultdict(list)
    undetermined: list[dict[str, Any]] = []
    for trig in triggers:
        if trig["family"] not in ("http", "mcp", "wcf"):
            continue
        access = (trig["item"].get("details") or {}).get("access")
        if not access:
            undetermined.append(trig)
        elif access.get("scope") != "config":
            by_rule[access["rule"]].append(trig)
    for rule, trigs in by_rule.items():
        access = trigs[0]["item"]["details"]["access"]
        actor = _access_actor(trigs[0]["item"]) or "-"
        surfaces = ", ".join(t["label"] for t in trigs[:5]) + (f" (+{len(trigs) - 5})" if len(trigs) > 5 else "")
        permissions.append(
            {"actor": actor, "surface": surfaces, "rights": f"`{rule}`, {SCOPE_FR.get(access['scope'], access['scope'])}",
             "evidence": _fmt_ev(trigs[0]["item"])}
        )
        for r in access.get("roles") or []:
            roles.setdefault(r, _fmt_ev(trigs[0]["item"]))
    if undetermined:
        permissions.append(
            {"actor": "Non déterminé", "surface": f"{count(len(undetermined), 'point d’entrée', 'points d’entrée')} : " + ", ".join(t["label"] for t in undetermined[:5]) + (f" (+{len(undetermined) - 5})" if len(undetermined) > 5 else ""),
             "rights": "À préciser : aucune règle d'accès lue sur la méthode, la classe, le groupe de routes ni le chemin",
             "evidence": _fmt_ev(undetermined[0]["item"])}
        )
    actors = [
        {"name": r, "role": "Rôle applicatif", "auth": "Lu dans les règles d'accès", "evidence": ev}
        for r, ev in roles.items()
    ]
    if any(p["actor"] == "Anonyme" for p in permissions):
        actors.append({"name": "Anonyme", "role": "Appelant non authentifié", "auth": "Aucune",
                       "evidence": next(p["evidence"] for p in permissions if p["actor"] == "Anonyme")})
    if not actors and triggers:
        actors.append({"name": "Utilisateur / Client API", "role": "Consomme les points d'entrée exposés",
                       "auth": "À confirmer par lecture sécurité", "evidence": _fmt_ev(triggers[0]["item"])})
    return actors, permissions[:40]


def _collect_triggers(
    endpoints: list[dict[str, Any]],
    messaging: list[dict[str, Any]],
    jobs: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Chaque déclencheur avec sa famille, son domaine et le texte de son cas d'usage."""
    triggers: list[dict[str, Any]] = []
    ignored: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()

    def add(item: dict[str, Any], **fields: Any) -> None:
        key = (fields["family"], item.get("path"), item.get("start_line"), item.get("symbol"))
        if key not in seen:
            seen.add(key)
            triggers.append({"item": item, **fields})

    for ep in endpoints:
        kind = str(ep.get("kind") or "")
        det = ep.get("details") or {}
        sym = str(ep.get("symbol") or "-")
        if _SAMPLE_SYMBOL_RE.match(sym) or "weatherforecast" in str(det.get("route") or "").lower():
            if not any(i["symbol"] == _owner(sym) for i in ignored):
                ignored.append({**ep, "symbol": _owner(sym), "reason": "contrôleur d'exemple du modèle ASP.NET"})
            continue
        if kind in SERVER_ENDPOINT_KINDS:
            method = str(det.get("method") or "ACTION")
            route = str(det.get("route") or "/")
            add(
                ep, family="http", domain="", label=f"{method} {route}", title=http_title(det, method, route, sym),
                entry=f"Réception sur `{route}`.",
                actor="Client / Opérateur", trigger=f"Invocation `{method} {route}` (`{sym}`)",
                main_flow=f"1. Réception sur `{route}`.\n2. Traitement par `{sym}`, sans appel relevé vers une autre méthode du dépôt (à détailler).",
                error_flows=f"Aucun code d'erreur relevé par l'extraction : à vérifier dans `{sym}`.",
                postconditions=f"Réponse retournée à l'appelant. {_reached(det)}".strip(),
            )
        elif kind == "mcp_tool":
            tool = str(det.get("tool_name") or sym)
            # Un domaine par classe d'outils : chaque outil formait sinon son propre domaine.
            add(
                ep, family="mcp", domain=_owner(sym), label=tool, title=tool_title(det, tool, sym),
                entry=f"Appel de `{tool}`.",
                actor="Agent / client MCP", trigger=f"Appel de l'outil `{tool}` (`{sym}`)",
                main_flow=f"1. Appel de `{tool}`.\n2. Traitement par `{sym}` (à détailler).",
                error_flows="Erreurs d'outil à vérifier dans l'implémentation.",
                postconditions="Résultat d'outil retourné.",
            )
        elif kind == "wcf_operation":
            contract = str(det.get("contract") or _owner(sym))
            op = str(det.get("operation") or sym)
            domain = re.sub(r"^I(?=[A-Z])", "", contract).removesuffix("Service").removesuffix("Contract") or contract
            add(
                ep, family="wcf", domain=domain, label=f"{contract}.{op}",
                title=http_title(det, "Opération WCF", f"{contract}.{op}", f"{contract}.{op}"), entry=f"Réception de `{op}`.",
                actor="Client SOAP", trigger=f"Appel de l'opération `{op}` du contrat `{contract}`",
                main_flow=f"1. Réception de `{op}`.\n2. Traitement par l'implémentation de `{contract}` (à détailler).",
                error_flows="Fautes SOAP (`FaultContract`) à vérifier dans l'implémentation.",
                postconditions="Réponse SOAP retournée.",
            preconditions="À compléter par lecture du binding et de la sécurité WCF.",
            )

    _assign_http_domains([t for t in triggers if t["family"] == "http"])

    consumer_by_owner: dict[str, dict[str, Any]] = {}
    consumer_by_path: dict[str, dict[str, Any]] = {}
    for ev in messaging:
        if str(ev.get("kind") or "") not in CONSUMER_KINDS:
            continue
        topic = _topic_of(ev)
        sym = str(ev.get("symbol") or "-")
        cls_name = _owner(sym)
        det = ev.get("details") or {}
        if topic == "topic non résolu":
            expr = str(det.get("topic_expression") or "").strip()
            topic_desc = f"topic configuré (`{expr}`)" if expr else "topic configuré"
            domain = str(ev.get("service") or "") or cls_name
            lbl = f"lecture Kafka ({cls_name})"
            title = f"Traiter les messages Kafka ({cls_name})"
            entry = f"Lecture du message Kafka ({topic_desc}) par `{cls_name}`."
            actor = "Producteur Kafka (topic configuré)"
            trigger_txt = f"Message Kafka reçu ({topic_desc}, `{sym}`)"
            main_flow = f"1. {entry}\n2. Traitement par `{sym}` (à détailler)."
        elif det.get("event"):
            domain = str(ev.get("service") or "") or cls_name
            lbl = f"événement {topic}"
            title = f"Traiter l'événement {topic}"
            entry = f"Réception de l'événement `{topic}`."
            actor = f"Émetteur de l'événement `{topic}`"
            trigger_txt = f"Événement `{topic}` reçu (`{sym}`)"
            main_flow = f"1. {entry}\n2. Traitement par `{sym}` (à détailler)."
        else:
            domain = str(ev.get("service") or "") or topic.split(".", 1)[0]
            lbl = f"lecture {topic}"
            title = f"Traiter les messages de {topic}"
            entry = f"Lecture du message sur `{topic}`."
            actor = f"Producteur du topic `{topic}`"
            trigger_txt = f"Message reçu sur `{topic}` (`{sym}`)"
            main_flow = f"1. Lecture du message sur `{topic}`.\n2. Traitement par `{sym}` (à détailler)."
        before_len = len(triggers)
        add(
            ev, family="consumer", domain=domain, label=lbl, title=title,
            entry=entry,
            actor=actor, trigger=trigger_txt,
            main_flow=main_flow,
            error_flows="Rejeu, DLQ ou abandon à vérifier dans le consommateur.",
            postconditions="Message traité et acquitté (à vérifier)." if det.get("event") else "Message traité et offset validé (à vérifier).",
            preconditions="À compléter (format du message attendu)." if det.get("event") else "À compléter (format du message attendu, groupe de consommateurs).",
        )
        if len(triggers) > before_len:
            added_trig = triggers[-1]
            consumer_by_owner.setdefault(cls_name, added_trig)
            if ev.get("path"):
                consumer_by_path.setdefault(str(ev["path"]), added_trig)

    for job in jobs:
        kind = str(job.get("kind") or "")
        if kind not in JOB_KINDS:
            continue
        sym = str(job.get("symbol") or "-")
        cls_name = _owner(sym)
        det = job.get("details") or {}
        if kind == "dotnet_hosted_service":
            if _DI_JOB_SYMBOL_RE.search(cls_name):
                if not any(i["symbol"] == cls_name for i in ignored):
                    ignored.append({**job, "symbol": cls_name, "reason": "enregistrement DI (AddHostedService)"})
                continue
            # Fusionner avec le consommateur Kafka de la même classe/fichier pour éviter les doublons UC
            linked_consumer = consumer_by_owner.get(cls_name) or (
                consumer_by_path.get(str(job.get("path"))) if job.get("path") else None
            )
            if linked_consumer is not None:
                c_det = linked_consumer["item"].setdefault("details", {})
                if not c_det.get("calls") and det.get("calls"):
                    c_det["calls"] = det["calls"]
                continue
        if kind == "quartz_job":
            actor, how = f"Planificateur {det.get('framework') or 'Quartz'}", "déclenchement planifié (planning à lire dans la configuration Quartz)"
        elif kind == "java_executor":
            actor, how = "Planificateur interne", "exécution répétée par `ScheduledExecutorService`"
        elif kind == "spring_scheduled":
            actor, how = "Planificateur Spring", f"planification `@Scheduled({det.get('config') or ''})`"
        else:
            actor, how = "Hôte .NET", "démarrage du service hébergé"
        add(
            job, family="job", domain="Traitements planifiés", label=sym, title=job_title(sym),
            entry=f"Déclenchement de `{sym}`.",
            actor=actor, trigger=f"{how[0].upper()}{how[1:]} (`{sym}`)",
            main_flow=f"1. Déclenchement de `{sym}`.\n2. Traitement (à détailler).",
            error_flows="Échec, reprise et exécution concurrente à vérifier.",
            postconditions="Traitement terminé (effets à préciser).",
            preconditions="À compléter (planning, état ou configuration requis).",
        )
    return triggers, ignored


def _plumbing(trig: dict[str, Any]) -> bool:
    """Un déclencheur technique : on lit les mots de la route, ou du traitement, jamais son service."""
    det = trig["item"].get("details") or {}
    words = str(det.get("route") or "") if trig["family"] == "http" else str(trig["item"].get("symbol") or "") if trig["family"] == "job" else ""
    if trig["family"] == "http" and not words.strip("/ "):
        return True
    return bool(_PLUMBING_RE.search(re.sub(r"[^A-Za-z0-9]+", " ", re.sub(r"\{[^}]*\}|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", words))))


def _importance(trig: dict[str, Any], publishers: set[str]) -> int:
    """Ce qui change une donnée ou déclenche une suite passe avant ce qui la lit ; la technique ferme la liste."""
    det = trig["item"].get("details") or {}
    symbol = str(trig["item"].get("symbol") or "")
    method = str(det.get("method") or "").upper()
    name = str(det.get("operation") or det.get("tool_name") or str(det.get("route") or "").rpartition("/")[2] or symbol.rpartition(".")[2]) if trig["family"] != "consumer" else ""
    score = 0
    if method in ("POST", "PUT", "PATCH", "DELETE") or method not in ("GET", "HEAD") and trig["family"] in ("http", "wcf", "mcp") and _WRITE_NAME_RE.match(name):
        score += 4 + (method == "POST" and bool(det.get("entities")))  # une création ouvre le cycle de vie que les autres suivent
    elif trig["family"] == "consumer":
        score += 1 if re.match(r"_|internal\b|topic non résolu", str(_topic_of(trig["item"]))) else 3
    elif trig["family"] in ("job", "mcp", "wcf"):  # un outil MCP ou une opération WCF est un usage que l'équipe a nommé
        score += 2 if trig["family"] == "job" else 3
    score += 2 * bool(det.get("entities")) + 2 * (_owner(symbol) in publishers)
    return score - 20 * _plumbing(trig)


def _by_importance(domains: list[list[dict[str, Any]]], publishers: set[str], room: int) -> list[dict[str, Any]]:
    """Les plus importants d'abord ; chaque cas retenu fait reculer les autres du même domaine, pour qu'aucun n'occupe toute la place."""
    left = [sorted(((_importance(t, publishers), t) for t in trigs), key=lambda x: -x[0]) for trigs in domains]
    taken = [0] * len(left)
    out: list[dict[str, Any]] = []
    while len(out) < room and any(left):
        k = max((k for k in range(len(left)) if left[k]), key=lambda k: (left[k][0][0] - taken[k] * 0.75, -k))
        out.append(left[k].pop(0)[1])
        taken[k] += 1
    return out


def _merged(triggers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deux versions d'une même route dans une même classe : un cas d'usage, avec les deux preuves."""
    kept: dict[tuple[str, ...], dict[str, Any]] = {}
    for t in triggers:
        key = (t["family"], t["domain"], t["label"], _owner(str(t["item"].get("symbol") or "")))
        if key in kept and t["family"] == "http":
            kept[key].setdefault("same", []).append(t)
        else:
            kept[key if key not in kept else (*key, str(id(t)))] = t
    return list(kept.values())


def _coverage(
    surfaces_res: dict[str, Any],
    triggers: list[dict[str, Any]],
    ranked_domains: list[tuple[str, list[dict[str, Any]]]],
    use_cases: list[dict[str, Any]],
    rule_hints: list[dict[str, Any]],
    business_rules: list[dict[str, Any]],
    ignored: list[dict[str, Any]],
    in_intent: set[int],
) -> dict[str, Any]:
    """Ce qui a été trouvé et ce qui a été retenu : le brouillon dit ce qu'il a laissé de côté."""
    selected = {(ev, uc["title"]) for uc in use_cases for ev in uc["evidence"]}
    families = []
    for family, label in TRIGGER_FAMILIES:
        found = [t for t in triggers if t["family"] == family]
        kept = [t for t in found if id(t) in in_intent or (_fmt_ev(t["item"]), t["title"]) in selected]
        families.append({"family": family, "label": label, "found": len(found), "kept": len(kept)})
    counts = surfaces_res.get("counts") or {}
    surfaces = surfaces_res.get("surfaces") or {}
    capped = {
        k: {"found": counts.get(k, len(v)), "read": len(v)}
        for k, v in surfaces.items()
        if (surfaces_res.get("truncated") or {}).get(k)
    }
    return {
        "triggers": families,
        "domains": {"found": len(ranked_domains), "kept": min(len(ranked_domains), MAX_DOMAINS)},
        "use_cases": {"found": len(triggers), "kept": sum(f["kept"] for f in families)},
        "business_rules": {"found": len(rule_hints), "kept": len(business_rules)},
        "extraction_capped": capped,
        "ignored": [{"symbol": i["symbol"], "reason": i["reason"]} for i in ignored],
        "partial": bool(capped)
        or sum(f["kept"] for f in families) < len(triggers)
        or len(ranked_domains) > MAX_DOMAINS
        or len(business_rules) < len(rule_hints),
    }


def _intents(domains: list[tuple[str, list[dict[str, Any]]]], notes: list[CodeNote]) -> list[tuple[CodeNote, list[dict[str, Any]]]]:
    """Cas d'usage regroupés par intention : un formulaire et son enregistrement servent un seul but."""
    cases = [n for n in notes if n.kind == "usecase"]
    taken: set[int] = set()
    out = []
    for note in cases[:MAX_USE_CASES]:
        wanted = {c.casefold() for c in note.covers}
        mine = [t for _dom, trigs in domains for t in trigs
                if id(t) not in taken and wanted & {str(t["label"]).casefold(), str(t["item"].get("symbol") or "").casefold()}]
        if mine:
            taken |= {id(t) for t in mine}
            out.append((note, mine))
    return out


def _intent_case(index: int, note: CodeNote, trigs: list[dict[str, Any]], feat_of: dict[str, str]) -> dict[str, Any]:
    feats = list(dict.fromkeys(f for t in trigs if (f := feat_of.get(t["domain"]))))
    # Un accès lu dans le code ne s'efface pas devant une interprétation.
    access = list(dict.fromkeys(a for t in trigs if (a := _access_text(t["item"]))))
    actors = list(dict.fromkeys(_access_actor(t["item"]) or t["actor"] for t in trigs))
    return {
        "id": f"UC-{index:03d}", "feature": feats[0] if feats else None, "linked_features": feats, "title": note.subject, "info_level": level_of(note),
        "symbol": str(trigs[0]["item"].get("symbol") or note.subject), "source_anchors": [a for t in trigs for a in _anchor_dict(t["item"])],
        "evidence": list(dict.fromkeys([*(f"`{e}`" for e in note.evidence), *(_fmt_ev(t["item"]) for t in trigs)])),
        "actor": ", ".join(actors), "trigger": ", ".join(f"`{t['label']}`" for t in trigs),
        "preconditions": " ".join([*access, note.preconditions or ("" if access else "Aucune relevée dans le code.")]).strip(),
        "main_flow": "\n".join([note.statement, *(f"{i}. {s}" for i, s in enumerate(note.steps, 1))]),
        "error_flows": note.errors or "Aucune erreur prévue dans le code cité.", "postconditions": note.postconditions,
    }


def _domain_label(domain: str) -> str:
    """Le segment de route ou la classe, écrit comme un nom : `webhook-received` → « Webhook received »."""
    words = re.sub(r"[-_.]+", " ", re.sub(r"(?<=[a-z0-9])(?=[A-Z][a-z])", " ", domain)).strip()
    return words[:1].upper() + words[1:] or domain


def _domain_summary(trigs: list[dict[str, Any]], labels: list[str]) -> str:
    methods = [str((t["item"].get("details") or {}).get("method") or "").upper() for t in trigs if t["family"] == "http"]
    parts = []
    if methods:
        reads = sum(m in ("GET", "HEAD", "OPTIONS") for m in methods)
        writes = sum(m in ("POST", "PUT", "PATCH", "DELETE") for m in methods)
        grpc = sum(m == "GRPC" for m in methods)
        split = [count(n, one, many) for n, one, many in ((reads, "en lecture", "en lecture"), (writes, "en écriture", "en écriture"),
                                                         (len(methods) - reads - writes - grpc, "de verbe libre", "de verbe libre")) if n]
        if len(methods) > grpc:
            parts.append(count(len(methods) - grpc, "route") + (f" ({', '.join(split)})" if len(split) > 1 else " " + split[0].split(" ", 1)[1]))
        if grpc:
            parts.append(count(grpc, "méthode gRPC", "méthodes gRPC"))
    for family, one, many in (("mcp", "outil MCP", "outils MCP"), ("wcf", "opération WCF", "opérations WCF"), ("consumer", "consommateur de messages",
                              "consommateurs de messages"), ("job", "traitement planifié ou de fond", "traitements planifiés ou de fond")):
        if n := sum(t["family"] == family for t in trigs):
            parts.append(count(n, one, many))
    entities = list(dict.fromkeys(e for t in trigs for e in (t["item"].get("details") or {}).get("entities") or []))
    return ", ".join(parts) + (f". Entités : {', '.join(entities[:6])}" if entities else "") + ". " + (
        "Exemples : " if len(trigs) > len(labels) else "") + ", ".join(f"`{x}`" for x in labels) + "."


def _name_domains(rows: list[dict[str, str]], domains: list[tuple[str, list[dict[str, Any]]]], intents: list[tuple[CodeNote, list[dict[str, Any]]]],
                  notes: list[CodeNote]) -> None:
    """Un domaine porte le mot du métier et ce qu'on y fait, au lieu d'un segment d'URL et d'un compte de routes."""
    words = {c.casefold(): n.subject for n in notes if n.kind == "term" for c in n.covers}
    for row, (dom, trigs) in zip(rows, domains, strict=True):
        if word := words.get(dom.casefold()):
            row["name"] = f"{word} (`{dom}`)"
        mine = {id(t) for t in trigs}
        if goals := [n.subject for n, ts in intents if mine & {id(t) for t in ts}]:
            row["summary"] = " ; ".join(goals)
            if not word and len(goals) == 1:
                row["name"] = goals[0]


def _scenarios(triggers: list[dict[str, Any]], machines: list[dict[str, Any]], start: int) -> list[dict[str, Any]]:
    """Scénarios que le code prouve : un accès refusé, une transition d'état, puis des cas nominaux avec ce qu'ils touchent.

    « Un appelant authentifié… les effets attendus sont persistés » était écrit pour toute route, y compris un GET anonyme.
    """
    out: list[dict[str, Any]] = []

    def add(title: str, given: str, when: str, then: str, evidence: str) -> None:
        if start + len(out) < MAX_SCENARIOS:
            out.append({"id": f"SCN-{start + len(out) + 1:03d}", "title": title, "given": given, "when": when, "then": then,
                        "qualification": "INFERRED", "evidence": evidence})

    exposed = [t for t in triggers if t["family"] in ("http", "mcp", "wcf")]
    rules: set[str] = set()
    for t in exposed:
        access = (t["item"].get("details") or {}).get("access")
        if access and not access.get("anonymous") and access["rule"] not in rules and len(rules) < 4:
            rules.add(access["rule"])
            who = f"un appelant sans le rôle {' ou '.join(access['roles'])}" if access.get("roles") else "un appelant non authentifié"
            add(f"Accès refusé à {t['label']}", who, f"il appelle `{t['label']}`", f"l'accès est refusé par la règle `{access['rule']}`",
                _fmt_ev(access.get("evidence") or t["item"]))
    moves = [(m["name"], tr) for m in machines for tr in m.get("transitions") or [] if tr["from"] != "[*]"]
    for name, tr in moves[:4]:
        add(f"{name} : {tr['from']} vers {tr['to']}", f"un `{name}` à l'état `{tr['from']}`", f"`{tr['by']}` s'exécute",
            f"l'état devient `{tr['to']}`", f"`{tr['path']}:{tr['line']}`")
    for t in exposed:
        det = t["item"].get("details") or {}
        access = det.get("access")
        given = ("un appelant quelconque" if access and access.get("anonymous") else f"un appelant avec le rôle {' ou '.join(access['roles'])}"
                 if access and access.get("roles") else "un appelant authentifié" if access else "un appelant (accès à préciser)")
        entities = ", ".join(f"`{e}`" for e in det.get("entities") or [])
        add(t["title"], given, f"il appelle `{t['label']}`", f"`{t['item'].get('symbol') or t['label']}` répond"
            + (f" après avoir lu ou écrit {entities}" if entities else ""), _fmt_ev(t["item"]))
    return out


INTERFACE_FR = {
    "spring_http": "API HTTP", "jaxrs_http": "API HTTP", "aspnet_controller": "API HTTP", "aspnet_minimal_api": "API HTTP", "python_http": "API HTTP",
    "grpc_method": "gRPC", "mcp_tool": "Outil MCP", "wcf_operation": "Service WCF", "kafka_listener": "Consommateur Kafka",
    "kafka_consumer": "Consommateur Kafka", "scs_stream_listener": "Consommateur Kafka", "kafka_producer": "Producteur Kafka",
    "dotnet_event_consumer": "Événement reçu (bus .NET)", "dotnet_event_producer": "Événement publié (bus .NET)",
    "spring_scheduled": "Tâche planifiée", "spring_async": "Traitement asynchrone", "dotnet_hosted_service": "Service de fond .NET",
    "quartz_job": "Tâche Quartz", "java_executor": "Tâche répétée",
}
STORE_FR = {"jpa_entity": "Entité JPA", "ef_dbcontext": "Contexte EF Core", "domain_record": "Objet de domaine", "sql_migration_table": "Table d'une migration SQL",
            "pydantic_model": "Modèle Pydantic"}


def _access_cell(ep: dict[str, Any]) -> str:
    access = (ep.get("details") or {}).get("access")
    if not access:
        return "Non lu"
    return "Ouvert" if access.get("anonymous") else "Rôle " + ", ".join(access["roles"]) if access.get("roles") else "Authentifié"


def _degraded(triggers: list[dict[str, Any]]) -> list[str]:
    """Erreurs lues dans le code des points d'entrée : la plus fréquente d'abord, avec un exemple chacune."""
    seen: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in triggers:
        for e in (t["item"].get("details") or {}).get("errors") or []:
            seen[str(e)].append(t)
    rows = [f"`{e}` : {count(len(ts), 'point d’entrée', 'points d’entrée')}, par exemple `{ts[0]['label']}` ({_fmt_ev(ts[0]['item'])})"
            for e, ts in sorted(seen.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:10]]
    return [*rows, "Reprise, repli et messages rendus à l'utilisateur : à compléter, le code lu ne les décrit pas."]


def _interface_name(det: dict[str, Any], symbol: str) -> str:
    return f"{det.get('method') or ''} {det.get('route') or symbol}".strip().removeprefix("gRPC ")


def build_draft_spec_data(
    topology: dict[str, Any],
    surfaces_res: dict[str, Any],
    *,
    source_path: str | Path,
    audit_data: dict[str, Any] | None = None,
    project_name: str | None = None,
    nfr_candidates: list[dict[str, Any]] | None = None,
    code_notes: list[CodeNote] | None = None,
    facts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble un dictionnaire `spec_data` complet pré-rempli à partir des extractions statiques.

    ``facts`` (``collect_spec_facts``) : versions, entités, supervision et livraison, telles que le DAA et le DEX les donnent.
    """
    facts = facts or {}
    proj = _derive_project_name(project_name, topology, audit_data, source_path)
    src = topology.get("source") or {}
    surfaces = surfaces_res.get("surfaces") or {}
    endpoints = surfaces.get("endpoints") or []
    data_models = surfaces.get("data_models") or []
    messaging = surfaces.get("messaging_and_events") or []
    jobs = surfaces.get("scheduled_and_async_jobs") or []
    sec_bounds = surfaces.get("security_boundaries") or []
    rule_hints = surfaces.get("business_rules_hints") or []
    apps = topology.get("applications") or []

    # 1. Applications
    app_entries = [
        {
            "id": a.get("id", f"APP-{idx:02d}"),
            "name": a.get("name", proj),
            "role": ROLE_FR.get(str(a.get("role") or "application"), str(a.get("role"))),
            "stack": ", ".join([*(a.get("frameworks") or []), *(a.get("datastores") or []), *(a.get("brokers") or [])])
            or ECOSYSTEM_FR.get(str(a.get("ecosystem")), str(a.get("ecosystem") or "-")),
            "path": (
                f"`{a['entry_manifest']}:1`"
                if a.get("entry_manifest")
                else f"`{a.get('path', '.')}`"
            ),
        }
        for idx, a in enumerate(spec_facts.deployed(apps), start=1)
    ]

    # 3. Systèmes externes
    first_ev = _fmt_ev(data_models[0] if data_models else (messaging[0] if messaging else (endpoints[0] if endpoints else None)))
    ext_systems: list[dict[str, str]] = []
    for key, protocol, purpose in (("datastores", "Base de données", "Données"), ("brokers", "Messagerie", "Événements asynchrones")):
        found = spec_facts.infra_evidence(facts, key)
        users: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for app in spec_facts.deployed(apps):
            for name in app.get(key, []):
                users[name].append(app)
        for name, mine in users.items():
            manifest = next((a["entry_manifest"] for a in mine if a.get("entry_manifest")), None)
            used = f"{purpose} de " + ", ".join(str(a["name"]) for a in mine[:8]) + ("…" if len(mine) > 8 else "")
            evidence = found.get(name) or (_fmt_ev(messaging[0]) if key == "brokers" and messaging else f"`{manifest}:1`" if manifest else first_ev)
            ext_systems.append({"name": name, "protocol": protocol, "purpose": used, "evidence": evidence})

    # 4-5. Déclencheurs → domaines (FEAT-*) et cas d'usage (UC-*). Tous les déclencheurs, pas seulement
    # HTTP : un consommateur Kafka, une tâche Quartz ou une opération WCF est un cas d'usage.
    triggers, ignored = _collect_triggers(endpoints, messaging, jobs)
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for trig in triggers:
        grouped[trig["domain"]].append(trig)
    # Les domaines du métier d'abord, les plus gros en tête ; le reste est compté dans la couverture, jamais coupé en silence.
    ranked = sorted(grouped.items(), key=lambda kv: (all(map(_plumbing, kv[1])), -len(kv[1]), kv[0]))
    kept_domains = ranked[:MAX_DOMAINS]

    func_domains: list[dict[str, str]] = []
    feat_of: dict[str, str] = {}
    for f_idx, (dom, trigs) in enumerate(kept_domains, start=1):
        feat_id = f"FEAT-{f_idx:03d}"
        feat_of[dom] = feat_id
        unique_labels = list(dict.fromkeys(t["label"] for t in trigs))[:4]
        func_domains.append(
            {
                "id": feat_id,
                "domain": dom,
                "name": _domain_label(dom),
                "summary": _domain_summary(trigs, unique_labels),
                "symbol": str(trigs[0]["item"].get("symbol") or dom),
                "source_anchors": _anchor_dict(trigs[0]["item"]),
                "evidence": _fmt_ev(trigs[0]["item"]),
            }
        )

    actors, permissions = _actors_and_permissions(triggers, sec_bounds)
    intents = _intents(kept_domains, code_notes or [])
    in_intent = {id(t) for _n, trigs in intents for t in trigs}
    _name_domains(func_domains, kept_domains, intents, code_notes or [])

    publishers = {_owner(str(m.get("symbol") or "")) for m in messaging if str(m.get("kind") or "") not in CONSUMER_KINDS} - {"", "-"}
    selected = _by_importance([_merged([t for t in trigs if id(t) not in in_intent]) for _dom, trigs in kept_domains], publishers,
                              max(0, MAX_USE_CASES - len(intents)))
    titles = Counter(t["title"] for t in selected)
    for t in selected:  # le même événement traité par deux services : deux cas, dits chacun avec le sien
        if titles[t["title"]] > 1 and t["family"] == "consumer":
            t["title"] += f" ({t['domain']})"

    use_cases: list[dict[str, Any]] = [_intent_case(u_idx, note, trigs, feat_of) for u_idx, (note, trigs) in enumerate(intents, start=1)]
    for u_idx, trig in enumerate(selected, start=len(intents) + 1):
        linked_feat = feat_of.get(trig["domain"])
        use_cases.append(
            {
                "id": f"UC-{u_idx:03d}",
                "feature": linked_feat,
                "linked_features": [linked_feat] if linked_feat else [],
                "title": trig["title"],
                "info_level": "deduction",
                "symbol": str(trig["item"].get("symbol") or trig["title"]),
                "source_anchors": _anchor_dict(trig["item"]),
                "evidence": list(dict.fromkeys([*_uc_evidence(trig["item"]), *(_fmt_ev(t["item"]) for t in trig.get("same") or [])])),
                "actor": _access_actor(trig["item"]) or trig["actor"],
                "trigger": trig["trigger"],
                "preconditions": _access_text(trig["item"])
                or trig.get("preconditions")
                or "À compléter : aucune règle d'accès lue sur ce point d'entrée.",
                "main_flow": _calls_flow(trig) or trig["main_flow"],
                "error_flows": _errors_text(trig["item"]) or trig["error_flows"],
                "postconditions": trig["postconditions"],
            }
        )

    # 6. Règles métier RG-* : états, contraintes de validation, seuils métier, composants de règles.
    # Les réglages techniques (timeouts, pools, paramètres de modèle) vont au document technique.
    rule_candidates, technical_settings = _split_rules(rule_hints, nfr_candidates or [])
    business_rules: list[dict[str, Any]] = []
    state_machines: list[dict[str, Any]] = []
    # Choisies à tour de rôle entre familles, puis rangées par famille : le tableau se lit d'un trait.
    kept_rules = sorted(rule_candidates[:MAX_RULES], key=lambda c: c["rank"])
    for r_idx, cand in enumerate(kept_rules, start=1):
        rg_id = f"RG-{r_idx:03d}"
        row_data = dict(cand["row"])
        if cand.get("item"):
            row_data.setdefault("symbol", str(cand["item"].get("symbol") or rg_id))
            row_data.setdefault("source_anchors", _anchor_dict(cand["item"]))
        business_rules.append({"id": rg_id, **row_data})
        if cand.get("states"):
            state_machines.append({"rule": rg_id, **cand["states"]})

    # 6b. Scénarios Given/When/Then & tables de décision candidats (sourcés)
    gwt_scenarios: list[dict[str, Any]] = [
        {"id": f"SCN-{s_idx:03d}", "title": note.subject, "given": note.preconditions or "Aucune condition particulière.", "when": f"L'utilisateur va au bout de « {note.subject} ».",
         "then": note.postconditions, "qualification": "INFERRED", "evidence": f"`{note.evidence[0]}`"}
        for s_idx, (note, _trigs) in enumerate(intents[:10], start=1)
    ]
    told = {id(t["item"]) for _n, trigs in intents for t in trigs}
    gwt_scenarios += _scenarios([t for t in selected if id(t["item"]) not in told], state_machines, len(gwt_scenarios))

    # Une table de décision compare une valeur à un seuil : un champ obligatoire ou une liste d'états n'en est pas une.
    decision_tables = [
        {"id": f"DT-{d_idx:03d}", "rule_symbol": rg["symbol"], "condition": f"Valeur comparée à `{rg['symbol']}` ({rg['id']})",
         "threshold_or_values": rg["values"], "outcome": "Effet du dépassement à préciser.", "evidence": rg["evidence"]}
        for d_idx, rg in enumerate((r for r in business_rules if str(r["rule"]).startswith("Seuil")), start=1)
    ]

    # 7. Stack technique, Interfaces, Modèles de données, Dettes
    tech_stack = spec_facts.tech_stack(facts, apps)

    def _fmt_details(det: Any) -> str:
        if not isinstance(det, dict):
            return str(det or "-")
        parts: list[str] = []
        for k, lbl in (
            ("topic", "Topic"),
            ("event", "Événement"),
            ("topics", "Topics"),
            ("topic_expression", "Expression topic"),
            ("queue", "Queue"),
            ("group", "Groupe"),
            ("group_id", "Groupe"),
            ("cron", "Cron"),
            ("schedule", "Planification"),
            ("annotation", "Annotation"),
            ("framework", "Framework"),
            ("call", "Appel"),
        ):
            val = det.get(k)
            if val:
                if isinstance(val, list):
                    rendered_val = ", ".join(str(x) for x in val[:5] if not isinstance(x, (dict, list)))
                elif isinstance(val, dict):
                    continue
                else:
                    rendered_val = str(val)
                if rendered_val:
                    parts.append(f"{lbl}: {rendered_val}")
        calls = det.get("calls")
        if isinstance(calls, list) and calls:
            parts.append("Appelle " + ", ".join(f"`{c['symbol']}`" for c in calls[:3]))
        if parts:
            return " · ".join(parts)[:160]
        compact_parts: list[str] = []
        for k, v in det.items():
            if v in (None, "", [], {}) or isinstance(v, dict):
                continue
            if isinstance(v, list):
                scalars = [str(x) for x in v[:5] if not isinstance(x, (dict, list))]
                if scalars:
                    compact_parts.append(f"{k}={', '.join(scalars)}")
            else:
                compact_parts.append(f"{k}={v}")
        return ", ".join(compact_parts)[:160] or "-"

    served = [ep for ep in endpoints if ep.get("kind") in INTERFACE_FR or (ep.get("details") or {}).get("route")]
    interfaces = [
        {
            "kind": INTERFACE_FR.get(str(ep.get("kind")), str(ep.get("kind", "HTTP"))),
            "name": _interface_name(ep.get("details") or {}, str(ep.get("symbol") or "-")),
            "contract": f"`{ep.get('symbol') or '-'}`",
            "auth": _access_cell(ep),
            "evidence": _fmt_ev(ep),
        }
        for ep in served[:MAX_INTERFACES]
    ] + [
        {
            "kind": INTERFACE_FR.get(str(ev_item.get("kind")), str(ev_item.get("kind", "Événement"))),
            "name": str(ev_item.get("symbol") or "-"),
            "contract": _fmt_details(ev_item.get("details")),
            "auth": "Réseau et droits de la messagerie",
            "evidence": _fmt_ev(ev_item),
        }
        for ev_item in messaging[:MAX_INTERFACES // 2]
    ] + [
        {
            "kind": INTERFACE_FR.get(str(job.get("kind")), str(job.get("kind", "Tâche"))),
            "name": str(job.get("symbol") or "-"),
            "contract": _fmt_details(job.get("details")),
            "auth": "Interne, aucun appelant",
            "evidence": _fmt_ev(job),
        }
        for job in jobs[:MAX_INTERFACES // 2]
    ]

    # Les entités du DAA d'abord : table, clé et liens. Sans entité lue, les supports relevés par l'extraction.
    models_list = spec_facts.data_models(facts) or [
        {
            "store": STORE_FR.get(str(dm.get("kind")), str(dm.get("kind", "Modèle"))),
            "name": str(dm.get("symbol") or "-"),
            "role": f"Table `{dm['details']['table']}`" if (dm.get("details") or {}).get("table") else "Structure de données",
            "retention": "Non lu",
            "evidence": _fmt_ev(dm),
        }
        for dm in data_models[:40]
    ]

    risks: list[dict[str, str]] = []
    if audit_data:
        for f in audit_data.get("findings", []):
            risks.append(
                {
                    "id": str(f.get("finding_id") or "-"),
                    "severity": str(f.get("severity") or "medium"),
                    "title": str(f.get("title") or "-"),
                    "impact": str(f.get("impact") or "-"),
                }
            )

    coverage = _coverage(surfaces_res, triggers, ranked, use_cases, rule_candidates, business_rules, ignored, in_intent)
    coverage["technical_settings"] = len(technical_settings)
    hypotheses = [
        "[DÉDUCTION] Les domaines viennent des routes et des noms de classes : un responsable métier confirme leur nom et leur découpage."
    ]
    hypotheses.extend(
        f"[DÉDUCTION] `{ign['symbol']}` ignoré : {ign['reason']} ({_fmt_ev(ign)})." for ign in ignored
    )

    def _scope_line(a: dict[str, Any]) -> str:
        where = str(a.get("path") or ".")
        return f"`{a.get('name')}` : {ROLE_FR.get(str(a.get('role')), a.get('role'))}, " + ("tout le dépôt" if where == "." else f"dossier `{where}`")

    def _named(items: list[dict[str, Any]], cap: int) -> str:
        return ", ".join(f"`{a.get('name', '-')}`" for a in items[:cap]) + ("…" if len(items) > cap else "")

    live = spec_facts.deployed(apps)
    in_scope_list = [_scope_line(a) for a in live[:20]] or ["Code source analysé statiquement."]
    if len(live) > 20:
        in_scope_list.append(count(len(live) - 20, "autre application", "autres applications"))
    shown_ids = {id(a) for a in live}
    for role, one, many in (("library", "bibliothèque interne", "bibliothèques internes"), ("orchestrator", "projet d'orchestration Aspire", "projets d'orchestration Aspire"),
                            ("test", "projet de tests", "projets de tests")):
        if mine := [a for a in apps if a.get("role") == role and id(a) not in shown_ids]:
            in_scope_list.append(f"{count(len(mine), one, many)} : {_named(mine, 6)}")
    delivery = spec_facts.delivery(facts, apps)
    kinds = ", ".join(ROLE_FR.get(str(a.get("role")), "application") + f" `{a.get('name')}`" for a in live[:3])
    entry_count = count(len(triggers), "point d'entrée", "points d'entrée")
    domain_names = ", ".join(d["name"] for d in func_domains[:6]) + (f" et {count(len(func_domains) - 6, 'autre')}" if len(func_domains) > 6 else "")
    guards = sum(1 for t in triggers if (t["item"].get("details") or {}).get("access"))
    guardable = sum(1 for t in triggers if t["family"] in ("http", "mcp", "wcf"))

    draft = {
        "coverage": coverage,
        "project_name": proj,
        "topology": str(topology.get("topology") or "single_repo_local"),
        "repository": str(src.get("location") or source_path),
        "branch": str(src.get("branch") or "N/A"),
        "commit": str(src.get("commit") or src.get("directory_sha256") or "N/A"),
        "generated_at": date.today().isoformat(),
        "overall_confidence": "Moyenne",
        "purpose": f"« {said['text']} » (`{said['evidence']}`)" if (said := facts.get("purpose")) else (
            f"À compléter : le code ne dit pas à quoi sert `{proj}`. Il montre {count(len(live), 'application')} et {entry_count}, "
            f"dans {count(len(func_domains), 'domaine')} : {domain_names}."
            if func_domains else f"À compléter : le code ne dit pas à quoi sert `{proj}`."
        ),
        "in_scope": in_scope_list,
        "out_of_scope": ["Comportements dynamiques non observés statiquement (à valider en revue métier)."],
        "actors": actors,
        "external_systems": ext_systems,
        "context_mermaid": _build_context_mermaid(proj, topology, facts.get("links"), [str(e.get("path")) for e in endpoints], facts.get("graph")),
        "applications": app_entries,
        "glossary": [{"term": n.subject + (f" ({', '.join(f'`{c}`' for c in n.covers)})" if n.covers else ""), "definition": n.statement,
                      "evidence": ", ".join(f"`{e}`" for e in n.evidence)}
                     for n in sorted((n for n in code_notes or [] if n.kind == "term"), key=lambda n: n.subject.casefold())],
        "doc_code_gaps": ["À compléter : la documentation du dépôt n'a pas été comparée au code."],
        "functional_domains": func_domains,
        "permissions_matrix": permissions,
        "use_cases": use_cases,
        "business_rules": business_rules,
        "state_machines": state_machines,
        "technical_settings": technical_settings[:MAX_TECHNICAL],
        "nfr_candidates": [c for c in (nfr_candidates or []) if c.get("type") != "business"][:MAX_TECHNICAL],
        "gwt_scenarios": gwt_scenarios,
        "decision_tables": decision_tables,
        "degraded_modes": _degraded(triggers),
        "hypotheses": hypotheses,
        "architecture_summary": (
            f"{TOPOLOGY_FR.get(str(topology.get('topology')), 'Un dépôt').capitalize()} : {kinds}"
            + (f" et {count(len(live) - 3, 'autre')}" if len(live) > 3 else "") + f". {entry_count.capitalize()}. "
            "Découpage en couches, modules et flux : voir le DAA et le DAT."
        ),
        "tech_stack": tech_stack,
        "interfaces": interfaces,
        "data_models": models_list,
        "nfrs": {
            "security": (f"Règle d'accès lue sur {guards} des {count(guardable, 'point d’entrée exposé', 'points d’entrée exposés')}"
                         + (". Les autres restent à vérifier." if guards < guardable else ".") if guardable else "Aucun point d'entrée exposé lu."),
            "resilience": (f"{count(len(technical_settings), 'réglage technique relevé', 'réglages techniques relevés')} plus bas. " if technical_settings else "")
            + "Objectifs de disponibilité et de délai à préciser : le code ne les donne pas.",
            "observability": spec_facts.observability(facts) or "À compléter : aucune application reconnue par la lecture des métriques.",
        },
        "build_and_deployment": delivery,
        "technical_risks": risks,
    }
    return _apply_code_notes(draft, code_notes or [])


def _apply_code_notes(draft: dict[str, Any], notes: list[CodeNote]) -> dict[str, Any]:
    """Remplace les textes à compléter par ce que le LLM a lu ; les faits extraits (acteurs, accès, preuves) restent."""
    if not notes:
        return draft
    used: set[str] = {n.id for n in notes if n.kind == "term"}
    by_intent = {n.subject: n.id for n in notes if n.kind == "usecase"}

    def proof(own: list[str], note: CodeNote) -> list[str]:
        return list(dict.fromkeys([*own, *(f"`{e}`" for e in note.evidence)]))

    for uc in draft["use_cases"]:
        if uc["title"] in by_intent:
            used.add(by_intent[uc["title"]])
            continue
        anchor = next((f"{a['file']}:{a['start_line']}-{a['end_line']}" for a in uc.get("source_anchors") or []), "")
        # Le titre porte la route, que le plan de lecture prend pour sujet.
        names = [uc["symbol"], uc["title"], uc["trigger"], *re.findall(r"`([^`]+)`", f"{uc['title']} {uc['trigger']}")]
        note = find_note(notes, "flow", names=names, ref=anchor)
        if note is None:
            continue
        used.add(note.id)
        uc["info_level"] = level_of(note)
        uc["evidence"] = proof(uc["evidence"], note)
        uc["main_flow"] = "\n".join([note.statement, *(f"{i}. {s}" for i, s in enumerate(note.steps, 1))])
        uc["error_flows"] = note.errors or uc["error_flows"]
        uc["postconditions"] = note.postconditions or uc["postconditions"]
        if note.preconditions:
            # Un contrôle d'accès lu dans le code ne s'efface pas devant une interprétation.
            known = "" if "compléter" in uc["preconditions"] else uc["preconditions"] + " "
            uc["preconditions"] = known + note.preconditions
    rules = [n for n in notes if n.kind == "rule"]
    for rg in draft["business_rules"]:
        note = find_note(rules, "rule", names=[str(rg.get("symbol") or ""), *re.findall(r"`([^`]+)`", str(rg["rule"]))], ref=str(rg["evidence"]))
        if note is None:
            continue
        used.add(note.id)
        rg["info_level"] = level_of(note)
        rg["rule"] = f"{str(rg['rule']).replace(' (contenu à détailler)', '')} : {note.statement}"
    for note in (n for n in rules if n.id not in used):
        path, start, end = note.ranges()[0]
        used.add(note.id)
        draft["business_rules"].append({
            "id": f"RG-{len(draft['business_rules']) + 1:03d}", "rule": f"{note.subject} : {note.statement}", "values": "-", "info_level": level_of(note),
            "evidence": f"`{note.evidence[0]}`", "symbol": note.subject,
            "source_anchors": [{"file": path, "symbol": note.subject, "start_line": start, "end_line": end}]})
    if purpose := next((n for n in notes if n.kind == "purpose"), None):
        used.add(purpose.id)
        draft["purpose"] = f"{purpose.statement} ({', '.join(f'`{e}`' for e in purpose.evidence)})"
    if errors := [n for n in notes if n.kind == "error"]:
        used.update(n.id for n in errors)
        draft["degraded_modes"] = [f"{n.subject} : {n.statement} ({', '.join(f'`{e}`' for e in n.evidence)})" for n in errors]
    if done := [n for n in notes if n.id in used]:
        readers = ", ".join(sorted({n.reader for n in done if n.reader}))
        draft["hypotheses"].insert(0, f"[DÉDUCTION] {len(done)} textes ont été rédigés par un LLM{f' ({readers})' if readers else ''} à partir du code cité ; "
                                      f"{sum(n.review == 'validated' for n in done)} sont validés par une personne. Les autres restent à relire.")
    return draft


def _apply_story(draft: dict[str, Any], story: Story | None, stale: set[str]) -> None:
    """Le récit ouvre les spécifications : la finalité en tête, les parcours avant le détail des cas d'usage."""
    if story is None:
        return
    if body := render_chapter(story, "essentiel", stale=stale):
        draft["purpose"] = "\n".join([story_banner(story), "", *body]).rstrip()
    if body := render_chapter(story, "parcours", stale=stale, level=4):
        draft["journeys"] = "\n".join([story_banner(story), "", *body]).rstrip()


def bootstrap_spec_workspace(
    source_path: str | Path,
    output_dir: str | Path,
    ref: str | None = None,
    audit_results_path: str | Path | None = None,
    project_name: str | None = None,
    max_items_per_category: int = 200,
    render_initial_docs: bool = False,
) -> dict[str, Any]:
    """Pré-collecte topologie + surfaces et génère `spec-data.draft.json` (et optionnellement les docs initiaux)."""
    out = prepare_output_dir(Path(output_dir), create_evidence=False)
    topo = discover_project_topology(source_path, ref=ref)
    surf = extract_specification_surfaces(
        source_path,
        ref=ref,
        max_items_per_category=max_items_per_category,
    )

    resolved_audit: Path | None = None
    if audit_results_path:
        cand = Path(audit_results_path).expanduser().resolve()
        if not cand.is_file():
            raise AuditError(ErrorCode.INVALID_INPUT, f"Fichier audit-results.json introuvable: '{cand}'.")
        resolved_audit = cand
    elif (out.parent / "audit-results.json").is_file():
        resolved_audit = (out.parent / "audit-results.json").resolve()

    audit_data: dict[str, Any] | None = None
    if resolved_audit is not None:
        audit_data = json.loads(resolved_audit.read_text(encoding="utf-8"))

    work_dir = out / "work"
    work_dir.mkdir(parents=True, exist_ok=True)
    topo_file = work_dir / "topology.json"
    surf_file = work_dir / "spec-surfaces.json"
    draft_file = work_dir / "spec-data.draft.json"

    topo_file.write_text(redact_text(json.dumps(topo, indent=2, ensure_ascii=False)).text, encoding="utf-8")
    surf_file.write_text(redact_text(json.dumps(surf, indent=2, ensure_ascii=False)).text, encoding="utf-8")

    with use_project(source_path, ref=ref, output_dirs=(out, out.parent)) as project:
        code_notes = list(project.code_notes)
        story, old = project.story, project.outdated
    nfr = propose_nfr_candidates(source_path, ref=ref)
    draft = build_draft_spec_data(
        topo,
        surf,
        source_path=source_path,
        audit_data=audit_data,
        project_name=project_name,
        nfr_candidates=nfr.get("candidates") or [],
        code_notes=code_notes,
        facts=spec_facts.collect_spec_facts(source_path, ref=ref, apps=topo.get("applications") or []),
    )
    _apply_story(draft, story, old)
    draft_file.write_text(redact_text(json.dumps(draft, indent=2, ensure_ascii=False)).text, encoding="utf-8")

    registry_file = out / "spec-registry.json"
    prev_registry = load_spec_registry(registry_file) if registry_file.is_file() else None
    registry, _ = build_spec_registry_from_draft(draft, previous_registry=prev_registry)
    save_spec_registry(registry, registry_file)

    rendered: dict[str, Any] | None = None
    if render_initial_docs:
        rendered = validate_and_render_spec_bundle(
            output_dir=out,
            source_path=source_path,
            spec_data=draft,
            audit_results_path=resolved_audit,
            verify_references=True,
            generate_docx=True,
        )

    return {
        "topology": topo["topology"],
        "project_name": draft["project_name"],
        "applications_count": len(topo.get("applications") or []),
        "recommended_skills": topo.get("recommended_skills") or [],
        "surface_counts": surf.get("counts") or {},
        "files": {
            "topology": str(topo_file),
            "surfaces": str(surf_file),
            "draft": str(draft_file),
            "registry": str(registry_file),
        },
        "code_notes": len(code_notes),
        "rendered": rendered,
    }
