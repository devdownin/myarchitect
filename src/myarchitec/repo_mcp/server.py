"""Serveur MCP `myarchitec-repo-mcp` (strictement lecture seule)."""

from __future__ import annotations

import argparse
from typing import Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations

from myarchitec import __version__
from myarchitec.common.code_notes import READ_FIRST
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.exclusions import ensure_within_root
from myarchitec.common.mcp_transport import (
    add_transport_args,
    build_served_report_urls,
    emit_mcp_progress,
    register_health_route,
    run_mcp_server,
)
from myarchitec.common.redaction import redact_text
from myarchitec.common.compact_results import compact_tool_results
from myarchitec.common.tool_errors import explain_tool_failures
from myarchitec.common.workspace import IsolatedWorkspace, resolve_source

from .architecture import build_architecture_map
from .commit_impact import analyze_commit_impact
from .ast_analyzer import analyze_code_ast
from .context_signals import analyze_context_signals
from .dependencies import extract_dependency_graph
from .heuristics import run_heuristics_scan
from .hotspots import compute_debt_hotspots
from .inventory import collect_repository_inventory
from .kafka_flow import extract_kafka_flow
from .kafka_landscape import extract_kafka_landscape
from .nfr_candidates import propose_nfr_candidates
from .nfr_specs import extract_nfr_specs
from .callers import find_callers
from .reading_plan import build_reading_plan, search_code
from .supervision_export import export_supervision_manifests
from .storytelling import story_brief
from .spec_surfaces import extract_specification_surfaces
from .data_model import extract_data_model
from .system_landscape import extract_system_landscape
from .topology import discover_project_topology
from .vap_dat import analyze_vap_dat_documents

READ_ONLY_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)

IMPLEMENTED_TOOLS = [
    "server_info",
    "repository_inventory",
    "dependency_graph",
    "architecture_map",
    "scan_heuristics",
    "analyze_ast",
    "analyze_debt_hotspots",
    "analyze_context_signals",
    "analyze_vap_dat",
    "discover_topology",
    "extract_spec_surfaces",
    "kafka_flow_graph",
    "kafka_landscape",
    "data_model_graph",
    "commit_impact",
    "propose_nfr_candidates",
    "extract_nfr_specs",
    "export_supervision_manifest",
    "read_source_slice",
    "search_code",
    "find_callers",
    "get_reading_plan",
    "get_story_brief",
    "system_landscape",
    "list_application_repositories",
    "align_polyglot_concepts",
    "get_ontology_arbitration_brief",
]


def get_server_info() -> dict[str, Any]:
    """Retourne les métadonnées et capacités du serveur `repo_mcp`."""
    return {
        "name": "myarchitec-repo-mcp",
        "version": __version__,
        "permission_mode": "read_only",
        "implemented_tools": IMPLEMENTED_TOOLS,
        "planned_tools": [],
        "supported_stacks_v1": ["java", "dotnet"],
        "supported_stacks": ["java", "dotnet", "python", "typescript"],
    }


