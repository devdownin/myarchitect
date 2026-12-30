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
  (reprise, ordre, idempotence) ;
- ``KAFKA-004`` des topics qu'un service produit et qu'aucun code lu ne consomme (STD-015) : contrat
  d'événement sans consommateur connu ;
- ``KAFKA-005`` un service qui lit sans aucune file de rejets ni de reprise visible (STD-014) — Spring peut
  en créer une implicite (``DeadLetterPublishingRecoverer``, ``@RetryableTopic``) : l'indice le dit ;
- ``KAFKA-006`` une chaîne de reprise (``…retry…``) sans file de rejets finale dans le service (STD-014) ;
- ``KAFKA-007`` des lectures sans groupe lu dans un service où aucun groupe n'est resté illisible (STD-013) :
  un groupe anonyme perd ses messages au redémarrage et ne se répartit pas.

Une relecture (``replay`` : ``assign`` et ``seek`` sans validation des positions) restaure un état ou consulte un journal :
elle ne compte ni pour KAFKA-003, ni pour KAFKA-005, ni pour KAFKA-007.

Trois autres règles viennent du paramétrage des clients (``client_settings``), un indice par service, pour les seuls
constats de gravité moyenne ou élevée qui ont une ligne à montrer :

- ``KAFKA-010`` un producteur qui peut perdre, doubler ou désordonner des messages, ou ne pas démarrer (STD-013) ;
- ``KAFKA-011`` un consommateur dont la validation des positions, la session ou les erreurs sont mal réglées (STD-014) ;
- ``KAFKA-012`` un client sans chiffrement, sans vérification du broker ou trop permissif (STD-020).

