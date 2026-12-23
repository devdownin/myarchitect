"""Pré-évaluation de STD-034 (versions supportées) à partir de l'évaluation EOL de l'inventaire."""

from __future__ import annotations

import json
from pathlib import Path

from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
from myarchitec.report_mcp.eol_findings import eol_signals, std034_status


def _item(tech: str, version: str, status: str, path: str = "pom.xml") -> dict:
    return {
        "technology": tech,
        "version": version,
        "status": status,
        "eol_date": "2023-11-18" if status == "eol" else None,
        "req_id": "STD-034",
        "evidence_path": path,
        "evidence_paths": [path],
    }


def _eol(*items: dict) -> dict:
    return {"catalog_version": "test", "reference_date": "2026-12-06", "items": list(items)}


def test_std034_status_by_version_mix() -> None:
    assert std034_status(None) is None
    assert std034_status(_eol()) is None
    status, why = std034_status(_eol(_item("Java", "21", "supported")))
    assert status == "compliant" and "Java 21" in why
    status, why = std034_status(_eol(_item("Java", "21", "supported"), _item("Spring Boot", "9.9.0", "unknown")))
    assert status == "not_verifiable" and "Spring Boot 9.9.0" in why
    # Hors support ou fin proche : traité par les indices, pas par le statut direct.
    assert std034_status(_eol(_item("Java", "8", "eol"))) is None


def test_eol_signals_locate_version_in_manifest(tmp_path: Path) -> None:
    (tmp_path / "pom.xml").write_text("<project>\n  <java.version>1.8</java.version>\n</project>\n", encoding="utf-8")
    signals = eol_signals(_eol(_item("Java", "1.8", "eol"), _item("Node.js", "22", "approaching_eol")), tmp_path)
    by_rule = {s["rule_id"]: s for s in signals}
    assert set(by_rule) == {"EOL-001", "EOL-002"}
    assert by_rule["EOL-001"]["matches"] == [{"path": "pom.xml", "line": 2, "excerpt": "<java.version>1.8</java.version>"}]
    assert by_rule["EOL-002"]["matches"] == []  # aucun manifeste lisible : pas de preuve, donc pas de constat


def _maven_repo(root: Path, java: str, boot: str) -> Path:
    (root / "src" / "main" / "java" / "com" / "acme").mkdir(parents=True)
    (root / "src" / "main" / "java" / "com" / "acme" / "App.java").write_text(
        "package com.acme;\npublic class App {}\n", encoding="utf-8"
    )
    (root / "pom.xml").write_text(
        "<project><modelVersion>4.0.0</modelVersion>\n"
        "  <parent>\n    <groupId>org.springframework.boot</groupId>\n"
        "    <artifactId>spring-boot-starter-parent</artifactId>\n"
        f"    <version>{boot}</version>\n  </parent>\n"
        f"  <properties>\n    <java.version>{java}</java.version>\n  </properties>\n"
        "  <groupId>com.acme</groupId><artifactId>demo</artifactId><version>1.0.0</version>\n</project>\n",
        encoding="utf-8",
    )
    return root


def _std034(out: Path, src: Path) -> tuple[dict, list[dict]]:
    boot = bootstrap_audit_workspace(source_path=src, output_dir=out, render_png=False)
    data = json.loads(Path(boot["files"]["audit_results"]).read_text(encoding="utf-8"))
    entry = next(e for e in data["compliance_matrix"] if e["req_id"] == "STD-034")
    findings = [f for f in data["findings"] if f["finding_id"] in entry["finding_ids"]]
    return entry, findings


def test_bootstrap_flags_end_of_life_versions(tmp_path: Path) -> None:
    src = _maven_repo(tmp_path / "old", java="11", boot="2.7.18")
    entry, findings = _std034(tmp_path / "out-old", src)
    assert entry["status"] == "partially_compliant"
    assert entry["origin"] == "deterministic" and entry["human_review"]["status"] == "pending"
    assert len(findings) == 1
    f = findings[0]
    assert "Spring Boot 2.7.18" in f["title"]
    assert f["severity"] in ("high", "medium") and f["confidence"] == "medium"
    assert f["proofs"] and f["proofs"][0]["path"] == "pom.xml"


def test_bootstrap_marks_supported_versions_compliant(tmp_path: Path) -> None:
    src = _maven_repo(tmp_path / "new", java="21", boot="4.2.1")
    entry, findings = _std034(tmp_path / "out-new", src)
    assert entry["status"] == "compliant"
    assert entry["origin"] == "deterministic"
    assert "Java 21" in entry["justification"] and "Spring Boot 4.2.1" in entry["justification"]
    assert findings == []
