"""Générateur multi-formats du Dossier d'Architecture Technique (DAT arc42) depuis l'AKM."""

from __future__ import annotations

from collections.abc import Sequence
import html
import json
from pathlib import Path
import re
from typing import Any, Literal

import yaml

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.paths import resolve_project_root
from myarchitec.common.redaction import contains_unredacted_secret
from myarchitec.common.workspace import prepare_output_dir

from .knowledge_builder import build_architecture_knowledge
from .models import ArchitectureKnowledgeModel
from .template_engine import render_dat_template

DEFAULT_TEMPLATE_REL = "templates/dat-arc42.v1.md.hbs"


def default_dat_template_path() -> Path:
    return resolve_project_root(__file__, 3) / DEFAULT_TEMPLATE_REL


def _build_template_context(model: ArchitectureKnowledgeModel) -> dict[str, Any]:
    data = model.model_dump(mode="json")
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

    data["deployment_available"] = model.deployment is not None
    if model.deployment and model.deployment.success_metrics.success_rate_pct is not None:
        data["deployment_success_rate_label"] = f"{model.deployment.success_metrics.success_rate_pct:.1f} %"
    else:
        data["deployment_success_rate_label"] = ""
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


def _render_offline_html(model: ArchitectureKnowledgeModel, markdown_text: str) -> str:
    """Construit un rendu HTML autonome offline (0 CDN, 0 script externe) avec badges de qualification."""
    status = model.completeness.status.value if model.completeness else "PARTIAL"
    pill_cls = "pill-ok" if status == "COMPLETE" else ("pill-bad" if status == "NEEDS_REVIEW" else "pill-warn")

    body_lines: list[str] = []
    in_code = False
    code_lang = ""
    code_buf: list[str] = []
    in_table = False
    table_rows: list[list[str]] = []

    def _flush_table() -> None:
        nonlocal in_table, table_rows
        if not in_table or not table_rows:
            in_table = False
            table_rows = []
            return
        head = table_rows[0]
        rows = [r for r in table_rows[1:] if not all(set(c.strip()) <= {"-", ":"} for c in r)]
        ths = "".join(f"<th>{_inline_md(c)}</th>" for c in head)
        trs = "".join("<tr>" + "".join(f"<td>{_inline_md(c)}</td>" for c in r) + "</tr>" for r in rows)
        body_lines.append(f"<table><thead><tr>{ths}</tr></thead><tbody>{trs}</tbody></table>")
        in_table = False
        table_rows = []

    def _inline_md(raw: str) -> str:
        esc = html.escape(raw.strip())
        esc = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", esc)
        esc = re.sub(r"`([^`]+)`", r"<code>\1</code>", esc)
        for badge, cls in (
            ("DECLARED", "b-decl"),
            ("OBSERVED", "b-obs"),
            ("INFERRED", "b-inf"),
            ("UNKNOWN", "b-unk"),
            ("STALE", "b-stale"),
            ("CONFLICT", "b-conf"),
        ):
            esc = esc.replace(f"<code>{badge}</code>", f'<span class="qbadge {cls}">{badge}</span>')
        return esc

    # Ignorer le frontmatter YAML dans le corps HTML (affiché en encart dédié)
    content = re.sub(r"^---\r?\n.*?\r?\n---\r?\n", "", markdown_text, count=1, flags=re.DOTALL)
    for line in content.splitlines():
        if line.startswith("```"):
            _flush_table()
            if not in_code:
                in_code = True
                code_lang = line[3:].strip()
                code_buf = []
            else:
                cls = "code-mermaid" if code_lang == "mermaid" else "code-block"
                body_lines.append(f'<pre class="{cls}">{html.escape(chr(10).join(code_buf))}</pre>')
                in_code = False
                code_lang = ""
                code_buf = []
            continue
        if in_code:
            code_buf.append(line)
            continue
        if line.startswith("|") and line.endswith("|"):
            in_table = True
            cells = [c.strip() for c in line.strip("|").split("|")]
            table_rows.append(cells)
            continue
        _flush_table()
        if line.startswith("# "):
            body_lines.append(f"<h1>{_inline_md(line[2:])}</h1>")
        elif line.startswith("## "):
            body_lines.append(f"<h2>{_inline_md(line[3:])}</h2>")
        elif line.startswith("### "):
            body_lines.append(f"<h3>{_inline_md(line[4:])}</h3>")
        elif line.startswith("#### "):
            body_lines.append(f"<h4>{_inline_md(line[5:])}</h4>")
        elif line.startswith("> "):
            body_lines.append(f"<blockquote>{_inline_md(line[2:])}</blockquote>")
        elif line.startswith("- "):
            body_lines.append(f"<li>{_inline_md(line[2:])}</li>")
        elif line.strip() == "---":
            body_lines.append("<hr />")
        elif line.strip():
            body_lines.append(f"<p>{_inline_md(line)}</p>")
    _flush_table()

    return f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>DAT — {html.escape(model.component_name)}</title>
