"""Cohérence entre dépôts : carte des échanges, bases partagées, versions et écarts acceptés."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from myarchitec.application_dossier import generate_application_dossiers
from myarchitec.common.errors import AuditError
from myarchitec.portfolio import analyze_portfolio
from myarchitec.repo_mcp.application_map import application_view, build_application_map, map_root
from myarchitec.repo_mcp.coherence import COHERENCE_FILENAME, coherence_summary, load_target, measure_coherence
from myarchitec.repo_mcp.rabbit_links import extract_rabbit_links
from myarchitec.repo_mcp.shared_data import database_addresses, shared_databases
from myarchitec.repo_mcp.system_landscape import extract_system_landscape

TODAY = date(2026, 12, 25)
POM = "<project><modelVersion>4.0.0</modelVersion><parent><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-parent</artifactId>" \
      "<version>{1}</version></parent><groupId>org.shop</groupId><artifactId>{0}</artifactId><version>1</version></project>\n"


def _write(root: Path, files: dict[str, str]) -> Path:
    for name, body in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return root


def _shop(root: Path, versions: dict[str, str], extra: dict[str, str] | None = None) -> Path:
    """Une vitrine qui appelle les autres : tous les dépôts forment une même application."""
    front, *others = versions
    calls = "".join(f'  String u{i} = "http://{o}/items";\n' for i, o in enumerate(others))
    return _write(root, {f"{front}/src/main/java/Client.java": f"class Client {{\n{calls}}}\n",
                         **{f"{r}/pom.xml": POM.format(r, v) for r, v in versions.items()},
                         **{f"{r}/.git/HEAD": "ref: refs/heads/main\n" for r in versions}, **(extra or {})})


def _measure(root: Path, target: dict | None = None) -> dict:
    amap = map_root(root, label="shop")
    view = application_view(amap, amap["applications"][0]["name"])
    return measure_coherence(root, view["parts"], view["links"], target, today=TODAY)


def _http(root: Path) -> tuple[set, set]:
    links = {(x["source"], x["target"]) for x in build_application_map(root)["links"] if x["kind"] == "http"}
    return links, {(e["source"], e["target"]) for e in extract_system_landscape([root])["edges"] if e["kind"] == "http"}


# --- Carte des échanges --------------------------------------------------------------------------


def test_both_views_give_the_same_links(tmp_path: Path) -> None:
    root = _shop(tmp_path / "src", {"gateway": "3.5.1", "orders": "3.5.1"}, {
        "gateway/src/main/resources/application.yml": "routes:\n  - uri: lb://stock\n",
        "stock/.git/HEAD": "ref: refs/heads/main\n", "stock/docker/stock/Dockerfile": "FROM golang:1.22\n", "stock/docker/db/Dockerfile": "FROM mysql:8.0\n",
        "stock/main.go": "package main\n",
        "orders/test/server.py": 'URL = "http://gateway/orders"\n'})
    dossier, system = _http(root)
    assert dossier == system == {("gateway", "orders"), ("gateway", "stock")}, "dépôt Go sans manifeste gardé, appel d'un test ignoré"
    assert [p["name"] for p in build_application_map(root)["parts"]] == ["gateway", "orders", "stock"], "un dépôt reste un seul composant dans sa copie"


def test_address_assembled_in_the_code(tmp_path: Path) -> None:
    root = _shop(tmp_path / "src", {"front": "3.5.1", "orders": "3.5.1", "payment": "3.5.1"}, {
        "orders/src/main/java/Uris.java": 'class Uris {\n  URI pay() { return uri(new Host("payment")); }\n  URI uri(Host h) { return URI.create("http://" + h); }\n}\n',
        "payment/src/main/java/Names.java": 'class Names {\n  String kind = "orders";\n}\n'})
    link = next(x for x in build_application_map(root)["links"] if x["source"] == "orders")
    assert link["target"] == "payment" and "assemblée" in link["label"] and link["sends"] == ["orders/src/main/java/Uris.java:2"]
    assert ("payment", "orders") not in _http(root)[0], "un nom de service seul ne prouve pas un appel"


def test_rabbitmq_links(tmp_path: Path) -> None:
    root = _write(tmp_path, {
        "ship/Send.java": 'class Send { RabbitTemplate rabbitTemplate;\n  void a() { rabbitTemplate.convertAndSend("tasks", x); }\n'
                          '  void b() { rabbitTemplate.convertAndSend(Names.EXCHANGE, "order.paid.fr", x); }\n  void c() { rabbitTemplate.convertAndSend(unknown, x); }\n}\n',
        "ship/Names.java": 'class Names { static final String EXCHANGE = "events"; }\n',
        "ship/Chat.java": 'class Chat { SimpMessagingTemplate t; void a() { t.convertAndSend("audit", x); } }\n',
        "queue/Config.java": 'class Config { // amqp\n  final String queueName = "tasks";\n  void c() { container.setQueueNames(this.queueName); }\n}\n',
        "bill/Listen.java": '@RabbitListener(bindings = @QueueBinding(value = @Queue("bills"), exchange = @Exchange(value = "events", type = "topic"), key = "order.paid.#"))\nvoid on() {}\n',
        "mail/Listen.java": 'class L {\n  @RabbitListener(queues = "${mail.queue}")\n  void on() {}\n  @RabbitListener(queues = "audit")\n  void b() {}\n}\n',
        "mail/application.yml": "mail:\n  queue: mails\n",
        "mail/Bind.java": 'class Bind { // rabbit\n  @Bean Queue mails() { return new Queue("mails"); }\n  @Bean TopicExchange ex() { return new TopicExchange("events"); }\n'
                          '  @Bean Binding b() { return BindingBuilder.bind(mails()).to(ex()).with("order.cancelled"); }\n}\n'})
    links = extract_rabbit_links({n: [root / n] for n in ("ship", "queue", "bill", "mail")})
    assert {(x["source"], x["target"], x["queue"]) for x in links} == {("ship", "queue", "tasks"), ("ship", "bill", "bills")}


def test_same_database_name_on_two_servers_is_not_shared(tmp_path: Path) -> None:
    def shared(**urls: str) -> list[list[str]]:
        for name, url in urls.items():
            _write(tmp_path, {f"{name}/application.properties": f"url={url}\n"})
        folders = {n: [tmp_path / n] for n in urls}
        return [d["applications"] for d in shared_databases({n: database_addresses(f[0]) for n, f in folders.items()}, folders)]

    assert shared(carts="mongodb://${db:carts-db}:27017/data", orders="mongodb://${db:orders-db}:27017/data") == []
    assert shared(a="jdbc:postgresql://u:p@pg:5432/core", b="Host=pg;Port=5432;Database=core", c="jdbc:postgresql://other/core") == [["a", "b"]]
    assert shared(a="jdbc:oracle:thin:@ora:1521/SI", b="jdbc:oracle:thin:@//ora:1521/SI") == [["a", "b"]]
    assert shared(a="jdbc:postgresql://pg/core", b="jdbc:postgresql://${DB_HOST}/core") == [["a", "b"]], "serveur inconnu : signalé, à vérifier"


# --- Mesure --------------------------------------------------------------------------------------


def test_majority_is_the_reference_but_not_the_goal(tmp_path: Path) -> None:
    root = _shop(tmp_path / "src", {"front": "2.0.4", "orders": "1.5.4", "stock": "1.5.0", "bills": "1.5.0"})
    result = _measure(root)
    boot = next(m for m in result["measures"] if m["subject"] == "spring-boot")
    assert (boot["reference"], boot["basis"], boot["aligned"], boot["compared"]) == ("1.5", "majority", 3, 4), "un correctif d'écart n'est pas une incohérence"
    (gap,) = [g for g in result["gaps"] if g["subject"] == "spring-boot"]
    assert gap["parts"] == ["front"] and gap["evidence"] == ["front/pom.xml:1"] and "Ne pas revenir" in gap["advice"]


def test_two_repositories_have_no_majority(tmp_path: Path) -> None:
    result = _measure(_shop(tmp_path / "src", {"front": "3.4.0", "orders": "3.5.0"}))
    stack = coherence_summary(result)[0]
    assert stack["without_reference"] == ["Spring Boot"] and not [g for g in result["gaps"] if g["subject"] == "spring-boot"]


def test_declared_target_and_accepted_gap(tmp_path: Path) -> None:
    root = _shop(tmp_path / "src", {"front": "3.5.1", "orders": "3.4.0", "stock": "3.4.2"})
    target = 'reference:\n  spring-boot: "3.5"\naccepted:\n  - subject: spring-boot\n    repositories: [stock]\n    reason: Remplacé en mars\n    review: {}\n'
    _write(root, {COHERENCE_FILENAME: target.format("2027-03-31")})
    repos = ["front", "orders", "stock"]
    result = _measure(root, load_target([root], repos))
    assert [g["parts"] for g in result["gaps"]] == [["orders"]] and [g["parts"] for g in result["accepted"]] == [["stock"]]
    _write(root, {COHERENCE_FILENAME: target.format("2026-06-30")})
    result = _measure(root, load_target([root], repos))
    assert not result["accepted"] and any(g["parts"] == ["stock"] and g["accepted"]["expired"] for g in result["gaps"]), "revue dépassée : l'écart revient"


@pytest.mark.parametrize(("text", "message"), [
    ("reference:\n  spring-bot: \"3.5\"\n", "spring-bot"), ("reference:\n  spring-boot: 3.10\n", "guillemets"), ("reference:\n  java: récente\n", "version attendue"),
    ("accepted:\n  - subject: java\n", "reason"), ("accepted:\n  - {subject: java, reason: x, repositories: [absent]}\n", "absent"),
    ("accepted:\n  - {subject: java, reason: x, review: bientôt}\n", "AAAA-MM-JJ"), ("versions: {}\n", "reference"), ("- a\n", "reference"), ("a: [\n", "YAML")])
def test_a_wrong_target_is_refused(tmp_path: Path, text: str, message: str) -> None:
    _write(tmp_path, {COHERENCE_FILENAME: text})
    with pytest.raises(AuditError, match=message):
        load_target([tmp_path], ["front"])


def test_data_and_loops(tmp_path: Path) -> None:
    root = _shop(tmp_path / "src", {"front": "3.5.1", "orders": "3.5.1", "delivery": "3.5.1"}, {
        "orders/src/main/resources/schema.sql": "CREATE TABLE orders (id INT PRIMARY KEY);\n",
        "orders/src/main/java/Back.java": 'class Back { String u = "http://front/hook"; }\n',
        "delivery/src/main/resources/schema.sql": "CREATE TABLE deliveries (order_id INT,\n FOREIGN KEY (order_id) REFERENCES orders(id));\n"})
    gaps = {g["subject"]: g for g in _measure(root)["gaps"]}
    assert gaps["data"]["parts"] == ["delivery"] and gaps["data"]["severity"] == "élevée", "le propriétaire de la table n'est pas en écart"
    assert gaps["calls"]["parts"] == ["front", "orders"]


def test_documents_tell_the_coherence(tmp_path: Path) -> None:
    root, out = _shop(tmp_path / "src", {"front": "3.4.0", "orders": "3.5.0", "stock": "3.5.0"}), tmp_path / "out"
    result = analyze_portfolio(root, out, analyze=lambda repo, folder: {})
    text = Path(result["applications"][0]["files"]["md"]).read_text(encoding="utf-8")
    assert "Ce qui tient ensemble, ce qui diverge" in text and "3.4.0 (écart)" in text and "front/pom.xml:1" in text
    page = (out / "index.html").read_text(encoding="utf-8")
    assert "Cohérence des applications" in page and "2 sur 3" in page
    _write(out, {COHERENCE_FILENAME: "accepted:\n  - {subject: spring-boot, reason: Pilote}\n"})
    generate_application_dossiers(root, out)
    assert "Les écarts acceptés" in Path(result["applications"][0]["files"]["md"]).read_text(encoding="utf-8"), "le fichier se place aussi dans la sortie"
