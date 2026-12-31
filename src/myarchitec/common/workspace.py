"""Résolution de source (Git ou dossier local) et gestion d'un espace de travail isolé."""

from __future__ import annotations

import base64
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile

from .errors import AuditError, ErrorCode
from .exclusions import compute_directory_fingerprint, ensure_within_root, is_excluded, is_version_source
from .models import SourceDescriptor, SourceKind

REMOTE_URL_PREFIXES = ("https://", "http://", "ssh://", "git://", "file://")
SCP_GIT_RE = re.compile(r"^[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+:.+")
HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
ENV_VAR_NAME_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")


def is_git_remote_url(target: str | Path) -> bool:
    """Détecte une URL Git distante (`https://`, `ssh://`, `git@host:...`, `file://`)."""
    raw = str(target).strip()
    if raw.startswith(REMOTE_URL_PREFIXES):
        return True
    if SCP_GIT_RE.match(raw):
        return True
    return False


def split_source_ref(raw: str) -> tuple[str, str | None]:
    """Découpe ``source@ref`` sans casser ``git@host:org/repo.git`` ni ``ssh://user@host/repo``."""
    text = raw.strip()
    if "@" not in text:
        return text, None
    # Ignore l'éventuel `user@` d'une URL (`ssh://user@host/...`, `https://user@host/...`) ou SCP (`git@host:...`).
    search_from = 0
    if "://" in text:
        scheme_end = text.index("://") + 3
        path_start = text.find("/", scheme_end)
        if path_start == -1:
            return text, None
        search_from = path_start + 1
    elif SCP_GIT_RE.match(text):
        colon_idx = text.find(":")
        search_from = colon_idx + 1 if colon_idx != -1 else 0
    at_idx = text.rfind("@", search_from)
    if at_idx <= search_from:
        return text, None
    location, ref = text[:at_idx].strip(), text[at_idx + 1 :].strip()
    return (location, ref) if location and ref else (text, None)


def _read_git_token(token_env: str | None, url: str) -> str | None:
    if not token_env:
        return None
    name = token_env.strip()
    if not ENV_VAR_NAME_RE.match(name):
        raise AuditError(
            ErrorCode.INVALID_INPUT,
            "`token_env` doit nommer une variable d'environnement (ex. `GITHUB_TOKEN`), jamais un jeton littéral.",
        )
    token = os.environ.get(name, "").strip()
    if not token:
        raise AuditError(
            ErrorCode.REPO_INACCESSIBLE,
            f"Variable d'environnement `{name}` absente ou vide pour accéder au dépôt '{url}'.",
            {"token_env": name, "target": url},
        )
    return token


def _git_http_auth_args(token: str | None, url: str) -> list[str]:
    """Passe le jeton de manière éphémère via en-tête HTTP Basic, jamais écrit dans `.git/config`."""
    if not token or not url.strip().startswith(("https://", "http://")):
        return []
    encoded = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
    return ["-c", f"http.extraHeader=Authorization: Basic {encoded}"]


def _scrub_token(text: str, token: str | None) -> str:
    if not token or not text:
        return text
    encoded = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
    return text.replace(token, "***").replace(encoded, "***")


