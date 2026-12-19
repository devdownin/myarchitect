"""Rendu standardisé et validation QA bloquante des 3 livrables de spécifications."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import date
import json
from pathlib import Path
import re
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.models import SourceKind, SpecTraceability
from myarchitec.common.redaction import contains_unredacted_secret, redact_text
from myarchitec.common.workspace import IsolatedWorkspace, is_git_remote_url, prepare_output_dir, resolve_source
from myarchitec.repo_mcp.topology import WORKSPACE_MANIFEST_NAMES, _load_workspace_manifest

from .evidence import verify_source_slice
from .spec_docx_generator import generate_spec_docx
from .spec_registry import build_spec_registry_from_draft, load_spec_registry, save_spec_registry

SPEC_FILENAMES = (
    "01-project-overview.md",
    "02-functional-specifications.md",
    "03-technical-specifications.md",
)

# Exigences minimales de sections `##` par livrable (normalisées en minuscules sans accents simples)
REQUIRED_SECTION_KEYWORDS: dict[str, list[tuple[str, tuple[str, ...]]]] = {
    "01-project-overview.md": [
        ("Identité & périmètre", ("identit", "périmètre", "perimetre", "overview", "fiche")),
        ("Finalité produit", ("finalit", "objectif", "purpose", "contexte")),
        ("Acteurs & systèmes externes", ("acteur", "système", "systeme", "persona")),
        ("Cartographie applicative & flux", ("cartograph", "module", "service", "flux", "application")),
        ("Glossaire & écarts doc/code", ("glossaire", "écart", "ecart", "terminolog")),
    ],
    "02-functional-specifications.md": [
        ("Domaines & fonctionnalités (FEAT)", ("domaine", "fonctionnalit", "feat")),
        ("Acteurs, rôles & permissions", ("permission", "rôle", "role", "matrice", "habilit")),
        ("Cas d'usage (UC)", ("cas d", "use case", "parcours", "scénario", "scenario")),
        ("Règles métier (RG) & états", ("règle", "regle", "état", "etat", "transition", "calcul")),
        ("Interfaces, mode dégradé & hypothèses", ("dégradé", "degrade", "hypoth", "interface", "écran", "ecran")),
    ],
    "03-technical-specifications.md": [
        ("Architecture logicielle", ("architecture", "composant", "conteneur")),
        ("Stack technique & versions", ("stack", "technolog", "dépendance", "dependance", "version")),
        ("Interfaces & contrats", ("interface", "contrat", "api", "endpoint", "événement", "evenement")),
        ("Données & persistance", ("donnée", "donnee", "persistance", "stockage", "modèle", "modele")),
        ("Exigences non fonctionnelles", ("non fonctionnel", "sécurité", "securite", "résilience", "resilience", "observabilit")),
        ("Build, tests & déploiement", ("build", "test", "ci/cd", "déploiement", "deploiement", "configuration")),
        ("Dettes & risques techniques", ("dette", "risque", "audit")),
    ],
}

KNOWN_EXTENSIONS = (
    "java|kt|cs|vb|fs|py|ts|tsx|js|jsx|go|yml|yaml|json|xml|sql|md|properties|csproj|sln|toml|sh|ps1"
)
# Capture uniquement les références backtickées `path/to/file.ext:10` ou `path/to/file.ext:10-25` ou `Dockerfile:10`
CODE_REF_RE = re.compile(
    rf"`((?:[A-Za-z0-9_.\-]+/)*(?:[A-Za-z0-9_.\-]+\.(?:{KNOWN_EXTENSIONS})|Dockerfile(?:\.[A-Za-z0-9_.\-]+)?)):(\d+)(?:-(\d+))?`"
)
SPEC_ID_RE = re.compile(r"\b(FEAT-\d+|UC-\d+|RG-\d+|NFR-\d+)\b")


def _strip_accents_lower(text: str) -> str:
    repl = (
        ("é", "e"),
        ("è", "e"),
        ("ê", "e"),
        ("ë", "e"),
        ("à", "a"),
        ("â", "a"),
        ("î", "i"),
        ("ï", "i"),
        ("ô", "o"),
        ("ö", "o"),
        ("ù", "u"),
        ("û", "u"),
        ("ç", "c"),
    )
    out = text.lower()
    for a, b in repl:
        out = out.replace(a, b)
    return out


def _extract_h2_headings(md_text: str) -> list[str]:
    headings: list[str] = []
    in_code_block = False
    for line in md_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code_block = not in_code_block
            continue
        if not in_code_block and stripped.startswith("## "):
            headings.append(stripped[3:].strip())
    return headings


def _load_audit_summary(audit_results_path: str | Path | None) -> dict[str, Any] | None:
    if not audit_results_path:
        return None
    p = Path(audit_results_path).expanduser().resolve()
    if not p.is_file():
        raise AuditError(
            ErrorCode.INVALID_INPUT,
            f"Fichier audit-results.json introuvable: '{p}'.",
            {"audit_results_path": str(p)},
        )
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise AuditError(
            ErrorCode.VALIDATION_FAILED,
            f"audit-results.json invalide: {exc}",
            {"audit_results_path": str(p)},
        ) from exc


def _render_from_spec_data(
    spec_data: dict[str, Any],
    audit_data: dict[str, Any] | None,
) -> dict[str, str]:
    project_name = str(spec_data.get("project_name") or "Projet")
    topology = str(spec_data.get("topology") or "single_repo_local")
    repo = str(spec_data.get("repository") or "N/A")
    branch = str(spec_data.get("branch") or "N/A")
    commit = str(spec_data.get("commit") or "N/A")
    generated_at = str(spec_data.get("generated_at") or date.today().isoformat())
    confidence = str(spec_data.get("overall_confidence") or "high")

    purpose = str(spec_data.get("purpose") or "Synthèse extraite statiquement depuis le code et les configurations du projet.")
    in_scope = spec_data.get("in_scope") or ["Périmètre principal extrait des manifests et points d'entrée."]
    out_of_scope = spec_data.get("out_of_scope") or ["Exécution runtime non instrumentée en lecture seule."]
    actors = spec_data.get("actors") or []
    external_systems = spec_data.get("external_systems") or []
    applications = spec_data.get("applications") or []
    glossary = spec_data.get("glossary") or []
    doc_gaps = spec_data.get("doc_code_gaps") or []
    overview_diagram = str(
        spec_data.get("context_mermaid")
        or f"flowchart LR\n    U[\"Utilisateur / Client\"] --> APP[\"{project_name}\"]"
    )

    domains = spec_data.get("functional_domains") or []
    permissions = spec_data.get("permissions_matrix") or []
    use_cases = spec_data.get("use_cases") or []
    business_rules = spec_data.get("business_rules") or []
    degraded_modes = spec_data.get("degraded_modes") or []
    hypotheses = spec_data.get("hypotheses") or []

    arch_summary = str(spec_data.get("architecture_summary") or "Architecture logicielle extraite depuis le graphe de dépendances et les points d'entrée.")
    tech_stack = spec_data.get("tech_stack") or []
    interfaces = spec_data.get("interfaces") or []
    data_models = spec_data.get("data_models") or []
    nfrs = spec_data.get("nfrs") or {}
    build_ci = spec_data.get("build_and_deployment") or {}
    tech_risks = spec_data.get("technical_risks") or []

    if audit_data and not tech_risks:
        for f in audit_data.get("findings", []):
            if f.get("severity") in ("critical", "high", "medium"):
                tech_risks.append(
                    {
                        "id": f.get("finding_id"),
                        "severity": f.get("severity"),
                        "title": f.get("title"),
                        "impact": f.get("impact"),
                    }
                )

    def _bullets(items: list[Any]) -> str:
        if not items:
            return "- *Aucun élément renseigné.*"
        return "\n".join(f"- {item}" for item in items)

    # 01-project-overview.md
    actor_rows = "\n".join(
        f"| {a.get('name', '-')} | {a.get('role', '-')} | {a.get('auth', '-')} | {a.get('evidence', '-')} |"
        for a in actors
    ) or "| Utilisateur / Opérateur | Usage applicatif | Selon config | `README.md:1` |"
    ext_rows = "\n".join(
        f"| {e.get('name', '-')} | {e.get('protocol', '-')} | {e.get('purpose', '-')} | {e.get('evidence', '-')} |"
        for e in external_systems
    ) or "| - | - | Aucun système externe détecté | - |"
    app_rows = "\n".join(
        f"| {ap.get('id', '-')} | {ap.get('name', '-')} | {ap.get('role', '-')} | {ap.get('stack', '-')} | {ap.get('path', '.')} |"
        for ap in applications
    ) or f"| APP-01 | {project_name} | Application | - | `.` |"
    gloss_rows = "\n".join(
        f"| {g.get('term', '-')} | {g.get('definition', '-')} | {g.get('evidence', '-')} |"
        for g in glossary
    ) or "| - | Aucun terme spécifique recensé | - |"

    doc01 = f"""# 01 — Vue d'ensemble du projet : {project_name}

