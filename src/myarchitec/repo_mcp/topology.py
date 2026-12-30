"""Détection de topologie projet et recensement applicatif (5 topologies supportées)."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import nullcontext
import json
from pathlib import Path
import re
import tomllib
from typing import Any
import xml.etree.ElementTree as ET

import yaml

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.exclusions import is_excluded, iter_audit_files
from myarchitec.common.models import SourceKind
from myarchitec.common.workspace import IsolatedWorkspace, is_git_remote_url, resolve_source

from .catalog_info import CATALOG_FILE_NAMES, IdentityResolver, read_catalog_file
from .frontend import scan_frontend
from .inventory import (
    BROKER_PATTERNS,
    DATASTORE_PATTERNS,
    FRAMEWORK_PATTERNS,
    LANGUAGE_BY_EXT,
    SOURCE_CODE_EXTENSIONS,
)
from .stack_evidence import stack_text

WORKSPACE_MANIFEST_NAMES = ("spec-workspace.yml", "spec-workspace.yaml", "spec-workspace.json")
ROOT_PROJECT_MARKERS = (
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "settings.gradle",
    "settings.gradle.kts",
    "package.json",
    "pyproject.toml",
    "go.mod",
)
SERVICE_CONTAINER_DIRS = ("services", "apps", "packages", "microservices", "modules")
# Enfants directs qui ne sont pas des applications même avec un manifeste.
NON_APPLICATION_DIRS = ("docs", "doc", "examples", "example", "samples", "sample")
# Rôles qu'on ne déploie pas : tests, bibliothèques, et projet qui lance les autres sur le poste (Aspire AppHost).
NOT_DEPLOYED_ROLES = ("test", "library", "orchestrator")
TEST_DIRS = ("tests", "test", "e2e", "integration-tests")


def _detect_languages(files: list[Path], root: Path) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    for f in files:
        lang = LANGUAGE_BY_EXT.get(f.suffix.lower())
        if lang and f.suffix.lower() in SOURCE_CODE_EXTENSIONS:
            counts[lang] = counts.get(lang, 0) + 1
    return [{"name": k, "files": v} for k, v in sorted(counts.items(), key=lambda item: (-item[1], item[0]))]


def _detect_frameworks_and_infra(files: list[Path], root: Path, nested: Sequence[Path] = ()) -> tuple[list[str], list[str], list[str], bool, bool]:
    frameworks: set[str] = set()
    datastores: set[str] = set()
    brokers: set[str] = set()
    has_dockerfile = False
    has_tests = False

    manifest_names = {
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "package.json",
        "pyproject.toml",
        "requirements.txt",
        "application.yml",
        "application.yaml",
        "application.properties",
    }
    if nested:
        files = [f for f in files if not any(f.is_relative_to(n) for n in nested)]
    for f in files:
        rel = f.relative_to(root).as_posix()
        low_name = f.name.lower()
        if "dockerfile" in low_name and not low_name.endswith(".dockerignore"):
            has_dockerfile = True
        if (
            "/src/test/" in f"/{rel}"
            or ".test." in low_name
            or ".spec." in low_name
            or low_name.startswith("test_")
            or low_name.endswith("test.cs")
            or low_name.endswith("tests.cs")
            or "/tests/" in f"/{rel}"
        ):
            has_tests = True
        if f.name in manifest_names or f.suffix.lower() in (".csproj", ".yml", ".yaml", ".toml"):
            try:
                text = f.read_text(encoding="utf-8", errors="replace")[:150_000]
            except OSError:
                continue
            text = stack_text(rel, text)
            for fw_name, _, pat in FRAMEWORK_PATTERNS:
                if pat.search(text):
                    frameworks.add(fw_name)
            for ds_name, pat in DATASTORE_PATTERNS:
                if pat.search(text):
                    datastores.add(ds_name)
            for br_name, pat in BROKER_PATTERNS:
                if pat.search(text):
                    brokers.add(br_name)
            if f.name == "pyproject.toml" or f.name == "requirements.txt":
                if re.search(r"\bfastapi\b", text, re.I):
                    frameworks.add("FastAPI")
                if re.search(r"\bflask\b", text, re.I):
                    frameworks.add("Flask")
                if re.search(r"\bdjango\b", text, re.I):
                    frameworks.add("Django")
            if f.name == "package.json":
                if re.search(r'"react"', text, re.I):
                    frameworks.add("React")
                if re.search(r'"next"', text, re.I):
                    frameworks.add("Next.js")
                if re.search(r'"express"|"fastify"|"@nestjs/core"', text, re.I):
                    frameworks.add("Node Backend")

    frameworks.update(f["name"] for f in scan_frontend(root, files=files).frameworks())
    return sorted(frameworks), sorted(datastores), sorted(brokers), has_dockerfile, has_tests


def _pom_submodules(pom_path: Path) -> list[str]:
    try:
        root = ET.fromstring(pom_path.read_text(encoding="utf-8", errors="replace"))
    except ET.ParseError:
        return []
    out: list[str] = []
    for child in root:
        tag = child.tag.split("}", 1)[-1] if "}" in child.tag else child.tag
        if tag == "modules":
            for m in child:
                mtag = m.tag.split("}", 1)[-1] if "}" in m.tag else m.tag
                if mtag == "module" and m.text and m.text.strip():
                    out.append(m.text.strip())
    return out


def _sln_projects(sln_path: Path) -> list[str]:
    text = sln_path.read_text(encoding="utf-8", errors="replace")
    if sln_path.suffix.lower() == ".slnx":  # format XML, celui que crée le SDK .NET 10
        return [m.replace("\\", "/") for m in re.findall(r'<Project\b[^>]*\bPath="([^"]+\.(?:csproj|fsproj|vbproj))"', text)]
    matches = re.findall(r'Project\([^)]+\)\s*=\s*"[^"]+"\s*,\s*"([^"]+\.(?:csproj|fsproj|vbproj))"', text)
    return [m.replace("\\", "/") for m in matches]


def _classify_dotnet_project_role(proj_file: Path) -> str:
    """Classe un projet .NET (.csproj/.fsproj/.vbproj) en `test`, `orchestrator`, `service` ou `library`."""
    low_stem = proj_file.stem.lower()
    try:
        text = proj_file.read_text(encoding="utf-8", errors="ignore")[:80_000]
    except OSError:
        text = ""
    if (
        "test" in low_stem
        or re.search(r"<IsTestProject>\s*true\s*</IsTestProject>", text, re.IGNORECASE)
        or re.search(r"Microsoft\.NET\.Test\.Sdk|xunit|nunit|mstest", text, re.IGNORECASE)
    ):
        return "test"
    if re.search(r"Aspire\.AppHost\.Sdk|Aspire\.Hosting\.AppHost|<IsAspireHost>\s*true", text, re.IGNORECASE):
        return "orchestrator"  # lance les autres projets sur le poste ou les publie : ce n'est pas un service
    if (
        re.search(r"Microsoft\.NET\.Sdk\.(?:Web|Worker|BlazorWebAssembly)\b", text, re.IGNORECASE)
        or re.search(r"<OutputType[^>]*>\s*(?:Exe|WinExe)\s*</OutputType>", text, re.IGNORECASE)
        # Une bibliothèque au format SDK peut dépendre d'ASP.NET Core sans être une application.
        or (re.search(r"Microsoft\.AspNetCore", text, re.IGNORECASE) and not re.search(r"<Project\s[^>]*\bSdk=", text))
        or (proj_file.parent / "Program.cs").is_file()
        or (proj_file.parent / "Startup.cs").is_file()
    ):
        return "service"
    return "library"


def _solutions(directory: Path) -> list[Path]:
    """Solutions .NET d'un dossier ; une solution écrite dans les deux formats n'est lue qu'une fois."""
    old = sorted(directory.glob("*.sln"))
    return old + [f for f in sorted(directory.glob("*.slnx")) if f.stem not in {o.stem for o in old}]


