"""Codes d'erreur standardisés et exception métier pour les serveurs MCP Argos Architect."""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    """Codes d'erreur contractuels exposés par les outils MCP."""

    REPO_INACCESSIBLE = "REPO_INACCESSIBLE"
    COMMIT_NOT_FOUND = "COMMIT_NOT_FOUND"
    EXECUTION_NOT_AUTHORIZED = "EXECUTION_NOT_AUTHORIZED"
    TOOL_UNAVAILABLE = "TOOL_UNAVAILABLE"
    INVALID_INPUT = "INVALID_INPUT"
    VALIDATION_FAILED = "VALIDATION_FAILED"
    PATH_OUTSIDE_SCOPE = "PATH_OUTSIDE_SCOPE"
    SECRET_EXPOSURE_BLOCKED = "SECRET_EXPOSURE_BLOCKED"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class AuditError(Exception):
    """Exception structurée convertissable en réponse MCP standardisée."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        """Retourne la représentation sérialisable de l'erreur."""
        return {
            "error": {
                "code": self.code.value,
                "message": self.message,
                "details": self.details,
            }
        }
