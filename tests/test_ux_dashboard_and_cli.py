"""Tests UI/UX du portail HTML (revue humaine, CSV, diff, modes) et CLI (`packs`, `export-issues`, `--open`)."""

from __future__ import annotations

import csv
from datetime import date
import json
from pathlib import Path
import webbrowser

from myarchitec.cli import main as cli_main
from myarchitec.common.labels import compute_maturity
from myarchitec.common.models import (
    AuditMetadata,
    AuditResults,
    ComplianceEntry,
    ComplianceStatus,
    Confidence,
    EffortEstimate,
    Finding,
    FindingProof,
    FindingStatus,
    InfoLevel,
    InventorySection,
    Priority,
    RemediationAction,
    RiskItem,
    Severity,
)
from myarchitec.report_mcp.issue_exporter import export_remediation_issues
from myarchitec.report_mcp.report_generator import generate_report


def _make_sample_results(
    repo: Path,
    *,
    audit_id: str,
    std001_status: ComplianceStatus,
    std019_status: ComplianceStatus,
    include_extra_finding: bool,
) -> AuditResults:
    f1 = Finding(
        finding_id="F-001",
        title="Secret exposé en dur",
        domain="Sécurité & secrets",
        severity=Severity.CRITICAL,
        confidence=Confidence.HIGH,
        status=FindingStatus.NON_COMPLIANT,
        related_requirements=["STD-019"],
        info_level=InfoLevel.FACT,
        observation="Clé API en clair.",
        proofs=[FindingProof(path="src/Main.java", start_line=1, end_line=1, excerpt="public class Main {}")],
        impact="Fuite d'accès.",
        recommendation="Utiliser Vault.",
        priority=Priority.P0,
        acceptance_criteria="Zéro secret en dur.",
    )
    findings = [f1]
    if std001_status != ComplianceStatus.COMPLIANT:
        findings.append(
            Finding(
                finding_id="F-002",
                title="Cycle inter-modules détecté",
                domain="Modularité & couplage",
                severity=Severity.HIGH,
                confidence=Confidence.HIGH,
                status=FindingStatus.NON_COMPLIANT,
                related_requirements=["STD-001"],
                info_level=InfoLevel.FACT,
                observation="Cycle A <-> B.",
                proofs=[FindingProof(path="src/Main.java", start_line=1, end_line=1, excerpt="public class Main {}")],
                impact="Build fragile.",
                recommendation="Introduire un module contrat.",
                priority=Priority.P1,
                acceptance_criteria="Graphe acyclique.",
            )
        )
    if include_extra_finding:
        findings.append(
            Finding(
                finding_id="F-003",
                title="Nouveau constat de sécurité détecté",
                domain="Sécurité & secrets",
                severity=Severity.HIGH,
                confidence=Confidence.HIGH,
                status=FindingStatus.NON_COMPLIANT,
                related_requirements=["STD-019"],
                info_level=InfoLevel.FACT,
                observation="Header manquant.",
                proofs=[FindingProof(path="src/Main.java", start_line=1, end_line=1, excerpt="public class Main {}")],
                impact="Surface exposée.",
                recommendation="Durcir la configuration.",
                priority=Priority.P1,
                acceptance_criteria="Header actif.",
            )
        )

    matrix = [
        ComplianceEntry(
            req_id="STD-001",
            domain="Modularité & couplage",
            requirement="Aucune dépendance circulaire",
            status=std001_status,
            severity=Severity.HIGH,
            confidence=Confidence.HIGH,
            justification="Évaluation STD-001.",
            finding_ids=["F-002"] if std001_status != ComplianceStatus.COMPLIANT else [],
            tags=["architecture", "modularity"],
            gate="recommended",
        ),
        ComplianceEntry(
            req_id="STD-019",
            domain="Sécurité & secrets",
            requirement="Aucun secret en dur",
            status=std019_status,
            severity=Severity.CRITICAL,
            confidence=Confidence.HIGH,
            justification="Évaluation STD-019.",
            finding_ids=["F-001"] if std019_status != ComplianceStatus.COMPLIANT else [],
            tags=["security", "cat"],
            gate="blocking_cat",
        ),
    ]
    comp = compute_maturity(matrix, findings)
    return AuditResults(
        audit_id=audit_id,
        metadata=AuditMetadata(
            project="UX Demo",
            project_slug="ux-demo",
            repository=str(repo),
            audit_date=date(2026, 12, 7),
            referential="Référentiel test",
            referential_version="1.3",
        ),
        summary={
            "overall_maturity": comp.overall_maturity,
            "compliance_stats": comp.compliance_stats,
            "findings_by_severity": comp.findings_by_severity,
            "not_verifiable_rate": comp.not_verifiable_rate,
            "strengths": ["Pipeline structuré."],
        },
        inventory=InventorySection(languages=[{"name": "Java", "files": 1}]),
        compliance_matrix=matrix,
        findings=findings,
        risks=[
            RiskItem(
                risk_id="R-001",
                description="Risque sécurité critique.",
                likelihood=Severity.HIGH,
                impact=Severity.CRITICAL,
                level=Severity.CRITICAL,
                related_findings=["F-001"],
            )
        ],
        remediation_plan=[
            RemediationAction(
                action_id="ACT-001",
                priority=Priority.P0,
                title="Retirer le secret en dur & basculer sur Vault",
                related_findings=["F-001"],
                effort_estimate=EffortEstimate(min_days=0.5, max_days=1.0),
                acceptance_criteria="Aucun secret détecté.",
                is_quick_win=True,
            ),
            RemediationAction(
                action_id="ACT-002",
                priority=Priority.P2,
                title="Refactoring longue échéance",
                related_findings=[],
                effort_estimate=EffortEstimate(min_days=3.0, max_days=5.0),
                acceptance_criteria="Modules découpés.",
                is_quick_win=False,
            ),
        ],
    )