## 1. Fiche d'identité & périmètre

- **Projet** : `{project_name}`
- **Topologie détectée** : `{topology}`
- **Source** : `{repo}` (branche `{branch}`, commit `{commit}`)
- **Date d'analyse** : `{generated_at}` · **Confiance globale** : `{confidence}`
{f"- **Audit d'architecture lié** : `{audit_data.get('audit_id')}` (score `{audit_data.get('summary', {}).get('overall_maturity', {}).get('score_0_100')}/100`)" if audit_data else ""}

### Inclus dans le périmètre
{_bullets(in_scope)}

### Hors périmètre
{_bullets(out_of_scope)}

## 2. Finalité produit

{purpose}

## 3. Acteurs & systèmes externes

### Acteurs
| Acteur | Rôle | Authentification / accès | Preuve |
|---|---|---|---|
{actor_rows}

### Systèmes externes
| Système | Protocole / intégration | Rôle | Preuve |
|---|---|---|---|
{ext_rows}

```mermaid
{overview_diagram}
```

## 4. Cartographie applicative & flux

| ID | Application / Service | Rôle | Stack | Emplacement |
|---|---|---|---|---|
{app_rows}

## 5. Glossaire métier & écarts documentation / code

### Glossaire
| Terme | Définition observée dans le code | Preuve |
|---|---|---|
{gloss_rows}

