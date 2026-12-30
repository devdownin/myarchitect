"""Projets GitLab clonés à côté du dépôt audité, pour lire ce que sa chaîne y prend par ``include: project:``.

Rien n'est téléchargé. Le projet est reconnu à l'adresse de son dépôt distant, jamais au nom de son dossier, et son
fichier est lu dans la version demandée par ``ref`` : ni dans les fichiers en cours de modification, ni dans une autre branche.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from functools import lru_cache
from pathlib import Path, PurePosixPath
import re
import subprocess
from urllib.parse import urlsplit

from myarchitec.common.evidence_links import normalize_remote

_MAX_FOLDERS = 400
_MAX_BYTES = 1_000_000

# (projet, ref, fichier) -> texte, ou la raison de l'échec
ProjectReader = Callable[[str, str, str], tuple[str | None, str]]


def _remote(folder: Path) -> str | None:
    """Adresse d'``origin``, lue sans lancer Git : beaucoup de dossiers voisins n'ont rien à voir."""
    try:
        text = (folder / ".git" / "config").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    section = re.search(r'^\s*\[remote "origin"\]\s*$(.*?)(?=^\s*\[|\Z)', text, re.M | re.S)
    url = re.search(r"^\s*url\s*=\s*(\S+)", section[1], re.M) if section else None
    return normalize_remote(url[1]) if url else None


def _folders(root: Path) -> Iterator[Path]:
    """Les voisins du dépôt, puis ceux du dossier parent : un groupe GitLab se clone souvent en sous-dossiers."""
    seen = 0
    for base in (root.parent, root.parent.parent):
        try:
            children = sorted(p for p in base.iterdir() if p.is_dir() and not p.is_symlink())
        except OSError:
            continue
        for child in children:
            seen += 1
            if seen > _MAX_FOLDERS:
                return
            if child != root:
                yield child


def _git(folder: Path, *args: str) -> bytes | None:
    try:
        done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def _revisions(ref: str) -> list[str]:
    if not ref or ref == "HEAD":
        return ["refs/remotes/origin/HEAD", "refs/remotes/origin/main", "refs/remotes/origin/master"]
    if not re.fullmatch(r"[\w][\w./+-]*", ref) or ".." in ref:
        return []
    # GitLab préfère l'étiquette à la branche de même nom.
    return [f"refs/tags/{ref}", f"refs/remotes/origin/{ref}", *([ref] if re.fullmatch(r"[0-9a-f]{40}", ref) else [])]


def neighbour_reader(root: Path) -> ProjectReader:
    root = root.resolve()

    @lru_cache(maxsize=None)
    def known() -> dict[str, Path]:
        own = _remote(root)
        host = urlsplit(own).netloc if own else ""
        out: dict[str, Path] = {}
        for folder in _folders(root):
            url = _remote(folder)
            if url and (not host or urlsplit(url).netloc == host):  # `project:` désigne toujours la même instance GitLab
                out.setdefault(urlsplit(url).path.strip("/").lower(), folder)
        return out

    @lru_cache(maxsize=None)
    def read(project: str, ref: str, file: str) -> tuple[str | None, str]:
        folder = known().get(project.strip("/").lower())
        if folder is None:
            return None, "à cloner à côté du dépôt pour être lu"
        path = PurePosixPath(file.lstrip("/")).as_posix()
        for revision in _revisions(ref):
            if (size := _git(folder, "cat-file", "-s", f"{revision}:{path}")) is not None and int(size) <= _MAX_BYTES:
                blob = _git(folder, "cat-file", "blob", f"{revision}:{path}")
                if blob is not None:
                    return blob.decode("utf-8", errors="replace"), ""
        return None, f"{path} absent de la copie locale" + (f" en version {ref}" if ref else "")

    return read


__all__ = ["ProjectReader", "neighbour_reader"]
