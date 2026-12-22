"""Pré-évaluation déterministe de la matrice par bootstrap_audit."""

from __future__ import annotations

import json
from pathlib import Path

from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
from myarchitec.report_mcp.state import set_compliance_entry
from myarchitec.report_mcp.validator import validate_results


def _make_repo(base: Path, with_cycle: bool) -> Path:
    src = base / "repo"
    (src / "src/main/java/com/acme/a").mkdir(parents=True)
    (src / "src/main/java/com/acme/b").mkdir(parents=True)
    (src / "src/main/resources").mkdir(parents=True)
    (src / "pom.xml").write_text(
        '<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>'
        "<groupId>com.acme</groupId><artifactId>demo</artifactId><version>1.0.0</version></project>\n",
        encoding="utf-8",
    )
    beta_import = "import com.acme.a.Alpha;\n" if with_cycle else ""
    (src / "src/main/java/com/acme/a/Alpha.java").write_text(
        "package com.acme.a;\nimport com.acme.b.Beta;\npublic class Alpha { Beta b; }\n", encoding="utf-8"
    )
    (src / "src/main/java/com/acme/b/Beta.java").write_text(
        f"package com.acme.b;\n{beta_import}public class Beta {{ }}\n", encoding="utf-8"
    )
    (src / "src/main/resources/application.properties").write_text(
        "management.endpoints.web.exposure.include=*\n", encoding="utf-8"
    )
    return src


def test_bootstrap_pre_evaluates_verifiable_signals(tmp_path: Path) -> None:
    src = _make_repo(tmp_path, with_cycle=False)
    out = tmp_path / "out"
    boot = bootstrap_audit_workspace(source_path=src, output_dir=out, render_png=False)
    results_path = Path(boot["files"]["audit_results"])
    data = json.loads(results_path.read_text(encoding="utf-8"))
    matrix = {e["req_id"]: e for e in data["compliance_matrix"]}

    # Aucun cycle : STD-001 pré-évalué conforme, avec point fort associé.
    assert matrix["STD-001"]["status"] == "compliant"
    assert matrix["STD-001"]["origin"] == "deterministic"
    assert any("circulaire" in s for s in data["summary"]["strengths"])

    # Actuator exposé : constat candidat vérifié, statut provisoire partiel.
    auto = [f for f in data["findings"] if f["origin"] == "deterministic"]
    assert auto, "au moins un constat candidat attendu"
    actuator = next(f for f in auto if "Actuator" in f["title"])
    assert actuator["finding_id"].startswith("F-AUTO-")
    assert actuator["human_review"]["status"] == "pending"
    assert actuator["proofs"][0]["path"] == "src/main/resources/application.properties"
    for req in actuator["related_requirements"]:
        assert matrix[req]["status"] == "partially_compliant"
        assert actuator["finding_id"] in matrix[req]["finding_ids"]

    assert boot["overview"]["candidate_findings"] == len(auto)
    assert boot["overview"]["pre_evaluated_requirements"] >= 2

    qa = validate_results(results_path, source_path=src, rewrite_summary=False)
    assert qa["valid"] is True, qa["errors"]
    assert any("pré-évaluation déterministe" in w for w in qa["warnings"])
    assert any("Couverture d'évaluation" in w for w in qa["warnings"])

    # Une mise à jour par l'auditeur repasse l'origine à « auditor ».
    upd = set_compliance_entry(results_path, "STD-001", "compliant", "high", "Confirmé par lecture.")
    assert upd["entry"]["origin"] == "auditor"


def test_bootstrap_cycle_prevents_auto_compliance(tmp_path: Path) -> None:
    src = _make_repo(tmp_path, with_cycle=True)
    boot = bootstrap_audit_workspace(source_path=src, output_dir=tmp_path / "out", render_png=False)
    data = json.loads(Path(boot["files"]["audit_results"]).read_text(encoding="utf-8"))
    std001 = next(e for e in data["compliance_matrix"] if e["req_id"] == "STD-001")
    assert std001["status"] != "compliant"


def test_bootstrap_without_pre_evaluation_keeps_blank_matrix(tmp_path: Path) -> None:
    src = _make_repo(tmp_path, with_cycle=False)
    boot = bootstrap_audit_workspace(source_path=src, output_dir=tmp_path / "out", render_png=False, pre_evaluate=False)
    data = json.loads(Path(boot["files"]["audit_results"]).read_text(encoding="utf-8"))
    assert data["findings"] == []
    assert all(e["status"] == "not_verifiable" for e in data["compliance_matrix"])


def test_html_dashboard_accepts_masked_quoted_secret(tmp_path: Path) -> None:
    """Un extrait déjà masqué entre guillemets (`password: "****…"`) ne bloque pas le dashboard HTML."""
    from myarchitec.report_mcp.report_generator import generate_report

    src = _make_repo(tmp_path, with_cycle=False)
    (src / "k8s").mkdir()
    (src / "k8s" / "db.yml").write_text(
        'env:\n  - name: DB_PASSWORD\n    password: "petclinic-prod-pass"\n', encoding="utf-8"
    )
    out = tmp_path / "out"
    boot = bootstrap_audit_workspace(source_path=src, output_dir=out, render_png=False)
    data = json.loads(Path(boot["files"]["audit_results"]).read_text(encoding="utf-8"))
    assert any("Secret" in f["title"] for f in data["findings"])
    report = generate_report(boot["files"]["audit_results"], out, source_path=src, formats=("html",))
    page = Path(report["generated_files"]["html"]).read_text(encoding="utf-8")
    assert "petclinic-prod-pass" not in page


