"""Moteur d'audit différentiel continu & d'impact documentaire (`STALE`) sur PR/commit."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.graph_models import GraphEdgeKind, GraphNodeKind, UnifiedArchitectureGraph
from myarchitec.common.redaction import contains_unredacted_secret, redact_text
from myarchitec.dat.models import FactQualification
from myarchitec.repo_mcp.commit_impact import analyze_commit_impact
from myarchitec.repo_mcp.data_model_diff import analyze_data_impact

from .compare import compare_audit_results
from .graph_builder import build_unified_graph
from .spec_registry import find_spec_registry, load_spec_registry, save_spec_registry

_MANIFEST_RE = re.compile(
    r"(^|/)(pom\.xml|build\.gradle(\.kts)?|[^/]+\.csproj|[^/]+\.sln|Dockerfile(\.[^/]+)?|docker-compose[^/]*\.ya?ml|package\.json|pyproject\.toml)$",
    re.I,
)
_SECURITY_OR_CONFIG_RE = re.compile(
    r"(security|auth|oauth|oidc|jwt|filter|config|application[^/]*\.(ya?ml|properties)|appsettings[^/]*\.json|\.config)$",
    re.I,
)
_RUNTIME_RE = re.compile(
    r"(controller|endpoint|resource|handler|listener|consumer|producer|kafka|router|service)\.(java|cs|py|ts)$",
    re.I,
)


def _norm_path(raw: str) -> str:
    return str(raw or "").strip().replace("\\", "/").lstrip("./")


def _norm_comp(raw: str) -> str:
    return re.sub(r"[^a-z0-9._-]+", "-", str(raw or "").strip().lower()).strip("-")


def _component_display_name(comp: dict[str, Any]) -> str:
    raw_name = comp.get("name")
    if raw_name is not None and str(raw_name).strip():
        return str(raw_name).strip()
    raw_path = str(comp.get("path") or "").strip()
    if raw_path and raw_path != ".":
        return raw_path
    return "(racine)"


def _symbol_variants(sym: str) -> set[str]:
    cleaned = str(sym or "").strip()
    if not cleaned:
        return set()
    out = {cleaned.lower()}
    # Ex. "com.demo.OrderService#shipOrder" -> "orderservice.shiporder", "orderservice#shiporder", "shiporder"
    norm = cleaned.replace("#", ".")
    out.add(norm.lower())
    parts = [p for p in norm.split(".") if p]
    if len(parts) >= 2:
        out.add(f"{parts[-2]}.{parts[-1]}".lower())
    if parts:
        out.add(parts[-1].lower())
    return out


def _load_or_build_baseline_graph(baseline_dir: Path) -> UnifiedArchitectureGraph:
    graph_file = baseline_dir / "myarchitec-graph.json"
    if graph_file.is_file():
        try:
            raw = json.loads(graph_file.read_text(encoding="utf-8"))
            return UnifiedArchitectureGraph.model_validate(raw)
        except Exception as exc:
            raise AuditError(
                ErrorCode.VALIDATION_FAILED,
                f"Graphe baseline invalide '{graph_file}': {exc}",
                {"path": str(graph_file)},
            ) from exc

    res = build_unified_graph(baseline_dir, write_file=False, return_graph=True)
    raw = res.get("graph")
    if isinstance(raw, dict):
        return UnifiedArchitectureGraph.model_validate(raw)
    import tempfile

    with tempfile.TemporaryDirectory(prefix="myarchitec-graph-ro-") as tmp:
        tmp_path = Path(tmp) / "myarchitec-graph.json"
        build_unified_graph(baseline_dir, output_path=tmp_path, write_file=True)
        raw = json.loads(tmp_path.read_text(encoding="utf-8"))
        return UnifiedArchitectureGraph.model_validate(raw)


def _paths_match(a: str, b: str) -> bool:
    na, nb = _norm_path(a), _norm_path(b)
    if not na or not nb:
        return False
    return na == nb or na.endswith("/" + nb) or nb.endswith("/" + na)


def _data_impact(repo: Path, commit_res: dict[str, Any], changed_files: list[str]) -> dict[str, Any]:
    """Tables touchées par le commit. Une lecture en échec est dite, elle ne bloque pas le reste de l'impact."""
    types = {str(s).split("#")[0].rsplit(".", 1)[-1] for c in commit_res.get("components") or [] for s in c.get("changed_symbols") or []}
    try:
        data = analyze_data_impact(repo.expanduser().resolve(), str(commit_res["base"]), str(commit_res["commit"]), changed_files, types)
        if "sans ancêtre commun" in str(commit_res.get("base_rule") or ""):
            data["limits"].insert(0, "Aucun ancêtre commun entre la base et la PR (historique tronqué ?) : une suppression affichée peut venir de la base.")
        return data
    except (AuditError, OSError, ValueError, KeyError) as exc:
        return {"tables": [], "introduced_mismatches": [], "resolved_mismatches": [], "migrations": [], "analyzed": False,
                "limits": [f"Modèle de données non comparé : {redact_text(str(exc)).text[:200]}"], "note": ""}


