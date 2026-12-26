"""Exports d'interopérabilité SI : OpenAPI 3.1 inféré (`openapi-inferred.yaml`) & Structurizr DSL (`workspace.dsl`)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import date
import json
from pathlib import Path
import re
import shutil
from typing import Any, Literal

import yaml

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.models import SourceDescriptor
from myarchitec.common.redaction import contains_unredacted_secret
from myarchitec.common.workspace import infer_project_name, prepare_output_dir
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces
from myarchitec.repo_mcp.topology import discover_project_topology

from .calm_exporter import export_calm_architecture

HTTP_KINDS = {
    "spring_http",
    "jaxrs_http",
    "aspnet_controller",
    "aspnet_minimal_api",
    "csharp_http",
    "csharp_minimal_api",
    "python_http",
}
VALID_HTTP_METHODS = {"get", "post", "put", "delete", "patch", "head", "options"}
_PATH_PARAM_RE = re.compile(r"\{([A-Za-z0-9_.\-]+)\}")


def _safe_dsl_id(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", value)
    if not cleaned or cleaned[0].isdigit():
        return f"c_{cleaned}"
    return cleaned


def _dsl_quote(value: str) -> str:
    return value.replace("\\", "/").replace('"', "'").strip()


def export_inferred_openapi(
    surfaces_res: dict[str, Any],
    output_path: Path,
    project_name: str = "Application",
    version: str = "0.1.0-inferred",
) -> dict[str, Any]:
    """Génère une spécification OpenAPI 3.1.0 YAML inférée depuis les surfaces HTTP extraites."""
    surfaces = surfaces_res.get("surfaces") or {}
    endpoints = [ep for ep in (surfaces.get("endpoints") or []) if ep.get("kind") in HTTP_KINDS]
    sec_bounds = surfaces.get("security_boundaries") or []
    data_models = surfaces.get("data_models") or []

    paths: dict[str, dict[str, Any]] = defaultdict(dict)
    tags_seen: set[str] = set()
    ops_count = 0

    for ep in endpoints:
        det = ep.get("details") or {}
        sym_str = str(ep.get("symbol") or "")
        raw_route = str(det.get("route") or "/").strip().split("?", 1)[0]
        if re.match(r"^WeatherForecast(?:Controller)?\b", sym_str) or "weatherforecast" in raw_route.lower():
            continue
        if not raw_route.startswith("/"):
            raw_route = "/" + raw_route
        raw_method = str(det.get("method") or "GET").strip().lower()
        method = "get" if raw_method in ("request", "") else raw_method
        if method not in VALID_HTTP_METHODS:
            continue

        segs = [s for s in raw_route.strip("/").split("/") if s and not s.startswith("{")]
        tag = segs[1] if len(segs) >= 2 and segs[0] in ("api", "v1", "v2") else (segs[0] if segs else str(ep.get("symbol") or "api"))
        tags_seen.add(tag)

        params = [
            {"name": pname, "in": "path", "required": True, "schema": {"type": "string"}}
            for pname in _PATH_PARAM_RE.findall(raw_route)
        ]

        op_slug = re.sub(r"[^A-Za-z0-9]+", "_", f"{method}_{raw_route.lstrip('/')}").strip("_")
        op: dict[str, Any] = {
            "tags": [tag],
            "summary": f"{ep.get('symbol') or tag} ({ep.get('kind')})",
            "operationId": op_slug,
            "responses": {"200": {"description": "Réponse nominale inférée"}},
            "x-myarchitec-evidence": f"{ep.get('path')}:{ep.get('start_line')}-{ep.get('end_line')}",
        }
        if params:
            op["parameters"] = params
        if method in ("post", "put", "patch"):
            op["requestBody"] = {
                "required": True,
                "content": {"application/json": {"schema": {"type": "object"}}},
            }

        if method not in paths[raw_route]:
            paths[raw_route][method] = op
            ops_count += 1

    schemas: dict[str, Any] = {}
    for dm in data_models[:50]:
        sym = re.sub(r"[^A-Za-z0-9_.-]", "_", str(dm.get("symbol") or "")).strip("_")
        if sym and sym not in schemas:
            schemas[sym] = {
                "type": "object",
                "description": f"Inféré depuis {dm.get('kind')} ({dm.get('path')}:{dm.get('start_line')})",
            }

    sec_text = " ".join(str(s) for s in sec_bounds).lower()
    has_auth = any(tok in sec_text for tok in ("bearer", "jwt", "oauth", "authorize", "securityfilterchain"))
    components: dict[str, Any] = {}
    if schemas:
        components["schemas"] = schemas
    if has_auth:
        components["securitySchemes"] = {
            "bearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}
        }

    doc: dict[str, Any] = {
        "openapi": "3.1.0",
        "info": {
            "title": f"{project_name} (OpenAPI inféré)",
            "version": version,
            "description": "Contrat OpenAPI 3.1.0 inféré statiquement depuis le code source par Argos Architect.",
        },
        "tags": [{"name": t} for t in sorted(tags_seen)],
        "paths": dict(sorted(paths.items())),
    }
    if components:
        doc["components"] = components

    rendered = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=120)
    leaked = contains_unredacted_secret(rendered)
    if leaked:
        raise AuditError(
            ErrorCode.SECRET_EXPOSURE_BLOCKED,
            f"Secret non masqué détecté dans OpenAPI exporté: {', '.join(leaked)}.",
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(rendered, encoding="utf-8")
    return {
        "path": str(output_path),
        "openapi_version": "3.1.0",
        "paths_count": len(paths),
        "operations_count": ops_count,
        "schemas_count": len(schemas),
    }


def export_structurizr_dsl(
    topology: dict[str, Any],
    output_path: Path,
    project_name: str | None = None,
    surfaces_res: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Génère un modèle Structurizr DSL (`workspace.dsl`) pour les vues Contexte & Conteneurs."""
    apps = topology.get("applications") or []
    inter = topology.get("inter_service_signals") or {}
    proj = project_name or (apps[0]["name"] if apps else "Application")

    datastores = sorted({ds for a in apps for ds in a.get("datastores", [])} | set(inter.get("shared_datastores", [])))
    brokers = sorted({br for a in apps for br in a.get("brokers", [])} | set(inter.get("shared_brokers", [])))

    lines: list[str] = [
        f'workspace "{_dsl_quote(proj)}" "Cartographie C4 générée statiquement par Argos Architect" {{',
        "",
        "    model {",
        '        user = person "Utilisateur / Client API" "Consomme les interfaces exposées."',
        f'        system = softwareSystem "{_dsl_quote(proj)}" "Système analysé ({topology.get("topology", "local")})." {{',
    ]

    container_ids: dict[str, str] = {}
    for idx, app in enumerate(apps, start=1):
        cname = str(app.get("name") or f"app-{idx}")
        cid = _safe_dsl_id(f"c_{cname}")
        container_ids[cname] = cid
        tech = _dsl_quote(", ".join(app.get("frameworks") or []) or str(app.get("ecosystem") or "Code"))
        role = _dsl_quote(str(app.get("role") or "container"))
        lines.append(f'            {cid} = container "{_dsl_quote(cname)}" "Rôle: {role}" "{tech}"')
    if not apps:
        container_ids[proj] = "c_main"
        lines.append(f'            c_main = container "{_dsl_quote(proj)}" "Application principale" "Code"')

    lines.append("        }")
    lines.append("")

    ext_ids: list[str] = []
    for ds in datastores:
        did = _safe_dsl_id(f"ext_ds_{ds}")
        ext_ids.append(did)
        lines.append(f'        {did} = softwareSystem "{_dsl_quote(ds)}" "Stockage de données externe" "External,Database"')
    for br in brokers:
        bid = _safe_dsl_id(f"ext_br_{br}")
        ext_ids.append(bid)
        lines.append(f'        {bid} = softwareSystem "{_dsl_quote(br)}" "Bus / Broker asynchrone" "External,Broker"')

    lines.append("")
    first_cid = next(iter(container_ids.values()))
    lines.append(f'        user -> {first_cid} "Appelle (HTTP / UI / API)"')
    for app in apps:
        src_cid = container_ids[str(app.get("name") or proj)]
        for ds in app.get("datastores", []):
            lines.append(f'        {src_cid} -> {_safe_dsl_id(f"ext_ds_{ds}")} "Lit / écrit"')
        for br in app.get("brokers", []):
            lines.append(f'        {src_cid} -> {_safe_dsl_id(f"ext_br_{br}")} "Publie / consomme"')

    seen_dsl_edges: set[tuple[str, str]] = set()
    for link in inter.get("compose_dependencies") or []:
        if not isinstance(link, dict):
            continue
        src_name = link.get("source") or link.get("from")
        if not src_name:
            continue
        targets = link.get("depends_on") if "depends_on" in link else ([link["to"]] if link.get("to") else [])
        if isinstance(targets, str):
            targets = [targets]
        f_id = container_ids.get(str(src_name))
        for dst_name in targets or []:
            t_id = container_ids.get(str(dst_name))
            if f_id and t_id and f_id != t_id and (f_id, t_id) not in seen_dsl_edges:
                seen_dsl_edges.add((f_id, t_id))
                lines.append(f'        {f_id} -> {t_id} "Dépend de (Compose)"')

    lines.extend(
        [
            "    }",
            "",
            "    views {",
            '        systemContext system "SystemContext" {',
            "            include *",
            "            autoLayout",
            "        }",
            "",
            '        container system "Containers" {',
            "            include *",
            "            autoLayout",
            "        }",
            "",
            "        styles {",
            '            element "Software System" {',
            "                background #1B365D",
            "                color #FFFFFF",
            "            }",
            '            element "Container" {',
            "                background #2B4C7E",
            "                color #FFFFFF",
            "            }",
            '            element "External" {',
            "                background #475569",
            "                color #FFFFFF",
            "            }",
            '            element "Database" {',
            "                shape Cylinder",
            "                background #059669",
            "            }",
            "        }",
            "    }",
            "}",
        ]
    )

    dsl_text = "\n".join(lines) + "\n"
    leaked = contains_unredacted_secret(dsl_text)
    if leaked:
        raise AuditError(
            ErrorCode.SECRET_EXPOSURE_BLOCKED,
            f"Secret non masqué détecté dans workspace.dsl: {', '.join(leaked)}.",
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(dsl_text, encoding="utf-8")
    return {
        "path": str(output_path),
        "containers_count": len(container_ids),
        "external_systems_count": len(ext_ids),
    }


def export_madr_files(
    adrs: Sequence[dict[str, Any]],
    output_dir: str | Path,
) -> dict[str, Any]:
    """Exporte une liste d'ADR au format Markdown MADR v3 (`ADR-NNN-<slug>.md`)."""
    out = Path(output_dir).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    files: list[str] = []
    today_iso = date.today().isoformat()
    for idx, adr in enumerate(adrs, start=1):
        adr_id = str(adr.get("adr_id") or f"ADR-{idx:03d}").strip()
        title = str(adr.get("title") or adr_id).strip()
        slug = re.sub(r"[^a-z0-9-]+", "-", title.lower()).strip("-") or "decision"
        status = str(adr.get("status") or "PROPOSED_TO_CONFIRM").strip()
        madr_status = "accepted" if status.upper() == "VALIDATED" else "proposed"
        qualification = str(adr.get("qualification") or "DECLARED").strip()
        decision = str(adr.get("decision") or "-").strip()
        context_txt = str(adr.get("context") or f"Décision architecturale recensée pour `{title}`.").strip()
        rationale = str(adr.get("rationale") or "Non renseigné.").strip()
        options = adr.get("considered_options") or [decision]
        consequences = str(adr.get("consequences") or "À valider lors de la revue d'architecture.").strip()
        decision_makers = str(adr.get("decision_makers") or "Comité Architecture (CAT)").strip()
        comps = ", ".join(adr.get("linked_components") or []) or "-"
        reqs = ", ".join(adr.get("linked_requirements") or []) or "-"
        findings = ", ".join(adr.get("linked_findings") or []) or "-"
        options_md = "\n".join(f"- {opt}" for opt in options)
        md = (
            "---\n"
            f"status: {madr_status}\n"
            f"date: {adr.get('date') or today_iso}\n"
            f"decision-makers: {decision_makers}\n"
            f"qualification: {qualification}\n"
            "---\n\n"
            f"# {adr_id} — {title}\n\n"
            "## Contexte et problème\n\n"
            f"{context_txt}\n\n"
            "## Options envisagées\n\n"
            f"{options_md}\n\n"
            "## Décision retenue\n\n"
            f"{decision}\n\n"
            "## Justification\n\n"
            f"{rationale}\n\n"
            "## Conséquences\n\n"
            f"{consequences}\n\n"
            "## Traçabilité Argos Architect\n\n"
            f"- **Statut interne :** `{status}`\n"
            f"- **Qualification :** `{qualification}`\n"
            f"- **Composants liés :** {comps}\n"
            f"- **Exigences liées :** {reqs}\n"
            f"- **Constats liés :** {findings}\n"
        )
        leaked = contains_unredacted_secret(md)
        if leaked:
            raise AuditError(
                ErrorCode.SECRET_EXPOSURE_BLOCKED,
                f"Secret non masqué détecté dans {adr_id}: {', '.join(leaked)}.",
            )
        target = out / f"{adr_id}-{slug[:48]}.md"
        target.write_text(md, encoding="utf-8")
        files.append(str(target))
    return {"output_dir": str(out), "count": len(files), "files": files}


def export_backstage_techdocs(
    output_dir: str | Path,
    techdocs_dir: str | Path | None = None,
    *,
    project_name: str = "Application",
) -> dict[str, Any]:
    """Génère un bundle Backstage TechDocs (`mkdocs.yml` + `docs/`) depuis un dossier Argos Architect."""
    src_root = Path(output_dir).expanduser().resolve()
    target_root = Path(techdocs_dir).expanduser().resolve() if techdocs_dir else src_root / "techdocs"
    docs_dir = target_root / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)

    nav_entries: list[dict[str, str]] = [{"Accueil": "index.md"}]
    copied_docs: list[str] = []
    copied_assets: list[str] = []

    candidates = [
        ("Vue d'ensemble projet", "01-project-overview.md", [src_root / "01-project-overview.md", src_root / "specs" / "01-project-overview.md"]),
        ("Spécifications fonctionnelles", "02-functional-specifications.md", [src_root / "02-functional-specifications.md", src_root / "specs" / "02-functional-specifications.md"]),
        ("Spécifications techniques", "03-technical-specifications.md", [src_root / "03-technical-specifications.md", src_root / "specs" / "03-technical-specifications.md"]),
        ("Synthèse Audit d'architecture", "architecture-overview.md", [src_root / "architecture-overview.md", src_root.parent / "architecture-overview.md"]),
        ("DAT arc42", "dat.md", [src_root / "dat.md", src_root / "dat" / "dat.md", src_root.parent / "dat" / "dat.md"]),
    ]

    for title, dest_name, paths in candidates:
        found = next((p for p in paths if p.is_file()), None)
        if found is None:
            continue
        content = found.read_text(encoding="utf-8", errors="replace")
        leaked = contains_unredacted_secret(content)
        if leaked:
            raise AuditError(
                ErrorCode.SECRET_EXPOSURE_BLOCKED,
                f"Secret non masqué détecté lors de l'export TechDocs ({found.name}): {', '.join(leaked)}.",
            )
        (docs_dir / dest_name).write_text(content, encoding="utf-8")
        nav_entries.append({title: dest_name})
        copied_docs.append(dest_name)

    # Copie des figures PNG générées dans docs/assets/
    assets_dir = docs_dir / "assets"
    for fig_dir in (src_root / "figures", src_root / "specs" / "figures"):
        if fig_dir.is_dir():
            for png in sorted(fig_dir.glob("*.png")):
                assets_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(png, assets_dir / png.name)
                if png.name not in copied_assets:
                    copied_assets.append(png.name)

    # Page d'accueil docs/index.md
    index_lines = [
        f"# {project_name} — Documentation d'architecture (Argos Architect)",
        "",
        "Documentation générée automatiquement pour **Backstage TechDocs**.",
        "",
        "## Documents inclus",
        "",
    ]
    for entry in nav_entries[1:]:
        for k, v in entry.items():
            index_lines.append(f"- [{k}]({v})")
    if len(nav_entries) == 1:
        index_lines.append("- *Aucun livrable Markdown source trouvé dans le dossier.*")

    aac_links: list[str] = []
    for label, fname in (
        ("Contrat OpenAPI 3.1 inféré", "openapi-inferred.yaml"),
        ("Modèle Structurizr C4", "workspace.dsl"),
        ("Architecture FINOS CALM", "calm.json"),
    ):
        cand = next((p for p in (src_root / fname, src_root / "specs" / fname) if p.is_file()), None)
        if cand is not None:
            aac_links.append(f"- **{label} :** `{cand.name}`")
    if aac_links:
        index_lines.extend(["", "## Artefacts Architecture-as-Code", "", *aac_links])

    index_txt = "\n".join(index_lines) + "\n"
    (docs_dir / "index.md").write_text(index_txt, encoding="utf-8")

    mkdocs_cfg = {
        "site_name": f"{project_name} — Argos Architect",
        "plugins": ["techdocs-core"],
        "markdown_extensions": [
            {
                "pymdownx.superfences": {
                    "custom_fences": [
                        {
                            "name": "mermaid",
                            "class": "mermaid",
                        }
                    ]
                }
            }
        ],
        "nav": nav_entries,
    }
    mkdocs_path = target_root / "mkdocs.yml"
    mkdocs_path.write_text(yaml.safe_dump(mkdocs_cfg, sort_keys=False, allow_unicode=True), encoding="utf-8")

    return {
        "path": str(target_root),
        "mkdocs_path": str(mkdocs_path),
        "docs_count": len(copied_docs) + 1,
        "docs": ["index.md", *copied_docs],
        "assets_count": len(copied_assets),
    }


