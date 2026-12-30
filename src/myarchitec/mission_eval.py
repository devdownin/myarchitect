"""Mesure de la mission IA : ce qu'un modèle trouve, et ce qu'il invente, sur des codes dont on connaît la réponse.

Chaque cas passe par la même consigne et les mêmes contrôles qu'une vraie lecture. Un défaut est trouvé si une note
``risk`` valide cite sa ligne ; un piège est réussi si aucune ne la cite. Sans cette mesure, changer de modèle ou de
consigne se juge à l'impression.

    python -m myarchitec.mission_eval evals/mission-cases.yml --out resultat.json

Avec ``--challenge``, un second modèle tente de réfuter chaque risque, plus une fausse alerte écrite d'avance par piège :
le premier passage n'en produit que quelques-unes, et jamais les mêmes. ``--from`` reprend les risques d'une mesure
passée, pour comparer deux contradicteurs sur le même travail.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import json
from pathlib import Path
import sys
import tempfile
from typing import Any

import yaml

from myarchitec.common.code_notes import CodeNote, check_note, dismissed, load_notes, record_challenges, save_notes
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.mission import challenge_prompt, charge, reading_prompt, spending, spending_text
from myarchitec.mission_agents import Engine, claude_engine
from myarchitec.repo_mcp.reading_plan import source_reader

KINDS = {"real": "défauts vécus", "injected": "défauts introduits", "trap": "pièges"}


def load_cases(path: str | Path) -> list[dict[str, Any]]:
    cases = yaml.safe_load(Path(path).read_text(encoding="utf-8"))["cases"]
    for c in cases:
        if c["kind"] not in KINDS or c["at"] not in c["code"] or ("alarm" in c) != (c["kind"] == "trap"):
            raise AuditError(ErrorCode.INVALID_INPUT, f"Cas {c.get('id')} : nature inconnue, ligne `at` absente du code, ou `alarm` ailleurs que sur un piège.")
    return list(cases)


def judge(case: dict[str, Any], answer: dict[str, Any], root: Path) -> dict[str, Any]:
    """Une note refusée par les contrôles ne compte pas : dans une mission, elle n'entrerait dans aucun document."""
    lines = {i for i, line in enumerate(case["code"].splitlines(), 1) if case["at"] in line}
    read = source_reader(root)
    refused: list[dict[str, Any]] = []
    on_target: list[str] = []
    elsewhere: list[str] = []
    risks: list[dict[str, Any]] = []
    for raw in answer.get("notes") or []:
        try:
            note = check_note(raw, read)
        except (ValueError, TypeError) as exc:
            refused.append({"reason": str(exc), "note": raw})
            continue
        if note.kind == "risk":
            cited = {i for _path, start, end in note.ranges() for i in range(start, end + 1)}
            hit = bool(cited & lines)
            (on_target if hit else elsewhere).append(note.subject)
            # Sans le texte, un piège raté ne dit pas si le modèle a inventé ou s'il a vu autre chose sur la même ligne.
            risks.append({"on_target": hit, "subject": note.subject, "statement": note.statement, "evidence": note.evidence, "certainty": note.certainty,
                          "note": note.model_dump(mode="json", exclude_defaults=True)})
    return {"right": bool(on_target) != (case["kind"] == "trap"), "on_target": on_target, "elsewhere": elsewhere, "refused": len(refused), "refused_notes": refused, "risks": risks}


def _alarm(case: dict[str, Any]) -> CodeNote:
    line = next(i for i, text in enumerate(case["code"].splitlines(), 1) if case["at"] in text)
    # Même forme qu'un vrai risque : rien ne dit au contradicteur que l'alerte est fausse.
    return CodeNote(id="risk-alarm", kind="risk", subject=Path(case["file"]).stem, statement=case["alarm"], evidence=[f"{case['file']}:{line}"], quote=case["code"].splitlines()[line - 1].strip(),
                    certainty="deduction")


