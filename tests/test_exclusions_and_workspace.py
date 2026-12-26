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
    _handle_remove_readonly_onerror,
    _robust_rmtree,
    prepare_output_dir,
    resolve_source,
    resolve_sources_once,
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
    import os

    # 1) Suppression réelle d'un fichier lecture seule avec l'interpréteur courant
    d_real = tmp_path / "ro-real"
    d_real.mkdir()
    ro_real = d_real / "readonly.txt"
    ro_real.write_text("locked", encoding="utf-8")
    ro_real.chmod(stat.S_IREAD)
    _robust_rmtree(d_real)
    assert not d_real.exists()

    # 2) Vérification directe du handler Python 3.11 (`onerror` avec triplet exc_info)
    d_handler = tmp_path / "ro-handler"
    d_handler.mkdir()
    ro_handler = d_handler / "readonly.txt"
    ro_handler.write_text("locked", encoding="utf-8")
    ro_handler.chmod(stat.S_IREAD)
    err = PermissionError("locked")
    _handle_remove_readonly_onerror(os.unlink, str(ro_handler), (PermissionError, err, None))
    assert not ro_handler.exists()

    # 3) Spy sur shutil.rmtree vérifiant le routage `onerror` (3.11) vs `onexc` (3.12+)
    recorded_kwargs: list[dict[str, object]] = []
    target_spy = tmp_path / "spy-dir"
    target_spy.mkdir()

    def fake_rmtree(path: Path, **kwargs: object) -> None:
        recorded_kwargs.append(kwargs)

    monkeypatch.setattr(workspace_mod.shutil, "rmtree", fake_rmtree)
    monkeypatch.setattr(workspace_mod.sys, "version_info", (3, 11, 9))
    _robust_rmtree(target_spy)
    assert "onerror" in recorded_kwargs[-1] and "onexc" not in recorded_kwargs[-1]

    monkeypatch.setattr(workspace_mod.sys, "version_info", (3, 12, 0))
    _robust_rmtree(target_spy)
    assert "onexc" in recorded_kwargs[-1] and "onerror" not in recorded_kwargs[-1]

    # 4) Résolution portable des ressources via MYARCHITEC_HOME
    custom_home = tmp_path / "custom-home"
    (custom_home / "skills").mkdir(parents=True)
    monkeypatch.setenv("MYARCHITEC_HOME", str(custom_home))
    assert resolve_project_root("/nonexistent/site-packages/myarchitec/cli.py", 1) == custom_home.resolve()


