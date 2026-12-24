"""Schémas : liens exacts, noms entiers, une couleur par rôle, mode sombre, taille imprimée lisible."""

from __future__ import annotations

from pathlib import Path
import re

import pytest

from myarchitec.common.diagram_labels import package_labels, shared_prefix, shared_services
from myarchitec.common.visual_theme import DARK_COLORS, FONT_SANS, FONTS_DIR, ROLES, dark_figures_css, font_face_css
from myarchitec.daa import figures
from myarchitec.dat.c4_builder import build_c4_diagrams, render_c4_svg
from myarchitec.dat.models import C4DiagramSpec, C4Element, C4Relation
from myarchitec.repo_mcp.architecture import build_architecture_map
from myarchitec.repo_mcp.diagram_renderer import render_dependency_graph

DRIVER = "<dependency><groupId>com.mysql</groupId><artifactId>mysql-connector-j</artifactId></dependency>"


def _pom(name: str, body: str = "") -> str:
    return (f"<project><modelVersion>4.0.0</modelVersion><groupId>acme</groupId><artifactId>{name}</artifactId>"
            f"<version>1</version>{body}</project>")


def _shop(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    names = ["shop-admin", "shop-orders", "shop-billing"]
    repo.mkdir()
    (repo / "pom.xml").write_text(_pom("shop-parent", "<modules>" + "".join(f"<module>{n}</module>" for n in names) + "</modules>"), encoding="utf-8")
    for n in names:
        (repo / n).mkdir()
        (repo / n / "pom.xml").write_text(_pom(n, f"<dependencies>{DRIVER}</dependencies>" if n == "shop-orders" else ""), encoding="utf-8")
    return repo


def test_la_base_est_reliee_au_module_qui_la_cite(tmp_path: Path) -> None:
    out = tmp_path / "out"
    res = build_architecture_map(_shop(tmp_path), output_dir=out, render_png=True)
    mmd = (out / "evidence/diagrams/containers.mmd").read_text(encoding="utf-8")
    links = re.findall(r"^\s*(\w+) (?:-->|-\.->) (ds_\w+)$", mmd, re.M)
    assert links == [("shop_orders", "ds_MySQL")]  # et non shop-admin, premier par ordre alphabétique
    svg = (out / "evidence/diagrams/containers.svg").read_text(encoding="utf-8")
    assert re.findall(r'class="edge" data-a="([^"]+)" data-b="([^"]+)"', svg) == [("orders", "MySQL")]
    assert "Préfixe commun retiré : shop-" in svg and "…" not in svg
    assert len(res["artifacts"]["svg_files"]) == len(res["artifacts"]["png_files"])


def test_deux_manifestes_dans_un_dossier_font_un_seul_module(tmp_path: Path) -> None:
    repo = tmp_path / "pet"
    repo.mkdir()
    (repo / "pom.xml").write_text(_pom("spring-pet", f"<dependencies>{DRIVER}</dependencies>"), encoding="utf-8")
    (repo / "build.gradle").write_text("dependencies { runtimeOnly 'com.mysql:mysql-connector-j' }\n", encoding="utf-8")
    build_architecture_map(repo, output_dir=tmp_path / "out", render_png=True)
    svg = (tmp_path / "out/evidence/diagrams/containers.svg").read_text(encoding="utf-8")
    assert re.findall(r'class="node" data-a="([^"]+)"', svg) == ["spring-pet", "MySQL"]


def test_une_base_sans_module_identifie_reste_sans_lien(tmp_path: Path) -> None:
    repo = _shop(tmp_path)
    (repo / "shop-orders/pom.xml").write_text(_pom("shop-orders"), encoding="utf-8")
    (repo / "docker-compose.yml").write_text("services:\n  db:\n    image: mysql:8\n", encoding="utf-8")
    build_architecture_map(repo, output_dir=tmp_path / "out", render_png=True)
    svg = (tmp_path / "out/evidence/diagrams/containers.svg").read_text(encoding="utf-8")
    assert 'class="edge"' not in svg
    if "MySQL" in svg:
        assert "module non" in svg


def test_noms_courts_mais_jamais_ambigus() -> None:
    names = ["a.shop.customers.web", "a.shop.vets.web", "a.shop.vets.model"]
    assert package_labels(names) == {names[0]: "customers.web", names[1]: "vets.web", names[2]: "model"}
    assert shared_prefix(["shop-orders", "shop-billing", "shop-web"]) == "shop-"
    assert shared_prefix(["shop-orders", "shop-billing", "shop"]) == ""  # « shop » perdrait son nom
    assert shared_prefix(["shop-orders", "shop-billing"]) == ""
    assert shared_prefix(["shopping", "shopfront", "shop1"]) == ""  # jamais au milieu d'un mot


def test_service_commun_cite_une_fois() -> None:
    apps = ["web", "a", "b", "c", "conf"]
    links = [(x, "conf") for x in apps[:4]] + [("web", "a"), ("web", "b")]
    assert shared_services(apps, links) == {"conf": ["web", "a", "b", "c"]}
    # Sans autre lien, le schéma perdrait tout : rien n'est regroupé.
    assert shared_services(apps, links[:4]) == {}


def _spec() -> C4DiagramSpec:
    names = ["shop-web", "shop-a", "shop-b", "shop-c", "shop-conf"]
    els = [C4Element(id=n, name=n, kind="container", technology="Java", status="INFERRED") for n in names]
    rels = [C4Relation(source_id=n, target_id="shop-conf", label="Appelle", status="DECLARED") for n in names[:4]]
    rels += [C4Relation(source_id="shop-web", target_id="shop-a", label="Appelle", status="DECLARED")]
    return C4DiagramSpec(level="container", title="C4", elements=els, relations=rels)


def test_c4_ne_perd_ni_nom_ni_lien() -> None:
    svg = render_c4_svg(_spec())
    assert svg.count('class="edge"') == 1 and "utilisé par les 4 autres" in re.sub(r"</text><text[^>]*>", " ", svg)
    assert 'data-component-name="shop-conf"' in svg and "Tous les éléments : déduit" in svg


def test_couleur_par_role_et_mode_sombre() -> None:
    specs = build_c4_diagrams(component_id="x", component_name="X", system_name=None, identity_declared=True,
                              containers=[{"name": "x", "status": "DECLARED", "datastores": ["MySQL"]}], datastores=["MySQL"], brokers=["Kafka"],
                              external_systems=[], has_oidc_or_ingress=False, modules_for_components=[])
    svg = render_c4_svg(next(d for d in specs if d.level == "container"))
    colors = set(re.findall(r'(?:fill|stroke)="([^"]+)"', svg)) - {"none"}
    # Toute couleur passe par une variable : le mode sombre peut la changer.
    assert colors and all(c.startswith("var(--fig-") for c in colors)
    assert len({r[0] for r in ROLES.values()}) == len(ROLES)
    css = dark_figures_css()
    assert all(f"--{name}:{dark};" in css for name, dark in DARK_COLORS.values())


def _contrast(a: str, b: str) -> float:
    def lum(c: str) -> float:
        rgb = [int(c[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        return sum(w * (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4) for w, v in zip((0.2126, 0.7152, 0.0722), rgb, strict=True))

    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("role", sorted(ROLES))
def test_texte_lisible_de_jour_comme_de_nuit(role: str) -> None:
    fill, _edge, ink = ROLES[role]
    assert _contrast(fill, ink) >= 4.5
    assert _contrast(DARK_COLORS[fill][1], DARK_COLORS[ink][1]) >= 4.5


def test_police_livree_et_huit_points_imprimes() -> None:
    assert FONT_SANS[0] == "Inter" and (FONTS_DIR / "OFL.txt").is_file()
    assert font_face_css().count("data:font/woff2;base64,") == 2
    assert min(figures.FONT, figures.NOTE) * figures.MIN_SCALE >= 8


def test_dependances_cycle_visible_et_coupe_annoncee(tmp_path: Path) -> None:
    names = [f"p.m{i}" for i in range(40)]
    edges = [{"from": "p.m38", "to": "p.m39"}, {"from": "p.m39", "to": "p.m38"}]
    path = render_dependency_graph(names, edges, [["p.m38", "p.m39"]], [], tmp_path / "d.svg")
    assert path is not None
    svg = path.read_text(encoding="utf-8")
    assert svg.count('class="edge"') == 2 and "Ferme un cycle" in svg and "28 paquets les plus liés sur 40" in svg
