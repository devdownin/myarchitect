"""Contexte d'un projet analysé : réglages (``myarchitec.yml``), réponses humaines, liens vers la forge.

Il est chargé une fois, puis partagé par tous les livrables d'une même analyse. Ces fichiers viennent du dépôt lu : ils
règlent la présentation et le périmètre, jamais l'exécution d'outils ni un chemin d'écriture.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import json
from pathlib import Path, PurePosixPath
import subprocess
from typing import Any

import yaml

from .answers import ANSWERS_FILENAME, DEFAULT_VALIDITY_DAYS, AnswerBook, merge_books, parse_answers
from .application_story import Story, load_story, outdated
from .architecture_judgment import JUDGMENT_FILENAME, Judgment, load_judgment, stale_refs, without_fixes_of
from .code_notes import CodeNote, current_notes, load_notes, without_dismissed
from .errors import AuditError, ErrorCode
from .evidence_links import CompositeEvidenceLinker, EvidenceLinker, build_linker
from .exclusions import project_excludes
from .models import SourceKind
from .workspace import IsolatedWorkspace, is_git_remote_url, resolve_source

CONFIG_FILENAME = "myarchitec.yml"
PROJECTS_DIR = "projets"
PLACES_FILENAME = "application-map.json"
_MAX_LOGO = 2 * 1024 * 1024
_OVERRIDE_LINKER: ContextVar[EvidenceLinker | CompositeEvidenceLinker | None] = ContextVar("override_linker", default=None)


@dataclass(frozen=True)
class ProjectConfig:
    """Réglages lus dans ``myarchitec.yml``. Une option de la ligne de commande l'emporte toujours."""

    project_name: str | None = None
    application: str | None = None
    profile: str | None = None
    audience: str | None = None
    packs: tuple[str, ...] = ()
    with_specs: bool | None = None
    exclude: tuple[str, ...] = ()
    daa_formats: tuple[str, ...] = ()
    logo: str | None = None
    repository_url: str | None = None
    forge: str | None = None
    answers_validity_days: int = DEFAULT_VALIDITY_DAYS
    reading_depth: str | None = None
    ai: bool | None = None


CONFIG_TEMPLATE = """# Réglages d'Argos Architect pour ce dépôt. Tout est facultatif ; une option de la ligne de commande l'emporte.
version: 1

# project_name: Commandes            # nom affiché dans les documents
# application: facturation           # nom d'application partagé entre plusieurs dépôts (sinon catalog-info.yaml spec.system)
# profile: full                      # full (audit, DAA, DAT, DEX) | docs (DAA, DAT, DEX) | express (synthèse CODIR)
# packs: [auto]                      # référentiels d'audit ; `myarchitec packs` les liste
# audience: full                     # full | executive
# with_specs: false                  # rédiger aussi la spécification (01 à 03)

# Dossiers ou motifs à ignorer, en plus de target/, node_modules/, etc.
# exclude:
#   - legacy/
#   - "*.generated.ts"

# daa_formats: [md, json, docx, html]
# logo: docs/logo.png                # .png ou .jpg, en page de garde des Word

# Preuves cliquables : déduites de `origin` pour github.com, gitlab.com, bitbucket.org et dev.azure.com.
# repository_url: https://git.exemple.fr/equipe/projet
# forge: gitlab                      # github | gitlab | bitbucket | azure

# Budget de lecture du code par un LLM : quick (600 lignes), standard (3 000) ou full (tout le plan).
# reading_depth: standard
# ai: false                          # interdit toute mission IA sur ce dépôt (`analyze --ai`, agent Argos)

# answers_validity_days: 365         # au-delà, une réponse est à reconfirmer
"""
_CHOICES = {"profile": ("auto", "full", "express", "docs"), "audience": ("full", "executive"),
            "forge": ("github", "gitlab", "bitbucket", "azure"), "reading_depth": ("quick", "standard", "full")}
_LISTS = ("packs", "exclude", "daa_formats")


