"""Modèle de données : JPA, EF Core, schéma SQL et écarts entre les deux."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from myarchitec.repo_mcp.data_model import extract_data_model
from myarchitec.repo_mcp.data_model_sql import apply_sql, migration_set_key, read_sql_sets, script_order


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return root


def _entity(model: dict[str, Any], name: str) -> dict[str, Any]:
    return next(e for e in model["entities"] if e["name"] == name)


def _columns(entity: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {a["name"]: a for a in entity["attributes"]}


def _relation(entity: dict[str, Any], field: str) -> dict[str, Any]:
    return next(r for r in entity["relations"] if r["field"] == field)


def _tables(sql: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    tables: dict[str, Any] = {}
    limits: list[dict[str, Any]] = []
    apply_sql(sql, "V1__x.sql", tables, limits)
    return tables, limits


POM = "<project><parent><artifactId>spring-boot-starter-parent</artifactId></parent></project>"
JPA = {
    "pom.xml": POM,
    "src/main/java/com/acme/Names.java": """package com.acme;
public final class Names { static final String PREFIX = "T_"; public static final String ORDER = PREFIX + "ORDER"; }""",
    "src/main/java/com/acme/BaseEntity.java": """package com.acme;
import jakarta.persistence.*;
@MappedSuperclass public abstract class BaseEntity { @Id @GeneratedValue private Long id; @Version private int version; }""",
    "src/main/java/com/acme/Address.java": """package com.acme;
import jakarta.persistence.*;
@Embeddable public class Address { private String city; @Column(name = "zip") private String postalCode; }""",
    "src/main/java/com/acme/Customer.java": """package com.acme;
import jakarta.persistence.*;
@Entity public class Customer extends BaseEntity { private String firstName; @Transient private String tmp; }""",
    "src/main/java/com/acme/Order.java": """package com.acme;
import jakarta.persistence.*;
import java.util.*;
@Entity
@Table(name = Names.ORDER)
public class Order extends BaseEntity {
  @Column(name = "order_ref", nullable = false, length = 40) private String reference;
  @ManyToOne(optional = false) private Customer customer;
  @OneToMany(mappedBy = "order") private List<OrderLine> lines;
  @Embedded
  @AttributeOverride(name = "city", column = @Column(name = "ship_city"))
  private Address address;
  @ManyToMany @JoinTable(name = "order_tag", joinColumns = @JoinColumn(name = "order_id"),
      inverseJoinColumns = @JoinColumn(name = "tag_id")) private Set<Tag> tags;
}""",
    "src/main/java/com/acme/OrderLine.java": """package com.acme;
import jakarta.persistence.*;
@Entity public class OrderLine extends BaseEntity { @ManyToOne @JoinColumn(name = "order_fk") private Order order; private int qty; }""",
    "src/main/java/com/acme/Tag.java": """package com.acme;
import jakarta.persistence.*;
@Entity public class Tag extends BaseEntity { private String label; }""",
}
SQL_OK = """
CREATE TABLE customer (id BIGINT PRIMARY KEY, version INT NOT NULL, first_name VARCHAR(50));
CREATE TABLE t_order (id BIGINT PRIMARY KEY, version INT NOT NULL, order_ref VARCHAR(40) NOT NULL,
  customer_id BIGINT NOT NULL REFERENCES customer (id), ship_city VARCHAR(80), zip VARCHAR(10));
