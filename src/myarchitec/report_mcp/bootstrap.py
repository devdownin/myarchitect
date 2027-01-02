"""Pré-collecte déterministe en 1 appel (`bootstrap_audit`) générant manifeste et draft valide."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import nullcontext
from datetime import date, datetime, timezone
import json
from pathlib import Path
import re
import subprocess
from typing import Any
import unicodedata

from myarchitec.common.labels import compute_maturity
from myarchitec.common.models import (
    AuditManifest,
    AuditMetadata,
    AuditResults,
    AuditScope,
    ComplianceEntry,
    ComplianceStatus,
    Confidence,
    ExecutionPolicy,
    Finding,
    InventorySection,
    ReferentialRef,
    SamplingInfo,
    Severity,
    SourceDescriptor,
    SourceKind,
    ToolExecutionRecord,
)
from myarchitec.common.project import ProjectContext, use_project
from myarchitec.common.redaction import redact_structure
from myarchitec.common.workspace import IsolatedWorkspace, infer_project_name, prepare_output_dir, resolve_source
from myarchitec.repo_mcp.architecture import build_architecture_map
from myarchitec.repo_mcp.architecture_risks import architecture_signals
from myarchitec.repo_mcp.ast_analyzer import analyze_code_ast
from myarchitec.repo_mcp.conformity import scan_conformity
from myarchitec.repo_mcp.context_signals import analyze_context_signals
from myarchitec.repo_mcp.dependencies import extract_dependency_graph
from myarchitec.repo_mcp.heuristics import run_heuristics_scan
from myarchitec.repo_mcp.hotspots import compute_debt_hotspots
from myarchitec.repo_mcp.inventory import collect_repository_inventory
from myarchitec.repo_mcp.vap_dat import analyze_vap_dat_documents

from .charts import render_debt_hotspots_chart
from .carry_over import INITIAL_NAME, apply_audit_answers, carry_previous, save_initial_state
from .pre_evaluation import apply_review_effects, pre_evaluate as pre_evaluate_matrix, strengths_after_review
from .remediation_guide import propose_risks_and_plan
from .requirements import load_requirements_catalog, recommend_packs_for_inventory


def _is_auto_profile(profiles: Sequence[str] | str | None) -> bool:
    if profiles is None:
        return False
    if isinstance(profiles, str):
        items = [p.strip().lower() for p in profiles.split(",") if p.strip()]
    else:
        items = [str(p).strip().lower() for p in profiles if str(p).strip()]
    return "auto" in items


def _slugify(raw: str) -> str:
    normalized = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-")
    return slug or "audited-project"


def _automatic_limitations(resolved_src: Path | None, debt_hotspots: dict[str, Any]) -> list[str]:
    """Limites détectées automatiquement et consignées dans `metadata.limitations`."""
    notes: list[str] = []
    if resolved_src is not None and (resolved_src / ".git").exists():
        try:
            proc = subprocess.run(
                ["git", "-C", str(resolved_src), "rev-parse", "--is-shallow-repository"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if proc.stdout.strip() == "true":
                notes.append(
                    "Clone Git superficiel (shallow) : historique incomplet, churn et couplage co-change "
                    "des hotspots non représentatifs."
                )
        except (OSError, subprocess.SubprocessError):
            pass
    cov = (debt_hotspots or {}).get("coverage_summary") or {}
    if debt_hotspots and not cov.get("reports_parsed"):
        notes.append(
            "Aucun rapport de couverture (JaCoCo/Cobertura) trouvé : couverture de tests non mesurée."
        )
    return notes


def bootstrap_audit_workspace(
    source_path: str | Path,
    output_dir: str | Path,
    project_name: str | None = None,
    project_slug: str | None = None,
    ref: str | None = None,
    referential_path: str | Path | None = None,
    run_tools: bool = False,
    allow_exec: bool = False,
    allow_build: bool = False,
    render_png: bool = True,
    extra_excludes: Sequence[str] = (),
    arch_doc_paths: Sequence[str | Path] = (),
    profiles: Sequence[str] | str | None = None,
    tags: Sequence[str] | None = None,
    gate: str | None = None,
    pre_evaluate: bool = True,
    keep_previous: bool = True,
) -> dict[str, Any]:
    """Exécute la pré-collecte complète (Phases 1-3 + heuristiques) et prépare `audit-results.json`.

    Avec `pre_evaluate=True` (défaut), les indices déterministes vérifiables pré-remplissent la matrice
    (constats candidats `origin="deterministic"`, statuts provisoires à confirmer en revue).

    `keep_previous=True` (défaut) reprend les saisies de l'audit déjà présent dans `output_dir` pour le même projet.
    Les réponses de `myarchitec.answers.yml` s'appliquent ensuite.
    """
    out = Path(output_dir).expanduser()
    with use_project(source_path, ref=ref, output_dirs=(out,)) as project:
        return _bootstrap_audit(
            source_path=source_path,
            output_dir=output_dir,
            project_name=project_name or project.config.project_name,
            project_slug=project_slug,
            ref=ref,
            referential_path=referential_path,
            run_tools=run_tools,
            allow_exec=allow_exec,
            allow_build=allow_build,
            render_png=render_png,
            extra_excludes=extra_excludes,
            arch_doc_paths=arch_doc_paths,
            profiles=profiles if profiles is not None else list(project.config.packs) or None,
            tags=tags,
            gate=gate,
            pre_evaluate=pre_evaluate,
            keep_previous=keep_previous,
            project=project,
        )


def _bootstrap_audit(
    *,
    source_path: str | Path,
    output_dir: str | Path,
    project_name: str | None,
    project_slug: str | None,
    ref: str | None,
    referential_path: str | Path | None,
    run_tools: bool,
    allow_exec: bool,
    allow_build: bool,
    render_png: bool,
    extra_excludes: Sequence[str],
    arch_doc_paths: Sequence[str | Path],
    profiles: Sequence[str] | str | None,
    tags: Sequence[str] | None,
    gate: str | None,
    pre_evaluate: bool,
    keep_previous: bool,
    project: ProjectContext,
) -> dict[str, Any]:
    from myarchitec.tools_mcp.arch_rules import execute_architecture_rules
    from myarchitec.tools_mcp.runner import list_tools_status
    from myarchitec.tools_mcp.static_analysis import execute_static_analysis

    descriptor = resolve_source(source_path, ref=ref, extra_excludes=extra_excludes)
    resolved_src = Path(descriptor.resolved_root) if descriptor.resolved_root else None
    out = prepare_output_dir(Path(output_dir), source_root=resolved_src)

    inferred_name = project_name or infer_project_name(descriptor, fallback=Path(source_path).name)
    slug = project_slug or _slugify(inferred_name)
    now = datetime.now(timezone.utc)
    audit_id = f"AUD-{now.strftime('%Y%m%d-%H%M%S')}"

    auto_mode = referential_path is None and _is_auto_profile(profiles)
    cat_payload: dict[str, Any] | None = None
    if not auto_mode:
        cat_payload = load_requirements_catalog(
            referential_path=referential_path,
            profiles=profiles,
            tags=tags,
            gate=gate,
        )
    tools_status = list_tools_status()

    inventory = collect_repository_inventory(
        source_path=source_path,
        ref=ref,
        extra_excludes=extra_excludes,
    )
    dep_graph = extract_dependency_graph(
        source_path=source_path,
        ref=ref,
        granularity="both",
        extra_excludes=extra_excludes,
    )
    arch_map = build_architecture_map(
        source_path=source_path,
        ref=ref,
        output_dir=out,
        render_png=render_png,
        extra_excludes=extra_excludes,
    )
    heuristics = run_heuristics_scan(
        source_path=source_path,
        ref=ref,
        stack="auto",
        extra_excludes=extra_excludes,
    )
    ast_analysis = analyze_code_ast(
        source_path=source_path,
        ref=ref,
        extra_excludes=extra_excludes,
    )
    conformity = scan_conformity(source_path=source_path, ref=ref, extra_excludes=extra_excludes)
    debt_hotspots = compute_debt_hotspots(
        source_path=source_path,
        ref=ref,
        extra_excludes=extra_excludes,
    )
    context_signals = analyze_context_signals(
        source_path=source_path,
        ref=ref,
        extra_excludes=extra_excludes,
        arch_doc_paths=arch_doc_paths,
    )
    vap_dat = analyze_vap_dat_documents(
        source_path=source_path,
        ref=ref,
        arch_doc_paths=arch_doc_paths,
        inventory=inventory,
        heuristics=heuristics,
        cross_check_code=True,
        extra_excludes=extra_excludes,
    )
    if cat_payload is None:
        recommended = recommend_packs_for_inventory(
            inventory=inventory,
            heuristics=heuristics,
            vap_dat=vap_dat,
            context_signals=context_signals,
        )
        cat_payload = load_requirements_catalog(
            profiles=recommended,
            tags=tags,
            gate=gate,
        )
    catalog = cat_payload["catalog"]
    if debt_hotspots.get("hotspots"):
        render_debt_hotspots_chart(
            debt_hotspots["hotspots"],
            out / "evidence" / "charts" / "debt-hotspots.png",
        )

    limitations: list[str] = list(arch_map.get("artifacts", {}).get("limitations", []))
    tools_executed: list[ToolExecutionRecord] = []
    static_results: dict[str, Any] | None = None
    arch_rules_results: dict[str, Any] | None = None

    if run_tools and allow_exec:
        static_results = execute_static_analysis(
            source_path=source_path,
            output_dir=out,
            tools=("all",),
            ref=ref,
            allow_exec=True,
            extra_excludes=extra_excludes,
        )
        limitations.extend(static_results.get("limitations", []))
        for tex in static_results.get("tool_executions", []):
            tools_executed.append(
                ToolExecutionRecord(
                    name=tex["name"],
                    command=tex.get("command"),
                    executed=bool(tex.get("executed", False)),
                    exit_code=tex.get("exit_code"),
                    notes="fallback Python" if tex.get("fallback_used") else tex.get("note"),
                )
            )
        arch_rules_results = execute_architecture_rules(
            source_path=source_path,
            output_dir=out,
            stack="auto",
            ref=ref,
            allow_exec=True,
            allow_build=allow_build,
            extra_excludes=extra_excludes,
        )
        limitations.extend(arch_rules_results.get("limitations", []))
        for nex in arch_rules_results.get("native_executions", []):
            tools_executed.append(
                ToolExecutionRecord(
                    name=nex.get("adapter", "arch-rules"),
                    command=nex.get("command"),
                    executed=bool(nex.get("executed", False)),
                    exit_code=nex.get("exit_code"),
                )
            )
    elif run_tools and not allow_exec:
        limitations.append(
            "Outils externes (`gitleaks`/`semgrep`/`trivy`/`ArchUnit`/`NetArchTest`) "
            "non exécutés : mode lecture seule actif (`allow_exec=False`)."
        )
    else:
        limitations.append(
            "Contrôles dynamiques/externes non exécutés lors du bootstrap ; "
            "analyse statique en lecture seule effectuée."
        )

    limitations.extend(_automatic_limitations(resolved_src, debt_hotspots))

    summary_counts = inventory.get("summary_counts", {})
    sampling = SamplingInfo(
        is_sampled=bool(summary_counts.get("sampling_recommended", False)),
        reason="Dépôt volumineux (> 2 000 fichiers source)"
        if summary_counts.get("sampling_recommended")
        else None,
        total_source_files=int(summary_counts.get("total_source_files", 0)),
        sampled_files=[h["path"] for h in inventory.get("git_hotspots", [])],
    )

    manifest = AuditManifest(
        audit_id=audit_id,
        project_slug=slug,
        project_name=inferred_name,
        source=SourceDescriptor.model_validate(descriptor.model_dump(mode="json")),
        scope=AuditScope(excluded_paths=list(extra_excludes)),
        execution_policy=ExecutionPolicy(
            allow_external_tools=bool(run_tools and allow_exec),
            allow_build=bool(run_tools and allow_exec and allow_build),
            allow_tests=bool(run_tools and allow_exec and allow_build),
            allow_network=False,
        ),
        referential=ReferentialRef(
            name=catalog["name"],
            version=catalog["version"],
            path=catalog.get("source_path"),
            sha256=cat_payload["source_sha256"],
        ),
        sampling=sampling,
        limitations=limitations,
    )

    manifest_path = out / "audit-manifest.json"
    manifest_path.write_text(
        json.dumps(manifest.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    bundle_raw = {
        "audit_id": audit_id,
        "tools_available": tools_status,
        "inventory": inventory,
        "dependency_graph": dep_graph,
        "architecture_map": arch_map,
        "heuristics": heuristics,
        "ast_analysis": ast_analysis,
        "conformity": conformity,
        "debt_hotspots": debt_hotspots,
        "context_signals": context_signals,
        "vap_dat": vap_dat,
        "static_analysis": static_results,
        "architecture_rules": arch_rules_results,
    }
    safe_bundle, _, _ = redact_structure(bundle_raw)
    bundle_path = out / "work" / "discovery-bundle.json"
    bundle_path.write_text(
        json.dumps(safe_bundle, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    # Initialiser toutes les exigences en NOT_VERIFIABLE avec justification explicite
    initial_matrix = [
        ComplianceEntry(
            req_id=req["id"],
            domain=req["domain"],
            requirement=req["title"],
            status=ComplianceStatus.NOT_VERIFIABLE,
            severity=Severity(req["severity"]),
            confidence=Confidence.LOW,
            justification="Initialisé par bootstrap_audit : en attente d'évaluation par l'auditeur.",
            tags=list(req.get("tags") or []),
            gate=req.get("gate", "recommended"),
            weight=float(req.get("weight") or 1.0),
            # Statut posé par l'outil, pas par un auditeur : `set_compliance_status` repasse à `auditor`.
            origin="deterministic",
        )
        for req in catalog["requirements"]
    ]

    candidate_findings: list[Finding] = []
    strengths: list[str] = []
    if pre_evaluate:
        # Une URL ou une autre branche se relit dans une copie au bon commit : sans elle, aucun constat n'aurait de preuve
        # et l'audit ne garderait que ses points conformes.
        in_place = resolved_src is not None and ref is None and descriptor.kind != SourceKind.GIT_REMOTE
        unproven: list[str] = []
        with nullcontext(resolved_src) if in_place else IsolatedWorkspace(descriptor, extra_excludes=extra_excludes) as verify_root:
            initial_matrix, candidate_findings, strengths = pre_evaluate_matrix(
                initial_matrix,
                source_root=verify_root,
                heuristics=heuristics,
                ast_analysis=ast_analysis,
                dep_graph=dep_graph,
                kafka_flow=arch_map.get("kafka_flow"),
                eol_assessment=inventory.get("eol_assessment"),
                static_analysis=static_results,
                conformity=conformity,
                unproven=unproven,
                contracts=project.place.get("contracts") or (),
                architecture=architecture_signals(Path(verify_root), extra_excludes),
            )
        if unproven:
            limitations.append(f"Indice(s) sans preuve relisible dans la source, donc sans constat : {', '.join(sorted(set(unproven)))}.")

    tool_state = (list(initial_matrix), list(candidate_findings))
    risks: list[Any] = []
    plan: list[Any] = []
    human_notes: list[str] = []
    if keep_previous:
        with IsolatedWorkspace(descriptor) as root:
            initial_matrix, candidate_findings, risks, plan, human_notes = carry_previous(out, slug, initial_matrix, candidate_findings, Path(root))
    before_answers = (list(initial_matrix), list(candidate_findings))
    initial_matrix, candidate_findings, notes = apply_audit_answers(project.answers, initial_matrix, candidate_findings)
    initial_matrix = apply_review_effects(initial_matrix, candidate_findings)
    strengths = strengths_after_review(strengths, initial_matrix)
    human_notes += [*notes, *project.answers.problems]
    limitations.extend(human_notes)
    risks, plan = propose_risks_and_plan(candidate_findings, risks, plan)

    comp = compute_maturity(initial_matrix, candidate_findings)
    modules_flat: list[dict[str, Any]] = []
    for mod in inventory.get("modules", {}).get("maven", []):
        modules_flat.append({"name": mod.get("name"), "ecosystem": "maven", "path": mod.get("path")})
    for mod in inventory.get("modules", {}).get("gradle", []):
        modules_flat.append({"name": mod.get("name"), "ecosystem": "gradle", "path": mod.get("path")})
    for mod in inventory.get("modules", {}).get("dotnet_projects", []):
        modules_flat.append({"name": mod.get("name"), "ecosystem": "dotnet", "path": mod.get("path")})

    inv_section = InventorySection(
        languages=inventory.get("languages", []),
        frameworks=inventory.get("frameworks", []),
        modules=modules_flat,
        dependencies=inventory.get("dependencies", [])[:100],
        datastores=inventory.get("datastores", []),
        brokers=inventory.get("brokers", []),
        deployment=inventory.get("deployment", []),
        commercial_components=inventory.get("commercial_components", []),
    )

    results_draft = AuditResults(
        audit_id=audit_id,
        metadata=AuditMetadata(
            project=inferred_name,
            project_slug=slug,
            repository=str(source_path),
            branch=descriptor.branch,
            commit=descriptor.commit,
            directory_sha256=descriptor.directory_sha256,
            audit_date=date.today(),
            referential=catalog["name"],
            referential_version=catalog["version"],
            tools_executed=tools_executed,
            limitations=limitations,
            sampling=sampling,
        ),
        summary={
            "overall_maturity": comp.overall_maturity,
            "compliance_stats": comp.compliance_stats,
            "findings_by_severity": comp.findings_by_severity,
            "not_verifiable_rate": comp.not_verifiable_rate,
            "strengths": strengths,
        },
        inventory=inv_section,
        compliance_matrix=initial_matrix,
        findings=candidate_findings,
        risks=risks,
        remediation_plan=plan,
    )

    safe_results, _, _ = redact_structure(results_draft.model_dump(mode="json"))
    results_path = out / "audit-results.json"
    save_initial_state(out / "work" / INITIAL_NAME, audit_id, tool_state, before_answers, safe_results)
    results_path.write_text(
        json.dumps(safe_results, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    return {
        "audit_id": audit_id,
        "output_dir": str(out),
        "files": {
            "manifest": str(manifest_path),
            "discovery_bundle": str(bundle_path),
            "audit_results": str(results_path),
            "diagrams_mmd": arch_map.get("artifacts", {}).get("mmd_files", []),
        },
        "overview": {
            "source_kind": descriptor.kind.value,
            "commit": descriptor.commit,
            "directory_sha256": descriptor.directory_sha256,
            "requirements_count": len(initial_matrix),
            "pre_evaluated_requirements": sum(
                1 for e in initial_matrix if e.origin == "deterministic" and e.status != ComplianceStatus.NOT_VERIFIABLE
            ),
            "candidate_findings": len(candidate_findings),
            "human_notes": human_notes,
            "active_packs": catalog.get("active_packs", []),
            "cat_blocking_count": sum(
                1 for req in catalog["requirements"] if req.get("gate") == "blocking_cat"
            ),
            "languages": inventory.get("languages", []),
            "frameworks": [f["name"] for f in inventory.get("frameworks", [])],
            "module_cycles": dep_graph.get("module_graph", {}).get("cycles", []),
            "package_cycles": dep_graph.get("package_graph", {}).get("cycles", []),
            "heuristics_by_requirement": heuristics.get("by_requirement", {}),
            "heuristics_total_hits": heuristics.get("total_hits", 0),
            "ast_total_issues": ast_analysis.get("total_issues", 0),
            "ast_issues_by_rule": ast_analysis.get("issues_by_rule", {}),
            "top_debt_hotspots": debt_hotspots.get("hotspots", [])[:5],
            "context_signals_summary": context_signals.get("summary", {}),
            "vap_dat_docs_count": vap_dat.get("summary", {}).get("documents_count", 0),
            "vap_dat_issues_count": vap_dat.get("summary", {}).get("issues_count", 0),
            "legacy_components_count": len(inventory.get("legacy_components", [])),
            "eol_counts": inventory.get("eol_assessment", {}).get("counts", {}),
            "available_tools": tools_status.get("available_tools", []),
            "limitations": limitations,
        },
    }
