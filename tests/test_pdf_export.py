"""Export PDF : LibreOffice est simulé, sauf dans le dernier test."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from myarchitec import cli
from myarchitec.report_mcp import docx_theme, server, toc_pages
from myarchitec.report_mcp.docx_theme import convert_docx_to_pdf


@pytest.fixture
def soffice(monkeypatch):
    """Faux LibreOffice : note ses commandes et écrit un PDF, sauf si ``fail`` est posé."""
    state = SimpleNamespace(calls=[], fail=None, order=[])

    real_run, real_which = subprocess.run, shutil.which

    def run(cmd, **kwargs):
        if cmd[0] != "/usr/bin/soffice":
            return real_run(cmd, **kwargs)
        state.calls.append(cmd)
        state.order.append("pdf")
        if isinstance(state.fail, Exception):
            raise state.fail
        if state.fail:
            return SimpleNamespace(returncode=0, stdout="", stderr=state.fail)
        out = Path(cmd[cmd.index("--outdir") + 1])
        for source in cmd[cmd.index("--outdir") + 2 :]:
            (out / f"{Path(source).stem}.pdf").write_bytes(b"%PDF-neuf")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(toc_pages.shutil, "which", lambda name, **kw: "/usr/bin/soffice" if name == "soffice" else real_which(name, **kw))
    monkeypatch.setattr(toc_pages.subprocess, "run", run)
    monkeypatch.setattr(docx_theme, "fill_toc_page_numbers", lambda paths: state.order.append("sommaire"))
    return state


def _word(tmp_path: Path) -> Path:
    path = tmp_path / "rapport.docx"
    path.write_bytes(b"docx")
    return path


def test_each_conversion_has_its_own_profile(soffice, tmp_path: Path) -> None:
    # Le profil par défaut, dans $HOME, est en lecture seule dans le pré-audit isolé et partagé entre conversions
    for _ in range(2):
        assert convert_docx_to_pdf(_word(tmp_path), tmp_path) == (tmp_path / "rapport.pdf", None)
    profiles = [arg for cmd in soffice.calls for arg in cmd if arg.startswith("-env:UserInstallation=file:")]
    assert len(profiles) == 2 and len(set(profiles)) == 2


def test_toc_is_numbered_before_the_conversion(soffice, tmp_path: Path) -> None:
    convert_docx_to_pdf(_word(tmp_path), tmp_path)
    assert soffice.order == ["sommaire", "pdf"]


@pytest.mark.parametrize(
    ("failure", "cause"),
    [
        ("User installation could not be completed.", "User installation"),
        (subprocess.TimeoutExpired("soffice", 120), "délai de 120 s"),
        (OSError("binaire illisible"), "binaire illisible"),
    ],
)
def test_a_missing_pdf_says_why_and_never_returns_an_old_one(soffice, tmp_path: Path, failure, cause: str) -> None:
    (tmp_path / "rapport.pdf").write_bytes(b"%PDF-ancien")
    soffice.fail = failure
    path, error = convert_docx_to_pdf(_word(tmp_path), tmp_path)
    assert path is None
    assert cause in (error or "")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "app"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "app"\n', encoding="utf-8")
    (root / "main.py").write_text("print('ok')\n", encoding="utf-8")
    return root


def test_pre_audit_cli_reports_the_missing_pdf(soffice, project: Path, tmp_path: Path, capsys) -> None:
    soffice.fail = "User installation could not be completed."
    cli.main(["pre-audit", str(project), "--out", str(tmp_path / "out"), "--convert-pdf"])
    assert "Attention : Conversion PDF échouée : User installation" in capsys.readouterr().out


def test_mcp_tools_report_the_pdf(soffice, project: Path, tmp_path: Path) -> None:
    import asyncio

    out = tmp_path / "out"
    mcp = server.create_server()
    mcp._served_reports_root = out

    def call(name: str, **args):
        result = asyncio.run(mcp.call_tool(name, args))
        return result.structured_content

    soffice.fail = "User installation could not be completed."
    failed = call("run_pre_audit", source_path=str(project), output_dir=str(out), convert_pdf=True)
    assert "Conversion PDF échouée" in failed["limitations"][0]

    soffice.fail = None
    done = call("run_pre_audit", source_path=str(project), output_dir=str(out), convert_pdf=True)
    assert done["limitations"] == [] and done["report_urls"]["pdf"].endswith(".pdf")

    dossier = call("build_project_dossier", output_dir=str(out), convert_pdf=True)
    assert dossier["report_urls"]["audit_pdf"].endswith(".pdf")
    assert dossier["report_urls"]["audit_docx"].endswith(".docx")


@pytest.mark.skipif(shutil.which("soffice") is None, reason="LibreOffice absent")
def test_real_conversion_without_a_writable_home(tmp_path: Path, monkeypatch) -> None:
    from docx import Document

    monkeypatch.setenv("HOME", "/nonexistent")
    source = tmp_path / "rapport.docx"
    Document().save(str(source))
    path, error = convert_docx_to_pdf(source, tmp_path)
    assert error is None and path is not None and path.read_bytes().startswith(b"%PDF")