def test_html_dashboard_ux_controls_review_export_and_baseline_diff(tmp_path: Path) -> None:
    repo = tmp_path / "ux-repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "Main.java").write_text("public class Main {}\n", encoding="utf-8")

    out = tmp_path / "out"
    out.mkdir()
    baseline = _make_sample_results(
        repo,
        audit_id="AUD-BASE",
        std001_status=ComplianceStatus.NON_COMPLIANT,
        std019_status=ComplianceStatus.NON_COMPLIANT,
        include_extra_finding=False,
    )
    current = _make_sample_results(
        repo,
        audit_id="AUD-CURR",
        std001_status=ComplianceStatus.COMPLIANT,
        std019_status=ComplianceStatus.NON_COMPLIANT,
        include_extra_finding=True,
    )
    base_path = out / "baseline.json"
    curr_path = out / "audit-results.json"
    base_path.write_text(json.dumps(baseline.model_dump(mode="json"), indent=2), encoding="utf-8")
    curr_path.write_text(json.dumps(current.model_dump(mode="json"), indent=2), encoding="utf-8")

    gen = generate_report(
        audit_results_path=curr_path,
        output_dir=out,
        source_path=repo,
        formats=["html"],
        baseline_results_path=base_path,
    )
    html_text = Path(gen["generated_files"]["html"]).read_text(encoding="utf-8")

    # Contrôles UI/UX attendus
    for marker in (
        'id="btnViewMode"',
        'id="btnDarkMode"',
        'id="btnExportReviewYaml"',
        'class="sidebar-nav"',
        'id="matrixCount"',
        'id="btnResetMatrixFilters"',
        'id="btnExportMatrixCsv"',
        'id="reviewerName"',
        'id="findingsCount"',
        'id="btnResetFindingFilters"',
        'id="remediationCount"',
        'id="btnExportRemediationCsv"',
        'class="btn-copy"',
        "window.__MYARCHITEC_AUDIT_META__",
        "exportReviewYaml",
        "exportTableCsv",
    ):
        assert marker in html_text

    # Diff baseline + strict offline
    assert 'id="baselineDiffBanner"' in html_text
    assert "AMÉLIORÉ" in html_text
    assert "NOUVEAU" in html_text
    assert "pts</span>" in html_text
    assert "https://cdn" not in html_text
    assert "<script src=" not in html_text


