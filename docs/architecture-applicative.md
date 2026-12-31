# Architecture applicative (DAA) et modèle de données

> Guide d'[Argos Architect](../README.fr.md), de la [suite ARGOS](https://devdownin.github.io/Argos/).

Le **DAA** répond à une question : comment l'application est-elle construite ? Il ne contient que ce que le code permet d'établir. Le DAT traite l'exploitation, l'audit traite la conformité.

```bash
myarchitec daa <source> --out ./audit-output/daa          # daa.html, daa.md, daa.docx, daa-knowledge.json
myarchitec daa <source> --formats md,json                 # sans le Word
myarchitec data-model <source> --out ./audit-output       # work/data-model.json, evidence/diagrams/data-model.mmd
myarchitec data-model <source> --fail-on-mismatch         # code de sortie 2 s'il reste un écart élevé
```

`myarchitec analyze` produit aussi le DAA, sauf en profil `express` ou `portfolio`.

## Contenu du DAA

1. Périmètre et domaines, avec les entités atteintes par chaque domaine
2. Composants et dépendances, versions et fin de support, cycles compris, et appels entre services : `http://nom-du-service`, `lb://…`, `@FeignClient`, avec la preuve de chaque appel
3. Modèle de données
4. Interfaces : API, événements, traitements planifiés, systèmes externes
5. Flux principaux : les flux entre services, puis un flux par domaine dans un service
6. Règles de gestion et contrôles d'accès lus dans le code
7. Supervision applicative, en une page : ce qui existe, ce qui manque, les premières actions
8. Écarts et dettes
9. Questions ouvertes, chacune avec son destinataire
10. Annexe : la supervision en détail (métriques, KPI, indicateurs, métriques métier à ajouter)

Une section sans matière n'est pas écrite.

Les routes viennent de Spring MVC, ASP.NET Core (contrôleurs, API minimales et leurs groupes, gRPC), FastAPI et JAX-RS. Pour JAX-RS sont lus `@Path` sur la classe ou son interface, `@ApplicationPath`, les sous-ressources, les constantes et `@RolesAllowed`. Une ressource montée à l'exécution garde un préfixe inconnu, noté `/{?}/…`, et donne lieu à une question.

Les événements viennent de Kafka et des bus .NET (MassTransit, NServiceBus, Rebus, `IIntegrationEventHandler`). Pour un bus .NET, l'événement est nommé par son type C# : la file est dans la configuration du bus. Un événement est dit publié si la classe le construit et que son fichier appelle une publication.

**Flux entre services.** Une route d'écriture ou un traitement de fond publie un événement, un autre service y réagit et publie à son tour. L'outil suit les appels, les constructeurs et les événements internes (MediatR, Spring) jusqu'à la ligne qui publie, en Java et en C#. Les événements d'un même traitement peuvent s'exclure : le schéma les montre tous. Un événement dont le départ n'est pas trouvé est listé à part. Le chapitre 6 du DAT reprend chaque flux sur une ligne.

Le modèle de données est lu pour JPA, Entity Framework Core, SQLAlchemy, SQLModel et Django. Pour un `CREATE TABLE` envoyé par le code en JDBC ou en ADO.NET, seules les tables sont nommées, et le dossier le dit.

### Portail HTML

`daa.html` est un fichier unique, lisible hors ligne : aucune ressource externe n'est chargée.

- **Rien n'est plafonné.** Le Markdown et le Word s'arrêtent à 40 ou 80 lignes par tableau et à 6 flux ; le portail donne toutes les lignes et tous les flux. Au-delà de 40 lignes, un bouton ouvre la suite.
- **Une fiche par entité** : tous ses attributs, ses relations, les entités qui la référencent, les points d'entrée qui l'atteignent et ses écarts avec le schéma. Les schémas et les tableaux y mènent. Un nom porté par deux entités ne reçoit pas de lien : il serait arbitraire.
- **Schémas vectoriels** à taille lisible, qui défilent s'ils sont larges. Toucher un composant isole ses dépendances. Une matrice remplace le graphe au-delà de 28 dépendances.
- **Preuve de chaque appel** sous chaque flux.
- **Recherche** dans les lignes, les puces et les fiches ; `/` ou `Ctrl+K` y place le curseur.

La barre du haut relie les six portails : audit, spécifications, architecture applicative, DAT, dossier d'exploitation et Kafka. Elle est remise à jour dans chacun quand un portail s'ajoute, quel que soit l'ordre de génération.

### Version Word

`daa.docx` reprend tout `daa.md`, avec page de garde, sommaire et diagrammes en images (dossier `figures/`).

- Les figures sont posées à l'échelle 1 : la police n'y descend pas sous 6 pt et aucun nom n'est tronqué.
- Au-delà de 28 dépendances, le graphe des composants devient une matrice : la ligne utilise la colonne.
- Un modèle de données trop grand pour une page ne montre que ses clés, puis que ses noms. La légende le dit. S'il ne tient toujours pas, le Word renvoie à `daa.md`.
- Le sommaire porte ses numéros de page si LibreOffice (`soffice`) est installé. Sinon, acceptez la mise à jour des champs que Word propose à l'ouverture.

