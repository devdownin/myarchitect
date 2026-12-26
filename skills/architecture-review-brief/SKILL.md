---
name: architecture-review-brief
description: Prépare une synthèse décisionnelle prête pour comité d'architecture (CAT / CODIR) combinant maturité, bloqueurs, ADR, risques et validation croisée.
---

# Skill : Synthèse pour Comité d'Architecture (`architecture-review-brief`)

## Entrées attendues
- `output_dir` : dossier consolidé Argos Architect (`audit-results.json`, `myarchitec-graph.json`, `dat/`, `specs/`).
- `committee` : audience cible (`CAT` par défaut, ou `CODIR`).

## Procédure
1. Appeler `validate_dossier_consistency(output_dir=...)` pour garantir la fiabilité des chiffres présentés.
2. Appeler `get_audit_summary(audit_results_path=...)` pour récupérer score, verdict CAT, top 5 risques et limitations.
3. Appeler `get_component_context(output_dir=...)` et `get_review_queue(audit_results_path=...)` pour relever les arbitrages ouverts (exigences `blocking_cat`, dérogations, ADR proposées, règles `RG-*` non validées).
4. Structurer un brief en 1 page : Verdict CAT, Chiffres clés & couverture, Top 3–5 risques sourcés, Arbitrages attendus, Plan P0/P1 & Quick Wins.

## Sorties attendues
- Brief décisionnel structuré, factuel, sans jargon superflu, prêt pour présentation en séance.

## Critères de fin & limites
- Fin : chaque affirmation chiffrée correspond exactement à `audit-results.json` et mentionne le taux `not_verifiable` si > 25 %.
- Limites : ne jamais masquer un constat `critical` ouvert ni transformer un score non significatif en feu vert.

## Exemple
> « Prépare le brief de passage en CAT pour `./audit-output` avec `architecture-review-brief`. »
