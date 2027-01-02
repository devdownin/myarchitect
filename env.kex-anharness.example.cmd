@echo off
rem Configuration exemple Windows CMD pour lancer Argos Architect MCP + Argos Supervisor via Docker Compose
rem Aligne sur https://github.com/devdownin/Kex-anHarness
rem 1) Copier vers `env.kex-anharness.cmd` (ignore par Git, jamais commite) :
rem      copy env.kex-anharness.example.cmd env.kex-anharness.cmd
rem 2) Renseigner vos cles dans `env.kex-anharness.cmd`, puis charger dans cmd.exe :
rem      call env.kex-anharness.cmd
rem      docker compose -f docker-compose.kex-anharness.yml up

rem Reseau et ports locaux
set "BIND_ADDR=127.0.0.1"
set "KEX_AGENT_PORT=8081"
set "MYARCHITEC_MCP_PORT=8090"

rem Images Docker (publiees automatiquement sur GHCR)
set "MYARCHITEC_IMAGE=ghcr.io/devdownin/myarchitect:latest"
rem Miroir Docker Hub possible pour Argos Supervisor : compagnonsdudev/kex-agent-ai:latest
set "KEX_ANHARNESS_IMAGE=ghcr.io/devdownin/kex-agent-ai:latest"

rem Profil Argos Architect MCP : read-only (defaut) ou full (active --allow-exec)
set "MYARCHITEC_PROFILE=read-only"

rem Jeton Bearer optionnel pour proteger /mcp et /reports/ sur myarchitec-mcp (recommande hors 127.0.0.1)
set "MYARCHITEC_MCP_AUTH_TOKEN="
REM Si BIND_ADDR n'est plus 127.0.0.1 : definir le jeton et passer a false (demarrage refuse sans jeton)
set "MYARCHITEC_MCP_ALLOW_UNAUTHENTICATED=true"

rem Gouvernance Argos Supervisor (true = approbation humaine requise, cache lecture active)
set "KEX_GOVERN_MYARCHITEC_EXEC=true"
set "KEX_GOVERN_MYARCHITEC_REVIEW=true"
set "KEX_AGENT_TOOLS_READ_CACHE_ENABLED=true"

rem Vues des resultats d'audit sous les reponses d'Argos Supervisor, avec liens vers les livrables
set "KEX_UI_A2UI_ENABLED=true"
rem Cle des liens vers les livrables. Vide : les liens cessent de marcher au redemarrage d'Argos Supervisor
set "KEX_UI_A2UI_AUDIT_REPORTS_SIGNING_KEY="

rem Outils Argos Architect exposes an Argos Supervisor : essential (parcours courant), all, ou une liste parmi essential,audit,specs,dat,kafka,argos,exec
set "MYARCHITEC_TOOLSETS=essential,argos,kafka"

rem Depot / dossier cible monte en lecture seule dans /target et dossier de livrables /audit-output
set "AUDIT_TARGET=."
set "AUDIT_OUTPUT_DIR=./audit-output"

rem Bearer exige par Argos Supervisor sur /api/** et l'espace utilisateur /app (a remplacer en production)
set "KEX_AGENT_API_KEY=changeme"

rem --- Fournisseur LLM (choisir l'un des 3 modes ci-dessous) ---
rem 1) Anthropic direct (defaut)
set "KEX_AGENT_LLM_PROVIDER=anthropic"
set "ANTHROPIC_API_KEY="

rem 2) OpenRouter / passerelle OpenAI-compatible (retirer `rem` et laisser ANTHROPIC_API_KEY vide)
rem set "KEX_AGENT_LLM_PROVIDER=openai"
rem set "OPENROUTER_API_KEY="
rem set "OPENROUTER_BASE_URL=https://openrouter.ai/api/v1"
rem set "OPENROUTER_MODEL=openai/gpt-oss-120b:free"

rem 3) Inference locale via Ollama (retirer `rem` sur SPRING_PROFILES_ACTIVE=ollama)
rem set "SPRING_PROFILES_ACTIVE=ollama"
rem set "OLLAMA_BASE_URL=http://host.docker.internal:11434/v1"
rem set "OLLAMA_MODEL=qwen3:8b"

rem --- Optionnel : ecosysteme SpectraLLM (-f compose/spectrallm-overlay.yml) ---
rem set "SPECTRALLM_URL=http://host.docker.internal:8089"
rem set "SPECTRA_API_KEY="

rem --- Optionnel : sidecar Repowise MCP (-f compose/repowise-sidecar.yml, licence AGPL-3.0-or-later) ---
rem Passer a true pour activer explicitement le sidecar isole (graphe d'appels, flux d'execution, dead code)
rem set "REPOWISE_ACCEPT_AGPL_LICENSE=false"
rem set "REPOWISE_MCP_PORT=7338"
rem set "REPOWISE_MCP_TOOLS=standard,+get_dependency_path,+get_execution_flows"
rem set "REPOWISE_API_KEY="

rem --- Options avancees Argos Supervisor et MCP ---
rem Cle AES-GCM pour persister des serveurs MCP ajoutes depuis la console Web
set "KEX_MCP_STORAGE_KEY="
set "KEX_MCP_REQUEST_TIMEOUT=120s"
set "KEX_MAX_TOOL_CALLS=30"
rem Plafonds de jetons par jour et par demande (0 : sans plafond)
set "KEX_DAILY_TOKEN_LIMIT=3000000"
set "KEX_TASK_TOKEN_LIMIT=1500000"
rem Budget de lecture du code : quick, standard ou full
set "MYARCHITEC_READING_DEPTH=standard"

echo [Argos Architect] Variables chargees (KEX_AGENT_PORT=%KEX_AGENT_PORT%, MYARCHITEC_MCP_PORT=%MYARCHITEC_MCP_PORT%, MYARCHITEC_IMAGE=%MYARCHITEC_IMAGE%).
