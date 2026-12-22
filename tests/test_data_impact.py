"""Lot 6 : tables touchées par une PR, risques de migration, graphe 2.1 et base partagée à la table."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import jsonschema
import pytest

from myarchitec.cli import main as cli_main, run_analyze
from myarchitec.common.export_schemas import default_schemas_dir
from myarchitec.common.graph_models import UnifiedArchitectureGraph
from myarchitec.repo_mcp.system_landscape import extract_system_landscape
from myarchitec.report_mcp.doc_impact import compute_documentation_impact, render_pr_impact_markdown
from myarchitec.report_mcp.graph_builder import build_unified_graph

POM = "<project><artifactId>shop</artifactId><dependencies><dependency><groupId>org.springframework.boot</groupId>" \
      "<artifactId>spring-boot-starter-data-jpa</artifactId></dependency><dependency><groupId>org.postgresql</groupId>" \
      "<artifactId>postgresql</artifactId></dependency></dependencies></project>\n"
ORDER = """package a;
import jakarta.persistence.*;
@Entity @Table(name = "orders")
public class Order {
  @Id private Long id;
  @Column(name = "ref") private String ref;
%s}
"""
REPO = "package a;\npublic interface OrderStore extends JpaRepository<Order, Long> {\n  Order findByRef(String ref);%s\n}\n"
CTRL = """package a;
@RestController @RequestMapping("/orders") public class OrderController {
  private final OrderStore store;
  public OrderController(OrderStore store) { this.store = store; }
  @GetMapping("/{ref}") public Order get(@PathVariable String ref) { return store.findByRef(ref); }
}
"""
SRC = "src/main/java/a"
MIG = "src/main/resources/db/migration"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args], check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, files: dict[str, str | None], message: str = "c") -> str:
    for rel, text in files.items():
        p = repo / rel
        if text is None:
            p.unlink()
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "shop"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _commit(root, {"pom.xml": POM, f"{SRC}/Order.java": ORDER % "", f"{SRC}/OrderStore.java": REPO % "", f"{SRC}/OrderController.java": CTRL,
                   f"{MIG}/V1__init.sql": "CREATE TABLE orders (id BIGINT PRIMARY KEY, ref VARCHAR(20));\n"})
    return root


def _impact(repo: Path, baseline: Path, base: str = "HEAD~1", **kw) -> dict:
    return compute_documentation_impact(repo, baseline, base_ref=base, **kw)


@pytest.fixture()
def baseline(repo: Path, tmp_path: Path) -> Path:
    out = tmp_path / "baseline"
    run_analyze(str(repo), output_dir=out, profile="full")
    return out


def _table(res: dict, name: str = "orders") -> dict:
    return next(t for t in res["data_impact"]["tables"] if t["table"] == name)


def test_colonne_ajoutee_avec_sa_migration(repo: Path, baseline: Path) -> None:
    _commit(repo, {f"{SRC}/Order.java": ORDER % '  @Column(name = "note", nullable = false) private String note;\n',
                   f"{MIG}/V2__note.sql": "ALTER TABLE orders ADD COLUMN note VARCHAR(50) NOT NULL;\n"})
    res = _impact(repo, baseline)
    t = _table(res)
    assert (t["change"], [c["kind"] for c in t["code"]], [c["kind"] for c in t["database"]]) == ("modified", ["column_added"], ["column_created"])
    assert t["code"][0]["evidence"] == f"{SRC}/Order.java:7" and t["database"][0]["evidence"] == f"{MIG}/V2__note.sql:1"
    assert [(r["severity"], r["kind"]) for r in t["risks"]] == [("medium", "required_without_default")]
    assert res["data_impact"]["introduced_mismatches"] == [] and res["summary"]["schema_risks_high"] == 0
    # Le cas d'usage qui atteint la table est signalé, sans être déclaré périmé.
    assert t["spec_items"] and set(t["spec_items"]) <= {s["id"] for s in [*res["possibly_impacted_specs"], *res["stale_specs"]]}
    md = render_pr_impact_markdown(res)
    assert "### Tables touchées" in md and "`note`" in md and f"`{MIG}/V2__note.sql:1`" in md


def test_colonne_sans_migration_bloque_sur_demande(repo: Path, baseline: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _commit(repo, {f"{SRC}/Order.java": ORDER % '  @Column(name = "note") private String note;\n'})
    args = ["impact-pr", str(repo), "--baseline", str(baseline), "--base", "HEAD~1"]
    assert cli_main(args) == 0
    assert "Écart introduit entre le code et les scripts" in capsys.readouterr().out
    assert cli_main([*args, "--fail-on-schema-risk"]) == 2
    assert cli_main([*args, "--fail-on-schema-risk", "--no-data-impact"]) == 0


def test_suppression_en_base_et_migration_deja_appliquee(repo: Path, baseline: Path) -> None:
    _commit(repo, {f"{SRC}/Order.java": (ORDER % "").replace('  @Column(name = "ref") private String ref;\n', ""),
                   f"{MIG}/V2__drop.sql": "ALTER TABLE orders DROP COLUMN ref;\n"})
    t = _table(_impact(repo, baseline))
    assert [(r["kind"], r["severity"], r["evidence"]) for r in t["risks"]] == [("data_loss", "high", f"{MIG}/V2__drop.sql:1")]
    _commit(repo, {f"{MIG}/V1__init.sql": "CREATE TABLE orders (id BIGINT PRIMARY KEY, ref VARCHAR(40));\n"})
    (m,) = _impact(repo, baseline)["data_impact"]["migrations"]
    assert m["kind"] == "applied_migration_edited" and "modifiée" in m["detail"]


def test_renommages_prouves_par_le_champ_ou_l_entite(repo: Path, baseline: Path) -> None:
    _commit(repo, {f"{SRC}/Order.java": (ORDER % "").replace('"ref"', '"reference"').replace('"orders"', '"purchase"'),
                   f"{MIG}/V2__r.sql": "ALTER TABLE orders RENAME COLUMN ref TO reference;\nALTER TABLE orders RENAME TO purchase;\n"})
    res = _impact(repo, baseline)
    t = _table(res, "purchase")
    assert (t["change"], t["before"]) == ("renamed", "orders")
    assert [c["kind"] for c in t["code"]] == ["table_renamed", "column_renamed"]
    assert [(c["kind"], c["evidence"]) for c in t["database"]] == [("table_renamed", f"{MIG}/V2__r.sql:2"), ("column_renamed", f"{MIG}/V2__r.sql:1")]
    assert t["risks"] == []  # renommer ne perd rien
    assert res["data_impact"]["introduced_mismatches"] == []


def test_depot_d_acces_modifie_sans_changement_de_table(repo: Path, baseline: Path) -> None:
    _commit(repo, {f"{SRC}/OrderStore.java": REPO % "\n  Order findFirstByOrderByIdDesc();"})
    res = _impact(repo, baseline)
    t = _table(res)
    assert (t["change"], t["code"], t["access"][0]["component"]) == ("access", [], "OrderStore")
    assert (res["summary"]["tables_changed_count"], res["summary"]["tables_accessed_count"]) == (0, 1)


def test_ce_que_main_a_gagne_n_est_pas_retire_par_la_pr(repo: Path, baseline: Path) -> None:
    _git(repo, "checkout", "-q", "-b", "pr")
    _commit(repo, {f"{SRC}/Other.java": "package a;\npublic class Other { public int x() { return 1; } }\n"})
    _git(repo, "checkout", "-q", "main")
    _commit(repo, {f"{MIG}/V2__more.sql": "CREATE TABLE invoice (id BIGINT PRIMARY KEY);\nALTER TABLE orders ADD COLUMN extra INT;\n"})
    res = _impact(repo, baseline, base="main", head_ref="pr")
    assert res["data_impact"]["tables"] == [] and res["summary"]["changed_files"] == 1


def test_commit_sans_effet_sur_les_donnees(repo: Path, baseline: Path) -> None:
    before = _git(repo, "worktree", "list")
    _commit(repo, {"README.md": "x\n"})
    res = _impact(repo, baseline)
    assert res["data_impact"]["analyzed"] is False and res["data_impact"]["tables"] == []
    assert _git(repo, "status", "--porcelain") == "" and _git(repo, "worktree", "list").split()[0] == before.split()[0]


def test_stale_applique_a_l_entite(repo: Path, baseline: Path, tmp_path: Path) -> None:
    _commit(repo, {f"{SRC}/Order.java": ORDER % '  @Column(name = "note") private String note;\n'})
    _impact(repo, baseline, apply_stale=True, output_dir=tmp_path / "o")
    graph = json.loads((tmp_path / "o" / "myarchitec-graph.json").read_text(encoding="utf-8"))
    assert [n["qualification"] for n in graph["nodes"] if n["kind"] == "data_entity"] == ["STALE"]


def test_modification_prouvee_par_l_alter_et_migration_sans_prefixe(repo: Path, baseline: Path) -> None:
    _commit(repo, {f"{MIG}/20260101__x.sql": "CREATE TABLE stock (id INT, qty INT NOT NULL, old INT);\n"})
    _commit(repo, {f"{MIG}/20260102__y.sql": "ALTER TABLE stock\n  ALTER COLUMN qty DROP NOT NULL,\n  DROP COLUMN old;\n"})
    t = _table(_impact(repo, baseline), "stock")
    assert [(c["kind"], c["column"], c["evidence"]) for c in t["database"]] == [
        ("column_dropped", "old", f"{MIG}/20260102__y.sql:3"), ("nullability_changed", "qty", f"{MIG}/20260102__y.sql:2")]
    assert [r["kind"] for r in t["risks"]] == ["data_loss"]


def test_schema_oublie_parmi_plusieurs_moteurs(repo: Path, baseline: Path) -> None:
    ddl = "CREATE TABLE orders (id BIGINT PRIMARY KEY, ref VARCHAR(20){0});\n"
    db = "src/main/resources/db"
    _commit(repo, {f"{MIG}/V1__init.sql": None, f"{db}/h2/schema.sql": ddl.format(""), f"{db}/postgres/schema.sql": ddl.format("")})
    _commit(repo, {f"{SRC}/Order.java": ORDER % '  @Column(name = "note") private String note;\n', f"{db}/h2/schema.sql": ddl.format(", note VARCHAR(9)")})
    (m,) = _impact(repo, baseline)["data_impact"]["introduced_mismatches"]
    assert (m["severity"], m["column"]) == ("medium", "note") and m["detail"].endswith(f"Schéma(s) à compléter : {db}/postgres.")


def test_mono_composant_ne_perime_que_ce_qui_est_touche(repo: Path, baseline: Path) -> None:
    _commit(repo, {f"{SRC}/Other.java": "package a;\npublic class Other { public int x() { return 1; } }\n"})
    res = _impact(repo, baseline)
    assert res["stale_specs"] == [] and res["possibly_impacted_specs"]


def test_supprimee_puis_recreee_perd_ses_donnees(repo: Path, baseline: Path) -> None:
    _commit(repo, {f"{MIG}/V2__r.sql": "ALTER TABLE orders DROP COLUMN ref;\nALTER TABLE orders ADD COLUMN ref VARCHAR(20);\n"})
    t = _table(_impact(repo, baseline))
    assert [c["kind"] for c in t["database"]] == ["column_recreated"] and t["risks"][0]["evidence"] == f"{MIG}/V2__r.sql:1"
    _commit(repo, {f"{MIG}/V3__t.sql": "DROP TABLE orders;\nCREATE TABLE orders (id BIGINT PRIMARY KEY, ref VARCHAR(20));\n"})
    t = _table(_impact(repo, baseline))
    assert [c["kind"] for c in t["database"]] == ["table_recreated"] and [r["kind"] for r in t["risks"]] == ["data_loss"]
    # La perte déjà fusionnée n'est pas répétée sur la PR suivante.
    _commit(repo, {f"{MIG}/V4__n.sql": "ALTER TABLE orders ADD COLUMN extra INT;\n"})
    t = _table(_impact(repo, baseline))
    assert [c["kind"] for c in t["database"]] == ["column_created"] and t["risks"] == []


def test_module_deplace_sans_changement_de_table(repo: Path, baseline: Path) -> None:
    old = {p.relative_to(repo).as_posix(): p.read_text(encoding="utf-8") for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts}
    _commit(repo, {**{f"modules/core/{k}": v for k, v in old.items()}, **{k: None for k in old}})
    data = _impact(repo, baseline)["data_impact"]
    assert [t for t in data["tables"] if t["change"] != "access"] == [] and data["introduced_mismatches"] == [] and data["migrations"] == []


def test_migration_ef_core_renommage_et_suppression(tmp_path: Path) -> None:
    repo, base = tmp_path / "net", tmp_path / "b"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    entity = "using System.ComponentModel.DataAnnotations;\nnamespace A;\npublic class Item {{ public int Id {{ get; set; }} {0} }}\n"
    ctx = "namespace A;\npublic class Db : DbContext {{ public DbSet<Item> Items {{ get; set; }} }}\n".replace("{{", "{").replace("}}", "}")
    snap = ('[DbContext(typeof(Db))]\npartial class DbModelSnapshot : ModelSnapshot {{ protected override void BuildModel(ModelBuilder modelBuilder) {{\n'
            'modelBuilder.Entity("A.Item", b => {{ b.Property<int>("Id").HasColumnType("integer"); {0} b.HasKey("Id"); b.ToTable("Items"); }}); }} }}\n')
    prop = 'b.Property<string>("{0}").IsRequired().HasColumnType("text"); '
    _commit(repo, {"A.csproj": "<Project/>", "Item.cs": entity.format("public string Code { get; set; } public string Old { get; set; }"), "Db.cs": ctx,
                   "Migrations/DbModelSnapshot.cs": snap.format(prop.format("Code") + prop.format("Old"))})
    base.mkdir()
    (base / "dat-knowledge.json").write_text('{"component_id": "net", "component_name": "net"}', encoding="utf-8")
    _commit(repo, {"Item.cs": entity.format("public string Sku { get; set; }"), "Migrations/DbModelSnapshot.cs": snap.format(prop.format("Sku")),
                   "Migrations/2_X.cs": 'partial class X : Migration { protected override void Up(MigrationBuilder migrationBuilder) {\n'
                                        'migrationBuilder.RenameColumn(name: "Code", table: "Items", newName: "Sku");\n'
                                        'migrationBuilder.DropColumn(name: "Old", table: "Items"); }\n'
                                        'protected override void Down(MigrationBuilder migrationBuilder) { migrationBuilder.DropColumn(name: "Sku", table: "Items"); } }\n'})
    t = _table(_impact(repo, base), "Items")
    assert [(c["kind"], c["column"], c["evidence"]) for c in t["database"]] == [
        ("column_dropped", "Old", "Migrations/2_X.cs:3"), ("column_renamed", "Sku", "Migrations/2_X.cs:2")]
    assert [r["detail"] for r in t["risks"]] == ["La colonne « Items.Old » est supprimée en base : ses données sont perdues sans reprise."]


# --- Graphe 2.0 <-> 2.1 --------------------------------------------------------------------------
def test_graphe_relie_specification_entite_et_base(baseline: Path) -> None:
    graph = json.loads((baseline / "myarchitec-graph.json").read_text(encoding="utf-8"))
    jsonschema.validate(graph, json.loads((default_schemas_dir() / "myarchitec-graph.schema.json").read_text(encoding="utf-8")))
    entity = next(n for n in graph["nodes"] if n["kind"] == "data_entity")
    assert (entity["label"], entity["attributes"]["table"], entity["sources"][0]["file"]) == ("Order", "orders", f"{SRC}/Order.java")
    kinds = {(e["kind"], e["source_id"].split(":")[0], e["target_id"]) for e in graph["edges"] if entity["id"] in (e["source_id"], e["target_id"])}
    assert ("accesses", "spec", entity["id"]) in kinds and ("stored_in", "entity", "store:postgresql") in kinds


def test_graphe_2_1_vers_2_0_et_retour(repo: Path, baseline: Path, tmp_path: Path) -> None:
    old_schema = json.loads((Path(__file__).parent / "fixtures" / "myarchitec-graph-2.0.schema.json").read_text(encoding="utf-8"))
    new_file = baseline / "myarchitec-graph.json"
    new = json.loads(new_file.read_text(encoding="utf-8"))
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(new, old_schema)

    # 2.1 -> 2.0 : valide pour l'ancien schéma, et identique à un graphe construit sans le DAA.
    old_file = tmp_path / "old" / "myarchitec-graph.json"
    assert cli_main(["graph", "migrate", str(baseline), "--schema-version", "2.0", "--out", str(old_file)]) == 0
    old = json.loads(old_file.read_text(encoding="utf-8"))
    jsonschema.validate(old, old_schema)
    keep = ("nodes", "edges", "stats", "source_artifacts")
    (baseline / "daa" / "daa-knowledge.json").rename(tmp_path / "daa.json")
    without = build_unified_graph(baseline, write_file=False, return_graph=True)["graph"].model_dump(mode="json")
    assert {k: old[k] for k in keep} == {k: without[k] for k in keep}

    # 2.0 -> 2.1 : un ancien graphe se lit, sert de référence à impact-pr, et la migration rend tout.
    assert UnifiedArchitectureGraph.model_validate(old).schema_version == "2.0"
    _commit(repo, {f"{SRC}/Order.java": ORDER % '  @Column(name = "note") private String note;\n'})
    assert _table(_impact(repo, old_file.parent))["spec_items"] == []
    (tmp_path / "daa.json").rename(baseline / "daa" / "daa-knowledge.json")
    again = tmp_path / "again.json"
    assert cli_main(["graph", "migrate", str(baseline), "--out", str(again)]) == 0
    back = json.loads(again.read_text(encoding="utf-8"))
    assert {k: back[k] for k in ("schema_version", *keep)} == {k: new[k] for k in ("schema_version", *keep)}


# --- Base partagée -------------------------------------------------------------------------------
def _app(root: Path, name: str, entity: str, table: str, url: str, extra: dict[str, str] | None = None) -> None:
    files = {"pom.xml": POM.replace("shop", name), "src/main/resources/application.properties": f"spring.datasource.url={url}\n",
             f"src/main/java/{name}/{entity}.java": f'package {name};\nimport jakarta.persistence.*;\n@Entity @Table(name = "{table}")\n'
                                                    f"public class {entity} {{ @Id private Long id; }}\n", **(extra or {})}
    for rel, text in files.items():
        p = root / name / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


def _shared(ws: Path) -> list[dict]:
    return [f for f in extract_system_landscape([ws])["findings"] if f["code"] == "SL-SHARED-DB"]


def test_base_partagee_nomme_les_tables(tmp_path: Path) -> None:
    url = "jdbc:postgresql://db:5432/core"
    _app(tmp_path, "orders", "Client", "customer", url, {f"{MIG}/V1__a.sql": "CREATE TABLE customer (id BIGINT PRIMARY KEY);\n"})
    _app(tmp_path, "billing", "Customer", "CUSTOMER", url)
    res = extract_system_landscape([tmp_path], output_dir=tmp_path / "out")
    (finding,) = [f for f in res["findings"] if f["code"] == "SL-SHARED-DB"]
    assert (finding["severity"], finding["subject"], len(finding["tables"])) == ("élevée", "core", 1)
    (table,) = res["shared_datastores"][0]["tables"]
    assert {a["name"]: (a["entities"], a["creates"]) for a in table["applications"]} == {"orders": (["Client"], True), "billing": (["Customer"], False)}
    assert "## Tables partagées" in (tmp_path / "out" / "system-landscape.md").read_text(encoding="utf-8")


def test_meme_base_sans_table_commune_est_moins_grave(tmp_path: Path) -> None:
    url = "jdbc:postgresql://db:5432/core"
    _app(tmp_path, "orders", "Order", "orders", url)
    _app(tmp_path, "billing", "Invoice", "invoice", url)
    (finding,) = _shared(tmp_path)
    assert finding["severity"] == "moyenne" and "Aucune table commune" in finding["message"]


def test_meme_moteur_ou_base_de_test_n_est_pas_un_partage(tmp_path: Path) -> None:
    test_conf = {"src/test/resources/application.properties": "spring.datasource.url=jdbc:postgresql://localhost/testdb\n"}
    _app(tmp_path, "orders", "User", "users", "jdbc:postgresql://db/orders", test_conf)
    _app(tmp_path, "billing", "User", "users", "jdbc:postgresql://db/billing", test_conf)
    assert _shared(tmp_path) == []


def test_schemas_par_defaut_differents_separent_les_tables(tmp_path: Path) -> None:
    url = "jdbc:postgresql://db/core"
    for app, entity in (("orders", "Client"), ("billing", "Customer")):
        _app(tmp_path, app, entity, "customer", f"{url}\nspring.jpa.properties.hibernate.default_schema={app}")
    (finding,) = _shared(tmp_path)
    assert finding["tables"] == [] and finding["severity"] == "moyenne"
