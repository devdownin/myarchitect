"""Aides d'intégration avancée avec Argos Supervisor : compétence condensée (<= 3 000 car.) et sonde HTTP."""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import json
from pathlib import Path
from typing import Any, Literal
import urllib.error
import urllib.parse
import urllib.request

from myarchitec.common.paths import resolve_project_root

KEX_SKILL_MAX_CHARS = 3000


def build_kex_compact_skill() -> dict[str, Any]:
    """Génère la compétence Argos Architect calibrée sous `characters-per-skill: 3000` d'Argos Supervisor."""
    procedure = """# Audit d'architecture logicielle (Argos Architect MCP)

## Règles impératives
- Ne jamais modifier le dépôt cible (`/target`) ni écrire hors de `/audit-output`.
- Ne jamais exposer de secret en clair ni marquer `CONFORME` sans preuve vérifiée (`fichier:lignes`).
- Avant tout constat `critical`/`high`, effectuer la passe de contre-vérification avec `analyze_context_signals` (ADR + mécanismes transverses globaux).

- Trancher reste à un humain : `set_human_review`, `apply_batch_review`, `apply_human_review`, `review_dat_decision` et `decide_architecture_choice` demandent une approbation dans Argos Supervisor. Proposer, ne pas décider.

## Audit déjà fait
Pour une question sur son état, ne rien relancer : `list_audits(reports_dir="/audit-output")`, puis `get_audit_summary` et `get_review_queue(limit=10)`. Citer `score_label`, pas `score_0_100` : sous 60 % de couverture le score est `N/S`.

## Vue rapide
`run_pre_audit(source_path="/target", output_dir="/audit-output")` livre en un appel un rapport de constats candidats. Le dire tel quel.

## Audit complet en 6 étapes
1. **Pré-collecte :** `bootstrap_audit(source_path="/target", output_dir="/audit-output")` (inventaire, EOL, graphe, cycles, heuristiques, AST, hotspots, contexte).
2. **Approfondissement :** `import_sarif` si la CI a des rapports SARIF ; `run_static_analysis` et `run_architecture_rules` seulement en profil `full` et après approbation. Puis comprendre : `get_reading_plan(limit=5)` (`changed_only=true` si le dossier est déjà lu), lire `read_once[]` avec `read_source_slice`, expliquer avec `record_code_notes`, jusqu'à couvrir le plan (`to_cover` va dans `covers`) ; raconter avec `get_story_brief` puis `record_application_story`.
3. **Évaluation :** suivre `get_audit_plan(limit=5)` : relire, chercher ce qui contredit, rendre par `record_examination`. Puis `record_audit_evidence`, `upsert_finding`, puis `set_compliance_status` par exigence.
4. **Risques et plan :** `upsert_risk`, `upsert_remediation_action` (P0–P3).
5. **QA bloquante :** `validate_audit_results(rewrite_summary=True)` puis `rewrite_summary=False` jusqu'à `valid == true`.
6. **Livraison :** `generate_audit_report(formats=["docx", "md", "html"])` et `export_review_sheet` pour la validation humaine.

## Diff & Ontologie polyglotte
- Comparer deux dossiers : `diff_architecture_runs` (lecture seule, schéma Mermaid diff).
- Ontologie multi-dépôts : `align_polyglot_concepts`, puis `get_ontology_arbitration_brief` et `record_ontology_arbitrations` (`proposed` uniquement).""".strip()

    return {
        "name": "software-architecture-audit",
        "title": "Audit d'architecture logicielle (Java / .NET)",
        "description": (
            "Orchestre un audit d'architecture Java/.NET reproductible via Argos Architect MCP "
            "(inventaire, EOL, AST, graphes, SARIF, QA bloquante et livraison DOCX/HTML)."
        ),
        "max_chars": KEX_SKILL_MAX_CHARS,
        "char_count": len(procedure),
        "within_budget": len(procedure) <= KEX_SKILL_MAX_CHARS,
        "preconditions": [
            "Connexion MCP `myarchitec` initialisée et saine (`/health` HTTP 200).",
            "Cible montée en lecture seule dans `/target` (ou chemin/URL Git valide).",
            "Dossier de sortie `/audit-output` accessible en écriture.",
        ],
        "procedure_markdown": procedure,
        "verification_criteria": [
            "`validate_audit_results` retourne `valid == true` sans secret en clair.",
            "Livrables présents dans `/audit-output` (`audit-results.json`, `.docx`, `audit-dashboard.html`, `architecture-overview.md`).",
        ],
    }