def _package_workspaces(pkg_path: Path) -> list[str]:
    try:
        data = json.loads(pkg_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return []
    ws = data.get("workspaces")
    if isinstance(ws, list):
        return [str(x) for x in ws]
    if isinstance(ws, dict) and isinstance(ws.get("packages"), list):
        return [str(x) for x in ws["packages"]]
    return []


def _workspace_dirs(root: Path) -> list[tuple[Path, str, str]]:
    """Membres d'un espace de travail uv (`[tool.uv.workspace]`) ou npm : dossier, écosystème, manifeste."""
    found: list[tuple[Path, str, str]] = []
    pyproject = root / "pyproject.toml"
    members: list[tuple[str, str, str]] = []
    if pyproject.is_file():
        try:
            tool = tomllib.loads(pyproject.read_text(encoding="utf-8", errors="replace")).get("tool") or {}
        except tomllib.TOMLDecodeError:
            tool = {}
        workspace = (tool.get("uv") or {}).get("workspace") or {}
        members += [(str(m), "python", "pyproject.toml") for m in workspace.get("members") or []]
    if (root / "package.json").is_file():
        members += [(m, "npm", "package.json") for m in _package_workspaces(root / "package.json")]
    for pattern, eco, manifest in members:
        clean = pattern.strip("/").removeprefix("./")
        if not clean or clean.startswith(("!", "..")):
            continue
        for directory in sorted(root.glob(clean)):
            if (directory / manifest).is_file() and directory != root:
                found.append((directory, eco, manifest))
    return found


def _load_workspace_manifest(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    raw_text = path.read_text(encoding="utf-8", errors="replace")
    try:
        if path.suffix.lower() == ".json":
            data = json.loads(raw_text)
        else:
            data = yaml.safe_load(raw_text)
    except Exception as exc:
        raise AuditError(
            ErrorCode.INVALID_INPUT,
            f"Manifeste multi-services invalide '{path}': {exc}",
            {"path": str(path)},
        ) from exc
    if not isinstance(data, dict) or not isinstance(data.get("services"), list):
        raise AuditError(
            ErrorCode.INVALID_INPUT,
            f"Le manifeste '{path}' doit contenir une clé 'services' (liste).",
            {"path": str(path)},
        )
    return data


def _has_root_manifest(directory: Path) -> bool:
    if any((directory / m).is_file() for m in ROOT_PROJECT_MARKERS):
        return True
    if _solutions(directory) or any(directory.glob("*.csproj")):
        return True
    return False


def _detect_compose_links(root: Path, files: list[Path]) -> list[dict[str, Any]]:
    links: list[dict[str, Any]] = []
    for f in files:
        if not (f.suffix.lower() in (".yml", ".yaml") and ("compose" in f.name.lower() or "compose" in f.parts)):
            continue
        try:
            data = yaml.safe_load(f.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        if not isinstance(data, dict) or not isinstance(data.get("services"), dict):
            continue
        rel = f.relative_to(root).as_posix()
        for svc_name, svc_cfg in data["services"].items():
            if not isinstance(svc_cfg, dict):
                continue
            deps = svc_cfg.get("depends_on")
            dep_list: list[str] = []
            if isinstance(deps, list):
                dep_list = [str(d) for d in deps]
            elif isinstance(deps, dict):
                dep_list = [str(k) for k in deps.keys()]
            if dep_list:
                links.append(
                    {
                        "source": str(svc_name),
                        "depends_on": dep_list,
                        "evidence_path": rel,
                    }
                )
    return links


def _recommend_skills(apps: list[dict[str, Any]]) -> list[str]:
    skills = [
        "spec-functional-analyst",
        "spec-api-events-analyst",
        "spec-data-analyst",
    ]
    lang_names = {
        lang["name"]
        for app in apps
        for lang in app.get("languages", [])
        if isinstance(lang, dict)
    }
    fw_names = {fw for app in apps for fw in app.get("frameworks", [])}

    if "Java" in lang_names or "Kotlin" in lang_names or any("Spring" in fw for fw in fw_names):
        skills.append("spec-java-spring")
    if "C#" in lang_names or "VB.NET" in lang_names or "F#" in lang_names or any(
        fw in fw_names for fw in ("ASP.NET Core", "Entity Framework Core")
    ):
        skills.append("spec-dotnet")
    if {"TypeScript", "JavaScript", "Python"} & lang_names or any(
        fw in fw_names for fw in ("React", "Angular", "Next.js", "FastAPI", "Flask", "Django")
    ):
        skills.append("spec-polyglot-web-python")
    return skills


def _build_app_entry(
    app_id: str,
    name: str,
    app_root: Path,
    base_root: Path,
    ecosystem: str,
    manifest_rel: str | None,
    role: str = "application",
    extra_excludes: Sequence[str] = (),
    identity_root: Path | None = None,
    nested: Sequence[Path] = (),
) -> dict[str, Any]:
    """``nested`` : dossiers des autres applications rangées dans celle-ci, dont les briques ne sont pas les siennes.

    ``identity_root`` borne la recherche de catalog-info.yaml (défaut : ``base_root``).

    Un service d'un espace multi-dépôts la borne à sa propre racine : un fichier du dossier parent
    déclarerait l'espace, pas ce service.
    """
    files = list(iter_audit_files(app_root, extra_excludes=extra_excludes))
    langs = _detect_languages(files, app_root)
    fws, datastores, brokers, has_docker, has_tests = _detect_frameworks_and_infra(files, app_root, nested)
    try:
        rel_dir = app_root.resolve().relative_to(base_root.resolve()).as_posix()
        rel_dir = "." if not rel_dir else rel_dir
    except ValueError:
        rel_dir = str(app_root)
    source_count = sum(1 for f in files if f.suffix.lower() in SOURCE_CODE_EXTENSIONS)
    return {
        "id": app_id,
        "name": name,
        "path": rel_dir,
        "role": role,
        "ecosystem": ecosystem,
        "entry_manifest": manifest_rel,
        "languages": langs,
        "frameworks": fws,
        "datastores": datastores,
        "brokers": brokers,
        "has_dockerfile": has_docker,
        "has_tests": has_tests,
        "source_files_count": source_count,
        "identity": IdentityResolver(identity_root or base_root).identity_of(app_root),
    }


def _discover_monorepo_subapps(
    root: Path,
    extra_excludes: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Détecte les sous-applications distinctes dans un dépôt unique (monorepo ou polyglotte)."""
    candidates: list[tuple[str, Path, str, str | None, str]] = []
    seen_dirs: set[Path] = set()

    def _add(name: str, path: Path, eco: str, manifest: str | None, role: str) -> None:
        resolved = path.resolve()
        if resolved in seen_dirs or not resolved.is_dir():
            return
        seen_dirs.add(resolved)
        candidates.append((name, resolved, eco, manifest, role))

    # 1. Manifests racine
    root_pom = root / "pom.xml"
    if root_pom.is_file():
        submods = _pom_submodules(root_pom)
        if submods:
            for mod in submods:
                mdir = root / mod
                if (mdir / "pom.xml").is_file():
                    _add(mod.strip("/"), mdir, "maven", f"{mod}/pom.xml", "module")
        else:
            _add(root.name, root, "maven", "pom.xml", "backend")

    for sln in _solutions(root):
        projs = _sln_projects(sln)
        if len(projs) >= 2:
            for proj_rel in projs:
                pfile = root / proj_rel
                if pfile.is_file():
                    role = _classify_dotnet_project_role(pfile)
                    _add(pfile.stem, pfile.parent, "dotnet", proj_rel, role)
        elif (root / sln.name).is_file() and root.resolve() not in seen_dirs:
            _add(sln.stem, root, "dotnet", sln.name, "backend")

    # Un espace de travail nomme ses membres ; ceux des dossiers de services sont lus plus bas.
    for directory, eco, manifest in _workspace_dirs(root):
        rel = directory.relative_to(root).as_posix()
        if directory.parent.name not in SERVICE_CONTAINER_DIRS and not is_excluded(rel, extra_excludes):
            _add(directory.name, directory, eco, f"{rel}/{manifest}", "test" if directory.name.lower() in TEST_DIRS else "app")

    root_pkg = root / "package.json"
    if root_pkg.is_file() and not candidates:
        ws = _package_workspaces(root_pkg)
        if not ws:
            _add(root.name, root, "npm", "package.json", "app")

    if (root / "pyproject.toml").is_file() and not candidates:
        _add(root.name, root, "python", "pyproject.toml", "app")

    # 2. Frontends embarqués (ex: src/main/webapp/package.json)
    webapp_pkg = root / "src/main/webapp/package.json"
    if webapp_pkg.is_file():
        _add("webapp-ui", webapp_pkg.parent, "npm", "src/main/webapp/package.json", "frontend")

    # 3. Services / apps annexes (services/*, apps/*, packages/*)
    for container_dir_name in SERVICE_CONTAINER_DIRS:
        cdir = root / container_dir_name
        if not cdir.is_dir():
            continue
        for child in sorted(cdir.iterdir()):
            if not child.is_dir():
                continue
            rel = child.relative_to(root).as_posix()
            if is_excluded(rel, extra_excludes):
                continue
            if (child / "pom.xml").is_file():
                _add(child.name, child, "maven", f"{rel}/pom.xml", "service")
            elif any(child.glob("*.csproj")):
                cs = sorted(child.glob("*.csproj"))[0]
                _add(child.name, child, "dotnet", f"{rel}/{cs.name}", "service")
            elif (child / "pyproject.toml").is_file():
                _add(child.name, child, "python", f"{rel}/pyproject.toml", "service")
            elif (child / "package.json").is_file():
                _add(child.name, child, "npm", f"{rel}/package.json", "service")
            elif (child / "go.mod").is_file():
                _add(child.name, child, "go", f"{rel}/go.mod", "service")
            elif (child / "Dockerfile").is_file():
                _add(child.name, child, "docker", f"{rel}/Dockerfile", "service")

    # 3b. Sans manifeste racine, chaque enfant direct qui en porte un est une application
    # (backend/pom.xml, frontend/package.json) : sinon tout le code tombe dans un composant sans nom.
    if not _has_root_manifest(root):
        for child in sorted(root.iterdir()):
            if not child.is_dir() or child.name.startswith(".") or child.name in SERVICE_CONTAINER_DIRS:
                continue
            if child.name.lower() in NON_APPLICATION_DIRS:
                continue
            rel = child.relative_to(root).as_posix()
            if is_excluded(rel, extra_excludes):
                continue
            role = "test" if child.name.lower() in TEST_DIRS else "app"
            for manifest, eco in _DECLARED_MANIFESTS:
                if (child / manifest).is_file():
                    _add(child.name, child, eco, f"{rel}/{manifest}", role)
                    break
            else:
                dotnet = _solutions(child) or sorted(child.glob("*.csproj"))
                if dotnet:
                    # Un dépôt de projets sans solution : le contrat et les tests n'y sont pas des services.
                    if dotnet[0].suffix == ".csproj" and _classify_dotnet_project_role(dotnet[0]) != "service":
                        role = _classify_dotnet_project_role(dotnet[0])
                    _add(child.name, child, "dotnet", f"{rel}/{dotnet[0].name}", role)

    # 4. Composants déclarés plus bas : un monorepo range ses applications à la profondeur qu'il
    # veut (domains/ventes/devis-api), et c'est le catalog-info.yaml qui dit où commence chacune.
    _add_declared_components(root, extra_excludes, candidates, _add)

    # Deux dossiers du même nom (apps/billing, domains/billing) restent deux applications : le
    # chemin les distingue là où le nom ne le fait plus.
    names = [c[0] for c in candidates]
    candidates = [
        (c[1].relative_to(root.resolve()).as_posix() if names.count(c[0]) > 1 and c[1] != root.resolve() else c[0], *c[1:])
        for c in candidates
    ]

    apps: list[dict[str, Any]] = []
    for idx, (name, app_dir, eco, manifest, role) in enumerate(candidates, 1):
        # Si seul le racine Java a été ajouté avec src/main/webapp, éviter de scanner webapp deux fois pour les comptes globaux
        apps.append(
            _build_app_entry(
                app_id=f"APP-{idx:02d}",
                name=name,
                app_root=app_dir,
                base_root=root,
                ecosystem=eco,
                manifest_rel=manifest,
                role=role,
                extra_excludes=extra_excludes,
                nested=[c[1] for c in candidates if c[1] != app_dir and c[1].is_relative_to(app_dir)],
            )
        )
    return apps


_DECLARED_MANIFESTS = (
    ("pom.xml", "maven"), ("build.gradle", "gradle"), ("build.gradle.kts", "gradle"),
    ("pyproject.toml", "python"), ("package.json", "npm"), ("go.mod", "go"), ("Dockerfile", "docker"),
)


def _add_declared_components(
    root: Path,
    extra_excludes: Sequence[str],
    candidates: list[tuple[str, Path, str, str | None, str]],
    add: Any,
) -> None:
    """Chaque dossier dont le catalog-info.yaml déclare un Component, à toute profondeur.

    Ignoré quand un candidat déjà retenu est ce dossier, l'englobe (hors racine) ou s'y trouve :
    un composant découpé en modules reste ses modules, et un module n'est pas compté deux fois.
    """
    root = root.resolve()
    found = sorted(
        {f.parent.resolve() for f in iter_audit_files(root, extra_excludes=extra_excludes)
         if f.name in CATALOG_FILE_NAMES and f.parent.resolve() != root}
    )
    for directory in found:
        catalog = next(directory / n for n in CATALOG_FILE_NAMES if (directory / n).is_file())
        parsed = read_catalog_file(catalog, root)
        # Une déclaration invalide reste une frontière : son identité dira « invalid » et pourquoi.
        if not parsed["components"] and not parsed["errors"]:
            continue
        taken = [c[1] for c in candidates if c[1] != root]
        if any(directory == t or directory in t.parents or t in directory.parents for t in taken):
            continue
        rel = directory.relative_to(root).as_posix()
        manifest = next(((m, eco) for m, eco in _DECLARED_MANIFESTS if (directory / m).is_file()), None)
        add(directory.name, directory, manifest[1] if manifest else "generic",
            f"{rel}/{manifest[0]}" if manifest else None, "component")


def _inspect_single_root(
    descriptor_loc: str,
    descriptor: Any,
    root: Path,
    extra_excludes: Sequence[str],
) -> dict[str, Any]:
    all_files = list(iter_audit_files(root, extra_excludes=extra_excludes))
    source_files_total = sum(1 for f in all_files if f.suffix.lower() in SOURCE_CODE_EXTENSIONS)
    apps = _discover_monorepo_subapps(root, extra_excludes=extra_excludes)

    if not apps:
        langs = _detect_languages(all_files, root)
        fws, ds, br, has_doc, has_tst = _detect_frameworks_and_infra(all_files, root)
        apps = [
            {
                "id": "APP-01",
                "name": root.name if descriptor.kind != SourceKind.GIT_REMOTE else descriptor_loc.rstrip("/").split("/")[-1].removesuffix(".git"),
                "path": ".",
                "role": "application",
                "ecosystem": "generic",
                "entry_manifest": None,
                "languages": langs,
                "frameworks": fws,
                "datastores": ds,
                "brokers": br,
                "has_dockerfile": has_doc,
                "has_tests": has_tst,
                "source_files_count": source_files_total,
                "identity": IdentityResolver(root).identity_of(root),
            }
        ]

    # Déterminer la topologie (une solution .NET avec 1 seul service déployable + des bibliothèques
    # internes n'est pas un monorepo multi-applications).
    deployable_apps = [a for a in apps if a.get("role") not in NOT_DEPLOYED_ROLES]
    if len(deployable_apps) >= 2:
        topology = "monorepo"
    elif descriptor.kind == SourceKind.GIT_REMOTE:
        topology = "single_repo_remote"
    elif descriptor.kind == SourceKind.GIT_LOCAL:
        topology = "single_repo_local"
    else:
        topology = "plain_directory"

    compose_links = _detect_compose_links(root, all_files)
    return {
        "topology": topology,
        "source": descriptor.model_dump(mode="json"),
        "applications": apps,
        "inter_service_signals": {
            "compose_dependencies": compose_links,
            "shared_datastores": sorted({d for a in apps for d in a.get("datastores", [])}),
            "shared_brokers": sorted({b for a in apps for b in a.get("brokers", [])}),
        },
        "recommended_skills": _recommend_skills(apps),
        "total_source_files": source_files_total,
        "sampling_recommended": source_files_total > 2000,
    }


def _discover_from_manifest(
    manifest_path: Path,
    extra_excludes: Sequence[str],
) -> dict[str, Any]:
    manifest = _load_workspace_manifest(manifest_path)
    assert manifest is not None
    base_dir = manifest_path.parent.resolve()
    apps: list[dict[str, Any]] = []
    service_sources: list[dict[str, Any]] = []
    total_source_files = 0

    for idx, svc in enumerate(manifest["services"], 1):
        if not isinstance(svc, dict) or not svc.get("source"):
            raise AuditError(
                ErrorCode.INVALID_INPUT,
                f"Entrée de service invalide dans '{manifest_path}' (clé 'source' requise).",
            )
        raw_src = str(svc["source"]).strip()
        svc_ref = svc.get("ref")
        svc_name = str(svc.get("name") or f"service-{idx}")
        svc_role = str(svc.get("role") or "microservice")
        resolved_target = raw_src if is_git_remote_url(raw_src) else str((base_dir / raw_src).resolve())

        desc = resolve_source(resolved_target, ref=svc_ref, extra_excludes=extra_excludes)
        cm = (
            IsolatedWorkspace(desc, extra_excludes=extra_excludes)
            if desc.kind == SourceKind.GIT_REMOTE
            else nullcontext(Path(desc.resolved_root))
        )
        with cm as svc_root:
            assert svc_root is not None
            svc_root = Path(svc_root)
            entry = _build_app_entry(
                app_id=f"SVC-{idx:02d}",
                name=svc_name,
                app_root=svc_root,
                base_root=base_dir if desc.kind != SourceKind.GIT_REMOTE else svc_root,
                ecosystem="microservice",
                manifest_rel=None,
                role=svc_role,
                extra_excludes=extra_excludes,
                identity_root=svc_root,
            )
            entry["source"] = desc.model_dump(mode="json")
            apps.append(entry)
            service_sources.append({"name": svc_name, "source": desc.model_dump(mode="json")})
            total_source_files += entry["source_files_count"]

    return {
        "topology": "multi_microservices",
        "source": {
            "kind": "workspace_manifest",
            "location": str(manifest_path.resolve()),
            "name": manifest.get("name") or manifest_path.parent.name,
            "services": service_sources,
        },
        "applications": apps,
        "inter_service_signals": {
            "compose_dependencies": [],
            "shared_datastores": sorted({d for a in apps for d in a.get("datastores", [])}),
            "shared_brokers": sorted({b for a in apps for b in a.get("brokers", [])}),
        },
        "recommended_skills": _recommend_skills(apps),
        "total_source_files": total_source_files,
        "sampling_recommended": total_source_files > 2000,
    }


# Profondeur maximale des dossiers de regroupement (domaine/équipe/...) traversés pour trouver
# les dépôts d'un dossier parent : au-delà, un dossier sans manifeste n'est plus un regroupement.
MULTI_REPO_MAX_DEPTH = 4


def _is_repo_root(directory: Path) -> bool:
    # Un Dockerfile à la racine signe un livrable, même quand ses projets sont plus bas.
    return (directory / ".git").exists() or _has_root_manifest(directory) or (directory / "Dockerfile").is_file()


def _find_repo_roots(parent_dir: Path, extra_excludes: Sequence[str], depth: int = 1) -> list[Path]:
    """Dépôts sous un dossier parent, en traversant les dossiers de regroupement sans manifeste.

    Les dépôts réels sont souvent rangés par domaine (Backoffice/LAPI/tapass) : ne regarder que les
    enfants directs faisait retomber tout le domaine en une seule application.
    """
    roots: list[Path] = []
    for child in sorted(parent_dir.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        if is_excluded(child.name, extra_excludes):
            continue
        if _is_repo_root(child):
            roots.append(child)
        elif depth < MULTI_REPO_MAX_DEPTH:
            roots.extend(_find_repo_roots(child, extra_excludes, depth + 1))
    return roots


def _discover_multi_repo_parent_dir(
    parent_dir: Path,
    extra_excludes: Sequence[str],
) -> dict[str, Any] | None:
    """Détecte un dossier parent contenant plusieurs services/repos indépendants (sans manifeste racine)."""
    if (parent_dir / ".git").exists() or _has_root_manifest(parent_dir):
        return None

    service_dirs = _find_repo_roots(parent_dir, extra_excludes)
    if len(service_dirs) < 2:
        return None
    # Deux dépôts du même nom dans deux dossiers de regroupement restent deux services.
    leaf_names = [d.name for d in service_dirs]

    def _service_name(svc_dir: Path) -> str:
        if leaf_names.count(svc_dir.name) > 1:
            return svc_dir.relative_to(parent_dir).as_posix()
        return svc_dir.name

    apps: list[dict[str, Any]] = []
    service_sources: list[dict[str, Any]] = []
    total_source_files = 0
    for idx, svc_dir in enumerate(service_dirs, 1):
        desc = resolve_source(svc_dir, extra_excludes=extra_excludes)
        entry = _build_app_entry(
            app_id=f"SVC-{idx:02d}",
            name=_service_name(svc_dir),
            app_root=svc_dir,
            base_root=parent_dir,
            ecosystem="microservice",
            manifest_rel=None,
            role="microservice",
            extra_excludes=extra_excludes,
            identity_root=svc_dir,
        )
        entry["source"] = desc.model_dump(mode="json")
        apps.append(entry)
        service_sources.append({"name": _service_name(svc_dir), "source": desc.model_dump(mode="json")})
        total_source_files += entry["source_files_count"]

    all_files = list(iter_audit_files(parent_dir, extra_excludes=extra_excludes))
    compose_links = _detect_compose_links(parent_dir, all_files)

    return {
        "topology": "multi_microservices",
        "source": {
            "kind": "multi_repo_directory",
            "location": str(parent_dir.resolve()),
            "services": service_sources,
        },
        "applications": apps,
        "inter_service_signals": {
            "compose_dependencies": compose_links,
            "shared_datastores": sorted({d for a in apps for d in a.get("datastores", [])}),
            "shared_brokers": sorted({b for a in apps for b in a.get("brokers", [])}),
        },
        "recommended_skills": _recommend_skills(apps),
        "total_source_files": total_source_files,
        "sampling_recommended": total_source_files > 2000,
    }


def discover_project_topology(
    source_path: str | Path,
    ref: str | None = None,
    extra_excludes: Sequence[str] = (),
    single_repository: bool = False,
) -> dict[str, Any]:
    """Identifie la topologie (repo distant/local, dossier, monorepo, microservices) en lecture seule.

    ``single_repository`` : la source est connue pour être un seul dépôt, même si sa copie a perdu son ``.git``.
    """
    raw_str = str(source_path).strip()
    if not is_git_remote_url(raw_str):
        local_candidate = Path(raw_str).expanduser()
        if local_candidate.is_file() and (
            local_candidate.name in WORKSPACE_MANIFEST_NAMES
            or local_candidate.suffix.lower() in (".yml", ".yaml", ".json")
        ):
            return _discover_from_manifest(local_candidate, extra_excludes=extra_excludes)

        if local_candidate.is_dir():
            for mf_name in WORKSPACE_MANIFEST_NAMES:
                mf = local_candidate / mf_name
                if mf.is_file():
                    return _discover_from_manifest(mf, extra_excludes=extra_excludes)

            multi_res = None if single_repository else _discover_multi_repo_parent_dir(local_candidate.resolve(), extra_excludes=extra_excludes)
            if multi_res is not None:
                return multi_res

    descriptor = resolve_source(source_path, ref=ref, extra_excludes=extra_excludes)
    cm = (
        IsolatedWorkspace(descriptor, extra_excludes=extra_excludes)
        if descriptor.kind == SourceKind.GIT_REMOTE or ref is not None and descriptor.kind == SourceKind.GIT_LOCAL
        else nullcontext(Path(descriptor.resolved_root))
    )
    with cm as root:
        if root is None:
            raise AuditError(ErrorCode.REPO_INACCESSIBLE, "Racine source résolue nulle.")
        return _inspect_single_root(descriptor.location, descriptor, Path(root), extra_excludes=extra_excludes)
