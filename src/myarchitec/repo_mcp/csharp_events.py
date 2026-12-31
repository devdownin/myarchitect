"""Événements échangés par un bus .NET : MassTransit, NServiceBus, Rebus, ou un bus maison à la eShop.

Le nom de l'événement est son type C# : aucun nom de file ni de topic n'est écrit dans ce code. Il est donc rendu sous la clé
``event``, jamais sous ``topic`` : la carte Kafka et les échanges entre dépôts ne prennent que des noms de topics.
Un événement de domaine traité dans le même processus (MediatR) n'est pas un échange : il est laissé de côté.
"""

from __future__ import annotations

import re
from typing import Any

CONSUMER_KIND = "dotnet_event_consumer"
PRODUCER_KIND = "dotnet_event_producer"

_CLASS_RE = re.compile(r"\b(?:class|record)\s+(\w+)([^{;]*)\{")
_HANDLES_RE = re.compile(r"\b(?:IIntegrationEventHandler|IHandleMessages|IConsumer)<\s*(?:[\w.]+\.)?(\w+)\s*>")
_METHOD_RE = re.compile(r"\b(Handle|Consume)(?:Async)?\s*\(")
_BUS_RE = re.compile(r"\b(?:IPublishEndpoint|ISendEndpoint\w*|IBus|IBusControl|IMessageSession|IMessageHandlerContext|IEventBus|ConsumeContext)\b")
_SENT_RE = re.compile(r"\b(\w+)\s*\.\s*(?:Publish|Send)(?:Async)?\s*(?:<\s*(\w+)\s*>\s*\(|\(\s*new\s+(\w+)\s*[({])")
_MEDIATOR_RE = re.compile(r"mediator|sender|publisher", re.I)
_INTEGRATION_RE = re.compile(r"\bnew\s+(\w+IntegrationEvent)\s*[({]")
_PUBLISHES_RE = re.compile(r"\w*(?:Publish|SaveEvent)\w*\s*\(")
_COMMENT_RE = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)


def extract_csharp_events(text: str, stem: str, rel: str) -> list[dict[str, Any]]:
    """Les événements traités et publiés par un fichier C#, avec la classe et la ligne."""
    code = _COMMENT_RE.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)
    classes = [(m.start(), m.group(1), m.group(2)) for m in _CLASS_RE.finditer(code)]
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    def add(kind: str, event: str, owner: str, method: str, at: int) -> None:
        if event in ("T", "TEvent", "TMessage") or (kind, event, owner) in seen:
            return
        seen.add((kind, event, owner))
        line = code.count("\n", 0, at) + 1
        out.append({"kind": kind, "symbol": f"{owner}.{method}" if method else owner, "path": rel, "start_line": line, "end_line": line,
                    "details": {"event": event}})

    for i, (start, name, header) in enumerate(classes):
        end = classes[i + 1][0] if i + 1 < len(classes) else len(code)
        for m in _HANDLES_RE.finditer(header):
            handler = next((h for h in _METHOD_RE.finditer(code, start, end)), None)
            method = code[handler.start():handler.end()].rstrip("( \t\r\n") if handler else ""
            add(CONSUMER_KIND, m.group(1), name, method, handler.start() if handler else start)

    def owner_of(at: int) -> str:
        return next((name for start, name, _h in reversed(classes) if start < at), stem)

    if _BUS_RE.search(code):
        for m in _SENT_RE.finditer(code):
            if not _MEDIATOR_RE.search(m.group(1)):
                add(PRODUCER_KIND, m.group(2) or m.group(3), owner_of(m.start()), "", m.start())
    if _PUBLISHES_RE.search(code):
        for m in _INTEGRATION_RE.finditer(code):
            add(PRODUCER_KIND, m.group(1), owner_of(m.start()), "", m.start())
    return out


__all__ = ["CONSUMER_KIND", "PRODUCER_KIND", "extract_csharp_events"]
