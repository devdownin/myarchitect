"""Brouillons de procédures et de fiches d'incident, écrits par un LLM à partir des manifestes et du code.

Un brouillon ne compte ni dans la note ni dans le verdict : une procédure qu'aucun exploitant n'a relue ni jouée ne vaut
pas une procédure. Pour l'adopter, une personne le recopie dans ``myarchitec.dex.yml``, y met un rôle et le teste.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
import re
from typing import Any

import yaml

from myarchitec.common.code_notes import CodeNote

from .standard import INCIDENTS, PROCEDURES

DRAFTS_FILENAME = "brouillons-dex.yml"
_COMMAND_RE = re.compile(r"`([^`]+)`")


def drafts(notes: Sequence[CodeNote], kind: str, wanted: Collection[str], written: Collection[str]) -> dict[str, CodeNote]:
    """Brouillon par procédure ou scénario applicable, là où personne n'a encore écrit la sienne."""
    out: dict[str, CodeNote] = {}
    for n in (n for n in notes if n.kind == kind):
        for key in n.covers:
            name = key.upper() if kind == "procedure" else key.lower()
            if name in wanted and name not in written:
                out.setdefault(name, n)
    return out


def step_parts(step: str) -> tuple[str, str]:
    """L'action et sa commande : la dernière partie entre accents graves qui ressemble à une commande."""
    commands = [c for c in _COMMAND_RE.findall(step) if " " in c.strip()]
    if not commands:
        return step, ""
    action = step.replace(f"`{commands[-1]}`", "").strip(" :.")
    return (action or "Exécuter la commande"), commands[-1]


def drafts_yaml(procedures: dict[str, CodeNote], incidents: dict[str, CodeNote]) -> str:
    """Les brouillons au format de ``myarchitec.dex.yml``. Le rôle et l'escalade restent vides : seule une personne les connaît."""
    titles = {p.id: p.title for p in PROCEDURES}
    names = {i.key: i.title for i in INCIDENTS}
    data: dict[str, Any] = {}
    if procedures:
        rows = []
        for ident, n in sorted(procedures.items()):
            steps = []
            for action, command in map(step_parts, n.steps):
                steps.append({"action": action, **({"command": command} if command else {})})
            rows.append({"id": ident, "title": titles[ident], "role": "", "preconditions": [n.preconditions] if n.preconditions else [], "steps": steps,
                         "success": n.postconditions, "on_failure": n.errors, "tested_on": ""})
        data["procedures"] = rows
    if incidents:
        data["incidents"] = [{"id": f"INC-{i:03d}", "scenario": key, "title": names[key], "impact": n.statement, "diagnosis": n.steps, "remediation": [], "check": n.postconditions,
                              "escalation": ""} for i, (key, n) in enumerate(sorted(incidents.items()), 1)]
    head = ("# Brouillons écrits par un LLM à partir du dépôt. Aucun n'a été relu ni joué.\n"
            "# Pour en adopter un : le recopier dans myarchitec.dex.yml, le corriger, nommer le rôle ou l'escalade, puis le tester.\n"
            "# Ce fichier n'est pas lu par Argos Architect et il est réécrit à chaque génération.\n")
    return head + yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=140)


__all__ = ["DRAFTS_FILENAME", "drafts", "drafts_yaml", "step_parts"]
