"""Mêmes faits dans l'audit, le DAA, le DAT et le DEX ; sommaire Word numéroté."""

from __future__ import annotations

import json
from pathlib import Path
import shutil

from docx import Document
from docx.oxml.ns import qn
import pytest

from myarchitec.daa import generate_daa
from myarchitec.dat.generator import generate_dat
from myarchitec.dex import generate_dex
from myarchitec.repo_mcp.dependencies import extract_dependency_graph
from myarchitec.repo_mcp.service_links import extract_service_links
from myarchitec.report_mcp.cross_validator import validate_dossier_consistency
from myarchitec.report_mcp.toc_pages import _entries, fill_toc_page_numbers

POM = "<project><modelVersion>4.0.0</modelVersion><groupId>s</groupId><artifactId>{name}</artifactId><version>1</version>{body}</project>"
MYSQL = "<dependencies><dependency><groupId>com.mysql</groupId><artifactId>mysql-connector-j</artifactId></dependency></dependencies>"


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


@pytest.fixture(scope="module")
def shop(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("src") / "shop"
    app = "@SpringBootApplication public class App { public static void main(String[] a) {} }"
    _write(root, {
        "pom.xml": POM.format(name="shop", body="<packaging>pom</packaging><modules><module>gateway</module><module>orders</module><module>stock</module></modules>"),
        "gateway/pom.xml": POM.format(name="gateway", body=""),
        "gateway/src/main/java/shop/gw/App.java": f"package shop.gw;\n{app}\n",
        "gateway/src/main/resources/application.yml": "spring:\n  application:\n    name: gateway\n  cloud:\n    gateway:\n      routes:\n        - id: o\n          uri: lb://orders\n",
        "orders/pom.xml": POM.format(name="orders", body=MYSQL),
        "orders/src/main/java/shop/orders/web/OrderCtl.java":
            "package shop.orders.web;\nimport shop.orders.core.Core;\n@RestController public class OrderCtl {\n"
            "  // http://gateway/commentaire\n  String url = \"http://stock/items\";\n  String ext = \"https://api.example.org/x\";\n}\n",
        "orders/src/main/java/shop/orders/core/Core.java": "package shop.orders.core;\nimport shop.orders.web.OrderCtl;\npublic class Core {}\n",
        "orders/src/test/java/shop/orders/T.java": "package shop.orders;\nclass T { String u = \"http://gateway/t\"; }\n",
        "stock/pom.xml": POM.format(name="stock", body=""),
        "stock/src/main/java/shop/stock/App.java": f"package shop.stock;\n{app}\n",
        "charts/shop/Chart.yaml": "apiVersion: v2\nname: shop\nversion: 1.0.0\n",
        "charts/shop/templates/d.yaml": "kind: Deployment\nmetadata:\n  name: {{ .Release.Name }}\n",
    })
    return root


@pytest.fixture(scope="module")
def dossier(shop: Path, tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("out")
    generate_daa(shop, out / "daa")
    generate_dat(source_path=shop, output_dir=out / "dat")
    generate_dex(shop, out / "dex")
    return out


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_service_links_ignore_comments_tests_and_outside_hosts(shop: Path) -> None:
    apps = [{"name": n, "path": n} for n in ("gateway", "orders", "stock")]
    links = extract_service_links(shop, apps)
    assert {(x["source"], x["target"]) for x in links} == {("gateway", "orders"), ("orders", "stock")}


def test_same_calls_cycles_and_chart_in_every_deliverable(dossier: Path) -> None:
    check = validate_dossier_consistency(dossier)["checks"]["facts_between_deliverables"]
    assert (check["status"], check["errors"]) == ("passed", [])
    assert check["checked"] == 2  # cycles et appels ; un dossier sans Git n'a pas de commit à comparer
    dat = _json(dossier / "dat" / "dat-knowledge.json")
    cycles = next(f for f in dat["facts"] if f["fact_id"] == "FACT-CYCLES")["value"]
    assert "0 cycle(s) entre modules ; 1 cycle(s) entre paquets" in cycles
    assert len(_json(dossier / "daa" / "daa-knowledge.json")["components"]["package_cycles"]) == 1
    assert "Helm" in (dossier / "dat" / "dat.md").read_text(encoding="utf-8")


def test_dat_links_a_database_only_to_the_container_that_uses_it(dossier: Path) -> None:
    diagram = next(d for d in _json(dossier / "dat" / "dat-knowledge.json")["c4_diagrams"] if d["level"] == "container")
    names = {e["id"]: e["name"] for e in diagram["elements"]}
    base = next(i for i, n in names.items() if "mysql" in n.lower())
    assert {names[r["source_id"]] for r in diagram["relations"] if r["target_id"] == base} == {"orders"}


def _copy(dossier: Path, tmp_path: Path) -> Path:
    return Path(shutil.copytree(dossier, tmp_path / "copie"))


def test_contradictions_are_reported(dossier: Path, tmp_path: Path) -> None:
    out = _copy(dossier, tmp_path)
    path = out / "daa" / "daa-knowledge.json"
    daa = _json(path)
    daa["service_links"] = daa["service_links"][1:]
    daa["components"]["package_cycles"] = []
    path.write_text(json.dumps(daa), encoding="utf-8")
    res = validate_dossier_consistency(out)
    messages = " ".join(e["message"] for e in res["checks"]["facts_between_deliverables"]["errors"])
    assert not res["valid"]
    assert "cycles de dépendances différent" in messages
    assert "absent de DAA" in messages


def test_mixed_versions_give_one_clear_message(dossier: Path, tmp_path: Path) -> None:
    out = _copy(dossier, tmp_path)
    path = out / "dex" / "dex-knowledge.json"
    dex = _json(path)
    dex["source"]["commit"] = "f" * 40
    dex["facts"]["service_links"] = []
    path.write_text(json.dumps(dex), encoding="utf-8")
    errors = validate_dossier_consistency(out)["checks"]["facts_between_deliverables"]["errors"]
    assert len(errors) == 1 and "versions différentes du code" in errors[0]["message"]


def test_package_cycle_carries_its_evidence(shop: Path) -> None:
    graph = extract_dependency_graph(shop)["package_graph"]
    assert graph["cycles"] and graph["cycle_evidence"]


def test_toc_is_left_alone_without_libreoffice(dossier: Path, tmp_path: Path, monkeypatch) -> None:
    doc = Path(shutil.copy(dossier / "daa" / "daa.docx", tmp_path / "daa.docx"))
    before = doc.read_bytes()
    monkeypatch.setattr("myarchitec.report_mcp.toc_pages.shutil.which", lambda _n: None)
    assert fill_toc_page_numbers([doc, None, tmp_path / "absent.docx"]) == 0
    assert doc.read_bytes() == before


@pytest.mark.skipif(shutil.which("soffice") is None, reason="LibreOffice absent")
def test_toc_gets_page_numbers(dossier: Path, tmp_path: Path) -> None:
    doc = Path(shutil.copy(dossier / "daa" / "daa.docx", tmp_path / "daa.docx"))
    assert _entries(Document(str(doc)))
    assert fill_toc_page_numbers([doc]) == 1
    after = Document(str(doc))
    assert not _entries(after)
    pages = [int(list(h.iter(qn("w:t")))[-1].text) for h in after.element.body.iter(qn("w:hyperlink")) if any("PAGEREF" in (i.text or "") for i in h.iter(qn("w:instrText")))]
    assert pages == sorted(pages) and pages[0] >= 2
