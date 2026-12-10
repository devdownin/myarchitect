"""Corpus de référence des heuristiques : chaque cas fixe le nombre d'occurrences attendu par règle.

Ajouter un cas = un dossier sous `tests/fixtures/heuristics-corpus/` + une entrée dans `EXPECTED`.
Les zéros documentent des faux positifs corrigés (ils ne doivent pas réapparaître).
"""

from __future__ import annotations

from pathlib import Path
import shutil

import pytest

from myarchitec.repo_mcp.heuristics import run_heuristics_scan

CORPUS = Path(__file__).parent / "fixtures" / "heuristics-corpus"

EXPECTED: dict[str, dict[str, int]] = {
    # @Transactional : interface, annotation de classe et méthode publique = faux positifs ; private et final = vrais.
    "spring-transactional": {"JAVA-003": 2},
    # SNAPSHOT : la version propre du projet est ignorée, la dépendance SNAPSHOT est signalée.
    "maven-snapshot": {"OBS-001": 1},
    "gradle-snapshot": {"OBS-001": 1},
    # Dockerfile livré sans USER = vrai positif ; Dockerfile .devcontainer ignoré.
    "dockerfiles": {"CONTAINER-002": 1, "ECO-H01": 1},
    # JS RegExp.exec() ignoré ; child_process.exec / eval / subprocess shell=True détectés.
    "ai-exec": {"AI-H01": 3},
}


def _scan(case: str, tmp_path: Path) -> dict:
    # Copie hors du dépôt myarchitec : sinon la racine Git englobante serait analysée.
    target = tmp_path / case
    shutil.copytree(CORPUS / case, target)
    return run_heuristics_scan(source_path=target)


@pytest.mark.parametrize("case", sorted(EXPECTED))
def test_heuristics_corpus(case: str, tmp_path: Path) -> None:
    counts = {h["rule_id"]: int(h["total_occurrences"]) for h in _scan(case, tmp_path)["heuristics"]}
    for rule_id, expected in EXPECTED[case].items():
        assert counts.get(rule_id, 0) == expected, f"{case}/{rule_id}: {counts.get(rule_id, 0)} != {expected}"


def test_transactional_hits_point_to_private_and_final_methods(tmp_path: Path) -> None:
    result = _scan("spring-transactional", tmp_path)
    java003 = next(h for h in result["heuristics"] if h["rule_id"] == "JAVA-003")
    assert {m["line"] for m in java003["matches"]} == {13, 17}
    assert all(m["path"].endswith("OwnerService.java") for m in java003["matches"])


def test_ai_h01_ignores_regex_exec_method_calls(tmp_path: Path) -> None:
    result = _scan("ai-exec", tmp_path)
    ai_h01 = next(h for h in result["heuristics"] if h["rule_id"] == "AI-H01")
    matched_paths = {m["path"] for m in ai_h01["matches"]}
    assert "safe_regex.js" not in matched_paths
    assert {"unsafe_exec.js", "unsafe_shell.py"} <= matched_paths


def test_eol_assessment_deduplicates_maven_and_gradle() -> None:
    from myarchitec.repo_mcp.eol import evaluate_eol_status

    inventory = {
        "modules": {
            "maven": [{"path": "pom.xml", "java_version": "17"}],
            "gradle": [{"path": "build.gradle", "java_version": "17"}],
        }
    }
    result = evaluate_eol_status(inventory)
    java = [it for it in result["items"] if it["technology"] == "Java"]
    assert len(java) == 1
    assert java[0]["evidence_paths"] == ["pom.xml", "build.gradle"]
    assert result["counts"]["supported"] + result["counts"]["approaching_eol"] + result["counts"]["eol"] == 1


def test_sec001_flags_private_key_files_and_skips_code_false_positives(tmp_path: Path) -> None:
    (tmp_path / "certs").mkdir()
    (tmp_path / "certs" / "client.key").write_text(
        "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAAfake\n-----END PRIVATE KEY-----\n",
        encoding="utf-8",
    )
    (tmp_path / "login.service.ts").write_text(
        "sendLogin(login: string, pwd: string) {}\nthis.model.password = form.password;\n",
        encoding="utf-8",
    )
    (tmp_path / ".gitlab-ci.yml").write_text("script:\n  - mvn sonar:sonar -Dsonar.token=$Token\n", encoding="utf-8")

    result = run_heuristics_scan(source_path=tmp_path)
    sec = next((h for h in result["heuristics"] if h["rule_id"] == "SEC-001"), None)
    assert sec is not None
    assert [(m["path"], m["line"]) for m in sec["matches"]] == [("certs/client.key", 1)]
    assert sec["matches"][0]["secret_types"] == ["private_key_pem"]
    assert "MIIE" not in sec["matches"][0]["excerpt"]
