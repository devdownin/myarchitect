<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="site/brand/architect-dark.svg">
  <img src="site/brand/architect.svg" alt="Argos Architect" width="96">
</picture>

# ARGOS Architect (`AS-ARC`)

### Understand Your System Architecture

**De votre code source à une architecture gouvernée, prouvée et vivante — sans hallucination ni modification de vos dépôts.**

[![CI](https://github.com/devdownin/myarchitect/actions/workflows/ci.yml/badge.svg)](https://github.com/devdownin/myarchitect/actions/workflows/ci.yml)
[![Pages](https://github.com/devdownin/myarchitect/actions/workflows/static.yml/badge.svg)](https://devdownin.github.io/myarchitect/)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![GHCR](https://img.shields.io/badge/ghcr.io-myarchitect-00B4D8?logo=github&logoColor=white)](https://github.com/devdownin/myarchitect/pkgs/container/myarchitect)
[![MCP](https://img.shields.io/badge/MCP-72_outils_·_14_Skills-071B3A)](docs/mcp-contracts.md)
[![Licence : AGPL v3](https://img.shields.io/badge/License-AGPL_v3-00B4D8.svg)](LICENSE)

[Site web](https://devdownin.github.io/myarchitect/) · [Présentation](#présentation-produit) · [Capacités clés](#capacités-clés) · [Écosystème ARGOS](#écosystème-argos) · [Architecture](#vue-darchitecture) · [Démarrage rapide](#démarrage-rapide) · [Feuille de route](#feuille-de-route) · [Documentation](#documentation) · [English](README.en.md)

</div>

---

> **Argos Architect** (code `AS-ARC`) est le nom produit de **MyArchitec** au sein de la [suite ARGOS](#écosystème-argos). Le dépôt `myarchitect`, le package Python et la CLI `myarchitec`, les URIs `myarchitec://` ainsi que les images conteneur (`ghcr.io/devdownin/myarchitect`, `compagnonsdudev/myarchitect`) conservent leurs identifiants techniques.

---

## Présentation produit

**ARGOS Architect (`AS-ARC`)** est la dimension architecturale de la suite **ARGOS**. Il transforme un dépôt de code, un monorepo ou un portefeuille multi-dépôts en **spécifications traçables**, en **Dossier d'Architecture Technique vivant (Auto-DAT arc42)**, en **Dossier d'Architecture Applicative (DAA)**, en **Dossier d'Exploitation (DEX)**, en **audit de conformité Go/No-Go CAT** et en **manifestes de supervision ARGOS** — avec **zéro modification** de votre code source.

Conçu pour les architectes logiciels, Tech Leads, responsables conformité et DSI, il combine la rigueur de **l'analyse statique déterministe (sans LLM)** avec la puissance des **assistants IA via MCP et 14 Agent Skills**, sur des environnements **Java / Spring Boot / JAX-RS**, **.NET / ASP.NET Core**, **Python** et **TypeScript**.

| Sans ARGOS Architect | Avec ARGOS Architect |
|---|---|
| Documentation, DAT et DEX obsolètes dès le sprint suivant | **Documentation vivante** : détection déterministe des dérives (`STALE`) sur chaque PR |
| Audits longs, subjectifs ou difficiles à opposer en comité | **Preuves vérifiées verbatim (`fichier:lignes`)** et verdict objectif **Go/No-Go CAT** |
| Silos entre spécifications, architecture, sécurité et supervision | **Graphe unifié (AKM v2)** reliant composants, règles métier, constats, ADR et contrats ARGOS |
| Rapports bruts inexploitables hors de l'équipe technique | **Livrables prêts pour le CODIR et le CAT** : Word (`.docx`), portails HTML 100 % offline, OpenAPI 3.1, C4, FINOS CALM, Backstage TechDocs |

---

## Le défi

Dans les systèmes d'information distribués et multi-équipes, la connaissance architecturale se dégrade plus vite qu'elle n'est maintenue :

- **Les dossiers d'architecture divergent du code.** Les diagrammes C4, les flux Kafka, les modèles de données et les règles métier ne reflètent plus la réalité dès les premiers sprints.
- **Les dépendances transverses restent invisibles.** Producteurs Kafka sans consommateur, bases partagées, versions en fin de vie (EOL) ou dérives entre ORM et migrations SQL passent inaperçus jusqu'à l'incident ou au comité d'architecture.
- **La supervision ignore la conception.** Les exigences non fonctionnelles (ENF) et les contrats d'échange décrits dans les dépôts ne sont jamais traduits de manière reproductible en règles de supervision.

---

## Vision produit

**Philosophie ARGOS : Comprendre les systèmes. Anticiper les incidents. Maîtriser la complexité.**

ARGOS Architect fait du code source et des contrats déclaratifs (`catalog-info.yaml`, `argos-supervision.yaml`) la **source de vérité vérifiable** de l'architecture :

- **Comprendre avant de juger :** extraire la topologie, les domaines, les contrats d'API/événements et le modèle de données avant d'émettre le moindre constat.
- **Prouver chaque affirmation :** chaque constat, cas d'usage (`UC-*`) ou règle de gestion (`RG-*`) s'appuie sur une citation `fichier:lignes` contrôlée automatiquement et un statut explicite (`DECLARED`, `OBSERVED`, `INFERRED`, `STALE`, `CONFLICT`). L'absence de preuve n'est jamais assimilée à `CONFORME`.
- **Relier conception et exploitation :** exporter des contrats signés (manifestes RFC 8785) vers **ARGOS Supervisor** et des dossiers propres (`argos-rag-doc/v1`) vers **ARGOS RAG**, afin que l'exploitation parte des faits d'architecture.

---

## Capacités clés

### 1. Découverte de spécifications & standards SI
Extrait la connaissance enfouie dans les applications (`--with-specs`) : domaines fonctionnels (`FEAT-*`), cas d'usage (`UC-*`), rôles et permissions, règles métier (`RG-*`), machines à états, scénarios `Given/When/Then` et contrats techniques. Chaque artefact dispose d'un identifiant stable dans `spec-registry.json` et s'exporte en **OpenAPI 3.1**, **Structurizr C4 DSL**, **FINOS CALM**, **ADR MADR** et **Backstage TechDocs**, avec traçabilité vérifiée (`spec-traceability.json`).

### 2. Dossiers vivants : Auto-DAT (arc42), DAA & DEX
- **Auto-DAT (`dat.{html,docx,md}`, `dat-knowledge.json`) :** dossier arc42 réconcilié avec Kubernetes/Kustomize/Helm/Compose et Octopus Deploy (lecture seule), diagrammes C4 interactifs (zoom/pan + tiroir composant) et suivi des ADR.
- **DAA (`daa.{html,docx,md}`) :** cartographie applicative, comparaison du modèle JPA / EF Core face aux migrations SQL, table des fins de support (catalogue EOL embarqué), appels inter-services et recommandations de supervision.
- **DEX (`dex.{html,docx,md}`) :** dossier d'exploitation (`DEX-STD-001`) avec score/100 et `--fail-on-blocking`. Ce que le code ne dit pas est formulé comme question ouverte, jamais inventé.
- **Consolidation multi-dépôts :** génère un dossier applicatif unifié (1 DAA + 1 DAT + 1 DEX) couvrant plusieurs dépôts, une synthèse d'une page (`synthese.docx`), un suivi des changements (`quoi-de-neuf.docx`) et un cahier de questions (`questions.docx` / `myarchitec.answers.yml`).

### 3. Audit d'architecture & décision Go/No-Go CAT
Évalue objectivement vos systèmes sur **13 axes** (inventaire & EOL, cycles Tarjan, AST polyglotte Java/C#/Python/TS, hotspots de dette, séquences critiques, flux Kafka/RabbitMQ, sécurité, conformité VAP/DAT) avec **35 exigences par défaut** extensibles à **60 exigences** via **10 packs YAML** (`DORA`, `HDS`, `NIS2 / Supply Chain`, `RGAA`, `FinOps / GreenIT`, `AI / MCP`, `Souveraineté multi-tenant`, `Release & SRE`). Inclut revue contradictoire humaine (`human-review.yml` ou HTML/Studio) et export Jira/GitHub Issues.

### 4. Graphe AKM v2, gouvernance PR (`STALE`) & Argos Architect Studio
- **AKM v2 (`myarchitec-graph.json`, schéma v2.1) :** fédère l'ensemble des livrables et détecte les contradictions inter-documents (`validate-dossier`).
- **Gouvernance CI/CD sans LLM (`impact-pr`) :** identifie sur chaque PR les règles `RG-*`, exigences `STD-*`, sections arc42, diagrammes C4 et tables SQL devenus `STALE` (`--fail-on-regression`, `--fail-on-stale`, `--fail-on-schema-risk`).
- **Argos Architect Studio (`myarchitec ui`, port `8096`) :** interface web locale (assistant 3 étapes, onglet Auto-DAT, bureau de réponses, revue humaine par lot, tendances multi-audits, portefeuille multi-projets, palette `Ctrl+K`, assistant de configuration des clients IA).

### 5. Cartographie SI transverse & continuité ARGOS
- **Cartographie SI & Kafka (`system-landscape`, `kafka-landscape`) :** producteurs, consommateurs, `CONSUMER_GROUP` / `STREAMS_APP`, contrats Avro/Protobuf/AsyncAPI, appels HTTP/REST, RabbitMQ, bases partagées (`SL-SHARED-DB`) et dépendances Backstage ; export Word, HTML interactif, Markdown, JSON et Graphviz `.dot` ; fusion hybride code × snapshot broker (`--cluster-snapshot`) ou croisement Explorer (`import_kafka_crosscheck`).
- **Manifeste de supervision ARGOS (`supervision-manifest`, `publish-manifests`, `supervision-candidates`) :** export canonique **RFC 8785 JCS** depuis `catalog-info.yaml` + `argos-supervision.yaml`, signature Sigstore sans clé via le workflow réutilisable `supervision-manifest.yml` et publication immuable + événement Kafka.
- **Export corpus RAG (`rag-export`) :** génère un corpus Markdown nettoyé avec frontmatter canonique `argos-rag-doc/v1` et garde anti-secrets (`SECRET_EXPOSURE_BLOCKED`) prêt pour **ARGOS RAG**.

---

## Cas d'usage

- **Préparer un comité d'architecture (CAT / CODIR) sur pièces** — Lancer un audit déterministe ou assisté par IA en lecture seule (`myarchitec analyze`) pour livrer un dossier Word exécutif, un portail HTML offline et une revue humaine opposable.
- **Maintenir DAT, DAA et DEX à jour au fil des PR** — Exécuter `myarchitec impact-pr` dans GitHub Actions ou GitLab CI (sans coût LLM) pour signaler immédiatement les sections et règles métier impactées (`STALE`).
- **Cartographier un portefeuille Kafka multi-dépôts** — Analyser un répertoire de dépôts (`myarchitec kafka-landscape` / `system-landscape`) pour repérer topics orphelins, schémas divergents et bases partagées.
- **Initialiser la boucle de supervision ARGOS** — Suggérer des ENF depuis les seuils du code (`supervision-candidates`), publier le manifeste RFC 8785 vers **ARGOS Supervisor** et synchroniser les dossiers vers **ARGOS RAG**.

---

## Pourquoi ARGOS

ARGOS Architect ne remplace pas vos outils spécialisés de qualité de code, de sécurité ou de supervision (**SonarQube**, **Trivy**, **Semgrep**, **Prometheus**, **Backstage**). Il les **fédère dans un graphe d'architecture vérifié** :

- Il réutilise les standards ouverts (**Backstage `catalog-info.yaml`**, **arc42**, **C4 / Structurizr**, **OpenAPI 3.1**, **FINOS CALM**, **MADR**, **SARIF**, **MCP**).
- Il orchestre en option (`--allow-exec`) les scanners de référence (`gitleaks`, `trufflehog`, `semgrep`, `trivy`, `osv-scanner`, `syft`, `hadolint`, `ArchUnit`, `NetArchTest`) dans un workspace isolé sans modifier le dépôt cible.
- Il relie directement la conception statique à l'observation et à la supervision de la suite **ARGOS**.

### Périmètre — Ce que fait et ne fait pas ARGOS Architect (`AS-ARC`)

| ARGOS Architect (`AS-ARC`) **fait** | ARGOS Architect (`AS-ARC`) **ne fait pas** |
|---|---|
| Analyser dépôts Git, sous-dossiers de monorepo et portefeuilles **en lecture seule** (`git worktree --detach`) | Modifier votre code source ou committer des changements dans le dépôt analysé |
| Produire DAT, DAA, DEX, spécifications, audits CAT, graphes AKM v2, `kafka-landscape` et `system-landscape` | Se connecter en direct à vos brokers Kafka ou à vos serveurs Prometheus en production (rôle d'**Argos Explorer** et **Argos Supervisor**) |
| Exporter des manifestes de supervision RFC 8785 et des corpus `argos-rag-doc/v1` | Exécuter des remédiations opérationnelles ou gérer des cycles d'alertes (rôle d'**Argos Supervisor**) |
| Exposer 72 outils MCP, 12 Resources, 12 Prompts et 14 Agent Skills (avec authentification Bearer ou OIDC JWT) | Indexer des vecteurs ou fine-tuner des modèles locaux (rôle d'**Argos RAG**) |

---

## Écosystème ARGOS

ARGOS Architect est l'une des **six** applications de la [suite ARGOS](https://devdownin.github.io/Argos/), dont le but est de vérifier que ce qui tourne en production correspond à ce que l'architecture avait prévu. Chaque application fonctionne aussi de manière autonome. Voir [la présentation globale de la suite](https://github.com/devdownin/Argos/blob/main/argos.md).

| Application | Code | Rôle dans la suite | Liens |
|---|---|---|---|
| **Argos Portal** | `AS-PTL` | **Point d'entrée.** Présente la suite, héberge le socle UI et les contrats canoniques, et démarre la pile Compose | [Site](https://devdownin.github.io/Argos/) · [Dépôt](https://github.com/devdownin/Argos) |
| **Argos Architect** *(celle-ci)* | `AS-ARC` | **Conception.** Documente et audite l'architecture depuis le code, détecte les dérives `STALE` et exporte le manifeste de supervision | [Site](https://devdownin.github.io/myarchitect/) · [Dépôt](https://github.com/devdownin/myarchitect) |
| **Argos Explorer** | `AS-EXP` | **Observation.** Explore Kafka en Flink SQL, trace les flux, mesure les métriques et les expose en MCP lecture seule | [Site](https://devdownin.github.io/Kafkaexplorer/) · [Dépôt](https://github.com/devdownin/Kafkaexplorer) |
| **Argos Supervisor** | `AS-SUP` | **Supervision.** Agent IA gouverné par des humains, moteur d'enquêtes, réconciliation des manifestes et intégration **AMIS** | [Site](https://devdownin.github.io/Kex-anHarness/) · [Dépôt](https://github.com/devdownin/Kex-anHarness) |
| **Argos RAG** | `AS-RAG` | **Connaissance.** RAG documentaire local cité, fine-tuning QLoRA/DPO, passerelle OpenAI gouvernée et MCP lecture seule | [Site](https://devdownin.github.io/SpectraLLM/) · [Dépôt](https://github.com/devdownin/SpectraLLM) |
| **Argos Pocket** | `AS-PKT` | **Cockpit mobile SRE.** Client natif Android 15+ pour Argos Supervisor (REST & A2A v1.0) | [Site](https://devdownin.github.io/kex-pocket/) · [Dépôt](https://github.com/devdownin/kex-pocket) |

---

## Vue d'architecture

### Intégration dans l'écosystème ARGOS

```mermaid
flowchart LR
    Repos["Dépôts Git<br/>code + catalog-info.yaml<br/>+ argos-supervision.yaml"] --> ARC["Argos Architect (AS-ARC)<br/>CLI · Studio :8096 · MCP :8090"]
    ARC -- "manifeste RFC 8785 + Sigstore" --> MRepo["Dépôt immuable (:8095)<br/>+ Kafka argos.manifests.published"]
    ARC -- "MCP lecture seule &amp; 14 Skills<br/>+ galerie /reports/" --> SUP["Argos Supervisor (AS-SUP)<br/>Réconciliation, enquêtes &amp; AMIS"]
    ARC -- "rag-export (argos-rag-doc/v1)" --> RAG["Argos RAG (AS-RAG)<br/>Indexation locale citée"]
    MRepo --> SUP
    SUP -- "métriques approuvées &amp; MCP" --> EXP["Argos Explorer (AS-EXP)<br/>Observation Kafka &amp; Flink SQL"]
    EXP -. "snapshot / croisement via Supervisor" .-> ARC
    SUP -. "preuves signées (Planifié)" .-> ARC
```

### Isolation des privilèges MCP

ARGOS Architect sépare strictement les privilèges en **3 serveurs spécialisés** réunis derrière un point d'entrée unifié (`myarchitec-mcp`, filtrable par `--toolsets`) et **14 Agent Skills** (`kex://skills`) :

```mermaid
flowchart LR
    User["Architecte / Tech Lead / DSI"] --> Agent["Assistant IA + 14 Agent Skills<br/>(Gemini, Claude, ChatGPT, Codex, Argos Supervisor)"]
    Agent -->|"lecture seule"| RepoMCP["myarchitec-repo-mcp<br/>(24 outils : inventaire, AST, Tarjan, Kafka, specs)"]
    Agent -->|"opt-in --allow-exec"| ToolsMCP["myarchitec-tools-mcp<br/>(4 outils : gitleaks, semgrep, trivy, ArchUnit, NetArchTest)"]
    Agent -->|"écriture isolée"| ReportMCP["myarchitec-report-mcp<br/>(46 outils : conformité, QA, DAT/DAA/DEX, AKM v2, RAG)"]

    RepoMCP -.-> Target["Dépôt Git / Dossier cible<br/>(jamais modifié)"]
    ToolsMCP --> Work["Workspace temporaire isolé"]
    Work -.-> Target
    ReportMCP --> Out["./audit-output/<br/>(Word, HTML offline, JSON, OpenAPI, C4, CALM)"]
```

<details>
<summary><strong>Référence technique : inventaire complet des serveurs MCP (72 outils uniques, 12 Resources, 12 Prompts + 5 modèles de ressources)</strong></summary>

| Serveur MCP | Mode de permission | Outils exposés | Rôle principal |
|---|---|---|---|
| **`myarchitec-repo-mcp`** | `read_only` | `server_info`, `repository_inventory`, `dependency_graph`, `architecture_map`, `scan_heuristics`, `analyze_ast`, `analyze_debt_hotspots`, `analyze_context_signals`, `analyze_vap_dat`, `discover_topology`, `extract_spec_surfaces`, `kafka_flow_graph`, `kafka_landscape`, `data_model_graph`, `commit_impact`, `propose_nfr_candidates`, `extract_nfr_specs`, `export_supervision_manifest`, `read_source_slice`, `search_code`, `get_reading_plan`, `get_story_brief`, `system_landscape`, `list_application_repositories` | Inventaire technique & EOL, cycles Tarjan, cartographie + séquences, AST polyglotte (Java/C#/Python/TS), hotspots, topologie (5 modes), surfaces fonctionnelles/techniques, flux Kafka & vues transverses SI, inventaire applicatif multi-dépôts, impact commit, ENF et manifeste ARGOS |
| **`myarchitec-tools-mcp`** | `isolated_exec` (opt-in `--allow-exec`) | `server_info`, `list_available_tools`, `run_static_analysis`, `run_architecture_rules` | Détection des binaires, exécution isolée de `gitleaks` (avec fallback Python), `trufflehog`, `semgrep`, `trivy`, `osv-scanner`, `syft` (SBOM CycloneDX), `hadolint`, règles `ARCH-001..004` et `ArchUnit` / `NetArchTest` |
| **`myarchitec-report-mcp`** | `state_write_output_only` | `server_info`, `bootstrap_audit`, `run_pre_audit`, `load_requirements`, `record_audit_evidence`, `get_audit_evidence`, `upsert_finding`, `set_compliance_status`, `get_audit_plan`, `record_examination`, `upsert_risk`, `upsert_remediation_action`, `set_human_review`, `get_review_queue`, `export_review_sheet`, `apply_human_review`, `apply_batch_review`, `validate_audit_results`, `generate_audit_report`, `compare_audits`, `import_sarif`, `import_kafka_crosscheck`, `export_remediation_issues`, `validate_and_render_specs`, `generate_spec_report`, `generate_daa`, `generate_dex`, `export_rag_corpus`, `build_project_dossier`, `bootstrap_spec_workspace`, `export_spec_artifacts`, `generate_dat`, `compare_dat`, `manage_dat_mapping`, `review_dat_decision`, `list_audits`, `get_audit_summary`, `get_audit_history`, `get_component_context`, `get_business_rules`, `get_documentation_impact`, `validate_dossier_consistency`, `build_architecture_graph`, `record_code_notes`, `record_application_story`, `generate_application_dossier` | Pré-collecte & pré-audit sans LLM, ingestion SARIF & croisement Kafka, revue humaine YAML/lot, export Jira/GitHub, contrôle QA bloquant, génération Word/HTML/Markdown, export RAG `argos-rag-doc/v1`, exports OpenAPI/Structurizr/CALM/TechDocs, Auto-DAT arc42, graphe AKM v2, impact PR `STALE` et validation croisée |
| **`myarchitec-mcp`** *(serveur unifié)* | `--profile read-only\|full` | Tous les outils ci-dessus (`72` outils uniques, filtrables via `--toolsets`) + `12` Resources & `12` Prompts MCP natifs | Point d'entrée unique en 1 seule déclaration `mcpServers` (`read-only` par défaut, `full` avec `--allow-exec`) |

</details>

---

## Parcours unifié en 6 étapes

| Étape | Ce que vous obtenez | Livrables phares | Guide |
|---|---|---|---|
| **1. Découvrir & Spécifier** (`--with-specs`) | Domaines métier, cas d'usage, règles de gestion et contrats d'interface | `01/02/03-*.md`, Word, `spec-registry.json`, OpenAPI 3.1, Structurizr, FINOS CALM, TechDocs | [`docs/specification-discovery.md`](docs/specification-discovery.md) |
| **2. Documenter (DAT, DAA, DEX)** | Auto-DAT arc42 (C4 interactif), DAA (JPA/EF Core vs SQL, EOL, métriques) et DEX (`DEX-STD-001`) + lecture/récit LLM optionnel | `dat.{html,docx,md}`, `daa.{html,docx,md}`, `dex.{html,docx,md}`, `code-notes.json`, `application-story.json` | [`docs/dat-engine.md`](docs/dat-engine.md) · [`docs/architecture-applicative.md`](docs/architecture-applicative.md) · [`docs/dossier-exploitation.md`](docs/dossier-exploitation.md) · [`docs/lecture-du-code.md`](docs/lecture-du-code.md) |
| **3. Auditer & Prioriser** | Évaluation sur 13 axes, verdict **Go/No-Go CAT**, instruction LLM optionnelle et plan P0–P3 | Rapport Word (13 sections ou exécutif), `audit-dashboard.html`, `human-review.yml`, Jira/GitHub | [`docs/audit.md`](docs/audit.md) · [`docs/instruction-audit.md`](docs/instruction-audit.md) |
| **4. Unifier & Valider** | Cohérence croisée, synthèse 1 page, changements, questions ouvertes et graphe AKM v2 | `synthese.docx`, `quoi-de-neuf.docx`, `questions.docx`, `myarchitec-graph.json`, **Argos Architect Studio** (`:8096`) | [`docs/parcours-utilisation.md`](docs/parcours-utilisation.md) |
| **5. Gouverner les PR** | Détection déterministe sans LLM des impacts documentaires et dérives `STALE` | Rapport d'impact PR, workflow `architecture-pr-impact.yml` | [`docs/ci-templates/README.md`](docs/ci-templates/README.md) |
| **6. Piloter le SI & ARGOS** | Cartographie multi-dépôts, manifeste de supervision RFC 8785 et export RAG `argos-rag-doc/v1` | `system-landscape`, `kafka-landscape`, `supervision-manifest.json`, corpus RAG | [`docs/supervision-manifest.md`](docs/supervision-manifest.md) · [`docs/coherence-multi-depots.md`](docs/coherence-multi-depots.md) |

---

## Captures & démonstrations

Toutes les captures ci-dessous proviennent d'une exécution réelle d'Argos Architect sur les dépôts de la suite ARGOS (`Kex-anHarness` et `Kafkaexplorer`).

**Argos Architect Studio (`myarchitec ui`, port `8096`)** — portefeuille de projets, instruction par lot, 10 packs sectoriels et comparateur d'audits.
![Argos Architect Studio](docs/assets/studio.png)

<details>
<summary><strong>Portails HTML 100 % offline — Audit Go/No-Go CAT, Auto-DAT arc42, Architecture applicative (DAA) &amp; Vue transverse Kafka</strong></summary>

**Portail d'audit (`audit-dashboard.html`)** — porte Go/No-Go CAT, couverture d'évaluation, constats à instruire et export `human-review.yml`.
![Portail d'audit Argos Architect](docs/assets/audit-dashboard.png)

**Auto-DAT arc42 (`dat.html`)** — dossier d'architecture vivant avec qualification épistémique (`DECLARED`, `OBSERVED`, `INFERRED`, `STALE`, `CONFLICT`) et empreinte AKM v2.
![Auto-DAT arc42 Argos Architect](docs/assets/dat-c4.png)

**Architecture applicative (`daa.html`)** — domaines, routes HTTP, preuves `fichier:ligne` vérifiées et recommandations de supervision.
![Architecture applicative DAA Argos Architect](docs/assets/daa.png)

**Vue transverse Kafka (`kafka-landscape.html`)** — cartographie multi-dépôts des applications, topics, groupes consommateurs et points d'attention.
![Vue transverse Kafka Argos Architect](docs/assets/kafka-landscape.png)

</details>

---

## Démarrage rapide

### Installation locale (Python 3.11+)

```bash
# Linux / macOS
python3 -m venv .venv
.venv/bin/pip install -e ".[dev,polyglot]"   # polyglot ajoute Tree-sitter Python & TypeScript

# Windows PowerShell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,polyglot]"
```

### Ou via l'image officielle conteneur (GHCR / Docker Hub)

```bash
docker pull ghcr.io/devdownin/myarchitect:latest
# Miroir Docker Hub : docker pull compagnonsdudev/myarchitect:latest
```

L'image `python:3.12-slim` embarque les scanners en isolation (`gitleaks`, `trufflehog`, `semgrep`, `trivy`, `osv-scanner`, `syft`, `hadolint`, LibreOffice Writer) et tourne sous l'utilisateur non-root `auditor` (port `8090`).

### 3 façons de démarrer immédiatement

1. **Analyser un dépôt ou un portefeuille et ouvrir Argos Architect Studio (port `8096`) :**
   ```bash
   myarchitec analyze /chemin/vers/order-service --open
   myarchitec analyze /chemin/vers/portefeuille --open   # dossier multi-dépôts + vues transverses
   myarchitec ui --open                                  # ouvre Studio sur http://127.0.0.1:8096
   ```
2. **Connecter votre assistant IA en 1 commande** (Claude, Gemini, ChatGPT, Codex CLI, Antigravity ou Argos Supervisor) :
   ```bash
   myarchitec setup --client all --write-instructions --target-dir .
   ```
3. **Exécuter un pré-audit isolé air-gapped (`network_mode: none`) via Docker Compose :**
   ```bash
   AUDIT_TARGET=/chemin/vers/order-service docker compose -f docker-compose.audit.yml up
   ```

---

## Configuration & intégration

- **Authentification MCP HTTP/SSE :** supporte un jeton Bearer statique (`MYARCHITEC_MCP_AUTH_TOKEN`) **ou** un mode exclusif **OIDC JWT** (`--auth-mode oidc`, algorithmes asymétriques `RS256`/`ES256`/`PS256` via découverte JWKS, vérification `iss`/`aud`/`scope`, refus du repli statique).
- **Intégration ARGOS Supervisor & ARGOS RAG :**
  - Pile Compose Supervisor + Architect : [`docker-compose.kex-anharness.yml`](docker-compose.kex-anharness.yml) et [`compose/kex-myarchitec.yml`](compose/kex-myarchitec.yml) (avec galerie `/reports/` pour les vues A2UI).
  - Surcouche Argos RAG : [`compose/spectrallm-overlay.yml`](compose/spectrallm-overlay.yml) et commande `myarchitec rag-export`.
  - Sidecar optionnel isolé : [`compose/repowise-sidecar.yml`](compose/repowise-sidecar.yml) sous licence `AGPL-3.0-or-later` (opt-in, bloqué par défaut sans `REPOWISE_ACCEPT_AGPL_LICENSE=true`).
- **Workflows GitHub Actions réutilisables :**
  - `.github/workflows/supervision-manifest.yml` — export RFC 8785, signature Sigstore sans clé, publication immuable et événement Kafka.
  - `.github/workflows/architecture-pr-impact.yml` — contrôle `impact-pr` `STALE` sur chaque Pull Request.
  - `.github/workflows/architecture-pre-audit.yml` — pré-audit déterministe conteneurisé.

---

## Socle technique

| Composant | Technologies |
|---|---|
| **Cœur & CLI** | Python `>= 3.11` (`pyproject.toml`, 30 sous-commandes CLI), Pydantic `>= 2.9`, JSON Schema Draft 2020-12 (`10` schémas CI-vérifiés) |
| **Analyse statique & AST** | Tree-sitter (`java`, `c-sharp`, option `[polyglot]` `python` & `typescript`), graphe Tarjan, catalogue EOL embarqué (`eol_catalog.json`) |
| **Protocoles & sécurité** | MCP (`mcp >= 2.4`, `stdio`/`streamable-http`/`sse`), PyJWT OIDC/JWKS, masquage de secrets & QA gate, `git worktree --detach` |
| **Génération de livrables** | `python-docx`, LibreOffice PDF optionnel, portails HTML/SVG offline, Matplotlib/Pillow, OpenAPI 3.1, Structurizr C4, FINOS CALM, TechDocs |
| **Scanners optionnels (Docker)** | `gitleaks 8.24.2`, `trufflehog 3.88.14`, `semgrep`, `trivy 0.77.0`, `osv-scanner 2.0.0`, `syft 1.20.0`, `hadolint 2.12.0`, `ArchUnit`, `NetArchTest` |

---

## Feuille de route

| Statut | Capacité |
|---|---|
| **Implémenté** | Analyse statique multi-langages (Java/Spring/JAX-RS, .NET/ASP.NET Core, Python, TypeScript), Auto-DAT arc42, DAA, DEX (`DEX-STD-001`), audits CAT (10 packs / 60 exigences), graphe AKM v2 (`v2.1`), détection PR `STALE` (`impact-pr`), exports OpenAPI 3.1 / Structurizr / FINOS CALM / MADR / TechDocs |
| **Implémenté** | 72 outils MCP unifiés, 12 Resources, 12 Prompts, 14 Agent Skills, authentification OIDC JWT, Argos Architect Studio (`:8096`), dossiers applicatifs consolidés multi-dépôts, `system-landscape` & `kafka-landscape`, `supervision-manifest` (RFC 8785) + Sigstore, `supervision-candidates`, `rag-export` (`argos-rag-doc/v1`), lecture/récit/instruction LLM optionnels |
| **En cours** | Finalisation de la release `0.9.0` (actuellement sur `main` : rebranding Argos Architect, port Studio `8096`, graphiques accessibles daltonisme, consolidation multi-dépôts DAA/DAT/DEX, `rag-export`, assistant Antigravity) |
| **À l'étude** | Parseurs d'accès SQL non-ORM (Dapper, JDBC, MyBatis, NHibernate) ; adaptateurs AST sémantiques optionnels (`--allow-exec` Roslyn / JavaParser) ; rendu complet Helm / Kustomize & résolution dynamique de préfixes JAX-RS |

> *Note :* l'historique Liquibase (Lot 7 Evol 4) a été explicitement abandonné faute de besoin constaté.

---

## Documentation

| Guide | Contenu |
|---|---|
| [`docs/parcours-utilisation.md`](docs/parcours-utilisation.md) | Guide de démarrage, parcours 6 étapes, CLI et profils |
| [`docs/specification-discovery.md`](docs/specification-discovery.md) | Découverte de spécifications & exports SI (OpenAPI, C4, CALM, TechDocs) |
| [`docs/dat-engine.md`](docs/dat-engine.md) | Auto-DAT Engine (arc42), C4 interactif & graphe AKM v2 |
| [`docs/architecture-applicative.md`](docs/architecture-applicative.md) | DAA, modèle de données JPA/EF Core vs SQL, EOL et recommandations de supervision |
| [`docs/dossier-exploitation.md`](docs/dossier-exploitation.md) | Dossier d'exploitation (`DEX-STD-001`) et score de conformité |
| [`docs/audit.md`](docs/audit.md) | Processus d'audit d'architecture, 13 axes et 10 packs sectoriels |
| [`docs/lecture-du-code.md`](docs/lecture-du-code.md) · [`docs/instruction-audit.md`](docs/instruction-audit.md) | Lecture du code, récit applicatif et instruction contradictoire assistée par LLM |
| [`docs/supervision-manifest.md`](docs/supervision-manifest.md) | Manifeste de supervision ARGOS (RFC 8785, Sigstore, publication) |
| [`docs/coherence-multi-depots.md`](docs/coherence-multi-depots.md) | Cohérence multi-dépôts et dossiers applicatifs consolidés |
| [`docs/mcp-contracts.md`](docs/mcp-contracts.md) | Contrats MCP (72 outils, 12 Resources, 12 Prompts) |
| [`docs/integration-clients.md`](docs/integration-clients.md) · [`docs/ci-templates/README.md`](docs/ci-templates/README.md) | Intégration clients IA, Docker, Kex-anHarness et templates CI/CD |
| [`docs/reglages-et-reponses.md`](docs/reglages-et-reponses.md) | Réglages, réponses humaines (`myarchitec.answers.yml`) et synthèse |
| [`CHANGELOG.md`](CHANGELOG.md) | Journal des versions |
| [`docs/decisions-alignement.md`](docs/decisions-alignement.md) · [`docs/evol3-plan-realisation.md`](docs/evol3-plan-realisation.md) · [`docs/evol4-plan-daa.md`](docs/evol4-plan-daa.md) | Décisions techniques et plans d'évolution |

---

## Contribuer

Les contributions (analyseurs, packs d'exigences, documentation, tests) sont les bienvenues. Avant d'ouvrir une Pull Request :

```bash
ruff check src tests
python -m myarchitec.common.export_schemas --check
pytest -n auto
```

---

## Licence & statut du projet

- **Statut :** Développement open source actif (dernier tag publié : `v0.8.1`, version `0.9.0` en préparation sur `main`).
- **Licence :** **GNU Affero General Public License v3.0** (`AGPL-3.0-only`) — voir [`LICENSE`](LICENSE). Si vous distribuez Argos Architect ou exposez une version modifiée en réseau (Studio, serveurs MCP HTTP), vous devez fournir le code source correspondant sous la même licence. Les versions `<= 0.8.0` restent disponibles sous Apache License 2.0.
- La police [Inter](https://rsms.me/inter/) est livrée sous [SIL Open Font License 1.1](src/myarchitec/common/fonts/OFL.txt).