## Supervision applicative : ce qui existe

Le chapitre est écrit dès que le dépôt contient du code, même sans métrique : l'absence y est dite. Il tient en une page ; ce qui suit est détaillé dans l'annexe.

- **Métriques par application** : nombre de métriques spécifiques, d'ensembles de librairies, et point de collecte lu.
- **Métriques spécifiques** : toutes celles du code, sans plafond de lignes. Pour chacune : nom, nom vu dans Prometheus, type, unité, description, étiquettes et leurs valeurs écrites, preuves.
- **Ensembles fournis par des librairies** : familles de noms (`jvm.memory.*`…) et ce qu'elles mesurent. Elles dépendent de ce qui accompagne la librairie : Actuator n'annonce `kafka.consumer.*` que si Spring Kafka est présent.
- **Absences constatées** : application sans aucune métrique, sans métrique spécifique, ou dont les métriques ne sont pas collectées ; `@Timed` sans `TimedAspect` ; métrique sans description.
- **Santé, journaux, traces et alertes** : contrôle de santé, journaux structurés, traces distribuées, sondes Kubernetes, règles d'alerte et tableaux de bord versionnés, avec leur preuve ou « rien lu ».
- **Traitements sans métrique spécifique** : tâches planifiées, messages et appels sortants dont la classe ne porte aucune métrique, avec l'ensemble de librairie qui les mesure s'il existe.

| Source | Lu |
|---|---|
| **Java, Kotlin** | Micrometer (fabriques, `MeterRegistry`, `@Timed`, `@Counted`, `@Observed`, Observation), client Prometheus, OpenTelemetry, MicroProfile, Dropwizard |
| **.NET** | `System.Diagnostics.Metrics`, prometheus-net |
| **Python, Node.js, Go** | `prometheus_client`, `prom-client`, `client_golang` ; OpenTelemetry en Python et Node.js |
| **Ensembles** | Spring Boot Actuator, Resilience4j, OpenFeign, Quarkus, Micronaut, SmallRye, Dropwizard, prometheus-net, OpenTelemetry .NET, exportateurs Python et Node.js, client Go, agents OpenTelemetry et JMX |
| **Collecte** | registres Micrometer, `management.endpoints.web.exposure`, endpoints Prometheus et envoi OTLP du code |

- **Fabrique du projet** : si le code passe par `statsFactory.createCounter("x")`, la métrique est citée à l'endroit de l'appel.
- **Nom calculé** : la partie inconnue est écrite entre accolades, jamais devinée.
- **Application** : un module exécutable, avec les modules du dépôt dont il dépend.

Ne sont pas vus : une librairie interne compilée, une librairie absente de cette liste, une configuration hors du dépôt. Avec un serveur de configuration, la collecte est dite « à vérifier ».

Tout est dans `daa-knowledge.json`, clé `metrics`.

### Recommandations de supervision

Le chapitre donne les premières actions ; l'annexe donne les listes complètes. Chaque titre porte le mot « recommandation », et le texte rappelle que l'équipe et l'exploitation valident.

