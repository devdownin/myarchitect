# MyArchitec — Audit d'architecture logicielle assisté par IA & serveurs MCP

**MyArchitec** est un dispositif complet d'audit d'architecture logicielle combinant :
- un **skill d'orchestration IA** ([`skills/software-architecture-audit/SKILL.md`](skills/software-architecture-audit/SKILL.md)),
- **trois serveurs MCP Python** spécialisés et isolés par niveau de privilège (`read_only`, `isolated_exec`, `state_write_output_only`),
- un **référentiel standard** de 27 exigences (`STD-001` à `STD-027`, extensible par référentiel client),
- un **moteur de validation QA bloquant** et un **générateur de livrables graphiques** (`.docx` 13 sections avec cartes KPI, graphiques `matplotlib`, sections Paysage, `audit-dashboard.html` offline, `audit-results.json` v1.2, `architecture-overview.md`).

Il cible en priorité les applications **Java / Spring Boot** (Maven, Gradle) et **.NET** (ASP.NET Core, `.sln` / `.csproj`), sur un **dépôt Git local ou distant (`https://`, `ssh://`, `git@`)** (identifié par commit) ou un **dossier local sans Git** (identifié par empreinte SHA-256), avec une architecture modulaire extensible.

---

## Architecture globale

```mermaid
flowchart LR
    User["Architecte / Développeur"] --> Agent["Agent IA + SKILL.md\n(Claude, kex-anharness, client MCP)"]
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
| **`myarchitec-repo-mcp`** | `read_only` | `server_info`, `repository_inventory`, `dependency_graph`, `architecture_map`, `scan_heuristics`, `analyze_ast`, `analyze_debt_hotspots`, `analyze_context_signals` | Inventaire technique & obsolescence EOL (`Java`/`Spring Boot`/`.NET`), détection de cycles (Tarjan), cartographie + séquences `.mmd`/`.png`, AST `tree-sitter`, hotspots croisés couverture JaCoCo/Cobertura & *co-change*, et signaux contexte (ADR, transverses, OpenAPI/AsyncAPI, migrations BDD) |
| **`myarchitec-tools-mcp`** | `isolated_exec` (opt-in `--allow-exec`) | `server_info`, `list_available_tools`, `run_static_analysis`, `run_architecture_rules` | Détection des binaires, exécution isolée de `gitleaks` (avec fallback Python), `trufflehog`, `semgrep`, `trivy`, `osv-scanner`, `syft` (SBOM CycloneDX), `hadolint`, règles `ARCH-001..004` et `ArchUnit` / `NetArchTest` (`allow_build=True`) |
| **`myarchitec-report-mcp`** | `state_write_output_only` | `server_info`, `bootstrap_audit`, `load_requirements`, `record_audit_evidence`, `get_audit_evidence`, `upsert_finding`, `set_compliance_status`, `upsert_risk`, `upsert_remediation_action`, `set_human_review`, `export_review_sheet`, `apply_human_review`, `validate_audit_results`, `generate_audit_report`, `compare_audits`, `import_sarif` | Pré-collecte complète en 1 appel (`bootstrap_audit`), ingestion SARIF 2.1.0 (`import_sarif`), chargement de référentiels, édition incrémentale validée de `audit-results.json`, revue humaine YAML, contrôle QA Phase 8, génération Word/Markdown/HTML et comparaison inter-audits |
| **`myarchitec-mcp`** *(serveur unifié)* | `--profile read-only\|full` | Tous les outils ci-dessus + 4 Resources & 3 Prompts MCP natifs | Simplifie la configuration client en 1 seule entrée `mcpServers` (`read-only` par défaut, `full` avec `--allow-exec`) |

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
```

**Linux / macOS (Bash) :**
```bash
python3 -m venv .venv
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install -e ".[dev]"
```

---

## Configuration et utilisation

### 1. Configuration automatique en 1 commande (`doctor` & `setup`)

