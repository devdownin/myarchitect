"""Tests des exclusions, protection path traversal et isolation de workspace."""

from __future__ import annotations

from pathlib import Path
import stat
import subprocess

import pytest

from myarchitec.common import workspace as workspace_mod
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.exclusions import (
    compute_directory_fingerprint,
    ensure_within_root,
    is_excluded,
    iter_audit_files,
)
from myarchitec.common.models import SourceKind
from myarchitec.common.paths import resolve_project_root
from myarchitec.common.workspace import (
    IsolatedWorkspace,
    _robust_rmtree,
    prepare_output_dir,
    resolve_source,
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout.strip()


def test_exclusions_and_path_traversal(tmp_path: Path) -> None:
    assert is_excluded(".git/config") is True
    assert is_excluded("frontend/node_modules/pkg/index.js") is True
    assert is_excluded("service/target/classes/App.class") is True
    assert is_excluded("dotnet/bin/Debug/App.dll") is True
    assert is_excluded("dotnet/obj/project.assets.json") is True
    assert is_excluded("Models/User.generated.cs") is True
    assert is_excluded("libs/app.jar") is True
    assert is_excluded("src/main/java/App.java") is False
    assert is_excluded("docs/legacy/old.md", extra_excludes=["docs/legacy/"]) is True

    root = tmp_path / "repo"
    root.mkdir()
    inside = root / "src" / "Main.java"
    inside.parent.mkdir(parents=True)
    inside.write_text("class Main {}", encoding="utf-8")

    assert ensure_within_root(root, inside) == inside.resolve()
    with pytest.raises(AuditError) as exc_info:
        ensure_within_root(root, tmp_path / "outside.txt")
    assert exc_info.value.code == ErrorCode.PATH_OUTSIDE_SCOPE


def test_directory_fingerprint_is_deterministic_and_sensitive_to_changes(tmp_path: Path) -> None:
    folder = tmp_path / "plain_dir"
    (folder / "src").mkdir(parents=True)
    (folder / "node_modules").mkdir()
    (folder / "src" / "App.java").write_text("class App {}", encoding="utf-8")
    (folder / "node_modules" / "ignored.js").write_text("console.log(1);", encoding="utf-8")

    files = [p.relative_to(folder).as_posix() for p in iter_audit_files(folder)]
    assert files == ["src/App.java"]

    fp1 = compute_directory_fingerprint(folder)
    fp2 = compute_directory_fingerprint(folder)
    assert fp1 == fp2

    # Modifier un fichier exclu ne change pas l'empreinte
    (folder / "node_modules" / "ignored.js").write_text("console.log(2);", encoding="utf-8")
    assert compute_directory_fingerprint(folder) == fp1

    # Modifier un fichier inclus change l'empreinte
    (folder / "src" / "App.java").write_text("class App { int x; }", encoding="utf-8")
    assert compute_directory_fingerprint(folder) != fp1


def test_resolve_source_and_isolated_workspace_git_repo(tmp_path: Path) -> None:
    repo = tmp_path / "sample-git"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.name", "Tester")
    _git(repo, "config", "user.email", "tester@example.com")

    src_file = repo / "src" / "Main.java"
    src_file.parent.mkdir()
    src_file.write_text("public class Main {}\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")
    commit_sha = _git(repo, "rev-parse", "HEAD")

    descriptor = resolve_source(repo)
    assert descriptor.kind == SourceKind.GIT_LOCAL
    assert descriptor.commit == commit_sha

    with pytest.raises(AuditError) as missing_ref:
        resolve_source(repo, ref="nonexistent-branch-123")
    assert missing_ref.value.code == ErrorCode.COMMIT_NOT_FOUND

    with IsolatedWorkspace(descriptor) as workdir:
        assert workdir.exists()
        assert (workdir / "src" / "Main.java").exists()
        # Simuler un outil qui écrit un artefact dans la copie isolée
        (workdir / "build_artifact.tmp").write_text("temp", encoding="utf-8")

    # Le workspace temporaire est nettoyé et le repo source est intact
    assert not workdir.exists()
    assert not (repo / "build_artifact.tmp").exists()
    assert _git(repo, "status", "--porcelain") == ""

    # prepare_output_dir ajoute le dossier interne à .git/info/exclude sans créer .gitignore
    out = prepare_output_dir(repo / "audit-output", source_root=repo)
    assert (out / "evidence").is_dir()
    assert (out / "work").is_dir()
    exclude_text = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert "/audit-output/" in exclude_text
    assert not (repo / ".gitignore").exists()


def test_resolve_source_and_workspace_plain_directory_and_errors(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist"
    with pytest.raises(AuditError) as exc_missing:
        resolve_source(missing)
    assert exc_missing.value.code == ErrorCode.REPO_INACCESSIBLE

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    with pytest.raises(AuditError) as exc_empty:
        resolve_source(empty_dir)
    assert exc_empty.value.code == ErrorCode.REPO_INACCESSIBLE

    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "Program.cs").write_text("Console.WriteLine();", encoding="utf-8")
    (plain / "bin").mkdir()
    (plain / "bin" / "app.dll").write_bytes(b"\x00\x01")

    descriptor = resolve_source(plain)
    assert descriptor.kind == SourceKind.LOCAL_DIR
    assert descriptor.directory_sha256 is not None

    with IsolatedWorkspace(descriptor) as workdir:
        assert (workdir / "Program.cs").exists()
        assert not (workdir / "bin").exists()
        (workdir / "Program.cs").write_text("modified in isolated copy", encoding="utf-8")

    assert (plain / "Program.cs").read_text(encoding="utf-8") == "Console.WriteLine();"


def test_robust_rmtree_python311_and_312_compatibility(tmp_path: Path, monkeypatch) -> None:
    d311 = tmp_path / "ro-311"
    d311.mkdir()
    ro_file_311 = d311 / "readonly.txt"
    ro_file_311.write_text("locked", encoding="utf-8")
    ro_file_311.chmod(stat.S_IREAD)

    monkeypatch.setattr(workspace_mod.sys, "version_info", (3, 11, 9))
    _robust_rmtree(d311)
    assert not d311.exists()

    d312 = tmp_path / "ro-312"
    d312.mkdir()
    ro_file_312 = d312 / "readonly.txt"
    ro_file_312.write_text("locked", encoding="utf-8")
    ro_file_312.chmod(stat.S_IREAD)

    monkeypatch.setattr(workspace_mod.sys, "version_info", (3, 12, 0))
    _robust_rmtree(d312)
    assert not d312.exists()

    custom_home = tmp_path / "custom-home"
    (custom_home / "skills").mkdir(parents=True)
    monkeypatch.setenv("MYARCHITEC_HOME", str(custom_home))
    assert resolve_project_root("/nonexistent/site-packages/myarchitec/cli.py", 1) == custom_home.resolve()
