"""Brouillon de spécification : tous les déclencheurs deviennent des cas d'usage, et les coupes se voient.

Lot 2 de l'audit du 15 déc. 2026 : les cas d'usage étaient les 12 premières routes HTTP dans l'ordre
des fichiers ; Kafka, Quartz et WCF n'y figuraient pas, et rien ne disait ce qui avait été coupé.
"""

from __future__ import annotations

import json
from pathlib import Path

from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces
from myarchitec.report_mcp import spec_bootstrap
from myarchitec.report_mcp.spec_bootstrap import bootstrap_spec_workspace


def _java(root: Path) -> None:
    (root / "pom.xml").write_text(
        "<project><modelVersion>4.0.0</modelVersion><groupId>d</groupId><artifactId>shop</artifactId>"
        "<version>1</version></project>\n",
        encoding="utf-8",
    )
    pkg = root / "src/main/java/com/demo/shop"
    pkg.mkdir(parents=True)
    # Un gros contrôleur d'abord dans l'ordre des fichiers : il ne doit pas prendre tous les cas d'usage.
    body = "".join(f'    @GetMapping("/r{i}")\n    public String r{i}() {{ return ""; }}\n' for i in range(15))
    (pkg / "AaaCatalogController.java").write_text(
        "package com.demo.shop;\n@RestController\n@RequestMapping(\"/api/v1/catalog\")\n"
        f"public class AaaCatalogController {{\n{body}}}\n",
        encoding="utf-8",
    )
    (pkg / "OrderController.java").write_text(
        "package com.demo.shop;\n@RestController\n@RequestMapping(\"/api/orders\")\npublic class OrderController {\n"
        "    @PostMapping\n    public String create() { return \"\"; }\n}\n",
        encoding="utf-8",
    )
    (pkg / "OrderListener.java").write_text(
        "package com.demo.shop;\npublic class OrderListener {\n"
        "    @KafkaListener(topics = \"orders.created\")\n    public void onCreated(String payload) {}\n"
        "    @Scheduled(cron = \"0 0 2 * * *\")\n    public void nightly() {}\n"
        "    @Async\n    public void fireAndForget() {}\n}\n",
        encoding="utf-8",
    )
    (pkg / "PurgeJob.java").write_text(
        "package com.demo.shop;\nimport org.quartz.Job;\nimport org.quartz.JobExecutionContext;\n"
        "public class PurgeJob implements Job {\n    public void execute(JobExecutionContext ctx) {}\n}\n",
        encoding="utf-8",
    )
    (pkg / "ShopTools.java").write_text(
        "package com.demo.shop;\npublic class ShopTools {\n"
        "    @McpTool(name = \"shop_search\")\n    public String search() { return \"\"; }\n"
        "    @McpTool(name = \"shop_stock\")\n    public String stock() { return \"\"; }\n}\n",
        encoding="utf-8",
    )


def _dotnet(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "Legacy.csproj").write_text("<Project Sdk=\"Microsoft.NET.Sdk\"></Project>\n", encoding="utf-8")
    (root / "ICommandeService.cs").write_text(
        "using System.ServiceModel;\n[ServiceContract]\npublic interface ICommandeService {\n"
        "    [OperationContract]\n    Commande Lire(int id);\n"
        "    [OperationContract]\n    void Annuler(int id);\n"
        "    void PasExposee();\n}\n",
        encoding="utf-8",
    )
    (root / "ReglementsController.cs").write_text(
        "[RoutePrefix(\"api/reglements\")]\npublic class ReglementsController : ApiController {\n"
        "    [HttpGet, Route(\"\")]\n    public IHttpActionResult Lister() { return null; }\n"
        "    [Route(\"{id}\")]\n    public IHttpActionResult GetParId(int id) { return null; }\n"
        "    [HttpDelete, Route(\"~/admin/purge\")]\n    public IHttpActionResult Purger() { return null; }\n}\n",
        encoding="utf-8",
    )
    (root / "WeatherForecastController.cs").write_text(
        "[ApiController]\n[Route(\"[controller]\")]\npublic class WeatherForecastController : ControllerBase {\n"
        "    [HttpGet]\n    public string Get() => \"\";\n}\n",
        encoding="utf-8",
    )
    (root / "RelanceJob.cs").write_text(
        "using Quartz;\n[DisallowConcurrentExecution]\npublic class RelanceJob : IJob {\n"
        "    public Task Execute(IJobExecutionContext context) => Task.CompletedTask;\n}\n",
        encoding="utf-8",
    )


def test_extraction_wcf_routeprefix_et_quartz(tmp_path: Path) -> None:
    _dotnet(tmp_path)
    surf = extract_specification_surfaces(tmp_path)["surfaces"]
    routes = {(e["details"]["method"], e["details"]["route"]) for e in surf["endpoints"] if e["kind"] == "aspnet_controller"}
    assert ("GET", "/api/reglements") in routes
    assert ("GET", "/api/reglements/{id}") in routes  # verbe déduit du nom de la méthode
    assert ("DELETE", "/admin/purge") in routes  # « ~/ » ignore le préfixe
    assert ("GET", "/") not in routes
    wcf = {e["symbol"] for e in surf["endpoints"] if e["kind"] == "wcf_operation"}
    assert wcf == {"ICommandeService.Lire", "ICommandeService.Annuler"}
    jobs = [j for j in surf["scheduled_and_async_jobs"] if j["kind"] == "quartz_job"]
    assert [j["symbol"] for j in jobs] == ["RelanceJob"]
    assert jobs[0]["start_line"] == 4  # la méthode Execute


