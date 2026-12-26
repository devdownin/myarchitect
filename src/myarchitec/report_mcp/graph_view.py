"""Index compact de contexte composant AKM v2 pour les portails HTML offline et Argos Architect Studio."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from myarchitec.common.graph_models import GraphNodeKind, UnifiedArchitectureGraph
from myarchitec.dat.models import ArchitectureKnowledgeModel, FactQualification

DEFAULT_INLINE_GRAPH_BUDGET_BYTES = 1_500_000
_AUTO_TITLE_PREFIX = "[Indice automatique]"


def _clean_display_label(raw: str) -> str:
    stripped = str(raw or "").strip()
    if stripped.startswith(_AUTO_TITLE_PREFIX):
        return stripped[len(_AUTO_TITLE_PREFIX):].strip() or stripped
    return stripped


def _norm_key(raw: str) -> str:
    return re.sub(r"[^a-z0-9._-]+", "-", str(raw or "").strip().lower()).strip("-")


def _load_graph_if_present(root: Path) -> UnifiedArchitectureGraph | None:
    for cand in (root / "myarchitec-graph.json", root.parent / "myarchitec-graph.json"):
        if cand.is_file():
            try:
                return UnifiedArchitectureGraph.model_validate(json.loads(cand.read_text(encoding="utf-8")))
            except Exception:
                continue
    return None


def _apply_budget(payload: dict[str, Any], budget_bytes: int) -> dict[str, Any]:
    """Garantit que la charge JSON embarquée dans le HTML offline reste sous `budget_bytes`."""
    serialized = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(serialized) <= budget_bytes:
        payload["truncated"] = False
        payload["inline_bytes"] = len(serialized)
        return payload

    payload["truncated"] = True
    # 1. Réduire d'abord les listes de sources et attributs par composant
    for comp in (payload.get("components") or {}).values():
        if isinstance(comp, dict):
            comp["sources"] = (comp.get("sources") or [])[:5]
            comp["requirements"] = (comp.get("requirements") or [])[:25]
            comp["spec_items"] = (comp.get("spec_items") or [])[:25]
            comp["findings"] = (comp.get("findings") or [])[:20]
            comp["adrs"] = (comp.get("adrs") or [])[:15]

    serialized = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(serialized) <= budget_bytes:
        payload["inline_bytes"] = len(serialized)
        return payload

    # 2. Réduire ensuite search_index
    search = payload.get("search_index") or []
    while len(search) > 10 and len(serialized) > budget_bytes:
        search = search[: max(10, len(search) // 2)]
        payload["search_index"] = search
        serialized = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    # 3. En dernier recours, vider sources et limiter le nombre de composants détaillés
    if len(serialized) > budget_bytes:
        payload["search_index"] = search[:10]
        comps = payload.get("components") or {}
        trimmed: dict[str, Any] = {}
        for k, v in list(comps.items())[:10]:
            if isinstance(v, dict):
                trimmed[k] = {
                    "id": v.get("id"),
                    "name": v.get("name"),
                    "kind": v.get("kind"),
                    "status": v.get("status"),
                    "stale_count": v.get("stale_count", 0),
                    "requirements": (v.get("requirements") or [])[:5],
                    "spec_items": (v.get("spec_items") or [])[:5],
                    "findings": (v.get("findings") or [])[:5],
                    "adrs": (v.get("adrs") or [])[:5],
                    "sources": [],
                }
        payload["components"] = trimmed
        serialized = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    payload["inline_bytes"] = len(serialized)
    return payload


def build_component_context_index(
    source: str | Path | UnifiedArchitectureGraph | None = None,
    *,
    dat_model: ArchitectureKnowledgeModel | None = None,
    budget_bytes: int = DEFAULT_INLINE_GRAPH_BUDGET_BYTES,
) -> dict[str, Any]:
    """Construit l'index de contexte composant & recherche globale pour C4 Drawer / Ctrl+K."""
    graph: UnifiedArchitectureGraph | None = None
    if isinstance(source, UnifiedArchitectureGraph):
        graph = source
    elif source is not None:
        p = Path(source).expanduser().resolve()
        if p.is_file() and p.name == "myarchitec-graph.json":
            graph = UnifiedArchitectureGraph.model_validate(json.loads(p.read_text(encoding="utf-8")))
        elif p.is_dir():
            graph = _load_graph_if_present(p)
            if graph is None:
                # Reconstruire directement en mémoire lecture seule sans I/O temporaire
                try:
                    from .graph_builder import build_unified_graph

                    built = build_unified_graph(p, write_file=False, return_graph=True)
                    maybe_graph = built.get("graph")
                    if isinstance(maybe_graph, UnifiedArchitectureGraph):
                        graph = maybe_graph
                except Exception:
                    graph = None

    components: dict[str, dict[str, Any]] = {}
    search_index: list[dict[str, Any]] = []
    seen_search: set[tuple[str, str]] = set()

    def _add_search(item_id: str, kind: str, label: str, status: str = "", component: str = "") -> None:
        key = (kind, item_id)
        if key in seen_search:
            return
        seen_search.add(key)
        search_index.append(
            {
                "id": item_id,
                "kind": kind,
                "label": label[:120],
                "status": status,
                "component": component,
            }
        )

    def _ensure_comp(raw_name: str, *, kind: str = "component", status: str = "OBSERVED") -> dict[str, Any]:
        k = _norm_key(raw_name) or "app"
        if k not in components:
            components[k] = {
                "id": k,
                "name": raw_name,
                "kind": kind,
                "status": status,
                "requirements": [],
                "spec_items": [],
                "findings": [],
                "adrs": [],
                "divergences": [],
                "sources": [],
                "stale_count": 0,
            }
        return components[k]

    project_name = dat_model.component_name if dat_model else "Projet"
    project_slug = _norm_key(dat_model.component_id) if dat_model else "project"
    commit: str | None = (
        dat_model.generation_metadata.git.commit_sha if dat_model else None
    )

    if graph is not None:
        project_name = graph.project_name
        project_slug = graph.project_slug
        commit = graph.commit or commit
        nodes_by_id = {n.id: n for n in graph.nodes}

        # Arêtes adjacentes par nœud
        neighbors: dict[str, set[str]] = {}
        for e in graph.edges:
            neighbors.setdefault(e.source_id, set()).add(e.target_id)
            neighbors.setdefault(e.target_id, set()).add(e.source_id)

        comp_nodes = [n for n in graph.nodes if n.kind == GraphNodeKind.COMPONENT]
        if not comp_nodes:
            _ensure_comp(project_slug, kind="system", status="OBSERVED")

        # Collecte globale des exigences (associées à l'application racine) pour les afficher sur le composant principal
        all_reqs = [n for n in graph.nodes if n.kind == GraphNodeKind.REQUIREMENT]

        for cn in comp_nodes:
            entry = _ensure_comp(
                cn.external_id or cn.label,
                kind=str(cn.attributes.get("kind") or "component"),
                status=cn.qualification.value,
            )
            _add_search(entry["id"], "component", entry["name"], entry["status"], entry["id"])
            adj = neighbors.get(cn.id, set())
            seen_src: set[tuple[str, int]] = set()
            for nid in sorted(adj):
                nb = nodes_by_id.get(nid)
                if nb is None:
                    continue
                if nb.kind == GraphNodeKind.SPEC_ITEM:
                    sp = {
                        "id": nb.external_id or nb.id,
                        "title": nb.label,
                        "type": nb.attributes.get("spec_type") or "spec",
                        "qualification": nb.qualification.value,
                        "review_status": nb.human_review.status.value if nb.human_review else "pending",
                        "limits": nb.attributes.get("limits") or [],
                        "sources": [s.model_dump(mode="json") for s in nb.sources[:3]],
                    }
                    entry["spec_items"].append(sp)
                    if nb.qualification == FactQualification.STALE:
                        entry["stale_count"] += 1
                    for s in nb.sources:
                        sk = (s.file, s.start_line)
                        if sk not in seen_src:
                            seen_src.add(sk)
                            entry["sources"].append(s.model_dump(mode="json"))
                elif nb.kind == GraphNodeKind.FINDING:
                    entry["findings"].append(
                        {
                            "id": nb.external_id or nb.id,
                            "title": _clean_display_label(nb.label),
                            "severity": nb.attributes.get("severity") or "",
                            "status": nb.status or "",
                            "qualification": nb.qualification.value,
                        }
                    )
                    for s in nb.sources:
                        sk = (s.file, s.start_line)
                        if sk not in seen_src:
                            seen_src.add(sk)
                            entry["sources"].append(s.model_dump(mode="json"))
                elif nb.kind == GraphNodeKind.ADR:
                    entry["adrs"].append(
                        {
                            "id": nb.external_id or nb.id,
                            "title": nb.label,
                            "status": nb.status or "",
                            "decision": nb.attributes.get("decision") or "",
                            "qualification": nb.qualification.value,
                        }
                    )
                    if nb.qualification == FactQualification.STALE:
                        entry["stale_count"] += 1

            # Rattacher les exigences de l'application au composant principal ou par constat lié
            req_ids_added: set[str] = set()
            for rn in all_reqs:
                if rn.id in adj or _norm_key(entry["name"]) == _norm_key(project_slug):
                    rid = rn.external_id or rn.id
                    if rid not in req_ids_added:
                        req_ids_added.add(rid)
                        entry["requirements"].append(
                            {
                                "id": rid,
                                "title": rn.label,
                                "domain": rn.attributes.get("domain") or "",
                                "status": rn.status or "",
                                "severity": rn.attributes.get("severity") or "",
                                "qualification": rn.qualification.value,
                            }
                        )
                        if rn.qualification == FactQualification.STALE:
                            entry["stale_count"] += 1

        # Index global de recherche (Ctrl+K)
        for n in graph.nodes:
            ext = n.external_id or n.id
            if n.kind == GraphNodeKind.REQUIREMENT:
                _add_search(ext, "requirement", n.label, n.status or "", project_slug)
            elif n.kind == GraphNodeKind.FINDING:
                _add_search(ext, "finding", _clean_display_label(n.label), str(n.attributes.get("severity") or ""), project_slug)
            elif n.kind == GraphNodeKind.SPEC_ITEM:
                _add_search(ext, "spec_item", n.label, n.qualification.value, project_slug)
            elif n.kind == GraphNodeKind.ADR:
                _add_search(ext, "adr", n.label, n.status or "", project_slug)
            elif n.kind == GraphNodeKind.DATA_ENTITY:
                _add_search(ext, "data_entity", f"{n.label} (table {n.attributes.get('table')})", n.qualification.value, project_slug)
            elif n.kind == GraphNodeKind.DATA_STORE:
                _add_search(ext, "data_store", n.label, n.qualification.value, project_slug)
            for s in n.sources[:2]:
                _add_search(f"{s.file}:{s.start_line}", "file", s.symbol or s.file, "", project_slug)

    # Complément depuis le DAT model s'il est fourni (notamment pour dat.html autonome)
    if dat_model is not None:
        primary = _ensure_comp(dat_model.component_id, kind="system", status=dat_model.identity_qualification.value)
        _add_search(primary["id"], "component", dat_model.component_name, primary["status"], primary["id"])
        existing_adrs = {a["id"] for a in primary["adrs"]}
        for adr in [*dat_model.adrs_validated, *dat_model.adrs_proposed]:
            if adr.adr_id not in existing_adrs:
                primary["adrs"].append(
                    {
                        "id": adr.adr_id,
                        "title": adr.title,
                        "status": adr.status,
                        "decision": adr.decision,
                        "qualification": adr.qualification.value,
                    }
                )
                _add_search(adr.adr_id, "adr", adr.title, adr.status, primary["id"])
        for div in dat_model.divergences:
            primary["divergences"].append(
                {
                    "id": div.divergence_id,
                    "title": div.title,
                    "severity": div.severity,
                    "category": div.category,
                    "description": div.description,
                }
            )
        for cont in dat_model.containers:
            c_entry = _ensure_comp(cont.name, kind=cont.kind, status=cont.qualification.value)
            _add_search(c_entry["id"], "component", cont.name, cont.qualification.value, c_entry["id"])
            for ev in cont.evidence_refs[:5]:
                c_entry["sources"].append({"file": ev, "start_line": 1, "end_line": 1, "symbol": cont.name})

    payload: dict[str, Any] = {
        "schema_version": "2.0",
        "project_name": project_name,
        "project_slug": project_slug,
        "commit": commit,
        "graph_file": "myarchitec-graph.json",
        "components": components,
        "search_index": search_index,
        "truncated": False,
    }
    return _apply_budget(payload, budget_bytes)
