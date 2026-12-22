# Évaluation du déclenchement des skills maîtres

`trigger-evals.json` : 22 requêtes (8 audit, 7 spécifications, 7 négatives proches).

Mesure réelle avec Claude Code (`claude -p --max-turns 1`, 3 passages par requête), les deux skills
exposés ensemble pour mesurer aussi la concurrence entre eux. Script : `trigger_eval.py <dossier> <passages> <workers> [indices…]`
(dossier contenant `eval_input.json` = `{cases, configs: {nom: {skill: description}}}` ; variable `CONFIGS` pour filtrer).
Les skills globaux de même nom sont déplacés le temps du run puis restaurés.

## Résultats du 2026-12-15 (Claude Code 2.1.332, Opus 5.5, Windows)

| Descriptions | Audit déclenché à bon escient | Spécifications déclenché à bon escient | Faux déclenchements (négatives) | Confusion audit ↔ spécs |
|---|---|---|---|---|
| `main` (avant) | 18/24 | 9/21 | 0/21 | 0 |
| PR #33, 1re version | 18/24 | 17/21 | 0/21 | 0 |
| PR #33, version finale | 24/24 | 18/21 (estimé : 9 requêtes rejouées) | 0/21 | 0 |

Manques restants : « Documente le modèle de données et les topics Kafka… » (variable, 0 à 2/3).
