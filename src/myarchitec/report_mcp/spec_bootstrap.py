"""Pré-remplissage déterministe (`spec-data.draft.json`) depuis topologie, surfaces et audit lié."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
import json
from pathlib import Path
import re
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.redaction import redact_text
from myarchitec.common.workspace import prepare_output_dir
from myarchitec.repo_mcp.nfr_candidates import propose_nfr_candidates
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces
from myarchitec.repo_mcp.topology import discover_project_topology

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


def _build_context_mermaid(
    project_name: str,
    topology: dict[str, Any],
) -> str:
    apps = topology.get("applications") or []
    inter = topology.get("inter_service_signals") or {}
    datastores = sorted({ds for a in apps for ds in a.get("datastores", [])} | set(inter.get("shared_datastores", [])))
    brokers = sorted({br for a in apps for br in a.get("brokers", [])} | set(inter.get("shared_brokers", [])))

    lines = [
        "flowchart LR",
        f'    Users["Utilisateurs / Clients API"] --> APP["{project_name}"]',
    ]
    for ds in datastores[:8]:
        did = _safe_id(f"ds_{ds}")
        lines.append(f'    APP --> {did}[("{ds}")]')
    for br in brokers[:8]:
        bid = _safe_id(f"br_{br}")
        lines.append(f'    APP --> {bid}[["{br}"]]')
    compose_edges: list[tuple[str, str]] = []
    seen_edges: set[tuple[str, str]] = set()
    for link in inter.get("compose_dependencies") or []:
        if not isinstance(link, dict):
            continue
        src = link.get("source") or link.get("from")
        if not src:
            continue
        targets = link.get("depends_on") if "depends_on" in link else ([link["to"]] if link.get("to") else [])
        if isinstance(targets, str):
            targets = [targets]
        for dst in targets or []:
            if not dst:
                continue
            edge = (str(src), str(dst))
            if edge not in seen_edges:
                seen_edges.add(edge)
                compose_edges.append(edge)
    for src, dst in compose_edges[:12]:
        lines.append(f"    {_safe_id(src)} --> {_safe_id(dst)}")
    return "\n".join(lines)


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
MAX_RULES = 25

# Points d'entrée côté serveur. Une route d'écran ou un appel client n'est pas un déclencheur.
SERVER_ENDPOINT_KINDS = ("spring_http", "aspnet_controller", "aspnet_minimal_api", "python_http")
CONSUMER_KINDS = ("kafka_listener", "kafka_consumer", "scs_stream_listener")
# @Async exécute en arrière-plan ce qu'un autre appelle : ce n'est pas un déclencheur.
JOB_KINDS = ("spring_scheduled", "dotnet_hosted_service", "quartz_job")
_TOPIC_IN_ANNOTATION_RE = re.compile(r'topics?\s*=\s*\{?\s*"([^"]+)"')
_VERSION_SEG_RE = re.compile(r"^v\d+$", re.IGNORECASE)
# Contrôleur d'exemple des modèles ASP.NET : ce n'est pas une fonctionnalité.
_SAMPLE_SYMBOL_RE = re.compile(r"^WeatherForecast(?:Controller)?\b")

TRIGGER_FAMILIES = (
    ("http", "Points d'entrée HTTP"),
    ("mcp", "Outils MCP"),
    ("wcf", "Opérations WCF"),
    ("consumer", "Consommateurs de messages"),
    ("job", "Tâches planifiées et de fond"),
)


def _owner(symbol: str) -> str:
    return symbol.rsplit(".", 1)[0] if "." in symbol else symbol


def _route_segments(ep: dict[str, Any]) -> list[str]:
    route = str((ep.get("details") or {}).get("route") or "")
    segs = [s for s in route.strip("/").split("/") if s and not s.startswith("{")]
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
        segs = {k: (sg[1:] if len(sg) >= 2 and sg[0] == head else sg) for k, sg in segs.items()}
    for t in http:
        sg = segs[id(t)]
        t["domain"] = sg[0] if sg else (_owner(str(t["item"].get("symbol") or "Cœur")).removesuffix("Controller") or "Cœur")


def _topic_of(item: dict[str, Any]) -> str:
    det = item.get("details") or {}
    for key in ("topic", "topic_pattern", "property", "property_hint"):
        if det.get(key):
            return str(det[key])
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
_TRIVIAL_CONSTRAINT_RE = re.compile(r"^(?:@NotBlank|@NotEmpty|\[Required\])(?:\s+(?:@NotBlank|@NotEmpty|\[Required\]))*$")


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
    for hint in hints:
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
            trivial = bool(_TRIVIAL_CONSTRAINT_RE.match(value))
            ranked.append((5 if trivial else 1, {"row": {
                "rule": f"`{sym}` {'obligatoire' if trivial else 'contraint'}", "values": value[:120],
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
        groups[rank].append(cand)
    ordered: list[dict[str, Any]] = []
    queues = [groups[k] for k in sorted(groups)]
    while any(queues):
        for queue in queues:
            if queue:
                ordered.append(queue.pop(0))
    return ordered, technical


def _titled(det: dict[str, Any], fallback: str) -> str:
    """Le titre écrit par les développeurs (`@Operation`, `<summary>`, Javadoc), sinon la route."""
    summary = str(det.get("summary") or "").strip().rstrip(".")
    return f"{summary} ({fallback})" if summary else fallback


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
             "rights": f"`{det.get('rule')}`", "evidence": _fmt_ev(sb)}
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
            {"actor": actor, "surface": surfaces, "rights": f"`{rule}` ({access['scope']})",
             "evidence": _fmt_ev(trigs[0]["item"])}
        )
        for r in access.get("roles") or []:
            roles.setdefault(r, _fmt_ev(trigs[0]["item"]))
    if undetermined:
        permissions.append(
            {"actor": "Non déterminé", "surface": f"{len(undetermined)} point(s) d'entrée",
             "rights": "À préciser : aucune règle d'accès détectée par méthode ni par chemin",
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
                ep, family="http", domain="", label=f"{method} {route}", title=_titled(det, f"{method} {route}"),
                entry=f"Réception sur `{route}`.",
                actor="Client / Opérateur", trigger=f"Invocation `{method} {route}` (`{sym}`)",
                main_flow=f"1. Réception sur `{route}`.\n2. Traitement métier par `{sym}` (à détailler).",
                error_flows="Codes HTTP / exceptions à vérifier dans le contrôleur.",
                postconditions="Réponse retournée ou événement émis.",
            )
        elif kind == "mcp_tool":
            tool = str(det.get("tool_name") or sym)
            # Un domaine par classe d'outils : chaque outil formait sinon son propre domaine.
            add(
                ep, family="mcp", domain=_owner(sym), label=tool, title=_titled(det, f"Outil MCP {tool}"),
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
                title=_titled(det, f"Opération WCF {contract}.{op}"), entry=f"Réception de `{op}`.",
                actor="Client SOAP", trigger=f"Appel de l'opération `{op}` du contrat `{contract}`",
                main_flow=f"1. Réception de `{op}`.\n2. Traitement par l'implémentation de `{contract}` (à détailler).",
                error_flows="Fautes SOAP (`FaultContract`) à vérifier dans l'implémentation.",
                postconditions="Réponse SOAP retournée.",
            preconditions="À compléter par lecture du binding et de la sécurité WCF.",
            )

    _assign_http_domains([t for t in triggers if t["family"] == "http"])

    for ev in messaging:
        if str(ev.get("kind") or "") not in CONSUMER_KINDS:
            continue
        topic = _topic_of(ev)
        sym = str(ev.get("symbol") or "-")
        domain = str(ev.get("service") or "") or topic.split(".", 1)[0]
        add(
            ev, family="consumer", domain=domain, label=f"lecture {topic}", title=f"Traiter les messages de {topic}",
            entry=f"Lecture du message sur `{topic}`.",
            actor=f"Producteur du topic `{topic}`", trigger=f"Message reçu sur `{topic}` (`{sym}`)",
            main_flow=f"1. Lecture du message sur `{topic}`.\n2. Traitement par `{sym}` (à détailler).",
            error_flows="Rejeu, DLQ ou abandon à vérifier dans le consommateur.",
            postconditions="Message traité et offset validé (à vérifier).",
            preconditions="À compléter (format du message attendu, groupe de consommateurs).",
        )

    for job in jobs:
        kind = str(job.get("kind") or "")
        if kind not in JOB_KINDS:
            continue
        sym = str(job.get("symbol") or "-")
        det = job.get("details") or {}
        if kind == "quartz_job":
            actor, how = f"Planificateur {det.get('framework') or 'Quartz'}", "déclenchement planifié (planning à lire dans la configuration Quartz)"
        elif kind == "spring_scheduled":
            actor, how = "Planificateur Spring", f"planification `@Scheduled({det.get('config') or ''})`"
        else:
            actor, how = "Hôte .NET", "démarrage du service hébergé"
        add(
            job, family="job", domain="Traitements planifiés", label=sym, title=f"Tâche {sym}",
            entry=f"Déclenchement de `{sym}`.",
            actor=actor, trigger=f"{how[0].upper()}{how[1:]} (`{sym}`)",
            main_flow=f"1. Déclenchement de `{sym}`.\n2. Traitement (à détailler).",
            error_flows="Échec, reprise et exécution concurrente à vérifier.",
            postconditions="Traitement terminé (effets à préciser).",
            preconditions="À compléter (planning, état ou configuration requis).",
        )
    return triggers, ignored


def _coverage(
    surfaces_res: dict[str, Any],
    triggers: list[dict[str, Any]],
    ranked_domains: list[tuple[str, list[dict[str, Any]]]],
    use_cases: list[dict[str, Any]],
    rule_hints: list[dict[str, Any]],
    business_rules: list[dict[str, Any]],
    ignored: list[dict[str, Any]],
) -> dict[str, Any]:
    """Ce qui a été trouvé et ce qui a été retenu : le brouillon dit ce qu'il a laissé de côté."""
    selected = {(uc["evidence"][0], uc["title"]) for uc in use_cases}
    families = []
    for family, label in TRIGGER_FAMILIES:
        found = [t for t in triggers if t["family"] == family]
        kept = [t for t in found if (_fmt_ev(t["item"]), t["title"]) in selected]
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
        "use_cases": {"found": len(triggers), "kept": len(use_cases)},
        "business_rules": {"found": len(rule_hints), "kept": len(business_rules)},
        "extraction_capped": capped,
        "ignored": [{"symbol": i["symbol"], "reason": i["reason"]} for i in ignored],
        "partial": bool(capped)
        or len(use_cases) < len(triggers)
        or len(ranked_domains) > MAX_DOMAINS
        or len(business_rules) < len(rule_hints),
    }


