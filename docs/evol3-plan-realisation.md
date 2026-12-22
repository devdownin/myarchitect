# MyArchitec — Plan de réalisation Evol 3

**Date :** 19 décembre 2026  
**Statut :** **Phases 1 à 5 + durcissement MCP v2 livrés** (`59` outils MCP uniques, `12` Resources + `5` templates, `11` Prompts, `10` packs YAML / `60` exigences, `13` skills `kex://skills`, `9` JSON Schemas) — voir le parcours utilisateur dans [`parcours-utilisation.md`](./parcours-utilisation.md)  
**Référence stratégique :** [myarchitect.evol3.md](../myarchitect.evol3.md)  
**Périmètre :** Dépôt `myarchitect` (`src/myarchitec/`, `schemas/`, `skills/`, `tests/`, `.github/workflows/`)

| Phase | Branche empilée | Commit | Statut |
|---|---|---|---|
| **Phase 1** — AKM v2 & Provenance `RG-*` | `feat/evol3-phase1-akm-v2` | `773508d` | Livrée |
| **Phase 2** — Impact PR `STALE` & QA croisée | `feat/evol3-phase2-diff-and-qa` | `8260dd9` | Livrée |
| **Phase 3** — Tiroir C4, Revue lot & Tendances | `feat/evol3-phase3-interactive-ux` | `681f0ad` | Livrée |
| **Phase 4** — MCP v2, FINOS CALM, ADR & Skills | `feat/evol3-phase4-mcp-calm-skills` | `84b8705` | Livrée |
| **Phase 5** — System Landscape, Python/TS, TechDocs & DORA/HDS | `feat/evol3-phase5-ecosystem-polyglot` | `875d0cb` | Livrée |

---

## 0. Décisions préalables (avant de coder)

1. **Nommage (`myarchitect` vs `myarchitec`)** : le dépôt Git s'appelle `myarchitect`, tandis que le package Python, les binaires CLI (`myarchitec`, `myarchitec-mcp`) et les URIs MCP (`myarchitec://`) utilisent `myarchitec` (cf. [pyproject.toml](../pyproject.toml)). **Décision retenue :** ne pas renommer le package (évite une rupture de compatibilité) et documenter la distinction dans `README.md`.
2. **Zéro duplication sur la surface MCP (49 → 56 outils uniques)** :
   - Étendre `get_audit_evidence` (dans [evidence.py](../src/myarchitec/report_mcp/evidence.py)) avec des filtres `req_id` / `rule_id` + limites, plutôt que créer un doublon `get_requirement_evidence`.
   - Ajouter le format `"calm"` dans `export_spec_artifacts` ([spec_exporters.py](../src/myarchitec/report_mcp/spec_exporters.py)), et réserver un outil dédié `validate_calm_patterns` uniquement si la validation de patterns CALM est activée.
3. **Rétrocompatibilité & schémas** : toute évolution de modèle Pydantic est suivie d'un `python -m myarchitec.common.export_schemas` et validée en CI par `--check` ([export_schemas.py](../src/myarchitec/common/export_schemas.py)), sans casser `audit-results` v1.2 ni `dat-knowledge` v1.0.
4. **Budget HTML offline** : fixer un plafond d'embarquement du graphe dans les portails HTML autonomes (ex. `<= 1,5 Mo` compressé/tronqué avec lien vers `myarchitec-graph.json`).

---

## 1. Plan de réalisation par phases et lots

### Phase 1 — Graphe de connaissances unifié (AKM v2) & Provenance des spécifications *(P0 · 3–4 sem.)*
> **Objectif :** poser la source de vérité canonique (`myarchitec-graph.json`), les identifiants stables (`fingerprint`) et le registre typé des règles métier `RG-*` / `UC-*`.

