"""Tests de la synthèse exécutive Word (`--audience executive`) et du portail Web local Studio (`myarchitec ui`)."""

from __future__ import annotations

import asyncio
from datetime import date
import json
from pathlib import Path
import socket
import threading
import time
import urllib.error
import urllib.request

from docx import Document
from docx.oxml.ns import qn
import uvicorn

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
from myarchitec.report_mcp.dossier import build_project_dossier
from myarchitec.report_mcp.report_generator import generate_report
from myarchitec.report_mcp.server import create_server as create_report_server
from myarchitec.report_mcp.studio_gallery import render_reports_gallery_html, scan_reports_gallery
from myarchitec.web_ui import create_studio_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start_studio_server(app: object) -> tuple[uvicorn.Server, threading.Thread, int]:
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(50):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as resp:
                if resp.status == 200:
                    return server, thread, port
        except (urllib.error.URLError, OSError):
            time.sleep(0.1)
    server.should_exit = True
    thread.join(timeout=5)
    raise RuntimeError("Le serveur Argos Architect Studio de test n'a pas démarré.")


def _http_json(url: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
    raw = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(url, data=raw, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _make_exec_fixture(tmp_path: Path, *, audit_id: str = "AUD-EXEC-1", compliant: bool = False) -> tuple[Path, Path, Path]:
    repo = tmp_path / "exec-repo"
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "package.json").write_text('{"dependencies": {"react": "^18.2.0"}}\n', encoding="utf-8")
    (repo / "src" / "Main.java").write_text("public class Main {}\n", encoding="utf-8")

    out = tmp_path / "reports" / "demo-proj"
    out.mkdir(parents=True, exist_ok=True)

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
    findings = [] if compliant else [f1]
    matrix = [
        ComplianceEntry(
            req_id="STD-019",
            domain="Sécurité & secrets",
            requirement="Aucun secret en dur",
            status=ComplianceStatus.COMPLIANT if compliant else ComplianceStatus.NON_COMPLIANT,
            severity=Severity.CRITICAL,
            confidence=Confidence.HIGH,
            justification="Conforme." if compliant else "Constat F-001 ouvert.",
            finding_ids=[] if compliant else ["F-001"],
            tags=["security", "cat"],
            gate="blocking_cat",
        )
    ]
    comp = compute_maturity(matrix, findings)
    results = AuditResults(
        audit_id=audit_id,
        metadata=AuditMetadata(
            project="Demo Exec",
            project_slug="demo-exec",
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
            "strengths": ["Pipeline CI propre."],
        },
        inventory=InventorySection(languages=[{"name": "Java", "files": 1}]),
        compliance_matrix=matrix,
        findings=findings,
        risks=[
            RiskItem(
                risk_id="R-001",
                description="Exposition des secrets en production.",
                likelihood=Severity.HIGH,
                impact=Severity.CRITICAL,
                level=Severity.CRITICAL,
                related_findings=[] if compliant else ["F-001"],
            )
        ],
        remediation_plan=[
            RemediationAction(
                action_id="ACT-001",
                priority=Priority.P0,
                title="Basculer vers Vault",
                related_findings=[] if compliant else ["F-001"],
                effort_estimate=EffortEstimate(min_days=0.5, max_days=1.0),
                acceptance_criteria="Zéro secret détecté.",
                is_quick_win=True,
            )
        ],
    )
    res_path = out / "audit-results.json"
    res_path.write_text(json.dumps(results.model_dump(mode="json"), indent=2), encoding="utf-8")
    return repo, out, res_path


def test_executive_docx_mode_dossier_and_mcp(tmp_path: Path) -> None:
    repo, out, res_path = _make_exec_fixture(tmp_path)

    exec_gen = generate_report(
        audit_results_path=res_path,
        output_dir=out,
        source_path=repo,
        formats=("docx", "html"),
        audience="executive",
    )
    assert exec_gen["qa_valid"] is True
    assert exec_gen["checks"]["docx"]["audience"] == "executive"
    assert exec_gen["checks"]["docx"]["heading1_count"] == 4
    assert exec_gen["checks"]["docx"]["total_sections"] == 5

    exec_docx = Path(exec_gen["generated_files"]["docx"])
    assert exec_docx.name.startswith("audit-executive-demo-exec-")
    assert exec_docx.is_file()

    doc = Document(str(exec_docx))
    full_text = "\n".join(p.text for p in doc.paragraphs)
    assert "Synthèse exécutive" in full_text
    assert "NO-GO CAT" in full_text
    assert "updateFields" in doc.settings.element.xml
    toc_links = [
        "".join(hl.itertext())
        for hl in doc._element.body.findall(f".//{qn('w:hyperlink')}")
        if (hl.get(qn("w:anchor")) or "").startswith("_Toc")
    ]
    assert len(toc_links) >= 4
    assert any("1. Synthèse exécutive" in t for t in toc_links)

    # Dossier + MCP tool `generate_audit_report(audience="executive")`
    dos = build_project_dossier(output_dir=out, audience="executive")
    assert Path(dos["audit"]["generated_files"]["docx"]).name.startswith("audit-executive-")

    srv = create_report_server(allow_exec=False)
    mcp_res = asyncio.run(
        srv.call_tool(
            "generate_audit_report",
            {
                "audit_results_path": str(res_path),
                "output_dir": str(out),
                "source_path": str(repo),
                "formats": ["docx"],
                "audience": "executive",
            },
        )
    )
    mcp_payload = (
        mcp_res.structuredContent
        if getattr(mcp_res, "structuredContent", None)
        else json.loads(mcp_res.content[0].text)
    )
    assert mcp_payload["checks"]["docx"]["audience"] == "executive"


def test_studio_gallery_api_wizard_jobs_compare_and_path_security(tmp_path: Path) -> None:
    repo, out, res_path = _make_exec_fixture(tmp_path, audit_id="AUD-CURR", compliant=False)
    generate_report(
        audit_results_path=res_path,
        output_dir=out,
        source_path=repo,
        formats=("docx", "html"),
        audience="full",
    )
    # Ajouter une baseline dans un deuxième sous-dossier pour tester /api/compare
    base_dir = tmp_path / "reports" / "demo-base"
    base_dir.mkdir(parents=True, exist_ok=True)
    _, _, base_src = _make_exec_fixture(tmp_path / "b", audit_id="AUD-BASE", compliant=True)
    base_res_path = base_dir / "audit-results.json"
    base_res_path.write_text(base_src.read_text(encoding="utf-8"), encoding="utf-8")

    reports_root = tmp_path / "reports"
    gallery = scan_reports_gallery(reports_root)
    assert len(gallery) == 2
    assert any(p["cat_verdict"] == "NO-GO CAT" for p in gallery)
    gallery_html = render_reports_gallery_html(reports_root)
    assert "Demo Exec" in gallery_html
    assert "NO-GO CAT" in gallery_html

    app = create_studio_app(reports_dir=reports_root, allow_exec=False)
    server, thread, port = _start_studio_server(app)
    base_url = f"http://127.0.0.1:{port}"
    try:
        # 1. Page Studio HTML offline
        with urllib.request.urlopen(f"{base_url}/", timeout=5) as resp:
            assert resp.status == 200
            html_body = resp.read().decode("utf-8")
        assert "Argos Architect Studio" in html_body
        assert 'id="panelWizard"' in html_body
        assert 'id="panelGallery"' in html_body
        for expected_ui in (
            'id="btnDarkMode"',
            "myarchitec-dark-mode",
            'id="studioModeBadge"',
            'id="portfolioKpi"',
            'id="galSearch"',
            'id="rvSearch"',
            'id="btnRvUndo"',
            'id="btnRvExportYaml"',
            'id="jobsHistoryWrap"',
            'id="intClientTabs"',
            'id="intTargetDir"',
            'id="tabDat"',
            'id="panelDat"',
            'id="cmdPalette"',
            'id="datMappingsTable"',
            'id="datCmpBase"',
            'id="rvModeDat"',
            'id="wizStepper"',
        ):
            assert expected_ui in html_body
        assert "https://cdn" not in html_body
        assert "<script src=" not in html_body

        # 2. Health, Packs & Projects
        st_h, health = _http_json(f"{base_url}/api/health")
        assert st_h == 200 and health["status"] == "ok"

        st_p, packs = _http_json(f"{base_url}/api/packs")
        assert st_p == 200 and len(packs["packs"]) == 10 and packs["total_requirements"] == 60

        st_pr, projects = _http_json(f"{base_url}/api/projects")
        assert st_pr == 200 and len(projects["projects"]) == 2
        assert all("review_open_count" in p for p in projects["projects"])

        # 3. Recommandation auto des packs
        st_rec, rec = _http_json(
            f"{base_url}/api/packs/recommend",
            method="POST",
            body={"source_path": str(repo)},
        )
        assert st_rec == 200 and "frontend-rgaa" in rec["recommended_packs"]

        # 4. Comparaison d'audits + blocage path traversal
        st_cmp, cmp_data = _http_json(
            f"{base_url}/api/compare",
            method="POST",
            body={
                "baseline_rel_path": "demo-base/audit-results.json",
                "current_rel_path": "demo-proj/audit-results.json",
            },
        )
        assert st_cmp == 200 and cmp_data["maturity_delta"]["score_delta"] <= 0

        st_esc, _ = _http_json(
            f"{base_url}/api/compare",
            method="POST",
            body={
                "baseline_rel_path": "../secret.json",
                "current_rel_path": "demo-proj/audit-results.json",
            },
        )
        assert st_esc == 403

        # 5. Export Jira CSV + téléchargement via /reports/ + blocage ../
        st_exp, exp_data = _http_json(
            f"{base_url}/api/export-issues",
            method="POST",
            body={"results_rel_path": "demo-proj/audit-results.json", "format": "jira-csv"},
        )
        assert st_exp == 200 and exp_data["exported_count"] == 1
        with urllib.request.urlopen(f"{base_url}{exp_data['download_url']}", timeout=5) as dl:
            assert dl.status == 200
            assert "ACT-001" in dl.read().decode("utf-8-sig")

        # Test path traversal sur /reports/ (%2e%2e pour éviter la normalisation client)
        import http.client

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/reports/%2e%2e/secret.txt")
        resp_esc = conn.getresponse()
        resp_esc.read()
        conn.close()
        assert resp_esc.status == 403

        # 6. Job pre-audit via POST /api/jobs et rejet output_subdir hors périmètre
        st_bad_job, _ = _http_json(
            f"{base_url}/api/jobs",
            method="POST",
            body={"mode": "pre-audit", "source_path": str(repo), "output_subdir": "../escape"},
        )
        assert st_bad_job == 403

        st_job, job_start = _http_json(
            f"{base_url}/api/jobs",
            method="POST",
            body={
                "mode": "pre-audit",
                "source_path": str(repo),
                "output_subdir": "wizard-run",
                "profiles": ["auto"],
                "audience": "executive",
            },
        )
        assert st_job == 202
        job_id = job_start["job_id"]
        final_job: dict = {}
        for _ in range(120):
            _, final_job = _http_json(f"{base_url}/api/jobs/{job_id}")
            if final_job.get("status") != "running":
                break
            time.sleep(0.25)
        assert final_job.get("status") == "done", final_job
        labels = {a["label"] for a in final_job.get("artifact_urls", [])}
        assert "Ouvrir Portail HTML" in labels
        assert "Synthèse CODIR (.docx)" in labels

        # 7. Jobs persistés sur disque (reprise après rechargement / redémarrage)
        jobs_file = reports_root / ".myarchitec-studio" / "jobs.json"
        assert jobs_file.is_file()
        assert any(j["job_id"] == job_id for j in json.loads(jobs_file.read_text(encoding="utf-8")))
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_studio_review_queue_decisions_and_job_restore(tmp_path: Path) -> None:
    _, _, res_path = _make_exec_fixture(tmp_path, audit_id="AUD-RQ", compliant=False)
    data = json.loads(res_path.read_text(encoding="utf-8"))
    data["compliance_matrix"].append(
        {
            "req_id": "STD-099",
            "domain": "Données & transactions",
            "requirement": "Migrations de schéma versionnées",
            "status": "not_verifiable",
            "severity": "high",
            "confidence": "low",
            "justification": "Aucun outil de migration détecté.",
            "gate": "blocking_cat",
        }
    )
    data["findings"][0]["origin"] = "deterministic"
    data["findings"][0]["title"] = "[Indice automatique] " + data["findings"][0]["title"]
    res_path.write_text(json.dumps(data), encoding="utf-8")
    from myarchitec.report_mcp.state import _load_audit_results, _save_with_recalculated_summary

    target, loaded = _load_audit_results(res_path)
    _save_with_recalculated_summary(target, loaded)

    reports_root = tmp_path / "reports"
    # Un job resté « running » lors d'un arrêt du Studio est restauré comme interrompu.
    jobs_dir = reports_root / ".myarchitec-studio"
    jobs_dir.mkdir(parents=True)
    (jobs_dir / "jobs.json").write_text(
        json.dumps([{"job_id": "JOB-old", "status": "running", "logs": [], "artifact_urls": []}]),
        encoding="utf-8",
    )
    app = create_studio_app(reports_dir=reports_root, allow_exec=False)
    server, thread, port = _start_studio_server(app)
    base_url = f"http://127.0.0.1:{port}"
    rel = "demo-proj/audit-results.json"
    try:
        _, old_job = _http_json(f"{base_url}/api/jobs/JOB-old")
        assert old_job["status"] == "interrupted"

        with urllib.request.urlopen(f"{base_url}/", timeout=5) as resp:
            body = resp.read().decode("utf-8")
        assert 'id="panelReview"' in body and 'role="tablist"' in body
        assert "alert(" not in body.split("<script>")[1]

        st_q, queue = _http_json(f"{base_url}/api/review/queue?results_rel_path={rel}")
        assert st_q == 200
        assert queue["items"][0]["id"] == "STD-099"  # CAT non vérifiable en tête de file
        finding_items = [it for it in queue["items"] if it["kind"] == "finding"]
        assert finding_items and not finding_items[0]["title"].startswith("[Indice automatique]")
        assert queue["summary"]["cat_not_verifiable"] == 1

        # Justification obligatoire, message lisible à plat.
        st_bad, bad = _http_json(
            f"{base_url}/api/review/decision",
            method="POST",
            body={"results_rel_path": rel, "kind": "requirement", "id": "STD-099", "decision": "compliant"},
        )
        assert st_bad == 400 and "justification" in bad["message"]

        st_ok, after = _http_json(
            f"{base_url}/api/review/decision",
            method="POST",
            body={
                "results_rel_path": rel,
                "kind": "requirement",
                "id": "STD-099",
                "decision": "compliant",
                "justification": "Flyway présent dans le module infra.",
                "confidence": "high",
                "reviewer": "Archi",
            },
        )
        assert st_ok == 200
        assert after["summary"]["cat_not_verifiable"] == 0
        assert next(it for it in after["items"] if it["id"] == "STD-099")["done"] is True

        st_dis, _ = _http_json(
            f"{base_url}/api/review/decision",
            method="POST",
            body={
                "results_rel_path": rel,
                "kind": "finding",
                "id": finding_items[0]["id"],
                "decision": "dismiss",
                "justification": "Valeur de démonstration.",
            },
        )
        assert st_dis == 200

        saved = json.loads(res_path.read_text(encoding="utf-8"))
        entry = next(c for c in saved["compliance_matrix"] if c["req_id"] == "STD-099")
        assert entry["status"] == "compliant" and entry["origin"] == "auditor"
        assert entry["human_review"]["status"] == "validated"
        assert saved["findings"][0]["human_review"]["status"] == "contested"

        st_yml, yml_data = _http_json(
            f"{base_url}/api/review/export-yaml",
            method="POST",
            body={"results_rel_path": rel},
        )
        assert st_yml == 200 and yml_data["download_url"].endswith("/human-review.yml")
        with urllib.request.urlopen(f"{base_url}{yml_data['download_url']}", timeout=5) as yresp:
            assert yresp.status == 200
            assert "STD-099" in yresp.read().decode("utf-8")

        st_u1, u1 = _http_json(
            f"{base_url}/api/review/undo",
            method="POST",
            body={"results_rel_path": rel},
        )
        assert st_u1 == 200 and u1["undo_available"] is True
        reverted_finding = json.loads(res_path.read_text(encoding="utf-8"))["findings"][0]
        assert reverted_finding.get("human_review", {}).get("status", "pending") == "pending"

        st_u2, u2 = _http_json(
            f"{base_url}/api/review/undo",
            method="POST",
            body={"results_rel_path": rel},
        )
        assert st_u2 == 200 and u2["undo_available"] is False
        reverted_req = next(
            c for c in json.loads(res_path.read_text(encoding="utf-8"))["compliance_matrix"] if c["req_id"] == "STD-099"
        )
        assert reverted_req["status"] == "not_verifiable"

        st_u3, _ = _http_json(
            f"{base_url}/api/review/undo",
            method="POST",
            body={"results_rel_path": rel},
        )
        assert st_u3 == 400

        st_esc, _ = _http_json(f"{base_url}/api/review/queue?results_rel_path=../secret.json")
        assert st_esc == 403
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_studio_integrations_apply_endpoint(tmp_path: Path) -> None:
    reports_root = tmp_path / "reports"
    reports_root.mkdir()
    proj_dir = tmp_path / "sample-repo"
    proj_dir.mkdir()
    app = create_studio_app(reports_dir=reports_root, allow_exec=False)
    server, thread, port = _start_studio_server(app)
    base_url = f"http://127.0.0.1:{port}"
    try:
        st_bad_cli, _ = _http_json(
            f"{base_url}/api/integrations/apply",
            method="POST",
            body={"client": "unknown", "scope": "project", "target_dir": str(proj_dir)},
        )
        assert st_bad_cli == 400

        st_bad_dir, _ = _http_json(
            f"{base_url}/api/integrations/apply",
            method="POST",
            body={"client": "gemini", "scope": "project", "target_dir": str(tmp_path / "missing")},
        )
        assert st_bad_dir == 400

        st_dry, dry_res = _http_json(
            f"{base_url}/api/integrations/apply",
            method="POST",
            body={
                "client": "gemini",
                "scope": "project",
                "target_dir": str(proj_dir),
                "write_instructions": True,
                "dry_run": True,
            },
        )
        assert st_dry == 200 and dry_res["dry_run"] is True
        assert not (proj_dir / ".gemini" / "settings.json").exists()

        st_ok, ok_res = _http_json(
            f"{base_url}/api/integrations/apply",
            method="POST",
            body={
                "client": "gemini",
                "scope": "project",
                "target_dir": str(proj_dir),
                "write_instructions": True,
                "dry_run": False,
            },
        )
        assert st_ok == 200 and ok_res["dry_run"] is False
        assert (proj_dir / ".gemini" / "settings.json").is_file()
        assert (proj_dir / "GEMINI.md").is_file()
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_studio_dat_mappings_compare_review_and_job(tmp_path: Path) -> None:
    from myarchitec.dat import generate_dat

    repo = tmp_path / "demo-dat-repo"
    (repo / "src").mkdir(parents=True)
    (repo / "docs" / "adr").mkdir(parents=True)
    (repo / "pom.xml").write_text("<project><artifactId>demo-dat</artifactId></project>\n", encoding="utf-8")
    (repo / "src" / "App.java").write_text("public class App {}\n", encoding="utf-8")
    (repo / "docs" / "adr" / "001-prop.md").write_text("# Proposition cache\nStatus: Proposed\n", encoding="utf-8")

    reports_root = tmp_path / "reports"
    dat1_dir = reports_root / "demo-dat-v1"
    dat2_dir = reports_root / "demo-dat-v2"
    generate_dat(repo, dat1_dir)
    generate_dat(repo, dat2_dir)

    gallery = scan_reports_gallery(reports_root)
    assert len(gallery) == 2
    assert all(p["kind"] == "dat" and p["dat_html_rel"] and p["dat_json_rel"] for p in gallery)

    app = create_studio_app(reports_dir=reports_root, allow_exec=False)
    server, thread, port = _start_studio_server(app)
    base_url = f"http://127.0.0.1:{port}"
    try:
        # 1. Mappings CRUD (propose -> list -> validate -> reject)
        st_p, res_p = _http_json(
            f"{base_url}/api/dat/mappings",
            method="POST",
            body={
                "action": "propose",
                "component_id": "demo-dat",
                "project_id": "Projects-9",
                "space_id": "Spaces-1",
                "actor": "alice",
            },
        )
        assert st_p == 200 and res_p["mapping"]["status"] == "PROPOSED"

        st_v, res_v = _http_json(
            f"{base_url}/api/dat/mappings",
            method="POST",
            body={"action": "validate", "component_id": "demo-dat", "project_id": "Projects-9", "actor": "bob"},
        )
        assert st_v == 200 and res_v["mapping"]["status"] == "VALIDATED"

        st_l, res_l = _http_json(f"{base_url}/api/dat/mappings")
        assert st_l == 200 and res_l["count"] == 1

        # 2. Comparaison DAT + blocage traversal 403
        st_c, res_c = _http_json(
            f"{base_url}/api/dat/compare",
            method="POST",
            body={
                "baseline_rel_path": "demo-dat-v1/dat-knowledge.json",
                "current_rel_path": "demo-dat-v2/dat-knowledge.json",
            },
        )
        assert st_c == 200 and "completeness_change" in res_c

        st_esc, _ = _http_json(
            f"{base_url}/api/dat/compare",
            method="POST",
            body={
                "baseline_rel_path": "../secret.json",
                "current_rel_path": "demo-dat-v2/dat-knowledge.json",
            },
        )
        assert st_esc == 403

        # 3. File d'instruction DAT (validation ADR proposée)
        st_rq, rq = _http_json(f"{base_url}/api/dat/review?dat_rel_path=demo-dat-v1/dat-knowledge.json")
        assert st_rq == 200 and rq["adrs_proposed_count"] == 1
        adr_item = next(it for it in rq["items"] if it["kind"] == "adr")

        st_dec, after = _http_json(
            f"{base_url}/api/dat/review/decision",
            method="POST",
            body={
                "dat_rel_path": "demo-dat-v1/dat-knowledge.json",
                "kind": "adr",
                "id": adr_item["id"],
                "decision": "validate",
                "reviewer": "Archi",
            },
        )
        assert st_dec == 200 and after["adrs_proposed_count"] == 0 and after["adrs_validated_count"] == 1

        # 4. Job Wizard mode="dat"
        st_job, job_start = _http_json(
            f"{base_url}/api/jobs",
            method="POST",
            body={"mode": "dat", "source_path": str(repo), "output_subdir": "wizard-dat"},
        )
        assert st_job == 202
        final_job: dict = {}
        for _ in range(120):
            _, final_job = _http_json(f"{base_url}/api/jobs/{job_start['job_id']}")
            if final_job.get("status") != "running":
                break
            time.sleep(0.25)
        assert final_job.get("status") == "done", final_job
        assert any(a["label"] == "Ouvrir DAT arc42" for a in final_job.get("artifact_urls", []))
    finally:
        server.should_exit = True
        thread.join(timeout=5)
