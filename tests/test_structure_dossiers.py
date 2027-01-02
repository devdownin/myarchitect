"""Structure des dossiers : flux entre services, chapitres couverts, cas d'usage du métier, vue d'ensemble."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from myarchitec.daa.figures import DiagramEdge, DiagramNode, render_figure, render_overview, render_split
from myarchitec.dat.generator import generate_dat
from myarchitec.repo_mcp.event_flows import event_flows
from myarchitec.report_mcp import spec_bootstrap as spec

ORDERS = """class OrdersApi {
    void Create() {
        service.Place();
    }
}
class OrderService {
    void Place() {
        bus.Publish(new OrderPlaced());
    }
}
"""
STOCK = """class OrderPlacedHandler : IIntegrationEventHandler<OrderPlaced> {
    void Handle(OrderPlaced e) {
        bus.Publish(new StockReserved());
    }
}
"""
BILLING = """class StockReservedHandler : IIntegrationEventHandler<StockReserved> {
    void Handle(StockReserved e) { }
}
"""
APPS = [{"name": n, "path": n, "role": "service"} for n in ("Orders", "Stock", "Billing")]
OUT, IN = "dotnet_event_producer", "dotnet_event_consumer"


def _repo(tmp_path: Path) -> Path:
    for name, text in (("Orders", ORDERS), ("Stock", STOCK), ("Billing", BILLING)):
        (tmp_path / name).mkdir()
        (tmp_path / name / f"{name}.cs").write_text(text.replace("service.Place", "new OrderService().Place"), encoding="utf-8")
    return tmp_path


def _message(topic: str, kind: str, evidence: str) -> dict[str, Any]:
    return {"topic": topic, "kind": kind, "service": "", "evidence": evidence}


MESSAGES = [_message("OrderPlaced", OUT, "Orders/Orders.cs:8"), _message("OrderPlaced", IN, "Stock/Stock.cs:1"),
            _message("StockReserved", OUT, "Stock/Stock.cs:3"), _message("StockReserved", IN, "Billing/Billing.cs:1")]


def test_un_flux_suit_les_evenements_de_service_en_service(tmp_path: Path) -> None:
    entry = {"label": "POST /orders", "symbol": "OrdersApi.Create", "evidence": "Orders/Orders.cs:2"}
    found = event_flows(_repo(tmp_path), MESSAGES, [entry], APPS)
    [flow] = found["flows"]
    assert flow["services"] == ["Orders", "Stock", "Billing"]
    assert [(s["from"], s["to"], s["event"]) for s in flow["steps"]] == [("Orders", "Stock", "OrderPlaced"), ("Stock", "Billing", "StockReserved")]
    assert found["untraced"] == [] and flow["mermaid"].startswith("sequenceDiagram")


def test_un_evenement_sans_declencheur_trouve_est_dit(tmp_path: Path) -> None:
    found = event_flows(_repo(tmp_path), MESSAGES, [], APPS)
    assert found["flows"] == [] and {u["event"] for u in found["untraced"]} == {"OrderPlaced", "StockReserved"}


def test_une_seule_application_n_a_pas_de_flux_entre_services(tmp_path: Path) -> None:
    assert event_flows(_repo(tmp_path), MESSAGES, [], [{"name": "tout", "path": ".", "role": "service"}]) == {"flows": [], "untraced": []}


def test_un_chapitre_vide_n_est_pas_compte_couvert(tmp_path: Path) -> None:
    repo = tmp_path / "shop"
    repo.mkdir()
    (repo / "package.json").write_text('{"name": "shop", "dependencies": {"express": "4.0.0"}}', encoding="utf-8")
    bare = generate_dat(repo, tmp_path / "a", formats=("json", "md"))["completeness"]
    assert bare["covered_sections"] == 12 - len(bare["uncovered_sections"])
    assert {"1. Introduction et objectifs", "4. Stratégie de solution", "9. Décisions", "12. Glossaire"} <= set(bare["uncovered_sections"])
    assert "Chapitres sans contenu propre" in (tmp_path / "a" / "dat.md").read_text(encoding="utf-8")

    (repo / "catalog-info.yaml").write_text("apiVersion: backstage.io/v1alpha1\nkind: Component\nmetadata:\n  name: shop\nspec:\n  type: service\n  owner: equipe-achat\n  system: vente\n",
                                            encoding="utf-8")
    told = generate_dat(repo, tmp_path / "b", formats=("json",))["completeness"]
    assert "1. Introduction et objectifs" not in told["uncovered_sections"]


def _trigger(method: str, route: str, symbol: str, domain: str, entities: list[str] | None = None) -> dict[str, Any]:
    return {"family": "http", "domain": domain, "label": f"{method} {route}", "title": route,
            "item": {"symbol": symbol, "path": "Api.cs", "start_line": 1, "details": {"method": method, "route": route, "entities": entities or []}}}


@pytest.mark.parametrize("route", ["/Account/Login", "/logout", "/Consent", "/Home", "/", "/Diagnostics", "/Device/UserCodeCapture", "/webhook-received", "/health"])
def test_la_technique_ferme_la_liste_des_cas_d_usage(route: str) -> None:
    assert spec._plumbing(_trigger("POST", route, "X.Y", "x"))


@pytest.mark.parametrize("route", ["/api/orders", "/api/loginless-devices-stock", "/tokenize-card/orders", "/api/webhooks/{id}", "/errands"])
def test_une_route_du_metier_n_est_pas_technique(route: str) -> None:
    assert not spec._plumbing(_trigger("POST", route, "X.Y", "x"))


def test_les_ecritures_du_metier_passent_avant_les_lectures() -> None:
    shown = [_trigger("GET", "/orders", "Orders.List", "orders", ["Order"]), _trigger("POST", "/orders", "Orders.Create", "orders", ["Order"])]
    login = [_trigger("POST", "/login", "Account.Login", "login")]
    chosen = spec._by_importance([shown, login], set(), 3)
    assert [t["label"] for t in chosen] == ["POST /orders", "GET /orders", "POST /login"]


def test_deux_versions_d_une_route_font_un_cas_d_usage() -> None:
    a, b = _trigger("GET", "/items", "Catalog.ListV1", "items"), _trigger("GET", "/items", "Catalog.List", "items")
    [merged] = spec._merged([a, b])
    assert merged["same"] == [b]
    assert len(spec._merged([a, _trigger("GET", "/items", "Other.List", "items")])) == 2


def test_un_schema_partage_garde_une_vue_d_ensemble(tmp_path: Path) -> None:
    nodes = [DiagramNode(f"n{i}", f"service-{i:02d}", "ASP.NET Core, Entity Framework Core") for i in range(16)]
    edges = [DiagramEdge(f"n{4 * c + i}", f"n{4 * (c + 1) + (i + k) % 4}", group=f"n{4 * c + i}") for c in range(3) for i in range(4) for k in range(2)]
    parts = render_split(nodes, edges, tmp_path, "vue", landscape=False)
    whole = render_overview(nodes, edges, tmp_path / "vue-00.png")
    assert len(parts) > 1 and whole and whole.path.is_file()


def test_le_schema_d_un_flux_dessine_chaque_evenement(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    job = {"label": "Traitement Orders", "evidence": "Orders/Orders.cs:2", "kind": "job"}
    [flow] = event_flows(_repo(repo), MESSAGES, [job], APPS)["flows"]
    [figure] = render_figure(flow["mermaid"], tmp_path / "flux.svg")
    drawn = figure.path.read_text(encoding="utf-8")
    assert all(text in drawn for text in ("Traitement Orders", "OrderPlaced", "StockReserved"))