def test_docx_section5_groups_unverifiable_requirements(tmp_path: Path) -> None:
    """Section 5 : seules les exigences évaluées par domaine, les non vérifiables dans « À instruire »."""
    import docx

    from myarchitec.report_mcp.report_generator import generate_report

    src = _make_repo(tmp_path, with_cycle=False)
    out = tmp_path / "out"
    boot = bootstrap_audit_workspace(source_path=src, output_dir=out, render_png=False)
    report = generate_report(boot["files"]["audit_results"], out, source_path=src, formats=("docx",))
    document = docx.Document(report["generated_files"]["docx"])
    headings = [p.text for p in document.paragraphs if p.style.name.startswith("Heading")]
    assert any(h.startswith("À instruire — ") for h in headings)
    body = "\n".join(p.text for p in document.paragraphs)
    assert "Initialisé par bootstrap_audit" not in body
    assert "Preuves citées par les constats" in body


def test_bootstrap_initial_statuses_are_not_attributed_to_auditor(tmp_path: Path) -> None:
    """Les exigences initialisées à « non vérifiable » par l'outil ne doivent pas passer pour une évaluation."""
    src = _make_repo(tmp_path, with_cycle=False)
    for pre_evaluate in (True, False):
        out = tmp_path / f"out-{pre_evaluate}"
        boot = bootstrap_audit_workspace(source_path=src, output_dir=out, render_png=False, pre_evaluate=pre_evaluate)
        results_path = Path(boot["files"]["audit_results"])
        data = json.loads(results_path.read_text(encoding="utf-8"))
        assert data["compliance_matrix"]
        assert all(e["origin"] == "deterministic" for e in data["compliance_matrix"])

    # Instruire une exigence non vérifiable la rend à l'auditeur.
    nv = next(e for e in data["compliance_matrix"] if e["status"] == "not_verifiable")
    upd = set_compliance_entry(results_path, nv["req_id"], "not_applicable", "high", "Hors périmètre.")
    assert upd["entry"]["origin"] == "auditor"


def test_pre_evaluate_ingests_static_analysis_findings_safely(tmp_path: Path, monkeypatch) -> None:
    """A1 : les findings normalisés (gitleaks, trivy, semgrep) alimentent audit-results.json sans fuite de secret."""
    src = _make_repo(tmp_path, with_cycle=False)
    (src / "kafka.key").write_text(
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA1234567890\n-----END RSA PRIVATE KEY-----\n",
        encoding="utf-8",
    )
    (src / "packages.config").write_text(
        '<packages>\n  <package id="log4net" version="2.0.8" targetFramework="net48" />\n</packages>\n',
        encoding="utf-8",
    )
    out = tmp_path / "out-static"

    def fake_static(**kwargs):
        return {
            "tool_executions": [
                {"name": "gitleaks", "executed": True, "exit_code": 0, "findings_count": 1},
                {"name": "trivy", "executed": True, "exit_code": 0, "findings_count": 1},
                {"name": "semgrep", "executed": True, "exit_code": 0, "findings_count": 1},
            ],
            "normalized_findings": [
                {
                    "tool": "gitleaks",
                    "rule_id": "private-key",
                    "req_id": "STD-019",
                    "severity": "critical",
                    "confidence": "high",
                    "path": "kafka.key",
                    "start_line": 1,
                    "message": "Private Key detected",
                    "excerpt": "[REDACTED_PRIVATE_KEY]",
                },
                {
                    "tool": "trivy",
                    "kind": "vulnerability",
                    "cve_id": "CVE-2018-1285",
                    "pkg_name": "log4net",
                    "installed_version": "2.0.8",
                    "fixed_version": "2.0.10",
                    "req_id": "STD-021",
                    "severity": "critical",
                    "confidence": "high",
                    "path": "packages.config",
                    "message": "CVE-2018-1285 sur log4net@2.0.8 (corrigé en 2.0.10)",
                },
                {
                    "tool": "semgrep",
                    "rule_id": "java.lang.security.sqli",
                    "req_id": "STD-020",
                    "severity": "high",
                    "confidence": "medium",
                    "path": "src/main/java/com/acme/a/Alpha.java",
                    "start_line": 3,
                    "end_line": 3,
                    "message": "Potential SQLi",
                    "excerpt": "public class Alpha { Beta b; }",
                },
            ],
            "artifacts": [],
            "limitations": [],
        }

    def fake_arch_rules(**kwargs):
        return {"native_executions": [], "limitations": []}

    monkeypatch.setattr("myarchitec.tools_mcp.static_analysis.execute_static_analysis", fake_static)
    monkeypatch.setattr("myarchitec.tools_mcp.arch_rules.execute_architecture_rules", fake_arch_rules)

    boot = bootstrap_audit_workspace(
        source_path=src,
        output_dir=out,
        run_tools=True,
        allow_exec=True,
        render_png=False,
    )
    results_path = Path(boot["files"]["audit_results"])
    raw_text = results_path.read_text(encoding="utf-8")
    assert "BEGIN RSA PRIVATE KEY" not in raw_text
    data = json.loads(raw_text)
    matrix = {e["req_id"]: e for e in data["compliance_matrix"]}
    assert matrix["STD-019"]["status"] == "partially_compliant"
    assert matrix["STD-020"]["status"] == "partially_compliant"
    assert matrix["STD-021"]["status"] == "partially_compliant"
    trivy_finding = next(f for f in data["findings"] if "trivy" in f["title"])
    assert trivy_finding["proofs"][0]["path"] == "packages.config"
    assert trivy_finding["proofs"][0]["start_line"] == 2
    assert any(f["severity"] == "critical" and f["confidence"] == "medium" for f in data["findings"])

    qa = validate_results(results_path, source_path=src, rewrite_summary=False)
    assert qa["valid"] is True, qa["errors"]
