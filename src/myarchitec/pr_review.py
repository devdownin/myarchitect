"""Avis d'un modèle sur une pull request, limité au code qu'elle change.

`impact-pr` dit, sans modèle, quels documents la PR rend faux. Ici, un modèle lit les lignes changées et ce qui les
entoure, signale les défauts qu'elles introduisent, puis un second passage tente de réfuter chacun. L'outil choisit le
code montré, vérifie chaque citation, tient le budget et dit ce qui n'a pas été relu. L'avis informe : il ne bloque
aucune fusion et n'approuve rien.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from typing import Any

from myarchitec.common.code_notes import CodeNote, current_notes, dismissed, load_notes, overlaps, record_challenges, record_notes, save_notes
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.models import SourceKind
from myarchitec.common.project import load_project
from myarchitec.common.redaction import contains_unredacted_secret, redact_text
from myarchitec.common.workspace import IsolatedWorkspace, prepare_output_dir, resolve_source
from myarchitec.mission import (_BATCH, _CUT, _LOOK_SCHEMA, MAX_ATTEMPTS, MAX_LOOKS, _challenge_step, _code, _look, _object, _prompt, _spent, _texts, _too_dear, charge, spending, spending_text)
from myarchitec.mission_agents import MAX_ERRORS, Engine, Reply
from myarchitec.repo_mcp.commit_impact import FileChange, _git, _is_test, _rev, parse_unified_diff
from myarchitec.repo_mcp.reading_plan import source_reader

REVIEW_JSON = "pr-review.json"
REVIEW_MD = "pr-review.md"
MARKER = "<!-- myarchitec-pr-review -->"
SCHEMA_VERSION = "1.0"
DEFAULT_BUDGET_USD = 1.0
DEFAULT_MAX_TOKENS = 400_000
# La contre-vérification doit avoir lieu : un défaut non discuté est ce qui lasse le plus vite.
_READING_SHARE = 0.7
_MAX_BATCH_CODE = 20_000
_MAX_BATCH_FILES = 5
_MAX_REMOVED = 60
_MAX_ADDED = 150
_MAX_KNOWN = 30
_MAX_SHOWN = 15
_NOT_CODE = re.compile(r"(?:^|/)(?:package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|uv\.lock|Pipfile\.lock|packages\.lock\.json|Cargo\.lock|composer\.lock|gradle\.lockfile|go\.sum"
                       r"|LICENSE[^/]*)$|\.(?:md|mdx|rst|adoc|txt|svg|csv|snap|map|min\.js|min\.css)$", re.I)


Hunk = tuple[int, int, list[str]]


@dataclass
class Changed:
    """Un fichier de la PR qu'un modèle peut relire."""

    path: str
    change: FileChange
    digest: str
    size: int

    def touches(self, note: CodeNote) -> bool:
        """La preuve porte sur une ligne changée, ou sur les lignes qui bordent un retrait."""
        return any(overlaps(note, self.path, max(1, start), start + (count or 2) - 1) for start, count, _old in self.change.hunks)


# --- Ce que la PR change ---------------------------------------------------------------------------
def _range(repo: str | Path, base: str, head: str) -> tuple[Path, str, str]:
    """Le dossier, l'ancêtre commun et le commit relu."""
    if resolve_source(repo).kind != SourceKind.GIT_LOCAL:
        raise AuditError(ErrorCode.VALIDATION_FAILED, "L'avis compare deux commits : il lui faut un dépôt Git local.")
    found = resolve_source(repo, ref=head)
    root, sha = Path(str(found.resolved_root)), found.commit or ""
    base_sha = _rev(root, base)
    if base_sha is None:
        raise AuditError(ErrorCode.COMMIT_NOT_FOUND, f"Base '{base}' introuvable.", {"base": base})
    common = _git(root, ["merge-base", base_sha, sha]).stdout.strip()
    if not common:
        # Sans ancêtre commun, tout ce que la base a gagné depuis passerait pour retiré par la PR.
        raise AuditError(ErrorCode.COMMIT_NOT_FOUND, f"Aucun ancêtre commun entre '{base}' et '{head}' : récupérer tout l'historique (`fetch-depth: 0`, `GIT_DEPTH: \"0\"`).")
    return root, common, sha