def _run_git(
    repo_root: Path | None,
    args: list[str],
    timeout_sec: int = 30,
    *,
    extra_config: Sequence[str] = (),
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    return subprocess.run(
        ["git", *extra_config, *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_sec,
        env=env,
        check=False,
    )


def _handle_remove_readonly(func, path: str, exc: BaseException) -> None:
    """Retire l'attribut lecture seule sous Windows avant suppression."""
    try:
        Path(path).chmod(stat.S_IWRITE)
        func(path)
    except OSError:
        raise exc


def _handle_remove_readonly_onerror(func, path: str, exc_info) -> None:
    """Compatibilité Python 3.11 (`shutil.rmtree(..., onerror=...)`)."""
    exc = exc_info[1] if isinstance(exc_info, tuple) and len(exc_info) >= 2 else exc_info
    _handle_remove_readonly(func, path, exc)


def _robust_rmtree(path: Path) -> None:
    if not path.exists():
        return
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_handle_remove_readonly)
    else:
        shutil.rmtree(path, onerror=_handle_remove_readonly_onerror)


def _is_git_repo(path: Path) -> bool:
    proc = _run_git(path, ["rev-parse", "--is-inside-work-tree"])
    return proc.returncode == 0 and proc.stdout.strip().lower() == "true"


def _git_root(path: Path) -> Path | None:
    """Racine du dépôt Git qui suit `path`, ou None s'il n'est pas dans un dépôt.

    Un dossier situé sous un dépôt qui ne le suit pas (ignoré, exclu ou jamais ajouté) rend None : son
    contenu n'est dans aucun commit, il se lit comme un dossier sans Git. Un sous-dossier suivi garde le
    dépôt pour son commit, mais l'analyse reste bornée à lui (``SourceDescriptor.git_root``).
    """
    proc = _run_git(path, ["rev-parse", "--is-inside-work-tree", "--show-toplevel"])
    inside, _, top = proc.stdout.strip().partition("\n")
    if proc.returncode != 0 or inside.strip().lower() != "true" or not top.strip():
        return None
    root = Path(top.strip()).resolve()
    if root != path:
        tracked = _run_git(path, ["ls-files", "--", "."])
        if tracked.returncode == 0 and not tracked.stdout.strip():
            return None
    return root


def _submodules(git_root: Path) -> list[str]:
    """Chemins des sous-modules. `git submodule` lance plusieurs processus : évité quand rien n'en déclare."""
    if not (git_root / ".gitmodules").exists() and not _run_git(git_root, ["ls-files", "--", ".gitmodules"]).stdout.strip():
        return []
    proc = _run_git(git_root, ["submodule", "status"])
    if proc.returncode != 0:
        return []
    return [parts[1] for parts in (line.split() for line in proc.stdout.splitlines()) if len(parts) >= 2]


_RESOLVED: ContextVar[dict[tuple[str, str, str | None], SourceDescriptor] | None] = ContextVar("resolved_sources", default=None)


@contextmanager
def resolve_sources_once() -> Iterator[None]:
    """Dans ce bloc, un dépôt local n'est résolu qu'une fois : tous les documents décrivent le même commit.

    Une analyse complète résout la même source plusieurs dizaines de fois, à quatre processus `git` par
    appel. Les dossiers sans Git ne sont pas retenus : leur empreinte dépend des exclusions demandées.
    """
    if _RESOLVED.get() is not None:
        yield
        return
    token = _RESOLVED.set({})
    try:
        yield
    finally:
        _RESOLVED.reset(token)


def _resolve_remote_git(url: str, ref: str | None, *, token_env: str | None = None) -> SourceDescriptor:
    token = _read_git_token(token_env, url)
    auth_args = _git_http_auth_args(token, url)
    try:
        proc = _run_git(None, ["ls-remote", url], timeout_sec=30, extra_config=auth_args)
    except subprocess.TimeoutExpired as exc:
        raise AuditError(
            ErrorCode.REPO_INACCESSIBLE,
            f"Timeout lors de l'accès au dépôt distant '{url}'.",
            {"target": url},
        ) from exc

    if proc.returncode != 0:
        raise AuditError(
            ErrorCode.REPO_INACCESSIBLE,
            f"Impossible d'accéder au dépôt Git distant '{url}': {_scrub_token(proc.stderr.strip(), token)}",
            {"target": url},
        )

    refs_map: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        parts = line.strip().split("\t")
        if len(parts) == 2:
            sha, ref_name = parts
            refs_map[ref_name] = sha

    if not refs_map:
        raise AuditError(
            ErrorCode.REPO_INACCESSIBLE,
            f"Le dépôt Git distant '{url}' est vide ou inaccessible.",
            {"target": url},
        )

    branch_name: str | None = None
    tag_name: str | None = None
    commit_sha: str | None = None

    if ref is None:
        commit_sha = refs_map.get("HEAD") or next(iter(refs_map.values()))
        for rname, sha in refs_map.items():
            if rname.startswith("refs/heads/") and sha == commit_sha:
                branch_name = rname.removeprefix("refs/heads/")
                break
    else:
        if f"refs/heads/{ref}" in refs_map:
            commit_sha = refs_map[f"refs/heads/{ref}"]
            branch_name = ref
        elif f"refs/tags/{ref}^{{}}" in refs_map:
            commit_sha = refs_map[f"refs/tags/{ref}^{{}}"]
            tag_name = ref
        elif f"refs/tags/{ref}" in refs_map:
            commit_sha = refs_map[f"refs/tags/{ref}"]
            tag_name = ref
        elif ref in refs_map:
            commit_sha = refs_map[ref]
        elif HEX_SHA_RE.match(ref):
            commit_sha = ref
        else:
            raise AuditError(
                ErrorCode.COMMIT_NOT_FOUND,
                f"Référence Git '{ref}' introuvable sur le dépôt distant '{url}'.",
                {"ref": ref, "target": url},
            )

    return SourceDescriptor(
        kind=SourceKind.GIT_REMOTE,
        location=url,
        resolved_root=None,
        branch=branch_name,
        tag=tag_name,
        commit=commit_sha,
    )


def resolve_source(
    target: str | Path,
    ref: str | None = None,
    extra_excludes: Sequence[str] = (),
    *,
    token_env: str | None = None,
) -> SourceDescriptor:
    """Résout un dépôt Git (local ou distant) ou un dossier local sans Git avec preuve d'empreinte."""
    if is_git_remote_url(target):
        return _resolve_remote_git(str(target).strip(), ref=ref, token_env=token_env)

    source_path = Path(target).expanduser()
    if not source_path.exists() or not source_path.is_dir():
        raise AuditError(
            ErrorCode.REPO_INACCESSIBLE,
            f"La source '{target}' est inaccessible ou n'est pas un dossier.",
            {"target": str(target)},
        )

    resolved_root = source_path.resolve()
    if not any(resolved_root.iterdir()):
        raise AuditError(
            ErrorCode.REPO_INACCESSIBLE,
            f"Le dossier source '{resolved_root}' est vide.",
            {"resolved_root": str(resolved_root)},
        )

    memo = _RESOLVED.get()
    memo_key = (str(target), str(resolved_root), ref)
    if memo is not None and memo_key in memo:
        return memo[memo_key].model_copy(deep=True)

    git_root = _git_root(resolved_root)
    if git_root is not None:
        target_ref = ref or "HEAD"
        commit_proc = _run_git(git_root, ["rev-parse", "--verify", f"{target_ref}^{{commit}}"])
        if commit_proc.returncode != 0:
            raise AuditError(
                ErrorCode.COMMIT_NOT_FOUND,
                f"Référence Git '{target_ref}' introuvable dans '{git_root}'.",
                {"ref": target_ref, "stderr": commit_proc.stderr.strip()},
            )
        commit_sha = commit_proc.stdout.strip()

        branch_name: str | None = None
        if ref is None:
            branch_proc = _run_git(git_root, ["symbolic-ref", "--short", "HEAD"])
            if branch_proc.returncode == 0:
                branch_name = branch_proc.stdout.strip()
        else:
            branch_check = _run_git(git_root, ["show-ref", "--verify", f"refs/heads/{ref}"])
            if branch_check.returncode == 0:
                branch_name = ref

        tag_name: str | None = None
        if ref is not None:
            tag_check = _run_git(git_root, ["show-ref", "--verify", f"refs/tags/{ref}"])
            if tag_check.returncode == 0:
                tag_name = ref

        # Le dossier demandé reste celui qu'on analyse ; la racine du dépôt ne sert qu'à git. La remplacer
        # par la racine faisait d'un audit de `services/billing` celui du monorepo entier.
        descriptor = SourceDescriptor(
            kind=SourceKind.GIT_LOCAL,
            location=str(target),
            resolved_root=str(resolved_root),
            git_root=str(git_root) if git_root != resolved_root else None,
            branch=branch_name,
            tag=tag_name,
            commit=commit_sha,
            submodules=_submodules(git_root),
        )
        if memo is not None:
            memo[memo_key] = descriptor.model_copy(deep=True)
        return descriptor

    if ref is not None:
        raise AuditError(
            ErrorCode.COMMIT_NOT_FOUND,
            f"Référence '{ref}' demandée mais '{resolved_root}' n'est pas un dépôt Git.",
            {"ref": ref, "resolved_root": str(resolved_root)},
        )

    fingerprint = compute_directory_fingerprint(resolved_root, extra_excludes=extra_excludes)
    return SourceDescriptor(
        kind=SourceKind.LOCAL_DIR,
        location=str(target),
        resolved_root=str(resolved_root),
        directory_sha256=fingerprint,
    )


_GENERIC_CHECKOUT_DIRS = {"repo", "src", "code", "workspace", "checkout"}


def _repo_name_from_url(url: str) -> str:
    cleaned = url.strip().rstrip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]
    tail = cleaned.rsplit("/", 1)[-1].rsplit(":", 1)[-1].strip()
    return tail


