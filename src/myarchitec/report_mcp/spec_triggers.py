"""Des surfaces extraites aux fonctionnalités et cas d'usage du brouillon, avec leur couverture.

Un cas d'usage part d'un déclencheur : requête HTTP, outil MCP, opération WCF, message, horaire ou service
de fond. Tous sont traités de la même façon, répartis entre les domaines, et ce qui n'est pas rédigé est dit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

MAX_DOMAINS = 60
MAX_USE_CASES = 60

# Famille → libellé du tableau de couverture, acteur du cas d'usage.
FAMILIES: dict[str, tuple[str, str]] = {
    "http": ("Routes HTTP", "Client / Opérateur"),
    "mcp": ("Outils MCP", "Agent IA / client MCP"),
    "wcf": ("Opérations WCF", "Application cliente WCF"),
    "message": ("Messages consommés (Kafka, JMS, RabbitMQ)", "Système émetteur du message"),
    "job": ("Tâches planifiées", "Planificateur"),
    "service": ("Services de fond", "Démarrage de l'application"),
}
_ENDPOINT_FAMILY = {
    "spring_http": "http",
    "aspnet_controller": "http",
    "aspnet_minimal_api": "http",
    "python_http": "http",
    "mcp_tool": "mcp",
    "wcf_operation": "wcf",
}
_MESSAGE_KINDS = {"kafka_listener": "Kafka", "kafka_consumer": "Kafka", "jms_listener": "JMS", "rabbit_listener": "RabbitMQ"}
_JOB_FAMILY = {"spring_scheduled": "job", "quartz_job": "job", "dotnet_hosted_service": "service"}
# Contrôleur livré par le modèle de projet ASP.NET Core : jamais une fonctionnalité.
_TEMPLATE_SYMBOLS = ("WeatherForecastController.",)
_CLASS_SUFFIX_RE = re.compile(
    r"(?:BackgroundService|HostedService|MessageListener|RestController|Controller|McpTools|Listener|Consumer|"
    r"Handler|Service|Tools|Job)$"
)
_VERSION_SEGMENT_RE = re.compile(r"^v\d+$", re.IGNORECASE)


@dataclass
class Trigger:
    """Un point de départ de cas d'usage ; les déclarations identiques d'un même domaine sont réunies."""

    family: str
    domain: str
    service: str
    title: str
    trigger: str
    symbol: str
    entries: list[dict[str, Any]] = field(default_factory=list)


def _class_domain(symbol: str) -> str:
    name = symbol.split(".")[0] or "Cœur"
    if len(name) > 2 and name[0] == "I" and name[1].isupper() and name[2].islower():
        name = name[1:]
    return _CLASS_SUFFIX_RE.sub("", name) or name


def route_domain(route: str, symbol: str) -> str:
    """Le premier segment parlant de la route (`/api/v1/orders/{id}` → `orders`), sinon la classe."""
    segments = [s for s in route.strip("/").split("/") if s and not s.startswith(("{", "["))]
    while len(segments) > 1 and (segments[0].lower() == "api" or _VERSION_SEGMENT_RE.match(segments[0])):
        segments.pop(0)
    return segments[0] if segments else _class_domain(symbol)


def _listener_source(entry: dict[str, Any]) -> str:
    """Le nom lu du topic ou de la file. Une expression non résolue n'est pas un nom : rien n'est rendu."""
    details = entry.get("details") or {}
    for key in ("topic", "destination", "topic_pattern"):
        if details.get(key):
            return str(details[key])
    if details.get("property"):
        return f"${{{details['property']}}}"
    annotation = str(details.get("annotation") or "")
    named = re.search(r'\btopic(?:s|Pattern)\s*=\s*(\{[^}]*\}|"[^"]*"|[^,]+)', annotation)
    value = named.group(1) if named else annotation.split("=")[0]
    if "#{" in value:
        # SpEL (`#{'${orders.topics}'.split(',')}`) : seule la propriété lue a un sens pour un lecteur.
        return ", ".join(f"${{{p}}}" for p in re.findall(r"\$\{([^}:]+)", value))
    return ", ".join(re.findall(r'"([^"]+)"', value))


def _schedule(entry: dict[str, Any]) -> str:
    details = entry.get("details") or {}
    if details.get("schedules"):
        return " ; ".join(str(s) for s in details["schedules"])
    return str(details.get("config") or "")


def _describe(entry: dict[str, Any], family: str) -> tuple[str, str, str]:
    """(domaine, titre, déclencheur) d'une entrée."""
    details = entry.get("details") or {}
    symbol = str(entry.get("symbol") or "-")
    service = str(entry.get("service") or "")
    if family == "http":
        route = str(details.get("route") or "/")
        title = f"{details.get('method') or 'REQUEST'} {route}"
        return route_domain(route, symbol), title, f"Invocation `{title}` (`{symbol}`)"
    if family == "mcp":
        tool = str(details.get("tool_name") or symbol)
        return _class_domain(symbol), f"Outil MCP {tool}", f"Appel de l'outil MCP `{tool}` (`{symbol}`)"
    if family == "wcf":
        operation = str(details.get("operation") or symbol)
        one_way = ", sans réponse" if details.get("one_way") else ""
        return _class_domain(symbol), f"Opération WCF {operation}", f"Appel de l'opération `{operation}` (`{symbol}`{one_way})"
    if family == "message":
        broker, source = _MESSAGE_KINDS[entry["kind"]], _listener_source(entry)
        title = f"Réception {broker} : {source}" if source else f"Réception {broker} ({symbol})"
        expression = details.get("topic_expression")
        unread = f"(destination non résolue : `{expression}`) " if expression else "(destination non lue) "
        origin = f"sur `{source}` " if source else unread
        return service or _class_domain(symbol), title, f"Message {broker} reçu {origin}par `{symbol}`"
    schedule = _schedule(entry)
    described = str(details.get("description") or "").strip().rstrip(".")
    if family == "job":
        when = f"Horaire `{schedule}`" if schedule else "Horaire non lu"
        # La classe reste dans le titre : deux jobs portent souvent la même description recopiée.
        title = f"{described} ({symbol.split('.')[0]})" if described else f"Tâche {symbol}"
        return service or _class_domain(symbol), title, f"{when} (`{symbol}`)"
    return service or _class_domain(symbol), f"Service de fond {symbol}", f"Lancé au démarrage de l'application (`{symbol}`)"


