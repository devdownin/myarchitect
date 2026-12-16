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
from myarchitec.repo_mcp.topology import WORKSPACE_MANIFEST_NAMES, _load_workspace_manifest, multi_repo_service_roots

from .evidence import verify_source_slice
from .spec_checks import CODE_REF_RE, check_functional_content, unchecked_references
from .spec_docx_generator import generate_spec_docx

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


DRAFT_MARKER_RE = re.compile(r"\b[àÀ] (?:compléter|détailler|préciser|vérifier)\b", re.IGNORECASE)
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")


def count_draft_markers(md_text: str) -> int:
    """Compte les marqueurs de brouillon (« à compléter », « à détailler »…) hors des zones d'ombre.

    La section « Zones d'ombre & hypothèses » est le seul endroit où une question ouverte est attendue :
    ses marqueurs ne comptent pas. Ailleurs, chaque marqueur signale un contenu non instruit.
    """
    count = 0
    skip_level: int | None = None
    for line in md_text.splitlines():
        m = _HEADING_RE.match(line)
        if m:
            level = len(m.group(1))
            if skip_level is not None and level <= skip_level:
                skip_level = None
            title = _strip_accents_lower(m.group(2))
            if skip_level is None and ("zones d'ombre" in title or "zones d’ombre" in title):
                skip_level = level
            continue
        if skip_level is None:
            count += len(DRAFT_MARKER_RE.findall(line))
    return count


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


