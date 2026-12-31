"""Les vues d'architecture disent ce que le dépôt déclare : AppHost Aspire, liens entre blocs, charte Helm, santé, ordre des appels."""

from __future__ import annotations

from pathlib import Path

import pytest

from myarchitec.dat.declared_views import disabled_engines, identity_provider, undeployed
from myarchitec.dat.knowledge_builder import build_architecture_knowledge
from myarchitec.dat.models import RuntimeTopology, RuntimeWorkload
from myarchitec.dex.facts import collect_facts
from myarchitec.dex.inputs import DexInput
from myarchitec.dex.quality import build_profile
from myarchitec.repo_mcp.architecture import build_architecture_map
from myarchitec.repo_mcp.aspire import databases, project_links, read_app_host
from myarchitec.repo_mcp.block_links import extract_block_links, named_root
from myarchitec.repo_mcp.csharp_env import development_only
from myarchitec.repo_mcp.metrics import extract_metrics
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces
from myarchitec.repo_mcp.topology import discover_project_topology
from myarchitec.report_mcp.eol_findings import std034_status, unfixed_versions

WEB = '<Project Sdk="Microsoft.NET.Sdk.Web"><PropertyGroup><TargetFramework>net10.0</TargetFramework></PropertyGroup>{}</Project>'
NPGSQL = '<ItemGroup><PackageReference Include="Npgsql.EntityFrameworkCore.PostgreSQL" Version="10.0.0" /></ItemGroup>'
HOST = """var builder = DistributedApplication.CreateBuilder(args);
builder.AddAzureContainerAppEnvironment("aca");
var postgres = builder.AddPostgres("postgres");
var ordersDb = postgres.AddDatabase("ordersdb");
var stockDb = postgres.AddDatabase("stockdb");
var identity = builder.AddProject<Projects.Identity_API>("identity-api").WithExternalHttpEndpoints();
var identityUrl = identity.GetEndpoint("https");
var stock = builder.AddProject<Projects.Stock_API>("stock-api").WithReference(stockDb);
var orders = builder.AddProject<Projects.Orders_API>("orders-api").WithReference(ordersDb).WithReference(stock)
    .WithEnvironment("Identity__Url", identityUrl);
builder.AddProject<Projects.Orders_Worker>("orders-worker").WithReference(ordersDb);
builder.Build().Run();
"""
DEFAULTS = """public static class Extensions
{
    public static WebApplication MapDefaults(this WebApplication app)
    {
        if (app.Environment.IsDevelopment())
        {
            app.MapHealthChecks("/health");
        }
        return app;
    }
}
"""


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    program = "var app = WebApplication.CreateBuilder(args).Build(); app.MapDefaults(); app.Run();\n"
    context = "public class {0}Context : DbContext {{ public DbSet<{0}> {0}s {{ get; set; }} }}\npublic class {0} {{ public int Id {{ get; set; }} }}\n"
    ref = '<ItemGroup><ProjectReference Include="../Defaults/Defaults.csproj" /></ItemGroup>'
    projects = ("AppHost", "Defaults", "Identity.API", "Stock.API", "Orders.API", "Orders.Worker")
    return _write(tmp_path / "shop", {
        "shop.slnx": "<Solution>" + "".join(f'<Project Path="src/{p}/{p}.csproj" />' for p in projects) + "</Solution>",
        "src/AppHost/AppHost.csproj": '<Project Sdk="Microsoft.NET.Sdk"><Sdk Name="Aspire.AppHost.Sdk" Version="13.0.0" /><PropertyGroup><OutputType>Exe</OutputType>'
                                      '<IsAspireHost>true</IsAspireHost><TargetFramework>net10.0</TargetFramework></PropertyGroup></Project>',
        "src/AppHost/Program.cs": HOST,
        "src/Defaults/Defaults.csproj": '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net10.0</TargetFramework></PropertyGroup></Project>',
        "src/Defaults/Extensions.cs": DEFAULTS,
        "src/Identity.API/Identity.API.csproj": WEB.format(ref), "src/Identity.API/Program.cs": program,
        "src/Stock.API/Stock.API.csproj": WEB.format(NPGSQL + ref), "src/Stock.API/Program.cs": program, "src/Stock.API/Data.cs": context.format("Item"),
        "src/Orders.API/Orders.API.csproj": WEB.format(NPGSQL + ref), "src/Orders.API/Program.cs": program, "src/Orders.API/Data.cs": context.format("Order"),
        "src/Orders.Worker/Orders.Worker.csproj": WEB.format(NPGSQL + ref), "src/Orders.Worker/Program.cs": program, "src/Orders.Worker/Data.cs": context.format("Order"),
    })


