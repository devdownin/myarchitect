"""ENF candidates tirées des recommandations de supervision du DAA.

Le DAA dit quoi surveiller ; Argos Supervisor ne mesure que ce qu'``argos-supervision.yaml`` déclare. Ce module fait le pont, sans
franchir la validation humaine :

- une candidate n'a **ni seuil, ni fenêtre, ni criticité** : le code ne les donne pas, l'équipe les fixe ;
- elle reprend le vocabulaire fermé qu'Argos Supervisor sait lire dans Prometheus (``VOCABULARY``), et rien d'autre ;
- ce qu'Argos Supervisor ne saurait pas lire est rendu à part, avec la raison, plutôt que promis ;
- ce qu'il faut d'abord créer ou collecter est écrit sur la candidate.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from myarchitec.common.workspace import prepare_output_dir
from myarchitec.repo_mcp.catalog_info import IdentityResolver
from myarchitec.repo_mcp.nfr_specs import extract_nfr_specs
from myarchitec.repo_mcp.spec_surfaces import scan_roots

from .generator import build_daa_knowledge
from .supervision import apps_of

_MICROMETER = ("spring", "quarkus", "micronaut")
# OpenTelemetry nomme les métriques HTTP de la même façon dans tous les langages ; celles du moteur, non.
_HTTP_STACKS = (*_MICROMETER, "java", "dotnet")
DRAFT_SUFFIX = ".nfr-candidates.yaml"


@dataclass(frozen=True)
class Metric:
    """Une métrique qu'Argos Supervisor sait mesurer. ``units`` et ``aggregations`` : tout ce qu'il accepte, la proposition en tête."""

    indicator: str
    type: str
    comparator: str
    units: tuple[str, ...]
    aggregations: tuple[str, ...]
    question: str
    family: str = ""
    stacks: tuple[str, ...] = ()
    data_source: str = "prometheus"
    needs_traffic: bool = False


_RATIO = ("ratio", "%")
_DURATION = ("s", "ms")
_QUANTILES = ("p95", "p50", "p90", "p99", "avg")
# Tenu en double avec ``RequirementQuery`` d'Argos Supervisor ; ``tests/fixtures/prometheus-vocabulary.json`` est le même
# fichier dans les deux dépôts, et chaque côté se teste contre lui.
VOCABULARY: dict[str, Metric] = {
    "availability": Metric("availability", "infrastructure", "gte", _RATIO, ("avg", "min"), "Quelle part du temps le composant doit-il répondre à la collecte ?"),
    "http_error_rate": Metric("http_errors", "application", "lte", _RATIO, ("ratio",), "Quelle part de réponses 5xx est acceptable ?",
                              r"http\.server\.(?:requests|request\.duration|\*)", _HTTP_STACKS, needs_traffic=True),
    "http_latency": Metric("http_latency", "application", "lte", _DURATION, _QUANTILES, "En combien de temps 95 % des requêtes doivent-elles aboutir ?",
                           r"http\.server\.(?:requests|request\.duration|\*)", _HTTP_STACKS, needs_traffic=True),
    "db_pool_pending": Metric("db_pool", "infrastructure", "lte", ("count",), ("max", "avg"), "Combien de demandes peuvent attendre une connexion à la base ?",
                              r"hikaricp\.", ("spring",)),
    "scheduled_task_error_rate": Metric("jobs", "application", "lte", _RATIO, ("ratio",), "Quelle part des passages planifiés peut échouer ?",
                                        r"tasks\.scheduled\.execution", ("spring",), needs_traffic=True),
    "outbound_error_rate": Metric("outbound", "resilience", "lte", _RATIO, ("ratio",), "Quelle part des appels sortants peut échouer ?",
                                  r"http\.client\.(?:requests|request\.duration)", _HTTP_STACKS, needs_traffic=True),
    "outbound_latency": Metric("outbound", "resilience", "lte", _DURATION, _QUANTILES, "En combien de temps 95 % des appels sortants doivent-ils aboutir ?",
                               r"http\.client\.(?:requests|request\.duration)", _HTTP_STACKS, needs_traffic=True),
    "heap_usage": Metric("runtime", "infrastructure", "lte", _RATIO, ("max", "avg"), "Quelle part de la mémoire du tas peut être occupée ?",
                         r"jvm\.(?:memory|\*)", _MICROMETER),
    "cpu_usage": Metric("runtime", "infrastructure", "lte", _RATIO, ("avg", "max"), "Quelle part du processeur le composant peut-il occuper dans la durée ?",
                        r"process\.(?:cpu|\*)", _MICROMETER),
    "log_error_count": Metric("log_errors", "application", "lte", ("count",), ("sum",), "Combien d'erreurs dans les journaux sont tolérées sur la fenêtre ?",
                              r"(?:logback|log4j2)\.events", ("spring", "micronaut")),
    "consumer_time_lag": Metric("consumer_lag", "kafka", "lte", ("ms",), ("max", "avg"), "Quel retard de consommation est acceptable ?", data_source="kafka_explorer"),
}
_UNREADABLE = "Argos Supervisor ne lit cette mesure que sous les noms de Micrometer ou, pour HTTP, d'OpenTelemetry ; rien n'a été lu sous ces noms dans cette application."
_NOTE = ("Des candidates, pas des ENF : aucune n'a de seuil, de fenêtre ni de criticité, et aucune n'entre seule dans le manifeste. Une personne "
         "responsable du composant garde celles qui comptent, les chiffre, et les recopie dans argos-supervision.yaml.")


def _families(k: dict[str, Any], app: str) -> list[str]:
    return [f.strip() for p in k["metrics"]["packages"] if app in p["apps"] and not p["disabled"] for f in p["metrics"].split(",")]


def _state(name: str, metric: Metric, app: dict[str, Any], families: Sequence[str]) -> str:
    """``collected``, ``not_collected`` (mesurée, export non lu), ``to_create`` ou ``unreadable``."""
    exposed = app["exposure"]["status"] == "oui"
    if name == "availability":
        return "collected" if exposed else "not_collected"
    if any(re.match(metric.family, f) for f in families):
        return "collected" if exposed else "not_collected"
    if name == "db_pool_pending" and any(f.startswith("jvm.") for f in families):
        return "unreadable"  # Micrometer tourne et ne voit aucun pool : la base citée n'est pas lue par un pool Hikari
    return "to_create" if app["stack"] in metric.stacks else "unreadable"


def _prerequisites(name: str, metric: Metric, states: dict[str, str], apps: Sequence[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    if metric.data_source == "kafka_explorer":
        return ["Déclarer le topic et le groupe dans `kafka.consumes` : Argos Supervisor les lit là pour créer la métrique dans Argos Explorer."]
    if missing := [n for n, s in states.items() if s == "to_create"]:
        out.append(f"Produire la métrique : rien ne la mesure encore dans {', '.join(missing)}.")
    if idle := [n for n, s in states.items() if s == "not_collected"]:
        out.append(f"Faire collecter par Prometheus : aucun export certain n'a été lu pour {', '.join(idle)}.")
    if name in ("http_latency", "outbound_latency") and any(a["stack"] in _MICROMETER for a in apps):
        side = "server" if name == "http_latency" else "client"
        out.append(f"Activer les histogrammes (`management.metrics.distribution.percentiles-histogram.http.{side}.requests=true` avec Spring Boot) : "
                   "sans eux, un centile n'est pas mesurable ; l'agrégation `avg` s'en passe.")
    return out


def _owners(source_path: str | Path, ref: str | None, extra_excludes: Sequence[str], apps: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """L'identité déclarée de chaque application : Argos Supervisor mesure un composant, pas un module."""
    out: dict[str, dict[str, Any]] = {}
    with scan_roots(source_path, ref=ref, extra_excludes=extra_excludes) as (_topology, roots):
        resolvers = [(prefix, root, IdentityResolver(root)) for root, prefix, _label in roots]
        for a in apps:
            for prefix, root, resolver in resolvers:
                if prefix and a["path"] != prefix and not a["path"].startswith(prefix + "/"):
                    continue
                inside = a["path"].removeprefix(prefix).strip("/") if prefix else a["path"]
                out[a["name"]] = resolver.identity_of(root / inside)
                break
    return out


