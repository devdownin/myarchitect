# MyArchitec — Synthèse stratégique & Feuille de route Evol 3

**Date :** 19 décembre 2026  
**Sources analysées :**
1. *MyArchitec — Analyse comparative et recommandations* (positionnement marché, UX, MCP, Skills, feuille de route)
2. *MyArchitec — Innovations 2025-2026* (solutions émergentes, R&D 2026, architecture hybride, FINOS CALM, validation croisée)
3. **Confrontation directe au dépôt réel `myarchitect`** (`src/myarchitec/`, `schemas/`, `skills/`, `docs/`)

---

## 1. Synthèse exécutive & Positionnement cible (Evol 3)

### Vision consolidée
Faire évoluer **MyArchitec** vers une **plateforme de reconstruction, d'audit et de validation continue de l'architecture et des spécifications**, reliant de bout en bout le code source, les composants C4, les exigences (`STD-*`), les spécifications (`FEAT-*`, `UC-*`, `RG-*`), les décisions d'architecture (ADR), les constats d'audit et leurs preuves vérifiées.

### Les trois différenciateurs clés
1. **Traçabilité** — Chaque conclusion, règle métier ou décision est reliée à ses sources (`fichier:lignes`, symbole, commit), sa qualification épistémique, son niveau de confiance et ses limites explicites.
2. **Cohérence** — Un **modèle de connaissances canonique unique** alimente tous les livrables (Word, portails HTML offline, C4/Structurizr, OpenAPI, FINOS CALM, réponses MCP), avec validation croisée bloquante.
3. **Continuité** — L'analyse différentielle entre deux versions (commit/PR/release) calcule non seulement les deltas d'audit mais aussi **l'impact documentaire** (règles métier, exigences et sections arc42 à réexaminer).

