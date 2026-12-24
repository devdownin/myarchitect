---
name: project-dossiers
description: Produit les dossiers d'un projet déjà codé - architecture applicative (DAA), architecture technique (DAT), exploitation (DEX) - en Word et HTML, puis contrôle leurs contradictions.
---

# Skill : Dossiers de projet DAA, DAT et DEX (`project-dossiers`)

## Entrées attendues
- `source_path` : dépôt ou dossier du projet, lu seulement.
- `output_dir` : dossier des livrables.

## Procédure
1. Si aucun audit n'existe dans `output_dir`, appeler `run_pre_audit(source_path=..., output_dir=...)`.
2. Comprendre le code avant de générer :
   - `get_reading_plan(source_path=..., output_dir=...)` donne les lignes à lire ; `read_source_slice` les lit, `search_code` suit un appel.
   - `record_code_notes(source_path=..., output_dir=..., notes=[...], reader="<modèle>")` : `quote` se copie mot pour mot ; corriger un refus ; reporter `to_cover` dans `covers`.
   - DEX : une note `procedure` (`covers: ["OPS-001"]`) ou `incident` (`covers: ["base"]`) donne un brouillon tiré des manifestes, `<à préciser>` là où ils se taisent. Une personne l'adopte, jamais l'agent.
   - DAT : ses chapitres viennent des notes du plan ; champs selon `what_to_explain`.
   - Recommencer jusqu'à `coverage` complet, ou dire ce qui reste. Noter aussi `risk`, `error`, `operation`.
   - Raconter : `get_story_brief`, puis `record_application_story`. En phrases, sans inventaire.
   - Plusieurs dépôts d'une application : `source_path` = leur dossier commun, lire les deux côtés de chaque `exchange`, puis `generate_application_dossier`.
3. Générer les documents demandés, ou les trois :
   - `generate_daa(source_path=..., output_dir="<output_dir>/daa")`
   - `generate_dat(source_path=..., output_dir="<output_dir>/dat")`
   - `generate_dex(source_path=..., output_dir="<output_dir>/dex")`
4. Réunir le tout avec `build_project_dossier(output_dir=...)` : sommaire, synthèse et questions ouvertes.
5. Contrôler avec `validate_dossier_consistency(output_dir=..., source_path=...)` et corriger la source d'un écart, pas le document.
6. Rapporter l'état de chaque document et ce qui lui manque : `blocking` du DEX, `human_validations_required` du DAT, `questions` du DAA.

## Compléter un document
- L'exploitation se déclare dans `myarchitec.dex.yml`, passé ensuite par `data_path`. Les réponses aux questions vont dans `myarchitec.answers.yml`.
- Une lecture dit ce que fait le code, pas ce que l'équipe voulait. La valider (`myarchitec code-notes --validate`) revient à une personne.
- Ne jamais inventer une procédure, un responsable, un RTO ou un RPO : demander la valeur, ou laisser « à renseigner ».
- Valider une ADR ou une divergence (`review_dat_decision`) est une décision humaine : la proposer, ne pas la prendre.

## Critères de fin & limites
- Fin : fichiers Word et HTML présents, contradictions listées, manques dits.
- Limites : un document généré est un brouillon. Un contrôle `skipped` n'est pas un contrôle réussi.

## Exemple
> « Produis le DAT et le DEX de `/target`. »
