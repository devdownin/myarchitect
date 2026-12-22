"""Dossier d'architecture applicative : contenu prouvé, aucune section vide, inconnues transformées en questions."""

from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from myarchitec.cli import main
from myarchitec.common.errors import AuditError
from myarchitec.daa import generate_daa

CONTROLLER = """package com.acme.order;
import org.springframework.web.bind.annotation.*;
@RestController @RequestMapping("/orders")
public class OrderController {
  private final OrderService service;
  public OrderController(OrderService service) { this.service = service; }
  @PostMapping public Order create(@RequestBody Order order) { return service.place(order); }
  @GetMapping("/{id}") public Order get(@PathVariable Long id) { return service.find(id); }
}
"""
SERVICE = """package com.acme.order;
public class OrderService {
  private final OrderRepository repository;
  public OrderService(OrderRepository repository) { this.repository = repository; }
  public Order place(Order order) { order.getId(); return repository.store(order); }
  public Order find(Long id) { return repository.load(id); }
}
"""
REPOSITORY = """package com.acme.order;
public class OrderRepository { public Order store(Order o) { return o; } public Order load(Long id) { return null; } }
"""
ENTITY = """package com.acme.order;
import jakarta.persistence.*;
@Entity @Table(name = "orders") public class Order { @Id private Long id; private String ref; public Long getId() { return id; } }
"""


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    base = tmp_path / "shop" / "src" / "main"
    java = base / "java" / "com" / "acme" / "order"
    java.mkdir(parents=True)
    for name, text in (("OrderController", CONTROLLER), ("OrderService", SERVICE), ("OrderRepository", REPOSITORY),
                       ("Order", ENTITY)):
        (java / f"{name}.java").write_text(text, encoding="utf-8")
    (base / "resources").mkdir()
    (base / "resources" / "schema.sql").write_text("CREATE TABLE orders (id BIGINT PRIMARY KEY);", encoding="utf-8")
    (tmp_path / "shop" / "pom.xml").write_text(
        "<project><parent><artifactId>spring-boot-starter-parent</artifactId></parent><artifactId>shop</artifactId></project>",
        encoding="utf-8")
    return tmp_path / "shop"


def test_daa_relie_domaine_flux_et_modele(repo: Path, tmp_path: Path) -> None:
    res = generate_daa(repo, tmp_path / "out")
    k = json.loads(Path(res["generated_files"]["json"]).read_text(encoding="utf-8"))
    md = Path(res["generated_files"]["md"]).read_text(encoding="utf-8")
    (domain,) = k["domains"]
    assert (domain["name"], domain["endpoints"], domain["writes"], domain["entities"]) == ("orders", 2, 1, ["Order"])
    (flow,) = k["flows"]
    assert flow["title"] == "POST /orders"
    # L'appel au dépôt part du service, pas du contrôleur ; l'accesseur d'entité n'est pas une étape.
    assert [(s["from"], s["to"]) for s in flow["steps"]] == [("OrderController", "OrderService"),
                                                            ("OrderService", "OrderRepository")]
    assert "erDiagram" in md and "`orders`" in md
    assert "Colonne attendue" not in md and "attend la colonne « ref »" in md
    assert "OrderController.java:7" in md


def test_daa_n_ecrit_pas_de_section_vide_et_numerote_sans_trou(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "A.java").write_text("package a; public class A { }", encoding="utf-8")
    md = Path(generate_daa(tmp_path / "src", tmp_path / "out")["generated_files"]["md"]).read_text(encoding="utf-8")
    titles = [ln for ln in md.splitlines() if ln.startswith("## ")]
    assert [t.split(".")[0] for t in titles] == [f"## {i}" for i in range(1, len(titles) + 1)]
    assert not any("Modèle de données" in t or "Interfaces" in t or "Flux" in t for t in titles)
    assert "UNKNOWN" not in md and "À compléter" not in md


def test_daa_pose_les_questions_que_le_code_laisse_ouvertes(repo: Path, tmp_path: Path) -> None:
    k = json.loads(Path(generate_daa(repo, tmp_path / "o")["generated_files"]["json"]).read_text(encoding="utf-8"))
    recipients = {q["recipient"] for q in k["questions"]}
    assert {"Sécurité", "Responsable des données", "Architecte"} <= recipients
    assert all(q["question"].endswith("?") and q["why"] for q in k["questions"])


def test_cli_daa_et_data_model(repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["daa", str(repo), "--out", str(tmp_path / "daa")]) == 0
    assert (tmp_path / "daa" / "daa.md").is_file()
    capsys.readouterr()
    assert main(["data-model", str(repo), "--out", str(tmp_path / "dm"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["summary"]["entities"] == 1
    # « ref » est un nom de convention : écart moyen, le garde-fou ne bloque pas.
    assert main(["data-model", str(repo), "--out", str(tmp_path / "dm"), "--fail-on-mismatch"]) == 0
    order = repo / "src/main/java/com/acme/order/Order.java"
    order.write_text(ENTITY.replace("private String ref", '@Column(name = "ref") private String ref'), encoding="utf-8")
    assert main(["data-model", str(repo), "--out", str(tmp_path / "dm"), "--fail-on-mismatch"]) == 2


def test_daa_word_reprend_tout_le_contenu_sans_tronquer(repo: Path, tmp_path: Path) -> None:
    from docx import Document

    res = generate_daa(repo, tmp_path / "out")
    md = Path(res["generated_files"]["md"]).read_text(encoding="utf-8")
    doc = Document(res["generated_files"]["docx"])
    text = "\n".join([p.text for p in doc.paragraphs] + [c.text for t in doc.tables for r in t.rows for c in r.cells]).replace("\u200b", "")
    # Chaque preuve, route et titre du Markdown se retrouve dans le Word.
    prose = re.sub(r"```mermaid.*?```", "", md, flags=re.S)
    codes = [c for c in re.findall(r"`([^`\n]+)`", prose)]
    assert codes and [c for c in codes if c not in text] == []
    assert [h for h in re.findall(r"^## (.+)$", md, re.M) if h not in text] == []
    assert len(doc.inline_shapes) == md.count("```mermaid")
    assert "```" not in text and "**" not in text


def test_daa_formats_choisis(repo: Path, tmp_path: Path) -> None:
    assert set(generate_daa(repo, tmp_path / "a", formats=["md"])["generated_files"]) == {"md"}
    assert not (tmp_path / "a" / "daa.docx").exists()
    with pytest.raises(AuditError):
        generate_daa(repo, tmp_path / "b", formats=["pdf"])