def propose_supervision_candidates(source_path: str | Path, ref: str | None = None, extra_excludes: Sequence[str] = ()) -> dict[str, Any]:
    """Les recommandations du DAA qu'Argos Supervisor saurait mesurer, une fois validées et chiffrées par l'équipe."""
    k = build_daa_knowledge(source_path, ref=ref, extra_excludes=extra_excludes)
    apps = k["metrics"]["applications"]
    by_name = {a["name"]: a for a in apps}
    concerned = {i["key"]: i["apps"] for i in k["supervision_advice"]["indicators"]}
    listening = [m for m in k["interfaces"]["messages"] if "kafka" in m["kind"]]
    kafka = {a["name"] for m in listening for a in apps_of(m["evidence"], apps)}
    concerned["consumer_lag"] = [n for n in concerned.get("consumer_lag", []) if n in kafka]

    identities = _owners(source_path, ref, extra_excludes, apps)
    declared: dict[str, set[str]] = {}
    for c in extract_nfr_specs(source_path, ref=ref, extra_excludes=extra_excludes)["components"]:
        if (cid := (c["identity"] or {}).get("component_id")):
            declared.setdefault(cid, set()).update(n["metric"] for n in c["nfrs"])

    groups: dict[str, dict[str, Any]] = {}
    for a in apps:
        cid = identities.get(a["name"], {}).get("component_id")
        g = groups.setdefault(cid or f"\0{a['name']}", {"component_id": cid, "name": cid or a["name"], "applications": [],
                                                       "identity": identities.get(a["name"], {}).get("status", "absent"),
                                                       "already_declared": [], "candidates": [], "left_out": []})
        g["applications"].append(a["name"])

    for g in groups.values():
        for name, metric in VOCABULARY.items():
            members = [by_name[n] for n in concerned.get(metric.indicator, []) if n in g["applications"]]
            if not members:
                continue
            if name in declared.get(g["component_id"] or "", ()):
                g["already_declared"].append(name)
                continue
            states = {a["name"]: "collected" if metric.data_source == "kafka_explorer" else _state(name, metric, a, _families(k, a["name"])) for a in members}
            if blind := [n for n, s in states.items() if s == "unreadable"]:
                g["left_out"].append({"metric": name, "applications": blind, "reason": _UNREADABLE})
            kept = [a for a in members if states[a["name"]] != "unreadable"]
            if not kept:
                continue
            known = {a["name"]: states[a["name"]] for a in kept}
            g["candidates"].append({
                "id": f"NFR-{name.upper().replace('_', '-')}", "type": metric.type, "metric": name, "unit": metric.units[0],
                "aggregation": metric.aggregations[0], "data_source": metric.data_source, "comparator": metric.comparator, "threshold": None,
                "question": metric.question, "applications": list(known), "ready": set(known.values()) == {"collected"},
                "before": _prerequisites(name, metric, known, kept),
                "to_validate": ["seuil", "fenêtre", "criticité", *(["couverture minimale"] if metric.needs_traffic else [])],
            })
    components = sorted(groups.values(), key=lambda g: g["name"])
    return {
        "origin": "recommendation", "project_name": k["project_name"], "source": k["source"],
        "count": sum(len(g["candidates"]) for g in components), "components": components,
        "business_metrics_not_covered": len(k["supervision_advice"]["business"]), "note": _NOTE,
    }


