"""Design System visuel unifié (palette, typographie, résolution) pour graphiques et diagrammes."""

from __future__ import annotations

import base64
from functools import lru_cache
import html
from pathlib import Path
import re

import matplotlib

matplotlib.use("Agg")
from matplotlib import font_manager  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402

CHART_DPI = 240
# Inter est livrée avec le paquet (licence OFL, ``fonts/OFL.txt``) : le même dessin sur tous les postes.
# DejaVu Sans, livrée avec matplotlib, prend le relais pour les caractères absents d'Inter.
FONTS_DIR = Path(__file__).with_name("fonts")
BRAND_DIR = Path(__file__).with_name("brand")
FONT_SANS = ["Inter", "DejaVu Sans"]
for _file in sorted(FONTS_DIR.glob("*.otf")):
    font_manager.fontManager.addfont(str(_file))

PRIMARY = "#1B365D"
SECONDARY = "#2B4C7E"
TEAL = "#0F766E"
# États : trio distinct pour les daltoniens (écart OKLab ≥ 10 en deutéranopie). L'ambre est trop clair pour du
# texte sur fond blanc : il se pose en aplat, à côté d'un libellé.
GREEN = "#0E9F7E"
AMBER = "#F2A600"
RED = "#C2263B"
DARK_RED = "#7F1D2D"
PURPLE = "#7C3AED"
INDIGO = "#4F46E5"
SLATE = "#475569"
GRAY = "#9CA3AF"
LIGHT_GRAY = "#E5E7EB"
BORDER_GRAY = "#CBD5E1"
BG_LIGHT = "#F8FAFC"

MODULE_BG = "#EAF1FB"
DATA_BG = "#D5EFEA"
DATA_BORDER = "#0E8574"
DATA_INK = "#0B3B34"
BROKER_BG = "#FDEFD3"
BROKER_BORDER = "#B7791F"
BROKER_INK = "#5B3A00"
EXT_BG = "#F3F5F9"
EXT_BORDER = "#64748B"
EXT_INK = "#334155"
PLATFORM_BG = "#E3E9F2"
PLATFORM_BORDER = "#8493AB"
CYCLE_RED = RED
INK = "#0F172A"
BAR = "#2F6DB5"  # longueur d'une barre qui ne dit pas un état
TRACK = "#E9EEF5"

# Rôle d'un élément de schéma -> (fond, bord, texte). Une couleur dit toujours la même chose, d'un document à l'autre ;
# la provenance (déclaré, déduit) se lit dans le trait et dans le texte.
ROLES: dict[str, tuple[str, str, str]] = {
    "app": (PRIMARY, PRIMARY, "#FFFFFF"),
    "component": (MODULE_BG, SECONDARY, PRIMARY),
    "platform": (PLATFORM_BG, PLATFORM_BORDER, PRIMARY),
    "database": (DATA_BG, DATA_BORDER, DATA_INK),
    "topic": (BROKER_BG, BROKER_BORDER, BROKER_INK),
    "link": (EXT_BG, EXT_BORDER, EXT_INK),
    "cycle": ("#FBE4E7", RED, DARK_RED),
}
ROLES_FR = {"app": "Application ou service", "component": "Composant", "platform": "Socle technique", "database": "Stockage",
            "topic": "Messages", "link": "Externe", "cycle": "Cycle de dépendances"}

