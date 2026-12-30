"""Place dans chaque chapitre du DAT ce qu'un LLM a compris en lisant le code.

Une lecture ne devient jamais un fait déclaré : elle reste `INFERRED`, avec les lignes qui la fondent et, s'il y en a
une, la validation d'une personne. Sans lecture, le modèle ne change pas.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from myarchitec.common.code_notes import CONCEPTS, DOCUMENT_KINDS, CodeNote, notes_banner, trust_of

from .models import (
    AdrEntry,
    ArchitectureKnowledgeModel,
    ChapterReading,
    ConfidenceLevel,
    ContainerBlock,
    ContradictionRecord,
    DeploymentReading,
    ExternalSystem,
    FactQualification,
    FlowScenario,
    Provenance,
    QualifiedFact,
    ReadingState,
    SuggestedAnswer,
)

# Au-delà, un chapitre redevient une liste : le surplus reste dans la section des lectures.
MAX_ADRS = 6
MAX_SCENARIOS = 4
# Natures écrites telles quelles dans un chapitre, avec le nombre de lectures qu'il accepte.
_CHAPTER_MAX = {"purpose": 3, "usecase": 8, "constraint": 6, "exchange": 12, "data": 8, "concept": 10, "security": 6, "error": 6, "quality": 8, "operation": 6, "risk": 8, "term": 30}
# Chapitres qui n'ont presque rien à dire sans lecture. Le 3 n'y est pas : une application peut n'appeler aucun système externe.
_CHAPTER_KINDS: dict[int, tuple[str, ...]] = {
    1: ("purpose", "usecase"), 2: ("constraint",), 4: ("strategy",), 5: ("component", "exchange", "data"), 6: ("scenario",), 8: ("concept",), 9: ("decision",), 10: ("quality",), 12: ("term",),
}


def block_named(name: str, blocks: Sequence[str]) -> str | None:
    """Le bloc désigné par un nom complet, ou par sa fin (`genai-service` pour `petclinic-genai-service`)."""
    wanted = name.strip("` ").casefold()
    exact = [b for b in blocks if b.casefold() == wanted]
    close = exact or [b for b in blocks if len(wanted) > 3 and b.casefold().endswith(("-" + wanted, "_" + wanted, "." + wanted, "/" + wanted))]
    return close[0] if len(close) == 1 else None


def short_ref(ref: str) -> str:
    """Projet et fichier suffisent à lire un tableau ; `dat-knowledge.json` garde le chemin entier."""
    parts = ref.split("/")
    return f"{parts[0]}/…/{parts[-1]}" if len(parts) > 3 else ref


def proof(trust: str, refs: Sequence[str]) -> str:
    return f"{trust} : {', '.join(f'`{short_ref(r)}`' for r in refs)}"


def _of(notes: Sequence[CodeNote], kind: str) -> list[CodeNote]:
    # Une lecture validée par une personne passe avant les autres ; l'ordre d'enregistrement départage.
    return sorted((n for n in notes if n.kind == kind), key=lambda n: n.review != "validated")


def _role_notes(notes: Sequence[CodeNote], blocks: Sequence[str]) -> dict[str, CodeNote]:
    """Pour chaque bloc, la lecture de son rôle ; à défaut, celle de l'objet de cette partie de l'application."""
    out: dict[str, CodeNote] = {}
    for kind in ("component", "purpose"):
        for n in _of(notes, kind):
            block = block_named(n.subject, blocks) or (blocks[0] if len(blocks) == 1 and kind == "purpose" else None)
            if block:
                out.setdefault(block, n)
    return out


def _adr_notes(notes: Sequence[CodeNote]) -> list[CodeNote]:
    """Un choix de conception devient une proposition d'ADR quand il dit son contexte et ses conséquences."""
    return [n for n in _of(notes, "decision") if n.preconditions and n.postconditions][:MAX_ADRS]


