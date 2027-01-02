# Guide de référence — `Software Specification Discovery`

> Guide d'[Argos Architect](../README.fr.md), de la [suite ARGOS](https://devdownin.github.io/Argos/).

**Version :** 2.0  
**Date :** 2026-12-19  
**Skill maître :** [`skills/software-specification-discovery/SKILL.md`](../skills/software-specification-discovery/SKILL.md)  
**Schémas QA associés :** [`schemas/spec-traceability.schema.json`](../schemas/spec-traceability.schema.json) · [`schemas/spec-registry.schema.json`](../schemas/spec-registry.schema.json) · [`schemas/myarchitec-graph.schema.json`](../schemas/myarchitec-graph.schema.json)

Ce guide décrit le fonctionnement complet de **Software Specification Discovery** : la découverte et la génération standardisée des spécifications projet, fonctionnelles et techniques (`01-project-overview.md`, `02-functional-specifications.md`, `03-technical-specifications.md`, `spec-registry.json`, dossier Word `.docx`, portail HTML offline, exports OpenAPI 3.1 / Structurizr DSL / FINOS CALM / MADR ADR / Backstage TechDocs et index `spec-traceability.json`) à partir du code source réel en lecture seule.

> **Étape 1 / 6 du parcours recommandé** ([`parcours-utilisation.md`](./parcours-utilisation.md)) — *Comprendre avant d'auditer.*  
> **En 30 secondes :** lancez `myarchitec spec-discover ./mon-projet --out ./audit-output/specs --bootstrap-draft --render-docs --export-openapi --export-structurizr`, puis `myarchitec spec-export ./audit-output/specs --formats openapi,structurizr,calm,techdocs`.  
> **Étape suivante :** documenter l'architecture vivante dans l'**Auto-DAT arc42** ([`dat-engine.md`](./dat-engine.md)).

---

## 1. Les 5 topologies d'entrée supportées

`discover_topology` (et `myarchitec spec-discover`) détecte automatiquement et analyse indifféremment :

1. **`single_repo_remote`** : URL GitHub/GitLab distante (`https://`, `ssh://`, `git@...`) résolue dans un clone shallow temporaire isolé (`IsolatedWorkspace`).
2. **`single_repo_local`** : dépôt Git cloné localement.
3. **`plain_directory`** : simple répertoire contenant du code sans `.git` (identifié par empreinte `directory_sha256`). Un dossier placé dans un autre clone sans y être suivi par Git (ignoré, exclu par `.git/info/exclude`, jamais ajouté) est lui aussi un `plain_directory` : il est analysé seul, et non comme le clone qui le contient.
4. **`monorepo`** : dépôt ou dossier hébergeant plusieurs applications/modules (`pom.xml` multi-modules, `*.sln` multi-`.csproj`, `package.json` workspaces, `apps/*`, `services/*`, `src/main/webapp/`, `catalog-info.yaml` à toute profondeur). Sans manifeste racine, chaque enfant direct qui porte un manifeste (`backend/pom.xml`, `frontend/package.json`, `Dockerfile`, `.sln`/`.csproj`…) est une application ; `tests/`, `test/`, `e2e/` et `integration-tests/` prennent le rôle `test`, `docs/`, `examples/` et `samples/` sont ignorés.
5. **`multi_microservices`** : répertoire parent contenant plusieurs dépôts Git/services indépendants **ou** manifeste `spec-workspace.yml`/`.yaml`/`.json`. Les dépôts peuvent être rangés sous des dossiers de regroupement sans manifeste (`domaine/équipe/dépôt`), traversés jusqu'à 4 niveaux ; un `.git`, un manifeste racine ou un `Dockerfile` marque un dépôt, et deux dépôts du même nom prennent leur chemin relatif comme nom :

```yaml
name: ecommerce-platform
services:
  - name: orders
    source: https://github.com/org/orders-service.git
    ref: main
  - name: billing
    source: ../billing-service
```

Les preuves citées dans les livrables de type `multi_microservices` portent automatiquement le préfixe `<service>/chemin/relatif:debut-fin`.

Les sources sont décodées en `utf-8-sig` : un fichier écrit avec un BOM UTF-8 (cas par défaut de Visual Studio pour `.cs` et `appsettings.json`) est lu comme les autres.

---

## 2. Pipeline complet en 5 phases