def _digest(change: FileChange, lines: Sequence[str]) -> str:
    new = [lines[n - 1] for n in sorted(change.new_lines) if n <= len(lines)]
    return hashlib.sha256(json.dumps([change.path, [[s, c, old] for s, c, old in change.hunks], new], ensure_ascii=False).encode("utf-8", "replace")).hexdigest()[:20]


def _sorted_out(root: Path, changes: Sequence[FileChange]) -> tuple[list[Changed], list[dict[str, str]]]:
    """Les fichiers à relire, les plus changés d'abord, et les autres avec la raison."""
    known = {p.relative_to(root.resolve()).as_posix() for p in iter_audit_files(root)}
    keep: list[Changed] = []
    out: list[dict[str, str]] = []
    for c in changes:
        why = ("fichier supprimé" if c.status == "deleted" else "fichier binaire" if c.status == "binary" else "test" if _is_test(c.path)
               else "document, verrou de dépendances ou fichier généré" if _NOT_CODE.search(c.path) else "" if c.hunks else "déplacé sans changement")
        if not why and c.path not in known:
            why = "exclu de l'analyse"
        if why:
            out.append({"path": c.path, "reason": why})
            continue
        lines = (root / c.path).read_text(encoding="utf-8", errors="replace").splitlines()
        keep.append(Changed(c.path, c, _digest(c, lines), sum(n + len(old) for _s, n, old in c.hunks)))
    return sorted(keep, key=lambda f: (-f.size, f.path)), out


@dataclass
class Part:
    """Ce qu'un appel montre d'un fichier : tout, ou un morceau s'il est trop gros. Rien n'est coupé sans être relu."""

    file: Changed
    hunks: list[Hunk]

    @property
    def path(self) -> str:
        return self.file.path

    def spans(self) -> list[str]:
        """Une ligne changée mène à sa méthode ; un ajout se montre tel quel."""
        out = []
        for start, count, _old in self.hunks:
            first, last = max(1, start), max(1, start + max(count, 1) - 1)
            out.append(f"{self.path}:{first}" if last - first < 3 else f"{self.path}:{first}-{last}")
        return out

    def text(self) -> str:
        """Ce qui a changé, en numéros de lignes du code montré plus bas : le modèle n'a pas à compter dans un diff."""
        c = self.file.change
        rows = [f"### {self.path}" + (f" (auparavant {c.old_path})" if c.status == "renamed" else " (nouveau fichier)" if c.status == "added" else "")]
        for start, count, old in self.hunks:
            where = f"lignes {start}-{start + count - 1}" if count > 1 else f"ligne {start}" if count else f"retrait après la ligne {start}"
            rows.append(f"- {where}" + (", à la place de :" if old and count else " :" if old else " : ajout"))
            rows += [f"    {x[:300]}" for x in old[:_MAX_REMOVED]]
            if len(old) > _MAX_REMOVED:
                rows.append(f"    (et {len(old) - _MAX_REMOVED} autres lignes retirées)")
        return redact_text("\n".join(rows)).text


def _parts(root: Path, f: Changed) -> list[tuple[Part, int]]:
    """Le fichier en morceaux qui tiennent dans un appel, chacun avec sa taille."""
    pieces: list[Hunk] = [(x, min(_MAX_ADDED, start + count - x), old if x == start else []) for start, count, old in f.change.hunks for x in range(start, start + max(count, 1), _MAX_ADDED)]
    out: list[tuple[Part, int]] = []
    for piece in pieces:
        if out:
            wider = Part(f, [*out[-1][0].hunks, piece])
            if (size := _size(root, wider)) <= _MAX_BATCH_CODE:
                out[-1] = (wider, size)
                continue
        alone = Part(f, [piece])
        out.append((alone, _size(root, alone)))
    return out


def _size(root: Path, part: Part) -> int:
    return len(part.text()) + len(_code(root, part.spans(), 4 * _MAX_BATCH_CODE))


