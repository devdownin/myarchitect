"""Diff d'architecture complet et déterministe entre deux dossiers d'analyse (ARCH-DIFF).

Compare deux instantanés (branches, commits ou releases) sur l'ensemble des artefacts disponibles :
- Audit (`audit-results.json`) : score de maturité, verdict CAT, exigences, constats et sévérités ;
- Graphe unifié AKM v2 (`myarchitec-graph.json`) : nœuds et arêtes ajoutés, supprimés ou modifiés ;
- Surfaces DAA (`daa/daa-knowledge.json`) : endpoints HTTP/gRPC, topics/messages, jobs, bases et tables SQL ;
- Paysage système & Ontologie (`system-landscape.json`) : flux inter-dépôts, bases partagées, concepts canoniques
  et dérives de types (`SL-CONCEPT-DRIFT`).

Produit également un diagramme Mermaid en diff visuel (vert = ajouté, rouge = supprimé, orange = modifié/dérive),
un rapport Markdown pédagogique et une page HTML autonome.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.governance import compute_cat_verdict
from myarchitec.common.redaction import contains_unredacted_secret, html_secret_error, redact_text

from .compare import compare_audit_results

SCHEMA_VERSION = "1.0"
_SAFE_ID_RE = re.compile(r"[^a-zA-Z0-9_]")


_COMPARABLE_CANDIDATES: tuple[str, ...] = (
    "audit-results.json",
    "myarchitec-graph.json",
    "work/myarchitec-graph.json",
    "daa/daa-knowledge.json",
    "daa-knowledge.json",
    "system-landscape.json",
)


def _find_first(folder: Path, candidates: Sequence[str]) -> Path | None:
    for rel in candidates:
        p = folder / rel
        if p.is_file():
            return p
    return None


def has_comparable_artifacts(folder: str | Path) -> bool:
    """Vrai si le dossier contient au moins un artefact d'analyse comparable par ARCH-DIFF."""
    root = Path(folder).expanduser()
    return root.is_dir() and _find_first(root, _COMPARABLE_CANDIDATES) is not None


