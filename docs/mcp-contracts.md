# Contrats des serveurs MCP — `myarchitec`

**Version :** 1.2  
**Transports :** `stdio` (JSON-RPC MCP), `streamable-http`, `sse`  
**Langage :** Python 3.11+ (`mcp>=2.0` / `MCPServer`, Pydantic v2)

L'architecture MCP est découpée en **trois serveurs spécialisés** afin d'isoler strictement les opérations de lecture du code, l'exécution d'outils tiers et la production des livrables dans `audit-output/`.

> **Guide pédagogique — Quel `--toolsets` activer selon votre étape du parcours ([`parcours-utilisation.md`](./parcours-utilisation.md)) ?**
>
> | Étape du parcours | `--toolsets` recommandé | Outils MCP principaux |
> |---|---|---|
> | **1. Découvrir & Spécifier** | `--toolsets specs` | `discover_topology`, `bootstrap_spec_workspace`, `validate_and_render_specs`, `export_spec_artifacts` |
> | **2. Auto-DAT arc42** | `--toolsets dat` | `generate_dat`, `manage_dat_mapping`, `review_dat_decision`, `compare_dat` |
> | **3. Auditer & Prioriser** | `--toolsets audit` (+ `exec` opt-in) | `run_pre_audit`, `bootstrap_audit`, `get_review_queue`, `apply_batch_review`, `export_remediation_issues` |
> | **4. Unifier & Valider (AKM v2)** | `--toolsets specs,dat,audit` | `build_architecture_graph`, `validate_dossier_consistency`, `build_project_dossier`, `get_component_context` |
> | **5. Gouverner les PR** | `--toolsets audit` | `get_documentation_impact`, `commit_impact`, `compare_audits`, `get_audit_history` |
> | **6. Piloter le SI & ARGOS** | `--toolsets kafka,argos` | `system_landscape`, `kafka_landscape`, `propose_nfr_candidates`, `export_supervision_manifest` |

---

## 1. Codes d'erreur standardisés

Toutes les erreurs applicatives retournées par les serveurs MCP suivent une structure uniforme `{ "error": { "code": "...", "message": "...", "details": {...} } }` :

| Code | Signification | Comportement attendu côté orchestrateur |
|---|---|---|
| `REPO_INACCESSIBLE` | Chemin/URL inexistant, illisible ou dossier vide | Arrêter l'audit et produire un rapport d'échec de collecte |
| `COMMIT_NOT_FOUND` | Branche, tag ou commit introuvable dans le dépôt Git | Ne jamais substituer une autre référence silencieusement |
| `EXECUTION_NOT_AUTHORIZED` | Appel à `tools_mcp` sans `--allow-exec` ou outil non autorisé | Basculer en mode statique lecture seule et consigner la limite |
| `TOOL_UNAVAILABLE` | Binaire externe absent du `PATH` ou inaccessible | Marquer le contrôle comme non exécuté ou utiliser le fallback Python |
| `INVALID_INPUT` | Paramètre manquant, valeur hors domaine ou fichier d'entrée introuvable | Corriger les arguments avant de relancer l'outil |
| `VALIDATION_FAILED` | Échec de validation de schéma, d'invariant ou de preuve | Corriger les données puis relancer `validate_audit_results` |
| `PATH_OUTSIDE_SCOPE` | Tentative d'accès ou d'écriture hors du périmètre autorisé | Bloquer l'accès immédiatement |
| `SECRET_EXPOSURE_BLOCKED` | Détection d'un secret non masqué dans un livrable | Appliquer `redaction.py` avant toute écriture |
| `INTERNAL_ERROR` | Erreur système ou exception non prévue | Consigner les détails techniques sans fuite de secret |

---

## 2. Serveur 1 : `myarchitec-repo-mcp` (Lecture seule)

- **Permission :** `read_only` (aucune écriture dans le dépôt ou dossier audité, aucune exécution de build/code du projet).
- **Entrypoint :** `myarchitec-repo-mcp` (`python -m myarchitec.repo_mcp`).

### Outils exposés

