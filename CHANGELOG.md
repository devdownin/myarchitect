# Changelog

Toutes les évolutions notables de **MyArchitec** sont documentées dans ce fichier.
Le format suit [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/) et la numérotation [Semantic Versioning](https://semver.org/lang/fr/).

---

## [0.10.1] — Non publié

### Ajouté
- **Ontologie polyglotte & alignement de concepts métier Java / C# / Python (ONTO-1, ONTO-2 & ONTO-3)** :
  - **Filtre boilerplate & normalisation (`common/domain_filter.py`)** : filtrage déterministe des classes d'infrastructure (`@Configuration`, `IEntityTypeConfiguration`, `*Options`, `*Extensions`, `GlobalUsings`, `Migrations/*`), normalisation des radicaux métier (`OrderEntity` ↔ `OrderDto` ↔ `order_record`) avec support de synonymes YAML, et annotation `canonical_stem` / `is_boilerplate` dans `extract_spec_surfaces`.
  - **Alignement polyglotte déterministe (`repo_mcp/concept_alignment.py`)** : score composite explicable 100 % offline (`0.40` forme de données `tree-sitter` + `0.35` lexical + `0.25` canal partagé Kafka/bus/tables) + clustering Union-Find (`INFERRED`), détection des dérives de types (`SL-CONCEPT-DRIFT`), induction de relations sémantiques et bande grise `ambiguous_candidates`, intégrés dans `system_landscape` (JSON, Markdown, HTML, Word).
  - **Hygiène & réparation taxonomique AKM v2 (`repair_graph_consistency`)** : suppression des auto-boucles, déduplication des arêtes, élagage des `DEPENDS_ON` génériques redondants, rupture des cycles `CONTAINS` et signalement des entités dupliquées par radical.
  - **Outil MCP `align_polyglot_concepts`** & **revue humaine Studio** dans l'onglet *Portefeuille SI* (`POST /api/portfolio/ontology/decision` : `Valider` / `Contester` / `Réinitialiser`).
- **Boucle complète Ontologie polyglotte (ONTO-4)** :
  - **Persistance des synonymes (`save_domain_synonym`)** : enregistrement atomique dans `domain_synonyms.yml` en 1 clic depuis le Studio (`Valider + Synonyme` / `Fusionner + Synonyme` sur les paires `AMB-NNN`), auto-chargé par `system_landscape` et `generate_application_dossiers`.
  - **Arbitrage IA ciblé de la bande grise (`repo_mcp/ontology_arbitration.py`)** : outils MCP `get_ontology_arbitration_brief` (lecture seule, extraits masqués) et `record_ontology_arbitrations` (propositions IA au statut `proposed`, jamais auto-validées sans humain).
  - **Dossier d'Application, Argos RAG & Garde-fou** : injection du glossaire et des `SL-CONCEPT-DRIFT` dans `application.{md,json,docx,html}`, synthèse automatique `domain-ontology.md` (`argos_doc_type: "ONTOLOGY"`) dans `export_rag_corpus`, et garde-fou `graph_hygiene_and_ontology` dans `scripts/check_reference_facts.py`.
- **Diff d'architecture multi-artefacts (`ARCH-DIFF`)** :
  - **Moteur `report_mcp/arch_diff.py`** : comparaison déterministe de deux dossiers d'analyse (audit + verdict CAT, graphe AKM v2, surfaces DAA API/Kafka/SQL, paysage système & ontologie) avec schéma Mermaid en diff visuel (vert/rouge/orange) et exports `arch-diff.{json,md,mmd,html}`.
  - **CLI `myarchitec diff`** (y compris auto-analyse depuis deux dépôts sources `--from-source`), **outil MCP lecture seule `diff_architecture_runs`** (`82` outils uniques), **Studio** (`POST /api/arch-diff` + panneau enrichi dans `/api/compare`) et intégration optionnelle dans `pr_review.py`.
- **Audit Docker connecté** : `compose/audit-online.yml` rend le réseau à `docker-compose.audit.yml` pour semgrep et trivy, qui téléchargent leurs règles et leur base. L'audit reste isolé par défaut.

### Corrigé
- **Sidecar Repowise** : sans `REPOWISE_API_KEY`, il répondait 401 à tous les appels.
- **`docker-compose.audit.yml`** respecte `AUDIT_OUTPUT_DIR`.
- **Fichiers d'exemple Kex** (`.env`, `.cmd`) : ils retiraient les outils Argos et Kafka que la pile active par défaut.

## [0.10.0] — 2026-12-31

### Ajouté
- **Serveur MCP en HTTP : refus par défaut.** Hors loopback, il ne démarre plus sans jeton, OIDC ou `--allow-unauthenticated`. Une requête d'un navigateur dont l'origine n'est pas autorisée reçoit 403, et chaque appelant a un quota (120 requêtes par minute par défaut).
- **Profil MCP `strict-read-only`** : seuls les outils sans écriture ni exécution externe sont exposés.
- **Un seul graphe pour tous les schémas.** L'audit, le DAT, le DAA, le DEX et les spécifications dessinent les mêmes blocs, bases, messageries, systèmes voisins et liens. L'audit ne montre plus les modules de test, et les spécifications citent la finalité lue dans le README.
- **Faits de référence vérifiés à chaque version.** `scripts/check_reference_facts.py` analyse eShop, petclinic microservices et KafkaExplorer à un commit figé, puis relit les erreurs déjà corrigées, les liens des schémas et chaque citation. Aucune image n'est publiée si un fait est perdu.
- **DAA et DAT : flux entre services.** Les événements publiés et reçus sont suivis d'un service à l'autre, depuis la route ou le traitement qui les déclenche (Java, C#).
- **Schémas Word : une vue d'ensemble sur une page** précède les figures de détail quand un schéma est partagé.
- **Audit : six risques d'architecture.** Écritures sans contrôle d'accès, application sans authentification d'après sa documentation, écritures rejouées par la passerelle ou le client HTTP, base partagée, migration jouée au démarrage. Rien n'est signalé dès qu'un contrôle global peut faire le travail.
- **Un seul registre des risques.** Le DAT (§ 11.2) reprend ceux de l'audit, avec le même identifiant et le même niveau ; la synthèse les cite. Un secret à vérifier n'y est plus une divergence critique.
- **Schémas : l'AppHost .NET Aspire est lu.** Le DAT, le DEX et le DAA y trouvent les bases nommées et qui s'en sert, la passerelle YARP, les points d'accès externes et la plateforme visée (Azure Container Apps, par exemple).
- **Schémas : liens gRPC, liens de l'AppHost et écran servi par son application**, les mêmes dans chaque document. Sans hôte écrit dans le code, ces liens manquaient.
- **Schémas : l'écart entre le code et la charte Helm est montré.** Un bloc ou une base que les valeurs par défaut ne lancent pas est dessiné en pointillés, avec la ligne qui le dit.
- **Mission IA : un agent pilote l'audit et les documents.** `myarchitec analyze --ai` confie à Claude Code, ou à Argos Supervisor (`--ai argos`), la lecture du code, la relecture de l'audit et le récit. Argos Architect donne chaque étape (`start_mission`, `next_mission_step`, `submit_mission_step`), contrôle les réponses, compte le coût et reprend après un arrêt. Budget par défaut : 5 dollars. `ai: false` dans `myarchitec.yml` l'interdit. Voir `docs/mission-ia.md`.
- **Preuve trouvée par un LLM pour une exigence** (`evidence_found`) : le statut reste proposé, avec sa citation, jusqu'à ce qu'une personne tranche.
- **Chaque risque signalé par l'IA est contre-vérifié.** Un modèle, un autre si possible (`--ai-challenger`), tente de le réfuter. Réfuté avec une citation exacte, le risque quitte les documents et reste listé avec sa raison dans `mission.md` ; dans le doute, il reste. Une personne peut le remettre (`notes --validate`). Le jeu d'essai mesure cette étape (`--challenge`).
- **Une enquête par exigence.** La mission cherche d'avance les indices de chaque exigence sans preuve et montre les lignes trouvées et les textes absents. Une exigence bloquante est instruite seule. Proposer « conforme » demande désormais d'avoir cherché l'exception (`counter_terms`). Un jeu de 12 petits dépôts mesure cette étape (`python -m myarchitec.requirement_eval`).
- **DAA et DAT testés par des questions.** Un lecteur neuf répond avec le seul document à des questions tirées du code ; l'outil corrige sans modèle. Les réponses manquantes entrent dans le document, et `mission.md` donne le taux.
- **Choix d'architecture, compromis et correctifs proposés par l'IA.** La mission rapproche les risques de même cause et propose des options, avec leur effort et le coût de ne rien faire ; une personne tranche (`myarchitec decide`), et le choix devient une décision validée du DAT. Chaque correctif est un patch construit et contrôlé par l'outil (`correctifs/`), avec son test ; rien n'est appliqué ni exécuté.
- **Avis de l'IA sur une pull request.** `myarchitec review-pr` lit le code changé, garde les défauts qui citent une ligne changée, les fait réfuter et tient à jour un seul commentaire. 1 dollar par passage au plus, aucun effet sur la fusion ; modèles GitHub et GitLab dans `docs/ci-templates`.
- **Trancher les propositions de l'IA dans le Studio.** L'onglet « Propositions de l'IA » réunit choix d'architecture, correctifs, risques et autres lectures ; chaque décision est signée et peut être revue.
- **Savoir qui appelle un code.** `find_callers` donne les appelants d'une méthode ou d'une classe, à travers une interface aussi, ce qu'elle appelle et ce qui l'implémente (Java, C#, Python, TypeScript). Un appel non résolu est rendu à part, comme possible. La mission IA peut le demander (`callers`) avant d'écrire qu'une donnée est perdue.
- **Trancher les choix d'architecture en discutant.** La compétence `architecture-decision-session` présente les choix un par un, les vérifie dans le code, pose les questions qui manquent et enregistre la décision de la personne (`get_architecture_choices`, `decide_architecture_choice`). Dans Argos Supervisor, cet enregistrement demande une approbation.
- **Une relecture d'audit trop longue n'est plus perdue.** Le texte est raccourci à la dernière phrase entière au lieu d'être refusé, et `mission.md` liste ce qui a été payé sans résultat.
- **Histoire des décisions retrouvées.** Le DAT donne le premier commit connu des lignes qui portent une décision ; les messages de commit aident le modèle à en trouver la raison.
- **Budget de la mission partagé entre les étapes.** Lecture 40 % au plus, 55 % avec l'audit, 80 % avec les choix et correctifs ; ce qui est laissé de côté est compté dans `mission.md`. Un sujet n'est plus relu en boucle.
- **Jeu d'essai de la mission** : 30 codes dont la réponse est connue, dont 10 pièges, pour mesurer un modèle (`python -m myarchitec.mission_eval`).
- **Kafka : Quarkus, Micronaut, MassTransit et KafkaFlow** entrent dans la carte des flux, avec leurs groupes de lecture.
- **Contrats comparés entre dépôts.** Le dossier d'application et l'audit de chaque dépôt signalent un appel HTTP ou gRPC, ou un message, qui ne correspond plus à ce que l'autre dépôt attend : chemin, verbe, champ, type, en Java, C# et Python, avec Avro et protobuf. Rien n'est signalé si un des deux côtés n'a pas été lu ; le dossier le dit. Un écart s'accepte avec `subject: contracts`. Voir `docs/coherence-multi-depots.md`.
- **DAT : les schémas C4 de l'équipe sont repris.** Ceux écrits en Mermaid ou en C4-PlantUML dans la documentation figurent au chapitre 5, avec leur source et leurs descriptions.
- **Spécifications : le score de l'audit suit la règle de l'audit.** Sous le seuil de couverture, elles écrivent « score non significatif » au lieu d'un chiffre.
- **Cas d'usage nommés par une action.** « Lancer « audit » (POST /api/audit/start) » au lieu de la route seule ; la description d'un outil MCP est lue même sur plusieurs lignes, et coupée à la première phrase.
- **Schéma Docker Compose lisible.** Un cadre par fichier ; les tâches ponctuelles, les outils de construction et les piles de démonstration ou de CI quittent le schéma et restent dans le tableau.
- **DEX : la colonne « Valeur » dit une valeur** : par défaut, d'exemple, vide ou à fournir, au lieu de répéter l'origine.
- **Documents transverses : les échanges .NET entre dépôts sont lus.** Le dossier d'application et la vue système relient les clients et serveurs gRPC, les messages typés d'un bus (MassTransit, NServiceBus, Rebus, EasyNetQ) et les routes des passerelles Ocelot et YARP. Une adresse `http://localhost:5052` désigne le seul dépôt qui écoute sur ce port. Le gRPC Java, Kotlin, Python et Go et les clients HTTP Micronaut sont lus aussi. Un même message déclaré sous deux espaces de noms est signalé. Voir `docs/coherence-multi-depots.md`.
- **Dossier d'application : « En bref » et tableaux.** Tant que le récit n'est pas écrit, le dossier s'ouvre sur la taille, l'entrée probable, le point le plus sensible et les écarts graves. Un tableau dit qui s'adresse à qui, un autre ce que touche chaque arrêt. Une messagerie configurée dont aucun message n'a pu être relié est signalée.
- **Événements d'un bus .NET.** MassTransit, NServiceBus, Rebus ou un bus maison (`IIntegrationEventHandler`) : le DAA dit qui publie et qui reçoit chaque événement, le DAT le compte dans le rôle du service, et chaque événement reçu devient un cas d'usage. Un événement traité dans le même processus (MediatR) n'est pas un échange.
- **Méthodes gRPC, projets `.slnx` et Aspire, espaces de travail uv et npm.** Un projet `AppHost`, une bibliothèque ou un projet de tests n'est plus compté comme une application.
- **DEX : migrations de schéma** (Entity Framework, Flyway, Liquibase, Alembic), bases et brokers par application, noms des variables des fichiers `.env` (la valeur d'exemple d'un `.env.example` est montrée, jamais celle d'un `.env` ni d'un secret), et signaux déjà émis.
- **Tables Python lues avec leurs colonnes** : SQLAlchemy, SQLModel et Django, avec types, clés, liens, index et jointures. Une table qui ne peut pas être lue reste nommée comme telle. Les migrations Alembic et Django ne sont pas rejouées ; leur présence est dite.
- **Chartes Helm rendues, sans Helm ni réseau.** Chaque charte est rendue avec ses valeurs par défaut, puis avec chaque fichier de valeurs d'environnement. Le DAT, le DEX et l'audit y lisent charges, sondes, ressources et exposition ; quand l'exploitation est décrite, elle seule est jugée. Un gabarit non rendu et une dépendance absente du dépôt sont nommés.
- **Inclusions GitLab d'un autre projet** (`include: project:`) : lues quand ce projet est cloné à côté du dépôt, dans la version demandée par `ref`. La preuve dit de quel projet elle vient. Sinon, l'inclusion reste « non lue ».
- **Routes YARP écrites en C#** (`RouteConfig`, `ClusterConfig`, `MapForwarder`) : le dossier d'application et la vue système les relient. Une adresse calculée par le code est signalée.
- **Preuves de conformité lues dans le dépôt.** L'audit sait conclure « conforme » pour 14 exigences de plus : domaine, injection, erreurs, validation et format des API, migrations, chaîne de livraison, sondes et ressources Kubernetes, tests. Chaque critère doit être prouvé par un emplacement cité ; un seul critère non lu, et l'exigence reste « non vérifiable ». La conclusion reste à confirmer en revue ; la contester la retire.
- **Ces preuves se lisent en Java, en C# et en partie en Python, avec GitHub Actions ou GitLab CI.** Dans un dépôt à plusieurs langages, chaque critère doit être prouvé dans chacun. Une inclusion GitLab non lue, une tâche manuelle ou qui peut échouer ne prouvent rien.
- **Une exigence non vérifiable dit où elle en est** : ce qui est prouvé, ce qui manque et pourquoi. Pour 20 autres exigences, qui demandent un jugement, l'audit cite les éléments favorables sans conclure. Le rapport Word et `get_audit_plan` (`read_so_far`) les reprennent.
- **Mots de passe par défaut** (`SEC-002`) : `${DB_PASSWORD:petclinic}` et ses équivalents en C#, Python et JavaScript donnent un constat et sont masqués. Ils ne comptent pas dans `--fail-on-secrets`.
- **Règles de plus** : vérification des certificats TLS désactivée (`TLS-001`), requête SQL assemblée avec une valeur (`SQL-001`, observation), Console dans un service .NET (`DOTNET-006`), CORS ouvert en Python et Node (`CORS-001`), appels Python sans délai, désérialisation, `create_all` et mode debug (`PY-001` à `PY-004`), schéma modifié au démarrage en Node (`NODE-001`), protection d'Angular contournée (`FE-H03`, observation).
- **Corpus annoté** : chaque règle a au moins un vrai cas et un cas à ignorer (`tests/fixtures/regles-corpus.yml`). La CI refuse un oubli ou une fausse alerte de plus, et une règle sans cas.
- **Fin de dérogation dans le portail d'audit** : un champ date accompagne la décision « Dérogation ».
- **Tables créées par le code** (`SQL-002`) : un `CREATE TABLE` envoyé en JDBC ou en ADO.NET donne un constat sur STD-010, et le DAA nomme la table. Flink SQL et les migrations écrites en code sont écartés.
- **Tâches répétées Java** (`ScheduledExecutorService`) : lues comme les `@Scheduled`, dans les spécifications, le DAA, le DAT et le DEX.
- **Systèmes externes nommés par la configuration.** Le DAA cite les adresses publiques de `application*.yml` et `appsettings*.json`.
- **Trivy : les secrets trouvés entrent dans l'audit** (STD-019), sans leur valeur, et comptent dans `--fail-on-secrets`. Une valeur de développement suit `SEC-002`. Un secret déjà donné par une autre règle ou un autre scanner n'est pas répété.
- **Trivy : ce qui n'a pas été examiné est dit** dans les limites : dépendances sans version connue, projet .NET, Gradle ou npm sans verrou, réglages du dépôt (`.trivyignore`, `trivy.yaml`).

### Modifié
- **DAA : la supervision tient en une page.** Métriques, KPI, indicateurs et métriques métier passent dans une annexe.
- **DAT : un chapitre n'est compté couvert que s'il a un contenu propre**, et l'annexe A nomme les autres. Le nombre affiché baisse sur la plupart des dépôts ; le statut suit la même règle.
- **Spécifications : les cas d'usage sont choisis par importance métier.** Écritures et événements d'abord, connexion et diagnostic à la fin ; deux versions d'une route n'en font qu'un.
- **« Indice à vérifier » au lieu de « partiellement conforme »** tant que l'outil est seul à le dire. Les codes JSON, le score et le verdict du CAT ne changent pas.
- **Gravité des risques** : jamais au-dessus du plus grave des constats liés. Un secret qui n'est que dans une documentation, un test ou un exemple passe en gravité moyenne.
- **Trivy : une erreur de configuration n'est plus une faille de dépendance ni une « alerte SAST ».** Droits du conteneur : STD-021 ; secret passé à l'image : STD-019 ; ressources : STD-018 ; HEALTHCHECK : STD-024 ; Terraform et autres : STD-020. Les points de gravité faible forment une observation, sans effet sur le statut. Une image de développement n'est pas jugée.
- **Vue système** : chaque lien porte sa preuve (`evidence` dans le JSON, colonne dans les tableaux), les appels d'une même source se regroupent dans le graphe, et les colonnes toujours vides disparaissent. Le chiffre « liens Kafka » devient « appels » et « liens par message ».
- **Carte Kafka** : un constat identique sur plusieurs topics tient en une ligne.
- **Un GO CAT demande une personne.** Une exigence bloquante déclarée conforme par l'outil et non confirmée en revue donne « GO SOUS RÉSERVE CAT ».
- **Une dérogation sans date de fin laisse une réserve** sur le verdict CAT. Les dérogations expirées sont signalées.
- **Une présence n'est plus un écart.** Un client HTTP, un traitement planifié ou asynchrone, un échange de fichiers, un appel à un LLM ou un `[AllowAnonymous]` (nouvelle règle `DOTNET-005`) donne une observation à vérifier. L'exigence reste « non vérifiable » ; ni le score, ni le verdict, ni le plan ne changent. Le nombre d'exigences évaluées peut donc baisser d'une version à l'autre.
- **Contester un constat automatique libère son exigence.** Quand tous les constats qui la motivaient sont contestés, elle redevient « non vérifiable », jamais « conforme ». Revenir sur la contestation rétablit l'écart.
- **Pas de Go sans exigence bloquante.** Un référentiel ou un filtre qui n'en contient aucune donne « NON STATUABLE CAT » au lieu de « GO CAT ».
- **Plus de secrets détectés** : `--fail-on-secrets` peut échouer sur un dépôt qui passait.
- **Spécifications, DAA, DAT et DEX en français.** Accords (« 1 fichier », « 3 fichiers »), libellés à la place des codes internes, phrases à la place des tableaux vides. Un script qui cherche l'ancien texte est à revoir ; les JSON gardent leurs codes.
- **DAT : le rôle d'un bloc est lu dans le code** : routes, entités, messages, appels. Le niveau 3 montre les bibliothèques partagées et leurs utilisateurs, ou n'est pas dessiné.
- **DAA : un échange par ligne** (publié par, reçu par), règles réunies par classe, composants comptés sans les projets de tests.
- **Une valeur de développement est un mot de passe par défaut** (`dev-only-mcp-token`, `probe-test-token`) : `SEC-002` au lieu de `SEC-001`, donc hors `--fail-on-secrets`. Elle reste masquée.
- **Paramétrage des clients Kafka** : une même liste de valeurs par défaut n'est écrite qu'une fois.

### Corrigé
- **DAT : la boîte « Passerelle Ingress / IdP OIDC » n'est plus dessinée d'office.** Un point d'entrée ou un fournisseur d'identité figure au schéma seulement s'il est lu dans le dépôt.
- **Contrôle de santé : une route servie sous `IsDevelopment()` ne compte plus.** Le DEX et le DAA disent « en développement seulement », et le DAA propose de la servir en production.
- **Ordre des étapes d'un cas d'usage.** Les appels suivent l'ordre d'exécution : une commande MediatR enveloppée passe par le traitement de l'enveloppe avant le sien.
- **STD-034 n'est plus « conforme » quand une base ou un composant n'a pas de version fixée** ; il est nommé.
- **Audit, schéma des conteneurs :** le POM parent, l'AppHost et un pilote de base laissé sans usage ne sont plus dessinés comme des utilisateurs de la base.
- **Preuves décalées d'une ou deux lignes** pour des appels précédés d'un commentaire.
- **Application rangée à la racine d'un dépôt cloné dans `src` :** elle porte le nom du projet dans tous les documents.
- **Mission IA : un sujet accepté au second essai n'est plus listé « mis de côté »** dans `mission.md`.
- **Mission IA : une réponse coupée par la limite de sortie du modèle** fait revenir les mêmes sujets par plus petits lots, sans user d'essai, et sa consommation est comptée.
- **Kafka : des producteurs et des consommateurs manquaient au graphe sans être signalés.** Sont lus maintenant : `@KafkaListener` posé sur une classe ou par partitions, en-tête `KafkaHeaders.TOPIC`, topic par défaut, `StreamBridge`, constantes de Kafka Streams, `global using Confluent.Kafka`, champs et variables C#, collections `["a", "b"]`, variables Python. La clé de configuration n'a plus besoin de contenir « topic », et une valeur de profil ne rend plus le nom ambigu. Un binding RabbitMQ n'est plus pris pour un topic.
- **Dossier d'application : routes perdues quand le projet est rangé dans un sous-dossier du dépôt**, comme `Ordering/Ordering.API`. Le code récepteur d'un appel n'était pas donné.
- **Trivy : un dépôt Maven qui refuse une requête (429, réseau fermé) faisait perdre toute l'analyse.** Elle est relancée sans accès à ces dépôts, et les limites le disent.
- **Scanners : une ligne contenant un secret entre guillemets pouvait rendre la sortie JSON illisible**, et tous les résultats disparaissaient sans message. Le masquage se fait maintenant valeur par valeur.
- **gitleaks et trufflehog : la preuve d'un secret reprenait la ligne du fichier**, donc la valeur quand sa forme n'était pas connue de l'outil. Elle s'arrête maintenant avant la valeur.
- **Faille d'une dépendance** : la preuve mène au paquet lui-même dans `pom.xml` et `package-lock.json`, pas à la première ligne au nom proche.
- **DAT : routes comptées au-delà de 80.** Le compte s'arrêtait là, mêlait routes, outils MCP et services voisins, et un service pouvait paraître vide.
- **Briques attribuées à la mauvaise application** : FastAPI d'un service rangé dans le dépôt, Kafka lu dans le nom ou les liens d'un `package.json`.
- **Contradictions entre documents** : le DAT cite le SBOM et la signature lus dans la CI, le DEX demande le Java de l'image livrée, `/health/live` compte comme route de santé.
- **DAA : un cycle est donné comme un groupe**, pas comme un chemin fléché, et `/api/**` n'est plus un domaine.
- **Objet de l'application** : le paragraphe rédigé qui suit une devise ou une accroche du README est lu.
- **Clients Kafka** : réglages posés par une classe utilitaire, adresse locale qu'une variable d'environnement Spring remplace.
- **`@Autowired` seul sur sa ligne, au-dessus d'un constructeur ou d'une méthode**, n'est plus une injection sur champ.
- **Conteneur d'essai générique** (`new GenericContainer<>("postgres:…")`) reconnu comme moteur réel.
- **Compose** : `build: !reset null` et `${IMAGE:-nom:version}` sont compris.
- **Dépôt .NET sans solution** : ses projets de contrat, de domaine et de tests étaient comptés comme des services, et les liens vers le vrai service se perdaient.
- **Une origine CORS ou une adresse de redirection n'est plus prise pour un appel**, et l'émetteur de jetons n'est plus un service dont chaque appel échoue à l'arrêt.
- **Kafka Streams** n'est plus signalé « sans groupe » : son `application.id` en tient lieu.
- **Clé étrangère entre dépôts** : la preuve citée est celle du même moteur de base.
- **`analyze` s'arrêtait sur son propre masque** (`SECRET_EXPOSURE_BLOCKED`) quand un mot de passe de client Kafka était affiché `•••`. Un secret placé juste après un masque dans une page est maintenant vu.
- **DAT : authentification et rôles annoncés sur de simples mots** (« security », « policy »…). Seuls comptent les composants, règles et rôles lus dans le code ; une phrase de SECURITY.md ou du README qui dit l'absence d'authentification est citée.
- **Relire son propre topic de stockage** (`assign` et `seek`, sans validation) n'est plus une boucle Kafka, ni une lecture sans file de rejets.
- **`Dockerfile.dockerignore` n'est plus lu comme un Dockerfile**, et une image de développement (`Dockerfile.dev-backend`) n'est plus jugée comme une image livrée.
- **Fausses alertes de secrets** : variable citée entre accents graves, `$$VAR` de Compose, `%s` d'un `printf`, réglage d'exemple en commentaire, composant `<Token>` d'une page.
- **Python et TypeScript : les erreurs ignorées et le code trop complexe ou trop long étaient lus, puis perdus** avant la matrice de conformité.
- **L'export de la fiche de revue effaçait la date de fin des dérogations.**
- **Secrets : `XXXXXXX`, les fichiers de traduction, une phrase, une expression de code et une constante de code qui nomme un champ** ne sont plus des alertes.
- **Fausses alertes de secrets, suite** : valeurs à remplir, références, textes de documentation, badges, gabarits d'adresse, couple de clés d'exemple d'AWS, autres dossiers de tests et de traductions. Sur 19 dépôts publics, `SEC-001` passe de 2 250 à 1 248 alertes. Un mot de passe dans une adresse de repli (`${DB_URL:-postgres://…}`) est un mot de passe par défaut (`SEC-002`).
- **Secret écrit dans une variable typée** (`password: str = "…"`, `: string =`, `: &str =`) : il passait inaperçu.
- **`sftp://` était signalé comme un transport non chiffré.**
- **Une dérogation expirée ou un constat contesté** faussait le nombre de constats élevés dans la tendance.
- **Audit d'une URL ou d'une branche (`--ref`) : tous les constats étaient perdus sans le dire.** Il ne restait que les points conformes, avec 100/100 dans `audit-results.json`. Les preuves sont maintenant relues dans une copie au bon commit, et un indice sans preuve relisible est signalé dans les limites.
- **Un lien symbolique cassé ou en boucle arrêtait l'audit.**
- **Secrets non détectés et non masqués** quand la clé porte un préfixe (`POSTGRES_PASSWORD`, `dbPassword`), est entre guillemets (JSON) ou en XML, et jetons Stripe, Slack, GitLab et Google. Les noms (`existingSecret`), libellés et expressions de code (`input.password?.trim()`) ne sont plus pris pour des secrets.
- **Règles aveugles** : Actuator ouvert dans un YAML en arbre, CSRF désactivé en écriture lambda, image sans version dans une étape nommée, `USER root`, manifeste Kubernetes incomplet à côté d'un manifeste complet, `runAsNonRoot: false`.
- **Fausses alertes** : code en commentaire, projets de tests .NET (`Orders.UnitTests`), `permitAll` sur une seule route, `FROM scratch` et étapes précédentes, images non root par défaut, propriété `Result` qui n'est pas une tâche, mot « email » dans un message, `innerHTML` constant, migrations Entity Framework, accesseurs comptés comme des méthodes. `Contest.java` et `latest.ts` ne sont plus pris pour des tests.
- **Le plafond de maturité suit la revue** : un constat critique contesté ne plafonne plus, une dérogation expirée ne protège plus.
- **Routes fausses en C# et en Python.** Le préfixe d'un `MapGroup`, d'une route conventionnelle MVC, d'un `APIRouter` ou d'un `include_router` était perdu, même posé dans un autre fichier : `/{id}` redevient `/api/orders/{id}`, avec le vrai traitement, son contrôle d'accès, ses appels et ses entités.
- **Faits faux dans les documents** : scénario et droits identiques pour toutes les routes, accès « authentifié » sur une route anonyme, `GetBasket` compté comme une écriture, relation Entity Framework en lecture seule perdue, cache dit mesuré par une métrique HTTP, durée de vie d'un jeton masquée comme un secret, titre coupé par le masquage (`reset-password : …`).

---

## [0.9.1] — 2026-12-31

Tag posé sur `main` alors que le code annonçait déjà 0.10.0 : le contrôle de version a arrêté la publication de l'image Docker 0.9.1. Le contenu est celui de la section 0.10.0 ci-dessus, sans la sécurité du serveur MCP en HTTP ni le profil `strict-read-only`.

---

## [0.9.0] — 2026-12-29

### Ajouté
- **Icône de la suite Argos** dans le Studio, la galerie des livrables, le site et le README.
- **Croisement Kafka versé à l'audit sans fichier.** `import_kafka_crosscheck` reçoit le résultat de `kafka_topology_crosscheck` tel quel (`crosscheck`) ou par fichier (`crosscheck_path`), l'un des deux, et `export_sheet=true` exporte la fiche de revue avec les constats qu'il vient de poser, quelle que soit leur sévérité. Nouveau prompt `kafka-crosscheck-audit` qui enchaîne amorce, croisement et fiche.
- **Des recommandations du DAA aux exigences mesurées.** `myarchitec supervision-candidates` (ou `propose_nfr_candidates(supervision=true)`) met les recommandations de supervision sous la forme que Kex sait mesurer, dans un brouillon commenté par composant. Aucun seuil n'est proposé : l'équipe trie, chiffre et recopie dans `argos-supervision.yaml`. Ce que Kex ne sait pas lire est listé avec sa raison. `daa-knowledge.json` passe au schéma `1.7` (clé `key` des indicateurs). Voir `docs/supervision-manifest.md`.
- **Vues des projets.** Quand les projets sont nombreux, le Studio (onglets Projets et Portefeuille SI) et la page d'accueil d'un portefeuille les organisent par répertoires, en gardant l'arborescence analysée, par langage principal, par socle technique, par application ou par verdict. Chaque groupe se replie sur son bilan : nombre de projets, score moyen, NO-GO, constats critiques, reste à instruire. L'onglet Projets s'affiche en cartes ou en liste, filtre par langage et garde la vue choisie, aussi dans l'adresse de la page. Voir `docs/parcours-utilisation.md`.
- L'inventaire reconnaît PHP, Ruby, Rust, Scala, Swift, Dart, C/C++ et COBOL.
- **Cohérence entre dépôts.** Le dossier d'application compare les versions de chaque dépôt à une cible déclarée (`myarchitec.coherence.yml`) ou à celle de la majorité, et signale les bases partagées, les clés étrangères entre dépôts et les appels en boucle, avec leurs preuves. Un écart s'accepte avec un motif et une date de revue. Pas de note globale ; ni le score ni le verdict CAT ne changent. Voir `docs/coherence-multi-depots.md`.
- **Liens RabbitMQ entre dépôts** dans la vue système et le dossier d'application, et appels HTTP dont l'adresse est assemblée dans le code.
- **DAA : une phrase à retenir par tableau.** Une fois le DAA généré, le plan de lecture donne ses tableaux de trois lignes ou plus ; le LLM dit en une phrase ce que chacun montre (lecture `takeaway`). La phrase cite le code et disparaît dès que son tableau change. Sans elle, le DAA ne change pas. `daa-knowledge.json` passe au schéma `1.6` (clé `tables`).
- **Dossier d'application : « Si un dépôt s'arrête ».** Pour chaque dépôt : qui l'appelle, qui ne reçoit plus ses messages, qui est touché par ricochet, et le repli ou le disjoncteur lu autour des appels. Les lectures du LLM sur chaque échange y sont reprises. `get_story_brief` donne la même matière dans `if_stopped`.
- **DAT : la lecture du code étoffe aussi les chapitres 1, 2, 5, 8, 10, 11 et 12.** Objet et usages, contraintes imposées par le code, échanges et données de chaque bloc, règles communes (persistance, erreurs, résilience, configuration…), scénarios de qualité, points d'attention et vocabulaire métier. Trois natures de lecture s'ajoutent : `constraint`, `concept` et `quality` ; le plan demande enfin `data` et `risk`.
- **Un DAT dit s'il a été produit sans lire le code.** Un encadré en tête nomme les chapitres et les blocs non lus. `generate_dat` le rend dans `reading` et donne l'étape suivante à l'agent.
- `myarchitec setup` installe les 14 compétences ; les 6 transverses, dont `project-dossiers`, manquaient.
- **Client Antigravity** (`setup --client antigravity`, et onglet du Studio) : configuration et compétences dans `.agents/`, seul dossier de projet que lit Antigravity. Les instructions de tous les clients et celles des serveurs MCP décrivent désormais la lecture du code avant la génération des dossiers.
- **DAT : la lecture du code remplit les chapitres d'architecture.** Le LLM y écrit la responsabilité de chaque bloc (§ 5), les systèmes externes avec ce qui est échangé et l'effet d'une panne (§ 3 et schémas C4), la stratégie (§ 4), deux ou trois scénarios de bout en bout (§ 6) et des ADR proposées, à confirmer (§ 9). Un système ou un bloc absent du code cité est refusé. Sans lecture, le DAT ne change pas.
- **DAT : gabarits Helm, questions préparées et contre-lecture.** Le LLM lit les gabarits que l'outil ne rend pas et dit ce qui les sépare de Docker Compose (§ 7). Il propose une réponse aux questions ouvertes que le code éclaire, à valider dans le DAT, `questions.md` ou le Studio ; la question reste ouverte. Il relit enfin des phrases du DAT et du DAA contre le code cité et signale les contradictions (§ 11.1), qui disparaissent une fois la phrase corrigée.
- **DAA : supervision applicative complétée par des recommandations.** Le chapitre lit aussi le contrôle de santé, les journaux structurés, les traces, les sondes, les alertes et les tableaux de bord. Il propose ensuite, sous des titres « recommandation », la mise en place dans l'ordre, les KPI métier et de service, les indicateurs à suivre et les métriques métier à ajouter. Aucun seuil n'est inventé. `daa-knowledge.json` passe au schéma `1.5` (clé `supervision_advice`).
- **Cas d'usage par intention et glossaire.** L'agent réunit les routes qui servent un même but (« Inscrire un propriétaire ») par une lecture `usecase`, et définit les mots du métier par une lecture `term`. Les spécifications en tirent leurs cas d'usage, leur glossaire et le nom des domaines. `/vets` et `/vets.html` forment un seul domaine.
- **Brouillons de procédures et de fiches d'incident dans le DEX.** Les lectures `procedure` et `incident` partent des manifestes. Une commande qui vise une ressource absente du manifeste est refusée. Un brouillon ne compte pas dans la note ; `brouillons-dex.yml` permet à une personne de l'adopter.
- **Exigences proposées « sans objet ».** `record_examination` accepte `not_applicable` quand aucun des textes cherchés n'existe dans le dépôt et que le référentiel ne l'impose pas à toute application. Une personne confirme.
- **Instruction de l'audit par le LLM.** `get_audit_plan` donne chaque constat automatique avec le code à relire et ce qui le contredirait, et chaque exigence sans preuve avec ses critères. `record_examination` enregistre l'avis : confirmé, nuancé ou écarté, avec l'effet et la correction dans ce code. Une contre-lecture est obligatoire pour un constat élevé ou critique ; l'outil fait lui-même les recherches. Le rapport dit quelle part des constats a été relue. Ni score, ni criticité, ni verdict ne changent : une personne tranche. Voir `docs/instruction-audit.md`.
- **Lecture du code par le LLM, reprise dans tous les documents.** `get_reading_plan` dit à l'agent quoi lire, `search_code` l'aide à suivre un appel, `record_code_notes` enregistre ce qu'il a compris si la citation est exacte. Le DAA, le DAT, le DEX, l'audit, la synthèse et les spécifications reprennent ces lectures, signalées comme interprétation à valider. `myarchitec code-notes` affiche le plan, importe des lectures et enregistre la validation humaine. Sans lecture, les documents restent les mêmes. Voir `docs/lecture-du-code.md`.
- **Contrôle de l'usage du LLM.** Les piles Docker avec Kex plafonnent les jetons par jour et par demande (`KEX_DAILY_TOKEN_LIMIT`, `KEX_TASK_TOKEN_LIMIT`), et le Studio montre la consommation du jour. `get_reading_plan` accepte un budget de lecture, `quick`, `standard` ou `full`, et dit ce qu'il laisse de côté ; le défaut, `standard`, borne la lecture à 3 000 lignes. `usage-llm.md` donne les lectures, les refus et les modèles, par document. Voir `docs/lecture-du-code.md`.
- **Moins de jetons pour le même résultat.** `get_reading_plan` rapproche les lectures d'un même fichier (`read_once`) et sait ne rendre que celles dont le code a changé (`changed_only`). Les contrats des outils MCP sont allégés, et les piles Docker avec Kex n'exposent plus que le nouveau toolset `essential` ; `MYARCHITEC_TOOLSETS=all` rend les 70 outils.
- **Récit de l'application en tête des documents.** Une fois le code lu, l'agent rédige ce que fait l'application, ses parcours de bout en bout, ses notions, ses choix, ses fragilités et ce qu'il faut savoir avant de la modifier (`get_story_brief`, `record_application_story`). Le DAA s'ouvre sur ces chapitres et garde les inventaires en référence ; le DAT, le DEX, l'audit, les spécifications et la synthèse reprennent les chapitres qui les concernent. Le texte est en phrases, les listes sont refusées, et chaque paragraphe cite ses preuves.
- **Dossier d'application pour plusieurs dépôts** (`generate_application_dossier`, et `analyze` sur un dossier de dépôts) : les dépôts qui échangent par HTTP, Kafka ou une base commune sont réunis, avec le rôle de chacun, leurs échanges et le code des deux côtés. Le plan de lecture demande d'expliquer chaque échange. Le DAA de chaque projet dit sa place dans l'ensemble. `myarchitec.applications.yml` corrige le regroupement.
- Une clé étrangère vers une table créée par un autre dépôt est reconnue comme un partage de base.
- `read_source_slice` lit jusqu'à 600 lignes par appel (200 par défaut).
- **Docker Compose préréglé sur OpenRouter** (`docker-compose.openrouter.yml`) : MyArchitec et l'agent Kex raccordés, seule la clé `OPENROUTER_API_KEY` est à fournir.
- **Kex-anHarness dans le Studio** : l'onglet Intégrations donne les étapes, teste la connexion et propose les compétences à Kex.
- **Skill `project-dossiers`** : produire et contrôler le DAA, le DAT et le DEX d'un projet (14 skills au total).
- `get_review_queue` accepte `limit` et `cursor`, `get_audit_summary` rend `score`, `score_label` et `coverage_pct`.
- Pile Kex : vues des résultats et relais des livrables activés par défaut, `MYARCHITEC_TOOLSETS` pour restreindre les outils.

### Modifié
- **Résultats d'outils MCP sans indentation.** Le texte rendu par les quatre serveurs ne porte plus la mise en page du SDK : même contenu, moins de jetons, et un agent qui plafonne la taille des résultats en coupe moins.
- **MyArchitec s'appelle désormais Argos Architect** (code `AS-ARC`) dans le Studio, les documents produits, la documentation et le site. Kafka SQL Explorer devient Argos Explorer et Kex devient Argos Supervisor. Rien à changer dans une installation : le paquet et la commande `myarchitec`, les images, les variables, les fichiers et les noms d'outils MCP restent les mêmes. Le nom du générateur écrit dans `dat-knowledge.json` et les exports CALM suit le nouveau nom.
- **`myarchitec ui` écoute par défaut sur 8096.** 8095 est le port du dépôt de manifestes d'ARGOS : les deux ne pouvaient pas tourner ensemble. `--port 8095` rend l'ancien comportement.
- **Figures d'audit redessinées**, avec un titre qui dit le résultat. La conformité montre une case par exigence et remplace la jauge, le radar et les barres. La feuille de route donne l'action, puis une fourchette d'effort sur une échelle commune. La matrice des risques porte des noms courts. Les points chauds sont classés par score de risque de dette, avec le détail de chaque fichier. L'état se lit aussi sans la couleur.
- **Tableau de bord d'audit : figures en HTML** à la place des images, adaptées au téléphone et au mode sombre. Toucher une action, un risque, un fichier ou un domaine en donne le détail.
- `maturity-gauge.png` et `domain-maturity-radar.png` ne sont plus produits ; les clés `maturity_gauge` et `domain_radar` disparaissent de `charts` dans le résultat de `generate_report`.
- La tendance entre audits en PNG n'a plus deux échelles sur un même graphique.
- **Analyse plus rapide, surtout sous Windows** : le dépôt n'est identifié qu'une fois par analyse, au lieu de plusieurs dizaines, et tous les documents décrivent ainsi le même commit.
- **Schémas redessinés.** Vues C4, contexte, conteneurs, dépendances et séquences partagent un même moteur et une même charte : une couleur par rôle, un trait pointillé pour ce qui est déduit, une légende limitée à ce qui est dessiné. Le préfixe commun des noms est retiré et annoncé, deux paquets de même nom gardent leur contexte, et un service utilisé par presque tous les autres est cité une fois au lieu d'être relié partout. Les cycles de dépendances ressortent en rouge.
- **Schémas vectoriels dans le tableau de bord**, lisibles en mode sombre et au zoom. `architecture_map` écrit un `.svg` à côté de chaque `.png`.
- **Police Inter livrée avec l'outil** (licence SIL OFL 1.1), dans les figures Word comme dans les pages HTML, sans appel réseau. Les textes des schémas d'architecture sont imprimés à 8 points au moins, et Word n'agrandit plus une petite figure.
- **Figures des spécifications redessinées** : couverture, carte fonctionnelle, accès, paysage technique et schémas Mermaid suivent la même charte. Le texte des liens est conservé, un grand schéma est partagé en plusieurs figures, et `specs-dashboard.html` les affiche en vectoriel.
- **Cartes Kafka redessinées** : noms entiers, sélection d'un élément qui met les autres en retrait, clavier, mode sombre et téléphone. `kafka-flow.html` contient le schéma, sans image séparée. Dans Word, un grand nombre de topics est réuni par famille.
- **Studio à la charte** : la couverture se lit sans la couleur et donne le nombre d'exigences par état, la tendance dit son résultat dans le titre, et le panneau « Flux Kafka » dessine le schéma.
- `system-landscape.html` a un mode sombre et s'adapte au téléphone.
- États vert, ambre et rouge remplacés par un trio distinguable par les personnes daltoniennes.

### Corrigé
- **Studio : textes et contrôles plus lisibles.** Le texte secondaire tombait à 4,34:1 sur les fonds alternés et le contour des champs et des boutons à 1,48:1. Ils passent à 4,5:1 et 3:1 au moins, en clair comme en sombre.
- **Un sous-dossier suivi d'un dépôt Git est audité seul.** `resolve_source` remplaçait le dossier demandé par la racine du dépôt : viser `monorepo/services/billing` auditait le monorepo entier, historique compris. `resolved_root` reste le dossier demandé et le nouveau champ `git_root` porte la racine. Les copies isolées extraient le sous-dossier au commit demandé ; hotspots, co-évolution et impact de commit lisent l'historique en `--relative` ; les liens de preuve gardent le chemin du sous-dossier dans le dépôt. Les fichiers `myarchitec.answers.yml` et `myarchitec.dex.yml` se lisent à la racine du dossier analysé.
- **Bornes basses des dépendances relevées : `mcp>=2.4.0`, `tree-sitter>=0.25.0`, `tree-sitter-c-sharp>=0.25.0`.** Sous les anciennes bornes, une installation passait et les résultats étaient faux sans erreur : un appelant C# par `?.` disparaissait de l'impact d'un commit, une grammaire était refusée au chargement. Un job de CI (`test-lowest`) installe désormais ces planchers.
- **Un fichier SARIF ou de croisement illisible est une erreur d'entrée.** Le code d'erreur nommé n'existait pas : l'import levait une `AttributeError` au lieu de rendre `INVALID_INPUT`.
- **Le test du README ne confond plus deux comptes égaux** (12 Resources, 12 Prompts) : il indexait par nombre.
- Studio : un projet rangé dans un sous-dossier d'un portefeuille (`equipe/projet`) n'apparaissait pas. Deux projets de même nom rangés dans des dossiers différents ne forment plus une fausse tendance.
- **Vue système et dossier d'application donnent les mêmes liens HTTP.** La vue système lisait aussi les tests et ignorait les relais `lb://` ; le dossier d'application perdait les dépôts sans manifeste (Go, par exemple).
- **Base partagée signalée à tort** quand deux services ont une base du même nom sur deux serveurs. Les adresses Oracle et SQL Server sont désormais lues.
- Dossier d'application : une base relationnelle dont seul le pilote figure dans les dépendances n'est plus annoncée comme employée. Le dossier dit qu'elle est déclarée, sans accès lu. Le schéma C4 des conteneurs du DAT ne relie plus un tel service à la base.
- Contrats des outils MCP : les titres automatiques des paramètres, de retour avec `mcp` 2.3.0, sont de nouveau retirés.
- **Export PDF dans les conteneurs.** Le pré-audit isolé (`--convert-pdf`) ne rendait aucun PDF et ne le disait pas : LibreOffice voulait écrire dans un dossier en lecture seule. Deux exports simultanés n'en rendaient parfois qu'un. Un PDF manquant est maintenant signalé, avec sa cause, dans la CLI et dans `limitations` de `run_pre_audit`.
- **Le sommaire du PDF porte ses numéros de page** ; il montrait « — » partout.
- `build_project_dossier` rend enfin les liens `/reports/` du rapport d'audit, PDF compris.
- **Piles Docker sous Linux : rien ne s'écrivait dans `audit-output`** quand Docker créait lui-même le dossier. Une étape `myarchitec-output` le donne d'abord à l'utilisateur de l'image ; un dossier qui appartient à quelqu'un d'autre n'est pas touché, l'étape le signale.
- **L'agent lit la cause d'un échec de fichier** (« Accès refusé : /audit-output/evidence… ») au lieu de « Error executing tool run_pre_audit ».
- **Pile Kex : l'espace utilisateur (`/app`) répondait 500 à toute demande**, faute d'un dossier inscriptible.
- **Bases, brokers et frameworks fantômes** : un nom lu dans un test, la CI, la documentation, un commentaire ou une dépendance de portée test n'est plus pris pour une brique de l'application. « contredisent » ne donne plus Redis.
- **Vue des conteneurs : bases et brokers reliés au bon module.** Ils étaient tous rattachés au premier module, quel qu'il soit. Chacun est maintenant relié aux modules dont les fichiers le citent ; sans module identifié, il reste sans lien et le schéma le dit.
- Un dossier qui contient un `pom.xml` et un `build.gradle` compte pour un seul module.
- Spécifications : un accès « À préciser » n'est plus dessiné en rouge comme un accès sans authentification.
- Studio : un indicateur à zéro s'affichait vide, et ceux du portefeuille n'avaient pas de mise en forme.
- Cartes Kafka : un nom lu dans le code est échappé dans le panneau de détail et dans la trace.
- Le DAT ne déborde plus de l'écran d'un téléphone.
- La vue système ne trouvait pas un appel HTTP quand le service ne porte pas le nom de son dépôt (`http://orders-service` pour le dépôt `shop-orders`). `spring.application.name` est maintenant lu.
- **`kex-probe` échouait toujours contre un vrai Kex** : elle lit maintenant la connexion déclarée, et signale les outils de décision non gouvernés, les compétences en attente et l'étape suivante.
- **Pile Kex : `set_human_review` était laissé au modèle**, qui pouvait déroger seul à une exigence ; il attend désormais une approbation.
- `get_audit_summary` donnait un score chiffré quand la file de revue le disait N/S.

---

## [0.8.1] — 2026-12-23

### Ajouté
- **Kendo UI et sa licence commerciale** : Kendo UI for Angular, React, Vue et jQuery, Telerik UI for ASP.NET Core, MVC et JSP, lus dans npm, NuGet, Maven, un CDN ou un fichier copié. L'audit, le DAA, le DAT et le DEX donnent la version, rappellent la licence par développeur et signalent une clé présente dans le dossier, sans la citer. Le DAT pose la question `application.licences`. Kendo UI Core et les thèmes, libres, ne sont pas comptés comme commerciaux.
- **AngularJS** (1.x) : détecté via npm, Bower, WebJars, NuGet, CDN ou fichier copié, et classé hors support depuis le 2021-12-31.
- **Dossier multi-dépôts : tous les documents de chaque projet.** `analyze` produit l'audit, le DAA, le DAT et le DEX de chaque projet trouvé, à la racine ou dans un sous-dossier, dans `projets/<chemin>`, en plus des vues transverses Kafka et système. `index.html` réunit tous les liens. Un projet en échec est signalé et n'arrête pas les autres. Aussi dans le Studio.
- **Versions et fin de support** dans le DAA et le DAT : langages, frameworks, bases et brokers principaux, avec version, LTS, fin de support, support étendu et preuve. Dates d'endoflife.date embarquées, sans appel réseau.
- **« Quoi de neuf »** (`quoi-de-neuf.docx`, `.md`) : ce qui a changé depuis le dossier précédent (verdict, exigences, constats, versions, points d'entrée, tables, déploiement, questions). Résumé en une phrase dans la synthèse. `--previous DOSSIER` compare à un dossier rangé ailleurs.
- **Réponses saisies dans le Studio** : l'onglet « Questions et réponses » d'un projet écrit dans `myarchitec.answers.yml` sans toucher au reste du fichier.
- **Dossier d'exploitation** (`myarchitec dex`, outil MCP `generate_dex`) en HTML, Word, Markdown et JSON, selon la structure du standard DEX-STD-001. Il réunit ce que le dépôt établit, avec preuves, et ce que l'équipe déclare dans `myarchitec.dex.yml` ; le reste est marqué « à renseigner ». Note sur 100, points bloquants et `--fail-on-blocking` pour la CI. Produit aussi par `myarchitec analyze` et le Studio. Voir [`docs/dossier-exploitation.md`](docs/dossier-exploitation.md).
- **DAT en Word** (`dat.docx`) : tout le contenu de `dat.md`, avec les diagrammes C4 et de déploiement en images à taille d'impression. Lié depuis `dat.html`, le Studio et `dossier-index.md`.
- **Graphe producteurs / consommateurs dans `kafka-landscape.docx`**. Un grand graphe est partagé en plusieurs figures ; au-delà de 60 topics, le document dit combien ne sont pas dessinés.
- **Vue système en Word et en HTML** (`system-landscape.docx`, `system-landscape.html`), avec graphe des dépendances, produite par défaut et accessible depuis le Studio.
- Constat `SL-KAFKA-UNREAD` : un dépôt dont les flux Kafka n'ont pas pu être lus est signalé.
- **Chapitre « Supervision » dans le DAA** : chaque métrique écrite dans le code (nom, nom Prometheus, type, description, étiquettes, preuve), les ensembles apportés par des librairies comme Spring Boot Actuator, et ce qui manque : application sans métrique, métriques non collectées, `@Timed` sans aspect, traitements non mesurés. `daa-knowledge.json` passe au schéma `1.2` (clés `metrics` et `support`).
- Question ouverte `exploitation.metriques`, posée quand une application n'a pas de métrique spécifique ou de collecte lue.
- **Appels entre services** dans le DAA, le DAT et le DEX, avec la preuve de chaque appel : `http://service`, `lb://service`, `@FeignClient`.
- **Contrôle des contradictions entre livrables** : `validate-dossier` compare la version du code, les cycles, les appels entre services et le déploiement dans l'audit, le DAA, le DAT et le DEX. `dossier-index.md` liste les écarts.
- Les cycles de dépendances pré-évaluent STD-001, avec les imports en preuve (règles `DEP-CYCLE-MODULE` et `DEP-CYCLE-PACKAGE`).
- **DEX : « À compléter avant la production »** ouvre le dossier avec une dizaine de points, les bloquants d'abord, et la clé à remplir. Les autres champs vides quittent le texte pour l'annexe D.
- **Audit : impact, correction et exemple propres à chaque règle**, à la place d'un texte commun à tous les constats automatiques.
- **Audit : risques et plan de remédiation préremplis** à partir des constats automatiques, sans LLM, avec une charge indicative. Les propositions suivent la revue et cèdent la place aux saisies de l'auditeur. Schéma `audit-results` : champ facultatif `origin` sur les risques et les actions.
- **Paramétrage des clients Kafka et analyse critique** : réglages écrits avec preuve, valeurs par défaut de la bibliothèque, puis constats avec risque et recommandation. Présents dans `kafka-flow`, `kafka-landscape`, le rapport d'audit et le DAT (§ 8.1 et 8.2, schéma `1.3.0`). Java, Spring, Quarkus, .NET, Python et KafkaJS.
- Règles d'audit `KAFKA-010` à `KAFKA-012` : réglages à risque des producteurs, des consommateurs et de la sécurité.
- Word : le sommaire porte ses numéros de page dès la génération, si LibreOffice est installé.

### Modifié
- **Licence : passage d'Apache-2.0 à l'AGPL v3** (`AGPL-3.0-only`). Les versions publiées jusqu'à la 0.8.0 restent sous Apache-2.0.
- L'exigence d'audit STD-034 lit le même catalogue de dates : Java 11 est encore maintenu (Eclipse Temurin), Spring Boot 4.0 approche de sa fin de support. Des statuts peuvent changer sans modification du code.

### Corrigé
- **Version d'Angular** : la version installée vient du fichier de verrouillage (npm, Yarn, pnpm, Bun) ; `^15.2.0` n'est plus donné comme version. Même règle pour React, Vue et Next.js dans le tableau des versions. Un `package.json` avec BOM, une dépendance `peer` ou un catalogue pnpm sont lus. Angular 2 à 8 sont hors support au lieu d'« absents du catalogue ». Citer `@angular/core` dans un autre fichier JSON ne suffit plus à déclarer Angular.
- DAT, DAA, DEX et vue système : le contrôle des secrets lit le texte affiché par la page HTML, pas son encodage. Une variable citée entre guillemets (`password: "${DB_PWD}"`) ne bloque plus l'analyse. Un vrai secret bloque toujours, et l'erreur donne son type et la section, jamais la valeur.
- Masquage : un secret écrit après un `\n` dans une chaîne de code (`"\nsecret: …"`) est maintenant masqué dans les rapports.
- Vue système : un dépôt illisible (sans commit, vide…) n'arrête plus l'analyse des autres. Il est signalé par le constat `SL-REPO-UNREAD`.
- `analyze` reconnaît aussi un dossier de clones qui porte lui-même un `.git`, et des copies sans `.git` dont le projet est un niveau plus bas. En cas d'échec, l'erreur indique la cible détectée.
- `analyze` n'échoue plus avec « Placeholder(s) résiduel(s) » quand un dépôt contient des variables de déploiement `{{ VAR }}` (Jinja, Ansible, Helm) : elles sont restituées telles quelles. Le contrôle porte sur le template du DAT.
- `analyze` reconnaît un dossier multi-dépôts quand les dépôts Git sont rangés dans des sous-dossiers, ou quand un manifeste traîne à la racine.
- Paramétrage Kafka : une valeur `{{ VAR }}` est inconnue, comme `${VAR}`. Elle ne donne plus de constat « une seule adresse » ni « secret en clair ».
- Déploiement du site : un artefact introuvable est réessayé, et relancer le workflow n'échoue plus.
- Page Docker Hub : les commandes utilisaient `devdownin/myarchitect`, qui n'existe pas ; l'image est `compagnonsdudev/myarchitect`.
- DAT : chaque base était reliée aux quatre premiers conteneurs, qu'ils l'utilisent ou non. Un lien demande maintenant une preuve.
- DAT : « 0 cycle » était écrit même quand le code en contenait.
- DAT, DEX : un dépôt avec un chart Helm était décrit comme déployé seulement par Docker Compose.
- Flux : les surcharges d'une méthode Java étaient fondues en une seule, avec les appels de toutes.
- Word : mots coupés dans les tableaux, statuts anglais du DAT, code brut au § 10.2, chemin local du dépôt et dépendances clés « - ».
- `--ref` était ignoré par la lecture des routes, des messages et des entités d'un dépôt local : l'arbre de travail était lu à la place du commit demandé.
- La synchronisation des dates de fin de support interrogeait des produits inexistants, et plusieurs dates embarquées étaient fausses.
- Word : dans un tableau trop large, seules les colonnes de chemins rétrécissent ; les mots courts ne sont plus coupés.
- `system-landscape` ne montrait jamais les liens Kafka : une erreur interne était ignorée sans le dire.
- La découverte multi-dépôts omettait les projets sans `.git` dès qu'un dépôt Git était présent à côté.
- `KAFKA-009` (groupe sans topic) se déclenchait sur tous les groupes de consommateurs, et le résumé annonçait 0 groupe.
- `kafka-landscape.html` : le trait entre une application et son groupe passait derrière un topic. L'application est maintenant écrite dans la boîte du groupe.
- `myarchitec analyze` n'annonçait pas les fichiers de la vue système.

---

## [0.8.0] — 2026-12-22

### Ajouté
- **CI complétée avec les 7 scanners embarqués** : `ci.yml` vérifie `doctor --json` (`gitleaks`, `trufflehog`, `semgrep`, `trivy`, `osv-scanner`, `syft`, `hadolint`, `soffice`) et exécute `pre-audit --allow-exec` dans `myarchitec:ci` ; `architecture-pre-audit.yml` s'exécute dans le conteneur officiel ; `docs/ci-templates/` active `MYARCHITEC_ALLOW_EXEC` par défaut.
- **Ingestion des scanners externes dans `audit-results.json`** (`pre_evaluation.py`, `bootstrap.py`) : `bootstrap_audit_workspace(..., allow_exec=True)` active `tools=("all",)` et intègre les constats normalisés (`gitleaks`, `trufflehog`, `semgrep`, `trivy`, `osv-scanner`, `hadolint`) dans la matrice `compliance_matrix` avec preuves vérifiées et masquées.
- **Diagnostic explicite des erreurs outils (`stderr`)** (`static_analysis.py`) : tout échec silencieux d'un scanner (`exit_code != 0` sans résultat) est journalisé (extrait masqué) dans `tool_executions` et `metadata.limitations`.
- **Découverte multi-dépôts étendue & croisement Kafka `.txt`** (`kafka_landscape.py`, `cli.py`) : détection automatique des solutions `.NET 9` (`*.slnx`), projets Qt (`*.pro`) et dépôts `.gitlab-ci.yml`, plus support des listes brutes `kafka-topics --list` (`.txt`) dans `--cluster-snapshot` avec annotation `[présent sur le broker]` / `[absent du snapshot broker]`.
- **Modèle de données** (`myarchitec data-model`, outil MCP `data_model_graph`) : entités, attributs, clés, relations et héritage lus dans le code JPA/Hibernate et EF Core (conventions, annotations, Fluent API), sans compilation, avec `erDiagram` Mermaid. Le modèle est comparé aux scripts SQL rejoués dans l'ordre et aux `ModelSnapshot` EF Core ; chaque écart cite ses deux preuves. `--fail-on-mismatch` sert de garde-fou en CI.
- **Dossier d'architecture applicative** (`myarchitec daa`, outil MCP `generate_daa`) : `daa.md` et `daa-knowledge.json`, produits aussi par `myarchitec analyze` et liés depuis `dossier-index.md`. Une section sans matière n'est pas écrite ; l'inconnue devient une question avec son destinataire.
- **Routes JAX-RS** : `@Path` (classe, interface, sous-ressource), `@ApplicationPath`, constantes et `@RolesAllowed` alimentent les surfaces, le DAA et les exports. Un préfixe connu seulement à l'exécution est noté `/{?}/…`.
- **Déploiement déclaré dans le DAT** : Kubernetes, Kustomize, valeurs Helm et Docker Compose lus sans rien exécuter, avec diagramme, points d'exposition et points d'attention (secret en clair, image sans version, instance unique…).
- **Questions ouvertes du DAT** (§ 11.3) : chaque inconnue devient une question avec son destinataire.
- **Tables touchées par une PR** (`impact-pr`, `get_documentation_impact`) : tables créées, supprimées, renommées ou modifiées, dépôts d'accès touchés, cas d'usage concernés et risques de migration (perte de données, migration déjà appliquée modifiée, schéma oublié). `--fail-on-schema-risk` bloque la PR, `--no-data-impact` désactive la lecture.
- **Graphe AKM `2.1`** : entités et bases de données, reliées aux spécifications et entre elles. Les graphes `2.0` restent lus ; `graph build|migrate --schema-version 2.0` en écrit un.
- **DAA en Word** (`daa.docx`) : tout le contenu de `daa.md`, avec les diagrammes en images à taille d'impression, sans nom tronqué. `--formats` choisit les sorties.
- **DAA en portail HTML** (`daa.html`) : fichier unique hors ligne, sans plafond de lignes, avec schémas vectoriels, recherche et une fiche par entité (attributs, relations, points d'entrée, écarts). Accessible depuis le Studio et `dossier-index.md`.
- **Navigation entre les cinq portails** remise à jour quel que soit l'ordre de génération.
- **Réponses humaines versionnées** (`myarchitec.answers.yml`) : signées et datées, elles alimentent l'audit, le DAA et le DAT à chaque analyse. Une réponse de plus d'un an est à reconfirmer. Une déclaration ne remplace pas un constat du code sans `override: true`.
- **Liste unique des questions** (`questions.md`, `questions.docx`), sans doublon entre DAA et DAT, par destinataire, avec le fichier de réponses prêt à compléter.
- **Synthèse d'une page** (`synthese.md`, `synthese.docx`) : objet de l'application, état de l'audit, trois risques, décisions attendues.
- **Réglages du projet** (`myarchitec.yml`, créé par `myarchitec init`) : nom, profil, packs, exclusions, formats, logo. `myarchitec analyze` se lance sans argument.
- **Preuves cliquables** vers GitHub, GitLab, Bitbucket et Azure DevOps, au commit analysé, dans les HTML et les Word. Aucun lien si le commit n'est pas publié ou si le fichier a changé localement.
- **Modèles de CI** qui régénèrent le dossier à chaque fusion (GitHub, GitLab).
- Les appels tracés d'un point d'entrée (`details.calls`) portent leur appelant (`from`).

### Modifié
- **`SL-SHARED-DB` descend à la table** : tables communes, entités de chaque application et application qui les crée. La gravité passe à « moyenne » si aucune table n'est commune.
- **La spécification devient optionnelle.** `myarchitec analyze` et le dossier complet du Studio ne rédigent plus les documents 01 à 03 par défaut ; `--with-specs` (ou la case du Studio) les demande. `spec-registry.json` reste produit : `validate-dossier`, `impact-pr` et le graphe donnent les mêmes résultats. Une spécification déjà présente est conservée et signalée comme non régénérée.
- Le dossier complet du Studio produit aussi le DAA.
- Figures du DAA dessinées plus vite, à l'identique.
- **Analyse plus rapide, sorties identiques** : le code n'est lu qu'une fois pour l'audit, le registre, le DAT et le DAA. `MYARCHITEC_NO_SCAN_CACHE=1` désactive cette reprise.
- `dat-knowledge.json` passe au schéma `1.1.0` (`runtime`, `open_questions`, niveau de diagramme `deployment`). Les lignes `UNKNOWN` n'apparaissent plus dans `dat.md` et `dat.html`, mais restent dans le JSON.
- Le DAT n'écrit plus les deux scénarios types « Flux synchrone nominal » et « Gestion des erreurs » : ils ne venaient pas du code.

### Corrigé
- **Une nouvelle analyse effaçait les saisies** (revues, justifications, risques, actions, ADR validées, divergences acquittées). Elles sont reprises, avec l'audit et le commit d'origine ; `--fresh` repart de zéro.
- Le guide de lecture annonçait un « NO-GO CAT » pour une exigence sans preuve, là où le verdict est « NON STATUABLE CAT ».
- Les diagrammes de séquence de l'audit montraient les premiers appels par ordre alphabétique, avec des noms tronqués. Ils montrent les flux qui traversent le plus de composants, un par contrôleur.
- Modèle GitHub `impact-pr` : la commande passée au conteneur répétait `myarchitec` et échouait.
- Le DAA demandait de choisir entre PostgreSQL et Redis, qui ne sont pas interchangeables.
- Le DAA omettait sans le dire les entités d'un domaine au-delà de la huitième, les cycles au-delà du dixième et les flux au-delà du sixième. Ce qui manque est maintenant compté, et `daa-knowledge.json` contient tous les flux.
- `SL-SHARED-DB` déclarait partagées les bases de deux applications utilisant simplement le même moteur (PostgreSQL, par exemple) ou la même base de test.
- `impact-pr` et `commit_impact` partent de l'ancêtre commun avec la base fournie : ce que la base a gagné depuis n'est plus attribué à la PR.
- `impact-pr` : dans une application à un seul composant, seules les spécifications réellement touchées passent `STALE`. Les autres sont « possiblement impactées ».
- Modèle EF Core : `[JsonColumn]` et les variantes de `HasConversion` ne sont plus pris pour des relations.
- `impact-pr` et `commit_impact` : pour Python et TypeScript, le site d'un appel affichait `call:fichier` au lieu de `fichier:ligne`.

---

## [0.7.0] — 2026-12-21

### Ajouté
- **UX-1 — Point d'entrée unique & Wizard Express** :
  - Nouvelle commande CLI `myarchitec analyze <cible> [--profile auto|full|express|docs|portfolio] [--open]` détectant automatiquement un dépôt unique ou un dossier multi-dépôts (`inspect_source_target`), avec aide `--help` regroupée par parcours.
  - Endpoint `POST /api/source/inspect` et nouveaux modes de job Studio **`all-in-one`** (Audit + Specs + Auto-DAT + Dossier) et **`portfolio`** (`kafka-landscape` + `system-landscape`).
  - Refonte du Wizard Studio en **mode Express (4 cartes d'intention métier)** + bouton **`Détecter`** + accordéon **`Options avancées`** replié par défaut et calcul dynamique du nombre d'exigences (`60`).
  - Écran d'accueil (*empty state*) épuré lorsque le dossier de rapports est vide.
- **UX-2 — Navigation unifiée & Fiche Projet** :
  - Barre de navigation Studio allégée (pôles métier courts à gauche + utilitaires `Packs` / `Connecter IA` à droite) et section *Tendances multi-audits* synchronisée dans *Portefeuille SI*.
  - **Hub Projet Unifié** (`Ouvrir le dossier`) centralisant en sous-onglets Synthèse/Téléchargements, Portail Audit, Spécifications, Auto-DAT C4 et Flux Kafka, avec puce **Prochaine action recommandée** sur chaque carte.
  - **Barre de navigation croisée offline** étendue aux **4 portails HTML** (`Audit`, `Spécifications`, `Auto-DAT`, `Flux Kafka`) avec indication visuelle de la page courante.

---

## [0.6.0] — 2026-12-21

### Ajouté
- **MyArchitec Studio — Onglet « Portefeuille SI » (`#portfolio`) & endpoint `GET /api/portfolio`** :
  - Matrice consolidée multi-dépôts (maturité, verdict CAT, critiques/élevés, actions `P0`, taux hors code, statut Auto-DAT, statut Kafka et liens directs vers les livrables).
  - Découverte automatique des cartographies transverses (`kafka-landscape.json` et `system-landscape.json`) avec aperçu interactif intégré de `kafka-landscape.html` (`#topo-svg` offline) et tableau des bases de données partagées.
  - Autorisation de téléchargement des fichiers Graphviz `.dot` via `/reports/...`.
- **Templates CI/CD « Gouvernance continue sur PR » (`docs/ci-templates/`)** :
  - Templates prêts à l'emploi pour **GitLab CI** (`gitlab-ci-impact-pr.yml`) et **GitHub Actions** (`github-actions-impact-pr.yml`) exécutant `myarchitec impact-pr` sans LLM avec commentaire PR automatique et flags `--fail-on-stale` / `--fail-on-regression`.
- **Qualité & Topologie Kafka (Lots 1 & 2)** :
  - Sauvegarde résiliente `safe_save_docx` évitant les crashs sur fichier Word verrouillé sous Windows (repli horodaté + avertissement).
  - Résolution des tables de routage Java indexées (`pjk.routage.<n>.topic`) et des options C# nommées (`Configure<T>("name", ...)`, `options.Get(...)`, `Produce(Topics.<Prop>, ...)`).
  - Nouvelles règles d'audit Kafka : `KAFKA-008` (absence de clé de partitionnement) et `KAFKA-009` (groupe de consommateurs orphelin).

### Corrigé
- **Auto-DAT C4 L3** : correction de la sérialisation `repr()` dans les composants de la vue C4 L3 (`knowledge_builder.py`).
- **Alignement pédagogique** : ajout de la section « À retenir & Guide de lecture » dans `architecture-overview.md` et `specifications-*.docx`.

---

## [0.5.1] — 2026-12-21

### Ajouté
- **Synthèses Kafka par dépôt** : génération systématique de `kafka-flow.md` et `kafka-flow.html` (offline) + section `## 5. Topologie & Flux Kafka` dans `dossier-index.md`.
- **Refonte pédagogique des rapports Word d'audit** (`full` et `executive`) : synthèse exécutive narrative en 3 paragraphes, guide de lecture, narration de la stack technique, synthèse par 3 piliers (Section 6), tableaux par domaine (Section 5) et table des matières compactée.

### Corrigé
- **Identité unique du DOCX de spécifications** : normalisation ASCII du slug projet (`_slugify`) et réutilisation de `audit_data.metadata.project_slug` pour éviter les doublons de fichiers `.docx`.
- **Extraction Kafka réelle (Java / Spring Boot & .NET)** : prise en charge des clés `topicLecture` / `topicEcriture`, `Kafka.ProducerTopics.*`, `*.listeners[*].group`, `getTopicLecture()` et des options nommées C#, avec repli d'arêtes `CONFIGURES` dans `kafka-landscape`.

---

## [0.5.0] — 2026-12-21

### Ajouté
- **Topologie Kafka v2 (`kafka-landscape` & `kafka-flow`)** :
  - Extraction des schémas et contrats **Avro (`.avsc`)**, **Protobuf (`.proto`)** et **AsyncAPI**.
  - Nœuds `CONSUMER_GROUP` et `STREAMS_APP`, traçage bout-en-bout au niveau méthode, clés de partitionnement et sérialiseurs.
  - Fusion hybride *code × broker* pour détecter divergences, orphelins et lag.
  - Exports **Graphviz (`.dot`)** et **graphe SVG interactif 100 % offline (`#topo-svg`)** dans `kafka-landscape.html`.
- **Vitrine Docker Hub** : page de présentation dédiée (`docs/DOCKERHUB.md`) synchronisée par CI.

---

## [0.4.1] — 2026-12-21

### Ajouté
- Publication automatisée d'images Docker sur **GHCR** (`ghcr.io/devdownin/myarchitect`) et miroir **Docker Hub**.
- Refonte marketing du `README.md` et de la vitrine GitHub Pages.

---

## [0.4.0] — 2026-12-21

### Ajouté
- **Auto-DAT Engine (arc42)** : génération de `dat.md`, `dat.html` (C4 interactif), `dat-knowledge.json`, ADR MADR et connecteur Octopus lecture seule.
- **Graphe de connaissances unifié AKM v2** (`myarchitec-graph.json`) et validation croisée de cohérence (`validate-dossier`).
- **Gouvernance PR déterministe** (`myarchitec impact-pr`) avec détection `STALE` sans LLM.
- **MyArchitec Studio (`myarchitec ui`)** : interface web locale 100 % offline (galerie multi-projets, assistant 3 étapes, revue contradictoire par lot, palette `Ctrl+K`).
- **Serveur MCP unifié (`myarchitec-mcp`)** : 59 outils uniques, 12 Resources, 11 Prompts et 13 Agent Skills.