def _load_json_dict(path: Path | None) -> dict[str, Any] | None:
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _severity_counts(audit_data: Mapping[str, Any]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for f in audit_data.get("findings") or []:
        if isinstance(f, Mapping):
            counts[str(f.get("severity") or "info").lower()] += 1
    return {sev: counts.get(sev, 0) for sev in ("critical", "high", "medium", "low", "info")}


def _diff_audit(base_path: Path | None, curr_path: Path | None) -> dict[str, Any] | None:
    if base_path is None or curr_path is None:
        return None
    cmp = compare_audit_results(base_path, curr_path)
    base_raw = _load_json_dict(base_path) or {}
    curr_raw = _load_json_dict(curr_path) or {}
    base_cat = compute_cat_verdict(e for e in (base_raw.get("compliance_matrix") or []) if isinstance(e, dict))
    curr_cat = compute_cat_verdict(e for e in (curr_raw.get("compliance_matrix") or []) if isinstance(e, dict))
    b_sev = _severity_counts(base_raw)
    c_sev = _severity_counts(curr_raw)
    sev_delta = {k: c_sev[k] - b_sev[k] for k in b_sev}
    return {
        **cmp,
        "cat_verdict": {
            "baseline": base_cat.verdict if base_cat.entries else "NON STATUABLE CAT",
            "current": curr_cat.verdict if curr_cat.entries else "NON STATUABLE CAT",
            "changed": (base_cat.verdict if base_cat.entries else "NON STATUABLE CAT")
            != (curr_cat.verdict if curr_cat.entries else "NON STATUABLE CAT"),
        },
        "severity_counts": {"baseline": b_sev, "current": c_sev, "delta": sev_delta},
    }


def _diff_graph(base_graph: Mapping[str, Any] | None, curr_graph: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if base_graph is None and curr_graph is None:
        return None
    b_nodes_raw = (base_graph or {}).get("nodes") or []
    c_nodes_raw = (curr_graph or {}).get("nodes") or []
    b_edges_raw = (base_graph or {}).get("edges") or []
    c_edges_raw = (curr_graph or {}).get("edges") or []

    b_nodes = {
        (str(n.get("kind") or ""), str(n.get("id") or "")): n
        for n in b_nodes_raw
        if isinstance(n, Mapping) and n.get("id")
    }
    c_nodes = {
        (str(n.get("kind") or ""), str(n.get("id") or "")): n
        for n in c_nodes_raw
        if isinstance(n, Mapping) and n.get("id")
    }

    added_nodes: list[dict[str, Any]] = []
    removed_nodes: list[dict[str, Any]] = []
    modified_nodes: list[dict[str, Any]] = []

    for key in sorted(set(c_nodes) - set(b_nodes)):
        n = c_nodes[key]
        added_nodes.append(
            {
                "id": str(n.get("id") or ""),
                "kind": str(n.get("kind") or ""),
                "label": str(n.get("label") or n.get("id") or ""),
                "qualification": str(n.get("qualification") or ""),
            }
        )
    for key in sorted(set(b_nodes) - set(c_nodes)):
        n = b_nodes[key]
        removed_nodes.append(
            {
                "id": str(n.get("id") or ""),
                "kind": str(n.get("kind") or ""),
                "label": str(n.get("label") or n.get("id") or ""),
                "qualification": str(n.get("qualification") or ""),
            }
        )
    for key in sorted(set(b_nodes) & set(c_nodes)):
        bn, cn = b_nodes[key], c_nodes[key]
        b_lbl, c_lbl = str(bn.get("label") or ""), str(cn.get("label") or "")
        b_qual, c_qual = str(bn.get("qualification") or ""), str(cn.get("qualification") or "")
        if b_lbl != c_lbl or b_qual != c_qual:
            modified_nodes.append(
                {
                    "id": str(cn.get("id") or ""),
                    "kind": str(cn.get("kind") or ""),
                    "baseline_label": b_lbl,
                    "current_label": c_lbl,
                    "baseline_qualification": b_qual,
                    "current_qualification": c_qual,
                }
            )

    def _edge_key(e: Mapping[str, Any]) -> tuple[str, str, str]:
        return (str(e.get("source_id") or ""), str(e.get("target_id") or ""), str(e.get("kind") or ""))

    b_edges = {_edge_key(e): e for e in b_edges_raw if isinstance(e, Mapping) and e.get("source_id") and e.get("target_id")}
    c_edges = {_edge_key(e): e for e in c_edges_raw if isinstance(e, Mapping) and e.get("source_id") and e.get("target_id")}

    added_edges = [
        {"source_id": k[0], "target_id": k[1], "kind": k[2]}
        for k in sorted(set(c_edges) - set(b_edges))
    ]
    removed_edges = [
        {"source_id": k[0], "target_id": k[1], "kind": k[2]}
        for k in sorted(set(b_edges) - set(c_edges))
    ]

    all_kinds = sorted({k[0] for k in b_nodes} | {k[0] for k in c_nodes})
    by_kind: dict[str, dict[str, int]] = {}
    for kind in all_kinds:
        by_kind[kind] = {
            "added": sum(1 for x in added_nodes if x["kind"] == kind),
            "removed": sum(1 for x in removed_nodes if x["kind"] == kind),
            "modified": sum(1 for x in modified_nodes if x["kind"] == kind),
        }

    # Index de labels pour le rendu Mermaid des voisins directs
    node_labels = {
        str(n.get("id") or ""): str(n.get("label") or n.get("id") or "")
        for n in [*b_nodes_raw, *c_nodes_raw]
        if isinstance(n, Mapping) and n.get("id")
    }

    return {
        "baseline_nodes_total": len(b_nodes),
        "current_nodes_total": len(c_nodes),
        "baseline_edges_total": len(b_edges),
        "current_edges_total": len(c_edges),
        "added_nodes": added_nodes,
        "removed_nodes": removed_nodes,
        "modified_nodes": modified_nodes,
        "added_edges": added_edges,
        "removed_edges": removed_edges,
        "nodes_by_kind_delta": by_kind,
        "_node_labels": node_labels,
    }


def _diff_daa_surfaces(base_daa: Mapping[str, Any] | None, curr_daa: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if base_daa is None and curr_daa is None:
        return None

    def _extract(daa: Mapping[str, Any] | None) -> dict[str, dict[str, str]]:
        iface = (daa or {}).get("interfaces") or {}
        endpoints: dict[str, str] = {}
        for e in iface.get("endpoints") or []:
            if isinstance(e, Mapping) and e.get("route"):
                k = f"{str(e.get('method') or 'ANY').upper()} {e.get('route')}"
                endpoints[k] = str(e.get("evidence") or e.get("handler") or "")
        messages: dict[str, str] = {}
        for m in iface.get("messages") or []:
            if isinstance(m, Mapping) and m.get("topic"):
                k = f"{m.get('topic')} ({str(m.get('kind') or 'message').replace('_', ' ')})"
                messages[k] = str(m.get("evidence") or "")
        jobs: dict[str, str] = {}
        for j in iface.get("jobs") or []:
            if isinstance(j, Mapping) and j.get("name"):
                jobs[str(j.get("name"))] = str(j.get("evidence") or "")
        datastores: dict[str, str] = {}
        for d in iface.get("datastores") or []:
            if isinstance(d, Mapping) and d.get("name"):
                datastores[str(d.get("name"))] = str((d.get("evidence_files") or [""])[0] if isinstance(d.get("evidence_files"), list) else "")
        return {"endpoints": endpoints, "messages": messages, "jobs": jobs, "datastores": datastores}

    b_surf = _extract(base_daa)
    c_surf = _extract(curr_daa)

    def _pair_delta(key: str) -> dict[str, list[dict[str, str]]]:
        old_d, new_d = b_surf[key], c_surf[key]
        return {
            "added": [{"name": k, "evidence": new_d[k]} for k in sorted(set(new_d) - set(old_d))],
            "removed": [{"name": k, "evidence": old_d[k]} for k in sorted(set(old_d) - set(new_d))],
        }

    tables_diff: list[dict[str, Any]] = []
    b_dm = (base_daa or {}).get("data_model")
    c_dm = (curr_daa or {}).get("data_model")
    if isinstance(b_dm, Mapping) and isinstance(c_dm, Mapping):
        if b_dm.get("schema_version") == c_dm.get("schema_version") and b_dm.get("schema_version"):
            try:
                from myarchitec.repo_mcp.data_model_diff import compare_models

                dm_cmp = compare_models(dict(b_dm), dict(c_dm))
                for ch in dm_cmp.get("changes") or []:
                    if isinstance(ch, Mapping):
                        tables_diff.append(
                            {
                                "table": str(ch.get("table") or ch.get("name") or ""),
                                "kind": str(ch.get("kind") or ch.get("change") or "modified"),
                                "detail": str(ch.get("detail") or ch.get("summary") or ""),
                            }
                        )
            except Exception:  # noqa: BLE001 — tolérer un modèle partiel sans bloquer le diff global
                pass
        else:
            # Repli léger par nom de table si schema_version absent ou différent
            def _table_names(dm: Mapping[str, Any]) -> set[str]:
                names: set[str] = set()
                for sc in dm.get("schemas") or []:
                    if isinstance(sc, Mapping):
                        for t in sc.get("tables") or []:
                            if isinstance(t, Mapping) and t.get("name"):
                                names.add(str(t["name"]))
                for t in dm.get("tables") or []:
                    if isinstance(t, Mapping) and t.get("name"):
                        names.add(str(t["name"]))
                return names

            bt, ct = _table_names(b_dm), _table_names(c_dm)
            for name in sorted(ct - bt):
                tables_diff.append({"table": name, "kind": "created", "detail": "Nouvelle table"})
            for name in sorted(bt - ct):
                tables_diff.append({"table": name, "kind": "dropped", "detail": "Table supprimée"})

    return {
        "endpoints": _pair_delta("endpoints"),
        "messages": _pair_delta("messages"),
        "jobs": _pair_delta("jobs"),
        "datastores": _pair_delta("datastores"),
        "tables": tables_diff,
    }


def _diff_landscape(base_sl: Mapping[str, Any] | None, curr_sl: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if base_sl is None and curr_sl is None:
        return None

    def _edge_sig(e: Mapping[str, Any]) -> tuple[str, str, str, str]:
        return (
            str(e.get("source") or ""),
            str(e.get("target") or ""),
            str(e.get("kind") or ""),
            str(e.get("detail") or ""),
        )

    b_edges = {_edge_sig(e) for e in (base_sl or {}).get("edges") or [] if isinstance(e, Mapping)}
    c_edges = {_edge_sig(e) for e in (curr_sl or {}).get("edges") or [] if isinstance(e, Mapping)}

    edges_added = [
        {"source": s, "target": t, "kind": k, "detail": d}
        for s, t, k, d in sorted(c_edges - b_edges)
    ]
    edges_removed = [
        {"source": s, "target": t, "kind": k, "detail": d}
        for s, t, k, d in sorted(b_edges - c_edges)
    ]

    b_ds = {str(d.get("datastore") or d.get("name") or "") for d in (base_sl or {}).get("shared_datastores") or [] if isinstance(d, Mapping)} - {""}
    c_ds = {str(d.get("datastore") or d.get("name") or "") for d in (curr_sl or {}).get("shared_datastores") or [] if isinstance(d, Mapping)} - {""}

    # Ontologie polyglotte
    b_onto = (base_sl or {}).get("domain_ontology") or {}
    c_onto = (curr_sl or {}).get("domain_ontology") or {}

    def _concept_map(onto: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
        out: dict[str, Mapping[str, Any]] = {}
        for c in onto.get("canonical_concepts") or []:
            if isinstance(c, Mapping):
                key = str(c.get("canonical_stem") or c.get("canonical_name") or c.get("concept_id") or "").strip().lower()
                if key:
                    out[key] = c
        return out

    b_concepts = _concept_map(b_onto)
    c_concepts = _concept_map(c_onto)

    concepts_added = [
        {
            "concept_id": str(c_concepts[k].get("concept_id") or ""),
            "canonical_name": str(c_concepts[k].get("canonical_name") or k),
            "applications": list(c_concepts[k].get("applications") or []),
            "languages": list(c_concepts[k].get("languages") or []),
            "qualification": str(c_concepts[k].get("qualification") or "INFERRED"),
        }
        for k in sorted(set(c_concepts) - set(b_concepts))
    ]
    concepts_removed = [
        {
            "concept_id": str(b_concepts[k].get("concept_id") or ""),
            "canonical_name": str(b_concepts[k].get("canonical_name") or k),
            "applications": list(b_concepts[k].get("applications") or []),
            "qualification": str(b_concepts[k].get("qualification") or "INFERRED"),
        }
        for k in sorted(set(b_concepts) - set(c_concepts))
    ]
    concepts_qualification_changed: list[dict[str, Any]] = []
    for k in sorted(set(b_concepts) & set(c_concepts)):
        bq = str(b_concepts[k].get("qualification") or "INFERRED")
        cq = str(c_concepts[k].get("qualification") or "INFERRED")
        if bq != cq:
            concepts_qualification_changed.append(
                {
                    "concept_id": str(c_concepts[k].get("concept_id") or ""),
                    "canonical_name": str(c_concepts[k].get("canonical_name") or k),
                    "baseline_qualification": bq,
                    "current_qualification": cq,
                }
            )

    def _drift_map(onto: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
        out: dict[str, Mapping[str, Any]] = {}
        for df in onto.get("drift_findings") or []:
            if isinstance(df, Mapping):
                key = f"{df.get('code', 'SL-CONCEPT-DRIFT')}::{df.get('subject', '')}::{df.get('message', '')}"
                out[key] = df
        return out

    b_drifts = _drift_map(b_onto)
    c_drifts = _drift_map(c_onto)

    drifts_new = [dict(c_drifts[k]) for k in sorted(set(c_drifts) - set(b_drifts))]
    drifts_resolved = [dict(b_drifts[k]) for k in sorted(set(b_drifts) - set(c_drifts))]

    return {
        "edges_added": edges_added,
        "edges_removed": edges_removed,
        "shared_datastores_added": sorted(c_ds - b_ds),
        "shared_datastores_removed": sorted(b_ds - c_ds),
        "ontology_diff": {
            "concepts_added": concepts_added,
            "concepts_removed": concepts_removed,
            "concepts_qualification_changed": concepts_qualification_changed,
            "drifts_new": drifts_new,
            "drifts_resolved": drifts_resolved,
        },
    }


def _mmd_id(raw: str) -> str:
    cleaned = _SAFE_ID_RE.sub("_", raw).strip("_")
    return f"N_{cleaned}" if cleaned else "N_unknown"


def _mmd_label(raw: str) -> str:
    return raw.replace('"', "'").replace("\n", " ").strip()[:64]


def render_arch_diff_mermaid(diff: Mapping[str, Any], *, max_nodes: int = 40) -> str:
    """Génère un schéma Mermaid `flowchart LR` coloré par statut de changement (vert/rouge/orange)."""
    lines = [
        "flowchart LR",
        "    classDef added fill:#DCFCE7,stroke:#16A34A,color:#14532D,stroke-width:2px",
        "    classDef removed fill:#FEE2E2,stroke:#DC2626,color:#7F1D1D,stroke-width:2px,stroke-dasharray:5 5",
        "    classDef changed fill:#FEF3C7,stroke:#D97706,color:#78350F,stroke-width:2px",
        "    classDef unchanged fill:#F1F5F9,stroke:#64748B,color:#0F172A",
    ]
    node_status: dict[str, tuple[str, str]] = {}  # id -> (label, status)
    edges_to_draw: list[tuple[str, str, str, str]] = []  # (src, dst, label, arrow)

    graph_diff = diff.get("graph_diff")
    if isinstance(graph_diff, Mapping) and (
        graph_diff.get("added_nodes")
        or graph_diff.get("removed_nodes")
        or graph_diff.get("modified_nodes")
        or graph_diff.get("added_edges")
        or graph_diff.get("removed_edges")
    ):
        labels_idx = graph_diff.get("_node_labels") or {}
        for n in graph_diff.get("added_nodes") or []:
            node_status[n["id"]] = (f"+ {n['label']}", "added")
        for n in graph_diff.get("removed_nodes") or []:
            node_status[n["id"]] = (f"- {n['label']}", "removed")
        for n in graph_diff.get("modified_nodes") or []:
            node_status[n["id"]] = (f"~ {n['current_label'] or n['id']}", "changed")

        for e in graph_diff.get("added_edges") or []:
            s, t = e["source_id"], e["target_id"]
            node_status.setdefault(s, (str(labels_idx.get(s, s)), "unchanged"))
            node_status.setdefault(t, (str(labels_idx.get(t, t)), "unchanged"))
            edges_to_draw.append((s, t, f"+ {e['kind']}", "-->"))
        for e in graph_diff.get("removed_edges") or []:
            s, t = e["source_id"], e["target_id"]
            node_status.setdefault(s, (str(labels_idx.get(s, s)), "unchanged"))
            node_status.setdefault(t, (str(labels_idx.get(t, t)), "unchanged"))
            edges_to_draw.append((s, t, f"- {e['kind']}", "-.->"))
    else:
        # Repli sur surfaces DAA et paysage système si aucun graphe AKM v2 n'est présent
        surfaces = diff.get("surfaces_diff") or {}
        if isinstance(surfaces, Mapping):
            root_id = "app_root"
            has_surf_changes = False
            for cat, prefix in (("endpoints", "API"), ("messages", "Topic"), ("datastores", "DB"), ("jobs", "Job")):
                part = surfaces.get(cat) or {}
                for item in part.get("added") or []:
                    nid = f"{cat}_add_{item['name']}"
                    node_status[nid] = (f"+ [{prefix}] {item['name']}", "added")
                    edges_to_draw.append((root_id, nid, "ajout", "-->"))
                    has_surf_changes = True
                for item in part.get("removed") or []:
                    nid = f"{cat}_rem_{item['name']}"
                    node_status[nid] = (f"- [{prefix}] {item['name']}", "removed")
                    edges_to_draw.append((root_id, nid, "retrait", "-.->"))
                    has_surf_changes = True
            for tbl in surfaces.get("tables") or []:
                st = "added" if tbl.get("kind") == "created" else ("removed" if tbl.get("kind") == "dropped" else "changed")
                sig = "+" if st == "added" else ("-" if st == "removed" else "~")
                nid = f"tbl_{tbl.get('table')}"
                node_status[nid] = (f"{sig} [SQL] {tbl.get('table')}", st)
                edges_to_draw.append((root_id, nid, str(tbl.get("kind") or "modifié"), "-->" if st != "removed" else "-.->"))
                has_surf_changes = True
            if has_surf_changes:
                node_status[root_id] = ("Application", "unchanged")

        landscape = diff.get("landscape_diff") or {}
        if isinstance(landscape, Mapping):
            for e in landscape.get("edges_added") or []:
                s, t = e["source"], e["target"]
                node_status.setdefault(s, (s, "unchanged"))
                node_status.setdefault(t, (t, "unchanged"))
                edges_to_draw.append((s, t, f"+ {e['kind']}", "-->"))
            for e in landscape.get("edges_removed") or []:
                s, t = e["source"], e["target"]
                node_status.setdefault(s, (s, "unchanged"))
                node_status.setdefault(t, (t, "unchanged"))
                edges_to_draw.append((s, t, f"- {e['kind']}", "-.->"))
            onto = landscape.get("ontology_diff") or {}
            for c in onto.get("concepts_added") or []:
                nid = f"concept_{c['canonical_name']}"
                node_status[nid] = (f"+ [Concept] {c['canonical_name']}", "added")
            for df in onto.get("drifts_new") or []:
                nid = f"drift_{df.get('subject', 'concept')}"
                node_status[nid] = (f"! [Dérive] {df.get('subject', '')}", "changed")

    if not node_status:
        lines.append('    NO_DELTA["Aucun écart structurel détecté entre les deux analyses"]:::unchanged')
        return "\n".join(lines) + "\n"

    # Priorité aux nœuds modifiés/ajoutés/supprimés avant les nœuds de contexte
    priority = {"added": 0, "removed": 1, "changed": 2, "unchanged": 3}
    ordered_ids = sorted(node_status, key=lambda k: (priority.get(node_status[k][1], 9), k))
    kept_ids = set(ordered_ids[: max(1, max_nodes)])
    truncated = len(ordered_ids) - len(kept_ids)

    id_map = {orig: _mmd_id(f"{idx}_{orig[:24]}") for idx, orig in enumerate(ordered_ids) if orig in kept_ids}
    for orig in ordered_ids:
        if orig not in kept_ids:
            continue
        lbl, status = node_status[orig]
        lines.append(f'    {id_map[orig]}["{_mmd_label(lbl)}"]:::{status}')

    seen_e: set[tuple[str, str, str, str]] = set()
    for s, t, lbl, arrow in edges_to_draw:
        if s in kept_ids and t in kept_ids:
            ekey = (s, t, lbl, arrow)
            if ekey not in seen_e:
                seen_e.add(ekey)
                lines.append(f'    {id_map[s]} {arrow}|"{_mmd_label(lbl)}"| {id_map[t]}')

    if truncated > 0:
        lines.append(f'    TRUNC["... +{truncated} autre(s) élément(s) (voir arch-diff.json)"]:::unchanged')

    return "\n".join(lines) + "\n"


def render_arch_diff_markdown(diff: Mapping[str, Any]) -> str:
    """Rend un rapport Markdown pédagogique et exécutif du diff d'architecture."""
    s = diff.get("summary") or {}
    lines = [
        "# Diff d'architecture (ARCH-DIFF)",
        "",
        f"- **Baseline :** `{diff.get('baseline_dir')}`",
        f"- **Courant :** `{diff.get('current_dir')}`",
        f"- **Généré le :** {diff.get('generated_at', '')[:19]}",
        "",
        "## 1. Synthèse exécutive",
        "",
        "| Indicateur | Valeur |",
        "|---|---|",
    ]
    if s.get("baseline_cat_verdict") or s.get("current_cat_verdict"):
        lines.append(f"| Verdict CAT | {s.get('baseline_cat_verdict') or '—'} → **{s.get('current_cat_verdict') or '—'}** |")
    if s.get("score_delta") is not None:
        sign = "+" if float(s["score_delta"]) > 0 else ""
        lines.append(f"| Delta score de maturité | **{sign}{s['score_delta']} pts** |")
    lines.extend(
        [
            f"| Constats (nouveaux / résolus) | +{s.get('findings_new', 0)} / -{s.get('findings_resolved', 0)} |",
            f"| Graphe AKM v2 — nœuds (ajoutés / supprimés / modifiés) | +{s.get('nodes_added', 0)} / -{s.get('nodes_removed', 0)} / ~{s.get('nodes_modified', 0)} |",
            f"| Graphe AKM v2 — liens (ajoutés / supprimés) | +{s.get('edges_added', 0)} / -{s.get('edges_removed', 0)} |",
            f"| Endpoints API (ajoutés / supprimés) | +{s.get('endpoints_added', 0)} / -{s.get('endpoints_removed', 0)} |",
            f"| Topics / messages (ajoutés / supprimés) | +{s.get('topics_added', 0)} / -{s.get('topics_removed', 0)} |",
            f"| Tables SQL modifiées | {s.get('tables_changed', 0)} |",
            f"| Ontologie — concepts ajoutés / dérives nouvelles / résolues | +{s.get('concepts_added', 0)} / +{s.get('concept_drifts_new', 0)} / -{s.get('concept_drifts_resolved', 0)} |",
            "",
        ]
    )

    sec = 1
    audit = diff.get("audit_diff")
    if isinstance(audit, Mapping):
        fd = audit.get("findings_diff") or {}
        rd = audit.get("requirements_diff") or {}
        if fd.get("new") or fd.get("resolved") or rd.get("regressed") or rd.get("improved"):
            sec += 1
            lines.extend([f"## {sec}. Évolution de l'audit & conformité", ""])
            if fd.get("new"):
                lines.append("### Nouveaux constats")
                lines.append("")
                for f in fd["new"][:20]:
                    lines.append(f"- **[{f.get('severity')}]** `{f.get('finding_id')}` — {f.get('title')}")
                lines.append("")
            if fd.get("resolved"):
                lines.append("### Constats résolus")
                lines.append("")
                for f in fd["resolved"][:20]:
                    lines.append(f"- ~~`{f.get('finding_id')}`~~ ({f.get('severity')}) — {f.get('title')}")
                lines.append("")
            if rd.get("regressed"):
                lines.append("### Exigences régressées")
                lines.append("")
                for r in rd["regressed"][:20]:
                    lines.append(f"- `{r.get('req_id')}` : `{r.get('baseline_status')}` → **`{r.get('current_status')}`**")
                lines.append("")
            if rd.get("improved"):
                lines.append("### Exigences améliorées")
                lines.append("")
                for r in rd["improved"][:20]:
                    lines.append(f"- `{r.get('req_id')}` : `{r.get('baseline_status')}` → **{r.get('current_status')}**")
                lines.append("")

    surf = diff.get("surfaces_diff")
    if isinstance(surf, Mapping):
        has_s = any(
            (surf.get(k) or {}).get("added") or (surf.get(k) or {}).get("removed")
            for k in ("endpoints", "messages", "jobs", "datastores")
        ) or bool(surf.get("tables"))
        if has_s:
            sec += 1
            lines.extend([f"## {sec}. Surfaces applicatives (API, Messagerie, Bases & SQL)", ""])
            for key, title in (
                ("endpoints", "Endpoints HTTP / gRPC"),
                ("messages", "Topics & messages"),
                ("datastores", "Bases & datastores"),
                ("jobs", "Traitements planifiés"),
            ):
                part = surf.get(key) or {}
                if part.get("added") or part.get("removed"):
                    lines.append(f"### {title}")
                    lines.append("")
                    for item in part.get("added") or []:
                        lines.append(f"- **+ Ajouté :** `{item['name']}`")
                    for item in part.get("removed") or []:
                        lines.append(f"- **- Supprimé :** `{item['name']}`")
                    lines.append("")
            if surf.get("tables"):
                lines.append("### Tables SQL")
                lines.append("")
                for t in surf["tables"][:25]:
                    lines.append(f"- `{t.get('table')}` ({t.get('kind')}) : {t.get('detail') or 'modifiée'}")
                lines.append("")

    land = diff.get("landscape_diff")
    if isinstance(land, Mapping):
        onto = land.get("ontology_diff") or {}
        if (
            land.get("edges_added")
            or land.get("edges_removed")
            or onto.get("concepts_added")
            or onto.get("drifts_new")
            or onto.get("drifts_resolved")
        ):
            sec += 1
            lines.extend([f"## {sec}. Paysage inter-dépôts & Ontologie polyglotte", ""])
            for c in onto.get("concepts_added") or []:
                lines.append(
                    f"- **+ Concept canonique :** `{c.get('canonical_name')}` ({', '.join(c.get('applications') or [])})"
                )
            for df in onto.get("drifts_new") or []:
                lines.append(f"- **! Nouvelle dérive (`{df.get('code', 'SL-CONCEPT-DRIFT')}`) :** {df.get('message')}")
            for df in onto.get("drifts_resolved") or []:
                lines.append(f"- **✓ Dérive résolue :** {df.get('subject')}")
            lines.append("")

    mmd = str(diff.get("mermaid") or render_arch_diff_mermaid(diff)).strip()
    sec += 1
    lines.extend([f"## {sec}. Schéma de diff visuel", "", "```mermaid", mmd, "```", ""])
    return redact_text("\n".join(lines), code_context=True).text


def render_arch_diff_html(diff: Mapping[str, Any]) -> str:
    """Rend une page HTML autonome du diff d'architecture (réutilise le thème DEX/blocks_page)."""
    from myarchitec.dex.html import blocks_html, blocks_page

    md = str(diff.get("markdown") or render_arch_diff_markdown(diff))
    body, toc = blocks_html(md)
    s = diff.get("summary") or {}
    subtitle = (
        f"Constats +{s.get('findings_new', 0)}/-{s.get('findings_resolved', 0)} · "
        f"Graphe +{s.get('nodes_added', 0)}/-{s.get('nodes_removed', 0)} nœuds · "
        f"API +{s.get('endpoints_added', 0)}/-{s.get('endpoints_removed', 0)}"
    )
    page = blocks_page(
        "Diff d'architecture",
        f"{Path(str(diff.get('baseline_dir') or 'baseline')).name} → {Path(str(diff.get('current_dir') or 'current')).name}",
        subtitle,
        body,
        toc,
    )
    if leak := html_secret_error(page, "arch-diff.html"):
        raise AuditError(ErrorCode.SECRET_EXPOSURE_BLOCKED, leak)
    return page


def compare_architecture_runs(
    baseline_dir: str | Path,
    current_dir: str | Path,
    *,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Compare deux dossiers d'analyse (audit, graphe AKM v2, DAA, paysage système & ontologie)."""
    base_root = Path(baseline_dir).expanduser().resolve()
    curr_root = Path(current_dir).expanduser().resolve()
    if not base_root.is_dir():
        raise AuditError(ErrorCode.VALIDATION_FAILED, f"Dossier baseline introuvable : '{base_root}'.")
    if not curr_root.is_dir():
        raise AuditError(ErrorCode.VALIDATION_FAILED, f"Dossier courant introuvable : '{curr_root}'.")

    b_audit = _find_first(base_root, ("audit-results.json",))
    c_audit = _find_first(curr_root, ("audit-results.json",))
    b_graph = _load_json_dict(_find_first(base_root, ("myarchitec-graph.json", "work/myarchitec-graph.json")))
    c_graph = _load_json_dict(_find_first(curr_root, ("myarchitec-graph.json", "work/myarchitec-graph.json")))
    b_daa = _load_json_dict(_find_first(base_root, ("daa/daa-knowledge.json", "daa-knowledge.json")))
    c_daa = _load_json_dict(_find_first(curr_root, ("daa/daa-knowledge.json", "daa-knowledge.json")))
    b_sl = _load_json_dict(_find_first(base_root, ("system-landscape.json",)))
    c_sl = _load_json_dict(_find_first(curr_root, ("system-landscape.json",)))

    has_any = any(x is not None for x in (b_audit, c_audit, b_graph, c_graph, b_daa, c_daa, b_sl, c_sl))
    if not has_any:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            "Aucun artefact comparable trouvé (attendu : audit-results.json, myarchitec-graph.json, "
            "daa-knowledge.json ou system-landscape.json).",
        )

    audit_diff = _diff_audit(b_audit, c_audit)
    graph_diff = _diff_graph(b_graph, c_graph)
    surfaces_diff = _diff_daa_surfaces(b_daa, c_daa)
    landscape_diff = _diff_landscape(b_sl, c_sl)

    onto_diff = (landscape_diff or {}).get("ontology_diff") or {}
    summary: dict[str, Any] = {
        "score_delta": (audit_diff or {}).get("maturity_delta", {}).get("score_delta") if audit_diff else None,
        "baseline_cat_verdict": (audit_diff or {}).get("cat_verdict", {}).get("baseline") if audit_diff else None,
        "current_cat_verdict": (audit_diff or {}).get("cat_verdict", {}).get("current") if audit_diff else None,
        "findings_new": len(((audit_diff or {}).get("findings_diff") or {}).get("new") or []),
        "findings_resolved": len(((audit_diff or {}).get("findings_diff") or {}).get("resolved") or []),
        "requirements_regressed": len(((audit_diff or {}).get("requirements_diff") or {}).get("regressed") or []),
        "requirements_improved": len(((audit_diff or {}).get("requirements_diff") or {}).get("improved") or []),
        "nodes_added": len((graph_diff or {}).get("added_nodes") or []),
        "nodes_removed": len((graph_diff or {}).get("removed_nodes") or []),
        "nodes_modified": len((graph_diff or {}).get("modified_nodes") or []),
        "edges_added": len((graph_diff or {}).get("added_edges") or []) + len((landscape_diff or {}).get("edges_added") or []),
        "edges_removed": len((graph_diff or {}).get("removed_edges") or []) + len((landscape_diff or {}).get("edges_removed") or []),
        "endpoints_added": len(((surfaces_diff or {}).get("endpoints") or {}).get("added") or []),
        "endpoints_removed": len(((surfaces_diff or {}).get("endpoints") or {}).get("removed") or []),
        "topics_added": len(((surfaces_diff or {}).get("messages") or {}).get("added") or []),
        "topics_removed": len(((surfaces_diff or {}).get("messages") or {}).get("removed") or []),
        "tables_changed": len((surfaces_diff or {}).get("tables") or []),
        "concepts_added": len(onto_diff.get("concepts_added") or []),
        "concepts_removed": len(onto_diff.get("concepts_removed") or []),
        "concept_drifts_new": len(onto_diff.get("drifts_new") or []),
        "concept_drifts_resolved": len(onto_diff.get("drifts_resolved") or []),
    }
    summary["has_changes"] = any(
        bool(summary[k])
        for k in (
            "findings_new",
            "findings_resolved",
            "requirements_regressed",
            "requirements_improved",
            "nodes_added",
            "nodes_removed",
            "nodes_modified",
            "edges_added",
            "edges_removed",
            "endpoints_added",
            "endpoints_removed",
            "topics_added",
            "topics_removed",
            "tables_changed",
            "concepts_added",
            "concepts_removed",
            "concept_drifts_new",
            "concept_drifts_resolved",
        )
    ) or (summary["score_delta"] not in (None, 0, 0.0))

    result: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "baseline_dir": str(base_root),
        "current_dir": str(curr_root),
        "sources_compared": {
            "audit": audit_diff is not None,
            "graph": graph_diff is not None,
            "daa": surfaces_diff is not None,
            "system_landscape": landscape_diff is not None,
        },
        "summary": summary,
        "audit_diff": audit_diff,
        "graph_diff": graph_diff,
        "surfaces_diff": surfaces_diff,
        "landscape_diff": landscape_diff,
    }
    result["mermaid"] = render_arch_diff_mermaid(result)
    # Retirer l'index interne _node_labels avant sérialisation publique
    if isinstance(result.get("graph_diff"), dict):
        result["graph_diff"].pop("_node_labels", None)
    result["markdown"] = render_arch_diff_markdown(result)

    if output_dir is not None:
        out = Path(output_dir).expanduser().resolve()
        out.mkdir(parents=True, exist_ok=True)
        # Vérification anti-fuite AVANT rédaction des fichiers
        raw_json = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
        if leaked := contains_unredacted_secret(raw_json):
            raise AuditError(
                ErrorCode.SECRET_EXPOSURE_BLOCKED,
                f"Secret non masqué détecté dans arch-diff : {', '.join(leaked)}.",
            )
        html_page = render_arch_diff_html(result)
        files = {
            "json": out / "arch-diff.json",
            "md": out / "arch-diff.md",
            "mmd": out / "arch-diff.mmd",
            "html": out / "arch-diff.html",
        }
        files["json"].write_text(raw_json, encoding="utf-8")
        files["md"].write_text(result["markdown"], encoding="utf-8")
        files["mmd"].write_text(result["mermaid"], encoding="utf-8")
        files["html"].write_text(html_page, encoding="utf-8")
        result["output_files"] = {k: str(v) for k, v in files.items()}

    return result


__all__ = [
    "SCHEMA_VERSION",
    "compare_architecture_runs",
    "has_comparable_artifacts",
    "render_arch_diff_html",
    "render_arch_diff_markdown",
    "render_arch_diff_mermaid",
]
