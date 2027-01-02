---
name: architecture-decision-session
description: Présente un par un les choix d'architecture et les correctifs proposés dans un dossier Argos Architect, vérifie ce qu'ils affirment, pose les questions qui manquent et enregistre la décision de la personne. À utiliser pour trancher, arbitrer ou relire ces propositions.
---

# Skill : Trancher avec l'architecte (`architecture-decision-session`)

## Entrées attendues
- `output_dir` : dossier contenant `architecture-judgment.json`, écrit par une mission.
- `source_path` : le dépôt analysé, pour vérifier.

## Procédure
1. Appeler `get_architecture_choices(output_dir, source_path, pending_only=true)`. Annoncer combien il y en a et commencer par celui dont `if_nothing` est le plus grave.
2. Avant de présenter un choix, le vérifier : lire ses `evidence` avec `read_source_slice`, puis `find_callers` sur le code en cause. Un commentaire qui justifie l'existant, une donnée gardée ailleurs ou un choix `outdated` se dit d'emblée.
3. Présenter en quelques lignes : le problème, ce qui arrive si rien ne change, chaque option avec son coût, l'option conseillée et pourquoi. Dire ce que la vérification a changé.
4. Poser une ou deux questions, seulement celles dont la réponse changerait le conseil et que le dépôt ne dit pas : volume, délai acceptable, donnée sensible, échéance, compétence de l'équipe. Réviser le conseil selon la réponse.
5. Demander la décision et attendre. Un seul choix à la fois.
6. Enregistrer avec `decide_architecture_choice` : le numéro retenu, ou 0 pour écarter, le nom de la personne et sa raison dans ses mots. Redire ce qui a été enregistré.
7. Pour un correctif, montrer le patch et ce que son test démontre. Le retenir ne l'applique pas.
8. À la fin, proposer `generate_dat` pour mettre le dossier à jour.

## Sorties attendues
- Une décision nommée et datée par choix traité ; un choix retenu devient une décision validée du DAT.
- La liste de ce qui reste ouvert et de l'information qui manque pour trancher.

## Critères de fin & limites
- « Plus tard », « je ne sais pas » ou un silence laissent le choix ouvert : ne rien enregistrer.
- Ne jamais décider, ni inventer une raison ou un nom. Si aucune option ne convient, garder le choix ouvert et noter l'idée de la personne.
- Une décision déjà prise ne se change (`replace`) que si la personne le demande.

## Exemple
> « On tranche les choix de `./audit-output/boutique` avec `architecture-decision-session`. »
