# Guide pédagogique — Parcours d'utilisation Argos Architect en 6 étapes

> Guide d'[Argos Architect](../README.fr.md), de la [suite ARGOS](https://devdownin.github.io/Argos/).

> **Objectif de ce guide :** vous donner un ordre clair, logique et reproductible pour enchaîner la découverte de spécifications, la documentation d'architecture (Auto-DAT arc42), l'audit de conformité, la validation croisée, le contrôle continu sur Pull Request et la cartographie multi-dépôts.

---

## Tout produire en une commande

```powershell
myarchitec analyze ./mon-projet --out ./audit-output --open
```

`analyze` enchaîne les étapes 1 à 4 et écrit l'audit, le DAA, le DAT, le DEX, la synthèse et les questions. Les étapes ci-dessous servent à comprendre, ou à relancer une partie seule.

---

## Pourquoi cet ordre logique ?

En pratique, auditer une application avant d'avoir compris ce qu'elle fait mène souvent à des constats hors contexte ou des malentendus métier. **Argos Architect** suit donc une progression naturelle en **6 étapes** — des **spécifications métier** jusqu'à la **supervision SI** :

```mermaid
flowchart TD
    S0["Code source cible\n(dépôt Git local/distant, dossier sans Git,\nmonorepo ou multi-microservices)"] --> S1

    S1["1. Découvrir & Spécifier\nspec-discover · spec-export · spec-docx\n→ Que fait le système ?"]
    S1 -->|"01/02/03-*.md, spec-registry.json\nOpenAPI, Structurizr, FINOS CALM, TechDocs"| S2

    S2["2. Cartographier & Documenter (Auto-DAT)\ndat generate · dat mapping\n→ Comment est-il architecturé ?"]
    S2 -->|"dat-knowledge.json, dat.md, dat.docx, dat.html\nC4 interactif, ADR MADR"| S3

    S3["3. Auditer conformité, sécurité & dette\npacks recommend · pre-audit · revue humaine\n→ Est-il conforme et maîtrisé ?"]
    S3 -->|"audit-results.json, rapport .docx\naudit-dashboard.html, remediation-issues.md"| S4

    S4["4. Unifier, Valider & Consolider\ngraph build · validate-dossier · dossier · ui\n→ Tout est-il cohérent et présentable ?"]
    S4 -->|"myarchitec-graph.json (AKM v2)\n6 contrôles croisés, dossier full/executive"| S5

    S5["5. Gouverner en continu sur chaque PR\nimpact-pr · diff · get_audit_history\n→ Qu'est-ce qui dérive ? (STALE / ARCH-DIFF)"]
    S5 -->|"Commentaire PR sans LLM\nCourbes de tendance multi-audits"| S6

    S6["6. Piloter le SI & Superviser (ARGOS)\nsystem-landscape · kafka-landscape · supervision-manifest\n→ Comment s'intègre-t-il dans le SI ?"]
```

---

## Les 6 étapes détaillées

### Étape 1 — Découvrir & Spécifier (*« Que fait le système ? »*)

- **Pourquoi commencer ici ?** Avant de juger une architecture, il faut cartographier la topologie du projet (mono-dépôt, monorepo, dossier local sans `.git`, microservices), les acteurs, les cas d'usage (`UC-*`), les règles métier (`RG-*`) et les surfaces exposées (HTTP/REST, MCP, Kafka, jobs, modèles de données).
- **Commandes CLI clés :**
  ```powershell
  # 1. Découvrir la topologie, extraire les surfaces et générer le brouillon traçable
  myarchitec spec-discover ./mon-projet --out ./audit-output/specs --bootstrap-draft --render-docs --export-openapi --export-structurizr

  # 2. Exporter vers les formats d'interopérabilité SI (OpenAPI 3.1, Structurizr, FINOS CALM, Backstage TechDocs)
  myarchitec spec-export ./audit-output/specs --formats openapi,structurizr,calm,techdocs
  ```
