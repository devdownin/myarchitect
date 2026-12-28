"""Résolution multi-dépôts d'une application et assemblage d'un workspace unifié (1 DAA, 1 DAT, 1 DEX par application).

Priorité de résolution :
1. Manifeste explicite ``myarchitec.applications.yml`` (v1 liste simple ou v2 enrichie avec URLs Git, ``ref``, ``token_env``, ``deployment_repo``) ;
2. Sources multiples passées en CLI ou MCP (``--source`` / ``sources``) ;
3. Métadonnées déclarées dans chaque dépôt (``myarchitec.yml#application`` ou Backstage ``catalog-info.yaml#spec.system``) ;
4. Repli heuristique sur les échanges inter-dépôts (``application_map``, marqué ``INFERRED``).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any, Literal

import yaml

from .errors import AuditError, ErrorCode
from .evidence_links import CompositeEvidenceLinker, EvidenceLinker, build_linker
from .exclusions import ensure_within_root
from .models import SourceDescriptor, SourceKind
from .project import CONFIG_FILENAME, parse_config, use_evidence_linker
from .workspace import (
    ENV_VAR_NAME_RE,
    IsolatedWorkspace,
    _robust_rmtree,
    infer_project_name,
    is_git_remote_url,
    resolve_source,
    split_source_ref,
)

APPLICATIONS_MANIFEST_FILENAME = "myarchitec.applications.yml"
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SLUG_RE = re.compile(r"[^\w.-]+")
OriginKind = Literal["DECLARED", "CATALOG", "INFERRED"]


def application_slug(name: str) -> str:
    return _SLUG_RE.sub("-", name.strip()).strip("-.").lower() or "application"


@dataclass(frozen=True)
class ServiceSource:
    """Un service (dépôt local, sous-dossier ou dépôt Git distant) appartenant à une application."""

    name: str
    source: str
    ref: str | None = None
    path: str | None = None
    role: str | None = None
    token_env: str | None = None
    is_deployment: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "source": self.source,
            "ref": self.ref,
            "path": self.path,
            "role": self.role,
            "token_env": self.token_env,
            "is_deployment": self.is_deployment,
        }


@dataclass(frozen=True)
class ApplicationSpec:
    """Périmètre complet d'une application composée de 1 à N services/dépôts."""

    name: str
    services: tuple[ServiceSource, ...]
    origin: OriginKind = "DECLARED"
    display_name: str | None = None
    owner: str | None = None
    system: str | None = None
    deployment_repo: ServiceSource | None = None
    declared_in: str | None = None

    @property
    def title(self) -> str:
        return self.display_name or self.name

    @property
    def all_sources(self) -> tuple[ServiceSource, ...]:
        return (*self.services, self.deployment_repo) if self.deployment_repo else self.services

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "slug": application_slug(self.name),
            "display_name": self.display_name,
            "title": self.title,
            "owner": self.owner,
            "system": self.system,
            "origin": self.origin,
            "declared_in": self.declared_in,
            "services": [s.as_dict() for s in self.services],
            "deployment_repo": self.deployment_repo.as_dict() if self.deployment_repo else None,
        }


@dataclass(frozen=True)
class ResolvedService:
    """Service effectivement monté dans le workspace d'application, avec sa preuve de commit/empreinte."""

    spec: ServiceSource
    descriptor: SourceDescriptor
    mount_dir: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.spec.name,
            "mount_dir": self.mount_dir,
            "source": self.spec.source,
            "role": self.spec.role,
            "is_deployment": self.spec.is_deployment,
            "kind": self.descriptor.kind.value,
            "commit": self.descriptor.commit,
            "branch": self.descriptor.branch,
            "tag": self.descriptor.tag,
            "directory_sha256": self.descriptor.directory_sha256,
        }


