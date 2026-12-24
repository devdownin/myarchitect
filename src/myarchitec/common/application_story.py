"""Récit de l'application (``application-story.json``) : des chapitres rédigés, là où les autres sections inventorient.

L'agent écrit la prose ; ce module contrôle qu'elle s'appuie sur du code existant, et qu'elle est bien de la prose. Un
échange entre deux composants que l'analyse statique ne retrouve pas est gardé, mais signalé : le lien peut passer par
une configuration absente du dépôt, ou ne pas exister.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import date
import json
from pathlib import Path
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .code_notes import CodeNote, Reader, _digest, _lines, parse_ref
from .errors import AuditError, ErrorCode
from .redaction import contains_unredacted_secret

STORY_FILENAME = "application-story.json"
CHAPTERS: dict[str, tuple[str, str]] = {
    "essentiel": ("L'essentiel", "À quoi sert l'application, pour qui, et comment elle s'y prend en quelques phrases. Un lecteur qui s'arrête là doit pouvoir l'expliquer."),
    "parcours": ("Comment l'application fonctionne", "Les 2 à 6 parcours qui font la valeur de l'application, de l'action de départ au résultat, à travers tous les composants et dépôts traversés."),
    "concepts": ("Les notions métier et les données", "Le vocabulaire métier, comment les notions se lient et évoluent, qui détient quelle donnée."),
    "choix": ("Les choix qui structurent l'application", "Les partis pris visibles dans le code, ce qu'ils apportent et ce qu'ils coûtent."),
    "fragilites": ("Ce qui peut casser", "Les enchaînements qui mènent à une panne ou à une donnée fausse, et ce que l'utilisateur constate."),
    "evolutions": ("Avant de modifier le code", "Où intervenir pour les changements probables, et ce qu'un changement local casse ailleurs."),
}
WRITING_RULES = (
    "Écrire des paragraphes reliés entre eux : chaque paragraphe défend une idée et dit pourquoi elle compte. "
    "Ni puces, ni énumération de classes ou de routes : les inventaires suivent déjà dans le document. "
    "Nommer les choses par leur rôle métier d'abord, le nom technique ensuite si le lecteur en a besoin. "
    "Raconter les causes et les effets. Écarter ce qui n'aide pas à comprendre, même si c'est vrai. "
    "Chaque paragraphe cite dans `evidence` des lectures (`N-…`) ou des lignes `chemin:début-fin`."
)
# Une phrase qui aligne autant de virgules est une liste déguisée.
MAX_COMMAS = 7


class Paragraph(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    text: str = Field(min_length=60, max_length=1400)
    evidence: list[str] = Field(min_length=1, max_length=8)
    digests: list[str] = Field(default_factory=list)

    @field_validator("text")
    @classmethod
    def _prose(cls, value: str) -> str:
        if re.search(r"(?m)^\s*(?:[-*•#|>]|\d+[.)])\s", value):
            raise ValueError("puce, titre ou tableau : écrire un paragraphe")
        return " ".join(value.split())


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    source: str = Field(min_length=1, max_length=80)
    target: str = Field(min_length=1, max_length=80)
    action: str = Field(min_length=3, max_length=160)
    evidence: str = Field(min_length=3, max_length=300)
    digest: str = ""
    unconfirmed: bool = False

    @field_validator("source", "target", "action")
    @classmethod
    def _one_line(cls, value: str) -> str:
        # Repris dans un diagramme Mermaid, où un guillemet ou un point-virgule coupe l'instruction.
        return " ".join(value.split()).replace('"', "'").replace(";", ",")


class Journey(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=5, max_length=120)
    narrative: list[Paragraph] = Field(min_length=1, max_length=4)
    steps: list[Step] = Field(min_length=2, max_length=14)
    failure: Paragraph | None = None

    @field_validator("title")
    @classmethod
    def _one_line(cls, value: str) -> str:
        return " ".join(value.split())


class Story(BaseModel):
    model_config = ConfigDict(extra="forbid")

    essentiel: list[Paragraph] = Field(default_factory=list, max_length=4)
    parcours: list[Journey] = Field(default_factory=list, max_length=8)
    concepts: list[Paragraph] = Field(default_factory=list, max_length=8)
    choix: list[Paragraph] = Field(default_factory=list, max_length=8)
    fragilites: list[Paragraph] = Field(default_factory=list, max_length=8)
    evolutions: list[Paragraph] = Field(default_factory=list, max_length=8)
    author: str = ""
    written_on: str = ""
    reviewer: str = ""

    def missing(self) -> list[str]:
        return [c for c in CHAPTERS if not getattr(self, c)]

    def paragraphs(self) -> list[Paragraph]:
        out = [p for c in CHAPTERS if c != "parcours" for p in getattr(self, c)]
        return out + [p for j in self.parcours for p in (*j.narrative, *([j.failure] if j.failure else []))]


def _read_all(folder: str | Path) -> dict[str, Any]:
    path = Path(folder) / STORY_FILENAME
    if not path.is_file():
        return {}
    try:
        return dict(json.loads(path.read_text(encoding="utf-8"))["applications"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise AuditError(ErrorCode.INVALID_INPUT, f"`{STORY_FILENAME}` est illisible : corriger ou supprimer le fichier.") from exc


def story_names(folder: str | Path) -> list[str]:
    """Applications racontées dans ce dossier ; une application d'un seul dépôt a un nom vide."""
    return list(_read_all(folder))