def render_draft(component: dict[str, Any]) -> str:
    """Le brouillon d'un composant, entièrement en commentaire : posé tel quel dans un dépôt, il ne déclare rien."""
    lines = [f"ENF candidates de {component['name']}, tirées des recommandations du DAA. À trier et à chiffrer par l'équipe.",
             "Décommenter dans argos-supervision.yaml celles qui comptent. Les champs vides sont à remplir : l'export refuse une ENF incomplète."]
    if not component["component_id"]:
        lines.append("Aucun component_id déclaré : un catalog-info.yaml est nécessaire avant l'export du manifeste.")
    if component["already_declared"]:
        lines.append(f"Déjà déclarées, non reprises : {', '.join(component['already_declared'])}.")
    out = [*(f"# {x}" for x in lines), "#", "# nfrs:"]
    for c in component["candidates"]:
        out += [f"#   # {c['question']}", *(f"#   # D'abord : {b}" for b in c["before"]),
                f"#   - id: {c['id']}", f"#     type: {c['type']}", f"#     metric: {c['metric']}", f"#     unit: {c['unit'] if c['unit'] != '%' else chr(34) + '%' + chr(34)}",
                f"#     aggregation: {c['aggregation']}", "#     window:            # à fixer, ex. 5m, 1h, 7d",
                f"#     threshold: {{comparator: {c['comparator']}, value: }}   # à fixer par l'équipe",
                "#     criticality:       # critical, high, medium ou low", f"#     data_source: {c['data_source']}"]
        if "couverture minimale" in c["to_validate"]:
            out.append("#     # min_coverage: {min_messages: }   # facultatif : en dessous, la mesure ne conclut pas")
        out.append("#")
    if component["left_out"]:
        said = "; ".join(f"{x['metric']} ({', '.join(x['applications'])})" for x in component["left_out"])
        out.append(f"# Non proposées : {said}. {_UNREADABLE}")
    return "\n".join(out).rstrip("#\n") + "\n"


def write_drafts(result: dict[str, Any], output_dir: str | Path) -> list[str]:
    """Un brouillon par composant qui a des candidates."""
    out = prepare_output_dir(Path(output_dir), create_evidence=False, create_work=False)
    files: list[str] = []
    for component in result["components"]:
        if component["candidates"]:
            path = out / f"{re.sub(r'[^A-Za-z0-9._-]+', '-', component['name']).strip('-.') or 'application'}{DRAFT_SUFFIX}"
            path.write_text(render_draft(component), encoding="utf-8")
            files.append(str(path))
    return files


__all__ = ["VOCABULARY", "propose_supervision_candidates", "render_draft", "write_drafts"]
