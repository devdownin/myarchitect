"""Portail Web local « MyArchitec Studio » (Wizard d'audit, suivi temps réel, galerie multi-projets & comparaison)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import threading
import uuid
import webbrowser
from typing import Any, Literal

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Route
import uvicorn

from myarchitec import __version__
from myarchitec.common.client_integrations import build_all_client_snippets
from myarchitec.common.errors import AuditError
from myarchitec.common.exclusions import ensure_within_root
from myarchitec.common.mcp_transport import ALLOWED_REPORT_EXTENSIONS
from myarchitec.repo_mcp.heuristics import run_heuristics_scan
from myarchitec.repo_mcp.inventory import collect_repository_inventory
from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
from myarchitec.report_mcp.compare import compare_audit_results
from myarchitec.report_mcp.dossier import build_project_dossier
from myarchitec.report_mcp.issue_exporter import export_remediation_issues
from myarchitec.report_mcp.report_generator import generate_report
from myarchitec.report_mcp.requirements import (
    list_requirement_packs,
    load_requirements_catalog,
    recommend_packs_for_inventory,
)
from myarchitec.report_mcp.review_queue import apply_review_decision, build_review_queue
from myarchitec.report_mcp.spec_bootstrap import bootstrap_spec_workspace
from myarchitec.report_mcp.studio_gallery import (
    render_reports_gallery_html,
    scan_reports_gallery,
)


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
<title>MyArchitec Studio — Portail d'Audit & Spécifications</title>
<style>
  :root {
    --primary: #1B365D; --secondary: #2B4C7E; --bg: #F8FAFC; --card: #FFFFFF;
    --border: #E2E8F0; --text: #1E293B; --muted: #64748B; --even: #F1F5F9;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: "Segoe UI", system-ui, sans-serif; background: var(--bg); color: var(--text); line-height: 1.5; }
  header { background: linear-gradient(135deg, #1B365D, #2B4C7E); color: #fff; padding: 20px 30px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 14px; }
  header h1 { margin: 0; font-size: 1.45rem; }
  header .sub { font-size: 0.88rem; opacity: 0.9; margin-top: 3px; }
  .nav-tabs { background: #fff; border-bottom: 1px solid var(--border); padding: 0 30px; display: flex; gap: 8px; flex-wrap: wrap; }
  .tab-btn { background: none; border: none; border-bottom: 3px solid transparent; padding: 12px 16px; font-weight: 600; color: var(--muted); cursor: pointer; font-size: 0.92rem; }
  .tab-btn.active { color: var(--primary); border-bottom-color: var(--primary); }
  main { max-width: 1320px; margin: 22px auto; padding: 0 22px; }
  .panel { display: none; }
  .panel.active { display: block; }
  section { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 20px; margin-bottom: 20px; }
  h2 { margin-top: 0; font-size: 1.15rem; color: var(--primary); border-bottom: 2px solid var(--border); padding-bottom: 8px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(340px, 1fr)); gap: 16px; }
  .card { background: #fff; border: 1px solid var(--border); border-left: 4px solid var(--primary); border-radius: 10px; padding: 16px; display: flex; flex-direction: column; gap: 8px; }
  .card-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; }
  .card-head h3 { margin: 0; font-size: 1.05rem; color: var(--primary); }
  .pill { display: inline-block; padding: 2px 8px; border-radius: 12px; font-size: 0.74rem; font-weight: 700; white-space: nowrap; }
  .pill-ok { background: #DCFCE7; color: #166534; }
  .pill-warn { background: #FEF3C7; color: #92400E; }
  .pill-bad { background: #FEE2E2; color: #991B1B; }
  .pill-muted { background: #F1F5F9; color: #475569; }
  .pill-nv { background: #E2E8F0; color: #334155; border: 1px solid #94A3B8; }
  .btn { display: inline-block; padding: 6px 11px; border-radius: 6px; border: 1px solid #CBD5E1; background: #fff; color: var(--primary); text-decoration: none; font-size: 0.82rem; font-weight: 600; cursor: pointer; }
  .btn-primary { background: var(--primary); color: #fff; border-color: var(--primary); }
  .btn:disabled { opacity: 0.55; cursor: not-allowed; }
  .wizard-steps { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 16px; margin-bottom: 16px; }
  .step-box { border: 1px solid var(--border); border-radius: 8px; padding: 14px; background: var(--even); }
  .step-box h3 { margin: 0 0 10px 0; font-size: 0.96rem; color: var(--primary); }
  label.fld { display: block; font-size: 0.84rem; font-weight: 600; margin-top: 10px; margin-bottom: 4px; }
  input[type=text], select, textarea { width: 100%; padding: 7px 10px; border: 1px solid #CBD5E1; border-radius: 6px; font-size: 0.88rem; background: #fff; font-family: inherit; }
  .pack-chips { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 6px; }
  .pack-chip { background: #fff; border: 1px solid #CBD5E1; border-radius: 6px; padding: 4px 8px; font-size: 0.8rem; display: flex; align-items: center; gap: 5px; }
  .progress-wrap { width: 100%; height: 12px; background: #E2E8F0; border-radius: 999px; overflow: hidden; margin: 10px 0; }
  .progress-bar { height: 100%; background: linear-gradient(90deg, #1B365D, #16A34A); width: 0%; transition: width 0.3s ease; }
  pre.logbox { background: #0F172A; color: #E2E8F0; padding: 12px; border-radius: 8px; font-size: 0.8rem; max-height: 220px; overflow-y: auto; white-space: pre-wrap; }
  table { width: 100%; border-collapse: collapse; font-size: 0.86rem; }
  th { background: var(--primary); color: #fff; text-align: left; padding: 8px 10px; }
  td { padding: 8px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }
  .row-inline { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
  .tab-btn:focus-visible, .btn:focus-visible, .dec:focus-visible, .q-item:focus-visible { outline: 3px solid #FACC15; outline-offset: 2px; }
  #toasts { position: fixed; right: 18px; bottom: 18px; display: flex; flex-direction: column; gap: 8px; z-index: 1000; max-width: min(420px, 92vw); }
  .toast { background: #0F172A; color: #fff; padding: 10px 14px; border-radius: 8px; font-size: 0.86rem; box-shadow: 0 8px 20px rgba(15,23,42,.25); }
  .toast.err { background: #991B1B; }
  .rv-head { display: grid; grid-template-columns: minmax(0, 1.4fr) minmax(0, 1fr); gap: 16px; align-items: center; }
  .cov-bar { display: flex; height: 12px; border-radius: 6px; overflow: hidden; background: #E2E8F0; margin: 8px 0 6px 0; }
  .cov-bar span { display: block; height: 100%; }
  .seg-c { background: #16A34A; } .seg-p { background: #F59E0B; } .seg-n { background: #DC2626; } .seg-a { background: #94A3B8; }
  .seg-v { background: repeating-linear-gradient(45deg, #E2E8F0 0 4px, #CBD5E1 4px 8px); }
  .rv-grid { display: grid; grid-template-columns: minmax(220px, 300px) minmax(0, 1fr); gap: 16px; margin-top: 16px; }
  .q-list { border: 1px solid var(--border); border-radius: 8px; max-height: 560px; overflow-y: auto; background: #fff; }
  .q-item { display: flex; gap: 8px; align-items: flex-start; width: 100%; text-align: left; background: none; border: none; border-bottom: 1px solid var(--border); padding: 8px 10px; cursor: pointer; font: inherit; font-size: 0.82rem; color: var(--text); }
  .q-item.cur { background: #EEF2FF; font-weight: 600; }
  .q-item .mk { flex: none; width: 18px; height: 18px; border-radius: 50%; border: 1px solid #CBD5E1; font-size: 0.7rem; display: flex; align-items: center; justify-content: center; }
  .q-item.done .mk { background: #16A34A; border-color: #16A34A; color: #fff; }
  .q-sep { padding: 6px 10px; font-size: 0.72rem; font-weight: 700; color: var(--muted); background: var(--even); border-bottom: 1px solid var(--border); }
  .rv-card { border: 1px solid var(--border); border-radius: 8px; padding: 16px; background: #fff; }
  .rv-card h3 { margin: 0 0 4px 0; color: var(--primary); font-size: 1.02rem; }
  .muted { color: var(--muted); font-size: 0.82rem; }
  .rv-label { font-size: 0.76rem; font-weight: 700; color: var(--muted); margin: 12px 0 4px 0; }
  .ev { background: #0F172A; color: #E2E8F0; border-radius: 6px; padding: 8px 10px; font: 0.78rem/1.45 ui-monospace, Consolas, monospace; white-space: pre-wrap; overflow-x: auto; margin: 4px 0; }
  .dec-row { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
  .dec { padding: 8px 12px; border-radius: 6px; border: 1px solid #CBD5E1; background: #fff; color: var(--primary); font-weight: 600; cursor: pointer; font-size: 0.84rem; }
  .dec kbd { border: 1px solid #CBD5E1; border-bottom-width: 2px; border-radius: 4px; padding: 0 5px; font-size: 0.72rem; margin-right: 6px; background: #F8FAFC; color: #334155; }
  .dec.primary { background: var(--primary); color: #fff; border-color: var(--primary); }
  .dec:disabled { opacity: 0.5; cursor: not-allowed; }
  .fid-list { display: flex; flex-wrap: wrap; gap: 6px; }
  .fid-list label { border: 1px solid #CBD5E1; border-radius: 6px; padding: 3px 8px; font-size: 0.78rem; background: #fff; }
  .cmp-table { margin-top: 10px; }
  @media (max-width: 820px) { .rv-head, .rv-grid { grid-template-columns: 1fr; } }
  @media (prefers-reduced-motion: reduce) { .progress-bar { transition: none; } }
</style>
</head>
<body>
<header>
  <div>
    <h1>MyArchitec Studio</h1>
    <div class="sub">Lanceur guidé d'audit & spécifications · Galerie multi-projets · Gouvernance CAT</div>
  </div>
  <div class="row-inline">
    <a class="btn" href="/reports/">Index brut /reports/</a>
  </div>
</header>
<nav class="nav-tabs" role="tablist">
  <button class="tab-btn active" id="tabGallery" role="tab" aria-selected="true" aria-controls="panelGallery" onclick="showTab('panelGallery', this)">Galerie & Comparaison</button>
  <button class="tab-btn" id="tabWizard" role="tab" aria-selected="false" aria-controls="panelWizard" onclick="showTab('panelWizard', this)">Nouvel Audit (Wizard 3 étapes)</button>
  <button class="tab-btn" id="tabReview" role="tab" aria-selected="false" aria-controls="panelReview" onclick="showTab('panelReview', this)">Instruction</button>
  <button class="tab-btn" id="tabPacks" role="tab" aria-selected="false" aria-controls="panelPacks" onclick="showTab('panelPacks', this)">Référentiel & Packs (8)</button>
  <button class="tab-btn" id="tabIntegrations" role="tab" aria-selected="false" aria-controls="panelIntegrations" onclick="showTab('panelIntegrations', this)">Connecter IA (Gemini / Claude / ChatGPT)</button>
</nav>
<main>
  <div id="panelGallery" class="panel active" role="tabpanel">
    <section>
      <h2>Projets audités & spécifications <button type="button" class="btn" onclick="refreshGallery()">Actualiser</button></h2>
      <div id="galleryGrid" class="grid"></div>
    </section>
    <section>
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
  </div>

  <div id="panelWizard" class="panel" role="tabpanel">
    <section>
      <h2>Assistant d'audit en 3 étapes</h2>
      <div class="wizard-steps">
        <div class="step-box">
          <h3>Étape 1 — Cible & Dossier</h3>
          <label class="fld" for="wizSource">Chemin local ou URL Git du dépôt</label>
          <input type="text" id="wizSource" placeholder="C:\\repos\\mon-app ou https://github.com/org/repo" />
          <label class="fld" for="wizRef">Branche / Tag / Commit (optionnel)</label>
          <input type="text" id="wizRef" placeholder="main" />
          <label class="fld" for="wizOutSubdir">Sous-dossier dans audit-output (optionnel)</label>
          <input type="text" id="wizOutSubdir" placeholder="mon-projet" />
          <label class="fld" for="wizVapDocs">Dossiers VAP / DAT externes (1 chemin par ligne)</label>
          <textarea id="wizVapDocs" rows="2" placeholder="C:\\docs\\VAP-projet.docx"></textarea>
        </div>

        <div class="step-box">
          <h3>Étape 2 — Profil & Packs YAML</h3>
          <label class="fld" for="wizMode">Workflow à exécuter</label>
          <select id="wizMode">
            <option value="pre-audit+specs">Audit + Spécifications + Dossier complet (recommandé)</option>
            <option value="pre-audit">Pré-audit d'architecture (Phases 1–3 + DOCX/HTML)</option>
            <option value="spec-discover">Découverte Spécifications fonctionnelles & techniques</option>
          </select>
          <label class="fld" for="wizAudience">Format Word (.docx)</label>
          <select id="wizAudience">
            <option value="full">Dossier technique complet (13 sections)</option>
            <option value="executive">Synthèse exécutive CODIR / CAT (concise)</option>
          </select>
          <label class="fld" for="wizPackStrategy">Sélection des packs</label>
          <select id="wizPackStrategy" onchange="togglePackBoxes()">
            <option value="auto">Automatique selon le code détecté (--packs auto)</option>
            <option value="default">Socle standard uniquement (35 exigences STD-001..035)</option>
            <option value="all">Tous les packs (52 exigences)</option>
            <option value="custom">Sélection personnalisée</option>
          </select>
          <div id="wizPackCustom" class="pack-chips" style="display:none;"></div>
          <div style="margin-top:10px;" class="row-inline">
            <button type="button" class="btn" onclick="previewRecommendedPacks()">Prévisualiser packs auto</button>
            <label id="wizExecWrap" style="font-size:0.82rem;display:none;">
              <input type="checkbox" id="wizAllowExec" /> Outils externes isolés (--allow-exec)
            </label>
          </div>
          <div id="wizPackPreview" style="margin-top:8px;font-size:0.82rem;color:#475569;"></div>
        </div>

        <div class="step-box">
          <h3>Étape 3 — Exécution & Livrables</h3>
          <button type="button" class="btn btn-primary" id="btnStartJob" onclick="startAuditJob()">Lancer l'analyse</button>
          <div id="jobStatusTxt" style="margin-top:10px;font-weight:600;font-size:0.9rem;">En attente de lancement.</div>
          <div class="progress-wrap"><div class="progress-bar" id="jobProgress"></div></div>
          <pre class="logbox" id="jobLogs">Les journaux d'exécution apparaîtront ici.</pre>
          <div id="jobLinks" class="row-inline" style="margin-top:10px;"></div>
        </div>
      </div>
    </section>
  </div>

  <div id="panelReview" class="panel" role="tabpanel">
    <section>
      <h2>Instruction des exigences et des indices AUTO</h2>
      <div class="row-inline">
        <div style="flex:2;min-width:240px;">
          <label class="fld" for="rvAudit">Audit</label>
          <select id="rvAudit" onchange="loadReviewQueue(this.value)"></select>
        </div>
        <div style="flex:1;min-width:180px;">
          <label class="fld" for="rvReviewer">Relecteur</label>
          <input type="text" id="rvReviewer" placeholder="Nom / rôle" oninput="saveReviewer()" />
        </div>
        <div style="padding-top:24px;">
          <button type="button" class="btn" id="btnRvRegen" onclick="regenerateDeliverables()">Regénérer les livrables</button>
        </div>
      </div>
      <div id="rvHead" class="rv-head" style="margin-top:14px;"></div>
      <div class="rv-grid">
        <div class="q-list" id="rvQueue" role="listbox" aria-label="File d'instruction"></div>
        <div id="rvCard" class="rv-card" aria-live="polite"><p class="muted">Choisissez un audit pour commencer.</p></div>
      </div>
      <p class="muted" style="margin-top:10px;">Ordre : exigences bloquantes CAT, puis criticité, puis indices AUTO. Chaque décision est enregistrée dans <code>audit-results.json</code> (verdict et couverture recalculés). Raccourcis : C conforme · P partiel · N non conforme · A non applicable · V valider · E écarter · S passer.</p>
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
      <h2>Connecter Gemini, Claude, ChatGPT &amp; Codex</h2>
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
      <div id="intAllInOne" class="step-box" style="margin-bottom:16px;"></div>
      <div id="intGrid" class="grid"></div>
    </section>
  </div>
</main>
<div id="toasts" aria-live="polite"></div>

<script>
const STUDIO_BOOT = __STUDIO_BOOT_JSON__;

function escHtml(s) {
  return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}
function showTab(panelId, btn) {
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab-btn').forEach(b => { b.classList.remove('active'); b.setAttribute('aria-selected', 'false'); });
  const target = document.getElementById(panelId);
  if (target) target.classList.add('active');
  const tabBtn = btn || document.querySelector('.tab-btn[aria-controls="' + panelId + '"]');
  if (tabBtn) { tabBtn.classList.add('active'); tabBtn.setAttribute('aria-selected', 'true'); }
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
function badgeForCat(v) {
  if (!v) return '<span class="pill pill-muted">Specs uniquement</span>';
  if (v === 'NO-GO CAT') return '<span class="pill pill-bad">NO-GO CAT</span>';
  if (v === 'GO SOUS RÉSERVE CAT') return '<span class="pill pill-warn">GO SOUS RÉSERVE CAT</span>';
  if (v === 'NON STATUABLE CAT') return '<span class="pill pill-nv">NON STATUABLE CAT</span>';
  return '<span class="pill pill-ok">GO CAT</span>';
}
function renderGallery(projects) {
  const grid = document.getElementById('galleryGrid');
  const baseSel = document.getElementById('cmpBase');
  const currSel = document.getElementById('cmpCurr');
  if (!projects || !projects.length) {
    grid.innerHTML = '<p>Aucun audit trouvé pour le moment. Utilisez l’onglet <strong>Nouvel Audit</strong> pour démarrer.</p>';
    baseSel.innerHTML = '';
    currSel.innerHTML = '';
    document.getElementById('rvAudit').innerHTML = '<option value="">Aucun audit</option>';
    return;
  }
  grid.innerHTML = projects.map(p => {
    const links = [];
    if (p.html_rel) links.push('<a class="btn" target="_blank" href="/reports/' + encodeURI(p.html_rel) + '">Portail HTML</a>');
    if (p.docx_rel) links.push('<a class="btn" href="/reports/' + encodeURI(p.docx_rel) + '">Word complet</a>');
    if (p.results_rel_path) links.push('<button type="button" class="btn btn-primary" data-review="' + escHtml(p.results_rel_path) + '">Instruire</button>');
    if (p.exec_docx_rel) links.push('<a class="btn" href="/reports/' + encodeURI(p.exec_docx_rel) + '">Synthèse CODIR</a>');
    else if (p.results_rel_path) links.push('<button type="button" class="btn" onclick="buildExecDocx(\\'' + escHtml(p.rel_dir) + '\\')">Générer Synthèse CODIR</button>');
    if (p.specs_html_rel && p.specs_html_rel !== p.html_rel) links.push('<a class="btn" target="_blank" href="/reports/' + encodeURI(p.specs_html_rel) + '">Specs HTML</a>');
    if (p.results_rel_path) {
      links.push('<button type="button" class="btn" onclick="exportProjectJira(\\'' + escHtml(p.results_rel_path) + '\\')">Export Jira CSV</button>');
    }
    const score = p.kind === 'audit' ? (p.score_display || (p.maturity_score.toFixed(1) + '/100 (' + p.maturity_level_fr + ')')) : 'Dossier Spécifications';
    const meta = p.kind === 'audit'
      ? ('ID : ' + p.audit_id + ' · Date : ' + (p.audit_date || '-') + ' · Critiques : ' + p.findings_critical + ' · Élevés : ' + p.findings_high)
      : ('Dossier : ' + p.rel_dir);
    return '<article class="card"><div class="card-head"><h3>' + escHtml(p.project) + '</h3>' + badgeForCat(p.cat_verdict) + '</div>'
      + '<div style="font-weight:700;">' + escHtml(score) + '</div>'
      + '<div style="font-size:0.82rem;color:#64748B;">' + escHtml(meta) + '</div>'
      + '<div class="row-inline" style="margin-top:6px;">' + links.join('') + '</div></article>';
  }).join('');

  const auditItems = projects.filter(p => p.results_rel_path);
  const opts = auditItems.map(p => '<option value="' + escHtml(p.results_rel_path) + '">' + escHtml(p.project + ' (' + (p.audit_date || p.audit_id) + ')') + '</option>').join('');
  baseSel.innerHTML = opts;
  currSel.innerHTML = opts;
  if (auditItems.length > 1) baseSel.selectedIndex = 1;
  const rvSel = document.getElementById('rvAudit');
  const prev = rvSel.value;
  rvSel.innerHTML = '<option value="">— Choisir un audit —</option>' + opts;
  if (prev) rvSel.value = prev;
}
async function refreshGallery() {
  const resp = await fetch('/api/projects');
  const data = await resp.json();
  renderGallery(data.projects || []);
}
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
  const sign = (md.score_delta || 0) > 0 ? '+' : '';
  outEl.innerHTML = '<div class="step-box"><strong>Delta maturité :</strong> ' + sign + (md.score_delta || 0) + ' pts (' + (md.baseline_score || 0) + ' → ' + (md.current_score || 0) + ') · '
    + '<strong>Améliorées :</strong> ' + (rd.improved || []).length + ' · <strong>Régressées :</strong> ' + (rd.regressed || []).length
    + ' · <strong>Constats résolus :</strong> ' + (fd.resolved || []).length + ' · <strong>Nouveaux :</strong> ' + (fd.new || []).length + '</div>'
    + compareTable('Exigences régressées', rd.regressed || [], r => [r.req_id, r.baseline_status + ' → ' + r.current_status])
    + compareTable('Exigences améliorées', rd.improved || [], r => [r.req_id, r.baseline_status + ' → ' + r.current_status])
    + compareTable('Nouveaux constats', fd.new || [], f => [f.finding_id, f.title + ' (' + f.severity + ')'])
    + compareTable('Constats résolus', fd.resolved || [], f => [f.finding_id, f.title + ' (' + f.severity + ')']);
}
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
function togglePackBoxes() {
  const v = document.getElementById('wizPackStrategy').value;
  document.getElementById('wizPackCustom').style.display = (v === 'custom') ? 'flex' : 'none';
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
  box.textContent = 'Recommandés : ' + data.recommended_packs.join(', ') + ' (' + data.requirements_count + ' exigences, ' + data.cat_blocking_count + ' CAT)';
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
  if (mode !== 'dossier' && !src) {
    toast('Indiquez un chemin local ou une URL Git.', true);
    document.getElementById('wizSource').focus();
    return;
  }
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
      run_tools: runTools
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
  document.getElementById('jobLogs').textContent = (job.logs || []).join('\\n');
  if (job.status === 'running') {
    setTimeout(() => pollJob(jobId), 800);
    return;
  }
  document.getElementById('btnStartJob').disabled = false;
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
function renderPacksCatalog(packs) {
  const box = document.getElementById('wizPackCustom');
  box.innerHTML = packs.map(p => '<label class="pack-chip"><input type="checkbox" value="' + escHtml(p.name) + '"' + (p.default ? ' checked' : '') + ' /> ' + escHtml(p.name + ' (' + p.count + ')') + '</label>').join('');
  document.getElementById('packsTableWrap').innerHTML = '<table><thead><tr><th>Pack</th><th>Intitulé</th><th>Exigences</th><th>Bloquantes CAT</th><th>Tags</th></tr></thead><tbody>'
    + packs.map(p => '<tr><td><strong>' + escHtml(p.name) + '</strong>' + (p.default ? ' <span class="pill pill-ok">défaut</span>' : '') + '</td><td>' + escHtml(p.title) + '</td><td>' + p.count + '</td><td>' + p.blocking_cat_count + '</td><td>' + escHtml(p.tags.join(', ')) + '</td></tr>').join('')
    + '</tbody></table>';
}
const RV = { path: '', items: [], findings: [], idx: 0, summary: null };
const STATUS_FR = {
  compliant: 'Conforme', partially_compliant: 'Partiellement conforme', non_compliant: 'Non conforme',
  not_verifiable: 'Non vérifiable', not_applicable: 'Non applicable'
};
const SEV_FR = { critical: 'Critique', high: 'Élevée', medium: 'Moyenne', low: 'Faible', info: 'Information' };
function saveReviewer() {
  try { localStorage.setItem('myarchitec-reviewer', document.getElementById('rvReviewer').value.trim()); } catch (e) {}
}
function openReview(path) {
  showTab('panelReview');
  document.getElementById('rvAudit').value = path;
  loadReviewQueue(path);
}
async function loadReviewQueue(path) {
  RV.path = path;
  RV.items = [];
  RV.summary = null;
  if (!path) { renderReview(); return; }
  const resp = await fetch('/api/review/queue?results_rel_path=' + encodeURIComponent(path));
  const data = await resp.json();
  if (!resp.ok) { toast(data.message || 'Impossible de charger la file.', true); renderReview(); return; }
  applyQueue(data, true);
}
function applyQueue(data, jumpToFirstOpen) {
  const prevId = RV.items[RV.idx] ? RV.items[RV.idx].id : null;
  RV.items = data.items || [];
  RV.findings = data.findings || [];
  RV.summary = data.summary;
  let idx = RV.items.findIndex(it => !it.done);
  if (!jumpToFirstOpen && prevId) {
    const after = RV.items.findIndex(it => it.id === prevId);
    const nextOpen = RV.items.findIndex((it, i) => i > after && !it.done);
    if (nextOpen >= 0) idx = nextOpen;
  }
  RV.idx = idx >= 0 ? idx : 0;
  renderReview();
}
function renderReviewHead() {
  const s = RV.summary;
  const head = document.getElementById('rvHead');
  if (!s) { head.innerHTML = ''; return; }
  const st = s.stats || {};
  const tot = st.total || 1;
  const seg = (cls, n) => n ? '<span class="' + cls + '" style="width:' + (100 * n / tot).toFixed(2) + '%"></span>' : '';
  head.innerHTML = '<div><div class="muted">Couverture de l’évaluation</div><strong style="font-size:1.3rem;color:var(--primary);">' + Number(s.coverage_pct).toFixed(0) + ' %</strong> <span class="muted">· ' + escHtml(s.score_label) + '</span>'
    + '<div class="cov-bar">' + seg('seg-c', st.compliant) + seg('seg-p', st.partially_compliant) + seg('seg-n', st.non_compliant) + seg('seg-a', st.not_applicable) + seg('seg-v', st.not_verifiable) + '</div>'
    + '<div class="muted">' + (st.not_verifiable || 0) + ' exigence(s) encore à instruire sur ' + (st.total || 0) + '</div></div>'
    + '<div><div class="muted">Porte CAT</div>' + badgeForCat(s.cat_verdict) + (s.cat_not_verifiable ? ' <span class="muted">' + s.cat_not_verifiable + ' CAT non vérifiable(s)</span>' : '')
    + '<div class="progress-wrap" aria-label="Avancement de la file"><div class="progress-bar" style="width:' + (s.queue_total ? (100 * s.queue_done / s.queue_total) : 0).toFixed(1) + '%"></div></div>'
    + '<div class="muted">' + s.queue_done + ' / ' + s.queue_total + ' élément(s) traités</div></div>';
}
function renderReviewQueue() {
  const box = document.getElementById('rvQueue');
  if (!RV.items.length) { box.innerHTML = RV.path ? '<p class="muted" style="padding:10px;">Rien à instruire pour cet audit.</p>' : ''; return; }
  let html = '';
  let lastGroup = '';
  RV.items.forEach((it, i) => {
    const group = it.kind === 'finding' ? 'Indices AUTO à confirmer' : (it.gate === 'blocking_cat' ? 'Bloquantes CAT' : 'Autres exigences');
    if (group !== lastGroup) { html += '<div class="q-sep">' + group + '</div>'; lastGroup = group; }
    html += '<button type="button" role="option" aria-selected="' + (i === RV.idx) + '" class="q-item' + (it.done ? ' done' : '') + (i === RV.idx ? ' cur' : '') + '" data-idx="' + i + '">'
      + '<span class="mk">' + (it.done ? '✓' : '') + '</span><span>' + escHtml(it.id) + ' · ' + escHtml(it.title) + '</span></button>';
  });
  box.innerHTML = html;
  const cur = box.querySelector('.q-item.cur');
  if (cur) cur.scrollIntoView({ block: 'nearest' });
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
    RV.idx = Math.min(RV.idx + 1, RV.items.length - 1);
    renderReview();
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
  toast(it.id + ' enregistré.');
  applyQueue(data, false);
  refreshGallery();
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
  toast('Régénération lancée (suivi dans l’onglet Nouvel Audit).');
  pollJob(data.job_id);
}
async function resumeRunningJobs() {
  try {
    const resp = await fetch('/api/jobs');
    const data = await resp.json();
    const running = (data.jobs || []).find(j => j.status === 'running');
    if (running) { toast('Reprise du suivi du job ' + running.job_id + '.'); pollJob(running.job_id); }
  } catch (e) {}
}
const _INT_COPY_STORE = {};
let _INT_COPY_SEQ = 0;
function makeCopyBlock(label, text) {
  const id = 'copy_' + (++_INT_COPY_SEQ);
  _INT_COPY_STORE[id] = text;
  return '<div class="rv-label">' + escHtml(label)
    + ' <button type="button" class="btn" style="padding:2px 8px;font-size:0.74rem;margin-left:6px;" onclick="copyIntSnippet(\\'' + id + '\\')">Copier</button></div>'
    + '<pre class="ev">' + escHtml(text) + '</pre>';
}
async function copyIntSnippet(id) {
  const txt = _INT_COPY_STORE[id] || '';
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
    toast('Copié dans le presse-papiers.');
  } catch (e) {
    toast('Copie impossible automatiquement.', true);
  }
}
async function loadIntegrations() {
  const profile = document.getElementById('intProfile')?.value || 'read-only';
  const httpUrl = document.getElementById('intHttpUrl')?.value.trim() || 'http://127.0.0.1:8090/mcp';
  const resp = await fetch('/api/integrations?profile=' + encodeURIComponent(profile) + '&http_url=' + encodeURIComponent(httpUrl));
  if (!resp.ok) return;
  const data = await resp.json();
  document.getElementById('intAllInOne').innerHTML =
    '<strong>Installation multi-clients en 1 commande (Claude + Gemini + Codex + ChatGPT) :</strong>'
    + makeCopyBlock('Commande CLI tout-en-un', data.all_in_one_command || '');
  const order = ['gemini', 'claude', 'chatgpt', 'codex'];
  document.getElementById('intGrid').innerHTML = order.map(key => {
    const item = data[key];
    if (!item) return '';
    let blocks = '';
    if (item.cli_command) blocks += makeCopyBlock('Configuration projet (' + (item.config_file || '') + ')', item.cli_command);
    if (item.cli_user_command) blocks += makeCopyBlock('Profil global utilisateur', item.cli_user_command);
    if (item.cli_desktop_command) blocks += makeCopyBlock('Claude Desktop (' + (item.desktop_config_file || '') + ')', item.cli_desktop_command);
    if (item.server_command) blocks += makeCopyBlock('Serveur Streamable HTTP', item.server_command);
    if (item.config_json) blocks += makeCopyBlock('JSON MCP', item.config_json);
    if (item.config_toml) blocks += makeCopyBlock('TOML MCP', item.config_toml);
    if (item.instructions_markdown) blocks += makeCopyBlock('Instructions système (' + (item.instructions_file || '') + ')', item.instructions_markdown);
    const hint = item.https_tunnel_hint ? '<p class="muted">' + escHtml(item.https_tunnel_hint) + '</p>' : '';
    return '<article class="card"><div class="card-head"><h3>' + escHtml(item.title) + '</h3><span class="pill pill-ok">' + escHtml(key.toUpperCase()) + '</span></div>'
      + hint + blocks + '</article>';
  }).join('');
}
window.addEventListener('DOMContentLoaded', () => {
  if (STUDIO_BOOT.allow_exec) document.getElementById('wizExecWrap').style.display = 'flex';
  renderPacksCatalog(STUDIO_BOOT.packs || []);
  renderGallery(STUDIO_BOOT.projects || []);
  loadIntegrations();
  try { document.getElementById('rvReviewer').value = localStorage.getItem('myarchitec-reviewer') || ''; } catch (e) {}
  document.getElementById('galleryGrid').addEventListener('click', ev => {
    const b = ev.target.closest('[data-review]');
    if (b) openReview(b.dataset.review);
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
    const map = { c: 'compliant', p: 'partially_compliant', n: 'non_compliant', a: 'not_applicable', v: 'confirm', e: 'dismiss', s: 'skip' };
    const dec = map[ev.key.toLowerCase()];
    if (!dec) return;
    const btn = document.querySelector('#rvCard .dec[data-dec="' + dec + '"]');
    if (btn && !btn.disabled) { ev.preventDefault(); submitDecision(dec); }
  });
  resumeRunningJobs();
});
</script>
</body>
</html>"""


