---
name: project-dossiers
description: Produit les dossiers d'un projet déjà codé - architecture applicative (DAA), architecture technique (DAT), exploitation (DEX) - en Word et HTML, puis contrôle leurs contradictions.
---

# Skill : Dossiers de projet DAA, DAT et DEX (`project-dossiers`)

## Entrées attendues
- `source_path` : dépôt ou dossier du projet, lu seulement.
- `output_dir` : dossier des livrables. Un sous-dossier par document : `daa`, `dat`, `dex`.

## Procédure
1. Si aucun audit n'existe dans `output_dir`, appeler `run_pre_audit(source_path=..., output_dir=...)`.
2. Générer seulement les documents demandés ; sans précision, les trois :
   - `generate_daa(source_path=..., output_dir="<output_dir>/daa")` : domaines, points d'entrée, flux, règles, données, métriques.
   - `generate_dat(source_path=..., output_dir="<output_dir>/dat")` : composants, déploiement, ADR, écarts entre code et déclaré.
   - `generate_dex(source_path=..., output_dir="<output_dir>/dex")` : procédures, supervision, sauvegarde, reprise.
3. Réunir le tout avec `build_project_dossier(output_dir=...)` : sommaire, synthèse et questions ouvertes.
4. Contrôler avec `validate_dossier_consistency(output_dir=..., source_path=...)` et corriger la source d'un écart, pas le document.
5. Rapporter, pour chaque document, son état puis ce qui lui manque : `blocking` du DEX, `human_validations_required` du DAT, `questions` du DAA.

## Compléter un document
- L'exploitation se déclare dans `myarchitec.dex.yml`, passé ensuite par `data_path`. Les réponses aux questions vont dans `myarchitec.answers.yml`.
- Ne jamais inventer une procédure, un responsable, un RTO ou un RPO : demander la valeur, ou laisser « à renseigner ».
- Valider une ADR ou une divergence (`review_dat_decision`) est une décision humaine : la proposer, ne pas la prendre.

## Critères de fin & limites
- Fin : fichiers Word et HTML présents, contradictions listées, manques dits.
- Limites : un document généré est un brouillon. Un contrôle `skipped` n'est pas un contrôle réussi.

## Exemple
> « Produis le DAT et le dossier d'exploitation de `/target` dans `/audit-output`. »
