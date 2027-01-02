"""Jugement d'architecture (``architecture-judgment.json``) : choix à trancher, compromis et correctifs proposés.

Un modèle propose, l'outil vérifie ce qui se vérifie, une personne tranche. Un choix dit toujours ce qu'il coûte de ne
rien faire. Un correctif est un patch que l'outil a construit lui-même à partir de textes retrouvés dans le code, et
qui s'applique ; il n'est jamais appliqué, ni son test lancé.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Collection, Sequence
from datetime import date
import difflib
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, ValidationInfo, field_validator
import yaml

from .code_notes import QUALITIES, Reader, passages
from .errors import AuditError, ErrorCode
from .redaction import MASK_RE, contains_unredacted_secret, redact_text
from .workspace import _run_git

JUDGMENT_FILENAME = "architecture-judgment.json"
PATCHES_DIR = "correctifs"
MAX_CHOICES = 4
_RETRY = "retry:"
MAX_TRADEOFFS = 6
MAX_FILES = 5
MAX_CHANGED = 120
EFFORT_FR = {"small": "faible", "medium": "moyen", "large": "élevé"}


class _Text(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("*", mode="before")
    @classmethod
    def _one_line(cls, value: Any, info: ValidationInfo) -> Any:
        # Une phrase finit dans une cellule de tableau. Un patch se garde à l'octet près : Git refuse celui à qui il manque sa dernière fin de ligne.
        return " ".join(value.split()) if isinstance(value, str) and info.field_name != "patch" else value


class Option(_Text):
    name: str = Field(min_length=4, max_length=120)
    change: str = Field(min_length=30, max_length=700)
    gains: str = Field(min_length=15, max_length=500)
    costs: str = Field(min_length=15, max_length=500)
    effort: Literal["small", "medium", "large"]


class Verdict(_Text):
    """Décision d'une personne : ``option`` compte à partir de 1, 0 quand elle écarte la proposition."""

    option: int = Field(ge=0)
    by: str = Field(min_length=1, max_length=80)
    on: str
    reason: str = Field(default="", max_length=600)


class Choice(_Text):
    id: str = ""
    title: str = Field(min_length=8, max_length=140)
    problem: str = Field(min_length=40, max_length=900)
    if_nothing: str = Field(min_length=20, max_length=500)
    addresses: list[str] = Field(min_length=1, max_length=20)
    options: list[Option] = Field(min_length=2, max_length=4)
    recommended: int = Field(ge=1)
    why: str = Field(min_length=40, max_length=700)
    evidence: list[str] = Field(min_length=1, max_length=8)
    digests: list[str] = Field(default_factory=list)
    since: str = ""  # premier commit connu des lignes citées
    author: str = ""
    verdict: Verdict | None = None


class Tradeoff(_Text):
    decision: str = Field(min_length=8, max_length=160)
    favors: list[str] = Field(min_length=1, max_length=3)
    hurts: list[str] = Field(min_length=1, max_length=3)
    why: str = Field(min_length=40, max_length=600)
    evidence: list[str] = Field(min_length=1, max_length=8)
    digests: list[str] = Field(default_factory=list)
    since: str = ""  # premier commit connu des lignes citées


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=300)
    old: str = Field(min_length=1, max_length=8000)
    new: str = Field(max_length=8000)


class ProofTest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=300)
    code: str = Field(min_length=40, max_length=8000)
    proves: str = Field(min_length=20, max_length=500)


class Fix(_Text):
    id: str = Field(min_length=3, max_length=60, description="Risque ou constat corrigé.")
    title: str = ""
    summary: str = Field(min_length=30, max_length=600)
    effects: str = Field(min_length=15, max_length=600)
    edits: list[Edit] = Field(min_length=1, max_length=12)
    test: ProofTest | None = None
    no_test: str = Field(default="", max_length=300)
    # Écrits par l'outil.
    files: dict[str, str] = Field(default_factory=dict)
    patch: str = ""
    author: str = ""
    verdict: Verdict | None = None


