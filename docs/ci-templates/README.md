# Templates CI/CD — Dossier à jour et gouvernance des Pull Requests

> Guide d'[Argos Architect](../../README.fr.md), de la [suite ARGOS](https://devdownin.github.io/Argos/).

Sauf l'avis de l'IA (section 5), ces templates prêts à l'emploi exécutent `myarchitec impact-pr` **sans aucun LLM** (100 % déterministe, air-gapped) sur chaque Pull Request / Merge Request afin de détecter automatiquement :

- les sections de **DAT arc42** et de **spécifications (`FEAT-*`, `UC-*`, `RG-*`)** devenues obsolètes (`STALE`) suite aux fichiers modifiés par la PR ;
- les écarts éventuels d'audit ou de complétude lorsque `--current-audit` ou `--current-dat` est fourni.

## Fichiers disponibles

- **GitLab CI (Merge Request) :** [`gitlab-ci-impact-pr.yml`](gitlab-ci-impact-pr.yml)
- **GitHub Actions (Pull Request + commentaire sticky) :** [`github-actions-impact-pr.yml`](github-actions-impact-pr.yml)

- **Avis de l'IA sur le code de la PR :** [`github-actions-review-pr.yml`](github-actions-review-pr.yml) et [`gitlab-ci-review-pr.yml`](gitlab-ci-review-pr.yml)
- **Dossier régénéré à chaque fusion, GitHub Actions :** [`github-actions-dossier.yml`](github-actions-dossier.yml)
- **Dossier régénéré à chaque fusion, GitLab CI :** [`gitlab-ci-dossier.yml`](gitlab-ci-dossier.yml)

---

## 0. Dossier régénéré à chaque fusion

Le modèle lance `myarchitec analyze` sur la branche principale et publie le dossier complet en artefact. Sur GitHub, la synthèse d'une page s'affiche aussi sur la page du workflow.

- **Réglages** : `myarchitec init` crée `myarchitec.yml`. La CI n'a pas d'autre option à porter.
- **Scanners sécurité & supply-chain (`MYARCHITEC_ALLOW_EXEC`)** : l'image `ghcr.io/devdownin/myarchitect:latest` embarque `gitleaks`, `trufflehog`, `semgrep`, `trivy`, `osv-scanner`, `syft` (SBOM CycloneDX), `hadolint` et `soffice`. Activés par défaut (`MYARCHITEC_ALLOW_EXEC="true"`) via `--allow-exec`, ils peuvent être désactivés (`"false"`) sur un runner totalement air-gapped.
- **Réponses humaines** : versionnez `myarchitec.answers.yml` à la racine du dossier analysé (le dépôt, ou le service visé dans un monorepo). Une saisie faite dans un dossier généré, elle, ne survit pas à un artefact de CI.
- **Référence des PR (GitHub)** : le dossier est gardé en cache. Dans `github-actions-impact-pr.yml`, mettez `MYARCHITEC_BASELINE_DIR` à `audit-output/dossier` pour vous passer d'une baseline versionnée.

---

## 1. Prérequis : générer la baseline (`myarchitec-graph.json`)

Depuis votre branche principale (`main`), générez le dossier de référence contenant le graphe unifié AKM v2 (`myarchitec-graph.json`) :

```bash
myarchitec pre-audit . --out ./docs/architecture/baseline
myarchitec dossier ./docs/architecture/baseline
```

> Vous pouvez aussi stocker cette baseline dans un artefact CI de la branche `main` ou un dépôt de gouvernance dédié, puis pointer `MYARCHITEC_BASELINE_DIR` vers ce répertoire.

---

## 2. Mise en place

### GitLab CI
1. Copiez [`gitlab-ci-impact-pr.yml`](gitlab-ci-impact-pr.yml) dans votre dépôt (ou incluez-le via `include: local:`).
2. Ajustez `MYARCHITEC_BASELINE_DIR` si votre baseline n'est pas dans `docs/architecture/baseline`.
3. *(Optionnel)* Déclarez une variable CI masquée `GITLAB_MR_COMMENT_TOKEN` (jeton projet avec portée `api`) pour publier automatiquement `pr-impact.md` en commentaire de Merge Request.

