"""Lectures du code par un LLM : contrôle des citations, péremption, plan de lecture et reprise dans les documents."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from myarchitec.cli import main
from myarchitec.common.code_notes import current_notes, load_notes, review_notes
from myarchitec.common.errors import AuditError
from myarchitec.repo_mcp.reading_plan import build_reading_plan, record_source_notes, search_code, source_reader

VALIDATOR = """package shop;

public class OrderValidator {
    private static final int MAX_LINES = 50;

    public void validate(Order order) {
        if (order.getLines().size() > MAX_LINES) {
            throw new IllegalArgumentException("too many lines");
        }
    }
}
"""
CONTROLLER = """package shop;

@RestController
@RequestMapping("/orders")
public class OrderController {
    private final OrderService service;

    @PostMapping("/{id}/cancel")
    public void cancel(@PathVariable Long id) {
        String label = "} pas une fin de bloc";
        if (id == null) {
            throw new IllegalArgumentException(label);
        }
        service.cancel(id);
    }

    @GetMapping
    public List<Order> list() {
        return service.list();
    }
}
"""
BASE = "src/main/java/shop"


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    (root / BASE).mkdir(parents=True)
    (root / "README.md").write_text("# Shop\n\nBoutique en ligne : commandes et annulations.\n", encoding="utf-8")
    (root / "pom.xml").write_text("<project><artifactId>shop</artifactId><dependencies><dependency><artifactId>spring-boot-starter-web</artifactId>"
                                  "</dependency></dependencies></project>\n", encoding="utf-8")
    (root / BASE / "OrderValidator.java").write_text(VALIDATOR, encoding="utf-8")
    (root / BASE / "OrderController.java").write_text(CONTROLLER, encoding="utf-8")
    return root


def rule(**over: object) -> dict[str, object]:
    return {"kind": "rule", "subject": "OrderValidator", "statement": "Une commande est refusée au-delà de 50 lignes.",
            "evidence": [f"{BASE}/OrderValidator.java:6-10"], "quote": "order.getLines().size() > MAX_LINES", "certainty": "fact", **over}


def flow() -> dict[str, object]:
    return {"kind": "flow", "subject": "POST /orders/{id}/cancel", "statement": "Annule une commande à la demande du client.",
            "evidence": [f"{BASE}/OrderController.java:8-15"], "quote": "service.cancel(id);", "preconditions": "La commande existe.",
            "steps": ["Refuse un identifiant absent.", "Transmet l'annulation au service.", "Répond sans contenu."],
            "errors": "Identifiant absent : IllegalArgumentException.", "postconditions": "La commande est annulée."}


@pytest.mark.parametrize(("over", "reason"), [
    ({"quote": "order.isPaid() == true"}, "ne se trouve pas"),
    ({"evidence": [f"{BASE}/OrderValidator.java:6-99"]}, "va jusqu'à 99"),
    ({"evidence": ["../secret.txt:1-2"]}, "sort du dépôt"),
    ({"evidence": ["/etc/passwd:1-2"]}, "sort du dépôt"),
    ({"evidence": [f"{BASE}/Absent.java:1-2"]}, "introuvable"),
    ({"statement": "Clé AKIAIOSFODNN7EXAMPLE utilisée pour signer les commandes."}, "secret"),
    ({"review": "validated"}, "inconnu"),
    ({"kind": "opinion"}, "kind"),
])
def test_a_wrong_note_is_refused_with_its_reason(shop: Path, tmp_path: Path, over: dict[str, object], reason: str) -> None:
    out = tmp_path / "out"
    res = record_source_notes(shop, out, [rule(**over), flow()])
    assert [r["index"] for r in res["refused"]] == [0] and reason in res["refused"][0]["reason"]
    assert len(res["accepted"]) == 1, "une lecture fautive n'arrête pas les autres"


def test_note_follows_moved_code_and_expires_with_changed_code(shop: Path, tmp_path: Path) -> None:
    out, path = tmp_path / "out", shop / BASE / "OrderValidator.java"
    record_source_notes(shop, out, [rule()])
    path.write_text("// en-tête\n\n" + VALIDATOR, encoding="utf-8")
    fresh, stale = current_notes(load_notes(out), source_reader(shop))
    assert fresh[0].evidence == [f"{BASE}/OrderValidator.java:8-12"] and not stale
    path.write_text(VALIDATOR.replace("> MAX_LINES", ">= MAX_LINES"), encoding="utf-8")
    fresh, stale = current_notes(load_notes(out), source_reader(shop))
    assert not fresh and [n.subject for n in stale] == ["OrderValidator"]
    assert build_reading_plan(shop, out)["stale_notes"][0]["subject"] == "OrderValidator"


def test_human_review_survives_the_agent(shop: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    note_id = record_source_notes(shop, out, [rule()])["accepted"][0]
    with pytest.raises(AuditError):
        review_notes(out, [note_id], "validated", " ")
    review_notes(out, [note_id], "validated", "Alice")
    record_source_notes(shop, out, [rule()])
    assert load_notes(out)[0].reviewer == "Alice", "la même lecture garde sa validation"
    record_source_notes(shop, out, [rule(statement="Une commande de plus de 50 lignes lève une erreur.")])
    assert load_notes(out)[0].review == "pending", "un texte changé est à revalider"
    review_notes(out, [note_id], "rejected", "Alice")
    assert "a rejeté" in record_source_notes(shop, out, [rule()])["refused"][0]["reason"]


def test_reading_plan_gives_whole_bodies_and_tracks_progress(shop: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    plan = build_reading_plan(shop, out, limit=40)
    todo = {t["subject"]: t["read"][0] for t in plan["next"]}
    # L'accolade dans la chaîne ne coupe pas la méthode.
    assert todo["POST /orders/{id}/cancel"] == f"{BASE}/OrderController.java:8-15"
    assert todo["OrderValidator"].startswith(f"{BASE}/OrderValidator.java:")
    done = record_source_notes(shop, out, [rule(), flow()])["coverage"]
    assert done["explained"] == 2 and done["total"] == plan["coverage"]["total"]
    left = {t["subject"] for t in build_reading_plan(shop, out, limit=40)["next"]}
    assert left == set(todo) - {"OrderValidator", "POST /orders/{id}/cancel"}


def test_search_code_is_literal_and_paginated(shop: Path) -> None:
    res = search_code(shop, ["ILLEGALargument"], limit=1)
    assert (res["total"], res["files"], len(res["matches"])) == (2, 2, 1) and res["next_cursor"]
    assert search_code(shop, ["Illegal.*Exception"])["total"] == 0
    with pytest.raises(AuditError):
        search_code(shop, [""])


def test_every_document_carries_the_notes(shop: Path, tmp_path: Path) -> None:
    plain, out = tmp_path / "plain", tmp_path / "out"
    notes = [rule(), flow(),
             {"kind": "purpose", "subject": "application", "statement": "Enregistre les commandes d'une boutique et leurs annulations.",
              "evidence": ["README.md:1-3"], "quote": "Boutique en ligne"},
             {"kind": "risk", "subject": "Annulation sans contrôle", "statement": "N'importe quel appelant peut annuler une commande.",
              "evidence": [f"{BASE}/OrderController.java:8-15"], "quote": "service.cancel(id);", "certainty": "deduction"},
             {"kind": "error", "subject": "Commande trop longue", "statement": "L'appelant reçoit <script>alert(1)</script> une erreur 500.",
              "evidence": [f"{BASE}/OrderValidator.java:6-10"], "quote": "too many lines", "certainty": "deduction"}]
    assert not record_source_notes(shop, out, notes, reader="modèle-x")["refused"]
    for folder in (plain, out):
        assert main(["analyze", str(shop), "--out", str(folder), "--with-specs"]) == 0

    def read(folder: Path, name: str) -> str:
        return (folder / name).read_text(encoding="utf-8")

    for name in ("daa/daa.md", "dat/dat.md", "architecture-overview.md", "audit-dashboard.html"):
        assert "Lecture du code par un LLM" in read(out, name) and "modèle-x" in read(out, name), name
        assert "par un LLM" not in read(plain, name), name
    for name in ("daa/daa.html", "dat/dat.html", "dex/dex.html", "audit-dashboard.html"):
        assert "<script>alert(1)" not in read(out, name), f"{name} : le texte d'une lecture est échappé"
    assert "sans LLM" in read(plain, "daa/daa.md") and "50 lignes. (lecture LLM)" in read(out, "daa/daa.md")
    assert "16.4 Comportement en erreur" in read(out, "dex/dex.md") and "16.4" not in read(plain, "dex/dex.md")
    score = [json.loads(read(f, "dex/dex-knowledge.json"))["quality"]["score"] for f in (plain, out)]
    assert score[0] == score[1], "une lecture ne change pas la note"
    spec = read(out, "specs/02-functional-specifications.md")
    assert "Identifiant absent : IllegalArgumentException." in spec and "2. Transmet l'annulation au service." in spec
    assert "au-delà de 50 lignes. *(non validée)* | - | deduction" in spec, "sans validation humaine, une lecture n'est pas un fait"
    assert "Enregistre les commandes d'une boutique" in read(out, "synthese.md")


def test_cli_plan_import_and_validate(shop: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out, book = tmp_path / "out", tmp_path / "notes.json"
    book.write_text(json.dumps({"notes": [rule(), rule(subject="Autre", quote="absent du code")]}), encoding="utf-8")
    assert main(["code-notes", str(out), "--source", str(shop), "--import", str(book)]) == 1
    assert "1 lecture(s) enregistrée(s), 1 refusée(s)." in capsys.readouterr().out
    assert main(["code-notes", str(out), "--validate", "all"]) == 1, "le nom du relecteur est obligatoire"
    assert main(["code-notes", str(out), "--validate", "all", "--author", "Alice"]) == 0
    capsys.readouterr()
    assert main(["code-notes", str(out), "--source", str(shop)]) == 0
    assert "validée" in capsys.readouterr().out
    assert main(["code-notes", str(out), "--plan"]) == 1


def test_mcp_tools_and_hint(shop: Path, tmp_path: Path) -> None:
    from myarchitec.report_mcp.server import READING_HINT
    from myarchitec.unified_mcp.server import create_unified_server

    server = create_unified_server(profile="read-only", toolsets="specs")
    out = tmp_path / "out"

    def call(name: str, **args: object) -> dict:
        res = asyncio.run(server.call_tool(name, {"source_path": str(shop), **args}))
        return json.loads(res.content[0].text)

    assert call("generate_daa", output_dir=str(out / "daa"), formats=["md"])["next_step"] == READING_HINT
    assert call("get_reading_plan", output_dir=str(out))["remaining"]
    assert call("record_code_notes", output_dir=str(out), notes=[rule()])["accepted"]
    assert "next_step" not in call("generate_daa", output_dir=str(out / "daa"), formats=["md"])
