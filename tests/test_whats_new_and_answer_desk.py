"""« Quoi de neuf » entre deux dossiers, saisie des réponses dans le Studio, et lecture du commit demandé."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import subprocess

from docx import Document
import pytest
from starlette.testclient import TestClient

from myarchitec.cli import run_analyze
from myarchitec.common.answers import ANSWERS_FILENAME, parse_answers, set_answer
from myarchitec.common.errors import AuditError
from myarchitec.report_mcp.answer_desk import list_answers, save_answer
from myarchitec.report_mcp.dossier import build_project_dossier
from myarchitec.report_mcp.whats_new import STATE_NAME, compare_dossiers, remember_dossier, render_whats_new
from myarchitec.repo_mcp.data_model import extract_data_model
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces
from myarchitec.web_ui import create_studio_app

Q = {"topic": "donnees.sensibles", "question": "Quelles données ?", "recipient": "DPO"}
R = {"topic": "OPS-003", "question": "Reprise", "recipient": "Exploitation"}
SAID = {"answer": 'Nom : "x" # é\nligne 2', "author": "Léa", "date": "2026-12-01"}
TODAY = date(2026, 12, 23)

POM = """<project><parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId>
<version>{boot}</version></parent><artifactId>shop</artifactId></project>"""
ENTITY = """package a;
import jakarta.persistence.*;
@Entity @Table(name = "orders")
public class Order {{ @Id private Long id; {extra} }}
"""
CONTROLLER = """package a;
@RestController
public class OrderController {{
  @GetMapping("/orders") public String all() {{ return ""; }}
  {extra}
}}
"""


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t.fr", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def _write(repo: Path, rel: str, text: str) -> None:
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(text, encoding="utf-8")


def _commit(repo: Path, boot: str, column: str = "", route: str = "") -> str:
    _write(repo, "pom.xml", POM.format(boot=boot))
    _write(repo, "src/main/java/a/Order.java", ENTITY.format(extra=column))
    _write(repo, "src/main/java/a/OrderController.java", CONTROLLER.format(extra=route))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "x")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture(scope="module")
def dossier(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path, str, str]:
    """Un dépôt à deux commits, analysé deux fois dans le même dossier."""
    base = tmp_path_factory.mktemp("news")
    repo, out = base / "shop", base / "out" / "shop"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    old = _commit(repo, "3.4.1")
    run_analyze(str(repo), output_dir=out)
    assert not (out / "quoi-de-neuf.md").exists()  # premier dossier : rien à comparer
    new = _commit(repo, "3.5.0", '@Column(name = "status") private String status;', '@PostMapping("/orders") public String add() { return ""; }')
    run_analyze(str(repo), output_dir=out)
    return repo, out, old, new


def test_news_lists_real_changes_only(dossier: tuple[Path, Path, str, str]) -> None:
    _repo, out, old, new = dossier
    md = (out / "quoi-de-neuf.md").read_text(encoding="utf-8")
    assert f"commit {old[:8]}" in md and f"commit {new[:8]}, 1 commit plus tard" in md
    assert "| Spring Boot | 3.4.1 | 3.5.0 |" in md
    assert "| `POST /orders` | ajout |" in md and "GET /orders" not in md
    assert "colonne ajoutée `status`" in md
    assert "Déploiement" not in md  # rubrique sans changement
    assert "**Depuis le dossier du" in (out / "synthese.md").read_text(encoding="utf-8")
    assert "quoi-de-neuf.docx" in (out / "dossier-index.md").read_text(encoding="utf-8")
    assert any("Quoi de neuf" in p.text for p in Document(str(out / "quoi-de-neuf.docx")).paragraphs)


def test_rebuilding_the_dossier_keeps_the_reference(dossier: tuple[Path, Path, str, str]) -> None:
    repo, out, old, _new = dossier
    before = (out / "quoi-de-neuf.md").read_text(encoding="utf-8")
    build_project_dossier(out, source_path=repo, strict_cross_validation=False)
    assert (out / "quoi-de-neuf.md").read_text(encoding="utf-8") == before
    assert json.loads((out / "work" / STATE_NAME).read_text(encoding="utf-8"))["previous"]["commit"] == old


def test_previous_dossier_without_state_or_from_elsewhere(dossier: tuple[Path, Path, str, str], tmp_path: Path) -> None:
    _repo, out, _old, new = dossier
    assert not remember_dossier(tmp_path / "vide")
    assert remember_dossier(tmp_path / "ci", out)  # CI : la sortie est neuve, l'ancien dossier est ailleurs
    state = json.loads((tmp_path / "ci" / "work" / STATE_NAME).read_text(encoding="utf-8"))
    assert state["current"]["commit"] == new and state["previous"] is None
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "audit-results.json").write_text((out / "audit-results.json").read_text(encoding="utf-8"), encoding="utf-8")
    assert remember_dossier(legacy)  # dossier d'avant cette version
    with pytest.raises(AuditError, match="Aucun dossier"):
        run_analyze(str(_repo), output_dir=tmp_path / "x", previous=tmp_path / "absent")


def test_tool_change_and_missing_parts_are_not_presented_as_code_changes(dossier: tuple[Path, Path, str, str]) -> None:
    _repo, out, _old, _new = dossier
    now = json.loads((out / "work" / STATE_NAME).read_text(encoding="utf-8"))["current"]
    md = render_whats_new("shop", compare_dossiers({**now, "tool": "0.1.0", "daa": None, "support": None}, now))
    assert "peut venir de l'outil" in md and "Aucun changement relevé" in md
    assert "point d'entrée" not in md.lower()


def test_routes_and_entities_are_read_at_the_requested_commit(dossier: tuple[Path, Path, str, str]) -> None:
    """Sur un dépôt local, la lecture des surfaces ignorait ``ref`` et lisait l'arbre de travail."""
    repo, _out, old, new = dossier
    texts = [json.dumps(extract_specification_surfaces(repo, ref=r)["surfaces"]) for r in (old, new)]
    assert ["OrderController.add" in t for t in texts] == [False, True]
    assert [extract_data_model(repo, ref=r)["summary"]["attributes"] for r in (old, new)] == [1, 2]