def test_resolve_source_untracked_subdirectory_is_a_plain_directory(tmp_path: Path) -> None:
    """Un dossier non suivi dans un clone est analysé seul, pas comme le clone englobant."""
    repo = tmp_path / "host-clone"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.name", "Tester")
    _git(repo, "config", "user.email", "tester@example.com")
    (repo / "tool.py").write_text("print('host')\n", encoding="utf-8")
    (repo / "tracked-sub").mkdir()
    (repo / "tracked-sub" / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")

    dropped = repo / "business" / "svc"
    dropped.mkdir(parents=True)
    (dropped / "Main.java").write_text("class Main {}\n", encoding="utf-8")
    (repo / ".git" / "info" / "exclude").write_text("/business/\n", encoding="utf-8")

    descriptor = resolve_source(repo / "business")
    assert descriptor.kind == SourceKind.LOCAL_DIR
    assert Path(descriptor.resolved_root) == (repo / "business").resolve()
    assert descriptor.directory_sha256

    # Un sous-dossier suivi garde le commit du dépôt, mais l'analyse reste bornée à lui.
    tracked = resolve_source(repo / "tracked-sub")
    assert tracked.kind == SourceKind.GIT_LOCAL
    assert Path(tracked.resolved_root) == (repo / "tracked-sub").resolve()
    assert Path(tracked.git_root) == repo.resolve()


def _depot(root: Path) -> str:
    root.mkdir(parents=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.org")
    _git(root, "config", "user.name", "T")
    (root / "src").mkdir()
    (root / "src" / "a.py").write_text("a = 1\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    return _git(root, "rev-parse", "HEAD")


def test_racine_git_selon_le_dossier_vise(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    head = _depot(repo)
    (repo / "clones").mkdir()
    (repo / "clones" / "b.py").write_text("b = 1\n", encoding="utf-8")

    for target, git_root in ((repo, None), (repo / "src", str(repo.resolve()))):
        source = resolve_source(target)
        assert (source.kind, source.resolved_root, source.git_root, source.commit, source.branch) == (
            SourceKind.GIT_LOCAL, str(target.resolve()), git_root, head, "main")
    assert resolve_source(repo / "clones").kind == SourceKind.LOCAL_DIR  # non suivi : pas le dépôt englobant
    assert resolve_source(repo / ".git").kind == SourceKind.LOCAL_DIR


def test_sous_modules_lus_meme_si_gitmodules_est_efface(tmp_path: Path) -> None:
    _depot(tmp_path / "lib")
    repo = tmp_path / "repo"
    _depot(repo)
    assert resolve_source(repo).submodules == []
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(tmp_path / "lib"), "vendor/lib")
    _git(repo, "commit", "-q", "-m", "lib")
    assert resolve_source(repo).submodules == ["vendor/lib"]
    (repo / ".gitmodules").unlink()
    assert resolve_source(repo).submodules == ["vendor/lib"]


def test_un_depot_n_est_resolu_qu_une_fois_par_analyse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    first = _depot(repo)
    calls: list[list[str]] = []
    run_git = workspace_mod._run_git
    monkeypatch.setattr(workspace_mod, "_run_git", lambda root, args, **kw: (calls.append(args), run_git(root, args, **kw))[1])

    with resolve_sources_once():
        source = resolve_source(repo)
        source.submodules.append("modifié par l'appelant")
        spawned = len(calls)
        _git(repo, "commit", "-q", "--allow-empty", "-m", "pendant l'analyse")
        with resolve_sources_once():
            again = resolve_source(repo)
        assert (again.commit, again.submodules, len(calls)) == (first, [], spawned)
        assert resolve_source(repo, ref="main").commit != first  # une autre référence est une autre question
    assert resolve_source(repo).commit != first  # hors analyse, toujours l'état du moment


def test_un_sous_dossier_suivi_est_audite_seul_au_commit_demande(tmp_path: Path) -> None:
    """Un audit demandé sur `services/billing` d'un monorepo ne lit ni ne copie le reste du dépôt."""
    from myarchitec.common.evidence_links import build_linker
    from myarchitec.common.workspace import IsolatedWorkspace
    from myarchitec.repo_mcp.commit_impact import analyze_commit_impact

    repo = tmp_path / "mono"
    head = _depot(repo)
    billing = repo / "services" / "billing" / "src"
    billing.mkdir(parents=True)
    (billing / "Invoice.java").write_text(
        "package bill;\npublic class Invoice {\n  public int total() { return 1; }\n}\n", encoding="utf-8")
    (billing / "Caller.java").write_text(
        "package bill;\npublic class Caller {\n  int run(Invoice i) { return i.total(); }\n}\n", encoding="utf-8")
    (repo / "services" / "orders").mkdir()
    (repo / "services" / "orders" / "Order.java").write_text("class Order {}\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "services")
    first = _git(repo, "rev-parse", "HEAD")
    (billing / "Invoice.java").write_text(
        "package bill;\npublic class Invoice {\n  public int total() { return 2; }\n}\n", encoding="utf-8")
    (repo / "services" / "orders" / "Order.java").write_text("class Order { int x; }\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "change")
    assert head != first

    target = repo / "services" / "billing"
    source = resolve_source(target, ref=first)
    assert (source.resolved_root, source.git_root, source.commit) == (str(target.resolve()), str(repo.resolve()), first)

    with IsolatedWorkspace(source) as work:
        files = sorted(p.relative_to(work).as_posix() for p in Path(work).rglob("*") if p.is_file())
        assert files == ["src/Caller.java", "src/Invoice.java"]  # ni orders, ni src/a.py de la racine
        assert "return 1" in (Path(work) / "src" / "Invoice.java").read_text(encoding="utf-8")  # au commit demandé

    impact = analyze_commit_impact(target)
    assert [c["path"] for c in impact["changed_files"]] == ["src/Invoice.java"]  # orders a changé aussi : hors du dossier
    assert any("Invoice#total" in str(s) for s in impact["changed_symbols"])

    _git(repo, "remote", "add", "origin", "https://github.com/acme/mono.git")
    linker = build_linker(target, first, require_published=False)
    assert linker is not None
    assert linker.url("src/Invoice.java:3") == f"https://github.com/acme/mono/blob/{first}/services/billing/src/Invoice.java#L3"
    assert linker.url("services/orders/Order.java") is None