def parse_config(text: str, name: str = CONFIG_FILENAME) -> ProjectConfig:
    """Lit les réglages ; une clé inconnue ou mal typée arrête l'analyse avec un message précis."""

    def fail(message: str) -> AuditError:
        return AuditError(ErrorCode.INVALID_INPUT, f"`{name}` : {message}")

    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        raise fail("YAML invalide" + (f" ligne {mark.line + 1}." if mark else ".")) from exc
    if data is None:
        return ProjectConfig()
    if not isinstance(data, dict):
        raise fail("une liste de clés est attendue.")
    data = {str(k): v for k, v in data.items() if v is not None}
    if data.pop("version", 1) != 1:
        raise fail("seule la `version: 1` est connue.")
    known = set(ProjectConfig.__dataclass_fields__)
    if unknown := sorted(set(data) - known):
        raise fail(f"clé inconnue {', '.join(f'`{u}`' for u in unknown)}. Clés possibles : {', '.join(sorted(known))}.")
    out: dict[str, Any] = {}
    for key, value in data.items():
        if key in _LISTS:
            items = [value] if isinstance(value, str) else value
            if not isinstance(items, list) or not all(isinstance(i, str) and i.strip() for i in items):
                raise fail(f"`{key}` attend une liste de textes.")
            out[key] = tuple(i.strip() for i in items)
        elif key in ("with_specs", "ai"):
            if not isinstance(value, bool):
                raise fail(f"`{key}` attend `true` ou `false`.")
            out[key] = value
        elif key == "answers_validity_days":
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                raise fail("`answers_validity_days` attend un nombre de jours positif.")
            out[key] = value
        else:
            if not isinstance(value, str) or not value.strip():
                raise fail(f"`{key}` attend un texte.")
            if key in _CHOICES and value not in _CHOICES[key]:
                raise fail(f"`{key}` vaut `{value}` ; attendu : {', '.join(_CHOICES[key])}.")
            out[key] = value.strip()
    if out.get("daa_formats"):
        from myarchitec.daa import DAA_FORMATS

        if bad := [f for f in out["daa_formats"] if f not in DAA_FORMATS]:
            raise fail(f"format de DAA inconnu {', '.join(bad)}. Attendu : {', '.join(DAA_FORMATS)}.")
    if logo := out.get("logo"):
        path = PurePosixPath(logo)
        if path.is_absolute() or ".." in path.parts or "\\" in logo or path.suffix.lower() not in (".png", ".jpg", ".jpeg"):
            raise fail("`logo` attend un chemin relatif au dépôt, en .png ou .jpg.")
    return ProjectConfig(**out)


@dataclass
class ProjectContext:
    source: str
    ref: str | None = None
    config: ProjectConfig = field(default_factory=ProjectConfig)
    answers: AnswerBook = field(default_factory=AnswerBook)
    linker: EvidenceLinker | None = None
    logo: bytes | None = None
    # Lectures du code par un LLM (`code-notes.json` du dossier de sortie), et celles que le code a rendues caduques.
    code_notes: list[CodeNote] = field(default_factory=list)
    stale_notes: list[CodeNote] = field(default_factory=list)
    # Récit de l'application, et ses citations dont le code a changé.
    story: Story | None = None
    outdated: set[str] = field(default_factory=set)
    # Choix, compromis et correctifs proposés, et ceux dont le code a changé.
    judgment: Judgment = field(default_factory=Judgment)
    judgment_stale: set[str] = field(default_factory=set)
    # Place du projet dans une application à plusieurs dépôts : ``{"application", "essentiel", "links", "part"}``.
    place: dict[str, Any] = field(default_factory=dict)

    def link_html(self, page: str) -> str:
        return self.linker.html(page) if self.linker else page


_current: ContextVar[ProjectContext | None] = ContextVar("project_context", default=None)


def current_project() -> ProjectContext | None:
    return _current.get()


def _reader(root: Path, base: Path, ref: str | None) -> Any:
    """Lit un fichier du projet, dans l'arbre de travail ou à ``ref``, sans suivre un lien qui en sort."""

    def read(name: str) -> bytes | None:
        for folder in dict.fromkeys((base, root)):
            if ref:
                rel = (folder / name).relative_to(root).as_posix()
                # « ./ » : relatif au dossier analysé, qui peut être un sous-dossier du dépôt.
                got = subprocess.run(["git", "show", f"{ref}:./{rel}"], cwd=root, capture_output=True, timeout=30, check=False)
                if got.returncode == 0:
                    return got.stdout
                continue
            path = folder / name
            if path.is_file() and path.resolve().is_relative_to(root.resolve()):
                return path.read_bytes()
        return None

    return read


def _portfolio_of(folder: Path) -> tuple[Path, str] | None:
    """Dossier commun et nom du projet, pour une sortie rangée dans ``<commun>/projets/<nom>``."""
    folder = folder.expanduser().resolve()
    base = next((p for p in folder.parents if p.name == PROJECTS_DIR), None)
    return (base.parent, folder.relative_to(base).as_posix()) if base else None


def _shared_notes(folder: Path) -> list[CodeNote]:
    """Lectures faites une fois sur l'ensemble des dépôts, ramenées aux chemins de ce projet."""
    where = _portfolio_of(folder)
    if where is None:
        return []
    prefix = where[1] + "/"
    out = []
    for n in load_notes(where[0]):
        kept = [(e, d) for e, d in zip(n.evidence, n.digests, strict=False) if e.startswith(prefix)]
        # Un échange se lit des deux côtés : il reste dans chaque projet, avec les preuves qui s'y trouvent.
        if kept and (n.kind == "exchange" or len(kept) == len(n.evidence)):
            out.append(n.model_copy(update={"evidence": [e.removeprefix(prefix) for e, _d in kept], "digests": [d for _e, d in kept]}))
    return out


def _place(folder: Path) -> dict[str, Any]:
    where = _portfolio_of(folder)
    if where is None or not (path := where[0] / PLACES_FILENAME).is_file():
        return {}
    try:
        return dict(json.loads(path.read_text(encoding="utf-8")).get(where[1]) or {})
    except (OSError, ValueError):
        return {}