def _validate_service_name(name: str, where: str) -> str:
    cleaned = name.strip()
    if not _SAFE_NAME_RE.match(cleaned) or ".." in cleaned:
        raise AuditError(
            ErrorCode.INVALID_INPUT,
            f"{where} : nom de service invalide `{name}` (attendu : lettres, chiffres, `.`, `_`, `-`, sans chemin).",
        )
    return cleaned


def _validate_token_env(token_env: Any, where: str) -> str | None:
    if token_env is None:
        return None
    if not isinstance(token_env, str) or not ENV_VAR_NAME_RE.match(token_env.strip()):
        raise AuditError(
            ErrorCode.INVALID_INPUT,
            f"{where} : `token_env` doit être un nom de variable d'environnement (ex. `GITHUB_TOKEN`), jamais un secret littéral.",
        )
    return token_env.strip()


def _resolve_local_or_remote(raw_source: str, base_dir: Path | None) -> str:
    source = raw_source.strip()
    if is_git_remote_url(source):
        return source
    p = Path(source).expanduser()
    if not p.is_absolute() and base_dir is not None:
        p = (base_dir / p).resolve()
    return str(p)


def _derive_service_name(raw_source: str, fallback: str = "service") -> str:
    loc, _ = split_source_ref(raw_source)
    if is_git_remote_url(loc):
        tail = loc.strip().rstrip("/").removesuffix(".git").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    else:
        tail = Path(loc).expanduser().name
    cleaned = _SLUG_RE.sub("-", tail).strip("-.")
    return cleaned or fallback


def _parse_service_entry(
    entry: Any,
    *,
    base_dir: Path | None,
    default_token_env: str | None,
    where: str,
    is_deployment: bool = False,
) -> ServiceSource:
    if isinstance(entry, str):
        raw_loc, inline_ref = split_source_ref(entry)
        if not raw_loc:
            raise AuditError(ErrorCode.INVALID_INPUT, f"{where} : source vide.")
        name = "deployment" if is_deployment else _derive_service_name(raw_loc)
        return ServiceSource(
            name=_validate_service_name(name, where),
            source=_resolve_local_or_remote(raw_loc, base_dir),
            ref=inline_ref,
            token_env=default_token_env,
            is_deployment=is_deployment,
        )
    if not isinstance(entry, dict):
        raise AuditError(ErrorCode.INVALID_INPUT, f"{where} : chaque service doit être une chaîne ou un objet YAML.")
    raw_source = entry.get("source") or entry.get("repo") or entry.get("url")
    if not isinstance(raw_source, str) or not raw_source.strip():
        raise AuditError(ErrorCode.INVALID_INPUT, f"{where} : la clé `source` est obligatoire.")
    raw_loc, inline_ref = split_source_ref(raw_source)
    ref = str(entry["ref"]).strip() if entry.get("ref") is not None else inline_ref
    path = str(entry["path"]).strip().strip("/") if entry.get("path") is not None else None
    if path and (".." in Path(path).parts or path.startswith("/")):
        raise AuditError(ErrorCode.INVALID_INPUT, f"{where} : `path` invalide `{path}`.")
    role = str(entry["role"]).strip() if entry.get("role") is not None else ("deployment" if is_deployment else None)
    token_env = _validate_token_env(entry.get("token_env"), where) or default_token_env
    raw_name = str(entry.get("name") or ("deployment" if is_deployment else _derive_service_name(raw_loc)))
    return ServiceSource(
        name=_validate_service_name(raw_name, where),
        source=_resolve_local_or_remote(raw_loc, base_dir),
        ref=ref or None,
        path=path or None,
        role=role,
        token_env=token_env,
        is_deployment=is_deployment,
    )


