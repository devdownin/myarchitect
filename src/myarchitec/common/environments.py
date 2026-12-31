"""Environnement de déploiement reconnu au nom d'un fichier ou d'un dossier."""

from __future__ import annotations

from pathlib import PurePosixPath
import re

ENVIRONMENTS = {
    "dev": "dev", "development": "dev", "local": "local", "override": "local", "int": "int", "integration": "int",
    "test": "test", "tests": "test", "qa": "qa", "uat": "uat", "recette": "recette", "staging": "staging", "stage": "staging",
    "preprod": "preprod", "prod": "prod", "production": "prod", "demo": "demo", "ci": "ci", "devcontainer": "dev",
}
NOT_OPERATED = frozenset({"dev", "local", "test", "ci"})


def environment_of(rel: str) -> str | None:
    """Environnement lu dans le chemin : ``overlays/prod``, ``values-staging.yaml``, ``docker-compose.dev.yml``."""
    p = PurePosixPath(rel)
    for word in reversed([w for part in (*p.parts[:-1], p.stem) for w in re.split(r"[-_.]", part.lower())]):
        if word in ENVIRONMENTS:
            return ENVIRONMENTS[word]
    return None


__all__ = ["ENVIRONMENTS", "NOT_OPERATED", "environment_of"]
