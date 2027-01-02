# Processus d'audit d'architecture logicielle assisté par IA

> Guide d'[Argos Architect](../README.fr.md), de la [suite ARGOS](https://devdownin.github.io/Argos/).

**Version :** 1.0\
**Date :** 6 décembre 2026\
**Périmètre :** repositories GitHub, applications Java et .NET\
**Livrable principal :** rapport d'audit au format Microsoft Word
(`.docx`)\
**Livrable de référence :** ce processus, conservé dans `audit.md`

> **Orientation pédagogique — Étape 3 / 6 du parcours recommandé ([`parcours-utilisation.md`](./parcours-utilisation.md)) :**
> - **Avant l'audit :** commencez par découvrir les spécifications ([`specification-discovery.md`](./specification-discovery.md)) et générer l'Auto-DAT arc42 ([`dat-engine.md`](./dat-engine.md)) pour disposer du contexte fonctionnel et technique.
> - **Deux modes d'exécution complémentaires :** le **pré-audit déterministe sans LLM** (`myarchitec pre-audit ./mon-projet --packs auto --out ./audit-output`, 10 packs YAML jusqu'à **60 exigences** dont DORA & HDS) pour un socle rapide ou CI/CD, et l'**audit complet assisté par IA en 9 phases** décrit ci-dessous.
> - **Après l'audit (Étape 4 / 6) :** unifiez Specs + DAT + Audit dans le graphe AKM v2 (`myarchitec graph build`), exécutez la validation croisée bloquante (`myarchitec validate-dossier`) et consolidez le dossier (`myarchitec dossier --audience full|executive`).

------------------------------------------------------------------------

## 1. Objectif

Définir un processus reproductible permettant d'auditer l'architecture
logicielle d'une application à partir de son repository GitHub et
d'évaluer sa conformité à un référentiel d'exigences fourni par
l'organisation.

L'audit doit aller au-delà d'une revue de code. Il doit reconstituer
l'architecture réellement implémentée, analyser ses propriétés, vérifier
les exigences applicables et produire un rapport exploitable par les
architectes, les équipes de développement et les responsables
techniques.

Le processus doit être :

-   **Traçable :** chaque constat important renvoie à une preuve
    identifiable.
-   **Reproductible :** même périmètre, mêmes règles et mêmes versions
    d'outils permettent de comparer les audits.
-   **Explicite sur l'incertitude :** l'absence de preuve n'est jamais
    assimilée à une conformité.
-   **Indépendant du langage :** le processus commun s'applique à Java
    et .NET ; les contrôles spécifiques sont délégués à des adaptateurs.
-   **Contradictoire :** les constats et recommandations sont soumis à
    une validation humaine.
-   **Non destructif :** l'audit est en lecture seule par défaut et ne
    modifie pas le repository audité.

## 2. Résultats attendus

À la fin de l'audit, le système produit :

1.  Un inventaire du périmètre et de l'environnement analysés.
2.  Une cartographie de l'architecture existante.
3.  Une analyse des composants, dépendances, flux et responsabilités.
4.  Une évaluation de chaque exigence du référentiel.
5.  Un registre de constats avec preuves, impacts et niveaux de
    criticité.
6.  Une analyse des risques architecturaux et de la dette technique.
7.  Des recommandations priorisées et un plan de remédiation.
8.  Un rapport Word (`.docx`) structuré et présentable.
9.  Des annexes machine-readable, idéalement JSON, pour faciliter les
    comparaisons et l'intégration à d'autres outils.

Le rapport Word constitue la restitution de référence pour les lecteurs.
Les données structurées constituent la source de vérité pour le calcul
des indicateurs, l'historisation et la comparaison entre audits.

## 3. Principes de conception

### 3.1 Séparer les faits, les interprétations et les recommandations

Chaque élément du rapport doit être qualifié comme l'un des types
suivants :

-   **Fait observé :** information directement étayée par le code, la
    configuration, la documentation ou une sortie d'outil.
-   **Interprétation :** analyse de la signification d'un ou plusieurs
    faits.
-   **Hypothèse :** explication plausible qui nécessite une
    confirmation.
-   **Recommandation :** action proposée pour réduire un risque ou
    satisfaire une exigence.

Un modèle de langage ne doit pas présenter une interprétation comme un
fait établi.

### 3.2 Exiger des preuves

Un constat doit comporter autant que possible :

-   le chemin du fichier ;
-   le symbole, la classe, le module ou la configuration concernée ;
-   les numéros de ligne lorsque la source le permet ;
-   la commande ou l'outil ayant produit le résultat ;
-   la version de l'outil ;
-   la date de collecte ;
-   un extrait court ou une référence vers la preuve ;
-   le niveau de confiance et les limites éventuelles.

Une preuve doit être vérifiable par un auditeur humain. Les sorties
d'outils doivent être conservées dans les annexes ou dans un dossier
d'artefacts associé à l'audit.

### 3.3 Ne pas confondre absence et conformité

Les statuts d'exigence sont strictement définis :

  -----------------------------------------------------------------------
  Statut                              Signification
  ----------------------------------- -----------------------------------
  Conforme                            Des preuves suffisantes démontrent
                                      le respect de l'exigence dans le
                                      périmètre audité.

  Partiellement conforme              Une partie de l'exigence est
                                      satisfaite, mais un écart ou une
                                      limite subsiste.

  Indice à vérifier                   L'outil a relevé un signe d'écart
                                      que personne n'a encore confirmé
                                      (`partially_compliant` d'origine
                                      `deterministic`).

  Non conforme                        Une preuve démontre un écart à
                                      l'exigence.

  Non vérifiable                      Les éléments disponibles ne
                                      permettent pas de conclure.

  Non applicable                      L'exigence ne concerne pas le
                                      système ou le périmètre audité ; la
                                      justification est obligatoire.
  -----------------------------------------------------------------------

