"""Ce qui manque avant la production, et le report des autres champs vides en annexe.

Un dossier neuf compte plus de cent champs vides. Les mêler tous dans le texte cachait la dizaine de points sans
lesquels l'application ne peut pas passer en production.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import date
import re
from typing import Any

from myarchitec.common.french import count as count_of

from .inputs import DexInput
from .standard import APPROVAL_DOMAINS, MISSING, PROCEDURES, REQUIRED_APPROVALS

ANNEX = "Annexe D. Autres champs à renseigner"
# Restent en place, surlignés : ils portent les points de la liste prioritaire.
_KEEP_SECTIONS = ("3.2 ", "3.4 ", "15.1 ", "15.2 ", "15.4 ")
_KEEP_ROWS = {"Identifiant CMDB", "Responsable applicatif", "Responsable technique", "Criticité", "Critères de retour arrière",
              "Décideur du retour arrière", "Décideur"}
_NONE = "–"


def _some(values: Sequence[str], most: int = 4) -> str:
    return ", ".join(values[:most]) + (f" et {count_of(len(values) - most, 'autre')}" if len(values) > most else "")


def priorities(d: DexInput, quality: dict[str, Any], drafted_procedures: Collection[str] = (), drafted_incidents: Collection[str] = ()) -> list[dict[str, Any]]:
    """Points à traiter avant la production, bloquants d'abord : ``{what, detail, key, section, blocking, required}``."""
    out: list[dict[str, Any]] = []
    blocking = list(quality["blocking"])
    missing = {g["key"]: g["missing"] for g in quality["grid"]}

    def add(what: str, detail: str, key: str, section: str, blocks: bool = False) -> None:
        out.append({"what": what, "detail": detail, "key": key, "section": section, "blocking": blocks, "required": blocks})

    def take(pattern: str) -> list[str]:
        found = [b for b in blocking if re.search(pattern, b)]
        blocking[:] = [b for b in blocking if b not in found]
        return found

    if found := take(r"^Secret écrit en clair"):
        add("Retirer les secrets écrits en clair", _some([m[0] for b in found if (m := re.search(r"`[^`]+`", b))]), "manifestes", "8.2", True)
    if found := take(r"^Image sans version fixe|version `latest`"):
        add("Fixer la version de ce qui part en production", _some([m[0] for b in found if (m := re.search(r"`[^`]+`", b))]), "manifestes, `artifacts`", "7.1", True)
    absent = {b[:7]: b for b in take(r"^OPS-\d{3} ")}
    titles = {p.id: p.title for p in PROCEDURES}
    for what, ids in (("Rédiger démarrage, arrêt et contrôle", ("OPS-001", "OPS-002", "OPS-003", "OPS-004")),
                      ("Rédiger déploiement et retour arrière", ("OPS-005", "OPS-006")),
                      ("Rédiger les procédures de crise", ("OPS-010", "OPS-013", "OPS-014", "OPS-020"))):
        if mine := [i for i in ids if i in absent]:
            add(what, " ; ".join(f"{i} {titles[i].lower()}" + (" (incomplète)" if "incomplète" in absent[i] else "") for i in mine)
                + (f" ; brouillon à relire et tester pour {', '.join(ready)}" if (ready := [i for i in mine if i in drafted_procedures]) else ""), "`procedures`", "21", True)
    if take(r"^Aucune restauration réussie"):
        add("Tester une restauration", "Un essai réussi depuis moins d'un an", "`continuity.tests`", "15.4", True)
    for other in blocking:
        add("Lever un point bloquant", other, "", "22.2", True)

    def lacking(criterion: str, *patterns: str) -> list[str]:
        return [x for x in missing.get(criterion, []) if any(re.search(p, x) for p in patterns)]

    if found := lacking("architecture", "CMDB", "Criticité", "Responsables", r"^Contact N\d"):
        support = [x.split()[1] for x in found if x.startswith("Contact")]
        add("Nommer les responsables et le support", ", ".join([x for x in found if not x.startswith("Contact")] + ([f"support {', '.join(support)}"] if support else [])),
            "`identity`, `contacts`", "3.1, 3.2")
    if found := lacking("inventaire", "hébergement", "production", "^Fiche"):
        add("Décrire la production", _some(found), "`environments`, `clusters`, `machines`", "5")
    if lacking("deploiement", "retour arrière$"):
        add("Fixer les critères et le décideur du retour arrière", "Quand revenir en arrière, et qui en décide", "`deployment`", "7.3")
    if found := [*lacking("reprise", "^(RTO|RPO|MTPD)$"), *lacking("sauvegarde", "^Politique")]:
        add("Fixer les objectifs de reprise et les sauvegardes", _some(found), "`continuity`", "15")
    if found := lacking("supervision", "^MON-", "logs", "Tableaux"):
        add("Rendre la supervision utilisable", _some([x.split(" : ")[0] for x in found]), "`monitoring`", "14")
    if found := missing.get("incidents") and lacking("incidents", "^Fiche"):
        add("Écrire les fiches d'incident", _some([x.removeprefix("Fiche « ").removesuffix(" »") for x in found], 3)
            + (f" ; {len(drafted_incidents)} brouillon{'s' if len(drafted_incidents) > 1 else ''} à relire et tester" if drafted_incidents else ""), "`incidents`", "16")
    approved = {a.domain for a in d.document.approvals if a.status == "valide" and a.validator and isinstance(a.date, date)}
    if left := [APPROVAL_DOMAINS[x] for x in REQUIRED_APPROVALS if x not in approved]:
        add("Obtenir les validations signées", ", ".join(left), "`document`", "3.4")
        out[-1]["required"] = True  # sans être une non-conformité, il manque au « prêt pour la production »
    return out


