"""Avis sur une PR : limité au code changé, vérifié, borné, et inoffensif une fois publié."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import subprocess
from typing import Any

import pytest
import yaml

from myarchitec import mission_agents, pr_review
from myarchitec.cli import main
from myarchitec.common.code_notes import load_notes, record_notes, review_notes
from myarchitec.common.errors import AuditError
from myarchitec.mission_agents import Reply
from myarchitec.pr_review import MARKER, REVIEW_JSON, REVIEW_MD, _plain, review_pr
from myarchitec.repo_mcp.commit_impact import parse_unified_diff
from myarchitec.repo_mcp.reading_plan import source_reader

ORDERS = "src/main/java/org/shop/Orders.java"
STOCK = "src/main/java/org/shop/Stock.java"
BEFORE = """package org.shop;

public class Orders {
    private int total;

    public void add(int amount) {
        if (amount < 0) {
            throw new IllegalArgumentException("montant négatif");
        }
        total = total + amount;
    }

    public int total() {
        return total;
    }
}
"""
AFTER = BEFORE.replace("""        if (amount < 0) {
            throw new IllegalArgumentException("montant négatif");
        }
""", "").replace("total = total + amount;", "total += amount;")
WHY = "La méthode ne contrôle plus rien : un appel avec -5 baisse le total, sans erreur."
USED = {"model": "essai", "input_tokens": 1000, "output_tokens": 100, "cost_usd": 0.05}


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "core.autocrlf=false", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def _commit(root: Path, files: dict[str, str | None], message: str = "suite") -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink() if text is None else path.write_text(text, encoding="utf-8", newline="\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", message)


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _commit(root, {ORDERS: BEFORE, "package-lock.json": "{}\n", "old.py": "x = 1\n"}, "départ")
    _git(root, "checkout", "-q", "-b", "pr")
    _commit(root, {ORDERS: AFTER}, "Simplifie l'ajout")
    return root


def _defect(**changes: Any) -> dict[str, Any]:
    return {"subject": "Un montant négatif est accepté", "statement": "Le contrôle du signe a été retiré : une ligne négative baisse le total.", "consequence": "Total faux.",
            "fix": "Remettre le contrôle avant l'addition.", "evidence": [f"{ORDERS}:6-8"], "quote": "total += amount;", "certainty": "fact", **changes}


class Model:
    """Répond ce qu'on lui a préparé, et garde les consignes reçues."""

    def __init__(self, defects: Callable[[str], list[Any]] | list[Any], verdict: dict[str, Any] | None = None, **usage: Any) -> None:
        self.defects, self.verdict, self.usage = defects, verdict or {"verdict": "stands", "why": WHY}, {**USED, **usage}
        self.prompts: list[str] = []

    def __call__(self, prompt: str, schema: dict[str, Any], _max: float) -> Reply:
        self.prompts.append(prompt)
        if "challenges" in schema["properties"]:
            ids = [x["id"] for x in json.loads(prompt.split("Risques :\n", 1)[1].split("\n\n## ", 1)[0])]
            return Reply(answer={"challenges": [{"id": i, **self.verdict} for i in ids]}, usage=self.usage)
        return Reply(answer={"defects": self.defects(prompt) if callable(self.defects) else self.defects}, usage=self.usage)


def _review(repo: Path, model: Any, **options: Any) -> dict[str, Any]:
    return review_pr(repo, "main", model, head="pr", output_dir=repo.parent / "out", **options)


def _text(repo: Path) -> str:
    return (repo.parent / "out" / REVIEW_MD).read_text(encoding="utf-8")