def build_kex_spec_skill() -> dict[str, Any]:
    """Génère la compétence Software Specification Discovery calibrée <= 3 000 car. pour Argos Supervisor."""
    procedure = """# Software Specification Discovery (Argos Architect MCP)

## Règles impératives
- Lecture seule stricte sur `/target` ; écrire exclusivement dans `/audit-output/specs`.
- Vérité terrain (code/config/tests) > documentation existante. Qualifier `fact` / `deduction` / `hypothesis`.
- Chaque `FEAT-*`, `UC-*`, `RG-*` et contrat cite au moins une preuve `chemin/relatif:debut-fin`.

## Procédure MCP en 5 phases
1. **Topologie :** appeler `discover_topology(source_path="/target")` (5 modes : distant, local, dossier brut, monorepo, multi-microservices).
2. **Collecte :** appeler `extract_spec_surfaces` + `repository_inventory` + `architecture_map` (et les outils lecture seule Repowise si connectés : `get_overview`, `get_execution_flows`, `get_dead_code`).
3. **Lecture du code :** répéter `get_reading_plan(source_path="/target", output_dir="/audit-output", limit=5)`, lire une fois les passages de `read_once[]` (`read_source_slice`, `search_code`, `find_callers`), puis `record_code_notes` avec un extrait copié mot pour mot. Un flux porte ses étapes, préconditions, erreurs et effets. Un `usecase` réunit dans `covers` les routes d'une même intention (« Inscrire un propriétaire ») ; un `term` définit un mot du métier. S'arrêter quand `coverage` est complet ; dire ce que `budget.left_out` laisse de côté. Raconter ensuite l'application en phrases (`get_story_brief`, `record_application_story`). Puis `bootstrap_spec_workspace` : le brouillon reprend le tout.
4. **Rédaction :** compléter `01-project-overview.md`, `02-functional-specifications.md`, `03-technical-specifications.md` (ou passer `spec_data`).
5. **QA & Livraison :** exécuter `validate_and_render_specs(..., verify_references=True, generate_docx=True)` pour produire le Word `.docx`, `specs-dashboard.html` et `spec-traceability.json`, puis `build_project_dossier` si un audit existe.""".strip()

    return {
        "name": "software-specification-discovery",
        "title": "Découverte de spécifications fonctionnelles & techniques",
        "description": (
            "Découvre la topologie (5 modes) et génère les spécifications `01`/`02`/`03`, "
            "le dossier Word `.docx`, `specs-dashboard.html` et la traçabilité QA vérifiée."
        ),
        "max_chars": KEX_SKILL_MAX_CHARS,
        "char_count": len(procedure),
        "within_budget": len(procedure) <= KEX_SKILL_MAX_CHARS,
        "preconditions": [
            "Connexion MCP `myarchitec` initialisée et saine (`/health` HTTP 200).",
            "Cible montée en lecture seule dans `/target` (dépôt, dossier brut, monorepo ou workspace).",
            "Dossier `/audit-output/specs` accessible en écriture.",
        ],
        "procedure_markdown": procedure,
        "verification_criteria": [
            "`validate_and_render_specs` retourne `valid == true` avec 100 % des citations vérifiées.",
            "Livrables présents : `01-project-overview.md`, `02-functional-specifications.md`, `03-technical-specifications.md`, `.docx`, `specs-dashboard.html` et `spec-traceability.json`.",
        ],
    }


def _default_http_get(url: str, headers: dict[str, str], timeout_sec: int) -> tuple[int, str]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            return int(resp.status), resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return int(exc.code), body


# Outils que le modèle ne doit pas pouvoir appeler seul dans Argos Supervisor : ils tranchent à la place d'un humain
# ou exécutent du code. Argos Supervisor les retire de la liste du modèle quand ils sont `governed-only`.
KEX_DECISION_TOOLS = (
    "set_human_review",
    "apply_batch_review",
    "apply_human_review",
    "review_dat_decision",
    "decide_architecture_choice",
    "manage_dat_mapping",
)
KEX_EXEC_TOOLS = ("run_static_analysis", "run_architecture_rules")
KEX_ARCHDIFF_ONTO_TOOLS = (
    "diff_architecture_runs",
    "align_polyglot_concepts",
    "get_ontology_arbitration_brief",
    "record_ontology_arbitrations",
)


