"""Filtrage déterministe du bruit boilerplate framework et normalisation polyglotte des radicaux métier (ONTO-1).

Conçu pour débruiter les graphes d'architecture, surfaces de spécifications et alignements de concepts
entre dépôts Java, C#/.NET, Python et TypeScript sans jamais dépendre de modèles neuronaux externes.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
import re
import unicodedata
from typing import Any

import yaml

from myarchitec.common.errors import AuditError, ErrorCode
from myarchitec.common.redaction import contains_unredacted_secret

DOMAIN_SYNONYMS_FILENAME = "domain_synonyms.yml"

# Noms exacts de classes/symboles d'infrastructure non-métier
_EXACT_BOILERPLATE_NAMES = frozenset(
    {
        "program",
        "startup",
        "globalusings",
        "application",
        "assemblyinfo",
        "appdbcontext",
        "baseentity",
        "entitybase",
        "auditableentity",
        "constants",
        "keys",
        "contextkeys",
        "resultcontextkeys",
        "servicekeys",
        "dbconfigkeys",
        "routingkeys",
        "extensions",
    }
)

# Suffixes de classes purement techniques / infrastructure (vérifiés sur le nom exact en fin de chaîne)
_BOILERPLATE_SUFFIXES: tuple[str, ...] = (
    "AutoConfiguration",
    "Configuration",
    "Config",
    "ServiceCollectionExtensions",
    "EndpointRouteBuilderExtensions",
    "Extensions",
    "Options",
    "Settings",
    "Properties",
    "Profile",
    "Mapper",
    "Mapping",
    "Converter",
    "Filter",
    "Middleware",
    "Interceptor",
    "ExceptionHandler",
    "ControllerAdvice",
    "Advice",
    "HealthCheck",
    "HealthChecks",
    "MetricsRegistry",
    "MetricsService",
    "Seeder",
    "Migration",
    "ModelSnapshot",
    "Startup",
    "Factory",
    "Builder",
    "Helper",
    "Helpers",
    "Utils",
    "Util",
    "Constants",
    "Bootstrap",
    "Registry",
    "Installer",
    "Registrar",
    "DbContext",
    "Serializer",
    "Deserializer",
)

# Annotations / attributs signalant du boilerplate framework
_BOILERPLATE_ANNOTATION_RE = re.compile(
    r"(?:@Configuration\b|@Enable[A-Z]\w*|@ControllerAdvice\b|@RestControllerAdvice\b|"
    r"@SpringBootApplication\b|@Mapper\b|@AutoConfiguration\b|"
    r"ExcludeFromCodeCoverage\b|GeneratedCode\b|CompilerGenerated\b)",
    re.I,
)

# Classes mères / interfaces d'infrastructure
_BOILERPLATE_BASES = frozenset(
    {
        "ientitytypeconfiguration",
        "dbcontext",
        "webmvcconfigurer",
        "onceperrequestfilter",
        "handlerinterceptor",
        "abstractroutingdatasource",
        "migration",
        "modelsnapshot",
        "abstractvalidator",
        "profile",
        "jsonconverter",
    }
)

_GENERATED_PATH_RE = re.compile(
    r"(?:^|/)(?:migrations|properties|obj|bin|generated)/|\.designer\.cs$|modelsnapshot\.cs$",
    re.I,
)

# Suffixes techniques retirés lors de la normalisation de radical métier
_TECH_TOKENS = frozenset(
    {
        "entity",
        "dto",
        "model",
        "record",
        "vo",
        "pojo",
        "bean",
        "impl",
        "base",
        "abstract",
        "request",
        "response",
        "req",
        "resp",
        "payload",
        "message",
        "msg",
        "event",
        "evt",
        "command",
        "cmd",
        "query",
        "view",
        "vm",
        "projection",
        "dao",
        "repository",
        "repo",
        "service",
        "controller",
        "handler",
        "consumer",
        "producer",
        "publisher",
        "listener",
        "mapper",
        "configuration",
        "config",
        "options",
        "settings",
        "data",
        "info",
        "detail",
        "details",
        "item",
        "entry",
        "result",
        "resultat",
        "unitaire",
        "acquisition",
    }
)

# Mots invariables finissant par 's' à ne jamais singulariser
_SINGULAR_INVARIANT = frozenset(
    {
        "parcours",
        "status",
        "chassis",
        "process",
        "bus",
        "class",
        "address",
        "access",
        "metrics",
        "settings",
        "options",
        "params",
        "series",
        "avis",
        "pays",
        "news",
        "cors",
        "tls",
        "dns",
        "aws",
        "gcs",
        "redis",
        "postgres",
        "alias",
    }
)

_SPLIT_RE = re.compile(
    r"[A-Z]+(?=[A-Z][a-z]|\d|$)|[A-Z]?[a-z]+|\d+"
)


def _strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def boilerplate_reason(
    name: str,
    *,
    annotations: Iterable[str] = (),
    bases: Iterable[str] = (),
    path: str = "",
) -> str | None:
    """Retourne la raison si le symbole est du boilerplate framework/infrastructure, sinon ``None``."""
    clean = str(name or "").strip()
    if not clean:
        return "empty"
    low = clean.lower()
    if low in _EXACT_BOILERPLATE_NAMES:
        return f"exact:{clean}"

    norm_path = str(path or "").replace("\\", "/")
    if norm_path and _GENERATED_PATH_RE.search(norm_path):
        return "generated_or_migration_path"

    for ann in annotations:
        if ann and _BOILERPLATE_ANNOTATION_RE.search(str(ann)):
            return f"annotation:{str(ann).strip()[:40]}"

    for base in bases:
        simple = re.sub(r"<.*>", "", str(base or "")).rpartition(".")[2].strip().lower()
        if simple in _BOILERPLATE_BASES:
            return f"base:{simple}"

    for suffix in _BOILERPLATE_SUFFIXES:
        if len(clean) > len(suffix) and clean.endswith(suffix):
            return f"suffix:{suffix}"

    return None


def is_framework_boilerplate(
    name: str,
    *,
    annotations: Iterable[str] = (),
    bases: Iterable[str] = (),
    path: str = "",
) -> bool:
    """Vrai si le symbole relève de la plomberie framework plutôt que d'un concept métier."""
    return boilerplate_reason(name, annotations=annotations, bases=bases, path=path) is not None