def parse_applications_manifest(
    manifest_path: str | Path,
    *,
    base_dir: Path | None = None,
    default_token_env: str | None = None,
) -> list[ApplicationSpec]:
    """Lit ``myarchitec.applications.yml`` (v1 liste simple ou v2 enrichie)."""
    path = Path(manifest_path).expanduser().resolve()
    if not path.is_file():
        raise AuditError(ErrorCode.INVALID_INPUT, f"Manifeste d'applications introuvable : `{path}`.")
    anchor = base_dir.resolve() if base_dir is not None else path.parent
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except yaml.YAMLError as exc:
        raise AuditError(ErrorCode.INVALID_INPUT, f"`{path.name}` : YAML invalide.") from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("applications"), dict):
        raise AuditError(
            ErrorCode.INVALID_INPUT,
            f"`{path.name}` attend une section `applications:` listant chaque application et ses services/dépôts.",
        )
    version = doc.get("version", 1)
    if version not in (1, 2):
        raise AuditError(ErrorCode.INVALID_INPUT, f"`{path.name}` : version `{version}` non supportée (1 ou 2 attendue).")
    root_token_env = _validate_token_env(doc.get("token_env"), path.name) or _validate_token_env(default_token_env, "CLI")

    specs: list[ApplicationSpec] = []
    for raw_app_name, body in doc["applications"].items():
        app_name = str(raw_app_name).strip()
        if not app_name:
            raise AuditError(ErrorCode.INVALID_INPUT, f"`{path.name}` : nom d'application vide.")
        where = f"`{path.name}` ({app_name})"
        if isinstance(body, list):
            # Syntaxe v1 : `applications: { nom: [repo-a, repo-b] }`
            services = tuple(
                _parse_service_entry(item, base_dir=anchor, default_token_env=root_token_env, where=where)
                for item in body
            )
            display_name = owner = system = None
            deployment_repo = None
        elif isinstance(body, dict):
            app_token_env = _validate_token_env(body.get("token_env"), where) or root_token_env
            raw_services = body.get("services") if body.get("services") is not None else body.get("repositories")
            if not isinstance(raw_services, list) or not raw_services:
                raise AuditError(ErrorCode.INVALID_INPUT, f"{where} : `services` (ou `repositories`) doit contenir au moins un dépôt.")
            services = tuple(
                _parse_service_entry(item, base_dir=anchor, default_token_env=app_token_env, where=where)
                for item in raw_services
            )
            display_name = str(body["display_name"]).strip() if body.get("display_name") else None
            owner = str(body["owner"]).strip() if body.get("owner") else None
            system = str(body["system"]).strip() if body.get("system") else None
            deployment_repo = (
                _parse_service_entry(
                    body["deployment_repo"],
                    base_dir=anchor,
                    default_token_env=app_token_env,
                    where=f"{where}.deployment_repo",
                    is_deployment=True,
                )
                if body.get("deployment_repo") is not None
                else None
            )
        else:
            raise AuditError(ErrorCode.INVALID_INPUT, f"{where} : attend une liste de dépôts ou un objet `services:`.")

        seen_names: set[str] = set()
        for svc in (*services, *([deployment_repo] if deployment_repo else [])):
            if svc.name in seen_names:
                raise AuditError(ErrorCode.INVALID_INPUT, f"{where} : nom de service en double `{svc.name}`.")
            seen_names.add(svc.name)

        specs.append(
            ApplicationSpec(
                name=app_name,
                services=services,
                origin="DECLARED",
                display_name=display_name,
                owner=owner,
                system=system,
                deployment_repo=deployment_repo,
                declared_in=str(path),
            )
        )
    return specs