### GitHub Actions
1. Copiez [`github-actions-impact-pr.yml`](github-actions-impact-pr.yml) dans `.github/workflows/myarchitec-impact-pr.yml`.
2. Vérifiez que le workflow dispose de `permissions: pull-requests: write` (déjà déclaré dans le template) : un unique commentaire PR identifié par `<!-- myarchitec-impact-pr -->` est créé puis mis à jour à chaque push.

---

## 3. Modes d'application & codes retour

| Flag / Variable | Effet | Code retour |
|---|---|---|
| Mode informatif (défaut) | Publie `pr-impact.md` & `pr-impact.json` + commentaire PR sans bloquer le merge | `0` |
| `--fail-on-schema-risk` | Bloque la PR sur un risque élevé pour les données (perte, migration déjà appliquée modifiée, écart code/base) | `2` |
| `--fail-on-stale` (`MYARCHITEC_FAIL_ON_STALE=true`) | Bloque la PR dès qu'au moins un artefact DAT/Spec passe à `STALE` | `2` |
| `--fail-on-regression` (`MYARCHITEC_FAIL_ON_REGRESSION=true`) | Bloque la PR en cas de régression sur `--current-audit` (nouveau constat bloquant ou baisse de score) | `2` |

---

## 4. Combiner avec le gate CAT et `myarchitec diff` en pré-release

En complément du contrôle léger `impact-pr` sur chaque PR, il est recommandé de lancer un pré-audit complet (`myarchitec pre-audit`) sur la branche de release ou en nuitée afin de rafraîchir la baseline, vérifier le verdict **Go/No-Go CAT** et alimenter l'onglet **Portefeuille SI** d'**Argos Architect Studio** (`myarchitec ui`).

Pour comparer deux releases, deux branches ou deux dossiers d'analyse (audit + verdict CAT, graphe AKM v2, endpoints API, topics Kafka, tables SQL et dérives d'ontologie `SL-CONCEPT-DRIFT`) avec un schéma Mermaid en diff visuel :

```bash
myarchitec diff ./docs/architecture/baseline ./audit-output/current --output ./audit-output/arch-diff
```

Si vous passez directement deux dépôts sources sans analyse préalable, ajoutez `--from-source` (ou laissez l'auto-détection les analyser en lecture seule) : `arch-diff.{html,md,mmd,json}` peut ensuite être publié en artefact CI.

---

## 5. Avis de l'IA sur le code de la PR

Facultatif, et payant : `myarchitec review-pr` envoie le code changé à un modèle, vérifie ce qu'il cite, fait réfuter chaque défaut, puis tient à jour un seul commentaire. Il ne bloque aucune fusion. Détail : [`mission-ia.md`](../mission-ia.md#avis-sur-une-pull-request).

**GitHub** : copiez [`github-actions-review-pr.yml`](github-actions-review-pr.yml) dans `.github/workflows/`, puis ajoutez le secret `ANTHROPIC_API_KEY`.

**GitLab** : reprenez [`gitlab-ci-review-pr.yml`](gitlab-ci-review-pr.yml), puis ajoutez les variables masquées `ANTHROPIC_API_KEY` et `GITLAB_MR_COMMENT_TOKEN` (portée `api`). Sans la seconde, l'avis reste dans les artefacts.

| Réglage | Effet |
|---|---|
| `MYARCHITEC_AI_BUDGET` | Dépense maximale par passage, 1 dollar par défaut |
| `MYARCHITEC_REF` | Version d'Argos Architect installée. `review-pr` demande la 0.10.0 ou plus ; d'ici sa publication, `main` |
| `CLAUDE_CODE_VERSION` | Version de Claude Code installée |

- **PR venue d'un fork** : pas d'avis, car elle n'a pas accès à la clé. N'employez pas `pull_request_target` pour contourner cela.
- **Rien de la PR n'est exécuté** : l'outil est installé hors du dépôt, et le modèle n'a aucun outil.
- **Qui peut lire la clé ?** Une personne qui a le droit de pousser une branche peut modifier le workflow, donc y lire le secret. Donnez à cette clé un plafond de dépense chez le fournisseur.