Après installation du `.venv`, vérifiez l'environnement et configurez votre client automatiquement :

```powershell
# 1. Diagnostiquer Python, les schémas et les outils externes disponibles
.\.venv\Scripts\myarchitec.exe doctor

# 2. Configurer automatiquement Claude (.mcp.json + skill dans .claude/skills/) en mode unifié
.\.venv\Scripts\myarchitec.exe setup --client claude --target-dir C:\mon\projet

# Ou configurer kex-anharness / MCP générique (serveur unifié ou 3 serveurs séparés)
.\.venv\Scripts\myarchitec.exe setup --client kex-anharness --mode unified --profile read-only --target-dir C:\mon\projet
```

Le fichier [`mcp_config.example.json`](mcp_config.example.json) reste également disponible comme modèle manuel :

- **Client MCP générique (`stdio`) :** importer le bloc `mcpServers` en adaptant le chemin vers votre `.venv` (ou utiliser `myarchitec-mcp --profile read-only`).
- **Claude Code / Claude Desktop :** copier `mcp_config.example.json` vers `.mcp.json` à la racine du workspace (ou fusionner dans `claude_desktop_config.json`) et copier [`skills/software-architecture-audit/`](skills/software-architecture-audit/SKILL.md) dans `.claude/skills/` ou `.agents/skills/`.
- **`kex-anharness` :** enregistrer le dossier [`skills/software-architecture-audit/`](skills/software-architecture-audit/SKILL.md) comme skill et déclarer les 3 serveurs de `mcp_config.example.json`.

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

### 4. Commandes CLI utiles

```powershell
# Diagnostic de l'environnement et configuration auto d'un client
.\.venv\Scripts\myarchitec.exe doctor
.\.venv\Scripts\myarchitec.exe setup --client claude --target-dir .

# Lancer le serveur MCP unifié (1 seule connexion) ou les serveurs séparés sur stdio
.\.venv\Scripts\myarchitec-mcp.exe --profile read-only
.\.venv\Scripts\myarchitec-repo-mcp.exe
.\.venv\Scripts\myarchitec-tools-mcp.exe --allow-exec
.\.venv\Scripts\myarchitec-report-mcp.exe

# Vérifier que les JSON Schemas sont synchronisés avec les modèles Pydantic
.\.venv\Scripts\python.exe -m myarchitec.common.export_schemas --check

# Régénérer le template Word par défaut
.\.venv\Scripts\python.exe -m myarchitec.report_mcp.template_builder

# Exécuter le pré-audit déterministe CI/CD (sans LLM) avec portes qualité
.\.venv\Scripts\myarchitec.exe pre-audit C:\repos\order-service --out .\audit-output --fail-on-cycles --fail-on-secrets

# Démarrer le serveur MCP unifié en Streamable HTTP (avec Bearer auth et /reports/)
.\.venv\Scripts\myarchitec.exe mcp --profile read-only --transport streamable-http --host 0.0.0.0 --port 8090 --serve-reports .\audit-output

# Vérifier l'intégration dans Kex-anHarness et exporter la compétence condensée (<= 3000 car.)
.\.venv\Scripts\myarchitec.exe kex-probe --kex-url http://127.0.0.1:8081 --api-key $env:KEX_AGENT_API_KEY
.\.venv\Scripts\myarchitec.exe kex-probe --skill-only --export-skill .\kex-skill.md
```

### 5. Prompts & Resources MCP natifs, URLs Git distantes, revue YAML & Docker

