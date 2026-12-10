"""Export du manifeste de supervision d'un composant déclaré (ARGOS A1.4)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

from myarchitec.cli import main
from myarchitec.common.supervision_manifest import SupervisionManifest
from myarchitec.repo_mcp.server import IMPLEMENTED_TOOLS
from myarchitec.repo_mcp.supervision_export import export_supervision_manifests

CATALOG = (
    "apiVersion: backstage.io/v1alpha1\nkind: Component\nmetadata:\n  name: {name}\n"
    "spec:\n  type: service\n  owner: team-orders\n  system: shop\n"
)
SENDER = """package shop;
import org.springframework.kafka.core.KafkaTemplate;
public class Sender {
    void send(KafkaTemplate<String, String> kafkaTemplate) {
        kafkaTemplate.send("orders.created", id, json);
        kafkaTemplate.send("orders.audit", id, json);
    }
}
"""
DECLARATION = """\
kafka:
  produces:
    - {logical_topic: orders.created, event_type: OrderCreated, business_key_path: $.orderId}
nfrs:
  - id: NFR-LATENCE
    type: application
    metric: latency
    unit: s
    aggregation: p95
    window: 5m
    threshold: {comparator: lte, value: 2}
    criticality: high
"""


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _repo(root: Path, declaration: str = DECLARATION, catalog: str | None = CATALOG.format(name="orders")) -> Path:
    _write(root, "pom.xml", "<project><artifactId>orders</artifactId></project>\n")
    _write(root, "src/main/java/shop/Sender.java", SENDER)
    if catalog is not None:
        _write(root, "catalog-info.yaml", catalog)
    _write(root, "argos-supervision.yaml", declaration)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "init"], cwd=root, check=True)
    return root


def test_le_manifeste_assemble_le_declare_avec_son_empreinte_et_son_commit(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "orders")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()

    result = export_supervision_manifests(repo)

    [entry] = result["manifests"]
    assert entry["status"] == "exported"
    manifest = SupervisionManifest.model_validate(entry["manifest"])
    assert manifest.component.component_id == "orders"
    assert manifest.source.commit == head
    assert manifest.source.source_file == "catalog-info.yaml"
    assert manifest.content_hash == entry["content_hash"]
    assert [p.logical_topic for p in manifest.kafka.produces] == ["orders.created"]
    assert manifest.nfrs[0].source == "argos-supervision.yaml:5"
    # NON_SUPERVISED est un état de lecture, pas un champ du contrat.
    assert "measurement" not in entry["manifest"]["nfrs"][0]
    assert entry["non_supervised"] == ["NFR-LATENCE"]


def test_un_topic_vu_dans_le_code_et_non_declare_est_compare_jamais_ajoute(tmp_path: Path) -> None:
    result = export_supervision_manifests(_repo(tmp_path / "orders"))

    [entry] = result["manifests"]
    assert entry["observed"]["not_declared"] == ["orders.audit"]
    assert "orders.audit" not in json.dumps(entry["manifest"])


def test_l_empreinte_ne_bouge_pas_avec_le_commit(tmp_path: Path) -> None:
    first = export_supervision_manifests(_repo(tmp_path / "a"))["manifests"][0]
    repo = _repo(tmp_path / "b")
    _write(repo, "README.md", "doc\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "doc"], cwd=repo, check=True)
    second = export_supervision_manifests(repo)["manifests"][0]

    assert first["manifest"]["source"]["commit"] != second["manifest"]["source"]["commit"]
    assert first["content_hash"] == second["content_hash"]


def test_identite_non_declaree_refusee_avec_sa_raison(tmp_path: Path) -> None:
    result = export_supervision_manifests(_repo(tmp_path / "orders", catalog=None))

    [entry] = result["manifests"]
    assert entry["status"] == "refused"
    assert "manifest" not in entry
    assert entry["reasons"][0].startswith("identité absent")


def test_une_enf_invalide_empeche_l_export(tmp_path: Path) -> None:
    broken = DECLARATION.replace("window: 5m", "window: bientôt")
    [entry] = export_supervision_manifests(_repo(tmp_path / "orders", declaration=broken))["manifests"]

    assert entry["status"] == "refused"
    assert any("NFR-LATENCE" in r and "window" in r for r in entry["reasons"])


def test_un_contrat_kafka_invalide_empeche_l_export(tmp_path: Path) -> None:
    broken = DECLARATION.replace(", event_type: OrderCreated", "")
    [entry] = export_supervision_manifests(_repo(tmp_path / "orders", declaration=broken))["manifests"]

    assert entry["status"] == "refused"
    assert any("event_type" in r for r in entry["reasons"])


def test_cli_ecrit_le_fichier_et_echoue_sur_un_refus(tmp_path: Path, capsys) -> None:
    repo = _repo(tmp_path / "orders")
    out = tmp_path / "out"

    assert main(["supervision-manifest", str(repo), "--out", str(out)]) == 0
    written = json.loads((out / "orders.supervision-manifest.json").read_text(encoding="utf-8"))
    assert written["component"]["component_id"] == "orders"

    refused = _repo(tmp_path / "anonymous", catalog=None)
    assert main(["supervision-manifest", str(refused)]) == 1
    assert "refusé" in capsys.readouterr().out


def test_outil_mcp_declare() -> None:
    assert "export_supervision_manifest" in IMPLEMENTED_TOOLS