# --- Étape de lecture --------------------------------------------------------------------------------
def _schema() -> dict[str, Any]:
    text = {"type": "string"}
    row = _object({"subject": text, "statement": text, "consequence": text, "fix": text, "evidence": _texts("chemin:début-fin"), "quote": text,
                   "certainty": {"type": "string", "enum": ["fact", "deduction", "hypothesis"]}}, ("subject", "statement", "consequence", "fix", "evidence", "quote", "certainty"))
    return _object({"defects": {"type": "array", "items": row}, "look": _LOOK_SCHEMA}, ())


def _reading_step(root: Path, batch: Sequence[Part], every: Sequence[str], commits: str, known: Sequence[CodeNote], already: Sequence[CodeNote]) -> dict[str, Any]:
    paths = {f.path for f in batch}
    near = [n for n in known if any(p in paths for p, _a, _b in n.ranges())][:_MAX_KNOWN]
    said = [*(f"- {n.subject} : {n.statement[:160]}" + (" (écarté par une personne)" if n.review == "rejected" else "") for n in near), *(f"- {n.subject} : {n.statement[:160]}" for n in already[-_MAX_KNOWN:])]
    task = ("Relis cette pull request. Signale dans `defects` les défauts réels que ses lignes changées introduisent ou laissent passer : erreur de logique, donnée perdue ou en double, "
            "erreur avalée, délai absent, accès ouvert, concurrence, contrat rompu avec un appelant, retrait d'un contrôle utile.\n"
            "- Un défaut qui existait déjà, et que la PR ne touche pas, n'est pas à signaler. Ni style, ni nommage, ni test manquant.\n"
            "- `evidence` cite au moins une ligne changée ; pour un retrait, la ligne qui le précède ou le suit. `quote` est copié mot pour mot de ces lignes.\n"
            "- `subject` : le défaut en 100 caractères au plus. `statement` : ce qui ne va pas et quand cela arrive. `consequence` : l'effet concret. `fix` : la correction conseillée. "
            "500 caractères au plus pour chacun.\n"
            "- Avant de dire qu'un appelant est cassé ou qu'un contrôle manque, demande à le voir avec `look`.\n"
            "- N'invente rien : si ces lignes n'ont aucun défaut, renvoie `defects` vide. C'est la réponse la plus fréquente."
            + ("\n\nDéjà signalé, à ne pas répéter :\n" + "\n".join(said) if said else ""))
    material = ("Fichiers de la PR :\n" + "\n".join(f"- {p}" for p in every[:100]) + (f"\n(et {len(every) - 100} autres)" if len(every) > 100 else "")
                + (f"\n\nMessages de commit, pour l'intention :\n{commits}" if commits else "")
                + "\n\nLignes changées :\n" + "\n".join(p.text() for p in batch) + "\n\nCode après la PR :\n" + _code(root, [s for p in batch for s in p.spans()], 4 * _MAX_BATCH_CODE))
    return {"keys": [f"pr:{f.path}" for f in batch], "title": ", ".join(f.path for f in batch), "task": task, "material": material, "schema": _schema()}


def _batches(root: Path, files: Sequence[Changed]) -> list[list[Part]]:
    out: list[list[Part]] = []
    room = 0
    for part, size in [x for f in files for x in _parts(root, f)]:
        if out and len(out[-1]) < _MAX_BATCH_FILES and size <= room and part.path not in {p.path for p in out[-1]}:
            out[-1].append(part)
            room -= size
        else:
            out.append([part])
            room = _MAX_BATCH_CODE - size
    return out


