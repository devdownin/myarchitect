# Référentiel standard d'architecture logicielle — v1.2

> **Source YAML canonique & packs modulaires :** le socle ci-dessous (`STD-001` à `STD-035`) est maintenu avec métadonnées enrichies (`tags`, `gate` Go/No-Go CAT, `weight`, critères d'acceptation) sous [`referentiels/`](referentiels/core.yaml) : packs par défaut (`core` + `enterprise-vap`) et 6 packs thématiques activables via `profiles` (`auto`, `all`, ou `ai-mcp`, `supply-chain-nis2`, `frontend-rgaa`, `finops-greenit`, `multitenant-sovereignty`, `release-ops`).

Évaluer chaque exigence individuellement. Adapter l'applicabilité au contexte (`NON APPLICABLE` justifié, jamais par commodité).

| ID | Axe | Exigence | Applicabilité |
|---|---|---|---|
| STD-001 | Modularité & couplage | Aucune dépendance circulaire entre modules/packages/projets. | Toujours |
| STD-002 | Modularité & couplage | Frontières de modules explicites et respectées : pas d'accès direct au schéma ou aux classes internes d'un autre module/service. | Toujours |
| STD-003 | Modularité & couplage | Les dépendances pointent vers le domaine : le domaine ne dépend ni du framework web, ni de l'ORM, ni du broker. | Si domaine non trivial |
| STD-004 | Conception & SOLID | Séparation présentation / application / domaine / infrastructure identifiable ; pas de logique métier dans les contrôleurs ou repositories. | Toujours |
| STD-005 | Conception & SOLID | Injection par constructeur ; pas d'injection sur champ, pas d'état global mutable ni de singletons statiques. | Toujours |
| STD-006 | Conception & SOLID | Gestion d'erreurs cohérente : exceptions typées, pas de `catch` muet, traduction centralisée vers les réponses d'erreur. | Toujours |
| STD-007 | API & contrats | Contrats explicites (OpenAPI/proto/AsyncAPI) et versionnés ; stratégie de compatibilité décrite. | Si API exposée |
| STD-008 | API & contrats | Validation des entrées à la frontière ; DTO distincts des entités de persistance. | Si API exposée |
| STD-009 | API & contrats | Erreurs normalisées (RFC 9457 ou équivalent) et codes HTTP cohérents. | Si API REST |
| STD-010 | Données & transactions | Migrations de schéma versionnées (Flyway/Liquibase/EF Migrations) ; pas de génération automatique de schéma en production. | Si BDD relationnelle |
| STD-011 | Données & transactions | Frontières transactionnelles explicites, au niveau service ; pas d'appel distant ni d'attente longue dans une transaction. | Si BDD |
| STD-012 | Données & transactions | Pas de N+1 ni de chargement non borné ; pagination sur les collections ; pas d'`open-in-view` sur une API. | Si ORM |
| STD-013 | Messaging | Consommateurs idempotents ; clé de partitionnement et ordre traités explicitement. | Si broker |
| STD-014 | Messaging | Retry borné avec backoff et DLQ/DLT supervisée ; politique d'acquittement explicite. | Si broker |
| STD-015 | Messaging | Schémas d'événements versionnés (Schema Registry ou équivalent) ; cohérence BDD/broker assurée (outbox ou équivalent). | Si broker |
| STD-016 | Résilience & perf | Timeouts explicites (connexion et lecture) sur tous les appels sortants (HTTP, BDD, cache, broker). | Toujours |
| STD-017 | Résilience & perf | Retries bornés avec backoff + jitter ; circuit breaker/bulkhead sur les dépendances distantes critiques. | Si appels distants |
| STD-018 | Résilience & perf | Services sans état local critique, pas de SPOF évident, arrêt gracieux configuré. | Toujours |
| STD-019 | Sécurité & secrets | Aucun secret en dur dans le code, la config versionnée, les images ou la CI ; usage d'un gestionnaire de secrets (Vault, secrets K8s chiffrés). | Toujours |
| STD-020 | Sécurité & secrets | Authentification et autorisation sur tous les endpoints non publics ; contrôle d'accès au niveau ressource/méthode ; CORS/CSRF configurés de façon intentionnelle ; TLS configuré. | Si API exposée |
| STD-021 | Sécurité & secrets | Versions de dépendances et d'images épinglées ; analyse CVE en CI ; conteneur non-root ; pas de tag `latest`. | Toujours |
| STD-022 | Observabilité | Logs structurés, niveaux cohérents, sans données sensibles ni PII. | Toujours |
| STD-023 | Observabilité | Identifiant de corrélation (`traceId`) propagé en HTTP et messaging ; métriques techniques et métier exposées. | Si > 1 service ou async |
| STD-024 | Observabilité | Probes liveness/readiness distinctes ; endpoints d'exploitation (actuator) exposés de façon restreinte. | Si déployé en conteneur |
| STD-025 | Tests & qualité | Tests unitaires sur la logique métier, assertions pertinentes (pas de tests sans assertion). | Toujours |
| STD-026 | Tests & qualité | Tests d'intégration sur dépendances réelles (Testcontainers ou équivalent) pour persistance et messaging. | Si BDD ou broker |
| STD-027 | Tests & qualité | Règles d'architecture automatisées (ArchUnit/NetArchTest) et portes qualité en CI. | Si > 1 module |
| STD-028 | Conformité croisée VAP / DAT | Cohérence entre les dossiers d'architecture (VAP/DAT/ADR) et le code/configuration réels : stack, flux externes, exposition, multi-tenant, chiffrement et usine logicielle conformes au déclaratif. | Si VAP, DAT ou dossier d'architecture fourni ou présent dans le dépôt |
| STD-029 | Conformité croisée VAP / DAT | Complétude et non-contradiction du dossier d'architecture : exigences critiques tranchées (RGPD, sécurité flux, PRA/HD, fréquences de traitement, versions cibles, réversibilité) sans zones d'ombre bloquantes. | Si VAP, DAT ou dossier d'architecture fourni ou présent dans le dépôt |
| STD-030 | Conformité RGPD | Classification des données personnelles (PII), minimisation et masquage systématique dans les logs, exports et traces ; chiffrement des données sensibles au repos et en transit sur les flux externes. | Si données personnelles ou flux externes |
| STD-031 | Conformité RGPD | Politique de rétention, purge automatisée et capacité d'extraction/cloisonnement par locataire (réversibilité et droits RGPD) implémentées et vérifiables. | Si données personnelles, multi-tenant ou obligation contractuelle |
| STD-032 | Supervision d'exploitation batch & Risque legacy | Supervision active des batchs et échanges fichiers/MFT : alertes sur absence de fichier, échec ou rejet, réconciliation des acquittements (AR), métriques fonctionnelles et idempotence de rejeu sans double traitement. | Si traitements batch, ETL ou échanges fichiers/MFT |
| STD-033 | Supervision d'exploitation batch & Risque legacy | Maîtrise du risque legacy et continuité d'activité : composants historiques (Oracle Forms, ETL propriétaires, batchs stateful) cartographiés, PRA/reprise alignés aux engagements contractuels et plan de décommissionnement/remédiation défini. | Si composants legacy ou engagements contractuels/PRA |
| STD-034 | Obsolescence & dette technologique | Runtimes, frameworks front/back, SGBD et middlewares sur versions supportées (hors EOL) et versions explicitement déclarées et épinglées. | Toujours |
| STD-035 | Obsolescence & dette technologique | Maîtrise de la dette technologique critique : zones à forte complexité/instabilité (hotspots, God Classes, composants non testés) suivies avec trajectoire de remédiation chiffrée. | Toujours |
