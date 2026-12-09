"""Identité déclarée dans catalog-info.yaml, lue par discover_topology et kafka_flow_graph (A1.2)."""

from __future__ import annotations

from pathlib import Path

from myarchitec.repo_mcp.catalog_info import IdentityResolver, merge_identities, read_catalog_file
from myarchitec.repo_mcp.kafka_flow import extract_kafka_flow
from myarchitec.repo_mcp.topology import discover_project_topology

POM = "<project><artifactId>{name}</artifactId>{modules}</project>\n"
SENDER = """package shop;
import org.springframework.kafka.core.KafkaTemplate;
public class Sender {{
    void send(KafkaTemplate<String, String> t) {{ t.send("{topic}", key, value); }}
}}
"""


def _catalog(name: str, system: str = "shop", owner: str = "group:team-orders", previous: str | None = None) -> str:
    annotations = f"  annotations:\n    kex-sentinel.io/previous-ids: \"{previous}\"\n" if previous else ""
    return (
        "apiVersion: backstage.io/v1alpha1\nkind: Component\n"
        f"metadata:\n  name: {name}\n{annotations}"
        f"spec:\n  type: service\n  lifecycle: production\n  owner: {owner}\n  system: {system}\n"
    )


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _one_component(root: Path) -> Path:
    _write(root, "pom.xml", POM.format(name="orders", modules=""))
    _write(root, "catalog-info.yaml", _catalog("order-service"))
    _write(root, "src/main/java/shop/Sender.java", SENDER.format(topic="orders.created"))
    return root


def _two_modules_one_component(root: Path) -> Path:
    _write(root, "pom.xml", POM.format(name="orders", modules="<modules><module>api</module><module>worker</module></modules>"))
    _write(root, "catalog-info.yaml", _catalog("order-service"))
    for module, topic in (("api", "orders.created"), ("worker", "orders.shipped")):
        _write(root, f"{module}/pom.xml", POM.format(name=module, modules=""))
        _write(root, f"{module}/src/main/java/shop/Sender.java", SENDER.format(topic=topic))
    return root


def test_un_depot_a_un_composant_porte_son_identite_declaree(tmp_path: Path) -> None:
    repo = _one_component(tmp_path / "orders")
    identity = discover_project_topology(repo)["applications"][0]["identity"]
    assert identity == {
        "status": "declared",
        "source_file": "catalog-info.yaml",
        "component_id": "order-service",
        "system": "shop",
        "previous_ids": [],
        "owner": "group:team-orders",
    }
    [service] = extract_kafka_flow(repo)["services"]
    # Le nom reste celui du répertoire ; l'identité vient du fichier, pas de ce nom.
    assert service["name"] == "orders"
    assert service["identity"]["component_id"] == "order-service"


def test_deux_modules_sous_un_meme_fichier_sont_un_seul_composant(tmp_path: Path) -> None:
    repo = _two_modules_one_component(tmp_path / "orders")
    apps = discover_project_topology(repo)["applications"]
    assert {a["name"] for a in apps} >= {"api", "worker"}
    assert {a["identity"]["component_id"] for a in apps} == {"order-service"}
    services = extract_kafka_flow(repo)["services"]
    assert {s["name"] for s in services} == {"api", "worker"}
    assert {s["identity"]["component_id"] for s in services} == {"order-service"}


def test_un_composant_renomme_garde_ses_anciens_identifiants(tmp_path: Path) -> None:
    repo = tmp_path / "orders"
    _one_component(repo)
    _write(repo, "catalog-info.yaml", _catalog("order-service", previous="orders, legacy-orders,orders"))
    identity = discover_project_topology(repo)["applications"][0]["identity"]
    assert identity["component_id"] == "order-service"
    assert identity["previous_ids"] == ["legacy-orders", "orders"]


