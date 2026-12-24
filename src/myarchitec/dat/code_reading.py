"""Place dans chaque chapitre du DAT ce qu'un LLM a compris en lisant le code.

Une lecture ne devient jamais un fait déclaré : elle reste `INFERRED`, avec les lignes qui la fondent et, s'il y en a
une, la validation d'une personne. Sans lecture, le modèle ne change pas.
"""

from __future__ import annotations

from collections.abc import Sequence

from myarchitec.common.code_notes import CodeNote, trust_of

from .models import (
    AdrEntry,
    ArchitectureKnowledgeModel,
    ConfidenceLevel,
    ContainerBlock,
    ContradictionRecord,
    DeploymentReading,
    ExternalSystem,
    FactQualification,
    FlowScenario,
    Provenance,
    QualifiedFact,
    SuggestedAnswer,
)

# Au-delà, un chapitre redevient une liste : le surplus reste dans la section des lectures.
MAX_ADRS = 6
MAX_SCENARIOS = 4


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


def placed_notes(notes: Sequence[CodeNote], blocks: Sequence[str]) -> set[str]:
    """Lectures déjà dites dans leur chapitre : les répéter plus loin n'apprend rien."""
    return {n.id for n in (*_role_notes(notes, blocks).values(), *_adr_notes(notes), *_of(notes, "external"), *_of(notes, "strategy"),
                           *_of(notes, "deployment"), *_of(notes, "answer"), *_of(notes, "contradiction"),
                           *_of(notes, "scenario")[:MAX_SCENARIOS])}


def describe_blocks(containers: Sequence[ContainerBlock], notes: Sequence[CodeNote]) -> None:
    for name, note in _role_notes(notes, [c.name for c in containers]).items():
        for c in containers:
            if c.name == name:
                c.responsibility, c.reading = note.statement, proof(trust_of(note), note.evidence)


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


def proposed_adrs(notes: Sequence[CodeNote], known: Sequence[AdrEntry]) -> list[AdrEntry]:
    """Propositions tirées des lectures. L'identifiant vient du sujet : il ne change pas d'une génération à l'autre."""
    titles = {a.title.casefold() for a in known}
    return [AdrEntry(adr_id=f"ADR-LLM-{n.id[-8:-4]}", title=n.subject, status="PROPOSED_TO_CONFIRM", decision=n.statement, qualification=FactQualification.INFERRED,
                     source_ref=", ".join(n.evidence), context=n.preconditions, consequences=n.postconditions, considered_options=n.covers, trust=trust_of(n))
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
    kept = [a for a in old.adrs_validated if a.trust and a.title not in known]
    model.adrs_proposed = [a for a in model.adrs_proposed if a.title not in {k.title for k in kept}]
    model.adrs_validated += kept
    return len(kept) + len(refused)
