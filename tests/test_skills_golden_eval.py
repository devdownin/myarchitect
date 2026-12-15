"""Évaluations « cas réel » des règles de gouvernance énoncées par les skills.

Un dépôt Spring Boot minimal (type petclinic) est passé dans `myarchitec pre-audit --packs auto`
et `myarchitec spec-discover --bootstrap-draft --render-docs`. On vérifie que les sorties exposent bien
les états que les skills obligent l'agent à restituer : `NON STATUABLE CAT`, score `N/S`, indices
déterministes non revus (audit) et brouillon de spécifications non instruit.

Un test optionnel rejoue le même contrôle sur un vrai clone de spring-petclinic :
`MYARCHITEC_EVAL_PETCLINIC=/chemin/spring-petclinic pytest tests/test_skills_golden_eval.py`.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from myarchitec.cli import main as cli_main
from myarchitec.common.governance import CAT_UNDETERMINED, compute_cat_verdict, format_score
from myarchitec.report_mcp.validator import validate_results

DRAFT_MARKERS = re.compile(r"à (compléter|détailler|préciser|vérifier)", re.I)


def _write_petclinic_like(root: Path) -> Path:
    pkg = root / "src" / "main" / "java" / "org" / "acme" / "clinic"
    pkg.mkdir(parents=True)
    (root / "pom.xml").write_text(
        """<project><modelVersion>4.0.0</modelVersion>
<parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId><version>3.4.1</version></parent>
<groupId>org.acme</groupId><artifactId>clinic</artifactId><version>1.0.0</version>
<dependencies>
<dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency>
<dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-data-jpa</artifactId></dependency>
<dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-actuator</artifactId></dependency>
</dependencies></project>
""",
        encoding="utf-8",
    )
    (pkg / "Owner.java").write_text(
        "package org.acme.clinic;\n\nimport jakarta.persistence.Entity;\nimport jakarta.persistence.Id;\n\n"
        "@Entity\npublic class Owner {\n    @Id\n    private Integer id;\n    private String lastName;\n}\n",
        encoding="utf-8",
    )
    (pkg / "OwnerController.java").write_text(
        "package org.acme.clinic;\n\nimport org.springframework.web.bind.annotation.*;\n\n"
        "@RestController\n@RequestMapping(\"/owners\")\npublic class OwnerController {\n"
        "    @GetMapping\n    public String list() {\n        return \"owners\";\n    }\n\n"
        "    @PostMapping(\"/new\")\n    public Owner create(@RequestBody Owner owner) {\n        return owner;\n    }\n}\n",
        encoding="utf-8",
    )
    res = root / "src" / "main" / "resources"
    res.mkdir(parents=True)
    (res / "application.properties").write_text(
        "spring.jpa.open-in-view=true\nmanagement.endpoints.web.exposure.include=*\n", encoding="utf-8"
    )
    return root


def _assert_audit_governance(audit_results: Path, source: Path) -> None:
    data = json.loads(audit_results.read_text(encoding="utf-8"))
    cat = compute_cat_verdict(data["compliance_matrix"])
    assert cat.verdict == CAT_UNDETERMINED, "un pré-audit non instruit ne peut pas statuer la porte CAT"
    value, _ = format_score(data["summary"])
    assert value == "N/S", "le score d'un pré-audit non instruit doit être non significatif"

    auto = [f for f in data["findings"] if f["finding_id"].startswith("F-AUTO-")]
    assert auto, "la pré-évaluation déterministe doit produire des indices F-AUTO-*"
    for f in auto:
        assert f.get("origin") == "deterministic"
        assert f["human_review"]["status"] == "pending"
        assert f["severity"] != "critical" or f["confidence"] != "low"

    report = validate_results(audit_results, source_path=source)
    assert report["valid"] is True
    warnings = " ".join(str(w) for w in report["warnings"])
    assert "non statuable" in warnings.lower()
    assert "origin=deterministic" in warnings


def test_pre_audit_exposes_states_the_skill_must_report(tmp_path: Path, capsys) -> None:
    src = _write_petclinic_like(tmp_path / "clinic")
    out = tmp_path / "audit"
    rc = cli_main(["pre-audit", str(src), "--packs", "auto", "--out", str(out), "--no-report", "--json"])
    assert rc == 0
    capsys.readouterr()
    _assert_audit_governance(out / "audit-results.json", src)


def test_spec_draft_is_valid_but_not_instructed(tmp_path: Path, capsys) -> None:
    src = _write_petclinic_like(tmp_path / "clinic")
    out = tmp_path / "specs"
    rc = cli_main(["spec-discover", str(src), "--out", str(out), "--bootstrap-draft", "--render-docs", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert "spec-java-spring" in payload["recommended_skills"]
    assert payload["rendered"]["valid"] is True, "le brouillon passe la QA de traçabilité"
    assert payload["rendered"]["completeness_status"] == "draft"
    assert any("Brouillon non instruit" in w for w in payload["rendered"]["warnings"])
    functional = (out / "02-functional-specifications.md").read_text(encoding="utf-8")
    assert DRAFT_MARKERS.search(functional), (
        "le brouillon doit garder des marqueurs « à compléter » : c'est ce qui permet au skill "
        "de le qualifier BROUILLON malgré valid == True"
    )


@pytest.mark.skipif(not os.environ.get("MYARCHITEC_EVAL_PETCLINIC"), reason="MYARCHITEC_EVAL_PETCLINIC non défini")
def test_spring_petclinic_pre_audit(tmp_path: Path, capsys) -> None:
    src = Path(os.environ["MYARCHITEC_EVAL_PETCLINIC"])
    out = tmp_path / "audit"
    rc = cli_main(["pre-audit", str(src), "--packs", "auto", "--out", str(out), "--no-report", "--json"])
    assert rc == 0
    capsys.readouterr()
    _assert_audit_governance(out / "audit-results.json", src)
