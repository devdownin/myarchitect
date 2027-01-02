"""Portail Web local « Argos Architect Studio » (Wizard d'audit, suivi temps réel, galerie multi-projets & comparaison)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import threading
from urllib.parse import urlsplit
import uuid
import webbrowser
from typing import Any, Literal

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Route
import uvicorn

from myarchitec import __version__
from myarchitec.common.visual_theme import app_icon_uri, dark_figures_css, font_face_css
from myarchitec.common.client_integrations import build_all_client_snippets
from myarchitec.common.errors import AuditError
from myarchitec.common.exclusions import ensure_within_root
from myarchitec.common.mcp_transport import ALLOWED_REPORT_EXTENSIONS
from myarchitec.common.project import use_project
from myarchitec.repo_mcp.heuristics import run_heuristics_scan
from myarchitec.repo_mcp.inventory import collect_repository_inventory
from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
from myarchitec.report_mcp.compare import compare_audit_results
from myarchitec.report_mcp.dossier import build_project_dossier
from myarchitec.report_mcp.graph_view import build_component_context_index
from myarchitec.report_mcp.issue_exporter import export_remediation_issues
from myarchitec.report_mcp.report_generator import generate_report
from myarchitec.report_mcp.requirements import (
    list_requirement_packs,
    load_requirements_catalog,
    recommend_packs_for_inventory,
)
from myarchitec.report_mcp.review import export_human_review_sheet
from myarchitec.report_mcp.answer_desk import dossier_root, list_answers, save_answer
from myarchitec.report_mcp.whats_new import remember_dossier
from myarchitec.report_mcp.review_queue import apply_review_decision, build_review_queue
from myarchitec.report_mcp.spec_bootstrap import bootstrap_spec_workspace
from myarchitec.report_mcp.proposals import decide_proposal, list_proposals, waiting
from myarchitec.report_mcp.project_views import VIEWS_CSS, VIEWS_JS, views_toolbar
from myarchitec.report_mcp.studio_gallery import (
    apply_ontology_review_decision,
    build_project_history,
    render_reports_gallery_html,
    scan_portfolio_overview,
    scan_reports_gallery,
)
from myarchitec.report_mcp.toc_pages import fill_toc_page_numbers


def _slugify_subdir(raw: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", raw.strip()).strip(".-")
    return cleaned or "audit-project"


def _infer_subdir_from_source(source_path: str) -> str:
    raw = source_path.strip().rstrip("/\\")
    if raw.endswith(".git"):
        raw = raw[:-4]
    name = raw.split("/")[-1].split("\\")[-1]
    return _slugify_subdir(name or "audit-project")


def _safe_subdir_within_root(root: Path, subdir: str) -> Path:
    norm = subdir.strip().replace("\\", "/")
    parts = [p for p in norm.split("/") if p]
    if not norm or norm.startswith("/") or ".." in parts or ":" in parts[0]:
        raise PermissionError("Sous-dossier de sortie hors périmètre.")
    candidate = root / norm
    try:
        return ensure_within_root(root, candidate)
    except AuditError as exc:
        raise PermissionError(exc.message) from exc


def _audit_error_response(exc: AuditError, status_code: int = 400) -> JSONResponse:
    """Erreur à plat (`error` = code, `message` lisible) pour l'affichage direct dans le Studio."""
    return JSONResponse(
        {"error": exc.code.value, "message": exc.message, "details": exc.details},
        status_code=status_code,
    )


def _safe_file_within_root(root: Path, raw_rel: str) -> Path:
    norm = raw_rel.strip().replace("\\", "/")
    parts = [p for p in norm.split("/") if p]
    if not norm or norm.startswith("/") or ".." in parts:
        raise PermissionError("Chemin hors périmètre.")
    try:
        return ensure_within_root(root, root / norm)
    except AuditError as exc:
        raise PermissionError(exc.message) from exc