# --- Déroulement ---------------------------------------------------------------------------------------
class _Review:
    def __init__(self, source: str, folder: Path, sha: str, budget_usd: float, engine: Engine, challenger: Engine, say: Callable[[str], None]) -> None:
        self.folder, self.engine, self.challenger, self.say = folder, engine, challenger, say
        self.state: dict[str, Any] = {"source": source, "ref": sha, "usage": [], "looks": [], "refusals": [], "budget": {"usd": budget_usd, "tokens": DEFAULT_MAX_TOKENS}}
        self.advice: dict[str, str] = {}
        self.lost: list[dict[str, str]] = []
        self.errors = 0
        self.error = ""

    def room(self, phase: str) -> bool:
        if self.errors >= MAX_ERRORS or _spent(self.state) or _too_dear(self.state, phase):
            return False
        s = spending(self.state)
        return phase != "reading" or (s["known_cost_usd"] < _READING_SHARE * s["limit_usd"] and s["tokens"] < _READING_SHARE * s["limit_tokens"])

    def ask(self, root: Path, phase: str, step: dict[str, Any], take: Callable[[dict[str, Any], str], list[dict[str, str]]]) -> str:
        """Pose une étape jusqu'à une réponse contrôlée. Rend vide, `cut` (réponse trop longue) ou la raison de l'échec."""
        s = self.state
        s["looks"], s["refusals"] = [], []
        attempts = 0
        while self.room(phase):
            money = spending(s)
            self.say(f"{'Contre-vérification' if phase == 'challenge' else 'Lecture'} : {step['title'][:100]} ({money['known_cost_usd']:.2f} $)")
            reply: Reply = (self.challenger if phase == "challenge" else self.engine)(_prompt(s, step), step["schema"], money["limit_usd"] - money["known_cost_usd"])
            charge(s, reply.usage, phase)
            if str(reply.usage.get("finish_reason") or "").lower() in _CUT and not isinstance(reply.answer, dict):
                return "cut"
            if reply.error or not isinstance(reply.answer, dict):
                self.errors += 1
                self.error = reply.error or "réponse absente ou illisible"
                self.say(f"  échec : {self.error[:160]}")
                continue
            self.errors = 0
            asked = reply.answer.get("look")
            rows = reply.answer.get("challenges" if phase == "challenge" else "defects")
            if not rows and isinstance(asked, dict) and (asked.get("search") or asked.get("read") or asked.get("callers")) and len(s["looks"]) < MAX_LOOKS:
                s["looks"].append({"keys": step["keys"], "shown": _look(s, root, asked)})
                continue
            refused = take(reply.answer, " ".join(str(reply.usage.get("model") or "").split())[:80])
            attempts += 1
            for r in refused:
                self.say(f"  refusé, {r['about'][:60]} : {r['reason'][:160]}")
            if not refused or attempts >= MAX_ATTEMPTS:
                self.lost += refused
                return ""
            s["refusals"], s["looks"] = [{"keys": step["keys"], **r} for r in refused], []
        # Ce qui a été accepté au premier essai reste ; seul le second n'a pas eu lieu.
        if attempts:
            self.lost += [{"about": r["about"], "reason": r["reason"]} for r in s["refusals"]]
            return ""
        return f"le modèle échoue : {self.error}" if self.errors else "budget atteint"

    def read(self, root: Path, batch: Sequence[Part], every: Sequence[str], commits: str, known: Sequence[CodeNote]) -> str:
        reader = source_reader(root)

        def take(answer: dict[str, Any], model: str) -> list[dict[str, str]]:
            rows, blocked, advice = [], {}, []
            for i, d in enumerate([x for x in answer.get("defects") or [] if isinstance(x, dict)][:20]):
                raw = {"kind": "risk", "subject": d.get("subject"), "statement": d.get("statement"), "postconditions": str(d.get("consequence") or "")[:400], "evidence": d.get("evidence"),
                       "quote": str(d.get("quote") or "")[:300], "certainty": d.get("certainty") or "deduction"}
                fix = " ".join(str(d.get("fix") or "").split())[:600]
                try:
                    note = CodeNote.model_validate(raw)
                except ValueError:
                    pass  # `record_notes` dira pourquoi
                else:
                    if not any(p.file.touches(note) for p in batch):
                        blocked[i] = "aucune ligne citée n'est changée par la PR : citer la ligne changée en cause, ou renoncer si le défaut existait avant"
                    elif contains_unredacted_secret(fix):
                        blocked[i] = "secret en clair dans `fix` : le décrire sans le citer"
                rows.append(raw)
                advice.append(fix)
            if not rows:
                return []
            got = record_notes(self.folder, rows, reader, reader=model, blocked=blocked)
            refused = {r["index"]: r for r in got["refused"]}
            # `accepted` suit l'ordre des lignes gardées.
            self.advice |= dict(zip(got["accepted"], [a for i, a in enumerate(advice) if i not in refused], strict=True))
            return [{"about": str(r["subject"] or "défaut"), "reason": r["reason"]} for r in got["refused"]]

        return self.ask(root, "reading", _reading_step(root, batch, every, commits, known, [n for n in load_notes(self.folder) if n.kind == "risk"]), take)

    def challenge(self, root: Path) -> None:
        reader = source_reader(root)
        tried: set[str] = set()
        while todo := [n for n in load_notes(self.folder) if n.kind == "risk" and n.review == "pending" and not n.challenge and n.id not in tried][: _BATCH["challenge"]]:
            ids = {n.id for n in todo}
            tried |= ids

            def take(answer: dict[str, Any], model: str, ids: set[str] = ids) -> list[dict[str, str]]:
                rows = [c for c in answer.get("challenges") or [] if isinstance(c, dict) and c.get("id") in ids]
                return [{"about": r["id"], "reason": r["reason"]} for r in record_challenges(self.folder, rows, reader, challenger=model)["refused"]] if rows else []

            self.ask(root, "challenge", _challenge_step(root, todo), take)


