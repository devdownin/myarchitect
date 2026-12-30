"""Contrats entre dépôts : un appel ou un message comparé à ce que l'autre dépôt expose ou attend."""

from __future__ import annotations

from datetime import date
import json
from pathlib import Path
from typing import Any

import pytest

from myarchitec.application_dossier import generate_application_dossiers
from myarchitec.common.project import PLACES_FILENAME
from myarchitec.repo_mcp.application_map import application_view, map_root
from myarchitec.repo_mcp.coherence import COHERENCE_FILENAME, load_target, measure_coherence
from myarchitec.repo_mcp.contracts import compare_contracts
from myarchitec.report_mcp.bootstrap import bootstrap_audit_workspace
from myarchitec.report_mcp.contract_findings import contract_signals

POM = "<project><modelVersion>4.0.0</modelVersion><groupId>org.shop</groupId><artifactId>{}</artifactId><version>1</version></project>\n"
CSPROJ = '<Project Sdk="Microsoft.NET.Sdk.Web"><PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>\n'

CLIENT = """@Service
public class StockClient {{
  private final RestTemplate rest = new RestTemplate();
  public Item find(Long id) {{
    return rest.{call};
  }}
}}
"""
GET = 'getForObject("http://stock/items/{id}", Item.class, id)'
CONTROLLER = """@RestController
@RequestMapping("/items")
public class ItemController {
  @GetMapping("/{id}")
  public ItemDto find(@PathVariable Long id) { return null; }
}
"""


def _write(root: Path, files: dict[str, str]) -> Path:
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return root


def _java(root: Path, *, call: str = GET, item: str = "Long id, String name", dto: str = "Long id, String name", controller: str = CONTROLLER) -> Path:
    return _write(root, {
        **{f"{r}/pom.xml": POM.format(r) for r in ("front", "stock")}, **{f"{r}/.git/HEAD": "ref: refs/heads/main\n" for r in ("front", "stock")},
        "front/src/main/java/StockClient.java": CLIENT.format(call=call), "front/src/main/java/Item.java": f"public record Item({item}) {{}}\n",
        "stock/src/main/java/ItemController.java": controller, "stock/src/main/java/ItemDto.java": f"public record ItemDto({dto}) {{}}\n"})


