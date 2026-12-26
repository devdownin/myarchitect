"""Pagination homogène par curseur opaque (`cursor` / `limit`) pour les outils MCP Argos Architect."""

from __future__ import annotations

import base64
from collections.abc import Sequence
import json
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode

DEFAULT_PAGE_LIMIT = 50
MAX_PAGE_LIMIT = 200


def encode_cursor(offset: int) -> str:
    """Encode un offset entier positif en curseur opaque base64url."""
    if offset < 0:
        raise AuditError(ErrorCode.VALIDATION_FAILED, "L'offset de pagination doit être >= 0.")
    raw = json.dumps({"o": int(offset)}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str | None) -> int:
    """Décode un curseur opaque base64url en offset entier (`0` si absent)."""
    if not cursor:
        return 0
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        offset = int(payload["o"])
        if offset < 0:
            raise ValueError("negative offset")
        return offset
    except Exception as exc:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"Curseur de pagination invalide: '{cursor}'.",
            {"cursor": cursor},
        ) from exc


def paginate_items(
    items: Sequence[Any],
    *,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> dict[str, Any]:
    """Découpe une séquence selon `(cursor, limit)` borné et retourne un bloc paginé standard."""
    bounded_limit = max(1, min(int(limit or DEFAULT_PAGE_LIMIT), MAX_PAGE_LIMIT))
    offset = decode_cursor(cursor)
    total = len(items)
    page = list(items[offset : offset + bounded_limit])
    next_offset = offset + len(page)
    has_more = next_offset < total
    return {
        "items": page,
        "total": total,
        "offset": offset,
        "limit": bounded_limit,
        "next_cursor": encode_cursor(next_offset) if has_more else None,
        "has_more": has_more,
    }
