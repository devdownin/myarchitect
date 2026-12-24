"""Portail HTML du DAA : complet, autonome, relié, et navigation croisée entre portails."""

from __future__ import annotations

import html
from pathlib import Path
import re
from typing import Any

from myarchitec.daa.figures import render_figure
from myarchitec.daa.generator import build_daa_knowledge
from myarchitec.daa.html import render_daa_html, write_daa_html
from myarchitec.report_mcp.portal_theme import refresh_portal_navs, render_portal_cross_nav


def _entity(i: int, attributes: int = 1, relations: str = "") -> str:
    fields = "".join(f" private String champ{n};" for n in range(attributes))
    return f"package com.acme.m; import jakarta.persistence.*; @Entity public class E{i} {{ @Id private Long id;{fields}{relations} }}"


def _repo(tmp_path: Path, count: int = 3, routes: int = 2) -> Path:
    java = tmp_path / "shop" / "src" / "main" / "java" / "com" / "acme" / "m"
    java.mkdir(parents=True)
    for i in range(count):
        many = i == 0
        rel = f" @ManyToOne private E{i - 1} parent;" if i else ""
        (java / f"E{i}.java").write_text(_entity(i, 20 if many else 1, rel), encoding="utf-8")
    methods = "".join(f' @GetMapping("/r{n}") public String m{n}() {{ return repo.find{n}(); }}' for n in range(routes))
    (java / "ShopController.java").write_text(
        "package com.acme.m; import org.springframework.web.bind.annotation.*; @RestController @RequestMapping(\"/shop\") "
        f"public class ShopController {{ private final E0Repository repo; ShopController(E0Repository repo) {{ this.repo = repo; }}{methods} }}",
        encoding="utf-8")
    finds = "".join(f" String find{n}();" for n in range(routes))
    (java / "E0Repository.java").write_text(
        "package com.acme.m; import org.springframework.data.jpa.repository.JpaRepository; "
        f"public interface E0Repository extends JpaRepository<E0, Long> {{{finds} }}", encoding="utf-8")
    return tmp_path / "shop"


def _plain(page: str) -> str:
    return html.unescape(page.replace("<wbr>", ""))


def test_portail_complet_autonome_et_sans_lien_mort(tmp_path: Path) -> None:
    k = build_daa_knowledge(_repo(tmp_path, count=4, routes=95))
    page = render_daa_html(k)
    # Aucune ressource externe ; seul l'espace de noms SVG est une URL.
    assert not re.findall(r'(?:src|href)="(?:https?:)?//|@import|url\((?!data:font/woff2)', page)
    assert set(re.findall(r"https?://[^\"'\s<]+", page)) <= {"http://www.w3.org/2000/svg"}
    # Le Markdown s'arrête à 80 routes, le portail les donne toutes.
    assert all(f"<code>/shop/r{n}</code>" in _plain(page) for n in range(95))
    assert "Afficher les 95 lignes" in page and "lignes sur" not in page
    ids = re.findall(r'\bid="([^"]+)"', page)
    assert len(ids) == len(set(ids))
    assert set(re.findall(r'href="#([^"]+)"', page)) <= set(ids)
    assert "@@" not in page


def test_fiche_d_entite_attributs_relations_et_usage(tmp_path: Path) -> None:
    page = _plain(render_daa_html(build_daa_knowledge(_repo(tmp_path))))
    cards = re.findall(r'<details class="entity" id="(entite-\d+)"><summary><strong>(\w+)</strong>(.*?)</details>', page, re.S)
    by_name = {n: (i, c) for i, n, c in cards}
    # Le schéma s'arrête à douze attributs, la fiche les donne tous.
    assert all(f"<strong>champ{n}</strong>" in by_name["E0"][1] for n in range(20))
    assert f'<a href="#{by_name["E1"][0]}">E1</a> (N-1)' in by_name["E0"][1]
    assert f'vers <a href="#{by_name["E0"][0]}">E0</a>' in by_name["E1"][1]
    assert "<code>/shop/r0</code>" in by_name["E0"][1] and "/shop/r0" not in by_name["E1"][1]
    # La boîte du schéma mène à la fiche.
    assert f'<a href="#{by_name["E0"][0]}"><g class="node" data-a="E0">' in page


