"""Contrôle de version : code, journal et tags doivent annoncer la même chose."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "check_version", Path(__file__).resolve().parents[1] / "scripts" / "check_version.py"
)
assert _SPEC and _SPEC.loader
check_version = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(check_version)

JOURNAL = "## [0.9.0] — Non publié\n\n## [0.8.1] — 2026-12-23\n\n## [0.8.0] — 2026-12-22\n"
TAGS = ["v0.8.0", "v0.8.1", "v0.9.0-rc.1"]


def test_versions_alignees() -> None:
    assert check_version.problems("0.9.0", "0.9.0", JOURNAL, TAGS, None) == []
    assert check_version.problems("0.9.0", "0.9.0", JOURNAL, [*TAGS, "v0.9.0"], "v0.9.0") == []


def test_le_cas_de_la_v0_8_1_est_refuse() -> None:
    journal = "## [Non publié]\n\n## [0.8.0] — 2026-12-22\n"
    found = " ".join(check_version.problems("0.8.0", "0.8.0", journal, TAGS, "v0.8.1"))
    assert "Le tag v0.8.1 ne correspond pas" in found
    assert "doit passer au-dessus" in found
    assert "il manque la section [0.8.1]" in found


@pytest.mark.parametrize(
    ("version", "module", "journal", "attendu"),
    [
        ("0.9.0", "0.8.1", JOURNAL, "__init__.py annonce 0.8.1"),
        ("0.10.0", "0.10.0", JOURNAL, "la première section doit être [0.10.0]"),
        ("0.9", "0.9", JOURNAL, "format attendu"),
    ],
)
def test_chaque_ecart_est_nomme(version: str, module: str, journal: str, attendu: str) -> None:
    assert attendu in " ".join(check_version.problems(version, module, journal, TAGS, None))


def test_les_versions_se_comparent_en_nombres() -> None:
    journal = "## [0.10.0] — Non publié\n\n## [0.9.0] — 2026-12-30\n"
    assert check_version.problems("0.10.0", "0.10.0", journal, ["v0.9.0"], None) == []
