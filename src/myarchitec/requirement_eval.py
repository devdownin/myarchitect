"""Mesure de l'enquête par exigence : 12 petits dépôts dont la conclusion juste est connue.

Une conclusion compte si les contrôles d'une vraie mission l'auraient acceptée. L'erreur grave, « conforme » alors
qu'une ligne montre le contraire, est comptée à part : c'est la seule qui rassure à tort.

    python -m myarchitec.requirement_eval --model MODELE --out resultat.json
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

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.mission import charge, requirement_prompt, spending, spending_text
from myarchitec.mission_agents import Engine, claude_engine
from myarchitec.report_mcp.examination import check_requirement
from myarchitec.report_mcp.requirements import all_requirements


def load_cases(path: str | Path) -> list[dict[str, Any]]:
    cases = yaml.safe_load(Path(path).read_text(encoding="utf-8"))["cases"]
    for c in cases:
        if c["req"] not in all_requirements() or not c["expect"] or not c["files"]:
            raise AuditError(ErrorCode.INVALID_INPUT, f"Cas {c.get('id')} : exigence inconnue, ou `expect` et `files` absents.")
    return list(cases)


def evaluate(cases: Sequence[dict[str, Any]], engine: Engine, *, budget_usd: float = 2.0, say: Any = lambda _text: None) -> dict[str, Any]:
    state: dict[str, Any] = {"usage": [], "budget": {"usd": budget_usd, "tokens": 10**9}}
    rows: list[dict[str, Any]] = []
    for case in cases:
        row: dict[str, Any] = {k: case[k] for k in ("id", "req", "about", "expect")}
        rows.append(row)
        left = budget_usd - spending(state)["known_cost_usd"]
        if left <= 0:
            row["error"] = "budget atteint"
            continue
        with tempfile.TemporaryDirectory(prefix="myarchitec-eval-") as folder:
            root = Path(folder)
            for name, text in case["files"].items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text, encoding="utf-8")
            prompt, schema = requirement_prompt(root, case["req"])
            reply = engine(prompt, schema, left)
            charge(state, reply.usage, "audit")
            answers = [e for e in (reply.answer or {}).get("examinations") or [] if isinstance(e, dict) and e.get("id") == case["req"]]
            if not answers:
                row["error"] = reply.error or "réponse vide"
            else:
                row["answer"] = answers[0]
                said = str(answers[0].get("verdict"))
                row["said"] = f"{said}:{answers[0].get('proposed_status')}" if said == "evidence_found" else said
                try:
                    check_requirement(answers[0], case["req"], root)
                    row["refused"] = ""
                except (ValueError, TypeError) as exc:
                    row["refused"] = str(exc)
                row["right"] = not row["refused"] and row["said"] in case["expect"]
                row["reassures_wrongly"] = not row["refused"] and row["said"] == "evidence_found:compliant" and row["said"] not in case["expect"]
        say(f"{case['id']} {row.get('error') or ('juste' if row['right'] else 'faux')} : {case['about']}")
    done = [r for r in rows if "error" not in r]
    return {"right": sum(r["right"] for r in done), "measured": len(done), "unmeasured": len(rows) - len(done), "refused": sum(bool(r["refused"]) for r in done),
            "reassures_wrongly": [r["id"] for r in done if r["reassures_wrongly"]], "spending": spending(state), "spending_text": spending_text(state), "cases": rows}


def summary(result: dict[str, Any]) -> str:
    wrong = result["reassures_wrongly"]
    out = ["Mesure de l'enquête par exigence", f"- conclusions justes : {result['right']}/{result['measured']}",
           f"- « conforme » à tort : {len(wrong)}{' (' + ', '.join(wrong) + ')' if wrong else ''}", f"- réponses refusées par les contrôles : {result['refused']}", f"- {result['spending_text']}"]
    if result["unmeasured"]:
        out.append(f"- Attention : {result['unmeasured']} cas non mesuré(s), hors du compte.")
    return "\n".join(out)


def main(argv: list[str] | None = None, *, engine: Engine | None = None) -> int:
    parser = argparse.ArgumentParser(prog="myarchitec.requirement_eval", description="Mesure l'enquête par exigence sur des dépôts dont la conclusion est connue.")
    parser.add_argument("cases", nargs="?", default="evals/requirement-cases.yml")
    parser.add_argument("--model", default=None, help="Modèle demandé à Claude Code.")
    parser.add_argument("--budget", type=float, default=2.0, metavar="DOLLARS")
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
