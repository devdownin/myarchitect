"""Tests de non-régression pour le Lot 5 (fidélité terrain E2E & parité Auto-DAT)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from unittest.mock import patch

import yaml

from myarchitec.cli import main as cli_main
from myarchitec.dat.generator import generate_dat
from myarchitec.dat.knowledge_builder import _build_security_posture, build_architecture_knowledge
from myarchitec.dat.models import DAT_GENERATOR_NAME
from myarchitec.dat.template_engine import _format_scalar
from myarchitec.repo_mcp.inventory import FRAMEWORK_PATTERNS
from myarchitec.repo_mcp.kafka_flow import GROUP_THRESHOLD, build_kafka_flow, topic_family
from myarchitec.repo_mcp.kafka_landscape import discover_repositories, landscape_tables
from myarchitec.repo_mcp.topology import discover_project_topology
from myarchitec.report_mcp.calm_exporter import export_calm_architecture
from myarchitec.report_mcp.dossier import build_project_dossier
from myarchitec.report_mcp.html_dashboard import _img_data_uri
from myarchitec.report_mcp.report_generator import _friendly_diagram_title
from myarchitec.report_mcp.spec_bootstrap import build_draft_spec_data
from myarchitec.report_mcp.spec_charts import parse_spec_metrics
from myarchitec.report_mcp.spec_facts import collect_spec_facts
from myarchitec.report_mcp.spec_figures import render_tech_landscape
from myarchitec.report_mcp.spec_exporters import export_inferred_openapi
from myarchitec.report_mcp.spec_renderer import _render_from_spec_data


def _create_dotnet_solution_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "Conformite.sln").write_text(
        "\n".join(
            [
                'Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "WebApi", "WebApi\\WebApi.csproj", "{1}"',
                "EndProject",
                'Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "Business", "Business\\Business.csproj", "{2}"',
                "EndProject",
                'Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "Common", "Common\\Common.csproj", "{3}"',
                "EndProject",
                'Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "BusinessUnitTests", "BusinessUnitTests\\BusinessUnitTests.csproj", "{4}"',
                "EndProject",
            ]
        ),
        encoding="utf-8",
    )
    (root / "WebApi").mkdir()
    (root / "WebApi" / "WebApi.csproj").write_text(
        """<Project Sdk="Microsoft.NET.Sdk.Web">
  <PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup>
  <ItemGroup>
    <PackageReference Include="Confluent.Kafka" Version="2.3.0" />
    <PackageReference Include="Serilog.AspNetCore" Version="8.0.1" />
    <PackageReference Include="StackExchange.Redis" Version="2.7.10" />
    <PackageReference Include="Oracle.EntityFrameworkCore" Version="8.21.121" />
  </ItemGroup>
</Project>""",
        encoding="utf-8",
    )
    (root / "WebApi" / "Program.cs").write_text(
        "var builder = WebApplication.CreateBuilder(args);\n",
        encoding="utf-8",
    )
    (root / "WebApi" / "ConformiteController.cs").write_text(
        """using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;

[ApiController]
[Route("conformite")]
public class ConformiteController : ControllerBase {
    [Authorize(Policy = "Admin")]
    [HttpPost("update")]
    public IActionResult Update() => Ok();

    [Authorize(Policy = "Read")]
    [HttpPost("entree")]
    public IActionResult Entree() => Ok();

    [Authorize(Policy = "Read")]
    [HttpPost("sortie")]
    public IActionResult Sortie() => Ok();
}
""",
        encoding="utf-8",
    )
    (root / "Business").mkdir()
    (root / "Business" / "Business.csproj").write_text(
        """<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup>
  <ItemGroup>
    <PackageReference Include="Serilog" Version="3.1.1" />
  </ItemGroup>
