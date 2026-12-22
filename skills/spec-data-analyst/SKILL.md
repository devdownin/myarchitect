---
name: spec-data-analyst
description: "Skill spécialisé d'analyse des données et de la persistance : entités, DTOs, tables SQL, migrations Flyway/Liquibase/EF Core, fichiers locaux, caches et topics d'état pour `03-technical-specifications.md`."
---

# Skill Spécialisé : Modèle de Données & Persistance (`spec-data-analyst`)

Documente l'ensemble des stockages réels, entités/contrats de données et cycles de vie de rétention à partir de `data_model_graph` (entités, clés, relations et écarts avec les scripts, déjà prouvés), de `extract_spec_surfaces` (`data_models`) et `analyze_context_signals` (`database`).

## Méthode d'extraction
1. **Inventorier tous les supports de persistance** :
   - Bases relationnelles (PostgreSQL, MySQL, SQL Server, Oracle, H2) via JPA/Hibernate, EF Core ou JDBC pur.
   - Caches mémoire (`Caffeine`, `IMemoryCache`, `Redis`), fichiers structurés locaux (JSON, SQLite, index), stockage objet, topics Kafka log-compacted ou append-only.
2. **Analyser schémas & migrations** :
   - Identifier les entités (`@Entity`, `DbSet<T>`, `record` Java, Pydantic `BaseModel`) et les tables SQL (`CREATE TABLE` dans Flyway/Liquibase/EF Migrations ou DDL applicatif).
   - Signaler les clés primaires, index notables, bornes de lecture (`LIMIT`, `fetchSize`, caps mémoire) et absence éventuelle de migrations versionnées.
3. **Transactions, verrous & rétention** :
   - Relever les frontières `@Transactional`, verrous distribués/consultatifs (`pg_try_advisory_xact_lock`, optimistes), fenêtres de rétention (`retention`, `max-records`, TTL cache) et purges planifiées.
4. **Confidentialité & données sensibles** :
   - Repérer les stockages pouvant contenir des identifiants/PII (permissions POSIX `0600`, masquage `DLP`, chiffrement, mots de passe stockés vs opt-out configurable).
