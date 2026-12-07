# Guide d'intégration — Clients MCP, Claude et `kex-anharness`

Ce guide explique comment brancher le skill `software-architecture-audit` et les trois serveurs MCP `myarchitec` dans différents environnements d'agents.

---

## 1. Prérequis

1. Python 3.11+ installé avec l'environnement virtuel du projet :
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -e ".[dev]"
   ```
2. (Optionnel) Outils externes dans le `PATH` pour les contrôles déterministes complets : `git`, `gitleaks`, `trufflehog`, `semgrep`, `trivy`, `osv-scanner`, `syft`, `hadolint`, `mvn`/`gradle`, `dotnet`, `mmdc`, `soffice`.

---

## 2. Configuration automatique (`myarchitec setup` & `myarchitec doctor`)

Vérifiez d'abord votre environnement puis générez automatiquement le fichier JSON MCP et la copie du skill avec les chemins résolus du poste :

```powershell
.\.venv\Scripts\myarchitec.exe doctor
.\.venv\Scripts\myarchitec.exe setup --client claude --mode unified --profile read-only --target-dir C:\mon\projet
# ou pour kex-anharness / client générique :
.\.venv\Scripts\myarchitec.exe setup --client kex-anharness --mode unified --profile read-only --target-dir C:\mon\projet
```

Utilisez `--mode split` pour déclarer les 3 serveurs séparés (`myarchitec-repo`, `myarchitec-tools`, `myarchitec-report`) et `--profile full` pour autoriser l'exécution isolée (`--allow-exec`).

---

## 3. Configuration manuelle MCP (`stdio`)

Le fichier [mcp_config.example.json](../mcp_config.example.json) fournit la déclaration standard `mcpServers` :

- `myarchitec-repo` : **lecture seule**, toujours sûr à activer.
- `myarchitec-report` : **écriture limitée à `audit-output/`**.
- `myarchitec-tools` : par défaut sans `--allow-exec` (il répond alors uniquement à `server_info` / `list_available_tools` et refuse toute exécution).  
  Pour autoriser les outils externes isolés sur un audit précis, ajouter `"--allow-exec"` dans `args` :
  ```json
  "args": ["-m", "myarchitec.tools_mcp", "--allow-exec"]
  ```

Si le package est installé globalement ou via `pipx`, vous pouvez remplacer `command` par les scripts `myarchitec-repo-mcp`, `myarchitec-tools-mcp` et `myarchitec-report-mcp`.

---

## 4. Intégration Claude (Claude Code / Claude Desktop)

### Serveurs MCP
- **Claude Code (projet) :** copier `mcp_config.example.json` vers `.mcp.json` à la racine de votre espace de travail (en adaptant le chemin vers `.venv/Scripts/python.exe` ou `.venv/bin/python`).
- **Claude Desktop :** fusionner le bloc `mcpServers` dans `claude_desktop_config.json`.

### Skill
- Copier ou lier le dossier `skills/software-architecture-audit/` dans le répertoire de skills reconnu par votre projet (ex. `.claude/skills/software-architecture-audit/` ou `.agents/skills/software-architecture-audit/`), en conservant `SKILL.md`, `referentiel-standard.md` et `heuristiques-detection.md` ensemble.

---

## 5. Intégration `kex-anharness`

[`devdownin/Kex-anHarness`](https://github.com/devdownin/Kex-anHarness) (`ghcr.io/devdownin/kex-agent-ai:latest` / `compagnonsdudev/kex-agent-ai:latest`) consomme les serveurs MCP via **Streamable HTTP** (`spring.ai.mcp.client.streamable-http.connections.*`) ou `stdio`, et expose à la fois une **console experte** (`/`) et un **espace utilisateur** (`/app`).

### Option A — Déploiement clé en main avec Docker Compose (recommandé)
1. Copier [`.env.kex-anharness.example`](../.env.kex-anharness.example) vers `.env` puis renseigner `KEX_AGENT_API_KEY`, `AUDIT_TARGET`, optionnellement `MYARCHITEC_MCP_AUTH_TOKEN` (recommandé hors `127.0.0.1`), et l'un des 3 modes LLM natifs de `Kex-anHarness` :
   - **Anthropic (défaut) :** `KEX_AGENT_LLM_PROVIDER=anthropic` + `ANTHROPIC_API_KEY` ;
   - **OpenRouter :** `KEX_AGENT_LLM_PROVIDER=openai` + `OPENROUTER_API_KEY` (+ `OPENROUTER_MODEL`) ;
   - **Ollama local :** `SPRING_PROFILES_ACTIVE=ollama` (+ `OLLAMA_BASE_URL`, `OLLAMA_MODEL`).
2. Démarrer la stack (ou ajouter `-f compose/spectrallm-overlay.yml` pour croiser les résultats avec la base documentaire **SpectraLLM**) :
   ```powershell
   docker compose -f docker-compose.kex-anharness.yml up --build
   # Avec SpectraLLM (0.10.0+) :
   docker compose -f docker-compose.kex-anharness.yml -f compose/spectrallm-overlay.yml up --build
   ```

#### Sidecar optionnel Repowise MCP (`compose/repowise-sidecar.yml`, licence `AGPL-3.0-or-later`)

Pour enrichir `Kex-anHarness` et `software-specification-discovery` avec un graphe d'appels inter-symboles, des flux d'exécution (`get_execution_flows`) et la détection de code mort (`get_dead_code`) sur 30 langages (dont Java, Kotlin, C#, VB.NET, TypeScript, Python) :

> **Séparation stricte de licence :** le cœur `myarchitec` reste distribué sous licence **Apache-2.0**. `repowise==0.63.0` étant distribué sous licence **`AGPL-3.0-or-later`** (copyleft réseau) et épinglant `mcp<2`, il est strictement isolé dans le conteneur opt-in [`compose/Dockerfile.repowise-sidecar`](../compose/Dockerfile.repowise-sidecar) et refuse de démarrer sans `REPOWISE_ACCEPT_AGPL_LICENSE=true`. La cible `${AUDIT_TARGET:-.}` reste montée en lecture seule (`:/target:ro`) et seuls les outils lecture seule (`standard,+get_dependency_path,+get_execution_flows`) sont exposés par défaut.

```bash
# Linux / macOS
REPOWISE_ACCEPT_AGPL_LICENSE=true \
  docker compose -f docker-compose.kex-anharness.yml -f compose/repowise-sidecar.yml up --build