def filter_domain_symbols(
    items: Sequence[dict[str, Any]],
    *,
    name_key: str = "symbol",
    path_key: str = "path",
    include_infra: bool = False,
) -> tuple[list[dict[str, Any]], int]:
    """Filtre les entrées boilerplate d'une liste de symboles et retourne ``(conservés, nb_filtrés)``."""
    if include_infra:
        return list(items), 0
    kept: list[dict[str, Any]] = []
    filtered = 0
    for item in items:
        if is_framework_boilerplate(
            str(item.get(name_key) or ""),
            path=str(item.get(path_key) or ""),
        ):
            filtered += 1
        else:
            kept.append(item)
    return kept, filtered


def _singularize(token: str) -> str:
    if len(token) < 4 or token in _SINGULAR_INVARIANT:
        return token
    if token.endswith("ies") and len(token) >= 5:
        return token[:-3] + "y"
    if token.endswith("s") and not token.endswith(("ss", "us", "is")):
        return token[:-1]
    return token


def load_domain_synonyms(path: str | Path | None) -> dict[str, str]:
    """Charge un fichier YAML optionnel de synonymes métier (``{canonique: [alias...]}`` ou ``{alias: canonique}``)."""
    if path is None:
        return {}
    p = Path(path).expanduser()
    if not p.is_file():
        return {}
    raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return {}
    mapping: dict[str, str] = {}
    for k, v in raw.items():
        key = _strip_accents(str(k).strip().lower())
        if not key:
            continue
        if isinstance(v, list):
            for alias in v:
                al = _strip_accents(str(alias).strip().lower())
                if al:
                    mapping[al] = key
        elif isinstance(v, str) and v.strip():
            mapping[key] = _strip_accents(v.strip().lower())
    return mapping