| Phase | Outils MCP / CLI | Livrables produits |
|---|---|---|
| **1. Topologie & cadrage** | `discover_topology` (`myarchitec spec-discover`) | `work/topology.json`, liste `applications`, signaux inter-services, `recommended_skills`, `sampling_recommended` |
| **2. Collecte & brouillon** | `bootstrap_spec_workspace` (`--bootstrap-draft`) ou `extract_spec_surfaces` | `work/spec-surfaces.json`, `work/spec-data.draft.json` pré-rempli avec citations `path:lignes` réelles |
| **3. Analyse spécialisée** | Collection de 6 skills [`spec-*`](../skills/spec-functional-analyst/SKILL.md) + lecture directe du code | Qualification `fact` / `deduction` / `hypothesis`, `FEAT-*`, `UC-*`, `RG-*`, interfaces et ENF |
| **4. Validation QA, Registre & Word/HTML** | `validate_and_render_specs(..., verify_references=True, generate_docx=True)` / `myarchitec spec-docx` | `01-project-overview.md`, `02-functional-specifications.md`, `03-technical-specifications.md`, `spec-registry.json` (`fingerprint`, provenance `OBSERVED`/`INFERRED`/`DECLARED`/`STALE`, scénarios `Given/When/Then`, tables de décision), `specifications-<slug>-<date>.docx`, `figures/*.png`, `specs-dashboard.html`, `spec-traceability.json` |
| **5. Exports SI, Validation croisée & Dossier unifié** | `export_spec_artifacts` (`myarchitec spec-export`), `validate_dossier_consistency` (`myarchitec validate-dossier`), `build_project_dossier` (`myarchitec dossier`) | `openapi-inferred.yaml`, `workspace.dsl`, `calm-architecture.json` (FINOS CALM), ADR MADR, `techdocs/` (Backstage TechDocs `mkdocs.yml`), `myarchitec-graph.json` (AKM v2), `audit-dashboard.html` à onglets, `dossier-index.md` |


> **Traçable ≠ instruit.** `valid == true` garantit sections, citations vérifiées et absence de secret. `spec-traceability.json` porte aussi `completeness_status` : `draft` tant que des marqueurs « à compléter / à détailler / à préciser / à vérifier » subsistent hors de la section *Zones d'ombre & hypothèses* (détail par document dans `draft_markers`, avertissement « Brouillon non instruit »), `instructed` sinon. Un rendu direct `spec-discover --bootstrap-draft --render-docs` est toujours `draft`. Le document lui-même le dit : un bandeau « **Brouillon non instruit** » est posé sous son titre, et retiré au rendu qui le trouve instruit. `require_instructed=True` fait d'un brouillon une erreur.

> **Ce que le brouillon couvre.** Chaque déclencheur devient un cas d'usage candidat : route HTTP (Spring, ASP.NET Core, Web API 2 avec `[RoutePrefix]`, minimal API et ses `MapGroup`, FastAPI et ses `APIRouter`), méthode gRPC, outil MCP, opération WCF (`[OperationContract]` d'un `[ServiceContract]`), consommateur Kafka (`@KafkaListener`, `subscribe`, Spring Cloud Stream), événement d'un bus .NET (MassTransit, NServiceBus, Rebus, `IIntegrationEventHandler`) et tâche planifiée ou de fond (`@Scheduled`, Quartz Java et .NET, `IHostedService`). `@Async` n'en est pas un. Les cas d'usage sont choisis par importance métier (30 au plus, 20 domaines, 25 règles) : ce qui crée ou change une donnée ou publie un événement, puis les messages reçus et les traitements, puis les lectures ; connexion, consentement, diagnostic et accueil ferment la liste. Chaque cas retenu fait reculer les autres du même domaine, et deux versions d'une même route n'en font qu'un, et un préfixe commun à 80 % des routes (`/api/agent/…`) n'est pas pris pour un domaine. Les outils MCP sont groupés par classe ; le contrôleur d'exemple `WeatherForecast` est écarté et signalé dans les hypothèses. Le document 02 affiche une table « Couverture du brouillon » (trouvés / retenus par famille, domaines, règles, extraction plafonnée), reprise dans `coverage` de `spec-data.draft.json` et de `spec-traceability.json` ; toute coupe donne l'avertissement « Couverture partielle du brouillon ».