Le statut « Non vérifiable » ne doit pas être comptabilisé comme «
Conforme ». « Non applicable » doit être motivé et, si nécessaire,
validé par le responsable du référentiel.

### 3.4 Distinguer audit statique et audit d'exécution

L'analyse d'un repository ne démontre pas à elle seule le comportement
en production. Le rapport doit distinguer :

-   les contrôles réalisés sur le code et les fichiers du repository ;
-   les contrôles réalisés par compilation, tests ou analyse statique ;
-   les contrôles réalisés sur un environnement exécuté ;
-   les éléments déclaratifs issus de la documentation ou des entretiens
    ;
-   les éléments non couverts.

Aucune conclusion sur la disponibilité réelle, la performance en
production ou la sécurité opérationnelle ne doit être formulée sans
données adaptées.

## 4. Périmètre et préparation

### 4.1 Informations d'entrée

Le lancement d'un audit nécessite les informations suivantes :

  -----------------------------------------------------------------------
  Entrée                  Description             Obligatoire
  ----------------------- ----------------------- -----------------------
  Repository              URL GitHub ou copie     Oui
                          locale du dépôt         

  Référence Git           Branche, tag ou commit  Oui
                          exact                   

  Référentiel             Liste d'exigences,      Oui
                          règles ou standards     

  Contexte applicatif     Finalité, utilisateurs, Recommandé
                          criticité, contraintes  
                          métier                  

  Environnement cible     Cloud, Kubernetes,      Recommandé
                          on-premise, hybride,    
                          systèmes d'exploitation 

  Périmètre               Applications, modules,  Oui
                          services ou dossiers    
                          inclus/exclus           

  Contraintes d'exécution Autorisation de         Oui
                          compiler, tester ou     
                          lancer des outils       

  Historique              Audit précédent et plan Optionnel
                          d'action, le cas        
                          échéant                 
  -----------------------------------------------------------------------

Le commit analysé doit être enregistré. Un audit qui ne précise que le
nom d'une branche n'est pas suffisamment reproductible.

### 4.2 Contrôles préalables

Avant l'analyse :

1.  Vérifier l'accessibilité du repository et la référence Git.
2.  Enregistrer le commit, les sous-modules et les éventuels dépôts
    dépendants.
3.  Identifier les dossiers générés, binaires, vendored ou hors
    périmètre.
4.  Repérer les fichiers de configuration et les manifests de build.
5.  Vérifier que les outils peuvent fonctionner sans exposer de secrets.
6.  Définir les commandes autorisées et les limites de ressources.
7.  Définir les exclusions et les limites de l'audit.
8.  Créer un identifiant unique d'audit.

### 4.3 Sécurité et confidentialité

Le repository peut contenir des secrets, des données personnelles ou des
informations confidentielles. Le dispositif doit :

-   fonctionner avec des permissions minimales et en lecture seule ;
-   éviter d'envoyer le code à un modèle externe sans autorisation
    explicite ;
-   privilégier un modèle local ou un environnement approuvé lorsque la
    confidentialité l'impose ;
-   masquer les secrets dans les prompts, journaux et rapports ;
-   ne jamais inclure de valeur de secret dans une preuve ;
-   isoler l'exécution des builds et des outils non fiables ;
-   limiter les accès réseau et les scripts exécutés ;
-   conserver les artefacts conformément aux règles de rétention de
    l'organisation.

Les scripts de build, plugins et dépendances doivent être considérés
comme du code potentiellement exécutable et non fiable.

## 5. Déroulement détaillé de l'audit

### Phase 0 --- Initialisation et cadrage

**Objectif :** fixer les conditions de l'audit et éviter les conclusions
hors périmètre.

Actions :

1.  Attribuer un identifiant d'audit.
2.  Enregistrer le repository, le commit et les paramètres d'analyse.
3.  Charger le référentiel d'exigences.
4.  Identifier les exigences obligatoires, conditionnelles et
    informatives.
5.  Définir les exclusions et les contraintes.
6.  Construire un manifeste d'audit.

**Sorties :**

-   manifeste d'audit ;
-   périmètre validé ;
-   référentiel normalisé ;
-   liste des contrôles autorisés.

**Critère de sortie :** le périmètre, le commit et le référentiel sont
identifiés sans ambiguïté.

### Phase 1 --- Découverte et inventaire du repository

**Objectif :** comprendre la structure physique et les technologies
utilisées.

Actions :

1.  Parcourir l'arborescence et identifier les projets, modules et
    solutions.
2.  Identifier les langages, frameworks et versions.
3.  Analyser les fichiers de build et de dépendances.
4.  Identifier les fichiers de configuration, manifests de déploiement
    et pipelines CI/CD.
5.  Repérer les tests, migrations, contrats API et documentations.
6.  Détecter les composants générés et les dépendances embarquées.
7.  Identifier les points d'entrée : applications, services, fonctions,
    jobs et consommateurs de messages.

Exemples de fichiers à inspecter :

  -----------------------------------------------------------------------
  Java                                .NET
  ----------------------------------- -----------------------------------
  `pom.xml`, `build.gradle`,          `.sln`, `.csproj`,
  `settings.gradle`                   `Directory.Build.props`

  `application.yml`,                  `appsettings*.json`, `web.config`
  `application.properties`            

  `Dockerfile`, Helm, manifests       `Dockerfile`, Helm, manifests
  Kubernetes                          Kubernetes

  `src/main`, `src/test`              projets et dossiers `src`, `tests`

  OpenAPI, AsyncAPI                   OpenAPI, contrats et schémas
  -----------------------------------------------------------------------