def _collect_adrs_for_madr(out: Path) -> list[dict[str, Any]]:
    """Collecte les ADR depuis `dat-knowledge.json` ou `myarchitec-graph.json` voisins."""
    adrs: list[dict[str, Any]] = []
    for dat_cand in (
        out / "dat-knowledge.json",
        out / "dat" / "dat-knowledge.json",
        out.parent / "dat" / "dat-knowledge.json",
        out.parent / "dat-knowledge.json",
    ):
        if dat_cand.is_file():
            try:
                raw = json.loads(dat_cand.read_text(encoding="utf-8"))
                adrs.extend(raw.get("adrs_validated") or [])
                adrs.extend(raw.get("adrs_proposed") or [])
                if adrs:
                    return adrs
            except Exception:
                pass
    for graph_cand in (out / "myarchitec-graph.json", out.parent / "myarchitec-graph.json"):
        if graph_cand.is_file():
            try:
                raw = json.loads(graph_cand.read_text(encoding="utf-8"))
                for node in raw.get("nodes") or []:
                    if node.get("kind") == "adr":
                        attrs = node.get("attributes") or {}
                        adrs.append(
                            {
                                "adr_id": node.get("external_id") or node.get("id"),
                                "title": node.get("label") or node.get("external_id"),
                                "status": attrs.get("status") or "PROPOSED_TO_CONFIRM",
                                "decision": attrs.get("decision") or node.get("label"),
                                "qualification": node.get("qualification") or "DECLARED",
                            }
                        )
            except Exception:
                pass
    return adrs