| Lot | Travaux techniques | Fichiers cibles | Vérification / DoD |
|---|---|---|---|
| **E3-1.1 — Modèle canonique AKM v2 & JSON Schema** | Créer les modèles Pydantic du graphe unifié (`UnifiedArchitectureGraph`, nœuds `Component`, `Requirement`, `SpecItem`, `Finding`, `Adr`, `Evidence`, arêtes typées, `schema_version="2.0"`), en réutilisant `FactQualification` ([dat/models.py](../src/myarchitec/dat/models.py)) et `HumanReviewStatus`. Enregistrer dans `SCHEMA_MODELS`. | Nouveaux : `src/myarchitec/common/graph_models.py`, `schemas/myarchitec-graph.schema.json` · Édition : [export_schemas.py](../src/myarchitec/common/export_schemas.py) | `export_schemas --check` OK ; `tests/test_graph_models.py` valide sérialisation, invariants et rejet des qualifications invalides |
| **E3-1.2 — Identifiants stables, `fingerprint` & réconciliation** | Implémenter le calcul déterministe de `fingerprint` (`sha256` normalisé sur `symbol` + intention/règle) et un réconciliateur `reconcile_spec_ids(previous, current)` qui conserve les IDs `RG-*` / `UC-*` / `FEAT-*` lors de renommages ou déplacements mineurs. | Nouveau : `src/myarchitec/report_mcp/spec_registry.py` | Tests de non-régression sur un dépôt jouet déplacé/renommé : 100 % des IDs stables préservés |
| **E3-1.3 — Provenance typée des specs & file de revue humaine** | Étendre le flux specs (`spec-data.draft.json` → `spec-registry.json`) avec les champs du §4.2 (`extraction`, `sources[{file,symbol,start_line,end_line,commit}]`, `limits`, `last_verified_commit`, `human_review`). Brancher la revue humaine specs sur `export_review_sheet` / `apply_human_review` / `get_review_queue`. | [spec_bootstrap.py](../src/myarchitec/report_mcp/spec_bootstrap.py), [spec_renderer.py](../src/myarchitec/report_mcp/spec_renderer.py), [review_queue.py](../src/myarchitec/report_mcp/review_queue.py), [spec-traceability.schema.json](../schemas/spec-traceability.schema.json) | Règle `INFERRED` non confirmée rendue avec badge « non validée » ; blocage QA si preuve `file:lines` absente |
| **E3-1.4 — Constructeur de graphe & migration dossiers existants** | Implémenter `build_unified_graph(output_dir)` qui agrège `audit-results.json`, `dat-knowledge.json`, `spec-registry.json` et `evidence-index.json` en `myarchitec-graph.json`. Ajouter une commande CLI `myarchitec graph migrate <dir>` (lecture seule des anciens fichiers). | Nouveau : `src/myarchitec/report_mcp/graph_builder.py` · Édition : [cli.py](../src/myarchitec/cli.py), [dossier.py](../src/myarchitec/report_mcp/dossier.py) | Migration réussie sur tous les fixtures existants de `tests/` sans altérer les anciens JSON |

---

### Phase 2 — Audit différentiel continu, Impact documentaire & Validation croisée *(P0 · 3–4 sem.)*
> **Objectif :** transformer MyArchitec en garde-fou continu sur PR/commit avec détection automatique des éléments `STALE` et contrôle de cohérence global.