def infer_project_name(source: SourceDescriptor, *, fallback: str = "project") -> str:
    """Infère un nom de projet cohérent depuis un SourceDescriptor (sans retomber sur `src` ou `repo`)."""
    if source.kind == SourceKind.GIT_REMOTE:
        name = _repo_name_from_url(source.location)
        if name:
            return name
    if source.resolved_root:
        root_path = Path(source.resolved_root)
        dir_name = root_path.name.strip()
        if dir_name.endswith("-audit-src") or dir_name.startswith(("tmp", "myarchitec-")):  # copie de travail : son nom n'est pas celui du projet
            dir_name = _repo_name_from_url(source.location) or dir_name
        if dir_name.lower() in _GENERIC_CHECKOUT_DIRS and source.kind == SourceKind.GIT_LOCAL:
            proc = _run_git(root_path, ["config", "--get", "remote.origin.url"], timeout_sec=5)
            if proc.returncode == 0 and proc.stdout.strip():
                remote_name = _repo_name_from_url(proc.stdout.strip())
                if remote_name:
                    return remote_name
        if dir_name:
            return dir_name
    loc_name = _repo_name_from_url(source.location) if source.location else ""
    return loc_name or fallback


class IsolatedWorkspace:
    """Context manager fournissant une copie de travail isolée hors du dépôt audité."""

    def __init__(
        self,
        source: SourceDescriptor,
        extra_excludes: Sequence[str] = (),
        *,
        token_env: str | None = None,
    ) -> None:
        self.source = source
        self.extra_excludes = tuple(extra_excludes)
        self.token_env = token_env
        self._temp_parent: Path | None = None
        self.workdir: Path | None = None
        self._used_worktree = False

    def __enter__(self) -> Path:
        self._temp_parent = Path(tempfile.mkdtemp(prefix="myarchitec-work-")).resolve()
        target_dir = self._temp_parent / "src"

        if self.source.kind == SourceKind.GIT_REMOTE:
            token = _read_git_token(self.token_env, self.source.location)
            auth_args = _git_http_auth_args(token, self.source.location)
            target_dir.mkdir(parents=True, exist_ok=True)
            _run_git(target_dir, ["init"], timeout_sec=30)
            _run_git(target_dir, ["remote", "add", "origin", self.source.location], timeout_sec=30)
            fetch_ref = self.source.branch or self.source.tag or self.source.commit or "HEAD"
            proc = _run_git(
                target_dir,
                ["fetch", "--depth", "1", "origin", fetch_ref],
                timeout_sec=120,
                extra_config=auth_args,
            )
            if proc.returncode != 0 and self.source.commit:
                proc = _run_git(target_dir, ["fetch", "origin"], timeout_sec=120, extra_config=auth_args)
            if proc.returncode != 0:
                raise AuditError(
                    ErrorCode.REPO_INACCESSIBLE,
                    f"Échec du fetch distant '{self.source.location}': {_scrub_token(proc.stderr.strip(), token)}",
                )
            checkout_target = self.source.commit or "FETCH_HEAD"
            chk = _run_git(target_dir, ["checkout", "--detach", checkout_target], timeout_sec=30)
            if chk.returncode != 0:
                chk = _run_git(target_dir, ["checkout", "--detach", "FETCH_HEAD"], timeout_sec=30)
            if chk.returncode != 0:
                raise AuditError(
                    ErrorCode.COMMIT_NOT_FOUND,
                    f"Impossible de checkout '{checkout_target}' depuis '{self.source.location}'.",
                )
            self.workdir = target_dir
            return target_dir

        if not self.source.resolved_root:
            raise AuditError(
                ErrorCode.REPO_INACCESSIBLE,
                "SourceDescriptor.resolved_root est manquant pour créer le workspace isolé.",
            )
        source_root = Path(self.source.resolved_root).resolve()
        repo_root = Path(self.source.git_root).resolve() if self.source.git_root else source_root

        if self.source.kind == SourceKind.GIT_LOCAL and self.source.commit:
            proc = _run_git(
                repo_root,
                ["worktree", "add", "--detach", str(target_dir), self.source.commit],
            )
            if proc.returncode == 0:
                self._used_worktree = True
                self.workdir = target_dir
                # Le worktree porte tout le dépôt : on rend le sous-dossier demandé, au commit demandé.
                return target_dir / source_root.relative_to(repo_root)

        self._copy_filtered(source_root, target_dir)
        self.workdir = target_dir
        return target_dir

    def _copy_filtered(self, src_root: Path, dst_root: Path) -> None:
        def _ignore(dirpath: str, names: list[str]) -> list[str]:
            current = Path(dirpath)
            rel_dir = current.relative_to(src_root)
            ignored: list[str] = []
            for name in names:
                candidate = current / name
                if candidate.is_symlink():
                    try:
                        ensure_within_root(src_root, candidate)
                    except (AuditError, OSError, RuntimeError):  # RuntimeError : boucle de liens
                        ignored.append(name)
                        continue
                    if not candidate.exists():  # lien cassé : rien à copier
                        ignored.append(name)
                        continue
                rel_posix = (rel_dir / name).as_posix()
                check_path = f"{rel_posix}/" if candidate.is_dir() else rel_posix
                if is_excluded(check_path, self.extra_excludes) and not (candidate.is_file() and is_version_source(rel_posix, self.extra_excludes)):
                    ignored.append(name)
            return ignored

        shutil.copytree(src_root, dst_root, ignore=_ignore, symlinks=False)

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        try:
            if self._used_worktree and self.workdir and self.source.resolved_root:
                source_root = Path(self.source.git_root or self.source.resolved_root)
                _run_git(source_root, ["worktree", "remove", "--force", str(self.workdir)])
                _run_git(source_root, ["worktree", "prune"])
        finally:
            if self._temp_parent is not None:
                _robust_rmtree(self._temp_parent)
            self.workdir = None
            self._temp_parent = None
            self._used_worktree = False


