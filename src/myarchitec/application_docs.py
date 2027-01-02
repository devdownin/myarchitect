"""Génération unifiée d'un seul DAA, d'un seul DAT et d'un seul DEX par application multi-dépôts."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
import json
from pathlib import Path
from typing import Any

from myarchitec.common.application_scope import (
    ApplicationSpec,
    ApplicationWorkspace,
    ResolvedService,
    application_slug,
)
from myarchitec.daa import generate_daa
from myarchitec.dat import generate_dat
from myarchitec.dex import generate_dex
from myarchitec.report_mcp.dossier_front import write_synthesis


def _provenance_block(spec: ApplicationSpec, resolved: Sequence[ResolvedService]) -> dict[str, Any]:
    return {
        "name": spec.name,
        "slug": application_slug(spec.name),
        "title": spec.title,
        "owner": spec.owner,
        "system": spec.system,
        "origin": spec.origin,
        "declared_in": spec.declared_in,
        "services": [r.as_dict() for r in resolved],
    }


def _provenance_markdown(spec: ApplicationSpec, resolved: Sequence[ResolvedService]) -> str:
    lines = [
        "",
        "---",
        "",
        "## Périmètre applicatif (dépôts analysés)",
        "",
        f"Application **{spec.title}** (`{spec.origin}`"
        + (f", propriétaire `{spec.owner}`" if spec.owner else "")
        + (f", système `{spec.system}`" if spec.system else "")
        + f") — **{len(resolved)} dépôt(s)** consolidé(s) dans ce document unique.",
        "",
        "| Service | Rôle | Source | Référence / Commit |",
        "|---|---|---|---|",
    ]
    for item in resolved:
        ref_parts = [p for p in (item.descriptor.tag or item.descriptor.branch, (item.descriptor.commit or "")[:12] or None) if p]
        ref_label = " · ".join(ref_parts) or (item.descriptor.directory_sha256 or "—")[:12]
        role = item.spec.role or ("déploiement" if item.spec.is_deployment else "service")
        lines.append(f"| `{item.spec.name}` | {role} | `{item.spec.source}` | `{ref_label}` |")
    lines.append("")
    return "\n".join(lines)


def _stamp_outputs(
    result: dict[str, Any],
    spec: ApplicationSpec,
    resolved: Sequence[ResolvedService],
) -> dict[str, Any]:
    """Enrichit les fichiers JSON/Markdown produits avec la table de provenance multi-dépôts."""
    prov = _provenance_block(spec, resolved)
    files = result.get("generated_files") or {}
    if json_path := files.get("json"):
        p = Path(json_path)
        if p.is_file():
            try:
                payload = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    payload["application_scope"] = prov
                    p.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
            except (OSError, ValueError):
                pass
    if md_path := files.get("md"):
        p = Path(md_path)
        if p.is_file():
            text = p.read_text(encoding="utf-8")
            if "## Périmètre applicatif (dépôts analysés)" not in text:
                p.write_text(text.rstrip() + "\n" + _provenance_markdown(spec, resolved), encoding="utf-8")
    return {**result, "application": prov}


def generate_application_daa(
    spec: ApplicationSpec,
    output_dir: str | Path,
    *,
    extra_excludes: Sequence[str] = (),
    formats: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Produit un unique DAA consolidé pour tous les dépôts de ``spec``."""
    with ApplicationWorkspace(spec, extra_excludes=extra_excludes) as (workspace_root, resolved, _linker):
        res = generate_daa(
            workspace_root,
            output_dir,
            project_name=spec.title,
            extra_excludes=extra_excludes,
            formats=formats,
        )
        return _stamp_outputs(res, spec, resolved)


