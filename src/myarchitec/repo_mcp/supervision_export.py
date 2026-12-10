"""Export du manifeste de supervision d'un composant (ARGOS, action A1.4).

Le manifeste rassemble ce qui est **déclaré** : l'identité de ``catalog-info.yaml``, le contrat de
``argos-supervision.yaml`` (``kafka``, ``flow_links``, ``environments``) et ses ENF, lues par
``extract_nfr_specs``. Rien n'y est déduit du code : un topic vu dans le code et non déclaré est
rendu à côté du manifeste (``observed``), pour que l'équipe le déclare ou l'explique, jamais ajouté
d'office. L'empreinte est recalculée par ``with_content_hash`` (JCS, RFC 8785).

Un composant n'est pas exporté, et la raison est dite, quand son identité n'est pas déclarée, quand
sa déclaration contient une entrée invalide, ou quand le manifeste assemblé ne passe pas le modèle :
un manifeste auquel il manque une ENF qu'un responsable a écrite serait faux sans le dire.
"""

from __future__ import annotations

from collections.abc import Sequence
import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from myarchitec.common.manifest_hash import with_content_hash
from myarchitec.common.workspace import prepare_output_dir

from .kafka_flow import extract_kafka_flow
from .nfr_specs import extract_nfr_specs

IDENTITY_FIELDS = ("component_id", "system", "previous_ids", "owner", "version")
NFR_MANIFEST_DROP = ("measurement", "config_key")


def _repository(source: dict[str, Any]) -> str:
    location = str(source.get("location") or "")
    return Path(location.rstrip("/")).name.removesuffix(".git") or location or "repository"


def _commit(source: dict[str, Any]) -> str | None:
    if source.get("commit"):
        return str(source["commit"])
    if source.get("directory_sha256"):
        return f"sha256:{source['directory_sha256']}"
    return None


def _observed(service: dict[str, Any] | None, declared: dict[str, Any]) -> dict[str, Any]:
    kafka = declared.get("kafka") or {}
    declared_topics = {
        t.get("logical_topic") for t in [*(kafka.get("produces") or []), *(kafka.get("consumes") or [])]
        if isinstance(t, dict)
    }
    if service is None:
        return {"service": None, "not_declared": [], "declared_not_observed": sorted(t for t in declared_topics if t),
                "note": "aucun service du graphe Kafka ne correspond à ce composant"}
    seen = set(service.get("produces", [])) | set(service.get("consumes", []))
    return {
        "service": service.get("name"),
        "not_declared": sorted(seen - declared_topics),
        "declared_not_observed": sorted(t for t in declared_topics - seen if t),
        "note": (
            "Comparaison par nom : un topic logique déclaré peut porter un autre nom physique "
            "(environments). Un écart est une question pour l'équipe, pas une correction."
        ),
    }


def export_supervision_manifests(
    source_path: str | Path,
    ref: str | None = None,
    component_id: str | None = None,
    extra_excludes: Sequence[str] = (),
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Un manifeste par composant déclaré, ou la raison de ne pas l'exporter."""
    specs = extract_nfr_specs(source_path, ref=ref, extra_excludes=extra_excludes, max_items=10_000)
    flow = extract_kafka_flow(source_path, ref=ref, extra_excludes=extra_excludes, write_if_empty=False)
    services = {s.get("name"): s for s in flow.get("services", [])}
    source = flow.get("source") or {}
    commit = _commit(source)

    results: list[dict[str, Any]] = []
    for comp in specs["components"]:
        if comp["status"] != "declared":
            continue
        identity = comp.get("identity") or {}
        if component_id and identity.get("component_id") != component_id:
            continue
        entry: dict[str, Any] = {
            "path": comp["path"],
            "declaration": comp["declaration"],
            "component_id": identity.get("component_id"),
            "status": "refused",
            "reasons": [],
            "non_supervised": comp["non_supervised"],
            "config_checks": comp["config_checks"],
            "observed": _observed(services.get(comp["service"]), comp.get("contract") or {}),
        }
        if identity.get("status") != "declared":
            entry["reasons"].append(
                f"identité {identity.get('status', 'absent')} : un manifeste ne s'exporte que pour un "
                "composant déclaré dans catalog-info.yaml"
            )
        entry["reasons"].extend(f"{comp['declaration']} : {e}" for e in comp["errors"])
        entry["reasons"].extend(f"{i['source']} ({i.get('id') or 'sans id'}) : {'; '.join(i['errors'])}" for i in comp["invalid"])
        if commit is None:
            entry["reasons"].append("ni commit Git ni empreinte du dossier : la source du manifeste est inconnue")
        if not entry["reasons"]:
            data = {
                "component": {k: identity[k] for k in IDENTITY_FIELDS if identity.get(k) not in (None, [])},
                "source": {"repository": _repository(source), "commit": commit, "source_file": identity.get("source_file")},
                **(comp.get("contract") or {}),
                "nfrs": [{k: v for k, v in n.items() if k not in NFR_MANIFEST_DROP} for n in comp["nfrs"]],
            }
            try:
                manifest = with_content_hash(data)
            except ValidationError as exc:
                entry["reasons"].extend(
                    f"{'.'.join(str(p) for p in err['loc']) or 'manifeste'} : {err['msg']}" for err in exc.errors()
                )
            else:
                entry["status"] = "exported"
                entry["content_hash"] = manifest.content_hash
                entry["manifest"] = manifest.model_dump(mode="json", exclude_none=True)
        results.append(entry)

    files: list[str] = []
    if output_dir is not None:
        out = prepare_output_dir(Path(output_dir), create_evidence=False, create_work=False)
        for entry in results:
            if entry["status"] == "exported":
                path = out / f"{entry['component_id']}.supervision-manifest.json"
                path.write_text(json.dumps(entry["manifest"], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                files.append(str(path))
    return {
        "source": {"repository": _repository(source), "commit": commit},
        "exported": sum(1 for r in results if r["status"] == "exported"),
        "refused": sum(1 for r in results if r["status"] == "refused"),
        "without_declaration": [c["service"] for c in specs["components"] if c["status"] == "candidates_only"],
        "manifests": results,
        "files": files,
        "note": (
            "Seul ce qui est déclaré entre dans un manifeste ; les topics vus dans le code sont comparés, "
            "jamais ajoutés. Un composant sans argos-supervision.yaml n'a pas de manifeste."
        ),
    }
