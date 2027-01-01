"""Serveur MCP `myarchitec-report-mcp` (référentiel, bootstrap, preuves, QA, rapports et diff)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations
from pydantic import ValidationError

from myarchitec import __version__
from myarchitec.common.code_notes import NOTES_FILENAME, READ_FIRST
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.mcp_transport import (
    add_transport_args,
    build_served_report_urls,
    emit_mcp_progress,
    register_health_route,
    run_mcp_server,
)
from myarchitec.common.compact_results import compact_tool_results
from myarchitec.common.tool_errors import explain_tool_failures

from .bootstrap import bootstrap_audit_workspace
from .compare import compare_audit_results
from .cross_validator import validate_dossier_consistency as validate_dossier_consistency_impl
from .doc_impact import compute_documentation_impact, render_pr_impact_markdown
from .dossier import build_project_dossier
from .dossier_front import write_synthesis
from .examination import build_audit_plan, record_examinations
from .evidence import get_evidence, record_evidence
from .graph_builder import build_unified_graph, migrate_dossier_to_graph
from .graph_view import build_component_context_index
from .issue_exporter import export_remediation_issues as export_remediation_issues_impl
from .report_generator import generate_report
from .requirements import list_requirement_packs, load_requirements_catalog
from .review import apply_human_review_sheet, export_human_review_sheet
from .review_queue import apply_review_decision, build_review_queue
from .kafka_crosscheck import import_kafka_crosscheck
from .sarif import import_sarif_report
from myarchitec.repo_mcp.reading_plan import record_source_notes
from myarchitec.repo_mcp.storytelling import record_application_story
from .spec_bootstrap import bootstrap_spec_workspace
from .spec_docx_generator import generate_spec_docx
from .spec_exporters import export_spec_artifacts
from .spec_registry import find_spec_registry, load_spec_registry
from .spec_renderer import validate_and_render_spec_bundle
from .state import (
    set_compliance_entry,
    set_human_review_status,
    upsert_finding_entry,
    upsert_remediation_entry,
    upsert_risk_entry,
)
from .studio_gallery import build_project_history, scan_reports_gallery
from .validator import validate_results

READ_ONLY_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)

OUTPUT_WRITE_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)

READING_HINT = (
    "Aucune lecture du code par l'agent dans ce dossier : les documents se limitent à l'analyse statique. "
    "Suivre `get_reading_plan`, enregistrer par `record_code_notes`, puis régénérer."
)


def _with_reading_hint(result: dict[str, Any], output_dir: str | Path) -> dict[str, Any]:
    """Dit à l'agent qu'il peut enrichir le document, tant qu'il n'a rien expliqué du code."""
    out = Path(output_dir).expanduser()
    return result if any((d / NOTES_FILENAME).is_file() for d in (out, out.parent)) else {**result, "next_step": READING_HINT}


def _with_dat_reading(result: dict[str, Any], output_dir: str | Path) -> dict[str, Any]:
    """Un DAT à moitié lu se dit aussi : l'agent sait quels chapitres reprendre avant de rendre le dossier."""
    left = result.get("reading") or {}
    if left.get("state") == "partial":
        chapters, blocks = left["chapters_without_reading"], left["blocks_without_role"]
        missing = [*([f"chapitres {', '.join(map(str, chapters))}"] if chapters else []), *([f"rôle de {', '.join(blocks[:6])}"] if blocks else [])]
        return {**result, "next_step": f"DAT incomplet, sans lecture : {' ; '.join(missing)}. Reprendre `get_reading_plan`, enregistrer par `record_code_notes`, puis régénérer."}
    return _with_reading_hint(result, output_dir)


IMPLEMENTED_TOOLS = [
    "server_info",
    "bootstrap_audit",
    "run_pre_audit",
    "load_requirements",
    "record_audit_evidence",
    "get_audit_evidence",
    "upsert_finding",
    "set_compliance_status",
    "get_audit_plan",
    "record_examination",
    "start_mission",
    "next_mission_step",
    "submit_mission_step",
    "upsert_risk",
    "upsert_remediation_action",
    "set_human_review",
    "export_review_sheet",
    "apply_human_review",
    "validate_audit_results",
    "generate_audit_report",
    "compare_audits",
    "import_sarif",
    "import_kafka_crosscheck",
    "validate_and_render_specs",
    "generate_spec_report",
    "record_code_notes",
    "record_application_story",
    "generate_application_dossier",
    "generate_daa",
    "generate_dex",
    "export_rag_corpus",
    "build_project_dossier",
    "bootstrap_spec_workspace",
    "export_spec_artifacts",
    "generate_dat",
    "compare_dat",
    "manage_dat_mapping",
    "get_review_queue",
    "export_remediation_issues",
    "review_dat_decision",
    "get_architecture_choices",
    "decide_architecture_choice",
    "list_audits",
    "get_audit_summary",
    "get_component_context",
    "get_business_rules",
    "get_documentation_impact",
    "validate_dossier_consistency",
    "build_architecture_graph",
    "get_audit_history",
    "apply_batch_review",
    "diff_architecture_runs",
    "record_ontology_arbitrations",
]

PLANNED_TOOLS: list[str] = []


def get_server_info() -> dict[str, Any]:
    """Retourne les métadonnées et capacités du serveur `report_mcp`."""
    return {
        "name": "myarchitec-report-mcp",
        "version": __version__,
        "permission_mode": "state_write_output_only",
        "implemented_tools": IMPLEMENTED_TOOLS,
        "planned_tools": PLANNED_TOOLS,
        "schema_version": "1.2",
    }


