"""Resources et Prompts MCP natifs exposés par `myarchitec-mcp` et `myarchitec-report-mcp`."""

from __future__ import annotations

import json
import os
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from myarchitec.common.kex_integration import build_kex_skills_catalog
from myarchitec.common.paths import resolve_project_root
from myarchitec.common.redaction import redact_text
from myarchitec.report_mcp.requirements import list_requirement_packs, load_requirements_catalog


def _reports_root(server: MCPServer | None = None) -> Path:
    served = getattr(server, "_served_reports_root", None) if server is not None else None
    if served is not None:
        return Path(served).expanduser().resolve()
    raw = os.environ.get("MYARCHITEC_REPORTS_DIR") or "./audit-output"
    return Path(raw).expanduser().resolve()


def _iter_safe_json_files(root: Path, filename: str, max_depth: int = 3) -> list[Path]:
    if not root.is_dir():
        return []
    out: list[Path] = []
    root_res = root.resolve()
    for cand in sorted(root_res.rglob(filename)):
        try:
            parts = cand.resolve().relative_to(root_res).parts
        except ValueError:
            continue
        if len(parts) - 1 > max_depth or "work" in parts:
            continue
        out.append(cand)
    return out


def _repo_root() -> Path:
    return resolve_project_root(__file__, 3)


def _read_asset(rel_path: str) -> str:
    target = _repo_root() / rel_path
    return target.read_text(encoding="utf-8")