def _resume(folder: Path, files: Sequence[Changed], read: Any) -> tuple[set[str], dict[str, str]]:
    """Les fichiers déjà relus et inchangés depuis le dernier passage, et leurs corrections conseillées. Le reste est oublié."""
    try:
        old = json.loads((folder / REVIEW_JSON).read_text(encoding="utf-8"))
        seen = {str(p): str(d) for p, d in old["reviewed"].items()}
        advice = {str(f["id"]): str(f["fix"]) for f in [*old["defects"], *old["refuted"]]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        seen, advice = {}, {}
    now = {f.path: f.digest for f in files}
    same = {p for p, d in seen.items() if now.get(p) == d}
    notes = [n for n in load_notes(folder) if n.kind == "risk"]
    fresh = {n.id: n for n in current_notes([n.model_copy(update={"review": "pending"}) for n in notes], read)[0]}
    kept = []
    for n in notes:
        cited = {p for p, _a, _b in n.ranges()} & set(now)
        if n.id in fresh and (n.review == "rejected" or cited and cited <= same):
            kept.append(n.model_copy(update={"evidence": fresh[n.id].evidence}))
        else:
            # Ce défaut a bougé avec le code : les fichiers qu'il cite sont à relire.
            same -= cited
    # Une décision humaine vaut tant que les lignes citées n'ont pas changé.
    kept = [n for n in kept if n.review == "rejected" or {p for p, _a, _b in n.ranges()} & set(now) <= same]
    save_notes(folder, kept)
    return same, {k: v for k, v in advice.items() if k in {n.id for n in kept}}


def review_pr(repo: str | Path, base: str, engine: Engine, *, head: str = "HEAD", output_dir: str | Path, known_dir: str | Path | None = None, budget_usd: float | None = None,
              challenger: Engine | None = None, progress: Callable[[str], None] | None = None,
              baseline_dossier_dir: str | Path | None = None, current_dossier_dir: str | Path | None = None) -> dict[str, Any]:
    """Relit ce qu'une PR change. Relancé sur le même dossier, ne relit que les fichiers changés depuis."""
    if budget_usd is not None and not 0 < budget_usd <= 100:
        raise AuditError(ErrorCode.INVALID_INPUT, "Budget attendu : de 0 à 100 dollars.")
    root, start, sha = _range(repo, base, head)
    # Des deux côtés : une PR ne doit pas pouvoir lever elle-même l'interdiction.
    if any(load_project(root, ref=ref).config.ai is False for ref in (start, sha)):
        raise AuditError(ErrorCode.INVALID_INPUT, "`myarchitec.yml` interdit l'IA sur ce dépôt (`ai: false`).")
    folder = prepare_output_dir(Path(output_dir), root, create_evidence=False, create_work=False)
    diff = _git(root, ["diff", "--relative", "--no-color", "--no-ext-diff", "--no-textconv", "--unified=0", "-M", start, sha], timeout=300)
    if diff.returncode != 0:
        raise AuditError(ErrorCode.INTERNAL_ERROR, "git diff a échoué.", {"stderr": diff.stderr.strip()[:500]})
    commits = redact_text("\n".join(f"- {x[:160]}" for x in _git(root, ["log", "--no-merges", "-n", "20", "--format=%s", f"{start}..{sha}"]).stdout.splitlines())).text
    ctx = load_project(root, ref=sha)
    known = [n for n in load_notes(known_dir) if n.kind == "risk" and not dismissed(n)] if known_dir and Path(known_dir).is_dir() else []
    run = _Review(str(root), folder, sha, budget_usd or DEFAULT_BUDGET_USD, engine, challenger or engine, progress or (lambda _t: None))
    changes = parse_unified_diff(diff.stdout)
    every = [c.path for c in changes]
    with IsolatedWorkspace(resolve_source(root, ref=sha, extra_excludes=ctx.config.exclude), extra_excludes=ctx.config.exclude) as space:
        work = Path(space)
        files, skipped = _sorted_out(work, changes)
        same, run.advice = _resume(folder, files, source_reader(work))
        done = {f.path: f.digest for f in files if f.path in same}
        reused = len(done)
        left: list[dict[str, str]] = []
        todo = _batches(work, [f for f in files if f.path not in same])
        while todo:
            batch = todo.pop(0)
            why = run.read(work, batch, every, commits, known)
            if why == "cut" and len(batch) > 1:
                half = len(batch) // 2
                todo[:0] = [batch[:half], batch[half:]]
            elif why:
                left += [{"path": p.path, "reason": "réponse du modèle trop longue" if why == "cut" else why} for p in batch]
        # Un fichier lu à moitié n'est pas relu : il reviendra au passage suivant.
        left = list({x["path"]: x for x in left}.values())
        done |= {f.path: f.digest for f in files if f.path not in {x["path"] for x in left}}
        run.challenge(work)
    result = _result(run, base=start, head=sha, files=files, done=done, reused=reused, left=left, skipped=skipped)
    arch_diff_data: dict[str, Any] | None = None
    if baseline_dossier_dir and current_dossier_dir:
        from myarchitec.report_mcp.arch_diff import compare_architecture_runs

        arch_diff_data = compare_architecture_runs(baseline_dossier_dir, current_dossier_dir)
        result["arch_diff"] = arch_diff_data.get("summary")
    text = render_review(result, link=ctx.linker.url if ctx.linker else None, arch_diff=arch_diff_data)
    if leak := contains_unredacted_secret(text):
        raise AuditError(ErrorCode.SECRET_EXPOSURE_BLOCKED, f"Secret non masqué détecté dans {REVIEW_MD} : {', '.join(leak)}.")
    (folder / REVIEW_JSON).write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (folder / REVIEW_MD).write_text(text, encoding="utf-8")
    return {**result, "output_dir": str(folder)}


def _result(run: _Review, *, base: str, head: str, files: Sequence[Changed], done: dict[str, str], reused: int, left: list[dict[str, str]], skipped: list[dict[str, str]]) -> dict[str, Any]:
    order = {"stands": 0, "": 1, "unsure": 2}
    notes = [n for n in load_notes(run.folder) if n.kind == "risk"]

    def row(n: CodeNote) -> dict[str, Any]:
        return {"id": n.id, "subject": n.subject, "statement": n.statement, "consequence": n.postconditions, "fix": run.advice.get(n.id, ""), "evidence": n.evidence, "certainty": n.certainty,
                "challenge": n.challenge, "challenge_why": n.challenge_why, "review": n.review, "reviewer": n.reviewer, "reader": n.reader, "challenger": n.challenger}

    defects = sorted((n for n in notes if n.review != "rejected" and not dismissed(n)), key=lambda n: (order.get(n.challenge, 3), n.evidence[0], n.id))
    return {"schema_version": SCHEMA_VERSION, "base": base, "head": head, "defects": [row(n) for n in defects], "refuted": [row(n) for n in notes if n.review != "rejected" and dismissed(n)],
            "rejected_by_person": sum(n.review == "rejected" for n in notes), "reviewed": done, "to_review": len(files), "reused": reused, "not_reviewed": left, "skipped": skipped,
            "refused_answers": run.lost, "spending": spending(run.state), "spending_text": spending_text(run.state), "failed": bool(files) and not done, "error": run.error if left else ""}


# --- Compte rendu ----------------------------------------------------------------------------------------
def _plain(text: str) -> str:
    """Texte d'un modèle, posé dans un commentaire public : ni lien, ni image, ni mention, ni balise, ni commande de forge.

    Le code relu est écrit par l'auteur de la PR : il pourrait dicter au modèle ce qui s'affiche ici.
    """
    out = []
    for i, part in enumerate(re.split(r"(`[^`\n]+`)", " ".join(text.split()))):
        if i % 2:
            out.append(part)
            continue
        part = part.replace("`", "'").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        part = re.sub(r"([\[\]*_~|\\])", r"\\\1", part)
        # Un espace sans largeur coupe la mention, l'adresse et le renvoi (@nom, https://, www., #12, !12).
        part = part.replace("://", ":\u200b//")
        out.append(re.sub(r"(@|\bwww(?=\.)|[#!$%&](?=\d)|^[/#])", "\\1\u200b", part))
    return "".join(out)


def _ref(ref: str, link: Callable[[str], str | None] | None) -> str:
    code = f"`{' '.join(ref.replace('`', '').split())}`"
    url = link(ref) if link else None
    return f"[{code}]({url})" if url else code


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n < 2 else many}"