def test_sans_fichier_l_identite_est_absente_et_jamais_deduite(tmp_path: Path) -> None:
    repo = tmp_path / "orders"
    _one_component(repo)
    (repo / "catalog-info.yaml").unlink()
    identity = discover_project_topology(repo)["applications"][0]["identity"]
    assert identity["status"] == "absent"
    assert "component_id" not in identity
    [service] = extract_kafka_flow(repo)["services"]
    assert service["identity"]["status"] == "absent"


def test_une_reference_d_entite_backstage_donne_le_nom_du_systeme(tmp_path: Path) -> None:
    path = tmp_path / "catalog-info.yaml"
    path.write_text(_catalog("order-service", system="system:default/shop"), encoding="utf-8")
    [component] = read_catalog_file(path, tmp_path)["components"]
    assert component["system"] == "shop"


def test_les_autres_entites_backstage_sont_ignorees(tmp_path: Path) -> None:
    path = tmp_path / "catalog-info.yaml"
    path.write_text(
        "apiVersion: backstage.io/v1alpha1\nkind: System\nmetadata:\n  name: shop\nspec:\n  owner: x\n---\n"
        + _catalog("order-service")
        + "---\napiVersion: backstage.io/v1alpha1\nkind: API\nmetadata:\n  name: orders-api\nspec:\n  type: asyncapi\n",
        encoding="utf-8",
    )
    identity = IdentityResolver(tmp_path).identity_of(tmp_path)
    assert identity["status"] == "declared"
    assert identity["component_id"] == "order-service"


def test_plusieurs_composants_dans_un_fichier_sont_ambigus(tmp_path: Path) -> None:
    (tmp_path / "catalog-info.yaml").write_text(_catalog("order-service") + "---\n" + _catalog("billing"), encoding="utf-8")
    identity = IdentityResolver(tmp_path).identity_of(tmp_path)
    assert identity["status"] == "ambiguous"
    assert identity["candidates"] == ["billing", "order-service"]


def test_un_fichier_invalide_le_dit_sans_inventer_d_identite(tmp_path: Path) -> None:
    (tmp_path / "catalog-info.yaml").write_text(_catalog("Order Service"), encoding="utf-8")
    identity = IdentityResolver(tmp_path).identity_of(tmp_path)
    assert identity["status"] == "invalid"
    assert "component_id" not in identity
    (tmp_path / "catalog-info.yaml").write_text("kind: [", encoding="utf-8")
    assert IdentityResolver(tmp_path).identity_of(tmp_path)["status"] == "invalid"
    (tmp_path / "catalog-info.yaml").write_text(_catalog("order-service").replace("  system: shop\n", ""), encoding="utf-8")
    assert IdentityResolver(tmp_path).identity_of(tmp_path)["status"] == "invalid"


def test_la_recherche_ne_remonte_pas_au_dessus_de_la_racine(tmp_path: Path) -> None:
    (tmp_path / "catalog-info.yaml").write_text(_catalog("workspace"), encoding="utf-8")
    service = tmp_path / "svc"
    service.mkdir()
    assert IdentityResolver(service).identity_of(service)["status"] == "absent"


def test_un_fichier_de_module_l_emporte_sur_celui_de_la_racine(tmp_path: Path) -> None:
    (tmp_path / "catalog-info.yaml").write_text(_catalog("order-service"), encoding="utf-8")
    module = tmp_path / "billing" / "src"
    module.mkdir(parents=True)
    (tmp_path / "billing" / "catalog-info.yaml").write_text(_catalog("billing"), encoding="utf-8")
    assert IdentityResolver(tmp_path).identity_of(module)["component_id"] == "billing"


def test_un_service_a_cheval_sur_deux_declarations_est_ambigu() -> None:
    a = {"status": "declared", "component_id": "a", "source_file": "a/catalog-info.yaml", "system": "s", "previous_ids": []}
    b = {**a, "component_id": "b", "source_file": "b/catalog-info.yaml"}
    assert merge_identities([a, b])["status"] == "ambiguous"
    assert merge_identities([a, {"status": "absent"}])["status"] == "ambiguous"
    assert merge_identities([a, dict(a)]) == a
    assert merge_identities([])["status"] == "absent"
