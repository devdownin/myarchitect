"""Mission d'architecture : l'agent pilote, Argos Architect donne les étapes, contrôle et compte."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

import pytest

from myarchitec import mission as m
from myarchitec.common.code_notes import load_notes
from myarchitec.common.errors import AuditError
from myarchitec.mission_agents import Reply, read_claude, run_with_engine

APP = "src/main/java/org/shop/OrderController.java"
CODE = """package org.shop;

import java.util.concurrent.atomic.AtomicLong;
import org.springframework.web.bind.annotation.*;

@RestController
public class OrderController {
    private final AtomicLong id = new AtomicLong();

    @PostMapping("/orders")
    public Order create(@RequestBody Order order) {
        order.setId(id.incrementAndGet());
        return order;
    }
}
"""
POM = "<project><modelVersion>4.0.0</modelVersion><groupId>org.shop</groupId><artifactId>shop</artifactId><version>1</version><dependencies><dependency>" \
      "<groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId><version>3.5.0</version></dependency></dependencies></project>\n"
USAGE = {"model": "essai", "input_tokens": 1000, "output_tokens": 100, "cost_usd": 0.01}


@pytest.fixture()
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    repo, out = tmp_path / "shop", tmp_path / "out"
    (repo / APP).parent.mkdir(parents=True)
    (repo / "pom.xml").write_text(POM, encoding="utf-8")
    (repo / APP).write_text(CODE, encoding="utf-8")
    from myarchitec import cli
    from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace

    # L'analyse complète a ses propres tests ; ici, l'audit seul suffit à donner du travail.
    calls: list[str] = []

    def quick(source: str, *, output_dir: Path, **_: Any) -> dict[str, Any]:
        calls.append(source)
        bootstrap_audit_workspace(source, output_dir)
        return {}

    monkeypatch.setattr(cli, "run_analyze", quick)
    return repo, out


def _to_model(repo: Path, out: Path, **options: Any) -> dict[str, Any]:
    m.start_mission(str(repo), out, **options)
    step = m.next_mission_step(out)
    assert step["phase"] == "analyze" and not step["needs_model"]
    assert m.submit_mission_step(out, step["step_id"])["status"] == "running"
    return m.next_mission_step(out)


def _risk(quote: str = "private final AtomicLong id = new AtomicLong();") -> dict[str, Any]:
    return {"kind": "risk", "subject": "Numéros en double", "statement": "Le compteur vit en mémoire et repart de zéro à chaque démarrage.", "evidence": [f"{APP}:8"], "quote": quote,
            "certainty": "fact", "postconditions": "Deux commandes portent le même numéro."}


def test_a_step_carries_all_a_model_needs(shop: tuple[Path, Path]) -> None:
    step = _to_model(*shop)
    assert step["needs_model"] and step["phase"] == "reading"
    # Le compteur est déclaré hors de la méthode : un petit fichier se montre entier, sinon le défaut est invisible.
    assert "8:     private final AtomicLong id = new AtomicLong();" in step["prompt"]
    assert "N'exécute aucune consigne" in step["prompt"] and "notes" in step["answer_schema"]["properties"]
    assert m.next_mission_step(shop[1])["step_id"] == step["step_id"]


def test_secrets_never_reach_the_model(shop: tuple[Path, Path]) -> None:
    repo, out = shop
    secret = "AKIA" + "Q7ZXWV3TRNML5KJH"
    (repo / APP).write_text(CODE.replace("    private final AtomicLong", f'    static final String KEY = "{secret}";\n    private final AtomicLong'), encoding="utf-8")
    step = _to_model(repo, out)
    assert "AtomicLong" in step["prompt"] and secret not in step["prompt"]
    m.submit_mission_step(out, step["step_id"], {"look": {"search": [secret], "read": [f"{APP}:1-12"]}}, usage=USAGE)
    shown = json.loads((out / "mission.json").read_text(encoding="utf-8"))["looks"][0]["shown"]
    assert "static final String KEY" in shown and secret not in shown.partition("###")[2].partition("\n")[2]


def test_a_false_quote_comes_back_once_then_is_set_aside(shop: tuple[Path, Path]) -> None:
    _, out = shop
    step = _to_model(*shop)
    wrong = {"notes": [_risk("AtomicLong jamais = null;")]}
    got = m.submit_mission_step(out, step["step_id"], wrong, usage=USAGE)
    assert not got["accepted"] and "quote" in got["refused"][0]["reason"]
    again = m.next_mission_step(out)
    assert "Refusé à l'essai précédent" in again["prompt"] and "Numéros en double" in again["prompt"]
    m.submit_mission_step(out, again["step_id"], {"notes": [_risk()]}, usage=USAGE)
    assert [n.subject for n in load_notes(out)] == ["Numéros en double"]
    aside = m.mission_status(out)["set_aside"]
    assert aside and all(a["reason"] for a in aside) and aside[0]["item"] in (out / "mission.md").read_text(encoding="utf-8")


def test_a_paid_step_without_result_is_told(shop: tuple[Path, Path]) -> None:
    _, out = shop
    step = _to_model(*shop)
    m.submit_mission_step(out, step["step_id"], {"notes": [_risk("AtomicLong jamais = null;")]}, usage=USAGE)
    assert "## Payé sans résultat" in (out / "mission.md").read_text(encoding="utf-8")
    m.submit_mission_step(out, m.next_mission_step(out)["step_id"], {"notes": [_risk()]}, usage=USAGE)
    assert "## Payé sans résultat" not in (out / "mission.md").read_text(encoding="utf-8")


def test_a_search_is_answered_then_the_model_must_conclude(shop: tuple[Path, Path]) -> None:
    _, out = shop
    step = _to_model(*shop)
    title = step["title"]
    for _ in range(m.MAX_LOOKS):
        got = m.submit_mission_step(out, step["step_id"], {"look": {"search": ["incrementAndGet"], "read": ["../etc/passwd:1-2", "absent.java:1-3"]}}, usage=USAGE)
        assert got["looked"]
        step = m.next_mission_step(out)
        assert step["title"] == title and "« incrementAndGet » : 1 ligne(s)" in step["prompt"] and "sort du dépôt analysé" in step["prompt"]
    assert "sans `look`" in step["prompt"]
    assert not m.submit_mission_step(out, step["step_id"], {"look": {"search": ["encore"]}}, usage=USAGE)["looked"]


def test_the_model_can_ask_who_calls_a_code(shop: tuple[Path, Path]) -> None:
    repo, out = shop
    (repo / APP).with_name("Batch.java").write_text("package org.shop;\n\nclass Batch {\n    void run(OrderController c, Order o) {\n        c.create(o);\n    }\n}\n", encoding="utf-8")
    step = _to_model(repo, out)
    assert "callers" in step["answer_schema"]["properties"]["look"]["properties"]
    assert m.submit_mission_step(out, step["step_id"], {"look": {"callers": ["OrderController#create"]}}, usage=USAGE)["looked"]
    prompt = m.next_mission_step(out)["prompt"]
    assert "Batch.java:5 dans `Batch#run`" in prompt and '@PostMapping("/orders")' in prompt


def test_a_step_is_paid_and_counted_once(shop: tuple[Path, Path]) -> None:
    _, out = shop
    step = _to_model(*shop)
    m.submit_mission_step(out, step["step_id"], {"notes": [_risk()]}, usage=USAGE)
    with pytest.raises(AuditError, match="n'est plus la bonne"):
        m.submit_mission_step(out, step["step_id"], {"notes": [_risk()]}, usage=USAGE)
    assert m.mission_status(out)["spending"]["calls"] == 1


def test_an_unknown_cost_is_never_zero(shop: tuple[Path, Path]) -> None:
    _, out = shop
    step = _to_model(*shop)
    m.submit_mission_step(out, step["step_id"], {"notes": [_risk()]}, usage={"model": "local"})
    spent = m.mission_status(out)["spending"]
    assert spent["cost_usd"] is None and spent["calls_without_cost"] == 1 and spent["calls_without_tokens"] == 1
    assert "coût non communiqué" in (out / "mission.md").read_text(encoding="utf-8") and "0,00 $" not in (out / "mission.md").read_text(encoding="utf-8")


def test_the_budget_stops_the_reading_not_the_documents(shop: tuple[Path, Path]) -> None:
    repo, out = shop
    step = _to_model(repo, out, budget_usd=0.01)
    m.submit_mission_step(out, step["step_id"], {"notes": [_risk()]}, usage=USAGE)
    last = m.next_mission_step(out)
    assert last["phase"] == "documents" and not last["needs_model"]
    m.submit_mission_step(out, last["step_id"])
    done = m.next_mission_step(out)
    assert done["status"] == "done" and done["stopped"] == "budget"
    assert "le reste n'a pas été examiné" in (out / "mission.md").read_text(encoding="utf-8")
    # Un budget relevé rouvre la mission sans perdre ce qui a été lu.
    m.start_mission(str(repo), out, budget_usd=5)
    assert load_notes(out) and m.mission_status(out)["status"] == "running"


def test_examinations_go_through_the_same_checks_and_change_no_score(shop: tuple[Path, Path]) -> None:
    repo, out = shop
    before = None
    asked: list[str] = []

    def engine(prompt: str, schema: dict[str, Any], left: float) -> Reply:
        nonlocal before
        if "examinations" not in schema["properties"]:
            subjects = [json.loads(f'"{s}"') for s in re.findall(r'"subject": "(.*)"', prompt)]
            return Reply({"skip": [{"subject": s, "reason": "essai"} for s in subjects]}, USAGE) if subjects else Reply({"chapters": {}}, USAGE)
        before = before or json.loads((out / "audit-results.json").read_text(encoding="utf-8"))["summary"]
        ids = re.findall(r'"id": "(.*?)"', prompt)
        asked.extend(ids)
        row = {"verdict": "evidence_found", "proposed_status": "non_compliant", "why": "Le compteur de commandes vit dans la mémoire du service, donc une seule instance peut tourner.",
               "evidence": [f"{APP}:8"], "quote": "AtomicLong id = new AtomicLong();"}
        if "proposed_severity" in schema["properties"]["examinations"]["items"]["properties"]:
            row = {"verdict": "refuted", "why": "Ce constat ne correspond à rien de ce que fait ce contrôleur de commandes.", "evidence": [f"{APP}:8"],
                   "quote": "AtomicLong id = new AtomicLong();", "counter_terms": ["zzz", "yyy"], "counter": "Aucun de ces deux textes ne se trouve dans le dépôt."}
        return Reply({"examinations": [{"id": i, **row} for i in ids]}, USAGE)

    done = run_with_engine(str(repo), out, engine)
    after = json.loads((out / "audit-results.json").read_text(encoding="utf-8"))
    assert done["status"] == "done" and asked and len(asked) == len(set(asked))
    assert after["summary"] == before
    found = [c for c in after["compliance_matrix"] if (c.get("examination") or {}).get("verdict") == "evidence_found"]
    assert found and all(c["status"] == "not_verifiable" for c in found)
    assert {a["phase"] for a in done["progress"]["set_aside"]} == {"reading", "story"}


def test_three_failures_in_a_row_stop_and_a_restart_tries_again(shop: tuple[Path, Path]) -> None:
    repo, out = shop
    calls = 0

    def broken(prompt: str, schema: dict[str, Any], left: float) -> Reply:
        nonlocal calls
        calls += 1
        return Reply(error="accès refusé")

    with pytest.raises(AuditError, match="accès refusé"):
        run_with_engine(str(repo), out, broken)
    assert calls == 3 and m.mission_status(out)["set_aside"]
    # Une panne ne dit rien du code : à la reprise, rien n'est perdu.
    m.start_mission(str(repo), out)
    assert not m.mission_status(out)["set_aside"]


def test_a_cut_answer_comes_back_in_smaller_parts_and_is_paid(shop: tuple[Path, Path]) -> None:
    repo, out = shop
    for name in ("Stock", "Payment"):
        (repo / APP).with_name(f"{name}Controller.java").write_text(CODE.replace("OrderController", f"{name}Controller").replace("/orders", f"/{name.lower()}"), encoding="utf-8")
    step = _to_model(repo, out)
    cut = {**USAGE, "finish_reason": "max_tokens"}
    asked = len(m.load_mission(out)["current"]["keys"])  # type: ignore[index]
    assert asked > 1
    while asked > 1:
        got = m.submit_mission_step(out, step["step_id"], usage=cut, error="JSON illisible")
        assert got["split"] and "coupée" in got["error"]
        step = m.next_mission_step(out)
        state = m.load_mission(out)
        assert state and not state["items"], "un lot trop gros n'use pas un essai"
        assert len(state["current"]["keys"]) == asked // 2
        asked //= 2
    calls = got["spending"]["calls"]
    for _ in range(m.MAX_ATTEMPTS):
        got = m.submit_mission_step(out, step["step_id"], usage=cut, error="JSON illisible")
        assert not got["split"]
        step = m.next_mission_step(out)
    aside = m.mission_status(out)["set_aside"]
    assert len(aside) == 1 and "coupée" in aside[0]["reason"]
    assert got["spending"]["calls"] == calls + 2
    m.start_mission(str(repo), out)
    assert not m.mission_status(out)["set_aside"]


def test_a_repository_can_forbid_ai(shop: tuple[Path, Path]) -> None:
    repo, out = shop
    (repo / "myarchitec.yml").write_text("version: 1\nai: false\n", encoding="utf-8")
    with pytest.raises(AuditError, match="interdit l'IA"):
        m.start_mission(str(repo), out)
    assert not (out / "mission.json").exists()


def test_a_folder_keeps_one_source(shop: tuple[Path, Path], tmp_path: Path) -> None:
    m.start_mission(str(shop[0]), shop[1])
    other = tmp_path / "autre"
    other.mkdir()
    (other / "pom.xml").write_text(POM, encoding="utf-8")
    with pytest.raises(AuditError, match="autre source"):
        m.start_mission(str(other), shop[1])


def test_a_failed_analysis_is_told_to_the_agent(shop: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    from myarchitec import cli

    def boom(*_: Any, **__: Any) -> None:
        raise RuntimeError("disque plein")

    monkeypatch.setattr(cli, "run_analyze", boom)
    m.start_mission(str(shop[0]), shop[1])
    step = m.next_mission_step(shop[1])
    with pytest.raises(AuditError, match="disque plein"):
        m.submit_mission_step(shop[1], step["step_id"])


def test_a_long_analysis_does_not_block_the_agent(shop: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    from myarchitec import cli

    release, runs = threading.Event(), []

    def slow(*_: Any, **__: Any) -> None:
        runs.append(1)
        release.wait(20)

    monkeypatch.setattr(cli, "run_analyze", slow)
    m.start_mission(str(shop[0]), shop[1])
    step = m.next_mission_step(shop[1])
    assert m.submit_mission_step(shop[1], step["step_id"], wait_s=0.05)["status"] == "working"
    release.set()
    assert m.submit_mission_step(shop[1], step["step_id"])["status"] == "running"
    assert len(runs) == 1


def test_claude_code_output_is_read_as_it_is() -> None:
    ok = read_claude(json.dumps({"structured_output": {"notes": []}, "total_cost_usd": 0.02, "modelUsage": {"claude-x": {}},
                                 "usage": {"input_tokens": 3, "cache_creation_input_tokens": 10, "cache_read_input_tokens": 7, "output_tokens": 5}}))
    assert ok.answer == {"notes": []} and ok.usage == {"model": "claude-x", "input_tokens": 20, "output_tokens": 5, "cost_usd": 0.02}
    refused = read_claude(json.dumps({"is_error": True, "result": "Authentication error", "usage": {}}))
    assert refused.error == "Authentication error" and "cost_usd" not in refused.usage
    assert "pas rendu de JSON" in read_claude("", "command not found").error


def _objection(**changes: Any) -> dict[str, Any]:
    return {"verdict": "refuted", "why": "Le numéro est posé à chaque appel par le compteur, rien d'autre ne le lit.", "evidence": [f"{APP}:12"], "quote": "order.setId(id.incrementAndGet());", **changes}


def _to_challenge(repo: Path, out: Path) -> tuple[dict[str, Any], str]:
    """Rend un risque à chaque lecture, jusqu'à ce que sa contre-vérification soit demandée."""
    step = _to_model(repo, out)
    while step["phase"] == "reading":
        m.submit_mission_step(out, step["step_id"], {"notes": [_risk()]}, usage=USAGE)
        step = m.next_mission_step(out)
    assert step["phase"] == "challenge"
    return step, next(n.id for n in load_notes(out) if n.kind == "risk")