def test_a_defect_on_the_changed_lines_is_reported_with_its_proof(repo: Path) -> None:
    model = Model([_defect()])
    got = _review(repo, model)
    assert [d["subject"] for d in got["defects"]] == ["Un montant négatif est accepté"] and got["defects"][0]["challenge"] == "stands"
    first = model.prompts[0]
    # Le modèle voit ce qui a été retiré, l'intention, et le code d'après.
    assert "montant négatif" in first and "Simplifie l'ajout" in first and "total += amount;" in first
    text = _text(repo)
    assert text.startswith(MARKER) and "1 point à regarder" in text and f"`{ORDERS}:6-8` · contre-vérifié, il tient" in text and "Remettre le contrôle" in text
    assert "n'approuve rien" in text and "0,10 $" in text


@pytest.mark.parametrize(("changes", "why"), [
    ({"evidence": [f"{ORDERS}:11-12"], "quote": "return total;"}, "aucune ligne citée n'est changée"),
    ({"quote": "total -= amount;"}, "ne se trouve pas dans les lignes citées"),
    ({"evidence": ["absent.java:1-2"]}, "aucune ligne citée"),
    ({"fix": "Mettre la clé AKIA" + "Q7ZXWV3TRNML5KJH"}, "secret en clair"),
])
def test_what_the_pr_did_not_change_or_cannot_be_proved_is_refused(repo: Path, changes: dict[str, Any], why: str) -> None:
    model = Model([_defect(**changes)])
    got = _review(repo, model)
    assert not got["defects"] and why in got["refused_answers"][0]["reason"]
    assert len(model.prompts) == 2 and why in model.prompts[1]  # refusé avec son motif, puis un seul autre essai
    assert "Aucun défaut trouvé" in _text(repo) and "Cela ne prouve pas" in _text(repo)


def test_a_pure_removal_can_be_cited_by_its_neighbours(repo: Path) -> None:
    _commit(repo, {ORDERS: AFTER.replace("total += amount;", "total = total + amount;")})
    got = _review(repo, Model([_defect(evidence=[f"{ORDERS}:7"], quote="total = total + amount;")]))
    assert len(got["defects"]) == 1


def test_a_refuted_defect_stays_out_of_the_list(repo: Path) -> None:
    got = _review(repo, Model([_defect()], {"verdict": "refuted", "why": WHY, "evidence": [f"{ORDERS}:7"], "quote": "total += amount;"}))
    assert not got["defects"] and len(got["refuted"]) == 1
    text = _text(repo)
    assert "Aucun défaut trouvé" in text and "Écartés par la contre-vérification (1)" in text


def test_a_second_run_reads_only_what_changed_since(repo: Path) -> None:
    _review(repo, Model([_defect()]))
    again = Model([])
    got = _review(repo, again)
    assert not again.prompts and got["reused"] == 1 and len(got["defects"]) == 1 and got["defects"][0]["fix"] and "Aucun appel à un modèle" in _text(repo)

    # Un fichier de plus : seul lui est relu, et le défaut connu n'est pas à répéter.
    _commit(repo, {STOCK: "package org.shop;\n\npublic class Stock {\n    int left = 3;\n}\n"})
    got = _review(repo, again)
    assert len(again.prompts) == 1 and STOCK in again.prompts[0] and f"### {ORDERS}" not in again.prompts[0] and "Un montant négatif est accepté" in again.prompts[0]
    assert len(got["defects"]) == 1

    # Le défaut est corrigé : il disparaît.
    _commit(repo, {ORDERS: AFTER.replace("total += amount;", "total = Math.addExact(total, Math.max(0, amount));")})
    got = _review(repo, again)
    assert not got["defects"] and len(got["reviewed"]) == 2


def test_a_person_can_dismiss_a_defect_for_good(repo: Path) -> None:
    out = repo.parent / "out"
    key = _review(repo, Model([_defect()]))["defects"][0]["id"]
    review_notes(out, [key], "rejected", "Léa")
    _commit(repo, {ORDERS: AFTER.replace("return total;", "return this.total;")})
    got = _review(repo, Model([_defect()]))
    assert not got["defects"] and got["rejected_by_person"] == 1 and "Léa a rejeté" in got["refused_answers"][0]["reason"]


