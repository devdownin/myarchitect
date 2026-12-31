"""La synthèse d'une page : cinq problèmes, leur preuve, le correctif, et ce qui n'a pas été examiné. Avec et sans IA."""

from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from myarchitec.cli import main, run_analyze, run_pre_audit
from myarchitec.common.architecture_judgment import JUDGMENT_FILENAME, PATCHES_DIR
from myarchitec.common.code_notes import CodeNote, save_notes
from myarchitec.mission import MISSION_FILENAME
from myarchitec.report_mcp.dossier_front import synthesis_lines, top_risks, write_synthesis


def _finding(n: int, severity: str = "medium", **extra: object) -> dict:
    return {"finding_id": f"F-{n}", "title": f"[Indice automatique] Constat {n}", "domain": f"D{n}", "severity": severity, "confidence": "medium", "occurrences": 1,
            "origin": "deterministic", "proofs": [{"path": f"src/main/java/com/acme/C{n}.java", "start_line": n}], "impact": f"Effet {n}.",
            "recommendation": f"Corriger {n}.", "human_review": {"status": "pending"}, **extra}


def _audit(*findings: dict) -> dict:
    return {"metadata": {"project": "shop", "commit": "abcdef1234", "branch": "main", "tools_executed": [], "limitations": ["Aucun rapport de couverture trouvé."]},
            "summary": {"compliance_stats": {"evaluable": 0, "total": 2, "not_applicable": 0}, "maturity_score": None}, "findings": list(findings),
            "compliance_matrix": [{"req_id": f"STD-{n}", "requirement": "Exigence", "domain": "Sécurité & secrets", "status": "not_verifiable", "gate": gate, "finding_ids": []}
                                  for n, gate in enumerate(("blocking_cat", "recommended"))]}


def _risk(n: int, **extra: object) -> CodeNote:
    return CodeNote.model_validate({"id": f"N-RISK-{n}", "kind": "risk", "subject": f"Risque {n}", "statement": "Une commande payée peut être perdue sans trace.",
                                    "evidence": [f"src/main/java/com/acme/R{n}.java:10-12"], "quote": "send(order).get();", "postconditions": f"Conséquence {n}.",
                                    "challenge": "stands", "certainty": "fact", "digests": ["x"], **extra})


