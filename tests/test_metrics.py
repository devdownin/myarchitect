"""Supervision : métriques du code, ensembles des librairies, exposition et absences."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from myarchitec.daa import generate_daa
from myarchitec.repo_mcp.metrics import extract_metrics, prometheus_name
from myarchitec.repo_mcp.metrics_code import CodeMetrics

BOOT = "org.springframework.boot"


def _pom(name: str, *deps: str, group: str = "com.acme") -> str:
    blocks = "".join(f"<dependency><groupId>{d.split(':')[0]}</groupId><artifactId>{d.split(':')[1]}</artifactId>"
                     + (f"<scope>{d.split(':')[2]}</scope>" if d.count(":") > 1 else "") + "</dependency>\n" for d in deps)
    return f"<project><groupId>{group}</groupId><artifactId>{name}</artifactId><dependencies>\n{blocks}</dependencies></project>"


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def _read(rel: str, text: str, *more: tuple[str, str]) -> dict[str, dict[str, Any]]:
    return {m["name"]: m for m in CodeMetrics([("", rel, text), *(("", r, t) for r, t in more)]).extract()}


MAIN = "package a;\n@SpringBootApplication public class App { public static void main(String[] a) { SpringApplication.run(App.class); } }\n"
MICROMETER = """package a;
import io.micrometer.core.instrument.*;
import io.micrometer.core.annotation.Timed;
public class Orders {
  static final String PREFIX = "shop.";
  Orders(MeterRegistry registry, String region) {
    // registry.counter("commented.out");
    Counter.builder(PREFIX + "orders").description("Commandes").tag("channel", "web").tag("country", country()).register(registry);
    Counter.builder("shop.orders").tag("channel", "store").register(registry);
    Timer.builder(Names.PAYMENT).publishPercentiles(0.5, 0.95).register(registry);
    DistributionSummary.builder("shop.basket").baseUnit("euros").register(registry);
    registry.gauge("shop.queue", Tags.of("queue", "orders"), queue, Queue::size);
    registry.counter("shop." + region, "reason", "none");
    log.info("registry.counter(\\"in.a.string\\")");
  }
  @Timed(value = "shop.invoice", description = "Facturation", extraTags = {"kind", "pdf"}) public void invoice() {}
}
"""


def test_micrometer_nom_type_description_etiquettes_et_preuves() -> None:
    m = _read("Orders.java", MICROMETER, ("Names.java", 'package a; class Names { public static final String PAYMENT = "shop.payment"; }'))
    assert set(m) == {"shop.orders", "shop.payment", "shop.basket", "shop.queue", "shop.{region}", "shop.invoice"}
    orders = m["shop.orders"]
    assert (orders["type"], orders["description"]) == ("compteur", "Commandes")
    assert orders["tags"] == [{"key": "channel", "values": ["web", "store"]}, {"key": "country", "values": []}]
    assert [e["line"] for e in orders["evidence"]] == [8, 9]
    assert m["shop.payment"]["options"] == ["centiles 0.5, 0.95"]
    assert m["shop.basket"]["unit"] == "euros"
    assert m["shop.queue"]["tags"] == [{"key": "queue", "values": ["orders"]}]
    assert m["shop.invoice"]["evidence"][0]["symbol"] == "Orders.invoice" and m["shop.invoice"]["description"] == "Facturation"
    assert not m["shop.{region}"]["name_resolved"]  # jamais deviné


def test_fabrique_du_projet_rattachee_a_ses_appels() -> None:
    factory = """package a;
