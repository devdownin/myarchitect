"""Tous les documents dessinent le même graphe, et le contrôle des faits de référence le vérifie."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

from myarchitec.common.models import SourceDescriptor, SourceKind
from myarchitec.common.workspace import infer_project_name
from myarchitec.daa.generator import generate_daa
from myarchitec.dat.generator import generate_dat
from myarchitec.dat.system_graph import graph_mermaid, system_graph
from myarchitec.dex.generator import generate_dex
from myarchitec.repo_mcp.architecture import build_architecture_map
from myarchitec.report_mcp.spec_bootstrap import bootstrap_spec_workspace
from myarchitec.report_mcp.spec_figures import _parse_flowchart, render_mermaid_figures

_SPEC = importlib.util.spec_from_file_location("check_reference_facts", Path(__file__).resolve().parents[1] / "scripts" / "check_reference_facts.py")
assert _SPEC and _SPEC.loader
facts = importlib.util.module_from_spec(_SPEC)
sys.modules["check_reference_facts"] = facts
_SPEC.loader.exec_module(facts)

POM = "<project><modelVersion>4.0.0</modelVersion>{}<groupId>x</groupId><artifactId>{}</artifactId><version>1</version>{}</project>"
PARENT = "<parent><groupId>x</groupId><artifactId>shop</artifactId><version>1</version></parent>"
DRIVER = "<dependencies><dependency><groupId>com.mysql</groupId><artifactId>mysql-connector-j</artifactId></dependency></dependencies>"


def _write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return root


def _shop(root: Path) -> Path:
    app = "package x.{0};\n@org.springframework.boot.autoconfigure.SpringBootApplication\npublic class App {{}}\n"
    return _write(root, {
        "README.md": "# Shop\n\nShop sells spare parts to garages, from the quote to the delivery.\n",
        "pom.xml": POM.format("", "shop", "<packaging>pom</packaging><modules><module>orders</module><module>web</module></modules>"),
        "orders/pom.xml": POM.format(PARENT, "orders", DRIVER), "web/pom.xml": POM.format(PARENT, "web", ""),
        "orders/src/main/java/x/orders/App.java": app.format("orders"), "web/src/main/java/x/web/App.java": app.format("web"),
        "orders/src/main/java/x/orders/OrderRepository.java": "package x.orders;\nimport org.springframework.data.jpa.repository.JpaRepository;\n"
                                                              "public interface OrderRepository extends JpaRepository<Order, Long> {}\n",
        "web/src/main/java/x/web/OrdersClient.java": "package x.web;\nimport org.springframework.cloud.openfeign.FeignClient;\n"
                                                     '@FeignClient(name = "orders", url = "http://orders:8080")\npublic interface OrdersClient {}\n'})


def test_chaque_document_dessine_les_memes_blocs_et_les_memes_liens(tmp_path: Path) -> None:
    repo, out = _shop(tmp_path / "shop"), tmp_path / "out"
    build_architecture_map(repo, output_dir=out)
    containers = (out / "evidence/diagrams/containers.mmd").read_text(encoding="utf-8")
    (out / "architecture-overview.md").write_text(f"## Vue (C4)\n\n```mermaid\n{containers}```\n", encoding="utf-8")
    generate_dat(repo, output_dir=out / "dat")
    generate_daa(repo, output_dir=out / "daa")
    generate_dex(repo, output_dir=out / "dex")
    bootstrap_spec_workspace(source_path=repo, output_dir=out / "specs", render_initial_docs=True)
    dossier = facts.Dossier(out, repo)
    assert dossier.links() == {("web", "orders"), ("orders", "MySQL")}
    assert {name: len(links) for name, (_, links) in dossier.views.items() if not links} == {}
    assert facts.same_blocks(dossier) is None
    assert facts.purpose_everywhere(dossier) is None and "spare parts" in dossier.specs


def test_compose_dit_la_base_que_le_code_ne_nomme_pas(tmp_path: Path) -> None:
    repo = _write(tmp_path / "app", {
        "src/App.java": "public class App {}\n",
        "docker-compose.yml": "services:\n  api:\n    build: .\n    depends_on:\n      - store\n  store:\n    image: mariadb:11\n"})
    graph = system_graph(repo, "app")
    assert [(x["source"], x["target"], x["status"]) for x in graph["links"]] == [("app", "MariaDB", "INFERRED")]


def test_un_mot_reserve_de_mermaid_n_efface_pas_un_bloc() -> None:
    graph = {"nodes": [{"name": n, "kind": "container", "technology": ""} for n in ("Endpoint.API", "Style", "web")],
             "links": [{"source": "web", "target": n, "status": "DECLARED"} for n in ("Endpoint.API", "Style")]}
    nodes, edges = _parse_flowchart(graph_mermaid(graph))
    assert {n.title for n in nodes} == {"Endpoint.API", "Style", "web"} and len(edges) == 2


def test_un_schema_dit_une_seule_fois_le_prefixe_commun(tmp_path: Path) -> None:
    names = ("pet-shop-web", "pet-shop-orders", "pet-shop-stock")
    graph = {"nodes": [{"name": n, "kind": "container", "technology": ""} for n in names], "links": [{"source": names[0], "target": names[1], "status": "DECLARED"}]}
    [figure] = render_mermaid_figures(graph_mermaid(graph), tmp_path / "vue.svg")
    drawn = figure.path.read_text(encoding="utf-8")
    assert "Préfixe commun retiré : pet-shop-" in drawn and ">orders<" in drawn


def test_une_copie_de_travail_ne_donne_pas_son_nom_au_projet() -> None:
    copy = SourceDescriptor(kind=SourceKind.LOCAL_DIR, location="/repos/orders", resolved_root="/tmp/orders-audit-src", directory_sha256="1")
    assert infer_project_name(copy) == "orders"


def _dossier(tmp_path: Path, links: str) -> facts.Dossier:
    graph = '{"system_graph": {"style": "s", "nodes": [{"name": "web", "kind": "container"}, {"name": "Kafka", "kind": "broker"}], "links": [{"source": "web", "target": "Kafka"}]}}'
    diagram = f'```mermaid\nflowchart LR\n    web["web / Java [DECLARED]"]\n    br_Kafka{{{{"Kafka / Messaging [INFERRED]"}}}}\n{links}```\n'
    _write(tmp_path, {"src/a.py": "x = 1\n", "o/daa/daa-knowledge.json": graph, "o/daa/daa.md": "Preuve `src/a.py:1`\n", "o/architecture-overview.md": "## Vue (C4)\n\n" + diagram,
                      "o/dat/dat.md": "### C4 Niveau 2 — Conteneurs\n\n" + diagram, "o/dex/dex.md": "### 4.2 Vue\n\n" + diagram, "o/specs/01-a.md": "### Systèmes externes\n\n" + diagram})
    return facts.Dossier(tmp_path / "o", tmp_path)


def test_le_controle_voit_un_lien_perdu_et_une_citation_fausse(tmp_path: Path) -> None:
    good = _dossier(tmp_path / "a", '    web -.->|"Publie [INFERRED]"| br_Kafka\n')
    assert facts.same_blocks(good) is None and facts.citations(good) is None
    bad = _dossier(tmp_path / "b", "")
    assert "DAT : lien web vers Kafka manquant" in str(facts.same_blocks(bad))
    (bad.out / "dex/dex.md").write_text("Voir `src/a.py:9`\n", encoding="utf-8")
    assert "src/a.py:9" in str(facts.citations(bad))


def test_un_document_absent_est_un_fait_perdu(tmp_path: Path) -> None:
    lost = dict(facts.verdicts("petclinic", facts.Dossier(tmp_path, tmp_path)))
    assert all(lost.values())