Hors ``KAFKA-001``, ``KAFKA-003`` et ces trois règles, ce sont des absences dans le code lu : un relevé partiel ne les prouve
pas, d'où leur confiance basse et la mention des lectures non résolues.
"""

from __future__ import annotations

from collections import defaultdict
import re
from typing import Any

RETRY_RE = re.compile(r"(?:^|[._-])retry(?:[._-]?\d+(?:ms|s|m)?)?(?:$|[._-])", re.I)
DLQ_RE = re.compile(r"(?:^|[._-])(?:dlq|dlt|dead[._-]?letters?|deadletters?)(?:$|[._-])", re.I)

# Un fait lu dans la structure (même URL, même topic des deux côtés) : confiance `medium`.
STRUCTURAL_KAFKA_RULES = {"KAFKA-001", "KAFKA-003"}

# KC-SECRET n'y est pas : la preuve d'audit cite la ligne, donc le secret. Les scanners de secrets couvrent ce cas.
_SETTINGS_RULES: tuple[tuple[str, str, str, frozenset[str]], ...] = (
    ("KAFKA-010", "Producteur Kafka mal réglé", "STD-013",
     frozenset({"KC-ACKS", "KC-IDEMPOTENCE", "KC-RETRIES", "KC-DELIVERY-TIMEOUT"})),
    ("KAFKA-011", "Consommateur Kafka mal réglé", "STD-014",
     frozenset({"KC-AUTO-COMMIT", "KC-SESSION", "KC-ISOLATION", "KC-INSTANCE-ID", "KC-DESERIALIZER", "KC-FAILURE-STRATEGY",
                "KC-IGNORED-CONFIG", "KC-STREAMS-GUARANTEE", "KC-STREAMS-REPLICATION"})),
    ("KAFKA-012", "Client Kafka peu protégé", "STD-020", frozenset({"KC-SECURITY", "KC-TLS", "KC-TRUSTED-PACKAGES"})),
)


def _settings_signals(flow: dict[str, Any]) -> list[dict[str, Any]]:
    findings = [f for f in (flow.get("client_settings") or {}).get("findings", []) if f["severity"] != "info" and f["sites"]]
    signals: list[dict[str, Any]] = []
    for rule, title, requirement, codes in _SETTINGS_RULES:
        by_service: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for f in findings:
            if f["code"] in codes:
                by_service[f["service"]].append(f)
        for service, rows in sorted(by_service.items()):
            signals.append({
                "rule_id": rule,
                "title": f"{title} : {service}",
                "requirements": [requirement],
                "occurrences": len(rows),
                # Le réglage est lu, mais l'environnement peut le remplacer quand ce n'est qu'un défaut de variable.
                "structural": all(f["basis"] == "écrit" for f in rows),
                "observation": " ".join(f"{f['observation']} {f['risk']}" for f in rows)
                               + " L'environnement peut remplacer ces valeurs : à confirmer.",
                "matches": [_site(s, "") for f in rows for s in f["sites"]],
            })
    return signals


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
        if e["kind"] != "consumes" or e.get("replay") or (e["service"], e["topic"]) not in produced:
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
    signals.extend(_absence_signals(flow))
    signals.extend(_settings_signals(flow))
    return signals


def _unresolved(flow: dict[str, Any], role: str, service: str | None = None) -> int:
    return sum(1 for u in flow.get("unresolved", [])
               if u.get("role") == role and (service is None or u.get("service") == service))


def _absence_signals(flow: dict[str, Any]) -> list[dict[str, Any]]:
    """KAFKA-004 à 007 : ce que le code lu ne montre pas. Un indice par service, jamais un par site."""
    signals: list[dict[str, Any]] = []
    edges = flow.get("edges", [])
    topics = {t["name"]: t for t in flow.get("topics", [])}
    sites_of = defaultdict(list)
    for e in edges:
        sites_of[(e["service"], e["topic"], e["kind"])].extend(e.get("sites", []))
    reads_unresolved = _unresolved(flow, "consumes")
    caveat = (f" {reads_unresolved} lecture(s) sans nom de topic lisible pourraient en viser." if reads_unresolved else "")

    replayed = {(e["service"], e["topic"]) for e in edges if e.get("replay")}

    for service in flow.get("services", []):
        name = service["name"]
        orphans = [t for t in service.get("produces", [])
                   if not topics.get(t, {}).get("consumers") and not DLQ_RE.search(t) and not RETRY_RE.search(t)]
        if orphans:
            signals.append({
                "rule_id": "KAFKA-004",
                "title": f"Topics produits sans consommateur dans le code lu : {name}",
                "requirements": ["STD-015"],
                "occurrences": len(orphans),
                "structural": False,
                "observation": (
                    f"{name} produit {', '.join(orphans)} et aucun code du dépôt ne les lit.{caveat} "
                    "Le consommateur peut vivre dans un autre dépôt : le contrat de ces événements (schéma, "
                    "version, propriétaire) doit alors être écrit quelque part."
                ),
                "matches": [_site(s, t) for t in orphans for s in sites_of[(name, t, "produces")][:2]],
            })

        reads = [t for t in service.get("consumes", []) if (name, t) not in replayed]
        writes = set(service.get("produces", [])) | set(service.get("configures", []))
        dlqs = [t for t in writes if DLQ_RE.search(t)]
        retries = [t for t in writes | set(reads) if RETRY_RE.search(t)]
        if reads and not dlqs and not retries:
            signals.append({
                "rule_id": "KAFKA-005",
                "title": f"Lectures sans file de rejets visible : {name}",
                "requirements": ["STD-014"],
                "occurrences": len(reads),
                "structural": False,
                "observation": (
                    f"{name} lit {', '.join(reads)} et ne produit ni ne configure aucune file de rejets ou de "
                    "reprise dans le code lu. Une file implicite (`DeadLetterPublishingRecoverer`, "
                    "`@RetryableTopic`, suffixe `.DLT`) peut exister : à vérifier dans la configuration du "
                    "gestionnaire d'erreurs, faute de quoi un message illisible bloque ou se perd."
                ),
                "matches": [_site(s, t) for t in reads for s in sites_of[(name, t, "consumes")][:1]],
            })
        elif retries and not dlqs:
            signals.append({
                "rule_id": "KAFKA-006",
                "title": f"Chaîne de reprise sans file de rejets finale : {name}",
                "requirements": ["STD-014"],
                "occurrences": len(retries),
                "structural": False,
                "observation": (
                    f"{name} emploie {', '.join(sorted(retries))} mais aucune file de rejets n'est lue dans le "
                    "service : un message qui échoue à chaque reprise doit finir quelque part, supervisé."
                ),
                "matches": [_site(s, t) for t in sorted(retries) for k in ("produces", "consumes", "configures")
                            for s in sites_of[(name, t, k)][:1]],
            })

        groupless = [e for e in edges if e["service"] == name and e["kind"] == "consumes" and not e.get("groups") and not e.get("replay")]
        if groupless and not _unresolved(flow, "groupe", name):
            signals.append({
                "rule_id": "KAFKA-007",
                "title": f"Lectures sans groupe de consommateurs lu : {name}",
                "requirements": ["STD-013"],
                "occurrences": len(groupless),
                "structural": False,
                "observation": (
                    f"{name} lit {', '.join(e['topic'] for e in groupless)} sans qu'aucun groupe ne soit lu "
                    "pour ces lectures. Sans groupe, Kafka (ou Spring Cloud Stream, groupe anonyme) ne "
                    "répartit pas les partitions et repart de la fin au redémarrage. Le groupe peut venir "
                    "de l'environnement : à confirmer."
                ),
                "matches": [_site(s, e["topic"]) for e in groupless for s in e.get("sites", [])[:1]],
            })

        no_pkey = [
            e for e in edges
            if e["service"] == name
            and e["kind"] == "produces"
            and e.get("has_partition_key") is False
            and not DLQ_RE.search(e["topic"])
            and not RETRY_RE.search(e["topic"])
        ]
        if no_pkey:
            signals.append({
                "rule_id": "KAFKA-008",
                "title": f"Production sans clé de partitionnement explicite : {name}",
                "requirements": ["STD-013"],
                "occurrences": len(no_pkey),
                "structural": False,
                "observation": (
                    f"{name} produit sur {', '.join(sorted({e['topic'] for e in no_pkey}))} sans clé de "
                    "partitionnement explicite (répartition round-robin/sticky). Vérifier si l'ordonnancement "
                    "par entité métier est requis."
                ),
                "matches": [_site(s, e["topic"]) for e in no_pkey for s in e.get("sites", [])[:1]],
            })

        orphan_groups = [
            g for g in service.get("consumer_groups", [])
            if not g.get("topics")
        ]
        if orphan_groups and not _unresolved(flow, "consumes", name):
            g_names = sorted({str(g.get("group") or "") for g in orphan_groups if g.get("group")})
            if g_names:
                signals.append({
                    "rule_id": "KAFKA-009",
                    "title": f"Groupe(s) de consommateurs orphelin(s) sans lecture reliée : {name}",
                    "requirements": ["STD-013"],
                    "occurrences": len(g_names),
                    "structural": False,
                    "observation": (
                        f"{name} déclare le(s) groupe(s) {', '.join(g_names)} sans aucun topic consommé relié "
                        "dans le code analysé : vérifier s'il s'agit d'une configuration résiduelle."
                    ),
                    "matches": [
                        _site(s, g["group"])
                        for g in orphan_groups
                        for s in (g.get("sites") or [])[:1]
                    ],
                })
    return signals
