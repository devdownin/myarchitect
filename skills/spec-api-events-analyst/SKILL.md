---
name: spec-api-events-analyst
description: "Skill spécialisé d'analyse des interfaces : API REST/GraphQL/gRPC, outils MCP, WebSockets/SSE, topics/queues messaging, schémas de contrats et formats d'erreur pour `03-technical-specifications.md` et `02-functional-specifications.md`."
---

# Skill Spécialisé : Interfaces, API & Événements (`spec-api-events-analyst`)

Reconstitue le catalogue exhaustif et fidèle des contrats exposés et consommés à partir de `extract_spec_surfaces` (`endpoints`, `messaging_and_events`, `security_boundaries`), et du graphe `kafka_flow_graph` (qui produit / consomme chaque topic, par service, avec l'accès BDD de chacun).

## Méthode d'extraction
1. **Routes HTTP / WebSocket / SSE** :
   - Consolider le préfixe de classe + chemin de méthode + verbe HTTP + paramètres (query/path/body).
   - Vérifier les bornes HTTP (tailles max, sémaphores/rate-limiting, `Semaphore`, `timeout`), la présence de `@Valid`/Pydantic/DataAnnotations et le modèle d'erreur (`ProblemDetail` RFC 9457, `@ExceptionHandler`, `ResponseStatusException`, JSON ad-hoc).
2. **Outils & protocoles IA (MCP, streaming)** :
   - Documenter chaque `@McpTool` (ou outil FastMCP) : nom, mode lecture seule vs mutation (`destructiveHint`/`idempotentHint`), périmètre d'approbation humaine, DLP/redaction, limites d'exécution.
3. **Messaging & événements asynchrones** :
   - Distinguer les **topics/queues métier** (producteurs/consommateurs avec clé de partitionnement, schéma Avro/JSON/Protobuf, DLQ) des **topics techniques internes** (audit trail, historiques, snapshots).
4. **Appels sortants (clients HTTP/gRPC)** :
   - Documenter les endpoints appelés, timeouts (`connectTimeout`, `readTimeout`), politiques de retry/backoff, circuit-breakers et délestage.
5. **Sécurité des frontières** : CORS, TLS obligatoire, vérifications `Origin`, schémas bearer/OAuth2/API Key/JWT et écarts entre surface documentée et surface réelle.
