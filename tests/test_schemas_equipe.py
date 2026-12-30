"""Schémas C4 écrits par l'équipe repris dans le DAT, et score d'audit cité par les spécifications."""

from __future__ import annotations

from pathlib import Path

import pytest

from myarchitec.common.governance import linked_score
from myarchitec.dat.documented_c4 import documented_diagrams
from myarchitec.dat.generator import generate_dat

C4 = '''# Architecture

## Vue d'ensemble

```mermaid
C4Context
    Person(user, "Vendeur", "Saisit les commandes, puis les suit.")
    System(shop, "Boutique", "Vend | livre.")
    System_Ext(pay, "Paiement (externe)", "Encaisse.", $tags="v1")
    Rel(user, shop, "Utilise", "HTTPS/8080")
    BiRel(shop, pay, "Encaisse")
    Rel(shop, inconnu, "Vers rien")
```

```mermaid
C4Container
    title Conteneurs de la boutique
    System_Boundary(s, "Boutique") {
        Container(api, "API", "Java 21", "Reçoit les commandes.")
        ContainerDb(db, "Base", "PostgreSQL")
        ContainerQueue(q, "Bus", "Kafka")
    }
    Person(user, "Vendeur")
    Rel_D(user, api, "Appelle")
```

```mermaid
flowchart LR
    a --> b
```
'''


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "shop"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "architecture.md").write_text(C4, encoding="utf-8")
    (repo / "docs" / "architecture.fr.md").write_text(C4, encoding="utf-8")
    (repo / "docs" / "c.puml").write_text(
        "@startuml\n!include C4_Component.puml\n' Component(x, \"commenté\", \"\")\nComponent(svc, \"Service\", \"Spring\", \"Calcule.\")\n@enduml\n", encoding="utf-8")
    (repo / "pom.xml").write_text("<project><artifactId>shop</artifactId></project>", encoding="utf-8")
    return repo


def test_mermaid_c4_et_plantuml(tmp_path: Path) -> None:
    found, limits = documented_diagrams(_repo(tmp_path))
    assert limits == [] and [d.level for d in found] == ["context", "container", "component"], "la copie n'est pas reprise deux fois"
    context, container, component = found
    assert context.title == "Vue d'ensemble" and container.title == "Conteneurs de la boutique"
    assert {e.name: e.kind for e in context.elements} == {"Vendeur": "person", "Boutique": "system", "Paiement (externe)": "external_system"}
    assert context.elements[0].description == "Saisit les commandes, puis les suit."
    assert [(r.source_id, r.target_id, r.protocol) for r in context.relations] == [("user", "shop", "HTTPS/8080"), ("shop", "pay", None), ("pay", "shop", None)]
    assert {e.name: (e.kind, e.boundary) for e in container.elements} == {
        "API": ("container", "Boutique"), "Base": ("database", "Boutique"), "Bus": ("broker", "Boutique"), "Vendeur": ("person", None)}
    assert [e.name for e in component.elements] == ["Service"]
    assert all(d.syntax_valid and e.status == "DECLARED" and e.evidence_refs for d in found for e in d.elements)


def test_le_dat_les_montre_avec_leur_source(tmp_path: Path) -> None:
    res = generate_dat(_repo(tmp_path), tmp_path / "out")["generated_files"]
    md, html = (Path(res[k]).read_text(encoding="utf-8") for k in ("md", "html"))
    assert "### Schémas écrits par l'équipe" in md and "#### Vue d'ensemble" in md
    assert "Source : `docs/architecture.fr.md:5`" in md and "| Boutique | – | Vend \\| livre. |" in md
    assert "Conteneurs de la boutique" in html


def test_sans_schema_pas_de_chapitre(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("```mermaid\nflowchart LR\n a --> b\n```\n", encoding="utf-8")
    assert documented_diagrams(tmp_path) == ([], [])


@pytest.mark.parametrize(("rate", "evaluable", "text"), [
    (0.86, 7, "score non significatif (couverture 14 %)"), (0.1, 40, "score `57.7/100`")])
def test_les_specifications_citent_le_score_comme_l_audit(rate: float, evaluable: int, text: str) -> None:
    audit = {"summary": {"overall_maturity": {"score_0_100": 57.7, "level": "medium"}, "not_verifiable_rate": rate,
                         "compliance_stats": {"evaluable": evaluable}}}
    assert linked_score(audit) == text
    assert linked_score({}) == "sans score"