### Enseignement majeur de la confrontation au dépôt réel
Les deux études externes n'avaient pas accès au code source de MyArchitec et ont donc classé en P0/P1 plusieurs fondations **déjà implémentées et matures** dans le dépôt :
- Comparaison d'audits (`compare_audits`) et de DAT (`compare_dat`),
- 5 statuts de conformité, qualification épistémique (`InfoLevel` côté audit v1.2, `FactQualification` côté Auto-DAT) et revue contradictoire humaine (`human-review.yml`, `get_review_queue`, `review_dat_decision`),
- 8 packs YAML modulaires (`35` à `52` exigences, `--packs auto|all`, porte CAT),
- Architecture MCP à 3 serveurs isolés + serveur unifié `myarchitec-mcp` (`49` outils, `--toolsets`, `10` Resources, `7` Prompts, `8` codes d'erreur, Streamable HTTP, Bearer + OIDC),
- Portails HTML 100 % offline (`audit-dashboard.html`, `specs-dashboard.html`, `dat.html` avec C4 SVG zoom/pan) et **MyArchitec Studio** (`web_ui.py`, wizard 3 étapes, `Ctrl+K`, galerie multi-projets),
- Analyse AST Tree-sitter (`ast_analyzer.py`), graphe d'appels & impact de commit (`commit_impact.py`), règles `ArchUnit`/`NetArchTest`, vue multi-dépôts Kafka (`kafka_landscape.py`) et identité Backstage (`catalog-info.yaml`).

**Conséquence stratégique pour Evol 3 :** ne pas réinventer ces briques, mais **les unifier autour d'un Graphe de Connaissances commun (AKM v2)**, chaîner l'**impact documentaire continu**, typifier la **provenance des règles métier/spécifications**, ajouter la **validation croisée inter-livrables**, enrichir la **navigation interactive C4** et ouvrir l'interopérabilité vers **FINOS CALM**.

---

## 2. Analyse croisée des deux études (Marché & R&D 2025–2026)

### 2.1 Panorama consolidé des 14 solutions de référence

| Solution | Apport principal | Pertinence | Situation actuelle dans MyArchitec |
|---|---|---|---|
| [Structurizr](https://docs.structurizr.com/workspaces) | C4 as code (`workspace.dsl`), validation, inspection, ADR | Très élevée | Export `workspace.dsl` déjà présent (`spec_exporters.py`) ; à compléter sur les ADR et la validation |
| [CodeBoarding](https://github.com/CodeBoarding/CodeBoarding) | Analyse statique + IA, cartes interactives, diff d'architecture sur PR | Très élevée | `commit_impact` + `compare_audits` existent séparément ; le diff d'impact PR/documentaire est à chaîner |
| [FINOS CALM](https://calm.finos.org/introduction/what-is-calm/) | Architecture as Code JSON + validation de patterns architecturaux | Très élevée | **Absent** — levier majeur Evol 3 en complément de Structurizr DSL |
| [Archyl](https://www.archyl.com/) | Découverte C4 par IA, ADR, intégration MCP, suivi continu | Très élevée | C4 + MCP + ADR partiellement couverts ; suivi continu et liaison ADR ↔ C4 à renforcer |
| [IcePanel](https://docs.icepanel.io/core-features/modelling) | Modélisation C4 interactive, vues hiérarchiques, collaboration | Très élevée | `dat.html` offre zoom/pan C4 SVG ; drill-down unifié composant → Audit/Specs/ADR à construire |
| [AWS Transform](https://docs.aws.amazon.com/transform/latest/userguide/transform-app-mainframe-workflow.html) | Extraction de règles métier puis génération d'exigences de modernisation | Très élevée | `spec-functional-analyst` + `spec_surfaces.py` posent les bases ; registre typé `RG-*` à structurer |
| [Sanciti RGEN](https://www.sanciti.ai/agents/rgen/) | Extraction de spécifications, cas d'usage et tests depuis code + docs | Très élevée | `bootstrap_spec_workspace` + `validate_and_render_specs` ; enrichir scénarios Given/When/Then & tables de décision |
| [ReqSpell](https://www.aspiresys.com/softspell/reqspell) | Reconstruction d'un modèle d'exigences à partir de systèmes existants | Élevée | Couvert sur les surfaces techniques ; à étendre vers un modèle d'exigences métier structuré |
| [Google Cloud Mainframe](https://cloud.google.com/blog/products/infrastructure-modernization/mainframe-migration-and-modernization-with-ai) | Découverte automatique des domaines métier et frontières applicatives | Élevée | `discover_topology` couvre 5 topologies ; regroupement sémantique en domaines métier à outiller |
| [ArchUnit](https://www.archunit.org/) | Tests automatisés de règles architecturales Java (couches, dépendances) | Élevée | **Déjà intégré** avec `NetArchTest` et `ARCH-001..004` (`tools_mcp/arch_rules.py`) |
| [DocuEye](https://docueye.com/) | Visualisation C4, Structurizr DSL, validation de modèles | Élevée | `c4_builder.py` valide Mermaid ; validation croisée C4 ↔ code à ajouter |
| [Swimm](https://marketplace.visualstudio.com/items?itemName=Swimm.SwimmVS) | Documentation couplée au code, suivi automatique d'obsolescence | Élevée | Concept clé à intégrer via le statut `STALE` déclenché par `commit_impact` |
| [Backstage TechDocs](https://backstage.io/docs/features/techdocs/) | Catalogue de services (`catalog-info.yaml`), docs Markdown, recherche | Élevée | `catalog-info.yaml` déjà lu (`catalog_info.py`) ; publication TechDocs et catalogue multi-apps en P2 |
| [CodeRabbit](https://docs.coderabbit.ai/knowledge-base) | Contexte multi-dépôts, instructions d'agents, intégrations MCP | Moyenne à élevée | `kafka_landscape` + `myarchitec-mcp` ; généralisation multi-dépôts hors Kafka en P2 |

### 2.2 Enseignements des 5 publications scientifiques 2026

| Travail scientifique | Mécanisme clé | Principe directeur imposé à MyArchitec Evol 3 |
|---|---|---|
| **ArchAgent** (janv. 2026) | Analyse statique + segmentation adaptative + synthèse LLM multi-vues | **1. Pipeline hybride déterministe → IA :** construire d'abord un graphe technique déterministe, puis solliciter le LLM sur un contexte borné pour les regroupements métier. |
| **Architecture Recovery Revisited** (IEEE COMPSAC 2026) | Graphe de connaissances issu du code + raisonnement sémantique | **1. (renforcement) :** ancrer toute abstraction de composant sur des nœuds/arêtes vérifiés du graphe de code. |
| **ReqLens** (AACL 2026) | Extraction de candidats → vérification passages sources → qualité → traçabilité → revue humaine | **2. Provenance & revue humaine obligatoires :** aucune règle métier ou exigence inférée n'est publiée sans ses citations exactes (`file`, `symbol`, `commit`) et son statut de validation. |
| **A-SAW** (oct. 2026) | Génération documentaire pilotée par un modèle C4 versionné + catalogue typé + gabarits | **3. Source de vérité unique :** produire arc42, C4, spécifications, Word et HTML depuis un même modèle canonique versionné. |
| **Can Agents Reconstruct Microservice Architecture?** (ESEM 2026) | Limites de fiabilité des LLM en reconstruction autonome | **4. Honnêteté épistémique :** conserver systématiquement les preuves, le taux de couverture, les appels non résolus (`unresolved_calls`) et les limites d'analyse. |

---

## 3. Confrontation à l'implémentation réelle de `myarchitect` (Acquis vs Écarts)

| Capacité recommandée | Statut réel | Implémentation existante dans le dépôt | Écart à combler en Evol 3 |
|---|---|---|---|
| **Comparaison d'audits & de DAT** | ✅ Implémenté | `src/myarchitec/report_mcp/compare.py` (`compare_audits`), `compare_dat` | Ajouter l'historique multi-versions (> 2 audits) et le calcul d'impact sur specs/arc42 |
| **Qualification épistémique & 5 statuts** | ✅ Implémenté | `schemas/audit-results.schema.json` v1.2 (`compliant`, `partially_compliant`, `non_compliant`, `not_verifiable`, `not_applicable`, `InfoLevel`, `HumanReviewStatus`) ; `src/myarchitec/dat/models.py` (`FactQualification` : `DECLARED`, `OBSERVED`, `INFERRED`, `UNKNOWN`, `STALE`, `CONFLICT`) | Étendre cette qualification typée aux règles métier `RG-*` et cas d'usage `UC-*` unitaires |
| **Référentiels modulaires & profils** | ✅ Implémenté | 8 packs YAML dans `skills/software-architecture-audit/referentiels/` (`35`→`52` exigences, `--packs auto\|all`, porte Go/No-Go CAT) | Enrichir à la demande avec des profils sectoriels métier (banque, santé, industrie…) |
| **Extraction statique / AST / règles archi** | ✅ Implémenté | `repo_mcp/ast_analyzer.py`, `call_graph.py`, `commit_impact.py` (Tree-sitter Java/C#), `spec_surfaces.py` (multi-langages), `tools_mcp/arch_rules.py` (`ArchUnit`, `NetArchTest`, `ARCH-001..004`) | Parité AST/call-graph complète Python & TypeScript ; adaptateurs sémantiques opt-in (Roslyn / JavaParser / Spoon) pour réduire les appels non résolus |
| **Architecture MCP & contrats** | ✅ Implémenté | 3 serveurs isolés + `myarchitec-mcp` unifié (`49` outils, `--toolsets`, `10` Resources, `7` Prompts), `common/errors.py` (`8` codes), Streamable HTTP, Bearer + OIDC, progress notifications | Ajouter outils de lecture/exploration granulaire pour agents, Resources dynamiques par audit/dossier et pagination (`cursor`/`limit`) |
| **UI Studio & Portails HTML offline** | ✅ Implémenté | `src/myarchitec/web_ui.py` (MyArchitec Studio, wizard 3 étapes, `Ctrl+K`, Auto-DAT, galerie), `html_dashboard.py` (`audit-dashboard.html`, `specs-dashboard.html`), `dat.html` (C4 SVG zoom/pan) | Panneau unifié au clic sur un composant C4 (Audit + Specs + ADR + Diff), vue tendances historiques, Evidence Viewer dédié |
| **Graphe de connaissances unifié** | 🟡 Partiel | 3 modèles séparés (`audit-results.json`, `dat-knowledge.json`, `spec-traceability.json`) reliés par `Finding.impacted_features`, `SpecLinkedAudit` et `build_project_dossier` | **Unifier dans un modèle canonique (AKM v2)** à identifiants stables transverses |
| **Provenance structurée des règles métier & scénarios** | 🟡 Partiel | `spec-traceability.json` vérifie `fichier:lignes` ; `sequence.py` génère les séquences critiques ; `bootstrap_spec_workspace` pré-remplit `work/spec-data.draft.json` | Créer un registre JSON typé des `RG-*` / `UC-*` / scénarios Given-When-Then / tables de décision avec statut `observed\|inferred\|confirmed` et file de revue humaine |
| **Audit différentiel continu & impact documentaire** | 🟡 Partiel | `commit_impact`, `compare_audits` et `compare_dat` existent indépendamment | **Chaîner** commit/PR → symboles/composants touchés → `RG-*`, `STD-*` et sections arc42 marqués `STALE` + commentaire PR CI |
| **Validation croisée inter-livrables** | 🟡 Partiel | QA bloquante séparée sur Audit (`validate_audit_results`) et Specs (`validate_and_render_specs`) | Ajouter un contrôleur global `validate_dossier_consistency` (`OpenAPI ↔ code`, `C4 ↔ code`, `Exigence ↔ preuve`, `Word ↔ HTML ↔ JSON`, `DAT ↔ Audit ↔ Specs`) |
| **Cycle de vie ADR** | 🟡 Partiel | Inventaire ADR (`analyze_context_signals`), arbitrage (`review_dat_decision`) | Liaison bidirectionnelle ADR ↔ composants C4 ↔ constats ↔ specs ; export MADR / Structurizr decisions |
| **Multi-dépôts & écosystème Backstage** | 🟡 Partiel | `kafka_landscape.py`, `discover_topology` (5 modes), `catalog_info.py` (`catalog-info.yaml`), `supervision_export.py` | Généraliser la cartographie multi-dépôts aux flux HTTP, bases partagées et services Backstage |
| **Export & validation FINOS CALM** | 🆕 Absent | `spec_exporters.py` exporte uniquement OpenAPI 3.1 et Structurizr `workspace.dsl` | Ajouter export `calm.json` et validation contre des patterns CALM structurés |

---

## 4. Architecture cible Evol 3 — Graphe de Connaissances Unifié (AKM v2)

### 4.1 Pipeline unifié et flux de données

```mermaid
flowchart TD
    subgraph Collecte["1. Extraction hybride (Déterministe + IA bornée)"]
        AST["Analyse statique & AST\n(Tree-sitter, call_graph, spec_surfaces)"]
        Decl["Déclarations & CI\n(catalog-info.yaml, argos, SARIF, Octopus, ADR)"]
        LLM["Synthèse LLM ciblée\n(regroupement métier, RG-*, scénarios)"]
    end

    subgraph AKM["2. Graphe de Connaissances Unifié (AKM v2 — myarchitec-graph.json)"]
        App["Application / Version (commit, ref)"]
        Comp["Composants C4\n(Symboles, APIs, Events, BDD)"]
        Specs["Spécifications typées\n(FEAT-*, UC-*, RG-*, Scénarios)"]
        Audit["Audit & Gouvernance\n(STD-*, Constats F-*, Risques, Preuves)"]
        ADR["Décisions (ADR-*)"]
        App --> Comp
        App --> Specs
        App --> Audit
        App --> ADR
        Comp <--> Specs
        Comp <--> Audit
        Comp <--> ADR
        Specs <--> Audit
    end

    subgraph QA["3. Moteur de Validation Croisée & Diff Continu"]
        CrossVal["Validation croisée bloquante\n(API↔Code, C4↔Code, Req↔Preuve, Word↔HTML)"]
        Diff["Diff & Impact documentaire\n(commit_impact + compare → éléments STALE)"]
    end

    subgraph Outputs["4. Livrables & Interfaces (Source unique)"]
        Docs["Word (.docx) & Markdown (arc42, specs)"]
        Portals["Portails HTML offline & MyArchitec Studio"]
        AaC["Exports Architecture-as-Code\n(OpenAPI 3.1, Structurizr DSL, FINOS CALM)"]
        MCP["Serveurs MCP\n(Tools, Resources dynamiques, Prompts)"]
    end

    AST --> AKM
    Decl --> AKM
    AST --> LLM --> AKM
    AKM --> CrossVal
    AKM --> Diff
    CrossVal --> Outputs
    Diff --> Outputs
```

### 4.2 Schéma canonique d'une spécification / règle métier avec provenance
Aligné sur les conventions Pydantic / JSON Schema existantes de MyArchitec (`audit-results.schema.json` et `dat-knowledge.schema.json`) :

```json
{
  "id": "RG-0042",
  "type": "business_rule",
  "title": "Interdiction d'expédition d'une commande annulée",
  "description": "Une commande dont le statut est CANCELLED ne peut plus être expédiée.",
  "qualification": "INFERRED",
  "confidence": "HIGH",
  "sources": [
    {
      "file": "src/main/java/com/acme/order/OrderService.java",
      "symbol": "OrderService.shipOrder",
      "start_line": 114,
      "end_line": 128,
      "commit": "abc123def456"
    }
  ],
  "linked_components": ["order-service"],
  "linked_features": ["FEAT-003"],
  "linked_requirements": ["STD-012"],
  "human_review": {
    "status": "pending",
    "reviewer": null,
    "reviewed_at": null,
    "justification": null
  },
  "freshness": "CURRENT"
}
```

### 4.3 Contrôles de validation croisée inter-livrables
Conformément aux recommandations **arc42** (privilégier la traçabilité sur les exigences et composants critiques plutôt qu'une exhaustivité coûteuse), le moteur de validation croisée vérifie 5 invariants avant publication d'un dossier :

| Contrôle croisé | Invariant vérifié | Action en cas d'écart |
|---|---|---|
| **API ↔ Code** | Chaque opération de `openapi-inferred.yaml` pointe vers un point d'entrée vérifié | Alerte QA / blocage si endpoint fantôme |
| **C4 ↔ Code** | Chaque composant technique `OBSERVED` des vues C4/Structurizr possède une source vérifiée | Signalement d'écart déclaratif vs observé (`CONFLICT`) |
| **Exigence / Règle ↔ Preuve** | Chaque conclusion critique (`STD-*`) et règle métier (`RG-*`) possède une provenance ou une limite documentée | Blocage QA (`VALIDATION_FAILED`) si preuve introuvable |
| **Word ↔ HTML ↔ JSON** | Les identifiants, scores, compteurs et commits concordent entre `.docx`, `.html` et `.json` | Échec de consolidation `build_project_dossier` |
| **Audit / DAT `v(n-1)` ↔ `v(n)`** | Les changements sont reproductibles et distinguent dérive réelle vs changement de référentiel/périmètre | Avertissement explicite dans le rapport de diff |

---

## 5. Backlog fonctionnel priorisé Evol 3 (P0 / P1 / P2)

| Priorité | Chantier Evol 3 | Bénéfice clé | Point d'ancrage dans le dépôt |
|---|---|---|---|
| **P0** | **1. Graphe de connaissances unifié (AKM v2) & IDs stables** | Source unique reliant composants, `STD-*`, `FEAT-*`/`UC-*`/`RG-*`, `F-*`, `ADR-*` et preuves | `src/myarchitec/dat/models.py`, `common/models.py`, `schemas/` |
| **P0** | **2. Provenance typée des règles métier & revue humaine specs** | Aligne les spécifications sur le niveau de rigueur épistémique d'Audit et Auto-DAT (ReqLens) | `src/myarchitec/report_mcp/spec_bootstrap.py`, `spec_renderer.py`, `schemas/spec-traceability.schema.json` |
| **P0** | **3. Audit différentiel continu & impact documentaire PR/commit** | Identifie automatiquement les `RG-*`, `STD-*` et sections arc42 devenus `STALE` sur un commit/PR | `src/myarchitec/repo_mcp/commit_impact.py`, `report_mcp/compare.py`, `.github/workflows/` |
| **P0** | **4. Validation croisée inter-livrables (`validate_dossier_consistency`)** | Garantit la cohérence globale Code ↔ C4 ↔ OpenAPI ↔ Audit ↔ Specs ↔ Word/HTML | `src/myarchitec/report_mcp/dossier.py`, `validator.py` |
| **P1** | **5. Explorateur C4 interactif avec fiche composant unifiée** | Clic sur un composant C4 → vue consolidée exigences, règles métier, ADR, sources et diff | `src/myarchitec/dat/c4_builder.py`, `report_mcp/html_dashboard.py`, `web_ui.py` |
| **P1** | **6. Historique multi-audits & tendances** | Suivi temporel sur N versions : maturité, constats P0/P1 ouverts, taux `not_verifiable`, dette | `src/myarchitec/report_mcp/compare.py`, `studio_gallery.py`, `web_ui.py` |
| **P1** | **7. Découverte structurée de scénarios métier** | Génère séquences, cas d'usage, Given/When/Then et tables de décision sourcés depuis code + tests | `src/myarchitec/repo_mcp/sequence.py`, `skills/spec-functional-analyst/` |
| **P1** | **8. Export & validation FINOS CALM (`calm.json`)** | Interopérabilité Architecture-as-Code JSON et vérification de patterns architecturaux | `src/myarchitec/report_mcp/spec_exporters.py` |
| **P1** | **9. Cycle de vie ADR bidirectionnel** | Lie chaque ADR aux composants C4, constats et specs ; export MADR / Structurizr decisions | `src/myarchitec/repo_mcp/context_signals.py`, `dat/knowledge_builder.py`, `review_dat_decision` |
| **P2** | **10. Cartographie multi-dépôts généralisée** | Étend `kafka_landscape` aux appels HTTP/REST, bases partagées et services Backstage | `src/myarchitec/repo_mcp/kafka_landscape.py`, `topology.py`, `catalog_info.py` |
| **P2** | **11. Parité AST Python/TypeScript & adaptateurs sémantiques opt-in** | Graphe d'appels Python/TS + résolution optionnelle JavaParser/Spoon et Roslyn | `src/myarchitec/repo_mcp/ast_analyzer.py`, `call_graph.py`, `tools_mcp/` |
| **P2** | **12. Intégration Backstage TechDocs & packs sectoriels étendus** | Publication directe dans Backstage et référentiels métier additionnels | `skills/software-architecture-audit/referentiels/`, `report_mcp/` |

---

## 6. Évolutions UI / UX (MyArchitec Studio & Portails Offline)

### 6.1 Navigation unifiée en 7 vues
Les deux études convergent vers une architecture d'information en 7 vues, directement compatible avec `web_ui.py` (Studio), `audit-dashboard.html` et `dat.html` :

| Vue | Contenu & usages |
|---|---|
| **1. Portfolio & Vue d'ensemble** | Applications, score de maturité, couverture, tendances historiques, actions prioritaires |
| **2. Architecture Explorer (C4)** | Diagrammes C4 interactifs hiérarchiques (Contexte → Conteneurs → Composants), filtres par qualification |
| **3. Exigences & Conformité** | Matrice `STD-*`, recherche, filtres par statut/pack/porte CAT, preuves et deltas |
| **4. Spécifications & Règles métier** | Domaines `FEAT-*`, cas d'usage `UC-*`, règles `RG-*`, APIs, événements, scénarios Given/When/Then |
| **5. Décisions (ADR) & Review Workspace** | File d'arbitrage unifiée (constats audit, divergences DAT, ADR proposées, règles métier `pending`) |
| **6. Comparaison & Impact (Diff)** | Diff entre deux versions, composants/APIs modifiés, éléments documentaires marqués `STALE` |
| **7. Livrables & Exports** | Aperçu et téléchargement Word, Markdown, HTML offline, OpenAPI, Structurizr DSL, FINOS CALM, Jira/GitHub |

### 6.2 Deux fonctionnalités phares combinées
1. **Component Context Drawer (depuis un nœud C4) :** un clic sur un composant C4 ouvre un panneau latéral regroupant ses exigences `STD-*`, ses règles métier `RG-*`, ses ADR associées, ses fichiers sources (`Evidence Viewer`) et les évolutions constatées depuis la version précédente.
2. **Fiche Exigence / Règle enrichie :** affiche systématiquement l'identifiant stable, la description, l'applicabilité/justification, le statut explicite (`conforme`, `partiellement conforme`, `non conforme`, `non applicable`, `indéterminé`), les preuves `fichier:lignes`, le niveau de confiance et les limites, les composants impactés, les actions proposées et le delta vs l'audit précédent.

### 6.3 Principes Design System & Accessibilité
- **Recherche globale (`Ctrl+K`)** étendue aux identifiants (`STD-*`, `F-*`, `RG-*`, `ADR-*`), fichiers et composants.
- **Filtres persistants** et affichage progressif des détails (évite la surcharge cognitive sur les gros dossiers).
- **Accessibilité (RGAA)** : couleurs toujours doublées de libellés textuels, navigation clavier complète, compatibilité lecteur d'écran.
- **Contrainte non négociable :** préservation intégrale du **mode HTML autonome 100 % offline** (`audit-dashboard.html`, `dat.html`, `specs-dashboard.html`) pour le partage hors réseau.

---

## 7. Évolutions MCP & Bibliothèque de Skills (Différentiel vs Existant)

### 7.1 Enrichissement ciblé du catalogue MCP
Les 3 serveurs isolés (`myarchitec-repo-mcp`, `myarchitec-tools-mcp`, `myarchitec-report-mcp`) et le serveur unifié `myarchitec-mcp` (`49` outils, `--toolsets`) sont conservés. Evol 3 comble les manques côté **lecture granulaire pour agents IA**, **Resources dynamiques** et **pagination** :

| Type MCP | Ajout Evol 3 | Usage | Serveur / Toolset |
|---|---|---|---|
| **Tool** | `list_audits` | Lister les audits/dossiers disponibles dans un répertoire de rapports | `report_mcp` / `audit` |
| **Tool** | `get_audit_summary` | Récupérer une synthèse compacte (score, top risques, portes CAT, deltas) | `report_mcp` / `audit` |
| **Tool** | `get_component_context` | Explorer un composant du graphe unifié (APIs, `STD-*`, `RG-*`, `ADR-*`, sources) | `report_mcp` / `core` |
| **Tool** | `get_requirement_evidence` | Retrouver toutes les preuves, justifications et limites d'une exigence `STD-*` ou règle `RG-*` | `report_mcp` / `audit,specs` |
| **Tool** | `get_business_rules` | Interroger les règles métier `RG-*` filtrées par domaine, composant ou statut de validation | `report_mcp` / `specs` |
| **Tool** | `get_documentation_impact` | Calculer les exigences, règles métier et sections arc42 impactées par un commit/PR | `report_mcp` / `audit,dat` |
| **Tool** | `validate_dossier_consistency` | Exécuter les 5 contrôles de validation croisée inter-livrables | `report_mcp` / `core` |
| **Tool** | `export_calm` | Exporter l'architecture au format FINOS CALM JSON et valider les patterns | `report_mcp` / `specs,dat` |
| **Resource** | `myarchitec://audits/{id}` | Lire un dossier d'audit consolidé en lecture directe | `report_mcp` / `unified_mcp` |
| **Resource** | `myarchitec://dossiers/{id}/graph` | Accéder au graphe de connaissances unifié (`myarchitec-graph.json`) | `report_mcp` / `unified_mcp` |
| **Resource** | `myarchitec://standards/{version}` | Consulter une version précise d'un référentiel | `report_mcp` / `unified_mcp` |
| **Prompt** | `explain-audit` | Expliquer les résultats et écarts d'un audit selon le public (tech / CODIR) | `unified_mcp` |
| **Prompt** | `prepare-architecture-review` | Préparer un dossier de synthèse pour un comité d'architecture (CAT) | `unified_mcp` |
| **Prompt** | `architecture-impact-review` | Analyser l'impact architectural et documentaire d'une PR ou release | `unified_mcp` |

**Durcissement des contrats MCP :** réponses structurées versionnées (`schema_version`), pagination homogène (`cursor` / `limit`) sur les listes volumineuses, identifiants stables identiques entre MCP/Word/HTML/C4, provenance et limites systématiquement présentes dans les charges utiles.

### 7.2 Rationalisation des Agent Skills
Pour éviter toute redondance avec les **8 skills déjà présents** (`software-architecture-audit`, `software-specification-discovery` et les 6 `spec-*`), Evol 3 privilégie l'enrichissement ciblé et ne crée que 5 nouveaux skills à forte valeur :

| Catégorie | Skill | Action Evol 3 | Priorité |
|---|---|---|---|
| **Existant enrichi** | `software-architecture-audit` | Intégrer le diff d'impact documentaire et la validation croisée | P0 |
| **Existant enrichi** | `software-specification-discovery` | Produire le registre typé JSON de provenance des `RG-*`/`UC-*` | P0 |
| **Existant enrichi** | `spec-functional-analyst` | Ajouter scénarios Given/When/Then et tables de décision sourcés | P1 |
| **Nouveau skill** | `architecture-diff-and-impact` | Expliquer les différences entre versions et lister les livrables `STALE` | P0 |
| **Nouveau skill** | `cross-deliverable-validation` | Auditer la cohérence croisée Code ↔ C4 ↔ OpenAPI ↔ Specs ↔ Audit | P0 |
| **Nouveau skill** | `adr-lifecycle` | Découvrir les ADR, les relier aux composants C4 et préparer les arbitrages | P1 |
| **Nouveau skill** | `architecture-review-brief` | Produire une synthèse décisionnelle prête pour comité d'architecture (CAT) | P1 |
| **Nouveau skill** | `multi-repository-mapping` | Cartographier les dépendances inter-applications (Kafka, HTTP, BDD, Backstage) | P2 |

Chaque skill devra formaliser ses entrées, sorties attendues, critères de fin, limites explicites et exemples de référence.

---

## 8. Feuille de route consolidée Evol 3, Garde-fous & Critères de réussite

### 8.1 Feuille de route en 5 phases

| Phase | Priorité | Livrables clés | Modules cibles | Effort indicatif |
|---|---|---|---|---|
| **Phase 1 — Graphe unifié & Provenance specs** | P0 | Schéma `myarchitec-graph.json` (AKM v2), IDs stables inter-livrables, registre typé `RG-*`/`UC-*` avec revue humaine | `dat/models.py`, `common/models.py`, `report_mcp/spec_*`, `schemas/` | 3 à 4 semaines |
| **Phase 2 — Diff continu, Impact & Validation croisée** | P0 | Chaînage `commit_impact` → `get_documentation_impact` (`STALE`), `validate_dossier_consistency`, workflow PR CI | `repo_mcp/commit_impact.py`, `report_mcp/compare.py`, `dossier.py`, `validator.py` | 3 à 4 semaines |
| **Phase 3 — Expérience interactive & Tendances** | P1 | Component Context Drawer sur C4, Review Workspace unifié, Evidence Viewer, historique multi-audits (mode offline conservé) | `web_ui.py`, `report_mcp/html_dashboard.py`, `dat/c4_builder.py`, `studio_gallery.py` | 4 à 6 semaines |
| **Phase 4 — MCP, Skills, ADR & FINOS CALM** | P1 | Nouveaux tools/resources/prompts MCP + pagination, 5 skills ciblés, export `calm.json`, cycle de vie ADR + scénarios Given/When/Then | `report_mcp/server.py`, `unified_mcp/`, `spec_exporters.py`, `skills/` | 3 à 4 semaines |
| **Phase 5 — Écosystème & Multi-langages** | P2 | Cartographie multi-dépôts généralisée (HTTP/BDD/Kafka), parité AST Python/TS (+ adaptateurs opt-in Roslyn/JavaParser), Backstage TechDocs | `repo_mcp/kafka_landscape.py`, `ast_analyzer.py`, `call_graph.py`, `topology.py` | 6 à 10 semaines |

*Estimations indicatives pour une équipe connaissant le dépôt, à affiner lors du découpage en tickets techniques.*

### 8.2 Garde-fous architecturaux
- **Licence AGPL-3.0-only :** le cœur `myarchitec` est sous AGPL v3 ; toute dépendance embarquée doit avoir une licence compatible, et les outils tiers optionnels comme Repowise restent isolés en conteneur sidecar opt-in (modèle Repowise déjà acté dans `docs/decisions-alignement.md`).
- **Traçabilité ciblée (arc42) :** concentrer la traçabilité fine sur les composants critiques, les exigences `STD-*` à fort enjeu et les règles métier clés afin d'éviter le bruit et le coût de maintenance d'une traçabilité exhaustive.
- **Maîtrise des limites LLM (ESEM 2026) :** jamais de reconstruction « boîte noire » ; chaque inférence IA reste explicitement qualifiée (`INFERRED`), bornée par les faits déterministes et soumise à validation humaine.
- **Rétrocompatibilité des contrats :** préserver la compatibilité des schémas `audit-results` v1.2, `dat-knowledge` v1.0 et `supervision-manifest`, ainsi que le mode CI sans LLM (`myarchitec pre-audit`) et les portails HTML offline.

### 8.3 Critères de réussite mesurables
- **100 %** des conclusions critiques (`STD-*`) et règles métier (`RG-*`) publiées disposent d'une provenance consultable (`fichier:lignes` + commit) ou d'une limite explicitement déclarée.
- **0 divergence** d'identifiant, de score ou de commit entre `.json`, `.docx`, `.html`, `workspace.dsl`, `openapi-inferred.yaml` et `calm.json` sur un dossier validé par `validate_dossier_consistency`.
- **Reproductibilité CI :** un diff sur une PR identifie de façon déterministe les composants touchés et les éléments documentaires passés `STALE`.
- **Navigation directe :** depuis un composant C4 dans le portail HTML ou Studio, un architecte accède en 1 clic à ses exigences, règles métier, ADR, preuves code et évolutions.
- **Autonomie agent MCP :** un agent obtient une synthèse ciblée, un contexte composant ou l'impact documentaire d'une version en un appel MCP borné et paginé.
