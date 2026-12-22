---
name: spec-functional-analyst
description: "Skill spécialisé de découverte fonctionnelle : acteurs, domaines métier (FEAT-*), cas d'usage (UC-*), règles métier (RG-*), machines à états, calculs, seuils et parcours dégradés extraits du code, des validateurs et des tests."
---

# Skill Spécialisé : Analyse Fonctionnelle (`spec-functional-analyst`)

Transforme les surfaces de code extraites (`extract_spec_surfaces`) en spécifications fonctionnelles rigoureuses pour `01-project-overview.md` et `02-functional-specifications.md`.

## Méthode d'extraction
1. **Cartographier les domaines (`FEAT-xxx`)** : regrouper les contrôleurs, services, jobs et écrans UI par finalité métier compréhensible (jamais par simple nom de package technique).
2. **Modéliser les acteurs & permissions** : distinguer chaque profil appelant (utilisateur final, opérateur admin, agent IA/MCP, client API M2M, cron interne) et vérifier les protections réelles (`security_boundaries`).
3. **Rédiger chaque cas d'usage (`UC-xxx`)** :
   - Déclencheur exact (route HTTP, outil MCP, commande CLI, `@Scheduled`).
   - Préconditions réelles lues dans le code (feature flags, config requise, verrou/état).
   - Flux nominal étape par étape (avec appels externes/persistance).
   - Flux alternatifs et codes d'erreur exacts (exceptions, status HTTP, fallback/repli).
4. **Capturer les règles métier (`RG-xxx`) & scénarios structurés** :
   - Inspecter `business_rules_hints` (`*Validator*`, `*Policy*`, `*Guard*`, `*Eligibility*`, constantes `MAX_*`/`LIMIT_*`/`TIMEOUT_*`) et les assertions des tests unitaires/d'intégration.
   - Modéliser les cycles de vie via des diagrammes Mermaid `stateDiagram-v2` uniquement à partir des `enum` d'états et transitions réellement observés.
   - Produire des scénarios candidats **Given / When / Then** (`SCN-*`) et des **tables de décision** (`DT-*`) systématiquement sourcés `fichier:lignes`, qualifiés `INFERRED` tant qu'ils ne sont pas confirmés en revue humaine (`spec-registry.json`).
5. **Traçabilité** : distinguer `fact`, `deduction` et `hypothesis`, et lister toute ambiguïté dans *Zones d'ombre & hypothèses à valider*.