def export_spec_artifacts(
    output_dir: str | Path,
    source_path: str | Path | None = None,
    formats: Sequence[Literal["openapi", "structurizr", "calm", "techdocs", "madr"]] = ("openapi", "structurizr"),
    project_name: str | None = None,
    ref: str | None = None,
) -> dict[str, Any]:
    """Exporte `openapi-inferred.yaml`, `workspace.dsl` et/ou `calm.json` depuis `work/` ou `source_path`."""
    out = prepare_output_dir(Path(output_dir), create_evidence=False, create_work=True)
    work_dir = out / "work"
    topo_file = work_dir / "topology.json"
    surf_file = work_dir / "spec-surfaces.json"

    if topo_file.is_file() and surf_file.is_file():
        topo = json.loads(topo_file.read_text(encoding="utf-8"))
        surf = json.loads(surf_file.read_text(encoding="utf-8"))
    elif source_path is not None:
        topo = discover_project_topology(source_path, ref=ref)
        surf = extract_specification_surfaces(source_path, ref=ref)
        topo_file.write_text(json.dumps(topo, indent=2, ensure_ascii=False), encoding="utf-8")
        surf_file.write_text(json.dumps(surf, indent=2, ensure_ascii=False), encoding="utf-8")
    else:
        raise AuditError(
            ErrorCode.INVALID_INPUT,
            f"Fichiers `work/topology.json` et `work/spec-surfaces.json` introuvables dans '{out}' et aucun `source_path` fourni.",
        )

    resolved_name = project_name
    if not resolved_name:
        draft_file = work_dir / "spec-data.draft.json"
        if draft_file.is_file():
            try:
                draft_name = str(json.loads(draft_file.read_text(encoding="utf-8")).get("project_name") or "").strip()
                if draft_name and draft_name.lower() not in {"repo", "src"}:
                    resolved_name = draft_name
            except Exception:
                pass
    if not resolved_name:
        apps = topo.get("applications") or []
        raw_src = topo.get("source")
        if (topo.get("topology") == "monorepo" or len(apps) > 1) and isinstance(raw_src, dict):
            try:
                resolved_name = infer_project_name(SourceDescriptor.model_validate(raw_src))
            except Exception:
                resolved_name = None
        if not resolved_name:
            resolved_name = (apps[0].get("name") if apps else None) or out.name

    exported: dict[str, Any] = {}
    if "openapi" in formats:
        exported["openapi"] = export_inferred_openapi(
            surf,
            out / "openapi-inferred.yaml",
            project_name=str(resolved_name),
        )
    if "structurizr" in formats:
        exported["structurizr"] = export_structurizr_dsl(
            topo,
            out / "workspace.dsl",
            project_name=str(resolved_name),
            surfaces_res=surf,
        )
    if "calm" in formats:
        exported["calm"] = export_calm_architecture(
            topo,
            surf,
            out / "calm.json",
            project_name=str(resolved_name),
        )
    if "techdocs" in formats:
        exported["techdocs"] = export_backstage_techdocs(
            out,
            out / "techdocs",
            project_name=str(resolved_name),
        )
    if "madr" in formats:
        adrs = _collect_adrs_for_madr(out)
        exported["madr"] = export_madr_files(adrs, out / "adr")

    return {
        "output_dir": str(out),
        "project_name": str(resolved_name),
        "formats": list(formats),
        "artifacts": exported,
    }
