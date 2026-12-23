"""Dossier d'exploitation (DEX) selon le standard DEX-STD-001 : faits du dépôt et données déclarées, note et verdict."""

from .generator import DEX_FORMATS, generate_dex

__all__ = ["DEX_FORMATS", "generate_dex"]
