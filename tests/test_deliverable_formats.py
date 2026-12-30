"""Chaque livrable attendu existe en Word et en HTML, et la vue transverse montre les liens Kafka."""

from __future__ import annotations

from pathlib import Path

from docx import Document
import pytest

from myarchitec.cli import run_analyze
from myarchitec.daa.figures import DiagramEdge, DiagramNode, render_split
from myarchitec.dat.docx import _blocks
from myarchitec.dat.generator import generate_dat, regenerate_dat_from_snapshot
from myarchitec.repo_mcp.kafka_flow import extract_kafka_flow
from myarchitec.repo_mcp.kafka_landscape import build_kafka_landscape, discover_repositories, write_landscape
from myarchitec.repo_mcp.system_landscape import extract_system_landscape
from myarchitec.report_mcp.kafka_findings import kafka_flow_signals

PRODUCER = 'class Pub { KafkaTemplate<String, Order> template; void go(Order o) { template.send("orders", o.id(), o); } }\n'
LISTENER = 'class Sub { @KafkaListener(topics = "orders", groupId = "billing-group") public void on(Order o) {} }\n'


def _repo(root: Path, name: str, java: str, *, git: bool = True) -> Path:
    repo = root / name
    (repo / "src/main/java").mkdir(parents=True)
    (repo / "pom.xml").write_text(f"<project><artifactId>{name}</artifactId></project>\n", encoding="utf-8")
    (repo / "src/main/java/Main.java").write_text(java, encoding="utf-8")
    if git:
        (repo / ".git").mkdir()
    return repo


@pytest.fixture
def portfolio(tmp_path: Path) -> Path:
    root = tmp_path / "si"
    _repo(root, "orders", PRODUCER)
    _repo(root, "billing", LISTENER, git=False)
    return root


def _text(path: Path) -> str:
    doc = Document(str(path))
    return "\n".join([p.text for p in doc.paragraphs] + [c.text for t in doc.tables for r in t.rows for c in r.cells])


def test_copie_sans_git_a_cote_d_un_depot_git(portfolio: Path) -> None:
    assert [p.name for p in discover_repositories(portfolio)] == ["billing", "orders"]


def test_un_dossier_de_regroupement_avec_manifeste_ne_masque_pas_ses_depots(tmp_path: Path) -> None:
    group = tmp_path / "groupe"
    _repo(group, "a", PRODUCER)
    (group / "pom.xml").write_text("<project/>", encoding="utf-8")
    assert [p.name for p in discover_repositories(tmp_path)] == ["a"]


def test_vue_systeme_montre_les_liens_kafka_en_word_et_html(portfolio: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    res = extract_system_landscape([portfolio], output_dir=out)
    assert res["edges"] == [{"source": "orders", "target": "billing", "kind": "kafka", "detail": "topic:orders", "evidence": [res["edges"][0]["evidence"][0]]}]
    page = (out / "system-landscape.html").read_text(encoding="utf-8")
    assert "<svg" in page and "topic Kafka" in page and "http://" not in page.replace("http://www.w3.org/2000/svg", "")
    assert len(Document(str(out / "system-landscape.docx")).inline_shapes) == 1
    assert "billing" in _text(out / "system-landscape.docx")


def test_services_d_un_monorepo_rattaches_a_leur_depot(portfolio: Path) -> None:
    mono = portfolio / "mono"
    for name in ("api", "worker"):
        _repo(mono, name, LISTENER, git=False)
    (mono / "pom.xml").write_text("<project><modules><module>api</module><module>worker</module></modules></project>", encoding="utf-8")
    edges = extract_system_landscape([portfolio])["edges"]
    assert {e["target"] for e in edges} == {"billing", "mono"}


def test_analyse_multi_depots_annonce_ses_fichiers(portfolio: Path, tmp_path: Path) -> None:
    res = run_analyze(str(portfolio), output_dir=tmp_path / "p")
    for view in ("kafka", "system"):
        for fmt in ("html", "docx"):
            assert Path(res["artifacts"][view][fmt]).is_file()


def test_graphe_kafka_dans_le_word_et_groupes_nommes(portfolio: Path, tmp_path: Path) -> None:
    flows = [(r.name, extract_kafka_flow(r)) for r in discover_repositories(portfolio)]
    files = write_landscape(build_kafka_landscape(flows), tmp_path / "k")
    doc = Document(files["docx"])
    assert len(doc.inline_shapes) == 1
    assert doc.inline_shapes[0].width <= doc.sections[0].page_width
    # Le trait application → groupe passait derrière un topic : il n'est plus tracé.
    assert "return e.type!=='DEPLOYS'&&" in Path(files["html"]).read_text(encoding="utf-8")


def test_groupe_relie_a_un_topic_n_est_pas_orphelin(portfolio: Path) -> None:
    flow = extract_kafka_flow(portfolio / "billing")
    assert flow["consumer_groups"] == [{"group": "billing-group", "services": ["billing"], "topics": ["orders"]}]
    assert "KAFKA-009" not in {s["rule_id"] for s in kafka_flow_signals(flow)}


def test_dat_word_depuis_le_code_et_depuis_un_instantane(portfolio: Path, tmp_path: Path) -> None:
    res = generate_dat(portfolio / "orders", tmp_path / "dat")
    docx, md = Path(res["generated_files"]["docx"]), (tmp_path / "dat/dat.md").read_text(encoding="utf-8")
    word = Document(str(docx))
    titles = [p.text for p in word.paragraphs if p.style.name.startswith("Heading")]
    assert [t.lstrip("# ") for t in md.splitlines() if t.startswith("## ")] == [t for t in titles if t in md and f"\n## {t}\n" in md]
    assert len(word.inline_shapes) >= 2
    assert 'href="dat.docx"' in (tmp_path / "dat/dat.html").read_text(encoding="utf-8")
    again = regenerate_dat_from_snapshot(tmp_path / "dat/dat-knowledge.json", tmp_path / "again")
    assert _text(Path(again["generated_files"]["docx"])) == _text(docx)


def test_dat_word_accepte_un_gabarit_aux_tableaux_irreguliers() -> None:
    blocks = _blocks("---\na: 1\n---\n# T\n> **Note :** x\n| A | B |\n|---|---|\n| 1 |\n| 1 | 2 | 3 |\n```sh\nls\n```\n")
    assert blocks == [("h0", "T"), ("quote", "**Note :** x"), ("table", (["A", "B"], [["1", ""], ["1", "2 | 3"]])), ("code", "ls")]


def test_un_grand_graphe_est_partage_sans_perdre_un_lien(tmp_path: Path) -> None:
    nodes = [DiagramNode(f"{k}{i}", f"{k}-{i}") for k in "ab" for i in range(60)]
    edges = [DiagramEdge(f"a{i}", f"b{i}", group=str(i)) for i in range(60)]
    figures = render_split(nodes, edges, tmp_path, "g", suffix=".svg")
    svg = "".join(f.path.read_text(encoding="utf-8") for f in figures)
    assert len(figures) > 1
    assert all(f"a-{i} → b-{i}<" in svg for i in range(60))