def load_story(folder: str | Path, application: str = "") -> Story | None:
    raw = _read_all(folder).get(application)
    if raw is None:
        return None
    try:
        return Story.model_validate(raw)
    except ValidationError as exc:
        raise AuditError(ErrorCode.INVALID_INPUT, f"`{STORY_FILENAME}` ne suit pas le format attendu.") from exc


def _save(folder: str | Path, application: str, story: Story) -> Path:
    path = Path(folder) / STORY_FILENAME
    book = {**_read_all(folder), application: story.model_dump(mode="json", exclude_defaults=True)}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"schema_version": "1.0", "applications": book}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def record_story(folder: str | Path, chapters: dict[str, Any], read: Reader, *, notes: Sequence[CodeNote] = (), parts: Collection[str] = (),
                 links: Collection[tuple[str, str]] = (), application: str = "", author: str = "") -> dict[str, Any]:
    """Écrit ou remplace des chapitres. Un chapitre fautif est refusé en entier, les autres sont gardés."""
    by_id = {n.id: n.evidence for n in notes}
    story = load_story(folder, application) or Story()
    accepted, refused, advice = [], [], []

    def digest(ref: str) -> str:
        path, start, end = parse_ref(ref)
        data = read(path)
        if data is None:
            raise ValueError(f"`{path}` est introuvable dans la source")
        lines = _lines(data)
        if end > len(lines):
            raise ValueError(f"`{path}` a {len(lines)} lignes, la citation va jusqu'à {end}")
        return _digest(lines[start - 1 : end])

    def resolve(refs: Sequence[str]) -> list[str]:
        out: list[str] = []
        for ref in refs:
            if ref.startswith("N-"):
                if ref not in by_id:
                    raise ValueError(f"lecture `{ref}` inconnue ou périmée")
                out += by_id[ref]
            else:
                out.append(ref.strip().strip("`"))
        return list(dict.fromkeys(out))[:8]

    def settle(p: Paragraph, where: str) -> Paragraph:
        if any(s.count(",") > MAX_COMMAS for s in re.split(r"(?<=[.!?:])\s", p.text)):
            advice.append(f"{where} : une phrase aligne plus de {MAX_COMMAS} éléments. Garder ceux qui comptent et dire pourquoi.")
        refs = resolve(p.evidence)
        return p.model_copy(update={"evidence": refs, "digests": [digest(r) for r in refs]})

    known = {p.casefold(): p for p in parts}
    for name, content in chapters.items():
        try:
            if name not in CHAPTERS:
                raise ValueError(f"chapitre inconnu ; attendu : {', '.join(CHAPTERS)}")
            if leak := contains_unredacted_secret(json.dumps(content, ensure_ascii=False)):
                raise ValueError(f"secret en clair ({', '.join(leak)})")
            if not isinstance(content, list) or not content:
                raise ValueError("une liste non vide est attendue")
            # Ces champs sont calculés ici : les accepter laisserait l'agent se déclarer vérifié.
            if re.search(r'"(?:digests?|unconfirmed)":', json.dumps(content)):
                raise ValueError("`digest`, `digests` et `unconfirmed` sont remplis par l'outil")
            value = getattr(Story.model_validate({name: content}), name)
            if name == "parcours":
                done = []
                for j in value:
                    steps = []
                    for s in j.steps:
                        a, b = known.get(s.source.casefold(), s.source), known.get(s.target.casefold(), s.target)
                        ref = resolve([s.evidence])[0]
                        # Une réponse emprunte le lien de l'appel, en sens inverse.
                        odd = a in parts and b in parts and a != b and (a, b) not in links and (b, a) not in links
                        if odd:
                            advice.append(f"{j.title} : l'analyse statique ne trouve pas de lien entre {a} et {b}. Vérifier, ou corriger le parcours.")
                        steps.append(s.model_copy(update={"source": a, "target": b, "evidence": ref, "digest": digest(ref), "unconfirmed": odd}))
                    done.append(j.model_copy(update={"steps": steps, "narrative": [settle(p, j.title) for p in j.narrative],
                                                     "failure": settle(j.failure, j.title) if j.failure else None}))
                value = done
            else:
                value = [settle(p, name) for p in value]
        except ValidationError as exc:
            refused.append({"chapter": name, "reason": " ; ".join(f"{'.'.join(map(str, e['loc']))} : {e['msg']}" for e in exc.errors()[:4])})
            continue
        except ValueError as exc:
            refused.append({"chapter": name, "reason": str(exc)})
            continue
        # Un texte changé n'est plus celui qui a été relu.
        story = story.model_copy(update={name: value, "reviewer": "", "author": " ".join(author.split())[:80] or story.author, "written_on": date.today().isoformat()})
        accepted.append(name)
    if accepted:
        _save(folder, application, story)
    return {"accepted": accepted, "refused": refused, "advice": list(dict.fromkeys(advice)), "missing": story.missing(), "path": str(Path(folder) / STORY_FILENAME)}