**Sorties :** inventaire des modules, dépendances, frameworks, versions,
points d'entrée et configurations.

**Critère de sortie :** les principaux éléments exécutables et leurs
technologies sont identifiés.

### Phase 2 --- Reverse engineering de l'architecture

**Objectif :** reconstituer l'architecture existante à partir des
éléments observables.

L'analyse doit couvrir plusieurs niveaux.

#### 2.1 Vue contexte

Identifier :

-   le système audité et ses responsabilités ;
-   les acteurs et systèmes externes ;
-   les principales interactions ;
-   les frontières de responsabilité ;
-   les dépendances structurantes.

#### 2.2 Vue conteneurs et déploiement

Identifier :

-   applications, services, workers et batchs ;
-   bases relationnelles et magasins NoSQL ;
-   caches ;
-   brokers et systèmes de messaging ;
-   API et passerelles ;
-   composants d'infrastructure ;
-   modes de déploiement et communications.

#### 2.3 Vue composants

Pour chaque module ou service important, identifier :

-   responsabilités ;
-   composants principaux ;
-   interfaces exposées ;
-   dépendances entrantes et sortantes ;
-   accès aux données ;
-   appels synchrones et asynchrones ;
-   mécanismes de configuration et d'injection de dépendances.

#### 2.4 Flux techniques

Reconstituer, lorsque les preuves le permettent :

-   les flux HTTP et RPC ;
-   les flux événementiels ;
-   les traitements batch ;
-   les transactions et accès aux données ;
-   les échanges avec les systèmes externes ;
-   les chemins d'erreur et mécanismes de reprise.

Les diagrammes doivent être générés à partir des éléments réellement
observés et annotés avec leur niveau de certitude. Un diagramme
conceptuel proposé par l'IA ne doit pas être présenté comme une
cartographie factuelle sans validation.

#### 2.5 Dépendances et couplage

Analyser :

-   le graphe des dépendances entre modules ;
-   les cycles ;
-   les dépendances vers les couches internes ou externes ;
-   les bibliothèques communes ;
-   les dépendances obsolètes ou dupliquées ;
-   les dépendances transitives significatives ;
-   les composants à forte centralité ou à responsabilité excessive.

**Sorties :** inventaire architectural, diagrammes C4, graphe de
dépendances et description des flux.

**Critère de sortie :** les principaux composants et leurs relations
sont compris ; les zones d'incertitude sont documentées.

### Phase 3 --- Analyse technique approfondie

**Objectif :** évaluer les propriétés de conception et de qualité
architecturale.

Les domaines ci-dessous forment une base adaptable. Le référentiel
fourni reste prioritaire.

#### 3.1 Structure et modularité

-   séparation des responsabilités ;
-   cohésion des modules ;
-   couplage entre composants ;
-   dépendances circulaires ;
-   respect des frontières métier et techniques ;
-   encapsulation ;
-   architecture en couches, hexagonale, clean architecture ou
    microservices lorsque pertinente ;
-   dépendances entre couches et sens des dépendances.

#### 3.2 Conception et maintenabilité

-   principes SOLID ;
-   taille et complexité des composants ;
-   duplication significative ;
-   gestion des abstractions ;
-   patterns utilisés et cohérence de leur application ;
-   gestion des erreurs et exceptions ;
-   conventions et lisibilité ;
-   dette technique observable.

Les principes tels que SOLID doivent être évalués avec des exemples
concrets et non par simple recherche lexicale.

#### 3.3 API et contrats

-   cohérence des interfaces ;
-   versionnement ;
-   validation des entrées ;
-   gestion des erreurs ;
-   compatibilité et évolution des contrats ;
-   documentation OpenAPI ou équivalente ;
-   authentification et autorisation ;
-   timeouts, pagination et idempotence lorsque pertinents.

#### 3.4 Données et persistance

-   séparation du domaine et de la persistance ;
-   gestion des transactions ;
-   migrations de schéma ;
-   intégrité et cohérence ;
-   stratégie de cache ;
-   gestion de la concurrence ;
-   accès aux données et risques de requêtes coûteuses ;
-   protection des données sensibles.

#### 3.5 Asynchronisme et messaging

Lorsque Kafka, RabbitMQ ou un autre broker est utilisé :

-   définition des contrats et schémas d'événements ;
-   gestion des clés et du partitionnement ;
-   stratégie de retry ;
-   dead-letter queue ;
-   idempotence des consommateurs ;
-   gestion des doublons ;
-   ordre des messages ;
-   évolution des schémas ;
-   traçabilité des échanges ;
-   comportement en cas d'indisponibilité du broker.

#### 3.6 Résilience et scalabilité

-   timeouts et retries bornés ;
-   circuit breakers et bulkheads si nécessaires ;
-   limitation de charge ;
-   gestion de la pression et des files ;
-   statelessness lorsque requise ;
-   stratégies de montée en charge ;
-   points de défaillance uniques ;
-   dégradation maîtrisée ;
-   reprise après incident.

La capacité réelle doit être vérifiée par des tests ou des mesures
d'exécution ; une simple présence de configuration ne prouve pas la
résilience effective.

#### 3.7 Sécurité et DevSecOps

-   gestion des identités et des autorisations ;
-   gestion des secrets ;
-   validation et assainissement des entrées ;
-   configuration TLS ;
-   dépendances vulnérables ;
-   images et conteneurs ;
-   permissions des comptes de service ;
-   analyse statique de sécurité ;
-   gestion des vulnérabilités ;
-   protection des endpoints ;
-   journalisation des événements de sécurité ;
-   contrôles intégrés au pipeline CI/CD.

#### 3.8 Observabilité et exploitation

