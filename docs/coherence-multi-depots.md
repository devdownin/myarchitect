# Cohérence entre dépôts

> Guide d'[Argos Architect](../README.fr.md), de la [suite ARGOS](https://devdownin.github.io/Argos/).

Quand une application est faite de plusieurs dépôts, son dossier (`applications/<nom>/application.html` et `.docx`) contient un chapitre **« Ce qui tient ensemble, ce qui diverge »**. `index.html` en donne une ligne par application, et `application.json` le détail dans la clé `coherence`.

## Ce qui est mesuré

| Axe | Mesure | Écart |
|---|---|---|
| Socle technique | Versions des composants principaux (Java, Spring Boot, .NET, Node.js, bases, brokers…) lues dans chaque dépôt | Une autre branche que la référence. Deux correctifs d'une même branche (3.5.1 et 3.5.4) sont alignés |
| Frontières et données | Composants seuls à utiliser leurs données | Base partagée, clé étrangère vers la table d'un autre composant |
| Frontières et données | Appels HTTP et gRPC sans boucle | Composants qui s'appellent en rond |

Les contrats d'échange, les pratiques transverses, la structure du code et les décisions ne sont pas encore comparés ; le dossier le dit.

## Par rapport à quoi

1. **La cible déclarée**, si `myarchitec.coherence.yml` existe dans le dossier source ou dans la sortie.
2. **Sinon la majorité** : la branche de plus de la moitié des composants, à partir de trois composants comparés.
3. **Sinon aucune référence** : les versions sont montrées, sans taux ni écart.

La majorité n'est pas un objectif. Si sa version n'est plus maintenue, le dossier le dit et ne conseille pas d'y revenir. Une version non lue n'est pas un écart. Il n'y a pas de note globale, et le score d'audit comme le verdict CAT ne changent pas.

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
- `subject` est un produit suivi, `data` (données partagées) ou `calls` (appels en boucle).
- Sans `repositories`, l'écart est accepté pour tous les dépôts.
- Une fois la date `review` passée, l'écart revient dans la liste à examiner, avec son motif.

Le fichier vaut pour toutes les applications du dossier.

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
