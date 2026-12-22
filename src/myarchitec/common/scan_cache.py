"""Mémoire des lectures coûteuses, le temps d'un processus.

``analyze`` lit le même code pour l'audit, le registre, le DAT et le DAA. Un résultat n'est repris que si le contenu
des fichiers lus, leurs chemins et les paramètres sont identiques : la clé est une empreinte SHA-256, jamais un nom
de dossier ni une date. Rien n'est écrit sur disque. ``MYARCHITEC_NO_SCAN_CACHE=1`` désactive tout.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Sequence
import hashlib
import os
from pathlib import Path
import pickle
import threading
from typing import Any, TypeVar

from .exclusions import iter_audit_files

T = TypeVar("T")

MAX_BYTES = 192 * 1024 * 1024
_lock = threading.Lock()
_entries: OrderedDict[str, bytes] = OrderedDict()
_size = 0


def digest(*parts: Any) -> str:
    """Empreinte de valeurs simples (textes, octets, nombres, listes) ; chaque partie est délimitée."""
    h = hashlib.sha256()
    for part in parts:
        raw = part if isinstance(part, bytes) else repr(part).encode("utf-8", "surrogatepass")
        h.update(f"{type(part).__name__}:{len(raw)}:".encode())
        h.update(raw)
    return h.hexdigest()


def tree_digest(root: Path, extra_excludes: Sequence[str] = ()) -> str:
    """Empreinte du chemin relatif et du contenu de chaque fichier audité sous ``root``."""
    base = root.resolve()
    h = hashlib.sha256()
    for path in iter_audit_files(base, extra_excludes=extra_excludes):
        raw = path.read_bytes()
        h.update(f"{path.relative_to(base).as_posix()}\0{len(raw)}\0".encode("utf-8", "surrogatepass"))
        h.update(raw)
    return h.hexdigest()


def remember(key: str, compute: Callable[[], T]) -> T:
    """Résultat de ``compute``, repris s'il est déjà connu. L'appelant reçoit toujours sa propre copie."""
    global _size
    if os.environ.get("MYARCHITEC_NO_SCAN_CACHE"):
        return compute()
    with _lock:
        blob = _entries.get(key)
        if blob is not None:
            _entries.move_to_end(key)
    if blob is not None:
        return pickle.loads(blob)  # noqa: S301 — octets produits par ce processus, jamais lus du disque
    value = compute()
    blob = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
    if len(blob) <= MAX_BYTES // 4:
        with _lock:
            if key not in _entries:
                _entries[key] = blob
                _size += len(blob)
                while _size > MAX_BYTES:
                    _size -= len(_entries.popitem(last=False)[1])
    return value


def clear() -> None:
    global _size
    with _lock:
        _entries.clear()
        _size = 0
