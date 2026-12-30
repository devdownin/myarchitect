"""Rendu standardisé et validation QA bloquante des 3 livrables de spécifications."""

from __future__ import annotations

from contextlib import ExitStack
import copy
from datetime import date
import json
from pathlib import Path
import re
from typing import Any

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.french import TOPOLOGY_FR, count, settle_plurals
from myarchitec.common.labels import display_finding_title
from myarchitec.common.models import SpecTraceability
from myarchitec.common.redaction import contains_unredacted_secret, redact_text
from myarchitec.common.workspace import prepare_output_dir
from myarchitec.repo_mcp.spec_surfaces import scan_roots

from .docx_theme import translate_spec_token_fr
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
    "java|kt|kts|groovy|scala|cs|vb|fs|py|ts|tsx|js|jsx|mjs|cjs|vue|go|rs|rb|php|c|h|cpp|hpp|swift"
    "|yml|yaml|json|xml|xsd|wsdl|sql|md|txt|rst|adoc|properties|csproj|vbproj|sln|props|targets|nuspec"
    "|config|cshtml|razor|aspx|ascx|asmx|xaml|resx|settings|gradle|toml|ini|cfg"
    "|html|css|scss|proto|avsc|graphql|tf|hcl|sh|bat|cmd|ps1|psm1|feature"
)
# Une référence backtickée `chemin/fichier.ext:10` ou `chemin/fichier.ext:10-25` (ou `Dockerfile:10`).
# Les segments acceptent les espaces : « Mon Projet/Web.config » existe dans les dépôts .NET, et une
# référence que la regex ne voit pas n'est jamais vérifiée. Une extension hors de la liste n'est
# retenue que sous un dossier : `kafka.svc:9092` est un hôte, `Services/Commande.svc:3` un fichier.
_SEG = r"[^`\n:/]+"
CODE_REF_RE = re.compile(
    rf"`((?:{_SEG}/)*(?:{_SEG}\.(?:{KNOWN_EXTENSIONS})|Dockerfile(?:\.{_SEG})?)"
    rf"|(?:{_SEG}/)+{_SEG}\.[A-Za-z0-9]{{1,12}}):(\d+)(?:-(\d+))?`",
    re.IGNORECASE,
)
# Une preuve qui ne pointe que vers de la documentation ne prouve pas le code : une règle inventée
# citant `README.md:1` passait la vérification, la ligne existant bel et bien.
DOC_ONLY_SUFFIXES = (".md", ".txt", ".rst", ".adoc")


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


_ELEMENT_ID_RE = re.compile(r"^(FEAT|UC|RG|NFR)-\d+$")
_ELEMENT_HEADING_RE = re.compile(r"^#{2,6}\s+[`*]*((?:FEAT|UC|RG|NFR)-\d+)[`*]*(?:\s|$)")
# Éléments qui portent une affirmation fonctionnelle : chacun doit citer le code qui la fonde.
EVIDENCE_REQUIRED_KINDS = ("FEAT", "UC", "RG")
DRAFT_BANNER_PREFIX = "> **Brouillon non instruit**"