def collect_triggers(surfaces: dict[str, Any]) -> tuple[list[Trigger], int]:
    """Les déclencheurs côté serveur, et le nombre de ceux écartés comme modèles de projet."""
    candidates: list[tuple[str, dict[str, Any]]] = []
    ignored = 0
    for entry in surfaces.get("endpoints") or []:
        family = _ENDPOINT_FAMILY.get(str(entry.get("kind")))
        if family is None:
            continue
        if str(entry.get("symbol") or "").startswith(_TEMPLATE_SYMBOLS):
            ignored += 1
            continue
        candidates.append((family, entry))
    consuming_files = set()
    for entry in surfaces.get("messaging_and_events") or []:
        if entry.get("kind") in _MESSAGE_KINDS:
            consuming_files.add(entry.get("path"))
            candidates.append(("message", entry))
    for entry in surfaces.get("scheduled_and_async_jobs") or []:
        family = _JOB_FAMILY.get(str(entry.get("kind")))
        # Un service de fond qui consomme des messages est déjà décrit par sa réception.
        if family is None or (family == "service" and entry.get("path") in consuming_files):
            continue
        candidates.append((family, entry))

    merged: dict[tuple[str, ...], Trigger] = {}
    for family, entry in candidates:
        domain, title, trigger = _describe(entry, family)
        service, symbol = str(entry.get("service") or ""), str(entry.get("symbol") or "-")
        if family == "wcf":  # un contrat recopié dans plusieurs projets reste une seule opération
            key: tuple[str, ...] = (family, symbol, title)
        elif family == "http":  # deux surcharges de la même route aussi
            key = (family, service, title)
        else:
            key = (family, service, title, symbol)
        if key not in merged:
            merged[key] = Trigger(family, domain, service, title, trigger, symbol)
        merged[key].entries.append(entry)
    return list(merged.values()), ignored


def group_by_domain(triggers: list[Trigger]) -> list[list[Trigger]]:
    """Les déclencheurs par domaine ; deux services qui emploient le même mot restent deux domaines."""
    groups: dict[tuple[str, str], list[Trigger]] = {}
    for trigger in triggers:
        service = "" if trigger.family == "wcf" else trigger.service
        groups.setdefault((service, trigger.domain.lower()), []).append(trigger)
    return list(groups.values())


def select_use_cases(groups: list[list[Trigger]], limit: int = MAX_USE_CASES) -> list[tuple[int, Trigger]]:
    """Au plus ``limit`` déclencheurs, pris à tour de rôle dans chaque domaine, rendus dans l'ordre des domaines."""
    picked: list[tuple[int, int]] = []
    rank = 0
    while len(picked) < limit and any(rank < len(g) for g in groups):
        picked.extend((i, rank) for i, g in enumerate(groups) if rank < len(g))
        rank += 1
    return [(i, groups[i][r]) for i, r in sorted(picked[:limit])]


def coverage_rows(triggers: list[Trigger], selected: list[tuple[int, Trigger]]) -> list[dict[str, Any]]:
    """Détectés et rédigés, par famille présente, en nombre de déclarations lues dans le code."""
    kept = [t for _, t in selected]
    return [
        {
            "label": label,
            "found": sum(len(t.entries) for t in triggers if t.family == family),
            "kept": sum(len(t.entries) for t in kept if t.family == family),
        }
        for family, (label, _) in FAMILIES.items()
        if any(t.family == family for t in triggers)
    ]
