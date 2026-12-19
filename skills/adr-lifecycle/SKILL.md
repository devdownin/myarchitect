---
name: adr-lifecycle
description: Découvre les ADR existantes ou proposées, les relie aux composants C4, constats et exigences STD-*, et prépare les arbitrages humains.
---

# Skill : Cycle de vie des ADR (`adr-lifecycle`)

## Entrées attendues
- `source_path` : dépôt cible.
- `output_dir` : dossier contenant `dat-knowledge.json` et/ou `myarchitec-graph.json`.

## Procédure
1. Appeler `analyze_context_signals(source_path=...)` pour inventorier les ADR déclarées dans le dépôt.
2. Appeler `get_component_context(output_dir=...)` pour lister les composants C4, `ADR-*`, `STD-*` et constats `F-*` reliés.
3. Identifier les décisions implicites sans ADR (changements structurants, brokers, sécurité, persistance) et les qualifier `PROPOSED_TO_CONFIRM` / `INFERRED`.
4. Pour chaque ADR proposée, soumettre le choix à l'architecte puis appliquer la décision via `review_dat_decision(kind="adr", decision="validate"|"reject")`.

## Sorties attendues
- Liste des ADR validées et proposées avec leurs liens bidirectionnels (`linked_components`, `linked_requirements`, `linked_findings`).
- Optionnellement fichiers Markdown MADR exportés.

## Critères de fin & limites
- Fin : chaque ADR validée est tracée à un composant C4 et aucune décision IA n'est marquée `VALIDATED` sans validation humaine.
- Limites : l'absence de fichier ADR dans Git ne prouve pas l'absence de décision externe (Confluence/wiki).

## Exemple
> « Inventorie les ADR de `/target`, relie-les aux composants de `./audit-output` et prépare les arbitrages avec `adr-lifecycle`. »