def register_tools(
    server: MCPServer,
    allow_exec: bool = False,
    include_server_info: bool = True,
) -> None:
    """Enregistre les outils de `report_mcp` sur une instance `MCPServer`."""
    if include_server_info:
        @server.tool(
            name="server_info",
            description="Retourne la version, le mode d'écriture et les outils du serveur report_mcp.",
            annotations=READ_ONLY_ANNOTATIONS,
        )
        def server_info() -> dict[str, Any]:
            return get_server_info()

    @server.tool(
        name="bootstrap_audit",
        description=(
            "Pré-collecte déterministe complète en 1 appel (Phases 1-3 + heuristiques) : "
            "génère audit-manifest.json, discovery-bundle.json, diagrammes .mmd et un "
            "audit-results.json v1.2 initialisé avec toutes les exigences du référentiel. "
            "Par défaut (`pre_evaluate=True`), les indices vérifiables pré-remplissent la matrice : "
            "constats candidats `F-AUTO-*` et statuts provisoires marqués `origin=deterministic`, "
            "à confirmer, contester ou corriger par l'auditeur."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    async def bootstrap_audit(
        source_path: str,
        output_dir: str,
        project_name: str | None = None,
        project_slug: str | None = None,
        ref: str | None = None,
        referential_path: str | None = None,
        run_tools: bool = False,
        allow_build: bool = False,
        render_png: bool = False,
        extra_excludes: list[str] | None = None,
        arch_doc_paths: list[str] | None = None,
        profiles: list[str] | str | None = None,
        tags: list[str] | None = None,
        gate: str | None = None,
        pre_evaluate: bool = True,
        keep_previous: bool = True,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        try:
            await emit_mcp_progress(ctx, 1, 3, "Pré-collecte déterministe en cours...")
            res = bootstrap_audit_workspace(
                source_path=source_path,
                output_dir=output_dir,
                project_name=project_name,
                project_slug=project_slug,
                ref=ref,
                referential_path=referential_path,
                run_tools=run_tools,
                allow_exec=allow_exec,
                allow_build=allow_build,
                render_png=render_png,
                extra_excludes=extra_excludes or (),
                arch_doc_paths=arch_doc_paths or (),
                profiles=profiles,
                tags=tags,
                gate=gate,
                pre_evaluate=pre_evaluate,
                keep_previous=keep_previous,
            )
            await emit_mcp_progress(ctx, 3, 3, "Pré-collecte terminée.")
            return res
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="run_pre_audit",
        description=(
            "Exécute en 1 seul appel MCP le pré-audit déterministe complet + fiche human-review.yml "
            "+ génération des livrables Word (.docx), Portail HTML et Markdown (et optionnellement DAT arc42). "
            "Idéal pour les agents à budget d'appels contraint (ChatGPT, Argos Supervisor)."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    async def run_pre_audit_tool(
        source_path: str,
        output_dir: str = "./audit-output",
        ref: str | None = None,
        referential_path: str | None = None,
        profiles: list[str] | str | None = None,
        run_tools: bool = False,
        allow_build: bool = False,
        audience: Literal["full", "executive"] = "full",
        convert_pdf: bool = False,
        include_dat: bool = False,
        mapping_file: str | None = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        try:
            total_steps = 4 if include_dat else 3
            await emit_mcp_progress(ctx, 1, total_steps, "Étape 1 : pré-collecte déterministe (bootstrap_audit)...")
            boot = bootstrap_audit_workspace(
                source_path=source_path,
                output_dir=output_dir,
                ref=ref,
                referential_path=referential_path,
                run_tools=run_tools,
                allow_exec=allow_exec,
                allow_build=allow_build,
                render_png=True,
                profiles=profiles,
                pre_evaluate=True,
            )
            await emit_mcp_progress(ctx, 2, total_steps, "Étape 2 : export human-review.yml & validation QA...")
            review_sheet = export_human_review_sheet(audit_results_path=boot["files"]["audit_results"])
            src_for_report: Path | None = None
            try:
                cand = Path(source_path).expanduser()
                if cand.is_dir():
                    src_for_report = cand.resolve()
            except OSError:
                src_for_report = None
            await emit_mcp_progress(ctx, 3, total_steps, "Étape 3 : génération Word (.docx), HTML et Markdown...")
            rep = generate_report(
                audit_results_path=boot["files"]["audit_results"],
                output_dir=boot["output_dir"],
                source_path=src_for_report,
                referential_path=referential_path,
                formats=("docx", "md", "html"),
                convert_pdf=convert_pdf,
                audience=audience,
            )
            files: dict[str, Any] = dict(boot["files"])
            files.update(rep.get("generated_files") or {})
            files.update(write_synthesis(boot["output_dir"]))
            if review_sheet.get("review_sheet_path"):
                files["review_sheet"] = review_sheet["review_sheet_path"]

            dat_res: dict[str, Any] | None = None
            if include_dat:
                from myarchitec.dat import generate_dat

                await emit_mcp_progress(ctx, 4, total_steps, "Étape 4 : génération du DAT arc42...")
                dat_res = generate_dat(
                    source_path=source_path,
                    output_dir=Path(boot["output_dir"]) / "dat",
                    ref=ref,
                    mapping_file=mapping_file,
                )
                for dk, dv in (dat_res.get("generated_files") or {}).items():
                    files[f"dat_{dk}"] = dv

            payload: dict[str, Any] = {
                "audit_id": boot["audit_id"],
                "output_dir": boot["output_dir"],
                "overview": boot["overview"],
                "files": files,
                "qa_valid": rep.get("qa_valid"),
                "limitations": rep.get("limitations") or [],
                "dat": dat_res,
            }
            urls = build_served_report_urls(server, files)
            if urls:
                payload["report_urls"] = urls
            return _with_reading_hint(payload, boot["output_dir"])
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="load_requirements",
        description=(
            "Charge et normalise le référentiel d'exigences (packs YAML modulaires par défaut "
            "`core` + `enterprise-vap`, ou fichier custom JSON/YAML/CSV/Markdown) avec filtres optionnels "
            "`profiles`, `tags` et `gate`."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def load_requirements(
        referential_path: str | None = None,
        profiles: list[str] | str | None = None,
        tags: list[str] | None = None,
        gate: str | None = None,
    ) -> dict[str, Any]:
        try:
            result = load_requirements_catalog(
                referential_path=referential_path,
                profiles=profiles,
                tags=tags,
                gate=gate,
            )
            result["available_packs"] = list_requirement_packs()
            return result
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="record_audit_evidence",
        description=(
            "Masque les secrets, valide et enregistre une preuve dans "
            "`<output_dir>/evidence/evidence-index.json` avec vérification optionnelle sur le repo."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def record_audit_evidence(
        output_dir: str,
        evidence: dict[str, Any],
        source_path: str | None = None,
        verify_source: bool = True,
    ) -> dict[str, Any]:
        try:
            return record_evidence(
                output_dir=output_dir,
                evidence=evidence,
                source_path=source_path,
                verify_source=verify_source,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="get_audit_evidence",
        description="Consulte et filtre les preuves enregistrées dans `evidence-index.json` (supporte `req_id`, `rule_id` et pagination).",
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def get_audit_evidence(
        output_dir: str,
        evidence_id: str | None = None,
        evidence_type: str | None = None,
        path_contains: str | None = None,
        req_id: str | None = None,
        rule_id: str | None = None,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        try:
            return get_evidence(
                output_dir=output_dir,
                evidence_id=evidence_id,
                evidence_type=evidence_type,
                path_contains=path_contains,
                req_id=req_id,
                rule_id=rule_id,
                cursor=cursor,
                limit=limit,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="upsert_finding",
        description=(
            "Ajoute ou met à jour un constat dans `audit-results.json`, masque les secrets, "
            "vérifie les preuves verbatim si source_path est fourni et recalcule summary."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def upsert_finding(
        audit_results_path: str,
        finding: dict[str, Any],
        source_path: str | None = None,
        verify_proofs: bool = True,
    ) -> dict[str, Any]:
        try:
            return upsert_finding_entry(
                audit_results_path=audit_results_path,
                finding=finding,
                source_path=source_path,
                verify_proofs=verify_proofs,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="set_compliance_status",
        description=(
            "Met à jour le statut d'une exigence dans `compliance_matrix` en appliquant "
            "les invariants v1.2 et recalcule automatiquement summary et maturité."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def set_compliance_status(
        audit_results_path: str,
        req_id: str,
        status: str,
        confidence: str,
        justification: str,
        finding_ids: list[str] | None = None,
        evidence_refs: list[str] | None = None,
        severity: str | None = None,
        human_review: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            return set_compliance_entry(
                audit_results_path=audit_results_path,
                req_id=req_id,
                status=status,
                confidence=confidence,
                justification=justification,
                finding_ids=finding_ids,
                evidence_refs=evidence_refs,
                severity=severity,
                human_review=human_review,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="get_audit_plan",
        description=(
            "Dit à l'agent comment instruire l'audit, le plus grave d'abord : chaque constat candidat avec le code à relire, la question à trancher et ce qui "
            "le contredirait ; chaque exigence sans preuve avec ses critères et les preuves attendues. Écarte ce qui est déjà instruit et rend l'avancement. "
            "Rendre les constats par `record_examination`, les exigences prouvées par `set_compliance_status`."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def get_audit_plan(
        audit_results_path: str,
        source_path: str,
        limit: int = 5,
        cursor: str | None = None,
        ref: str | None = None,
    ) -> dict[str, Any]:
        try:
            return build_audit_plan(audit_results_path, source_path, ref=ref, limit=limit, cursor=cursor)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="record_examination",
        description=(
            "Enregistre la relecture de constats et d'exigences (1 à 20). Champs : `id`, `verdict`, `why` (pourquoi c'est un problème dans ce code), `scenario` "
            "(ce qui arrive, à qui), `fix` (la correction ici), `evidence` (`chemin:début-fin` relus), `quote` (extrait exact), `counter_terms` (textes que l'outil "
            "cherche dans le code pour contredire le constat), `counter` (ce que cette recherche a donné). Verdicts d'un constat : confirmed, nuanced (avec "
            "`proposed_severity`), refuted. D'une exigence : evidence_found (avec `proposed_status`), nothing_found, ou not_applicable quand aucun des `counter_terms` n'existe dans le dépôt. La contre-lecture est obligatoire pour un constat élevé ou critique, pour tout "
            "verdict qui l'atténue, et pour une exigence proposée `compliant`. Ne change ni score, ni criticité, ni verdict CAT : une personne tranche."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def record_examination(
        audit_results_path: str,
        source_path: str,
        examinations: list[dict[str, Any]],
        examiner: str = "",
        ref: str | None = None,
    ) -> dict[str, Any]:
        try:
            return record_examinations(audit_results_path, source_path, examinations, examiner=examiner, ref=ref)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="start_mission",
        description=(
            "Ouvre une mission d'architecture sur un dépôt, ou reprend celle du dossier de sortie : analyse, lecture du code, contre-vérification des risques, relecture de l'audit, récit, test des documents par des questions, puis documents. "
            "L'agent la déroule en boucle avec `next_mission_step` et `submit_mission_step`. Budget par défaut : 5 dollars et 1 500 000 jetons, comptés d'après ce que l'agent déclare."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def start_mission_tool(
        source_path: str,
        output_dir: str,
        ref: str | None = None,
        depth: Literal["quick", "standard", "full"] | None = None,
        budget_usd: float | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        from myarchitec.mission import start_mission

        try:
            return start_mission(source_path, output_dir, ref=ref, depth=depth, budget_usd=budget_usd, max_tokens=max_tokens)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="next_mission_step",
        description=(
            "Rend l'étape suivante d'une mission : `prompt` et `answer_schema` à donner tels quels à un modèle, sans aucun outil. `needs_model: false` : rendre l'étape sans réponse. "
            "`avoid_models` : modèles à éviter si un autre est disponible, car ils ont écrit ce que l'étape contre-vérifie. "
            "`status: done` : la mission est finie. Redemander rend la même étape."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def next_mission_step_tool(output_dir: str) -> dict[str, Any]:
        from myarchitec.mission import next_mission_step

        try:
            return next_mission_step(output_dir)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="submit_mission_step",
        description=(
            "Rend la réponse du modèle à une étape. Citations, lignes et secrets sont contrôlés ; un refus revient une fois avec son motif, puis l'élément est mis de côté et signalé. "
            "`usage` : `model`, `input_tokens`, `output_tokens`, `cost_usd` ; ce qui n'est pas connu s'omet. `error` : l'appel au modèle a échoué. "
            "`status: working` : l'analyse continue, rendre la même étape un peu plus tard. Ne change ni score, ni criticité, ni verdict."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def submit_mission_step_tool(
        output_dir: str,
        step_id: str,
        answer: dict[str, Any] | None = None,
        usage: dict[str, Any] | None = None,
        error: str = "",
    ) -> dict[str, Any]:
        from myarchitec.mission import submit_mission_step

        try:
            return submit_mission_step(output_dir, step_id, answer, usage=usage, error=error)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="upsert_risk",
        description="Ajoute ou met à jour un risque dans `audit-results.json`.",
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def upsert_risk(
        audit_results_path: str,
        risk: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            return upsert_risk_entry(audit_results_path=audit_results_path, risk=risk)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="upsert_remediation_action",
        description="Ajoute ou met à jour une action dans `remediation_plan` de `audit-results.json`.",
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def upsert_remediation_action(
        audit_results_path: str,
        action: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            return upsert_remediation_entry(audit_results_path=audit_results_path, action=action)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="set_human_review",
        description=(
            "Enregistre la décision de revue contradictoire humaine (validated, contested, waived) "
            "sur un constat ou une exigence et recalcule le plafond de maturité. Une dérogation (waived) demande "
            "`waiver_reason` et `waiver_expires_at` (AAAA-MM-JJ) : sans date de fin, le verdict CAT reste sous réserve."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def set_human_review(
        audit_results_path: str,
        target_type: Literal["finding", "requirement"],
        target_id: str,
        status: str,
        reviewer: str | None = None,
        comment: str | None = None,
        waiver_reason: str | None = None,
        waiver_expires_at: str | None = None,
    ) -> dict[str, Any]:
        try:
            return set_human_review_status(
                audit_results_path=audit_results_path,
                target_type=target_type,
                target_id=target_id,
                status=status,
                reviewer=reviewer,
                comment=comment,
                waiver_reason=waiver_reason,
                waiver_expires_at=waiver_expires_at,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="export_review_sheet",
        description=(
            "Exporte les constats prioritaires et exigences non vérifiables vers une fiche "
            "YAML `human-review.yml` éditable par l'architecte humain."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def export_review_sheet(
        audit_results_path: str,
        output_path: str | None = None,
        include_all_findings: bool = False,
    ) -> dict[str, Any]:
        try:
            return export_human_review_sheet(
                audit_results_path=audit_results_path,
                output_path=output_path,
                include_all_findings=include_all_findings,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="apply_human_review",
        description=(
            "Importe les décisions d'une fiche YAML `human-review.yml`, met à jour "
            "`audit-results.json` et regénère optionnellement les rapports (.docx/.md)."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def apply_human_review(
        audit_results_path: str,
        review_sheet_path: str,
        regenerate_report: bool = False,
        output_dir: str | None = None,
        source_path: str | None = None,
    ) -> dict[str, Any]:
        try:
            return apply_human_review_sheet(
                audit_results_path=audit_results_path,
                review_sheet_path=review_sheet_path,
                regenerate_report=regenerate_report,
                output_dir=output_dir,
                source_path=source_path,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="validate_audit_results",
        description=(
            "Exécute les contrôles QA Phase 8 sur `audit-results.json` : schéma JSON, "
            "intégrité référentielle, recalcul de summary, vérification des preuves et anti-secrets."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def validate_audit_results(
        audit_results_path: str,
        source_path: str | None = None,
        referential_path: str | None = None,
        output_dir: str | None = None,
        rewrite_summary: bool = False,
    ) -> dict[str, Any]:
        try:
            return validate_results(
                audit_results_path=audit_results_path,
                source_path=source_path,
                referential_path=referential_path,
                output_dir=output_dir,
                rewrite_summary=rewrite_summary,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="generate_audit_report",
        description=(
            "Valide `audit-results.json`, génère les graphiques analytiques et produit "
            "le rapport Word (.docx) 13 sections, `architecture-overview.md` et `audit-dashboard.html`."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    async def generate_audit_report(
        audit_results_path: str,
        output_dir: str,
        source_path: str | None = None,
        referential_path: str | None = None,
        formats: list[Literal["docx", "md", "html"]] | None = None,
        template_path: str | None = None,
        skip_validation: bool = False,
        convert_pdf: bool = False,
        baseline_results_path: str | None = None,
        audience: Literal["full", "executive"] = "full",
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        try:
            await emit_mcp_progress(ctx, 1, 2, "Validation QA et génération des rapports Word/HTML/MD...")
            res = generate_report(
                audit_results_path=audit_results_path,
                output_dir=output_dir,
                source_path=source_path,
                referential_path=referential_path,
                formats=formats or ("docx", "md", "html"),
                template_path=template_path,
                skip_validation=skip_validation,
                convert_pdf=convert_pdf,
                baseline_results_path=baseline_results_path,
                audience=audience,
            )
            urls = build_served_report_urls(server, res.get("generated_files") or {})
            if urls:
                res["report_urls"] = urls
            await emit_mcp_progress(ctx, 2, 2, "Rapports générés.")
            return res
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="compare_audits",
        description=(
            "Compare deux fichiers audit-results.json (baseline vs current) : "
            "évolution de maturité, exigences améliorées/régressées et constats résolus/nouveaux."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def compare_audits(
        baseline_results_path: str,
        current_results_path: str,
    ) -> dict[str, Any]:
        try:
            return compare_audit_results(
                baseline_results_path=baseline_results_path,
                current_results_path=current_results_path,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="diff_architecture_runs",
        description=(
            "Compare deux dossiers d'analyse en lecture seule (audit, graphe AKM v2, surfaces DAA API/Kafka/SQL, "
            "paysage système et ontologie polyglotte) et retourne le diff structuré, le résumé Markdown "
            "et le schéma Mermaid en diff visuel (vert/rouge/orange)."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def diff_architecture_runs_tool(
        baseline_dir: str,
        current_dir: str,
        include_mermaid: bool = True,
    ) -> dict[str, Any]:
        from .arch_diff import compare_architecture_runs

        try:
            res = compare_architecture_runs(baseline_dir=baseline_dir, current_dir=current_dir, output_dir=None)
            if not include_mermaid:
                res.pop("mermaid", None)
            return res
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="record_ontology_arbitrations",
        description=(
            "Enregistre les propositions d'arbitrage IA (`status='proposed'`, jamais auto-validées) sur les paires "
            "ambiguës (`ambiguous_candidates`) d'un `system-landscape.json` pour validation humaine dans le Studio."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def record_ontology_arbitrations_tool(
        landscape_path: str,
        decisions: list[dict[str, Any]],
        model: str = "",
        challenger_model: str = "",
    ) -> dict[str, Any]:
        from myarchitec.repo_mcp.ontology_arbitration import record_ontology_arbitrations

        try:
            return record_ontology_arbitrations(
                landscape_path=landscape_path,
                decisions=decisions,
                model=model,
                challenger_model=challenger_model,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="import_sarif",
        description=(
            "Ingère un rapport SARIF 2.1.0 (CodeQL, Roslyn, SpotBugs, Semgrep, Trivy, Checkov), "
            "normalise les résultats, masque tout secret et archive la preuve dans audit-output/."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def import_sarif(
        sarif_path: str,
        output_dir: str,
        audit_id: str | None = None,
    ) -> dict[str, Any]:
        try:
            return import_sarif_report(
                sarif_path=sarif_path,
                output_dir=output_dir,
                audit_id=audit_id,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="import_kafka_crosscheck",
        description=(
            "Importe le croisement « code × cluster » d'Argos Supervisor (kafka_topology_crosscheck) : archive la preuve "
            "et ajoute ses écarts en constats candidats (human_review=pending). Les verdicts d'un relevé "
            "partiel ne donnent aucun constat ; chaque preuve est une ligne du code relue dans la source. "
            "Le croisement se donne par fichier (crosscheck_path) ou tel quel (crosscheck), l'un des deux ; "
            "export_sheet=true exporte aussi la fiche de revue humaine."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def import_kafka_crosscheck_tool(
        output_dir: str,
        crosscheck_path: str | None = None,
        crosscheck: dict[str, Any] | None = None,
        source_path: str | None = None,
        audit_id: str | None = None,
        export_sheet: bool = False,
    ) -> dict[str, Any]:
        # Les deux à la fois : lequel croire ? Ni l'un ni l'autre : rien à importer. Refusé avant d'écrire.
        if (crosscheck_path is None) == (crosscheck is None):
            return AuditError(ErrorCode.INVALID_INPUT,
                              "Donner le croisement par crosscheck_path ou par crosscheck, l'un des deux.").to_dict()
        try:
            return import_kafka_crosscheck(
                crosscheck=crosscheck if crosscheck is not None else crosscheck_path, output_dir=output_dir,
                source_path=source_path, audit_id=audit_id, export_sheet=export_sheet,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="validate_and_render_specs",
        description=(
            "Génère (si spec_data fourni), valide et rend les 3 spécifications standardisées "
            "(01-project-overview.md, 02-functional-specifications.md, 03-technical-specifications.md) "
            "plus le dossier Word (.docx) avec graphiques/diagrammes PNG si QA valide. "
            "Refuse doublons d'ID, FEAT/UC/RG sans preuve de code et document vide ; "
            "require_instructed=True refuse aussi un brouillon « à compléter »."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def validate_and_render_specs(
        output_dir: str,
        source_path: str | None = None,
        spec_data: dict[str, Any] | None = None,
        audit_results_path: str | None = None,
        verify_references: bool = True,
        generate_docx: bool = True,
        require_instructed: bool = False,
    ) -> dict[str, Any]:
        try:
            return validate_and_render_spec_bundle(
                output_dir=output_dir,
                source_path=source_path,
                spec_data=spec_data,
                audit_results_path=audit_results_path,
                verify_references=verify_references,
                generate_docx=generate_docx,
                require_instructed=require_instructed,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="generate_spec_report",
        description=(
            "Génère le document Word (.docx) de spécifications fonctionnelles & techniques "
            "avec graphiques analytiques et rendu PNG de tous les diagrammes Mermaid à partir "
            "des fichiers 01-project-overview.md, 02-functional-specifications.md et 03-technical-specifications.md."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def generate_spec_report(
        output_dir: str,
        project_name: str | None = None,
        audit_results_path: str | None = None,
        template_path: str | None = None,
        include_audit_diagrams: bool = True,
    ) -> dict[str, Any]:
        try:
            res = generate_spec_docx(
                output_dir=output_dir,
                project_name=project_name,
                audit_results_path=audit_results_path,
                template_path=template_path,
                include_audit_diagrams=include_audit_diagrams,
            )
            urls = build_served_report_urls(
                server,
                {"docx": res.get("docx_path"), "html": res.get("html_path")},
            )
            if urls:
                res["report_urls"] = urls
            return res
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="record_code_notes",
        description=(
            "Enregistre ce que l'agent a compris en lisant le code (`code-notes.json`), repris ensuite dans le DAA, le DAT, le DEX, l'audit et les "
            "spécifications. Chaque note : `kind` (purpose, component, exchange, flow, rule, data, error, security, decision, operation, risk, usecase, term, procedure, incident, external, strategy, scenario, deployment, answer, contradiction, constraint, concept, quality, takeaway), `subject` "
            "(celui du plan de lecture), `statement` (20 à 900 caractères), `evidence` (`chemin:début-fin` lus), `quote` (extrait copié mot pour mot dans ces lignes), "
            "`certainty` (fact, deduction, hypothesis) ; pour un flux : `steps`, `preconditions`, `errors`, `postconditions`. usecase, term, procedure et incident portent aussi `covers` (repris de `to_cover`) ; "
            "les deux derniers donnent des brouillons du DEX, à tester par une personne. component, decision et les natures suivant incident remplissent les chapitres du DAT ; `what_to_explain` du plan dit quoi mettre "
            "dans `covers`, `preconditions` et `errors`. Une note dont l'extrait "
            "ne se trouve pas dans les lignes citées est refusée avec son motif. `reader` : nom du modèle. `depth` garde le budget de lecture choisi pour les appels suivants. La validation reste humaine "
            "(`myarchitec code-notes --validate`)."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def record_code_notes_tool(
        source_path: str,
        output_dir: str,
        notes: list[dict[str, Any]],
        reader: str = "",
        ref: str | None = None,
        depth: Literal["quick", "standard", "full"] | None = None,
    ) -> dict[str, Any]:
        try:
            return record_source_notes(source_path, output_dir, notes, reader=reader, ref=ref, depth=depth)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="record_application_story",
        description=(
            "Enregistre le récit de l'application (`application-story.json`), qui ouvre ensuite le DAA et le dossier d'application, et entre dans le DAT, "
            "le DEX, l'audit, les spécifications et la synthèse. `chapters` : essentiel, parcours, concepts, choix, fragilites, evolutions ; un chapitre envoyé "
            "remplace le précédent. Le texte est rédigé en phrases, sans liste ni tableau, et chaque paragraphe cite ses preuves (`chemin:début-fin` ou identifiant "
            "de note `N-…`). Appeler `get_story_brief` d'abord : il donne le format et la matière. `application` : seulement si la source en contient plusieurs."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def record_application_story_tool(
        source_path: str,
        output_dir: str,
        chapters: dict[str, Any],
        application: str = "",
        author: str = "",
        ref: str | None = None,
    ) -> dict[str, Any]:
        try:
            return record_application_story(source_path, output_dir, chapters, application=application, author=author, ref=ref)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="generate_application_dossier",
        description=(
            "Pour un dossier de dépôts qui forment une même application, ou un dépôt à plusieurs services : regroupe les dépôts reliés (HTTP, Kafka, base commune) "
            "et écrit `applications/<nom>/application.{html,docx,md,json}` : récit, rôle de chaque dépôt, échanges avec le code des deux côtés, points à vérifier. "
            "`myarchitec.applications.yml` corrige le regroupement."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def generate_application_dossier_tool(source_path: str, output_dir: str, ref: str | None = None) -> dict[str, Any]:
        from myarchitec.application_dossier import generate_application_dossiers

        try:
            return generate_application_dossiers(source_path, output_dir, ref=ref)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="generate_daa",
        description=(
            "Génère le dossier d'architecture applicative (daa.html, daa.md, daa.docx, daa-knowledge.json) : domaines, composants, modèle "
            "de données, interfaces, flux, règles, écarts, puis les questions que le code laisse ouvertes, chacune "
            "avec son destinataire. Reprend les lectures de `record_code_notes` ; aucune section vide n'est écrite."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def generate_daa_tool(
        source_path: str | None = None,
        output_dir: str = "./audit-output/daa",
        ref: str | None = None,
        project_name: str | None = None,
        extra_excludes: list[str] | None = None,
        formats: list[Literal["md", "json", "docx", "html"]] | None = None,
        sources: list[str] | None = None,
        applications_file: str | None = None,
        application_name: str | None = None,
        token_env: str | None = None,
    ) -> dict[str, Any]:
        from myarchitec.application_docs import generate_application_daa
        from myarchitec.common.application_scope import resolve_applications
        from myarchitec.daa import generate_daa

        try:
            if applications_file or sources or application_name:
                specs = resolve_applications(
                    source_path=source_path,
                    applications_file=applications_file,
                    sources=sources or (),
                    app_name=application_name,
                    token_env=token_env,
                    include_singletons=True,
                )
                if not specs:
                    raise AuditError(ErrorCode.INVALID_INPUT, "Aucune application résolue pour générer le DAA.")
                if len(specs) > 1:
                    raise AuditError(
                        ErrorCode.INVALID_INPUT,
                        f"Plusieurs applications trouvées ({', '.join(s.name for s in specs)}) : préciser `application_name`.",
                    )
                res = generate_application_daa(specs[0], output_dir, extra_excludes=extra_excludes or (), formats=formats)
            else:
                if not source_path:
                    raise AuditError(ErrorCode.INVALID_INPUT, "`source_path`, `sources` ou `applications_file` est requis.")
                res = generate_daa(source_path, output_dir, ref=ref, project_name=project_name,
                                   extra_excludes=extra_excludes or (), formats=formats)
            return _with_reading_hint(res, output_dir)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="generate_dex",
        description=(
            "Génère le dossier d'exploitation selon DEX-STD-001 (dex.html, dex.docx, dex.md, dex-knowledge.json) : faits lus dans le dépôt, "
            "données de `myarchitec.dex.yml`, note de conformité et non-conformités bloquantes. Une procédure absente est signalée, "
            "jamais inventée ; sans fichier de données, un modèle à compléter est écrit dans le dossier de sortie."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def generate_dex_tool(
        source_path: str | None = None,
        output_dir: str = "./audit-output/dex",
        ref: str | None = None,
        project_name: str | None = None,
        data_path: str | None = None,
        extra_excludes: list[str] | None = None,
        formats: list[Literal["md", "json", "docx", "html"]] | None = None,
        sources: list[str] | None = None,
        applications_file: str | None = None,
        application_name: str | None = None,
        token_env: str | None = None,
    ) -> dict[str, Any]:
        from myarchitec.application_docs import generate_application_dex
        from myarchitec.common.application_scope import resolve_applications
        from myarchitec.dex import generate_dex

        try:
            if applications_file or sources or application_name:
                specs = resolve_applications(
                    source_path=source_path,
                    applications_file=applications_file,
                    sources=sources or (),
                    app_name=application_name,
                    token_env=token_env,
                    include_singletons=True,
                )
                if not specs:
                    raise AuditError(ErrorCode.INVALID_INPUT, "Aucune application résolue pour générer le DEX.")
                if len(specs) > 1:
                    raise AuditError(
                        ErrorCode.INVALID_INPUT,
                        f"Plusieurs applications trouvées ({', '.join(s.name for s in specs)}) : préciser `application_name`.",
                    )
                return generate_application_dex(
                    specs[0], output_dir, extra_excludes=extra_excludes or (), formats=formats, data_path=data_path
                )
            if not source_path:
                raise AuditError(ErrorCode.INVALID_INPUT, "`source_path`, `sources` ou `applications_file` est requis.")
            return generate_dex(source_path, output_dir, ref=ref, project_name=project_name, data_path=data_path,
                                extra_excludes=extra_excludes or (), formats=formats)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="export_rag_corpus",
        description=(
            "Exporte les livrables Markdown d'audit-output (DEX, DAT, DAA, specs, ADR) vers "
            "`<output_dir>/<component_id>/` avec frontmatter YAML canonique `argos-rag-doc/v1` "
            "prêt pour la synchronisation Argos RAG."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def export_rag_corpus_tool(
        audit_dir: str,
        output_dir: str | None = None,
        source_path: str | None = None,
        component_id: str | None = None,
        system: str | None = None,
        owner: str | None = None,
        commit: str | None = None,
    ) -> dict[str, Any]:
        from myarchitec.common.rag_export import export_rag_corpus

        try:
            return export_rag_corpus(
                audit_dir,
                output_dir=output_dir,
                source_path=source_path,
                component_id=component_id,
                system=system,
                owner=owner,
                commit=commit,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="build_project_dossier",
        description=(
            "Consolide et harmonise un dossier complet Audit + Spécifications (.docx alignés "
            "full ou executive, portail HTML unifié et dossier-index.md)."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    async def build_project_dossier_tool(
        output_dir: str,
        specs_dir: str | None = None,
        audit_results_path: str | None = None,
        project_name: str | None = None,
        convert_pdf: bool = False,
        audience: Literal["full", "executive"] = "full",
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        try:
            await emit_mcp_progress(ctx, 1, 2, f"Consolidation du dossier ({audience})...")
            res = build_project_dossier(
                output_dir=output_dir,
                specs_dir=specs_dir,
                audit_results_path=audit_results_path,
                project_name=project_name,
                convert_pdf=convert_pdf,
                audience=audience,
            )
            audit_files = (res.get("audit") or {}).get("generated_files") or {}
            specs_info = res.get("specs") or {}
            urls = build_served_report_urls(
                server,
                {
                    "index": res.get("index_path"),
                    "graph": res.get("graph_path"),
                    "audit_docx": audit_files.get("docx"),
                    "audit_pdf": audit_files.get("pdf"),
                    "dashboard_html": audit_files.get("html"),
                    "specs_docx": specs_info.get("docx_path"),
                    "specs_pdf": specs_info.get("pdf_path"),
                    "specs_html": specs_info.get("html_path"),
                },
            )
            if urls:
                res["report_urls"] = urls
            await emit_mcp_progress(ctx, 2, 2, "Dossier consolidé.")
            return res
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="bootstrap_spec_workspace",
        description=(
            "Pré-collecte topologie (5 modes) + surfaces fonctionnelles/techniques et génère "
            "`work/spec-data.draft.json` pré-rempli avec preuves `fichier:lignes` réelles "
            "(et optionnellement les documents initiaux via render_initial_docs=True)."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def bootstrap_spec_workspace_tool(
        source_path: str,
        output_dir: str,
        ref: str | None = None,
        audit_results_path: str | None = None,
        project_name: str | None = None,
        max_items_per_category: int = 200,
        render_initial_docs: bool = False,
    ) -> dict[str, Any]:
        try:
            return bootstrap_spec_workspace(
                source_path=source_path,
                output_dir=output_dir,
                ref=ref,
                audit_results_path=audit_results_path,
                project_name=project_name,
                max_items_per_category=max_items_per_category,
                render_initial_docs=render_initial_docs,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="export_spec_artifacts",
        description=(
            "Exporte des contrats techniques standardisés depuis `work/` ou `source_path` : "
            "OpenAPI 3.1 (`openapi-inferred.yaml`), Structurizr DSL (`workspace.dsl`), FINOS CALM (`calm.json`) et Backstage TechDocs (`techdocs/`)."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def export_spec_artifacts_tool(
        output_dir: str,
        source_path: str | None = None,
        formats: list[Literal["openapi", "structurizr", "calm", "techdocs"]] = ["openapi", "structurizr"],
        project_name: str | None = None,
        ref: str | None = None,
    ) -> dict[str, Any]:
        try:
            res = export_spec_artifacts(
                output_dir=output_dir,
                source_path=source_path,
                formats=formats,
                project_name=project_name,
                ref=ref,
            )
            artifacts = res.get("artifacts") or {}
            url_map: dict[str, Any] = {}
            for fmt_key, info in artifacts.items():
                if isinstance(info, dict):
                    url_map[fmt_key] = info.get("mkdocs_path") or info.get("path")
            urls = build_served_report_urls(server, url_map)
            if urls:
                res["report_urls"] = urls
            return res
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="generate_dat",
        description=(
            "Génère un Dossier d'Architecture Technique (DAT arc42) qualifié (DECLARED/OBSERVED/INFERRED/"
            "UNKNOWN/STALE/CONFLICT) depuis l'Architecture Knowledge Model avec diagrammes C4 validés, "
            "sécurité 11 axes, DEX et réconciliation Octopus Deploy lecture seule. À appeler après la lecture du code : `get_reading_plan`, "
            "puis `record_code_notes` ; sinon la plupart des chapitres restent courts. `reading` dit ce qui manque."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    async def generate_dat_tool(
        source_path: str | None = None,
        output_dir: str = "./audit-output/dat",
        ref: str | None = None,
        component_id: str | None = None,
        mapping_file: str | None = None,
        octopus_url: str | None = None,
        octopus_space: str | None = None,
        octopus_project: str | None = None,
        octopus_snapshot_path: str | None = None,
        stale_after_days: int = 7,
        strict_mode: bool = False,
        formats: list[Literal["md", "html", "json", "docx"]] = ["md", "html", "json", "docx"],
        sources: list[str] | None = None,
        applications_file: str | None = None,
        application_name: str | None = None,
        token_env: str | None = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        from myarchitec.application_docs import generate_application_dat
        from myarchitec.common.application_scope import resolve_applications
        from myarchitec.dat import generate_dat

        try:
            await emit_mcp_progress(ctx, 1, 2, "Extraction AKM, réconciliation et rendu DAT arc42...")
            if applications_file or sources or application_name:
                specs = resolve_applications(
                    source_path=source_path,
                    applications_file=applications_file,
                    sources=sources or (),
                    app_name=application_name,
                    token_env=token_env,
                    include_singletons=True,
                )
                if not specs:
                    raise AuditError(ErrorCode.INVALID_INPUT, "Aucune application résolue pour générer le DAT.")
                if len(specs) > 1:
                    raise AuditError(
                        ErrorCode.INVALID_INPUT,
                        f"Plusieurs applications trouvées ({', '.join(s.name for s in specs)}) : préciser `application_name`.",
                    )
                res = generate_application_dat(
                    specs[0],
                    output_dir=output_dir,
                    component_id=component_id,
                    mapping_file=mapping_file,
                    octopus_url=octopus_url,
                    octopus_space=octopus_space,
                    octopus_project=octopus_project,
                    octopus_snapshot_path=octopus_snapshot_path,
                    stale_after_days=stale_after_days,
                    strict_mode=strict_mode,
                    formats=formats,
                )
            else:
                if not source_path:
                    raise AuditError(ErrorCode.INVALID_INPUT, "`source_path`, `sources` ou `applications_file` est requis.")
                res = generate_dat(
                    source_path=source_path,
                    output_dir=output_dir,
                    ref=ref,
                    component_id=component_id,
                    mapping_file=mapping_file,
                    octopus_url=octopus_url,
                    octopus_space=octopus_space,
                    octopus_project=octopus_project,
                    octopus_snapshot_path=octopus_snapshot_path,
                    stale_after_days=stale_after_days,
                    strict_mode=strict_mode,
                    formats=formats,
                )
            urls = build_served_report_urls(server, res.get("generated_files") or {})
            if urls:
                res["report_urls"] = urls
            await emit_mcp_progress(ctx, 2, 2, "DAT arc42 généré.")
            return _with_dat_reading(res, output_dir)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="compare_dat",
        description="Compare deux instantanés `dat-knowledge.json` dans le temps (complétude, versions déployées, divergences).",
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def compare_dat_tool(
        baseline_snapshot_path: str,
        current_snapshot_path: str,
    ) -> dict[str, Any]:
        from myarchitec.dat import compare_dat_snapshots

        try:
            return compare_dat_snapshots(baseline_snapshot_path, current_snapshot_path)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="manage_dat_mapping",
        description=(
            "Gère le registre YAML validé des mappings composant Git ↔ projet de déploiement "
            "(`list`, `propose`, `validate`, `reject`) avec historique traçable."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def manage_dat_mapping_tool(
        mapping_file: str,
        action: Literal["list", "propose", "validate", "reject"] = "list",
        component_id: str | None = None,
        provider: str = "octopus",
        instance_url: str | None = None,
        space_id: str | None = None,
        project_id: str | None = None,
        actor: str = "architect",
        notes: str | None = None,
    ) -> dict[str, Any]:
        from myarchitec.dat import manage_mapping_record

        try:
            return manage_mapping_record(
                mapping_file=mapping_file,
                action=action,
                component_id=component_id,
                provider=provider,
                instance_url=instance_url,
                space_id=space_id,
                project_id=project_id,
                actor=actor,
                notes=notes,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="get_review_queue",
        description=(
            "Retourne la file d'instruction priorisée (bloquantes CAT, exigences non vérifiables, "
            "indices F-AUTO-*) d'un fichier `audit-results.json` pour revue interactive. "
            "`limit` rend les premiers éléments seulement (10 suffisent à un agent) ; la suite par `cursor`."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def get_review_queue_tool(
        audit_results_path: str,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        from myarchitec.common.pagination import DEFAULT_PAGE_LIMIT, paginate_items

        try:
            queue = build_review_queue(audit_results_path)
            if limit is None and cursor is None:
                return queue
            return {**queue, **paginate_items(queue["items"], cursor=cursor, limit=limit or DEFAULT_PAGE_LIMIT)}
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="export_remediation_issues",
        description=(
            "Exporte le plan de remédiation P0–P3 d'un `audit-results.json` vers Jira CSV, "
            "CSV générique ou GitHub Issues Markdown."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def export_remediation_issues_tool(
        audit_results_path: str,
        fmt: Literal["jira-csv", "csv", "github-md"] = "jira-csv",
        output_path: str | None = None,
        priorities: list[str] | None = None,
        quick_wins_only: bool = False,
    ) -> dict[str, Any]:
        try:
            res = export_remediation_issues_impl(
                audit_results_path=audit_results_path,
                fmt=fmt,
                output_path=output_path,
                priorities=priorities,
                quick_wins_only=quick_wins_only,
            )
            urls = build_served_report_urls(server, {"export": res.get("output_path")})
            if urls:
                res["report_urls"] = urls
            return res
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="review_dat_decision",
        description=(
            "Valide ou rejette une proposition d'ADR (`kind='adr'`, `decision='validate'|'reject'`) "
            "ou acquitte une divergence humaine (`kind='divergence'`) dans `dat-knowledge.json`, "
            "puis régénère `dat.md`, `dat.html` et `dat.docx`."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def review_dat_decision_tool(
        dat_knowledge_path: str,
        kind: Literal["adr", "divergence"],
        item_id: str,
        decision: Literal["validate", "reject", "ack"] = "validate",
        reviewer: str = "architect",
        justification: str = "",
    ) -> dict[str, Any]:
        from myarchitec.dat import reconcile_knowledge, render_dat_outputs
        from myarchitec.dat.models import ArchitectureKnowledgeModel, FactQualification

        try:
            dat_file = Path(dat_knowledge_path).expanduser().resolve()
            if not dat_file.is_file():
                raise AuditError(ErrorCode.VALIDATION_FAILED, f"Fichier dat-knowledge.json introuvable : '{dat_file}'.")
            model = ArchitectureKnowledgeModel.model_validate(json.loads(dat_file.read_text(encoding="utf-8")))
            if kind == "adr":
                idx = next((i for i, a in enumerate(model.adrs_proposed) if a.adr_id == item_id), None)
                if idx is None:
                    raise AuditError(ErrorCode.VALIDATION_FAILED, f"ADR proposée introuvable : '{item_id}'.")
                adr = model.adrs_proposed.pop(idx)
                if decision == "validate":
                    adr.status = "VALIDATED"
                    adr.qualification = FactQualification.DECLARED
                    adr.rationale = justification or f"Validée par {reviewer}"
                    model.adrs_validated.append(adr)
                elif decision == "reject":
                    model.generation_warnings.append(f"ADR {item_id} rejetée par {reviewer}")
                else:
                    raise AuditError(ErrorCode.INVALID_INPUT, f"Décision ADR invalide : '{decision}'.")
                reconcile_knowledge(model)
            else:
                div = next((d for d in model.divergences if d.divergence_id == item_id), None)
                if div is None:
                    raise AuditError(ErrorCode.VALIDATION_FAILED, f"Divergence introuvable : '{item_id}'.")
                div.requires_human_validation = False
                div.recommendation = f"{div.recommendation} [Acquitté par {reviewer}" + (f": {justification}]" if justification else "]")

            out_res = render_dat_outputs(model, dat_file.parent)
            urls = build_served_report_urls(server, out_res.get("generated_files") or {})
            if urls:
                out_res["report_urls"] = urls
            return {
                "component_id": model.component_id,
                "adrs_validated_count": len(model.adrs_validated),
                "adrs_proposed_count": len(model.adrs_proposed),
                "open_divergences_count": sum(1 for d in model.divergences if d.requires_human_validation),
                **out_res,
            }
        except AuditError as exc:
            return exc.to_dict()
        except (json.JSONDecodeError, ValidationError, ValueError, OSError) as exc:
            return AuditError(
                ErrorCode.VALIDATION_FAILED,
                f"Impossible de lire/valider dat-knowledge.json : {exc}",
            ).to_dict()

    @server.tool(
        name="get_architecture_choices",
        description=(
            "Liste les choix d'architecture d'un dossier, avec leurs options, ce qu'elles coûtent, ce qui arrive si rien ne change, et les correctifs proposés. "
            "À présenter à la personne qui décide. Avec `source_path`, `outdated` signale ceux dont le code cité a changé."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def get_architecture_choices_tool(output_dir: str, source_path: str | None = None, ref: str | None = None, pending_only: bool = False) -> dict[str, Any]:
        from myarchitec.report_mcp.choices import list_choices

        try:
            return list_choices(output_dir, source_path, ref=ref, pending_only=pending_only)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="decide_architecture_choice",
        description=(
            "Enregistre la décision d'une personne sur un choix d'architecture ou un correctif. À appeler seulement après sa réponse explicite, jamais de sa propre initiative. "
            "`option` : numéro de l'option retenue (1 pour un correctif), 0 pour écarter. `decided_by` : le nom de la personne. "
            "`reason` : sa raison, dans ses mots, vide si elle n'en a pas donné. Un choix déjà tranché demande `replace`. Aucun code n'est modifié."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def decide_architecture_choice_tool(output_dir: str, item_id: str, option: int, decided_by: str, reason: str = "", replace: bool = False) -> dict[str, Any]:
        from myarchitec.report_mcp.choices import record_decision

        try:
            return record_decision(output_dir, item_id, option, decided_by, reason, replace=replace)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="list_audits",
        description="Liste de façon paginée les audits et dossiers disponibles dans un répertoire de livrables.",
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def list_audits_tool(
        reports_dir: str = "./audit-output",
        cursor: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        from myarchitec.common.pagination import paginate_items

        try:
            projects = scan_reports_gallery(reports_dir)
            page = paginate_items(projects, cursor=cursor, limit=limit)
            return {
                "schema_version": "2.0",
                "reports_dir": str(Path(reports_dir).expanduser().resolve()),
                **page,
            }
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="get_audit_summary",
        description="Retourne une synthèse compacte et versionnée d'un `audit-results.json` (score, verdict CAT, top risques, limites).",
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def get_audit_summary_tool(audit_results_path: str) -> dict[str, Any]:
        from myarchitec.common.governance import compute_cat_verdict, evaluated_coverage, format_score
        from myarchitec.common.models import AuditResults

        try:
            target = Path(audit_results_path).expanduser().resolve()
            if not target.is_file():
                raise AuditError(ErrorCode.VALIDATION_FAILED, f"audit-results.json introuvable: '{target}'.")
            parsed = AuditResults.model_validate(json.loads(target.read_text(encoding="utf-8")))
            cat = compute_cat_verdict(parsed.compliance_matrix)
            score, score_label = format_score(parsed.summary)
            stats = parsed.summary.compliance_stats
            coverage = evaluated_coverage(parsed.summary.not_verifiable_rate, stats.evaluable)
            return {
                "schema_version": parsed.schema_version,
                "audit_id": parsed.audit_id,
                "project": parsed.metadata.project,
                "project_slug": parsed.metadata.project_slug,
                "commit": parsed.metadata.commit,
                "audit_date": parsed.metadata.audit_date.isoformat(),
                "referential": f"{parsed.metadata.referential} v{parsed.metadata.referential_version}",
                # Ce qu'il faut afficher : `overall_maturity` garde un chiffre même quand il ne veut rien dire.
                "score": score,
                "score_label": score_label,
                "coverage_pct": round(coverage * 100.0, 1),
                "overall_maturity": parsed.summary.overall_maturity.model_dump(mode="json"),
                "compliance_stats": parsed.summary.compliance_stats.model_dump(mode="json"),
                "findings_by_severity": parsed.summary.findings_by_severity.model_dump(mode="json"),
                "not_verifiable_rate": parsed.summary.not_verifiable_rate,
                "cat_verdict": cat.verdict,
                "cat_blocking_count": len(cat.entries),
                "cat_reserves": [{"reason": plural, "requirements": [e.req_id for e in entries]} for entries, _, plural in cat.reserves()],
                "top_risks": [r.model_dump(mode="json") for r in parsed.risks[:5]],
                "limitations": list(parsed.metadata.limitations),
            }
        except AuditError as exc:
            return exc.to_dict()
        except (json.JSONDecodeError, ValidationError, ValueError, OSError) as exc:
            return AuditError(
                ErrorCode.VALIDATION_FAILED,
                f"Fichier audit-results.json invalide ou illisible : {exc}",
            ).to_dict()

    @server.tool(
        name="get_component_context",
        description="Explore un composant du graphe AKM v2 (exigences STD-*, règles RG-*, constats, ADR, sources et éléments STALE).",
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def get_component_context_tool(
        output_dir: str,
        component_id: str | None = None,
    ) -> dict[str, Any]:
        try:
            root = Path(output_dir).expanduser().resolve()
            if not root.is_dir():
                raise AuditError(ErrorCode.VALIDATION_FAILED, f"Dossier introuvable: '{root}'.")
            ctx = build_component_context_index(root)
            if component_id:
                key = component_id.strip().lower()
                comps = ctx.get("components") or {}
                matched = comps.get(key) or next(
                    (v for k, v in comps.items() if k == key or str(v.get("name", "")).lower() == key),
                    None,
                )
                return {
                    "schema_version": ctx["schema_version"],
                    "project_name": ctx["project_name"],
                    "project_slug": ctx["project_slug"],
                    "commit": ctx["commit"],
                    "component": matched,
                    "available_components": sorted(comps.keys()),
                }
            return ctx
        except AuditError as exc:
            return exc.to_dict()
        except (json.JSONDecodeError, ValidationError, ValueError, OSError) as exc:
            return AuditError(
                ErrorCode.VALIDATION_FAILED,
                f"Contexte composant AKM v2 illisible : {exc}",
            ).to_dict()

    @server.tool(
        name="get_business_rules",
        description="Interroge de façon paginée les règles métier `RG-*` (et spécifications) depuis `spec-registry.json`.",
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def get_business_rules_tool(
        output_dir: str,
        domain: str | None = None,
        component: str | None = None,
        review_status: str | None = None,
        qualification: str | None = None,
        include_all_types: bool = False,
        cursor: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        from myarchitec.common.pagination import paginate_items

        try:
            reg_file = find_spec_registry(output_dir)
            if reg_file is None:
                raise AuditError(
                    ErrorCode.VALIDATION_FAILED,
                    f"Aucun spec-registry.json trouvé dans '{output_dir}'.",
                )
            reg = load_spec_registry(reg_file)
            filtered = []
            for it in reg.items:
                if not include_all_types and it.type.value != "business_rule":
                    continue
                if domain and (it.domain or "").lower() != domain.strip().lower():
                    continue
                if component and component.strip().lower() not in [c.lower() for c in it.linked_components]:
                    continue
                if review_status and it.human_review.status.value != review_status.strip().lower():
                    continue
                if qualification and it.qualification.value != qualification.strip().upper():
                    continue
                filtered.append(it.model_dump(mode="json"))
            page = paginate_items(filtered, cursor=cursor, limit=limit)
            return {
                "schema_version": reg.schema_version,
                "project_name": reg.project_name,
                "commit": reg.commit,
                **page,
            }
        except AuditError as exc:
            return exc.to_dict()
        except (json.JSONDecodeError, ValidationError, ValueError, OSError) as exc:
            return AuditError(
                ErrorCode.VALIDATION_FAILED,
                f"Registre spec-registry.json invalide ou illisible : {exc}",
            ).to_dict()

    @server.tool(
        name="get_documentation_impact",
        description="Calcule de façon déterministe les règles métier, exigences STD-*, ADR et sections arc42 devenus `STALE` sur un commit/PR, ainsi que les tables touchées et les risques sur les données (`data_impact`).",
        annotations=READ_ONLY_ANNOTATIONS,
    )
    async def get_documentation_impact_tool(
        repo_path: str,
        baseline_dir: str,
        base_ref: str | None = None,
        head_ref: str = "HEAD",
        current_audit_results_path: str | None = None,
        apply_stale: bool = False,
        output_dir: str | None = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        try:
            await emit_mcp_progress(ctx, 1, 2, "Calcul de l'impact architectural & documentaire (STALE)...")
            res = compute_documentation_impact(
                repo_path=repo_path,
                baseline_dir=baseline_dir,
                base_ref=base_ref,
                head_ref=head_ref,
                current_audit_results_path=current_audit_results_path,
                apply_stale=apply_stale,
                output_dir=output_dir,
            )
            res["markdown_summary"] = render_pr_impact_markdown(res)
            urls = build_served_report_urls(server, res.get("written_files") or {})
            if urls:
                res["report_urls"] = urls
            await emit_mcp_progress(ctx, 2, 2, "Analyse d'impact documentaire terminée.")
            return res
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="validate_dossier_consistency",
        description="Exécute les 6 contrôles de validation croisée inter-livrables (API↔Code, C4↔Code, Exigence↔Preuve, Word↔HTML↔JSON, Diff, Audit↔DAA↔DAT↔DEX).",
        annotations=READ_ONLY_ANNOTATIONS,
    )
    async def validate_dossier_consistency_tool(
        output_dir: str,
        source_path: str | None = None,
        baseline_dir: str | None = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        try:
            await emit_mcp_progress(ctx, 1, 2, "Exécution des 6 contrôles de validation croisée...")
            res = validate_dossier_consistency_impl(
                output_dir=output_dir,
                source_path=source_path,
                baseline_dir=baseline_dir,
            )
            await emit_mcp_progress(ctx, 2, 2, "Validation croisée terminée.")
            return res
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="build_architecture_graph",
        description=(
            "Construit (ou migre avec `migrate=True`) le graphe de connaissances unifié AKM v2 "
            "(`myarchitec-graph.json`) à partir d'un dossier d'audit/DAA/DAT/spécifications. "
            "`schema_version=2.0` écrit un graphe sans entités ni bases, pour un outil antérieur."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    async def build_architecture_graph_tool(
        output_dir: str,
        output_path: str | None = None,
        migrate: bool = False,
        schema_version: Literal["2.0", "2.1"] = "2.1",
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        try:
            action = "Migration" if migrate else "Construction"
            await emit_mcp_progress(ctx, 1, 2, f"{action} du graphe canonique AKM v2...")
            res = (
                migrate_dossier_to_graph(output_dir, output_path=output_path, schema_version=schema_version)
                if migrate
                else build_unified_graph(output_dir, output_path=output_path, write_file=True, schema_version=schema_version)
            )
            urls = build_served_report_urls(server, {"graph": res.get("graph_path")})
            if urls:
                res["report_urls"] = urls
            await emit_mcp_progress(ctx, 2, 2, "Graphe AKM v2 généré.")
            return res
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="get_audit_history",
        description=(
            "Retourne l'historique et les tendances multi-audits (maturité, deltas P0/P1, "
            "taux non vérifiable, éléments STALE) paginés par projet."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def get_audit_history_tool(
        reports_dir: str = "./audit-output",
        project_slug: str | None = None,
        include_svg: bool = False,
        cursor: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        from myarchitec.common.pagination import paginate_items

        try:
            raw = build_project_history(reports_dir, project_slug=project_slug)
            series = raw.get("series") or []
            if not include_svg:
                series = [{k: v for k, v in s.items() if k != "trend_svg"} for s in series]
            page = paginate_items(series, cursor=cursor, limit=limit)
            return {
                "schema_version": "2.0",
                "reports_root": raw["reports_root"],
                "projects_count": raw["projects_count"],
                **page,
            }
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="apply_batch_review",
        description=(
            "Applique un lot de décisions de revue humaine (jusqu'à 200 items : constats, "
            "exigences, règles métier spec_item) sur un `audit-results.json` et retourne la file mise à jour."
        ),
        annotations=OUTPUT_WRITE_ANNOTATIONS,
    )
    def apply_batch_review_tool(
        audit_results_path: str,
        items: list[dict[str, Any]],
    ) -> dict[str, Any]:
        try:
            if not isinstance(items, list) or not items:
                raise AuditError(ErrorCode.VALIDATION_FAILED, "Le paramètre `items` doit contenir au moins une décision.")
            if len(items) > 200:
                raise AuditError(ErrorCode.VALIDATION_FAILED, "Lot trop volumineux (maximum 200 décisions par appel).")
            target = Path(audit_results_path).expanduser().resolve()
            if not target.is_file():
                raise AuditError(ErrorCode.VALIDATION_FAILED, f"audit-results.json introuvable: '{target}'.")

            applied_count = 0
            errors: list[dict[str, Any]] = []
            last_queue: dict[str, Any] | None = None
            for item in items:
                if not isinstance(item, dict):
                    continue
                try:
                    last_queue = apply_review_decision(target, item)
                    applied_count += 1
                except AuditError as exc:
                    errors.append({"id": item.get("id"), "kind": item.get("kind"), "message": exc.message})
            if last_queue is None:
                last_queue = build_review_queue(target)
            return {
                "applied_count": applied_count,
                "errors": errors,
                "queue": last_queue,
            }
        except AuditError as exc:
            return exc.to_dict()


def create_server(allow_exec: bool = False) -> MCPServer:
    """Construit l'instance `MCPServer` pour le référentiel, les preuves et les rapports."""
    from myarchitec.unified_mcp.resources_prompts import register_resources_and_prompts

    server = MCPServer(
        name="myarchitec-report-mcp",
        version=__version__,
        instructions=(
            "Serveur MCP de gestion des référentiels, bootstrap, preuves vérifiables, "
            "validation QA et génération des livrables (.docx, .json, .md) dans audit-output/. " + READ_FIRST
        ),
    )
    register_tools(server, allow_exec=allow_exec, include_server_info=True)
    register_resources_and_prompts(server)
    explain_tool_failures(server)
    compact_tool_results(server)
    register_health_route(server, get_server_info)
    return server


def main(argv: list[str] | None = None) -> None:
    """Lance le serveur MCP (`stdio`, `streamable-http` ou `sse`)."""
    parser = argparse.ArgumentParser(description="Serveur MCP myarchitec-report-mcp")
    add_transport_args(parser)
    args = parser.parse_args(argv)
    server = create_server()
    run_mcp_server(server, args)


if __name__ == "__main__":
    main()