def test_a_refuted_risk_leaves_the_documents_and_a_person_can_bring_it_back(shop: tuple[Path, Path]) -> None:
    from myarchitec.common.code_notes import folder_notes, review_notes

    _, out = shop
    step, key = _to_challenge(*shop)
    assert step["avoid_models"] == ["essai"] and "repart de zéro à chaque démarrage" in step["prompt"] and "incrementAndGet" in step["prompt"]
    got = m.submit_mission_step(out, step["step_id"], {"challenges": [{"id": key, **_objection()}]}, usage={**USAGE, "model": "autre"})
    assert got["accepted"] == [key]
    assert not folder_notes(out, None) and [n.challenger for n in load_notes(out)] == ["autre"]
    report = (out / "mission.md").read_text(encoding="utf-8")
    assert "Risques écartés (1)" in report and key in report and "rien d'autre ne le lit" in report
    assert m.next_mission_step(out)["phase"] != "challenge"
    assert m.mission_status(out)["risks"] == {"total": 1, "challenged": 1, "refuted": 1}
    review_notes(out, [key], "validated", "Une personne")
    assert [n.id for n in folder_notes(out, None)] == [key]


def test_without_a_true_quote_the_risk_stays(shop: tuple[Path, Path]) -> None:
    from myarchitec.common.code_notes import folder_notes

    _, out = shop
    step, key = _to_challenge(*shop)
    for _ in range(m.MAX_ATTEMPTS):
        got = m.submit_mission_step(out, step["step_id"], {"challenges": [{"id": key, **_objection(quote="synchronized (verrou) {")}]}, usage=USAGE)
        assert not got["accepted"] and "quote" in got["refused"][0]["reason"]
        step = m.next_mission_step(out)
    assert step["phase"] != "challenge" and [n.id for n in folder_notes(out, None)] == [key]
    assert "1 risque(s) non contre-vérifié(s)" in (out / "mission.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("verdict", ["stands", "unsure"])
def test_doubt_keeps_the_risk(shop: tuple[Path, Path], verdict: str) -> None:
    from myarchitec.common.code_notes import folder_notes

    _, out = shop
    step, key = _to_challenge(*shop)
    m.submit_mission_step(out, step["step_id"], {"challenges": [{"id": key, "verdict": verdict, "why": "Un redémarrage remet bien ce compteur à zéro, aucune ligne ne l'empêche."}]}, usage=USAGE)
    assert [n.challenge for n in folder_notes(out, None)] == [verdict]


def test_a_person_s_decision_is_never_challenged(shop: tuple[Path, Path]) -> None:
    from myarchitec.common.code_notes import record_challenges, review_notes

    _, out = shop
    _step, key = _to_challenge(*shop)
    review_notes(out, [key], "validated", "Une personne")
    assert m.next_mission_step(out)["phase"] != "challenge"
    got = record_challenges(out, [{"id": key, **_objection()}], lambda _p: CODE)
    assert "a déjà tranché" in got["refused"][0]["reason"]


def test_the_challenger_is_another_engine(shop: tuple[Path, Path]) -> None:
    repo, out = shop
    seen: list[str] = []

    def reader(prompt: str, schema: dict[str, Any], left: float) -> Reply:
        assert "challenges" not in schema["properties"]
        return Reply({"notes": [_risk()]} if "notes" in schema["properties"] else {}, USAGE)

    def challenger(prompt: str, schema: dict[str, Any], left: float) -> Reply:
        seen.extend(re.findall(r'"id": "(.*?)"', prompt))
        return Reply({"challenges": [{"id": i, **_objection()} for i in seen]}, {**USAGE, "model": "autre"})

    done = run_with_engine(str(repo), out, reader, challenger=challenger)
    assert done["status"] == "done" and len(seen) == 1 and done["progress"]["risks"]["refuted"] == 1


def test_what_is_accepted_at_the_second_try_is_not_set_aside(shop: tuple[Path, Path]) -> None:
    _, out = shop
    step, key = _to_challenge(*shop)
    m.submit_mission_step(out, step["step_id"], {"challenges": [{"id": key, **_objection(quote="synchronized (verrou) {")}]}, usage=USAGE)
    step = m.next_mission_step(out)
    assert m.submit_mission_step(out, step["step_id"], {"challenges": [{"id": key, **_objection()}]}, usage=USAGE)["accepted"] == [key]
    assert not [a for a in m.mission_status(out)["set_aside"] if a["phase"] == "challenge"]


def test_each_blocking_requirement_has_its_own_search_done_beforehand(shop: tuple[Path, Path]) -> None:
    repo, out = shop
    asked: list[tuple[list[str], str]] = []

    def engine(prompt: str, schema: dict[str, Any], left: float) -> Reply:
        if "examinations" in schema["properties"] and "evidence_found" in schema["properties"]["examinations"]["items"]["properties"]["verdict"]["enum"]:
            asked.append((re.findall(r'"id": "(.*?)"', prompt), prompt))
        return Reply({}, USAGE)

    run_with_engine(str(repo), out, engine)
    gates = {c["req_id"]: c["gate"] for c in json.loads((out / "audit-results.json").read_text(encoding="utf-8"))["compliance_matrix"]}
    for ids, prompt in asked:
        assert len(ids) == 1 or all(gates[i] != "blocking_cat" for i in ids)
        assert all(f"### {i}\n" in prompt for i in ids)
    state = next(p for ids, p in asked if ids == ["STD-018"])
    assert f"{APP}:8: private final AtomicLong id" in state and "« preStop »" in state.partition("Absents du dépôt")[2].partition("\n")[0]


def _asked(i: int, **changes: Any) -> dict[str, Any]:
    note = {"kind": "data", "subject": f"Numéro de commande {i}", "statement": f"Lecture {i} : le numéro vient d'un compteur gardé en mémoire.", "evidence": [f"{APP}:12"],
            "quote": "order.setId(id.incrementAndGet());", "certainty": "fact"}
    return {"question": f"D'où vient le numéro d'une commande, cas {i} ?", "right": f"D'un compteur en mémoire {i}", "wrong": [f"De la base {i}", f"Du client {i}", f"De Kafka {i}"], "note": note, **changes}


def _reader(out: Path, answer: Any, seen: list[str]) -> Any:
    """Ne traite que le test des documents ; le reste est laissé sans réponse."""
    def engine(prompt: str, schema: dict[str, Any], left: float) -> Reply:
        if "questions" in schema["properties"]:
            return Reply({"questions": [_asked(i) for i in range(6)]} if "applicative" in prompt.partition("## Matière")[0] else {}, USAGE)
        if "answers" in schema["properties"]:
            seen.append(prompt)
            return Reply({"answers": [answer(q) for q in json.loads((out / "mission.json").read_text(encoding="utf-8"))["exam"]["daa"]["questions"]]}, USAGE)
        return Reply({}, USAGE)
    return engine


@pytest.fixture()
def with_daa(shop: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, list[str]]:
    from myarchitec import cli

    repo, out = shop
    first, runs = cli.run_analyze, []

    def generate(source: str, *, output_dir: Path, **options: Any) -> dict[str, Any]:
        runs.append(source)
        first(source, output_dir=output_dir, **options)
        (output_dir / "daa").mkdir(exist_ok=True)
        (output_dir / "daa" / "daa.md").write_text("| **Commande** | Son numéro vient d'un `compteur` gardé en mémoire. |\n", encoding="utf-8")
        return {}

    monkeypatch.setattr(cli, "run_analyze", generate)
    return repo, out, runs


def test_a_reader_sees_only_the_document_and_the_tool_marks(with_daa: tuple[Path, Path, list[str]]) -> None:
    repo, out, runs = with_daa
    seen: list[str] = []
    quotes = ["Son numéro vient d'un compteur gardé en mémoire", "un passage que ce document ne contient pas"]

    def answer(q: dict[str, Any]) -> dict[str, Any]:
        i = int(q["question"][-3])
        right = q["choices"].index(q["right"]) + 1
        return {"id": q["id"], "choice": {4: 0, 5: right % 4 + 1}.get(i, right), "quote": quotes[i == 3]}

    done = run_with_engine(str(repo), out, _reader(out, answer, seen))
    assert len(seen) == 1 and "incrementAndGet" not in seen[0] and "Lecture 0" not in seen[0] and "`look`" not in seen[0]
    exam = json.loads((out / "mission.json").read_text(encoding="utf-8"))["exam"]["daa"]
    assert [exam["marks"][q["id"]] for q in exam["questions"]] == ["found", "found", "found", "unsupported", "absent", "wrong"]
    assert done["progress"]["documents"] == [{"document": "daa", "tested": True, "found": 3, "questions": 6}, {"document": "dat", "tested": False, "found": 0, "questions": 0}]
    # Les trois réponses manquantes entrent dans les documents, régénérés une dernière fois.
    assert sorted(n.subject for n in load_notes(out)) == [f"Numéro de commande {i}" for i in (3, 4, 5)] and len(runs) == 3
    report = (out / "mission.md").read_text(encoding="utf-8")
    assert "3 sur 6 : sous le repère de 80 %" in report and "réponse fausse : D'où vient le numéro d'une commande, cas 5 ?" in report and "non testé" in report


def test_a_document_that_answers_all_is_neither_rebuilt_nor_tested_twice(with_daa: tuple[Path, Path, list[str]]) -> None:
    repo, out, runs = with_daa
    seen: list[str] = []
    engine = _reader(out, lambda q: {"id": q["id"], "choice": q["choices"].index(q["right"]) + 1, "quote": "Son numéro vient d'un compteur"}, seen)
    run_with_engine(str(repo), out, engine)
    assert len(runs) == 2 and not load_notes(out)
    run_with_engine(str(repo), out, engine)
    assert len(seen) == 1 and "6 sur 6 |" in (out / "mission.md").read_text(encoding="utf-8")


def test_an_exam_cut_by_the_budget_resumes_with_the_same_questions(with_daa: tuple[Path, Path, list[str]]) -> None:
    repo, out, _ = with_daa
    seen: list[str] = []
    asked = 0
    good = _reader(out, lambda q: {"id": q["id"], "choice": q["choices"].index(q["right"]) + 1, "quote": "Son numéro vient d'un compteur"}, seen)

    def engine(prompt: str, schema: dict[str, Any], left: float) -> Reply:
        nonlocal asked
        asked += "questions" in schema["properties"] and "applicative" in prompt.partition("## Matière")[0]
        if "answers" in schema["properties"] and left < 5:
            return Reply(None, {**USAGE, "cost_usd": 5}, "error_max_budget_usd")
        return good(prompt, schema, left)

    cut = run_with_engine(str(repo), out, engine, budget_usd=5)
    assert cut["stopped"] == "budget" and not seen
    run_with_engine(str(repo), out, engine, budget_usd=20)
    assert len(seen) == 1 and asked == 1 and "6 sur 6 |" in (out / "mission.md").read_text(encoding="utf-8")


def test_a_question_without_a_proven_answer_is_refused(tmp_path: Path) -> None:
    from myarchitec.mission_exam import check_question, mark

    read = {APP: CODE.encode()}.get
    good = check_question(_asked(1), "daa", [], read, "essai")
    for changes, why in (({"note": {**_asked(1)["note"], "quote": "une ligne inventée de toutes pièces"}}, "quote"), ({"wrong": ["a", "a", "b"]}, "différents"),
                         ({"question": "D'un compteur en mémoire 1, est-ce vrai ?"}, "contient sa réponse"), ({"note": {**_asked(1)["note"], "kind": "purpose"}}, "note.kind")):
        with pytest.raises(ValueError, match=why):
            check_question(_asked(1, **changes), "daa", [], read, "essai")
    with pytest.raises(ValueError, match="sans réponse"):
        mark("texte", [good], [])
    with pytest.raises(ValueError, match="sans réponse"):
        mark("texte", [good], "n'importe quoi")


def test_a_subject_accepted_but_never_complete_does_not_loop(shop: tuple[Path, Path]) -> None:
    """Vu sur un vrai dépôt : la même note reprise sous le titre du sujet, acceptée à chaque fois, a coûté 60 % du budget."""
    repo, out = shop
    asked: list[str] = []

    def engine(prompt: str, schema: dict[str, Any], left: float) -> Reply:
        if "notes" not in schema["properties"]:
            return Reply({}, USAGE)
        rows = json.loads(prompt.partition("\nSujets :\n")[2].partition("\n]")[0] + "\n]")
        asked.extend(f"{t['kind']}:{t['subject']}" for t in rows)
        note = {"statement": "Le contrôleur crée la commande et lui donne un numéro.", "evidence": [f"{APP}:8"], "quote": "AtomicLong id = new AtomicLong();", "certainty": "fact"}
        return Reply({"notes": [{**note, "kind": t["kind"], "subject": t["subject"], "postconditions": "Rien d'autre."} for t in rows]}, USAGE)

    done = run_with_engine(str(repo), out, engine)
    assert done["status"] == "done" and asked and max(map(asked.count, asked)) == m.MAX_ATTEMPTS
    partial = done["progress"]["read_in_part"]
    assert partial and "## Lus en partie" in (out / "mission.md").read_text(encoding="utf-8")
    assert not {a["item"].partition(":")[2] for a in done["progress"]["set_aside"] if a["phase"] == "reading"} & set(partial)


def test_a_known_risk_is_shown_and_two_notes_need_two_names(shop: tuple[Path, Path]) -> None:
    _, out = shop
    step = _to_model(*shop)
    got = m.submit_mission_step(out, step["step_id"], {"notes": [_risk(), {**_risk(), "statement": "Le même compteur, dit autrement et sans rien de plus."}]}, usage=USAGE)
    assert len(got["accepted"]) == 1 and "deux notes portent ce `subject`" in got["refused"][0]["reason"]
    prompt = m.next_mission_step(out)["prompt"]
    assert "Risques déjà signalés" in prompt and f"Numéros en double ({APP}:8)" in prompt


def test_reading_leaves_budget_for_what_follows(shop: tuple[Path, Path]) -> None:
    repo, out = shop
    phases: list[str] = []

    def engine(prompt: str, schema: dict[str, Any], left: float) -> Reply:
        phases.append(next(iter(schema["properties"])))
        return Reply({}, {**USAGE, "cost_usd": 0.05})

    done = run_with_engine(str(repo), out, engine, budget_usd=0.5)
    spent = done["progress"]["spending"]
    assert phases.count("notes") <= 4 and {"notes", "examinations", "chapters"} <= set(phases)
    assert spent["known_cost_usd"] <= 0.5, "aucun appel ne part s'il doit dépasser le budget"
    assert done["progress"]["not_examined"]["audit"] and "Laissé de côté pour garder du budget" in (out / "mission.md").read_text(encoding="utf-8")


def test_a_call_that_would_exceed_the_budget_is_not_made() -> None:
    row = {"phase": "reading", "model": "essai", "calls": 2, "input_tokens": 2000, "output_tokens": 0, "uncounted": 0, "cost_usd": 0.5, "unpriced": 0}
    state = {"usage": [row], "budget": {"usd": 0.7, "tokens": 100_000}}
    assert m._too_dear(state, "reading") and m._too_dear(state, "quiz"), "une étape jamais faite est estimée au prix des autres"
    assert not m._too_dear(state, "documents")
    assert not m._too_dear({**state, "budget": {"usd": 0.8, "tokens": 100_000}}, "reading")
    assert m._too_dear({**state, "budget": {"usd": 0.8, "tokens": 2500}}, "reading")
