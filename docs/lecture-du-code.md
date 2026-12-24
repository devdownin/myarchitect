# Lecture du code par un LLM

L'analyse statique de MyArchitec relève des faits : routes, entités, appels, contraintes, versions. Elle ne dit pas ce que fait un traitement ni pourquoi une règle existe. L'agent connecté (Claude, Codex, Kex…) lit le code pour le dire, et ses lectures entrent dans tous les documents.

MyArchitec n'appelle lui-même aucun LLM. Sans lecture enregistrée, les documents restent ceux de l'analyse statique, et la CI fonctionne sans modèle.

## Comment ça marche

1. **`get_reading_plan`** donne les passages à lire, les plus utiles d'abord : objet de l'application, règles, traitements, erreurs, sécurité, exploitation. Chaque entrée porte ses lignes exactes. L'outil compte aussi ce qui est déjà expliqué et liste les exigences d'audit sans preuve.
2. L'agent lit avec **`read_source_slice`** et suit un appel ou une constante avec **`search_code`**.
3. **`record_code_notes`** enregistre ses explications dans `code-notes.json`, à la racine du dossier des livrables. Les documents rangés dans ses sous-dossiers (`daa/`, `dat/`, `dex/`, `specs/`) les y trouvent.
4. La génération des documents les reprend.

Exemple de lecture :

```json
{
  "kind": "rule",
  "subject": "PetValidator",
  "statement": "Un animal doit avoir un nom de 30 caractères au plus et une date de naissance. Le type est exigé à la création seulement.",
  "evidence": ["src/main/java/org/example/PetValidator.java:38-59"],
  "quote": "if (pet.isNew() && pet.getType() == null)",
  "certainty": "fact"
}
```

Un traitement (`flow`) peut aussi porter `steps`, `preconditions`, `errors` et `postconditions`.

## Où vont les lectures

| Document | Ce qui est repris |
|---|---|
| DAA | Objet, règles « à lire », et une section « Lecture du code par un LLM » |
| DAT | Composants, données, sécurité, choix de conception, exploitation, points d'attention |
| DEX | Démarrage et arrêt (rubrique 9), comportement en erreur (16.4), contrôles d'accès (18) |
| Audit | Points d'attention, sécurité, erreurs, choix de conception et données, en Word, HTML et Markdown |
| Spécifications | Objet, déroulé, erreurs, préconditions et postconditions des cas d'usage, règles métier, modes dégradés |
| Synthèse | Objet de l'application, si personne ne l'a déclaré |

Une lecture ne change ni le score d'audit, ni le verdict du CAT, ni la note du DEX. Les vues transverses (Kafka, système) ne reprennent pas les lectures.

## Ce qui est contrôlé, et ce qui ne l'est pas

- Les fichiers et les lignes cités existent, et l'extrait s'y trouve mot pour mot. Sinon la lecture est refusée, avec le motif.
- Une lecture qui contient un secret est refusée.
- Quand le code cité change, la lecture sort des documents et revient dans `stale_notes`. Un passage seulement déplacé dans son fichier est suivi.
- **Le sens n'est pas contrôlé.** Une citation exacte ne prouve pas que l'explication est juste. Les documents l'écrivent, et les spécifications classent une lecture en `deduction` au mieux tant que personne ne l'a validée.

## Relire et valider

La validation revient à une personne. Aucun outil MCP ne la permet.

```bash
myarchitec code-notes ./audit-output                                   # liste des lectures
myarchitec code-notes ./audit-output --source . --plan                 # ce qu'il reste à lire
myarchitec code-notes ./audit-output --validate N-RULE-1a2b3c4d --author "Nom"
myarchitec code-notes ./audit-output --reject N-FLOW-5e6f7a8b --author "Nom"
myarchitec code-notes ./audit-output --source . --import notes.json --reader "modèle"
```

Une lecture rejetée quitte les documents. L'agent ne peut pas la réenregistrer tant que le code cité ne change pas. Régénérer les documents après une validation.
