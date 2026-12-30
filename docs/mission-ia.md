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
2. **Lecture du code** : le plan de [`lecture-du-code.md`](lecture-du-code.md), quatre sujets à la fois, avec les défauts que ces lignes montrent.
3. **Relecture de l'audit** : constats, puis exigences sans preuve, comme dans [`instruction-audit.md`](instruction-audit.md).
4. **Récit** de l'application.
5. **Documents** régénérés, sans modèle.

Le modèle n'a aucun outil. S'il veut chercher ou relire, il le demande dans sa réponse, deux fois au plus par étape : Argos Architect fait la recherche et montre le résultat.

## Ce qui est contrôlé

- Une citation absente des lignes citées est refusée. Le refus revient une fois au modèle avec son motif, puis le sujet est **mis de côté** et nommé dans `mission.md`.
- Une réponse coupée par la limite de sortie du modèle fait revenir les mêmes sujets par lots de moitié. Un sujet seul encore coupé deux fois est mis de côté : relever alors la limite (`max-tokens` dans Argos Supervisor) et relancer.
- Les secrets reconnus sont masqués avant l'envoi. Le reste du code montré part chez le fournisseur du modèle.
- `ai: false` dans `myarchitec.yml` interdit toute mission sur le dépôt.
- Aucun avis ne change le score, la criticité ou le verdict.

## Budget

Par défaut, la mission s'arrête à 5 dollars ou 1 500 000 jetons. L'appel en cours se termine : le dépassement peut atteindre un appel. Les documents sont quand même produits, et disent ce qui n'a pas été examiné.

Le coût est celui que l'agent déclare. Argos Supervisor ne le connaît que si un tarif est réglé (`kex.agent.token-budget.input-token-cost-micros` et `output-token-cost-micros`) : sinon, seule la limite de jetons joue, et le coût s'affiche « non communiqué ».

`mission.json` garde l'état, `mission.md` le résume.

## Mesurer un modèle

```bash
python -m myarchitec.mission_eval --model MODELE --out resultat.json
```

[`evals/mission-cases.yml`](../evals/mission-cases.yml) contient 30 petits codes : 10 défauts vécus, 10 défauts introduits, 10 pièges, corrects malgré les apparences. Chacun passe par la consigne et les contrôles d'une vraie lecture. La commande dit combien de défauts sont trouvés, combien de pièges sont laissés tranquilles, et ce que cela a coûté. La lancer avant de changer de modèle ou de consigne.

`resultat.json` garde le texte de chaque risque : le relire avant de conclure sur un piège raté, car le modèle a pu signaler un autre problème sur la même ligne. De même, un défaut compte comme trouvé dès que sa ligne est citée ; l'explication n'est pas notée.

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

`status: working` : l'analyse continue, rendre la même étape un peu plus tard. Un appel au modèle qui échoue se rend avec `error`, et toujours `usage` s'il est connu, `finish_reason` compris.
