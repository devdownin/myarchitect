"""Causes lisibles des échecs d'outils MCP.

Le SDK MCP tait le texte de toute exception imprévue : l'agent ne lisait que
« Error executing tool run_pre_audit » et ne pouvait ni corriger son appel, ni dire
à la personne quoi faire. Une erreur de fichier ou une erreur métier se dit ; le reste
demeure tu, comme le SDK le veut.
"""

from __future__ import annotations

from collections.abc import Callable
import functools
import inspect
import os
import shutil
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .errors import AuditError


def describe_os_error(exc: OSError) -> str:
    """Phrase qui nomme le chemin en cause et, pour un refus d'accès, le remède."""
    if isinstance(exc, shutil.Error) and exc.args and isinstance(exc.args[0], list) and exc.args[0]:
        failures = exc.args[0]
        return f"Copie de la source incomplète : {len(failures)} élément(s) illisible(s), dont {failures[0][0]}."
    path = exc.filename or "chemin inconnu"
    if isinstance(exc, PermissionError):
        uid = f" (uid {os.getuid()})" if hasattr(os, "getuid") else ""
        return (
            f"Accès refusé : {path}. Donner à l'utilisateur du serveur Argos Architect{uid} "
            "le droit d'écrire dans le dossier de sortie, ou de lire la source."
        )
    if isinstance(exc, FileNotFoundError):
        return f"Fichier ou dossier introuvable : {path}."
    return f"Erreur de fichier sur {path} : {exc.strerror or type(exc).__name__}."


def _told(exc: AuditError | OSError) -> ToolError:
    if isinstance(exc, AuditError):
        return ToolError(f"{exc.code.value} : {exc.message}")
    return ToolError(describe_os_error(exc))


def _explained(fn: Callable[..., Any]) -> Callable[..., Any]:
    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return await fn(*args, **kwargs)
            except (AuditError, OSError) as exc:
                raise _told(exc) from exc

        return async_wrapper

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except (AuditError, OSError) as exc:
            raise _told(exc) from exc

    return wrapper


def explain_tool_failures(server: MCPServer) -> None:
    """À appeler une fois tous les outils enregistrés."""
    for tool in getattr(getattr(server, "_tool_manager", None), "_tools", {}).values():
        tool.fn = _explained(tool.fn)
