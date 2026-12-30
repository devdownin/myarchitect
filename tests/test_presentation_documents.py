"""Présentation : titres des cas d'usage, schéma Compose, colonne « Valeur » du DEX."""

from __future__ import annotations

from pathlib import Path

import pytest

from myarchitec.dat.runtime_topology import ONE_SHOT, TOOLCHAIN, build_runtime_topology
from myarchitec.dex.facts import _merge_parameters, _parameters
from myarchitec.dex.render import _parameter_value
from myarchitec.report_mcp.case_titles import first_sentence, http_title, job_title, tool_title
from myarchitec.repo_mcp.spec_surfaces import extract_specification_surfaces


@pytest.mark.parametrize(("method", "route", "symbol", "title"), [
    ("GET", "/api/mcp/status", "C.status", "Consulter « mcp status »"),
    ("GET", "/api/orders/{id}", "C.series", "Consulter un élément de « orders »"),
    ("GET", "/api/metrics/refresh-costs", "C.refreshCosts", "Consulter « refresh costs »"),
    ("POST", "/api/audit/start", "C.startAudit", "Lancer « audit »"),
    ("POST", "/api/query/validate", "C.validate", "Valider « query »"),
    ("DELETE", "/api/orders/{id}", "OrdersApi.CancelOrderAsync", "Annuler « order »"),
    ("POST", "/api/orders", "C.creerCommande", "Creer commande"),
    ("POST", "/api/hooks", "C.webhookReceived", "Webhook received"),
])
def test_un_cas_d_usage_porte_une_action(method: str, route: str, symbol: str, title: str) -> None:
    assert http_title({}, method, route, symbol) == f"{title} ({method} {route})"


def test_route_racine_et_texte_du_developpeur() -> None:
    assert http_title({}, "GET", "/", "lambda") == "GET /"
    assert http_title({"summary": "Créer une commande."}, "POST", "/orders", "C.x") == "Créer une commande (POST /orders)"


def test_outils_et_taches() -> None:
    assert tool_title({"summary": "List topics. Never reads records."}, "k_list", "T.list") == "List topics (outil MCP k_list)"
    assert tool_title({"read_only": True}, "k_lag", "T.consumerLag") == "Consulter « consumer lag » (outil MCP k_lag)"
    assert tool_title({}, "k_lag", "T.consumerLag").startswith("Utiliser « consumer lag »")
    assert job_title("PilotScheduler.cycle") == "Exécuter la tâche « pilot » (PilotScheduler.cycle)"
    assert job_title("LagMetrics.refresh") == "Actualiser « lag metrics » (tâche LagMetrics.refresh)"


def test_une_longue_description_se_coupe_entre_deux_mots() -> None:
    text = first_sentence("mot " * 60)
    assert len(text) <= 111 and text.endswith("mot…")


def test_description_mcp_en_bloc_et_route_sans_chemin(tmp_path: Path) -> None:
    (tmp_path / "T.java").write_text('''package a;
@RestController
@RequestMapping("/api/flow")
public class T {
    @McpTool(name = "k_lag", annotations = @McpTool.McpAnnotations(readOnlyHint = true), description = """
        Measure lag (per group).

        Second part.""")
    public String lag() { return ""; }

    @PostMapping(consumes = "application/json", produces = "application/json")
    public String flow() { return ""; }
}
''', encoding="utf-8")
    found = {e["kind"]: e["details"] for e in extract_specification_surfaces(tmp_path)["surfaces"]["endpoints"]}
    assert found["mcp_tool"]["summary"].startswith("Measure lag (per group). Second part")
    assert found["mcp_tool"]["read_only"] is True
    assert found["spring_http"]["route"] == "/api/flow"


def test_schema_compose_sans_outils_ni_taches(tmp_path: Path) -> None:
    files = {
        "docker-compose.yml": "services:\n  app:\n    build: .\n    depends_on:\n      fix: {condition: service_completed_successfully}\n"
                              "  fix:\n    image: apache/kafka:4\n  worker:\n    image: acme/worker:1\n",
        "compose/build.yml": "services:\n  verify:\n    image: maven:3.9\n",
        "compose/dev-node.yml": "services:\n  ui:\n    image: node:24\n    ports: ['3000:3000']\n",
        "compose/hub.gpu.yml": "services:\n  llm:\n    image: acme/llm:gpu\n",
        "compose/hub.yml": "services:\n  llm:\n    image: acme/llm:cpu\n",
        "compose/demo.yml": "services:\n  live:\n    image: acme/live:1\n",
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    topo, diagrams = build_runtime_topology(tmp_path)
    assert topo is not None
    kinds = {w.name: w.kind for w in topo.workloads}
    assert (kinds["fix"], kinds["verify"], kinds["worker"], kinds["ui"]) == (ONE_SHOT, TOOLCHAIN, "service", "service")
    main = diagrams[0]
    assert {e.name for e in main.elements} == {"app", "worker", "llm"}
    assert main.elements[0].boundary == "docker-compose.yml"
    assert next(e for e in main.elements if e.name == "llm").technology == "llm:cpu"
    assert not any("demo" in d.title for d in diagrams)
    assert any("demo" in x for x in topo.limits)


def test_valeur_d_un_parametre(tmp_path: Path) -> None:
    (tmp_path / "application.yml").write_text("a: ${MODE:}\nb: ${PORT:8080}\nc: ${HOST}\n", encoding="utf-8")
    (tmp_path / ".env.example").write_text("PORT=9090\nLEVEL=info  # verbose\nEMPTY=\nAPI_TOKEN=abc123\n", encoding="utf-8")
    (tmp_path / ".env").write_text("PRIVATE=chez-moi\n", encoding="utf-8")
    rows, _ = _parameters([(f, tmp_path / f) for f in (".env", ".env.example", "application.yml")])
    merged = {r["name"]: r for r in _merge_parameters(rows)}
    shown = {n: _parameter_value(r) for n, r in merged.items()}
    assert shown["PORT"] == "défaut : `8080`"
    assert shown["LEVEL"] == "exemple : `info`"
    assert shown["MODE"] == shown["EMPTY"] == "vide par défaut"
    assert shown["HOST"] == "à fournir"
    # Ni un `.env` réel, ni un secret ne livrent leur valeur.
    assert "chez-moi" not in str(rows) and "abc123" not in str(rows)
