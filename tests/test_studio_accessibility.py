"""Contrastes du Studio, syntaxe de son script et port par défaut de `myarchitec ui`."""

from __future__ import annotations

import inspect
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from myarchitec import cli
from myarchitec.common.visual_theme import app_icon_uri
from myarchitec.report_mcp.studio_gallery import render_reports_gallery_html
from myarchitec.web_ui import _STUDIO_HTML_TEMPLATE, run_studio_server


def _variables(selector: str) -> dict[str, str]:
    blocks = re.findall(rf"^  {re.escape(selector)} \{{([^}}]*)\}}", _STUDIO_HTML_TEMPLATE, re.M)
    block = next(b for b in blocks if "--bg:" in b)
    return dict(re.findall(r"--([a-z]+): (#[0-9A-Fa-f]{6})", block))


def _luminance(color: str) -> float:
    channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(first: str, second: str) -> float:
    dark, light = sorted((_luminance(first), _luminance(second)))
    return (light + 0.05) / (dark + 0.05)


@pytest.mark.parametrize("selector", [":root", "body.dark-mode"])
def test_studio_text_and_control_contrast(selector: str) -> None:
    theme = _variables(selector)
    for background in ("bg", "card", "even"):
        assert _contrast(theme["muted"], theme[background]) >= 4.5, background
    # Les champs et boutons sont posés sur une carte ou sur le fond de page.
    for background in ("bg", "card"):
        assert _contrast(theme["control"], theme[background]) >= 3, background


@pytest.mark.parametrize("selector", [".btn", "input[type=text], select, textarea", ".dec"])
def test_studio_controls_use_the_contrasted_border(selector: str) -> None:
    assert re.search(
        rf"^  {re.escape(selector)} \{{[^}}]*border: 1px solid var\(--control\)", _STUDIO_HTML_TEMPLATE, re.M
    )


def test_studio_default_port_leaves_the_argos_manifest_repository_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    received: dict[str, object] = {}
    monkeypatch.setattr("myarchitec.web_ui.run_studio_server", lambda *_, **kwargs: received.update(kwargs))
    cli.main(["ui"])
    assert received["port"] == 8096
    assert inspect.signature(run_studio_server).parameters["port"].default == 8096


@pytest.mark.skipif(shutil.which("node") is None, reason="node absent")
def test_studio_script_parses(tmp_path: Path) -> None:
    """Une apostrophe droite dans un libellé entre apostrophes coupe tout le script, sans qu'aucune route n'échoue."""
    scripts = re.findall(r"<script(?![^>]*json)[^>]*>(.*?)</script>", _STUDIO_HTML_TEMPLATE, re.S)
    assert scripts
    for index, script in enumerate(scripts):
        path = tmp_path / f"studio-{index}.js"
        path.write_text(script, encoding="utf-8")
        result = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True, check=False)
        assert result.returncode == 0, result.stderr


def test_studio_and_gallery_carry_the_embedded_icon(tmp_path: Path) -> None:
    """L'icône est incluse dans la page : ni appel réseau, ni fichier absent du paquet installé."""
    icon = app_icon_uri()
    assert icon.startswith("data:image/svg+xml;base64,")
    for page in (_STUDIO_HTML_TEMPLATE, render_reports_gallery_html(tmp_path)):
        assert page.count(icon) == 2, "l'onglet du navigateur et l'en-tête"
    package_data = (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert "common/brand/*" in package_data