def iter_spec_elements(md_text: str) -> list[dict[str, Any]]:
    """Les éléments *définis* (pas seulement cités) : ligne de table dont la 1re cellule est un ID,
    ou titre `### UC-001 — …` et son bloc jusqu'au titre suivant.

    Une mention (« Fonctionnalité liée : FEAT-001 ») n'est pas une définition : compter les mentions
    faisait afficher 1 FEAT, 1 UC et 1 RG pour un document vide.
    """
    elements: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    in_code = False
    for idx, line in enumerate(md_text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        if stripped.startswith("#"):
            current = None
            m = _ELEMENT_HEADING_RE.match(stripped)
            if m:
                current = {"id": m.group(1), "kind": m.group(1).split("-", 1)[0], "line": idx, "text": line}
                elements.append(current)
            continue
        if stripped.startswith("|"):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            first = cells[0].strip("`* ") if cells else ""
            if _ELEMENT_ID_RE.match(first):
                elements.append({"id": first, "kind": first.split("-", 1)[0], "line": idx, "text": line})
                continue
        if current is not None:
            current["text"] += "\n" + line
    return elements


def _structural_errors(docs_text: dict[str, str]) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """Doublons d'identifiants, éléments sans preuve ou prouvés par la seule documentation, document vide."""
    errors: list[dict[str, Any]] = []
    defined: dict[str, list[str]] = {"FEAT": [], "UC": [], "RG": [], "NFR": []}
    seen: dict[str, tuple[str, int]] = {}
    for fname, text in docs_text.items():
        for el in iter_spec_elements(text):
            where = f"{fname}:{el['line']}"
            if el["id"] in seen:
                first_doc, first_line = seen[el["id"]]
                errors.append(
                    {
                        "code": ErrorCode.VALIDATION_FAILED.value,
                        "message": f"Identifiant en double : {el['id']} ({where}, déjà défini en {first_doc}:{first_line}).",
                        "context": {"file": fname, "line": el["line"], "id": el["id"]},
                    }
                )
            else:
                seen[el["id"]] = (fname, el["line"])
                defined[el["kind"]].append(el["id"])
            if el["kind"] not in EVIDENCE_REQUIRED_KINDS:
                continue
            refs = [m.group(1) for m in CODE_REF_RE.finditer(el["text"])]
            if not refs:
                errors.append(
                    {
                        "code": ErrorCode.VALIDATION_FAILED.value,
                        "message": f"{el['id']} sans preuve `fichier:ligne` ({where}).",
                        "context": {"file": fname, "line": el["line"], "id": el["id"]},
                    }
                )
            elif all(r.lower().endswith(DOC_ONLY_SUFFIXES) for r in refs):
                errors.append(
                    {
                        "code": ErrorCode.VALIDATION_FAILED.value,
                        "message": (
                            f"{el['id']} n'est prouvé que par de la documentation ({', '.join(refs)}, {where}) : "
                            "une preuve doit citer le code ou la configuration."
                        ),
                        "context": {"file": fname, "line": el["line"], "id": el["id"]},
                    }
                )
    if "02-functional-specifications.md" in docs_text and not defined["FEAT"] and not defined["UC"]:
        errors.append(
            {
                "code": ErrorCode.VALIDATION_FAILED.value,
                "message": "Spécification fonctionnelle vide : aucune fonctionnalité (FEAT) ni cas d'usage (UC) défini.",
                "context": {"file": "02-functional-specifications.md"},
            }
        )
    return errors, defined


def apply_draft_banner(md_text: str, markers: int) -> str:
    """Pose (ou retire) l'avertissement de brouillon sous le titre du document.

    Le statut `draft` n'était lisible que dans `spec-traceability.json` : le document lui-même, celui
    qu'on transmet, ne disait pas qu'il restait à instruire.
    """
    lines = [ln for ln in md_text.splitlines() if not ln.startswith(DRAFT_BANNER_PREFIX)]
    # Le retrait laisse une ligne vide en double sous le titre : on la referme.
    if len(lines) > 2 and lines[0].startswith("# ") and lines[1] == "" and lines[2] == "":
        del lines[2]
    if markers:
        banner = (
            f"{DRAFT_BANNER_PREFIX} : {count(markers, 'point reste', 'points restent')} à instruire hors des zones d'ombre. "
            "Ce document ne vaut pas spécification validée."
        )
        insert_at = 1 if lines and lines[0].startswith("# ") else 0
        lines[insert_at:insert_at] = ["", banner] if insert_at else [banner, ""]
    out = "\n".join(lines)
    return out + "\n" if md_text.endswith("\n") else out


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


def render_coverage(coverage: dict[str, Any] | None) -> str:
    """Ce que le brouillon a trouvé et retenu, et ce qu'il a coupé : une coupe silencieuse se lisait
    comme une couverture complète (12 points d'entrée sur 141, sans un mot)."""
    if not coverage:
        return ""
    rows = [f"| {t['label']} | {t['found']} | {t['kept']} |" for t in coverage.get("triggers") or [] if t.get("found")]
    for key, label in (("domains", "Domaines fonctionnels (FEAT)"), ("business_rules", "Indices de règles métier (RG)")):
        if (coverage.get(key) or {}).get("found"):
            rows.append(f"| {label} | {coverage[key]['found']} | {coverage[key]['kept']} |")
    lines = ["", "### Couverture du brouillon", ""]
    if rows:
        lines += ["| Élément | Trouvés | Retenus |", "|---|---|---|", *rows]
    else:
        lines.append("*Aucun déclencheur trouvé (HTTP, MCP, WCF, message, tâche planifiée).*")
    if coverage.get("extraction_capped") or coverage.get("ignored"):
        lines.append("")
    for cat, n in sorted((coverage.get("extraction_capped") or {}).items()):
        lines.append(f"- Extraction plafonnée : `{cat}` {n['found']} trouvés, {n['read']} lus.")
    for ign in coverage.get("ignored") or []:
        lines.append(f"- Ignoré : `{ign['symbol']}` ({ign['reason']}).")
    if coverage.get("partial"):
        lines.append("")
        lines.append("Couverture partielle : les éléments non retenus restent à spécifier.")
    return "\n".join(lines) + "\n"


def render_state_machines(machines: list[dict[str, Any]]) -> str:
    """Un diagramme par énumération d'états, avec les seules transitions lues dans le code."""
    out: list[str] = []
    for sm in machines:
        out += ["", f"### États de `{sm['name']}` ({sm['rule']})", ""]
        transitions = sm.get("transitions") or []
        if transitions:
            out += ["```mermaid", "stateDiagram-v2"]
            out += [f"    {t['from']} --> {t['to']} : {t['by'].rsplit('.', 1)[-1]}" for t in transitions]
            out += ["```", ""]
            out += [f"- `{t['from']}` → `{t['to']}` par `{t['by']}` (`{t['path']}:{t['line']}`)" for t in transitions]
        else:
            out.append(f"Valeurs : {', '.join(f'`{v}`' for v in sm.get('values') or [])}.")
        assigned = sm.get("assigned") or {}
        lone = [v for v in assigned if not any(t["to"] == v for t in transitions)]
        if lone:
            out.append("- Affectés sans état d'origine lisible : " + ", ".join(f"`{v}` (`{assigned[v]}`)" for v in lone) + ".")
        unseen = [v for v in sm.get("values") or [] if v not in assigned]
        if unseen:
            out.append(f"- Non vus affectés dans le code lu : {', '.join(f'`{v}`' for v in unseen)}. Transitions à compléter.")
    return "\n".join(out) + ("\n" if out else "")


def render_nfr_candidates(candidates: list[dict[str, Any]]) -> str:
    if not candidates:
        return ""
    rows = []
    for c in candidates:
        thr = c.get("threshold") or {}
        seuil = f"{thr.get('comparator', '')} {thr.get('value')} {c.get('unit') or ''}".strip() if thr else "valeur de déploiement"
        rows.append(f"| {c['id']} | {c.get('type', '-')} | {c.get('metric', '-')} | {seuil} | `{c['key']}` | `{c['source']}` |")
    return "\n".join([
        "", "### ENF candidates (seuils de configuration)", "",
        "Des candidates, pas des exigences : seuil, fenêtre et criticité restent à valider par un responsable.", "",
        "| Candidate | Type | Métrique | Seuil | Clé | Source |", "|---|---|---|---|---|---|", *rows, "",
    ])


def render_technical_settings(settings: list[dict[str, Any]]) -> str:
    if not settings:
        return ""
    rows = [f"| `{t['name']}` | {t['value']} | {t['evidence']} |" for t in settings]
    return "\n".join([
        "", "### Réglages techniques relevés", "",
        "Constantes du mécanisme (délais, reprises, tailles, paramètres de modèle) : elles ne sont pas des règles métier.",
        "", "| Constante | Valeur | Preuve |", "|---|---|---|", *rows, "",
    ])


def coverage_warning(coverage: dict[str, Any] | None) -> str | None:
    if not coverage or not coverage.get("partial"):
        return None
    parts = [f"{t['label']} {t['kept']}/{t['found']}" for t in coverage.get("triggers") or [] if t["kept"] < t["found"]]
    for key, label in (("domains", "domaines"), ("business_rules", "règles")):
        c = coverage.get(key) or {}
        if c and c.get("kept", 0) < c.get("found", 0):
            parts.append(f"{label} {c['kept']}/{c['found']}")
    parts += [f"extraction `{k}` {v['read']}/{v['found']}" for k, v in sorted((coverage.get("extraction_capped") or {}).items())]
    return "Couverture partielle du brouillon (retenus/trouvés) : " + ", ".join(parts) + "."


def _steps(flow: Any) -> str:
    """Étapes numérotées en sous-liste : sans retrait, la première restait collée au libellé."""
    lines = [ln.strip() for ln in str(flow or "-").splitlines() if ln.strip()]
    if len(lines) < 2:
        return " ".join(lines) or "-"
    return "\n".join(["", *(f"  {ln}" for ln in lines)]) if re.match(r"1\.\s", lines[0]) else "\n".join([lines[0], *(f"  {ln}" for ln in lines[1:])])


def _clause(text: Any) -> str:
    """Une phrase saisie ou lue ailleurs, pliée dans « Étant donné …, quand …, alors … »."""
    raw = str(text or "-").strip().rstrip(".")
    return raw[:1].lower() + raw[1:] if re.match(r"(?:Un|Une|Le|La|Les|L'|Aucun|Aucune|Il|Elle)\b", raw) else raw


def _md_cell(value: Any) -> str:
    """Assainit une cellule de tableau Markdown (échappe `|` et supprime les retours à la ligne)."""
    raw = "-" if value is None else str(value)
    cleaned = re.sub(r"\r?\n+", " ", raw).strip()
    if not cleaned:
        return "-"
    return re.sub(r"(?<!\\)\|", r"\\|", cleaned)


def _md_row(*cells: Any) -> str:
    return "| " + " | ".join(_md_cell(c) for c in cells) + " |"


def _has_duplicate_explicit_ids(items: list[dict[str, Any]]) -> bool:
    seen: set[str] = set()
    for raw in items:
        item_id = str(raw.get("id") or "").strip()
        if item_id:
            if item_id in seen:
                return True
            seen.add(item_id)
    return False


def _enrich_spec_data_from_registry(
    spec_data: dict[str, Any],
    registry_obj: Any,
    *,
    has_previous_registry: bool = False,
) -> dict[str, Any]:
    """Propage les IDs réconciliés, qualifications et revues humaines depuis `spec-registry.json`."""
    enriched = copy.deepcopy(spec_data)
    if registry_obj is None or not getattr(registry_obj, "items", None):
        return enriched

    by_type: dict[str, list[Any]] = {"feature": [], "use_case": [], "business_rule": []}
    for item in registry_obj.items:
        t_val = getattr(item.type, "value", str(item.type))
        if t_val in by_type:
            by_type[t_val].append(item)

    feat_id_map: dict[str, str] = {}
    domains = [d for d in (enriched.get("functional_domains") or []) if isinstance(d, dict)]
    sync_feat_ids = has_previous_registry and not _has_duplicate_explicit_ids(domains)
    for raw, rec in zip(domains, by_type["feature"]):
        if sync_feat_ids:
            old_id = str(raw.get("id") or "").strip()
            if old_id and old_id != rec.id:
                feat_id_map[old_id] = rec.id
            raw["id"] = rec.id
        raw["qualification"] = getattr(rec.qualification, "value", str(rec.qualification))
        raw["human_review"] = rec.human_review.model_dump(mode="json")

    use_cases = [u for u in (enriched.get("use_cases") or []) if isinstance(u, dict)]
    sync_uc_ids = has_previous_registry and not _has_duplicate_explicit_ids(use_cases)
    for raw, rec in zip(use_cases, by_type["use_case"]):
        if sync_uc_ids:
            raw["id"] = rec.id
        raw["qualification"] = getattr(rec.qualification, "value", str(rec.qualification))
        raw["human_review"] = rec.human_review.model_dump(mode="json")
        if raw.get("feature") in feat_id_map:
            raw["feature"] = feat_id_map[raw["feature"]]

    rg_id_map: dict[str, str] = {}
    rules = [r for r in (enriched.get("business_rules") or []) if isinstance(r, dict)]
    sync_rg_ids = has_previous_registry and not _has_duplicate_explicit_ids(rules)
    for raw, rec in zip(rules, by_type["business_rule"]):
        if sync_rg_ids:
            old_id = str(raw.get("id") or "").strip()
            if old_id and old_id != rec.id:
                rg_id_map[old_id] = rec.id
            raw["id"] = rec.id
        raw["qualification"] = getattr(rec.qualification, "value", str(rec.qualification))
        raw["human_review"] = rec.human_review.model_dump(mode="json")

    if rg_id_map:
        for sm in enriched.get("state_machines") or []:
            if isinstance(sm, dict) and sm.get("rule") in rg_id_map:
                sm["rule"] = rg_id_map[sm["rule"]]

    return enriched


def _render_from_spec_data(
    spec_data: dict[str, Any],
    audit_data: dict[str, Any] | None,
) -> dict[str, str]:
    project_name = str(spec_data.get("project_name") or "Projet")
    topology = str(spec_data.get("topology") or "single_repo_local")
    repo = str(spec_data.get("repository") or "N/A")
    branch = str(spec_data.get("branch") or "N/A")
    commit_raw = str(spec_data.get("commit") or "N/A")
    commit = commit_raw[:8] if re.fullmatch(r"[0-9a-fA-F]{16,64}", commit_raw) else commit_raw
    topology = TOPOLOGY_FR.get(topology, topology)
    generated_at = str(spec_data.get("generated_at") or date.today().isoformat())
    # Sans indication, rien n'autorise « high » : la confiance se déclare, elle ne se présume pas.
    _conf_map = {"high": "Élevée", "medium": "Moyenne", "low": "Faible"}
    raw_conf = str(spec_data.get("overall_confidence") or "non évaluée").strip()
    confidence = _conf_map.get(raw_conf.lower(), raw_conf)
    nav_bar = "[01 Vue d'ensemble](01-project-overview.md) · [02 Spécifications fonctionnelles](02-functional-specifications.md) · [03 Spécifications techniques](03-technical-specifications.md)"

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

    def _table(header: str, rows: str, empty: str) -> str:
        # Une table vide reste vide : une ligne fictive (« FEAT-001 Cœur applicatif », un acteur
        # prouvé par `README.md:1`) faisait passer un document vide pour un document rempli.
        if not rows:
            return f"*{empty}*"
        cols = header.count("|") - 1
        return f"{header}\n|{'---|' * cols}\n{rows}"

    def _bullets(items: list[Any]) -> str:
        if not items:
            return "- *Aucun élément renseigné.*"
        return "\n".join(f"- {item}" for item in items)

    # 01-project-overview.md
    actor_rows = "\n".join(
        _md_row(a.get("name", "-"), a.get("role", "-"), a.get("auth", "-"), a.get("evidence", "-"))
        for a in actors
    )
    ext_rows = "\n".join(
        _md_row(e.get("name", "-"), e.get("protocol", "-"), e.get("purpose", "-"), e.get("evidence", "-"))
        for e in external_systems
    )
    app_rows = "\n".join(
        _md_row(ap.get("id", "-"), ap.get("name", "-"), ap.get("role", "-"), ap.get("stack", "-"), ap.get("path", "."))
        for ap in applications
    )
    gloss_rows = "\n".join(
        _md_row(g.get("term", "-"), g.get("definition", "-"), g.get("evidence", "-"))
        for g in glossary
    )

    volumetry = " · ".join([count(len(applications), "application"), count(len(domains), "domaine fonctionnel", "domaines fonctionnels"),
                            count(len(use_cases), "cas d'usage", "cas d'usage"), count(len(business_rules), "règle métier", "règles métier"),
                            count(len(interfaces), "interface")])

    doc01 = f"""# 01 — Vue d'ensemble du projet : {project_name}

> {nav_bar}

## 1. Fiche d'identité & périmètre

- **Projet** : `{project_name}`
- **Topologie détectée** : `{topology}`
- **Source** : `{repo}` (branche `{branch}`, commit `{commit}`)
- **Volumétrie** : {volumetry}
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
{_table("| Acteur | Rôle | Authentification / accès | Preuve |", actor_rows, "Aucun acteur extrait.")}

### Systèmes externes
{_table("| Système | Protocole / intégration | Rôle | Preuve |", ext_rows, "Aucun système externe détecté.")}

```mermaid
{overview_diagram}
```

## 4. Cartographie applicative & flux

{_table("| ID | Application / Service | Rôle | Stack | Emplacement |", app_rows, "Aucune application recensée.")}

## 5. Glossaire métier & écarts documentation / code

### Glossaire
{_table("| Terme | Définition observée dans le code | Preuve |", gloss_rows, "Aucun terme spécifique recensé.")}

### Écarts constatés entre documentation et implémentation
{_bullets(doc_gaps)}
"""

    # 02-functional-specifications.md
    feat_rows = "\n".join(
        _md_row(d.get("id", "-"), d.get("domain", "-"), d.get("name", "-"), d.get("summary", "-"), d.get("evidence", "-"))
        for d in domains
    )
    perm_rows = "\n".join(
        _md_row(p.get("actor", "-"), p.get("surface", "-"), p.get("rights", "-"), p.get("evidence", "-"))
        for p in permissions
    )

    def _is_unvalidated_inferred(item: dict[str, Any], default_level: str = "fact") -> bool:
        qual = str(item.get("qualification") or "").strip().upper()
        level = str(item.get("info_level") or default_level).strip().lower()
        inferred = qual == "INFERRED" or level in ("deduction", "hypothesis")
        hr = item.get("human_review") if isinstance(item.get("human_review"), dict) else {}
        hr_status = str(hr.get("status") or "pending").strip().lower()
        return inferred and hr_status != "validated"

    def _status_suffix(item: dict[str, Any], default_level: str, *, feminine: bool) -> str:
        qual = str(item.get("qualification") or "").strip().upper()
        parts: list[str] = []
        if qual == "STALE":
            parts.append(" *(obsolète — STALE)*")
        if _is_unvalidated_inferred(item, default_level):
            parts.append(" *(non validée)*" if feminine else " *(non validé)*")
        return "".join(parts)

    uc_blocks: list[str] = []
    for uc in use_cases:
        feature_line = f"- **Fonctionnalité liée** : {uc['feature']}\n" if uc.get("feature") else ""
        badge = _status_suffix(uc, "hypothesis", feminine=False)
        uc_blocks.append(
            f"""### {uc.get('id', 'UC-001')} — {uc.get('title', 'Cas d’usage')}{badge}
{feature_line}- **Niveau d'information** : {translate_spec_token_fr(uc.get('info_level') or 'hypothesis')}
- **Preuves** : {', '.join(uc.get('evidence', [])) or '-'}
- **Acteurs** : {uc.get('actor', '-')}
- **Déclencheur** : {uc.get('trigger', '-')}
- **Préconditions** : {uc.get('preconditions', '-')}
- **Flux nominal** : {_steps(uc.get('main_flow', '-'))}
- **Flux alternatifs / erreurs** : {uc.get('error_flows', '-')}
- **Postconditions** : {uc.get('postconditions', '-')}"""
        )
    uc_section = "\n\n".join(uc_blocks) if uc_blocks else "*Aucun cas d'usage extrait.*"

    rg_rows = "\n".join(
        _md_row(
            r.get("id", "-"),
            f"{r.get('rule', '-')}{_status_suffix(r, 'hypothesis', feminine=True)}",
            r.get("values", "-"),
            translate_spec_token_fr(r.get("info_level") or "hypothesis"),
            r.get("evidence", "-"),
        )
        for r in business_rules
    )

    gwt_scenarios = spec_data.get("gwt_scenarios") or []
    decision_tables = spec_data.get("decision_tables") or []
    extra_func_parts: list[str] = []
    if gwt_scenarios:
        gwt_rows = "\n".join(
            _md_row(
                s.get("id", "-"),
                s.get("title", "-"),
                f"**Étant donné** {_clause(s.get('given'))}, **quand** {_clause(s.get('when'))}, **alors** {_clause(s.get('then'))}.",
                s.get("evidence", "-"),
            )
            for s in gwt_scenarios
        )
        extra_func_parts.append(
            "\n### Scénarios Given / When / Then candidats\n\n"
            + _table("| ID | Scénario | Comportement attendu | Preuve |", gwt_rows, "Aucun scénario GWT.")
        )
    if decision_tables:
        dt_rows = "\n".join(
            _md_row(
                d.get("id", "-"),
                d.get("rule_symbol", "-"),
                d.get("condition", "-"),
                d.get("threshold_or_values", "-"),
                d.get("evidence", "-"),
            )
            for d in decision_tables
        )
        extra_func_parts.append(
            "\n### Tables de décision candidates\n\n"
            + _table("| ID | Symbole | Condition | Seuils / Valeurs | Preuve |", dt_rows, "Aucune table de décision.")
        )
    extra_func_md = ("\n".join(extra_func_parts) + "\n") if extra_func_parts else ""

    told = str(spec_data.get("journeys") or "")
    journeys = f"### Parcours de bout en bout\n\n{told}\n\n### Détail par cas d'usage\n\n" if told else ""
    doc02 = f"""# 02 — Spécifications fonctionnelles : {project_name}

> {nav_bar}

## 1. Domaines fonctionnels & fonctionnalités (`FEAT-*`)

{_table("| ID | Domaine | Fonctionnalité | Description | Preuves |", feat_rows, "Aucune fonctionnalité extraite.")}
{render_coverage(spec_data.get("coverage"))}
## 2. Matrice acteurs, rôles & permissions

{_table("| Acteur / Client | Surface | Droits / garde-fous constatés | Preuves |", perm_rows, "Aucune permission relevée.")}

## 3. Cas d'usage détaillés (`UC-*`)

{journeys}{uc_section}

## 4. Règles métier (`RG-*`), seuils & états

{_table("| ID | Règle métier | Paramètres / seuils | Niveau | Preuves |", rg_rows, "Aucune règle métier extraite.")}
{render_state_machines(spec_data.get("state_machines") or [])}{extra_func_md}
## 5. Interfaces, comportements dégradés & hypothèses à valider

### Comportements dégradés & gestion d'erreurs fonctionnelles
{_bullets(degraded_modes)}

### Zones d'ombre & hypothèses à confirmer (`[HYPOTHÈSE]` / `[DÉDUCTION]`)
{_bullets(hypotheses)}
"""

    # 03-technical-specifications.md
    stack_rows = "\n".join(
        _md_row(s.get("component", "-"), s.get("version", "-"), s.get("role", "-"), s.get("evidence", "-"))
        for s in tech_stack
    )
    iface_rows = "\n".join(
        _md_row(i.get("kind", "-"), i.get("name", "-"), i.get("contract", "-"), i.get("auth", "-"), i.get("evidence", "-"))
        for i in interfaces
    )
    data_rows = "\n".join(
        _md_row(m.get("store", "-"), m.get("name", "-"), m.get("role", "-"), m.get("retention", "-"), m.get("evidence", "-"))
        for m in data_models
    )
    risk_rows = "\n".join(
        _md_row(r.get("id", "-"), translate_spec_token_fr(str(r.get("severity") or "-")), display_finding_title(str(r.get("title") or "-")), r.get("impact", "-"))
        for r in tech_risks
    )

    doc03 = f"""# 03 — Spécifications techniques : {project_name}

> {nav_bar}

## 1. Architecture logicielle & composants

{arch_summary}

## 2. Stack technique & versions

{_table("| Composant / Librairie | Version | Rôle | Preuves |", stack_rows, "Aucun composant recensé.")}

## 3. Interfaces, API & contrats d'événements

{_table("| Type | Surface / Route / Topic | Contrat / Format | Sécurité | Preuves |", iface_rows, "Aucune interface recensée.")}

## 4. Modèle de données & persistance

{_table("| Support / Store | Entité / Table / Fichier | Rôle | Rétention / Transaction | Preuves |", data_rows, "Aucun modèle de données recensé.")}

## 5. Exigences non fonctionnelles (sécurité, résilience, observabilité)

- **Sécurité & authentification** : {nfrs.get('security', 'Non spécifié.')}
- **Résilience, timeouts & limites** : {nfrs.get('resilience', 'Non spécifié.')}
- **Observabilité (logs, métriques, probes)** : {nfrs.get('observability', 'Non spécifié.')}
{render_nfr_candidates(spec_data.get("nfr_candidates") or [])}{render_technical_settings(spec_data.get("technical_settings") or [])}
## 6. Build, tests, CI/CD & déploiement

- **Build & outillage** : {build_ci.get('build', 'Non spécifié.')}
- **Pyramide de tests** : {build_ci.get('tests', 'Non spécifié.')}
- **CI/CD & conteneurisation** : {build_ci.get('cicd', 'Non spécifié.')}

## 7. Dettes & risques techniques

{_table("| ID | Sévérité | Constat / Dette | Impact |", risk_rows, "Aucune dette ou risque technique renseigné.")}
"""

    return {name: settle_plurals(text) for name, text in (
        ("01-project-overview.md", doc01), ("02-functional-specifications.md", doc02), ("03-technical-specifications.md", doc03))}


def _build_source_roots(source_path: str | Path) -> tuple[dict[str, Path], list[Any]]:
    """Ouvre les racines lecture seule pour valider les citations `path:line`.

    Même découverte que l'extraction (`scan_roots`) : un dossier de dépôts rangés par domaine
    (`gitlab/<domaine>/<dépôt>`) est cité `<dépôt>/fichier` par l'extraction, alors qu'une validation
    qui ne lisait que le manifeste de workspace cherchait ce chemin sous la racine et rejetait tout.
    """
    stack = ExitStack()
    try:
        _topology, scanned = stack.enter_context(scan_roots(source_path))
    except BaseException:
        stack.close()
        raise
    roots = {prefix: Path(root) for root, prefix, _label in scanned}
    return roots, [stack]


def _resolve_ref_in_roots(rel_path: str, roots: dict[str, Path]) -> tuple[Path, str] | None:
    if "" in roots:
        return roots[""], rel_path
    # Le préfixe le plus long d'abord : deux dépôts homonymes s'appellent `lapi/tapass` et `archive/tapass`.
    for svc in sorted(roots, key=len, reverse=True):
        if rel_path.startswith(svc + "/"):
            return roots[svc], rel_path[len(svc) + 1 :]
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
    require_instructed: bool = False,
) -> dict[str, Any]:
    """Génère (si `spec_data` fourni), valide et trace les 3 documents de spécification.

    `require_instructed=True` refuse un brouillon : les marqueurs « à compléter » hors des zones
    d'ombre deviennent des erreurs. Par défaut ils ne font que passer le dossier en `draft`.
    """
    out = prepare_output_dir(Path(output_dir), create_evidence=False)
    audit_data = _load_audit_summary(audit_results_path)

    rendered_paths: dict[str, str] = {}
    registry_path = out / "spec-registry.json"
    registry_obj = None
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
        prev_reg = load_spec_registry(registry_path) if registry_path.is_file() else None
        registry_obj, _ = build_spec_registry_from_draft(safe_data, previous_registry=prev_reg)
        save_spec_registry(registry_obj, registry_path)
        rendered_paths["registry"] = str(registry_path)
        enriched_data = _enrich_spec_data_from_registry(
            safe_data,
            registry_obj,
            has_previous_registry=(prev_reg is not None),
        )
        rendered = _render_from_spec_data(enriched_data, audit_data)
        for fname, content in rendered.items():
            target = out / fname
            target.write_text(content, encoding="utf-8")
            rendered_paths[fname] = str(target)
    elif registry_path.is_file():
        registry_obj = load_spec_registry(registry_path)
        rendered_paths["registry"] = str(registry_path)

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

    # Contenu : doublons, éléments sans preuve, document vide. Les IDs comptés sont ceux *définis*.
    structural, spec_ids = _structural_errors(docs_text)
    errors.extend(structural)

    # Extraction et vérification des citations `fichier:lignes`
    cited_refs: list[dict[str, Any]] = []
    for fname, text in docs_text.items():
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

    # Registre typé des spécifications (`spec-registry.json`) déjà synchronisé en amont du rendu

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

    # Complétude : un brouillon peut être traçable (valid) sans être instruit.
    draft_markers = {fname: count_draft_markers(text) for fname, text in docs_text.items()}
    draft_markers = {k: v for k, v in draft_markers.items() if v}
    completeness_status = "draft" if draft_markers else "instructed"
    if draft_markers:
        detail = ", ".join(f"{k} : {v}" for k, v in sorted(draft_markers.items()))
        message = (
            f"Brouillon non instruit : {sum(draft_markers.values())} marqueur(s) « à compléter / à détailler » "
            f"hors des zones d'ombre ({detail})."
        )
        if require_instructed:
            errors.append(
                {
                    "code": ErrorCode.VALIDATION_FAILED.value,
                    "message": message,
                    "context": {"draft_markers": draft_markers},
                }
            )
        else:
            warnings.append(message)
    for fname, text in docs_text.items():
        bannered = apply_draft_banner(text, draft_markers.get(fname, 0))
        if bannered != text:
            (out / fname).write_text(bannered, encoding="utf-8")

    coverage = spec_data.get("coverage") if isinstance(spec_data, dict) else None
    cov_warning = coverage_warning(coverage)
    if cov_warning:
        warnings.append(cov_warning)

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
            "completeness_status": completeness_status,
            "draft_markers": draft_markers,
            "coverage": coverage,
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
        "registry_path": rendered_paths.get("registry"),
        "stats": {
            "feat_count": len(spec_ids["FEAT"]),
            "uc_count": len(spec_ids["UC"]),
            "rg_count": len(spec_ids["RG"]),
            "citations_total": len(cited_refs),
            "citations_verified": verified_count,
        },
    }
