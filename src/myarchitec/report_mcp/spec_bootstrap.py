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
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces
from myarchitec.repo_mcp.topology import discover_project_topology

from .spec_renderer import validate_and_render_spec_bundle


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
                ep, family="http", domain="", label=f"{method} {route}", title=f"{method} {route}",
                actor="Client / Opérateur", trigger=f"Invocation `{method} {route}` (`{sym}`)",
                main_flow=f"1. Réception sur `{route}`.\n2. Traitement métier par `{sym}` (à détailler).",
                error_flows="Codes HTTP / exceptions à vérifier dans le contrôleur.",
                postconditions="Réponse retournée ou événement émis.",
            )
        elif kind == "mcp_tool":
            tool = str(det.get("tool_name") or sym)
            # Un domaine par classe d'outils : chaque outil formait sinon son propre domaine.
            add(
                ep, family="mcp", domain=_owner(sym), label=tool, title=f"Outil MCP {tool}",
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
                ep, family="wcf", domain=domain, label=f"{contract}.{op}", title=f"Opération WCF {contract}.{op}",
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

    # 2. Acteurs & permissions
    actors: list[dict[str, str]] = []
    permissions: list[dict[str, str]] = []
    if sec_bounds:
        for idx, sb in enumerate(sec_bounds[:10], start=1):
            ev = _fmt_ev(sb)
            sym = str(sb.get("symbol") or f"Politique {idx}")
            actors.append(
                {
                    "name": f"Client / Acteur ({sym})",
                    "role": f"Accès via {sb.get('kind', 'security_boundary')}",
                    "auth": str(sb.get("details", {}).get("annotation") or sb.get("kind") or "Selon config"),
                    "evidence": ev,
                }
            )
            permissions.append(
                {
                    "actor": f"Client ({sym})",
                    "surface": str(sb.get("path", "-")),
                    "rights": f"Contrôlé par `{sym}`",
                    "evidence": ev,
                }
            )
    elif endpoints:
        ev = _fmt_ev(endpoints[0])
        actors.append(
            {
                "name": "Utilisateur / Client API",
                "role": "Consomme les points d'entrée exposés",
                "auth": "À confirmer par lecture sécurité",
                "evidence": ev,
            }
        )
        permissions.append(
            {
                "actor": "Utilisateur / Client API",
                "surface": str(endpoints[0].get("details", {}).get("route") or "/"),
                "rights": "À préciser (aucune annotation sécurité dédiée détectée)",
                "evidence": ev,
            }
        )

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
                "evidence": _fmt_ev(trigs[0]["item"]),
            }
        )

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
        use_cases.append(
            {
                "id": f"UC-{u_idx:03d}",
                "feature": feat_of.get(trig["domain"]),
                "title": trig["title"],
                "info_level": "deduction",
                "evidence": [_fmt_ev(trig["item"])],
                "actor": trig["actor"],
                "trigger": trig["trigger"],
                "preconditions": trig.get("preconditions") or "À compléter par lecture des gardes d'accès.",
                "main_flow": trig["main_flow"],
                "error_flows": trig["error_flows"],
                "postconditions": trig["postconditions"],
            }
        )

    # 6. Règles métier RG-* depuis business_rules_hints
    business_rules: list[dict[str, str]] = []
    for r_idx, hint in enumerate(rule_hints[:MAX_RULES], start=1):
        det = hint.get("details") or {}
        rule_name = str(hint.get("symbol") or hint.get("kind") or f"Règle {r_idx}")
        val = str(det.get("value") or det.get("values") or hint.get("kind") or "-")
        business_rules.append(
            {
                "id": f"RG-{r_idx:03d}",
                "rule": f"Contrainte / constante `{rule_name}`",
                "values": val[:80],
                "info_level": "fact",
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
            "contract": str(ev_item.get("details") or "-"),
            "auth": "Interne broker",
            "evidence": _fmt_ev(ev_item),
        }
        for ev_item in messaging[:15]
    ] + [
        {
            "kind": str(job.get("kind", "Job")),
            "name": str(job.get("symbol") or "-"),
            "contract": str(job.get("details") or "-"),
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

    coverage = _coverage(surfaces_res, triggers, ranked, use_cases, rule_hints, business_rules, ignored)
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

    draft = build_draft_spec_data(
        topo,
        surf,
        source_path=source_path,
        audit_data=audit_data,
        project_name=project_name,
    )
    draft_file.write_text(redact_text(json.dumps(draft, indent=2, ensure_ascii=False)).text, encoding="utf-8")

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
        },
        "rendered": rendered,
    }
