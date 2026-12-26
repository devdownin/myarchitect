"""Identité déclarée d'un composant, lue dans ``catalog-info.yaml`` (ARGOS, A1.2).

L'identité ne se déduit pas du code : ``kafka_flow_graph`` nomme un service d'après le répertoire
de son module, ce qui change au premier déplacement (constat A0.1). Elle se **déclare** donc dans
le fichier que Backstage lit déjà, et ce module ne fait que la lire. Un fichier absent donne
``absent``, jamais un identifiant fabriqué depuis le nom du répertoire : un identifiant deviné
rattacherait la supervision au contrat d'un autre composant.

Correspondance avec le format Backstage (``kind: Component``) :

- ``metadata.name`` → ``component_id`` ;
- ``spec.system`` → ``system``, référence d'entité comprise (``system:default/shop`` → ``shop``) ;
- ``spec.owner`` → ``owner`` ;
- annotation ``argos.io/previous-ids`` (liste séparée par des virgules) → ``previous_ids``,
  Backstage n'ayant pas de champ pour les anciens noms d'un composant.

Rien d'autre n'est exigé : un ``catalog-info.yaml`` que Backstage accepte suffit, sans champ
propre à Argos Architect, et l'annotation est facultative.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from pydantic import ValidationError
import yaml

from myarchitec.common.supervision_manifest import ComponentIdentity

CATALOG_FILE_NAMES = ("catalog-info.yaml", "catalog-info.yml")
PREVIOUS_IDS_ANNOTATION = "argos.io/previous-ids"

ABSENT_NOTE = "aucun catalog-info.yaml : identité non déclarée, le nom du service n'en est pas une"


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _entity_name(ref: Any) -> Any:
    """Le nom d'une référence d'entité Backstage ``[kind:][namespace/]name``."""
    if not isinstance(ref, str):
        return ref
    return ref.split(":", 1)[-1].rsplit("/", 1)[-1]


def _component_entry(doc: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    metadata = doc.get("metadata") if isinstance(doc.get("metadata"), dict) else {}
    spec = doc.get("spec") if isinstance(doc.get("spec"), dict) else {}
    annotations = metadata.get("annotations") if isinstance(metadata.get("annotations"), dict) else {}
    raw_previous = annotations.get(PREVIOUS_IDS_ANNOTATION) or ""
    previous = [p.strip() for p in str(raw_previous).split(",") if p.strip()]
    candidate = {
        "component_id": metadata.get("name"),
        "system": _entity_name(spec.get("system")),
        "previous_ids": sorted(set(previous)),
        "owner": spec.get("owner"),
    }
    try:
        identity = ComponentIdentity.model_validate(candidate)
    except ValidationError as exc:
        name = metadata.get("name") or "?"
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or 'composant'} : {err['msg']}" for err in exc.errors()
        )
        return None, f"Component « {name} » : {problems}"
    return identity.model_dump(exclude_none=True), None


def read_catalog_file(path: Path, root: Path) -> dict[str, Any]:
    """Les composants déclarés dans un fichier, et ce qui n'a pas pu y être lu."""
    source_file = _rel(path, root)
    try:
        documents = [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d is not None]
    except (yaml.YAMLError, UnicodeDecodeError, OSError) as exc:
        return {"source_file": source_file, "components": [], "errors": [f"illisible : {exc}"]}
    components: list[dict[str, Any]] = []
    errors: list[str] = []
    for doc in documents:
        if not isinstance(doc, dict):
            errors.append("document YAML qui n'est pas un objet")
            continue
        # Les autres entités (System, API, Resource…) décrivent le contexte, pas ce composant.
        if str(doc.get("kind", "")).lower() != "component":
            continue
        entry, error = _component_entry(doc)
        if entry is not None:
            components.append(entry)
        if error is not None:
            errors.append(error)
    # Des entités lues, aucune Component : un fichier de contexte, pas une déclaration ratée.
    context_only = bool(documents) and not components and not errors
    return {"source_file": source_file, "components": components, "errors": errors, "context_only": context_only}


class IdentityResolver:
    """Identité d'un répertoire : le ``catalog-info.yaml`` le plus proche, sans dépasser ``root``.

    Deux modules sous un même fichier racine reçoivent donc la même identité : c'est le cas d'un
    composant découpé en modules de build, que l'équipe déclare une seule fois.
    """

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self._files: dict[Path, Path | None] = {}
        self._parsed: dict[Path, dict[str, Any]] = {}

    def _parsed_file(self, path: Path) -> dict[str, Any]:
        if path not in self._parsed:
            self._parsed[path] = read_catalog_file(path, self.root)
        return self._parsed[path]

    def _catalog_file(self, directory: Path) -> Path | None:
        directory = directory.resolve()
        if directory in self._files:
            return self._files[directory]
        found: Path | None = None
        for candidate in [directory, *directory.parents]:
            try:
                candidate.relative_to(self.root)
            except ValueError:
                break
            here = next((candidate / n for n in CATALOG_FILE_NAMES if (candidate / n).is_file()), None)
            # Un fichier qui ne décrit que le contexte (Location, System…) n'est l'identité d'aucun
            # module : à la racine d'un monorepo, il rendait « invalid » chaque composant sans le sien.
            if here is not None and not self._is_context_only(here):
                found = here
                break
            if candidate == self.root:
                break
        self._files[directory] = found
        return found

    def _is_context_only(self, path: Path) -> bool:
        parsed = self._parsed_file(path)
        return not parsed["components"] and not parsed["errors"] and parsed.get("context_only", False)

    def identity_of(self, directory: Path) -> dict[str, Any]:
        path = self._catalog_file(directory)
        if path is None:
            return {"status": "absent", "note": ABSENT_NOTE}
        return identity_from_catalog(self._parsed_file(path))


def identity_from_catalog(parsed: dict[str, Any]) -> dict[str, Any]:
    components, errors = parsed["components"], parsed["errors"]
    base = {"source_file": parsed["source_file"]}
    if len(components) == 1 and not errors:
        return {"status": "declared", **base, **components[0]}
    if len(components) > 1:
        # Plusieurs Component dans un fichier : rien ne dit lequel ce répertoire réalise.
        return {
            "status": "ambiguous",
            **base,
            "candidates": sorted(c["component_id"] for c in components),
            "note": "plusieurs Component dans ce fichier : placer un catalog-info.yaml par module",
            **({"errors": errors} if errors else {}),
        }
    if errors:
        return {"status": "invalid", **base, "errors": errors}
    return {"status": "invalid", **base, "errors": ["aucune entité kind: Component"]}


def merge_identities(identities: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """L'identité d'un service à partir de celles de ses fichiers."""
    seen = list(identities)
    if not seen:
        return {"status": "absent", "note": ABSENT_NOTE}
    declared = {(i["component_id"], i["source_file"]): i for i in seen if i["status"] == "declared"}
    others = [i for i in seen if i["status"] != "declared"]
    if len(declared) == 1 and not others:
        return next(iter(declared.values()))
    if declared:
        files = sorted({i.get("source_file", "—") for i in seen if i.get("source_file")})
        return {
            "status": "ambiguous",
            "candidates": sorted({cid for cid, _ in declared}),
            "source_files": files,
            "note": "les fichiers de ce service relèvent de plusieurs déclarations, ou d'aucune pour certains",
        }
    if any(i["status"] == "ambiguous" for i in others):
        return next(i for i in others if i["status"] == "ambiguous")
    if any(i["status"] == "invalid" for i in others):
        return next(i for i in others if i["status"] == "invalid")
    return {"status": "absent", "note": ABSENT_NOTE}
