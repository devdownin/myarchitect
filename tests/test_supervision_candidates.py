"""Des recommandations du DAA aux ENF candidates : rien d'inventé, rien qu'Argos Supervisor ne sache lire."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

import pytest
import yaml

from myarchitec.cli import main
from myarchitec.common.supervision_manifest import NfrSpec
from myarchitec.daa.nfr_candidates import VOCABULARY, propose_supervision_candidates, render_draft
from myarchitec.repo_mcp.nfr_specs import extract_nfr_specs

FIXTURE = Path(__file__).parent / "fixtures" / "prometheus-vocabulary.json"
CATALOG = "apiVersion: backstage.io/v1alpha1\nkind: Component\nmetadata:\n  name: order-service\nspec:\n  type: service\n  owner: team\n  system: shop\n"
APP = "package a;\n@SpringBootApplication public class App { public static void main(String[] a) { SpringApplication.run(App.class); } }\n"
API = """package a;
import org.springframework.web.bind.annotation.*;
@RestController
public class OrderController {
  @GetMapping("/orders") public String list() { return ""; }
  @PostMapping("/orders") public String create() { return ""; }
}
"""
LISTENER = """package a;
import org.springframework.kafka.annotation.KafkaListener;
@Component
public class PaymentListener {
  @KafkaListener(topics = "payments", groupId = "orders") public void on(String m) { }
}
"""
DECLARED = """nfrs:
  - {id: NFR-A, type: application, metric: http_latency, unit: s, aggregation: p95, window: 5m, criticality: high, data_source: prometheus,
     threshold: {comparator: lte, value: 1}}
