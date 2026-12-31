"""Impact, correction, exemple, risque et charge de chaque règle de la pré-évaluation.

Ces textes valent pour la règle, pas pour le projet : l'auditeur les adapte. La charge est un ordre de grandeur
pour quelques occurrences, multiplié quand elles sont nombreuses.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import re

from myarchitec.common.governance import is_open_finding
from myarchitec.common.models import Confidence, EffortEstimate, Finding, FindingStatus, Priority, RemediationAction, RiskItem, Severity

# Thème -> risque pour l'activité.
RISKS = {
    "secrets": "Un secret lisible dans le dépôt donne accès aux systèmes qu'il protège à toute personne ayant le code.",
    "intrusion": "Un attaquant exploite un accès trop ouvert ou une entrée non contrôlée pour lire ou modifier des données.",
    "tiers": "Un composant tiers vulnérable, modifié ou non maîtrisé entre dans la livraison sans être vu.",
    "conteneurs": "Une charge compromise ou mal bornée prend la main sur son nœud ou prive les autres de ressources.",
    "rgpd": "Des données personnelles sont exposées ou conservées hors du cadre prévu, avec un risque de sanction.",
    "cascade": "La lenteur ou la panne d'un service tiers bloque l'application, puis ses appelants.",
    "messages": "Des messages sont perdus, rejoués ou bloqués sans que l'exploitation le voie.",
    "contrats": "Un échange entre deux applications échoue ou perd des données, car l'une a changé sans l'autre.",
    "donnees": "Des données sont perdues ou incohérentes après un changement de schéma, une écriture rejouée ou une transaction inefficace.",
    "lenteur": "Les temps de réponse se dégradent quand le volume ou le trafic augmente.",
    "obsolescence": "Un composant hors support ne reçoit plus de correctif de sécurité et bloque les montées de version.",
    "evolution": "Chaque évolution coûte plus cher et provoque plus de régressions, car le code est difficile à isoler et à tester.",
    "diagnostic": "Un incident dure plus longtemps, car les erreurs ne laissent pas de trace exploitable.",
    "accessibilite": "Des utilisateurs en situation de handicap ne peuvent pas se servir de l'application, malgré l'obligation légale.",
}

# Thème -> nom court, pour la matrice des risques.
RISK_NAMES = {
    "secrets": "Secrets exposés",
    "intrusion": "Intrusion",
    "tiers": "Composant tiers piégé",
    "conteneurs": "Conteneurs mal bornés",
    "rgpd": "Données personnelles",
    "cascade": "Panne en cascade",
    "messages": "Messages perdus",
    "contrats": "Contrats rompus",
    "donnees": "Données incohérentes",
    "lenteur": "Lenteur sous charge",
    "obsolescence": "Fin de support",
    "evolution": "Évolutions coûteuses",
    "diagnostic": "Incidents mal tracés",
    "accessibilite": "Accessibilité",
}


@dataclass(frozen=True)
class Guide:
    risk: str
    action: str
    impact: str
    fix: str
    example: str = ""
    days: tuple[float, float] = (0.5, 1)


GUIDES: dict[str, Guide] = {
    "SEC-001": Guide("secrets", "Retirer et renouveler les secrets du dépôt",
                     "Toute personne ayant accès au dépôt ou à son historique peut utiliser ce secret, même après sa suppression du fichier.",
                     "Renouveler le secret, le lire depuis l'environnement ou un coffre, puis bloquer les prochains en intégration continue.",
                     "password: ${DB_PASSWORD}", (0.5, 2)),
    "SEC-002": Guide("secrets", "Retirer les mots de passe par défaut",
                     "Sans la variable d'environnement, l'application démarre avec un mot de passe que tout lecteur du dépôt connaît, sans le signaler.",
                     "Ne pas donner de valeur de repli : le démarrage échoue si la variable manque. Réserver la valeur locale à un profil de développement.",
                     "password: ${DB_PASSWORD}", (0.5, 1)),
    "CONTAINER-003": Guide("secrets", "Sortir les secrets des images",
                           "Une valeur passée par ENV ou ARG reste lisible dans les couches de l'image (`docker history`).",
                           "La fournir à l'exécution, ou par un secret de construction.", "RUN --mount=type=secret,id=token ./build.sh"),
    "ARCH-001": Guide("intrusion", "Contrôler l'accès aux routes d'écriture",
                      "Toute personne qui atteint l'application peut créer, modifier ou supprimer ces données.",
                      "Exiger une identité et un droit sur chaque route d'écriture, ou écrire quel composant en amont s'en charge.",
                      "api.MapPut(\"/items\", Update).RequireAuthorization()", (1, 5)),
    "ARCH-002": Guide("intrusion", "Dire ce qui protège l'application, ou l'authentifier",
                      "Toute personne qui atteint l'application peut tout y faire : la sécurité repose entièrement sur le réseau.",
                      "Placer l'application derrière un composant qui authentifie et l'écrire dans le dossier, ou ajouter une authentification.", days=(1, 10)),
    "ARCH-003": Guide("donnees", "Ne pas rejouer les écritures dans la passerelle",
                      "Une écriture faite deux fois crée un doublon, que l'utilisateur ou l'exploitant découvre plus tard.",
                      "Limiter le rejeu aux lectures, ou donner à chaque écriture une clé que le service reconnaît.", "methods: GET", (0.5, 2)),
    "ARCH-004": Guide("donnees", "Ne pas rejouer les écritures dans le client HTTP",
                      "Une écriture faite deux fois crée un doublon si le service appelé ne reconnaît pas la répétition.",
                      "Écarter les écritures du rejeu, ou vérifier que chaque service appelé reconnaît une répétition.",
                      "http.AddStandardResilienceHandler(o => o.Retry.DisableForUnsafeHttpMethods())", (0.5, 2)),
    "ARCH-005": Guide("contrats", "Nommer le propriétaire de la base partagée",
                      "Une application modifie le schéma et l'autre tombe en erreur, car rien ne les oblige à être livrées ensemble.",
                      "Nommer l'application qui possède le schéma, puis faire passer l'autre par une API ou une vue stable, ou accepter la livraison groupée.", days=(1, 10)),
    "ARCH-006": Guide("donnees", "Sortir la migration du démarrage",
                      "Une migration qui échoue empêche l'application de démarrer, et son compte garde le droit de modifier le schéma.",
                      "Jouer la migration dans une étape de déploiement, avec un compte à part.", "dotnet ef migrations bundle", (1, 3)),
    "JAVA-007": Guide("intrusion", "Resserrer la configuration de sécurité Spring",
                      "Des routes répondent sans authentification, ou acceptent des requêtes venues d'autres sites.",
                      "Exiger l'authentification par défaut et n'ouvrir que les routes publiques nommées. Désactiver CSRF seulement pour une API sans cookie.",
                      '.requestMatchers("/actuator/health").permitAll().anyRequest().authenticated()', (1, 3)),
    "DOTNET-003": Guide("intrusion", "Resserrer la sécurité ASP.NET",
                        "Des routes répondent sans authentification, ou acceptent des appels de n'importe quel site.",
                        "Nommer les origines autorisées et réserver `[AllowAnonymous]` aux routes publiques.",
                        'policy.WithOrigins("https://app.exemple.fr")', (1, 3)),
    "DOTNET-005": Guide("intrusion", "Vérifier les routes ouvertes sans authentification",
                        "Une route `[AllowAnonymous]` qui n'est pas publique répond à tout le monde.",
                        "Réserver `[AllowAnonymous]` aux routes publiques et exiger l'authentification par défaut.", days=(0.5, 1)),
    "SQL-001": Guide("intrusion", "Passer les valeurs SQL en paramètres",
                     "Une valeur venue de l'extérieur peut changer la requête, donc lire ou modifier d'autres données.",
                     "Utiliser des requêtes à paramètres. Pour un nom de table ou de colonne, choisir dans une liste fermée.",
                     'cursor.execute("SELECT * FROM users WHERE id = %s", (user_id,))', (0.5, 2)),
    "TLS-001": Guide("intrusion", "Rétablir la vérification des certificats",
                     "Un intermédiaire peut se faire passer pour le serveur, lire les échanges et les modifier.",
                     "Vérifier les certificats, et ajouter l'autorité interne au magasin de confiance si besoin.",
                     'requests.get(url, verify="/etc/ssl/certs/ca-interne.pem", timeout=5)', (0.5, 2)),
    "CORS-001": Guide("intrusion", "Nommer les origines autorisées",
                      "N'importe quel site peut appeler l'API depuis le navigateur d'un utilisateur.",
                      "Lister les origines autorisées, par environnement.", 'allow_origins=["https://app.exemple.fr"]', (0.5, 1)),
    "PY-002": Guide("intrusion", "Remplacer la désérialisation dangereuse",
                    "Un contenu fabriqué exécute du code à la lecture.",
                    "Utiliser `yaml.safe_load` ou JSON. Garder `pickle` pour des fichiers produits et stockés par l'application seule.",
                    "yaml.safe_load(contenu)", (0.5, 2)),
    "PY-004": Guide("intrusion", "Couper le mode debug",
                    "La page d'erreur montre le code et la configuration ; avec Flask, elle permet d'exécuter du code.",
                    "Lire le mode debug depuis l'environnement, désactivé par défaut.", 'DEBUG = os.getenv("DEBUG") == "1"'),
    "FE-H03": Guide("intrusion", "Vérifier les contournements de la protection d'Angular",
                    "Un contenu marqué comme sûr s'affiche sans nettoyage : s'il vient d'un utilisateur, il exécute son script.",
                    "Réserver `bypassSecurityTrust…` à un contenu constant ou déjà assaini.", days=(0.5, 1)),
    "JAVA-006": Guide("intrusion", "Limiter les endpoints Actuator exposés",
                      "`env`, `heapdump` ou `loggers` livrent la configuration et la mémoire du service à qui atteint le port.",
                      "N'exposer que les endpoints utiles, sur un port de gestion filtré.",
                      "management.endpoints.web.exposure.include: health,prometheus", (0.5, 1)),
    "KAFKA-002": Guide("intrusion", "Limiter les classes Kafka désérialisables",
                       "Un message forgé peut faire instancier une classe quelconque du service.",
                       "Lister les paquets du contrat d'événement.", "spring.json.trusted.packages: com.exemple.events"),
    "AI-H01": Guide("intrusion", "Encadrer l'exécution dynamique",
                    "Un texte contrôlé par un tiers peut devenir une commande exécutée par le service.",
                    "Remplacer l'interpréteur par une liste d'actions autorisées, sans shell, avec des arguments validés.",
                    'subprocess.run(["git", "log", ref], shell=False)', (1, 4)),
    "FE-H01": Guide("intrusion", "Assainir le HTML injecté dans la page",
                    "Un contenu saisi par un utilisateur peut exécuter du script dans la session d'un autre.",
                    "Afficher du texte, ou assainir le HTML avant de l'insérer.", "el.innerHTML = DOMPurify.sanitize(html)", (0.5, 2)),
    "RGPD-002": Guide("intrusion", "Chiffrer les échanges réseau",
                      "Les données et les identifiants circulent en clair ou sans vérification du serveur.",
                      "Passer à TLS et vérifier le certificat, y compris vers la base.", "jdbc:mysql://db/app?sslMode=VERIFY_IDENTITY", (1, 3)),
    "SC-H01": Guide("tiers", "Vérifier les scripts téléchargés avant de les exécuter",
                    "Un script modifié à la source s'exécute tel quel dans la chaîne de construction.",
                    "Télécharger une version fixe, contrôler son empreinte, puis l'exécuter.", 'echo "<sha256>  install.sh" | sha256sum -c'),
    "SC-H02": Guide("tiers", "Épingler les actions GitHub par empreinte de commit",
                    "Une étiquette comme `v4` peut être déplacée vers un code malveillant, qui lirait les secrets de la chaîne.",
                    "Citer le commit complet et laisser Dependabot ou Renovate le mettre à jour.", "uses: actions/checkout@<sha de 40 caractères> # v4"),
    "OBS-001": Guide("tiers", "Figer les versions des dépendances",
                     "Deux constructions du même commit peuvent livrer un code différent.",
                     "Remplacer SNAPSHOT, LATEST et les plages par une version publiée, avec un fichier de verrouillage."),
    "CONTAINER-001": Guide("tiers", "Figer la version des images de base",
                           "L'image change sans que le dépôt change : la construction n'est pas reproductible et une régression est difficile à dater.",
                           "Citer une version précise, si possible avec son empreinte.", "FROM eclipse-temurin:21.0.5_11-jre@sha256:…"),
    "CONTAINER-002": Guide("conteneurs", "Exécuter les conteneurs sans le compte root",
                           "Une faille dans l'application donne les droits root dans le conteneur, premier pas vers le nœud.",
                           "Créer un utilisateur dédié et le déclarer avant le lancement.", "USER 10001"),
    "K8S-001": Guide("conteneurs", "Compléter les manifestes Kubernetes",
                     "Sans sondes, un pod bloqué reçoit encore du trafic. Sans limites, il peut priver ses voisins de ressources.",
                     "Déclarer les sondes, les requêtes et limites, et `runAsNonRoot` pour chaque conteneur.",
                     "securityContext: { runAsNonRoot: true, allowPrivilegeEscalation: false }", (1, 3)),
    "ECO-H01": Guide("conteneurs", "Borner la mémoire de la JVM en conteneur",
                     "La JVM peut dépasser la limite du conteneur et être arrêtée, ou n'utiliser qu'un quart de la mémoire payée.",
                     "Fixer la part de mémoire du tas et mesurer sous charge.", 'ENV JAVA_TOOL_OPTIONS="-XX:MaxRAMPercentage=75"'),
    "RGPD-001": Guide("rgpd", "Masquer les données personnelles dans les journaux",
                      "Les journaux sont copiés, conservés et lus plus largement que la base : la donnée échappe aux droits d'accès et à l'effacement.",
                      "Journaliser un identifiant technique ou une valeur masquée.", 'log.info("client {}", client.getId())', (0.5, 2)),
    "RGPD-003": Guide("rgpd", "Protéger les exports de données personnelles",
                      "Un fichier exporté sort du contrôle d'accès et de la durée de conservation de l'application.",
                      "Limiter les champs, masquer ou chiffrer, et dater la suppression du fichier.", days=(1, 3)),
    "JAVA-002": Guide("cascade", "Fixer les délais des clients HTTP",
                      "Sans délai, un appel bloqué garde son fil : la panne du service appelé devient celle de l'appelant.",
                      "Fixer un délai de connexion et de réponse, puis un disjoncteur sur les appels critiques.",
                      "HttpClient.create().responseTimeout(Duration.ofSeconds(2))", (0.5, 2)),
    "PY-001": Guide("cascade", "Fixer les délais des appels HTTP Python",
                    "`requests` et `urllib` attendent sans limite : un service lent bloque les processus de l'application.",
                    "Donner un délai à chaque appel, court pour la connexion.", "requests.get(url, timeout=(2, 5))", (0.5, 1)),
    "DOTNET-001": Guide("cascade", "Passer par IHttpClientFactory",
                        "Créer un `HttpClient` par appel épuise les ports sous charge ; un client unique ignore les changements DNS.",
                        "Déclarer un client nommé, avec délai et reprise.", "services.AddHttpClient<StockClient>().AddStandardResilienceHandler()", (0.5, 2)),
    "AI-H02": Guide("cascade", "Encadrer les appels au modèle de langage",
                    "Un appel sans délai ni budget peut bloquer le service ou faire dériver la facture, et envoyer des données non prévues.",
                    "Passer par un client commun qui fixe le délai, le nombre de jetons, le filtrage et la trace.", days=(1, 3)),
    "KAFKA-001": Guide("messages", "Valider les offsets après traitement",
                       "L'offset peut être validé avant la fin du traitement : un arrêt fait perdre le message.",
                       "Désactiver l'auto-commit et valider après succès, avec un traitement idempotent.",
                       "enable.auto.commit: false", (0.5, 2)),
    "KAFKA-003": Guide("messages", "Borner les reprises Kafka",
                       "Un message impossible à traiter bloque sa partition sans fin.",
                       "Limiter les essais, puis écrire dans une file de rejets surveillée.",
                       "new DefaultErrorHandler(new DeadLetterPublishingRecoverer(template), new FixedBackOff(1000L, 3))", (0.5, 2)),
    "FLOW-KAFKA-001": Guide("evolution", "Séparer les bases partagées entre services",
                            "Un changement de schéma pour un service peut casser l'autre : ils ne se livrent plus séparément.",
                            "Donner un propriétaire à chaque table, puis remplacer les lectures croisées par une API ou un événement.", days=(5, 20)),
    "FLOW-KAFKA-002": Guide("messages", "Traiter la file de rejets",
                            "Les messages rejetés s'accumulent puis expirent sans que personne ne les relise.",
                            "Nommer un responsable, poser une alerte sur le volume et prévoir le rejeu.", days=(0.5, 2)),
    "FLOW-KAFKA-003": Guide("messages", "Justifier la boucle sur le topic",
                            "Un message peut tourner sans fin ou être traité deux fois.",
                            "Documenter la raison de la boucle, borner les passages et rendre la lecture idempotente.", days=(0.5, 2)),
    "FLOW-KAFKA-004": Guide("evolution", "Identifier les consommateurs des topics",
                            "Le format de l'événement ne peut pas évoluer sans risque tant que ses lecteurs sont inconnus.",
                            "Recenser les consommateurs externes, ou arrêter la production inutile."),
    "FLOW-KAFKA-005": Guide("messages", "Ajouter une file de rejets",
                            "Un message en erreur est perdu ou bloque la partition.",
                            "Déclarer un nombre d'essais et une file de rejets.", '@RetryableTopic(attempts = "3")', (0.5, 2)),
    "FLOW-KAFKA-006": Guide("messages", "Terminer la chaîne de reprise par une file de rejets",
                            "Après le dernier essai, le message disparaît sans trace.", "Écrire dans une file de rejets après le dernier essai.", days=(0.5, 2)),
    "FLOW-KAFKA-007": Guide("messages", "Donner un groupe à chaque consommateur",
                            "Un consommateur sans groupe perd sa position au redémarrage et ne se répartit pas.",
                            "Déclarer un groupe stable, propre au service.", "spring.kafka.consumer.group-id: commandes"),
    "FLOW-KAFKA-008": Guide("messages", "Choisir une clé de partitionnement",
                            "Sans clé, deux événements du même objet peuvent être lus dans le désordre.",
                            "Utiliser l'identifiant de l'objet comme clé, si l'ordre compte.", "template.send(topic, commande.getId(), event)"),
    "FLOW-KAFKA-009": Guide("messages", "Nettoyer ou relier les groupes orphelins",
                            "Un groupe sans lecture connue fausse la surveillance du retard.",
                            "Relier le groupe à son consommateur ou le supprimer."),
    "FLOW-KAFKA-010": Guide("messages", "Fiabiliser les producteurs Kafka",
                            "Un message peut être perdu ou doublé alors que l'application le croit envoyé.",
                            "Exiger la confirmation de tous les réplicas et garder l'idempotence.", "spring.kafka.producer.acks: all"),
    "FLOW-KAFKA-011": Guide("messages", "Fiabiliser les consommateurs Kafka",
                            "Un message en cours de traitement peut être perdu, relu ou bloquer sa partition.",
                            "Valider la position après le traitement et prévoir une sortie pour les messages illisibles.",
                            "spring.kafka.consumer.enable-auto-commit: false"),
    "FLOW-KAFKA-012": Guide("intrusion", "Protéger les échanges avec Kafka",
                            "Les messages peuvent être lus, modifiés ou forgés sur le réseau.",
                            "Chiffrer et authentifier la connexion, et n'accepter que les types d'événements attendus.",
                            "security.protocol: SASL_SSL", (1, 3)),
    "BATCH-001": Guide("messages", "Sécuriser les traitements planifiés",
                       "Un traitement rejoué ou lancé deux fois peut produire des doublons, et son échec passer inaperçu.",
                       "Rendre le traitement idempotent, poser un verrou entre instances et une alerte sur l'échec.", days=(1, 3)),
    "BATCH-002": Guide("messages", "Contrôler les échanges de fichiers",
                       "Un fichier tronqué, absent ou reçu deux fois est traité sans alerte.",
                       "Vérifier l'empreinte et le nombre de lignes, accuser réception et prévoir le rejeu.", days=(1, 4)),
    "JAVA-010": Guide("messages", "Borner les traitements asynchrones",
                      "Une exception est perdue, et une tâche planifiée s'exécute sur chaque instance.",
                      "Déclarer un exécuteur borné, un traitement des erreurs et un verrou entre instances.",
                      '@SchedulerLock(name = "purge")', (0.5, 2)),
    "JAVA-004": Guide("donnees", "Confier le schéma à des migrations versionnées",
                      "Hibernate modifie la base au démarrage, sans revue ni retour arrière.",
                      "Passer à `validate` et versionner le schéma avec Flyway ou Liquibase.", "spring.jpa.hibernate.ddl-auto: validate", (1, 3)),
    "DOTNET-004": Guide("donnees", "Sortir les migrations du démarrage",
                        "Plusieurs instances peuvent migrer en même temps, avec des droits de schéma donnés à l'application.",
                        "Appliquer les migrations dans une étape de déploiement.", "dotnet ef migrations bundle", (1, 2)),
    "PY-003": Guide("donnees", "Confier le schéma à Alembic",
                    "`create_all` crée les tables manquantes mais ne modifie jamais les autres : le schéma réel s'écarte du code.",
                    "Créer et faire évoluer le schéma par des migrations versionnées ; garder `create_all` aux tests.", "alembic upgrade head", (1, 3)),
    "SQL-002": Guide("donnees", "Confier ces tables à des migrations versionnées",
                     "Le code crée la table si elle manque, mais personne ne relit ni ne rejoue l'évolution de son schéma.",
                     "Déplacer les `CREATE TABLE` dans des migrations versionnées (Flyway, Liquibase, EF Core), jouées à la livraison.",
                     "V1__creer_tables.sql", (1, 3)),
    "NODE-001": Guide("donnees", "Sortir le schéma du démarrage de Node",
                      "L'outil modifie la base au démarrage et peut supprimer une colonne, sans relecture ni retour arrière.",
                      "Désactiver `synchronize` et passer par des migrations versionnées.", "synchronize: false, migrationsRun: true", (1, 3)),
    "JAVA-003": Guide("donnees", "Rendre les transactions effectives",
                      "Spring n'ouvre pas de transaction sur une méthode privée ou finale : une erreur laisse une écriture partielle.",
                      "Porter l'annotation sur la méthode publique appelée depuis un autre composant."),
    "JAVA-005": Guide("lenteur", "Charger seulement les données utiles",
                      "Chaque lecture ramène des objets liés dont personne n'a besoin, ou déclenche des requêtes pendant l'affichage.",
                      "Passer en chargement différé et demander les liens par requête. Désactiver open-in-view.",
                      '@EntityGraph(attributePaths = "lignes")', (1, 3)),
    "DOTNET-002": Guide("lenteur", "Rendre les appels asynchrones de bout en bout",
                        "Un fil bloqué sur `.Result` peut épuiser le pool ou provoquer un interblocage.",
                        "Propager `await` jusqu'au contrôleur.", "var stock = await client.GetStockAsync(id);", (0.5, 3)),
    "EOL-001": Guide("obsolescence", "Migrer les versions hors support",
                     "Les failles publiées ne sont plus corrigées par l'éditeur.",
                     "Planifier la montée vers une version supportée, avec tests de non-régression.", days=(3, 15)),
    "EOL-002": Guide("obsolescence", "Planifier la montée des versions en fin de support",
                     "La migration devra se faire dans l'urgence si elle n'est pas inscrite au calendrier.",
                     "Inscrire la montée de version avant la date de fin de support.", days=(2, 10)),
    "LEGACY-001": Guide("obsolescence", "Cadrer la sortie des composants anciens",
                        "Les compétences et les correctifs se raréfient, et le composant bloque le reste.",
                        "Isoler le composant derrière une interface et dater son remplacement.", days=(3, 15)),
    "CONTRACT-HTTP": Guide("contrats", "Remettre l'appel et l'API d'accord",
                           "L'appel échoue, ou un champ arrive vide sans erreur visible.",
                           "Convenir du contrat avec l'équipe de l'autre dépôt, corriger le côté en retard, puis poser un test de contrat des deux côtés.", days=(0.5, 3)),
    "CONTRACT-MESSAGE": Guide("contrats", "Remettre l'émetteur et le lecteur du message d'accord",
                              "Le lecteur rejette le message, ou traite un champ vide sans le signaler.",
                              "Convenir du schéma avec l'équipe de l'autre dépôt, corriger le côté en retard, puis contrôler la compatibilité du schéma en intégration continue.", days=(0.5, 3)),
    "DEP-CYCLE-MODULE": Guide("evolution", "Casser les cycles entre modules",
                              "Ces modules ne peuvent être ni testés, ni livrés, ni remplacés séparément.",
                              "Extraire le contrat commun dans un module dont les deux dépendent, ou inverser une dépendance par une interface.", days=(2, 8)),
    "DEP-CYCLE-PACKAGE": Guide("evolution", "Casser les cycles entre paquets",
                               "Une modification dans l'un des paquets peut obliger à changer l'autre : la frontière n'existe plus.",
                               "Déplacer la classe partagée dans le paquet le plus stable, ou inverser une dépendance par une interface, puis poser un test d'architecture.",
                               'slices().matching("com.exemple.(*)..").should().beFreeOfCycles()', (0.5, 2)),
    "JAVA-001": Guide("evolution", "Passer à l'injection par constructeur",
                      "Les dépendances sont cachées et la classe ne se teste pas sans démarrer Spring.",
                      "Déclarer les dépendances `final` et les recevoir par le constructeur."),
    "AST-ENTITY-EXPOSED": Guide("evolution", "Séparer l'API des entités de persistance",
                                "Renommer une colonne change l'API, et un champ sensible ajouté à l'entité est publié sans le vouloir.",
                                "Exposer un objet dédié et convertir à la frontière.", "record ClientDto(Long id, String nom) {}", (1, 4)),
    "AST-LONG-METHOD": Guide("evolution", "Découper les méthodes trop longues",
                             "Une méthode longue mêle plusieurs règles : la modifier risque d'en casser une autre.",
                             "Extraire une méthode par étape, après avoir couvert le comportement par des tests.", days=(1, 3)),
    "AST-COMPLEXITY": Guide("evolution", "Simplifier les méthodes trop complexes",
                            "Trop de chemins à tester : certains cas ne sont jamais vérifiés.",
                            "Sortir tôt des cas particuliers et extraire les branches en méthodes nommées.", days=(1, 3)),
    "AST-GOD-CLASS": Guide("evolution", "Découper les classes trop volumineuses",
                           "La classe change pour des raisons sans lien : conflits et régressions s'y concentrent.",
                           "Séparer les responsabilités, en commençant par celle qui change le plus.", days=(2, 6)),
    "JAVA-008": Guide("diagnostic", "Ne plus ignorer les exceptions", "L'erreur disparaît : le traitement semble réussi alors qu'il a échoué.",
                      "Journaliser avec le contexte et propager, ou écrire pourquoi l'erreur est sans effet.",
                      'throw new CommandeException("commande " + id, e);'),
    "JAVA-009": Guide("diagnostic", "Remplacer les sorties console par le journal",
                      "Le message n'a ni niveau, ni horodatage, ni identifiant de corrélation : il est perdu pour la supervision.",
                      "Utiliser SLF4J.", 'log.error("échec de la commande {}", id, e);'),
    "DOTNET-006": Guide("diagnostic", "Remplacer Console par ILogger",
                        "Ces lignes échappent aux niveaux, au format et à la collecte des journaux.",
                        "Injecter `ILogger<T>` et journaliser avec des paramètres nommés.", 'logger.LogInformation("Commande {Id} créée", id);', (0.5, 1)),
    "FE-H02": Guide("accessibilite", "Ajouter un texte de remplacement aux images",
                    "Un lecteur d'écran annonce le nom du fichier, ou rien.",
                    "Décrire l'image, ou laisser `alt` vide si elle est décorative.", '<img src="plan.png" alt="Plan du site">'),
    "TOOL-VULN": Guide("tiers", "Mettre à jour les dépendances vulnérables",
                       "Une faille publiée, donc connue des attaquants, est présente dans la livraison.",
                       "Monter vers la version corrigée citée par le scanner, ou documenter pourquoi la faille n'est pas exploitable.", days=(0.5, 3)),
    "TOOL-DOCKER": Guide("conteneurs", "Corriger les écarts du Dockerfile",
                         "L'image est plus lourde, moins reproductible ou plus exposée que nécessaire.",
                         "Appliquer la règle citée par hadolint."),
    "TOOL-CONFIG": Guide("conteneurs", "Corriger la configuration des conteneurs",
                         "Le conteneur a plus de droits que nécessaire, ou rien ne borne ce qu'il consomme.",
                         "Appliquer la règle citée par Trivy, ou l'écarter dans `.trivyignore` avec sa raison.", days=(0.5, 2)),
    "TOOL-CLOUD": Guide("intrusion", "Resserrer la configuration de l'infrastructure",
                        "Une ressource est plus ouverte ou moins protégée que nécessaire.",
                        "Limiter les adresses et les droits, chiffrer, ou écarter la règle dans `.trivyignore` avec sa raison.", days=(0.5, 2)),
}
GUIDES["AST-EMPTY-CATCH"] = GUIDES["JAVA-008"]
GUIDES["AST-ASYNC-ANTIPATTERN"] = GUIDES["DOTNET-002"]
GUIDES["AST-TRANSACTIONAL-INVALID"] = GUIDES["JAVA-003"]

_ACTION_KEYS: dict[str, str] = {}
for _rule, _guide in GUIDES.items():
    _ACTION_KEYS.setdefault(_guide.action, _rule)

EXAMPLE = " Exemple : "
_FLOW = " du graphe des flux"
_RULE_RE = re.compile(rf"La règle (\S+)({_FLOW})? ne se déclenche plus")
_LEVELS = [Severity.LOW, Severity.MEDIUM, Severity.HIGH, Severity.CRITICAL]

GENERIC_IMPACT = "À qualifier par l'auditeur après lecture du code concerné."
GENERIC_FIX = "Confirmer ou contester l'indice ; si confirmé, corriger les occurrences listées."


def guide_for(rule_id: str, *, flow: bool = False) -> Guide | None:
    """Le guide d'une règle. ``flow`` : règle du graphe Kafka, dont les numéros recouvrent ceux des heuristiques."""
    if flow:
        return GUIDES.get(f"FLOW-{rule_id}")
    if rule_id.startswith(("GITLEAKS:", "TRUFFLEHOG:")):
        return GUIDES["SEC-001"]
    if rule_id.startswith(("TRIVY:vuln:", "OSV-SCANNER:vuln:")):
        return GUIDES["TOOL-VULN"]
    if rule_id.startswith("TRIVY:fuite:"):
        return GUIDES["SEC-001"]
    if rule_id.startswith("TRIVY:repli:"):
        return GUIDES["SEC-002"]
    if rule_id.startswith("TRIVY:config:STD-019:"):
        return GUIDES["CONTAINER-003"]
    if rule_id.startswith("TRIVY:config:STD-020:"):
        return GUIDES["TOOL-CLOUD"]
    if rule_id.startswith("TRIVY:config:"):
        return GUIDES["TOOL-CONFIG"]
    if rule_id.startswith("HADOLINT:"):
        return GUIDES["TOOL-DOCKER"]
    return GUIDES.get(rule_id)


