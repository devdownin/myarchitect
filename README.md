# MyArchitec — Orchestrateur d'audit d'architecture & serveurs MCP

**MyArchitec** combine un skill d'orchestration IA (`skills/software-architecture-audit/SKILL.md`) et trois serveurs MCP Python spécialisés afin d'auditer un dépôt Git ou un dossier local (priorité **Java / Spring Boot** et **.NET**), d'évaluer sa conformité face à un référentiel et de produire un dossier d'audit traçable (`.docx`, `.json`, `.md`, preuves).

---

## Architecture du dépôt

```text
myarchitec/
├── docs/
│   ├── audit.md                    # Spécification de référence du processus d'audit
│   ├── decisions-alignement.md     # Arbitrages méthodologiques et techniques V1
│   ├── mcp-contracts.md            # Contrats formels des 3 serveurs MCP
│   └── integration-clients.md      # Intégration MCP générique, Claude, kex-anharness
├── skills/
│   └── software-architecture-audit/
│       ├── SKILL.md                # Skill orchestrateur
│       ├── referentiel-standard.md # Référentiel par défaut STD-001 à STD-027
│       └── heuristiques-detection.md
├── schemas/                        # JSON Schemas générés depuis Pydantic v2
├── templates/                      # Modèle DOCX versionné (Phase 3)
├── src/myarchitec/
│   ├── common/                     # Modèles, erreurs, libellés FR, rédaction secrets, exclusions, workspace isolé
│   ├── repo_mcp/                   # Serveur MCP lecture seule (inventaire, graphes, carto, heuristiques)
│   ├── tools_mcp/                  # Serveur MCP exécution isolée (gitleaks, semgrep, trivy, ArchUnit, NetArchTest)
│   └── report_mcp/                 # Serveur MCP référentiel, preuves, QA Phase 8, génération DOCX/MD
├── tests/                          # Suite de tests pytest
└── mcp_config.example.json         # Exemple de configuration MCP stdio
```

---

## Installation rapide

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

Vérifier les schémas JSON et exécuter les tests :

```powershell
.\.venv\Scripts\python.exe -m myarchitec.common.export_schemas --check
.\.venv\Scripts\python.exe -m pytest -v
```

---

## État d'implémentation (Phases 0 à 6)

- **Phase 0 & Phase 1 :** structure projet, alignement documentaire, contrats MCP, modèles Pydantic v2 + JSON Schemas v1.2, masquage de secrets, exclusions, `IsolatedWorkspace` (`git worktree` / copie filtrée).
- **Phase 2 (`myarchitec-repo-mcp`) :** `repository_inventory`, `dependency_graph` (Tarjan), `architecture_map` (Mermaid), `scan_heuristics` (Java/Spring, Kafka, .NET, Docker/K8s, secrets).
- **Phase 3 (`myarchitec-report-mcp`) :** `load_requirements`, `record_audit_evidence`, `get_audit_evidence`, `validate_audit_results` (QA Phase 8), `generate_audit_report` (`.docx` 13 sections + `architecture-overview.md`) + template Word versionné.
- **Phase 4 (`myarchitec-tools-mcp`) :** `list_available_tools`, `run_static_analysis` (`gitleaks`, `semgrep`, `trivy` + fallback secrets Python), `run_architecture_rules` (`ArchUnit`, `NetArchTest` + règles statiques sans build).
- **Phase 5 :** `SKILL.md` refondu en orchestrateur MCP complet (Phases 1 à 9 avec revue contradictoire humaine).
- **Phase 6 :** `compare_audits` (comparaison inter-audits) et suite de tests unitaires + E2E sur projets témoins Java, .NET et dossier sans Git.