> **Ce que le code dit d'un cas d'usage.** Le titre vient de `@Operation(summary)`, de la description d'un `@McpTool` ou du `/// <summary>` C# (pas de la Javadoc, dont la première phrase décrit souvent un cas limite), coupé à la première phrase. À défaut, c'est une action tirée du nom de la méthode ou du verbe HTTP : « Lancer « audit » (POST /api/audit/start) ». Les préconditions viennent des droits lus : `@PreAuthorize`, `@Secured`, `@RolesAllowed`, `[Authorize(Roles/Policy)]`, `[AllowAnonymous]`, au niveau de la méthode ou de la classe, et à défaut la première règle `requestMatchers(…).hasRole/permitAll()` de la chaîne de filtres qui couvre la route. Les erreurs viennent de `@ApiResponse`, `@ResponseStatus`, `ResponseStatusException`, `[ProducesResponseType]`, `NotFound()`/`BadRequest()`/`StatusCode()`, `[FaultContract]` et des `throw new …Exception`. Le flux nominal suit le graphe d'appels de `commit_impact` sur deux niveaux, chaque appel cité `fichier:ligne` (pour une opération WCF, depuis son implémentation). La matrice des droits liste les rôles et les chemins ouverts, et signale « Non déterminé » les points d'entrée sans règle lue.