def _read_repo_application_metadata(repo_root: Path) -> tuple[str | None, OriginKind | None, str | None, str | None]:
    """Retourne ``(app_name, origin, component_name, owner)`` depuis ``myarchitec.yml`` puis ``catalog-info.yaml``."""
    cfg_path = repo_root / CONFIG_FILENAME
    declared_app: str | None = None
    declared_name: str | None = None
    if cfg_path.is_file():
        try:
            cfg = parse_config(cfg_path.read_text(encoding="utf-8-sig", errors="replace"), CONFIG_FILENAME)
            declared_app = cfg.application
            declared_name = cfg.project_name
        except AuditError:
            pass

    catalog_system: str | None = None
    catalog_component: str | None = None
    catalog_owner: str | None = None
    for cand in sorted(repo_root.rglob("catalog-info.yaml"))[:5]:
        try:
            docs = list(yaml.safe_load_all(cand.read_text(encoding="utf-8-sig", errors="replace")))
        except Exception:  # noqa: BLE001
            continue
        for doc in docs:
            if not isinstance(doc, dict) or str(doc.get("kind") or "").lower() != "component":
                continue
            meta = doc.get("metadata") or {}
            spec = doc.get("spec") or {}
            if meta.get("name"):
                catalog_component = str(meta["name"]).strip()
            if spec.get("system"):
                catalog_system = str(spec["system"]).strip()
            if spec.get("owner"):
                catalog_owner = str(spec["owner"]).strip()
            break
        if catalog_system or catalog_component:
            break

    if declared_app:
        return declared_app, "DECLARED", catalog_component or declared_name, catalog_owner
    if catalog_system:
        return catalog_system, "CATALOG", catalog_component or declared_name, catalog_owner
    return None, None, catalog_component or declared_name, catalog_owner


def discover_metadata_applications(
    repos: Sequence[Path],
    root: Path | None = None,
    *,
    include_singletons: bool = False,
) -> list[ApplicationSpec]:
    """Regroupe les dépôts déclarant le même ``myarchitec.yml#application`` ou ``catalog-info.yaml#spec.system``."""
    grouped: dict[str, list[tuple[Path, OriginKind, str | None, str | None]]] = defaultdict(list)
    for repo in repos:
        app_name, origin, comp_name, owner = _read_repo_application_metadata(repo)
        if app_name and origin:
            grouped[app_name].append((repo, origin, comp_name, owner))

    specs: list[ApplicationSpec] = []
    for app_name, members in sorted(grouped.items()):
        if not include_singletons and len(members) < 2:
            continue
        used_names: set[str] = set()
        services: list[ServiceSource] = []
        owners: list[str] = []
        origin: OriginKind = "DECLARED" if any(m[1] == "DECLARED" for m in members) else "CATALOG"
        for repo, _orig, comp_name, owner in members:
            if owner and owner not in owners:
                owners.append(owner)
            base = _SLUG_RE.sub("-", comp_name or repo.name).strip("-.") or repo.name
            svc_name = base
            idx = 2
            while svc_name in used_names:
                svc_name, idx = f"{base}-{idx}", idx + 1
            used_names.add(svc_name)
            services.append(ServiceSource(name=svc_name, source=str(repo.resolve())))
        specs.append(
            ApplicationSpec(
                name=app_name,
                services=tuple(services),
                origin=origin,
                owner=owners[0] if len(owners) == 1 else None,
                system=app_name if origin == "CATALOG" else None,
                declared_in=str(root.resolve()) if root else None,
            )
        )
    return specs