-   logs structurés ;
-   corrélation des traces ;
-   métriques techniques et métier ;
-   propagation des identifiants de corrélation ;
-   health checks ;
-   readiness et liveness ;
-   alertes ;
-   tableaux de bord ;
-   diagnostic et runbooks ;
-   gestion de la configuration par environnement.

#### 3.9 Tests et qualité

-   tests unitaires ;
-   tests d'intégration ;
-   tests de contrats ;
-   tests end-to-end ;
-   tests de composants ;
-   qualité et pertinence des assertions ;
-   couverture, interprétée avec prudence ;
-   automatisation dans la CI ;
-   reproductibilité des builds.

#### 3.10 Déploiement et infrastructure

-   conteneurisation ;
-   séparation des environnements ;
-   externalisation de la configuration ;
-   gestion des migrations ;
-   orchestration ;
-   ressources et limites ;
-   stratégie de déploiement ;
-   rollback ;
-   infrastructure as code ;
-   gestion des versions et artefacts.

### Phase 4 --- Exécution des contrôles automatisés

**Objectif :** obtenir des preuves indépendantes du modèle de langage.

Les commandes sont exécutées uniquement si elles sont autorisées et dans
un environnement isolé.

#### 4.1 Socle commun

-   inventaire des dépendances ;
-   analyse des licences si demandée ;
-   détection de secrets ;
-   analyse statique ;
-   analyse des vulnérabilités ;
-   vérification des fichiers de configuration ;
-   collecte des résultats de compilation et tests ;
-   génération des graphes de dépendances.

#### 4.2 Adaptateur Java

Outils possibles, à sélectionner selon le projet :

-   Maven ou Gradle pour la structure et le build ;
-   ArchUnit pour les règles d'architecture ;
-   SonarQube ou SonarScanner pour la qualité et les défauts ;
-   OWASP Dependency-Check pour les vulnérabilités de dépendances ;
-   outils SAST approuvés par l'organisation ;
-   analyse des manifests et configurations Spring Boot.

Exemples de contrôles ArchUnit :

-   les contrôleurs ne dépendent pas directement des implémentations de
    persistance ;
-   le domaine ne dépend pas de l'infrastructure ;
-   les modules ne présentent pas de cycles interdits ;
-   les packages respectent les frontières définies.

#### 4.3 Adaptateur .NET

Outils possibles :

-   `dotnet restore`, `dotnet build` et `dotnet test` ;
-   NetArchTest ou ArchUnitNET pour les règles architecturales ;
-   Roslyn analyzers pour les règles de code ;
-   SonarQube ou SonarScanner ;
-   outils SAST et d'analyse de dépendances approuvés ;
-   analyse des fichiers `.csproj`, solutions et configurations ASP.NET
    Core.

Exemples de contrôles :

-   séparation des couches Domain, Application, Infrastructure et
    Presentation ;
-   absence de dépendances interdites ;
-   respect des conventions de nommage et de structure ;
-   vérification des références entre projets ;
-   détection de cycles et de dépendances excessives.

Les outils cités sont des candidats : leurs versions, licences,
compatibilités et conditions d'utilisation doivent être vérifiées au
moment de l'implémentation.

#### 4.4 Interprétation des résultats

Les résultats bruts ne doivent pas être convertis automatiquement en
constats définitifs. Le moteur doit :

1.  conserver la sortie originale ;
2.  normaliser le résultat ;
3.  associer le résultat à une exigence ou un domaine ;
4.  vérifier le périmètre et les faux positifs connus ;
5.  demander une analyse IA lorsque le résultat nécessite du contexte ;
6.  conserver le lien entre le constat et la sortie source.

**Sorties :** résultats d'outils, journal des commandes, versions et
preuves associées.

### Phase 5 --- Normalisation du référentiel d'exigences

**Objectif :** transformer la liste fournie en contrôles auditables.

Chaque exigence doit être représentée par une structure normalisée :

  Champ                   Description
  ----------------------- -------------------------------
  `id`                    Identifiant stable
  `title`                 Intitulé
  `description`           Description détaillée
  `domain`                Domaine architectural
  `severity`              Criticité en cas d'écart
  `applicability`         Conditions d'application
  `verification_method`   Méthode de contrôle
  `expected_evidence`     Preuves attendues
  `automatable`           Contrôle automatisable ou non
  `acceptance_criteria`   Critères de conformité
  `exceptions`            Dérogations autorisées

Une exigence ambiguë doit être signalée avant de conclure. Le moteur
peut proposer une reformulation ou des critères d'acceptation, mais ne
doit pas inventer une règle normative.

#### 5.1 Décomposition des exigences complexes

Une exigence qui contient plusieurs obligations doit être décomposée en
sous-contrôles. Par exemple, « l'application doit être sécurisée » n'est
pas directement vérifiable. Elle doit être déclinée en contrôles précis
: authentification, autorisation, secrets, TLS, dépendances,
journalisation, etc.

#### 5.2 Méthodes de vérification

Chaque contrôle est associé à une ou plusieurs méthodes :

-   analyse statique ;
-   règle architecturale automatisée ;
-   inspection de configuration ;
-   recherche et analyse de code ;
-   analyse documentaire ;
-   test d'exécution ;
-   preuve opérationnelle ;
-   validation humaine.

#### 5.3 Applicabilité

Les conditions d'applicabilité sont évaluées avant le statut de
conformité. Une exigence concernant Kafka ne s'applique pas à un système
qui n'utilise aucun broker, sous réserve que cette absence soit établie.

### Phase 6 --- Évaluation de conformité

**Objectif :** évaluer chaque exigence de manière argumentée et
traçable.

Pour chaque exigence :

