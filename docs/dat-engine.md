# Argos Architect Auto-DAT Engine (arc42)

> Guide d'[Argos Architect](../README.fr.md), de la [suite ARGOS](https://devdownin.github.io/Argos/).

Le moteur **Auto-DAT** (`myarchitec.dat`) génère, réconcilie et maintient un **Dossier d'Architecture Technique (DAT)** structuré selon **arc42** à partir des faits observables du dépôt, des déclarations du projet et, en option, des métadonnées de déploiement **Octopus Deploy** (en lecture seule).

> **Étape 2 / 6 du parcours recommandé** ([`parcours-utilisation.md`](./parcours-utilisation.md)) — *Documenter l'architecture vivante après la découverte des spécifications ([`specification-discovery.md`](./specification-discovery.md)).*  
> **Étape suivante :** évaluer la conformité et la dette technique dans l'**audit 13 axes** ([`audit.md`](./audit.md)), puis unifier le tout dans le graphe **AKM v2** (`myarchitec graph build`).

```mermaid
flowchart LR
    Code["Code & Configs\n(OBSERVED)"] --> Engine["Moteur Auto-DAT\nreconcile_knowledge()"]
    Decl["catalog-info / ADR / VAP\n(DECLARED)"] --> Engine
    Octo["Octopus Deploy RO\n(optionnel)"] --> Engine
    Engine --> Out["dat-knowledge.json\ndat.md (arc42)\ndat.docx (Word)\ndat.html (C4 SVG interactif)"]
```

---

## 1. Principes et qualification factuelle

Chaque fait du modèle canonique **`ArchitectureKnowledgeModel`** (conforme au schéma [`schemas/dat-knowledge.schema.json`](../schemas/dat-knowledge.schema.json)) est explicitement qualifié afin de ne jamais mélanger preuve code, déclaration documentaire et proposition :

| Qualification | Signification |
|---|---|
| `OBSERVED` | Fait directement lu dans le code source, les manifests de build, les configurations ou un collecteur lecture seule. |
| `DECLARED` | Décision ou information déclarée (ex. `catalog-info.yaml`, `argos-supervision.yaml`, ADR validée, mapping validé). |
| `PROPOSED` | Proposition inférée ou ADR candidate soumise à validation humaine. |
| `DIVERGENT` | Écart détecté entre deux sources (ex. déclaratif vs code ou code vs déploiement), nécessitant un arbitrage humain. |
| `STALE` | Élément devenu potentiellement obsolète suite à une modification de code (PR/commit) détectée par `impact-pr` / `get_documentation_impact` sur le graphe unifié AKM v2. |

---

## 2. Pipeline de génération et de réconciliation

1. **Collecte lecture seule** (`knowledge_builder.py`) :
   - Inventaire, topologie, dépendances, surfaces API/événements, flux Kafka, paramétrage des clients Kafka (§ 8.1 et 8.2 du DAT), signaux de contexte et ADR du dépôt (`IsolatedWorkspace`, zéro modification de la cible).
   - **Déploiement déclaré** (`runtime_topology.py`) : manifestes Kubernetes, surcouches Kustomize, chartes Helm rendues et fichiers Docker Compose (voir § 2.1).
   - **Schémas C4 de l'équipe** (`documented_c4.py`) : Mermaid (`C4Context`, `C4Container`, `C4Component`, `C4Deployment`) dans un fichier Markdown ou `.mmd`, et C4-PlantUML. Le chapitre 5 les reprend avec leur source et leurs descriptions, six au plus, sans les comparer au code. Un `flowchart` libre et un fichier Structurizr ne sont pas lus.
   - Collecteur optionnel **Octopus Deploy** (`octopus.py`) strictement lecture seule (`GET` uniquement) pour relever les environnements, cibles, variables non sensibles et releases.
   - **Lecture du code par un LLM** (`code_reading.py`, facultative) : objet, contraintes, rôle des blocs, échanges, données, règles communes, scénarios de qualité, systèmes externes, stratégie, scénarios, ADR proposées, gabarits Helm, réponses proposées et contradictions, repris de `code-notes.json` et marqués `INFERRED`. Voir [`lecture-du-code.md`](lecture-du-code.md).
2. **Registre de mappings validés** (`manage_dat_mapping` / `myarchitec dat mapping`) :
   - Associe de façon explicite un `component_id` Git à un espace/projet externe (ex. Octopus Deploy) avec traçabilité de l'acteur et des notes.
3. **Réconciliation & détection de divergences** (`reconcile_knowledge`) :
   - Croise les faits observés, déclarés et de déploiement pour faire ressortir les divergences (`divergences[]`), les ADR proposées (`adrs_proposed[]`) et les avertissements (`generation_warnings[]`).
   - Registre des risques (§ 11.2) : ceux de l'audit du même code (`R-*`, même niveau), puis les divergences critiques ou élevées (`RISK-*`). Sans audit, seul `R-SECRETS` est repris du scan.
