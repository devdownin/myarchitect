"""Tests du modèle et du schéma du manifeste de supervision (Kex Sentinel, A1.1)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import jsonschema
import pytest
from pydantic import ValidationError

from myarchitec.common.export_schemas import default_schemas_dir
from myarchitec.common.supervision_manifest import (
    SUPERVISION_MANIFEST_SCHEMA_VERSION,
    NfrType,
    SupervisionManifest,
)

FIXTURES = Path(__file__).parent / "fixtures" / "supervision-manifest"


def _schema() -> dict:
    return json.loads((default_schemas_dir() / "supervision-manifest.schema.json").read_text(encoding="utf-8"))


def _v1() -> dict:
    return json.loads((FIXTURES / "v1.json").read_text(encoding="utf-8"))


def test_un_manifeste_v1_publie_se_lit_toujours() -> None:
    # Règle de compatibilité : un fichier de chaque version majeure publiée reste lisible.
    manifest = SupervisionManifest.model_validate(_v1())
    assert manifest.component.component_id == "order-service"
    assert manifest.nfrs[1].data_source is None
    assert manifest.nfrs[2].type is NfrType.BUSINESS
    jsonschema.validate(_v1(), _schema())


def test_la_version_courante_est_une_version_majeure_un() -> None:
    assert SUPERVISION_MANIFEST_SCHEMA_VERSION.split(".")[0] == "1"


def test_le_modele_et_le_schema_acceptent_le_meme_fichier_serialise() -> None:
    dumped = SupervisionManifest.model_validate(_v1()).model_dump(mode="json", exclude_none=True)
    jsonschema.validate(dumped, _schema())


def test_un_champ_inconnu_est_ignore_par_le_modele_et_le_schema() -> None:
    # Compatibilité mineure : un lecteur N lit un fichier N+0.1 qui porte un champ de plus.
    data = _v1()
    data["future_field"] = {"x": 1}
    data["nfrs"][0]["future_option"] = True
    SupervisionManifest.model_validate(data)
    jsonschema.validate(data, _schema())


def test_un_seuil_ecrit_en_chaine_est_refuse() -> None:
    data = _v1()
    data["nfrs"][0]["threshold"]["value"] = "2000"
    with pytest.raises(ValidationError):
        SupervisionManifest.model_validate(data)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, _schema())


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda d: d["component"].update(component_id="Order Service"), id="identifiant-espace"),
        pytest.param(lambda d: d["component"].update(component_id="a" * 64), id="identifiant-trop-long"),
        pytest.param(lambda d: d.update(content_hash="md5:abc"), id="empreinte-mal-formee"),
        pytest.param(lambda d: d.update(schema_version="1.0"), id="version-non-semver"),
        pytest.param(lambda d: d["nfrs"][0].update(window="5 minutes"), id="fenetre-libre"),
        pytest.param(lambda d: d["nfrs"][0].update(type="network"), id="type-inconnu"),
        pytest.param(lambda d: d["kafka"]["produces"][0].update(source="OrderPublisher.java"), id="source-sans-ligne"),
        pytest.param(lambda d: d.pop("source"), id="origine-absente"),
    ],
)
def test_le_modele_et_le_schema_refusent_les_memes_formes(mutate) -> None:
    data = _v1()
    mutate(data)
    with pytest.raises(ValidationError):
        SupervisionManifest.model_validate(data)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, _schema())


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d["nfrs"].append(copy.deepcopy(d["nfrs"][0])), "nfrs"),
        (lambda d: d["kafka"]["produces"].append(copy.deepcopy(d["kafka"]["produces"][0])), "kafka.produces"),
        (lambda d: d["kafka"]["consumes"].append(copy.deepcopy(d["kafka"]["consumes"][0])), "kafka.consumes"),
        (lambda d: d["flow_links"].append(copy.deepcopy(d["flow_links"][0])), "flow_links"),
        (lambda d: d["environments"]["prod"]["topics"].update({"inventory.reserved": "x"}), "non déclarés"),
        (lambda d: d["nfrs"][0].update(applies_to=["qa"]), "environnements inconnus"),
        (lambda d: d["nfrs"][2].pop("process_id"), "exige process_id"),
        (lambda d: d["nfrs"][0].update(process_id="order-to-invoice"), "portée 'process'"),
        (lambda d: d["component"]["previous_ids"].append("order-service"), "previous_ids"),
    ],
)
def test_les_incoherences_internes_sont_refusees_par_le_modele(mutate, message: str) -> None:
    data = _v1()
    mutate(data)
    with pytest.raises(ValidationError, match=message):
        SupervisionManifest.model_validate(data)


def test_sans_environnement_declare_applies_to_reste_libre() -> None:
    data = _v1()
    data.pop("environments")
    manifest = SupervisionManifest.model_validate(data)
    assert manifest.nfrs[0].applies_to == ["prod"]
