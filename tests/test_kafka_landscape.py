"""Vue transverse Kafka sur plusieurs dépôts, et les deux lectures qui lui manquaient.

Le parc de test reproduit ce qu'un dossier ``gitlab/`` contient : des dépôts rangés par groupe, un
monodépôt à plusieurs applications, du Java et du C#. Trois défauts y sont posés exprès — un groupe partagé
par deux applications sur le même topic, un topic lu sans producteur, un topic produit sans lecteur — pour
vérifier que la vue les nomme, et seulement eux.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

from docx import Document

from myarchitec.cli import main as cli_main
from myarchitec.repo_mcp.kafka_flow import build_kafka_flow, extract_kafka_flow
from myarchitec.repo_mcp.kafka_landscape import (
    build_kafka_landscape,
    discover_repositories,
    extract_kafka_landscape,
)
from myarchitec.repo_mcp.kafka_polyglot import extract_csharp_kafka, extract_csharp_options_bindings
from myarchitec.repo_mcp.kafka_topics import extract_java_consumer_topics

POM = "<project><artifactId>{name}</artifactId></project>\n"


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _commit(repo: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    git("init", "-q")
    git("add", "-A")
    git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "init")


JAVA_PRODUCER = """package v.api;
import org.springframework.kafka.core.KafkaTemplate;
public class OrderService {
    void place(KafkaTemplate<String, String> kafkaTemplate) {
        kafkaTemplate.send("orders.created", id, json);
        kafkaTemplate.send("orders.audit", id, json);
    }
}
"""

JAVA_LISTENER = """package v.worker;
import org.springframework.kafka.annotation.KafkaListener;
public class PaymentListener {
    @KafkaListener(topics = "payments.received", groupId = "orders-workers")
    public void on(String payment) { }
}
"""

JAVA_CONTAINER = """package l;
import org.springframework.kafka.listener.ContainerProperties;
import org.springframework.kafka.listener.ConcurrentMessageListenerContainer;
public class LegacyConfig {
    public ConcurrentMessageListenerContainer<String, String> orders(ConsumerFactory cf) {
        ContainerProperties props = new ContainerProperties("orders.created");
        props.setGroupId("billing");
        return new ConcurrentMessageListenerContainer<>(cf, props);
    }
}
"""

CS_PROGRAM = """var builder = WebApplication.CreateBuilder(args);
builder.Services.Configure<OrdersOptions>(builder.Configuration.GetSection("Kafka:Orders"));
builder.Services.AddOptions<PaymentsOptions>().Bind(builder.Configuration.GetSection(PaymentsOptions.SectionName));
builder.Services.AddOptions<RatesOptions>().BindConfiguration("Kafka:Rates");
"""

CS_OPTIONS = """namespace Billing;
public class OrdersOptions { public string Topic { get; set; } public string GroupId { get; set; } }
public class PaymentsOptions { public const string SectionName = "Kafka:Payments"; public string Topic { get; set; } }
public class RatesOptions { public string Topic { get; set; } }
"""

CS_WORKER = """using Confluent.Kafka;
using Microsoft.Extensions.Options;
namespace Billing;
public class BillingWorker {
    private readonly IOptions<OrdersOptions> _orders;
    private readonly PaymentsOptions _payments;
    private readonly IOptionsMonitor<RatesOptions> _rates;
    public BillingWorker(IOptions<OrdersOptions> orders, IOptions<PaymentsOptions> payments) {
        _orders = orders; _payments = payments.Value;
    }
    public void Run(IConsumer<string, string> consumer, IConsumer<string, string> ratesConsumer,
                    IProducer<string, string> producer) {
        var config = new ConsumerConfig { GroupId = _orders.Value.GroupId };
        consumer.Subscribe(_orders.Value.Topic);
        ratesConsumer.Subscribe(_rates.CurrentValue.Topic);
        producer.Produce(_payments.Topic, new Message<string, string> { Value = "x" });
    }
}
"""

CS_SETTINGS = json.dumps(
    {"Kafka": {"Orders": {"Topic": "orders.created", "GroupId": "billing"},
               "Payments": {"Topic": "payments.received"}, "Rates": {"Topic": "fx.rates"}}}
)


def make_estate(root: Path) -> Path:
    """``gitlab/`` : ventes/orders (monodépôt api + worker), finance/billing (C#), finance/legacy (Java)."""
    gitlab = root / "gitlab"
    orders = gitlab / "ventes" / "orders"
    _write(orders, "pom.xml", POM.format(name="orders"))
    _write(orders, "apps/api/pom.xml", POM.format(name="api"))
    _write(orders, "apps/api/src/main/java/v/api/OrderService.java", JAVA_PRODUCER)
    _write(orders, "apps/worker/pom.xml", POM.format(name="worker"))
    _write(orders, "apps/worker/src/main/java/v/worker/PaymentListener.java", JAVA_LISTENER)
    _commit(orders)

    billing = gitlab / "finance" / "billing"
    _write(billing, "Billing.csproj", '<Project Sdk="Microsoft.NET.Sdk"></Project>\n')
    _write(billing, "Program.cs", CS_PROGRAM)
    _write(billing, "Options.cs", CS_OPTIONS)
    _write(billing, "BillingWorker.cs", CS_WORKER)
    _write(billing, "appsettings.json", CS_SETTINGS)
    _commit(billing)

    legacy = gitlab / "finance" / "legacy"
    _write(legacy, "pom.xml", POM.format(name="legacy"))
    _write(legacy, "src/main/java/l/LegacyConfig.java", JAVA_CONTAINER)
    _commit(legacy)

    # Bruit : ni un node_modules ni un dossier caché ne sont des dépôts.
    (gitlab / "node_modules" / "x" / ".git").mkdir(parents=True)
    (gitlab / ".cache" / "y" / ".git").mkdir(parents=True)
    return gitlab


def test_les_depots_sont_decouverts_par_groupe_sans_descendre_dedans(tmp_path: Path) -> None:
    gitlab = make_estate(tmp_path)
    found = [p.relative_to(gitlab).as_posix() for p in discover_repositories(gitlab)]
    assert found == ["finance/billing", "finance/legacy", "ventes/orders"]
    assert discover_repositories(gitlab / "ventes" / "orders") == [gitlab / "ventes" / "orders"]


def test_sans_git_chaque_sous_dossier_direct_est_un_depot(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    assert [p.name for p in discover_repositories(tmp_path)] == ["a", "b"]


def test_vue_transverse_du_parc(tmp_path: Path) -> None:
    gitlab = make_estate(tmp_path)
    land = extract_kafka_landscape([gitlab], output_dir=tmp_path / "out")
    topics = {t["name"]: t for t in land["topics"]}

    orders = topics["orders.created"]
    assert [p["application"] for p in orders["producers"]] == ["ventes/orders › api"]
    assert {c["application"]: c["groups"] for c in orders["consumers"]} == {
        "finance/billing": ["billing"],
        "finance/legacy": ["billing"],
    }
    assert orders["cross_repository"] and orders["status"] == "relié"
    payments = topics["payments.received"]
    assert [p["application"] for p in payments["producers"]] == ["finance/billing"]
    assert [(c["application"], c["groups"]) for c in payments["consumers"]] == [
        ("ventes/orders › worker", ["orders-workers"])
    ]
    assert topics["fx.rates"]["status"] == "sans producteur lu"
    assert topics["orders.audit"]["status"] == "sans consommateur lu"

    group = next(g for g in land["consumer_groups"] if g["group"] == "billing")
    assert group["shared"] and [a["application"] for a in group["applications"]] == ["finance/billing", "finance/legacy"]

    codes = {(f["code"], f["subject"]) for f in land["findings"]}
    assert ("KL-GROUP-SHARED-TOPIC", "billing") in codes
    assert ("KL-NO-PRODUCER", "fx.rates") in codes
    assert ("KL-NO-CONSUMER", "orders.audit") in codes
    assert land["findings"][0]["severity"] == "élevée"
    # Un seul groupe dans la configuration du service : c'est celui de ses lectures sans groupe propre.
    assert topics["fx.rates"]["consumers"][0]["groups"] == ["billing"]
    assert land["summary"]["repositories"] == 3 and land["summary"]["unresolved"] == 0
    assert land["coverage"]["complete"]

    files = land["artifacts"]
    assert set(files) == {"json", "md", "html", "docx", "mmd"}
    md = Path(files["md"]).read_text(encoding="utf-8")
    assert "| orders.created | ventes/orders › api | finance/billing [billing], finance/legacy [billing]" in md
    page = Path(files["html"]).read_text(encoding="utf-8")
    assert "KL-GROUP-SHARED-TOPIC" in page and "<script src" not in page and "http" not in page.split("<body>")[1]
    doc = Document(files["docx"])
    assert any("orders.created" in c.text for t in doc.tables for r in t.rows for c in r.cells)
    assert json.loads(Path(files["json"]).read_text(encoding="utf-8"))["summary"]["topics"] == 4
    mermaid = Path(files["mmd"]).read_text(encoding="utf-8")
    assert 't_orders_created -->|billing| a_finance_legacy' in mermaid


def test_un_depot_illisible_figure_avec_son_erreur(tmp_path: Path) -> None:
    gitlab = make_estate(tmp_path)
    empty = tmp_path / "vide"
    empty.mkdir()
    land = extract_kafka_landscape([gitlab, empty], discover=False)
    errored = [r for r in land["repositories"] if r.get("error")]
    assert [r["name"] for r in errored] == ["vide"] and not land["coverage"]["complete"]
    assert "vide" in land["coverage"]["partial_repositories"]


def test_un_releve_partiel_nuance_les_absences() -> None:
    graph = build_kafka_flow(
        [
            {"kind": "kafka_listener", "service": "s", "path": "A.java", "start_line": 3,
             "details": {"annotation": '@KafkaListener(topics = "t1", groupId = "g")'}},
            {"kind": "kafka_producer", "service": "s", "path": "B.java", "start_line": 9,
             "details": {"call": "KafkaTemplate.send", "topic_expression": "name()"}},
        ],
        {},
    )
    land = build_kafka_landscape([("r", graph)])
    finding = next(f for f in land["findings"] if f["code"] == "KL-NO-PRODUCER")
    assert "Relevé partiel dans 1 dépôt(s)" in finding["message"]
    assert land["unresolved"][0]["repository"] == "r"


def test_groupe_partage_sur_des_topics_differents_est_un_constat_moyen() -> None:
    def graph(topic: str) -> dict:
        return build_kafka_flow(
            [{"kind": "kafka_listener", "service": "s", "path": "A.java", "start_line": 1,
              "details": {"annotation": f'@KafkaListener(topics = "{topic}", groupId = "commun")',
                          "group_id": "commun"}}],
            {},
        )

    land = build_kafka_landscape([("a", graph("t1")), ("b", graph("t2"))])
    assert [(f["code"], f["severity"]) for f in land["findings"] if f["subject"] == "commun"] == [
        ("KL-GROUP-SHARED", "moyenne")
    ]


# --- Conteneurs Java déclarés en code ------------------------------------------------------------


def test_conteneur_java_declare_en_code() -> None:
    entries = extract_java_consumer_topics(
        JAVA_CONTAINER.replace('"orders.created"', '"orders.created", ORDERS_V2, Pattern.compile("x.*")')
        .replace("public class LegacyConfig {", 'public class LegacyConfig {\n    static final String ORDERS_V2 = "orders.v2";'),
        "LegacyConfig", "L.java",
    )
    got = [(e["details"].get("topic") or e["details"].get("topic_pattern"), e["details"].get("group")) for e in entries]
    assert got == [("orders.created", "billing"), ("orders.v2", "billing"), ("x.*", "billing")]


def test_fabrique_create_container_et_deux_groupes_dans_une_methode() -> None:
    code = """import org.springframework.kafka.config.ConcurrentKafkaListenerContainerFactory;
class C {
    Object a(ConcurrentKafkaListenerContainerFactory<String, String> factory) {
        var c = factory.createContainer("stock.updated");
        c.getContainerProperties().setGroupId("stock");
        return c;
    }
    Object b(ConcurrentKafkaListenerContainerFactory<String, String> factory) {
        var x = factory.createContainer("a.t");
        x.getContainerProperties().setGroupId("g1");
        var y = factory.createContainer("b.t");
        y.getContainerProperties().setGroupId("g2");
        return x;
    }
    Object c(Builder builder) { return builder.createContainer("pas.un.topic"); }
}
"""
    entries = extract_java_consumer_topics(code, "C", "C.java")
    got = [(e["details"]["topic"], e["details"].get("group")) for e in entries]
    # Deux groupes dans la même méthode : aucun n'est attribué plutôt que le mauvais.
    assert got == [("stock.updated", "stock"), ("a.t", None), ("b.t", None)]


# --- C# : IOptions<T> ----------------------------------------------------------------------------


def test_liaisons_d_options_csharp() -> None:
    found = extract_csharp_options_bindings(
        CS_PROGRAM + 'var r = cfg.GetSection("Kafka:Fx").Get<FxOptions>();\nservices.Configure<N>(nameof(N));\n',
        "Program", "Program.cs",
    )
    assert [(e["details"]["options_type"], e["details"].get("section") or e["details"].get("section_expression"))
            for e in found] == [
        ("OrdersOptions", "Kafka:Orders"),
        ("PaymentsOptions", "PaymentsOptions.SectionName"),
        ("RatesOptions", "Kafka:Rates"),
        ("FxOptions", "Kafka:Fx"),
    ]


def test_options_csharp_sans_liaison_restent_non_resolues_avec_la_raison(tmp_path: Path) -> None:
    _write(tmp_path, "App.csproj", '<Project Sdk="Microsoft.NET.Sdk"></Project>\n')
    _write(tmp_path, "BillingWorker.cs", CS_WORKER)
    _write(tmp_path, "appsettings.json", CS_SETTINGS)
    graph = extract_kafka_flow(tmp_path)
    reasons = " ".join(u["reason"] for u in graph["unresolved"])
    assert "IOptions<OrdersOptions> : aucune liaison Configure<OrdersOptions>/Bind lue dans le dépôt" in reasons
    assert not [e for e in graph["edges"] if e["kind"] != "configures"]


def test_options_csharp_liees_a_deux_sections_ne_se_departagent_pas(tmp_path: Path) -> None:
    _write(tmp_path, "App.csproj", '<Project Sdk="Microsoft.NET.Sdk"></Project>\n')
    _write(tmp_path, "Program.cs", CS_PROGRAM + 'services.Configure<OrdersOptions>(cfg.GetSection("Kafka:Autre"));\n')
    _write(tmp_path, "BillingWorker.cs", CS_WORKER)
    _write(tmp_path, "appsettings.json", CS_SETTINGS)
    graph = extract_kafka_flow(tmp_path)
    reasons = " ".join(u["reason"] for u in graph["unresolved"])
    assert "IOptions<OrdersOptions> lié à plusieurs sections : Kafka:Autre, Kafka:Orders" in reasons


def test_options_csharp_detail_de_lecture() -> None:
    entries = extract_csharp_kafka(CS_WORKER, "BillingWorker", "BillingWorker.cs")
    details = {e["details"].get("call"): e["details"] for e in entries}
    assert details["IProducer.Produce"]["options_type"] == "PaymentsOptions"
    assert details["IProducer.Produce"]["options_member"] == "Topic"
    assert details["GroupId"]["options_type"] == "OrdersOptions"


def test_cli_kafka_landscape(tmp_path: Path, capsys) -> None:
    gitlab = make_estate(tmp_path)
    code = cli_main(["kafka-landscape", str(gitlab), "--out", str(tmp_path / "o"), "--format", "md,json"])
    out = capsys.readouterr().out
    assert code == 0
    assert "3 dépôt(s)" in out and "KL-GROUP-SHARED-TOPIC" in out
    assert (tmp_path / "o" / "kafka-landscape.md").is_file()
    assert not (tmp_path / "o" / "kafka-landscape.docx").exists()


def test_discover_repositories_supports_slnx_pro_and_gitlab_ci(tmp_path: Path) -> None:
    """A3 : découverte automatique des dépôts .slnx (.NET 9), .pro (Qt) et .gitlab-ci.yml sans .git."""
    from myarchitec.repo_mcp.kafka_landscape import discover_repositories

    (tmp_path / "DomainA" / "svc-slnx").mkdir(parents=True)
    (tmp_path / "DomainA" / "svc-slnx" / "App.slnx").write_text("<Solution />\n", encoding="utf-8")
    (tmp_path / "DomainA" / "svc-qt").mkdir(parents=True)
    (tmp_path / "DomainA" / "svc-qt" / "App.pro").write_text("TEMPLATE = app\n", encoding="utf-8")
    (tmp_path / "DomainB" / "svc-xslt").mkdir(parents=True)
    (tmp_path / "DomainB" / "svc-xslt" / ".gitlab-ci.yml").write_text("stages: [build]\n", encoding="utf-8")

    found = sorted(p.name for p in discover_repositories(tmp_path))
    assert found == ["svc-qt", "svc-slnx", "svc-xslt"]


def test_enrich_landscape_with_plain_text_topics_list(tmp_path: Path) -> None:
    """A4 : enrich_landscape_with_cluster accepte une liste brute .txt (kafka-topics --list)."""
    from myarchitec.repo_mcp.kafka_landscape import build_kafka_landscape, enrich_landscape_with_cluster

    landscape = build_kafka_landscape(
        [
            (
                "svc-a",
                {
                    "has_kafka": True,
                    "services": [
                        {
                            "name": "svc-a",
                            "produces": [],
                            "consumes": ["orders.created", "ghost.topic"],
                            "configures": [],
                            "consumer_groups": [{"group": "grp-a"}],
                            "unresolved": 0,
                        }
                    ],
                    "topics": ["orders.created", "ghost.topic"],
                    "edges": [
                        {"kind": "consumes", "service": "svc-a", "topic": "orders.created", "sites": ["A.java:1"], "groups": ["grp-a"]},
                        {"kind": "consumes", "service": "svc-a", "topic": "ghost.topic", "sites": ["A.java:2"], "groups": ["grp-a"]},
                    ],
                    "unresolved": [],
                    "coverage": {"complete": True, "reasons": []},
                },
            )
        ]
    )
    txt = tmp_path / "topics.txt"
    txt.write_text("# comment\norders.created\n__consumer_offsets\nexternal.topic\n", encoding="utf-8")

    enrich_landscape_with_cluster(landscape, txt)
    cr = landscape["cluster_runtime"]
    assert cr["source_format"] == "topic_list_txt"
    assert cr["broker_topics_count"] == 3
    assert cr["matched_code_topics_count"] == 1
    assert cr["code_only_topics"] == ["ghost.topic"]
    no_prod = {f["subject"]: f for f in landscape["findings"] if f["code"] == "KL-NO-PRODUCER"}
    assert no_prod["orders.created"]["broker_present"] is True
    assert "[présent sur le broker]" in no_prod["orders.created"]["message"]
    assert no_prod["ghost.topic"]["broker_present"] is False
    assert "[absent du snapshot broker]" in no_prod["ghost.topic"]["message"]