1.  Lire l'exigence et ses critères d'acceptation.
2.  Déterminer son applicabilité.
3.  Identifier les composants et fichiers concernés.
4.  Collecter les preuves.
5.  Exécuter les contrôles automatisés disponibles.
6.  Analyser les résultats dans leur contexte.
7.  Déterminer le statut.
8.  Évaluer la confiance de la conclusion.
9.  Rédiger la justification.
10. Soumettre les cas ambigus ou critiques à validation humaine.

La justification doit répondre à trois questions :

-   Qu'a-t-on observé ?
-   En quoi cela satisfait-il ou ne satisfait-il pas l'exigence ?
-   Quelles preuves permettent de reproduire la conclusion ?

#### 6.1 Confiance de l'évaluation

La confiance est distincte du statut :

-   **Élevée :** preuve directe, reproductible et non ambiguë.
-   **Moyenne :** plusieurs indices cohérents, mais preuve indirecte ou
    couverture partielle.
-   **Faible :** documentation seule, hypothèse ou éléments
    insuffisants.

Une confiance faible conduit normalement à « Non vérifiable » ou à une
validation humaine, pas à une conformité présumée.

### Phase 7 --- Qualification des constats et des risques

**Objectif :** transformer les écarts en constats actionnables.

Chaque constat comporte :

-   identifiant ;
-   titre ;
-   domaine ;
-   description ;
-   statut ;
-   criticité ;
-   composants concernés ;
-   preuves ;
-   impact technique et opérationnel ;
-   probabilité ou conditions de survenue ;
-   recommandation ;
-   effort estimé, si justifiable ;
-   exigence(s) associée(s) ;
-   confiance ;
-   statut de validation humaine.

Échelle de criticité recommandée :

  -----------------------------------------------------------------------
  Niveau                              Définition
  ----------------------------------- -----------------------------------
  Critique                            Risque majeur pour la sécurité,
                                      l'intégrité des données ou la
                                      continuité du service ; traitement
                                      immédiat requis.

  Élevé                               Faiblesse architecturale importante
                                      susceptible de provoquer une panne,
                                      une vulnérabilité ou un coût
                                      majeur.

  Moyen                               Écart significatif affectant la
                                      maintenabilité, l'évolutivité ou
                                      l'exploitation.

  Faible                              Amélioration utile mais sans risque
                                      immédiat démontré.

  Information                         Observation sans non-conformité
                                      établie.
  -----------------------------------------------------------------------

La criticité d'un constat ne doit pas être déduite uniquement du nombre
de lignes ou d'une métrique de complexité. Elle doit tenir compte du
contexte, de l'exposition et de l'impact.

### Phase 8 --- Recommandations et architecture cible

**Objectif :** proposer des actions proportionnées aux risques et aux
objectifs du système.

Chaque recommandation doit préciser :

-   le constat d'origine ;
-   le résultat recherché ;
-   la modification architecturale proposée ;
-   les composants concernés ;
-   les dépendances et prérequis ;
-   les risques de mise en œuvre ;
-   les critères d'acceptation ;
-   la priorité ;
-   une estimation d'effort lorsque les éléments disponibles le
    permettent.

Les recommandations doivent privilégier les évolutions incrémentales.
Une refonte complète ne doit pas être proposée par défaut.

Le plan d'action peut être organisé ainsi :

-   **P0 --- Urgent :** risque critique ou blocage de conformité.
-   **P1 --- Prioritaire :** risque élevé ou exigence majeure non
    satisfaite.
-   **P2 --- À planifier :** amélioration importante de maintenabilité
    ou d'exploitation.
-   **P3 --- Opportunité :** optimisation ou amélioration de confort.

Les diagrammes d'architecture cible doivent être explicitement présentés
comme des propositions et distingués de l'architecture existante.

### Phase 9 --- Revue contradictoire et validation humaine

**Objectif :** éviter qu'une conclusion générée par IA soit considérée
comme une décision d'architecture sans revue.

La revue doit vérifier :

1.  la réalité des preuves ;
2.  la bonne interprétation des exigences ;
3.  l'absence de faux positifs manifestes ;
4.  la pertinence des statuts ;
5.  la cohérence des criticités ;
6.  la faisabilité des recommandations ;
7.  les éventuelles dérogations ;
8.  les limites de couverture.

Les constats critiques, les exigences non vérifiables importantes et les
recommandations structurantes doivent être revus par un architecte ou un
expert désigné.

Le rapport final doit identifier les constats validés, contestés ou
restant à confirmer.

### Phase 10 --- Génération du rapport Word

**Objectif :** produire une restitution professionnelle, lisible et
vérifiable.

Le document est généré depuis les données structurées de l'audit et un
modèle DOCX versionné. Le texte ne doit pas être assemblé uniquement à
partir d'une conversation avec le LLM.

Le générateur doit :

-   appliquer les styles Word et une hiérarchie de titres ;
-   générer une table des matières ;
-   numéroter les figures et tableaux ;
-   intégrer les diagrammes ;
-   présenter les matrices de conformité ;
-   afficher les preuves et références de fichiers ;
-   inclure les limites et exclusions ;
-   ajouter la date, le commit et les versions d'outils ;
-   produire les annexes nécessaires ;
-   vérifier l'ouverture et la cohérence du fichier généré.

Le rapport doit rester lisible lorsqu'il est imprimé ou exporté en PDF.
Les tableaux trop larges doivent être adaptés en paysage ou répartis.

## 6. Architecture fonctionnelle de la solution

Une implémentation modulaire est recommandée.

