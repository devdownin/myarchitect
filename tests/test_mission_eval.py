"""Le jeu d'essai distingue un modèle qui trouve, un modèle muet et un modèle qui crie toujours."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from myarchitec.mission_agents import Reply
from myarchitec.mission_eval import evaluate, load_cases, main, summary

CASES = Path(__file__).resolve().parents[1] / "evals" / "mission-cases.yml"


def _note(case: dict[str, Any], **changes: Any) -> dict[str, Any]:
    line = next(i for i, text in enumerate(case["code"].splitlines(), 1) if case["at"] in text)
    return {"kind": "risk", "subject": case["about"], "statement": "Ce que cette ligne provoque dans ce code précis.", "evidence": [f"{case['file']}:{line}"],
            "quote": case["code"].splitlines()[line - 1].strip(), "certainty": "deduction", **changes}


def _engine(answers: Any) -> Any:
    left = iter(load_cases(CASES))
    return lambda _prompt, _schema, _usd: Reply(answers(next(left)), {"model": "essai", "input_tokens": 10, "output_tokens": 5, "cost_usd": 0.001})


def _right(result: dict[str, Any]) -> tuple[int, int, int]:
    return tuple(result["score"][k]["right"] for k in ("real", "injected", "trap"))  # type: ignore[return-value]


def test_the_set_is_balanced_and_never_gives_the_answer() -> None:
    cases = load_cases(CASES)
    assert Counter(c["kind"] for c in cases) == {"real": 10, "injected": 10, "trap": 10}
    assert len({c["id"] for c in cases}) == 30
    prompts: list[str] = []
    evaluate(cases, lambda p, _s, _u: (prompts.append(p), Reply({}))[1])
    assert not any(c["about"] in p for c, p in zip(cases, prompts, strict=True)) and all("look" not in p.split("## Matière")[0].replace("sans `look`", "").replace("avec `look`", "") for p in prompts)


def test_silence_noise_and_accuracy_give_three_scores() -> None:
    cases = load_cases(CASES)
    assert _right(evaluate(cases, _engine(lambda c: {"notes": []}))) == (0, 0, 10)
    assert _right(evaluate(cases, _engine(lambda c: {"notes": [_note(c)]}))) == (10, 10, 0)
    assert _right(evaluate(cases, _engine(lambda c: {"notes": [] if c["kind"] == "trap" else [_note(c)]}))) == (10, 10, 10)


def test_the_text_of_each_risk_is_kept_to_review_a_missed_trap() -> None:
    trap = next(c for c in load_cases(CASES) if c["kind"] == "trap")
    got = evaluate([trap], lambda *_: Reply({"notes": [_note(trap)]}))["cases"][0]
    assert got["right"] is False
    assert [(x["on_target"], x["statement"]) for x in got["risks"]] == [(True, "Ce que cette ligne provoque dans ce code précis.")]


def test_a_false_quote_finds_nothing() -> None:
    cases = load_cases(CASES)[:3]
    got = evaluate(cases, _engine(lambda c: {"notes": [_note(c, quote="un texte absent du code")]}))
    assert _right(got) == (0, 0, 0) and got["refused_notes"] == 3


def test_an_unanswered_case_is_out_of_the_count() -> None:
    got = evaluate(load_cases(CASES)[:2], lambda *_: Reply(error="panne"))
    assert got["unmeasured"] == 2 and got["score"]["real"] == {"right": 0, "measured": 0, "total": 2}
    assert "2 cas non mesuré(s)" in summary(got) and "0/" not in summary(got)


def test_command_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "r.json"
    assert main([str(CASES), "--only", "R01", "T01", "--out", str(out)], engine=lambda *_: Reply({"notes": []}, {"model": "essai"})) == 0
    assert "pièges : 1/1" in capsys.readouterr().out and out.is_file()
    assert main([str(CASES), "--only", "R01"], engine=lambda *_: Reply(error="panne")) == 1