def _chapter_notes(notes: Sequence[CodeNote], blocks: Sequence[str]) -> list[CodeNote]:
    # Sur plusieurs blocs, l'objet d'une partie est le rôle d'un bloc : il est déjà dit au chapitre 5.
    roles = {n.id for n in _role_notes(notes, blocks).values()} if len(blocks) > 1 else set()
    return [n for kind, most in _CHAPTER_MAX.items() for n in [n for n in _of(notes, kind) if n.id not in roles][:most]]


def chapter_readings(notes: Sequence[CodeNote], blocks: Sequence[str]) -> list[ChapterReading]:
    return [ChapterReading(kind=n.kind, title=n.subject, text=n.statement, covers=n.covers, before=n.preconditions, after=n.postconditions, limits=n.errors, trust=trust_of(n), evidence_refs=n.evidence)
            for n in _chapter_notes(notes, blocks)]


def reading_state(notes: Sequence[CodeNote], containers: Sequence[ContainerBlock]) -> ReadingState:
    """Ce que la lecture n'a pas encore couvert : un chapitre court doit dire s'il l'est faute de matière ou faute de lecture."""
    used = [n for n in notes if n.kind in DOCUMENT_KINDS["dat"]]
    kinds = {n.kind for n in used}
    blocks = [c.name for c in containers]
    told = _role_notes(notes, blocks)
    chapters = [i for i, wanted in _CHAPTER_KINDS.items() if not kinds & set(wanted)]
    silent = [b for b in blocks if b not in told] if used else []
    return ReadingState(state="none" if not used else "partial" if chapters or silent else "complete", chapters_without_reading=chapters, blocks_without_role=silent, readers=notes_banner(used).strip("_") if used else "")


def placed_notes(notes: Sequence[CodeNote], blocks: Sequence[str]) -> set[str]:
    """Lectures déjà dites dans leur chapitre : les répéter plus loin n'apprend rien."""
    return {n.id for n in (*_role_notes(notes, blocks).values(), *_adr_notes(notes), *_of(notes, "external"), *_of(notes, "strategy"),
                           *_of(notes, "deployment"), *_chapter_notes(notes, blocks), *_of(notes, "answer"), *_of(notes, "contradiction"),
                           *_of(notes, "scenario")[:MAX_SCENARIOS])}


def describe_blocks(containers: Sequence[ContainerBlock], notes: Sequence[CodeNote]) -> None:
    for name, note in _role_notes(notes, [c.name for c in containers]).items():
        for c in containers:
            if c.name == name:
                c.responsibility, c.reading = f"{note.statement} Sans lui : {note.errors}" if note.errors else note.statement, proof(trust_of(note), note.evidence)


def external_systems(notes: Sequence[CodeNote], blocks: Sequence[str]) -> list[ExternalSystem]:
    return [ExternalSystem(name=n.subject, role=n.statement, callers=list(dict.fromkeys(block_named(c, blocks) or (blocks[0] if len(blocks) == 1 else c) for c in n.covers)),
                           exchanged=n.preconditions, outage=n.errors, trust=trust_of(n), evidence_refs=n.evidence)
            for n in _of(notes, "external")]


def scenarios(notes: Sequence[CodeNote]) -> list[FlowScenario]:
    return [FlowScenario(name=n.subject, description=n.statement, participants=n.covers, steps=n.steps, errors=n.errors, trust=trust_of(n), evidence_refs=n.evidence)
            for n in _of(notes, "scenario")[:MAX_SCENARIOS]]


def strategy_facts(notes: Sequence[CodeNote], now: str) -> list[QualifiedFact]:
    return [QualifiedFact(fact_id=n.id.removeprefix("N-"), domain="strategy", label=n.subject, value=n.statement, qualification=FactQualification.INFERRED,
                          confidence=ConfidenceLevel.MEDIUM if n.review == "validated" else ConfidenceLevel.LOW,
                          provenance=Provenance(source=trust_of(n), source_type="ai", observed_at=now, evidence_refs=n.evidence))
            for n in _of(notes, "strategy")]


