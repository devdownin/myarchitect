# Plan d'évolution `Kex-anHarness` (Argos Supervisor) — Intégration `ARCH-DIFF` & `ONTO-1..4`

> Document de spécification et feuille de route technique destiné au dépôt **`Kex-anHarness`** (Argos Supervisor) suite aux livraisons **`ONTO-1/2/3/4`** et **`ARCH-DIFF`** fusionnées sur `main` dans [Argos Architect (`myarchitect`)](../README.fr.md).

---

## 1. Contexte & cartographie des nouveautés `myarchitect` (`v0.10.1+`)

Argos Architect expose désormais **`82` outils MCP uniques** (`12` Resources + `5` templates, `12` Prompts, `15` Agent Skills publiés via `kex://skills`) ainsi que deux capacités transverses majeures directement exploitables par **Argos Supervisor (`Kex-anHarness`)** :

1. **Ontologie polyglotte Java / C# / Python (`ONTO-1..4`)** :
   - Filtrage déterministe du boilerplate framework et normalisation de radicaux métier (`domain_synonyms.yml`).
   - Alignement multi-dépôts 100 % offline (forme `tree-sitter` `0.40` + lexical `0.35` + canaux Kafka/bus/tables `0.25`) → concepts canoniques `INFERRED`, dérives de types `SL-CONCEPT-DRIFT`, relations sémantiques induites et **bande grise `ambiguous_candidates` (`AMB-NNN`, `0.48–0.72`)**.
   - Boucle d'arbitrage IA ciblé **sans auto-validation** (`status: "proposed"`) + validation humaine 1-clic avec apprentissage persistant dans `domain_synonyms.yml`.
2. **Diff d'architecture multi-artefacts (`ARCH-DIFF`)** :
   - Comparaison déterministe de deux dossiers d'analyse (ou directement de deux dépôts sources via `--from-source`) sur l'audit (maturité + verdict CAT), le graphe unifié AKM v2 (`myarchitec-graph.json`), les surfaces DAA (endpoints HTTP/gRPC, topics/messages, jobs, datastores, tables SQL) et le paysage système/ontologie.
   - Schéma **Mermaid diff visuel** coloré (`added` vert, `removed` rouge, `changed` orange) et livrables `arch-diff.{json,md,mmd,html}`.

### Nouveaux outils MCP & profils de sécurité