</Project>""",
        encoding="utf-8",
    )
    (root / "Business" / "Rules.cs").write_text("public class Rules {}\n", encoding="utf-8")

    (root / "Common").mkdir()
    (root / "Common" / "Common.csproj").write_text(
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>',
        encoding="utf-8",
    )
    (root / "Common" / "Helper.cs").write_text("public class Helper {}\n", encoding="utf-8")

    (root / "BusinessUnitTests").mkdir()
    (root / "BusinessUnitTests" / "BusinessUnitTests.csproj").write_text(
        '<Project Sdk="Microsoft.NET.Sdk"><ItemGroup><PackageReference Include="xunit" Version="2.6.0" /></ItemGroup></Project>',
        encoding="utf-8",
    )
    (root / "BusinessUnitTests" / "RulesTests.cs").write_text("public class RulesTests {}\n", encoding="utf-8")
    return root


def test_dat_parity_stacks_c4_l3_rbac_and_no_double_punct(tmp_path: Path) -> None:
    """Auto-DAT doit détecter stacks, datastores, brokers, C4 L3 et RBAC [Authorize] sans double ponctuation."""
    repo = _create_dotnet_solution_repo(tmp_path / "conformite-main")
    akm = build_architecture_knowledge(repo)

    assert DAT_GENERATOR_NAME == "Argos Architect Auto-DAT Engine"
    fact_stacks = next(f for f in akm.facts if f.fact_id == "FACT-STACKS")
    assert fact_stacks.value != "Non identifiée"
    assert "ASP.NET Core" in fact_stacks.value or "C#" in fact_stacks.value

    # C4 Niveau 3 présent grâce aux modules non-tests de la solution
    c4_levels = {d.level for d in akm.c4_diagrams}
    assert {"context", "container", "component"} <= c4_levels

    # RBAC / Authorize détecté
    rbac_axis = next(a for a in akm.security.axes if a.axis == "RBAC & permissions")
    assert rbac_axis.qualification.value == "INFERRED"
    assert "Admin" in rbac_axis.summary or "Read" in rbac_axis.summary

    # Aucun topic dupliqué en external_system lorsque Apache Kafka est modélisé en broker
    ctx_diag = next(d for d in akm.c4_diagrams if d.level == "context")
    assert not any(el.name.startswith("Topic ") for el in ctx_diag.elements)

    # Pas de double ponctuation "., " dans les gaps formatés
    joined = _format_scalar(
        ["Supprimer tout secret en dur détecté par SEC-001.", "Documenter le coffre de secrets."],
        raw=False,
        escape_html=False,
    )
    assert ".," not in joined

    out_dir = tmp_path / "dat-out"
    res = generate_dat(repo, output_dir=out_dir)
    dat_md = Path(res["generated_files"]["md"]).read_text(encoding="utf-8")
    assert "Argos Architect Auto-DAT Engine" in dat_md
    assert "FACT-STACKS` | Stacks technologiques détectées | Non identifiée" not in dat_md


def test_security_posture_reads_ci_cd_key_for_sbom() -> None:
    posture = _build_security_posture(
        {"heuristics": []},
        {},
        {"dependencies": [], "ci_cd": [".github/workflows/cyclonedx-sbom.yml"]},
        None,
    )
    sbom_axis = next(a for a in posture.axes if "SBOM" in a.axis)
    assert sbom_axis.qualification.value == "DECLARED"


def test_spec_bootstrap_no_raw_repr_dedup_uc_and_rest_domain_grouping(tmp_path: Path) -> None:
    """Zéro repr() Python dans 02/03, déduplication Kafka+HostedService, filtrage DIExtensions et domaine REST."""
    repo = _create_dotnet_solution_repo(tmp_path / "conformite-main")
    topo = discover_project_topology(repo)

    surfaces_res = {
        "surfaces": {
            "endpoints": [
                {
                    "kind": "aspnet_controller",
                    "symbol": "ConformiteController.Entree",
                    "path": "WebApi/ConformiteController.cs",
                    "start_line": 10,
                    "end_line": 12,
                    "details": {"method": "POST", "route": "/conformite/entree"},
                },
                {
                    "kind": "aspnet_controller",
                    "symbol": "ConformiteController.Sortie",
                    "path": "WebApi/ConformiteController.cs",
                    "start_line": 14,
                    "end_line": 16,
                    "details": {"method": "POST", "route": "/conformite/sortie"},
                },
                {
                    "kind": "aspnet_controller",
                    "symbol": "ConformiteController.Update",
                    "path": "WebApi/ConformiteController.cs",
                    "start_line": 6,
                    "end_line": 8,
                    "details": {"method": "POST", "route": "/conformite/update"},
                },
            ],
            "messaging_and_events": [
                {
                    "kind": "kafka_consumer",
                    "symbol": "EntreeBackgroundService.Consume",
                    "path": "Business/EntreeBackgroundService.cs",
                    "start_line": 20,
                    "end_line": 35,
                    "service": "Business",
                    "details": {
                        "call": "IConsumer.Subscribe",
                        "topic_expression": "ConsumerOptions.Topic",
                        "property_hint": "topic",
                        "calls": [{"symbol": "BaseBackgroundService.CreateConsumer", "path": "Business/Base.cs", "line": 12}],
                    },
                },
                {
                    "kind": "kafka_consumer",
                    "symbol": "RegleBackgroundService.Consume",
                    "path": "Business/RegleBackgroundService.cs",
                    "start_line": 20,
                    "end_line": 35,
                    "service": "Business",
                    "details": {
                        "call": "IConsumer.Subscribe",
                        "topic_expression": "ConsumerOptions.Topic",
                        "property_hint": "topic",
                    },
                },
            ],
            "scheduled_and_async_jobs": [
                {
                    "kind": "dotnet_hosted_service",
                    "symbol": "EntreeBackgroundService",
                    "path": "Business/EntreeBackgroundService.cs",
                    "start_line": 10,
                    "end_line": 15,
                    "details": {
                        "calls": [{"symbol": "EntreeBackgroundService.Process", "path": "Business/EntreeBackgroundService.cs", "line": 40}]
                    },
                },
                {
                    "kind": "dotnet_hosted_service",
                    "symbol": "DIExtensions.AddWorkers",
                    "path": "Business/DIExtensions.cs",
                    "start_line": 5,
                    "end_line": 12,
                    "details": {"call": "AddHostedService"},
                },
            ],
            "data_models": [],
            "security_boundaries": [],
            "business_rules_hints": [
                {
                    "kind": "state_enum",
                    "symbol": "MessageStatus",
                    "path": "Business/Rules.cs",
                    "start_line": 1,
                    "end_line": 1,
                    "details": {"values": ["OK", "DO", "ER"]},
                }
            ],
        },
        "counts": {"endpoints": 3, "messaging_and_events": 2, "scheduled_and_async_jobs": 2},
    }

    draft = build_draft_spec_data(topo, surfaces_res, source_path=repo, facts=collect_spec_facts(repo))
    docs = _render_from_spec_data(draft, audit_data=None)

    # 1. Zéro repr() Python dans 02 et 03
    assert "calls=[{'symbol'" not in docs["03-technical-specifications.md"]
    assert "['OK', 'DO', 'ER']" not in docs["02-functional-specifications.md"]
    assert "OK · DO · ER" in docs["02-functional-specifications.md"]
    assert "\n\n## 5. Interfaces, comportements dégradés" in docs["02-functional-specifications.md"]

    # 2. Pas de DIExtensions en UC et pas de doublon EntreeBackgroundService (job fusionné dans consumer)
    uc_titles = [uc["title"] for uc in draft["use_cases"]]
    assert not any("DIExtensions" in t for t in uc_titles)
    assert sum("EntreeBackgroundService" in t for t in uc_titles) == 1
    assert "Traiter les messages de topic" not in uc_titles

    # 3. Les 3 routes /conformite/* sont regroupées dans un seul domaine "conformite"
    domain_names = [d["domain"] for d in draft["functional_domains"]]
    assert "conformite" in domain_names
    assert "entree" not in domain_names
    assert "sortie" not in domain_names

    # 4. Confiance globale en français et tests détectés (BusinessUnitTests)
    assert "**Confiance globale** : `Moyenne`" in docs["01-project-overview.md"]
    assert draft["build_and_deployment"]["tests"] == "Présents : 1 projet de tests (BusinessUnitTests)."

    # 5. Stack dédupliquée (Serilog une seule fois) avec version extraite du .csproj
    serilog_rows = [s for s in draft["tech_stack"] if s["component"] == "Serilog"]
    assert len(serilog_rows) == 1
    assert serilog_rows[0]["version"] in ("8.0.1 (`Serilog.AspNetCore`)", "3.1.1 (`Serilog`)")


def test_sln_classification_nhibernate_and_calm_filtering(tmp_path: Path) -> None:
    """Une solution .NET avec 1 WebApi + bibliothèques + tests n'est pas un monorepo multi-services."""
    repo = _create_dotnet_solution_repo(tmp_path / "sol")
    topo = discover_project_topology(repo)
    roles = {a["name"]: a["role"] for a in topo["applications"]}
    assert roles["WebApi"] == "service"
    assert roles["Business"] == "library"
    assert roles["Common"] == "library"
    assert roles["BusinessUnitTests"] == "test"
    assert topo["topology"] != "monorepo"

    # CALM ne promeut pas les bibliothèques/tests en services indépendants
    calm_out = tmp_path / "calm.json"
    export_calm_architecture(topo, None, calm_out, project_name="sol")
    calm_data = json.loads(calm_out.read_text(encoding="utf-8"))
    svc_nodes = [n["name"] for n in calm_data["nodes"] if n["node-type"] == "service"]
    assert svc_nodes == ["WebApi"]

    # NHibernate vs Hibernate
    nhib_match = [name for name, _, pat in FRAMEWORK_PATTERNS if pat.search('<PackageReference Include="NHibernate" />')]
    assert "NHibernate" in nhib_match
    assert "Hibernate" not in nhib_match


