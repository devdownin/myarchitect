"""Tests unitaires et d'intégration pour Software Specification Discovery (Lot A)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess

from myarchitec.cli import main as cli_main, run_doctor
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces
from myarchitec.repo_mcp.topology import discover_project_topology
from myarchitec.report_mcp.spec_renderer import SPEC_FILENAMES, validate_and_render_spec_bundle
from myarchitec.unified_mcp.server import create_unified_server


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )


def _init_git_repo(repo_dir: Path) -> None:
    _git(repo_dir, "init")
    _git(repo_dir, "config", "user.email", "test@myarchitec.local")
    _git(repo_dir, "config", "user.name", "Argos Architect Test")
    _git(repo_dir, "add", ".")
    _git(repo_dir, "commit", "-m", "initial")


def _write_java_fixture(root: Path) -> None:
    (root / "pom.xml").write_text(
        "<project><modelVersion>4.0.0</modelVersion>"
        "<groupId>com.demo</groupId><artifactId>orders</artifactId><version>1.0.0</version>"
        "<dependencies><dependency><groupId>org.springframework.boot</groupId>"
        "<artifactId>spring-boot-starter-web</artifactId></dependency></dependencies></project>\n",
        encoding="utf-8",
    )
    pkg = root / "src/main/java/com/demo/orders"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "OrderController.java").write_text(
        "package com.demo.orders;\n"
        "import org.springframework.web.bind.annotation.*;\n"
        "@RestController\n"
        "@RequestMapping(\"/api/orders\")\n"
        "public class OrderController {\n"
        "    @GetMapping(\"/{id}\")\n"
        "    public String getOrder(@PathVariable String id) { return id; }\n"
        "    @PostMapping\n"
        "    public String create(@Valid @RequestBody OrderDto dto) { return \"ok\"; }\n"
        "}\n",
        encoding="utf-8",
    )
    (pkg / "OrderDto.java").write_text(
        "package com.demo.orders;\n"
        "public record OrderDto(String id, int qty) {}\n",
        encoding="utf-8",
    )
    (pkg / "OrderPolicy.java").write_text(
        "package com.demo.orders;\n"
        "public class OrderPolicy {\n"
        "    public static final int MAX_ITEMS = 50;\n"
        "    public enum OrderStatus { NEW, PAID, CANCELLED }\n"
        "}\n",
        encoding="utf-8",
    )
    (pkg / "OrderListeners.java").write_text(
        "package com.demo.orders;\n"
        "public class OrderListeners {\n"
        "    @KafkaListener(topics = \"orders.events\")\n"
        "    public void onEvent(String payload) {}\n"
        "    @Scheduled(fixedRate = 5000)\n"
        "    public void cleanup() {}\n"
        "}\n",
        encoding="utf-8",
    )
    (pkg / "SecurityConfig.java").write_text(
        "package com.demo.orders;\n"
        "public class SecurityConfig {\n"
        "    public SecurityFilterChain filterChain() { return null; }\n"
        "}\n",
        encoding="utf-8",
    )


def _write_dotnet_fixture(root: Path) -> None:
    (root / "Billing.csproj").write_text(
        "<Project Sdk=\"Microsoft.NET.Sdk.Web\"><PropertyGroup>"
        "<TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>\n",
        encoding="utf-8",
    )
    (root / "InvoicesController.cs").write_text(
        "using Microsoft.AspNetCore.Mvc;\n"
        "using Microsoft.AspNetCore.Authorization;\n"
        "[Authorize]\n"
        "[ApiController]\n"
        "[Route(\"api/[controller]\")]\n"
        "public class InvoicesController : ControllerBase {\n"
        "    [HttpGet(\"{id}\")]\n"
        "    public IActionResult Get(string id) => Ok(id);\n"
        "}\n",
        encoding="utf-8",
    )
    (root / "BillingDbContext.cs").write_text(
        "public class BillingDbContext {\n"
        "    public DbSet<Invoice> Invoices { get; set; }\n"
        "}\n",
        encoding="utf-8",
    )
    (root / "Program.cs").write_text(
        "var app = builder.Build();\n"
        "app.MapPost(\"/api/invoices/reconcile\", () => \"ok\");\n",
        encoding="utf-8",
    )


def test_discover_topology_all_5_modes(tmp_path: Path) -> None:
    # 1. plain_directory
    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    _write_java_fixture(plain_dir)
    t_plain = discover_project_topology(plain_dir)
    assert t_plain["topology"] == "plain_directory"
    assert "spec-java-spring" in t_plain["recommended_skills"]

    # 2. single_repo_local
    local_repo = tmp_path / "local-repo"
    local_repo.mkdir()
    _write_dotnet_fixture(local_repo)
    _init_git_repo(local_repo)
    t_local = discover_project_topology(local_repo)
    assert t_local["topology"] == "single_repo_local"
    assert "spec-dotnet" in t_local["recommended_skills"]

    # 3. single_repo_remote (via local bare git remote URL)
    bare_repo = tmp_path / "remote.git"
    subprocess.run(
        ["git", "clone", "--bare", str(local_repo), str(bare_repo)],
        check=True,
        capture_output=True,
        text=True,
    )
    t_remote = discover_project_topology(bare_repo.resolve().as_uri())
    assert t_remote["topology"] == "single_repo_remote"
    assert t_remote["source"]["commit"] is not None

    # 4. monorepo (Java + React SPA + Python FastAPI service)
    mono = tmp_path / "mono"
    mono.mkdir()
    _write_java_fixture(mono)
    web = mono / "src/main/webapp"
    web.mkdir(parents=True)
    (web / "package.json").write_text('{"name":"ui","dependencies":{"react":"^19.0.0"}}\n', encoding="utf-8")
    (web / "App.tsx").write_text('<Route path="/orders" element={<Orders />} />\n', encoding="utf-8")
    py_svc = mono / "services/scorer"
    py_svc.mkdir(parents=True)
    (py_svc / "pyproject.toml").write_text('[project]\nname="scorer"\ndependencies=["fastapi"]\n', encoding="utf-8")
    (py_svc / "app.py").write_text(
        "from pydantic import BaseModel\n"
        "class ScoreIn(BaseModel):\n    x: int\n"
        "@app.post('/v1/score')\n"
        "def score(body: ScoreIn): return {}\n",
        encoding="utf-8",
    )
    _init_git_repo(mono)
    t_mono = discover_project_topology(mono)
    assert t_mono["topology"] == "monorepo"
    assert len(t_mono["applications"]) >= 3
    assert {"spec-java-spring", "spec-polyglot-web-python"} <= set(t_mono["recommended_skills"])

    # 5a. multi_microservices via parent directory of independent repos
    ms_parent = tmp_path / "microservices"
    svc_a = ms_parent / "orders-svc"
    svc_b = ms_parent / "billing-svc"
    svc_a.mkdir(parents=True)
    svc_b.mkdir(parents=True)
    _write_java_fixture(svc_a)
    _write_dotnet_fixture(svc_b)
    _init_git_repo(svc_a)
    _init_git_repo(svc_b)
    t_ms_dir = discover_project_topology(ms_parent)
    assert t_ms_dir["topology"] == "multi_microservices"
    assert len(t_ms_dir["applications"]) == 2
    assert {"spec-java-spring", "spec-dotnet"} <= set(t_ms_dir["recommended_skills"])

    # 5b. multi_microservices via spec-workspace.yml
    ws_manifest = tmp_path / "spec-workspace.yml"
    ws_manifest.write_text(
        f"name: ecommerce-platform\nservices:\n"
        f"  - name: orders\n    source: {svc_a.as_posix()}\n"
        f"  - name: billing\n    source: {svc_b.as_posix()}\n",
        encoding="utf-8",
    )
    t_ms_mf = discover_project_topology(ws_manifest)
    assert t_ms_mf["topology"] == "multi_microservices"
    assert {a["name"] for a in t_ms_mf["applications"]} == {"orders", "billing"}


def test_extract_spec_surfaces_java_dotnet_python_ts(tmp_path: Path) -> None:
    ms = tmp_path / "platform"
    j_dir = ms / "orders"
    d_dir = ms / "billing"
    j_dir.mkdir(parents=True)
    d_dir.mkdir(parents=True)
    _write_java_fixture(j_dir)
    (j_dir / "App.tsx").write_text('<Route path="/orders" />\n', encoding="utf-8")
    (j_dir / "api.py").write_text("@app.post('/predict')\ndef p(): pass\n", encoding="utf-8")
    _write_dotnet_fixture(d_dir)

    res = extract_specification_surfaces(ms)
    assert res["topology"] == "multi_microservices"
    endpoints = res["surfaces"]["endpoints"]
    routes = {e["details"].get("route") for e in endpoints}
    assert "/api/orders/{id}" in routes
    assert "/api/orders" in routes
    assert "/api/invoices/{id}" in routes
    assert "/api/invoices/reconcile" in routes
    assert "/predict" in routes
    assert "/orders" in routes

    assert res["counts"]["data_models"] >= 2
    assert res["counts"]["messaging_and_events"] >= 1
    assert res["counts"]["scheduled_and_async_jobs"] >= 1
    assert res["counts"]["security_boundaries"] >= 2
    assert res["counts"]["business_rules_hints"] >= 2


def test_validate_and_render_specs_and_qa_gates(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _write_java_fixture(repo)

    out_dir = tmp_path / "specs"
    spec_data = {
        "project_name": "Orders Demo",
        "topology": "plain_directory",
        "repository": str(repo),
        "branch": "N/A",
        "commit": "sha256",
        "purpose": "Gestion des commandes via Spring Boot.",
        "actors": [
            {"name": "Client", "role": "Passe commande", "auth": "JWT", "evidence": "`src/main/java/com/demo/orders/OrderController.java:1-9`"}
        ],
        "applications": [{"id": "APP-01", "name": "orders", "role": "backend", "stack": "Java/Spring", "path": "."}],
        "functional_domains": [
            {"id": "FEAT-001", "domain": "Commandes", "name": "Création commande", "summary": "Créer une commande", "evidence": "`src/main/java/com/demo/orders/OrderController.java:8-9`"}
        ],
        "use_cases": [
            {
                "id": "UC-001",
                "title": "Créer une commande",
                "info_level": "fact",
                "evidence": ["`src/main/java/com/demo/orders/OrderController.java:8-9`"],
                "actor": "Client",
                "trigger": "POST /api/orders",
                "preconditions": "JWT valide",
                "main_flow": "Validation DTO puis enregistrement.",
                "error_flows": "400 si quantité invalide.",
                "postconditions": "Réponse 200 ok.",
            }
        ],
        "business_rules": [
            {"id": "RG-001", "rule": "Plafond d'articles par commande", "values": "MAX_ITEMS = 50", "info_level": "fact", "evidence": "`src/main/java/com/demo/orders/OrderPolicy.java:1-4`"}
        ],
        "interfaces": [
            {"kind": "REST", "name": "POST /api/orders", "contract": "OrderDto", "auth": "SecurityFilterChain", "evidence": "`src/main/java/com/demo/orders/OrderController.java:8-9`"}
        ],
        "data_models": [
            {"store": "DTO", "name": "OrderDto", "role": "Payload", "retention": "-", "evidence": "`src/main/java/com/demo/orders/OrderDto.java:1-2`"}
        ],
    }

    res = validate_and_render_spec_bundle(
        output_dir=out_dir,
        source_path=repo,
        spec_data=spec_data,
        verify_references=True,
    )
    assert res["valid"] is True
    assert res["errors"] == []
    assert res["stats"]["feat_count"] == 1
    assert res["stats"]["uc_count"] == 1
    assert res["stats"]["rg_count"] == 1
    assert res["stats"]["citations_verified"] >= 5
    for fname in SPEC_FILENAMES:
        assert (out_dir / fname).is_file()
    assert (out_dir / "spec-traceability.json").is_file()

    # Citation ligne hors bornes -> bloquant
    bad_file = out_dir / "01-project-overview.md"
    bad_file.write_text(
        bad_file.read_text(encoding="utf-8") + "\n- Faux ref `src/main/java/com/demo/orders/OrderDto.java:999`\n",
        encoding="utf-8",
    )
    res_bad_ref = validate_and_render_spec_bundle(output_dir=out_dir, source_path=repo, verify_references=True)
    assert res_bad_ref["valid"] is False
    assert any("VALIDATION_FAILED" == e["code"] for e in res_bad_ref["errors"])

    # Secret en clair -> bloquant SECRET_EXPOSURE_BLOCKED
    secret_data = dict(spec_data)
    secret_data["purpose"] = "Token leaked: AKIAIOSFODNN7EXAMPLE"
    res_secret = validate_and_render_spec_bundle(output_dir=tmp_path / "specs_sec", source_path=repo, spec_data=secret_data)
    assert res_secret["valid"] is False
    assert any(e["code"] == "SECRET_EXPOSURE_BLOCKED" for e in res_secret["errors"])


def test_mcp_and_cli_spec_discovery_integration(tmp_path: Path, capsys) -> None:
    srv = create_unified_server(profile="read-only")
    tool_names = {t.name for t in asyncio.run(srv.list_tools())}
    assert {"discover_topology", "extract_spec_surfaces", "validate_and_render_specs"} <= tool_names

    resources = {str(r.uri) for r in asyncio.run(srv.list_resources())}
    assert "myarchitec://skill/software-specification-discovery" in resources

    prompts = {p.name for p in asyncio.run(srv.list_prompts())}
    assert "spec-discovery" in prompts

    repo = tmp_path / "svc"
    repo.mkdir()
    _write_java_fixture(repo)
    out_dir = tmp_path / "cli-specs"
    rc = cli_main(["spec-discover", str(repo), "--out", str(out_dir), "--json"])
    assert rc == 0
    cli_payload = json.loads(capsys.readouterr().out)
    assert cli_payload["topology"] == "plain_directory"
    assert cli_payload["surface_counts"]["endpoints"] >= 2
    assert Path(cli_payload["topology_file"]).is_file()
    assert Path(cli_payload["surfaces_file"]).is_file()

    doc = run_doctor()
    assert doc["assets"]["spec_discovery_skill"] is True
    assert doc["core_ok"] is True


def test_dossier_de_depots_ranges_par_domaine(tmp_path: Path) -> None:
    """Dépôts rangés sous des dossiers de regroupement sans manifeste (domaine/équipe/dépôt)."""
    domain = tmp_path / "backoffice"
    conformite = domain / "conformite-main"
    tapass = domain / "lapi" / "tapass"
    aiguillage = domain / "segmentation" / "aiguillage-main"
    other_tapass = domain / "archive" / "tapass"
    for d in (conformite, tapass, aiguillage, other_tapass):
        d.mkdir(parents=True)
    _write_dotnet_fixture(conformite)
    _write_java_fixture(tapass)
    _write_java_fixture(other_tapass)
    # Livrable signé par son seul Dockerfile, ses projets étant plus bas.
    (aiguillage / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (aiguillage / "Worker").mkdir()
    _write_dotnet_fixture(aiguillage / "Worker")
    (domain / "docs").mkdir()
    (domain / "docs" / "notes.md").write_text("# notes\n", encoding="utf-8")

    topo = discover_project_topology(domain)
    assert topo["topology"] == "multi_microservices"
    names = {a["name"] for a in topo["applications"]}
    assert names == {"conformite-main", "lapi/tapass", "archive/tapass", "aiguillage-main"}


def test_enfants_directs_a_manifeste_sans_manifeste_racine(tmp_path: Path) -> None:
    """backend/pom.xml et frontend/package.json hors de services/ : deux applications nommées."""
    root = tmp_path / "platform"
    backend = root / "backend"
    backend.mkdir(parents=True)
    _write_java_fixture(backend)
    (root / "frontend").mkdir()
    (root / "frontend" / "package.json").write_text('{"name": "ui"}\n', encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "package.json").write_text('{"name": "e2e"}\n', encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs" / "package.json").write_text('{"name": "site"}\n', encoding="utf-8")
    (root / "services" / "reranker").mkdir(parents=True)
    (root / "services" / "reranker" / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")

    _init_git_repo(root)

    topo = discover_project_topology(root)
    assert topo["topology"] == "monorepo"
    roles = {a["name"]: a["role"] for a in topo["applications"]}
    assert roles == {"reranker": "service", "backend": "app", "frontend": "app", "tests": "test"}


def test_properties_files_feed_config_surfaces_without_values(tmp_path: Path) -> None:
    res_dir = tmp_path / "src" / "main" / "resources"
    res_dir.mkdir(parents=True)
    (tmp_path / "pom.xml").write_text("<project><artifactId>demo</artifactId></project>\n", encoding="utf-8")
    (res_dir / "application.properties").write_text(
        "# commentaire\nspring.application.name=demo\nspring.jpa.open-in-view=false\n"
        "management.endpoints.web.exposure.include=health\nserver.port: 8081\n",
        encoding="utf-8",
    )
    (res_dir / "application-prod.properties").write_text(
        "spring.datasource.url=jdbc:postgresql://db/prod\nspring.datasource.password=SuperSecret123\n",
        encoding="utf-8",
    )
    test_res = tmp_path / "src" / "test" / "resources"
    test_res.mkdir(parents=True)
    (test_res / "application.properties").write_text("test.only=true\n", encoding="utf-8")

    result = extract_specification_surfaces(tmp_path)
    cfg = [c for c in result["surfaces"]["config_properties"] if c["kind"] == "properties_root_section"]
    by_key = {(Path(c["path"]).name, c["symbol"]): c for c in cfg}
    assert set(by_key) == {
        ("application.properties", "spring"),
        ("application.properties", "management"),
        ("application.properties", "server"),
        ("application-prod.properties", "spring"),
    }
    spring = by_key[("application.properties", "spring")]
    assert (spring["start_line"], spring["end_line"], spring["details"]["keys"]) == (2, 3, 2)
    assert by_key[("application-prod.properties", "spring")]["details"]["profile"] == "prod"
    assert "profile" not in spring["details"]
    assert "SuperSecret123" not in json.dumps(result)
