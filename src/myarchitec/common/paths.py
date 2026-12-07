"""Résolution portable de la racine du projet et des ressources (`skills/`, `templates/`, `schemas/`)."""

from __future__ import annotations

import os
from pathlib import Path


def resolve_project_root(module_file: str | Path, parents_up: int) -> Path:
    """Résout la racine contenant `skills/`, `templates/` et `schemas/` (editable, package ou Docker)."""
    env_home = os.getenv("MYARCHITEC_HOME")
    if env_home:
        candidate_env = Path(env_home).expanduser().resolve()
        if candidate_env.is_dir():
            return candidate_env

    parents = Path(module_file).resolve().parents
    fallback = parents[min(parents_up, len(parents) - 1)]
    if (fallback / "skills").is_dir():
        return fallback

    docker_home = Path("/app")
    if (docker_home / "skills").is_dir():
        return docker_home

    return fallback