```

```powershell
# PowerShell
$env:REPOWISE_ACCEPT_AGPL_LICENSE = "true"
docker compose -f docker-compose.kex-anharness.yml -f compose/repowise-sidecar.yml up --build
```
3. Vérifier la connexion et consulter les interfaces :
   - **`http://localhost:8081/`** (console experte) ou **`http://localhost:8081/app`** (espace utilisateur).
   - **`http://127.0.0.1:8090/reports/`** (et `/reports/audit-dashboard.html`) : consultation directe des livrables générés (`--serve-reports /audit-output`), protégée par `MYARCHITEC_MCP_AUTH_TOKEN` si configuré.
   - **Gouvernance & cache (`compose/kex-myarchitec.yml`) :** `run_static_analysis`, `run_architecture_rules` et `apply_human_review` sont configurés en `governed-only: true` (approbation humaine explicite requise dans la console) ; les outils lecture seule coûteux utilisent le `read-cache` (5–15 min).
   - **Sonde & compétence condensée (`<= 3 000` car.) :**
     ```powershell
     myarchitec kex-probe --kex-url http://127.0.0.1:8081 --api-key $env:KEX_AGENT_API_KEY
     myarchitec kex-probe --skill-only --export-skill ./audit-skill-kex.md
     ```

### Option B — Configuration locale (`stdio`)
1. **Enregistrer le skill :** pointer ou copier `skills/software-architecture-audit/` dans le répertoire de skills configuré pour `kex-anharness` (ou utiliser `myarchitec setup --client kex-anharness`).
2. **Déclarer les serveurs MCP :** importer l'entrée unifiée (`myarchitec`) ou les 3 entrées de `mcp_config.example.json` dans la configuration MCP de votre harness.
3. **Politique de sécurité recommandée :** laisser le profil `read-only` par défaut ; n'activer `MYARCHITEC_PROFILE=full` (`--allow-exec`) que dans un environnement isolé.

---

## 6. Prompts & Resources MCP natifs

Les serveurs `myarchitec-mcp` et `myarchitec-report-mcp` exposent directement les guides en Resources (`myarchitec://skill/software-architecture-audit`, `myarchitec://referential/standard`, `myarchitec://heuristics/detection`, `myarchitec://schemas/audit-results`) ainsi que trois Prompts prêts à l'emploi (`audit-readonly`, `audit-full`, `audit-compare`).

---

## 7. Restitution graphique & tableau de bord offline

- **Diagrammes d'architecture & séquences :** `architecture_map(..., render_png=True)` génère `context.png`, `containers.png`, `dependency-graph.png` et `sequence-<flux>.png` directement en Python (`matplotlib`) même sans `mmdc` installé.
- **Profondeur d'analyse :** `analyze_ast` (`tree-sitter` Java/C#), `analyze_debt_hotspots` (`debt-hotspots.png`, croisé avec la couverture `JaCoCo`/`Cobertura` via `coverage_paths` et le couplage *co-change* Git), `analyze_context_signals` (ADR, mécanismes transverses globaux, contrats OpenAPI/AsyncAPI, migrations BDD), `import_sarif` (CodeQL, Roslyn, SpotBugs, Checkov) et `eol_assessment` (catalogue `eol_catalog.json` synchronisé via `.github/workflows/sync-eol-catalog.yml`) s'exécutent sans modification du dépôt cible.
- **Rapport Word & HTML :** `generate_audit_report` produit simultanément le rapport `.docx` (graphiques analytiques, cartes KPI, sections Paysage) et `audit-dashboard.html` (100 % offline, filtres interactifs, export PDF navigateur).

---

## 8. Mode CI/CD sans LLM (`pre-audit`) et Docker

```powershell
# Contrôle déterministe CI/CD avec portes qualité
myarchitec pre-audit . --out ./audit-output --fail-on-cycles --fail-on-secrets

# Exécution sandboxée via Docker :
# 1) Pré-audit air-gapped sans LLM (lecture seule sur la cible, réseau coupé)
docker compose -f docker-compose.audit.yml up --build

# 2) Stack complète MyArchitec MCP (Streamable HTTP :8090) + Kex-anHarness (:8081)
docker compose -f docker-compose.kex-anharness.yml up --build
```

Voir les workflows prêts à l'emploi dans `.github/workflows/ci.yml` et `.github/workflows/architecture-pre-audit.yml`.