CREATE TABLE order_line (id BIGINT PRIMARY KEY, version INT NOT NULL, order_fk BIGINT, qty INT NOT NULL);
CREATE TABLE tag (id BIGINT PRIMARY KEY, version INT NOT NULL, label VARCHAR(20));
CREATE TABLE order_tag (order_id BIGINT NOT NULL, tag_id BIGINT NOT NULL);
"""


@pytest.fixture()
def jpa(tmp_path: Path) -> Path:
    return _write(tmp_path, {**JPA, "src/main/resources/db/migration/V1__init.sql": SQL_OK})


def test_jpa_attributs_cles_heritage_et_embarques(jpa: Path) -> None:
    model = extract_data_model(jpa)
    order = _entity(model, "Order")
    cols = _columns(order)
    assert (order["table"], order["table_qualification"]) == ("t_order", "DECLARED")
    assert cols["id"]["pk"] and cols["id"]["origin"] == "hérité de BaseEntity"
    assert (cols["reference"]["column"], cols["reference"]["length"], cols["reference"]["nullable"]) == ("order_ref", 40, False)
    assert cols["address.city"]["column"] == "ship_city"
    assert cols["address.postalCode"]["column"] == "zip"
    customer = _columns(_entity(model, "Customer"))
    assert (customer["firstName"]["column"], customer["firstName"]["qualification"]) == ("first_name", "INFERRED")
    assert "tmp" not in customer


def test_jpa_relations_et_cardinalites(jpa: Path) -> None:
    model = extract_data_model(jpa)
    order = _entity(model, "Order")
    many = _relation(order, "customer")
    assert (many["cardinality"], many["optional"], [c["name"] for c in many["columns"]]) == ("N-1", False, ["customer_id"])
    lines = _relation(order, "lines")
    assert (lines["cardinality"], lines["owning"], lines["mapped_by"]) == ("1-N", False, "order")
    assert _relation(order, "tags")["join_table"] == "order_tag"
    mermaid = model["diagrams"][0]["mermaid"]
    assert 'Order }o--|| Customer : "customer"' in mermaid
    assert mermaid.count("OrderLine }o--o| Order") == 1 and '"lines"' not in mermaid


def test_un_modele_conforme_ne_produit_aucun_ecart(jpa: Path) -> None:
    model = extract_data_model(jpa)
    assert model["mismatches"] == []
    assert model["limits"] == []


def test_les_migrations_sont_rejouees_dans_l_ordre_numerique(jpa: Path) -> None:
    mig = jpa / "src/main/resources/db/migration"
    (mig / "V10__drop.sql").write_text("ALTER TABLE customer DROP COLUMN first_name;", encoding="utf-8")
    (mig / "V9__status.sql").write_text("ALTER TABLE t_order ADD COLUMN status VARCHAR(10) NOT NULL;", encoding="utf-8")
    found = {(m["kind"], m["table"], m["column"], m["severity"]) for m in extract_data_model(jpa)["mismatches"]}
    assert found == {("column_missing", "customer", "first_name", "medium"),
                     ("required_column_unmapped", "t_order", "status", "high")}


def test_chaque_ecart_cite_ses_deux_preuves(jpa: Path) -> None:
    (jpa / "src/main/resources/db/migration/V2__x.sql").write_text(
        "\nALTER TABLE t_order ALTER COLUMN order_ref DROP NOT NULL;", encoding="utf-8")
    (gap,) = extract_data_model(jpa)["mismatches"]
    assert gap["kind"] == "nullability" and gap["qualification"] == "CONFLICT"
    assert gap["code_evidence"] == "src/main/java/com/acme/Order.java:7"
    assert gap["schema_evidence"].startswith("src/main/resources/db/migration/V1__init.sql:")


def test_liquibase_non_lu_n_affirme_aucune_absence(jpa: Path) -> None:
    (jpa / "src/main/resources/db/migration/V1__init.sql").write_text(
        "CREATE TABLE customer (id BIGINT PRIMARY KEY);", encoding="utf-8")
    _write(jpa, {"src/main/resources/db/changelog.xml": "<databaseChangeLog/>"})
    model = extract_data_model(jpa)
    assert model["mismatches"] == []
    assert [x["kind"] for x in model["limits"]] == ["liquibase_unread"]


def test_embedded_id_sans_embeddable_et_discriminant_de_la_racine(tmp_path: Path) -> None:
    _write(tmp_path, {
        "pom.xml": POM,
        "src/main/java/L.java": """import jakarta.persistence.*;
