"""ENF déclarées, lues en spécifications de supervision typées (ARGOS, action A1.3).

Le relevé A0.2 l'a montré : aucun dépôt n'énonce ses ENF, il porte des seuils. Le bloc ``nfrs`` du
manifeste est donc **déclaratif** : un responsable du composant l'écrit dans
``argos-supervision.yaml``, à côté de ``catalog-info.yaml``, souvent en partant des candidates de
``propose_nfr_candidates``. Ce module lit cette déclaration et la rend telle que le manifeste la
portera :

- chaque ENF est validée contre ``NfrSpec`` ; une entrée invalide est rendue avec ses erreurs, jamais
  corrigée ni ignorée en silence ;
- chaque ENF cite sa source : celle qu'elle déclare, sinon la ligne de la déclaration ;
- une ENF sans ``data_source`` est marquée ``NON_SUPERVISED`` : elle reste visible, rien ne la mesure ;
- une ENF qui nomme sa clé de configuration (``config_key``) est confrontée à la valeur du dépôt, et un
  désaccord est signalé plutôt que tranché ;
- **repli** : un composant sans déclaration n'a aucune ENF. Ses candidates sont rendues à part, pour
  qu'un humain les valide ; aucune n'est promue d'office.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError
import yaml

from myarchitec.common.exclusions import iter_audit_files
from myarchitec.common.supervision_manifest import NfrSpec

from .catalog_info import IdentityResolver
from .nfr_candidates import _service_of, propose_nfr_candidates
from .spec_surfaces import scan_roots

DECLARATION_FILE_NAMES = ("argos-supervision.yaml", "argos-supervision.yml")
CONTRACT_KEYS = ("kafka", "flow_links", "environments")
NON_SUPERVISED = "NON_SUPERVISED"
SUPERVISED = "SUPERVISED"


def _entry_lines(text: str) -> list[int]:
    """Ligne (1-based) de chaque entrée de ``nfrs``, dans l'ordre ; vide si la forme est autre."""
    try:
        node = yaml.compose(text)
    except yaml.YAMLError:
        return []
    if not isinstance(node, yaml.MappingNode):
        return []
    for key, value in node.value:
        if getattr(key, "value", None) == "nfrs" and isinstance(value, yaml.SequenceNode):
            return [item.start_mark.line + 1 for item in value.value]
    return []


def _errors(exc: ValidationError) -> list[str]:
    return [f"{'.'.join(str(p) for p in err['loc']) or 'entrée'} : {err['msg']}" for err in exc.errors()]


def read_declaration(path: Path, root: Path) -> dict[str, Any]:
    """Les ENF d'un fichier de déclaration, validées une à une."""
    rel = path.resolve().relative_to(root.resolve()).as_posix()
    result: dict[str, Any] = {"declaration": rel, "nfrs": [], "invalid": [], "errors": [], "contract": {}}
    try:
        text = path.read_text(encoding="utf-8-sig")
        data = yaml.safe_load(text)
    except (yaml.YAMLError, UnicodeDecodeError, OSError) as exc:
        result["errors"].append(f"illisible : {exc}")
        return result
    if data is None:
        return result
    if not isinstance(data, dict) or not isinstance(data.get("nfrs", []), list):
        result["errors"].append("attendu : un objet dont « nfrs » est une liste")
        return result
    # Le reste du contrat (kafka, flow_links, environments) se déclare dans le même fichier ; il est
    # validé à l'export, avec le manifeste entier.
    result["contract"] = {k: data[k] for k in CONTRACT_KEYS if k in data}
    lines = _entry_lines(text)
    seen: set[str] = set()
    for index, entry in enumerate(data.get("nfrs") or []):
        line = lines[index] if index < len(lines) else 1
        site = f"{rel}:{line}"
        if not isinstance(entry, dict):
            result["invalid"].append({"index": index, "source": site, "errors": ["entrée qui n'est pas un objet"]})
            continue
        candidate = {"source": site, **entry}
        try:
            spec = NfrSpec.model_validate(candidate)
        except ValidationError as exc:
            result["invalid"].append({"index": index, "id": entry.get("id"), "source": site, "errors": _errors(exc)})
            continue
        if spec.id in seen:
            result["invalid"].append({"index": index, "id": spec.id, "source": site, "errors": ["id en double"]})
            continue
        seen.add(spec.id)
        nfr = spec.model_dump(mode="json", exclude_none=True)
        nfr["measurement"] = SUPERVISED if spec.data_source else NON_SUPERVISED
        config_key = entry.get("config_key")
        if isinstance(config_key, str) and config_key.strip():
            nfr["config_key"] = config_key.strip()
        result["nfrs"].append(nfr)
    return result


