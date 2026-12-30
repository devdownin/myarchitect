"""Ce qu'un LLM a compris en lisant le code (``code-notes.json``), repris dans tous les documents.

Argos Architect n'appelle aucun LLM : c'est l'agent client qui lit et rédige. Ce module contrôle ce qui se contrôle. Le
fichier et les lignes cités existent, et la citation s'y trouve mot pour mot. Le sens, lui, reste à valider par une
personne : une citation exacte ne prouve pas que l'interprétation est juste.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import date
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .answers import READABLE_TOPICS, TOPICS
from .errors import AuditError, ErrorCode
from .redaction import contains_unredacted_secret, redact_text

NOTES_FILENAME = "code-notes.json"
SCHEMA_VERSION = "1.0"
MAX_NOTES = 400
MAX_RANGE = 400
MIN_QUOTE = 8
MAX_TAKEAWAY = 260

NoteKind = Literal["purpose", "component", "exchange", "flow", "rule", "data", "error", "security", "decision", "operation", "risk",
                   "usecase", "term", "procedure", "incident", "external", "strategy", "scenario", "deployment", "answer", "contradiction", "constraint", "concept", "quality", "takeaway"]
KIND_TITLES: dict[str, str] = {
    "purpose": "Objet de l'application", "component": "Rôle des composants", "exchange": "Échanges entre composants", "flow": "Déroulement des flux", "rule": "Règles métier",
    "data": "Données", "error": "Comportement en erreur", "security": "Sécurité", "decision": "Choix de conception visibles dans le code",
    "operation": "Exploitation", "risk": "Points d'attention",
    "usecase": "Cas d'usage", "term": "Vocabulaire métier", "procedure": "Brouillons de procédures", "incident": "Brouillons de fiches d'incident",
    "external": "Systèmes externes", "strategy": "Stratégie de solution", "scenario": "Scénarios de bout en bout",
    "deployment": "Déploiement", "answer": "Réponses proposées", "contradiction": "Contradictions entre les dossiers et le code",
    "constraint": "Contraintes d'architecture", "concept": "Concepts transverses", "quality": "Scénarios de qualité",
    "takeaway": "À retenir des tableaux",
}
# Ce que chaque document reprend : la même lecture sert partout où elle est utile.
DOCUMENT_KINDS: dict[str, tuple[str, ...]] = {
    "daa": ("purpose", "term", "component", "exchange", "flow", "rule", "data", "error", "security", "decision", "risk", "takeaway"),
    "dat": ("purpose", "usecase", "constraint", "component", "external", "strategy", "scenario", "exchange", "data", "concept", "security", "error", "decision", "quality", "operation", "risk",
            "deployment", "answer", "contradiction", "term"),
    "audit": ("risk", "exchange", "security", "error", "decision", "data"),
}
# Sujets d'un concept transverse et d'un scénario de qualité : une liste fermée évite deux chapitres pour la même chose.
CONCEPTS: dict[str, str] = {
    "persistance": "Persistance et transactions", "communication": "Communication entre blocs", "erreurs": "Gestion des erreurs", "resilience": "Résilience",
    "acces": "Authentification et autorisations", "configuration": "Configuration et secrets", "observabilite": "Journaux, métriques et traces",
    "cache": "Cache", "asynchrone": "Traitements asynchrones et planifiés", "validation": "Validation des données",
}
QUALITIES = ("performance", "disponibilité", "sécurité", "maintenabilité", "montée en charge", "observabilité", "portabilité", "intégrité des données")
# Ce qu'une lecture doit porter pour être utile : une procédure sans contrôle de réussite ne se suit pas.
_REQUIRED: dict[str, tuple[str, ...]] = {
    "usecase": ("covers", "steps", "postconditions"),
    "term": ("covers",),
    "procedure": ("covers", "steps", "postconditions", "errors"),
    "incident": ("covers", "steps", "postconditions"),
    "external": ("covers", "preconditions", "errors"),
    "scenario": ("covers", "steps", "errors"),
    "deployment": ("covers",),
    "answer": ("covers", "preconditions"),
    "contradiction": ("preconditions", "postconditions"),
    "constraint": ("postconditions",),
    "concept": ("covers", "errors"),
    "quality": ("covers", "preconditions", "postconditions"),
    "takeaway": ("covers",),
}
# Facultatif : les autres voies possibles d'un choix de conception.
_MAY_COVER = (*(k for k, fields in _REQUIRED.items() if "covers" in fields), "decision")
_MIN_STEPS = {"usecase": 1, "procedure": 2, "incident": 2, "scenario": 3}
# Le sujet d'un cas d'usage est une intention (« Inscrire un propriétaire »), pas une route ni une méthode.
_ROUTE_RE = re.compile(r"/|^(?:GET|POST|PUT|PATCH|DELETE)\b|\w\.\w|[{}()_]")
# `stock-service/docker-compose.yml` est un chemin, pas une ressource `service/…`.
_RESOURCE_RE = re.compile(r"(?<![\w/.-])(?:deployments?|deploy|statefulsets?|sts|daemonsets?|ds|services?|svc|secrets?|configmaps?|cm|ingress|jobs?|cronjobs?|pods?|po)/([a-z0-9][a-z0-9.-]*)")
CERTAINTY_FR = {"fact": "lu dans le code", "deduction": "déduit", "hypothesis": "hypothèse"}
_REF_RE = re.compile(r"^(?P<path>[^:]+):(?P<start>\d+)(?:-(?P<end>\d+))?$")

# Consigne donnée à tout client MCP : tous n'installent pas les compétences.
READ_FIRST = ("Avant de générer un DAA, un DAT, un DEX ou des spécifications, lire le code : `get_reading_plan` donne les passages, `read_source_slice` les lit, "
              "`record_code_notes` enregistre ce qui est compris. Recommencer jusqu'à couverture complète, puis générer. Sans ces lectures, les dossiers se limitent à un inventaire.")

Reader = Callable[[str], "bytes | None"]


class CodeNote(BaseModel):
    """Une affirmation sur le code, avec les lignes qui la fondent."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: str = ""
    kind: NoteKind
    subject: str = Field(min_length=1, max_length=160, description="Classe, méthode, route, règle ou composant expliqué.")
    statement: str = Field(min_length=20, max_length=900, description="Ce que fait le code et pourquoi cela compte, en une à quatre phrases.")
    evidence: list[str] = Field(min_length=1, max_length=8, description="`chemin/relatif:début-fin`, lignes réellement lues.")
    quote: str = Field(min_length=MIN_QUOTE, max_length=300, description="Extrait copié mot pour mot dans l'une des plages citées.")
    certainty: Literal["fact", "deduction", "hypothesis"] = "deduction"
    preconditions: str = Field(default="", max_length=400)
    steps: list[str] = Field(default_factory=list, max_length=12, description="Étapes d'un flux, dans l'ordre d'exécution.")
    errors: str = Field(default="", max_length=600)
    postconditions: str = Field(default="", max_length=400)
    covers: list[str] = Field(default_factory=list, max_length=40, description="Ce que la lecture couvre : routes d'un cas d'usage, noms du code d'un terme, OPS-…, scénario d'incident, blocs qui appellent un système externe ou que traverse un scénario, autres voies d'une décision, charges d'un déploiement, question à laquelle on propose une réponse, thème d'un concept, attribut de qualité, tableau du DAA.")
    # Écrits par l'outil, jamais repris de l'appelant.
    digests: list[str] = Field(default_factory=list)
    about: str = ""  # empreinte du tableau résumé
    reader: str = ""
    recorded_on: str = ""
    review: Literal["pending", "validated", "rejected"] = "pending"
    reviewer: str = ""
    reviewed_on: str = ""
    # Contre-vérification d'un risque par un autre modèle, qui a cherché à le réfuter.
    challenge: Literal["", "stands", "unsure", "refuted"] = ""
    challenge_why: str = ""
    challenger: str = ""

    @field_validator("subject", "statement", "preconditions", "errors", "postconditions")
    @classmethod
    def _one_line(cls, value: str) -> str:
        return " ".join(value.split())

    @field_validator("steps")
    @classmethod
    def _short_steps(cls, value: list[str]) -> list[str]:
        steps = [" ".join(s.split()) for s in value if s.strip()]
        if any(len(s) > 300 for s in steps):
            raise ValueError("une étape dépasse 300 caractères")
        return steps

    @field_validator("covers")
    @classmethod
    def _short_names(cls, value: list[str]) -> list[str]:
        names = list(dict.fromkeys(" ".join(v.split()) for v in value if v.strip()))
        if any(len(n) > 200 for n in names):
            raise ValueError("un nom dépasse 200 caractères")
        return names

    @field_validator("evidence")
    @classmethod
    def _readable(cls, value: list[str]) -> list[str]:
        for ref in value:
            parse_ref(ref)
        return value

    def ranges(self) -> list[tuple[str, int, int]]:
        return [parse_ref(e) for e in self.evidence]