@Entity @Table(name = "link") public class L { @EmbeddedId Key id;
  public static class Key { @Column(name = "user_id") String userId; @Column(name = "asset_id") String assetId; } }""",
        "src/main/java/R.java": """import jakarta.persistence.*;
@Entity @DiscriminatorColumn(name = "kind") public class R { @Id Long id; }""",
        "src/main/java/S.java": "import jakarta.persistence.*;\n@Entity public class S extends R { String x; }",
        "src/main/resources/schema.sql": """CREATE TABLE link (user_id INT, asset_id INT, PRIMARY KEY (user_id, asset_id));
CREATE TABLE r (id INT PRIMARY KEY, kind VARCHAR(9) NOT NULL, x VARCHAR(9));"""})
    model = extract_data_model(tmp_path)
    assert {a["column"] for a in _entity(model, "L")["attributes"] if a["pk"]} == {"user_id", "asset_id"}
    assert model["mismatches"] == []


def test_nom_non_resolu_signale_et_jamais_compte_comme_ecart(tmp_path: Path) -> None:
    _write(tmp_path, {
        "pom.xml": POM,
        "src/main/java/A.java": 'import jakarta.persistence.*;\n@Entity @Table(name = "a") public class A { @Id Long id; '
                                "@Column(name = Other.COL) String x; }",
        "src/main/resources/schema.sql": "CREATE TABLE a (id INT PRIMARY KEY, mystery INT NOT NULL);"})
    model = extract_data_model(tmp_path)
    assert _columns(_entity(model, "A"))["x"]["qualification"] == "UNKNOWN"
    assert model["mismatches"] == []
    assert "unresolved_name" in {x["kind"] for x in model["limits"]}


def test_jpa_heritage_table_unique_et_jointe(tmp_path: Path) -> None:
    src = """import jakarta.persistence.*;
@Entity @Inheritance(strategy = InheritanceType.%s) class Pay { @Id Long id; }
@Entity class Card extends Pay { String number; }"""
    for strategy, table, sql in (
        ("SINGLE_TABLE", "pay", "CREATE TABLE pay (id INT PRIMARY KEY, dtype VARCHAR(31) NOT NULL, number VARCHAR(9));"),
        ("JOINED", "card", "CREATE TABLE pay (id INT PRIMARY KEY); CREATE TABLE card (id INT PRIMARY KEY, number VARCHAR(9));"),
    ):
        root = _write(tmp_path / strategy, {"pom.xml": POM, "src/main/java/P.java": src % strategy,
                                            "src/main/resources/schema.sql": sql})
        model = extract_data_model(root)
        assert _entity(model, "Card")["table"] == table
        assert model["mismatches"] == [], strategy


def test_acces_par_getter_quand_l_id_est_sur_le_getter(tmp_path: Path) -> None:
    _write(tmp_path, {"pom.xml": POM, "src/main/java/G.java": """import jakarta.persistence.*;
@Entity public class G { private Long id; private String hidden;
 @Id public Long getId() { return id; } @Column(name = "lbl") public String getLabel() { return hidden; } }"""})
    assert {n: a["column"] for n, a in _columns(_entity(extract_data_model(tmp_path), "G")).items()} == {
        "id": "id", "label": "lbl"}


# --- SQL -----------------------------------------------------------------------------------------
def test_sql_colonnes_nommees_comme_un_mot_cle_et_index_en_ligne() -> None:
    tables, limits = _tables("CREATE TABLE kv (key varchar(255) NOT NULL, `index` int, KEY idx_a (key), PRIMARY KEY (key));")
    assert list(tables["kv"]["columns"]) == ["key", "index"]
    assert tables["kv"]["primary_key"] == ["key"] and limits == []


def test_sql_dialectes_courants() -> None:
    tables, limits = _tables("""
