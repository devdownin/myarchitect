"""Trancher les propositions de l'IA depuis le Studio, avec les mêmes contrôles qu'en ligne de commande."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from myarchitec.common.architecture_judgment import JUDGMENT_FILENAME, load_judgment, record_choices, record_fixes, write_patches
from myarchitec.common.code_notes import load_notes, record_challenges, record_notes, without_dismissed
from myarchitec.repo_mcp.reading_plan import source_reader
from myarchitec.web_ui import create_studio_app

APP = "src/Orders.java"
CODE = "class Orders {\n    int next = 0;\n\n    int create() {\n        return ++next;\n    }\n\n    int last() {\n        return next;\n    }\n}\n"


def _note(kind: str, subject: str, line: int, quote: str) -> dict[str, Any]:
    return {"kind": kind, "subject": subject, "statement": f"{subject}, parce que le compteur vit en mémoire.", "evidence": [f"{APP}:{line}"], "quote": quote}


@pytest.fixture()
def folder(tmp_path: Path) -> Path:
    repo, out = tmp_path / "repo", tmp_path / "studio" / "shop"
    (repo / "src").mkdir(parents=True)
    (repo / APP).write_text(CODE, encoding="utf-8", newline="\n")
    out.mkdir(parents=True)
    read = source_reader(repo)
    got = record_notes(out, [_note("risk", "Numéro en double", 5, "return ++next;"), _note("risk", "Fausse alerte", 9, "return next;"),
                             _note("rule", "Numéros croissants", 5, "return ++next;"), _note("rule", "Dernier numéro", 9, "return next;")], read)
    assert len(got["accepted"]) == 4
    real, false = got["accepted"][:2]
    record_challenges(out, [{"id": false, "verdict": "refuted", "why": "La méthode ne fait que lire la valeur, elle ne la change jamais.", "evidence": [f"{APP}:9"], "quote": "return next;"}], read)
    option = {"change": "La base donne le numéro par une séquence dédiée.", "gains": "Aucun doublon possible.", "costs": "Un aller-retour de plus.", "effort": "small"}
    record_choices(out, [{"title": "Où naissent les numéros", "problem": "Le numéro vit en mémoire, donc chaque instance compte de son côté.", "if_nothing": "Des doublons à chaque redémarrage.",
                          "addresses": [real], "options": [{"name": "Séquence", **option}, {"name": "UUID", **option}], "recommended": 1, "why": "La base est déjà là ; un UUID sans base commune.",
                          "evidence": [f"{APP}:2"]}], [], read, known={real}, basis="a")
    record_fixes(out, [{"id": real, "summary": "Prend le numéro dans la base au lieu de la mémoire.", "effects": "Les anciens numéros restent valables.",
                        "edits": [{"path": APP, "old": "        return ++next;", "new": "        return sequence();"}], "no_test": "Aucun outil de test dans ce dépôt."}], repo, read, titles={real: "Numéro en double"})
    write_patches(out, load_judgment(out))
    (out / "audit-results.json").write_text(json.dumps({"metadata": {"project": "shop", "project_slug": "shop"}}), encoding="utf-8")
    return out


@pytest.fixture()
def client(folder: Path) -> TestClient:
    return TestClient(create_studio_app(folder.parent))


def _all(client: TestClient) -> dict[str, dict[str, Any]]:
    return {f"{i['kind']}:{i['title']}": i for i in client.get("/api/proposals", params={"dir": "shop"}).json()["items"]}


def _post(client: TestClient, **body: Any) -> Any:
    return client.post("/api/proposals", json={"dir": "shop", "author": "Léa", "option": 1, **body})


def test_every_proposal_is_listed_and_counted(client: TestClient) -> None:
    data = client.get("/api/proposals", params={"dir": "shop"}).json()
    assert data["counts"] == {"choice": 1, "fix": 1, "risk": 1, "note": 2} and data["waiting"] == 5
    items = _all(client)
    assert "+        return sequence();" in items["fix:Numéro en double"]["patch_text"] and items["risk:Fausse alerte"]["hidden"]
    [project] = client.get("/api/projects").json()["projects"]
    assert project["proposals_waiting"] == 5


def test_a_choice_a_fix_and_a_risk_are_decided_apart(client: TestClient, folder: Path) -> None:
    items = _all(client)
    risk = items["risk:Numéro en double"]["id"]
    assert items["fix:Numéro en double"]["id"] == risk  # même identifiant : la nature les distingue
    assert _post(client, kind="fix", id=risk, option=0, reason="Trop tôt").status_code == 200
    assert next(n for n in load_notes(folder) if n.id == risk).review == "pending"
    assert _post(client, kind="risk", id=risk).status_code == 200
    choice = items["choice:Où naissent les numéros"]["id"]
    got = _post(client, kind="choice", id=choice, option=2, reason="Pas de base commune").json()
    verdict = load_judgment(folder).choices[0].verdict
    assert verdict and (verdict.option, verdict.by, verdict.reason) == (2, "Léa", "Pas de base commune")
    assert got["counts"] == {"choice": 0, "fix": 0, "risk": 0, "note": 2}
    assert not (folder / items["fix:Numéro en double"]["patch"]).exists()


def test_a_decision_is_not_overwritten_by_mistake(client: TestClient) -> None:
    items = _all(client)
    for kind, title, option in (("choice", "Où naissent les numéros", 1), ("risk", "Numéro en double", 1)):
        body = {"kind": kind, "id": items[f"{kind}:{title}"]["id"], "option": option}
        assert _post(client, **body).status_code == 200
        again = _post(client, **{**body, "option": 0, "author": "Paul"})
        assert again.status_code == 400 and "Léa" in again.json()["message"]
        assert _post(client, **{**body, "option": 0, "author": "Paul", "replace": True}).status_code == 200
        assert _all(client)[f"{kind}:{title}"]["by"] == "Paul"


def test_a_refuted_risk_can_come_back(client: TestClient, folder: Path) -> None:
    key = _all(client)["risk:Fausse alerte"]["id"]
    assert key not in {n.id for n in without_dismissed(load_notes(folder))}
    assert _post(client, kind="risk", id=key).status_code == 200
    assert key in {n.id for n in without_dismissed(load_notes(folder))}


def test_only_plain_readings_are_validated_together(client: TestClient) -> None:
    items = _all(client)
    rules = [i["id"] for i in items.values() if i["kind"] == "note"]
    refused = _post(client, kind="note", ids=[*rules, items["risk:Numéro en double"]["id"]])
    assert refused.status_code == 400 and "se tranche seul" in refused.json()["message"]
    assert _post(client, kind="note", ids=rules).json()["counts"]["note"] == 0


@pytest.mark.parametrize("body", [{"author": " "}, {"option": True}, {"option": -1}, {"option": 3, "kind": "choice"}, {"id": "O-inconnu", "kind": "choice"}, {"id": "N-inconnu", "kind": "risk"},
                                  {"ids": []}, {"ids": "tout"}, {"id": None}, {"author": "x" * 81}])
def test_a_wrong_request_changes_nothing(client: TestClient, folder: Path, body: dict[str, Any]) -> None:
    before = [(folder / n).read_bytes() for n in (JUDGMENT_FILENAME, "code-notes.json")]
    choice = _all(client)["choice:Où naissent les numéros"]["id"]
    assert _post(client, **{"kind": "choice", "id": choice, **body}).status_code == 400
    assert [(folder / n).read_bytes() for n in (JUDGMENT_FILENAME, "code-notes.json")] == before


def test_another_site_or_another_folder_is_refused(client: TestClient) -> None:
    body = json.dumps({"dir": "shop", "kind": "choice", "id": "x", "option": 0, "author": "Léa"})
    assert client.post("/api/proposals", content=body, headers={"content-type": "text/plain"}).status_code == 415
    assert _post(client, dir="../ailleurs", id="x").status_code == 403
    assert client.get("/api/proposals", params={"dir": "../ailleurs"}).status_code == 403


def test_no_tab_without_proposals(tmp_path: Path) -> None:
    (tmp_path / "vide").mkdir()
    (tmp_path / "vide" / "audit-results.json").write_text(json.dumps({"metadata": {"project": "vide"}}), encoding="utf-8")
    [project] = TestClient(create_studio_app(tmp_path)).get("/api/projects").json()["projects"]
    assert project["proposals_waiting"] is None