def test_export_remediation_issues_and_cli_commands(tmp_path: Path, monkeypatch, capsys) -> None:
    repo = tmp_path / "cli-repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "Main.java").write_text("public class Main {}\n", encoding="utf-8")
    (repo / "package.json").write_text('{"dependencies": {"react": "^18.0.0"}}\n', encoding="utf-8")

    out = tmp_path / "out"
    out.mkdir()
    res_obj = _make_sample_results(
        repo,
        audit_id="AUD-EXP",
        std001_status=ComplianceStatus.COMPLIANT,
        std019_status=ComplianceStatus.NON_COMPLIANT,
        include_extra_finding=False,
    )
    res_path = out / "audit-results.json"
    res_path.write_text(json.dumps(res_obj.model_dump(mode="json"), indent=2), encoding="utf-8")

    # 1. Export Jira CSV (P0 + Quick Wins uniquement)
    jira_res = export_remediation_issues(
        res_path,
        fmt="jira-csv",
        priorities=["P0"],
        quick_wins_only=True,
    )
    assert jira_res["exported_count"] == 1
    with Path(jira_res["output_path"]).open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 1
    assert rows[0]["Priority"] == "Highest"
    assert "ACT-001" in rows[0]["Summary"]
    assert "src/Main.java" in rows[0]["Description"]

    # 2. Export GitHub Markdown
    md_res = export_remediation_issues(res_path, fmt="github-md")
    md_text = Path(md_res["output_path"]).read_text(encoding="utf-8")
    assert "## [ACT-001]" in md_text
    assert "- [ ] Aucun secret détecté." in md_text

    # 3. CLI `myarchitec packs list` et `packs recommend`
    assert cli_main(["packs", "--json"]) == 0
    packs_out = json.loads(capsys.readouterr().out)
    assert len(packs_out["packs"]) == 10
    assert packs_out["total_requirements"] == 60

    assert cli_main(["packs", "recommend", str(repo), "--json"]) == 0
    rec_out = json.loads(capsys.readouterr().out)
    assert "frontend-rgaa" in rec_out["recommended_packs"]

    # 4. CLI `myarchitec export-issues`
    custom_csv = out / "actions-p0.csv"
    assert cli_main(
        [
            "export-issues",
            str(res_path),
            "--format",
            "csv",
            "--priority",
            "P0",
            "--out",
            str(custom_csv),
            "--json",
        ]
    ) == 0
    cli_exp = json.loads(capsys.readouterr().out)
    assert cli_exp["exported_count"] == 1
    assert custom_csv.is_file()

    # 5. CLI `--open` sur `dossier`
    opened: list[str] = []
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url) or True)
    assert cli_main(["dossier", str(out), "--open", "--json"]) == 0
    capsys.readouterr()
    assert len(opened) == 1
    assert opened[0].endswith("audit-dashboard.html")


