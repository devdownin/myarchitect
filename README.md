<picture>
  <source media="(prefers-color-scheme: dark)" srcset="site/brand/architect-dark.svg">
  <img src="site/brand/architect.svg" alt="" width="96">
</picture>

# Argos Architect — De votre code source à une architecture gouvernée, prouvée et vivante

> **Site web & documentation :** [devdownin.github.io/myarchitect](https://devdownin.github.io/myarchitect/) · **Supervision ARGOS :** [devdownin.github.io/Argos](https://devdownin.github.io/Argos/) · **Docker GHCR :** `ghcr.io/devdownin/myarchitect:latest` · **Licence :** [AGPL v3](LICENSE)
>
> Argos Architect (code `AS-ARC`) est le nouveau nom de **MyArchitec**. Le dépôt `myarchitect`, la commande `myarchitec` et les images gardent leur nom. Il fait partie de la [suite Argos](#la-suite-argos).

**Argos Architect** transforme n'importe quel dépôt de code en **spécifications fonctionnelles et techniques traçables**, en **Dossier d'Architecture Technique vivant (arc42)**, en **audit de conformité Go/No-Go CAT** et en **cartographie transverse SI** — avec **zéro hallucination** et **zéro modification** de votre code source.

Conçu pour les équipes d'architecture, les Tech Leads, les responsables conformité et les DSI, il combine le meilleur de **l'analyse statique déterministe** et des **assistants IA (MCP & Agent Skills)**, sur des projets **Java / Spring Boot**, **.NET / ASP.NET Core**, **Python** et **TypeScript**.

| Sans Argos Architect | Avec Argos Architect |
|---|---|
| Documentation et DAT obsolètes dès le sprint suivant | **Documentation vivante** : détection automatique des dérives (`STALE`) sur chaque PR |
| Audits longs, subjectifs ou difficiles à opposer en comité | **Preuves vérifiées verbatim (`fichier:lignes`)** et verdict objectif **Go/No-Go CAT** |
| Silos entre specs, DAT, audit sécurité et supervision | **Graphe de connaissances unifié (AKM v2)** reliant composants, règles métier, constats et ADR |
| Rapports bruts inexploitables hors de l'équipe tech | **Livrables exécutifs prêts à diffuser** : Word (`.docx`), portails HTML 100 % offline, OpenAPI, C4, FINOS CALM, TechDocs |

---

## La suite Argos

Argos Architect est l'une des cinq applications de la [suite Argos](https://devdownin.github.io/Argos/), dont le but est de vérifier que ce qui tourne en production est bien ce que l'architecture prévoyait. Chaque application fonctionne aussi seule. Voir [la présentation du projet](https://github.com/devdownin/Argos/blob/main/argos.md).

| Application | Code | Rôle dans la suite | Liens |
|---|---|---|---|
| Argos Portal | `AS-PTL` | **Point d'entrée.** Présente la suite et la démarre en une seule pile | [site](https://devdownin.github.io/Argos/) · [dépôt](https://github.com/devdownin/Argos) |
| Argos Explorer | `AS-EXP` | **Observation.** Explore Kafka, mesure les flux et les sert aux agents, en lecture seule | [site](https://devdownin.github.io/Kafkaexplorer/) · [dépôt](https://github.com/devdownin/Kafkaexplorer) |
| Argos Supervisor | `AS-SUP` | **Supervision.** Traduit la conception en supervision à mettre en place, et agit sous validation humaine | [site](https://devdownin.github.io/Kex-anHarness/) · [dépôt](https://github.com/devdownin/Kex-anHarness) |
| **Argos Architect** *(celle-ci)* | `AS-ARC` | **Conception.** Documente et audite l'architecture à partir du code, et exporte le manifeste de supervision | [site](https://devdownin.github.io/myarchitect/) · [dépôt](https://github.com/devdownin/myarchitect) |
| Argos RAG | `AS-RAG` | **Connaissance.** RAG documentaire local cité, fine-tuning QLoRA/DPO, MCP en lecture seule et passerelle OpenAI gouvernée | [site](https://devdownin.github.io/SpectraLLM/) · [dépôt](https://github.com/devdownin/SpectraLLM) |
| Argos Pocket | `AS-PKT` | **Cockpit mobile SRE.** Client natif Android 15+ pour Argos Supervisor (REST & A2A v1.0) | [site](https://devdownin.github.io/kex-pocket/) · [dépôt](https://github.com/devdownin/kex-pocket) |

## Pourquoi choisir Argos Architect ?

- **Zéro hallucination, 100 % traçable** — Chaque constat, cas d'usage (`UC-*`) ou règle métier (`RG-*`) s'appuie sur une citation `fichier:lignes` contrôlée automatiquement ; toute information est qualifiée (`DECLARED`, `OBSERVED`, `INFERRED`, `STALE`, `CONFLICT`) et l'absence de preuve n'est jamais assimilée à `CONFORME`.
- **Sécurité *by design* (lecture seule & anti-fuite)** — Le dépôt audité n'est jamais modifié (`git worktree --detach` ou copie isolée). Les secrets potentiels sont masqués automatiquement et bloqués par la QA (`SECRET_EXPOSURE_BLOCKED`). L'exécution d'outils externes reste strictement opt-in (`--allow-exec`) et le code analysé est traité uniquement comme donnée (résistant aux injections de prompt).
- **Livrables prêts pour le CODIR, le CAT et les équipes** — Rapports Word structurés (profil complet 13 sections ou synthèse exécutive CODIR/CAT), portails HTML **100 % offline** avec filtres interactifs et revue contradictoire humaine, plus exports standards SI (**OpenAPI 3.1**, **Structurizr C4**, **FINOS CALM**, **ADR MADR**, **Backstage TechDocs**).
- **Conformité modulaire & sectorielle** — **35 exigences** par défaut (`STD-001` à `STD-035`), extensibles jusqu'à **60 exigences** via **10 packs YAML** activables à la demande ou automatiquement : `DORA` (banque), `HDS` (santé), `NIS2 / Supply Chain`, `RGAA`, `FinOps / GreenIT`, `AI / MCP`, `Souveraineté multi-tenant`, `Release & SRE`.
- **Polyglotte & multi-topologies** — Analyse indifféremment un dépôt Git distant (`https://`, `ssh://`, `git@`), un clone local, un simple dossier sans Git, un monorepo multi-modules ou un portefeuille complet de microservices. Un sous-dossier de dépôt (`monorepo/services/billing`) est audité **seul**, au commit du dépôt : ni le reste du monorepo ni son historique n'entrent dans l'analyse.
- **IA-natif ET autonome en CI/CD sans LLM** — Pilotable depuis **Gemini, Claude, ChatGPT, Codex CLI ou Argos Supervisor** grâce au protocole **MCP** et à **14 Agent Skills**, tout en fonctionnant de façon 100 % déterministe dans vos pipelines CI/CD et en conteneur Docker **air-gapped**.

---

## Un parcours unifié en 6 étapes

Avant de juger une architecture, Argos Architect commence par **comprendre ce que fait le système**, documente son architecture vivante, évalue sa conformité, unifie les preuves dans un graphe canonique, puis gouverne les évolutions en continu :

```mermaid
flowchart LR
    E1["1. Comprendre\nSpecs & Contrats SI"] --> E2["2. Documenter\nAuto-DAT arc42"]
    E2 --> E3["3. Auditer\nConformité & Go/No-Go CAT"]
    E3 --> E4["4. Unifier\nGraphe AKM v2 & Studio"]
    E4 --> E5["5. Gouverner\nImpact PR (STALE)"]
    E5 --> E6["6. Piloter le SI\nPortefeuille & ARGOS"]
```

| Étape | Ce que vous obtenez | Livrables phares | Guide |
|---|---|---|---|
| **1. Découvrir & Spécifier** (option `--with-specs`) | Vision claire des domaines métier, cas d'usage, règles de gestion et contrats d'interface | `01/02/03-*.md`, dossier Word, `spec-registry.json`, OpenAPI 3.1, Structurizr, FINOS CALM, TechDocs | [`docs/specification-discovery.md`](docs/specification-discovery.md) |
| **2. Documenter (Auto-DAT)** | Dossier d'Architecture Technique **arc42** toujours à jour avec diagrammes C4 interactifs | `dat.md`, `dat.docx`, `dat.html` (C4 SVG zoom/pan + tiroir composant), `dat-knowledge.json`, ADR MADR | [`docs/dat-engine.md`](docs/dat-engine.md) |
| **2 bis. Architecture applicative (DAA)** | Comment l'application est construite : domaines, composants, modèle de données JPA / EF Core comparé aux migrations, versions et fins de support, interfaces, appels entre services, flux, métriques, et les questions que le code laisse ouvertes | `daa.html`, `daa.docx`, `daa.md`, `daa-knowledge.json` | [`docs/architecture-applicative.md`](docs/architecture-applicative.md) |
| **2 ter. Exploiter (DEX)** | Comment tenir l'application en production : inventaire, supervision, procédures `OPS-*`, sauvegarde, astreinte, note de conformité et points bloquants. Ce que le dépôt ne dit pas est à renseigner, jamais inventé | `dex.html`, `dex.docx`, `dex.md`, `dex-knowledge.json` | [`docs/dossier-exploitation.md`](docs/dossier-exploitation.md) |
| **2 quater. Expliquer le code** (option, avec un agent IA) | Ce que font les traitements, les règles et la gestion d'erreurs, lu par le LLM, citations vérifiées, puis repris dans tous les documents | `code-notes.json`, section « Lecture du code par un LLM » | [`docs/lecture-du-code.md`](docs/lecture-du-code.md) |
| **2 quinquies. Raconter l'application** (option, avec un agent IA) | Un récit en tête des documents, et pour plusieurs dépôts d'une même application un dossier commun : rôle de chacun, parcours de bout en bout, échanges avec le code des deux côtés | `application-story.json`, `applications/<nom>/application.{html,docx}` | [`docs/lecture-du-code.md`](docs/lecture-du-code.md) |
| **2 sexies. Instruire l'audit** (option, avec un agent IA) | Relecture de chaque constat automatique, contre-lecture des plus graves, explication et correction propres au code | Rapport d'audit, file de revue du Studio | [`docs/instruction-audit.md`](docs/instruction-audit.md) |
| **3. Auditer & Prioriser** | Évaluation objective sur 13 axes, verdict **Go/No-Go CAT**, risques et plan P0–P3 chiffré | Rapport Word 13 sections (ou exécutif), `audit-dashboard.html`, `human-review.yml`, export Jira/GitHub | [`docs/audit.md`](docs/audit.md) |
| **4. Unifier & Valider** | Contradictions contrôlées entre l'audit, le DAA, le DAT et le DEX, synthèse d'une page, changements depuis le dossier précédent et questions à répondre dans le Studio | `synthese.docx` (une page), `quoi-de-neuf.docx`, `questions.docx`, `myarchitec-graph.json` (AKM v2), `dossier-index.md`, interface **Argos Architect Studio** | [`docs/parcours-utilisation.md`](docs/parcours-utilisation.md) |
| **5. Gouverner les PR** | Détection déterministe sans LLM des impacts documentaires et dérives à chaque Pull Request | Rapport d'impact `STALE`, comparatif d'évolution entre versions | [`docs/parcours-utilisation.md`](docs/parcours-utilisation.md) |
| **6. Piloter le SI & ARGOS** | Cartographie multi-dépôts (Kafka, HTTP/REST, BDD partagées) et continuité vers la supervision | `system-landscape` et `kafka-landscape` (Word, HTML, Markdown, JSON), manifeste de supervision signé RFC 8785 | [`docs/supervision-manifest.md`](docs/supervision-manifest.md) |

---

## Les 5 piliers fonctionnels

### 1. Découverte de Spécifications & Standards SI
Extrayez automatiquement la connaissance enfouie dans vos applications : domaines fonctionnels (`FEAT-*`), cas d'usage (`UC-*`), matrice des rôles et permissions, règles métier (`RG-*`), machines à états, scénarios `Given/When/Then` et contrats techniques. Chaque artefact est enregistré dans un registre typé (`spec-registry.json`) à identifiants stables, exportable en **OpenAPI 3.1**, **Structurizr DSL**, **FINOS CALM**, **ADR MADR** et **Backstage TechDocs**, avec traçabilité vérifiée (`spec-traceability.json`).

### 2. Auto-DAT vivant (arc42) & Graphe AKM v2
Fini les DAT figés et oubliés. Le moteur **Auto-DAT** génère un dossier arc42 structuré, réconcilié avec le déploiement observé (connecteur Octopus lecture seule) et doté d'un portail HTML interactif (`dat.html`) et d'une version Word (`dat.docx`) régénérée à chaque analyse : diagrammes **C4** (Contexte, Conteneurs, Composants) cliquables avec tiroir contextuel, revue des ADR proposées et suivi explicite des divergences. Le **graphe unifié AKM v2** (`myarchitec-graph.json`) fédère l'ensemble des livrables et garantit leur cohérence par validation croisée.

### 3. Audit d'architecture & Décision CAT
Conduisez des revues rigoureuses sur **13 axes** : inventaire technique & fin de vie (**EOL** Java / Spring Boot / .NET), cycles de dépendances (**Tarjan**), analyse **AST polyglotte** (Java, C#, Python, TypeScript), hotspots de dette technique, séquences critiques, flux Kafka, sécurité et conformité croisée VAP/DAT. La **revue contradictoire humaine** (`human-review.yml` ou directement dans le portail HTML) permet de valider, contester ou déroger chaque constat avant export du plan de remédiation vers **Jira** ou **GitHub Issues**.

### 4. Gouvernance continue (PR `STALE`) & Argos Architect Studio
Intégrez Argos Architect directement dans vos pipelines CI/CD **sans coût LLM** pour bloquer les régressions (secrets, cycles, dérives documentaires `STALE` sur chaque PR). En local, **Argos Architect Studio** offre une interface web dédiée : assistant 3 étapes, onglet Auto-DAT, réponses aux questions ouvertes, courbes de tendances multi-audits, revue humaine par lot, galerie multi-projets, palette `Ctrl+K` et assistant de connexion aux clients IA.

### 5. Cartographie Portefeuille SI & Continuité ARGOS
Passez de l'application unique au système d'information complet, en Word comme en HTML : cartographiez la topologie **Kafka** multi-dépôts (`kafka-landscape` : producteurs, consommateurs, nœuds `CONSUMER_GROUP` & `STREAMS_APP`, contrats **Avro / Protobuf / AsyncAPI**, clés de partitionnement & sérialiseurs, traçage bout-en-bout précis par méthode, détection des orphelins/divergences/lag via fusion hybride *code × broker*, export Graphviz `.dot` et **graphe producteurs / consommateurs** interactif en HTML, dessiné aussi dans le Word), les appels **HTTP/REST**, les **bases de données partagées** (`SL-SHARED-DB`) et les dépendances **Backstage** (`catalog-info.yaml`). Argos Architect assure également le volet conception d'[**ARGOS**](https://devdownin.github.io/Argos/) en exportant vers [**Argos Supervisor**](https://github.com/devdownin/Kex-anHarness) des manifestes de supervision déclaratifs signés (**RFC 8785** / Sigstore) à partir de `argos-supervision.yaml`.

---

## Démarrage rapide

### Installation (Python 3.11+ ou Docker)

```powershell
# Installation locale (Windows PowerShell — adapter avec ./venv/bin/python sous Linux/macOS)
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

Ou via l'image officielle **GitHub Container Registry (GHCR)** (taguée automatiquement avec la version de `pyproject.toml`, les tags Git `v*`, ou une version explicite via `workflow_dispatch` / `image_version`, avec miroir Docker Hub `compagnonsdudev/myarchitect` via la variable `DOCKERHUB_REPOSITORY` et les secrets `DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN`) :

```powershell
docker pull ghcr.io/devdownin/myarchitect:latest
```

### 3 façons de démarrer immédiatement

1. **Connecter votre assistant IA en 1 commande** (Gemini, Claude, ChatGPT, Codex CLI ou Argos Supervisor) :
   ```powershell
   .\.venv\Scripts\myarchitec.exe setup --client all --write-instructions --target-dir .
   ```
   Puis demandez simplement à votre assistant :
   > *« Lance un audit d'architecture complet en lecture seule sur `C:\repos\order-service` et génère le dossier complet (spécifications, Auto-DAT et rapport CAT) dans `./audit-output/`. »*
2. **Analyser un dépôt ou un portefeuille en 1 commande (ou piloter visuellement depuis Argos Architect Studio) :**
   ```powershell
   .\.venv\Scripts\myarchitec.exe analyze C:\repos\order-service --open
   .\.venv\Scripts\myarchitec.exe analyze C:\repos --open    # dossier de projets : tous les documents de chacun, plus les vues transverses
   .\.venv\Scripts\myarchitec.exe ui --open
   ```
3. **Exécuter un pré-audit isolé air-gapped via Docker Compose :**
   ```powershell
   $env:AUDIT_TARGET = "C:\repos\order-service"
   docker compose -f docker-compose.audit.yml up
   ```

> **Pour aller plus loin :** consultez le guide pas-à-pas [`docs/parcours-utilisation.md`](docs/parcours-utilisation.md) (CLI complète, scénarios par profil et workflows CI) et [`docs/integration-clients.md`](docs/integration-clients.md) (intégration Gemini, Claude, ChatGPT, Codex, Docker, `Kex-anHarness`, ainsi que la surcouche optionnelle [`compose/repowise-sidecar.yml`](compose/repowise-sidecar.yml) sous licence `AGPL-3.0-or-later` en conteneur isolé opt-in).

---

## Architecture & Écosystème MCP

Argos Architect sépare strictement les privilèges en **3 niveaux d'isolation** accessibles via un serveur MCP unifié (`myarchitec-mcp`, filtrable par `--toolsets`) et **14 Agent Skills** (publiés sur `kex://skills`) :

```mermaid
flowchart LR
    User["Architecte / Tech Lead / DSI"] --> Agent["Assistant IA + Agent Skills\n(Gemini, Claude, ChatGPT, Codex, Argos Supervisor)"]
    Agent -->|"lecture seule"| RepoMCP["myarchitec-repo-mcp\n(inventaire, AST, Tarjan, flux Kafka, specs)"]
    Agent -->|"opt-in --allow-exec"| ToolsMCP["myarchitec-tools-mcp\n(gitleaks, semgrep, trivy, ArchUnit, NetArchTest)"]
    Agent -->|"écriture isolée"| ReportMCP["myarchitec-report-mcp\n(conformité, QA, Auto-DAT, Word/HTML, AKM v2)"]

    RepoMCP -.-> Target["Dépôt Git / Dossier cible\n(jamais modifié)"]
    ToolsMCP --> Work["Workspace temporaire isolé"]
    Work -.-> Target
    ReportMCP --> Out["./audit-output/\n(Word, HTML offline, JSON, OpenAPI, C4, CALM)"]
```

<details>
<summary><strong>Référence technique : inventaire des serveurs MCP (72 outils uniques, 12 Resources, 12 Prompts)</strong></summary>

| Serveur MCP | Mode de permission | Outils exposés | Rôle principal |
|---|---|---|---|
| **`myarchitec-repo-mcp`** | `read_only` | `server_info`, `repository_inventory`, `dependency_graph`, `architecture_map`, `scan_heuristics`, `analyze_ast`, `analyze_debt_hotspots`, `analyze_context_signals`, `analyze_vap_dat`, `discover_topology`, `extract_spec_surfaces`, `kafka_flow_graph`, `kafka_landscape`, `data_model_graph`, `commit_impact`, `propose_nfr_candidates`, `extract_nfr_specs`, `export_supervision_manifest`, `read_source_slice`, `search_code`, `get_reading_plan`, `get_story_brief`, `system_landscape`, `list_application_repositories` | Inventaire technique & EOL, cycles Tarjan, cartographie + séquences, AST polyglotte (Java/C#/Python/TS), hotspots, topologie (5 modes), surfaces fonctionnelles/techniques, flux Kafka & vues transverses SI, inventaire applicatif multi-dépôts, impact commit, ENF et manifeste ARGOS |
| **`myarchitec-tools-mcp`** | `isolated_exec` (opt-in `--allow-exec`) | `server_info`, `list_available_tools`, `run_static_analysis`, `run_architecture_rules` | Détection des binaires, exécution isolée de `gitleaks` (avec fallback Python), `trufflehog`, `semgrep`, `trivy`, `osv-scanner`, `syft` (SBOM CycloneDX), `hadolint`, règles `ARCH-001..004` et `ArchUnit` / `NetArchTest` |
| **`myarchitec-report-mcp`** | `state_write_output_only` | `server_info`, `bootstrap_audit`, `run_pre_audit`, `load_requirements`, `record_audit_evidence`, `get_audit_evidence`, `upsert_finding`, `set_compliance_status`, `get_audit_plan`, `record_examination`, `upsert_risk`, `upsert_remediation_action`, `set_human_review`, `get_review_queue`, `export_review_sheet`, `apply_human_review`, `apply_batch_review`, `validate_audit_results`, `generate_audit_report`, `compare_audits`, `import_sarif`, `import_kafka_crosscheck`, `export_remediation_issues`, `validate_and_render_specs`, `generate_spec_report`, `generate_daa`, `generate_dex`, `export_rag_corpus`, `build_project_dossier`, `bootstrap_spec_workspace`, `export_spec_artifacts`, `generate_dat`, `compare_dat`, `manage_dat_mapping`, `review_dat_decision`, `list_audits`, `get_audit_summary`, `get_audit_history`, `get_component_context`, `get_business_rules`, `get_documentation_impact`, `validate_dossier_consistency`, `build_architecture_graph`, `record_code_notes`, `record_application_story`, `generate_application_dossier` | Pré-collecte & pré-audit sans LLM, ingestion SARIF & croisement Kafka, revue humaine YAML/lot, export Jira/GitHub, contrôle QA bloquant, génération Word/HTML/Markdown, export RAG `argos-rag-doc/v1`, exports OpenAPI/Structurizr/CALM/TechDocs, Auto-DAT arc42, graphe AKM v2, impact PR `STALE` et validation croisée |
| **`myarchitec-mcp`** *(serveur unifié)* | `--profile read-only\|full` | Tous les outils ci-dessus (`72` outils uniques, filtrables via `--toolsets`) + `12` Resources & `12` Prompts MCP natifs | Point d'entrée unique en 1 seule déclaration `mcpServers` (`read-only` par défaut, `full` avec `--allow-exec`) |

</details>

---

## Documentation & Ressources

- **Portail & présentation en ligne :** [devdownin.github.io/myarchitect](https://devdownin.github.io/myarchitect/)
- **Guide de démarrage & parcours en 6 étapes :** [`docs/parcours-utilisation.md`](docs/parcours-utilisation.md)
- **Découverte de spécifications & exports SI :** [`docs/specification-discovery.md`](docs/specification-discovery.md)
- **Auto-DAT Engine (arc42) & Graphe AKM v2 :** [`docs/dat-engine.md`](docs/dat-engine.md)
- **Dossier d'architecture applicative & modèle de données :** [`docs/architecture-applicative.md`](docs/architecture-applicative.md)
- **Lecture du code par le LLM, reprise dans les documents :** [`docs/lecture-du-code.md`](docs/lecture-du-code.md)
- **Dossier d'exploitation (DEX) :** [`docs/dossier-exploitation.md`](docs/dossier-exploitation.md)
- **Processus d'audit d'architecture & packs :** [`docs/audit.md`](docs/audit.md)
- **Manifeste de supervision ARGOS :** [`docs/supervision-manifest.md`](docs/supervision-manifest.md)
- **Contrats MCP (71 outils, 12 Resources, 12 Prompts) :** [`docs/mcp-contracts.md`](docs/mcp-contracts.md)
- **Intégration clients IA, CI/CD & Docker :** [`docs/integration-clients.md`](docs/integration-clients.md)
- **Templates CI/CD (gouvernance PR `impact-pr` GitLab & GitHub) :** [`docs/ci-templates/README.md`](docs/ci-templates/README.md)
- **Réglages, réponses humaines et synthèse :** [`docs/reglages-et-reponses.md`](docs/reglages-et-reponses.md)
- **Journal des versions :** [`CHANGELOG.md`](CHANGELOG.md)
- **Arbitrages techniques & feuille de route :** [`docs/decisions-alignement.md`](docs/decisions-alignement.md) · [`docs/evol3-plan-realisation.md`](docs/evol3-plan-realisation.md) · [`docs/evol4-plan-daa.md`](docs/evol4-plan-daa.md)

> **Convention de nommage :** le dépôt Git s'appelle `myarchitect`, tandis que le package Python, les binaires CLI (`myarchitec`, `myarchitec-mcp`) et les URIs MCP (`myarchitec://`) utilisent le nom `myarchitec`.

## Licence

Distribué sous licence **GNU Affero General Public License v3.0** (`AGPL-3.0-only`) — voir [`LICENSE`](LICENSE).

Si vous distribuez Argos Architect, ou si vous proposez une version modifiée à des utilisateurs à travers un réseau (Studio, serveurs MCP en HTTP), vous devez leur donner accès au code source correspondant sous la même licence. Les versions publiées jusqu'à la 0.8.0 restent disponibles sous Apache License 2.0.

La police [Inter](https://rsms.me/inter/) est livrée avec l'outil sous [SIL Open Font License 1.1](src/myarchitec/common/fonts/OFL.txt).
