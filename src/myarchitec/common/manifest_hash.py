"""Empreinte `content_hash` du manifeste de supervision (ARGOS, A1.4).

`content_hash = "sha256:" + hex(SHA-256(JCS(projection)))`. Les règles de la projection sont dans
`docs/supervision-manifest.md` ; chacune est un test de `tests/test_manifest_hash.py`. Argos Supervisor
recalcule cette empreinte : les deux côtés doivent donc la calculer exactement pareil, d'où une
canonicalisation normée (RFC 8785) plutôt qu'un `json.dumps(sort_keys=True)` dont la forme des
nombres et l'ordre des clés non ASCII diffèrent de celle d'un lecteur Java.
"""

from __future__ import annotations

from decimal import Decimal
import hashlib
import json
import math
from typing import Any
import unicodedata

from .supervision_manifest import SupervisionManifest

# Tableaux sans ordre métier et leur clé naturelle. Une liste de chaînes est triée et dédoublonnée.
NATURAL_KEYS: dict[tuple[str, ...], tuple[str, ...]] = {
    ("kafka", "produces"): ("logical_topic", "event_type"),
    ("kafka", "consumes"): ("logical_topic", "consumer_group"),
    ("flow_links",): ("process_id", "step_name"),
    ("nfrs",): ("id",),
}
# Champs qui bougent sans changer le contrat : citations `fichier:lignes`.
EXCLUDED_KEYS = frozenset({"source"})


def projection(manifest: SupervisionManifest | dict[str, Any]) -> dict[str, Any]:
    """L'objet dont on prend l'empreinte, avant canonicalisation."""
    data = (
        manifest.model_dump(mode="json")
        if isinstance(manifest, SupervisionManifest)
        else SupervisionManifest.model_validate(manifest).model_dump(mode="json")
    )
    # `previous_ids`, `owner`, `version` et l'objet `source` de tête sont exclus : seuls
    # l'identifiant et le système entrent, un renommage change donc l'empreinte.
    raw = {
        "component": {"component_id": data["component"]["component_id"], "system": data["component"]["system"]},
        "kafka": data.get("kafka"),
        "flow_links": data.get("flow_links"),
        "nfrs": data.get("nfrs"),
        "environments": data.get("environments"),
    }
    cleaned = _clean(raw, ())
    return cleaned if isinstance(cleaned, dict) else {}


def _clean(value: Any, path: tuple[str, ...]) -> Any:
    """NFC, exclusions, absents ≡ nuls ≡ vides retirés, tableaux triés. ``None`` = à retirer."""
    if value is None:
        return None
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value)
    if isinstance(value, bool) or isinstance(value, (int, float)):
        return value
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if key in EXCLUDED_KEYS:
                continue
            cleaned = _clean(item, path + (key,))
            if cleaned is not None:
                out[unicodedata.normalize("NFC", key)] = cleaned
        return out or None
    if isinstance(value, list):
        items = [c for c in (_clean(item, path) for item in value) if c is not None]
        if not items:
            return None
        if all(isinstance(i, str) for i in items):
            return sorted(set(items))
        key_fields = NATURAL_KEYS.get(path)
        if key_fields:
            items.sort(key=lambda i: tuple(str(i.get(f, "")) for f in key_fields))
        return items
    raise TypeError(f"Valeur non sérialisable dans le manifeste : {type(value).__name__}")


def canonicalize(value: Any) -> str:
    """Sérialisation JCS (RFC 8785) : clés triées en unités UTF-16, nombres à la ECMAScript."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (int, float)):
        return _es_number(float(value))
    if isinstance(value, list):
        return "[" + ",".join(canonicalize(v) for v in value) + "]"
    if isinstance(value, dict):
        keys = sorted(value, key=lambda k: k.encode("utf-16-be"))
        return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + canonicalize(value[k]) for k in keys) + "}"
    raise TypeError(f"Type non canonicalisable : {type(value).__name__}")


def _es_number(x: float) -> str:
    """`Number.prototype.toString` : la forme la plus courte qui relit le même double (RFC 8785 §3.2.2.3)."""
    if math.isnan(x) or math.isinf(x):
        raise ValueError("NaN et l'infini n'ont pas de forme JSON")
    if x == 0:
        return "0"
    sign = "-" if x < 0 else ""
    # `repr` donne déjà les chiffres les plus courts qui relisent le même double ; seule la mise
    # en forme (position du point, exposant) diffère d'ECMAScript.
    _, digits_t, exponent = Decimal(repr(abs(x))).normalize().as_tuple()
    digits = "".join(str(d) for d in digits_t)
    k, n = len(digits), len(digits) + int(exponent)
    if k <= n <= 21:
        body = digits + "0" * (n - k)
    elif 0 < n <= 21:
        body = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        body = "0." + "0" * (-n) + digits
    else:
        e = n - 1
        mantissa = digits[0] + ("." + digits[1:] if k > 1 else "")
        body = f"{mantissa}e{'+' if e > 0 else '-'}{abs(e)}"
    return sign + body


def content_hash(manifest: SupervisionManifest | dict[str, Any]) -> str:
    canonical = canonicalize(projection(manifest))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


PLACEHOLDER_HASH = "sha256:" + "0" * 64


def with_content_hash(data: dict[str, Any]) -> SupervisionManifest:
    """Le manifeste avec son empreinte calculée ; une valeur fournie est écrasée, jamais crue."""
    draft = SupervisionManifest.model_validate({**data, "content_hash": PLACEHOLDER_HASH})
    return draft.model_copy(update={"content_hash": content_hash(draft)})


__all__ = ["canonicalize", "content_hash", "projection", "with_content_hash"]
