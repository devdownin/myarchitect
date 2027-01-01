# Guide d'intégration — Gemini, Claude, ChatGPT, Codex & `kex-anharness`

> Guide d'[Argos Architect](../README.fr.md), de la [suite ARGOS](https://devdownin.github.io/Argos/).

Ce guide explique comment brancher les skills [`software-architecture-audit`](../skills/software-architecture-audit/SKILL.md) et [`software-specification-discovery`](../skills/software-specification-discovery/SKILL.md) (avec les 6 skills `spec-*`) ainsi que les serveurs MCP `myarchitec` dans **Gemini (Gemini CLI & Antigravity)**, **Claude (Claude Code, Claude Desktop & Projects)**, **ChatGPT (Streamable HTTP & Custom GPT)**, **OpenAI Codex CLI** et **`kex-anharness`**.

> **Quel mode d'exécution choisir ?** (Voir aussi le parcours complet en 6 étapes dans [`parcours-utilisation.md`](./parcours-utilisation.md).)
>
> | Besoin | Mode recommandé | Pourquoi ? |
> |---|---|---|
> | **Analyser vite en local ou sans LLM** | CLI `myarchitec` + Studio (`myarchitec ui`) | Déterministe, 100 % offline, idéal pour démarrer en 2 min |
> | **Enrichir spécifications, ADR et constats avec une IA** | Assistant IDE (`setup --client gemini\|claude\|codex`) | Accès direct aux 82 outils MCP + 15 skills en lecture seule |
> | **Contrôler chaque Pull Request automatiquement** | GitHub Actions (`pre-audit`, `impact-pr`) | Zéro coût LLM, détection `STALE` et portes qualité bloquantes |
> | **Faire relire le code d'une PR par une IA** | CI (`review-pr`) | Remarques citées et contre-vérifiées, 1 $ par passage au plus, ne bloque rien |
> | **Exécuter en environnement isolé / air-gapped** | Docker (`docker-compose.audit.yml`) | Cible montée `:ro`, réseau coupé, image GHCR reproductible |
> | **Gouverner une équipe avec validation humaine** | Stack Argos Supervisor + MCP HTTP (`--serve-reports`) | Politique `governed-only`, Bearer/OIDC, cache lecture et galerie `/reports/` |

---

## 1. Prérequis

1. Python 3.11+ installé avec l'environnement virtuel du projet :
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -e ".[dev]"
   ```
2. (Optionnel) Outils externes dans le `PATH` pour les contrôles déterministes complets : `git`, `gitleaks`, `trufflehog`, `semgrep`, `trivy`, `osv-scanner`, `syft`, `hadolint`, `mvn`/`gradle`, `dotnet`, `mmdc`, `soffice`.

---

## 2. Configuration automatique (`myarchitec setup`, `myarchitec doctor` & `myarchitec ui`)

Vérifiez d'abord votre environnement puis générez la configuration MCP, les skills et les instructions projet en une commande (ou copiez les snippets visuellement dans **`myarchitec ui` → onglet _Connecter IA (Gemini / Claude / ChatGPT)_**) :

```powershell
.\.venv\Scripts\myarchitec.exe doctor

