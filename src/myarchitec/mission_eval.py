"""Mesure de la mission IA : ce qu'un modèle trouve, et ce qu'il invente, sur des codes dont on connaît la réponse.

Chaque cas passe par la même consigne et les mêmes contrôles qu'une vraie lecture. Un défaut est trouvé si une note
``risk`` valide cite sa ligne ; un piège est réussi si aucune ne la cite. Sans cette mesure, changer de modèle ou de
consigne se juge à l'impression.

    python -m myarchitec.mission_eval evals/mission-cases.yml --out resultat.json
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

from myarchitec.common.code_notes import check_note
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.mission import charge, reading_prompt, spending, spending_text
from myarchitec.mission_agents import Engine, claude_engine
from myarchitec.repo_mcp.reading_plan import source_reader

KINDS = {"real": "défauts vécus", "injected": "défauts introduits", "trap": "pièges"}


def load_cases(path: str | Path) -> list[dict[str, Any]]:
    cases = yaml.safe_load(Path(path).read_text(encoding="utf-8"))["cases"]
    for c in cases:
        if c["kind"] not in KINDS or c["at"] not in c["code"]:
            raise AuditError(ErrorCode.INVALID_INPUT, f"Cas {c.get('id')} : nature inconnue, ou ligne `at` absente du code.")
    return list(cases)


def judge(case: dict[str, Any], answer: dict[str, Any], root: Path) -> dict[str, Any]:
    """Une note refusée par les contrôles ne compte pas : dans une mission, elle n'entrerait dans aucun document."""
    lines = {i for i, line in enumerate(case["code"].splitlines(), 1) if case["at"] in line}
    read, refused = source_reader(root), 0
    on_target: list[str] = []
    elsewhere: list[str] = []
    risks: list[dict[str, Any]] = []
    for raw in answer.get("notes") or []:
        try:
            note = check_note(raw, read)
        except (ValueError, TypeError):
            refused += 1
            continue
        if note.kind == "risk":
            cited = {i for _path, start, end in note.ranges() for i in range(start, end + 1)}
            hit = bool(cited & lines)
            (on_target if hit else elsewhere).append(note.subject)
            # Sans le texte, un piège raté ne dit pas si le modèle a inventé ou s'il a vu autre chose sur la même ligne.
            risks.append({"on_target": hit, "subject": note.subject, "statement": note.statement, "evidence": note.evidence, "certainty": note.certainty})
    return {"right": bool(on_target) != (case["kind"] == "trap"), "on_target": on_target, "elsewhere": elsewhere, "refused": refused, "risks": risks}


def evaluate(cases: Sequence[dict[str, Any]], engine: Engine, *, budget_usd: float = 5.0, say: Any = lambda _text: None) -> dict[str, Any]:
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
            count = len(case["code"].splitlines())
            prompt, schema = reading_prompt(root, [{"kind": "flow", "subject": Path(case["file"]).stem, "read": [f"{case['file']}:1-{count}"]}])
            reply = engine(prompt, schema, left)
            charge(state, reply.usage, "reading")
            rows.append({**head, "error": reply.error or "réponse vide"} if reply.answer is None else {**head, **judge(case, reply.answer, root)})
        say(f"{case['id']} {rows[-1].get('error') or ('juste' if rows[-1]['right'] else 'faux')} : {case['about']}")
    # Un cas sans réponse n'est ni juste ni faux : il sort du compte, et se voit.
    done = [r for r in rows if "error" not in r]
    score = {k: {"right": sum(r["right"] for r in done if r["kind"] == k), "measured": sum(r["kind"] == k for r in done), "total": sum(r["kind"] == k for r in rows)} for k in KINDS}
    return {"score": score, "unmeasured": len(rows) - len(done), "refused_notes": sum(r["refused"] for r in done), "other_risks": sum(len(r["elsewhere"]) for r in done),
            "spending": spending(state), "spending_text": spending_text(state), "cases": rows}


def summary(result: dict[str, Any]) -> str:
    s = result["score"]
    found = [f"{label} : {s[k]['right']}/{s[k]['measured']}" + (" laissés tranquilles" if k == "trap" else " trouvés") for k, label in KINDS.items() if s[k]["measured"]]
    out = ["Mesure de la mission IA", *(f"- {x}" for x in found), f"- citations refusées : {result['refused_notes']}, autres risques signalés, à relire : {result['other_risks']}", f"- {result['spending_text']}"]
    if result["unmeasured"]:
        out.append(f"- Attention : {result['unmeasured']} cas non mesuré(s), hors du compte.")
    return "\n".join(out)


def main(argv: list[str] | None = None, *, engine: Engine | None = None) -> int:
    parser = argparse.ArgumentParser(prog="myarchitec.mission_eval", description="Mesure un modèle sur des cas dont la réponse est connue.")
    parser.add_argument("cases", nargs="?", default="evals/mission-cases.yml")
    parser.add_argument("--model", default=None, help="Modèle demandé à Claude Code.")
    parser.add_argument("--budget", type=float, default=5.0, metavar="DOLLARS")
    parser.add_argument("--only", nargs="*", default=None, metavar="ID")
    parser.add_argument("--out", default=None, metavar="JSON")
    args = parser.parse_args(argv)
    try:
        cases = [c for c in load_cases(args.cases) if not args.only or c["id"] in args.only]
        result = evaluate(cases, engine or claude_engine(args.model), budget_usd=args.budget, say=lambda text: print(text, file=sys.stderr, flush=True))
    except AuditError as exc:
        print(f"Erreur [{exc.code.value}]: {exc.message}", file=sys.stderr)
        return 1
    if args.out:
        Path(args.out).write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(summary(result))
    return 1 if result["unmeasured"] == len(cases) else 0


if __name__ == "__main__":
    raise SystemExit(main())