### 6.1 Composants

  -----------------------------------------------------------------------
  Composant                           Responsabilité
  ----------------------------------- -----------------------------------
  Repository Connector                Accès GitHub ou dépôt local,
                                      résolution du commit

  Audit Orchestrator                  Pilotage des phases, reprise et
                                      suivi

  Repository Scanner                  Inventaire des fichiers et
                                      technologies

  Architecture Analyzer               Extraction des composants et
                                      dépendances

  Language Adapters                   Contrôles spécifiques Java et .NET

  Tool Runner                         Exécution isolée des outils
                                      autorisés

  Requirement Manager                 Import et normalisation du
                                      référentiel

  Compliance Engine                   Évaluation des exigences et statuts

  Evidence Store                      Conservation des preuves et sorties
                                      brutes

  Risk Analyzer                       Qualification des constats et
                                      risques

  Report Generator                    Production DOCX et annexes

  Human Review                        Validation, contestation et
                                      dérogations
  -----------------------------------------------------------------------

### 6.2 Rôle de l'IA

Le LLM est utilisé pour :

-   interpréter les exigences ;
-   synthétiser les éléments architecturaux ;
-   relier les preuves à des exigences ;
-   expliquer les écarts ;
-   détecter les incohérences entre code et documentation ;
-   proposer des recommandations contextualisées ;
-   rédiger les sections narratives du rapport.

Le LLM ne doit pas être l'unique mécanisme de preuve. Les contrôles
déterministes doivent être privilégiés lorsque c'est possible.

### 6.3 Rôle des outils déterministes

Les outils spécialisés sont utilisés pour :

-   construire les graphes de dépendances ;
-   compiler et exécuter les tests ;
-   détecter les vulnérabilités ;
-   appliquer les règles d'architecture ;
-   mesurer les propriétés du code ;
-   vérifier les configurations ;
-   produire des résultats reproductibles.

### 6.4 Intégration MCP

Une interface MCP peut exposer des capacités ciblées :

-   `repository_inventory` ;
-   `architecture_map` ;
-   `dependency_graph` ;
-   `run_architecture_rules` ;
-   `run_static_analysis` ;
-   `load_requirements` ;
-   `evaluate_compliance` ;
-   `get_audit_evidence` ;
-   `generate_audit_report`.

Les outils MCP doivent être documentés avec leurs paramètres,
permissions, résultats, erreurs possibles et limites. Les opérations de
lecture et les opérations d'exécution doivent être clairement
distinguées.

## 7. Modèle de données et traçabilité

Il est recommandé de conserver les résultats sous forme JSON versionnée.

Exemple simplifié d'une exigence évaluée :

``` json
{
  "audit_id": "AUD-2026-001",
  "repository": "organisation/application",
  "commit": "abc1234",
  "requirement": {
    "id": "ARC-002",
    "title": "Absence de dépendances circulaires",
    "status": "partially_compliant",
    "confidence": "high",
    "severity": "high",
    "justification": "Un cycle est détecté entre deux modules.",
    "evidence": [
      {
        "type": "tool_result",
        "tool": "dependency-analyzer",
        "artifact": "artifacts/dependency-graph.json"
      },
      {
        "type": "source_reference",
        "path": "src/module-a/Service.java",
        "symbol": "Service"
      }
    ],
    "findings": ["F-004"]
  }
}
```

Les statuts internes peuvent être normalisés en anglais dans le JSON,
mais les libellés du rapport Word doivent être en français.

Chaque artefact doit être rattaché à l'identifiant d'audit, au commit et
à la version de l'outil qui l'a produit.

## 8. Structure du rapport Word

Le rapport final doit suivre une structure stable.

### Page de garde

-   titre : Rapport d'audit d'architecture logicielle ;
-   nom de l'application ;
-   organisation ;
-   repository ;
-   branche, tag et commit ;
-   date de l'audit ;
-   version du référentiel ;
-   classification du document ;
-   version du rapport.

### 1. Synthèse exécutive

-   objectif et périmètre ;
-   avis général ;
-   points forts ;
-   principaux écarts ;
-   risques prioritaires ;
-   décisions ou arbitrages attendus.

L'avis général doit être argumenté et ne pas être réduit à une note
calculée automatiquement.

### 2. Périmètre et méthode

-   éléments analysés ;
-   éléments exclus ;
-   outils et versions ;
-   contrôles exécutés ;
-   contrôles non exécutés ;
-   limites et réserves.

### 3. Présentation de l'application

-   finalité ;
-   stack technique ;
-   organisation du repository ;
-   composants majeurs ;
-   dépendances externes.

### 4. Architecture existante

-   diagramme de contexte ;
-   diagramme de conteneurs ;
-   diagrammes de composants utiles ;
-   flux applicatifs ;
-   déploiement et infrastructure ;
-   dépendances et intégrations.

### 5. Analyse par domaine

Pour chaque domaine :

-   état observé ;
-   points satisfaisants ;
-   faiblesses ;
-   preuves ;
-   conséquences possibles ;
-   recommandations.

### 6. Matrice de conformité

  -------------------------------------------------------------------------
  ID          Exigence     Statut       Criticité   Confiance   Référence
  ----------- ------------ ------------ ----------- ----------- -----------
  ARC-001     Séparation   Conforme     Haute       Élevée      F-001
              des couches                                       

  ARC-002     Absence de   Partiel      Haute       Élevée      F-004
              cycles                                            

  SEC-001     Gestion des  Non          Critique    Faible      ---
              secrets      vérifiable                           
  -------------------------------------------------------------------------

La matrice complète doit contenir toutes les exigences, y compris celles
non applicables et non vérifiables.

### 7. Registre des constats

Pour chaque constat :

-   identifiant et titre ;
-   statut et criticité ;
-   description ;
-   preuves ;
-   impact ;
-   exigence liée ;
-   recommandation ;
-   validation humaine.

### 8. Architecture cible et recommandations

-   principes d'évolution ;
-   diagrammes cibles si utiles ;
-   arbitrages ;
-   dépendances et prérequis ;
-   risques de transformation.

