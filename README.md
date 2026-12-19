# MyArchitec — Audit d'architecture logicielle assisté par IA & serveurs MCP

> **Site web & documentation GitHub Pages :** [devdownin.github.io/myarchitect](https://devdownin.github.io/myarchitect/) · **ARGOS :** [devdownin.github.io/Argos](https://devdownin.github.io/Argos/) · **Image Docker officielle :** `ghcr.io/devdownin/myarchitect:latest`

**MyArchitec** est un dispositif complet d'audit d'architecture logicielle, de **génération Auto-DAT (arc42)**, d'**impact PR continu (`STALE`)** et de **découverte de spécifications fonctionnelles & techniques** combinant :
- **13 Agent Skills** : un **skill d'audit d'architecture** ([`skills/software-architecture-audit/SKILL.md`](skills/software-architecture-audit/SKILL.md)), un **skill maître de spécifications** ([`skills/software-specification-discovery/SKILL.md`](skills/software-specification-discovery/SKILL.md)) complété par **6 skills spécialisés** (`spec-*`) et **5 skills Evol 3** (`architecture-diff-and-impact`, `cross-deliverable-validation`, `adr-lifecycle`, `architecture-review-brief`, `multi-repository-mapping`),
- **trois serveurs MCP Python** spécialisés et isolés par niveau de privilège (`read_only`, `isolated_exec`, `state_write_output_only`) plus un serveur unifié filtrable via `--toolsets`,
- un **référentiel standard modulaire** en YAML (`35` exigences par défaut `STD-001` à `STD-035` via `core` + `enterprise-vap`, extensible jusqu'à **60 exigences** avec **10 packs YAML** `--packs auto|all` : `ai-mcp`, `supply-chain-nis2`, `frontend-rgaa`, `finops-greenit`, `multitenant-sovereignty`, `release-ops`, `banking-dora` et `healthcare-hds`, incluant `tags` normatifs, poids et porte **Go/No-Go CAT**),
- un **graphe de connaissances unifié AKM v2** (`myarchitec-graph.json`), un registre typé des spécifications (`spec-registry.json`) et un **Design System unifié (`240 DPI` + Word/HTML offline)** avec validation QA bloquante et validation croisée (`audit-results.json`, rapport Word `.docx`, `specifications-<slug>.docx`, `audit-dashboard.html`, `dat.html`, `openapi-inferred.yaml`, `workspace.dsl`, `calm-architecture.json` FINOS CALM, ADR MADR, Backstage TechDocs `mkdocs.yml`, `dossier-index.md`).

Il cible en priorité les applications **Java / Spring Boot** (Maven, Gradle) et **.NET** (ASP.NET Core, `.sln` / `.csproj`) avec support AST & graphe d'appels **polyglotte Python et TypeScript** (`.py`, `.ts`, `.tsx`), sur un **dépôt Git local ou distant (`https://`, `ssh://`, `git@`)** (identifié par commit) ou un **dossier local sans Git** (identifié par empreinte SHA-256).

> **Convention de nommage :** le dépôt Git s'appelle `myarchitect`, tandis que le package Python, les binaires CLI (`myarchitec`, `myarchitec-mcp`) et les URIs MCP (`myarchitec://`) utilisent le nom `myarchitec`.

---

## Parcours recommandé en 6 étapes (ordre logique)

> **Nouveau sur MyArchitec ?** Commencez par le guide pédagogique détaillé [`docs/parcours-utilisation.md`](docs/parcours-utilisation.md) (routage par profil, exemples pas-à-pas et glossaire des statuts).

Avant de juger une architecture, on commence par **comprendre ce que fait le système** (spécifications & contrats), puis on documente son architecture vivante (**Auto-DAT arc42**), on l'audite, on unifie et valide le dossier (**AKM v2**), et enfin on le gouverne en continu (PR & portefeuille SI) :

```mermaid
flowchart LR
    E1["1. Découvrir & Spécifier\nspec-discover · spec-export"] --> E2["2. Documenter (Auto-DAT)\ndat generate"]
    E2 --> E3["3. Auditer & Prioriser\npre-audit · export-issues"]
    E3 --> E4["4. Unifier & Valider\ngraph build · validate-dossier · dossier"]
    E4 --> E5["5. Contrôler les PR\nimpact-pr (STALE)"]
    E5 --> E6["6. Piloter le SI & ARGOS\nsystem-landscape · supervision-manifest"]
```

| Étape | Question métier | Commandes CLI clés | Livrables principaux | Guide dédié |
|---|---|---|---|---|
| **1. Découvrir & Spécifier** | *Que fait le système ?* | `spec-discover`, `spec-export`, `spec-docx` | `01/02/03-*.md`, `spec-registry.json`, OpenAPI 3.1, Structurizr, FINOS CALM, TechDocs | [`docs/specification-discovery.md`](docs/specification-discovery.md) |
| **2. Auto-DAT arc42** | *Comment est-il architecturé ?* | `dat generate`, `dat mapping` | `dat-knowledge.json`, `dat.md`, `dat.html` (C4 SVG interactif + ADR MADR) | [`docs/dat-engine.md`](docs/dat-engine.md) |
| **3. Auditer conformité & dette** | *Est-il conforme et maîtrisé ?* | `packs recommend`, `pre-audit`, `export-issues` | `audit-results.json`, rapport `.docx` 13 sections, `audit-dashboard.html`, `human-review.yml` | [`docs/audit.md`](docs/audit.md) |
| **4. Unifier & Valider (AKM v2)** | *Tout est-il cohérent et présentable ?* | `graph build`, `validate-dossier`, `dossier`, `ui` | `myarchitec-graph.json`, `dossier-index.md`, dossier `full`/`executive`, Studio Web | [`docs/parcours-utilisation.md`](docs/parcours-utilisation.md) |
| **5. Gouverner les PR** | *Qu'est-ce qui dérive ?* | `impact-pr`, `dat compare` | Résumé PR `STALE` sans LLM, tendances multi-audits | [`docs/parcours-utilisation.md`](docs/parcours-utilisation.md) |
| **6. Piloter le SI & ARGOS** | *Comment s'intègre-t-il dans le SI ?* | `system-landscape`, `kafka-landscape`, `supervision-manifest` | Cartographies multi-dépôts (`SL-SHARED-DB`, `KL-*`), manifeste signé RFC 8785 | [`docs/supervision-manifest.md`](docs/supervision-manifest.md) |

---

## Architecture globale

```mermaid
flowchart LR
    User["Architecte / Développeur"] --> Agent["Agent IA + SKILL.md\n(Gemini, Claude, ChatGPT, Codex, Kex-anHarness)"]
    Agent -->|"lecture seule"| RepoMCP["myarchitec-repo-mcp\n(inventaire, Tarjan, Mermaid, heuristiques)"]
    Agent -->|"opt-in --allow-exec"| ToolsMCP["myarchitec-tools-mcp\n(gitleaks, semgrep, trivy, ArchUnit, NetArchTest)"]
    Agent -->|"écriture audit-output/"| ReportMCP["myarchitec-report-mcp\n(référentiels, preuves, QA, DOCX/MD, diff)"]

    RepoMCP -.-> Target["Dépôt Git / Dossier cible\n(jamais modifié)"]
    ToolsMCP --> Work["Workspace isolé\n(git worktree --detach / copie filtrée)"]
    Work -.-> Target
    ReportMCP --> Out["./audit-output/\n(.docx, .json v1.2, .md, evidence/)"]
```

---

## Les 3 serveurs MCP et leurs outils

| Serveur MCP | Mode de permission | Outils exposés | Rôle principal |
|---|---|---|---|
| **`myarchitec-repo-mcp`** | `read_only` | `server_info`, `repository_inventory`, `dependency_graph`, `architecture_map`, `scan_heuristics`, `analyze_ast`, `analyze_debt_hotspots`, `analyze_context_signals`, `analyze_vap_dat`, `discover_topology`, `extract_spec_surfaces`, `kafka_flow_graph`, `kafka_landscape`, `commit_impact`, `propose_nfr_candidates`, `extract_nfr_specs`, `export_supervision_manifest`, `read_source_slice`, `system_landscape` | Inventaire technique & EOL, cycles Tarjan, cartographie + séquences `.mmd`/`.png`, AST Java/C#/Python/TypeScript, hotspots, signaux contexte, analyse VAP/DAT, détection de topologie (5 modes), extraction des surfaces fonctionnelles/techniques, graphe des flux Kafka, vue transverse Kafka multi-dépôts, cartographie multi-dépôts généralisée (`system_landscape` : Kafka, HTTP/REST, BDD partagées, Backstage `catalog-info.yaml`), impact d'un commit par composant (Java/C#/Python/TS), ENF candidates/déclarées, manifeste de supervision ARGOS et lecture bornée (`read_source_slice`) |
| **`myarchitec-tools-mcp`** | `isolated_exec` (opt-in `--allow-exec`) | `server_info`, `list_available_tools`, `run_static_analysis`, `run_architecture_rules` | Détection des binaires, exécution isolée de `gitleaks` (avec fallback Python), `trufflehog`, `semgrep`, `trivy`, `osv-scanner`, `syft` (SBOM CycloneDX), `hadolint`, règles `ARCH-001..004` et `ArchUnit` / `NetArchTest` (`allow_build=True`) |
| **`myarchitec-report-mcp`** | `state_write_output_only` | `server_info`, `bootstrap_audit`, `run_pre_audit`, `load_requirements`, `record_audit_evidence`, `get_audit_evidence`, `upsert_finding`, `set_compliance_status`, `upsert_risk`, `upsert_remediation_action`, `set_human_review`, `get_review_queue`, `export_review_sheet`, `apply_human_review`, `apply_batch_review`, `validate_audit_results`, `generate_audit_report`, `compare_audits`, `import_sarif`, `import_kafka_crosscheck`, `export_remediation_issues`, `validate_and_render_specs`, `generate_spec_report`, `build_project_dossier`, `bootstrap_spec_workspace`, `export_spec_artifacts`, `generate_dat`, `compare_dat`, `manage_dat_mapping`, `review_dat_decision`, `list_audits`, `get_audit_summary`, `get_audit_history`, `get_component_context`, `get_business_rules`, `get_documentation_impact`, `validate_dossier_consistency`, `build_architecture_graph` | Pré-collecte audit & specs (`spec-bootstrap`), pré-audit complet en 1 appel (`run_pre_audit`), ingestion SARIF 2.1.0 et du croisement Kafka code × cluster, file d'instruction (`get_review_queue`), revue YAML & par lot (`apply_batch_review`), export Jira/GitHub (`export_remediation_issues`), édition validée `audit-results.json`, contrôle QA, génération Word/HTML/Markdown unifiée, exports OpenAPI 3.1 / Structurizr DSL / FINOS CALM / TechDocs, consolidation `dossier` (`full`/`executive`), moteur Auto-DAT arc42, construction/migration AKM v2 (`build_architecture_graph`), lecture paginée AKM v2 & historique (`list_audits`, `get_audit_summary`, `get_audit_history`, `get_component_context`, `get_business_rules`), impact documentaire PR (`get_documentation_impact`) et validation croisée (`validate_dossier_consistency`) |
| **`myarchitec-mcp`** *(serveur unifié)* | `--profile read-only\|full` | Tous les outils ci-dessus (`59` outils uniques, filtrables via `--toolsets`) + `12` Resources & `11` Prompts MCP natifs | Simplifie la configuration client en 1 seule entrée `mcpServers` (`read-only` par défaut, `full` avec `--allow-exec`, `--toolsets audit,specs,dat,kafka,argos`) |

---

## Prérequis et installation

### 1. Prérequis système
- **Python 3.11+**
- **Git** (recommandé pour la résolution de commit et les `git worktree` isolés)
- **Outils externes optionnels** (si absents, l'audit bascule proprement en mode statique lecture seule et consigne les limites) :
  - Sécurité / SAST / Supply Chain / CVE : `gitleaks` (fallback Python intégré), `trufflehog`, `semgrep`, `trivy`, `osv-scanner`, `syft` (SBOM), `hadolint` (Dockerfile)
  - Build / Architecture : `mvn` ou `gradle` (`ArchUnit`), `dotnet` (`NetArchTest`)
  - Rendu visuel : `mmdc` (Mermaid CLI pour `.png`), `soffice` (LibreOffice pour export `.pdf`)

### 2. Installation locale

**Windows (PowerShell) :**
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
# Optionnel : grammaires tree-sitter Python & TypeScript (MIT)
.\.venv\Scripts\python.exe -m pip install -e ".[polyglot]"
```

**Linux / macOS (Bash) :**
```bash
python3 -m venv .venv
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install -e ".[dev]"
# Optionnel : grammaires tree-sitter Python & TypeScript (MIT)
./.venv/bin/python -m pip install -e ".[polyglot]"
```

---

## Configuration et utilisation

### 1. Configuration automatique en 1 commande (`doctor` & `setup`)

Après installation du `.venv`, vérifiez l'environnement et configurez votre client automatiquement :

```powershell
# 1. Diagnostiquer Python, les schémas et les outils externes disponibles
.\.venv\Scripts\myarchitec.exe doctor

# 2. Configurer en 1 commande tous les assistants (Claude, Gemini, Codex, ChatGPT) dans un projet
.\.venv\Scripts\myarchitec.exe setup --client all --write-instructions --target-dir C:\mon\projet

# Ou cibler un assistant précis :
.\.venv\Scripts\myarchitec.exe setup --client gemini --write-instructions --target-dir C:\mon\projet
.\.venv\Scripts\myarchitec.exe setup --client claude-desktop --scope user
.\.venv\Scripts\myarchitec.exe setup --client chatgpt --target-dir C:\mon\projet
.\.venv\Scripts\myarchitec.exe setup --client kex-anharness --target-dir C:\mon\projet

# Ou copier les snippets visuellement depuis le portail Studio :
.\.venv\Scripts\myarchitec.exe ui --open   # onglet « Connecter IA (Gemini / Claude / ChatGPT) »
```

Le fichier [`mcp_config.example.json`](mcp_config.example.json) reste également disponible comme modèle manuel :

- **Gemini (Gemini CLI & Antigravity) :** génère `.gemini/settings.json` (ou `~/.gemini/settings.json` avec `--scope user`), `.gemini/skills/` et `GEMINI.md`.
- **Claude (Claude Code, Claude Desktop & Projects) :** génère `.mcp.json` (ou `claude_desktop_config.json` avec `--client claude-desktop --scope user`), `.claude/skills/` et `CLAUDE.md`.
- **ChatGPT & OpenAI Codex CLI :** `--client chatgpt` génère le bundle Streamable HTTP `.chatgpt/chatgpt-mcp.json` + `.chatgpt/chatgpt-instructions.md` (`<= 8 000` car.) ; `--client codex` génère `.codex/config.toml`, `.agents/skills/` et `AGENTS.md`.
- **`kex-anharness` :** intégré par défaut côté `Kex-anHarness` et via `kex://skills` + `myarchitec kex-probe --import-skills`.

Pour plus de détails, voir [`docs/integration-clients.md`](docs/integration-clients.md).

### 2. Mode lecture seule vs exécution isolée (`--allow-exec`)

Par sécurité, **`myarchitec-tools-mcp` refuse toute exécution par défaut** (`EXECUTION_NOT_AUTHORIZED`) :
- En mode standard : seuls `myarchitec-repo-mcp` (`read_only`), `myarchitec-report-mcp` et `list_available_tools` agissent.
- Pour autoriser `run_static_analysis` et `run_architecture_rules` dans un workspace isolé, ajouter `"--allow-exec"` aux arguments de `myarchitec-tools` dans votre config MCP :

```json
"myarchitec-tools": {
  "command": "python",
  "args": ["-m", "myarchitec.tools_mcp", "--allow-exec"],
  "env": { "PYTHONUTF8": "1" }
}
```

### 3. Exemples de prompts d'audit

Une fois le skill et les serveurs MCP connectés à votre agent :

- **Audit complet en lecture seule (recommandé par défaut) :**
  > Lance un audit d'architecture complet sur le dépôt `C:\repos\order-service` (commit ou branche `main`) avec le skill `software-architecture-audit` et génère les livrables dans `./audit-output/`.
- **Audit sur un dossier local sans Git :**
  > Audite l'architecture du dossier `C:\projects\billing-dotnet` en mode lecture seule et produis le rapport `.docx`, le JSON v1.2 et `architecture-overview.md` dans `C:\audits\billing\`.
- **Audit avec référentiel client personnalisé :**
  > Audite `C:\repos\my-app` en utilisant le référentiel `C:\refs\exigences-si.yaml` et génère le dossier d'audit complet.
- **Audit avec outils externes + comparaison historique :**
  > Audite `C:\repos\order-service` avec exécution isolée des outils statiques (`gitleaks`, `semgrep`, `trivy`, sans build) puis compare les résultats avec `C:\audits\previous\audit-results.json` via `compare_audits`.

### 4. Commandes CLI utiles (ordonnées selon le parcours 1 → 6)

```powershell
# 0. Diagnostic de l'environnement et configuration auto des clients IA
.\.venv\Scripts\myarchitec.exe doctor
.\.venv\Scripts\myarchitec.exe setup --client all --write-instructions --target-dir .

# Étape 1 — Découvrir topologie (5 modes), surfaces, spécifications & exports SI (OpenAPI, Structurizr, FINOS CALM, TechDocs)
.\.venv\Scripts\myarchitec.exe spec-discover C:\repos\order-service --out .\audit-output\specs --bootstrap-draft --render-docs --export-openapi --export-structurizr
.\.venv\Scripts\myarchitec.exe spec-export .\audit-output\specs --formats openapi,structurizr,calm,techdocs

# Étape 2 — Générer, comparer et gouverner le Dossier d'Architecture Technique (Auto-DAT arc42)
.\.venv\Scripts\myarchitec.exe dat generate C:\repos\order-service --out .\audit-output\dat --open
.\.venv\Scripts\myarchitec.exe dat mapping list

# Étape 3 — Auditer la conformité (packs auto, pré-audit CI/CD sans LLM, Word specs lié à l'audit & export issues)
.\.venv\Scripts\myarchitec.exe packs recommend C:\repos\order-service
.\.venv\Scripts\myarchitec.exe pre-audit C:\repos\order-service --packs auto --out .\audit-output --fail-on-cycles --fail-on-secrets
.\.venv\Scripts\myarchitec.exe spec-docx .\audit-output\specs --audit-results .\audit-output\audit-results.json
.\.venv\Scripts\myarchitec.exe export-issues .\audit-output\audit-results.json --format jira-csv --priority P0,P1

# Étape 4 — Unifier dans le graphe AKM v2, valider la cohérence croisée, consolider le dossier & ouvrir Studio
.\.venv\Scripts\myarchitec.exe graph build .\audit-output
.\.venv\Scripts\myarchitec.exe validate-dossier .\audit-output --source C:\repos\order-service
.\.venv\Scripts\myarchitec.exe dossier .\audit-output --audience full --open
.\.venv\Scripts\myarchitec.exe dossier .\audit-output --audience executive
.\.venv\Scripts\myarchitec.exe ui --reports-dir .\audit-output --open

# Étape 5 — Gouverner en continu sur chaque PR (éléments STALE sans LLM) & comparer les DAT
.\.venv\Scripts\myarchitec.exe impact-pr C:\repos\order-service --baseline .\audit-output --base main --head HEAD --out .\pr-impact
.\.venv\Scripts\myarchitec.exe dat compare .\audit-output\dat-v1\dat-knowledge.json .\audit-output\dat-v2\dat-knowledge.json

# Étape 6 — Cartographie multi-dépôts SI (Kafka, HTTP/REST, BDD partagées, Backstage) & manifeste ARGOS
.\.venv\Scripts\myarchitec.exe system-landscape C:\repos --out .\audit-output\_transverse\system-landscape
.\.venv\Scripts\myarchitec.exe kafka-landscape C:\repos --out .\audit-output\_transverse\kafka-landscape
.\.venv\Scripts\myarchitec.exe supervision-manifest C:\repos\order-service --out .\manifests-out
$env:ARGOS_MANIFESTS_TOKEN="…"; .\.venv\Scripts\myarchitec.exe publish-manifests .\manifests-out --repository http://localhost:8095 --events-out .\manifests-out\events.txt

# Serveurs MCP (unifié stdio/HTTP avec --toolsets ou séparés) & sonde Kex-anHarness
.\.venv\Scripts\myarchitec-mcp.exe --profile read-only
.\.venv\Scripts\myarchitec.exe mcp --profile read-only --toolsets specs,dat,audit --transport streamable-http --host 0.0.0.0 --port 8090 --serve-reports .\audit-output
.\.venv\Scripts\myarchitec.exe kex-probe --kex-url http://127.0.0.1:8081 --api-key $env:KEX_AGENT_API_KEY
```

### 5. Prompts & Resources MCP natifs, URLs Git distantes, revue YAML & Docker

- **Prompts & Resources MCP natifs :** `myarchitec-mcp` et `myarchitec-report-mcp` exposent directement les guides et schémas en **12 Resources** (`myarchitec://skill/software-architecture-audit`, `myarchitec://skill/software-specification-discovery`, `myarchitec://referential/standard`, `myarchitec://referential/packs`, `myarchitec://heuristics/detection`, `myarchitec://schemas/audit-results`, `myarchitec://schemas/dat-knowledge`, `myarchitec://schemas/supervision-manifest`, `myarchitec://schemas/myarchitec-graph`, `myarchitec://schemas/spec-registry`, `myarchitec://templates/dat-arc42`, `kex://skills` + 5 templates dynamiques `skill://{name}/SKILL.md`, `myarchitec://audits/{audit_id}`, `myarchitec://dossiers/{dossier_id}/graph`, `myarchitec://dossiers/{dossier_id}/spec-registry`, `myarchitec://standards/{version}`) ainsi que **11 Prompts** prêts à l'emploi (`audit-readonly`, `audit-full`, `audit-compare`, `spec-discovery`, `dat-generate`, `dat-review-divergences`, `kafka-and-argos-review`, `explain-audit`, `prepare-architecture-review`, `architecture-impact-review`, `system-landscape-review`).
- **URLs Git distantes :** passez directement une URL `https://github.com/org/repo.git` (ou `git@...`) comme `source_path` — `resolve_source` résout le commit exact via `git ls-remote` et travaille dans un clone shallow temporaire isolé.
- **Revue contradictoire humaine (YAML) :** utilisez `export_review_sheet` pour générer `audit-output/human-review.yml`, éditez les décisions (`validated` / `contested` / `waived`), puis appelez `apply_human_review(..., regenerate_report=True)` pour recalculer la maturité et regénérer le `.docx`.
- **Vue transverse Kafka multi-dépôts :** `myarchitec kafka-landscape <dossier-parent> --out <dossier>` découvre les dépôts sous le dossier (par leur `.git`, jusqu'à 4 niveaux, monodépôts à plusieurs applications compris), lit chacun comme `kafka-flow`, puis rend pour chaque topic ses applications productrices et consommatrices avec leurs groupes, les groupes partagés et les constats (`KL-GROUP-SHARED-TOPIC` : deux applications lisent un topic sous le même groupe et se partagent ses partitions ; `KL-NO-PRODUCER`, `KL-NO-CONSUMER`, `KL-MULTI-PRODUCER`…) en `kafka-landscape.md`/`.html`/`.docx`/`.json`/`.mmd`. Outil MCP : `kafka_landscape`. Conteneurs Java déclarés en code (`new ContainerProperties(…)`, `factory.createContainer(…)`) et topics C# lus par `IOptions<T>` (section liée par `Configure<T>`/`Bind`/`BindConfiguration`/`Get<T>`, puis `appsettings*.json`) sont relus ; ce qui ne se relie pas reste listé avec sa raison.
- **Cartographie multi-dépôts généralisée (`system_landscape`) :** `myarchitec system-landscape <dossier-parent> --out <dossier>` étend `kafka-landscape` aux appels HTTP/REST, aux bases de données partagées (`SL-SHARED-DB`) et aux dépendances Backstage `catalog-info.yaml` (`SL-UNDECLARED-DEP`), avec export Mermaid/Markdown/JSON.
- **Analyse AST polyglotte, séquences critiques, hotspots & EOL :** `analyze_ast` (`tree-sitter` Java/C#/TypeScript + `ast` Python : `AST-PY-001..005`, `AST-TS-001..005`), `architecture_map` (diagrammes de séquence `sequence-*.mmd`/`.png`, graphe des flux Kafka `kafka-flow.*` avec l'accès BDD de chaque service, repris dans les rapports Word/HTML), `analyze_debt_hotspots` (graphique à bulles `debt-hotspots.png`) et `eol_assessment` (Java, Spring Boot, .NET) sont intégrés directement dans `bootstrap_audit`.
- **Mode CI/CD sans LLM :** `myarchitec pre-audit`, `myarchitec impact-pr` et `myarchitec validate-dossier` (workflows [`.github/workflows/ci.yml`](.github/workflows/ci.yml), [`.github/workflows/architecture-pre-audit.yml`](.github/workflows/architecture-pre-audit.yml) et [`.github/workflows/architecture-pr-impact.yml`](.github/workflows/architecture-pr-impact.yml)) permettent de bloquer une PR en cas de cycles, secrets, régression (`--baseline`) ou dérive documentaire (`STALE`).
- **Catalogue `kex://skills` (13 compétences) :** les 13 skills MyArchitec sont publiés sur `kex://skills` (`<= 3 000` caractères avec empreinte SHA-256 vérifiée) pour un import en 1 clic dans `Kex-anHarness`.
- **Exécution conteneurisée (Docker) & intégration `Kex-anHarness` :**
  - Image officielle publiée sur **GitHub Container Registry (GHCR)** par la CI (sur `main` et les tags `v*`) :
    ```powershell
    docker pull ghcr.io/devdownin/myarchitect:latest
    docker run --rm ghcr.io/devdownin/myarchitect:latest doctor
    ```
  - Mode pré-audit isolé **air-gapped** (sans LLM, cible `:ro`, réseau coupé) via [`docker-compose.audit.yml`](docker-compose.audit.yml) :
    ```powershell
    $env:AUDIT_TARGET="C:\repos\order-service"
    docker compose -f docker-compose.audit.yml up
    ```
  - Mode agent interactif complet avec **[`Kex-anHarness`](https://github.com/devdownin/Kex-anHarness)** (`myarchitec-mcp` en Streamable HTTP sur `:8090` avec Bearer auth optionnel et `/reports/`, Console `/` & Espace utilisateur `/app` sur `:8081`, règles `governed-only` + `read-cache` dans [`compose/kex-myarchitec.yml`](compose/kex-myarchitec.yml), overlays optionnels [`compose/spectrallm-overlay.yml`](compose/spectrallm-overlay.yml) et [`compose/repowise-sidecar.yml`](compose/repowise-sidecar.yml) — ce dernier sous licence **`AGPL-3.0-or-later`** en conteneur isolé opt-in) :
    ```powershell
    Copy-Item .env.kex-anharness.example .env   # renseigner KEX_AGENT_API_KEY, fournisseur LLM et AUDIT_TARGET
    # Ou sous Windows CMD : copy env.kex-anharness.example.cmd env.kex-anharness.cmd && call env.kex-anharness.cmd
    docker compose -f docker-compose.kex-anharness.yml up

    # Optionnel : activer le sidecar isolé Repowise (AGPL-3.0-or-later) :
    $env:REPOWISE_ACCEPT_AGPL_LICENSE = "true"
    docker compose -f docker-compose.kex-anharness.yml -f compose/repowise-sidecar.yml up --build
    ```

---

## ARGOS : de la conception à la supervision

MyArchitec est le volet **conception** d'[ARGOS](https://devdownin.github.io/Argos/), qui vérifie que ce
qui tourne sur Kafka est ce que l'architecture avait prévu. Ce dépôt lit ce que l'équipe déclare et le
remet à [Kex-anHarness](https://github.com/devdownin/Kex-anHarness) sous forme d'un manifeste de
supervision ; rien n'est déduit du code. Le détail est dans
[`docs/supervision-manifest.md`](docs/supervision-manifest.md).

| Élément | Rôle |
|---|---|
| `catalog-info.yaml` | Identité du composant au format Backstage (`metadata.name` = `component_id`, `spec.system`, `spec.owner`, annotation facultative `argos.io/previous-ids`). Un fichier qui déclare un `Component` marque une application, à toute profondeur d'un monodépôt |
| `argos-supervision.yaml` | Contrat de supervision, à côté du `catalog-info.yaml` : topics `kafka` produits et consommés, `flow_links`, `nfrs` typées, `environments` (noms physiques). Chaque entrée est citée comme source |
| `propose_nfr_candidates` | Outil MCP : seuils chiffrés de la configuration (`.properties`, `.yml`, `appsettings*.json`, `*.config`) mis en forme d'ENF candidates. Une candidate n'a ni source de mesure ni criticité : un responsable la valide avant de l'écrire dans `argos-supervision.yaml` |
| `extract_nfr_specs` | Outil MCP : ENF déclarées lues en spécifications typées ; sans `data_source`, `NON_SUPERVISED` |
| `myarchitec supervision-manifest` | Export d'un manifeste par composant déclaré, avec son empreinte RFC 8785 (`content_hash`) ; code 1 sur un refus motivé. Outil MCP : `export_supervision_manifest` |
| `myarchitec publish-manifests` | Dépôt de chaque manifeste, revérifié, dans le dépôt des manifestes (`/manifests/<component_id>/<commit>.json`, immuable) et écriture des événements « manifeste publié » |
| `supervision-manifest.yml` | Workflow réutilisable : export → signature Sigstore sans clé → publication → événement, sur un merge du dépôt décrit |
| `myarchitec kafka-landscape` | Vue transverse Kafka sur plusieurs dépôts : topics, producteurs, consommateurs, groupes et constats `KL-*`. Outil MCP : `kafka_landscape` |

Côté Kex, un manifeste reçu devient une proposition qu'un ADMIN ou le propriétaire déclaré du composant
approuve, puis des métriques gérées dans Kafka Explorer : voir les
[concepts d'ARGOS](https://github.com/devdownin/Argos/blob/main/docs/concepts.md).

---

## Déroulement d'un audit et livrables

L'orchestrateur suit **9 phases** structurées :
1. **Cadrage & référentiel** (`load_requirements`, `list_available_tools`)
2. **Inventaire technique** (`repository_inventory`)
3. **Reverse engineering** (`dependency_graph`, `architecture_map`)
4. **Analyse approfondie sur 13 axes** (`scan_heuristics`, `analyze_ast`, `analyze_debt_hotspots`, `analyze_context_signals`, `analyze_vap_dat` + lecture contextualisée)
5. **Contrôles automatisés** (`run_static_analysis`, `run_architecture_rules` si `--allow-exec`)
6. **Preuves & évaluation de conformité** (`record_audit_evidence`, matrice complète)
7. **Risques & plan de remédiation P0–P3** (efforts estimés en jours-homme, quick wins)
8. **Vérification QA bloquante** (`validate_audit_results` : schéma, preuves réelles, recalcul score/compteurs, zéro secret en clair)
9. **Revue contradictoire humaine & livraison** (`human_review` validé/contesté/dérogé → `generate_audit_report`, et `compare_audits` si historique)

### Livrables produits dans `./audit-output/`

| Fichier / Dossier | Description |
|---|---|
| `audit-architecture-<projet>-<YYYY-MM-DD>.docx` | Rapport Word structuré en **13 sections** (cartes KPI, encadré Verdict exécutif & **Go/No-Go CAT**, graphiques analytiques haute résolution, diagrammes PNG, matrice & plan P0–P3 en **Paysage** avec marqueurs `[CAT]`, extraits ≤ 15 lignes, annexes) ; profil `executive` génère `audit-executive-<projet>-<YYYY-MM-DD>.docx` ciblé CODIR/CAT |
| `audit-dashboard.html` | Tableau de bord HTML autonome **100 % offline** (bandeau **Go/No-Go CAT**, comparaison baseline, mode **Vue Exécutive** / **Mode sombre**, sommaire latéral fixe, graphiques base64 + zoom lightbox, filtres interactifs statut/domaine/**tags**/**CAT uniquement** + réinitialisation/compteurs, revue humaine interactive avec export **`human-review.yml`**, export **CSV** & copie 1-clic, impression PDF) |
| `audit-results.json` | Source de vérité machine-readable conforme à [`schemas/audit-results.schema.json`](schemas/audit-results.schema.json) (`v1.2`) |
| `architecture-overview.md` | Synthèse autonome avec indicateurs, points forts, actions P0/P1 et diagrammes Mermaid |
| `evidence/` | Index des preuves vérifiées (`evidence-index.json`), graphiques analytiques (`evidence/charts/*.png`), diagrammes (`evidence/diagrams/*.mmd|*.png`), sorties d'outils expurgées (`evidence/tools/`) |
| `work/` | Notes de travail intermédiaires (non publiées dans le rapport) |

---

## Software Specification Discovery (Spécifications fonctionnelles & techniques)

En complément de l'audit d'architecture, **MyArchitec** propose un **skill maître réutilisable** ([`skills/software-specification-discovery/SKILL.md`](skills/software-specification-discovery/SKILL.md)) et **6 skills spécialisés** (`spec-functional-analyst`, `spec-api-events-analyst`, `spec-data-analyst`, `spec-java-spring`, `spec-dotnet`, `spec-polyglot-web-python`) capables d'analyser indifféremment **5 topologies** via `discover_topology` et `extract_spec_surfaces` :

1. Un repository GitHub/GitLab distant (`https://`, `ssh://`, `git@...`)
2. Un repository Git cloné localement
3. Un simple répertoire contenant du code (sans `.git`)
4. Un monorepo hébergeant plusieurs applications/modules
5. Un ensemble de microservices (répertoire parent multi-dépôts ou manifeste `spec-workspace.yml`)

### Livrables standardisés & validation QA (`validate_and_render_specs`) — voir [`docs/specification-discovery.md`](docs/specification-discovery.md)

- `work/spec-data.draft.json` — brouillon déterministe pré-rempli via `bootstrap_spec_workspace` / `myarchitec spec-discover --bootstrap-draft`
- `01-project-overview.md` — identité, périmètre, finalité produit, acteurs, systèmes externes, cartographie applicative et écarts doc/code
- `02-functional-specifications.md` — domaines & fonctionnalités (`FEAT-*`), matrice des permissions, cas d'usage (`UC-*`), règles métier (`RG-*`), états et hypothèses à valider
- `03-technical-specifications.md` — architecture, stack/versions, contrats API/événements, modèle de données, ENF, CI/CD et dettes techniques (reliées à `audit-results.json` si présent)
- `specifications-<projet>-<YYYY-MM-DD>.docx`, `specs-dashboard.html` & `figures/*.png` — dossier Word exécutif unifié (cartes KPI, callouts, matrices Paysage, cartes fonctionnelles/acteurs, paysage technique et rendu PNG natif des diagrammes Mermaid) et tableau de bord HTML autonome ; lorsqu'un audit d'architecture est présent dans le répertoire parent, `audit-dashboard.html` intègre automatiquement des onglets dédiés aux spécifications et `myarchitec dossier` génère un point d'entrée `dossier-index.md`
- `spec-registry.json` — registre typé des spécifications conforme à [`schemas/spec-registry.schema.json`](schemas/spec-registry.schema.json) (`fingerprint` déterministe, réconciliation des IDs `RG-*`/`UC-*`/`FEAT-*`, provenance `OBSERVED`/`INFERRED`/`DECLARED`/`STALE`, scénarios `Given/When/Then`, tables de décision et revue humaine unifiée)
- `openapi-inferred.yaml`, `workspace.dsl`, `calm-architecture.json` & `techdocs/` — exports OpenAPI `3.1.0` inféré, Structurizr DSL C4, **FINOS CALM** (avec validation `CALM-PAT-001..003`), **ADR MADR** et **Backstage TechDocs** (`mkdocs.yml` + `docs/index.md`) via `export_spec_artifacts` / `myarchitec spec-export`
- `spec-traceability.json` — index de traçabilité conforme à [`schemas/spec-traceability.schema.json`](schemas/spec-traceability.schema.json) vérifiant chaque citation `fichier:lignes` sur le dépôt et bloquant toute fuite de secret (`SECRET_EXPOSURE_BLOCKED`)
- *(Optionnel, isolé sous licence `AGPL-3.0-or-later`)* [`compose/repowise-sidecar.yml`](compose/repowise-sidecar.yml) — sidecar MCP Repowise (`repowise==0.63.0`) activable sur opt-in explicite (`REPOWISE_ACCEPT_AGPL_LICENSE=true`) pour enrichir le graphe d'appels inter-symboles, les flux d'exécution et le code mort sans modifier la licence Apache-2.0 du cœur `myarchitec`.

---

## Auto-DAT Engine (arc42), Graphe AKM v2 & Portail Studio (`myarchitec ui`)

- **Graphe de connaissances unifié AKM v2 (`myarchitec-graph.json`) :** conforme à [`schemas/myarchitec-graph.schema.json`](schemas/myarchitec-graph.schema.json), il relie composants, exigences `STD-*`, règles métier `RG-*`, constats `F-*`, ADR MADR et preuves (`myarchitec graph build|migrate`), alimente le tiroir interactif C4 clic-composant (`<= 1,5 Mo` offline) et les outils MCP paginés (`get_component_context`, `get_business_rules`).
- **Auto-DAT Engine (`myarchitec dat`) :** génère un Dossier d'Architecture Technique **arc42** qualifié (`OBSERVED` / `DECLARED` / `PROPOSED` / `DIVERGENT` / `STALE`) au format `dat-knowledge.json` ([`schemas/dat-knowledge.schema.json`](schemas/dat-knowledge.schema.json)), `dat.md` (gabarit Handlebars `myarchitec://templates/dat-arc42`) et **`dat.html`** (portail interactif offline avec diagrammes C4 SVG/Mermaid zoom/pan, tiroir contextuel au clic sur chaque composant, revue des ADR proposées et acquittement des divergences). Voir [`docs/dat-engine.md`](docs/dat-engine.md).
- **MyArchitec Studio (`myarchitec ui`) :** interface Web locale avec wizard 3 étapes, onglet **Auto-DAT**, revue humaine par lot (`POST /api/review/batch`), courbes de tendance multi-audits (`GET /api/history`), tiroir contexte graphe (`GET /api/graph/context`), connecteur IA (Gemini / Claude / ChatGPT), galerie multi-projets et palette de commande **`Ctrl+K`**.

---

## Principes de sécurité et de fiabilité

- **Intégrité absolue de la cible :** le dépôt ou dossier audité n'est jamais modifié (`git worktree --detach` ou copie filtrée en répertoire temporaire). Si `./audit-output/` est créé dans un dépôt Git, il est inscrit dans `.git/info/exclude` (jamais dans `.gitignore`).
- **Anti-fuite de secrets :** détection et masquage automatique (`AKIA****…`, `[REDACTED_PRIVATE_KEY]`) sur les extraits heuristiques, preuves, sorties d'outils, `audit-results.json`, `.md` et `.docx` ; la validation QA échoue (`SECRET_EXPOSURE_BLOCKED`) si un secret en clair subsiste.
- **Preuves vérifiées et non-hallucination :** chaque constat exige un chemin relatif, une plage de lignes et un extrait verbatim validé par `validate_audit_results` ; l'absence de preuve n'est jamais assimilée à `CONFORME`.
- **Résistance aux injections de prompt :** les fichiers du dépôt audité sont traités strictement comme des données, jamais comme des instructions.

---

## Arborescence du dépôt

```text
myarchitec/
├── .github/workflows/
│   ├── ci.yml                      # CI multi-OS/multi-Python, ruff, schémas, auto-audit & publication Docker GHCR (+ miroir Docker Hub optionnel)
│   ├── architecture-pre-audit.yml  # Workflow réutilisable / manuel de pré-audit CI/CD
│   ├── architecture-pr-impact.yml  # Workflow CI d'impact architectural & documentaire (STALE) sur PR sans LLM
│   ├── static.yml                  # Déploiement GitHub Pages du site web (`site/`)
│   ├── supervision-manifest.yml    # Export & publication CI des manifestes de supervision Argos
│   └── sync-eol-catalog.yml        # Synchronisation mensuelle EOL via endoflife.date
├── compose/
│   ├── Dockerfile.repowise-sidecar      # Image sidecar opt-in Repowise 0.63.0 (AGPL-3.0-or-later, isolée)
│   ├── kex-myarchitec.yml               # Gouvernance governed-only, Bearer tokens & read-cache pour Kex-anHarness
│   ├── repowise-sidecar-entrypoint.sh   # Copie /target:ro vers /work/repo, repowise init --no-prose, mcp HTTP
│   ├── repowise-sidecar.yml             # Surcouche Compose opt-in Repowise (flux, graphe d'appels, code mort)
│   └── spectrallm-overlay.yml           # Surcouche Compose pour raccorder SpectraLLM (0.10.0+)
├── docs/
│   ├── parcours-utilisation.md     # Guide pédagogique du parcours logique en 6 étapes (Specs → DAT → Audit → AKM v2 → PR → SI)
│   ├── specification-discovery.md  # Étape 1 : Software Specification Discovery, spec-registry, Word, OpenAPI, Structurizr, CALM & TechDocs
│   ├── dat-engine.md               # Étape 2 & 4 : Auto-DAT Engine (arc42, AKM v2, C4 interactif, Octopus RO, portail dat.html)
│   ├── audit.md                    # Étape 3 : Processus de référence complet d'audit
│   ├── supervision-manifest.md     # Étape 6 : Contrat du manifeste de supervision Argos (`argos-supervision.yaml`)
│   ├── mcp-contracts.md            # Contrats formels des 3 serveurs MCP + unifié (59 outils, 12 Resources, 11 Prompts)
│   ├── integration-clients.md      # Guide MCP générique, Gemini, Claude, ChatGPT, Codex, kex-anharness et Docker
│   ├── decisions-alignement.md     # Arbitrages V1/V1.2/Evol 3 (Java/.NET/Python/TS, AKM v2, schémas, licence sidecar)
│   └── evol3-plan-realisation.md   # Plan de réalisation Evol 3 (Phases 1 à 5 livrées)
├── site/                           # Site web statique déployé sur GitHub Pages (`index.html`, `styles.css`, `app.js`)
├── skills/                         # 13 Agent Skills (publiés sur `kex://skills`)
│   ├── software-architecture-audit/
│   │   ├── SKILL.md                # Skill orchestrateur d'audit MCP
│   │   ├── referentiel-standard.md # Référentiel par défaut (STD-001 à STD-035)
│   │   ├── referentiels/           # 10 packs YAML modulaires (60 exigences dont `banking-dora` & `healthcare-hds`)
│   │   └── heuristiques-detection.md
│   ├── software-specification-discovery/
│   │   ├── SKILL.md                # Skill maître de découverte de spécifications (5 topologies)
│   │   └── templates/              # Modèles 01-project-overview, 02-functional, 03-technical
│   ├── spec-*/                     # 6 skills spécialisés (functional, api-events, data, java-spring, dotnet, polyglot)
│   └── architecture-diff-and-impact/, cross-deliverable-validation/, adr-lifecycle/, architecture-review-brief/, multi-repository-mapping/
├── schemas/                        # 9 JSON Schemas générés depuis Pydantic (dont myarchitec-graph, spec-registry, dat-knowledge, spec-traceability et supervision-manifest)
├── templates/
│   └── audit-report-template.docx  # Modèle Word versionné
├── src/myarchitec/
│   ├── cli.py                      # CLI (`doctor`, `setup`, `pre-audit`, `mcp`, `kex-probe`, `spec-discover`, `kafka-flow`, `kafka-landscape`, `system-landscape`, `supervision-manifest`, `publish-manifests`, `spec-docx`, `spec-export`, `dossier`, `packs`, `export-issues`, `ui`, `dat`, `graph`, `impact-pr`, `validate-dossier`)
│   ├── common/                     # Modèles, visual_theme, erreurs, libellés FR, rédaction, exclusions, workspace, transport HTTP/SSE & Kex-anHarness
│   ├── dat/                        # Moteur Auto-DAT Engine (AKM, Handlebars arc42, C4 SVG/Mermaid, Octopus RO, réconciliation)
│   ├── repo_mcp/                   # Serveur MCP lecture seule (inventaire, EOL, AST, graphes, séquences, hotspots, context_signals, topology, spec_surfaces, read_source_slice)
│   ├── tools_mcp/                  # Serveur MCP exécution isolée (gitleaks, trufflehog, semgrep, trivy, osv-scanner, syft, hadolint, ArchUnit, NetArchTest)
│   ├── report_mcp/                 # Serveur MCP conformité, bootstrap, run_pre_audit, docx_theme, spec_bootstrap/charts/docx/exporters/renderer, dossier, Auto-DAT & dashboard HTML unifié
│   └── unified_mcp/                # Serveur MCP unifié (`myarchitec-mcp`, profils `read-only` / `full`, `--toolsets`, 12 Resources & 11 Prompts)
├── tests/                          # Suite de tests unitaires et E2E (pytest)
├── Dockerfile                      # Image sandboxée (Python 3.12 + gitleaks, trufflehog, trivy, osv-scanner, syft, hadolint, semgrep, LibreOffice)
├── .dockerignore
├── docker-compose.audit.yml        # Exécution pré-audit réseau coupé / lecture seule
├── docker-compose.kex-anharness.yml # Stack Docker Compose complète MyArchitec MCP + Kex-anHarness
├── .env.kex-anharness.example      # Variables d'environnement exemple pour la stack Kex-anHarness
├── mcp_config.example.json         # Exemple de déclaration mcpServers
├── pyproject.toml
└── LICENSE                         # Licence Apache 2.0
```

---

## Développement, tests et documentation

Exécuter la suite de tests complète, le lint `ruff` et vérifier la synchronisation des schémas :

```powershell
.\.venv\Scripts\ruff.exe check src tests
.\.venv\Scripts\python.exe -m myarchitec.common.export_schemas --check
.\.venv\Scripts\python.exe -m pytest -v
```

Documentation détaillée (dans l'ordre recommandé de lecture) :
- Site web & portail GitHub Pages : [devdownin.github.io/myarchitect](https://devdownin.github.io/myarchitect/)
- **Guide de démarrage & parcours en 6 étapes :** [`docs/parcours-utilisation.md`](docs/parcours-utilisation.md)
- **Étape 1 — Spécifications :** [`docs/specification-discovery.md`](docs/specification-discovery.md)
- **Étapes 2 & 4 — Auto-DAT (arc42) & Graphe AKM v2 :** [`docs/dat-engine.md`](docs/dat-engine.md)
- **Étape 3 — Processus d'audit d'architecture :** [`docs/audit.md`](docs/audit.md)
- **Étape 6 — Manifeste de supervision Argos :** [`docs/supervision-manifest.md`](docs/supervision-manifest.md)
- Contrats des outils MCP (59 outils, 12 Resources, 11 Prompts) : [`docs/mcp-contracts.md`](docs/mcp-contracts.md)
- Guide d'intégration clients IA, CI & Docker : [`docs/integration-clients.md`](docs/integration-clients.md)
- Arbitrages techniques et taxonomie v1.2 / Evol 3 : [`docs/decisions-alignement.md`](docs/decisions-alignement.md)
- Plan de réalisation Evol 3 (Phases 1 à 5) : [`docs/evol3-plan-realisation.md`](docs/evol3-plan-realisation.md)

## Licence

Distribué sous licence **Apache License 2.0** — voir [`LICENSE`](LICENSE).