def parse_ref(ref: str) -> tuple[str, int, int]:
    """``chemin:12-20`` en chemin relatif et lignes ; un chemin absolu ou remontant est refusé."""
    m = _REF_RE.match(ref.strip().strip("`"))
    if not m:
        raise ValueError(f"référence `{ref}` illisible, attendu `chemin/relatif:début-fin`")
    path = m["path"].replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    if PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts:
        raise ValueError(f"`{path}` sort du dépôt analysé")
    start, end = int(m["start"]), int(m["end"] or m["start"])
    if start < 1 or end < start:
        raise ValueError(f"lignes `{start}-{end}` incohérentes")
    if end - start >= MAX_RANGE:
        raise ValueError(f"`{ref}` cite {end - start + 1} lignes ; {MAX_RANGE} au plus, viser les lignes utiles")
    return path, start, end


def _check_shape(note: CodeNote, texts: Sequence[str]) -> None:
    """Règles propres aux lectures qui remplissent une partie précise d'un document."""
    if missing := [f for f in _REQUIRED.get(note.kind, ()) if not getattr(note, f)]:
        raise ValueError(f"`{note.kind}` demande aussi : {', '.join(f'`{f}`' for f in missing)}")
    if note.covers and note.kind not in _MAY_COVER:
        raise ValueError(f"`covers` ne sert que pour {', '.join(_MAY_COVER)}")
    if len(note.steps) < _MIN_STEPS.get(note.kind, 0):
        raise ValueError(f"`{note.kind}` demande au moins {_MIN_STEPS[note.kind]} étapes")
    if note.kind == "usecase" and _ROUTE_RE.search(note.subject):
        raise ValueError("`subject` d'un cas d'usage : l'intention de l'utilisateur, avec un verbe (« Inscrire un propriétaire »), pas une route")
    cited = "\n".join(texts)
    if note.kind == "term" and (absent := [c for c in note.covers if not re.search(rf"\b{re.escape(c)}\b", cited, re.I)]):
        raise ValueError(f"nom(s) absent(s) des lignes citées : {', '.join(absent)}")
    if note.kind == "external" and not any(w.casefold() in cited.casefold() for w in re.findall(r"\w{3,}", note.subject)):
        raise ValueError(f"`{note.subject}` n'apparaît pas dans les lignes citées : citer le client, la clé ou l'adresse qui le prouve")
    if note.kind == "deployment":
        if not any(re.search(r"\.(?:ya?ml|tpl)$|Dockerfile", p) for p, _s, _e in note.ranges()):
            raise ValueError("un déploiement se lit dans un manifeste ou un gabarit : citer le `.yaml` ou le `.tpl`")
        if absent := [c for c in note.covers if c.casefold() not in cited.casefold()]:
            raise ValueError(f"charge(s) absente(s) des lignes citées : {', '.join(absent)}")
    if note.kind == "answer":
        if len(note.covers) != 1 or note.covers[0] not in TOPICS:
            raise ValueError("`covers` d'une réponse proposée : l'identifiant d'une seule question, donné dans `to_cover`")
        if note.covers[0] not in READABLE_TOPICS:
            raise ValueError(f"`{note.covers[0]}` relève d'une décision ou d'un engagement : le code ne peut pas y répondre")
    if note.kind == "concept" and (len(note.covers) != 1 or note.covers[0] not in CONCEPTS):
        raise ValueError(f"`covers` d'un concept : un seul thème parmi {', '.join(CONCEPTS)}")
    if note.kind == "quality" and (len(note.covers) != 1 or note.covers[0] not in QUALITIES):
        raise ValueError(f"`covers` d'un scénario de qualité : un seul attribut parmi {', '.join(QUALITIES)}")
    if note.kind == "takeaway":
        if len(note.covers) != 1:
            raise ValueError("`covers` d'une phrase à retenir : un seul tableau, donné dans `to_cover`")
        if len(note.statement) > MAX_TAKEAWAY:
            raise ValueError(f"une phrase à retenir compte {MAX_TAKEAWAY} caractères au plus ; celle-ci en a {len(note.statement)} : n'en garder que l'essentiel")
        if re.search(r"[.!?…]\s+\S", note.statement):
            raise ValueError("une phrase à retenir est une seule phrase : n'en garder qu'une")
    if note.kind in ("procedure", "incident"):
        named = {m for x in [*note.steps, note.postconditions, note.errors] for m in _RESOURCE_RE.findall(x)}
        if absent := sorted(n for n in named if not re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", cited)):
            raise ValueError(f"ressource(s) absente(s) des lignes citées : {', '.join(absent)} ; citer le manifeste, ou écrire `<nom>`")


def _lines(raw: bytes) -> list[str]:
    return raw.decode("utf-8", "replace").splitlines()


def _digest(lines: Sequence[str]) -> str:
    return hashlib.sha256("\n".join(x.rstrip() for x in lines).encode("utf-8")).hexdigest()[:16]


def _squash(text: str) -> str:
    return " ".join(text.split())


def note_id(kind: str, subject: str) -> str:
    """Stable pour un même sujet : une nouvelle lecture remplace la précédente."""
    return f"N-{kind.upper()}-{hashlib.sha256(_squash(subject).casefold().encode('utf-8')).hexdigest()[:8]}"


def passages(refs: Iterable[str], read: Reader) -> list[tuple[str, str, str]]:
    """``(référence, empreinte, texte)`` de chaque passage cité ; ``ValueError`` s'il n'existe pas."""
    out = []
    for path, start, end in map(parse_ref, refs):
        data = read(path)
        if data is None:
            raise ValueError(f"`{path}` est introuvable dans le dépôt")
        lines = _lines(data)
        if end > len(lines):
            raise ValueError(f"`{path}` a {len(lines)} lignes, la citation va jusqu'à {end}")
        cited = lines[start - 1 : end]
        out.append((f"{path}:{start}-{end}" if end != start else f"{path}:{start}", _digest(cited), "\n".join(cited)))
    return out


def quoted(quote: str, texts: Iterable[str]) -> bool:
    """L'extrait figure-t-il dans un des passages ? L'agent lit un texte dont les secrets sont masqués : le masque est accepté."""
    wanted = _squash(quote)
    return any(wanted in _squash(x) or wanted in _squash(redact_text(x).text) for x in texts)


def check_note(raw: dict[str, Any], read: Reader, *, reader: str = "", today: date | None = None) -> CodeNote:
    """Valide une lecture contre le code réel ; ``ValueError`` dit à l'agent ce qu'il doit corriger."""
    allowed = {"kind", "subject", "statement", "evidence", "quote", "certainty", "preconditions", "steps", "errors", "postconditions", "covers"}
    if unknown := sorted(set(raw) - allowed):
        raise ValueError(f"champ(s) inconnu(s) : {', '.join(unknown)}")
    try:
        note = CodeNote.model_validate(raw)
    except ValidationError as exc:
        raise ValueError(" ; ".join(f"{'.'.join(map(str, e['loc']))} : {e['msg']}" for e in exc.errors()[:4])) from exc
    found = passages(note.evidence, read)
    quote = _squash(note.quote)
    if len(quote) < MIN_QUOTE:
        raise ValueError(f"`quote` : {MIN_QUOTE} caractères au moins")
    if not quoted(quote, [text for _ref, _digest_, text in found]):
        raise ValueError("`quote` ne se trouve pas dans les lignes citées : relire le passage et copier le texte exact")
    _check_shape(note, [text for _ref, _digest_, text in found])
    if leak := contains_unredacted_secret(" ".join([note.subject, note.statement, note.quote, note.preconditions, note.errors, note.postconditions, *note.steps, *note.covers])):
        raise ValueError(f"secret en clair ({', '.join(leak)}) : le décrire sans le citer")
    return note.model_copy(update={"id": note_id(note.kind, note.subject), "evidence": [r for r, _d, _t in found], "digests": [d for _r, d, _t in found], "quote": quote,
                                   "reader": " ".join(reader.split())[:80], "recorded_on": (today or date.today()).isoformat()})


def load_notes(folder: str | Path) -> list[CodeNote]:
    path = Path(folder) / NOTES_FILENAME
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [CodeNote.model_validate(n) for n in data["notes"]]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise AuditError(ErrorCode.INVALID_INPUT, f"`{path.name}` est illisible : corriger ou supprimer le fichier.") from exc


def save_notes(folder: str | Path, notes: Iterable[CodeNote]) -> Path:
    path = Path(folder) / NOTES_FILENAME
    payload = {"schema_version": SCHEMA_VERSION, "notes": [n.model_dump(mode="json", exclude_defaults=True) for n in notes]}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def record_notes(folder: str | Path, raws: Sequence[dict[str, Any]], read: Reader, *, reader: str = "", blocked: Mapping[int, str] | None = None,
                 tables: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Ajoute ou remplace des lectures. Une lecture fautive est refusée sans arrêter les autres."""
    book = {n.id: n for n in load_notes(folder)}
    accepted: list[str] = []
    refused: list[dict[str, Any]] = []
    for i, raw in enumerate(raws):
        try:
            if not isinstance(raw, dict):
                raise ValueError("un objet est attendu")
            if blocked and i in blocked:
                raise ValueError(blocked[i])
            note = check_note(raw, read, reader=reader)
            if note.kind == "takeaway":
                if note.covers[0] not in (tables or {}):
                    raise ValueError(f"tableau `{note.covers[0]}` inconnu ; " + (f"attendu : {', '.join(tables)}" if tables else "générer d'abord le DAA dans ce dossier"))
                # Un tableau, une phrase : l'identifiant suit le tableau, pas le titre que l'agent lui donne.
                note = note.model_copy(update={"about": (tables or {})[note.covers[0]], "id": note_id(note.kind, note.covers[0])})
            old = book.get(note.id)
            if old and old.review == "rejected" and old.digests == note.digests:
                raise ValueError(f"{old.reviewer or 'un relecteur'} a rejeté cette lecture, et le code n'a pas changé depuis")
            if old and old.review == "validated" and (old.statement, old.digests, old.steps, old.about) == (note.statement, note.digests, note.steps, note.about):
                note = note.model_copy(update={"review": old.review, "reviewer": old.reviewer, "reviewed_on": old.reviewed_on})
            if old and (old.statement, old.digests) == (note.statement, note.digests):
                note = note.model_copy(update={"challenge": old.challenge, "challenge_why": old.challenge_why, "challenger": old.challenger})
            if old is None and len(book) >= MAX_NOTES:
                raise ValueError(f"{MAX_NOTES} lectures au plus par dossier")
        except ValueError as exc:
            refused.append({"index": i, "subject": raw.get("subject") if isinstance(raw, dict) else None, "reason": str(exc)})
            continue
        book[note.id] = note
        accepted.append(note.id)
    path = save_notes(folder, book.values()) if accepted else Path(folder) / NOTES_FILENAME
    return {"accepted": accepted, "refused": refused, "total": len(book), "path": str(path)}


def review_notes(folder: str | Path, ids: Collection[str], decision: Literal["validated", "rejected"], reviewer: str) -> int:
    """Décision d'une personne sur des lectures."""
    if not reviewer.strip():
        raise AuditError(ErrorCode.INVALID_INPUT, "Le nom du relecteur est obligatoire.")
    notes = load_notes(folder)
    if missing := sorted(set(ids) - {n.id for n in notes}):
        raise AuditError(ErrorCode.INVALID_INPUT, f"Lecture(s) inconnue(s) : {', '.join(missing)}.")
    done = {"review": decision, "reviewer": " ".join(reviewer.split()), "reviewed_on": date.today().isoformat()}
    save_notes(folder, [n.model_copy(update=done) if n.id in ids else n for n in notes])
    return len(set(ids))


def dismissed(note: CodeNote) -> bool:
    """Un risque réfuté sort des documents, sauf si une personne l'a validé : elle a le dernier mot."""
    return note.challenge == "refuted" and note.review != "validated"


def without_dismissed(notes: Iterable[CodeNote]) -> list[CodeNote]:
    return [n for n in notes if not dismissed(n)]


def record_challenges(folder: str | Path, rows: Sequence[dict[str, Any]], read: Reader, *, challenger: str = "") -> dict[str, Any]:
    """Enregistre les avis d'un contradicteur sur des risques. Réfuter demande une citation exacte ; le doute garde le risque."""
    book = {n.id: n for n in load_notes(folder)}
    accepted: list[str] = []
    refused: list[dict[str, str]] = []
    for row in rows:
        key = str(row.get("id") or "")
        try:
            note, verdict, why = book.get(key), row.get("verdict"), _squash(str(row.get("why") or ""))
            if note is None or note.kind != "risk":
                raise ValueError("risque inconnu")
            if note.review != "pending":
                raise ValueError(f"{note.reviewer or 'une personne'} a déjà tranché")
            if verdict not in ("stands", "unsure", "refuted"):
                raise ValueError("`verdict` attendu : stands, unsure ou refuted")
            if not 40 <= len(why) <= 600:
                raise ValueError("`why` : de 40 à 600 caractères, propres à ce code")
            if verdict == "refuted":
                quote = _squash(str(row.get("quote") or ""))
                evidence = row.get("evidence")
                if len(quote) < MIN_QUOTE or not isinstance(evidence, list) or not evidence:
                    raise ValueError("réfuter demande `evidence` et `quote` : la ligne qui contredit le risque")
                if not quoted(quote, [text for _ref, _digest_, text in passages(map(str, evidence), read)]):
                    raise ValueError("`quote` ne se trouve pas dans les lignes citées : relire le passage et copier le texte exact")
            if leak := contains_unredacted_secret(why):
                raise ValueError(f"secret en clair ({', '.join(leak)}) : le décrire sans le citer")
        except ValueError as exc:
            refused.append({"id": key, "reason": str(exc)})
            continue
        book[key] = note.model_copy(update={"challenge": verdict, "challenge_why": why, "challenger": " ".join(challenger.split())[:80]})
        accepted.append(key)
    if accepted:
        save_notes(folder, book.values())
    return {"accepted": accepted, "refused": refused}


def current_notes(notes: Sequence[CodeNote], read: Reader) -> tuple[list[CodeNote], list[CodeNote]]:
    """Lectures encore valables et lectures périmées.

    Un passage déplacé dans son fichier est suivi ; un passage modifié rend la lecture périmée, donc absente des
    documents jusqu'à une relecture.
    """
    cache: dict[str, list[str] | None] = {}

    def lines_of(path: str) -> list[str] | None:
        if path not in cache:
            data = read(path)
            cache[path] = None if data is None else _lines(data)
        return cache[path]

    fresh, stale = [], []
    for note in notes:
        if note.review == "rejected":
            continue
        refs: list[str] = []
        for (path, start, end), digest in zip(note.ranges(), note.digests, strict=False):
            lines, size = lines_of(path), end - start + 1
            if lines is None:
                break
            at = start if _digest(lines[start - 1 : end]) == digest else next(
                (i + 1 for i in range(len(lines) - size + 1) if _digest(lines[i : i + size]) == digest), None)
            if at is None:
                break
            refs.append(f"{path}:{at}-{at + size - 1}" if size > 1 else f"{path}:{at}")
        if refs and len(refs) == len(note.evidence):
            fresh.append(note.model_copy(update={"evidence": refs}))
        else:
            stale.append(note)
    return fresh, stale


def overlaps(note: CodeNote, path: str, start: int, end: int) -> bool:
    return any(p == path and s <= end and start <= e for p, s, e in note.ranges())


def find_note(notes: Iterable[CodeNote], kind: str, *, names: Iterable[str] = (), ref: str = "") -> CodeNote | None:
    """La lecture qui porte sur ce symbole, cette route ou ces lignes ; un nom exact l'emporte sur un recouvrement."""
    wanted = {_squash(n).casefold() for n in names if n}
    pool = [n for n in notes if n.kind == kind]
    if hit := next((n for n in pool if n.subject.casefold() in wanted), None):
        return hit
    try:
        path, start, end = parse_ref(ref)
    except ValueError:
        return None
    return next((n for n in pool if overlaps(n, path, start, end)), None)


# --- Rendu -----------------------------------------------------------------------------------------
def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def level_of(note: CodeNote) -> str:
    """Niveau d'information d'une lecture : ce qu'un LLM affirme ne devient un fait qu'une fois validé par une personne."""
    return "deduction" if note.certainty == "fact" and note.review != "validated" else note.certainty


def trust_of(note: CodeNote) -> str:
    said = CERTAINTY_FR[note.certainty]
    return f"{said}, validé par {note.reviewer}" if note.review == "validated" else said


def _refs(note: CodeNote) -> str:
    return ", ".join(f"`{e}`" for e in note.evidence)


def notes_banner(notes: Sequence[CodeNote]) -> str:
    readers = sorted({n.reader for n in notes if n.reader})
    done = sum(n.review == "validated" for n in notes)
    state = "toutes validées par une personne" if done == len(notes) else f"{done} validée(s) par une personne sur {len(notes)}"
    return (f"_Interprété par un LLM{' (' + ', '.join(readers) + ')' if readers else ''} à partir du code. Les lignes citées ont été vérifiées ; "
            f"le sens reste à valider : {state}._")


def notes_table(notes: Iterable[CodeNote]) -> list[str]:
    rows = [f"| **{_cell(n.subject)}** | {_cell(n.statement)} | {_cell(trust_of(n))} | {_refs(n)} |" for n in notes]
    return ["| Sujet | Lecture | Certitude | Preuve |", "|---|---|---|---|", *rows, ""] if rows else []


def stale_line(stale: Sequence[CodeNote], kinds: Sequence[str]) -> list[str]:
    gone = [n.subject for n in stale if n.kind in kinds]
    return [f"Lectures retirées parce que le code cité a changé, à refaire : {', '.join(gone[:8])}{'…' if len(gone) > 8 else ''}.", ""] if gone else []


def folder_notes(folder: str | Path, source_path: str | Path | None = None) -> list[CodeNote]:
    """Lectures d'un dossier de sortie, revérifiées sur le code quand la source est connue."""
    from .project import current_project, load_project

    project = current_project()
    if project is None and source_path is not None:
        project = load_project(source_path, output_dirs=(Path(folder),))
    return project.code_notes if project else without_dismissed(n for n in load_notes(folder) if n.review != "rejected")


def render_notes(notes: Sequence[CodeNote], kinds: Sequence[str], *, level: int = 3, banner: bool = True) -> list[str]:
    """Lectures en Markdown, groupées par nature. Vide quand il n'y en a pas : le document sans LLM ne change pas."""
    kept = [n for n in notes if n.kind in kinds]
    if not kept:
        return []
    out = [notes_banner(kept), ""] if banner else []
    for kind in kinds:
        group = sorted((n for n in kept if n.kind == kind), key=lambda n: n.subject.casefold())
        if not group:
            continue
        out += [f"{'#' * level} {KIND_TITLES[kind]}", ""]
        if kind == "flow":
            # Un formulaire affiché tient sur une ligne ; le déroulé est gardé pour les traitements qui en ont un.
            brief = [n for n in group if len(n.steps) < 3]
            for n in (n for n in group if len(n.steps) >= 3):
                out += [f"**{n.subject}** : {n.statement} ({trust_of(n)} ; {_refs(n)})", ""]
                out += [f"- **Avant :** {n.preconditions}"] if n.preconditions else []
                out += [f"- **Étape {i}.** {s}" for i, s in enumerate(n.steps, 1)]
                out += [f"- **En erreur :** {n.errors}"] if n.errors else []
                out += [f"- **Après :** {n.postconditions}"] if n.postconditions else []
                out.append("")
            out += notes_table(brief)
        else:
            out += notes_table(group)
    return out


__all__ = ["CONCEPTS", "DOCUMENT_KINDS", "KIND_TITLES", "NOTES_FILENAME", "QUALITIES", "READ_FIRST", "CodeNote", "check_note", "current_notes", "find_note", "folder_notes", "level_of", "load_notes", "note_id", "notes_banner", "notes_table",
           "overlaps", "parse_ref", "record_notes", "render_notes", "review_notes", "save_notes", "stale_line", "trust_of"]
