---
name: multi-repository-mapping
description: Cartographie les dépendances inter-applications multi-dépôts (Kafka, HTTP/REST, bases de données partagées et catalog-info.yaml Backstage) et relève les couplages transverses.
---

# Skill : Cartographie Multi-Dépôts (`multi-repository-mapping`)

## Entrées attendues
- `sources[]` : un ou plusieurs dossiers parents ou chemins de dépôts Git.
- `output_dir` (optionnel) : dossier de sortie pour `system-landscape.{json,md,mmd,html,docx}`.

## Procédure
1. Appeler `system_landscape(sources=..., output_dir=..., summary_only=False)` (en lecture seule).
2. Inspecter les relations consolidées :
   - **Kafka** (producteurs → topics → consommateurs, groupes partagés `KL-*`).
   - **HTTP / REST** (`@FeignClient`, `RestTemplate`, `WebClient`, `HttpClient`, `httpx`, `fetch`).
   - **RabbitMQ** (celui qui publie → file → celui qui la lit).
   - **Bases partagées** (`SL-SHARED-DB` : couplage fort entre ≥ 2 applications).
   - **Backstage** (`catalog-info.yaml` : `spec.dependsOn`, `providesApis`, `consumesApis`, écarts `SL-UNDECLARED-DEP`).
3. Synthétiser les couplages à risque et proposer un plan de découplage (API dédiée, événementiel, alignement `catalog-info.yaml`).

## Sorties attendues
- `system-landscape.html` et `system-landscape.docx` à remettre au lecteur, graphe Mermaid consolidé + table des dépendances inter-applications + constats `SL-*` / `KL-*`.

- Si les dépôts forment une même application, suivre le skill `project-dossiers` sur leur dossier commun : récit et `generate_application_dossier`. Son chapitre « Ce qui tient ensemble, ce qui diverge » compare les versions et les données ; la cible et les écarts acceptés (`myarchitec.coherence.yml`) se décident par une personne.

## Critères de fin & limites
- Fin : chaque dépôt analysé apparaît avec ses relations sourcées et ses constats transverses.
- Limites : les URLs construites dynamiquement en runtime ou injectées exclusivement hors dépôt (Vault/Helm externe) peuvent ne pas être résolues statiquement.

## Exemple
> « Cartographie les dépendances Kafka, HTTP et BDD partagées sur les dépôts de `C:\repos` avec `multi-repository-mapping`. »
