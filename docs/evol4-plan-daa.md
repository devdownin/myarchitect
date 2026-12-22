# MyArchitec : plan Evol 4, documents d'architecture

**Date :** 22 décembre 2026
**Statut :** lots 1 à 3 livrés, lots 4 à 9 à faire

## Pourquoi

Un dépôt prouve comment une application est construite, rarement pourquoi elle existe. La spécification et le DAT promettaient plus que le code ne peut donner. Sur Spring PetClinic, sans LLM :

- les 17 points d'entrée donnaient 17 « cas d'usage » nommés par leur route, avec des préconditions identiques ;
- 9 axes de sécurité du DAT sur 11 étaient `UNKNOWN` ;
- la vue composants montrait `src`, pas les paquets.

## Répartition visée

| Document | Question | Source |
|---|---|---|
| **Audit** | Est-ce conforme ? | Inchangé |
| **DAA** | Comment l'application est-elle construite ? | Code |
| **DAT** | Où et comment tourne-t-elle ? | IaC, Kubernetes, Octopus, saisie humaine |
| **Spécification** (option) | Que doit-elle faire ? | LLM et validation métier |

## Règles

1. Une section sans matière n'est pas écrite. L'inconnue devient une question avec son destinataire.
2. Rien n'est compilé ni exécuté. Un nom non résolu est une limite, jamais un écart.
3. `spec-registry.json` et les identifiants `FEAT-*`, `UC-*`, `RG-*` restent : AKM v2 et la détection `STALE` en dépendent.
4. Aucun livrable existant n'est retiré avant que son remplaçant soit validé.

## Lots

| Lot | Contenu | Terminé quand | Statut |
|---|---|---|---|
| **1. Modèle de données JPA et SQL** | Entités, relations, héritage, rejeu Flyway, écarts | PetClinic sans écart sur ses 3 schémas | Livré |
| **2. DAA** | `daa.md`, `daa-knowledge.json`, CLI, MCP, `analyze`, index du dossier | Aucun diagramme Mermaid invalide sur 10 dépôts | Livré |
| **3. EF Core** | Conventions, annotations, Fluent API, `ModelSnapshot` | Bitwarden et Jellyfin conformes à leurs instantanés | Livré |
| **4. DAT recentré** | Lecture des manifestes Kubernetes et Compose, inconnues regroupées en questions | Le dossier `k8s` de PetClinic apparaît dans la vue de déploiement | À faire |
| **5. Spécification en option** | Profil `analyze` sans spécification par défaut, registre conservé | `validate-dossier` et `impact-pr` passent sans les documents 01 à 03 | À faire |
| **6. Graphe AKM et PR** | Nœuds `data_entity` et `data_store`, tables touchées par une PR, `SL-SHARED-DB` à la table | Migration de schéma `2.0` testée dans les deux sens | À faire |
| **7. Liquibase** | Rejeu des changelogs XML, YAML et SQL | Fineract comparé à son schéma | À faire |
| **8. JAX-RS** | Points d'entrée `@Path` | Fineract et openremote listent leurs routes | À faire |
| **9. DAA HTML et Word** | Portail hors ligne et `.docx`, comme les autres livrables | Navigation croisée à 5 portails | À faire |

Hors ORM (Dapper, JDBC, MyBatis, NHibernate) : après le lot 7, selon les besoins constatés.

## Limites connues

- Les routes JAX-RS ne sont pas lues : le DAA de Fineract n'annonce qu'un point d'entrée.
- Un changelog Liquibase présent suspend toute comparaison du dépôt.
- Au-delà de 30 entités, le modèle est découpé par paquet : les relations entre paquets ne sont que dans le tableau.