def resolve_applications(
    source_path: str | Path | None = None,
    *,
    applications_file: str | Path | None = None,
    sources: Sequence[str] = (),
    app_name: str | None = None,
    token_env: str | None = None,
    include_singletons: bool = False,
) -> list[ApplicationSpec]:
    """Résout la liste des applications et de leurs dépôts selon la cascade à 4 niveaux."""
    from myarchitec.repo_mcp.application_map import map_root, repositories_of
    from myarchitec.repo_mcp.kafka_landscape import discover_repositories

    validated_token = _validate_token_env(token_env, "CLI")
    specs: list[ApplicationSpec] = []

    # Niveau 1 : manifeste explicite (`--applications` ou `myarchitec.applications.yml` à la racine)
    manifest: Path | None = None
    if applications_file is not None:
        manifest = Path(applications_file).expanduser().resolve()
    elif source_path is not None and not is_git_remote_url(source_path):
        p = Path(source_path).expanduser().resolve()
        if p.is_file():
            manifest = p
        elif (p / APPLICATIONS_MANIFEST_FILENAME).is_file():
            manifest = p / APPLICATIONS_MANIFEST_FILENAME

    if manifest is not None:
        specs = parse_applications_manifest(manifest, default_token_env=validated_token)
    elif sources:
        # Niveau 2 : sources explicites multiples passées en CLI / MCP
        used_names: set[str] = set()
        svcs: list[ServiceSource] = []
        for raw in sources:
            loc, inline_ref = split_source_ref(raw)
            base_name = _derive_service_name(loc)
            name = base_name
            idx = 2
            while name in used_names:
                name, idx = f"{base_name}-{idx}", idx + 1
            used_names.add(name)
            svcs.append(
                ServiceSource(
                    name=_validate_service_name(name, "sources"),
                    source=_resolve_local_or_remote(loc, Path.cwd()),
                    ref=inline_ref,
                    token_env=validated_token,
                )
            )
        chosen_name = (app_name or (svcs[0].name if len(svcs) == 1 else "application")).strip()
        specs = [ApplicationSpec(name=chosen_name, services=tuple(svcs), origin="DECLARED")]
    elif source_path is not None and not is_git_remote_url(source_path):
        root = Path(source_path).expanduser().resolve()
        if root.is_dir():
            repos = discover_repositories(root)
            # Niveau 3 : métadonnées `myarchitec.yml#application` et Backstage `catalog-info.yaml#spec.system`
            meta_specs = discover_metadata_applications(repos, root, include_singletons=include_singletons)
            taken_paths = {Path(s.source).resolve() for sp in meta_specs for s in sp.services}
            specs.extend(meta_specs)

            # Niveau 4 : repli heuristique sur les échanges entre dépôts non couverts
            remaining = [r for r in repos if r.resolve() not in taken_paths]
            if len(remaining) >= 2:
                try:
                    mapped = map_root(root, label=root.name, folders=(root,), repositories=repositories_of(root))
                except AuditError:
                    mapped = {}
                for grp in mapped.get("applications") or []:
                    grp_repos = [root / rel for rel in grp.get("repositories") or [] if (root / rel).is_dir()]
                    grp_repos = [r for r in grp_repos if r.resolve() not in taken_paths]
                    if len(grp_repos) >= 2:
                        svcs = tuple(
                            ServiceSource(
                                name=_validate_service_name(_SLUG_RE.sub("-", r.name).strip("-.") or r.name, "inferred"),
                                source=str(r.resolve()),
                            )
                            for r in grp_repos
                        )
                        specs.append(
                            ApplicationSpec(
                                name=str(grp["name"]),
                                services=svcs,
                                origin="INFERRED",
                                declared_in=str(root),
                            )
                        )
                        taken_paths.update(r.resolve() for r in grp_repos)

            if include_singletons:
                for repo in repos:
                    if repo.resolve() not in taken_paths:
                        svc_name = _SLUG_RE.sub("-", repo.name).strip("-.") or repo.name
                        specs.append(
                            ApplicationSpec(
                                name=repo.name,
                                services=(ServiceSource(name=svc_name, source=str(repo.resolve())),),
                                origin="DECLARED",
                                declared_in=str(root),
                            )
                        )

    if app_name is not None:
        needle = app_name.strip().casefold()
        matched = [
            sp for sp in specs
            if sp.name.casefold() == needle
            or application_slug(sp.name) == application_slug(app_name)
            or (sp.system and sp.system.casefold() == needle)
        ]
        if not matched:
            available = ", ".join(sp.name for sp in specs) or "aucune"
            raise AuditError(
                ErrorCode.INVALID_INPUT,
                f"Application `{app_name}` introuvable. Applications disponibles : {available}.",
            )
        return matched
    return specs


