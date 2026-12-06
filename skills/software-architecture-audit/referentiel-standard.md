# Référentiel standard d'architecture logicielle — v1.1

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