def test_apphost_donne_bases_liens_et_hebergement(shop: Path) -> None:
    apps = discover_project_topology(shop)["applications"]
    host = read_app_host(shop, apps)
    assert host and host["path"] == "src/AppHost/Program.cs" and [h["target"] for h in host["hosting"]] == ["Azure Container Apps"]
    assert {d["name"]: d["users"] for d in databases(host)} == {"ordersdb": ["Orders.API", "Orders.Worker"], "stockdb": ["Stock.API"]}
    links = {(x["source"], x["target"]): x["auth"] for x in project_links(host)}
    assert links == {("Orders.API", "Stock.API"): False, ("Orders.API", "Identity.API"): True}
    assert {(x["source"], x["target"]) for x in extract_block_links(shop, apps)} == set(links)
    assert read_app_host(shop / "src" / "Stock.API", []) is None


def test_dat_dessine_les_bases_nommees_et_aucune_boite_supposee(shop: Path) -> None:
    model = build_architecture_knowledge(shop)
    model = model[0] if isinstance(model, tuple) else model
    by_level = {d.level: d for d in model.c4_diagrams}
    names = {e.id: e.name for e in by_level["container"].elements}
    drawn = {(names[r.source_id], names[r.target_id]) for r in by_level["container"].relations}
    assert {("Orders.API", "ordersdb"), ("Orders.Worker", "ordersdb"), ("Stock.API", "stockdb"), ("Orders.API", "Identity.API")} <= drawn
    assert "PostgreSQL" not in names.values() and "AppHost" not in names.values()
    context = " ".join(e.name for e in by_level["context"].elements)
    assert "Passerelle Ingress" not in context and "à nommer" not in context
    assert any("Identity.API" in n for n in by_level["context"].notes)
    axes = {a.axis: a for a in model.security.axes}
    assert "`Orders.API` reçoit l'adresse de `Identity.API`" in axes["Authentification interservices"].summary
    assert "0 exposition" not in axes["Chiffrement au repos et en transit"].summary


def test_dex_lit_l_hebergement_et_la_sante_de_developpement(shop: Path) -> None:
    f = collect_facts(shop)
    assert not f["workloads"]  # un AppHost n'est pas un manifeste : ni sonde ni instance à en déduire
    assert build_profile(DexInput(), f)["hosting_labels"] == ["Azure Container Apps (`src/AppHost/Program.cs:2`)"]
    assert [(h["path"], h["development_only"]) for h in f["health"]] == [("/health", True)]
    assert {(s["service"], s["name"]) for s in f["service_stores"]} == {
        ("Orders.API", "ordersdb (PostgreSQL)"), ("Orders.Worker", "ordersdb (PostgreSQL)"), ("Stock.API", "stockdb (PostgreSQL)")}
    seen = {a["name"]: a["observability"] for a in extract_metrics(shop)["applications"]}["Orders.API"]
    assert seen["health"] is None and seen["health_development"] == "src/Defaults/Extensions.cs:7"


@pytest.mark.parametrize(("condition", "only"), [
    ("app.Environment.IsDevelopment()", True), ("!app.Environment.IsDevelopment()", False), ("app.Environment.IsDevelopment() || open", False),
    ("env.IsDevelopment() == false", False), ("open", False)])
def test_condition_de_developpement(condition: str, only: bool) -> None:
    text = f'if ({condition})\n{{\n    // }}\n    log("}}");\n    app.MapHealthChecks("/health");\n}}\napp.MapHealthChecks("/live");\n'
    assert development_only(text, text.index("MapHealth")) is only
    assert not development_only(text, text.rindex("MapHealth"))


def test_l_enveloppe_d_une_commande_passe_avant_son_traitement(tmp_path: Path) -> None:
    root = _write(tmp_path, {
        "Api.csproj": WEB.format(""),
        "OrdersController.cs": """[ApiController]
[Route("orders")]
public class OrdersController : ControllerBase
{
    private readonly IMediator _mediator;
    [HttpPost]
    public async Task<bool> Create(CreateOrder order)
    {
        var request = new Wrapped<CreateOrder, bool>(order);
        return await _mediator.Send(request);
    }
}
""",
        "Wrapped.cs": """public class Wrapped<T, R> : IRequest<R> { }
public class WrappedHandler<T, R> : IRequestHandler<Wrapped<T, R>, R>
{
    private readonly IRequests _requests;
    private readonly IMediator _mediator;
    public async Task<R> Handle(Wrapped<T, R> message)
    {
        if (await _requests.Exists(message)) return default;
        switch (message) { case CancelOrder: break; }
        return await _mediator.Send(message.Command);
    }
}
public interface IRequests { Task<bool> Exists(object message); }
""",
        "Orders.cs": """public class CreateOrder : IRequest<bool> { }
public class CancelOrder : IRequest<bool> { }
public class CreateOrderHandler : IRequestHandler<CreateOrder, bool>
{
    private readonly IOrders _orders;
    public async Task<bool> Handle(CreateOrder message) { await _orders.Save(message); return true; }
}
public class CancelOrderHandler : IRequestHandler<CancelOrder, bool>
{
    public async Task<bool> Handle(CancelOrder message) { return true; }
}
public interface IOrders { Task Save(CreateOrder order); }
"""})
    endpoint = next(e for e in extract_specification_surfaces(root)["surfaces"]["endpoints"] if e["symbol"] == "OrdersController.Create")
    assert [(c["from"], c["symbol"]) for c in endpoint["details"]["calls"]] == [
        ("OrdersController.Create", "WrappedHandler.Handle"), ("WrappedHandler.Handle", "IRequests.Exists"),
        ("WrappedHandler.Handle", "CreateOrderHandler.Handle"), ("CreateOrderHandler.Handle", "IOrders.Save")]