def create_studio_app(
    reports_dir: str | Path = "./audit-output",
    *,
    allow_exec: bool = False,
) -> Starlette:
    """Construit l'application ASGI Starlette pour MyArchitec Studio (`myarchitec ui`)."""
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
            (target_dir / "audit-dashboard.html", "Ouvrir Portail HTML"),
            (next(iter(sorted(target_dir.glob("audit-executive-*.docx"), reverse=True)), None), "Synthèse CODIR (.docx)"),
            (next(iter(sorted(target_dir.glob("audit-architecture-*.docx"), reverse=True)), None), "Rapport Word (.docx)"),
            (target_dir / "specs" / "specs-dashboard.html", "Portail Spécifications"),
            (next(iter(sorted((target_dir / "specs").glob("specifications-*.docx"), reverse=True)), None) if (target_dir / "specs").is_dir() else None, "Specs Word (.docx)"),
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
            else:
                raise ValueError(f"Mode de job inconnu: {mode}")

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
                "projects": scan_reports_gallery(root),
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

    async def api_projects(_request: Request) -> Response:
        return JSONResponse({"reports_dir": str(root), "projects": scan_reports_gallery(root)})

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
        }
        thread = threading.Thread(target=_run_job_worker, args=(job_id, worker_params), daemon=True)
        thread.start()
        return JSONResponse(job_record, status_code=202)

    async def api_compare(request: Request) -> Response:
        data = await request.json()
        b_rel = str(data.get("baseline_rel_path") or "").strip()
        c_rel = str(data.get("current_rel_path") or "").strip()
        try:
            b_file = _safe_file_within_root(root, b_rel)
            c_file = _safe_file_within_root(root, c_rel)
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)
        try:
            return JSONResponse(compare_audit_results(b_file, c_file))
        except AuditError as exc:
            return _audit_error_response(exc)

    def _results_file_from(raw_rel: str) -> Path:
        target = _safe_file_within_root(root, raw_rel)
        if target.suffix.lower() != ".json" or not target.is_file():
            raise FileNotFoundError("Fichier audit-results.json introuvable.")
        return target

    async def api_review_queue(request: Request) -> Response:
        raw_rel = str(request.query_params.get("results_rel_path") or "").strip()
        try:
            r_file = _results_file_from(raw_rel)
        except PermissionError as exc:
            return JSONResponse({"error": "forbidden", "message": str(exc)}, status_code=403)
        except FileNotFoundError as exc:
            return JSONResponse({"error": "not_found", "message": str(exc)}, status_code=404)
        try:
            return JSONResponse(build_review_queue(r_file))
        except AuditError as exc:
            return _audit_error_response(exc)

    review_lock = threading.Lock()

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
                return JSONResponse(apply_review_decision(r_file, data))
        except AuditError as exc:
            return _audit_error_response(exc)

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
        Route("/api/packs", api_packs, methods=["GET"]),
        Route("/api/packs/recommend", api_packs_recommend, methods=["POST"]),
        Route("/api/integrations", api_integrations, methods=["GET"]),
        Route("/api/jobs", api_jobs_list, methods=["GET"]),
        Route("/api/jobs", api_jobs_create, methods=["POST"]),
        Route("/api/jobs/{job_id}", api_job_detail, methods=["GET"]),
        Route("/api/compare", api_compare, methods=["POST"]),
        Route("/api/export-issues", api_export_issues, methods=["POST"]),
        Route("/api/review/queue", api_review_queue, methods=["GET"]),
        Route("/api/review/decision", api_review_decision, methods=["POST"]),
        Route("/reports", reports_index, methods=["GET"]),
        Route("/reports/", reports_index, methods=["GET"]),
        Route("/reports/{file_path:path}", reports_file, methods=["GET"]),
    ]
    return Starlette(routes=routes)


def run_studio_server(
    reports_dir: str | Path = "./audit-output",
    *,
    host: str = "127.0.0.1",
    port: int = 8095,
    allow_exec: bool = False,
    open_browser: bool = False,
) -> None:
    """Démarre le serveur HTTP local MyArchitec Studio via Uvicorn."""
    app = create_studio_app(reports_dir=reports_dir, allow_exec=allow_exec)
    if open_browser:
        url_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
        timer = threading.Timer(1.0, lambda: webbrowser.open(f"http://{url_host}:{port}/"))
        timer.daemon = True
        timer.start()
    uvicorn.run(app, host=host, port=port, log_level="info")