def test_html_dashboard_next_steps_when_score_not_significant(tmp_path: Path) -> None:
    repo = tmp_path / "ns-repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "Main.java").write_text("public class Main {}\n", encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()

    results = _make_sample_results(
        repo,
        audit_id="AUD-NS",
        std001_status=ComplianceStatus.COMPLIANT,
        std019_status=ComplianceStatus.NON_COMPLIANT,
        include_extra_finding=False,
    )
    # Pré-évaluation : constat AUTO préfixé et exigences bloquantes CAT non vérifiables.
    results.findings[0].title = "[Indice automatique] Secret potentiel détecté"
    results.findings[0].origin = "deterministic"
    for i in range(2, 8):
        results.compliance_matrix.append(
            ComplianceEntry(
                req_id=f"STD-10{i}",
                domain="Données & transactions",
                requirement=f"Exigence à instruire {i}",
                status=ComplianceStatus.NOT_VERIFIABLE,
                severity=Severity.HIGH,
                confidence=Confidence.LOW,
                justification="Preuve manquante.",
                gate="blocking_cat" if i % 2 else "recommended",
            )
        )
    results.metadata.commit = "1a87d2987d2cb7bd4247859db286b068cad1c40c"
    comp = compute_maturity(results.compliance_matrix, results.findings)
    results.summary.compliance_stats = comp.compliance_stats
    results.summary.not_verifiable_rate = comp.not_verifiable_rate
    results.summary.overall_maturity = comp.overall_maturity
    results.remediation_plan = []

    path = out / "audit-results.json"
    path.write_text(json.dumps(results.model_dump(mode="json"), indent=2), encoding="utf-8")
    gen = generate_report(audit_results_path=path, output_dir=out, source_path=repo, formats=["html"])
    html_text = Path(gen["generated_files"]["html"]).read_text(encoding="utf-8")

    assert 'id="sec-next"' in html_text
    assert 'id="coverageCard"' in html_text
    assert "6 à instruire" in html_text
    assert "focusMatrix('nv-cat')" in html_text
    assert "constat(s) AUTO à confirmer" in html_text
    # Jauge masquée tant que le score n'est pas significatif.
    assert 'alt="Indice de maturité"' not in html_text
    # Préfixe technique remplacé par le badge AUTO.
    assert "— Secret potentiel détecté" in html_text
    assert "[Indice automatique]" not in html_text
    # En-tête : SHA court, valeur complète conservée au survol.
    assert ">1a87d29<" in html_text
    # État vide explicatif du plan de remédiation.
    assert 'id="remediationEmpty"' in html_text
    # Régression : `\r?\n` non échappé côté Python cassait tout le script du portail (SyntaxError JS).
    assert ".replace(/\\r?\\n/g, ' ')" in html_text
    _assert_inline_scripts_parse(html_text, tmp_path)


def _assert_inline_scripts_parse(html_text: str, tmp_path: Path) -> None:
    """Vérifie la syntaxe des scripts inline avec `node --check` (ignoré si Node.js est absent)."""
    import re
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        return
    scripts = re.findall(r"<script>(.*?)</script>", html_text, flags=re.DOTALL)
    assert scripts
    js_file = tmp_path / "dashboard-inline.js"
    js_file.write_text("\n;\n".join(scripts), encoding="utf-8")
    proc = subprocess.run([node, "--check", str(js_file)], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr


def test_html_dashboard_compact_matrix_drawer_and_interactive_charts(tmp_path: Path) -> None:
    repo = tmp_path / "drawer-repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "Main.java").write_text("public class Main {}\n", encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    results = _make_sample_results(
        repo,
        audit_id="AUD-DRAWER",
        std001_status=ComplianceStatus.COMPLIANT,
        std019_status=ComplianceStatus.NON_COMPLIANT,
        include_extra_finding=False,
    )
    path = out / "audit-results.json"
    path.write_text(json.dumps(results.model_dump(mode="json"), indent=2), encoding="utf-8")
    gen = generate_report(audit_results_path=path, output_dir=out, source_path=repo, formats=["html"])
    html_text = Path(gen["generated_files"]["html"]).read_text(encoding="utf-8")

    # Matrice compacte : détail, justification et revue dans le panneau latéral.
    assert 'id="reqDrawer"' in html_text
    assert 'id="matrixChips"' in html_text
    assert "setMatrixChip('nv')" in html_text
    assert html_text.count('class="req-detail"') == 2
    assert '<td class="col-just">Évaluation STD-019.</td>' in html_text
    # Les contrôles de revue restent uniques et retrouvés par identifiant (export YAML).
    assert html_text.count('data-target-type="requirement" data-target-id="STD-019"') == 3  # statut, note, fin de dérogation
    assert "document.querySelector('.review-select[data-target-type=\"requirement\"][data-target-id=\"' + rid" in html_text
    # Graphiques HTML interactifs (libellés lisibles, clic = filtre).
    assert 'id="chartComplianceByDomain"' in html_text
    assert 'data-domain="Sécurité &amp; secrets" onclick="filterByDomain(this.dataset.domain)"' in html_text
    assert 'id="chartFindingsSeverity"' in html_text
    assert "filterBySeverity('critical')" in html_text
    _assert_inline_scripts_parse(html_text, tmp_path)
