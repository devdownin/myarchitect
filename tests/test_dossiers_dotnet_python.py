"""Un système .NET et un projet FastAPI : ce que les quatre dossiers en disent doit être ce que le code dit."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from myarchitec.common.french import count, settle_plurals
from myarchitec.daa.generator import generate_daa
from myarchitec.daa.supervision import _names_action, _slug, _treatment
from myarchitec.dat.generator import generate_dat
from myarchitec.dex import generate_dex
from myarchitec.repo_mcp.csharp_events import extract_csharp_events
from myarchitec.repo_mcp.data_model import extract_data_model
from myarchitec.repo_mcp.orm_tables import python_tables
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces
from myarchitec.repo_mcp.topology import discover_project_topology

_WEB = '<Project Sdk="Microsoft.NET.Sdk.Web"><PropertyGroup><TargetFramework>net10.0</TargetFramework></PropertyGroup><ItemGroup>{}</ItemGroup></Project>'
_LIB = '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net10.0</TargetFramework></PropertyGroup><ItemGroup>{}</ItemGroup></Project>'
_DOTNET = {
    "Shop.slnx": '<Solution><Project Path="src/Shop.AppHost/Shop.AppHost.csproj" /><Project Path="src/Orders.API/Orders.API.csproj" />'
                 '<Project Path="src/Orders.Domain/Orders.Domain.csproj" /><Project Path="src/Billing/Billing.csproj" />'
                 '<Project Path="tests/Orders.UnitTests/Orders.UnitTests.csproj" /></Solution>',
    "src/Shop.AppHost/Shop.AppHost.csproj": '<Project Sdk="Aspire.AppHost.Sdk/13.0.0"><PropertyGroup><IsAspireHost>true</IsAspireHost></PropertyGroup>'
                                            '<ItemGroup><ProjectReference Include="../Orders.API/Orders.API.csproj" /></ItemGroup></Project>',
    "src/Shop.AppHost/Program.cs": 'var b = DistributedApplication.CreateBuilder(args);\nb.AddProject<Projects.Orders_API>("orders");\n',
    "src/Orders.API/Orders.API.csproj": _WEB.format('<PackageReference Include="Npgsql.EntityFrameworkCore.PostgreSQL" Version="10.0.0" />'
                                                    '<PackageReference Include="RabbitMQ.Client" Version="7.0.0" />'
                                                    '<ProjectReference Include="../Orders.Domain/Orders.Domain.csproj" />'),
    "src/Orders.API/Program.cs": "var app = builder.Build();\napp.MapOrders();\napp.Run();\n",
    "src/Orders.API/OrdersApi.cs": """namespace Orders.API;
public static class OrdersApi
{
    public static void MapOrders(this IEndpointRouteBuilder app)
    {
        var api = app.MapGroup("/api/orders").RequireAuthorization();
        api.MapGet("/", ListAsync);
        api.MapPost("/", CreateAsync);
        api.MapPut("/cancel", CancelAsync);
        api.MapGet("/ping", () => "ok");
    }
    public static async Task<List<Order>> ListAsync(OrdersContext context) => await context.Orders.ToListAsync();
    public static async Task CreateAsync(Order order, OrdersContext context, IEventBus bus)
    {
        context.Orders.Add(order);
        await bus.PublishAsync(new OrderPlacedIntegrationEvent(order.Id));
    }
    public static async Task CancelAsync(int id, OrdersContext context) => await context.Orders.FindAsync(id);
}
""",
    "src/Orders.API/OrdersContext.cs": """namespace Orders.API;
