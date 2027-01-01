<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="site/brand/architect-dark.svg">
  <img src="site/brand/architect.svg" alt="Argos Architect" width="96">
</picture>

# Argos Architect

### Understand Your System Architecture

**Point it at a repository. Get the architecture dossier, with the line of code behind every fact.**

[![CI](https://github.com/devdownin/myarchitect/actions/workflows/ci.yml/badge.svg)](https://github.com/devdownin/myarchitect/actions/workflows/ci.yml)
[![Pages](https://github.com/devdownin/myarchitect/actions/workflows/static.yml/badge.svg)](https://devdownin.github.io/myarchitect/)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![GHCR](https://img.shields.io/badge/ghcr.io-myarchitect-00B4D8?logo=github&logoColor=white)](https://github.com/devdownin/myarchitect/pkgs/container/myarchitect)
[![MCP](https://img.shields.io/badge/MCP-75_Tools_·_14_Skills-071B3A)](docs/mcp-contracts.md)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-00B4D8.svg)](LICENSE)

[Website](https://devdownin.github.io/myarchitect/) · [What you get](#what-you-get) · [Quick start](#quick-start) · [Keep it true](#keep-it-true) · [With an AI assistant](#with-an-ai-assistant) · [Under the hood](#under-the-hood) · [Documentation](#documentation) · [Français](README.fr.md)

</div>

---

The architecture document was right the day it was written. Since then, three services were added, a database is shared by two teams, and the committee meets on Thursday.

Argos Architect reads the code and writes the dossier: how the application is built, where it runs, how to operate it, and whether it meets your requirements. It never modifies the repository. What the code does not say becomes a question for a named person, not a guess.

![Argos Architect Studio: projects, items to review and audit comparison](docs/assets/studio.png)

## What you get

One command, `myarchitec analyze`, writes the whole set. The documents are in French.

| The question | The document | Formats |
|---|---|---|
| How is the application built? | **Application architecture** (DAA): components, data model, interfaces, flows | Word, HTML, Markdown, JSON |
| Where and how does it run? | **Technical architecture** (DAT): arc42 chapters, C4 diagrams, deployment, decisions | Word, HTML, Markdown, JSON |
| How do we keep it running? | **Operations dossier** (DEX): monitoring, procedures, recovery, blocking gaps | Word, HTML, Markdown, JSON |
| Does it meet our requirements? | **Audit**: verdict for the committee, findings, risks, remediation plan | Word, HTML, Markdown, JSON |
| What should management know? | **One-page summary**, and what changed since the last run | Word, Markdown |
| What is still unknown? | **Open questions**, each with the person to ask | Word, Markdown, YAML |

Add `--with-specs` for the functional side: use cases, business rules, permissions and scenarios. Specifications also export to OpenAPI 3.1, Structurizr, FINOS CALM and Backstage TechDocs.

Add `--ai` to hand the rest to an AI agent: it reads the code, challenges every risk, investigates requirements, writes the story, proposes architecture options and fixes as patches, then tests the DAA and DAT with questions. Every opinion cites the code and stays a proposal; the default budget is $5. [How it works](docs/mission-ia.md)

<details>
<summary><strong>See the documents, generated from real repositories</strong></summary>

**Audit** — the verdict, how much could be evaluated, and what to review first. Here the tool declines to give a verdict because too little is verified.
![Architecture audit dashboard](docs/assets/audit-dashboard.png)

**Technical architecture** — each fact is marked as declared, observed, inferred or in conflict.
![Technical architecture dossier in arc42 form](docs/assets/dat-c4.png)

**Application architecture** — domains and entry points, with their source lines.
![Application architecture dossier](docs/assets/daa.png)

**Kafka landscape** — applications, topics and consumer groups across repositories.
![Kafka landscape across repositories](docs/assets/kafka-landscape.png)

</details>

## Why you can defend it in a review

- **Every fact cites its file and lines**, and the citation is checked against the code.
- **Facts and deductions are kept apart**: `DECLARED`, `OBSERVED`, `INFERRED`, `STALE`, `CONFLICT`.
- **Missing evidence is never a pass.** The requirement stays "not verifiable" until a person settles it.
- **People have the last word.** Reviewers confirm, qualify or dismiss each finding, and their answers survive the next run.
- **It works without any AI model**, offline if you wish. A model can enrich the text; it is not needed for the facts.

The audit starts from 35 requirements and grows to 60 with ten optional packs, including DORA, HDS, NIS2, RGAA and FinOps.

## Quick start

With Docker, without network access and with your repository mounted read-only:

```bash
mkdir -p audit-output
docker run --rm --network none \
  -v /path/to/your-repo:/workspace:ro \
  -v "$PWD/audit-output":/audit-output \
  ghcr.io/devdownin/myarchitect:latest analyze /workspace --out /audit-output
```

Or with Python 3.11+, from a clone of this repository:

```bash
python3 -m venv .venv && . .venv/bin/activate     # Windows: py -m venv .venv ; .venv\Scripts\activate
pip install -e ".[polyglot]"                      # polyglot adds Python and TypeScript analysis
myarchitec analyze /path/to/your-repo --open
myarchitec ui --open                              # the Studio, on http://127.0.0.1:8096
```

Start with the one-page summary, then the open questions. On Linux, the output folder must be writable by the container's user; [`docs/DOCKERHUB.md`](docs/DOCKERHUB.md) covers it.

## Keep it true

A dossier is only useful while it matches the code. In your pipeline, `myarchitec impact-pr` compares a pull request with the last dossier and lists what it makes stale: business rules, requirements, chapters, diagrams. No model is called, and you choose whether it blocks the merge.

```bash
myarchitec impact-pr . --baseline ./audit-output/my-project --base origin/main --fail-on-stale
```

Optionally, `myarchitec review-pr` has a model read the changed code: every remark quotes a changed line and is challenged before it is published. It never blocks a merge.

Ready-made GitHub Actions and GitLab CI templates are in [`docs/ci-templates/README.md`](docs/ci-templates/README.md).

## Beyond one repository

- **An application split over several repositories** gets one consolidated dossier, with version gaps and shared databases pointed out.
- **A whole portfolio** gets a map: who calls whom, which topics have no consumer, which databases are shared.
- **A platform with Kafka** gets its topology read from the code: producers, topics, consumer groups and message contracts. It can be compared with what a real cluster reports.

```bash
myarchitec system-landscape /path/to/repositories
myarchitec kafka-landscape /path/to/repositories
```

## With an AI assistant

Connect Claude, Gemini, ChatGPT, Codex or Antigravity through MCP, and ask in plain words: *"Audit this repository read-only and write the full dossier."*

```bash
myarchitec setup --client all --write-instructions --target-dir .
```

The assistant works through three servers with separate rights, joined behind one entry point. Reading is the default; running external scanners has to be allowed. In all: 79 tools, 12 Resources, 12 Prompts and 14 skills.

```mermaid
flowchart LR
    Agent["AI assistant<br/>+ 15 skills"] -->|"reads"| Repo["repo-mcp"]
    Agent -->|"runs, if allowed"| Tools["tools-mcp"]
    Agent -->|"writes reports"| Report["report-mcp"]
    Repo -.-> Target["Your repository<br/>(never modified)"]
    Tools --> Work["Isolated copy"]
    Report --> Out["Output folder"]
```

<details>
<summary><strong>Reference: every MCP tool, server by server</strong></summary>

| MCP Server | Permission Mode | Exposed Tools | Primary Role |
|---|---|---|---|
| **`myarchitec-repo-mcp`** | `read_only` | `server_info`, `repository_inventory`, `dependency_graph`, `architecture_map`, `scan_heuristics`, `analyze_ast`, `analyze_debt_hotspots`, `analyze_context_signals`, `analyze_vap_dat`, `discover_topology`, `extract_spec_surfaces`, `kafka_flow_graph`, `kafka_landscape`, `data_model_graph`, `commit_impact`, `propose_nfr_candidates`, `extract_nfr_specs`, `export_supervision_manifest`, `read_source_slice`, `search_code`, `find_callers`, `get_reading_plan`, `get_story_brief`, `system_landscape`, `list_application_repositories`, `align_polyglot_concepts`, `get_ontology_arbitration_brief` | Inventory & EOL, Tarjan cycles, architecture map & sequences, polyglot AST (Java/C#/Python/TS), debt hotspots, topology, spec surfaces, Kafka & enterprise landscapes, multi-repo app inventory, commit impact, NFRs & ARGOS supervision manifest |
| **`myarchitec-tools-mcp`** | `isolated_exec` (opt-in `--allow-exec`) | `server_info`, `list_available_tools`, `run_static_analysis`, `run_architecture_rules` | Binary detection and isolated execution of `gitleaks` (with Python fallback), `trufflehog`, `semgrep`, `trivy`, `osv-scanner`, `syft` (CycloneDX SBOM), `hadolint`, `ARCH-001..004`, and `ArchUnit` / `NetArchTest` |
| **`myarchitec-report-mcp`** | `state_write_output_only` | `server_info`, `bootstrap_audit`, `run_pre_audit`, `load_requirements`, `record_audit_evidence`, `get_audit_evidence`, `upsert_finding`, `set_compliance_status`, `get_audit_plan`, `record_examination`, `start_mission`, `next_mission_step`, `submit_mission_step`, `upsert_risk`, `upsert_remediation_action`, `set_human_review`, `get_review_queue`, `export_review_sheet`, `apply_human_review`, `apply_batch_review`, `validate_audit_results`, `generate_audit_report`, `compare_audits`, `import_sarif`, `import_kafka_crosscheck`, `export_remediation_issues`, `validate_and_render_specs`, `generate_spec_report`, `generate_daa`, `generate_dex`, `export_rag_corpus`, `build_project_dossier`, `bootstrap_spec_workspace`, `export_spec_artifacts`, `generate_dat`, `compare_dat`, `manage_dat_mapping`, `review_dat_decision`, `get_architecture_choices`, `decide_architecture_choice`, `list_audits`, `get_audit_summary`, `get_audit_history`, `get_component_context`, `get_business_rules`, `get_documentation_impact`, `validate_dossier_consistency`, `build_architecture_graph`, `record_code_notes`, `record_application_story`, `generate_application_dossier`, `diff_architecture_runs`, `record_ontology_arbitrations` | Deterministic pre-audit, SARIF & Kafka crosscheck ingestion, human YAML/batch review, Jira/GitHub export, blocking QA gate, Word/HTML/Markdown generation, `argos-rag-doc/v1` RAG export, OpenAPI/Structurizr/CALM/TechDocs, Auto-DAT arc42, AKM v2 graph, PR `STALE` impact & cross-validation |
| **`myarchitec-mcp`** *(unified server)* | `--profile read-only\|full` | All tools above (`82` unique tools, filterable via `--toolsets`) + `12` Resources & `12` Prompts | Single `mcpServers` entry point (`read-only` by default, `full` with `--allow-exec`) |

</details>

## Under the hood

```mermaid
flowchart LR
    Src["Git repository,<br/>folder or portfolio"] --> An["Static analysis<br/>code, config, deployment"]
    An --> G["Knowledge graph<br/>facts and evidence"]
    H["Human answers<br/>and reviews"] --> G
    LLM["AI model<br/>(optional)"] -.-> G
    G --> Doc["DAA · DAT · DEX<br/>audit · summary"]
    G --> Std["OpenAPI · C4<br/>CALM · TechDocs"]
    G --> CI["Pull request<br/>impact"]
```

| Layer | Technologies |
|---|---|
| **Analysed code** | Java (Spring Boot, JAX-RS), .NET, Python, TypeScript |
| **Core** | Python 3.11+, Tree-sitter, Pydantic |
| **Deliverables** | `python-docx`, self-contained HTML, JSON Schemas |
| **MCP** | `stdio`, `streamable-http` or `sse`, with a static token or OIDC |
| **Optional scanners** | `gitleaks`, `trufflehog`, `semgrep`, `trivy`, `osv-scanner`, `syft`, `hadolint`, ArchUnit, NetArchTest |

**What it leaves to others.** Argos Architect does not replace your security scanners or your code-quality tools: it runs or imports their results and places them in the architecture. It does not connect to production brokers or monitoring servers either.

An optional sidecar, [`compose/repowise-sidecar.yml`](compose/repowise-sidecar.yml), adds deeper execution flows. It is under `AGPL-3.0-or-later` and refuses to start until you accept that license.

## Roadmap

| Status | Capability |
|---|---|
| **Implemented** | Everything described above. The latest release is `v0.10.0` |
| **Under Consideration** | SQL written outside an ORM (Dapper, JDBC, MyBatis), deeper Java and C# analysis through optional compilers, full Kustomize rendering |

## Documentation

The guides are in French.

| I want to… | Read |
|---|---|
| Start, step by step | [`docs/parcours-utilisation.md`](docs/parcours-utilisation.md) |
| Understand each document | [`docs/architecture-applicative.md`](docs/architecture-applicative.md) · [`docs/dat-engine.md`](docs/dat-engine.md) · [`docs/dossier-exploitation.md`](docs/dossier-exploitation.md) |
| Run an audit and review it | [`docs/audit.md`](docs/audit.md) · [`docs/instruction-audit.md`](docs/instruction-audit.md) |
| Let an AI agent run the audit | [`docs/mission-ia.md`](docs/mission-ia.md) |
| Recover specifications from code | [`docs/specification-discovery.md`](docs/specification-discovery.md) |
| Work across repositories | [`docs/coherence-multi-depots.md`](docs/coherence-multi-depots.md) |
| Answer questions and tune the output | [`docs/reglages-et-reponses.md`](docs/reglages-et-reponses.md) |
| Let a model read the code | [`docs/lecture-du-code.md`](docs/lecture-du-code.md) |
| Connect an assistant or a server | [`docs/integration-clients.md`](docs/integration-clients.md) · [`docs/mcp-contracts.md`](docs/mcp-contracts.md) |
| Turn a design into monitoring | [`docs/supervision-manifest.md`](docs/supervision-manifest.md) |

## Contributing

```bash
pip install -e ".[dev,polyglot]"
ruff check src tests
python -m myarchitec.common.export_schemas --check
pytest -n auto
```

## License and status

Actively developed: see [`CHANGELOG.md`](CHANGELOG.md). [GNU Affero General Public License v3.0](LICENSE); releases up to 0.8.0 remain under Apache-2.0. The bundled [Inter](https://rsms.me/inter/) font is under the [SIL OFL 1.1](src/myarchitec/common/fonts/OFL.txt). Argos Architect was formerly named MyArchitec: the repository, the `myarchitec` command and the images keep that name.

---

Argos Architect works on its own. It is also the design side of the [ARGOS suite](https://github.com/devdownin/Argos): the supervision contract a team declares next to its code can be exported from here and become monitoring.