def build_draft_spec_data(
    topology: dict[str, Any],
    surfaces_res: dict[str, Any],
    *,
    source_path: str | Path,
    audit_data: dict[str, Any] | None = None,
    project_name: str | None = None,
    nfr_candidates: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Assemble un dictionnaire `spec_data` complet pré-rempli à partir des extractions statiques."""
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
            "role": a.get("role", "application"),
            "stack": ", ".join(a.get("frameworks") or []) or a.get("ecosystem", "-"),
            "path": f"`{a.get('path', '.')}:1`",
        }
        for idx, a in enumerate(apps, start=1)
    ]

    # 3. Systèmes externes
    ext_systems: list[dict[str, str]] = []
    seen_ext: set[str] = set()
    first_ev = _fmt_ev(data_models[0] if data_models else (messaging[0] if messaging else (endpoints[0] if endpoints else None)))
    for app in apps:
        for ds in app.get("datastores", []):
            if ds not in seen_ext:
                seen_ext.add(ds)
                ext_systems.append({"name": ds, "protocol": "Base de données / Store", "purpose": "Persistance", "evidence": first_ev})
        for br in app.get("brokers", []):
            if br not in seen_ext:
                seen_ext.add(br)
                ext_systems.append({"name": br, "protocol": "Messaging / Broker", "purpose": "Événements asynchrones", "evidence": _fmt_ev(messaging[0]) if messaging else first_ev})

    # 4-5. Déclencheurs → domaines (FEAT-*) et cas d'usage (UC-*). Tous les déclencheurs, pas seulement
    # HTTP : un consommateur Kafka, une tâche Quartz ou une opération WCF est un cas d'usage.
    triggers, ignored = _collect_triggers(endpoints, messaging, jobs)
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for trig in triggers:
        grouped[trig["domain"]].append(trig)
    # Les plus gros domaines d'abord ; le reste est compté dans la couverture, jamais coupé en silence.
    ranked = sorted(grouped.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    kept_domains = ranked[:MAX_DOMAINS]

    func_domains: list[dict[str, str]] = []
    feat_of: dict[str, str] = {}
    for f_idx, (dom, trigs) in enumerate(kept_domains, start=1):
        feat_id = f"FEAT-{f_idx:03d}"
        feat_of[dom] = feat_id
        func_domains.append(
            {
                "id": feat_id,
                "domain": dom,
                "name": f"Gestion {dom}",
                "summary": f"{len(trigs)} déclencheur(s) ({', '.join(t['label'] for t in trigs[:4])})",
                "symbol": str(trigs[0]["item"].get("symbol") or dom),
                "source_anchors": _anchor_dict(trigs[0]["item"]),
                "evidence": _fmt_ev(trigs[0]["item"]),
            }
        )

    actors, permissions = _actors_and_permissions(triggers, sec_bounds)

    # Sélection répartie : un déclencheur par domaine à tour de rôle, au lieu des N premiers dans
    # l'ordre des fichiers, qui laissait des domaines entiers sans cas d'usage.
    selected: list[dict[str, Any]] = []
    queues = [list(trigs) for _dom, trigs in kept_domains]
    while len(selected) < MAX_USE_CASES and any(queues):
        for queue in queues:
            if queue and len(selected) < MAX_USE_CASES:
                selected.append(queue.pop(0))

    use_cases: list[dict[str, Any]] = []
    for u_idx, trig in enumerate(selected, start=1):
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
                "evidence": _uc_evidence(trig["item"]),
                "actor": _access_actor(trig["item"]) or trig["actor"],
                "trigger": trig["trigger"],
                "preconditions": _access_text(trig["item"])
                or trig.get("preconditions")
                or "À compléter par lecture des gardes d'accès.",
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
    for r_idx, cand in enumerate(rule_candidates[:MAX_RULES], start=1):
        rg_id = f"RG-{r_idx:03d}"
        row_data = dict(cand["row"])
        if cand.get("item"):
            row_data.setdefault("symbol", str(cand["item"].get("symbol") or rg_id))
            row_data.setdefault("source_anchors", _anchor_dict(cand["item"]))
        business_rules.append({"id": rg_id, **row_data})
        if cand.get("states"):
            state_machines.append({"rule": rg_id, **cand["states"]})

    # 6b. Scénarios Given/When/Then & tables de décision candidats (sourcés)
    gwt_scenarios: list[dict[str, Any]] = []
    for s_idx, ep in enumerate(endpoints[:10], start=1):
        det = ep.get("details") or {}
        method = str(det.get("method") or ep.get("kind") or "ACTION")
        route = str(det.get("route") or ep.get("symbol") or "/")
        gwt_scenarios.append(
            {
                "id": f"SCN-{s_idx:03d}",
                "title": f"Scénario {method} {route}",
                "given": "Un appelant authentifié conformément aux frontières de sécurité.",
                "when": f"L'opération `{method} {route}` (`{ep.get('symbol', '-')}`) est invoquée.",
                "then": "La réponse conforme au contrat est retournée et les effets attendus sont persistés.",
                "qualification": "INFERRED",
                "evidence": _fmt_ev(ep),
            }
        )

    decision_tables: list[dict[str, Any]] = []
    for d_idx, hint in enumerate(rule_hints[:10], start=1):
        det = hint.get("details") or {}
        sym = str(hint.get("symbol") or hint.get("kind") or f"Rule{d_idx}")
        val = str(det.get("value") or det.get("values") or "-")[:80]
        decision_tables.append(
            {
                "id": f"DT-{d_idx:03d}",
                "rule_symbol": sym,
                "condition": f"Évaluation de `{sym}`",
                "threshold_or_values": val,
                "outcome": "Applique la contrainte métier observée dans le code.",
                "evidence": _fmt_ev(hint),
            }
        )

    # 7. Stack technique, Interfaces, Modèles de données, Dettes
    tech_stack: list[dict[str, str]] = []
    for app in apps:
        for fw in app.get("frameworks", []):
            tech_stack.append(
                {
                    "component": fw,
                    "version": "Voir manifest",
                    "role": f"Framework ({app.get('name', '-')})",
                    "evidence": f"`{app.get('entry_manifest')}:1`" if app.get("entry_manifest") else first_ev,
                }
            )

    def _fmt_details(det: Any) -> str:
        if not isinstance(det, dict):
            return str(det or "-")
        parts: list[str] = []
        for k, lbl in (
            ("topic", "Topic"),
            ("topics", "Topics"),
            ("queue", "Queue"),
            ("group", "Groupe"),
            ("group_id", "Groupe"),
            ("cron", "Cron"),
            ("schedule", "Planification"),
            ("annotation", "Annotation"),
            ("framework", "Framework"),
        ):
            val = det.get(k)
            if val:
                rendered_val = ", ".join(str(x) for x in val) if isinstance(val, list) else str(val)
                parts.append(f"{lbl}: {rendered_val}")
        if parts:
            return " · ".join(parts)[:160]
        compact = ", ".join(f"{k}={v}" for k, v in det.items() if v not in (None, "", [], {}))
        return compact[:160] or "-"

    interfaces = [
        {
            "kind": str(ep.get("kind", "HTTP")),
            "name": f"{ep.get('details', {}).get('method', '')} {ep.get('details', {}).get('route', ep.get('symbol', '-'))}".strip(),
            "contract": str(ep.get("symbol") or "-"),
            "auth": "Voir matrice permissions",
            "evidence": _fmt_ev(ep),
        }
        for ep in endpoints[:40]
    ] + [
        {
            "kind": str(ev_item.get("kind", "Event")),
            "name": str(ev_item.get("symbol") or "-"),
            "contract": _fmt_details(ev_item.get("details")),
            "auth": "Interne broker",
            "evidence": _fmt_ev(ev_item),
        }
        for ev_item in messaging[:15]
    ] + [
        {
            "kind": str(job.get("kind", "Job")),
            "name": str(job.get("symbol") or "-"),
            "contract": _fmt_details(job.get("details")),
            "auth": "Tâche interne planifiée",
            "evidence": _fmt_ev(job),
        }
        for job in jobs[:15]
    ]

    models_list = [
        {
            "store": str(dm.get("kind", "Modèle")),
            "name": str(dm.get("symbol") or "-"),
            "role": str(dm.get("details", {}).get("table") or dm.get("kind") or "Entité / DTO"),
            "retention": "-",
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

    coverage = _coverage(surfaces_res, triggers, ranked, use_cases, rule_candidates, business_rules, ignored)
    coverage["technical_settings"] = len(technical_settings)
    hypotheses = [
        "[DÉDUCTION] Ce brouillon initial (`spec-bootstrap`) doit être enrichi fonctionnellement par analyse des services cœur."
    ]
    hypotheses.extend(
        f"[DÉDUCTION] `{ign['symbol']}` ignoré : {ign['reason']} ({_fmt_ev(ign)})." for ign in ignored
    )

    return {
        "coverage": coverage,
        "project_name": proj,
        "topology": str(topology.get("topology") or "single_repo_local"),
        "repository": str(src.get("location") or source_path),
        "branch": str(src.get("branch") or "N/A"),
        "commit": str(src.get("commit") or src.get("directory_sha256") or "N/A"),
        "generated_at": date.today().isoformat(),
        "overall_confidence": "medium",
        "purpose": f"Spécification pré-extraite automatiquement pour `{proj}` ({len(apps)} composant(s), {len(endpoints)} points d'entrée).",
        "in_scope": [f"`{a.get('name')}` ({a.get('role')}, {a.get('path', '.')})" for a in apps] or ["Code source analysé statiquement."],
        "out_of_scope": ["Comportements dynamiques non observés statiquement (à valider en revue métier)."],
        "actors": actors,
        "external_systems": ext_systems,
        "context_mermaid": _build_context_mermaid(proj, topology),
        "applications": app_entries,
        "glossary": [],
        "doc_code_gaps": ["Brouillon déterministe initial : vérifier la cohérence entre `README.md` et les contrôleurs/services."],
        "functional_domains": func_domains,
        "permissions_matrix": permissions,
        "use_cases": use_cases,
        "business_rules": business_rules,
        "state_machines": state_machines,
        "technical_settings": technical_settings[:MAX_TECHNICAL],
        "nfr_candidates": [c for c in (nfr_candidates or []) if c.get("type") != "business"][:MAX_TECHNICAL],
        "gwt_scenarios": gwt_scenarios,
        "decision_tables": decision_tables,
        "degraded_modes": ["Gestion d'erreurs et modes dégradés à compléter par lecture des handlers/contrôleurs."],
        "hypotheses": hypotheses,
        "architecture_summary": f"Topologie `{topology.get('topology')}` regroupant {len(apps)} application(s)/module(s) et {len(endpoints)} point(s) d'entrée.",
        "tech_stack": tech_stack,
        "interfaces": interfaces,
        "data_models": models_list,
        "nfrs": {
            "security": f"{len(sec_bounds)} frontière(s) sécurité détectée(s) statiquement.",
            "resilience": f"{len(jobs)} job(s)/tâche(s) asynchrone(s) et {len(messaging)} canal(aux) événementiel(s).",
            "observability": "À compléter après inspection de la configuration logging/metrics/probes.",
        },
        "build_and_deployment": {
            "build": ", ".join(sorted({str(a.get("ecosystem", "")) for a in apps if a.get("ecosystem")})) or "-",
            "tests": "Présents" if any(a.get("has_tests") for a in apps) else "Non détectés",
            "cicd": "Dockerfile présent" if any(a.get("has_dockerfile") for a in apps) else "Voir workflows CI",
        },
        "technical_risks": risks,
    }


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

    nfr = propose_nfr_candidates(source_path, ref=ref)
    draft = build_draft_spec_data(
        topo,
        surf,
        source_path=source_path,
        audit_data=audit_data,
        project_name=project_name,
        nfr_candidates=nfr.get("candidates") or [],
    )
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
        "rendered": rendered,
    }
