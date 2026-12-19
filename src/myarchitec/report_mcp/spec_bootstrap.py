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

    # 4. Domaines fonctionnels FEAT-* regroupés par contrôleur / préfixe de route
    grouped_eps: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ep in endpoints:
        route = str(ep.get("details", {}).get("route") or "")
        segs = [s for s in route.strip("/").split("/") if s and not s.startswith("{")]
        domain = segs[1] if len(segs) >= 2 and segs[0] in ("api", "v1", "v2") else (segs[0] if segs else str(ep.get("symbol") or "Cœur"))
        grouped_eps[domain].append(ep)

    func_domains: list[dict[str, str]] = []
    for f_idx, (dom, eps) in enumerate(list(grouped_eps.items())[:20], start=1):
        routes_preview = ", ".join(
            f"{e.get('details', {}).get('method', '')} {e.get('details', {}).get('route', e.get('symbol', ''))}".strip()
            for e in eps[:4]
        )
        func_domains.append(
            {
                "id": f"FEAT-{f_idx:03d}",
                "domain": dom,
                "name": f"Gestion {dom}",
                "summary": f"{len(eps)} surface(s) détectée(s) ({routes_preview})",
                "symbol": str(eps[0].get("symbol") or dom),
                "source_anchors": _anchor_dict(eps[0]),
                "evidence": _fmt_ev(eps[0]),
            }
        )

    # 5. Cas d'usage UC-* (deduction depuis endpoints représentatifs)
    use_cases: list[dict[str, Any]] = []
    for u_idx, ep in enumerate(endpoints[:12], start=1):
        det = ep.get("details") or {}
        method = str(det.get("method") or ep.get("kind") or "ACTION")
        route = str(det.get("route") or det.get("tool_name") or ep.get("symbol") or "/")
        use_cases.append(
            {
                "id": f"UC-{u_idx:03d}",
                "title": f"{method} {route}",
                "info_level": "deduction",
                "symbol": str(ep.get("symbol") or f"{method} {route}"),
                "source_anchors": _anchor_dict(ep),
                "evidence": [_fmt_ev(ep)],
                "actor": "Client / Opérateur",
                "trigger": f"Invocation `{method} {route}` (`{ep.get('symbol', '-')}`)",
                "preconditions": "À compléter par lecture des gardes d'accès.",
                "main_flow": f"1. Réception sur `{route}`.\n2. Traitement métier par `{ep.get('symbol', '-')}` (à détailler).",
                "error_flows": "Codes HTTP / exceptions à vérifier dans le contrôleur.",
                "postconditions": "Réponse retournée ou événement émis.",
            }
        )

    # 6. Règles métier RG-* depuis business_rules_hints
    business_rules: list[dict[str, Any]] = []
    for r_idx, hint in enumerate(rule_hints[:25], start=1):
        det = hint.get("details") or {}
        rule_name = str(hint.get("symbol") or hint.get("kind") or f"Règle {r_idx}")
        val = str(det.get("value") or det.get("values") or hint.get("kind") or "-")
        business_rules.append(
            {
                "id": f"RG-{r_idx:03d}",
                "rule": f"Contrainte / constante `{rule_name}`",
                "values": val[:80],
                "info_level": "fact",
                "symbol": rule_name,
                "source_anchors": _anchor_dict(hint),
                "evidence": _fmt_ev(hint),
            }
        )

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
        "business_rules": business_rules,
        "gwt_scenarios": gwt_scenarios,
        "decision_tables": decision_tables,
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
