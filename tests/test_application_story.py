"""Récit de l'application et application faite de plusieurs dépôts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from myarchitec.application_dossier import generate_application_dossiers
from myarchitec.common.application_story import STORY_FILENAME, load_story, review_story
from myarchitec.common.errors import AuditError
from myarchitec.common.project import use_project
from myarchitec.daa import generate_daa
from myarchitec.dat import generate_dat
from myarchitec.dex import generate_dex
from myarchitec.portfolio import analyze_portfolio
from myarchitec.repo_mcp.application_map import APPLICATIONS_FILENAME, application_view, build_application_map, outages
from myarchitec.repo_mcp.db_access import split_declared
from myarchitec.repo_mcp.reading_plan import build_reading_plan, record_source_notes
from myarchitec.repo_mcp.storytelling import record_application_story, story_brief
from myarchitec.repo_mcp.system_landscape import extract_system_landscape
from myarchitec.report_mcp.spec_bootstrap import bootstrap_spec_workspace

POM = "<project><modelVersion>4.0.0</modelVersion><groupId>org.shop</groupId><artifactId>{0}</artifactId><version>1</version><dependencies><dependency>" \
      "<groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency></dependencies></project>\n"
CALL = "shop-front/src/main/java/org/shop/front/OrderClient.java:4-6"
TAKE = "shop-orders/src/main/java/org/shop/orders/OrderController.java:7-10"
FK = "shop-delivery/src/main/resources/schema.sql:3"


def _write(root: Path, files: dict[str, str]) -> None:
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")


@pytest.fixture()
def shop(tmp_path: Path) -> Path:
    """Trois dépôts d'une même boutique et un quatrième sans rapport ; le service ne porte pas le nom de son dépôt."""
    root = tmp_path / "src"
    for repo in ("shop-front", "shop-orders", "shop-delivery", "payroll"):
        _write(root / repo, {"pom.xml": POM.format(repo), ".git/HEAD": "ref: refs/heads/main\n"})
    _write(root, {
        "shop-front/src/main/java/org/shop/front/OrderClient.java":
            'package org.shop.front;\nclass OrderClient {\n  String host = "http://orders-service/";\n  Order find(int id) {\n'
            '    return rest.getForObject(host + "orders/{id}", Order.class, id);\n  }\n}\n',
        "shop-front/src/main/resources/application.yml": "spring:\n  application:\n    name: front\n",
        "shop-orders/src/main/resources/application.yml": "spring:\n  application:\n    name: orders-service\n",
        "shop-orders/src/main/resources/schema.sql": "CREATE TABLE orders (\n  id INT PRIMARY KEY\n);\n",
        "shop-orders/src/main/java/org/shop/orders/OrderController.java":
            "package org.shop.orders;\nimport org.springframework.web.bind.annotation.*;\n@RestController\nclass OrderController {\n  private OrderRepository orders;\n\n"
            '  @GetMapping("/orders/{id}")\n  Order find(@PathVariable int id) {\n    return orders.findById(id).orElseThrow();\n  }\n}\n',
        "shop-delivery/src/main/resources/schema.sql": "CREATE TABLE deliveries (\n  order_id INT,\n  FOREIGN KEY (order_id) REFERENCES orders(id)\n);\n",
        "payroll/src/main/java/org/pay/Main.java": "package org.pay;\nclass Main { }\n",
    })
    return root


def _p(text: str, *evidence: str) -> dict[str, object]:
    return {"text": text, "evidence": list(evidence)}


CHAPTERS = {
    "essentiel": [_p("La boutique prend des commandes et les livre. Le client passe par la vitrine, qui interroge le service des commandes.", CALL, TAKE)],
    "parcours": [{"title": "Consulter une commande", "narrative": [_p("La vitrine ne garde rien : elle demande la commande au service qui la tient à jour.", CALL)],
                  "steps": [{"source": "shop-front", "target": "shop-orders", "action": "demande la commande", "evidence": CALL},
                            {"source": "shop-front", "target": "shop-delivery", "action": "demande la livraison", "evidence": CALL}],
                  "failure": _p("Une commande inconnue lève une exception que la vitrine ne traite pas : le client voit une erreur.", TAKE)}],
}


