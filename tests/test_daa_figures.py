"""Figures du DAA : rien de tronqué, rien d'inventé, taille imprimable."""

from __future__ import annotations

from pathlib import Path

from PIL import Image
import pytest

from myarchitec.daa import figures
from myarchitec.daa.figures import LANDSCAPE, PORTRAIT, split_name, render_figure


def _drawn(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Textes réellement dessinés."""
    seen: list[str] = []
    original = figures.Canvas.text

    def spy(self, x, y, s, *a, **k):  # noqa: ANN001, ANN002, ANN003
        seen.append(s)
        return original(self, x, y, s, *a, **k)

    monkeypatch.setattr(figures.Canvas, "text", spy)
    return seen


def _size_ok(path: Path, landscape: bool) -> bool:
    with Image.open(path) as img:
        w, h = (img.size[i] * 72 / img.info["dpi"][i] for i in (0, 1))
    page = LANDSCAPE if landscape else PORTRAIT
    return w <= page[0] + 2 and h <= page[1] + 2


@pytest.mark.parametrize("name", ["UserOrganizationRepository", "com.acme.shop.reservation", "POST /api/v2/{id}/x", "HTTPServer2Ab", "a"])
def test_un_nom_coupe_reste_entier(name: str) -> None:
    for width in (20, 45, 200):
        assert "".join(split_name(name, width)) == name


def test_sequence_garde_les_appels_internes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _drawn(monkeypatch)
    arrows: list[tuple[float, float, int]] = []
    original = figures.Canvas.arrow
    monkeypatch.setattr(figures.Canvas, "arrow", lambda self, x, y, dx, *a, **k: (arrows.append((x, y, dx)), original(self, x, y, dx, *a, **k))[1])
    src = ('sequenceDiagram\n    participant Client as "Client"\n    participant A as "VeryLongControllerNameForAClass"\n'
           "    Client->>A: GET /x\n    A->>A: findSomethingVeryPrecise()\n")
    (fig,) = render_figure(src, tmp_path / "s.png")
    assert _size_ok(fig.path, fig.landscape)
    assert len(arrows) == 2  # l'appel interne a sa flèche
    assert "2. findSomethingVeryPrecise()" in seen and "VeryLongControllerNameForAClass" in "".join(seen)


def test_modele_de_donnees_cardinalites_et_heritage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _drawn(monkeypatch)
    src = ('erDiagram\n    Owner {\n        Integer id PK\n        String name\n    }\n    Pet {\n        Integer id PK\n    }\n    Cat\n'
           '    Owner ||--o{ Pet : "pets"\n    Pet ||--o| Cat : "hérite"\n    Pet }o--o| Pet : "parent"\n')
    (fig,) = render_figure(src, tmp_path / "e.png")
    assert not fig.note and _size_ok(fig.path, fig.landscape)
    assert {"Owner", "Pet", "Cat", "name", "Integer PK"} <= set(seen)
    # « hérite » n'est pas une relation : elle ne porte pas de cardinalité.
    assert sorted(s for s in seen if s in {"1", "0..1", "0..n"}) == ["0..1", "0..n", "0..n", "1"]


def test_graphe_dense_devient_matrice(tmp_path: Path) -> None:
    n = 12
    src = "flowchart LR\n" + "".join(f'    c{i}["pkg.module{i}"]\n' for i in range(n)) + "".join(
        f"    c{i} --> c{j}\n" for i in range(n) for j in range(n) if i != j and (i + j) % 2)
    (fig,) = render_figure(src, tmp_path / "m.png")
    assert fig.matrix and "deux sens" in fig.note and _size_ok(fig.path, fig.landscape)


def test_grand_modele_decoupe_sans_perdre_entite_ni_relation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _drawn(monkeypatch)
    n = 70
    ents = "".join(f"    Entity{i} {{\n        Long id PK\n" + "".join(f"        String attribute{k}\n" for k in range(11)) + "    }\n" for i in range(n))
    rels = "".join(f'    Entity{i} }}o--|| Entity{i // 3} : "r"\n' for i in range(1, n))
    figs = render_figure("erDiagram\n" + ents + rels, tmp_path / "g.png")
    assert len(figs) > 1 and all(_size_ok(f.path, f.landscape) for f in figs)
    assert [f.note.split(".")[0] for f in figs] == [f"Partie {k} sur {len(figs)}" for k in range(1, len(figs) + 1)]
    # Les essais qui ne tiennent pas ne dessinent rien : ce qui est dessiné est ce qui est rendu.
    assert {f"Entity{i}" for i in range(n)} <= set(seen)
    assert seen.count("0..n") == seen.count("1") == n - 1


def test_word_aucune_figure_ne_depasse_sa_page(tmp_path: Path) -> None:
    from docx import Document
    from docx.enum.section import WD_ORIENT

    from myarchitec.daa.docx import write_daa_docx

    def model(n: int, attrs: int) -> str:
        ents = "".join(f"    E{i} {{\n" + "".join(f"        String attribute{k}\n" for k in range(attrs)) + "    }\n" for i in range(n))
        return "erDiagram\n" + ents + "".join(f'    E{i} }}o--|| E0 : "r"\n' for i in range(1, n))

    chain = "erDiagram\n" + "".join(f"    LongEntityName{i}\n" for i in range(7)) + "".join(
        f'    LongEntityName{i} }}o--|| LongEntityName{i + 1} : "r"\n' for i in range(6))
    md = "# T\n\n## 1. Modèle\n\n" + "".join(f"### P{i}\n\n```mermaid\n{src}```\n\n" for i, src in enumerate((chain, model(6, 9), model(12, 4))))
    knowledge = {"project_name": "p", "generated_at": "2026-12-22", "source": {"commit": None, "branch": None}, "components": {"total": 1}, "tables_unread": [],
                 "interfaces": {"endpoints": []}, "data_model": {"summary": {"entities": 1, "relations": 0}}, "questions": []}
    res = write_daa_docx(knowledge, md, tmp_path)
    doc = Document(res["path"])
    assert res["figures"] >= 3 and any(s.orientation == WD_ORIENT.LANDSCAPE for s in doc.sections)
    for section in doc.sections:
        room_w, room_h = section.page_width - section.left_margin - section.right_margin, section.page_height - section.top_margin - section.bottom_margin
        for block in section.iter_inner_content():
            for inline in getattr(block, "_p", None).iter("{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}extent") if hasattr(block, "_p") else ():
                assert int(inline.get("cx")) <= room_w and int(inline.get("cy")) <= room_h * 0.85