def test_kafka_numeric_grouping_trailing_dot_and_landscape_discovery(tmp_path: Path) -> None:
    assert GROUP_THRESHOLD <= 20
    assert topic_family("25005050TopicIn") == "num-TopicIn"
    assert topic_family("25021214TopicIn") == "num-TopicIn"

    # Nettoyage du "." final sur consumer_group
    events = [
        {
            "kind": "kafka_consumer_group",
            "service": "svc",
            "path": "App.cs",
            "start_line": 10,
            "details": {"group": "va.peage.backoffice.conformite."},
        },
        {
            "kind": "kafka_consumer",
            "service": "svc",
            "path": "App.cs",
            "start_line": 15,
            "details": {"topic": "orders.in"},
        },
    ]
    graph = build_kafka_flow(events, {}, {}, {}, {})
    assert graph["services"][0]["consumer_groups"][0]["group"] == "va.peage.backoffice.conformite"

    # Découverte récursive sans .git (Domaine/Sous-domaine/Projet)
    nested_root = tmp_path / "gitlab"
    (nested_root / "Backoffice VA" / "ProjA").mkdir(parents=True)
    (nested_root / "Backoffice VA" / "ProjA" / "ProjA.sln").write_text("", encoding="utf-8")
    (nested_root / "Frontal" / "ProjB").mkdir(parents=True)
    (nested_root / "Frontal" / "ProjB" / "pom.xml").write_text("<project/>", encoding="utf-8")
    discovered = discover_repositories(nested_root)
    assert sorted(p.name for p in discovered) == ["ProjA", "ProjB"]

    # Regroupement KL-CONFIG-ONLY dans landscape_tables quand > 5
    fake_landscape = {
        "summary": {
            "repositories": 1,
            "repositories_with_kafka": 1,
            "applications": 1,
            "topics": 8,
            "consumer_groups": 0,
            "unresolved": 0,
            "findings": {"élevée": 0, "moyenne": 1, "info": 8},
        },
        "findings": [
            {"severity": "moyenne", "code": "KL-NO-PRODUCER", "subject": "real.topic", "message": "No prod"},
            *[
                {"severity": "info", "code": "KL-CONFIG-ONLY", "subject": f"t{i}", "message": "Config only"}
                for i in range(8)
            ],
        ],
        "topics": [{"name": f"t{i}", "producers": [], "consumers": [], "repositories": ["repoA"], "status": "seulement configuré", "cross_repository": False} for i in range(8)],
        "consumer_groups": [],
        "applications": [],
        "repositories": [],
        "unresolved": [],
    }
    tables = landscape_tables(fake_landscape)
    _, f_rows = tables["findings"]
    assert len(f_rows) == 2
    assert f_rows[0][1] == "KL-NO-PRODUCER"
    assert f_rows[1][1] == "KL-CONFIG-ONLY"
    assert "8 topic(s)" in f_rows[1][2]


