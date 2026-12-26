"""Moteur de validation croisée inter-livrables (`validate_dossier_consistency` — 6 contrôles bloquants)."""

from __future__ import annotations

from contextlib import nullcontext
import json
from pathlib import Path
import re
from typing import Any

from docx import Document
import yaml

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.graph_models import UnifiedArchitectureGraph
from myarchitec.common.models import AuditResults, ComplianceStatus, Severity, SourceKind
from myarchitec.common.workspace import IsolatedWorkspace, resolve_source
from myarchitec.dat.models import FactQualification
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces

from .compare import compare_audit_results
from .evidence import verify_source_slice
from .fact_checks import compare_facts
from .spec_exporters import HTTP_KINDS, VALID_HTTP_METHODS
from .spec_registry import find_spec_registry, load_spec_registry

_DSL_CONTAINER_RE = re.compile(r'^\s*[A-Za-z0-9_]+\s*=\s*container\s+"([^"]+)"', re.M)


def _norm_route(route: str) -> str:
    cleaned = str(route or "/").strip().split("?", 1)[0]
    if not cleaned.startswith("/"):
        cleaned = "/" + cleaned
    if len(cleaned) > 1 and cleaned.endswith("/"):
        cleaned = cleaned[:-1]
    # Normalise les paramètres de chemin {id} / {orderId} -> {}
    return re.sub(r"\{[^}]+\}", "{}", cleaned).lower()


def _norm_token(raw: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(raw or "").strip().lower())


def _extract_docx_text(docx_path: Path) -> str:
    doc = Document(str(docx_path))
    parts = [p.text for p in doc.paragraphs if p.text]
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                if cell.text:
                    parts.append(cell.text)
    return "\n".join(parts)


def _commit_prefix(commit: str | None) -> str | None:
    raw = str(commit or "").strip().lower()
    if raw.startswith("sha256:"):
        raw = raw[7:].strip()
    if not raw or raw == "n/a" or len(raw) < 7:
        return None
    return raw[:7]


def _make_check() -> dict[str, Any]:
    return {"status": "skipped", "checked": 0, "errors": [], "warnings": []}


def _add_check_error(
    check: dict[str, Any],
    all_errors: list[dict[str, Any]],
    check_name: str,
    message: str,
    context: dict[str, Any] | None = None,
) -> None:
    err = {
        "code": ErrorCode.VALIDATION_FAILED.value,
        "check": check_name,
        "message": message,
        "context": context or {},
    }
    check["errors"].append(err)
    all_errors.append(err)


