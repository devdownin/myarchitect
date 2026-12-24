"""Gabarits Helm lus par un LLM, réponses proposées aux questions ouvertes, et contre-lecture des dossiers."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_dat_code_reading import ORDERS, model_of, note, refusal, shop  # noqa: F401

from myarchitec.common.answers import READABLE_TOPICS, TOPICS, parse_answers
from myarchitec.common.dossier_text import still_written
from myarchitec.dat import generate_dat
from myarchitec.repo_mcp.reading_plan import build_reading_plan, record_source_notes
from myarchitec.report_mcp.answer_desk import list_answers
from myarchitec.report_mcp.dossier_front import write_dossier_front

TEMPLATE = """apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ .Release.Name }}-orders
spec:
  replicas: {{ .Values.replicas }}
  template:
    spec:
      automountServiceAccountToken: false
      securityContext:
        runAsUser: 1000
      containers:
        - name: orders
          image: {{ .Values.image }}
"""


@pytest.fixture
def charted(shop: Path) -> Path:  # noqa: F811
    chart = shop / "charts" / "shop"
    (chart / "templates").mkdir(parents=True)
    (chart / "Chart.yaml").write_text("apiVersion: v2\nname: shop\nversion: 1.0.0\n", encoding="utf-8")
    (chart / "values.yaml").write_text("replicas: 3\nimage: shop/orders:1.0\n", encoding="utf-8")
    (chart / "templates" / "orders.yaml").write_text(TEMPLATE, encoding="utf-8")
    return shop


def deployment(**over: object) -> dict[str, object]:
    return note("deployment", "Trois instances sous Kubernetes", **{
        "statement": "La charte déploie trois instances du service des commandes.", "evidence": ["charts/shop/values.yaml:1-2", "charts/shop/templates/orders.yaml:1-14"],
        "quote": "replicas: 3", "covers": ["orders"], "errors": "Docker Compose n'en lance qu'une.", **over})


def answer(**over: object) -> dict[str, object]:
    return note("answer", "Identités techniques", **{
        "statement": "Les pods tournent sous l'utilisateur 1000 et ne reçoivent pas de jeton du cluster.", "evidence": ["charts/shop/templates/orders.yaml:7-11"],
        "quote": "runAsUser: 1000", "covers": ["acces.identites-techniques"], "preconditions": "Que la charte sert en production.", **over})


def contradiction(**over: object) -> dict[str, object]:
    return note("contradiction", "Le paiement précède l'enregistrement", **{
        "statement": "Le code encaisse avant d'enregistrer la commande.", "preconditions": "Enregistre la commande, puis encaisse le paiement.", "postconditions": "Inverser les deux étapes.", **over})


def role(statement: str) -> dict[str, object]:
    return note("component", "orders-service", statement=statement)


def test_helm_templates_are_read_and_compared_to_compose(charted: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    target = next(t for t in build_reading_plan(charted, out, limit=40)["next"] if t["kind"] == "deployment")
    assert target["read"][:2] == ["charts/shop/values.yaml:1-2", "charts/shop/templates/orders.yaml:1-14"]
    assert not record_source_notes(charted, out, [deployment()])["refused"]
    generate_dat(charted, out / "dat", formats=("md", "json"))
    chapter = (out / "dat" / "dat.md").read_text(encoding="utf-8").split("\n## 7. ")[1].split("\n### 7.1")[0]
    assert "**Trois instances sous Kubernetes.**" in chapter and "**Écart avec Docker Compose :** Docker Compose n'en lance qu'une." in chapter


def test_proposed_answer_never_closes_the_question(charted: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    generate_dat(charted, out / "dat", formats=("json",))
    before = {q.topic for q in model_of(out).open_questions}
    target = next(t for t in build_reading_plan(charted, out, limit=40)["next"] if t["kind"] == "answer" and t["to_cover"] == ["acces.identites-techniques"])
    assert any(r.startswith("charts/shop/templates/orders.yaml") for r in target["read"])
    assert not record_source_notes(charted, out, [answer()])["refused"]
    generate_dat(charted, out / "dat", formats=("md", "json"))
    model = model_of(out)
    assert {q.topic for q in model.open_questions} == before and not model.answered_questions
    assert "#### Réponses proposées, à valider" in (out / "dat" / "dat.md").read_text(encoding="utf-8")

    write_dossier_front(out, project="shop")
    raw = (out / "myarchitec.answers.yml").read_text(encoding="utf-8")
    assert "# Proposition d'un LLM, à vérifier : Les pods tournent" in raw
    assert parse_answers(raw).answers == {}
    assert "Les pods tournent" in (out / "questions.md").read_text(encoding="utf-8")
    item = next(i for i in list_answers(out)["items"] if i["id"] == "acces.identites-techniques")
    assert item["state"] == "open" and item["answer"] == "" and item["suggestion"].startswith("Les pods tournent")


def test_contradiction_disappears_once_the_sentence_is_fixed(shop: Path, tmp_path: Path) -> None:  # noqa: F811
    out = tmp_path / "out"
    record_source_notes(shop, out, [role("Enregistre la commande, puis encaisse le paiement.")])
    generate_dat(shop, out / "dat", formats=("md", "json"))
    assert not record_source_notes(shop, out, [contradiction()])["refused"]
    generate_dat(shop, out / "dat", formats=("md", "json"))
    assert "Contradictions entre les dossiers et le code" in (out / "dat" / "dat.md").read_text(encoding="utf-8")
    record_source_notes(shop, out, [role("Encaisse le paiement, puis enregistre la commande.")])
    generate_dat(shop, out / "dat", formats=("md", "json"))
    assert model_of(out).contradictions == []
    assert "Contradictions" not in (out / "dat" / "dat.md").read_text(encoding="utf-8")


def test_counter_reading_comes_once_everything_is_read(shop: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    out = tmp_path / "out"
    record_source_notes(shop, out, [role("Enregistre la commande, puis encaisse le paiement du client.")])
    generate_dat(shop, out / "dat", formats=("md", "json"))
    assert "cross_check" not in build_reading_plan(shop, out)
    monkeypatch.setattr("myarchitec.repo_mcp.reading_plan._done", lambda *_a: True)
    claims = build_reading_plan(shop, out)["cross_check"]["claims"]
    mine = next(c for c in claims if "encaisse le paiement" in c["claim"])
    assert mine["read"] == f"{ORDERS}/java/shop/OrderController.java:5-9"
    assert all(still_written(c["claim"], [(out / c["document"]).read_text(encoding="utf-8")]) for c in claims), "chaque phrase proposée doit pouvoir être recopiée"


@pytest.mark.parametrize(("raw", "said"), [
    (deployment(evidence=[f"{ORDERS}/java/shop/OrderController.java:5-9"], quote="payments.charge(order);"), "manifeste"),
    (deployment(covers=["billing"]), "absente(s) des lignes citées : billing"),
    (answer(covers=["application.criticite"]), "le code ne peut pas y répondre"),
    (answer(covers=["invente"]), "une seule question"),
    (contradiction(), "recopier la phrase exacte"),
])
def test_unsupported_claims_are_refused(charted: Path, tmp_path: Path, raw: dict[str, object], said: str) -> None:
    assert said in refusal(charted, tmp_path / "out", raw)


def test_readable_topics_are_known_questions() -> None:
    assert set(READABLE_TOPICS) <= set(TOPICS)


def test_plan_survives_an_unreadable_dossier(shop: Path, tmp_path: Path) -> None:  # noqa: F811
    (tmp_path / "dat").mkdir()
    (tmp_path / "dat" / "dat-knowledge.json").write_text("{", encoding="utf-8")
    assert build_reading_plan(shop, tmp_path)["next"]