def save_domain_synonym(
    path: str | Path,
    canonical: str,
    aliases: Sequence[str],
) -> dict[str, list[str]]:
    """Enregistre ou enrichit une règle de synonyme métier dans ``domain_synonyms.yml`` (écriture atomique)."""
    target = Path(path).expanduser()
    canon_norm = _strip_accents(str(canonical or "").strip().lower())
    if not canon_norm:
        raise AuditError(ErrorCode.INVALID_INPUT, "Le radical canonique ne peut pas être vide.")

    grouped: dict[str, set[str]] = {}
    if target.is_file():
        raw = yaml.safe_load(target.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for k, v in raw.items():
                kn = _strip_accents(str(k).strip().lower())
                if not kn:
                    continue
                if isinstance(v, list):
                    grouped.setdefault(kn, set()).update(
                        _strip_accents(str(al).strip().lower())
                        for al in v
                        if str(al or "").strip()
                    )
                elif isinstance(v, str) and v.strip():
                    vn = _strip_accents(v.strip().lower())
                    grouped.setdefault(vn, set()).add(kn)

    entry = grouped.setdefault(canon_norm, set())
    for alias in aliases:
        al = _strip_accents(str(alias or "").strip().lower())
        if al and al != canon_norm:
            entry.add(al)

    ordered: dict[str, list[str]] = {
        k: sorted(v) for k, v in sorted(grouped.items()) if v
    }
    serialized = yaml.safe_dump(ordered, allow_unicode=True, sort_keys=True)
    if leaked := contains_unredacted_secret(serialized):
        raise AuditError(
            ErrorCode.SECRET_EXPOSURE_BLOCKED,
            f"Secret détecté lors de la sauvegarde de {target.name} : {', '.join(leaked)}.",
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(serialized, encoding="utf-8")
    tmp.replace(target)
    return ordered


def concept_tokens(
    name: str,
    *,
    synonyms: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Découpe un identifiant polyglotte en tokens métier normalisés (sans suffixes techniques)."""
    raw = _strip_accents(str(name or "").strip())
    if not raw:
        return ()
    # Ne garder que le nom simple si qualifié (com.acme.OrderDto -> OrderDto)
    simple = raw.rpartition(".")[2] if "." in raw else raw
    parts = [p.lower() for p in _SPLIT_RE.findall(simple) if p]
    if not parts:
        return ()

    syn_map = {
        _strip_accents(k.lower()): _strip_accents(v.lower())
        for k, v in (synonyms or {}).items()
        if k and v
    }

    normalized = [_singularize(p) for p in parts]
    # Retirer les suffixes/préfixes purement techniques tant qu'au moins 1 token métier subsiste
    trimmed = list(normalized)
    while len(trimmed) > 1 and trimmed[-1] in _TECH_TOKENS:
        trimmed.pop()
    while len(trimmed) > 1 and trimmed[0] in ("i", "abstract", "base", "default"):
        trimmed.pop(0)

    # Si un synonyme s'applique au radical complet ou à un token
    mapped: list[str] = []
    full = " ".join(trimmed)
    if full in syn_map:
        mapped = [t for t in syn_map[full].split() if t]
    else:
        for tok in trimmed:
            mapped.append(syn_map.get(tok, tok))

    # Dédoublonnage préservant l'ordre
    return tuple(dict.fromkeys(mapped))


def normalize_concept_stem(
    name: str,
    *,
    synonyms: Mapping[str, str] | None = None,
) -> str:
    """Retourne le radical canonique normalisé d'un identifiant Java/C#/Python/TS (ex. ``OrderEntity`` -> ``order``)."""
    return " ".join(concept_tokens(name, synonyms=synonyms))


__all__ = [
    "DOMAIN_SYNONYMS_FILENAME",
    "boilerplate_reason",
    "concept_tokens",
    "filter_domain_symbols",
    "is_framework_boilerplate",
    "load_domain_synonyms",
    "normalize_concept_stem",
    "save_domain_synonym",
]
