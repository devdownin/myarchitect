# Réglages, réponses humaines et synthèse

> Fait partie de la [suite Argos](https://devdownin.github.io/Argos/) : [Argos Portal](https://github.com/devdownin/Argos) · [Argos Explorer](https://github.com/devdownin/Kafkaexplorer) · [Argos Supervisor](https://github.com/devdownin/Kex-anHarness) · **Argos Architect** · [Argos RAG](https://github.com/devdownin/SpectraLLM)

Deux fichiers facultatifs, à la racine du dossier analysé (celle du sous-dossier quand on audite un service d'un monorepo), suffisent pour des documents complets et reproductibles. Argos Architect les lit, il ne les modifie jamais.

| Fichier | Rôle |
|---|---|
| `myarchitec.yml` | Régler l'analyse une fois pour toutes |
| `myarchitec.answers.yml` | Répondre à ce que le code ne dit pas |

## Démarrer

```bash
myarchitec init            # crée myarchitec.yml, tout y est commenté
myarchitec analyze         # analyse le dossier courant
```

Le dossier de sortie s'ouvre par des documents courts :

- **`synthese.docx`** : une page avec l'objet de l'application, l'état de l'audit, les trois risques les plus graves et les décisions attendues ;
- **`quoi-de-neuf.docx`** : ce qui a changé depuis le dossier précédent, à partir de la deuxième analyse ;
- **`questions.docx`** : la liste unique des questions, par destinataire, sans doublon entre le DAA et le DAT.

## Répondre

Dans le Studio (`myarchitec ui`), ouvrez un projet, puis l'onglet **Questions et réponses**. Chaque réponse est signée, datée et écrite dans `myarchitec.answers.yml` ; vos commentaires y sont conservés. « Mettre à jour le dossier » prépare la nouvelle analyse. Une réponse versionnée dans le dépôt se modifie dans le dépôt.

Ou à la main :

1. Ouvrez `myarchitec.answers.yml` dans le dossier de sortie : toutes les questions y sont.
2. Complétez `answer`, `author` et `date`.
3. Placez le fichier à la racine du dépôt, puis relancez l'analyse.

```yaml
version: 1
answers:
  - id: exploitation.reprise
    answer: "RTO 4 h, RPO 15 min. Restauration testée chaque trimestre."
    author: "Ana Martin, exploitation"
    date: 2026-12-22
    evidence: "https://wiki.exemple.fr/pra"
  - id: OPS-003
    status: compliant
    answer: "Restauration testée le 3 décembre."
    author: "Ana Martin, exploitation"
    date: 2026-12-22
  - id: JAVA-001
    status: contested
    answer: "Module historique, remplacé en mars."
    author: "Léa Petit"
    date: 2026-12-22
```

| Identifiant | Exemple | `status` |
|---|---|---|
| Question | `exploitation.reprise` | aucun |
| Exigence d'audit | `OPS-003` | `compliant`, `partially_compliant`, `non_compliant`, `not_applicable`, `waived` (avec `expires`) |
| Règle automatique | `JAVA-001` | `validated`, `contested`, `waived` |

### Règles de reprise

- **Pas de signature, pas de reprise.** Sans auteur ni date, la réponse est écartée et signalée dans `questions.md`, avec sa ligne.
- **Une déclaration n'efface pas une preuve.** Si le code contredit la réponse, le constat du code reste et la contradiction est écrite dans l'audit. `override: true` l'assume ; la justification garde alors ce que l'outil avait vu.
- **Une réponse vieillit.** Après un an, elle reste affichée mais « à reconfirmer ». `answers_validity_days` change ce délai.
- **Toujours distinguées.** Les réponses sont présentées comme déclarées par une personne, jamais comme lues dans le code.
- **Pas de secret.** Une réponse qui en contient un n'est pas reprise.

Le fichier du dépôt l'emporte sur celui du dossier de sortie. `--answers` en désigne un autre, prioritaire.

## Quoi de neuf

`quoi-de-neuf.md` et sa version Word comparent les faits de deux dossiers, pas leur texte : verdict et exigences, constats, versions et fins de support, points d'entrée, tables, déploiement, questions. Une rubrique sans changement n'apparaît pas.

- Le point de comparaison est le dernier dossier d'un **autre commit**. Relancer l'analyse du même commit ne le déplace pas.
- Une nouvelle version d'Argos Architect ou un autre référentiel est signalé : une partie des écarts peut venir de là.
- « Ne se déclenche plus » ne veut pas dire « corrigé » : le code concerné a pu être déplacé ou supprimé.
- Quand le dossier de sortie est vide, en CI par exemple, `myarchitec analyze --previous ancien-dossier/` désigne le précédent.

Les faits comparés sont dans `work/dossier-state.json`.

## Saisies conservées

Une revue, une justification, un risque ou une action ajoutés à l'audit survivent à l'analyse suivante dans le même dossier de sortie, tout comme les ADR validées et les divergences acquittées du DAT. L'audit indique l'analyse et le commit d'origine.

- Une revue suit son constat même si son numéro change.
- Si le constat a disparu, l'exigence est à réévaluer et l'audit le dit.
- `myarchitec analyze --fresh` repart de zéro.
- Une proposition d'ADR rejetée est, elle, de nouveau proposée.

## Réglages

| Clé | Effet | Défaut |
|---|---|---|
| `project_name` | Nom affiché | nom du dépôt |
| `profile` | `full`, `docs` ou `express` | `full` |
| `packs` | Référentiels d'audit | `auto` |
| `audience` | `full` ou `executive` | `full` |
| `with_specs` | Rédiger la spécification | `false` |
| `exclude` | Dossiers ou motifs ignorés | – |
| `daa_formats` | `md`, `json`, `docx`, `html` | tous |
| `logo` | Image en page de garde des Word | – |
| `repository_url`, `forge` | Forge non reconnue automatiquement | déduits d'`origin` |
| `answers_validity_days` | Durée de validité d'une réponse | `365` |
| `reading_depth` | Budget de lecture du code par un LLM : `quick`, `standard`, `full` ([détail](lecture-du-code.md#choisir-un-budget-de-lecture)) | `standard` |

Une option de la ligne de commande l'emporte. Une clé inconnue arrête l'analyse avec un message précis. Ce fichier vient du dépôt analysé : il ne peut ni activer l'exécution d'outils, ni choisir où écrire.

Les données d'exploitation ont leur propre fichier, `myarchitec.dex.yml` : voir [`dossier-exploitation.md`](dossier-exploitation.md).

## Preuves cliquables

`chemin:ligne` mène au fichier, au commit analysé, dans les HTML, les Word, `synthese.md` et `questions.md`. GitHub, GitLab, Bitbucket et Azure DevOps sont reconnus.

Un lien n'est posé que s'il aboutit : commit présent sur le dépôt distant, fichier présent dans ce commit et non modifié localement. Sinon la preuve reste du texte. Un identifiant contenu dans l'adresse `origin` n'est jamais recopié.

## En CI

Voir [`ci-templates/README.md`](ci-templates/README.md) : le dossier est régénéré à chaque fusion.
