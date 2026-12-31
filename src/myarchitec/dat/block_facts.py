"""Ce qu'un bloc du DAT fait, d'après le code : ce qu'il expose, garde, reçoit et lance."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import PurePosixPath
from typing import Any

from myarchitec.common.french import count
from myarchitec.repo_mcp.csharp_events import PRODUCER_KIND

LANGUAGES = {"C#", "F#", "Java", "Kotlin", "Scala", "Groovy", "Python", "JavaScript", "TypeScript", "Go", "Rust", "Ruby", "PHP", "C", "C++",
             "Swift", "Dart", "Elixir", "Visual Basic", "COBOL", "PL/SQL"}
_ECOSYSTEM = {".csproj": ".NET", ".fsproj": ".NET", ".vbproj": ".NET", "pom.xml": "Java (Maven)", "build.gradle": "JVM (Gradle)",
              "build.gradle.kts": "JVM (Gradle)", "package.json": "Node.js", "pyproject.toml": "Python", "requirements.txt": "Python", "go.mod": "Go"}
_NAMES = 4
# Un réglage, un groupe ou un envoi n'est pas un message reçu.
_NOT_RECEIVED = {PRODUCER_KIND, "kafka_producer", "kafka_client", "kafka_topic_config", "kafka_consumer_group", "kafka_group_config", "scs_function_definition"}


def names(values: Iterable[str], limit: int = _NAMES) -> str:
    seen = list(dict.fromkeys(values))
    return ", ".join(seen[:limit]) + (f" et {count(len(seen) - limit, 'autre')}" if len(seen) > limit else "")


def block_technology(comp: dict[str, Any], fallback: Sequence[str], alone: bool) -> str:
    """Un bloc sans cadriciel reconnu dit son écosystème ; il ne reprend celui des autres que s'il est seul."""
    if own := [str(x) for x in comp.get("frameworks") or [] if str(x).strip()]:
        return ", ".join(own[:3])
    name = PurePosixPath(str(comp.get("entry_manifest") or "")).name
    if eco := next((label for end, label in _ECOSYSTEM.items() if name.endswith(end)), ""):
        return eco
    return ", ".join(fallback[:3]) if alone and fallback else "Technologie non reconnue"


def _inside(item: dict[str, Any], path: str) -> bool:
    return path in ("", ".") or str(item.get("path") or "").startswith(path.rstrip("/") + "/")


def exchanges(paths: Sequence[str], surfaces: dict[str, Any], nested: Sequence[str] = ()) -> str:
    """``Publie``, ``Consomme``, les deux, ou ``""`` quand aucun message n'est lu : le sens n'est alors pas supposé."""
    kinds = [e.get("kind") for e in surfaces.get("messaging_and_events") or [] if any(_inside(e, p) for p in paths) and not any(_inside(e, n) for n in nested)]
    said = ["Publie"] if any(k in (PRODUCER_KIND, "kafka_producer") for k in kinds) else []
    said += ["Consomme"] if any(k not in _NOT_RECEIVED for k in kinds) else []
    return " / ".join(said)


def block_role(paths: Sequence[str], surfaces: dict[str, Any], entities: Sequence[dict[str, Any]], *,
               calls: Sequence[str] = (), brokers: Sequence[str] = (), nested: Sequence[str] = ()) -> str:
    """Une phrase de faits comptés. Le rôle métier, lui, se lit ou se déclare : il n'est pas deviné ici.

    ``nested`` : dossiers des autres blocs rangés dans celui-ci ; leurs faits sont les leurs."""
    path = paths[0]

    def mine(key: str) -> list[dict[str, Any]]:
        return [x for x in surfaces.get(key) or [] if isinstance(x, dict) and any(_inside(x, p) for p in paths)
                and not any(_inside(x, n) for n in nested)]

    facts: list[str] = []
    endpoints = mine("endpoints")
    screens = [e for e in endpoints if e.get("kind") == "ui_route"]
    endpoints = [e for e in endpoints if e.get("kind") not in ("ui_route", "frontend_api_client", "mcp_tool")]
    tools = [e for e in mine("endpoints") if e.get("kind") == "mcp_tool"]
    grpc = [e for e in endpoints if "grpc" in str(e.get("kind"))]
    if routes := len(endpoints) - len(grpc):
        facts.append(f"expose {count(routes, 'route HTTP', 'routes HTTP')}")
    if grpc:
        facts.append(f"{'' if facts else 'expose '}{count(len(grpc), 'méthode gRPC', 'méthodes gRPC')}")
    if tools:
        facts.append(f"offre {count(len(tools), 'outil MCP', 'outils MCP')}")
    if screens:
        facts.append(f"affiche {count(len(screens), 'écran', 'écrans')}")
    if stored := [str(e["name"]) for e in entities if any(_inside(e, p) for p in paths)]:
        facts.append(f"garde {names(stored)}")
    events = mine("messaging_and_events")
    sent = {str((e.get("details") or {}).get("event")) for e in events if e.get("kind") == PRODUCER_KIND}
    if handled := {str((e.get("details") or {}).get("topic") or (e.get("details") or {}).get("event") or e.get("symbol")) for e in events if e.get("kind") not in _NOT_RECEIVED}:
        facts.append(f"traite {count(len(handled), 'message', 'messages')}")
    if sent:
        facts.append(f"publie {count(len(sent), 'événement', 'événements')}")
    if jobs := mine("scheduled_and_async_jobs"):
        facts.append(f"lance {names(str(j.get('symbol')) for j in jobs)} en tâche de fond")
    if calls:
        facts.append(f"appelle {names(calls)}")
    if brokers:
        facts.append(f"échange par {names(brokers)}")
    if not facts:
        return f"Aucune route, donnée ni appel reconnu dans `{path}`."
    text = " ; ".join(facts)
    return text[0].upper() + text[1:] + f" (`{path}`)."
