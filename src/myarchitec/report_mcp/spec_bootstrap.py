"""Pré-remplissage déterministe (`spec-data.draft.json`) depuis topologie, surfaces et audit lié."""

from __future__ import annotations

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
from .spec_triggers import FAMILIES, MAX_DOMAINS, collect_triggers, coverage_rows, group_by_domain, select_use_cases

# Plafonds du brouillon. Toute coupe est écrite dans la section « Couverture du brouillon ».
MAX_RULES = 25
MAX_INTERFACES = {"endpoints": 40, "messaging": 15, "jobs": 15}
MAX_DATA_MODELS = 40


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
            "path": str(a.get("path") or "."),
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

    # 4. Domaines fonctionnels FEAT-* : tous les déclencheurs, regroupés par domaine
    triggers, ignored_templates = collect_triggers(surfaces)
    groups = group_by_domain(triggers)
    func_domains: list[dict[str, str]] = []
    for f_idx, group in enumerate(groups[:MAX_DOMAINS], start=1):
        preview = ", ".join(t.title for t in group[:4]) + (", …" if len(group) > 4 else "")
        func_domains.append(
            {
                "id": f"FEAT-{f_idx:03d}",
                "domain": group[0].domain,
                "name": f"Gestion {group[0].domain}",
                "summary": f"{len(group)} déclencheur(s) ({preview})",
                "evidence": _fmt_ev(group[0].entries[0]),
            }
        )

    # 5. Cas d'usage UC-*, répartis entre les domaines
    selected = select_use_cases(groups[:MAX_DOMAINS])
    use_cases: list[dict[str, Any]] = []
    for u_idx, (group_idx, trig) in enumerate(selected, start=1):
        use_cases.append(
            {
                "id": f"UC-{u_idx:03d}",
                "title": trig.title,
                "feature": f"FEAT-{group_idx + 1:03d}",
                "info_level": "deduction",
                "evidence": list(dict.fromkeys(_fmt_ev(e) for e in trig.entries)),
                "actor": FAMILIES[trig.family][1],
                "trigger": trig.trigger,
                "preconditions": "À compléter par lecture des gardes d'accès et de la configuration.",
                "main_flow": f"Traitement par `{trig.symbol}` (à détailler).",
                "error_flows": "Erreurs, reprises et rejets à vérifier dans le code.",
                "postconditions": "À compléter : état persisté, réponse ou message émis.",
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
        for ep in endpoints[: MAX_INTERFACES["endpoints"]]
    ] + [
        {
            "kind": str(ev_item.get("kind", "Event")),
            "name": str(ev_item.get("symbol") or "-"),
            "contract": str(ev_item.get("details") or "-"),
            "auth": "Interne broker",
            "evidence": _fmt_ev(ev_item),
        }
        for ev_item in messaging[: MAX_INTERFACES["messaging"]]
    ] + [
        {
            "kind": str(job.get("kind", "Job")),
            "name": str(job.get("symbol") or "-"),
            "contract": str(job.get("details") or "-"),
            "auth": "Tâche interne planifiée",
            "evidence": _fmt_ev(job),
        }
        for job in jobs[: MAX_INTERFACES["jobs"]]
    ]

    models_list = [
        {
            "store": str(dm.get("kind", "Modèle")),
            "name": str(dm.get("symbol") or "-"),
            "role": str(dm.get("details", {}).get("table") or dm.get("kind") or "Entité / DTO"),
            "retention": "-",
            "evidence": _fmt_ev(dm),
        }
        for dm in data_models[:MAX_DATA_MODELS]
    ]

    # Couverture : ce qui a été détecté, ce qui est dans les documents
    found = surfaces_res.get("counts") or {}
    coverage = [
        *coverage_rows(triggers, selected),
        {"label": "Indices de règles métier", "found": found.get("business_rules_hints", len(rule_hints)), "kept": len(business_rules)},
        {"label": "Interfaces techniques", "found": sum(found.get(k, len(v)) for k, v in (("endpoints", endpoints), ("messaging_and_events", messaging), ("scheduled_and_async_jobs", jobs))), "kept": len(interfaces)},
        {"label": "Modèles de données", "found": found.get("data_models", len(data_models)), "kept": len(models_list)},
    ]
    coverage = [row for row in coverage if row["found"]]
    coverage_notes: list[str] = []
    cut = [k for k, truncated in (surfaces_res.get("truncated") or {}).items() if truncated]
    if cut:
        coverage_notes.append(
            f"Extraction plafonnée pour {', '.join(f'`{k}`' for k in cut)} : les nombres de déclencheurs sont des minimums "
            "(relever `max_items_per_category`)."
        )
    if len(selected) < len(triggers):
        coverage_notes.append(
            f"{len(triggers) - len(selected)} déclencheur(s) sans cas d'usage rédigé : la sélection prend chaque domaine à tour "
            "de rôle. La liste complète est dans `work/spec-surfaces.json`."
        )
    if len(groups) > MAX_DOMAINS:
        coverage_notes.append(f"{len(groups) - MAX_DOMAINS} domaine(s) non repris sur {len(groups)}.")
    if ignored_templates:
        coverage_notes.append(f"{ignored_templates} route(s) du modèle de projet ASP.NET (`WeatherForecast`) écartée(s).")
    if not triggers:
        coverage_notes.append("Aucun déclencheur lu : l'absence de détection ne prouve pas l'absence de fonction.")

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

    return {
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
        "coverage": coverage,
        "coverage_notes": coverage_notes,
        "business_rules": business_rules,
        "degraded_modes": ["Gestion d'erreurs et modes dégradés à compléter par lecture des handlers/contrôleurs."],
        "hypotheses": ["[DÉDUCTION] Ce brouillon initial (`spec-bootstrap`) doit être enrichi fonctionnellement par analyse des services cœur."],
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
    max_items_per_category: int = 2000,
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
        "coverage": draft["coverage"],
        "coverage_notes": draft["coverage_notes"],
        "files": {
            "topology": str(topo_file),
            "surfaces": str(surf_file),
            "draft": str(draft_file),
        },
        "rendered": rendered,
    }
