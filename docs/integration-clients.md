# Guide d'intégration — Clients MCP, Claude et `kex-anharness`

Ce guide explique comment brancher les skills [`software-architecture-audit`](../skills/software-architecture-audit/SKILL.md) et [`software-specification-discovery`](../skills/software-specification-discovery/SKILL.md) (avec les 6 skills `spec-*`) ainsi que les serveurs MCP `myarchitec` dans différents environnements d'agents.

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
.\.venv\Scripts\myarchitec.exe setup --client claude --mode unified --profile read-only --skills all --target-dir C:\mon\projet
# ou pour kex-anharness / client générique :
.\.venv\Scripts\myarchitec.exe setup --client kex-anharness --mode unified --profile read-only --skills all --target-dir C:\mon\projet
```

Utilisez `--mode split` pour déclarer les 3 serveurs séparés (`myarchitec-repo`, `myarchitec-tools`, `myarchitec-report`), `--profile full` pour autoriser l'exécution isolée (`--allow-exec`) et `--skills audit|specs|all` pour filtrer les skills installés (tous par défaut).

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

### Skills
- Exécuter `myarchitec setup --client claude --skills all --target-dir <projet>` ou copier `skills/software-architecture-audit/`, `skills/software-specification-discovery/` et `skills/spec-*` dans `.claude/skills/` (ou `.agents/skills/`).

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
   - **`http://localhost:8081/`** (console experte) ou **`http://localhost:8081/app`** (espace utilisateur, avec l'ensemble `./skills:/app/skills:ro` monté en lecture seule).
   - **`http://127.0.0.1:8090/reports/`** (et `/reports/audit-dashboard.html`, `/reports/specs/specs-dashboard.html`, `/reports/dossier-index.md`) : consultation directe des livrables générés (`--serve-reports /audit-output`), protégée par `MYARCHITEC_MCP_AUTH_TOKEN` si configuré ; dès que `specs/` est présent, `audit-dashboard.html` inclut les onglets Spécifications fonctionnelles & techniques.
   - **Gouvernance & cache (`compose/kex-myarchitec.yml`) :** `run_static_analysis`, `run_architecture_rules`, `apply_human_review`, `set_finding_status` et `generate_refactoring_code` sont configurés en `governed-only: true` (approbation humaine explicite requise dans la console) ; les outils lecture seule (`repository_inventory`, `dependency_graph`, `analyze_ast`, `discover_topology`, `extract_spec_surfaces`, outils Repowise) utilisent le `read-cache` (5–15 min).
   - **Catalogue natif `kex://skills` & import en 1 clic :** `myarchitec-mcp` publie nativement le manifeste `kex://skills` et le gabarit `skill://{name}/SKILL.md` avec les **8 compétences MyArchitec** (`software-architecture-audit`, `software-specification-discovery` et les 6 `spec-*`, chacune `<= 3 000` caractères avec empreinte SHA-256 vérifiée). Depuis la fiche MCP `myarchitec` de `Kex-anHarness`, cliquez sur **Découvrir les compétences** puis **Proposer à Kex** (revue humaine `PENDING`), ou lancez l'import via CLI :
   - **Sonde, import & compétences condensées (`<= 3 000` car.) :**
     ```powershell
     myarchitec kex-probe --kex-url http://127.0.0.1:8081 --api-key $env:KEX_AGENT_API_KEY
     myarchitec kex-probe --kex-url http://127.0.0.1:8081 --api-key $env:KEX_AGENT_API_KEY --import-skills
     myarchitec kex-probe --skill-only --export-skill ./audit-skill-kex.md
     myarchitec kex-probe --skill-only --skill-kind specs --export-skill ./specs-skill-kex.md
     ```

### Option B — Configuration locale (`stdio`)
1. **Enregistrer le skill :** pointer ou copier `skills/software-architecture-audit/` dans le répertoire de skills configuré pour `kex-anharness` (ou utiliser `myarchitec setup --client kex-anharness`).
2. **Déclarer les serveurs MCP :** importer l'entrée unifiée (`myarchitec`) ou les 3 entrées de `mcp_config.example.json` dans la configuration MCP de votre harness.
3. **Politique de sécurité recommandée :** laisser le profil `read-only` par défaut ; n'activer `MYARCHITEC_PROFILE=full` (`--allow-exec`) que dans un environnement isolé.

---

## 6. Prompts & Resources MCP natifs

Les serveurs `myarchitec-mcp` et `myarchitec-report-mcp` exposent directement les guides en Resources natives (`myarchitec://skill/software-architecture-audit`, `myarchitec://skill/software-specification-discovery`, `myarchitec://referential/standard`, `myarchitec://referential/packs`, `myarchitec://heuristics/detection`, `myarchitec://schemas/audit-results`), le catalogue Kex Agent Skills (`kex://skills` et le modèle d'URI `skill://{name}/SKILL.md` avec les 8 compétences calibrées `<= 3 000` car.) ainsi que **4 Prompts** prêts à l'emploi (`audit-readonly`, `audit-full`, `audit-compare`, `spec-discovery`).

---

## 7. Restitution graphique, Spécifications Word/OpenAPI & Dossier unifié

- **Design System unifié (`240 DPI`) :** `visual_theme.py` et `docx_theme.py` garantissent une charte graphique et Word homogène entre l'audit d'architecture et les spécifications (`specifications-<slug>-<date>.docx`, cartes KPI, callouts, rendu inline, sections Paysage, export PDF optionnel `--convert-pdf`).
- **Diagrammes & profondeur d'audit :** `architecture_map(..., render_png=True)` génère `context.png`, `containers.png`, `dependency-graph.png` et `sequence-<flux>.png` directement en Python (`matplotlib`) ; `analyze_ast` (`tree-sitter` Java/C#), `analyze_debt_hotspots`, `analyze_context_signals`, `import_sarif` et `eol_assessment` complètent l'analyse sans modifier la cible.
- **Spécifications, OpenAPI 3.1, Structurizr DSL & Portail HTML :** `myarchitec spec-discover --bootstrap-draft --render-docs --export-openapi --export-structurizr` (ou `myarchitec spec-docx` / `myarchitec spec-export`) génère `01`/`02`/`03-*.md`, le `.docx`, `figures/*.png`, `specs-dashboard.html`, `openapi-inferred.yaml` et `workspace.dsl`. `myarchitec dossier` consolide l'ensemble avec `audit-dashboard.html` (onglets Audit + Specs) et `dossier-index.md`. Voir [specification-discovery.md](./specification-discovery.md).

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
