# Instruction de l'audit par un LLM

> Guide d'[Argos Architect](../README.fr.md), de la [suite ARGOS](https://devdownin.github.io/Argos/).

L'analyse statique propose des constats à partir de règles générales. Elle ne sait pas si le problème est réel dans ce code, ni quel effet il a ici. L'agent connecté (Claude, Codex, Argos Supervisor…) relit chaque constat pour le dire. Argos Architect n'appelle lui-même aucun LLM : `myarchitec analyze` seul produit un rapport sans relecture.

## Déroulement

1. **`get_audit_plan`** donne les éléments à instruire, les plus lourds d'abord : constats critiques et élevés, exigences bloquantes sans preuve, puis le reste.
   - Pour un constat : le code à relire, la question à trancher et ce qui le contredirait (un filtre, un autre profil, un réglage ailleurs).
   - Pour une exigence : ses critères et les preuves attendues.
2. L'agent lit avec `read_source_slice` et cherche avec `search_code` et `find_callers` (qui appelle ce code).
3. **`record_examination`** enregistre son avis.

| Avis | Sens | À fournir |
|---|---|---|
| `confirmed` | Le constat est vrai ici | Pourquoi, scénario, correction dans ce code |
| `nuanced` | Vrai, mais de portée différente | Pourquoi, correction, criticité proposée |
| `refuted` | Faux dans ce code | Pourquoi, et la recherche qui le montre |
| `evidence_found` | Exigence : la preuve, ou son contraire, est dans le code | Statut proposé, pourquoi, passage cité |
| `nothing_found` | Exigence : aucune preuve après recherche | Textes cherchés et conclusion |
| `not_applicable` | Exigence : l'application n'emploie pas la technique visée | Pourquoi, et des textes dont aucun n'existe dans le dépôt |

`evidence_found` ne change pas le statut, une personne le confirme. `set_compliance_status` l'enregistre directement.

## La contre-lecture

Pour un constat élevé ou critique, pour tout avis qui atténue ou écarte, et pour une exigence proposée « conforme », l'agent donne au moins deux textes qui contrediraient sa conclusion. Argos Architect les cherche lui-même dans le code et publie le nombre de résultats. L'agent ne peut donc pas annoncer une recherche qu'il n'a pas faite. Vingt textes sont cherchés au plus, les suivants sont ignorés.

L'outil refuse aussi un extrait absent des lignes citées, un secret, et une explication recopiée du catalogue des règles.

## Les exigences « sans objet »

Une exigence sur la messagerie n'a pas de sens pour une application sans broker. L'agent peut alors proposer `not_applicable`. L'outil refuse si l'un des textes cherchés existe dans le dépôt, ou si le référentiel applique l'exigence à toute application.

La proposition ne change pas le statut. Elle est rangée à part dans `questions.md`, et la synthèse demande de la confirmer. Une personne le fait avec le statut `not_applicable` dans `myarchitec.answers.yml` ou dans le Studio.

## Dans les livrables

- **Rapport d'audit** (Word, HTML, Markdown) : l'explication propre au code remplace le texte général. Le rapport dit combien de constats ont été relus, et combien de preuves de chaque constat.
- **Synthèse** : la correction proposée pour ce code, ou l'avis à trancher.
- **Studio** : l'avis s'affiche dans la file de revue, avant la décision.

## Ce que l'avis ne change pas

Il ne modifie ni la criticité, ni le score, ni le verdict CAT, ni le nombre de constats. Un constat « écarté » reste dans le rapport jusqu'à ce qu'une personne le conteste. Le sens de l'avis n'est pas contrôlé : seules les citations et les recherches le sont.

À la nouvelle analyse, un avis est repris si le code cité et le résultat des recherches n'ont pas changé. Sinon il est retiré, et le rapport le signale.
