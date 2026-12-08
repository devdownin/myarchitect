"""Indices d'audit tirés du graphe des flux Kafka (``kafka_flow_graph``), sans autre lecture.

Trois motifs se voient dans le graphe seul ; chacun devient un indice au format de
``pre_evaluation`` (règle, exigences, sites), donc un constat candidat ``origin="deterministic"``,
``human_review=pending`` — une proposition à confirmer, jamais un verdict :

- ``KAFKA-001`` plusieurs services pointent la même base (même schéma, hôte, port et base dans leurs
  URLs de connexion) : frontières de services poreuses (STD-002). Un défaut ``${VAR:…}`` partagé reste
  une déduction : la production peut le remplacer ;
- ``KAFKA-002`` une file de rejets (DLQ/DLT) produite ou configurée que le code lu ne consomme pas
  (STD-014). Le consommateur peut être externe : l'indice le dit ;
- ``KAFKA-003`` un service consomme un topic qu'il produit lui-même (STD-013) : boucle à justifier
  (reprise, ordre, idempotence).
"""

from __future__ import annotations

from collections import defaultdict
import re
from typing import Any

DLQ_RE = re.compile(r"(?:^|[._-])(?:dlq|dlt|dead[._-]?letters?|deadletters?)(?:$|[._-])", re.I)

# Un fait lu dans la structure (même URL, même topic des deux côtés) : confiance `medium`.
STRUCTURAL_KAFKA_RULES = {"KAFKA-001", "KAFKA-003"}


def _site(site: str, excerpt: str) -> dict[str, Any]:
    path, _, line = site.rpartition(":")
    return {"path": path, "line": int(line) if line.isdigit() else 1, "excerpt": excerpt}


def kafka_flow_signals(flow: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Les indices du graphe, au format ``rule_id``/``requirements``/``matches`` de la pré-évaluation."""
    if not flow:
        return []
    signals: list[dict[str, Any]] = []

    by_target: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    for service in flow.get("services", []):
        for target in service.get("database", {}).get("targets", []):
            by_target[target["target"]].append((service["name"], target))
    for target, users in sorted(by_target.items()):
        names = sorted({name for name, _ in users})
        if len(names) < 2:
            continue
        default_only = any(t.get("default_only") for _, t in users)
        signals.append({
            "rule_id": "KAFKA-001",
            "title": f"Base partagée entre services : {target}",
            "requirements": ["STD-002"],
            "occurrences": len(names),
            "structural": not default_only,
            "observation": (
                f"Les services {', '.join(names)} pointent la même base ({target}). "
                + ("Au moins une URL n'est qu'un défaut `${VAR:…}` que l'environnement peut remplacer. "
                   if default_only else "")
                + "Indice déterministe à confirmer : une base partagée couple les schémas et les déploiements."
            ),
            "matches": [_site(f"{t['path']}:{t['line']}", t["target"]) for _, t in users],
        })

    edges = flow.get("edges", [])
    for topic in flow.get("topics", []):
        name = topic["name"]
        if not DLQ_RE.search(name) or topic.get("consumers"):
            continue
        writers = sorted(set(topic.get("producers", [])) | set(topic.get("configured_by", [])))
        sites = [s for e in edges if e["topic"] == name for s in e.get("sites", [])]
        unresolved_reads = sum(1 for u in flow.get("unresolved", []) if u.get("role") == "consumes")
        signals.append({
            "rule_id": "KAFKA-002",
            "title": f"File de rejets non consommée dans le code lu : {name}",
            "requirements": ["STD-014"],
            "occurrences": 1,
            "structural": False,
            "observation": (
                f"{name} est {'produite' if topic.get('producers') else 'configurée'} par "
                f"{', '.join(writers)} et aucune lecture n'est lue dans le dépôt. "
                + (f"{unresolved_reads} lecture(s) sans nom de topic pourraient la viser. " if unresolved_reads else "")
                + "Un consommateur externe (outil d'exploitation, autre dépôt) peut exister : à confirmer."
            ),
            "matches": [_site(s, name) for s in sites],
        })

    produced = {(e["service"], e["topic"]): e for e in edges if e["kind"] == "produces"}
    for e in edges:
        if e["kind"] != "consumes" or (e["service"], e["topic"]) not in produced:
            continue
        writer = produced[(e["service"], e["topic"])]
        signals.append({
            "rule_id": "KAFKA-003",
            "title": f"Service qui consomme son propre topic : {e['service']} ↔ {e['topic']}",
            "requirements": ["STD-013"],
            "occurrences": 1,
            "structural": True,
            "observation": (
                f"{e['service']} produit et consomme {e['topic']}. Une boucle peut être voulue (reprise, "
                "traitement différé) ; elle doit être justifiée et ses lectures idempotentes."
            ),
            "matches": [_site(s, e["topic"]) for s in writer.get("sites", []) + e.get("sites", [])],
        })
    return signals