def _grouped(rows: Collection[dict[str, str]]) -> list[str]:
    by: dict[str, list[str]] = {}
    for r in rows:
        by.setdefault(r["reason"], []).append(r["path"])
    return [f"- {_plain(why)} : {', '.join(_ref(p, None) for p in paths[:8])}" + (f" et {len(paths) - 8} autres" if len(paths) > 8 else "") for why, paths in by.items()]


def render_review(result: dict[str, Any], *, link: Callable[[str], str | None] | None = None, arch_diff: Mapping[str, Any] | None = None) -> str:
    """Le commentaire de la PR : les points à regarder, puis ce qui n'a pas été relu."""
    defects, done, total = result["defects"], len(result["reviewed"]), result["to_review"]
    lines = [MARKER, "## Argos Architect : avis de l'IA sur cette PR", ""]
    if not total:
        lines.append("**Rien à relire** : la PR ne change aucun fichier de code ou de configuration.")
    elif not done:
        lines.append("**La relecture n'a pas eu lieu.**")
    elif defects:
        lines.append(f"**{_count(len(defects), 'point', 'points')} à regarder.** {done} fichier(s) relu(s) sur {total}.")
    else:
        lines.append(f"**Aucun défaut trouvé** dans ce qui a été relu : {done} fichier(s) sur {total}. Cela ne prouve pas qu'il n'y en a pas.")
    verdicts = {"stands": "contre-vérifié, il tient", "unsure": "contre-vérifié sans certitude", "": "non contre-vérifié", "refuted": "réfuté par un modèle, gardé par une personne"}
    for i, d in enumerate(defects[:_MAX_SHOWN], 1):
        who = f", validé par {_plain(d['reviewer'])}" if d["review"] == "validated" else ""
        lines += ["", f"### {i}. {_plain(d['subject'])}", "", f"{', '.join(_ref(e, link) for e in d['evidence'])} · {verdicts[d['challenge']]}{who}", "", _plain(d["statement"])]
        lines += [f"\n**Conséquence :** {_plain(d['consequence'])}"] if d["consequence"] else []
        lines += [f"\n**Piste :** {_plain(d['fix'])}"] if d["fix"] else []
    if len(defects) > _MAX_SHOWN:
        lines += ["", f"Et {len(defects) - _MAX_SHOWN} autres, dans `{REVIEW_JSON}`."]
    if isinstance(arch_diff, Mapping) and (arch_diff.get("summary") or {}).get("has_changes"):
        ad_sum = arch_diff["summary"]
        ad_bullets: list[str] = []
        if ad_sum.get("score_delta") not in (None, 0, 0.0):
            sign = "+" if float(ad_sum["score_delta"]) > 0 else ""
            ad_bullets.append(f"Score de maturité : **{sign}{ad_sum['score_delta']} pts** ({ad_sum.get('baseline_cat_verdict') or '—'} → {ad_sum.get('current_cat_verdict') or '—'})")
        if ad_sum.get("findings_new") or ad_sum.get("findings_resolved"):
            ad_bullets.append(f"Constats : **+{ad_sum.get('findings_new', 0)}** nouveau(x), **-{ad_sum.get('findings_resolved', 0)}** résolu(s)")
        if ad_sum.get("endpoints_added") or ad_sum.get("endpoints_removed"):
            ad_bullets.append(f"Endpoints API : **+{ad_sum.get('endpoints_added', 0)}** / **-{ad_sum.get('endpoints_removed', 0)}**")
        if ad_sum.get("topics_added") or ad_sum.get("topics_removed"):
            ad_bullets.append(f"Topics / messages : **+{ad_sum.get('topics_added', 0)}** / **-{ad_sum.get('topics_removed', 0)}**")
        if ad_sum.get("tables_changed"):
            ad_bullets.append(f"Tables SQL modifiées : **{ad_sum['tables_changed']}**")
        if ad_sum.get("nodes_added") or ad_sum.get("nodes_removed") or ad_sum.get("edges_added") or ad_sum.get("edges_removed"):
            ad_bullets.append(
                f"Graphe AKM v2 : nœuds **+{ad_sum.get('nodes_added', 0)}/-{ad_sum.get('nodes_removed', 0)}**, "
                f"liens **+{ad_sum.get('edges_added', 0)}/-{ad_sum.get('edges_removed', 0)}**"
            )
        if ad_sum.get("concept_drifts_new"):
            ad_bullets.append(f"Dérives de concepts polyglottes (`SL-CONCEPT-DRIFT`) : **+{ad_sum['concept_drifts_new']}**")
        if ad_bullets:
            lines += ["", "### Impact architectural (ARCH-DIFF)", "", *(f"- {b}" for b in ad_bullets)]
    if left := result["not_reviewed"]:
        lines += ["", f"### Non relu ({len(left)})", "", *_grouped(left)]
    details = []
    if result["refuted"]:
        details += ["", f"**Écartés par la contre-vérification ({len(result['refuted'])})**", "", *(f"- {_plain(d['subject'])} ({', '.join(_ref(e, link) for e in d['evidence'])}) : {_plain(d['challenge_why'])}" for d in result["refuted"])]
    if result["skipped"]:
        details += ["", f"**Hors de la relecture ({len(result['skipped'])})**", "", *_grouped(result["skipped"])]
    notes = [f"{_count(result['reused'], 'fichier repris', 'fichiers repris')} du passage précédent, sans changement." if result["reused"] else "",
             f"{_count(result['rejected_by_person'], 'point écarté', 'points écartés')} par une personne." if result["rejected_by_person"] else "",
             f"{_count(len(result['refused_answers']), 'réponse refusée', 'réponses refusées')} faute de preuve exacte ou de ligne changée." if result["refused_answers"] else "",
             f"Dernier passage : {result['spending_text']}", f"Modèle : {_plain(', '.join(result['spending']['models']))}." if result["spending"]["models"] else ""]
    lines += ["", "<details><summary>Détail</summary>", *details, "", *(f"- {n}" for n in notes if n), "", "</details>", "",
              f"<sub>Commit `{result['head'][:8]}`. Avis d'un modèle, à vérifier par une personne : il ne bloque rien et n'approuve rien.</sub>"]
    return "\n".join(lines) + "\n"


__all__ = ["DEFAULT_BUDGET_USD", "MARKER", "REVIEW_JSON", "REVIEW_MD", "render_review", "review_pr"]
