"""Tests Phase 3 : C4 interactif, Component Context Drawer, budget HTML offline, revue par lot et historique."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import socket
import threading
import time
import urllib.error
import urllib.request

import uvicorn

from myarchitec.common.labels import compute_maturity
from myarchitec.common.models import (
    AuditMetadata,
    AuditResults,
    ComplianceEntry,
    ComplianceStatus,
    Confidence,
    Finding,
    FindingProof,
    FindingStatus,
    InfoLevel,
    Priority,
    Severity,
)
from myarchitec.common.redaction import contains_unredacted_secret
from myarchitec.dat.c4_builder import render_c4_svg
from myarchitec.dat.generator import render_dat_outputs
from myarchitec.dat.models import (
    AdrEntry,
    ArchitectureKnowledgeModel,
    C4DiagramSpec,
    C4Element,
    ContainerBlock,
    FactQualification,
    GenerationMetadata,
    GitMetadata,
)
from myarchitec.report_mcp.charts import render_history_trend_png
from myarchitec.report_mcp.compare import build_audit_timeline
from myarchitec.report_mcp.graph_builder import build_unified_graph
from myarchitec.report_mcp.graph_view import build_component_context_index
from myarchitec.report_mcp.html_dashboard import build_html_dashboard
from myarchitec.report_mcp.spec_registry import build_spec_registry_from_draft, load_spec_registry, save_spec_registry
from myarchitec.report_mcp.studio_gallery import build_project_history, render_history_trend_svg
from myarchitec.web_ui import create_studio_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http_json(url: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
    raw = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(url, data=raw, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _write_snapshot(
    folder: Path,
    *,
    audit_id: str,
    audit_date: date,
    compliant_count: int,
    findings_count: int,
    slug: str = "orders",
    with_dat_and_specs: bool = False,
) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    findings = [
        Finding(
            finding_id=f"F-{i:03d}",
            title=f"Constat {i}",
            domain="Sécurité",
            severity=Severity.HIGH,
            confidence=Confidence.HIGH,
            status=FindingStatus.NON_COMPLIANT,
            related_requirements=[f"STD-{compliant_count + i:03d}"],
            info_level=InfoLevel.FACT,
            observation="Obs",
            proofs=[FindingProof(path="src/App.java", start_line=1, end_line=1, excerpt="class App {}")],
            affected_components=[slug],
            impact="Impact",
            recommendation="Rec",
            priority=Priority.P1,
            acceptance_criteria="OK",
            origin="deterministic",
        )
        for i in range(1, findings_count + 1)
    ]
    matrix: list[ComplianceEntry] = []
    for i in range(1, 5):
        if i <= compliant_count:
            matrix.append(
                ComplianceEntry(
                    req_id=f"STD-{i:03d}",
                    domain="Sécurité",
                    requirement=f"Exigence {i}",
                    status=ComplianceStatus.COMPLIANT,
                    severity=Severity.HIGH,
                    confidence=Confidence.HIGH,
                    justification="OK",
                    origin="deterministic",
                )
            )
        elif i <= compliant_count + findings_count:
            f_idx = i - compliant_count
            matrix.append(
                ComplianceEntry(
                    req_id=f"STD-{i:03d}",
                    domain="Sécurité",
                    requirement=f"Exigence {i}",
                    status=ComplianceStatus.NON_COMPLIANT,
                    severity=Severity.HIGH,
                    confidence=Confidence.HIGH,
                    justification="NC",
                    finding_ids=[f"F-{f_idx:03d}"],
                    origin="deterministic",
                )
            )
        else:
            matrix.append(
                ComplianceEntry(
                    req_id=f"STD-{i:03d}",
                    domain="Sécurité",
                    requirement=f"Exigence {i}",
                    status=ComplianceStatus.NOT_VERIFIABLE,
                    severity=Severity.MEDIUM,
                    confidence=Confidence.LOW,
                    justification="À instruire",
                    origin="deterministic",
                )
            )
    comp = compute_maturity(matrix, findings)
    res = AuditResults(
        audit_id=audit_id,
        metadata=AuditMetadata(
            project="Orders",
            project_slug=slug,
            repository="org/orders",
            commit=f"deadbeef{audit_id[-1]}",
            audit_date=audit_date,
            referential="Standard",
            referential_version="1.2",
        ),
        summary={
            "overall_maturity": comp.overall_maturity,
            "compliance_stats": comp.compliance_stats,
            "findings_by_severity": comp.findings_by_severity,
            "not_verifiable_rate": comp.not_verifiable_rate,
        },
        compliance_matrix=matrix,
        findings=findings,
    )
    audit_path = folder / "audit-results.json"
    audit_path.write_text(json.dumps(res.model_dump(mode="json"), indent=2), encoding="utf-8")

    if with_dat_and_specs:
        specs_dir = folder / "specs"
        specs_dir.mkdir(exist_ok=True)
        draft = {
            "project_name": "Orders",
            "commit": f"deadbeef{audit_id[-1]}",
            "applications": [{"id": "APP-01", "name": slug}],
            "business_rules": [
                {
                    "id": "RG-001",
                    "rule": "Commande annulée non expédiable",
                    "values": "CANCELLED",
                    "info_level": "deduction",
                    "symbol": "shipOrder",
                    "evidence": "`src/App.java:1`",
                }
            ],
        }
        reg, _ = build_spec_registry_from_draft(draft, project_slug=slug)
        save_spec_registry(reg, specs_dir / "spec-registry.json")

        dat_dir = folder / "dat"
        dat_model = ArchitectureKnowledgeModel(
            generation_metadata=GenerationMetadata(
                generated_at="2026-12-19T12:00:00+00:00",
                git=GitMetadata(commit_sha=f"deadbeef{audit_id[-1]}", source_kind="git"),
            ),
            component_id=slug,
            component_name="Orders",
            containers=[ContainerBlock(name=slug, kind="service", technology="Spring Boot", qualification=FactQualification.OBSERVED)],
            c4_diagrams=[
                C4DiagramSpec(
                    level="container",
                    title="C4 Conteneurs",
                    elements=[C4Element(id="cnt_orders", name=slug, kind="container", technology="Spring Boot", status="OBSERVED")],
                    mermaid_code="flowchart LR\n  cnt_orders[\"orders\"]",
                    syntax_valid=True,
                )
            ],
            adrs_validated=[AdrEntry(adr_id="ADR-001", title="Kafka", status="VALIDATED", decision="Kafka", qualification=FactQualification.DECLARED)],
        )
        render_dat_outputs(dat_model, dat_dir, formats=("md", "html", "json"))
        build_unified_graph(folder)
    return audit_path


def test_c4_svg_has_interactive_data_component_id_and_offline_drawers(tmp_path: Path) -> None:
    spec = C4DiagramSpec(
        level="container",
        title="C4 Conteneurs",
        elements=[C4Element(id="cnt_orders", name="orders", kind="container", technology="Spring Boot", status="OBSERVED")],
    )
    svg = render_c4_svg(spec)
    assert 'data-component-id="cnt_orders"' in svg
    assert 'data-component-name="orders"' in svg
    assert 'role="button"' in svg
    assert 'tabindex="0"' in svg

    proj = tmp_path / "proj"
    audit_path = _write_snapshot(proj, audit_id="AUD-1", audit_date=date(2026, 12, 19), compliant_count=3, findings_count=1, with_dat_and_specs=True)

    # dat.html autonome offline avec C4 drawer
    dat_html = (proj / "dat" / "dat.html").read_text(encoding="utf-8")
    assert 'id="c4ContextDrawer"' in dat_html
    assert "window.__MYARCHITEC_GRAPH_CONTEXT__" in dat_html
    assert "https://cdn" not in dat_html
    assert contains_unredacted_secret(dat_html) == []

    # audit-dashboard.html autonome offline avec C4 drawer + Ctrl+K
    res_obj = AuditResults.model_validate(json.loads(audit_path.read_text(encoding="utf-8")))
    dash_path = build_html_dashboard(res_obj, proj, {}, {})
    dash_html = dash_path.read_text(encoding="utf-8")
    assert 'id="c4ContextDrawer"' in dash_html
    assert 'id="dashCmdModal"' in dash_html
    assert "window.__MYARCHITEC_GRAPH_CONTEXT__" in dash_html
    assert "https://cdn" not in dash_html
    assert contains_unredacted_secret(dash_html) == []

    # Vérification du budget inline (truncation si budget très petit)
    ctx_small = build_component_context_index(proj, budget_bytes=200)
    assert ctx_small["truncated"] is True


def test_multi_audit_history_timeline_svg_and_png(tmp_path: Path) -> None:
    p1 = _write_snapshot(tmp_path / "orders-v1", audit_id="AUD-1", audit_date=date(2026, 10, 1), compliant_count=1, findings_count=2)
    p2 = _write_snapshot(tmp_path / "orders-v2", audit_id="AUD-2", audit_date=date(2026, 11, 1), compliant_count=2, findings_count=1)
    p3 = _write_snapshot(tmp_path / "orders-v3", audit_id="AUD-3", audit_date=date(2026, 12, 1), compliant_count=4, findings_count=0)

    hist = build_project_history(tmp_path)
    assert hist["projects_count"] == 1
    s = hist["series"][0]
    assert s["snapshots_count"] == 3
    assert s["trend_direction"] == "improving"
    assert s["deltas"]["score_vs_first"] > 0
    assert "<svg" in s["trend_svg"]

    svg = render_history_trend_svg(s["points"], title="Tendance Orders")
    assert "Tendance Orders" in svg

    timeline = build_audit_timeline([p3, p1, p2])  # désordonné -> trié chronologiquement
    assert [pt["audit_id"] for pt in timeline["points"]] == ["AUD-1", "AUD-2", "AUD-3"]
    assert len(timeline["step_deltas"]) == 2
    assert timeline["overall_score_delta"] > 0

    png_out = render_history_trend_png(s["points"], tmp_path / "trend.png")
    assert png_out is not None and png_out.is_file()


def test_studio_api_batch_review_graph_context_and_history(tmp_path: Path) -> None:
    reports = tmp_path / "reports"
    _write_snapshot(reports / "orders-v1", audit_id="AUD-1", audit_date=date(2026, 11, 1), compliant_count=1, findings_count=2)
    _write_snapshot(reports / "orders-v2", audit_id="AUD-2", audit_date=date(2026, 12, 1), compliant_count=2, findings_count=1, with_dat_and_specs=True)

    app = create_studio_app(reports_dir=reports)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    try:
        for _ in range(50):
            try:
                st, _ = _http_json(f"http://127.0.0.1:{port}/api/health")
                if st == 200:
                    break
            except Exception:
                time.sleep(0.1)

        # 1. GET /api/graph/context
        st_g, g_data = _http_json(f"http://127.0.0.1:{port}/api/graph/context?rel_path=orders-v2")
        assert st_g == 200
        assert "orders" in g_data["components"]
        assert any(it["id"] == "RG-001" for it in g_data["search_index"])
        assert any(it["id"] == "ADR-001" for it in g_data["search_index"])

        # 2. POST /api/review/batch (requirement + spec_item)
        st_b, b_data = _http_json(
            f"http://127.0.0.1:{port}/api/review/batch",
            method="POST",
            body={
                "results_rel_path": "orders-v2/audit-results.json",
                "items": [
                    {"kind": "finding", "id": "F-001", "decision": "confirm", "reviewer": "alice"},
                    {"kind": "spec_item", "id": "RG-001", "decision": "confirm", "reviewer": "alice"},
                ],
            },
        )
        assert st_b == 200
        assert b_data["applied_count"] == 2
        assert b_data["errors"] == []
        reg = load_spec_registry(reports / "orders-v2" / "specs" / "spec-registry.json")
        assert reg.items[0].human_review.status.value == "validated"

        # 3. GET /api/history
        st_h, h_data = _http_json(f"http://127.0.0.1:{port}/api/history?slug=orders")
        assert st_h == 200
        assert h_data["projects_count"] == 1
        assert h_data["series"][0]["snapshots_count"] == 2
        assert "<svg" in h_data["series"][0]["trend_svg"]
        assert "<title>" in h_data["series"][0]["trend_svg"]
        assert "var(--card" in h_data["series"][0]["trend_svg"]

        # 4. Undo complet du lot via POST /api/review/undo + rejet > 200 items
        assert b_data["queue"]["undo_available"] is True
        st_u, u_data = _http_json(
            f"http://127.0.0.1:{port}/api/review/undo",
            method="POST",
            body={"results_rel_path": "orders-v2/audit-results.json"},
        )
        assert st_u == 200
        assert u_data["undo_available"] is False

        st_too_big, _ = _http_json(
            f"http://127.0.0.1:{port}/api/review/batch",
            method="POST",
            body={
                "results_rel_path": "orders-v2/audit-results.json",
                "items": [{"kind": "finding", "id": f"F-{i:03d}", "decision": "confirm"} for i in range(201)],
            },
        )
        assert st_too_big == 400

        # 5. Cache mtime de GET /api/graph/context : frais après mise à jour sur disque
        g_file = reports / "orders-v2" / "myarchitec-graph.json"
        g_raw = json.loads(g_file.read_text(encoding="utf-8"))
        g_raw["project_name"] = "Orders Updated"
        g_file.write_text(json.dumps(g_raw, indent=2), encoding="utf-8")
        st_g2, g_data2 = _http_json(f"http://127.0.0.1:{port}/api/graph/context?rel_path=orders-v2")
        assert st_g2 == 200
        assert g_data2["project_name"] == "Orders Updated"
    finally:
        server.should_exit = True
        th.join(timeout=5)


def test_ui_ux_optimizations_portals_in_memory_graph_and_site(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    audit_path = _write_snapshot(
        proj,
        audit_id="AUD-UX",
        audit_date=date(2026, 12, 19),
        compliant_count=3,
        findings_count=1,
        with_dat_and_specs=True,
    )

    # 1. Reconstruction AKM v2 en mémoire sans myarchitec-graph.json sur disque
    (proj / "myarchitec-graph.json").unlink()
    ctx = build_component_context_index(proj)
    assert "orders" in ctx["components"]
    assert not (proj / "myarchitec-graph.json").exists()

    # 2. dat.html : backdrop + badges dynamiques de qualification + focus management
    dat_html = (proj / "dat" / "dat.html").read_text(encoding="utf-8")
    assert 'id="c4DrawerBackdrop"' in dat_html
    assert "function _qualBadgeClass" in dat_html
    assert "prefers-reduced-motion" in dat_html

    # 3. audit-dashboard.html : délégation data-cmd-idx (zéro onclick concaténé) + ArrowDown/ArrowUp + backdrop
    res_obj = AuditResults.model_validate(json.loads(audit_path.read_text(encoding="utf-8")))
    dash_html = build_html_dashboard(res_obj, proj, {}, {}).read_text(encoding="utf-8")
    assert 'id="btnDashCmd"' in dash_html
    assert 'id="c4DrawerBackdrop"' in dash_html
    assert 'data-cmd-idx="' in dash_html
    assert "ArrowDown" in dash_html and "ArrowUp" in dash_html

    # 4. Site GitHub Pages : bouton reset + navigation clavier Ctrl+K & onglets
    root = Path(__file__).resolve().parents[1]
    site_html = (root / "site" / "index.html").read_text(encoding="utf-8")
    site_js = (root / "site" / "app.js").read_text(encoding="utf-8")
    assert 'id="mcp-reset"' in site_html
    assert 'aria-live="polite"' in site_html
    assert "ArrowDown" in site_js and "ArrowUp" in site_js
    assert "ArrowLeft" in site_js and "ArrowRight" in site_js
