# 01 — Vue d'ensemble du projet : <PROJECT_NAME>

## 1. Fiche d'identité & périmètre

- **Projet** : `<PROJECT_NAME>`
- **Topologie** : `<single_repo_remote | single_repo_local | plain_directory | monorepo | multi_microservices>`
- **Source(s)** : `<URL / chemin>` (branche `<BRANCH>`, commit / empreinte `<COMMIT_OR_SHA>`)
- **Date d'analyse** : `<YYYY-MM-DD>` · **Confiance globale** : `<high | medium | low>`
- **Audit d'architecture associé** : `<audit_id / aucun>`

### Inclus dans le périmètre
- `<Module / application / périmètre fonctionnel inclus>` (`<manifest:ligne>`)

### Hors périmètre
- `<Éléments exclus ou non observables statiquement>`

## 2. Finalité produit

`<Description factuelle de la mission du système, du problème métier résolu et des grandes capacités offertes, appuyée sur les contrôleurs/services/UI réels.>`

## 3. Acteurs & systèmes externes

### Acteurs humains et systèmes appelants
| Acteur / Client | Rôle | Surface d'accès & auth | Preuves |
|---|---|---|---|
| `<Acteur>` | `<Rôle>` | `<UI / API / MCP / Auth>` | `` `<fichier:lignes>` `` |

### Systèmes externes et dépendances runtime
| Système externe | Protocole | Usage | Preuves |
|---|---|---|---|
| `<Système>` | `<HTTP / Kafka / JDBC / ...>` | `<Usage>` | `` `<fichier:lignes>` `` |

```mermaid
flowchart LR
    Actor["Acteur"] --> System["Système cible"]
```

## 4. Cartographie applicative & flux

| ID | Application / Service | Rôle | Stack principale | Emplacement |
|---|---|---|---|---|
| `APP-01` | `<Nom>` | `<backend / frontend / worker / microservice>` | `<Java / .NET / TS / Python>` | `<chemin>` |

### Flux principaux
1. `<Flux 1 : déclencheur -> traitement -> sortie/persistance>` (`` `<fichier:lignes>` ``)

## 5. Glossaire métier & écarts documentation / code

### Glossaire
| Terme métier | Définition constatée dans le code | Preuves |
|---|---|---|
| `<Terme>` | `<Définition factuelle>` | `` `<fichier:lignes>` `` |

### Écarts constatés entre documentation et code
- `<Documentation affirmant X alors que le code implémente Y>` (`` `<doc:lignes>` `` vs `` `<code:lignes>` ``)
