"""Lectures qui remplissent un document : cas d'usage par intention, vocabulaire, brouillons d'exploitation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from myarchitec.dex import generate_dex
from myarchitec.dex.drafts import step_parts
from myarchitec.dex.inputs import DEX_FILENAME
from myarchitec.repo_mcp.reading_plan import build_reading_plan, record_source_notes
from myarchitec.report_mcp.spec_bootstrap import bootstrap_spec_workspace

CONTROLLER = """package shop;

@Controller
public class CustomerController {
    @GetMapping("/customers/new")
    public String form() {
        return "customers/form";
    }

    @PostMapping("/customers/new")
    public String create(Customer customer) {
        customers.save(customer);
        return "redirect:/customers";
    }

    @GetMapping("/customers.html")
    public String list() {
        return "customers/list";
    }
}
"""
ENTITY = """package shop;

@Entity
@Table(name = "customers")
public class Customer {
    @Id
    private Long id;
    private String name;
}
"""
K8S = """apiVersion: apps/v1
kind: Deployment
metadata:
  name: shop
spec:
  replicas: 1
  template:
    spec:
      containers:
        - name: shop
          image: registry.example/shop:1.4.0
"""
BASE = "src/main/java/shop"


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    (root / BASE).mkdir(parents=True)
    (root / "k8s").mkdir()
    (root / "pom.xml").write_text("<project><artifactId>shop</artifactId><dependencies><dependency><artifactId>spring-boot-starter-data-jpa</artifactId></dependency>"
                                  "<dependency><artifactId>spring-boot-starter-web</artifactId></dependency></dependencies></project>\n", encoding="utf-8")
    (root / BASE / "CustomerController.java").write_text(CONTROLLER, encoding="utf-8")
    (root / BASE / "Customer.java").write_text(ENTITY, encoding="utf-8")
    (root / "k8s" / "shop.yml").write_text(K8S, encoding="utf-8")
    return root


def usecase(**over: object) -> dict[str, object]:
    return {"kind": "usecase", "subject": "Inscrire un client", "statement": "Le vendeur saisit les coordonnées d'un nouveau client.",
            "evidence": [f"{BASE}/CustomerController.java:5-14"], "quote": "customers.save(customer);", "covers": ["GET /customers/new", "POST /customers/new"],
            "steps": ["Ouvrir le formulaire.", "Enregistrer."], "postconditions": "Le client existe.", **over}


def term(**over: object) -> dict[str, object]:
    return {"kind": "term", "subject": "Client", "statement": "Personne qui achète dans la boutique, connue par son nom.",
            "evidence": [f"{BASE}/Customer.java:3-9"], "quote": "public class Customer", "covers": ["Customer", "customers"], **over}


def procedure(**over: object) -> dict[str, object]:
    return {"kind": "procedure", "subject": "Retour arrière", "statement": "Kubernetes revient au déploiement précédent de la boutique.",
            "evidence": ["k8s/shop.yml:1-11"], "quote": "image: registry.example/shop:1.4.0", "covers": ["OPS-006"],
            "steps": ["Lire l'historique : `kubectl rollout history deployment/shop -n <namespace>`", "Revenir : `kubectl rollout undo deployment/shop -n <namespace>`"],
            "postconditions": "La version précédente répond.", "errors": "Déployer la version précédente par son empreinte.", **over}


def incident(**over: object) -> dict[str, object]:
    return {"kind": "incident", "subject": "Boutique arrêtée", "statement": "Une seule instance : si elle tombe, la boutique est fermée.",
            "evidence": ["k8s/shop.yml:1-11"], "quote": "replicas: 1", "covers": ["indisponibilite"],
            "steps": ["Lire l'état : `kubectl get pods -n <namespace>`", "Redémarrer avec OPS-003."], "postconditions": "La boutique répond pendant 15 minutes.", **over}


def test_a_path_is_not_a_kubernetes_resource(shop: Path, tmp_path: Path) -> None:
    raw = procedure(steps=["Lire : `docker compose -f stock-service/docker-compose.yml ps`", "Revenir : `kubectl rollout undo deployment/shop -n x`"])
    assert not record_source_notes(shop, tmp_path / "out", [raw])["refused"]


def test_plan_says_what_is_left_to_cover(shop: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    found = {t["kind"]: t for t in build_reading_plan(shop, out, limit=40)["next"] if t.get("to_cover")}
    assert found["usecase"]["to_cover"] == ["GET /customers/new", "POST /customers/new", "GET /customers.html"]
    assert found["term"]["to_cover"] == ["Customer"] and "OPS-001" in found["procedure"]["to_cover"] and found["procedure"]["read"][0].startswith("k8s/shop.yml")
    assert "OPS-013" not in found["procedure"]["to_cover"] and "messagerie" not in found["incident"]["to_cover"]
    assert not record_source_notes(shop, out, [usecase(), term()])["refused"]
    after = {t["kind"]: t for t in build_reading_plan(shop, out, limit=40)["next"] if t.get("to_cover")}
    assert after["usecase"]["to_cover"] == ["GET /customers.html"] and "term" not in after


@pytest.mark.parametrize(("raw", "reason"), [
    (usecase(subject="POST /customers/new"), "l'intention"),
    (usecase(covers=["GET /orders"]), "inconnu : GET /orders"),
    (usecase(covers=[]), "`covers`"),
    (term(covers=["Invoice"]), "Invoice"),
    (procedure(covers=["OPS-013"]), "revient à l'exploitation"),
    (procedure(covers=["OPS-099"]), "OPS-099"),
    (procedure(errors=""), "`errors`"),
    (procedure(steps=["Lire", "Revenir : `kubectl rollout undo deployment/payment -n x`"]), "payment"),
    (incident(covers=["incendie"]), "incendie"),
    ({**usecase(), "kind": "flow"}, "`covers` ne sert"),
])
def test_unfounded_note_is_refused(shop: Path, tmp_path: Path, raw: dict[str, object], reason: str) -> None:
    assert reason in record_source_notes(shop, tmp_path / "out", [raw])["refused"][0]["reason"]


def test_specifications_follow_intentions(shop: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    before = json.loads(Path(bootstrap_spec_workspace(shop, out / "specs")["files"]["draft"]).read_text(encoding="utf-8"))
    assert [u["title"] for u in before["use_cases"]] == [
        "Consulter « customers new » (GET /customers/new)", "Créer « customers » (POST /customers/new)", "Consulter « customers » (GET /customers.html)"] and before["glossary"] == []
    record_source_notes(shop, out, [usecase(), term()])
    after = json.loads(Path(bootstrap_spec_workspace(shop, out / "specs")["files"]["draft"]).read_text(encoding="utf-8"))
    assert [u["title"] for u in after["use_cases"]] == ["Inscrire un client", "Consulter « customers » (GET /customers.html)"], "une route non couverte garde son cas d'usage"
    assert after["use_cases"][0]["trigger"] == "`GET /customers/new`, `POST /customers/new`" and after["use_cases"][0]["info_level"] == "deduction"
    assert after["glossary"][0]["term"].startswith("Client") and [d["name"] for d in after["functional_domains"]] == ["Client (`customers`)"]
    assert after["coverage"]["use_cases"] == {"found": 3, "kept": 3} and not after["coverage"]["partial"]


def test_drafts_help_but_do_not_count(shop: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    before = generate_dex(shop, out / "dex", formats=["md", "json"])["summary"]
    assert not (out / "dex" / "brouillons-dex.yml").exists()
    record_source_notes(shop, out, [procedure(), incident()])
    done = generate_dex(shop, out / "dex", formats=["md", "json", "docx", "html"])
    assert {k: done["summary"][k] for k in ("score", "blocking", "verdict")} == {k: before[k] for k in ("score", "blocking", "verdict")}
    text = (out / "dex" / "dex.md").read_text(encoding="utf-8")
    assert "OPS-006 : Retour arrière (brouillon)" in text and "kubectl rollout undo deployment/shop" in text and "16.5 Brouillons de fiches" in text
    draft = yaml.safe_load(Path(done["generated_files"]["drafts"]).read_text(encoding="utf-8"))
    assert draft["procedures"][0]["role"] == "" and draft["incidents"][0]["escalation"] == ""
    # Recopié tel quel, un brouillon reste incomplet : il faut une personne pour nommer le rôle.
    (shop / DEX_FILENAME).write_text(yaml.safe_dump({"version": 1, "procedures": draft["procedures"]}, allow_unicode=True), encoding="utf-8")
    assert any("OPS-006" in b and "incomplète" in b for b in generate_dex(shop, out / "dex", formats=["md"])["summary"]["blocking"])
    draft["procedures"][0]["role"] = "Astreinte"
    (shop / DEX_FILENAME).write_text(yaml.safe_dump({"version": 1, "procedures": draft["procedures"]}, allow_unicode=True), encoding="utf-8")
    assert not any("OPS-006" in b for b in generate_dex(shop, out / "dex", formats=["md"])["summary"]["blocking"])
    assert "Retour arrière (brouillon)" not in (out / "dex" / "dex.md").read_text(encoding="utf-8"), "la procédure adoptée remplace le brouillon"


def test_command_is_split_from_its_action() -> None:
    assert step_parts("Suivre : `kubectl rollout status deployment/shop`") == ("Suivre", "kubectl rollout status deployment/shop")
    assert step_parts("Chercher `Exception` dans les journaux.") == ("Chercher `Exception` dans les journaux.", "")