def _data_summary(data: dict[str, Any] | None) -> dict[str, Any]:
    if data is None:
        return {}
    risks = [*(r for t in data["tables"] for r in t["risks"]), *data["migrations"], *data["introduced_mismatches"]]
    return {"tables_changed_count": sum(t["change"] != "access" for t in data["tables"]),
            "tables_accessed_count": sum(t["change"] == "access" for t in data["tables"]),
            "introduced_mismatches_count": len(data["introduced_mismatches"]),
            "schema_risks_high": sum(r["severity"] == "high" for r in risks)}


def compute_documentation_impact(
    repo_path: str | Path,
    baseline_dir: str | Path,
    *,
    base_ref: str | None = None,
    head_ref: str = "HEAD",
    current_audit_results_path: str | Path | None = None,
    current_dat_knowledge_path: str | Path | None = None,
    apply_stale: bool = False,
    output_dir: str | Path | None = None,
    max_depth: int = 3,
    data_impact: bool = True,
) -> dict[str, Any]:
    """Chaîne `commit_impact` avec le graphe AKM v2 baseline pour calculer les éléments documentaires `STALE`."""
    base_root = Path(baseline_dir).expanduser().resolve()
    if not base_root.is_dir():
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Dossier baseline introuvable: '{base_root}'.",
            {"baseline_dir": str(base_root)},
        )

    commit_res = analyze_commit_impact(
        source_path=repo_path,
        commit=head_ref,
        base=base_ref,
        max_depth=max_depth,
    )
    graph = _load_or_build_baseline_graph(base_root)

    # 1. Ensembles déterministes issus de commit_impact
    changed_files = sorted(
        {_norm_path(c["path"]) for c in commit_res.get("changed_files") or [] if c.get("path")}
        | {_norm_path(c["old_path"]) for c in commit_res.get("changed_files") or [] if c.get("old_path")}
    )
    changed_sym_variants: set[str] = set()
    for s in commit_res.get("changed_symbols") or []:
        changed_sym_variants |= _symbol_variants(str(s.get("symbol") or ""))

    impacted_sym_variants: set[str] = set()
    possible_sym_variants: set[str] = set()
    modified_comps: set[str] = set()
    impacted_comps: set[str] = set()
    possibly_impacted_comps: set[str] = set()
    total_unresolved_calls = 0

    for comp in commit_res.get("components") or []:
        cname = _norm_comp(str(comp.get("name") or ""))
        raw_path = str(comp.get("path") or "")
        cpath = _norm_comp(raw_path)
        verdict = str(comp.get("verdict") or "")
        total_unresolved_calls += int(comp.get("unresolved_calls") or 0)
        ids = {x for x in (cname, cpath) if x and x != "."}
        if raw_path == ".":
            ids.add(_norm_comp(graph.project_slug))
            ids.add(_norm_comp(graph.project_name))
        ident = comp.get("identity") or {}
        if isinstance(ident, dict) and ident.get("component_id"):
            ids.add(_norm_comp(str(ident["component_id"])))
        if verdict == "modified":
            modified_comps |= ids
        elif verdict == "impacted":
            impacted_comps |= ids
        elif verdict == "possibly_impacted":
            possibly_impacted_comps |= ids

        for imp in comp.get("impacted") or []:
            impacted_sym_variants |= _symbol_variants(str(imp.get("symbol") or ""))
        for poss in comp.get("possible") or []:
            for m in poss.get("matches") or []:
                possible_sym_variants |= _symbol_variants(str(m))

    direct_comps = modified_comps | impacted_comps
    all_touched_sym_variants = changed_sym_variants | impacted_sym_variants

    # Indexation du graphe
    nodes_by_id = {n.id: n for n in graph.nodes}
    edges_by_source: dict[str, list[Any]] = {}
    edges_by_target: dict[str, list[Any]] = {}
    for e in graph.edges:
        edges_by_source.setdefault(e.source_id, []).append(e)
        edges_by_target.setdefault(e.target_id, []).append(e)

    def _node_component_keys(node_id: str) -> set[str]:
        keys: set[str] = set()
        for e in edges_by_target.get(node_id, []):
            src_n = nodes_by_id.get(e.source_id)
            if src_n and src_n.kind == GraphNodeKind.COMPONENT:
                keys.add(_norm_comp(src_n.external_id or src_n.label))
                keys.add(_norm_comp(src_n.id.removeprefix("comp:")))
        for e in edges_by_source.get(node_id, []):
            dst_n = nodes_by_id.get(e.target_id)
            if dst_n and dst_n.kind == GraphNodeKind.COMPONENT:
                keys.add(_norm_comp(dst_n.external_id or dst_n.label))
                keys.add(_norm_comp(dst_n.id.removeprefix("comp:")))
        return keys

    def _sources_touch_changed_files(sources: list[Any]) -> list[str]:
        hits: list[str] = []
        for src in sources:
            for cf in changed_files:
                if _paths_match(src.file, cf):
                    hits.append(cf)
                    break
        return sorted(set(hits))

    def _sources_touch_symbols(sources: list[Any], target_variants: set[str]) -> list[str]:
        hits: list[str] = []
        for src in sources:
            if src.symbol and (_symbol_variants(src.symbol) & target_variants):
                hits.append(src.symbol)
        return sorted(set(hits))

    # 2. Détection STALE sur specs (RG-*, UC-*, FEAT-*, NFR-*)
    # Les composants qui portent des spécifications : un constat d'audit peut nommer un fichier, ce n'en est pas un.
    comp_nodes = [n for n in graph.nodes if n.kind == GraphNodeKind.COMPONENT]
    implementing = {e.source_id for e in graph.edges if e.kind == GraphEdgeKind.IMPLEMENTS}
    is_single_comp = len(comp_nodes) <= 1 or len(implementing) == 1

    stale_spec_reasons: dict[str, list[str]] = {}
    possible_spec_reasons: dict[str, list[str]] = {}

    for node in sorted(graph.nodes, key=lambda n: n.id):
        if node.kind != GraphNodeKind.SPEC_ITEM:
            continue
        reasons: list[str] = []
        possible_reasons: list[str] = []

        file_hits = _sources_touch_changed_files(node.sources)
        if file_hits:
            reasons.append(f"source modifiée : {', '.join(file_hits)}")
        sym_hits = _sources_touch_symbols(node.sources, all_touched_sym_variants)
        if sym_hits:
            reasons.append(f"symbole touché : {', '.join(sym_hits)}")

        comp_keys = _node_component_keys(node.id)
        comp_hits = sorted(comp_keys & direct_comps)
        if comp_hits:
            # Dans un dépôt mono-composant, un élément déjà sourcé sur un fichier/symbole précis
            # ne doit pas passer STALE pour une modification d'un autre fichier sans rapport.
            if is_single_comp and node.sources and not reasons:
                possible_reasons.append(f"même composant racine impacté : {', '.join(comp_hits)}")
            elif not is_single_comp or not node.sources:
                reasons.append(f"composant impacté : {', '.join(comp_hits)}")

        if not reasons:
            poss_syms = _sources_touch_symbols(node.sources, possible_sym_variants)
            if poss_syms:
                possible_reasons.append(f"appel non résolu sur symbole : {', '.join(poss_syms)}")
            poss_comps = sorted(comp_keys & possibly_impacted_comps)
            if poss_comps:
                possible_reasons.append(f"composant possiblement impacté : {', '.join(poss_comps)}")

        if reasons:
            stale_spec_reasons[node.id] = sorted(set(reasons))
        elif possible_reasons:
            possible_spec_reasons[node.id] = sorted(set(possible_reasons))

    # Propagation DERIVED_FROM (ex. RG-001 STALE -> FEAT-001 STALE)
    for e in graph.edges:
        if e.kind == GraphEdgeKind.DERIVED_FROM and e.source_id in stale_spec_reasons:
            src_ext = nodes_by_id[e.source_id].external_id or e.source_id
            stale_spec_reasons.setdefault(e.target_id, []).append(f"dérivé impacté : {src_ext}")

    stale_specs = [
        {
            "id": nodes_by_id[nid].external_id or nid,
            "node_id": nid,
            "title": nodes_by_id[nid].label,
            "spec_type": nodes_by_id[nid].attributes.get("spec_type"),
            "previous_qualification": nodes_by_id[nid].qualification.value,
            "new_qualification": FactQualification.STALE.value,
            "reasons": sorted(set(reasons)),
        }
        for nid, reasons in sorted(stale_spec_reasons.items())
    ]
    possibly_impacted_specs = [
        {
            "id": nodes_by_id[nid].external_id or nid,
            "node_id": nid,
            "title": nodes_by_id[nid].label,
            "spec_type": nodes_by_id[nid].attributes.get("spec_type"),
            "reasons": sorted(set(reasons)),
        }
        for nid, reasons in sorted(possible_spec_reasons.items())
        if nid not in stale_spec_reasons
    ]

    # 2 bis. Tables touchées : entités du graphe concernées, et spécifications qui les atteignent
    data = _data_impact(Path(repo_path), commit_res, changed_files) if data_impact else None
    touched_entities: dict[str, str] = {}
    if data is not None:
        entity_nodes: dict[str, list[Any]] = {}
        for node in graph.nodes:
            if node.kind == GraphNodeKind.DATA_ENTITY:
                entity_nodes.setdefault(node.external_id or node.id, []).append(node)
        listed = {s["node_id"]: s for s in possibly_impacted_specs}
        for table in data["tables"]:
            linked: list[str] = []
            for eid in table["entity_ids"]:
                found = entity_nodes.get(eid, [])
                same = [n for n in found if n.attributes.get("service") == table["service"]] or found
                if len(same) != 1:
                    continue
                if table["change"] != "access":
                    touched_entities[same[0].id] = table["table"]
                for e in edges_by_target.get(same[0].id, []):
                    if e.kind == GraphEdgeKind.ACCESSES:
                        linked.append(e.source_id)
            table["spec_items"] = sorted({nodes_by_id[n].external_id or n for n in linked})
            if table["change"] == "access":
                continue
            for nid in sorted(set(linked) - set(stale_spec_reasons)):
                reason = f"table touchée : {table['table']}"
                if nid in listed:
                    listed[nid]["reasons"] = sorted({*listed[nid]["reasons"], reason})
                else:
                    listed[nid] = {"id": nodes_by_id[nid].external_id or nid, "node_id": nid, "title": nodes_by_id[nid].label,
                                   "spec_type": nodes_by_id[nid].attributes.get("spec_type"), "reasons": [reason]}
        possibly_impacted_specs = [listed[k] for k in sorted(listed)]

    # 3. Constats (F-*) & Preuves (EV-*) touchés
    touched_evidence_ids: set[str] = set()
    for node in graph.nodes:
        if node.kind == GraphNodeKind.EVIDENCE and _sources_touch_changed_files(node.sources):
            touched_evidence_ids.add(node.id)

    impacted_findings: list[dict[str, Any]] = []
    impacted_finding_ids: set[str] = set()
    for node in sorted(graph.nodes, key=lambda n: n.id):
        if node.kind != GraphNodeKind.FINDING:
            continue
        reasons = []
        file_hits = _sources_touch_changed_files(node.sources)
        if file_hits:
            reasons.append(f"preuve sur fichier modifié : {', '.join(file_hits)}")
        comp_hits = sorted(_node_component_keys(node.id) & direct_comps)
        if comp_hits:
            reasons.append(f"composant affecté : {', '.join(comp_hits)}")
        ev_hits = sorted(
            e.target_id for e in edges_by_source.get(node.id, [])
            if e.kind == GraphEdgeKind.EVIDENCED_BY and e.target_id in touched_evidence_ids
        )
        if ev_hits:
            reasons.append(f"preuve modifiée : {', '.join(ev_hits)}")
        if reasons:
            impacted_finding_ids.add(node.id)
            impacted_findings.append(
                {
                    "id": node.external_id or node.id,
                    "node_id": node.id,
                    "title": node.label,
                    "severity": node.attributes.get("severity"),
                    "reasons": sorted(set(reasons)),
                }
            )

    # 4. Exigences (STD-*) STALE
    stale_requirements: list[dict[str, Any]] = []
    stale_req_ids: set[str] = set()
    for node in sorted(graph.nodes, key=lambda n: n.id):
        if node.kind != GraphNodeKind.REQUIREMENT:
            continue
        reasons = []
        for e in edges_by_target.get(node.id, []):
            if e.kind == GraphEdgeKind.EVALUATED_BY and e.source_id in stale_spec_reasons:
                src_ext = nodes_by_id[e.source_id].external_id or e.source_id
                reasons.append(f"spécification STALE liée : {src_ext}")
            elif e.kind == GraphEdgeKind.VIOLATES and e.source_id in impacted_finding_ids:
                src_ext = nodes_by_id[e.source_id].external_id or e.source_id
                reasons.append(f"constat impacté : {src_ext}")
        for e in edges_by_source.get(node.id, []):
            if e.kind == GraphEdgeKind.EVIDENCED_BY and e.target_id in touched_evidence_ids:
                ev_ext = nodes_by_id[e.target_id].external_id or e.target_id
                reasons.append(f"preuve modifiée : {ev_ext}")
        if reasons:
            stale_req_ids.add(node.id)
            stale_requirements.append(
                {
                    "id": node.external_id or node.id,
                    "node_id": node.id,
                    "title": node.label,
                    "domain": node.attributes.get("domain"),
                    "status": node.status,
                    "reasons": sorted(set(reasons)),
                }
            )

    # 5. ADR impactées
    stale_adrs: list[dict[str, Any]] = []
    stale_adr_ids: set[str] = set()
    for node in sorted(graph.nodes, key=lambda n: n.id):
        if node.kind != GraphNodeKind.ADR:
            continue
        reasons = []
        src_ref = str(node.attributes.get("source_ref") or "").strip()
        if src_ref and any(_paths_match(src_ref, cf) for cf in changed_files):
            reasons.append(f"fichier ADR modifié : {src_ref}")
        comp_hits = sorted(_node_component_keys(node.id) & direct_comps)
        if comp_hits:
            reasons.append(f"composant gouverné impacté : {', '.join(comp_hits)}")
        if reasons:
            stale_adr_ids.add(node.id)
            stale_adrs.append(
                {
                    "id": node.external_id or node.id,
                    "node_id": node.id,
                    "title": node.label,
                    "status": node.status,
                    "reasons": sorted(set(reasons)),
                }
            )

    # 6. Sections arc42 & vues C4 impactées
    arc42_map: dict[str, list[str]] = {}
    if direct_comps or any(_MANIFEST_RE.search(cf) for cf in changed_files):
        arc42_map.setdefault("5 — Building Block View & Vues C4", []).append(
            "Composants ou manifests de build/déploiement modifiés"
        )
    if any(s.get("spec_type") == "use_case" for s in stale_specs) or any(_RUNTIME_RE.search(cf) for cf in changed_files):
        arc42_map.setdefault("6 — Runtime View", []).append(
            "Points d'entrée, contrôleurs, flux ou cas d'usage impactés"
        )
    if any(_SECURITY_OR_CONFIG_RE.search(cf) for cf in changed_files) or any(
        str(r.get("domain") or "").lower().startswith(("sécur", "secur", "résil", "resil"))
        for r in stale_requirements
    ):
        arc42_map.setdefault("8 — Cross-cutting Concepts", []).append(
            "Configuration, sécurité ou exigences transverses impactées"
        )
    if stale_adrs:
        arc42_map.setdefault("9 — Architecture Decisions (ADR)", []).append(
            f"{len(stale_adrs)} ADR associée(s) à réexaminer"
        )
    if impacted_findings:
        arc42_map.setdefault("11 — Risks & Technical Debt", []).append(
            f"{len(impacted_findings)} constat(s) d'audit à revérifier"
        )

    stale_arc42_sections = [
        {"section": sec, "reasons": sorted(set(rs))}
        for sec, rs in sorted(arc42_map.items())
    ]

    # 7. Comparaisons optionnelles Audit & DAT
    audit_diff: dict[str, Any] | None = None
    baseline_audit = base_root / "audit-results.json"
    if current_audit_results_path is not None and baseline_audit.is_file():
        audit_diff = compare_audit_results(baseline_audit, current_audit_results_path)

    dat_diff: dict[str, Any] | None = None
    baseline_dat = (
        base_root / "dat-knowledge.json"
        if (base_root / "dat-knowledge.json").is_file()
        else (base_root / "dat" / "dat-knowledge.json" if (base_root / "dat" / "dat-knowledge.json").is_file() else None)
    )
    if current_dat_knowledge_path is not None and baseline_dat is not None:
        from myarchitec.dat import compare_dat_snapshots

        dat_diff = compare_dat_snapshots(baseline_dat, current_dat_knowledge_path)

    # 8. Empreinte déterministe de reproductibilité
    deterministic_core = {
        "commit": commit_res["commit"],
        "base": commit_res["base"],
        "changed_files": changed_files,
        "components_verdicts": sorted(
            (_component_display_name(c), str(c.get("verdict")), int(c.get("unresolved_calls") or 0))
            for c in commit_res.get("components") or []
        ),
        "stale_specs": [s["id"] for s in stale_specs],
        "possibly_impacted_specs": [s["id"] for s in possibly_impacted_specs],
        "stale_requirements": [r["id"] for r in stale_requirements],
        "impacted_findings": [f["id"] for f in impacted_findings],
        "stale_adrs": [a["id"] for a in stale_adrs],
        "stale_arc42_sections": [s["section"] for s in stale_arc42_sections],
    }
    if data is not None and (data["tables"] or data["introduced_mismatches"] or data["migrations"]):
        deterministic_core["data"] = {k: data[k] for k in ("tables", "introduced_mismatches", "migrations")}
    impact_hash = "sha256:" + hashlib.sha256(
        json.dumps(deterministic_core, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()

    # 9. Application optionnelle du statut STALE dans output_dir (non destructif sur baseline_dir)
    written_files: dict[str, str] = {}
    if apply_stale and output_dir is not None:
        out = Path(output_dir).expanduser().resolve()
        out.mkdir(parents=True, exist_ok=True)
        stale_node_ids = set(stale_spec_reasons) | stale_req_ids | stale_adr_ids | set(touched_entities)
        updated_nodes = [
            (
                n.model_copy(update={"qualification": FactQualification.STALE})
                if n.id in stale_node_ids
                else n
            )
            for n in graph.nodes
        ]
        updated_graph = graph.model_copy(update={"nodes": updated_nodes})
        g_serialized = json.dumps(updated_graph.model_dump(mode="json"), indent=2, ensure_ascii=False)
        leaked = contains_unredacted_secret(g_serialized)
        if leaked:
            raise AuditError(
                ErrorCode.SECRET_EXPOSURE_BLOCKED,
                f"Secret(s) non masqué(s) dans myarchitec-graph.json: {', '.join(leaked)}.",
            )
        g_out = out / "myarchitec-graph.json"
        g_out.write_text(redact_text(g_serialized).text + "\n", encoding="utf-8")
        written_files["graph"] = str(g_out)

        base_reg = find_spec_registry(base_root)
        if base_reg is not None:
            reg = load_spec_registry(base_reg)
            stale_spec_ext_ids = {s["id"] for s in stale_specs}
            updated_items = [
                (
                    it.model_copy(update={"qualification": FactQualification.STALE})
                    if it.id in stale_spec_ext_ids
                    else it
                )
                for it in reg.items
            ]
            reg_out = out / "spec-registry.json"
            save_spec_registry(reg.model_copy(update={"items": updated_items}), reg_out)
            written_files["spec_registry"] = str(reg_out)

    has_regression = False
    if audit_diff is not None:
        regressed = audit_diff.get("requirements_diff", {}).get("regressed") or []
        new_critical_high = [
            f for f in (audit_diff.get("findings_diff", {}).get("new") or [])
            if f.get("severity") in ("critical", "high")
        ]
        has_regression = bool(regressed or new_critical_high)

    return {
        "project_name": graph.project_name,
        "project_slug": graph.project_slug,
        "commit": commit_res["commit"],
        "base": commit_res["base"],
        "impact_hash": impact_hash,
        "summary": {
            "changed_files": len(changed_files),
            "changed_symbols": commit_res["summary"]["changed_symbols"],
            "components_modified": commit_res["summary"]["components_modified"],
            "components_impacted": commit_res["summary"]["components_impacted"],
            "components_possibly_impacted": commit_res["summary"]["components_possibly_impacted"],
            "stale_specs_count": len(stale_specs),
            "possibly_impacted_specs_count": len(possibly_impacted_specs),
            "stale_requirements_count": len(stale_requirements),
            "impacted_findings_count": len(impacted_findings),
            "stale_adrs_count": len(stale_adrs),
            "stale_arc42_sections_count": len(stale_arc42_sections),
            "unresolved_calls": total_unresolved_calls,
            "has_audit_regression": has_regression,
            **_data_summary(data),
        },
        "data_impact": data,
        "components": commit_res["components"],
        "stale_specs": stale_specs,
        "possibly_impacted_specs": possibly_impacted_specs,
        "stale_requirements": stale_requirements,
        "impacted_findings": impacted_findings,
        "stale_adrs": stale_adrs,
        "stale_arc42_sections": stale_arc42_sections,
        "audit_diff": audit_diff,
        "dat_diff": dat_diff,
        "coverage": commit_res["coverage"],
        "written_files": written_files,
    }


def _append_capped_bullets(lines: list[str], heading: str, items: list[str], *, cap: int = 10) -> None:
    if not items:
        return
    lines.extend(["", heading, ""])
    lines.extend(items[:cap])
    if len(items) > cap:
        rest = len(items) - cap
        lines.extend(
            [
                "",
                f"<details><summary>Voir les {rest} autre(s) élément(s)</summary>",
                "",
                *items[cap:],
                "",
                "</details>",
            ]
        )


_TABLE_CHANGES = {"created": "créée", "dropped": "supprimée", "renamed": "renommée", "modified": "modifiée", "access": "accès modifié"}
CHANGE_LABELS = {
    "table_added": "table ajoutée", "table_removed": "table retirée", "table_renamed": "table renommée", "table_created": "table créée",
    "table_dropped": "table supprimée", "table_recreated": "table recréée", "column_recreated": "colonne recréée", "column_added": "colonne ajoutée", "column_removed": "colonne retirée", "column_renamed": "colonne renommée",
    "column_created": "colonne créée", "column_dropped": "colonne supprimée", "type_changed": "type modifié", "length_changed": "longueur modifiée",
    "nullability_changed": "obligation modifiée"}
_SEVERITY_ICONS = {"high": "🔴", "medium": "🟠", "low": "⚪"}


def _render_data_impact(lines: list[str], data: dict[str, Any]) -> None:
    """Risques d'abord, puis tables touchées avec leurs preuves."""
    risks = [(m["severity"], f"{m['detail']} (`{m['evidence']}`)") for m in data["migrations"]]
    risks += [(r["severity"], f"{r['detail']} (`{r['evidence']}`)") for t in data["tables"] for r in t["risks"]]
    risks += [(m["severity"], f"Écart introduit entre le code et les scripts, table `{m['table']}` : {m['detail']} "
               f"(`{m['code_evidence'] or m['schema_evidence']}`)") for m in data["introduced_mismatches"] if m["severity"] != "low"]
    order = {"high": 0, "medium": 1, "low": 2}
    _append_capped_bullets(lines, "### Risques sur les données", [f"- {_SEVERITY_ICONS[sev]} {text}" for sev, text in sorted(risks, key=lambda r: order[r[0]])])
    rows = []
    for t in data["tables"]:
        name = f"`{t['before']}` → `{t['table']}`" if t.get("before") else f"`{t['table']}`"
        entities = f" ({', '.join(t['entities'])})" if t["entities"] else ""
        rows.append(f"- **{name}**{entities} — {_TABLE_CHANGES[t['change']]}")
        for side, label in (("code", "Code"), ("database", "Base")):
            changes = t[side]
            for c in changes[:8]:
                column = f" `{c['column']}`" if c["column"] else ""
                where = " avant la PR" if c.get("side") == "base" else ""
                rows[-1] += f"\n  - {label} : {CHANGE_LABELS[c['kind']]}{column}, {c['detail']} (`{c['evidence']}`{where})"
            if len(changes) > 8:
                rows[-1] += f"\n  - {label} : {len(changes) - 8} autre(s) changement(s), dans `pr-impact.json`"
        if t["access"]:
            rows[-1] += "\n  - Accès : " + ", ".join(f"`{a['component']}` (`{a['evidence']}`)" for a in t["access"][:5])
        if t.get("spec_items"):
            rows[-1] += "\n  - Utilisée par : " + ", ".join(f"`{x}`" for x in t["spec_items"][:10]) + ("…" if len(t["spec_items"]) > 10 else "")
    _append_capped_bullets(lines, "### Tables touchées", rows)
    low = sum(m["severity"] == "low" for m in data["introduced_mismatches"])
    if low:
        lines.extend(["", f"{low} écart(s) mineur(s) entre le code et les scripts introduit(s) par cette PR, dans `pr-impact.json`."])
    if data["resolved_mismatches"]:
        lines.extend(["", f"{len(data['resolved_mismatches'])} écart(s) code/base résolu(s) par cette PR."])
    if data["limits"]:
        _append_capped_bullets(lines, "### Limites de lecture des données", [f"- {x}" for x in data["limits"]], cap=5)


def render_pr_impact_markdown(impact: dict[str, Any]) -> str:
    """Formate un résumé Markdown concis prêt pour commentaire PR GitHub/GitLab."""
    s = impact["summary"]
    base_short = str(impact.get("base") or "")[:8] or "base"
    head_short = str(impact.get("commit") or "")[:8] or "HEAD"

    stale_total = (
        int(s.get("stale_specs_count") or 0)
        + int(s.get("stale_requirements_count") or 0)
        + int(s.get("stale_adrs_count") or 0)
    )
    if s.get("schema_risks_high"):
        verdict = f"🔴 **RISQUE SUR LES DONNÉES** — {s['schema_risks_high']} point(s) à traiter avant fusion"
        if s.get("has_audit_regression"):
            verdict += ", et régression d'audit détectée"
    elif s.get("has_audit_regression"):
        verdict = "🔴 **RÉGRESSION D'AUDIT DÉTECTÉE** — action requise avant fusion"
    elif stale_total > 0:
        verdict = f"🟠 **RÉVISION DOCUMENTAIRE REQUISE** — {stale_total} élément(s) marqué(s) `STALE`"
    else:
        verdict = "🟢 **OK** — aucune dérive documentaire ni régression bloquante détectée"

    lines = [
        "<!-- myarchitec-pr-impact -->",
        f"## Argos Architect — Impact architectural & documentaire (`{base_short}..{head_short}`)",
        "",
        f"> **Verdict :** {verdict}",
        "",
        f"**Projet :** `{impact['project_name']}` · **Empreinte reproductible :** `{impact['impact_hash'][:19]}…`",
        "",
        "| Indicateur | Valeur |",
        "|---|---:|",
        f"| Fichiers modifiés | {s['changed_files']} |",
        f"| Composants modifiés / impactés / possibles | {s['components_modified']} / {s['components_impacted']} / {s['components_possibly_impacted']} |",
        f"| Spécifications `STALE` (`RG-*`, `UC-*`, `FEAT-*`) | {s['stale_specs_count']} |",
        f"| Exigences `STD-*` `STALE` | {s['stale_requirements_count']} |",
        f"| ADR à réexaminer | {s['stale_adrs_count']} |",
        f"| Sections arc42 / C4 impactées | {s['stale_arc42_sections_count']} |",
        f"| Appels non résolus (`unresolved_calls`) | {s['unresolved_calls']} |",
    ]
    if "tables_changed_count" in s:
        lines.insert(-1, f"| Tables modifiées / seulement accédées | {s['tables_changed_count']} / {s['tables_accessed_count']} |")
    if impact.get("data_impact"):
        _render_data_impact(lines, impact["data_impact"])

    touched_comps = [
        c for c in (impact.get("components") or [])
        if c.get("verdict") in ("modified", "impacted", "possibly_impacted")
    ]
    _append_capped_bullets(
        lines,
        "### Composants touchés",
        [
            f"- **`{_component_display_name(c)}`** (`{c.get('verdict')}`) — "
            f"{len(c.get('changed_files') or [])} fichier(s), "
            f"{c.get('impacted_count', 0)} symbole(s) impacté(s), "
            f"{c.get('unresolved_calls', 0)} appel(s) non résolu(s)"
            for c in touched_comps
        ],
    )

    _append_capped_bullets(
        lines,
        "### Spécifications & règles métier marquées `STALE`",
        [f"- **`{sp['id']}`** — {sp['title']} ({'; '.join(sp['reasons'])})" for sp in (impact.get("stale_specs") or [])],
    )

    _append_capped_bullets(
        lines,
        "### Spécifications possiblement impactées",
        [
            f"- **`{sp['id']}`** — {sp['title']} ({'; '.join(sp['reasons'])})"
            for sp in (impact.get("possibly_impacted_specs") or [])
        ],
    )

    _append_capped_bullets(
        lines,
        "### Exigences `STD-*` à réexaminer",
        [
            f"- **`{req['id']}`** — {req['title']} ({'; '.join(req['reasons'])})"
            for req in (impact.get("stale_requirements") or [])
        ],
    )

    _append_capped_bullets(
        lines,
        "### ADR à réexaminer",
        [
            f"- **`{adr['id']}`** — {adr['title']} ({'; '.join(adr['reasons'])})"
            for adr in (impact.get("stale_adrs") or [])
        ],
    )

    _append_capped_bullets(
        lines,
        "### Constats d'audit impactés",
        [
            f"- **`{f['id']}`** — {f['title']} ({'; '.join(f['reasons'])})"
            for f in (impact.get("impacted_findings") or [])
        ],
    )

    _append_capped_bullets(
        lines,
        "### Sections arc42 / C4 impactées",
        [
            f"- **{sec['section']}** : {'; '.join(sec['reasons'])}"
            for sec in (impact.get("stale_arc42_sections") or [])
        ],
    )

    if impact.get("audit_diff"):
        ad = impact["audit_diff"]
        md = ad["maturity_delta"]
        rd = ad["requirements_diff"]
        fd = ad["findings_diff"]
        lines.extend(
            [
                "",
                "### Delta d'audit",
                "",
                f"- **Maturité :** `{md['baseline_score']}` → `{md['current_score']}` (delta `{md['score_delta']:+}`)",
                f"- **Exigences :** {len(rd['improved'])} améliorée(s), {len(rd['regressed'])} régressée(s)",
                f"- **Constats :** {len(fd['resolved'])} résolu(s), {len(fd['new'])} nouveau(x)",
            ]
        )

    if impact.get("dat_diff"):
        dd = impact["dat_diff"]
        lines.extend(
            [
                "",
                "### Delta Auto-DAT",
                "",
                f"- **Faits ajoutés / retirés / modifiés :** {len(dd.get('facts_added') or [])} / {len(dd.get('facts_removed') or [])} / {len(dd.get('facts_changed') or [])}",
            ]
        )

    cov = impact.get("coverage") or {}
    reasons = cov.get("reasons") or []
    lines.extend(["", "### Limites d'analyse & couverture", ""])
    lines.append(
        f"- **Taux de résolution d'appels :** `{cov.get('resolved_ratio', 0)}` · "
        f"**Appels non résolus (`unresolved_calls`) :** `{s['unresolved_calls']}` (jamais interprétés comme une absence d'impact)."
    )
    for r in reasons[:5]:
        lines.append(f"- {r}")

    if stale_total > 0 or s.get("has_audit_regression"):
        lines.extend(
            [
                "",
                "### Actions recommandées",
                "",
                "- Resynchroniser les spécifications & le graphe : `myarchitec spec-discover . --out ./audit-output/specs --bootstrap-draft --render-docs`",
                "- Revalider la cohérence croisée du dossier : `myarchitec validate-dossier ./audit-output`",
            ]
        )

    rendered = "\n".join(lines) + "\n"
    leaked = contains_unredacted_secret(rendered)
    if leaked:
        raise AuditError(
            ErrorCode.SECRET_EXPOSURE_BLOCKED,
            f"Secret non masqué détecté dans pr-impact.md: {', '.join(leaked)}.",
        )
    return rendered