def register_tools(server: MCPServer, include_server_info: bool = True) -> None:
    """Enregistre les outils lecture seule de `repo_mcp` sur une instance `MCPServer`."""
    if include_server_info:
        @server.tool(
            name="server_info",
            description="Retourne la version, le mode lecture seule et les outils du serveur repo_mcp.",
            annotations=READ_ONLY_ANNOTATIONS,
        )
        def server_info() -> dict[str, Any]:
            return get_server_info()

    @server.tool(
        name="repository_inventory",
        description=(
            "Inventorie en lecture seule les modules (Maven/Gradle/.sln/.csproj), "
            "langages, frameworks, datastores, brokers, déploiement, CI/CD et hotspots."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def repository_inventory(
        source_path: str,
        ref: str | None = None,
        extra_excludes: list[str] | None = None,
        include_git_hotspots: bool = True,
        max_hotspots: int = 10,
        summary_only: bool = False,
    ) -> dict[str, Any]:
        try:
            res = collect_repository_inventory(
                source_path=source_path,
                ref=ref,
                extra_excludes=extra_excludes or (),
                include_git_hotspots=include_git_hotspots,
                max_hotspots=max_hotspots,
            )
            if summary_only:
                deps = res.get("dependencies") or []
                mods = res.get("modules") or []
                return {
                    "summary_only": True,
                    "source": res.get("source"),
                    "stacks": res.get("stacks", []),
                    "languages": res.get("languages", {}),
                    "modules_count": len(mods),
                    "dependencies_count": len(deps),
                    "dependencies_sample": deps[:15] if isinstance(deps, list) else [],
                    "ci_cd_files": res.get("ci_cd_files", [])[:10],
                    "git_hotspots": (res.get("git_hotspots") or [])[:5],
                    "eol_summary": res.get("eol_summary"),
                }
            return res
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="dependency_graph",
        description=(
            "Extrait le graphe des dépendances internes (modules et/ou packages Java/.NET), "
            "détecte les cycles via Tarjan et calcule les métriques de couplage."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def dependency_graph(
        source_path: str,
        ref: str | None = None,
        granularity: Literal["module", "package", "both"] = "both",
        extra_excludes: list[str] | None = None,
    ) -> dict[str, Any]:
        try:
            return extract_dependency_graph(
                source_path=source_path,
                ref=ref,
                granularity=granularity,
                extra_excludes=extra_excludes or (),
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="architecture_map",
        description=(
            "Reconstitue les points d'entrée, couches, intégrations sortantes et "
            "génère les diagrammes Mermaid (.mmd et optionnellement .png)."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def architecture_map(
        source_path: str,
        ref: str | None = None,
        output_dir: str | None = None,
        render_png: bool = False,
        extra_excludes: list[str] | None = None,
    ) -> dict[str, Any]:
        try:
            return build_architecture_map(
                source_path=source_path,
                ref=ref,
                output_dir=output_dir,
                render_png=render_png,
                extra_excludes=extra_excludes or (),
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="scan_heuristics",
        description=(
            "Détecte de façon déterministe les indices architecturaux (Java/Spring, "
            "Kafka, .NET, Docker/K8s, secrets masqués) avec localisation fichier:ligne."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def scan_heuristics(
        source_path: str,
        ref: str | None = None,
        stack: Literal["auto", "java", "dotnet", "all"] = "auto",
        extra_excludes: list[str] | None = None,
        max_matches_per_rule: int = 50,
        summary_only: bool = False,
    ) -> dict[str, Any]:
        try:
            res = run_heuristics_scan(
                source_path=source_path,
                ref=ref,
                stack=stack,
                extra_excludes=extra_excludes or (),
                max_matches_per_rule=max_matches_per_rule,
            )
            if summary_only:
                rules = res.get("heuristics") or []
                return {
                    "summary_only": True,
                    "source": res.get("source"),
                    "detected_stacks": res.get("detected_stacks", []),
                    "total_hits": sum(int(r.get("total_occurrences") or 0) for r in rules if isinstance(r, dict)),
                    "rules": [
                        {
                            "rule_id": r.get("rule_id"),
                            "severity": r.get("severity"),
                            "total_occurrences": r.get("total_occurrences"),
                            "sample_matches": (r.get("matches") or [])[:3],
                        }
                        for r in rules
                        if isinstance(r, dict) and int(r.get("total_occurrences") or 0) > 0
                    ],
                }
            return res
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="analyze_ast",
        description=(
            "Analyse AST polyglotte (Java, C#, Python & TypeScript) sans faux positifs commentaires/chaînes : "
            "complexité cyclomatique, God Classes, méthodes longues, catch vides multi-lignes, "
            "@Transactional invalide, entités exposées, async void / .Result, AST-PY-001..005 et AST-TS-001..005."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def analyze_ast(
        source_path: str,
        ref: str | None = None,
        extra_excludes: list[str] | None = None,
        complexity_threshold: int = 10,
        max_method_lines: int = 80,
        max_class_lines: int = 400,
    ) -> dict[str, Any]:
        try:
            return analyze_code_ast(
                source_path=source_path,
                ref=ref,
                extra_excludes=extra_excludes or (),
                complexity_threshold=complexity_threshold,
                max_method_lines=max_method_lines,
                max_class_lines=max_class_lines,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="analyze_debt_hotspots",
        description=(
            "Calcule la matrice des hotspots de dette technique (taille × churn Git × "
            "complexité AST × alertes heuristiques × couplage package × couverture JaCoCo/Cobertura) "
            "et détecte le couplage logique Git (co-change)."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def analyze_debt_hotspots(
        source_path: str,
        ref: str | None = None,
        extra_excludes: list[str] | None = None,
        top_n: int = 15,
        coverage_paths: list[str] | None = None,
    ) -> dict[str, Any]:
        try:
            return compute_debt_hotspots(
                source_path=source_path,
                ref=ref,
                extra_excludes=extra_excludes or (),
                top_n=top_n,
                coverage_paths=coverage_paths or (),
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="analyze_context_signals",
        description=(
            "Analyse en lecture seule les ADR, les mécanismes transverses globaux "
            "(gestion d'erreurs, sécurité, résilience), les contrats OpenAPI/AsyncAPI, "
            "les migrations BDD (Flyway, Liquibase, EF Core) ainsi que les signaux RGPD, "
            "batch/legacy et dossiers VAP/DAT."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def tool_analyze_context_signals(
        source_path: str,
        ref: str | None = None,
        arch_doc_paths: list[str] | None = None,
        extra_excludes: list[str] | None = None,
    ) -> dict[str, Any]:
        try:
            return analyze_context_signals(
                source_path=source_path,
                ref=ref,
                extra_excludes=extra_excludes or (),
                arch_doc_paths=arch_doc_paths or (),
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="analyze_vap_dat",
        description=(
            "Analyse un ou plusieurs dossiers d'architecture VAP/DAT (.docx/.md) pour détecter "
            "les contradictions internes, zones non statuées, risques contractuels/legacy et "
            "écarts par rapport au code réel du dépôt."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def tool_analyze_vap_dat(
        source_path: str,
        ref: str | None = None,
        arch_doc_paths: list[str] | None = None,
        cross_check_code: bool = True,
        extra_excludes: list[str] | None = None,
    ) -> dict[str, Any]:
        try:
            return analyze_vap_dat_documents(
                source_path=source_path,
                ref=ref,
                arch_doc_paths=arch_doc_paths or (),
                cross_check_code=cross_check_code,
                extra_excludes=extra_excludes or (),
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="discover_topology",
        description=(
            "Détecte automatiquement la topologie du projet (repo distant, repo local, "
            "dossier brut, monorepo multi-apps, multi-microservices) et recommande les skills adaptés."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def tool_discover_topology(
        source_path: str,
        ref: str | None = None,
        extra_excludes: list[str] | None = None,
    ) -> dict[str, Any]:
        try:
            return discover_project_topology(
                source_path=source_path,
                ref=ref,
                extra_excludes=extra_excludes or (),
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="extract_spec_surfaces",
        description=(
            "Extrait de façon déterministe (Tree-sitter Java/C# + Python/TS/YAML/SQL) "
            "endpoints HTTP/MCP, modèles de données, messaging, jobs, sécurité, config et règles métier."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def tool_extract_spec_surfaces(
        source_path: str,
        ref: str | None = None,
        extra_excludes: list[str] | None = None,
        max_items_per_category: int = 200,
    ) -> dict[str, Any]:
        try:
            return extract_specification_surfaces(
                source_path=source_path,
                ref=ref,
                extra_excludes=extra_excludes or (),
                max_items_per_category=max_items_per_category,
            )
        except AuditError as exc:
            return exc.to_dict()


    @server.tool(
        name="kafka_flow_graph",
        description=(
            "Graphe des flux Kafka : services producteurs → topics → services consommateurs, "
            "avec l'accès base de données de chaque service (code et configuration), en JSON et Mermaid "
            "(.mmd, et .png si demandé). Les appels sans nom de topic lisible sont listés, jamais devinés. "
            "Au-delà de 40 topics, le Mermaid regroupe les topics par famille (group=auto|prefix|none) ; "
            "focus_services et topic_prefix rendent une vue filtrée, le JSON écrit restant complet."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def kafka_flow_graph(
        source_path: str,
        ref: str | None = None,
        output_dir: str | None = None,
        render_png: bool = False,
        extra_excludes: list[str] | None = None,
        focus_services: list[str] | None = None,
        topic_prefix: str | None = None,
        group: Literal["auto", "prefix", "groups", "none"] = "auto",
        trace_topic: str | None = None,
        hide_internal: bool = False,
    ) -> dict[str, Any]:
        try:
            return extract_kafka_flow(
                source_path=source_path,
                ref=ref,
                extra_excludes=extra_excludes or (),
                output_dir=output_dir,
                render_png=render_png,
                focus_services=focus_services or (),
                topic_prefix=topic_prefix,
                group=group,
                trace=trace_topic,
                hide_internal=hide_internal,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="kafka_landscape",
        description=(
            "Vue transverse Kafka sur plusieurs dépôts : pour chaque topic, les applications productrices et "
            "consommatrices (avec leur groupe de consommateurs) de tous les dépôts lus, les groupes partagés "
            "entre applications, et les constats (groupe partagé sur un même topic, topic lu sans producteur, "
            "produit sans lecteur). Une source peut être un dossier parent : ses dépôts sont découverts par "
            "leur .git. Avec output_dir : kafka-landscape.md/.html/.docx/.json/.mmd. Lecture statique : une "
            "absence n'est affirmée que dans le périmètre lu, et nuancée quand des appels restent non résolus."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def kafka_landscape(
        sources: list[str],
        output_dir: str | None = None,
        formats: list[str] | None = None,
        extra_excludes: list[str] | None = None,
        discover: bool = True,
        summary_only: bool = False,
        trace_topic: str | None = None,
        cluster_snapshot_path: str | None = None,
    ) -> dict[str, Any]:
        try:
            res = extract_kafka_landscape(
                sources,
                output_dir=output_dir,
                formats=formats or ("json", "md", "html", "docx"),
                extra_excludes=extra_excludes or (),
                discover=discover,
                trace_topic=trace_topic,
                cluster_snapshot_path=cluster_snapshot_path,
            )
            if summary_only:
                topics = res.get("topics") or []
                findings = res.get("findings") or []
                return {
                    "summary_only": True,
                    "repos_count": len(res.get("repositories") or []),
                    "topics_count": len(topics),
                    "topics_sample": [t.get("name") if isinstance(t, dict) else t for t in topics[:20]],
                    "findings_count": len(findings),
                    "findings": findings[:20],
                    "client_settings": {"summary": res["client_settings"]["summary"], "findings": res["client_settings"]["findings"][:20]},
                    "generated_files": res.get("generated_files"),
                }
            return res
        except AuditError as exc:
            return exc.to_dict()
        except ValueError as exc:
            return AuditError(ErrorCode.VALIDATION_FAILED, str(exc)).to_dict()

    @server.tool(
        name="data_model_graph",
        description=(
            "Modèle de données lu dans le code Java (JPA/Hibernate), C# (EF Core : conventions, annotations, "
            "Fluent API) et Python (SQLAlchemy, SQLModel, Django) : entités, attributs, clés, relations et cardinalités, avec un erDiagram Mermaid. Le modèle "
            "est comparé aux scripts SQL (Flyway, schema.sql) et aux ModelSnapshot EF : chaque écart cite ses deux "
            "preuves. Un nom de convention est INFERRED, un nom non résolu UNKNOWN et jamais compté comme écart."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def data_model_graph(
        source_path: str,
        ref: str | None = None,
        output_dir: str | None = None,
        extra_excludes: list[str] | None = None,
        summary_only: bool = False,
    ) -> dict[str, Any]:
        try:
            res = extract_data_model(source_path, ref=ref, extra_excludes=extra_excludes or (), output_dir=output_dir)
            if summary_only:
                return {
                    "summary_only": True, "summary": res["summary"], "coverage": res["coverage"],
                    "entities": [{"name": e["name"], "table": e["table"], "path": e["path"], "line": e["line"]}
                                 for e in res["entities"][:200]],
                    "mismatches": res["mismatches"][:20], "artifacts": res["artifacts"],
                }
            return res
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="commit_impact",
        description=(
            "Impact d'un commit sur chaque composant du dépôt Git local (monorepo compris) : symboles "
            "Java/C# modifiés, dépendants trouvés par le graphe d'appels tree-sitter, et verdict par "
            "composant (modified, impacted, possibly_impacted, no_dependency_found). Les appels non résolus "
            "sont comptés et, s'ils portent le nom d'une méthode touchée, rendus comme impacts possibles : "
            "l'absence de dépendance trouvée n'est jamais présentée comme une absence d'impact."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def commit_impact(
        source_path: str,
        commit: str = "HEAD",
        base: str | None = None,
        max_depth: int = 3,
        max_items: int = 200,
        extra_excludes: list[str] | None = None,
    ) -> dict[str, Any]:
        try:
            return analyze_commit_impact(
                source_path=source_path,
                commit=commit,
                base=base,
                max_depth=max_depth,
                max_items=max_items,
                extra_excludes=extra_excludes or (),
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="propose_nfr_candidates",
        description=(
            "ENF candidates pour le bloc nfrs du manifeste de supervision : seuils chiffrés de la "
            "configuration (classes de délai, tolérances, rétentions, volumétries, limites Kafka, reprises, "
            "disjoncteurs), avec type, métrique, unité, seuil proposé et source fichier:ligne. Les valeurs "
            "posées au déploiement (#{…}, ${…}) sont signalées. Des candidates, pas des ENF : ni data_source "
            "ni criticité, un responsable les valide. Avec supervision=true, ajoute les recommandations de "
            "supervision qu'Argos Supervisor saurait mesurer, sans seuil : l'équipe les trie et les chiffre."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def tool_propose_nfr_candidates(
        source_path: str,
        ref: str | None = None,
        extra_excludes: list[str] | None = None,
        max_items: int = 200,
        supervision: bool = False,
    ) -> dict[str, Any]:
        try:
            result = propose_nfr_candidates(
                source_path=source_path,
                ref=ref,
                extra_excludes=extra_excludes or (),
                max_items=max_items,
            )
            if supervision:
                # Import tardif : le DAA lit déjà ce paquet, et l'analyse complète ne sert qu'ici.
                from myarchitec.daa.nfr_candidates import propose_supervision_candidates

                result["supervision"] = propose_supervision_candidates(source_path, ref=ref, extra_excludes=extra_excludes or ())
            return result
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="extract_nfr_specs",
        description=(
            "ENF déclarées dans argos-supervision.yaml (à côté de catalog-info.yaml), lues en spécifications "
            "de supervision typées pour le bloc nfrs du manifeste. Chaque ENF cite sa source ; une ENF sans "
            "data_source est marquée NON_SUPERVISED ; une entrée invalide est rendue avec ses erreurs. Un seuil "
            "qui nomme sa config_key est confronté à la valeur du dépôt. Sans déclaration, aucune ENF : les "
            "candidates restent à valider."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def tool_extract_nfr_specs(
        source_path: str,
        ref: str | None = None,
        extra_excludes: list[str] | None = None,
        max_items: int = 200,
    ) -> dict[str, Any]:
        try:
            return extract_nfr_specs(
                source_path=source_path,
                ref=ref,
                extra_excludes=extra_excludes or (),
                max_items=max_items,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="export_supervision_manifest",
        description=(
            "Manifeste de supervision de chaque composant déclaré (catalog-info.yaml + argos-supervision.yaml), "
            "avec son content_hash JCS (RFC 8785) et sa source (dépôt, commit). Seul le déclaré entre dans le "
            "manifeste ; les topics vus dans le code sont comparés (observed), jamais ajoutés. Un composant à "
            "l'identité non déclarée ou à la déclaration invalide est refusé avec ses raisons. Lecture seule : "
            "rien n'est écrit."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def tool_export_supervision_manifest(
        source_path: str,
        ref: str | None = None,
        component_id: str | None = None,
        extra_excludes: list[str] | None = None,
    ) -> dict[str, Any]:
        try:
            return export_supervision_manifests(
                source_path=source_path,
                ref=ref,
                component_id=component_id,
                extra_excludes=extra_excludes or (),
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="read_source_slice",
        description=(
            "Lit en lecture seule une plage de lignes bornée d'un fichier du dépôt cible "
            "(avec protection anti path-traversal et masquage automatique des secrets). "
            "Indispensable pour les agents distants (HTTP) qui qualifient les indices F-AUTO-*. `max_lines` : 200 par défaut, 600 au plus."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def read_source_slice(
        source_path: str,
        rel_path: str,
        start_line: int = 1,
        end_line: int = 80,
        ref: str | None = None,
        max_lines: int = 200,
    ) -> dict[str, Any]:
        try:
            source_desc = resolve_source(source_path, ref=ref)
            with IsolatedWorkspace(source_desc) as root:
                target = ensure_within_root(root, (root / rel_path).resolve())
                if not target.is_file():
                    raise AuditError(
                        ErrorCode.REPO_INACCESSIBLE,
                        f"Fichier introuvable dans la source : '{rel_path}'.",
                    )
                raw_lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
                total = len(raw_lines)
                s_idx = max(1, int(start_line))
                cap = max(1, min(int(max_lines), 600))
                e_idx = min(total, max(s_idx, int(end_line)), s_idx + cap - 1)
                slice_text = "\n".join(
                    f"{ln}: {raw_lines[ln - 1]}" for ln in range(s_idx, e_idx + 1)
                )
                redacted = redact_text(slice_text)
                return {
                    "path": target.relative_to(root).as_posix(),
                    "start_line": s_idx,
                    "end_line": e_idx,
                    "total_lines": total,
                    "truncated": e_idx < min(total, int(end_line)),
                    "redacted_secrets_count": redacted.redaction_count,
                    "excerpt": redacted.text,
                }
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="search_code",
        description=(
            "Cherche jusqu'à 10 textes exacts (casse ignorée, sans expression rationnelle) dans les fichiers du dépôt et renvoie "
            "`chemin`, ligne et texte, secrets masqués. Sert à suivre un appel, une constante ou un message d'erreur avant de lire "
            "le passage avec `read_source_slice`. Tests exclus par défaut."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def search_code_tool(
        source_path: str,
        terms: list[str],
        path_contains: str = "",
        include_tests: bool = False,
        context: int = 0,
        limit: int = 40,
        cursor: str | None = None,
        ref: str | None = None,
    ) -> dict[str, Any]:
        try:
            return search_code(source_path, terms, ref=ref, path_contains=path_contains, include_tests=include_tests, context=context,
                               limit=limit, cursor=cursor)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="find_callers",
        description=(
            "Dit qui appelle une méthode ou une classe (Java, C#, Python, TypeScript), appels à travers une interface compris, ce qu'elle appelle et ce qui l'implémente. "
            "`symbols` : de 1 à 5 noms, `Type#methode`, `methode`, `Type` ou `chemin:ligne`. `depth` 2 ou 3 remonte aux appelants des appelants. "
            "À appeler avant d'écrire qu'une donnée est perdue, qu'une erreur est ignorée ou qu'un code ne sert pas. "
            "`possible_callers` et `notes` disent ce qui n'a pas pu être résolu : aucun appelant trouvé ne prouve pas qu'il n'y en a pas."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def find_callers_tool(
        source_path: str,
        symbols: list[str],
        depth: int = 1,
        include_tests: bool = False,
        context: int = 0,
        limit: int = 20,
        ref: str | None = None,
    ) -> dict[str, Any]:
        try:
            return find_callers(source_path, symbols, ref=ref, depth=depth, include_tests=include_tests, context=context, limit=limit)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="get_reading_plan",
        description=(
            "Dit à l'agent quoi lire pour comprendre l'application : objet, règles, traitements, erreurs, sécurité, exploitation, "
            "avec les lignes exactes et ce qu'il faut expliquer. Avec `output_dir`, écarte ce qui est déjà expliqué dans `code-notes.json`, "
            "signale les lectures périmées et les exigences d'audit sans preuve. `depth` fixe le budget : quick (600 lignes de code), standard (3 000), full (tout) ; "
            "`budget` dit ce qui reste à lire et ce qui est laissé de côté. `read_once` réunit les passages voisins : "
            "les lire d'abord, une seule fois. `changed_only` ne rend que les lectures dont le code a changé. Rendre ensuite les explications par `record_code_notes`."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def get_reading_plan_tool(
        source_path: str,
        output_dir: str | None = None,
        limit: int = 10,
        cursor: str | None = None,
        include_done: bool = False,
        ref: str | None = None,
        depth: Literal["quick", "standard", "full"] | None = None,
        changed_only: bool = False,
    ) -> dict[str, Any]:
        try:
            return build_reading_plan(source_path, output_dir, ref=ref, limit=limit, cursor=cursor, include_done=include_done, depth=depth,
                                      changed_only=changed_only)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="get_story_brief",
        description=(
            "Réunit de quoi raconter l'application : ses parties, leurs échanges avec le code des deux côtés, les lectures déjà enregistrées, les chapitres à écrire "
            "et les règles d'écriture. À appeler quand le plan de lecture est couvert, puis rendre les chapitres par `record_application_story`. "
            "Sur un dossier de plusieurs dépôts, `application` choisit laquelle raconter."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def get_story_brief_tool(
        source_path: str,
        output_dir: str,
        application: str = "",
        limit: int = 25,
        cursor: str | None = None,
        ref: str | None = None,
    ) -> dict[str, Any]:
        try:
            return story_brief(source_path, output_dir, application=application, ref=ref, limit=limit, cursor=cursor)
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="system_landscape",
        description=(
            "Cartographie transverse multi-dépôts : agrège flux Kafka, appels HTTP/REST, "
            "bases de données partagées (`SL-SHARED-DB`) et relations Backstage `catalog-info.yaml`."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    async def system_landscape_tool(
        sources: list[str],
        output_dir: str | None = None,
        formats: list[str] = ["json", "md", "mmd", "html", "docx"],
        extra_excludes: list[str] | None = None,
        discover: bool = True,
        summary_only: bool = False,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        try:
            await emit_mcp_progress(ctx, 1, 2, "Extraction de la cartographie multi-dépôts (system_landscape)...")
            res = extract_system_landscape(
                sources=sources,
                output_dir=output_dir,
                formats=formats,
                extra_excludes=extra_excludes or (),
                discover=discover,
                summary_only=summary_only,
            )
            urls = build_served_report_urls(server, res.get("written_files") or {})
            if urls:
                res["report_urls"] = urls
            await emit_mcp_progress(ctx, 2, 2, "Cartographie multi-dépôts terminée.")
            return res
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="list_application_repositories",
        description=(
            "Liste les applications et leurs dépôts/services constitutifs selon la cascade à 4 niveaux "
            "(`myarchitec.applications.yml` v1/v2 → `sources` explicites → `myarchitec.yml#application` / "
            "Backstage `catalog-info.yaml#spec.system` → échanges inter-dépôts). Permet de vérifier le "
            "périmètre avant de générer un unique DAA, DAT et DEX par application."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def list_application_repositories_tool(
        source_path: str | None = None,
        applications_file: str | None = None,
        sources: list[str] | None = None,
        application_name: str | None = None,
        token_env: str | None = None,
        include_singletons: bool = True,
    ) -> dict[str, Any]:
        from myarchitec.common.application_scope import resolve_applications

        try:
            apps = resolve_applications(
                source_path=source_path,
                applications_file=applications_file,
                sources=sources or (),
                app_name=application_name,
                token_env=token_env,
                include_singletons=include_singletons,
            )
            return {
                "applications_count": len(apps),
                "applications": [a.as_dict() for a in apps],
            }
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="align_polyglot_concepts",
        description=(
            "Aligne de façon déterministe les concepts métier entre plusieurs dépôts polyglottes "
            "(Java, C#/.NET, Python) en combinant filtrage boilerplate, normalisation des radicaux, "
            "similarité de forme de données (tree-sitter) et canaux partagés (Kafka, bus .NET, tables). "
            "Retourne les concepts canoniques (INFERRED), les dérives de types SL-CONCEPT-DRIFT, "
            "les relations sémantiques induites et la bande grise ambiguë à arbitrer."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def align_polyglot_concepts_tool(
        sources: list[str],
        discover: bool = True,
        threshold: float = 0.72,
        review_threshold: float = 0.48,
        synonyms_path: str | None = None,
        extra_excludes: list[str] | None = None,
    ) -> dict[str, Any]:
        from pathlib import Path

        from myarchitec.common.domain_filter import load_domain_synonyms

        from .concept_alignment import align_polyglot_concepts
        from .kafka_landscape import discover_repositories, extract_kafka_landscape

        try:
            raw_sources = [str(s) for s in sources if str(s).strip()]
            if not raw_sources:
                raise AuditError(ErrorCode.VALIDATION_FAILED, "Au moins une source est requise pour align_polyglot_concepts.")

            repo_paths: list[Path] = []
            if discover:
                for src in raw_sources:
                    p = Path(src).expanduser().resolve()
                    if p.is_dir():
                        found = discover_repositories(p)
                        if found:
                            repo_paths.extend(Path(f) for f in found)
                        else:
                            subs = [d for d in sorted(p.iterdir()) if d.is_dir() and not d.name.startswith(".")]
                            repo_paths.extend(subs if subs else [p])
            else:
                repo_paths = [Path(s).expanduser().resolve() for s in raw_sources if Path(s).expanduser().resolve().is_dir()]

            unique_repos = list(dict.fromkeys(rp for rp in repo_paths if rp.is_dir()))
            if not unique_repos:
                raise AuditError(ErrorCode.REPO_INACCESSIBLE, "Aucun dépôt ou dossier analysable trouvé.")

            excludes = tuple(extra_excludes or ())
            folders = {rp.name: [rp] for rp in unique_repos}
            repo_to_app = {rp.name: rp.name for rp in unique_repos}
            kafka_data = extract_kafka_landscape(unique_repos, output_dir=None, extra_excludes=excludes, discover=False)
            edges: list[dict[str, Any]] = []
            for topic in kafka_data.get("topics") or []:
                tname = str(topic.get("name") or "")
                for prod in topic.get("producers") or []:
                    for cons in topic.get("consumers") or []:
                        if prod.get("repository") and cons.get("repository"):
                            edges.append(
                                {
                                    "source": prod["repository"],
                                    "target": cons["repository"],
                                    "kind": "kafka",
                                    "detail": f"topic:{tname}",
                                    "evidence": list(prod.get("sites") or [])[:3],
                                }
                            )
            synonyms = load_domain_synonyms(synonyms_path)
            return align_polyglot_concepts(
                folders,
                edges=edges,
                kafka_data=kafka_data,
                repo_to_app=repo_to_app,
                extra_excludes=excludes,
                threshold=threshold,
                review_threshold=review_threshold,
                synonyms=synonyms,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="get_ontology_arbitration_brief",
        description=(
            "Prépare un brief ciblé (lecture seule) pour arbitrer les paires ambiguës (`ambiguous_candidates`) "
            "d'un fichier `system-landscape.json` avec les extraits sources masqués des deux classes côte à côte "
            "et le schéma JSON de décision attendu (`SAME_CONCEPT`, `SUBTYPE`, `DISTINCT_CONCEPT`)."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def get_ontology_arbitration_brief_tool(
        landscape_path: str,
        repos_root: str | None = None,
        max_pairs: int = 12,
        max_lines_per_class: int = 80,
    ) -> dict[str, Any]:
        from .ontology_arbitration import build_ontology_arbitration_brief

        try:
            return build_ontology_arbitration_brief(
                landscape_path=landscape_path,
                repos_root=repos_root,
                max_pairs=max_pairs,
                max_lines_per_class=max_lines_per_class,
            )
        except AuditError as exc:
            return exc.to_dict()


def create_server() -> MCPServer:
    """Construit et configure l'instance `MCPServer` lecture seule."""
    server = MCPServer(
        name="myarchitec-repo-mcp",
        version=__version__,
        instructions=(
            "Serveur MCP strictement lecture seule pour l'inventaire, l'extraction de "
            "graphes de dépendances, la cartographie et les heuristiques statiques. " + READ_FIRST
        ),
    )
    register_tools(server, include_server_info=True)
    explain_tool_failures(server)
    compact_tool_results(server)
    register_health_route(server, get_server_info)
    return server


def main(argv: list[str] | None = None) -> None:
    """Lance le serveur MCP (`stdio`, `streamable-http` ou `sse`)."""
    parser = argparse.ArgumentParser(description="Serveur MCP myarchitec-repo-mcp")
    add_transport_args(parser)
    args = parser.parse_args(argv)
    server = create_server()
    run_mcp_server(server, args)


if __name__ == "__main__":
    main()