def validate_dossier_consistency(
    output_dir: str | Path,
    *,
    source_path: str | Path | None = None,
    baseline_dir: str | Path | None = None,
    audit_results_path: str | Path | None = None,
    specs_dir: str | Path | None = None,
    dat_knowledge_path: str | Path | None = None,
) -> dict[str, Any]:
    """Exécute les 6 contrôles de validation croisée inter-livrables sur un dossier Argos Architect."""
    root = Path(output_dir).expanduser().resolve()
    if not root.is_dir():
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Répertoire de dossier introuvable: '{root}'.",
            {"output_dir": str(root)},
        )

    resolved_specs = (
        Path(specs_dir).expanduser().resolve()
        if specs_dir is not None
        else (root / "specs" if (root / "specs").is_dir() else None)
    )
    resolved_audit = (
        Path(audit_results_path).expanduser().resolve()
        if audit_results_path is not None
        else (root / "audit-results.json" if (root / "audit-results.json").is_file() else None)
    )
    resolved_dat = (
        Path(dat_knowledge_path).expanduser().resolve()
        if dat_knowledge_path is not None
        else (
            root / "dat-knowledge.json"
            if (root / "dat-knowledge.json").is_file()
            else (root / "dat" / "dat-knowledge.json" if (root / "dat" / "dat-knowledge.json").is_file() else None)
        )
    )
    resolved_spec_reg = find_spec_registry(resolved_specs) if resolved_specs else find_spec_registry(root)
    resolved_graph = root / "myarchitec-graph.json" if (root / "myarchitec-graph.json").is_file() else None

    checks: dict[str, dict[str, Any]] = {
        "api_vs_code": _make_check(),
        "c4_vs_code": _make_check(),
        "req_and_rules_vs_evidence": _make_check(),
        "word_html_json_alignment": _make_check(),
        "version_diff_reproducibility": _make_check(),
        "facts_between_deliverables": _make_check(),
    }
    all_errors: list[dict[str, Any]] = []
    all_warnings: list[str] = []

    # Chargement des artefacts JSON disponibles
    audit_obj: AuditResults | None = None
    audit_raw: dict[str, Any] | None = None
    if resolved_audit is not None and resolved_audit.is_file():
        audit_raw = json.loads(resolved_audit.read_text(encoding="utf-8"))
        audit_obj = AuditResults.model_validate(audit_raw)

    dat_raw: dict[str, Any] | None = None
    if resolved_dat is not None and resolved_dat.is_file():
        dat_raw = json.loads(resolved_dat.read_text(encoding="utf-8"))

    spec_reg = load_spec_registry(resolved_spec_reg) if resolved_spec_reg is not None else None

    graph_obj: UnifiedArchitectureGraph | None = None
    if resolved_graph is not None:
        graph_obj = UnifiedArchitectureGraph.model_validate(
            json.loads(resolved_graph.read_text(encoding="utf-8"))
        )

    surfaces_data: dict[str, Any] | None = None
    if resolved_specs and (resolved_specs / "work" / "spec-surfaces.json").is_file():
        surfaces_data = json.loads((resolved_specs / "work" / "spec-surfaces.json").read_text(encoding="utf-8"))
    elif (root / "work" / "spec-surfaces.json").is_file():
        surfaces_data = json.loads((root / "work" / "spec-surfaces.json").read_text(encoding="utf-8"))
    elif source_path is not None:
        surfaces_data = extract_specification_surfaces(source_path)

    # ------------------------------------------------------------------
    # 1. API <-> Code (`openapi-inferred.yaml` vs endpoints observés)
    # ------------------------------------------------------------------
    openapi_candidates = [
        p for p in (
            (resolved_specs / "openapi-inferred.yaml") if resolved_specs else None,
            root / "openapi-inferred.yaml",
        )
        if p is not None and p.is_file()
    ]
    if openapi_candidates and surfaces_data is not None:
        chk = checks["api_vs_code"]
        openapi_path = openapi_candidates[0]
        spec_yaml = yaml.safe_load(openapi_path.read_text(encoding="utf-8")) or {}
        paths_obj = spec_yaml.get("paths") or {}
        observed_eps: set[tuple[str, str]] = set()
        for ep in (surfaces_data.get("surfaces") or {}).get("endpoints") or []:
            if ep.get("kind") not in HTTP_KINDS:
                continue
            det = ep.get("details") or {}
            method = str(det.get("method") or "get").strip().lower()
            if method in ("request", ""):
                method = "get"
            route = _norm_route(str(det.get("route") or "/"))
            observed_eps.add((method, route))

        for raw_route, methods_map in paths_obj.items():
            if not isinstance(methods_map, dict):
                continue
            norm_r = _norm_route(str(raw_route))
            for raw_method in methods_map:
                m = str(raw_method).strip().lower()
                if m not in VALID_HTTP_METHODS:
                    continue
                chk["checked"] += 1
                if (m, norm_r) not in observed_eps:
                    _add_check_error(
                        chk,
                        all_errors,
                        "api_vs_code",
                        f"Endpoint OpenAPI fantôme non observé dans le code : {m.upper()} {raw_route}.",
                        {"method": m.upper(), "path": str(raw_route), "openapi": str(openapi_path)},
                    )
        chk["status"] = "failed" if chk["errors"] else "passed"

    # ------------------------------------------------------------------
    # 2. C4 <-> Code (`dat-knowledge.json` OBSERVED & `workspace.dsl`)
    # ------------------------------------------------------------------
    observed_comp_tokens: set[str] = set()
    if audit_obj is not None:
        observed_comp_tokens.add(_norm_token(audit_obj.metadata.project))
        observed_comp_tokens.add(_norm_token(audit_obj.metadata.project_slug))
        for mod in audit_obj.inventory.modules:
            if isinstance(mod, dict) and mod.get("name"):
                observed_comp_tokens.add(_norm_token(str(mod["name"])))
    if resolved_specs and (resolved_specs / "work" / "topology.json").is_file():
        topo = json.loads((resolved_specs / "work" / "topology.json").read_text(encoding="utf-8"))
        for app in topo.get("applications") or []:
            if isinstance(app, dict) and app.get("name"):
                observed_comp_tokens.add(_norm_token(str(app["name"])))
    if dat_raw is not None:
        observed_comp_tokens.add(_norm_token(str(dat_raw.get("component_id") or "")))
        observed_comp_tokens.add(_norm_token(str(dat_raw.get("component_name") or "")))

    dsl_candidates = [
        p for p in (
            (resolved_specs / "workspace.dsl") if resolved_specs else None,
            root / "workspace.dsl",
        )
        if p is not None and p.is_file()
    ]
    if dat_raw is not None or dsl_candidates:
        chk = checks["c4_vs_code"]
        if dat_raw is not None:
            for diag in dat_raw.get("c4_diagrams") or []:
                for el in diag.get("elements") or []:
                    if el.get("status") != "OBSERVED":
                        continue
                    if el.get("kind") not in ("container", "component", "system"):
                        continue
                    chk["checked"] += 1
                    has_ev = bool(el.get("evidence_refs"))
                    name_tok = _norm_token(str(el.get("name") or ""))
                    if not has_ev and name_tok and name_tok not in observed_comp_tokens:
                        _add_check_error(
                            chk,
                            all_errors,
                            "c4_vs_code",
                            f"CONFLICT : élément C4 OBSERVED '{el.get('name')}' ({el.get('id')}) sans evidence_refs ni module observé.",
                            {"element_id": el.get("id"), "name": el.get("name")},
                        )
        if dsl_candidates and observed_comp_tokens:
            dsl_txt = dsl_candidates[0].read_text(encoding="utf-8", errors="replace")
            for cont_name in _DSL_CONTAINER_RE.findall(dsl_txt):
                chk["checked"] += 1
                tok = _norm_token(cont_name)
                if tok and not any(tok in obs or obs in tok for obs in observed_comp_tokens if obs):
                    warn_msg = f"Conteneur Structurizr DSL '{cont_name}' non retrouvé directement dans l'inventaire observé."
                    chk["warnings"].append(warn_msg)
                    all_warnings.append(warn_msg)
        if chk["checked"] > 0 or chk["errors"] or chk["warnings"]:
            chk["status"] = "failed" if chk["errors"] else "passed"

    # ------------------------------------------------------------------
    # 3. Exigences & Règles <-> Preuves (`audit-results.json` & `spec-registry.json`)
    # ------------------------------------------------------------------
    if audit_obj is not None or spec_reg is not None:
        chk = checks["req_and_rules_vs_evidence"]
        if audit_obj is not None:
            findings_by_id = {f.finding_id: f for f in audit_obj.findings}
            for entry in audit_obj.compliance_matrix:
                chk["checked"] += 1
                if (
                    entry.severity in (Severity.CRITICAL, Severity.HIGH)
                    and entry.status in (ComplianceStatus.NON_COMPLIANT, ComplianceStatus.PARTIALLY_COMPLIANT)
                ):
                    linked_proofs = [
                        p for fid in entry.finding_ids
                        if fid in findings_by_id
                        for p in findings_by_id[fid].proofs
                    ]
                    if not linked_proofs and not entry.evidence_refs:
                        _add_check_error(
                            chk,
                            all_errors,
                            "req_and_rules_vs_evidence",
                            f"Exigence {entry.req_id} ({entry.severity.value}) sans preuve liée.",
                            {"req_id": entry.req_id},
                        )

        if spec_reg is not None:
            cm: Any = nullcontext(None)
            src_root: Path | None = None
            if source_path is not None:
                desc = resolve_source(source_path)
                cm = (
                    IsolatedWorkspace(desc)
                    if desc.kind == SourceKind.GIT_REMOTE
                    else nullcontext(Path(desc.resolved_root))
                )
            with cm as opened_root:
                src_root = Path(opened_root) if opened_root is not None else None
                for item in spec_reg.items:
                    chk["checked"] += 1
                    if item.qualification in (FactQualification.OBSERVED, FactQualification.INFERRED):
                        if not item.sources and not item.limits:
                            _add_check_error(
                                chk,
                                all_errors,
                                "req_and_rules_vs_evidence",
                                f"Spécification {item.id} ({item.qualification.value}) sans source ni limite.",
                                {"spec_id": item.id},
                            )
                    if src_root is not None:
                        for anchor in item.sources:
                            try:
                                verify_source_slice(src_root, anchor.file, anchor.start_line, anchor.end_line, None)
                            except AuditError as exc:
                                _add_check_error(
                                    chk,
                                    all_errors,
                                    "req_and_rules_vs_evidence",
                                    f"Preuve source invalide pour {item.id} ({anchor.file}:{anchor.start_line}): {exc.message}",
                                    {"spec_id": item.id, "file": anchor.file, "start_line": anchor.start_line},
                                )
        chk["status"] = "failed" if chk["errors"] else "passed"

    # ------------------------------------------------------------------
    # 4. Word <-> HTML <-> JSON (commits, audit_id, IDs, cohérence graphe)
    # ------------------------------------------------------------------
    commits_seen: dict[str, str] = {}
    if audit_obj is not None:
        cp = _commit_prefix(audit_obj.metadata.commit or audit_obj.metadata.directory_sha256)
        if cp:
            commits_seen["audit-results.json"] = cp
    if dat_raw is not None:
        cp = _commit_prefix(((dat_raw.get("generation_metadata") or {}).get("git") or {}).get("commit_sha"))
        if cp:
            commits_seen["dat-knowledge.json"] = cp
    if spec_reg is not None:
        cp = _commit_prefix(spec_reg.commit)
        if cp:
            commits_seen["spec-registry.json"] = cp
    if graph_obj is not None:
        cp = _commit_prefix(graph_obj.commit)
        if cp:
            commits_seen["myarchitec-graph.json"] = cp

    chk4 = checks["word_html_json_alignment"]
    if len(commits_seen) >= 2:
        chk4["checked"] += len(commits_seen)
        unique_commits = set(commits_seen.values())
        if len(unique_commits) > 1:
            _add_check_error(
                chk4,
                all_errors,
                "word_html_json_alignment",
                f"Commits désalignés entre livrables JSON : {commits_seen}.",
                {"commits": commits_seen},
            )

    if graph_obj is not None:
        graph_ext_ids = {n.external_id for n in graph_obj.nodes if n.external_id}
        if audit_obj is not None:
            for f in audit_obj.findings:
                chk4["checked"] += 1
                if f.finding_id not in graph_ext_ids:
                    _add_check_error(
                        chk4,
                        all_errors,
                        "word_html_json_alignment",
                        f"Constat '{f.finding_id}' présent dans audit-results.json mais absent de myarchitec-graph.json.",
                        {"finding_id": f.finding_id},
                    )
            for entry in audit_obj.compliance_matrix:
                chk4["checked"] += 1
                if entry.req_id not in graph_ext_ids:
                    _add_check_error(
                        chk4,
                        all_errors,
                        "word_html_json_alignment",
                        f"Exigence '{entry.req_id}' présente dans audit-results.json mais absente de myarchitec-graph.json.",
                        {"req_id": entry.req_id},
                    )
        if spec_reg is not None:
            for sp in spec_reg.items:
                chk4["checked"] += 1
                if sp.id not in graph_ext_ids:
                    _add_check_error(
                        chk4,
                        all_errors,
                        "word_html_json_alignment",
                        f"Spécification '{sp.id}' présente dans spec-registry.json mais absente de myarchitec-graph.json.",
                        {"spec_id": sp.id},
                    )

    if audit_obj is not None:
        html_file = root / "audit-dashboard.html"
        if html_file.is_file():
            chk4["checked"] += 1
            html_txt = html_file.read_text(encoding="utf-8", errors="replace")
            if audit_obj.audit_id not in html_txt and audit_obj.metadata.project not in html_txt:
                _add_check_error(
                    chk4,
                    all_errors,
                    "word_html_json_alignment",
                    f"audit-dashboard.html ne mentionne ni l'audit_id '{audit_obj.audit_id}' ni le projet '{audit_obj.metadata.project}'.",
                    {"html": str(html_file)},
                )
        for docx_file in sorted(root.glob("rapport-audit-*.docx")):
            chk4["checked"] += 1
            docx_txt = _extract_docx_text(docx_file)
            if audit_obj.audit_id not in docx_txt and audit_obj.metadata.project not in docx_txt:
                _add_check_error(
                    chk4,
                    all_errors,
                    "word_html_json_alignment",
                    f"'{docx_file.name}' ne correspond pas à audit-results.json ('{audit_obj.audit_id}' / '{audit_obj.metadata.project}').",
                    {"docx": str(docx_file)},
                )

    if chk4["checked"] > 0 or chk4["errors"]:
        chk4["status"] = "failed" if chk4["errors"] else "passed"

    # ------------------------------------------------------------------
    # 5. Audit / DAT v(n-1) <-> v(n) (reproductibilité & comparabilité)
    # ------------------------------------------------------------------
    if baseline_dir is not None and resolved_audit is not None:
        base_audit = Path(baseline_dir).expanduser().resolve() / "audit-results.json"
        if base_audit.is_file():
            chk5 = checks["version_diff_reproducibility"]
            chk5["checked"] += 1
            diff1 = compare_audit_results(base_audit, resolved_audit)
            diff2 = compare_audit_results(base_audit, resolved_audit)
            if diff1 != diff2:
                _add_check_error(
                    chk5,
                    all_errors,
                    "version_diff_reproducibility",
                    "La comparaison d'audits n'est pas reproductible entre deux exécutions.",
                )
            for w in diff1.get("comparability_warnings") or []:
                chk5["warnings"].append(w)
                all_warnings.append(w)
            chk5["status"] = "failed" if chk5["errors"] else "passed"

    # ------------------------------------------------------------------
    # 6. Audit <-> DAA <-> DAT <-> DEX (même version du code, mêmes faits)
    # ------------------------------------------------------------------
    chk6 = checks["facts_between_deliverables"]
    chk6["checked"], contradictions, doubts = compare_facts(root, audit_raw, dat_raw)
    for message, context in contradictions:
        _add_check_error(chk6, all_errors, "facts_between_deliverables", message, context)
    chk6["warnings"] += doubts
    all_warnings += doubts
    if chk6["checked"]:
        chk6["status"] = "failed" if chk6["errors"] else "passed"

    summary = {
        "passed": sum(1 for c in checks.values() if c["status"] == "passed"),
        "failed": sum(1 for c in checks.values() if c["status"] == "failed"),
        "skipped": sum(1 for c in checks.values() if c["status"] == "skipped"),
    }
    return {
        "valid": len(all_errors) == 0,
        "checks": checks,
        "errors": all_errors,
        "warnings": all_warnings,
        "summary": summary,
    }