-- commentaire ; avec point-virgule
CREATE TABLE [dbo].[Users] ([Id] INT IDENTITY(1,1) NOT NULL, [Name] NVARCHAR(50) NULL, CONSTRAINT [PK] PRIMARY KEY CLUSTERED ([Id] ASC));
GO
ALTER TABLE [dbo].[Users] WITH CHECK ADD CONSTRAINT [FK] FOREIGN KEY ([Id]) REFERENCES [dbo].[T] ([Id]);
ALTER TABLE [dbo].[Users] ADD [A] INT NULL, [B] BIT NOT NULL DEFAULT (0);
CREATE TABLE m (id bigint AUTO_INCREMENT PRIMARY KEY, price decimal(10,2) DEFAULT '0;0' COMMENT 'a, b');
ALTER TABLE m CHANGE price amount decimal(12,2) NOT NULL, ADD COLUMN note text;
ALTER TABLE m RENAME TO m2;
CREATE FUNCTION f() RETURNS void AS $$ BEGIN CREATE TABLE no_way (x int); END $$;
""")
    assert limits == []
    assert set(tables) == {"users", "m2"}
    assert list(tables["users"]["columns"]) == ["id", "name", "a", "b"]
    assert tables["users"]["columns"]["b"]["has_default"]
    assert tables["m2"]["columns"]["amount"]["type"] == "decimal(12,2)"
    assert not tables["m2"]["columns"]["amount"]["nullable"]


def test_sql_variables_de_deploiement() -> None:
    tables, limits = _tables("CREATE TABLE asset (id int); ALTER TABLE ${schemaName}.asset ADD COLUMN IF NOT EXISTS gone boolean;")
    assert list(tables["asset"]["columns"]) == ["id", "gone"] and limits == []


def test_sql_alter_non_compris_rend_la_table_incertaine() -> None:
    tables, limits = _tables("CREATE TABLE t (a int); ALTER TABLE t FROBNICATE a;")
    assert tables["t"]["uncertain"] and limits[0]["kind"] == "unread_alter"


def test_sql_meme_table_dans_deux_schemas() -> None:
    tables, _ = _tables("CREATE TABLE a.t (x int); CREATE TABLE b.t (y int); ALTER TABLE b.t ADD z int;")
    assert list(tables["t"]["columns"]) == ["x"] and list(tables["b.t"]["columns"]) == ["y", "z"]


def test_lots_flyway_par_moteur_et_ordre_des_versions() -> None:
    assert migration_set_key("app/db/migration/2024/V1__a.sql") == "app/db/migration"
    assert migration_set_key("app/db/migration/mysql/V1__a.sql") == "app/db/migration/mysql"
    assert sorted(["V10__a.sql", "R__z.sql", "V2_1__b.sql", "V2__c.sql"], key=script_order) == [
        "V2__c.sql", "V2_1__b.sql", "V10__a.sql", "R__z.sql"]
    (one,) = read_sql_sets([("s", "db/migration/V1__a.sql", "CREATE TABLE t (a int);"),
                            ("s", "db/migration/U1__a.sql", "DROP TABLE t;")])
    assert "t" in one["tables"]


# --- EF Core -------------------------------------------------------------------------------------
EF = {
    "App/App.csproj": "<Project><PropertyGroup><Nullable>enable</Nullable></PropertyGroup></Project>",
    "App/Model.cs": """using System.ComponentModel.DataAnnotations;
using System.ComponentModel.DataAnnotations.Schema;
namespace Shop;
public abstract class EntityBase { public int Id { get; private set; } }
public class Invoice : EntityBase {
  public string Number { get; set; } = "";
  [MaxLength(200)] public string? Note { get; set; }
  public int ClientId { get; set; }
  public Client Client { get; set; } = null!;
  public Money Total { get; set; } = null!;
  [NotMapped] public string Label => Number;
  public List<Line> Lines { get; } = new();
}
public class Client : EntityBase { public string Name { get; set; } = ""; public ICollection<Invoice> Invoices { get; set; } = []; }
public class Line : EntityBase { public int Qty { get; set; } public Status Status { get; set; } }
public class Money { public decimal Amount { get; set; } public string Currency { get; set; } = ""; }
public enum Status { Open, Closed }
""",
    "App/Ctx.cs": """using Microsoft.EntityFrameworkCore;
