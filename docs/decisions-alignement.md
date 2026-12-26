# Décisions d'alignement — Spécification, Découverte & Industrialisation

**Version :** 1.2  
**Date :** 2026-12-07  
**Références :** [parcours-utilisation.md](./parcours-utilisation.md) · [audit.md](./audit.md) · [specification-discovery.md](./specification-discovery.md) · [mcp-contracts.md](./mcp-contracts.md) · [SKILL.md](../skills/software-architecture-audit/SKILL.md) · [Spec SKILL.md](../skills/software-specification-discovery/SKILL.md)

Ce document formalise les arbitrages pris pour résoudre les écarts entre la spécification de gouvernance (`docs/audit.md`) et le skill d'exécution initial (`skills/software-architecture-audit/SKILL.md`).

---

## 1. Orchestration et interface MCP

- **Décision :** Le `SKILL.md` devient un orchestrateur léger qui s'appuie en priorité sur trois serveurs MCP modulaires séparés par niveau de privilège :
  1. `myarchitec-repo-mcp` (`read_only`) : lecture, inventaire, graphes, cartographie, heuristiques statiques.
  2. `myarchitec-tools-mcp` (`isolated_exec`) : exécution isolée d'outils externes (`gitleaks`, `semgrep`, `trivy`, `ArchUnit`, `NetArchTest`), **désactivée par défaut** et activable uniquement via `--allow-exec`.
  3. `myarchitec-report-mcp` (`state_write_output_only`) : chargement de référentiels, gestion des preuves, validation QA et génération `.docx` / `.md` dans `audit-output/`.
- **Mode dégradé :** Si un outil externe est absent ou si l'exécution n'est pas autorisée, l'audit bascule sur l'analyse statique Python en lecture seule et consigne explicitement la limite dans le manifeste et le rapport.

---

## 2. Périmètre langages V1

- **Décision :** **Java** (Spring Boot, Maven/Gradle) et **.NET** (ASP.NET Core, `.sln`/`.csproj`) sont prioritaires en V1.
- **Extensibilité :** Les parseurs d'inventaire, graphes et heuristiques sont organisés par adaptateurs afin de pouvoir ajouter Node/TypeScript ou Python en V2 sans modifier le noyau d'audit ni le schéma JSON.

---

## 3. Outils externes V1

- **Décision :** Les connecteurs prioritaires en V1 sont :
  - **Secrets :** `gitleaks` (avec scanner Python regex + entropie intégré en fallback).
  - **SAST :** `semgrep`.
  - **Vulnérabilités / conteneurs / dépendances :** `trivy`.
  - **Règles d'architecture Java :** `ArchUnit` (si compilation/test autorisé) + analyse statique des imports.
  - **Règles d'architecture .NET :** `NetArchTest` (si compilation/test autorisé) + analyse statique des `ProjectReference` / namespaces.

---

## 4. Schéma unifié `audit-results` v1.2 et taxonomie

- **Décision :** Unification vers `schemas/audit-results.schema.json` (`schema_version = "1.2"`).
- **Enums normalisés en anglais dans le JSON** pour l'interopérabilité machine-readable :
  - `ComplianceStatus` : `compliant`, `partially_compliant`, `non_compliant`, `not_verifiable`, `not_applicable`
  - `FindingStatus` : `non_compliant`, `partially_compliant`, `observation`
  - `Severity` : `critical`, `high`, `medium`, `low`, `info`
  - `Confidence` : `high`, `medium`, `low`
  - `InfoLevel` : `fact`, `deduction`, `hypothesis`
  - `HumanReviewStatus` : `pending`, `validated`, `contested`, `waived`
