"""Justesse de chaque règle automatique sur un corpus annoté (`fixtures/regles-corpus.yml`)."""

from __future__ import annotations

from collections.abc import Iterator
from functools import cache
from pathlib import Path
import tempfile

import pytest
import yaml

from myarchitec.repo_mcp.heuristics import RULES, _scan_tree
from myarchitec.report_mcp.remediation_guide import GUIDES

CORPUS = yaml.safe_load((Path(__file__).parent / "fixtures" / "regles-corpus.yml").read_text(encoding="utf-8"))
COMPUTED = {"CONTAINER-002", "K8S-001", "SEC-001", "SEC-002", "SC-H02", "ECO-H01", "PY-001", "PY-002", "PY-003", "SQL-002"}


def _cases() -> Iterator[tuple[str, str, str, str, str]]:
    for rule, kinds in CORPUS.items():
        for kind, samples in kinds.items():
            for i, sample in enumerate(samples):
                name, text = next((k, v) for k, v in sample.items() if k != "raison")
                yield f"{rule}/{kind}/{i}", rule, kind, name, text


CASES = list(_cases())


@cache
def _hits() -> frozenset[tuple[str, str]]:
    """Couples (cas, règle) relevés. Un seul balayage : chaque cas a son dossier."""
    with tempfile.TemporaryDirectory(prefix="regles-") as tmp:
        root = Path(tmp).resolve()  # Windows donne un nom court (`RUNNER~1`), que le balayage résout
        for n, (_, _, _, name, text) in enumerate(CASES):
            target = root / f"cas{n}" / name
            target.parent.mkdir(parents=True)
            target.write_text(text + "\n", encoding="utf-8")
        found = _scan_tree(root, "all", (), 10_000)["heuristics"]
    return frozenset((CASES[int(m["path"].split("/")[0].removeprefix("cas"))][0], h["rule_id"]) for h in found for m in h["matches"])


@pytest.mark.parametrize("rule", sorted(CORPUS))
def test_rule_finds_every_true_case_and_no_false_one(rule: str) -> None:
    mine = [c for c in CASES if c[1] == rule]
    missed = [c[0] for c in mine if c[2] == "vrai" and (c[0], rule) not in _hits()]
    wrong = [c[0] for c in mine if c[2] == "faux" and (c[0], rule) in _hits()]
    assert not missed and not wrong, f"{rule} : oublis {missed}, fausses alertes {wrong}"


def test_known_limits_are_still_limits() -> None:
    """Une limite est une erreur : fausse alerte, ou oubli quand sa raison parle de plusieurs lignes."""
    for rule, kinds in CORPUS.items():
        for i, sample in enumerate(kinds.get("limite") or []):
            missed = "plusieurs lignes" in sample["raison"]
            assert ((f"{rule}/limite/{i}", rule) in _hits()) != missed, f"{rule}/limite/{i} n'est plus une limite : la ranger dans vrai ou faux"


def test_every_rule_has_a_true_and_a_false_case_and_a_guide() -> None:
    rules = {r.rule_id for r in RULES} | COMPUTED
    assert rules == set(CORPUS)
    assert not [r for r in rules if not CORPUS[r].get("vrai") or not CORPUS[r].get("faux")]
    assert not rules - set(GUIDES)
