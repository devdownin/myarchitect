# Cohérence entre dépôts

> Guide d'[Argos Architect](../README.fr.md), de la [suite ARGOS](https://devdownin.github.io/Argos/).

Quand une application est faite de plusieurs dépôts, son dossier (`applications/<nom>/application.html` et `.docx`) contient un chapitre **« Ce qui tient ensemble, ce qui diverge »**. `index.html` en donne une ligne par application, et `application.json` le détail dans la clé `coherence`.

## Ce qui est mesuré

| Axe | Mesure | Écart |
|---|---|---|
| Socle technique | Versions des composants principaux (Java, Spring Boot, .NET, Node.js, bases, brokers…) lues dans chaque dépôt | Une autre branche que la référence. Deux correctifs d'une même branche (3.5.1 et 3.5.4) sont alignés |
| Frontières et données | Composants seuls à utiliser leurs données | Base partagée, clé étrangère vers la table d'un autre composant |
| Frontières et données | Appels HTTP et gRPC sans boucle | Composants qui s'appellent en rond |
| Contrats d'échange | Appels HTTP, gRPC et messages qui suivent le même contrat des deux côtés | Chemin, verbe, champ ou type que l'autre dépôt n'attend plus |

Les pratiques transverses, la structure du code et les décisions ne sont pas encore comparés ; le dossier le dit.

## Par rapport à quoi

1. **La cible déclarée**, si `myarchitec.coherence.yml` existe dans le dossier source ou dans la sortie.
2. **Sinon la majorité** : la branche de plus de la moitié des composants, à partir de trois composants comparés.
3. **Sinon aucune référence** : les versions sont montrées, sans taux ni écart.

La majorité n'est pas un objectif. Si sa version n'est plus maintenue, le dossier le dit et ne conseille pas d'y revenir. Une version non lue n'est pas un écart. Il n'y a pas de note globale, et ces mesures ne changent ni le score d'audit ni le verdict CAT. Seuls les écarts de contrat entrent dans l'audit des dépôts concernés, voir plus bas.

## Déclarer la cible et accepter un écart

```yaml
reference:
  java: "21"
  spring-boot: "3.5"
accepted:
  - subject: spring-boot
    repositories: [shop-legacy]
    reason: Remplacé par shop-orders au premier semestre
    review: 2027-06-30
```

