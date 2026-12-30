"""Reconnaître un Dockerfile à son nom, au même endroit pour tous les lecteurs."""

from __future__ import annotations

import re

# `Dockerfile.dockerignore` liste ce que l'image n'embarque pas ; `Dockerfile.md` la décrit.
_NOT_A_DOCKERFILE = (".dockerignore", ".md", ".txt", ".bak")
_NAME_RE = re.compile(r"^(?:dockerfile|containerfile)(?:[.-].*)?$|\.dockerfile$", re.I)
_DEV_NAME_RE = re.compile(r"(?:^|[._-])(?:dev|devel|development|devcontainer)(?:[._-]|$)", re.I)


def is_dockerfile(name: str) -> bool:
    """``name`` : le nom du fichier, sans son dossier."""
    return bool(_NAME_RE.search(name)) and not name.lower().endswith(_NOT_A_DOCKERFILE)


def is_dev_dockerfile(rel: str) -> bool:
    """Image de travail (``.devcontainer/``, ``Dockerfile.dev-backend``) : elle n'est pas livrée."""
    *folders, name = rel.split("/")
    return ".devcontainer" in folders or bool(_DEV_NAME_RE.search(name))


__all__ = ["is_dev_dockerfile", "is_dockerfile"]