def _config_check(nfr: dict[str, Any], candidates: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    key = nfr.get("config_key")
    if not key:
        return None
    cand = candidates.get(key)
    if cand is None:
        return {"id": nfr["id"], "config_key": key, "status": "not_found",
                "note": "clé absente de la configuration lue : le seuil déclaré n'a pas d'appui dans le dépôt"}
    in_repo = (cand.get("threshold") or {}).get("value")
    declared = nfr["threshold"]["value"]
    if in_repo is None:
        status = "from_deployment"
    elif in_repo == declared and not cand.get("other_values"):
        status = "agrees"
    else:
        status = "disagrees"
    return {
        "id": nfr["id"],
        "config_key": key,
        "status": status,
        "declared": declared,
        "in_repo": in_repo,
        "other_values": cand.get("other_values", []),
        "value_from_deployment": cand.get("value_from_deployment", False),
        "config_source": cand.get("source"),
    }


def extract_nfr_specs(
    source_path: str | Path,
    ref: str | None = None,
    extra_excludes: Sequence[str] = (),
    max_items: int = 200,
) -> dict[str, Any]:
    """ENF déclarées par composant, typées, chacune avec sa source et son état de mesure."""
    proposal = propose_nfr_candidates(source_path, ref=ref, extra_excludes=extra_excludes, max_items=10_000)
    by_service: dict[str, list[dict[str, Any]]] = {}
    for cand in proposal["candidates"]:
        by_service.setdefault(cand["service"], []).append(cand)

    components: list[dict[str, Any]] = []
    with scan_roots(source_path, ref=ref, extra_excludes=extra_excludes) as (topology, roots):
        apps = [(a.get("path") or ".", a.get("name") or "") for a in topology.get("applications", [])]
        for root, prefix, label in roots:
            resolver = IdentityResolver(root)
            for path in sorted(iter_audit_files(root, extra_excludes=extra_excludes)):
                if path.name not in DECLARATION_FILE_NAMES:
                    continue
                directory = path.parent
                rel_dir = directory.resolve().relative_to(root.resolve()).as_posix() or "."
                shown_dir = f"{prefix}/{rel_dir}".rstrip("/.") if prefix else rel_dir
                service = prefix or _service_of(rel_dir if rel_dir != "." else "", apps, label)
                declared = read_declaration(path, root)
                if prefix:
                    declared["declaration"] = f"{prefix}/{declared['declaration']}"
                    for item in [*declared["nfrs"], *declared["invalid"]]:
                        if "source" in item and not item["source"].startswith(prefix + "/"):
                            item["source"] = f"{prefix}/{item['source']}"
                service_candidates = by_service.get(service, [])
                keyed = {c["key"]: c for c in service_candidates}
                checks = [c for c in (_config_check(n, keyed) for n in declared["nfrs"]) if c]
                referenced = {n.get("config_key") for n in declared["nfrs"]}
                components.append({
                    "service": service,
                    "path": shown_dir or ".",
                    "identity": resolver.identity_of(directory),
                    "status": "declared",
                    **declared,
                    "non_supervised": [n["id"] for n in declared["nfrs"] if n["measurement"] == NON_SUPERVISED],
                    "config_checks": checks,
                    "uncovered_candidates": [c["id"] for c in service_candidates if c["key"] not in referenced],
                })
    declared_services = {c["service"] for c in components}
    # Repli : sans déclaration, aucune ENF. Les candidates restent des propositions à valider.
    for service, cands in sorted(by_service.items()):
        if service in declared_services:
            continue
        components.append({
            "service": service,
            "path": None,
            "identity": None,
            "status": "candidates_only",
            "declaration": None,
            "nfrs": [],
            "invalid": [],
            "errors": [],
            "contract": {},
            "non_supervised": [],
            "config_checks": [],
            "uncovered_candidates": [c["id"] for c in cands],
        })
    components.sort(key=lambda c: (c["status"] != "declared", c["service"], c["path"] or ""))
    candidates_by_id = {c["id"]: c for c in proposal["candidates"]}
    nfr_count = sum(len(c["nfrs"]) for c in components)
    return {
        "topology": proposal["topology"],
        "declaration_files": list(DECLARATION_FILE_NAMES),
        "components_declared": sum(1 for c in components if c["status"] == "declared"),
        "nfr_count": nfr_count,
        "non_supervised_count": sum(len(c["non_supervised"]) for c in components),
        "invalid_count": sum(len(c["invalid"]) for c in components),
        "truncated": len(components) > max_items,
        "components": components[:max_items],
        # Le détail des seules candidates encore à traiter, pour que l'appelant n'ait pas à les relire.
        "candidates": {
            cid: candidates_by_id[cid] for c in components[:max_items] for cid in c["uncovered_candidates"]
        },
        "note": (
            "Seules les ENF déclarées dans argos-supervision.yaml entrent dans le manifeste. Une ENF sans "
            "data_source est NON_SUPERVISED : visible, mais rien ne la mesure. Un composant sans déclaration "
            "n'a que des candidates, qu'un responsable valide ; l'absence de déclaration ne prouve pas "
            "l'absence d'exigence."
        ),
    }
