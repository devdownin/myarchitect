"""Tests des 4 axes entreprise : VAP/DAT, RGPD, Supervision batch & Legacy, Obsolescence."""

from __future__ import annotations

import asyncio
from datetime import date
import json
from pathlib import Path

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls

from myarchitec.cli import main as cli_main
from myarchitec.repo_mcp.context_signals import analyze_context_signals
from myarchitec.repo_mcp.eol import evaluate_eol_status
from myarchitec.repo_mcp.heuristics import run_heuristics_scan
from myarchitec.repo_mcp.inventory import collect_repository_inventory
from myarchitec.repo_mcp.server import create_server as create_repo_server
from myarchitec.repo_mcp.vap_dat import analyze_vap_dat_documents
from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
from myarchitec.report_mcp.requirements import load_requirements_catalog
from myarchitec.unified_mcp.server import create_unified_server


def _append_sdt_checkbox_cell(cell, yes_checked: bool | None, no_checked: bool | None) -> None:
    """Construit une cellule Word avec contrôles `w14:checkbox` Oui / Non authentiques."""
    para = cell.paragraphs[0]
    para.text = ""
    p_el = para._p

    def _add_run(txt: str) -> None:
        r = parse_xml(f'<w:r {nsdecls("w")}><w:t xml:space="preserve">{txt}</w:t></w:r>')
        p_el.append(r)

    def _add_cb(checked: bool) -> None:
        val = "1" if checked else "0"
        glyph = "☒" if checked else "☐"
        sdt = parse_xml(
            f'<w:sdt {nsdecls("w", "w14")}>'
            f'<w:sdtPr><w14:checkbox><w14:checked w14:val="{val}"/></w14:checkbox></w:sdtPr>'
            f'<w:sdtContent><w:r><w:t>{glyph}</w:t></w:r></w:sdtContent>'
            f'</w:sdt>'
        )
        p_el.append(sdt)

    _add_run("Oui ")
    _add_cb(bool(yes_checked))
    _add_run(" Non ")
    _add_cb(bool(no_checked))


def _create_sample_vap_docx(path: Path) -> Path:
    doc = Document()
    doc.add_heading("Volet Architecture Projet — Gestion des échanges SET", level=1)
    doc.add_paragraph("Responsable Applicatif : xx vv | Etat : BROUILLON | [P. NOM] [JJ/MM/AAAA]")
    doc.add_paragraph(
        "Projet demandé par le Conseil Départemental : tout décalage engendre un risque contractuel."
    )
    doc.add_paragraph(
        "Objectif : calculer et échanger une valorisation mensuelle par émetteur."
    )

    tbl = doc.add_table(rows=0, cols=2)
    rows_spec = [
        ("Gestion de sources via GitLab", True, False),
        ("Mise en œuvre de tests unitaires", True, False),
        ("La solution génère-t-elle des logs structurés", False, True),
        ("La solution génère-t-elle des logs non structurés", True, False),
        ("La solution d'APM est-elle envisagée pour de la supervision", False, False),
        ("La solution va-t-elle mettre en œuvre une supervision de ses processus", False, True),
        ("Solution en Haute Disponibilité", False, True),
        ("Mode normal / secours (PRA)", False, True),
        ("La solution est-elle sensible RGPD", False, False),
        ("Chiffrement des données", False, True),
        ("La solution est-elle Multi Tenant", False, True),
        ("Si oui, s'agit-il de locataires externes", True, False),
        ("Si oui, la solution permet-elle d'extraire les données d'un locataire", True, False),
        ("Si oui, une extraction des données pour réversibilité est-elle prévue", False, True),
        ("La solution sécurise-t-elle ses flux d'entrée/sortie", False, False),
    ]
    for label, yes_val, no_val in rows_spec:
        row = tbl.add_row()
        row.cells[0].text = label
        _append_sdt_checkbox_cell(row.cells[1], yes_val, no_val)

    r_ph = tbl.add_row()
    r_ph.cells[0].text = "Si oui, périmètre des tests de performance"
    r_ph.cells[1].text = "A compléter"

    flux_tbl = doc.add_table(rows=2, cols=3)
    flux_tbl.rows[0].cells[0].text = "Flux 4 : Envoi valorisation"
    flux_tbl.rows[0].cells[1].text = "Fichier / Gateway"
    flux_tbl.rows[0].cells[2].text = "1 fois par quinzaine"
    flux_tbl.rows[1].cells[0].text = "Flux 6 : Infocentre"
    flux_tbl.rows[1].cells[1].text = "Datastage ?"
    flux_tbl.rows[1].cells[2].text = "1 fois par jour"

    doc.add_paragraph("Front : Echanges SET Angular | TEE : Oracle Forms")
    doc.add_paragraph("Back : Java, Oracle Forms")

    doc.save(str(path))
    return path