# Tout-en-un : configure Claude + Gemini + Codex + ChatGPT dans le projet courant
.\.venv\Scripts\myarchitec.exe setup --client all --write-instructions --target-dir C:\mon\projet
```

| Client (`--client`) | Fichier de config généré (`--scope project` / `--scope user`) | Emplacement des skills | Transport défaut | Instructions (`--write-instructions`) |
|---|---|---|---|---|
| `gemini` | `.gemini/settings.json` / `~/.gemini/settings.json` | `.gemini/skills/` | `stdio` (`http` via `httpUrl`) | `GEMINI.md` |
| `antigravity` | `.agents/mcp_config.json` / `~/.gemini/config/mcp_config.json` | `.agents/skills/` | `stdio` (`http` via `serverUrl`) | `GEMINI.md` |
| `claude` | `.mcp.json` / `~/.claude.json` | `.claude/skills/` | `stdio` (`http` via `type: "http"`) | `CLAUDE.md` |
| `claude-desktop` | `claude_desktop_config.json` / OS app data (`APPDATA`/`Library`/`~/.config`) | `.claude/skills/` | `stdio` | `.claude/claude-project-instructions.md` |
| `chatgpt` | `.chatgpt/chatgpt-mcp.json` | `.agents/skills/` | `http` (Streamable HTTP) | `.chatgpt/chatgpt-instructions.md` (`<= 8 000` car.) |
| `codex` | `.codex/config.toml` / `~/.codex/config.toml` | `.agents/skills/` | `stdio` (`[mcp_servers.*]`) | `AGENTS.md` |
| `kex-anharness` | `mcp_config.json` (ou `docker-compose.yml` natif) | `.agents/skills/` + `kex://skills` | `stdio` / `streamable-http` | `AGENTS.md` |
| `all` | Configure `claude`, `gemini`, `antigravity`, `codex` et `chatgpt` en une passe | Les dossiers ci-dessus | Adapté par client | Tous les fichiers ci-dessus |

Options utiles :
- `--mode unified|split` : serveur MCP unifié `myarchitec` (défaut) ou 3 serveurs séparés (`myarchitec-repo`, `myarchitec-tools`, `myarchitec-report`).
- `--profile strict-read-only|read-only|full` : lecture seule par défaut ou exécution isolée (`--allow-exec`).
- `--scope project|user` : configuration locale au projet (défaut) ou profil utilisateur global.
- `--transport stdio|http` et `--http-url http://127.0.0.1:8090/mcp`.
- `--skills all|audit|specs` : `all` (défaut) copie les 15 compétences ; `audit` et `specs` se limitent à leur domaine.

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

## 4. Guides dédiés : Gemini, Claude, ChatGPT & Codex

### 4.1 Gemini CLI
- **Installation projet (avec `GEMINI.md` + `.gemini/settings.json` + `.gemini/skills/`) :**
  ```powershell
  .\.venv\Scripts\myarchitec.exe setup --client gemini --write-instructions --target-dir C:\mon\projet
  ```
- **Profil utilisateur global (`~/.gemini/settings.json` + `~/.gemini/skills/`) :**
  ```powershell
  .\.venv\Scripts\myarchitec.exe setup --client gemini --scope user
  ```
- **Mode HTTP distant (`httpUrl`) :** ajouter `--transport http --http-url http://127.0.0.1:8090/mcp`. Les autres paramètres déjà présents dans `.gemini/settings.json` sont préservés.