> **Règles métier.** Les `RG-*` viennent, à tour de rôle : des énumérations d'états avec leurs valeurs (Java et C#), des contraintes de validation (`@Min`, `@Max`, `@Size`, `@Pattern`…, `[Range]`, `[StringLength]`, `[RegularExpression]`…, chaînes FluentValidation `RuleFor(...)`), des seuils nommés (`MAX_…`, `MaxRelances`, lus hors commentaires et seulement s'ils sont chiffrés), des seuils métier de la configuration repris de `propose_nfr_candidates` et des composants de règles (`*Validator`, `*Policy`, `AbstractValidator<T>`, niveau `hypothesis`). Les réglages du mécanisme (délais, reprises, tailles, chemins, paramètres de modèle) sortent des règles : ils sont listés dans « Réglages techniques relevés » du document 03, à côté des ENF candidates de configuration. Une énumération d'états dont le code affecte les valeurs a son diagramme `stateDiagram-v2` : une transition `A --> B` n'est tracée que si une méthode compare l'état à `A` avant de l'affecter à `B` (l'état initial vient d'un constructeur ou d'une méthode de création). Les méthodes de correspondance (plusieurs valeurs affectées, plus de deux comparées) sont écartées, et les valeurs jamais vues affectées sont signalées.

> **Ce que `valid` refuse sur le contenu.** Un identifiant `FEAT`/`UC`/`RG`/`NFR` défini deux fois ; un `FEAT`, `UC` ou `RG` sans citation `fichier:ligne`, ou cité par la seule documentation (`.md`, `.txt`, `.rst`, `.adoc`) ; un document fonctionnel sans aucun `FEAT` ni `UC`. Une table vide reste vide (« *Aucune fonctionnalité extraite.* ») : aucune ligne fictive n'est insérée. Toute citation backtickée est vérifiée, quelle que soit l'extension (`Web.config`, `.cshtml`, `.svc`…) et même avec un espace dans le chemin ; un dossier de dépôts rangés par domaine est retrouvé par la même découverte que l'extraction. Sans indication, la confiance vaut `non évaluée` et le niveau `hypothesis`. Une preuve vérifiée ne démontre pas que l'affirmation est vraie : la relecture métier reste nécessaire.

---

## 3. Collection des 6 skills spécialisés

- [`skills/spec-functional-analyst/SKILL.md`](../skills/spec-functional-analyst/SKILL.md) — extraction des domaines `FEAT-*`, cas d'usage `UC-*`, règles métier `RG-*` et états *(toujours activé)*.
- [`skills/spec-api-events-analyst/SKILL.md`](../skills/spec-api-events-analyst/SKILL.md) — contrats HTTP/REST, MCP, Kafka/RabbitMQ et jobs planifiés *(toujours activé)*.
- [`skills/spec-data-analyst/SKILL.md`](../skills/spec-data-analyst/SKILL.md) — entités, migrations Flyway/Liquibase/EF Core, rétention et caches *(toujours activé)*.
- [`skills/spec-java-spring/SKILL.md`](../skills/spec-java-spring/SKILL.md) — écosystème Java / Kotlin / Spring Boot / Flink.
- [`skills/spec-dotnet/SKILL.md`](../skills/spec-dotnet/SKILL.md) — écosystème .NET / C# / VB.NET / ASP.NET Core / Minimal APIs.
- [`skills/spec-polyglot-web-python/SKILL.md`](../skills/spec-polyglot-web-python/SKILL.md) — TypeScript / React / Angular et Python FastAPI / Django / Flask.

---

## 3 bis. Topics Kafka dans `messaging_and_events`

`extract_spec_surfaces` nomme les topics là où le code et la configuration les écrivent, sans rien
exécuter (`src/myarchitec/repo_mcp/kafka_topics.py`) :

| `kind` | Source | `details` |
|---|---|---|
| `kafka_listener` | `@KafkaListener(...)`, sur une méthode ou une classe | `annotation`, `group_id` (`groupId`, sinon `id` tant que `idIsGroup` n'est pas faux) |
| `kafka_producer` | `KafkaTemplate.send(topic, …)`, `new ProducerRecord<>(topic, …)`, `setDefaultTopic`, `@SendTo`, `KStream.to` (littéral) | `call`, puis `topic` ou `topic_expression` |
| `kafka_consumer` | `consumer.subscribe(…)` / `consumer.assign(…)` (collections, `TopicPartition`, ou la variable remontée jusqu'à `partitionsFor(…)` dans la méthode), `StreamsBuilder.stream/table/globalTable` | `call`, puis `topic`, `topic_expression` ou `topic_pattern` |
| `kafka_topic_config` | `application*.yml\|yaml\|properties` (clé finissant par `topic`/`topics`, `bindings.*.destination`), défaut d'un champ `…Topic` d'une classe `@ConfigurationProperties` (`source: java_default`) | `property`, `topic` ou `topic_expression` |
| `kafka_consumer_group` | `props.put(ConsumerConfig.GROUP_ID_CONFIG \| "group.id" \| StreamsConfig.APPLICATION_ID_CONFIG, …)`, `.groupId(…)` | `call` (`group.id`, `application.id`, `groupId`), puis `group` ou `group_expression` |
| `kafka_group_config` | `application*.yml\|yaml\|properties` : `spring.kafka.consumer.group-id`, `*.group.id`, `bindings.*.group`, `spring.kafka.streams.application-id` | `property`, `group` ou `group_expression` |
| `kafka_client` | fichier qui instancie un client Kafka | `client` |

**C#, Python et TypeScript/JavaScript** (`kafka_polyglot.py`) donnent les mêmes entrées :

- **C#, Confluent.Kafka** (`using Confluent.Kafka;`) : `producer.Produce/ProduceAsync(topic, …)`,
  `consumer.Subscribe/Assign(…)` (tableaux, listes, `TopicPartition`), `GroupId = …` ; le type vient de
  `IProducer<K, V>` / `IConsumer<K, V>` ou de `new Message<K, V>`. `configuration["Kafka:Topic"]` et
  `GetValue<string>("…")` deviennent la propriété `Kafka.Topic`, résolue dans `appsettings*.json` du service ;
- **Python, kafka-python / confluent-kafka / aiokafka** (lu par `ast`, pas par motif) : `producer.send /
  send_and_wait / produce`, `consumer.subscribe / assign`, topics passés à `KafkaConsumer(…)` /
  `AIOKafkaConsumer(…)`, `group_id=…` et `{"group.id": …}`. `os.getenv("X", "défaut")` donne le défaut
  marqué `default_only` ; `os.environ[...]` et `settings.x` restent des expressions.
- **TypeScript / JavaScript, kafkajs** (`from 'kafkajs'`, `require('kafkajs')`, ou l'API compatible de
  `@confluentinc/kafka-javascript`) : `producer.send({ topic })`, `sendBatch({ topicMessages })`,
  `transaction.send(…)`, `consumer.subscribe({ topic | topics })` (une expression régulière reste un motif)
  et `kafka.consumer({ groupId })`. Les constantes (`const X = '…'`, membres d'un objet ou d'un `enum`) sont
  lues ; `process.env.X ?? 'défaut'` donne le défaut marqué `default_only`. Sans import de kafkajs, aucun
  `send` n'est lu comme un envoi Kafka.

**Spring Cloud Stream, style fonctionnel.** La destination de `spring.cloud.stream.bindings.<fonction>-in-<n>`
devient une lecture et celle de `-out-<n>` un envoi, avec le groupe `bindings.<binding>.group` et le type
d'entrée ou de sortie du `@Bean` `Function` / `Consumer` / `Supplier` (`Message<…>`, `KStream<…>`, `Flux<…>`
déballés) — **si la fonction est active** : nommée dans `spring.cloud.function.definition` du service
(une composition `a|b` se lie sous `ab`), ou, sans définition, seul `@Bean` fonctionnel du service. Sinon
la destination reste une arête « configure » : écrite, rien ne dit qu'elle est utilisée. Une destination
illisible d'un binding actif va dans `unresolved`.

**Spring Cloud Stream, ancien style.** Un binding est aussi actif s'il est un canal d'une interface liée par
`@EnableBinding` dans le service : `Sink` (`input`), `Source` (`output`), `Processor` (les deux), ou une
interface du dépôt, même rangée dans un autre module, dont les `@Input` / `@Output` donnent le nom (littéral,
constante de l'interface, ou nom de la méthode). Le type d'une lecture vient du paramètre du
`@StreamListener` qui vise ce canal.

**Constantes partagées entre fichiers** (`kafka_constants.py`). Un nom rangé dans une classe ou un module
commun (`Topics.ORDERS`, `import static …Topics.ORDERS`, `export const TOPICS = {…}`, `import { DLQ } from
'./topics'`, `from app import topics`) est remplacé par sa valeur chez qui l'emploie, en Java, C#,
TypeScript/JavaScript et Python — y compris dans `@KafkaListener(topics = …, groupId = …)`. La valeur porte
`constant` et `resolved_via` (le site de la constante). Seulement si la référence ne désigne **qu'une**
valeur : deux constantes homonymes de valeurs différentes restent non résolues, avec leurs `candidates`.

Le récepteur doit se nommer producteur ou consommateur, comme en Java.

Une variable locale est remplacée par sa dernière affectation dans la méthode (`variable` garde son
nom). Un argument non littéral n'est jamais deviné : il reste `topic_expression`, avec `property` (champ
`@Value("${…}")`) ou `property_hint` (accesseur `getXxxTopic()` → `xxx-topic`). Il reçoit `topic` et
`resolved_via` seulement si **une seule** valeur de configuration du même service correspond — la
valeur d'un fichier l'emportant sur le défaut de la classe ; plusieurs valeurs donnent `candidates`.
Un `${VAR:défaut}` donne le défaut marqué `default_only` (l'environnement peut le remplacer) ; un
`${VAR:}` reste une expression. `producer.send(record, callback)` est lu par son `ProducerRecord`,
jamais comme un topic en tête ; les commentaires et `src/test/` sont ignorés.

### Graphe des flux Kafka (`kafka_flow_graph`, `myarchitec kafka-flow`)

À partir de ces entrées, `kafka_flow_graph` assemble **services producteurs → topics → services
consommateurs** (`src/myarchitec/repo_mcp/kafka_flow.py`) et dit pour chaque service s'il **accède à une
base de données** (`db_access.py`) :

- **service** : le dossier du manifeste de build le plus proche (`pom.xml`, `build.gradle`, `*.csproj`,
  `package.json`, `pyproject.toml`…), sinon la racine du dépôt ; en topologie multi-microservices, le nom
  déclaré. Chaque entrée de `messaging_and_events` porte désormais ce `service`, et la résolution par la
  configuration ne franchit pas sa frontière ;
- **base de données** : un import ou une API d'accès (JPA, Spring Data, `JdbcTemplate`, `java.sql`, EF Core,
  SQLAlchemy, TypeORM, pilotes Mongo/Redis…) ou une URL de connexion en configuration
  (`spring.datasource.url`, `*.jdbc-url`, `ConnectionStrings`…, secrets masqués). Le pilote du manifeste
  ne fait que préciser le moteur d'un accès lu (« JDBC (pilote PostgreSQL) ») : seul, il ne prouve rien.
  Sans indice, le service affiche « aucun accès BDD lu », jamais « sans base » ; les tests sont ignorés ;
- **arêtes** : `produit`, `consomme` (envois, lectures, `@KafkaListener` dont les `${…}` sont résolus dans
  la configuration du service), et `configure` en pointillés pour un topic seulement présent dans la
  configuration ;
- **écritures lues** : Spring Kafka, Kafka Streams, Spring Cloud Stream (`StreamBridge` compris), Micronaut,
  Quarkus / SmallRye, Confluent.Kafka, MassTransit, KafkaFlow, clients Python et KafkaJS. Un appel dont le
  topic n'a pas pu être lu est compté « non résolu ». Non couverts : Kotlin, Go, Scala, Faust, FastStream,
  clients maison ;
- **groupes de consommateurs** : le seul lien entre un service du code et ce qu'un cluster montre.
  Chaque service liste ses `consumer_groups` (avec leurs sites), et chaque arête `consomme` porte
  `groups` : le groupe de l'écouteur s'il est écrit (`${…}` résolu dans le service), sinon celui posé
  dans le même fichier s'il est unique, sinon `spring.kafka.consumer.group-id` du service (ou
  `application-id` pour une source Streams). `groups: []` veut dire « non lu », pas « sans groupe » ;
  un identifiant calculé (préfixe + session…) n'est jamais deviné et rejoint `unresolved` (rôle `groupe`) ;
- **ce qui manque est dit** : chaque appel sans nom lisible est dans `unresolved`, et `coverage.complete`
  passe à faux.

**Constats d'audit tirés du graphe** (`report_mcp/kafka_findings.py`). `bootstrap_audit` passe le graphe
à la pré-évaluation, qui en tire douze indices, devenus constats candidats `origin: deterministic`,
`human_review: pending`, preuves vérifiées sur la source :

| Règle | Exigence | Motif | Confiance |
|---|---|---|---|
| `KAFKA-001` | STD-002 | plusieurs services pointent la même base (schéma, hôte, port, base de l'URL ; identifiants retirés) | `medium` ; `low` si une URL n'est qu'un défaut `${VAR:…}` |
| `KAFKA-002` | STD-014 | une DLQ/DLT produite ou configurée sans lecture dans le dépôt (le consommateur peut être externe) | `low` |
| `KAFKA-003` | STD-013 | un service consomme un topic qu'il produit (boucle à justifier, lectures idempotentes). Une relecture (`assign` et `seek` sans validation des positions) n'en est pas une, ni pour `KAFKA-005` et `KAFKA-007` | `medium` |
| `KAFKA-004` | STD-015 | des topics produits qu'aucun code du dépôt ne lit (contrat d'événement sans consommateur connu) | `low` |
| `KAFKA-005` | STD-014 | un service lit sans produire ni configurer de file de rejets ou de reprise (une file implicite `.DLT` reste possible) | `low` |
| `KAFKA-006` | STD-014 | une chaîne de reprise (`…retry…`) sans file de rejets finale dans le service | `low` |
| `KAFKA-007` | STD-013 | des lectures sans groupe lu, dans un service où aucun groupe n'est resté illisible | `low` |

| `KAFKA-008` | STD-013 | un service produit sans clé de partitionnement explicite | `low` |
| `KAFKA-009` | STD-013 | un groupe déclaré sans aucun topic consommé relié | `low` |
| `KAFKA-010` | STD-013 | réglages à risque d'un producteur (`acks`, idempotence, `retries`, délais) | `medium` ; `low` si la valeur n'est qu'un défaut `${VAR:…}` |
| `KAFKA-011` | STD-014 | réglages à risque d'un consommateur (validation automatique, session, désérialisation, reprise) | idem |
| `KAFKA-012` | STD-020 | échanges non chiffrés, non authentifiés ou certificat non vérifié | idem |

De `KAFKA-004` à `KAFKA-007`, ce sont des absences dans le code lu : un relevé partiel ne les prouve pas.
Un indice par service, jamais un par site, et l'observation cite les lectures non résolues qui pourraient
les démentir.

**Paramétrage des clients et analyse critique** (`kafka_clients.py`, `kafka_client_review.py`). Chaque client
porte ses réglages sous leur nom Kafka officiel, quelle que soit l'écriture (`EnableAutoCommit`,
`enable_auto_commit`, `enable-auto-commit`), dans `client_settings` :