def review_story(folder: str | Path, reviewer: str) -> list[str]:
    """Une personne valide les récits du dossier ; rend le nom des applications concernées."""
    if not reviewer.strip():
        raise AuditError(ErrorCode.INVALID_INPUT, "Le nom du relecteur est obligatoire.")
    names = list(_read_all(folder))
    for name in names:
        if story := load_story(folder, name):
            _save(folder, name, story.model_copy(update={"reviewer": " ".join(reviewer.split())}))
    return names


def outdated(story: Story, read: Reader) -> set[str]:
    """Citations dont le code a changé. Le passage reste lisible, mais le document le dit."""
    out: set[str] = set()
    pairs = [(r, d) for p in story.paragraphs() for r, d in zip(p.evidence, p.digests, strict=False)]
    pairs += [(s.evidence, s.digest) for j in story.parcours for s in j.steps]
    for ref, digest in dict.fromkeys(pairs):
        path, start, end = parse_ref(ref)
        data = read(path)
        if data is None or _digest(_lines(data)[start - 1 : end]) != digest:
            out.add(ref)
    return out


def folder_story(folder: str | Path, source_path: str | Path | None = None) -> tuple[Story | None, set[str]]:
    """Récit d'un dossier de sortie, et ses citations périmées quand la source est connue."""
    from .project import current_project, load_project

    project = current_project()
    if project is None and source_path is not None:
        project = load_project(source_path, output_dirs=(Path(folder),))
    return (project.story, project.outdated) if project else (load_story(folder), set())


