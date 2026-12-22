"""ENF candidates : les seuils chiffrés de la configuration, proposés pour le bloc ``nfrs``.

Un dépôt énonce rarement ses ENF (ni SLA ni SLO dans les README des dépôts métier audités pour
ARGOS A0.2) ; il porte en revanche des seuils : classes de délai, tolérances, rétentions, bornes de
volumétrie, limites Kafka. Ce module les relève et les met en forme d'ENF **candidates** : type,
métrique, unité et seuil proposés, ``source`` fichier:ligne, mais ni ``data_source`` ni criticité ni
fenêtre. Une candidate n'est pas une ENF : un responsable du composant la valide, la chiffre ou la
rejette avant qu'elle n'entre dans le manifeste.

Les réglages de mécanisme (buffers WCF, pools, threads, rétention des journaux) ne sont pas proposés :
ils disent comment le composant marche, pas ce qu'on attend de lui.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from functools import lru_cache
import json
from pathlib import Path
import re
from typing import Any

from .spec_surfaces import scan_roots
from myarchitec.common.exclusions import iter_audit_files

CONFIG_SUFFIXES = (".properties", ".yml", ".yaml", ".json", ".config")
MAX_CONFIG_BYTES = 400_000
TEST_PATH_RE = re.compile(r"(^|/)(src/test|tests?|unittests?|[\w.-]*tests?)(/|$)", re.I)
# Valeur posée au déploiement : #{Var} (Octopus), ${VAR} ou ${VAR:défaut} (Spring, Compose).
PLACEHOLDER_RE = re.compile(r"^(?:#\{[\w.:-]+\}|\$\{[\w.-]+(?::([^}]*))?\})$")
ADD_ELEMENT_RE = re.compile(r"<add\b[^>]*>", re.I)
ATTR_RE = re.compile(r'\b(key|value)\s*=\s*"([^"]*)"', re.I)
# Configuration d'outillage (CI, éditeur), pas du composant.
TOOLING_PATH_RE = re.compile(r"(^|/)(\.github|\.gitlab|\.vscode|\.idea|\.devcontainer)(/|$)")
NUMBER_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
TIMESPAN_RE = re.compile(r"^(?:(\d+)\.)?(\d{1,2}):(\d{2}):(\d{2})$")

# (règle, type, métrique, comparateur, agrégation, motif sur la clé normalisée, pourquoi)
# L'ordre compte : la première règle qui reconnaît la clé l'emporte.
RULES: tuple[tuple[str, str, str, str, str, re.Pattern[str], str], ...] = (
    ("kafka_poll_interval", "kafka", "record_processing_time", "<", "max",
     re.compile(r"max\.?poll\.?interval"),
     "au-delà, le consommateur quitte le groupe et provoque un rééquilibrage"),
    ("kafka_session_timeout", "kafka", "consumer_heartbeat_gap", "<", "max",
     re.compile(r"session\.?timeout"),
     "au-delà, le broker considère le consommateur mort"),
    ("circuit_breaker", "resilience", "error_rate", "<", "max",
     re.compile(r"failure\.?rate|slow\.?call\.?rate"),
     "taux d'échec qui ouvre le disjoncteur : la cible est d'en rester en dessous"),
    ("tolerance", "business", "time_skew", "<=", "max",
     re.compile(r"toleran"),
     "écart toléré avant rejet : le dépasser est une anomalie métier"),
    ("retention", "architecture", "retention", "<=", "max",
     re.compile(r"retention|conservation"),
     "durée de conservation : une donnée plus vieille ne devrait plus exister"),
    ("delay_class", "application", "latency", "<=", "p95",
     re.compile(r"(delai|delay|latenc|duree|temps|response).*(max|seuil|limit)|(max|seuil|limit).*(delai|delay|latenc|duree|temps)"),
     "borne de délai lue par le code : candidate à une latence cible"),
    ("volume", "business", "volume", "<=", "max",
     re.compile(r"volum|nbmax|nombremax|max(nb|nombre|count|items|records)"),
     "borne de volumétrie métier"),
    ("threshold", "business", "threshold", "<=", "max",
     re.compile(r"seuil|threshold"),
     "seuil nommé comme tel"),
    ("max_retries", "resilience", "retries", "<=", "max",
     re.compile(r"(tentative|retr|attempt).*max|max.*(tentative|retr|attempt)"),
     "nombre de reprises au-delà duquel l'échec est définitif"),
)
# Réglages de mécanisme, jamais proposés même si un motif ci-dessus les reconnaît.
MECHANISM_RE = re.compile(
    r"maxreceivedmessagesize|maxbuffer|maxarraylength|maxbytesperread|maxdepth|maxnametable|maxstringcontent"
    r"|maxconcurrent|misfire|pool|thread|max-?history|max-?file|logging|sonar|line-?length"
)

UNIT_HINTS = (
    (re.compile(r"rate-?threshold|percent|pourcent"), "%"),
    (re.compile(r"(^|[^a-z])(ms|millis|milliseconde?s?|enmilliseconde)([^a-z]|$)|ms$"), "ms"),
    (re.compile(r"seconds?$|secondes?$|(^|[^a-z])sec$|(^|[^a-z])s$"), "s"),
    (re.compile(r"minutes?$|(^|[^a-z])min$"), "min"),
    (re.compile(r"heures?|hours?|enheure"), "h"),
    (re.compile(r"jours?$|days?$"), "d"),
)


def _norm(key: str) -> str:
    return re.sub(r"[\s_-]+", "", key.strip().lower())


def _unit(key: str, value: str) -> str | None:
    if TIMESPAN_RE.match(value):
        return "s"
    low = key.strip().lower()
    for rx, unit in UNIT_HINTS:
        if rx.search(low):
            return unit
    return None


def _number(value: str) -> int | float | None:
    m = TIMESPAN_RE.match(value)
    if m:
        days, h, mi, s = (int(g) if g else 0 for g in m.groups())
        return days * 86400 + h * 3600 + mi * 60 + s
    if NUMBER_RE.match(value):
        return float(value) if "." in value else int(value)
    return None


def _flatten(obj: Any, prefix: str = "") -> Iterator[tuple[str, Any]]:
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _flatten(v, f"{prefix}.{k}" if prefix else str(k))
    elif not isinstance(obj, list):
        yield prefix, obj


def _json_line(text: str, leaf: str, value: Any) -> int:
    needle = re.compile(rf'"{re.escape(leaf)}"\s*:\s*"?{re.escape(str(value))}')
    m = needle.search(text)
    return text[: m.start()].count("\n") + 1 if m else 1


def config_entries(path: Path, wanted: Callable[[str], bool] | None = None) -> Iterator[tuple[str, str, int]]:
    """``(clé, valeur, ligne)`` d'un fichier de configuration ; une erreur de lecture n'en donne aucune.

    ``wanted`` écarte une clé JSON avant d'en chercher la ligne : c'est l'étape coûteuse.
    """
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    suffix = path.suffix.lower()
    if suffix == ".json":
        try:
            data = json.loads(text)
        except ValueError:
            return
        for key, value in _flatten(data):
            if isinstance(value, (bool, type(None))) or (wanted is not None and not wanted(key)):
                continue
            yield key, str(value), _json_line(text, key.rsplit(".", 1)[-1], value)
    elif suffix == ".properties":
        for no, line in enumerate(text.splitlines(), 1):
            if line.lstrip().startswith(("#", "!")):
                continue
            m = re.match(r"\s*([\w.\-\[\]]+)\s*[=:]\s*(.*?)\s*$", line)
            if m:
                yield m.group(1), m.group(2), no
    elif suffix in (".yml", ".yaml"):
        stack: list[tuple[int, str]] = []
        for no, line in enumerate(text.splitlines(), 1):
            if not line.strip() or line.lstrip().startswith(("#", "-")):
                continue
            m = re.match(r"(\s*)([\w.\-]+)\s*:\s*(.*?)\s*$", line)
            if not m:
                continue
            indent = len(m.group(1))
            while stack and stack[-1][0] >= indent:
                stack.pop()
            key = ".".join([k for _, k in stack] + [m.group(2)])
            if m.group(3) and not m.group(3).startswith("#"):
                yield key, m.group(3).strip("'\""), no
            else:
                stack.append((indent, m.group(2)))
    elif suffix == ".config":
        # Les attributs viennent dans n'importe quel ordre (transformations XDT d'Octopus comprises).
        for m in ADD_ELEMENT_RE.finditer(text):
            attrs = {k.lower(): v for k, v in ATTR_RE.findall(m.group(0))}
            if "key" in attrs and "value" in attrs:
                yield attrs["key"], attrs["value"], text[: m.start()].count("\n") + 1


@lru_cache(maxsize=65536)
def _match_rule(key: str) -> tuple[str, str, str, str, str, str] | None:
    k = _norm(key)
    if MECHANISM_RE.search(k):
        return None
    for name, typ, metric, comparator, aggregation, rx, why in RULES:
        if rx.search(k):
            return name, typ, metric, comparator, aggregation, why
    return None


def _service_of(rel: str, apps: list[tuple[str, str]], default: str) -> str:
    best = default
    best_len = -1
    for path, name in apps:
        if path in (".", "") and best_len < 0:
            best, best_len = name, 0
        elif rel == path or rel.startswith(path.rstrip("/") + "/"):
            if len(path) > best_len:
                best, best_len = name, len(path)
    return best


def propose_nfr_candidates(
    source_path: str | Path,
    ref: str | None = None,
    extra_excludes: Sequence[str] = (),
    max_items: int = 200,
) -> dict[str, Any]:
    """Seuils chiffrés de la configuration, mis en forme d'ENF candidates pour le bloc ``nfrs``."""
    found: dict[tuple[str, str, str], dict[str, Any]] = {}
    files_scanned = 0
    with scan_roots(source_path, ref=ref, extra_excludes=extra_excludes) as (topology, roots):
        apps = [(a.get("path") or ".", a.get("name") or "") for a in topology.get("applications", [])]
        for root, prefix, label in roots:
            for path in iter_audit_files(root, extra_excludes=extra_excludes):
                if path.suffix.lower() not in CONFIG_SUFFIXES or path.stat().st_size > MAX_CONFIG_BYTES:
                    continue
                rel = path.relative_to(root.resolve()).as_posix()
                if TEST_PATH_RE.search(rel) or TOOLING_PATH_RE.search(rel) or path.name.lower().startswith(("package", "tsconfig", "angular")):
                    continue
                files_scanned += 1
                shown = f"{prefix}/{rel}" if prefix else rel
                service = prefix or _service_of(rel, apps, label)
                for key, raw, line in config_entries(path, lambda k: _match_rule(k) is not None):
                    rule = _match_rule(key)
                    if not rule:
                        continue
                    name, typ, metric, comparator, aggregation, why = rule
                    value = raw.strip()
                    placeholder = PLACEHOLDER_RE.match(value)
                    default = placeholder.group(1) if placeholder else None
                    number = _number(default.strip()) if default else (None if placeholder else _number(value))
                    if number is None and not placeholder:
                        continue
                    site = f"{shown}:{line}"
                    # Une clé par service : ses valeurs (recette, transformation Octopus, défaut) se cumulent.
                    group = (service, key.strip())
                    cand = found.get(group)
                    if cand is None:
                        cand = found[group] = {
                            "service": service,
                            "key": key.strip(),
                            "raw_value": value,
                            "rule": name,
                            "type": typ,
                            "metric": metric,
                            "unit": _unit(key, default or value),
                            "threshold": None,
                            "aggregation": aggregation,
                            "value_from_deployment": False,
                            "source": site,
                            "also_in": [],
                            "other_values": [],
                            "why": why,
                        }
                    else:
                        cand["also_in"].append(site)
                    if placeholder:
                        cand["value_from_deployment"] = True
                    if number is not None:
                        if cand["threshold"] is None:
                            cand["threshold"] = {"comparator": comparator, "value": number}
                            cand["source"], cand["raw_value"] = site, value
                        elif cand["threshold"]["value"] != number and number not in cand["other_values"]:
                            cand["other_values"].append(number)
    for cand in found.values():
        production = ["seuil réel en production"] if cand["value_from_deployment"] or cand["other_values"] else []
        cand["to_validate"] = [*production, "fenêtre", "criticité", "data_source"]
    candidates = sorted(found.values(), key=lambda c: (c["service"], c["type"], c["key"], str(c["raw_value"])))
    for idx, c in enumerate(candidates, 1):
        c["id"] = f"NFR-CAND-{idx:03d}"
    by_type: dict[str, int] = {}
    for c in candidates:
        by_type[c["type"]] = by_type.get(c["type"], 0) + 1
    return {
        "topology": topology["topology"],
        "files_scanned": files_scanned,
        "count": len(candidates),
        "by_type": dict(sorted(by_type.items())),
        "from_deployment": sum(1 for c in candidates if c["value_from_deployment"]),
        "truncated": len(candidates) > max_items,
        "candidates": candidates[:max_items],
        "note": (
            "Des candidates, pas des ENF : aucune n'a de data_source ni de criticité. Un responsable du "
            "composant les valide, les chiffre ou les rejette ; une valeur venue du déploiement "
            "(#{…}, ${…}) n'a pas de seuil dans le dépôt. L'absence de candidate ne prouve pas "
            "l'absence d'exigence."
        ),
    }
