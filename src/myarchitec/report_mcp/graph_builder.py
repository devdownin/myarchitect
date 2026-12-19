"""Constructeur du Graphe de Connaissances Unifié AKM v2 (`myarchitec-graph.json`) et migration de dossiers."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.graph_models import (
    GRAPH_SCHEMA_VERSION,
    GraphEdge,
    GraphEdgeKind,
    GraphNode,
    GraphNodeKind,
    GraphSourceArtifact,
    GraphStats,
    SpecSourceAnchor,
    UnifiedArchitectureGraph,
)
from myarchitec.common.models import Confidence, HumanReview, InfoLevel
from myarchitec.common.redaction import contains_unredacted_secret, redact_text
from myarchitec.dat.models import FactQualification

from .spec_registry import build_spec_registry_from_draft, load_spec_registry

_ID_SLUG_RE = re.compile(r"[^a-z0-9._-]+")


def _norm_id(raw: str) -> str:
    cleaned = _ID_SLUG_RE.sub("-", str(raw or "").strip().lower()).strip("-")
    return cleaned or "unknown"


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _resolve_optional(explicit: str | Path | None, candidates: list[Path]) -> Path | None:
    if explicit is not None:
        p = Path(explicit).expanduser().resolve()
        if not p.is_file():
            raise AuditError(
                ErrorCode.VALIDATION_FAILED,
                f"Artefact source introuvable: '{p}'.",
                {"path": str(p)},
            )
        return p
    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    return None


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Fichier JSON invalide '{path}': {exc}",
            {"path": str(path)},
        ) from exc


def build_unified_graph(
    output_dir: str | Path,
    *,
    audit_results_path: str | Path | None = None,
    dat_knowledge_path: str | Path | None = None,
    spec_registry_path: str | Path | None = None,
    spec_traceability_path: str | Path | None = None,
    evidence_index_path: str | Path | None = None,
    output_path: str | Path | None = None,
    write_file: bool = True,
    return_graph: bool = False,
) -> dict[str, Any]:
    """Agrège en lecture seule Audit, Auto-DAT, Spécifications et Preuves en `myarchitec-graph.json` (AKM v2)."""
    root = Path(output_dir).expanduser().resolve()
    if not root.is_dir():
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Répertoire de dossier introuvable: '{root}'.",
            {"output_dir": str(root)},
        )

    audit_file = _resolve_optional(
        audit_results_path,
        [root / "audit-results.json"],
    )
    dat_file = _resolve_optional(
        dat_knowledge_path,
        [root / "dat-knowledge.json", root / "dat" / "dat-knowledge.json"],
    )
    spec_reg_file = _resolve_optional(
        spec_registry_path,
        [root / "spec-registry.json", root / "specs" / "spec-registry.json"],
    )
    spec_trace_file = _resolve_optional(
        spec_traceability_path,
        [root / "spec-traceability.json", root / "specs" / "spec-traceability.json"],
    )
    evidence_file = _resolve_optional(
        evidence_index_path,
        [root / "evidence" / "evidence-index.json"],
    )

    if not any([audit_file, dat_file, spec_reg_file, spec_trace_file, evidence_file]):
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Aucun artefact MyArchitec trouvé dans '{root}' (audit-results.json, dat-knowledge.json, spec-registry.json ou spec-traceability.json).",
            {"output_dir": str(root)},
        )

    audit_data = _load_json(audit_file) if audit_file else None
    dat_data = _load_json(dat_file) if dat_file else None
    spec_reg = load_spec_registry(spec_reg_file) if spec_reg_file else None
    spec_trace_data = _load_json(spec_trace_file) if spec_trace_file else None
    evidence_list = _load_json(evidence_file) if evidence_file else None

    source_artifacts: list[GraphSourceArtifact] = []
    if audit_file and isinstance(audit_data, dict):
        source_artifacts.append(
            GraphSourceArtifact(
                kind="audit_results",
                path=str(audit_file),
                schema_version=str(audit_data.get("schema_version") or "1.2"),
                sha256=_sha256_file(audit_file),
            )
        )
    if dat_file and isinstance(dat_data, dict):
        source_artifacts.append(
            GraphSourceArtifact(
                kind="dat_knowledge",
                path=str(dat_file),
                schema_version=str(dat_data.get("schema_version") or "1.0.0"),
                sha256=_sha256_file(dat_file),
            )
        )
    if spec_reg_file and spec_reg is not None:
        source_artifacts.append(
            GraphSourceArtifact(
                kind="spec_registry",
                path=str(spec_reg_file),
                schema_version=spec_reg.schema_version,
                sha256=_sha256_file(spec_reg_file),
            )
        )
    if spec_trace_file and isinstance(spec_trace_data, dict):
        source_artifacts.append(
            GraphSourceArtifact(
                kind="spec_traceability",
                path=str(spec_trace_file),
                schema_version=str(spec_trace_data.get("schema_version") or "1.0"),
                sha256=_sha256_file(spec_trace_file),
            )
        )
    if evidence_file:
        source_artifacts.append(
            GraphSourceArtifact(
                kind="evidence_index",
                path=str(evidence_file),
                schema_version="1.2",
                sha256=_sha256_file(evidence_file),
            )
        )

    # Métadonnées projet résolues
    audit_meta = audit_data.get("metadata", {}) if isinstance(audit_data, dict) else {}
    dat_git = (dat_data.get("generation_metadata", {}) or {}).get("git", {}) if isinstance(dat_data, dict) else {}
    project_name = (
        str(audit_meta.get("project") or "")
        or (spec_reg.project_name if spec_reg else "")
        or str((dat_data or {}).get("component_name") or "")
        or root.name
    )
    project_slug = (
        str(audit_meta.get("project_slug") or "")
        or (spec_reg.project_slug if spec_reg else "")
        or _norm_id(str((dat_data or {}).get("component_id") or project_name))
    )
    repository = (
        str(audit_meta.get("repository") or "").strip()
        or str(dat_git.get("repository_url") or "").strip()
        or None
    )
    branch = (
        str(audit_meta.get("branch") or "").strip()
        or str(dat_git.get("branch") or "").strip()
        or None
    )
    commit = (
        str(audit_meta.get("commit") or "").strip()
        or (spec_reg.commit if spec_reg else "")
        or str(dat_git.get("commit_sha") or "").strip()
        or None
    )

    nodes: dict[str, GraphNode] = {}
    edges_seen: set[tuple[str, str, str]] = set()
    edges: list[GraphEdge] = []
    warnings: list[str] = []

    def add_node(node: GraphNode, *, overwrite: bool = False) -> None:
        if node.id not in nodes or overwrite:
            nodes[node.id] = node

    def add_edge(
        source_id: str,
        target_id: str,
        kind: GraphEdgeKind,
        *,
        qualification: FactQualification = FactQualification.OBSERVED,
        evidence_refs: list[str] | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> None:
        if source_id not in nodes or target_id not in nodes:
            return
        key = (source_id, target_id, kind.value)
        if key in edges_seen:
            return
        edges_seen.add(key)
        edges.append(
            GraphEdge(
                source_id=source_id,
                target_id=target_id,
                kind=kind,
                qualification=qualification,
                evidence_refs=list(evidence_refs or []),
                attributes=dict(attributes or {}),
            )
        )

    def ensure_component(raw_name: str, *, qual: FactQualification = FactQualification.OBSERVED, attrs: dict[str, Any] | None = None) -> str:
        cid = f"comp:{_norm_id(raw_name)}"
        add_node(
            GraphNode(
                id=cid,
                kind=GraphNodeKind.COMPONENT,
                label=raw_name.strip() or cid,
                external_id=raw_name.strip() or None,
                qualification=qual,
                attributes=dict(attrs or {}),
            )
        )
        add_edge(app_id, cid, GraphEdgeKind.CONTAINS, qualification=qual)
        return cid

    # 1. Nœud Application racine
    app_id = f"app:{_norm_id(project_slug)}"
    add_node(
        GraphNode(
            id=app_id,
            kind=GraphNodeKind.APPLICATION,
            label=project_name,
            external_id=project_slug,
            qualification=FactQualification.OBSERVED,
            attributes={
                "repository": repository,
                "branch": branch,
                "commit": commit,
            },
        )
    )

    # 2. Preuves (evidence-index.json)
    if isinstance(evidence_list, list):
        for ev in evidence_list:
            if not isinstance(ev, dict) or not ev.get("evidence_id"):
                continue
            ev_id_raw = str(ev["evidence_id"])
            ev_node_id = f"ev:{ev_id_raw}"
            anchors: list[SpecSourceAnchor] = []
            if ev.get("path"):
                s_line = max(1, int(ev.get("start_line") or 1))
                e_line = max(s_line, int(ev.get("end_line") or s_line))
                anchors.append(
                    SpecSourceAnchor(
                        file=str(ev["path"]).replace("\\", "/"),
                        symbol=str(ev.get("symbol") or "").strip() or None,
                        start_line=s_line,
                        end_line=e_line,
                        commit=commit,
                    )
                )
            add_node(
                GraphNode(
                    id=ev_node_id,
                    kind=GraphNodeKind.EVIDENCE,
                    label=str(ev.get("path") or ev.get("tool_name") or ev_id_raw),
                    external_id=ev_id_raw,
                    qualification=FactQualification.OBSERVED,
                    confidence=Confidence(ev["confidence"]) if ev.get("confidence") in ("high", "medium", "low") else Confidence.HIGH,
                    sources=anchors,
                    attributes={
                        "evidence_type": ev.get("type"),
                        "tool_name": ev.get("tool_name"),
                    },
                )
            )

    # 3. Auto-DAT (`dat-knowledge.json`)
    dat_primary_comp_id: str | None = None
    if isinstance(dat_data, dict):
        comp_raw = str(dat_data.get("component_id") or dat_data.get("component_name") or project_slug)
        id_qual_str = str(dat_data.get("identity_qualification") or "OBSERVED")
        id_qual = FactQualification(id_qual_str) if id_qual_str in FactQualification._value2member_map_ else FactQualification.OBSERVED
        dat_primary_comp_id = ensure_component(
            comp_raw,
            qual=id_qual,
            attrs={
                "system": dat_data.get("system"),
                "owner": dat_data.get("owner"),
                "source": "dat",
            },
        )
        for cont in dat_data.get("containers") or []:
            if not isinstance(cont, dict) or not cont.get("name"):
                continue
            q_str = str(cont.get("qualification") or "INFERRED")
            q_val = FactQualification(q_str) if q_str in FactQualification._value2member_map_ else FactQualification.INFERRED
            c_id = ensure_component(
                str(cont["name"]),
                qual=q_val,
                attrs={
                    "kind": cont.get("kind"),
                    "technology": cont.get("technology"),
                    "responsibility": cont.get("responsibility"),
                },
            )
            for dep in cont.get("dependencies") or []:
                dep_id = ensure_component(str(dep), qual=FactQualification.INFERRED)
                add_edge(c_id, dep_id, GraphEdgeKind.DEPENDS_ON, qualification=q_val)

        for adr_bucket, default_status in (("adrs_validated", "VALIDATED"), ("adrs_proposed", "PROPOSED_TO_CONFIRM")):
            for adr in dat_data.get(adr_bucket) or []:
                if not isinstance(adr, dict) or not adr.get("adr_id"):
                    continue
                adr_raw = str(adr["adr_id"])
                adr_node_id = f"adr:{adr_raw}"
                q_str = str(adr.get("qualification") or ("DECLARED" if default_status == "VALIDATED" else "INFERRED"))
                q_val = FactQualification(q_str) if q_str in FactQualification._value2member_map_ else FactQualification.DECLARED
                add_node(
                    GraphNode(
                        id=adr_node_id,
                        kind=GraphNodeKind.ADR,
                        label=str(adr.get("title") or adr_raw),
                        external_id=adr_raw,
                        qualification=q_val,
                        status=str(adr.get("status") or default_status),
                        attributes={
                            "decision": adr.get("decision"),
                            "rationale": adr.get("rationale"),
                            "source_ref": adr.get("source_ref"),
                            "linked_components": list(adr.get("linked_components") or []),
                            "linked_requirements": list(adr.get("linked_requirements") or []),
                            "linked_findings": list(adr.get("linked_findings") or []),
                        },
                    )
                )
                add_edge(dat_primary_comp_id or app_id, adr_node_id, GraphEdgeKind.DECIDED_BY, qualification=q_val)
                for lcomp in adr.get("linked_components") or []:
                    lc_id = ensure_component(str(lcomp), qual=q_val)
                    add_edge(lc_id, adr_node_id, GraphEdgeKind.DECIDED_BY, qualification=q_val)

    # 4. Spécifications (`spec-registry.json`, ou fallback lecture seule depuis `spec-data.draft.json` / `spec-traceability.json`)
    if spec_reg is None and spec_trace_file is not None:
        draft_candidate = spec_trace_file.parent / "work" / "spec-data.draft.json"
        if draft_candidate.is_file():
            draft_data = _load_json(draft_candidate)
            if isinstance(draft_data, dict):
                spec_reg, _ = build_spec_registry_from_draft(draft_data, project_slug=project_slug)
                warnings.append(
                    "spec-registry.json absent : registre reconstruit en lecture seule depuis work/spec-data.draft.json."
                )

    if spec_reg is not None:
        for item in spec_reg.items:
            sp_node_id = f"spec:{item.id}"
            add_node(
                GraphNode(
                    id=sp_node_id,
                    kind=GraphNodeKind.SPEC_ITEM,
                    label=item.title,
                    external_id=item.id,
                    fingerprint=item.fingerprint,
                    qualification=item.qualification,
                    confidence=item.confidence,
                    status=item.human_review.status.value,
                    human_review=item.human_review,
                    sources=list(item.sources),
                    attributes={
                        "spec_type": item.type.value,
                        "domain": item.domain,
                        "values": item.values,
                        "limits": list(item.limits),
                        "last_verified_commit": item.last_verified_commit,
                        "extraction_method": item.extraction.method.value,
                    },
                )
            )
            add_edge(app_id, sp_node_id, GraphEdgeKind.CONTAINS, qualification=item.qualification)
            for comp_name in item.linked_components:
                cid = ensure_component(comp_name, qual=item.qualification)
                add_edge(cid, sp_node_id, GraphEdgeKind.IMPLEMENTS, qualification=item.qualification)
        # Liens secondaires inter-specs (UC/RG -> FEAT)
        for item in spec_reg.items:
            sp_node_id = f"spec:{item.id}"
            for feat_id in item.linked_features:
                target_feat = f"spec:{feat_id}"
                if target_feat in nodes:
                    add_edge(sp_node_id, target_feat, GraphEdgeKind.DERIVED_FROM, qualification=item.qualification)
    elif isinstance(spec_trace_data, dict):
        for prefix, ids in (spec_trace_data.get("spec_ids") or {}).items():
            for sid in ids or []:
                sp_node_id = f"spec:{sid}"
                add_node(
                    GraphNode(
                        id=sp_node_id,
                        kind=GraphNodeKind.SPEC_ITEM,
                        label=str(sid),
                        external_id=str(sid),
                        qualification=FactQualification.OBSERVED,
                        attributes={"spec_prefix": prefix, "migrated_from": "spec-traceability.json"},
                    )
                )
                add_edge(app_id, sp_node_id, GraphEdgeKind.CONTAINS)

    # 5. Audit d'architecture (`audit-results.json`)
    if isinstance(audit_data, dict):
        inventory = audit_data.get("inventory") or {}
        for mod in inventory.get("modules") or []:
            if isinstance(mod, dict) and mod.get("name"):
                ensure_component(str(mod["name"]), qual=FactQualification.OBSERVED, attrs={"source": "audit_inventory"})

        for entry in audit_data.get("compliance_matrix") or []:
            if not isinstance(entry, dict) or not entry.get("req_id"):
                continue
            rid = str(entry["req_id"])
            req_node_id = f"req:{rid}"
            hr = HumanReview.model_validate(entry["human_review"]) if isinstance(entry.get("human_review"), dict) else None
            origin = str(entry.get("origin") or "auditor")
            qual = FactQualification.OBSERVED if origin in ("deterministic", "tool") else FactQualification.DECLARED
            add_node(
                GraphNode(
                    id=req_node_id,
                    kind=GraphNodeKind.REQUIREMENT,
                    label=str(entry.get("requirement") or rid),
                    external_id=rid,
                    qualification=qual,
                    confidence=Confidence(entry["confidence"]) if entry.get("confidence") in ("high", "medium", "low") else None,
                    status=str(entry.get("status") or ""),
                    human_review=hr,
                    attributes={
                        "domain": entry.get("domain"),
                        "severity": entry.get("severity"),
                        "gate": entry.get("gate"),
                        "origin": origin,
                        "justification": entry.get("justification"),
                    },
                )
            )
            add_edge(app_id, req_node_id, GraphEdgeKind.EVALUATED_BY, qualification=qual)
            for ev_ref in entry.get("evidence_refs") or []:
                ev_nid = f"ev:{ev_ref}"
                if ev_nid in nodes:
                    add_edge(req_node_id, ev_nid, GraphEdgeKind.EVIDENCED_BY)

        for finding in audit_data.get("findings") or []:
            if not isinstance(finding, dict) or not finding.get("finding_id"):
                continue
            fid = str(finding["finding_id"])
            f_node_id = f"finding:{fid}"
            info_lvl = str(finding.get("info_level") or InfoLevel.FACT.value)
            f_qual = FactQualification.OBSERVED if info_lvl == InfoLevel.FACT.value else FactQualification.INFERRED
            hr = HumanReview.model_validate(finding["human_review"]) if isinstance(finding.get("human_review"), dict) else None
            f_sources: list[SpecSourceAnchor] = []
            for proof in finding.get("proofs") or []:
                if isinstance(proof, dict) and proof.get("path"):
                    s_l = max(1, int(proof.get("start_line") or 1))
                    e_l = max(s_l, int(proof.get("end_line") or s_l))
                    f_sources.append(
                        SpecSourceAnchor(
                            file=str(proof["path"]).replace("\\", "/"),
                            symbol=str(proof.get("symbol") or "").strip() or None,
                            start_line=s_l,
                            end_line=e_l,
                            commit=commit,
                        )
                    )
            add_node(
                GraphNode(
                    id=f_node_id,
                    kind=GraphNodeKind.FINDING,
                    label=str(finding.get("title") or fid),
                    external_id=fid,
                    qualification=f_qual,
                    confidence=Confidence(finding["confidence"]) if finding.get("confidence") in ("high", "medium", "low") else None,
                    status=str(finding.get("status") or ""),
                    human_review=hr,
                    sources=f_sources,
                    attributes={
                        "domain": finding.get("domain"),
                        "severity": finding.get("severity"),
                        "priority": finding.get("priority"),
                        "info_level": info_lvl,
                        "origin": finding.get("origin"),
                    },
                )
            )
            add_edge(app_id, f_node_id, GraphEdgeKind.CONTAINS, qualification=f_qual)
            for rid in finding.get("related_requirements") or []:
                req_nid = f"req:{rid}"
                if req_nid in nodes:
                    add_edge(f_node_id, req_nid, GraphEdgeKind.VIOLATES, qualification=f_qual)
            for comp_name in finding.get("affected_components") or []:
                cid = ensure_component(str(comp_name), qual=f_qual)
                add_edge(f_node_id, cid, GraphEdgeKind.IMPACTS, qualification=f_qual)
            for feat_id in finding.get("impacted_features") or []:
                sp_nid = f"spec:{feat_id}"
                if sp_nid not in nodes:
                    add_node(
                        GraphNode(
                            id=sp_nid,
                            kind=GraphNodeKind.SPEC_ITEM,
                            label=str(feat_id),
                            external_id=str(feat_id),
                            qualification=FactQualification.INFERRED,
                            attributes={"referenced_by_finding": fid},
                        )
                    )
                    add_edge(app_id, sp_nid, GraphEdgeKind.CONTAINS, qualification=FactQualification.INFERRED)
                add_edge(f_node_id, sp_nid, GraphEdgeKind.IMPACTS, qualification=f_qual)
            for proof in finding.get("proofs") or []:
                if isinstance(proof, dict) and proof.get("evidence_id"):
                    ev_nid = f"ev:{proof['evidence_id']}"
                    if ev_nid in nodes:
                        add_edge(f_node_id, ev_nid, GraphEdgeKind.EVIDENCED_BY)

        # Arêtes specs -> requirements si présentes
        if spec_reg is not None:
            for item in spec_reg.items:
                sp_nid = f"spec:{item.id}"
                for rid in item.linked_requirements:
                    req_nid = f"req:{rid}"
                    if req_nid in nodes:
                        add_edge(sp_nid, req_nid, GraphEdgeKind.EVALUATED_BY, qualification=item.qualification)

        # Arêtes bidirectionnelles ADR -> requirements / findings
        for adr_nid, adr_node in list(nodes.items()):
            if adr_node.kind != GraphNodeKind.ADR:
                continue
            for rid in adr_node.attributes.get("linked_requirements") or []:
                req_nid = f"req:{rid}"
                if req_nid in nodes:
                    add_edge(adr_nid, req_nid, GraphEdgeKind.EVALUATED_BY, qualification=adr_node.qualification)
            for fid in adr_node.attributes.get("linked_findings") or []:
                f_nid = f"finding:{fid}"
                if f_nid in nodes:
                    add_edge(adr_nid, f_nid, GraphEdgeKind.IMPACTS, qualification=adr_node.qualification)

    node_list = sorted(nodes.values(), key=lambda n: (n.kind.value, n.id))
    stats = GraphStats(
        nodes_total=len(node_list),
        edges_total=len(edges),
        nodes_by_kind=dict(sorted(Counter(n.kind.value for n in node_list).items())),
        edges_by_kind=dict(sorted(Counter(e.kind.value for e in edges).items())),
        nodes_by_qualification=dict(sorted(Counter(n.qualification.value for n in node_list).items())),
    )

    graph = UnifiedArchitectureGraph(
        schema_version=GRAPH_SCHEMA_VERSION,
        graph_id=f"GRAPH-{_norm_id(project_slug)}",
        project_name=project_name,
        project_slug=project_slug,
        repository=repository,
        branch=branch,
        commit=commit,
        generated_at=datetime.now(timezone.utc).isoformat(),
        source_artifacts=source_artifacts,
        nodes=node_list,
        edges=edges,
        stats=stats,
        warnings=warnings,
    )

    serialized = json.dumps(graph.model_dump(mode="json"), indent=2, ensure_ascii=False)
    leaked = contains_unredacted_secret(serialized)
    if leaked:
        raise AuditError(
            ErrorCode.SECRET_EXPOSURE_BLOCKED,
            f"Secret(s) non masqué(s) détecté(s) dans myarchitec-graph.json: {', '.join(leaked)}.",
            {"secret_types": leaked},
        )

    written_path: str | None = None
    if write_file:
        target = Path(output_path).expanduser().resolve() if output_path else root / "myarchitec-graph.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(redact_text(serialized).text + "\n", encoding="utf-8")
        written_path = str(target)

    result: dict[str, Any] = {
        "graph_id": graph.graph_id,
        "schema_version": graph.schema_version,
        "project_name": graph.project_name,
        "project_slug": graph.project_slug,
        "graph_path": written_path,
        "stats": stats.model_dump(mode="json"),
        "source_artifacts": [a.model_dump(mode="json") for a in source_artifacts],
        "warnings": warnings,
    }
    if return_graph:
        result["graph"] = graph
    return result


def migrate_dossier_to_graph(
    output_dir: str | Path,
    *,
    output_path: str | Path | None = None,
) -> dict[str, Any]:
    """Migre de manière non destructive un dossier existant (v1.2 / DAT v1.0 / Specs) vers `myarchitec-graph.json`."""
    res = build_unified_graph(output_dir, output_path=output_path, write_file=True)
    res["migrated"] = True
    return res
