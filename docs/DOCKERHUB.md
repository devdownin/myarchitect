# MyArchitec — De votre code source à une architecture gouvernée, prouvée et vivante

**Site web :** [devdownin.github.io/myarchitect](https://devdownin.github.io/myarchitect/) · **Code source :** [github.com/devdownin/myarchitect](https://github.com/devdownin/myarchitect) · **Supervision ARGOS :** [devdownin.github.io/Argos](https://devdownin.github.io/Argos/) · **Miroir GHCR :** `ghcr.io/devdownin/myarchitect` · **Licence :** Apache 2.0

**MyArchitec** transforme n'importe quel dépôt de code en **spécifications fonctionnelles & techniques traçables**, en **Dossier d'Architecture Technique vivant (arc42)**, en **audit de conformité Go/No-Go CAT** et en **cartographie transverse SI** — avec **zéro hallucination** et **zéro modification** de votre code source (**Java / Spring Boot**, **.NET / ASP.NET Core**, **Python**, **TypeScript**).

| Sans MyArchitec | Avec MyArchitec |
|---|---|
| Documentation et DAT obsolètes dès le sprint suivant | **Documentation vivante** : détection automatique des dérives (`STALE`) sur chaque PR |
| Audits longs, subjectifs ou difficiles à opposer en comité | **Preuves vérifiées verbatim (`fichier:lignes`)** et verdict objectif **Go/No-Go CAT** |
| Silos entre specs, DAT, audit sécurité et supervision | **Graphe de connaissances unifié (AKM v2)** reliant composants, règles métier, constats et ADR |
| Rapports bruts inexploitables hors de l'équipe dev | **Livrables prêts CODIR & CAT** : Word (`.docx`), PDF, HTML 100 % offline, OpenAPI, C4, FINOS CALM, TechDocs |

---

## Pourquoi utiliser l'image officielle MyArchitec ?

- **Prête à l'emploi & isolée (*air-gapped*)** — Tourne sans accès Internet (`--network none`), avec votre dépôt cible monté en lecture seule (`:ro`) et sous un utilisateur non-root (`auditor`).
- **Zéro hallucination, 100 % traçable** — Chaque constat, cas d'usage (`UC-*`) ou règle métier (`RG-*`) cite un chemin et des lignes vérifiés ; les secrets potentiels sont masqués automatiquement et bloqués par la QA (`SECRET_EXPOSURE_BLOCKED`).
- **Conformité modulaire & sectorielle** — **35 exigences** par défaut extensibles à **60 exigences** via **10 packs YAML** (`DORA`, `HDS`, `NIS2`, `RGAA`, `FinOps / GreenIT`, `AI / MCP`, `Souveraineté`, `Release Ops`).
- **IA-natif (MCP) ET autonome en CI/CD sans LLM** — Expose **59 outils MCP**, **12 Resources**, **11 Prompts** et **13 Agent Skills** pour Gemini, Claude, ChatGPT, Codex et [Kex-anHarness](https://github.com/devdownin/Kex-anHarness), tout en fonctionnant de façon 100 % déterministe en pipeline CI/CD.
- **Chaîne d'approvisionnement signée** — Image publiée avec **SBOM**, provenance **SLSA** et signature **Cosign (keyless)**.

---

## Ce qui est embarqué dans l'image

Basée sur `python:3.12-slim` (utilisateur non-root `auditor`), l'image pré-installe toute la chaîne d'analyse et de restitution :

| Catégorie | Outils inclus |
|---|---|
| **Cœur MyArchitec** | CLI `myarchitec`, serveur MCP unifié (`myarchitec-mcp`, 59 outils), moteur Auto-DAT arc42, graphe AKM v2, MyArchitec Studio |
| **Sécurité & Secrets** | `gitleaks`, `trufflehog`, `semgrep` *(venv isolé)*, `hadolint` |
| **Supply Chain & CVE** | `trivy`, `osv-scanner`, `syft` *(SBOM CycloneDX)* |
| **Restitution & Git** | `libreoffice-writer` *(conversion PDF)*, `git`, graphiques haute résolution & portails HTML 100 % offline |

---

## Parcours unifié en 6 étapes

| Étape | Valeur produite | Livrables phares |
|---|---|---|
| **1. Découvrir & Spécifier** | Domaines métier (`FEAT-*`), cas d'usage (`UC-*`), règles (`RG-*`) et contrats SI | `01/02/03-*.md`, OpenAPI 3.1, Structurizr C4, FINOS CALM, TechDocs |
| **2. Documenter (Auto-DAT)** | Dossier d'Architecture Technique **arc42** qualifié et toujours à jour | `dat.md`, `dat.html` (C4 SVG interactif), `dat-knowledge.json`, ADR MADR |
| **3. Auditer & Prioriser** | Évaluation 13 axes (AST, Tarjan, hotspots, EOL), verdict **Go/No-Go CAT** | Rapport Word 13 sections (ou exécutif), `audit-dashboard.html`, `human-review.yml` |
| **4. Unifier & Valider** | Cohérence croisée garantie entre specs, DAT et audit | Graphe `myarchitec-graph.json` (AKM v2), `dossier-index.md`, MyArchitec Studio |
| **5. Gouverner les PR** | Détection déterministe **sans LLM** des dérives documentaires (`STALE`) | Rapport d'impact PR, tendances multi-audits |
| **6. Piloter le SI & ARGOS** | Topologie multi-dépôts (Kafka SVG interactif, trace par méthode, fusion cluster, Avro/Protobuf, REST, BDD partagées) & supervision | `system-landscape`, `kafka-landscape` (HTML SVG/DOT), manifeste ARGOS signé RFC 8785 |

---

## Démarrage rapide Docker (3 usages essentiels)

### 1. Vérifier l'image et les outils embarqués

```bash
docker run --rm devdownin/myarchitect:latest doctor
```

### 2. Lancer un pré-audit isolé *air-gapped* (sans LLM, dépôt en lecture seule)

```bash
docker run --rm --network none \
  -v /chemin/vers/mon-repo:/workspace:ro \
  -v /chemin/vers/audit-output:/audit-output \
  devdownin/myarchitect:latest pre-audit /workspace --packs auto --out /audit-output
```

*(Également disponible en 1 commande via [`docker-compose.audit.yml`](https://github.com/devdownin/myarchitect/blob/main/docker-compose.audit.yml).)*

### 3. Démarrer le serveur MCP Streamable HTTP (port `8090`)

```bash
docker run --rm -p 8090:8090 \
  -e MYARCHITEC_MCP_AUTH_TOKEN="votre-jeton-secret" \
  -v /chemin/vers/mon-repo:/workspace:ro \
  -v /chemin/vers/audit-output:/audit-output \
  devdownin/myarchitect:latest mcp --profile read-only \
  --transport streamable-http --host 0.0.0.0 --port 8090 --serve-reports /audit-output
```

---

## Volumes, port & tags

| Élément | Détail |
|---|---|
| **`/workspace`** | Dépôt Git ou dossier source à analyser — montage recommandé en lecture seule (`:ro`) |
| **`/audit-output`** | Répertoire de sortie des livrables (`.docx`, `.pdf`, `.html`, `.json`, `.md`, `evidence/`) |
| **Port `8090`** | Serveur MCP Streamable HTTP et galerie de rapports `/reports/` |
| **Utilisateur** | `auditor` (non-root) |
| **Tags** | `latest` (branche `main` stable), `X.Y.Z` & `X.Y` (version `pyproject.toml` et tags `v*`), `sha-<commit>` |
| **Miroir GHCR** | `ghcr.io/devdownin/myarchitect:latest` |

---

## Documentation & liens

- **Site web & explorateur des 59 outils MCP :** [devdownin.github.io/myarchitect](https://devdownin.github.io/myarchitect/)
- **Guide de parcours en 6 étapes :** [docs/parcours-utilisation.md](https://github.com/devdownin/myarchitect/blob/main/docs/parcours-utilisation.md)
- **Intégration Clients IA (Gemini, Claude, ChatGPT, Codex, Kex-anHarness) & Docker :** [docs/integration-clients.md](https://github.com/devdownin/myarchitect/blob/main/docs/integration-clients.md)
- **Spécifications, Auto-DAT & Audit :** [specification-discovery.md](https://github.com/devdownin/myarchitect/blob/main/docs/specification-discovery.md) · [dat-engine.md](https://github.com/devdownin/myarchitect/blob/main/docs/dat-engine.md) · [audit.md](https://github.com/devdownin/myarchitect/blob/main/docs/audit.md)
- **Supervision ARGOS :** [docs/supervision-manifest.md](https://github.com/devdownin/myarchitect/blob/main/docs/supervision-manifest.md)
- **Licence :** [Apache License 2.0](https://github.com/devdownin/myarchitect/blob/main/LICENSE)
