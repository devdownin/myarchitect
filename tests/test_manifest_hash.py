"""Empreinte du manifeste de supervision : JCS (RFC 8785) et règles de projection (A1.4)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from myarchitec.common.manifest_hash import canonicalize, content_hash, projection, with_content_hash

FIXTURE = Path(__file__).parent / "fixtures" / "supervision-manifest" / "v1.json"


def _v1() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- JCS (vecteurs de la RFC 8785)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0.0, "0"),
        (-0.0, "0"),
        (2000, "2000"),
        (2000.0, "2000"),
        (4.5, "4.5"),
        (0.002, "0.002"),
        (0.000001, "0.000001"),
        (1e-7, "1e-7"),
        (1e21, "1e+21"),
        (1e20, "100000000000000000000"),
        (123456789012345680000.0, "123456789012345680000"),
        (333333333.3333333, "333333333.3333333"),
        (5e-324, "5e-324"),
        (1.7976931348623157e308, "1.7976931348623157e+308"),
        (-1.5e-9, "-1.5e-9"),
    ],
)
def test_les_nombres_suivent_ecmascript(value: float, expected: str) -> None:
    assert canonicalize(value) == expected


def test_les_cles_sont_triees_en_unites_utf16() -> None:
    # Vecteur de la RFC 8785 §3.2.3 : l'emoji (paire de substitution) passe avant U+FB33.
    data = {"\u20ac": 1, "\r": 2, "\ufb33": 3, "1": 4, "\U0001F600": 5, "\u0080": 6, "\u00f6": 7}
    assert canonicalize(data) == '{"\\r":2,"1":4,"\u0080":6,"\u00f6":7,"\u20ac":1,"\U0001F600":5,"\ufb33":3}'


def test_les_chaines_echappent_au_minimum() -> None:
    assert canonicalize("a/b\n\u0001é\"") == '"a/b\\n\\u0001é\\""'
    assert canonicalize([None, True, False, {}]) == "[null,true,false,{}]"


def test_nan_et_l_infini_sont_refuses() -> None:
    with pytest.raises(ValueError):
        canonicalize(float("nan"))


# ---------------------------------------------------------------- règles de la projection


def _hash(data: dict) -> str:
    return content_hash(data)


def test_meme_contrat_meme_empreinte_quelles_que_soient_les_formes() -> None:
    base = _hash(_v1())
    permuted = _v1()
    permuted["nfrs"].reverse()
    permuted["kafka"]["produces"].reverse()
    next(n for n in permuted["nfrs"] if n["id"] == "NFR-LAT-01")["applies_to"] = ["prod", "prod"]
    assert _hash(permuted) == base

    sources = _v1()
    sources["kafka"]["produces"][0]["source"] = "src/Other.java:1-99"
    sources["source"]["commit"] = "ffffff0"
    sources["component"]["owner"] = "another-team"
    sources["component"]["previous_ids"] = ["x"]
    sources["component"]["version"] = "9.9.9"
    assert _hash(sources) == base

    as_float = _v1()
    as_float["nfrs"][0]["threshold"]["value"] = 2000.0
    assert _hash(as_float) == base

    explicit_null = _v1()
    explicit_null["nfrs"][1]["method"] = None
    explicit_null["flow_links"][0]["input_topic"] = None
    explicit_null["environments"]["staging"]["topics"] = {}
    assert _hash(explicit_null) == base


def test_les_chaines_sont_comparees_en_nfc() -> None:
    composed, decomposed = _v1(), _v1()
    composed["nfrs"][0]["method"] = "durée"
    decomposed["nfrs"][0]["method"] = "dure\u0301e"
    assert _hash(composed) == _hash(decomposed)


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda d: d["component"].update(component_id="order-svc"), id="renommage"),
        pytest.param(lambda d: d["component"].update(system="store"), id="systeme"),
        pytest.param(lambda d: d["nfrs"][0]["threshold"].update(value=1500), id="seuil"),
        pytest.param(
            lambda d: d["kafka"]["produces"].append({"logical_topic": "orders.cancelled", "event_type": "OrderCancelled"}),
            id="topic-ajoute",
        ),
        pytest.param(lambda d: d["environments"]["prod"].update(topic_prefix="p."), id="prefixe"),
        pytest.param(lambda d: d["nfrs"][0].update(data_source=None), id="source-de-mesure-retiree"),
    ],
)
def test_un_changement_de_contrat_change_l_empreinte(mutate) -> None:
    data = _v1()
    mutate(data)
    assert _hash(data) != _hash(_v1())


def test_la_projection_ne_garde_que_le_contrat() -> None:
    proj = projection(_v1())
    assert set(proj) == {"component", "kafka", "flow_links", "nfrs", "environments"}
    assert proj["component"] == {"component_id": "order-service", "system": "shop"}
    assert "source" not in json.dumps(proj).replace("data_source", "")


def test_l_empreinte_fournie_est_recalculee_jamais_crue() -> None:
    data = _v1()
    data["content_hash"] = "sha256:" + "a" * 64
    manifest = with_content_hash(data)
    assert manifest.content_hash == _hash(_v1())
    assert manifest.content_hash.startswith("sha256:") and len(manifest.content_hash) == 71


def test_une_empreinte_de_reference_reste_stable() -> None:
    # Valeur figée : si elle change, Argos Supervisor et Argos Architect ne s'accordent plus sur les manifestes déjà
    # publiés. Une modification volontaire des règles est un changement majeur du schéma.
    assert _hash(copy.deepcopy(_v1())) == EXPECTED_V1_HASH


EXPECTED_V1_HASH = "sha256:5f4ac75d2a652467086046f14829b991fe5609af133d24c76b45dc36d56cf8a6"


def test_tous_les_vecteurs_canoniques_argos_concordent() -> None:
    vectors_path = FIXTURE.parent / "manifest-hash-vectors.json"
    doc = json.loads(vectors_path.read_text(encoding="utf-8"))
    vectors = doc["vectors"]
    assert len(vectors) >= 3
    for entry in vectors:
        assert content_hash(entry["manifest"]) == entry["expected_content_hash"], entry["id"]