- Mettre les versions entre guillemets : sans eux, YAML lit `3.10` comme `3.1`.
- `subject` est un produit suivi, `data` (données partagées), `calls` (appels en boucle) ou `contracts` (contrats d'échange).
- Sans `repositories`, l'écart est accepté pour tous les dépôts. Avec, citer tous les dépôts de l'écart : les deux côtés d'un contrat.
- Une fois la date `review` passée, l'écart revient dans la liste à examiner, avec son motif.

Le fichier vaut pour toutes les applications du dossier.

## Les contrats d'échange

Un écart n'est donné que si **les deux côtés ont été lus**. Sinon l'échange est compté comme non comparé, avec sa raison.

| Gravité | Exemples |
|---|---|
| Élevée | Chemin que l'autre dépôt n'expose pas, verbe refusé, champ obligatoire jamais envoyé, types incompatibles, numéro de champ protobuf changé |
| Moyenne | Champ attendu, non obligatoire, que l'autre côté n'envoie pas |
| Sans effet attendu | Champ envoyé mais non lu, par exemple. Reste dans `application.json`, sans écart |

- **HTTP, côté appelant** : RestTemplate, WebClient, RestClient, Feign, `@HttpExchange`, client Micronaut ; HttpClient, Refit, RestEase ; requests et httpx. Le chemin suit les routes des passerelles.
- **Messages** : type émis et type lu sur le même topic Kafka ou le même message de bus .NET. Les schémas Avro et les fichiers `.proto` sont comparés entre eux.
- **Nom d'un champ** : celui du JSON (`@JsonProperty`, `[JsonPropertyName]`, alias pydantic), pas celui du code.
- **Non lus** : appels écrits en TypeScript ou en Kotlin, API exposées avec Micronaut, types des messages RabbitMQ, chemins réécrits par certaines passerelles, champs dont le type est construit à l'exécution.

La comparaison porte sur les versions présentes dans le dossier, pas sur celles déployées.

### Dans l'audit de chaque dépôt

Avec `myarchitec analyze` sur le dossier qui réunit les dépôts, l'audit de chacun reprend ses écarts de contrat, preuves prises dans son propre code : STD-007 pour un appel HTTP ou gRPC (`CONTRACT-HTTP`), STD-015 pour un message (`CONTRACT-MESSAGE`). Un chemin ou un verbe faux n'est signalé que chez l'appelant ; un champ ou un type, des deux côtés. Ces constats sont à confirmer en revue et suivent les règles de score habituelles. Un écart accepté n'y figure pas. L'audit lancé sur un dépôt seul ne compare rien.

## D'où viennent les échanges

La vue système et le dossier d'application lisent les liens de la même façon :

- Les fichiers de test sont ignorés.
- Une adresse assemblée (`"http://" + hôte`) est reconnue quand le même fichier écrit le nom exact d'un autre service ; le lien porte la mention « adresse assemblée dans le code ».
- RabbitMQ : le lien va de celui qui publie à celui qui lit la file, directement ou par un échange et ses liaisons. Un nom de file qui n'est ni une chaîne, ni une constante, ni une propriété du dépôt est ignoré.
- Deux bases du même nom ne sont partagées que sur le même serveur. Si un serveur n'est pas écrit, ou s'il vaut `localhost`, le partage est signalé « à vérifier ».
- **Adresse locale** : `http://localhost:5052` est reliée au seul dépôt qui écoute sur ce port (`launchSettings.json`, `UseUrls`, `server.port`…). Les ports 80, 443 et 8080 ne désignent personne.
- **Passerelles** : les routes Ocelot et YARP écrites en JSON et les routes Spring Cloud Gateway donnent le chemin relayé. Les routes YARP écrites en C# (`RouteConfig` et `ClusterConfig` chargés en mémoire, `MapForwarder`) le donnent aussi, que l'adresse soit dans le code ou dans `appsettings*.json`. Si l'adresse est calculée, le dossier cite la route dans « Ce qui reste à vérifier ». Les routes ajoutées par `AddYarp` dans un projet Aspire ne sont pas lues.
- **gRPC** : le lien va du client généré (`X.XClient`, `XGrpc.newBlockingStub`) au serveur qui en dérive (`X.XBase`, `XGrpc.XImplBase`), en C#, Java, Kotlin, Python et Go. Deux serveurs du même service ne donnent aucun lien.
- **Bus .NET** (MassTransit, NServiceBus, Rebus, EasyNetQ, RawRabbit) : le lien va de `Publish` ou `Send` à `IConsumer<T>`, `IHandleMessages<T>` ou `Subscribe<T>`, par le nom du type. Si le type est seulement construit chez l'émetteur, le dossier le dit. Les messages MediatR ne sortent pas du processus et sont ignorés.
- **Jetons** : une adresse sous `Authority`, `issuer` ou `jwk` est une vérification de jetons, pas un appel à chaque requête. Une origine CORS ou une redirection n'est pas un lien.
- Une messagerie configurée dont aucun message n'a pu être relié est signalée dans « Ce qui reste à vérifier ».

## Ontologie polyglotte & concepts métier partagés (Java / C# / Python)

En complément des liens techniques, `system_landscape` et l'outil MCP lecture seule `align_polyglot_concepts` construisent une **ontologie métier transverse 100 % déterministe et offline** (sans embeddings neuraux) :

1. **Filtrage boilerplate framework (`domain_filter.py`)** : écarte les classes purement techniques (`@Configuration`, `IEntityTypeConfiguration`, `DbContext`, `*Options`, `*Extensions`, `*Mapper`, `GlobalUsings`, `Migrations/*`).
2. **Normalisation des radicaux** : retire les suffixes techniques polyglottes (`Entity`, `Dto`, `Model`, `Record`, `Event`, `Request`, `Response`, `Impl`, …) et applique un dictionnaire optionnel de synonymes YAML (`synonyms_path`).
3. **Score composite explicable + Union-Find** : combine la **forme des champs** extraite par `tree-sitter` (`0.40`, ≥ 2 champs métier communs requis), le **recouvrement lexical** (`0.35`) et la **preuve de canal partagé** Kafka / bus `.NET` / table partagée (`0.25`). Les clusters `>= 0.72` sont qualifiés `INFERRED` ; la bande grise `0.48..0.72` est exposée dans `ambiguous_candidates` pour arbitrage humain ou LLM.
4. **Dérives de type (`SL-CONCEPT-DRIFT`) & relations induites** : toute incompatibilité de type scalaire sur un champ commun d'un concept partagé (`integer` vs `string`, etc.) génère un constat `SL-CONCEPT-DRIFT` avec les deux preuves `fichier:lignes`, et les canaux prouvés induisent des relations sémantiques (`publishes_concept`, `consumes_concept`, `persists_concept`, `triggers`).
5. **Revue humaine dans Studio, apprentissage de synonymes & arbitrage IA (ONTO-3 / ONTO-4)** : dans l'onglet **Portefeuille SI** de MyArchitec Studio (`POST /api/portfolio/ontology/decision`), chaque concept aligné peut être **Validé** (`VALIDATED`), **Contesté** (`CONFLICT`) ou **Réinitialisé** (`INFERRED`), et chaque paire de la bande grise (`ambiguous_candidates`, identifiée par `AMB-NNN`) peut être **Fusionnée + Synonyme** en 1 clic — enregistrant automatiquement la règle dans `domain_synonyms.yml` (rechargée automatiquement aux runs suivants par `system_landscape` et `generate_application_dossiers`). Les outils MCP `get_ontology_arbitration_brief` (lecture seule) et `record_ontology_arbitrations` permettent à un agent/challenger de proposer un verdict (`SAME_CONCEPT` / `SUBTYPE` / `DISTINCT_CONCEPT`) au statut `proposed` sans jamais auto-valider sans revue humaine. L'ontologie est également injectée dans le *Dossier d'Application* (`application.md`/`application.json`) et synthétisée en document `ONTOLOGY` (`domain-ontology.md`) lors de l'export Argos RAG (`export_rag_corpus`). Côté graphe unifié `myarchitec-graph.json`, `repair_graph_consistency()` élimine les auto-boucles, dédoublonne les arêtes, élague les `DEPENDS_ON` génériques redondants, rompt les cycles taxonomiques `CONTAINS` et signale les entités partageant le même radical normalisé.

## Diff d'architecture entre deux analyses (`ARCH-DIFF`)

`myarchitec diff <baseline_dir> <current_dir> [--from-source] [--output <dir>] [--json]`, l'outil MCP lecture seule `diff_architecture_runs` et le Studio (`POST /api/arch-diff` + panneau enrichi `/api/compare`) comparent deux dossiers d'analyse complets sur tous les artefacts disponibles (si les chemins fournis sont directement des dépôts sources ou des dossiers enveloppes à sous-dossier unique, `myarchitec diff` les analyse automatiquement en lecture seule avant de calculer le diff) :
- **Audit** (`audit-results.json`) : delta de score de maturité, verdict CAT avant/après, exigences améliorées/régressées, constats nouveaux/résolus.
- **Graphe unifié AKM v2** (`myarchitec-graph.json`) : nœuds ajoutés/supprimés/modifiés et liens ajoutés/supprimés.
- **Surfaces DAA** (`daa/daa-knowledge.json`) : routes HTTP/gRPC, topics/messages, jobs, datastores et tables SQL.
- **Paysage & Ontologie** (`system-landscape.json`) : flux inter-dépôts, concepts canoniques et dérives `SL-CONCEPT-DRIFT`.
- **Diff visuel Mermaid** : schéma `flowchart LR` coloré (vert = ajouté, rouge = supprimé, orange = modifié/dérive), exportable en `arch-diff.{json,md,mmd,html}` et injectable dans les avis de PR (`pr_review.py`).