<style>
  :root {{ --primary:#1B365D; --bg:#F8FAFC; --card:#FFFFFF; --border:#E2E8F0; --text:#1E293B; --muted:#64748B; }}
  body.dark-mode {{ --bg:#0F172A; --card:#1E293B; --border:#334155; --text:#F1F5F9; --muted:#94A3B8; }}
  body {{ margin:0; font-family:"Segoe UI",system-ui,sans-serif; background:var(--bg); color:var(--text); line-height:1.55; }}
  header {{ background:linear-gradient(135deg,#1B365D,#2B4C7E); color:#fff; padding:18px 28px; display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; }}
  main {{ max-width:1180px; margin:20px auto; padding:22px; background:var(--card); border:1px solid var(--border); border-radius:10px; }}
  h2 {{ color:var(--primary); border-bottom:2px solid var(--border); padding-bottom:6px; margin-top:28px; }}
  body.dark-mode h2 {{ color:#93C5FD; }}
  table {{ width:100%; border-collapse:collapse; margin:12px 0; font-size:0.88rem; }}
  th {{ background:var(--primary); color:#fff; text-align:left; padding:8px 10px; }}
  td {{ padding:8px 10px; border-bottom:1px solid var(--border); vertical-align:top; }}
  blockquote {{ margin:12px 0; padding:10px 14px; border-left:4px solid var(--primary); background:rgba(27,54,93,0.06); border-radius:6px; }}
  pre {{ background:#0F172A; color:#E2E8F0; padding:12px; border-radius:8px; overflow-x:auto; font-size:0.82rem; }}
  .pill {{ display:inline-block; padding:3px 10px; border-radius:999px; font-weight:700; font-size:0.78rem; }}
  .pill-ok {{ background:#DCFCE7; color:#166534; }} .pill-warn {{ background:#FEF3C7; color:#92400E; }} .pill-bad {{ background:#FEE2E2; color:#991B1B; }}
  .qbadge {{ display:inline-block; padding:1px 7px; border-radius:999px; font-size:0.74rem; font-weight:700; }}
  .b-decl {{ background:#DCFCE7; color:#166534; }} .b-obs {{ background:#DBEAFE; color:#1E40AF; }}
  .b-inf {{ background:#FEF3C7; color:#92400E; }} .b-unk {{ background:#E2E8F0; color:#334155; }}
  .b-stale {{ background:#FFEDD5; color:#9A3412; }} .b-conf {{ background:#FEE2E2; color:#991B1B; }}
</style>
</head>
<body>
<header>
  <div><strong>MyArchitect Auto-DAT Engine</strong> · {html.escape(model.component_name)} (arc42 v{html.escape(model.template_version)})</div>
  <span class="pill {pill_cls}">Complétude : {html.escape(status)}</span>
</header>
<main>
{"".join(body_lines)}
</main>
<script>
try {{ if (localStorage.getItem('myarchitec-dark-mode') === '1') document.body.classList.add('dark-mode'); }} catch (e) {{}}
</script>
</body>
</html>
"""


def regenerate_dat_from_snapshot(
    snapshot_path: str | Path,
    output_dir: str | Path,
    *,
    template_path: str | Path | None = None,
    formats: Sequence[Literal["md", "html", "json"]] = ("md", "html", "json"),
) -> dict[str, Any]:
    """Régénère un DAT reproductible à partir d'un instantané `dat-knowledge.json`."""
    snap_file = Path(snapshot_path).expanduser().resolve()
    model = ArchitectureKnowledgeModel.model_validate(json.loads(snap_file.read_text(encoding="utf-8")))
    return render_dat_outputs(model, output_dir, template_path=template_path, formats=formats)


def render_dat_outputs(
    model: ArchitectureKnowledgeModel,
    output_dir: str | Path,
    *,
    template_path: str | Path | None = None,
    formats: Sequence[Literal["md", "html", "json"]] = ("md", "html", "json"),
) -> dict[str, Any]:
    """Rend les livrables DAT (`dat.md`, `dat.html`, `dat-knowledge.json`) depuis un AKM."""
    out = prepare_output_dir(Path(output_dir))
    tpl_path = Path(template_path).expanduser().resolve() if template_path else default_dat_template_path()
    tpl_text = tpl_path.read_text(encoding="utf-8")

    context = _build_template_context(model)
    rendered_md = render_dat_template(
        tpl_text,
        context,
        escape_html=False,
        forbid_residual_placeholders=True,
        forbid_secrets=True,
    )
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

    if "html" in formats:
        html_path = out / "dat.html"
        html_text = _render_offline_html(model, rendered_md)
        if contains_unredacted_secret(html_text):
            raise AuditError(ErrorCode.SECRET_EXPOSURE_BLOCKED, "Secret détecté dans dat.html.")
        html_path.write_text(html_text, encoding="utf-8")
        generated["html"] = str(html_path)

    return {
        "component_id": model.component_id,
        "snapshot_hash": model.snapshot_hash,
        "template_version": model.template_version,
        "completeness": model.completeness.model_dump(mode="json") if model.completeness else None,
        "divergences_count": len(model.divergences),
        "warnings": list(model.generation_warnings),
        "generated_files": generated,
        "output_dir": str(out),
    }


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
    formats: Sequence[Literal["md", "html", "json"]] = ("md", "html", "json"),
) -> dict[str, Any]:
    """Pipeline complet Auto-DAT : extraction AKM → réconciliation → rendu multi-formats validé."""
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
    return render_dat_outputs(model, output_dir, template_path=template_path, formats=formats)