def _split_label(text: str) -> tuple[str, bool]:
    """``Libellé : <à renseigner>`` : le libellé, et vrai si rien d'autre n'est dit."""
    m = re.fullmatch(rf"(?:- )?(.+?) ?: {re.escape(MISSING)}\.?", text)
    return (m[1], True) if m else (text, False)


def _row(cells: Sequence[str]) -> str:
    return "| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |"


def _table(block: list[str]) -> tuple[list[str], list[str], int]:
    """Tableau sans ses colonnes et ses lignes vides : ``(lignes, champs reportés, nombre)``."""
    from myarchitec.daa.blocks import split_cells  # import tardif : ``daa`` charge ``report_mcp``, qui charge les schémas du DEX

    head, rows = split_cells(block[0]), [split_cells(x) for x in block[2:]]
    kept = [r for r in rows if r[0] in _KEEP_ROWS]
    count = sum(MISSING in c for r in rows if r not in kept for c in r)
    if not count:
        return block, [], 0
    if len(head) == 2:
        gone = [r[0] for r in rows if r not in kept and r[1] == MISSING]
        rest = [[c if r in kept else c.replace(MISSING, _NONE) for c in r] for r in rows if r[0] not in gone]
        partial = [r[0] for r in rows if r not in kept and MISSING in r[1] and r[1] != MISSING]
        lines = [_row(head), "|---|---|", *map(_row, rest)] if rest else ["_Rien n'est encore renseigné : voir l'annexe D._"]
        return lines, [_plain(x) for x in (*gone, *partial)], count
    # Avec une seule ligne, une colonne vide ne se distingue pas d'une cellule vide : la structure reste.
    empty = [i for i in range(1, len(head)) if len(rows) > 1 and not kept and all(r[i] == MISSING for r in rows)]
    fields = [f"{', '.join(head[i] for i in empty)} ({len(rows)} lignes)"] if empty else []
    for r in rows:
        if r not in kept and (cols := [head[i] for i, c in enumerate(r) if MISSING in c and i not in empty]):
            fields.append(f"{_plain(r[0]) if r[0] != MISSING else 'Ligne'} ({', '.join(cols)})")
    cols = [i for i in range(len(head)) if i not in empty]
    body = [_row([r[i] if r in kept else r[i].replace(MISSING, _NONE) for i in cols]) for r in rows]
    return [_row([head[i] for i in cols]), "|" + "---|" * len(cols), *body], fields, count


def _plain(text: str) -> str:
    return text.replace("**", "").replace("`", "")


def defer(title: str, body: list[str]) -> tuple[list[str], list[tuple[str, list[str], int]]]:
    """Retire les champs vides secondaires d'une rubrique : ``(texte, [(rubrique, champs, nombre)])``."""
    out: list[str] = []
    found: list[tuple[str, list[str], int]] = []
    where, start, code, i = title, 0, False, 0

    def note(fields: list[str], count: int) -> None:
        if fields:
            if found and found[-1][0] == where:
                found[-1] = (where, [*found[-1][1], *fields], found[-1][2] + count)
            else:
                found.append((where, fields, count))

    def close() -> None:
        # Une sous-rubrique vidée de tout son contenu renvoie à l'annexe.
        if start and found and found[-1][0] == where and not any(x.strip() for x in out[start:]):
            out.extend(["_À renseigner : voir l'annexe D._", ""])

    while i < len(body):
        line = body[i]
        if line.startswith("```"):
            code = not code
        if code or MISSING not in line and not line.startswith(("### ", "|")) or where.startswith(_KEEP_SECTIONS) and not line.startswith("### "):
            if line or not out or out[-1]:  # une ligne retirée ne laisse pas deux blancs
                out.append(line)
            i += 1
        elif line.startswith("### "):
            close()
            where = line[4:]
            out.append(line)
            start = len(out)
            i += 1
        elif line.startswith("|"):
            end = next((j for j in range(i, len(body)) if not body[j].startswith("|")), len(body))
            lines, fields, count = _table(body[i:end])
            out += lines
            note(fields, count)
            i = end
        else:
            label, alone = _split_label(line)
            if label in _KEEP_ROWS:
                out.append(line)
            else:
                note([_plain(label if alone else line.removeprefix("- ").split(" : ")[0])], line.count(MISSING))
                if not alone:
                    out.append(line.replace(MISSING, _NONE))
            i += 1
    close()
    return out, found
