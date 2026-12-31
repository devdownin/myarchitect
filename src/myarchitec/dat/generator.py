"""Générateur multi-formats du Dossier d'Architecture Technique (DAT arc42) depuis l'AKM."""

from __future__ import annotations

from collections.abc import Sequence
import html
import json
from pathlib import Path
import re
from typing import Any, Literal

import yaml

from myarchitec.common.application_story import story_sections
from myarchitec.common.architecture_judgment import Judgment, choices_markdown, fixes_markdown, tradeoffs_markdown
from myarchitec.common.code_notes import DOCUMENT_KINDS, render_notes, stale_line
from myarchitec.common.dossier_text import dossier_texts, still_written
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.french import count, settle_plurals
from myarchitec.common.paths import resolve_project_root
from myarchitec.common.project import current_project, use_project
from myarchitec.common.redaction import contains_unredacted_secret, html_secret_error, redact_structure
from myarchitec.repo_mcp.support_table import support_notes, support_rows
from myarchitec.common.workspace import prepare_output_dir

from .c4_builder import render_c4_svg
from .block_facts import names
from .c4_builder import STATUS_FR
from .code_reading import carry_read_adrs, chapter_markdown, placed_notes, proof, reading_notice
from .knowledge_builder import build_architecture_knowledge, reconcile_knowledge, uncovered_chapters
from .models import ArchitectureKnowledgeModel, RiskItemDat, RuntimeWorkload
from .runtime_topology import DEV_PLATFORMS, ONE_SHOT, PLATFORMS_FR, TOOLCHAIN
from .template_engine import render_dat_template

MAX_WORKLOAD_ROWS = 40
DAT_FORMATS = ("md", "html", "json", "docx")
DEFAULT_TEMPLATE_REL = "templates/dat-arc42.v1.md.hbs"


def default_dat_template_path() -> Path:
    return resolve_project_root(__file__, 3) / DEFAULT_TEMPLATE_REL


