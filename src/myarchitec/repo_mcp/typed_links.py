"""Échanges qui se reconnaissent à un type et non à une adresse : service gRPC, message d'un bus .NET.

``DiscountProtoServiceClient`` d'un côté, ``DiscountProtoServiceBase`` de l'autre ; ``Publish(new OrderPlaced())`` d'un
côté, ``IConsumer<OrderPlaced>`` de l'autre. Les deux bouts sont lus dans le code : un lien n'est donné que s'ils y sont.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
import re
from typing import Any

from .service_links import _sources

# Les noms générés par gRPC : ``X.XClient`` et ``X.XBase`` (C#), ``XGrpc.XStub`` et ``XGrpc.XImplBase`` (Java)…
_CLIENT_RES = {
    ".cs": (re.compile(r"\b(\w+)\.\1Client\b"),),
    ".java": (re.compile(r"\b(?:Reactor)?(\w+)Grpc\.(?:new\w*Stub\b|(?:Reactor)?\1\w*Stub\b)"),),
    ".kt": (re.compile(r"\b(\w+)Grpc(?:Kt)?\.(?:new\w*Stub\b|\1\w*Stub\b)"),),
    ".py": (re.compile(r"_pb2_grpc\.(\w+)Stub\("),),
    ".go": (re.compile(r"\b\w+\.New(\w+)Client\(\s*\w*[cC]onn"),),
}
_SERVER_RES = {
    ".cs": (re.compile(r"\b(\w+)\.\1Base\b"),),
    ".java": (re.compile(r"\b(?:Reactor)?(\w+)Grpc\.\1ImplBase\b"),),
    ".kt": (re.compile(r"\b(\w+)Grpc(?:Kt)?\.\1(?:Coroutine)?ImplBase\b"),),
    ".py": (re.compile(r"_pb2_grpc\.(?:add_)?(\w+)Servicer(?:_to_server)?\b"),),
    ".go": (re.compile(r"\b\w+\.Register(\w+)Server\("),),
}
# Services que tout serveur gRPC peut offrir : ils ne désignent personne.
_GENERIC = frozenset({"Health", "ServerReflection", "Greeter"})

_BUS_RE = re.compile(r"\b(?:MassTransit|NServiceBus|Rebus|EasyNetQ|RawRabbit|Wolverine)\b")
_CONSUMER_RE = re.compile(r"\b(?:IConsumer|IHandleMessages)\s*<\s*(?:Batch\s*<\s*)?(?:\w+\.)*(\w+)\s*>")
_SUBSCRIBE_RE = re.compile(r"\.Subscribe(?:Async)?\s*<\s*(?:\w+\.)*(\w+)\s*>\s*\(")
_SEND_RE = re.compile(r"\b(\w+)\s*\??\.\s*(Publish|Send)(?:Async)?\s*(?:<\s*(?:\w+\.)*(\w+)\s*>)?\s*\(\s*(?:new\s+(?:\w+\.)*(\w+)|(\w+)\s*[,)])?")
_IN_PROCESS_RE = re.compile(r"mediat|^_?sender$", re.I)  # MediatR reste dans le processus
_NEW_RE = re.compile(r"\bnew\s+(?:\w+\.)*(\w+)\s*[({]")
_NAMESPACE_RE = re.compile(r"^\s*namespace\s+([\w.]+)", re.M)
_TYPE_RE = re.compile(r"\b(?:class|record|interface)\s+(?:class\s+|struct\s+)?(\w+)")

Found = dict[str, dict[str, list[str]]]


def _variable_type(text: str, name: str, before: int) -> str | None:
    """Type d'une variable locale : ``var e = new X()``, ``X e = …``, ``var e = dto.Adapt<X>()``."""
    found = None
    for m in re.finditer(r"(?:\b(\w+)\s+)?\b" + re.escape(name) + r"\s*=(?!=)\s*([^;]{0,400})", text[:before]):
        made = re.match(r"new\s+(?:\w+\.)*(\w+)", m[2]) or re.search(r"\.(?:Adapt|Map|MapTo|To)\s*<\s*(?:\w+\.)*(\w+)\s*>\s*\(", m[2])
        found = made[1] if made else m[1] if m[1] and m[1][0].isupper() else found
    return found


