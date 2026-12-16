"""Cas d'usage tirés de tous les déclencheurs, et couverture du brouillon (audit du 2026-12-15)."""

from __future__ import annotations

import json
from pathlib import Path

from myarchitec.report_mcp.spec_bootstrap import bootstrap_spec_workspace
from myarchitec.report_mcp.spec_exporters import export_spec_artifacts
from myarchitec.report_mcp.spec_triggers import (
    collect_triggers,
    coverage_rows,
    group_by_domain,
    route_domain,
    select_use_cases,
)
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _dotnet(root: Path) -> Path:
    _write(root, "Agent/Agent.csproj", '<Project Sdk="Microsoft.NET.Sdk" />\n')
    _write(
        root,
        "Agent/Jobs/PurgeJob.cs",
        "using Quartz;\nnamespace Agent.Jobs {\n  [DisallowConcurrentExecution]\n  public class PurgeJob : IJob {\n"
        "    public Task Execute(IJobExecutionContext c) {\n      return Task.CompletedTask;\n    }\n  }\n}\n",
    )
    _write(
        root,
        "Agent/Jobs/jobs.xml",
        '<?xml version="1.0"?>\n<job-scheduling-data version="2.0">\n<schedule>\n'
        "<job><name>purge</name><description>Purge les alertes traitées</description>"
        "<job-type>Agent.Jobs.PurgeJob, Agent</job-type></job>\n"
        "<trigger>\n<!-- <cron><job-name>purge</job-name><cron-expression>0 0 1 * * ?</cron-expression></cron> -->\n"
        "<simple><job-name>purge</job-name><repeat-interval>60000</repeat-interval></simple></trigger>\n"
        "<job><name>absent</name><job-type>Autre.ExportJob, Autre</job-type></job>\n"
        "<trigger><cron><job-name>absent</job-name><cron-expression>0 5 0 * * ?</cron-expression></cron></trigger>\n"
        "</schedule>\n</job-scheduling-data>\n",
    )
    _write(
        root,
        "Agent/ITransfertService.cs",
        "[ServiceContract]\npublic interface ITransfertService {\n"
        '  [OperationContract(Name = "Transferer", IsOneWay = true)]\n  void TransfererLot(Lot lot);\n'
        "  void PasUneOperation();\n}\n"
        '[System.CodeDom.Compiler.GeneratedCode("svcutil", "4")]\n[ServiceContract]\n'
        "public interface IServiceAppele {\n  [OperationContract]\n  void Appel();\n}\n",
    )
    _write(
        root,
        "Agent/Workers.cs",
        "public abstract class BaseWorker : BackgroundService { }\n"
        "public class SyncWorker : BackgroundService { }\n"
        "public static class Extensions {\n  // ajoute BackgroundService au conteneur\n  public static void Add() { }\n}\n",
    )
    _write(
        root,
        "Agent/Controllers/CampagnesController.cs",
        '[RoutePrefix("api/campagnes")]\npublic class CampagnesController : ApiController {\n'
        "  [HttpGet]\n  public int Get() => 1;\n  [HttpPost]\n  public int Post() => 2;\n"
        "  //[HttpDelete]\n  public int Delete() => 3;\n}\n",
    )
    _write(
        root,
        "Agent/Controllers/WeatherForecastController.cs",
        '[Route("[controller]")]\npublic class WeatherForecastController {\n  [HttpGet]\n  public int Get() => 1;\n}\n',
    )
    return root


def _entries(root: Path, category: str) -> list[dict]:
    return extract_specification_surfaces(root)["surfaces"][category]


def test_quartz_wcf_et_services_heberges_dotnet(tmp_path: Path) -> None:
    root = _dotnet(tmp_path / "agent")
    jobs = {j["symbol"]: j for j in _entries(root, "scheduled_and_async_jobs")}
    # La classe abstraite et celle qui ne fait que citer BackgroundService ne sont pas des services.
    assert set(jobs) == {"PurgeJob.Execute", "ExportJob", "SyncWorker"}
    purge = jobs["PurgeJob.Execute"]
    assert purge["path"].endswith("PurgeJob.cs") and purge["start_line"] == 5
    # L'horaire commenté n'est pas repris.
    assert purge["details"]["schedules"] == ["toutes les 60000 ms"]
    assert purge["details"]["description"] == "Purge les alertes traitées"
    # Une planification dont la classe n'est pas dans le dépôt reste visible.
    assert jobs["ExportJob"]["path"].endswith("jobs.xml")
    assert jobs["ExportJob"]["details"]["schedules"] == ["cron 0 5 0 * * ?"]

    endpoints = _entries(root, "endpoints")
    wcf = [e for e in endpoints if e["kind"] == "wcf_operation"]
    assert [(e["symbol"], e["details"]["operation"], e["details"]["one_way"]) for e in wcf] == [
        ("ITransfertService.TransfererLot", "Transferer", True)
    ]
    routes = {(e["details"]["method"], e["details"]["route"]) for e in endpoints if "Campagnes" in e["symbol"]}
    assert routes == {("GET", "/api/campagnes"), ("POST", "/api/campagnes")}