def test_risks_already_known_on_the_main_branch_are_given(repo: Path, tmp_path: Path) -> None:
    known = tmp_path / "dossier"
    known.mkdir()
    record_notes(known, [{"kind": "risk", "subject": "Total en mémoire", "statement": "Le total est perdu à chaque redémarrage du service.", "evidence": [f"{ORDERS}:4"], "quote": "private int total;"}], source_reader(repo))
    model = Model([])
    _review(repo, model, known_dir=known)
    assert "Total en mémoire" in model.prompts[0]


def test_what_was_not_read_is_named(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pr_review, "_MAX_BATCH_FILES", 1)
    _commit(repo, {"package-lock.json": '{"a": 1}\n', "old.py": None, "src/test/java/org/shop/OrdersTest.java": "class OrdersTest { }\n", STOCK: "class Stock {\n" + "    int a;\n" * 20 + "}\n"})
    got = _review(repo, Model([], cost_usd=0.8), budget_usd=1.0)
    assert got["not_reviewed"] == [{"path": ORDERS, "reason": "budget atteint"}] and list(got["reviewed"]) == [STOCK]
    assert {s["path"]: s["reason"] for s in got["skipped"]} == {
        "package-lock.json": "document, verrou de dépendances ou fichier généré", "old.py": "fichier supprimé", "src/test/java/org/shop/OrdersTest.java": "test"}
    assert "Non relu (1)" in _text(repo) and "1 fichier(s) sur 2" in _text(repo)


def test_a_big_file_is_read_whole_in_several_calls(repo: Path) -> None:
    _commit(repo, {STOCK: "class Stock {\n" + "".join(f"    int unit{i} = {i};\n" for i in range(3000)) + "}\n"})
    model = Model([])
    assert STOCK in _review(repo, model)["reviewed"] and len(model.prompts) > 3
    shown = "\n".join(model.prompts)
    assert all(f"int unit{i} =" in shown for i in range(3000)) and max(map(len, model.prompts)) < 40_000
    # Arrêté en route : le fichier n'est pas compté comme relu.
    got = review_pr(repo, "main", Model([], cost_usd=0.3), head="pr", output_dir=repo.parent / "autre", budget_usd=1.0)
    assert STOCK in [x["path"] for x in got["not_reviewed"]] and STOCK not in got["reviewed"]