_STUDIO_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<meta name="color-scheme" content="light dark" />
<title>Argos Architect Studio — Portail d'Audit & Spécifications</title>
<link rel="icon" type="image/svg+xml" href='""" + app_icon_uri() + """'>
<style>
""" + font_face_css() + dark_figures_css() + """
  :root {
    color-scheme: light dark;
    --primary: #0F6F68; --secondary: #0C5D57; --bg: #F3F6FA; --card: #FFFFFF;
    --border: #D3DBE5; --text: #17212E; --muted: #4A586A; --even: #EAEFF5; --control: #76869A;
  }
  body.dark-mode {
    color-scheme: dark;
    --bg: #0C1117; --card: #141B24; --border: #2B3645; --text: #E7ECF2;
    --muted: #A5B1C0; --even: #1D2632; --control: #738197;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: Inter, "Segoe UI", system-ui, sans-serif; background: var(--bg); color: var(--text); line-height: 1.5; }
  header { background: linear-gradient(135deg, #0C5D57, #143532); color: #fff; padding: 18px 30px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 14px; }
  header .app-icon { flex: none; }
  header .app-icon + div { flex: 1; min-width: 240px; }
  header h1 { margin: 0; font-size: 1.45rem; }
  header .sub { font-size: 0.88rem; opacity: 0.9; margin-top: 3px; }
  .suite-switcher { position: relative; }
  .suite-switcher > summary { list-style: none; }
  .suite-switcher > summary::-webkit-details-marker { display: none; }
  .suite-popover { position: absolute; right: 0; top: calc(100% + 6px); z-index: 40; width: 264px; padding: 8px; border-radius: 12px; border: 1px solid var(--border); background: var(--card); color: var(--text); box-shadow: 0 12px 32px rgba(12, 17, 23, 0.28); display: flex; flex-direction: column; gap: 2px; }
  .suite-popover-head { padding: 4px 10px 6px; font-size: 0.72rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); }
  .suite-popover a { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 7px 10px; border-radius: 8px; color: var(--text); text-decoration: none; font-size: 0.84rem; font-weight: 500; }
  .suite-popover a:hover { background: var(--even); }
  .suite-popover a[aria-current="page"] { background: #DCF0ED; color: #0F6F68; font-weight: 700; }
  body.dark-mode .suite-popover a[aria-current="page"] { background: #143532; color: #6CC9BD; }
  .suite-code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.72rem; color: var(--muted); }
  .nav-tabs { background: var(--card); border-bottom: 1px solid var(--border); padding: 0 26px; display: flex; gap: 4px; flex-wrap: wrap; align-items: center; }
  .nav-spacer { flex: 1; min-width: 12px; }
  .tab-btn { background: none; border: none; border-bottom: 3px solid transparent; padding: 11px 12px; font-weight: 600; color: var(--muted); cursor: pointer; font-size: 0.9rem; display: inline-flex; align-items: center; gap: 6px; white-space: nowrap; }
  .tab-btn.tab-util { font-size: 0.82rem; padding: 7px 10px; border: 1px solid var(--border); border-radius: 999px; margin: 6px 2px; border-bottom: 1px solid var(--border); }
  .tab-btn.tab-util.active { background: var(--primary); color: #fff; border-color: var(--primary); }
  body.dark-mode .tab-btn.tab-util.active { background: #6CC9BD; color: #06231F; border-color: #6CC9BD; }
  .tab-btn.active { color: var(--primary); border-bottom-color: var(--primary); }
  body.dark-mode .tab-btn.active { color: #93C5FD; border-bottom-color: #60A5FA; }
  .empty-guide { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 16px; grid-column: 1 / -1; }
  .intent-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 10px; margin-bottom: 14px; }
  .intent-card { text-align: left; background: var(--card); border: 2px solid var(--border); border-radius: 10px; padding: 12px 14px; cursor: pointer; font: inherit; color: var(--text); display: flex; flex-direction: column; gap: 4px; transition: border-color 140ms ease, background-color 140ms ease; }
  .intent-card strong { color: var(--primary); font-size: 0.92rem; display: flex; justify-content: space-between; align-items: center; gap: 6px; }
  body.dark-mode .intent-card strong { color: #93C5FD; }
  .intent-card span.muted { font-size: 0.78rem; }
  .intent-card.active { border-color: var(--primary); background: #EFF6FF; }
  body.dark-mode .intent-card.active { border-color: #60A5FA; background: #1E3A8A; }
  .wiz-adv { margin-top: 12px; border: 1px dashed var(--border); border-radius: 8px; padding: 10px 12px; background: var(--even); }
  .wiz-adv > summary { cursor: pointer; font-weight: 700; font-size: 0.85rem; color: var(--primary); }
  body.dark-mode .wiz-adv > summary { color: #93C5FD; }
  .next-action-chip { font-size: 0.76rem; font-weight: 600; color: #1E40AF; background: #EFF6FF; border: 1px solid #BFDBFE; border-radius: 6px; padding: 4px 8px; }
  body.dark-mode .next-action-chip { color: #BFDBFE; background: #172554; border-color: #1D4ED8; }
  .hub-overlay { position: fixed; inset: 0; background: rgba(15, 23, 42, 0.62); z-index: 1500; display: none; align-items: center; justify-content: center; padding: 18px; }
  .hub-overlay.open { display: flex; }
  .hub-modal { width: min(1240px, 96vw); height: min(88vh, 900px); background: var(--card); border: 1px solid var(--border); border-radius: 12px; display: flex; flex-direction: column; overflow: hidden; box-shadow: 0 24px 60px rgba(15, 23, 42, 0.4); }
  .hub-head { background: linear-gradient(135deg, #1B365D, #2B4C7E); color: #fff; padding: 14px 18px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; }
  .hub-head h3 { margin: 0; font-size: 1.1rem; }
  .hub-tabs { display: flex; gap: 6px; padding: 8px 16px; background: var(--even); border-bottom: 1px solid var(--border); flex-wrap: wrap; }
  .hub-tab { background: var(--card); border: 1px solid var(--border); border-radius: 6px; padding: 6px 12px; font-size: 0.84rem; font-weight: 600; color: var(--text); cursor: pointer; }
  .hub-tab.active { background: var(--primary); color: #fff; border-color: var(--primary); }
  body.dark-mode .hub-tab.active { background: #2563EB; border-color: #2563EB; }
  .hub-body { flex: 1; overflow-y: auto; padding: 16px; display: flex; flex-direction: column; }
  .hub-iframe { width: 100%; flex: 1; min-height: 520px; border: 1px solid var(--border); border-radius: 8px; background: #fff; }
  .tab-badge { display: none; padding: 1px 7px; border-radius: 999px; font-size: 0.72rem; font-weight: 700; background: #E2E8F0; color: #1E293B; }
  .tab-badge.show { display: inline-block; }
  .tab-badge.warn { background: #FEF3C7; color: #92400E; }
  body.dark-mode .tab-badge { background: #334155; color: #E2E8F0; }
  body.dark-mode .tab-badge.warn { background: #78350F; color: #FDE68A; }
  main { max-width: 1320px; margin: 22px auto; padding: 0 22px; }
  .panel { display: none; }
  .panel.active { display: block; }
  section { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 20px; margin-bottom: 20px; }
  h2 { margin-top: 0; font-size: 1.15rem; color: var(--primary); border-bottom: 2px solid var(--border); padding-bottom: 8px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; }
  body.dark-mode h2, body.dark-mode .card-head h3, body.dark-mode .step-box h3, body.dark-mode .rv-card h3 { color: #93C5FD; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(340px, 1fr)); gap: 16px; }
  .card { background: var(--card); border: 1px solid var(--border); border-left: 4px solid var(--primary); border-radius: 10px; padding: 16px; display: flex; flex-direction: column; gap: 8px; }
  body.dark-mode .card { border-left-color: #60A5FA; }
  .card-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; }
  .card-head h3 { margin: 0; font-size: 1.05rem; color: var(--primary); }
  .pill { display: inline-block; padding: 2px 8px; border-radius: 12px; font-size: 0.74rem; font-weight: 700; white-space: nowrap; }
  .pill-ok { background: #DCFCE7; color: #166534; }
  .pill-warn { background: #FEF3C7; color: #92400E; }
  .pill-bad { background: #FEE2E2; color: #991B1B; }
  .pill-muted { background: #F1F5F9; color: #475569; }
  .pill-nv { background: #E2E8F0; color: #334155; border: 1px solid #94A3B8; }
  .btn { display: inline-block; padding: 6px 11px; border-radius: 6px; border: 1px solid var(--control); background: #fff; color: var(--primary); text-decoration: none; font-size: 0.82rem; font-weight: 600; cursor: pointer; transition: transform 140ms cubic-bezier(0.23, 1, 0.32, 1), background-color 140ms ease, border-color 140ms ease; }
  .btn:active:not(:disabled) { transform: scale(0.97); }
  .btn:focus-visible, .tab-btn:focus-visible, .chip-btn:focus-visible { outline: 2px solid #2563EB; outline-offset: 2px; }
  @media (hover: hover) and (pointer: fine) { .btn:hover:not(:disabled) { border-color: var(--primary); } }
  .studio-drawer-backdrop { position: fixed; inset: 0; background: rgba(15, 23, 42, 0.45); z-index: 105; opacity: 0; pointer-events: none; transition: opacity 180ms ease; }
  .studio-drawer-backdrop.open { opacity: 1; pointer-events: auto; }
  .studio-drawer { position: fixed; top: 0; right: 0; width: min(500px, 95vw); height: 100vh; background: var(--card); border-left: 2px solid var(--border); z-index: 110; display: flex; flex-direction: column; padding: 16px; overflow-y: auto; box-shadow: -8px 0 28px rgba(0, 0, 0, 0.22); transform: translateX(100%); visibility: hidden; transition: transform 220ms cubic-bezier(0.32, 0.72, 0, 1), visibility 0s linear 220ms; }
  .studio-drawer.open { transform: translateX(0); visibility: visible; transition: transform 220ms cubic-bezier(0.32, 0.72, 0, 1), visibility 0s; }
  .studio-drawer details { margin-top: 8px; border-top: 1px solid var(--border); padding-top: 6px; }
  .studio-drawer summary { cursor: pointer; font-size: 0.82rem; font-weight: 600; color: var(--primary); }
  body.dark-mode .studio-drawer summary { color: #93C5FD; }
  .studio-drawer ul { margin: 6px 0 0 0; padding-left: 16px; font-size: 0.82rem; }
  @media (prefers-reduced-motion: reduce) { .btn, .studio-drawer, .studio-drawer-backdrop { transition: none !important; } }
  body.dark-mode .btn { background: #0F172A; border-color: var(--control); color: #E2E8F0; }
  .btn-primary { background: var(--primary); color: #fff; border-color: var(--primary); }
  body.dark-mode .btn-primary { background: #2563EB; border-color: #2563EB; color: #fff; }
  .btn-warn { background: #FEF3C7; border-color: #F2A600; color: #92400E; }
  body.dark-mode .btn-warn { background: #78350F; border-color: #F2A600; color: #FEF3C7; }
  .btn:disabled { opacity: 0.55; cursor: not-allowed; }
  .kpi-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin-bottom: 14px; }
  .kpi-card { background: var(--even); border: 1px solid var(--border); border-radius: 8px; padding: 10px 14px; }
  .kpi-card .k-val { font-size: 1.35rem; font-weight: 700; color: var(--primary); line-height: 1.2; }
  body.dark-mode .kpi-card .k-val { color: #93C5FD; }
  .kpi-card .k-lbl { font-size: 0.76rem; color: var(--muted); }
  .toolbar { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
  .chip-group { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
  .chip-btn { background: var(--even); border: 1px solid var(--border); border-radius: 999px; padding: 5px 11px; font-size: 0.78rem; font-weight: 600; color: var(--text); cursor: pointer; }
  .chip-btn.active { background: var(--primary); border-color: var(--primary); color: #fff; }
  body.dark-mode .chip-btn.active { background: #2563EB; border-color: #2563EB; }
  .menu-more { position: relative; display: inline-block; }
  .menu-more summary { list-style: none; }
  .menu-more summary::-webkit-details-marker { display: none; }
  .menu-more-panel { position: absolute; right: 0; top: calc(100% + 4px); min-width: 220px; z-index: 30; background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 6px; box-shadow: 0 10px 24px rgba(15,23,42,.18); display: flex; flex-direction: column; gap: 4px; }
  .menu-more-panel .btn { width: 100%; text-align: left; }
  .empty-guide { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 14px; grid-column: 1 / -1; }
  .wizard-steps { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 16px; margin-bottom: 16px; }
  .step-box { border: 1px solid var(--border); border-radius: 8px; padding: 14px; background: var(--even); }
  .step-box h3 { margin: 0 0 10px 0; font-size: 0.96rem; color: var(--primary); }
  .ans-item { border: 1px solid var(--border); border-radius: 8px; background: var(--card); margin-top: 8px; }
  .ans-item summary { cursor: pointer; padding: 10px 12px; font-size: 0.9rem; }
  .ans-meta { display: block; font-size: 0.78rem; margin-top: 3px; }
  .ans-form { padding: 0 12px 12px; max-width: 760px; }
  .ans-form .row-inline { margin-top: 12px; }
  .ans-hint { margin: 10px 0; padding: 10px 14px; border-left: 3px solid #F2A600; background: rgba(242,166,0,0.08); border-radius: 0 6px 6px 0; }
  .ans-hint p { margin: 4px 0; }
  .ans-err { color: #B91C1C; font-size: 0.86rem; }
  body.dark-mode .ans-err { color: #FCA5A5; }
  .ans-form input[type=date] { display: block; padding: 7px 10px; border: 1px solid var(--control); border-radius: 6px; font: inherit; }
  label.fld { display: block; font-size: 0.84rem; font-weight: 600; margin-top: 10px; margin-bottom: 4px; }
  input[type=text], select, textarea { width: 100%; padding: 7px 10px; border: 1px solid var(--control); border-radius: 6px; font-size: 0.88rem; background: #fff; color: #1E293B; font-family: inherit; }
  body.dark-mode input[type=text], body.dark-mode select, body.dark-mode textarea { background: #0F172A; border-color: var(--control); color: #F1F5F9; }
  .pack-chips { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 6px; }
  .pack-chip { background: var(--card); border: 1px solid var(--border); border-radius: 6px; padding: 4px 8px; font-size: 0.8rem; display: flex; align-items: center; gap: 5px; }
  .progress-wrap { width: 100%; height: 12px; background: #E2E8F0; border-radius: 999px; overflow: hidden; margin: 10px 0; }
  body.dark-mode .progress-wrap { background: #334155; }
  .progress-bar { height: 100%; background: var(--fig-bar, #2F6DB5); width: 0%; transition: width 0.3s ease; }
  pre.logbox { background: #0F172A; color: #E2E8F0; padding: 12px; border-radius: 8px; font-size: 0.8rem; max-height: 240px; overflow-y: auto; white-space: pre-wrap; }
  table { width: 100%; border-collapse: collapse; font-size: 0.86rem; }
  th { background: var(--primary); color: #fff; text-align: left; padding: 8px 10px; }
  td { padding: 8px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }
  .row-inline { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
  .tab-btn:focus-visible, .btn:focus-visible, .dec:focus-visible, .q-item:focus-visible, .chip-btn:focus-visible { outline: 3px solid #FACC15; outline-offset: 2px; }
  #toasts { position: fixed; right: 18px; bottom: 18px; display: flex; flex-direction: column; gap: 8px; z-index: 1000; max-width: min(420px, 92vw); }
  .toast { background: #0F172A; color: #fff; padding: 10px 14px; border-radius: 8px; font-size: 0.86rem; box-shadow: 0 8px 20px rgba(15,23,42,.25); }
  .toast.err { background: #991B1B; }
  .rv-head { display: grid; grid-template-columns: minmax(0, 1.4fr) minmax(0, 1fr); gap: 16px; align-items: center; }
  .cov-bar { display: flex; height: 12px; border-radius: 6px; overflow: hidden; background: #E2E8F0; margin: 8px 0 6px 0; }
  .cov-bar span { display: block; height: 100%; }
  /* Même signe que dans les figures d'audit : plein, à moitié plein, barré, vide. L'état se lit sans la couleur. */
  .seg-c { background: #0E9F7E; } .seg-p { background: linear-gradient(#FDEFD3 50%, #F2A600 50%); } .seg-a { background: #94A3B8; }
  .seg-n { background: repeating-linear-gradient(45deg, #C2263B 0 5px, #E58E99 5px 7px); } .seg-v { background: var(--card); }
  .cov-bar { border: 1px solid #94A3B8; } .cov-bar span + span { border-left: 1px solid var(--card); }
  .cov-key { display: flex; flex-wrap: wrap; gap: 2px 14px; font-size: 0.78rem; color: var(--muted); }
  .cov-key i { display: inline-block; width: 11px; height: 11px; border-radius: 2px; border: 1px solid #94A3B8; margin-right: 5px; vertical-align: -1px; }
  .rv-grid { display: grid; grid-template-columns: minmax(220px, 300px) minmax(0, 1fr); gap: 16px; margin-top: 12px; }
  .q-list { border: 1px solid var(--border); border-radius: 8px; max-height: 560px; overflow-y: auto; background: var(--card); }
  .q-item { display: flex; gap: 8px; align-items: flex-start; width: 100%; text-align: left; background: none; border: none; border-bottom: 1px solid var(--border); padding: 8px 10px; cursor: pointer; font: inherit; font-size: 0.82rem; color: var(--text); }
  .q-item.cur { background: #EEF2FF; font-weight: 600; }
  body.dark-mode .q-item.cur { background: #1E3A8A; color: #fff; }
  .q-item .mk { flex: none; width: 18px; height: 18px; border-radius: 50%; border: 1px solid var(--control); font-size: 0.7rem; display: flex; align-items: center; justify-content: center; }
  .q-item.done .mk { background: #0B7F65; border-color: #0B7F65; color: #fff; }
  .q-sep { padding: 6px 10px; font-size: 0.72rem; font-weight: 700; color: var(--muted); background: var(--even); border-bottom: 1px solid var(--border); }
  .rv-card { border: 1px solid var(--border); border-radius: 8px; padding: 16px; background: var(--card); }
  .rv-card h3 { margin: 0 0 4px 0; color: var(--primary); font-size: 1.02rem; }
  .muted { color: var(--muted); font-size: 0.82rem; }
  .rv-label { font-size: 0.76rem; font-weight: 700; color: var(--muted); margin: 12px 0 4px 0; }
  .ev { background: #0F172A; color: #E2E8F0; border-radius: 6px; padding: 8px 10px; font: 0.78rem/1.45 ui-monospace, Consolas, monospace; white-space: pre-wrap; overflow-x: auto; margin: 4px 0; }
  .dec-row { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
  .dec { padding: 8px 12px; border-radius: 6px; border: 1px solid var(--control); background: #fff; color: var(--primary); font-weight: 600; cursor: pointer; font-size: 0.84rem; }
  body.dark-mode .dec { background: #0F172A; border-color: var(--control); color: #E2E8F0; }
  .dec kbd { border: 1px solid #CBD5E1; border-bottom-width: 2px; border-radius: 4px; padding: 0 5px; font-size: 0.72rem; margin-right: 6px; background: #F8FAFC; color: #334155; }
  .dec.primary { background: var(--primary); color: #fff; border-color: var(--primary); }
  body.dark-mode .dec.primary { background: #2563EB; border-color: #2563EB; }
  .dec:disabled { opacity: 0.5; cursor: not-allowed; }
  .fid-list { display: flex; flex-wrap: wrap; gap: 6px; }
  .fid-list label { border: 1px solid var(--border); border-radius: 6px; padding: 3px 8px; font-size: 0.78rem; background: var(--card); }
  .cmp-table { margin-top: 10px; }
  .kf-figure { overflow-x: auto; margin-top: 10px; padding: 10px; border: 1px solid var(--border); border-radius: 8px; background: var(--fig-paper, #FFFFFF); }
  .cmp-bars { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 10px; margin-top: 8px; }
  .cmp-bar-wrap { height: 10px; background: #CBD5E1; border-radius: 999px; overflow: hidden; margin-top: 4px; }
  body.dark-mode .cmp-bar-wrap { background: #334155; }
  .cmp-bar-fill { height: 100%; background: var(--fig-bar, #2F6DB5); }
  .snippet-det { border: 1px solid var(--border); border-radius: 6px; padding: 6px 8px; margin-top: 8px; background: var(--even); }
  .snippet-det summary { cursor: pointer; display: flex; justify-content: space-between; align-items: center; font-size: 0.78rem; font-weight: 700; color: var(--muted); }
  .stepper { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; margin-bottom: 14px; }
  .stepper-item { padding: 8px 12px; border-radius: 8px; border: 1px solid var(--border); background: var(--even); font-size: 0.82rem; font-weight: 600; display: flex; align-items: center; gap: 8px; color: var(--muted); }
  .stepper-item.ready { border-color: #0E9F7E; color: #166534; background: #DCFCE7; }
  body.dark-mode .stepper-item.ready { background: #14532D; color: #BBF7D0; border-color: #0E9F7E; }
  .art-chips { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 2px; }
  .art-chip { font-size: 0.7rem; font-weight: 700; padding: 1px 7px; border-radius: 999px; background: var(--even); border: 1px solid var(--border); color: var(--muted); }
  .cmd-overlay { position: fixed; inset: 0; background: rgba(15,23,42,0.55); display: none; align-items: flex-start; justify-content: center; padding-top: 10vh; z-index: 2000; }
  .cmd-overlay.open { display: flex; }
  .cmd-box { width: min(580px, 92vw); background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px; box-shadow: 0 20px 50px rgba(15,23,42,0.35); }
  .cmd-list { max-height: 320px; overflow-y: auto; margin-top: 10px; display: flex; flex-direction: column; gap: 4px; }
  .cmd-item { width: 100%; text-align: left; background: none; border: 1px solid transparent; border-radius: 7px; padding: 8px 10px; cursor: pointer; color: var(--text); font: inherit; font-size: 0.86rem; display: flex; justify-content: space-between; align-items: center; }
  .cmd-item:hover, .cmd-item:focus-visible { background: var(--even); border-color: var(--border); }
""" + VIEWS_CSS + """
  @media (max-width: 820px) { .rv-head, .rv-grid, .stepper { grid-template-columns: 1fr; } }
  @media (prefers-reduced-motion: reduce) { .progress-bar { transition: none; } }
</style>
</head>
<body>
<header>
  <img class="app-icon" src='""" + app_icon_uri() + """' alt="" width="44" height="44">
  <div>
    <h1>Argos Architect Studio</h1>
    <div class="sub">Lanceur guidé d'audit, Auto-DAT arc42 &amp; spécifications · Galerie multi-projets · Gouvernance CAT</div>
  </div>
  <div class="row-inline">
    <span id="studioModeBadge" class="pill pill-muted">Mode lecture seule</span>
    <details class="suite-switcher">
      <summary class="btn" aria-label="Applications Argos">Suite ARGOS ▾</summary>
      <nav class="suite-popover" aria-label="Applications Argos">
        <div class="suite-popover-head">Applications Argos</div>
        <a href="https://devdownin.github.io/Argos/" target="_blank" rel="noopener"><span>Argos Portal</span><span class="suite-code">PTL</span></a>
        <a href="#" aria-current="page"><span>Argos Architect</span><span class="suite-code">ARC</span></a>
        <a href="http://localhost:8080/" target="_blank" rel="noopener"><span>Argos Explorer</span><span class="suite-code">EXP</span></a>
        <a href="http://localhost:8081/" target="_blank" rel="noopener"><span>Argos Supervisor</span><span class="suite-code">SUP</span></a>
        <a href="http://localhost:8088/" target="_blank" rel="noopener"><span>Argos RAG</span><span class="suite-code">RAG</span></a>
        <a href="https://devdownin.github.io/kex-pocket/" target="_blank" rel="noopener"><span>Argos Pocket</span><span class="suite-code">PKT</span></a>
      </nav>
    </details>
    <button type="button" class="btn" id="btnCmdPalette" onclick="openCmdPalette()" title="Palette de commandes (Ctrl+K)">Ctrl+K</button>
    <button type="button" class="btn" id="btnDarkMode" onclick="toggleDarkMode()" aria-pressed="false">Mode sombre</button>
    <a class="btn" href="/reports/">Index brut /reports/</a>
  </div>
</header>
<nav class="nav-tabs" role="tablist">
  <button class="tab-btn active" id="tabGallery" role="tab" aria-selected="true" aria-controls="panelGallery" onclick="showTab('panelGallery', this)">Projets <span class="tab-badge" id="badgeGallery"></span></button>
  <button class="tab-btn" id="tabPortfolio" role="tab" aria-selected="false" aria-controls="panelPortfolio" onclick="showTab('panelPortfolio', this)">Portefeuille SI <span class="tab-badge" id="badgePortfolio"></span></button>
  <button class="tab-btn" id="tabWizard" role="tab" aria-selected="false" aria-controls="panelWizard" onclick="showTab('panelWizard', this)">Analyser</button>
  <button class="tab-btn" id="tabReview" role="tab" aria-selected="false" aria-controls="panelReview" onclick="showTab('panelReview', this)">Instruction <span class="tab-badge warn" id="badgeReview"></span></button>
  <button class="tab-btn" id="tabDat" role="tab" aria-selected="false" aria-controls="panelDat" onclick="showTab('panelDat', this)">Auto-DAT <span class="tab-badge" id="badgeDat"></span></button>
  <span class="nav-spacer" aria-hidden="true"></span>
  <button class="tab-btn tab-util" id="tabPacks" role="tab" aria-selected="false" aria-controls="panelPacks" onclick="showTab('panelPacks', this)">Packs <span class="tab-badge" id="badgePacks"></span></button>
  <button class="tab-btn tab-util" id="tabIntegrations" role="tab" aria-selected="false" aria-controls="panelIntegrations" onclick="showTab('panelIntegrations', this)">Connecter IA</button>
</nav>
<main>
  <div id="panelGallery" class="panel active" role="tabpanel">
    <section>
      <h2><span>Projets audités &amp; spécifications</span> <button type="button" class="btn" onclick="refreshGallery()">Actualiser</button></h2>
      <div id="portfolioKpi" class="kpi-row"></div>
      <div class="toolbar" style="margin-bottom:14px;">
        <input type="text" id="galSearch" placeholder="Rechercher un projet, un dossier, un langage, un verdict..." aria-label="Rechercher un projet" oninput="applyGalleryFilters()" style="flex:1;min-width:220px;" />
        <div id="galFilterChips" class="chip-group" role="group" aria-label="Filtrer par verdict CAT">
          <button type="button" class="chip-btn active" data-gal-filter="all" onclick="setGalleryFilter('all')">Tous</button>
          <button type="button" class="chip-btn" data-gal-filter="GO" onclick="setGalleryFilter('GO')">GO CAT</button>
          <button type="button" class="chip-btn" data-gal-filter="RESERVE" onclick="setGalleryFilter('RESERVE')">Sous réserve</button>
          <button type="button" class="chip-btn" data-gal-filter="NOGO" onclick="setGalleryFilter('NOGO')">NO-GO / Non statuable</button>
          <button type="button" class="chip-btn" data-gal-filter="OPEN" onclick="setGalleryFilter('OPEN')">À instruire</button>
        </div>
        <select id="galLang" onchange="applyGalleryFilters()" style="width:auto;min-width:150px;display:none;" aria-label="Filtrer par langage"></select>
        <select id="galSort" onchange="applyGalleryFilters()" style="width:auto;min-width:190px;" aria-label="Trier la galerie">
          <option value="date-desc">Plus récents d'abord</option>
          <option value="score-asc">Score croissant</option>
          <option value="score-desc">Score décroissant</option>
          <option value="open-desc">Reste à instruire</option>
          <option value="name-asc">Nom A → Z</option>
        </select>
      </div>
      """ + views_toolbar("gal", cards=True) + """
      <div id="galleryGrid"></div>
    </section>
    <section id="secCompare">
      <h2>Comparer deux audits</h2>
      <div class="row-inline">
        <div style="flex:1;min-width:220px;">
          <label class="fld" for="cmpBase">Baseline</label>
          <select id="cmpBase"></select>
        </div>
        <div style="flex:1;min-width:220px;">
          <label class="fld" for="cmpCurr">Audit courant</label>
          <select id="cmpCurr"></select>
        </div>
        <div style="padding-top:24px;">
          <button type="button" class="btn btn-primary" onclick="runCompare()">Comparer</button>
        </div>
      </div>
      <div id="cmpResult" style="margin-top:14px;"></div>
    </section>
    <section id="secKafkaFlow">
      <h2>Flux Kafka</h2>
      <div class="row-inline">
        <div style="flex:1;min-width:220px;">
          <label class="fld" for="kfProject">Projet</label>
          <select id="kfProject"></select>
        </div>
        <div style="flex:1;min-width:160px;">
          <label class="fld" for="kfService">Services (séparés par des virgules)</label>
          <input type="text" id="kfService" placeholder="billing, notifier" />
        </div>
        <div style="flex:1;min-width:160px;">
          <label class="fld" for="kfPrefix">Préfixe de topic</label>
          <input type="text" id="kfPrefix" placeholder="orders." />
        </div>
        <div style="min-width:140px;">
          <label class="fld" for="kfGroup">Topics</label>
          <select id="kfGroup"><option value="auto">Auto</option><option value="prefix">Par famille</option><option value="none">Un par un</option></select>
        </div>
        <div style="padding-top:24px;">
          <button type="button" class="btn btn-primary" onclick="runKafkaFlow()">Afficher</button>
        </div>
      </div>
      <div id="kfResult" style="margin-top:14px;"></div>
    </section>
    <section id="secPortfolioTrends" style="display:none;">
      <h2><span>Tendances multi-audits</span> <button type="button" class="btn" onclick="loadPortfolioTrends()">Actualiser</button></h2>
      <div id="portfolioTrends" class="row-inline" style="gap:14px;flex-wrap:wrap;"></div>
    </section>
  </div>

  <div id="panelWizard" class="panel" role="tabpanel">
    <section>
      <h2>Nouvelle analyse — Mode Express &amp; Avancé</h2>
      <div id="wizStepper" class="stepper" aria-label="Progression du wizard">
        <div class="stepper-item" id="stepInd1">1. Cible</div>
        <div class="stepper-item ready" id="stepInd2">2. Intention métier</div>
        <div class="stepper-item" id="stepInd3">3. Exécution &amp; Livrables</div>
      </div>
      <div id="wizIntentCards" class="intent-grid" role="group" aria-label="Choisir le type d'analyse">
        <button type="button" class="intent-card active" data-intent="all-in-one" onclick="selectWizardIntent('all-in-one')">
          <strong>Dossier complet <span class="pill pill-ok">Recommandé</span></strong>
          <span class="muted">Audit CAT + Architecture applicative (DAA) + Auto-DAT C4 + Exploitation (DEX) + Flux Kafka + Word &amp; HTML</span>
        </button>
        <button type="button" class="intent-card" data-intent="express" onclick="selectWizardIntent('express')">
          <strong>Synthèse CODIR / CAT</strong>
          <span class="muted">Pré-audit rapide + rapport exécutif Word prêt pour comité</span>
        </button>
        <button type="button" class="intent-card" data-intent="docs" onclick="selectWizardIntent('docs')">
          <strong>Documentation vivante</strong>
          <span class="muted">Pré-audit + Auto-DAT arc42 qualifié avec diagrammes C4</span>
        </button>
        <button type="button" class="intent-card" data-intent="portfolio" onclick="selectWizardIntent('portfolio')">
          <strong>Portefeuille SI</strong>
          <span class="muted">Dossier multi-dépôts : tous les documents de chaque projet, vues transverses Kafka et système</span>
        </button>
      </div>
      <div class="wizard-steps">
        <div class="step-box">
          <h3>Étape 1 — Cible</h3>
          <label class="fld" for="wizPresetProj">Réutiliser un projet déjà analysé (optionnel)</label>
          <select id="wizPresetProj" onchange="applyWizardPreset(this.value)"><option value="">— Nouveau projet —</option></select>
          <label class="fld" for="wizSource">Chemin local (dépôt ou dossier multi-dépôts) ou URL Git</label>
          <div class="row-inline" style="gap:6px;">
            <input type="text" id="wizSource" list="recentSources" oninput="updateWizardStepper()" placeholder="C:\\repos\\mon-app ou https://github.com/org/repo" style="flex:1;" />
            <button type="button" class="btn" onclick="inspectWizardSource()" title="Détecter la stack ou les sous-dépôts">Détecter</button>
          </div>
          <datalist id="recentSources"></datalist>
          <div id="wizSourceBadge" style="margin-top:8px;font-size:0.82rem;"></div>

          <details id="wizAdvancedDetails" class="wiz-adv">
            <summary>Options avancées (branche, packs YAML, VAP/DAT, Octopus)</summary>
            <label class="fld" for="wizRef">Branche / Tag / Commit (optionnel)</label>
            <input type="text" id="wizRef" placeholder="main" />
            <label class="fld" for="wizOutSubdir">Sous-dossier dans audit-output (optionnel)</label>
            <input type="text" id="wizOutSubdir" placeholder="mon-projet" />
            <label class="fld" for="wizVapDocs">Dossiers VAP / DAT externes (1 chemin par ligne)</label>
            <textarea id="wizVapDocs" rows="2" placeholder="C:\\docs\\VAP-projet.docx"></textarea>
            <label class="fld" for="wizMode">Workflow technique</label>
            <select id="wizMode" onchange="toggleWizardModeOpts()">
              <option value="all-in-one">Dossier complet : Audit + DAA + Auto-DAT + DEX + Kafka (recommandé)</option>
              <option value="pre-audit+specs">Audit + Spécifications + Dossier unifié</option>
              <option value="pre-audit">Pré-audit d'architecture (Phases 1–3 + DOCX/HTML)</option>
              <option value="pre-audit+dat">Pré-audit + DAT arc42 qualifié (Auto-DAT)</option>
              <option value="dat">Générer DAT arc42 seul (Auto-DAT Engine)</option>
              <option value="spec-discover">Découverte Spécifications fonctionnelles &amp; techniques</option>
              <option value="portfolio">Portefeuille SI multi-dépôts (documents par projet, Kafka, système)</option>
            </select>
            <label id="wizSpecsWrap" style="display:flex;align-items:center;gap:6px;margin-top:8px;font-size:0.82rem;">
              <input type="checkbox" id="wizWithSpecs" /> Rédiger aussi la spécification (dossier complet seulement)
            </label>
            <div id="wizDatOpts" style="display:none;margin-top:8px;padding:8px;border:1px dashed var(--border);border-radius:6px;">
              <label class="fld" for="wizOctopusSnap" style="margin-top:0;">Snapshot Octopus JSON/YAML (optionnel, offline)</label>
              <input type="text" id="wizOctopusSnap" placeholder="C:\\snapshots\\octopus.json" />
              <label style="display:flex;align-items:center;gap:6px;margin-top:6px;font-size:0.82rem;">
                <input type="checkbox" id="wizStrictMode" /> Mode strict (--strict : interdit les faits sans preuve)
              </label>
            </div>
            <label class="fld" for="wizAudience">Format Word (.docx)</label>
            <select id="wizAudience">
              <option value="full">Dossier technique complet (13 sections)</option>
              <option value="executive">Synthèse exécutive CODIR / CAT (concise)</option>
            </select>
            <label class="fld" for="wizPackStrategy">Sélection des packs</label>
            <select id="wizPackStrategy" onchange="togglePackBoxes()">
              <option value="auto">Automatique selon le code détecté (--packs auto)</option>
              <option value="default">Socle standard uniquement (35 exigences STD-001..035)</option>
              <option value="all" id="wizPackAllOpt">Tous les packs (60 exigences)</option>
              <option value="custom">Sélection personnalisée</option>
            </select>
            <div id="wizPackCustom" class="pack-chips" style="display:none;"></div>
            <div style="margin-top:10px;" class="row-inline">
              <button type="button" class="btn" onclick="previewRecommendedPacks()">Prévisualiser packs auto</button>
              <label id="wizExecWrap" style="font-size:0.82rem;display:none;">
                <input type="checkbox" id="wizAllowExec" /> Outils externes isolés (--allow-exec)
              </label>
            </div>
            <div id="wizPackPreview" style="margin-top:8px;font-size:0.82rem;color:var(--muted);"></div>
          </details>
        </div>

        <div class="step-box">
          <h3>Étape 2 — Exécution &amp; Livrables</h3>
          <button type="button" class="btn btn-primary" id="btnStartJob" onclick="startAuditJob()">Lancer l'analyse</button>
          <div id="jobStatusTxt" style="margin-top:10px;font-weight:600;font-size:0.9rem;">En attente de lancement.</div>
          <div class="progress-wrap"><div class="progress-bar" id="jobProgress"></div></div>
          <pre class="logbox" id="jobLogs">Les journaux d'exécution apparaîtront ici.</pre>
          <div id="jobLinks" class="row-inline" style="margin-top:10px;"></div>
        </div>
      </div>
    </section>
    <section>
      <h2><span>Historique récent des jobs</span> <button type="button" class="btn" onclick="loadJobsHistory()">Actualiser</button></h2>
      <div id="jobsHistoryWrap"><p class="muted">Chargement de l'historique...</p></div>
    </section>
  </div>

  <div id="panelReview" class="panel" role="tabpanel">
    <section>
      <h2>
        <span>Instruction des exigences, indices AUTO &amp; DAT</span>
        <span class="chip-group" role="group" aria-label="Mode d'instruction">
          <button type="button" class="chip-btn active" id="rvModeAudit" onclick="setReviewMode('audit')">Exigences Audit</button>
          <button type="button" class="chip-btn" id="rvModeDat" onclick="setReviewMode('dat')">Divergences &amp; ADR DAT</button>
        </span>
      </h2>
      <div id="rvAuditWrap">
      <div class="row-inline">
        <div style="flex:2;min-width:220px;">
          <label class="fld" for="rvAudit">Audit</label>
          <select id="rvAudit" onchange="onReviewAuditSelect(this.value)"></select>
        </div>
        <div style="flex:1;min-width:160px;">
          <label class="fld" for="rvReviewer">Relecteur</label>
          <input type="text" id="rvReviewer" placeholder="Nom / rôle" oninput="saveReviewer()" />
        </div>
        <div style="padding-top:24px;" class="row-inline">
          <button type="button" class="btn" id="btnRvBatchConfirm" onclick="runBatchConfirm()" title="Confirmer tous les éléments ouverts en un lot">Confirmer le lot</button>
          <button type="button" class="btn" id="btnRvUndo" onclick="undoLastDecision()" disabled title="Annuler la dernière décision">Annuler</button>
          <button type="button" class="btn" id="btnRvExportYaml" onclick="exportReviewYaml()" title="Exporter human-review.yml">Exporter YAML</button>
          <button type="button" class="btn" id="btnRvRegen" onclick="regenerateDeliverables()">Regénérer les livrables</button>
        </div>
      </div>
      <div id="rvHead" class="rv-head" style="margin-top:14px;"></div>
      <div class="toolbar" style="margin-top:14px;">
        <input type="text" id="rvSearch" placeholder="Filtrer par ID, titre ou domaine..." oninput="setReviewSearch(this.value)" style="flex:1;min-width:200px;" />
        <div id="rvFilterChips" class="chip-group" role="group" aria-label="Filtrer la file d'instruction">
          <button type="button" class="chip-btn active" data-rv-filter="all" onclick="setReviewFilter('all')">Tous</button>
          <button type="button" class="chip-btn" data-rv-filter="open" onclick="setReviewFilter('open')">À traiter</button>
          <button type="button" class="chip-btn" data-rv-filter="cat" onclick="setReviewFilter('cat')">Bloquantes CAT</button>
          <button type="button" class="chip-btn" data-rv-filter="findings" onclick="setReviewFilter('findings')">Indices AUTO</button>
        </div>
      </div>
      <div class="rv-grid">
        <div class="q-list" id="rvQueue" role="listbox" aria-label="File d'instruction"></div>
        <div id="rvCard" class="rv-card" aria-live="polite"><p class="muted">Choisissez un audit pour commencer.</p></div>
      </div>
      <p class="muted" style="margin-top:10px;">Ordre : exigences bloquantes CAT, puis criticité, puis indices AUTO. Raccourcis : ↑/k précédent · ↓/j suivant · C conforme · P partiel · N non conforme · A non applicable · V valider · E écarter · S passer.</p>
      </div>
      <div id="rvDatWrap" style="display:none;">
        <div class="row-inline" style="margin-bottom:12px;">
          <div style="flex:2;min-width:220px;">
            <label class="fld" for="rvDatSelect">Instantané DAT (<code>dat-knowledge.json</code>)</label>
            <select id="rvDatSelect" onchange="loadDatReview(this.value)"></select>
          </div>
          <div style="padding-top:24px;">
            <button type="button" class="btn" onclick="loadDatReview(document.getElementById('rvDatSelect').value)">Actualiser</button>
          </div>
        </div>
        <div id="rvDatSummary" class="muted" style="margin-bottom:10px;"></div>
        <div id="rvDatList"></div>
      </div>
    </section>
  </div>

  <div id="panelDat" class="panel" role="tabpanel">
    <section>
      <h2><span>Gouvernance des mappings Git ↔ Fournisseur de déploiement (Octopus)</span> <button type="button" class="btn" onclick="loadDatMappings()">Actualiser</button></h2>
      <div class="step-box" style="margin-bottom:14px;">
        <h3>Proposer un mapping explicite (aucune déduction par similarité de nom)</h3>
        <div class="row-inline">
          <div style="flex:1;min-width:150px;"><label class="fld" for="mapCompId">Component ID</label><input type="text" id="mapCompId" placeholder="order-service" /></div>
          <div style="min-width:120px;"><label class="fld" for="mapProvider">Fournisseur</label><input type="text" id="mapProvider" value="octopus" /></div>
          <div style="flex:1;min-width:180px;"><label class="fld" for="mapInstanceUrl">Instance URL</label><input type="text" id="mapInstanceUrl" placeholder="https://octopus.corp.local" /></div>
          <div style="min-width:120px;"><label class="fld" for="mapSpaceId">Space ID</label><input type="text" id="mapSpaceId" placeholder="Spaces-1" /></div>
          <div style="min-width:130px;"><label class="fld" for="mapProjectId">Project ID</label><input type="text" id="mapProjectId" placeholder="Projects-42" /></div>
          <div style="padding-top:24px;"><button type="button" class="btn btn-primary" onclick="proposeDatMapping()">Proposer</button></div>
        </div>
      </div>
      <div id="datMappingsTable"><p class="muted">Chargement des mappings...</p></div>
    </section>
    <section>
      <h2>Comparer deux instantanés DAT dans le temps</h2>
      <div class="row-inline">
        <div style="flex:1;min-width:220px;"><label class="fld" for="datCmpBase">DAT Baseline</label><select id="datCmpBase"></select></div>
        <div style="flex:1;min-width:220px;"><label class="fld" for="datCmpCurr">DAT Courant</label><select id="datCmpCurr"></select></div>
        <div style="padding-top:24px;"><button type="button" class="btn btn-primary" onclick="runDatCompare()">Comparer DAT</button></div>
      </div>
      <div id="datCmpResult" style="margin-top:14px;"></div>
    </section>
  </div>

  <div id="panelPacks" class="panel" role="tabpanel">
    <section>
      <h2>Catalogue modulaire des packs YAML</h2>
      <div id="packsTableWrap"></div>
    </section>
  </div>

  <div id="panelIntegrations" class="panel" role="tabpanel">
    <section>
      <h2>Connecter Gemini, Claude, ChatGPT, Codex &amp; Argos Supervisor</h2>
      <div class="row-inline" style="margin-bottom:12px;">
        <div style="min-width:180px;">
          <label class="fld" for="intProfile">Profil d’autorisation</label>
          <select id="intProfile" onchange="loadIntegrations()">
            <option value="read-only">read-only (recommandé)</option>
            <option value="full">full (active --allow-exec isolé)</option>
          </select>
        </div>
        <div style="flex:1;min-width:240px;">
          <label class="fld" for="intHttpUrl">URL Streamable HTTP (ChatGPT / mode HTTP)</label>
          <input type="text" id="intHttpUrl" value="http://127.0.0.1:8090/mcp" onchange="loadIntegrations()" />
        </div>
        <div style="padding-top:24px;">
          <button type="button" class="btn btn-primary" onclick="loadIntegrations()">Actualiser</button>
        </div>
      </div>
      <div id="intClientTabs" class="chip-group" style="margin-bottom:14px;" role="group" aria-label="Choisir un assistant IA">
        <button type="button" class="chip-btn active" data-int-client="all" onclick="setIntClientTab('all')">Tous &amp; Tout-en-un</button>
        <button type="button" class="chip-btn" data-int-client="gemini" onclick="setIntClientTab('gemini')">Gemini CLI</button>
        <button type="button" class="chip-btn" data-int-client="antigravity" onclick="setIntClientTab('antigravity')">Antigravity</button>
        <button type="button" class="chip-btn" data-int-client="claude" onclick="setIntClientTab('claude')">Claude Code / Desktop</button>
        <button type="button" class="chip-btn" data-int-client="chatgpt" onclick="setIntClientTab('chatgpt')">ChatGPT (HTTP)</button>
        <button type="button" class="chip-btn" data-int-client="codex" onclick="setIntClientTab('codex')">Codex CLI</button>
        <button type="button" class="chip-btn" data-int-client="kex-anharness" onclick="setIntClientTab('kex-anharness')">Argos Supervisor</button>
      </div>
      <div id="intAllInOne" class="step-box" style="margin-bottom:16px;"></div>
      <div id="intGrid" class="grid"></div>
      <div id="kexProbeBox" class="step-box" style="margin-top:16px;display:none;">
        <h3>Vérifier le raccordement à Argos Supervisor</h3>
        <div class="row-inline">
          <div style="flex:2;min-width:220px;">
            <label class="fld" for="kexUrl">Adresse d'Argos Supervisor</label>
            <input type="text" id="kexUrl" value="http://127.0.0.1:8081" />
          </div>
          <div style="flex:2;min-width:220px;">
            <label class="fld" for="kexKey">Clé API d'Argos Supervisor (<code>KEX_AGENT_API_KEY</code>, non enregistrée)</label>
            <input type="password" id="kexKey" autocomplete="off" />
          </div>
        </div>
        <div class="row-inline" style="margin-top:10px;">
          <button type="button" class="btn btn-primary" id="kexProbeBtn" onclick="probeKex(false)">Vérifier</button>
          <button type="button" class="btn" id="kexImportBtn" onclick="probeKex(true)">Proposer les compétences à Argos Supervisor</button>
        </div>
        <div id="kexProbeResult" role="status" aria-live="polite" style="margin-top:10px;"></div>
      </div>
      <div id="intApplyBox" class="step-box" style="margin-top:16px;">
        <h3>Appliquer directement la configuration dans un dossier local</h3>
        <div class="row-inline">
          <div style="min-width:170px;">
            <label class="fld" for="intClientApply">Client cible</label>
            <select id="intClientApply">
              <option value="all">Tous (Gemini + Antigravity + Claude + Codex + ChatGPT)</option>
              <option value="gemini">Gemini CLI</option>
              <option value="antigravity">Antigravity</option>
              <option value="claude">Claude Code</option>
              <option value="codex">Codex CLI</option>
              <option value="chatgpt">ChatGPT bundle</option>
            </select>
          </div>
          <div style="min-width:150px;">
            <label class="fld" for="intScope">Portée</label>
            <select id="intScope">
              <option value="project">Projet (dossier local)</option>
              <option value="user">Profil utilisateur (~/.gemini, ~/.claude…)</option>
            </select>
          </div>
          <div style="flex:2;min-width:220px;">
            <label class="fld" for="intTargetDir">Dossier cible du projet</label>
            <input type="text" id="intTargetDir" placeholder="C:\\repos\\mon-projet" />
          </div>
        </div>
        <div class="row-inline" style="margin-top:10px;">
          <label style="font-size:0.84rem;">
            <input type="checkbox" id="intWriteInstr" checked /> Écrire aussi les instructions système (<code>GEMINI.md</code>, <code>CLAUDE.md</code>, <code>AGENTS.md</code>)
          </label>
          <button type="button" class="btn" onclick="applyIntegrationSetup(true)">Prévisualiser (dry-run)</button>
          <button type="button" class="btn btn-primary" onclick="applyIntegrationSetup(false)">Appliquer</button>
        </div>
        <div id="intApplyResult" style="margin-top:10px;"></div>
      </div>
    </section>
  </div>
  <div id="panelPortfolio" class="panel" role="tabpanel">
    <section>
      <h2><span>Vue consolidée Portefeuille SI</span> <button type="button" class="btn" onclick="refreshPortfolio()">Actualiser</button></h2>
      <div id="siPortfolioKpi" class="kpi-row"></div>
      """ + views_toolbar("si") + """
      <div id="siPortfolioMatrix"></div>
    </section>
    <section>
      <h2>
        <span>Cartographie Kafka Transverse</span>
        <select id="siKafkaSelect" onchange="selectPortfolioKafka(this.value)" style="width:auto;min-width:220px;display:none;" aria-label="Sélectionner une cartographie Kafka"></select>
      </h2>
      <div id="siKafkaBody"></div>
    </section>
    <section>
      <h2><span>System Landscape &amp; Bases de Données Partagées</span></h2>
      <div id="siSystemBody"></div>
    </section>
    <section id="secSiTrends" style="display:none;">
      <h2><span>Tendances multi-audits</span> <button type="button" class="btn" onclick="loadPortfolioTrends()">Actualiser</button></h2>
      <div id="siPortfolioTrends" class="row-inline" style="gap:14px;flex-wrap:wrap;"></div>
    </section>
  </div>
</main>
<div id="projectHubOverlay" class="hub-overlay" role="dialog" aria-modal="true" aria-label="Fiche Projet Unifiée" onclick="if(event.target===this)closeProjectHub()">
  <div id="projectHubModal" class="hub-modal">
    <div class="hub-head">
      <div>
        <h3 id="hubTitle">Projet</h3>
        <div id="hubMeta" style="font-size:0.82rem;opacity:0.9;"></div>
      </div>
      <div class="row-inline">
        <button type="button" class="btn btn-primary" id="hubBtnReview" style="display:none;">Passer en Instruction</button>
        <button type="button" class="btn" onclick="closeProjectHub()">Fermer (Échap)</button>
      </div>
    </div>
    <div id="hubTabs" class="hub-tabs" role="tablist"></div>
    <div id="hubBody" class="hub-body"></div>
  </div>
</div>
<div id="cmdPalette" class="cmd-overlay" role="dialog" aria-modal="true" aria-label="Palette de commandes" onclick="if(event.target===this)closeCmdPalette()">
  <div class="cmd-box">
    <div class="row-inline" style="justify-content:space-between;">
      <strong>Navigation rapide &amp; actions</strong>
      <button type="button" class="btn" onclick="closeCmdPalette()">Échap</button>
    </div>
    <input type="text" id="cmdPaletteInput" placeholder="Aller vers un onglet, projet, pack YAML ou action..." oninput="renderCmdPalette()" style="margin-top:8px;" />
    <div id="cmdPaletteList" class="cmd-list"></div>
  </div>
</div>
<div id="toasts" aria-live="polite"></div>

<script>
const STUDIO_BOOT = __STUDIO_BOOT_JSON__;
""" + VIEWS_JS + """

function escHtml(s) {
  return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}
const TAB_HASH = {
  panelGallery: 'gallery', panelPortfolio: 'portfolio', panelWizard: 'wizard', panelReview: 'review',
  panelDat: 'dat', panelPacks: 'packs', panelIntegrations: 'integrations'
};
const HASH_TAB = {
  gallery: 'panelGallery', portfolio: 'panelPortfolio', wizard: 'panelWizard', review: 'panelReview',
  dat: 'panelDat', packs: 'panelPacks', integrations: 'panelIntegrations'
};
function syncUrlHash(panelId) {
  const slug = TAB_HASH[panelId] || 'gallery';
  let h = '#' + slug;
  if (panelId === 'panelGallery' && GAL_VIEW && (GAL_VIEW.mode || GAL_VIEW.shape)) { const now = GAL_VIEW.resolved(); h += '&vue=' + now.mode + '&affichage=' + now.shape; }
  if (panelId === 'panelReview' && RV.path) h += '&audit=' + encodeURIComponent(RV.path);
  if (location.hash !== h) history.replaceState(null, '', h);
}
function showTab(panelId, btn, skipHash) {
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab-btn').forEach(b => { b.classList.remove('active'); b.setAttribute('aria-selected', 'false'); });
  const target = document.getElementById(panelId);
  if (target) target.classList.add('active');
  const tabBtn = btn || document.querySelector('.tab-btn[aria-controls="' + panelId + '"]');
  if (tabBtn) { tabBtn.classList.add('active'); tabBtn.setAttribute('aria-selected', 'true'); }
  if (!skipHash) syncUrlHash(panelId);
}
function readSharedArgosTheme() {
  const match = /(?:^|;\\s*)argos_theme=([^;]*)/.exec(document.cookie || '');
  return match && (match[1] === 'light' || match[1] === 'dark') ? match[1] : null;
}
function applyDarkMode(isDark) {
  document.body.classList.toggle('dark-mode', Boolean(isDark));
  document.documentElement.setAttribute('data-theme', isDark ? 'dark' : 'light');
  const btn = document.getElementById('btnDarkMode');
  if (btn) {
    btn.textContent = isDark ? 'Mode clair' : 'Mode sombre';
    btn.setAttribute('aria-pressed', isDark ? 'true' : 'false');
  }
}
function toggleDarkMode() {
  const next = !document.body.classList.contains('dark-mode');
  applyDarkMode(next);
  document.cookie = 'argos_theme=' + (next ? 'dark' : 'light') + '; path=/; max-age=31536000; SameSite=Lax';
  try { localStorage.setItem('myarchitec-dark-mode', next ? '1' : '0'); } catch (e) {}
}
function toast(msg, isErr) {
  const box = document.getElementById('toasts');
  const el = document.createElement('div');
  el.className = 'toast' + (isErr ? ' err' : '');
  el.setAttribute('role', isErr ? 'alert' : 'status');
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => el.remove(), isErr ? 7000 : 3500);
}
async function copyTextSafe(txt, okMsg) {
  if (!txt) return;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(txt);
    } else {
      const ta = document.createElement('textarea');
      ta.value = txt;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
    }
    toast(okMsg || 'Copié dans le presse-papiers.');
  } catch (e) {
    toast('Copie impossible automatiquement.', true);
  }
}
function setTabBadge(id, val, showAlways) {
  const el = document.getElementById(id);
  if (!el) return;
  if (!val && !showAlways) { el.classList.remove('show'); el.textContent = ''; return; }
  el.textContent = String(val);
  el.classList.add('show');
}
function badgeForCat(v) {
  if (!v) return '<span class="pill pill-muted">Specs uniquement</span>';
  if (v === 'NO-GO CAT') return '<span class="pill pill-bad">NO-GO CAT</span>';
  if (v === 'GO SOUS RÉSERVE CAT') return '<span class="pill pill-warn">GO SOUS RÉSERVE CAT</span>';
  if (v === 'NON STATUABLE CAT') return '<span class="pill pill-nv">NON STATUABLE CAT</span>';
  return '<span class="pill pill-ok">GO CAT</span>';
}

let GALLERY_PROJECTS = [];
let GAL_FILTER = 'all';
let GAL_LIST = [];
let GAL_VIEW = null;
let SI_VIEW = null;

function renderPortfolioKpi(projects) {
  const wrap = document.getElementById('portfolioKpi');
  const audits = projects.filter(p => p.kind === 'audit');
  const specsCount = projects.length - audits.length;
  const openItems = audits.reduce((acc, p) => acc + Number(p.review_open_count || 0), 0);
  const blocking = audits.filter(p => p.cat_verdict === 'NO-GO CAT' || p.cat_verdict === 'NON STATUABLE CAT').length;
  const scored = audits.filter(p => typeof p.maturity_score === 'number');
  const avgScore = scored.length ? (scored.reduce((a, p) => a + p.maturity_score, 0) / scored.length).toFixed(1) : '—';
  setTabBadge('badgeGallery', projects.length, projects.length > 0);
  setTabBadge('badgeReview', openItems > 0 ? openItems : '', false);
  if (!projects.length) { wrap.innerHTML = ''; return; }
  wrap.innerHTML = ''
    + '<div class="kpi-card"><div class="k-val">' + audits.length + (specsCount ? ' + ' + specsCount + ' specs' : '') + '</div><div class="k-lbl">Dossiers publiés</div></div>'
    + '<div class="kpi-card"><div class="k-val">' + (avgScore === '—' ? '—' : avgScore + '/100') + '</div><div class="k-lbl">Maturité moyenne</div></div>'
    + '<div class="kpi-card"><div class="k-val">' + blocking + '</div><div class="k-lbl">Dossiers NO-GO / Non statuables</div></div>'
    + '<div class="kpi-card"><div class="k-val">' + openItems + '</div><div class="k-lbl">Éléments à instruire</div></div>';
}
function setGalleryFilter(f) {
  GAL_FILTER = f || 'all';
  document.querySelectorAll('#galFilterChips .chip-btn').forEach(b => b.classList.toggle('active', b.dataset.galFilter === GAL_FILTER));
  applyGalleryFilters();
}
function computeNextAction(p) {
  if (p.results_rel_path && Number(p.review_open_count || 0) > 0) {
    return p.review_open_count + ' élément(s) à instruire';
  }
  if (p.results_rel_path && !p.exec_docx_rel) {
    return 'Générer la synthèse CODIR (.docx)';
  }
  if (p.kafka_html_rel) {
    return 'Consulter la topologie Kafka';
  }
  if (p.dat_html_rel) {
    return 'Consulter l’Auto-DAT C4';
  }
  return 'Dossier prêt à diffuser';
}

function applyGalleryFilters() {
  const grid = document.getElementById('galleryGrid');
  const secCmp = document.getElementById('secCompare');
  const secKf = document.getElementById('secKafkaFlow');
  if (secCmp) secCmp.style.display = GALLERY_PROJECTS.length ? '' : 'none';
  if (secKf) secKf.style.display = GALLERY_PROJECTS.length ? '' : 'none';
  if (!GALLERY_PROJECTS.length) {
    document.getElementById('galBar').style.display = 'none';
    grid.innerHTML = '<div class="empty-guide">'
      + '<div class="step-box"><h3>1. Analyser un dépôt</h3><p class="muted">Lancez un dossier complet (Audit CAT + DAA + Auto-DAT + DEX + Kafka) en 1 clic depuis un chemin local ou une URL Git.</p><button type="button" class="btn btn-primary" onclick="showTab(\\'panelWizard\\');selectWizardIntent(\\'all-in-one\\')">Analyser un dépôt</button></div>'
      + '<div class="step-box"><h3>2. Cartographier un portefeuille SI</h3><p class="muted">Pointez un dossier contenant plusieurs dépôts pour générer Kafka Transverse et System Landscape (bases partagées).</p><button type="button" class="btn" onclick="showTab(\\'panelWizard\\');selectWizardIntent(\\'portfolio\\')">Cartographier le SI</button></div>'
      + '<div class="step-box"><h3>3. Connecter un assistant IA</h3><p class="muted">Configurez Gemini CLI, Claude Code, Codex ou ChatGPT sur ce serveur MCP en une commande.</p><button type="button" class="btn" onclick="showTab(\\'panelIntegrations\\')">Connecter IA</button></div>'
      + '</div>';
    return;
  }
  const q = (document.getElementById('galSearch')?.value || '').trim().toLowerCase();
  const sortKey = document.getElementById('galSort')?.value || 'date-desc';
  const lang = document.getElementById('galLang')?.value || '';
  let list = GALLERY_PROJECTS.filter(p => {
    if (GAL_FILTER === 'GO' && p.cat_verdict !== 'GO CAT') return false;
    if (GAL_FILTER === 'RESERVE' && p.cat_verdict !== 'GO SOUS RÉSERVE CAT') return false;
    if (GAL_FILTER === 'NOGO' && p.cat_verdict !== 'NO-GO CAT' && p.cat_verdict !== 'NON STATUABLE CAT') return false;
    if (GAL_FILTER === 'OPEN' && !(Number(p.review_open_count || 0) > 0)) return false;
    if (lang && !(p.languages || []).some(x => x.name === lang)) return false;
    if (!q) return true;
    const hay = [p.project, p.audit_id, p.cat_verdict, p.rel_dir, p.audit_date, (p.source_segments || []).join('/'), p.application, p.stack].concat((p.languages || []).map(x => x.name), p.frameworks || []).filter(Boolean).join(' ').toLowerCase();
    return hay.includes(q);
  });
  list.sort((a, b) => {
    if (sortKey === 'score-asc') return (a.maturity_score ?? 999) - (b.maturity_score ?? 999);
    if (sortKey === 'score-desc') return (b.maturity_score ?? -1) - (a.maturity_score ?? -1);
    if (sortKey === 'open-desc') return (b.review_open_count || 0) - (a.review_open_count || 0);
    if (sortKey === 'name-asc') return String(a.project || '').localeCompare(String(b.project || ''));
    return String(b.audit_date || '').localeCompare(String(a.audit_date || ''));
  });
  GAL_LIST = list.map(pvItem);
  GAL_VIEW.render();
}
function galleryRow(item, mode) {
  const p = item.p;
  const key = p.results_rel_path || p.dat_json_rel || p.rel_dir;
  const openN = Number(p.review_open_count || 0);
  const review = p.results_rel_path ? '<button type="button" class="btn" data-review="' + escHtml(p.results_rel_path) + '">Instruire</button>'
    : (p.dat_json_rel ? '<button type="button" class="btn" data-dat-review="' + escHtml(p.dat_json_rel) + '">Instruire DAT</button>' : '');
  const where = mode === 'repertoires' ? '' : item.path.slice(0, -1).join('/');
  return [
    '<strong>' + escHtml(p.project) + '</strong>' + (p.audit_date ? ' <span class="muted">' + escHtml(p.audit_date) + '</span>' : '') + (where ? '<div class="muted">' + escHtml(where) + '</div>' : ''),
    pvLanguages(p) + (p.stack ? '<div class="muted">' + escHtml(p.stack) + '</div>' : ''),
    escHtml(p.score_display || (typeof p.maturity_score === 'number' ? p.maturity_score.toFixed(1) + '/100' : '—')),
    badgeForCat(p.cat_verdict),
    p.kind === 'audit' ? escHtml(p.findings_critical) + ' / ' + escHtml(p.findings_high) : '—',
    openN || '—',
    '<div class="row-inline" style="gap:4px;"><button type="button" class="btn btn-primary" data-open-hub="' + escHtml(key) + '">Ouvrir</button>' + review + '</div>'
  ];
}
function galleryCard(item, mode) {
    const p = item.p;
    const projKey = p.results_rel_path || p.dat_json_rel || p.rel_dir;
    const primary = [
      '<button type="button" class="btn btn-primary" data-open-hub="' + escHtml(projKey) + '">Ouvrir le dossier</button>'
    ];
    if (p.results_rel_path) {
      const openN = Number(p.review_open_count || 0);
      primary.push('<button type="button" class="btn" data-review="' + escHtml(p.results_rel_path) + '">Instruire' + (openN > 0 ? ' (' + openN + ')' : '') + '</button>');
    } else if (p.dat_json_rel) {
      primary.push('<button type="button" class="btn" data-dat-review="' + escHtml(p.dat_json_rel) + '">Instruire DAT</button>');
    }
    const secondary = [];
    if (p.synthesis_html_rel) primary.push('<a class="btn" target="_blank" href="/reports/' + encodeURI(p.synthesis_html_rel) + '">Synthèse d’une page</a>');
    if (p.html_rel) secondary.push('<a class="btn" target="_blank" href="/reports/' + encodeURI(p.html_rel) + '">' + (p.kind === 'dat' ? 'Ouvrir DAT (nouvel onglet)' : 'Portail HTML (nouvel onglet)') + '</a>');
    if (p.daa_html_rel) secondary.push('<a class="btn" target="_blank" href="/reports/' + encodeURI(p.daa_html_rel) + '">Architecture applicative</a>');
    if (p.daa_docx_rel) secondary.push('<a class="btn" href="/reports/' + encodeURI(p.daa_docx_rel) + '">Architecture applicative (.docx)</a>');
    if (p.dex_html_rel) secondary.push('<a class="btn" target="_blank" href="/reports/' + encodeURI(p.dex_html_rel) + '">Dossier d’exploitation</a>');
    if (p.dex_docx_rel) secondary.push('<a class="btn" href="/reports/' + encodeURI(p.dex_docx_rel) + '">Dossier d’exploitation (.docx)</a>');
    if (p.dat_html_rel && p.dat_html_rel !== p.html_rel) secondary.push('<a class="btn" target="_blank" href="/reports/' + encodeURI(p.dat_html_rel) + '">Auto-DAT HTML</a>');
    if (p.kafka_html_rel) secondary.push('<a class="btn" target="_blank" href="/reports/' + encodeURI(p.kafka_html_rel) + '">Flux Kafka HTML</a>');
    if (p.dat_docx_rel) secondary.push('<a class="btn" href="/reports/' + encodeURI(p.dat_docx_rel) + '">Architecture technique (.docx)</a>');
    if (p.docx_rel) secondary.push('<a class="btn" href="/reports/' + encodeURI(p.docx_rel) + '">Word complet (.docx)</a>');
    if (p.exec_docx_rel) secondary.push('<a class="btn" href="/reports/' + encodeURI(p.exec_docx_rel) + '">Synthèse CODIR (.docx)</a>');
    else if (p.results_rel_path) secondary.push('<button type="button" class="btn" data-exec-dir="' + escHtml(p.rel_dir) + '">Générer Synthèse CODIR</button>');
    if (p.specs_html_rel && p.specs_html_rel !== p.html_rel) secondary.push('<a class="btn" target="_blank" href="/reports/' + encodeURI(p.specs_html_rel) + '">Specs HTML</a>');
    if (p.results_rel_path) secondary.push('<button type="button" class="btn" data-jira="' + escHtml(p.results_rel_path) + '">Export Jira CSV</button>');
    secondary.push('<button type="button" class="btn" data-copy-proj="' + escHtml(projKey) + '">Copier résumé Markdown</button>');
    const score = p.kind === 'audit'
      ? (p.score_display || (p.maturity_score.toFixed(1) + '/100 (' + p.maturity_level_fr + ')'))
      : (p.score_display || 'Dossier Spécifications');
    const openPill = p.review_open_count > 0 ? ' <span class="pill pill-warn">' + p.review_open_count + ' à instruire</span>' : '';
    const artifacts = [];
    if (p.kind === 'audit') artifacts.push('Audit');
    if (p.specs_html_rel) artifacts.push('Specs');
    if (p.daa_html_rel) artifacts.push('DAA');
    if (p.dex_html_rel) artifacts.push('DEX');
    if (p.dat_html_rel || p.dat_json_rel) artifacts.push('DAT arc42' + (p.dat_completeness ? ' · ' + p.dat_completeness : ''));
    if (p.kafka_present) artifacts.push('Kafka');
    if (p.argos_present) artifacts.push('ARGOS');
    const artHtml = artifacts.length ? '<div class="art-chips">' + artifacts.map(a => '<span class="art-chip">' + escHtml(a) + '</span>').join('') + '</div>' : '';
    const nextAction = '<div class="next-action-chip">Prochaine action : ' + escHtml(computeNextAction(p)) + '</div>';
    const meta = p.kind === 'audit'
      ? ('ID : ' + p.audit_id + ' · Date : ' + (p.audit_date || '-') + ' · Critiques : ' + p.findings_critical + ' · Élevés : ' + p.findings_high)
      : ('Dossier : ' + p.rel_dir + (p.dat_divergences_count ? ' · Divergences : ' + p.dat_divergences_count : ''));
    const topBadge = p.kind === 'dat'
      ? ('<span class="pill ' + (p.dat_completeness === 'COMPLETE' ? 'pill-ok' : (p.dat_completeness === 'NEEDS_REVIEW' ? 'pill-bad' : 'pill-warn')) + '">DAT ' + escHtml(p.dat_completeness || 'PARTIAL') + '</span>')
      : badgeForCat(p.cat_verdict);
    return '<article class="card"><div class="card-head"><h3>' + escHtml(p.project) + '</h3>' + topBadge + '</div>'
      + '<div style="font-weight:700;">' + escHtml(score) + openPill + '</div>'
      + artHtml
      + nextAction
      + '<div class="muted">' + escHtml(meta) + '</div>'
      + ((p.languages || []).length ? '<div class="muted">' + pvLanguages(p) + (p.stack ? ' · ' + escHtml(p.stack) : '') + '</div>' : '')
      + (mode !== 'repertoires' && item.path.length > 1 ? '<div class="muted" style="overflow-wrap:anywhere;">' + escHtml(item.path.join('/')) + '</div>' : '')
      + '<div class="row-inline" style="margin-top:6px;">' + primary.join('')
      + '<details class="menu-more"><summary class="btn">Plus ▾</summary><div class="menu-more-panel">' + secondary.join('') + '</div></details>'
      + '</div></article>';
}
function fillLanguageFilter() {
  const sel = document.getElementById('galLang');
  const names = [...new Set(GALLERY_PROJECTS.flatMap(p => (p.languages || []).map(x => x.name)))].sort(pvName);
  const prev = sel.value;
  sel.innerHTML = '<option value="">Tous les langages</option>' + names.map(n => '<option value="' + escHtml(n) + '">Contient ' + escHtml(n) + '</option>').join('');
  sel.value = names.includes(prev) ? prev : '';
  sel.style.display = names.length > 1 ? '' : 'none';
}
function renderGallery(projects) {
  GALLERY_PROJECTS = projects || [];
  fillLanguageFilter();
  const baseSel = document.getElementById('cmpBase');
  const currSel = document.getElementById('cmpCurr');
  renderPortfolioKpi(GALLERY_PROJECTS);
  applyGalleryFilters();
  const datItems = GALLERY_PROJECTS.filter(p => p.dat_json_rel);
  setTabBadge('badgeDat', datItems.length, datItems.length > 0);
  const datOpts = datItems.map(p => '<option value="' + escHtml(p.dat_json_rel) + '">' + escHtml(p.project + ' (' + (p.dat_completeness || 'DAT') + ')') + '</option>').join('');
  const dbSel = document.getElementById('datCmpBase');
  const dcSel = document.getElementById('datCmpCurr');
  if (dbSel && dcSel) {
    dbSel.innerHTML = datOpts || '<option value="">Aucun DAT</option>';
    dcSel.innerHTML = datOpts || '<option value="">Aucun DAT</option>';
    if (datItems.length > 1) dbSel.selectedIndex = 1;
  }
  const rvDatSel = document.getElementById('rvDatSelect');
  if (rvDatSel) {
    const prevD = rvDatSel.value;
    rvDatSel.innerHTML = '<option value="">— Choisir un DAT —</option>' + datOpts;
    if (prevD) rvDatSel.value = prevD;
  }
  const presetSel = document.getElementById('wizPresetProj');
  if (presetSel) {
    presetSel.innerHTML = '<option value="">— Nouveau projet —</option>'
      + GALLERY_PROJECTS.map(p => '<option value="' + escHtml(p.rel_dir) + '">' + escHtml(p.project + ' (' + p.rel_dir + ')') + '</option>').join('');
  }
  if (!GALLERY_PROJECTS.length) {
    baseSel.innerHTML = '';
    currSel.innerHTML = '';
    document.getElementById('rvAudit').innerHTML = '<option value="">Aucun audit</option>';
    return;
  }
  const auditItems = GALLERY_PROJECTS.filter(p => p.results_rel_path);
  const opts = auditItems.map(p => '<option value="' + escHtml(p.results_rel_path) + '">' + escHtml(p.project + ' (' + (p.audit_date || p.audit_id) + ')') + '</option>').join('');
  baseSel.innerHTML = opts;
  currSel.innerHTML = opts;
  if (auditItems.length > 1) baseSel.selectedIndex = 1;
  document.getElementById('kfProject').innerHTML = GALLERY_PROJECTS.map(p => '<option value="' + escHtml(p.rel_dir) + '">' + escHtml(p.project + ' (' + p.rel_dir + ')') + '</option>').join('');
  const rvSel = document.getElementById('rvAudit');
  const prev = rvSel.value;
  rvSel.innerHTML = '<option value="">— Choisir un audit —</option>' + opts;
  if (prev) rvSel.value = prev;
}
function copyProjectSummary(key) {
  const p = GALLERY_PROJECTS.find(x => (x.results_rel_path || x.rel_dir) === key);
  if (!p) return;
  const md = [
    '*' + p.project + '* — ' + (p.cat_verdict || 'Spécifications'),
    p.kind === 'audit' ? ('Score : ' + (p.score_display || p.maturity_score + '/100') + ' | Critiques : ' + p.findings_critical + ' | Élevés : ' + p.findings_high + ' | À instruire : ' + (p.review_open_count || 0)) : ('Dossier : ' + p.rel_dir),
    p.audit_date ? ('Date : ' + p.audit_date + ' · ID : ' + (p.audit_id || '-')) : ''
  ].filter(Boolean).join('\\n');
  copyTextSafe(md, 'Résumé Markdown copié pour Slack / Teams.');
}
async function refreshGallery() {
  const resp = await fetch('/api/projects');
  const data = await resp.json();
  renderGallery(data.projects || []);
  refreshPortfolio();
}
let PORTFOLIO_DATA = STUDIO_BOOT.portfolio || null;
let PORTFOLIO_KAFKA_IDX = 0;

function portfolioRow(item, mode) {
  const p = item.p;
  const scoreTxt = p.kind === 'audit' && typeof p.maturity_score === 'number'
    ? (p.score_display || (p.maturity_score.toFixed(1) + '/100'))
    : (p.score_display || p.maturity_level_fr || p.kind);
  const nvTxt = p.kind === 'audit' ? (Number(p.not_verifiable_rate || 0).toFixed(1) + ' %') : '—';
  const datTxt = p.dat_html_rel
    ? '<a class="btn" style="padding:3px 7px;font-size:0.76rem;" target="_blank" href="/reports/' + escHtml(p.dat_html_rel) + '">' + escHtml(p.dat_completeness || 'DAT') + '</a>'
    : (p.dat_completeness ? '<span class="pill pill-muted">' + escHtml(p.dat_completeness) + '</span>' : '<span class="muted">—</span>');
  const kfTxt = p.kafka_html_rel
    ? '<a class="btn" style="padding:3px 7px;font-size:0.76rem;" target="_blank" href="/reports/' + escHtml(p.kafka_html_rel) + '">Flux HTML</a>'
    : (p.kafka_present ? '<span class="pill pill-ok">Oui</span>' : '<span class="muted">—</span>');
  const links = [];
  if (p.html_rel) links.push('<a class="btn" style="padding:3px 7px;font-size:0.76rem;" target="_blank" href="/reports/' + escHtml(p.html_rel) + '">Audit</a>');
  if (p.exec_docx_rel) links.push('<a class="btn" style="padding:3px 7px;font-size:0.76rem;" href="/reports/' + escHtml(p.exec_docx_rel) + '">CODIR</a>');
  else if (p.docx_rel) links.push('<a class="btn" style="padding:3px 7px;font-size:0.76rem;" href="/reports/' + escHtml(p.docx_rel) + '">Word</a>');
  if (p.specs_html_rel) links.push('<a class="btn" style="padding:3px 7px;font-size:0.76rem;" target="_blank" href="/reports/' + escHtml(p.specs_html_rel) + '">Specs</a>');
  return [
    '<strong>' + escHtml(p.project) + '</strong><div class="muted">' + escHtml(mode === 'repertoires' ? (p.audit_date || '') : item.path.slice(0, -1).join('/') || p.audit_date || p.rel_dir) + '</div>',
    pvLanguages(p),
    escHtml(scoreTxt),
    badgeForCat(p.cat_verdict),
    (p.kind === 'audit' ? (escHtml(p.findings_critical) + ' / ' + escHtml(p.findings_high)) : '—'),
    (p.kind === 'audit' ? escHtml(p.actions_p0 || 0) : '—'),
    escHtml(nvTxt),
    datTxt,
    kfTxt,
    '<div class="row-inline" style="gap:4px;">' + (links.join('') || '<span class="muted">—</span>') + '</div>'
  ];
}

function renderPortfolio(data) {
  PORTFOLIO_DATA = data || { kpis: {}, projects: [], kafka_landscapes: [], system_landscapes: [] };
  const k = PORTFOLIO_DATA.kpis || {};
  const projects = PORTFOLIO_DATA.projects || [];
  const kls = PORTFOLIO_DATA.kafka_landscapes || [];
  const sls = PORTFOLIO_DATA.system_landscapes || [];
  const landscapesTotal = kls.length + sls.length;
  setTabBadge('badgePortfolio', landscapesTotal || projects.length, (landscapesTotal || projects.length) > 0);

  const kpiWrap = document.getElementById('siPortfolioKpi');
  if (kpiWrap) {
    const avgTxt = typeof k.avg_maturity === 'number' ? (k.avg_maturity.toFixed(1) + '/100') : '—';
    const nvTxt = typeof k.avg_not_verifiable_rate === 'number' ? (k.avg_not_verifiable_rate.toFixed(1) + ' %') : '0 %';
    kpiWrap.innerHTML = [
      { v: k.audits_total || 0, l: 'Projets audités' },
      { v: avgTxt, l: 'Maturité moyenne' },
      { v: (k.go_count || 0) + ' / ' + (k.reserve_count || 0) + ' / ' + (k.nogo_count || 0), l: 'GO / Réserve / NO-GO' },
      { v: (k.critical_total || 0) + ' / ' + (k.high_total || 0), l: 'Critiques / Élevés' },
      { v: k.p0_actions_total || 0, l: 'Actions P0' },
      { v: nvTxt, l: 'Hors code moyen' },
      { v: landscapesTotal, l: 'Cartographies SI' },
    ].map(x => '<div class="kpi-card"><div class="k-val">' + escHtml(x.v) + '</div><div class="k-lbl">' + escHtml(x.l) + '</div></div>').join('');
  }

  const matWrap = document.getElementById('siPortfolioMatrix');
  if (matWrap) {
    if (!projects.length) {
      document.getElementById('siBar').style.display = 'none';
      matWrap.innerHTML = '<p class="muted">Aucun livrable projet détecté dans ce dossier de rapports. Lancez un audit ou un dossier depuis l’onglet <strong>Nouvel Audit</strong>.</p>';
    } else {
      SI_VIEW.render();
    }
  }

  const kfSel = document.getElementById('siKafkaSelect');
  if (kfSel) {
    if (kls.length > 1) {
      kfSel.style.display = 'inline-block';
      kfSel.innerHTML = kls.map((kl, idx) => '<option value="' + idx + '">' + escHtml(kl.name) + '</option>').join('');
      if (PORTFOLIO_KAFKA_IDX >= kls.length) PORTFOLIO_KAFKA_IDX = 0;
      kfSel.value = String(PORTFOLIO_KAFKA_IDX);
    } else {
      kfSel.style.display = 'none';
      PORTFOLIO_KAFKA_IDX = 0;
    }
  }
  renderPortfolioKafka(kls[PORTFOLIO_KAFKA_IDX] || null);
  renderPortfolioSystem(sls);
}

function selectPortfolioKafka(idx) {
  PORTFOLIO_KAFKA_IDX = Number(idx) || 0;
  const kls = (PORTFOLIO_DATA && PORTFOLIO_DATA.kafka_landscapes) || [];
  renderPortfolioKafka(kls[PORTFOLIO_KAFKA_IDX] || null);
}

function renderPortfolioKafka(kl) {
  const wrap = document.getElementById('siKafkaBody');
  if (!wrap) return;
  if (!kl) {
    const cmd = 'myarchitec kafka-landscape <dossier_repos> --out ./audit-output/_portfolio/kafka';
    wrap.innerHTML = '<div class="muted">Aucune cartographie Kafka transverse (<code>kafka-landscape.json</code>) détectée dans ce répertoire.</div>'
      + '<pre class="ev" style="margin-top:8px;">' + escHtml(cmd) + '</pre>';
    return;
  }
  const s = kl.summary || {};
  const kpiHtml = '<div class="kpi-row">' + [
    { v: s.topics ?? 0, l: 'Topics' },
    { v: s.consumer_groups ?? 0, l: 'Groupes conso.' },
    { v: s.applications ?? 0, l: 'Applications' },
    { v: s.unresolved ?? 0, l: 'Non résolus' },
    { v: s.orphans ?? 0, l: 'Orphelins' },
    { v: kl.findings_count ?? 0, l: 'Constats' },
  ].map(x => '<div class="kpi-card"><div class="k-val">' + escHtml(x.v) + '</div><div class="k-lbl">' + escHtml(x.l) + '</div></div>').join('') + '</div>';

  const links = [];
  if (kl.rel_html) links.push('<a class="btn btn-primary" target="_blank" href="/reports/' + escHtml(kl.rel_html) + '">Ouvrir Topologie HTML</a>');
  if (kl.rel_docx) links.push('<a class="btn" href="/reports/' + escHtml(kl.rel_docx) + '">Synthèse Word (.docx)</a>');
  if (kl.rel_md) links.push('<a class="btn" target="_blank" href="/reports/' + escHtml(kl.rel_md) + '">Markdown (.md)</a>');
  if (kl.rel_mmd) links.push('<a class="btn" target="_blank" href="/reports/' + escHtml(kl.rel_mmd) + '">Mermaid (.mmd)</a>');
  if (kl.rel_dot) links.push('<a class="btn" href="/reports/' + escHtml(kl.rel_dot) + '">Graphviz (.dot)</a>');

  const iframeHtml = kl.rel_html
    ? '<div style="margin-top:12px;"><iframe id="siKafkaIframe" title="Topologie Kafka Transverse" src="/reports/' + escHtml(kl.rel_html) + '" style="width:100%;height:560px;border:1px solid var(--border);border-radius:8px;background:#fff;"></iframe></div>'
    : '';

  const findings = kl.top_findings || [];
  const findingsHtml = findings.length
    ? '<details style="margin-top:12px;"><summary style="cursor:pointer;font-weight:700;">Principaux constats Kafka (' + findings.length + ')</summary><ul style="margin-top:8px;">'
      + findings.map(f => '<li><strong>' + escHtml(f.id || 'KAFKA') + '</strong> <span class="pill pill-muted">' + escHtml(f.severity) + '</span> — ' + escHtml(f.title || f.message) + '</li>').join('')
      + '</ul></details>'
    : '';

  wrap.innerHTML = kpiHtml + '<div class="row-inline" style="margin-top:10px;">' + links.join('') + '</div>' + iframeHtml + findingsHtml;
}

function renderPortfolioSystem(sls) {
  const wrap = document.getElementById('siSystemBody');
  if (!wrap) return;
  if (!sls || !sls.length) {
    const cmd = 'myarchitec system-landscape <dossier_repos> --out ./audit-output/_portfolio/system';
    wrap.innerHTML = '<div class="muted">Aucune cartographie système multi-dépôts (<code>system-landscape.json</code>) détectée.</div>'
      + '<pre class="ev" style="margin-top:8px;">' + escHtml(cmd) + '</pre>';
    return;
  }
  wrap.innerHTML = sls.map(sl => {
    const s = sl.summary || {};
    const kpiHtml = '<div class="kpi-row">' + [
      { v: s.repositories_count ?? 0, l: 'Dépôts' },
      { v: s.applications_count ?? 0, l: 'Applications' },
      { v: s.edges_count ?? 0, l: 'Dépendances' },
      { v: s.shared_datastores_count ?? (sl.shared_datastores || []).length, l: 'BDD partagées' },
      { v: s.findings_count ?? (sl.findings || []).length, l: 'Constats' },
    ].map(x => '<div class="kpi-card"><div class="k-val">' + escHtml(x.v) + '</div><div class="k-lbl">' + escHtml(x.l) + '</div></div>').join('') + '</div>';
    const links = [];
    if (sl.rel_html) links.push('<a class="btn btn-primary" target="_blank" href="/reports/' + escHtml(sl.rel_html) + '">Vue système (HTML)</a>');
    if (sl.rel_docx) links.push('<a class="btn" href="/reports/' + escHtml(sl.rel_docx) + '">Vue système (.docx)</a>');
    if (sl.rel_md) links.push('<a class="btn" target="_blank" href="/reports/' + escHtml(sl.rel_md) + '">Rapport Markdown (.md)</a>');
    if (sl.rel_mmd) links.push('<a class="btn" target="_blank" href="/reports/' + escHtml(sl.rel_mmd) + '">Diagramme Mermaid (.mmd)</a>');
    if (sl.rel_json) links.push('<a class="btn" target="_blank" href="/reports/' + escHtml(sl.rel_json) + '">JSON brut</a>');
    const shared = sl.shared_datastores || [];
    const sharedHtml = shared.length
      ? '<table style="margin-top:10px;"><thead><tr><th>Base / Datastore partagé</th><th>Applications concernées</th></tr></thead><tbody>'
        + shared.map(d => '<tr><td><strong>' + escHtml(d.datastore || d.name || '') + '</strong></td><td>' + escHtml((d.applications || []).join(', ')) + '</td></tr>').join('')
        + '</tbody></table>'
      : '<p class="muted" style="margin-top:8px;">Aucune base de données partagée détectée.</p>';
    const onto = sl.domain_ontology || {};
    const ontoConcepts = onto.canonical_concepts || [];
    const ontoAmbig = onto.ambiguous_candidates || [];
    const ontoSum = onto.summary || {};
    let ontoHtml = '';
    if (ontoConcepts.length || ontoAmbig.length) {
      const synCount = Number(sl.synonyms_count || 0);
      const aiCount = Number(sl.ai_proposals_count || 0);
      const synBadge = synCount > 0 ? ' <span class="pill pill-ok">' + synCount + ' synonyme(s) YAML</span>' : '';
      const aiBadge = aiCount > 0 ? ' <span class="pill pill-warn">' + aiCount + ' proposition(s) IA</span>' : '';
      const oKpis = '<div class="kpi-row" style="margin-top:8px;">' + [
        { v: ontoConcepts.length, l: 'Concepts alignés' },
        { v: ontoSum.cross_language_concepts_count ?? ontoConcepts.filter(c => c.cross_language).length, l: 'Inter-langages' },
        { v: ontoSum.concept_drifts_count ?? (onto.drift_findings || []).length, l: 'Dérives de type' },
        { v: ontoSum.boilerplate_filtered_count ?? 0, l: 'Boilerplate filtré' },
        { v: ontoAmbig.length, l: 'Paires à arbitrer' },
      ].map(x => '<div class="kpi-card"><div class="k-val">' + escHtml(x.v) + '</div><div class="k-lbl">' + escHtml(x.l) + '</div></div>').join('') + '</div>';
      const relJ = escHtml(sl.rel_json || '');
      const cRows = ontoConcepts.map(c => {
        const qual = String(c.qualification || 'INFERRED');
        const qCls = qual === 'VALIDATED' ? 'pill-ok' : (qual === 'CONFLICT' ? 'pill-bad' : 'pill-warn');
        const langBadge = c.cross_language ? ' <span class="pill pill-ok">Polyglotte</span>' : '';
        const drifts = c.field_divergences || [];
        const driftTxt = drifts.length ? '<div style="color:#B45309;font-size:0.78rem;margin-top:2px;">Dérive : ' + escHtml(drifts.map(d => d.field + ' (' + d.left.type + ' vs ' + d.right.type + ')').slice(0, 3).join(', ')) + '</div>' : '';
        const chOrF = ((c.shared_channels || []).concat((c.shared_fields || []).slice(0, 4))).join(', ') || '—';
        const cid = escHtml(c.concept_id || '');
        const actions = sl.rel_json
          ? '<div class="row-inline" style="gap:4px;flex-wrap:wrap;">'
            + '<button type="button" class="btn" style="padding:3px 7px;font-size:0.74rem;" onclick="submitOntologyDecision(\\'' + relJ + '\\', \\'' + cid + '\\', \\'validated\\', false)">Valider</button>'
            + (qual === 'INFERRED' ? '<button type="button" class="btn" style="padding:3px 7px;font-size:0.74rem;" onclick="submitOntologyDecision(\\'' + relJ + '\\', \\'' + cid + '\\', \\'validated\\', true)">Valider + Synonyme</button>' : '')
            + '<button type="button" class="btn" style="padding:3px 7px;font-size:0.74rem;" onclick="submitOntologyDecision(\\'' + relJ + '\\', \\'' + cid + '\\', \\'contested\\', false)">Contester</button>'
            + (qual !== 'INFERRED' ? '<button type="button" class="btn" style="padding:3px 7px;font-size:0.74rem;" onclick="submitOntologyDecision(\\'' + relJ + '\\', \\'' + cid + '\\', \\'pending\\', false)">Réinitialiser</button>' : '')
            + '</div>'
          : '<span class="muted">—</span>';
        return '<tr>'
          + '<td><strong>' + escHtml(c.canonical_name) + '</strong> <span class="muted">(' + cid + ')</span>' + driftTxt + '</td>'
          + '<td>' + escHtml((c.applications || []).join(', ')) + '<div class="muted">' + escHtml((c.languages || []).join(' / ')) + langBadge + '</div></td>'
          + '<td>' + escHtml(c.score) + '</td>'
          + '<td>' + escHtml(chOrF) + '</td>'
          + '<td><span class="pill ' + qCls + '">' + escHtml(qual) + '</span></td>'
          + '<td>' + actions + '</td>'
          + '</tr>';
      }).join('');
      const cTable = ontoConcepts.length
        ? '<table style="margin-top:8px;"><thead><tr><th>Concept canonique</th><th>Applications &amp; Langages</th><th>Score</th><th>Canaux / Champs</th><th>Statut</th><th>Revue humaine</th></tr></thead><tbody>' + cRows + '</tbody></table>'
        : '<p class="muted">Aucun concept aligné au-dessus du seuil de confiance automatique.</p>';
      const ambigDet = ontoAmbig.length
        ? '<details style="margin-top:8px;"><summary style="cursor:pointer;font-weight:600;">Paires ambiguës à arbitrer (' + ontoAmbig.length + ')</summary><ul style="margin-top:6px;">'
          + ontoAmbig.slice(0, 15).map((a, idx) => {
              const pid = escHtml(a.pair_id || ('AMB-' + String(idx + 1).padStart(3, '0')));
              const ai = a.ai_proposal || null;
              const aiHtml = ai ? '<div style="font-size:0.8rem;margin:3px 0;"><span class="pill pill-warn">Proposition IA : ' + escHtml(ai.verdict || '') + '</span> ' + escHtml(ai.rationale || '') + '</div>' : '';
              const pStatus = a.review_status === 'contested' ? ' <span class="pill pill-bad">Écartée</span>' : '';
              const pBtns = sl.rel_json
                ? ' <span class="row-inline" style="gap:4px;display:inline-flex;margin-left:6px;">'
                  + '<button type="button" class="btn" style="padding:2px 6px;font-size:0.72rem;" onclick="submitAmbiguousDecision(\\'' + relJ + '\\', \\'' + pid + '\\', \\'validated\\', true)">Fusionner + Synonyme</button>'
                  + '<button type="button" class="btn" style="padding:2px 6px;font-size:0.72rem;" onclick="submitAmbiguousDecision(\\'' + relJ + '\\', \\'' + pid + '\\', \\'validated\\', false)">Valider</button>'
                  + '<button type="button" class="btn" style="padding:2px 6px;font-size:0.72rem;" onclick="submitAmbiguousDecision(\\'' + relJ + '\\', \\'' + pid + '\\', \\'contested\\', false)">Écarter</button>'
                  + '</span>'
                : '';
              return '<li style="margin-bottom:6px;"><strong>' + escHtml(a.left.app + ':' + a.left.name) + '</strong> ↔ <strong>' + escHtml(a.right.app + ':' + a.right.name) + '</strong> (score ' + escHtml(a.score) + ' · champs : ' + escHtml((a.shared_fields || []).slice(0, 5).join(', ') || '—') + ')' + pStatus + pBtns + aiHtml + '</li>';
            }).join('')
          + '</ul></details>'
        : '';
      ontoHtml = '<div class="si-ontology-box" style="margin-top:14px;padding-top:12px;border-top:1px solid var(--border);">'
        + '<h4 style="margin:0 0 6px 0;">Ontologie &amp; Concepts Métier Partagés (Java ↔ .NET / Python)' + synBadge + aiBadge + '</h4>'
        + oKpis + cTable + ambigDet + '</div>';
    }
    return '<div class="card" style="margin-bottom:12px;"><div class="card-head"><h3>' + escHtml(sl.name) + '</h3><div class="row-inline">' + links.join('') + '</div></div>' + kpiHtml + sharedHtml + ontoHtml + '</div>';
  }).join('');
}

async function submitOntologyDecision(relJson, conceptId, decision, saveSynonym = false) {
  if (!relJson || !conceptId) return;
  const reviewer = (document.getElementById('rvReviewer')?.value || '').trim();
  try {
    const resp = await fetch('/api/portfolio/ontology/decision', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ rel_json: relJson, concept_id: conceptId, decision, reviewer, save_synonym: !!saveSynonym })
    });
    const res = await resp.json();
    if (!resp.ok) {
      toast(res.message || 'Erreur lors de la mise à jour du concept.', true);
      return;
    }
    if (res.portfolio) renderPortfolio(res.portfolio);
    const lbl = decision === 'validated' ? (saveSynonym ? 'validé + synonyme enregistré' : 'validé') : (decision === 'contested' ? 'contesté' : 'réinitialisé');
    toast('Concept ' + conceptId + ' ' + lbl + '.');
  } catch (e) {
    toast('Erreur réseau lors de la revue d’ontologie.', true);
  }
}

async function submitAmbiguousDecision(relJson, pairId, decision, saveSynonym = false) {
  if (!relJson || !pairId) return;
  const reviewer = (document.getElementById('rvReviewer')?.value || '').trim();
  try {
    const resp = await fetch('/api/portfolio/ontology/decision', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ rel_json: relJson, pair_id: pairId, decision, reviewer, save_synonym: !!saveSynonym })
    });
    const res = await resp.json();
    if (!resp.ok) {
      toast(res.message || 'Erreur lors de l’arbitrage de la paire.', true);
      return;
    }
    if (res.portfolio) renderPortfolio(res.portfolio);
    const lbl = decision === 'validated' ? (saveSynonym ? 'fusionnée + synonyme enregistré' : 'fusionnée') : 'écartée';
    toast('Paire ' + pairId + ' ' + lbl + '.');
  } catch (e) {
    toast('Erreur réseau lors de l’arbitrage de la paire.', true);
  }
}

async function refreshPortfolio() {
  try {
    const resp = await fetch('/api/portfolio');
    if (!resp.ok) return;
    const data = await resp.json();
    renderPortfolio(data);
  } catch (e) {
    toast('Impossible d’actualiser le Portefeuille SI.', true);
  }
}
let ARCH_DIFF_MERMAID = '';
async function runCompare() {
  const b = document.getElementById('cmpBase').value;
  const c = document.getElementById('cmpCurr').value;
  const outEl = document.getElementById('cmpResult');
  if (!b || !c) { outEl.innerHTML = '<p>Sélectionnez deux audits à comparer.</p>'; return; }
  if (b === c) { outEl.innerHTML = '<p>Choisissez deux audits différents : la baseline et l’audit courant sont identiques.</p>'; return; }
  const resp = await fetch('/api/compare', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ baseline_rel_path: b, current_rel_path: c })
  });
  const data = await resp.json();
  if (!resp.ok) { outEl.innerHTML = '<p style="color:#991B1B;">' + escHtml(data.message || data.error) + '</p>'; return; }
  const md = data.maturity_delta || {};
  const rd = data.requirements_diff || {};
  const fd = data.findings_diff || {};
  const ad = data.architecture_diff || null;
  const sign = (md.score_delta || 0) > 0 ? '+' : '';
  const basePct = Math.max(0, Math.min(100, Number(md.baseline_score || 0)));
  const currPct = Math.max(0, Math.min(100, Number(md.current_score || 0)));
  let archHtml = '';
  if (ad && ad.summary) {
    const as = ad.summary;
    ARCH_DIFF_MERMAID = ad.mermaid || '';
    const pills = [
      { l: 'API', v: '+' + (as.endpoints_added || 0) + ' / -' + (as.endpoints_removed || 0) },
      { l: 'Topics', v: '+' + (as.topics_added || 0) + ' / -' + (as.topics_removed || 0) },
      { l: 'Tables SQL', v: String(as.tables_changed || 0) },
      { l: 'Graphe AKM v2', v: '+' + (as.nodes_added || 0) + '/-' + (as.nodes_removed || 0) + ' nœuds' },
      { l: 'Dérives ontologie', v: '+' + (as.concept_drifts_new || 0) + ' / -' + (as.concept_drifts_resolved || 0) },
    ].map(x => '<div class="kpi-card"><div class="k-val">' + escHtml(x.v) + '</div><div class="k-lbl">' + escHtml(x.l) + '</div></div>').join('');
    const sd = ad.surfaces_diff || {};
    const gd = ad.graph_diff || {};
    const od = (ad.landscape_diff || {}).ontology_diff || {};
    archHtml = '<div class="card" style="margin-top:12px;">'
      + '<div class="card-head"><h3>Delta architectural (Graphe AKM v2, API, Kafka, SQL &amp; Ontologie)</h3>'
      + (ARCH_DIFF_MERMAID ? '<button type="button" class="btn" onclick="copyTextSafe(ARCH_DIFF_MERMAID, &quot;Mermaid diff copié.&quot;)">Copier le Mermaid diff</button>' : '')
      + '</div><div class="kpi-row">' + pills + '</div>'
      + compareTable('Endpoints ajoutés', ((sd.endpoints || {}).added || []), x => ['+ ' + x.name, x.evidence || ''])
      + compareTable('Endpoints supprimés', ((sd.endpoints || {}).removed || []), x => ['- ' + x.name, x.evidence || ''])
      + compareTable('Topics / messages ajoutés', ((sd.messages || {}).added || []), x => ['+ ' + x.name, x.evidence || ''])
      + compareTable('Topics / messages supprimés', ((sd.messages || {}).removed || []), x => ['- ' + x.name, x.evidence || ''])
      + compareTable('Tables SQL modifiées', sd.tables || [], x => [x.table || '', (x.kind || '') + (x.detail ? ' — ' + x.detail : '')])
      + compareTable('Nœuds graphe AKM v2 ajoutés', (gd.added_nodes || []).slice(0, 20), x => [x.kind || '', x.label || x.id || ''])
      + compareTable('Nœuds graphe AKM v2 supprimés', (gd.removed_nodes || []).slice(0, 20), x => [x.kind || '', x.label || x.id || ''])
      + compareTable('Nouvelles dérives ontologie (SL-CONCEPT-DRIFT)', od.drifts_new || [], x => [x.subject || '', x.message || ''])
      + (ARCH_DIFF_MERMAID ? '<details style="margin-top:8px;"><summary style="cursor:pointer;font-weight:600;">Schéma Mermaid diff visuel</summary><pre style="max-height:280px;overflow:auto;">' + escHtml(ARCH_DIFF_MERMAID) + '</pre></details>' : '')
      + '</div>';
  }
  outEl.innerHTML = '<div class="step-box"><strong>Delta maturité :</strong> ' + sign + (md.score_delta || 0) + ' pts (' + (md.baseline_score || 0) + ' → ' + (md.current_score || 0) + ') · '
    + '<strong>Améliorées :</strong> ' + (rd.improved || []).length + ' · <strong>Régressées :</strong> ' + (rd.regressed || []).length
    + ' · <strong>Constats résolus :</strong> ' + (fd.resolved || []).length + ' · <strong>Nouveaux :</strong> ' + (fd.new || []).length
    + '<div class="cmp-bars"><div><div class="muted">Baseline : ' + basePct + '/100</div><div class="cmp-bar-wrap"><div class="cmp-bar-fill" style="width:' + basePct + '%;opacity:0.6;"></div></div></div>'
    + '<div><div class="muted">Courant : ' + currPct + '/100</div><div class="cmp-bar-wrap"><div class="cmp-bar-fill" style="width:' + currPct + '%;"></div></div></div></div></div>'
    + archHtml
    + compareTable('Exigences régressées', rd.regressed || [], r => [r.req_id, r.baseline_status + ' → ' + r.current_status])
    + compareTable('Exigences améliorées', rd.improved || [], r => [r.req_id, r.baseline_status + ' → ' + r.current_status])
    + compareTable('Nouveaux constats', fd.new || [], f => [f.finding_id, f.title + ' (' + f.severity + ')'])
    + compareTable('Constats résolus', fd.resolved || [], f => [f.finding_id, f.title + ' (' + f.severity + ')']);
}
async function runKafkaFlow() {
  const outEl = document.getElementById('kfResult');
  const dir = document.getElementById('kfProject').value;
  if (!dir) { outEl.innerHTML = '<p>Aucun projet.</p>'; return; }
  const q = new URLSearchParams({ rel_dir: dir, group: document.getElementById('kfGroup').value });
  document.getElementById('kfService').value.split(',').map(x => x.trim()).filter(Boolean).forEach(x => q.append('service', x));
  const prefix = document.getElementById('kfPrefix').value.trim();
  if (prefix) q.set('topic_prefix', prefix);
  const resp = await fetch('/api/kafka-flow?' + q.toString());
  const data = await resp.json();
  if (!resp.ok) { outEl.innerHTML = '<p style="color:#991B1B;">' + escHtml(data.message || data.error) + '</p>'; return; }
  const v = data.view || {};
  KF_MERMAID = data.mermaid || '';
  const rows = (data.edges || []).map(e => [e.service, e.kind === 'produces' ? 'produit' : (e.kind === 'consumes' ? 'consomme' : 'configure'), e.topic, (e.groups || []).join(', ')]);
  outEl.innerHTML = '<div class="step-box"><strong>' + (v.topics ?? (data.topics || []).length) + '</strong> topic(s)'
    + (v.of_topics ? ' sur ' + v.of_topics : '') + ' · <strong>' + (data.services || []).length + '</strong> service(s) · '
    + '<strong>' + (data.unresolved || []).length + '</strong> appel(s) non résolu(s)'
    + (v.note ? '<div class="muted">' + escHtml(v.note) + '</div>' : '') + '</div>'
    + (data.figure ? '<div class="kf-figure">' + data.figure + '</div>' : '')
    + '<div style="overflow-x:auto;"><table class="cmp-table"><thead><tr><th>Service</th><th>Sens</th><th>Topic</th><th>Groupes</th></tr></thead><tbody>'
    + rows.map(r => '<tr>' + r.map(c => '<td>' + escHtml(c) + '</td>').join('') + '</tr>').join('') + '</tbody></table></div>'
    + '<p><button type="button" class="btn" onclick="copyTextSafe(KF_MERMAID, &quot;Mermaid copié.&quot;)">Copier le Mermaid</button></p>'
    + '<details><summary>Source Mermaid</summary><pre style="max-height:320px;overflow:auto;">' + escHtml(KF_MERMAID) + '</pre></details>';
}
let KF_MERMAID = '';
function compareTable(title, rows, cols) {
  if (!rows.length) return '';
  return '<table class="cmp-table"><thead><tr><th colspan="2">' + escHtml(title) + ' (' + rows.length + ')</th></tr></thead><tbody>'
    + rows.map(r => { const c = cols(r); return '<tr><td>' + escHtml(c[0]) + '</td><td>' + escHtml(c[1]) + '</td></tr>'; }).join('')
    + '</tbody></table>';
}
async function exportProjectJira(resultsRelPath) {
  const resp = await fetch('/api/export-issues', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ results_rel_path: resultsRelPath, format: 'jira-csv' })
  });
  const data = await resp.json();
  if (resp.ok && data.download_url) {
    window.location.href = data.download_url;
  } else {
    toast(data.message || 'Échec export Jira CSV', true);
  }
}
async function buildExecDocx(relDir) {
  const resp = await fetch('/api/jobs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ mode: 'dossier', output_subdir: relDir, audience: 'executive' })
  });
  const data = await resp.json();
  if (resp.ok && data.job_id) {
    showTab('panelWizard');
    pollJob(data.job_id);
  } else {
    toast(data.message || 'Erreur lancement génération synthèse', true);
  }
}
function loadRecentSources() {
  const dl = document.getElementById('recentSources');
  if (!dl) return;
  try {
    const arr = JSON.parse(localStorage.getItem('myarchitec-recent-sources') || '[]');
    dl.innerHTML = Array.isArray(arr) ? arr.map(s => '<option value="' + escHtml(s) + '"></option>').join('') : '';
  } catch (e) { dl.innerHTML = ''; }
}
function saveRecentSource(src) {
  if (!src) return;
  try {
    const prev = JSON.parse(localStorage.getItem('myarchitec-recent-sources') || '[]');
    const next = [src].concat((Array.isArray(prev) ? prev : []).filter(x => x !== src)).slice(0, 8);
    localStorage.setItem('myarchitec-recent-sources', JSON.stringify(next));
    loadRecentSources();
  } catch (e) {}
}
function togglePackBoxes() {
  const v = document.getElementById('wizPackStrategy').value;
  document.getElementById('wizPackCustom').style.display = (v === 'custom') ? 'flex' : 'none';
}
let LAST_RECOMMENDED_PACKS = [];
function applyRecommendedPacks() {
  if (!LAST_RECOMMENDED_PACKS.length) return;
  document.getElementById('wizPackStrategy').value = 'custom';
  togglePackBoxes();
  const wanted = new Set(LAST_RECOMMENDED_PACKS);
  document.querySelectorAll('#wizPackCustom input[type="checkbox"]').forEach(cb => { cb.checked = wanted.has(cb.value); });
  toast('Packs recommandés appliqués en sélection personnalisée.');
}
async function previewRecommendedPacks() {
  const src = document.getElementById('wizSource').value.trim();
  const ref = document.getElementById('wizRef').value.trim();
  const box = document.getElementById('wizPackPreview');
  if (!src) { box.textContent = 'Saisissez un chemin ou URL Git à l’étape 1.'; return; }
  box.textContent = 'Analyse des packs recommandés en cours...';
  const resp = await fetch('/api/packs/recommend', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source_path: src, ref: ref || null })
  });
  const data = await resp.json();
  if (!resp.ok) { box.textContent = 'Erreur : ' + (data.message || data.error); return; }
  LAST_RECOMMENDED_PACKS = data.recommended_packs || [];
  box.innerHTML = 'Recommandés : ' + LAST_RECOMMENDED_PACKS.map(p => '<span class="pill pill-ok">' + escHtml(p) + '</span>').join(' ')
    + ' (' + data.requirements_count + ' exigences, ' + data.cat_blocking_count + ' CAT) '
    + (LAST_RECOMMENDED_PACKS.length ? '<button type="button" class="btn" style="padding:2px 8px;font-size:0.74rem;margin-left:6px;" onclick="applyRecommendedPacks()">Appliquer en sélection</button>' : '');
}
function selectWizardIntent(intent) {
  document.querySelectorAll('#wizIntentCards .intent-card').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.intent === intent);
  });
  const modeSel = document.getElementById('wizMode');
  const audSel = document.getElementById('wizAudience');
  if (!modeSel || !audSel) return;
  if (intent === 'all-in-one') {
    modeSel.value = 'all-in-one';
    audSel.value = 'full';
  } else if (intent === 'express') {
    modeSel.value = 'pre-audit';
    audSel.value = 'executive';
  } else if (intent === 'docs') {
    modeSel.value = 'pre-audit+dat';
    audSel.value = 'full';
  } else if (intent === 'portfolio') {
    modeSel.value = 'portfolio';
    audSel.value = 'full';
  }
  toggleWizardModeOpts();
  updateWizardStepper();
}
async function inspectWizardSource() {
  const src = (document.getElementById('wizSource')?.value || '').trim();
  const badge = document.getElementById('wizSourceBadge');
  if (!badge) return;
  if (!src) { badge.innerHTML = '<span class="muted">Saisissez un chemin local ou une URL Git.</span>'; return; }
  badge.innerHTML = '<span class="muted">Détection en cours…</span>';
  try {
    const r = await fetch('/api/source/inspect', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ source_path: src })
    });
    const d = await r.json();
    if (!d.exists) {
      badge.innerHTML = '<span class="pill pill-bad">' + escHtml(d.label || 'Chemin introuvable') + '</span>';
      return;
    }
    const cls = d.kind === 'portfolio_dir' ? 'pill-warn' : 'pill-ok';
    badge.innerHTML = '<span class="pill ' + cls + '">' + escHtml(d.label) + '</span>';
    if (d.kind === 'portfolio_dir') {
      selectWizardIntent('portfolio');
      const subEl = document.getElementById('wizOutSubdir');
      if (subEl && !subEl.value) subEl.value = '_portfolio';
      toast('Dossier multi-dépôts détecté : mode Portefeuille SI sélectionné.');
    }
  } catch (e) {
    badge.innerHTML = '<span class="pill pill-bad">Erreur lors de la détection.</span>';
  }
}

let HUB_PROJECT = null;
function openProjectHub(key) {
  const p = GALLERY_PROJECTS.find(x => (x.results_rel_path || x.dat_json_rel || x.rel_dir) === key);
  if (!p) return;
  HUB_PROJECT = p;
  document.getElementById('hubTitle').textContent = p.project;
  const scoreTxt = p.kind === 'audit' ? (p.score_display || (p.maturity_score.toFixed(1) + '/100')) : (p.score_display || p.kind);
  document.getElementById('hubMeta').textContent = (p.cat_verdict || 'Dossier') + ' · ' + scoreTxt + (p.audit_date ? ' · ' + p.audit_date : '');
  const btnRev = document.getElementById('hubBtnReview');
  if (p.results_rel_path || p.dat_json_rel) {
    btnRev.style.display = 'inline-block';
    btnRev.onclick = () => {
      closeProjectHub();
      if (p.results_rel_path) openReview(p.results_rel_path);
      else if (p.dat_json_rel) openDatReview(p.dat_json_rel);
    };
  } else {
    btnRev.style.display = 'none';
  }
  const tabs = [{ id: 'summary', label: 'Synthèse & Téléchargements' }];
  if (p.synthesis_html_rel) tabs.push({ id: 'synthesis', label: 'Synthèse d’une page', url: '/reports/' + encodeURI(p.synthesis_html_rel) });
  if (p.html_rel && p.kind === 'audit') tabs.push({ id: 'audit', label: 'Portail Audit', url: '/reports/' + encodeURI(p.html_rel) });
  if (p.specs_html_rel) tabs.push({ id: 'specs', label: 'Spécifications', url: '/reports/' + encodeURI(p.specs_html_rel) });
  if (p.daa_html_rel) tabs.push({ id: 'daa', label: 'Architecture applicative', url: '/reports/' + encodeURI(p.daa_html_rel) });
  if (p.dat_html_rel) tabs.push({ id: 'dat', label: 'Auto-DAT C4', url: '/reports/' + encodeURI(p.dat_html_rel) });
  if (p.dex_html_rel) tabs.push({ id: 'dex', label: 'Dossier d’exploitation', url: '/reports/' + encodeURI(p.dex_html_rel) });
  if (p.kafka_html_rel) tabs.push({ id: 'kafka', label: 'Flux Kafka', url: '/reports/' + encodeURI(p.kafka_html_rel) });
  if (p.index_rel || p.synthesis_docx_rel || p.dat_json_rel) tabs.push({ id: 'answers', label: 'Questions et réponses' });
  if (p.proposals_waiting != null) tabs.push({ id: 'proposals', label: 'Propositions de l\u2019IA' + (p.proposals_waiting ? ' (' + p.proposals_waiting + ')' : '') });
  window._HUB_TABS = tabs;
  document.getElementById('hubTabs').innerHTML = tabs.map((t, i) =>
    '<button type="button" class="hub-tab' + (i === 0 ? ' active' : '') + '" data-hub-tab="' + escHtml(t.id) + '" onclick="renderHubTab(\\'' + escHtml(t.id) + '\\')">' + escHtml(t.label) + '</button>'
  ).join('');
  renderHubTab('summary');
  document.getElementById('projectHubOverlay').classList.add('open');
}
function closeProjectHub() {
  const ov = document.getElementById('projectHubOverlay');
  if (ov) ov.classList.remove('open');
}
function renderHubTab(tabId) {
  const p = HUB_PROJECT;
  if (!p) return;
  document.querySelectorAll('#hubTabs .hub-tab').forEach(b => b.classList.toggle('active', b.dataset.hubTab === tabId));
  const body = document.getElementById('hubBody');
  if (tabId === 'answers') { renderAnswers(p.rel_dir); return; }
  if (tabId === 'proposals') { renderProposals(p.rel_dir); return; }
  const tab = (window._HUB_TABS || []).find(t => t.id === tabId);
  if (tab && tab.url) {
    body.innerHTML = '<div class="row-inline" style="margin-bottom:8px;justify-content:flex-end;"><a class="btn" target="_blank" href="' + tab.url + '">Ouvrir en plein écran ↗</a></div>'
      + '<iframe class="hub-iframe" title="' + escHtml(tab.label) + '" src="' + tab.url + '"></iframe>';
    return;
  }
  const dl = [];
  if (p.synthesis_html_rel) dl.push('<a class="btn btn-primary" target="_blank" href="/reports/' + encodeURI(p.synthesis_html_rel) + '">Synthèse d’une page</a>');
  if (p.synthesis_docx_rel) dl.push('<a class="btn btn-primary" href="/reports/' + encodeURI(p.synthesis_docx_rel) + '">Synthèse d’une page (.docx)</a>');
  if (p.news_docx_rel) dl.push('<a class="btn" href="/reports/' + encodeURI(p.news_docx_rel) + '">Quoi de neuf (.docx)</a>');
  if (p.questions_docx_rel) dl.push('<a class="btn" href="/reports/' + encodeURI(p.questions_docx_rel) + '">Questions ouvertes (.docx)</a>');
  if (p.exec_docx_rel) dl.push('<a class="btn btn-primary" href="/reports/' + encodeURI(p.exec_docx_rel) + '">Synthèse CODIR (.docx)</a>');
  if (p.docx_rel) dl.push('<a class="btn" href="/reports/' + encodeURI(p.docx_rel) + '">Rapport Audit complet (.docx)</a>');
  if (p.daa_docx_rel) dl.push('<a class="btn" href="/reports/' + encodeURI(p.daa_docx_rel) + '">Architecture applicative (.docx)</a>');
  if (p.dex_docx_rel) dl.push('<a class="btn" href="/reports/' + encodeURI(p.dex_docx_rel) + '">Dossier d’exploitation (.docx)</a>');
  if (p.dat_docx_rel) dl.push('<a class="btn" href="/reports/' + encodeURI(p.dat_docx_rel) + '">Architecture technique (.docx)</a>');
  if (p.specs_docx_rel) dl.push('<a class="btn" href="/reports/' + encodeURI(p.specs_docx_rel) + '">Spécifications (.docx)</a>');
  if (p.index_rel) dl.push('<a class="btn" target="_blank" href="/reports/' + encodeURI(p.index_rel) + '">Index Dossier (.md)</a>');
  if (p.md_rel) dl.push('<a class="btn" target="_blank" href="/reports/' + encodeURI(p.md_rel) + '">Vue d’ensemble (.md)</a>');
  if (p.kafka_md_rel) dl.push('<a class="btn" target="_blank" href="/reports/' + encodeURI(p.kafka_md_rel) + '">Flux Kafka (.md)</a>');
  if (p.results_rel_path) dl.push('<button type="button" class="btn" onclick="exportProjectJira(\\'' + escHtml(p.results_rel_path) + '\\')">Export Jira CSV</button>');
  dl.push('<button type="button" class="btn" onclick="openStudioComponentDrawer(\\'' + escHtml(p.rel_dir) + '\\')">Contexte AKM v2</button>');
  body.innerHTML = '<div class="kpi-row">'
    + '<div class="kpi-card"><div class="k-val">' + escHtml(p.kind === 'audit' ? (p.maturity_score.toFixed(1) + '/100') : (p.dat_completeness || p.kind)) + '</div><div class="k-lbl">Score / Statut</div></div>'
    + '<div class="kpi-card"><div class="k-val">' + escHtml((p.findings_critical || 0) + ' / ' + (p.findings_high || 0)) + '</div><div class="k-lbl">Critiques / Élevés</div></div>'
    + '<div class="kpi-card"><div class="k-val">' + escHtml(p.actions_p0 || 0) + '</div><div class="k-lbl">Actions P0</div></div>'
    + '<div class="kpi-card"><div class="k-val">' + escHtml(p.review_open_count || 0) + '</div><div class="k-lbl">À instruire</div></div>'
    + '</div>'
    + '<div class="next-action-chip" style="margin-bottom:14px;">Prochaine action recommandée : ' + escHtml(computeNextAction(p)) + '</div>'
    + '<div class="step-box"><h3>Livrables &amp; Exports disponibles</h3><div class="row-inline" style="margin-top:8px;">' + dl.join('') + '</div></div>';
}

let ANSWERS = null;
const ANSWER_STATES = { open: ['À répondre', 'pill-warn'], problem: ['Non reprise', 'pill-bad'], saved: ['Enregistrée', 'pill-ok'], applied: ['Dans les documents', 'pill-ok'], repository: ['Versionnée dans le dépôt', 'pill-muted'] };
const ANSWER_STATUS = { compliant: 'Conforme', partially_compliant: 'Partiellement conforme', non_compliant: 'Non conforme', not_applicable: 'Non applicable', waived: 'Dérogation' };
function localToday() {
  const d = new Date();
  return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
}
async function renderAnswers(dir) {
  const body = document.getElementById('hubBody');
  body.innerHTML = '<p class="muted">Chargement des questions…</p>';
  const resp = await fetch('/api/answers?dir=' + encodeURIComponent(dir));
  const data = await resp.json();
  if (!HUB_PROJECT || HUB_PROJECT.rel_dir !== dir || !document.querySelector('#hubTabs .hub-tab.active[data-hub-tab="answers"]')) return;
  if (!resp.ok) { body.innerHTML = '<p class="muted">' + escHtml(data.message || data.error) + '</p>'; return; }
  ANSWERS = { dir, data };
  const who = [...new Set(data.items.map(i => i.recipient).filter(Boolean))].sort();
  let author = '';
  try { author = localStorage.getItem('myarchitec-reviewer') || ''; } catch (e) {}
  body.innerHTML = '<div class="step-box"><div id="ansSummary"></div>'
    + '<div class="row-inline" style="margin-top:10px;align-items:flex-end;">'
    + '<div style="flex:1;min-width:170px;"><label class="fld" for="ansAuthor">Votre nom, repris comme auteur</label><input type="text" id="ansAuthor" value="' + escHtml(author) + '" /></div>'
    + '<div style="flex:1;min-width:170px;"><label class="fld" for="ansWho">Destinataire</label><select id="ansWho" onchange="filterAnswers()"><option value="">Tous</option>' + who.map(w => '<option>' + escHtml(w) + '</option>').join('') + '</select></div>'
    + '<div style="flex:1;min-width:170px;"><label class="fld" for="ansState">Afficher</label><select id="ansState" onchange="filterAnswers()"><option value="todo">À répondre</option><option value="done">Déjà répondues</option><option value="">Toutes</option></select></div>'
    + '<button type="button" class="btn btn-primary" onclick="relaunchFromAnswers()">Mettre à jour le dossier</button></div></div>'
    + '<div id="ansList"></div>';
  document.getElementById('ansList').innerHTML = data.items.map(i => '<details class="ans-item" data-ans="' + escHtml(i.id) + '">' + answerCard(i) + '</details>').join('');
  updateAnswerSummary();
  if (!data.items.some(i => i.state === 'open' || i.state === 'problem')) document.getElementById('ansState').value = '';
  filterAnswers();
}
function updateAnswerSummary() {
  const c = ANSWERS.data.counts;
  const n = c.open + c.problem;
  document.getElementById('ansSummary').innerHTML = '<strong>' + n + ' question' + (n > 1 ? 's' : '') + ' à répondre</strong>'
    + (c.saved ? ', ' + c.saved + ' enregistrée' + (c.saved > 1 ? 's' : '') + ', à reprendre dans les documents' : '')
    + '. <span class="muted">Vos réponses vont dans <code>' + escHtml(ANSWERS.data.file) + '</code>. Copiez ce fichier à la racine du dépôt pour le versionner.</span>'
    + (ANSWERS.data.exists ? ' <a href="/reports/' + encodeURI((ANSWERS.data.rel_dir === '.' ? '' : ANSWERS.data.rel_dir + '/') + ANSWERS.data.file) + '" download>Télécharger</a>' : '');
}
function answerCard(i) {
  const st = ANSWER_STATES[i.state];
  const ro = i.state === 'repository' ? ' disabled' : '';
  const f = (name, label, input) => '<label class="fld">' + label + input.replace('@', ' data-f="' + name + '"' + ro) + '</label>';
  let html = '<summary><span class="pill ' + st[1] + '">' + st[0] + '</span> ' + (i.blocking ? '<span class="pill pill-bad">Bloquante</span> ' : '')
    + '<span class="ans-q">' + escHtml(i.question) + '</span><span class="muted ans-meta">' + escHtml(i.id) + (i.recipient ? ' · ' + escHtml(i.recipient) : '') + '</span></summary><div class="ans-form">';
  if (i.why) html += '<p class="muted">' + escHtml(i.why) + '</p>';
  if (i.problem) html += '<p class="ans-err">' + escHtml(i.problem) + '</p>';
  if (i.source) html += '<p class="muted">Réponse versionnée : <code>' + escHtml(i.source) + '</code>. Modifiez-la dans le dépôt.</p>';
  if (i.suggestion && !i.answer && !ro) {
    html += '<div class="ans-hint"><strong>Proposition d\u2019un LLM, à valider</strong><p>' + escHtml(i.suggestion) + '</p><p class="muted">À confirmer : ' + escHtml(i.to_confirm || '') + '</p><p class="muted">' + escHtml((i.suggestion_proof || '').replace(/`/g, '')) + '</p>'
      + '<button type="button" class="btn" onclick="takeSuggestion(this)">Reprendre pour la corriger</button></div>';
  }
  if (i.kind !== 'question') {
    const opts = i.kind === 'rule' ? { validated: 'Constat validé', contested: 'Constat contesté', waived: 'Dérogation' } : ANSWER_STATUS;
    html += f('status', 'Statut', '<select@ onchange="toggleExpires(this)"><option value="">Choisir…</option>' + Object.entries(opts).map(([k, v]) => '<option value="' + k + '"' + (i.status === k ? ' selected' : '') + '>' + v + '</option>').join('') + '</select>');
    html += '<div class="ans-exp"' + (i.status === 'waived' ? '' : ' hidden') + '>' + f('expires', 'Fin de la dérogation', '<input type="date"@ value="' + escHtml(i.expires) + '" />') + '</div>';
  }
  html += f('answer', i.kind === 'question' ? 'Réponse' : 'Justification', '<textarea rows="3"@>' + escHtml(i.answer) + '</textarea>');
  html += f('evidence', 'Référence (facultatif)', '<input type="text"@ placeholder="Lien ou document" value="' + escHtml(i.evidence) + '" />');
  if (i.author) html += '<p class="muted">Signée par ' + escHtml(i.author) + (i.date ? ', le ' + escHtml(i.date) : '') + '</p>';
  html += '<p class="ans-err" data-err hidden></p>';
  if (!ro) html += '<div class="row-inline"><button type="button" class="btn btn-primary" onclick="saveAnswer(this)">Enregistrer</button>'
    + (i.answer ? '<button type="button" class="btn" onclick="saveAnswer(this, true)">Effacer la réponse</button>' : '') + '</div>';
  return html + '</div>';
}
function takeSuggestion(btn) {
  const card = btn.closest('.ans-item');
  const item = ANSWERS.data.items.find(i => i.id === card.dataset.ans);
  const box = card.querySelector('[data-f="answer"]');
  box.value = item.suggestion;
  box.focus();
}
function toggleExpires(sel) { sel.closest('.ans-form').querySelector('.ans-exp').hidden = sel.value !== 'waived'; }
function filterAnswers() {
  const who = document.getElementById('ansWho').value;
  const state = document.getElementById('ansState').value;
  const byId = Object.fromEntries(ANSWERS.data.items.map(i => [i.id, i]));
  let shown = 0;
  document.querySelectorAll('#ansList .ans-item').forEach(el => {
    const i = byId[el.dataset.ans];
    const todo = i.state === 'open' || i.state === 'problem';
    el.hidden = !((!who || i.recipient === who) && (!state || (state === 'todo') === todo));
    if (!el.hidden) shown += 1;
  });
  let none = document.getElementById('ansNone');
  if (!none) { none = document.createElement('p'); none.id = 'ansNone'; none.className = 'muted'; document.getElementById('ansList').appendChild(none); }
  none.textContent = shown ? '' : 'Aucune question dans cette sélection.';
}
async function saveAnswer(btn, erase) {
  const el = btn.closest('.ans-item');
  const val = n => el.querySelector('[data-f="' + n + '"]')?.value.trim() || '';
  const err = el.querySelector('[data-err]');
  const author = document.getElementById('ansAuthor').value.trim();
  const fail = msg => { err.textContent = msg; err.hidden = false; };
  err.hidden = true;
  if (!erase && !author) { fail('Indiquez votre nom en haut de la page : une réponse non signée n\\'est pas reprise.'); return; }
  if (!erase && !val('answer')) { fail('Écrivez une réponse.'); return; }
  const status = el.querySelector('[data-f="status"]');
  if (!erase && status && !status.value) { fail('Choisissez un statut.'); return; }
  try { localStorage.setItem('myarchitec-reviewer', author); } catch (e) {}
  const payload = { dir: ANSWERS.dir, id: el.dataset.ans };
  if (!erase) Object.assign(payload, { answer: val('answer'), evidence: val('evidence'), status: val('status'), expires: val('status') === 'waived' ? val('expires') : '', author, date: localToday() });
  btn.disabled = true;
  try {
    const resp = await fetch('/api/answers', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
    const data = await resp.json();
    if (!resp.ok) { fail(data.message || data.error); return; }
    ANSWERS.data = data;
    // Seule la carte enregistrée est redessinée : les brouillons des autres restent.
    const item = data.items.find(i => i.id === payload.id);
    if (item) { el.innerHTML = answerCard(item); el.open = false; }
    updateAnswerSummary();
    filterAnswers();
    toast(erase ? 'Réponse effacée.' : 'Réponse enregistrée.');
  } catch (e) {
    fail('Le Studio ne répond pas : réponse non enregistrée.');
  } finally { btn.disabled = false; }
}
function relaunchFromAnswers() { relaunchDossier(ANSWERS.data); }
function relaunchDossier(d) {
  closeProjectHub();
  showTab('panelWizard');
  selectWizardIntent('all-in-one');
  document.getElementById('wizSource').value = d.source_path || '';
  document.getElementById('wizOutSubdir').value = d.rel_dir === '.' ? '' : d.rel_dir;
  updateWizardStepper();
  toast('Vérifiez la source, puis lancez : les réponses et décisions enregistrées seront reprises.');
}
let PROPOSALS = null;
const PROP_GROUPS = [['choice', 'Choix d\u2019architecture'], ['fix', 'Correctifs'], ['risk', 'Risques'], ['note', 'Autres lectures du code']];
const PROP_STATES = { pending: ['À trancher', 'pill-warn'], kept: ['Retenu', 'pill-ok'], rejected: ['Écarté', 'pill-muted'] };
const PROP_CHALLENGE = { stands: 'Contre-vérifié : il tient', unsure: 'Contre-vérifié sans certitude', refuted: 'Réfuté par un modèle : absent des documents' };
const PROP_EFFORT = { small: 'faible', medium: 'moyen', large: 'important' };
async function renderProposals(dir) {
  const body = document.getElementById('hubBody');
  body.innerHTML = '<p class="muted">Chargement des propositions…</p>';
  const resp = await fetch('/api/proposals?dir=' + encodeURIComponent(dir));
  const data = await resp.json();
  if (!HUB_PROJECT || HUB_PROJECT.rel_dir !== dir || !document.querySelector('#hubTabs .hub-tab.active[data-hub-tab="proposals"]')) return;
  if (!resp.ok) { body.innerHTML = '<p class="muted">' + escHtml(data.message || data.error) + '</p>'; return; }
  PROPOSALS = { dir, source_path: data.source_path, rel_dir: data.rel_dir };
  let author = '';
  try { author = localStorage.getItem('myarchitec-reviewer') || ''; } catch (e) {}
  body.innerHTML = '<div class="step-box"><div id="propSummary" aria-live="polite"></div>'
    + '<div class="row-inline" style="margin-top:10px;align-items:flex-end;">'
    + '<div style="flex:1;min-width:170px;"><label class="fld" for="propAuthor">Votre nom, repris dans la décision</label><input type="text" id="propAuthor" maxlength="80" value="' + escHtml(author) + '" /></div>'
    + '<div style="flex:1;min-width:170px;"><label class="fld" for="propState">Afficher</label><select id="propState" onchange="drawProposals()"><option value="todo">À trancher</option><option value="done">Déjà tranchées ou réfutées</option><option value="">Toutes</option></select></div>'
    + '<button type="button" class="btn btn-primary" onclick="relaunchDossier(PROPOSALS)">Mettre à jour le dossier</button></div></div>'
    + '<div id="propList"></div>';
  takeProposals(data);
}
function takeProposals(data) {
  PROPOSALS.items = data.items;
  PROPOSALS.counts = data.counts;
  const n = data.waiting;
  document.getElementById('propSummary').innerHTML = '<strong>' + n + ' proposition' + (n > 1 ? 's' : '') + ' à trancher</strong>. '
    + '<span class="muted">Un modèle propose, vous décidez. Vos décisions entrent dans les documents à la prochaine mise à jour. Les constats de l\u2019audit relus par l\u2019IA se tranchent dans « Instruction ».</span>';
  HUB_PROJECT.proposals_waiting = n;
  document.querySelector('#hubTabs [data-hub-tab="proposals"]').textContent = 'Propositions de l\u2019IA' + (n ? ' (' + n + ')' : '');
  drawProposals();
}
function propTodo(i) { return i.state === 'pending' && !i.hidden; }
function drawProposals() {
  const want = document.getElementById('propState').value;
  const shown = PROPOSALS.items.filter(i => !want || (want === 'todo') === propTodo(i));
  document.getElementById('propList').innerHTML = PROP_GROUPS.map(([kind, label]) => {
    const rows = shown.filter(i => i.kind === kind);
    if (!rows.length) return '';
    const batch = kind === 'note' && rows.filter(propTodo).length > 1
      ? '<button type="button" class="btn" onclick="decideShownNotes(this)">Valider ces ' + rows.filter(propTodo).length + ' lectures</button><p class="ans-err" data-err hidden></p>' : '';
    return '<h3 style="margin:16px 0 4px;">' + label + ' (' + rows.length + ')</h3>' + batch
      + rows.map(i => '<details class="ans-item" data-prop="' + escHtml(kind + ':' + i.id) + '">' + proposalCard(i) + '</details>').join('');
  }).join('') || '<p class="muted">Aucune proposition dans cette sélection.</p>';
}
function propRefs(list) { return '<p class="muted">' + (list || []).map(e => '<code>' + escHtml(e) + '</code>').join(', ') + '</p>'; }
function propLine(label, text) { return text ? '<p><strong>' + label + ' :</strong> ' + escHtml(text) + '</p>' : ''; }
function proposalCard(i) {
  const st = i.hidden ? ['Réfuté', 'pill-muted'] : PROP_STATES[i.state];
  let html = '<summary><span class="pill ' + st[1] + '">' + st[0] + '</span> ' + (i.outdated ? '<span class="pill pill-bad">Code changé depuis</span> ' : '')
    + '<span class="ans-q">' + escHtml(i.title) + '</span><span class="muted ans-meta">' + escHtml(i.id) + (i.about && i.kind === 'note' ? ' · ' + escHtml(i.about) : '') + '</span></summary><div class="ans-form">';
  if (i.kind === 'choice') {
    html += propLine('Problème', i.problem) + propRefs(i.evidence) + propLine('Si rien ne change', i.if_nothing);
    html += i.options.map(o => '<div class="ans-hint"><strong>' + o.number + '. ' + escHtml(o.name) + '</strong>' + (o.number === i.recommended ? ' <span class="pill pill-ok">Conseillée</span>' : '') + (i.option === o.number ? ' <span class="pill pill-warn">Retenue</span>' : '')
      + '<p>' + escHtml(o.change) + '</p>' + propLine('Gains', o.gains) + propLine('Coûts', o.costs) + propLine('Effort', PROP_EFFORT[o.effort] || o.effort) + '</div>').join('') + propLine('Pourquoi ce conseil', i.why);
  } else if (i.kind === 'fix') {
    html += '<p>' + escHtml(i.summary) + '</p>' + propLine('À vérifier', i.effects) + (i.test ? propLine('Test proposé', i.test + ' : ' + i.proves) : propLine('Sans test', i.no_test));
    html += i.patch_text ? '<pre class="ev" style="max-height:320px;overflow:auto;" tabindex="0" aria-label="Correctif proposé">' + escHtml(i.patch_text) + '</pre><p class="muted">Jamais appliqué ni exécuté. Pour l\u2019essayer, depuis la racine du dépôt : <code>git apply DOSSIER/' + escHtml(i.patch) + '</code></p>' : '';
  } else {
    html += '<p>' + escHtml(i.text) + '</p>' + propLine(i.kind === 'risk' ? 'Conséquence' : 'Résultat', i.consequence) + '<div class="ev">' + escHtml(i.quote) + '</div>' + propRefs(i.evidence);
    if (i.challenge) html += '<p><strong>' + PROP_CHALLENGE[i.challenge] + '.</strong> ' + escHtml(i.challenge_why) + '</p>';
    html += '<p class="muted">Selon le modèle : ' + escHtml(i.certainty) + (i.reader ? ' · ' + escHtml(i.reader) : '') + '</p>';
  }
  if (i.by) html += '<p class="muted">Tranché par ' + escHtml(i.by) + (i.on ? ', le ' + escHtml(i.on) : '') + (i.reason ? ' : ' + escHtml(i.reason) : '') + '</p>';
  html += '<p class="ans-err" data-err hidden></p>';
  const btn = (o, label, main) => '<button type="button" class="dec' + (main ? ' primary' : '') + '" onclick="decideProposal(this, ' + o + ')">' + label + '</button>';
  const reason = i.kind === 'choice' || i.kind === 'fix' ? '<label class="fld">Raison (facultatif), reprise dans la décision<textarea rows="2" maxlength="600" data-f="reason"></textarea></label>' : '';
  const keep = i.kind === 'choice' ? i.options.map(o => btn(o.number, 'Retenir l\u2019option ' + o.number, o.number === i.recommended)).join('')
    : btn(1, i.kind === 'fix' ? 'Retenir le correctif' : i.hidden ? 'Garder quand même' : i.kind === 'risk' ? 'Confirmer le risque' : 'Valider la lecture', true);
  const act = '<div data-act>' + reason + '<div class="dec-row">' + keep + btn(0, 'Écarter') + '</div></div>';
  html += i.state === 'pending' ? act : '<button type="button" class="btn" onclick="this.nextElementSibling.hidden=false;this.remove()">Revenir dessus</button>' + act.replace('<div data-act>', '<div data-act hidden>');
  return html + '</div>';
}
async function sendProposal(payload, btn, err) {
  const fail = msg => { err.textContent = msg; err.hidden = false; };
  const author = document.getElementById('propAuthor').value.trim();
  err.hidden = true;
  if (!author) { fail('Indiquez votre nom en haut de la page : une décision est signée.'); document.getElementById('propAuthor').focus(); return; }
  try { localStorage.setItem('myarchitec-reviewer', author); } catch (e) {}
  btn.disabled = true;
  try {
    const resp = await fetch('/api/proposals', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ dir: PROPOSALS.dir, author, ...payload }) });
    const data = await resp.json();
    if (!resp.ok) { fail(data.message || data.error); return; }
    takeProposals(data);
    toast('Décision enregistrée.');
  } catch (e) {
    fail('Le Studio ne répond pas : décision non enregistrée.');
  } finally { btn.disabled = false; }
}
function decideProposal(btn, option) {
  const el = btn.closest('.ans-item');
  const item = PROPOSALS.items.find(i => i.kind + ':' + i.id === el.dataset.prop);
  return sendProposal({ kind: item.kind, id: item.id, option, reason: el.querySelector('[data-f="reason"]')?.value || '', replace: item.state !== 'pending' }, btn, el.querySelector('[data-err]'));
}
function decideShownNotes(btn) {
  const ids = PROPOSALS.items.filter(i => i.kind === 'note' && propTodo(i)).map(i => i.id);
  return sendProposal({ kind: 'note', ids, option: 1 }, btn, btn.nextElementSibling);
}
function selectedProfiles() {
  const s = document.getElementById('wizPackStrategy').value;
  if (s !== 'custom') return [s];
  const checked = [];
  document.querySelectorAll('#wizPackCustom input:checked').forEach(cb => checked.push(cb.value));
  return checked.length ? checked : ['default'];
}
async function startAuditJob() {
  const src = document.getElementById('wizSource').value.trim();
  const ref = document.getElementById('wizRef').value.trim();
  const outSub = document.getElementById('wizOutSubdir').value.trim();
  const mode = document.getElementById('wizMode').value;
  const audience = document.getElementById('wizAudience').value;
  const vapLines = document.getElementById('wizVapDocs').value.split(/\\r?\\n/).map(s => s.trim()).filter(Boolean);
  const allowExecEl = document.getElementById('wizAllowExec');
  const runTools = allowExecEl ? allowExecEl.checked : false;
  const octopusSnap = document.getElementById('wizOctopusSnap')?.value.trim() || null;
  const strictMode = Boolean(document.getElementById('wizStrictMode')?.checked);
  if (mode !== 'dossier' && !src) {
    toast('Indiquez un chemin local ou une URL Git.', true);
    document.getElementById('wizSource').focus();
    return;
  }
  saveRecentSource(src);
  document.getElementById('stepInd3')?.classList.add('ready');
  document.getElementById('btnStartJob').disabled = true;
  document.getElementById('jobLinks').innerHTML = '';
  const resp = await fetch('/api/jobs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      source_path: src,
      ref: ref || null,
      output_subdir: outSub || null,
      mode,
      audience,
      profiles: selectedProfiles(),
      arch_doc_paths: vapLines,
      run_tools: runTools,
      octopus_snapshot_path: octopusSnap,
      strict_mode: strictMode,
      with_specs: Boolean(document.getElementById('wizWithSpecs')?.checked)
    })
  });
  const data = await resp.json();
  if (!resp.ok) {
    document.getElementById('btnStartJob').disabled = false;
    document.getElementById('jobStatusTxt').textContent = 'Erreur : ' + (data.message || data.error);
    return;
  }
  pollJob(data.job_id);
}
async function pollJob(jobId) {
  const resp = await fetch('/api/jobs/' + encodeURIComponent(jobId));
  const job = await resp.json();
  document.getElementById('jobStatusTxt').textContent = 'Statut : ' + job.status + ' — ' + (job.phase || '');
  document.getElementById('jobProgress').style.width = (job.progress || 0) + '%';
  const logsEl = document.getElementById('jobLogs');
  logsEl.textContent = (job.logs || []).join('\\n');
  logsEl.scrollTop = logsEl.scrollHeight;
  if (job.status === 'running') {
    setTimeout(() => pollJob(jobId), 800);
    return;
  }
  document.getElementById('btnStartJob').disabled = false;
  loadJobsHistory();
  if (job.status === 'done') {
    const links = [];
    (job.artifact_urls || []).forEach(item => {
      links.push('<a class="btn btn-primary" target="_blank" href="/reports/' + encodeURI(item.rel_path) + '">' + escHtml(item.label) + '</a>');
    });
    document.getElementById('jobLinks').innerHTML = links.join('');
    refreshGallery();
    toast('Job ' + jobId + ' terminé.');
  } else if (job.error) {
    document.getElementById('jobStatusTxt').textContent = 'Échec : ' + job.error;
  }
}
async function loadJobsHistory() {
  const wrap = document.getElementById('jobsHistoryWrap');
  if (!wrap) return;
  try {
    const resp = await fetch('/api/jobs');
    if (!resp.ok) return;
    const data = await resp.json();
    const list = (data.jobs || []).slice().reverse().slice(0, 10);
    if (!list.length) { wrap.innerHTML = '<p class="muted">Aucun job enregistré pour le moment.</p>'; return; }
    wrap.innerHTML = '<table><thead><tr><th>Job</th><th>Mode</th><th>Statut</th><th>Phase</th><th>Livrables</th></tr></thead><tbody>'
      + list.map(j => {
        const pillCls = j.status === 'done' ? 'pill-ok' : (j.status === 'running' ? 'pill-warn' : 'pill-bad');
        const urls = (j.artifact_urls || []).map(u => '<a class="btn" style="padding:2px 7px;font-size:0.75rem;" target="_blank" href="/reports/' + encodeURI(u.rel_path) + '">' + escHtml(u.label) + '</a>').join(' ');
        return '<tr><td><code>' + escHtml(j.job_id) + '</code></td><td>' + escHtml(j.mode) + '</td>'
          + '<td><span class="pill ' + pillCls + '">' + escHtml(j.status) + '</span></td>'
          + '<td>' + escHtml((j.phase || '') + (j.error ? ' · ' + j.error : '')) + '</td>'
          + '<td>' + (urls || '—') + '</td></tr>';
      }).join('')
      + '</tbody></table>';
  } catch (e) {}
}
function renderPacksCatalog(packs) {
  setTabBadge('badgePacks', packs.length, packs.length > 0);
  const box = document.getElementById('wizPackCustom');
  box.innerHTML = packs.map(p => '<label class="pack-chip"><input type="checkbox" value="' + escHtml(p.name) + '"' + (p.default ? ' checked' : '') + ' /> ' + escHtml(p.name + ' (' + p.count + ')') + '</label>').join('');
  document.getElementById('packsTableWrap').innerHTML = '<table><thead><tr><th>Pack</th><th>Intitulé</th><th>Exigences</th><th>Bloquantes CAT</th><th>Tags</th></tr></thead><tbody>'
    + packs.map(p => '<tr><td><strong>' + escHtml(p.name) + '</strong>' + (p.default ? ' <span class="pill pill-ok">défaut</span>' : '') + '</td><td>' + escHtml(p.title) + '</td><td>' + p.count + '</td><td>' + p.blocking_cat_count + '</td><td>' + escHtml(p.tags.join(', ')) + '</td></tr>').join('')
    + '</tbody></table>';
}
const RV = {
  path: '', items: [], findings: [], idx: 0, summary: null,
  filter: 'all', search: '', undoAvailable: false, pendingExportCount: 0
};
const STATUS_FR = {
  compliant: 'Conforme', partially_compliant: 'Indice ou écart partiel', non_compliant: 'Non conforme',
  not_verifiable: 'Non vérifiable', not_applicable: 'Non applicable'
};
const SEV_FR = { critical: 'Critique', high: 'Élevée', medium: 'Moyenne', low: 'Faible', info: 'Information' };
function saveReviewer() {
  try { localStorage.setItem('myarchitec-reviewer', document.getElementById('rvReviewer').value.trim()); } catch (e) {}
}
function openReview(path) {
  RV.pendingExportCount = 0;
  document.getElementById('rvAudit').value = path;
  RV.path = path;
  showTab('panelReview');
  loadReviewQueue(path);
}
function onReviewAuditSelect(path) {
  RV.pendingExportCount = 0;
  loadReviewQueue(path);
  syncUrlHash('panelReview');
}
async function loadReviewQueue(path) {
  RV.path = path;
  RV.items = [];
  RV.summary = null;
  RV.undoAvailable = false;
  updateReviewActionButtons();
  if (!path) { renderReview(); return; }
  const resp = await fetch('/api/review/queue?results_rel_path=' + encodeURIComponent(path));
  const data = await resp.json();
  if (!resp.ok) { toast(data.message || 'Impossible de charger la file.', true); renderReview(); return; }
  RV.undoAvailable = Boolean(data.undo_available);
  applyQueue(data, true);
}
function updateReviewActionButtons() {
  const undoBtn = document.getElementById('btnRvUndo');
  if (undoBtn) undoBtn.disabled = !RV.undoAvailable || !RV.path;
  const expBtn = document.getElementById('btnRvExportYaml');
  if (expBtn) expBtn.disabled = !RV.path;
  const regBtn = document.getElementById('btnRvRegen');
  if (regBtn) {
    regBtn.classList.toggle('btn-warn', RV.pendingExportCount > 0);
    regBtn.textContent = RV.pendingExportCount > 0
      ? ('Regénérer les livrables (' + RV.pendingExportCount + ')')
      : 'Regénérer les livrables';
  }
}
function setReviewFilter(f) {
  RV.filter = f || 'all';
  document.querySelectorAll('#rvFilterChips .chip-btn').forEach(b => b.classList.toggle('active', b.dataset.rvFilter === RV.filter));
  const vis = visibleReviewIndices();
  if (vis.length && !vis.includes(RV.idx)) RV.idx = vis[0];
  renderReview();
}
function setReviewSearch(val) {
  RV.search = (val || '').trim().toLowerCase();
  const vis = visibleReviewIndices();
  if (vis.length && !vis.includes(RV.idx)) RV.idx = vis[0];
  renderReview();
}
function visibleReviewIndices() {
  const out = [];
  RV.items.forEach((it, i) => {
    if (RV.filter === 'open' && it.done) return;
    if (RV.filter === 'cat' && !(it.kind === 'requirement' && it.gate === 'blocking_cat')) return;
    if (RV.filter === 'findings' && it.kind !== 'finding') return;
    if (RV.search) {
      const hay = [it.id, it.title, it.domain].filter(Boolean).join(' ').toLowerCase();
      if (!hay.includes(RV.search)) return;
    }
    out.push(i);
  });
  return out;
}
function applyQueue(data, jumpToFirstOpen) {
  const prevId = RV.items[RV.idx] ? RV.items[RV.idx].id : null;
  RV.items = data.items || [];
  RV.findings = data.findings || [];
  RV.summary = data.summary;
  if (typeof data.undo_available === 'boolean') RV.undoAvailable = data.undo_available;
  let idx = RV.items.findIndex(it => !it.done);
  if (!jumpToFirstOpen && prevId) {
    const after = RV.items.findIndex(it => it.id === prevId);
    const nextOpen = RV.items.findIndex((it, i) => i > after && !it.done);
    if (nextOpen >= 0) idx = nextOpen;
  }
  RV.idx = idx >= 0 ? idx : 0;
  updateReviewActionButtons();
  renderReview();
}
function renderReviewHead() {
  const s = RV.summary;
  const head = document.getElementById('rvHead');
  if (!s) { head.innerHTML = ''; return; }
  const st = s.stats || {};
  const tot = st.total || 1;
  const seg = (cls, n) => n ? '<span class="' + cls + '" style="width:' + (100 * n / tot).toFixed(2) + '%"></span>' : '';
  const parts = [['seg-c', st.compliant, 'conformes'], ['seg-p', st.partially_compliant, 'avec un indice ou un écart partiel'], ['seg-n', st.non_compliant, 'non conformes'],
    ['seg-a', st.not_applicable, 'sans objet'], ['seg-v', st.not_verifiable, 'à instruire']].filter(p => p[1]);
  head.innerHTML = '<div><div class="muted">Couverture de l’évaluation</div><strong style="font-size:1.3rem;">' + Number(s.coverage_pct).toFixed(0) + ' %</strong> <span class="muted">· ' + escHtml(s.score_label) + '</span>'
    + '<div class="cov-bar">' + parts.map(p => seg(p[0], p[1])).join('') + '</div>'
    + '<div class="cov-key">' + parts.map(p => '<span><i class="' + p[0] + '"></i>' + p[1] + ' ' + p[2] + '</span>').join('') + '</div>'
    + '<div class="muted">' + (st.not_verifiable || 0) + ' exigence(s) encore à instruire sur ' + (st.total || 0) + '</div></div>'
    + '<div><div class="muted">Porte CAT</div>' + badgeForCat(s.cat_verdict) + (s.cat_not_verifiable ? ' <span class="muted">' + s.cat_not_verifiable + ' CAT non vérifiable(s)</span>' : '')
    + '<div class="progress-wrap" aria-label="Avancement de la file"><div class="progress-bar" style="width:' + (s.queue_total ? (100 * s.queue_done / s.queue_total) : 0).toFixed(1) + '%"></div></div>'
    + '<div class="muted">' + s.queue_done + ' / ' + s.queue_total + ' élément(s) traités</div></div>';
}
function renderReviewQueue() {
  const box = document.getElementById('rvQueue');
  if (!RV.items.length) { box.innerHTML = RV.path ? '<p class="muted" style="padding:10px;">Rien à instruire pour cet audit.</p>' : ''; return; }
  const vis = visibleReviewIndices();
  if (!vis.length) { box.innerHTML = '<p class="muted" style="padding:10px;">Aucun élément ne correspond à ce filtre.</p>'; return; }
  let html = '';
  let lastGroup = '';
  vis.forEach(i => {
    const it = RV.items[i];
    const group = it.kind === 'finding' ? 'Indices AUTO à confirmer' : (it.gate === 'blocking_cat' ? 'Bloquantes CAT' : 'Autres exigences');
    if (group !== lastGroup) { html += '<div class="q-sep">' + group + '</div>'; lastGroup = group; }
    html += '<button type="button" role="option" aria-selected="' + (i === RV.idx) + '" class="q-item' + (it.done ? ' done' : '') + (i === RV.idx ? ' cur' : '') + '" data-idx="' + i + '">'
      + '<span class="mk">' + (it.done ? '✓' : '') + '</span><span>' + escHtml(it.id) + ' · ' + escHtml(it.title) + '</span></button>';
  });
  box.innerHTML = html;
  const cur = box.querySelector('.q-item.cur');
  if (cur) cur.scrollIntoView({ block: 'nearest' });
}
function moveReviewStep(delta) {
  const vis = visibleReviewIndices();
  if (!vis.length) return;
  const pos = vis.indexOf(RV.idx);
  const nextPos = pos < 0 ? 0 : Math.max(0, Math.min(vis.length - 1, pos + delta));
  RV.idx = vis[nextPos];
  renderReview();
}
function renderReviewCard() {
  const card = document.getElementById('rvCard');
  const it = RV.items[RV.idx];
  if (!it) { card.innerHTML = '<p class="muted">' + (RV.path ? 'File vide.' : 'Choisissez un audit pour commencer.') + '</p>'; return; }
  const doneNote = it.done ? '<p class="muted">Déjà traité' + (it.review.reviewer ? ' par ' + escHtml(it.review.reviewer) : '') + (it.review.comment ? ' : « ' + escHtml(it.review.comment) + ' »' : '') + '. Une nouvelle décision remplace la précédente.</p>' : '';
  if (it.kind === 'finding') {
    const proofs = (it.proofs || []).map(p => '<div class="ev">' + escHtml(p.path + (p.start_line ? ':' + p.start_line : '')) + '\\n' + escHtml(p.excerpt || '') + '</div>').join('');
    card.innerHTML = '<div class="muted">' + escHtml(it.id) + ' · ' + escHtml(it.domain) + ' · criticité ' + escHtml(SEV_FR[it.severity] || it.severity) + ' · indice AUTO</div>'
      + '<h3>' + escHtml(it.title) + '</h3>' + doneNote
      + '<div class="rv-label">Observation</div><div>' + escHtml(it.observation) + '</div>'
      + (proofs ? '<div class="rv-label">Preuves</div>' + proofs : '')
      + (it.examination ? '<div class="rv-label">Relecture par un LLM, à valider</div><div style="white-space:pre-line">' + escHtml(it.examination) + '</div>' : '')
      + '<div class="rv-label">Recommandation</div><div>' + escHtml(it.recommendation) + '</div>'
      + '<label class="rv-label" for="rvNote" style="display:block;">Commentaire (obligatoire pour écarter)</label><textarea id="rvNote" rows="2"></textarea>'
      + '<div class="dec-row">'
      + '<button type="button" class="dec primary" data-dec="confirm"><kbd>V</kbd>Confirmer le constat</button>'
      + '<button type="button" class="dec" data-dec="dismiss"><kbd>E</kbd>Écarter (faux positif)</button>'
      + '<button type="button" class="dec" data-dec="skip"><kbd>S</kbd>Passer</button></div>';
    return;
  }
  const linked = new Set(it.finding_ids || []);
  const fids = RV.findings.map(f => '<label><input type="checkbox" class="rv-fid" value="' + escHtml(f.finding_id) + '"' + (linked.has(f.finding_id) ? ' checked' : '') + ' /> ' + escHtml(f.finding_id) + ' · ' + escHtml(f.title) + '</label>').join('');
  const isAuto = it.origin === 'deterministic' && it.status !== 'not_verifiable';
  card.innerHTML = '<div class="muted">' + escHtml(it.id) + ' · ' + escHtml(it.domain) + (it.gate === 'blocking_cat' ? ' · <strong>bloquante CAT</strong>' : '') + ' · criticité ' + escHtml(SEV_FR[it.severity] || it.severity) + '</div>'
    + '<h3>' + escHtml(it.title) + '</h3>' + doneNote
    + '<div class="rv-label">Statut actuel</div><div>' + escHtml(STATUS_FR[it.status] || it.status) + (isAuto ? ' <span class="pill pill-warn">pré-évalué AUTO</span>' : '') + '</div>'
    + '<div class="rv-label">Ce que l’outil a relevé</div><div>' + escHtml(it.justification || '—') + '</div>'
    + ((it.linked_findings || []).length ? '<div class="rv-label">Constats liés</div><div>' + it.linked_findings.map(f => escHtml(f.finding_id + ' · ' + f.title)).join('<br>') + '</div>' : '')
    + '<label class="rv-label" for="rvNote" style="display:block;">Justification de votre décision</label><textarea id="rvNote" rows="3" placeholder="Preuve consultée, contexte, dérogation…"></textarea>'
    + '<div class="row-inline" style="margin-top:8px;"><label class="muted" for="rvConf">Confiance</label><select id="rvConf" style="width:auto;"><option value="high">Élevée</option><option value="medium" selected>Moyenne</option><option value="low">Faible</option></select></div>'
    + '<div class="rv-label">Constats à rattacher (obligatoire si partiel ou non conforme)</div><div class="fid-list">' + (fids || '<span class="muted">Aucun constat dans cet audit : un statut partiel ou non conforme nécessite d’abord un constat (via l’agent).</span>') + '</div>'
    + '<div class="dec-row">'
    + (isAuto ? '<button type="button" class="dec primary" data-dec="confirm"><kbd>V</kbd>Valider la pré-évaluation</button>' : '')
    + '<button type="button" class="dec" data-dec="compliant"><kbd>C</kbd>Conforme</button>'
    + '<button type="button" class="dec" data-dec="partially_compliant"' + (RV.findings.length ? '' : ' disabled') + '><kbd>P</kbd>Partiel</button>'
    + '<button type="button" class="dec" data-dec="non_compliant"' + (RV.findings.length ? '' : ' disabled') + '><kbd>N</kbd>Non conforme</button>'
    + '<button type="button" class="dec" data-dec="not_applicable"><kbd>A</kbd>Non applicable</button>'
    + '<button type="button" class="dec" data-dec="skip"><kbd>S</kbd>Passer</button></div>';
}
function renderReview() {
  renderReviewHead();
  renderReviewQueue();
  renderReviewCard();
}
async function submitDecision(decision) {
  const it = RV.items[RV.idx];
  if (!it) return;
  if (decision === 'skip') {
    moveReviewStep(1);
    return;
  }
  const noteEl = document.getElementById('rvNote');
  const note = noteEl ? noteEl.value.trim() : '';
  const needsNote = (it.kind === 'requirement' && decision !== 'confirm') || (it.kind === 'finding' && decision === 'dismiss');
  if (needsNote && !note) {
    toast('Ajoutez une justification avant de décider.', true);
    if (noteEl) noteEl.focus();
    return;
  }
  const body = {
    results_rel_path: RV.path, kind: it.kind, id: it.id, decision,
    justification: note, reviewer: document.getElementById('rvReviewer').value.trim()
  };
  if (it.kind === 'requirement') {
    const conf = document.getElementById('rvConf');
    body.confidence = conf ? conf.value : 'medium';
    body.finding_ids = Array.from(document.querySelectorAll('.rv-fid:checked')).map(cb => cb.value);
  }
  document.querySelectorAll('#rvCard .dec').forEach(b => { b.disabled = true; });
  const resp = await fetch('/api/review/decision', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
  });
  const data = await resp.json();
  if (!resp.ok) {
    toast(data.message || 'Décision refusée.', true);
    renderReviewCard();
    return;
  }
  RV.pendingExportCount += 1;
  toast(it.id + ' enregistré.');
  applyQueue(data, false);
  refreshGallery();
}
async function undoLastDecision() {
  if (!RV.path || !RV.undoAvailable) return;
  const resp = await fetch('/api/review/undo', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ results_rel_path: RV.path })
  });
  const data = await resp.json();
  if (!resp.ok) { toast(data.message || 'Annulation impossible.', true); return; }
  RV.pendingExportCount = Math.max(0, RV.pendingExportCount - 1);
  toast('Dernière décision annulée.');
  applyQueue(data, true);
  refreshGallery();
}
async function exportReviewYaml() {
  if (!RV.path) { toast('Choisissez un audit.', true); return; }
  const resp = await fetch('/api/review/export-yaml', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ results_rel_path: RV.path })
  });
  const data = await resp.json();
  if (!resp.ok) { toast(data.message || 'Échec export YAML.', true); return; }
  toast('Fiche human-review.yml exportée.');
  if (data.download_url) window.location.href = data.download_url;
}
async function regenerateDeliverables() {
  if (!RV.path) { toast('Choisissez un audit.', true); return; }
  const relDir = RV.path.includes('/') ? RV.path.slice(0, RV.path.lastIndexOf('/')) : '.';
  const resp = await fetch('/api/jobs', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ mode: 'dossier', output_subdir: relDir, audience: 'full' })
  });
  const data = await resp.json();
  if (!resp.ok) { toast(data.message || 'Erreur de régénération.', true); return; }
  RV.pendingExportCount = 0;
  updateReviewActionButtons();
  toast('Régénération lancée (suivi dans l’onglet Nouvel Audit).');
  pollJob(data.job_id);
}
async function resumeRunningJobs() {
  try {
    const resp = await fetch('/api/jobs');
    const data = await resp.json();
    loadJobsHistory();
    const running = (data.jobs || []).find(j => j.status === 'running');
    if (running) { toast('Reprise du suivi du job ' + running.job_id + '.'); pollJob(running.job_id); }
  } catch (e) {}
}
const _INT_COPY_STORE = {};
let _INT_COPY_SEQ = 0;
let INT_DATA = null;
let INT_CLIENT_TAB = 'all';
function makeCopyBlock(label, text, collapsible) {
  const id = 'copy_' + (++_INT_COPY_SEQ);
  _INT_COPY_STORE[id] = text;
  const copyBtn = '<button type="button" class="btn" style="padding:2px 8px;font-size:0.74rem;" data-copy-id="' + id + '">Copier</button>';
  if (collapsible) {
    return '<details class="snippet-det"><summary><span>' + escHtml(label) + '</span>' + copyBtn + '</summary>'
      + '<pre class="ev" style="margin-top:6px;">' + escHtml(text) + '</pre></details>';
  }
  return '<div class="rv-label">' + escHtml(label) + ' ' + copyBtn + '</div>'
    + '<pre class="ev">' + escHtml(text) + '</pre>';
}
async function copyIntSnippet(id) {
  const txt = _INT_COPY_STORE[id] || '';
  copyTextSafe(txt, 'Copié dans le presse-papiers.');
}
function setIntClientTab(client) {
  INT_CLIENT_TAB = client || 'all';
  document.querySelectorAll('#intClientTabs .chip-btn').forEach(b => b.classList.toggle('active', b.dataset.intClient === INT_CLIENT_TAB));
  renderIntegrationsView();
}
function renderIntegrationsView() {
  const data = INT_DATA;
  if (!data) return;
  const allBox = document.getElementById('intAllInOne');
  if (INT_CLIENT_TAB === 'all') {
    allBox.style.display = 'block';
    allBox.innerHTML = '<strong>Installation multi-clients en 1 commande (Claude + Gemini + Antigravity + Codex + ChatGPT) :</strong>'
      + makeCopyBlock('Commande CLI tout-en-un', data.all_in_one_command || '', false);
  } else {
    allBox.style.display = 'none';
    allBox.innerHTML = '';
  }
  const order = INT_CLIENT_TAB === 'all' ? ['gemini', 'antigravity', 'claude', 'chatgpt', 'codex', 'kex-anharness'] : [INT_CLIENT_TAB];
  document.getElementById('kexProbeBox').style.display = INT_CLIENT_TAB === 'kex-anharness' ? 'block' : 'none';
  document.getElementById('intApplyBox').style.display = INT_CLIENT_TAB === 'kex-anharness' ? 'none' : 'block';
  document.getElementById('intGrid').innerHTML = order.map(key => {
    const item = data[key];
    if (!item) return '';
    let blocks = '';
    if (item.cli_command) blocks += makeCopyBlock('Configuration projet (' + (item.config_file || '') + ')', item.cli_command, false);
    if (item.cli_user_command) blocks += makeCopyBlock('Profil global utilisateur', item.cli_user_command, false);
    if (item.cli_desktop_command) blocks += makeCopyBlock('Claude Desktop (' + (item.desktop_config_file || '') + ')', item.cli_desktop_command, false);
    if (item.server_command) blocks += makeCopyBlock('Serveur Streamable HTTP', item.server_command, false);
    if (item.config_json) blocks += makeCopyBlock('JSON MCP', item.config_json, true);
    if (item.config_toml) blocks += makeCopyBlock('TOML MCP', item.config_toml, true);
    if (item.instructions_markdown) blocks += makeCopyBlock('Instructions système (' + (item.instructions_file || '') + ')', item.instructions_markdown, true);
    (item.blocks || []).forEach(b => { blocks += makeCopyBlock(b.label, b.text, false); });
    const hintText = item.hint || item.https_tunnel_hint;
    const hint = hintText ? '<p class="muted">' + escHtml(hintText) + '</p>' : '';
    return '<article class="card"><div class="card-head"><h3>' + escHtml(item.title) + '</h3><span class="pill pill-ok">' + escHtml(key.toUpperCase()) + '</span></div>'
      + hint + blocks + '</article>';
  }).join('');
}
async function loadIntegrations() {
  const profile = document.getElementById('intProfile')?.value || 'read-only';
  const httpUrl = document.getElementById('intHttpUrl')?.value.trim() || 'http://127.0.0.1:8090/mcp';
  const resp = await fetch('/api/integrations?profile=' + encodeURIComponent(profile) + '&http_url=' + encodeURIComponent(httpUrl));
  if (!resp.ok) return;
  INT_DATA = await resp.json();
  renderIntegrationsView();
}
async function probeKex(importSkills) {
  const box = document.getElementById('kexProbeResult');
  const buttons = [document.getElementById('kexProbeBtn'), document.getElementById('kexImportBtn')];
  buttons.forEach(b => { b.disabled = true; });
  box.innerHTML = '<p class="muted">Lecture d’Argos Supervisor…</p>';
  try {
    const resp = await fetch('/api/kex/probe', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        kex_url: document.getElementById('kexUrl').value.trim(),
        api_key: document.getElementById('kexKey').value,
        import_skills: Boolean(importSkills)
      })
    });
    const data = await resp.json();
    if (!resp.ok) { box.innerHTML = '<p style="color:#991B1B;">' + escHtml(data.message || 'Vérification impossible.') + '</p>'; return; }
    box.innerHTML = renderKexProbe(data);
  } catch (e) {
    box.innerHTML = '<p style="color:#991B1B;">Le Studio ne répond pas.</p>';
  } finally {
    buttons.forEach(b => { b.disabled = false; });
  }
}
function renderKexProbe(d) {
  const line = (state, label, text) => '<li><span class="pill ' + ({ ok: 'pill-ok', warn: 'pill-warn', ko: 'pill-bad' }[state] || 'pill-muted') + '">'
    + ({ ok: 'OK', warn: 'À revoir', ko: 'En échec' }[state] || 'Inconnu') + '</span> <strong>' + escHtml(label) + '</strong> : ' + escHtml(text) + '</li>';
  const rows = [line(d.initialized ? 'ok' : 'ko', 'Connexion', d.initialized ? 'Argos Architect ' + (d.server_version || '') + ' répond à Argos Supervisor' : (d.errors[0] || 'non établie'))];
  if (d.initialized) {
    rows.push(line(d.tools_count ? 'ok' : 'ko', 'Outils', d.tools_count + ' offerts au modèle sur ' + d.tools_reported));
    rows.push(line(d.ungoverned_tools.length ? 'warn' : 'ok', 'Approbations', d.ungoverned_tools.length
      ? 'appelables sans approbation : ' + d.ungoverned_tools.join(', ') : 'décisions et exécution de code réservées à un humain'));
    if (d.token_budget) {
      const b = d.token_budget, n = (v) => v.toLocaleString('fr-FR');
      rows.push(line(b.daily_limit ? 'ok' : 'warn', 'Jetons', n(b.used_today) + " aujourd'hui, " + (b.daily_limit ? 'sur ' + n(b.daily_limit) : 'sans plafond')));
    }
    rows.push(d.skills_approved === null ? line('', 'Compétences', 'non lues')
      : line(d.skills_approved.length === d.skills_published ? 'ok' : 'warn', 'Compétences', d.skills_approved.length + ' approuvée(s) sur ' + d.skills_published
        + (d.skills_pending && d.skills_pending.length ? ', ' + d.skills_pending.length + ' en attente' : '')));
  }
  const imp = d.skills_import;
  const impTxt = !imp ? '' : '<p>' + escHtml(imp.error || (imp.proposed_count + ' compétence(s) proposée(s) à Argos Supervisor, à approuver par un humain.')) + '</p>';
  const steps = d.next_steps.length ? '<div class="rv-label">À faire</div><ol>' + d.next_steps.map(s => '<li>' + escHtml(s) + '</li>').join('') + '</ol>' : '';
  return '<ul style="list-style:none;padding:0;display:grid;gap:8px;">' + rows.join('') + '</ul>' + impTxt + steps;
}
async function applyIntegrationSetup(dryRun) {
  const client = document.getElementById('intClientApply')?.value || 'all';
  const scope = document.getElementById('intScope')?.value || 'project';
  const targetDir = document.getElementById('intTargetDir')?.value.trim() || '';
  const profile = document.getElementById('intProfile')?.value || 'read-only';
  const httpUrl = document.getElementById('intHttpUrl')?.value.trim() || 'http://127.0.0.1:8090/mcp';
  const writeInstr = Boolean(document.getElementById('intWriteInstr')?.checked);
  const resBox = document.getElementById('intApplyResult');
  if (scope === 'project' && !targetDir) {
    toast('Indiquez le dossier cible du projet.', true);
    document.getElementById('intTargetDir')?.focus();
    return;
  }
  const resp = await fetch('/api/integrations/apply', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      client, scope, target_dir: targetDir, profile, http_url: httpUrl,
      write_instructions: writeInstr, dry_run: Boolean(dryRun)
    })
  });
  const data = await resp.json();
  if (!resp.ok) {
    resBox.innerHTML = '<p style="color:#991B1B;">' + escHtml(data.message || data.error || 'Échec application') + '</p>';
    toast(data.message || 'Échec application intégration.', true);
    return;
  }
  const files = []
    .concat(data.config_path ? [data.config_path] : [])
    .concat(data.written_files || [])
    .concat(data.instructions_written || []);
  const uniq = Array.from(new Set(files));
  resBox.innerHTML = '<div><strong>' + (data.dry_run ? 'Prévisualisation (dry-run)' : 'Configuration appliquée') + ' :</strong></div>'
    + (uniq.length ? '<ul>' + uniq.map(f => '<li><code>' + escHtml(f) + '</code></li>').join('') + '</ul>' : '<p class="muted">Aucun fichier généré.</p>');
  toast(data.dry_run ? 'Prévisualisation prête.' : 'Configuration appliquée dans le dossier cible.');
}
function toggleWizardModeOpts() {
  const mode = document.getElementById('wizMode')?.value || '';
  const box = document.getElementById('wizDatOpts');
  if (box) box.style.display = (mode === 'dat' || mode === 'pre-audit+dat') ? 'block' : 'none';
}
function updateWizardStepper() {
  const src = (document.getElementById('wizSource')?.value || '').trim();
  document.getElementById('stepInd1')?.classList.toggle('ready', Boolean(src));
}
function applyWizardPreset(relDir) {
  if (!relDir) return;
  const sub = document.getElementById('wizOutSubdir');
  if (sub) sub.value = relDir === '.' ? '' : relDir;
  toast('Sous-dossier pré-rempli : ' + relDir);
}
function setReviewMode(mode) {
  const isDat = mode === 'dat';
  document.getElementById('rvModeAudit')?.classList.toggle('active', !isDat);
  document.getElementById('rvModeDat')?.classList.toggle('active', isDat);
  const aWrap = document.getElementById('rvAuditWrap');
  const dWrap = document.getElementById('rvDatWrap');
  if (aWrap) aWrap.style.display = isDat ? 'none' : 'block';
  if (dWrap) dWrap.style.display = isDat ? 'block' : 'none';
}
function openDatReview(datRelPath) {
  showTab('panelReview');
  setReviewMode('dat');
  const sel = document.getElementById('rvDatSelect');
  if (sel) sel.value = datRelPath;
  loadDatReview(datRelPath);
}
async function loadDatReview(datRelPath) {
  const list = document.getElementById('rvDatList');
  const sum = document.getElementById('rvDatSummary');
  if (!list || !sum) return;
  if (!datRelPath) { sum.textContent = ''; list.innerHTML = '<p class="muted">Sélectionnez un instantané DAT.</p>'; return; }
  const resp = await fetch('/api/dat/review?dat_rel_path=' + encodeURIComponent(datRelPath));
  const data = await resp.json();
  if (!resp.ok) { toast(data.message || 'Impossible de charger la file DAT.', true); return; }
  const comp = (data.completeness && data.completeness.status) || 'PARTIAL';
  sum.textContent = 'Composant : ' + data.component_id + ' · Complétude : ' + comp + ' · ADR validées : ' + data.adrs_validated_count + ' · Éléments en attente : ' + (data.items || []).length;
  if (!(data.items || []).length) {
    list.innerHTML = '<p class="muted">Aucune proposition d’ADR ni divergence en attente de validation humaine.</p>';
    return;
  }
  list.innerHTML = data.items.map(it => {
    const actions = it.kind === 'adr'
      ? ('<button type="button" class="btn btn-primary" onclick="decideDatItem(\\'' + escHtml(datRelPath) + '\\',\\'adr\\',\\'' + escHtml(it.id) + '\\',\\'validate\\')">Valider ADR</button>'
         + '<button type="button" class="btn" onclick="decideDatItem(\\'' + escHtml(datRelPath) + '\\',\\'adr\\',\\'' + escHtml(it.id) + '\\',\\'reject\\')">Rejeter</button>')
      : ('<button type="button" class="btn btn-primary" onclick="decideDatItem(\\'' + escHtml(datRelPath) + '\\',\\'divergence\\',\\'' + escHtml(it.id) + '\\',\\'ack\\')">Acquitter divergence</button>');
    return '<div class="step-box" style="margin-bottom:10px;">'
      + '<strong>[' + escHtml(it.kind.toUpperCase()) + ' · ' + escHtml(it.id) + '] ' + escHtml(it.title) + '</strong>'
      + '<div class="muted" style="margin:4px 0;">' + escHtml(it.detail || '') + '</div>'
      + '<div class="row-inline" style="margin-top:6px;">' + actions + '</div></div>';
  }).join('');
}
async function decideDatItem(datRelPath, kind, id, decision) {
  const reviewer = document.getElementById('rvReviewer')?.value.trim() || 'architect';
  const resp = await fetch('/api/dat/review/decision', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ dat_rel_path: datRelPath, kind, id, decision, reviewer })
  });
  const data = await resp.json();
  if (!resp.ok) { toast(data.message || 'Décision DAT refusée.', true); return; }
  toast('Décision DAT enregistrée et livrables régénérés.');
  loadDatReview(datRelPath);
  refreshGallery();
}
async function loadDatMappings() {
  const box = document.getElementById('datMappingsTable');
  if (!box) return;
  try {
    const resp = await fetch('/api/dat/mappings');
    if (!resp.ok) return;
    const data = await resp.json();
    const list = data.mappings || [];
    if (!list.length) { box.innerHTML = '<p class="muted">Aucun mapping Git ↔ Déploiement déclaré.</p>'; return; }
    box.innerHTML = '<table><thead><tr><th>Component</th><th>Fournisseur</th><th>Projet / Space</th><th>Statut</th><th>Validé par</th><th>Actions</th></tr></thead><tbody>'
      + list.map(m => {
        const pill = m.status === 'VALIDATED' ? 'pill-ok' : (m.status === 'REJECTED' ? 'pill-bad' : 'pill-warn');
        return '<tr><td><strong>' + escHtml(m.component_id) + '</strong></td><td>' + escHtml(m.provider) + '</td>'
          + '<td><code>' + escHtml(m.project_id || '-') + '</code> / ' + escHtml(m.space_id || '-') + '</td>'
          + '<td><span class="pill ' + pill + '">' + escHtml(m.status) + '</span></td>'
          + '<td>' + escHtml(m.validated_by || '—') + '</td>'
          + '<td class="row-inline"><button type="button" class="btn btn-primary" onclick="updateDatMappingStatus(\\'' + escHtml(m.component_id) + '\\',\\'' + escHtml(m.project_id || '') + '\\',\\'validate\\')">Valider</button>'
          + '<button type="button" class="btn" onclick="updateDatMappingStatus(\\'' + escHtml(m.component_id) + '\\',\\'' + escHtml(m.project_id || '') + '\\',\\'reject\\')">Rejeter</button></td></tr>';
      }).join('') + '</tbody></table>';
  } catch (e) {}
}
async function proposeDatMapping() {
  const component_id = document.getElementById('mapCompId')?.value.trim();
  const provider = document.getElementById('mapProvider')?.value.trim() || 'octopus';
  const instance_url = document.getElementById('mapInstanceUrl')?.value.trim() || null;
  const space_id = document.getElementById('mapSpaceId')?.value.trim() || null;
  const project_id = document.getElementById('mapProjectId')?.value.trim();
  const actor = document.getElementById('rvReviewer')?.value.trim() || 'architect';
  if (!component_id || !project_id) { toast('Component ID et Project ID requis.', true); return; }
  const resp = await fetch('/api/dat/mappings', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'propose', component_id, provider, instance_url, space_id, project_id, actor })
  });
  const data = await resp.json();
  if (!resp.ok) { toast(data.message || 'Échec proposition mapping.', true); return; }
  toast('Mapping proposé pour ' + component_id + '.');
  loadDatMappings();
}
async function updateDatMappingStatus(component_id, project_id, action) {
  const actor = document.getElementById('rvReviewer')?.value.trim() || 'architect';
  const resp = await fetch('/api/dat/mappings', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action, component_id, project_id: project_id || null, actor })
  });
  const data = await resp.json();
  if (!resp.ok) { toast(data.message || 'Action mapping échouée.', true); return; }
  toast('Mapping ' + (action === 'validate' ? 'validé' : 'rejeté') + '.');
  loadDatMappings();
}
async function runDatCompare() {
  const b = document.getElementById('datCmpBase')?.value;
  const c = document.getElementById('datCmpCurr')?.value;
  const out = document.getElementById('datCmpResult');
  if (!b || !c) { out.innerHTML = '<p class="muted">Sélectionnez deux instantanés DAT.</p>'; return; }
  if (b === c) { out.innerHTML = '<p class="muted">Choisissez deux instantanés différents.</p>'; return; }
  const resp = await fetch('/api/dat/compare', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ baseline_rel_path: b, current_rel_path: c })
  });
  const data = await resp.json();
  if (!resp.ok) { out.innerHTML = '<p style="color:#991B1B;">' + escHtml(data.message || data.error) + '</p>'; return; }
  const envRows = (data.deployment_version_changes || []).map(x => [x.environment, (x.baseline_version || 'N/A') + ' → ' + (x.current_version || 'N/A')]);
  out.innerHTML = '<div class="step-box"><strong>Complétude :</strong> ' + escHtml(data.completeness_change.baseline) + ' → ' + escHtml(data.completeness_change.current)
    + ' · <strong>Nouvelles divergences :</strong> ' + (data.new_divergences || []).length
    + ' · <strong>Résolues :</strong> ' + (data.resolved_divergences || []).length + '</div>'
    + compareTable('Versions déployées par environnement', envRows, r => r)
    + compareTable('Nouvelles divergences', data.new_divergences || [], d => [d.severity, d.title])
    + compareTable('Divergences résolues', data.resolved_divergences || [], d => [d.severity, d.title]);
}
function openCmdPalette() {
  const ov = document.getElementById('cmdPalette');
  if (!ov) return;
  ov.classList.add('open');
  const inp = document.getElementById('cmdPaletteInput');
  if (inp) { inp.value = ''; inp.focus(); }
  renderCmdPalette();
}
function closeCmdPalette() {
  document.getElementById('cmdPalette')?.classList.remove('open');
}
function renderCmdPalette() {
  const box = document.getElementById('cmdPaletteList');
  if (!box) return;
  const q = (document.getElementById('cmdPaletteInput')?.value || '').trim().toLowerCase();
  const entries = [
    { label: 'Onglet : Galerie & Comparaison', hint: 'Tab', run: () => showTab('panelGallery') },
    { label: 'Onglet : Portefeuille SI (Matrice & Kafka Transverse)', hint: 'Tab', run: () => showTab('panelPortfolio') },
    { label: 'Onglet : Nouvel Audit / Auto-DAT (Wizard)', hint: 'Tab', run: () => showTab('panelWizard') },
    { label: 'Onglet : Instruction (Audit & DAT)', hint: 'Tab', run: () => showTab('panelReview') },
    { label: 'Onglet : Auto-DAT & Mappings', hint: 'Tab', run: () => showTab('panelDat') },
    { label: 'Onglet : Référentiel & Packs', hint: 'Tab', run: () => showTab('panelPacks') },
    { label: 'Onglet : Connecter IA', hint: 'Tab', run: () => showTab('panelIntegrations') },
    { label: 'Action : Basculer Mode Sombre / Clair', hint: 'Thème', run: () => toggleDarkMode() },
    { label: 'Suite ARGOS : Argos Explorer (Kafka & Flink SQL)', hint: 'EXP', run: () => window.open('http://localhost:8080/', '_blank', 'noopener,noreferrer') },
    { label: 'Suite ARGOS : Argos Supervisor (Supervision & AMIS)', hint: 'SUP', run: () => window.open('http://localhost:8081/', '_blank', 'noopener,noreferrer') },
    { label: 'Suite ARGOS : Argos RAG (Base documentaire)', hint: 'RAG', run: () => window.open('http://localhost:8088/', '_blank', 'noopener,noreferrer') },
    { label: 'Suite ARGOS : Argos Portal', hint: 'PTL', run: () => window.open('https://devdownin.github.io/Argos/', '_blank', 'noopener,noreferrer') },
  ];
  (GALLERY_PROJECTS || []).forEach(p => {
    entries.push({
      label: 'Projet : ' + p.project + (p.kind === 'dat' ? ' (DAT)' : ''),
      hint: p.dat_completeness || p.cat_verdict || p.kind,
      run: () => {
        if (p.results_rel_path) openReview(p.results_rel_path);
        else if (p.dat_json_rel) openDatReview(p.dat_json_rel);
        else showTab('panelGallery');
      }
    });
  });
  const filtered = entries.filter(e => !q || e.label.toLowerCase().includes(q) || String(e.hint || '').toLowerCase().includes(q)).slice(0, 12);
  window._CMD_ITEMS = filtered;
  box.innerHTML = filtered.map((e, i) => '<button type="button" class="cmd-item" onclick="runCmdItem(' + i + ')"><span>' + escHtml(e.label) + '</span><span class="muted">' + escHtml(e.hint) + '</span></button>').join('')
    || '<p class="muted">Aucun résultat.</p>';
}
function runCmdItem(idx) {
  const it = (window._CMD_ITEMS || [])[idx];
  closeCmdPalette();
  if (it && it.run) it.run();
}
function applyHashNavigation() {
  const raw = (location.hash || '').replace(/^#/, '');
  if (!raw) return;
  const parts = raw.split('&');
  const slug = parts[0];
  const panelId = HASH_TAB[slug];
  if (!panelId) return;
  showTab(panelId, null, true);
  if (panelId === 'panelGallery') {
    const arg = k => (parts.find(x => x.startsWith(k + '=')) || '').slice(k.length + 1);
    if (arg('vue') || arg('affichage')) GAL_VIEW.set(arg('vue'), arg('affichage'));
  }
  if (panelId === 'panelReview') {
    const auditPair = parts.find(x => x.startsWith('audit='));
    if (auditPair) {
      const path = decodeURIComponent(auditPair.slice(6));
      if (path && RV.path !== path) openReview(path);
    }
  }
}
window.addEventListener('hashchange', applyHashNavigation);
window.addEventListener('DOMContentLoaded', () => {
  const sharedTheme = readSharedArgosTheme();
  if (sharedTheme === 'dark' || sharedTheme === 'light') {
    applyDarkMode(sharedTheme === 'dark');
  } else {
    try {
      if (localStorage.getItem('myarchitec-dark-mode') === '1') applyDarkMode(true);
    } catch (e) {}
  }
  const modeBadge = document.getElementById('studioModeBadge');
  if (modeBadge) {
    if (STUDIO_BOOT.allow_exec) {
      modeBadge.textContent = 'Outils isolés autorisés (--allow-exec)';
      modeBadge.className = 'pill pill-warn';
    } else {
      modeBadge.textContent = 'Mode lecture seule';
      modeBadge.className = 'pill pill-muted';
    }
  }
  if (STUDIO_BOOT.allow_exec) document.getElementById('wizExecWrap').style.display = 'flex';
  loadRecentSources();
  renderPacksCatalog(STUDIO_BOOT.packs || []);
  const allPackOpt = document.getElementById('wizPackAllOpt');
  if (allPackOpt && Array.isArray(STUDIO_BOOT.packs) && STUDIO_BOOT.packs.length) {
    const totalReq = STUDIO_BOOT.packs.reduce((a, p) => a + Number(p.count || 0), 0);
    allPackOpt.textContent = 'Tous les packs (' + totalReq + ' exigences)';
  }
  GAL_VIEW = pvSetup({
    name: 'projets', bar: document.getElementById('galBar'), el: document.getElementById('galleryGrid'), items: () => GAL_LIST, all: () => GALLERY_PROJECTS.map(pvItem),
    head: ['Projet', 'Langages', 'Score', 'Verdict CAT', 'Crit. / Élev.', 'À instruire', 'Actions'], row: galleryRow, card: galleryCard,
    empty: 'Aucun dossier ne correspond aux filtres sélectionnés.', onChange: () => syncUrlHash('panelGallery')
  });
  SI_VIEW = pvSetup({
    name: 'portefeuille', bar: document.getElementById('siBar'), el: document.getElementById('siPortfolioMatrix'), items: () => ((PORTFOLIO_DATA && PORTFOLIO_DATA.projects) || []).map(pvItem),
    head: ['Projet', 'Langages', 'Maturité', 'Verdict CAT', 'Crit. / Élev.', 'P0', 'Hors code', 'Auto-DAT', 'Kafka', 'Livrables'], row: portfolioRow
  });
  renderGallery(STUDIO_BOOT.projects || []);
  renderPortfolio(STUDIO_BOOT.portfolio || null);
  loadIntegrations();
  try { document.getElementById('rvReviewer').value = localStorage.getItem('myarchitec-reviewer') || ''; } catch (e) {}
  document.getElementById('galleryGrid').addEventListener('click', ev => {
    const hub = ev.target.closest('[data-open-hub]');
    if (hub) { openProjectHub(hub.dataset.openHub); return; }
    const b = ev.target.closest('[data-review]');
    if (b) { openReview(b.dataset.review); return; }
    const dr = ev.target.closest('[data-dat-review]');
    if (dr) { openDatReview(dr.dataset.datReview); return; }
    const ex = ev.target.closest('[data-exec-dir]');
    if (ex) { buildExecDocx(ex.dataset.execDir); return; }
    const jr = ev.target.closest('[data-jira]');
    if (jr) { exportProjectJira(jr.dataset.jira); return; }
    const cp = ev.target.closest('[data-copy-proj]');
    if (cp) { copyProjectSummary(cp.dataset.copyProj); }
  });
  loadDatMappings();
  updateWizardStepper();
  document.addEventListener('keydown', ev => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 'k') {
      ev.preventDefault();
      openCmdPalette();
      return;
    }
    if (ev.key === 'Escape') {
      if (document.getElementById('projectHubOverlay')?.classList.contains('open')) closeProjectHub();
      if (document.getElementById('cmdPalette')?.classList.contains('open')) closeCmdPalette();
    }
  });
  document.getElementById('panelIntegrations').addEventListener('click', ev => {
    const btn = ev.target.closest('[data-copy-id]');
    if (btn) {
      ev.preventDefault();
      ev.stopPropagation();
      copyIntSnippet(btn.dataset.copyId);
    }
  });
  document.getElementById('rvQueue').addEventListener('click', ev => {
    const b = ev.target.closest('.q-item');
    if (b) { RV.idx = Number(b.dataset.idx); renderReview(); }
  });
  document.getElementById('rvCard').addEventListener('click', ev => {
    const b = ev.target.closest('.dec');
    if (b && !b.disabled) submitDecision(b.dataset.dec);
  });
  document.addEventListener('keydown', ev => {
    if (!document.getElementById('panelReview').classList.contains('active')) return;
    if (ev.target.closest('input, textarea, select') || ev.ctrlKey || ev.metaKey || ev.altKey) return;
    if (ev.key === 'ArrowDown' || ev.key.toLowerCase() === 'j') { ev.preventDefault(); moveReviewStep(1); return; }
    if (ev.key === 'ArrowUp' || ev.key.toLowerCase() === 'k') { ev.preventDefault(); moveReviewStep(-1); return; }
    const map = { c: 'compliant', p: 'partially_compliant', n: 'non_compliant', a: 'not_applicable', v: 'confirm', e: 'dismiss', s: 'skip' };
    const dec = map[ev.key.toLowerCase()];
    if (!dec) return;
    const btn = document.querySelector('#rvCard .dec[data-dec="' + dec + '"]');
    if (btn && !btn.disabled) { ev.preventDefault(); submitDecision(dec); }
  });
  applyHashNavigation();
  resumeRunningJobs();
  loadPortfolioTrends();
});
async function loadPortfolioTrends() {
  const sec = document.getElementById('secPortfolioTrends');
  const box = document.getElementById('portfolioTrends');
  const siSec = document.getElementById('secSiTrends');
  const siBox = document.getElementById('siPortfolioTrends');
  if (!sec && !siSec) return;
  try {
    const r = await fetch('/api/history');
    if (!r.ok) return;
    const data = await r.json();
    const multi = (data.series || []).filter(s => s.snapshots_count >= 2);
    if (!multi.length) {
      if (sec) sec.style.display = 'none';
      if (siSec) siSec.style.display = 'none';
      return;
    }
    const TREND_FR = { improving: 'En hausse', regressing: 'En baisse', stable: 'Stable' };
    const htmlCards = multi.map(s => {
      const cls = s.trend_direction === 'improving' ? 'pill-ok' : (s.trend_direction === 'regressing' ? 'pill-bad' : 'pill-muted');
      const label = TREND_FR[s.trend_direction] || s.trend_direction;
      const dScore = s.deltas.score_vs_previous;
      const dP01 = s.deltas.open_p0_p1_vs_previous;
      const latestStale = (s.points && s.points.length) ? (s.points[s.points.length - 1].stale_count || 0) : 0;
      const stalePill = latestStale > 0 ? ' <span class="pill pill-warn">STALE : ' + latestStale + '</span>' : '';
      const p01Txt = ' · P0/P1 ' + (dP01 > 0 ? '+' + dP01 : dP01);
      return '<div class="card" style="flex:1;min-width:min(300px,100%);"><div class="card-head" style="flex-wrap:wrap;gap:4px 10px;"><h3>' + escHtml(s.project) + '</h3><div><span class="pill ' + cls + '">' + escHtml(label) + ' (' + (dScore >= 0 ? '+' : '') + dScore + escHtml(p01Txt) + ' depuis le précédent)</span>' + stalePill + '</div></div><div>' + (s.trend_svg || '') + '</div></div>';
    }).join('');
    if (sec && box) { sec.style.display = 'block'; box.innerHTML = htmlCards; }
    if (siSec && siBox) { siSec.style.display = 'block'; siBox.innerHTML = htmlCards; }
  } catch (e) {
    toast('Impossible de charger les tendances multi-audits.', true);
  }
}
async function runBatchConfirm() {
  if (!RV.path || !RV.data || !RV.data.items) return;
  const pending = RV.data.items.filter(it => !it.done && (it.kind === 'finding' || it.kind === 'spec_item' || it.origin === 'deterministic')).slice(0, 20);
  if (!pending.length) { toast('Aucun élément éligible à la confirmation par lot.'); return; }
  const btn = document.getElementById('btnRvBatchConfirm');
  const prevTxt = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = 'Application (' + pending.length + ')…'; }
  const reviewer = (document.getElementById('rvReviewer')?.value || '').trim();
  const payload = {
    results_rel_path: RV.path,
    items: pending.map(it => ({ kind: it.kind, id: it.id, decision: 'confirm', reviewer, justification: 'Confirmation par lot Studio.' })),
  };
  try {
    const r = await fetch('/api/review/batch', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
    const res = await r.json();
    if (!r.ok) { toast(res.message || 'Erreur revue par lot.', true); return; }
    if (res.queue) {
      RV.data = res.queue;
      renderReview();
      const undoBtn = document.getElementById('btnRvUndo');
      if (undoBtn) undoBtn.disabled = !res.queue.undo_available;
    }
    const errSuffix = (res.errors && res.errors.length) ? ' (' + res.errors.length + ' erreur(s))' : '';
    toast(res.applied_count + ' décision(s) appliquée(s) par lot.' + errSuffix, Boolean(res.errors && res.errors.length));
  } catch (e) {
    toast('Erreur réseau revue par lot.', true);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = prevTxt || 'Confirmer le lot'; }
  }
}
let _studioDrawerReturnFocus = null;
function closeStudioComponentDrawer() {
  const drawer = document.getElementById('studioCompDrawer');
  const backdrop = document.getElementById('studioCompBackdrop');
  if (drawer) { drawer.classList.remove('open'); drawer.setAttribute('aria-hidden', 'true'); }
  if (backdrop) backdrop.classList.remove('open');
  if (_studioDrawerReturnFocus && typeof _studioDrawerReturnFocus.focus === 'function') {
    _studioDrawerReturnFocus.focus();
  }
  _studioDrawerReturnFocus = null;
}
async function openStudioComponentDrawer(relDir) {
  const drawer = document.getElementById('studioCompDrawer');
  const backdrop = document.getElementById('studioCompBackdrop');
  const body = document.getElementById('studioCompBody');
  if (!drawer || !body) return;
  _studioDrawerReturnFocus = document.activeElement;
  body.innerHTML = '<p class="muted">Chargement du graphe AKM v2…</p>';
  drawer.classList.add('open');
  drawer.setAttribute('aria-hidden', 'false');
  if (backdrop) backdrop.classList.add('open');
  const closeBtn = document.getElementById('btnCloseStudioCompDrawer');
  if (closeBtn) closeBtn.focus();
  try {
    const r = await fetch('/api/graph/context?rel_path=' + encodeURIComponent(relDir || '.'));
    if (!r.ok) {
      body.innerHTML = '<p class="muted">Impossible de charger le graphe AKM v2 (HTTP ' + r.status + ').</p>';
      toast('Erreur lors du chargement du contexte composant.', true);
      return;
    }
    const ctx = await r.json();
    const comps = Object.values(ctx.components || {});
    if (!comps.length) {
      body.innerHTML = '<p class="muted">Aucun composant dans le graphe AKM v2.</p>';
      return;
    }
    body.innerHTML = comps.map(c => {
      const reqs = c.requirements || [];
      const specs = c.spec_items || [];
      const adrs = c.adrs || [];
      const srcs = c.sources || [];
      const staleBadge = (c.stale_count || 0) > 0 ? ' <span class="pill pill-warn">STALE : ' + c.stale_count + '</span>' : '';
      const reqDet = reqs.length ? '<details><summary>Exigences (' + reqs.length + ')</summary><ul>' + reqs.slice(0, 15).map(x => '<li><strong>' + escHtml(x.id) + '</strong> (' + escHtml(x.status) + ') — ' + escHtml(x.title) + '</li>').join('') + '</ul></details>' : '';
      const specDet = specs.length ? '<details><summary>Règles & Specs (' + specs.length + ')</summary><ul>' + specs.slice(0, 15).map(x => '<li><strong>' + escHtml(x.id) + '</strong> [' + escHtml(x.qualification) + '] — ' + escHtml(x.title) + '</li>').join('') + '</ul></details>' : '';
      const adrDet = adrs.length ? '<details><summary>Décisions ADR (' + adrs.length + ')</summary><ul>' + adrs.slice(0, 10).map(x => '<li><strong>' + escHtml(x.id) + '</strong> (' + escHtml(x.status) + ') — ' + escHtml(x.title) + '</li>').join('') + '</ul></details>' : '';
      const srcDet = srcs.length ? '<details><summary>Sources (' + srcs.length + ')</summary><ul>' + srcs.slice(0, 10).map(x => '<li><code>' + escHtml(x.file) + ':' + escHtml(x.start_line) + '</code></li>').join('') + '</ul></details>' : '';
      return '<div class="card" style="margin-bottom:10px;"><div class="card-head"><h4>' + escHtml(c.name) + '</h4><div><span class="pill pill-muted">' + escHtml(c.status) + '</span>' + staleBadge + '</div></div><div class="muted">Exigences : ' + reqs.length + ' · Specs : ' + specs.length + ' · ADR : ' + adrs.length + ' · Sources : ' + srcs.length + '</div>' + reqDet + specDet + adrDet + srcDet + '</div>';
    }).join('');
  } catch (e) {
    body.innerHTML = '<p class="muted">Erreur réseau lors du chargement du graphe AKM v2.</p>';
    toast('Erreur réseau lors du chargement du contexte composant.', true);
  }
}
document.addEventListener('keydown', ev => {
  if (ev.key === 'Escape') {
    const drawer = document.getElementById('studioCompDrawer');
    if (drawer && drawer.classList.contains('open')) closeStudioComponentDrawer();
  }
});
</script>
<div id="studioCompBackdrop" class="studio-drawer-backdrop" onclick="closeStudioComponentDrawer()"></div>
<aside id="studioCompDrawer" class="studio-drawer" role="dialog" aria-modal="true" aria-label="Contexte composant AKM v2" aria-hidden="true">
  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;">
    <strong>Contexte Composant (AKM v2)</strong>
    <button type="button" id="btnCloseStudioCompDrawer" class="btn" onclick="closeStudioComponentDrawer()">Fermer</button>
  </div>
  <div id="studioCompBody"></div>
</aside>
</body>
</html>"""


def create_studio_app(
    reports_dir: str | Path = "./audit-output",
    *,
    allow_exec: bool = False,
) -> Starlette:
    """Construit l'application ASGI Starlette pour Argos Architect Studio (`myarchitec ui`)."""
    root = Path(reports_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)

    jobs_lock = threading.Lock()
    jobs: dict[str, dict[str, Any]] = {}
    jobs_file = root / ".myarchitec-studio" / "jobs.json"

    def _persist_jobs_locked() -> None:
        """Écrit les 30 derniers jobs sur disque (appelé sous `jobs_lock`)."""
        try:
            jobs_file.parent.mkdir(parents=True, exist_ok=True)
            recent = list(jobs.values())[-30:]
            tmp = jobs_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(recent, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(jobs_file)
        except OSError:
            pass

    def _restore_jobs() -> None:
        """Recharge l'historique : un job resté « running » a été interrompu par l'arrêt du Studio."""
        if not jobs_file.is_file():
            return
        try:
            saved = json.loads(jobs_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for job in saved if isinstance(saved, list) else []:
            if not isinstance(job, dict) or not job.get("job_id"):
                continue
            if job.get("status") == "running":
                job["status"] = "interrupted"
                job["phase"] = "Interrompu"
                job["error"] = "Studio arrêté pendant l'exécution : relancez le job."
            jobs[str(job["job_id"])] = job

    _restore_jobs()

    def _update_job(job_id: str, **updates: Any) -> None:
        with jobs_lock:
            job = jobs.get(job_id)
            if not job:
                return
            log_msg = updates.pop("log", None)
            job.update(updates)
            if log_msg:
                job["logs"].append(f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] {log_msg}")
            _persist_jobs_locked()

    def _artifact_links_for_dir(target_dir: Path) -> list[dict[str, str]]:
        candidates: list[tuple[Path | None, str]] = [
            (target_dir / "synthese.html", "Synthèse d'une page"),
            (target_dir / "synthese.docx", "Synthèse d'une page (.docx)"),
            (target_dir / "quoi-de-neuf.docx", "Quoi de neuf (.docx)"),
            (target_dir / "questions.docx", "Questions ouvertes (.docx)"),
            (target_dir / "audit-dashboard.html", "Ouvrir Portail HTML"),
            (next(iter(sorted(target_dir.glob("audit-executive-*.docx"), reverse=True)), None), "Synthèse CODIR (.docx)"),
            (next(iter(sorted(target_dir.glob("audit-architecture-*.docx"), reverse=True)), None), "Rapport Word (.docx)"),
            (target_dir / "specs" / "specs-dashboard.html", "Portail Spécifications"),
            (next(iter(sorted((target_dir / "specs").glob("specifications-*.docx"), reverse=True)), None) if (target_dir / "specs").is_dir() else None, "Specs Word (.docx)"),
            (target_dir / "daa" / "daa.html", "Architecture applicative"),
            (target_dir / "daa" / "daa.docx", "Architecture applicative (.docx)"),
            (target_dir / "dex" / "dex.html", "Dossier d'exploitation"),
            (target_dir / "dex" / "dex.docx", "Dossier d'exploitation (.docx)"),
            (target_dir / "dat.html", "Ouvrir DAT arc42"),
            (target_dir / "dat" / "dat.html", "Ouvrir DAT arc42"),
            (target_dir / "dat.docx", "Architecture technique (.docx)"),
            (target_dir / "dat" / "dat.docx", "Architecture technique (.docx)"),
            (target_dir / "kafka-flow.html", "Flux Kafka HTML"),
            (target_dir / "index.html", "Projets du portefeuille"),
            (target_dir / "_portfolio" / "index.html", "Projets du portefeuille"),
            (target_dir / "kafka" / "kafka-landscape.html", "Kafka Transverse HTML"),
            (target_dir / "_portfolio" / "kafka" / "kafka-landscape.html", "Kafka Transverse HTML"),
            (target_dir / "kafka" / "kafka-landscape.docx", "Kafka Transverse (.docx)"),
            (target_dir / "_portfolio" / "kafka" / "kafka-landscape.docx", "Kafka Transverse (.docx)"),
            (target_dir / "system" / "system-landscape.html", "Vue système HTML"),
            (target_dir / "_portfolio" / "system" / "system-landscape.html", "Vue système HTML"),
            (target_dir / "system" / "system-landscape.docx", "Vue système (.docx)"),
            (target_dir / "_portfolio" / "system" / "system-landscape.docx", "Vue système (.docx)"),
        ]
        out_links: list[dict[str, str]] = []
        for path, label in candidates:
            if path and path.is_file():
                try:
                    rel = path.resolve().relative_to(root).as_posix()
                    out_links.append({"label": label, "rel_path": rel})
                except ValueError:
                    pass
        return out_links

    def _run_job_worker(job_id: str, params: dict[str, Any]) -> None:
        try:
            mode = params["mode"]
            source_path = params.get("source_path") or ""
            ref = params.get("ref")
            target_dir = Path(params["output_dir"])
            audience = params.get("audience") or "full"
            profiles = params.get("profiles") or ["auto"]
            arch_docs = params.get("arch_doc_paths") or []
            run_tools = bool(params.get("run_tools") and allow_exec)

            if mode == "pre-audit":
                _update_job(job_id, phase="Pré-collecte déterministe (Phases 1–3 + heuristiques)", progress=25, log="Lancement bootstrap_audit...")
                boot = bootstrap_audit_workspace(
                    source_path=source_path,
                    output_dir=target_dir,
                    ref=ref,
                    profiles=profiles,
                    arch_doc_paths=arch_docs,
                    run_tools=run_tools,
                    allow_exec=run_tools,
                )
                _update_job(job_id, phase="Génération des livrables Word & Portail HTML", progress=75, log=f"Exigences chargées : {boot['overview']['requirements_count']}")
                generate_report(
                    audit_results_path=boot["files"]["audit_results"],
                    output_dir=target_dir,
                    source_path=source_path,
                    formats=("docx", "md", "html"),
                    audience=audience,
                )
            elif mode == "spec-discover":
                _update_job(job_id, phase="Découverte des spécifications & surfaces", progress=40, log="Extraction topologie & surfaces...")
                specs_dir = target_dir / "specs"
                bootstrap_spec_workspace(
                    source_path=source_path,
                    output_dir=specs_dir,
                    ref=ref,
                    render_initial_docs=True,
                )
            elif mode == "pre-audit+specs":
                _update_job(job_id, phase="Phase 1/3 — Pré-audit d'architecture", progress=20, log="Lancement bootstrap_audit...")
                boot = bootstrap_audit_workspace(
                    source_path=source_path,
                    output_dir=target_dir,
                    ref=ref,
                    profiles=profiles,
                    arch_doc_paths=arch_docs,
                    run_tools=run_tools,
                    allow_exec=run_tools,
                )
                _update_job(job_id, phase="Phase 2/3 — Découverte des spécifications", progress=55, log="Extraction des spécifications...")
                bootstrap_spec_workspace(
                    source_path=source_path,
                    output_dir=target_dir / "specs",
                    ref=ref,
                    audit_results_path=boot["files"]["audit_results"],
                    render_initial_docs=True,
                )
                _update_job(job_id, phase="Phase 3/3 — Consolidation du dossier unifié", progress=85, log="Consolidation HTML + DOCX + dossier-index.md...")
                build_project_dossier(output_dir=target_dir, audience=audience)
            elif mode == "dossier":
                _update_job(job_id, phase="Consolidation du dossier", progress=50, log=f"Génération audience={audience}...")
                build_project_dossier(output_dir=target_dir, audience=audience)
            elif mode == "dat":
                from myarchitec.dat import generate_dat

                _update_job(job_id, phase="Extraction AKM & génération DAT arc42", progress=40, log="Lancement generate_dat...")
                default_map = root / ".myarchitec-studio" / "deployment-mappings.yml"
                map_arg = params.get("mapping_file") or (str(default_map) if default_map.is_file() else None)
                generate_dat(
                    source_path=source_path,
                    output_dir=target_dir,
                    ref=ref,
                    mapping_file=map_arg,
                    octopus_snapshot_path=params.get("octopus_snapshot_path"),
                    strict_mode=bool(params.get("strict_mode", False)),
                    stale_after_days=int(params.get("stale_after_days") or 7),
                )
            elif mode == "pre-audit+dat":
                from myarchitec.dat import generate_dat

                _update_job(job_id, phase="Phase 1/2 — Pré-audit d'architecture", progress=25, log="Lancement bootstrap_audit...")
                boot = bootstrap_audit_workspace(
                    source_path=source_path,
                    output_dir=target_dir,
                    ref=ref,
                    profiles=profiles,
                    arch_doc_paths=arch_docs,
                    run_tools=run_tools,
                    allow_exec=run_tools,
                )
                generate_report(
                    audit_results_path=boot["files"]["audit_results"],
                    output_dir=target_dir,
                    source_path=source_path,
                    formats=("docx", "md", "html"),
                    audience=audience,
                )
                _update_job(job_id, phase="Phase 2/2 — Génération DAT arc42", progress=70, log="Lancement generate_dat...")
                default_map = root / ".myarchitec-studio" / "deployment-mappings.yml"
                map_arg = params.get("mapping_file") or (str(default_map) if default_map.is_file() else None)
                generate_dat(
                    source_path=source_path,
                    output_dir=target_dir / "dat",
                    ref=ref,
                    mapping_file=map_arg,
                    octopus_snapshot_path=params.get("octopus_snapshot_path"),
                    strict_mode=bool(params.get("strict_mode", False)),
                    stale_after_days=int(params.get("stale_after_days") or 7),
                )
            elif mode == "all-in-one":
                from myarchitec.daa import generate_daa
                from myarchitec.dat import generate_dat
                from myarchitec.dex import generate_dex

                remember_dossier(target_dir)
                with use_project(source_path, ref=ref, output_dirs=(target_dir,)) as project:
                    _update_job(job_id, phase="Phase 1/4 — Pré-audit d'architecture", progress=20, log="Lancement bootstrap_audit...")
                    boot = bootstrap_audit_workspace(
                        source_path=source_path,
                        output_dir=target_dir,
                        ref=ref,
                        profiles=profiles,
                        arch_doc_paths=arch_docs,
                        run_tools=run_tools,
                        allow_exec=run_tools,
                    )
                    _update_job(job_id, phase="Phase 2/4 — Architecture applicative (DAA)", progress=45, log="Lecture des surfaces, du modèle de données et des flux...")
                    bootstrap_spec_workspace(
                        source_path=source_path,
                        output_dir=target_dir / "specs",
                        ref=ref,
                        audit_results_path=boot["files"]["audit_results"],
                        render_initial_docs=bool(params.get("with_specs") or project.config.with_specs),
                        project_name=project.config.project_name,
                    )
                    generate_daa(source_path, target_dir / "daa", ref=ref)
                    generate_dex(source_path, target_dir / "dex", ref=ref, project_name=project.config.project_name)
                    _update_job(job_id, phase="Phase 3/4 — Génération Auto-DAT arc42 (C4)", progress=70, log="Lancement generate_dat...")
                    default_map = root / ".myarchitec-studio" / "deployment-mappings.yml"
                    map_arg = params.get("mapping_file") or (str(default_map) if default_map.is_file() else None)
                    generate_dat(
                        source_path=source_path,
                        output_dir=target_dir / "dat",
                        ref=ref,
                        mapping_file=map_arg,
                        octopus_snapshot_path=params.get("octopus_snapshot_path"),
                        strict_mode=bool(params.get("strict_mode", False)),
                        stale_after_days=int(params.get("stale_after_days") or 7),
                    )
                    _update_job(job_id, phase="Phase 4/4 — Consolidation du dossier unifié", progress=90, log="Consolidation Word + HTML + barre croisée...")
                    build_project_dossier(
                        output_dir=target_dir,
                        audience=audience,
                        source_path=source_path,
                        strict_cross_validation=False,
                    )
            elif mode == "portfolio":
                from myarchitec.cli import run_analyze
                from myarchitec.portfolio import analyze_portfolio

                def analyze_project(repo: Path, folder: Path) -> dict[str, Any]:
                    return run_analyze(str(repo), output_dir=folder, profile="full", strict=bool(params.get("strict_mode")),
                                       audience=params.get("audience"), packs=",".join(params.get("profiles") or []) or None,
                                       with_specs=params.get("with_specs") or None, allow_exec=run_tools)

                base_port = target_dir if target_dir.name == "_portfolio" else (target_dir / "_portfolio")
                base_port.mkdir(parents=True, exist_ok=True)
                port = analyze_portfolio(source_path, base_port, analyze=analyze_project,
                                         progress=lambda step: _update_job(job_id, phase=step, progress=50, log=step))
                for note in port["notes"]:
                    _update_job(job_id, log=f"Attention : {note}")
            else:
                raise ValueError(f"Mode de job inconnu: {mode}")

            fill_toc_page_numbers(target_dir.rglob("*.docx"))
            _update_job(
                job_id,
                status="done",
                phase="Terminé",
                progress=100,
                artifact_urls=_artifact_links_for_dir(target_dir),
                log="Génération terminée avec succès.",
            )
        except Exception as exc:
            _update_job(
                job_id,
                status="failed",
                phase="Erreur",
                error=str(exc),
                log=f"ERREUR : {exc}",
            )

    async def studio_index(_request: Request) -> Response:
        boot_json = json.dumps(
            {
                "version": __version__,
                "reports_dir": str(root),
                "allow_exec": allow_exec,
                "packs": list_requirement_packs(),
                "projects": _projects(),
                "portfolio": scan_portfolio_overview(root),
            },
            ensure_ascii=False,
        ).replace("</", "<\\/")
        body = _STUDIO_HTML_TEMPLATE.replace("__STUDIO_BOOT_JSON__", boot_json)
        return HTMLResponse(body, headers={"X-Content-Type-Options": "nosniff"})

    async def api_health(_request: Request) -> Response:
        return JSONResponse(
            {
                "status": "ok",
                "app": "myarchitec-studio",
                "version": __version__,
                "reports_dir": str(root),
                "allow_exec": allow_exec,
            }
        )

    def _projects() -> list[dict[str, Any]]:
        found = scan_reports_gallery(root)
        return [{**p, "proposals_waiting": waiting(root / str(p["rel_dir"]))} for p in found]

    async def api_projects(_request: Request) -> Response:
        return JSONResponse({"reports_dir": str(root), "projects": _projects()})

    async def api_portfolio(_request: Request) -> Response:
        return JSONResponse(scan_portfolio_overview(root))

    async def api_portfolio_ontology_decision(request: Request) -> Response:
        data = await request.json()
        rel_json = str(data.get("rel_json") or "").strip()
        concept_id = str(data.get("concept_id") or "").strip()
        pair_id = str(data.get("pair_id") or "").strip()
        decision = str(data.get("decision") or "").strip()
        reviewer = str(data.get("reviewer") or "").strip()
        notes = str(data.get("notes") or "").strip()
        save_synonym = bool(data.get("save_synonym", False))
        canonical_name = str(data.get("canonical_name") or "").strip()
        if not rel_json or (not concept_id and not pair_id) or not decision:
            return JSONResponse(
                {"error": "invalid_input", "message": "rel_json, decision et concept_id ou pair_id requis."},
                status_code=400,
            )
        try:
            sl_file = _safe_file_within_root(root, rel_json)
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)
        try:
            with review_lock:
                res = apply_ontology_review_decision(
                    sl_file,
                    concept_id=concept_id,
                    pair_id=pair_id,
                    decision=decision,  # type: ignore[arg-type]
                    reviewer=reviewer,
                    notes=notes,
                    save_synonym=save_synonym,
                    canonical_name=canonical_name,
                )
        except AuditError as exc:
            return _audit_error_response(exc)
        payload = {"concept": res["concept"], "portfolio": scan_portfolio_overview(root)}
        if "synonyms_path" in res:
            payload["synonyms_path"] = res["synonyms_path"]
            payload["synonyms_count"] = res["synonyms_count"]
        return JSONResponse(payload)

    async def api_source_inspect(request: Request) -> Response:
        from myarchitec.cli import inspect_source_target

        data = await request.json()
        src = str(data.get("source_path") or "").strip()
        return JSONResponse(inspect_source_target(src))

    async def api_packs(_request: Request) -> Response:
        packs = list_requirement_packs()
        return JSONResponse({"packs": packs, "total_requirements": sum(p["count"] for p in packs)})

    async def api_integrations(request: Request) -> Response:
        raw_profile = str(request.query_params.get("profile") or "read-only").strip()
        profile: Literal["read-only", "full"] = (
            "full" if raw_profile == "full" else "read-only"
        )
        raw_mode = str(request.query_params.get("mode") or "unified").strip()
        mode: Literal["unified", "split"] = "split" if raw_mode == "split" else "unified"
        http_url = str(request.query_params.get("http_url") or "http://127.0.0.1:8090/mcp").strip() or "http://127.0.0.1:8090/mcp"
        return JSONResponse(build_all_client_snippets(profile=profile, mode=mode, http_url=http_url))

    async def api_packs_recommend(request: Request) -> Response:
        data = await request.json()
        source_path = str(data.get("source_path") or "").strip()
        ref = str(data.get("ref") or "").strip() or None
        if not source_path:
            return JSONResponse({"error": "invalid_input", "message": "source_path requis."}, status_code=400)
        try:
            inv = collect_repository_inventory(source_path=source_path, ref=ref)
            heur = run_heuristics_scan(source_path=source_path, ref=ref, stack="auto")
            rec = recommend_packs_for_inventory(inventory=inv, heuristics=heur)
            cat = load_requirements_catalog(profiles=rec)
            return JSONResponse(
                {
                    "recommended_packs": rec,
                    "requirements_count": cat["count"],
                    "cat_blocking_count": sum(
                        1 for r in cat["catalog"]["requirements"] if r.get("gate") == "blocking_cat"
                    ),
                }
            )
        except AuditError as exc:
            return _audit_error_response(exc)

    async def api_jobs_list(_request: Request) -> Response:
        with jobs_lock:
            items = list(reversed(list(jobs.values())))
        return JSONResponse({"jobs": items[:30]})

    async def api_job_detail(request: Request) -> Response:
        jid = str(request.path_params.get("job_id") or "")
        with jobs_lock:
            job = jobs.get(jid)
            if job is None:
                return JSONResponse({"error": "not_found", "message": "Job introuvable."}, status_code=404)
            return JSONResponse(dict(job))

    async def api_jobs_create(request: Request) -> Response:
        data = await request.json()
        mode = str(data.get("mode") or "pre-audit").strip()
        source_path = str(data.get("source_path") or "").strip()
        if mode != "dossier" and not source_path:
            return JSONResponse({"error": "invalid_input", "message": "source_path requis."}, status_code=400)

        raw_sub = str(data.get("output_subdir") or "").strip()
        subdir = raw_sub or _infer_subdir_from_source(source_path or "dossier")
        try:
            target_dir = root if subdir == "." else _safe_subdir_within_root(root, subdir)
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)

        audience: Literal["full", "executive"] = (
            "executive" if str(data.get("audience") or "full") == "executive" else "full"
        )
        job_id = f"JOB-{uuid.uuid4().hex[:8]}"
        job_record: dict[str, Any] = {
            "job_id": job_id,
            "mode": mode,
            "status": "running",
            "phase": "Initialisation",
            "progress": 5,
            "logs": [f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] Job créé ({mode})."],
            "artifact_urls": [],
            "error": None,
        }
        with jobs_lock:
            jobs[job_id] = job_record
            _persist_jobs_locked()

        worker_params = {
            "mode": mode,
            "source_path": source_path,
            "ref": str(data.get("ref") or "").strip() or None,
            "output_dir": str(target_dir),
            "audience": audience,
            "profiles": data.get("profiles") or ["auto"],
            "arch_doc_paths": data.get("arch_doc_paths") or [],
            "run_tools": bool(data.get("run_tools", False)),
            "mapping_file": str(data.get("mapping_file") or "").strip() or None,
            "octopus_snapshot_path": str(data.get("octopus_snapshot_path") or "").strip() or None,
            "strict_mode": bool(data.get("strict_mode", False)),
            "with_specs": bool(data.get("with_specs", False)),
            "stale_after_days": int(data.get("stale_after_days") or 7),
        }
        thread = threading.Thread(target=_run_job_worker, args=(job_id, worker_params), daemon=True)
        thread.start()
        return JSONResponse(job_record, status_code=202)

    async def api_compare(request: Request) -> Response:
        from myarchitec.report_mcp.arch_diff import compare_architecture_runs

        data = await request.json()
        b_rel = str(data.get("baseline_rel_path") or "").strip()
        c_rel = str(data.get("current_rel_path") or "").strip()
        try:
            b_file = _safe_file_within_root(root, b_rel)
            c_file = _safe_file_within_root(root, c_rel)
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)
        try:
            cmp = compare_audit_results(b_file, c_file)
            try:
                cmp["architecture_diff"] = compare_architecture_runs(b_file.parent, c_file.parent)
            except AuditError:
                pass
            return JSONResponse(cmp)
        except AuditError as exc:
            return _audit_error_response(exc)

    async def api_arch_diff(request: Request) -> Response:
        from myarchitec.report_mcp.arch_diff import compare_architecture_runs

        data = await request.json()
        b_rel = str(data.get("baseline_rel_dir") or "").strip()
        c_rel = str(data.get("current_rel_dir") or "").strip()
        if not b_rel or not c_rel:
            return JSONResponse(
                {"error": "invalid_input", "message": "baseline_rel_dir et current_rel_dir requis."},
                status_code=400,
            )
        try:
            b_dir = root if b_rel == "." else _safe_subdir_within_root(root, b_rel)
            c_dir = root if c_rel == "." else _safe_subdir_within_root(root, c_rel)
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)
        try:
            return JSONResponse(compare_architecture_runs(b_dir, c_dir))
        except AuditError as exc:
            return _audit_error_response(exc)

    async def api_kafka_flow(request: Request) -> Response:
        from myarchitec.repo_mcp.kafka_flow import filter_kafka_flow, flow_svg, load_kafka_flow

        rel_dir = str(request.query_params.get("rel_dir") or "").strip()
        try:
            target = _safe_subdir_within_root(root, rel_dir)
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)
        graph = load_kafka_flow(target)
        if graph is None:
            return JSONResponse(
                {"error": "not_found", "message": "Aucun graphe Kafka (work/kafka-flow.json) dans ce projet."},
                status_code=404,
            )
        group = request.query_params.get("group") or "auto"
        if group not in ("auto", "prefix", "none"):
            group = "auto"
        view = filter_kafka_flow(
            graph,
            request.query_params.getlist("service"),
            request.query_params.get("topic_prefix") or None,
            group,
        )
        payload = {k: view.get(k) for k in ("services", "topics", "edges", "unresolved", "view", "mermaid")}
        payload["figure"] = flow_svg(view) if view.get("edges") else ""
        return JSONResponse(payload)

    def _results_file_from(raw_rel: str) -> Path:
        target = _safe_file_within_root(root, raw_rel)
        if target.suffix.lower() != ".json" or not target.is_file():
            raise FileNotFoundError("Fichier audit-results.json introuvable.")
        return target

    review_lock = threading.Lock()
    review_undo_stack: dict[str, list[str]] = {}

    def _undo_available(r_file: Path) -> bool:
        return bool(review_undo_stack.get(str(r_file.resolve())))

    async def api_review_queue(request: Request) -> Response:
        raw_rel = str(request.query_params.get("results_rel_path") or "").strip()
        try:
            r_file = _results_file_from(raw_rel)
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)
        except FileNotFoundError as exc:
            return JSONResponse({"error": "not_found", "message": str(exc)}, status_code=404)
        try:
            payload = build_review_queue(r_file)
            payload["undo_available"] = _undo_available(r_file)
            return JSONResponse(payload)
        except AuditError as exc:
            return _audit_error_response(exc)

    async def api_review_decision(request: Request) -> Response:
        data = await request.json()
        raw_rel = str(data.get("results_rel_path") or "").strip()
        try:
            r_file = _results_file_from(raw_rel)
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)
        except FileNotFoundError as exc:
            return JSONResponse({"error": "not_found", "message": str(exc)}, status_code=404)
        try:
            # Lecture-modification-écriture d'audit-results.json : une décision à la fois.
            with review_lock:
                snapshot = r_file.read_text(encoding="utf-8")
                payload = apply_review_decision(r_file, data)
                key = str(r_file.resolve())
                stack = review_undo_stack.setdefault(key, [])
                stack.append(snapshot)
                if len(stack) > 20:
                    del stack[:-20]
                payload["undo_available"] = True
                return JSONResponse(payload)
        except AuditError as exc:
            return _audit_error_response(exc)

    async def api_review_undo(request: Request) -> Response:
        data = await request.json()
        raw_rel = str(data.get("results_rel_path") or "").strip()
        try:
            r_file = _results_file_from(raw_rel)
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)
        except FileNotFoundError as exc:
            return JSONResponse({"error": "not_found", "message": str(exc)}, status_code=404)
        try:
            with review_lock:
                key = str(r_file.resolve())
                stack = review_undo_stack.get(key) or []
                if not stack:
                    return JSONResponse(
                        {"error": "nothing_to_undo", "message": "Aucune décision à annuler."},
                        status_code=400,
                    )
                prev_raw = stack.pop()
                tmp = r_file.with_suffix(".undo.tmp")
                tmp.write_text(prev_raw, encoding="utf-8")
                tmp.replace(r_file)
                payload = build_review_queue(r_file)
                payload["undo_available"] = bool(stack)
                return JSONResponse(payload)
        except AuditError as exc:
            return _audit_error_response(exc)

    async def api_review_export_yaml(request: Request) -> Response:
        data = await request.json()
        raw_rel = str(data.get("results_rel_path") or "").strip()
        try:
            r_file = _results_file_from(raw_rel)
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)
        except FileNotFoundError as exc:
            return JSONResponse({"error": "not_found", "message": str(exc)}, status_code=404)
        try:
            with review_lock:
                res = export_human_review_sheet(audit_results_path=r_file)
            out_file = Path(str(res.get("review_sheet_path") or res.get("output_path") or "")).resolve()
            rel_out = out_file.relative_to(root).as_posix()
            res["download_url"] = f"/reports/{rel_out}"
            return JSONResponse(res)
        except AuditError as exc:
            return _audit_error_response(exc)

    def _answers_dir(raw: Any) -> Path:
        rel = str(raw or "").strip()
        return root if rel == "." else dossier_root(_safe_subdir_within_root(root, rel))

    def _answers_payload(folder: Path, data: dict[str, Any]) -> JSONResponse:
        data.pop("folder", None)
        return JSONResponse({**data, "rel_dir": folder.relative_to(root).as_posix()})

    async def api_answers_get(request: Request) -> Response:
        try:
            folder = _answers_dir(request.query_params.get("dir"))
            return _answers_payload(folder, list_answers(folder))
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)
        except AuditError as exc:
            return _audit_error_response(exc)

    async def api_answers_post(request: Request) -> Response:
        # Un formulaire d'un autre site ne peut pas envoyer ce type sans accord préalable du Studio.
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return JSONResponse({"error": "invalid_input", "message": "Contenu JSON attendu."}, status_code=415)
        data = await request.json()
        if not isinstance(data, dict):
            return JSONResponse({"error": "invalid_input", "message": "Objet JSON attendu."}, status_code=400)
        try:
            folder = _answers_dir(data.get("dir"))
            with review_lock:
                return _answers_payload(folder, save_answer(folder, data))
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)
        except AuditError as exc:
            return _audit_error_response(exc)

    async def api_proposals_get(request: Request) -> Response:
        try:
            folder = _answers_dir(request.query_params.get("dir"))
            return JSONResponse({**list_proposals(folder), "source_path": list_answers(folder)["source_path"], "rel_dir": folder.relative_to(root).as_posix()})
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)
        except AuditError as exc:
            return _audit_error_response(exc)

    async def api_proposals_post(request: Request) -> Response:
        # Comme pour les réponses : un formulaire d'un autre site ne peut pas décider à la place d'une personne.
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return JSONResponse({"error": "invalid_input", "message": "Contenu JSON attendu."}, status_code=415)
        data = await request.json()
        if not isinstance(data, dict):
            return JSONResponse({"error": "invalid_input", "message": "Objet JSON attendu."}, status_code=400)
        try:
            folder = _answers_dir(data.get("dir"))
            with review_lock:
                return JSONResponse(decide_proposal(folder, data))
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)
        except AuditError as exc:
            return _audit_error_response(exc)

    async def api_kex_probe(request: Request) -> Response:
        """Sonde Argos Supervisor depuis le Studio. La clé sert à cet appel et n'est ni gardée ni renvoyée."""
        from myarchitec.common.kex_integration import import_kex_skills, probe_kex_integration

        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return JSONResponse({"error": "invalid_input", "message": "Contenu JSON attendu."}, status_code=415)
        data = await request.json()
        if not isinstance(data, dict):
            return JSONResponse({"error": "invalid_input", "message": "Objet JSON attendu."}, status_code=400)
        kex_url = str(data.get("kex_url") or "").strip()
        parts = urlsplit(kex_url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return JSONResponse(
                {"error": "invalid_input", "message": "Adresse d'Argos Supervisor attendue, par exemple http://127.0.0.1:8081."},
                status_code=400,
            )
        api_key = str(data.get("api_key") or "").strip()
        imported = None
        if data.get("import_skills"):
            imported = await run_in_threadpool(import_kex_skills, kex_url, api_key)
        # Après l'import : l'état affiché compte les compétences qui viennent d'être proposées.
        result = await run_in_threadpool(probe_kex_integration, kex_url, api_key)
        if imported is not None:
            result["skills_import"] = imported
        return JSONResponse(result)

    async def api_integrations_apply(request: Request) -> Response:
        from myarchitec.cli import run_setup

        data = await request.json()
        client = str(data.get("client") or "").strip()
        allowed_clients = {"generic", "claude", "claude-desktop", "gemini", "antigravity", "codex", "chatgpt", "kex-anharness", "all"}
        if client not in allowed_clients:
            return JSONResponse(
                {"error": "invalid_input", "message": f"Client inconnu : {client!r}."},
                status_code=400,
            )
        scope: Literal["project", "user"] = "user" if str(data.get("scope") or "project") == "user" else "project"
        raw_target = str(data.get("target_dir") or "").strip()
        if scope == "project":
            if not raw_target or not Path(raw_target).expanduser().resolve().is_dir():
                return JSONResponse(
                    {"error": "invalid_input", "message": "Dossier cible inexistant pour l'installation projet."},
                    status_code=400,
                )
        raw_profile = str(data.get("profile") or "read-only").strip()
        profile: Literal["read-only", "full"] = "full" if raw_profile == "full" else "read-only"
        raw_mode = str(data.get("mode") or "unified").strip()
        mode: Literal["unified", "split"] = "split" if raw_mode == "split" else "unified"
        raw_transport = data.get("transport")
        transport: Literal["stdio", "http"] | None = (
            raw_transport if raw_transport in ("stdio", "http") else None
        )
        http_url = str(data.get("http_url") or "http://127.0.0.1:8090/mcp").strip() or "http://127.0.0.1:8090/mcp"
        write_instructions = bool(data.get("write_instructions", False))
        dry_run = bool(data.get("dry_run", False))

        res = run_setup(
            client=client,  # type: ignore[arg-type]
            mode=mode,
            profile=profile,
            target_dir=raw_target or ".",
            scope=scope,
            transport=transport,
            http_url=http_url,
            write_instructions=write_instructions,
            dry_run=dry_run,
        )
        return JSONResponse(res)

    async def api_export_issues(request: Request) -> Response:
        data = await request.json()
        r_rel = str(data.get("results_rel_path") or "").strip()
        fmt = str(data.get("format") or "jira-csv").strip()
        try:
            r_file = _safe_file_within_root(root, r_rel)
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)
        try:
            res = export_remediation_issues(
                audit_results_path=r_file,
                fmt=fmt,  # type: ignore[arg-type]
                priorities=data.get("priorities"),
                quick_wins_only=bool(data.get("quick_wins_only", False)),
            )
            rel_out = Path(res["output_path"]).resolve().relative_to(root).as_posix()
            res["download_url"] = f"/reports/{rel_out}"
            return JSONResponse(res)
        except AuditError as exc:
            return _audit_error_response(exc)

    dat_mappings_file = root / ".myarchitec-studio" / "deployment-mappings.yml"

    async def api_dat_mappings_get(_request: Request) -> Response:
        from myarchitec.dat import manage_mapping_record

        res = manage_mapping_record(mapping_file=dat_mappings_file, action="list")
        return JSONResponse(res)

    async def api_dat_mappings_post(request: Request) -> Response:
        from myarchitec.dat import manage_mapping_record

        data = await request.json()
        action = str(data.get("action") or "propose").strip()
        try:
            res = manage_mapping_record(
                mapping_file=dat_mappings_file,
                action=action,
                component_id=str(data.get("component_id") or "").strip() or None,
                provider=str(data.get("provider") or "octopus").strip() or "octopus",
                instance_url=str(data.get("instance_url") or "").strip() or None,
                space_id=str(data.get("space_id") or "").strip() or None,
                project_id=str(data.get("project_id") or "").strip() or None,
                actor=str(data.get("actor") or data.get("reviewer") or "architect").strip() or "architect",
                notes=str(data.get("notes") or "").strip() or None,
            )
            return JSONResponse(res)
        except AuditError as exc:
            return _audit_error_response(exc)

    async def api_dat_compare(request: Request) -> Response:
        from myarchitec.dat import compare_dat_snapshots

        data = await request.json()
        b_rel = str(data.get("baseline_rel_path") or "").strip()
        c_rel = str(data.get("current_rel_path") or "").strip()
        if not b_rel or not c_rel:
            return JSONResponse(
                {"error": "invalid_input", "message": "baseline_rel_path et current_rel_path requis."},
                status_code=400,
            )
        try:
            b_file = _safe_file_within_root(root, b_rel)
            c_file = _safe_file_within_root(root, c_rel)
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)
        if not b_file.is_file() or not c_file.is_file():
            return JSONResponse({"error": "not_found", "message": "Instantané dat-knowledge.json introuvable."}, status_code=404)
        try:
            return JSONResponse(compare_dat_snapshots(b_file, c_file))
        except (AuditError, ValueError) as exc:
            return JSONResponse({"error": "invalid_input", "message": str(exc)}, status_code=400)

    def _build_dat_review_payload(dat_file: Path) -> dict[str, Any]:
        from myarchitec.dat.models import ArchitectureKnowledgeModel

        model = ArchitectureKnowledgeModel.model_validate(json.loads(dat_file.read_text(encoding="utf-8")))
        items: list[dict[str, Any]] = []
        for adr in model.adrs_proposed:
            items.append(
                {
                    "kind": "adr",
                    "id": adr.adr_id,
                    "title": adr.title,
                    "detail": adr.decision,
                    "source_ref": adr.source_ref,
                    "severity": "medium",
                    "status": adr.status,
                }
            )
        for div in model.divergences:
            if div.requires_human_validation:
                items.append(
                    {
                        "kind": "divergence",
                        "id": div.divergence_id,
                        "title": div.title,
                        "detail": div.description,
                        "recommendation": div.recommendation,
                        "severity": div.severity,
                        "category": div.category,
                        "declared_value": div.declared_value,
                        "observed_value": div.observed_value,
                    }
                )
        return {
            "component_id": model.component_id,
            "completeness": model.completeness.model_dump(mode="json") if model.completeness else None,
            "adrs_validated_count": len(model.adrs_validated),
            "adrs_proposed_count": len(model.adrs_proposed),
            "items": items,
        }

    async def api_dat_review_get(request: Request) -> Response:
        raw_rel = str(request.query_params.get("dat_rel_path") or "").strip()
        if not raw_rel:
            return JSONResponse({"error": "invalid_input", "message": "dat_rel_path requis."}, status_code=400)
        try:
            dat_file = _safe_file_within_root(root, raw_rel)
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)
        if not dat_file.is_file():
            return JSONResponse({"error": "not_found", "message": "dat-knowledge.json introuvable."}, status_code=404)
        return JSONResponse(_build_dat_review_payload(dat_file))

    async def api_dat_review_decision(request: Request) -> Response:
        from myarchitec.dat import reconcile_knowledge, render_dat_outputs
        from myarchitec.dat.models import ArchitectureKnowledgeModel, FactQualification

        data = await request.json()
        raw_rel = str(data.get("dat_rel_path") or "").strip()
        kind = str(data.get("kind") or "").strip()
        item_id = str(data.get("id") or "").strip()
        decision = str(data.get("decision") or "").strip()
        reviewer = str(data.get("reviewer") or "architect").strip() or "architect"
        note = str(data.get("justification") or "").strip()
        try:
            dat_file = _safe_file_within_root(root, raw_rel)
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)
        if not dat_file.is_file():
            return JSONResponse({"error": "not_found", "message": "dat-knowledge.json introuvable."}, status_code=404)

        with review_lock:
            model = ArchitectureKnowledgeModel.model_validate(json.loads(dat_file.read_text(encoding="utf-8")))
            if kind == "adr":
                idx = next((i for i, a in enumerate(model.adrs_proposed) if a.adr_id == item_id), None)
                if idx is None:
                    return JSONResponse({"error": "not_found", "message": f"ADR proposée introuvable : {item_id}"}, status_code=404)
                adr = model.adrs_proposed.pop(idx)
                if decision == "validate":
                    adr.status = "VALIDATED"
                    adr.qualification = FactQualification.DECLARED
                    adr.rationale = note or f"Validée par {reviewer}"
                    model.adrs_validated.append(adr)
                elif decision == "reject":
                    model.generation_warnings.append(f"ADR {item_id} rejetée par {reviewer}" + (f" ({note})" if note else ""))
                else:
                    return JSONResponse({"error": "invalid_input", "message": f"Décision ADR invalide : {decision}"}, status_code=400)
            elif kind == "divergence":
                div = next((d for d in model.divergences if d.divergence_id == item_id), None)
                if div is None:
                    return JSONResponse({"error": "not_found", "message": f"Divergence introuvable : {item_id}"}, status_code=404)
                div.requires_human_validation = False
                if note:
                    div.recommendation = f"{div.recommendation} [Acquitté par {reviewer}: {note}]"
                else:
                    div.recommendation = f"{div.recommendation} [Acquitté par {reviewer}]"
            else:
                return JSONResponse({"error": "invalid_input", "message": f"Type DAT inconnu : {kind}"}, status_code=400)

            # Sauvegarder et régénérer dat.md / dat.html sans perdre l'acquittement des divergences
            if kind == "adr":
                reconcile_knowledge(model)
            render_dat_outputs(model, dat_file.parent, formats=("md", "html", "json"))
            return JSONResponse(_build_dat_review_payload(dat_file))

    graph_context_cache: dict[str, tuple[tuple[tuple[str, int, int], ...], dict[str, Any]]] = {}
    history_cache: dict[str, tuple[tuple[tuple[str, int, int], ...], dict[str, Any]]] = {}
    _MAX_STUDIO_CACHE = 32

    def _dir_mtime_signature(base_dir: Path, rel_candidates: tuple[str, ...]) -> tuple[tuple[str, int, int], ...]:
        sig: list[tuple[str, int, int]] = []
        for rel in rel_candidates:
            cand = base_dir / rel
            if cand.is_file():
                try:
                    st = cand.stat()
                    sig.append((rel, int(st.st_mtime_ns), int(st.st_size)))
                except OSError:
                    continue
        return tuple(sig)

    def _history_mtime_signature(base_dir: Path) -> tuple[tuple[str, int, int], ...]:
        sig: list[tuple[str, int, int]] = []
        if not base_dir.is_dir():
            return ()
        for fname in ("audit-results.json", "myarchitec-graph.json"):
            for p in sorted(base_dir.rglob(fname)):
                try:
                    rel = p.resolve().relative_to(base_dir.resolve()).as_posix()
                except ValueError:
                    continue
                if "work/" in rel or rel.count("/") > 3:
                    continue
                try:
                    st = p.stat()
                    sig.append((rel, int(st.st_mtime_ns), int(st.st_size)))
                except OSError:
                    continue
        return tuple(sig)

    async def api_review_batch(request: Request) -> Response:
        data = await request.json()
        r_rel = str(data.get("results_rel_path") or "").strip()
        raw_items = data.get("items") or []
        if not r_rel or not isinstance(raw_items, list) or not raw_items:
            return JSONResponse(
                {"error": "invalid_input", "message": "results_rel_path et items[] requis."},
                status_code=400,
            )
        if len(raw_items) > 200:
            return JSONResponse(
                {"error": "invalid_input", "message": "Lot trop volumineux (maximum 200 décisions par appel)."},
                status_code=400,
            )
        try:
            r_file = _safe_file_within_root(root, r_rel)
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)
        if not r_file.is_file():
            return JSONResponse({"error": "not_found", "message": "audit-results.json introuvable."}, status_code=404)

        applied_count = 0
        errors: list[dict[str, Any]] = []
        last_queue: dict[str, Any] | None = None
        with review_lock:
            snapshot = r_file.read_text(encoding="utf-8")
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                try:
                    last_queue = apply_review_decision(r_file, item)
                    applied_count += 1
                except AuditError as exc:
                    errors.append({"id": item.get("id"), "kind": item.get("kind"), "message": exc.message})
            if last_queue is None:
                last_queue = build_review_queue(r_file)
            if applied_count > 0:
                key = str(r_file.resolve())
                stack = review_undo_stack.setdefault(key, [])
                stack.append(snapshot)
                if len(stack) > 20:
                    del stack[:-20]
                last_queue["undo_available"] = True
            else:
                last_queue["undo_available"] = _undo_available(r_file)
        return JSONResponse({"applied_count": applied_count, "errors": errors, "queue": last_queue})

    async def api_graph_context(request: Request) -> Response:
        raw_rel = str(request.query_params.get("rel_path") or ".").strip() or "."
        try:
            target = root if raw_rel == "." else _safe_file_within_root(root, raw_rel)
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)
        if not target.exists():
            return JSONResponse({"error": "not_found", "message": "Dossier projet introuvable."}, status_code=404)
        proj_dir = target.parent if target.is_file() else target
        cache_key = str(proj_dir.resolve())
        sig = _dir_mtime_signature(
            proj_dir,
            (
                "myarchitec-graph.json",
                "audit-results.json",
                "dat-knowledge.json",
                "dat/dat-knowledge.json",
                "spec-registry.json",
                "specs/spec-registry.json",
                "evidence/evidence-index.json",
            ),
        )
        cached = graph_context_cache.get(cache_key)
        if cached is not None and cached[0] == sig:
            return JSONResponse(cached[1])

        dat_model = None
        for cand in (proj_dir / "dat-knowledge.json", proj_dir / "dat" / "dat-knowledge.json"):
            if cand.is_file():
                try:
                    from myarchitec.dat.models import ArchitectureKnowledgeModel

                    dat_model = ArchitectureKnowledgeModel.model_validate(json.loads(cand.read_text(encoding="utf-8")))
                except Exception:
                    dat_model = None
                break
        ctx = build_component_context_index(proj_dir, dat_model=dat_model)
        if len(graph_context_cache) >= _MAX_STUDIO_CACHE:
            graph_context_cache.pop(next(iter(graph_context_cache)))
        graph_context_cache[cache_key] = (sig, ctx)
        return JSONResponse(ctx)

    async def api_history(request: Request) -> Response:
        slug = str(request.query_params.get("slug") or "").strip() or None
        cache_key = slug or "__all__"
        sig = _history_mtime_signature(root)
        cached = history_cache.get(cache_key)
        if cached is not None and cached[0] == sig:
            return JSONResponse(cached[1])
        payload = build_project_history(root, project_slug=slug)
        if len(history_cache) >= _MAX_STUDIO_CACHE:
            history_cache.pop(next(iter(history_cache)))
        history_cache[cache_key] = (sig, payload)
        return JSONResponse(payload)

    async def reports_index(_request: Request) -> Response:
        body = render_reports_gallery_html(root, url_prefix="/reports", studio_link=True)
        return HTMLResponse(body, headers={"X-Content-Type-Options": "nosniff"})

    async def reports_file(request: Request) -> Response:
        raw_rel = str(request.path_params.get("file_path") or "").strip()
        if not raw_rel:
            return await reports_index(request)
        try:
            target = _safe_file_within_root(root, raw_rel)
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)

        if target.suffix.lower() not in ALLOWED_REPORT_EXTENSIONS:
            return JSONResponse({"error": "forbidden", "message": "Extension non autorisée."}, status_code=403)
        if not target.is_file():
            return JSONResponse({"error": "not_found", "message": "Livrable introuvable."}, status_code=404)

        headers = {"X-Content-Type-Options": "nosniff"}
        if target.suffix.lower() in (".docx", ".csv"):
            headers["Content-Disposition"] = f'attachment; filename="{target.name}"'
        return FileResponse(target, headers=headers)

    routes = [
        Route("/", studio_index, methods=["GET"]),
        Route("/api/health", api_health, methods=["GET"]),
        Route("/api/projects", api_projects, methods=["GET"]),
        Route("/api/portfolio", api_portfolio, methods=["GET"]),
        Route("/api/portfolio/ontology/decision", api_portfolio_ontology_decision, methods=["POST"]),
        Route("/api/source/inspect", api_source_inspect, methods=["POST"]),
        Route("/api/packs", api_packs, methods=["GET"]),
        Route("/api/packs/recommend", api_packs_recommend, methods=["POST"]),
        Route("/api/integrations", api_integrations, methods=["GET"]),
        Route("/api/integrations/apply", api_integrations_apply, methods=["POST"]),
        Route("/api/kex/probe", api_kex_probe, methods=["POST"]),
        Route("/api/jobs", api_jobs_list, methods=["GET"]),
        Route("/api/jobs", api_jobs_create, methods=["POST"]),
        Route("/api/jobs/{job_id}", api_job_detail, methods=["GET"]),
        Route("/api/compare", api_compare, methods=["POST"]),
        Route("/api/arch-diff", api_arch_diff, methods=["POST"]),
        Route("/api/dat/mappings", api_dat_mappings_get, methods=["GET"]),
        Route("/api/dat/mappings", api_dat_mappings_post, methods=["POST"]),
        Route("/api/dat/compare", api_dat_compare, methods=["POST"]),
        Route("/api/dat/review", api_dat_review_get, methods=["GET"]),
        Route("/api/dat/review/decision", api_dat_review_decision, methods=["POST"]),
        Route("/api/kafka-flow", api_kafka_flow, methods=["GET"]),
        Route("/api/export-issues", api_export_issues, methods=["POST"]),
        Route("/api/answers", api_answers_get, methods=["GET"]),
        Route("/api/answers", api_answers_post, methods=["POST"]),
        Route("/api/proposals", api_proposals_get, methods=["GET"]),
        Route("/api/proposals", api_proposals_post, methods=["POST"]),
        Route("/api/review/queue", api_review_queue, methods=["GET"]),
        Route("/api/review/decision", api_review_decision, methods=["POST"]),
        Route("/api/review/batch", api_review_batch, methods=["POST"]),
        Route("/api/review/undo", api_review_undo, methods=["POST"]),
        Route("/api/review/export-yaml", api_review_export_yaml, methods=["POST"]),
        Route("/api/graph/context", api_graph_context, methods=["GET"]),
        Route("/api/history", api_history, methods=["GET"]),
        Route("/reports", reports_index, methods=["GET"]),
        Route("/reports/", reports_index, methods=["GET"]),
        Route("/reports/{file_path:path}", reports_file, methods=["GET"]),
    ]
    return Starlette(routes=routes)


def run_studio_server(
    reports_dir: str | Path = "./audit-output",
    *,
    host: str = "127.0.0.1",
    port: int = 8096,
    allow_exec: bool = False,
    open_browser: bool = False,
) -> None:
    """Démarre le serveur HTTP local Argos Architect Studio via Uvicorn."""
    app = create_studio_app(reports_dir=reports_dir, allow_exec=allow_exec)
    if open_browser:
        url_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
        timer = threading.Timer(1.0, lambda: webbrowser.open(f"http://{url_host}:{port}/"))
        timer.daemon = True
        timer.start()
    uvicorn.run(app, host=host, port=port, log_level="info")