| Lot | Travaux techniques | Fichiers cibles | Vérification / DoD |
|---|---|---|---|
| **E3-2.1 — Moteur d'impact documentaire (`STALE`)** | Chaîner `commit_impact` ([commit_impact.py](../src/myarchitec/repo_mcp/commit_impact.py)) avec `myarchitec-graph.json` : mapper `changed_files` / `changed_symbols` / `impacted_components` → règles `RG-*`, exigences `STD-*`, sections arc42 et vues C4 touchées ; basculer leur qualification en `STALE` et reporter les `unresolved_calls` comme impacts possibles. | Nouveau : `src/myarchitec/report_mcp/doc_impact.py` · Édition : [compare.py](../src/myarchitec/report_mcp/compare.py) | 2 exécutions sur le même commit produisent un JSON d'impact strictement identique (`tests/test_doc_impact.py`) |
| **E3-2.2 — Validation croisée bloquante (`validate_dossier_consistency`)** | Implémenter les 5 contrôles croisés du §4.3 : (1) `OpenAPI ↔ code`, (2) `C4 ↔ code`, (3) `STD-*/RG-* ↔ preuve`, (4) `Word ↔ HTML ↔ JSON` (IDs, scores, commits), (5) `v(n-1) ↔ v(n)`. Intégrer comme porte QA dans `build_project_dossier`. | Nouveau : `src/myarchitec/report_mcp/cross_validator.py` · Édition : [dossier.py](../src/myarchitec/report_mcp/dossier.py), [validator.py](../src/myarchitec/report_mcp/validator.py) | Échec garanti (`VALIDATION_FAILED`) si endpoint fantôme, commit désaligné ou preuve manquante ; 0 divergence sur un dossier valide |
| **E3-2.3 — Workflow CI / Commentaire PR sans LLM** | Ajouter la commande CLI `myarchitec impact-pr <repo> --baseline <dossier> --base <ref> --head <ref> --out <dir>` produisant un résumé Markdown compact (composants touchés, `RG-*`/`STD-*` `STALE`, deltas audit, `unresolved_calls`) + workflow GitHub Actions réutilisable. | [cli.py](../src/myarchitec/cli.py), nouveau `.github/workflows/architecture-pr-impact.yml` | Exécution locale + test CLI vérifiant le Markdown PR et les codes retour (`--fail-on-regression`) |

---

### Phase 3 — Expérience interactive (Studio & Portails offline) & Tendances *(P1 · 4–6 sem. — parallélisable avec Phase 4)*
> **Objectif :** rendre le graphe AKM v2 navigable en 1 clic dans le Studio et les portails HTML autonomes.

| Lot | Travaux techniques | Fichiers cibles | Vérification / DoD |
|---|---|---|---|
| **E3-3.1 — Component Context Drawer & Fiche Exigence/Règle** | Ajouter `data-component-id` sur chaque nœud SVG généré par [c4_builder.py](../src/myarchitec/dat/c4_builder.py). Au clic dans `dat.html` / `audit-dashboard.html` / Studio, ouvrir un tiroir latéral affichant : `STD-*`, `RG-*`, `ADR-*`, sources (`Evidence Viewer`) et delta de version. Enrichir les fiches exigences/règles (5 statuts + delta + limites). | [c4_builder.py](../src/myarchitec/dat/c4_builder.py), [html_dashboard.py](../src/myarchitec/report_mcp/html_dashboard.py), [web_ui.py](../src/myarchitec/web_ui.py) | Test HTML/DOM dans `tests/test_studio_ui_and_executive_docx.py` et `tests/test_ux_dashboard_and_cli.py` ; fonctionnement 100 % offline vérifié (zéro dépendance CDN) |
| **E3-3.2 — Navigation 7 vues, Review Workspace unifié & `Ctrl+K` étendu** | Aligner Studio et `audit-dashboard.html` sur les 7 vues du §6.1 ; unifier la file d'arbitrage (constats `F-*`, divergences DAT, ADR proposées, règles `RG-*` `pending`) avec revue par lot ; étendre `Ctrl+K` aux IDs `RG-*`/`ADR-*`/fichiers/composants ; vérifier accessibilité clavier + libellés RGAA. | [web_ui.py](../src/myarchitec/web_ui.py), [html_dashboard.py](../src/myarchitec/report_mcp/html_dashboard.py) | Tests API Studio (revue par lot → persistance + recalcul) et contrôle budget taille HTML offline |
| **E3-3.3 — Historique multi-audits & séries temporelles** | Étendre [studio_gallery.py](../src/myarchitec/report_mcp/studio_gallery.py) et [compare.py](../src/myarchitec/report_mcp/compare.py) pour agréger N instantanés par projet (maturité, constats P0/P1 ouverts, taux `not_verifiable`, éléments `STALE`) et tracer les courbes de tendance en SVG/PNG. | [studio_gallery.py](../src/myarchitec/report_mcp/studio_gallery.py), [charts.py](../src/myarchitec/report_mcp/charts.py), [web_ui.py](../src/myarchitec/web_ui.py) | Test sur une série de 3+ audits synthétiques vérifiant les deltas et le rendu graphique |

