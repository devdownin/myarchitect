"""Qui appelle ce code, et la décision d'une personne sur un choix d'architecture."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from myarchitec.common import architecture_judgment as j
from myarchitec.common.errors import AuditError
from myarchitec.repo_mcp.callers import callers_text, find_callers
from myarchitec.repo_mcp.reading_plan import source_reader
from myarchitec.report_mcp.choices import list_choices, record_decision
from myarchitec.unified_mcp.server import create_unified_server

SECRET = "AKIA" + "Q7ZXWV3TRNML5KJH"
FILES = {
    "src/main/java/shop/Repo.java": "package shop;\npublic interface Repo {\n    void save(String order);\n}\n",
    "src/main/java/shop/SqlRepo.java": "package shop;\npublic class SqlRepo implements Repo {\n    @Override\n    public void save(String order) {\n        write(order);\n    }\n    private void write(String o) { }\n}\n",
    "src/main/java/shop/Orders.java": "package shop;\npublic class Orders {\n    private final Repo repo;\n    Orders(Repo repo) { this.repo = repo; }\n    public void place(String order) {\n        keep(order);\n"
                                      f'        repo.save("{SECRET}");\n    }}\n    void keep(String o) {{ }}\n    void orphan() {{ }}\n}}\n',
    "src/main/java/shop/Web.java": "package shop;\npublic class Web {\n    private final Orders orders = null;\n    @PostMapping(\"/orders\")\n    public void post(String body) {\n        orders.place(body);\n    }\n}\n",
    "src/main/java/shop/Loose.java": "package shop;\npublic class Loose {\n    void run(java.util.List<Object> all) {\n        all.forEach(orders -> orders.place(\"x\"));\n    }\n}\n",
    "src/test/java/shop/OrdersTest.java": "package shop;\nclass OrdersTest {\n    void t(Orders orders) {\n        orders.place(\"x\");\n    }\n}\n",
    "src/main/resources/beans.xml": '<bean class="shop.Orders" init-method="orphan"/>\n',
    "src/Mail.cs": "namespace Shop;\npublic partial class Mail\n{\n    public void Send(string to) { }\n}\n",
    "src/Mail.More.cs": "namespace Shop;\npublic partial class Mail\n{\n    [HttpPost]\n    public void All() { Send(\"a\"); }\n}\n",
    "tool/job.py": "def crunch(x):\n    return x\n\n\ndef main():\n    crunch(1)\n",
}


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    for name, text in FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return root


def _match(repo: Path, symbol: str, **options: Any) -> dict[str, Any]:
    (row,) = find_callers(repo, [symbol], **options)["results"]
    (match,) = row["matches"]
    return match


def test_a_call_through_the_interface_reaches_the_implementation(repo: Path) -> None:
    got = _match(repo, "SqlRepo#save", context=1)
    (call,) = got["callers"]["shown"]
    assert (call["caller"], call["line"], call["through"]) == ("shop.Orders#place", 7, "shop.Repo#save")
    # La ligne d'avant dit ce qui est gardé ailleurs ; un secret voisin reste masqué.
    assert "keep(order)" in call["code"] and SECRET not in json.dumps(got)
    assert [c["target"] for c in got["calls"]["shown"]] == ["shop.SqlRepo#write"]
    assert [i["symbol"] for i in _match(repo, "Repo.save")["implementations"]] == ["shop.SqlRepo#save"]


def test_callers_of_callers_tests_and_unresolved_calls_are_kept_apart(repo: Path) -> None:
    got = _match(repo, "Repo#save", depth=2)
    assert [(c["level"], c["caller"]) for c in got["callers"]["shown"]] == [(1, "shop.Orders#place"), (2, "shop.Web#post")]
    place = _match(repo, "src/main/java/shop/Orders.java:6")
    assert place["symbol"] == "shop.Orders#place" and place["callers"]["total"] == 1 and place["callers"]["in_tests"] == 1
    assert [p["path"] for p in place["possible_callers"]["shown"]] == ["src/main/java/shop/Loose.java"]
    assert _match(repo, "Orders#place", include_tests=True)["callers"]["total"] == 2


def test_no_caller_is_never_said_to_be_proved(repo: Path) -> None:
    got = _match(repo, "Orders#orphan")
    assert got["callers"]["total"] == 0 and any("ne prouve pas" in n for n in got["notes"])
    assert got["mentions_elsewhere"][0]["path"] == "src/main/resources/beans.xml"
    post = _match(repo, "Web#post")
    assert post["declared"][0]["annotations"] == ['@PostMapping("/orders")'] and any("cadriciel" in n for n in post["notes"])


@pytest.mark.parametrize(("symbol", "caller"), [("Mail.Send", "Shop.Mail#All"), ("crunch", "job#main"), ("Orders", "shop.Web")])
def test_other_languages_and_whole_types(repo: Path, symbol: str, caller: str) -> None:
    assert any(c["caller"].endswith(caller) for c in _match(repo, symbol)["callers"]["shown"])


def test_a_partial_class_is_declared_in_every_file(repo: Path) -> None:
    assert {d["path"] for d in _match(repo, "Mail")["declared"]} == {"src/Mail.cs", "src/Mail.More.cs"}


def test_unknown_and_shared_names(repo: Path) -> None:
    found = find_callers(repo, ["Orders#plase", "save"])
    assert not found["results"][0]["matches"] and "place" in found["results"][0]["close_names"]
    assert len(found["results"][1]["matches"]) == 2
    assert "place" in callers_text(found) and "Non suivis" in callers_text(found)
    with pytest.raises(AuditError):
        find_callers(repo, [])


# --- Trancher ---------------------------------------------------------------------------------------
@pytest.fixture()
def folder(repo: Path, tmp_path: Path) -> Path:
    out = tmp_path / "out"
    out.mkdir()
    option = {"change": "La base reçoit la commande avant la réponse au client.", "gains": "Aucune commande perdue.", "costs": "Une réponse plus lente.", "effort": "small"}
    choice = {"title": "Où garder les commandes", "problem": "La commande n'est gardée qu'en mémoire jusqu'à la réponse de la base.", "if_nothing": "Une commande se perd à l'arrêt.",
              "addresses": ["N-1"], "options": [{"name": "Écrire d'abord", **option}, {"name": "File durable", **option}], "recommended": 1,
              "why": "La base est déjà là ; une file devient utile si le volume augmente.", "evidence": ["src/main/java/shop/Orders.java:5-8"]}
    got = j.record_choices(out, [choice], [], source_reader(repo), known={"N-1"}, basis="a")
    assert got["accepted"], got
    return out


def test_a_person_decides_once(repo: Path, folder: Path) -> None:
    listed = list_choices(folder, str(repo), pending_only=True)
    (choice,) = listed["choices"]
    assert listed["pending"] == 1 and [o["number"] for o in choice["options"]] == [1, 2] and "outdated" not in choice
    for name in ("Claude", "l'assistant IA", " "):
        with pytest.raises(AuditError):
            record_decision(folder, choice["id"], 2, name)
    done = record_decision(folder, choice["id"], 2, "Dana", "Le volume va doubler.")
    assert done["state"] == "kept" and done["chosen"] == "File durable" and done["pending"] == 0
    with pytest.raises(AuditError, match="déjà été tranché par Dana"):
        record_decision(folder, choice["id"], 1, "Sam")
    assert record_decision(folder, choice["id"], 0, "Sam", replace=True)["state"] == "rejected"
    assert not list_choices(folder, pending_only=True)["choices"]


def test_a_choice_on_changed_code_says_so(repo: Path, folder: Path) -> None:
    path = repo / "src/main/java/shop/Orders.java"
    path.write_text(path.read_text(encoding="utf-8").replace("keep(order);", "forget(order);"), encoding="utf-8")
    assert list_choices(folder, str(repo))["choices"][0]["outdated"]


def test_the_tools_answer_through_mcp(repo: Path, folder: Path) -> None:
    server = create_unified_server(profile="read-only", toolsets=["dat"])

    def call(name: str, **arguments: Any) -> dict[str, Any]:
        return json.loads(asyncio.run(server.call_tool(name, arguments)).content[0].text)

    assert call("find_callers", source_path=str(repo), symbols=["Orders#place"])["results"][0]["matches"][0]["callers"]["total"] == 1
    key = call("get_architecture_choices", output_dir=str(folder))["choices"][0]["id"]
    assert call("decide_architecture_choice", output_dir=str(folder), item_id=key, option=1, decided_by="Dana")["state"] == "kept"
    assert j.load_judgment(folder).choices[0].verdict is not None