- **Traduction française officielle :** Centralisée dans `myarchitec.common.labels` pour le rendu `.docx` et `.md`.
- **Invariants appliqués par code (Pydantic + JSON Schema + QA) :**
  - Un constat `critical` avec `confidence == low` est interdit.
  - Les statuts `not_verifiable` et `not_applicable` exigent une justification écrite non vide.
  - Les statuts `non_compliant` et `partially_compliant` dans la matrice de conformité exigent au moins un `finding_id` lié.
  - Chaque constat inclut un bloc `human_review` permettant la validation, contestation ou dérogation (`waived` avec motif et date d'expiration optionnelle).

---

## 5. Indicateurs et score de maturité

- **Décision :** Conserver les deux approches complémentaires :
  1. **Répartition complète et non biaisée** (nombre et pourcentage pour chacun des 5 statuts, sans jamais masquer `not_verifiable`).
  2. **Score de maturité 0–100 transparent** calculé automatiquement par `compute_maturity()` :
     - Points par exigence évaluable (hors `not_applicable` et `not_verifiable`) : `compliant = 1.0`, `partially_compliant = 0.5`, `non_compliant = 0.0`.
     - Formule : `score = round(100 * sum_points / evaluable_count, 1)`.
     - Niveaux : `< 40` (`low` / Faible), `40–69.9` (`medium` / Moyenne), `70–89.9` (`good` / Bonne), `>= 90` (`high` / Élevée).
     - `is_indicative = True` si le taux de `not_verifiable` sur les exigences applicables dépasse `25 %` (ou si aucune exigence n'est évaluable).
     - **Plafond :** tout constat `critical` ouvert (i.e. dont `human_review.status != "waived"`) plafonne le niveau de maturité à `medium` (Moyenne).

---

## 6. Structure du rapport Word et phases d'exécution

- **Décision rapport Word :** 13 sections unifiées générées depuis un template `.docx` versionné (`templates/`) et `audit-results.json` :
  1. Page de garde
  2. Synthèse exécutive (incluant points forts, indicateurs, top 5 risques, arbitrages attendus)
  3. Périmètre, méthodologie et limites
  4. Cartographie technique (présentation applicative & stack)
  5. Architecture existante (diagrammes C4/flux légendés)
  6. Analyse détaillée par domaine
  7. Sécurité, résilience et exploitabilité
  8. Matrice de conformité complète
  9. Registre des constats (`F-001…` avec statut de revue humaine)
  10. Analyse des risques
  11. Architecture cible et recommandations
  12. Plan de remédiation P0–P3
  13. Annexes (A : manifeste & échantillonnage, B : outils & versions, C : index des preuves, D : contrôle QA & historique revue humaine)
- **Décision phases :** Les phases combinées intègrent à la fois la **vérification QA automatisée** (avant remise pour revue) et le **jalon de revue contradictoire humaine** (validation/contestation/dérogation avant livraison finale).

---

## 7. Extension `Software Specification Discovery`, Design System unifié & interopérabilité SI

- **Topologies universelles (`topology.py` & `spec_surfaces.py`) :** prise en charge en lecture seule des 5 topologies (`single_repo_remote`, `single_repo_local`, `plain_directory`, `monorepo`, `multi_microservices` via répertoire parent multi-dépôts ou manifeste `spec-workspace.yml`/`.json`) et des 6 skills spécialisés (`spec-functional-analyst`, `spec-api-events-analyst`, `spec-data-analyst`, `spec-java-spring`, `spec-dotnet`, `spec-polyglot-web-python`).
- **Bootstrap & validation bloquante :** `bootstrap_spec_workspace` pré-remplit `work/spec-data.draft.json` avec des citations `fichier:lignes` réelles ; `validate_and_render_specs` valide `spec-traceability.json` contre `schemas/spec-traceability.schema.json` (`SpecTraceability`) et bloque toute fuite de secret (`SECRET_EXPOSURE_BLOCKED`). `Finding.impacted_features` relie optionnellement les constats d'audit aux fonctionnalités `FEAT-*`.
- **Design System unique & portail HTML consolidé :** `visual_theme.py` (`240 DPI`, palette unique) et `docx_theme.py` unifient les rapports `.docx` d'audit et de spécifications (`specifications-<slug>-<date>.docx`, rendu PNG natif des diagrammes Mermaid, sections Paysage compactées). `html_dashboard.py` fusionne Audit et Spécifications dans `audit-dashboard.html` par onglets et génère `specs-dashboard.html` en mode autonome. `build_project_dossier` (`myarchitec dossier`) aligne les slugs/commits et produit `dossier-index.md`.
- **Charte des schémas :** `visual_theme.ROLES` donne une couleur par rôle (application, composant, plateforme, base, topic, cycle), réservée à ce rôle ; vert, ambre et rouge d'état ne servent qu'à l'audit. Le trait dit la provenance : plein pour un lien déclaré ou observé, pointillé pour un lien déduit. Tout schéma passe par `daa/figures.py` (`render_diagram`, `render_split`), en PNG pour Word et en SVG pour le HTML, où chaque couleur est une variable CSS que `dark_figures_css` redéfinit. Les figures des spécifications (`spec_figures.py`, Mermaid compris), le flux Kafka d'un dépôt et le paysage système l'utilisent aussi ; `landscape_page.py` porte le style commun aux pages Kafka et système.
- **Figures d'audit :** `audit_figures.py` décide ce que dit chaque figure (titre, groupes, lignes) ; `charts.py` la dessine en PNG pour Word et `audit_cards.py` en HTML pour le tableau de bord. Les deux ne peuvent donc pas se contredire.
- **Interopérabilité SI :** `spec_exporters.py` exporte OpenAPI `3.1.0` inféré (`openapi-inferred.yaml`) et Structurizr DSL C4 (`workspace.dsl`).

---

## 8. Isolation stricte des dépendances & licences (sidecar Repowise `AGPL-3.0-or-later`)

- **Décision licence :** le cœur `myarchitec` est sous licence **AGPL-3.0-only** (Apache-2.0 jusqu'à la version 0.8.0) et n'embarque ni `repowise` (`AGPL-3.0-or-later`, épinglant par ailleurs `mcp<2` incompatible avec `mcp>=2.0.0`) ni `GitNexus`.
- **Isolation opt-in :** l'intégration Repowise est déportée dans un conteneur Docker sidecar optionnel ([`compose/Dockerfile.repowise-sidecar`](../compose/Dockerfile.repowise-sidecar), [`compose/repowise-sidecar.yml`](../compose/repowise-sidecar.yml)) qui échoue au démarrage sans `REPOWISE_ACCEPT_AGPL_LICENSE=true`, copie la cible montée `:ro` vers `/work/repo` sans jamais la modifier et n'expose par défaut que les outils lecture seule (`standard,+get_dependency_path,+get_execution_flows`).

---

## 9. Arbitrages Evol 3 (AKM v2, Impact continu, Interopérabilité & Polyglotte)

- **Convention de nommage (`myarchitect` vs `myarchitec`) :** le dépôt Git reste `myarchitect` tandis que le package Python, les binaires CLI (`myarchitec`, `myarchitec-mcp`) et les URIs MCP (`myarchitec://`) conservent le nom `myarchitec` pour préserver la rétrocompatibilité.
- **Graphe canonique AKM v2 & provenance typée :** `myarchitec-graph.json` (`schemas/myarchitec-graph.schema.json`) et `spec-registry.json` (`schemas/spec-registry.schema.json`) coexistent sans rupture avec `audit-results` v1.2 et `dat-knowledge` v1.0 ; la commande `myarchitec graph migrate` migre les dossiers existants en lecture seule.
- **Surface MCP sans duplication & pagination opaque :** la surface MCP passe à **56 outils uniques**, **12 Resources (+ 4 templates dynamiques)** et **10 Prompts** ; `get_audit_evidence` est étendu (`req_id`, `rule_id`, `cursor`/`limit`) au lieu d'être dupliqué, et la pagination opaque base64url est mutualisée dans `common/pagination.py`.
- **Budget HTML offline :** l'embarquement du contexte graphe AKM v2 dans les portails HTML autonomes (`dat.html`, `audit-dashboard.html`) est borné à `<= 1,5 Mo` sans aucune dépendance CDN.
- **Polyglotte MIT, Interopérabilité SI & Packs sectoriels :** l'analyse AST et le graphe d'appels couvrent Java, C#, Python et TypeScript (extra optionnel `.[polyglot]` avec `tree-sitter-python` / `tree-sitter-typescript` sous licence MIT) ; `export_spec_artifacts` ajoute FINOS CALM (`calm-architecture.json` + `CALM-PAT-001..003`), MADR ADR et Backstage TechDocs (`mkdocs.yml`) ; deux packs sectoriels (`banking-dora` et `healthcare-hds`) portent le référentiel à **10 packs YAML / 60 exigences** (35 par défaut).
