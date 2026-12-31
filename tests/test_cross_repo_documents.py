"""Documents transverses : échanges .NET et Java reconnus entre dépôts, et ce que le dossier en dit."""

from __future__ import annotations

from pathlib import Path

import pytest

from myarchitec.application_dossier import generate_application_dossiers
from myarchitec.repo_mcp.application_map import build_application_map
from myarchitec.repo_mcp.kafka_landscape import extract_kafka_landscape, render_landscape_markdown
from myarchitec.repo_mcp.service_links import gateway_paths
from myarchitec.repo_mcp.system_landscape import extract_system_landscape

WEB = '<Project Sdk="Microsoft.NET.Sdk.Web"><PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>\n'
LIB = '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>\n'

YARP = """{ "ReverseProxy": {
  "Routes": { "basket": { "ClusterId": "basket", "Match": { "Path": "/basket/{**rest}" } } },
  "Clusters": { "basket": { "Destinations": { "d1": {
      "Address": "http://basket.api:8080" } } } } } }
"""


def _write(root: Path, files: dict[str, str]) -> Path:
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return root


def _links(root: Path) -> dict[tuple[str, str, str], dict]:
    return {(x["source"], x["target"], x["kind"]): x for x in build_application_map(root)["links"]}


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    """Quatre dépôts .NET : passerelle YARP, panier, remise en gRPC, commandes par MassTransit."""
    return _write(tmp_path / "shop", {
        **{f"{r}/.git/HEAD": "ref: refs/heads/main\n" for r in ("Gateway", "Basket", "Discount", "Ordering")},
        "Gateway/Gateway.csproj": WEB, "Gateway/appsettings.json": YARP,
        "Basket/Basket.API/Basket.API.csproj": WEB,
        "Basket/Basket.API/appsettings.json": '{ "GrpcSettings": { "DiscountUrl": "https://localhost:5052" } }\n',
        "Basket/Basket.API/Program.cs": "builder.Services.AddGrpcClient<DiscountProto.DiscountProtoClient>(o => { });\n",
        "Basket/Basket.API/Checkout.cs": "using MassTransit;\nnamespace Basket;\nclass Checkout(IPublishEndpoint bus) {\n  async Task Run(Dto dto) {\n"
                                         "    var paid = dto.Adapt<BasketPaid>();\n    await bus.Publish(paid, token);\n    await mediator.Publish(new BasketClosed());\n  }\n}\n",
        "Discount/Discount.Grpc/Discount.Grpc.csproj": WEB,
        "Discount/Discount.Grpc/Properties/launchSettings.json": '{ "profiles": { "https": { "applicationUrl": "http://localhost:5002;https://localhost:5052" } } }\n',
        "Discount/Discount.Grpc/DiscountService.cs": "public class DiscountService : DiscountProto.DiscountProtoBase { }\n",
        "Ordering/Ordering.API/Ordering.API.csproj": WEB, "Ordering/Ordering.Domain/Ordering.Domain.csproj": LIB,
        "Ordering/Ordering.API/PaidHandler.cs": "using MassTransit;\npublic class PaidHandler : IConsumer<BasketPaid>, IConsumer<BasketClosed> { }\n",
    })


def test_dotnet_exchanges_are_linked_on_both_sides(shop: Path) -> None:
    links = _links(shop)
    assert set(links) == {("Gateway", "Basket", "http"), ("Basket", "Discount", "grpc"), ("Basket", "Ordering", "message")}, \
        "l'adresse du client gRPC n'est pas un second appel, et un message MediatR ne sort pas du processus"
    assert links["Gateway", "Basket", "http"]["label"] == "relais de `/basket/{**rest}`"
    paid = links["Basket", "Ordering", "message"]
    assert paid["label"] == "message `BasketPaid`" and paid["sends"] == ["Basket/Basket.API/Checkout.cs:6"]
    assert paid["receives"] == ["Ordering/Ordering.API/PaidHandler.cs:2"]
    edges = {(e["source"], e["target"], e["kind"]) for e in extract_system_landscape([shop])["edges"]}
    assert edges == set(links), "la vue système et le dossier lisent les mêmes liens"


def test_contract_and_test_projects_are_not_components(shop: Path) -> None:
    assert [p["name"] for p in build_application_map(shop)["parts"]] == ["Basket", "Discount", "Gateway", "Ordering"]


def test_a_local_address_names_the_only_service_on_that_port(tmp_path: Path) -> None:
    pom = "<project><artifactId>x</artifactId></project>\n"
    root = _write(tmp_path / "src", {
        **{f"{r}/pom.xml": pom for r in ("web", "orders", "stock", "bill")},
        "orders/src/main/resources/application.yml": "spring:\n  profiles: dev\nserver:\n  # port du poste\n  port: ${PORT:8081}\n",
        "stock/src/main/resources/application.properties": "server.port=8082\n",
        "bill/src/main/resources/application.properties": "server.port=8082\n",
        "web/src/main/resources/application.yml": "orders:\n  url: http://localhost:8081\nstock:\n  url: http://localhost:8082\nlegacy:\n  url: http://localhost:8080\n",
        "orders/src/main/java/Cors.java": 'class Cors { void a(R r) { r.allowedOrigins("http://web"); } }\n',
    })
    links = _links(root)
    assert set(links) == {("web", "orders", "http")}, "8082 a deux services, 8080 est le défaut de tous, une origine autorisée n'est pas appelée"
    assert "localhost:8081" in links["web", "orders", "http"]["label"]