def test_repositories_that_talk_form_one_application(shop: Path) -> None:
    amap = build_application_map(shop)
    links = {(x["source"], x["target"], x["kind"]): x for x in amap["links"]}
    http, base = links["shop-front", "shop-orders", "http"], links["shop-delivery", "shop-orders", "database"]
    assert http["receives"] and http["receives"][0].startswith("shop-orders/"), "la route appelée est retrouvée chez l'appelé"
    assert "`orders`" in base["label"] and base["sends"] == [FK], "une clé étrangère entre dépôts révèle une base commune"
    (group,) = amap["applications"]
    assert group["name"] == "shop" and sorted(group["parts"]) == ["shop-delivery", "shop-front", "shop-orders"], "payroll n'en fait pas partie"


def test_declared_applications_win(shop: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    _write(out, {APPLICATIONS_FILENAME: "applications:\n  Paie et livraison: [payroll, shop-delivery]\n"})
    amap = build_application_map(shop, folders=[out])
    view = application_view(amap, "Paie et livraison")
    assert view["group"]["declared"] and [x["target"] for x in view["outside"]] == ["shop-orders"]
    _write(out, {APPLICATIONS_FILENAME: "applications:\n  X: [absent]\n"})
    with pytest.raises(AuditError, match="absent"):
        build_application_map(shop, folders=[out])


def test_gateway_relays_are_named(tmp_path: Path) -> None:
    root = tmp_path / "src"
    for repo in ("gw", "vets"):
        _write(root / repo, {"pom.xml": POM.format(repo), ".git/HEAD": "ref: refs/heads/main\n"})
    _write(root, {"gw/src/main/resources/application.yml": "spring:\n  cloud:\n    gateway:\n      routes:\n        - id: a\n          uri: lb://vets\n"
                                                           "          predicates:\n            - Path=/api/vet/**\n"})
    (link,) = build_application_map(root)["links"]
    assert link["relay"] and "`/api/vet/**`" in link["label"]


def test_system_view_matches_the_service_name(shop: Path) -> None:
    edges = extract_system_landscape([str(shop)], discover=True)["edges"]
    assert ("shop-front", "shop-orders") in {(e["source"], e["target"]) for e in edges}


def test_reading_plan_asks_for_exchanges_then_for_the_story(shop: Path, tmp_path: Path) -> None:
    plan = build_reading_plan(shop, tmp_path / "out", limit=50)
    asked = {(t["kind"], t["subject"]) for t in plan["next"]}
    assert ("exchange", "shop-front → shop-orders") in asked and ("purpose", "shop-delivery") in asked
    exchange = next(t for t in plan["next"] if t["subject"] == "shop-front → shop-orders")
    assert {r.split("/")[0] for r in exchange["read"]} == {"shop-front", "shop-orders"}, "les deux côtés sont à lire"
    assert "get_story_brief" in plan["next_step"]


def test_story_is_checked(shop: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    brief = story_brief(shop, out)
    assert brief["application"] == "shop" and "essentiel" in brief["chapters_to_write"]
    done = record_application_story(shop, out, {
        **CHAPTERS,
        "concepts": [_p("- une commande\n- une livraison\n- une vitrine, le tout en liste et non en phrases rédigées", CALL)],
        "choix": [_p("Ce choix est affirmé avec une preuve qui n'existe pas dans le code de la boutique.", "shop-front/Absent.java:1-2")],
        "resume": [_p("Un chapitre inconnu ne doit pas être enregistré, même quand son texte est correct.", CALL)],
    }, author="Modèle")
    assert done["accepted"] == ["essentiel", "parcours"]
    assert {r["chapter"] for r in done["refused"]} == {"concepts", "choix", "resume"}
    assert any("shop-delivery" in a for a in done["advice"]), "un échange que le code ne montre pas est signalé"
    story = load_story(out, "shop")
    assert story and [s.unconfirmed for s in story.parcours[0].steps] == [False, True]
    with pytest.raises(AuditError):
        record_application_story(shop, out, CHAPTERS, application="autre")
    with pytest.raises(AuditError):
        review_story(out, " ")
    assert review_story(out, "Alice") == ["shop"] and load_story(out, "shop").reviewer == "Alice"  # type: ignore[union-attr]
    record_application_story(shop, out, {"essentiel": CHAPTERS["essentiel"]})
    assert not load_story(out, "shop").reviewer, "un texte changé n'est plus celui qui a été relu"  # type: ignore[union-attr]


def test_application_dossier_tells_the_whole(shop: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    bare = generate_application_dossiers(shop, out)
    assert "get_story_brief" in bare["next_step"] and bare["standalone_repositories"] == ["payroll"]
    record_source_notes(shop, out, [{"kind": "exchange", "subject": "shop-front → shop-orders", "statement": "La vitrine lit la commande à chaque affichage.",
                                     "evidence": [CALL, TAKE], "quote": 'host + "orders/{id}"', "certainty": "fact", "errors": "Rien n'est prévu."}])
    record_application_story(shop, out, CHAPTERS)
    (app,) = generate_application_dossiers(shop, out)["applications"]
    text = Path(app["files"]["md"]).read_text(encoding="utf-8")
    assert text.index("L'essentiel") < text.index("Le rôle de chaque dépôt") < text.index("La vitrine lit la commande") < text.index("Référence : tous les échanges")
    assert "Rien n'est prévu." in text and "lien non confirmé" in text and "ne s'appellent pas" in text
    for kind in ("docx", "html", "json"):
        assert Path(app["files"][kind]).stat().st_size > 500
    source = shop / CALL.rpartition(":")[0]
    source.write_text(source.read_text(encoding="utf-8").replace("find(int id)", "load(int id)"), encoding="utf-8")
    generate_application_dossiers(shop, out)
    assert "modifié depuis" in Path(app["files"]["md"]).read_text(encoding="utf-8")


def test_dossier_says_what_a_stop_breaks(shop: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    _write(shop, {
        "shop-web/pom.xml": POM.format("shop-web"), "shop-web/.git/HEAD": "ref: refs/heads/main\n",
        "shop-web/src/main/java/org/shop/web/FrontClient.java": 'package org.shop.web;\nclass FrontClient {\n  String host = "http://front/";\n}\n',
        "shop-web/src/main/java/org/shop/web/Page.java": "package org.shop.web;\nclass Page {\n  FrontClient front;\n  @CircuitBreaker(name = \"front\", fallbackMethod = \"empty\")\n  String show() { return null; }\n}\n",
    })

    def chapter() -> str:
        (app,) = generate_application_dossiers(shop, out)["applications"]
        text = Path(app["files"]["md"]).read_text(encoding="utf-8")
        assert json.loads(Path(app["files"]["json"]).read_text(encoding="utf-8"))["outages"][0]["part"] == "shop-orders"
        return text.partition("Si un dépôt s'arrête")[2].partition("\n## ")[0]

    text = chapter()
    orders = text.partition("### shop-orders")[2].partition("###")[0]
    assert "touche directement shop-front" in orders and "Par ricochet, shop-web" in orders
    assert "shop-delivery, qui partage sa base sans l'appeler, continue" in orders and "Aucun repli n'a été lu autour des appels de shop-front" in orders
    assert "Page.java:4" in text.partition("### shop-front")[2], "le repli écrit autour du client appelant est cité"
    assert "touché par ces arrêts : shop-delivery et shop-web" in text
    assert {"part": "shop-orders", "direct": ["shop-front"], "indirect": ["shop-web"]} in story_brief(shop, out)["if_stopped"]
    record_source_notes(shop, out, [{"kind": "exchange", "subject": "shop-front → shop-orders", "statement": "La vitrine lit la commande à chaque affichage.",
                                     "evidence": [CALL, TAKE], "quote": 'host + "orders/{id}"', "certainty": "fact", "errors": "La page de commande rend une erreur 500."}])
    assert "**Pour shop-front.** La page de commande rend une erreur 500." in chapter()


def test_outages_follow_the_direction_of_each_exchange() -> None:
    parts = [{"name": n} for n in "abcd"]
    links = [{"source": "a", "target": "b", "kind": "http", "label": "x"}, {"source": "b", "target": "a", "kind": "http", "label": "x"},
             {"source": "b", "target": "c", "kind": "kafka", "label": "topic `t`"}, {"source": "c", "target": "d", "kind": "database", "label": "base"}]
    found = {o["part"]: o for o in outages(parts, links)}
    assert [x["name"] for x in found["b"]["starved"]] == ["c"] and found["b"]["indirect"] == [], "un cycle ne se compte pas lui-même"
    assert not found["c"]["failing"] and not found["c"]["starved"] and found["c"]["waiting"] == ["topic `t`"], "l'arrêt d'un consommateur ne touche pas le producteur"
    assert not found["d"]["failing"], "la base survit au dépôt"


def test_a_driver_alone_is_not_a_database(shop: Path) -> None:
    driver = "<dependency><groupId>com.mysql</groupId><artifactId>mysql-connector-j</artifactId></dependency></dependencies>"
    for repo in ("shop-front", "shop-orders"):
        pom = shop / repo / "pom.xml"
        pom.write_text(pom.read_text(encoding="utf-8").replace("</dependencies>", driver), encoding="utf-8")

    def stores() -> dict[str, tuple[list[str], list[str]]]:
        return {p["name"]: (p["datastores"], p["declared_datastores"]) for p in build_application_map(shop)["parts"]}

    assert stores()["shop-front"] == ([], ["MySQL"]) and stores()["shop-orders"] == (["MySQL"], []), "le schéma SQL prouve l'emploi"
    settings = shop / "shop-front/src/main/resources/application.yml"
    before = settings.read_text(encoding="utf-8")
    settings.write_text(before + "  datasource:\n    url: jdbc:mysql://db/front\n", encoding="utf-8")
    assert stores()["shop-front"] == (["MySQL"], [])
    settings.write_text(before, encoding="utf-8")
    _write(shop, {"shop-front/src/main/scala/Db.scala": "object Db\n"})
    assert stores()["shop-front"] == (["MySQL"], []), "un langage qui n'est pas lu interdit de conclure"


def test_the_dat_does_not_link_a_block_to_a_database_it_never_reads(tmp_path: Path) -> None:
    root, driver = tmp_path / "mono", "<dependency><groupId>com.mysql</groupId><artifactId>mysql-connector-j</artifactId></dependency></dependencies>"
    main = "package x;\n@SpringBootApplication\nclass Main { public static void main(String[] a) { SpringApplication.run(Main.class, a); } }\n"
    _write(root, {"pom.xml": "<project><groupId>x</groupId><artifactId>mono</artifactId><version>1</version><packaging>pom</packaging>"
                             "<modules><module>orders</module><module>bot</module></modules></project>\n",
                  **{f"{m}/pom.xml": POM.format(m).replace("</dependencies>", driver) for m in ("orders", "bot")},
                  **{f"{m}/src/main/java/x/Main.java": main for m in ("orders", "bot")},
                  "orders/src/main/java/x/Order.java": "package x;\nimport jakarta.persistence.Entity;\n@Entity\nclass Order { }\n"})
    generate_dat(root, tmp_path / "dat")
    links = [line for line in (tmp_path / "dat/dat.md").read_text(encoding="utf-8").splitlines() if "db_MySQL" in line and ".->" in line]
    assert any("orders" in line for line in links) and not any("bot" in line for line in links)
    assert split_declared(root / "bot", ["MySQL"]) == ([], ["MySQL"])
    assert split_declared(root / "bot", ["MySQL"], libraries=[root / "orders"]) == (["MySQL"], []), "l'accès peut passer par un module commun"


def test_portfolio_projects_know_their_place(shop: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    record_source_notes(shop, out, [{"kind": "purpose", "subject": "shop-orders", "statement": "Tient les commandes à jour pour toute la boutique.",
                                     "evidence": [TAKE], "quote": "orders.findById(id)", "certainty": "fact"}])
    record_application_story(shop, out, CHAPTERS)
    result = analyze_portfolio(shop, out, analyze=lambda repo, folder: generate_daa(repo, folder / "daa", formats=["md", "html"]))
    assert not any(p["error"] for p in result["projects"])
    orders = (out / "projets/shop-orders/daa/daa.md").read_text(encoding="utf-8")
    assert "Tient les commandes à jour" in orders and "`src/main/java/org/shop/orders/OrderController.java:7-10`" in orders, "les chemins sont ceux du projet"
    assert "Fait partie de l'application :** shop" in orders and "Consulter une commande" in orders
    assert "Fait partie" not in (out / "projets/payroll/daa/daa.md").read_text(encoding="utf-8")
    assert "applications/shop/application.html" in (out / "index.html").read_text(encoding="utf-8")


def test_story_opens_every_document(shop: Path, tmp_path: Path) -> None:
    repo, out = shop / "shop-orders", tmp_path / "one"
    code = TAKE.partition("/")[2]
    told = _p("Ce service tient les commandes de la boutique et répond à ceux qui en demandent une.", code)
    before = generate_daa(repo, out / "daa", formats=["md"])
    plain = Path(before["generated_files"]["md"] if isinstance(before["generated_files"], dict) else before["generated_files"][0]).read_text(encoding="utf-8")
    assert "## 1. Périmètre et domaines" in plain, "sans récit, le dossier ne change pas"
    done = record_application_story(repo, out, {"essentiel": [told], "fragilites": [told], "parcours": [
        {"title": "Lire une commande", "narrative": [told], "steps": [{"source": "Client", "target": "OrderController", "action": "demande", "evidence": code},
                                                                      {"source": "OrderController", "target": "Client", "action": "répond", "evidence": code}]}]})
    assert not done["refused"]
    generate_daa(repo, out / "daa", formats=["md"])
    daa = (out / "daa/daa.md").read_text(encoding="utf-8")
    assert "## 1. L'essentiel" in daa and "inventaire de référence" in daa and daa.index("Lire une commande") < daa.index("Périmètre et domaines")
    generate_dex(repo, out / "dex")
    dex = (out / "dex/dex.md").read_text(encoding="utf-8")
    assert "### Ce que fait l'application" in dex and "### Ce qui peut casser" in dex
    bootstrap_spec_workspace(repo, out / "specs", render_initial_docs=True)
    draft = json.loads((out / "specs/work/spec-data.draft.json").read_text(encoding="utf-8"))
    assert "tient les commandes" in draft["purpose"]
    assert any("### Parcours de bout en bout" in p.read_text(encoding="utf-8") for p in (out / "specs").glob("*.md"))
    with use_project(repo, output_dirs=(out,)) as project:
        assert project.story is not None and (out / STORY_FILENAME).is_file()


def test_cli_imports_and_validates_the_story(shop: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from myarchitec.cli import main

    out, book = tmp_path / "out", tmp_path / "story.json"
    book.write_text(json.dumps({"chapters": CHAPTERS, "application": "shop"}), encoding="utf-8")
    assert main(["code-notes", str(out), "--source", str(shop), "--import", str(book)]) == 0
    assert main(["code-notes", str(out), "--validate", "all", "--author", "Alice"]) == 0
    assert "Récit validé : shop" in capsys.readouterr().out
