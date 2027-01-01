---
name: architecture-diff-and-impact
description: Explique les différences architecturales entre deux commits/PR et liste les règles métier RG-*, exigences STD-*, ADR et sections arc42 devenus STALE.
---

# Skill : Diff d'architecture & Impact documentaire (`architecture-diff-and-impact`)

## Entrées attendues
- `repo_path` : chemin vers le dépôt Git local.
- `baseline_dir` : dossier d'audit/spécifications de référence contenant `myarchitec-graph.json` (ou les livrables JSON v1.2).
- `base_ref` (optionnel) et `head_ref` (défaut `HEAD`).

## Procédure
1. **Impact d'une PR sur une baseline** : appeler `get_documentation_impact(repo_path=..., baseline_dir=..., base_ref=..., head_ref=...)`.
2. **Diff multi-artefacts entre deux dossiers d'analyse (branches ou releases)** : appeler `diff_architecture_runs(baseline_dir=..., current_dir=..., include_mermaid=True)` (ou CLI `myarchitec diff <baseline> <current> [--from-source] [--output <dir>]`) pour obtenir le delta d'audit (score + verdict CAT), le diff du graphe AKM v2, les surfaces API/Kafka/SQL, l'ontologie (`SL-CONCEPT-DRIFT`) et le diagramme Mermaid en diff visuel.
3. Si un audit courant existe, passer `current_audit_results_path` pour obtenir le delta de maturité et les régressions.
4. Présenter les composants `modified` / `impacted` / `possibly_impacted`, puis les `RG-*`, `UC-*`, `FEAT-*`, `STD-*`, `ADR-*` et sections arc42 passés `STALE`.
5. Si demandé, relancer avec `apply_stale=True` vers un nouveau dossier de sortie (jamais en écrasant le baseline sans accord).

## Sorties attendues
- Synthèse PR Markdown (composants, éléments `STALE`, régressions, actions recommandées).
- Empreinte reproductible `impact_hash` et volume d'appels non résolus (`unresolved_calls`).

## Critères de fin & limites
- Fin : chaque élément `STALE` cite sa raison (fichier, symbole ou composant).
- Limites : ne jamais interpréter `unresolved_calls > 0` ou un flux Kafka/HTTP non suivi comme une absence d'impact.

## Exemple
> « Analyse l'impact documentaire de la PR `main..HEAD` sur `/target` par rapport au dossier `./audit-output` avec `architecture-diff-and-impact`. »
