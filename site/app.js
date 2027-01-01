(() => {
  "use strict";

  const MCP_TOOLS = [
    // repo_mcp (23 tools, including server_info)
    { name: "server_info", server: "repo", toolsets: ["core", "audit", "specs", "dat", "kafka", "argos", "exec"], desc: "Métadonnées, version, profil d'autorisation et capacités du serveur MCP." },
    { name: "repository_inventory", server: "repo", toolsets: ["audit"], desc: "Inventaire technique, modules, langages, CI/K8s, hotspots Git et évaluation EOL (supporte summary_only)." },
    { name: "dependency_graph", server: "repo", toolsets: ["audit"], desc: "Graphe de dépendances Java/.NET, détection de cycles (Tarjan) et métriques de centralité." },
    { name: "architecture_map", server: "repo", toolsets: ["audit"], desc: "Cartographie C4, séquences critiques et flux Kafka en Mermaid/PNG haute résolution." },
    { name: "scan_heuristics", server: "repo", toolsets: ["audit"], desc: "Indices statiques géolocalisés par stack issus de heuristiques-detection.md (supporte summary_only)." },
    { name: "analyze_ast", server: "repo", toolsets: ["audit"], desc: "Analyse AST polyglotte (Java, C#, Python & TypeScript) : complexité cyclomatique, God Classes, catch vides, @Transactional, AST-PY-001..005 et AST-TS-001..005." },
    { name: "analyze_debt_hotspots", server: "repo", toolsets: ["audit"], desc: "Classement des fichiers à risque (taille × churn Git × AST × couplage × couverture JaCoCo/Cobertura)." },
    { name: "analyze_context_signals", server: "repo", toolsets: ["audit"], desc: "Signaux transverses (ADR, OpenAPI/AsyncAPI, Flyway/Liquibase/EF Core, RGPD, Shared DB, VAP/DAT)." },
    { name: "analyze_vap_dat", server: "repo", toolsets: ["audit"], desc: "Extraction des tableaux/cases à cocher VAP & DAT (.docx/.md) et croisement déclaratif ↔ code." },
    { name: "discover_topology", server: "repo", toolsets: ["specs"], desc: "Détection de topologie sur 5 modes (distant, local, dossier, monorepo, multi-microservices)." },
    { name: "extract_spec_surfaces", server: "repo", toolsets: ["specs"], desc: "Extraction déterministe des surfaces fonctionnelles/techniques (API, modèles, événements, jobs, sécurité)." },
    { name: "kafka_flow_graph", server: "repo", toolsets: ["kafka"], desc: "Graphe producteurs → topics → consommateurs, groupes et accès BDD par service." },
    { name: "kafka_landscape", server: "repo", toolsets: ["kafka"], desc: "Vue transverse Kafka multi-dépôts, groupes partagés et constats KL-* (supporte summary_only)." },
    { name: "data_model_graph", server: "repo", toolsets: ["specs"], desc: "Modèle de données JPA / EF Core lu dans le code, erDiagram Mermaid et écarts avec les scripts SQL et ModelSnapshot." },
    { name: "commit_impact", server: "repo", toolsets: ["argos"], desc: "Analyse d'impact d'un commit par composant via graphe d'appels polyglotte Java/C#/Python/TS." },
    { name: "propose_nfr_candidates", server: "repo", toolsets: ["argos"], desc: "Proposition d'ENF candidates à partir des seuils chiffrés de configuration." },
    { name: "extract_nfr_specs", server: "repo", toolsets: ["argos"], desc: "Lecture et validation des ENF déclarées dans argos-supervision.yaml." },
    { name: "export_supervision_manifest", server: "repo", toolsets: ["argos"], desc: "Export du manifeste de supervision Argos avec empreinte JCS vérifiable." },
    { name: "read_source_slice", server: "repo", toolsets: ["core", "audit", "specs", "dat", "kafka", "argos"], desc: "Lecture bornée (≤ 600 lignes) en lecture seule avec blocage path traversal et masquage des secrets." },
    { name: "find_callers", server: "repo", toolsets: ["core", "audit", "specs", "dat", "kafka", "argos"], desc: "Qui appelle une méthode ou une classe, interfaces comprises, et ce qu'elle appelle (Java, C#, Python, TypeScript)." },
    { name: "search_code", server: "repo", toolsets: ["core", "audit", "specs", "dat", "kafka", "argos"], desc: "Recherche de textes exacts dans le code, paginée, secrets masqués." },
    { name: "get_reading_plan", server: "repo", toolsets: ["audit", "specs", "dat"], desc: "Passages que l'agent doit lire pour comprendre l'application, avec leurs lignes et l'avancement." },
    { name: "get_story_brief", server: "repo", toolsets: ["audit", "specs", "dat"], desc: "Matière du récit : parties de l'application, échanges, lectures enregistrées, chapitres à écrire et règles d'écriture." },
    { name: "system_landscape", server: "repo", toolsets: ["audit", "kafka"], desc: "Cartographie multi-dépôts généralisée (Kafka, HTTP/REST, BDD partagées SL-SHARED-DB et Backstage catalog-info.yaml)." },
    { name: "align_polyglot_concepts", server: "repo", toolsets: ["audit", "specs", "kafka"], desc: "Alignement polyglotte déterministe des concepts métier Java/C#/Python (forme de données, radicaux, canaux Kafka/BDD), détection SL-CONCEPT-DRIFT et bande de revue humaine/LLM." },
    { name: "get_ontology_arbitration_brief", server: "repo", toolsets: ["audit", "specs", "kafka"], desc: "Prépare un brief ciblé (lecture seule) pour arbitrer les paires ambiguës d'un system-landscape.json avec extraits sources masqués." },
    { name: "diff_architecture_runs", server: "report", toolsets: ["audit", "dat", "specs"], desc: "Compare deux dossiers d'analyse (audit, graphe AKM v2, DAA, paysage système & ontologie) avec schéma Mermaid en diff visuel." },
    { name: "record_ontology_arbitrations", server: "report", toolsets: ["audit", "specs", "kafka"], desc: "Enregistre les propositions d'arbitrage IA (statut proposed) sur les paires ambiguës d'ontologie pour validation humaine dans le Studio." },
    { name: "list_application_repositories", server: "repo", toolsets: ["core", "audit", "specs", "dat"], desc: "Liste les applications et leurs dépôts/services constitutifs (manifeste myarchitec.applications.yml, --source, métadonnées ou échanges)." },

    // tools_mcp (3 unique tools beyond server_info)
    { name: "list_available_tools", server: "tools", toolsets: ["exec"], desc: "Détection des binaires externes (gitleaks, semgrep, trivy, syft, osv-scanner, hadolint, soffice…)." },
    { name: "run_static_analysis", server: "tools", toolsets: ["exec"], desc: "Exécution isolée (opt-in --allow-exec) de gitleaks, trufflehog, semgrep, trivy, osv-scanner, syft, hadolint." },
    { name: "run_architecture_rules", server: "tools", toolsets: ["exec"], desc: "Règles statiques ARCH-001..004 et exécution isolée ArchUnit / NetArchTest." },

    // report_mcp (44 unique tools beyond server_info)
    { name: "bootstrap_audit", server: "report", toolsets: ["audit"], desc: "Pré-collecte complète Phases 1–3, heuristiques, VAP/DAT et initialisation de audit-results.json." },
    { name: "run_pre_audit", server: "report", toolsets: ["audit"], desc: "Point d'entrée 1-appel : bootstrap_audit + fiche de revue + rapports Word/HTML/MD (+ DAT optionnel)." },
    { name: "load_requirements", server: "report", toolsets: ["audit"], desc: "Chargement du référentiel modulaire (35 exigences défaut, jusqu'à 60 via 10 packs YAML dont DORA & HDS)." },
    { name: "record_audit_evidence", server: "report", toolsets: ["audit"], desc: "Archivage d'une preuve vérifiée et masquée dans evidence-index.json." },
    { name: "get_audit_evidence", server: "report", toolsets: ["audit"], desc: "Consultation filtrée et paginée (req_id, rule_id, cursor/limit) des preuves archivées d'un audit." },
    { name: "upsert_finding", server: "report", toolsets: ["audit"], desc: "Création/mise à jour d'un constat avec vérification verbatim et recalcul du score." },
    { name: "set_compliance_status", server: "report", toolsets: ["audit"], desc: "Mise à jour de la matrice de conformité selon les invariants v1.2." },
    { name: "upsert_risk", server: "report", toolsets: ["audit"], desc: "Ajout/édition d'un risque architectural (auto-numérotation R-NNN)." },
    { name: "upsert_remediation_action", server: "report", toolsets: ["audit"], desc: "Ajout/édition d'une action P0–P3 (auto-numérotation ACT-NNN, effort j.h, quick wins)." },
    { name: "set_human_review", server: "report", toolsets: ["audit"], desc: "Arbitrage humain (validated / contested / waived) avec recalcul du plafond critique." },
    { name: "export_review_sheet", server: "report", toolsets: ["audit"], desc: "Export de la fiche YAML human-review.yml pour validation hors LLM." },
    { name: "apply_human_review", server: "report", toolsets: ["audit"], desc: "Import des décisions YAML, recalcul de maturité et régénération des livrables." },
    { name: "validate_audit_results", server: "report", toolsets: ["audit"], desc: "Contrôle QA bloquant Phase 8 : schéma, preuves réelles, invariants, zéro secret en clair." },
    { name: "generate_audit_report", server: "report", toolsets: ["audit"], desc: "Génération Word (.docx 13 sections ou executive), audit-dashboard.html offline et Markdown." },
    { name: "compare_audits", server: "report", toolsets: ["audit"], desc: "Comparaison historique entre deux audits (constats résolus, nouveaux, persistants)." },
    { name: "import_sarif", server: "report", toolsets: ["audit"], desc: "Ingestion SARIF 2.1.0 (CodeQL, Roslyn, Semgrep, Trivy, Checkov) avec masquage des secrets." },
    { name: "import_kafka_crosscheck", server: "report", toolsets: ["kafka"], desc: "Import du croisement Kafka code × cluster (Argos Supervisor) en preuves et constats candidats." },
    { name: "validate_and_render_specs", server: "report", toolsets: ["specs"], desc: "Validation QA des specs 01/02/03, traçabilité fichier:lignes et rendu Word/figures." },
    { name: "generate_spec_report", server: "report", toolsets: ["specs"], desc: "Génération du dossier Word de spécifications, figures PNG et specs-dashboard.html." },
    { name: "build_project_dossier", server: "report", toolsets: ["audit", "specs"], desc: "Consolidation unifiée Audit + Spécifications (.docx, HTML à onglets, dossier-index.md)." },
    { name: "bootstrap_spec_workspace", server: "report", toolsets: ["specs"], desc: "Pré-remplissage déterministe de work/spec-data.draft.json avec preuves réelles." },
    { name: "export_spec_artifacts", server: "report", toolsets: ["specs"], desc: "Export OpenAPI 3.1.0, Structurizr DSL C4, FINOS CALM (calm.json), ADR MADR et Backstage TechDocs (mkdocs.yml)." },
    { name: "generate_daa", server: "report", toolsets: ["specs"], desc: "Dossier d'architecture applicative : domaines, composants, modèle de données, interfaces, flux et questions ouvertes." },
    { name: "generate_dex", server: "report", toolsets: ["dat"], desc: "Dossier d'exploitation : inventaire, supervision, procédures OPS-*, continuité, note de conformité et points bloquants (HTML, Word, Markdown, JSON)." },
    { name: "export_rag_corpus", server: "report", toolsets: ["argos"], desc: "Exporte un corpus Markdown propre avec frontmatter canonique argos-rag-doc/v1 pour Argos RAG (filtrage secrets, identité stricte, nettoyage des obsolètes)." },
    { name: "generate_dat", server: "report", toolsets: ["dat"], desc: "Génération du DAT arc42 qualifié (dat-knowledge.json, dat.md, dat.docx, dat.html avec C4 SVG/Mermaid)." },
    { name: "compare_dat", server: "report", toolsets: ["dat"], desc: "Comparaison dans le temps de deux instantanés dat-knowledge.json." },
    { name: "manage_dat_mapping", server: "report", toolsets: ["dat"], desc: "Gestion gouvernée du registre de mappings Git ↔ fournisseur de déploiement (Octopus)." },
    { name: "get_review_queue", server: "report", toolsets: ["audit"], desc: "File d'instruction priorisée (bloquantes CAT, non vérifiables, indices F-AUTO-*)." },
    { name: "export_remediation_issues", server: "report", toolsets: ["audit"], desc: "Export du plan de remédiation P0–P3 vers Jira CSV, CSV générique ou GitHub Issues Markdown." },
    { name: "get_architecture_choices", server: "report", toolsets: ["audit", "dat"], desc: "Choix d'architecture à trancher : options, coûts, conseil, correctifs proposés." },
    { name: "decide_architecture_choice", server: "report", toolsets: ["audit", "dat"], desc: "Enregistre la décision d'une personne sur un choix ou un correctif." },
    { name: "review_dat_decision", server: "report", toolsets: ["dat"], desc: "Validation/rejet d'ADR proposée ou acquittement de divergence + régénération dat.md/dat.html." },
    { name: "list_audits", server: "report", toolsets: ["audit"], desc: "Liste paginée (cursor/limit) des audits et dossiers disponibles dans un répertoire de livrables." },
    { name: "get_audit_summary", server: "report", toolsets: ["audit"], desc: "Synthèse compacte et versionnée d'un audit-results.json (score, verdict CAT, top risques, limites)." },
    { name: "get_component_context", server: "report", toolsets: ["audit", "specs"], desc: "Exploration d'un composant du graphe AKM v2 (exigences STD-*, règles RG-*, ADR, sources, STALE)." },
    { name: "get_business_rules", server: "report", toolsets: ["specs"], desc: "Interrogation paginée des règles métier RG-* depuis spec-registry.json avec provenance et limites." },
    { name: "get_documentation_impact", server: "report", toolsets: ["audit"], desc: "Calcul déterministe des éléments documentaires devenus STALE (RG-*, STD-*, ADR, arc42) sur une PR." },
    { name: "validate_dossier_consistency", server: "report", toolsets: ["audit", "specs", "dat"], desc: "Exécution des 6 contrôles de validation croisée inter-livrables (API, C4, preuves, Word/HTML/JSON, diff, faits entre audit, DAA, DAT et DEX)." },
    { name: "build_architecture_graph", server: "report", toolsets: ["audit", "specs", "dat"], desc: "Construction ou migration non destructive d'un dossier vers le graphe canonique AKM v2 (myarchitec-graph.json)." },
    { name: "get_audit_history", server: "report", toolsets: ["audit"], desc: "Historique et tendances multi-audits paginés (maturité, deltas P0/P1, taux non vérifiable, STALE)." },
    { name: "apply_batch_review", server: "report", toolsets: ["audit", "specs"], desc: "Application par lot (jusqu'à 200 items) de décisions de revue humaine sur constats, exigences et règles métier." },
    { name: "record_code_notes", server: "report", toolsets: ["audit", "specs", "dat"], desc: "Enregistrement des lectures du code par l'agent, citations vérifiées, reprises dans tous les documents." },
    { name: "get_audit_plan", server: "report", toolsets: ["audit"], desc: "Plan d'instruction : constats à relire avec leur code et ce qui les contredirait, exigences sans preuve avec leurs critères." },
    { name: "record_examination", server: "report", toolsets: ["audit"], desc: "Relecture d'un constat par l'agent, citations et recherches contrôlées, sans effet sur le score ni les verdicts." },
    { name: "start_mission", server: "report", toolsets: ["audit", "specs", "dat"], desc: "Ouvre ou reprend une mission IA sur un dépôt : profondeur de lecture et budget, le reste est déroulé par l'agent." },
    { name: "next_mission_step", server: "report", toolsets: ["audit", "specs", "dat"], desc: "Étape suivante d'une mission, prête pour un modèle : consigne, code utile et format de réponse." },
    { name: "submit_mission_step", server: "report", toolsets: ["audit", "specs", "dat"], desc: "Réponse du modèle à une étape : citations contrôlées, coût compté, refus motivé." },
    { name: "record_application_story", server: "report", toolsets: ["audit", "specs", "dat"], desc: "Enregistrement du récit de l'application, paragraphe par paragraphe avec ses preuves, placé en tête des documents." },
    { name: "generate_application_dossier", server: "report", toolsets: ["audit", "specs", "dat"], desc: "Dossier d'une application faite de plusieurs dépôts : récit, rôle de chacun, échanges avec le code des deux côtés." }
  ];

  const MCP_RESOURCES = [
    { uri: "myarchitec://skill/software-architecture-audit", desc: "Instructions complètes d'orchestration d'audit (SKILL.md)." },
    { uri: "myarchitec://skill/software-specification-discovery", desc: "Instructions maîtresses Software Specification Discovery." },
    { uri: "myarchitec://referential/standard", desc: "Référentiel standard par défaut (STD-001 à STD-035)." },
    { uri: "myarchitec://referential/packs", desc: "Métadonnées des 10 packs YAML modulaires (60 exigences dont DORA & HDS, tags, portes CAT)." },
    { uri: "myarchitec://heuristics/detection", desc: "Patterns et heuristiques de détection par stack." },
    { uri: "myarchitec://schemas/audit-results", desc: "JSON Schema canonique v1.2 (audit-results.schema.json)." },
    { uri: "myarchitec://schemas/dat-knowledge", desc: "JSON Schema du modèle Auto-DAT (dat-knowledge.schema.json)." },
    { uri: "myarchitec://schemas/supervision-manifest", desc: "JSON Schema du manifeste Argos (supervision-manifest.schema.json)." },
    { uri: "myarchitec://schemas/myarchitec-graph", desc: "JSON Schema canonique AKM v2 (myarchitec-graph.schema.json)." },
    { uri: "myarchitec://schemas/spec-registry", desc: "JSON Schema du registre typé des spécifications (spec-registry.schema.json)." },
    { uri: "myarchitec://templates/dat-arc42", desc: "Gabarit Handlebars arc42 utilisé par generate_dat." },
    { uri: "kex://skills", desc: "Catalogue natif Argos Supervisor Skills (15 compétences ≤ 3 000 car. + templates dynamiques)." }
  ];

  const MCP_RESOURCE_TEMPLATES = [
    { uri: "skill://{name}/SKILL.md", desc: "Lecture d'un des 15 Agent Skills condensés Argos Supervisor (≤ 3 000 car., SHA-256)." },
    { uri: "myarchitec://audits/{audit_id}", desc: "Lecture directe d'un audit-results.json par identifiant ou slug." },
    { uri: "myarchitec://dossiers/{dossier_id}/graph", desc: "Lecture directe du graphe canonique AKM v2 (myarchitec-graph.json)." },
    { uri: "myarchitec://dossiers/{dossier_id}/spec-registry", desc: "Lecture directe du registre typé des spécifications (spec-registry.json)." },
    { uri: "myarchitec://standards/{version}", desc: "Consultation d'un référentiel ou pack YAML par version ou nom." }
  ];

  const MCP_PROMPTS = [
    { name: "audit-readonly", desc: "Guide pas-à-pas pour un audit complet en lecture seule." },
    { name: "audit-full", desc: "Guide pas-à-pas avec gitleaks, semgrep, trivy et règles d'architecture." },
    { name: "audit-compare", desc: "Guide de comparaison historique entre deux audits (compare_audits)." },
    { name: "spec-discovery", desc: "Guide pas-à-pas pour produire les spécifications 01/02/03 + Word." },
    { name: "dat-generate", desc: "Workflow guidé de génération et vérification d'un DAT arc42." },
    { name: "dat-review-divergences", desc: "Workflow guidé d'arbitrage des divergences et ADR proposées." },
    { name: "kafka-and-argos-review", desc: "Revue transverse Kafka multi-dépôts et manifeste de supervision Argos." },
    { name: "kafka-crosscheck-audit", desc: "Croisement code × cluster d'Argos Supervisor versé à l'audit : constats candidats et fiche de revue." },
    { name: "explain-audit", desc: "Explication pédagogique d'un audit selon l'audience (technique ou CODIR)." },
    { name: "prepare-architecture-review", desc: "Préparation d'une synthèse décisionnelle pour comité d'architecture (CAT)." },
    { name: "architecture-impact-review", desc: "Analyse d'impact architectural et documentaire (STALE) d'une PR/release." },
    { name: "system-landscape-review", desc: "Cartographie multi-dépôts (Kafka, REST, BDD partagées SL-SHARED-DB et Backstage)." }
  ];

  // Theme management (shared across ARGOS suite ports via argos_theme cookie)
  const root = document.documentElement;
  const themeBtn = document.getElementById("theme-toggle");
  const sharedTheme = window.argosTheme ? window.argosTheme.get() : null;
  const savedTheme = (sharedTheme === "light" || sharedTheme === "dark")
    ? sharedTheme
    : localStorage.getItem("myarchitec-site-theme");
  const prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  const initialTheme = savedTheme || (prefersDark ? "dark" : "light");

  function applyTheme(theme) {
    if (window.argosTheme) {
      window.argosTheme.set(theme);
    } else {
      root.setAttribute("data-theme", theme);
    }
    try { localStorage.setItem("myarchitec-site-theme", theme); } catch {}
    if (themeBtn) {
      themeBtn.textContent = theme === "dark" ? "Mode clair" : "Mode sombre";
      themeBtn.setAttribute("aria-pressed", String(theme === "dark"));
    }
  }
  applyTheme(initialTheme);
  if (themeBtn) {
    themeBtn.addEventListener("click", () => {
      applyTheme(root.getAttribute("data-theme") === "dark" ? "light" : "dark");
    });
  }

  // Quickstart tabs (with ARIA keyboard navigation: ArrowLeft / ArrowRight / Home / End)
  const tabBtns = Array.from(document.querySelectorAll(".tab-btn"));
  const tabPanels = document.querySelectorAll(".tab-panel");
  function activateTab(btn, moveFocus = false) {
    const target = btn.getAttribute("data-tab");
    tabBtns.forEach((b) => {
      const selected = b === btn;
      b.setAttribute("aria-selected", String(selected));
      b.setAttribute("tabindex", selected ? "0" : "-1");
    });
    tabPanels.forEach((p) => p.classList.toggle("active", p.id === `tab-${target}`));
    if (moveFocus) btn.focus();
  }
  tabBtns.forEach((btn, idx) => {
    btn.setAttribute("tabindex", btn.getAttribute("aria-selected") === "true" ? "0" : "-1");
    btn.addEventListener("click", () => activateTab(btn, false));
    btn.addEventListener("keydown", (e) => {
      let nextIdx = -1;
      if (e.key === "ArrowRight") nextIdx = (idx + 1) % tabBtns.length;
      else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + tabBtns.length) % tabBtns.length;
      else if (e.key === "Home") nextIdx = 0;
      else if (e.key === "End") nextIdx = tabBtns.length - 1;
      if (nextIdx >= 0) {
        e.preventDefault();
        activateTab(tabBtns[nextIdx], true);
      }
    });
  });

  // Copy buttons
  document.querySelectorAll(".copy-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const code = btn.parentElement?.querySelector("code")?.textContent || "";
      try {
        await navigator.clipboard.writeText(code.trim());
        const prev = btn.textContent;
        btn.textContent = "Copié !";
        setTimeout(() => { btn.textContent = prev; }, 1400);
      } catch {
        btn.textContent = "Erreur";
      }
    });
  });

  // MCP Explorer rendering
  const tbody = document.getElementById("mcp-tools-body");
  const countEl = document.getElementById("mcp-tools-count");
  const searchInput = document.getElementById("mcp-search");
  const serverSelect = document.getElementById("mcp-server-filter");
  const toolsetSelect = document.getElementById("mcp-toolset-filter");
  const resetBtn = document.getElementById("mcp-reset");

  const SERVER_LABELS = {
    repo: { label: "repo-mcp (read_only)", cls: "pill-repo" },
    tools: { label: "tools-mcp (isolated_exec)", cls: "pill-tools" },
    report: { label: "report-mcp (output_only)", cls: "pill-report" }
  };

  function renderTools() {
    if (!tbody) return;
    const q = (searchInput?.value || "").trim().toLowerCase();
    const srv = serverSelect?.value || "all";
    const ts = toolsetSelect?.value || "all";

    const filtered = MCP_TOOLS.filter((t) => {
      if (srv !== "all" && t.server !== srv) return false;
      if (ts !== "all" && !t.toolsets.includes(ts)) return false;
      if (q && !t.name.toLowerCase().includes(q) && !t.desc.toLowerCase().includes(q) && !t.toolsets.join(" ").includes(q)) {
        return false;
      }
      return true;
    });

    if (resetBtn) {
      resetBtn.hidden = !(q || srv !== "all" || ts !== "all");
    }

    if (countEl) {
      countEl.textContent = `${filtered.length} / ${MCP_TOOLS.length} outils affichés`;
    }

    if (!filtered.length) {
      tbody.innerHTML = `<tr><td colspan="4" class="empty-row">Aucun outil MCP ne correspond aux filtres actuels.</td></tr>`;
      return;
    }

    tbody.innerHTML = filtered.map((t) => {
      const s = SERVER_LABELS[t.server];
      const tsBadges = t.toolsets.map((g) => `<span class="pill">${g}</span>`).join(" ");
      return `<tr>
        <td><code>${t.name}</code></td>
        <td><span class="pill ${s.cls}">${s.label}</span></td>
        <td>${tsBadges}</td>
        <td>${t.desc}</td>
      </tr>`;
    }).join("");
  }

  [searchInput, serverSelect, toolsetSelect].forEach((el) => {
    if (el) el.addEventListener("input", renderTools);
    if (el) el.addEventListener("change", renderTools);
  });
  if (resetBtn) {
    resetBtn.addEventListener("click", () => {
      if (searchInput) searchInput.value = "";
      if (serverSelect) serverSelect.value = "all";
      if (toolsetSelect) toolsetSelect.value = "all";
      renderTools();
      searchInput?.focus();
    });
  }
  renderTools();

  // Render Resources & Prompts
  const resBody = document.getElementById("mcp-resources-body");
  if (resBody) {
    resBody.innerHTML = MCP_RESOURCES.map((r) => `<tr><td><code>${r.uri}</code></td><td>${r.desc}</td></tr>`).join("");
  }
  const promptBody = document.getElementById("mcp-prompts-body");
  if (promptBody) {
    promptBody.innerHTML = MCP_PROMPTS.map((p) => `<tr><td><code>${p.name}</code></td><td>${p.desc}</td></tr>`).join("");
  }
  const tplBody = document.getElementById("mcp-templates-body");
  if (tplBody) {
    tplBody.innerHTML = MCP_RESOURCE_TEMPLATES.map((t) => `<tr><td><code>${t.uri}</code></td><td>${t.desc}</td></tr>`).join("");
  }

  // Command Palette (Ctrl+K)
  const paletteBackdrop = document.getElementById("palette-backdrop");
  const paletteInput = document.getElementById("palette-input");
  const paletteList = document.getElementById("palette-list");
  const paletteBtn = document.getElementById("palette-trigger");

  const PALETTE_ITEMS = [
    { label: "Pourquoi Argos Architect ? (Avant / Avec & 6 forces)", meta: "#forces", action: () => { location.hash = "#forces"; } },
    { label: "Les documents produits (Synthèse, DAA, DAT, DEX, Audit)", meta: "#documents", action: () => { location.hash = "#documents"; } },
    { label: "Parcours unifié : 6 étapes logiques", meta: "#parcours", action: () => { location.hash = "#parcours"; } },
    { label: "Étape 1 : Découvrir & Spécifier (Specs, OpenAPI, CALM)", meta: "#etape-1", action: () => { location.hash = "#etape-1"; } },
    { label: "Étape 2 : Documenter (DAA, DAT arc42, DEX)", meta: "#etape-2", action: () => { location.hash = "#etape-2"; } },
    { label: "Étape 3 : Auditer & Prioriser (Go/No-Go CAT)", meta: "#etape-3", action: () => { location.hash = "#etape-3"; } },
    { label: "Étape 4 : Unifier & Valider (Graphe AKM v2 & Studio)", meta: "#etape-4", action: () => { location.hash = "#etape-4"; } },
    { label: "Étape 5 : Gouverner chaque PR (STALE sans LLM)", meta: "#etape-5", action: () => { location.hash = "#etape-5"; } },
    { label: "Étape 6 : Piloter le SI & ARGOS (Multi-dépôts)", meta: "#etape-6", action: () => { location.hash = "#etape-6"; } },
    { label: "Section : 5 piliers fonctionnels", meta: "#piliers", action: () => { location.hash = "#piliers"; } },
    { label: "Section : Démarrage rapide (IA, Studio, Docker)", meta: "#demarrage", action: () => { location.hash = "#demarrage"; } },
    { label: "Section : Explorateur des 82 outils MCP", meta: "#mcp", action: () => { location.hash = "#mcp"; } },
    { label: "Section : 12 Resources (+ 5 templates) & 12 Prompts MCP", meta: "#resources-prompts", action: () => { location.hash = "#resources-prompts"; } },
    { label: "Section : Intégrations IA & Sécurité", meta: "#integrations", action: () => { location.hash = "#integrations"; } },
    { label: "Section : ARGOS, manifeste de supervision", meta: "#argos", action: () => { location.hash = "#argos"; } },
    { label: "Section : Documentation pédagogique", meta: "#docs", action: () => { location.hash = "#docs"; } },
    ...MCP_TOOLS.map((t) => ({
      label: `Outil MCP : ${t.name}`,
      meta: t.server + "-mcp",
      action: () => {
        if (searchInput) searchInput.value = t.name;
        if (serverSelect) serverSelect.value = "all";
        if (toolsetSelect) toolsetSelect.value = "all";
        renderTools();
        location.hash = "#mcp";
      }
    }))
  ];

  let paletteMatches = [];
  let paletteSelected = 0;
  let paletteReturnFocus = null;

  function syncPaletteSelection() {
    if (!paletteList) return;
    const items = paletteList.querySelectorAll(".palette-item");
    items.forEach((el, idx) => {
      const sel = idx === paletteSelected;
      el.classList.toggle("selected", sel);
      el.setAttribute("aria-selected", String(sel));
      if (sel) el.scrollIntoView({ block: "nearest" });
    });
  }

  function openPalette() {
    if (!paletteBackdrop || !paletteInput) return;
    paletteReturnFocus = document.activeElement;
    paletteBackdrop.classList.add("open");
    paletteInput.value = "";
    renderPalette("");
    paletteInput.focus();
  }

  function closePalette() {
    if (paletteBackdrop) paletteBackdrop.classList.remove("open");
    if (paletteReturnFocus && typeof paletteReturnFocus.focus === "function") {
      paletteReturnFocus.focus();
    }
    paletteReturnFocus = null;
  }

  function renderPalette(query) {
    if (!paletteList) return;
    const q = query.trim().toLowerCase();
    paletteMatches = PALETTE_ITEMS.filter((it) => !q || it.label.toLowerCase().includes(q) || it.meta.toLowerCase().includes(q)).slice(0, 14);
    paletteSelected = 0;
    paletteList.innerHTML = "";
    if (!paletteMatches.length) {
      const empty = document.createElement("li");
      empty.className = "palette-item";
      empty.textContent = "Aucun résultat.";
      paletteList.appendChild(empty);
      return;
    }
    paletteMatches.forEach((it, idx) => {
      const li = document.createElement("li");
      li.className = "palette-item" + (idx === 0 ? " selected" : "");
      li.setAttribute("role", "option");
      li.setAttribute("aria-selected", String(idx === 0));
      li.innerHTML = `<span>${it.label}</span><span class="palette-meta">${it.meta}</span>`;
      li.addEventListener("mousemove", () => {
        if (paletteSelected !== idx) {
          paletteSelected = idx;
          syncPaletteSelection();
        }
      });
      li.addEventListener("click", () => {
        it.action();
        closePalette();
      });
      paletteList.appendChild(li);
    });
  }

  if (paletteBtn) paletteBtn.addEventListener("click", openPalette);
  if (paletteBackdrop) {
    paletteBackdrop.addEventListener("click", (e) => {
      if (e.target === paletteBackdrop) closePalette();
    });
  }
  if (paletteInput) {
    paletteInput.addEventListener("input", () => renderPalette(paletteInput.value));
    paletteInput.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { closePalette(); return; }
      if (!paletteMatches.length) return;
      if (e.key === "ArrowDown") {
        e.preventDefault();
        paletteSelected = (paletteSelected + 1) % paletteMatches.length;
        syncPaletteSelection();
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        paletteSelected = (paletteSelected - 1 + paletteMatches.length) % paletteMatches.length;
        syncPaletteSelection();
      } else if (e.key === "Enter") {
        e.preventDefault();
        const item = paletteMatches[paletteSelected];
        if (item) { item.action(); closePalette(); }
      }
    });
  }
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      if (paletteBackdrop?.classList.contains("open")) closePalette();
      else openPalette();
    } else if (e.key === "Escape" && paletteBackdrop?.classList.contains("open")) {
      closePalette();
    }
  });
})();