### 4.1 bis Antigravity
Antigravity ne lit pas `.gemini/settings.json` ni `.gemini/skills/` : il cherche dans `.agents/` ([documentation](https://antigravity.google/docs/customization-discovery.md)). Une installation faite avec `--client gemini` est donc à refaire :
```powershell
.\.venv\Scripts\myarchitec.exe setup --client antigravity --write-instructions --target-dir C:\mon\projet
```
- `--scope user` installe dans `~/.gemini/config/`, pour tous les projets.
- En HTTP, écrire le jeton lui-même dans `.agents/mcp_config.json`, puis exclure ce fichier de Git : la documentation d'Antigravity ne prévoit pas de variable d'environnement à cet endroit.
- **Obtenir un DAT complet :** demander « Lis tout le code avec le plan de lecture d'Argos Architect, enregistre tes lectures, puis génère le DAT ». Si le DAT s'ouvre sur « Code non lu » ou « Lecture incomplète », demander de reprendre `get_reading_plan`.

### 4.2 Claude (Claude Code, Claude Desktop & Claude Projects)
- **Claude Code (projet : `.mcp.json` + `.claude/skills/` + `CLAUDE.md`) :**
  ```powershell
  .\.venv\Scripts\myarchitec.exe setup --client claude --write-instructions --target-dir C:\mon\projet
  ```
- **Claude Desktop (profil utilisateur Windows/macOS/Linux) :**
  ```powershell
  .\.venv\Scripts\myarchitec.exe setup --client claude-desktop --scope user
  ```
- **Claude Projects / manuel :** fusionner le bloc `mcpServers` dans `claude_desktop_config.json` (ou copier les instructions de `CLAUDE.md` dans les _Project Instructions_).

### 4.3 ChatGPT (Streamable HTTP / Apps MCP & Custom GPT) & OpenAI Codex CLI
- **ChatGPT (Web / Desktop / Custom GPT) :** ChatGPT se connecte à un serveur MCP via **Streamable HTTP**.
  1. Générer le bundle + les instructions prêtes à coller (`<= 8 000` car.) :
     ```powershell
     .\.venv\Scripts\myarchitec.exe setup --client chatgpt --target-dir C:\mon\projet
     ```
  2. Démarrer le serveur MCP HTTP protégé par jeton Bearer :
     ```powershell
     $env:MYARCHITEC_MCP_AUTH_TOKEN = "remplacer-par-jeton-aleatoire"
     .\.venv\Scripts\myarchitec.exe mcp --profile read-only --transport streamable-http --host 127.0.0.1 --port 8090 --path /mcp --serve-reports ./audit-output
     ```
  3. Pour **ChatGPT Web (Mode Développeur / Apps MCP)**, exposer `http://127.0.0.1:8090` derrière un tunnel HTTPS (ex. `cloudflared tunnel --url http://127.0.0.1:8090` ou `ngrok http 8090`), renseigner l'URL `https://.../mcp` et le header `Authorization: Bearer <MYARCHITEC_MCP_AUTH_TOKEN>`, puis coller `.chatgpt/chatgpt-instructions.md` dans les instructions du Projet / Custom GPT.
- **OpenAI Codex CLI (`.codex/config.toml` + `.agents/skills/` + `AGENTS.md`) :**
  ```powershell
  .\.venv\Scripts\myarchitec.exe setup --client codex --write-instructions --target-dir C:\mon\projet
  # Ou au niveau utilisateur (~/.codex/config.toml) :
  .\.venv\Scripts\myarchitec.exe setup --client codex --scope user
  ```

---

## 5. Intégration `kex-anharness`

[`devdownin/Kex-anHarness`](https://github.com/devdownin/Kex-anHarness) (`ghcr.io/devdownin/kex-agent-ai:latest` / `compagnonsdudev/kex-agent-ai:latest`) consomme les serveurs MCP via **Streamable HTTP** (`spring.ai.mcp.client.streamable-http.connections.*`) ou `stdio`, et expose à la fois une **console experte** (`/`) et un **espace utilisateur** (`/app`).

### Le plus court — l'agent préréglé sur OpenRouter

[`docker-compose.openrouter.yml`](../docker-compose.openrouter.yml) démarre Argos Architect et Argos Supervisor déjà raccordés, avec OpenRouter comme modèle. Une seule valeur est obligatoire, la [clé OpenRouter](https://openrouter.ai/keys) ; sans elle, Compose refuse de démarrer et le dit.

```bash
# Linux / macOS
OPENROUTER_API_KEY=sk-or-v1-... AUDIT_TARGET=/chemin/du/depot \
  docker compose -f docker-compose.openrouter.yml up -d
```

```powershell
# PowerShell
$env:OPENROUTER_API_KEY = "sk-or-v1-..."
$env:AUDIT_TARGET = "C:\mon\projet"
docker compose -f docker-compose.openrouter.yml up -d
```

Ouvrir ensuite `http://localhost:8081/app` avec la clé `KEX_AGENT_API_KEY` (`changeme` par défaut, à remplacer hors d'un poste local).

- **Modèle :** `openai/gpt-oss-120b:free` par défaut, soumis aux quotas de l'offre gratuite. `OPENROUTER_MODEL` en choisit un autre, qui doit savoir appeler des outils.
- **Dépense :** Argos Supervisor s'arrête à 3 millions de jetons par jour et 1,5 million par demande. `KEX_DAILY_TOKEN_LIMIT` et `KEX_TASK_TOKEN_LIMIT` changent ces plafonds ; `0` les lève. Ce sont des points de départ, à ajuster à l'usage. L'onglet Intégrations du Studio et `myarchitec kex-probe` montrent la consommation du jour. Argos Supervisor réserve une estimation avant chaque appel : ce n'est pas un plafond exact de facture. En fixer un aussi chez le fournisseur.
- **Outils :** Argos Supervisor reçoit les outils du parcours courant (`MYARCHITEC_TOOLSETS=essential`), car leur description repart au modèle à chaque tour. Pour les autres, `all` ou par exemple `essential,argos`.
- **Lecture du code :** `MYARCHITEC_READING_DEPTH` (`quick`, `standard`, `full`) borne ce que l'agent est invité à lire.
- **Confidentialité :** les demandes et les résultats d'outils, extraits de code compris, partent chez OpenRouter puis chez le fournisseur du modèle. Pour un code qui ne doit pas sortir, prendre Ollama (option A).
- Les autres réglages du `.env` et les surcouches `compose/*.yml` s'emploient comme dans l'option A.

### Option A — Docker Compose, fournisseur de modèle au choix
1. Copier [`.env.kex-anharness.example`](../.env.kex-anharness.example) vers `.env` (ou [`env.kex-anharness.example.cmd`](../env.kex-anharness.example.cmd) vers `env.kex-anharness.cmd` puis `call env.kex-anharness.cmd` sous Windows `cmd.exe`), puis renseigner `KEX_AGENT_API_KEY`, `AUDIT_TARGET`, optionnellement `MYARCHITEC_MCP_AUTH_TOKEN` (recommandé hors `127.0.0.1`), et l'un des 3 modes LLM natifs de Argos Supervisor :
   - **Anthropic (défaut) :** `KEX_AGENT_LLM_PROVIDER=anthropic` + `ANTHROPIC_API_KEY` ;
   - **OpenRouter :** `KEX_AGENT_LLM_PROVIDER=openai` + `OPENROUTER_API_KEY` (+ `OPENROUTER_MODEL`) ;
   - **Ollama local :** `SPRING_PROFILES_ACTIVE=ollama` (+ `OLLAMA_BASE_URL`, `OLLAMA_MODEL`).
2. Démarrer la stack (ou ajouter `-f compose/spectrallm-overlay.yml` pour croiser les résultats avec la base documentaire **SpectraLLM**) :
   ```powershell
   docker compose -f docker-compose.kex-anharness.yml up
   # Avec SpectraLLM (0.10.0+) :
   docker compose -f docker-compose.kex-anharness.yml -f compose/spectrallm-overlay.yml up
   ```

#### Sidecar optionnel Repowise MCP (`compose/repowise-sidecar.yml`, licence `AGPL-3.0-or-later`)

Pour enrichir Argos Supervisor et `software-specification-discovery` avec un graphe d'appels inter-symboles, des flux d'exécution (`get_execution_flows`) et la détection de code mort (`get_dead_code`) sur 30 langages (dont Java, Kotlin, C#, VB.NET, TypeScript, Python) :

> **Isolation du sidecar :** le cœur `myarchitec` est distribué sous licence **AGPL-3.0-only**. `repowise==0.63.0` étant distribué sous licence **`AGPL-3.0-or-later`** (copyleft réseau) et épinglant `mcp<2`, il est strictement isolé dans le conteneur opt-in [`compose/Dockerfile.repowise-sidecar`](../compose/Dockerfile.repowise-sidecar) et refuse de démarrer sans `REPOWISE_ACCEPT_AGPL_LICENSE=true`. La cible `${AUDIT_TARGET:-.}` reste montée en lecture seule (`:/target:ro`) et seuls les outils lecture seule (`standard,+get_dependency_path,+get_execution_flows`) sont exposés par défaut.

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
   - **`http://127.0.0.1:8090/reports/`** (et `/reports/audit-dashboard.html`, `/reports/dat/dat.html`, `/reports/specs/specs-dashboard.html`, `/reports/dossier-index.md`) : consultation directe des livrables générés (`--serve-reports /audit-output`), protégée par `MYARCHITEC_MCP_AUTH_TOKEN` si configuré ; les outils de rendu renvoient directement les URLs dans `report_urls`, et dès que `specs/` est présent, `audit-dashboard.html` inclut les onglets Spécifications fonctionnelles & techniques.
   - **Vues et livrables :** Argos Supervisor met en forme les résultats d'audit sous ses réponses et ouvre les livrables par son propre relais, sans exposer le jeton d'Argos Architect (`KEX_UI_A2UI_ENABLED=true` par défaut ici). Fixer `KEX_UI_A2UI_AUDIT_REPORTS_SIGNING_KEY` pour que les liens survivent à un redémarrage.
   - **Gouvernance & cache (`compose/kex-myarchitec.yml`) :** `run_static_analysis`, `run_architecture_rules`, `set_human_review`, `apply_human_review`, `apply_batch_review`, `manage_dat_mapping`, `review_dat_decision`, `decide_architecture_choice`, `set_finding_status` et `generate_refactoring_code` sont configurés en `governed-only: true` (approbation humaine explicite requise dans la console) ; les outils lecture seule (`repository_inventory`, `dependency_graph`, `analyze_ast`, `discover_topology`, `extract_spec_surfaces`, `read_source_slice`, `compare_dat`, `get_review_queue`, outils Repowise) utilisent le `read-cache` (5–15 min). Le filtrage `MYARCHITEC_TOOLSETS` (`--toolsets` : `audit`, `specs`, `dat`, `kafka`, `argos`, `exec`) permet en outre de restreindre le catalogue MCP exposé.
   - **Catalogue natif `kex://skills` & import en 1 clic :** `myarchitec-mcp` publie nativement le manifeste `kex://skills` et le gabarit `skill://{name}/SKILL.md` avec les **15 compétences Argos Architect** (`software-architecture-audit`, `software-specification-discovery`, les 6 `spec-*` et les 6 skills transverses `architecture-diff-and-impact`, `cross-deliverable-validation`, `adr-lifecycle`, `architecture-review-brief`, `multi-repository-mapping`, `project-dossiers`, chacune `<= 3 000` caractères avec empreinte SHA-256 vérifiée). Depuis la fiche MCP `myarchitec` de Argos Supervisor, cliquez sur **Découvrir les compétences** puis **Proposer à Argos Supervisor** (revue humaine `PENDING`), ou lancez l'import depuis le Studio (`myarchitec ui`, Intégrations > Argos Supervisor) ou la CLI. Après une mise à jour d'Argos Architect, relancer l'import et approuver les nouvelles versions.
   - **Diagnostic :** la sonde (CLI ou Studio) lit la connexion réelle dans Argos Supervisor et signale les outils de décision laissés au modèle, les compétences en attente ou absentes, et l'étape suivante. La clé saisie dans le Studio n'est ni enregistrée ni renvoyée :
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

Les serveurs `myarchitec-mcp` et `myarchitec-report-mcp` exposent directement les guides, schémas et gabarits en **12 Resources** natives (`myarchitec://skill/software-architecture-audit`, `myarchitec://skill/software-specification-discovery`, `myarchitec://referential/standard`, `myarchitec://referential/packs`, `myarchitec://heuristics/detection`, `myarchitec://schemas/audit-results`, `myarchitec://schemas/dat-knowledge`, `myarchitec://schemas/supervision-manifest`, `myarchitec://schemas/myarchitec-graph`, `myarchitec://schemas/spec-registry`, `myarchitec://templates/dat-arc42`, `kex://skills` + **5 templates dynamiques** `skill://{name}/SKILL.md` avec les 15 compétences calibrées `<= 3 000` car., `myarchitec://audits/{audit_id}`, `myarchitec://dossiers/{dossier_id}/graph`, `myarchitec://dossiers/{dossier_id}/spec-registry` et `myarchitec://standards/{version}`) ainsi que **12 Prompts** prêts à l'emploi (`audit-readonly`, `audit-full`, `audit-compare`, `spec-discovery`, `dat-generate`, `dat-review-divergences`, `kafka-and-argos-review`, `kafka-crosscheck-audit`, `explain-audit`, `prepare-architecture-review`, `architecture-impact-review`, `system-landscape-review`).

---

## 7. Restitution graphique, Auto-DAT arc42, AKM v2, Spécifications & Portail Studio

- **Design System unifié (`240 DPI`) :** `visual_theme.py` et `docx_theme.py` garantissent une charte graphique et Word homogène entre l'audit d'architecture et les spécifications (`specifications-<slug>-<date>.docx`, cartes KPI, callouts, rendu inline, sections Paysage, export PDF optionnel `--convert-pdf`).
- **Auto-DAT Engine (arc42), Graphe AKM v2 & Portail interactif `dat.html` :** `myarchitec dat generate` (ou `generate_dat` / `run_pre_audit(..., include_dat=True)`) et `myarchitec graph build` produisent `myarchitec-graph.json`, `dat-knowledge.json`, `dat.md` et `dat.html` (diagrammes C4 SVG/Mermaid zoom/pan avec tiroir contextuel clic-composant, qualification `OBSERVED`/`DECLARED`/`PROPOSED`/`DIVERGENT`/`STALE`, revue d'ADR MADR et divergences via `review_dat_decision`). Voir [dat-engine.md](./dat-engine.md).
- **Portail Web Studio (`myarchitec ui`) :** wizard 3 étapes, onglet **Auto-DAT**, revue humaine par lot (`POST /api/review/batch`), courbes de tendance multi-audits (`GET /api/history`), tiroir graphe (`GET /api/graph/context`), comparateur d'audits et de DAT, connecteur IA (Gemini / Claude / ChatGPT) et palette de commande **`Ctrl+K`**.
- **Diagrammes, polyglotte & multi-dépôts :** `architecture_map(..., render_png=True)` génère `context.png`, `containers.png`, `dependency-graph.png`, `sequence-<flux>.png` et, si le code échange par Kafka, `kafka-flow.png` directement en Python (`matplotlib`) ; `analyze_ast` (Java, C#, Python & TypeScript), `system_landscape` (multi-dépôts Kafka + HTTP/REST + BDD partagées `SL-SHARED-DB` + Backstage), `analyze_debt_hotspots`, `analyze_context_signals`, `import_sarif` et `eol_assessment` complètent l'analyse sans modifier la cible.
- **Spécifications, OpenAPI 3.1, Structurizr DSL, FINOS CALM & Backstage TechDocs :** `myarchitec spec-discover --bootstrap-draft --render-docs --export-openapi --export-structurizr` et `myarchitec spec-export --formats openapi,structurizr,calm,techdocs` génèrent `01`/`02`/`03-*.md`, `spec-registry.json`, le `.docx`, `figures/*.png`, `specs-dashboard.html`, `openapi-inferred.yaml`, `workspace.dsl`, `calm-architecture.json`, ADR MADR et `techdocs/mkdocs.yml`. `myarchitec dossier` consolide l'ensemble avec `audit-dashboard.html` (onglets Audit + Specs) et `dossier-index.md`. Voir [specification-discovery.md](./specification-discovery.md).

---

## 8. Mode CI/CD sans LLM (`pre-audit`, `impact-pr`, `validate-dossier`) et Docker

```powershell
# Contrôle déterministe CI/CD avec portes qualité
myarchitec pre-audit . --out ./audit-output --fail-on-cycles --fail-on-secrets

# Impact architectural & documentaire (STALE) sur PR sans LLM + validation croisée
myarchitec impact-pr . --baseline ./audit-output --base main --head HEAD --out ./pr-impact
myarchitec validate-dossier ./audit-output --source .

# Exécution sandboxée via Docker :
# 1) Pré-audit air-gapped sans LLM (lecture seule sur la cible, réseau coupé)
docker compose -f docker-compose.audit.yml up

# 2) Stack complète Argos Architect MCP (Streamable HTTP :8090) + Argos Supervisor (:8081)
docker compose -f docker-compose.kex-anharness.yml up

# 3) La même, préréglée sur OpenRouter (OPENROUTER_API_KEY requis)
docker compose -f docker-compose.openrouter.yml up
```

Voir les workflows prêts à l'emploi dans `.github/workflows/ci.yml`, `.github/workflows/architecture-pre-audit.yml` et `.github/workflows/architecture-pr-impact.yml`.

---

## 9. Intégration ARCH-DIFF & ONTO-4 dans Argos Supervisor (`Kex-anHarness`)

> Spécification détaillée, contrats JSON complets, diagramme de séquence et feuille de route par lots pour le dépôt `Kex-anHarness` : [`kex-anharness-evolutions.md`](./kex-anharness-evolutions.md).

### Point 1 — Cache lecture & gouvernance MCP (`compose/kex-myarchitec.yml`)
- **Cache lecture (`read-cache.ttl`)** : `align_polyglot_concepts: 5m`, `get_ontology_arbitration_brief: 2m`, `diff_architecture_runs: 5m`.
- **Gouvernance `governed-only`** : `record_ontology_arbitrations` reste appelable par le modèle car il n'écrit que des propositions (`status: "proposed"`). Toute action de validation humaine ou d'écriture dans `domain_synonyms.yml` doit rester `governed-only: ${KEX_GOVERN_MYARCHITEC_REVIEW:true}`.
- **Diagnostic** : `myarchitec kex-probe` vérifie automatiquement `archdiff_onto_tools_present` et signale tout outil manquant si `system_landscape` est exposé.

### Point 2 — Contrats Argos RAG (`AS-RAG`) & Cartes A2UI (`Kex-anHarness`, Lot 1)
- **Nouvelles facettes `argos_doc_type` (`argos-rag-doc/v1`)** : `ONTOLOGY` (`domain-ontology.md`), `ARCH_DIFF` (`arch-diff.md`), `SYSTEM_LANDSCAPE` (`system-landscape.md`) et `APPLICATION_DOSSIER` (`applications/*/application.md`). Utiliser `domain-ontology.md` pour l'expansion de requête (*query expansion*) sur les synonymes polyglottes validés.
- **Carte A2UI `ARCH-DIFF`** (sur la sortie de `diff_architecture_runs`) : bandeau delta CAT + score de maturité (`summary.score_delta`), compteurs (`endpoints_added/removed`, `topics_added/removed`, `tables_changed`, `nodes_added/removed`, `concept_drifts_new`), rendu Mermaid diff coloré (`mermaid`) et lien signé vers `arch-diff.html`.
- **Carte A2UI `Ontologie`** (sur `align_polyglot_concepts` / `record_ontology_arbitrations`) : table des concepts canoniques + alertes `SL-CONCEPT-DRIFT` et paires ambiguës (`AMB-NNN`) avec boutons gouvernés **Valider + Synonyme** / **Écarter**.

### Point 3 — Arbitrage IA bande grise & Alerte proactive (`Kex-anHarness`, Lot 2)
- **Orchestrateur d'arbitrage bande grise** : `get_ontology_arbitration_brief(landscape_path, repos_root)` → lots de 3–5 paires au modèle lecteur (JSON strict conforme à `response_schema`) → contre-vérification par modèle challenger sur les `SAME_CONCEPT` → `record_ontology_arbitrations(..., model=..., challenger_model=...)` (`status: "proposed"`).
- **Veille proactive post-mission** : en fin d'analyse d'un composant déjà audité, exécuter `diff_architecture_runs(previous_run, current_run)` et lever une alerte gouvernée si le verdict CAT régresse, si un endpoint/topic disparaît ou si `concept_drifts_new > 0`.