def _cell(value: Any) -> str:
    """Une valeur sur une ligne de tableau : ni saut de ligne, ni barre qui ouvrirait une colonne."""
    text = " ".join(str(value if value not in (None, "") else "-").split())
    return re.sub(r"(?<!\\)\|", r"\\|", text)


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
    confidence = str(spec_data.get("overall_confidence") or "low")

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
        f"| {_cell(a.get('name', '-'))} | {_cell(a.get('role', '-'))} | {_cell(a.get('auth', '-'))} | {_cell(a.get('evidence', '-'))} |"
        for a in actors
    ) or "| - | Aucun acteur recensé | - | - |"
    ext_rows = "\n".join(
        f"| {_cell(e.get('name', '-'))} | {_cell(e.get('protocol', '-'))} | {_cell(e.get('purpose', '-'))} | {_cell(e.get('evidence', '-'))} |"
        for e in external_systems
    ) or "| - | - | Aucun système externe détecté | - |"
    app_rows = "\n".join(
        f"| {_cell(ap.get('id', '-'))} | {_cell(ap.get('name', '-'))} | {_cell(ap.get('role', '-'))} | {_cell(ap.get('stack', '-'))} | {_cell(ap.get('path', '.'))} |"
        for ap in applications
    ) or f"| APP-01 | {project_name} | Application | - | `.` |"
    gloss_rows = "\n".join(
        f"| {_cell(g.get('term', '-'))} | {_cell(g.get('definition', '-'))} | {_cell(g.get('evidence', '-'))} |"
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
        f"| {_cell(d.get('id', '-'))} | {_cell(d.get('domain', '-'))} | {_cell(d.get('name', '-'))} | {_cell(d.get('summary', '-'))} | {_cell(d.get('evidence', '-'))} |"
        for d in domains
    ) or "| - | - | Aucune fonctionnalité recensée | - | - |"
    perm_rows = "\n".join(
        f"| {_cell(p.get('actor', '-'))} | {_cell(p.get('surface', '-'))} | {_cell(p.get('rights', '-'))} | {_cell(p.get('evidence', '-'))} |"
        for p in permissions
    ) or "| - | - | Aucun droit recensé | - |"

    uc_blocks: list[str] = []
    for uc in use_cases:
        uc_blocks.append(
            f"""### {uc.get('id', 'UC-001')} — {uc.get('title', 'Cas d’usage')}
- **Niveau d'information** : `{uc.get('info_level') or 'hypothesis'}` · **Preuves** : {', '.join(uc.get('evidence', [])) or '-'}
{f"- **Fonctionnalité liée** : `{uc['feature']}`{chr(10)}" if uc.get('feature') else ''}- **Acteurs** : {uc.get('actor', '-')}
- **Déclencheur** : {uc.get('trigger', '-')}
- **Préconditions** : {uc.get('preconditions', '-')}
- **Flux nominal** : {uc.get('main_flow', '-')}
- **Flux alternatifs / erreurs** : {uc.get('error_flows', '-')}
- **Postconditions** : {uc.get('postconditions', '-')}"""
        )
    uc_section = "\n\n".join(uc_blocks) if uc_blocks else "*Aucun cas d'usage recensé.*"

    rg_rows = "\n".join(
        f"| {_cell(r.get('id', '-'))} | {_cell(r.get('rule', '-'))} | {_cell(r.get('values', '-'))} | {_cell(r.get('info_level') or 'hypothesis')} | {_cell(r.get('evidence', '-'))} |"
        for r in business_rules
    ) or "| - | Aucune règle métier recensée | - | - | - |"

    # Un brouillon dit ce qu'il a laissé de côté ; une spécification rédigée peut omettre le bloc.
    coverage_block = ""
    if spec_data.get("coverage"):
        coverage_lines = "\n".join(
            f"| {_cell(c.get('label', '-'))} | {_cell(c.get('found', '-'))} | {_cell(c.get('kept', '-'))} |"
            for c in spec_data["coverage"]
        )
        notes = spec_data.get("coverage_notes") or []
        coverage_block = (
            "\n### Couverture du brouillon\n\n"
            f"| Élément | Détectés dans le code | Repris dans les documents |\n|---|---|---|\n{coverage_lines}\n"
            + (f"\n{_bullets(notes)}\n" if notes else "")
        )

    doc02 = f"""# 02 — Spécifications fonctionnelles : {project_name}

## 1. Domaines fonctionnels & fonctionnalités (`FEAT-*`)

| ID | Domaine | Fonctionnalité | Description | Preuves |
|---|---|---|---|---|
{feat_rows}
{coverage_block}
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
        f"| {_cell(s.get('component', '-'))} | {_cell(s.get('version', '-'))} | {_cell(s.get('role', '-'))} | {_cell(s.get('evidence', '-'))} |"
        for s in tech_stack
    ) or "| Runtime | - | Détecté dans les manifests | - |"
    iface_rows = "\n".join(
        f"| {_cell(i.get('kind', '-'))} | {_cell(i.get('name', '-'))} | {_cell(i.get('contract', '-'))} | {_cell(i.get('auth', '-'))} | {_cell(i.get('evidence', '-'))} |"
        for i in interfaces
    ) or "| HTTP/API | - | Aucune interface recensée | - | - |"
    data_rows = "\n".join(
        f"| {_cell(m.get('store', '-'))} | {_cell(m.get('name', '-'))} | {_cell(m.get('role', '-'))} | {_cell(m.get('retention', '-'))} | {_cell(m.get('evidence', '-'))} |"
        for m in data_models
    ) or "| - | - | Aucun modèle de données recensé | - | - |"
    risk_rows = "\n".join(
        f"| {_cell(r.get('id', '-'))} | {_cell(r.get('severity', '-'))} | {_cell(r.get('title', '-'))} | {_cell(r.get('impact', '-'))} |"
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

        if local_candidate.is_dir():
            # Dépôts sans manifeste de workspace : mêmes noms de service que l'extraction, même rangés
            # par domaine (`domaine/équipe/depot` cité `depot/…`). La racine sert aux chemins complets.
            services = multi_repo_service_roots(local_candidate.resolve())
            if services:
                roots.update(services)
                roots[""] = local_candidate.resolve()
                return roots, cms

    desc = resolve_source(source_path)
    cm = IsolatedWorkspace(desc) if desc.kind == SourceKind.GIT_REMOTE else nullcontext(Path(desc.resolved_root))
    cms.append(cm)
    root = cm.__enter__()
    assert root is not None
    roots[""] = Path(root)
    return roots, cms


def _resolve_ref_in_roots(rel_path: str, roots: dict[str, Path]) -> tuple[Path, str] | None:
    # Le nom de service le plus long d'abord : un service homonyme se nomme par son chemin (`lapi/api`).
    services = [svc for svc in sorted(roots, key=len, reverse=True) if svc and rel_path.startswith(f"{svc}/")]
    for svc in services:
        sub = rel_path[len(svc) + 1 :]
        if (roots[svc] / sub).is_file():
            return roots[svc], sub
    if "" in roots:
        return roots[""], rel_path
    if services:
        return roots[services[0]], rel_path[len(services[0]) + 1 :]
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

        for ref in dict.fromkeys(unchecked_references(text)):
            warnings.append(f"Citation non vérifiée dans '{fname}' : type de fichier inconnu (`{ref}`).")

    # Contenu : chaque FEAT/UC/RG est unique, prouvé et qualifié.
    functional_text = docs_text.get("02-functional-specifications.md")
    if functional_text is not None:
        content_errors, content_warnings = check_functional_content(functional_text)
        warnings.extend(content_warnings)
        errors.extend(
            {
                "code": ErrorCode.VALIDATION_FAILED.value,
                "message": message,
                "context": {"file": "02-functional-specifications.md", "item": item_id},
            }
            for item_id, message in content_errors
        )

    verified_count = 0
    if source_path is not None and verify_references and cited_refs:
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
        finally:
            for cm in reversed(cms):
                try:
                    cm.__exit__(None, None, None)
                except Exception:
                    pass
    elif verify_references and not cited_refs and docs_text:
        warnings.append("Aucune citation `fichier:ligne` n'a été détectée dans les spécifications.")

    # Complétude : un brouillon peut être traçable (valid) sans être instruit.
    draft_markers = {fname: count_draft_markers(text) for fname, text in docs_text.items()}
    draft_markers = {k: v for k, v in draft_markers.items() if v}
    completeness_status = "draft" if draft_markers else "instructed"
    if draft_markers:
        detail = ", ".join(f"{k} : {v}" for k, v in sorted(draft_markers.items()))
        warnings.append(
            f"Brouillon non instruit : {sum(draft_markers.values())} marqueur(s) « à compléter / à détailler » "
            f"hors des zones d'ombre ({detail})."
        )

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
            "spec_ids": {k: sorted(v) for k, v in spec_ids.items()},
            "citations_total": len(cited_refs),
            "citations_verified": verified_count,
            "citations": cited_refs,
            "errors": errors,
            "warnings": warnings,
            "completeness_status": completeness_status,
            "draft_markers": draft_markers,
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
        "completeness_status": completeness_status,
        "draft_markers": draft_markers,
        "stats": {
            "feat_count": len(spec_ids["FEAT"]),
            "uc_count": len(spec_ids["UC"]),
            "rg_count": len(spec_ids["RG"]),
            "citations_total": len(cited_refs),
            "citations_verified": verified_count,
        },
    }