def register_resources_and_prompts(server: MCPServer) -> None:
    """Enregistre les Resources et Prompts MCP guidés sur `server`."""

    @server.resource(
        "myarchitec://skill/software-architecture-audit",
        name="software_architecture_audit_skill",
        title="Skill Software Architecture Audit",
        description="Instructions complètes d'orchestration MCP et invariants de preuve/sécurité.",
        mime_type="text/markdown",
    )
    def skill_resource() -> str:
        return _read_asset("skills/software-architecture-audit/SKILL.md")

    @server.resource(
        "myarchitec://referential/standard",
        name="referentiel_standard",
        title="Référentiel standard d'architecture (STD-001 à STD-035)",
        description="Catalogue par défaut des 35 exigences d'architecture (incluant VAP/DAT, RGPD, batch/legacy et obsolescence).",
        mime_type="text/markdown",
    )
    def referential_resource() -> str:
        return _read_asset("skills/software-architecture-audit/referentiel-standard.md")

    @server.resource(
        "myarchitec://referential/packs",
        name="referential_packs",
        title="Packs YAML modulaires du référentiel d'architecture (60 exigences)",
        description="Catalogue JSON des 10 packs YAML disponibles (`core`, `enterprise-vap`, `ai-mcp`, `supply-chain-nis2`, `frontend-rgaa`, `finops-greenit`, `multitenant-sovereignty`, `release-ops`, `banking-dora`, `healthcare-hds`) avec tags et portes CAT.",
        mime_type="application/json",
    )
    def referential_packs_resource() -> str:
        return json.dumps({"packs": list_requirement_packs()}, indent=2, ensure_ascii=False)

    @server.resource(
        "myarchitec://heuristics/detection",
        name="heuristiques_detection",
        title="Heuristiques de détection par stack et axes transverses",
        description="Patterns de détection par stack et axe (Java/Spring Boot, Kafka, .NET, Conteneurs/K8s, VAP/DAT, RGPD, Batch/Legacy, Obsolescence).",
        mime_type="text/markdown",
    )
    def heuristics_resource() -> str:
        return _read_asset("skills/software-architecture-audit/heuristiques-detection.md")

    @server.resource(
        "myarchitec://schemas/audit-results",
        name="audit_results_schema",
        title="JSON Schema audit-results v1.2",
        description="Schéma canonique v1.2 pour la validation des résultats d'audit.",
        mime_type="application/json",
    )
    def schema_resource() -> str:
        return _read_asset("schemas/audit-results.schema.json")

    @server.resource(
        "myarchitec://schemas/dat-knowledge",
        name="dat_knowledge_schema",
        title="JSON Schema dat-knowledge v1.0 (Auto-DAT AKM)",
        description="Schéma JSON canonique du modèle Architecture Knowledge Model (`dat-knowledge.json`).",
        mime_type="application/json",
    )
    def dat_schema_resource() -> str:
        return _read_asset("schemas/dat-knowledge.schema.json")

    @server.resource(
        "myarchitec://schemas/supervision-manifest",
        name="supervision_manifest_schema",
        title="JSON Schema supervision-manifest v1.0 (ARGOS)",
        description="Schéma JSON du manifeste de supervision exporté vers Argos Supervisor / ARGOS.",
        mime_type="application/json",
    )
    def supervision_schema_resource() -> str:
        return _read_asset("schemas/supervision-manifest.schema.json")

    @server.resource(
        "myarchitec://schemas/myarchitec-graph",
        name="myarchitec_graph_schema",
        title="JSON Schema myarchitec-graph v2.0 (AKM v2)",
        description="Schéma JSON canonique du Graphe de Connaissances Unifié (`myarchitec-graph.json`).",
        mime_type="application/json",
    )
    def graph_schema_resource() -> str:
        return _read_asset("schemas/myarchitec-graph.schema.json")

    @server.resource(
        "myarchitec://schemas/spec-registry",
        name="spec_registry_schema",
        title="JSON Schema spec-registry v1.0",
        description="Schéma JSON du registre typé des spécifications et règles métier (`spec-registry.json`).",
        mime_type="application/json",
    )
    def spec_registry_schema_resource() -> str:
        return _read_asset("schemas/spec-registry.schema.json")

    @server.resource(
        "myarchitec://templates/dat-arc42",
        name="dat_arc42_template",
        title="Template Handlebars arc42 v1 (Argos Architect Auto-DAT)",
        description="Template versionné arc42 13 sections utilisé par `generate_dat`.",
        mime_type="text/markdown",
    )
    def dat_template_resource() -> str:
        return _read_asset("templates/dat-arc42.v1.md.hbs")

    @server.resource(
        "myarchitec://skill/software-specification-discovery",
        name="software_specification_discovery_skill",
        title="Skill Software Specification Discovery",
        description=(
            "Skill maître multi-topologies pour la découverte et génération standardisée "
            "des spécifications projet, fonctionnelles et techniques (01/02/03)."
        ),
        mime_type="text/markdown",
    )
    def spec_discovery_skill_resource() -> str:
        return _read_asset("skills/software-specification-discovery/SKILL.md")

    @server.resource(
        "kex://skills",
        name="kex_skills_catalogue",
        title="Catalogue Agent Skills Argos Architect (Argos Supervisor)",
        description=(
            "Manifeste JSON des 14 compétences Argos Architect (URI, frontmatter YAML, SHA-256 et taille UTF-8) "
            "pour import natif dans Argos Supervisor."
        ),
        mime_type="application/json",
    )
    def kex_skills_catalogue_resource() -> str:
        entries, _ = build_kex_skills_catalog(_repo_root())
        return json.dumps(entries, indent=2, ensure_ascii=False)

    @server.resource(
        "skill://{name}/SKILL.md",
        name="kex_skill_markdown",
        title="Contenu SKILL.md d'une compétence Argos Architect",
        description="Retourne le texte UTF-8 exact d'une compétence référencée dans kex://skills.",
        mime_type="text/markdown",
    )
    def kex_skill_markdown_resource(name: str) -> str:
        _, contents = build_kex_skills_catalog(_repo_root())
        if name not in contents:
            raise ValueError(f"Compétence Argos Architect introuvable : {name}")
        return contents[name]

    @server.resource(
        "myarchitec://audits/{audit_id}",
        name="audit_dossier_by_id",
        title="Dossier d'audit par identifiant ou slug",
        description="Lit un fichier `audit-results.json` correspondant à `audit_id` (ou slug) dans `--serve-reports` ou `MYARCHITEC_REPORTS_DIR`.",
        mime_type="application/json",
    )
    def audit_by_id_resource(audit_id: str) -> str:
        root = _reports_root(server)
        for cand in _iter_safe_json_files(root, "audit-results.json"):
            try:
                raw = json.loads(cand.read_text(encoding="utf-8"))
            except Exception:
                continue
            if (
                raw.get("audit_id") == audit_id
                or (raw.get("metadata") or {}).get("project_slug") == audit_id
                or cand.parent.name == audit_id
            ):
                return redact_text(json.dumps(raw, indent=2, ensure_ascii=False)).text
        raise ValueError(f"Audit introuvable pour identifiant '{audit_id}' dans '{root}'.")

    @server.resource(
        "myarchitec://dossiers/{dossier_id}/graph",
        name="dossier_graph_by_id",
        title="Graphe de connaissances AKM v2 d'un dossier",
        description="Lit `myarchitec-graph.json` correspondant à `dossier_id` dans `--serve-reports` ou `MYARCHITEC_REPORTS_DIR`.",
        mime_type="application/json",
    )
    def dossier_graph_resource(dossier_id: str) -> str:
        root = _reports_root(server)
        for cand in _iter_safe_json_files(root, "myarchitec-graph.json"):
            try:
                raw = json.loads(cand.read_text(encoding="utf-8"))
            except Exception:
                continue
            if (
                raw.get("graph_id") == dossier_id
                or raw.get("project_slug") == dossier_id
                or cand.parent.name == dossier_id
            ):
                return redact_text(json.dumps(raw, indent=2, ensure_ascii=False)).text
        raise ValueError(f"Graphe AKM v2 introuvable pour '{dossier_id}' dans '{root}'.")

    @server.resource(
        "myarchitec://dossiers/{dossier_id}/spec-registry",
        name="dossier_spec_registry_by_id",
        title="Registre typé des spécifications (`spec-registry.json`) d'un dossier",
        description="Lit `spec-registry.json` correspondant à `dossier_id` dans `--serve-reports` ou `MYARCHITEC_REPORTS_DIR`.",
        mime_type="application/json",
    )
    def dossier_spec_registry_resource(dossier_id: str) -> str:
        root = _reports_root(server)
        for cand in _iter_safe_json_files(root, "spec-registry.json"):
            try:
                raw = json.loads(cand.read_text(encoding="utf-8"))
            except Exception:
                continue
            parent_dir = cand.parent.parent if cand.parent.name == "specs" else cand.parent
            if (
                raw.get("project_slug") == dossier_id
                or cand.parent.name == dossier_id
                or parent_dir.name == dossier_id
            ):
                return redact_text(json.dumps(raw, indent=2, ensure_ascii=False)).text
        raise ValueError(f"Registre spec-registry.json introuvable pour '{dossier_id}' dans '{root}'.")

    @server.resource(
        "myarchitec://standards/{version}",
        name="standard_referential_by_version",
        title="Référentiel d'exigences par version ou pack",
        description="Retourne le catalogue d'exigences pour `standard`, `all`, ou un nom de pack YAML.",
        mime_type="application/json",
    )
    def standard_by_version_resource(version: str) -> str:
        v = version.strip().lower()
        profiles = ["all"] if v == "all" else (None if v in ("standard", "default", "1.2") else [v])
        cat = load_requirements_catalog(profiles=profiles)
        return json.dumps(cat, indent=2, ensure_ascii=False)

    @server.prompt(
        name="audit-readonly",
        title="Audit d'architecture complet (lecture seule)",
        description="Lance un audit d'architecture en lecture seule sans exécution de code ou de build.",
    )
    def prompt_audit_readonly(
        source_path: str,
        output_dir: str = "./audit-output",
        ref: str = "",
    ) -> str:
        ref_clause = f" sur la référence `{ref}`" if ref else ""
        return (
            f"Réalise un audit d'architecture complet en lecture seule sur `{source_path}`{ref_clause} "
            f"avec livraison dans `{output_dir}`.\n\n"
            "Procédure :\n"
            "1. Lis la ressource `myarchitec://skill/software-architecture-audit` pour appliquer tous les invariants.\n"
            f"2. Appelle `bootstrap_audit(source_path={source_path!r}, output_dir={output_dir!r}, "
            f"ref={ref or None!r}, run_tools=False)`.\n"
            "3. Inspecte les indices retournés et lis le code autour de chaque indice.\n"
            "4. Enregistre les preuves via `record_audit_evidence`, qualifie les constats avec `upsert_finding` "
            "et évalue chaque exigence via `set_compliance_status`.\n"
            "5. Ajoute risques (`upsert_risk`) et plan P0–P3 (`upsert_remediation_action`).\n"
            "6. Exécute `validate_audit_results` (bloquant) puis `export_review_sheet` et `generate_audit_report`."
        )

    @server.prompt(
        name="audit-full",
        title="Audit d'architecture avec outils externes isolés",
        description="Lance un audit complet incluant gitleaks, semgrep, trivy et règles ArchUnit/NetArchTest.",
    )
    def prompt_audit_full(
        source_path: str,
        output_dir: str = "./audit-output",
        ref: str = "",
        allow_build: bool = False,
    ) -> str:
        ref_clause = f" sur la référence `{ref}`" if ref else ""
        return (
            f"Réalise un audit d'architecture approfondi sur `{source_path}`{ref_clause} "
            f"avec exécution isolée des outils externes (`run_tools=True`, `allow_build={allow_build}`) "
            f"et livraison dans `{output_dir}`.\n\n"
            "Procédure :\n"
            "1. Lis `myarchitec://skill/software-architecture-audit`.\n"
            f"2. Appelle `bootstrap_audit(source_path={source_path!r}, output_dir={output_dir!r}, "
            f"ref={ref or None!r}, run_tools=True, allow_build={allow_build})`.\n"
            "Suis ensuite `get_reading_plan` et enregistre ce que tu comprends par `record_code_notes`, puis raconte l'application (`get_story_brief`, `record_application_story`).\nInstruis les constats et les exigences avec `get_audit_plan` et `record_examination`, en cherchant toujours ce qui les contredit.\n"
            "3. Vérifie le contexte de chaque alerte brute avant d'émettre un constat (`upsert_finding`).\n"
            "4. Évalue toutes les exigences (`set_compliance_status`), formalise risques/remédiation, "
            "valide avec `validate_audit_results`, exporte `human-review.yml` (`export_review_sheet`) "
            "et génère le dossier complet (`generate_audit_report`)."
        )

    @server.prompt(
        name="audit-compare",
        title="Comparaison de deux audits d'architecture",
        description="Compare un audit baseline et un audit courant et synthétise l'évolution.",
    )
    def prompt_audit_compare(
        baseline_results_path: str,
        current_results_path: str,
    ) -> str:
        return (
            f"Compare l'audit de référence `{baseline_results_path}` avec l'audit courant "
            f"`{current_results_path}`.\n"
            f"Appelle `compare_audits(baseline_results_path={baseline_results_path!r}, "
            f"current_results_path={current_results_path!r})` puis présente :\n"
            "- les avertissements de comparabilité éventuels ;\n"
            "- l'évolution du score de maturité et du taux de non-vérifiable ;\n"
            "- les exigences améliorées/régressées et les constats résolus/nouveaux/persistants."
        )

    @server.prompt(
        name="spec-discovery",
        title="Découverte des spécifications fonctionnelles et techniques",
        description="Orchestre Software Specification Discovery sur tout type de source (repo, dossier, monorepo, microservices).",
    )
    def prompt_spec_discovery(
        source_path: str,
        output_dir: str = "./audit-output/specs",
        ref: str = "",
        audit_results_path: str = "",
    ) -> str:
        ref_clause = f" sur `{ref}`" if ref else ""
        audit_clause = (
            f" Enrichis la section technique avec `{audit_results_path}`."
            if audit_results_path
            else ""
        )
        return (
            f"Exécute Software Specification Discovery sur `{source_path}`{ref_clause} "
            f"avec génération dans `{output_dir}`.{audit_clause}\n\n"
            "Procédure :\n"
            "1. Lis `myarchitec://skill/software-specification-discovery`.\n"
            f"2. Appelle `discover_topology(source_path={source_path!r}, ref={ref or None!r})` "
            "pour classifier le projet et obtenir les skills spécialisés recommandés.\n"
            f"3. Appelle `extract_spec_surfaces(source_path={source_path!r}, ref={ref or None!r})` "
            "pour extraire endpoints, modèles de données, messaging, jobs, sécurité, config et règles métier.\n"
            "Puis suis `get_reading_plan` sur la racine des livrables : lis chaque passage et enregistre ce qu'il fait par `record_code_notes`, avant `bootstrap_spec_workspace`.\n"
            "4. Rédige les 3 livrables standardisés (`01-project-overview.md`, "
            "`02-functional-specifications.md`, `03-technical-specifications.md`).\n"
            f"5. Appelle `validate_and_render_specs(output_dir={output_dir!r}, source_path={source_path!r}, "
            f"audit_results_path={audit_results_path or None!r}, verify_references=True)`."
        )

    @server.prompt(
        name="dat-generate",
        title="Génération d'un DAT arc42 qualifié (Auto-DAT)",
        description="Orchestre la génération d'un DAT arc42 avec qualification des faits, C4 validé et réconciliation déploiement.",
    )
    def prompt_dat_generate(
        source_path: str,
        output_dir: str = "./audit-output/dat",
        mapping_file: str = "",
        strict_mode: bool = False,
    ) -> str:
        return (
            f"Génère un Dossier d'Architecture Technique (DAT arc42) qualifié pour `{source_path}` "
            f"dans `{output_dir}`.\n\n"
            "Règles impératives :\n"
            "1. Lis `myarchitec://schemas/dat-knowledge` pour les qualifications (`DECLARED`, `OBSERVED`, `INFERRED`, `UNKNOWN`, `STALE`, `CONFLICT`).\n"
            "2. Ne transforme jamais une déduction IA en fait `DECLARED` ou `OBSERVED` sans preuve.\n"
            f"Avant de générer, suis `get_reading_plan(source_path={source_path!r}, output_dir=...)` sur la racine des livrables et enregistre tes lectures par `record_code_notes`.\n"
            f"3. Appelle `generate_dat(source_path={source_path!r}, output_dir={output_dir!r}, "
            f"mapping_file={mapping_file or None!r}, strict_mode={strict_mode})`.\n"
            "4. Synthétise l'état de complétude (`COMPLETE` / `PARTIAL` / `NEEDS_REVIEW`), les divergences détectées "
            "et les validations humaines attendues (mapping Octopus, ADR proposées)."
        )

    @server.prompt(
        name="dat-review-divergences",
        title="Instruction des divergences et ADR proposées d'un DAT",
        description="Guide la revue humaine interactive des conflits Git/Déploiement, sources périmées et ADR proposées.",
    )
    def prompt_dat_review_divergences(dat_knowledge_path: str) -> str:
        return (
            f"Conduis la revue humaine de l'instantané DAT `{dat_knowledge_path}`.\n\n"
            "Procédure :\n"
            "1. Lis les divergences (`CONFLICT`, `STALE`, `unvalidated_mapping`) et les ADR proposées (`adrs_proposed`).\n"
            "2. Pour chaque élément, présente le fait déclaré vs observé et demande confirmation à l'utilisateur.\n"
            "3. Applique chaque décision validée via `review_dat_decision(...)` ou `manage_dat_mapping(...)`."
        )

    @server.prompt(
        name="kafka-and-argos-review",
        title="Revue transverse Kafka & manifeste de supervision ARGOS",
        description="Enchaîne kafka_flow_graph / kafka_landscape, extract_nfr_specs et export_supervision_manifest.",
    )
    def prompt_kafka_and_argos_review(
        source_path: str,
        output_dir: str = "./audit-output",
    ) -> str:
        return (
            f"Analyse les flux Kafka et le contrat de supervision ARGOS sur `{source_path}` "
            f"(livrables dans `{output_dir}`).\n\n"
            "Procédure :\n"
            f"1. Appelle `kafka_landscape(sources=[{source_path!r}], output_dir={output_dir!r}, summary_only=True)` "
            "(ou `kafka_flow_graph` pour un dépôt unique).\n"
            f"2. Appelle `extract_nfr_specs(source_path={source_path!r})` puis `propose_nfr_candidates(source_path={source_path!r})`.\n"
            f"3. Appelle `export_supervision_manifest(source_path={source_path!r}, output_dir={output_dir!r})` "
            "et liste les topics observés non déclarés ainsi que les ENF manquantes."
        )

    @server.prompt(
        name="kafka-crosscheck-audit",
        title="Croisement code × cluster Kafka versé à l'audit",
        description="Enchaîne kafka_topology_crosscheck (Argos Supervisor), import_kafka_crosscheck et la fiche de revue humaine.",
    )
    def prompt_kafka_crosscheck_audit(
        source_path: str,
        output_dir: str = "./audit-output",
    ) -> str:
        return (
            f"Croise les flux Kafka du code de `{source_path}` avec le cluster observé et verse les écarts à "
            f"l'audit de `{output_dir}`.\n\n"
            "Procédure :\n"
            f"1. Si `{output_dir}/audit-results.json` n'existe pas, appelle `bootstrap_audit(source_path="
            f"{source_path!r}, output_dir={output_dir!r}, run_tools=False)`.\n"
            f"2. Appelle l'outil `kafka_topology_crosscheck(source_path={source_path!r}, "
            f"audit_output_dir={output_dir!r})` d'Argos Supervisor : il croise le code et le cluster, puis importe "
            "lui-même son résultat et exporte la fiche de revue. Ne recopie jamais le croisement à la main : "
            "sans Argos Supervisor, son résultat se donne à `import_kafka_crosscheck(crosscheck=..., export_sheet=True)` "
            "tel qu'il a été rendu.\n"
            "3. Présente les constats candidats (`human_review: pending`) et le chemin de `human-review.yml`. "
            "Ce que `skipped` liste vient d'un relevé partiel : n'en conclus aucune absence."
        )

    @server.prompt(
        name="explain-audit",
        title="Explication pédagogique d'un audit d'architecture",
        description="Explique les résultats, le score, les preuves et les priorités d'un audit selon l'audience (technique ou CODIR).",
    )
    def prompt_explain_audit(
        audit_results_path: str,
        audience: str = "technical",
    ) -> str:
        return (
            f"Explique les résultats de l'audit `{audit_results_path}` pour une audience `{audience}`.\n\n"
            "Procédure :\n"
            f"1. Appelle `get_audit_summary(audit_results_path={audit_results_path!r})`.\n"
            "2. Pour chaque exigence critique non conforme, appelle `get_audit_evidence(output_dir=..., req_id=...)`.\n"
            "3. Présente clairement : verdict CAT, points forts, top risques sourcés et actions P0/P1 immédiates."
        )

    @server.prompt(
        name="prepare-architecture-review",
        title="Préparation d'un dossier pour comité d'architecture (CAT)",
        description="Assemble une synthèse décisionnelle (maturité, bloqueurs CAT, ADR, divergences, validation croisée).",
    )
    def prompt_prepare_architecture_review(
        output_dir: str,
        committee: str = "CAT",
    ) -> str:
        return (
            f"Prépare un dossier de synthèse décisionnelle pour le comité `{committee}` à partir de `{output_dir}`.\n\n"
            "Procédure :\n"
            f"1. Appelle `validate_dossier_consistency(output_dir={output_dir!r})` pour vérifier la cohérence globale.\n"
            f"2. Appelle `get_audit_summary` et `get_component_context(output_dir={output_dir!r})`.\n"
            "3. Synthétise les arbitrages attendus (dérogations, ADR proposées, risques P0/P1) avec preuves `fichier:lignes`."
        )

    @server.prompt(
        name="architecture-impact-review",
        title="Analyse d'impact architectural et documentaire d'une PR/release",
        description="Évalue les composants touchés, les règles RG-*/exigences STD-* devenues STALE et les appels non résolus.",
    )
    def prompt_architecture_impact_review(
        repo_path: str,
        baseline_dir: str,
        base_ref: str = "",
        head_ref: str = "HEAD",
    ) -> str:
        return (
            f"Analyse l'impact architectural et documentaire sur `{repo_path}` (`{base_ref or 'parent'}..{head_ref}`) "
            f"par rapport au dossier baseline `{baseline_dir}`.\n\n"
            "Procédure :\n"
            f"1. Appelle `get_documentation_impact(repo_path={repo_path!r}, baseline_dir={baseline_dir!r}, "
            f"base_ref={base_ref or None!r}, head_ref={head_ref!r})`.\n"
            "2. Liste les composants modifiés/impactés, les règles `RG-*` et exigences `STD-*` passées `STALE`.\n"
            "3. Signale explicitement le volume d'appels non résolus (`unresolved_calls`) et les limites d'analyse."
        )

    @server.prompt(
        name="system-landscape-review",
        title="Cartographie multi-dépôts & détection de couplages SI (System Landscape)",
        description="Orchestre la cartographie multi-dépôts (Kafka, HTTP/REST, BDD partagées SL-SHARED-DB et Backstage catalog-info.yaml).",
    )
    def prompt_system_landscape_review(
        sources: str,
        output_dir: str = "./audit-output/system-landscape",
    ) -> str:
        return (
            f"Réalise une cartographie multi-dépôts complète sur `{sources}` avec export dans `{output_dir}`.\n\n"
            "Procédure :\n"
            "1. Lis la compétence `skill://multi-repository-mapping/SKILL.md`.\n"
            f"2. Appelle `system_landscape(sources=[{sources!r}], output_dir={output_dir!r}, formats=['json', 'md', 'mmd', 'html', 'docx'])`.\n"
            "3. Synthétise les flux inter-services (Kafka + HTTP/REST), les bases de données partagées (`SL-SHARED-DB`) "
            "et les dépendances non déclarées dans `catalog-info.yaml` (`SL-UNDECLARED-DEP`)."
        )