def test_answer_is_written_in_place() -> None:
    text = ("answers:\n- id: donnees.sensibles   # note\n  answer: >\n    Vieux\n    texte\n  author: Bob\n  date: 2026-01-01 # d\n# fin\n"
            "- id: OPS-003\n  answer:\n  author:\n")
    new = set_answer(text, Q, SAID, today=TODAY)
    assert "# note" in new and "# d" in new and "# fin" in new and new.endswith("- id: OPS-003\n  answer:\n  author:\n")
    assert parse_answers(new, today=TODAY).answers["donnees.sensibles"].answer == 'Nom : "x" # é ligne 2'
    both = set_answer(new, R, {**SAID, "status": "waived", "expires": "2027-06-01"}, today=TODAY)
    assert parse_answers(both, today=TODAY).answers["OPS-003"].expires == date(2027, 6, 1)
    assert not parse_answers(set_answer(both, Q, {}, today=TODAY), today=TODAY).get("donnees.sensibles")
    for start in ("", "answers: []\n"):
        assert parse_answers(set_answer(start, Q, SAID, today=TODAY), today=TODAY).get("donnees.sensibles")


@pytest.mark.parametrize(("text", "question", "values", "reason"), [
    ("answers:\n- {id: OPS-003, answer: a}\n", R, {**SAID, "status": "compliant"}, "à la main"),
    ("a: [", Q, SAID, "YAML valide"),
    ("", Q, {**SAID, "author": ""}, "author"),
    ("", Q, {**SAID, "date": "2099-01-01"}, "futur"),
    ("", R, {**SAID, "status": "waived"}, "date de fin"),
    ("", Q, {**SAID, "answer": "password = 'Sup3rS3cretValue!'"}, "secret"),
    ("", Q, {**SAID, "status": "compliant"}, "pas de `status`"),
])
def test_unusable_answers_are_refused(text: str, question: dict[str, str], values: dict[str, str], reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        set_answer(text, question, values, today=TODAY)


def test_studio_answers_round_trip(dossier: tuple[Path, Path, str, str]) -> None:
    repo, out, _old, _new = dossier
    client = TestClient(create_studio_app(out.parent))
    data = client.get("/api/answers", params={"dir": "shop"}).json()
    item = next(i for i in data["items"] if i["id"] == "donnees.sensibles")
    assert item["state"] == "open" and data["source_path"] == str(repo) and "folder" not in data
    body = {"dir": "shop", "id": "donnees.sensibles", **SAID}
    assert client.post("/api/answers", content=json.dumps(body), headers={"content-type": "text/plain"}).status_code == 415
    assert client.post("/api/answers", json={**body, "dir": "../ailleurs"}).status_code == 403
    assert client.post("/api/answers", json={**body, "id": "x.y"}).status_code == 400
    bad = client.post("/api/answers", json={**body, "author": ""})
    assert bad.status_code == 400 and "author" in bad.json()["message"]
    saved = client.post("/api/answers", json=body).json()
    assert next(i for i in saved["items"] if i["id"] == "donnees.sensibles")["state"] == "saved"

    run_analyze(str(repo), output_dir=out)
    assert next(i for i in list_answers(out)["items"] if i["id"] == "donnees.sensibles")["state"] == "applied"
    md = (out / "quoi-de-neuf.md").read_text(encoding="utf-8")
    assert "**Répondue**" in md and "(Léa, 2026-12-01)" in md and "3.4.1" in md  # même commit : le repère ne bouge pas


def test_answer_versioned_in_the_repository_is_read_only(dossier: tuple[Path, Path, str, str], tmp_path: Path) -> None:
    repo, _out, _old, _new = dossier
    path = repo / ANSWERS_FILENAME
    path.write_text(set_answer("", Q, SAID, today=TODAY), encoding="utf-8")
    try:
        run_analyze(str(repo), output_dir=tmp_path / "o", profile="docs")
    finally:
        path.unlink()
    assert next(i for i in list_answers(tmp_path / "o")["items"] if i["id"] == "donnees.sensibles")["state"] == "repository"
    with pytest.raises(AuditError, match="vient du dépôt"):
        save_answer(tmp_path / "o", {"id": "donnees.sensibles", **SAID})