def _pairs(kind: str, senders: Found, receivers: Found, *, single: bool) -> list[dict[str, Any]]:
    """Un lien par nom que l'un envoie et que l'autre reçoit ; ``single`` : plusieurs serveurs du même service ne départagent rien."""
    out = []
    for name in sorted(set(senders) & set(receivers)):
        if single and len(receivers[name]) > 1:
            continue
        for a, sends in sorted(senders[name].items()):
            out += [{"source": a, "target": b, "kind": kind, "name": name, "sends": sends[:3], "receives": receives[:3]}
                    for b, receives in sorted(receivers[name].items()) if b != a]
    return out


def extract_typed_links(folders: Mapping[str, Sequence[Path]], extra_excludes: Sequence[str] = (),
                        prefixes: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """``[{source, target, kind, name, sends, receives}]`` : ``grpc`` (service) et ``message`` (type).

    ``built_only`` : le type est construit par l'émetteur, sans que l'envoi lui-même ait été lu.
    ``namespaces`` : les deux bouts déclarent le type dans des espaces de noms différents.
    """
    clients: Found = {}
    servers: Found = {}
    sent: Found = {}
    built: Found = {}
    read: Found = {}
    declared: dict[tuple[str, str], set[str]] = {}
    in_process: set[tuple[str, str]] = set()
    for app, found in folders.items():
        prefix = (prefixes or {}).get(app, "")
        files = [(rel, text) for folder in found for rel, _name, text in _sources(folder, extra_excludes) if Path(rel).suffix.lower() in _CLIENT_RES]
        on_bus = any(rel.endswith(".cs") and _BUS_RE.search(text) for rel, text in files)

        def note(into: Found, name: str, rel: str, at: int, text: str, app: str = app, prefix: str = prefix) -> None:
            refs = into.setdefault(name, {}).setdefault(app, [])
            if (ref := f"{prefix}{rel}:{text.count(chr(10), 0, at) + 1}") not in refs:
                refs.append(ref)

        for rel, text in files:
            suffix = Path(rel).suffix.lower()
            if suffix != ".go" or "grpc" in text:
                for into, patterns in ((clients, _CLIENT_RES), (servers, _SERVER_RES)):
                    for m in (m for rx in patterns[suffix] for m in rx.finditer(text)):
                        if m[1] not in _GENERIC:
                            note(into, m[1], rel, m.start(), text)
            if suffix != ".cs" or not on_bus:
                continue
            for m in _TYPE_RE.finditer(text):
                if spaces := _NAMESPACE_RE.findall(text[: m.start()]):
                    declared.setdefault((app, m[1]), set()).add(spaces[-1])
            for m in [*_CONSUMER_RE.finditer(text), *_SUBSCRIBE_RE.finditer(text)]:
                note(read, m[1], rel, m.start(), text)
            for m in _SEND_RE.finditer(text):
                if kind := m[3] or m[4] or (m[5] and _variable_type(text, m[5], m.start())):
                    if _IN_PROCESS_RE.search(m[1]):
                        in_process.add((app, kind))
                    else:
                        note(sent, kind, rel, m.start(), text)
            for m in _NEW_RE.finditer(text):
                note(built, m[1], rel, m.start(), text)
    links = _pairs("grpc", clients, servers, single=True)
    messages = _pairs("message", sent, read, single=False)
    # Un répartiteur maison publie à la place du code métier : seul le message construit se voit.
    messages += [{**x, "built_only": True} for x in _pairs("message", {n: apps for n, apps in built.items() if n not in sent}, read, single=False)
                 if x["source"] not in read[x["name"]] and (x["source"], x["name"]) not in in_process]
    for x in messages:
        a, b = declared.get((x["source"], x["name"]), set()), declared.get((x["target"], x["name"]), set())
        if a and b and not a & b:
            x["namespaces"] = [sorted(a)[0], sorted(b)[0]]
    return sorted([*links, *messages], key=lambda x: (x["source"], x["target"], x["kind"], x["name"]))


def without_grpc_addresses(links: Sequence[dict[str, Any]], typed: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Retire l'adresse de configuration qui sert au client gRPC déjà relié : c'est le même appel, pas un second."""
    grpc = {(x["source"], x["target"]) for x in typed if x["kind"] == "grpc"}
    return [x for x in links if (x["source"], x["target"]) not in grpc or x["auth"]
            or any(Path(s["path"]).suffix.lower() in _CLIENT_RES for s in x["sites"])]


__all__ = ["extract_typed_links", "without_grpc_addresses"]