def prepare_output_dir(
    output_dir: Path,
    source_root: Path | None = None,
    *,
    create_evidence: bool = True,
    create_work: bool = True,
) -> Path:
    """Crée l'arborescence `./audit-output/` et protège `.git/info/exclude` si interne au repo."""
    resolved_out = output_dir.expanduser().resolve()
    resolved_out.mkdir(parents=True, exist_ok=True)
    if create_evidence:
        (resolved_out / "evidence").mkdir(parents=True, exist_ok=True)
    if create_work:
        (resolved_out / "work").mkdir(parents=True, exist_ok=True)

    if source_root is not None:
        resolved_src = source_root.resolve()
        try:
            rel_out = resolved_out.relative_to(resolved_src)
        except ValueError:
            rel_out = None

        if rel_out is not None and _is_git_repo(resolved_src):
            exclude_file = resolved_src / ".git" / "info" / "exclude"
            if exclude_file.parent.exists():
                entry = f"/{rel_out.as_posix().rstrip('/')}/"
                existing = (
                    exclude_file.read_text(encoding="utf-8") if exclude_file.exists() else ""
                )
                lines = [ln.strip() for ln in existing.splitlines()]
                if entry not in lines:
                    prefix = "" if not existing or existing.endswith("\n") else "\n"
                    with exclude_file.open("a", encoding="utf-8") as fh:
                        fh.write(f"{prefix}{entry}\n")

    return resolved_out