def proposed_adrs(notes: Sequence[CodeNote], known: Sequence[AdrEntry], since: Callable[[Sequence[str]], str] = lambda _refs: "") -> list[AdrEntry]:
    """Propositions tirées des lectures. L'identifiant vient du sujet : il ne change pas d'une génération à l'autre."""
    titles = {a.title.casefold() for a in known}
    return [AdrEntry(adr_id=f"ADR-LLM-{n.id[-8:-4]}", title=n.subject, status="PROPOSED_TO_CONFIRM", decision=n.statement, qualification=FactQualification.INFERRED,
                     source_ref=", ".join(n.evidence), context=n.preconditions, consequences=n.postconditions, considered_options=n.covers, trust=trust_of(n), since=since(n.evidence))
            for n in _adr_notes(notes) if n.subject.casefold() not in titles]


def deployment_readings(notes: Sequence[CodeNote]) -> list[DeploymentReading]:
    return [DeploymentReading(title=n.subject, text=n.statement, workloads=n.covers, gap=n.errors, trust=trust_of(n), evidence_refs=n.evidence) for n in _of(notes, "deployment")]


def suggested_answers(notes: Sequence[CodeNote]) -> list[SuggestedAnswer]:
    """Une proposition par question ; celle qu'une personne a validée l'emporte."""
    first: dict[str, CodeNote] = {}
    for n in _of(notes, "answer"):
        first.setdefault(n.covers[0], n)
    return [SuggestedAnswer(topic=t, answer=n.statement, to_confirm=n.preconditions, trust=trust_of(n), evidence_refs=n.evidence) for t, n in first.items()]


def contradictions(notes: Sequence[CodeNote]) -> list[ContradictionRecord]:
    return [ContradictionRecord(title=n.subject, claim=n.preconditions, code_says=n.statement, correction=n.postconditions, trust=trust_of(n), evidence_refs=n.evidence)
            for n in _of(notes, "contradiction")]


def carry_read_adrs(model: ArchitectureKnowledgeModel, old: ArchitectureKnowledgeModel) -> int:
    """Une décision humaine sur une ADR proposée par un LLM survit à la génération suivante, même si la lecture a changé depuis."""
    refused = [w for w in old.generation_warnings if w.startswith("ADR ADR-LLM-") and " rejetée par " in w]
    ids = {w.split()[1] for w in refused}
    model.adrs_proposed = [a for a in model.adrs_proposed if a.adr_id not in ids]
    model.generation_warnings += [w for w in refused if w not in model.generation_warnings]
    known = {a.title for a in model.adrs_validated}
    # Un choix tranché se relit dans `architecture-judgment.json` : le reprendre d'ici garderait une décision retirée depuis.
    kept = [a for a in old.adrs_validated if a.trust and a.title not in known and not a.adr_id.startswith("ADR-OPT-")]
    model.adrs_proposed = [a for a in model.adrs_proposed if a.title not in {k.title for k in kept}]
    model.adrs_validated += kept
    return len(kept) + len(refused)


# --- Rendu des chapitres ---------------------------------------------------------------------------
_READ = "_Lu dans le code par un LLM. Les lignes citées sont vérifiées, le sens reste à valider par une personne._"


def _table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    return ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers), *("| " + " | ".join(c.replace("|", "\\|") or "—" for c in row) + " |" for row in rows), ""]


