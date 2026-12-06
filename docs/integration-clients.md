# Guide d'intégration — Clients MCP, Claude et `kex-anharness`

Ce guide explique comment brancher le skill `software-architecture-audit` et les trois serveurs MCP `myarchitec` dans différents environnements d'agents.

---

## 1. Prérequis

1. Python 3.11+ installé avec l'environnement virtuel du projet :
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -e ".[dev]"
   ```
2. (Optionnel) Outils externes dans le `PATH` pour les contrôles déterministes complets : `git`, `gitleaks`, `semgrep`, `trivy`, `mvn`/`gradle`, `dotnet`, `mmdc`, `soffice`.

---

## 2. Configuration générique MCP (`stdio`)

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

## 3. Intégration Claude (Claude Code / Claude Desktop)

### Serveurs MCP
- **Claude Code (projet) :** copier `mcp_config.example.json` vers `.mcp.json` à la racine de votre espace de travail (en adaptant le chemin vers `.venv/Scripts/python.exe` ou `.venv/bin/python`).
- **Claude Desktop :** fusionner le bloc `mcpServers` dans `claude_desktop_config.json`.

### Skill
- Copier ou lier le dossier `skills/software-architecture-audit/` dans le répertoire de skills reconnu par votre projet (ex. `.claude/skills/software-architecture-audit/` ou `.agents/skills/software-architecture-audit/`), en conservant `SKILL.md`, `referentiel-standard.md` et `heuristiques-detection.md` ensemble.

---

## 4. Intégration `kex-anharness`

`kex-anharness` consomme les skills au format standard (`SKILL.md` + fichiers frères dans le même répertoire) et les serveurs MCP `stdio` déclarés au format `mcpServers` :

1. **Enregistrer le skill :** pointer ou copier `skills/software-architecture-audit/` dans le répertoire de skills configuré pour `kex-anharness`.
2. **Déclarer les serveurs MCP :** importer les entrées `myarchitec-repo`, `myarchitec-tools` et `myarchitec-report` de `mcp_config.example.json` dans la configuration MCP de votre harness.
3. **Politique de sécurité recommandée :** laisser `myarchitec-tools` sans `--allow-exec` par défaut ; n'activer `--allow-exec` que dans un profil d'audit dédié avec environnement isolé.
