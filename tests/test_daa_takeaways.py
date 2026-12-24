"""Une phrase à retenir par tableau du DAA."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from myarchitec.common.code_notes import load_notes
from myarchitec.daa import generate_daa
from myarchitec.repo_mcp.reading_plan import build_reading_plan, record_source_notes

CODE = "src/main/java/shop/OrderController.java"
SAID = "Trois routes sur quatre ne font que lire : la seule écriture est l'enregistrement d'une commande."


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    routes = "".join(f'  @GetMapping("/orders/v{i}")\n  String v{i}() {{ return ""; }}\n' for i in range(3))
    path = root / CODE
    path.parent.mkdir(parents=True)
    path.write_text("package shop;\nimport org.springframework.web.bind.annotation.*;\n@RestController\nclass OrderController {\n" + routes
                    + '  @PostMapping("/orders")\n  String add() { return ""; }\n}\n', encoding="utf-8")
    (root / "pom.xml").write_text("<project><artifactId>shop</artifactId></project>\n", encoding="utf-8")
    return root


def _note(**over: object) -> dict[str, object]:
    return {"kind": "takeaway", "subject": "API HTTP", "covers": ["api"], "statement": SAID, "evidence": [f"{CODE}:11-12"], "quote": '@PostMapping("/orders")', **over}


def _asked(repo: Path, out: Path) -> dict[str, dict[str, object]]:
    return {t["to_cover"][0]: t for t in build_reading_plan(repo, out, limit=40)["next"] if t["kind"] == "takeaway"}


def _daa(out: Path, kind: str = "md") -> str:
    return (out / "daa" / f"daa.{kind}").read_text(encoding="utf-8")


def test_a_sentence_sits_on_its_table_until_the_table_changes(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert not _asked(repo, out), "sans DAA, aucun tableau à résumer"
    assert "générer d'abord le DAA" in record_source_notes(repo, out, [_note()])["refused"][0]["reason"]
    assert "next_step" not in generate_daa(repo, out / "daa"), "sans lecture du code, rien n'est demandé"
    plain = _daa(out)
    assert "daa-table" not in plain + _daa(out, "html") and "À retenir" not in plain
    asked = _asked(repo, out)["api"]
    assert asked["table"]["rows"] == 4 and asked["read"]  # type: ignore[index]

    assert not record_source_notes(repo, out, [_note()])["refused"]
    assert "api" not in _asked(repo, out)
    generate_daa(repo, out / "daa")
    for kind in ("md", "html"):
        text = _daa(out, kind)
        assert text.count("Trois routes sur quatre") == 1 and text.index("Trois routes sur quatre") < text.index("OrderController.v0")
    # La validation d'une personne tient tant que le tableau est le même.
    book = out / "code-notes.json"
    data = json.loads(book.read_text(encoding="utf-8"))
    data["notes"][0].update(review="validated", reviewer="Alice")
    book.write_text(json.dumps(data), encoding="utf-8")
    record_source_notes(repo, out, [_note(subject="Un autre titre")])
    (kept,) = load_notes(out)
    assert kept.reviewer == "Alice", "un tableau n'a qu'une phrase, quel que soit son titre"

    source = repo / CODE
    source.write_text("// une ligne de plus en tête\n" + source.read_text(encoding="utf-8"), encoding="utf-8")
    generate_daa(repo, out / "daa")
    assert "Trois routes sur quatre" in _daa(out), "un décalage de lignes ne change pas le tableau"
    source.write_text(source.read_text(encoding="utf-8").rstrip()[:-1] + '  @GetMapping("/orders/last")\n  String last() { return ""; }\n}\n', encoding="utf-8")
    generate_daa(repo, out / "daa")
    text = _daa(out)
    assert "Trois routes sur quatre" not in text and "à refaire : API HTTP" in text
    assert "api" in _asked(repo, out), "le code cité n'a pas bougé, mais le tableau a une ligne de plus"


@pytest.mark.parametrize(("over", "why"), [
    ({"covers": ["inconnu"]}, "attendu : "),
    ({"covers": ["api", "domaines"]}, "un seul tableau"),
    ({"statement": "Une première phrase courte. Une seconde phrase."}, "une seule phrase"),
    ({"statement": "Mot " * 80}, "une seule phrase"),
    ({"about": "0123"}, "inconnu"),
])
def test_refusals(repo: Path, tmp_path: Path, over: dict[str, object], why: str) -> None:
    generate_daa(repo, tmp_path / "out" / "daa", formats=["json"])
    (refused,) = record_source_notes(repo, tmp_path / "out", [_note(**over)])["refused"]
    assert why in refused["reason"]
