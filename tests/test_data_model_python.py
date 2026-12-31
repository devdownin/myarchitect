"""Colonnes et relations SQLAlchemy, SQLModel et Django, lues sans exécuter le code."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from myarchitec.daa.generator import generate_daa
from myarchitec.repo_mcp.data_model import expected_tables, extract_data_model
from myarchitec.repo_mcp.data_model_python import PythonOrmReader

ALCHEMY = '''
from sqlalchemy import Column, ForeignKey, Integer, String, Table
from sqlalchemy.orm import Mapped, declared_attr, mapped_column, relationship

TABLE = "customers"
order_tag = Table("order_tag", Base.metadata, Column("order_id", ForeignKey("orders.id")), Column("tag_id", ForeignKey("tag.id")))
audit = Table("audit_log", Base.metadata, Column("id", Integer, primary_key=True), Column("who", String(20), nullable=False))

class Stamped:
    created_at = Column("created", DateTime, nullable=False)

    @declared_attr
    def author_id(cls):
        return Column(Integer, ForeignKey("customers.id"))

class Customer(Base):
    __tablename__ = TABLE
    id = Column(Integer, primary_key=True)
    email = Column("mail", String(120), unique=True, nullable=False)
    orders = relationship("Order", back_populates="customer")

class Order(Stamped, Base):
    __tablename__ = "orders"
    __table_args__ = (Index("ix", "id"), {"schema": "sales"})
    id: Mapped[int] = mapped_column(primary_key=True)
    note: Mapped[str | None]
    state: Mapped["Optional[str]"] = mapped_column(String(10))
    customer_id: Mapped[int] = mapped_column(ForeignKey(Customer.id))
    customer: Mapped["Customer"] = relationship(back_populates="orders")
    tags: Mapped[list["Tag"]] = relationship(secondary=order_tag)

class Tag(Base):
    __tablename__ = "tag"
    id = Column(Integer, primary_key=True)

class Draft(Base):
    __abstract__ = True
    id = Column(Integer, primary_key=True)

class Odd(Base):
    __tablename__ = prefix + "_odd"
    id = Column(Integer, primary_key=True)
'''


def _read(files: dict[str, str]) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    reader = PythonOrmReader()
    for rel, text in files.items():
        reader.add("app", rel, text)
    entities, limits = reader.build()
    return {e["name"]: e for e in entities}, limits


def _columns(e: dict[str, Any]) -> dict[str, tuple[Any, ...]]:
    return {a["column"]: (a["type"], a["nullable"], a["pk"], a["length"]) for a in e["attributes"]}


def test_sqlalchemy_declarative_classes_and_tables() -> None:
    found, limits = _read({"shop/models.py": ALCHEMY})
    assert set(found) == {"Customer", "Order", "Tag", "Odd", "audit"}, "un mélange et une classe abstraite ne sont pas des tables"
    assert _columns(found["Customer"]) == {"id": ("Integer", False, True, None), "mail": ("String", False, False, 120)}
    order = found["Order"]
    assert (order["table"], order["schema"], order["table_qualification"]) == ("orders", "sales", "DECLARED")
    assert _columns(order) == {"created": ("DateTime", False, False, None), "author_id": ("Integer", True, False, None), "id": ("int", False, True, None),
                               "note": ("str", True, False, None), "state": ("String", True, False, 10), "customer_id": ("int", False, False, None)}
    links = {r["field"]: (r["cardinality"], r["target_name"], r["owning"], r["join_table"]) for r in order["relations"]}
    assert links["tags"] == ("N-N", "Tag", True, "order_tag")
    assert ("N-1", "Customer", True, None) in links.values() and not limits
    assert (found["Customer"]["table"], found["Odd"]["table_qualification"]) == ("customers", "UNKNOWN")
    joined = expected_tables(list(found.values()))["app", "order_tag"]
    assert set(joined["columns"]) == {"order_id", "tag_id"}


def test_sqlmodel_reads_annotations_and_shared_fields() -> None:
    found, _ = _read({"app/models.py": '''
from sqlmodel import Field, Relationship, SQLModel

class ItemBase(SQLModel):
    title: str = Field(max_length=255)
    note: str | None = None

class ItemCreate(ItemBase):
    pass

class Item(ItemBase, table=True):
    id: int | None = Field(default=None, primary_key=True)
    owner_id: int = Field(foreign_key="user.id")
    owner: "User" = Relationship(back_populates="items")

class User(SQLModel, table=True):
    id: int = Field(primary_key=True)
    items: list[Item] = Relationship(back_populates="owner")
'''})
    assert set(found) == {"Item", "User"}
    assert _columns(found["Item"]) == {"title": ("str", False, False, 255), "note": ("str", True, False, None), "id": ("int", False, True, None),
                                       "owner_id": ("int", False, False, None)}
    assert [(r["field"], r["target_name"], r["cardinality"]) for r in found["Item"]["relations"]] == [("owner", "User", "N-1")]


def test_django_names_tables_columns_and_joins() -> None:
    found, limits = _read({
        "shop/apps.py": "class ShopConfig(AppConfig):\n    label = 'boutique'\n", "conf/settings.py": "AUTH_USER_MODEL = 'people.User'\n",
        "people/models.py": "from django.contrib.auth.models import AbstractUser\nclass User(AbstractUser):\n    phone = models.CharField(max_length=20)\n",
        "shop/models/base.py": "from django.db import models\nclass Dated(models.Model):\n    at = models.DateTimeField(null=True)\n    class Meta:\n        abstract = True\n",
        "shop/models/sale.py": '''
from django.conf import settings
from django.db import models
from .base import *

class Product(Dated):
    code = models.CharField(primary_key=True, max_length=8)
    price = MoneyField(max_digits=9)

class Sale(Dated):
    buyer = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.CASCADE)
    products = models.ManyToManyField(Product)
    parent = models.ForeignKey("self", db_column="up", on_delete=models.CASCADE)
    class Meta:
        db_table = "sale"

class Refund(Sale):
    reason = models.TextField()

class Late(Sale):
    class Meta:
        proxy = True
'''})
    assert {n: e["table"] for n, e in found.items()} == {"User": "people_user", "Product": "boutique_product", "Sale": "sale", "Refund": "boutique_refund"}
    assert list(_columns(found["Product"])) == ["at", "code", "price"], "pas de clé `id` quand une autre est écrite"
    assert next(a for a in found["Product"]["attributes"] if a["name"] == "price")["qualification"] == "UNKNOWN", "un champ de bibliothèque peut porter deux colonnes"
    sale = {r["field"]: r for r in found["Sale"]["relations"]}
    assert (sale["buyer"]["target_name"], sale["buyer"]["columns"][0]["name"], sale["parent"]["columns"][0]["name"]) == ("User", "buyer_id", "up")
    assert sale["products"]["join_table"] == "sale_products"
    assert [c["name"] for c in sale["products"]["join_table_columns"]] == ["id", "sale_id", "product_id"]
    assert set(_columns(found["Refund"])) == {"reason"} and found["Refund"]["relations"][0]["columns"][0]["name"] == "sale_ptr_id"
    assert found["User"]["incomplete"] and [x["kind"] for x in limits] == ["unread_superclass"]


def test_homonyms_are_never_confused() -> None:
    found, _ = _read({
        "a/models.py": "from django.db import models\nclass Row(models.Model):\n    x = models.TextField()\n",
        "b/filters.py": "from django.db import models\nfrom library import Row\nclass RowFilter(Row):\n    y = models.TextField()\n"})
    assert set(found) == {"Row"}, "`Row` vient d'une bibliothèque : ce n'est pas celui du dépôt"


def _repo(tmp_path: Path, extra: dict[str, str]) -> Path:
    files = {"pyproject.toml": "[project]\nname = 'shop'\ndependencies = ['sqlalchemy']\n", "shop/models.py": ALCHEMY,
             "schema.sql": "CREATE TABLE customers (id INT PRIMARY KEY);\nCREATE TABLE tag (id INT PRIMARY KEY);\n", **extra}
    for name, body in files.items():
        path = tmp_path / "src" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return tmp_path / "src"


def test_python_tables_are_compared_with_sql_scripts(tmp_path: Path) -> None:
    model = extract_data_model(_repo(tmp_path, {}))
    assert ("column_missing", "customers", "mail") in {(m["kind"], m["table"], m["column"]) for m in model["mismatches"]}
    assert not [m for m in model["mismatches"] if m["table"] == "Odd"], "rien n'est affirmé sur un nom calculé"


def test_unread_python_migrations_forbid_any_absence(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"migrations/versions/1_init.py": "from alembic import op\ndef upgrade():\n    op.create_table('orders')\n"})
    model = extract_data_model(root)
    assert not model["mismatches"] and "python_migrations_unread" in {x["kind"] for x in model["limits"]}
    generate_daa(root, tmp_path / "out")
    text = (tmp_path / "out" / "daa.md").read_text(encoding="utf-8")
    assert "`mail`" in text or "| **Customer** | `customers` | id | 2 |" in text
    assert "alembic check" in text
