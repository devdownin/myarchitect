"""Serveur MCP `myarchitec-repo-mcp` (strictement lecture seule)."""

from __future__ import annotations

import argparse
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from myarchitec import __version__
from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.mcp_transport import (
    add_transport_args,
    register_health_route,
    run_mcp_server,
)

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
from .supervision_export import export_supervision_manifests
from .spec_surfaces import extract_specification_surfaces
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
    "commit_impact",
    "propose_nfr_candidates",
    "extract_nfr_specs",
    "export_supervision_manifest",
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
    ) -> dict[str, Any]:
        try:
            return collect_repository_inventory(
                source_path=source_path,
                ref=ref,
                extra_excludes=extra_excludes or (),
                include_git_hotspots=include_git_hotspots,
                max_hotspots=max_hotspots,
            )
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
    ) -> dict[str, Any]:
        try:
            return run_heuristics_scan(
                source_path=source_path,
                ref=ref,
                stack=stack,
                extra_excludes=extra_excludes or (),
                max_matches_per_rule=max_matches_per_rule,
            )
        except AuditError as exc:
            return exc.to_dict()

    @server.tool(
        name="analyze_ast",
        description=(
            "Analyse AST tree-sitter (Java & C#) sans faux positifs commentaires/chaînes : "
            "complexité cyclomatique, God Classes, méthodes longues, catch vides multi-lignes, "
            "@Transactional invalide, entités exposées, async void / .Result."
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
        group: Literal["auto", "prefix", "none"] = "auto",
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
    ) -> dict[str, Any]:
        try:
            return extract_kafka_landscape(
                sources,
                output_dir=output_dir,
                formats=formats or ("json", "md", "html", "docx"),
                extra_excludes=extra_excludes or (),
                discover=discover,
            )
        except AuditError as exc:
            return exc.to_dict()
        except ValueError as exc:
            return AuditError(ErrorCode.VALIDATION_FAILED, str(exc)).to_dict()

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
            "ni criticité, un responsable les valide."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
    )
    def tool_propose_nfr_candidates(
        source_path: str,
        ref: str | None = None,
        extra_excludes: list[str] | None = None,
        max_items: int = 200,
    ) -> dict[str, Any]:
        try:
            return propose_nfr_candidates(
                source_path=source_path,
                ref=ref,
                extra_excludes=extra_excludes or (),
                max_items=max_items,
            )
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


def create_server() -> MCPServer:
    """Construit et configure l'instance `MCPServer` lecture seule."""
    server = MCPServer(
        name="myarchitec-repo-mcp",
        version=__version__,
        instructions=(
            "Serveur MCP strictement lecture seule pour l'inventaire, l'extraction de "
            "graphes de dépendances, la cartographie et les heuristiques statiques."
        ),
    )
    register_tools(server, include_server_info=True)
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