def _create_enterprise_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "enterprise-set"
    src_java = repo / "src" / "main" / "java" / "com" / "acme" / "set"
    src_res = repo / "src" / "main" / "resources"
    front = repo / "frontend"
    forms = repo / "legacy"
    src_java.mkdir(parents=True)
    src_res.mkdir(parents=True)
    front.mkdir(parents=True)
    forms.mkdir(parents=True)

    (repo / "pom.xml").write_text(
        """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>com.acme</groupId>
  <artifactId>set-exchanges</artifactId>
  <version>1.0.0-SNAPSHOT</version>
  <properties><java.version>1.8</java.version></properties>
  <dependencies>
    <dependency>
      <groupId>org.springframework.boot</groupId>
      <artifactId>spring-boot-starter-batch</artifactId>
      <version>2.7.18</version>
    </dependency>
    <dependency>
      <groupId>com.acme</groupId>
      <artifactId>set-commons</artifactId>
      <version>0.9.0-SNAPSHOT</version>
    </dependency>
  </dependencies>
</project>
""",
        encoding="utf-8",
    )

    (front / "package.json").write_text(
        json.dumps(
            {
                "name": "set-ihm",
                "engines": {"node": ">=18.0.0"},
                "dependencies": {"@angular/core": "^15.2.0"},
            }
        ),
        encoding="utf-8",
    )

    (src_java / "TransactionBatchJob.java").write_text(
        """package com.acme.set;
import org.springframework.batch.core.configuration.annotation.EnableBatchProcessing;
import org.springframework.batch.core.job.builder.JobBuilder;

@EnableBatchProcessing
public class TransactionBatchJob {
    public void process(String immatriculation, String email) {
        logger.info("Traitement immatriculation=" + immatriculation + " email=" + email);
        var client = new FTPClient();
        var writer = new FileWriter("export-badge.csv");
        writer.write(immatriculation);
    }
}
""",
        encoding="utf-8",
    )

    (src_res / "application.yml").write_text(
        "spring:\n  datasource:\n    url: jdbc:oracle:thin:@db:1521:ORCL\n    ssl: false\n",
        encoding="utf-8",
    )
    (forms / "tee_screen.fmb").write_text("FORM_BINARY_PLACEHOLDER", encoding="utf-8")
    (forms / "infocentre_job.dsx").write_text("DATASTAGE_EXPORT", encoding="utf-8")
    return repo


def test_standard_referential_v12_has_35_requirements_and_new_axes() -> None:
    cat = load_requirements_catalog()
    assert cat["count"] == 35
    reqs = {r["id"]: r for r in cat["catalog"]["requirements"]}
    assert reqs["STD-028"]["domain"] == "Conformité croisée VAP / DAT"
    assert reqs["STD-030"]["domain"] == "Conformité RGPD"
    assert reqs["STD-032"]["domain"] == "Supervision d'exploitation batch & Risque legacy"
    assert reqs["STD-034"]["domain"] == "Obsolescence & dette technologique"
    assert reqs["STD-028"]["severity"] == "high"
    assert reqs["STD-029"]["severity"] == "medium"
    assert reqs["STD-030"]["automatable"] is True


