"""Export structuré des livrables Markdown d'Argos Architect vers Argos RAG (AS-RAG).

Ce module prépare un corpus propre, dédoublonné et versionné par ``component_id`` à partir
d'un dossier ``audit-output/`` généré par Argos Architect :

- **Uniquement le Markdown métier** (``dex.md``, ``dat.md``, ``daa.md``, ``specs/*.md``,
  ``adr/ADR-*.md``, ``dossier-index.md``, ``kafka-flow.md``, ``pr-impact.md``,
  ``remediation-issues.md``) : les doublons ``.docx`` / ``.html`` / ``.json`` et les dossiers
  techniques (``work/``, ``raw/``, ``evidence/``, ``rag/``) sont écartés pour préserver la
  précision du retrieval hybride et du reranker d'Argos RAG.
- **En-tête YAML canonique** (``argos-rag-doc/v1``) portant ``argos_component_id``,
  ``argos_system``, ``argos_owner``, ``argos_doc_type``, ``argos_commit_sha``,
  ``argos_generated_at`` et ``argos_source_file``.
- **Identité explicite** (règle ARGOS A1.2) : lue depuis ``catalog-info.yaml``, un manifeste
  de supervision présent dans ``audit-output/``, ou ``component_id`` fourni explicitement.
  Aucun identifiant n'est deviné depuis un nom de répertoire.
- **Garde anti-fuite** : tout secret non masqué bloque l'export (``SECRET_EXPOSURE_BLOCKED``).
- **Réconciliation** : les anciens fichiers ``.md`` qui ne font plus partie de l'export du
  composant sont retirés du dossier cible afin qu'Argos RAG les purge à sa prochaine
  synchronisation.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import re
import subprocess
from typing import Any

from pydantic import ValidationError

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.redaction import contains_unredacted_secret
from myarchitec.common.supervision_manifest import ComponentIdentity, SupervisionManifest
from myarchitec.repo_mcp.catalog_info import IdentityResolver

RAG_SCHEMA_VERSION = "argos-rag-doc/v1"
MANIFEST_FILENAME = "_rag-manifest.json"
_SKIP_DIRS = frozenset({"work", "raw", "evidence", "rag", "figures", "assets", ".git", "__pycache__"})
_FRONTMATTER_RE = re.compile(r"\A---\r?\n.*?\r?\n---\r?\n+", re.DOTALL)


def _classify_doc(rel_posix: str) -> str | None:
    """Classe un livrable Markdown d'audit-output par type Argos RAG, ou None s'il est hors périmètre."""
    parts = rel_posix.split("/")
    if any(part in _SKIP_DIRS for part in parts[:-1]):
        return None
    name = parts[-1].lower()
    parent = parts[-2].lower() if len(parts) >= 2 else ""

    if name == "dex.md" or parent == "dex":
        return "DEX"
    if name == "dat.md" or parent == "dat":
        return "DAT"
    if name == "daa.md" or parent == "daa":
        return "DAA"
    if parent == "specs":
        return "SPEC"
    if parent in ("adr", "adrs") or name.startswith("adr-"):
        return "ADR"
    if name == "dossier-index.md":
        return "DOSSIER"
    if name == "kafka-flow.md":
        return "KAFKA_FLOW"
    if name == "pr-impact.md":
        return "PR_IMPACT"
    if name == "arch-diff.md":
        return "ARCH_DIFF"
    if name == "system-landscape.md":
        return "SYSTEM_LANDSCAPE"
    if name == "domain-ontology.md":
        return "ONTOLOGY"
    if name == "application.md" and "applications" in parts[:-1]:
        return "APPLICATION_DOSSIER"
    if name == "remediation-issues.md":
        return "REMEDIATION"
    if name in ("audit-report.md", "executive-summary.md"):
        return "AUDIT"
    return None


def _strip_frontmatter(text: str) -> str:
    return _FRONTMATTER_RE.sub("", text, count=1)


def _yaml_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", "")
    return f'"{escaped}"'


def _format_frontmatter(fields: dict[str, str]) -> str:
    lines = ["---"]
    for key, value in fields.items():
        if value:
            lines.append(f"{key}: {_yaml_quote(value)}")
    lines.append("---")
    lines.append("")
    return "\n".join(lines) + "\n"


def _git_head_sha(source_path: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(source_path), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    sha = proc.stdout.strip()
    return sha if proc.returncode == 0 and sha else None


def _resolve_identity(
    audit_dir: Path,
    source_path: Path | None,
    component_id: str | None,
    system: str | None,
    owner: str | None,
) -> tuple[dict[str, str], str | None]:
    """Résout (identité, commit_manifeste) sans jamais inventer un component_id."""
    resolved: dict[str, str] = {}
    manifest_commit: str | None = None

    if source_path is not None and source_path.is_dir():
        resolver = IdentityResolver(source_path)
        info = resolver.identity_of(source_path)
        if info.get("status") == "declared":
            for key in ("component_id", "system", "owner"):
                if info.get(key):
                    resolved[key] = str(info[key])

    if not resolved.get("component_id"):
        manifests = sorted(audit_dir.glob("*.supervision-manifest.json"))
        if len(manifests) == 1:
            try:
                manifest = SupervisionManifest.model_validate(
                    json.loads(manifests[0].read_text(encoding="utf-8"))
                )
                resolved["component_id"] = manifest.component.component_id
                if manifest.component.system:
                    resolved.setdefault("system", manifest.component.system)
                if manifest.component.owner:
                    resolved.setdefault("owner", manifest.component.owner)
                manifest_commit = manifest.source.commit
            except (OSError, json.JSONDecodeError, ValidationError):
                pass

    if component_id:
        resolved["component_id"] = component_id.strip()
    if system:
        resolved["system"] = system.strip()
    if owner:
        resolved["owner"] = owner.strip()

    if not resolved.get("component_id"):
        raise AuditError(
            ErrorCode.INVALID_INPUT,
            "Identité du composant absente : déclarez un `catalog-info.yaml` dans `--source`, "
            "placez un `*.supervision-manifest.json` dans le dossier d'audit, ou passez `--component-id`.",
        )

    try:
        validated = ComponentIdentity.model_validate({
            "component_id": resolved["component_id"],
            "system": resolved.get("system") or "default",
            "owner": resolved.get("owner") or "unknown",
        })
    except ValidationError as exc:
        raise AuditError(
            ErrorCode.INVALID_INPUT,
            f"component_id invalide « {resolved['component_id']} » : {exc.errors()[0]['msg']}",
        ) from exc

    resolved["component_id"] = validated.component_id
    return resolved, manifest_commit


def _collect_markdown_files(audit_dir: Path) -> list[tuple[Path, str, str]]:
    found: list[tuple[Path, str, str]] = []
    for path in sorted(audit_dir.rglob("*.md")):
        if not path.is_file() or path.is_symlink():
            continue
        rel_posix = path.relative_to(audit_dir).as_posix()
        doc_type = _classify_doc(rel_posix)
        if doc_type is None:
            continue
        found.append((path, rel_posix, doc_type))
    return found


def _synthesize_ontology_markdown(audit_dir: Path) -> str | None:
    """Synthétise un document Markdown `domain-ontology.md` depuis `system-landscape.json` ou `application.json`."""
    sources: list[tuple[str, dict[str, Any]]] = []
    sl_path = audit_dir / "system-landscape.json"
    if sl_path.is_file():
        try:
            sl_data = json.loads(sl_path.read_text(encoding="utf-8"))
            if isinstance(sl_data, dict) and isinstance(sl_data.get("domain_ontology"), dict):
                sources.append(("system-landscape.json", sl_data["domain_ontology"]))
        except (OSError, ValueError):
            pass
    apps_dir = audit_dir / "applications"
    if apps_dir.is_dir():
        for app_json in sorted(apps_dir.glob("*/application.json")):
            try:
                adata = json.loads(app_json.read_text(encoding="utf-8"))
                if isinstance(adata, dict) and isinstance(adata.get("domain_ontology"), dict):
                    sources.append((app_json.relative_to(audit_dir).as_posix(), adata["domain_ontology"]))
            except (OSError, ValueError):
                continue

    concepts: list[dict[str, Any]] = []
    drifts: list[dict[str, Any]] = []
    seen_c: set[tuple[str, tuple[str, ...]]] = set()
    for _src, onto in sources:
        for c in onto.get("canonical_concepts") or []:
            if not isinstance(c, dict):
                continue
            key = (str(c.get("canonical_name") or ""), tuple(sorted(c.get("applications") or [])))
            if key[0] and key not in seen_c:
                seen_c.add(key)
                concepts.append(c)
        for df in onto.get("drift_findings") or []:
            if isinstance(df, dict):
                drifts.append(df)

    if not concepts and not drifts:
        return None

    lines = [
        "# Ontologie & Concepts Métier Partagés",
        "",
        "Glossaire canonique des concepts métier alignés entre dépôts et langages (Java / C# / Python).",
        "",
    ]
    if concepts:
        lines.extend(["## Concepts canoniques", ""])
        for c in concepts:
            apps = ", ".join(c.get("applications") or [])
            langs = " / ".join(c.get("languages") or [])
            fields = ", ".join((c.get("shared_fields") or [])[:12]) or "—"
            channels = ", ".join(c.get("shared_channels") or []) or "—"
            lines.append(
                f"### {c.get('canonical_name')} (`{c.get('concept_id', '')}` — {c.get('qualification', 'INFERRED')})"
            )
            lines.append("")
            lines.append(f"- **Applications :** {apps} ({langs})")
            lines.append(f"- **Score d'alignement :** {c.get('score')}")
            lines.append(f"- **Champs partagés :** {fields}")
            lines.append(f"- **Canaux partagés :** {channels}")
            occs = [
                f"`{o.get('app')}:{o.get('name')}` (`{o.get('evidence')}`)"
                for o in (c.get("occurrences") or [])
                if isinstance(o, dict) and o.get("name")
            ]
            if occs:
                lines.append(f"- **Implémentations :** {', '.join(occs)}")
            lines.append("")
    if drifts:
        lines.extend(["## Dérives de types détectées (`SL-CONCEPT-DRIFT`)", ""])
        for df in drifts:
            lines.append(f"- **{df.get('subject', '')}** : {df.get('message', '')}")
        lines.append("")
    return "\n".join(lines)


def export_rag_corpus(
    audit_dir: str | Path,
    output_dir: str | Path | None = None,
    source_path: str | Path | None = None,
    component_id: str | None = None,
    system: str | None = None,
    owner: str | None = None,
    commit: str | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, Any]:
    """Exporte les livrables Markdown d'``audit_dir`` vers ``<output_dir>/<component_id>/`` avec frontmatter Argos RAG."""
    audit_root = Path(audit_dir).expanduser().resolve()
    if not audit_root.is_dir():
        raise AuditError(ErrorCode.INVALID_INPUT, f"Dossier d'audit introuvable : {audit_root}")

    src_root = Path(source_path).expanduser().resolve() if source_path else None
    identity, manifest_commit = _resolve_identity(audit_root, src_root, component_id, system, owner)
    comp_id = identity["component_id"]

    candidates = _collect_markdown_files(audit_root)
    has_explicit_ontology = any(rel == "domain-ontology.md" for _p, rel, _dt in candidates)
    synth_ontology = None if has_explicit_ontology else _synthesize_ontology_markdown(audit_root)
    if not candidates and not synth_ontology:
        raise AuditError(
            ErrorCode.INVALID_INPUT,
            f"Aucun livrable Markdown exploitable trouvé dans {audit_root} (attendu : dex.md, dat.md, daa.md, specs/*.md, ADR-*.md…).",
        )

    # Vérification anti-fuite AVANT toute écriture : tout secret non masqué bloque l'export complet.
    contents: list[tuple[str, str, str]] = []
    corpus_hasher = hashlib.sha256()
    for path, rel_posix, doc_type in candidates:
        raw = path.read_text(encoding="utf-8", errors="replace")
        body = _strip_frontmatter(raw).lstrip("\r\n")
        if not body.strip():
            continue
        if found_secrets := contains_unredacted_secret(body):
            raise AuditError(
                ErrorCode.SECRET_EXPOSURE_BLOCKED,
                f"Secret non masqué détecté dans {rel_posix} ({', '.join(found_secrets)}) : export RAG bloqué.",
            )
        corpus_hasher.update(rel_posix.encode("utf-8"))
        corpus_hasher.update(b"\0")
        corpus_hasher.update(body.encode("utf-8"))
        contents.append((rel_posix, doc_type, body))

    if synth_ontology and synth_ontology.strip():
        if found_secrets := contains_unredacted_secret(synth_ontology):
            raise AuditError(
                ErrorCode.SECRET_EXPOSURE_BLOCKED,
                f"Secret non masqué détecté dans domain-ontology.md ({', '.join(found_secrets)}) : export RAG bloqué.",
            )
        corpus_hasher.update(b"domain-ontology.md\0")
        corpus_hasher.update(synth_ontology.encode("utf-8"))
        contents.append(("domain-ontology.md", "ONTOLOGY", synth_ontology))

    if not contents:
        raise AuditError(ErrorCode.INVALID_INPUT, f"Tous les livrables Markdown de {audit_root} sont vides.")

    resolved_commit = (
        commit.strip()
        if commit and commit.strip()
        else (
            (_git_head_sha(src_root) if src_root and src_root.is_dir() else None)
            or manifest_commit
            or f"sha256:{corpus_hasher.hexdigest()[:16]}"
        )
    )
    generated_at = now().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    rag_root = Path(output_dir).expanduser().resolve() if output_dir else (audit_root / "rag")
    target_root = rag_root / comp_id
    target_root.mkdir(parents=True, exist_ok=True)

    written_rel_paths: set[str] = set()
    exported_docs: list[dict[str, Any]] = []
    for rel_posix, doc_type, body in contents:
        frontmatter = _format_frontmatter({
            "argos_schema": RAG_SCHEMA_VERSION,
            "argos_component_id": comp_id,
            "argos_system": identity.get("system", ""),
            "argos_owner": identity.get("owner", ""),
            "argos_doc_type": doc_type,
            "argos_commit_sha": resolved_commit,
            "argos_generated_at": generated_at,
            "argos_source_file": rel_posix,
        })
        final_text = frontmatter + body
        if not final_text.endswith("\n"):
            final_text += "\n"
        dest = target_root / rel_posix
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(final_text, encoding="utf-8", newline="\n")
        written_rel_paths.add(rel_posix)
        exported_docs.append({
            "relative_path": f"{comp_id}/{rel_posix}",
            "source_file": rel_posix,
            "doc_type": doc_type,
            "sha256": hashlib.sha256(final_text.encode("utf-8")).hexdigest(),
            "bytes": len(final_text.encode("utf-8")),
        })

    # Réconciliation : retire les anciens .md devenus obsolètes pour ce composant.
    removed: list[str] = []
    for existing in sorted(target_root.rglob("*.md")):
        rel_existing = existing.relative_to(target_root).as_posix()
        if rel_existing not in written_rel_paths:
            existing.unlink()
            removed.append(f"{comp_id}/{rel_existing}")

    manifest_payload: dict[str, Any] = {
        "schema": RAG_SCHEMA_VERSION,
        "component_id": comp_id,
        "system": identity.get("system"),
        "owner": identity.get("owner"),
        "commit": resolved_commit,
        "generated_at": generated_at,
        "output_dir": str(target_root),
        "documents": exported_docs,
        "removed": removed,
    }
    (target_root / MANIFEST_FILENAME).write_text(
        json.dumps(manifest_payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return {
        **manifest_payload,
        "exported_count": len(exported_docs),
        "removed_count": len(removed),
        "manifest_path": str(target_root / MANIFEST_FILENAME),
    }