---

### Phase 4 — MCP v2, Bibliothèque de Skills, ADR & FINOS CALM *(P1 · 3–4 sem. — parallélisable avec Phase 3)*
> **Objectif :** ouvrir le graphe AKM v2 aux agents IA via MCP (lecture paginée + Resources dynamiques), industrialiser ADR & scénarios métier, et ajouter l'export FINOS CALM.

| Lot | Travaux techniques | Fichiers cibles | Vérification / DoD |
|---|---|---|---|
| **E3-4.1 — Outils de lecture MCP, Pagination & Resources dynamiques** | Implémenter un utilitaire commun de pagination (`cursor` opaque / `limit` borné) et exposer : `list_audits`, `get_audit_summary`, `get_component_context`, `get_business_rules`, `get_documentation_impact`, `validate_dossier_consistency` + extension de `get_audit_evidence`. Ajouter les Resources templates `myarchitec://audits/{id}`, `myarchitec://dossiers/{id}/graph`, `myarchitec://standards/{version}` et les 3 Prompts (`explain-audit`, `prepare-architecture-review`, `architecture-impact-review`). | Nouveau : `src/myarchitec/common/pagination.py` · Édition : [report_mcp/server.py](../src/myarchitec/report_mcp/server.py), [resources_prompts.py](../src/myarchitec/unified_mcp/resources_prompts.py), [unified_mcp/server.py](../src/myarchitec/unified_mcp/server.py), [mcp-contracts.md](./mcp-contracts.md) | `tests/test_mcp_enhancements.py`, `tests/test_mcp_servers_smoke.py` et `tests/test_readme_tools.py` au vert |
| **E3-4.2 — Export & validation FINOS CALM (`calm.json`)** | Ajouter `export_calm_architecture(graph_or_surfaces, output_path)` produisant un modèle JSON conforme FINOS CALM (nodes, relationships, interfaces, metadata + provenance) et un validateur de patterns architecturaux de base (ex. exposition directe BDD, absence de passerelle/auth). Brancher sur `export_spec_artifacts(..., formats=["calm"])`. | [spec_exporters.py](../src/myarchitec/report_mcp/spec_exporters.py), nouveau `src/myarchitec/report_mcp/calm_exporter.py` | Validation JSON Schema CALM + contrôle anti-secrets dans `tests/test_spec_bootstrap_and_exports.py` |
| **E3-4.3 — Cycle de vie ADR bidirectionnel & Scénarios métier structurés** | Relier chaque ADR détectée/proposée aux `component_id`, `finding_id` et `req_id` dans AKM v2 ; ajouter export MADR (`.md`) et section `decisions` dans `workspace.dsl`. Enrichir la découverte fonctionnelle pour générer des scénarios `Given/When/Then` et tables de décision sourcés (depuis `sequence.py` + tests existants). | [context_signals.py](../src/myarchitec/repo_mcp/context_signals.py), [knowledge_builder.py](../src/myarchitec/dat/knowledge_builder.py), [sequence.py](../src/myarchitec/repo_mcp/sequence.py) | Tests unitaires vérifiant liens bidirectionnels ADR ↔ C4 et citations `file:lines` sur chaque scénario |
| **E3-4.4 — Rationalisation & création des Agent Skills** | Enrichir les 3 skills existants (`software-architecture-audit`, `software-specification-discovery`, `spec-functional-analyst`) et créer les 4 skills P0/P1 (`architecture-diff-and-impact`, `cross-deliverable-validation`, `adr-lifecycle`, `architecture-review-brief`) avec entrées, sorties, critères de fin, limites et exemples. Synchroniser le catalogue Kex (`kex_integration.py`). | `skills/*/SKILL.md`, [kex_integration.py](../src/myarchitec/common/kex_integration.py) | Tests `test_site_and_docs.py` et validation taille `<= 3000` car. des exports condensés Kex |

---