def test_a_failing_model_is_not_a_clean_review(repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    calls: list[int] = []

    def broken(_model: str | None = None) -> Any:
        return lambda *_a: calls.append(1) or Reply(error="accès refusé")

    monkeypatch.setattr(mission_agents, "claude_engine", broken)
    assert main(["review-pr", str(repo), "--base", "main", "--head", "pr", "--out", str(repo.parent / "out")]) == 1
    assert len(calls) == 3 and "La relecture n'a pas eu lieu" in capsys.readouterr().out


def test_an_answer_too_long_comes_back_file_by_file(repo: Path) -> None:
    _commit(repo, {STOCK: "package org.shop;\n\npublic class Stock {\n    int left = 3;\n}\n"})
    prompts: list[str] = []

    def model(prompt: str, _schema: dict[str, Any], _max: float) -> Reply:
        prompts.append(prompt)
        both = f"### {ORDERS}" in prompt and f"### {STOCK}" in prompt
        return Reply(error="coupée", usage={**USED, "finish_reason": "max_tokens"}) if both else Reply(answer={"defects": []}, usage=USED)

    assert len(_review(repo, model)["reviewed"]) == 2 and len(prompts) == 3


@pytest.mark.parametrize("where", ["main", "pr"])
def test_a_pr_cannot_lift_the_ban_on_ai(repo: Path, where: str) -> None:
    _git(repo, "checkout", "-q", "main")
    _commit(repo, {"myarchitec.yml": f"version: 1\nai: {'false' if where == 'main' else 'true'}\n"})
    _git(repo, "checkout", "-q", "-b", "autre")
    _commit(repo, {"myarchitec.yml": f"version: 1\nai: {'true' if where == 'main' else 'false'}\n", ORDERS: AFTER})
    model = Model([])
    with pytest.raises(AuditError, match="interdit l'IA"):
        review_pr(repo, "main", model, head="autre", output_dir=repo.parent / "out")
    assert not model.prompts


def test_a_shallow_history_is_refused(repo: Path) -> None:
    _git(repo, "checkout", "-q", "--orphan", "seule")
    _git(repo, "commit", "-qm", "sans passé")
    with pytest.raises(AuditError, match="fetch-depth: 0"):
        review_pr(repo, "main", Model([]), head="seule", output_dir=repo.parent / "out")


def test_the_comment_carries_nothing_the_code_could_have_dictated(repo: Path) -> None:
    trap = "Voir [ici](https://exemple.org/x) ![i](https://exemple.org/p.png) <img src=x> --> @equipe #12 et `List<String>`, puis /merge maintenant."
    _review(repo, Model([_defect(subject="/approve <!-- fini", statement=trap)]))
    text = _text(repo)
    for bad in ("](https://exemple", "<img", "@equipe", "https://", " #12", "\n/", "/approve <!--"):
        assert bad not in text, bad
    assert "`List<String>`" in text
    assert not any(line.lstrip("*> ").startswith("/") for line in text.splitlines())
    assert _plain("# titre\n/close").startswith("#\u200b")


def test_secrets_never_reach_the_model(repo: Path) -> None:
    key = "AKIA" + "Q7ZXWV3TRNML5KJH"
    _commit(repo, {"src/main/resources/application.yml": f"aws:\n  access-key: {key}\n"})
    _commit(repo, {"src/main/resources/application.yml": "aws:\n  access-key: ${KEY}\n"})
    model = Model([])
    _review(repo, model)
    assert model.prompts and not any(key in p for p in model.prompts) and key not in (repo.parent / "out" / REVIEW_JSON).read_text(encoding="utf-8")


def test_the_notes_can_be_reviewed_like_the_others(repo: Path) -> None:
    _review(repo, Model([_defect()]))
    assert [n.kind for n in load_notes(repo.parent / "out")] == ["risk"]


@pytest.mark.parametrize("name", ["github-actions-review-pr.yml", "gitlab-ci-review-pr.yml"])
def test_the_ci_templates_run_nothing_the_pr_contains(name: str) -> None:
    text = (Path(__file__).parents[1] / "docs" / "ci-templates" / name).read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    assert "review-pr" in text and "--known" in text and MARKER in text and "pip install -e" not in text
    if name.startswith("github"):
        triggers = data.get("on") or data[True]
        assert set(triggers) == {"pull_request"}, "`pull_request_target` donnerait les secrets au code d'un fork"
        job = data["jobs"]["review-pr"]
        assert "head.repo.full_name == github.repository" in job["if"]
        # La clé ne va qu'à l'étape qui appelle le modèle.
        assert [s["id"] for s in job["steps"] if "ANTHROPIC_API_KEY" in str(s.get("env"))] == ["review"]
        assert not any("${{" in str(s.get("run")) for s in job["steps"])
    else:
        job = data["myarchitec:review-pr"]
        assert job["allow_failure"] is True and "$CI_MERGE_REQUEST_SOURCE_PROJECT_ID == $CI_PROJECT_ID" in job["rules"][0]["if"]


def test_a_removed_sql_comment_is_not_a_file_header() -> None:
    diff = "diff --git a/a.sql b/a.sql\n--- a/a.sql\n+++ b/a.sql\n@@ -1,2 +1 @@\n--- ancien commentaire\n-select 1;\r\n+++ x;\n@@ -9 +7,0 @@\n-fin\n\\ No newline at end of file\n"
    [change] = parse_unified_diff(diff)
    assert (change.path, change.old_path) == ("a.sql", "a.sql")
    assert change.hunks == [(1, 1, ["-- ancien commentaire", "select 1;"]), (7, 0, ["fin"])] and change.old_lines == {1, 2, 9} and change.new_lines == {1}
