"""Les raccourcis de lecture rendent exactement ce que rendait la version lente, prise ici pour référence."""

from __future__ import annotations

from pathlib import Path
import random

from myarchitec.repo_mcp.call_graph import build_call_graph
from myarchitec.repo_mcp.kafka_topics import blank_java_comments
from myarchitec.repo_mcp.nfr_candidates import config_entries


def _blank_reference(text: str) -> str:
    out = list(text)
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in "\"'":
            i += 1
            while i < n and text[i] != c and text[i] != "\n":
                i += 2 if text[i] == "\\" else 1
            i += 1
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                out[i] = " "
                i += 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            for k in range(i, end):
                if out[k] != "\n":
                    out[k] = " "
            i = end
        else:
            i += 1
    return "".join(out)


def test_masquage_des_commentaires_identique_a_la_reference() -> None:
    rng = random.Random(42)
    for _ in range(40_000):
        text = "".join(rng.choice("\"'\\/*\n\r aé\u2028") for _ in range(rng.randrange(0, 16)))
        assert blank_java_comments(text) == _blank_reference(text), repr(text)


def test_filtre_de_cles_ne_change_pas_les_lignes(tmp_path: Path) -> None:
    path = tmp_path / "a.json"
    path.write_text('{\n "x": {"timeout": 5},\n "b": "t",\n "y": {"retry": "3"}\n}\n', encoding="utf-8")
    full = list(config_entries(path))
    assert full == [("x.timeout", "5", 2), ("b", "t", 3), ("y.retry", "3", 4)]
    assert list(config_entries(path, lambda k: k != "b")) == [full[0], full[2]]


def test_un_appel_python_garde_son_fichier_et_sa_ligne() -> None:
    src = b"class Svc:\n    def run(self):\n        return self.helper()\n\n    def helper(self):\n        return 1\n"
    (edge,) = build_call_graph([("a.py", src)]).reverse["a.Svc#helper"]
    assert (edge.file, edge.line, edge.kind) == ("a.py", 3, "call")
