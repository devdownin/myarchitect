---
name: cross-deliverable-validation
description: Audite la cohérence croisée inter-livrables Code, C4, OpenAPI, FINOS CALM, Spécifications et Audit via validate_dossier_consistency.
---

# Skill : Validation croisée inter-livrables (`cross-deliverable-validation`)

## Entrées attendues
- `output_dir` : dossier consolidé contenant les livrables Argos Architect (`audit-results.json`, `myarchitec-graph.json`, `specs/`, `dat/`, `.docx`, `.html`).
- `source_path` (recommandé) : dépôt source pour vérifier les ancres `fichier:lignes` et les endpoints.
- `baseline_dir` (optionnel) : dossier précédent pour vérifier la reproductibilité du diff.

## Procédure
1. Appeler `validate_dossier_consistency(output_dir=..., source_path=..., baseline_dir=...)`.
2. Analyser chacun des 5 contrôles : `api_vs_code`, `c4_vs_code`, `req_and_rules_vs_evidence`, `word_html_json_alignment`, `version_diff_reproducibility`.
3. Pour chaque erreur bloquante (`VALIDATION_FAILED`), proposer la correction exacte (supprimer endpoint fantôme, réaligner commit, fournir une preuve vérifiée ou requalifier en `not_verifiable`).
4. Relancer jusqu'à `valid == true`.

## Sorties attendues
- Rapport synthétique des 5 contrôles (`passed` / `failed` / `skipped`) et liste des actions correctives.

## Critères de fin & limites
- Fin : `valid == true` et zéro divergence d'identifiant ou de commit entre JSON, Word, HTML et C4.
- Limites : les contrôles dont l'artefact d'entrée est absent sont marqués `skipped`, jamais `passed`.

## Exemple
> « Vérifie la cohérence croisée du dossier `./audit-output` face au dépôt `/target` avec `cross-deliverable-validation`. »