import io.micrometer.core.instrument.MeterRegistry;
public class DefaultStats implements Stats {
  private MeterRegistry registry;
  public Counter counter(String key, String... tags) { return registry.counter(key, tags); }
}
"""
    user = 'package b;\npublic class Core { Core(Stats stats) { stats.counter("core.messages", "k", "v"); } }\n'
    other = 'package c;\npublic class Other { void x(Unrelated u) { u.counter("pas.une.metrique"); } }\n'
    m = _read("DefaultStats.java", factory, ("Core.java", user), ("Other.java", other),
              ("Stats.java", "package a; interface Stats { Counter counter(String key, String... tags); }"))
    assert set(m) == {"core.messages"}
    assert m["core.messages"]["via"] == "DefaultStats.counter" and m["core.messages"]["evidence"][0]["path"] == "Core.java"


@pytest.mark.parametrize(("rel", "text", "name", "kind", "labels"), [
    ("A.java", 'import io.prometheus.client.*;\nclass A { static final Counter C = Counter.build().name("jobs_total").help("Travaux").labelNames("state").register(); }',
     "jobs_total", "compteur", ["state"]),
    ("A.cs", 'using Prometheus;\nclass A { static readonly Counter C = Metrics.CreateCounter("jobs_total", "Travaux", new CounterConfiguration { LabelNames = new[] { "state" } }); }',
     "jobs_total", "compteur", ["state"]),
    ("A.cs", 'using System.Diagnostics.Metrics;\nclass A { A(IMeterFactory f) { var m = f.Create("Shop"); m.CreateHistogram<double>("shop.duration", unit: "ms", description: "Travaux"); } }',
     "shop.duration", "histogramme", []),
    ("a.py", 'from prometheus_client import Counter\n# Counter("commented", "x")\nC = Counter("jobs", "Travaux", ["state"])\n', "jobs", "compteur", ["state"]),
    ("a.ts", "import client from 'prom-client';\nconst c = new client.Counter({ name: 'jobs_total', help: 'Travaux', labelNames: ['state'] });", "jobs_total", "compteur", ["state"]),
    ("a.go", 'import "github.com/prometheus/client_golang/prometheus"\nvar c = prometheus.NewCounterVec(prometheus.CounterOpts{Namespace: "shop", Name: "jobs_total", Help: "Travaux"}, []string{"state"})',
     "shop_jobs_total", "compteur", ["state"]),
])
def test_autres_clients(rel: str, text: str, name: str, kind: str, labels: list[str]) -> None:
    (metric,) = _read(rel, text).values()
    assert (metric["name"], metric["type"], metric["description"]) == (name, kind, "Travaux")
    assert [t["key"] for t in metric["tags"]] == labels


def test_collections_counter_n_est_pas_une_metrique() -> None:
    assert _read("a.py", "from collections import Counter\nimport prometheus_client\nc = Counter('abc')\n") == {}


@pytest.mark.parametrize(("name", "kind", "unit", "api", "expected"), [
    ("shop.orders", "compteur", None, "Micrometer", "shop_orders_total"),
    ("shop.payment", "minuteur", None, "Micrometer", "shop_payment_seconds"),
    ("shop.basket", "distribution", "euros", "Micrometer", "shop_basket_euros"),
    ("jobs", "compteur", None, "prometheus_client", "jobs_total"),
    ("jobs_total", "compteur", None, "prom-client", "jobs_total"),
    ("shop.duration", "histogramme", "ms", "System.Diagnostics.Metrics", None),
])
def test_nom_prometheus(name: str, kind: str, unit: str | None, api: str, expected: str | None) -> None:
    assert prometheus_name(name, kind, unit, api) == expected


def _spring(root: Path, config: str, *deps: str) -> dict[str, Any]:
    return extract_metrics(_write(root, {"pom.xml": _pom("shop", *deps), "src/main/java/a/App.java": MAIN,
                                         "src/main/resources/application.yml": config}))


def test_actuator_liste_les_ensembles_selon_les_dependances(tmp_path: Path) -> None:
    r = _spring(tmp_path, "management.endpoints.web.exposure.include: 'health,prometheus'\nmanagement.metrics.enable.jvm: false\n",
                f"{BOOT}:spring-boot-starter-actuator", f"{BOOT}:spring-boot-starter-web", "io.micrometer:micrometer-registry-prometheus",
                "org.springframework.kafka:spring-kafka:test")
    sets = {p["set"]: p for p in r["packages"]}
    assert {"JVM", "Système et processus", "HTTP entrant"} <= set(sets) and not {"Kafka", "Pool de connexions"} & set(sets)
    assert sets["JVM"]["disabled"] == ["jvm"] and not sets["HTTP entrant"]["disabled"]
    (app,) = r["applications"]
    assert app["exposure"]["status"] == "oui" and app["exposure"]["ways"] == ["`/actuator/prometheus`"]
    assert [a["kind"] for a in r["absences"]] == ["no_custom"]


@pytest.mark.parametrize(("config", "deps", "kind", "said"), [
    ("server.port: 80\n", ("io.micrometer:micrometer-registry-prometheus",), "not_exported", "n'est pas ouvert"),
    ("management.endpoints.web.exposure.include: '${EXPOSE:info}'\n", ("io.micrometer:micrometer-registry-prometheus",), "not_exported", "`EXPOSE`"),
    ("spring.config.import: 'configserver:http://config'\n", ("io.micrometer:micrometer-registry-prometheus",), "export_unknown", "serveur de configuration"),
    ("management.endpoints.web.exposure.include: '*'\n", (), "not_exported", "Aucun registre d'export"),
])
def test_metriques_non_collectees_signalees(tmp_path: Path, config: str, deps: tuple[str, ...], kind: str, said: str) -> None:
    r = _spring(tmp_path, config, f"{BOOT}:spring-boot-starter-actuator", *deps)
    assert [a["detail"] for a in r["absences"] if a["kind"] == kind and said in a["detail"]]


def test_application_sans_metrique_et_module_partage(tmp_path: Path) -> None:
    lib = 'package l;\nimport io.micrometer.core.instrument.*;\npublic class L { L(MeterRegistry registry) { registry.counter("lib.calls"); } }\n'
    r = extract_metrics(_write(tmp_path, {
        "pom.xml": "<project><groupId>com.acme</groupId><artifactId>root</artifactId></project>",
        # Même artifactId, groupes différents : la librairie n'est pas l'application.
        "lib/pom.xml": _pom("orders", f"{BOOT}:spring-boot-starter-actuator", group="com.acme.common"), "lib/src/main/java/l/L.java": lib,
        "orders/pom.xml": _pom("orders", "com.acme.common:orders"), "orders/src/main/java/a/App.java": MAIN,
        "silent/pom.xml": _pom("silent"), "silent/src/main/java/a/App.java": MAIN}))
    apps = {a["name"]: a for a in r["applications"]}
    assert set(apps) == {"orders", "silent"}
    assert apps["orders"]["custom"] == 1 and apps["orders"]["libraries"] == ["Spring Boot Actuator"]
    assert [a["app"] for a in r["absences"] if a["kind"] == "no_metrics"] == ["silent"]


def test_annotation_sans_aspect_signalee(tmp_path: Path) -> None:
    code = 'package a;\nimport io.micrometer.core.annotation.Timed;\npublic class S { @Timed("s.run") public void run() {} }\n'
    files = {"pom.xml": _pom("shop", f"{BOOT}:spring-boot-starter-actuator"), "src/main/java/a/App.java": MAIN, "src/main/java/a/S.java": code}
    assert "inactive_annotation" in [a["kind"] for a in extract_metrics(_write(tmp_path, files))["absences"]]
    _write(tmp_path, {"src/main/java/a/C.java": "package a; class C { @Bean TimedAspect t(MeterRegistry r) { return new TimedAspect(r); } }"})
    assert "inactive_annotation" not in [a["kind"] for a in extract_metrics(tmp_path)["absences"]]


def test_point_de_collecte_commente_ignore(tmp_path: Path) -> None:
    r = extract_metrics(_write(tmp_path, {
        "Api.csproj": '<Project Sdk="Microsoft.NET.Sdk.Web"><ItemGroup><PackageReference Include="prometheus-net.AspNetCore" /></ItemGroup></Project>',
        "Program.cs": "app.UseHttpMetrics();\n// app.MapMetrics();\n"}))
    assert r["applications"][0]["exposure"]["status"] == "non" and [p["set"] for p in r["packages"]] == ["HTTP entrant"]


def test_daa_chapitre_supervision(tmp_path: Path) -> None:
    job = "package a;\n@Component public class Nightly { @Scheduled(cron = \"0 0 * * * *\") public void run() {} }\n"
    repo = _write(tmp_path / "shop", {"pom.xml": _pom("shop"), "src/main/java/a/App.java": MAIN, "src/main/java/a/Orders.java": MICROMETER,
                                      "src/main/java/a/Nightly.java": job})
    files = generate_daa(repo, tmp_path / "out")["generated_files"]
    k = json.loads(Path(files["json"]).read_text(encoding="utf-8"))
    md, page = (Path(files[f]).read_text(encoding="utf-8") for f in ("md", "html"))
    assert ". Supervision applicative\n" in md and "`shop.orders`" in md and "Commandes" in md and "`channel` (web, store)" in md
    assert "Aucun ensemble de métriques n'est apporté" in md and ">Métriques spécifiques</h3>" in page
    assert [(x["name"], x["covered_by"]) for x in k["metrics"]["unmetered"]] == [("Nightly.run", None)]
    assert "exploitation.metriques" in {q["topic"] for q in k["questions"]}


def test_daa_dit_l_absence_totale_de_metrique(tmp_path: Path) -> None:
    repo = _write(tmp_path / "shop", {"pom.xml": _pom("shop"), "src/main/java/a/App.java": MAIN})
    md = Path(generate_daa(repo, tmp_path / "out", formats=["md"])["generated_files"]["md"]).read_text(encoding="utf-8")
    assert "Aucune métrique spécifique n'a été lue dans le code" in md and "Aucune métrique lue : ni dans le code" in md