### 9. Plan de remédiation

  -----------------------------------------------------------------------------
  Priorité       Action         Constats liés  Résultat attendu Critère
                                                                d'acceptation
  -------------- -------------- -------------- ---------------- ---------------
  P0             Action urgente F-xxx          Risque réduit    Contrôle
                                                                vérifié

  P1             Correction     F-yyy          Exigence         Preuve fournie
                 prioritaire                   satisfaite       

  P2             Amélioration   F-zzz          Maintenabilité   Revue validée
                 planifiée                     améliorée        
  -----------------------------------------------------------------------------

### 10. Annexes

-   inventaire des composants ;
-   dépendances ;
-   résultats d'outils ;
-   règles exécutées ;
-   glossaire ;
-   hypothèses ;
-   limites de l'audit ;
-   historique des versions.

## 9. Indicateurs et règles de calcul

Les indicateurs doivent être définis sans masquer les exigences non
vérifiées.

### 9.1 Répartition des statuts

Afficher le nombre et le pourcentage d'exigences par statut :

-   conformes ;
-   avec un indice à vérifier ;
-   partiellement conformes ;
-   non conformes ;
-   non vérifiables ;
-   non applicables.

Le dénominateur doit être explicite. Pour un taux de conformité simple,
utiliser les exigences applicables et évaluables, en distinguant les
statuts partiels et non conformes. Ne jamais exclure silencieusement les
exigences non vérifiables.

### 9.2 Indicateurs complémentaires

-   nombre de constats par criticité ;
-   nombre de constats par domaine ;
-   exigences critiques non satisfaites ;
-   exigences non vérifiables ;
-   couverture des contrôles automatisés ;
-   taux de preuves directes ;
-   actions P0/P1 ouvertes ;
-   évolution par rapport à l'audit précédent.

Un score global unique est déconseillé s'il donne une impression de
précision artificielle. Si l'organisation l'impose, sa formule, ses
pondérations et ses exclusions doivent être publiées.

## 10. Assurance qualité du rapport

Avant livraison, effectuer les vérifications suivantes :

### Exactitude

-   le repository et le commit correspondent au périmètre déclaré ;
-   chaque exigence du référentiel apparaît dans la matrice ;
-   les statuts correspondent aux preuves ;
-   les références de fichiers existent dans le commit audité ;
-   les diagrammes ne présentent pas des hypothèses comme des faits ;
-   les recommandations répondent aux constats.

### Cohérence

-   aucun constat n'est contradictoire avec la synthèse ;
-   les niveaux de criticité sont cohérents ;
-   les identifiants sont uniques ;
-   les exigences et constats sont correctement reliés ;
-   les limites de l'audit sont visibles.

### Qualité documentaire

-   le DOCX s'ouvre correctement ;
-   la table des matières et les numérotations sont cohérentes ;
-   les tableaux ne sont pas tronqués ;
-   les diagrammes restent lisibles ;
-   les en-têtes, pieds de page et métadonnées sont renseignés ;
-   aucune donnée sensible n'est exposée.

Le rapport ne doit pas être livré si des références de preuves sont
invalides ou si des exigences critiques ont été évaluées sans
justification suffisante.

## 11. Comparaison entre audits

Pour suivre l'évolution de l'architecture :

1.  conserver le référentiel et sa version ;
2.  enregistrer le commit de chaque audit ;
3.  conserver les règles et versions d'outils ;
4.  comparer les statuts exigence par exigence ;
5.  identifier les constats ouverts, corrigés, réapparus ou contestés ;
6.  suivre les actions de remédiation ;
7.  distinguer les changements réels des changements de méthode ou de
    référentiel.

Une évolution de statut ne doit pas être considérée comme une
amélioration si elle résulte simplement d'un changement de périmètre ou
de méthode.

## 12. Gestion des erreurs et cas particuliers

Le processus doit traiter explicitement les situations suivantes :

  -----------------------------------------------------------------------
  Situation                           Comportement attendu
  ----------------------------------- -----------------------------------
  Repository inaccessible             Arrêt de l'audit et rapport d'échec
                                      de collecte

  Commit introuvable                  Ne pas substituer silencieusement
                                      une autre référence

  Référentiel absent                  Demander le référentiel ou exécuter
                                      uniquement un diagnostic
                                      exploratoire clairement identifié

  Build impossible                    Consigner l'erreur ; poursuivre les
                                      contrôles statiques autorisés

  Outil indisponible                  Marquer les contrôles concernés
                                      comme non exécutés

  Code généré important               Documenter l'inclusion ou
                                      l'exclusion

  Dépendance externe inaccessible     Signaler la limite et éviter toute
                                      conclusion non étayée

  Exigence ambiguë                    Demander clarification ou marquer
                                      non vérifiable

  Preuve contradictoire               Conserver les deux éléments et
                                      demander une revue

  Secret détecté                      Masquer la valeur et signaler
                                      uniquement le chemin et le type de
                                      risque

  Résultat IA non confirmé            Le présenter comme hypothèse,
                                      jamais comme fait établi
  -----------------------------------------------------------------------

## 13. Critères d'acceptation du processus

Le processus est considéré comme opérationnel lorsque :

1.  il accepte un repository Java ou .NET identifié par commit ;
2.  il inventorie les technologies et composants principaux ;
3.  il génère une cartographie architecturale sourcée ;
4.  il importe un référentiel d'exigences structuré ;
5.  il évalue chaque exigence avec un statut défini ;
6.  il rattache les constats à des preuves vérifiables ;
7.  il distingue les contrôles exécutés des contrôles non exécutés ;
8.  il produit un registre de risques et des recommandations priorisées
    ;
9.  il génère un DOCX lisible et complet ;
10. il conserve les données nécessaires à la reproduction et à la
    comparaison ;
11. il permet une validation humaine et l'enregistrement des dérogations
    ;
