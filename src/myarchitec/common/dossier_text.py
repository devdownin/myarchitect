"""Texte des dossiers déjà générés, pour y retrouver une phrase citée."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import re

_DOSSIERS = ("dat/dat.md", "dat.md", "daa/daa.md", "daa.md")


def plain(text: str) -> str:
    """Le texte sans sa mise en forme Markdown : c'est ainsi qu'une phrase se recopie."""
    return " ".join(re.sub(r"[*`]|\\(?=\|)", "", text).split()).casefold()


def dossier_texts(folder: Path) -> dict[str, str]:
    """DAT et DAA d'un dossier de livrables, par chemin relatif."""
    return {name: path.read_text(encoding="utf-8", errors="replace") for name in _DOSSIERS if (path := folder / name).is_file()}


def still_written(claim: str, texts: Sequence[str]) -> bool:
    """La phrase démentie figure-t-elle encore dans un dossier ? La mise en forme Markdown ne compte pas."""
    wanted = plain(claim)
    return bool(wanted) and any(wanted in plain(t) for t in texts)


__all__ = ["dossier_texts", "plain", "still_written"]