# --- Rendu -----------------------------------------------------------------------------------------
class Sources:
    """Preuves d'un chapitre, numérotées : des chemins au milieu d'une phrase la rendraient illisible."""

    def __init__(self, stale: Collection[str]) -> None:
        self.refs: list[str] = []
        self.stale = stale

    def mark(self, refs: Sequence[str]) -> str:
        self.refs += [r for r in refs if r not in self.refs]
        return f"[{', '.join(str(self.refs.index(r) + 1) for r in refs)}]"

    def table(self) -> list[str]:
        """Liste de fin de document, une source par ligne."""
        return [*(f"- [{i}] `{r}`" + (" (modifié depuis, à revoir)" if r in self.stale else "") for i, r in enumerate(self.refs, 1)), ""] if self.refs else []

    def lines(self) -> list[str]:
        if not self.refs:
            return []
        return ["Sources : " + " ; ".join(f"[{i}] `{r}`" + (" (modifié depuis, à revoir)" if r in self.stale else "") for i, r in enumerate(self.refs, 1)) + ".", ""]


def _paragraph(p: Paragraph, sources: Sources) -> str:
    return f"{p.text} {sources.mark(p.evidence)}"


def _diagram(j: Journey) -> list[str]:
    ids = {n: f"P{i}" for i, n in enumerate(dict.fromkeys(x for s in j.steps for x in (s.source, s.target)))}
    return ["```mermaid", "sequenceDiagram", *(f'    participant {i} as "{n}"' for n, i in ids.items()),
            *(f"    {ids[s.source]}->>{ids[s.target]}: {s.action}{' (lien non confirmé)' if s.unconfirmed else ''}" for s in j.steps), "```", ""]


def story_banner(story: Story) -> str:
    who = f" ({story.author})" if story.author else ""
    state = f"Relu et validé par {story.reviewer}." if story.reviewer else "Les citations sont vérifiées ; l'interprétation reste à valider par une personne."
    return f"_Rédigé par un LLM{who} à partir du code. {state}_"


def render_chapter(story: Story, name: str, *, stale: Collection[str] = (), diagrams: bool = True, level: int = 3, shared: Sources | None = None) -> list[str]:
    """Corps d'un chapitre, sans son titre. Vide si le chapitre n'est pas écrit.

    Avec ``shared``, la numérotation court sur tout le document, et l'appelant écrit la liste des sources à la fin.
    """
    sources, out = shared if shared is not None else Sources(stale), []
    if name != "parcours":
        for p in getattr(story, name):
            out += [_paragraph(p, sources), ""]
        return out + ([] if shared is not None else sources.lines())
    for j in story.parcours:
        out += [f"{'#' * level} {j.title}", ""]
        for p in j.narrative:
            out += [_paragraph(p, sources), ""]
        if diagrams:
            out += _diagram(j)
        if j.failure:
            out += [f"**Si cela échoue.** {_paragraph(j.failure, sources)}", ""]
        # Les preuves des étapes suivent le diagramme : chaque flèche reste vérifiable.
        out += [f"Étapes du parcours : {sources.mark([s.evidence for s in j.steps])}.", ""]
    return out + ([] if shared is not None else sources.lines())


def story_sections(story: Story | None, chapters: Sequence[str] = tuple(CHAPTERS), *, stale: Collection[str] = (), diagrams: bool = True,
                   shared: Sources | None = None) -> list[tuple[str, list[str]]]:
    """``(titre, lignes)`` des chapitres écrits ; l'origine du texte est dite en tête du premier."""
    if story is None:
        return []
    out = [(CHAPTERS[c][0], body) for c in chapters if (body := render_chapter(story, c, stale=stale, diagrams=diagrams, shared=shared))]
    if out:
        out[0] = (out[0][0], [story_banner(story), "", *out[0][1]])
    return out


__all__ = ["CHAPTERS", "folder_story", "STORY_FILENAME", "WRITING_RULES", "Journey", "Paragraph", "Sources", "Step", "Story", "load_story", "outdated", "record_story",
           "render_chapter", "review_story", "story_banner", "story_names", "story_sections"]