4. **Rendu multi-formats** (`template_engine.py`, `c4_builder.py`, `generator.py`) :
   - **Chapitres couverts** : un chapitre ne compte que s'il a un contenu propre. Un gabarit vide, le glossaire du dossier lui-même, une liste déjà donnée ailleurs ou une lecture par LLM ne comptent pas. L'annexe A nomme les autres.
   - **Vue d'ensemble** : dans Word, un schéma partagé en plusieurs figures commence par une page qui montre tout, noms seuls.
   - Gabarit Handlebars `arc42` (exposé aussi en Resource MCP `myarchitec://templates/dat-arc42`).
   - Diagrammes **C4** (Contexte, Conteneurs, Déploiement) en Mermaid et SVG interactif.
   - Livrables produits :
     - `dat-knowledge.json` (source de vérité validée par `schemas/dat-knowledge.schema.json`) ;
     - `dat.md` (dossier Markdown arc42 prêt pour Git / Confluence / GitLab) ;
     - `dat.docx` (Word : même contenu que `dat.md`, diagrammes C4 et de déploiement en images à taille d'impression) ;
     - `dat.html` (portail HTML autonome 100 % offline : diagrammes C4 SVG zoom/pan, mode sombre, filtrage, badges ADR & divergences, revue interactive).

Le DAT et le DAA portent aussi le tableau **Versions et fin de support** des composants principaux (`support_table.py`), avec les dates d'endoflife.date embarquées dans `eol_catalog.json`. `Support étendu` précise s'il est commercial. Une version lue dans Docker Compose est signalée « à confirmer pour la production ».

### 2.1 Déploiement déclaré et questions ouvertes

La section 7 du DAT montre ce que le dépôt demande : charges, images, instances, sondes, dépendances, points d'exposition et points d'attention, chacun avec sa preuve `fichier:ligne`. Elle ne dit pas ce qui tourne réellement.

| Source | Lu | Non lu |
|---|---|---|
| **Kubernetes** | Charges, CronJob, Service, Ingress, HPA, NetworkPolicy, comptes de service, noms des secrets | Ressources d'opérateurs (CRD) |
| **Kustomize** | Namespace, réplicas et images des surcouches | Correctifs (`patches`) |
| **Helm** | Charte rendue par l'outil (`helm_render.py`, sans Helm ni réseau) avec `values.yaml`, puis avec chaque `values-<environnement>.yaml` ou `environments/<environnement>/…`, en `INFERRED`. Si un environnement d'exploitation est décrit, lui seul est jugé | Valeurs données au déploiement (`--set`), dépendances absentes du dépôt (`charts/*.tgz` compris), fonctions rares (`genCA`) : nommées dans les limites. Si aucune charge n'est rendue, seules les valeurs sont lues |
| **Docker Compose** | Services, dépendances, ports, tests de santé. Un cadre par fichier ; les tâches ponctuelles et les outils de construction restent dans le tableau, hors du schéma | Ne prouve pas la production : aucun point d'attention n'en est tiré. Les fichiers `ci`, `test` et `demo` n'ont pas de schéma s'il en existe d'autres |
| **.NET Aspire** | AppHost lu dans le code (`aspire.py`) : projets, bases nommées et leurs utilisateurs, passerelle YARP, points d'accès externes, plateforme de publication | Instances et sondes « non lues ». Sans plateforme de publication, l'AppHost est traité comme un Compose : un lancement local |

- L'environnement vient du chemin du fichier (`overlays/prod`, `values-staging.yaml`). Les fichiers de test sont ignorés.
- Une valeur de secret n'est jamais conservée : seuls le nom de la charge et celui de la variable sont cités.
- Les lignes `UNKNOWN` ne sont plus écrites dans `dat.md`, `dat.docx` et `dat.html`. Elles deviennent des questions avec destinataire (§ 11.3 du DAT) et restent entières dans `dat-knowledge.json`.

---

### 2.2 Ce que montrent les schémas C4

- **Liens** (`block_links.py`) : adresses du code et de la configuration, clients gRPC typés, liens de l'AppHost, écran servi par son application. Un branchement vu dans le seul Docker Compose est dessiné comme déduit.
- **Un seul graphe** (`system_graph.py`) : l'audit, le DAT, le DAA, le DEX et les spécifications dessinent les mêmes blocs et les mêmes liens. Le DAA n'en garde que les appels entre services ; le DEX remplace la messagerie par ses topics.
- **Contrôle à chaque version** : `python scripts/check_reference_facts.py` analyse trois dépôts publics figés et relit les faits de l'audit des documents, les liens de chaque schéma et chaque citation. La CI le lance sur chaque pull request, et rien n'est publié s'il échoue. Une erreur de fond corrigée s'y ajoute dans `FACTS`.
- **Voisins** (`declared_views.py`) : point d'entrée réseau, fournisseur d'identité et systèmes tiers ne sont dessinés que s'ils sont lus. Une bibliothèque OIDC sans émetteur donne « Fournisseur d'identité, à nommer », à confirmer.
- **Écart entre le code et le déploiement** : un bloc ou une base que la charte Helm ne lance pas par défaut reste dessiné, en pointillés, avec une note qui cite la ligne.

## 3. Commandes CLI (`myarchitec dat`)

```powershell
# 1. Générer un DAT arc42 complet (MD + HTML + JSON)
myarchitec dat generate C:\repos\order-service --out .\audit-output\dat --open

# 2. Comparer deux instantanés dat-knowledge.json dans le temps
myarchitec dat compare .\audit-output\dat-v1\dat-knowledge.json .\audit-output\dat-v2\dat-knowledge.json

# 3. Gérer le registre de mappings Git ↔ fournisseur de déploiement (ex. Octopus)
myarchitec dat mapping list
myarchitec dat mapping upsert --component-id order-service --provider octopus --project-id Projects-42

# 4. Construire ou migrer un dossier vers le graphe de connaissances unifié AKM v2 (myarchitec-graph.json)
myarchitec graph build .\audit-output
myarchitec graph migrate .\audit-output
```

---

## 4. Outils, Resources & Prompts MCP dédiés

| Catégorie | Identifiant | Rôle |
|---|---|---|
| **Outil MCP** | `generate_dat` | Génère `dat-knowledge.json`, `dat.md`, `dat.docx` et `dat.html` (avec notifications de progression et `report_urls` si `--serve-reports` est actif). |
| **Outil MCP** | `compare_dat` | Compare deux fichiers `dat-knowledge.json` (nouveaux composants, écarts résolus, dérives). |
| **Outil MCP** | `manage_dat_mapping` | Gère le registre validé des mappings composant ↔ fournisseur (protégé en `governed-only` dans Argos Supervisor). |
| **Outil MCP** | `review_dat_decision` | Valide ou rejette une ADR proposée (`kind="adr"`) ou acquitte une divergence (`kind="divergence"`), puis régénère `dat.md`, `dat.docx` et `dat.html` (`governed-only` dans Argos Supervisor). |
| **Outil MCP** | `run_pre_audit(..., include_dat=True)` | Enchaîne le pré-audit complet et la génération du DAT en un seul appel MCP. |
| **Resource MCP** | `myarchitec://schemas/dat-knowledge` | JSON Schema officiel de `dat-knowledge.json`. |
| **Resource MCP** | `myarchitec://templates/dat-arc42` | Gabarit Handlebars arc42 utilisé pour le rendu. |
| **Prompt MCP** | `dat-generate` | Workflow guidé de génération et vérification d'un DAT arc42. |
| **Prompt MCP** | `dat-review-divergences` | Workflow guidé d'arbitrage des divergences et ADR proposées. |

Filtrage MCP rapide pour un agent dédié DAT :

```powershell
myarchitec mcp --toolsets dat
```

---

## 5. Graphe unifié AKM v2, ADR bidirectionnels MADR, Portail `dat.html` & Studio (`myarchitec ui`)

- **Graphe `2.1` :** ajoute les entités (`data_entity`), les bases (`data_store`) et leurs liens (`accesses`, `stored_in`, `relates_to`), lus dans le DAA. Un graphe `2.0` reste lisible ; `myarchitec graph migrate <dossier> --schema-version 2.0` en écrit un pour un outil antérieur, sans ces éléments.
- **Graphe canonique AKM v2 (`myarchitec-graph.json`) :** conforme à [`schemas/myarchitec-graph.schema.json`](../schemas/myarchitec-graph.schema.json), il agrège `audit-results.json`, `dat-knowledge.json`, `spec-registry.json` et `evidence-index.json` pour relier chaque composant à ses exigences `STD-*`, règles métier `RG-*`, constats `F-*`, ADR MADR et preuves (`myarchitec graph build|migrate`).
- **Cycle de vie ADR bidirectionnel (MADR) :** chaque `AdrEntry` relie ses `component_id`, `finding_id` et `req_id`, s'exporte en fichiers MADR (`.md`) ainsi que dans la section `decisions` de `workspace.dsl`, et s'orchestre via le skill [`skills/adr-lifecycle/SKILL.md`](../skills/adr-lifecycle/SKILL.md).
- **`dat.html` (100 % offline, budget embarqué `<= 1,5 Mo`) :** consultation autonome des 12 sections arc42, diagrammes C4 SVG (`data-component-id`) avec zoom/pan et **tiroir contextuel au clic sur un composant (`#c4ContextDrawer`)** affichant `STD-*`, `RG-*`, `ADR-*`, preuves et statut `STALE`, filtres par qualification (`OBSERVED`, `DECLARED`, `PROPOSED`, `DIVERGENT`, `STALE`), vue des divergences ouvertes et des ADR à arbitrer.
- **Argos Architect Studio (`myarchitec ui`) :**
  - Onglet **Auto-DAT** intégré pour lancer une génération, inspecter les divergences, gérer les mappings et comparer deux instantanés `dat-knowledge.json`.
  - **Revue humaine par lot (`POST /api/review/batch`)**, inspection du contexte composant AKM v2 (`GET /api/graph/context`) et **tendances multi-audits (`GET /api/history`)**.
  - Palette de commande **`Ctrl+K`** pour naviguer instantanément entre projets, rapports d'audit, spécifications, règles `RG-*`, ADR et DAT.
  - Exposition lecture seule sous `/reports/` lorsque le serveur MCP HTTP tourne avec `--serve-reports`.