- **Prompts & Resources MCP natifs :** `myarchitec-mcp` et `myarchitec-report-mcp` exposent directement `SKILL.md`, `referentiel-standard.md`, `heuristiques-detection.md` et le schéma JSON en **Resources** (`myarchitec://...`), ainsi que les **Prompts** prêts à l'emploi `audit-readonly`, `audit-full` et `audit-compare`.
- **URLs Git distantes :** passez directement une URL `https://github.com/org/repo.git` (ou `git@...`) comme `source_path` — `resolve_source` résout le commit exact via `git ls-remote` et travaille dans un clone shallow temporaire isolé.
- **Revue contradictoire humaine (YAML) :** utilisez `export_review_sheet` pour générer `audit-output/human-review.yml`, éditez les décisions (`validated` / `contested` / `waived`), puis appelez `apply_human_review(..., regenerate_report=True)` pour recalculer la maturité et regénérer le `.docx`.
- **Analyse AST précise, séquences critiques, hotspots & EOL :** `analyze_ast` (`tree-sitter` Java/C#), `architecture_map` (diagrammes de séquence `sequence-*.mmd`/`.png`), `analyze_debt_hotspots` (graphique à bulles `debt-hotspots.png`) et `eol_assessment` (Java, Spring Boot, .NET) sont intégrés directement dans `bootstrap_audit`.
- **Mode CI/CD sans LLM :** `myarchitec pre-audit` (et les workflows [`.github/workflows/ci.yml`](.github/workflows/ci.yml) & [`.github/workflows/architecture-pre-audit.yml`](.github/workflows/architecture-pre-audit.yml)) permet de bloquer une PR en cas de cycles, secrets ou régression (`--baseline`).
- **Exécution conteneurisée (Docker) & intégration `Kex-anHarness` :**
  - Mode pré-audit isolé **air-gapped** (sans LLM, cible `:ro`, réseau coupé) via [`docker-compose.audit.yml`](docker-compose.audit.yml) :
    ```powershell
    $env:AUDIT_TARGET="C:\repos\order-service"
    docker compose -f docker-compose.audit.yml up --build
    ```
  - Mode agent interactif complet avec **[`Kex-anHarness`](https://github.com/devdownin/Kex-anHarness)** (`myarchitec-mcp` en Streamable HTTP sur `:8090` avec Bearer auth optionnel et `/reports/`, Console `/` & Espace utilisateur `/app` sur `:8081`, règles `governed-only` + `read-cache` dans [`compose/kex-myarchitec.yml`](compose/kex-myarchitec.yml), overlay optionnel [`compose/spectrallm-overlay.yml`](compose/spectrallm-overlay.yml)) :
    ```powershell
    Copy-Item .env.kex-anharness.example .env   # renseigner KEX_AGENT_API_KEY, fournisseur LLM et AUDIT_TARGET
    docker compose -f docker-compose.kex-anharness.yml up --build
    ```

---

## Déroulement d'un audit et livrables

L'orchestrateur suit **9 phases** structurées :
1. **Cadrage & référentiel** (`load_requirements`, `list_available_tools`)
2. **Inventaire technique** (`repository_inventory`)
3. **Reverse engineering** (`dependency_graph`, `architecture_map`)
4. **Analyse approfondie sur 9 axes** (`scan_heuristics` + lecture contextualisée)
5. **Contrôles automatisés** (`run_static_analysis`, `run_architecture_rules` si `--allow-exec`)
6. **Preuves & évaluation de conformité** (`record_audit_evidence`, matrice complète)
7. **Risques & plan de remédiation P0–P3** (efforts estimés en jours-homme, quick wins)
8. **Vérification QA bloquante** (`validate_audit_results` : schéma, preuves réelles, recalcul score/compteurs, zéro secret en clair)
9. **Revue contradictoire humaine & livraison** (`human_review` validé/contesté/dérogé → `generate_audit_report`, et `compare_audits` si historique)

### Livrables produits dans `./audit-output/`

| Fichier / Dossier | Description |
|---|---|
| `audit-architecture-<projet>-<YYYY-MM-DD>.docx` | Rapport Word structuré en **13 sections** (cartes KPI, encadrés Callout, graphiques analytiques haute résolution, diagrammes PNG, matrice & plan P0–P3 en **Paysage**, extraits ≤ 15 lignes, annexes) |
| `audit-dashboard.html` | Tableau de bord HTML autonome **100 % offline** (graphiques base64 + zoom lightbox, filtres interactifs matrice/constats/Quick Wins, impression PDF) |
| `audit-results.json` | Source de vérité machine-readable conforme à [`schemas/audit-results.schema.json`](schemas/audit-results.schema.json) (`v1.2`) |
| `architecture-overview.md` | Synthèse autonome avec indicateurs, points forts, actions P0/P1 et diagrammes Mermaid |
| `evidence/` | Index des preuves vérifiées (`evidence-index.json`), graphiques analytiques (`evidence/charts/*.png`), diagrammes (`evidence/diagrams/*.mmd|*.png`), sorties d'outils expurgées (`evidence/tools/`) |
| `work/` | Notes de travail intermédiaires (non publiées dans le rapport) |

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
│   ├── ci.yml                      # CI multi-OS/multi-Python, schémas, auto-audit & Docker
│   ├── architecture-pre-audit.yml  # Workflow réutilisable / manuel de pré-audit CI/CD
│   └── sync-eol-catalog.yml        # Synchronisation mensuelle EOL via endoflife.date
├── compose/
│   ├── kex-myarchitec.yml          # Gouvernance governed-only, Bearer tokens & read-cache pour Kex-anHarness
│   └── spectrallm-overlay.yml      # Surcouche Compose pour raccorder SpectraLLM (0.10.0+)
├── docs/
│   ├── audit.md                    # Processus de référence complet
│   ├── decisions-alignement.md     # Arbitrages V1 (Java/.NET, schéma v1.2, maturité)
│   ├── mcp-contracts.md            # Contrats formels des 3 serveurs MCP + unifié
│   └── integration-clients.md      # Guide MCP générique, Claude, kex-anharness et Docker
├── skills/
│   └── software-architecture-audit/
│       ├── SKILL.md                # Skill orchestrateur MCP
│       ├── referentiel-standard.md # Référentiel par défaut (STD-001 à STD-027)
│       └── heuristiques-detection.md
├── schemas/                        # JSON Schemas v1.2 générés depuis Pydantic
├── templates/
│   └── audit-report-template.docx  # Modèle Word versionné
├── src/myarchitec/
│   ├── cli.py                      # CLI (`doctor`, `setup`, `pre-audit`, `mcp`, `kex-probe`)
│   ├── common/                     # Modèles, erreurs, libellés FR, rédaction, exclusions, workspace, transport HTTP/SSE & Kex-anHarness
│   ├── repo_mcp/                   # Serveur MCP lecture seule (inventaire, EOL JSON/sync, AST, graphes, séquences, hotspots/couverture/co-change, context_signals)
│   ├── tools_mcp/                  # Serveur MCP exécution isolée (gitleaks, trufflehog, semgrep, trivy, osv-scanner, syft, hadolint, ArchUnit, NetArchTest)
│   ├── report_mcp/                 # Serveur MCP conformité, bootstrap, état, revue YAML, SARIF, QA, graphiques, DOCX/MD et dashboard HTML
│   └── unified_mcp/                # Serveur MCP unifié (`myarchitec-mcp`, profils `read-only` / `full`, Prompts & Resources)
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

Exécuter la suite de tests complète et vérifier la synchronisation des schémas :

```powershell
.\.venv\Scripts\python.exe -m myarchitec.common.export_schemas --check
.\.venv\Scripts\python.exe -m pytest -v
```

Documentation détaillée :
- Processus de gouvernance : [`docs/audit.md`](docs/audit.md)
- Contrats des outils MCP : [`docs/mcp-contracts.md`](docs/mcp-contracts.md)
- Arbitrages techniques et taxonomie v1.2 : [`docs/decisions-alignement.md`](docs/decisions-alignement.md)
- Guide d'intégration clients : [`docs/integration-clients.md`](docs/integration-clients.md)

## Licence

Distribué sous licence **Apache License 2.0** — voir [`LICENSE`](LICENSE).
