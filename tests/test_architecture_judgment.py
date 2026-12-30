"""Jugement d'architecture : l'outil vérifie ce qui se vérifie, une personne tranche, rien ne s'applique seul."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
from typing import Any

import pytest

from myarchitec.cli import main
from myarchitec.common import architecture_judgment as j
from myarchitec.common.code_notes import record_notes, review_notes
from myarchitec.common.errors import AuditError
from myarchitec.mission_exam import signature
from myarchitec.repo_mcp.reading_plan import source_reader

APP = "src/main/java/org/shop/OrderController.java"
CODE = """package org.shop;

public class OrderController {
    private final java.util.concurrent.atomic.AtomicLong id = new java.util.concurrent.atomic.AtomicLong();

    public long create() {
        return id.incrementAndGet();
    }
}
"""
TITLES = {"N-RISK-1": "Numéros en double"}


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    (root / APP).parent.mkdir(parents=True)
    (root / APP).write_bytes(CODE.encode())
    return root


def _fix(**changes: Any) -> dict[str, Any]:
    return {"id": "N-RISK-1", "summary": "Prend le numéro dans la base au lieu de la mémoire.", "effects": "Les anciens numéros restent valables.",
            "edits": [{"path": APP, "old": "        return id.incrementAndGet();", "new": "        return sequence.next();"}],
            "test": {"path": "src/test/java/org/shop/OrderControllerTest.java", "code": "package org.shop;\n\nclass OrderControllerTest {\n    void keepsCounting() {\n    }\n}\n",
                     "proves": "Deux démarrages ne donnent pas le même numéro."}, **changes}


def _edit(old: str, new: str, path: str = APP) -> dict[str, Any]:
    return {"edits": [{"path": path, "old": old, "new": new}]}


def _record(repo: Path, out: Path, *rows: dict[str, Any]) -> dict[str, Any]:
    out.mkdir(exist_ok=True)
    return j.record_fixes(out, rows, repo, source_reader(repo), titles=TITLES, author="essai")


def _choice(**changes: Any) -> dict[str, Any]:
    option = {"change": "La base donne le numéro par une séquence dédiée.", "gains": "Aucun doublon possible.", "costs": "Un aller-retour de plus.", "effort": "small"}
    return {"title": "Où naissent les numéros", "problem": "Le numéro vit en mémoire, donc chaque instance compte de son côté.", "if_nothing": "Des doublons à chaque redémarrage.",
            "addresses": ["N-RISK-1"], "options": [{"name": "Séquence en base", **option}, {"name": "Identifiant UUID", **option}], "recommended": 1,
            "why": "La base est déjà là ; un UUID devient préférable sans base commune.", "evidence": [f"{APP}:4"], **changes}


TRADEOFF = {"decision": "Compteur en mémoire", "favors": ["performance"], "hurts": ["intégrité des données"], "why": "Aucun accès à la base, mais le compteur repart à zéro.", "evidence": [f"{APP}:4"]}


def _choices(repo: Path, out: Path, choices: list[Any], tradeoffs: list[Any] | None = None, **options: Any) -> dict[str, Any]:
    out.mkdir(exist_ok=True)
    return j.record_choices(out, choices, tradeoffs or [], source_reader(repo), known={"N-RISK-1"}, **{"basis": "a", **options})


# --- Correctifs ------------------------------------------------------------------------------------
@pytest.mark.parametrize("crlf", [False, True])
@pytest.mark.parametrize("last_newline", [False, True])
def test_the_saved_patch_applies_and_touches_nothing(repo: Path, tmp_path: Path, crlf: bool, last_newline: bool) -> None:
    text = CODE if last_newline else CODE.rstrip("\n")
    before = text.replace("\n", "\r\n").encode() if crlf else text.encode()
    (repo / APP).write_bytes(before)
    out = tmp_path / "out"
    assert _record(repo, out, _fix(edits=[*_fix()["edits"], {"path": APP, "old": "    }\n}", "new": "    }\n    // fin\n}"}])) ["accepted"] == ["N-RISK-1"]
    assert (repo / APP).read_bytes() == before and not (repo / "src/test").exists()
    # Relu depuis le fichier : c'est ce patch-là qu'une personne appliquera.
    [name] = j.write_patches(out, j.load_judgment(out))
    # Git pour Windows réécrit les fins de ligne selon ce réglage ; ici, c'est le patch qu'on vérifie.
    done = subprocess.run(["git", "-c", "core.autocrlf=false", "apply", str(out / j.PATCHES_DIR / name)], cwd=repo, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    after = (repo / APP).read_bytes()
    assert b"sequence.next()" in after and after.count(b"\r\n") == (after.count(b"\n") if crlf else 0)
    assert (repo / "src/test/java/org/shop/OrderControllerTest.java").is_file()


@pytest.mark.parametrize(("changes", "why"), [
    (_edit("return id.next();", "return 1;"), "introuvable"),
    (_edit("AtomicLong", "LongAdder"), "présent 2 fois"),
    (_edit("        return id.incrementAndGet();", "        return id.incrementAndGet(;"), "erreur de syntaxe"),
    (_edit("x", "y", "../ailleurs.java"), "pas un chemin du dépôt"),
    (_edit("x", "y", ".git/config"), "pas un chemin du dépôt"),
    (_edit("x", "y", "absent.java"), "introuvable dans le dépôt"),
    (_edit("        return id.incrementAndGet();", "\n".join(["        id.get();"] * 130)), "lignes changées"),
    (_edit("        return id.incrementAndGet();", '        String key = "AKIA' + 'Q7ZXWV3TRNML5KJH"; return 1;'), "secret en clair"),
    (_edit("        return id.incrementAndGet();", "        return id.incrementAndGet();"), "ne change pas"),
    ({"test": {"path": APP, "code": "class A { void m() { } } // un test assez long pour passer", "proves": "Rien, il écrase le code."}}, "existe déjà"),
    ({"test": None}, "no_test"),
    ({"patch": "faux"}, "rempli par l'outil"),
    ({"id": "N-RISK-2"}, "pas à corriger ici"),
])
def test_a_wrong_fix_is_refused_with_its_reason(repo: Path, tmp_path: Path, changes: dict[str, Any], why: str) -> None:
    got = _record(repo, tmp_path / "out", _fix(**changes))
    assert not got["accepted"] and why in got["refused"][0]["reason"]
    assert not (tmp_path / "out" / j.JUDGMENT_FILENAME).exists()


def test_a_masked_secret_is_never_written_back(repo: Path, tmp_path: Path) -> None:
    (repo / "app.yml").write_text("password: hunter2hunter2\nport: 1\n", encoding="utf-8")
    got = _record(repo, tmp_path / "out", _fix(**_edit("port: 1", "port: 2\npassword: hunt****…", "app.yml")))
    assert "secret masqué" in got["refused"][0]["reason"]


def test_a_fix_whose_code_changed_says_so(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    _record(repo, out, _fix())
    read = source_reader(repo)
    assert not j.stale_refs(j.load_judgment(out), read)
    (repo / APP).write_text(CODE.replace("create", "add"), encoding="utf-8")
    stale = j.stale_refs(j.load_judgment(out), read)
    assert stale == {"N-RISK-1"} and "le code a changé" in j.fixes_markdown(j.load_judgment(out), stale)


# --- Choix -----------------------------------------------------------------------------------------
@pytest.mark.parametrize(("changes", "why"), [
    ({"options": _choice()["options"][:1]}, "options"),
    ({"options": [_choice()["options"][0]] * 2}, "même nom"),
    ({"recommended": 3}, "de 1 à 2"),
    ({"if_nothing": "Rien"}, "if_nothing"),
    ({"addresses": ["N-RISK-9"]}, "`addresses` inconnu"),
    ({"evidence": ["absent.java:1"]}, "absent.java"),
    ({"verdict": {"option": 1, "by": "modèle", "on": "2026-01-01"}}, "par une personne"),
])
def test_a_wrong_choice_is_refused_with_its_reason(repo: Path, tmp_path: Path, changes: dict[str, Any], why: str) -> None:
    got = _choices(repo, tmp_path / "out", [_choice(**changes)])
    assert not got["accepted"] and why in got["refused"][0]["reason"]


def test_a_second_answer_completes_the_first(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    _choices(repo, out, [_choice()], [{**TRADEOFF, "favors": ["vitesse"]}])
    assert not j.was_judged(j.load_judgment(out), "a")
    _choices(repo, out, [], [TRADEOFF])
    book = j.load_judgment(out)
    assert j.was_judged(book, "a") and len(book.choices) == len(book.tradeoffs) == 1
    # D'autres problèmes : ce qui attendait encore est remplacé.
    _choices(repo, out, [_choice(title="Un tout autre sujet")], basis="b")
    assert [c.title for c in j.load_judgment(out).choices] == ["Un tout autre sujet"]


def test_what_a_person_decided_survives_and_becomes_a_decision(repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "out"
    key = _choices(repo, out, [_choice()])["accepted"][0]
    before = signature(out)
    assert not j.decided_adrs(j.load_judgment(out))
    assert main(["decide", str(out), key, "--option", "2", "--author", "Ada", "--reason", "Pas de base commune"]) == 0
    [adr] = j.decided_adrs(j.load_judgment(out))
    assert adr["status"] == "VALIDATED" and adr["decision"].startswith("Identifiant UUID") and "Ada" in adr["trust"] and adr["considered_options"] == ["Séquence en base"]
    assert signature(out) == before
    assert "déjà tranché" in _choices(repo, out, [_choice()], basis="b")["refused"][0]["reason"]
    _choices(repo, out, [], basis="c", nothing="Aucun problème ne demande un choix ici.")
    assert [c.id for c in j.load_judgment(out).choices] == [key]
    assert main(["decide", str(out), key, "--reject", "--author", "Ada"]) == 0
    assert not j.decided_adrs(j.load_judgment(out)) and j.choices_markdown(j.load_judgment(out)) == ""
    assert main(["decide", str(out), key, "--option", "3", "--author", "Ada"]) == 1 and "de 1 à 2" in capsys.readouterr().err
    with pytest.raises(AuditError, match="obligatoire"):
        j.decide(out, key, 1, " ")


# --- Dossier d'architecture ------------------------------------------------------------------------
def _git(repo: Path, *args: str, day: str = "2024-03-02T10:00:00") -> None:
    import os

    subprocess.run(["git", "-c", "user.name=Ada", "-c", "user.email=ada@example.org", *args], cwd=repo, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_DATE": day, "GIT_COMMITTER_DATE": day})


def test_history_tells_when_and_why_without_naming_anyone(repo: Path) -> None:
    assert j.introduced(repo, [f"{APP}:4"]) == ""
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "Compteur en mémoire, vu avec bob@example.org et @bob")
    (repo / APP).write_text(CODE.replace("create", "add"), encoding="utf-8")
    _git(repo, "commit", "-qam", "Bump truc from 1 to 2", day="2025-03-02T10:00:00")
    told = j.introduced(repo, [f"{APP}:4-6"])
    assert told.startswith("depuis le 2024-03-02") and "Compteur en mémoire" in told and "bob" not in told and "Ada" not in told
    assert len(j.history(repo, {APP})) == 1 and j.history(repo, set()) == [] and j.history(repo, {APP}, "--output=x") != []


def test_the_dat_shows_what_waits_and_what_is_decided(repo: Path, tmp_path: Path) -> None:
    from myarchitec.dat.generator import generate_dat

    (repo / "pom.xml").write_text("<project><groupId>o</groupId><artifactId>shop</artifactId><version>1</version></project>", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "Compteur en mémoire")
    out = tmp_path / "out"
    out.mkdir()
    note = {"kind": "decision", "subject": "Compteur local", "statement": "Le numéro vient d'un compteur gardé en mémoire.", "evidence": [f"{APP}:4"], "quote": "AtomicLong id = new",
            "certainty": "fact", "preconditions": "Un seul exemplaire tourne.", "postconditions": "Le compteur repart à zéro.", "covers": ["Séquence en base"]}
    risk = {"kind": "risk", "subject": "Numéros en double", "statement": "Le compteur repart de zéro à chaque démarrage.", "evidence": [f"{APP}:4"], "quote": "AtomicLong id = new",
            "certainty": "fact", "postconditions": "Deux commandes portent le même numéro."}
    got = record_notes(out, [note, risk], source_reader(repo))
    assert len(got["accepted"]) == 2, got
    rid = next(a for a in got["accepted"] if "RISK" in a)
    j.record_fixes(out, [_fix(id=rid)], repo, source_reader(repo), titles={rid: "Numéros en double"})
    key = _choices(repo, out, [_choice()], [TRADEOFF], since=lambda refs: j.introduced(repo, refs))["accepted"][0]
    generate_dat(repo, out, formats=("md", "json"))
    text = (out / "dat.md").read_text(encoding="utf-8")
    assert "Choix d'architecture à trancher" in text and "Compromis relevés" in text and f"correctifs/{rid}.patch" in text
    assert "**Dans le code :** depuis le 2024-03-02" in text and text.count("Dans le code depuis le 2024-03-02") == 2
    j.decide(out, key, 1, "Ada")
    review_notes(out, {rid}, "rejected", "Ada")
    generate_dat(repo, out, formats=("md", "json"))
    text = (out / "dat.md").read_text(encoding="utf-8")
    adr = f"ADR-OPT-{key[2:].upper()}"
    assert "tranché par Ada" in text and adr in text and "Correctifs proposés" not in text
    # Une décision retirée ne revient pas par le dossier précédent.
    j.decide(out, key, 0, "Ada")
    generate_dat(repo, out, formats=("md", "json"))
    assert adr not in (out / "dat.md").read_text(encoding="utf-8")


# --- Mission ---------------------------------------------------------------------------------------
def test_the_mission_asks_for_choices_then_fixes_and_applies_nothing(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from myarchitec import cli
    from myarchitec.mission_agents import Reply, run_with_engine
    from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace

    monkeypatch.setattr(cli, "run_analyze", lambda source, *, output_dir, **_: bootstrap_audit_workspace(source, output_dir))
    out, seen = tmp_path / "out", []
    usage = {"model": "essai", "input_tokens": 1000, "output_tokens": 100, "cost_usd": 0.001}
    risk = {"kind": "risk", "subject": "Numéros en double", "statement": "Le compteur repart de zéro à chaque démarrage.", "evidence": [f"{APP}:4"], "quote": "AtomicLong id = new",
            "certainty": "fact", "postconditions": "Deux commandes portent le même numéro."}

    out.mkdir()
    [rid] = record_notes(out, [risk], source_reader(repo))["accepted"]

    def engine(prompt: str, schema: dict[str, Any], _left: float) -> Reply:
        parts = schema["properties"]
        if "tradeoffs" in parts:
            seen.append("options")
            assert rid in prompt and "Séquence" not in prompt
            return Reply({"choices": [_choice(addresses=[rid])], "tradeoffs": [TRADEOFF]}, usage)
        if "fixes" in parts:
            seen.append("fixes")
            bad = seen.count("fixes") == 1
            if not bad:
                assert "introuvable" in prompt
            return Reply({"fixes": [_fix(id=rid, **(_edit("pas là", "x") if bad else {}))]}, usage)
        return Reply({}, usage)

    # L'audit et le récit restent sans réponse : la mission les met de côté et continue.
    done = run_with_engine(str(repo), out, engine)
    assert done["status"] == "done", done
    assert seen == ["options", "fixes", "fixes"]
    assert (repo / APP).read_text(encoding="utf-8") == CODE
    report = (out / "mission.md").read_text(encoding="utf-8")
    assert "## À trancher (1)" in report and "## Correctifs à relire (1)" in report and len(list((out / "correctifs").glob("*.patch"))) == 1
    # Rien n'a changé : une nouvelle passe ne repaie ni les choix, ni le correctif.
    run_with_engine(str(repo), out, engine)
    assert seen == ["options", "fixes", "fixes"]
    assert json.loads((out / "mission.json").read_text(encoding="utf-8"))["status"] == "done"