def recommendation(guide: Guide) -> str:
    return guide.fix + (f"{EXAMPLE}`{guide.example}`" if guide.example else "")


def acceptance(rule_id: str, *, flow: bool = False) -> str:
    return f"La règle {rule_id}{_FLOW if flow else ''} ne se déclenche plus ou l'écart est justifié."


def _guide_of(finding: Finding) -> Guide | None:
    """Le critère d'acceptation porte la règle : il survit aux saisies de l'auditeur sur l'impact ou la priorité."""
    m = _RULE_RE.match(finding.acceptance_criteria)
    return guide_for(m[1], flow=bool(m[2])) if m and finding.origin == "deterministic" else None


def _level(likelihood: Severity, impact: Severity) -> Severity:
    """Même échelle que la carte des risques : la somme des deux rangs."""
    total = _LEVELS.index(likelihood) + _LEVELS.index(impact)
    return _LEVELS[0 if total <= 1 else 1 if total == 2 else 2 if total <= 4 else 3]


def _bounded(level: Severity, impact: Severity) -> Severity:
    """Un risque n'est jamais plus grave que le plus grave de ses constats."""
    return min(level, impact, key=_LEVELS.index)


def _open(finding: Finding) -> bool:
    """Une simple présence à vérifier (« observation » automatique) n'est pas un écart : ni risque, ni action."""
    return finding.status != FindingStatus.OBSERVATION and is_open_finding(finding)