- **Mise en place, dans l'ordre** : collecter, restreindre les endpoints ouverts, contrôler la santé, mesurer au 95e centile, tracer, structurer les journaux, mesurer le métier, versionner les alertes. Une action n'apparaît que si le manque a été constaté, avec un exemple pour la pile de l'application.
- **KPI à suivre** : métier (volume et réussite des opérations d'écriture, quatre volumes au plus), service (disponibilité, part des réponses rapides, messages, traitements planifiés) et exploitation (temps de rétablissement). Chacun a son calcul, sa source et la personne qui fixe l'objectif.
- **Indicateurs à suivre et alertes** : seulement ce que l'application fait (HTTP, base, messages, traitements planifiés, appels sortants). La colonne « Aujourd'hui » dit si l'indicateur est collecté, mesuré sans collecte lue, ou à créer.
- **Métriques métier à ajouter** : une par écriture ou traitement que rien ne mesure, avec un nom proposé d'après la route, la question à laquelle elle répond et la méthode où la poser.

Aucun seuil chiffré n'est proposé : il vient des objectifs de service et des mesures de l'équipe. Les recommandations sont déterministes, sans LLM, et ne changent ni la note de l'audit ni celle du DEX. Elles sont dans `daa-knowledge.json`, clé `supervision_advice`, avec `origin: recommendation`.

## Ce que lit le modèle de données

| Source | Lu | Non lu |
|---|---|---|
| **JPA / Hibernate** | `@Entity`, `@Table`, `@Column`, relations, `@JoinColumn`, `@JoinTable`, `@MappedSuperclass`, `@Embedded`, `@AttributeOverride`, héritage, constantes, nommage Spring Boot | mapping XML, Kotlin, stratégie de nommage propre au projet |
| **EF Core** | `DbSet`, annotations, Fluent API, `IEntityTypeConfiguration`, conventions, clés fantômes, types embarqués, JSON, TPH/TPT/TPC | noms recalculés par une boucle, effets des extensions tierces |
| **SQLAlchemy, SQLModel** | classes déclaratives, `Column` et `mapped_column`, `Mapped[…]`, `Table(…)`, `relationship`, `secondary`, mélanges et `@declared_attr`, héritage | `__table__`, tables réfléchies ou créées dans une boucle, colonnes d'une base absente du dépôt |
| **Django** | champs, `ForeignKey`, `OneToOneField`, `ManyToManyField`, `Meta`, modèles abstraits, héritage multi-tables, clé `id` implicite | champs composés d'une bibliothèque, colonnes d'une base absente du dépôt |
| **Schéma** | `CREATE`/`ALTER`/`DROP`/`RENAME` rejoués dans l'ordre (Flyway, `schema.sql`), vues, `ModelSnapshot` | Liquibase, migrations Alembic et Django, procédures, SQL construit à l'exécution |

Dapper, JDBC, MyBatis et NHibernate ne sont pas lus.

## Tables touchées par une PR

```bash
myarchitec impact-pr . --baseline ./audit-output --base main --head HEAD --fail-on-schema-risk
```

Le modèle est lu des deux côtés de la PR, depuis l'ancêtre commun avec la base. Le rapport donne, preuves à l'appui :

- les tables créées, supprimées, renommées ou modifiées, côté code et côté scripts ;
- celles dont seul le dépôt d'accès (`…Repository`) a changé ;
- les cas d'usage qui les atteignent, si le dossier de référence contient le DAA.

| Risque signalé | Gravité |
|---|---|
| Table ou colonne supprimée en base, ou supprimée puis recréée | élevée |
| Migration versionnée déjà présente, puis modifiée | élevée |
| Écart code/base introduit par la PR | celle de l'écart |
| Colonne ajoutée dans un schéma et oubliée dans un autre qui était à jour | moyenne |
| Colonne obligatoire sans valeur par défaut, changement de type | moyenne |

`--fail-on-schema-risk` rend le code 2 s'il reste un risque élevé. `--no-data-impact` désactive cette lecture. Un renommage n'est jamais compté comme une perte : il faut une instruction `RENAME`, ou le même champ avec un autre nom.

## Qualification et écarts

- `DECLARED` : le nom est écrit dans le code. `INFERRED` : il vient d'une convention. `UNKNOWN` : il n'a pas pu être résolu.
- Aucun écart n'est affirmé sur un nom `UNKNOWN`, sur une table dont un `ALTER` n'a pas été compris, ni quand un changelog Liquibase n'a pas été rejoué.
- Une entité dont la classe de base est hors du code lu est dite incomplète : ses colonnes en trop en base ne sont pas signalées.

| Écart | Gravité |
|---|---|
| Table ou colonne attendue par le code, absente du schéma | élevée si le nom est déclaré, moyenne s'il vient d'une convention, faible si un autre schéma lu est conforme |
| Colonne obligatoire en base, sans valeur par défaut, inconnue du code | élevée |
| Colonne ou table en base non lue par le code, obligation différente | faible |

## Exactitude mesurée

Colonnes attendues par le code, comparées au schéma du dépôt. Pour EF Core, ce schéma est le `ModelSnapshot` écrit par EF lui-même. La mesure porte sur les tables présentes des deux côtés et exclut les entités incomplètes.

**Premier passage, sur des dépôts jamais ouverts pendant la mise au point** (décembre 2026) :

| Dépôt | Langage | Tables | Colonnes communes | Précision | Rappel |
|---|---|---|---|---|---|
| BTCPay Server | C# | 52 | 337 | 1,000 | 1,000 |
| ccd-definition-store-api | Java | 41 | 388 | 0,987 | 0,980 |
| openremote | Java | 13 | 108 | 0,956 | 0,964 |
| Ombi (`OmbiContext`) | C# | 35 | 251 | 0,890 | 0,988 |

L'instantané `OmbiContext` est ancien : une partie de l'écart est réelle. Les défauts révélés par ce passage ont été corrigés ensuite.

**Dépôts ayant servi à la mise au point**, à lire comme un contrôle de non-régression :

| Dépôt | Langage | Tables | Colonnes communes | Précision | Rappel |
|---|---|---|---|---|---|
| Bitwarden (3 instantanés à jour) | C# | 71 | 775 | 1,000 | 1,000 |
| ThingsBoard | Java | 89 | 940 | 1,000 | 0,998 |
| Kavita | C# | 58 | 657 | 1,000 | 0,997 |
| Jellyfin | C# | 31 | 312 | 1,000 | 1,000 |
| Spring PetClinic | Java | 7 | 24 | 1,000 | 1,000 |