| Outil MCP | Serveur | Annotation | `strict-read-only` | Toolsets | Cache Kex | Gouvernance Kex |
|---|---|---|---|---|---|---|
| `align_polyglot_concepts` | `repo_mcp` | `read_only` | Oui | `essential`, `audit`, `specs`, `kafka` | `5m` | Libre (lecture seule) |
| `get_ontology_arbitration_brief` | `repo_mcp` | `read_only` | Oui | `essential`, `audit`, `specs`, `kafka` | `2m` | Libre (lecture seule, extraits masqués) |
| `diff_architecture_runs` | `report_mcp` | `read_only` | Oui | `essential`, `audit`, `dat`, `specs` | `5m` | Libre (lecture seule, n'écrit rien) |
| `record_ontology_arbitrations` | `report_mcp` | `output_write` | Non | `essential`, `audit`, `specs`, `kafka` | — | Autorisé au modèle (`status: "proposed"` uniquement, jamais auto-validé) |

### Nouveaux types documentaires Argos RAG (`argos-rag-doc/v1`)

`export_rag_corpus` produit désormais 4 nouveaux `argos_doc_type` dans le frontmatter YAML :

| `argos_doc_type` | Fichier source | Contenu clé |
|---|---|---|
| `ONTOLOGY` | `domain-ontology.md` *(synthétisé automatiquement)* | Glossaire des concepts canoniques polyglottes, implémentations Java/.NET/Python, champs/canaux partagés et alertes `SL-CONCEPT-DRIFT` |
| `ARCH_DIFF` | `arch-diff.md` | Delta d'audit (score + verdict CAT), graphe AKM v2, API, Kafka, SQL, ontologie et Mermaid diff |
| `SYSTEM_LANDSCAPE` | `system-landscape.md` | Cartographie multi-dépôts (Kafka, HTTP/REST, RabbitMQ, `SL-SHARED-DB`, `SL-UNDECLARED-DEP`) |
| `APPLICATION_DOSSIER` | `applications/*/application.md` | Dossier consolidé d'une application multi-dépôts, incluant la section *Concepts métier partagés & dérives* |

---

## 2. Lot 0 — Configuration Spring Boot, Gouvernance & Diagnostic

> **Statut côté `myarchitect` :** déjà livré dans [`compose/kex-myarchitec.yml`](../compose/kex-myarchitec.yml) et [`src/myarchitec/common/kex_integration.py`](../src/myarchitec/common/kex_integration.py).

### Actions côté `Kex-anHarness`
1. **Aligner les TTLs par défaut** dans `application.yml` (en plus de la surcouche `compose/kex-myarchitec.yml`) :
   ```yaml
   kex:
     agent:
       tools:
         read-cache:
           ttl:
             align_polyglot_concepts: 5m
             get_ontology_arbitration_brief: 2m
             diff_architecture_runs: 5m
   ```
2. **Maintenir la frontière `governed-only`** :
   - Laisser `record_ontology_arbitrations` libre d'appel pour l'agent (comme `record_code_notes`, il ne valide aucune décision métier).
   - Placer **tout futur outil ou action UI de validation humaine / écriture dans `domain_synonyms.yml`** (ou relais vers `POST /api/portfolio/ontology/decision`) sous `governed-only: ${KEX_GOVERN_MYARCHITEC_REVIEW:true}`.
3. **Rafraîchir les 15 compétences `kex://skills`** :
   - `architecture-diff-and-impact`, `multi-repository-mapping` et `software-architecture-audit` (compacte `<= 3 000` car.) intègrent déjà les 4 nouveaux outils.
   - Vérifier la sonde `myarchitec kex-probe` : les clés `archdiff_onto_tools_present` et `missing_archdiff_onto_tools` confirment que `MYARCHITEC_TOOLSETS` (`essential` ou `all`) expose bien les 4 outils.

---

## 3. Lot 1 — Argos RAG (`AS-RAG`) : nouvelles facettes & Query Expansion polyglotte

### Objectif
Permettre aux utilisateurs d'Argos Supervisor d'interroger naturellement le patrimoine multi-dépôts et ses évolutions (*« Quels services manipulent le concept `Parcours` ? »*, *« Qu'est-ce qui a changé depuis la dernière release ? »*) sans connaître les noms exacts de classes dans chaque langage.

### Évolutions à implémenter dans `Kex-anHarness` (`com.kex.agent.knowledge` / module RAG)
1. **Étendre la liste des `argos_doc_type` indexés et filtrables** :
   - Ajouter `ONTOLOGY`, `ARCH_DIFF`, `SYSTEM_LANDSCAPE`, `APPLICATION_DOSSIER` aux filtres de facettes (API + console Web `/app`).
   - Exemple de frontmatter reçu :
     ```yaml
     ---
     argos_schema: "argos-rag-doc/v1"
     argos_component_id: "peage-suite"
     argos_system: "peage"
     argos_owner: "team-peage"
     argos_doc_type: "ONTOLOGY"
     argos_commit_sha: "39724b2..."
     argos_generated_at: "2027-01-01T16:00:00Z"
     argos_source_file: "domain-ontology.md"
     ---
     ```
2. **Boost par intention dans le reranker hybride** :
   - Question métier transverse (*concept*, *entité*, *modèle partagé*, *dérive de type*, *synonyme*) → léger boost (ex. `×1.25`) sur `ONTOLOGY` et `APPLICATION_DOSSIER`.
   - Question d'évolution (*changé*, *diff*, *régression*, *depuis la v…*, *nouveau constat*) → léger boost (`×1.25`) sur `ARCH_DIFF`.
   - Question de couplage / dépendances inter-services → boost sur `SYSTEM_LANDSCAPE`.
3. **Query Expansion polyglotte depuis `ONTOLOGY`** :
   - À l'indexation de tout document `argos_doc_type: "ONTOLOGY"`, extraire une table légère `synonyme/implémentation -> radical canonique + implémentations sœurs` (ex. `TrajetEntity` ↔ `ParcoursDto` ↔ `parcours`).
   - Lors d'une requête RAG mentionnant un nom de classe ou un terme d'un seul langage (ex. `TrajetEntity`), enrichir la requête BM25/hybride avec ses alias validés (borné à 3–5 termes max pour éviter la dilution).

### Critères d'acceptation (Lot 1)
- [ ] Les 4 nouveaux `argos_doc_type` sont ingérés, filtrables par facette et affichés avec un badge distinct dans la console.
- [ ] Une recherche contenant `TrajetEntity` (Java) remonte les chunks du service .NET documentant `ParcoursDto` lorsqu'un `domain-ontology.md` les relie.
- [ ] Tests unitaires JUnit couvrant le parsing frontmatter, le boost par intention et la query expansion bornée.

---

## 4. Lot 2 — Cartes A2UI riches dans `/app` (`ARCH-DIFF` & `Ontologie`)

### Objectif
Rendre visuellement les sorties JSON riches de `diff_architecture_runs`, `align_polyglot_concepts`, `system_landscape` et `record_ontology_arbitrations` sous forme de cartes interactives dans l'espace utilisateur `/app` (`KEX_UI_A2UI_ENABLED=true`), sur le même modèle que les cartes d'audit existantes.

### 4.1 Carte A2UI « Diff d'architecture (`ARCH-DIFF`) »
- **Déclencheur :** tout appel d'outil `diff_architecture_runs`.
- **Champs JSON consommés :**
  ```json
  {
    "schema_version": "1.0",
    "baseline_dir": "...",
    "current_dir": "...",
    "sources_compared": { "audit": true, "graph": true, "daa": true, "system_landscape": false },
    "summary": {
      "score_delta": 11.1,
      "baseline_cat_verdict": "NO-GO CAT",
      "current_cat_verdict": "GO SOUS RÉSERVE CAT",
      "findings_new": 3,
      "findings_resolved": 11,
      "nodes_added": 10,
      "nodes_removed": 55,
      "nodes_modified": 6,
      "edges_added": 74,
      "edges_removed": 179,
      "endpoints_added": 0,
      "endpoints_removed": 3,
      "topics_added": 7,
      "topics_removed": 24,
      "tables_changed": 0,
      "concepts_added": 1,
      "concept_drifts_new": 1,
      "concept_drifts_resolved": 0,
      "has_changes": true
    },
    "mermaid": "flowchart LR\n    classDef added ...",
    "output_files": { "html": ".../arch-diff.html" }
  }
  ```
- **Rendu attendu dans `/app` :**
  1. Bandeau verdict CAT (`baseline_cat_verdict → current_cat_verdict`) + badge delta score (`+X.X pts` vert / `-X.X pts` rouge).
  2. Rangée de KPI compacts : Constats (`+N/-R`), API (`+A/-R`), Topics (`+A/-R`), Tables SQL, Graphe AKM v2 (`+N/-R`), Dérives ontologie (`+N/-R`).
  3. **Aperçu Mermaid diff visuel** (rendu SVG client-side sécurisé avec `securityLevel: 'strict'`, boutons Zoom / Copier Mermaid).
  4. Lien signé A2UI vers `arch-diff.html` via `/reports/` lorsque `output_files.html` est sous `KEX_UI_A2UI_AUDIT_REPORTS_OUTPUT_ROOT`.

### 4.2 Carte A2UI « Ontologie & Dérives polyglottes »
- **Déclencheurs :** `align_polyglot_concepts`, `system_landscape` (si `domain_ontology` non vide) et `record_ontology_arbitrations`.
- **Champs JSON consommés :**
  - `domain_ontology.canonical_concepts[]` : `concept_id`, `canonical_name`, `qualification` (`INFERRED`/`VALIDATED`/`CONFLICT`), `score`, `languages[]`, `applications[]`, `cross_language`, `shared_fields[]`, `shared_channels[]`, `field_divergences[]`.
  - `domain_ontology.drift_findings[]` : `code` (`SL-CONCEPT-DRIFT`), `severity`, `subject`, `message`, `concept_id`.
  - `domain_ontology.ambiguous_candidates[]` : `pair_id` (`AMB-NNN`), `score`, `left` / `right` (`app`, `language`, `name`, `evidence`), `shared_fields[]`, `ai_proposal` (`status`, `verdict`, `canonical_name`, `rationale`, `confidence`, `challenger_verdict`).
- **Rendu attendu dans `/app` :**
  1. KPI synthétiques (Concepts alignés, Inter-langages, Dérives `SL-CONCEPT-DRIFT`, Boilerplate filtré, Paires à arbitrer).
  2. Tableau compact des concepts canoniques avec badges `Polyglotte` et encadré d'alerte orange pour les `SL-CONCEPT-DRIFT`.
  3. Accordéon *Paires ambiguës (`AMB-NNN`)* affichant l'éventuelle `ai_proposal` (`Proposition IA : SAME_CONCEPT`, justification, verdict challenger) et **boutons d'action gouvernés** :
     - **Valider + Synonyme** → demande approbation explicite, puis promeut le concept et enregistre la règle dans `domain_synonyms.yml`.
     - **Écarter** → marque la paire `contested` sans l'effacer de l'historique.

### Garde-fous sécurité A2UI
- Échappement HTML strict sur tous les champs issus du code (`canonical_name`, `rationale`, `evidence`, labels Mermaid).
- Aucune exécution de script dans les SVG Mermaid (`securityLevel: 'strict'`).
- Liens `/reports/` systématiquement signés via `KEX_UI_A2UI_AUDIT_REPORTS_SIGNING_KEY` (jamais d'exposition du Bearer `MYARCHITEC_MCP_AUTH_TOKEN` au navigateur).

---

## 5. Lot 3 — Orchestrateur d'arbitrage IA bande grise (Lecteur + Challenger)

### Objectif
Permettre à `Kex-anHarness` d'arbitrer automatiquement la bande grise `ambiguous_candidates` (`0.48–0.72`) d'un paysage multi-dépôts à très faible coût token (~10× inférieur à une lecture globale), avec contre-vérification indépendante et **zéro auto-validation sans humain**.

### Diagramme de séquence

```mermaid
sequenceDiagram
    actor Arch as Architecte SI
    participant Kex as Kex-anHarness (Orchestrateur)
    participant MCP as myarchitec-mcp
    participant Reader as Modèle Lecteur
    participant Chall as Modèle Challenger

    Arch->>Kex: POST /api/agent/architect/ontology-arbitrations
    Kex->>MCP: get_ontology_arbitration_brief(landscape_path, repos_root, max_pairs=12)
    MCP-->>Kex: pairs[] (AMB-NNN + extraits masqués) + instructions + response_schema

    loop Lots de 3 à 5 paires (dans le budget plafonné)
        Kex->>Reader: Prompt anti-injection + paires + response_schema strict
        Reader-->>Kex: decisions[] (SAME_CONCEPT | SUBTYPE | DISTINCT_CONCEPT)
    end

    loop Paires classées SAME_CONCEPT uniquement
        Kex->>Chall: Contre-vérification indépendante (même code, sans biais)
        Chall-->>Kex: challenger_verdict (stands | refuted | unsure) + motif
    end

    Kex->>MCP: record_ontology_arbitrations(landscape_path, decisions, model, challenger_model)
    MCP-->>Kex: recorded_count, rejected_count (status="proposed")
    Kex-->>Arch: Carte A2UI Ontologie (propositions à valider en 1 clic)
```

### Contrat d'API proposé côté `Kex-anHarness`
- **Endpoint :** `POST /api/agent/architect/ontology-arbitrations` (protégé par rôle `OPERATOR` + Bearer `KEX_AGENT_API_KEY`, activé via `kex.agent.architect-mission.enabled=true`).
- **Payload d'entrée :**
  ```json
  {
    "landscapePath": "/audit-output/_transverse/system-landscape/system-landscape.json",
    "reposRoot": "/target",
    "maxPairs": 12,
    "budgetUsd": 0.50,
    "model": "optionnel",
    "challengerModel": "optionnel"
  }
  ```
- **Règles de robustesse :**
  - Ne jamais envoyer de code non masqué (s'appuyer sur `source_slice` déjà masqué par `get_ontology_arbitration_brief`).
  - Valider strictement la sortie du lecteur contre `response_schema` (verdicts autorisés : `SAME_CONCEPT`, `SUBTYPE`, `DISTINCT_CONCEPT`, `rationale` obligatoire).
  - Si le challenger retourne `refuted` avec une justification étayée, conserver `challenger_verdict: "refuted"` dans la proposition afin que l'architecte voie immédiatement le désaccord (ou basculer le verdict proposé à `DISTINCT_CONCEPT` en mentionnant la réfutation).
  - Comptabiliser la consommation dans `TokenBudgetService` (`KEX_DAILY_TOKEN_LIMIT` / `KEX_TASK_TOKEN_LIMIT`).

---

## 6. Lot 4 — Veille proactive `ARCH-DIFF` post-mission & Croisement `Kafka Explorer`

### 6.1 Alerte proactive `ARCH-DIFF` en fin de mission Architect
Lorsqu'une mission `Kex-anHarness` (`POST /api/agent/architect/missions`) se termine sur un composant disposant déjà d'un dossier d'analyse précédent :
1. Appeler automatiquement `diff_architecture_runs(baseline_dir=previousDir, current_dir=currentDir, include_mermaid=true)`.
2. Évaluer les règles d'alerte configurables (`kex.agent.architect-diff.alerts.*`) :
   - **Régression de verdict CAT** (`GO CAT` → `GO SOUS RÉSERVE CAT` ou `NO-GO CAT`),
   - **Baisse de score de maturité** supérieure au seuil configuré (défaut : `score_delta <= -5.0`),
   - **Rupture de contrat / surface** (`endpoints_removed > 0` ou `topics_removed > 0`),
   - **Nouvelle dérive polyglotte** (`concept_drifts_new > 0`).
3. Si au moins un seuil est franchi, émettre une notification dans `user-notifications` (console `/app`) et joindre la carte A2UI `ARCH-DIFF` au compte rendu de mission.

### 6.2 Croisement `Kafka Explorer` × `ONTO-4`
Lorsque `Kafka Explorer` est connecté (`KAFKA_EXPLORER_URL` dans `kex-myarchitec.yml`) et qu'`align_polyglot_concepts` signale :
- une dérive `SL-CONCEPT-DRIFT` portant sur un `shared_channels` de type `topic:<nom>`, ou
- une paire ambiguë `AMB-NNN` partageant un topic Kafka,

l'orchestrateur d'arbitrage (Lot 3) peut interroger le serveur MCP `Kafka Explorer` en lecture seule pour récupérer le schéma/échantillon de structure réellement observé sur le cluster, et l'injecter comme **contexte factuel supplémentaire** dans le prompt du modèle lecteur + challenger avant d'appeler `record_ontology_arbitrations`.

---

## 7. Feuille de route & critères de recette

| Lot | Périmètre `Kex-anHarness` | Priorité | Dépendances | Tests attendus |
|---|---|---|---|---|
| **Lot 0** | `application.yml` (`read-cache.ttl` + `governed-only`) & import `kex://skills` | P0 | `myarchitect >= 0.10.1` | `ToolReadCacheTest`, `McpSkillImporterTest` |
| **Lot 1** | Facettes Argos RAG (`ONTOLOGY`, `ARCH_DIFF`, `SYSTEM_LANDSCAPE`, `APPLICATION_DOSSIER`) + query expansion | P1 | Lot 0 | `KnowledgeServiceTest` (facettes, boost, expansion bornée) |
| **Lot 2** | Cartes A2UI `ARCH-DIFF` (Mermaid diff) & `Ontologie` (actions gouvernées) | P1 | Lot 0 | Tests unitaires A2UI + capture/non-régression UI + test XSS |
| **Lot 3** | Orchestrateur `POST /api/agent/architect/ontology-arbitrations` (Lecteur + Challenger) | P2 | Lots 0 & 2 | Tests mock MCP (budget, refus schéma invalide, statut `proposed` strict) |
| **Lot 4** | Veille post-mission `ARCH-DIFF` + croisement `Kafka Explorer` | P2 | Lots 2 & 3 | Tests déclenchement alerte sur régression CAT / `SL-CONCEPT-DRIFT` |

---

## 8. Prompt prêt à copier dans une session `Kex-anHarness`

Pour lancer l'implémentation directement dans le workspace **`Kex-anHarness`** (après synchronisation avec `origin/main`) :

> « Lis le document de spécification `c:\app\GitHub\myarchitect\docs\kex-anharness-evolutions.md`. Commence par vérifier l'état de la branche et implémente les **Lots 0, 1 et 2** (TTLs `read-cache` pour `align_polyglot_concepts` / `get_ontology_arbitration_brief` / `diff_architecture_runs`, facettes Argos RAG `ONTOLOGY` / `ARCH_DIFF` / `SYSTEM_LANDSCAPE` / `APPLICATION_DOSSIER` avec query expansion polyglotte, et cartes A2UI `ARCH-DIFF` avec Mermaid diff + `Ontologie` avec boutons gouvernés). Ajoute les tests JUnit et UI correspondants, puis prépare les Lots 3 et 4. »