def test_nom_ambigu_sans_lien(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    other = repo / "src" / "main" / "java" / "com" / "acme" / "autre"
    other.mkdir()
    (other / "E0.java").write_text(_entity(0).replace("com.acme.m", "com.acme.autre").replace("@Entity", '@Entity @Table(name="autre")'),
                                   encoding="utf-8")
    k = build_daa_knowledge(repo)
    table = render_daa_html(k).split('id="entites"')[0]
    assert "<strong>E0</strong>" in table and not re.search(r'<a href="#entite-\d+"><strong>E0</strong>', table)
    assert re.search(r'<a href="#entite-\d+"><strong>E1</strong>', table)


def test_texte_du_depot_echappe_et_non_interprete(tmp_path: Path) -> None:
    k: dict[str, Any] = build_daa_knowledge(_repo(tmp_path))
    k["project_name"] = "<script>alert(1)</script> @@body@@"
    k["interfaces"]["endpoints"][0]["handler"] = "<img src=x onerror=alert(1)>"
    page = render_daa_html(k)
    assert "<script>alert(1)" not in page and "<img" not in page
    assert page.count('<section id="s1">') == 1


def test_figure_svg_garde_tout_et_reste_un_xml_valide(tmp_path: Path) -> None:
    from xml.etree import ElementTree

    names = [f"Entité{i}<T>" for i in range(6)]
    src = "flowchart LR\n" + "".join(f'    c{i}["{n}"]\n' for i, n in enumerate(names)) + "".join(f"    c{i} --> c{i + 1}\n" for i in range(5))
    (fig,) = render_figure(src, tmp_path / "f.svg")
    root = ElementTree.fromstring(fig.path.read_text(encoding="utf-8"))
    groups = [g.attrib for g in root.iter("{http://www.w3.org/2000/svg}g")]
    assert [g["data-a"] for g in groups if g["class"] == "node"] == names
    assert sum(g["class"] == "edge" for g in groups) == 5


def test_grand_modele_a_l_ecran_garde_tous_ses_attributs(tmp_path: Path) -> None:
    n = 60
    src = "erDiagram\n" + "".join(f"    T{i} {{\n" + "".join(f"        String a{i}_{j}\n" for j in range(12)) + "    }\n" for i in range(n))
    src += "".join(f'    T{i} }}o--|| T{i // 3} : "p"\n' for i in range(1, n))
    figs = render_figure(src, tmp_path / "m.svg")
    text = "".join(f.path.read_text(encoding="utf-8") for f in figs)
    assert len(figs) > 1
    assert all(text.count(f">a{i}_{j}</text>") == 1 for i in range(n) for j in range(12))
    assert text.count('class="edge"') == n - 1


def test_navigation_mise_a_jour_quel_que_soit_l_ordre(tmp_path: Path) -> None:
    audit = tmp_path / "audit-dashboard.html"
    audit.write_text(f"<header>{render_portal_cross_nav('audit', audit)}</header>\r\n<p>é</p>", encoding="utf-8", newline="")
    ancien = tmp_path / "kafka-flow.html"
    ancien.write_text("<html>sans repère</html>", encoding="utf-8")
    (tmp_path / "daa").mkdir()
    write_daa_html(build_daa_knowledge(_repo(tmp_path / "src")), tmp_path / "daa")
    text = audit.read_bytes().decode("utf-8")
    assert 'href="daa/daa.html"' in text and text.endswith("</header>\r\n<p>é</p>")
    assert 'href="../audit-dashboard.html"' in (tmp_path / "daa" / "daa.html").read_text(encoding="utf-8")
    assert ancien.read_text(encoding="utf-8") == "<html>sans repère</html>"
    assert refresh_portal_navs(tmp_path) == []