def _items(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _token_budget(raw: Any) -> dict[str, int] | None:
    """Jetons du jour et plafonds, tels qu'Argos Supervisor les mesure ; ``None`` si la réponse n'a pas la forme attendue."""
    try:
        return {"used_today": int(raw["tenantToday"]["tokens"]), "daily_limit": int(raw["limits"]["tenantDailyTokens"]), "exchange_limit": int(raw["limits"]["taskTokens"])}
    except (KeyError, TypeError, ValueError):
        return None


def probe_kex_integration(
    kex_url: str = "http://127.0.0.1:8081",
    api_key: str = "",
    connection_name: str = "myarchitec",
    timeout_sec: int = 10,
    fetch_fn: Callable[[str, dict[str, str], int], tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """Diagnostique le raccordement dans Argos Supervisor : connexion, outils, gouvernance et compétences.

    `errors` empêche l'intégration de marcher ; `warnings` dit ce qui marche mal ou sans garde-fou ;
    `next_steps` donne les gestes à faire, dans l'ordre.
    """
    base = kex_url.rstrip("/")
    getter = fetch_fn or _default_http_get
    headers: dict[str, str] = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    connection_path = f"/api/agent/mcp/servers/{urllib.parse.quote(connection_name, safe='')}"

    errors: list[str] = []
    warnings: list[str] = []
    next_steps: list[str] = []

    def fetch(path: str) -> Any:
        status, raw = getter(f"{base}{path}", headers, timeout_sec)
        if status in (401, 403):
            raise PermissionError(f"GET {path} a répondu HTTP {status} : clé API Argos Supervisor absente, fausse ou sans droit.")
        if status != 200:
            raise ValueError(f"GET {path} a répondu HTTP {status}.")
        return json.loads(raw)

    def optional(path: str) -> Any:
        """Une lecture secondaire : son échec laisse la valeur inconnue, jamais zéro."""
        try:
            return fetch(path)
        except (OSError, ValueError):
            return None

    server: dict[str, Any] | None = None
    try:
        payload = fetch("/api/agent/mcp/servers")
        entries = _items(payload.get("servers") if isinstance(payload, dict) else payload)
        server = next(
            (e for e in entries if str(e.get("connection") or e.get("name") or e.get("id") or "") == connection_name),
            None,
        )
        if server is None:
            errors.append(f"Connexion MCP '{connection_name}' absente de /api/agent/mcp/servers.")
            next_steps.append("Déclarer la connexion : docker-compose.kex-anharness.yml, ou Intégrations > Ajouter dans Argos Supervisor.")
    except PermissionError as exc:
        errors.append(str(exc))
        next_steps.append("Passer la clé d'Argos Supervisor : --api-key ou KEX_AGENT_API_KEY.")
    except ValueError as exc:
        errors.append(str(exc))
    except OSError as exc:
        errors.append(f"Impossible de joindre Argos Supervisor ({base}): {exc}")
        next_steps.append("Démarrer la pile : docker compose -f docker-compose.kex-anharness.yml up.")

    initialized = bool(server and server.get("initialized"))
    tools: list[dict[str, Any]] = []
    reported = 0
    resources_count: int | None = None
    prompts_count: int | None = None
    if server is not None:
        # /servers porte les outils. /preview ne connaît que les connexions ajoutées depuis la console
        # et répond 404 pour une connexion déclarée : il ne sert qu'en repli.
        tools = _items(server.get("tools"))
        if not tools and initialized:
            preview = optional(f"{connection_path}/preview")
            if isinstance(preview, dict):
                tools = _items(preview.get("tools"))
                resources_count = len(_items(preview.get("resources")))
                prompts_count = len(_items(preview.get("prompts")))
        reported = int(server.get("reportedToolCount") or 0) or len(tools)
        if resources_count is None and initialized:
            resources = optional(f"{connection_path}/resources")
            resources_count = len(_items(resources)) if isinstance(resources, list) else None
        if not initialized:
            errors.append(f"La connexion '{connection_name}' est déclarée mais Argos Architect ne répond pas à Argos Supervisor.")
            next_steps.append("Vérifier qu'Argos Architect tourne (/health) et que MYARCHITEC_MCP_AUTH_TOKEN est le même des deux côtés.")
        elif not tools:
            errors.append(f"La connexion '{connection_name}' est ouverte mais n'offre aucun outil.")

    names = {str(tool.get("name") or "").rsplit("__", 1)[-1] for tool in tools}
    exposed = [name for name in (*KEX_DECISION_TOOLS, *KEX_EXEC_TOOLS) if name in names]
    if exposed:
        warnings.append("Le modèle peut appeler sans approbation : " + ", ".join(exposed) + ".")
        next_steps.append(
            "Mettre ces outils en governed-only : compose/kex-myarchitec.yml à jour, "
            "KEX_GOVERN_MYARCHITEC_REVIEW=true et KEX_GOVERN_MYARCHITEC_EXEC=true."
        )
    archdiff_onto_present = sorted(t for t in KEX_ARCHDIFF_ONTO_TOOLS if t in names)
    missing_archdiff_onto = [t for t in KEX_ARCHDIFF_ONTO_TOOLS if t not in names]
    if "system_landscape" in names and missing_archdiff_onto:
        warnings.append(
            "Outils ARCH-DIFF / ONTO-4 absents de la connexion MCP : " + ", ".join(missing_archdiff_onto) + "."
        )
        next_steps.append(
            "Mettre à jour l'image myarchitec-mcp et vérifier MYARCHITEC_TOOLSETS (essential ou all)."
        )

    published = {entry["frontmatter"]["name"] for entry in build_kex_skills_catalog()[0]}

    def published_in(rows: Any) -> set[str]:
        titles = (str(row.get("title") or "").split(" ", 1)[0] for row in _items(rows))
        return {title for title in titles if title in published}

    approved_rows = optional("/api/agent/skills/available") if server is not None else None
    pending_rows = optional("/api/agent/skills/review-queue") if server is not None else None
    approved = published_in(approved_rows) if isinstance(approved_rows, list) else None
    pending = published_in(pending_rows) - (approved or set()) if isinstance(pending_rows, list) else None
    if approved is not None and "software-architecture-audit" not in approved:
        warnings.append("L'encart « Audit d'architecture » de /app est masqué : la compétence d'audit n'est pas approuvée.")
        next_steps.append(
            f"Approuver les compétences dans Argos Supervisor ({base}/ > Compétences)."
            if pending
            else "Proposer les compétences à Argos Supervisor (--import-skills), puis les approuver."
        )

    token_budget = _token_budget(optional("/api/agent/budgets")) if server is not None else None
    if token_budget and not token_budget["daily_limit"]:
        warnings.append("Aucun plafond de jetons par jour : une boucle ou un gros dépôt peut dépenser sans limite.")
        next_steps.append("Fixer KEX_DAILY_TOKEN_LIMIT (Docker Compose d'Argos Architect) ou kex.agent.token-budget.tenant-daily-limit.")

    return {
        "ok": initialized and bool(tools) and not errors,
        "kex_url": base,
        "connection_name": connection_name,
        "server_found": server is not None,
        "initialized": initialized,
        "server_version": server.get("version") if server else None,
        "tools_count": len(tools),
        "tools_reported": reported,
        "tools_withheld": max(0, reported - len(tools)),
        "ungoverned_tools": exposed,
        "archdiff_onto_tools_present": archdiff_onto_present,
        "missing_archdiff_onto_tools": missing_archdiff_onto,
        "resources_count": resources_count,
        "prompts_count": prompts_count,
        "skills_published": len(published),
        "skills_approved": sorted(approved) if approved is not None else None,
        "skills_pending": sorted(pending) if pending is not None else None,
        "token_budget": token_budget,
        "errors": errors,
        "warnings": warnings,
        "next_steps": next_steps,
    }


def export_compact_skill_file(
    output_path: str | Path,
    kind: Literal["audit", "specs"] = "audit",
) -> dict[str, Any]:
    """Écrit la compétence condensée (`audit` ou `specs`) sur disque."""
    skill = build_kex_spec_skill() if kind == "specs" else build_kex_compact_skill()
    dest = Path(output_path).expanduser().resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.suffix.lower() == ".json":
        dest.write_text(json.dumps(skill, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    else:
        dest.write_text(skill["procedure_markdown"] + "\n", encoding="utf-8")
    return {"exported_path": str(dest), "kind": kind, "char_count": skill["char_count"], "within_budget": skill["within_budget"]}


def _parse_flat_frontmatter(markdown: str) -> dict[str, str]:
    """Parse un frontmatter YAML plat (`clé: valeur`) aligné sur `McpSkillImporter.frontmatter`."""
    lines = markdown.splitlines()
    if len(lines) < 2 or lines[0].strip() != "---":
        return {}
    values: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return values
        if ":" in line and not line.startswith(" "):
            key, raw_val = line.split(":", 1)
            val = raw_val.strip()
            if len(val) >= 2 and (
                (val.startswith('"') and val.endswith('"'))
                or (val.startswith("'") and val.endswith("'"))
            ):
                val = val[1:-1]
            values[key.strip()] = val
    return {}


def _render_kex_skill_markdown(name: str, description: str, body: str) -> str:
    """Formate un `SKILL.md` LF avec frontmatter plat compatible `McpSkillImporter`."""
    clean_desc = " ".join(description.split())
    return f"---\nname: {name}\ndescription: {clean_desc}\n---\n\n{body.strip()}\n"


def build_kex_skills_catalog(
    repo_root: Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Construit le catalogue `kex://skills` et le dictionnaire des `SKILL.md` associés."""
    root = repo_root or resolve_project_root(__file__, 3)
    audit_compact = build_kex_compact_skill()
    spec_compact = build_kex_spec_skill()

    raw_skills: list[tuple[str, str]] = [
        (
            audit_compact["name"],
            _render_kex_skill_markdown(
                audit_compact["name"],
                audit_compact["description"],
                audit_compact["procedure_markdown"],
            ),
        ),
        (
            spec_compact["name"],
            _render_kex_skill_markdown(
                spec_compact["name"],
                spec_compact["description"],
                spec_compact["procedure_markdown"],
            ),
        ),
    ]

    skills_dir = root / "skills"
    if skills_dir.is_dir():
        extra_skill_names = (
            "architecture-diff-and-impact",
            "cross-deliverable-validation",
            "adr-lifecycle",
            "architecture-decision-session",
            "architecture-review-brief",
            "multi-repository-mapping",
            "project-dossiers",
        )
        skill_dirs = list(sorted(skills_dir.glob("spec-*"))) + [
            skills_dir / name for name in extra_skill_names if (skills_dir / name).is_dir()
        ]
        for skill_dir in skill_dirs:
            skill_md = skill_dir / "SKILL.md"
            if skill_md.is_file():
                normalized = skill_md.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
                raw_skills.append((skill_dir.name, normalized))

    entries: list[dict[str, Any]] = []
    contents: dict[str, str] = {}
    for name, markdown in raw_skills:
        frontmatter = _parse_flat_frontmatter(markdown)
        if frontmatter.get("name") != name or not frontmatter.get("description"):
            raise ValueError(f"Frontmatter YAML invalide pour la compétence Argos Architect `{name}`.")
        raw_bytes = markdown.encode("utf-8")
        digest = f"sha256:{hashlib.sha256(raw_bytes).hexdigest()}"
        uri = f"skill://{name}/SKILL.md"
        entries.append(
            {
                "uri": uri,
                "frontmatter": frontmatter,
                "resources": [
                    {
                        "uri": uri,
                        "digest": digest,
                        "size": len(raw_bytes),
                    }
                ],
            }
        )
        contents[name] = markdown

    return entries, contents


def _default_http_post(url: str, headers: dict[str, str], timeout_sec: int) -> tuple[int, str]:
    req = urllib.request.Request(url, data=b"", headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            return int(resp.status), resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return int(exc.code), body


def import_kex_skills(
    kex_url: str = "http://127.0.0.1:8081",
    api_key: str = "",
    connection_name: str = "myarchitec",
    names: list[str] | None = None,
    timeout_sec: int = 15,
    post_fn: Callable[[str, dict[str, str], int], tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """Déclenche l'import serveur des compétences MCP Argos Architect dans Argos Supervisor."""
    base = kex_url.rstrip("/")
    poster = post_fn or _default_http_post
    headers: dict[str, str] = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    url = f"{base}/api/agent/skills/import/{urllib.parse.quote(connection_name, safe='')}"
    if names:
        url += "?" + urllib.parse.urlencode([("name", name) for name in names])

    try:
        status, raw = poster(url, headers, timeout_sec)
        parsed: dict[str, Any] = {}
        try:
            loaded = json.loads(raw) if raw else {}
            if isinstance(loaded, dict):
                parsed = loaded
        except ValueError:
            parsed = {}

        if status != 200:
            detail = str(parsed.get("detail") or parsed.get("message") or raw or f"HTTP {status}").strip()
            return {
                "ok": False,
                "status_code": status,
                "connection_name": connection_name,
                "outcomes": [],
                "proposed_count": 0,
                "error": f"POST /api/agent/skills/import/{connection_name} a répondu HTTP {status}: {detail}",
            }

        outcomes = parsed.get("outcomes") if isinstance(parsed.get("outcomes"), list) else []
        proposed_count = sum(
            1 for item in outcomes if isinstance(item, dict) and item.get("status") == "PROPOSED"
        )
        return {
            "ok": True,
            "status_code": status,
            "connection_name": str(parsed.get("connection") or connection_name),
            "outcomes": outcomes,
            "proposed_count": proposed_count,
            "error": None,
        }
    except (OSError, ValueError, urllib.error.URLError) as exc:
        return {
            "ok": False,
            "status_code": 0,
            "connection_name": connection_name,
            "outcomes": [],
            "proposed_count": 0,
            "error": f"Impossible de joindre Argos Supervisor ({base}): {exc}",
        }