def _write(folder: Path, name: str, data: object) -> None:
    (folder / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _page(folder: Path) -> str:
    return (folder / "synthese.html").read_text(encoding="utf-8")


def test_sans_ia_cinq_problemes_au_plus_et_la_lecture_manquante_est_dite(tmp_path: Path) -> None:
    _write(tmp_path, "audit-results.json", _audit(*(_finding(n) for n in range(1, 8))))
    files = write_synthesis(tmp_path)
    page = _page(tmp_path)
    assert set(files) == {"synthesis_html", "synthesis_md", "synthesis_docx"} and all(Path(f).is_file() for f in files.values())
    assert page.count('<li><span class="tag') == 5 and "Les 5 problèmes à traiter" in page
    assert "règle automatique, à confirmer" in page and "Corriger 1." in page and "<code>C1.java:1</code>" in page
    missing = page[page.index("n&#x27;a pas été examiné"):]
    assert "pas été lu par une IA" in missing and "2 exigences d&#x27;audit sur 2 sans preuve" in missing and "dont 1 bloquante" in missing
    assert "Aucun scanner externe" in missing and "couverture" in missing
    assert 'name="viewport"' in page and "<script" not in page and "http" not in re.sub(r"<style>.*?</style>", "", page, flags=re.S)


def test_un_risque_contre_verifie_passe_devant_les_indices_sans_recevoir_de_gravite() -> None:
    audit = {"findings": [_finding(1, "high"), _finding(2, "medium"), _finding(3, "critical")]}
    notes = [_risk(1), _risk(2, certainty="hypothesis"), _risk(3, challenge=""), _risk(4, challenge="refuted"), _risk(5, review="rejected")]
    risks, high = top_risks(audit, {}, {}, 9, notes=notes)
    assert [r["title"] for r in risks] == ["Constat 3", "Risque 1", "Constat 1", "Risque 2", "Constat 2", "Risque 3"]
    assert high == 2  # l'avis de l'IA n'entre pas dans le compte des constats élevés
    assert risks[1]["severity"] == "" and risks[1]["severity_label"] == "gravité à fixer" and risks[1]["why"] == "Conséquence 1."
    assert risks[3]["source"].endswith("hypothèse") and "non contre-vérifié" in risks[5]["source"]


OPTION = {"name": "Option une", "change": "Rejouer l'envoi jusqu'à trois fois avant l'erreur.", "gains": "Aucune commande perdue.", "costs": "Un peu de latence.", "effort": "small"}


def test_correctif_patch_puis_option_puis_rien(tmp_path: Path) -> None:
    _write(tmp_path, "audit-results.json", _audit())
    save_notes(tmp_path, [_risk(n) for n in (1, 2, 3)])
    choice = {"id": "O-1", "title": "Garantir l'envoi des commandes", "problem": "p" * 40, "if_nothing": "Des commandes se perdent encore.", "addresses": ["N-RISK-1", "N-RISK-2"],
              "options": [OPTION, {**OPTION, "name": "Option deux"}], "recommended": 2, "why": "w" * 40, "evidence": ["a.java:1"]}
    fix = {"id": "N-RISK-1", "title": "T", "summary": "Rejoue l'envoi avant de rendre la main.", "effects": "Un peu plus lent.", "edits": [{"path": "a", "old": "b", "new": "c"}], "patch": "x"}
    _write(tmp_path, JUDGMENT_FILENAME, {"choices": [choice], "fixes": [fix]})
    (tmp_path / PATCHES_DIR).mkdir()
    (tmp_path / PATCHES_DIR / "N-RISK-1.patch").write_text("x", encoding="utf-8")
    write_synthesis(tmp_path)
    one, two, three = _page(tmp_path).split('<li><span class="tag')[1:4]
    assert 'href="correctifs/N-RISK-1.patch"' in one and "Rejoue l&#x27;envoi" in one
    assert "Option deux : Rejouer" in two and "Conseillé, à trancher" in two and "patch" not in two
    assert "Aucun correctif rédigé" in three
    assert "Trancher 1 choix d&#x27;architecture" in _page(tmp_path)

    # Une personne a tranché : son choix remplace le conseil et le patch.
    choice["verdict"] = {"option": 1, "by": "Ana", "on": "2026-12-30"}
    _write(tmp_path, JUDGMENT_FILENAME, {"choices": [choice], "fixes": [fix]})
    write_synthesis(tmp_path)
    one = _page(tmp_path).split('<li><span class="tag')[1]
    assert "Option une" in one and "Décidé par Ana" in one and "N-RISK-1.patch" not in one

    # Un patch absent du dossier n'est pas annoncé.
    choice.pop("verdict")
    (tmp_path / PATCHES_DIR / "N-RISK-1.patch").unlink()
    _write(tmp_path, JUDGMENT_FILENAME, {"choices": [], "fixes": [fix]})
    write_synthesis(tmp_path)
    assert "N-RISK-1.patch" not in _page(tmp_path)


def _mission(**extra: object) -> dict:
    return {"schema_version": "1.0", "source": "x", "ref": None, "started_on": "2026-12-30", "budget": {"usd": 5.0, "tokens": 1000}, "depth": "standard", "items": {}, "looks": [],
            "refusals": [], "current": None, "status": "done", "analyzed": True, "usage": [{"phase": "reading", "model": "m", "calls": 1, "input_tokens": 1, "output_tokens": 1,
                                                                                               "uncounted": 0, "cost_usd": 4.9, "unpriced": 0}], **extra}


def test_mission_arretee_par_son_budget(tmp_path: Path) -> None:
    _write(tmp_path, "audit-results.json", _audit())
    save_notes(tmp_path, [_risk(1)])
    _write(tmp_path, MISSION_FILENAME, _mission(stopped="budget", held={"reading": 24, "audit": 52, "fixes": 1}, items={"fixes:N-RISK-1": {"aside": "x"}}))
    write_synthesis(tmp_path)
    page = _page(tmp_path)
    assert "4,90 $ sur 5,00 $" in page and "24 sujets de lecture, 52 constats ou exigences d&#x27;audit, 1 correctif à proposer" in page
    assert "correctifs proposés (1)" in page and "pas été lu par une IA" not in page
    _write(tmp_path, MISSION_FILENAME, _mission(status="running", held={}, current={"phase": "reading"}))
    write_synthesis(tmp_path)
    assert "pas terminée" in _page(tmp_path)


def test_le_texte_du_depot_est_echappe(tmp_path: Path) -> None:
    _write(tmp_path, "audit-results.json", _audit(_finding(1, title="<img src=x onerror=alert(1)>", impact="**gras** <b>")))
    write_synthesis(tmp_path)
    page = _page(tmp_path)
    assert "<img" not in page and "<b>" not in page and "<strong>gras</strong>" in page


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    root.mkdir()
    (root / "README.md").write_text("# Shop\n\nShop gère les commandes des clients professionnels.\n", encoding="utf-8")
    (root / "Dockerfile").write_text("FROM eclipse-temurin:21\nCOPY app.jar /app.jar\nCMD java -jar /app.jar\n", encoding="utf-8")
    (root / "pom.xml").write_text("<project><artifactId>shop</artifactId></project>", encoding="utf-8")
    return root


@pytest.mark.parametrize("profile", ["full", "docs", "express"])
def test_chaque_profil_ecrit_la_synthese(repo: Path, tmp_path: Path, profile: str) -> None:
    out = tmp_path / "out"
    res = run_analyze(str(repo), output_dir=out, profile=profile)  # type: ignore[arg-type]
    page = _page(out)
    assert res["artifacts"]["synthesis_html"] == str(out / "synthese.html")
    for rel in re.findall(r'<nav>(.*)</nav>', page)[0].split('href="')[1:]:
        assert (out / rel.split('"')[0]).is_file()
    portal = out / ("dat/dat.html" if profile == "docs" else "audit-dashboard.html")
    assert "synthese.html" in portal.read_text(encoding="utf-8")
    if profile == "docs":
        assert "Aucun audit dans ce dossier" in page


def test_commandes_affichent_les_problemes(repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "out"
    assert main(["pre-audit", str(repo), "--out", str(out)]) == 0
    said = capsys.readouterr().out
    assert "Preuve : Dockerfile" in said and "Correctif :" in said and "Ce qui n'a pas été examiné" in said and str(out / "synthese.html") in said
    assert synthesis_lines(tmp_path) == []
    assert "synthesis_html" in run_pre_audit(str(repo), str(out))["files"]