def load_project(source: str | Path, *, ref: str | None = None, output_dirs: Sequence[Path] = (),
                 answers_path: str | Path | None = None) -> ProjectContext:
    """Charge réglages, réponses et liens. L'absence de ces fichiers est le cas normal."""
    ctx = ProjectContext(str(source), ref)
    local = None if is_git_remote_url(source) else Path(source).expanduser()
    if local is not None and not local.is_dir():
        return ctx
    if local is not None and not any(local.iterdir()):
        return ctx
    descriptor = resolve_source(source, ref=ref)

    def fill(root: Path, base: Path, at: str | None, *, remote_url: str | None = None) -> None:
        read = _reader(root, base, at)
        if (raw := read(CONFIG_FILENAME)) is not None:
            ctx.config = parse_config(raw.decode("utf-8-sig", "replace"))
        if ctx.config.logo:
            logo = read(ctx.config.logo)
            if logo is None or len(logo) > _MAX_LOGO:
                raise AuditError(ErrorCode.INVALID_INPUT, f"`{CONFIG_FILENAME}` : logo `{ctx.config.logo}` "
                                 + ("introuvable." if logo is None else "de plus de 2 Mo."))
            ctx.logo = logo
        if descriptor.commit:
            ctx.linker = build_linker(root, descriptor.commit, repository_url=ctx.config.repository_url or remote_url, forge=ctx.config.forge,
                                      require_published=remote_url is None, working_tree=remote_url is None and at is None)
        texts: list[tuple[str, str]] = []
        if answers_path is not None:
            chosen = Path(answers_path).expanduser()
            if not chosen.is_file():
                raise AuditError(ErrorCode.INVALID_INPUT, f"Fichier de réponses introuvable : `{chosen}`.")
            texts.append((chosen.name, chosen.read_text(encoding="utf-8-sig", errors="replace")))
        if (raw := read(ANSWERS_FILENAME)) is not None:
            texts.append((ANSWERS_FILENAME, raw.decode("utf-8-sig", "replace")))
        for folder in dict.fromkeys(Path(d).resolve() for d in output_dirs):
            path = folder / ANSWERS_FILENAME
            if path.is_file() and path.resolve() != (base / ANSWERS_FILENAME).resolve():
                texts.append((f"{folder.name}/{ANSWERS_FILENAME}", path.read_text(encoding="utf-8-sig", errors="replace")))
        ctx.answers = merge_books([parse_answers(t, n, validity_days=ctx.config.answers_validity_days) for n, t in texts])
        read_root = _reader(root, root, at)
        notes = next((found for d in output_dirs if (found := load_notes(d))), None) or next((found for d in output_dirs if (found := _shared_notes(Path(d)))), [])
        ctx.code_notes, ctx.stale_notes = current_notes(without_dismissed(notes), read_root)
        ctx.story = next((story for d in output_dirs if (story := load_story(d))), None)
        ctx.outdated = outdated(ctx.story, read_root) if ctx.story else set()
        ctx.judgment = next((load_judgment(d) for d in output_dirs if (Path(d) / JUDGMENT_FILENAME).is_file()), Judgment())
        ctx.judgment = without_fixes_of(ctx.judgment, {n.id for n in notes} - {n.id for n in without_dismissed(notes) if n.review != "rejected"})
        ctx.judgment_stale = stale_refs(ctx.judgment, read_root)
        ctx.place = next((place for d in output_dirs if (place := _place(Path(d)))), {})

    if descriptor.kind == SourceKind.GIT_REMOTE:
        with IsolatedWorkspace(descriptor) as root:
            fill(root, root, None, remote_url=descriptor.location)
    else:
        root = Path(str(descriptor.resolved_root))
        fill(root, local.resolve() if local else root, ref)
    if (override := _OVERRIDE_LINKER.get()) is not None:
        ctx.linker = override
    return ctx


@contextmanager
def use_evidence_linker(linker: EvidenceLinker | CompositeEvidenceLinker | None) -> Iterator[None]:
    """Remplace le générateur de liens de preuves dans le contexte courant (workspace multi-dépôts)."""
    token = _OVERRIDE_LINKER.set(linker)
    try:
        yield
    finally:
        _OVERRIDE_LINKER.reset(token)


@contextmanager
def use_project(source: str | Path, *, ref: str | None = None, output_dirs: Sequence[Path] = (),
                answers_path: str | Path | None = None) -> Iterator[ProjectContext]:
    """Contexte du projet pour la durée du bloc ; celui d'une analyse déjà ouverte sur la même source est repris."""
    active = _current.get()
    if active is not None and (active.source, active.ref) == (str(source), ref) and answers_path is None:
        yield active
        return
    ctx = load_project(source, ref=ref, output_dirs=output_dirs, answers_path=answers_path)
    token = _current.set(ctx)
    excludes = project_excludes.set(ctx.config.exclude)
    try:
        yield ctx
    finally:
        project_excludes.reset(excludes)
        _current.reset(token)


__all__ = ["ANSWERS_FILENAME", "CONFIG_FILENAME", "CONFIG_TEMPLATE", "ProjectConfig", "PLACES_FILENAME", "PROJECTS_DIR", "ProjectContext", "current_project", "load_project", "parse_config",
           "use_evidence_linker", "use_project"]