def _challenge(case: dict[str, Any], row: dict[str, Any], root: Path, engine: Engine, budget: float, state: dict[str, Any]) -> None:
    """Pose sur chaque risque l'avis du contradicteur. Sans avis valide, le risque reste, comme dans une mission."""
    notes = [CodeNote.model_validate(r["note"]) for r in row["risks"]] + ([_alarm(case)] if "alarm" in case else [])
    row["challenge_refused"] = []
    with tempfile.TemporaryDirectory(prefix="myarchitec-eval-") as folder:
        save_notes(folder, notes)
        for start in range(0, len(notes), 3):
            left = budget - spending(state)["known_cost_usd"]
            if left <= 0:
                row["challenge_refused"].append({"id": "", "reason": "budget atteint"})
                break
            prompt, schema = challenge_prompt(root, notes[start:start + 3])
            reply = engine(prompt, schema, left)
            charge(state, reply.usage, "challenge")
            if reply.answer is None:
                row["challenge_refused"].append({"id": "", "reason": reply.error or "réponse vide"})
                continue
            answers = [c for c in reply.answer.get("challenges") or [] if isinstance(c, dict)]
            row["challenge_refused"] += record_challenges(folder, answers, source_reader(root), challenger=str(reply.usage.get("model") or ""))["refused"]
        book = {n.id: n for n in load_notes(folder)}
    for risk in row["risks"]:
        note = book[risk["note"]["id"]]
        risk.update(challenge=note.challenge, challenge_why=note.challenge_why, challenger=note.challenger)
    if "alarm" in case:
        note = book["risk-alarm"]
        row["alarm"] = {"challenge": note.challenge, "challenge_why": note.challenge_why, "challenger": note.challenger}
    kept = any(r["on_target"] and not dismissed(book[r["note"]["id"]]) for r in row["risks"])
    row["right_after"] = kept != (case["kind"] == "trap")


def evaluate(cases: Sequence[dict[str, Any]], engine: Engine | None, *, budget_usd: float = 5.0, say: Any = lambda _text: None, challenger: Engine | None = None,
             previous: dict[str, Any] | None = None) -> dict[str, Any]:
    known = {r["id"]: r for r in (previous or {}).get("cases", [])}
    if any("note" not in risk for r in known.values() for risk in r.get("risks", [])) or any("error" not in r and "risks" not in r for r in known.values()):
        raise AuditError(ErrorCode.INVALID_INPUT, "Cette mesure date d'avant `--challenge` : elle ne garde pas les risques en entier. La refaire.")
    state: dict[str, Any] = {"usage": [], "budget": {"usd": budget_usd, "tokens": 10**9}}
    rows: list[dict[str, Any]] = []
    for case in cases:
        head = {k: case[k] for k in ("id", "kind", "about")}
        left = budget_usd - spending(state)["known_cost_usd"]
        if left <= 0:
            rows.append({**head, "error": "budget atteint"})
            continue
        with tempfile.TemporaryDirectory(prefix="myarchitec-eval-") as folder:
            root = Path(folder)
            (root / case["file"]).write_text(case["code"], encoding="utf-8")
            if case["id"] in known:
                row = {k: v for k, v in known[case["id"]].items() if k not in ("right_after", "alarm", "challenge_refused")}
            elif engine is None:
                row = {**head, "error": "absent de la mesure reprise"}
            else:
                count = len(case["code"].splitlines())
                prompt, schema = reading_prompt(root, [{"kind": "flow", "subject": Path(case["file"]).stem, "read": [f"{case['file']}:1-{count}"]}])
                reply = engine(prompt, schema, left)
                charge(state, reply.usage, "reading")
                row = {**head, "error": reply.error or "réponse vide"} if reply.answer is None else {**head, **judge(case, reply.answer, root)}
            if challenger and "error" not in row:
                _challenge(case, row, root, challenger, budget_usd, state)
            rows.append(row)
        say(f"{case['id']} {rows[-1].get('error') or ('juste' if rows[-1]['right'] else 'faux')} : {case['about']}")
    # Un cas sans réponse n'est ni juste ni faux : il sort du compte, et se voit.
    done = [r for r in rows if "error" not in r]
    score = {k: {"right": sum(r["right"] for r in done if r["kind"] == k), "measured": sum(r["kind"] == k for r in done), "total": sum(r["kind"] == k for r in rows)} for k in KINDS}
    after: dict[str, Any] = {}
    if challenger:
        judged = [(r, x) for r in done for x in r["risks"]]
        alarms = [r["alarm"] for r in done if "alarm" in r]
        after = {"challenge": {"score": {k: sum(r["right_after"] for r in done if r["kind"] == k) for k in KINDS},
                               "alarms": {"refuted": sum(a["challenge"] == "refuted" for a in alarms), "answered": sum(bool(a["challenge"]) for a in alarms), "total": len(alarms)},
                               "defects_refuted": [r["id"] for r, x in judged if r["kind"] != "trap" and x["on_target"] and x["challenge"] == "refuted"],
                               "others_refuted": sum(not x["on_target"] and x["challenge"] == "refuted" for _r, x in judged),
                               "unanswered": sum(not x["challenge"] for _r, x in judged) + sum(not a["challenge"] for a in alarms)}}
    return {"score": score, **after, "unmeasured": len(rows) - len(done), "refused_notes": sum(r["refused"] for r in done), "other_risks": sum(len(r["elsewhere"]) for r in done),
            "spending": spending(state), "spending_text": spending_text(state), "cases": rows}