- **Outils MCP équivalents (`--toolsets specs`) :** `discover_topology`, `bootstrap_spec_workspace`, `validate_and_render_specs`, `export_spec_artifacts`, `generate_spec_report`.
- **Livrables produits :** `01-project-overview.md`, `02-functional-specifications.md`, `03-technical-specifications.md`, `spec-registry.json` (identifiants stables `fingerprint`), `openapi-inferred.yaml`, `workspace.dsl`, `calm-architecture.json`, `techdocs/`.
- **Bonnes pratiques :** un rendu direct `--bootstrap-draft --render-docs` porte volontairement le bandeau **Brouillon non instruit (`draft`)** — faites-le relire ou instruire par un agent IA (skill `software-specification-discovery`) pour passer au statut `instructed`.
- **Étape optionnelle :** `myarchitec analyze` ne rédige ces documents qu'avec `--with-specs`. Il tient toujours à jour `spec-registry.json`, dont dépendent le graphe, `validate-dossier` et `impact-pr`.
- **Guide détaillé :** [`specification-discovery.md`](./specification-discovery.md).

---

### Étape 2 — Cartographier & Documenter l'architecture (*« Comment est-il architecturé ? »*)

- **Pourquoi à ce stade ?** Une fois les surfaces fonctionnelles et techniques connues, l'**Auto-DAT Engine (arc42)** assemble le Dossier d'Architecture Technique vivant, en séparant strictement ce qui est observé dans le code (`OBSERVED`) de ce qui est déclaré (`DECLARED`), inféré (`INFERRED`) ou divergent (`DIVERGENT`).
- **Commandes CLI clés :**
  ```powershell
  # Générer le DAT arc42 complet (JSON + Markdown + Word + portail HTML C4 interactif)
  myarchitec dat generate ./mon-projet --out ./audit-output/dat --open

  # Optionnel : associer le composant à son projet de déploiement (ex. Octopus Deploy en lecture seule)
  myarchitec dat mapping upsert --component-id order-service --provider octopus --project-id Projects-42
  ```
- **Dossier d'architecture applicative :** `myarchitec daa ./mon-projet --out ./audit-output/daa` produit le DAA (Word, HTML, Markdown, JSON) : composants, modèle de données, versions et fins de support, interfaces, flux, métriques. Voir [`architecture-applicative.md`](./architecture-applicative.md).
- **Dossier d'exploitation :** `myarchitec dex ./mon-projet --out ./audit-output/dex` produit le DEX (HTML, Word, Markdown, JSON). Complétez ensuite `myarchitec.dex.yml` : voir [`dossier-exploitation.md`](./dossier-exploitation.md).
- **Outils MCP équivalents (`--toolsets dat`) :** `generate_dat`, `generate_dex`, `manage_dat_mapping`, `review_dat_decision`, `get_architecture_choices`, `decide_architecture_choice`, `compare_dat`.
- **Livrables produits :** `dat-knowledge.json`, `dat.md` (12 sections arc42), `dat.docx` (même contenu, diagrammes en images), `dat.html` (offline avec diagrammes C4 SVG zoom/pan et tiroir contextuel au clic sur un composant).
- **Guide détaillé :** [`dat-engine.md`](./dat-engine.md).

---

### Étape 3 — Auditer la conformité, la sécurité & la dette (*« Est-il conforme et maîtrisé ? »*)