### Phase 5 — Écosystème multi-dépôts, Polyglotte & Backstage *(P2 · 6–10 sem.)*
> **Objectif :** passer de l'application isolée au portefeuille SI polyglotte.

| Lot | Travaux techniques | Fichiers cibles | Vérification / DoD |
|---|---|---|---|
| **E3-5.1 — Cartographie multi-dépôts généralisée (`system_landscape`)** | Généraliser [kafka_landscape.py](../src/myarchitec/repo_mcp/kafka_landscape.py) en un graphe inter-dépôts combinant Kafka, clients HTTP/REST (Feign, RestTemplate, HttpClient), schémas BDD partagés et relations `catalog-info.yaml` (`dependsOn`/`providesApis`). Créer le skill `multi-repository-mapping`. | Nouveau : `src/myarchitec/repo_mcp/system_landscape.py`, `skills/multi-repository-mapping/SKILL.md` | Test multi-dépôts (3 services : Kafka + REST + BDD partagée) détectant couplages et constats transverses |
| **E3-5.2 — Parité AST Python/TypeScript & adaptateurs sémantiques opt-in** | Ajouter `tree-sitter-python` et `tree-sitter-typescript` (licence MIT) dans [ast_analyzer.py](../src/myarchitec/repo_mcp/ast_analyzer.py) et [call_graph.py](../src/myarchitec/repo_mcp/call_graph.py). Étudier un adaptateur opt-in (`--allow-exec`) Roslyn / JavaParser pour réduire `unresolved_calls`. | [pyproject.toml](../pyproject.toml), [ast_analyzer.py](../src/myarchitec/repo_mcp/ast_analyzer.py), [call_graph.py](../src/myarchitec/repo_mcp/call_graph.py), `src/myarchitec/tools_mcp/` | Tests AST + `commit_impact` sur fixtures Python (FastAPI) et TypeScript (React/NestJS) |
| **E3-5.3 — Intégration Backstage TechDocs & packs sectoriels** | Ajouter export `mkdocs.yml` + structure `docs/` compatible Backstage TechDocs depuis un dossier AKM v2 ; livrer 1 à 2 packs sectoriels YAML pilotes selon les priorités métier. | [spec_exporters.py](../src/myarchitec/report_mcp/spec_exporters.py), `skills/software-architecture-audit/referentiels/` | Export TechDocs valide + chargement pack via `myarchitec packs` |

---

## 2. Jalons de livraison & Séquencement

```mermaid
flowchart LR
    M1["Jalon M1 — v0.2\n(Fin Phase 1)\nAKM v2 + Provenance RG-*"] --> M2["Jalon M2 — v0.3\n(Fin Phase 2)\nImpact PR STALE + QA croisée"]
    M2 --> M3A["Phase 3 (parallèle)\nStudio C4 + Tendances"]
    M2 --> M3B["Phase 4 (parallèle)\nMCP v2 + CALM + ADR + Skills"]
    M3A --> M3["Jalon M3 — v0.4\nExpérience complète & Interop"]
    M3B --> M3
    M3 --> M4["Jalon M4 — v0.5\n(Fin Phase 5)\nMulti-dépôts + Python/TS"]
```

- **Premier ROI rapide dès M2 (6–8 semaines)** : audit différentiel continu sur PR, détection `STALE` et validation croisée bloquante utilisables en CI sans attendre la refonte UI.

---

## 3. Stratégie qualité & commandes de validation systématiques

À la clôture de chaque lot, exécuter la boucle de validation du dépôt :

```powershell
.\.venv\Scripts\python.exe -m myarchitec.common.export_schemas --check
.\.venv\Scripts\ruff.exe check src tests
.\.venv\Scripts\pytest.exe
```

Maintenir un **corpus de référence** (1 projet Java/Spring Boot, 1 projet .NET, 1 monorepo multi-services) pour mesurer à chaque jalon :
- le taux de stabilité des `fingerprint` `RG-*` entre deux commits,
- le taux d'appels non résolus (`unresolved_calls`),
- le temps d'exécution de `validate_dossier_consistency`,
- la taille finale des fichiers HTML offline.