def _sanitize_md_table_cells(obj: Any) -> Any:
    """Nettoie récursivement les retours à la ligne et `|` dans les cellules de tableaux DAT."""
    if isinstance(obj, str):
        cleaned = re.sub(r"\r?\n+", " ", obj).strip()
        return re.sub(r"(?<!\\)\|", r"\\|", cleaned)
    if isinstance(obj, list):
        return [_sanitize_md_table_cells(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _sanitize_md_table_cells(v) for k, v in obj.items()}
    return obj


# Le JSON garde les codes du modèle ; le lecteur, lui, lit des mots.
LEVELS_FR = {"critical": "critique", "high": "élevée", "medium": "moyenne", "low": "faible"}
CATEGORIES_FR = {"git_vs_deployment": "code et déploiement", "stale_source": "source périmée", "unvalidated_mapping": "correspondance à valider",
                 "ambiguous_mapping": "correspondance ambiguë", "missing_info": "information manquante", "security_gap": "sécurité",
                 "dex_gap": "exploitation", "inferred_unconfirmed": "déduction à confirmer"}
SOURCES_FR = {"directory-name": "nom du dossier", "manifestes-build": "manifestes de build", "repository_inventory": "inventaire du dépôt",
              "dependency_graph": "graphe des dépendances", "discover_project_topology": "structure du dépôt", "non-documente": "non documenté"}
SCENARIOS_FR = {"async": "asynchrone", "nominal": "nominal", "error": "erreur"}


BADGES_FR = {**STATUS_FR, "UNKNOWN": "inconnu", "STALE": "périmé", "CONFLICT": "contradiction"}
COMPLETENESS_FR = {"COMPLETE": "complet", "PARTIAL": "partiel", "NEEDS_REVIEW": "à relire"}


def _worded(data: dict[str, Any]) -> None:
    for key in ("facts", "constraints", "architecture_strategy"):
        for x in data[key]:
            source = str(x["provenance"].get("source") or "")
            x["provenance"] = {**x["provenance"], "source": SOURCES_FR.get(source, source)}
    for x in data["dynamics"]:
        x["kind"], x["participants"] = SCENARIOS_FR.get(x["kind"], x["kind"]), names(x["participants"], 8)
    for x in data["sources"]:
        x["last_sync_at"] = str(x["last_sync_at"] or "")[:10]
    for x in data["divergences"]:
        gap = [f"déclaré `{x['declared_value']}`"] if x.get("declared_value") else []
        x["gap"] = ", ".join([*gap, *([f"observé `{x['observed_value']}`"] if x.get("observed_value") else [])])
        x["proof"] = ", ".join(f"`{e}`" for e in x["evidence_refs"][:3])
        x["severity"], x["category"] = LEVELS_FR[x["severity"]], CATEGORIES_FR.get(x["category"], x["category"])
    for x in data["risks"]:
        x["criticality"], x["probability"] = LEVELS_FR[x["criticality"]], LEVELS_FR[x["probability"]]
        proof = ", ".join(f"`{e}`" for e in x["evidence_refs"][:3])
        x["told"] = (f"{x['impact']} {x['recommendation']}" + (f" Preuve : {proof}." if proof else "") if x["source"] == "audit"
                     else f"voir `{x['risk_id'].replace('RISK-', 'DIV-')}` au § 11.1")


def _established_only(data: dict[str, Any]) -> dict[str, Any]:
    """Lignes que le dépôt établit. Le reste est dans les questions ouvertes, et entier dans le JSON."""

    def known(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [x for x in rows if x.get("qualification") != "UNKNOWN"]

    dex = data["quality_dex"]
    return {
        "facts": known(data["facts"]), "constraints": known(data["constraints"]),
        "architecture_strategy": known(data["architecture_strategy"]), "dynamics": known(data["dynamics"]),
        "security": {**data["security"], "axes": known(data["security"]["axes"])},
        "quality_dex": {**dex, "observed_metrics": known(dex["observed_metrics"])},
        "criticality_known": (data.get("business_criticality") or {}).get("qualification") not in (None, "UNKNOWN"),
    }


def _platforms(workloads: Sequence[RuntimeWorkload]) -> str:
    return " et ".join(dict.fromkeys(PLATFORMS_FR[w.platform].split(",")[0] for w in workloads))


def _runtime_view(model: ArchitectureKnowledgeModel) -> dict[str, Any] | None:
    """Déploiement déclaré, prêt pour le gabarit : la cible d'exploitation d'abord, Compose résumé s'il y en a une autre."""
    topo = model.runtime
    if topo is None:
        return None
    severity = {"high": "élevée", "medium": "moyenne", "low": "faible"}
    main = [w for w in topo.workloads if w.platform not in DEV_PLATFORMS] or topo.workloads
    dev = [w for w in topo.workloads if w.platform in DEV_PLATFORMS] if main is not topo.workloads else []
    roles = {"application": "application", "database": "données", "broker": "messages", "platform": "outillage"}
    rows = [{
        "name": w.name, "kind": w.kind if w.kind in (ONE_SHOT, TOOLCHAIN) else f"{w.kind}, {roles[w.role]}", "target": w.environment or w.namespace or "non précisé",
        "image": ", ".join(w.images), "count": w.autoscaling or (str(w.replicas) if w.replicas is not None else "non lu" if w.platform.startswith("aspire") else "1 (défaut)"),
        "probes": ", ".join(w.probes) or ("non lu" if w.platform.startswith("aspire") else "aucune"), "needs": ", ".join(d.target for d in w.depends_on) or "–",
        "evidence": w.evidence, "qualification": w.qualification.value,
    } for w in sorted(main, key=lambda w: (w.kind in (ONE_SHOT, TOOLCHAIN), list(roles).index(w.role), w.environment or "", w.name))]
    exposures = [{
        "name": e.name, "kind": e.kind, "hosts": ", ".join(e.hosts) or ", ".join(e.ports) or "–", "tls": "oui" if e.tls else "non",
        "targets": ", ".join(e.targets) or "–", "evidence": e.evidence} for e in topo.exposures if e.external]
    findings = [{**f.model_dump(mode="json"), "severity": severity[f.severity], "evidence": ", ".join(f"`{x}`" for x in f.evidence[:3])}
                for f in topo.findings]
    names = list(dict.fromkeys(w.name for w in dev))
    view = _sanitize_md_table_cells({"workloads": rows[:MAX_WORKLOAD_ROWS], "exposures": exposures, "findings": findings})
    return {
        **view, "diagrams": [d.model_dump(mode="json") for d in model.c4_diagrams if d.level == "deployment"],
        "more": str(len(rows) - MAX_WORKLOAD_ROWS) if len(rows) > MAX_WORKLOAD_ROWS else "",
        "dev_only": _platforms(topo.workloads) if topo.workloads and all(w.platform in DEV_PLATFORMS for w in topo.workloads) else "",
        "charts": ", ".join(topo.unrendered_charts) if all(w.platform in DEV_PLATFORMS for w in topo.workloads) else "",
        "dev_name": _platforms(dev), "dev_summary": f"{len(names)} service(s) : " + ", ".join(names[:12]) + ("…" if len(names) > 12 else "") if names else "",
        "limits": topo.limits,
    }


def _build_template_context(model: ArchitectureKnowledgeModel) -> dict[str, Any]:
    data = model.model_dump(mode="json")
    for table_key in (
        "facts",
        "constraints",
        "containers",
        "dynamics",
        "adrs_validated",
        "adrs_proposed",
        "divergences",
        "risks",
        "sources",
        "glossary",
    ):
        if table_key in data and data[table_key]:
            data[table_key] = _sanitize_md_table_cells(data[table_key])
    if isinstance(data.get("security"), dict) and data["security"].get("axes"):
        data["security"]["axes"] = _sanitize_md_table_cells(data["security"]["axes"])
    data["kafka_clients"] = _sanitize_md_table_cells(data.get("kafka_clients"))
    data.update(_established_only(data))
    # Un scénario lu dans le code se raconte ; un traitement planifié tient sur une ligne.
    data["scenarios"] = [{**x, "proof": proof(x["trust"], x["evidence_refs"]), "path": ", ".join(x["participants"]), "steps": [{"n": str(i), "text": t} for i, t in enumerate(x["steps"], 1)]} for x in data["dynamics"] if x["steps"]]
    data["dynamics"] = [x for x in data["dynamics"] if not x["steps"]]
    _worded(data)
    strategy = data["architecture_strategy"]
    data["strategy_read"] = [{**x, "proof": proof(x["provenance"]["source"], x["provenance"]["evidence_refs"])} for x in strategy if x["provenance"]["source_type"] == "ai"]
    data["architecture_strategy"] = [x for x in strategy if x["provenance"]["source_type"] != "ai"]
    data["roles_read"] = any(c.reading for c in model.containers)
    data["external_systems"] = _sanitize_md_table_cells([{**x, "proof": proof(x["trust"], x["evidence_refs"])} for x in data["external_systems"]])
    data["deployment_readings"] = [{**x, "proof": proof(x["trust"], x["evidence_refs"])} for x in data["deployment_readings"]]
    data["contradictions"] = _sanitize_md_table_cells([{**x, "proof": proof(x["trust"], x["evidence_refs"])} for x in data["contradictions"]])
    data["adr_details"] = [{**a, "options": " ; ".join(a["considered_options"])} for a in (*data["adrs_validated"], *data["adrs_proposed"]) if a["trust"]]
    data["runtime_view"] = _runtime_view(model)
    data["read"] = chapter_markdown(model.chapter_readings)
    project = current_project()
    judged, old = (project.judgment, project.judgment_stale) if project else (Judgment(), set[str]())
    data["choices"] = choices_markdown(judged, old)
    for chapter, text in (("quality", tradeoffs_markdown(judged, old)), ("risks", fixes_markdown(judged, old))):
        data["read"][chapter] = "\n\n".join(x for x in (data["read"][chapter], text) if x)
    data["reading_notice"] = reading_notice(model.reading)
    data["open_questions"] = _sanitize_md_table_cells(data["open_questions"])
    data["suggestions"] = [q for q in data["open_questions"] if q["suggestion"]]
    keys = ("component", "version", "lts", "end", "extended", "source")
    data["support_rows"] = _sanitize_md_table_cells([dict(zip(keys, row, strict=True)) for row in support_rows(data["support"])])
    data["support_notes"] = support_notes(data["support"]) if data["support"] else []
    data["answered_questions"] = _sanitize_md_table_cells([
        {**a, "date": a["date"] + (" (à reconfirmer)" if a["stale"] else ""), "evidence": a["evidence"] or "—"} for a in data["answered_questions"]])
    data["uncovered"] = ", ".join(model.completeness.uncovered_sections) if model.completeness else ""
    data["missing_count"] = str(len(model.completeness.missing_items)) if model.completeness else "0"

    gen_meta_payload = {"generation_metadata": data["generation_metadata"]}
    data["generation_metadata_yaml"] = yaml.safe_dump(
        gen_meta_payload,
        sort_keys=False,
        allow_unicode=True,
    ).strip()

    by_level = {d.level: d.model_dump(mode="json") for d in model.c4_diagrams}
    data["c4_context"] = by_level.get("context")
    data["c4_container"] = by_level.get("container")
    data["c4_component"] = by_level.get("component")

    data["documented"] = [{
        "title": d.title, "source": d.source, "mermaid_code": d.mermaid_code,
        "said": _sanitize_md_table_cells([{"name": e.name, "technology": e.technology or "–", "description": e.description} for e in d.elements if e.description]),
    } for d in model.documented_diagrams]

    data["deployment_available"] = model.deployment is not None
    if model.deployment and model.deployment.success_metrics.success_rate_pct is not None:
        data["deployment_success_rate_label"] = f"{model.deployment.success_metrics.success_rate_pct:.1f} %"
    else:
        data["deployment_success_rate_label"] = ""

    sens_cnt = int(getattr(model.security, "sensitive_variables_detected", 0) or 0)
    red_ok = bool(getattr(model.security, "secrets_redaction_verified", True))
    data["security_redaction_summary"] = (
        (f"{count(sens_cnt, 'variable sensible recensée', 'variables sensibles recensées')} par le nom seulement, " if sens_cnt else "")
        +
        f"masquage anti-secrets {'vérifié' if red_ok else 'à contrôler'}"
    )
    return data


def _validate_rendered_dat_markdown(markdown_text: str, model: ArchitectureKnowledgeModel) -> None:
    """Validation post-rendu bloquante : YAML frontmatter valide, zéro secret, C4 valides."""
    fm_match = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", markdown_text, re.DOTALL)
    if not fm_match:
        raise AuditError(ErrorCode.VALIDATION_FAILED, "En-tête YAML `generation_metadata` absent du DAT rendu.")
    try:
        parsed_meta = yaml.safe_load(fm_match.group(1))
    except yaml.YAMLError as exc:
        raise AuditError(ErrorCode.VALIDATION_FAILED, f"Métadonnées YAML invalides dans le DAT : {exc}") from exc

    if not isinstance(parsed_meta, dict) or "generation_metadata" not in parsed_meta:
        raise AuditError(ErrorCode.VALIDATION_FAILED, "Clé racine `generation_metadata` manquante dans le YAML du DAT.")

    secrets = contains_unredacted_secret(markdown_text)
    if secrets:
        raise AuditError(
            ErrorCode.SECRET_EXPOSURE_BLOCKED,
            f"Secret(s) non masqué(s) détecté(s) dans le DAT : {', '.join(secrets)}",
            {"secret_types": secrets},
        )

    invalid_c4 = [d.title for d in model.c4_diagrams if not d.syntax_valid]
    if invalid_c4:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Diagramme(s) C4 invalide(s) : {', '.join(invalid_c4)}",
        )


def _render_offline_html(
    model: ArchitectureKnowledgeModel,
    markdown_text: str,
    *,
    graph_context: dict[str, Any] | None = None,
    portal_file: Path | None = None,
) -> str:
    """Construit un portail DAT HTML interactif autonome offline (0 CDN, 0 script externe)."""
    from myarchitec.report_mcp.portal_theme import (
        SHARED_C4_DRAWER_JS,
        SHARED_DARK_AND_PRINT_CSS,
        SHARED_PRINT_DETAILS_JS,
        render_portal_cross_nav,
    )

    status = model.completeness.status.value if model.completeness else "PARTIAL"
    pill_cls = "pill-ok" if status == "COMPLETE" else ("pill-bad" if status == "NEEDS_REVIEW" else "pill-warn")

    if graph_context is None:
        from myarchitec.report_mcp.graph_view import build_component_context_index

        graph_context = build_component_context_index(None, dat_model=model)
    # Un extrait masqué puis tronqué (`pass****…` coupé après `pass`) redevient lisible : on masque de nouveau.
    graph_context, _, _ = redact_structure(graph_context)
    graph_context_json = json.dumps(graph_context, ensure_ascii=False).replace("</", "<\\/")

    c4_svg_by_code = {
        d.mermaid_code.strip(): render_c4_svg(d)
        for d in (*model.c4_diagrams, *model.documented_diagrams)
        if d.mermaid_code.strip() and d.syntax_valid
    }
    qual_counts = (model.completeness.qualified_facts_by_status if model.completeness else {}) or {}

    body_lines: list[str] = []
    toc_items: list[tuple[str, str]] = []
    in_code = False
    code_lang = ""
    code_buf: list[str] = []
    in_table = False
    table_rows: list[list[str]] = []
    sec_seq = 0
    copy_seq = 0

    def _row_quals(raw_text: str) -> str:
        found = [
            q for q in ("CONFLICT", "STALE", "INFERRED", "UNKNOWN", "DECLARED", "OBSERVED")
            if f"`{q}`" in raw_text or f" {q}" in raw_text
        ]
        return ",".join(found)

    def _flush_table() -> None:
        nonlocal in_table, table_rows
        if not in_table or not table_rows:
            in_table = False
            table_rows = []
            return
        head = table_rows[0]
        rows = [r for r in table_rows[1:] if not all(set(c.strip()) <= {"-", ":"} for c in r)]
        ths = "".join(f"<th>{_inline_md(c)}</th>" for c in head)
        trs = []
        for r in rows:
            q_attr = _row_quals(" ".join(r))
            qa = f' data-quals="{q_attr}"' if q_attr else ""
            trs.append(f"<tr{qa}>" + "".join(f"<td>{_inline_md(c)}</td>" for c in r) + "</tr>")
        body_lines.append(f"<table><thead><tr>{ths}</tr></thead><tbody>{''.join(trs)}</tbody></table>")
        in_table = False
        table_rows = []

    def _inline_md(raw: str) -> str:
        esc = html.escape(raw.strip())
        esc = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", esc)
        esc = re.sub(r"(?<!\w)_([^_\n]+)_(?!\w)", r"<em>\1</em>", esc)
        esc = re.sub(
            r"\[([^\]\n]+)\]\(([^)\n]+)\)",
            lambda m: f'<a href="{m.group(2)}" target="_blank" rel="noopener noreferrer">{m.group(1)}</a>',
            esc,
        )
        esc = re.sub(r"`([^`]+)`", r"<code>\1</code>", esc)
        for badge, cls in (
            ("DECLARED", "b-decl"),
            ("OBSERVED", "b-obs"),
            ("INFERRED", "b-inf"),
            ("UNKNOWN", "b-unk"),
            ("STALE", "b-stale"),
            ("CONFLICT", "b-conf"),
        ):
            esc = esc.replace(f"<code>{badge}</code>", f'<span class="qbadge {cls}">{BADGES_FR[badge]}</span>')
        return esc

    in_list = False

    def _flush_list() -> None:
        nonlocal in_list
        if in_list:
            body_lines.append("</ul>")
            in_list = False

    content = re.sub(r"^---\r?\n.*?\r?\n---\r?\n", "", markdown_text, count=1, flags=re.DOTALL)
    for line in content.splitlines():
        if line.startswith("```"):
            _flush_table()
            _flush_list()
            if not in_code:
                in_code = True
                code_lang = line[3:].strip()
                code_buf = []
            else:
                raw_code = "\n".join(code_buf)
                if code_lang == "mermaid" and raw_code.strip() in c4_svg_by_code:
                    copy_seq += 1
                    svg_markup = c4_svg_by_code[raw_code.strip()]
                    body_lines.append(
                        f'<div class="c4-card">{svg_markup}'
                        f'<details class="mermaid-src"><summary><span>Voir source Mermaid</span>'
                        f'<button type="button" class="btn-sm" data-copy-mermaid="mmd_{copy_seq}">Copier</button></summary>'
                        f'<pre id="mmd_{copy_seq}" class="code-mermaid">{html.escape(raw_code)}</pre></details></div>'
                    )
                else:
                    cls = "code-mermaid" if code_lang == "mermaid" else "code-block"
                    body_lines.append(f'<pre class="{cls}">{html.escape(raw_code)}</pre>')
                in_code = False
                code_lang = ""
                code_buf = []
            continue
        if in_code:
            code_buf.append(line)
            continue
        if line.startswith("|") and line.endswith("|"):
            _flush_list()
            in_table = True
            cells = [c.strip() for c in line.strip("|").split("|")]
            table_rows.append(cells)
            continue
        _flush_table()
        if line.startswith("- "):
            if not in_list:
                body_lines.append("<ul>")
                in_list = True
            q_attr = _row_quals(line)
            qa = f' data-quals="{q_attr}"' if q_attr else ""
            body_lines.append(f"<li{qa}>{_inline_md(line[2:])}</li>")
            continue
        _flush_list()
        if line.startswith("# "):
            body_lines.append(f"<h1>{_inline_md(line[2:])}</h1>")
        elif line.startswith("## "):
            sec_seq += 1
            sec_id = f"sec-{sec_seq}"
            title_clean = line[3:].strip()
            toc_items.append((sec_id, title_clean))
            body_lines.append(f'<h2 id="{sec_id}">{_inline_md(title_clean)}</h2>')
        elif line.startswith("### "):
            body_lines.append(f"<h3>{_inline_md(line[4:])}</h3>")
        elif line.startswith("#### "):
            body_lines.append(f"<h4>{_inline_md(line[5:])}</h4>")
        elif line.startswith("> "):
            body_lines.append(f"<blockquote>{_inline_md(line[2:])}</blockquote>")
        elif line.strip() == "---":
            body_lines.append("<hr />")
        elif line.strip():
            body_lines.append(f"<p>{_inline_md(line)}</p>")
    _flush_table()
    _flush_list()

    git_meta = model.generation_metadata.git
    git_bits: list[str] = []
    if git_meta and git_meta.branch:
        git_bits.append(f"Branche : {git_meta.branch}")
    if git_meta and git_meta.commit_sha:
        git_bits.append(f"Commit : {git_meta.commit_sha[:8]}")
    if model.generation_metadata.generated_at:
        git_bits.append(f"Généré : {model.generation_metadata.generated_at[:10]}")
    meta_sub_html = (
        f'<div style="font-size:0.78rem;opacity:0.86;margin-top:3px;">{html.escape(" · ".join(git_bits))}</div>'
        if git_bits
        else ""
    )
    word_link = '<a class="btn-hdr" href="dat.docx">Word</a>' if portal_file is not None and portal_file.with_name("dat.docx").is_file() else ""
    cross_nav_html = render_portal_cross_nav("dat", portal_file) if portal_file is not None else ""

    toc_html = "".join(
        f'<a class="toc-link" href="#{sid}">{html.escape(stitle)}</a>'
        for sid, stitle in toc_items
    )
    filter_btns = ['<button type="button" class="qchip active" data-qfilter="ALL">Tous</button>']
    for qk in ("CONFLICT", "STALE", "INFERRED", "UNKNOWN", "DECLARED", "OBSERVED"):
        cnt = int(qual_counts.get(qk, 0))
        filter_btns.append(
            f'<button type="button" class="qchip" data-qfilter="{qk}">{BADGES_FR[qk]} ({cnt})</button>'
        )

    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>DAT — {html.escape(model.component_name)}</title>
<style>
  :root {{ --primary:#1B365D; --bg:#F8FAFC; --card:#FFFFFF; --border:#E2E8F0; --text:#1E293B; --muted:#64748B; --even:#F1F5F9; }}
  body.dark-mode {{ --bg:#0F172A; --card:#1E293B; --border:#334155; --text:#F1F5F9; --muted:#94A3B8; --even:#0B1220; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:Inter, "Segoe UI",system-ui,sans-serif; background:var(--bg); color:var(--text); line-height:1.55; }}
  header {{ background:linear-gradient(135deg,#1B365D,#2B4C7E); color:#fff; padding:16px 26px; display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; }}
  .hdr-actions {{ display:flex; gap:8px; align-items:center; flex-wrap:wrap; }}
  .btn-hdr {{ background:rgba(255,255,255,0.14); border:1px solid rgba(255,255,255,0.35); color:#fff; border-radius:6px; padding:5px 10px; font-size:0.8rem; font-weight:600; cursor:pointer; text-decoration:none; }}
  .btn-sm {{ background:var(--card); border:1px solid var(--border); color:var(--text); border-radius:5px; padding:2px 8px; font-size:0.75rem; font-weight:600; cursor:pointer; }}
  .shell {{ max-width:1360px; margin:18px auto; padding:0 18px; display:grid; grid-template-columns:250px minmax(0,1fr); gap:18px; align-items:start; }}
  #datSidebar {{ position:sticky; top:14px; background:var(--card); border:1px solid var(--border); border-radius:10px; padding:14px; max-height:calc(100vh - 30px); overflow-y:auto; }}
  #datSidebar input {{ width:100%; padding:6px 9px; border:1px solid var(--border); border-radius:6px; margin-bottom:10px; background:var(--bg); color:var(--text); font-size:0.84rem; }}
  .toc-link {{ display:block; padding:5px 8px; border-radius:6px; color:var(--text); text-decoration:none; font-size:0.82rem; margin-bottom:2px; }}
  .toc-link:hover {{ background:var(--even); }}
  main {{ background:var(--card); border:1px solid var(--border); border-radius:10px; padding:22px; min-width:0; }}
  #datQualFilters {{ display:flex; flex-wrap:wrap; gap:6px; margin-bottom:16px; padding-bottom:12px; border-bottom:1px solid var(--border); }}
  .qchip {{ background:var(--even); border:1px solid var(--border); color:var(--text); border-radius:999px; padding:4px 10px; font-size:0.76rem; font-weight:700; cursor:pointer; }}
  .qchip.active {{ background:var(--primary); border-color:var(--primary); color:#fff; }}
  body.dark-mode .qchip.active {{ background:#2563EB; border-color:#2563EB; }}
  h2 {{ color:var(--primary); border-bottom:2px solid var(--border); padding-bottom:6px; margin-top:28px; scroll-margin-top:16px; }}
  body.dark-mode h2 {{ color:#93C5FD; }}
  table {{ width:100%; border-collapse:collapse; margin:12px 0; font-size:0.86rem; }}
  th {{ background:var(--primary); color:#fff; text-align:left; padding:8px 10px; }}
  main a {{ color:#1D4ED8; }} body.dark-mode main a {{ color:#93C5FD; }}
  td {{ padding:8px 10px; border-bottom:1px solid var(--border); vertical-align:top; }}
  blockquote {{ margin:12px 0; padding:10px 14px; border-left:4px solid var(--primary); background:rgba(27,54,93,0.06); border-radius:6px; }}
  main code {{ overflow-wrap:anywhere; }}
  @media screen {{ main {{ overflow-x:auto; }} }}
  @media screen and (max-width: 800px) {{ table {{ display:block; overflow-x:auto; }} }}
  pre {{ background:#0F172A; color:#E2E8F0; padding:12px; border-radius:8px; overflow-x:auto; font-size:0.8rem; }}
  .c4-card {{ border:1px solid var(--border); border-radius:10px; padding:12px; margin:14px 0; background:var(--even); }}
  .mermaid-src {{ margin-top:8px; }}
  .mermaid-src summary {{ cursor:pointer; display:flex; justify-content:space-between; align-items:center; font-size:0.78rem; font-weight:700; color:var(--muted); }}
  .pill {{ display:inline-block; padding:3px 10px; border-radius:999px; font-weight:700; font-size:0.78rem; }}
  .pill-ok {{ background:#DCFCE7; color:#166534; }} .pill-warn {{ background:#FEF3C7; color:#92400E; }} .pill-bad {{ background:#FEE2E2; color:#991B1B; }}
  .qbadge {{ display:inline-block; padding:1px 7px; border-radius:999px; font-size:0.74rem; font-weight:700; }}
  .b-decl {{ background:#DCFCE7; color:#166534; }} .b-obs {{ background:#DBEAFE; color:#1E40AF; }}
  .b-inf {{ background:#FEF3C7; color:#92400E; }} .b-unk {{ background:#E2E8F0; color:#334155; }}
  .b-stale {{ background:#FFEDD5; color:#9A3412; }} .b-conf {{ background:#FEE2E2; color:#991B1B; }}
  .hidden-row {{ display:none !important; }}
  .btn-hdr:active, .btn-sm:active, .qchip:active {{ transform:scale(0.97); }}
  .c4-node:focus rect {{ stroke-width:2.6; filter:drop-shadow(0 2px 5px rgba(27,54,93,0.22)); }}
  @media (hover: hover) and (pointer: fine) {{ .c4-node:hover rect {{ stroke-width:2.6; filter:drop-shadow(0 2px 5px rgba(27,54,93,0.22)); }} }}
  #c4DrawerBackdrop {{ position:fixed; inset:0; background:rgba(15,23,42,0.45); z-index:85; opacity:0; pointer-events:none; transition:opacity 180ms ease; }}
  #c4DrawerBackdrop.open {{ opacity:1; pointer-events:auto; }}
  #c4ContextDrawer {{ position:fixed; top:0; right:0; width:min(460px,95vw); height:100vh; background:var(--card); border-left:2px solid var(--border); box-shadow:-8px 0 28px rgba(15,23,42,0.18); z-index:90; display:flex; flex-direction:column; transform:translateX(100%); visibility:hidden; transition:transform 200ms cubic-bezier(0.32,0.72,0,1), visibility 0s linear 200ms; }}
  #c4ContextDrawer.open {{ transform:translateX(0); visibility:visible; transition:transform 200ms cubic-bezier(0.32,0.72,0,1), visibility 0s; }}
  @media (prefers-reduced-motion: reduce) {{ #c4ContextDrawer, #c4DrawerBackdrop, .btn-hdr, .btn-sm, .qchip {{ transition:none !important; }} }}
  .drawer-head {{ padding:14px 18px; border-bottom:1px solid var(--border); display:flex; justify-content:space-between; align-items:center; gap:8px; }}
  .drawer-body {{ padding:14px 18px; overflow-y:auto; flex:1; font-size:0.86rem; }}
  .drawer-sec {{ margin-bottom:14px; }}
  .drawer-sec h4 {{ margin:0 0 6px 0; color:var(--primary); font-size:0.84rem; text-transform:uppercase; letter-spacing:0.03em; }}
  .drawer-item {{ padding:6px 8px; border:1px solid var(--border); border-radius:6px; margin-bottom:6px; background:var(--bg); }}
  @media (max-width: 900px) {{ .shell {{ grid-template-columns:1fr; }} #datSidebar {{ position:static; max-height:none; }} }}
  {SHARED_DARK_AND_PRINT_CSS}
</style>
</head>
<body>
<header>
  <div>
    {cross_nav_html}
    <div><strong>Argos Architect Auto-DAT Engine</strong> · {html.escape(model.component_name)} (arc42 v{html.escape(model.template_version)})</div>
    {meta_sub_html}
  </div>
  <div class="hdr-actions">
    <span class="pill {pill_cls}">Complétude : {html.escape(COMPLETENESS_FR.get(status, status))}</span>
    {word_link}
    <button type="button" class="btn-hdr" id="btnDatDark" onclick="toggleDatDark()">Mode sombre</button>
    <button type="button" class="btn-hdr" onclick="window.print()">Imprimer / PDF</button>
  </div>
</header>
<div class="shell">
  <aside id="datSidebar" aria-label="Sommaire arc42">
    <input type="text" id="datSearch" aria-label="Rechercher dans le DAT" placeholder="Rechercher dans le DAT..." oninput="applyDatFilters()" />
    <nav>{toc_html}</nav>
  </aside>
  <main>
    <div id="datQualFilters" role="group" aria-label="Filtrer par qualification">{"".join(filter_btns)}</div>
    {"".join(body_lines)}
  </main>
</div>
<div id="c4DrawerBackdrop" onclick="closeC4Drawer()"></div>
<aside id="c4ContextDrawer" role="dialog" aria-modal="true" aria-labelledby="c4DrawerTitle" aria-hidden="true">
  <div class="drawer-head">
    <div><strong id="c4DrawerTitle">Composant C4</strong><div id="c4DrawerMeta" style="font-size:0.78rem;color:var(--muted);"></div></div>
    <button type="button" id="btnCloseC4Drawer" class="btn-sm" onclick="closeC4Drawer()" aria-label="Fermer le panneau composant">Fermer</button>
  </div>
  <div class="drawer-body" id="c4DrawerBody"></div>
</aside>
<script>
window.__MYARCHITEC_GRAPH_CONTEXT__ = {graph_context_json};
let DAT_QFILTER = 'ALL';
{SHARED_PRINT_DETAILS_JS}
{SHARED_C4_DRAWER_JS}
document.addEventListener('click', ev => {{
  const node = ev.target.closest('.c4-node[data-component-id]');
  if (node) {{
    openC4Drawer(node.dataset.componentId, node.dataset.componentName, node.dataset.componentKind, node.dataset.componentStatus);
  }}
}});
document.addEventListener('keydown', ev => {{
  if (ev.key === 'Escape') closeC4Drawer();
  if (((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'k') || (ev.key === '/' && !['INPUT','TEXTAREA','SELECT'].includes((document.activeElement?.tagName || '').toUpperCase()))) {{
    const search = document.getElementById('datSearch');
    if (search) {{ ev.preventDefault(); search.focus(); search.select(); }}
  }}
  if ((ev.key === 'Enter' || ev.key === ' ') && document.activeElement && document.activeElement.classList.contains('c4-node')) {{
    ev.preventDefault();
    const n = document.activeElement;
    openC4Drawer(n.dataset.componentId, n.dataset.componentName, n.dataset.componentKind, n.dataset.componentStatus);
  }}
}});
function applyDatDark(isDark) {{
  document.body.classList.toggle('dark-mode', Boolean(isDark));
  const btn = document.getElementById('btnDatDark');
  if (btn) btn.textContent = isDark ? 'Mode clair' : 'Mode sombre';
}}
function toggleDatDark() {{
  const next = !document.body.classList.contains('dark-mode');
  applyDatDark(next);
  try {{ localStorage.setItem('myarchitec-dark-mode', next ? '1' : '0'); }} catch (e) {{}}
}}
function applyDatFilters() {{
  const q = (document.getElementById('datSearch')?.value || '').trim().toLowerCase();
  document.querySelectorAll('main tbody tr, main li').forEach(el => {{
    const rawQuals = el.getAttribute('data-quals') || '';
    const quals = rawQuals ? rawQuals.split(',') : [];
    const matchQ = DAT_QFILTER === 'ALL' || quals.includes(DAT_QFILTER);
    const matchTxt = !q || (el.textContent || '').toLowerCase().includes(q);
    el.classList.toggle('hidden-row', !(matchQ && matchTxt));
  }});
}}
document.getElementById('datQualFilters')?.addEventListener('click', ev => {{
  const btn = ev.target.closest('[data-qfilter]');
  if (!btn) return;
  DAT_QFILTER = btn.dataset.qfilter || 'ALL';
  document.querySelectorAll('#datQualFilters .qchip').forEach(b => b.classList.toggle('active', b === btn));
  applyDatFilters();
}});
document.addEventListener('click', ev => {{
  const btn = ev.target.closest('[data-copy-mermaid]');
  if (!btn) return;
  ev.preventDefault();
  ev.stopPropagation();
  const pre = document.getElementById(btn.dataset.copyMermaid);
  if (!pre) return;
  const txt = pre.textContent || '';
  if (navigator.clipboard && navigator.clipboard.writeText) {{
    navigator.clipboard.writeText(txt).catch(() => {{}});
  }}
  btn.textContent = 'Copié';
  setTimeout(() => {{ btn.textContent = 'Copier'; }}, 1500);
}});
try {{ if (localStorage.getItem('myarchitec-dark-mode') === '1') applyDatDark(true); }} catch (e) {{}}
</script>
</body>
</html>
"""


def regenerate_dat_from_snapshot(
    snapshot_path: str | Path,
    output_dir: str | Path,
    *,
    template_path: str | Path | None = None,
    formats: Sequence[Literal["md", "html", "json", "docx"]] = DAT_FORMATS,
) -> dict[str, Any]:
    """Régénère un DAT reproductible à partir d'un instantané `dat-knowledge.json`."""
    snap_file = Path(snapshot_path).expanduser().resolve()
    model = ArchitectureKnowledgeModel.model_validate(json.loads(snap_file.read_text(encoding="utf-8")))
    return render_dat_outputs(model, output_dir, template_path=template_path, formats=formats)


def _with_code_notes(markdown: str, model: ArchitectureKnowledgeModel) -> str:
    """Ajoute les lectures du code par un LLM avant les annexes ; sans lecture, le document ne change pas."""
    project = current_project()
    if project is None:
        return markdown
    told = story_sections(project.story, ("essentiel", "choix", "evolutions"), stale=project.outdated, diagrams=False)
    if told and (first := re.search(r"^## 1\. ", markdown, re.MULTILINE)):
        story = "\n".join(line for title, lines in told for line in (f"## {title}", "", *lines))
        markdown = f"{markdown[: first.start()]}{story}\n{markdown[first.start() :]}"
    kinds = DOCUMENT_KINDS["dat"]
    placed = placed_notes(project.code_notes, [c.name for c in model.containers])
    body = [*render_notes([n for n in project.code_notes if n.id not in placed], kinds), *stale_line(project.stale_notes, kinds)]
    if not body:
        return markdown
    section = "\n".join(["## Lecture du code par un LLM", "", *body])
    at = re.search(r"^## Annexe", markdown, re.MULTILINE)
    return f"{markdown[: at.start()]}{section}\n{markdown[at.start() :]}" if at else f"{markdown.rstrip()}\n\n{section}"


def render_dat_outputs(
    model: ArchitectureKnowledgeModel,
    output_dir: str | Path,
    *,
    template_path: str | Path | None = None,
    formats: Sequence[Literal["md", "html", "json", "docx", "madr"]] = DAT_FORMATS,
) -> dict[str, Any]:
    """Rend les livrables DAT (`dat.md`, `dat.html`, `dat.docx`, `dat-knowledge.json`) depuis un AKM."""
    out = prepare_output_dir(Path(output_dir))
    tpl_path = Path(template_path).expanduser().resolve() if template_path else default_dat_template_path()
    tpl_text = tpl_path.read_text(encoding="utf-8")

    def render() -> str:
        return render_dat_template(tpl_text, _build_template_context(model), escape_html=False, forbid_residual_placeholders=True, forbid_secrets=True)

    if noted := model.contradictions:
        # Une contradiction se tait dès que la phrase qu'elle dément a disparu des dossiers.
        model.contradictions = []
        texts = [render(), *(t for name, t in dossier_texts(out.parent if out.name == "dat" else out).items() if name.endswith("daa.md"))]
        model.contradictions = [c for c in noted if still_written(c.claim, texts)]
    rendered_md = render()
    rendered_md = re.sub(r"\n{3,}", "\n\n", rendered_md)
    rendered_md = settle_plurals(_with_code_notes(rendered_md, model))
    _validate_rendered_dat_markdown(rendered_md, model)

    generated: dict[str, str] = {}
    if "json" in formats:
        json_path = out / "dat-knowledge.json"
        json_text = json.dumps(model.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n"
        if contains_unredacted_secret(json_text):
            raise AuditError(ErrorCode.SECRET_EXPOSURE_BLOCKED, "Secret détecté dans dat-knowledge.json.")
        json_path.write_text(json_text, encoding="utf-8")
        generated["json"] = str(json_path)

    if "md" in formats:
        md_path = out / "dat.md"
        md_path.write_text(rendered_md, encoding="utf-8")
        generated["md"] = str(md_path)

    warnings = list(model.generation_warnings)
    if "docx" in formats:
        from .docx import write_dat_docx

        word = write_dat_docx(model, rendered_md, out)
        generated["docx"] = word["path"]
        warnings += [word["warning"]] if word["warning"] else []

    if "html" in formats:
        from myarchitec.report_mcp.graph_view import build_component_context_index
        from myarchitec.report_mcp.portal_theme import refresh_portal_navs

        html_path = out / "dat.html"
        g_ctx = build_component_context_index(out, dat_model=model)
        html_text = _render_offline_html(model, rendered_md, graph_context=g_ctx, portal_file=html_path)
        if project := current_project():
            html_text = project.link_html(html_text)
        if leak := html_secret_error(html_text, "dat.html"):
            raise AuditError(ErrorCode.SECRET_EXPOSURE_BLOCKED, leak)
        html_path.write_text(html_text, encoding="utf-8")
        refresh_portal_navs(out.parent if out.name == "dat" else out)
        generated["html"] = str(html_path)

    if "madr" in formats:
        from myarchitec.report_mcp.spec_exporters import export_madr_files

        adr_dicts = [a.model_dump(mode="json") for a in [*model.adrs_validated, *model.adrs_proposed]]
        madr_res = export_madr_files(adr_dicts, out / "adr")
        generated["madr_dir"] = madr_res["output_dir"]
        generated["madr_files"] = madr_res["files"]

    return {
        "component_id": model.component_id,
        "snapshot_hash": model.snapshot_hash,
        "template_version": model.template_version,
        "completeness": model.completeness.model_dump(mode="json") if model.completeness else None,
        "divergences_count": len(model.divergences),
        "reading": model.reading.model_dump(mode="json") if model.reading else None,
        "warnings": warnings,
        "generated_files": generated,
        "output_dir": str(out),
    }


def carry_dat_decisions(model: ArchitectureKnowledgeModel, previous: Path) -> int:
    """Reprend les ADR validées et les divergences acquittées du DAT précédent. Le rapprochement se fait sur le titre."""
    if not previous.is_file():
        return 0
    try:
        old = ArchitectureKnowledgeModel.model_validate(json.loads(previous.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return 0
    if old.component_id != model.component_id:
        return 0
    count = carry_read_adrs(model, old)
    known = {a.title for a in model.adrs_validated}
    for adr in old.adrs_validated:
        if adr.title in known or not any(p.title == adr.title for p in model.adrs_proposed):
            continue  # déjà lue dans le dépôt, ou sans objet dans le code actuel
        model.adrs_proposed = [p for p in model.adrs_proposed if p.title != adr.title]
        model.adrs_validated.append(adr)
        count += 1
    acks = {(d.title, d.description): d for d in old.divergences if "[Acquitté par" in d.recommendation}
    if count:
        reconcile_knowledge(model)
    for d in model.divergences:
        if (done := acks.get((d.title, d.description))) and d.requires_human_validation:
            d.requires_human_validation, d.recommendation = False, done.recommendation
            count += 1
    return count


_SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def audit_risks(audit: dict[str, Any]) -> list[RiskItemDat]:
    """Les risques de l'audit, avec leur identifiant et leur niveau : le DAT et l'audit parlent du même registre."""
    from myarchitec.report_mcp.remediation_guide import RISK_NAMES

    findings = {f["finding_id"]: f for f in audit.get("findings") or []}
    out = []
    for r in audit.get("risks") or []:
        linked = sorted((findings[i] for i in r.get("related_findings") or [] if i in findings), key=lambda f: _SEVERITY_RANK.get(f["severity"], 4))
        refs = [f"{p['path']}:{p['start_line']}" if p.get("start_line") else p["path"] for f in linked for p in f.get("proofs") or []]
        titles = [f["title"].removeprefix("[Indice automatique] ").rstrip(" .") for f in linked]
        out.append(RiskItemDat(
            risk_id=r["risk_id"], title=RISK_NAMES.get(r["risk_id"].removeprefix("R-").lower(), r["risk_id"]), criticality=_level(r["level"]), probability=_level(r["likelihood"]),
            impact=r["description"], recommendation=f"D'après l'audit : {' ; '.join(titles[:3])}{f' et {len(titles) - 3} de plus' if len(titles) > 3 else ''}." if titles else "",
            evidence_refs=list(dict.fromkeys(refs))[:5], source="audit"))
    return out


def _level(value: str) -> Any:
    return "low" if value == "info" else value


def _read_audit(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def generate_dat(
    source_path: str | Path,
    output_dir: str | Path,
    *,
    ref: str | None = None,
    component_id: str | None = None,
    mapping_file: str | Path | None = None,
    octopus_url: str | None = None,
    octopus_space: str | None = None,
    octopus_project: str | None = None,
    octopus_api_key: str | None = None,
    octopus_api_key_env: str = "OCTOPUS_API_KEY",
    octopus_snapshot_path: str | Path | None = None,
    template_path: str | Path | None = None,
    stale_after_days: int = 7,
    strict_mode: bool = False,
    formats: Sequence[Literal["md", "html", "json", "docx"]] = DAT_FORMATS,
    audit_results_path: str | Path | None = None,
) -> dict[str, Any]:
    """Pipeline complet Auto-DAT : extraction AKM → réconciliation → rendu multi-formats validé.

    ``audit_results_path`` : l'audit du même code, dont le § 11.2 reprend les risques.
    """
    out = Path(output_dir).expanduser()
    with use_project(source_path, ref=ref, output_dirs=(out, out.parent)):
        model = build_architecture_knowledge(
            source_path=source_path,
            ref=ref,
            component_id=component_id,
            mapping_file=mapping_file,
            octopus_url=octopus_url,
            octopus_space=octopus_space,
            octopus_project=octopus_project,
            octopus_api_key=octopus_api_key,
            octopus_api_key_env=octopus_api_key_env,
            octopus_snapshot_path=octopus_snapshot_path,
            stale_after_days=stale_after_days,
            strict_mode=strict_mode,
        )
        if audit_results_path and (audit := _read_audit(Path(audit_results_path))):
            model.risks = [*audit_risks(audit), *(r for r in model.risks if r.source != "audit")]
            if model.completeness:
                model.completeness.uncovered_sections = uncovered = uncovered_chapters(model)
                model.completeness.covered_sections = model.completeness.total_sections - len(uncovered)
        carry_dat_decisions(model, out / "dat-knowledge.json")
        return render_dat_outputs(model, output_dir, template_path=template_path, formats=formats)