# Couleur claire -> (variable CSS, couleur en mode sombre), pour les schémas SVG des pages HTML.
DARK_COLORS: dict[str, tuple[str, str]] = {
    "#FFFFFF": ("fig-paper", "#16243A"),
    INK: ("fig-ink", "#E9EEF6"),
    BAR: ("fig-bar", "#6FA8EE"),
    TRACK: ("fig-track", "#22344F"),
    PRIMARY: ("fig-navy", "#A9C5EE"),
    SECONDARY: ("fig-line", "#8FB0DC"),
    SLATE: ("fig-muted", "#A5B2C8"),
    MODULE_BG: ("fig-soft", "#22344F"),
    BORDER_GRAY: ("fig-grid", "#3A4B66"),
    BG_LIGHT: ("fig-even", "#1B2B44"),
    PLATFORM_BG: ("fig-platform", "#2B3B55"),
    PLATFORM_BORDER: ("fig-platform-line", "#7385A3"),
    DATA_BG: ("fig-data", "#12433F"),
    DATA_BORDER: ("fig-data-line", "#3CC0AB"),
    DATA_INK: ("fig-data-ink", "#D5EFEA"),
    BROKER_BG: ("fig-topic", "#4A3510"),
    BROKER_BORDER: ("fig-topic-line", "#E0A53A"),
    BROKER_INK: ("fig-topic-ink", "#FDEFD3"),
    EXT_BG: ("fig-ext", "#1F2D45"),
    EXT_BORDER: ("fig-ext-line", "#8896AE"),
    EXT_INK: ("fig-ext-ink", "#D3DBE8"),
    RED: ("fig-alert", "#F0808F"),
    DARK_RED: ("fig-alert-ink", "#FBD5DA"),
    "#FBE4E7": ("fig-alert-bg", "#4A1B25"),
}
ON_NAVY = "#FFFFFE"  # texte posé sur le bleu marine : clair le jour, sombre la nuit, quand le bleu s'éclaircit
DARK_COLORS[ON_NAVY] = ("fig-on-navy", "#0F1A2B")
ROLES["app"] = (PRIMARY, PRIMARY, ON_NAVY)


def css_color(color: str) -> str:
    """Couleur d'un schéma SVG : suit le mode sombre dans une page du projet, garde sa valeur claire ailleurs."""
    name = DARK_COLORS.get(color.upper() if color.startswith("#") else color)
    return f"var(--{name[0]},{color})" if name else color


def dark_figures_css(selector: str = "body.dark-mode") -> str:
    """Couleurs sombres des schémas, et retour aux couleurs claires à l'impression."""
    dark = "".join(f"--{n}:{c};" for n, c in DARK_COLORS.values())
    light = "".join(f"--{n}:{c} !important;" for c, (n, _d) in DARK_COLORS.items())
    return f"{selector}{{{dark}}}@media print{{{selector}{{{light}}}}}"


def page_svg(svg: str, label: str, css_class: str = "") -> str:
    """SVG à poser dans une page : à sa taille de lecture ; plus large que l'écran, il défile au lieu de rapetisser."""
    width = int(re.search(r' width="(\d+)"', svg)[1])  # type: ignore[index]
    return svg.strip().replace("<svg ", f'<svg class="{css_class}" role="img" aria-label="{html.escape(label, quote=True)}" '
                               f'style="display:block;margin:0 auto;height:auto;width:100%;max-width:{width}px;min-width:{min(width, 640)}px" ', 1)


@lru_cache(maxsize=1)
def font_face_css() -> str:
    """Inter incluse dans la page : aucun appel réseau, même dessin partout."""
    return "".join(
        f"@font-face{{font-family:Inter;font-weight:{weight};font-display:swap;src:url(data:font/woff2;base64,"
        f"{base64.b64encode((FONTS_DIR / f'Inter-{name}.woff2').read_bytes()).decode('ascii')}) format('woff2')}}"
        for name, weight in (("Regular", "400 500"), ("Bold", "600 800"))
    )


def app_icon_uri() -> str:
    """Icône d'Argos Architect, incluse dans la page comme la police."""
    return "data:image/svg+xml;base64," + base64.b64encode((BRAND_DIR / "architect.svg").read_bytes()).decode("ascii")


def configure_matplotlib() -> None:
    """Applique la configuration typographique homogène Argos Architect à Matplotlib."""
    plt.rcParams["font.sans-serif"] = FONT_SANS
    plt.rcParams["axes.unicode_minus"] = False


def save_figure(fig: plt.Figure, output_path: Path, dpi: int = CHART_DPI) -> Path:
    """Sauvegarde une figure PNG haute résolution sur fond blanc et libère le contexte."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(str(output_path), dpi=dpi, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return output_path
