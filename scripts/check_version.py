#!/usr/bin/env python3
"""Vérifie que pyproject.toml, __init__.py, CHANGELOG.md et les tags Git annoncent la même version.

La v0.8.1 a été publiée alors que le code annonçait 0.8.0 : la CI du tag a refusé l'image Docker, et
« Quoi de neuf » ne pouvait plus distinguer les deux versions. Le contrôle échoue en quelques secondes,
sur chaque pull request, au lieu d'attendre la publication.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STABLE_TAG = re.compile(r"v(\d+\.\d+\.\d+)")


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def problems(version: str, module: str, changelog: str, tags: list[str], current_tag: str | None) -> list[str]:
    """`current_tag` est le tag en cours de publication, ou None hors publication."""
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        return [f"pyproject.toml : version {version!r}, format attendu MAJEUR.MINEUR.CORRECTIF."]
    found: list[str] = []
    if module != version:
        found.append(f"src/myarchitec/__init__.py annonce {module}, pyproject.toml {version}.")
    sections = re.findall(r"(?m)^## \[([^\]]+)\]", changelog)
    if not sections or sections[0] != version:
        found.append(f"CHANGELOG.md : la première section doit être [{version}], pas [{sections[0] if sections else ''}].")
    if current_tag is not None and current_tag != f"v{version}":
        found.append(f"Le tag {current_tag} ne correspond pas à la version {version} du code.")
    released = sorted((m.group(1) for m in map(STABLE_TAG.fullmatch, tags) if m), key=_key)
    if released:
        latest = released[-1]
        if _key(version) < _key(latest):
            found.append(f"La v{latest} est déjà publiée : la version {version} doit passer au-dessus.")
        if latest not in sections:
            found.append(f"CHANGELOG.md : il manque la section [{latest}], déjà publiée.")
    return found


def main() -> int:
    version = str(tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"])
    init = (ROOT / "src" / "myarchitec" / "__init__.py").read_text(encoding="utf-8")
    module = re.search(r'(?m)^__version__ = "([^"]+)"', init)
    listed = subprocess.run(["git", "tag"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    name = os.environ.get("GITHUB_REF_NAME", "")
    publishing = os.environ.get("GITHUB_REF_TYPE") == "tag" and name.startswith("v")
    found = problems(
        version,
        module.group(1) if module else "",
        (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"),
        listed,
        name if publishing else None,
    )
    for problem in found:
        print(f"::error::{problem}" if os.environ.get("GITHUB_ACTIONS") else problem, file=sys.stderr)
    if not found:
        print(f"Version {version} : code, journal et tags concordent.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