12. il n'expose pas de secrets dans les rapports ou les traces.

## 14. Plan de mise en œuvre recommandé

### Lot 1 --- Socle d'audit

-   définir le manifeste d'audit ;
-   prendre en charge les repositories GitHub et locaux ;
-   inventorier les technologies et modules ;
-   définir le modèle de données des exigences, preuves et constats ;
-   générer un premier rapport Word.

**Résultat :** audit exploratoire documenté, sans prétendre à une
conformité complète.

### Lot 2 --- Analyse Java et .NET

-   intégrer les analyseurs de dépendances ;
-   intégrer ArchUnit pour Java ;
-   intégrer NetArchTest ou ArchUnitNET pour .NET ;
-   intégrer les analyses statiques et de dépendances ;
-   normaliser les sorties d'outils.

**Résultat :** contrôles déterministes et preuves techniques.

### Lot 3 --- Moteur de conformité

-   importer les référentiels Word, Excel ou Markdown ;
-   décomposer les exigences complexes ;
-   associer méthodes de vérification et preuves attendues ;
-   évaluer les statuts ;
-   produire une matrice complète ;
-   intégrer la revue humaine.

**Résultat :** audit de conformité reproductible.

### Lot 4 --- Analyse IA avancée

-   analyser les responsabilités et frontières architecturales ;
-   confronter documentation et code ;
-   identifier les risques transverses ;
-   proposer des architectures cibles ;
-   générer des recommandations contextualisées ;
-   améliorer la qualité des justifications.

**Résultat :** audit architectural approfondi assisté par IA.

### Lot 5 --- Industrialisation

-   historiser les audits ;
-   comparer les versions ;
-   gérer les référentiels versionnés ;
-   exposer les capacités via MCP ;
-   intégrer les workflows GitHub ;
-   sécuriser l'exécution et la conservation des preuves ;
-   mettre en place des indicateurs de qualité du processus.

**Résultat :** capacité d'audit réutilisable dans une démarche de
gouvernance logicielle.

## 15. Positionnement des outils open source

Les projets et outils suivants constituent des candidats à évaluer, et
non une liste de dépendances obligatoires :

  -----------------------------------------------------------------------
  Besoin                  Candidat                Rôle dans le processus
  ----------------------- ----------------------- -----------------------
  Audit IA de repository  QA Agent                Piste pour l'analyse et
                                                  la restitution Word, https://github.com/i2e-ailab/QA-Agent-Public

  Audit structuré         Project Audit Skill     Base de workflow
                                                  d'inspection et de
                                                  constats

  Contrôles configurables Engineering Audit       Référentiel et règles
                                                  d'audit

  Couverture              Godaudits               Catalogue de contrôles
  multi-domaines                                  à évaluer

  Graphe de code          GitNexus                Exploration des
                                                  dépendances et
                                                  relations

  Règles Java             ArchUnit                Tests d'architecture
                                                  Java

  Règles .NET             NetArchTest /           Tests d'architecture
                          ArchUnitNET             .NET

  Qualité et sécurité     SonarQube               Analyse statique et
                                                  qualité

  Rapport Word            `python-docx`           Génération du document
                                                  final
  -----------------------------------------------------------------------

Les dépôts, licences, versions, capacités réelles, modes d'installation
et niveaux de maintenance doivent être vérifiés avant toute sélection.
Une démonstration réussie sur un petit repository ne suffit pas à
valider un outil pour un usage industriel.

## 16. Décision d'architecture recommandée

La solution cible doit être un **processus d'audit piloté par un
orchestrateur IA, appuyé sur des analyseurs déterministes et un
référentiel versionné**.

Les principes structurants sont :

1.  Le repository et le commit constituent la base factuelle de l'audit.
2.  Le référentiel d'exigences est explicite, versionné et indépendant
    du modèle.
3.  Les contrôles déterministes produisent les preuves reproductibles.
4.  L'IA assure l'interprétation contextualisée et la rédaction, sans
    inventer de preuves.
5.  Chaque conclusion est reliée à une exigence, un constat et une
    preuve.
6.  Les cas ambigus, critiques et non vérifiables font l'objet d'une
    revue humaine.
7.  Le rapport Word est généré à partir de données structurées et d'un
    modèle documentaire.
8.  Les résultats sont historisés pour permettre les comparaisons dans
    le temps.

Cette approche permet de couvrir les applications Java et .NET avec un
socle commun, tout en conservant des contrôles adaptés à chaque
écosystème. Elle fournit une base crédible pour industrialiser les
audits d'architecture et les intégrer à une démarche de gouvernance du
système d'information.

------------------------------------------------------------------------

## Annexe A --- Checklist de lancement

-   [ ] Repository et commit identifiés
-   [ ] Périmètre inclus et exclu défini
-   [ ] Référentiel d'exigences fourni et versionné
-   [ ] Contexte applicatif collecté
-   [ ] Outils et commandes autorisés
-   [ ] Contraintes de confidentialité validées
-   [ ] Environnement d'analyse isolé
-   [ ] Identifiant d'audit créé
-   [ ] Emplacement des preuves défini
-   [ ] Responsable de validation identifié

## Annexe B --- Checklist de clôture

-   [ ] Inventaire technique complet ou limites documentées
-   [ ] Architecture existante cartographiée
-   [ ] Contrôles exécutés et versions enregistrés
-   [ ] Toutes les exigences évaluées ou explicitement non vérifiables
-   [ ] Preuves associées aux constats
-   [ ] Criticités justifiées
-   [ ] Recommandations reliées aux constats
-   [ ] Revue humaine réalisée sur les points requis
-   [ ] DOCX ouvert et vérifié
-   [ ] Données structurées et artefacts archivés
-   [ ] Limites et exclusions présentes dans le rapport