### Écarts constatés entre documentation et implémentation
{_bullets(doc_gaps)}
"""

    # 02-functional-specifications.md
    feat_rows = "\n".join(
        f"| {d.get('id', '-')} | {d.get('domain', '-')} | {d.get('name', '-')} | {d.get('summary', '-')} | {d.get('evidence', '-')} |"
        for d in domains
    ) or "| FEAT-001 | Cœur applicatif | Fonctions principales | Extrait du code source | - |"
    perm_rows = "\n".join(
        f"| {p.get('actor', '-')} | {p.get('surface', '-')} | {p.get('rights', '-')} | {p.get('evidence', '-')} |"
        for p in permissions
    ) or "| Opérateur | API / UI | Selon politique de sécurité | - |"

    def _is_unvalidated_inferred(item: dict[str, Any], default_level: str = "fact") -> bool:
        qual = str(item.get("qualification") or "").strip().upper()
        level = str(item.get("info_level") or default_level).strip().lower()
        inferred = qual == "INFERRED" or level in ("deduction", "hypothesis")
        hr = item.get("human_review") if isinstance(item.get("human_review"), dict) else {}
        hr_status = str(hr.get("status") or "pending").strip().lower()
        return inferred and hr_status != "validated"

    uc_blocks: list[str] = []
    for uc in use_cases:
        badge = " *(non validée)*" if _is_unvalidated_inferred(uc, "fact") else ""
        uc_blocks.append(
            f"""### {uc.get('id', 'UC-001')} — {uc.get('title', 'Cas d’usage')}{badge}
- **Niveau d'information** : `{uc.get('info_level', 'fact')}` · **Preuves** : {', '.join(uc.get('evidence', [])) or '-'}
- **Acteurs** : {uc.get('actor', '-')}
- **Déclencheur** : {uc.get('trigger', '-')}
- **Préconditions** : {uc.get('preconditions', '-')}
- **Flux nominal** : {uc.get('main_flow', '-')}
- **Flux alternatifs / erreurs** : {uc.get('error_flows', '-')}
- **Postconditions** : {uc.get('postconditions', '-')}"""
        )
    uc_section = "\n\n".join(uc_blocks) if uc_blocks else "### UC-001 — Flux principal\n- Aucun cas d'usage détaillé fourni."

    rg_rows = "\n".join(
        f"| {r.get('id', '-')} | {r.get('rule', '-')}{' *(non validée)*' if _is_unvalidated_inferred(r, 'fact') else ''} | {r.get('values', '-')} | {r.get('info_level', 'fact')} | {r.get('evidence', '-')} |"
        for r in business_rules
    ) or "| RG-001 | Aucune règle métier explicite extraite | - | fact | - |"

    doc02 = f"""# 02 — Spécifications fonctionnelles : {project_name}