def test_std034_nomme_la_version_non_fixee(tmp_path: Path) -> None:
    eol = {"catalog_version": "2026.12", "items": [{"req_id": "STD-034", "status": "supported", "technology": "Java", "version": "21"}]}
    assert std034_status(eol)[0] == "compliant"
    root = _write(tmp_path, {"docker-compose.yml": "services:\n  db:\n    image: mysql:latest\n"})
    unfixed = unfixed_versions(root)
    assert unfixed and unfixed[0].startswith("MySQL non figée")
    status, why = std034_status(eol, unfixed)
    assert status == "not_verifiable" and "MySQL non figée (docker-compose.yml" in why
    assert unfixed_versions(None) == []


def test_bloc_que_la_charte_ne_lance_pas(tmp_path: Path) -> None:
    def load(name: str) -> RuntimeWorkload:
        return RuntimeWorkload(name=name, kind="Deployment", platform="helm", images=[f"registry/{name}:1"], evidence="chart/templates/d.yaml:3")

    blocks = [{"name": n, "kind": "service", "path": n} for n in ("orders", "stock", "assistant")]
    gone = undeployed(RuntimeTopology(workloads=[load("orders"), load("stock")]), blocks)
    assert gone["names"] == ["assistant"] and gone["evidence"] == "chart/templates/d.yaml:3"
    assert undeployed(RuntimeTopology(workloads=[load("orders")]), blocks) == {}  # un seul bloc décrit ne dit rien des autres
    _write(tmp_path, {"chart/Chart.yaml": "name: shop\n", "chart/values.yaml": "mysql:\n  # locale\n  enabled: false\nredis:\n  enabled: true\n"})
    assert disabled_engines(tmp_path) == {"MySQL": "chart/values.yaml:3"}


def test_fournisseur_d_identite_seulement_s_il_est_lu() -> None:
    assert identity_provider([], [], [], None) == (None, None)
    assert identity_provider([], [], [{"name": "Microsoft.AspNetCore.Authentication.JwtBearer"}], None)[1] == ("Fournisseur d'identité, à nommer", "TO_CONFIRM")
    assert identity_provider([], [{"key": "Jwt__Authority", "host": "login.example.org"}], [], None)[1] == ("login.example.org", "DECLARED")


def test_racine_nommee_comme_le_projet_et_ecran_relie(tmp_path: Path) -> None:
    root = tmp_path / "src"
    root.mkdir()
    apps = [{"name": "src", "path": ".", "role": "backend"}, {"name": "ui", "path": "web", "role": "frontend"}]
    _write(root, {"web/src/app.ts": "export const load = () => fetch('/api/orders');\n"})
    named = named_root(root, apps, "shop")
    assert [a["name"] for a in named] == ["shop", "ui"]
    assert [(x["source"], x["target"], x["path"], x["line"]) for x in extract_block_links(root, named)] == [("ui", "shop", "web/src/app.ts", 1)]
    assert named_root(tmp_path, apps, "shop")[0]["name"] == "src"


def test_schema_de_l_audit_sans_pom_parent_ni_pilote_inutilise(tmp_path: Path) -> None:
    pom = "<project><modelVersion>4.0.0</modelVersion>{}<groupId>x</groupId><artifactId>{}</artifactId><version>1</version>{}</project>"
    driver = "<dependencies><dependency><groupId>com.mysql</groupId><artifactId>mysql-connector-j</artifactId></dependency></dependencies>"
    parent = "<parent><groupId>x</groupId><artifactId>shop-parent</artifactId><version>1</version></parent>"
    root = _write(tmp_path / "shop", {
        "pom.xml": pom.format("", "shop-parent", "<packaging>pom</packaging><modules><module>orders</module><module>chat</module></modules>"),
        "orders/pom.xml": pom.format(parent, "orders", driver), "chat/pom.xml": pom.format(parent, "chat", driver),
        "orders/src/main/java/x/OrderRepository.java": "package x;\nimport org.springframework.data.jpa.repository.JpaRepository;\n"
                                                       "public interface OrderRepository extends JpaRepository<Order, Long> {}\n",
        "chat/src/main/java/x/Chat.java": "package x;\npublic class Chat {}\n"})
    build_architecture_map(root, output_dir=tmp_path / "out")
    drawn = (tmp_path / "out" / "evidence" / "diagrams" / "containers.mmd").read_text(encoding="utf-8")
    assert "shop-parent" not in drawn and "orders -.-> ds_MySQL" in drawn and "chat -.-> ds_MySQL" not in drawn and "chat --> ds_MySQL" not in drawn