def test_heuristics_and_inventory_eol_for_new_axes(tmp_path: Path) -> None:
    repo = _create_enterprise_repo(tmp_path)

    heur = run_heuristics_scan(repo)
    triggered = {h["rule_id"] for h in heur["heuristics"]}
    assert {"RGPD-001", "RGPD-002", "RGPD-003", "BATCH-001", "BATCH-002", "OBS-001"} <= triggered
    assert "STD-030" in heur["by_requirement"]
    assert "STD-032" in heur["by_requirement"]
    assert "STD-034" in heur["by_requirement"]

    inv = collect_repository_inventory(repo)
    assert len(inv["modules"]["node"]) == 1
    assert any(c["technology"] == "Oracle Forms" for c in inv["legacy_components"])
    assert any(c["technology"] == "IBM DataStage" for c in inv["legacy_components"])

    eol = evaluate_eol_status(inv, reference_date=date(2026, 12, 6))
    statuses = {(it["technology"], it["version"]): it["status"] for it in eol["items"]}
    assert statuses[("Java", "1.8")] == "eol"
    assert statuses[("Angular", "^15.2.0")] == "eol"
    assert statuses[("Node.js", ">=18.0.0")] == "eol"
    assert eol["counts"]["legacy_risk"] >= 2


def test_vap_dat_analyzer_cross_check_context_signals_bootstrap_and_mcp(tmp_path: Path) -> None:
    repo = _create_enterprise_repo(tmp_path)
    vap_docx = _create_sample_vap_docx(tmp_path / "VAP-PontDeRe.docx")

    vap_res = analyze_vap_dat_documents(repo, arch_doc_paths=[vap_docx])
    assert vap_res["summary"]["documents_count"] == 1
    rule_ids = {issue["rule_id"] for issue in vap_res["issues"]}
    assert {"VAP-001", "VAP-002", "VAP-003", "VAP-004", "VAP-005", "VAP-006", "VAP-007"} <= rule_ids

    flags = vap_res["documents"][0]["flags"]
    assert flags["multi_tenant"] is False
    assert flags["external_tenants"] is True
    assert flags["tenant_extraction"] is True
    assert flags["pra"] is False
    assert flags["rgpd_sensitive"] is None

    ctx = analyze_context_signals(repo, arch_doc_paths=[vap_docx])
    assert ctx["summary"]["vap_dat_docs_count"] == 1
    assert ctx["summary"]["rgpd_issues_count"] >= 1
    assert ctx["summary"]["batch_legacy_issues_count"] >= 2

    out = tmp_path / "audit-out"
    boot = bootstrap_audit_workspace(
        source_path=repo,
        output_dir=out,
        arch_doc_paths=[vap_docx],
    )
    assert boot["overview"]["requirements_count"] == 35
    assert boot["overview"]["vap_dat_docs_count"] == 1
    assert boot["overview"]["vap_dat_issues_count"] >= 7
    assert boot["overview"]["legacy_components_count"] >= 2

    # MCP repo_mcp & unified_mcp
    repo_srv = create_repo_server()
    mcp_vap = asyncio.run(
        repo_srv.call_tool(
            "analyze_vap_dat",
            {"source_path": str(repo), "arch_doc_paths": [str(vap_docx)]},
        )
    )
    assert mcp_vap.is_error is False
    assert mcp_vap.structured_content["summary"]["documents_count"] == 1

    uni_srv = create_unified_server(profile="read-only")
    uni_info = asyncio.run(uni_srv.call_tool("server_info", {}))
    assert "analyze_vap_dat" in uni_info.structured_content["implemented_tools"]

    # CLI pre-audit --arch-doc
    cli_out = tmp_path / "cli-out"
    rc = cli_main(["pre-audit", str(repo), "--out", str(cli_out), "--arch-doc", str(vap_docx), "--json"])
    assert rc == 0
    bundle = json.loads((cli_out / "work" / "discovery-bundle.json").read_text(encoding="utf-8"))
    assert bundle["vap_dat"]["summary"]["documents_count"] == 1
