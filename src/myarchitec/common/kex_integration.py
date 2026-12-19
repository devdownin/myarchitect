"""Aides d'intégration avancée avec Kex-anHarness : compétence condensée (<= 3 000 car.) et sonde HTTP."""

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
    """Génère la compétence MyArchitec calibrée sous `characters-per-skill: 3000` de Kex-anHarness."""
    procedure = """# Audit d'architecture logicielle (MyArchitec MCP)

## Règles impératives
- Ne jamais modifier le dépôt cible (`/target`) ni écrire hors de `/audit-output`.
- Ne jamais exposer de secret en clair ni marquer `CONFORME` sans preuve vérifiée (`fichier:lignes`).
- Avant tout constat `critical`/`high`, effectuer la passe de contre-vérification avec `analyze_context_signals` (ADR + mécanismes transverses globaux).

## Procédure MCP en 6 étapes
1. **Pré-collecte déterministe :** appeler `bootstrap_audit(source_path="/target", output_dir="/audit-output")` (inventaire + EOL, graphe/cycles Tarjan, `architecture_map`, `scan_heuristics`, AST `tree-sitter`, hotspots de dette + co-change + couverture, `context_signals`).
2. **Approfondissement :** si des rapports CI SARIF existent, appeler `import_sarif` ; si `--profile full` est actif et approuvé, appeler `run_static_analysis` et `run_architecture_rules` (`governed-only`). Lire le code réel autour des indices AST/heuristiques.
3. **Évaluation & preuves :** enregistrer les preuves (`record_audit_evidence`), les constats regroupés (`upsert_finding`) et évaluer chaque exigence (`set_compliance_status`).
4. **Risques & remédiation :** formaliser `upsert_risk` et `upsert_remediation_action` (P0–P3, Quick Wins < 2 j).
5. **QA bloquante :** exécuter `validate_audit_results(rewrite_summary=True)` puis `rewrite_summary=False` jusqu'à `valid == True`.
6. **Livraison :** appeler `generate_audit_report(formats=["docx", "md", "html"])`, puis partager `/reports/audit-dashboard.html` et la fiche `human-review.yml` pour validation humaine.""".strip()

    return {
        "name": "software-architecture-audit",
        "title": "Audit d'architecture logicielle (Java / .NET)",
        "description": (
            "Orchestre un audit d'architecture Java/.NET reproductible via MyArchitec MCP "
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
    """Génère la compétence Software Specification Discovery calibrée <= 3 000 car. pour Kex-anHarness."""
    procedure = """# Software Specification Discovery (MyArchitec MCP)

## Règles impératives
- Lecture seule stricte sur `/target` ; écrire exclusivement dans `/audit-output/specs`.
- Vérité terrain (code/config/tests) > documentation existante. Qualifier `fact` / `deduction` / `hypothesis`.
- Chaque `FEAT-*`, `UC-*`, `RG-*` et contrat cite au moins une preuve `chemin/relatif:debut-fin`.

## Procédure MCP en 5 phases
1. **Topologie :** appeler `discover_topology(source_path="/target")` (5 modes : distant, local, dossier brut, monorepo, multi-microservices).
2. **Collecte :** appeler `extract_spec_surfaces` + `repository_inventory` + `architecture_map` (et les outils lecture seule Repowise si connectés : `get_overview`, `get_execution_flows`, `get_dead_code`).
3. **Analyse :** appliquer les skills `spec-*` recommandés et lire les contrôleurs, services, modèles/migrations, sécurité et tests réels.
4. **Rédaction :** rédiger `01-project-overview.md`, `02-functional-specifications.md`, `03-technical-specifications.md` (ou passer `spec_data`).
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


def probe_kex_integration(
    kex_url: str = "http://127.0.0.1:8081",
    api_key: str = "",
    connection_name: str = "myarchitec",
    timeout_sec: int = 10,
    fetch_fn: Callable[[str, dict[str, str], int], tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """Vérifie via l'API Kex-anHarness que la connexion MCP `myarchitec` est découverte et active."""
    base = kex_url.rstrip("/")
    getter = fetch_fn or _default_http_get
    headers: dict[str, str] = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    errors: list[str] = []
    server_found = False
    initialized = False
    tools_count = 0
    resources_count = 0
    prompts_count = 0
    details: dict[str, Any] = {}

    try:
        status, raw = getter(f"{base}/api/agent/mcp/servers", headers, timeout_sec)
        if status != 200:
            errors.append(f"GET /api/agent/mcp/servers a répondu HTTP {status}.")
        else:
            servers_payload = json.loads(raw)
            entries = (
                servers_payload
                if isinstance(servers_payload, list)
                else servers_payload.get("servers", [])
                if isinstance(servers_payload, dict)
                else []
            )
            for item in entries:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or item.get("connection") or item.get("id") or "")
                if name == connection_name:
                    server_found = True
                    initialized = bool(item.get("initialized", False))
                    details["server"] = item
                    break
            if not server_found:
                errors.append(f"Connexion MCP '{connection_name}' absente de /api/agent/mcp/servers.")
    except (OSError, ValueError, urllib.error.URLError) as exc:
        errors.append(f"Impossible de joindre Kex-anHarness ({base}): {exc}")

    if not errors:
        try:
            p_status, p_raw = getter(
                f"{base}/api/agent/mcp/servers/{connection_name}/preview",
                headers,
                timeout_sec,
            )
            if p_status == 200:
                preview = json.loads(p_raw)
                if isinstance(preview, dict):
                    tools = preview.get("tools") or []
                    resources = preview.get("resources") or []
                    prompts = preview.get("prompts") or []
                    tools_count = len(tools) if isinstance(tools, list) else int(preview.get("toolsCount") or 0)
                    resources_count = (
                        len(resources) if isinstance(resources, list) else int(preview.get("resourcesCount") or 0)
                    )
                    prompts_count = (
                        len(prompts) if isinstance(prompts, list) else int(preview.get("promptsCount") or 0)
                    )
                    details["preview_status"] = preview.get("status")
            else:
                errors.append(f"GET .../preview a répondu HTTP {p_status}.")
        except (OSError, ValueError, urllib.error.URLError) as exc:
            errors.append(f"Erreur preview MCP '{connection_name}': {exc}")

    ok = server_found and initialized and tools_count > 0 and not errors
    return {
        "ok": ok,
        "kex_url": base,
        "connection_name": connection_name,
        "server_found": server_found,
        "initialized": initialized,
        "tools_count": tools_count,
        "resources_count": resources_count,
        "prompts_count": prompts_count,
        "details": details,
        "errors": errors,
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
            "architecture-review-brief",
            "multi-repository-mapping",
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
            raise ValueError(f"Frontmatter YAML invalide pour la compétence MyArchitec `{name}`.")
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
    """Déclenche l'import serveur des compétences MCP MyArchitec dans Kex-anHarness."""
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
            "error": f"Impossible de joindre Kex-anHarness ({base}): {exc}",
        }