def test_jms_rabbit_et_quartz_java(tmp_path: Path) -> None:
    root = tmp_path / "pont"
    _write(root, "pom.xml", "<project></project>\n")
    _write(
        root,
        "src/main/java/a/Pont.java",
        "package a;\nimport javax.jms.MessageListener;\npublic class Pont implements MessageListener {\n"
        "  public void onMessage(Message m) { }\n}\n",
    )
    _write(
        root,
        "src/main/java/a/Files.java",
        "package a;\npublic class Files {\n"
        '  @JmsListener(destination = "QUEUE.IN", containerFactory = "f")\n  public void lire(String m) { }\n'
        '  @RabbitListener(queues = {"a", "b"})\n  public void lireRabbit(String m) { }\n}\n',
    )
    _write(
        root,
        "src/main/java/a/Export.java",
        "package a;\nimport org.quartz.Job;\npublic class Export implements Job {\n"
        "  public void execute(JobExecutionContext c) { }\n}\n",
    )
    found = {(m["kind"], m["symbol"], m["details"].get("destination")) for m in _entries(root, "messaging_and_events")}
    assert found == {
        ("jms_listener", "Pont.onMessage", None),
        ("jms_listener", "Files.lire", "QUEUE.IN"),
        ("rabbit_listener", "Files.lireRabbit", "a, b"),
    }
    assert [j["symbol"] for j in _entries(root, "scheduled_and_async_jobs")] == ["Export.execute"]


def test_brouillon_sans_route_http_a_des_cas_d_usage_prouves(tmp_path: Path) -> None:
    root = tmp_path / "dedup"
    _write(root, "pom.xml", "<project></project>\n")
    _write(
        root,
        "src/main/java/a/Dedup.java",
        'package a;\npublic class Dedup {\n  @KafkaListener(topics = "#{\'${dedup.topics:}\'.split(\',\')}", groupId = "g")\n'
        "  public void lire(String m) { }\n"
        '  @Scheduled(cron = "0 0 * * * *")\n  public void purger() { }\n}\n',
    )
    res = bootstrap_spec_workspace(root, tmp_path / "out", render_initial_docs=True)
    assert res["rendered"]["valid"] is True, res["rendered"]["errors"]
    draft = json.loads(Path(res["files"]["draft"]).read_text(encoding="utf-8"))
    assert [u["title"] for u in draft["use_cases"]] == ["Réception Kafka : ${dedup.topics}", "Tâche Dedup.purger"]
    assert "0 0 * * * *" in draft["use_cases"][1]["trigger"]
    assert {u["feature"] for u in draft["use_cases"]} == {"FEAT-001"}
    text = (tmp_path / "out" / "02-functional-specifications.md").read_text(encoding="utf-8")
    assert "- **Fonctionnalité liée** : `FEAT-001`\n- **Acteurs** : Planificateur" in text
    assert "| Tâches planifiées | 1 | 1 |" in text


def test_couverture_dotnet_et_openapi(tmp_path: Path) -> None:
    root = _dotnet(tmp_path / "agent")
    res = bootstrap_spec_workspace(root, tmp_path / "out")
    coverage = {c["label"]: (c["found"], c["kept"]) for c in res["coverage"]}
    assert coverage["Routes HTTP"] == (2, 2)
    assert coverage["Opérations WCF"] == (1, 1)
    assert coverage["Tâches planifiées"] == (2, 2)
    assert coverage["Services de fond"] == (1, 1)
    assert any("WeatherForecast" in n for n in res["coverage_notes"])
    # Les routes ASP.NET étaient extraites mais absentes du contrat OpenAPI inféré.
    exported = export_spec_artifacts(output_dir=tmp_path / "out", source_path=root, formats=("openapi",))
    assert "/api/campagnes" in Path(exported["artifacts"]["openapi"]["path"]).read_text(encoding="utf-8")


def _http(route: str, symbol: str = "C.m", service: str = "app") -> dict:
    return {
        "kind": "spring_http",
        "symbol": symbol,
        "path": "C.java",
        "start_line": 1,
        "end_line": 1,
        "service": service,
        "details": {"method": "GET", "route": route},
    }


def test_chaque_domaine_est_servi_avant_le_plafond_et_la_coupe_se_voit() -> None:
    surfaces = {"endpoints": [*(_http(f"/api/a/{i}") for i in range(10)), _http("/api/b"), _http("/api/c")]}
    triggers, _ = collect_triggers(surfaces)
    selected = select_use_cases(group_by_domain(triggers), limit=4)
    assert [t.domain for _, t in selected] == ["a", "a", "b", "c"]
    assert coverage_rows(triggers, selected) == [{"label": "Routes HTTP", "found": 12, "kept": 4}]


def test_domaines_par_route_et_par_service() -> None:
    assert route_domain("/api/v1/orders/{id}", "X.y") == "orders"
    assert route_domain("/api/v2", "X.y") == "v2"
    assert route_domain("/", "CampagnesController.Get") == "Campagnes"
    triggers, _ = collect_triggers({"endpoints": [_http("/health", service="a"), _http("/health", service="b")]})
    assert len(group_by_domain(triggers)) == 2


def test_une_extraction_plafonnee_est_dite(tmp_path: Path) -> None:
    root = _dotnet(tmp_path / "agent")
    res = bootstrap_spec_workspace(root, tmp_path / "out", max_items_per_category=1)
    assert any("plafonnée" in n and "`endpoints`" in n for n in res["coverage_notes"])