- **`settings[]`** : ce que le dépôt écrit, avec `fichier:ligne` et un état : `written`, `variable_default`
  (défaut de `${VAR:…}`) ou `unresolved`. Sources : `spring.kafka.*`, Spring Cloud Stream, `mp.messaging.*`,
  préfixes propres à l'application, code Java, C#, Python et KafkaJS. Un `@KafkaListener` hérite de sa
  fabrique de conteneurs. Un secret est toujours masqué `•••` ;
- **`defaults[]`** : ce que la bibliothèque applique quand rien n'est écrit, selon sa version (client Java
  avant et après 3.0, par exemple) ;
- **`findings[]`** : constat, risque et recommandation (codes `KC-*`). Une valeur par défaut ne donne jamais
  un constat élevé, et un profil de développement ou de test ne donne que des informations.

Les tableaux figurent dans `kafka-flow`, `kafka-landscape`, le rapport d'audit et le DAT (§ 8.1 et 8.2).
Non lus : variables `SPRING_KAFKA_*` des manifestes, serveur de configuration, NestJS, node-rdkafka, Go.

**Types des messages et catalogue des événements.** Chaque envoi, lecture ou écouteur porte
`message_type` quand le code le dit : génériques du client (`KafkaTemplate<String, OrderCreated>`,
`KafkaConsumer<…>`), `ProducerRecord<K, V>` explicite ou déclaré, premier paramètre utile d'un
`@KafkaListener` (`ConsumerRecord<K, V>`, `List<…>`, `Message<…>` déballés ; `@Header`, `Acknowledgment`
ignorés). `String`, `byte[]`, `Object`, `GenericRecord` ou une variable de type ne sont pas rendus : ils
ne disent rien de l'événement. Les arêtes portent `message_types`, les topics aussi (affichés sous leur nom
dans le Mermaid), et `events[]` (`type`, `topics`, `producers`, `consumers`, `schema?`) rattache un type
au `.avsc` dont un enregistrement porte ce nom. Le rapport Word/Markdown ajoute le tableau « Catalogue des
événements Kafka » quand il n'est pas vide.