namespace Shop;
public class ShopContext : DbContext {
  public DbSet<Invoice> Invoices => Set<Invoice>();
  public DbSet<Client> Clients { get; set; }
  protected override void OnModelCreating(ModelBuilder b) {
    b.ApplyConfigurationsFromAssembly(typeof(ShopContext).Assembly);
    b.Entity<Client>(e => { e.Property(c => c.Name).HasColumnName("client_name").HasMaxLength(80); });
  }
}
public class InvoiceConfig : IEntityTypeConfiguration<Invoice> {
  public void Configure(EntityTypeBuilder<Invoice> builder) {
    builder.ToTable("INVOICE", "billing");
    builder.HasOne(i => i.Client).WithMany(c => c.Invoices).HasForeignKey(i => i.ClientId).OnDelete(DeleteBehavior.Restrict);
    builder.OwnsOne(i => i.Total, m => { m.Property(x => x.Amount).HasColumnName("total_amount"); });
  }
}
""",
}
SNAPSHOT = """using Microsoft.EntityFrameworkCore;
namespace Shop.Migrations {
 [DbContext(typeof(ShopContext))]
 partial class ShopContextModelSnapshot : ModelSnapshot {
  protected override void BuildModel(ModelBuilder modelBuilder) {
   modelBuilder.Entity("Shop.Client", b => {
     b.Property<int>("Id").ValueGeneratedOnAdd().HasColumnType("int");
     b.Property<string>("Name").IsRequired().HasMaxLength(80).HasColumnName("client_name");
     b.HasKey("Id"); b.ToTable("Clients"); });
   modelBuilder.Entity("Shop.Invoice", b => {
     b.Property<int>("Id"); b.Property<int>("ClientId"); b.Property<string>("Number").IsRequired();
     %s
     b.HasKey("Id"); b.HasIndex("ClientId"); b.ToTable("INVOICE", "billing"); });
   modelBuilder.Entity("Shop.Line", b => {
     b.Property<int>("Id"); b.Property<int>("Qty"); b.Property<int>("Status"); b.Property<int?>("InvoiceId");
     b.HasKey("Id"); b.ToTable("Line"); });
   modelBuilder.Entity("Shop.Invoice", b => {
     b.HasOne("Shop.Client", "Client").WithMany("Invoices").HasForeignKey("ClientId").IsRequired();
     b.OwnsOne("Shop.Money", "Total", b1 => { b1.Property<int>("InvoiceId");
       b1.Property<decimal>("Amount").HasColumnName("total_amount"); b1.Property<string>("Currency").IsRequired();
       b1.HasKey("InvoiceId"); b1.ToTable("INVOICE", "billing"); b1.WithOwner().HasForeignKey("InvoiceId"); }); });
  }}}
