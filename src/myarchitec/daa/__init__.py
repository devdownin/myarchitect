"""Dossier d'architecture applicative (DAA) : comment l'application est construite, d'après son code."""

from .generator import DAA_FORMATS, build_daa_knowledge, generate_daa, render_daa_markdown

__all__ = ["DAA_FORMATS", "build_daa_knowledge", "generate_daa", "render_daa_markdown"]
