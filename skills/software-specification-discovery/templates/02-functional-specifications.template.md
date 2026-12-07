# 02 — Spécifications fonctionnelles : <PROJECT_NAME>

## 1. Domaines fonctionnels & fonctionnalités (`FEAT-*`)

| ID | Domaine | Fonctionnalité | Description synthétique | Preuves |
|---|---|---|---|---|
| `FEAT-001` | `<Domaine>` | `<Nom fonctionnalité>` | `<Capacité métier réelle>` | `` `<fichier:lignes>` `` |

## 2. Matrice acteurs, rôles & permissions

| Acteur / Identité | Surface / Ressource | Droits & garde-fous effectifs | Preuves |
|---|---|---|---|
| `<Rôle>` | `<Routes / outils>` | `<Autorisé / authentifié / scope requis / refusé>` | `` `<fichier:lignes>` `` |

## 3. Cas d'usage détaillés (`UC-*`)

### UC-001 — <Titre du cas d'usage>
- **Fonctionnalité liée** : `FEAT-001` · **Niveau** : `fact` · **Preuves** : `` `<fichier:lignes>` ``
- **Acteurs** : `<Acteur principal>`
- **Déclencheur** : `<Action utilisateur, endpoint HTTP, appel MCP, tâche planifiée ou événement>`
- **Préconditions** : `<État ou configuration requise>`
- **Flux nominal** :
  1. `<Étape 1>`
  2. `<Étape 2>`
- **Flux alternatifs & gestion d'erreurs** :
  - `<Cas d'erreur -> code HTTP / réponse / repli>`
- **Postconditions** : `<État persisté, événement émis ou réponse retournée>`

## 4. Règles métier (`RG-*`), seuils & états

| ID | Règle métier | Paramètres / seuils / contraintes | Niveau | Preuves |
|---|---|---|---|---|
| `RG-001` | `<Description précise de la règle>` | `<Constante, expression, validateur>` | `fact` | `` `<fichier:lignes>` `` |

```mermaid
stateDiagram-v2
    [*] --> EtatInitial
```

## 5. Interfaces, comportements dégradés & hypothèses à valider

### Écrans / parcours UI (si interface graphique présente)
- `<Route / page>` — `<rôle fonctionnel et endpoints consommés>` (`` `<fichier:lignes>` ``)

### Comportements en mode dégradé
- `<Comportement si dépendance indisponible / timeout / quota atteint>` (`` `<fichier:lignes>` ``)

### Zones d'ombre & hypothèses à valider (`[HYPOTHÈSE]` / `[DÉDUCTION]`)
- `[HYPOTHÈSE]` `<Point ambigu nécessitant validation PO/métier>` (`` `<fichier:lignes>` ``)
