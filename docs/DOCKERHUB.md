# Argos Architect — De votre code source à une architecture gouvernée, prouvée et vivante

> Fait partie de la [suite Argos](https://devdownin.github.io/Argos/) : [Argos Portal](https://github.com/devdownin/Argos) · [Argos Explorer](https://github.com/devdownin/Kafkaexplorer) · [Argos Supervisor](https://github.com/devdownin/Kex-anHarness) · **Argos Architect** · [Argos RAG](https://github.com/devdownin/SpectraLLM)

**Site web :** [devdownin.github.io/myarchitect](https://devdownin.github.io/myarchitect/) · **Code source :** [github.com/devdownin/myarchitect](https://github.com/devdownin/myarchitect) · **Supervision ARGOS :** [devdownin.github.io/Argos](https://devdownin.github.io/Argos/) · **Miroir GHCR :** `ghcr.io/devdownin/myarchitect` · **Licence :** AGPL v3

**Argos Architect** transforme n'importe quel dépôt de code en **spécifications fonctionnelles & techniques traçables**, en **Dossier d'Architecture Technique vivant (arc42)**, en **audit de conformité Go/No-Go CAT** et en **cartographie transverse SI** — avec **zéro hallucination** et **zéro modification** de votre code source (**Java / Spring Boot**, **.NET / ASP.NET Core**, **Python**, **TypeScript**).

| Sans Argos Architect | Avec Argos Architect |
|---|---|
| Documentation et DAT obsolètes dès le sprint suivant | **Documentation vivante** : détection automatique des dérives (`STALE`) sur chaque PR |
| Audits longs, subjectifs ou difficiles à opposer en comité | **Preuves vérifiées verbatim (`fichier:lignes`)** et verdict objectif **Go/No-Go CAT** |
| Silos entre specs, DAT, audit sécurité et supervision | **Graphe de connaissances unifié (AKM v2)** reliant composants, règles métier, constats et ADR |
| Rapports bruts inexploitables hors de l'équipe dev | **Livrables prêts CODIR & CAT** : Word (`.docx`), PDF, HTML 100 % offline, OpenAPI, C4, FINOS CALM, TechDocs |

---

## Pourquoi utiliser l'image officielle Argos Architect ?

- **Prête à l'emploi & isolée (*air-gapped*)** — Tourne sans accès Internet (`--network none`), avec votre dépôt cible monté en lecture seule (`:ro`) et sous un utilisateur non-root (`auditor`).
- **Zéro hallucination, 100 % traçable** — Chaque constat, cas d'usage (`UC-*`) ou règle métier (`RG-*`) cite un chemin et des lignes vérifiés ; les secrets potentiels sont masqués automatiquement et bloqués par la QA (`SECRET_EXPOSURE_BLOCKED`).
- **Conformité modulaire & sectorielle** — **35 exigences** par défaut extensibles à **60 exigences** via **10 packs YAML** (`DORA`, `HDS`, `NIS2`, `RGAA`, `FinOps / GreenIT`, `AI / MCP`, `Souveraineté`, `Release Ops`).
- **IA-natif (MCP) ET autonome en CI/CD sans LLM** — Expose **70 outils MCP**, **12 Resources**, **12 Prompts** et **14 Agent Skills** pour Gemini, Claude, ChatGPT, Codex et [Argos Supervisor](https://github.com/devdownin/Kex-anHarness), tout en fonctionnant de façon 100 % déterministe en pipeline CI/CD.
- **Chaîne d'approvisionnement signée** — Image publiée avec **SBOM**, provenance **SLSA** et signature **Cosign (keyless)**.

---

## Les documents produits

Une seule commande, `analyze`, écrit tout le dossier. Rien n'est inventé : ce que le code ne dit pas devient une question, avec son destinataire.

| Document | Répond à | Formats |
|---|---|---|
| **Synthèse** | Où en est l'application, quelles décisions prendre ? | Word (une page), Markdown |
| **Quoi de neuf** | Qu'est-ce qui a changé depuis le dossier précédent ? | Word, Markdown |
| **Architecture applicative (DAA)** | Comment l'application est-elle construite ? Composants, modèle de données, interfaces, flux, métriques | Word, HTML, Markdown, JSON |
| **Architecture technique (DAT arc42)** | Où et comment tourne-t-elle ? Diagrammes C4, déploiement, décisions | Word, HTML, Markdown, JSON |
| **Exploitation (DEX)** | Comment la tenir en production ? Supervision, procédures, reprise, points bloquants | Word, HTML, Markdown, JSON |
| **Audit** | Est-elle conforme ? Verdict CAT, constats, risques et plan de remédiation | Word, HTML, Markdown, JSON |
| **Questions ouvertes** | Que faut-il demander, et à qui ? | Word, Markdown, YAML à compléter |

Le DAA et le DAT donnent la **version, la fin de support et le statut LTS** des composants principaux.

---

## Ce qui est embarqué dans l'image

Basée sur `python:3.12-slim` (utilisateur non-root `auditor`), l'image pré-installe toute la chaîne d'analyse et de restitution :

| Catégorie | Outils inclus |
|---|---|
| **Cœur Argos Architect** | CLI `myarchitec`, serveur MCP unifié (`myarchitec-mcp`, 70 outils), moteurs DAA, DAT et DEX, graphe AKM v2, Argos Architect Studio |
| **Sécurité & Secrets** | `gitleaks`, `trufflehog`, `semgrep` *(venv isolé)*, `hadolint` |
| **Supply Chain & CVE** | `trivy`, `osv-scanner`, `syft` *(SBOM CycloneDX)* |
| **Restitution & Git** | `libreoffice-writer` *(conversion PDF)*, `git`, graphiques haute résolution & portails HTML 100 % offline |

---

## Parcours unifié en 6 étapes

| Étape | Valeur produite | Livrables phares |
|---|---|---|
| **1. Découvrir & Spécifier** | Domaines métier (`FEAT-*`), cas d'usage (`UC-*`), règles (`RG-*`) et contrats SI | `01/02/03-*.md`, OpenAPI 3.1, Structurizr C4, FINOS CALM, TechDocs |
| **2. Documenter** | Architecture applicative (DAA), technique (DAT **arc42**) et exploitation (DEX) | `daa.docx`, `dat.docx`, `dex.docx`, leurs portails HTML, ADR MADR |
| **3. Auditer & Prioriser** | Évaluation 13 axes (AST, Tarjan, hotspots, EOL), verdict **Go/No-Go CAT** | Rapport Word 13 sections (ou exécutif), `audit-dashboard.html`, `human-review.yml` |
| **4. Unifier & Valider** | Contrôle des contradictions entre l'audit, le DAA, le DAT et le DEX | `synthese.docx`, `quoi-de-neuf.docx`, `questions.docx`, `dossier-index.md`, Argos Architect Studio |
| **5. Gouverner les PR** | Détection déterministe **sans LLM** des dérives documentaires (`STALE`) | Rapport d'impact PR, tendances multi-audits |
| **6. Piloter le SI & ARGOS** | Topologie multi-dépôts (Kafka SVG interactif, trace par méthode, fusion cluster, Avro/Protobuf, REST, BDD partagées) & supervision | `system-landscape`, `kafka-landscape` (HTML SVG/DOT), manifeste ARGOS signé RFC 8785 |

---

## Démarrage rapide

### 1. Vérifier l'image et les outils embarqués

```bash
docker run --rm compagnonsdudev/myarchitect:latest doctor
```

### 2. Produire tous les documents d'un dépôt, sans réseau ni LLM

```bash
docker run --rm --network none \
  -v /chemin/vers/mon-repo:/workspace:ro \
  -v /chemin/vers/audit-output:/audit-output \
  compagnonsdudev/myarchitect:latest analyze /workspace --out /audit-output
```

Ouvrez ensuite `synthese.docx` et `dossier-index.md`. Pour l'audit seul avec les scanners embarqués, remplacez `analyze /workspace --out /audit-output` par `pre-audit /workspace --out /audit-output --allow-exec` *(aussi en une commande via [`docker-compose.audit.yml`](https://github.com/devdownin/myarchitect/blob/main/docker-compose.audit.yml))*.

### 3. Démarrer le serveur MCP Streamable HTTP (port `8090`)

```bash
docker run --rm -p 8090:8090 \
  -e MYARCHITEC_MCP_AUTH_TOKEN="votre-jeton-secret" \
  -v /chemin/vers/mon-repo:/workspace:ro \
  -v /chemin/vers/audit-output:/audit-output \
  compagnonsdudev/myarchitect:latest mcp --profile read-only \
  --transport streamable-http --host 0.0.0.0 --port 8090 --serve-reports /audit-output
```

---

## Volumes, port & tags

| Élément | Détail |
|---|---|
| **`/workspace`** | Dépôt Git ou dossier source à analyser — montage recommandé en lecture seule (`:ro`). Pour un seul service d'un monorepo, montez le dépôt et visez son sous-dossier (`analyze /workspace/services/billing`) : il est audité seul, au commit du dépôt |
| **`/audit-output`** | Répertoire de sortie des livrables (`.docx`, `.pdf`, `.html`, `.json`, `.md`, `evidence/`) |
| **Port `8090`** | Serveur MCP Streamable HTTP et galerie de rapports `/reports/` |
| **Utilisateur** | `auditor` (non-root) |
| **Tags** | `latest` (branche `main` stable), `X.Y.Z` & `X.Y` (version `pyproject.toml` et tags `v*`), `sha-<commit>` |
| **Image Docker Hub** | `compagnonsdudev/myarchitect:latest` |
| **Miroir GHCR** | `ghcr.io/devdownin/myarchitect:latest` |

---

## Documentation & liens

- **Site web & explorateur des 70 outils MCP :** [devdownin.github.io/myarchitect](https://devdownin.github.io/myarchitect/)
- **Guide de parcours en 6 étapes :** [docs/parcours-utilisation.md](https://github.com/devdownin/myarchitect/blob/main/docs/parcours-utilisation.md)
- **Intégration Clients IA (Gemini, Claude, ChatGPT, Codex, Argos Supervisor) & Docker :** [docs/integration-clients.md](https://github.com/devdownin/myarchitect/blob/main/docs/integration-clients.md)
- **Réglages, réponses aux questions et « quoi de neuf » :** [reglages-et-reponses.md](https://github.com/devdownin/myarchitect/blob/main/docs/reglages-et-reponses.md)
- **Guides par document :** [architecture-applicative.md](https://github.com/devdownin/myarchitect/blob/main/docs/architecture-applicative.md) · [dossier-exploitation.md](https://github.com/devdownin/myarchitect/blob/main/docs/dossier-exploitation.md) · [specification-discovery.md](https://github.com/devdownin/myarchitect/blob/main/docs/specification-discovery.md) · [dat-engine.md](https://github.com/devdownin/myarchitect/blob/main/docs/dat-engine.md) · [audit.md](https://github.com/devdownin/myarchitect/blob/main/docs/audit.md)
- **Supervision ARGOS :** [docs/supervision-manifest.md](https://github.com/devdownin/myarchitect/blob/main/docs/supervision-manifest.md)
- **Licence :** [GNU AGPL v3.0](https://github.com/devdownin/myarchitect/blob/main/LICENSE)