def _ordered_ids(found: Sequence[Finding]) -> list[str]:
    return [f.finding_id for f in found]


def rule_theme(finding: Finding) -> str:
    """Thème de risque de la règle à l'origine du constat ; vide si elle est inconnue."""
    guide = _guide_of(finding)
    return guide.risk if guide else ""


def propose_risks_and_plan(findings: Sequence[Finding], risks: Sequence[RiskItem], plan: Sequence[RemediationAction],
                           ) -> tuple[list[RiskItem], list[RemediationAction]]:
    """Complète la saisie de l'auditeur : un risque par thème et une action par règle (``origin="deterministic"``).

    Les propositions précédentes sont recalculées. Un constat contesté, sous dérogation ou déjà rattaché à une entrée
    de l'auditeur n'en produit pas. Les identifiants viennent du thème et de la règle : ils ne changent pas d'une analyse à l'autre.
    """
    own_risks = [r for r in risks if r.origin != "deterministic"]
    own_plan = [a for a in plan if a.origin != "deterministic"]
    in_risk = {i for r in own_risks for i in r.related_findings}
    in_plan = {i for a in own_plan for i in a.related_findings}
    themes: dict[str, list[Finding]] = {}
    actions: dict[str, tuple[Guide, list[Finding]]] = {}
    for finding in findings:
        guide = _guide_of(finding)
        if guide is None or not _open(finding):
            continue
        if finding.finding_id not in in_risk:
            themes.setdefault(guide.risk, []).append(finding)
        if finding.finding_id not in in_plan:
            actions.setdefault(guide.action, (guide, []))[1].append(finding)

    new_risks = []
    for theme, found in themes.items():
        impact = _LEVELS[max(_LEVELS.index(f.severity) if f.severity in _LEVELS else 0 for f in found)]
        likelihood = Severity.HIGH if any(f.info_level == "fact" and f.confidence != Confidence.LOW for f in found) else Severity.MEDIUM
        new_risks.append(RiskItem(risk_id=f"R-{theme.upper()}", description=RISKS[theme], likelihood=likelihood, impact=impact,
                                  level=_bounded(_level(likelihood, impact), impact), related_findings=_ordered_ids(found), origin="deterministic"))
    new_risks.sort(key=lambda r: (-_LEVELS.index(r.level), -_LEVELS.index(r.impact), r.risk_id))

    new_plan = []
    for title, (guide, found) in actions.items():
        count = sum(f.occurrences or 1 for f in found)
        factor = 1 if count <= 5 else 2 if count <= 20 else 3
        priority = min((f.priority for f in found), key=lambda p: p.value)
        criteria = list(dict.fromkeys(f.acceptance_criteria for f in found))
        new_plan.append(RemediationAction(
            action_id=f"ACT-{_ACTION_KEYS[title]}", priority=priority, title=title, related_findings=_ordered_ids(found),
            effort_estimate=EffortEstimate(min_days=guide.days[0] * factor, max_days=guide.days[1] * factor),
            acceptance_criteria=criteria[0] if len(criteria) == 1 else "Les constats liés ne se déclenchent plus ou leurs écarts sont justifiés.",
            is_quick_win=priority in (Priority.P0, Priority.P1) and guide.days[1] * factor <= 1, origin="deterministic"))
    new_plan.sort(key=lambda a: (a.priority.value, a.effort_estimate.max_days, a.action_id))

    taken = {r.risk_id for r in own_risks} | {a.action_id for a in own_plan}
    return ([*own_risks, *(r for r in new_risks if r.risk_id not in taken)], [*own_plan, *(a for a in new_plan if a.action_id not in taken)])


def proposals_note(items: Sequence[RiskItem] | Sequence[RemediationAction]) -> str:
    """Phrase à placer près d'un tableau qui contient des propositions de l'outil."""
    n = sum(1 for i in items if i.origin == "deterministic")
    if not n:
        return ""
    who = "Ces lignes sont proposées" if n == len(items) else f"{n} ligne(s) sur {len(items)} sont proposées"
    return f"{who} par l'outil à partir des constats automatiques. Elles sont à valider par l'auditeur, charges comprises."
