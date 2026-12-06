# Décisions d'alignement — Spécification & Skill d'audit

**Version :** 1.0  
**Date :** 2026-12-06  
**Références :** [audit.md](./audit.md) · [SKILL.md](../skills/software-architecture-audit/SKILL.md)

Ce document formalise les arbitrages pris pour résoudre les écarts entre la spécification de gouvernance (`docs/audit.md`) et le skill d'exécution initial (`skills/software-architecture-audit/SKILL.md`).

---

## 1. Orchestration et interface MCP

- **Décision :** Le `SKILL.md` devient un orchestrateur léger qui s'appuie en priorité sur trois serveurs MCP modulaires séparés par niveau de privilège :
  1. `myarchitec-repo-mcp` (`read_only`) : lecture, inventaire, graphes, cartographie, heuristiques statiques.
  2. `myarchitec-tools-mcp` (`isolated_exec`) : exécution isolée d'outils externes (`gitleaks`, `semgrep`, `trivy`, `ArchUnit`, `NetArchTest`), **désactivée par défaut** et activable uniquement via `--allow-exec`.
  3. `myarchitec-report-mcp` (`state_write_output_only`) : chargement de référentiels, gestion des preuves, validation QA et génération `.docx` / `.md` dans `audit-output/`.
- **Mode dégradé :** Si un outil externe est absent ou si l'exécution n'est pas autorisée, l'audit bascule sur l'analyse statique Python en lecture seule et consigne explicitement la limite dans le manifeste et le rapport.

---

## 2. Périmètre langages V1

- **Décision :** **Java** (Spring Boot, Maven/Gradle) et **.NET** (ASP.NET Core, `.sln`/`.csproj`) sont prioritaires en V1.
- **Extensibilité :** Les parseurs d'inventaire, graphes et heuristiques sont organisés par adaptateurs afin de pouvoir ajouter Node/TypeScript ou Python en V2 sans modifier le noyau d'audit ni le schéma JSON.

---

## 3. Outils externes V1

- **Décision :** Les connecteurs prioritaires en V1 sont :
  - **Secrets :** `gitleaks` (avec scanner Python regex + entropie intégré en fallback).
  - **SAST :** `semgrep`.
  - **Vulnérabilités / conteneurs / dépendances :** `trivy`.
  - **Règles d'architecture Java :** `ArchUnit` (si compilation/test autorisé) + analyse statique des imports.
  - **Règles d'architecture .NET :** `NetArchTest` (si compilation/test autorisé) + analyse statique des `ProjectReference` / namespaces.

---

## 4. Schéma unifié `audit-results` v1.2 et taxonomie

- **Décision :** Unification vers `schemas/audit-results.schema.json` (`schema_version = "1.2"`).
- **Enums normalisés en anglais dans le JSON** pour l'interopérabilité machine-readable :
  - `ComplianceStatus` : `compliant`, `partially_compliant`, `non_compliant`, `not_verifiable`, `not_applicable`
  - `FindingStatus` : `non_compliant`, `partially_compliant`, `observation`
  - `Severity` : `critical`, `high`, `medium`, `low`, `info`
  - `Confidence` : `high`, `medium`, `low`
  - `InfoLevel` : `fact`, `deduction`, `hypothesis`
  - `HumanReviewStatus` : `pending`, `validated`, `contested`, `waived`
- **Traduction française officielle :** Centralisée dans `myarchitec.common.labels` pour le rendu `.docx` et `.md`.
- **Invariants appliqués par code (Pydantic + JSON Schema + QA) :**
  - Un constat `critical` avec `confidence == low` est interdit.
  - Les statuts `not_verifiable` et `not_applicable` exigent une justification écrite non vide.
  - Les statuts `non_compliant` et `partially_compliant` dans la matrice de conformité exigent au moins un `finding_id` lié.
  - Chaque constat inclut un bloc `human_review` permettant la validation, contestation ou dérogation (`waived` avec motif et date d'expiration optionnelle).

---

## 5. Indicateurs et score de maturité

- **Décision :** Conserver les deux approches complémentaires :
  1. **Répartition complète et non biaisée** (nombre et pourcentage pour chacun des 5 statuts, sans jamais masquer `not_verifiable`).
  2. **Score de maturité 0–100 transparent** calculé automatiquement par `compute_maturity()` :
     - Points par exigence évaluable (hors `not_applicable` et `not_verifiable`) : `compliant = 1.0`, `partially_compliant = 0.5`, `non_compliant = 0.0`.
     - Formule : `score = round(100 * sum_points / evaluable_count, 1)`.
     - Niveaux : `< 40` (`low` / Faible), `40–69.9` (`medium` / Moyenne), `70–89.9` (`good` / Bonne), `>= 90` (`high` / Élevée).
     - `is_indicative = True` si le taux de `not_verifiable` sur les exigences applicables dépasse `25 %` (ou si aucune exigence n'est évaluable).
     - **Plafond :** tout constat `critical` ouvert (i.e. dont `human_review.status != "waived"`) plafonne le niveau de maturité à `medium` (Moyenne).

---

## 6. Structure du rapport Word et phases d'exécution

- **Décision rapport Word :** 13 sections unifiées générées depuis un template `.docx` versionné (`templates/`) et `audit-results.json` :
  1. Page de garde
  2. Synthèse exécutive (incluant points forts, indicateurs, top 5 risques, arbitrages attendus)
  3. Périmètre, méthodologie et limites
  4. Cartographie technique (présentation applicative & stack)
  5. Architecture existante (diagrammes C4/flux légendés)
  6. Analyse détaillée par domaine
  7. Sécurité, résilience et exploitabilité
  8. Matrice de conformité complète
  9. Registre des constats (`F-001…` avec statut de revue humaine)
  10. Analyse des risques
  11. Architecture cible et recommandations
  12. Plan de remédiation P0–P3
  13. Annexes (A : manifeste & échantillonnage, B : outils & versions, C : index des preuves, D : contrôle QA & historique revue humaine)
- **Décision phases :** Les phases combinées intègrent à la fois la **vérification QA automatisée** (avant remise pour revue) et le **jalon de revue contradictoire humaine** (validation/contestation/dérogation avant livraison finale).
