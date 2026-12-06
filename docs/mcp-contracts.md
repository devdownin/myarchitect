# Contrats des serveurs MCP — `myarchitec`

**Version :** 1.0  
**Transport :** `stdio` (JSON-RPC MCP standard)  
**Langage :** Python 3.11+ (`mcp>=2.0` / `MCPServer`, Pydantic v2)

L'architecture MCP est découpée en **trois serveurs spécialisés** afin d'isoler strictement les opérations de lecture du code, l'exécution d'outils tiers et la production des livrables dans `audit-output/`.

---

## 1. Codes d'erreur standardisés

Toutes les erreurs applicatives retournées par les serveurs MCP suivent une structure uniforme `{ "error": { "code": "...", "message": "...", "details": {...} } }` :

| Code | Signification | Comportement attendu côté orchestrateur |
|---|---|---|
| `REPO_INACCESSIBLE` | Chemin/URL inexistant, illisible ou dossier vide | Arrêter l'audit et produire un rapport d'échec de collecte |
| `COMMIT_NOT_FOUND` | Branche, tag ou commit introuvable dans le dépôt Git | Ne jamais substituer une autre référence silencieusement |
| `EXECUTION_NOT_AUTHORIZED` | Appel à `tools_mcp` sans `--allow-exec` ou outil non autorisé | Basculer en mode statique lecture seule et consigner la limite |
| `TOOL_UNAVAILABLE` | Binaire externe absent du `PATH` ou inaccessible | Marquer le contrôle comme non exécuté ou utiliser le fallback Python |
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
| `repository_inventory` | Implémenté | `source_path`, `ref?`, `extra_excludes?` | `SourceDescriptor` (commit exact ou SHA-256 dossier), modules Maven/Gradle/`.sln`/`.csproj`, langages, frameworks, versions, CI/K8s, hotspots Git | Ne devine jamais une version absente des manifests |
| `dependency_graph` | Implémenté | `source_path`, `ref?`, `granularity?` | Nœuds, arêtes, cycles détectés (Tarjan), métriques de centralité | Couvre Java (Maven/Gradle + imports) et .NET (`ProjectReference` + namespaces) |
| `architecture_map` | Implémenté | `source_path`, `ref?`, `output_dir?` | Points d'entrée (REST, Kafka, batchs), datastores, brokers, sorties sortantes, diagrammes `.mmd` (+ `.png` si `mmdc` dispo) | Chaque élément est tracé à un fichier:ligne ou marqué hypothétique |
| `scan_heuristics` | Implémenté | `source_path`, `ref?`, `stack?` | Indices géolocalisés (`fichier`, `lignes`, `extrait masqué`, `req_ids`) issus de `heuristiques-detection.md` | Retourne des indices, jamais des constats définitifs sans lecture |

---

## 3. Serveur 2 : `myarchitec-tools-mcp` (Exécution isolée)

- **Permission :** `isolated_exec` (**désactivé par défaut**, nécessite le flag `--allow-exec` au lancement du serveur et une politique d'exécution autorisant l'outil demandé).
- **Garantie d'intégrité :** Toute exécution s'effectue dans un `IsolatedWorkspace` (`git worktree --detach` ou copie filtrée temporaire) avec timeout borné et masquage automatique des secrets sur `stdout`/`stderr` et artefacts bruts.
- **Entrypoint :** `myarchitec-tools-mcp [--allow-exec]` (`python -m myarchitec.tools_mcp`).

### Outils exposés

| Outil | Statut | Entrées principales | Sortie principale | Limites / Notes |
|---|---|---|---|---|
| `server_info` | Implémenté | Aucune | Nom, version, `allow_exec`, adaptateurs V1 (`gitleaks`, `semgrep`, `trivy`, `ArchUnit`, `NetArchTest`) | Indique si l'exécution est autorisée |
| `list_available_tools` | Implémenté | Aucune | Liste des binaires détectés (`git`, `gitleaks`, `semgrep`, `trivy`, `mvn`, `gradle`, `dotnet`, `mmdc`, `soffice`) + versions et disponibilité | Lecture seule sur l'environnement hôte |
| `run_static_analysis` | Implémenté | `source_path`, `ref?`, `output_dir`, `tools[]`, `timeout_sec?` | Liste d'alertes normalisées + artefacts expurgés dans `evidence/tools/` | Outils V1 : `gitleaks`, `semgrep`, `trivy` (+ fallback secrets Python) |
| `run_architecture_rules` | Implémenté | `source_path`, `ref?`, `output_dir`, `stack`, `allow_build?` | Règles statiques `ARCH-001..004` + exécution `ArchUnit` / `NetArchTest`, journal commande/exit_code | L'exécution Maven/`dotnet test` exige `allow_exec` + `allow_build` |

---

## 4. Serveur 3 : `myarchitec-report-mcp` (Référentiel, preuves & livrables)

- **Permission :** `state_write_output_only` (n'écrit que dans le dossier `output_dir` désigné pour l'audit, jamais dans le dépôt source).
- **Entrypoint :** `myarchitec-report-mcp` (`python -m myarchitec.report_mcp`).

### Outils exposés

| Outil | Statut | Entrées principales | Sortie principale | Limites / Notes |
|---|---|---|---|---|
| `server_info` | Implémenté | Aucune | Nom, version, mode `state_write_output_only`, outils disponibles | — |
| `load_requirements` | Implémenté | `referential_path?` | `RequirementCatalog` normalisé (`STD-001..STD-027` par défaut ou `REQ-001..`) | Supporte Markdown, JSON, YAML et CSV |
| `record_audit_evidence` | Implémenté | `output_dir`, `source_path?`, `evidence` | `EvidenceRecord` validé, masqué (`redaction.py`) et persisté | Vérifie que le fichier et les lignes existent réellement |
| `get_audit_evidence` | Implémenté | `output_dir`, `evidence_id?`, `evidence_type?`, `path_contains?` | Liste ou détail des `EvidenceRecord` archivés | — |
| `validate_audit_results` | Implémenté | `audit_results_path`, `source_path?`, `output_dir?` | Rapport QA Phase 8 (`valid: bool`, erreurs bloquantes, `recalculated_summary`) | Bloque sur secret en clair, preuve invalide ou invariant violé |
| `generate_audit_report` | Implémenté | `audit_results_path`, `output_dir`, `formats[]` (`docx`, `md`) | Chemins vers `.docx` (13 sections) et `architecture-overview.md` + contrôles | Refuse de livrer si `validate_audit_results` échoue |
| `compare_audits` | Implémenté | `baseline_results_path`, `current_results_path` | Différence exigence par exigence, constats résolus/nouveaux/persistants | Distingue évolution réelle vs changement de référentiel/périmètre |