public class OrdersContext : DbContext
{
    public DbSet<Order> Orders { get; set; }
    public DbSet<Buyer> Buyers { get; set; }
    protected override void OnModelCreating(ModelBuilder builder)
    {
        builder.Entity<Order>().HasOne(o => o.Buyer).WithMany().HasForeignKey(o => o.BuyerId);
    }
}
""",
    "src/Orders.Domain/Orders.Domain.csproj": _LIB.format(""),
    "src/Orders.Domain/Order.cs": "namespace Orders.Domain;\npublic class Order\n{\n    public int Id { get; set; }\n    public int? BuyerId { get; private set; }\n"
                                  "    public Buyer Buyer { get; }\n    public Buyer Guest { get; }\n}\npublic class Buyer\n{\n    public int Id { get; set; }\n}\n",
    "src/Billing/Billing.csproj": _WEB.format('<PackageReference Include="RabbitMQ.Client" Version="7.0.0" />'),
    "src/Billing/Program.cs": "var app = builder.Build();\napp.Run();\n",
    "src/Billing/BasketService.cs": "namespace Billing;\npublic class BasketService : Basket.BasketBase\n{\n"
                                    "    public override Task<Reply> GetBasket(Request request, ServerCallContext context) => null;\n"
                                    "    public override Task<Reply> DropBasket(Request request, ServerCallContext context) => null;\n}\n",
    "src/Billing/OrderPlacedIntegrationEventHandler.cs": "namespace Billing;\npublic class OrderPlacedIntegrationEventHandler(ILogger logger)\n"
                                                         "    : IIntegrationEventHandler<OrderPlacedIntegrationEvent>\n{\n"
                                                         "    public async Task Handle(OrderPlacedIntegrationEvent @event) { }\n}\n",
    "tests/Orders.UnitTests/Orders.UnitTests.csproj": _LIB.format('<PackageReference Include="xunit" Version="2.9.0" />'
                                                                  '<ProjectReference Include="../../src/Orders.API/Orders.API.csproj" />'),
    "tests/Orders.UnitTests/OrderTests.cs": "public class OrderTests { [Fact] public void Ok() { } }\n",
}
_PYTHON = {
    "pyproject.toml": '[project]\nname = "library"\nversion = "1.0"\ndependencies = ["fastapi==0.120.0", "sqlmodel==0.0.24", "psycopg==3.2.0"]\n',
    "app/main.py": "from fastapi import FastAPI\nfrom app.books import router\napp = FastAPI()\napp.include_router(router, prefix='/api/v1')\n",
    "app/books.py": "from fastapi import APIRouter, Depends\nfrom app.mailer import send\nfrom app.models import Book\nrouter = APIRouter(prefix='/books')\n\n"
                    "@router.get('/')\ndef read_books():\n    return []\n\n@router.post('/reset-password/')\ndef reset():\n    return send()\n",
    "app/mailer.py": "def send():\n    return None\n",
    "app/models.py": "from sqlmodel import SQLModel\n\nclass BookBase(SQLModel):\n    title: str\n\nclass Book(BookBase, table=True):\n    id: int\n",
}


def _write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


@pytest.fixture(scope="module")
def shop(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _write(tmp_path_factory.mktemp("net") / "shop", _DOTNET)


@pytest.fixture(scope="module")
def library(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _write(tmp_path_factory.mktemp("py") / "library", _PYTHON)


@pytest.fixture(scope="module")
def daa(shop: Path, tmp_path_factory: pytest.TempPathFactory) -> str:
    out = tmp_path_factory.mktemp("daa")
    generate_daa(shop, out)
    return (out / "daa.md").read_text(encoding="utf-8")


def test_les_projets_sont_ranges_d_apres_leur_usage(shop: Path) -> None:
    roles = {a["name"]: a["role"] for a in discover_project_topology(shop)["applications"]}
    assert roles == {"Shop.AppHost": "orchestrator", "Orders.API": "service", "Orders.Domain": "library", "Billing": "service", "Orders.UnitTests": "test"}


def test_routes_minimales_avec_prefixe_traitement_et_acces(shop: Path) -> None:
    endpoints = {(e["details"]["method"], e["details"]["route"]): e for e in extract_specification_surfaces(shop)["surfaces"]["endpoints"]}
    create = endpoints["POST", "/api/orders"]
    assert create["symbol"] == "OrdersApi.CreateAsync" and "Order" in create["details"]["entities"]
    assert endpoints["PUT", "/api/orders/cancel"]["details"]["access"]["rule"]
    assert {r for m, r in endpoints if m.upper() == "GRPC"} == {"/Basket/GetBasket", "/Basket/DropBasket"}


def test_routes_fastapi_montees_dans_un_autre_fichier(library: Path) -> None:
    endpoints = extract_specification_surfaces(library)["surfaces"]["endpoints"]
    assert {(e["details"]["method"], e["details"]["route"], e["symbol"]) for e in endpoints} == {
        ("GET", "/api/v1/books/", "books.read_books"), ("POST", "/api/v1/books/reset-password/", "books.reset")}


def test_une_navigation_en_lecture_seule_compte_si_elle_est_configuree(shop: Path) -> None:
    order = next(e for e in extract_data_model(shop)["entities"] if e["name"] == "Order")
    assert [(r["field"], r["target_name"], r["cardinality"]) for r in order["relations"]] == [("Buyer", "Buyer", "N-1")]


@pytest.mark.parametrize(("code", "expected"), [
    ("class A : IConsumer<OrderPaid>\n{\n  public Task Consume(ConsumeContext<OrderPaid> c) => c.Publish(new Shipped(1));\n}",
     [("dotnet_event_consumer", "OrderPaid", "A.Consume"), ("dotnet_event_producer", "Shipped", "A")]),
    ("class B : IHandleMessages<Placed>\n{\n  public async Task Handle(Placed m, IMessageHandlerContext context) { await context.Send(new Bill()); }\n}",
     [("dotnet_event_consumer", "Placed", "B.Handle"), ("dotnet_event_producer", "Bill", "B")]),
    # Dans le même processus (MediatR), en commentaire, ou sans rien envoyer : ce n'est pas un échange.
    ("class C(IBus bus, IMediator mediator)\n{\n  Task A() => mediator.Publish(new Local());\n  // bus.Publish(new Old());\n}", []),
    ("class D { object M() => new OrderIntegrationEvent(1); }", []),
    ("class E : INotificationHandler<Local> { }", []),
])
def test_evenements_d_un_bus_dotnet(code: str, expected: list[tuple[str, str, str]]) -> None:
    assert [(e["kind"], e["details"]["event"], e["symbol"]) for e in extract_csharp_events(code, "F", "F.cs")] == expected


def test_le_daa_compte_ce_que_le_code_montre(daa: str) -> None:
    assert "3 composants, 4 points d'entrée HTTP et 2 méthodes gRPC, 2 entités, 1 relation" in daa
    assert "Shop.AppHost" not in daa.split("## 3.")[0], "le lancement local n'est pas un composant livré"
    assert "| `Orders.API` | 0 | 1 |" in daa, "un projet de test n'est pas un utilisateur"
    assert "| **Basket** | 2 | 1 |" in daa, "GetBasket ne modifie rien"
    assert "| gRPC | `/Basket/GetBasket` |" in daa and "| GET | `/api/orders/ping` | `OrdersApi` (fonction anonyme) |" in daa
    assert "| `OrderPlacedIntegrationEvent` | `Orders.API` | `Billing` |" in daa
    assert "orders.api.orders.cancel" in daa and "`cancel` sont modifiés" not in daa
    assert "(s)" not in daa and "dotnet_" not in daa


def test_un_modele_python_est_lu_avec_ses_colonnes(library: Path, tmp_path: Path) -> None:
    assert [(t["name"], t["orm"], t["line"]) for t in python_tables(library)] == [("Book", "SQLModel", 6)]
    generate_daa(library, tmp_path)
    text = (tmp_path / "daa.md").read_text(encoding="utf-8")
    assert "1 entité" in text and "sans ses colonnes" not in text and "0 composant" not in text
    assert "| **Book** | `book` |" in text and "`app/models.py:6`" in text
    assert "### `POST /api/v1/books/reset-password/`" in text, "le masquage des secrets ne doit pas avaler un titre"


def test_dat_et_dex_parlent_francais_et_separent_les_services(shop: Path, tmp_path: Path) -> None:
    generate_dat(shop, tmp_path / "dat")
    generate_dex(shop, tmp_path / "dex")
    dat = (tmp_path / "dat" / "dat.md").read_text(encoding="utf-8")
    dex = next((tmp_path / "dex").glob("*.md")).read_text(encoding="utf-8")
    row = next(x for x in dat.splitlines() if x.startswith("| `Orders.API`"))
    assert "4 routes HTTP" in row and "publie 1 événement" in row
    assert "traite 1 message" in next(x for x in dat.splitlines() if x.startswith("| `Billing`")).lower()
    assert "PostgreSQL" in dex
    for text in (dat, dex):
        assert "(s)" not in text and "dotnet_hosted_service" not in text


def test_le_dex_cache_les_secrets_mais_pas_les_durees(tmp_path: Path) -> None:
    from myarchitec.dex.facts import is_sensitive

    assert is_sensitive("DATABASE_URL") and is_sensitive("DB_PASSWORD")
    assert not is_sensitive("ACCESS_TOKEN_EXPIRE_MINUTES")


def test_accords() -> None:
    assert [count(n, "route") for n in (0, 1, 2)] == ["0 route", "1 route", "2 routes"]
    assert settle_plurals("1 fichier(s) lu(s), 3 écart(s) ; `f(s)` reste.") == "1 fichier lu, 3 écarts ; `f(s)` reste."


def test_noms_de_metriques() -> None:
    assert [_slug(x) for x in ("RabbitMQEventBus", "eShop", "Ordering.API", "customers-service")] == [
        "rabbit.mq.event.bus", "eshop", "ordering.api", "customers.service"]
    assert [_treatment(x) for x in ("OrderListener.onMessage (orders)", "Reports.sendReport", "GraceHostedService")] == ["Order", "sendReport", "Grace"]
    assert _names_action(["orders", "cancel"], "PUT") and _names_action(["orders", "{id}", "cancel"], "POST")
    assert not _names_action(["users", "me"], "PATCH") and not _names_action(["owners", "{id}", "pet"], "PUT")


def test_l_evenement_dotnet_devient_un_cas_d_usage(shop: Path, tmp_path: Path) -> None:
    from myarchitec.report_mcp.spec_bootstrap import bootstrap_spec_workspace

    res = bootstrap_spec_workspace(source_path=shop, output_dir=tmp_path, render_initial_docs=False)
    draft = json.loads(Path(res["files"]["draft"]).read_text(encoding="utf-8"))
    uc = next(u for u in draft["use_cases"] if "OrderPlacedIntegrationEvent" in u["title"])
    assert "Kafka" not in json.dumps(uc, ensure_ascii=False) and "topic" not in json.dumps(uc, ensure_ascii=False)
    assert "Shop.AppHost" not in {a["name"] for a in draft["applications"]}
