"""La mémoire des lectures ne change aucun résultat et ne survit pas à une modification du code."""

from __future__ import annotations

from pathlib import Path

import pytest

from myarchitec.common import scan_cache
from myarchitec.repo_mcp import spec_surfaces
from myarchitec.repo_mcp.ast_analyzer import analyze_code_ast
from myarchitec.repo_mcp.heuristics import run_heuristics_scan
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces

CTRL = """package a;
@RestController @RequestMapping("/o") public class OrderController {
  private OrderService service;
  @GetMapping("/%s") public String get() { return service.load(); }
}
"""
SERVICE = "package a;\npublic class OrderService { public String load() { return \"x\"; } }\n"


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    scan_cache.clear()
    root = tmp_path / "r"
    root.mkdir()
    (root / "OrderController.java").write_text(CTRL % "one", encoding="utf-8")
    (root / "OrderService.java").write_text(SERVICE, encoding="utf-8")
    return root


def _all(root: Path) -> list[dict]:
    return [f(root) for f in (extract_specification_surfaces, run_heuristics_scan, analyze_code_ast)]


def test_memoire_active_ou_non_meme_resultat(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first, second = _all(repo), _all(repo)
    monkeypatch.setenv("MYARCHITEC_NO_SCAN_CACHE", "1")
    assert first == second == _all(repo)


def test_deuxieme_lecture_reprise_puis_refaite_si_le_code_change(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    build = spec_surfaces.build_call_graph
    monkeypatch.setattr(spec_surfaces, "build_call_graph", lambda files: (calls.append(1), build(files))[1])

    def routes() -> list[str]:
        eps = extract_specification_surfaces(repo)["surfaces"]["endpoints"]
        assert eps[0]["details"]["calls"][0]["symbol"] == "OrderService.load"
        return [e["details"]["route"] for e in eps]

    assert routes() == routes() == ["/o/one"] and len(calls) == 1
    (repo / "OrderController.java").write_text(CTRL % "two", encoding="utf-8")  # même taille
    assert routes() == ["/o/two"] and len(calls) == 2


def test_resultat_repris_est_une_copie(repo: Path) -> None:
    extract_specification_surfaces(repo)["surfaces"]["endpoints"][0]["details"]["route"] = "abîmé"
    assert extract_specification_surfaces(repo)["surfaces"]["endpoints"][0]["details"]["route"] == "/o/one"


def test_delimitation_des_parties_de_cle() -> None:
    assert scan_cache.digest("ab", "c") != scan_cache.digest("a", "bc")
    assert scan_cache.digest(b"1") != scan_cache.digest("1") != scan_cache.digest(1)
