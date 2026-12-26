"""Supervision applicative du DAA : signaux lus, puis recommandations signalées comme telles."""

from __future__ import annotations

import json
from pathlib import Path

from myarchitec.daa import generate_daa
from myarchitec.repo_mcp.metrics import extract_metrics

BOOT = "org.springframework.boot"
MAIN = "package a;\n@SpringBootApplication public class App { public static void main(String[] a) { SpringApplication.run(App.class); } }\n"
CONTROLLER = """package a;
import org.springframework.web.bind.annotation.*;
@RestController
public class OrderController {
  @GetMapping("/orders") public String list() { return ""; }
  @PostMapping("/orders") public String create() { return ""; }
  @PostMapping("/orders/{id}/cancel") public String cancel() { return ""; }
  @PostMapping("/login") public String login() { return ""; }
}
"""


def _pom(*deps: str) -> str:
    blocks = "".join(f"<dependency><groupId>{BOOT}</groupId><artifactId>{d}</artifactId></dependency>\n" for d in deps)
    return f"<project><groupId>com.acme</groupId><artifactId>shop</artifactId><dependencies>\n{blocks}</dependencies></project>"


def _repo(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _daa(tmp_path: Path, files: dict[str, str]) -> tuple[str, dict]:
    generate_daa(_repo(tmp_path / "repo", files), tmp_path / "out", formats=("md", "json"))
    return (tmp_path / "out" / "daa.md").read_text(encoding="utf-8"), json.loads((tmp_path / "out" / "daa-knowledge.json").read_text(encoding="utf-8"))


def test_application_nue_tout_est_recommande_et_signale_comme_tel(tmp_path: Path) -> None:
    md, k = _daa(tmp_path, {"pom.xml": _pom("spring-boot-starter-web"), "src/main/java/a/App.java": MAIN, "src/main/java/a/OrderController.java": CONTROLLER})
    chapter = md[md.index("Supervision applicative"):]
    advice = k["supervision_advice"]
    assert advice["origin"] == "recommendation"
    # Le constat précède la recommandation, et la recommandation se nomme.
    assert chapter.index("### Santé, journaux, traces et alertes") < chapter.index("### Recommandations de supervision")
    assert "est une recommandation d'Argos Architect, pas un état des lieux" in chapter
    assert advice["actions"][0]["id"] == "SUP-01" and "exposer des métriques" in advice["actions"][0]["action"]
    assert any("contrôle de santé" in a["action"] for a in advice["actions"])
    assert "**à créer**" in next(i for i in advice["indicators"] if i["subject"] == "Erreurs HTTP")["status"]


def test_metriques_metier_nommees_d_apres_les_ecritures(tmp_path: Path) -> None:
    _, k = _daa(tmp_path, {"pom.xml": _pom("spring-boot-starter-web"), "src/main/java/a/App.java": MAIN, "src/main/java/a/OrderController.java": CONTROLLER})
    names = {b["name"] for b in k["supervision_advice"]["business"]}
    assert names == {"shop.orders.created", "shop.orders.cancel", "shop.login.requests"}  # une lecture ne crée pas de métrique métier


def test_ce_qui_existe_n_est_pas_recommande(tmp_path: Path) -> None:
    metered = CONTROLLER.replace("public class OrderController {", 'public class OrderController {\n  OrderController(io.micrometer.core.instrument.MeterRegistry registry) { registry.counter("shop.orders"); }')
    md, k = _daa(tmp_path, {
        "pom.xml": _pom("spring-boot-starter-web", "spring-boot-starter-actuator", "micrometer-registry-prometheus", "micrometer-tracing-bridge-otel"),
        "src/main/resources/application.properties": "management.endpoints.web.exposure.include=health,prometheus\nlogging.structured.format.console=ecs\n"
                                                     "management.metrics.distribution.percentiles-histogram.http.server.requests=true\n",
        "src/main/java/a/App.java": MAIN, "src/main/java/a/OrderController.java": metered,
        "ops/alerts.yml": "groups:\n- name: shop\n  rules:\n  - alert: ShopDown\n    expr: up == 0\n",
        "ops/grafana/shop.json": '{"panels": []}',
    })
    advice = k["supervision_advice"]
    assert advice["actions"] == [] and advice["business"] == []
    assert next(i for i in advice["indicators"] if i["subject"] == "Erreurs HTTP")["status"] == "collecté"
    assert "`ops/alerts.yml:4`" in md
    assert "déjà dans le code" in next(x for x in advice["kpis"] if x["kpi"] == "Activité `shop.orders`")["source"]


def test_endpoints_ouverts_et_deploiement_sans_sonde(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"pom.xml": _pom("spring-boot-starter-web", "spring-boot-starter-actuator"),
                            "src/main/resources/application.properties": "management.endpoints.web.exposure.include=*\n", "src/main/java/a/App.java": MAIN,
                            "k8s/app.yml": "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: shop\n"})
    m = extract_metrics(root)
    assert m["platform"]["workloads"] == ["k8s/app.yml:2"] and m["platform"]["probes"] == []
    assert m["applications"][0]["observability"]["open_endpoints"] == "src/main/resources/application.properties:1"
    _, k = _daa(tmp_path / "x", {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8") for p in root.rglob("*") if p.is_file()})
    actions = [a["action"] for a in k["supervision_advice"]["actions"]]
    assert "Restreindre les endpoints d'administration" in actions and "Déclarer les sondes Kubernetes" in actions


def test_aucun_seuil_chiffre_dans_les_alertes(tmp_path: Path) -> None:
    _, k = _daa(tmp_path, {"pom.xml": _pom("spring-boot-starter-data-jpa", "spring-boot-starter-web"), "src/main/java/a/App.java": MAIN, "src/main/java/a/OrderController.java": CONTROLLER})
    assert all(not any(c.isdigit() for c in i["alert"].replace("95e", "")) for i in k["supervision_advice"]["indicators"])


def test_kpi_metier_et_service_sans_objectif_invente(tmp_path: Path) -> None:
    md, k = _daa(tmp_path, {"pom.xml": _pom("spring-boot-starter-web", "spring-boot-starter-actuator"), "src/main/java/a/App.java": MAIN, "src/main/java/a/OrderController.java": CONTROLLER})
    kpis = {x["kpi"]: x for x in k["supervision_advice"]["kpis"]}
    assert next(iter(kpis)) == "`orders` créés" and kpis["`orders` créés"]["source"] == "`shop.orders.created`, à créer"
    assert "`http.server.requests`" in kpis["Disponibilité vue de l'utilisateur"]["source"]
    assert {x["family"] for x in kpis.values()} == {"Métier", "Service", "Exploitation"}
    assert "Ponctualité des traitements planifiés" not in kpis  # aucun traitement planifié dans ce code
    assert "### Recommandation : KPI à suivre" in md and "Les objectifs restent à fixer" in md
