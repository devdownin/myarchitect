"""Orchestrateur de dossier complet (Audit d'architecture + Spécifications + Portail HTML + Index)."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
from typing import Any, Literal

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.redaction import contains_unredacted_secret
from myarchitec.common.workspace import prepare_output_dir

from .cross_validator import validate_dossier_consistency
from .graph_builder import build_unified_graph
from .report_generator import generate_report
from .spec_docx_generator import SPEC_FILENAMES, generate_spec_docx


def _check_coherence(
    audit_data: dict[str, Any] | None,
    specs_dir: Path | None,
    resolved_slug: str,
) -> dict[str, Any]:
    checks: dict[str, Any] = {
        "aligned_project_slug": resolved_slug,
        "commit_match": None,
        "warnings": [],
    }
    if audit_data and specs_dir and (specs_dir / "01-project-overview.md").is_file():
        meta = audit_data.get("metadata") or {}
        audit_commit = str(meta.get("commit") or meta.get("directory_sha256") or "").strip()
        if audit_commit.lower().startswith("sha256:"):
            audit_commit = audit_commit[7:].strip()
        overview = (specs_dir / "01-project-overview.md").read_text(encoding="utf-8", errors="replace")
        if audit_commit and len(audit_commit) >= 7:
            checks["commit_match"] = audit_commit[:8] in overview
            if not checks["commit_match"]:
                checks["warnings"].append(
                    f"Le commit de l'audit ({audit_commit[:8]}) n'apparaît pas dans `01-project-overview.md`."
                )
    return checks


def build_project_dossier(
    output_dir: str | Path,
    specs_dir: str | Path | None = None,
    audit_results_path: str | Path | None = None,
    project_name: str | None = None,
    convert_pdf: bool = False,
    audience: Literal["full", "executive"] = "full",
    source_path: str | Path | None = None,
    baseline_dir: str | Path | None = None,
    strict_cross_validation: bool = True,
) -> dict[str, Any]:
    """Synchronise, valide et regénère un dossier unifié Audit + Spécifications + Portail HTML + Index."""
    out = prepare_output_dir(Path(output_dir), create_evidence=False, create_work=False)

    resolved_audit: Path | None = None
    if audit_results_path:
        cand = Path(audit_results_path).expanduser().resolve()
        if not cand.is_file():
            raise AuditError(ErrorCode.INVALID_INPUT, f"Fichier audit-results.json introuvable: '{cand}'.")
        resolved_audit = cand
    elif (out / "audit-results.json").is_file():
        resolved_audit = (out / "audit-results.json").resolve()

    resolved_specs: Path | None = None
    if specs_dir:
        cand_s = Path(specs_dir).expanduser().resolve()
        if cand_s.is_dir():
            resolved_specs = cand_s
    elif (out / "specs").is_dir():
        resolved_specs = (out / "specs").resolve()

    if resolved_audit is None and resolved_specs is None:
        raise AuditError(
            ErrorCode.INVALID_INPUT,
            f"Aucun `audit-results.json` ni dossier `specs/` trouvé dans '{out}'.",
        )

    audit_data: dict[str, Any] | None = None
    if resolved_audit is not None:
        audit_data = json.loads(resolved_audit.read_text(encoding="utf-8"))

    specs_ready = bool(
        resolved_specs and all((resolved_specs / fn).is_file() for fn in SPEC_FILENAMES)
    )

    spec_res: dict[str, Any] | None = None
    if specs_ready and resolved_specs is not None:
        spec_res = generate_spec_docx(
            output_dir=resolved_specs,
            project_name=project_name,
            audit_results_path=resolved_audit,
            convert_pdf=convert_pdf,
            generate_html=True,
        )

    audit_res: dict[str, Any] | None = None
    if resolved_audit is not None:
        audit_res = generate_report(
            audit_results_path=resolved_audit,
            output_dir=out,
            formats=("docx", "md", "html"),
            convert_pdf=convert_pdf,
            project_name_override=project_name,
            audience=audience,
        )

    resolved_proj = (
        project_name
        or (audit_data or {}).get("metadata", {}).get("project")
        or (spec_res or {}).get("project_name")
        or out.name
    )
    resolved_slug = (
        (audit_data or {}).get("metadata", {}).get("project_slug")
        or (spec_res or {}).get("project_slug")
        or out.name
    )

    coherence = _check_coherence(audit_data, resolved_specs, resolved_slug)

    spec_reg_candidate = (resolved_specs / "spec-registry.json") if resolved_specs else None
    spec_trace_candidate = (resolved_specs / "spec-traceability.json") if resolved_specs else None
    graph_res = build_unified_graph(
        out,
        audit_results_path=resolved_audit,
        spec_registry_path=spec_reg_candidate if (spec_reg_candidate and spec_reg_candidate.is_file()) else None,
        spec_traceability_path=spec_trace_candidate if (spec_trace_candidate and spec_trace_candidate.is_file()) else None,
        write_file=True,
    )

    cross_val = validate_dossier_consistency(
        out,
        source_path=source_path,
        baseline_dir=baseline_dir,
        audit_results_path=resolved_audit,
        specs_dir=resolved_specs,
    )
    if strict_cross_validation and not cross_val["valid"]:
        msgs = "; ".join(e["message"] for e in cross_val["errors"][:5])
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Validation croisée du dossier échouée ({len(cross_val['errors'])} erreur(s)): {msgs}",
            {"cross_validation": cross_val},
        )

    # Rédaction de dossier-index.md (point d'entrée unique)
    lines = [
        f"# Dossier d'ingénierie logicielle — {resolved_proj}",
        "",
        f"- **Date de consolidation :** `{date.today().isoformat()}`",
        f"- **Identifiant unifié (`project_slug`) :** `{resolved_slug}`",
    ]
    if audit_data:
        mat = audit_data.get("summary", {}).get("overall_maturity", {})
        lines.extend(
            [
                f"- **Audit d'architecture (`{audit_data.get('audit_id')}`) :** score `{mat.get('score_0_100')}/100` (niveau `{mat.get('level')}`)",
                "",
                "## Livrables Audit d'architecture",
                "",
            ]
        )
        docx_lbl = "Synthèse exécutive Word (.docx)" if audience == "executive" else "Rapport Word (.docx)"
        for key, lbl in (("docx", docx_lbl), ("pdf", "Rapport PDF"), ("html", "Portail HTML unifié (Audit + Specs)"), ("md", "Synthèse Markdown")):
            if audit_res and key in audit_res.get("generated_files", {}):
                rel = Path(audit_res["generated_files"][key]).name
                lines.append(f"- **{lbl} :** [`{rel}`]({rel})")
        lines.append("- **Source JSON v1.2 :** [`audit-results.json`](audit-results.json)")

    if spec_res and resolved_specs is not None:
        st = spec_res["stats"]
        rel_dir = resolved_specs.name if resolved_specs.parent == out else str(resolved_specs)
        docx_name = Path(spec_res["docx_path"]).name
        lines.extend(
            [
                "",
                "## Livrables Spécifications fonctionnelles & techniques",
                "",
                f"- **Couverture :** `{st['feat_count']}` FEAT · `{st['uc_count']}` UC · `{st['rg_count']}` RG · `{st['citations_verified']}/{st['citations_total']}` citations vérifiées",
                f"- **Dossier Word (.docx) :** [`{rel_dir}/{docx_name}`]({rel_dir}/{docx_name})",
            ]
        )
        if spec_res.get("html_path"):
            h_name = Path(spec_res["html_path"]).name
            lines.append(f"- **Tableau de bord HTML Specs :** [`{rel_dir}/{h_name}`]({rel_dir}/{h_name})")
        for fn in SPEC_FILENAMES:
            lines.append(f"- **Document source :** [`{rel_dir}/{fn}`]({rel_dir}/{fn})")
        lines.append(f"- **Traçabilité QA :** [`{rel_dir}/spec-traceability.json`]({rel_dir}/spec-traceability.json)")

    if graph_res.get("graph_path"):
        g_name = Path(graph_res["graph_path"]).name
        gs = graph_res["stats"]
        lines.extend(
            [
                "",
                "## Graphe de connaissances unifié (AKM v2)",
                "",
                f"- **Graphe canonique JSON :** [`{g_name}`]({g_name}) (`{gs['nodes_total']}` nœuds · `{gs['edges_total']}` arêtes)",
            ]
        )

    cv_sum = cross_val["summary"]
    lines.extend(
        [
            "",
            "## Validation croisée inter-livrables",
            "",
            f"- **Statut QA :** `{'VALIDE' if cross_val['valid'] else 'ÉCHEC'}` "
            f"(`{cv_sum['passed']}` contrôles réussis · `{cv_sum['failed']}` échecs · `{cv_sum['skipped']}` ignorés)",
        ]
    )
    for w in cross_val["warnings"]:
        lines.append(f"- Avertissement : {w}")

    if coherence["warnings"]:
        lines.extend(["", "## Points d'attention de cohérence", ""])
        for w in coherence["warnings"]:
            lines.append(f"- {w}")

    index_content = "\n".join(lines) + "\n"
    leaked = contains_unredacted_secret(index_content)
    if leaked:
        raise AuditError(
            ErrorCode.SECRET_EXPOSURE_BLOCKED,
            f"Secret non masqué détecté dans dossier-index.md: {', '.join(leaked)}.",
        )

    index_path = out / "dossier-index.md"
    index_path.write_text(index_content, encoding="utf-8")

    return {
        "project_name": resolved_proj,
        "project_slug": resolved_slug,
        "output_dir": str(out),
        "index_path": str(index_path),
        "graph_path": graph_res.get("graph_path"),
        "graph_stats": graph_res.get("stats"),
        "cross_validation": cross_val,
        "coherence": coherence,
        "audit": audit_res,
        "specs": spec_res,
    }