| Outil | Statut | Entrées principales | Sortie principale | Limites / Notes |
|---|---|---|---|---|
| `server_info` | Implémenté | Aucune | Nom, version, mode `read_only`, outils disponibles | Permet la découverte de capacités |
| `repository_inventory` | Implémenté | `source_path`, `ref?`, `extra_excludes?`, `summary_only?` | `SourceDescriptor`, modules Maven/Gradle/`.sln`/`.csproj`/Node, langages, frameworks, composants legacy, CI/K8s, hotspots Git et `eol_assessment` (Java/Spring Boot/.NET/Angular/AngularJS/Node.js), composants sous licence commerciale (`commercial_components`, Kendo UI) ; version compacte si `summary_only=True` | Ne devine jamais une version absente des manifests et des fichiers de verrouillage |
| `dependency_graph` | Implémenté | `source_path`, `ref?`, `granularity?` | Nœuds, arêtes, cycles détectés (Tarjan), métriques de centralité | Couvre Java (Maven/Gradle + imports) et .NET (`ProjectReference` + namespaces) |
| `architecture_map` | Implémenté | `source_path`, `ref?`, `output_dir?` | Points d'entrée, couches, intégrations, diagrammes `.mmd`/`.png` (Contexte, Conteneurs, Graphe, **Séquences critiques**, **Flux Kafka** `kafka-flow.mmd`/`.png` + `kafka_flow` et `work/kafka-flow.json` dès qu'un échange Kafka est lu dans le code) | Chaque élément est tracé à un fichier:ligne ou marqué hypothétique |
| `scan_heuristics` | Implémenté | `source_path`, `ref?`, `stack?`, `summary_only?` | Indices géolocalisés (`fichier`, `lignes`, `extrait masqué`, `req_ids`) issus de `heuristiques-detection.md` ; compteurs agrégés si `summary_only=True` | Retourne des indices, jamais des constats définitifs sans lecture |
| `analyze_ast` | Implémenté | `source_path`, `ref?`, `complexity_threshold?` | Analyse AST `tree-sitter` / `ast` (**Java, C#, Python & TypeScript**) : complexité cyclomatique, God Classes, `catch` vides multi-lignes, `@Transactional` invalide, entités exposées, `async void`/`.Result`, règles `AST-PY-001..005` et `AST-TS-001..005` | Zéro faux positif dans commentaires/chaînes ; extra optionnel `.[polyglot]` pour `tree-sitter-python` / `tree-sitter-typescript` |
| `analyze_debt_hotspots` | Implémenté | `source_path`, `ref?`, `top_n?`, `coverage_paths?` | Classement des fichiers à risque (taille × churn Git × complexité AST × alertes × couplage × sous-couverture JaCoCo/Cobertura) + couplage logique Git (*co-change*) | Alimente `evidence/charts/debt-hotspots.png` |
| `analyze_context_signals` | Implémenté | `source_path`, `ref?`, `arch_doc_paths?`, `extra_excludes?` | Inventaire des ADR, mécanismes transverses globaux (`@ControllerAdvice`, filtres sécurité, Polly/Resilience4j), contrats OpenAPI/AsyncAPI (`API-001..004`), migrations Flyway/Liquibase/EF Core (`DB-001..004`), signaux RGPD/batch/legacy et synthèse VAP/DAT | Réduit les faux positifs et détecte le *Shared Database* |
| `analyze_vap_dat` | Implémenté | `source_path`, `ref?`, `arch_doc_paths?`, `cross_check_code?` | Extraction des cases à cocher/tableaux VAP & DAT (`.docx`/`.md`), détection des contradictions internes (`VAP-001..005`), risques obsolescence/legacy (`VAP-007`), écarts déclaratif ↔ code (`VAP-006`) et questions d'audit/CAT | Supporte les cases à cocher OOXML Word (`w14:checkbox`, `w:checkBox`, `w:sym`) |
| `discover_topology` | Implémenté | `source_path`, `ref?`, `extra_excludes?` | Topologie détectée (`single_repo_remote`, `single_repo_local`, `plain_directory`, `monorepo`, `multi_microservices`), liste `applications`, flux inter-services, `recommended_skills` | Supporte un dossier parent multi-dépôts ou un manifeste `spec-workspace.yml`/`.json` |
| `extract_spec_surfaces` | Implémenté | `source_path`, `ref?`, `max_items_per_category?` | Surfaces fonctionnelles/techniques géolocalisées (`endpoints`, `data_models`, `messaging_and_events`, `scheduled_and_async_jobs`, `config_properties`, `security_boundaries`, `business_rules_hints`) | Extraction déterministe Tree-sitter Java/C# + Python/TS/SQL/YAML/`.properties` (clés seulement, jamais les valeurs) |
| `kafka_flow_graph` | Implémenté | `source_path`, `ref?`, `output_dir?`, `render_png?`, `extra_excludes?`, `focus_services?`, `topic_prefix?`, `group?` (`auto`/`prefix`/`groups`/`none`), `trace_topic?`, `hide_internal?` | `services[]` (`node_type`, `serializers`, `produces`, `consumes`, `consumer_groups`, `database`), `topics[]` (`role`, `is_internal`, `partition_keys`, `missing_partition_key`), `edges[]`, `method_links[]` (liens précis méthode `OBSERVED`), `topology_graph` (nœuds `CONSUMER_GROUP` de 1er ordre), `events[]` (`.avsc`/`.proto`/AsyncAPI), `client_settings` (`clients[]`, `findings[]`, `summary`), `trace?`, `mermaid` | Résolution YAML Spring multi-documents/profils + interpolations composées ; `group=groups` rend les nœuds `CONSUMER_GROUP` (`DEPLOYS`/`CONSUMES`/`PRODUCES`) ; `trace` suit prioritairement `method_links` (`OBSERVED`) |
| `kafka_landscape` | Implémenté | `sources[]`, `output_dir?`, `formats?` (`json`, `md`, `html`, `docx`, `dot`), `extra_excludes?`, `discover?`, `summary_only?`, `trace_topic?`, `cluster_snapshot_path?` | `summary`, `repositories[]`, `topics[]` (`role`, `runtime?` si fusion cluster), `consumer_groups[]`, `applications[]`, `method_links[]`, `topology_graph`, `findings[]` (`KL-GROUP-SHARED-TOPIC`, `KL-UNUSED-DLT`, `KL-ORPHAN-GROUP`, `KL-MESSAGE-CONTRACT-MISMATCH`, `KL-MISSING-PARTITION-KEY`, `KL-UNLINKED-APPLICATION`, `KL-BROKER-ONLY-TOPIC`, `KL-HIGH-LAG`), `client_settings` (paramétrage des clients et constats `KC-*`), `orphans`, `trace?`, `mermaid` ; HTML offline avec graphe SVG interactif, inspecteur clic-nœud & surlignage trace ; Word avec le même graphe en images | Fusion hybride *code × broker* optionnelle (`cluster_snapshot_path`) qualifiant les arêtes `CONSUMES` en `OBSERVED` ; découverte récursive `.git` ou manifestes build / `.sln` (4 niveaux) |
| `data_model_graph` | Implémenté | `source_path`, `ref?`, `output_dir?`, `extra_excludes?`, `summary_only?` | `summary`, `entities[]` (attributs, clés, relations, preuve `fichier:ligne`), `schemas[]`, `mismatches[]`, `limits[]`, `diagrams[]` (`erDiagram`) | JPA/Hibernate et EF Core, sans compilation. Comparé aux scripts SQL et `ModelSnapshot`. Liquibase, Dapper, JDBC, MyBatis et NHibernate non lus |
| `commit_impact` | Implémenté | `source_path` (dépôt Git local), `commit?` (`HEAD`), `base?` (premier parent ; arbre vide pour un commit racine), `max_depth?` (3, 1–10), `max_items?` (200), `extra_excludes?` | `commit`, `base`, `base_rule`, `merge_commit`, `summary`, `changed_files[]` (`path`, `status`, `component`, `analyzed`, `reason?`), `changed_symbols[]` (`symbol`, `kind`, `file`, `lines`, `state` `added`/`modified`/`deleted`), `components[]` (`name`, `path`, `role`, `identity`, `verdict` `modified`/`impacted`/`possibly_impacted`/`no_dependency_found`, `impacted[]` (`symbol`, `depth`, `via`, `relation`, `site`, `test`), `possible[]` (`site`, `code`, `reason`, `matches`), `unresolved_calls`, `note?`), `coverage{call_graph_complete, reasons, calls{total, resolved, external, external_chain, unresolved}, resolved_ratio, unresolved_by_reason, depth_limit_reached, not_followed}` | Graphe d'appels polyglotte (**Java, C#, Python & TypeScript** : types déclarés, imports, `using`, `new`, appels statiques, `var`, répartition par supertypes) ; composants = `discover_topology` (monorepo à toute profondeur, `catalog-info.yaml`). Un appel non résolu n'est jamais compté comme une absence d'appelant : il devient un impact possible s'il porte le nom d'une méthode touchée. Flux Kafka/HTTP non suivis (`kafka_flow_graph`) |
| `propose_nfr_candidates` | Implémenté | `source_path`, `ref?`, `extra_excludes?`, `max_items?` (200) | `topology`, `files_scanned`, `count`, `by_type`, `from_deployment`, `truncated`, `candidates[]` (`id`, `service`, `key`, `raw_value`, `rule`, `type`, `metric`, `unit`, `threshold{comparator, value}` ou `null`, `aggregation`, `value_from_deployment`, `source`, `also_in[]`, `other_values[]`, `why`, `to_validate[]`), `note` | Seuils chiffrés de la configuration (`.properties`, `.yml`, `appsettings*.json`, `*.config` y compris transformations Octopus) mis en forme d'ENF candidates pour le bloc `nfrs`. Réglages de mécanisme (buffers WCF, pools, threads, journaux), tests et outillage (`.github/`…) exclus. Une candidate n'a ni `data_source` ni criticité : elle est validée par un responsable avant d'entrer dans le manifeste |
| `extract_nfr_specs` | Implémenté | `source_path`, `ref?`, `extra_excludes?`, `max_items?` (200) | `topology`, `declaration_files[]`, `components_declared`, `nfr_count`, `non_supervised_count`, `invalid_count`, `truncated`, `components[]` (`service`, `path`, `identity`, `status` `declared` ou `candidates_only`, `declaration`, `nfrs[]` au format `NfrSpec` + `measurement` et `config_key?`, `invalid[]`, `errors[]`, `non_supervised[]`, `config_checks[]`, `uncovered_candidates[]`), `candidates{}`, `note` | ENF déclarées dans `argos-supervision.yaml` (à côté de `catalog-info.yaml`), validées contre `NfrSpec`, chacune avec sa source. Sans `data_source` : `NON_SUPERVISED`. Une `config_key` est confrontée au seuil du dépôt. Sans déclaration, aucune ENF : les candidates restent à valider (A1.3) |
| `export_supervision_manifest` | Implémenté | `source_path`, `ref?`, `component_id?`, `extra_excludes?` | `source{repository, commit}`, `exported`, `refused`, `without_declaration[]`, `manifests[]` (`path`, `declaration`, `component_id`, `status` `exported` ou `refused`, `reasons[]`, `content_hash?`, `manifest?` au format `SupervisionManifest`, `non_supervised[]`, `config_checks[]`, `observed{service, not_declared[], declared_not_observed[]}`), `files[]`, `note` | Manifeste de chaque composant déclaré : identité de `catalog-info.yaml`, contrat et ENF de `argos-supervision.yaml`, empreinte JCS recalculée, commit Git ou empreinte du dossier. Les topics du code sont comparés, jamais ajoutés. Refus motivé si l'identité n'est pas déclarée ou si une entrée est invalide. CLI : `myarchitec supervision-manifest <source> [--out DIR] [--component ID]`, code 1 sur un refus (A1.4) |
| `read_source_slice` | Implémenté | `source_path`, `rel_path`, `start_line?` (`1`), `end_line?` (`80`), `max_lines?` (`200`, `600` au plus), `ref?` | Extrait numéroté (`excerpt`), bornes (`start_line`, `end_line`, `total_lines`, `truncated`) et `redacted_secrets_count` | Lecture bornée (≤ 600 lignes) en `IsolatedWorkspace`, blocage *path traversal* (`PATH_OUTSIDE_SCOPE`) et masquage automatique des secrets pour les agents HTTP distants |
| `search_code` | Implémenté | `source_path`, `terms[]` (1 à 10 textes exacts), `path_contains?`, `include_tests?` (`false`), `context?` (0 à 5 lignes), `limit?` (`40`), `cursor?`, `ref?` | `total`, `files`, `matches[]` (`path`, `line`, `text`), `next_cursor` | Casse ignorée, pas d'expression rationnelle, secrets masqués |
| `get_reading_plan` | Implémenté | `source_path`, `output_dir?`, `limit?` (`10`), `cursor?`, `include_done?`, `ref?` | `coverage`, `next[]` (`kind`, `subject`, `read[]`, `done`), `what_to_explain`, `stale_notes[]`, `requirements_without_evidence`, `next_cursor` | Avec `output_dir`, écarte ce que `code-notes.json` explique déjà. Voir [`lecture-du-code.md`](lecture-du-code.md) |
| `get_story_brief` | Implémenté | `source_path`, `output_dir`, `application?`, `limit?` (`25`), `cursor?`, `ref?` | `parts[]`, `exchanges[]` (`from`, `to`, `what`, `sends[]`, `receives[]`), `notes[]`, `chapters_to_write`, `chapters_written`, `outdated_evidence[]`, `how_to_write`, `format`, `next_cursor` | À appeler quand le plan de lecture est couvert. `application` est obligatoire si la source en contient plusieurs. Voir [`lecture-du-code.md`](lecture-du-code.md) |
| `system_landscape` | Implémenté | `sources[]`, `output_dir?`, `formats?` (`json`, `md`, `mmd`, `html`, `docx`), `extra_excludes?`, `discover?`, `summary_only?` | Cartographie multi-dépôts généralisée : applications, flux Kafka, appels HTTP/REST, bases et tables partagées (`SL-SHARED-DB`), relations Backstage `catalog-info.yaml` (`SL-UNDECLARED-DEP`), dépôt dont les flux Kafka n'ont pas pu être lus (`SL-KAFKA-UNREAD`), diagramme Mermaid ; HTML hors ligne et Word avec graphe des dépendances | Lecture seule multi-dépôts |

---

## 3. Serveur 2 : `myarchitec-tools-mcp` (Exécution isolée)

- **Permission :** `isolated_exec` (**désactivé par défaut**, nécessite le flag `--allow-exec` au lancement du serveur et une politique d'exécution autorisant l'outil demandé).
- **Garantie d'intégrité :** Toute exécution s'effectue dans un `IsolatedWorkspace` (`git worktree --detach` ou copie filtrée temporaire) avec timeout borné et masquage automatique des secrets sur `stdout`/`stderr` et artefacts bruts.
- **Entrypoint :** `myarchitec-tools-mcp [--allow-exec]` (`python -m myarchitec.tools_mcp`).

### Outils exposés

| Outil | Statut | Entrées principales | Sortie principale | Limites / Notes |
|---|---|---|---|---|
| `server_info` | Implémenté | Aucune | Nom, version, `allow_exec`, adaptateurs (`gitleaks`, `semgrep`, `trivy`, `ArchUnit`, `NetArchTest`, `syft`, `osv-scanner`, `hadolint`, `trufflehog`) | Indique si l'exécution est autorisée |
| `list_available_tools` | Implémenté | Aucune | Liste des binaires détectés (`git`, `gitleaks`, `trufflehog`, `semgrep`, `trivy`, `osv-scanner`, `syft`, `hadolint`, `mvn`, `gradle`, `dotnet`, `mmdc`, `soffice`) + versions et disponibilité | Lecture seule sur l'environnement hôte |
| `run_static_analysis` | Implémenté | `source_path`, `ref?`, `output_dir`, `tools[]`, `timeout_sec?` | Alertes normalisées + SBOM CycloneDX (`syft`) + artefacts expurgés dans `evidence/tools/` | Adaptateurs : `gitleaks` (+ fallback Python), `semgrep`, `trivy`, `osv-scanner`, `syft`, `hadolint`, `trufflehog` (ou `"all"`) |
| `run_architecture_rules` | Implémenté | `source_path`, `ref?`, `output_dir`, `stack`, `allow_build?` | Règles statiques `ARCH-001..004` + exécution `ArchUnit` / `NetArchTest`, journal commande/exit_code | L'exécution Maven/`dotnet test` exige `allow_exec` + `allow_build` |

---

## 4. Serveur 3 : `myarchitec-report-mcp` (Référentiel, preuves & livrables)

- **Permission :** `state_write_output_only` (n'écrit que dans le dossier `output_dir` désigné pour l'audit, jamais dans le dépôt source).
- **Entrypoint :** `myarchitec-report-mcp` (`python -m myarchitec.report_mcp`).

### Outils exposés

| Outil | Statut | Entrées principales | Sortie principale | Limites / Notes |
|---|---|---|---|---|
| `server_info` | Implémenté | Aucune | Nom, version, mode `state_write_output_only`, outils disponibles | — |
| `load_requirements` | Implémenté | `referential_path?`, `profiles?`, `tags?`, `gate?` | `RequirementCatalog` normalisé (`STD-001..STD-035` par défaut, jusqu'à **60 exigences** avec `profiles=["all"]`) + `available_packs` | Charge les **10 packs YAML modulaires** (`core`, `enterprise-vap`, `ai-mcp`, `supply-chain-nis2`, `frontend-rgaa`, `finops-greenit`, `multitenant-sovereignty`, `release-ops`, `banking-dora`, `healthcare-hds`) ou Markdown/JSON/YAML/CSV |
| `record_audit_evidence` | Implémenté | `output_dir`, `source_path?`, `evidence` | `EvidenceRecord` validé, masqué (`redaction.py`) et persisté | Vérifie que le fichier et les lignes existent réellement |
| `get_audit_evidence` | Implémenté | `output_dir`, `evidence_id?`, `evidence_type?`, `path_contains?`, `req_id?`, `rule_id?`, `cursor?`, `limit?` | Liste paginée (`items`, `total`, `next_cursor`, `has_more`) ou détail des `EvidenceRecord` archivés | Filtres croisés sur exigence `STD-*` et règle métier `RG-*` |
| `validate_audit_results` | Implémenté | `audit_results_path`, `source_path?`, `output_dir?` | Rapport QA Phase 8 (`valid: bool`, erreurs bloquantes, `recalculated_summary`) | Bloque sur secret en clair, preuve invalide ou invariant violé |
| `generate_audit_report` | Implémenté | `audit_results_path`, `output_dir`, `formats[]` (`docx`, `md`, `html`), `baseline_results_path?`, `audience?` (`full`\|`executive`) | Graphiques analytiques PNG (`evidence/charts/`), `.docx` (13 sections ou synthèse exécutive CODIR/CAT), `architecture-overview.md` et `audit-dashboard.html` offline | Refuse de livrer si `validate_audit_results` échoue |
| `compare_audits` | Implémenté | `baseline_results_path`, `current_results_path` | Différence exigence par exigence, constats résolus/nouveaux/persistants | Distingue évolution réelle vs changement de référentiel/périmètre |
| `import_sarif` | Implémenté | `sarif_path`, `output_dir`, `audit_id?` | Normalisation SARIF 2.1.0 (CodeQL, Roslyn, SpotBugs, Semgrep, Trivy, Checkov), masquage secrets + preuve `EV-SARIF-*` | Consigne les alertes CI existantes sans build local |
| `import_kafka_crosscheck` | Implémenté | `crosscheck_path`, `output_dir`, `source_path?`, `audit_id?` | Résultat `kafka_topology_crosscheck` de Kex → preuve `EV-KAFKA-CROSSCHECK` et constats candidats (groupe jamais vu, topic produit vide, topic absent, groupe non déclaré), preuves relues dans le code ; verdicts partiels ignorés | Un relevé partiel ne prouve pas une absence : rien n'est conclu hors d'un relevé complet |
| `bootstrap_audit` | Implémenté | `source_path`, `output_dir`, `ref?`, `referential_path?`, `profiles?`, `tags?`, `gate?`, `arch_doc_paths?`, `run_tools?`, `keep_previous?` (`true` : reprend les saisies de l'audit présent) | Pré-collecte Phases 1–3 + heuristiques + VAP/DAT, `audit-manifest.json`, `audit-results.json` initialisé (avec notifications de progression MCP) | `profiles="auto"` active les packs thématiques adaptés au dépôt |
| `run_pre_audit` | Implémenté | `source_path`, `output_dir`, `ref?`, `profiles?`, `formats?`, `audience?`, `include_dat?`, `run_tools?` | Enchaîne en 1 appel `bootstrap_audit`, `export_review_sheet`, `generate_audit_report` (`.docx`/`.html`/`.md`) et optionnellement `generate_dat` + `report_urls` si `--serve-reports` est actif | Point d'entrée clé en main avec notifications de progression MCP |
| `upsert_finding` | Implémenté | `audit_results_path`, `finding`, `source_path?` | Constat validé/masqué + `summary` recalculé | Vérifie les preuves verbatim si `source_path` fourni |
| `set_compliance_status` | Implémenté | `audit_results_path`, `req_id`, `status`, `confidence`, `justification` | Entrée de matrice mise à jour + `summary` recalculé | Applique les invariants v1.2 |
| `upsert_risk` / `upsert_remediation_action` | Implémenté | `audit_results_path`, `risk` \| `action` | Risque ou action P0–P3 validé et persisté | Auto-numérotation `R-NNN` / `ACT-NNN`. Une entrée de l'auditeur (`origin: auditor`) remplace la proposition de l'outil de même identifiant ou portant sur les mêmes constats |
| `set_human_review` | Implémenté | `audit_results_path`, `target_type`, `target_id`, `status` | Statut revue humaine (`validated`\|`contested`\|`waived`) + recalcul plafond | Lève le plafond critique si `waived` avec motif |
| `export_review_sheet` | Implémenté | `audit_results_path`, `output_path?`, `include_all_findings?` | Fiche YAML `human-review.yml` des constats prioritaires & exigences non vérifiables | Simplifie la validation hors LLM |
| `apply_human_review` | Implémenté | `audit_results_path`, `review_sheet_path`, `regenerate_report?` | Décisions importées, `summary` recalculé, `.docx`/`.md` regénérés | — |
| `validate_and_render_specs` | Implémenté | `output_dir`, `source_path?`, `spec_data?`, `audit_results_path?`, `verify_references?`, `generate_docx?`, `require_instructed?` | Valide `01`/`02`/`03-*.md`, vérifie chaque citation `fichier:lignes`, produit `spec-traceability.json` (`schemas/spec-traceability.schema.json`) et le Word + figures PNG | Bloque sur référence introuvable, section manquante, secret en clair, ID `FEAT`/`UC`/`RG`/`NFR` en double, `FEAT`/`UC`/`RG` sans preuve de code (ou prouvé par la seule documentation) et spécification fonctionnelle vide ; avec `require_instructed`, aussi sur un brouillon |
| `generate_spec_report` | Implémenté | `output_dir`, `project_name?`, `audit_results_path?`, `include_audit_diagrams?` | Document Word `specifications-<slug>-<date>.docx`, `figures/*.png` et `specs-dashboard.html` | Intègre le rendu PNG natif des diagrammes Mermaid et la traçabilité |
| `record_code_notes` | Implémenté | `source_path`, `output_dir`, `notes[]` (1 à 40), `reader?`, `ref?` | `accepted[]`, `refused[]` (avec motif), `total`, `coverage`, `next[]` | Refuse une note dont l'extrait n'est pas dans les lignes citées, ou qui contient un secret. Ne valide jamais : la relecture se fait par `myarchitec code-notes --validate`. Voir [`lecture-du-code.md`](lecture-du-code.md) |
| `record_application_story` | Implémenté | `source_path`, `output_dir`, `chapters` (`essentiel`, `parcours`, `concepts`, `choix`, `fragilites`, `evolutions`), `application?`, `author?`, `ref?` | `accepted[]`, `refused[]` (avec motif), `advice[]`, `missing[]`, `path` | Refuse un paragraphe sans preuve, une liste, un tableau ou un secret. Une étape entre deux parties sans lien détecté est gardée et marquée « lien non confirmé » |
| `generate_application_dossier` | Implémenté | `source_path`, `output_dir`, `ref?` | `applications[]` (`name`, `repositories`, `links`, `story`, `files`), `standalone_repositories[]`, `next_step?` | Regroupe les dépôts reliés par HTTP, Kafka ou une base commune ; `myarchitec.applications.yml` corrige le regroupement |
| `generate_daa` | Implémenté | `source_path`, `output_dir`, `ref?`, `project_name?`, `extra_excludes?`, `formats?` (`md`, `json`, `docx`, `html`) | `generated_files` (`daa.html`, `daa.md`, `daa-knowledge.json`, `daa.docx`), `summary` | Déterministe, sans LLM ; une section sans matière n'est pas écrite, l'inconnue devient une question avec destinataire |
| `generate_dex` | Implémenté | `source_path`, `output_dir`, `ref?`, `project_name?`, `data_path?`, `extra_excludes?`, `formats?` (`md`, `json`, `docx`, `html`) | `generated_files` (`dex.html`, `dex.docx`, `dex.md`, `dex-knowledge.json`, modèle `myarchitec.dex.yml` si absent), `summary` (note, verdict, points bloquants) | Déterministe, sans LLM ; refuse un secret dans les données déclarées. Voir [`docs/dossier-exploitation.md`](./dossier-exploitation.md) |
| `build_project_dossier` | Implémenté | `output_dir`, `specs_dir?`, `audit_results_path?`, `project_name?`, `convert_pdf?`, `audience?` | Consolide Audit + Spécifications (`.docx` complets ou synthèse CODIR/CAT, `audit-dashboard.html` à onglets, `dossier-index.md`) | Vérifie la cohérence de nommage et commit inter-livrables |
| `bootstrap_spec_workspace` | Implémenté | `source_path`, `output_dir`, `ref?`, `audit_results_path?`, `render_initial_docs?` | Pré-collecte topologie + surfaces et écrit `work/spec-data.draft.json` pré-rempli (preuves `path:lignes` réelles) | Réduit la rédaction LLM à l'enrichissement métier ; `render_initial_docs=True` produit directement les 3 docs + `.docx` |
| `export_spec_artifacts` | Implémenté | `output_dir`, `source_path?`, `formats[]` (`openapi`, `structurizr`, `calm`, `techdocs`), `project_name?`, `ref?` | Exporte `openapi-inferred.yaml` (OpenAPI 3.1.0), `workspace.dsl` (Structurizr DSL C4 + section `decisions`), `calm-architecture.json` (FINOS CALM + validation `CALM-PAT-001..003`), ADR MADR (`.md`) et/ou Backstage TechDocs (`mkdocs.yml` + `docs/index.md`) | Exploite `work/` / AKM v2 existant ou collecte depuis `source_path`, avec contrôle anti-secrets |
| `get_review_queue` | Implémenté | `audit_results_path`, `limit?`, `cursor?` | File d'instruction priorisée (bloquantes CAT, exigences non vérifiables, indices `F-AUTO-*`) | Facilite l'arbitrage humain interactif |
| `export_remediation_issues` | Implémenté | `audit_results_path`, `fmt?` (`jira-csv`\|`csv`\|`github-md`), `output_path?`, `priorities?`, `quick_wins_only?` | Exporte le plan de remédiation P0–P3 vers Jira CSV, CSV générique ou GitHub Issues Markdown (+ `report_urls`) | — |
| `generate_dat` | Implémenté | `source_path`, `output_dir`, `ref?`, `formats?`, `octopus_url?`, `octopus_api_key?` | Génère le DAT arc42 (`dat-knowledge.json`, `dat.md`, `dat.docx`, `dat.html` avec diagrammes C4 SVG/Mermaid) + notifications de progression et `report_urls` | Voir [`docs/dat-engine.md`](./dat-engine.md) |
| `compare_dat` | Implémenté | `baseline_path`, `current_path` | Diff structuré entre deux instantanés `dat-knowledge.json` (composants, ADR, divergences) | Lecture seule sur les instantanés |
| `manage_dat_mapping` | Implémenté | `action` (`list`\|`upsert`\|`delete`), `component_id?`, `provider?`, `instance_url?`, `space_id?`, `project_id?`, `actor?`, `notes?` | Gère le registre validé des mappings composant Git ↔ fournisseur de déploiement | Configuré en `governed-only` dans Kex-anHarness |
| `review_dat_decision` | Implémenté | `dat_knowledge_path`, `kind` (`adr`\|`divergence`), `item_id`, `decision` (`validate`\|`reject`\|`ack`), `reviewer?`, `justification?` | Valide/rejette une ADR proposée ou acquitte une divergence dans `dat-knowledge.json`, puis régénère `dat.md`, `dat.docx` et `dat.html` (+ `report_urls`) | Configuré en `governed-only` dans Kex-anHarness |
| `list_audits` | Implémenté | `reports_dir?`, `cursor?`, `limit?` (`50`, max `200`) | Liste paginée (`items`, `total`, `next_cursor`, `has_more`) des audits/dossiers | Lecture seule |
| `get_audit_summary` | Implémenté | `audit_results_path` | Synthèse compacte versionnée (maturité, `score`, `score_label` et `coverage_pct` — N/S sous 60 % de couverture —, verdict CAT, top 5 risques, limitations) | Lecture seule |
| `get_component_context` | Implémenté | `output_dir`, `component_id?` | Contexte composant du graphe AKM v2 (exigences `STD-*`, règles `RG-*`, ADR, sources, `stale_count`) | Lecture seule |
| `get_business_rules` | Implémenté | `output_dir`, `domain?`, `component?`, `review_status?`, `qualification?`, `cursor?`, `limit?` | Liste paginée des règles métier `RG-*` depuis `spec-registry.json` avec provenance et limites | Lecture seule |
| `get_documentation_impact` | Implémenté | `repo_path`, `baseline_dir`, `base_ref?`, `head_ref?`, `current_audit_results_path?`, `apply_stale?`, `output_dir?` | Impact architectural & documentaire déterministe (`impact_hash`, `STALE`, `unresolved_calls`, `data_impact` : tables touchées, risques et écarts introduits, résumé Markdown PR) | Lecture seule (sauf `apply_stale` dans `output_dir`) |
| `validate_dossier_consistency` | Implémenté | `output_dir`, `source_path?`, `baseline_dir?` | Exécute les 6 contrôles de validation croisée inter-livrables (`api_vs_code`, `c4_vs_code`, `req_and_rules_vs_evidence`, `word_html_json_alignment`, `version_diff_reproducibility`, `facts_between_deliverables` : version du code, cycles, appels entre services et déploiement identiques dans l'audit, le DAA, le DAT et le DEX) | Lecture seule + progression MCP |
| `build_architecture_graph` | Implémenté | `output_dir`, `output_path?`, `migrate?`, `schema_version?` (`2.1` ou `2.0`) | Construit ou migre un dossier existant vers le graphe unifié AKM v2 (`myarchitec-graph.json`) + `report_urls` | Progression MCP |
| `get_audit_history` | Implémenté | `reports_dir?`, `project_slug?`, `include_svg?`, `cursor?`, `limit?` | Historique et tendances multi-audits paginés par projet (`improving`/`regressing`/`stable`, deltas score/P0-P1/STALE) | Lecture seule ; `include_svg=False` par défaut pour contexte LLM léger |
| `apply_batch_review` | Implémenté | `audit_results_path`, `items[]` (max `200`) | Applique un lot de décisions de revue humaine (constats, exigences, `spec_item`) et retourne `applied_count`, `errors[]` et la file mise à jour | Configuré en `governed-only` dans Kex-anHarness |

---

## 5. Serveur unifié : `myarchitec-mcp` & Transports réseau

- **Entrypoint :** `myarchitec-mcp [--profile read-only|full] [--toolsets ...]` (`python -m myarchitec.unified_mcp`) ou `myarchitec mcp [--profile read-only|full] [--toolsets ...]`.
- **Filtrage par toolsets (`--toolsets`) :** permet de réduire la surface exposée au client MCP en combinant `all` (défaut, `68` outils uniques) ou une liste séparée par virgules parmi `audit`, `specs`, `dat`, `kafka`, `argos`, `exec` (les outils socles `core` restent toujours inclus ; tout toolset inconnu est signalé dans `server_info.unknown_toolsets`).
- **Notifications de progression MCP :** les opérations longues (`bootstrap_audit`, `run_pre_audit`, `generate_audit_report`, `generate_dat`, `build_project_dossier`, `build_architecture_graph`, `get_documentation_impact`, `validate_dossier_consistency`, `system_landscape`) émettent des notifications de progression (`ctx.report_progress` / `ctx.info`) lorsque le client MCP le supporte.
- **Transports supportés :**
  - `stdio` (défaut) : JSON-RPC MCP standard pour Claude, IDE ou clients locaux.
  - `streamable-http` (`--transport streamable-http --host 0.0.0.0 --port 8090 --path /mcp`) : recommandé pour Docker Compose et **`Kex-anHarness`** (Spring AI 2 Streamable HTTP MCP Client).
  - `sse` (`--transport sse --host 0.0.0.0 --port 8090`) : compatibilité clients SSE legacy.
- **Healthcheck HTTP :** lorsqu'un transport HTTP/SSE est actif, tous les serveurs exposent `GET /health` retournant `{"status": "ok", ...}` (toujours public pour les sondes Docker).
- **Authentification Bearer (`--auth-token` / `MYARCHITEC_MCP_AUTH_TOKEN`) :** si défini, toutes les routes hors `GET /health` (`/mcp`, `/sse`, `/reports/*`) exigent `Authorization: Bearer <token>` (sinon HTTP `401` + `WWW-Authenticate: Bearer`).
- **Authentification OIDC (`--auth-mode oidc` / `MYARCHITEC_MCP_AUTH_MODE=oidc`, ARGOS A4.1) :** les mêmes routes exigent un JWT signé par le fournisseur d'identité, et le jeton statique est alors **refusé au démarrage** s'il est aussi défini (deux modes exclusifs, pas de repli). Réglages : `--oidc-issuer` / `MYARCHITEC_MCP_OIDC_ISSUER` (comparé tel quel au claim `iss`, obligatoire), `--oidc-audience` / `MYARCHITEC_MCP_OIDC_AUDIENCE` (dans `aud`, obligatoire), `--oidc-scope` / `MYARCHITEC_MCP_OIDC_SCOPE` (défaut `myarchitec.read`, lu dans `scope` ou `scp` ; vide pour n'en exiger aucune), `--oidc-jwks-uri` / `MYARCHITEC_MCP_OIDC_JWKS_URI` (facultatif : sinon découvert par `<émetteur>/.well-known/openid-configuration` au premier appel). Algorithmes asymétriques seulement (`RS256`, `ES256`, `PS256`). Réponses : `401` (`error="invalid_token"`) pour un jeton absent, expiré, d'un autre émetteur ou d'une autre audience ; `403` (`error="insufficient_scope"`) si la portée manque ; `503` si les clés du fournisseur sont illisibles. MyArchitect n'est que serveur de ressources : un client (Kex) obtient son jeton par `client_credentials` auprès du fournisseur.
- **Serveur de livrables (`/reports/`, option `--serve-reports <dir>`) :** expose une galerie multi-projets HTML et sert en lecture seule les fichiers `.html`, `.docx`, `.md`, `.json`, `.png`, `.svg`, `.pdf`, `.yml`, `.yaml`, `.csv`, `.mmd`, `.dsl`, `.txt` de `audit-output/` (`audit-dashboard.html`, `dat.html`, `workspace.dsl`, `calm.json`, diagrammes Mermaid, graphiques) avec protection stricte contre le *path traversal* et en-têtes `X-Content-Type-Options`, `X-Frame-Options: SAMEORIGIN` et `Referrer-Policy: no-referrer`. Lorsque `--serve-reports` est actif, les outils de rendu retournent directement les URLs prêtes à cliquer dans le champ `report_urls` et les Resources dynamiques `myarchitec://audits/*` / `myarchitec://dossiers/*` résolvent ce répertoire automatiquement.
- **Portail Web Studio (`myarchitec ui`) :** lanceur local guidé (wizard 3 étapes, onglet **Auto-DAT**, palette **`Ctrl+K`**, suivi temps réel des jobs, prévisualisation des packs auto, galerie multi-projets et comparateur d'audits/DAT).
- Regroupe en un seul serveur les outils de `repo_mcp`, `tools_mcp` (`allow_exec=True` uniquement avec `--profile full` ou `--allow-exec`) et `report_mcp`.

---

## 6. Resources (`12` + `5` templates) et Prompts (`11`) MCP natifs (`myarchitec-mcp` & `myarchitec-report-mcp`)

| Type | Identifiant / URI | Rôle |
|---|---|---|
| **Resource** | `myarchitec://skill/software-architecture-audit` | Instructions complètes d'orchestration (`SKILL.md`) |
| **Resource** | `myarchitec://skill/software-specification-discovery` | Instructions maîtresses de découverte & rédaction de spécifications |
| **Resource** | `myarchitec://referential/standard` | Référentiel par défaut `STD-001` à `STD-035` |
| **Resource** | `myarchitec://referential/packs` | Métadonnées des 10 packs YAML modulaires (60 exigences dont DORA & HDS, tags, portes CAT) |
| **Resource** | `myarchitec://heuristics/detection` | Patterns de détection par stack |
| **Resource** | `myarchitec://schemas/audit-results` | JSON Schema canonique `v1.2` (`audit-results.schema.json`) |
| **Resource** | `myarchitec://schemas/dat-knowledge` | JSON Schema du modèle Auto-DAT (`dat-knowledge.schema.json`) |
| **Resource** | `myarchitec://schemas/supervision-manifest` | JSON Schema du manifeste de supervision Argos (`supervision-manifest.schema.json`) |
| **Resource** | `myarchitec://schemas/myarchitec-graph` | JSON Schema canonique AKM v2 (`myarchitec-graph.schema.json`) |
| **Resource** | `myarchitec://schemas/spec-registry` | JSON Schema du registre typé des spécifications (`spec-registry.schema.json`) |
| **Resource** | `myarchitec://templates/dat-arc42` | Gabarit Handlebars arc42 utilisé par `generate_dat` |
| **Resource** | `kex://skills` (+ `skill://{name}/SKILL.md`) | Catalogue natif Kex Agent Skills (14 compétences calibrées `<= 3 000` car. avec SHA-256) |
| **Template** | `myarchitec://audits/{audit_id}` | Lecture directe d'un `audit-results.json` par ID ou slug |
| **Template** | `myarchitec://dossiers/{dossier_id}/graph` | Lecture directe du graphe AKM v2 (`myarchitec-graph.json`) d'un dossier |
| **Template** | `myarchitec://dossiers/{dossier_id}/spec-registry` | Lecture directe du registre typé (`spec-registry.json`) d'un dossier |
| **Template** | `myarchitec://standards/{version}` | Consultation d'un référentiel ou pack YAML par version/nom |
| **Prompt** | `audit-readonly` | Guide pas-à-pas pour un audit complet en lecture seule |
| **Prompt** | `audit-full` | Guide pas-à-pas incluant `gitleaks`, `semgrep`, `trivy` et règles d'architecture |
| **Prompt** | `audit-compare` | Guide de comparaison entre deux audits (`compare_audits`) |
| **Prompt** | `spec-discovery` | Guide pas-à-pas pour produire les spécifications `01`/`02`/`03` + Word |
| **Prompt** | `dat-generate` | Guide pas-à-pas pour générer et vérifier un DAT arc42 (`generate_dat`) |
| **Prompt** | `dat-review-divergences` | Guide d'instruction des divergences et ADR proposées (`review_dat_decision`) |
| **Prompt** | `kafka-and-argos-review` | Guide de revue transverse Kafka (`kafka_landscape`) et supervision Argos (`export_supervision_manifest`) |
| **Prompt** | `explain-audit` | Explication pédagogique des résultats et écarts d'un audit selon l'audience (technique / CODIR) |
| **Prompt** | `prepare-architecture-review` | Préparation d'une synthèse décisionnelle prête pour comité d'architecture (CAT) |
| **Prompt** | `architecture-impact-review` | Analyse d'impact architectural et documentaire (`STALE`) d'une PR ou release |
| **Prompt** | `system-landscape-review` | Cartographie multi-dépôts (`system_landscape`) : flux Kafka, REST, BDD partagées (`SL-SHARED-DB`) et Backstage |