Chaque base lue dans une URL de connexion porte désormais `database.targets[]` (`target`, `path`, `line`,
`default_only`).

**Écarts avec le cluster réel.** Argos Supervisor croise ce graphe avec le cluster (`kafka_topology_crosscheck`, via le
serveur MCP d'Argos Explorer). L'outil `import_kafka_crosscheck` du serveur de rapport range ce
résultat en preuve `EV-KAFKA-CROSSCHECK` (`evidence/tools/kafka-topology-crosscheck.json`) et en tire des
constats candidats (`origin: tool`, `human_review: pending`), rattachés à la première exigence présente
parmi STD-013, STD-014, STD-002 :

| Verdict du croisement | Constat | Sévérité |
|---|---|---|
| `GROUP_NOT_SEEN` | groupe déclaré dans le code, absent d'un cluster lu en entier | `medium` |
| `TOPIC_NOT_SEEN` | topic déclaré, absent du cluster | `medium` |
| `EMPTY` | topic produit par le code, vide sur le cluster | `low` |
| `undeclaredGroups` | groupe présent sur le cluster, déclaré nulle part dans le dépôt | `low` |

Les verdicts partiels (`*_PARTIAL`, `GROUP_UNKNOWN`, `GROUPS_NOT_READ`, `CLUSTER_NOT_READ`,
`SIZE_UNMEASURED`) sont listés en `skipped` : un relevé partiel ne prouve pas une absence. Chaque preuve est
une ligne du code relue à son emplacement ; sans ligne relisible, pas de constat. Un nouvel import met à
jour les constats de même titre.

```powershell
.\.venv\Scripts\myarchitec.exe kafka-flow C:\repos\shop --out .\audit-output --png
```

Sorties : `evidence/diagrams/kafka-flow.mmd` (Mermaid, services/topics/bases), `kafka-flow.png`
(producteurs | topics | consommateurs, la base sous chaque service) et `work/kafka-flow.json`.

**Grands graphes.** Au-delà de 40 topics, le Mermaid regroupe les topics par famille (premier segment du
nom : `orders.*`), une arête par service, famille et sens, avec le nombre de topics (`produit ×12`) ; le
détail reste dans `kafka-flow-detail.mmd`. `--group prefix|none` (outil : `group`) force l'un ou l'autre.
`--service billing` (répétable) et `--topic-prefix orders.` (outil : `focus_services`, `topic_prefix`)
rendent une vue filtrée — les topics d'un service et qui d'autre les touche — marquée `view` ; le
`work/kafka-flow.json` écrit reste le graphe complet. Le PNG, limité à 30 topics, le dit dans son titre.
Le studio (`myarchitec ui`) offre la même vue filtrée dans sa section « Flux Kafka »
(`GET /api/kafka-flow?rel_dir=…&service=…&topic_prefix=…&group=…`), en tableau et en Mermaid à copier.

`architecture_map` (donc `bootstrap_audit` / `pre-audit`) produit le même graphe dès que le code contient
un échange Kafka — et rien sinon. Les rapports le reprennent : Word (« 4. Architecture existante » : le
diagramme, puis la section « Flux Kafka par service », tableau service / produit / consomme / base / appels
sans nom), `architecture-overview.md` et `audit-dashboard.html` (section et lien « Flux Kafka »), ainsi
que le Word des spécifications lié à un audit.

## 4. Registre typé, Restitution Word/HTML & Exports SI (OpenAPI, Structurizr, FINOS CALM, TechDocs)

- **Registre typé des spécifications (`spec-registry.json`) :** conforme à [`schemas/spec-registry.schema.json`](../schemas/spec-registry.schema.json), il associe à chaque `FEAT-*`, `UC-*` et `RG-*` un `fingerprint` SHA-256 déterministe (préservant les identifiants lors de refactorings mineurs), ses sources `file:symbol:start-end:commit`, son niveau de provenance (`OBSERVED`, `INFERRED`, `DECLARED`, `STALE`), ses limites, son statut de revue humaine (`human_review`), ainsi que les scénarios métier `Given/When/Then` et tables de décision sourcés.
- **Document Word exécutif (`specifications-<project_slug>-<YYYY-MM-DD>.docx`)** : généré via [`docx_theme.py`](../src/myarchitec/report_mcp/docx_theme.py) et [`spec_charts.py`](../src/myarchitec/report_mcp/spec_charts.py) à `240 DPI` (`spec-coverage-dashboard.png`, `functional-map.png`, `actor-surface-matrix.png`, `tech-landscape.png` et rendu PNG natif de tous les diagrammes Mermaid). Si un `audit-results.json` est lié, les diagrammes `dependency-graph.png` / `kafka-flow.png` / `sequence-*.png` sont intégrés et le `<project_slug>` de l'audit est conservé.
- **Portail HTML unifié (`audit-dashboard.html` & `specs-dashboard.html`)** : 100 % offline, onglets interactifs, tiroir contextuel C4, recherche `Ctrl+K`, Lightbox unifiée, échappement anti-XSS et blocage `SECRET_EXPOSURE_BLOCKED`.
- **Exports d'interopérabilité SI (`export_spec_artifacts` / `myarchitec spec-export`) :**
  - `openapi-inferred.yaml` (OpenAPI `3.1.0` YAML avec paramètres `{id}`, `requestBody`, `bearerAuth` et `x-myarchitec-evidence`).
  - `workspace.dsl` (Structurizr DSL C4 `SystemContext`, `Containers` et section `decisions` ADR).
  - `calm-architecture.json` (**FINOS CALM** : nodes, relationships, interfaces, provenance + validation des patterns `CALM-PAT-001..003`).
  - **ADR MADR** (`.md`) liés de façon bidirectionnelle aux composants, constats et exigences.
  - `techdocs/` (**Backstage TechDocs** : `mkdocs.yml` avec plugin `techdocs-core` et `docs/index.md`, vérifié anti-secrets).
- **Validation croisée & Impact documentaire PR :** `myarchitec validate-dossier` (`validate_dossier_consistency`) exécute les 6 contrôles inter-livrables (`OpenAPI ↔ code`, `C4 ↔ code`, `STD-*/RG-* ↔ preuve`, `Word ↔ HTML ↔ JSON`, `v(n-1) ↔ v(n)`). `myarchitec impact-pr` (`get_documentation_impact`) identifie de façon déterministe les `RG-*`, `STD-*`, ADR et sections arc42 devenus `STALE` sur une PR.

```powershell
# Pipeline CLI complet de bout en bout
.\.venv\Scripts\myarchitec.exe spec-discover C:\repos\order-service --out .\audit-output\specs --bootstrap-draft --render-docs --export-openapi --export-structurizr
.\.venv\Scripts\myarchitec.exe spec-export .\audit-output\specs --formats openapi,structurizr,calm,techdocs
.\.venv\Scripts\myarchitec.exe dossier .\audit-output
.\.venv\Scripts\myarchitec.exe validate-dossier .\audit-output --source C:\repos\order-service
```

---

## 5. Sidecar optionnel Repowise MCP (`AGPL-3.0-or-later`)

Pour obtenir un graphe d'appels inter-symboles, des flux d'exécution bout en bout (`get_execution_flows`) et la détection de code mort (`get_dead_code`) sur 30 langages (dont **VB.NET** `.vb`, C#, Java, Kotlin, TypeScript, Python), le sidecar Docker isolé [`compose/repowise-sidecar.yml`](../compose/repowise-sidecar.yml) peut être activé en complément :

- Le cœur `myarchitec` est sous licence **AGPL-3.0-only**, sans dépendance à `repowise`.
- Le démarrage du sidecar échoue tant que `REPOWISE_ACCEPT_AGPL_LICENSE=true` n'est pas défini (*fail-closed*).
- Le code cible reste monté en lecture seule (`:/target:ro`) et seuls les outils lecture seule (`standard,+get_dependency_path,+get_execution_flows`) sont exposés par défaut.
- Toute information issue de Repowise reste soumise à vérification `fichier:lignes` par `validate_and_render_specs(..., verify_references=True)`.
