"""Filtres d'exclusions, contrôle anti-traversal et empreinte déterministe de dossier."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextvars import ContextVar
import fnmatch
from functools import lru_cache
import hashlib
import os
from pathlib import Path, PurePosixPath
import re

from .errors import AuditError, ErrorCode

DEFAULT_EXCLUDED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "target",
        "build",
        "bin",
        "obj",
        "dist",
        "out",
        ".gradle",
        ".mvn",
        ".idea",
        ".vs",
        ".vscode",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        "audit-output",
    }
)

DEFAULT_EXCLUDED_FILE_GLOBS: tuple[str, ...] = (
    "*.generated.*",
    "*.g.cs",
    "*.designer.cs",
    "*.pb.go",
    "*_pb2.py",
    "package-lock.json",
    "npm-shrinkwrap.json",
    "bun.lock",
    "yarn.lock",
    "pnpm-lock.yaml",
    "poetry.lock",
    "Cargo.lock",
    "*.min.js",
    "*.min.css",
    # Fichiers d'Argos Architect : une réponse ou un réglage n'est pas une preuve lue dans le code.
    "myarchitec.yml",
    "myarchitec.answers.yml",
)

# Écartés de l'analyse du code, mais seuls à donner une version installée : une copie du dépôt doit les garder.
_VERSION_SOURCE = re.compile(r"package-lock\.json|npm-shrinkwrap\.json|pnpm-lock\.yaml|yarn\.lock|bun\.lock|(?:angular|kendo)[\w.-]*\.min\.js", re.I)

# Exclusions du projet analysé (``exclude`` de ``myarchitec.yml``), le temps d'une analyse.
project_excludes: ContextVar[tuple[str, ...]] = ContextVar("project_excludes", default=())

DEFAULT_BINARY_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".jar",
        ".war",
        ".ear",
        ".class",
        ".dll",
        ".exe",
        ".pdb",
        ".so",
        ".dylib",
        ".a",
        ".o",
        ".obj",
        ".zip",
        ".tar",
        ".gz",
        ".tgz",
        ".7z",
        ".rar",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".ico",
        ".webp",
        ".pdf",
        ".docx",
        ".xlsx",
        ".pptx",
        ".woff",
        ".woff2",
        ".ttf",
        ".eot",
        ".pyc",
        ".pyo",
        ".nupkg",
    }
)


def ensure_within_root(root: Path, candidate: Path) -> Path:
    """Vérifie que `candidate` (résolu) reste strictement à l'intérieur de `root`."""
    resolved_root = root.resolve()
    resolved_candidate = candidate.resolve()
    try:
        resolved_candidate.relative_to(resolved_root)
    except ValueError as exc:
        raise AuditError(
            ErrorCode.PATH_OUTSIDE_SCOPE,
            f"Le chemin '{candidate}' sort de la racine autorisée '{resolved_root}'.",
            {"root": str(resolved_root), "candidate": str(resolved_candidate)},
        ) from exc
    return resolved_candidate


@lru_cache(maxsize=262_144)
def _excluded_by_default(clean: str) -> bool:
    posix = PurePosixPath(clean)
    if any(part in DEFAULT_EXCLUDED_DIRS for part in posix.parts) or posix.suffix.lower() in DEFAULT_BINARY_EXTENSIONS:
        return True
    return any(fnmatch.fnmatch(posix.name, p) or fnmatch.fnmatch(clean, p) for p in DEFAULT_EXCLUDED_FILE_GLOBS)


def is_excluded(rel_posix_path: str, extra_excludes: Sequence[str] = ()) -> bool:
    """Indique si un chemin relatif POSIX doit être exclu par défaut ou via `extra_excludes`."""
    clean = rel_posix_path.strip().replace("\\", "/")
    while clean.startswith("./"):
        clean = clean[2:]
    clean = clean.lstrip("/")
    if not clean:
        return False

    return _excluded_by_default(clean) or _excluded_by_user(clean, extra_excludes)


def is_version_source(rel_posix_path: str, extra_excludes: Sequence[str] = ()) -> bool:
    """Fichier de verrouillage ou bibliothèque copiée, que l'utilisateur n'a pas écarté."""
    path = PurePosixPath(rel_posix_path)
    return bool(_VERSION_SOURCE.fullmatch(path.name)) and not _excluded_by_user(path.as_posix(), extra_excludes)


def _excluded_by_user(clean: str, extra_excludes: Sequence[str]) -> bool:
    extra_excludes = (*extra_excludes, *project_excludes.get())
    if not extra_excludes:
        return False

    posix = PurePosixPath(clean)
    parts, filename = posix.parts, posix.name
    for pattern in extra_excludes:
        norm_pat = pattern.replace("\\", "/").strip()
        if not norm_pat:
            continue
        if norm_pat.endswith("/"):
            dir_name = norm_pat.rstrip("/")
            if clean == dir_name or clean.startswith(f"{dir_name}/") or dir_name in parts[:-1]:
                return True
        elif (
            fnmatch.fnmatch(clean, norm_pat)
            or fnmatch.fnmatch(filename, norm_pat)
            or norm_pat in parts
        ):
            return True

    return False


def iter_audit_files(root: Path, extra_excludes: Sequence[str] = ()) -> Iterator[Path]:
    """Parcourt de façon déterministe et triée les fichiers auditables sous `root`."""
    resolved_root = root.resolve()
    collected: list[tuple[str, Path]] = []

    for dirpath, dirnames, filenames in os.walk(resolved_root, followlinks=False):
        current_dir = Path(dirpath)
        rel_dir = current_dir.relative_to(resolved_root)

        kept_dirs: list[str] = []
        for dirname in sorted(dirnames):
            candidate_dir = current_dir / dirname
            if candidate_dir.is_symlink():
                continue
            rel_posix = (rel_dir / dirname).as_posix()
            if not is_excluded(f"{rel_posix}/", extra_excludes):
                kept_dirs.append(dirname)
        dirnames[:] = kept_dirs

        for filename in sorted(filenames):
            candidate_file = current_dir / filename
            if candidate_file.is_symlink():
                try:
                    ensure_within_root(resolved_root, candidate_file)
                except (AuditError, OSError, RuntimeError):  # RuntimeError : boucle de liens
                    continue
                if not candidate_file.is_file():  # lien cassé : rien à lire
                    continue
            rel_posix = (rel_dir / filename).as_posix()
            if not is_excluded(rel_posix, extra_excludes):
                collected.append((rel_posix, candidate_file))

    collected.sort(key=lambda item: item[0])
    for _, path in collected:
        yield path


def compute_directory_fingerprint(root: Path, extra_excludes: Sequence[str] = ()) -> str:
    """Calcule un hash SHA-256 déterministe sur tous les fichiers inclus d'un dossier."""
    resolved_root = root.resolve()
    master = hashlib.sha256()

    for file_path in iter_audit_files(resolved_root, extra_excludes=extra_excludes):
        rel_posix = file_path.relative_to(resolved_root).as_posix()
        file_hash = hashlib.sha256()
        with file_path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                file_hash.update(chunk)
        master.update(f"{rel_posix}\0{file_hash.hexdigest()}\n".encode("utf-8"))

    return master.hexdigest()