- **Pourquoi après les specs et le DAT ?** Vous disposez désormais du contexte fonctionnel et technique pour évaluer objectivement le code face au référentiel modulaire (**10 packs YAML, jusqu'à 60 exigences** dont `banking-dora` et `healthcare-hds`), calculer le score de maturité et établir la porte **Go/No-Go CAT**.
- **Commandes CLI clés :**
  ```powershell
  # 1. Identifier les packs YAML recommandés pour votre stack
  myarchitec packs recommend ./mon-projet

  # 2. Exécuter le pré-audit déterministe (Word + HTML offline + Markdown + fiche human-review.yml)
  myarchitec pre-audit ./mon-projet --packs auto --out ./audit-output --fail-on-cycles --fail-on-secrets

  # 3. Exporter le plan de remédiation P0–P3 vers GitHub Issues ou Jira
  myarchitec export-issues ./audit-output/audit-results.json --format github-md --out ./audit-output/remediation-issues.md
  ```
- **Risques et plan préremplis :** chaque constat automatique porte l'impact, la correction et un exemple de sa règle. L'outil en tire un risque par thème et une action par règle, avec une charge indicative (`origin: deterministic`). Un constat contesté ou sous dérogation en sort ; vos propres risques et actions remplacent les propositions et sont repris à l'analyse suivante.
- **Outils MCP équivalents (`--toolsets audit`) :** `run_pre_audit`, `bootstrap_audit`, `load_requirements`, `get_review_queue`, `export_review_sheet`, `apply_human_review`, `apply_batch_review`, `validate_audit_results`, `generate_audit_report`.
- **Livrables produits :** `audit-results.json` (v1.2), `audit-architecture-<projet>-<date>.docx`, `audit-dashboard.html`, `architecture-overview.md`, `human-review.yml`, `remediation-issues.md`.
- **Astuce :** si vous avez déjà produit les spécifications à l'étape 1, reliez-les à l'audit dans le Word de spécifications via `myarchitec spec-docx ./audit-output/specs --audit-results ./audit-output/audit-results.json`.
- **Guide détaillé :** [`audit.md`](./audit.md).

---

### Étape 4 — Unifier, Valider & Consolider le dossier complet (*« Tout est-il cohérent et présentable ? »*)

- **Pourquoi cette étape pivot ?** Elle assemble **Spécifications + DAT + Audit** dans le graphe canonique **AKM v2** (`myarchitec-graph.json`), exécute les **6 contrôles bloquants de validation croisée** (OpenAPI ↔ code, C4 ↔ code, preuves `fichier:lignes`, alignement Word/HTML/JSON et commits/empreintes, reproductibilité diff, mêmes faits dans l'audit, le DAA, le DAT et le DEX), puis génère le dossier unifié prêt à partager.
- **Commandes CLI clés :**
  ```powershell
  # 1. Construire le graphe canonique unifié AKM v2
  myarchitec graph build ./audit-output

  # 2. Exécuter les 6 contrôles de cohérence croisée inter-livrables
  myarchitec validate-dossier ./audit-output --source ./mon-projet

  # 3. Consolider le dossier complet (équipes techniques) et la synthèse exécutive (CODIR/CAT)
  myarchitec dossier ./audit-output --audience full --open
  myarchitec dossier ./audit-output --audience executive

  # 4. Explorer le tout dans le portail Web local Argos Architect Studio (Ctrl+K, tiroir C4, revue par lot)
  # Adresse : http://127.0.0.1:8096, ou --port pour en changer (8095 est le dépôt de manifestes d'ARGOS)
  myarchitec ui --reports-dir ./audit-output --open
  ```
- **Outils MCP équivalents (`--toolsets audit,specs,dat`) :** `build_architecture_graph`, `validate_dossier_consistency`, `build_project_dossier`, `get_component_context`.
- **À lire d'abord :** `synthese.html` (lisible sur téléphone) ou `synthese.docx` (une page) : cinq problèmes, leur preuve, le correctif et ce qui n'a pas été examiné, `quoi-de-neuf.docx` (ce qui a changé depuis le dossier précédent) et `questions.docx`. Répondez dans le Studio, onglet « Questions et réponses », ou dans `myarchitec.answers.yml` : voir [`reglages-et-reponses.md`](./reglages-et-reponses.md).
- **Livrables produits :** `myarchitec-graph.json`, `dossier-index.md`, `audit-executive-<projet>-<date>.docx`, `audit-dashboard.html` à onglets unifiés (Audit + Spécifications + DAT).

---

### Étape 5 — Gouverner en continu sur chaque Pull Request (*« Qu'est-ce qui dérive ? »*)

- **Pourquoi ensuite ?** Votre dossier consolidé devient la **baseline**. À chaque Pull Request, **sans aucun LLM**, Argos Architect calcule quels composants, règles métier `RG-*`, exigences `STD-*` et sections arc42 sont potentiellement devenus **`STALE`** (obsolètes) et suit l'évolution de la maturité dans le temps.
- **Commandes CLI clés :**
  ```powershell
  # Impact architectural & documentaire déterministe sur une PR (sans LLM)
  myarchitec impact-pr ./mon-projet --baseline ./audit-output --base main --head HEAD --out ./pr-impact

  # Diff d'architecture complet entre deux dossiers d'analyse ou directement deux dépôts sources (avec schéma Mermaid diff)
  myarchitec diff ./audit-v1 ./audit-v2 --output ./arch-diff
  myarchitec diff ./repo-main ./repo-feature --from-source --output ./arch-diff

  # Comparer deux instantanés DAT dans le temps
  myarchitec dat compare ./audit-v1/dat/dat-knowledge.json ./audit-v2/dat/dat-knowledge.json
  ```
- **Outils MCP équivalents :** `get_documentation_impact`, `commit_impact`, `diff_architecture_runs`, `compare_audits`, `get_audit_history`, `compare_dat`.
- **Automatisation CI :** workflow réutilisable [`.github/workflows/architecture-pr-impact.yml`](../.github/workflows/architecture-pr-impact.yml).

---

### Étape 6 — Piloter le portefeuille SI & Superviser (*« Comment s'intègre-t-il dans le SI ? »*)

- **Pourquoi en dernier ?** Une fois les applications maîtrisées individuellement, vous prenez de la hauteur sur l'ensemble du portefeuille : flux Kafka inter-dépôts, appels HTTP/REST, bases de données partagées (`SL-SHARED-DB`), dépendances Backstage non déclarées (`SL-UNDECLARED-DEP`) et contrat de supervision signé **ARGOS**.
- **S'y retrouver dans de nombreux projets :** les onglets **Projets** et **Portefeuille SI** du Studio, comme `index.html`, proposent « Organiser par » :

  | Vue | Ce qu'elle montre |
  |---|---|
  | Répertoires | L'arborescence du dossier analysé, avec un bilan par dossier |
  | Langage principal | Le langage qui a le plus de fichiers de code (configuration et documentation exclues) |
  | Socle technique | Spring Boot, ASP.NET Core, Angular, React… : le plus structurant, si l'outil le reconnaît |
  | Application | Les dépôts qui échangent entre eux, selon le dossier d'application |
  | Verdict | NO-GO d'abord, puis non statuable, sous réserve, GO |

  Une vue sans donnée n'est pas proposée. Au-delà de 12 projets, la vue par répertoires s'ouvre d'office ; au-delà de 60, les groupes s'ouvrent repliés. Le choix est gardé d'une visite à l'autre.
- **Commandes CLI clés :**
  ```powershell
  # Tout en une fois : audit, DAA, DAT et DEX de chaque projet (à la racine ou en sous-dossier), plus les vues transverses.
  # Page d'accueil : index.html. `--profile portfolio` force ce mode si le dossier n'est pas reconnu.
  myarchitec analyze ./depots --out ./audit-output/_portfolio --open

  # Cartographie multi-dépôts généralisée (Kafka + HTTP/REST + BDD partagées + Backstage), en Word et en HTML
  myarchitec system-landscape ./depots --out ./audit-output/_transverse/system-landscape

  # Vue transverse Kafka multi-dépôts (graphe SVG interactif, trace bout-en-bout, orphelins, DOT & fusion cluster optionnelle)
  myarchitec kafka-landscape ./depots --out ./audit-output/_transverse/kafka-landscape --format md,html,docx,json,dot --trace orders.created --cluster-snapshot ./cluster-snapshot.json

  # Flux Kafka d'un dépôt avec nœuds CONSUMER_GROUP explicites, traçage précis par méthode et export DOT
  myarchitec kafka-flow ./mon-projet --out ./audit-output --group groups --trace orders.created --hide-internal --dot

  # Proposer, sans seuil, les exigences de supervision à trier par l'équipe (brouillon commenté)
  myarchitec supervision-candidates ./mon-projet --out ./candidates

  # Exporter puis publier les manifestes de supervision ARGOS (empreinte JCS RFC 8785)
  myarchitec supervision-manifest ./mon-projet --out ./manifests-out
  ```
  *(Astuce dossiers sans `.git` : `kafka-landscape` et `system-landscape` découvrent automatiquement les projets imbriqués par manifeste build / `.sln` ; un dossier sans `.git` est retenu même à côté de dépôts Git. Utilisez `--no-discover` pour forcer une liste explicite.)*
- **Livrables produits :** `system-landscape.{html,docx,md,json,mmd}` (incluant l'ontologie polyglotte Java / .NET / Python et `domain_synonyms.yml`) et `kafka-landscape.{html,docx,md,json}`. Le graphe producteurs / consommateurs figure dans le HTML et dans le Word.
- **Outils MCP équivalents (`--toolsets kafka,argos`) :** `system_landscape`, `kafka_landscape`, `align_polyglot_concepts`, `get_ontology_arbitration_brief`, `record_ontology_arbitrations`, `propose_nfr_candidates`, `extract_nfr_specs`, `export_supervision_manifest`.
- **Guide détaillé :** [`supervision-manifest.md`](./supervision-manifest.md).

---

## Par où commencer selon votre besoin ?

| Votre situation | Point d'entrée recommandé | Étapes à enchaîner |
|---|---|---|
| **Je reprends une application existante sans documentation** | Étape 1 (`spec-discover`) | **1 → 2 → 4** (Spécifications → Auto-DAT → Graphe AKM v2 & Studio `ui`) |
| **Je prépare un comité d'architecture (CAT) ou un CODIR** | Étape 1 puis 3 (`pre-audit`) | **1 → 2 → 3 → 4** (`dossier --audience executive` + revue `human-review.yml`) |
| **Je veux un garde-fou automatique sur chaque PR en CI (sans LLM)** | Étape 3 puis 5 | **3 → 4 → 5** (`pre-audit` baseline + workflow `architecture-pr-impact.yml`) |
| **Je cartographie un portefeuille de plusieurs dépôts / dossiers sans Git** | Étape 6 (`system-landscape`) | **6** (vue transverse SI & Kafka) puis **1 → 4** sur les services critiques |
| **J'analyse un simple dossier local sans `.git`** | Étape 1 (identique !) | **1 → 4** (empreinte SHA-256 automatique ; seule l'étape 5 `impact-pr` requiert Git) |

---

## Glossaire pédagogique des statuts et qualifications

### Qualifications factuelles (Auto-DAT, `spec-registry.json` & AKM v2)
- **`OBSERVED`** : lu directement dans le code source, les manifests ou la configuration (toujours cité `fichier:lignes`).
- **`INFERRED`** : déduit de façon déterministe à partir d'indices techniques (ex. route HTTP ou broker détecté) — à confirmer métier si nécessaire.
- **`DECLARED`** : issu d'une déclaration explicite de l'équipe (`catalog-info.yaml`, `argos-supervision.yaml`, ADR validée, mapping validé).
- **`PROPOSED`** : proposition candidate (ex. ADR proposée, ENF candidate) soumise à arbitrage humain.
- **`DIVERGENT`** : écart détecté entre deux sources (ex. documentation déclarative ↔ code réel ou Git ↔ déploiement Octopus).
- **`STALE`** : élément documentaire (`RG-*`, `STD-*`, ADR, section arc42) potentiellement obsolète suite à une modification de code détectée par `impact-pr`.

### Statuts de conformité (Audit)
- **`compliant` (Conforme)** : des preuves vérifiées démontrent le respect de l'exigence.
- **`partially_compliant` (Partiellement conforme)** : respect partiel avec constat(s) lié(s). Posé par l'outil et pas encore relu, il s'affiche « Indice à vérifier ».
- **`non_compliant` (Non conforme)** : écart avéré prouvé par au moins un constat vérifié.
- **`not_verifiable` (Non vérifiable)** : information absente ou outil non exécuté — **l'absence de preuve n'est jamais assimilée à une conformité**.
- **`not_applicable` (Non applicable)** : hors périmètre, avec justification écrite obligatoire.

### Maturité des spécifications
- **`draft` (Brouillon non instruit)** : généré automatiquement depuis le code (`--bootstrap-draft`), contient encore des marqueurs à enrichir métier.
- **`instructed` (Instruit)** : relu/enrichi avec zéro marqueur de brouillon hors section *Zones d'ombre & hypothèses*.