def chapter_markdown(readings: Sequence[ChapterReading]) -> dict[str, str]:
    """Les lectures, rédigées pour le chapitre qui les reçoit. Une clé vide laisse le chapitre comme il était."""
    by: dict[str, list[ChapterReading]] = {}
    for r in readings:
        by.setdefault(r.kind, []).append(r)

    def shown(r: ChapterReading) -> str:
        return proof(r.trust, r.evidence_refs)

    def told(kind: str, title: str, *, after: str = "", limits: str = "") -> list[str]:
        out = [f"### {title}", ""] if by.get(kind) else []
        for r in by.get(kind, ()):
            out += [f"**{r.title}.** {r.text} ({shown(r)})", ""]
            points = [f"- **{after} :** {r.after}"] if after and r.after else []
            points += [f"- **{limits} :** {r.limits}"] if limits and r.limits else []
            out += [*points, ""] if points else []
        return out

    def rows(kind: str, title: str, headers: Sequence[str], cells: Callable[[ChapterReading], Sequence[str]]) -> list[str]:
        return [f"### {title}", "", *_table(headers, [cells(r) for r in by[kind]])] if by.get(kind) else []

    intro = [line for r in by.get("purpose", ()) for line in (f"{r.text} ({shown(r)})", "")]
    concepts: list[str] = []
    for theme, title in CONCEPTS.items():
        for r in (x for x in by.get("concept", ()) if x.covers == [theme]):
            concepts += [f"#### {title}", "", f"{r.text} ({shown(r)})", "", f"- **Limite :** {r.limits}", *([f"- **À respecter :** {r.after}"] if r.after else []), ""]
    chapters = {
        "goals": [*(["### À quoi sert l'application", "", *intro] if intro else []),
                  *rows("usecase", "Ce qu'elle permet de faire", ("Intention", "Ce qui se passe", "Résultat", "Lecture"), lambda r: (f"**{r.title}**", r.text, r.after, shown(r)))],
        "constraints": told("constraint", "Ce que le code impose", after="Conséquence"),
        "blocks": [*rows("exchange", "Échanges entre les blocs", ("Échange", "Ce qui passe, et pourquoi", "En cas d'absence", "Lecture"), lambda r: (f"**{r.title}**", r.text, r.limits, shown(r))),
                   *told("data", "Données : où elles vivent, qui les détient", after="Conséquence", limits="Risque")],
        "concepts": [*(["### Règles communes à tous les blocs", "", *concepts] if concepts else []),
                     *told("security", "Contrôles d'accès relevés", limits="Limite"), *told("error", "Comportement en erreur, traitement par traitement", limits="Limite")],
        "quality": [*rows("quality", "Scénarios de qualité", ("Attribut", "Quand", "Réaction de l'application", "Mesure", "Limite", "Lecture"),
                          lambda r: (f"**{r.covers[0]}**", r.before, r.text, r.after, r.limits, shown(r))), *told("operation", "À savoir pour l'exploiter", limits="Attention")],
        "risks": rows("risk", "Points d'attention lus dans le code", ("Sujet", "Constat", "Conséquence", "Lecture"), lambda r: (f"**{r.title}**", r.text, r.after or r.limits, shown(r))),
        "terms": rows("term", "Vocabulaire métier", ("Terme", "Définition", "Dans le code", "Lecture"), lambda r: (f"**{r.title}**", r.text, ", ".join(f"`{c}`" for c in r.covers), shown(r))),
    }
    return {k: "\n".join([_READ, "", *v]).rstrip() if v else "" for k, v in chapters.items()}


def reading_notice(state: ReadingState | None) -> str:
    """En tête du dossier : qui a lu le code, pourquoi certains chapitres sont courts, et comment les compléter."""
    if state is None:
        return ""
    who = f"**Lecture du code par un LLM.** {state.readers}" if state.readers else ""
    if state.state == "complete":
        return who
    chapters = ", ".join(map(str, state.chapters_without_reading))
    how = "Demander à l'assistant IA de suivre `get_reading_plan`, d'enregistrer ses lectures avec `record_code_notes`, puis de régénérer ce dossier."
    if state.state == "none":
        return f"**Code non lu.** Ce dossier ne contient que ce que l'analyse automatique relève : les chapitres {chapters} restent courts pour cette raison. {how}"
    silent = [f"`{b}`" for b in state.blocks_without_role]
    left = [*([f"rien n'a été lu pour les chapitres {chapters}" if len(state.chapters_without_reading) > 1 else f"rien n'a été lu pour le chapitre {chapters}"] if chapters else []),
            *([f"le rôle de {', '.join(silent[:6])}{f' et de {len(silent) - 6} autres blocs' if len(silent) > 6 else ''} n'est pas expliqué"] if silent else [])]
    return f"{who} **Lecture incomplète :** {' ; '.join(left)}. {how}"
