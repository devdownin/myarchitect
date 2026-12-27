# Lecture du code par un LLM

> Fait partie de la [suite Argos](https://devdownin.github.io/Argos/) : [Argos Portal](https://github.com/devdownin/Argos) · [Argos Explorer](https://github.com/devdownin/Kafkaexplorer) · [Argos Supervisor](https://github.com/devdownin/Kex-anHarness) · **Argos Architect** · [Argos RAG](https://github.com/devdownin/SpectraLLM)

L'analyse statique d'Argos Architect relève des faits : routes, entités, appels, contraintes, versions. Elle ne dit pas ce que fait un traitement ni pourquoi une règle existe. L'agent connecté (Claude, Codex, Argos Supervisor…) lit le code pour le dire, et ses lectures entrent dans tous les documents.

Argos Architect n'appelle lui-même aucun LLM. Sans lecture enregistrée, les documents restent ceux de l'analyse statique, et la CI fonctionne sans modèle.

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

### Lectures qui remplissent un document

Quatre natures s'écrivent après les autres, car elles s'appuient dessus. Le plan de lecture donne dans `to_cover` ce qu'il reste à couvrir, et la lecture le déclare dans `covers`.

| Nature | `subject` | `covers` | Ce qu'elle donne |
|---|---|---|---|
| `usecase` | Une intention : « Inscrire un propriétaire » | Les routes qui y servent, formulaire compris | Un seul cas d'usage au lieu d'un par URL |
| `term` | Un mot du métier : « Propriétaire » | Ses noms dans le code (`Owner`, `owners`) | Le glossaire, et le nom des domaines |
| `procedure` | « Démarrage complet » | `OPS-001` à `OPS-012`, `OPS-015` à `OPS-019` | Un brouillon dans le DEX |
| `incident` | « Base inaccessible » | Un scénario du standard (`base`, `regression`…) | Un brouillon de fiche dans le DEX |

L'outil refuse un cas d'usage nommé par une route, une route inconnue, un nom de code absent des lignes citées, et une commande qui vise une ressource Kubernetes absente du manifeste cité. Il refuse aussi une procédure de restauration ou de bascule : le dépôt ne dit pas comment faire.

Un brouillon de DEX ne compte pas dans la note et ne lève aucun point bloquant. Le fichier `brouillons-dex.yml` les donne au format de `myarchitec.dex.yml`. Pour en adopter un, une personne le recopie, le corrige, nomme le rôle ou l'escalade, puis le teste.

### Lectures qui remplissent le DAT

Elles vont dans leur chapitre du dossier d'architecture technique, sans être répétées dans la section « Lecture du code par un LLM ».

| Nature | Chapitre | Ce que la lecture porte |
|---|---|---|
| `purpose`, `usecase` | 1, à quoi sert l'application et ce qu'elle permet de faire | `postconditions` : le résultat |
| `constraint` | 2, ce que le code impose | `postconditions` : ce que cela interdit ou oblige à faire |
| `component`, ou `purpose` d'une partie | 5, responsabilité du bloc | `subject` : le nom du bloc ; `errors` : ce qui s'arrête sans lui |
| `exchange`, `data` | 5, échanges entre blocs et données détenues | `errors` : l'effet d'une absence, ou ce qui peut fausser les données |
| `concept` | 8, règles communes à tous les blocs | `covers` : un thème (persistance, communication, erreurs, résilience, accès, configuration, observabilité, cache, asynchrone, validation) ; `errors` : ce que la règle ne couvre pas |
| `security`, `error` | 8, contrôles d'accès et comportement en erreur | |
| `quality`, `operation` | 10, scénarios de qualité et exploitation | `covers` : l'attribut ; `preconditions` : la situation ; `postconditions` : la mesure écrite dans le code |
| `risk` | 11.2, points d'attention | `postconditions` : la conséquence |
| `term` | 12, vocabulaire métier | `covers` : les noms du code |
| `external` | 3, systèmes externes, et les deux premiers schémas C4 | `covers` : les blocs qui l'appellent ; `preconditions` : ce qui est échangé ; `errors` : ce qui s'arrête s'il tombe |
| `strategy` | 4, stratégie de solution | Un grand principe et le problème qu'il règle |
| `scenario` | 6, vue dynamique | `covers` : les blocs traversés ; `steps`, trois au moins ; `errors` : ce qui se passe quand un maillon manque |
| `deployment` | 7, ce que disent les gabarits | `covers` : les charges nommées dans le gabarit ; `errors` : l'écart avec Docker Compose |
| `answer` | 11.3, réponse proposée à une question ouverte | `covers` : l'identifiant de la question ; `preconditions` : ce qui reste à confirmer |
| `contradiction` | 11.1, contradictions entre les dossiers et le code | `preconditions` : la phrase du dossier ; `postconditions` : la correction |
| `decision` | 9, ADR proposée | `preconditions` : le contexte ; `postconditions` : les conséquences ; `covers` : les autres voies possibles |

- Chaque chapitre garde les lectures principales ; le surplus reste dans la section à part. Une lecture validée par une personne passe d'abord.
- **Un DAT dit ce qui n'a pas été lu.** Sans lecture, ou si elle est incomplète, un encadré en tête nomme les chapitres et les blocs concernés. `generate_dat` rend la même chose dans `reading`, avec l'étape suivante.
- Un système externe absent des lignes citées, ou un bloc que le dépôt ne connaît pas, est refusé.
- Un `decision` sans contexte ou sans conséquences reste une simple lecture.
- Une ADR proposée par un LLM reste « à confirmer ». Elle ne complète pas le dossier et ne répond pas à la question ouverte sur les décisions. Validée ou rejetée par une personne, elle le reste aux générations suivantes.

**Questions préparées.** Une fois le DAT généré, le plan propose pour chaque question ouverte les lignes qui en parlent. La réponse du LLM s'affiche sous la question, dans `questions.md`, en commentaire dans un nouveau `myarchitec.answers.yml` et dans le Studio, où un bouton la reprend pour la corriger. Elle ne ferme jamais la question : il faut un auteur et une date. Les questions de décision ou d'engagement (criticité, réglementation, objectifs, reprise) sont refusées.

**Contre-lecture.** Quand tout est lu et que les dossiers existent, le plan donne dans `cross_check` jusqu'à douze phrases du DAT et du DAA avec le code qu'elles citent. Le LLM n'enregistre que les écarts. Une contradiction doit recopier une phrase présente dans un dossier, et disparaît quand cette phrase est corrigée.

### Une phrase à retenir par tableau du DAA

Un tableau de quarante routes ne dit pas ce qu'il montre. Une fois `daa/` généré avec son JSON, le plan donne chaque tableau de trois lignes ou plus (`table`), et le LLM écrit une lecture `takeaway` :

- `covers` : l'identifiant du tableau, donné dans `to_cover` ;
- `statement` : une seule phrase, 260 caractères au plus ;
- `evidence` et `quote` : une des lignes de code que le tableau cite.

Relancer `generate_daa` place la phrase devant son tableau. Elle porte sur le tableau entier : si une ligne s'ajoute ou change, elle est retirée et le plan la redemande. L'outil ne recompte pas les nombres de la phrase.

## Raconter l'application

Des explications séparées ne font pas comprendre une application. Quand le plan de lecture est couvert, l'agent écrit un récit :

1. **`get_story_brief`** lui donne les parties de l'application, leurs échanges, les lectures déjà enregistrées, les chapitres à écrire et les règles d'écriture.
2. **`record_application_story`** enregistre les chapitres dans `application-story.json` : l'essentiel, les parcours de bout en bout (avec un diagramme de séquence), les notions métier, les choix, ce qui peut casser, et ce qu'il faut savoir avant de modifier le code.

Le texte est rédigé en phrases. Une liste ou un tableau est refusé, une énumération trop longue est signalée. Chaque paragraphe cite ses preuves, numérotées, et leur liste est à la fin.

Avec un récit, le DAA s'ouvre sur ces chapitres, puis sur les questions ouvertes ; les inventaires suivent comme référence. Sans récit, il garde sa forme habituelle.

## Plusieurs dépôts, une seule application

Donner comme source le dossier qui contient les dépôts, et comme sortie le dossier du portefeuille :

- Les dépôts qui échangent par HTTP, par Kafka ou par une base commune sont réunis en une application. Une clé étrangère vers une table créée par un autre dépôt compte comme une base commune.
- Le plan de lecture demande le rôle de chaque dépôt et l'explication de chaque échange, en lisant les deux côtés.
- `myarchitec analyze`, ou l'outil `generate_application_dossier`, écrit `applications/<nom>/application.html` et `.docx` : le récit, le rôle de chaque dépôt, leurs échanges, ce qui se passe si l'un s'arrête, et ce qui reste à vérifier.
- **« Si un dépôt s'arrête »** se déduit du sens des échanges : un appel HTTP échoue chez l'appelant, un consommateur Kafka ne reçoit plus rien, une base commune continue. Le champ `errors` des lectures `exchange` et `component` dit l'effet réel. Un repli est cité quand il est écrit près de l'appel ; vérifier qu'il le couvre.
- Une base relationnelle déclarée dans les dépendances, sans accès lu dans le code ni la configuration, est signalée comme telle.
- Les documents de chaque projet reprennent les lectures qui le concernent et disent sa place dans l'application.

Une étape de parcours entre deux dépôts sans lien trouvé dans le code reste écrite, avec la mention « lien non confirmé ».

Le regroupement est déduit. Pour le corriger, placer `myarchitec.applications.yml` dans le dossier source ou dans la sortie :

```yaml
applications:
  Boutique: [shop-front, shop-orders, shop-delivery]
```

Le dossier compare aussi les dépôts entre eux : voir [Cohérence entre dépôts](coherence-multi-depots.md).

## Choisir un budget de lecture

`get_reading_plan(depth=...)`, ou `myarchitec code-notes ... --plan --depth quick`, fixe ce que l'agent est invité à lire :

| Profondeur | Lignes de code distinctes | Pour |
|---|---|---|
| `quick` | 600 au plus | Un premier aperçu |
| `standard` (défaut) | 3 000 au plus | La plupart des dépôts ; un petit dépôt est lu en entier |
| `full` | Tout le plan | Un gros dépôt à documenter complètement |

- Les lectures les plus utiles passent d'abord, à tour de rôle entre les natures. Un passage demandé par deux lectures ne compte qu'une fois.
- `budget` donne les lignes restantes, une estimation des jetons de ce code, et le nombre de passages laissés de côté. L'estimation ne compte ni les échanges ni les descriptions d'outils.
- Le choix vient de l'appel, sinon du dernier `depth` passé à `record_code_notes`, sinon de `reading_depth` dans `myarchitec.yml`, sinon de `MYARCHITEC_READING_DEPTH`.
- C'est un plan, pas une barrière : l'agent peut toujours lire autre chose. Le plafond ferme est celui des jetons, dans Argos Supervisor.

## Lire moins pour la même compréhension

- **Une seule fois par fichier.** Le plan rapproche les lectures d'un même fichier, et `read_once` réunit leurs passages voisins avec les sujets que chacun sert. L'agent lit ces passages d'abord, puis rédige toutes les lectures.
- **Seulement ce qui a changé.** Quand un dossier est déjà lu, `get_reading_plan(changed_only=true)`, ou `myarchitec code-notes ./audit-output --source . --plan --changed`, ne rend que les lectures dont le code cité a changé. `previous` rappelle ce qui avait été compris ; `gone` liste celles dont le fichier a disparu.

Le code neuf n'est pas dans ce mode : le plan normal le propose, et `changed_only` dit combien de passages n'ont jamais été lus.

## Suivre l'usage du LLM

`usage-llm.md`, à côté de `code-notes.json`, est mis à jour à chaque enregistrement et à chaque `analyze` :

- **par document** : lectures reprises, validées, périmées, lignes de code citées et modèles ;
- **par activité et par modèle** : lectures du code, récit et relecture de l'audit, acceptés et refusés. Beaucoup de refus signalent un modèle peu fiable.

```bash
myarchitec code-notes ./audit-output --source . --usage
```

Argos Architect ne voit pas les jetons : il n'appelle pas le modèle. Avec Argos Supervisor, la consommation du jour s'affiche dans l'onglet Intégrations du Studio et dans `myarchitec kex-probe`, tous projets confondus.

## Où vont les lectures

| Document | Ce qui est repris |
|---|---|
| DAA | Objet, règles « à lire », phrase à retenir de chaque tableau, et une section « Lecture du code par un LLM » |
| DAT | Tout, sauf les flux et les règles métier, chaque lecture dans son chapitre |
| DEX | Démarrage et arrêt (rubrique 9), comportement en erreur (16.4), brouillons de fiches (16.5) et de procédures (21), contrôles d'accès (18) |
| Audit | Points d'attention, sécurité, erreurs, choix de conception et données, en Word, HTML et Markdown |
| Spécifications | Objet, cas d'usage par intention, glossaire, règles métier, modes dégradés |
| Synthèse | Objet de l'application, si personne ne l'a déclaré |

Les chapitres du récit vont ici :

| Document | Chapitres |
|---|---|
| DAA et dossier d'application | Tous |
| DAT | L'essentiel, les choix, ce qu'il faut savoir avant de modifier |
| DEX, audit | L'essentiel, ce qui peut casser |
| Spécifications | L'essentiel comme finalité, les parcours avant les cas d'usage |
| Synthèse | Premier paragraphe de l'essentiel, si personne n'a déclaré l'objet |

Pour l'audit, l'agent relit aussi chaque constat : voir [`instruction-audit.md`](instruction-audit.md).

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
myarchitec code-notes ./audit-output --validate all --author "Nom"        # lectures et récit
myarchitec code-notes ./audit-output --reject N-FLOW-5e6f7a8b --author "Nom"
myarchitec code-notes ./audit-output --source . --import notes.json --reader "modèle"
```

`--import` accepte aussi un récit : `{"chapters": {...}, "application": "nom"}`.

Une lecture rejetée quitte les documents. L'agent ne peut pas la réenregistrer tant que le code cité ne change pas. Régénérer les documents après une validation.
