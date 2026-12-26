"""Publication des manifestes de supervision dans le dépôt des manifestes (ARGOS, action A1.5).

La chaîne de CI est ``export → signature → publication`` : ``myarchitec supervision-manifest --out``
écrit les manifestes, la CI les signe (Sigstore, ``<fichier>.sigstore.json`` à côté), puis
``myarchitec publish-manifests`` les dépose et rend les événements « manifeste publié ».

Trois règles :

- **Rien n'est publié sans être revérifié.** Chaque fichier est relu par le modèle et son
  ``content_hash`` recalculé : un fichier modifié après l'export (à la main, ou entre l'export et la
  signature) est refusé, au lieu d'être déposé sous une empreinte qui ne le décrit plus.
- **Un manifeste publié ne se remplace pas.** Le dépôt répond ``409`` à une seconde écriture du même
  commit ; le manifeste déjà publié est alors relu. Même empreinte : c'est un rejeu, rien ne change.
  Autre empreinte : c'est une erreur, puisqu'un commit n'a qu'un contrat.
- **L'événement suit le dépôt, jamais l'inverse.** Un événement n'est rendu que pour un manifeste
  effectivement présent dans le dépôt ; Argos Supervisor, qui le reçoit, y lit toujours le fichier.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
import json
from pathlib import Path
from typing import Any
import urllib.error
import urllib.request

from pydantic import ValidationError

from myarchitec.common.manifest_hash import content_hash
from myarchitec.common.supervision_manifest import SupervisionManifest

MANIFEST_SUFFIX = ".supervision-manifest.json"
BUNDLE_SUFFIX = ".sigstore.json"
TIMEOUT_S = 20


def _location(component_id: str, commit: str) -> str:
    return f"/manifests/{component_id}/{commit}.json"


def _http(method: str, url: str, body: bytes | None = None, token: str | None = None) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, method=method)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:  # noqa: S310 (URL fournie par l'opérateur)
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


Transport = Callable[[str, str, bytes | None, str | None], tuple[int, bytes]]


def _verified(path: Path) -> tuple[SupervisionManifest | None, str | None]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        manifest = SupervisionManifest.model_validate(data)
    except (OSError, json.JSONDecodeError, ValidationError) as exc:
        return None, f"illisible ou invalide : {exc}"
    expected = content_hash(manifest)
    if manifest.content_hash != expected:
        return None, f"content_hash {manifest.content_hash} ne décrit pas ce fichier ({expected}) : modifié après l'export"
    return manifest, None


def publish_manifests(
    directory: str | Path,
    repository_url: str,
    token: str | None,
    transport: Transport = _http,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, Any]:
    """Dépose chaque manifeste du dossier (et sa signature) et rend les événements à émettre."""
    base = repository_url.rstrip("/")
    results: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    files = sorted(Path(directory).glob(f"*{MANIFEST_SUFFIX}"))
    for path in files:
        entry: dict[str, Any] = {"file": str(path), "status": "refused"}
        results.append(entry)
        manifest, problem = _verified(path)
        if manifest is None:
            entry["reason"] = problem
            continue
        component_id = manifest.component.component_id
        # Hors Git, le commit est « sha256:<empreinte> » : le deux-points reste admis dans le chemin.
        location = _location(component_id, manifest.source.commit)
        entry.update({"component_id": component_id, "commit": manifest.source.commit,
                      "content_hash": manifest.content_hash, "location": location})
        body = path.read_bytes()
        status, _ = transport("PUT", base + location, body, token)
        if status == 409:
            got_status, existing = transport("GET", base + location, None, None)
            try:
                existing_hash = json.loads(existing).get("content_hash") if got_status == 200 else None
            except json.JSONDecodeError:
                existing_hash = None
            if existing_hash != manifest.content_hash:
                entry["reason"] = (
                    f"déjà publié pour ce commit avec une autre empreinte ({existing_hash}) : un commit n'a qu'un contrat"
                )
                continue
            entry["status"] = "already_published"
        elif status in (200, 201, 204):
            entry["status"] = "published"
        else:
            entry["reason"] = f"le dépôt a répondu {status} à l'écriture"
            continue
        bundle = path.with_name(path.name + BUNDLE_SUFFIX)
        if bundle.is_file():
            bundle_status, _ = transport("PUT", base + location + BUNDLE_SUFFIX, bundle.read_bytes(), token)
            entry["signature"] = "published" if bundle_status in (200, 201, 204, 409) else f"refusée ({bundle_status})"
        else:
            entry["signature"] = "absente"
        if entry["status"] == "published":
            events.append({
                "component_id": component_id,
                "commit": manifest.source.commit,
                "content_hash": manifest.content_hash,
                "schema_version": manifest.schema_version,
                "location": location,
                "signature": location + BUNDLE_SUFFIX if entry["signature"] == "published" else None,
                "published_at": now().strftime("%Y-%m-%dT%H:%M:%SZ"),
            })
    return {
        "repository": base,
        "published": sum(1 for r in results if r["status"] == "published"),
        "already_published": sum(1 for r in results if r["status"] == "already_published"),
        "refused": sum(1 for r in results if r["status"] == "refused"),
        "results": results,
        "events": events,
        "note": (
            "Un événement par manifeste nouvellement déposé ; un rejeu n'en produit pas, le dépôt n'ayant "
            "pas changé. La clé de l'événement est le component_id."
        ),
    }


def events_as_key_value_lines(events: list[dict[str, Any]]) -> str:
    """Une ligne ``component_id<TAB>json`` par événement, pour ``kafka-console-producer --property parse.key=true``."""
    return "".join(f"{e['component_id']}\t{json.dumps(e, ensure_ascii=False, separators=(',', ':'))}\n" for e in events)
