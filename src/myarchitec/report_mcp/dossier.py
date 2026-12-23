"""Orchestrateur de dossier complet (Audit d'architecture + Spécifications + Portail HTML + Index)."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import date
import json
import os
from pathlib import Path
import re
from typing import Any, Literal

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.governance import format_score
from myarchitec.common.project import use_project
from myarchitec.common.redaction import contains_unredacted_secret
from myarchitec.common.workspace import prepare_output_dir

from .cross_validator import validate_dossier_consistency
from .dossier_front import write_dossier_front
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
    with use_project(source_path, output_dirs=(Path(output_dir),)) if source_path is not None else nullcontext():
        return _build_project_dossier(output_dir, specs_dir=specs_dir, audit_results_path=audit_results_path,
                                      project_name=project_name, convert_pdf=convert_pdf, audience=audience, source_path=source_path,
                                      baseline_dir=baseline_dir, strict_cross_validation=strict_cross_validation)


def _build_project_dossier(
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

    def _rel_link(target_p: Path) -> str:
        return os.path.relpath(target_p, out).replace("\\", "/")

    # Rédaction de dossier-index.md (point d'entrée unique, ordonné selon le parcours en 6 étapes)
    lines = [
        f"# Dossier d'ingénierie logicielle — {resolved_proj}",
        "",
        f"- **Date de consolidation :** `{date.today().isoformat()}`",
        f"- **Identifiant unifié (`project_slug`) :** `{resolved_slug}`",
    ]
    if audit_data:
        score_val, score_lbl = format_score(audit_data.get("summary") or {})
        lines.append(
            f"- **Audit d'architecture (`{audit_data.get('audit_id')}`) :** `{score_val}` ({score_lbl})"
        )

    # Étape 1 — Spécifications fonctionnelles, techniques & exports SI
    if spec_res and resolved_specs is not None:
        st = spec_res["stats"]
        docx_p = Path(spec_res["docx_path"])
        lines.extend(
            [
                "",
                "## 1. Spécifications fonctionnelles, techniques & exports SI",
                "",
                f"- **Couverture :** `{st['feat_count']}` FEAT · `{st['uc_count']}` UC · `{st['rg_count']}` RG · `{st['citations_verified']}/{st['citations_total']}` citations vérifiées",
                f"- **Dossier Word (.docx) :** [`{_rel_link(docx_p)}`]({_rel_link(docx_p)})",
            ]
        )
        if spec_res.get("html_path"):
            hp = Path(spec_res["html_path"])
            lines.append(f"- **Tableau de bord HTML Specs :** [`{_rel_link(hp)}`]({_rel_link(hp)})")
        _spec_doc_labels = {
            "01-project-overview.md": "Vue d'ensemble (01)",
            "02-functional-specifications.md": "Spécifications fonctionnelles (02)",
            "03-technical-specifications.md": "Spécifications techniques (03)",
        }
        for fn in SPEC_FILENAMES:
            fp = resolved_specs / fn
            lbl_doc = _spec_doc_labels.get(fn, "Document source")
            lines.append(f"- **{lbl_doc} :** [`{_rel_link(fp)}`]({_rel_link(fp)})")
        trace_p = resolved_specs / "spec-traceability.json"
        if trace_p.is_file():
            lines.append(f"- **Traçabilité QA :** [`{_rel_link(trace_p)}`]({_rel_link(trace_p)})")
        for lbl, fname in (
            ("Contrat OpenAPI 3.1", "openapi-inferred.yaml"),
            ("Modèle Structurizr C4", "workspace.dsl"),
            ("Architecture FINOS CALM", "calm.json"),
            ("Backstage TechDocs", "techdocs/mkdocs.yml"),
        ):
            cand_exp = next((p for p in (resolved_specs / fname, out / fname) if p.is_file()), None)
            if cand_exp is not None:
                lines.append(f"- **{lbl} :** [`{_rel_link(cand_exp)}`]({_rel_link(cand_exp)})")

    # Architecture applicative (DAA), si elle a été générée
    daa_md = next((p for p in (out / "daa" / "daa.md", out / "daa.md") if p.is_file()), None)
    if daa_md is not None:
        lines.extend(["", "## 2. Architecture applicative (DAA)", "",
                      f"- **Dossier d'architecture applicative :** [`{_rel_link(daa_md)}`]({_rel_link(daa_md)})"])
        daa_html = daa_md.with_name("daa.html")
        if daa_html.is_file():
            lines.append(f"- **Portail HTML (schémas, recherche, fiches des entités) :** [`{_rel_link(daa_html)}`]({_rel_link(daa_html)})")
        daa_docx = daa_md.with_name("daa.docx")
        if daa_docx.is_file():
            lines.append(f"- **Dossier Word (.docx) :** [`{_rel_link(daa_docx)}`]({_rel_link(daa_docx)})")
        daa_json = daa_md.with_name("daa-knowledge.json")
        if daa_json.is_file():
            lines.append(f"- **Faits et preuves (JSON) :** [`{_rel_link(daa_json)}`]({_rel_link(daa_json)})")

    # Étape 2 — Auto-DAT arc42 (détection automatique)
    dat_links: list[str] = []
    for lbl, cands in (
        ("Portail HTML Auto-DAT (C4 interactif)", [out / "dat" / "dat.html", out / "dat.html"]),
        ("Dossier Word (.docx)", [out / "dat" / "dat.docx", out / "dat.docx"]),
        ("DAT Markdown (arc42)", [out / "dat" / "dat.md", out / "dat.md"]),
        ("Modèle AKM DAT JSON", [out / "dat" / "dat-knowledge.json", out / "dat-knowledge.json"]),
    ):
        found_dat = next((p for p in cands if p.is_file()), None)
        if found_dat is not None:
            dat_links.append(f"- **{lbl} :** [`{_rel_link(found_dat)}`]({_rel_link(found_dat)})")
    for adr_dir in (out / "dat" / "adr", out / "adr"):
        if adr_dir.is_dir() and any(adr_dir.glob("ADR-*.md")):
            dat_links.append(f"- **Décisions d'architecture (ADR MADR) :** [`{_rel_link(adr_dir)}/`]({_rel_link(adr_dir)}/)")
            break
    if dat_links:
        lines.extend(["", "## 2. Dossier d'Architecture Technique (Auto-DAT arc42)", "", *dat_links])

    # Dossier d'exploitation (DEX), s'il a été généré
    dex_dir = next((p for p in (out / "dex", out) if (p / "dex.md").is_file()), None)
    if dex_dir is not None:
        lines.extend(["", "## 2. Dossier d'exploitation (DEX)", ""])
        for lbl, fname in (("Portail HTML (astreinte, recherche, commandes)", "dex.html"), ("Dossier Word (.docx)", "dex.docx"), ("Markdown", "dex.md"),
                           ("Faits, note et points bloquants (JSON)", "dex-knowledge.json"), ("Données d'exploitation à compléter", "myarchitec.dex.yml")):
            if (dex_dir / fname).is_file():
                rel = _rel_link(dex_dir / fname)
                lines.append(f"- **{lbl} :** [`{rel}`]({rel})")

    # Étape 3 — Audit d'architecture
    if audit_data:
        lines.extend(["", "## 3. Livrables Audit d'architecture", ""])
        docx_lbl = "Synthèse exécutive Word (.docx)" if audience == "executive" else "Rapport Word (.docx)"
        for key, lbl in (("docx", docx_lbl), ("pdf", "Rapport PDF"), ("html", "Portail HTML unifié"), ("md", "Synthèse Markdown")):
            if audit_res and key in audit_res.get("generated_files", {}):
                rel = _rel_link(Path(audit_res["generated_files"][key]))
                lines.append(f"- **{lbl} :** [`{rel}`]({rel})")
        lines.append("- **Source JSON v1.2 :** [`audit-results.json`](audit-results.json)")
        for lbl, fname in (
            ("Fiche de revue contradictoire", "human-review.yml"),
            ("Plan d'actions GitHub Issues", "remediation-issues.md"),
        ):
            extra_p = out / fname
            if extra_p.is_file():
                lines.append(f"- **{lbl} :** [`{fname}`]({fname})")

    # Étape 4 — Graphe AKM v2 & Validation croisée
    if graph_res.get("graph_path"):
        g_rel = _rel_link(Path(graph_res["graph_path"]))
        gs = graph_res["stats"]
        lines.extend(
            [
                "",
                "## 4. Graphe de connaissances unifié (AKM v2) & Validation croisée",
                "",
                f"- **Graphe canonique JSON :** [`{g_rel}`]({g_rel}) (`{gs['nodes_total']}` nœuds · `{gs['edges_total']}` arêtes)",
            ]
        )
    else:
        lines.extend(["", "## 4. Validation croisée inter-livrables", ""])
    if spec_reg_candidate and spec_reg_candidate.is_file():
        reg_rel = _rel_link(spec_reg_candidate)
        lines.append(f"- **Registre des fonctionnalités et règles (JSON) :** [`{reg_rel}`]({reg_rel})")

    cv_sum = cross_val["summary"]
    lines.append(
        f"- **Statut QA croisée :** `{'VALIDE' if cross_val['valid'] else 'ÉCHEC'}` "
        f"(`{cv_sum['passed']}` contrôles réussis · `{cv_sum['failed']}` échecs · `{cv_sum['skipped']}` ignorés)"
    )
    lines += [f"  - Contradiction : {e['message']}" for e in cross_val["errors"][:10]]
    lines += [f"  - À vérifier : {w}" for w in cross_val["warnings"][:5]]

    # Étape 5 — Topologie & Flux Kafka (détection automatique + rafraîchissement barre croisée offline)
    kafka_links: list[str] = []
    kf_json_p = out / "work" / "kafka-flow.json"
    if kf_json_p.is_file():
        try:
            kf_data = json.loads(kf_json_p.read_text(encoding="utf-8"))
            kafka_links.append(
                f"- **Couverture Kafka :** `{len(kf_data.get('services') or [])}` service(s) · "
                f"`{len(kf_data.get('topics') or [])}` topic(s) nommé(s) · "
                f"`{len(kf_data.get('consumer_groups') or [])}` groupe(s) · "
                f"`{len(kf_data.get('unresolved') or [])}` appel(s) non résolu(s)"
            )
            kf_html_p = out / "kafka-flow.html"
            if kf_html_p.is_file():
                from myarchitec.repo_mcp.kafka_flow import render_kafka_flow_html
                from myarchitec.report_mcp.portal_theme import render_portal_cross_nav

                has_png = (out / "evidence" / "diagrams" / "kafka-flow.png").is_file()
                kf_html_p.write_text(
                    render_kafka_flow_html(
                        kf_data,
                        png_rel="evidence/diagrams/kafka-flow.png" if has_png else None,
                        cross_nav_html=render_portal_cross_nav("kafka", kf_html_p),
                    ),
                    encoding="utf-8",
                )
        except (OSError, ValueError):
            pass
    for lbl, cand_k in (
        ("Synthèse HTML Flux Kafka", out / "kafka-flow.html"),
        ("Synthèse Markdown Flux Kafka", out / "kafka-flow.md"),
        ("Diagramme PNG Flux Kafka", out / "evidence" / "diagrams" / "kafka-flow.png"),
        ("Diagramme Mermaid Flux Kafka", out / "evidence" / "diagrams" / "kafka-flow.mmd"),
        ("Graphe Graphviz DOT", out / "evidence" / "diagrams" / "kafka-flow.dot"),
        ("Données JSON Flux Kafka", kf_json_p),
    ):
        if cand_k.is_file():
            kafka_links.append(f"- **{lbl} :** [`{_rel_link(cand_k)}`]({_rel_link(cand_k)})")
    if kafka_links:
        lines.extend(["", "## 5. Topologie & Flux Kafka", "", *kafka_links])

    for w in cross_val["warnings"]:
        lines.append(f"- Avertissement : {w}")

    # Étape 5 — Impact PR continu (si présent)
    pr_md = out / "pr-impact.md"
    if pr_md.is_file():
        lines.extend(["", "## 5. Impact PR continu (`STALE`)", "", "- **Rapport d'impact PR :** [`pr-impact.md`](pr-impact.md)"])

    if coherence["warnings"]:
        lines.extend(["", "## Points d'attention de cohérence", ""])
        for w in coherence["warnings"]:
            lines.append(f"- {w}")

    # Numérotation continue : une rubrique absente (la spécification est optionnelle) ne laisse pas de trou.
    rank = 0
    for i, line in enumerate(lines):
        if re.match(r"## \d+\. ", line):
            rank += 1
            lines[i] = re.sub(r"^## \d+\. ", f"## {rank}. ", line)
    front = write_dossier_front(out, resolved_proj)
    if front:
        at = next(i for i, line in enumerate(lines) if line.startswith("## "))
        intro = ["## À lire d'abord", ""]
        for key, label in (("synthesis", "Synthèse d'une page"), ("news", "Quoi de neuf depuis le dossier précédent"), ("questions", "Questions ouvertes, par destinataire")):
            links = " · ".join(f"[`{_rel_link(Path(front[k]))}`]({_rel_link(Path(front[k]))})" for k in (f"{key}_docx", f"{key}_md") if k in front)
            if not links:
                continue
            intro.append(f"- **{label} :** {links}")
        if "answers" in front:
            intro.append(f"- **Réponses à compléter :** [`{Path(front['answers']).name}`]({Path(front['answers']).name})")
        lines[at:at] = [*intro, ""]
    index_content = "\n".join(lines) + "\n"
    leaked = contains_unredacted_secret(index_content)
    if leaked:
        raise AuditError(
            ErrorCode.SECRET_EXPOSURE_BLOCKED,
            f"Secret non masqué détecté dans dossier-index.md: {', '.join(leaked)}.",
        )

    index_path = out / "dossier-index.md"
    index_path.write_text(index_content, encoding="utf-8")
    from myarchitec.report_mcp.portal_theme import refresh_portal_navs

    refresh_portal_navs(out)

    return {
        "project_name": resolved_proj,
        "project_slug": resolved_slug,
        "output_dir": str(out),
        "index_path": str(index_path),
        "front": front,
        "graph_path": graph_res.get("graph_path"),
        "graph_stats": graph_res.get("stats"),
        "cross_validation": cross_val,
        "coherence": coherence,
        "audit": audit_res,
        "specs": spec_res,
    }
