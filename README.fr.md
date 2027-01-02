<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="site/brand/architect-dark.svg">
  <img src="site/brand/architect.svg" alt="Argos Architect" width="96">
</picture>

# Argos Architect

### Understand Your System Architecture

**Donnez-lui un dépôt. Obtenez le dossier d'architecture, avec la ligne de code derrière chaque fait.**

[![CI](https://github.com/devdownin/myarchitect/actions/workflows/ci.yml/badge.svg)](https://github.com/devdownin/myarchitect/actions/workflows/ci.yml)
[![Pages](https://github.com/devdownin/myarchitect/actions/workflows/static.yml/badge.svg)](https://devdownin.github.io/myarchitect/)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![GHCR](https://img.shields.io/badge/ghcr.io-myarchitect-00B4D8?logo=github&logoColor=white)](https://github.com/devdownin/myarchitect/pkgs/container/myarchitect)
[![MCP](https://img.shields.io/badge/MCP-75_Tools_·_14_Skills-071B3A)](docs/mcp-contracts.md)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-00B4D8.svg)](LICENSE)

[Site](https://devdownin.github.io/myarchitect/) · [Ce que vous obtenez](#ce-que-vous-obtenez) · [Démarrage rapide](#démarrage-rapide) · [Le garder juste](#le-garder-juste) · [Avec un assistant IA](#avec-un-assistant-ia) · [Sous le capot](#sous-le-capot) · [Documentation](#documentation) · [English](README.md)

</div>

---

Le dossier d'architecture était juste le jour où il a été écrit. Depuis, trois services se sont ajoutés, deux équipes partagent une base, et le comité se réunit jeudi.

Argos Architect lit le code et écrit le dossier : comment l'application est construite, où elle tourne, comment l'exploiter, et si elle répond à vos exigences. Il ne modifie jamais le dépôt. Ce que le code ne dit pas devient une question adressée à quelqu'un, pas une supposition.

![Argos Architect Studio : projets, éléments à revoir et comparaison d'audits](docs/assets/studio.png)

## Ce que vous obtenez

Une seule commande, `myarchitec analyze`, écrit l'ensemble.

| La question | Le document | Formats |
|---|---|---|
| Comment l'application est-elle construite ? | **Architecture applicative** (DAA) : composants, modèle de données, interfaces, flux | Word, HTML, Markdown, JSON |
| Où et comment tourne-t-elle ? | **Architecture technique** (DAT) : chapitres arc42, diagrammes C4, déploiement, décisions | Word, HTML, Markdown, JSON |
| Comment la tenir en production ? | **Dossier d'exploitation** (DEX) : supervision, procédures, reprise, points bloquants | Word, HTML, Markdown, JSON |
| Répond-elle à nos exigences ? | **Audit** : verdict pour le comité, constats, risques, plan de remédiation | Word, HTML, Markdown, JSON |
| Que doit savoir la direction ? | **Synthèse d'une page**, et ce qui a changé depuis la fois précédente | Word, Markdown |
| Que ne sait-on pas encore ? | **Questions ouvertes**, chacune avec la personne à interroger | Word, Markdown, YAML |

Ajoutez `--with-specs` pour le versant fonctionnel : cas d'usage, règles métier, permissions et scénarios. Les spécifications s'exportent aussi en OpenAPI 3.1, Structurizr, FINOS CALM et Backstage TechDocs.

Ajoutez `--ai` pour confier la suite à un agent IA : il lit le code, contre-vérifie chaque risque, instruit les exigences, écrit le récit, propose des choix d'architecture et des correctifs en patch, puis teste le DAA et le DAT par des questions. Chaque avis cite le code et reste une proposition ; le budget est de 5 $ par défaut. [Comment ça marche](docs/mission-ia.md)

<details>
<summary><strong>Voir les documents, produits à partir de vrais dépôts</strong></summary>

**Audit** — le verdict, la part qui a pu être évaluée, et ce qu'il faut revoir d'abord. Ici, l'outil refuse de trancher parce que trop peu est vérifié.
![Tableau de bord d'audit d'architecture](docs/assets/audit-dashboard.png)

**Architecture technique** — chaque fait est marqué déclaré, observé, déduit ou en conflit.
![Dossier d'architecture technique au format arc42](docs/assets/dat-c4.png)

**Architecture applicative** — domaines et points d'entrée, avec leurs lignes sources.
![Dossier d'architecture applicative](docs/assets/daa.png)

**Paysage Kafka** — applications, topics et groupes de consommateurs de plusieurs dépôts.
![Paysage Kafka de plusieurs dépôts](docs/assets/kafka-landscape.png)

</details>

## Pourquoi il se défend en comité

- **Chaque fait cite son fichier et ses lignes**, et la citation est vérifiée dans le code.
- **Les faits et les déductions sont séparés** : `DECLARED`, `OBSERVED`, `INFERRED`, `STALE`, `CONFLICT`.
- **Une preuve absente ne vaut jamais conformité.** L'exigence reste « non vérifiable » jusqu'à ce qu'une personne tranche.
- **Le dernier mot est humain.** Les relecteurs confirment, nuancent ou écartent chaque constat, et leurs réponses survivent à l'analyse suivante.
- **Il fonctionne sans aucun modèle d'IA**, hors ligne si vous le souhaitez. Un modèle peut enrichir le texte ; les faits n'en ont pas besoin.

L'audit part de 35 exigences et va jusqu'à 60 avec dix packs facultatifs, dont DORA, HDS, NIS2, RGAA et FinOps.

## Démarrage rapide

Avec Docker, sans accès réseau et avec votre dépôt monté en lecture seule :

```bash
mkdir -p audit-output
docker run --rm --network none \
  -v /chemin/vers/votre-depot:/workspace:ro \
  -v "$PWD/audit-output":/audit-output \
  ghcr.io/devdownin/myarchitect:latest analyze /workspace --out /audit-output
```

Ou avec Python 3.11+, depuis un clone de ce dépôt :

```bash
python3 -m venv .venv && . .venv/bin/activate     # Windows : py -m venv .venv ; .venv\Scripts\activate
pip install -e ".[polyglot]"                      # polyglot ajoute l'analyse de Python et TypeScript
myarchitec analyze /chemin/vers/votre-depot --open
myarchitec ui --open                              # le Studio, sur http://127.0.0.1:8096
```

Commencez par la synthèse d'une page, puis les questions ouvertes. Sous Linux, le dossier de sortie doit être inscriptible par l'utilisateur du conteneur ; [`docs/DOCKERHUB.md`](docs/DOCKERHUB.md) l'explique.

## Le garder juste

Un dossier n'est utile que tant qu'il correspond au code. Dans votre pipeline, `myarchitec impact-pr` compare une pull request au dernier dossier et liste ce qu'elle rend périmé : règles métier, exigences, chapitres, diagrammes. Aucun modèle n'est appelé, et vous choisissez si cela bloque la fusion.

```bash
myarchitec impact-pr . --baseline ./audit-output/mon-projet --base origin/main --fail-on-stale
```

En option, `myarchitec review-pr` fait relire le code changé par un modèle : chaque remarque cite une ligne changée et passe une contre-vérification. L'avis ne bloque rien.

Des modèles GitHub Actions et GitLab CI prêts à l'emploi sont dans [`docs/ci-templates/README.md`](docs/ci-templates/README.md).

## Au-delà d'un dépôt

- **Une application répartie sur plusieurs dépôts** reçoit un dossier unique, qui signale les écarts de version et les bases partagées.
- **Un portefeuille entier** reçoit une carte : qui appelle qui, quels topics n'ont pas de consommateur, quelles bases sont partagées.
- **Une plateforme Kafka** voit sa topologie lue dans le code : producteurs, topics, groupes et contrats de messages. Elle peut être comparée à ce que rapporte un vrai cluster.

```bash
myarchitec system-landscape /chemin/vers/les-depots
myarchitec kafka-landscape /chemin/vers/les-depots
```

## Avec un assistant IA

Connectez Claude, Gemini, ChatGPT, Codex ou Antigravity par MCP, et demandez en langage courant : *« Audite ce dépôt en lecture seule et écris le dossier complet. »*

```bash
myarchitec setup --client all --write-instructions --target-dir .
```

L'assistant passe par trois serveurs aux droits distincts, réunis derrière un point d'entrée. La lecture est le défaut ; l'exécution de scanners externes doit être autorisée. En tout : 82 outils, 12 Resources, 12 Prompts et 14 compétences.

```mermaid
flowchart LR
    Agent["Assistant IA<br/>+ 15 compétences"] -->|"lit"| Repo["repo-mcp"]
    Agent -->|"exécute, si autorisé"| Tools["tools-mcp"]
    Agent -->|"écrit les rapports"| Report["report-mcp"]
    Repo -.-> Target["Votre dépôt<br/>(jamais modifié)"]
    Tools --> Work["Copie isolée"]
    Report --> Out["Dossier de sortie"]
```

<details>
<summary><strong>Référence : tous les outils MCP, serveur par serveur</strong></summary>

| Serveur MCP | Mode de permission | Outils exposés | Rôle principal |
|---|---|---|---|
| **`myarchitec-repo-mcp`** | `read_only` | `server_info`, `repository_inventory`, `dependency_graph`, `architecture_map`, `scan_heuristics`, `analyze_ast`, `analyze_debt_hotspots`, `analyze_context_signals`, `analyze_vap_dat`, `discover_topology`, `extract_spec_surfaces`, `kafka_flow_graph`, `kafka_landscape`, `data_model_graph`, `commit_impact`, `propose_nfr_candidates`, `extract_nfr_specs`, `export_supervision_manifest`, `read_source_slice`, `search_code`, `find_callers`, `get_reading_plan`, `get_story_brief`, `system_landscape`, `list_application_repositories`, `align_polyglot_concepts`, `get_ontology_arbitration_brief` | Inventaire technique & EOL, cycles Tarjan, cartographie + séquences, AST polyglotte (Java/C#/Python/TS), hotspots, topologie (5 modes), surfaces fonctionnelles/techniques, flux Kafka & vues transverses SI, inventaire applicatif multi-dépôts, impact commit, ENF et manifeste ARGOS |
| **`myarchitec-tools-mcp`** | `isolated_exec` (opt-in `--allow-exec`) | `server_info`, `list_available_tools`, `run_static_analysis`, `run_architecture_rules` | Détection des binaires, exécution isolée de `gitleaks` (avec fallback Python), `trufflehog`, `semgrep`, `trivy`, `osv-scanner`, `syft` (SBOM CycloneDX), `hadolint`, règles `ARCH-001..004` et `ArchUnit` / `NetArchTest` |
| **`myarchitec-report-mcp`** | `state_write_output_only` | `server_info`, `bootstrap_audit`, `run_pre_audit`, `load_requirements`, `record_audit_evidence`, `get_audit_evidence`, `upsert_finding`, `set_compliance_status`, `get_audit_plan`, `record_examination`, `start_mission`, `next_mission_step`, `submit_mission_step`, `upsert_risk`, `upsert_remediation_action`, `set_human_review`, `get_review_queue`, `export_review_sheet`, `apply_human_review`, `apply_batch_review`, `validate_audit_results`, `generate_audit_report`, `compare_audits`, `import_sarif`, `import_kafka_crosscheck`, `export_remediation_issues`, `validate_and_render_specs`, `generate_spec_report`, `generate_daa`, `generate_dex`, `export_rag_corpus`, `build_project_dossier`, `bootstrap_spec_workspace`, `export_spec_artifacts`, `generate_dat`, `compare_dat`, `manage_dat_mapping`, `review_dat_decision`, `get_architecture_choices`, `decide_architecture_choice`, `list_audits`, `get_audit_summary`, `get_audit_history`, `get_component_context`, `get_business_rules`, `get_documentation_impact`, `validate_dossier_consistency`, `build_architecture_graph`, `record_code_notes`, `record_application_story`, `generate_application_dossier`, `diff_architecture_runs`, `record_ontology_arbitrations` | Pré-collecte & pré-audit sans LLM, ingestion SARIF & croisement Kafka, revue humaine YAML/lot, export Jira/GitHub, contrôle QA bloquant, génération Word/HTML/Markdown, export RAG `argos-rag-doc/v1`, exports OpenAPI/Structurizr/CALM/TechDocs, Auto-DAT arc42, graphe AKM v2, impact PR `STALE` et validation croisée |
| **`myarchitec-mcp`** *(serveur unifié)* | `--profile read-only\|full` | Tous les outils ci-dessus (`82` outils uniques, filtrables via `--toolsets`) + `12` Resources & `12` Prompts MCP natifs | Point d'entrée unique en 1 seule déclaration `mcpServers` (`read-only` par défaut, `full` avec `--allow-exec`) |

</details>

## Sous le capot

```mermaid
flowchart LR
    Src["Dépôt Git,<br/>dossier ou portefeuille"] --> An["Analyse statique<br/>code, config, déploiement"]
    An --> G["Graphe de connaissance<br/>faits et preuves"]
    H["Réponses et revues<br/>humaines"] --> G
    LLM["Modèle d'IA<br/>(facultatif)"] -.-> G
    G --> Doc["DAA · DAT · DEX<br/>audit · synthèse"]
    G --> Std["OpenAPI · C4<br/>CALM · TechDocs"]
    G --> CI["Impact d'une<br/>pull request"]
```

| Couche | Technologies |
|---|---|
| **Code analysé** | Java (Spring Boot, JAX-RS), .NET, Python, TypeScript |
| **Cœur** | Python 3.11+, Tree-sitter, Pydantic |
| **Livrables** | `python-docx`, HTML autonome, JSON Schemas |
| **MCP** | `stdio`, `streamable-http` ou `sse`, avec un jeton statique ou OIDC |
| **Scanners facultatifs** | `gitleaks`, `trufflehog`, `semgrep`, `trivy`, `osv-scanner`, `syft`, `hadolint`, ArchUnit, NetArchTest |

**Ce qu'il laisse à d'autres.** Argos Architect ne remplace ni vos scanners de sécurité ni vos outils de qualité de code : il exécute ou importe leurs résultats et les situe dans l'architecture. Il ne se connecte pas non plus aux brokers ni aux serveurs de supervision de production.

Un sidecar facultatif, [`compose/repowise-sidecar.yml`](compose/repowise-sidecar.yml), ajoute des flux d'exécution plus détaillés. Il est sous `AGPL-3.0-or-later` et refuse de démarrer tant que vous n'acceptez pas cette licence.

## Feuille de route

| Statut | Capacité |
|---|---|
| **Disponible** | Tout ce qui est décrit ci-dessus. La dernière version publiée est `v0.10.0` |
| **À l'étude** | SQL écrit hors ORM (Dapper, JDBC, MyBatis), analyse plus fine de Java et C# par des compilateurs facultatifs, rendu complet de Kustomize |

## Documentation

| Je veux… | À lire |
|---|---|
| Commencer, pas à pas | [`docs/parcours-utilisation.md`](docs/parcours-utilisation.md) |
| Comprendre chaque document | [`docs/architecture-applicative.md`](docs/architecture-applicative.md) · [`docs/dat-engine.md`](docs/dat-engine.md) · [`docs/dossier-exploitation.md`](docs/dossier-exploitation.md) |
| Lancer un audit et le relire | [`docs/audit.md`](docs/audit.md) · [`docs/instruction-audit.md`](docs/instruction-audit.md) |
| Confier l'audit à un agent IA | [`docs/mission-ia.md`](docs/mission-ia.md) |
| Retrouver les spécifications dans le code | [`docs/specification-discovery.md`](docs/specification-discovery.md) |
| Travailler sur plusieurs dépôts | [`docs/coherence-multi-depots.md`](docs/coherence-multi-depots.md) |
| Répondre aux questions et régler la sortie | [`docs/reglages-et-reponses.md`](docs/reglages-et-reponses.md) |
| Faire lire le code par un modèle | [`docs/lecture-du-code.md`](docs/lecture-du-code.md) |
| Connecter un assistant ou un serveur | [`docs/integration-clients.md`](docs/integration-clients.md) · [`docs/mcp-contracts.md`](docs/mcp-contracts.md) |
| Passer de la conception à la supervision | [`docs/supervision-manifest.md`](docs/supervision-manifest.md) |

## Contribuer

```bash
pip install -e ".[dev,polyglot]"
ruff check src tests
python -m myarchitec.common.export_schemas --check
pytest -n auto
```

## Licence et statut

Développement actif : voir [`CHANGELOG.md`](CHANGELOG.md). [GNU Affero General Public License v3.0](LICENSE) ; les versions jusqu'à la 0.8.0 restent sous Apache-2.0. La police [Inter](https://rsms.me/inter/) embarquée est sous [SIL OFL 1.1](src/myarchitec/common/fonts/OFL.txt). Argos Architect s'appelait MyArchitec : le dépôt, la commande `myarchitec` et les images gardent ce nom.

---

Argos Architect fonctionne seul. C'est aussi le versant conception de la [suite ARGOS](https://github.com/devdownin/Argos) : le contrat de supervision qu'une équipe déclare à côté de son code s'exporte d'ici et peut devenir de la supervision.
