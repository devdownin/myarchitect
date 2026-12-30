"""Routes YARP écrites en C# : chemin relayé, adresse dans le code ou la configuration, adresse calculée signalée."""

from __future__ import annotations

from pathlib import Path

from myarchitec.application_dossier import generate_application_dossiers
from myarchitec.repo_mcp.application_map import build_application_map
from myarchitec.repo_mcp.yarp_code import yarp_routes

WEB = '<Project Sdk="Microsoft.NET.Sdk.Web"><PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>\n'
PROGRAM = """const string Orders = "orders";
var stock = builder.Configuration["Services:Stock"];
builder.Services.AddReverseProxy().LoadFromMemory(
    [
        new RouteConfig { RouteId = "r1", ClusterId = Orders, Match = new RouteMatch { Path = "/orders/{**rest}" } },
        new RouteConfig { RouteId = "r2", ClusterId = "stock", Match = new() { Path = "stock/{**rest}" } }.WithTransformPathRemovePrefix("/stock"),
        new RouteConfig { RouteId = "r3", ClusterId = "bill", Match = new() { Path = "/bill/{**rest}" } }
    ],
    [
        new ClusterConfig { ClusterId = Orders, Destinations = new Dictionary<string, DestinationConfig> {
            { "d1", new DestinationConfig { Address = "http://orders:8080" } } } },
        new ClusterConfig { ClusterId = "stock", Destinations = new Dictionary<string, DestinationConfig> { ["d1"] = new() { Address = stock! } } },
        new ClusterConfig { ClusterId = "bill", Destinations = new Dictionary<string, DestinationConfig> { ["d1"] = new() { Address = Find("bill") } } }
    ]);
// new RouteConfig { RouteId = "vieux", ClusterId = Orders, Match = new() { Path = "/vieux" } }
app.MapForwarder("/images/{id}", "https+http://catalog", "/api/items/{id}/pic");
"""


def _repos(tmp_path: Path) -> Path:
    files = {f"{r}/{r}.csproj": WEB for r in ("gateway", "orders", "stock", "bill", "catalog")}
    files |= {"gateway/Program.cs": PROGRAM, "gateway/appsettings.json": '{ "Services": {\n  "Stock": "http://stock:8080"\n} }\n'}
    for name, body in files.items():
        path = tmp_path / "src" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return tmp_path / "src"


def test_routes_and_addresses_are_paired() -> None:
    assert yarp_routes(PROGRAM.encode()) == [
        {"path": "/orders/{**rest}", "at": 5, "line": 11}, {"path": "/stock/{**rest}", "at": 6, "key": "Services:Stock"},
        {"path": "/bill/{**rest}", "at": 7}, {"path": "/images/{id}", "at": 16, "line": 16}]


def test_a_cluster_that_is_not_read_gives_a_route_without_address() -> None:
    raw = b'var r = new RouteConfig { ClusterId = Name(), Match = new() { Path = "/x" } }; var a = "http://a"; var a = "http://b";\napp.MapForwarder("/y", a);'
    assert yarp_routes(raw) == [{"path": "/x", "at": 1}, {"path": "/y", "at": 2}]


def test_links_say_what_the_gateway_relays(tmp_path: Path) -> None:
    root = _repos(tmp_path)
    links = {x["target"]: x["label"] for x in build_application_map(root)["links"] if x["source"] == "gateway"}
    assert links == {"orders": "relais de `/orders/{**rest}`", "stock": "relais de `/stock/{**rest}`", "catalog": "relais de `/images/{id}`"}
    generate_application_dossiers(root, tmp_path / "out")
    text = next((tmp_path / "out").rglob("application.md")).read_text(encoding="utf-8")
    assert "gateway relaie `/bill/{**rest}` (gateway/Program.cs:7) vers une adresse que son code calcule" in text