class ApplicationWorkspace:
    """Assemble les 1..N dépôts d'une application dans un espace temporaire isolé avec liens de preuves par dépôt."""

    def __init__(self, spec: ApplicationSpec, *, extra_excludes: Sequence[str] = ()) -> None:
        self.spec = spec
        self.extra_excludes = tuple(extra_excludes)
        self._temp_dir: Path | None = None
        self._linker_cm: Any = None
        self.resolved_services: list[ResolvedService] = []
        self.linker: CompositeEvidenceLinker | None = None

    def __enter__(self) -> tuple[Path, list[ResolvedService], CompositeEvidenceLinker | None]:
        self._temp_dir = Path(tempfile.mkdtemp(prefix=f"myarchitec-app-{application_slug(self.spec.name)}-")).resolve()
        root = self._temp_dir / application_slug(self.spec.name)
        root.mkdir(parents=True, exist_ok=True)
        linkers: dict[str, EvidenceLinker] = {}
        resolved: list[ResolvedService] = []

        try:
            for svc in self.spec.all_sources:
                descriptor = resolve_source(
                    svc.source,
                    ref=svc.ref,
                    extra_excludes=self.extra_excludes,
                    token_env=svc.token_env,
                )
                with IsolatedWorkspace(descriptor, extra_excludes=self.extra_excludes, token_env=svc.token_env) as isolated:
                    src_dir = isolated / svc.path if svc.path else isolated
                    ensure_within_root(isolated, src_dir)
                    if not src_dir.is_dir():
                        raise AuditError(
                            ErrorCode.REPO_INACCESSIBLE,
                            f"Sous-dossier `{svc.path}` introuvable dans le service `{svc.name}` ({svc.source}).",
                        )
                    mount_dir = root / svc.name
                    shutil.copytree(src_dir, mount_dir, ignore=shutil.ignore_patterns(".git"), symlinks=False)

                    # Construit le lien forge spécifique à ce service tant que le dépôt Git est disponible.
                    if descriptor.commit:
                        git_dir = isolated if descriptor.kind == SourceKind.GIT_REMOTE else Path(str(descriptor.resolved_root))
                        remote_url = descriptor.location if descriptor.kind == SourceKind.GIT_REMOTE else None
                        if (linker := build_linker(
                            git_dir,
                            descriptor.commit,
                            repository_url=remote_url,
                            require_published=descriptor.kind != SourceKind.GIT_REMOTE,
                            working_tree=descriptor.kind == SourceKind.GIT_LOCAL and svc.ref is None,
                        )) is not None:
                            if svc.path:
                                sub_prefix = svc.path.strip("/") + "/"
                                sub_files = frozenset(f.removeprefix(sub_prefix) for f in linker.files if f.startswith(sub_prefix))
                                linker = EvidenceLinker(linker.base, linker.forge, linker.commit, sub_files, linker.prefix + sub_prefix)
                            linkers[svc.name] = linker

                    resolved.append(ResolvedService(spec=svc, descriptor=descriptor, mount_dir=svc.name))
        except Exception:
            _robust_rmtree(self._temp_dir)
            self._temp_dir = None
            raise

        self.resolved_services = resolved
        self.linker = CompositeEvidenceLinker(linkers) if linkers else None
        self._linker_cm = use_evidence_linker(self.linker)
        self._linker_cm.__enter__()
        return root, self.resolved_services, self.linker

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        try:
            if self._linker_cm is not None:
                self._linker_cm.__exit__(exc_type, exc_val, exc_tb)
                self._linker_cm = None
        finally:
            if self._temp_dir is not None:
                _robust_rmtree(self._temp_dir)
                self._temp_dir = None


__all__ = [
    "APPLICATIONS_MANIFEST_FILENAME",
    "ApplicationSpec",
    "ApplicationWorkspace",
    "OriginKind",
    "ResolvedService",
    "ServiceSource",
    "application_slug",
    "discover_metadata_applications",
    "parse_applications_manifest",
    "resolve_applications",
]