def test_attributs_d_une_methode_voisine_ne_debordent_pas(tmp_path: Path) -> None:
    (tmp_path / "A.csproj").write_text("<Project/>\n", encoding="utf-8")
    (tmp_path / "XController.cs").write_text(
        "[Route(\"api/x\")]\npublic class XController : ControllerBase {\n"
        "    public void Aide() {}\n    [HttpPost(\"go\")]\n    public void Go() {}\n}\n",
        encoding="utf-8",
    )
    eps = extract_specification_surfaces(tmp_path)["surfaces"]["endpoints"]
    assert [(e["symbol"], e["details"]["route"]) for e in eps] == [("XController.Go", "/api/x/go")]


def test_tous_les_declencheurs_deviennent_des_cas_d_usage(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "shop"
    root.mkdir()
    _java(root)
    _dotnet(root / "legacy")
    monkeypatch.setattr(spec_bootstrap, "MAX_USE_CASES", 8)
    res = bootstrap_spec_workspace(source_path=root, output_dir=tmp_path / "specs", render_initial_docs=True)
    draft = json.loads(Path(res["files"]["draft"]).read_text(encoding="utf-8"))

    titles = [uc["title"] for uc in draft["use_cases"]]
    assert len(titles) == 8
    # Réparti entre domaines : le gros contrôleur n'a qu'un cas d'usage sur huit au premier tour.
    assert sum(t.startswith("GET /api/v1/catalog") for t in titles) <= 2
    assert any(t.startswith("Traiter les messages de orders.created") for t in titles)
    assert any(t.startswith("Opération WCF ICommandeService") for t in titles)
    assert any(t.startswith("Tâche") for t in titles)
    assert all(uc["feature"] for uc in draft["use_cases"])

    domains = {d["domain"] for d in draft["functional_domains"]}
    assert "catalog" in domains  # « api » et « v1 » ne sont pas des domaines
    assert "ShopTools" in domains and not any("shop_" in d for d in domains)  # un domaine par classe d'outils
    assert "Commande" in domains
    assert not any("weatherforecast" in d.lower() for d in domains)
    assert any("WeatherForecastController" in h for h in draft["hypotheses"])

    cov = draft["coverage"]
    fam = {t["family"]: (t["found"], t["kept"]) for t in cov["triggers"]}
    assert fam["wcf"][0] == 2 and fam["mcp"][0] == 2
    assert fam["consumer"][0] == 1
    assert fam["job"][0] == 3  # @Scheduled + deux Quartz ; @Async n'est pas un déclencheur
    assert cov["use_cases"] == {"found": sum(f for f, _ in fam.values()), "kept": 8}
    assert cov["partial"] is True

    rendered = res["rendered"]
    assert any(w.startswith("Couverture partielle du brouillon") for w in rendered["warnings"])
    doc02 = (tmp_path / "specs" / "02-functional-specifications.md").read_text(encoding="utf-8")
    assert "### Couverture du brouillon" in doc02
    assert "| Opérations WCF | 2 |" in doc02
    assert "- **Fonctionnalité liée** : FEAT-" in doc02
    trace = json.loads((tmp_path / "specs" / "spec-traceability.json").read_text(encoding="utf-8"))
    assert trace["coverage"]["partial"] is True


def test_couverture_complete_sans_avertissement(tmp_path: Path) -> None:
    _dotnet(tmp_path)
    res = bootstrap_spec_workspace(source_path=tmp_path, output_dir=tmp_path / "specs", render_initial_docs=True)
    rendered = res["rendered"]
    assert not any("Couverture partielle" in w for w in rendered["warnings"])
    assert rendered["errors"] == []
    draft = json.loads(Path(res["files"]["draft"]).read_text(encoding="utf-8"))
    assert draft["coverage"]["partial"] is False
    assert draft["coverage"]["use_cases"]["found"] == draft["coverage"]["use_cases"]["kept"] == 6


def test_un_prefixe_commun_n_est_pas_un_domaine() -> None:
    def trig(route: str) -> dict:
        return {"family": "http", "item": {"symbol": "X.y", "details": {"route": route}}}

    http = [trig(r) for r in ("/api/agent/chat", "/api/agent/chat/{id}", "/api/agent/tasks", "/api/agent/memory",
                              "/.well-known/agent-card.json")]
    spec_bootstrap._assign_http_domains(http)
    assert [t["domain"] for t in http] == ["chat", "chat", "tasks", "memory", ".well-known"]

    seul = [trig("/api/orders"), trig("/api/orders/{id}")]
    spec_bootstrap._assign_http_domains(seul)
    assert [t["domain"] for t in seul] == ["orders", "orders"]
