"""Chapitres du DAT remplis par la lecture du code : rôle des blocs, systèmes externes, stratégie, ADR proposées, scénarios."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from myarchitec.common.evidence_links import EvidenceLinker
from myarchitec.dat import generate_dat
from myarchitec.dat.code_reading import block_named, short_ref
from myarchitec.dat.models import ArchitectureKnowledgeModel
from myarchitec.repo_mcp.reading_plan import build_reading_plan, record_source_notes

CONTROLLER = """package shop;

@RestController
public class OrderController {
    @PostMapping("/orders")
    public Order create(@RequestBody Order order) {
        payments.charge(order);
        return orders.save(order);
    }
}
"""
SETTINGS = """spring:
  application:
    name: orders-service
stripe:
  api-key: ${STRIPE_API_KEY:not-set}
"""
MAIN = """package shop;

@SpringBootApplication
public class App {
    public static void main(String[] args) { SpringApplication.run(App.class, args); }
}
"""
ORDERS = "orders-service/src/main"


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    root.mkdir()
    (root / "pom.xml").write_text("<project><artifactId>shop</artifactId><packaging>pom</packaging><modules><module>orders-service</module>"
                                  "<module>stock-service</module><module>config-server</module></modules></project>\n", encoding="utf-8")
    (root / "docker-compose.yml").write_text("services:\n  orders-service:\n    image: shop/orders\n    depends_on: [config-server]\n  config-server:\n    image: shop/config\n", encoding="utf-8")
    for name in ("orders-service", "stock-service", "config-server"):
        (root / name / "src/main/java/shop").mkdir(parents=True)
        (root / name / "src/main/resources").mkdir()
        (root / name / "pom.xml").write_text(f"<project><artifactId>{name}</artifactId><dependencies><dependency><artifactId>spring-boot-starter-web</artifactId></dependency></dependencies></project>\n",
                                             encoding="utf-8")
        (root / name / "src/main/java/shop/App.java").write_text(MAIN, encoding="utf-8")
    (root / ORDERS / "java/shop/OrderController.java").write_text(CONTROLLER, encoding="utf-8")
    (root / ORDERS / "resources/application.yml").write_text(SETTINGS, encoding="utf-8")
    return root


def note(kind: str, title: str, **over: object) -> dict[str, object]:
    return {"kind": kind, "subject": title, "statement": "Enregistre les commandes des clients et déclenche leur paiement.",
            "evidence": [f"{ORDERS}/java/shop/OrderController.java:5-9"], "quote": "payments.charge(order);", **over}


def stripe(**over: object) -> dict[str, object]:
    return note("external", "Stripe", statement="Encaisse le paiement de chaque commande passée.", evidence=[f"{ORDERS}/resources/application.yml:4-5"], quote="api-key: ${STRIPE_API_KEY:not-set}",
                **{"covers": ["orders-service"], "preconditions": "Le montant part, un reçu revient.", "errors": "Aucune commande ne passe.", **over})


def decision(**over: object) -> dict[str, object]:
    return note("decision", "Payer avant d'enregistrer", **{"preconditions": "Le paiement peut échouer.", "postconditions": "Un paiement peut rester sans commande.",
                                                            "covers": ["Enregistrer d'abord, puis payer"], **over})


def scenario(**over: object) -> dict[str, object]:
    return note("scenario", "Passer une commande", **{"covers": ["orders-service"], "steps": ["Le client envoie sa commande.", "Le service encaisse.", "Il l'enregistre."],
                                                      "errors": "Sans paiement, rien n'est enregistré.", **over})


def every() -> list[dict[str, object]]:
    return [note("component", "orders-service"), stripe(), decision(), scenario(),
            note("strategy", "Un service par domaine", statement="Les commandes et le stock vivent dans deux services distincts.")]


def model_of(out: Path) -> ArchitectureKnowledgeModel:
    return ArchitectureKnowledgeModel.model_validate(json.loads((out / "dat" / "dat-knowledge.json").read_text(encoding="utf-8")))


def refusal(shop: Path, out: Path, raw: dict[str, object]) -> str:
    refused = record_source_notes(shop, out, [raw])["refused"]
    return str(refused[0]["reason"]) if refused else ""


def test_each_reading_reaches_its_chapter(shop: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert not record_source_notes(shop, out, every(), reader="modèle")["refused"]
    generate_dat(shop, out / "dat")
    text = (out / "dat" / "dat.md").read_text(encoding="utf-8")
    chapter = {i: text.split(f"\n## {i}. ")[1].split("\n## ")[0] for i in range(3, 10)}
    assert "| **Stripe** |" in chapter[3] and "Aucune commande ne passe." in chapter[3]
    assert "**Un service par domaine.** Les commandes" in chapter[4]
    row = next(x for x in chapter[5].splitlines() if x.startswith("| `orders-service`"))
    assert "déclenche leur paiement" in row and "`orders-service/…/OrderController.java:5-9`" in row
    assert "Composant détecté dans `stock-service`" in chapter[5]
    assert "### Passer une commande" in chapter[6] and "- **Étape 3.** Il l'enregistre." in chapter[6] and "Sans paiement" in chapter[6]
    assert "PROPOSED_TO_CONFIRM" in chapter[9] and "Un paiement peut rester sans commande." in chapter[9] and "Enregistrer d'abord, puis payer" in chapter[9]
    assert "## Lecture du code par un LLM" not in text, "tout est déjà dit dans les chapitres"
    assert (out / "dat" / "dat.docx").is_file()


def test_external_system_is_linked_to_its_caller(shop: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    record_source_notes(shop, out, [stripe(covers=["orders-service"])])
    generate_dat(shop, out / "dat", formats=("json",))
    diagram = next(d for d in model_of(out).c4_diagrams if d.level == "container")
    name = {e.id: e.name for e in diagram.elements}
    assert [name[r.source_id] for r in diagram.relations if name[r.target_id] == "Stripe"] == ["orders-service"]


def test_without_reading_the_chapters_do_not_change(shop: Path, tmp_path: Path) -> None:
    generate_dat(shop, tmp_path / "dat")
    text = (tmp_path / "dat" / "dat.md").read_text(encoding="utf-8")
    assert "LLM" not in text and "9.3" not in text and "Systèmes externes" not in text


def test_reading_does_not_raise_completeness(shop: Path, tmp_path: Path) -> None:
    before = generate_dat(shop, tmp_path / "a", formats=("json",))["completeness"]
    record_source_notes(shop, tmp_path / "out", every())
    after = generate_dat(shop, tmp_path / "out" / "dat", formats=("json",))["completeness"]
    assert (after["status"], after["covered_sections"]) == (before["status"], before["covered_sections"])


def test_decision_without_consequences_stays_a_plain_reading(shop: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    record_source_notes(shop, out, [decision(postconditions="")])
    generate_dat(shop, out / "dat", formats=("md", "json"))
    assert model_of(out).adrs_proposed == []
    assert "Choix de conception visibles dans le code" in (out / "dat" / "dat.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("status", ["VALIDATED", "REJECTED"])
def test_human_decision_on_a_proposed_adr_survives(shop: Path, tmp_path: Path, status: str) -> None:
    out = tmp_path / "out"
    record_source_notes(shop, out, [decision()])
    generate_dat(shop, out / "dat", formats=("json",))
    model = model_of(out)
    adr = model.adrs_proposed.pop()
    if status == "VALIDATED":
        adr.status = "VALIDATED"
        model.adrs_validated.append(adr)
        (out / "code-notes.json").unlink()  # la lecture disparaît, la décision humaine reste
    else:
        model.generation_warnings.append(f"ADR {adr.adr_id} rejetée par Ada")
    (out / "dat" / "dat-knowledge.json").write_text(json.dumps(model.model_dump(mode="json")), encoding="utf-8")
    for _ in range(2):
        generate_dat(shop, out / "dat", formats=("json",))
        after = model_of(out)
        assert after.adrs_proposed == []
        assert [a.title for a in after.adrs_validated] == ([adr.title] if status == "VALIDATED" else [])


@pytest.mark.parametrize(("raw", "said"), [
    (stripe(subject="Adyen"), "n'apparaît pas dans les lignes citées"),
    (stripe(covers=["billing-service"]), "bloc(s) inconnu(s) billing-service"),
    (stripe(errors=""), "`errors`"),
    (scenario(steps=["Un.", "Deux."]), "au moins 3 étapes"),
    (scenario(covers=["orders-service", "billing-service"]), "bloc(s) inconnu(s) billing-service"),
])
def test_unsupported_claims_are_refused(shop: Path, tmp_path: Path, raw: dict[str, object], said: str) -> None:
    assert said in refusal(shop, tmp_path / "out", raw)


def test_plan_asks_for_the_architecture_chapters(shop: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    asked = {(t["kind"], t["subject"]) for t in build_reading_plan(shop, out, limit=40)["next"]}
    assert {"external", "strategy", "decision", "scenario"} <= {k for k, _s in asked} and ("component", "config-server") in asked
    record_source_notes(shop, out, every())
    left = {t["kind"] for t in build_reading_plan(shop, out, limit=40)["next"]}
    assert "external" not in left and "decision" in left, "une seule décision ne suffit pas à plusieurs services"


def test_short_reference_still_leads_to_the_file() -> None:
    linker = EvidenceLinker("https://github.com/o/r", "github", "abc", frozenset({"a/src/main/App.java", "a/x/conf.yml", "a/y/conf.yml"}))
    assert linker.url("a/…/App.java:1-2") == "https://github.com/o/r/blob/abc/a/src/main/App.java#L1-L2"
    assert linker.url("a/…/conf.yml:1") is None, "deux fichiers possibles : pas de lien"


def test_block_names_and_short_references() -> None:
    blocks = ["shop-orders-service", "shop-stock-service"]
    assert block_named("orders-service", blocks) == "shop-orders-service"
    assert block_named("service", blocks) is None
    assert short_ref("a/src/main/App.java:1-2") == "a/…/App.java:1-2" and short_ref("a/App.java:1") == "a/App.java:1"