def _compare(root: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    read: dict[str, Any] = {}
    amap = map_root(root, label="shop", read=read)
    return compare_contracts(root, amap["parts"], amap["links"], read), amap


def _found(root: Path) -> list[tuple[str, str]]:
    return [(d["severity"], d["code"]) for x in _compare(root)[0]["compared"] for d in x["differences"]]


def test_same_contract_has_no_difference(tmp_path: Path) -> None:
    result, _ = _compare(_java(tmp_path))
    assert [(x["source"], x["target"], x["typed"], x["differences"]) for x in result["compared"]] == [("front", "stock", True, [])]
    assert result["unread"] == []


@pytest.mark.parametrize(("change", "severity", "said"), [
    ({"call": GET.replace("/items/", "/articles/")}, "élevée", "`GET /items/{id}`"),
    ({"call": 'postForObject("http://stock/items/1", null, Item.class)'}, "élevée", "GET"),
    ({"dto": "Long id, String label"}, "moyenne", "`name`"),
    ({"item": "Long id, List<String> name", "dto": "Long id, Integer name"}, "élevée", "`name`"),
    ({"dto": "Long id, String name, String color"}, "", ""),
])
def test_http_drifts(tmp_path: Path, change: dict[str, str], severity: str, said: str) -> None:
    result, _ = _compare(_java(tmp_path, **change))
    serious = [d for x in result["compared"] for d in x["differences"] if d["severity"] != "info"]
    assert [d["severity"] for d in serious] == ([severity] if severity else []), serious
    assert all(said in d["text"] for d in serious)


def test_json_name_follows_the_annotation(tmp_path: Path) -> None:
    assert _found(_java(tmp_path, dto='Long id, @JsonProperty("name") String label')) == []


def test_unknown_type_is_not_a_gap(tmp_path: Path) -> None:
    root = _java(tmp_path)
    (root / "stock/src/main/java/ItemDto.java").unlink()
    result, _ = _compare(root)
    assert [(x["typed"], x["differences"]) for x in result["compared"]] == [(False, [])]


def test_kafka_between_two_languages(tmp_path: Path) -> None:
    """Un producteur Java et un consommateur C# : le nom JSON fait foi, pas le nom écrit dans le code."""
    def shop(root: Path, record: str) -> Path:
        return _write(root, {
            "orders/pom.xml": POM.format("orders"), "billing/billing.csproj": CSPROJ,
            "orders/src/main/java/Sender.java": 'class Sender {\n  private KafkaTemplate<String, OrderPlaced> kafkaTemplate;\n  void send(OrderPlaced event) { kafkaTemplate.send("orders", event); }\n}\n',
            "orders/src/main/java/OrderPlaced.java": f"public record OrderPlaced({record}) {{}}\n",
            "billing/Worker.cs": 'using Confluent.Kafka;\nusing System.Text.Json;\npublic class Worker {\n  public void Run(IConsumer<string, string> consumer) {\n    consumer.Subscribe("orders");\n'
                                 '    var result = consumer.Consume();\n    var order = JsonSerializer.Deserialize<OrderPlaced>(result.Message.Value);\n  }\n}\n',
            "billing/OrderPlaced.cs": 'using System.Text.Json.Serialization;\npublic class OrderPlaced {\n  [JsonPropertyName("orderId")] public long Id { get; set; }\n  [JsonPropertyName("total")] public required decimal Total { get; set; }\n}\n'})

    same, _ = _compare(shop(tmp_path / "same", "long orderId, BigDecimal total"))
    assert [(x["kind"], x["what"], x["differences"]) for x in same["compared"]] == [("kafka", "topic orders", [])], same
    moved, _ = _compare(shop(tmp_path / "moved", "long orderId, BigDecimal amount"))
    assert [(d["severity"], d["field"]) for d in moved["compared"][0]["differences"] if d["severity"] != "info"] == [("élevée", "total")]


def test_grpc_field_number(tmp_path: Path) -> None:
    proto = 'syntax = "proto3";\nservice Rates {{ rpc Get (Ask) returns (Rate); }}\nmessage Ask {{ string code = 1; }}\nmessage Rate {{ double value = {n}; }}\n'
    root = _write(tmp_path, {
        "front/pom.xml": POM.format("front"), "rates/pom.xml": POM.format("rates"),
        "front/src/main/proto/rates.proto": proto.format(n=1), "rates/src/main/proto/rates.proto": proto.format(n=2),
        "front/src/main/java/Front.java": "class Front {\n  RatesGrpc.RatesBlockingStub stub = RatesGrpc.newBlockingStub(channel);\n}\n",
        "rates/src/main/java/RatesService.java": "class RatesService extends RatesGrpc.RatesImplBase {}\n"})
    result, _ = _compare(root)
    assert [x["kind"] for x in result["compared"]] == ["grpc"] and result["compared"][0]["differences"][0]["severity"] == "élevée"


def test_coherence_counts_and_accepts_the_gap(tmp_path: Path) -> None:
    result, amap = _compare(_java(tmp_path, call=GET.replace("/items/", "/articles/")))
    view = application_view(amap, amap["applications"][0]["name"])

    def measured(target: dict[str, Any] | None) -> dict[str, Any]:
        return measure_coherence(tmp_path, view["parts"], view["links"], target, today=date(2026, 12, 30), contracts=result)

    found = measured(None)
    assert [(m["compared"], m["aligned"]) for m in found["measures"] if m["axis"] == "contracts"] == [(1, 0)]
    assert [g["parts"] for g in found["gaps"] if g["axis"] == "contracts"] == [["front", "stock"]]
    _write(tmp_path, {COHERENCE_FILENAME: "accepted:\n  - {subject: contracts, repositories: [front, stock], reason: Appel retiré en janvier}\n"})
    accepted = measured(load_target([tmp_path], ["front", "stock"]))
    assert not [g for g in accepted["gaps"] if g["axis"] == "contracts"] and accepted["accepted"]


def test_each_audit_gets_its_own_side(tmp_path: Path) -> None:
    """Chemin absent : l'audit de l'appelant le dit, preuve comprise ; celui de l'appelé n'a pas de ligne en faute."""
    root, out = _java(tmp_path / "src", call=GET.replace("/items/", "/articles/")), tmp_path / "out"
    dossier = generate_application_dossiers(root, out)
    text = Path(dossier["applications"][0]["files"]["md"]).read_text(encoding="utf-8")
    assert "Contrats d'échange" in text and "/articles/" in text
    places = json.loads((out / PLACES_FILENAME).read_text(encoding="utf-8"))
    assert "contracts" in places["front"] and "contracts" not in places["stock"]
    for repo, expected in (("front", 1), ("stock", 0)):
        folder = out / "projets" / repo
        bootstrap_audit_workspace(source_path=root / repo, output_dir=folder)
        results = json.loads((folder / "audit-results.json").read_text(encoding="utf-8"))
        found = [f for f in results["findings"] if "même contrat" in f["title"]]
        assert len(found) == expected
        for f in found:
            assert f["severity"] == "high" and f["proofs"][0]["path"] == "src/main/java/StockClient.java"


def test_repositories_whose_projects_are_below(tmp_path: Path) -> None:
    """Dépôts C# au projet rangé dans un sous-dossier : la copie analysée n'a plus leur `.git`, les routes restent les leurs."""
    root = _write(tmp_path / "src", {
        "web/.git/HEAD": "ref: refs/heads/main\n", "items/.git/HEAD": "ref: refs/heads/main\n",
        "web/Web/Web.csproj": CSPROJ, "items/Items.API/Items.API.csproj": CSPROJ,
        "web/Web/ItemClient.cs": 'public class ItemClient(HttpClient http) {\n  public Task<Item> Get(int id) => http.GetFromJsonAsync<Item>($"http://items/articles/{id}");\n}\npublic record Item(int Id);\n',
        "items/Items.API/ItemsController.cs": '[ApiController]\n[Route("items")]\npublic class ItemsController : ControllerBase {\n  [HttpGet("{id}")]\n  public ActionResult<Item> Get(int id) => Ok();\n}\npublic record Item(int Id);\n'})
    generate_application_dossiers(root, tmp_path / "out")
    places = json.loads((tmp_path / "out" / PLACES_FILENAME).read_text(encoding="utf-8"))
    assert "/articles/" in places["web"]["contracts"][0]["observed"]


def test_a_field_gap_is_told_on_both_sides(tmp_path: Path) -> None:
    root, out = _java(tmp_path / "src", dto="Long id, String label"), tmp_path / "out"
    generate_application_dossiers(root, out)
    places = json.loads((out / PLACES_FILENAME).read_text(encoding="utf-8"))
    assert {r: p["contracts"][0]["with"] for r, p in places.items()} == {"front": "stock", "stock": "front"}
    assert all((root / r / s["path"]).is_file() for r, p in places.items() for s in p["contracts"][0]["sites"])


def test_one_signal_per_neighbour() -> None:
    gap = {"kind": "http", "source": "front", "target": "stock", "severity": "moyenne", "observed": "`GET /items` : écart", "advice": "Corriger.",
           "sites": [{"path": "A.java", "line": 1, "excerpt": "x"}]}
    signals = contract_signals([gap] * 5 + [{**gap, "kind": "kafka"}])
    assert [(s["rule_id"], s["requirements"], s["occurrences"], s["severity_cap"].value) for s in signals] == [
        ("CONTRACT-HTTP", ["STD-007"], 5, "medium"), ("CONTRACT-MESSAGE", ["STD-015"], 1, "medium")]
    assert "2 autre" in signals[0]["observation"]
    assert contract_signals([]) == []
