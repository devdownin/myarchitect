# 03 — Spécifications techniques : <PROJECT_NAME>

## 1. Architecture logicielle & composants

`<Description de l'architecture réelle (couches, modularité, couplages internes, séparation éventuelle multi-services/monorepo).>`

```mermaid
flowchart TB
    Web["Couche Présentation / API"] --> Svc["Services Métier"]
    Svc --> Infra["Persistance / Clients / Brokers"]
```

## 2. Stack technique & versions

| Composant / Dépendance | Version exacte | Rôle | Statut EOL / Notes | Preuves |
|---|---|---|---|---|
| `<Runtime / Framework>` | `<version>` | `<Rôle>` | `<Supported / ...>` | `` `<manifest:lignes>` `` |

## 3. Interfaces, API & contrats d'événements

### Endpoints & surfaces exposées
| Type | Méthode / Outil / Topic | Chemin / Nom | Entrée / Sortie & Validation | Sécurité | Preuves |
|---|---|---|---|---|---|
| `<REST / MCP / gRPC / Queue>` | `<POST / tool / topic>` | `<Chemin>` | `<DTO / Schéma / @Valid>` | `<Auth / Public>` | `` `<fichier:lignes>` `` |

### Format des erreurs & contrats transverses
- `<Format d'erreur (RFC 9457, Map ad-hoc, etc.) et politiques CORS/TLS/Origin>` (`` `<fichier:lignes>` ``)

## 4. Modèle de données & persistance

| Support / Store | Entité / Table / Topic / Fichier | Rôle & clés | Politique transactionnelle & rétention | Preuves |
|---|---|---|---|---|
| `<PostgreSQL / File / Kafka / Cache>` | `<Nom>` | `<Clés / champs>` | `<Transactions / verrous / TTL / DDL vs migrations>` | `` `<fichier:lignes>` `` |

## 5. Exigences non fonctionnelles (sécurité, résilience, observabilité)

- **Sécurité & gestion des secrets** : `<AuthN/AuthZ, gestion secrets, DLP/sanitization>` (`` `<fichier:lignes>` ``)
- **Résilience, timeouts & limites de charge** : `<Graceful shutdown, connect/read timeouts, circuit breakers, bornes mémoire/files>` (`` `<fichier:lignes>` ``)
- **Observabilité** : `<Format logs, MDC/tracing, métriques Micrometer/Prometheus, probes liveness/readiness>` (`` `<fichier:lignes>` ``)

## 6. Build, tests, CI/CD & déploiement

- **Build & packaging** : `<Maven / Gradle / dotnet / npm / uv>` (`` `<fichier:lignes>` ``)
- **Stratégie de tests** : `<Unitaires, intégration, Testcontainers, E2E, portes qualité>` (`` `<fichier:lignes>` ``)
- **Conteneurisation, CI/CD & configuration** : `<Dockerfiles non-root/digests, workflows CI, variables env clés>` (`` `<fichier:lignes>` ``)

## 7. Dettes & risques techniques

| ID | Sévérité | Constat / Dette technique | Impact | Référence audit / Preuves |
|---|---|---|---|---|
| `<F-001>` | `<high/medium/low>` | `<Résumé technique factuel>` | `<Impact maintenabilité/sécurité/perf>` | `` `<fichier:lignes>` `` |