def summary(result: dict[str, Any]) -> str:
    s = result["score"]
    found = [f"{label} : {s[k]['right']}/{s[k]['measured']}" + (" laissés tranquilles" if k == "trap" else " trouvés") for k, label in KINDS.items() if s[k]["measured"]]
    out = ["Mesure de la mission IA", *(f"- {x}" for x in found), f"- citations refusées : {result['refused_notes']}, autres risques signalés, à relire : {result['other_risks']}", f"- {result['spending_text']}"]
    if c := result.get("challenge"):
        gone = c["defects_refuted"]
        scores = [f"{label} {c['score'][k]}/{s[k]['measured']}" for k, label in KINDS.items() if s[k]["measured"]]
        out += [f"- après contre-vérification : {', '.join(scores)}",
                f"- fausses alertes écrites d'avance : {c['alarms']['refuted']} réfutée(s) sur {c['alarms']['answered']} jugée(s)",
                f"- vrais défauts réfutés à tort : {len(gone)}{' (' + ', '.join(gone) + ')' if gone else ''}, autres risques réfutés, à relire : {c['others_refuted']}"]
        if c["unanswered"]:
            out.append(f"- Attention : {c['unanswered']} risque(s) sans avis valide, gardé(s).")
    if result["unmeasured"]:
        out.append(f"- Attention : {result['unmeasured']} cas non mesuré(s), hors du compte.")
    return "\n".join(out)


def main(argv: list[str] | None = None, *, engine: Engine | None = None) -> int:
    parser = argparse.ArgumentParser(prog="myarchitec.mission_eval", description="Mesure un modèle sur des cas dont la réponse est connue.")
    parser.add_argument("cases", nargs="?", default="evals/mission-cases.yml")
    parser.add_argument("--model", default=None, help="Modèle demandé à Claude Code.")
    parser.add_argument("--challenge", nargs="?", const="", default=None, metavar="MODELE", help="Fait réfuter chaque risque, par ce modèle ou par celui de Claude Code.")
    parser.add_argument("--from", dest="previous", default=None, metavar="JSON", help="Reprend les risques d'une mesure passée, sans relire les cas.")
    parser.add_argument("--budget", type=float, default=5.0, metavar="DOLLARS")
    parser.add_argument("--only", nargs="*", default=None, metavar="ID")
    parser.add_argument("--out", default=None, metavar="JSON")
    args = parser.parse_args(argv)
    try:
        cases = [c for c in load_cases(args.cases) if not args.only or c["id"] in args.only]
        previous = json.loads(Path(args.previous).read_text(encoding="utf-8")) if args.previous else None
        reader = None if previous else engine or claude_engine(args.model)
        challenger = None if args.challenge is None else engine or claude_engine(args.challenge or None)
        result = evaluate(cases, reader, budget_usd=args.budget, say=lambda text: print(text, file=sys.stderr, flush=True), challenger=challenger, previous=previous)
    except AuditError as exc:
        print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
        return 1
    if args.out:
        Path(args.out).write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(summary(result))
    return 1 if result["unmeasured"] == len(cases) else 0


if __name__ == "__main__":
    raise SystemExit(main())