"""


def _pom(*deps: str) -> str:
    blocks = "".join(f"<dependency><groupId>org.springframework.boot</groupId><artifactId>{d}</artifactId></dependency>\n" for d in deps)
    return f"<project><groupId>com.acme</groupId><artifactId>shop</artifactId><dependencies>\n{blocks}</dependencies></project>"


def _repo(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _spring(root: Path, *deps: str, **extra: str) -> Path:
    return _repo(root, {"pom.xml": _pom("spring-boot-starter-web", *deps), "src/main/java/a/App.java": APP, "src/main/java/a/OrderController.java": API,
                        "catalog-info.yaml": CATALOG, **extra})


COLLECTED = {"src/main/resources/application.properties": "management.endpoints.web.exposure.include=health,prometheus\n"}
MONITORED = ("spring-boot-starter-actuator", "micrometer-registry-prometheus")


def _one(result: dict) -> dict:
    [component] = result["components"]
    return component


def test_le_vocabulaire_est_celui_que_kex_sait_lire() -> None:
    # Le même fichier est testé dans Argos Supervisor : une métrique ajoutée d'un seul côté casse l'un des deux.
    shared = json.loads(FIXTURE.read_text(encoding="utf-8"))
    ours = {name: {"units": sorted(m.units), "aggregations": sorted(m.aggregations)} for name, m in VOCABULARY.items() if m.data_source == "prometheus"}
    assert ours == shared


def test_une_candidate_n_a_ni_seuil_ni_fenetre_ni_criticite(tmp_path: Path) -> None:
    component = _one(propose_supervision_candidates(_spring(tmp_path, *MONITORED, **COLLECTED)))
    assert component["component_id"] == "order-service"
    found = {c["metric"]: c for c in component["candidates"]}
    assert set(found) == {"availability", "http_error_rate", "http_latency", "heap_usage", "cpu_usage", "log_error_count"}
    for c in found.values():
        assert c["threshold"] is None and "window" not in c and "criticality" not in c
        assert c["ready"] and {"seuil", "fenêtre", "criticité"} <= set(c["to_validate"])
    assert found["availability"]["comparator"] == "gte" and found["http_error_rate"]["comparator"] == "lte"
    assert any("histogrammes" in b for b in found["http_latency"]["before"]) and found["heap_usage"]["before"] == []


def test_ce_qui_n_est_pas_mesure_dit_ce_qu_il_faut_faire_d_abord(tmp_path: Path) -> None:
    bare = {c["metric"]: c for c in _one(propose_supervision_candidates(_spring(tmp_path / "bare")))["candidates"]}
    assert not bare["http_error_rate"]["ready"] and "Produire la métrique" in bare["http_error_rate"]["before"][0]
    closed = {c["metric"]: c for c in _one(propose_supervision_candidates(_spring(tmp_path / "closed", "spring-boot-starter-actuator")))["candidates"]}
    assert not closed["http_error_rate"]["ready"] and "Faire collecter" in closed["http_error_rate"]["before"][0]


def test_le_retard_kafka_passe_par_explorer(tmp_path: Path) -> None:
    repo = _spring(tmp_path, *MONITORED, "spring-boot-starter-kafka", **COLLECTED, **{"src/main/java/a/PaymentListener.java": LISTENER})
    lag = next(c for c in _one(propose_supervision_candidates(repo))["candidates"] if c["metric"] == "consumer_time_lag")
    assert (lag["data_source"], lag["unit"], lag["aggregation"]) == ("kafka_explorer", "ms", "max")
    assert "kafka.consumes" in lag["before"][0]


def test_ce_qui_est_deja_declare_n_est_pas_repropose(tmp_path: Path) -> None:
    component = _one(propose_supervision_candidates(_spring(tmp_path, *MONITORED, **COLLECTED, **{"argos-supervision.yaml": DECLARED})))
    assert component["already_declared"] == ["http_latency"]
    assert "http_latency" not in {c["metric"] for c in component["candidates"]}


def test_ce_que_kex_ne_sait_pas_lire_est_dit_et_non_propose(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {"requirements.txt": "fastapi\nprometheus-fastapi-instrumentator\n",
                            "main.py": "from fastapi import FastAPI\napp = FastAPI()\n\n@app.get('/orders')\ndef orders():\n    return []\n\n"
                                       "if __name__ == '__main__':\n    import uvicorn\n    uvicorn.run(app)\n"})
    component = _one(propose_supervision_candidates(repo))
    assert {c["metric"] for c in component["candidates"]} <= {"availability"}
    left = {x["metric"]: x["reason"] for x in component["left_out"]}
    assert "Micrometer" in left["http_error_rate"] and "heap_usage" in left
    assert component["component_id"] is None and "catalog-info.yaml" in render_draft(component)


def test_le_brouillon_ne_declare_rien_et_ne_passe_qu_une_fois_chiffre(tmp_path: Path) -> None:
    repo = _spring(tmp_path / "shop", *MONITORED, **COLLECTED)
    draft = render_draft(_one(propose_supervision_candidates(repo)))
    assert yaml.safe_load(draft) is None  # posé tel quel, il est inerte

    body = draft[draft.index("# nfrs:"):]
    opened = "\n".join(line.removeprefix("# ").removeprefix("#") for line in body.splitlines() if not line.startswith("# Non proposées"))
    (repo / "argos-supervision.yaml").write_text(opened, encoding="utf-8")
    [component] = extract_nfr_specs(repo)["components"]
    assert component["nfrs"] == [] and len(component["invalid"]) == 6  # décommenté sans être chiffré : refusé

    filled = re.sub(r"criticality: +#.*", "criticality: high", re.sub(r"window: +#.*", "window: 5m", opened)).replace("value: }", "value: 0.5}")
    specs = yaml.safe_load(filled)["nfrs"]
    assert len(specs) == 6 and all(NfrSpec.model_validate(s) for s in specs)


def test_cli_ecrit_un_brouillon_par_composant(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo, out = _spring(tmp_path / "shop", *MONITORED, **COLLECTED), tmp_path / "out"
    assert main(["supervision-candidates", str(repo), "--out", str(out)]) == 0
    assert [p.name for p in out.iterdir()] == ["order-service.nfr-candidates.yaml"]
    assert "à chiffrer" in capsys.readouterr().out
    assert main(["supervision-candidates", str(repo), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["count"] == 6
    assert main(["supervision-candidates", str(tmp_path / "absent")]) == 1


def test_outil_mcp_ajoute_les_candidates_a_la_demande(tmp_path: Path) -> None:
    import asyncio

    from myarchitec.repo_mcp.server import create_server

    repo, server = _spring(tmp_path, *MONITORED, **COLLECTED), create_server()

    def call(**args: object) -> dict:
        found: Any = asyncio.run(server.call_tool("propose_nfr_candidates", {"source_path": str(repo), **args}))
        return json.loads(found.content[0].text)

    assert "supervision" not in call()
    assert call(supervision=True)["supervision"]["count"] == 6
