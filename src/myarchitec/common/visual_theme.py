"""Design System visuel unifié (palette, typographie, résolution) pour graphiques et diagrammes."""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

CHART_DPI = 240
FONT_SANS = ["Segoe UI", "DejaVu Sans", "Arial"]

PRIMARY = "#1B365D"
SECONDARY = "#2B4C7E"
TEAL = "#0F766E"
GREEN = "#16A34A"
AMBER = "#D97706"
RED = "#DC2626"
DARK_RED = "#991B1B"
PURPLE = "#7C3AED"
INDIGO = "#4F46E5"
SLATE = "#475569"
GRAY = "#9CA3AF"
LIGHT_GRAY = "#E5E7EB"
BORDER_GRAY = "#CBD5E1"
BG_LIGHT = "#F8FAFC"

MODULE_BG = "#EFF6FF"
DATA_BG = "#ECFDF5"
DATA_BORDER = "#059669"
BROKER_BG = "#FFFBEB"
BROKER_BORDER = "#D97706"
EXT_BG = "#F3F4F6"
EXT_BORDER = "#6B7280"
CYCLE_RED = "#DC2626"


def configure_matplotlib() -> None:
    """Applique la configuration typographique homogène MyArchitec à Matplotlib."""
    plt.rcParams["font.sans-serif"] = FONT_SANS
    plt.rcParams["axes.unicode_minus"] = False


def save_figure(fig: plt.Figure, output_path: Path, dpi: int = CHART_DPI) -> Path:
    """Sauvegarde une figure PNG haute résolution sur fond blanc et libère le contexte."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(str(output_path), dpi=dpi, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return output_path