def generate_application_dat(
    spec: ApplicationSpec,
    output_dir: str | Path,
    *,
    extra_excludes: Sequence[str] = (),
    component_id: str | None = None,
    mapping_file: str | Path | None = None,
    octopus_url: str | None = None,
    octopus_space: str | None = None,
    octopus_project: str | None = None,
    octopus_api_key_env: str = "OCTOPUS_API_KEY",
    octopus_snapshot_path: str | Path | None = None,
    template_path: str | Path | None = None,
    stale_after_days: int = 7,
    formats: Sequence[str] | None = None,
    strict_mode: bool = False,
) -> dict[str, Any]:
    """Produit un unique DAT arc42 consolidé pour tous les dépôts de ``spec``."""
    from myarchitec.dat.generator import DAT_FORMATS

    chosen = tuple(formats) if formats is not None else DAT_FORMATS
    with ApplicationWorkspace(spec, extra_excludes=extra_excludes) as (workspace_root, resolved, _linker):
        res = generate_dat(
            workspace_root,
            output_dir,
            component_id=component_id or application_slug(spec.name),
            mapping_file=mapping_file,
            octopus_url=octopus_url,
            octopus_space=octopus_space,
            octopus_project=octopus_project,
            octopus_api_key_env=octopus_api_key_env,
            octopus_snapshot_path=octopus_snapshot_path,
            template_path=template_path,
            stale_after_days=stale_after_days,
            formats=chosen,  # type: ignore[arg-type]
            strict_mode=strict_mode,
        )
        return _stamp_outputs(res, spec, resolved)


def generate_application_dex(
    spec: ApplicationSpec,
    output_dir: str | Path,
    *,
    extra_excludes: Sequence[str] = (),
    formats: Sequence[str] | None = None,
    data_path: str | Path | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Produit un unique DEX consolidé pour tous les dépôts de ``spec``."""
    with ApplicationWorkspace(spec, extra_excludes=extra_excludes) as (workspace_root, resolved, _linker):
        res = generate_dex(
            workspace_root,
            output_dir,
            project_name=spec.title,
            extra_excludes=extra_excludes,
            formats=formats,
            data_path=data_path,
            today=today,
        )
        return _stamp_outputs(res, spec, resolved)


def generate_application_suite(
    spec: ApplicationSpec,
    output_dir: str | Path,
    *,
    extra_excludes: Sequence[str] = (),
    daa_formats: Sequence[str] | None = None,
    dat_formats: Sequence[str] | None = None,
    dex_formats: Sequence[str] | None = None,
    strict_mode: bool = False,
    data_path: str | Path | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Monte les dépôts de ``spec`` une seule fois et produit 1 DAA, 1 DAT et 1 DEX consolidés."""
    from myarchitec.dat.generator import DAT_FORMATS

    out = Path(output_dir).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    chosen_dat = tuple(dat_formats) if dat_formats is not None else DAT_FORMATS
    with ApplicationWorkspace(spec, extra_excludes=extra_excludes) as (workspace_root, resolved, linker):
        daa = _stamp_outputs(
            generate_daa(workspace_root, out / "daa", project_name=spec.title, extra_excludes=extra_excludes, formats=daa_formats),
            spec,
            resolved,
        )
        dat = _stamp_outputs(
            generate_dat(
                workspace_root,
                out / "dat",
                component_id=application_slug(spec.name),
                formats=chosen_dat,  # type: ignore[arg-type]
                strict_mode=strict_mode,
            ),
            spec,
            resolved,
        )
        dex = _stamp_outputs(
            generate_dex(workspace_root, out / "dex", project_name=spec.title, extra_excludes=extra_excludes, formats=dex_formats, data_path=data_path, today=today),
            spec,
            resolved,
        )
        front = write_synthesis(out, spec.title, url=linker.url if linker else None)
    prov = _provenance_block(spec, resolved)
    return {
        "application": prov,
        "output_dir": str(out),
        "daa": daa["generated_files"],
        "dat": dat["generated_files"],
        "dex": dex["generated_files"],
        "artifacts": {
            **{f"daa_{k}": v for k, v in (daa.get("generated_files") or {}).items()},
            **{f"dat_{k}": v for k, v in (dat.get("generated_files") or {}).items()},
            **{f"dex_{k}": v for k, v in (dex.get("generated_files") or {}).items()},
            **front,
        },
        "primary_html": (dat.get("generated_files") or {}).get("html") or (daa.get("generated_files") or {}).get("html"),
    }


__all__ = [
    "generate_application_daa",
    "generate_application_dat",
    "generate_application_dex",
    "generate_application_suite",
]
