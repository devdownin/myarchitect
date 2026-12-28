<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="site/brand/architect-dark.svg">
  <img src="site/brand/architect.svg" alt="Argos Architect" width="96">
</picture>

# ARGOS Architect (`AS-ARC`)

### Understand Your System Architecture

**From source code to a governed, evidence-backed, living architecture — with zero hallucinations and zero repository modifications.**

[![CI](https://github.com/devdownin/myarchitect/actions/workflows/ci.yml/badge.svg)](https://github.com/devdownin/myarchitect/actions/workflows/ci.yml)
[![Pages](https://github.com/devdownin/myarchitect/actions/workflows/static.yml/badge.svg)](https://devdownin.github.io/myarchitect/)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![GHCR](https://img.shields.io/badge/ghcr.io-myarchitect-00B4D8?logo=github&logoColor=white)](https://github.com/devdownin/myarchitect/pkgs/container/myarchitect)
[![MCP](https://img.shields.io/badge/MCP-72_Tools_·_14_Skills-071B3A)](docs/mcp-contracts.md)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-00B4D8.svg)](LICENSE)

[Website](https://devdownin.github.io/myarchitect/) · [Product Overview](#product-overview) · [Key Capabilities](#key-capabilities) · [ARGOS Ecosystem](#argos-ecosystem) · [Architecture](#architecture-overview) · [Screenshots](#screenshots--demonstrations) · [Quick Start](#quick-start) · [Roadmap](#roadmap) · [Documentation](#documentation) · [Français](README.fr.md)

</div>

---

> **Argos Architect** (code `AS-ARC`) is the product name of **MyArchitec** within the [ARGOS suite](#argos-ecosystem). The `myarchitect` repository, `myarchitec` Python package and CLI, `myarchitec://` MCP URIs, and container images (`ghcr.io/devdownin/myarchitect`, `compagnonsdudev/myarchitect`) keep their technical identifiers.

---

## Product Overview

**ARGOS Architect (`AS-ARC`)** is the architectural intelligence pillar of the **ARGOS** suite. It transforms any source repository, monorepo sub-service, or multi-repository portfolio into **traceable specifications**, a **living Technical Architecture Dossier (Auto-DAT arc42)**, an **Application Architecture Dossier (DAA)**, an **Operations Dossier (DEX)**, a **Go/No-Go architecture compliance audit**, and **ARGOS supervision manifests** — without modifying a single byte of your codebase.

Built for software architects, Tech Leads, compliance officers, and CIOs, it pairs **deterministic static analysis (zero LLM required)** with **AI assistant workflows via MCP and 14 Agent Skills** across **Java / Spring Boot / JAX-RS**, **.NET / ASP.NET Core**, **Python**, and **TypeScript**.

| Without ARGOS Architect | With ARGOS Architect |
|---|---|
| Architecture docs, DAT, and DEX go stale by the next sprint | **Living documentation:** deterministic drift (`STALE`) detection on every PR |
| Slow, subjective reviews that are hard to defend in committee | **Verbatim verified evidence (`file:lines`)** and objective **Go/No-Go CAT** verdicts |
| Silos between specs, architecture, security, and monitoring | **Unified knowledge graph (AKM v2)** linking components, business rules, findings, ADRs, and ARGOS contracts |
| Raw technical dumps unusable outside engineering | **Executive-ready deliverables:** Word (`.docx`), 100% offline HTML portals, OpenAPI 3.1, C4, FINOS CALM, Backstage TechDocs |

---

## The Challenge

In distributed, multi-team information systems, architectural knowledge decays faster than teams can document it:

- **Architecture dossiers drift away from production code.** C4 diagrams, Kafka event flows, data models, and business rules fall out of sync within weeks.
- **Cross-system dependencies stay hidden.** Orphan Kafka topics, shared databases, EOL runtimes, and ORM-to-SQL migration mismatches surface only during incidents or committee reviews.
- **Monitoring is disconnected from design.** Non-functional requirements (NFRs) and messaging contracts declared in repositories rarely translate reproducibly into runtime supervision.

---

## Product Vision

**ARGOS Philosophy: Understand systems. Anticipate incidents. Master complexity.**

ARGOS Architect turns source code and declarative contracts (`catalog-info.yaml`, `argos-supervision.yaml`) into a **verifiable source of architectural truth**:

- **Understand before judging:** map topology, domains, API/event contracts, and data models before raising findings.
- **Prove every claim:** every finding, use case (`UC-*`), or business rule (`RG-*`) carries an automatically verified `file:lines` citation and epistemic qualifier (`DECLARED`, `OBSERVED`, `INFERRED`, `STALE`, `CONFLICT`). Missing evidence is never treated as `CONFORM`.
- **Bridge design and operations:** export signed RFC 8785 supervision manifests to **ARGOS Supervisor** and clean `argos-rag-doc/v1` Markdown dossiers to **ARGOS RAG** so operations always work from verified design facts.

---

## Key Capabilities

### 1. Specification Discovery & Enterprise Standards
Extracts embedded domain knowledge (`--with-specs`): functional domains (`FEAT-*`), use cases (`UC-*`), roles & permissions, business rules (`RG-*`), state machines, `Given/When/Then` scenarios, and technical contracts. Every artifact gets a stable ID in `spec-registry.json` and exports to **OpenAPI 3.1**, **Structurizr C4 DSL**, **FINOS CALM**, **MADR ADRs**, and **Backstage TechDocs**, with verified traceability (`spec-traceability.json`).

### 2. Living Dossiers: Auto-DAT (arc42), DAA & DEX
- **Auto-DAT (`dat.{html,docx,md}`, `dat-knowledge.json`):** arc42 dossier reconciled with Kubernetes/Kustomize/Helm/Compose and read-only Octopus Deploy metadata, interactive C4 SVG diagrams (zoom/pan + component drawer), and ADR review.
- **DAA (`daa.{html,docx,md}`):** application internals, JPA / EF Core data model compared against SQL migrations, embedded EOL support matrix, service-to-service calls, and supervision recommendations.
- **DEX (`dex.{html,docx,md}`):** operations dossier (`DEX-STD-001`) scored out of 100 with `--fail-on-blocking`. Information absent from code is surfaced as open questions, never invented.
- **Multi-repository consolidation:** generates a unified application dossier (1 DAA + 1 DAT + 1 DEX) spanning multiple repos, plus a one-page synthesis (`synthese.docx`), change digest (`quoi-de-neuf.docx`), and question sheet (`questions.docx` / `myarchitec.answers.yml`).

### 3. Architecture Audit & Go/No-Go CAT Decision
Evaluates systems across **13 axes** (inventory & EOL, Tarjan dependency cycles, polyglot Java/C#/Python/TS AST, debt hotspots, critical sequences, Kafka/RabbitMQ flows, security, VAP/DAT alignment) with **35 default requirements** extendable to **60 requirements** via **10 YAML compliance packs** (`DORA`, `HDS`, `NIS2 / Supply Chain`, `RGAA`, `FinOps / GreenIT`, `AI / MCP`, `Multi-tenant Sovereignty`, `Release & SRE`). Supports human contradictory review (`human-review.yml`, HTML, or Studio) and Jira/GitHub Issues export.

### 4. AKM v2 Graph, PR Drift Governance (`STALE`) & Argos Architect Studio
- **AKM v2 (`myarchitec-graph.json`, schema v2.1):** unifies every deliverable and checks cross-document consistency (`validate-dossier`).
- **Deterministic CI/CD PR governance (`impact-pr`, zero LLM cost):** maps changed files, symbols, and SQL tables to `STALE` `RG-*` rules, `STD-*` requirements, arc42 sections, and C4 nodes (`--fail-on-regression`, `--fail-on-stale`, `--fail-on-schema-risk`).
- **Argos Architect Studio (`myarchitec ui`, port `8096`):** local web workspace with 3-step wizard, Auto-DAT tab, open-questions desk, batch human review, multi-audit trends, portfolio view, `Ctrl+K` command palette, and AI client setup wizard.

### 5. Portfolio Mapping & ARGOS Continuity
- **Enterprise & Kafka landscape (`system-landscape`, `kafka-landscape`):** producers, consumers, `CONSUMER_GROUP` / `STREAMS_APP` nodes, Avro/Protobuf/AsyncAPI contracts, HTTP/REST calls, RabbitMQ, shared databases (`SL-SHARED-DB`), and Backstage dependencies; exported to Word, interactive HTML, Markdown, JSON, and Graphviz `.dot`; hybrid code × broker merge (`--cluster-snapshot` / `import_kafka_crosscheck`).
- **ARGOS supervision manifest (`supervision-manifest`, `publish-manifests`, `supervision-candidates`):** canonical **RFC 8785 JCS** export from `catalog-info.yaml` + `argos-supervision.yaml`, keyless Sigstore signing via reusable workflow `supervision-manifest.yml`, immutable publish, and Kafka event emission.
- **RAG corpus export (`rag-export`):** produces deduplicated Markdown with canonical `argos-rag-doc/v1` YAML frontmatter and secret-blocking QA (`SECRET_EXPOSURE_BLOCKED`) for **ARGOS RAG**.

---

## Use Cases

- **Defend an Architecture Committee (CAT / CIO) review with verified facts** — Run a read-only deterministic or AI-assisted audit (`myarchitec analyze`) to deliver an executive Word report, an offline HTML dashboard, and a traceable human review queue.
- **Keep DAT, DAA, and DEX continuously aligned on every PR** — Run `myarchitec impact-pr` in GitHub Actions or GitLab CI (no LLM calls) to catch stale rules and architecture drift before merge.
- **Map a multi-repository Kafka & microservices landscape** — Scan a portfolio directory (`myarchitec kafka-landscape` / `system-landscape`) to expose orphan topics, schema mismatches, and shared databases.
- **Bootstrap the ARGOS supervision loop** — Generate NFR candidates from code thresholds (`supervision-candidates`), publish signed RFC 8785 manifests to **ARGOS Supervisor**, and feed verified dossiers to **ARGOS RAG**.

---

## Why ARGOS

ARGOS Architect does not replace specialized security scanners, code-quality tools, or monitoring platforms (**SonarQube**, **Trivy**, **Semgrep**, **Prometheus**, **Backstage**). It **connects them inside a verified architecture graph**:

- Reuses open standards (**Backstage `catalog-info.yaml`**, **arc42**, **C4 / Structurizr**, **OpenAPI 3.1**, **FINOS CALM**, **MADR**, **SARIF**, **MCP**).
- Optionally orchestrates industry scanners (`gitleaks`, `trufflehog`, `semgrep`, `trivy`, `osv-scanner`, `syft`, `hadolint`, `ArchUnit`, `NetArchTest`) in an isolated workspace (`--allow-exec`) without touching the target repo.
- Feeds declarative contracts straight into the **ARGOS** observation, supervision, and knowledge loop.

### Scope Boundaries — What ARGOS Architect (`AS-ARC`) Does and Does Not Do

| ARGOS Architect (`AS-ARC`) **does** | ARGOS Architect (`AS-ARC`) **does not** |
|---|---|
| Analyze Git repos, monorepo subdirectories, and portfolios **read-only** (`git worktree --detach`) | Modify source code or commit changes to analyzed repositories |
| Generate DAT, DAA, DEX, specs, CAT audits, AKM v2 graphs, `kafka-landscape`, and `system-landscape` | Connect live to production Kafka brokers or Prometheus servers (handled by **Argos Explorer** & **Argos Supervisor**) |
| Export RFC 8785 supervision manifests and `argos-rag-doc/v1` RAG corpora | Execute production actions or manage live alert lifecycles (handled by **Argos Supervisor**) |
| Expose 72 unique MCP tools, 12 Resources, 12 Prompts, and 14 Agent Skills (Bearer or OIDC JWT) | Index vector stores or fine-tune local LLMs (handled by **Argos RAG**) |

---

## ARGOS Ecosystem

ARGOS Architect is one of the **six** applications in the [ARGOS suite](https://devdownin.github.io/Argos/), designed to verify that what runs in production matches what the architecture intended. Each application also works standalone.

| Application | Code | Role in the Suite | Links |
|---|---|---|---|
| **Argos Portal** | `AS-PTL` | **Entry point.** Showcases the suite, hosts shared UI & canonical contracts, and starts the Compose stack | [Site](https://devdownin.github.io/Argos/) · [Repo](https://github.com/devdownin/Argos) |
| **Argos Architect** *(this repo)* | `AS-ARC` | **Design.** Documents and audits architecture from code, detects `STALE` drift, and exports supervision manifests | [Site](https://devdownin.github.io/myarchitect/) · [Repo](https://github.com/devdownin/myarchitect) |
| **Argos Explorer** | `AS-EXP` | **Observation.** Explores Kafka with Flink SQL, traces flows, measures metrics, and serves read-only MCP | [Site](https://devdownin.github.io/Kafkaexplorer/) · [Repo](https://github.com/devdownin/Kafkaexplorer) |
| **Argos Supervisor** | `AS-SUP` | **Supervision.** Human-governed AI supervision agent, investigation engine, manifest reconciliation, and **AMIS** integration | [Site](https://devdownin.github.io/Kex-anHarness/) · [Repo](https://github.com/devdownin/Kex-anHarness) |
| **Argos RAG** | `AS-RAG` | **Knowledge.** 100% local cited document RAG, QLoRA/DPO fine-tuning, governed OpenAI gateway, and read-only MCP | [Site](https://devdownin.github.io/SpectraLLM/) · [Repo](https://github.com/devdownin/SpectraLLM) |
| **Argos Pocket** | `AS-PKT` | **Mobile SRE cockpit.** Native Android 15+ client for Argos Supervisor (REST & A2A v1.0) | [Site](https://devdownin.github.io/kex-pocket/) · [Repo](https://github.com/devdownin/kex-pocket) |

---

## Architecture Overview

### Role in the ARGOS Ecosystem

```mermaid
flowchart LR
    Repos["Git Repositories<br/>code + catalog-info.yaml<br/>+ argos-supervision.yaml"] --> ARC["Argos Architect (AS-ARC)<br/>CLI · Studio :8096 · MCP :8090"]
    ARC -- "RFC 8785 manifest + Sigstore" --> MRepo["Immutable Repo (:8095)<br/>+ Kafka argos.manifests.published"]
    ARC -- "Read-only MCP &amp; 14 Skills<br/>+ /reports/ gallery" --> SUP["Argos Supervisor (AS-SUP)<br/>Reconciliation, Investigations &amp; AMIS"]
    ARC -- "rag-export (argos-rag-doc/v1)" --> RAG["Argos RAG (AS-RAG)<br/>Local cited indexing"]
    MRepo --> SUP
    SUP -- "Approved metrics &amp; MCP" --> EXP["Argos Explorer (AS-EXP)<br/>Kafka &amp; Flink SQL Observation"]
    EXP -. "Broker snapshot / crosscheck via Supervisor" .-> ARC
    SUP -. "Signed evidence (Planned)" .-> ARC
```

### MCP Privilege Isolation

ARGOS Architect strictly isolates privileges across **3 dedicated MCP servers** unified behind `myarchitec-mcp` (filterable with `--toolsets`) plus **14 Agent Skills** (`kex://skills`):

```mermaid
flowchart LR
    User["Architect / Tech Lead / CIO"] --> Agent["AI Assistant + 14 Agent Skills<br/>(Gemini, Claude, ChatGPT, Codex, Argos Supervisor)"]
    Agent -->|"read-only"| RepoMCP["myarchitec-repo-mcp<br/>(24 tools: inventory, AST, Tarjan, Kafka, specs)"]
    Agent -->|"opt-in --allow-exec"| ToolsMCP["myarchitec-tools-mcp<br/>(4 tools: gitleaks, semgrep, trivy, ArchUnit, NetArchTest)"]
    Agent -->|"isolated output write"| ReportMCP["myarchitec-report-mcp<br/>(46 tools: compliance, QA, DAT/DAA/DEX, AKM v2, RAG)"]

    RepoMCP -.-> Target["Git Repo / Target Folder<br/>(never modified)"]
    ToolsMCP --> Work["Isolated Temporary Workspace"]
    Work -.-> Target
    ReportMCP --> Out["./audit-output/<br/>(Word, Offline HTML, JSON, OpenAPI, C4, CALM)"]
```

<details>
<summary><strong>Technical Reference: Complete MCP Server Inventory (72 unique tools, 12 Resources, 12 Prompts + 5 resource templates)</strong></summary>

| MCP Server | Permission Mode | Exposed Tools | Primary Role |
|---|---|---|---|
| **`myarchitec-repo-mcp`** | `read_only` | `server_info`, `repository_inventory`, `dependency_graph`, `architecture_map`, `scan_heuristics`, `analyze_ast`, `analyze_debt_hotspots`, `analyze_context_signals`, `analyze_vap_dat`, `discover_topology`, `extract_spec_surfaces`, `kafka_flow_graph`, `kafka_landscape`, `data_model_graph`, `commit_impact`, `propose_nfr_candidates`, `extract_nfr_specs`, `export_supervision_manifest`, `read_source_slice`, `search_code`, `get_reading_plan`, `get_story_brief`, `system_landscape`, `list_application_repositories` | Inventory & EOL, Tarjan cycles, architecture map & sequences, polyglot AST (Java/C#/Python/TS), debt hotspots, topology, spec surfaces, Kafka & enterprise landscapes, multi-repo app inventory, commit impact, NFRs & ARGOS supervision manifest |
| **`myarchitec-tools-mcp`** | `isolated_exec` (opt-in `--allow-exec`) | `server_info`, `list_available_tools`, `run_static_analysis`, `run_architecture_rules` | Binary detection and isolated execution of `gitleaks` (with Python fallback), `trufflehog`, `semgrep`, `trivy`, `osv-scanner`, `syft` (CycloneDX SBOM), `hadolint`, `ARCH-001..004`, and `ArchUnit` / `NetArchTest` |
| **`myarchitec-report-mcp`** | `state_write_output_only` | `server_info`, `bootstrap_audit`, `run_pre_audit`, `load_requirements`, `record_audit_evidence`, `get_audit_evidence`, `upsert_finding`, `set_compliance_status`, `get_audit_plan`, `record_examination`, `upsert_risk`, `upsert_remediation_action`, `set_human_review`, `get_review_queue`, `export_review_sheet`, `apply_human_review`, `apply_batch_review`, `validate_audit_results`, `generate_audit_report`, `compare_audits`, `import_sarif`, `import_kafka_crosscheck`, `export_remediation_issues`, `validate_and_render_specs`, `generate_spec_report`, `generate_daa`, `generate_dex`, `export_rag_corpus`, `build_project_dossier`, `bootstrap_spec_workspace`, `export_spec_artifacts`, `generate_dat`, `compare_dat`, `manage_dat_mapping`, `review_dat_decision`, `list_audits`, `get_audit_summary`, `get_audit_history`, `get_component_context`, `get_business_rules`, `get_documentation_impact`, `validate_dossier_consistency`, `build_architecture_graph`, `record_code_notes`, `record_application_story`, `generate_application_dossier` | Deterministic pre-audit, SARIF & Kafka crosscheck ingestion, human YAML/batch review, Jira/GitHub export, blocking QA gate, Word/HTML/Markdown generation, `argos-rag-doc/v1` RAG export, OpenAPI/Structurizr/CALM/TechDocs, Auto-DAT arc42, AKM v2 graph, PR `STALE` impact & cross-validation |
| **`myarchitec-mcp`** *(unified server)* | `--profile read-only\|full` | All tools above (`72` unique tools, filterable via `--toolsets`) + `12` Resources & `12` Prompts | Single `mcpServers` entry point (`read-only` by default, `full` with `--allow-exec`) |

</details>

---

## Screenshots & Demonstrations

All images below are authentic captures produced by running Argos Architect on real ARGOS suite repositories (`Kex-anHarness` and `Kafkaexplorer`).

**Argos Architect Studio (`myarchitec ui`, port `8096`)** — project portfolio, review queue, 10 compliance packs, and multi-audit comparator.
![Argos Architect Studio](docs/assets/studio.png)

<details>
<summary><strong>100% Offline HTML Portals — Go/No-Go CAT Audit, Auto-DAT arc42, Application Architecture (DAA) &amp; Kafka Landscape</strong></summary>

**Audit Dashboard (`audit-dashboard.html`)** — Go/No-Go CAT gate, evaluation coverage, items to review, and `human-review.yml` export.
![Argos Architect Audit Dashboard](docs/assets/audit-dashboard.png)

**Auto-DAT arc42 (`dat.html`)** — living architecture dossier with epistemic qualifiers (`DECLARED`, `OBSERVED`, `INFERRED`, `STALE`, `CONFLICT`) and AKM v2 fingerprint.
![Argos Architect Auto-DAT arc42](docs/assets/dat-c4.png)

**Application Architecture (`daa.html`)** — domains, HTTP entrypoints, verified `file:line` citations, and supervision recommendations.
![Argos Architect Application Architecture DAA](docs/assets/daa.png)

**Kafka Landscape (`kafka-landscape.html`)** — multi-repository topology of applications, topics, consumer groups, and findings.
![Argos Architect Kafka Landscape](docs/assets/kafka-landscape.png)

</details>

---

## Quick Start

### Local Install (Python 3.11+)

```bash
# Linux / macOS
python3 -m venv .venv
.venv/bin/pip install -e ".[dev,polyglot]"   # polyglot adds Python & TypeScript Tree-sitter

# Windows PowerShell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,polyglot]"
```

### Official Container Image (GHCR / Docker Hub)

```bash
docker pull ghcr.io/devdownin/myarchitect:latest
# Docker Hub mirror: docker pull compagnonsdudev/myarchitect:latest
```

### Run Immediately

```bash
# 1. Analyze a repository or portfolio and open Argos Architect Studio (port 8096)
myarchitec analyze /path/to/order-service --open
myarchitec ui --open

# 2. Configure AI assistants (Claude, Gemini, ChatGPT, Codex CLI, Antigravity, Argos Supervisor)
myarchitec setup --client all --write-instructions --target-dir .

# 3. Run an air-gapped pre-audit container (network_mode: none)
AUDIT_TARGET=/path/to/order-service docker compose -f docker-compose.audit.yml up
```

---

## Configuration & Integration

- **MCP HTTP/SSE Authentication:** static Bearer token (`MYARCHITEC_MCP_AUTH_TOKEN`) **or** exclusive **OIDC JWT** mode (`--auth-mode oidc`, `RS256`/`ES256`/`PS256` via JWKS discovery, `iss`/`aud`/`scope` validation, static fallback rejected).
- **ARGOS Supervisor & RAG Stacks:** [`docker-compose.kex-anharness.yml`](docker-compose.kex-anharness.yml), [`compose/kex-myarchitec.yml`](compose/kex-myarchitec.yml) (with `/reports/` relay for A2UI cards), [`compose/spectrallm-overlay.yml`](compose/spectrallm-overlay.yml), and opt-in isolated sidecar [`compose/repowise-sidecar.yml`](compose/repowise-sidecar.yml) (`AGPL-3.0-or-later`, fail-closed without `REPOWISE_ACCEPT_AGPL_LICENSE=true`).
- **Reusable GitHub Actions Workflows:** `supervision-manifest.yml`, `architecture-pr-impact.yml`, and `architecture-pre-audit.yml`.

---

## Technology Stack

| Layer | Technologies |
|---|---|
| **Core & CLI** | Python `>= 3.11` (30 CLI subcommands), Pydantic `>= 2.9`, 10 CI-verified JSON Schemas |
| **Static Analysis** | Tree-sitter (Java, C#, optional `[polyglot]` Python & TypeScript), Tarjan cycle detector, offline EOL catalog |
| **MCP & Security** | `mcp >= 2.4` (`stdio`, `streamable-http`, `sse`), PyJWT OIDC/JWKS, secret redaction & blocking QA, isolated `git worktree --detach` |
| **Deliverables** | `python-docx`, optional LibreOffice PDF, offline HTML/SVG portals, OpenAPI 3.1, Structurizr C4, FINOS CALM, Backstage TechDocs |
| **Optional Scanners (Docker)** | `gitleaks 8.24.2`, `trufflehog 3.88.14`, `semgrep`, `trivy 0.77.0`, `osv-scanner 2.0.0`, `syft 1.20.0`, `hadolint 2.12.0`, `ArchUnit`, `NetArchTest` |

---

## Roadmap

| Status | Capability |
|---|---|
| **Implemented** | Multi-language static analysis (Java/Spring/JAX-RS, .NET/ASP.NET Core, Python, TypeScript), Auto-DAT arc42, DAA, DEX (`DEX-STD-001`), CAT audits (10 packs / 60 requirements), AKM v2 (`v2.1`), deterministic `impact-pr` `STALE` governance, OpenAPI 3.1 / Structurizr / FINOS CALM / MADR / TechDocs |
| **Implemented** | 72 unique MCP tools, 12 Resources, 12 Prompts, 14 Agent Skills, OIDC JWT auth, Argos Architect Studio (`:8096`), consolidated multi-repo DAA/DAT/DEX dossiers, `system-landscape` & `kafka-landscape`, `supervision-manifest` (RFC 8785) + Sigstore, `supervision-candidates`, `rag-export` (`argos-rag-doc/v1`), optional LLM code reading/storytelling/audit examination |
| **In Progress** | Finalizing `0.9.0` release on `main` (Argos Architect rebranding, Studio port `8096`, colorblind-safe charts, consolidated multi-repo dossiers, `rag-export`, Antigravity client setup) |
| **Under Consideration** | Non-ORM SQL parsers (Dapper, JDBC, MyBatis, NHibernate); optional semantic AST adapters (`--allow-exec` Roslyn / JavaParser); full Helm/Kustomize rendering & dynamic JAX-RS prefix resolution |

---

## Documentation

| Guide | Topic |
|---|---|
| [`docs/parcours-utilisation.md`](docs/parcours-utilisation.md) | Getting started, 6-step workflow, CLI & profiles (FR) |
| [`docs/specification-discovery.md`](docs/specification-discovery.md) | Specification discovery & SI exports (OpenAPI, C4, CALM, TechDocs) |
| [`docs/dat-engine.md`](docs/dat-engine.md) | Auto-DAT Engine (arc42), interactive C4 & AKM v2 graph |
| [`docs/architecture-applicative.md`](docs/architecture-applicative.md) | DAA, JPA/EF Core vs SQL migrations, EOL & supervision recommendations |
| [`docs/dossier-exploitation.md`](docs/dossier-exploitation.md) | Operations dossier (`DEX-STD-001`) & compliance score |
| [`docs/audit.md`](docs/audit.md) | Architecture audit process, 13 axes & 10 compliance packs |
| [`docs/lecture-du-code.md`](docs/lecture-du-code.md) · [`docs/instruction-audit.md`](docs/instruction-audit.md) | Optional LLM code reading, storytelling & contradictory audit examination |
| [`docs/supervision-manifest.md`](docs/supervision-manifest.md) | ARGOS supervision manifest (RFC 8785, Sigstore, publication) |
| [`docs/coherence-multi-depots.md`](docs/coherence-multi-depots.md) | Multi-repository coherence & consolidated dossiers |
| [`docs/mcp-contracts.md`](docs/mcp-contracts.md) | MCP contracts (72 tools, 12 Resources, 12 Prompts) |
| [`docs/integration-clients.md`](docs/integration-clients.md) · [`docs/ci-templates/README.md`](docs/ci-templates/README.md) | AI client setup, Docker, Argos Supervisor & CI/CD templates |
| [`docs/reglages-et-reponses.md`](docs/reglages-et-reponses.md) | Configuration, human answers (`myarchitec.answers.yml`) & synthesis |
| [`CHANGELOG.md`](CHANGELOG.md) | Version history |

---

## Contributing

```bash
ruff check src tests
python -m myarchitec.common.export_schemas --check
pytest -n auto
```

---

## License & Project Status

- **Status:** Active open-source development (latest release tag `v0.8.1`; `0.9.0` in progress on `main`).
- **License:** **GNU Affero General Public License v3.0** (`AGPL-3.0-only`) — see [`LICENSE`](LICENSE). Releases `<= 0.8.0` remain under Apache-2.0. The bundled [Inter](https://rsms.me/inter/) font is licensed under [SIL OFL 1.1](src/myarchitec/common/fonts/OFL.txt).