"""
NOTE = 'b.Property<string>("Note").HasMaxLength(200);'


def _ef(tmp_path: Path, note: str = NOTE) -> dict[str, Any]:
    return extract_data_model(_write(tmp_path, {**EF, "App/Migrations/ShopContextModelSnapshot.cs": SNAPSHOT % note}))


def test_ef_fluent_conventions_et_types_embarques(tmp_path: Path) -> None:
    model = _ef(tmp_path)
    inv = _entity(model, "Invoice")
    cols = _columns(inv)
    assert (inv["schema"], inv["table"], inv["table_qualification"]) == ("billing", "INVOICE", "DECLARED")
    assert cols["Id"]["pk"] and cols["Id"]["origin"] == "hérité de EntityBase"
    assert (cols["Number"]["nullable"], cols["Note"]["nullable"], cols["Note"]["length"]) == (False, True, 200)
    assert (cols["Total.Amount"]["column"], cols["Total.Currency"]["column"]) == ("total_amount", "Total_Currency")
    assert "Label" not in cols
    client = _entity(model, "Client")
    assert (client["table"], client["table_qualification"]) == ("Clients", "INFERRED")
    assert _columns(client)["Name"]["column"] == "client_name"


def test_ef_relations_et_cle_etrangere_fantome(tmp_path: Path) -> None:
    model = _ef(tmp_path)
    rel = _relation(_entity(model, "Invoice"), "Client")
    assert (rel["cardinality"], rel["optional"], [c["name"] for c in rel["columns"]]) == ("N-1", False, ["ClientId"])
    assert _relation(_entity(model, "Client"), "Invoices")["mapped_by"] == "Client"
    (shadow,) = [r for r in _entity(model, "Line")["relations"] if r["owning"]]
    assert shadow["columns"][0]["name"] == "InvoiceId" and shadow["columns"][0]["shadow"]


def test_ef_conforme_a_son_instantane(tmp_path: Path) -> None:
    assert _ef(tmp_path)["mismatches"] == []


def test_ef_propriete_sans_migration(tmp_path: Path) -> None:
    (gap,) = _ef(tmp_path, note="")["mismatches"]
    assert (gap["kind"], gap["table"], gap["column"]) == ("column_missing", "INVOICE", "Note")
    assert gap["code_evidence"].startswith("App/Model.cs:")
    assert gap["schema_evidence"].startswith("App/Migrations/ShopContextModelSnapshot.cs:")


def test_ef_champs_prives_et_identifiant_type(tmp_path: Path) -> None:
    """Style DDD : aucun accesseur public modifiable, clé fortement typée, objet valeur sur un champ."""
    _write(tmp_path, {"D.cs": """namespace D;
public class MeetingId { public MeetingId(System.Guid v) { } }
public class Term { public System.DateTime? Start { get; } }
public class Meeting { public MeetingId Id { get; private set; } private string _title; private Term _term; }
public class Ctx : DbContext { public DbSet<Meeting> Meetings { get; set; } }
class Cfg : IEntityTypeConfiguration<Meeting> { public void Configure(EntityTypeBuilder<Meeting> b) {
  b.HasKey(x => x.Id); b.Property<string>("_title").HasColumnName("Title");
  b.OwnsOne<Term>("_term", t => { t.Property(p => p.Start).HasColumnName("TermStart"); }); } }"""})
    model = extract_data_model(tmp_path)
    assert [e["name"] for e in model["entities"]] == ["Meeting"]
    assert {a["column"] for a in model["entities"][0]["attributes"]} == {"Id", "Title", "TermStart"}
    assert _columns(model["entities"][0])["Id"]["pk"]


def test_ef_extension_inconnue_rend_l_entite_incomplete(tmp_path: Path) -> None:
    files = {**EF, "App/Migrations/ShopContextModelSnapshot.cs": SNAPSHOT % (NOTE + ' b.Property<string>("TenantId").IsRequired();')}
    files["App/Ctx.cs"] = files["App/Ctx.cs"].replace('builder.ToTable("INVOICE", "billing");',
                                                      'builder.ToTable("INVOICE", "billing"); builder.IsMultiTenant();')
    model = extract_data_model(_write(tmp_path, files))
    assert _entity(model, "Invoice")["incomplete"]
    assert model["mismatches"] == []


def test_sorties_ecrites(jpa: Path, tmp_path: Path) -> None:
    res = extract_data_model(jpa, output_dir=tmp_path / "out")
    assert Path(res["artifacts"]["json"]).is_file()
    assert Path(res["artifacts"]["mmd_files"][0]).read_text(encoding="utf-8").startswith("erDiagram")


def test_depot_sans_entite(tmp_path: Path) -> None:
    _write(tmp_path, {"README.md": "rien"})
    model = extract_data_model(tmp_path)
    assert model["entities"] == [] and model["diagrams"] == [] and model["mismatches"] == []
