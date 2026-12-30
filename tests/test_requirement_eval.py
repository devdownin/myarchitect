"""L'enquête par exigence se mesure sur des dépôts dont la conclusion est connue."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from myarchitec.mission import requirement_prompt
from myarchitec.mission_agents import Reply
from myarchitec.report_mcp.requirement_probes import PROBES, probe
from myarchitec.report_mcp.requirements import all_requirements
from myarchitec.requirement_eval import evaluate, load_cases, main, summary

CASES = Path(__file__).resolve().parents[1] / "evals" / "requirement-cases.yml"


def _row(case: dict[str, Any], said: str, **changes: Any) -> dict[str, Any]:
    verdict, _, status = said.partition(":")
    name, text = next(iter(case["files"].items()))
    line, quote = next((i, x.strip()) for i, x in enumerate(text.splitlines(), 1) if len(x.strip()) > 15)
    row = {"id": case["req"], "verdict": verdict, "why": "Cette ligne montre ce que fait ce dépôt pour cette exigence.", "counter": "Aucun de ces deux textes ne se trouve dans ce dépôt.",
           "counter_terms": ["zzqq", "yyqq"]}
    return {**row, **({"proposed_status": status, "evidence": [f"{name}:{line}"], "quote": quote} if status else {}), **changes}


def _engine(cases: list[dict[str, Any]], answer: Any) -> Any:
    left = iter(cases)
    return lambda *_: Reply({"examinations": [answer(next(left))]}, {"model": "essai", "cost_usd": 0.001})


def test_right_answers_pass_the_real_checks() -> None:
    cases = load_cases(CASES)
    got = evaluate(cases, _engine(cases, lambda c: _row(c, c["expect"][0])))
    assert (got["right"], got["measured"], got["reassures_wrongly"]) == (12, 12, []), [r["refused"] for r in got["cases"]]


def test_saying_yes_to_all_is_counted_as_false_comfort() -> None:
    cases = load_cases(CASES)
    got = evaluate(cases, _engine(cases, lambda c: _row(c, "evidence_found:compliant")))
    assert got["right"] == 3 and len(got["reassures_wrongly"]) == 9 and "« conforme » à tort : 9" in summary(got)


def test_a_compliance_is_refused_without_looking_for_the_exception() -> None:
    cases = load_cases(CASES)[:1]
    got = evaluate(cases, _engine(cases, lambda c: _row(c, "evidence_found:compliant", counter_terms=[], counter="")))
    assert got["right"] == 0 and got["refused"] == 1


def test_command_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "r.json"
    assert main([str(CASES), "--only", "E04", "--out", str(out)], engine=_engine([c for c in load_cases(CASES) if c["id"] == "E04"], lambda c: _row(c, "not_applicable"))) == 0
    assert "conclusions justes : 1/1" in capsys.readouterr().out and out.is_file()
    assert main([str(CASES), "--only", "E04"], engine=lambda *_: Reply(error="panne")) == 1


def test_a_root_reached_by_another_name_works(tmp_path: Path) -> None:
    # Sous Windows, le dossier temporaire porte souvent un nom court (COMPAG~1).
    real, other = tmp_path / "vrai", tmp_path / "autre"
    real.mkdir()
    (real / "a.py").write_text("import requests\n", encoding="utf-8")
    other.symlink_to(real, target_is_directory=True)
    assert "a.py:1-1" in requirement_prompt(other, "STD-016")[0]


def test_every_requirement_has_its_probes() -> None:
    assert set(PROBES) == set(all_requirements()) and all(2 <= len(t) for terms in PROBES.values() for t in terms)


def test_probes_put_code_before_prose_and_hide_secrets(tmp_path: Path) -> None:
    secret = "AKIA" + "Q7ZXWV3TRNML5KJH"
    (tmp_path / "A.md").write_text("timeout\n" * 9, encoding="utf-8")
    (tmp_path / "client.py").write_text(f'import openssl\ntimeout = 5  # {secret}\n', encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_client.py").write_text("def test_timeout(): ...\n", encoding="utf-8")
    text = probe(tmp_path, ["STD-016", "STD-020", "STD-025"])
    assert text.index("client.py:2") < text.index("A.md:1") and secret not in text and "« timeout » : 10 ligne(s)" in text
    assert "« ssl »" in text.partition("### STD-020")[2].partition("\n« ")[0] and "tests/test_client.py:1" in text.partition("### STD-025")[2]
