# Mission IA : un agent pilote l'audit

`analyze` seul relève ce qui se calcule. Une mission y ajoute ce qui demande de comprendre : expliquer le code, vérifier chaque constat, chercher les preuves qui manquent, raconter l'application.

L'agent pilote, Argos Architect répond. Argos Architect n'appelle aucun modèle.

| Qui | Fait quoi |
| --- | --- |
| Argos Architect | Choisit l'étape suivante, montre le code utile, contrôle la réponse, tient le budget, écrit les documents |
| L'agent | Appelle le modèle, rend la réponse, recommence jusqu'à la fin |
| Une personne | Lance la mission, puis tranche les avis |

## Lancer

```bash
myarchitec analyze . --ai                        # Claude Code, installé et connecté
myarchitec analyze . --ai --ai-budget 2 --ai-depth quick
myarchitec analyze . --ai --ai-challenger MODELE # un autre modèle tente de réfuter les risques
```

Avec Argos Supervisor, depuis `/app` (encart « Mission d'architecture », rôle `OPERATOR`) ou en ligne de commande :

```bash
export MYARCHITEC_ARGOS_URL=http://localhost:8081 MYARCHITEC_ARGOS_TOKEN=...
myarchitec analyze /target --ai argos --out /audit-output/commandes
```

Les deux chemins sont ceux que voit le serveur MCP d'Argos Architect auquel l'agent est raccordé. Les missions doivent y être activées (`KEX_AGENT_ARCHITECT_MISSION_ENABLED=true`, déjà posé par `docker-compose.kex-anharness.yml`).

Relancer la même commande reprend là où la mission s'est arrêtée. Une mission porte sur un seul dépôt.

## Étapes

1. **Analyse** du dépôt, sans modèle.
2. **Lecture du code** : le plan de [`lecture-du-code.md`](lecture-du-code.md), quatre sujets à la fois, avec les défauts que ces lignes montrent. Les risques déjà signalés sont rappelés, pour ne pas être répétés.
3. **Contre-vérification des risques**, au fil de la lecture : chaque défaut signalé revient à un modèle chargé de le réfuter.
4. **Relecture de l'audit** : constats, puis exigences sans preuve, comme dans [`instruction-audit.md`](instruction-audit.md). Chaque exigence bloquante a son enquête à elle ; les autres passent par trois.
5. **Récit** de l'application.
6. **Choix d'architecture et compromis**, puis **correctifs proposés** (voir plus bas).
7. **Test des documents** par des questions (voir plus bas).
8. **Documents** régénérés, sans modèle.

Le modèle n'a aucun outil. S'il veut chercher ou relire, il le demande dans sa réponse, deux fois au plus par étape : Argos Architect fait la recherche et montre le résultat.

## Ce qui est contrôlé

- Une citation absente des lignes citées est refusée. Le refus revient une fois au modèle avec son motif, puis le sujet est **mis de côté** et nommé dans `mission.md`.
- Un sujet accepté mais encore incomplet après deux essais est laissé **lu en partie**, et nommé.
- La lecture et la contre-vérification prennent au plus 40 % du budget, avec la relecture de l'audit au plus 55 % ; choix et correctifs ne commencent pas au-delà de 80 %. Le reste va au récit et au test des documents. Avec un petit budget, le DAT peut rester non testé. `mission.md` compte ce qui a été laissé. Une étape dont le prix habituel dépasse ce qui reste n'est pas lancée.
- Une réponse coupée par la limite de sortie du modèle fait revenir les mêmes sujets par lots de moitié. Un sujet seul encore coupé deux fois est mis de côté : relever alors la limite (`max-tokens` dans Argos Supervisor) et relancer.
- Les secrets reconnus sont masqués avant l'envoi. Le reste du code montré part chez le fournisseur du modèle.
- `ai: false` dans `myarchitec.yml` interdit toute mission sur le dépôt.
- Aucun avis ne change le score, la criticité ou le verdict.

## Contre-vérification des risques

Une fausse alerte coûte plus cher qu'elle ne rapporte. Le contradicteur voit le même code et le risque annoncé, puis conclut :

| Avis | Effet |
| --- | --- |
| Tient, ou impossible à trancher | Le risque reste dans les documents |
| Réfuté, avec la ligne exacte qui le contredit | Il quitte les documents, et figure avec sa raison dans `mission.md` |
| Réfuté sans citation exacte | L'avis est refusé ; après un second refus, le risque reste, compté comme non contre-vérifié |

Une personne a le dernier mot : `myarchitec code-notes DOSSIER --validate ID --author NOM`, ou le Studio, remet un risque réfuté dans les documents, et un risque déjà tranché n'est plus discuté.

Sans `--ai-challenger`, c'est le même modèle, sans le souvenir de sa première lecture : il peut refaire la même erreur. `mission.md` nomme le modèle qui a rendu chaque avis. Avec Argos Supervisor, un autre modèle est pris s'il en a un.

## Enquête par exigence

Pour chaque exigence sans preuve, Argos Architect cherche d'abord lui-même une dizaine d'indices, montre les lignes trouvées et nomme les textes absents. Le modèle part de là, lit les passages, puis conclut.

Proposer « conforme » demande d'avoir aussi cherché ce qui ferait exception. Le statut reste une proposition, à confirmer par une personne.

## Choix, compromis et correctifs

Un modèle propose, l'outil vérifie ce qui se vérifie, une personne tranche. Tout est gardé dans `architecture-judgment.json`.

**Choix d'architecture** (DAT, chapitre 9), quatre au plus. Chacun part de la cause commune à plusieurs risques et donne deux à quatre options avec leurs gains, leurs coûts et leur effort, ce qui arrive si rien ne change, et un conseil. **Compromis** (chapitre 10) : les décisions du code qui favorisent un attribut de qualité au détriment d'un autre.

**Correctifs** (chapitre 11), six au plus, les problèmes les plus graves d'abord. L'outil construit lui-même le patch, `correctifs/ID.patch`, et refuse :

- un texte à remplacer introuvable, ou présent plusieurs fois ;
- une syntaxe cassée (Java, C#, Python, JSON, YAML), plus de 5 fichiers ou de 120 lignes, un secret ;
- un test qui écraserait un fichier existant, ou l'absence de test sans raison ;
- un patch que Git n'applique pas.

Un correctif n'est jamais appliqué, et ni le code ni son test ne sont exécutés : à relire et à lancer par une personne. Si le code change, le DAT signale que le correctif est à refaire.

```bash
myarchitec decide DOSSIER                                   # liste les propositions
myarchitec decide DOSSIER O-1a2b3c4d --option 2 --author NOM --reason "..."
myarchitec decide DOSSIER N-RISK-1a2b3c4d --reject --author NOM   # écarte un correctif
git apply DOSSIER/correctifs/N-RISK-1a2b3c4d.patch          # depuis la racine du dépôt analysé
```

Un choix tranché devient une décision validée du DAT (`ADR-OPT-…`) et n'est plus reposé.

**Trancher dans le Studio.** `myarchitec ui`, ouvrir le projet, onglet « Propositions de l'IA » : les choix avec leurs options, les correctifs avec leur patch, les risques (réfutés compris) et les autres lectures. Chaque décision est signée et datée, et « Revenir dessus » permet d'en changer. Elle entre dans les documents à la prochaine mise à jour du dossier. Les constats et exigences de l'audit relus par l'IA restent dans l'onglet « Instruction ».

**Trancher en discutant.** Dans un assistant relié en MCP, demander : « On tranche les choix de `DOSSIER` avec `architecture-decision-session` ». La compétence présente les choix un par un, vérifie dans le code ce qu'ils affirment, pose les questions que le dépôt ne tranche pas, puis enregistre votre réponse (`get_architecture_choices`, `decide_architecture_choice`). Elle ne décide jamais. Dans Argos Supervisor, l'enregistrement demande votre approbation.

**Histoire des décisions.** Pour une décision retrouvée dans le code, un choix ou un compromis, le DAT donne le premier commit connu des lignes citées. Les messages de commit sont aussi montrés au modèle, qui peut y trouver la raison du choix. Noms et adresses n'y figurent pas. Un dépôt distant est lu à son dernier commit : il n'a pas d'histoire.

Essai du 30 décembre 2026 sur KafkaExplorer (4,52 $, 53 min, claude-opus-5-5) : 3 choix fondés sur des lignes exactes, 6 compromis, 1 correctif sur 5 problèmes retenus. Son test échoue sans le correctif et passe avec, exécuté à part sur la classe corrigée. Deux des choix oubliaient une nuance du code (commentaire qui justifie l'exception, copie gardée en mémoire) : la consigne a été précisée depuis, et le modèle peut maintenant demander qui appelle un code (`callers`), sans nouvel essai. La relecture de l'audit n'a rien donné : la réponse à la première exigence a été refusée parce qu'elle était trop longue, puis le budget de l'étape était épuisé. Un texte trop long est désormais raccourci. Le test du DAT n'a pas été fait non plus.

## Test des documents

Un document juste peut rester inutile. La mission le vérifie pour le DAA et le DAT :

1. un modèle tire huit questions du code, chacune avec sa réponse, trois réponses fausses et une preuve contrôlée ;
2. un lecteur neuf y répond avec le seul document, en citant le passage ;
3. Argos Architect corrige lui-même : bon choix, et passage présent dans le document.

Une réponse manquée devient une lecture ordinaire, et entre dans le document à la génération suivante. `mission.md` donne le taux d'avant ces ajouts, et la liste des questions manquées. Repère : 80 %.

Le taux est un repère, pas une preuve : l'outil vérifie que le passage cité existe, pas qu'il porte toute la réponse, et c'est le même modèle qui questionne et qui lit.

Le DEX n'est pas testé : ce qui lui manque vient des personnes, pas du code. Si rien n'a changé depuis le dernier test, il n'est pas refait.

## Avis sur une pull request

`impact-pr` dit, sans modèle, quels documents une PR rend faux. `review-pr` ajoute l'avis d'un modèle sur le code qu'elle change :

```bash
myarchitec review-pr . --base origin/main --out ./pr-review
myarchitec review-pr . --base origin/main --out ./pr-review --known ./audit-output/mon-projet --ai-budget 2
```

- **Ce qui est lu** : les lignes changées, la méthode qui les entoure et ce qui a été retiré. Le modèle peut demander à voir un appelant. Les tests, les documents et les verrous de dépendances ne sont pas relus.
- **Ce qui est gardé** : un défaut qui cite mot pour mot au moins une ligne changée. Chacun est ensuite contre-vérifié, et sort de la liste s'il est réfuté.
- **Ce qui est dit** : les fichiers non relus et la raison, le coût, les points écartés. Une PR sans remarque n'est pas déclarée bonne.
- **Budget** : 1 dollar par passage. Relancée sur le même dossier de sortie, la commande ne relit que les fichiers changés depuis.
- **Sans effet sur la fusion** : l'avis n'approuve et ne bloque rien. Le code de retour ne vaut 1 que si la relecture n'a pas eu lieu.
- `ai: false`, sur la branche de destination ou dans la PR, l'interdit.

Modèles prêts à copier pour GitHub et GitLab : [`ci-templates`](ci-templates/README.md#5-avis-de-lia-sur-le-code-de-la-pr). Seul Claude Code peut servir de moteur, pas encore Argos Supervisor. La commande n'a pas encore été mesurée avec un vrai modèle : ni le taux de fausses alertes ni le coût moyen par PR ne sont connus.

## Budget

Par défaut, la mission s'arrête à 5 dollars ou 1 500 000 jetons. L'appel en cours se termine : le dépassement peut atteindre un appel. Les documents sont quand même produits, et disent ce qui n'a pas été examiné.

### Ce qu'on a mesuré

Une mission sur un petit dépôt de démonstration (trois services Java et Kafka), avec Claude Opus 5.5 et Sonnet 5.5 comme contradicteur, en deux passages :

| Étape | Résultat | Coût |
| --- | --- | ---: |
| Lecture et contre-vérification | 14 risques distincts, tous maintenus | 2,30 $ |
| Relecture de l'audit | 10 points sur 49, soit 0,15 $ le point | 1,48 $ |
| Récit | 6 chapitres sur 6 | 0,68 $ |
| Test des documents | DAA 7 sur 8, DAT 8 sur 8 | 1,34 $ |

Pour tout examiner sur ce dépôt, compter une dizaine de dollars. Les parts de budget ont été resserrées depuis, et n'ont pas encore été mesurées sur une mission complète.

Le coût est celui que l'agent déclare. Argos Supervisor ne le connaît que si un tarif est réglé (`kex.agent.token-budget.input-token-cost-micros` et `output-token-cost-micros`) : sinon, seule la limite de jetons joue, et le coût s'affiche « non communiqué ».

`mission.json` garde l'état, `mission.md` le résume.

## Mesurer un modèle

```bash
python -m myarchitec.mission_eval --model MODELE --out resultat.json
```

[`evals/mission-cases.yml`](../evals/mission-cases.yml) contient 30 petits codes : 10 défauts vécus, 10 défauts introduits, 10 pièges, corrects malgré les apparences. Chacun passe par la consigne et les contrôles d'une vraie lecture. La commande dit combien de défauts sont trouvés, combien de pièges sont laissés tranquilles, et ce que cela a coûté. La lancer avant de changer de modèle ou de consigne.

`resultat.json` garde le texte de chaque risque : le relire avant de conclure sur un piège raté, car le modèle a pu signaler un autre problème sur la même ligne. De même, un défaut compte comme trouvé dès que sa ligne est citée ; l'explication n'est pas notée.

Pour mesurer aussi la contre-vérification :

```bash
python -m myarchitec.mission_eval --challenge MODELE --out resultat.json
python -m myarchitec.mission_eval --from resultat.json --challenge AUTRE_MODELE   # mêmes risques, autre contradicteur
```

Le contradicteur reçoit les risques trouvés, plus une fausse alerte écrite d'avance pour chacun des 10 pièges. La commande dit combien de fausses alertes il réfute, et surtout combien de vrais défauts il réfute à tort.

L'enquête par exigence a son propre jeu, 12 petits dépôts :

```bash
python -m myarchitec.requirement_eval --model MODELE --out resultat-exigences.json
```

Il compte à part l'erreur grave : « conforme » là où une ligne montre le contraire. Claude Opus 5.5 : 10 cas justes sur 12, aucune erreur grave ; les 2 autres concluaient bien, mais des contrôles trop stricts, assouplis depuis, les ont refusés.

Limites : ces codes sont courts et tiennent dans un seul fichier. Une bonne note ne prouve pas la même qualité sur un grand dépôt.

## Écrire son propre agent

```text
start_mission(source_path, output_dir)
répéter
    étape = next_mission_step(output_dir)
    si étape.status = done : fin
    si étape.needs_model : réponse = modèle(étape.prompt, étape.answer_schema)
    submit_mission_step(output_dir, étape.step_id, réponse, usage)
```

À la contre-vérification, `étape.avoid_models` nomme les modèles qui ont écrit les risques : en prendre un autre si possible.

`status: working` : l'analyse continue, rendre la même étape un peu plus tard. Un appel au modèle qui échoue se rend avec `error`, et toujours `usage` s'il est connu, `finish_reason` compris.