## 1. Domaines fonctionnels & fonctionnalités (`FEAT-*`)

| ID | Domaine | Fonctionnalité | Description | Preuves |
|---|---|---|---|---|
{feat_rows}

## 2. Matrice acteurs, rôles & permissions

| Acteur / Client | Surface | Droits / garde-fous constatés | Preuves |
|---|---|---|---|
{perm_rows}

## 3. Cas d'usage détaillés (`UC-*`)

{uc_section}

## 4. Règles métier (`RG-*`), seuils & états

| ID | Règle métier | Paramètres / seuils | Niveau | Preuves |
|---|---|---|---|---|
{rg_rows}

## 5. Interfaces, comportements dégradés & hypothèses à valider

### Comportements dégradés & gestion d'erreurs fonctionnelles
{_bullets(degraded_modes)}

### Zones d'ombre & hypothèses à confirmer (`[HYPOTHÈSE]` / `[DÉDUCTION]`)
{_bullets(hypotheses)}
"""

    # 03-technical-specifications.md
    stack_rows = "\n".join(
        f"| {s.get('component', '-')} | {s.get('version', '-')} | {s.get('role', '-')} | {s.get('evidence', '-')} |"
        for s in tech_stack
    ) or "| Runtime | - | Détecté dans les manifests | - |"
    iface_rows = "\n".join(
        f"| {i.get('kind', '-')} | {i.get('name', '-')} | {i.get('contract', '-')} | {i.get('auth', '-')} | {i.get('evidence', '-')} |"
        for i in interfaces
    ) or "| HTTP/API | - | Aucune interface recensée | - | - |"
    data_rows = "\n".join(
        f"| {m.get('store', '-')} | {m.get('name', '-')} | {m.get('role', '-')} | {m.get('retention', '-')} | {m.get('evidence', '-')} |"
        for m in data_models
    ) or "| - | - | Aucun modèle de données recensé | - | - |"
    risk_rows = "\n".join(
        f"| {r.get('id', '-')} | {r.get('severity', '-')} | {r.get('title', '-')} | {r.get('impact', '-')} |"
        for r in tech_risks
    ) or "| - | info | Aucune dette ou risque technique renseigné | - |"

    doc03 = f"""# 03 — Spécifications techniques : {project_name}

## 1. Architecture logicielle & composants

{arch_summary}

## 2. Stack technique & versions

| Composant / Librairie | Version | Rôle | Preuves |
|---|---|---|---|
{stack_rows}

## 3. Interfaces, API & contrats d'événements

| Type | Surface / Route / Topic | Contrat / Format | Sécurité | Preuves |
|---|---|---|---|---|
{iface_rows}

## 4. Modèle de données & persistance

| Support / Store | Entité / Table / Fichier | Rôle | Rétention / Transaction | Preuves |
|---|---|---|---|---|
{data_rows}

## 5. Exigences non fonctionnelles (sécurité, résilience, observabilité)

- **Sécurité & authentification** : {nfrs.get('security', 'Non spécifié.')}
- **Résilience, timeouts & limites** : {nfrs.get('resilience', 'Non spécifié.')}
- **Observabilité (logs, métriques, probes)** : {nfrs.get('observability', 'Non spécifié.')}

## 6. Build, tests, CI/CD & déploiement

- **Build & outillage** : {build_ci.get('build', 'Non spécifié.')}
- **Pyramide de tests** : {build_ci.get('tests', 'Non spécifié.')}
- **CI/CD & conteneurisation** : {build_ci.get('cicd', 'Non spécifié.')}

## 7. Dettes & risques techniques