def test_openapi_filters_weatherforecast_and_double_underscore(tmp_path: Path) -> None:
    surfaces_res = {
        "surfaces": {
            "endpoints": [
                {
                    "kind": "aspnet_controller",
                    "symbol": "WeatherForecastController.Get",
                    "path": "WeatherForecastController.cs",
                    "start_line": 10,
                    "end_line": 15,
                    "details": {"method": "GET", "route": "/weatherforecast"},
                },
                {
                    "kind": "aspnet_controller",
                    "symbol": "CampagneController.List",
                    "path": "CampagneController.cs",
                    "start_line": 20,
                    "end_line": 25,
                    "details": {"method": "GET", "route": "/api/campagnes"},
                },
            ]
        }
    }
    out_yaml = tmp_path / "openapi-inferred.yaml"
    export_inferred_openapi(surfaces_res, out_yaml, project_name="tapass")
    parsed = yaml.safe_load(out_yaml.read_text(encoding="utf-8"))
    assert "/weatherforecast" not in parsed["paths"]
    assert parsed["paths"]["/api/campagnes"]["get"]["operationId"] == "get_api_campagnes"


def test_charts_empty_debts_audit_coupling_html_png_opt_and_cli_madr(tmp_path: Path) -> None:
    # 1. parse_spec_metrics injecte les findings d'audit si 03 n'a pas de tableau de risques
    docs = {
        "01-project-overview.md": "# 01 — Vue d'ensemble du projet : Demo\n\n| ID | Application | Rôle | Stack | Emplacement |\n|---|---|---|---|---|\n| APP-01 | WebApi | service | ASP.NET Core | `WebApi.csproj:1` |\n",
        "02-functional-specifications.md": "# 02 — Spécifications fonctionnelles : Demo\n",
        "03-technical-specifications.md": "# 03 — Spécifications techniques : Demo\n\n| Composant | Version | Rôle | Preuve |\n|---|---|---|---|\n| ASP.NET Core | net8.0 | Framework | `WebApi.csproj:1` |\n",
    }
    m_empty = parse_spec_metrics(docs, traceability=None, audit_data=None)
    assert m_empty["risks"] == []
    out_empty = tmp_path / "tech-empty.png"
    assert render_tech_landscape(m_empty, out_empty) == out_empty
    assert out_empty.is_file() and out_empty.stat().st_size > 1000

    m_with_audit = parse_spec_metrics(
        docs,
        traceability=None,
        audit_data={"findings": [{"finding_id": "F-001", "severity": "high", "title": "Actuator", "impact": "Exposure"}]},
    )
    assert len(m_with_audit["risks"]) == 1
    out_with = tmp_path / "tech-with.png"
    assert render_tech_landscape(m_with_audit, out_with) == out_with

    # 2. Titre convivial pour kafka-flow-detail
    assert _friendly_diagram_title("kafka-flow-detail") == "Flux Kafka détaillé (tous les topics)"

    # 3. _img_data_uri réduit une très grande image PNG en mémoire sans altérer le fichier disque
    from PIL import Image

    big_png = tmp_path / "big.png"
    img = Image.new("RGB", (3200, 2400), color=(240, 244, 250))
    # Ajouter du bruit léger pour dépasser 250 KB
    px = img.load()
    for y in range(0, 2400, 3):
        for x in range(0, 3200, 3):
            px[x, y] = ((x * 7) % 255, (y * 13) % 255, ((x + y) * 3) % 255)
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=0)
    big_png.write_bytes(buf.getvalue())
    orig_size = big_png.stat().st_size
    assert orig_size > 250_000
    uri = _img_data_uri(big_png)
    assert uri is not None and uri.startswith("data:image/png;base64,")
    assert len(uri) < orig_size  # base64 optimisé nettement inférieur au PNG brut
    assert big_png.stat().st_size == orig_size  # fichier sur disque intact

    # 4. dossier-index.md différencie les 3 libellés 01/02/03
    specs_dir = tmp_path / "dossier_out" / "specs"
    specs_dir.mkdir(parents=True)
    for fn, txt in docs.items():
        (specs_dir / fn).write_text(txt, encoding="utf-8")
    (specs_dir / "spec-traceability.json").write_text(
        json.dumps({"citations_total": 1, "citations_verified": 1, "citations": []}),
        encoding="utf-8",
    )
    res_dos = build_project_dossier(
        output_dir=tmp_path / "dossier_out",
        specs_dir=specs_dir,
        strict_cross_validation=False,
    )
    idx_txt = Path(res_dos["index_path"]).read_text(encoding="utf-8")
    assert "**Vue d'ensemble (01) :**" in idx_txt
    assert "**Spécifications fonctionnelles (02) :**" in idx_txt
    assert "**Spécifications techniques (03) :**" in idx_txt
    assert "**Document source :**" not in idx_txt

    # 5. CLI spec-export accepte --formats madr
    with patch("myarchitec.cli.export_spec_artifacts") as mock_exp:
        mock_exp.return_value = {"project_name": "demo", "formats": ["madr"], "output_dir": str(tmp_path), "artifacts": {}}
        rc = cli_main(["spec-export", str(tmp_path), "--out", str(tmp_path / "exp"), "--formats", "madr"])
        assert rc == 0
        assert mock_exp.call_args.kwargs["formats"] == ["madr"]