class Judgment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    basis: str = ""
    choices: list[Choice] = Field(default_factory=list)
    tradeoffs: list[Tradeoff] = Field(default_factory=list)
    fixes: list[Fix] = Field(default_factory=list)


# --- Fichier ---------------------------------------------------------------------------------------
def load_judgment(folder: str | Path) -> Judgment:
    path = Path(folder) / JUDGMENT_FILENAME
    if not path.is_file():
        return Judgment()
    try:
        return Judgment.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        raise AuditError(ErrorCode.INVALID_INPUT, f"`{JUDGMENT_FILENAME}` est illisible : corriger ou supprimer le fichier.") from exc


def save_judgment(folder: str | Path, judgment: Judgment) -> None:
    path = Path(folder) / JUDGMENT_FILENAME
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(judgment.model_dump(mode="json", exclude_defaults=True), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def _reasons(exc: Exception) -> str:
    return " ; ".join(f"{'.'.join(map(str, e['loc']))} : {e['msg']}" for e in exc.errors()[:4]) if isinstance(exc, ValidationError) else str(exc)


def _given(raw: Any, own: Sequence[str]) -> dict[str, Any]:
    """Refuse ce que seul l'outil ou une personne écrit : un modèle ne se déclare ni vérifié ni approuvé."""
    if not isinstance(raw, dict):
        raise ValueError("un objet est attendu")
    if mine := sorted(set(raw) & set(own)):
        raise ValueError(f"rempli par l'outil ou par une personne : {', '.join(mine)}")
    if leak := contains_unredacted_secret(json.dumps(raw, ensure_ascii=False)):
        raise ValueError(f"secret en clair ({', '.join(leak)}) : le décrire sans le citer")
    return raw


# --- Choix et compromis ----------------------------------------------------------------------------
def choices_basis(parts: Sequence[str]) -> str:
    return hashlib.sha256("\n".join(sorted(parts)).encode()).hexdigest()[:16]


def was_judged(judgment: Judgment, basis: str) -> bool:
    """Vrai si ces mêmes problèmes ont déjà reçu un avis : le redemander paierait la même réponse."""
    return judgment.basis == basis


def record_choices(folder: str | Path, choices: Sequence[Any], tradeoffs: Sequence[Any], read: Reader, *, known: Collection[str], basis: str, author: str = "",
                   nothing: str = "", since: Callable[[Sequence[str]], str] = lambda _refs: "") -> dict[str, Any]:
    """Remplace les propositions en attente. Ce qu'une personne a tranché reste, mot pour mot.

    ``basis`` : empreinte de ce que le modèle a jugé. Tant qu'une proposition refusée peut être corrigée, l'empreinte est
    gardée avec ``_RETRY`` : la réponse suivante complète la première au lieu de l'effacer.
    """
    book = load_judgment(folder)
    decided = [c for c in book.choices if c.verdict]
    again = book.basis == _RETRY + basis
    fresh = {c.id: c for c in book.choices if again and not c.verdict}
    kept = {t.decision: t for t in book.tradeoffs if again}
    accepted: list[str] = []
    refused: list[dict[str, str]] = []
    for raw in choices:
        about = str(raw.get("title") if isinstance(raw, dict) else raw)[:120]
        try:
            c = Choice.model_validate(_given(raw, ("id", "digests", "since", "author", "verdict")))
            if c.recommended > len(c.options):
                raise ValueError(f"`recommended` : de 1 à {len(c.options)}")
            if len({o.name.casefold() for o in c.options}) < len(c.options):
                raise ValueError("deux options portent le même nom")
            if absent := [a for a in c.addresses if a not in known]:
                raise ValueError(f"`addresses` inconnu : {', '.join(absent)} ; attendu : un identifiant de la liste donnée")
            key = "O-" + hashlib.sha256(c.title.casefold().encode()).hexdigest()[:8]
            if any(d.id == key for d in decided):
                raise ValueError("une personne a déjà tranché ce choix")
            if len(fresh) >= MAX_CHOICES and key not in fresh:
                raise ValueError(f"{MAX_CHOICES} choix au plus : garder ceux qui engagent le plus")
            found = passages(c.evidence, read)
        except (ValueError, TypeError) as exc:
            refused.append({"about": about, "reason": _reasons(exc)})
            continue
        fresh[key] = c.model_copy(update={"id": key, "evidence": [r for r, _d, _t in found], "digests": [d for _r, d, _t in found], "since": since(c.evidence), "author": " ".join(author.split())[:80]})
        accepted.append(key)
    for raw in tradeoffs:
        about = str(raw.get("decision") if isinstance(raw, dict) else raw)[:120]
        try:
            t = Tradeoff.model_validate(_given(raw, ("digests", "since")))
            if odd := [q for q in (*t.favors, *t.hurts) if q not in QUALITIES]:
                raise ValueError(f"attribut inconnu : {', '.join(odd)} ; attendu : {', '.join(QUALITIES)}")
            if set(t.favors) & set(t.hurts):
                raise ValueError("un même attribut ne peut pas gagner et perdre")
            if len(kept) >= MAX_TRADEOFFS and t.decision not in kept:
                raise ValueError(f"{MAX_TRADEOFFS} compromis au plus")
            found = passages(t.evidence, read)
        except (ValueError, TypeError) as exc:
            refused.append({"about": about, "reason": _reasons(exc)})
            continue
        kept[t.decision] = t.model_copy(update={"evidence": [r for r, _d, _t in found], "digests": [d for _r, d, _t in found], "since": since(t.evidence)})
        accepted.append(t.decision)
    said = len(nothing.split()) >= 5 and not choices and not refused
    if accepted or said or again:
        save_judgment(folder, book.model_copy(update={"basis": (_RETRY if refused and not again else "") + basis, "choices": [*decided, *fresh.values()], "tradeoffs": list(kept.values())}))
    return {"accepted": accepted or (["nothing"] if said else []), "refused": refused}


# --- Correctifs ------------------------------------------------------------------------------------
def _safe_path(name: str) -> str:
    path = name.strip().strip("`").replace("\\", "/").removeprefix("./")
    pure = PurePosixPath(path)
    if not path or pure.is_absolute() or ".." in pure.parts or ":" in path or re.search(r"[\x00-\x1f\"]", path) or ".git" in pure.parts:
        raise ValueError(f"`{name}` n'est pas un chemin du dépôt")
    return pure.as_posix()


def _broken(path: str, text: str) -> int | None:
    """Nombre d'erreurs de syntaxe, ou rien quand l'outil ne sait pas lire ce langage."""
    suffix = PurePosixPath(path).suffix.lower()
    try:
        if suffix == ".py":
            ast.parse(text)
        elif suffix == ".json":
            json.loads(text)
        elif suffix in (".yml", ".yaml"):
            if "{{" in text:
                return None  # gabarit Helm, pas du YAML
            list(yaml.compose_all(text, Loader=yaml.SafeLoader))
        elif suffix in (".java", ".cs"):
            from tree_sitter import Language, Parser

            if suffix == ".java":
                import tree_sitter_java as grammar
            else:
                import tree_sitter_c_sharp as grammar  # type: ignore[no-redef]
            nodes, bad = [Parser(Language(grammar.language())).parse(text.encode()).root_node], 0
            while nodes:
                node = nodes.pop()
                bad += node.is_error or node.is_missing
                nodes += [c for c in node.children if c.has_error or c.is_missing]
            return bad
        else:
            return None
    except (SyntaxError, ValueError, RecursionError, yaml.YAMLError):
        return 1
    return 0


def _checked_syntax(path: str, before: str, after: str) -> None:
    old, new = _broken(path, before) if before else 0, _broken(path, after)
    if new and new > (old or 0):
        raise ValueError(f"`{path}` ne serait plus lisible après la modification : erreur de syntaxe")


def _diff(path: str, before: str | None, after: str) -> str:
    out = [f"diff --git a/{path} b/{path}\n", *(["new file mode 100644\n"] if before is None else [])]
    # Pas de `splitlines` : un saut de page dans une ligne n'est pas une fin de ligne pour Git.
    old, new = (re.findall(r"[^\n]*\n|[^\n]+$", t or "") for t in (before, after))
    for line in difflib.unified_diff(old, new, fromfile=f"a/{path}" if before is not None else "/dev/null", tofile=f"b/{path}"):
        out.append(line if line.endswith("\n") else f"{line}\n\\ No newline at end of file\n")
    return "".join(out)


def build_patch(edits: Sequence[Edit], test: ProofTest | None, read: Reader) -> tuple[str, dict[str, str]]:
    """``(patch, empreinte des fichiers)``. ``ValueError`` dit au modèle ce qu'il doit corriger."""
    before: dict[str, str] = {}
    after: dict[str, str] = {}
    digests: dict[str, str] = {}
    for e in edits:
        path = _safe_path(e.path)
        if path not in before:
            raw = read(path)
            if raw is None:
                raise ValueError(f"`{path}` est introuvable dans le dépôt")
            try:
                before[path] = after[path] = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValueError(f"`{path}` n'est pas un texte UTF-8") from exc
            digests[path] = hashlib.sha256(raw).hexdigest()[:16]
        crlf = "\r\n" in before[path]
        old, new = (x.replace("\r\n", "\n").replace("\n", "\r\n") if crlf else x for x in (e.old, e.new))
        if MASK_RE.search(new) or "****" in new and "****" not in old:
            raise ValueError("`new` recopie un secret masqué : ne pas toucher à cette ligne")
        if (seen := after[path].count(old)) != 1:
            hint = "texte introuvable, le copier exactement, sans numéro de ligne" if not seen else f"texte présent {seen} fois, ajouter des lignes voisines"
            raise ValueError(f"`old` dans `{path}` : {hint}")
        after[path] = after[path].replace(old, new)
    if len(before) > MAX_FILES:
        raise ValueError(f"{MAX_FILES} fichiers modifiés au plus : proposer un correctif plus petit")
    parts = []
    for path, text in after.items():
        if text == before[path]:
            raise ValueError(f"`{path}` ne change pas")
        _checked_syntax(path, before[path], text)
        parts.append(_diff(path, before[path], text))
    if sum(x[:1] in "+-" and x[:3] not in ("+++", "---") for p in parts for x in p.splitlines()) > MAX_CHANGED:
        raise ValueError(f"{MAX_CHANGED} lignes changées au plus : un changement plus large est un choix d'architecture")
    if test:
        path = _safe_path(test.path)
        if read(path) is not None or path in before:
            raise ValueError(f"`{path}` existe déjà : écrire le test dans un nouveau fichier")
        code = test.code.rstrip() + "\n"
        _checked_syntax(path, "", code)
        parts.append(_diff(path, None, code))
    return "".join(parts), digests


def _applies(patch: str, root: Path) -> None:
    """Git a le dernier mot : un patch qu'il refuse ne sert à personne."""
    if shutil.which("git") is None:
        return
    # La copie analysée peut se trouver sous un autre dépôt, qui fausserait les chemins.
    done = subprocess.run(["git", "apply", "--check", "-"], cwd=root, input=patch.encode(), capture_output=True, timeout=30, check=False,
                          env={**os.environ, "GIT_CEILING_DIRECTORIES": str(root.parent)})
    if done.returncode:
        raise ValueError("Git refuse ce patch : " + " ".join(done.stderr.decode("utf-8", "replace").split())[:200])


def record_fixes(folder: str | Path, rows: Sequence[Any], root: Path, read: Reader, *, titles: dict[str, str], author: str = "") -> dict[str, Any]:
    book = load_judgment(folder)
    fixes = {f.id: f for f in book.fixes}
    accepted: list[str] = []
    refused: list[dict[str, str]] = []
    for raw in rows:
        key = str(raw.get("id") if isinstance(raw, dict) else raw)
        try:
            fix = Fix.model_validate(_given(raw, ("files", "patch", "author", "verdict", "title")))
            if fix.id not in titles:
                raise ValueError("ce risque n'est pas à corriger ici")
            if (old := fixes.get(fix.id)) and old.verdict:
                raise ValueError("une personne a déjà tranché ce correctif")
            if fix.test is None and len(fix.no_test) < 20:
                raise ValueError("`test` : le test qui échoue avant le correctif et passe après ; sinon `no_test` dit pourquoi aucun test ne le prouve")
            patch, digests = build_patch(fix.edits, fix.test, read)
            _applies(patch, root)
        except (ValueError, TypeError) as exc:
            refused.append({"about": key, "reason": _reasons(exc)})
            continue
        fixes[fix.id] = fix.model_copy(update={"title": titles[fix.id], "patch": patch, "files": digests, "author": " ".join(author.split())[:80]})
        accepted.append(fix.id)
    if accepted:
        save_judgment(folder, book.model_copy(update={"fixes": list(fixes.values())}))
    return {"accepted": accepted, "refused": refused}


def fix_is_current(fix: Fix, read: Reader) -> bool:
    return all((raw := read(p)) is not None and hashlib.sha256(raw).hexdigest()[:16] == d for p, d in fix.files.items())


def patch_name(fix: Fix) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", fix.id) + ".patch"


def write_patches(folder: str | Path, judgment: Judgment) -> list[str]:
    """Un fichier par correctif encore proposé. Seuls les patchs écrits par l'outil sont retirés."""
    where = Path(folder) / PATCHES_DIR
    wanted = {patch_name(f): f.patch for f in judgment.fixes if not (f.verdict and f.verdict.option == 0)}
    for f in judgment.fixes:
        if (name := patch_name(f)) not in wanted:
            (where / name).unlink(missing_ok=True)
    if wanted:
        where.mkdir(parents=True, exist_ok=True)
    for name, text in wanted.items():
        (where / name).write_bytes(text.encode("utf-8"))
    return sorted(wanted)


# --- Décision d'une personne -----------------------------------------------------------------------
def decide(folder: str | Path, key: str, option: int, author: str, reason: str = "") -> Judgment:
    """``option`` : de 1 à n pour un choix, 1 pour retenir un correctif, 0 pour écarter."""
    if not author.strip():
        raise AuditError(ErrorCode.INVALID_INPUT, "Le nom de la personne qui tranche est obligatoire.")
    book = load_judgment(folder)
    known: list[Choice | Fix] = [*book.choices, *book.fixes]
    item = next((x for x in known if x.id == key), None)
    if item is None:
        raise AuditError(ErrorCode.INVALID_INPUT, f"`{key}` est inconnu ; attendu : {', '.join(x.id for x in known) or 'aucune proposition dans ce dossier'}.")
    most = len(item.options) if isinstance(item, Choice) else 1
    if not 0 <= option <= most:
        raise AuditError(ErrorCode.INVALID_INPUT, f"`{key}` : option de 1 à {most}, ou écarter.")
    if leak := contains_unredacted_secret(reason):
        raise AuditError(ErrorCode.INVALID_INPUT, f"La raison contient un secret en clair ({', '.join(leak)}).")
    item.verdict = Verdict(option=option, by=author, on=date.today().isoformat(), reason=reason)
    save_judgment(folder, book)
    write_patches(folder, book)
    return book


def decided_adrs(judgment: Judgment) -> list[dict[str, Any]]:
    """Les choix tranchés, comme décisions validées du dossier d'architecture."""
    out = []
    for c in judgment.choices:
        if c.verdict and c.verdict.option:
            o = c.options[c.verdict.option - 1]
            out.append({"adr_id": f"ADR-OPT-{c.id[2:].upper()}", "title": c.title, "status": "VALIDATED", "decision": f"{o.name} : {o.change}", "source_ref": ", ".join(c.evidence),
                        "rationale": c.verdict.reason or None, "context": c.problem, "consequences": f"{o.gains} En contrepartie : {o.costs}",
                        "considered_options": [x.name for x in c.options if x is not o], "trust": f"tranché par {c.verdict.by} le {c.verdict.on}"})
    return out


def without_fixes_of(judgment: Judgment, gone: Collection[str]) -> Judgment:
    """Un risque réfuté ou rejeté n'a plus rien à corriger."""
    return judgment.model_copy(update={"fixes": [f for f in judgment.fixes if f.id not in gone]})


def stale_refs(judgment: Judgment, read: Reader) -> set[str]:
    """Propositions dont le code a changé : l'identifiant d'un choix ou d'un correctif, l'intitulé d'un compromis."""
    out = {f.id for f in judgment.fixes if not fix_is_current(f, read)}
    for key, refs, digests in [*((c.id, c.evidence, c.digests) for c in judgment.choices), *((t.decision, t.evidence, t.digests) for t in judgment.tradeoffs)]:
        try:
            if [d for _r, d, _t in passages(refs, read)] != digests:
                out.add(key)
        except ValueError:
            out.add(key)
    return out


# --- Historique Git --------------------------------------------------------------------------------
_ROUTINE_RE = re.compile(r"^(?:merge\b|bump\b|update dependency|chore\(deps|fix\(deps|build\(deps|\[maven-release-plugin\]|v?\d+(?:\.\d+)+\s*$)", re.I)


def _git(repo: Path, args: Sequence[str]) -> str:
    try:
        done = _run_git(repo, list(args), timeout_sec=15)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout if done.returncode == 0 else ""


def _message(text: str) -> str:
    """Première ligne d'un commit, sans adresse ni mention : le dossier parle du code, pas des personnes."""
    return re.sub(r"<?[\w.+-]+@[\w-]+\.[\w.]+>?|(?<!\w)@[\w-]+", "…", redact_text(" ".join(text.split())).text)[:140]


def introduced(repo: Path, refs: Sequence[str], ref: str | None = None) -> str:
    """« depuis le 2024-03-02 (`abc1234` : message) » pour la plus ancienne des lignes citées ; vide sans historique."""
    oldest: tuple[int, str, str] | None = None
    for span in refs[:4]:
        path, _, lines = span.rpartition(":")
        start, _, end = lines.partition("-")
        out = _git(repo, ["blame", "--line-porcelain", "-w", "-L", f"{start},{end or start}", *([ref] if ref and not ref.startswith("-") else []), "--", path])
        for block in re.split(r"(?m)^(?=[0-9a-f]{40} \d+ \d+)", out):
            sha, when, what = block[:40], re.search(r"(?m)^author-time (\d+)", block), re.search(r"(?m)^summary (.*)", block)
            if when and what and set(sha) != {"0"} and (oldest is None or int(when[1]) < oldest[0]):
                oldest = (int(when[1]), sha[:7], _message(what[1]))
    if oldest is None:
        return ""
    # Un clone tronqué attribue tout à son premier commit connu.
    since = "au plus tard le" if _git(repo, ["rev-parse", "--is-shallow-repository"]).strip() == "true" else "depuis le"
    return f"{since} {date.fromtimestamp(oldest[0]).isoformat()} (`{oldest[1]}` : {oldest[2]})"


def history(repo: Path, paths: Collection[str], ref: str | None = None, limit: int = 25) -> list[str]:
    """Commits qui ont touché ces fichiers, sans les mises à jour courantes : la raison d'un choix s'y trouve parfois."""
    if not paths:
        return []
    out = _git(repo, ["log", "--format=%h%x09%as%x09%s", "-n", "300", *([ref] if ref and not ref.startswith("-") else []), "--", *sorted(paths)])
    rows = [line.split("\t", 2) for line in out.splitlines() if line.count("\t") >= 2]
    return [f"{day} {sha} {_message(what)}" for sha, day, what in rows if not _ROUTINE_RE.match(what)][:limit]


# --- Rendu -----------------------------------------------------------------------------------------
_PROPOSED = "_Proposé par un LLM à partir du code. Les lignes citées sont vérifiées ; le jugement revient à une personne._"


def _refs(refs: Sequence[str], stale: bool) -> str:
    return ", ".join(f"`{r}`" for r in refs) + (" (code modifié depuis, à revoir)" if stale else "")


def _row(cells: Sequence[str]) -> str:
    return "| " + " | ".join(c.replace("|", "\\|") or "—" for c in cells) + " |"


def choices_markdown(judgment: Judgment, stale: Collection[str] = ()) -> str:
    shown = [c for c in judgment.choices if not (c.verdict and c.verdict.option == 0)]
    if not shown:
        return ""
    out = ["### Choix d'architecture à trancher", "", _PROPOSED, ""]
    for c in shown:
        out += [f"#### `{c.id}` {c.title}", "", f"{c.problem}", "", f"**Si rien ne change :** {c.if_nothing}", "",
                "| Option | Ce qui change | Ce qu'on gagne | Ce que cela coûte | Effort |", "|---|---|---|---|---|",
                *(_row([f"**{i}. {o.name}**", o.change, o.gains, o.costs, EFFORT_FR[o.effort]]) for i, o in enumerate(c.options, 1)), "",
                f"**Conseil :** option {c.recommended}. {c.why}", ""]
        if v := c.verdict:
            out += [f"**Retenu :** option {v.option}, par {v.by} le {v.on}." + (f" {v.reason}" if v.reason else ""), ""]
        out += [f"Traite {', '.join(f'`{a}`' for a in c.addresses)}. Preuves : {_refs(c.evidence, c.id in stale)}.", ""]
        out += [f"Dans le code {c.since}.", ""] if c.since else []
    return "\n".join(out).rstrip()


def tradeoffs_markdown(judgment: Judgment, stale: Collection[str] = ()) -> str:
    if not judgment.tradeoffs:
        return ""
    return "\n".join(["### Compromis relevés", "", _PROPOSED, "", "| Décision | Favorise | Au détriment de | Pourquoi | Preuves |", "|---|---|---|---|---|",
                      *(_row([f"**{t.decision}**", ", ".join(t.favors), ", ".join(t.hurts), t.why + (f" Dans le code {t.since}." if t.since else ""), _refs(t.evidence, t.decision in stale)]) for t in judgment.tradeoffs)])


def fixes_markdown(judgment: Judgment, stale: Collection[str] = ()) -> str:
    shown = [f for f in judgment.fixes if not (f.verdict and f.verdict.option == 0)]
    if not shown:
        return ""

    def state(f: Fix) -> str:
        if f.id in stale:
            return "le code a changé : à refaire"
        return f"retenu par {f.verdict.by} le {f.verdict.on}" if f.verdict else "à relire"

    return "\n".join(["#### Correctifs proposés", "", "_Écrits par un LLM. Chaque patch s'applique et garde une syntaxe valide, mais ni le code ni le test n'ont été exécutés : relire avant d'appliquer._", "",
                      "| Corrige | Ce que fait le correctif | Effets à surveiller | Test | Patch | État |", "|---|---|---|---|---|---|",
                      *(_row([f"**{f.title}** (`{f.id}`)", f.summary, f.effects, f"{f.test.proves} (`{f.test.path}`)" if f.test else f"Aucun : {f.no_test}", f"`{PATCHES_DIR}/{patch_name(f)}`", state(f)])
                        for f in shown)])


__all__ = ["Choice", "Edit", "Fix", "JUDGMENT_FILENAME", "Judgment", "MAX_CHOICES", "MAX_TRADEOFFS", "PATCHES_DIR", "ProofTest", "Tradeoff", "build_patch", "choices_basis", "choices_markdown", "decide", "decided_adrs", "fix_is_current",
           "fixes_markdown", "history", "introduced", "load_judgment", "patch_name", "record_choices", "record_fixes", "stale_refs", "tradeoffs_markdown", "was_judged", "without_fixes_of", "write_patches"]