| ID | Sévérité | Constat / Dette | Impact |
|---|---|---|---|
{risk_rows}
"""

    return {
        "01-project-overview.md": doc01,
        "02-functional-specifications.md": doc02,
        "03-technical-specifications.md": doc03,
    }


def _build_source_roots(source_path: str | Path) -> tuple[dict[str, Path], list[Any]]:
    """Ouvre un ou plusieurs workspaces lecture seule pour valider les citations `path:line`."""
    raw_str = str(source_path).strip()
    roots: dict[str, Path] = {}
    cms: list[Any] = []

    if not is_git_remote_url(raw_str):
        local_candidate = Path(raw_str).expanduser()
        manifest_path: Path | None = None
        if local_candidate.is_file() and (
            local_candidate.name in WORKSPACE_MANIFEST_NAMES
            or local_candidate.suffix.lower() in (".yml", ".yaml", ".json")
        ):
            manifest_path = local_candidate
        elif local_candidate.is_dir():
            for mf in WORKSPACE_MANIFEST_NAMES:
                if (local_candidate / mf).is_file():
                    manifest_path = local_candidate / mf
                    break

        if manifest_path is not None:
            manifest = _load_workspace_manifest(manifest_path)
            assert manifest is not None
            base_dir = manifest_path.parent.resolve()
            for idx, svc in enumerate(manifest["services"], 1):
                svc_name = str(svc.get("name") or f"service-{idx}")
                raw_svc = str(svc["source"]).strip()
                target = raw_svc if is_git_remote_url(raw_svc) else str((base_dir / raw_svc).resolve())
                desc = resolve_source(target, ref=svc.get("ref"))
                cm = (
                    IsolatedWorkspace(desc)
                    if desc.kind == SourceKind.GIT_REMOTE
                    else nullcontext(Path(desc.resolved_root))
                )
                cms.append(cm)
                svc_root = cm.__enter__()
                assert svc_root is not None
                roots[svc_name] = Path(svc_root)
            return roots, cms

    desc = resolve_source(source_path)
    cm = IsolatedWorkspace(desc) if desc.kind == SourceKind.GIT_REMOTE else nullcontext(Path(desc.resolved_root))
    cms.append(cm)
    root = cm.__enter__()
    assert root is not None
    roots[""] = Path(root)
    return roots, cms


def _resolve_ref_in_roots(rel_path: str, roots: dict[str, Path]) -> tuple[Path, str] | None:
    if "" in roots:
        return roots[""], rel_path
    if "/" in rel_path:
        svc, sub = rel_path.split("/", 1)
        if svc in roots:
            return roots[svc], sub
    for r in roots.values():
        candidate = r / rel_path
        if candidate.is_file():
            return r, rel_path
    return None


def validate_and_render_spec_bundle(
    output_dir: str | Path,
    source_path: str | Path | None = None,
    spec_data: dict[str, Any] | None = None,
    audit_results_path: str | Path | None = None,
    verify_references: bool = True,
    generate_docx: bool = True,
) -> dict[str, Any]:
    """Génère (si `spec_data` fourni), valide et trace les 3 documents de spécification."""
    out = prepare_output_dir(Path(output_dir), create_evidence=False)
    audit_data = _load_audit_summary(audit_results_path)

    rendered_paths: dict[str, str] = {}
    if spec_data is not None:
        safe_data = spec_data
        # Bloque immédiatement si les données d'entrée contiennent un secret en clair
        serialized_in = json.dumps(safe_data, ensure_ascii=False)
        secret_types_in = contains_unredacted_secret(serialized_in)
        if secret_types_in:
            return {
                "valid": False,
                "errors": [
                    {
                        "code": ErrorCode.SECRET_EXPOSURE_BLOCKED.value,
                        "message": f"Secret(s) non masqué(s) dans spec_data: {', '.join(secret_types_in)}.",
                        "context": {"secret_types": secret_types_in},
                    }
                ],
                "warnings": [],
                "files": {},
                "traceability_path": None,
                "stats": {},
            }
        rendered = _render_from_spec_data(safe_data, audit_data)
        for fname, content in rendered.items():
            target = out / fname
            target.write_text(content, encoding="utf-8")
            rendered_paths[fname] = str(target)

    errors: list[dict[str, Any]] = []
    warnings: list[str] = []
    docs_text: dict[str, str] = {}

    for fname in SPEC_FILENAMES:
        fpath = out / fname
        if not fpath.is_file():
            errors.append(
                {
                    "code": ErrorCode.VALIDATION_FAILED.value,
                    "message": f"Livrable obligatoire manquant: '{fname}'.",
                    "context": {"file": fname},
                }
            )
            continue
        text = fpath.read_text(encoding="utf-8", errors="replace")
        if not text.strip():
            errors.append(
                {
                    "code": ErrorCode.VALIDATION_FAILED.value,
                    "message": f"Livrable vide: '{fname}'.",
                    "context": {"file": fname},
                }
            )
            continue
        docs_text[fname] = text
        rendered_paths[fname] = str(fpath)

        # Contrôle anti-secrets
        sec_types = contains_unredacted_secret(text)
        if sec_types:
            errors.append(
                {
                    "code": ErrorCode.SECRET_EXPOSURE_BLOCKED.value,
                    "message": f"Secret(s) non masqué(s) détecté(s) dans '{fname}': {', '.join(sec_types)}.",
                    "context": {"file": fname, "secret_types": sec_types},
                }
            )

        # Contrôle des sections H2 obligatoires
        headings = [_strip_accents_lower(h) for h in _extract_h2_headings(text)]
        for section_label, keywords in REQUIRED_SECTION_KEYWORDS[fname]:
            if not any(any(kw in h for kw in keywords) for h in headings):
                errors.append(
                    {
                        "code": ErrorCode.VALIDATION_FAILED.value,
                        "message": f"Section obligatoire manquante dans '{fname}': {section_label}.",
                        "context": {"file": fname, "section": section_label},
                    }
                )

    # Extraction et vérification des citations `fichier:lignes` + IDs
    cited_refs: list[dict[str, Any]] = []
    spec_ids: dict[str, list[str]] = {"FEAT": [], "UC": [], "RG": [], "NFR": []}
    for fname, text in docs_text.items():
        for sid in SPEC_ID_RE.findall(text):
            prefix = sid.split("-", 1)[0]
            if prefix in spec_ids and sid not in spec_ids[prefix]:
                spec_ids[prefix].append(sid)
        for m in CODE_REF_RE.finditer(text):
            ref_path = m.group(1)
            s_line = int(m.group(2))
            e_line = int(m.group(3)) if m.group(3) else s_line
            cited_refs.append(
                {
                    "document": fname,
                    "path": ref_path,
                    "start_line": s_line,
                    "end_line": e_line,
                    "verified": False,
                }
            )

    # Registre typé des spécifications (`spec-registry.json`)
    registry_path = out / "spec-registry.json"
    registry_obj = None
    if spec_data is not None:
        prev_reg = load_spec_registry(registry_path) if registry_path.is_file() else None
        registry_obj, _ = build_spec_registry_from_draft(spec_data, previous_registry=prev_reg)
        save_spec_registry(registry_obj, registry_path)
        rendered_paths["registry"] = str(registry_path)
    elif registry_path.is_file():
        registry_obj = load_spec_registry(registry_path)
        rendered_paths["registry"] = str(registry_path)

    verified_count = 0
    if source_path is not None and verify_references and (cited_refs or (registry_obj and registry_obj.items)):
        roots, cms = _build_source_roots(source_path)
        try:
            for item in cited_refs:
                resolved = _resolve_ref_in_roots(item["path"], roots)
                if resolved is None:
                    errors.append(
                        {
                            "code": ErrorCode.VALIDATION_FAILED.value,
                            "message": f"Référence source introuvable: '{item['path']}:{item['start_line']}' (citée dans {item['document']}).",
                            "context": item,
                        }
                    )
                    continue
                s_root, sub_rel = resolved
                try:
                    verify_source_slice(s_root, sub_rel, item["start_line"], item["end_line"], None)
                    item["verified"] = True
                    verified_count += 1
                except AuditError as exc:
                    errors.append(
                        {
                            "code": ErrorCode.VALIDATION_FAILED.value,
                            "message": f"Référence source invalide dans {item['document']}: {exc.message}",
                            "context": item,
                        }
                    )

            if registry_obj is not None:
                for reg_item in registry_obj.items:
                    for anchor in reg_item.sources:
                        resolved = _resolve_ref_in_roots(anchor.file, roots)
                        if resolved is None:
                            errors.append(
                                {
                                    "code": ErrorCode.VALIDATION_FAILED.value,
                                    "message": f"Ancre source introuvable pour {reg_item.id}: '{anchor.file}:{anchor.start_line}'.",
                                    "context": {"spec_id": reg_item.id, "file": anchor.file, "start_line": anchor.start_line},
                                }
                            )
                            continue
                        s_root, sub_rel = resolved
                        try:
                            verify_source_slice(s_root, sub_rel, anchor.start_line, anchor.end_line, None)
                        except AuditError as exc:
                            errors.append(
                                {
                                    "code": ErrorCode.VALIDATION_FAILED.value,
                                    "message": f"Ancre source invalide pour {reg_item.id}: {exc.message}",
                                    "context": {"spec_id": reg_item.id, "file": anchor.file, "start_line": anchor.start_line},
                                }
                            )
        finally:
            for cm in reversed(cms):
                try:
                    cm.__exit__(None, None, None)
                except Exception:
                    pass
    elif verify_references and not cited_refs and docs_text:
        warnings.append("Aucune citation `fichier:ligne` n'a été détectée dans les spécifications.")

    # Vérification additionnelle : si audit_results_path fourni, s'assurer que les identifiants audités ou constats sont cohérents
    linked_audit: dict[str, Any] | None = None
    if audit_data is not None:
        linked_audit = {
            "audit_id": audit_data.get("audit_id"),
            "commit": audit_data.get("metadata", {}).get("commit"),
            "maturity_score": audit_data.get("summary", {}).get("overall_maturity", {}).get("score_0_100"),
            "maturity_level": audit_data.get("summary", {}).get("overall_maturity", {}).get("level"),
            "findings_count": len(audit_data.get("findings", [])),
        }

    traceability_path = out / "spec-traceability.json"
    traceability = SpecTraceability.model_validate(
        {
            "schema_version": "1.0",
            "generated_at": date.today().isoformat(),
            "valid": len(errors) == 0,
            "linked_audit": linked_audit,
            "files": {fname: rendered_paths.get(fname) for fname in SPEC_FILENAMES},
            "registry_path": rendered_paths.get("registry"),
            "spec_ids": {k: sorted(v) for k, v in spec_ids.items()},
            "citations_total": len(cited_refs),
            "citations_verified": verified_count,
            "citations": cited_refs,
            "errors": errors,
            "warnings": warnings,
        }
    ).model_dump(mode="json")
    traceability_path.write_text(
        redact_text(json.dumps(traceability, indent=2, ensure_ascii=False)).text,
        encoding="utf-8",
    )

    docx_info: dict[str, Any] | None = None
    if len(errors) == 0 and generate_docx:
        proj_hint = str(spec_data.get("project_name")) if isinstance(spec_data, dict) and spec_data.get("project_name") else None
        docx_info = generate_spec_docx(
            output_dir=out,
            project_name=proj_hint,
            audit_results_path=audit_results_path,
        )
        rendered_paths["docx"] = docx_info["docx_path"]
        if docx_info.get("html_path"):
            rendered_paths["html"] = docx_info["html_path"]
        traceability["docx_path"] = docx_info["docx_path"]
        traceability["html_path"] = docx_info.get("html_path")
        traceability["figures"] = docx_info["figures"]
        traceability = SpecTraceability.model_validate(traceability).model_dump(mode="json")
        traceability_path.write_text(
            redact_text(json.dumps(traceability, indent=2, ensure_ascii=False)).text,
            encoding="utf-8",
        )

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "files": rendered_paths,
        "docx_path": docx_info["docx_path"] if docx_info else None,
        "html_path": docx_info.get("html_path") if docx_info else None,
        "figures": docx_info["figures"] if docx_info else {},
        "images_embedded": docx_info["images_embedded"] if docx_info else 0,
        "traceability_path": str(traceability_path),
        "registry_path": rendered_paths.get("registry"),
        "stats": {
            "feat_count": len(spec_ids["FEAT"]),
            "uc_count": len(spec_ids["UC"]),
            "rg_count": len(spec_ids["RG"]),
            "citations_total": len(cited_refs),
            "citations_verified": verified_count,
        },
    }