def test_token_issuer_is_not_called_on_every_request(tmp_path: Path) -> None:
    root = _write(tmp_path / "src", {
        "identity/identity.csproj": WEB, "api/api.csproj": WEB,
        "api/appsettings.json": '{ "Jwt": { "Authority": "http://identity" } }\n',
    })
    assert _links(root)["api", "identity", "http"]["auth"]
    generate_application_dossiers(root, tmp_path / "out")
    text = next((tmp_path / "out").rglob("application.md")).read_text(encoding="utf-8")
    assert "api vérifie les jetons d'accès avec ses clés" in text and "appels d'api" not in text


def test_ocelot_routes_name_their_service() -> None:
    text = '{ "Routes": [\n{ "DownstreamPathTemplate": "/{e}", "UpstreamPathTemplate": "/orders/{e}",\n"ServiceName": "orders" },\n' \
           '{ "UpstreamPathTemplate": "/stock/{e}", "DownstreamHostAndPorts": [\n{ "Host": "stock", "Port": 80 } ] } ] }'
    assert gateway_paths(text) == {3: ["/orders/{e}"], 5: ["/stock/{e}"]}


def test_message_declared_under_two_namespaces_is_flagged(tmp_path: Path) -> None:
    event = "namespace {0}.Events;\npublic record Paid(int Id);\n"
    root = _write(tmp_path / "src", {
        "a/a.csproj": WEB, "b/b.csproj": WEB, "a/Paid.cs": event.format("A"), "b/Paid.cs": event.format("B"),
        "a/Send.cs": "using MassTransit;\nclass S { void R(IBus bus) => bus.Publish(new Paid(1)); }\n",
        "b/Read.cs": "using MassTransit;\nclass C : IConsumer<Paid> { }\n",
    })
    assert _links(root)["a", "b", "message"]["namespaces"] == ["A.Events", "B.Events"]
    generate_application_dossiers(root, tmp_path / "out")
    assert "type complet" in next((tmp_path / "out").rglob("application.md")).read_text(encoding="utf-8")


def test_java_grpc_and_micronaut_clients(tmp_path: Path) -> None:
    pom = "<project><artifactId>x</artifactId></project>\n"
    root = _write(tmp_path / "src", {
        **{f"{r}/pom.xml": pom for r in ("front", "price-service", "stock-service")},
        "front/src/main/java/Price.java": "class Price { PriceGrpc.PriceBlockingStub s = PriceGrpc.newBlockingStub(channel); }\n",
        "front/src/main/java/Stock.java": '@Client(id = "stock-service", path = "/stock")\ninterface Stock {}\n',
        "price-service/src/main/java/PriceImpl.java": "class PriceImpl extends PriceGrpc.PriceImplBase {}\n",
    })
    assert set(_links(root)) == {("front", "price-service", "grpc"), ("front", "stock-service", "http")}


def test_dossier_opens_on_the_essentials(shop: Path, tmp_path: Path) -> None:
    _write(shop, {"Ordering/Ordering.API/appsettings.json": '{ "Broker": "amqp://rabbit" }\n'})
    generate_application_dossiers(shop, tmp_path / "out")
    text = next((tmp_path / "out").rglob("application.md")).read_text(encoding="utf-8")
    brief = text.split("## 1. En bref")[1].split("## 2.")[0]
    assert "4 composants répartis dans 4 dépôts" in brief and "1 appel gRPC" in brief
    assert "| Composant | S'adresse à |" in text, "sans lecture du LLM, un tableau et non une phrase par composant"
    assert "**Basket** appelle en gRPC Discount (service `DiscountProto`) ; envoie des messages à Ordering (message `BasketPaid`)." in text
    assert "| Discount | Basket | Gateway | aucun |" in text
    assert "`Basket.API/Checkout.cs:6`" in text and "`Basket/Basket.API" not in text, "le chemin ne répète pas le composant de la ligne"


def test_a_silent_broker_is_said(tmp_path: Path) -> None:
    root = _write(tmp_path / "src", {
        "a/a.csproj": WEB.replace("</PropertyGroup>", '</PropertyGroup><ItemGroup><PackageReference Include="RabbitMQ.Client" /></ItemGroup>'),
        "a/appsettings.json": '{ "Url": "http://b" }\n', "b/b.csproj": WEB,
    })
    generate_application_dossiers(root, tmp_path / "out")
    assert "aucun de ses messages n'a pu être relié à un autre composant : a (RabbitMQ)" in next((tmp_path / "out").rglob("application.md")).read_text(encoding="utf-8")


def test_kafka_streams_group_is_its_application_id(tmp_path: Path) -> None:
    root = _write(tmp_path / "src", {
        "orders/pom.xml": "<project><artifactId>orders</artifactId></project>\n",
        "orders/src/main/java/App.java": "import org.apache.kafka.streams.StreamsBuilder;\nclass App { void t(StreamsBuilder builder) { builder.stream(\"paid\").to(\"done\"); } }\n",
    })
    landscape = extract_kafka_landscape([root / "orders"], discover=False)
    assert not [f for f in landscape["findings"] if f["code"] == "KL-CONSUMER-NO-GROUP"]
    assert "application.id de Kafka Streams" in render_landscape_markdown(landscape)
