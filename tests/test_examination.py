"""Instruction de l'audit par un LLM : plan, contre-lecture, restitution et reprise."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace as bootstrap_audit
from myarchitec.report_mcp.dossier_front import write_dossier_front
from myarchitec.report_mcp.examination import _merged, build_audit_plan, record_examinations
from myarchitec.report_mcp.report_generator import generate_report
from myarchitec.report_mcp.review_queue import build_review_queue

PROPS = "src/main/resources/application.properties"
POM = "<project><modelVersion>4.0.0</modelVersion><groupId>org.shop</groupId><artifactId>shop</artifactId><version>1</version><dependencies><dependency>" \
      "<groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-actuator</artifactId></dependency></dependencies></project>\n"


@pytest.fixture()
def audit(tmp_path: Path) -> tuple[Path, Path]:
    repo, out = tmp_path / "shop", tmp_path / "out"
    (repo / PROPS).parent.mkdir(parents=True)
    (repo / "pom.xml").write_text(POM, encoding="utf-8")
    (repo / PROPS).write_text("server.port=8080\nmanagement.endpoints.web.exposure.include=*\n", encoding="utf-8")
    bootstrap_audit(repo, out)
    return repo, out / "audit-results.json"


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _actuator(path: Path) -> dict[str, Any]:
    return next(f for f in _load(path)["findings"] if "Actuator" in f["title"])


def _exam(fid: str, **changes: Any) -> dict[str, Any]:
    return {"id": fid, "verdict": "confirmed", "why": "Le port public de la boutique sert aussi les pages d'administration, sans contrôle d'accès.",
            "scenario": "Un visiteur télécharge une copie de la mémoire et y lit les coordonnées des clients.",
            "fix": "Exposer seulement `health`, et publier Actuator sur un port que le pare-feu ne laisse pas passer.",
            "evidence": [f"{PROPS}:1-2"], "quote": "management.endpoints.web.exposure.include=*",
            "counter_terms": ["SecurityFilterChain", "management.server.port"], "counter": "Aucune sécurité ni port de gestion séparé dans le dépôt.", **changes}


def test_plan_starts_with_what_weighs_most(audit: tuple[Path, Path]) -> None:
    repo, results = audit
    plan = build_audit_plan(results, repo, limit=20)
    first = plan["next"][0]
    assert first["kind"] == "finding" and first["severity"] in ("critical", "high") and first["counter_check_required"]
    actuator = next(x for x in plan["next"] if "Actuator" in x["title"])
    assert actuator["read"] and actuator["read"][0].startswith(PROPS) and "proxy" in actuator["look_for_the_opposite"]
    need = next(x for x in plan["next"] if x["kind"] == "requirement")
    assert need["gate"] == "blocking_cat" and need["criteria"] and need["expected_evidence"]


def test_examination_is_checked_and_changes_no_score(audit: tuple[Path, Path]) -> None:
    repo, results = audit
    before, fid = _load(results), _actuator(results)["finding_id"]
    bad = {
        "sans contre-lecture": _exam(fid, counter_terms=[]),
        "extrait inventé": _exam(fid, quote="management.endpoints.web.exposure.include=health"),
        "fichier absent": _exam(fid, evidence=["absent.yml:1"]),
        "texte du catalogue": _exam(fid, why=_actuator(results)["impact"]),
        "nuance sans criticité": _exam(fid, verdict="nuanced"),
        "nuance identique": _exam(fid, verdict="nuanced", proposed_severity=_actuator(results)["severity"]),
        "champ de l'outil": {**_exam(fid), "proofs_read": 9},
        "constat inconnu": _exam("F-999"),
    }
    for reason, raw in bad.items():
        done = record_examinations(results, repo, [raw])
        assert not done["accepted"] and done["refused"][0]["reason"], reason
    assert _load(results) == before, "un refus n'écrit rien"
    done = record_examinations(results, repo, [_exam(fid)], examiner="Modèle")
    assert done["accepted"] == [fid]
    after = _load(results)
    assert after["summary"] == before["summary"] and after["compliance_matrix"] == before["compliance_matrix"]
    seen = _actuator(results)["examination"]
    assert seen["searches"] == [{"term": "SecurityFilterChain", "matches": 0}, {"term": "management.server.port", "matches": 0}], "l'outil compte lui-même"
    assert seen["proofs_read"] == 1 and _actuator(results)["human_review"]["status"] == "pending", "la revue humaine reste à faire"
    assert fid not in {x["id"] for x in build_audit_plan(results, repo, limit=20)["next"]}
    queued = next(i for i in build_review_queue(results)["items"] if i["id"] == fid)
    assert "pages d'administration" in queued["examination"] and not queued["done"]


def test_missing_evidence_is_documented_not_judged(audit: tuple[Path, Path]) -> None:
    repo, results = audit
    need = next(x for x in build_audit_plan(results, repo, limit=20)["next"] if x["kind"] == "requirement")["id"]
    refused = record_examinations(results, repo, [{"id": need, "verdict": "refuted"}])
    assert "set_compliance_status" in refused["refused"][0]["reason"]
    raw = {"id": need, "verdict": "nothing_found", "counter": "Ni configuration ni script du dépôt ne traite ce sujet.", "counter_terms": ["flyway", "liquibase"]}
    # Une ligne citée comme repère n'a pas d'extrait à prouver ; un extrait faux reste refusé. Douze textes cherchés valent mieux que deux.
    raw |= {"evidence": ["pom.xml:1"], "counter_terms": [f"absent{i}" for i in range(12)]}
    assert "`quote`" in record_examinations(results, repo, [{**raw, "quote": "inventé de toutes pièces"}])["refused"][0]["reason"]
    assert record_examinations(results, repo, [raw])["accepted"] == [need]
    entry = next(c for c in _load(results)["compliance_matrix"] if c["req_id"] == need)
    assert entry["status"] == "not_verifiable" and entry["examination"]["verdict"] == "nothing_found"


def test_a_long_text_is_shortened_not_paid_twice(audit: tuple[Path, Path]) -> None:
    """Essai réel sur KafkaExplorer : une enquête entière refusée pour quelques caractères de trop."""
    repo, results = audit
    need = next(x for x in build_audit_plan(results, repo, limit=20)["next"] if x["kind"] == "requirement")["id"]
    raw = {"id": need, "verdict": "nothing_found", "counter": "Aucun script de reprise dans ce dépôt. " * 30, "counter_terms": ["absent1", "absent2"]}
    assert record_examinations(results, repo, [raw])["accepted"] == [need]
    kept = next(c for c in _load(results)["compliance_matrix"] if c["req_id"] == need)["examination"]["counter"]
    assert len(kept) <= 900 and kept.endswith("dépôt. […]")


def test_report_explains_in_this_code(audit: tuple[Path, Path]) -> None:
    repo, results = audit
    out, fid = results.parent, _actuator(results)["finding_id"]
    generate_report(results, out, source_path=repo, formats=["md", "html"], skip_validation=True)
    assert "Relecture de l'audit" not in (out / "architecture-overview.md").read_text(encoding="utf-8"), "sans relecture, le rapport ne change pas"
    record_examinations(results, repo, [_exam(fid)], examiner="Modèle")
    generate_report(results, out, source_path=repo, formats=["docx", "md", "html"], skip_validation=True)
    from docx import Document

    word = "\n".join([p.text for p in Document(str(next(out.glob("audit-*.docx")))).element.body.iter() if p.tag.endswith("}t") and p.text])
    for text in (word, (out / "architecture-overview.md").read_text(encoding="utf-8"), (out / "audit-dashboard.html").read_text(encoding="utf-8")):
        assert "Un visiteur télécharge une copie" in text and "Un LLM a relu 1 des" in text


def test_reading_survives_a_new_analysis_only_if_the_code_did_not_move(audit: tuple[Path, Path]) -> None:
    repo, results = audit
    record_examinations(results, repo, [_exam(_actuator(results)["finding_id"])])
    bootstrap_audit(repo, results.parent)
    assert _actuator(results)["examination"]["verdict"] == "confirmed"
    (repo / "src/main/resources/application-prod.properties").write_text("management.server.port=9090\n", encoding="utf-8")
    bootstrap_audit(repo, results.parent)
    assert _actuator(results)["examination"] is None, "la recherche donnerait maintenant un autre résultat"
    assert any("non reprise" in x for x in _load(results)["metadata"]["limitations"])


def test_overlapping_passages_are_read_once() -> None:
    assert _merged(["a.yml:13-31", "b.java:4", "a.yml:16-40", "a.yml:60-70", "c.tf"]) == ["c.tf", "a.yml:13-40", "a.yml:60-70", "b.java:4"]


def test_not_applicable_needs_a_real_absence(audit: tuple[Path, Path]) -> None:
    repo, results = audit
    before = _load(results)["summary"]
    raw = {"id": "STD-013", "verdict": "not_applicable", "why": "La boutique n'échange aucun message : tout passe par ses pages web.",
           "counter": "Aucun client de messagerie dans les dépendances ni le code.", "counter_terms": ["kafka", "rabbitmq"]}
    for bad, reason in (({"counter_terms": ["kafka", "actuator"]}, "« actuator »"), ({"id": "STD-016"}, "toute application"), ({"why": ""}, "`why`")):
        assert reason in record_examinations(results, repo, [{**raw, **bad}])["refused"][0]["reason"]
    assert record_examinations(results, repo, [raw])["accepted"] == ["STD-013"]
    data = _load(results)
    assert data["summary"] == before, "une proposition ne change ni le statut ni la couverture"
    assert "sans objet" in next(i for i in build_review_queue(results)["items"] if i["id"] == "STD-013")["examination"].casefold()
    front = write_dossier_front(results.parent, "shop")
    assert "sans objet" in Path(front["synthesis_md"]).read_text(encoding="utf-8")
    questions = Path(front["questions_md"]).read_text(encoding="utf-8")
    assert "Exigences proposées « sans objet » (1)" in questions and questions.count("`STD-013`") == 1
